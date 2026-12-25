import math
import struct
from dataclasses import replace

import pytest
from synthetic import (
    MIL,
    RESISTOR_DESCRIPTION,
    arc_record,
    build_cfb,
    codepoints,
    fill_record,
    pad_record,
    track_record,
    via_record,
    pad_sub6,
    wide_strings,
    prop_record,
    region_record,
    sample_pcbdoc,
    storage,
    text_record,
    u32,
)

from portproof.artwork import Source
from portproof.cases import check_expectations
from portproof.cfb import CompoundFile
from portproof.ir import NO_LAYER, Dielectric, flatten, layer_from_v7, mm, polygon_area
from portproof.pcbdoc import PcbDocError, Props, _dielectric, _layer_stack, detect_codepage, read_compound, split_wide_strings
from portproof.writer import convert


def read(streams: dict[str, bytes], **kwargs):
    return read_compound(CompoundFile(build_cfb(streams)), "synthetic.PcbDoc", **kwargs)


def test_reads_sample_board():
    board = read(sample_pcbdoc())
    assert [(l.id, l.name, l.plane) for l in board.layers] == [(1, "Top", False), (39, "GND Plane", True), (32, "Bottom", False)]
    assert board.layers[0].copper_thickness == 14 * MIL // 10
    assert board.format_version == "Release 20.0"
    assert [(v.x, v.y) for v in board.outline] == [(0, 0), (2000 * MIL, 0), (2000 * MIL, 1000 * MIL), (0, 1000 * MIL)]
    assert board.summary()["outline"]["bbox_mm"] == [50.8, 25.4]

    assert [n.name for n in board.nets] == ["GND", "VCC"]
    r1 = board.components[0]
    assert (r1.designator, r1.footprint, r1.layer, r1.rotation) == ("R1", "R0402", "TOP", 90.0)
    assert (r1.x, r1.y) == (1000 * MIL, 500 * MIL)
    assert r1.description == RESISTOR_DESCRIPTION

    assert board.pad_netlist() == {("R1", "1"): "GND", ("R1", "2"): "VCC"}  # 安装孔焊盘不属于器件，不进网表
    assert board.pin_conflicts() == {}
    pad = board.pads[1]
    assert (pad.name, pad.x, pad.size_top, pad.shape_top, pad.plated, pad.rotation) == ("2", 1020 * MIL, (20 * MIL, 24 * MIL), "rect", True, 90.0)
    assert (pad.shape_bottom, pad.size_bottom, pad.hole_shape, pad.stack_mode) == ("rect", (20 * MIL, 24 * MIL), "", 0)
    assert board.pads[2].component is None and board.pads[2].hole == 100 * MIL

    via = board.vias[0]
    assert (via.net, via.diameter, via.hole, via.layer_start, via.layer_end, via.component) == (0, 24 * MIL, 12 * MIL, 1, 32, None)
    assert round(mm(via.hole), 4) == 0.3048

    signal, border = board.tracks
    assert (signal.net, signal.layer, signal.x2, signal.width, signal.plane_border) == (1, 1, 1500 * MIL, 10 * MIL, False)
    assert (border.layer, border.net, border.polygon, border.plane_border) == (39, None, None, True)
    arc = board.arcs[0]
    assert (arc.layer, arc.radius, arc.start_angle, arc.end_angle, arc.width) == (32, 50 * MIL, 0.0, 180.0, 8 * MIL)

    designator, chinese = board.texts
    assert (designator.text, designator.is_designator, designator.component) == ("R1", True, 0)
    assert (chinese.text, chinese.source, chinese.legacy_lossy) == ("排针", "unicode", False)
    assert (designator.mirrored, designator.stroke_width, designator.font_type) == (False, 10 * MIL, 0)
    assert (chinese.layer, chinese.mirrored, chinese.stroke_width, chinese.font_type) == (34, True, 4 * MIL, 1)
    assert board.origin == (100 * MIL, 50 * MIL)
    assert (r1.name_on, r1.comment_on) == (True, False)

    assert (board.codepage, board.codepage_source) == ("gbk", "detected")
    assert board.counts() == {
        "nets": 2,
        "components": 1,
        "pads": 3,
        "through_hole_pads": 1,
        "pins": 2,
        "vias": 1,
        "blind_vias": 0,
        "tracks": 2,
        "arcs": 1,
        "texts": 2,
        "fills": 0,
        "regions": 0,
        "polygons": 0,
        "rules": 2,
        "classes": 3,
        "differential_pairs": 1,
    }
    assert all(s.consistent for s in board.storages if s.parsed is not None)
    assert board.warnings == []


def test_pad_shapes_from_sub6():
    pads = [
        pad_record("1", net=0, component=0, x=0, y=0, shape=1, size=(40 * MIL, 20 * MIL), sub6=pad_sub6(alt_shape=9, radius=50)),
        pad_record("2", net=1, component=0, x=100 * MIL, y=0, shape=1, size=(30 * MIL, 30 * MIL)),
        pad_record("3", net=1, component=0, x=200 * MIL, y=0, hole=20 * MIL, layer=74, shape=1, size=(40 * MIL, 80 * MIL),
                   sub6=pad_sub6(hole_shape=2, slot_length=60 * MIL, slot_rotation=90.0)),
    ]
    rounded, round_pad, slot = read(sample_pcbdoc(**storage("Pads6", pads))).pads
    assert (rounded.shape_top, rounded.shape_bottom, rounded.corner_radius) == ("rounded_rect", "rounded_rect", (50, 50, 50))
    assert rounded.on_side(1) == ("rounded_rect", (40 * MIL, 20 * MIL), 5 * MIL)  # 50% × 短边的一半
    assert (round_pad.shape_top, round_pad.corner_radius, round_pad.hole_shape) == ("round", (0, 0, 0), "")
    assert (slot.hole_shape, slot.slot_length, slot.slot_rotation) == ("slot", 60 * MIL, 90.0)


def test_regions_fills_and_polygons():
    r = 50 * MIL  # 一角是半径 50 mil 的四分之一圆
    rounded = [
        (0, 0),
        (100 * MIL, 0),
        (100 * MIL, 50 * MIL, True, 50 * MIL, 50 * MIL, r, 0.0, 90.0),  # 从这里到下一个顶点是圆弧
        (50 * MIL, 100 * MIL),
        (0, 100 * MIL),
    ]
    hole = [(20 * MIL, 20 * MIL), (40 * MIL, 20 * MIL), (40 * MIL, 40 * MIL), (20 * MIL, 40 * MIL)]
    regions = [
        region_record(rounded, polygon=0, holes=[hole]),
        region_record(hole, layer=32, net=1, component=0, keepout=True),
    ]
    polygon = prop_record({
        "NAME": "71,78,68,95,80", "LAYER": "TOP", "NET": "0", "HATCHSTYLE": "Solid", "POURINDEX": "3",
        "REMOVEDEAD": "TRUE", "KIND0": "0", "VX0": "0mil", "VY0": "0mil", "KIND1": "0", "VX1": "100mil", "VY1": "0mil",
        "KIND2": "0", "VX2": "100mil", "VY2": "100mil",
    })
    streams = sample_pcbdoc(
        **storage("ShapeBasedRegions6", regions),
        **storage("Regions6", [region_record(rounded, shape_based=False), region_record(hole, shape_based=False)]),
        **storage("Polygons6", [polygon]),
        **storage("Fills6", [fill_record(layer=33, x1=0, y1=0, x2=10 * MIL, y2=40 * MIL, rotation=270.0, component=0),
                             fill_record(layer=1, x1=0, y1=0, x2=10 * MIL, y2=40 * MIL, keepout=True)]),
    )
    board = read(streams)
    pour, keepout = board.regions
    assert (pour.layer, pour.polygon, pour.net, board.region_net(pour), pour.keepout) == (1, 0, None, 0, False)
    assert len(pour.outline) == 5 and pour.outline[2].arc  # 闭合用的重复顶点已去掉
    assert pour.holes == (tuple(hole),)
    area = polygon_area(flatten(pour.outline))
    assert abs(area - (100 * MIL * 100 * MIL - (1 - math.pi / 4) * r * r)) < 1e-4 * area
    assert (keepout.layer, keepout.net, keepout.component, keepout.keepout) == (32, 1, 0, True)
    poly = board.polygons[0]
    assert (poly.name, poly.layer, poly.net, poly.hatch, poly.pour_index) == ("GND_P", 1, 0, "Solid", 3)
    assert len(poly.outline) == 3 and poly.settings["REMOVEDEAD"] == "TRUE"
    fill = board.fills[0]
    assert (fill.layer, fill.component, fill.x2, fill.y2, fill.rotation) == (33, 0, 10 * MIL, 40 * MIL, 270.0)
    assert [f.keepout for f in board.fills] == [False, True] and board.summary()["pours"]["keepout_fills"] == 1
    assert board.counts()["regions"] == 2 and board.warnings == []


def test_dielectrics_between_the_copper_layers():
    text = "|LAYER1NEXT=39|LAYER1COPTHICK=1.4mil|LAYER1DIELMATERIAL=2116\r|LAYER1DIELHEIGHT=0.12mm|LAYER1DIELCONST= 4.450|LAYER39NEXT=32|LAYER39COPTHICK=0.7mil|LAYER39DIELHEIGHT=0mil|LAYER32NEXT=0|LAYER32COPTHICK=1.4mil|LAYER32DIELHEIGHT=12.6mil|TOPMATERIAL=SM|TOPHEIGHT=1mil|TOPCONST=4"
    top, plane, bottom = _layer_stack(Props(text.encode()), "gbk", [])
    assert top.below == Dielectric("2116", round(0.12 / 0.0254 * MIL), 4.45) and plane.below is None and bottom.below is None  # 没有写厚度的不算；底层下面没有介质
    assert _dielectric(Props(text.encode()), "TOP", "gbk") == Dielectric("SM", MIL, 4.0) and _dielectric(Props(text.encode()), "BOTTOM", "gbk") is None
    assert [_dielectric(Props(f"|TOPMATERIAL=SM|TOPHEIGHT={odd}|TOPCONST=4".encode()), "TOP", "gbk") for odd in ("", "12,6mil", "?")] == [None] * 3  # 写得不合规的算没有写，不能因此读不了整块板子


def test_a_shelved_pour_is_on_no_layer():
    """加测 X52：两个铺铜都搁置着，铜皮还在文件里，原厂文件里没有。"""
    square = [(0, 0), (100 * MIL, 0), (100 * MIL, 100 * MIL), (0, 100 * MIL)]
    corners = {f"{a}{k}": f"{v // MIL}mil" for k, point in enumerate(square) for a, v in zip(("VX", "VY"), point)} | {f"KIND{k}": "0" for k in range(4)}
    pour = lambda shelved: prop_record({"NAME": "71", "LAYER": "TOP", "NET": "0", "HATCHSTYLE": "Solid", "SHELVED": shelved, **corners})
    regions = [region_record(square, polygon=0), region_record(square, polygon=1), region_record(square, layer=32)]
    track = track_record(net=0, layer=1, start=(0, 0), end=(MIL, 0), width=MIL, polygon=0)
    board = read(sample_pcbdoc(**storage("ShapeBasedRegions6", regions), **storage("Regions6", regions), **storage("Polygons6", [pour("TRUE"), pour("FALSE")]), **storage("Tracks6", [track])))
    assert [(q.shelved, q.layer) for q in board.polygons] == [(True, None), (False, 1)] and board.polygons[1].name
    assert [r.layer for r in board.regions] == [NO_LAYER, 1, 32] and [t.layer for t in board.tracks] == [NO_LAYER] and board.warnings == []
    assert len(Source(board).primitives(1)) == len(Source(replace(board, regions=board.regions[1:2], tracks=[])).primitives(1))
    conversion = convert(board)
    pcb = next(d for d in conversion.documents if d.doc_type == "PCB")
    assert [r.body["name"] for r in pcb.records if r.type == "POUR"] == [board.polygons[1].name] and sum(r.type == "FILL" for r in pcb.records) == 1  # 底层那块不属于铺铜，照写
    assert any("搁置（Shelve）的铺铜没有写出" in n and k == 1 for n, k in conversion.notes.items()) and not any("网格状" in n for n in conversion.notes)


def test_the_planes_a_hole_joins_are_read_from_the_file():
    """过孔第 58 字节、焊盘第 94 字节起的位图，一位一个内电层。老文件里全是 0 的，是没有记，不是都不连。"""
    vias = lambda *planes: [via_record(net=0, x=0, y=k * MIL, diameter=20 * MIL, hole=10 * MIL, planes=v) for k, v in enumerate(planes)]
    pads = [pad_record("1", net=0, component=0xFFFF, x=0, y=0, hole=30 * MIL, layer=74, planes=2)]
    board = read(sample_pcbdoc(**storage("Vias6", vias(1, 0)), **storage("Pads6", pads)))
    assert [v.planes for v in board.vias] == [1, 0] and board.pads[0].planes == 2
    bare = [pad_record("1", net=0, component=0xFFFF, x=0, y=0, hole=30 * MIL, layer=74, planes=0)]
    old = read(sample_pcbdoc(**storage("Vias6", vias(0, 0)), **storage("Pads6", bare)))
    assert [v.planes for v in old.vias] == [None, None] and old.pads[0].planes is None
    mixed = read(sample_pcbdoc(**storage("Vias6", vias(1, 0)), **storage("Pads6", bare)))  # 过孔记了，这个版本就是记的，焊盘的 0 是真的没有连
    assert [v.planes for v in mixed.vias] == [1, 0] and mixed.pads[0].planes == 0


def test_lines_drawn_by_a_pour_take_its_net():
    """铺铜画出来的线自己不写网络：加测 X56“无填充”的铺铜，盲测 B2 网格状的铺铜。写成没有网络的，重灌时别的铜会绕开它，整片地都和焊盘断开。"""
    corners = {f"{a}{k}": f"{v}mil" for k, point in enumerate(((0, 0), (100, 0), (100, 100), (0, 100))) for a, v in zip(("VX", "VY"), point)} | {f"KIND{k}": "0" for k in range(4)}
    lines = [track_record(net=n, layer=1, start=(0, 0), end=(MIL, 0), width=MIL, polygon=p) for n, p in ((0xFFFF, 0), (0xFFFF, 0xFFFF), (1, 0))]
    board = read(sample_pcbdoc(**storage("Polygons6", [prop_record({"NAME": "71", "LAYER": "TOP", "NET": "0", "HATCHSTYLE": "None", **corners})]), **storage("Tracks6", lines)))
    assert [t.net for t in board.tracks] == [0, None, 1]


def test_region_record_with_trailing_bytes_is_an_error():
    square = [(0, 0), (MIL, 0), (MIL, MIL)]
    record = bytearray(region_record(square))
    record += b"\0" * 4
    struct.pack_into("<I", record, 1, len(record) - 5)  # 子记录长度跟着改
    with pytest.raises(PcbDocError, match="还剩 4 字节"):
        read(sample_pcbdoc(**storage("ShapeBasedRegions6", [bytes(record)])))


def test_component_vias_and_keepout_tracks():
    vias = [via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, component=0)]
    tracks = [track_record(net=0xFFFF, layer=1, start=(0, 0), end=(MIL, 0), width=MIL, keepout=True)]
    board = read(sample_pcbdoc(**storage("Vias6", vias), **storage("Tracks6", tracks)))
    assert board.vias[0].component == 0  # 例如芯片散热焊盘下的过孔
    assert board.tracks[0].keepout and not board.tracks[0].plane_border


def test_v7_layer_names():
    names = {"TOP": 1, "MID3": 4, "BOTTOM": 32, "PLANE2": 40, "TOPPASTE": 35, "KEEPOUT": 56, "MECHANICAL15": 71, "MULTILAYER": 74}
    assert {name: layer_from_v7(name) for name in names} == names
    assert layer_from_v7("MID31") is None and layer_from_v7("FOO") is None


def test_rules_classes_and_pairs():
    board = read(sample_pcbdoc())
    width, gap = board.rules
    assert (width.kind, width.enabled, width.priority, width.scope1) == ("Width", True, 1, "All")
    assert width.params == {"MINLIMIT": "6mil", "MAXLIMIT": "50mil", "PREFEREDWIDTH": "10mil"}  # 元数据（SELECTION 等）不进 params
    assert (gap.kind, gap.enabled, gap.scope2, gap.params) == ("Clearance", False, "InNet('GND')", {"GAP": "8mil"})
    assert [(c.name, c.kind, c.members, c.builtin) for c in board.classes] == [
        ("All Nets", "net", (), True),
        ("Power", "net", ("GND", "VCC"), False),
        ("Inside Board Components", "component", ("R1",), False),
    ]
    assert [c.name for c in board.classes_of("net")] == ["Power"]
    pair = board.diff_pairs[0]
    assert (pair.name, board.net_name(pair.positive), board.net_name(pair.negative)) == ("PAIR", "VCC", "GND")
    summary = board.summary()
    assert summary["rules"] == {"total": 2, "enabled": 1, "by_kind": {"Clearance": 1, "Width": 1}}
    assert summary["differential_pairs"] == [{"name": "PAIR", "positive": "VCC", "negative": "GND"}]


def test_unknown_diff_pair_net_is_a_warning():
    pair = prop_record({"NAME": "P", "POSITIVENETNAME": "X", "NEGATIVENETNAME": "GND"})
    board = read(sample_pcbdoc(**storage("DifferentialPairs6", [pair])))
    assert board.diff_pairs[0].positive is None and board.diff_pairs[0].negative == 0
    assert board.warnings == ["差分对 P：网络 X 或 GND 不存在"]


def test_board_designator_comes_from_designator_text():
    # 原理图位号是 R1，板上的位号文字改成了 RFB：网表和位号都以板上的为准
    streams = sample_pcbdoc(**{"WideStrings6/Data": wide_strings([(0, "RFB"), (1, "排针")])})
    board = read(streams)
    r1 = board.components[0]
    assert (r1.designator, r1.source_designator) == ("RFB", "R1")
    assert set(board.pad_netlist()) == {("RFB", "1"), ("RFB", "2")}


def test_expectation_check_reports_each_difference():
    board = read(sample_pcbdoc())
    good = {"copper_ids": [1, 39, 32], "codepage": "gbk", "counts": {"pads": 3, "vias": 1}, "strings": ["排针", "10kΩ"]}
    assert check_expectations(board, good) == []
    bad = {"copper_ids": [1, 32], "counts": {"pads": 4}, "strings": ["不存在"]}
    problems = check_expectations(board, bad)
    assert len(problems) == 3 and "pads：应为 4，实际 3" in problems


def test_lossy_legacy_copy_falls_back_to_unicode():
    component = prop_record(
        {
            "SOURCEDESIGNATOR": "R1",
            "SOURCEDESCRIPTION": b"10kO \xb11%",  # 西文 Windows 的 8 位副本：Ω 被写成 O
            "UNICODE": "EXISTS",
            "UNICODE__SOURCEDESCRIPTION": codepoints("10kΩ ±1%"),
        }
    )
    streams = sample_pcbdoc(**storage("Components6", [component]))
    del streams["Texts6/Header"], streams["Texts6/Data"]
    board = read(streams)
    assert board.components[0].description == "10kΩ ±1%"
    assert (board.codepage, board.codepage_source) == ("cp1252", "default")
    assert (board.unicode_props, board.lossy_props) == (1, 1)


def test_codepage_can_be_given():
    board = read(sample_pcbdoc(), codepage="big5")
    assert (board.codepage, board.codepage_source) == ("big5", "given")
    assert board.texts[1].text == "排针"  # Unicode 副本不受代码页影响
    assert board.texts[1].legacy_lossy


def test_header_mismatch_is_a_warning():
    board = read(sample_pcbdoc(**{"Vias6/Header": u32(5)}))
    vias = next(s for s in board.storages if s.name == "Vias6")
    assert (vias.declared, vias.parsed, vias.consistent) == (5, 1, False)
    assert board.warnings == ["Vias6：解析出 1 条，Header 声明 5 条"]


def test_out_of_range_net_index_is_an_error():
    streams = sample_pcbdoc(**storage("Pads6", [pad_record("1", net=7, component=0, x=0, y=0)]))
    with pytest.raises(PcbDocError, match="Pads6 第 1 条：网络索引 7 越界"):
        read(streams)


def test_truncated_record_is_an_error():
    streams = sample_pcbdoc()
    streams["Tracks6/Data"] = streams["Tracks6/Data"][:-3]
    with pytest.raises(PcbDocError, match="Tracks6 第 2 条"):
        read(streams)


def test_wrong_record_type_is_an_error():
    streams = sample_pcbdoc()
    streams["Vias6/Data"] = b"\x04" + streams["Vias6/Data"][1:]
    with pytest.raises(PcbDocError, match="类型字节是 0x04，应为 0x03"):
        read(streams)


def test_unparsed_optional_storage_only_warns():
    streams = sample_pcbdoc(**{"Fills6/Header": u32(1), "Fills6/Data": b"\x06\x09\x00"})
    board = read(streams)
    fills = next(s for s in board.storages if s.name == "Fills6")
    assert fills.parsed is None and "Fills6" in board.warnings[0]


def test_layer_chain_must_reach_bottom_without_loops():
    looped = prop_record({"LAYER1NEXT": "39", "LAYER39NEXT": "1"})
    with pytest.raises(PcbDocError, match="成环"):
        read(sample_pcbdoc(**storage("Board6", [looped])))
    broken = prop_record({"LAYER1NEXT": "39", "LAYER39NEXT": "0"})
    with pytest.raises(PcbDocError, match="中断"):
        read(sample_pcbdoc(**storage("Board6", [broken])))
    not_copper = prop_record({"LAYER1NEXT": "57"})
    with pytest.raises(PcbDocError, match="非铜层"):
        read(sample_pcbdoc(**storage("Board6", [not_copper])))


def test_requires_board6():
    with pytest.raises(PcbDocError, match="缺少 Board6"):
        read({"Foo/Data": b"x"})


def test_props_value_precedence_and_units():
    props = Props(
        b"|name=legacy|%UTF8%NAME=" + "中文".encode("utf-8") + b"|UNICODE=EXISTS|UNICODE__DESC=" + codepoints("Ω𝛀").encode()
        + b"|DESC=O?|X=1.5mm|Y=-2.5mil|Z= 7 |FLAG=TRUE|BAD=abc\0"
    )
    assert props.text("name") == "中文"  # 键不区分大小写，%UTF8% 优先于 8 位副本
    assert props.text("DESC") == "Ω𝛀"  # UNICODE__ 优先，代理对也能还原
    assert sorted(props.unicode_keys()) == ["DESC", "NAME"]
    assert props.length("X") == round(1.5 / 0.0254 * MIL)
    assert props.length("Y") == -25_000
    assert (props.int("Z"), props.bool("FLAG"), props.int("MISSING", 9)) == (7, True, 9)
    with pytest.raises(PcbDocError, match="无法解析长度"):
        props.length("BAD")


def test_detect_codepage():
    assert detect_codepage([("排针", "排针".encode("gbk"))]) == ("gbk", 1)
    assert detect_codepage([("±1%", b"\xb11%")]) == ("cp1252", 1)
    assert detect_codepage([("10kΩ", b"10kO"), ("R1", b"R1")]) == (None, 0)  # 没有含非 ASCII 字节的样本


# ---- 盲测的板子上才出现的写法 ----


def test_empty_texts_take_no_room():
    """空文本的字节数写着 2，后面却没有数据。原来当成有数据，20 块板里有 8 块因此读不了。"""
    data = struct.pack("<II", 0, 2) + struct.pack("<II", 1, 6) + "AB\0".encode("utf-16-le") + struct.pack("<II", 2, 2)
    assert split_wide_strings(data) == [(0, ""), (1, "AB"), (2, "")]


def test_copper_off_the_hole_and_removed_rings():
    pads = [pad_record("1", net=0, component=0, x=100 * MIL, y=100 * MIL, hole=20 * MIL, layer=74, rotation=90.0, sub6=pad_sub6(offset=(30 * MIL, 10 * MIL), hidden=(2, 5))),
            pad_record("2", net=0, component=0, x=0, y=0, sub6=pad_sub6())]
    board = read(sample_pcbdoc(**storage("Pads6", pads), **storage("Vias6", [via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, hidden=(3,))])))
    shifted, plain = board.pads
    assert [shifted.centre(side) for side in (1, 2, 32)] == [(90 * MIL, 130 * MIL)] * 3  # 偏移随焊盘转
    assert shifted.hidden == {2, 5} and board.vias[0].hidden == {3}
    assert (plain.offsets, plain.hidden, plain.centre(1)) == ((), frozenset(), (0, 0))


def test_pads_on_other_layers_are_drawings():
    board = read(sample_pcbdoc(**storage("Pads6", [pad_record("1", net=0, component=0, x=0, y=0), pad_record("2", net=1, component=0, x=0, y=0, hole=20 * MIL, layer=33),
                                                   pad_record("3", net=1, component=0, x=0, y=0, layer=2)])))
    assert [(p.graphic, p.buried, p.hole) for p in board.pads] == [(False, False, 0), (True, False, 0), (False, True, 0)]  # 只有贯穿各层的才钻孔
    assert list(board.pad_netlist()) == [("R1", "1"), ("R1", "3")]


@pytest.mark.parametrize("code, shape", [(1, "square"), (2, "slot")])
def test_hole_shorter_than_its_width_lies_across(code, shape):
    """槽孔和长方孔都有长度（盲测 D22 的 6 个长方孔）。"""
    record = pad_record("1", net=0, component=0, x=0, y=0, hole=60 * MIL, layer=74, sub6=pad_sub6(hole_shape=code, slot_length=20 * MIL))
    pad = read(sample_pcbdoc(**storage("Pads6", [record]))).pads[0]
    assert (pad.hole_shape, pad.hole, pad.slot_length, pad.slot_rotation, pad.slot) == (shape, 20 * MIL, 60 * MIL, 90.0, 40 * MIL)


@pytest.mark.parametrize("version, regular", [("Release 17.1", True), ("Release 23.6", False)])
def test_how_an_octagon_is_drawn_depends_on_the_version(version, regular):
    """长宽相等的八边形焊盘，旧版 Altium 画成正八边形，新版四角各切短边的四分之一（盲测 B2、D14 与 D22）。"""
    record = pad_record("1", net=0, component=0, x=0, y=0, shape=3, size=(60 * MIL, 60 * MIL))
    info = storage("FileVersionInfo", [prop_record({"COUNT": "1", "VER0": codepoints(version)})])
    pad = read(sample_pcbdoc(**storage("Pads6", [record]), **info)).pads[0]
    shape, _, cut = pad.on_side(1)
    assert shape == "octagon" and cut / MIL == pytest.approx(60 * (1 - math.sqrt(0.5)) if regular else 15, abs=1e-3)


def test_copper_drawn_on_the_multi_layer_is_on_every_signal_layer():
    """画在多层上的走线、圆弧、填充、区域，每个信号层上都有一份铜（盲测 B3）。禁止布线的、挖空铺铜的、板内开槽不是铜。"""
    square = [(0, 0), (90 * MIL, 0), (90 * MIL, 90 * MIL)]
    board = read(sample_pcbdoc(
        **storage("Tracks6", [track_record(net=1, layer=74, start=(0, 0), end=(50 * MIL, 0), width=10 * MIL), track_record(net=0, layer=1, start=(0, 0), end=(0, 50 * MIL), width=8 * MIL),
                              track_record(net=0xFFFF, layer=74, start=(0, 0), end=(9 * MIL, 0), width=5 * MIL, keepout=True)]),
        **storage("Arcs6", [arc_record(net=0, layer=74, center=(0, 0), radius=50 * MIL, angles=(0.0, 180.0), width=8 * MIL)]),
        **storage("Fills6", [fill_record(layer=74, x1=0, y1=0, x2=30 * MIL, y2=20 * MIL, net=1)]),
        **storage("ShapeBasedRegions6", [region_record(square, layer=74, net=0), region_record(square, layer=74, kind=1), region_record(square, layer=1, net=1)])))
    assert [l.id for l in board.layers if not l.plane] == [1, 32]
    # 原来那条改到第一层，序号不变；多出来的接在后面
    assert [(t.index, t.layer, t.net, t.keepout) for t in board.tracks] == [(0, 1, 1, False), (1, 1, 0, False), (2, 74, None, True), (3, 32, 1, False)]
    assert [(a.index, a.layer) for a in board.arcs] == [(0, 1), (1, 32)] and [(f.index, f.layer, f.net) for f in board.fills] == [(0, 1, 1), (1, 32, 1)]
    assert [(r.index, r.layer, r.kind) for r in board.regions] == [(0, 1, 0), (1, 74, 1), (2, 1, 0), (3, 32, 0)]
    assert any("有 4 个图元画在多层上" in w for w in board.warnings)  # 这块板有内电层，那里会怎样没有核对过


def test_custom_pad_shape_points_back_to_its_region():
    square = [(0, 0), (100 * MIL, 0), (100 * MIL, 50 * MIL), (0, 50 * MIL)]
    regions = [region_record(square), region_record(square, pad=1)]
    board = read(sample_pcbdoc(**storage("ShapeBasedRegions6", regions), **storage("Regions6", regions)))
    assert [r.pad for r in board.regions] == [None, 1] and board.pads[1].custom == ((1, 1),) and board.pads[0].custom == ()


def test_font_and_frame_of_a_text():
    records = [text_record(b"A", wide_index=0, font=1, family="微软雅黑", bold=True, inverted=True, margin=5 * MIL, framed=True, justification=4, box=(400 * MIL, 100 * MIL)),
               text_record(b"B", wide_index=1)]
    label, plain = read(sample_pcbdoc(**storage("Texts6", records), **{"WideStrings6/Header": u32(2), "WideStrings6/Data": wide_strings([(0, "A"), (1, "B")])})).texts
    assert (label.font, label.bold, label.italic, label.inverted, label.margin, label.framed, label.justification, label.box) == (
        "微软雅黑", True, False, True, 5 * MIL, True, 4, (400 * MIL, 100 * MIL))
    assert (plain.font, plain.inverted, plain.framed, plain.justification) == ("", False, False, 3)


def test_linear_dimension_is_drawn():
    """文件里只有参数，线和数值是 Altium 输出时才画的。画法是对着盲测 B5 的原厂丝印推出来的。"""
    values = {"DIMENSIONKIND": "1", "REFERENCES_COUNT": "2", "ANGLE": "0", "LAYER": "TOPOVERLAY", "REFERENCE0POINTX": "100mil", "REFERENCE0POINTY": "100mil",
              "REFERENCE1POINTX": "1100mil", "REFERENCE1POINTY": "100mil", "X1": "600mil", "Y1": "300mil", "LX": "95mil", "LY": "105mil", "HX": "1105mil", "HY": "310mil",
              "LINEWIDTH": "10mil", "EXTENSIONLINEWIDTH": "10mil", "ARROWLINEWIDTH": "10mil", "EXTENSIONPICKGAP": "10mil", "ARROWSIZE": "60mil",
              "TEXT1X": "500mil", "TEXT1Y": "280mil", "TEXTGAP": "10mil", "TEXTLINEWIDTH": "10mil", "TEXTHEIGHT": "60mil", "TEXTPRECISION": "2",
              "TEXTDIMENSIONUNIT": "Millimeters", "TEXTFORMAT": "10mil"}
    board = read(sample_pcbdoc(**storage("Dimensions6", [prop_record(values, prefix=b"\x01\x00"), prop_record({**values, "DIMENSIONKIND": "3"}, prefix=b"\x03\x00")])))
    lines = {tuple(v // MIL for v in (t.x1, t.y1, t.x2, t.y2)) for t in board.tracks if t.dimension}
    assert lines == {(100, 300, 480, 300), (680, 300, 1100, 300), (100, 110, 100, 310), (1100, 110, 1100, 310),
                     (100, 300, 160, 320), (100, 300, 160, 280), (1100, 300, 1040, 320), (1100, 300, 1040, 280)}
    assert [t.text for t in board.texts if t.source == "dimension"] == ["25.40mm"]
    assert len(board.lost_dimensions) == 1  # 别的种类还不会画，要说明
    old = read(sample_pcbdoc(**storage("Dimensions6", [prop_record({**values, "DIMENSIONKIND": "8"}, prefix=b"\x08\x00")])))
    assert old.lost_dimensions == () and not any(t.dimension for t in old.tracks)  # 旧式的，线和数值本来就另存着


def test_via_sizes_per_layer():
    sizes = (60 * MIL, *[24 * MIL] * 30, 40 * MIL)
    vias = [via_record(net=0, x=0, y=0, diameter=60 * MIL, hole=12 * MIL, stack=sizes), via_record(net=0, x=0, y=0, diameter=60 * MIL, hole=12 * MIL)]
    uneven, plain = read(sample_pcbdoc(**storage("Vias6", vias))).vias
    assert uneven.stack == sizes and [uneven.on_layer(k) // MIL for k in (1, 2, 32)] == [60, 24, 40]
    assert plain.stack == () and plain.on_layer(32) == 60 * MIL


def test_size_zero_on_a_middle_layer_means_no_ring_there():
    """盲测 D39：759 个过孔用这种办法去掉中间层上的焊环。"""
    sizes = [24 * MIL] * 32
    sizes[2] = 0
    via = read(sample_pcbdoc(**storage("Vias6", [via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, stack=tuple(sizes))]))).vias[0]
    assert (via.stack, via.hidden) == ((), frozenset({3}))


def test_flag_of_a_via_behind_the_table_of_sizes():
    """“从孔边算起”的标志在一段长短不定的数据后面：盲测 D39 的过孔记录有 330 到 519 字节的 8 种长度。"""
    record = lambda flag, table: via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, solder=(MIL, MIL), from_hole=flag, table=table)
    vias = read(sample_pcbdoc(**storage("Vias6", [record(flag, table) for table in (0, 1, 4) for flag in (True, False)]))).vias
    assert [v.mask.from_hole for v in vias] == [True, False] * 3 and {v.mask.solder for v in vias} == {(MIL, MIL)}


def test_layers_a_blind_via_passes():
    """按叠层顺序数，编号不一定连续：盲测 D38 的叠层是 1、4、2、3、5、32。"""
    from portproof.ir import Layer
    from portproof.pcbdoc import _passed

    stack = [Layer(n, "", False, 1) for n in (1, 4, 2, 3, 5, 32)]
    assert [_passed(a, b, stack) for a, b in ((1, 4), (2, 4), (4, 3), (5, 32))] == [(1, 4), (4, 2), (4, 2, 3), (5, 32)]
    assert _passed(1, 32, stack) == () == _passed(1, 7, stack)  # 通孔；起止层不在叠层里的也按通孔
    board = read(sample_pcbdoc(**storage("Vias6", [via_record(net=0, x=0, y=0, diameter=24 * MIL, hole=12 * MIL, span=span) for span in ((1, 39), (1, 32))])))
    assert [(v.layers, [v.passes(l.id) for l in board.layers]) for v in board.vias] == [((1, 39), [True, True, False]), ((), [True, True, True])]
    assert board.counts()["blind_vias"] == 1
