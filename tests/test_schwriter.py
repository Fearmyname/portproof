"""原理图写成嘉立创EDA 的图页。这里照客户端的规则把写出的图页再读一遍，网表要和原图一样。"""

import json
import struct
from collections import defaultdict

import pytest
import sheets
from sheets import attributes
from synthetic import build_cfb, parts_pcbdoc, sch_bus, sch_cable, sch_harness, sch_label, sch_part, sch_port, sch_power, sch_symbol, sch_wire, schdoc, with_footprint
from test_schematic import project

from portproof import eprj3
from portproof.cases import default_data_dir, load_cases, repo_root
from portproof.locate import find_schematic
from portproof.pcbdoc import read_pcbdoc
from portproof.schematic import Design, arrange, resolve
from portproof.schverify import _alone
from portproof.schwriter import overlined, picture
from portproof.writer import convert


def converted(tmp_path, schematic, *parts):
    """→ {图页名: 其中的各个文档}，以及整个转换结果。"""
    path = tmp_path / "b.PcbDoc"
    path.write_bytes(build_cfb(parts_pcbdoc(list(parts) or [("R1", "\\UR1", {"1": "VCC", "2": "GND"})])))
    board = read_pcbdoc(path)
    done = convert(board, schematic=Design.of(schematic, board), ms=0)
    return sheets.pages_of(done.files), done


def placed_pins(docs):
    """(位号, 引脚号) → 坐标。电源、端口写成 [名称]。"""
    found = {}
    for (_, name, number, _), place in sheets.placed_pins(docs):
        found.setdefault((name, number), []).append(place)
    return found


def as_the_client_reads_it(pages):
    nets = defaultdict(set)
    for (_, name, number, _), net in sheets.read_nets(pages)[0].items():
        if not name.startswith("["):
            nets[net].add(f"{name}.{number}")
    return {" ".join(sorted(pins)) for pins in nets.values() if pins}


BOARD = [("R1", "\\UR1", {"1": "VCC", "2": "MID"}), ("R2", "\\UR2", {"1": "MID", "2": "GND"})]
DIVIDER = [("R1", 100, 100), ("R2", 200, 100), sch_wire((120, 100), (180, 100)), sch_label(150, 100, "mid"), sch_power(80, 100, "VCC"), sch_power(220, 100, "GND", 4, 270)]


def test_the_page_keeps_the_circuit_and_uses_the_net_names_of_the_board(tmp_path):
    pages, done = converted(tmp_path, project(tmp_path, a=DIVIDER), *BOARD)
    page = pages["a"][-1]
    assert as_the_client_reads_it(pages) == {"R1.2 R2.1", "R1.1", "R2.2"}
    names = [r.body for r in page.records if r.type == "ATTR" and r.body["key"] == "NET"]
    assert {n["value"] for n in names} == {"VCC", "MID", "GND"}  # 图上的标签是小写的 mid，板上是 MID
    label, = (n for n in names if n["value"] == "MID")
    assert (label["x"], label["y"], label["valueVisible"]) == (150, 100, True)
    assert "网络标签改成了 PcbDoc 里的网络名" in str(done.notes.lines() if hasattr(done.notes, "lines") else [str(n) for n in done.notes])


def test_schematic_and_board_share_devices_and_identities(tmp_path):
    """两边的器件、编号、参数都一样，客户端才会认为原理图和 PCB 一致，更新时什么都不改。"""
    pages, done = converted(tmp_path, project(tmp_path, a=DIVIDER), *BOARD)
    pcb, page = eprj3.loads(done.files["pcb/b.epcb2"]), pages["a"][-1]
    on_board = {r.body["attrs"]["Unique ID"]: r.body["attrs"] for r in pcb[-1].records if r.type == "COMPONENT"}
    seen = 0
    for c in (r for r in page.records if r.type == "COMPONENT"):
        own = {key: body["value"] for key, body in attributes(page, c.id).items()}
        if "Designator" not in own:
            continue
        seen += 1
        there, device = on_board[own["Unique ID"]], next(d for d in pcb if d.uuid == own["Device"])
        assert device.doc_type == "DEVICE" and device.records[0].body["attributes"]["Symbol"] == own["Symbol"]
        merged = {**device.records[0].body["attributes"], **there}
        assert {k: v for k, v in own.items() if k not in ("Designator", "Symbol", "Device") and merged.get(k) != v} == {}
        assert own["Footprint"] in {d.uuid for d in pages["a"] if d.doc_type == "FOOTPRINT"}
    assert seen == 2
    index = json.loads(done.files["b.eprj3"]) if done.files["b.eprj3"].lstrip().startswith("{") else None
    assert index is None or "a" in json.dumps(index, ensure_ascii=False)


def test_unconnected_pads_are_written_only_when_there_is_a_schematic(tmp_path):
    parts = [("R1", "\\UR1", {"1": "VCC", "2": None})]
    pages, done = converted(tmp_path, project(tmp_path, a=[("R1", 100, 100), sch_power(80, 100, "VCC")]), *parts)
    nets = lambda files: {json.loads(r.id)[2]: r.body["padNet"] for r in eprj3.loads(files["pcb/b.epcb2"])[-1].records if r.type == "PAD_NET"}
    assert nets(done.files) == {"1": "VCC", "2": ""}
    assert nets(convert(read_pcbdoc(tmp_path / "b.PcbDoc"), ms=0).files) == {"1": "VCC"}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("mirrored", [False, True])
def test_turned_and_mirrored_parts_keep_their_pins_in_place(tmp_path, rotation, mirrored):
    part = lambda first: sch_part("U1", 100, 200, [("1", 90, 210, 180), ("2", 110, 190, 0), ("3", 105, 215, 90)], "UU1", first=first, rotation=rotation, mirrored=mirrored)
    pages, _ = converted(tmp_path, project(tmp_path, a=[part]))
    assert placed_pins(pages["a"]) == {("U1", "1"): [(80, 210)], ("U1", "2"): [(120, 190)], ("U1", "3"): [(105, 225)]}


def test_wires_break_where_something_meets_them(tmp_path):
    """客户端只在端点处连接，所以 T 形的接头、标签处都要断开。"""
    items = [("R1", 100, 100), ("R2", 200, 100), sch_wire((120, 100), (180, 100)), ("R3", 150, 50), sch_wire((130, 50), (130, 100))]
    pages, _ = converted(tmp_path, project(tmp_path, a=items), ("R1", "\\UR1", {"1": None, "2": "N"}), ("R2", "\\UR2", {"1": "N", "2": None}), ("R3", "\\UR3", {"1": "N", "2": None}))
    assert as_the_client_reads_it(pages) == {"R1.2 R2.1 R3.1", "R1.1", "R2.2", "R3.2"}
    lines = {(r.body["startX"], r.body["endX"]) for r in pages["a"][-1].records if r.type == "LINE" and r.body["startY"] == r.body["endY"]}
    assert lines == {(120, 130), (130, 180)}


def test_several_labels_on_one_wire_all_stay(tmp_path):
    items = DIVIDER + [sch_label(170, 100, "MID"), ("R3", 300, 100), sch_wire((250, 100), (280, 100)), sch_label(260, 100, "MID")]
    pages, _ = converted(tmp_path, project(tmp_path, a=items), *BOARD, ("R3", "\\UR3", {"1": "MID", "2": None}))
    shown = [r.body["x"] for r in pages["a"][-1].records if r.type == "ATTR" and r.body["key"] == "NET" and r.body["value"] == "MID" and r.body["valueVisible"]]
    assert sorted(shown) == [150, 170, 260] and "R1.2 R2.1 R3.1" in as_the_client_reads_it(pages)


def test_things_that_touch_without_a_wire_get_one(tmp_path):
    """引脚碰引脚、电源直接放在引脚上：Altium 算连上，嘉立创EDA 不算，要补一小段导线。"""
    items = [("R1", 100, 100), ("R2", 140, 100), sch_power(80, 100, "VCC"), sch_port(160, 100, "OUT", 1)]
    pages, _ = converted(tmp_path, project(tmp_path, a=items), ("R1", "\\UR1", {"1": "VCC", "2": "MID"}), ("R2", "\\UR2", {"1": "MID", "2": "OUT"}))
    assert as_the_client_reads_it(pages) == {"R1.2 R2.1", "R1.1", "R2.2"}
    page, pins = pages["a"][-1], placed_pins(pages["a"])
    ends = {p for r in page.records if r.type == "LINE" for p in ((r.body["startX"], r.body["startY"]), (r.body["endX"], r.body["endY"]))}
    assert all(set(pins[k]) <= ends for k in (("[VCC]", "1"), ("[OUT]", "1"), ("R1", "1"), ("R2", "2")))


def hidden(records, nets):
    """把引脚改成隐藏的，直接接到给定的网络。nets：引脚号 → 网络。"""
    return [{**r, "PinConglomerate": r["PinConglomerate"] | 4, "HiddenNetName": nets[r["Designator"]]} if r["RECORD"] == 2 and r["Designator"] in nets else r for r in records]


def test_hidden_pins_get_a_short_wire_with_their_net(tmp_path):
    """嘉立创EDA 不认引脚上写的网络。7、14 压在接着 IN 的 1 脚上，要挪开；21 压在它自己的网络上，不用补。"""
    chip = lambda first: hidden(sch_part("U1", 100, 100, [("1", 100, 100, 180), ("7", 100, 100, 180), ("14", 100, 100, 180), ("15", 100, 100, 180), ("20", 130, 100, 0), ("21", 130, 100, 0)], "UU1", first=first),
                                {"7": "GND", "14": "VCC", "15": "VCC", "21": "OUT"})
    items = [chip, sch_wire((90, 100), (50, 100)), sch_label(60, 100, "IN"), sch_wire((140, 100), (180, 100)), sch_label(150, 100, "OUT"), ("R1", 200, 100), sch_power(220, 100, "GND")]
    pages, done = converted(tmp_path, project(tmp_path, a=items), ("U1", "\\UU1", {"1": "IN", "7": "GND", "14": "VCC", "15": "VCC", "20": "OUT", "21": "OUT"}), ("R1", "\\UR1", {"1": "OUT", "2": "GND"}))
    assert as_the_client_reads_it(pages) == {"U1.1", "R1.2 U1.7", "U1.14 U1.15", "R1.1 U1.20 U1.21"}
    page, pins = pages["a"][-1], placed_pins(pages["a"])
    assert pins["U1", "21"] == [(140, 100)] and pins["U1", "14"] == pins["U1", "15"] != pins["U1", "7"]
    stubs = {attributes(page, r.body["lineGroup"])["NET"]["value"]: (r.body["startX"], r.body["startY"]) for r in page.records if r.type == "LINE" and (r.body["startX"], r.body["startY"]) in (*pins["U1", "7"], *pins["U1", "14"])}
    assert stubs == {"GND": pins["U1", "7"][0], "VCC": pins["U1", "14"][0]}
    assert any("隐藏的引脚" in n["note"] and n["count"] == 2 for n in done.notes.to_list())


def test_hidden_pins_without_a_net_are_moved_clear(tmp_path):
    """什么都不接的隐藏引脚。4 压在 6 脚接的导线上（V14）；3 旁边的电源端口直接放在 5 脚上，要补一段导线，正好补到它那里（V4）；9 那里什么都没有，不用动。"""
    blind = lambda first: [r | ({"PinConglomerate": r["PinConglomerate"] | 4} if r.get("Designator") in ("3", "4", "9") else {}) for r in
                           sch_part("U1", 100, 100, [("6", 100, 100, 0), ("4", 100, 100, 0), ("5", 100, 60, 0), ("3", 100, 50, 0), ("9", 100, 20, 0)], "UU1", first=first)]
    items = [blind, sch_wire((110, 100), (180, 100)), ("R1", 200, 100), sch_power(110, 60, "GND", 4, 270), ("R2", 200, 0), sch_power(180, 0, "GND", 4, 270)]
    pages, _ = converted(tmp_path, project(tmp_path, a=items), ("U1", "\\UU1", {"6": "SCL", "4": None, "5": "GND", "3": None, "9": None}), ("R1", "\\UR1", {"1": "SCL", "2": None}), ("R2", "\\UR2", {"1": "GND", "2": None}))
    assert as_the_client_reads_it(pages) == {"R1.1 U1.6", "R2.1 U1.5", "U1.3", "U1.4", "U1.9", "R1.2", "R2.2"}
    pins = placed_pins(pages["a"])
    assert pins["U1", "9"] == [(110, 20)] and len({*pins["U1", "3"], *pins["U1", "4"], *pins["U1", "5"], *pins["U1", "6"]}) == 4


def test_every_gate_of_a_chip_brings_its_hidden_power_pins(tmp_path):
    """老式的 74 系列：电源脚不属于哪个门，每个门的符号里都有。几个门仍然用同一个符号。"""
    def gate(n, x):
        def make(first):
            records = hidden(sch_part("U1", x, 0, [("1", x, 0, 180), ("2", x, 0, 180), ("14", x + 10, 20, 90), ("7", x + 10, -20, 270)], f"GATE{n}", first=first, part=n, parts=2), {"14": "VCC", "7": "GND"})
            for r, owner in zip(records[1:], (1, 2, 0, 0)):
                r["OwnerPartId"] = owner
            return records
        return make

    pages, _ = converted(tmp_path, project(tmp_path, a=[gate(1, 100), gate(2, 300), sch_wire((110, 30), (400, 30)), sch_label(350, 30, "CLK"), ("R1", 420, 30), sch_power(440, 30, "VCC")]),
                         ("U1", "\\GATE2", {"1": None, "2": None, "7": "GND", "14": "VCC"}), ("R1", "\\UR1", {"1": "CLK", "2": "VCC"}))
    page = pages["a"][-1]
    assert as_the_client_reads_it(pages) == {"U1.1", "U1.2", "R1.2 U1.14", "U1.7", "R1.1"}
    chips = [r for r in page.records if r.type == "COMPONENT" and attributes(page, r.id).get("Designator", {}).get("value") == "U1"]
    assert len(chips) == 2 and len({attributes(page, c.id)["Symbol"]["value"] for c in chips}) == 1


def test_labels_and_sheet_entries_on_a_bare_pin_get_a_wire(tmp_path):
    """网络标签直接放在引脚上、图纸入口直接碰着引脚：Altium 算连上，嘉立创EDA 要有导线（B1、V20）。标签写在原来的位置。"""
    child = [("R1", 100, 100), sch_port(120, 100, "OUT", 1)]
    top = [lambda first: sch_symbol(300, 300, "A", "Child.SchDoc", "SYMA", [("OUT", 1, 2)], first=first), ("R2", 420, 280), sch_label(440, 280, "NET"), ("R3", 600, 100), sch_label(580, 100, "NET"),
           lambda first: [r | ({"PinLength": 0} if r["RECORD"] == 2 else {}) for r in sch_part("P1", 700, 100, [("1", 700, 100, 180)], "UP1", first=first)], sch_label(700, 100, "NET")]
    pages, done = converted(tmp_path, project(tmp_path, top=top, child=child), ("R1", "\\SYMA\\UR1", {"1": None, "2": "S"}), ("R2", "\\UR2", {"1": "S", "2": "NET"}), ("R3", "\\UR3", {"1": "NET", "2": None}), ("P1", "\\UP1", {"1": "NET"}))
    assert as_the_client_reads_it(pages) == {"R1.2 R2.1", "P1.1 R2.2 R3.1", "R1.1", "R3.2"}
    shown = [(r.body["x"], r.body["y"]) for r in pages["top"][-1].records if r.type == "ATTR" and r.body["key"] == "NET" and r.body["value"] == "NET" and r.body["valueVisible"]]
    assert sorted(shown) == [(440, 280), (580, 100), (700, 100)] and not any("没有压在导线上" in n["note"] for n in done.notes.to_list())


def test_labels_that_name_no_wire_are_kept_as_text(tmp_path):
    """压在线束上的标签是线束的名称；悬空的标签原来就不起作用。都写成文字，图上不缺东西，悬空的提醒一声。"""
    items = [("R1", 100, 100), sch_label(300, 300, "LOST"), sch_label(170, 270, "M")]
    pages, done = converted(tmp_path, project(tmp_path, extra={"a": [sch_cable((150, 270), (200, 270))]}, a=items))
    texts = {r.body["value"]: (r.body["x"], r.body["y"]) for r in pages["a"][-1].records if r.type == "TEXT"}
    assert texts["LOST"] == (300, 300) and texts["M"] == (170, 270)
    assert [n["count"] for n in done.notes.to_list() if "没有压在导线上" in n["note"]] == [1]


def test_the_unwired_copy_of_a_power_pin_gets_a_named_wire(tmp_path):
    """两个部件都画了 8 脚，只有一处接了电源。嘉立创EDA 里编号相同的引脚要接同一个网络。"""
    unit = lambda n, x, uid: lambda first: [r | ({"OwnerPartId": 0} if r["RECORD"] == 2 else {}) for r in sch_part("U1", x, 0, [("8", x, 0, 0)], uid, first=first, part=n, parts=2)]
    pages, done = converted(tmp_path, project(tmp_path, a=[unit(1, 0, "UA"), unit(2, 200, "UB"), sch_power(10, 0, "VCC")]), ("U1", "\\UB", {"8": "VCC"}))
    assert {names for names in sheets.read_nets(pages)[1].values()} == {"VCC"} and as_the_client_reads_it(pages) == {"U1.8"}
    assert len({net for (_, name, *_), net in sheets.read_nets(pages)[0].items() if name == "U1"}) == 1
    assert any("几个部件都画了同一个引脚" in n["note"] for n in done.notes.to_list())


def test_a_spare_pin_that_lies_on_its_twin_still_gets_its_wire(tmp_path):
    """库里画了两个 1 脚，首尾相接，只有外面的那个接了线（X69 的天线）。"""
    part = lambda first: sch_part("ANT1", 100, 100, [("1", 100, 100, 270), ("1", 100, 110, 270)], "UA", first=first)
    pages, _ = converted(tmp_path, project(tmp_path, a=[part, sch_wire((100, 90), (100, 50), (150, 50)), ("R1", 170, 50)]), ("ANT1", "\\UA", {"1": "RF"}), ("R1", "\\UR1", {"1": "RF", "2": None}))
    where, names = sheets.read_nets(pages)
    assert {names[net] for (_, name, *_), net in where.items() if name == "ANT1"} == {"RF"} and len(placed_pins(pages["a"])["ANT1", "1"]) == 2


def test_a_pin_that_goes_to_several_pads_becomes_several_pins(tmp_path):
    """嘉立创EDA 没有引脚对应表。接了线的几个引脚叠在一起；没有接线的要错开，否则客户端报“引脚重叠”。"""
    part = lambda first: with_footprint(sch_part("Q1", 100, 100, [("1", 90, 100, 180), ("2", 110, 100, 0)], "UQ", first=first), first, ("PKG5", {"1": ["1", "2", "3"], "2": ["4", "5"]}, True))
    pages, _ = converted(tmp_path, project(tmp_path, a=[part, sch_wire((80, 100), (50, 100)), sch_label(60, 100, "S")]), ("Q1", "\\UQ", {"1": "S", "2": "S", "3": "S", "4": None, "5": None}))
    pins = placed_pins(pages["a"])
    assert as_the_client_reads_it(pages) == {"Q1.1 Q1.2 Q1.3", "Q1.4", "Q1.5"}
    assert pins["Q1", "1"] == pins["Q1", "2"] == pins["Q1", "3"] == [(80, 100)] and pins["Q1", "4"] == [(120, 100)] != pins["Q1", "5"]


def test_a_pin_that_just_misses_a_wire_is_kept_apart(tmp_path):
    """引脚离导线的端点 1.5 mil，Altium 没有连，嘉立创EDA 会连上（D33）：把引脚缩短，并提醒用户看一眼。"""
    miss = sch_wire((120, 100), (180, 100)) | {"X1_Frac": 15000, "Y1_Frac": 15000, "Y2_Frac": 15000}
    pages, done = converted(tmp_path, project(tmp_path, a=[("R1", 100, 100), miss, sch_label(150, 100, "N") | {"Location.Y_Frac": 15000}]), ("R1", "\\UR1", {"1": None, "2": None}))
    assert placed_pins(pages["a"])["R1", "2"] == [(115, 100)] and as_the_client_reads_it(pages) == {"R1.1", "R1.2"}
    note, = (n for n in done.notes.to_list() if "没有对准" in n["note"])
    assert note["effect"] == "pending" and note["objects"] == [["components", 0]]


def test_harnesses_and_masks_and_title_blocks(tmp_path):
    """线束和接线束的端口画成图形，网络靠名字；编译屏蔽写成屏蔽区域；没有引脚、不进 BOM 的器件写成图形，不当成器件。"""
    extra = {"a": [*sch_harness(200, 300, [("INT", 0.5)], first=0), sch_cable((150, 270), (200, 270))]}
    title = lambda first: [r | ({"ComponentKindVersion2": 2} if r["RECORD"] == 1 else {}) for r in sch_part("*", 600, 50, [], "UT", first=first, library="标题栏")]
    items = [sch_port(70, 270, "SPI", 0, 80) | {"HarnessType": "SPI"}, ("R1", 300, 295), sch_wire((250, 295), (280, 295)), title, {"RECORD": 211, "Location.X": 500, "Location.Y": 500, "Corner.X": 700, "Corner.Y": 600}, ("R9", 600, 550)]
    pages, done = converted(tmp_path, project(tmp_path, extra=extra, a=items), ("R1", "\\UR1", {"1": "A", "2": None}))
    page, kinds = pages["a"][-1], {d.records[0].body["title"]: d.records[0].body["docType"] for d in pages["a"] if d.doc_type == "SYMBOL"}
    assert kinds["标题栏"] == 21 and 19 not in kinds.values()  # 没有写成网络端口
    assert [(r.body["dotX1"], r.body["dotY1"], r.body["dotX2"], r.body["dotY2"], r.body["maskExpand"]) for r in page.records if r.type == "MASK_REGION"] == [(500, 600, 700, 500, True)]
    assert {"INT", "SPI"} <= {r.body["value"] for r in page.records if r.type == "TEXT"} and any("嘉立创EDA 没有线束" in n["note"] for n in done.notes.to_list())


def test_parameters_named_like_the_clients_own_attributes_are_kept_apart(tmp_path):
    """从嘉立创EDA 导到 Altium 的图，参数里带着 Channel ID、FootprintName（D33）；还有另外写了一个 Description 参数的（D13）。"""
    part = lambda first: sch_part("R1", 100, 100, [("1", 90, 100, 180)], "UR1", first=first, parameters={"Channel ID": "x", "FootprintName": "y", "Description": "另一种说法", "Tolerance": "1%"})
    pages, _ = converted(tmp_path, project(tmp_path, a=[part]), ("R1", "\\UR1", {"1": "A"}))
    page = pages["a"][-1]
    own = next(o for r in page.records if r.type == "COMPONENT" and "Designator" in (o := {k: b["value"] for k, b in attributes(page, r.id).items()}))
    bare = lambda first: [r | ({"ComponentDescription": ""} if r["RECORD"] == 1 else {}) for r in part(first)]  # 器件自己的描述空着，就用参数里的（X26）
    path = tmp_path / "b.PcbDoc"
    assert Design.of(project(tmp_path, a=[bare]), read_pcbdoc(path)).descriptions == {0: "另一种说法"} and Design.of(project(tmp_path, a=[part]), read_pcbdoc(path)).descriptions == {0: "电阻"}
    assert (own["Channel ID (Altium)"], own["FootprintName (Altium)"], own["Description"], own["Description (Altium)"], own["Tolerance"]) == ("x", "y", "电阻", "另一种说法", "1%") and own["Channel ID"] == own["Unique ID"]


def test_sheets_join_by_net_name_and_the_sheet_symbol_becomes_a_drawing(tmp_path):
    child = [("R1", 100, 100), sch_port(120, 100, "OUT", 1), sch_power(80, 100, "GND")]
    top = [lambda first: sch_symbol(300, 300, "A", "Child.SchDoc", "SYMA", [("OUT", 1, 2)], first=first), lambda first: sch_symbol(300, 100, "B", "Child.SchDoc", "SYMB", [("OUT", 1, 2)], first=first),
           ("R8", 470, 280), sch_wire((400, 280), (450, 280)), ("R9", 470, 80), sch_wire((400, 80), (450, 80))]
    parts = [("R1_A", "\\SYMA\\UR1", {"1": "GND", "2": "OUT_A"}), ("R1_B", "\\SYMB\\UR1", {"1": "GND", "2": "OUT_B"}), ("R8", "\\UR8", {"1": "OUT_A", "2": None}), ("R9", "\\UR9", {"1": "OUT_B", "2": None})]
    pages, done = converted(tmp_path, project(tmp_path, top=top, child=child), *parts)
    assert list(pages) == ["top", "child", "child_2"]  # 用了两次的图写两页，位号用板上的
    assert as_the_client_reads_it(pages) == {"R1_A.2 R8.1", "R1_B.2 R9.1", "R1_A.1 R1_B.1", "R8.2", "R9.2"}
    kinds = [r.type for r in pages["top"][-1].records]
    assert kinds.count("RECT") == 2 and "Child.SchDoc" in [r.body["value"] for r in pages["top"][-1].records if r.type == "TEXT"]


def test_a_sheet_used_twice_without_a_board_still_gets_distinct_designators(tmp_path):
    child = [("R1", 100, 100)]
    top = [lambda first: sch_symbol(300, 300, "Repeat(CH,1,2)", "Child.SchDoc", "SYMA", [], first=first)]
    pages, _ = converted(tmp_path, project(tmp_path, top=top, child=child))
    assert {name for docs in pages.values() for name, _ in placed_pins(docs)} == {"R1_1", "R1_2"}


def test_shop_numbers_are_written_where_the_bom_looks_for_them(tmp_path):
    """嘉立创EDA 出 BOM、下单认的是 Supplier Part。写在别的参数里的立创商城编号，两边都另写一份。"""
    def given(**parameters):
        pages, done = converted(tmp_path, project(tmp_path, a=[lambda first: sch_part("R1", 100, 100, [("1", 90, 100, 180)], "UR1", first=first, parameters=parameters)]), ("R1", "\\UR1", {"1": "A"}))
        own = {k: b["value"] for r in pages["a"][-1].records if r.type == "COMPONENT" for k, b in attributes(pages["a"][-1], r.id).items() if "Designator" in attributes(pages["a"][-1], r.id)}
        board = next(r.body["attrs"] for r in done.documents[-1].records if r.type == "COMPONENT")
        assert {k: v for k, v in own.items() if k in keys} == {k: v for k, v in board.items() if k in keys}
        return tuple(own.get(k) for k in keys)

    keys = "Manufacturer", "Manufacturer Part"
    assert given(Manufacturer_Name="YAGEO", Manufacturer_Part_Number="CC0603") == ("YAGEO", "CC0603") and given(**{"制造商": "风华", "厂家型号": "0603B"}) == ("风华", "0603B")
    assert given(Manufacturer="TI", **{"Manufacturer 1": "别家", "PartNumber": "TPS1"}) == ("TI", "TPS1") and given(**{"Manufacturer Part": "", "MPN": "X"}) == (None, "")  # 有这一项、只是空着的，不改
    keys = "Supplier Part", "Supplier"
    assert given(**{"LCSC Part #": "C8304"}) == ("C8304", "LCSC") and given(Supplier="LC", SuppliersPartNumber=" C8304 ") == ("C8304", "LC")
    assert given(**{"Supplier Part": "C17", "LCSC": "C8304"}) == ("C17", None) and given(Value="C104", Supplier="Digi-Key") == (None, "Digi-Key")


def test_buses_are_written_as_buses(tmp_path):
    items = [sch_bus((100, 200), (150, 200), (150, 80)), sch_label(110, 200, "D[0..1]"), ("R1", 200, 100), sch_wire((160, 100), (180, 100)), sch_label(165, 100, "D0"),
             {"RECORD": 37, "OwnerPartId": -1, "Location.X": 160, "Location.Y": 100, "Corner.X": 150, "Corner.Y": 110, "LineWidth": 1}]
    pages, _ = converted(tmp_path, project(tmp_path, a=items), ("R1", "\\UR1", {"1": "D0", "2": None}))
    page = pages["a"][-1]
    bus, = (r for r in page.records if r.type == "BUS")
    assert attributes(page, bus.id)["NET"]["value"] == "D[0:1]" and sum(r.type == "LINE" and r.body["lineGroup"] == bus.id for r in page.records) == 2
    assert [r.body["points"] for r in page.records if r.type == "POLY"] == [[{"x": 160, "y": 100}, {"x": 150, "y": 110}]]
    assert as_the_client_reads_it(pages) == {"R1.1", "R1.2"}


def test_chips_with_several_units_and_no_erc_marks(tmp_path):
    """每个部件的记录里都存着全部部件的引脚。电源直接放在其中一个的引脚上，那个引脚要缩短，两个部件仍然用同一个符号。"""
    def unit(n, x):
        def make(first):
            records = sch_part("U1", x, 0, [("1", x, 0, 0), ("2", x, 0, 0)], f"UNIT{n}", first=first, part=n, parts=2)
            records[1]["OwnerPartId"], records[2]["OwnerPartId"] = 1, 2
            return records
        return make

    pages, _ = converted(tmp_path, project(tmp_path, a=[("R1", 500, 500), unit(1, 100), ("R2", 130, 0), unit(2, 300), {"RECORD": 22, "Location.X": 310, "Location.Y": 0}]))
    page = pages["a"][-1]
    chips = [r for r in page.records if r.type == "COMPONENT" and attributes(page, r.id).get("Designator", {}).get("value") == "U1"]
    assert len(chips) == 2 and len({attributes(page, c.id)["Symbol"]["value"] for c in chips}) == 1 and len({c.body["partId"] for c in chips}) == 2
    assert len({attributes(page, c.id)["Unique ID"]["value"] for c in chips}) == 1  # 同一个器件的两个部件
    marks = [r.body for r in page.records if r.type == "ATTR" and r.body["key"] == "NO_CONNECT"]
    assert [m["value"] for m in marks] == ["yes"] and marks[0]["parentId"].startswith(chips[1].id)


def test_units_from_different_libraries_still_share_one_symbol(tmp_path):
    """同一个器件的两个部件，库元件名写得不一样（X14 的 IMU）：符号不同，客户端就拆成两个器件。"""
    unit = lambda n, x, library: lambda first: sch_part("IMU", x, 0, [(str(n), x, 0, 0)], f"UNIT{n}", first=first, part=n, parts=2, library=library)
    pages, _ = converted(tmp_path, project(tmp_path, a=[unit(1, 0, "MPU-9250"), unit(2, 200, "MPU-9250-QFN")]), ("IMU", "\\UNIT2", {"1": None, "2": None}))
    page = pages["a"][-1]
    chips = [attributes(page, r.id) for r in page.records if r.type == "COMPONENT" and "Designator" in attributes(page, r.id)]
    assert len(chips) == 2 and all(len({c[key]["value"] for c in chips}) == 1 for key in ("Symbol", "Device", "Designator", "Unique ID"))


def test_title_block_texts_are_filled_in(tmp_path):
    frame = [{"RECORD": 39, "FileName": "公司模板.SchDot"}, {"RECORD": 4, "owner": 0, "Text": "=Title", "Location.X": 10, "Location.Y": 10}, {"RECORD": 4, "owner": 0, "Text": "=SheetNumber", "Location.X": 10, "Location.Y": 20},
             {"RECORD": 41, "Name": "Title", "Text": "电源板"}, sch_wire((0, 0), (100, 0)) | {"owner": 0}]
    pages, _ = converted(tmp_path, project(tmp_path, a=frame))
    symbol = next(d for d in pages["a"] if d.doc_type == "SYMBOL" and d.records[0].body["docType"] == 20)
    assert symbol.records[0].body["title"] and {"电源板", "1"} <= {r.body["value"] for r in symbol.records if r.type == "TEXT"}
    assert not any(r.type in ("WIRE", "LINE") for r in pages["a"][-1].records)  # 图框里的线不接电


def test_expressions_that_go_round_in_circles_are_left_alone():
    values = {"title": "=Title", "a": "=B", "b": "=A", "rev": "2", "full": "='V' + Rev"}
    look = lambda name: values.get(name.lower())
    assert resolve("=Rev", look) == "2" and resolve("=Full", look) == "V2" and resolve("=缺", look) == "=缺" and resolve("普通", look) == "普通"
    assert resolve("=A", look).startswith("=") and resolve("=Title", look).startswith("=")


def test_overlined_names():
    assert overlined("R\\S\\T\\") == "~RST~" and overlined("E\\N\\A") == "~EN~A" and overlined("PLAIN") == "PLAIN"


@pytest.mark.parametrize("bits", [1, 4, 8, 24, 32])
def test_bitmaps_become_png(bits):
    """左下角红，右上角蓝。标准库没有 PNG 的读取，这里自己解开看像素。"""
    import base64
    import zlib

    width, height = 3, 2
    red, blue, white = (0, 0, 255), (255, 0, 0), (255, 255, 255)  # BMP 里是蓝绿红
    rows = [[red, white, white], [white, white, blue]] if bits != 1 else [[red, blue, blue], [blue, blue, blue]]
    table = [red, blue] if bits == 1 else [white, red, blue]
    packed = b""
    for row in rows:
        if bits >= 24:
            line = b"".join(bytes(c) + b"\0" * (bits // 8 - 3) for c in row)
        else:
            value = 0
            for c in row:
                value = value << bits | table.index(c)
            pad = -len(row) * bits % 8
            line = (value << pad).to_bytes((len(row) * bits + pad) // 8, "big")
        packed += line + b"\0" * (-len(line) % 4)
    palette = b"".join(bytes(c) + b"\0" for c in table) if bits <= 8 else b""
    offset = 54 + len(palette)
    bmp = b"BM" + struct.pack("<IHHI", offset + len(packed), 0, 0, offset) + struct.pack("<IiiHHIIiiII", 40, width, height, 1, bits, 0, len(packed), 0, 0, len(table) if bits <= 8 else 0, 0) + palette + packed
    png = base64.b64decode(picture(bmp).split(",", 1)[1])
    raw = zlib.decompress(png[png.index(b"IDAT") + 4 : png.index(b"IEND") - 8])
    pixel = lambda x, y: tuple(raw[y * (width * 3 + 1) + 1 + 3 * x :][:3])
    assert pixel(0, 1) == (255, 0, 0) and pixel(2, 0) == (0, 0, 255)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("mirrored", [False, True])
def test_pictures_in_turned_parts_stay_upright_in_their_box(tmp_path, rotation, mirrored):
    """Altium 的图片总是正着画。客户端里图片绕自己的左上角转，再左右翻；器件转了、翻了，它跟着一起动。量出来的规则，见 docs/eprj3-format.md。"""
    corners = [(110, 190), (170, 230)]
    box = {"RECORD": 30, "OwnerPartId": 1, "Location.X": corners[0][0], "Location.Y": corners[0][1], "Corner.X": corners[1][0], "Corner.Y": corners[1][1], "Orientation": rotation // 90, "EmbedImage": "T", "FileName": "a.png"}
    records = sch_part("U1", 100, 200, [("1", 100, 200, 180)], "UU1", first=0, rotation=rotation, mirrored=mirrored, drawings=[box])
    (tmp_path / "a.SchDoc").write_bytes(schdoc(records, images={"a.png": b"\x89PNG"}))
    pages, _ = converted(tmp_path, arrange([tmp_path / "a.SchDoc"], 0), ("U1", "\\UU1", {"1": None}))
    page, found = pages["a"][-1], [r.body for d in pages["a"][:-1] for r in d.records if r.type == "OBJ"]
    part, one = next(r.body for r in page.records if r.type == "COMPONENT" and "Designator" in attributes(page, r.id)), found[0]

    def moved(p, turn, flip, x, y):
        for _ in range(turn // 90):
            p = -p[1], p[0]
        return x + (-p[0] if flip else p[0]), y + p[1]

    seen = [moved(moved(p, one["rotation"], one["isMirror"], one["startX"], one["startY"]), part["rotation"], part["isMirror"], part["x"], part["y"]) for p in ((0, 0), (one["width"], 0), (one["width"], -one["height"]))]
    assert len(found) == 1 and seen == [(110, 230), (170, 230), (170, 190)]  # 左上角、右上角、右下角


def test_pictures_that_cannot_be_read_are_left_out():
    assert picture(b"") == "" and picture(b"BM\0\0") == "" and picture(b"\x89PNG....").startswith("data:image/png")


def test_pictures_that_are_not_in_the_file_are_mentioned(tmp_path):
    """只写了路径的图片，Altium 也要找到那个文件才画得出来。"""
    logo = lambda name: {"RECORD": 30, "OwnerPartId": -1, "Location.X": 300, "Location.Y": 300, "Corner.X": 350, "Corner.Y": 320, "FileName": name}
    (tmp_path / "a.SchDoc").write_bytes(schdoc([logo("C:\\logo.png"), logo("odd.xyz"), logo("fine.png")], images={"odd.xyz": b"????", "fine.png": b"\x89PNG"}))
    pages, done = converted(tmp_path, arrange([tmp_path / "a.SchDoc"], 0))
    assert len([r for r in pages["a"][-1].records if r.type == "OBJ"]) == 1
    assert {text: count for text, count in done.notes.items() if "图片" in text} == {"图片没有嵌在 .SchDoc 里，里面只写着图片文件的路径，没有画出来": 1, "图片的格式不认识，没有画出来": 1}


# ---- 真实的工程 ----


def read_back(done, unlike=()):
    """从写出的图页里把网表读回来，每个引脚的网络名都要和 PCB 上的焊盘一样。→ (比过的引脚, 板上没有的器件)。unlike：原设计就没有同步的网络，不比。"""
    pcb = next(d for d in done.documents if d.doc_type == "PCB")
    unique = {r.body["attrs"]["Unique ID"]: r.id for r in pcb.records if r.type == "COMPONENT"}
    on_board = {(json.loads(r.id)[1], json.loads(r.id)[2]): r.body["padNet"] for r in pcb.records if r.type == "PAD_NET"}
    compared, missing = 0, set()
    for uid, (props, found) in sheets.parts_of(sheets.pages_of(done.files)).items():
        if uid not in unique:
            missing.add(props["Designator"])
            continue
        for number, net in found.items():
            if (key := (unique[uid], number)) in on_board:
                compared += 1
                assert net == on_board[key] or net in unlike or on_board[key] in unlike, (props["Designator"], number)
    return compared, missing


@pytest.mark.parametrize("case_id, count, pins, loose", [("C1", 4, 140, set()), ("C2", 1, 71, {"R3", "TP7", "NetCboot_1", "NetRpg_1"}), ("C3", 7, 672, set()), ("C4", 1, 711, set())])
def test_real_projects_keep_every_connection_of_the_board(case_id, count, pins, loose):
    """从写出的图页里把网表读回来，每个引脚的网络名都要和 PcbDoc 里 Altium 自己存的一样。"""
    path = load_cases()[case_id].pcbdoc_path(default_data_dir())
    if not path.is_file() or not list(path.parent.glob("sch/*.SchDoc")):
        pytest.skip(f"{case_id} 的原理图未下载")
    board = read_pcbdoc(path)
    design, others = find_schematic(path, board)
    assert (len(design.schematic.pages), design.match.matched, design.match.different, others) == (count, pins, [], {})
    done = convert(board, schematic=design, ms=0)
    assert read_back(done) == (pins, loose)
    for name, text in done.files.items():  # 引用的符号、器件、封装都在同一个文件里
        if name.endswith(".esch2"):
            docs = eprj3.loads(text)
            here = {d.uuid for d in docs}
            assert {r.body["value"] for r in docs[-1].records if r.type == "ATTR" and r.body["key"] in ("Symbol", "Device", "Footprint")} <= here
            assert [d.doc_type for d in docs] == sorted((d.doc_type for d in docs), key=["SYMBOL", "FOOTPRINT", "DEVICE", "SCH_PAGE"].index)


@pytest.mark.parametrize("case_id, count, pins, different", [
    ("B9", 3, 68, 0),  # 工程文件是俄文系统存的
    ("B18", 14, 350, 0),  # 线束套着线束
    ("B20", 10, 464, 0),  # 重复通道直接相连，引脚对应表
    ("D14", 4, 231, 0),  # 电源端口接到端口上，只在本页有效
    ("D26", 7, 300, 0),  # 公制，坐标差一点点
    ("V4", 1, 175, 0),  # 隐藏的空脚旁边是要补导线的电源
    ("V14", 16, 1062, 0),  # 隐藏的空脚压在导线上
    ("V20", 13, 676, 0),  # 公用的图，位号在板子上另外编过
    ("W2", 8, 274, 0),  # 重复通道接总线
    ("X73", 9, 412, 138),  # 板上用的不是图上当前的封装；按键的四个脚是在板上直接接的
    ("X83", 14, 1189, 0),  # 标签写成 I2C.SCL
])
def test_boards_from_the_trial_stay_connected(case_id, count, pins, different):
    """加测里出过错的板子，各代表一种情况。"""
    path = load_cases(repo_root() / "tests" / "sheets.toml")[case_id].pcbdoc_path(default_data_dir())
    if not path.is_file() or not (path.parent / "sch").is_dir():
        pytest.skip(f"{case_id} 的原理图未下载")
    board = read_pcbdoc(path)
    design, _ = find_schematic(path, board)
    assert (len(design.schematic.pages), design.match.matched, len(design.match.different), design.schematic.missing) == (count, pins, different, [])
    unlike = {name for net, name in design.match.names.items() if net in {design.nets.pins[key] for key in design.match.unlike} | _alone(design)}  # 只有一个引脚的网络，图上没有地方写名字（V14 的 U8.10）
    read_back(convert(board, schematic=design, ms=0), unlike)
