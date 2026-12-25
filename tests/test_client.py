"""客户端封装：用一个假的命令行程序，记下每次调用。真正的客户端在本机上另外核对。"""

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from synthetic import build_cfb, sample_pcbdoc

from portproof import client as eda

pytestmark = pytest.mark.skipif(os.name != "posix", reason="假程序靠脚本首行启动，Windows 上不行")

_PROGRAM = """#!{python}
import fcntl, json, os, re, sys, time
from pathlib import Path
state = Path(__file__).with_name("state.json")
lock = open(Path(__file__).with_name("lock"), "w")
fcntl.flock(lock, fcntl.LOCK_EX)
now = json.loads(state.read_text())
args = sys.argv[1:]
command = " ".join(args[:2]) if args[0] == "session" else args[0]
os.set_blocking(0, False)
with open(Path(__file__).with_name("calls.jsonl"), "a") as log:
    log.write(json.dumps({{"command": command, "args": args, "stdin": os.read(0, 1000).decode(), "tmp": os.environ.get("TMPDIR")}}) + "\\n")
value = None
if command == "doctor":
    value = {{"connected": now["running"], "bridgeVersion": "4.1.128"}}
elif command == "open":
    now["running"] = True
    now["count"] += 1
    path = args[args.index("--path") + 1] if "--path" in args else ""
    now["sessions"].append({{"sessionId": str(now["count"]), "status": "alive", "path": path, "headless": "--headless" in args, "origin": "cli"}})
    value = {{"sessionId": str(now["count"])}}
elif command == "session list":
    value = now["sessions"]
elif command == "session close":
    for s in now["sessions"]:  # 关掉的窗口还留在清单里，真的客户端也是这样
        if s["sessionId"] == args[args.index("--session") + 1]:
            s["status"] = "closed"
    value = {{"status": "closed"}}
elif command == "stop":
    now["running"], now["sessions"], value = False, [], "stopping"
elif command == "format":
    value = {{"summary": {{"error": 0, "warning": 0}}}}
elif command == "invoke" and now.get("crashes"):
    now["crashes"] -= 1
    state.write_text(json.dumps(now))
    print(json.dumps({{"ok": False, "error": {{"code": now.get("crash_code", "SESSION_DEAD"), "message": now.get("crash_text", "session render is gone")}}}}))
    raise SystemExit
elif command == "invoke" and now.get("reply") is not None:
    code, text = Path(args[args.index("--code-file") + 1]).read_text(encoding="utf-8"), json.dumps(now["reply"])
    part = re.search(r"slice\\((\\d+), (\\d+)\\)", code)
    assert part or "toString(16)" in code  # 结果要先编码成 ASCII，再分段取
    value = text[int(part[1]) : int(part[2])] if part else str(len(text))
elif command == "invoke":
    fcntl.flock(lock, fcntl.LOCK_UN)
    time.sleep(30)
    raise SystemExit
new = state.with_name(f"new-{{os.getpid()}}")
new.write_text(json.dumps(now))
new.replace(state)
print(json.dumps({{"ok": True, "value": value}}))
"""


class Program:
    def __init__(self, folder, running=False, sessions=()):
        self.path, self.folder = folder / "lceda-pro", folder
        self.path.write_text(_PROGRAM.format(python=sys.executable))
        self.path.chmod(0o755)
        (folder / "state.json").write_text(json.dumps({"running": running, "count": 10, "sessions": list(sessions)}))

    @property
    def state(self):
        """关掉的窗口不算。"""
        now = json.loads((self.folder / "state.json").read_text())
        return now | {"sessions": [s for s in now["sessions"] if s["status"] == "alive"]}

    @property
    def calls(self):
        return [json.loads(line) for line in (self.folder / "calls.jsonl").read_text().splitlines()]


def test_it_is_started_hidden_and_stopped_again(tmp_path):
    program = Program(tmp_path)
    with eda.Client(program.path) as client:
        assert client.version == "4.1.128" and program.state["running"] and [s["headless"] for s in program.state["sessions"]] == [True]
    assert not program.state["running"] and program.state["sessions"] == []


def test_a_running_client_is_left_as_it_was(tmp_path):
    users = {"sessionId": "1", "status": "alive", "path": "/用户的/工程.eprj3", "headless": False}
    program = Program(tmp_path, running=True, sessions=[users])
    with eda.Client(program.path):
        pass
    assert program.state == {"running": True, "count": 10, "sessions": [users]}
    assert [str(p) for p in eda.open_projects(program.path)] == ["/用户的/工程.eprj3"]


def test_the_last_of_two_stops_it(tmp_path):
    """两个助手同时在用：先来的启动了客户端，它先走也不能关，由后走的关。"""
    program = Program(tmp_path)
    with eda.Client(program.path):
        second = eda.Client(program.path).__enter__()
    assert program.state["running"] and [s["sessionId"] for s in program.state["sessions"]] == [second._window]
    second.__exit__()
    assert not program.state["running"]


def test_nobody_joins_a_client_that_is_being_stopped(tmp_path, monkeypatch):
    """一个正要关掉客户端，另一个这时来了：要等它关完再启动，不能接上一个马上就没有的。"""
    program, leaving = Program(tmp_path), threading.Event()
    first = eda.Client(program.path).__enter__()

    def sessions(found=eda.Client.sessions):
        listed = found(first)
        leaving.set()
        time.sleep(1.5)
        return listed

    monkeypatch.setattr(first, "sessions", sessions)
    thread = threading.Thread(target=first.__exit__)
    thread.start()
    leaving.wait(10)
    with eda.Client(program.path) as second:
        thread.join()
        assert program.state["running"] and [s["sessionId"] for s in program.state["sessions"]] == [second._window]
    assert not program.state["running"]


def test_a_hidden_client_of_another_tool_is_left_running(tmp_path):
    program = Program(tmp_path, running=True, sessions=[{"sessionId": "1", "status": "closed", "path": "", "headless": True, "origin": "cli"}])
    with eda.Client(program.path):
        pass
    assert program.state["running"] and "open" not in [c["command"] for c in program.calls]


@pytest.mark.parametrize("shared", [False, True], ids=["", "另一个助手也在用"])
def test_a_client_given_to_the_user_is_theirs(tmp_path, shared):
    program = Program(tmp_path)
    with eda.Client(program.path) as client:
        other = eda.Client(program.path).__enter__() if shared else None
        client.show(tmp_path / "工程.eprj3")
    client.call("session", "close", "--session", program.state["sessions"][-1]["sessionId"])  # 用户关掉了工程，客户端还开着
    if other:
        other.__exit__()
    with eda.Client(program.path):
        pass
    assert program.state["running"] and program.state["sessions"] == []


def test_asking_for_open_projects_starts_nothing(tmp_path):
    program = Program(tmp_path)
    assert eda.open_projects(program.path) == [] and [c["command"] for c in program.calls] == ["doctor"]
    assert eda.open_projects(tmp_path / "没有安装") == []


def test_a_project_shown_to_the_user_stays_open(tmp_path):
    program = Program(tmp_path)
    index = tmp_path / "工程.eprj3"
    with eda.Client(program.path) as client:
        client.show(index)
    assert program.state["running"] and [(s["path"], s["headless"]) for s in program.state["sessions"]] == [(str(index.resolve()), False)]


def test_protocol_input_is_not_passed_on_and_the_users_client_is_found(tmp_path, monkeypatch):
    """作为 MCP 服务运行时，标准输入上是协议数据；启动它的助手也可能不给 TMPDIR，或者给一个别的。"""
    program = Program(tmp_path)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "助手自己的目录"))
    read_end, write_end = os.pipe()
    os.write(write_end, b'{"jsonrpc":"2.0"}\n')
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        eda.Client(program.path).call("doctor")
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)
    call = program.calls[0]
    assert call["stdin"] == ""
    if sys.platform == "darwin":
        assert call["tmp"] == os.confstr(65537)


def test_results_travel_as_ascii(tmp_path):
    """命令行程序分块转发回答，正好落在分块处的汉字和符号会变成乱码（盲测 B27 的 ±）。脚本的结果先编码成 ASCII。"""
    program = Program(tmp_path)
    (tmp_path / "state.json").write_text(json.dumps({**program.state, "reply": {"text": "10kΩ ±1% 电阻", "none": None}}))
    with eda.Client(program.path) as client:
        assert client.run(tmp_path / "工程.eprj3", "return {}") == {"text": "10kΩ ±1% 电阻", "none": None}


def test_large_results_are_fetched_in_parts(tmp_path, monkeypatch):
    """客户端一次最多返回 8 MiB，盲测 B12 的制造文件超过了。"""
    program, reply = Program(tmp_path), {"gerber": "A" * 250, "pads": [[1, 2.5, "网络"]] * 9}
    (tmp_path / "state.json").write_text(json.dumps({**program.state, "reply": reply}))
    monkeypatch.setattr(eda, "_PART", 100)
    with eda.Client(program.path) as client:
        assert client.run(tmp_path / "工程.eprj3", "return {}") == reply
    assert sum(c["command"] == "invoke" for c in program.calls) == 1 + -(-len(json.dumps(reply)) // 100)


def test_a_larger_board_is_given_more_time(tmp_path):
    """盲测 B12 的工程有 22 MB，打开和导出都比两分钟长。"""
    program, project = Program(tmp_path), tmp_path / "工程.eprj3"
    (tmp_path / "state.json").write_text(json.dumps({**program.state, "reply": {}}))
    (tmp_path / "pcb").mkdir()
    (tmp_path / "pcb" / "板.epcb2").write_bytes(bytes(10_000_000))
    with eda.Client(program.path) as client:
        client.run(project, "return {}")
    given = [c["args"][c["args"].index("--timeout") + 1] for c in program.calls if "--timeout" in c["args"]]
    assert set(given) == {str((150 + 300) * 1000)}


@pytest.mark.skipif(shutil.which("node") is None, reason="没有安装 Node.js")
def test_the_wrapper_encodes_everything_outside_ascii():
    """用真的 JavaScript 引擎跑一遍包在外面的那段。"""
    script = ("(async () => {" + eda._KEEP % "return { a: '±1% 电阻\\u0000', b: [1, null, '😀'] };" + "})().then(async n => { const part = async () => {"
              + eda._TAKE % (0, 1000) + "}; process.stdout.write(n + ' ' + await part()); })")
    length, out = subprocess.run(["node", "-e", script], capture_output=True, check=True).stdout.split(b" ", 1)
    assert max(out) < 127 and len(out) == int(length) and json.loads(out) == {"a": "±1% 电阻\0", "b": [1, None, "😀"]}


def test_cancelling_interrupts_the_work_and_closes_the_window(tmp_path):
    program, stop = Program(tmp_path), threading.Event()
    threading.Timer(1.0, stop.set).start()
    started = time.monotonic()
    with pytest.raises(eda.Cancelled), eda.Client(program.path, stop) as client:
        client.run(tmp_path / "工程.eprj3", "return 1")
    assert time.monotonic() - started < 10  # 脚本要跑 30 秒，没有等它
    assert not program.state["running"] and program.state["sessions"] == []
    with pytest.raises(eda.Cancelled), eda.Client(program.path, stop):
        pass  # 已经取消了，就不再去启动
    assert not program.state["running"]


@pytest.mark.parametrize("running", [None, "用户", "另一个助手"], ids=["客户端没开", "用户开着客户端", "另一个助手在用"])
def test_a_killed_service_still_leaves_everything_as_it_was(tmp_path, running):
    """助手退出时只给半秒：中断信号，0.1 秒后终止信号，0.4 秒后强行结束。隐藏窗口由另一个进程去关。"""
    users = {"sessionId": "1", "status": "alive", "path": "/用户的/工程.eprj3", "headless": False, "origin": "user"}
    program = Program(tmp_path, running=running == "用户", sessions=[users] if running == "用户" else [])
    other = eda.Client(program.path).__enter__() if running == "另一个助手" else None
    before = program.state
    (tmp_path / "板.PcbDoc").write_bytes(build_cfb(sample_pcbdoc()))
    environment = {**os.environ, "PYTHONPATH": str(Path(eda.__file__).parents[1])}
    service = subprocess.Popen([sys.executable, "-m", "portproof", "mcp", "--client", str(program.path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment)
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}, "progressToken": 1}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"_meta": meta, "name": "migrate", "arguments": {"source": str(tmp_path / "板.PcbDoc")}}}
    service.stdin.write(json.dumps(call).encode() + b"\n")
    service.stdin.flush()
    deadline = time.monotonic() + 30
    while sum("portproof-" in s["path"] for s in program.state["sessions"]) < 2:  # 等两份副本都在隐藏窗口里打开
        assert time.monotonic() < deadline and service.poll() is None
        time.sleep(0.05)
    service.send_signal(signal.SIGINT)
    time.sleep(0.1)
    if service.poll() is None:
        service.send_signal(signal.SIGTERM)
        time.sleep(0.4)
        service.kill()
    _, err = service.communicate(timeout=10)
    while program.state != before | {"count": program.state["count"]}:
        assert time.monotonic() < deadline, program.state
        time.sleep(0.1)
    assert err == b"" and not (tmp_path / "板-portproof").exists()  # 没有核对完的结果，不出现在用户的文件夹里
    if other:
        other.__exit__()
        assert not program.state["running"]


@pytest.mark.skipif(os.name != "posix", reason="Windows 上不能给别的进程发这种信号")
@pytest.mark.parametrize("sign", ["SIGTERM", "SIGHUP"], ids=["被结束", "终端窗口被关掉"])
def test_a_command_cut_short_leaves_nothing_behind(tmp_path, sign):
    program = Program(tmp_path, running=False, sessions=[])
    before = program.state
    (tmp_path / "板.PcbDoc").write_bytes(build_cfb(sample_pcbdoc()))
    environment = {**os.environ, "PYTHONPATH": str(Path(eda.__file__).parents[1]), "TMPDIR": str(tmp_path)}
    command = subprocess.Popen([sys.executable, "-m", "portproof", "migrate", str(tmp_path / "板.PcbDoc"), "--no-open", "--client", str(program.path)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=environment)
    deadline = time.monotonic() + 30
    while sum("portproof-" in s["path"] for s in program.state["sessions"]) < 2:  # 等两份副本都在隐藏窗口里打开
        assert time.monotonic() < deadline and command.poll() is None
        time.sleep(0.05)
    command.send_signal(getattr(signal, sign))
    command.communicate(timeout=5)
    while program.state != before | {"count": program.state["count"]} or list(tmp_path.glob("portproof-*")):
        assert time.monotonic() < deadline, program.state
        time.sleep(0.1)
    assert command.returncode == 128 + getattr(signal, sign) and not (tmp_path / "板-portproof").exists()


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Windows 上没有 nohup")
def test_started_with_nohup_it_outlives_the_terminal(monkeypatch):
    from portproof import cli

    before, seen = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}, {}
    monkeypatch.setattr(cli, "cmd_cases", lambda args: seen.update({s: signal.getsignal(s) for s in before}) or 0)
    try:
        for hang_up, wanted in ((signal.SIG_IGN, signal.SIG_IGN), (signal.SIG_DFL, cli._cut_short)):
            signal.signal(signal.SIGHUP, hang_up)
            assert cli.main(["cases"]) == 0 and seen == {signal.SIGTERM: cli._cut_short, signal.SIGHUP: wanted}
    finally:
        for sign, handler in before.items():
            signal.signal(sign, handler)


def test_a_service_killed_while_starting_the_client_is_cleaned_up(tmp_path):
    """窗口已经打开，编号还没拿到就被结束了：什么都没来得及记下。"""
    program = Program(tmp_path, running=True, sessions=[{"sessionId": "11", "status": "alive", "path": "", "headless": True, "origin": "cli"}])
    eda.clean_up({"process": 1, "clients": [{"executable": str(program.path), "window": None, "known": [], "before": [], "keep": False}]}, patience=0.5)
    assert not program.state["running"]


@pytest.mark.parametrize("code, message, kind", [("SESSION_DEAD", "session render is gone", eda.WindowGone), ("REQUEST_TIMEOUT", "timed out", eda.WindowGone),
                                                 ("EXECUTION_ERROR", f"Error: {eda._STUCK}", eda.WindowGone), ("EXECUTION_ERROR", "TypeError", eda.ClientError)], ids=["崩溃", "没有回答", "打不开工程", "别的错误"])
def test_a_crashed_or_stuck_window_is_told_apart_from_other_errors(tmp_path, code, message, kind):
    """崩溃和卡住的，换一个窗口再试一次就好；脚本自己出的错，再试也没有用。"""
    program = Program(tmp_path)
    with eda.Client(program.path) as client:
        (tmp_path / "state.json").write_text(json.dumps(json.loads((tmp_path / "state.json").read_text()) | {"crashes": 1, "crash_code": code, "crash_text": message}))
        with pytest.raises(eda.ClientError, match=code) as caught:
            client.run(tmp_path / "工程.eprj3", "return 1")
    assert type(caught.value) is kind and not program.state["running"]


def test_only_our_own_stuck_process_is_ended(tmp_path, monkeypatch):
    program, ended = Program(tmp_path), []
    client = eda.Client(program.path)
    monkeypatch.setattr(eda.os, "kill", lambda process, sign: ended.append((process, sign)))
    monkeypatch.setattr(eda.Client, "_running", lambda self: {111, 222})
    client._wait_until_gone(0)
    assert ended == []  # 不是我们启动的
    client._processes = {222, 333}
    client._wait_until_gone(0)
    assert ended == [(222, signal.SIGKILL)]


def test_a_program_that_cannot_run_is_explained(tmp_path):
    with pytest.raises(eda.ClientError, match="不存在"):  # 明确指定了就不能悄悄换成别的
        eda.Client(tmp_path / "写错了")
    (tmp_path / "lceda-pro").write_text("x")
    with pytest.raises(eda.ClientError, match="运行不了"):
        eda.Client(tmp_path / "lceda-pro").call("doctor")
