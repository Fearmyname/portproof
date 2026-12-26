"""用户说的是哪块板：文件、文件夹、Altium 工程文件、带引号的路径、file:// 链接，以及说错时给出的提示。"""

import pytest
from synthetic import build_cfb, parts_pcbdoc, sch_label, sch_symbol, schdoc
from test_schematic import resistor

from portproof.locate import LocateError, as_path, boards_in, find_schematic, locate, open_schematic
from portproof.pcbdoc import read_pcbdoc
from portproof.schematic import SchematicError


@pytest.fixture
def folder(tmp_path):
    place = tmp_path / "我的 板子"
    (place / "PCB").mkdir(parents=True)
    (place / "PCB" / "电源.PcbDoc").write_bytes(b"x" * 2048)
    return place


def test_a_file_a_folder_and_a_project_all_lead_to_the_board(folder):
    board = folder / "PCB" / "电源.PcbDoc"
    for encoding in ("utf-8-sig", "gbk"):
        (folder / "电源.PrjPcb").write_bytes("[Design]\r\n[Document1]\r\nDocumentPath=电源.SchDoc\r\n[Document2]\r\nDocumentPath=PCB\\电源.PcbDoc\r\n".encode(encoding))
        assert locate(folder / "电源.PrjPcb") == board
    for target in (board, folder, str(board), f'"{board}"', f"  '{board}' ", board.as_uri(), folder.as_uri()):
        assert locate(target) == board, target


def test_home_and_links_are_understood(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert as_path("~/a.PcbDoc") == tmp_path / "a.PcbDoc"
    assert as_path((tmp_path / "有 空格.PcbDoc").as_uri()) == tmp_path / "有 空格.PcbDoc"


def test_what_is_wrong_and_what_is_nearby(folder):
    board = folder / "PCB" / "电源.PcbDoc"
    with pytest.raises(LocateError, match="电源.PcbDoc（2 KB"):  # 名字写错，列出附近的
        locate(board.with_name("电原.PcbDoc"))
    (board.with_name("电源.SchDoc")).write_bytes(b"x")
    with pytest.raises(LocateError, match="是原理图"):
        locate(board.with_name("电源.SchDoc"))
    with pytest.raises(LocateError, match="当前目录是"):
        locate("没有这个目录/a.PcbDoc")
    (folder / "旧版").mkdir()
    (folder / "旧版" / "电源.PcbDoc").write_bytes(b"x")
    with pytest.raises(LocateError, match="有 2 个 PcbDoc，请指定一个"):
        locate(folder)
    (folder / "空的").mkdir()
    with pytest.raises(LocateError, match="没有 .PcbDoc"):
        locate(folder / "空的")


def test_hidden_folders_and_earlier_results_are_skipped(folder):
    for name in (".git", "电源-portproof"):
        (folder / name).mkdir()
        (folder / name / "别的.PcbDoc").write_bytes(b"x")
    assert len(boards_in(folder)) == 2
    (folder / "电源-portproof" / "demo.conversion.json").write_text("{}")  # 有转换记录：是本工具以前的输出
    assert boards_in(folder) == [folder / "PCB" / "电源.PcbDoc"]


# ---- 原理图 ----


def pcb(path, *uids, name="R"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_cfb(parts_pcbdoc([(f"{name}{k}", f"\\{uid}" if uid else "", {"1": "VCC", "2": "GND"}) for k, uid in enumerate(uids, 1)])))
    return path


def sch(path, *uids, extra=(), name="R"):
    records = []
    for k, uid in enumerate(uids, 1):
        records += resistor(f"{name}{k}", 100 * k, 100, len(records), uid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(schdoc(records + [r for make in extra for r in make(len(records))]))
    return path


def found(board):
    design, others = find_schematic(board, read_pcbdoc(board))
    return design and [p.name for p in design.files], {p.name: why for p, why in others.items()}, design and design.project and design.project.name


def test_the_project_that_lists_the_board_gives_its_sheets(tmp_path):
    board = pcb(tmp_path / "项目" / "PCB" / "主板.PcbDoc", "AAAAAAAA")
    sch(tmp_path / "项目" / "图" / "一.SchDoc", "AAAAAAAA")
    sch(tmp_path / "项目" / "图" / "说明.SchDoc")
    sch(tmp_path / "项目" / "旧" / "一.SchDoc", "BBBBBBBB")
    (tmp_path / "项目" / "主板.PrjPcb").write_text("[Design]\n[Document1]\nDocumentPath=图\\一.SchDoc\n[Document2]\nDocumentPath=图\\说明.SchDoc\n[Document3]\nDocumentPath=PCB\\主板.PcbDoc\n", encoding="utf-8")
    assert found(board) == (["一.SchDoc", "说明.SchDoc"], {}, "主板.PrjPcb")


def test_loose_sheets_are_told_apart_by_their_parts(tmp_path):
    """一个文件夹里放着两块板子：各拿各的图，连同图纸符号引用的。"""
    child = lambda first: sch_symbol(300, 300, "电源", "电源.SchDoc", "SYMA", [], first=first)
    path = tmp_path / "a" / "甲.PcbDoc"
    path.parent.mkdir()
    path.write_bytes(build_cfb(parts_pcbdoc([("R1", "\\AAAAAAAA", {"1": "VCC"}), ("R2", "\\SYMA\\CCCCCCCC", {"1": "VCC"})])))
    sch(tmp_path / "a" / "甲.SchDoc", "AAAAAAAA", extra=[child])
    sch(tmp_path / "a" / "电源.SchDoc", "CCCCCCCC")
    other = pcb(tmp_path / "a" / "乙.PcbDoc", "BBBBBBBB")
    sch(tmp_path / "a" / "乙.SchDoc", "BBBBBBBB")
    assert found(path) == (["甲.SchDoc", "电源.SchDoc"], {}, None)
    assert found(other) == (["乙.SchDoc"], {}, None)


def test_sheets_in_a_folder_next_door_are_found(tmp_path):
    board = pcb(tmp_path / "PCB" / "板.PcbDoc", "AAAAAAAA")
    sch(tmp_path / "Schematic" / "图.SchDoc", "AAAAAAAA")
    assert found(board)[0] == ["图.SchDoc"]


def test_someone_elses_schematic_is_not_taken(tmp_path):
    tmp_path = tmp_path / "板子"
    board = pcb(tmp_path / "板.PcbDoc", "AAAAAAAA", "BBBBBBBB", "CCCCCCCC")
    sch(tmp_path / "图.SchDoc", "CCCCCCCC", "DDDDDDDD")  # 三个器件只对得上一个
    files, others, _ = found(board)
    assert files is None and list(others.values()) == ["里面的原理图与这块板子对不上"]
    with pytest.raises(SchematicError, match="板上的 3 个器件，图上只找到 1 个"):
        open_schematic(tmp_path / "图.SchDoc", read_pcbdoc(board))
    (tmp_path / "图.SchDoc").unlink()
    assert found(board) == (None, {}, None)


def test_a_schematic_in_text_form_is_refused_with_the_reason(tmp_path):
    board = pcb(tmp_path / "板.PcbDoc", "AAAAAAAA")
    (tmp_path / "图.SchDoc").write_bytes(b"|HEADER=Protel for Windows - Schematic Capture Ascii File Version 5.0|")
    files, others, _ = found(board)
    assert files is None and "不是二进制的 SchDoc" in next(iter(others.values()))


def test_boards_that_keep_no_ids_are_matched_by_designator(tmp_path):
    """很老的 PcbDoc 没有存编号。"""
    board = pcb(tmp_path / "板.PcbDoc", "", "")
    sch(tmp_path / "图.SchDoc", "AAAAAAAA", "BBBBBBBB", extra=[lambda first: [sch_label(120, 100, "GND"), sch_label(80, 100, "VCC"), sch_label(220, 100, "GND"), sch_label(180, 100, "VCC")]])
    assert found(board)[0] == ["图.SchDoc"]


def test_the_schematic_can_be_given_as_a_file_a_project_or_a_folder(tmp_path):
    board = read_pcbdoc(pcb(tmp_path / "a" / "板.PcbDoc", "AAAAAAAA"))
    sheet = sch(tmp_path / "别处" / "图.SchDoc", "AAAAAAAA")
    (tmp_path / "别处" / "工程.PrjPcb").write_text("[Design]\n[Document1]\nDocumentPath=图.SchDoc\n", encoding="utf-8")
    for target in (sheet, tmp_path / "别处" / "工程.PrjPcb", tmp_path / "别处", f'"{sheet}"'):
        assert [p.name for p in open_schematic(target, board).files] == ["图.SchDoc"]
    with pytest.raises(LocateError, match="找不到原理图"):
        open_schematic(tmp_path / "没有.SchDoc", board)
