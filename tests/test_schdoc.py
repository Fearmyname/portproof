"""读 Altium 原理图。真实的图在 tests/test_schwriter.py 里和 PcbDoc 对照。"""

import pytest
from synthetic import build_cfb, sch_part, sch_wire, schdoc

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


def test_something_else_is_refused(tmp_path):
    for name, data in (("a.SchDoc", b"|RECORD=1|"), ("b.SchDoc", build_cfb({"别的": b"x" * 10}))):
        (tmp_path / name).write_bytes(data)
        with pytest.raises(SchDocError):
            read_schdoc(tmp_path / name)
