import pytest
from synthetic import (
    MIL,
    RESISTOR_DESCRIPTION,
    build_cfb,
    codepoints,
    pad_record,
    prop_record,
    sample_pcbdoc,
    storage,
    u32,
)

from portproof.cases import check_expectations
from portproof.cfb import CompoundFile
from portproof.ir import mm
from portproof.pcbdoc import PcbDocError, Props, detect_codepage, read_compound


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
    assert (pad.name, pad.x, pad.size_top, pad.shape_top, pad.plated, pad.rotation) == ("2", 1020 * MIL, (20 * MIL, 24 * MIL), 2, True, 90.0)
    assert board.pads[2].component is None and board.pads[2].hole == 100 * MIL

    via = board.vias[0]
    assert (via.net, via.diameter, via.hole, via.layer_start, via.layer_end) == (0, 24 * MIL, 12 * MIL, 1, 32)
    assert round(mm(via.hole), 4) == 0.3048

    signal, border = board.tracks
    assert (signal.net, signal.layer, signal.x2, signal.width, signal.plane_border) == (1, 1, 1500 * MIL, 10 * MIL, False)
    assert (border.layer, border.net, border.polygon, border.plane_border) == (39, None, None, True)
    arc = board.arcs[0]
    assert (arc.layer, arc.radius, arc.start_angle, arc.end_angle, arc.width) == (32, 50 * MIL, 0.0, 180.0, 8 * MIL)

    designator, chinese = board.texts
    assert (designator.text, designator.is_designator, designator.component) == ("R1", True, 0)
    assert (chinese.text, chinese.source, chinese.legacy_lossy) == ("排针", "unicode", False)

    assert (board.codepage, board.codepage_source) == ("gbk", "detected")
    assert board.counts() == {
        "nets": 2,
        "components": 1,
        "pads": 3,
        "through_hole_pads": 1,
        "pins": 2,
        "vias": 1,
        "tracks": 2,
        "arcs": 1,
        "texts": 2,
        "fills": 0,
        "regions": 0,
        "polygons": 0,
        "rules": 1,
        "classes": 0,
        "differential_pairs": 0,
    }
    assert all(s.consistent for s in board.storages if s.parsed is not None)
    assert board.warnings == []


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
