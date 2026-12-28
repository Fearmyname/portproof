"""阻焊、锡膏开窗。真实工程上的核对在 test_cases.py（与原厂的阻焊、锡膏 Gerber 逐个对照）。"""

import math
from dataclasses import replace

import pytest
from synthetic import MIL, build_cfb, gerber_text, pad_record, pad_sub6, prop_record, region_record, sample_pcbdoc, storage, via_record

from portproof.artwork import Source
from portproof.cfb import CompoundFile
from portproof.ir import Arc, CopperOpening, Fill, MaskSetting, Region, Rule, Track, Vertex
from portproof.masks import Masks, Opening, grown
from portproof.notes import Notes
from portproof.pcbdoc import read_compound
from portproof.precheck import load_sources, precheck
from portproof.shapes import copper_shape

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


def test_expansion_counted_from_the_edge_of_the_hole():
    """规则可以从孔边算起（SOLDERMASKFROMHOLE）：开窗的直径是孔径加两倍扩展量，与焊环多大无关（盲测 14 号）。"""
    hole = Rule("Vias", "SolderMaskExpansion", True, 0, "IsVia OR IsPad", params={"EXPANSION": "1mil", "SOLDERMASKFROMHOLE": "TRUE"})
    board = read(vias=[via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL)],
                 pads=[smd("smd", 100), smd("round", 200, layer=74, hole=10 * MIL), smd("oval", 300, layer=74, hole=10 * MIL)], rules=[*RULES, hole])
    board = replace(board, pads=[board.pads[0], *(replace(p, size_top=(30 * MIL, w * MIL), size_mid=(30 * MIL, w * MIL), size_bottom=(30 * MIL, w * MIL), shape_top="round", shape_mid="round",
                                                          shape_bottom="round") for p, w in zip(board.pads[1:], (30, 20)))])
    notes = Notes()
    masks = Masks(board, notes)
    assert masks.opening(board.vias[0]).solder == (-5 * MIL, -5 * MIL)  # 开窗 12 + 2 × 1 = 14，比焊环小
    assert masks.opening(board.pads[0]).solder == (MIL, MIL)  # 没有孔的，还是从铜皮边上算起
    assert masks.opening(board.pads[1]).solder == (-9 * MIL, -9 * MIL)  # 开窗 10 + 2 = 12
    assert {w.width for w in masks.windows() if w.kind == "via" and w.layer == 37} == {14 * MIL}
    assert masks.opening(board.pads[2]).solder == (MIL, MIL) and any("从孔边算起" in n for n in notes)  # 椭圆的没有见过实例，说明一下


def test_a_pad_can_count_its_own_expansion_from_the_hole():
    """手动的扩展量也可以从孔边算起，标志在焊盘自己的记录里（盲测 D26 的插座 P2）。"""
    drill = dict(layer=74, hole=10 * MIL, shape=1, size=(30 * MIL, 30 * MIL), solder=2 * MIL)
    slot = dict(layer=74, hole=10 * MIL, shape=1, size=(50 * MIL, 30 * MIL), solder=2 * MIL, sub6=pad_sub6(hole_shape=2, slot_length=30 * MIL))
    board = read(pads=[smd("ring", 100, **drill), smd("hole", 200, **drill, from_hole=True), smd("slot", 300, **slot, from_hole=True), smd("smd", 400, solder=2 * MIL, from_hole=True)])
    windows = {(board.pads[w.index].name, w.width // MIL, w.height // MIL) for w in Masks(board).windows() if w.layer == 37}
    assert windows == {("ring", 34, 34), ("hole", 14, 14), ("slot", 34, 14), ("smd", 24, 28)}  # 没有孔的从铜皮边上算起


def test_via_counts_from_the_hole_and_copper_off_the_hole_does_not():
    via = via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, solder=(MIL, MIL), from_hole=True)
    ring = dict(layer=74, hole=10 * MIL, shape=1, size=(30 * MIL, 30 * MIL), solder=2 * MIL, from_hole=True)
    board = read(vias=[via], pads=[smd("off centre", 100, **ring, sub6=pad_sub6(offset=(5 * MIL, 0)))])
    notes = Notes()
    windows = {w.kind: w.width // MIL for w in Masks(board, notes).windows() if w.layer == 37}
    assert windows == {"via": 14, "pad": 34} and any("不同心" in n for n in notes)  # 孔不在正中的不会算，要说明


def test_opening_of_a_pad_drawn_with_arcs():
    """半圆只有两个顶点，按顶点量出来的宽度是 0，锡膏扩展量不大于 0 时就会被当成缩没了。"""
    moon = [(100 * MIL, 400 * MIL, True, 100 * MIL, 500 * MIL, 100 * MIL, 270.0, 90.0), (100 * MIL, 600 * MIL)]
    regions = [region_record(moon, pad=0)]
    board = read(pads=[smd("moon", 100, solder=0, paste=-10 * MIL)], **storage("ShapeBasedRegions6", regions), **storage("Regions6", regions))
    pad = board.pads[0]
    assert pad.custom == ((1, 0),) and pad.copper_size(1, board.regions) == pytest.approx((100 * MIL, 200 * MIL), rel=1e-3)
    assert Masks(board).opening(pad) == Opening((0, 0), -10 * MIL)
    openings = {layer: Source(board).artwork(layer).area for layer in (37, 35)}
    assert openings[37] == pytest.approx(math.pi * 2.54**2 / 2, rel=1e-3) and 0 < openings[35] < openings[37]


def test_blind_via_opens_only_the_side_it_reaches():
    board = read(vias=[via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, span=span) for span in ((1, 32), (1, 39), (39, 32))])
    assert [(w.index, w.layer) for w in Masks(board).windows() if w.kind == "via"] == [(0, 37), (0, 38), (1, 37), (2, 38)]


def test_pad_drawn_on_the_mask_layer_and_tented_is_not_plotted():
    """盲测 D26 有两个画在顶层阻焊上的焊盘，又设了盖油，原厂文件里没有它们。"""
    board = read(pads=[smd("shown", 100, layer=37), smd("tented", 200, layer=37, tent=0x20), smd("other side", 300, layer=37, tent=0x40)])
    drawn = [p.label for p in Source(board).primitives(37)]
    assert drawn == ["焊盘 R1.shown", "焊盘 R1.other side"]


def test_scope_that_cannot_be_judged_falls_back_to_the_stored_value():
    union = [Rule("Union", "SolderMaskExpansion", True, 1, "InNamedUnion('U')", params={"EXPANSION": "9mil"}), RULES[1]]
    board = read(pads=[smd("1", 100)], rules=union)
    board = replace(board, pads=[replace(board.pads[0], mask=MaskSetting((3 * MIL, 3 * MIL), False))])
    notes = Notes()
    masks = Masks(board, notes)
    assert masks.default is None and masks.opening(board.pads[0]) == Opening((3 * MIL, 3 * MIL), 0)
    assert any("Union 没有采用" in n and "InNamedUnion" in n for n in notes)


def test_rule_without_an_expansion_is_not_used():
    percent = Rule("Percent", "PasteMaskExpansion", True, 1, "All", params={"PERCENT": "80"})
    notes = Notes()
    board = read(pads=[smd("1", 100)], rules=[RULES[0], percent])
    masks = Masks(board, notes)
    assert masks.default is None and masks.opening(board.pads[0]) == Opening((4 * MIL, 4 * MIL), 0)
    assert notes == {"开窗规则 Percent 没有参数 EXPANSION，没有采用": 1}


def test_paste_rule_given_as_a_share_of_the_area():
    """验收 V20 的 U9：锡膏规则写着面积缩小 12%，扩展量是 0。Altium 把算好的数存在焊盘里：1.8 × 1.5 mm 的焊盘每边缩 0.0506 mm。"""
    share = Rule("GNSS", "PasteMaskExpansion", True, 0, "InComponent('R1')", params={"EXPANSION": "0mil", "PERCENT": "-12.000000"})
    width, height, shrink = 708_661, 590_551, -19_939
    board = read(pads=[smd("1", 100, size=(width, height), stored=(4 * MIL, shrink)), smd("2", 300, size=(width, height))])  # 第二个 Altium 还没有算
    assert [p.mask.settled for p in board.pads] == [(True, True), (False, False)] and board.components[0].designator == "R1"
    for rules in ([*RULES, share], [RULES[0], replace(share, scope1="All")]):
        masks = Masks(replace(board, rules=rules))
        windows = [w for w in masks.windows() if w.layer == 35]
        assert [(w.width, w.height) for w in windows] == [(width + 2 * shrink, height + 2 * shrink)] * 2
        assert windows[0].width * windows[0].height / (width * height) == pytest.approx(0.88, abs=1e-5)
        assert [masks.opening(p).paste for p in board.pads] == [shrink] * 2 and not masks.notes


def test_the_stored_opening_wins_over_a_rule_we_misjudge():
    """按规则的开窗，Altium 算好的数也存在记录里。照规则算出来的不同，多半是规则里有不认识的写法：以存的为准，并且说一声。"""
    vias = [via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, stored=e) for e in (4 * MIL, 2 * MIL, -12 * MIL)]
    board = read(pads=[smd("same", 100, stored=(4 * MIL, 0)), smd("solder", 200, stored=(3 * MIL, 0)), smd("paste", 300, stored=(4 * MIL, -2 * MIL)), smd("tented", 400, stored=(-12 * MIL, 0), tent=0x60)], vias=vias)
    masks = Masks(board)
    assert [masks.opening(p) for p in board.pads] == [None, Opening((3 * MIL, 3 * MIL), 0), Opening((4 * MIL, 4 * MIL), -2 * MIL), Opening((None, None), 0)]
    assert [masks.opening(v) for v in board.vias] == [None, Opening((2 * MIL, 2 * MIL), 0), Opening((None, None), 0)]
    assert masks.notes == {"照规则算出来的开窗与文件里存的不同，按存的处理": 4}
    # 规则说顶面盖油，只有底面的数不同：不能把顶面也打开
    half = Rule("Vias", "SolderMaskExpansion", True, 0, "IsVia", params={"EXPANSION": "4mil", "ISTENTINGTOP": "TRUE", "ISTENTINGBOTTOM": "FALSE"})
    masks = Masks(read(vias=vias[1:2], rules=[*RULES, half]))
    assert masks.opening(masks.board.vias[0]) == Opening((None, 2 * MIL), 0)


def test_records_without_settings_follow_the_rule(tmp_path):
    board = read(pads=[smd("1", 1000)], vias=[])
    board = replace(board, pads=[replace(board.pads[0], mask=None)])
    assert Masks(board).opening(board.pads[0]) is None
    for name, size, function in (("t", "R,0.02000X0.02400", "Copper,L1,Top,Signal"), ("s", "R,0.02800X0.03200", "Soldermask,Top")):
        (tmp_path / f"{name}.gbr").write_text(gerber_text([(1000 * MIL, 500 * MIL, size)], file_function=function))
    check = next(c for c in precheck(board, load_sources(tmp_path)).checks if c.key == "openings")
    assert check.status == "pass", check.examples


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
    # 禁止布线的区域不输出到制造文件，带着开窗设置也不开窗：S2 有 7 块，原厂文件里都没有
    assert masks.on_copper("regions", replace(board.regions[0], keepout=True)) == []


def test_grown_region_gets_round_corners_and_its_holes_shrink():
    """Altium 放大铜皮的开窗时，拐角是圆的，与盲测 B5、B8 的原厂阻焊文件一致。"""
    ring = tuple(Vertex(x * MIL, y * MIL) for x, y in ((0, 0), (100, 0), (100, 60), (0, 60)))
    region = Region(0, 1, None, None, None, False, 0, ring, (tuple((x * MIL, y * MIL) for x, y in ((40, 20), (60, 20), (60, 40), (40, 40))),))
    assert grown(region, 0) == [region]
    (big,) = grown(region, 3 * MIL)
    xs, ys = [v.x / MIL for v in big.outline], [v.y / MIL for v in big.outline]
    assert (min(xs), min(ys), max(xs), max(ys)) == (-3, -3, 103, 63)
    assert min(math.hypot(x + 3, y + 3) for x, y in zip(xs, ys)) == pytest.approx(3 * (math.sqrt(2) - 1), abs=0.05)  # 离尖角最近的点在圆弧中间
    assert {(x // MIL, y // MIL) for x, y in big.holes[0]} == {(43, 23), (57, 23), (57, 37), (43, 37)}
    assert grown(replace(region, holes=()), -30 * MIL) == []


def test_growing_copper_that_crosses_itself():
    """8 字形的铜皮直接放大会少掉一半。"""
    eight = Region(0, 1, None, None, None, False, 0, tuple(Vertex(x * MIL, y * MIL) for x, y in ((0, 0), (100, 100), (0, 100), (100, 0))))
    parts = [copper_shape("regions", r, 1 / MIL) for r in grown(eight, 2 * MIL)]
    whole = copper_shape("regions", eight, 1 / MIL).buffer(2)
    assert sum(p.area for p in parts) == pytest.approx(whole.area, rel=1e-3)


def test_lines_and_fills_can_shrink_to_nothing():
    """缩过了头就是不开窗，不能翻过来（盲测 D38：1.25 × 1.7 mm 的填充设了 −5 mm，曾经写成 62 mm² 的锡膏）。"""
    line = Track(0, None, 1, None, None, 0, 0, 100 * MIL, 0, 10 * MIL)
    ring = Arc(0, None, 1, None, None, 0, 0, 10 * MIL, 0.0, 360.0, 20 * MIL)
    fill = Fill(0, 1, None, None, 60 * MIL, 40 * MIL, 0, 0, 30.0)
    assert [t.width // MIL for t in grown(line, 3 * MIL) + grown(line, -4 * MIL)] == [16, 2] and grown(line, -5 * MIL) == []
    (small,) = grown(fill, -5 * MIL)
    assert (small.x1, small.y1, small.x2, small.y2) == (5 * MIL, 5 * MIL, 55 * MIL, 35 * MIL) and grown(fill, -20 * MIL) == []
    # 半径和线宽一半相同的圆弧是实心的，变窄以后中间露出一个小洞（盲测 D23）
    (thin,) = grown(ring, -2 * MIL)
    assert len(copper_shape("arcs", ring).interiors) == 0 and len(copper_shape("arcs", thin).interiors) == 1


@pytest.mark.parametrize("change, differences, example", [
    ({}, 0, ""),
    ({"size": (29, 32)}, 2, "原厂文件多出 0.002"),  # 左右各宽 0.5 mil，超出 10 µm 的容差
    ({"drop": True}, 1, "原厂文件少了 0.5174 mm²，在过孔 #1"),
    ({"extra": True}, 1, "原厂文件多出"),
])
def test_precheck_compares_openings_with_the_mask_gerbers(tmp_path, change, differences, example):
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
    assert (check.status, check.details["layers"], check.details["differences"]) == ("fail" if differences else "pass", 2, differences), check.examples
    assert example in "".join(check.examples)


def test_rule_with_separate_expansions_for_the_two_sides():
    apart = Rule("Solder", "SolderMaskExpansion", True, 1, "All", params={"EXPANSION": "4mil", "EXPANSIONBOTTOM": "2mil", "USESEPARATEEXPANSIONS": "TRUE", "ISTENTINGTOP": "FALSE"})
    square = [(0, 0), (100 * MIL, 0), (100 * MIL, 50 * MIL), (0, 50 * MIL)]
    info = [prop_record({"PRIMITIVEINDEX": str(k), "PRIMITIVEOBJECTID": "Region", "TYPE": "Mask", "SOLDERMASKEXPANSIONMODE": "Rule", "PASTEMASKEXPANSIONMODE": "None"}) for k in (0, 1)]
    board = read(pads=[smd("1", 100), smd("2", 200, layer=32)], rules=[apart, RULES[1]],
                 **storage("ShapeBasedRegions6", [region_record(square), region_record(square, layer=32)]), **storage("ExtendedPrimitiveInformation", info))
    masks = Masks(board)
    assert masks.default == Opening((4 * MIL, 2 * MIL), 0) and [masks.opening(p) for p in board.pads] == [None, None]
    assert [(w.layer, w.expansion // MIL) for w in masks.windows() if w.kind == "pad" and w.layer in (37, 38)] == [(37, 4), (38, 2)]
    assert [masks.on_copper("regions", r) for r in board.regions] == [[(37, 4 * MIL)], [(38, 2 * MIL)]]
    assert Masks(replace(board, rules=[replace(apart, params={**apart.params, "USESEPARATEEXPANSIONS": "FALSE"}), RULES[1]])).default == Opening((4 * MIL, 4 * MIL), 0)
