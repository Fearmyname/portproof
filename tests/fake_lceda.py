"""冒充嘉立创EDA 客户端的程序：命令和回答的格式与真的一样，状态记在旁边的 state.json 里。

客户端封装的测试用它。Windows 免安装包在 GitHub 的机器上试跑全程也用它，那里没有客户端，见 tools/try_bundle.py。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def _patiently(action):
    """Windows 上，别的进程正开着这个文件时读写会失败，过一会儿再来。"""
    for _ in range(200):
        try:
            return action()
        except PermissionError:
            time.sleep(0.02)
    return action()


class Program:
    """folder 里的一个假客户端：path 是可执行文件，state 是现在的状态，calls 是收到过的命令。

    state 里可以多给几样：reply，执行脚本的结果；case，照这个测试工程的原厂制造文件和工程文件现算结果；crashes，接下来几次执行脚本都报错；mode，运行模式；
    unready，接下来几次打开工程都没有在规定的时间内准备好，窗口却留着；
    lingers，打开窗口时留下一个后台进程，它继承了标准输出。
    都没有时，执行脚本要 30 秒。
    """

    def __init__(self, folder: Path, running=False, sessions=(), **more):
        self.folder, command = folder, f'"{sys.executable}" -E -X utf8 "{Path(__file__).resolve()}"'
        self.path = folder / ("lceda-pro.cmd" if os.name == "nt" else "lceda-pro")
        # .cmd 文件按系统的代码页读，里面不能写带中文的文件夹
        self.path.write_text(f'@{command} "%~dp0." %*\n' if os.name == "nt" else f'#!/bin/sh\nexec {command} "{folder}" "$@"\n', encoding="utf-8")
        self.path.chmod(0o755)
        _save(folder, {"running": running, "count": 10, "sessions": list(sessions), **more})

    @property
    def state(self) -> dict:
        """关掉的窗口不算。"""
        now = _load(self.folder)
        return now | {"sessions": [s for s in now["sessions"] if s["status"] == "alive"]}

    def set(self, **values) -> None:
        _save(self.folder, _load(self.folder) | values)

    @property
    def calls(self) -> list[dict]:
        return [json.loads(line) for line in _patiently(lambda: (self.folder / "calls.jsonl").read_text(encoding="utf-8")).splitlines()]


def _load(folder: Path) -> dict:
    return json.loads(_patiently(lambda: (folder / "state.json").read_text(encoding="utf-8")))


def _save(folder: Path, state: dict) -> None:
    new = folder / f"new-{os.getpid()}"
    new.write_text(json.dumps(state), encoding="utf-8")
    _patiently(lambda: new.replace(folder / "state.json"))


@contextlib.contextmanager
def _in_turn(folder: Path):
    """同时来的命令一个一个做。"""
    with open(folder / "lock", "a+b") as file:
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    file.seek(0)
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.02)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX)
        yield


def _worked_out(now: dict, session: str, code: str) -> object:
    """真的客户端会给出什么：读回的内容照工程文件，导出的制造文件用原厂的。"""
    sys.path.insert(1, str(Path(__file__).resolve().parents[1] / "src"))
    from fake_client import FakeClient, board_of, fab_as_export, shop_of

    client, path = FakeClient(board_of(now["case"]), fab_as_export(now["case"])), next(s["path"] for s in now["sessions"] if s["sessionId"] == session)
    if path:
        return client.run(Path(path), code)
    client.library = shop_of(now["case"])  # 没有打开工程的窗口，只用来查元件库
    return client.ask(code, 0)


def _invoke(folder: Path, now: dict, args: list[str]) -> dict | None:
    """执行脚本。结果先编码成 ASCII 存着，再分段取。"""
    if now.get("crashes"):
        now["crashes"] -= 1
        return {"ok": False, "error": {"code": now.get("crash_code", "SESSION_DEAD"), "message": now.get("crash_text", "session render is gone")}}
    session, code = (args[args.index(name) + 1] for name in ("--session", "--code-file"))
    code, kept = Path(code).read_text(encoding="utf-8"), folder / f"reply-{session}.json"
    if part := re.search(r"slice\((\d+), (\d+)\)", code):
        return {"ok": True, "value": kept.read_text(encoding="ascii")[int(part[1]) : int(part[2])]}
    assert "toString(16)" in code
    if now.get("reply") is None and "case" not in now:
        return None
    text = json.dumps(_worked_out(now, session, code) if "case" in now else now["reply"])
    kept.write_text(text, encoding="ascii")
    return {"ok": True, "value": str(len(text))}


def _answer(folder: Path, now: dict, command: str, args: list[str]) -> dict | None:
    value = None
    if command == "doctor":
        value = {"connected": now["running"], "bridgeVersion": "4.1.128"}
    elif command == "open":
        now["running"], now["count"] = True, now["count"] + 1
        path = args[args.index("--path") + 1] if "--path" in args else ""
        now["sessions"].append({"sessionId": str(now["count"]), "status": "alive", "path": path, "headless": "--headless" in args, "origin": "cli"})
        value = {"sessionId": str(now["count"])}
        if path and now.get("unready"):
            now["unready"] -= 1
            return {"ok": False, "error": {"code": "BRIDGE_NOT_READY", "message": "command space not ready in render after 20000ms"}}
        if now.get("lingers"):
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], close_fds=False)
    elif command == "session list":
        value = now["sessions"]
    elif command == "session close":
        for s in now["sessions"]:  # 关掉的窗口还留在清单里，真的客户端也是这样
            if s["sessionId"] == args[args.index("--session") + 1]:
                s["status"] = "closed"
        value = {"status": "closed"}
    elif command == "stop":
        now["running"], now["sessions"], value = False, [], "stopping"
    elif command == "format":
        value = {"summary": {"error": 0, "warning": 0}, "problems": []}
    elif command == "mode":
        value = {"mode": now.get("mode", "HALF_OFFLINE")}
    elif command == "invoke":
        return _invoke(folder, now, args)
    return {"ok": True, "value": value}


def main() -> None:
    folder, args = Path(sys.argv[1]), sys.argv[2:]
    command = " ".join(args[:2]) if args[0] == "session" else args[0]
    if os.name == "posix":
        os.set_blocking(0, False)
    with _in_turn(folder):
        with open(folder / "calls.jsonl", "a", encoding="utf-8") as log:
            log.write(json.dumps({"command": command, "args": args, "stdin": os.read(0, 1000).decode(), "tmp": os.environ.get("TMPDIR")}) + "\n")
        now = _load(folder)
        answer = _answer(folder, now, command, args)
        if answer is not None:
            _save(folder, now)
    if answer is None:
        time.sleep(30)
        return
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
