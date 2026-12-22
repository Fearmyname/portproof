"""用本机安装的嘉立创EDA 专业版核对写入器（验收标准 T2，以及 T3、T5 的客户端部分）。

    python tools/client_check.py C1 C2 C3 C4 [--client 可执行文件] [--json out/client-check.json]

对每个用例依次做：

1. 转换，写到 out/client-check/<用例>/project/；
2. 客户端的 format validate；
3. 在隐藏窗口里打开，逐个引脚读回焊盘号、坐标和网络，与 PcbDoc 对照；
4. 跑客户端的 DRC，看有没有不同网络的铜相碰，列出未连接的地方；
5. 用客户端导出 Gerber 与钻孔，写到 out/client-check/<用例>/gerber/，与 PcbDoc 对照孔、焊盘、阻焊和锡膏开窗、板框；
6. 有内电层的板子，让客户端重建内电层，再跑一次 DRC、导出一份到 gerber-rebuilt/，供 layer_diff.py 逐孔比较；
7. 把一个器件移动 100 mil，保存、关闭，在新窗口里重新打开，确认只有它变了。

客户端要先打开（命令行通过它干活）。脚本只关闭自己打开的会话，不碰用户的窗口。
CI 里没有客户端，所以只能在本机跑。铜层的逐层比对见 layer_diff.py。
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import math
import os
import shutil
import subprocess
import sys
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from portproof import eprj3  # noqa: E402
from portproof.cases import default_data_dir, load_cases  # noqa: E402
from portproof.ir import UNITS_PER_MIL  # noqa: E402
from portproof.pcbdoc import read_pcbdoc  # noqa: E402
from portproof.precheck import load_sources, precheck  # noqa: E402
from portproof.writer import convert  # noqa: E402

OUT = ROOT / "out" / "client-check"
CANDIDATES = ["/Applications/嘉立创EDA(专业版).app/Contents/MacOS/LCEDA-Pro"]
PIN_TOLERANCE = 0.2  # mil：客户端接口返回的焊盘坐标只有 0.1 mil 的分辨率
MOVE = 100  # mil

# 等工程就绪，打开其中的 PCB
OPEN_PCB = """
let info;
for (let i = 0; i < 120 && !(info && info.data && info.data.length); i++) {
  await eda.dmt_Project.waitForReady(undefined, 10000);
  info = await eda.dmt_Project.getCurrentProjectInfo();
  if (!(info && info.data && info.data.length)) await new Promise(r => setTimeout(r, 250));
}
if (!info) throw new Error('工程没有打开');
const pcb = info.data.map(d => d.pcb || (d.itemType === 'PCB' ? d : null)).filter(Boolean)[0];
const tab = await eda.dmt_EditorControl.openDocument(pcb.uuid);
if (!await eda.dmt_EditorControl.waitForDocumentReady(tab, 60000)) throw new Error('PCB 没有就绪');
const count = {};
for (const [k, p] of Object.entries({COMPONENT: 'Component', PAD: 'Pad', LINE: 'Line', ARC: 'Arc', VIA: 'Via', FILL: 'Fill', REGION: 'Region', POLY: 'Polyline', STRING: 'String'}))
  count[k] = (await eda['pcb_Primitive' + p].getAllPrimitiveId()).length;
const comps = (await eda.pcb_PrimitiveComponent.getAll()).map(c => [c.getState_PrimitiveId(), c.getState_Designator(), c.getState_X(), c.getState_Y(), c.getState_Rotation(), c.getState_Layer()]);
const pads = (await eda.pcb_PrimitivePad.getAll()).map(p => [p.getState_PrimitiveId(), p.getState_PadNumber(), p.getState_X(), p.getState_Y(), p.getState_Net() || '']);
"""
READ_AND_EXPORT = OPEN_PCB + """
const exportGerber = async () => {
  const f = await eda.pcb_ManufactureData.getGerberFile('export');
  if (!f) throw new Error('没有导出 Gerber');
  return new Promise((res, rej) => { const fr = new FileReader(); fr.onload = () => res(String(fr.result).split(',')[1]); fr.onerror = rej; fr.readAsDataURL(f); });
};
const runDrc = async () => (await eda.pcb_Drc.checkDetailed()).violations.map(v => [v.errorType, v.obj1, v.obj1Type, v.obj2 || '', v.obj2Type || '', v.minDistance === undefined ? null : v.minDistance]);
const gerber = await exportGerber(), drc = await runDrc();
const strings = (await eda.pcb_PrimitiveString.getAll()).map(t => t.getState_Text());
const descriptions = {};
for (const c of await eda.pcb_PrimitiveComponent.getAll()) descriptions[c.getState_Designator()] = (c.getState_OtherProperty() || {}).Description || '';
let rebuilt = null;
if (hasPlanes) {
  await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
  rebuilt = { drc: await runDrc(), gerber: await exportGerber() };
}
return { count, comps, pads, drc, strings, descriptions, gerber, rebuilt };
"""
MOVE_AND_SAVE = OPEN_PCB + f"""
const c = comps[0];
if (!c) throw new Error('客户端没有读到任何器件');
if (!await eda.pcb_PrimitiveComponent.modify(c[0], {{ x: c[2] + {MOVE}, y: c[3] }})) throw new Error('移动失败');
if (!await eda.pcb_Document.save()) throw new Error('保存失败');
const persist = await eda.sch_SourceDocument.waitForPersistReady({{ projectId: info.uuid, timeoutMs: 30000 }});
if (!persist.ok) throw new Error('没有写到磁盘');
return {{ moved: c[0], comps, pads }};
"""
READ = OPEN_PCB + "return { count, comps, pads };"


class ClientError(RuntimeError):
    pass


class Client:
    def __init__(self, executable: str) -> None:
        self.executable = executable

    def call(self, *args: str, timeout: float = 150) -> dict:
        done = subprocess.run([self.executable, *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout)
        try:
            reply = json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            raise ClientError(f"{' '.join(args[:2])}：{(done.stdout + done.stderr)[:300]}") from exc
        if not reply.get("ok"):
            raise ClientError(f"{' '.join(args[:2])}：{json.dumps(reply.get('error'), ensure_ascii=False)[:400]}")
        return reply["value"]

    def run(self, index: Path, source: str, script: Path) -> dict:
        """在新的隐藏窗口里打开工程，执行一段脚本，然后关掉这个窗口。"""
        session = self.call("open", "--path", str(index), "--headless", "true")["sessionId"]
        try:
            script.write_text(source, encoding="utf-8")
            return self.call("invoke", "--session", session, "--code-file", str(script), "--timeout", "120000")
        finally:
            self.call("session", "close", "--session", session, "--destroy")


def find_client(given: str | None) -> str:
    for path in [given, os.environ.get("LCEDA_PRO"), shutil.which("lceda-pro"), *CANDIDATES]:
        if path and Path(path).is_file():
            return path
    raise ClientError("找不到嘉立创EDA 专业版，请用 --client 或环境变量 LCEDA_PRO 指定可执行文件")


def expected_counts(documents) -> dict[str, int]:
    """客户端应该读到的图元个数：板上的，加上每个器件的封装里接口会列出来的（焊盘、过孔、禁止区域）。"""
    pcb = next(d for d in documents if d.doc_type == "PCB")
    footprints = {d.uuid: Counter(r.type for r in d.records) for d in documents if d.doc_type == "FOOTPRINT"}
    used = [footprints[r.body["value"]] for r in pcb.records if r.type == "ATTR" and r.body["key"] == "Footprint"]
    on_board = Counter(r.type for r in pcb.records)
    inside = {"PAD", "VIA", "REGION"}
    return {k: on_board[k] + (sum(f[k] for f in used) if k in inside else 0)
            for k in ("COMPONENT", "PAD", "LINE", "ARC", "VIA", "FILL", "REGION", "POLY", "STRING")}


def check_pins(board, read: dict) -> dict:
    """逐个引脚对照：同一位号、同一焊盘号的位置和网络。对称器件转错 180° 只有这样才查得出来。"""
    designators = {c[0]: c[1] for c in read["comps"]}
    source = defaultdict(list)
    for p in board.pads:
        owner = board.components[p.component].designator if p.component is not None else None
        source[(owner, p.name)].append((p.x / UNITS_PER_MIL, p.y / UNITS_PER_MIL, board.net_name(p.net) or ""))
    misplaced, nets, unknown, worst = [], [], [], 0.0
    for pad_id, number, x, y, net in read["pads"]:
        key = (designators.get(pad_id[:16]), number)
        if key not in source:
            unknown.append(key)
            continue
        px, py, want = min(source[key], key=lambda s: math.hypot(s[0] - x, s[1] - y))
        distance = math.hypot(px - x, py - y)
        worst = max(worst, distance)
        if distance > PIN_TOLERANCE:
            misplaced.append((*key, round(distance, 2)))
        if net != want:
            nets.append((*key, want, net))
    return {"pads": len(board.pads), "read": len(read["pads"]), "misplaced": misplaced, "net_diffs": nets,
            "unknown": unknown, "worst_mil": round(worst, 3)}


def check_connections(documents, read: dict) -> dict:
    """客户端 DRC 里与连接有关的两类：不同网络的铜相碰（短路），以及未连接。间距等规则还没有迁移，不在这里判断。"""
    pcb = next(d for d in documents if d.doc_type == "PCB")
    names = {r.body["parentId"]: r.body["value"] for r in pcb.records if r.type == "ATTR" and r.body["key"] == "Designator"}
    net, label = {}, {}
    for r in pcb.records:
        if r.type == "PAD_NET":
            _, component, number, local = json.loads(r.id)
            net[component + local], label[component + local] = r.body["padNet"], f"{names[component]}.{number}"
        elif r.type == "LAYER_FILL":
            for f in r.body["fill"]:
                net[f["id"]], label[f["id"]] = f["netName"], "内电层铜皮"
        elif r.body and "netName" in r.body:
            net[r.id], label[r.id] = r.body["netName"], {"FILL": "铜皮", "VIA": "过孔", "PAD": "焊盘"}.get(r.type, "走线")
    shorts = [f"{label.get(a, a)}（{net.get(a, '')}）与 {label.get(b, b)}（{net.get(b, '')}）"
              for kind, a, a_type, b, b_type, gap in read["drc"]
              if kind == "Safe Spacing" and gap is not None and gap <= 1e-6 and "Prohibited Region" not in (a_type, b_type) and net.get(a) != net.get(b)]
    opens = Counter((label.get(a, a) if label.get(a) in ("内电层铜皮", "铜皮") else "焊盘、过孔或走线", net.get(a, "")) for kind, a, *_ in read["drc"] if kind == "No Connection")
    return {"shorts": shorts, "opens": [[what, name, n] for (what, name), n in opens.most_common()]}


def check_texts(board, documents, read: dict) -> dict:
    """板上文字、位号和器件描述逐字对照（T7）。封装里的文字接口不列出来，不在此列。"""
    pcb = next(d for d in documents if d.doc_type == "PCB")
    written = Counter(r.body["text"] for r in pcb.records if r.type == "STRING")
    source = Counter(t.text for t in board.texts if t.component is None)
    differ = [f"板上文字 {t!r}" for t in (written - Counter(read["strings"])) + (Counter(read["strings"]) - written) + (source - written)]
    differ += [f"{c.designator} 的描述 {c.description!r}" for c in board.components if read["descriptions"].get(c.designator) != c.description]
    texts = read["strings"] + list(read["descriptions"].values())
    return {"strings": len(read["strings"]), "descriptions": len(read["descriptions"]), "differ": differ,
            "chinese": sum(1 for t in texts if any("\u4e00" <= ch <= "\u9fff" for ch in t))}


def check_round_trip(before: dict, after: dict) -> dict:
    moved = before["moved"]
    old, new = {c[0]: c for c in before["comps"]}, {c[0]: c for c in after["comps"]}
    old_pads, new_pads = {p[0]: p for p in before["pads"]}, {p[0]: p for p in after["pads"]}
    shift = {(round(new_pads[k][2] - p[2], 1), round(new_pads[k][3] - p[3], 1), new_pads[k][4] == p[4])
             for k, p in old_pads.items() if k.startswith(moved) and k in new_pads}
    others = [c[1] for k, c in old.items() if k != moved and new.get(k) != c]
    others += [k for k, p in old_pads.items() if not k.startswith(moved) and new_pads.get(k) != p]
    ok = not others and len(old) == len(new) and abs(new[moved][2] - old[moved][2] - MOVE) < 0.01 and shift <= {(float(MOVE), 0.0, True)}
    return {"ok": ok, "component": old[moved][1], "others_changed": others[:10]}


def unpack(archive: str, folder: Path) -> Path:
    """客户端返回的 Gerber 压缩包（base64）解到 folder。"""
    folder.mkdir()
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(archive))) as z:
        for info in z.infolist():
            if not info.is_dir():
                (folder / PurePosixPath(info.filename).name).write_bytes(z.read(info))
    return folder


def run_case(client: Client, case_id: str) -> dict:
    case = load_cases()[case_id]
    board = read_pcbdoc(case.pcbdoc_path(default_data_dir()))
    conversion = convert(board)
    base = OUT / case_id
    if base.exists():
        shutil.rmtree(base)
    project = conversion.write(base / "project")
    copy = base / "round-trip"
    shutil.copytree(project, copy)  # 先留一份给最后一步：第一个窗口里会重建内电层，不能影响它
    index, pcb_file = project / f"{conversion.name}.eprj3", project / "pcb" / f"{conversion.pcb_title}.epcb2"
    summary = client.call("format", "validate", "--file", str(pcb_file))["summary"]
    report = {"case": case_id, "self_check": eprj3.check(conversion.documents),
              "validate": {"errors": summary["error"], "warnings": summary["warning"]}}

    has_planes = json.dumps(any(layer.plane for layer in board.layers))
    read = client.run(index, f"const hasPlanes = {has_planes};" + READ_AND_EXPORT, base / "read.js")
    want = expected_counts(conversion.documents)
    report["counts"] = {k: [want[k], read["count"].get(k)] for k in want}
    report["pins"] = check_pins(board, read)
    report["texts"] = check_texts(board, conversion.documents, read)
    report["connections"] = check_connections(conversion.documents, read)
    gerber = unpack(read["gerber"], base / "gerber")
    if read["rebuilt"]:
        unpack(read["rebuilt"]["gerber"], base / "gerber-rebuilt")
        report["rebuilt"] = check_connections(conversion.documents, read["rebuilt"])
    checks = {c["key"]: c for c in precheck(board, load_sources(gerber)).to_dict()["checks"]}
    # 铜皮区域不在这里比：带孔的铜皮写成了一个环，轮廓与 PcbDoc 不是一一对应，见 layer_diff.py
    report["export"] = {k: checks[k]["status"] for k in ("drills", "pads_top", "pads_bottom", "openings", "outline")}
    if checks["openings"]["details"].get("absent"):  # 该开窗的层没有导出，预检只当作没有比较
        report["export"]["openings"] = "fail"
    report["openings"] = checks["openings"]["details"].get("layers", {})

    try:
        before = client.run(copy / index.name, MOVE_AND_SAVE, base / "move.js")
        report["round_trip"] = check_round_trip(before, client.run(copy / index.name, READ, base / "reopen.js"))
    except ClientError as exc:
        report["round_trip"] = {"ok": False, "component": None, "others_changed": [str(exc)]}

    pins = report["pins"]
    report["ok"] = (
        not report["self_check"] and summary["error"] == 0
        and all(a == b for a, b in report["counts"].values())
        and pins["pads"] == pins["read"] and not (pins["misplaced"] or pins["net_diffs"] or pins["unknown"])
        and not report["texts"]["differ"] and not report["connections"]["shorts"]
        and not report.get("rebuilt", {}).get("shorts")
        and all(v == "pass" for v in report["export"].values()) and report["round_trip"]["ok"]
    )
    return report


def run_reported(client: Client, case_id: str) -> dict:
    """一个用例出错不影响其他用例。"""
    try:
        return run_case(client, case_id)
    except (ClientError, subprocess.TimeoutExpired) as exc:
        return {"case": case_id, "ok": False, "error": str(exc)}


EXPORT_LABELS = {"drills": "钻孔", "pads_top": "顶层焊盘", "pads_bottom": "底层焊盘", "openings": "阻焊和锡膏开窗", "outline": "板框"}


def render(report: dict) -> str:
    if "error" in report:
        return f"{report['case']}：没有跑完：{report['error']}"
    pins, texts, trip = report["pins"], report["texts"], report["round_trip"]
    differ = {k: v for k, v in report["counts"].items() if v[0] != v[1]}
    shorts, opens = report["connections"]["shorts"], report["connections"]["opens"]
    rebuilt = report.get("rebuilt")
    lines = [
        f"{report['case']}：{'通过' if report['ok'] else '不通过'}",
        f"  格式校验    {report['validate']['errors']} 个错误，{report['validate']['warnings']} 个警告",
        f"  图元个数    {'写出的与客户端读到的全部相同' if not differ else '不同（写出、读到）：' + str(differ)}",
        f"  逐个引脚    {pins['read']} 个焊盘，位置不对 {len(pins['misplaced'])} 个，网络不对 {len(pins['net_diffs'])} 个"
        f"（坐标最大相差 {pins['worst_mil']} mil，接口只给到 0.1 mil）",
        f"  文字        板上文字 {texts['strings']} 条、器件描述 {texts['descriptions']} 条，"
        + (f"不同 {len(texts['differ'])} 处" if texts["differ"] else "逐字一致") + f"（含中文 {texts['chinese']} 条）",
        f"  电气连接    不同网络相碰 {len(shorts)} 处；未连接："
        + ("、".join(f"{name} 的{what} {n} 处" for what, name, n in opens) or "无"),
        *([f"  重建内电层  不同网络相碰 {len(rebuilt['shorts'])} 处；逐孔接没接上由 layer_diff.py 比较"] if rebuilt else []),
        "  导出文件    " + "，".join(f"{EXPORT_LABELS[k]}{'一致' if v == 'pass' else '不一致（' + v + '）'}" for k, v in report["export"].items())
        + f"（开窗 {sum(report['openings'].values())} 个）",
        f"  保存重开    " + (f"移动 {trip['component']} 后只有它变了" if trip["ok"] else f"不对：{trip['others_changed']}"),
    ]
    for label, items in (("位置不对", pins["misplaced"]), ("网络不对", pins["net_diffs"]), ("源文件里没有", pins["unknown"]), ("文字不同", texts["differ"]), ("相碰", shorts),
                         ("重建后相碰", rebuilt["shorts"] if rebuilt else [])):
        lines += [f"      {label}：{item}" for item in items[:5]]
    lines += [f"      自查：{p}" for p in report["self_check"][:5]]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="用本机的嘉立创EDA 专业版核对写入器")
    parser.add_argument("cases", nargs="+", help="用例编号，如 C1 C2 C3 C4")
    parser.add_argument("--client", default=None, help="客户端可执行文件；默认找 LCEDA_PRO、PATH 和 macOS 的安装位置")
    parser.add_argument("--json", type=Path, default=None, help="把结果写成 JSON")
    parser.add_argument("--jobs", type=int, default=2, help="同时打开几个隐藏窗口，默认 2")
    args = parser.parse_args()
    try:
        client = Client(find_client(args.client))
        doctor = client.call("doctor")
        if not doctor.get("connected"):
            raise ClientError("客户端没有打开。请先启动嘉立创EDA 专业版；不想看到窗口的话，用它的命令行运行 open --headless true")
        print(f"客户端 {doctor['bridgeVersion']}")
        with ThreadPoolExecutor(args.jobs) as pool:
            reports = list(pool.map(lambda c: run_reported(client, c.upper()), args.cases))
    except (ClientError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    for report in reports:
        print(render(report))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"client": doctor["bridgeVersion"], "cases": reports}, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(r["ok"] for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
