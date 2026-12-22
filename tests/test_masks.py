"""阻焊、锡膏开窗。真实工程上的核对在 test_cases.py（与原厂的阻焊、锡膏 Gerber 逐个对照）。"""

from collections import Counter
from dataclasses import replace

import pytest
from synthetic import MIL, build_cfb, codepoints, gerber_text, pad_record, prop_record, region_record, sample_pcbdoc, storage, via_record

from portproof.cfb import CompoundFile
from portproof.ir import CopperOpening, MaskSetting, Region, Rule, Vertex
from portproof.masks import Masks, Opening, grown
from portproof.pcbdoc import read_compound
from portproof.precheck import load_sources, precheck

NEVER = -393_700_787  # Altium 用 −1000 mm 表示不开窗
RULES = [Rule("Solder", "SolderMaskExpansion", True, 1, "All", params={"EXPANSION": "4mil", "ISTENTINGTOP": "FALSE"}),
         Rule("Paste", "PasteMaskExpansion", True, 1, "All", params={"EXPANSION": "0mil"})]


def read(pads=(), vias=(), rules=RULES, **streams):
    board = read_compound(CompoundFile(build_cfb(sample_pcbdoc(**storage("Pads6", list(pads)), **storage("Vias6", list(vias)), **streams))))
    return replace(board, rules=rules) if rules is not None else board


def smd(name, x, **kw):
    return pad_record(name, net=0, component=0, x=x * MIL, y=500 * MIL, rotation=0.0, **kw)


def test_settings_are_read_from_the_records():
    board = read(
        pads=[smd("rule", 100), smd("manual", 200, solder=2 * MIL, paste=-3 * MIL), smd("split", 300, layer=74, hole=10 * MIL, solder=0, solder_bottom=5 * MIL),
              smd("tent", 400, layer=74, hole=10 * MIL, tent=0x20)],
        vias=[via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, solder=(MIL, NEVER)), via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, tent=0x60)])
    assert [p.mask for p in board.pads] == [
        MaskSetting((0, 0), False), MaskSetting((2 * MIL, 2 * MIL), True, -3 * MIL, True), MaskSetting((0, 5 * MIL), True), MaskSetting((0, 0), False, tented=(True, False))]
    assert [v.mask for v in board.vias] == [MaskSetting((MIL, NEVER), True), MaskSetting((0, 0), False, tented=(True, True))]


def test_only_objects_that_differ_from_the_default_rule_get_their_own_values():
    fine = Rule("U1", "SolderMaskExpansion", True, 0, "InNet('GND') AND IsVia", params={"EXPANSION": "1mil"})  # 优先于 All
    board = read(pads=[smd("rule", 100), smd("same", 200, solder=4 * MIL), smd("none", 300, solder=NEVER, paste=NEVER), smd("bottom", 400, layer=32, solder=0, solder_bottom=7 * MIL)],
                 vias=[via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL), via_record(net=1, x=0, y=0, diameter=24 * MIL, hole=12 * MIL),
                       via_record(net=1, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, tent=0x40)], rules=[*RULES, fine])
    masks = Masks(board)
    assert masks.default == Opening((4 * MIL, 4 * MIL), 0)
    assert [masks.opening(p) for p in board.pads] == [
        None, Opening((4 * MIL, 4 * MIL), 0),  # 手动设成与规则相同的，仍然写成手动值
        Opening((None, None), None), Opening((7 * MIL, 7 * MIL), 0)]  # 底层贴片焊盘只看底面
    assert [masks.opening(v) for v in board.vias] == [Opening((MIL, MIL), 0), None, Opening((4 * MIL, None), 0)]
    # 缩没了也是不开窗：20 × 24 的焊盘每边缩 10
    shrunk = read(pads=[smd("a", 100, paste=-10 * MIL), smd("b", 200, paste=-9 * MIL)])
    assert [Masks(shrunk).opening(p).paste for p in shrunk.pads] == [None, -9 * MIL]


def test_scope_that_cannot_be_judged_falls_back_to_the_stored_value():
    room = [Rule("Room", "SolderMaskExpansion", True, 1, "WithinRoom('R')", params={"EXPANSION": "9mil"}), RULES[1]]
    board = read(pads=[smd("1", 100)], rules=room)
    board = replace(board, pads=[replace(board.pads[0], mask=MaskSetting((3 * MIL, 3 * MIL), False))])
    notes = Counter()
    masks = Masks(board, notes)
    assert masks.default is None and masks.opening(board.pads[0]) == Opening((3 * MIL, 3 * MIL), 0)
    assert any("Room 没有采用" in n and "WithinRoom" in n for n in notes)


def test_rule_without_an_expansion_is_not_used():
    percent = Rule("Percent", "PasteMaskExpansion", True, 1, "All", params={"PERCENT": "80"})
    notes = Counter()
    board = read(pads=[smd("1", 100)], rules=[RULES[0], percent])
    masks = Masks(board, notes)
    assert masks.default is None and masks.opening(board.pads[0]) == Opening((4 * MIL, 4 * MIL), 0)
    assert notes == {"开窗规则 Percent 没有参数 EXPANSION，没有采用": 1}


def test_records_without_settings_follow_the_rule_and_are_not_prechecked(tmp_path):
    board = read(pads=[smd("1", 1000)], vias=[])
    board = replace(board, pads=[replace(board.pads[0], mask=None)])
    assert Masks(board).opening(board.pads[0]) is None
    pad = [(1000 * MIL, 500 * MIL, "R,0.02000X0.02400")]
    for name, function in (("t", "Copper,L1,Top,Signal"), ("s", "Soldermask,Top")):
        (tmp_path / f"{name}.gbr").write_text(gerber_text(pad, file_function=function))
    check = next(c for c in precheck(board, load_sources(tmp_path)).checks if c.key == "openings")
    assert check.status == "skip" and "没有开窗设置" in check.summary


def test_copper_shapes_with_their_own_openings():
    square = [(0, 0), (100 * MIL, 0), (100 * MIL, 50 * MIL), (0, 50 * MIL)]
    info = [prop_record({"PRIMITIVEINDEX": "0", "PRIMITIVEOBJECTID": "Region", "TYPE": "Mask", "SOLDERMASKEXPANSIONMODE": "Rule", "PASTEMASKEXPANSIONMODE": "None"}),
            prop_record({"PRIMITIVEINDEX": "1", "PRIMITIVEOBJECTID": "Region", "TYPE": "Mask", "SOLDERMASKEXPANSIONMODE": "Manual", "SOLDERMASKEXPANSION_MANUAL": "2mil",
                         "PASTEMASKEXPANSIONMODE": "Manual", "PASTEMASKEXPANSION_MANUAL": "0mil"}),
            prop_record({"PRIMITIVEINDEX": "9", "PRIMITIVEOBJECTID": "Region", "TYPE": "Mask"})]
    board = read(**storage("ShapeBasedRegions6", [region_record(square), region_record(square, layer=32)]), **storage("ExtendedPrimitiveInformation", info))
    assert board.copper_openings == [CopperOpening("regions", 0, "rule", None), CopperOpening("regions", 1, 2 * MIL, 0)]
    assert any("指向 Region 9" in w for w in board.warnings)
    masks = Masks(board)
    assert [masks.on_copper("regions", r) for r in board.regions] == [[(37, 4 * MIL)], [(38, 2 * MIL), (36, 0)]]
    assert masks.on_copper("fills", board.regions[0]) == []


def test_grown_region_keeps_sharp_corners_and_shrinks_holes():
    ring = tuple(Vertex(x * MIL, y * MIL) for x, y in ((0, 0), (100, 0), (100, 60), (0, 60)))
    region = Region(0, 1, None, None, None, False, 0, ring, (tuple((x * MIL, y * MIL) for x, y in ((40, 20), (60, 20), (60, 40), (40, 40))),))
    assert grown(region, 0) == [region]
    (big,) = grown(region, 3 * MIL)
    corners = {(v.x // MIL, v.y // MIL) for v in big.outline}
    assert corners == {(-3, -3), (103, -3), (103, 63), (-3, 63)} and {(x // MIL, y // MIL) for x, y in big.holes[0]} == {(43, 23), (57, 23), (57, 37), (43, 37)}
    assert grown(replace(region, holes=()), -30 * MIL) == []


@pytest.mark.parametrize("change, status, words", [
    ({}, "pass", "4 个开窗全部对上（顶层阻焊 3、顶层锡膏 1）"),
    ({"size": (29, 32)}, "fail", "形状或尺寸不同 1 个"),
    ({"drop": True}, "fail", "Gerber 里缺 1 个"),
    ({"extra": True}, "fail", "Gerber 多出 1 个"),
])
def test_precheck_pairs_openings_with_the_mask_gerbers(tmp_path, change, status, words):
    """顶层：一个按规则的贴片焊盘（20 × 24，扩 4）、一个手动扩 0 的通孔焊盘、一个不盖油的过孔；底层都盖油。"""
    board = read(pads=[smd("1", 1000), smd("2", 1500, layer=74, hole=10 * MIL, shape=1, size=(30 * MIL, 30 * MIL), solder=0, solder_bottom=NEVER)],
                 vias=[via_record(net=0, x=500 * MIL, y=500 * MIL, diameter=24 * MIL, hole=12 * MIL, tent=0x40)])
    at = lambda x, aperture: (x * MIL, 500 * MIL, aperture)
    rect = lambda w, h: f"R,{w / 1000:.5f}X{h / 1000:.5f}"
    circle = lambda d: f"C,{d / 1000:.5f}"
    copper = [at(1000, rect(20, 24)), at(1500, circle(30)), at(500, circle(24))]
    solder = [at(1000, rect(*change.get("size", (28, 32)))), at(1500, circle(30)), at(500, circle(32))]
    if change.get("drop"):
        solder.pop()
    if change.get("extra"):
        solder.append(at(1800, circle(32)))
    for name, flashes, function in (("t", copper, "Copper,L1,Top,Signal"), ("s", solder, "Soldermask,Top"), ("p", [at(1000, rect(20, 24))], "Paste,Top")):
        (tmp_path / f"{name}.gbr").write_text(gerber_text(flashes, file_function=function))
    check = next(c for c in precheck(board, load_sources(tmp_path)).checks if c.key == "openings")
    assert (check.status, words in check.summary) == (status, True), check.summary
