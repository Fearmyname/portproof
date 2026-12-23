"""几个 portproof 进程排队用客户端。Windows 上的做法不同，所以单独成一个文件，三个系统都跑。"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from portproof import client as eda


@pytest.fixture
def program(tmp_path):
    path = tmp_path / "lceda-pro"
    path.write_text("")
    return path


def test_only_one_at_a_time(program):
    first, second, order = eda.Client(program), eda.Client(program), []

    def wait():
        with second._in_turn():
            order.append("第二个")

    with first._in_turn():
        thread = threading.Thread(target=wait)
        thread.start()
        time.sleep(0.5)
        order.append("第一个")
    thread.join(10)
    assert order == ["第一个", "第二个"]


def test_waiting_ends_when_cancelled_or_too_long(program):
    stop = threading.Event()
    with eda.Client(program)._in_turn():
        stop.set()
        with pytest.raises(eda.Cancelled), eda.Client(program)._in_turn(stop):
            pass
        with eda.Client(program)._in_turn(patience=0.3):  # 别的进程卡住了，也不能一直等
            pass


def test_a_dead_process_gives_way(program):
    code = f"from portproof import client as eda\nwith eda.Client({str(program)!r})._in_turn():\n    print('占住了', flush=True)\n    input()"
    environment = {**os.environ, "PYTHONPATH": str(Path(eda.__file__).parents[1]), "PYTHONUTF8": "1"}
    process = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment)
    process.stdout.readline()
    process.kill()
    process.communicate()
    started = time.monotonic()
    with eda.Client(program)._in_turn():
        assert time.monotonic() - started < 20


def test_the_note_survives_and_garbage_is_ignored(program):
    client = eda.Client(program)
    with client._in_turn() as note:
        assert note.read() == {}
        note.write(session="甲", processes=[1, 2])
    with eda.Client(program)._in_turn() as note:
        assert note.read() == {"session": "甲", "processes": [1, 2]}
        for garbage in ("{", "[]", "null", '{"session": 1}'):
            note.file.seek(0)
            note.file.truncate()
            note.file.write(garbage)
            assert note.read() == {}
        note.write()
    with client._in_turn() as note:
        assert note.read() == {}


def test_without_a_place_for_the_file_it_still_works(program, monkeypatch):
    monkeypatch.setattr(eda, "_environment", lambda: {"TMPDIR": str(program / "没有")})
    monkeypatch.setattr(eda.tempfile, "gettempdir", lambda: str(program / "没有"))
    with eda.Client(program)._in_turn() as note:
        note.write(session="甲", processes=[])
        assert note.read()["session"] == "甲"
