"""证书里原理图的两项：客户端读到的与 SchDoc 逐条对照，按原理图更新 PCB 会不会改动板子。"""

import json

import pytest
import sheets
from fake_client import CASES, FakeClient, board_of, fab_as_export, fab_of, run, valid
from synthetic import build_cfb, parts_pcbdoc, sch_label, sch_part, sch_power, sch_wire, with_footprint
from test_schematic import project, resistor

from portproof import certificate, eprj3, migrate
from portproof.cases import default_data_dir, load_cases
from portproof.pcbdoc import read_pcbdoc
from portproof.schematic import Design
from portproof.schverify import SchematicReport, check_schematic, check_sync
from portproof.writer import convert

BOARD = [("R1", "\\UR1", {"1": "VCC", "2": "MID"}), ("R2", "\\UR2", {"1": "MID", "2": "GND"})]
DIVIDER = [("R1", 100, 100), ("R2", 200, 100), sch_wire((120, 100), (180, 100)), sch_label(150, 100, "MID"), sch_power(80, 100, "VCC"), sch_power(220, 100, "GND", 4, 270)]


def fitted(name, x, y, uid=None):
    """板上没有的电阻，带着板上别处用过的封装：更新 PCB 时会补到板上，所以客户端的网表里有它。"""
    return lambda first: with_footprint(resistor(name, x, y, first, uid), first, ("PKG2", {}, True))


def written(tmp_path, items, *parts):
    """转换一个小工程，返回 (原理图, 板子, 客户端读到的)。"""
    path = tmp_path / "b.PcbDoc"
    path.write_bytes(build_cfb(parts_pcbdoc(list(parts))))
    board = read_pcbdoc(path)
    design = Design.of(project(tmp_path, a=items), board)
    root = convert(board, schematic=design, ms=0).write(tmp_path / "out")
    pcb = next(d for d in eprj3.loads(next(root.glob("pcb/*.epcb2")).read_text(encoding="utf-8")) if d.doc_type == "PCB")
    names = {r.body["parentId"]: r.body["value"] for r in pcb.records if r.type == "ATTR" and r.body["key"] == "Designator"}
    comps = [[r.id, names[r.id], r.body["x"], r.body["y"], r.body["angle"], r.body["layerId"]] for r in pcb.records if r.type == "COMPONENT"]
    pads = [[c + local, number, 0, 0, r.body["padNet"], c] for r in pcb.records if r.type == "PAD_NET" for _, c, number, local in [json.loads(r.id)]]
    return design, board, sheets.client_reading(root, comps, pads)


def test_a_faithful_schematic_passes_both_checks(tmp_path):
    design, board, read = written(tmp_path, DIVIDER, *BOARD)
    sheet, (sync, notes) = check_schematic(design, board, read), check_sync(design, board, read)
    assert (sheet.status, sync.status, notes) == ("pass", "pass", []), (sheet.examples, sync.examples)
    assert (sheet.details["components"], sheet.details["pins"], sheet.details["parameters"]) == (2, 4, 2)
    assert "接法全部相同" in sync.summary and "没有任何变动" in sync.summary


def test_every_kind_of_mistake_in_the_schematic_is_named(tmp_path):
    design, board, read = written(tmp_path, DIVIDER, *BOARD)
    good = json.loads(read["netlist"])["components"]
    r1, r2 = (next(k for k, c in good.items() if c["props"]["Designator"] == name) for name in ("R1", "R2"))

    def told(change, **more):
        parts = json.loads(json.dumps(good))
        change(parts)
        found = check_schematic(design, board, {**read, "netlist": json.dumps({"components": parts}), **more})
        assert found.status == "fail"
        return " ".join(found.examples)

    assert "R1.2：PcbDoc 里是 MID，客户端为 GND" in told(lambda p: p[r1]["pinInfoMap"]["2"].update(net="GND"))
    assert "客户端为 未连接" in told(lambda p: p[r2]["pinInfoMap"]["1"].update(net=""))
    assert "少了器件 R1" in told(lambda p: p.pop(r1))
    assert "多了器件 R9" in told(lambda p: p.update(new={"props": {"Designator": "R9"}, "pinInfoMap": {}}))
    assert "R2 少了引脚 1" in told(lambda p: p[r2]["pinInfoMap"].pop("1"))
    assert "R2 多了引脚 3" in told(lambda p: p[r2]["pinInfoMap"].update({"3": {"net": ""}}))
    assert "R1 的参数 comment 与图上不同" in told(lambda p: p[r1]["props"].update(Name="1K")) and "1K" not in told(lambda p: p[r1]["props"].update(Name="1K"))  # 内容是自由文字，不进摘要
    assert "原图有 1 页，客户端读到 2 页" in told(lambda p: None, pages=[["a", "b"]])
    stopped = check_schematic(design, board, {**read, "netlist": None, "problems": [{"type": "fatalError", "rule": "MISSFOOTPRINT", "primitives": [{"name": "R1"}]}, {"type": "warn", "rule": "X"}]})
    assert stopped.status == "fail" and stopped.examples == ["没有封装：R1"]


def test_pins_that_come_together_or_apart_are_found_without_net_names(tmp_path):
    """板上没有的网络没有名字可比，就比哪些引脚连在一起。"""
    items = [fitted("R1", 100, 100), fitted("R2", 200, 100), sch_wire((120, 100), (180, 100)), ("R3", 100, 300)]
    design, board, read = written(tmp_path, items, ("R3", "\\UR3", {"1": "A", "2": None}))
    assert check_schematic(design, board, read).status == "pass"
    parts = json.loads(read["netlist"])
    next(c for c in parts["components"].values() if c["props"]["Designator"] == "R2")["pinInfoMap"]["1"]["net"] = "别的"
    found = check_schematic(design, board, {**read, "netlist": json.dumps(parts)})
    assert found.examples == ["R1.2 连着的引脚与图上不同", "R2.1 连着的引脚与图上不同"]


def test_repeated_designators_get_a_number_and_parts_without_pins_are_only_counted(tmp_path):
    """嘉立创EDA 按位号认器件。板上有的那个不改，别的加上序号。没有引脚的不在客户端的网表里。"""
    items = [fitted("R3", 100, 100, "UA"), lambda first: resistor("R3", 200, 200, first, "UB"), ("R3", 300, 300), lambda first: sch_part("*", 0, 0, [], "UT", first=first)]
    design, board, read = written(tmp_path, items, ("R3", "\\UR3", {"1": "A", "2": None}))
    assert sorted(design.designators.values()) == ["*", "R3", "R3_2", "R3_3"]
    found = check_schematic(design, board, read)
    assert found.status == "pass" and "2 个器件" in found.summary and "另有 2 个不在板上" in found.summary  # 没有封装可用的 R3_3 和标题栏


def test_what_an_update_changes_must_be_what_the_design_left_unsynchronised(tmp_path):
    """R3 只在图上，H1 只在板上，R2 在板上叫 R20：更新时照样会变，和 Altium 里一样，写成提醒。"""
    parts = [BOARD[0], ("R20", "\\UR2", {"1": "MID", "2": "GND"}), ("H1", "", {"1": None})]
    design, board, read = written(tmp_path, DIVIDER + [("R3", 300, 300)], *parts)
    sync, notes = check_sync(design, board, read)
    assert sync.status == "pass" and "本来就没有同步的变了" in sync.summary, sync.examples
    assert [(n["count"], n["effect"]) for n in notes] == [(1, "pending")] * 3
    assert "（R3）" in notes[0]["note"] and "（H1）" in notes[1]["note"] and "板上 R20，图上 R2" in notes[2]["note"]


@pytest.mark.parametrize("gone, added, near, told", [
    ([[1, 0, 0, 100, 0, 10]], [[1, 0, 0, 40, 0, 10], [1, 40, 0, 100, 0, 10]], [], ""),  # 断成两段
    ([[1, 0, 0, 40, 0, 10], [1, 40, 0, 100, 0, 10]], [[1, 100, 0, 0, 0, 10]], [], ""),  # 并成一根
    ([[1, 20, 0, 22, 0, 10]], [], [[1, 0, 0, 100, 0, 10]], ""),  # 压在别的走线里的一小截去掉了
    ([[1, 200, 700, 202, 700, 10]], [], [], ""),  # 整根落在焊盘里
    ([[1, 0, 0, 100, 0, 10]], [[1, 0, 0, 90, 0, 10]], [], "线条少了一截，在 (2.51, 0.00) mm"),
    ([[1, 0, 0, 100, 0, 10]], [[1, 0, 0, 100, 0, 12]], [], "线条多了一截"),
    ([[1, 0, 0, 100, 0, 10]], [[2, 0, 0, 100, 0, 10]], [], "线条少了一截"),  # 换了一层
    ([[3, 200, 700, 202, 700, 10]], [], [], "线条少了一截"),  # 丝印和焊盘不相干
])
def test_lines_are_compared_by_shape_when_the_client_tidies_them(tmp_path, gone, added, near, told):
    """按原理图更新 PCB 时，客户端会顺手把走线断开、并起来，铜的形状不变（V7、B29、D14、V5）。"""
    design, board, read = written(tmp_path, DIVIDER, *BOARD)
    read["after"] = json.loads(json.dumps(read["before"]))
    read["after"]["count"]["LINE"] = 99  # 根数变了不要紧
    sync, _ = check_sync(design, board, {**read, "redrawn": {"gone": gone, "added": added, "near": near}})
    assert sync.status == ("fail" if told else "pass") and told in " ".join(sync.examples), sync.examples


@pytest.mark.parametrize("change, told", [
    (lambda r: r["after"]["comps"][0].__setitem__(2, 5), "R1 挪了位置"),
    (lambda r: r["after"]["comps"][0].__setitem__(1, "R7"), "R1 改名为 R7"),
    (lambda r: r["after"]["comps"].pop(0), "R1 没有了"),
    (lambda r: r["after"]["comps"].append(["x", "Q1", 0, 0, 0, 1]), "多了 Q1"),
    (lambda r: next(p for p in r["after"]["pads"] if p[4] == "VCC").__setitem__(4, "别的"), "R1.1 的网络由 VCC 变成 别的"),
    (lambda r: r["after"]["count"].__setitem__("LINE", 0), "LINE 由 1 个变成 0 个"),
])
def test_anything_else_an_update_changes_is_a_failure(tmp_path, change, told):
    design, board, read = written(tmp_path, DIVIDER, *BOARD)
    change(read)
    sync, _ = check_sync(design, board, read)
    assert sync.status == "fail" and told in sync.examples


def test_a_pin_that_goes_nowhere_may_be_called_anything(tmp_path):
    """引脚上一小段没有接到别处的导线：Altium 不给网络，嘉立创EDA 给一个，更新时写到焊盘上。电气上没有区别，只提醒。"""
    design, board, read = written(tmp_path, DIVIDER + [("R3", 300, 300), sch_wire((320, 300), (330, 300))], *BOARD, ("R3", "\\UR3", {"1": "OLD", "2": None}))
    pad = lambda number: next(p for p in read["after"]["pads"] if p[1] == number and p[5] == next(c[0] for c in read["after"]["comps"] if c[1] == "R3"))
    pad("2")[4] = "$1N23"
    pad("1")[4] = ""
    assert check_schematic(design, board, read).status == "pass"
    sync, notes = check_sync(design, board, read)
    assert sync.status == "pass" and sync.details["single"] == 2 and [n["count"] for n in notes] == [2] and "R3.1" in notes[0]["note"] and "R3.2" in notes[0]["note"]


def test_pads_without_a_pin_on_the_sheet_lose_their_net(tmp_path):
    """散热焊盘在板上接了 GND，图上没有这个引脚：更新 PCB 时网络会去掉，和 Altium 一样，提醒一声（B2、V16）。"""
    design, board, read = written(tmp_path, DIVIDER, ("R1", "\\UR1", {"1": "VCC", "2": "MID", "9": "GND"}), BOARD[1])
    sync, notes = check_sync(design, board, read)
    assert sync.status == "pass" and "本来就没有同步的变了" in sync.summary and [n["count"] for n in notes] == [1] and "（R1.9）" in notes[0]["note"]


def test_pads_that_share_a_number_all_get_the_net(tmp_path):
    """模块的 1 脚有两个焊盘，板上只有一个接了网络（X11 的 WT1）：更新时两个都接上，只提醒。"""
    design, board, read = written(tmp_path, DIVIDER, *BOARD)
    for when, net in (("before", ""), ("after", "VCC")):
        first = next(p for p in read[when]["pads"] if p[4] == "VCC")
        read[when]["pads"].append(["twin", *first[1:4], net, first[5]])
    sync, notes = check_sync(design, board, read)
    assert sync.status == "pass" and [n["count"] for n in notes] == [1] and "编号相同的几个焊盘" in notes[0]["note"], sync.examples


def test_nets_that_were_never_synchronised_are_compared_by_their_pins_only(tmp_path):
    """板上 R1.2 和 R2.1 是同一个网络，图上断开了：名字只能归其中一边，另一边叫别的名字不算错。"""
    items = [("R1", 100, 100), ("R2", 200, 100), sch_power(80, 100, "VCC"), sch_power(220, 100, "GND", 4, 270), ("R3", 400, 100), sch_wire((120, 100), (120, 200)), sch_wire((180, 100), (180, 300), (380, 300), (380, 100))]
    design, board, read = written(tmp_path, items, ("R1", "\\UR1", {"1": "VCC", "2": "MID"}), ("R2", "\\UR2", {"1": "MID", "2": "GND"}), ("R3", "\\UR3", {"1": "MID", "2": None}))
    assert design.match.different == [("R1", "2"), ("R2", "1"), ("R3", "1")] and check_schematic(design, board, read).status == "pass"


def test_an_update_the_client_refuses_is_a_failure(tmp_path):
    design, board, read = written(tmp_path, DIVIDER, *BOARD)
    sync, _ = check_sync(design, board, {**read, "updated": False, "problems": [{"type": "fatalError", "rule": "", "primitives": [{"name": "MH1"}]}]})
    assert sync.status == "fail" and "不肯按原理图更新 PCB" in sync.summary and sync.examples == ["异常数据：MH1"]


def test_a_client_that_cannot_update_the_board_is_not_a_difference(tmp_path):
    """别的版本可能没有这个接口，或者一直做不完：那不是工程的问题，说明没有试就行。"""
    design, board, read = written(tmp_path, DIVIDER, *BOARD)
    sync, notes = check_sync(design, board, {**read, "updated": None, "after": None, "untried": "这一版客户端没有按原理图更新 PCB 的接口"})
    assert sync.status == "pass" and notes == [] and "4 个引脚，接法全部相同。没有试按原理图更新 PCB：这一版客户端没有" in sync.summary


# ---- 整条流程 ----


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_the_certificate_covers_the_schematic(tmp_path, monkeypatch):
    result, data, client = run("C1", tmp_path, monkeypatch)
    valid(data, certificate.schema())
    assert data["verdict"] == "PASS" and "原理图的器件、参数和网表与 SchDoc 一致" in data["conclusion"]
    assert (data["schematic"]["pages"], data["schematic"]["components"], data["schematic"]["pins"]) == (4, 41, 140) and data["schematic"]["board"]["different"] == []
    assert len(data["schematic"]["files"]) == 4 and data["schematic"]["project"].endswith(".PrjPcb")
    text, page = certificate.to_text(data), result.html.read_text(encoding="utf-8")
    assert "原理图与 PCB" in text and "原理图" in page and not any("目前只迁移 PCB" in line for line in certificate.not_covered(data))
    client.sheet_problems = [{"severity": "error", "code": "REF_DANGLING", "type": "ATTR", "message": "引用的封装不存在", "fileLine": 3}]
    again = migrate.check(result.project).data  # 再核对一次时，按转换记录找回原来的原理图
    assert again["schematic"] == data["schematic"] and [c["key"] for c in again["checks"] if c["status"] == "fail"] == ["format"]
    assert "Debugger.ecfg 第 3 行 ATTR：引用的封装不存在" in again["checks"][0]["examples"]  # 一共五个文件，说清是哪一个


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_a_wrong_schematic_fails_the_certificate_and_a_lost_window_is_reported(tmp_path, monkeypatch):
    def change(read):
        parts = json.loads(read["netlist"])
        next(c for c in parts["components"].values() if c["props"]["Designator"] == "U1")["pinInfoMap"]["1"]["net"] = "GND"
        read["netlist"] = json.dumps(parts)

    _, data, _ = run("C1", tmp_path, monkeypatch, change_sheets=change)
    assert data["verdict"] == "FAIL" and [c["key"] for c in data["checks"] if c["status"] == "fail"] == ["schematic"]

    def broken(read):
        raise migrate.eda.ClientError("客户端没有读到原理图")

    _, data, _ = run("C1", tmp_path / "b", monkeypatch, change_sheets=broken)
    assert data["verdict"] == "FAIL" and [c["key"] for c in data["checks"] if c["status"] == "fail"] == ["schematic", "sync"]


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_pins_that_differ_from_the_board_ask_for_a_look(tmp_path, monkeypatch):
    """图上读出来的和 PcbDoc 不同：可能是原设计没有同步，也可能是没有读对，不能说通过。"""
    board, source = board_of("C1"), load_cases()["C1"].pcbdoc_path(default_data_dir())
    report = migrate.nearby_schematic(source, board)
    report.design.match.different.append(("U1", "1"))
    client = FakeClient(board, fab_as_export("C1"))
    monkeypatch.setattr(migrate.eda, "Client", lambda *given: client)
    monkeypatch.setattr(migrate.eda, "open_projects", lambda *given: [])
    result = migrate.run(board, source, tmp_path / "out", fab=fab_of("C1"), drawing=report)
    data = result.data
    valid(data, certificate.schema())
    assert data["verdict"] == "REVIEW" and "有 1 个引脚与 PcbDoc 里的不同" in data["conclusion"] and data["schematic"]["board"]["different"] == ["U1.1"]
    assert "U1.1" in certificate.to_text(data) and "PCB 的各项比对都与原厂制造文件一致" in data["conclusion"] and "<li>U1.1</li>" in result.html.read_text(encoding="utf-8")
    look, *others = certificate.advice(data)
    assert "那 1 个引脚" in look and not any("Gerber" in line for line in others)  # 已经和原厂文件对过了，不用再去找


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_without_a_schematic_the_reason_is_given_and_the_board_still_passes(tmp_path, monkeypatch):
    board, source = board_of("C1"), load_cases()["C1"].pcbdoc_path(default_data_dir())
    client = FakeClient(board, fab_as_export("C1"))
    monkeypatch.setattr(migrate.eda, "Client", lambda *given: client)
    monkeypatch.setattr(migrate.eda, "open_projects", lambda *given: [])
    result = migrate.run(board, source, tmp_path / "out", fab=fab_of("C1"), drawing=SchematicReport(None, "没有迁移：附近没有找到这块板子的 .SchDoc"))
    assert result.data["verdict"] == "PASS" and result.data["schematic"] == {"files": [], "project": None, "trouble": "没有迁移：附近没有找到这块板子的 .SchDoc"}
    assert "原理图：没有迁移：附近没有找到" in certificate.to_text(result.data)
    assert any("原理图没有迁移：附近没有找到" in line for line in certificate.not_covered(result.data)) and not (result.project / "sch").exists()


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_a_crash_in_the_schematic_does_not_take_the_board_down(monkeypatch):
    from portproof import schwriter

    board, source = board_of("C1"), load_cases()["C1"].pcbdoc_path(default_data_dir())
    report, said = migrate.nearby_schematic(source, board), []
    monkeypatch.setattr(schwriter.SchematicWriter, "write", lambda *given: 1 / 0)
    conversion = migrate.convert_all(board, report, said.append)
    assert report.design is None and "ZeroDivisionError" in report.trouble and any("原理图没有迁移" in s for s in said) and not any(name.startswith("sch/") for name in conversion.files)
