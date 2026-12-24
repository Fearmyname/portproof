"""在真实工程 C1–C4 上核对读取器和写入器。数据按 tests/cases.toml 下载：portproof fetch；未下载的用例跳过。"""

import functools
import math
import os
from collections import Counter

import pytest

from portproof import eprj3, readback
from portproof.cases import check_expectations, default_data_dir, load_cases
from portproof.cli import main
from portproof.gerber import aperture_shape, parse_gerber
from portproof.ir import BOTTOM_LAYER, TOP_LAYER, UNITS_PER_MIL, from_mm
from portproof.masks import Masks
from portproof.pcbdoc import FRAMING, read_pcbdoc
from portproof.planes import plane_holes
from portproof.precheck import _iter_files, align, load_sources, precheck
from portproof.writer import LayerMap, convert

CASES = load_cases()
CORE = [c.id for c in CASES.values() if c.role == "core"]


@functools.cache
def _read(case_id):
    return read_pcbdoc(CASES[case_id].pcbdoc_path(default_data_dir()))


@pytest.fixture(params=CORE)
def case_board(request):
    case = CASES[request.param]
    if not case.pcbdoc_path(default_data_dir()).is_file():
        message = f"{case.id} 未下载，先运行 portproof fetch {case.id}"
        if os.environ.get("PORTPROOF_REQUIRE_CASES"):  # CI 里设置：缺数据算失败，不能悄悄跳过
            pytest.fail(message)
        pytest.skip(message)
    return case, _read(case.id)


def test_matches_manifest_expectations(case_board):
    case, board = case_board
    assert check_expectations(board, case.expect) == []


def test_record_counts_match_headers(case_board):
    _, board = case_board
    framed = [s for s in board.storages if s.name in FRAMING]
    mismatched = [(s.name, s.declared, s.parsed) for s in framed if s.parsed != s.declared]
    assert framed and mismatched == []
    assert board.warnings == []


def test_netlist_is_self_consistent(case_board):
    _, board = case_board
    assert board.pin_conflicts() == {}
    assert {p.net for p in board.pads if p.net is not None} == set(range(len(board.nets)))  # 每个网络都连着焊盘
    assert all((v.layer_start, v.layer_end) == (TOP_LAYER, BOTTOM_LAYER) for v in board.vias)  # 核心用例只有通孔


def test_classes_and_pairs_cross_check(case_board):
    _, board = case_board
    # Altium 自动维护的“板内器件”类用的是板上的位号，应该和读出的位号完全一致
    inside = next(c for c in board.classes if c.name == "Inside Board Components")
    assert set(inside.members) == {c.designator for c in board.components}
    nets = {n.name for n in board.nets}
    assert all(set(c.members) <= nets for c in board.classes_of("net"))
    assert all(d.positive is not None and d.negative is not None for d in board.diff_pairs)


def test_texts_come_from_utf16_copy(case_board):
    _, board = case_board
    assert board.texts and all(t.source == "unicode" for t in board.texts)


def test_inspect_command(case_board, capsys):
    case, _ = case_board
    assert main(["inspect", case.id]) == 0
    assert f"与 tests/cases.toml 中 {case.id} 的预期全部一致" in capsys.readouterr().out


def test_source_precheck(case_board):
    case, board = case_board
    gerber = case.local_path(default_data_dir(), "gerber")
    report = precheck(board, load_sources(gerber) if gerber.exists() else None)
    assert report.verdict == case.expect["precheck"], [f"{c.title}：{c.summary}" for c in report.checks]


def test_converts_to_eprj3_with_exact_readback(case_board):
    """写出的 .epcb2 自查无问题；按写入器的放置约定回读，焊盘级网表与源文件逐个一致，焊盘位置偏差不到 0.001 mil。"""
    _, board = case_board
    conv = convert(board, ms=1_700_000_000_000)
    docs = eprj3.loads(conv.files[f"pcb/{conv.pcb_title}.epcb2"])
    assert eprj3.check(docs) == []
    cmp = readback.compare(board, docs)
    assert cmp.ok, (cmp.net_diffs[:5], cmp.pads_missing, cmp.worst_offset)


# 原厂内电层负片：用例 → {Altium 层编号: 文件名结尾}
PLANES = {"C2": {39: ".GP1", 40: ".GP2"}, "C3": {39: "_Copper_Plane_1.gbr", 41: "_Copper_Plane_2.gbr", 40: "_Copper_Plane_3.gbr"}}


def test_plane_holes_match_the_fab_negatives(case_board):
    """按分区、网络和规则推出每个孔在内电层上的接法和挖掉的图案，与原厂负片上的闪光一一对应，不多不少。"""
    case, board = case_board
    assert (case.id in PLANES) == any(l.plane for l in board.layers)
    if case.id not in PLANES:
        return
    folder = case.local_path(default_data_dir(), "gerber")
    dx, dy = align(board, load_sources(folder))[0]
    texts = {name: data.decode("latin-1") for name, data in _iter_files(folder)}
    for layer, ending in PLANES[case.id].items():
        gerber = parse_gerber(next(t for n, t in texts.items() if n.endswith(ending)), ending)
        shapes = {code: aperture_shape(gerber, code) for code in gerber.apertures}
        found = [h for h in plane_holes(board, layer) if h.connect != "direct"]
        assert len(found) == len(gerber.flashes)
        near = {}
        for flash in gerber.flashes:
            near.setdefault((round((flash.x + dx) / 5000), round((flash.y + dy) / 5000)), []).append(flash)
        for h in found:
            width, height = (h.outer + h.slot, h.outer) if round(h.angle) % 180 == 0 else (h.outer, h.outer + h.slot)

            def same(flash):
                shape = shapes[flash.aperture]
                return ((shape.kind == "macro") == (h.connect == "relief") and math.hypot(flash.x + dx - h.x, flash.y + dy - h.y) <= from_mm(0.002)
                        and abs(shape.width - width) <= from_mm(0.002) and abs(shape.height - height) <= from_mm(0.002))

            cells = [near.get((round(h.x / 5000) + i, round(h.y / 5000) + j), []) for i in (-1, 0, 1) for j in (-1, 0, 1)]
            cell, flash = next(((c, f) for c in cells for f in c if same(f)), (None, None))
            assert flash is not None, (layer, h)
            cell.remove(flash)  # 一个闪光只能配一个孔


# 用例 → {内电层编号: (整层只有一个网络时的网络名, 接在这一层上的通孔焊盘数)}
PLANE_PADS = {"C2": {39: ("GND", 6), 40: ("GND", 6)}, "C3": {39: ("GND", 18), 41: ("", 0), 40: ("GND", 18)}}


def test_through_pads_are_hidden_only_on_planes_they_do_not_join(case_board):
    """接着某个内电层的焊盘如果写成隐藏，导出的铜皮照样是对的，但客户端一重建内电层它就断开，DRC 也不报。"""
    case, board = case_board
    planes = [l for l in board.layers if l.plane]
    assert {l.id: l.plane_net for l in planes} == {k: net for k, (net, _) in PLANE_PADS.get(case.id, {}).items()}
    if not planes:
        return
    assert all(l.pullback == 20 * UNITS_PER_MIL for l in planes)
    docs = convert(board).documents
    pcb = next(d for d in docs if d.doc_type == "PCB")
    layer_ids = LayerMap(board)
    attr = {(r.body["parentId"], r.body["key"]): r.body["value"] for r in pcb.records if r.type == "ATTR"}
    footprints = {d.uuid: [r.body for r in d.records if r.type == "PAD" and r.body["hole"]] for d in docs if d.doc_type == "FOOTPRINT"}
    written = {(attr[parent, "Designator"], pad["num"]): pad for (parent, key), uuid in attr.items() if key == "Footprint" for pad in footprints[uuid]}
    pads = {p.index: p for p in board.pads}
    for layer in planes:
        joined = 0
        for hole in (h for h in plane_holes(board, layer.id) if h.kind == "pad"):
            pad, code = pads[hole.index], layer_ids(layer.id)
            body = written[board.components[pad.component].designator, pad.name]
            assert (code in body["unusedInnerLayers"]) == (hole.connect == "clear"), (pad.name, hole)
            assert (code in [s["startLayer"] for s in body["specialPad"]]) == (hole.connect != "clear"), (pad.name, hole)
            joined += hole.connect != "clear"
        assert joined == PLANE_PADS[case.id][layer.id][1]


# 用例 → 顶层阻焊、底层阻焊、顶层锡膏、底层锡膏上焊盘和过孔的开窗数
OPENINGS = {"C1": (172, 47, 125, 0), "C2": (124, 65, 59, 0), "C3": (411, 242, 441, 210)}


def test_openings_match_the_fab_masks(case_board):
    """每个焊盘、过孔的阻焊和锡膏开窗，与原厂文件逐层相减没有差别。"""
    case, board = case_board
    if case.id not in OPENINGS:
        return
    check = next(c for c in precheck(board, load_sources(case.local_path(default_data_dir(), "gerber"))).checks if c.key == "openings")
    assert (check.status, check.details["layers"], check.details["absent"]) == ("pass", 4, []), check.summary
    counts = Counter(w.layer for w in Masks(board).windows())
    assert tuple(counts[k] for k in (37, 38, 35, 36)) == OPENINGS[case.id]
