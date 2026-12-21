"""用 KiCad 导入同一批 PcbDoc，与迁证读取器的结果逐项对照（验收标准 T1）。

需要 KiCad 自带的 Python 模块 pcbnew，在装有 KiCad 的机器上运行，例如 CI 的 Ubuntu：

    PYTHONPATH=src python3 tools/kicad_crosscheck.py C1 C2 C3 C4 --json out/kicad-crosscheck.json

KiCad 只作为独立的参照，不随迁证分发，也不复用它的代码。

对照的项目：
  必须一致  网络、焊盘、过孔的数量，以及焊盘级网表（位号 + 焊盘号 → 网络）
  只作记录  器件（KiCad 会把不属于器件的焊盘各自包成一个封装）、铜层走线和圆弧
            （只算不属于器件、不属于铺铜、不是内电层边界线、不是禁止布线用的），以及铺铜
必须一致的项目有出入时退出码为 1。

KiCad 导入时有几种已知的转换，比对前先按迁证读出的数据算进去（C1–C4 上实测）：
  · 属于器件、接了网络的过孔，变成封装里的焊盘（C3 有 61 个，是芯片散热焊盘和安装孔周围的过孔；
    C4 的 4 个定位孔没接网络，仍是过孔）
  · 属于器件的顶层、底层铜皮区域，变成封装里的异形焊盘（C3 有 16 块）
  · 非金属化孔的焊盘号被清空，变成封装里不编号的孔，所以不参与网表比对；
    本来就没有编号的焊盘（例如基准点）同样不参与
  · 等长调节图案（SmartUnions 类型 4）里的走线和圆弧由 KiCad 重新生成，段数不同，
    两边都扣掉再比（C3 有 14 个图案，含 136 条走线、118 段圆弧）
  · 不属于铺铜和器件的铜皮区域变成铺铜区域（C4 有 518 块）；没有网络、也没灌出铜皮的铺铜不导入（C1 有 1 个）
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pcbnew

from portproof.cases import default_data_dir, load_cases
from portproof.ir import UNION_TUNING, Board, is_copper
from portproof.pcbdoc import read_pcbdoc

REQUIRED = ("nets", "pads", "vias", "netlist")


def kicad_version() -> str:
    for name in ("GetBuildVersion", "Version", "GetSemanticVersion"):
        func = getattr(pcbnew, name, None)
        if func:
            return str(func())
    return "unknown"


def load_with_kicad(path: Path):
    io_mgr = getattr(pcbnew, "PCB_IO_MGR", None) or pcbnew.IO_MGR
    kind = io_mgr.ALTIUM_DESIGNER
    try:
        board = pcbnew.LoadBoard(str(path), kind)
    except TypeError:
        board = io_mgr.FindPlugin(kind).LoadBoard(str(path), None)
    if board is None:
        raise RuntimeError(f"KiCad 没能导入 {path}")
    return board


NOTES: list[str] = []  # 读 KiCad 时遇到的接口问题，写进结果，便于排查


def generator_items(board) -> tuple[int, int, int] | None:
    """KiCad 等长调节图案（PCB_GENERATOR）的个数，以及其中的走线、圆弧段数；读不到时返回 None。

    不同版本的接口不一：先试遍历图案的成员，不行再逐条看走线所属的组。
    """
    try:
        generators = list(board.Generators())
    except Exception as exc:  # noqa: BLE001
        NOTES.append(f"Generators() 不可用：{exc!r}")
        return None
    if not generators:
        return 0, 0, 0
    try:
        tracks = arcs = 0
        for generator in generators:
            for item in generator.GetItems():
                kind = item.Type()
                tracks += kind == pcbnew.PCB_TRACE_T
                arcs += kind == pcbnew.PCB_ARC_T
        return len(generators), tracks, arcs
    except Exception as exc:  # noqa: BLE001
        NOTES.append(f"遍历 GetItems() 失败，改用 GetParentGroup()：{exc!r}")
    try:
        tracks = arcs = 0
        for item in board.GetTracks():
            if item.GetParentGroup() is None:
                continue
            kind = item.Type()
            tracks += kind == pcbnew.PCB_TRACE_T
            arcs += kind == pcbnew.PCB_ARC_T
        return len(generators), tracks, arcs
    except Exception as exc:  # noqa: BLE001
        NOTES.append(f"GetParentGroup() 也不可用：{exc!r}")
        return len(generators), None, None


def kicad_side(board) -> tuple[dict, dict]:
    tracks = arcs = vias = 0
    for item in board.GetTracks():
        kind = item.Type()
        if kind == pcbnew.PCB_VIA_T:
            vias += 1
        elif kind == pcbnew.PCB_ARC_T:
            arcs += 1
        elif kind == pcbnew.PCB_TRACE_T:
            tracks += 1
    footprints = list(board.GetFootprints())
    pins: dict[tuple[str, str], set] = {}
    for fp in footprints:
        reference = str(fp.GetReference())
        for pad in fp.Pads():
            pins.setdefault((reference, str(pad.GetNumber())), set()).add(str(pad.GetNetname()) or None)
    zones = list(board.Zones())
    generators = generator_items(board)
    counts = {
        "tuning_patterns": generators[0] if generators else None,
        "tuning_tracks": generators[1] if generators else None,
        "tuning_arcs": generators[2] if generators else None,
        "notes": list(NOTES),
        "nets": board.GetNetCount() - 1,  # 0 号网络是“无网络”
        "footprints": len(footprints),
        "pads": sum(len(fp.Pads()) for fp in footprints),
        "vias": vias,
        "tracks": tracks,
        "arcs": arcs,
        "zones": sum(1 for z in zones if not z.GetIsRuleArea()),
        "rule_areas": sum(1 for z in zones if z.GetIsRuleArea()),
    }
    return counts, pins


def our_side(board: Board) -> dict:
    tuning = {u.index for u in board.unions if u.kind == UNION_TUNING}

    def free_copper(item) -> bool:
        return (is_copper(item.layer) and item.component is None and item.polygon is None
                and not item.plane_border and not item.keepout and item.union not in tuning)

    def in_tuning(item) -> bool:
        return item.union in tuning and is_copper(item.layer)

    vias_to_pads = sum(1 for v in board.vias if v.component is not None and v.net is not None)
    regions_to_pads = sum(
        1 for r in board.regions if r.component is not None and r.layer in (1, 32) and not r.keepout and r.kind == 0
    )
    return {
        "nets": len(board.nets),
        "components": len(board.components),
        "free_pads": sum(1 for p in board.pads if p.component is None),
        "pads": len(board.pads),
        "vias": len(board.vias),
        "vias_to_pads": vias_to_pads,
        "regions_to_pads": regions_to_pads,
        "tracks": sum(1 for t in board.tracks if free_copper(t)),
        "arcs": sum(1 for a in board.arcs if free_copper(a)),
        "keepout_tracks": sum(1 for t in board.tracks if t.keepout) + sum(1 for a in board.arcs if a.keepout),
        "tuning_patterns": len({i.union for i in (*board.tracks, *board.arcs) if in_tuning(i)}),
        "tuning_tracks": sum(1 for t in board.tracks if in_tuning(t)),
        "tuning_arcs": sum(1 for a in board.arcs if in_tuning(a)),
        "polygons": len(board.polygons),
        "free_copper_regions": sum(
            1 for r in board.regions
            if r.polygon is None and r.component is None and is_copper(r.layer) and not r.keepout and r.kind == 0
        ),
        "unpoured_polygons": sum(
            1 for p in board.polygons
            if p.net is None and p.hatch and not any(r.polygon == p.index for r in board.regions)
        ),
    }


def compare_netlist(board: Board, kicad_pins: dict) -> dict:
    """按位号 + 焊盘号比较网络。KiCad 若用原理图位号，先换算成板上的位号再比。"""
    # 非金属化孔的焊盘号在 KiCad 里被清空，两边都不参与比对
    npth = {}
    for pad in board.pads:
        if pad.component is not None:
            key = (board.components[pad.component].designator, pad.name)
            npth[key] = npth.get(key, True) and pad.hole > 0 and not pad.plated
    # 没有编号的焊盘（例如基准点 FD1）无法按焊盘号对照，同样排除
    ours = {k: v for k, v in board.pad_netlist().items() if k[1] and not npth.get(k)}
    by_source = {c.source_designator: c.designator for c in board.components if c.source_designator != c.designator}
    designators = {c.designator for c in board.components}
    theirs: dict[tuple[str, str], str | None] = {}
    renamed = 0
    for (reference, number), nets in kicad_pins.items():
        if not number:
            continue  # 不编号的孔，以及由过孔、铜皮转成的焊盘
        if reference not in designators and reference in by_source:
            reference = by_source[reference]
            renamed += 1
        if reference not in designators:
            continue  # KiCad 为自由焊盘生成的封装，迁证的网表不含自由焊盘
        named = sorted(n for n in nets if n)
        theirs[(reference, number)] = named[0] if named else None
    differ = sorted(k for k in set(ours) | set(theirs) if ours.get(k, "<无>") != theirs.get(k, "<无>"))
    return {
        "pins": len(ours),
        "kicad_pins": len(theirs),
        "renamed_by_kicad": renamed,
        "differences": len(differ),
        "examples": [f"{d}.{p}：迁证 {ours.get((d, p), '<无此引脚>')}，KiCad {theirs.get((d, p), '<无此引脚>')}" for d, p in differ[:10]],
    }


def kicad_free(theirs: dict, key: str):
    """KiCad 的走线或圆弧数，扣掉等长调节图案里重新生成的；读不到调节图案时原样返回。"""
    inside = theirs.get(f"tuning_{key}")
    return theirs[key] - inside if inside is not None else theirs[key]


def check_case(case_id: str, path: Path) -> dict:
    board = read_pcbdoc(path)
    ours = our_side(board)
    NOTES.clear()
    theirs, pins = kicad_side(load_with_kicad(path))
    netlist = compare_netlist(board, pins)
    converted = ours["vias_to_pads"] + ours["regions_to_pads"]
    pads_label = "焊盘" + (f"（含 KiCad 由 {ours['vias_to_pads']} 个器件过孔、{ours['regions_to_pads']} 块器件铜皮转成的焊盘）" if converted else "")
    vias_label = "过孔" + (f"（不含转成焊盘的 {ours['vias_to_pads']} 个）" if ours["vias_to_pads"] else "")
    rows = [
        ("nets", "网络", ours["nets"], theirs["nets"]),
        ("pads", pads_label, ours["pads"] + converted, theirs["pads"]),
        ("vias", vias_label, ours["vias"] - ours["vias_to_pads"], theirs["vias"]),
        ("netlist", "焊盘级网表的引脚（不含非金属化孔）", netlist["pins"], netlist["kicad_pins"]),
        ("footprints", "器件（含自由焊盘）", ours["components"] + ours["free_pads"], theirs["footprints"]),
        ("tracks", "铜层走线（不含器件、铺铜、等长调节图案里的）", ours["tracks"], kicad_free(theirs, "tracks")),
        ("arcs", "铜层圆弧（同上）", ours["arcs"], kicad_free(theirs, "arcs")),
        ("tuning", "等长调节图案", ours["tuning_patterns"], theirs["tuning_patterns"]),
        ("zones", "铺铜区域（含 KiCad 由铜皮区域转成的，不含空铺铜）",
         ours["polygons"] + ours["free_copper_regions"] - ours["unpoured_polygons"], theirs["zones"]),
    ]
    result = {"case": case_id, "file": str(path), "ours": ours, "kicad": theirs, "netlist": netlist, "rows": []}
    for key, label, a, b in rows:
        same = a == b and (key != "netlist" or netlist["differences"] == 0)
        result["rows"].append({"key": key, "label": label, "portproof": a, "kicad": b, "same": same, "required": key in REQUIRED})
    return result


def render(result: dict) -> str:
    lines = [f"{result['case']}  {result['file']}"]
    for row in result["rows"]:
        mark = "一致" if row["same"] else ("不一致" if row["required"] else "有出入，待解释")
        lines.append(f"    {row['label']}：迁证 {row['portproof']}，KiCad {row['kicad']}  {mark}")
    lines += [f"    读取 KiCad 时的提示：{note}" for note in result["kicad"].get("notes", [])]
    netlist = result["netlist"]
    if netlist["renamed_by_kicad"]:
        lines.append(f"    KiCad 有 {netlist['renamed_by_kicad']} 个引脚用的是原理图位号，已换算成板上的位号再比")
    if netlist["differences"]:
        lines.append(f"    焊盘级网表有 {netlist['differences']} 处不同：")
        lines += [f"      · {e}" for e in netlist["examples"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用 KiCad 导入 PcbDoc，与迁证读取器的结果对照")
    parser.add_argument("cases", nargs="+", metavar="用例")
    parser.add_argument("--json", type=Path, help="把对照结果写成 JSON")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    cases = load_cases()
    print(f"KiCad {kicad_version()}")
    results = []
    for case_id in args.cases:
        case = cases[case_id.upper()]
        result = check_case(case.id, case.pcbdoc_path(default_data_dir()))
        print(render(result))
        results.append(result)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"kicad": kicad_version(), "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [r["case"] for r in results if any(row["required"] and not row["same"] for row in r["rows"])]
    if failed:
        print(f"必须一致的项目有出入：{'、'.join(failed)}")
        return 1
    print("网络、焊盘、过孔和焊盘级网表与 KiCad 导入结果全部一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
