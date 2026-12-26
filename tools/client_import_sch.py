"""用嘉立创EDA 客户端自带的导入转换一张原理图，读回网表，和 PcbDoc 里 Altium 自己存的网表逐个引脚对照。docs/comparison.md 里原理图的结果就是这样量的。

    python tools/client_import_sch.py X38 X59 --cases-file tests/sheets.toml     # 用例编号；不写编号就测清单里全部单张图的

先用 portproof fetch 把两样都下载好：原理图在 tests/sheets.toml 里，同一编号的 PcbDoc 在 blind.toml、blind2.toml、blind3.toml 里。

客户端自带的导入一次只能导一张二进制的 .SchDoc，所以只测工程里只有一张图的板子。需要嘉立创EDA 专业版 4.1.128。
器件靠原理图上的编号和 PcbDoc 对应，再按图上的位号到导入的结果里找；网络不看名字，只看连着的是不是同一批引脚。
原设计里原理图和 PCB 就没有同步的板子不能这样比，跳过。结果写在 out/client-import-sch/results.json。
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from portproof import client as eda  # noqa: E402
from portproof.cases import default_data_dir, load_cases  # noqa: E402
from portproof.locate import find_schematic  # noqa: E402
from portproof.pcbdoc import read_pcbdoc  # noqa: E402

PART = 900_000  # 客户端一次最多收 1 MB 代码，文件要分段送进去
_UPLOAD = "globalThis.upload = (globalThis.upload || '') + %s; return globalThis.upload.length;"
_IMPORT = """
const text = atob(globalThis.upload), bytes = Uint8Array.from(text, c => c.charCodeAt(0));
const file = new File([bytes], 'sheet.SchDoc', { type: 'application/octet-stream' });
await eda.sys_FileManager.importProjectByProjectFile(file, 'Altium Designer',
  { importOption: 'ImportDocument', boardOutlineSource: 'mechanical', viaSolderMaskExpansion: 'custom', schematicObjectStyle: 'system', associateFootprint: true, associate3DModel: false },
  { operation: 'Offline Client Local Path', folderPath: %s, fileFormat: 'eprj3' });
return true;
"""
_NETLIST = """
for (let k = 0; k < 60; k++) { if (await eda.dmt_Project.waitForReady(undefined, 5000)) break; await new Promise(r => setTimeout(r, 250)); }
const [sheet] = await eda.dmt_Schematic.getAllSchematicsInfo(), tab = await eda.dmt_EditorControl.openDocument(sheet.page[0].uuid);
await eda.dmt_EditorControl.waitForDocumentReady(tab, patience);
await eda.sch_Document.waitForAllDocsConsistent();
const file = await eda.sch_ManufactureData.getNetlistFile('netlist', 'JLCEDA');
return file ? await file.text() : null;
"""


def bring(app: eda.Client, source: Path, folder: Path) -> dict[str, list[dict[str, str]]]:
    """导入一张图，→ {位号: [{引脚号: 网络}]}。"""
    session = app.call("open", "--headless", "true", timeout=120)["sessionId"]
    with eda.workspace() as temp:
        script = Path(temp) / "script.js"

        def execute(code: str, seconds: int) -> None:
            script.write_text(code, encoding="utf-8")
            app.call("invoke", "--session", session, "--code-file", str(script), "--timeout", str(seconds * 1000), timeout=seconds + 30)

        try:
            data = base64.b64encode(source.read_bytes()).decode()
            for at in range(0, len(data), PART):
                execute(_UPLOAD % json.dumps(data[at:at + PART]), 60)
            execute(_IMPORT % json.dumps(str(folder.resolve())), 240)
        finally:
            app.call("session", "close", "--session", session, "--destroy")
    index = next(folder.rglob("*.eprj3"), None)
    if index is None:
        raise eda.ClientError("导入以后没有生成工程")
    text = app.run(index, _NETLIST)
    found = defaultdict(list)
    for c in json.loads(text)["components"].values() if text else ():
        found[c["props"].get("Designator", "")].append({number: pin.get("net") or "" for number, pin in c["pinInfoMap"].items()})
    return found


def compare(design, board, found) -> dict:
    """导入的结果和 PcbDoc 对照。"""
    pads: dict[tuple[int, str], int | None] = {}
    for pad in board.pads:
        if pad.component is not None and pad.name and pads.get(key := (pad.component, pad.name)) is None:
            pads[key] = pad.net
    ours, theirs, lost, parts = {}, {}, [], 0
    sheet = design.schematic.pages[0].sheet
    called = Counter((p.designator.text if p.designator else "", p.number) for p in sheet.parts)
    for part in sheet.parts:
        comp = design.match.component.get((0, part.index))
        if comp is None or called[part.designator.text if part.designator else "", part.number] > 1:  # 位号重复的，分不清导进来的是哪一个，不比
            continue
        parts += 1
        here = found.get(part.designator.text if part.designator else "", [])
        for (c, name), net in pads.items():
            if c == comp and any(p.number == name for p in part.pins):  # 图上有这个引脚的焊盘
                key = c, name
                if not any(name in pins for pins in here):
                    lost.append(f"{board.components[c].designator}.{name}")
                    continue
                ours[key] = next(pins[name] for pins in here if name in pins) or key
                theirs[key] = net if net is not None else key
    left, right = defaultdict(set), defaultdict(set)
    for key in ours:
        left[ours[key]].add(key)
        right[theirs[key]].add(key)
    single = {key for key in ours if len(right[theirs[key]]) == 1}
    wrong = sorted(f"{board.components[c].designator}.{name}" for c, name in ours if left[ours[c, name]] - single != right[theirs[c, name]] - single)
    return {"parts": parts, "pins": len(ours) + len(lost), "lost": len(lost), "wrong": len(wrong), "examples": (lost + wrong)[:12]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cases", nargs="*", metavar="用例")
    parser.add_argument("--cases-file", default=ROOT / "tests" / "sheets.toml", type=Path)
    parser.add_argument("--dir", default=default_data_dir(), type=Path)
    args = parser.parse_args()
    out = ROOT / "out" / "client-import-sch"
    out.mkdir(parents=True, exist_ok=True)
    cases, rows = load_cases(args.cases_file), {}
    with eda.Client() as app:
        for case in (cases[i] for i in args.cases or cases):
            path = case.pcbdoc_path(args.dir)
            ready = path.is_file() and all(case.local_path(args.dir, f.to).is_file() for f in case.files)
            board = read_pcbdoc(path) if ready else None
            design = find_schematic(path, board)[0] if ready else None
            skipped = "PcbDoc 或者原理图没有下载" if not ready else "没有找到原理图" if design is None else "不止一张图" if len(design.schematic.pages) != 1 else "原设计没有同步" if design.match.different else ""
            if skipped:
                if args.cases:
                    print(case.id, case.title, f"跳过：{skipped}", flush=True)
                continue
            with tempfile.TemporaryDirectory(prefix="portproof-import-", ignore_cleanup_errors=True) as temp:
                try:
                    rows[case.id] = compare(design, board, bring(app, Path(design.schematic.pages[0].sheet.path), Path(temp)))
                except eda.ClientError as exc:
                    rows[case.id] = {"error": str(exc)[:200]}
            row = rows[case.id]
            print(case.id, case.title, row.get("error") or ("全部相同" if not row["lost"] and not row["wrong"] else f"{row['pins']} 个引脚，少了 {row['lost']} 个，接错 {row['wrong']} 个：{'、'.join(row['examples'][:6])}"), flush=True)
            (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    good = Counter("error" if "error" in r else "same" if not r["lost"] and not r["wrong"] else "different" for r in rows.values())
    print(f"{len(rows)} 块单张图的板子：全部相同 {good['same']} 块，有出入 {good['different']} 块，没有导进来 {good['error']} 块")
    return 0


if __name__ == "__main__":
    sys.exit(main())
