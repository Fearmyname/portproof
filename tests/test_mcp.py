"""MCP 服务：新旧两代协议、六个工具、长任务接着等、取消和退出。真正的客户端由 fake_client 冒充。"""

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fake_client import CASES, FakeClient, board_of, fab_as_export, fab_of, valid
from synthetic import build_cfb, sample_pcbdoc

from portproof import certificate, client as eda, mcp_server as mcp, migrate
from portproof.cases import default_data_dir, load_cases

META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}, "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"}}


class Conversation:
    """与服务对话：send 发一条，read 收一条，call 调用工具并等到答复。"""

    def __init__(self, wait=30, modern=False):
        self.lines, self.replies, self.modern, self.count = queue.Queue(), queue.Queue(), modern, 0
        self.server = mcp.Server(iter(self.lines.get, None), self, wait=wait)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()
        if not modern:
            self.request("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "test", "version": "1"})
            self.send({"method": "notifications/initialized"})

    def _serve(self):
        self.server.run()
        self.server.close()

    def write(self, data):
        assert data.isascii() and data.count(b"\n") == 1 and data.endswith(b"\n")
        self.replies.put(json.loads(data))

    def flush(self):
        pass

    def send(self, message):
        self.lines.put(json.dumps({"jsonrpc": "2.0", **message}).encode())

    def read(self, timeout=30):
        return self.replies.get(timeout=timeout)

    def request(self, method, **params):
        self.count += 1
        if self.modern:
            params["_meta"] = META | params.get("_meta", {})
        self.send({"id": self.count, "method": method, "params": params})
        return self.answer(self.count)

    def answer(self, number):
        self.progress = []
        while True:
            message = self.read()
            if message.get("id") == number:
                return message
            self.progress.append(message)

    def call(self, name, **arguments):
        return self.request("tools/call", name=name, arguments=arguments)["result"]

    def leave(self):
        self.lines.put(None)
        self.thread.join(20)
        assert not self.thread.is_alive()


@pytest.fixture
def talk():
    made = []

    def start(**options):
        made.append(Conversation(**options))
        return made[-1]
    yield start
    for conversation in made:
        conversation.leave()


@pytest.fixture
def sample(tmp_path):
    folder = tmp_path / "我的 板子"
    folder.mkdir()
    (folder / "示例.PcbDoc").write_bytes(build_cfb(sample_pcbdoc()))
    return folder / "示例.PcbDoc"


def text_of(result):
    return result["content"][0]["text"]


# ---- 协议 ----


def test_older_clients_shake_hands_first(talk):
    c = talk()
    for wanted, given in [("2025-11-25", "2025-11-25"), ("2024-11-05", "2024-11-05"), ("1999-01-01", "2025-11-25")]:
        result = c.request("initialize", protocolVersion=wanted, capabilities={}, clientInfo={"name": "t", "version": "1"})["result"]
        assert result["protocolVersion"] == given and result["capabilities"] == {"tools": {}} and result["serverInfo"]["name"] == "portproof" and "migrate" in result["instructions"]
    tools = c.request("tools/list")["result"]
    assert set(tools) == {"tools"} and [t["name"] for t in tools["tools"]] == ["migrate", "verify", "report", "find_parts", "convert", "inspect"]
    assert c.request("ping")["result"] == {}
    assert c.request("resources/list")["error"]["code"] == -32601


def test_newer_clients_send_their_version_with_every_request(talk):
    c = talk(modern=True)
    found = c.request("server/discover")["result"]
    assert found["supportedVersions"] == ["2026-07-28"] and found["resultType"] == "complete" and found["capabilities"] == {"tools": {}}
    assert found["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "portproof"
    tools = c.request("tools/list")["result"]
    assert tools["resultType"] == "complete" and tools["ttlMs"] > 0 and tools["cacheScope"] == "public"
    assert c.request("ping")["error"]["code"] == -32601  # 新版取消了 ping
    wrong = c.request("tools/list", _meta={"io.modelcontextprotocol/protocolVersion": "2031-01-01"})["error"]
    assert wrong["code"] == -32022 and wrong["data"] == {"supported": ["2026-07-28"], "requested": "2031-01-01"}
    assert c.request("tools/list", _meta={"io.modelcontextprotocol/clientCapabilities": None})["error"]["code"] == -32602
    c.send({"id": "sub", "method": "subscriptions/listen", "params": {"_meta": META, "notifications": {"toolsListChanged": True}}})
    confirmed = c.read()
    assert confirmed["method"] == "notifications/subscriptions/acknowledged" and confirmed["params"] == {"_meta": {"io.modelcontextprotocol/subscriptionId": "sub"}, "notifications": {}}
    c.leave()
    assert c.read() == {"jsonrpc": "2.0", "id": "sub", "result": {"resultType": "complete", "_meta": {"io.modelcontextprotocol/subscriptionId": "sub"}}}


def test_a_request_without_any_version_is_refused(talk):
    c = talk(modern=True)
    c.send({"id": 1, "method": "tools/list"})
    error = c.answer(1)["error"]
    assert error["code"] == -32602 and "initialize" in error["message"]


def test_nonsense_is_answered_and_the_service_goes_on(talk):
    c = talk()
    for line, code in [(b"{not json", -32700), (b"[]", -32600), (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', -32600), (b'{"jsonrpc":"2.0","id":1,"method":5}', -32600),
                       (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}', -32600), (b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":["x"]}}', -32602),
                       (b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"migrate","arguments":7}}', -32602), (b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"cursor":"x"}}', -32602)]:
        c.lines.put(line)
        assert c.read()["error"]["code"] == code, line
    for line in (b"", b'{"jsonrpc":"2.0","id":3,"result":{}}', b'{"jsonrpc":"2.0","method":"notifications/whatever"}', b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":[1]}}'):
        c.lines.put(line)  # 不需要答复的
    assert c.request("ping")["result"] == {} and c.replies.empty()


def test_every_tool_is_described_for_the_model(talk):
    for tool in talk().request("tools/list")["result"]["tools"]:
        schema = tool["inputSchema"]
        assert tool["title"] and len(tool["description"]) > 30 and schema["additionalProperties"] is False and set(schema["required"]) <= set(schema["properties"])
        assert all(p["type"] in ("string", "boolean") and p["description"] for p in schema["properties"].values())
        assert tool["annotations"]["destructiveHint"] is False and tool["annotations"]["readOnlyHint"] == (tool["name"] in ("report", "find_parts", "inspect")) and tool["annotations"]["openWorldHint"] == (tool["name"] == "find_parts")


# ---- 工具 ----


def test_wrong_arguments_are_explained_to_the_model(talk, sample):
    c = talk()
    for arguments, expected in [({}, "缺少参数 source"), ({"path": str(sample)}, "没有参数 path"), ({"source": str(sample), "open": "yes"}, "true 或 false"), ({"source": 5}, "应当是文字")]:
        result = c.call("migrate", **arguments)
        assert result["isError"] and expected in text_of(result), text_of(result)
    assert "source（必填）" in text_of(c.call("migrate"))
    missing = c.call("inspect", source=str(sample.with_name("实例.PcbDoc")))  # 名字写错：告诉它附近有哪些
    assert missing["isError"] and "找不到" in text_of(missing) and "示例.PcbDoc" in text_of(missing)
    assert c.request("tools/call", name="nothing")["error"]["code"] == -32602


def test_inspect_takes_a_file_a_folder_or_a_choice(talk, sample):
    c = talk()
    result = c.call("inspect", source=str(sample))
    assert not result["isError"] and "structuredContent" not in result and str(sample.resolve()) in text_of(result) and "3 层" in text_of(result)
    assert text_of(c.call("inspect", source=str(sample.parent))) == text_of(result) == text_of(c.call("inspect", source=sample.resolve().as_uri()))
    shutil.copy(sample, sample.with_name("另一块.PcbDoc"))
    result = c.call("inspect", source=str(sample.parent))
    assert not result["isError"] and "2 块板" in text_of(result) and "另一块.PcbDoc" in text_of(result) and "示例.PcbDoc" in text_of(result)
    result = c.call("migrate", source=str(sample.parent))
    assert result["isError"] and "请指定一个" in text_of(result)


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient(board_of("C1"), fab_as_export("C1"))
    monkeypatch.setattr(migrate.eda, "Client", lambda *given: client)
    monkeypatch.setattr(migrate.eda, "open_projects", lambda *given: [])
    return client


@pytest.fixture
def c1(tmp_path):
    """用户的文件夹：一块板，旁边放着原厂 Gerber。"""
    folder = tmp_path / "调试器"
    folder.mkdir()
    shutil.copy(load_cases()["C1"].pcbdoc_path(default_data_dir()), folder / "Debugger.PcbDoc")
    shutil.copytree(fab_of("C1"), folder / "Gerber")
    return folder


def structured(result, name):
    schema = mcp.TOOLS[name].output
    data = result["structuredContent"]
    valid(data, {**schema, "required": ["status"]}, name)
    return data


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
@pytest.mark.parametrize("modern", [False, True], ids=["旧版协议", "新版协议"])
def test_one_sentence_one_call(talk, fake, c1, modern):
    """用户只说了文件夹：一次调用做完全程，参照用旁边的原厂文件，工程打开给用户看。"""
    c = talk(modern=modern)
    c.count += 1
    c.send({"id": c.count, "method": "tools/call", "params": {"name": "migrate", "arguments": {"source": str(c1)}, "_meta": (META if modern else {}) | {"progressToken": "p"}}})
    result = c.answer(c.count)["result"]
    data = structured(result, "migrate")
    assert (data["verdict"], data["reference"], data["opened"], data["outdated"]) == ("PASS", "fab", True, False) and not result["isError"]
    assert text_of(result).startswith("结论：通过（PASS）") and data["certificate"] in text_of(result) and Path(data["certificate"]).is_file()
    assert Path(data["project"]).parent == c1.resolve() / "Debugger-portproof" and fake.shown[0].parent == Path(data["project"])
    assert {n["what"] for n in data["not_migrated"]} >= {"这几种设计规则没有迁移：丝印到开窗、孔径范围、最小焊环"} and data["next_steps"]
    steps = [m["params"] for m in c.progress]
    assert [s["progress"] for s in steps] == list(range(1, len(steps) + 1)) and {s["progressToken"] for s in steps} == {"p"} and any("找到原厂制造文件" in s["message"] for s in steps)
    assert ("resultType" in result) == modern


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_convert_then_verify_then_report(talk, fake, c1):
    c = talk()
    result = c.call("convert", source=str(c1 / "Debugger.PcbDoc"))
    done = structured(result, "convert")
    assert done["verified"] is False and done["self_check_ok"] and "还没有核对过" in text_of(result) and done["project"] in text_of(result)
    assert "模板" not in text_of(result)  # 工具没有这个选项：提到它，模型就会劝用户去试
    assert not (Path(done["project"]).parent / "certificate.json").exists()
    checked = structured(c.call("verify", project=done["project"]), "verify")
    assert checked["verdict"] == "PASS" and checked["reference"] == "fab" and not checked["opened"] and fake.shown == []
    read = c.call("report", certificate=done["project"])
    assert structured(read, "report") == checked and text_of(read).startswith("结论：通过")
    index = next(Path(done["project"]).glob("*.eprj3"))
    index.write_text(index.read_text(encoding="utf-8") + " ", encoding="utf-8")
    read = c.call("report", certificate=checked["certificate"])
    assert structured(read, "report")["outdated"] and text_of(read).startswith("注意：工程在出证书以后被改动过")
    assert structured(c.call("convert", source=str(c1 / "Debugger.PcbDoc")), "convert")["project"] != done["project"]  # 改动过的工程不覆盖


def test_what_the_user_should_check_comes_with_its_place(talk, sample, monkeypatch):
    read = mcp.read_pcbdoc
    monkeypatch.setattr(mcp, "read_pcbdoc", lambda path: replace(read(path), custom_mask_pads=(0, 1)))
    items = structured(talk().call("convert", source=str(sample)), "convert")["not_migrated"]
    found = next(n["where"] for n in items if n["what"].startswith("焊盘另存的自定义开窗形状"))
    assert len(found) == 2 and all(re.fullmatch(r"焊盘 \S+ \(-?[\d.]+, -?[\d.]+\)", place) for place in found)
    assert all("where" not in n for n in items if n["effect"] == certificate.EFFECTS["pending"])


def test_without_the_client_nothing_is_claimed(talk, sample, monkeypatch):
    def missing(*given):
        raise eda.ClientError("找不到嘉立创EDA 专业版")
    monkeypatch.setattr(migrate.eda, "Client", missing)
    result = talk().call("migrate", source=str(sample))
    data = structured(result, "migrate")
    assert data["verdict"] == "INCOMPLETE" and not data["opened"] and "不能当作没问题" in text_of(result) and "找不到嘉立创EDA 专业版" in text_of(result)


# ---- 长任务 ----


@pytest.fixture
def slow(monkeypatch):
    """一个要等放行才做完的工具，记下做了几次、停了几次。"""
    class Slow:
        def __init__(self):
            self.go, self.ran, self.stopped = threading.Event(), [], threading.Event()

        def run(self, arguments, task, client):
            self.ran.append(arguments["source"])
            task.progress("第一步")
            while not self.go.wait(0.01):
                if task.stop.is_set():
                    self.stopped.set()
                    raise eda.Cancelled()
            task.progress("第二步")
            return mcp.Reply("做完了", {"status": "done"})
    slow = Slow()
    tool = mcp.TOOLS["migrate"]
    monkeypatch.setitem(mcp.TOOLS, "migrate", mcp.Tool(tool.name, tool.title, tool.description, slow.run, tool.properties, tool.required, tool.output, uses_client=True))
    return slow


def test_the_first_steps_are_told_even_when_they_go_fast(talk, sample, monkeypatch):
    """机器忙的时候，等结果的线程会比干活的线程晚起步，前几步的进度照样要说。"""
    wait = mcp.Server._wait_for

    def late(self, call, tool, key, task, *more):
        task.thread.join(10)
        wait(self, call, tool, key, task, *more)

    def quick(arguments, task, client):
        for step in ("一", "二", "三"):
            task.progress(step)
        return mcp.Reply("做完了", {"status": "done"})

    tool = mcp.TOOLS["migrate"]
    monkeypatch.setitem(mcp.TOOLS, "migrate", mcp.Tool(tool.name, tool.title, tool.description, quick, tool.properties, tool.required, tool.output, uses_client=True))
    monkeypatch.setattr(mcp.Server, "_wait_for", late)
    c = talk()
    c.count += 1
    c.send({"id": c.count, "method": "tools/call", "params": {"name": "migrate", "arguments": {"source": str(sample)}, "_meta": {"progressToken": "p"}}})
    assert text_of(c.answer(c.count)["result"]) == "做完了" and [(m["params"]["progress"], m["params"]["message"]) for m in c.progress] == [(1, "一"), (2, "二"), (3, "三")]


def test_a_long_job_is_waited_for_not_started_again(talk, slow, sample):
    c = talk(wait=0.3)
    first = c.call("migrate", source=str(sample.parent))
    assert structured(first, "migrate")["status"] == "running" and not first["isError"] and "用完全相同的参数再调用一次" in text_of(first)
    (sample.parent / "示例-portproof").mkdir()  # 输出写进了用户给的文件夹，它的修改时间变了，仍然是同一件事
    assert structured(c.call("migrate", source=str(sample), open=True), "migrate")["step"] == "第一步"
    slow.go.set()
    assert text_of(c.call("migrate", source=str(sample.parent))) == "做完了" and len(slow.ran) == 1
    assert text_of(c.call("migrate", source=str(sample.parent))) == "做完了" and len(slow.ran) == 2  # 结果取走以后再调用，就是重新做
    slow.go.clear()
    c.call("migrate", source=str(sample))
    time.sleep(0.02)
    sample.write_bytes(sample.read_bytes() + b"x")  # 源文件变了：不能拿旧文件的结果交差
    slow.go.set()
    assert text_of(c.call("migrate", source=str(sample))) == "做完了" and len(slow.ran) == 4


def test_cancelling_stops_the_job_unless_someone_else_waits(talk, slow, sample):
    c = talk()
    ask = lambda number: c.send({"id": number, "method": "tools/call", "params": {"name": "migrate", "arguments": {"source": str(sample)}, "_meta": {"progressToken": number}}})
    ask("a"), ask("b")
    assert {c.read()["params"]["progressToken"] for _ in range(2)} == {"a", "b"} and len(slow.ran) == 1  # 两个请求等同一件事
    c.send({"method": "notifications/cancelled", "params": {"requestId": "a"}})
    assert c.request("ping")["result"] == {} and not slow.stopped.wait(0.2)  # 另一个请求还在等，不能停
    c.send({"method": "notifications/cancelled", "params": {"requestId": "b"}})
    assert slow.stopped.wait(5)
    slow.go.set()
    assert text_of(c.call("migrate", source=str(sample))) == "做完了" and len(slow.ran) == 2
    assert c.progress == [] and c.replies.empty()  # 取消了的请求不再有任何消息


def test_only_one_board_uses_the_client_at_a_time(talk, slow, sample):
    c = talk(wait=0.3)
    other = sample.with_name("另一块.PcbDoc")
    shutil.copy(sample, other)
    c.call("migrate", source=str(sample))
    queued = structured(c.call("migrate", source=str(other)), "migrate")
    assert "排队中" in queued["step"] and slow.ran == [str(sample)]
    assert not c.call("inspect", source=str(sample))["isError"]  # 用不着客户端的照样能做
    slow.go.set()
    assert text_of(c.call("migrate", source=str(sample))) == text_of(c.call("migrate", source=str(other))) == "做完了" and slow.ran == [str(sample), str(other)]


def test_leaving_stops_the_job(slow, sample):
    c = Conversation(wait=0.2)
    c.call("migrate", source=str(sample))
    c.leave()
    assert slow.stopped.wait(5)


def test_a_bug_is_reported_as_a_bug(talk, sample, monkeypatch, capfd):
    def broken(path):
        raise KeyError("GND")
    monkeypatch.setattr(mcp, "read_pcbdoc", broken)
    c = talk()
    result = c.call("inspect", source=str(sample))
    assert result["isError"] and "程序内部出错：KeyError" in text_of(result) and "不要当作通过" in text_of(result) and "代码页" not in text_of(result)
    monkeypatch.setattr(mcp.Server, "_dispatch", lambda *given: 1 / 0)
    assert c.request("ping")["error"]["code"] == -32603
    assert "ZeroDivisionError" in capfd.readouterr().err


def test_the_printed_configuration_can_be_pasted(capsys):
    from portproof.cli import main

    assert main(["mcp", "--config"]) == 0
    shown = capsys.readouterr().out
    entry = json.loads(shown[shown.index("{"): shown.rindex("}") + 1])["mcpServers"]["portproof"]
    assert Path(entry["command"]).is_absolute() and Path(entry["command"]).exists() and entry["args"][-1] == "mcp"
    assert "claude mcp add" in shown and "codex mcp add" in shown


# ---- 真正的进程 ----


def start_service():
    environment = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")} | {"PYTHONPATH": str(Path(mcp.__file__).parents[1])}
    return subprocess.Popen([sys.executable, "-m", "portproof", "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment)


def test_over_real_pipes(sample):
    process = start_service()
    messages = [{"id": 1, "method": "server/discover", "params": {"_meta": META}}, {"id": 2, "method": "tools/call", "params": {"_meta": META, "name": "inspect", "arguments": {"source": str(sample)}}}]
    replies = []
    for message in messages:
        process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode("utf-8") + b"\n")
        process.stdin.flush()
        replies.append(process.stdout.readline())
    out, err = process.communicate(timeout=30)  # 关闭标准输入，服务应当自己退出
    assert process.returncode == 0 and out == b"" and err == b"", err.decode(errors="replace")
    assert all(r.isascii() and r.endswith(b"\n") and not r.endswith(b"\r\n") for r in replies)
    assert json.loads(replies[0])["result"]["supportedVersions"] == ["2026-07-28"] and "示例.PcbDoc" in json.loads(replies[1])["result"]["content"][0]["text"]


def test_the_instructions_say_what_every_tool_is_for():
    """有的助手先只给模型看工具的名字，说明要等它挑中了才给（Qwen Code 就是这样）。总说明里没有提到的工具，模型就不会去挑（step-5 的“三步”）。"""
    assert all(name in mcp.INSTRUCTIONS for name in mcp.TOOLS)
    assert len(mcp.INSTRUCTIONS.encode()) < 2000  # 太长的，有的助手会截断
