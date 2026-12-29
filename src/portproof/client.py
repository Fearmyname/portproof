"""嘉立创EDA 专业版客户端：找到它、启动它，用它自带的命令行打开工程、读回图元、跑 DRC、导出制造文件。

客户端的可执行文件本身就是命令行工具，图形界面要在运行，命令才有响应。没有运行时，这里只启动一个隐藏窗口，
用完再退出；已经在运行时，只关闭自己打开的隐藏窗口，不碰用户的。两个助手同时用时，由最后用完的那个退出它。
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import NamedTuple

MOVE = 100  # mil：保存重开检查里把器件移动多远
_CLEANUP = {"session", "stop", "doctor"}  # 取消以后还要执行的命令：关掉自己打开的窗口
_LET_FINISH = _CLEANUP | {"open"}  # 取消时不中断的命令：打开到一半就杀掉，会留下一个没人管的隐藏窗口
_OLDEST = (4, 1, 70)  # 从这一版起客户端才带命令行
_UPGRADE = "请升级到 4.1.70 及以上版本再试"


class ClientError(RuntimeError):
    """找不到客户端，或者命令执行失败。"""


_BREATHER = 5  # 窗口打不开时，等几秒再试


class Silent(ClientError):
    """客户端没有在规定的时间内回答。"""


class WindowGone(ClientError):
    """打开的隐藏窗口自己崩溃了，或者卡住了一直没有回答。电脑很忙时偶尔会这样，再开一个就好。"""


class Cancelled(Exception):
    """用户中途取消。不是 ClientError：不能当作“客户端有问题”去出证书。"""


_NAMES = ("lceda-pro", "easyeda-pro")  # 国内版和国际版
_UNINSTALL = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"


def _registered() -> Iterator[Path]:
    """Windows 注册表里登记的安装目录。客户端装在别的盘上，PATH 又还没有更新时，靠它找到。"""
    try:
        import winreg
    except ImportError:
        return
    for root, view in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY), (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY), (winreg.HKEY_CURRENT_USER, 0)):
        installed = []
        with contextlib.suppress(OSError), winreg.OpenKey(root, _UNINSTALL, 0, winreg.KEY_READ | view) as programs:
            for name in [winreg.EnumKey(programs, k) for k in range(winreg.QueryInfoKey(programs)[0])]:
                with contextlib.suppress(OSError), winreg.OpenKey(programs, name) as program:
                    installed.append({k: v for k, v, _ in (winreg.EnumValue(program, n) for n in range(winreg.QueryInfoKey(program)[1])) if isinstance(v, str)})
        for values in installed:
            if "EDA" not in values.get("DisplayName", "").upper():
                continue
            if folder := values.get("InstallLocation", "").strip('" '):
                yield Path(folder)
            for file in ("DisplayIcon", "UninstallString"):  # 写法是 C:\…\x.exe,0 或 "C:\…\x.exe" /选项
                if found := re.match(r'"([^"]+)"|([^"]+?)(?:,-?\d+)?$', values.get(file, "")):
                    yield Path(found[1] or found[2]).parent


def _candidates() -> Iterator[Path]:
    """各系统上的默认安装位置。macOS 的核对过；Windows 的取自官方 CLI 文档，没有实际试过。"""
    if sys.platform == "darwin":
        yield from sorted(Path("/Applications").glob("*EDA*.app/Contents/MacOS/LCEDA-Pro"))
        return
    roots = [Path(r) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if (r := os.environ.get(k))]
    folders = [f / name for f in (*roots, *(r / "Programs" for r in roots), Path("/opt")) for name in _NAMES]
    for folder in itertools.chain(folders, _registered()):
        yield from (folder / f"{name}{suffix}" for name in _NAMES for suffix in (".exe", ""))


def find_client(given: str | Path | None = None) -> Path:
    """可执行文件：先看参数，再看环境变量 LCEDA_PRO、PATH，最后是默认安装位置和 Windows 注册表。"""
    if given and not Path(given).is_file():
        raise ClientError(f"指定的嘉立创EDA 客户端不存在：{given}")
    for path in itertools.chain((given, os.environ.get("LCEDA_PRO")), map(shutil.which, _NAMES), _candidates()):
        if path and Path(path).is_file():
            return Path(path)
    raise ClientError("找不到嘉立创EDA 专业版。请先安装 4.1.70 及以上版本；装在别处的，用 --client 或环境变量 LCEDA_PRO 指定可执行文件")


def installed_version(executable: Path) -> tuple[int, ...] | None:
    """安装目录里写着的客户端版本。没有写的返回 None。"""
    folder = executable.resolve().parent
    for place in (folder / "resources", folder.parent / "Resources"):  # 后一个是 macOS 的
        with contextlib.suppress(OSError):
            if found := re.match(r"(\d+)\.(\d+)\.(\d+)", (place / "app" / "version.txt").read_text(encoding="utf-8", errors="replace")):
                return tuple(map(int, found.groups()))
    return None


def _environment() -> dict[str, str]:
    """给客户端的环境变量。

    客户端把连接点放在临时目录里。不少 AI 助手启动 MCP 服务时只传几个环境变量，不带 TMPDIR，或者换成自己的目录，
    那样就连不上用户已经开着的客户端，另起一个又会互相卡住。所以在 macOS 上固定用系统分给每个用户的临时目录，
    从程序坞打开的客户端用的就是它。
    """
    environment = dict(os.environ)
    if sys.platform == "darwin":
        try:
            environment["TMPDIR"] = os.confstr(65537) or environment.get("TMPDIR", "/tmp")  # 65537：_CS_DARWIN_USER_TEMP_DIR
        except (ValueError, OSError):
            pass
    return environment


_ACTIVE: set["Client"] = set()  # 正在用的客户端，被迫提前退出时要靠它收尾


def _lock(file, release: bool = False) -> bool:
    """占住文件或放开它；已经被别的进程占着时返回 False。"""
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(file.fileno(), 1 << 20, os.SEEK_SET)  # 占内容后面很远的一个字节：Windows 上占住的部分别人读不了
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK if release else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_UN if release else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _written(file) -> str:
    file.seek(0)
    return file.read().decode("utf-8", "replace")


class _Note:
    """portproof 启动的客户端：第一个窗口的编号，和它的进程号。窗口编号每次都不同，凭它认得出是不是同一次启动的。"""

    def __init__(self, file) -> None:
        self.file = file

    def read(self) -> dict:
        self.file.seek(0)
        try:
            value = json.loads(self.file.read() or "{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) and value.keys() == {"session", "processes"} else {}

    def write(self, **value) -> None:
        self.file.seek(0)
        self.file.truncate()
        self.file.write(json.dumps(value) if value else "")
        self.file.flush()


def workspace() -> tempfile.TemporaryDirectory:
    """临时工作目录。名字里带进程号：进程被强行结束以后，凭它认出哪些目录和窗口是自己留下的。"""
    return tempfile.TemporaryDirectory(prefix=f"portproof-{os.getpid()}-", ignore_cleanup_errors=True)


class Client:
    """with Client(...) as client: 进入时确保客户端在运行，退出时恢复原状。

    stop 被置位时，正在执行的命令立即中止并抛出 Cancelled，已经打开的隐藏窗口照样关掉。
    """

    def __init__(self, executable: str | Path | None = None, stop: threading.Event | None = None) -> None:
        self.executable = find_client(executable)
        self.stop = stop or threading.Event()
        self.version = ""
        self._window: str | None = None  # 占位的隐藏窗口。它开着，别的 portproof 进程就知道还有人在用
        self._known: list[str] | None = None  # 打开占位窗口之前就有的窗口
        self._before: set[int] | None = None  # 由我们启动时，启动之前就有的客户端进程
        self._processes: set[int] = set()  # portproof 启动的客户端进程
        self._keep = False

    def _execute(self, args: tuple[str, ...], timeout: float) -> tuple[str, str]:
        """运行客户端的一条命令，返回它的标准输出和标准错误。

        输出写进临时文件，不用管道：客户端第一次启动时会留下一个后台进程，它要是把管道也继承了去，读的一方就永远等不到结束。
        stdin 不能让它继承：作为 MCP 服务运行时，标准输入上走的是协议数据。
        """
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            try:
                process = subprocess.Popen([str(self.executable), *args], stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=_environment())
            except OSError as exc:
                raise ClientError(f"{self.executable} 运行不了：{exc.strerror or exc}") from exc
            deadline = time.monotonic() + timeout
            try:
                while True:
                    try:
                        process.wait(0.2)
                        break
                    except subprocess.TimeoutExpired:
                        if self.stop.is_set() and args[0] not in _LET_FINISH:
                            raise Cancelled() from None
                        if time.monotonic() > deadline:
                            raise Silent(f"客户端没有在 {timeout:.0f} 秒内完成：{' '.join(args[:2])}") from None
            except BaseException:
                process.kill()
                process.wait()
                raise
            return _written(out), _written(err)

    def call(self, *args: str, timeout: float = 150) -> dict:
        if self.stop.is_set() and args[0] not in _CLEANUP:
            raise Cancelled()
        out, err = self._execute(args, timeout)
        try:
            reply = json.loads(out)
        except json.JSONDecodeError as exc:
            raise ClientError(f"客户端的回答看不懂：{' '.join(args[:2])}：{(out + err).strip()[:300]}") from exc
        if not reply.get("ok"):
            error = reply.get("error")
            gone = isinstance(error, dict) and (error.get("code") in ("SESSION_DEAD", "REQUEST_TIMEOUT", "BRIDGE_NOT_READY") or _STUCK in str(error.get("message")))
            kind = WindowGone if gone else ClientError
            raise kind(f"客户端报错：{' '.join(args[:2])}：{json.dumps(error, ensure_ascii=False)[:400]}")
        return reply["value"]

    def __enter__(self) -> "Client":
        try:
            return self._connect()
        except BaseException:
            self.__exit__()  # 启动到一半出错或被取消，也要关掉已经开了的窗口
            raise

    def _connect(self) -> "Client":
        if self.stop.is_set():
            raise Cancelled()
        if (installed := installed_version(self.executable)) and installed < _OLDEST:
            raise ClientError(f"装的嘉立创EDA 专业版是 {'.'.join(map(str, installed))}，还没有命令行。{_UPGRADE}")
        _ACTIVE.add(self)
        with self._in_turn(self.stop) as note:
            try:
                doctor = self.call("doctor", timeout=150 if installed else 60)
            except Silent:  # 旧版本不认识命令，只会打开图形界面
                hint = "请手动打开它看一下，能正常用了再试" if installed else f"可能是版本太旧，还没有命令行。{_UPGRADE}"
                raise ClientError(f"嘉立创EDA 专业版一直没有回答。{hint}") from None
            if not doctor.get("connected"):
                self._known, self._before = [], self._running()
                for attempt in range(4):  # 刚退出的客户端要过一会儿才退完，这时启动会失败
                    try:
                        self._window = self.call("open", "--headless", "true")["sessionId"]
                        break
                    except Silent:
                        raise ClientError("嘉立创EDA 专业版启动了，却一直没有准备好。请手动打开它看一下：要激活、要登录、要升级的先处理好；运行模式是“全在线”的，在设置里改成“半离线”。然后再试") from None
                    except ClientError:
                        if attempt == 3:
                            raise
                        self.stop.wait(5)
                self._processes = self._running() - self._before
                note.write(session=self._window, processes=sorted(self._processes))
                doctor = self.call("doctor")
                if not doctor.get("connected"):
                    raise ClientError("嘉立创EDA 专业版没有启动成功，请手动打开它再试")
            else:
                sessions = self.sessions() if note.read() else []
                if self._ours(note, sessions):  # 另一个 portproof 进程启动的，它走的时候会想关掉
                    self._known = [s["sessionId"] for s in sessions]
                    self._window = self.call("open", "--headless", "true")["sessionId"]
                elif self._online():
                    raise ClientError("嘉立创EDA 正开着，运行模式是“全在线”。打开本地工程会把它切到“半离线”，可能影响你正开着的在线工程。请先保存好，退出嘉立创EDA，再试一次")
        self.version = doctor.get("bridgeVersion") or ""
        return self

    def _online(self) -> bool:
        """正开着的客户端是不是全在线模式。没有这个命令的版本，当作不是。"""
        with contextlib.suppress(ClientError):
            return self.call("mode", "query", timeout=60).get("mode") == "ONLINE"
        return False

    def __exit__(self, *exc) -> None:
        try:
            self._restore()
        finally:
            _ACTIVE.discard(self)

    def _restore(self) -> None:
        if self._window is None:
            return  # 用的是用户自己开着的客户端
        with contextlib.suppress(ClientError), self._in_turn() as note:  # 收尾失败不影响结果
            with contextlib.suppress(ClientError):
                self.call("session", "close", "--session", self._window, "--destroy")
            self._leave(note)

    def _leave(self, note: "_Note") -> None:
        """客户端是 portproof 启动的，又没有别的窗口了，就退出它。"""
        if self._keep:
            note.write()  # 已经给用户打开了工程，从此算用户自己的
            return
        sessions = self.sessions()
        if not self._ours(note, sessions) or any(s.get("status") == "alive" for s in sessions):
            return
        self.call("stop")
        self._processes = set(note.read()["processes"])
        self._wait_until_gone()
        note.write()

    def _ours(self, note: "_Note", sessions: list[dict]) -> bool:
        """正开着的客户端是不是 portproof 启动的。窗口的清单只留最近几十个，开得多了，启动时的那个就不在里面了，这时看进程是不是还是那一个。"""
        started = note.read()
        return bool(started) and (started["session"] in [s["sessionId"] for s in sessions] or bool(set(started["processes"]) & self._running()))

    @contextlib.contextmanager
    def _in_turn(self, stop: threading.Event | None = None, patience: float = 60):
        """启动和退出客户端时，几个 portproof 进程排队，免得一个刚要用，另一个正好把它关掉。

        排队用的文件里记着客户端是不是由 portproof 启动的。进程死掉时，系统会替它让开。
        """
        folder = _environment()["TMPDIR"] if sys.platform == "darwin" else tempfile.gettempdir()
        user = os.getuid() if os.name == "posix" else ""
        owner = hashlib.sha256(f"{user} {self.executable.resolve()}".encode()).hexdigest()[:12]
        try:
            file = open(Path(folder) / f"portproof.{owner}.lock", "a+", encoding="utf-8")
        except OSError:
            yield _Note(io.StringIO())  # 临时目录写不了，就不排队
            return
        with file:
            deadline = time.monotonic() + patience
            while not (locked := _lock(file)) and time.monotonic() < deadline:  # 别的进程卡住了，也不能一直等
                if stop and stop.is_set():
                    raise Cancelled()
                time.sleep(0.1)
            try:
                yield _Note(file)
            finally:
                if locked:
                    _lock(file, release=True)

    def _running(self) -> set[int]:
        """正在运行的客户端主进程。只在 macOS、Linux 上做；路径里的中文在 ps 里可能被转义，所以只认程序名。"""
        if os.name != "posix":
            return set()
        try:
            listed = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return set()
        return {int(line.split(None, 1)[0]) for line in listed.splitlines() if f"/{self.executable.name} " in line and " --owner" in line}

    def _wait_until_gone(self, seconds: float = 6) -> None:
        """等自己启动的进程退完，下一次才能马上启动。

        电脑很忙时，它偶尔会卡在自己的退出流程里：窗口和连接都没了，进程一直留着占内存，普通的结束信号也不理。
        只有这时才强制结束，而且只结束自己启动的那一个。
        """
        deadline = time.monotonic() + seconds
        while left := self._processes & self._running():
            if time.monotonic() > deadline:
                if not self.call("doctor").get("connected"):
                    for process in left:
                        os.kill(process, signal.SIGKILL)
                return
            time.sleep(0.25)

    def sessions(self) -> list[dict]:
        value = self.call("session", "list")
        return value if isinstance(value, list) else value.get("sessions", [])

    def validate(self, pcb: Path) -> dict:
        """format validate 的结果：summary 是各类问题的个数，problems 是逐条明细。"""
        return self.call("format", "validate", "--file", str(pcb.resolve()))

    def run(self, index: Path, source: str) -> dict:
        """在新的隐藏窗口里打开工程，执行一段脚本，然后关掉这个窗口。"""
        budget = _budget(index)
        source = f"const patience = {_patience(index) * 1000};\n{source}"
        try:
            session = self.call("open", "--path", str(index.resolve()), "--headless", "true", timeout=budget)["sessionId"]
        except WindowGone:  # 电脑很忙时，窗口 20 秒还没有准备好就算打不开。关掉这个半开的窗口，等一下再试
            for s in self.sessions():
                if s.get("status") != "closed" and s.get("path") and Path(s["path"]) == index.resolve():
                    self.call("session", "close", "--session", s["sessionId"], "--destroy")
            self.stop.wait(_BREATHER)
            raise
        try:
            return self._evaluate(session, source, budget)
        finally:
            with contextlib.suppress(ClientError):  # 窗口已经崩溃时关不掉，不能盖住真正的原因
                self.call("session", "close", "--session", session, "--destroy")

    def ask(self, source: str, seconds: int) -> dict:
        """执行一段与工程无关的脚本，在一个没有打开工程的隐藏窗口里：占位的窗口正好；用的是用户自己的客户端时没有它，另开一个。"""
        session = self._window or self.call("open", "--headless", "true")["sessionId"]
        try:
            return self._evaluate(session, source, seconds)
        finally:
            if session != self._window:
                with contextlib.suppress(ClientError):
                    self.call("session", "close", "--session", session, "--destroy")

    def _evaluate(self, session: str, source: str, seconds: int) -> dict:
        """执行脚本，取回它的结果。结果可以很大，分段取。"""
        with workspace() as folder:
            def execute(code: str) -> str:
                script = Path(folder) / "script.js"
                script.write_text(code, encoding="utf-8")
                return self.call("invoke", "--session", session, "--code-file", str(script), "--timeout", str(seconds * 1000), timeout=seconds + 30)

            length = int(execute(_KEEP % source))
            return json.loads("".join(execute(_TAKE % (at, at + _PART)) for at in range(0, length, _PART)))

    def show(self, index: Path) -> None:
        """在看得见的窗口里打开工程，停在板子上，留给用户。"""
        session = self.call("open", "--path", str(index.resolve()))["sessionId"]  # 客户端的当前目录与我们不同，要给绝对路径
        self._keep = True
        with contextlib.suppress(ClientError):  # 工程刚打开时中间是空的，要自己去双击 PCB。替用户打开；没有做成也不要紧，工程已经在他面前了
            self._evaluate(session, f"const patience = {_GLANCE * 1000};\n{_LOOK}", _GLANCE + 5)


# ---- 被迫提前退出 ----


def own_command() -> list[str]:
    """再启动一个本程序要用的命令。打包成单个程序时没有 python -m 可用。"""
    return [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "portproof"]


def hand_over() -> None:
    """把收尾交给一个独立的进程，自己可以马上退出。

    AI 助手退出时只给 MCP 服务半秒左右（Claude Code 在 macOS 上是 0.5 秒，Windows 上 0.3 秒），来不及关掉打开的隐藏窗口。
    """
    clients = [{"executable": str(c.executable), "window": c._window, "known": [] if c._window else c._known, "before": None if c._before is None else sorted(c._before), "keep": c._keep}
               for c in list(_ACTIVE)]
    program = own_command()
    detached = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    environment = dict(os.environ)
    if program[1:]:  # 从源码目录运行时，新进程也要找得到这个包
        environment["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).resolve().parents[1]), *filter(None, [environment.get("PYTHONPATH")])])
    try:
        subprocess.Popen([*program, "_clean-up", json.dumps({"process": os.getpid(), "clients": clients})], env=environment,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detached)
    except OSError:
        pass


def clean_up(left: dict, patience: float = 4) -> None:
    """替已经退出的进程收尾：关掉它打开的隐藏窗口，停掉它启动的客户端，删掉它的临时目录。用户自己的窗口一概不动。"""
    mark = f"portproof-{left['process']}-"
    for item in left["clients"]:
        try:
            app = Client(item["executable"])
            app._keep, opening = item["keep"], item["window"] is None and item["known"] is not None
            with app._in_turn() as note:
                began, failed = time.monotonic(), 0
                while True:  # 正在打开的窗口过一会儿才出现，多看几眼。最后一眼没有要关的，也没有出错，才算完
                    found = False
                    try:
                        for s in app.sessions():
                            if s.get("status") != "alive":
                                continue
                            unnamed = opening and s.get("headless") and s.get("origin") == "cli" and not s.get("path") and s["sessionId"] not in item["known"]
                            if unnamed and item["before"] is not None:  # 客户端刚启动，还没来得及记下
                                note.write(session=s["sessionId"], processes=sorted(app._running() - set(item["before"])))
                            if unnamed or s["sessionId"] == item["window"] or mark in (s.get("path") or ""):
                                found = True
                                with contextlib.suppress(ClientError):  # 有一个没关成，别的照样要关，它下一轮再关
                                    app.call("session", "close", "--session", s["sessionId"], "--destroy")
                        failed = 0
                    except ClientError:  # 清单没有问到，过一会儿再问。一直问不到，多半是客户端已经退出了
                        failed += 1
                        if failed == 3:
                            raise
                    waited = time.monotonic() - began
                    if waited > patience and not found and not failed or waited > 30:
                        break
                    time.sleep(0.5)
                if item["known"] is not None:
                    app._leave(note)
        except ClientError:
            pass
    for folder in Path(tempfile.gettempdir()).glob(f"{mark}*"):
        shutil.rmtree(folder, ignore_errors=True)


def open_projects(executable: str | Path | None = None) -> list[Path]:
    """客户端里正开着的工程。没有安装或没有运行时是空的，不会为了问这个去启动它。"""
    try:
        app = Client(executable)
        if not app.call("doctor").get("connected"):
            return []
        return [Path(s["path"]) for s in app.sessions() if s.get("status") == "alive" and s.get("path")]
    except ClientError:
        return []


# 等工程就绪，打开其中的 PCB，读出图元。patience 是最多等多少毫秒，由 Client.run 给出。
# 盲测时开过几百次窗口，百来次里有几次工程一直打不开：下面这些接口全都不回答，自己的超时参数也不管用。
# 所以自己计时，到点就报错，由调用的一方换一个窗口重来
_STUCK = "窗口没有把工程打开"
_BOARD = f"""
const stuck = () => {{ throw new Error({json.dumps(_STUCK, ensure_ascii=False)}); }}, deadline = Date.now() + patience;
const within = p => Promise.race([p, new Promise((_, no) => setTimeout(no, Math.max(0, deadline - Date.now())))]).catch(e => e ? Promise.reject(e) : stuck());
""" + """
let info;
while (!(info && info.data && info.data.length)) {
  if (Date.now() > deadline) stuck();
  await within(eda.dmt_Project.waitForReady(undefined, 10000));
  info = await within(eda.dmt_Project.getCurrentProjectInfo());
  if (!(info && info.data && info.data.length)) await new Promise(r => setTimeout(r, 250));
}
const pcb = info.data.map(d => d.pcb || (d.itemType === 'PCB' ? d : null)).filter(Boolean)[0];
if (!pcb) throw new Error('工程里没有 PCB');
const tab = await within(eda.dmt_EditorControl.openDocument(pcb.uuid));
if (!await within(eda.dmt_EditorControl.waitForDocumentReady(tab, patience))) stuck();
"""
_OPEN = _BOARD + """
const count = {};
for (const [k, p] of Object.entries({COMPONENT: 'Component', PAD: 'Pad', LINE: 'Line', ARC: 'Arc', VIA: 'Via', FILL: 'Fill', REGION: 'Region', POLY: 'Polyline', STRING: 'String'}))
  count[k] = (await eda['pcb_Primitive' + p].getAllPrimitiveId()).length;
const comps = (await eda.pcb_PrimitiveComponent.getAll()).map(c => [c.getState_PrimitiveId(), c.getState_Designator(), c.getState_X(), c.getState_Y(), c.getState_Rotation(), c.getState_Layer()]);
const owner = new Map();  // 焊盘是哪个器件的要问客户端。编号怎么拼，各家写的工程不一样
for (const c of comps) for (const p of (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c[0])) || []) owner.set(p.getState_PrimitiveId(), c[0]);
const pads = (await eda.pcb_PrimitivePad.getAll()).map(p => [p.getState_PrimitiveId(), p.getState_PadNumber(), p.getState_X(), p.getState_Y(), p.getState_Net() || '', owner.get(p.getState_PrimitiveId()) || '']);
"""
_LOOK = _BOARD + "return await within(eda.pcb_Document.zoomToBoardOutline());"  # 整块板正好占满画面
_GLANCE = 30  # 秒。只为了让用户一眼看到板子，不值得等更久；平常 2 到 5 秒
_READ = _OPEN + "return { count, comps, pads };"
_READ_AND_EXPORT = _OPEN + """
const exportGerber = async () => {
  const f = await eda.pcb_ManufactureData.getGerberFile('export');
  if (!f) throw new Error('没有导出 Gerber');
  return new Promise((res, rej) => { const fr = new FileReader(); fr.onload = () => res(String(fr.result).split(',')[1]); fr.onerror = rej; fr.readAsDataURL(f); });
};
const settledGerber = async () => {
  let last = await exportGerber();
  for (let k = 0; systemFonts && k < 12; k++) {  // 系统字体用到时才加载，没加载好就导出，用它写的文字会整个不见。等到前后两次一样大
    await new Promise(r => setTimeout(r, 1500));
    const next = await exportGerber(), same = Math.abs(next.length - last.length) < 150;
    last = next;
    if (same && k) break;
  }
  return last;
};
const runDrc = async () => (await eda.pcb_Drc.checkDetailed()).violations.map(v => [v.errorType, v.obj1, v.obj1Type, v.obj2 || '', v.obj2Type || '', v.minDistance === undefined ? null : v.minDistance]);
const gerber = await settledGerber(), drc = await runDrc();
const strings = (await eda.pcb_PrimitiveString.getAll()).map(t => t.getState_Text());
let descriptions = [];
for (let k = 0; k < 3; k++) {  // 电脑很忙时，个别器件的属性会晚一点才到
  descriptions = (await eda.pcb_PrimitiveComponent.getAll()).map(c => [c.getState_Designator(), (c.getState_OtherProperty() || {}).Description || '']);
  if (descriptions.every(d => d[1])) break;
  await new Promise(r => setTimeout(r, 400));
}
const groups = {};  // 网络类、差分对、等长组、约束区域
for (const [name, read] of [['classes', 'getAllNetClasses'], ['pairs', 'getAllDifferentialPairs'], ['lengths', 'getAllEqualLengthNetGroups']]) groups[name] = eda.pcb_Drc[read] ? await eda.pcb_Drc[read]() : null;
groups.areas = eda.pcb_Drc.getRegionRules ? (await eda.pcb_Drc.getRegionRules()).map(r => [r.name, r['Safe Spacing'], r['Track'], r['Via Size']]) : null;  // name 是区域的编号
let rebuilt = null;
if (rebuild) {
  try {
    await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
    rebuilt = { drc: await runDrc(), gerber: await exportGerber() };
  } catch (e) { rebuilt = { error: String(e && e.message || e) }; }  // 有的工程客户端不肯重建，其余的照样要核对
}
return { count, comps, pads, drc, strings, descriptions, groups, gerber, rebuilt };
"""
# 读出原理图的网表，再按它更新 PCB，看板子变了没有。严重错误会让客户端不肯更新，把它们也带回来
_READ_SCHEMATIC = _OPEN + """
const sheets = await within(eda.dmt_Schematic.getAllSchematicsInfo());
if (!(sheets && sheets.length)) throw new Error('客户端没有读到原理图');
const page = await within(eda.dmt_EditorControl.openDocument(sheets[0].page[0].uuid));
if (!await within(eda.dmt_EditorControl.waitForDocumentReady(page, patience))) stuck();
if (eda.sch_Document.waitForAllDocsConsistent) await within(eda.sch_Document.waitForAllDocsConsistent());
const file = await eda.sch_ManufactureData.getNetlistFile('netlist', 'JLCEDA'), netlist = file ? await file.text() : null;
let problems = [];
try { problems = await eda.sch_Drc.check(true, false, true); } catch (e) {}  // 只用来说明原因，没有也行
await within(eda.dmt_EditorControl.openDocument(pcb.uuid));
await within(eda.dmt_EditorControl.waitForDocumentReady(tab, patience));
const snapshot = async () => {
  const owner = new Map(), parts = await eda.pcb_PrimitiveComponent.getAll(), count = {};
  for (const c of parts) for (const p of (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.getState_PrimitiveId())) || []) owner.set(p.getState_PrimitiveId(), c.getState_PrimitiveId());
  for (const [k, p] of Object.entries({LINE: 'Line', ARC: 'Arc', VIA: 'Via', FILL: 'Fill', POUR: 'Pour'})) count[k] = (await eda['pcb_Primitive' + p].getAllPrimitiveId()).length;
  return { count, comps: parts.map(c => [c.getState_PrimitiveId(), c.getState_Designator(), c.getState_X(), c.getState_Y(), c.getState_Rotation(), c.getState_Layer()]),
    pads: (await eda.pcb_PrimitivePad.getAll()).map(p => [p.getState_PrimitiveId(), p.getState_PadNumber(), p.getState_X(), p.getState_Y(), p.getState_Net() || '', owner.get(p.getState_PrimitiveId()) || '']) };
};
// 更新的时候客户端会顺手整理走线：一根断成几段，几段并成一根。所以不能光数根数，把前后不一样的几根和它们旁边的带回来，比铜的形状
const drawn = async () => new Map((await eda.pcb_PrimitiveLine.getAll()).map(x => [x.getState_PrimitiveId(), [x.getState_Layer(), x.getState_StartX(), x.getState_StartY(), x.getState_EndX(), x.getState_EndY(), x.getState_LineWidth()]]));
const close = (a, b) => a[0] === b[0] && [1, 2].every(k => Math.min(a[k], a[k + 2]) - a[5] <= Math.max(b[k], b[k + 2]) + b[5] && Math.min(b[k], b[k + 2]) - b[5] <= Math.max(a[k], a[k + 2]) + a[5]);
const compare = (was, now) => {
  const alike = (id, v) => String(was.get(id)) === String(v) && String(now.get(id)) === String(v);
  const gone = [...was].filter(([id, v]) => !alike(id, v)).map(([, v]) => v), added = [...now].filter(([id, v]) => !alike(id, v)).map(([, v]) => v), moved = gone.concat(added);
  if (moved.length > 5000) return null;
  return { gone, added, near: moved.length ? [...now].filter(([id, v]) => alike(id, v) && moved.some(m => close(m, v))).map(([, v]) => v) : [] };
};
const before = await snapshot(), was = await drawn(), result = { pages: sheets.map(s => s.page.map(p => p.name)), netlist, problems: Array.isArray(problems) ? problems : [], before, updated: null, after: null };
if (!eda.pcb_Document.importChanges) return { ...result, untried: '这一版客户端没有按原理图更新 PCB 的接口' };
const late = Symbol(), done = await Promise.race([eda.pcb_Document.importChanges(undefined, true), new Promise(r => setTimeout(() => r(late), 120000))]);
if (done === late) return { ...result, untried: '按原理图更新 PCB，两分钟没有做完' };
return { ...result, updated: Boolean(done), after: await snapshot(), redrawn: compare(was, await drawn()) };
"""
_MOVE_AND_SAVE = _OPEN + f"""
const c = comps[0];
if (!c) throw new Error('客户端没有读到任何器件');
if (!await eda.pcb_PrimitiveComponent.modify(c[0], {{ x: c[2] + {MOVE}, y: c[3] }})) throw new Error('移动失败');
if (!await eda.pcb_Document.save()) throw new Error('保存失败');
const persist = await eda.sch_SourceDocument.waitForPersistReady({{ projectId: info.uuid, timeoutMs: 30000 }});
if (!persist.ok) throw new Error('没有写到磁盘');
return {{ moved: c[0], comps, pads }};
"""


# 结果先编码成只有 ASCII 的 JSON 文本，存在窗口里，再一段一段取回来。
# 编码成 ASCII：4.1.128 的命令行程序分块转发回答，正好落在分块处的非 ASCII 字符会变成乱码。盲测 B27 的 460 条器件描述里
# 有一条的 ± 因此读错，换成满是中文的板子更容易碰上。
# 分段：一次最多返回 8 MiB，盲测 B12 的制造文件超过了。引号和反斜杠传送时要多占一个字节，所以每段取一半以下
_KEEP = """const result = await (async () => {
%s
})();
globalThis.portproofResult = JSON.stringify(result === undefined ? null : result).replace(/[\\u007f-\\uffff]/g, c => '\\\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));
return String(globalThis.portproofResult.length);
"""
_TAKE = "return globalThis.portproofResult.slice(%d, %d);"
_PART = 4_000_000


def _size(index: Path) -> float:
    """工程里 PCB 文件的大小，MB。"""
    return sum(p.stat().st_size for p in index.parent.glob("pcb/*") if p.is_file()) / 1e6


def _budget(index: Path) -> int:
    """在客户端里做一件事最多等多少秒。大板子打开、导出都慢：盲测里 60 MB 的 PcbDoc，两分钟还没有做完。"""
    return 150 + round(_size(index) * 30)


def _patience(index: Path) -> int:
    """打开工程最多等多少秒，到时候还没有打开就换一个窗口。平常 5 到 20 秒。"""
    return 60 + round(_size(index) * 10)


def read_and_export(client: Client, index: Path, rebuild: bool, system_fonts: bool = False) -> dict:
    """打开工程，读回图元和文字，跑 DRC，导出制造文件；rebuild 为真时把内电层和铺铜全部重灌一遍，另导出一份。不保存。

    system_fonts：工程里有用系统字体写的文字，要等字体加载好再导出。迁证写的工程只用客户端内置的字体，不用等。
    """
    return client.run(index, f"const rebuild = {json.dumps(rebuild)}, systemFonts = {json.dumps(system_fonts)};" + _READ_AND_EXPORT)


def move_save_reopen(client: Client, index: Path) -> tuple[dict, dict]:
    """把第一个器件移动 MOVE，保存、关闭，在新窗口里重新打开。返回移动前和重开后读到的内容。"""
    return client.run(index, _MOVE_AND_SAVE), client.run(index, _READ)


def read_schematic(client: Client, index: Path) -> dict:
    """打开工程，读出原理图的网表和检查结果，再按原理图更新 PCB，返回更新前后板上的器件和焊盘。不保存。"""
    return client.run(index, _READ_SCHEMATIC)


_LIBRARY = """
const offline = () => eda.sys_Environment?.isOfflineMode?.();
const trim = found => {
  const own = found.otherProperty || {}, value = own.Value || '', called = { 'Ω': '阻值', F: '容值', H: '电感值' }[value.slice(-1)] || '';
  let text = found.description || own.Description || '';
  if (called || own['Impedance @ Frequency']) for (const [name, said] of [[called, value], ['阻抗@频率', own['Impedance @ Frequency']], ['精度', own.Tolerance], ['额定电压', own['Voltage Rating']], ['额定电流', own['Current Rating']], ['功率', own['Power(Watts)']], ['温度系数', own['Temperature Coefficient']]])
    if (name && said && said !== '-' && !text.includes(name)) text += `${text && !/[;；]$/.test(text) ? ';' : ''}${name}:${said};`;
  return { number: own['Supplier Part'] || '', name: own['Manufacturer Part'] || found.name || '', size: own['Supplier Footprint'] || '', text, maker: own.Manufacturer || '',
           basic: own['JLCPCB Part Class'] === 'Basic Part', footprint: found.footprintUuid || found.footprint?.uuid || '' };
};
const drilled = p => Boolean(p.holeDiameter || p.holeType);
const together = async (jobs, lanes) => {
  let next = 0;
  await Promise.all(Array.from({ length: lanes }, async () => { while (next < jobs.length) await jobs[next++](); }));
};
const measure = async (library, wanted, lands) => together(wanted.map(id => async () => {
  const shape = await eda.lib_Footprint.getGeometry(id, library).catch(() => undefined);
  lands[id] = (shape?.pads || []).filter(p => !(drilled(p) && p.plated === false)).map(p => [String(p.padNumber ?? ''), p.bbox.minX, p.bbox.minY, p.bbox.maxX, p.bbox.maxY, drilled(p)]);
}), 6);
const within = async (work, empty) => {
  const late = new Promise(done => setTimeout(() => done({ ...empty, trouble: `等了 ${seconds} 秒没有回答` }), seconds * 1000));
  return Promise.race([work().catch(e => ({ ...empty, trouble: String(e?.message ?? e) })), late]);
};
"""

_LOOK_UP = """
const parts = {}, lands = {};
return within(async () => {
  if (offline()) return { parts, lands, trouble: '' };
  const library = await eda.lib_LibrariesList.getSystemLibraryUuid();
  for (let k = 0; k < numbers.length; k += 50) {
    for (const found of (await eda.lib_Device.getByLcscIds(numbers.slice(k, k + 50)) || []).map(trim)) if (found.number) parts[found.number] ??= found;
  }
  await measure(library, [...new Set(Object.values(parts).map(p => p.footprint).filter(Boolean))], lands);
  return { parts, lands, trouble: '' };
}, { parts: {}, lands: {} });
"""

_SEARCH = """
const found = questions.map(() => null);
return within(async () => {
  if (offline()) return { found, trouble: '' };
  const library = await eda.lib_LibrariesList.getSystemLibraryUuid();
  const ask = async (words, category, count) => {
    for (let tries = 0; ; tries++) {
      try { return await eda.lib_Device.search(words, library, category.length ? category : undefined, undefined, count, 1) || []; } catch (e) {
        if (tries >= (e?.code === 'DOCUMENT_NOT_READY' ? 40 : 2)) return null;
        await new Promise(done => setTimeout(done, 500));
      }
    }
  };
  await together(questions.map(([words, category, size, count, start, rounds], k) => async () => {
    const every = new Map();
    for (let round = 0, total = 0; round < rounds; round++) {
      const some = await ask(words, category, count);
      if (!some) return;
      total = Math.max(total, some.length);
      for (const one of some) every.set(one.uuid, one);
      if (every.size >= total) break;
    }
    found[k] = [...every.values()].map(trim).filter(p => /^C(?!99\\d{8}$)\\d+$/.test(p.number) && (!size || p.size === size) && p.name.toUpperCase().replace(/[^A-Z0-9]/g, '').includes(start));
  }), 6);
  return { found, trouble: '' };
}, { found });
"""

_MEASURE = """
const lands = {};
return within(async () => { await measure(await eda.lib_LibrariesList.getSystemLibraryUuid(), wanted, lands); return { lands, trouble: '' }; }, { lands });
"""


def look_up(client: Client, numbers: list[str]) -> dict:
    """到嘉立创的元件库里查立创商城编号，发出去的只有编号。70 个编号大约 2 秒。

    返回 {"parts": {编号: {number, name, size, text, maker, basic, footprint}}, "lands": {封装: [[焊盘号, 左, 下, 右, 上（mil）, 有没有孔], …]}, "trouble": 没有查成的原因}。
    查不到的编号不在里面。

    没有联网时，客户端自己会改成“全离线”，由自带的元件库回答。那份又旧又缺，不能拿来核对，所以这时不问，一个也不返回。
    窗口打开以后才断网的，这里看不出来，见 parts.Catalogue。
    """
    seconds = 30 + len(numbers) // 10
    return client.ask(f"const numbers = {json.dumps(numbers)}, seconds = {seconds};{_LIBRARY}{_LOOK_UP}", seconds + 30)


class Question(NamedTuple):
    """在元件库里搜什么。"""

    words: str
    category: tuple[str, ...] = ()  # 限定的分类
    size: str = ""  # 只要这个尺寸的
    count: int = 50  # 最多几个
    start: str = ""  # 只要型号里有这几个字符的
    rounds: int = 1  # 最多问几遍。要全部的，反复问，攒到和总数一样为止


def search(client: Client, questions: list[Question]) -> dict:
    """在嘉立创的元件库里搜，发出去的是搜索的词。一次几十个问题，同时问 6 个，每个 0.2 秒到十来秒。

    限定分类、词是“值＋尺寸”时，这个值、这个尺寸的料全部在里面，一般几十到几百个。商城每次给的总数一样，里面却有重复的，也就有漏掉的（10kΩ 0402 一共 211 个，
    问一遍只有 148 到 175 个是不同的），所以要反复问，见 Question.rounds。
    按型号搜的要给 start：短的型号，例如 SS34，搜出来的多数不相干。
    返回 {"found": [每个问题的答案，和 look_up 的 parts 里一样；没有问成的是 None], "trouble": 没有查成的原因}。C99 加八位数字的是社区自己编的号，买不到，不要。
    没有联网时一个也不问，和 look_up 一样。
    """
    seconds = 60 + 4 * len(questions)
    return client.ask(f"const questions = {json.dumps(questions)}, seconds = {seconds};{_LIBRARY}{_SEARCH}", seconds + 30)


def footprints(client: Client, wanted: list[str]) -> dict:
    """元件库里的封装，返回 {"lands", "trouble"}，lands 和 look_up 的一样。"""
    seconds = 30 + len(wanted) // 5
    return client.ask(f"const wanted = {json.dumps(wanted)}, seconds = {seconds};{_LIBRARY}{_MEASURE}", seconds + 30)


def unpack(archive: str, folder: Path) -> Path:
    """客户端返回的制造文件压缩包（base64）解到 folder。只取文件名，不理会包里的目录。"""
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(archive))) as z:
        for info in z.infolist():
            if not info.is_dir():
                (folder / PurePosixPath(info.filename).name).write_bytes(z.read(info))
    return folder
