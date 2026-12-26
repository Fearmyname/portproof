"""读 Altium 原理图。真实的图在 tests/test_schwriter.py 里和 PcbDoc 对照。"""

import pytest
from synthetic import build_cfb, sch_cable, sch_harness, sch_part, sch_power, sch_wire, schdoc, with_footprint

from portproof.schdoc import SchDocError, read_schdoc


def sheet(tmp_path, records, **kw):
    path = tmp_path / "图.SchDoc"
    path.write_bytes(schdoc(records, **kw))
    return read_schdoc(path)


def test_a_part_with_its_pins_texts_and_parameters(tmp_path):
    s = sheet(tmp_path, sch_part("R1", 100, 200, [("1", 90, 200, 180), ("2", 110, 200, 0)], "UIDR1", first=0, parameters={"阻值": "10kΩ"}))
    part, = s.parts
    assert (part.designator.text, part.library_reference, part.description, part.unique_id) == ("R1", "RES", "电阻", "UIDR1")
    assert [(p.number, p.name, p.end) for p in part.pins] == [("1", "P1", (80, 200)), ("2", "P2", (120, 200))]
    assert part.parameter("阻值") == "10kΩ" and part.parameter("Comment") == "10K"
    assert part.designator.font.name == "Times New Roman" and (s.width, s.height, s.border) == (1150, 760, True)


def test_only_the_unit_that_is_drawn_has_live_pins(tmp_path):
    """多部件的器件，没有画出来的部件也存在记录里。"""
    records = sch_part("U1", 0, 0, [("1", 0, 0, 180)], "A", first=0, part=2, parts=2)
    records.insert(2, records[1] | {"OwnerPartId": 1, "Designator": "7"})
    part, = sheet(tmp_path, records).parts
    assert [p.number for p in part.pins] == ["1"] and [p.number for p in part.units[1][0]] == ["7"] and part.count == 2


def test_fractions_long_lines_and_frame_texts(tmp_path):
    """坐标的小数另外存着；超过 50 个顶点的，多出来的另起一组名字；文本框里的换行、竖线、波浪号要还原。"""
    line = {"RECORD": 6, "LocationCount": 2, "X1": 1, "X1_Frac": 50000, "Y1": 2, "X2": 3, "Y2": 4, "ExtraLocationCount": 1, "EX1": 5, "EY1": 6, "LineWidth": 1}
    frame = {"RECORD": 28, "Location.X": 10, "Location.Y": 10, "Corner.X": 100, "Corner.Y": 60, "Text": "第一行~1a~2b ~~5", "Alignment": 1, "IsSolid": "T", "AreaColor": 0xFFFFFF, "FontID": 2}
    s = sheet(tmp_path, [line, frame])
    assert s.drawings[0].points == ((1.5, 2), (3, 4), (5, 6))
    text, = s.texts
    assert text.text == "第一行\na|b ~5" and text.box == (10, 10, 100, 60) and text.font.bold


def test_text_in_the_local_code_page(tmp_path):
    """旧版本只有 8 位文字，中文系统存的是 GBK。"""
    s = sheet(tmp_path, [{"RECORD": 4, "Location.X": 0, "Location.Y": 0, "Text": "电源".encode("gbk")}])
    assert [t.text for t in s.texts] == ["电源"]


def test_template_things_are_kept_apart_from_the_circuit(tmp_path):
    """图纸模板里的导线只是线条，不接电。"""
    s = sheet(tmp_path, [{"RECORD": 39, "FileName": "a.SchDot"}, sch_wire((0, 0), (10, 0)) | {"owner": 0}, {"RECORD": 4, "owner": 0, "Text": "=Title", "Location.X": 0, "Location.Y": 0},
                         {"RECORD": 41, "Name": "Title", "Text": "标题"}, sch_wire((0, 5), (10, 5))])
    assert len(s.wires) == 1 and len(s.frame_drawings) == 1 and [t.text for t in s.frame_texts] == ["=Title"] and s.parameters == {"title": "标题"}


def test_embedded_pictures_and_unknown_records(tmp_path):
    picture = {"RECORD": 30, "Location.X": 0, "Location.Y": 0, "Corner.X": 50, "Corner.Y": 20, "EmbedImage": "T", "FileName": "Logo.bmp"}
    s = sheet(tmp_path, [picture, {"RECORD": 777}], images={"logo.bmp": b"BM..."})
    assert s.drawings[0].data == b"BM..." and s.unread == {777: 1}


def test_sheet_symbols_and_their_entries(tmp_path):
    records = [{"RECORD": 15, "Location.X": 100, "Location.Y": 200, "XSize": 80, "YSize": 60, "UniqueID": "SYM", "IsSolid": "T", "AreaColor": 255},
               {"RECORD": 32, "owner": 0, "Text": "电源", "Location.X": 100, "Location.Y": 210}, {"RECORD": 33, "owner": 0, "Text": "Power.SchDoc", "Location.X": 100, "Location.Y": 200},
               {"RECORD": 16, "owner": 0, "Name": "EN", "DistanceFromTop": 2, "IOType": 2}, {"RECORD": 16, "owner": 0, "Name": "OUT", "Side": 1, "DistanceFromTop": 3, "DistanceFromTop_Frac1": 500000}]
    symbol, = sheet(tmp_path, records).symbols
    assert (symbol.name.text, symbol.file.text, symbol.unique_id) == ("电源", "Power.SchDoc", "SYM")
    assert [(e.name, e.x, e.y) for e in symbol.entries] == [("EN", 100, 180), ("OUT", 180, 165)]


def test_harness_connectors_with_their_entries(tmp_path):
    """线束在 Additional 流里，OwnerIndex 从那个流的第 0 条数起。"""
    extra = [*sch_harness(170, 900, [("MOSI", 0.5), ("CLK", 2)], first=0), *sch_harness(500, 415, [("SDA", 0.5)], first=4, kind="I2C", size=(75, 40), side=1, position=20), sch_cable((100, 870), (170, 870))]
    s = sheet(tmp_path, [], extra=extra)
    left, right = s.harnesses
    assert (left.kind.text, left.end, [(e.name, e.x, e.y) for e in left.entries]) == ("SPI", (170, 870), [("MOSI", 220, 895), ("CLK", 220, 880)])
    assert (right.kind.text, right.end, [(e.name, e.x, e.y) for e in right.entries]) == ("I2C", (575, 395), [("SDA", 500, 410)])
    assert [c.points for c in s.cables] == [((100, 870), (170, 870))] and s.unread == {}


def test_blankets_are_drawn_and_masks_cover_what_lies_inside(tmp_path):
    """编译屏蔽：整个在里面的才算，碰着边的不算（D37）。收起来的不起作用。"""
    mask = {"RECORD": 211, "Location.X": 0, "Location.Y": 0, "Corner.X": 100, "Corner.Y": 50}
    blanket = {"RECORD": 225, "LocationCount": 4, "X1": 0, "Y1": 0, "X2": 9, "Y2": 0, "X3": 9, "Y3": 9, "X4": 0, "Y4": 9, "LineStyleExt": 1}
    s = sheet(tmp_path, [mask], extra=[blanket])
    assert s.masked((10, 10), (90, 40)) and not s.masked((10, 10), (100, 40)) and not s.masked((10, 10), (200, 40))
    assert [(d.kind, len(d.points), d.closed, d.dash) for d in s.drawings] == [("poly", 4, True, 1)]
    assert not sheet(tmp_path, [mask | {"IsCollapsed": "T"}]).masked((10, 10))


def test_pins_take_the_numbers_of_the_pads(tmp_path):
    """引脚对应表：1 脚接三个焊盘，2 脚接 4 号焊盘。用哪个封装，由板子决定，图上当前的那个只在板上没有时才用。"""
    records = sch_part("Q1", 0, 0, [("1", 0, 0, 0), ("2", 0, 10, 0), ("", 0, 20, 0)], "Q", first=0)
    part, = sheet(tmp_path, with_footprint(records, 0, ("SOT23", {}, True), ("TO220", {"1": ["1", "2", "3"], "2": ["4"], "": ["null"]}, False))).parts
    assert part.footprints == ("SOT23", "TO220") and [p.number for p in part.pins] == ["1", "2", "NC"]  # 没有编号的引脚给一个
    mapped = part.on("to220")
    assert [(p.number, p.show_number) for p in mapped.pins] == [("1", True), ("2", False), ("3", False), ("4", True), ("NC", False)]
    assert len({p.index for p in mapped.pins[:3]}) == 1 and mapped.on("TO220") is mapped and part.on("SOT23") is part and part.on("别的") is part


def test_the_net_of_a_hidden_pin_is_a_parameter_of_the_pin(tmp_path):
    """新版本写在引脚自己的参数 HiddenNetName 里。"""
    records = sch_part("U1", 0, 0, [("7", 0, 0, 0)], "U", first=0)
    records[1]["PinConglomerate"] |= 4
    part, = sheet(tmp_path, [*records, {"RECORD": 41, "owner": 1, "Name": "HiddenNetName", "Text": "GND"}]).parts
    assert part.pins[0].by_name and part.pins[0].net == "GND" and part.parameter("HiddenNetName") is None


def test_ends_that_miss_each_other_by_a_rounding_error_are_aligned(tmp_path):
    """用公制画的图，引脚的一头和导线的一头各自取整，差十万分之几（D26）。"""
    part = sch_part("R1", 232, 263, [("1", 232, 263, 270)], "R", first=0)
    part[1] |= {"Location.X_Frac": 28407, "Location.Y_Frac": 77974, "PinLength": 9, "PinLength_Frac": 84252}
    s = sheet(tmp_path, [*part, sch_power(232, 253, "GND") | {"Location.X_Frac": 28407, "Location.Y_Frac": 93725}, sch_wire((300, 100), (300.5, 100))])
    (x, y), power = s.parts[0].pins[0].end, s.powers[0]
    assert (round(x, 6), round(y, 6)) == (round(power.x, 6), round(power.y, 6)) == (232.28407, 253.93722)


def test_something_else_is_refused(tmp_path):
    for name, data in (("a.SchDoc", b"|RECORD=1|"), ("b.SchDoc", build_cfb({"别的": b"x" * 10}))):
        (tmp_path / name).write_bytes(data)
        with pytest.raises(SchDocError):
            read_schdoc(tmp_path / name)
