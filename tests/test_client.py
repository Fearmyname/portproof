"""客户端封装：用一个假的命令行程序，记下每次调用。真正的客户端在本机上另外核对。"""

import contextlib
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
from fake_lceda import Program
from synthetic import build_cfb, sample_pcbdoc

from portproof import client as eda


def test_it_is_started_hidden_and_stopped_again(tmp_path):
    program = Program(tmp_path)
    with eda.Client(program.path) as client:
        assert client.version == "4.1.128" and program.state["running"] and [s["headless"] for s in program.state["sessions"]] == [True]
    assert not program.state["running"] and program.state["sessions"] == []


def test_a_background_process_does_not_keep_us_waiting(tmp_path):
    """客户端启动时留下的后台进程，可能把我们给它的标准输出也继承了去，一直占着。不能等它结束。"""
    program, started = Program(tmp_path, lingers=True), time.monotonic()
    with eda.Client(program.path):
        pass
    assert time.monotonic() - started < 15 and not program.state["running"]


def test_a_running_client_is_left_as_it_was(tmp_path):
    users = {"sessionId": "1", "status": "alive", "path": "/用户的/工程.eprj3", "headless": False}
    program = Program(tmp_path, running=True, sessions=[users])
    with eda.Client(program.path):
        pass
    assert program.state == {"running": True, "count": 10, "sessions": [users]}
    assert eda.open_projects(program.path) == [Path("/用户的/工程.eprj3")]


def test_the_last_of_two_stops_it(tmp_path):
    """两个助手同时在用：先来的启动了客户端，它先走也不能关，由后走的关。"""
    program = Program(tmp_path)
    with eda.Client(program.path):
        second = eda.Client(program.path).__enter__()
    assert program.state["running"] and [s["sessionId"] for s in program.state["sessions"]] == [second._window]
    second.__exit__()
    assert not program.state["running"]


def test_it_is_stopped_even_after_many_windows(tmp_path, monkeypatch):
    """窗口的清单只留最近几十个。成批地转板子，启动时的那个窗口早就不在里面了，也要认得出客户端是自己启动的。"""
    program = Program(tmp_path)
    monkeypatch.setattr(eda.Client, "_running", lambda self: {4242} if program.state["running"] else set())
    first = eda.Client(program.path).__enter__()
    program.set(sessions=[])
    second = eda.Client(program.path).__enter__()
    assert second._window is not None  # 后来的也认得出，自己开一个窗口占着
    first.__exit__()
    assert program.state["running"]
    program.set(sessions=[])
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
    program = Program(tmp_path, reply=True)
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


@pytest.mark.parametrize("crashes", [0, 1], ids=["翻到了板子", "没有翻到"])
def test_a_project_shown_to_the_user_stays_open(tmp_path, crashes):
    """工程刚打开时中间是空的，替用户翻到板子那一页。没有做成也不算错，窗口照样留给他。"""
    program = Program(tmp_path, reply=True, crashes=crashes)
    index = tmp_path / "工程.eprj3"
    with eda.Client(program.path) as client:
        client.show(index)
    shown, = program.state["sessions"]
    assert program.state["running"] and (shown["path"], shown["headless"]) == (str(index.resolve()), False)
    asked = [c["args"][c["args"].index("--session") + 1] for c in program.calls if c["command"] == "invoke"]
    assert asked == [shown["sessionId"]] * (1 if crashes else 2)  # 执行一次，再取一次结果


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
    program.set(reply={"text": "10kΩ ±1% 电阻", "none": None})
    with eda.Client(program.path) as client:
        assert client.run(tmp_path / "工程.eprj3", "return {}") == {"text": "10kΩ ±1% 电阻", "none": None}


def test_large_results_are_fetched_in_parts(tmp_path, monkeypatch):
    """客户端一次最多返回 8 MiB，盲测 B12 的制造文件超过了。"""
    program, reply = Program(tmp_path), {"gerber": "A" * 250, "pads": [[1, 2.5, "网络"]] * 9}
    program.set(reply=reply)
    monkeypatch.setattr(eda, "_PART", 100)
    with eda.Client(program.path) as client:
        assert client.run(tmp_path / "工程.eprj3", "return {}") == reply
    assert sum(c["command"] == "invoke" for c in program.calls) == 1 + -(-len(json.dumps(reply)) // 100)


def test_a_larger_board_is_given_more_time(tmp_path):
    """盲测 B12 的工程有 22 MB，打开和导出都比两分钟长。"""
    program, project = Program(tmp_path), tmp_path / "工程.eprj3"
    program.set(reply={})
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
    """助手退出时只给半秒：中断信号，0.1 秒后终止信号，0.4 秒后强行结束；Windows 上没有信号，关掉输入，0.3 秒后强行结束。隐藏窗口由另一个进程去关。"""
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
    deadline = time.monotonic() + 60
    while sum("portproof-" in s["path"] for s in program.state["sessions"]) < 2:  # 等两份副本都在隐藏窗口里打开
        assert time.monotonic() < deadline and service.poll() is None
        time.sleep(0.05)
    if os.name == "nt":
        service.stdin.close()
        time.sleep(0.3)
        service.kill()
    else:
        service.send_signal(signal.SIGINT)
        time.sleep(0.1)
        if service.poll() is None:
            service.send_signal(signal.SIGTERM)
            time.sleep(0.4)
            service.kill()
    _, err = service.communicate(timeout=10)
    while program.state != before | {"count": program.state["count"]}:
        assert time.monotonic() < deadline, f"{program.state}\n收到的命令：{[' '.join(c['args'][:4]) for c in program.calls]}\n{err.decode(errors='replace')}"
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


def test_one_failing_command_does_not_end_the_clean_up(tmp_path, monkeypatch):
    """收尾时有一条命令没有做成，别的窗口照样要关；清单没有问到，过一会儿再问。"""
    program = Program(tmp_path, running=True, sessions=[{"sessionId": str(k), "status": "alive", "path": f"/tmp/portproof-1-x/{name}/p.eprj3", "headless": True, "origin": "cli"} for k, name in ((11, "read1"), (12, "edit1"))])
    call, failing = eda.Client.call, ["list", "close"]

    def shaky(self, *args, **more):
        if args[0] == "session" and args[1] in failing:
            failing.remove(args[1])
            raise eda.ClientError("没有回答")
        return call(self, *args, **more)

    monkeypatch.setattr(eda.Client, "call", shaky)
    eda.clean_up({"process": 1, "clients": [{"executable": str(program.path), "window": None, "known": None, "before": None, "keep": False}]}, patience=2)
    assert failing == [] and program.state["sessions"] == [] and program.state["running"]  # 用户自己的客户端还开着


@pytest.mark.parametrize("code, message, kind", [("SESSION_DEAD", "session render is gone", eda.WindowGone), ("REQUEST_TIMEOUT", "timed out", eda.WindowGone),
                                                 ("EXECUTION_ERROR", f"Error: {eda._STUCK}", eda.WindowGone), ("EXECUTION_ERROR", "TypeError", eda.ClientError)], ids=["崩溃", "没有回答", "打不开工程", "别的错误"])
def test_a_crashed_or_stuck_window_is_told_apart_from_other_errors(tmp_path, code, message, kind):
    """崩溃和卡住的，换一个窗口再试一次就好；脚本自己出的错，再试也没有用。"""
    program = Program(tmp_path)
    with eda.Client(program.path) as client:
        program.set(crashes=1, crash_code=code, crash_text=message)
        with pytest.raises(eda.ClientError, match=code) as caught:
            client.run(tmp_path / "工程.eprj3", "return 1")
    assert type(caught.value) is kind and not program.state["running"]


def test_a_window_that_is_not_ready_in_time_is_closed_and_opened_again(tmp_path, monkeypatch):
    """电脑很忙时，客户端 20 秒没有把窗口准备好就算失败，窗口却还留着。关掉它，再试一次就好（加测的 X79、X82）。"""
    monkeypatch.setattr(eda, "_BREATHER", 0)
    program, index = Program(tmp_path, reply={"n": 1}), tmp_path / "工程.eprj3"
    with eda.Client(program.path) as client:
        program.set(unready=1)
        with pytest.raises(eda.WindowGone, match="BRIDGE_NOT_READY"):
            client.run(index, "return 1")
        assert not [s for s in program.state["sessions"] if s["path"]]
        assert client.run(index, "return 1") == {"n": 1}
    assert not program.state["running"]


@pytest.mark.skipif(os.name != "posix", reason="只在 macOS、Linux 上做")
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


class Registry:
    """冒充 winreg：{(根, 看哪一半): {子项: {名称: 值}}}。"""

    HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER, KEY_READ, KEY_WOW64_64KEY, KEY_WOW64_32KEY = "HKLM", "HKCU", 1, 256, 512

    def __init__(self, keys):
        self.keys = keys

    @contextlib.contextmanager
    def OpenKey(self, key, name, reserved=0, access=1):
        found = self.keys.get((key, access - 1)) if isinstance(key, str) else key[name]
        if found is None:
            raise OSError(f"没有 {name}")
        yield found

    def QueryInfoKey(self, key):
        return len(key), len(key), 0

    def EnumKey(self, key, k):
        return list(key)[k]

    def EnumValue(self, key, k):
        return *list(key.items())[k], 1


@pytest.fixture
def nowhere(tmp_path, monkeypatch):
    """电脑上装着的客户端，用平常的办法都找不到。"""
    for name in ("LCEDA_PRO", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "空的").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "空的"))
    if sys.platform == "darwin":
        monkeypatch.setattr(sys, "platform", "linux")


@pytest.mark.parametrize("name, value", [("InstallLocation", "{}"), ("DisplayIcon", "{}/easyeda-pro.exe,0"), ("DisplayIcon", '"{}/easyeda-pro.exe"'), ("UninstallString", '"{}/Uninstall x.exe" /allusers')])
@pytest.mark.parametrize("place", [("HKLM", 256), ("HKLM", 512), ("HKCU", 0)], ids=["64 位", "32 位", "只给自己装"])
def test_a_client_on_another_drive_is_found_in_the_registry(tmp_path, monkeypatch, nowhere, place, name, value):
    """客户端装在 D 盘，刚装完，PATH 还没有更新。"""
    folder = tmp_path / "软件 EDA"
    folder.mkdir()
    (folder / "easyeda-pro.exe").write_bytes(b"")
    others = {"a": {"DisplayName": "别的软件", "InstallLocation": str(folder)}, "b": {"DisplayName": 7}, "c": {}, "d": {"DisplayName": "Some EDA", "DisplayIcon": ""}}
    monkeypatch.setitem(sys.modules, "winreg", Registry({place: others}))
    with pytest.raises(eda.ClientError, match="请先安装 4.1.70"):
        eda.find_client()
    monkeypatch.setitem(sys.modules, "winreg", Registry({place: others | {"e": {"DisplayName": "嘉立创EDA(专业版) 4.1.128", name: value.format(folder)}}}))
    assert eda.find_client() == folder / "easyeda-pro.exe"


@pytest.mark.skipif(os.name != "nt", reason="只有 Windows 有注册表")
def test_the_real_registry_can_be_read(tmp_path):
    import winreg

    name = rf"{eda._UNINSTALL}\portproof-test-{os.getpid()}"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, name) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "嘉立创EDA(专业版) 4.1.128")
        winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, rf"{tmp_path}\lceda-pro.exe,0")
    try:
        assert tmp_path in eda._registered()
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, name)


@pytest.mark.parametrize("place, name", [("LCEDA.app/Contents/MacOS", "LCEDA.app/Contents/Resources"), ("lceda-pro", "lceda-pro/resources")], ids=["macOS", "Windows、Linux"])
def test_a_client_without_a_command_line_is_not_even_started(tmp_path, place, name):
    """4.1.70 以前的客户端不认识命令：运行它只会打开图形界面，一直不回答。"""
    (tmp_path / place).mkdir(parents=True)
    (tmp_path / name / "app").mkdir(parents=True)
    program = Program(tmp_path / place)
    assert eda.installed_version(program.path) is None
    (tmp_path / name / "app" / "version.txt").write_text("4.1.128.eafc08c8.4d2fa1, 12/09/2026", encoding="utf-8")
    assert eda.installed_version(program.path) == (4, 1, 128)
    with eda.Client(program.path):
        pass
    called = len(program.calls)
    (tmp_path / name / "app" / "version.txt").write_text("4.1.69.0123abcd, 01/09/2026", encoding="utf-8")
    with pytest.raises(eda.ClientError, match="4.1.69，还没有命令行。请升级到 4.1.70"), eda.Client(program.path):
        pass
    assert len(program.calls) == called


@pytest.mark.parametrize("command, reason", [("doctor", "可能是版本太旧"), ("open", "请手动打开它看一下：要激活")])
def test_a_client_that_never_answers_is_explained_at_once(tmp_path, monkeypatch, command, reason):
    program, asked, execute = Program(tmp_path), [], eda.Client._execute

    def silent(self, args, timeout):
        asked.append(args[0])
        if args[0] == command:
            raise eda.Silent("没有回答")
        return execute(self, args, timeout)

    monkeypatch.setattr(eda.Client, "_execute", silent)
    with pytest.raises(eda.ClientError, match=reason), eda.Client(program.path):
        pass
    assert asked.count(command) == 1  # 不再一遍一遍地等


def test_an_online_client_the_user_is_working_in_is_not_touched(tmp_path):
    """打开本地工程会把整个客户端切到半离线模式。用户正开着的在线工程不能受影响。"""
    users = {"sessionId": "1", "status": "alive", "path": "", "headless": False, "origin": "user"}
    program = Program(tmp_path, running=True, sessions=[users], mode="ONLINE")
    before = program.state
    with pytest.raises(eda.ClientError, match="全在线.*退出嘉立创EDA"), eda.Client(program.path):
        pass
    assert program.state == before and "open" not in [c["command"] for c in program.calls]
