"""由原理图算网表，和 PcbDoc 对照。C1–C4 的真实工程在 tests/test_schwriter.py 里。"""

import pytest
from synthetic import build_cfb, parts_pcbdoc, sch_bus, sch_label, sch_part, sch_port, sch_power, sch_symbol, sch_wire, schdoc

from portproof.pcbdoc import read_pcbdoc
from portproof.schematic import FLAT, GLOBAL, HIERARCHICAL, STRICT, SchematicError, arrange, components, match, members, netlist, open_project


def resistor(name, x, y, first, uid=None):
    """横放的电阻：1 脚接线点在 x−20，2 脚在 x+20。"""
    return sch_part(name, x, y, [("1", x - 10, y, 180), ("2", x + 10, y, 0)], uid or f"U{name}", first=first)


def project(tmp_path, mode=0, **sheets):
    """每张图给一串记录，或者 (位号, x, y) 这样的电阻；返回读好的工程。"""
    files = []
    for name, items in sheets.items():
        records = []
        for item in items:
            records += resistor(*item, first=len(records)) if isinstance(item, tuple) else item(len(records)) if callable(item) else [item]
        path = tmp_path / f"{name}.SchDoc"
        path.write_bytes(schdoc(records))
        files.append(path)
    return arrange(files, mode)


def nets(schematic):
    """连在一起的引脚：{"R1.1 R2.2", …}。用了几次的图，位号后面加上第几页。"""
    found, twice = {}, len({id(p.sheet) for p in schematic.pages}) < len(schematic.pages)
    result = netlist(schematic)
    for number, page in enumerate(schematic.pages):
        for part in page.sheet.parts:
            for pin in part.pins:
                found.setdefault(result.pins[number, pin.index], []).append(f"{part.designator.text}{f'@{number}' if twice else ''}.{pin.number}")
    return {" ".join(sorted(pins)) for pins in found.values()}


def test_wires_join_where_an_end_touches_and_cross_without_joining(tmp_path):
    s = project(tmp_path, a=[("R1", 100, 100), ("R2", 200, 100), sch_wire((120, 100), (180, 100)), ("R3", 150, 50), sch_wire((130, 50), (130, 100)),  # R3.1 接到 R1.2 和 R2.1 之间的导线上
                             ("R4", 300, 100), ("R5", 300, 200), sch_wire((320, 100), (400, 100)), sch_wire((280, 200), (280, 220), (360, 220), (360, 50))])  # 交叉，没有结点
    assert nets(s) == {"R1.2 R2.1 R3.1", "R1.1", "R2.2", "R3.2", "R4.1", "R4.2", "R5.1", "R5.2"}


def test_a_junction_joins_a_crossing_and_touching_pins_are_connected(tmp_path):
    s = project(tmp_path, a=[("R4", 300, 100), ("R5", 300, 200), sch_wire((320, 100), (400, 100)), sch_wire((280, 200), (280, 220), (360, 220), (360, 50)), {"RECORD": 29, "Location.X": 360, "Location.Y": 100},
                             ("R1", 100, 100), ("R2", 140, 100)])
    assert nets(s) == {"R4.2 R5.1", "R4.1", "R5.2", "R1.2 R2.1", "R1.1", "R2.2"}


def test_labels_join_within_a_sheet_and_power_joins_everywhere(tmp_path):
    one = [("R1", 100, 100), sch_wire((120, 100), (150, 100)), sch_label(130, 100, "SIG"), sch_power(80, 100, "GND"), ("R2", 300, 100), sch_wire((250, 100), (280, 100)), sch_label(260, 100, "sig")]
    two = [("R3", 100, 100), sch_wire((120, 100), (150, 100)), sch_label(130, 100, "SIG"), sch_power(80, 100, "GND"), sch_port(400, 400, "X")]  # 有端口，所以标签只在本页有效
    assert nets(project(tmp_path, a=one, b=two)) == {"R1.2 R2.1", "R3.2", "R1.1 R3.1", "R2.2"}
    assert nets(project(tmp_path, GLOBAL, a=one, b=two)) == {"R1.2 R2.1 R3.2", "R1.1 R3.1", "R2.2"}
    assert nets(project(tmp_path, a=one, b=two[:-1])) == {"R1.2 R2.1 R3.2", "R1.1 R3.1", "R2.2"}  # 没有端口也没有图纸入口，标签全局有效


def test_a_hidden_power_pin_is_on_its_net(tmp_path):
    chip = lambda first: [r | ({"PinConglomerate": 0x3C, "HiddenNetName": "GND"} if r["RECORD"] == 2 else {}) for r in sch_part("U1", 0, 0, [("7", 0, 0, 0)], "UU1", first=first)]
    assert nets(project(tmp_path, a=[("R1", 100, 100), sch_power(80, 100, "gnd"), chip])) == {"R1.1 U1.7", "R1.2"}
    # 同名的标签也算；引脚正好压在 R2.1 上，却不连，因为它不看位置
    assert nets(project(tmp_path, FLAT, a=[("R1", 100, 100), sch_wire((50, 100), (80, 100)), sch_label(60, 100, "GND"), chip, ("R2", 30, 0)])) == {"R1.1 U1.7", "R1.2", "R2.1", "R2.2"}


def test_ports_join_by_name_when_flat_and_through_the_sheet_symbol_otherwise(tmp_path):
    child = [("R1", 100, 100), sch_port(120, 100, "OUT", 1), sch_port(400, 100, "LOOSE")]
    top = [lambda first: sch_symbol(300, 300, "电源", "Child.SchDoc", "SYMA", [("OUT", 1, 2)], first=first), ("R2", 470, 280), sch_wire((400, 280), (450, 280)), ("R3", 100, 100), sch_port(120, 100, "LOOSE")]
    s = project(tmp_path, top=top, child=child)
    assert s.mode == HIERARCHICAL and [(p.sheet.name, p.path) for p in s.pages] == [("top", ""), ("child", "\\SYMA")]
    assert nets(s) == {"R1.2 R2.1", "R1.1", "R2.2", "R3.1", "R3.2"}
    flat = project(tmp_path, FLAT, a=[("R1", 100, 100), sch_port(120, 100, "OUT")], b=[("R2", 100, 100), sch_port(120, 100, "out")])
    assert nets(flat) == {"R1.2 R2.2", "R1.1", "R2.1"}


def test_strict_projects_keep_power_on_its_own_sheet(tmp_path):
    sheets = dict(a=[("R1", 100, 100), sch_power(80, 100, "GND")], b=[("R2", 100, 100), sch_power(80, 100, "GND")])
    assert "R1.1 R2.1" in nets(project(tmp_path, HIERARCHICAL, **sheets)) and "R1.1" in nets(project(tmp_path, STRICT, **sheets))


def test_one_sheet_used_twice_and_as_repeated_channels(tmp_path):
    child = [("R1", 100, 100), sch_port(120, 100, "OUT", 1), sch_power(80, 100, "GND")]
    twice = [lambda first: sch_symbol(300, 300, "A", "Child.SchDoc", "SYMA", [("OUT", 1, 2)], first=first), lambda first: sch_symbol(300, 100, "B", "Child.SchDoc", "SYMB", [("OUT", 1, 2)], first=first),
             ("R8", 470, 280), sch_wire((400, 280), (450, 280)), ("R9", 470, 80), sch_wire((400, 80), (450, 80))]
    assert nets(project(tmp_path, top=twice, child=child)) == {"R1@1.2 R8@0.1", "R1@2.2 R9@0.1", "R1@1.1 R1@2.1", "R8@0.2", "R9@0.2"}
    repeat = [lambda first: sch_symbol(300, 300, "Repeat(CH, 1, 3)", "child.sch", "SYMA", [("Repeat(OUT)", 1, 2)], first=first), sch_bus((400, 280), (450, 280)), sch_label(410, 280, "LED[1..3]"),
              ("R7", 600, 280), sch_wire((560, 280), (580, 280)), sch_label(570, 280, "LED1"), ("R8", 600, 180), sch_wire((560, 180), (580, 180)), sch_label(570, 180, "LED3")]
    s = project(tmp_path, top=repeat, child=child)
    assert [p.path for p in s.pages] == ["", "\\1SYMA", "\\2SYMA", "\\3SYMA"]  # PcbDoc 里就是这样写的（B5、B7、B20、W2）
    assert {"R1@1.2 R7@0.1", "R1@3.2 R8@0.1", "R1@2.2"} <= nets(s)


def test_buses_carry_each_member_through_a_port(tmp_path):
    """总线两头的名字不同时，按次序对应。"""
    assert members("D[0..3]") == ["D0", "D1", "D2", "D3"] and members("A[2..0]N") == ["A2N", "A1N", "A0N"] and members("D0") == [] and members("X[0..99999]") == []
    child = [sch_port(50, 200, "D[0..1]"), sch_bus((100, 200), (150, 200), (150, 80)), ("R1", 200, 100), sch_wire((160, 100), (180, 100)), sch_label(165, 100, "D0"), ("R2", 200, 50), sch_wire((160, 50), (180, 50)), sch_label(165, 50, "D1")]
    top = lambda label: [lambda first: sch_symbol(300, 300, "A", "Child.SchDoc", "SYMA", [("D[0..1]", 1, 2)], first=first), sch_bus((400, 280), (450, 280)), sch_label(410, 280, label),
                         ("R8", 600, 280), sch_wire((560, 280), (580, 280)), sch_label(570, 280, "AD5"), ("R9", 600, 180), sch_wire((560, 180), (580, 180)), sch_label(570, 180, "D1")]
    assert nets(project(tmp_path, top=top("AD[5..6]"), child=child)) == {"R1.1 R8.1", "R2.1", "R9.1", "R1.2", "R2.2", "R8.2", "R9.2"}
    assert nets(project(tmp_path, top=top("D[0..7]"), child=child)) == {"R1.1", "R8.1", "R2.1 R9.1", "R1.2", "R2.2", "R8.2", "R9.2"}


def test_opening_a_project_file(tmp_path):
    (tmp_path / "图").mkdir()
    (tmp_path / "图" / "a.SchDoc").write_bytes(schdoc(resistor("R1", 0, 0, 0)))
    (tmp_path / "x.PrjPcb").write_text("[Design]\nHierarchyMode=3\n[Document1]\nDocumentPath=图\\a.SchDoc\n[Document2]\nDocumentPath=b.SchDoc\n[Document3]\nDocumentPath=c.PcbDoc\n[Parameter1]\nName=ProjectTitle\nValue=甲=乙\n", encoding="utf-8")
    s = open_project(tmp_path / "x.PrjPcb")
    assert [p.sheet.name for p in s.pages] == ["a"] and s.mode == GLOBAL and s.missing == ["b.SchDoc"] and s.parameters == {"projecttitle": "甲=乙"}
    (tmp_path / "y.PrjPcb").write_text("[Design]\n[Document1]\nDocumentPath=b.SchDoc\n")
    with pytest.raises(SchematicError, match="没有找到原理图"):
        open_project(tmp_path / "y.PrjPcb")


def test_sheets_that_contain_each_other_are_refused(tmp_path):
    with pytest.raises(SchematicError, match="没有顶层"):
        project(tmp_path, a=[lambda first: sch_symbol(0, 0, "A", "b.SchDoc", "A", [], first=first)], b=[lambda first: sch_symbol(0, 0, "B", "a.SchDoc", "B", [], first=first)])


# ---- 和 PcbDoc 对照 ----


def board(tmp_path, *parts):
    path = tmp_path / "b.PcbDoc"
    path.write_bytes(build_cfb(parts_pcbdoc(list(parts))))
    return read_pcbdoc(path)


def compared(tmp_path, schematic, *parts):
    return match(schematic, netlist(schematic), board(tmp_path, *parts))


DIVIDER = [("R1", 100, 100), ("R2", 200, 100), sch_wire((120, 100), (180, 100)), sch_label(150, 100, "MID"), sch_power(80, 100, "VCC"), sch_power(220, 100, "GND")]


def test_the_board_agrees_whatever_its_nets_and_parts_are_called(tmp_path):
    """器件靠编号对应，网络看连着谁。板上的位号、网络名和图上不同，不算接错。"""
    found = compared(tmp_path, project(tmp_path, a=DIVIDER), ("R1", "\\UR1", {"1": "VCC", "2": "MID2"}), ("R20", "\\UR2", {"1": "MID2", "2": "GND", "3": None}))
    assert found.matched == 4 and found.different == [] and found.only_schematic == [] and found.only_board == [("R20", "3")]
    assert sorted(found.names.values()) == ["GND", "MID2", "VCC"] and found.designators == {0: "R1", 1: "R20"}


def test_pins_that_are_wired_differently_are_named(tmp_path):
    found = compared(tmp_path, project(tmp_path, a=DIVIDER), ("R1", "\\UR1", {"1": "VCC", "2": "GND"}), ("R2", "\\UR2", {"1": "MID", "2": "GND"}))
    assert set(found.different) == {("R1", "2"), ("R2", "1"), ("R2", "2")}


def test_parts_missing_on_either_side_are_named(tmp_path):
    found = compared(tmp_path, project(tmp_path, a=DIVIDER), ("R1", "\\UR1", {"1": "VCC", "2": "MID"}), ("H1", "", {"1": None}))
    assert found.only_schematic == [("R2", "1"), ("R2", "2")] and found.only_board == [("H1", "1")]
    assert found.different == []  # R1.2 接的那根，图上另一头是板上没有的器件，不算接错


def test_a_chip_drawn_as_units_on_several_sheets(tmp_path):
    """PcbDoc 里记的是第一个部件那张图的路径，加上最后一个部件的编号（C3 的 U3）。"""
    unit = lambda n, uid: lambda first: sch_part("U3", 0, 0, [(str(n), 0, 0, 0)], uid, first=first, part=n, parts=2)
    s = project(tmp_path, a=[unit(1, "AAAAAAAA"), sch_power(10, 0, "GND")], b=[unit(2, "BBBBBBBB"), sch_power(10, 0, "VCC")])
    assert len(components(s)) == 1
    found = compared(tmp_path, s, ("U3", "\\BBBBBBBB", {"1": "GND", "2": "VCC"}))
    assert found.matched == 2 and not found.different and set(found.component.values()) == {0}
