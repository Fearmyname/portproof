"""用户说的是哪块板：文件、文件夹、Altium 工程文件、带引号的路径、file:// 链接，以及说错时给出的提示。"""

import pytest

from portproof.locate import LocateError, as_path, boards_in, locate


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
