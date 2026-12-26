"""由原理图算网表，和 PcbDoc 对照。C1–C4 的真实工程在 tests/test_schwriter.py 里。"""

import pytest
from synthetic import build_cfb, parts_pcbdoc, sch_bus, sch_cable, sch_harness, sch_label, sch_part, sch_port, sch_power, sch_symbol, sch_wire, schdoc, with_footprint

from portproof.pcbdoc import read_pcbdoc
from portproof.schematic import FLAT, GLOBAL, HIERARCHICAL, STRICT, Design, SchematicError, arrange, components, match, members, netlist, open_project


def resistor(name, x, y, first, uid=None):
    """横放的电阻：1 脚接线点在 x−20，2 脚在 x+20。"""
    return sch_part(name, x, y, [("1", x - 10, y, 180), ("2", x + 10, y, 0)], uid or f"U{name}", first=first)


def project(tmp_path, mode=0, extra=None, **sheets):
    """每张图给一串记录，或者 (位号, x, y) 这样的电阻；返回读好的工程。extra：图 → 它的 Additional 流里的记录。"""
    files = []
    for name, items in sheets.items():
        records = []
        for item in items:
            records += resistor(*item, first=len(records)) if isinstance(item, tuple) else item(len(records)) if callable(item) else [item]
        path = tmp_path / f"{name}.SchDoc"
        path.write_bytes(schdoc(records, extra=(extra or {}).get(name, ())))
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


def test_a_hidden_pin_without_a_net_is_not_connected(tmp_path):
    """隐藏的空脚正好压在别的引脚和导线上，Altium 不接（V14 的 U16）。"""
    chip = lambda first: [r | ({"PinConglomerate": 0x3C} if r.get("Designator") == "4" else {}) for r in sch_part("U1", 0, 0, [("6", 0, 0, 0), ("4", 0, 0, 0)], "UU1", first=first)]
    assert nets(project(tmp_path, a=[chip, sch_wire((10, 0), (80, 0)), ("R1", 100, 0)])) == {"R1.1 U1.6", "U1.4", "R1.2"}


def test_power_wired_to_a_port_stays_on_its_sheet(tmp_path):
    """层次设计里，电源端口接到本页的端口上，这个电源就只在本页有效，和上一层靠图纸入口相连（D14）。"""
    child = [("R1", 100, 100), sch_power(80, 100, "GND"), ("R2", 300, 100), sch_power(280, 100, "GND"), sch_wire((280, 100), (240, 100)), sch_port(190, 100, "GND"), ("R4", 100, 300), sch_power(80, 300, "VCC")]
    top = [lambda first: sch_symbol(300, 300, "舵机", "Child.SchDoc", "SYMA", [("GND", 1, 2)], first=first), ("R3", 470, 280), sch_wire((400, 280), (450, 280)), sch_label(420, 280, "GND2"),
           ("R5", 100, 100), sch_power(80, 100, "GND"), ("R6", 100, 300), sch_power(80, 300, "VCC")]
    assert nets(project(tmp_path, top=top, child=child)) == {"R1.1 R2.1 R3.1", "R5.1", "R4.1 R6.1", "R1.2", "R2.2", "R3.2", "R4.2", "R5.2", "R6.2"}
    # 不分层次的工程里，电源和端口都是全局的
    assert "R1.1 R2.1 R5.1" in nets(project(tmp_path, FLAT, top=top, child=child))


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


def test_a_wire_outside_a_repeated_entry_stands_for_one_wire_per_channel(tmp_path):
    """入口 Repeat(OUT) 外面的导线标着 RLY，第 k 个通道就是 RLYk（W2）；两个重复的图直接相连，同号的通道相连（B20）。
    通道从 0 数起的，路径里仍然写第几个（B7）。"""
    child = [("R1", 100, 100), sch_port(120, 100, "OUT", 1)]
    other = [("R2", 100, 100), sch_port(120, 100, "IN", 2)]
    top = [lambda first: sch_symbol(300, 300, "Repeat(CH,0,1)", "Child.SchDoc", "SYMA", [("Repeat(OUT)", 1, 2)], first=first), lambda first: sch_symbol(500, 300, "Repeat(X,0,1)", "Other.SchDoc", "SYMB", [("Repeat(IN)", 0, 2)], first=first),
           sch_wire((400, 280), (500, 280)), sch_label(420, 280, "RLY"), ("R8", 600, 100), sch_wire((560, 100), (580, 100)), sch_label(570, 100, "RLY0"), ("R9", 600, 50), sch_wire((560, 50), (580, 50)), sch_label(570, 50, "RLY1")]
    s = project(tmp_path, top=top, child=child, other=other)
    assert [p.path for p in s.pages] == ["", "\\1SYMA", "\\2SYMA", "\\1SYMB", "\\2SYMB"]
    assert {"R1@1.2 R2@3.2 R8@0.1", "R1@2.2 R2@4.2 R9@0.1"} <= nets(s)


def test_harnesses_carry_their_members_by_name(tmp_path):
    """线束里的每一根按名称对应：经过端口和图纸入口，线束套着线束，或者标签写成 线束名.名称（B18、X83）。"""
    child = [sch_port(20, 270, "BUS", 0, 80) | {"HarnessType": "BUS"}, ("R1", 300, 295), sch_wire((250, 295), (280, 295)), ("R2", 420, 275), sch_wire((370, 275), (400, 275))]
    # BUS 里有 INT 和一束 I2C，I2C 里有 SDA
    inner = [*sch_harness(200, 300, [("INT", 0.5), ("I2C", 2.5)], first=0, kind="BUS"), *sch_harness(320, 280, [("SDA", 0.5)], first=4, kind="I2C", position=5), sch_cable((100, 270), (200, 270)), sch_cable((250, 275), (320, 275))]
    inner[2]["HarnessType"] = "I2C"
    top = [lambda first: [*sch_symbol(600, 300, "A", "Child.SchDoc", "SYMA", [("BUS", 0, 2)], first=first)[:3], sch_symbol(600, 300, "A", "Child.SchDoc", "SYMA", [("BUS", 0, 2)], first=first)[3] | {"HarnessType": "BUS"}],
           ("R8", 300, 295), sch_wire((250, 295), (280, 295)), ("R9", 300, 100), sch_wire((240, 100), (280, 100)), sch_label(250, 100, "M.INT")]
    outer = [*sch_harness(200, 300, [("INT", 0.5)], first=0, kind="BUS", side=1), sch_cable((250, 270), (600, 270), (600, 280)), ]
    outer[1]["Side"] = 1  # 入口也画在右边，和线束同一边
    s = project(tmp_path, extra={"child": inner, "top": outer}, top=[*top, sch_label(400, 270, "M")], child=child)
    assert {"R1@1.1 R8@0.1 R9@0.1", "R2@1.1"} <= {" ".join(f"{p.split('.')[0]}@{'1' if p[:2] in ('R1', 'R2') else '0'}.{p.split('.')[1]}" for p in net.split()) for net in nets(s)}


def test_what_lies_under_a_mask_is_not_connected(tmp_path):
    """编译屏蔽里的导线、器件不算，也不和 PcbDoc 对照（D37）。"""
    mask = {"RECORD": 211, "Location.X": 110, "Location.Y": 90, "Corner.X": 190, "Corner.Y": 110}
    items = [("R1", 100, 100), ("R2", 200, 100), sch_wire((120, 100), (180, 100)), ("R3", 400, 100), {"RECORD": 211, "Location.X": 350, "Location.Y": 50, "Corner.X": 450, "Corner.Y": 150}]
    s = project(tmp_path, a=[*items, mask])
    assert nets(s) == {"R1.1", "R1.2", "R2.1", "R2.2", "R3.1", "R3.2"} and [u.part.designator.text for units in components(s) for u in units] == ["R1", "R2"]
    assert "R1.2 R2.1" in nets(project(tmp_path, a=items))


def test_pins_with_one_number_are_one_pad(tmp_path):
    """几个部件都画了电源脚，只接一处；或者一个器件里两个引脚编号相同（X6）。空着的跟着接了线的。"""
    unit = lambda n, x, uid: lambda first: [r | ({"OwnerPartId": 0} if r["RECORD"] == 2 else {}) for r in sch_part("U1", x, 0, [("8", x, 0, 0)], uid, first=first, part=n, parts=2)]
    s = project(tmp_path, a=[unit(1, 0, "UA"), unit(2, 200, "UB"), sch_power(10, 0, "VCC"), ("R1", 300, 300)])
    n = netlist(s)
    assert nets(s) == {"U1.8 U1.8", "R1.1", "R1.2"} and [s.pages[k].sheet.parts[1].pins[0].index == i for k, i in n.spare] == [True]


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


def test_a_project_file_saved_with_another_code_page(tmp_path):
    """俄文系统存的工程文件：用哪种代码页读，看读出来的文件名真的有没有（B9）。"""
    (tmp_path / "Преобразователь.SchDoc").write_bytes(schdoc(resistor("R1", 0, 0, 0)))
    (tmp_path / "x.PrjPcb").write_bytes("[Design]\n[Document1]\nDocumentPath=Преобразователь.SchDoc\n[Document2]\nDocumentPath=Плата.PcbDoc\n".encode("cp1251"))
    assert [p.sheet.name for p in open_project(tmp_path / "x.PrjPcb").pages] == ["Преобразователь"]


def test_shared_sheets_are_found_beside_the_project(tmp_path):
    """公用的图（Device Sheet）在工程里另外登记，写的是原来的存放位置；图纸符号上不写扩展名，名字里还可能有点号（V20）。"""
    (tmp_path / "DeviceSheets").mkdir()
    (tmp_path / "DeviceSheets" / "Charger_2.5W.SchDoc").write_bytes(schdoc(resistor("R1", 0, 0, 0)))
    (tmp_path / "top.SchDoc").write_bytes(schdoc(sch_symbol(300, 300, "充电", "Charger_2.5W", "SYMA", [("OUT", 1, 2)], first=0) + sch_symbol(300, 100, "没有", "Gone", "SYMB", [], first=4)))
    (tmp_path / "x.PrjPcb").write_text("[Design]\n[Document1]\nDocumentPath=top.SchDoc\n")
    s = open_project(tmp_path / "x.PrjPcb")
    assert [(p.sheet.name, p.path) for p in s.pages] == [("top", ""), ("Charger_2.5W", "\\SYMA")] and s.missing == ["Gone"]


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


def test_flat_projects_leave_the_sheet_symbols_out_of_the_ids(tmp_path):
    """工程不分层次时，PcbDoc 里只记器件自己的编号，不记经过哪个图纸符号（B30、X70、X82、W1）。"""
    sheets = dict(top=[lambda first: sch_symbol(300, 300, "A", "Child.SchDoc", "SYMA", [], first=first)], child=[("R1", 100, 100), sch_port(120, 100, "OUT")])
    flat, deep = project(tmp_path, FLAT, **sheets), project(tmp_path, HIERARCHICAL, **sheets)
    assert compared(tmp_path, flat, ("R1", "\\UR1", {"1": None, "2": None})).matched == 2 and compared(tmp_path, deep, ("R1", "\\UR1", {"1": None, "2": None})).matched == 0
    assert compared(tmp_path, deep, ("R1", "\\SYMA\\UR1", {"1": None, "2": None})).matched == 2


def test_the_pin_map_follows_the_footprint_on_the_board(tmp_path):
    """图上当前的封装是 SOT，板上用的是 PKG4：1 脚接 1、2 号焊盘，2 脚接 4 号（X73）。没有接线的引脚，几个焊盘都空着，不算接法不同。"""
    part = lambda first: with_footprint(sch_part("Q1", 100, 100, [("1", 90, 100, 180), ("2", 110, 100, 0), ("3", 100, 110, 90)], "UQ", first=first), first,
                                        ("SOT", {}, True), ("PKG5", {"1": ["1", "2"], "2": ["4"], "3": ["3", "5"]}, False))
    schematic = project(tmp_path, a=[part, sch_power(80, 100, "GND"), sch_power(120, 100, "VCC")])
    design = Design.of(schematic, board(tmp_path, ("Q1", "\\UQ", {"1": "GND", "2": "GND", "4": "VCC", "3": None, "5": None})))
    assert design.match.matched == 5 and design.match.different == [] and design.match.only_schematic == design.match.only_board == []


def test_a_pad_that_has_a_net_counts_when_several_share_a_number(tmp_path):
    """模块的同一个编号有两个焊盘，只有一个接了网络（X11 的 WT1）。"""
    from synthetic import MIL, pad_record, storage
    pads = [pad_record("1", net=0xFFFF, component=0, x=200 * MIL, y=700 * MIL, rotation=0), pad_record("1", net=0, component=0, x=200 * MIL, y=600 * MIL, rotation=0), pad_record("2", net=0xFFFF, component=0, x=200 * MIL, y=500 * MIL, rotation=0)]
    path = tmp_path / "b.PcbDoc"
    path.write_bytes(build_cfb(parts_pcbdoc([("R1", "\\UR1", {"1": "GND", "2": None})], **storage("Pads6", pads))))
    schematic = project(tmp_path, a=[("R1", 100, 100), sch_power(80, 100, "GND")])
    assert match(schematic, netlist(schematic), read_pcbdoc(path)).names == {netlist(schematic).pins[0, schematic.pages[0].sheet.parts[0].pins[0].index]: "GND"}


def test_designators_are_unique_and_follow_the_board_when_it_was_annotated_there(tmp_path):
    """图上两个 R1，板上是 R1 和 R7：位号是在整块板子上另外编的，全部用板上的（V20）。图上、板上都重复的，加上序号（X67）。"""
    names = lambda parts, *on: Design.of(project(tmp_path, a=[lambda first, n=n, k=k, uid=uid: resistor(n, 100, 100 + 50 * k, first, uid) for k, (n, uid) in enumerate(parts)]), board(tmp_path, *on)).designators
    pads = {"1": None, "2": None}
    assert list(names([("R1", "A"), ("R1", "B"), ("R2", "C")], ("R1", "\\A", pads), ("R7", "\\B", pads), ("R9", "\\C", pads)).values()) == ["R1", "R7", "R9"]
    assert sorted(names([("J1", "A"), ("J1", "B"), ("R2", "C")], ("J1", "\\A", pads), ("J1", "\\B", pads), ("R9", "\\C", pads)).values()) == ["J1", "J1_2", "R2"]
    assert [name for _, name in sorted(names([("R1", "X"), ("R1", "A")], ("R1", "\\A", pads)).items())] == ["R1_2", "R1"]  # 板上有的那个不改
