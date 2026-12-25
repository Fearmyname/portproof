"""双击、拖放的用法。真正双击启动文件由 tools/try_bundle.py 在 Windows 上试。"""

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fake_client import CASES, fab_of
from fake_lceda import Program
from synthetic import build_cfb, sample_pcbdoc

from portproof import cli, desktop
from portproof.cases import default_data_dir, load_cases


@pytest.fixture
def boards(tmp_path):
    """两块板：(文件夹, 第一块, 第二块)。"""
    folder = tmp_path / "旧 板子 (2)"
    (folder / "子目录").mkdir(parents=True)
    first, second = folder / "a.PcbDoc", folder / "子目录" / "b 板.PcbDoc"
    for board in (first, second):
        board.write_bytes(build_cfb(sample_pcbdoc()))
    return folder, first, second


class Talk:
    """冒充坐在窗口前的人：answers 是依次输入的内容，done 是迁移过的板子。"""

    def __init__(self, *answers, codes=None):
        self.answers, self.done, self.codes = list(answers), [], codes or {}

    def ask(self, prompt):
        print(prompt, end="")
        if not self.answers:
            raise EOFError  # 窗口关掉了
        return self.answers.pop(0)

    def migrate(self, board):
        self.done.append(board)
        return self.codes.get(board, 0)

    def run(self, *targets):
        return desktop.run([str(t) for t in targets], self.migrate, self.ask)


def test_boards_dragged_onto_the_program_are_all_done_and_it_asks_for_more(boards, capsys):
    _, first, second = boards
    talk = Talk("", codes={second: 3})
    assert talk.run(first, second) == 3 and talk.done == [first, second]
    shown = capsys.readouterr().out
    assert "b 板.PcbDoc" in shown and shown.rstrip().endswith("（直接按回车退出）：\n>")  # 停在这里等，结论不会一闪就没了
    assert desktop.WELCOME not in shown


def test_a_double_click_asks_until_nothing_is_given(boards, capsys):
    _, first, second = boards
    talk = Talk(f' "{first}" ', str(second), "")
    assert talk.run() == 0 and talk.done == [first, second] and not talk.answers
    assert "嘉立创EDA 专业版（4.1.70 及以上）" in capsys.readouterr().out
    assert Talk().run() == 0  # 窗口直接关掉


def test_a_folder_with_several_boards_lets_the_user_pick(boards, capsys):
    folder, first, second = boards
    for answer, picked in (("2", [second]), ("", [first, second]), ("2、1 2", [second, first])):
        talk = Talk(answer)
        talk.run(folder)
        assert talk.done == picked, answer
    talk = Talk("3", "x", "1")
    talk.run(folder)
    shown = capsys.readouterr().out
    assert talk.done == [first] and shown.count("请输入 1 到 2 之间的编号") == 2
    assert "1. a.PcbDoc（" in shown and f"2. {os.path.join('子目录', 'b 板.PcbDoc')}（" in shown
    project = folder / "x.PrjPcb"
    project.write_text("[Document1]\nDocumentPath=a.PcbDoc\n[Document2]\nDocumentPath=子目录\\b 板.PcbDoc\n", encoding="utf-8")
    talk = Talk("2")
    talk.run(project)
    assert talk.done == [second]


def test_a_wrong_path_is_explained_and_asked_for_again(boards, capsys):
    folder, first, _ = boards
    talk = Talk(str(first), "")
    assert talk.run(folder / "没有这个.PcbDoc") == 0 and talk.done == [first]
    assert "错误：找不到" in capsys.readouterr().out


def test_an_unexpected_failure_stays_on_the_screen(boards, capsys):
    _, first, _ = boards
    talk = Talk("")
    talk.migrate = lambda board: 1 // 0
    assert talk.run(first) == 2
    shown = capsys.readouterr()
    assert "ZeroDivisionError" in shown.err and desktop.ISSUES in shown.out


def test_several_paths_dropped_at_once(boards):
    folder, first, second = boards
    assert desktop.dropped(f'"{first}" "{second}"') == [first, second]
    assert desktop.dropped(str(first)) == [first]  # 路径里有空格，也没有加引号
    assert desktop.dropped(f'"{first}" 没有这个') == [desktop.as_path(f'"{first}" 没有这个')]
    assert len(desktop.dropped('"没有配对')) == 1


@pytest.mark.skipif(os.name == "nt", reason="反斜杠在 Windows 上是路径的一部分")
def test_a_path_dropped_on_a_mac_terminal(boards):
    folder, _, second = boards
    escaped = str(second).replace(" ", "\\ ").replace("(", "\\(").replace(")", "\\)")
    assert desktop.dropped(escaped + " ") == [second]


def test_the_usual_commands_work_through_the_same_program(boards, monkeypatch, capsys):
    """portproof.cmd 后面跟着子命令时，和 portproof 命令一样。"""
    _, first, _ = boards
    assert set(cli.COMMANDS) == set(cli.build_parser()._subparsers._group_actions[0].choices)
    assert desktop.main(["inspect", str(first)]) == 0
    assert "a.PcbDoc" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        desktop.main(["--version"])
    given = []
    monkeypatch.setattr(desktop, "command", lambda argv: given.append(argv) or 0)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))
    assert desktop.main([str(first)]) == 0 and given == [["migrate", str(first), "--browse"]]


def test_the_certificate_is_shown_when_asked(boards, tmp_path, monkeypatch):
    _, first, _ = boards
    pages = []
    monkeypatch.setattr(cli, "_show_page", pages.append)
    monkeypatch.setenv("LCEDA_PRO", str(tmp_path / "没有装"))
    monkeypatch.setattr("portproof.client._candidates", lambda: [])
    monkeypatch.setenv("PATH", "")
    assert cli.main(["migrate", str(first), "--no-gerber"]) == 3 and not pages
    assert cli.main(["migrate", str(first), "--no-gerber", "--browse"]) == 3
    assert [p.name for p in pages] == ["certificate.html"] and pages[0].is_file()


def test_running_it_as_a_module(boards):
    _, first, _ = boards
    source = os.path.dirname(os.path.dirname(cli.__file__))
    done = subprocess.run([sys.executable, "-X", "utf8", "-m", "portproof.desktop", "inspect", str(first)], capture_output=True, text=True, encoding="utf-8",
                          env=os.environ | {"PYTHONPATH": source}, stdin=subprocess.DEVNULL)
    assert done.returncode == 0 and "a.PcbDoc" in done.stdout, done.stderr


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_the_whole_way_from_a_dropped_board_to_an_opened_project(tmp_path, monkeypatch):
    """从拖上去的板子到打开的工程，全程用单独的程序走一遍，只有客户端是假的。"""
    (tmp_path / "客户端").mkdir()
    program = Program(tmp_path / "客户端", case="C1")
    board, pages = tmp_path / "旧 板子.PcbDoc", []
    shutil.copy(load_cases()["C1"].pcbdoc_path(default_data_dir()), board)
    shutil.copytree(fab_of("C1"), tmp_path / "gerber")
    monkeypatch.setenv("LCEDA_PRO", str(program.path))
    monkeypatch.setattr(cli, "_show_page", pages.append)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))
    assert desktop.main([str(board)]) == 0
    certificate = json.loads((tmp_path / "旧 板子-portproof" / "certificate.json").read_text(encoding="utf-8"))
    assert certificate["verdict"] == "PASS" and certificate["reference"]["kind"] == "fab" and certificate["client"]["version"] == "4.1.128"
    assert pages == [tmp_path / "旧 板子-portproof" / "certificate.html"]
    opened, = program.state["sessions"]
    assert not opened["headless"] and Path(opened["path"]).parents[1] == tmp_path / "旧 板子-portproof" and program.state["running"]
