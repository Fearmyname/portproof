"""嘉立创EDA 专业版客户端：找到它、启动它，用它自带的命令行打开工程、读回图元、跑 DRC、导出制造文件。

客户端的可执行文件本身就是命令行工具，图形界面要在运行，命令才有响应。没有运行时，这里只启动一个隐藏窗口，
用完再退出；已经在运行时，只关闭自己打开的隐藏窗口，不碰用户的。
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath

MOVE = 100  # mil：保存重开检查里把器件移动多远
_CLEANUP = {"session", "stop", "doctor"}  # 取消以后还要执行的命令：关掉自己打开的窗口
_LET_FINISH = _CLEANUP | {"open"}  # 取消时不中断的命令：打开到一半就杀掉，会留下一个没人管的隐藏窗口


class ClientError(RuntimeError):
    """找不到客户端，或者命令执行失败。"""


class Cancelled(Exception):
    """用户中途取消。不是 ClientError：不能当作“客户端有问题”去出证书。"""


def _candidates() -> list[Path]:
    """各系统上的默认安装位置。macOS 的核对过；Windows 的取自官方 CLI 文档，没有实际试过。"""
    if sys.platform == "darwin":
        return sorted(Path("/Applications").glob("*EDA*.app/Contents/MacOS/LCEDA-Pro"))
    roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    folders = [Path(r) for r in roots if r] + [Path(r) / "Programs" for r in roots if r] + [Path("/opt")]
    return [f / name / f"{name}{suffix}" for f in folders for name in ("lceda-pro", "easyeda-pro") for suffix in (".exe", "")]


def find_client(given: str | Path | None = None) -> Path:
    """可执行文件：先看参数，再看环境变量 LCEDA_PRO、PATH，最后是默认安装位置。"""
    if given and not Path(given).is_file():
        raise ClientError(f"指定的嘉立创EDA 客户端不存在：{given}")
    for path in (given, os.environ.get("LCEDA_PRO"), shutil.which("lceda-pro"), shutil.which("easyeda-pro"), *_candidates()):
        if path and Path(path).is_file():
            return Path(path)
    raise ClientError("找不到嘉立创EDA 专业版。请先安装 4.1.70 及以上版本；装在别处的，用 --client 或环境变量 LCEDA_PRO 指定可执行文件")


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
        self._started: str | None = None  # 由我们启动时，那个隐藏窗口的会话编号
        self._before: set[int] | None = None  # 由我们启动时，启动之前就有的客户端进程
        self._processes: set[int] = set()  # 由我们启动的客户端进程
        self._keep = False

    def _execute(self, args: tuple[str, ...], timeout: float) -> tuple[str, str]:
        # stdin 不能让它继承：作为 MCP 服务运行时，标准输入上走的是协议数据
        try:
            process = subprocess.Popen([str(self.executable), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding="utf-8", errors="replace", env=_environment())
        except OSError as exc:
            raise ClientError(f"{self.executable} 运行不了：{exc.strerror or exc}") from exc
        deadline = time.monotonic() + timeout
        with process:
            try:
                while True:
                    try:
                        return process.communicate(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        if self.stop.is_set() and args[0] not in _LET_FINISH:
                            raise Cancelled() from None
                        if time.monotonic() > deadline:
                            raise ClientError(f"客户端没有在 {timeout:.0f} 秒内完成：{' '.join(args[:2])}") from None
            except BaseException:
                process.kill()
                raise

    def call(self, *args: str, timeout: float = 150) -> dict:
        if self.stop.is_set() and args[0] not in _CLEANUP:
            raise Cancelled()
        out, err = self._execute(args, timeout)
        try:
            reply = json.loads(out)
        except json.JSONDecodeError as exc:
            raise ClientError(f"客户端的回答看不懂：{' '.join(args[:2])}：{(out + err).strip()[:300]}") from exc
        if not reply.get("ok"):
            raise ClientError(f"客户端报错：{' '.join(args[:2])}：{json.dumps(reply.get('error'), ensure_ascii=False)[:400]}")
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
        _ACTIVE.add(self)
        doctor = self.call("doctor")
        if not doctor.get("connected"):
            self._before = self._running()
            for attempt in range(4):  # 刚退出的客户端要过一会儿才退完，这时启动会失败
                try:
                    self._started = self.call("open", "--headless", "true")["sessionId"]
                    self._processes = self._running() - self._before
                    break
                except ClientError:
                    if attempt == 3:
                        raise
                    self.stop.wait(5)
            doctor = self.call("doctor")
            if not doctor.get("connected"):
                raise ClientError("嘉立创EDA 专业版没有启动成功，请手动打开它再试")
        self.version = doctor.get("bridgeVersion") or ""
        return self

    def __exit__(self, *exc) -> None:
        try:
            self._restore()
        finally:
            _ACTIVE.discard(self)

    def _restore(self) -> None:
        if self._started is None:
            return
        try:
            self.call("session", "close", "--session", self._started, "--destroy")
            if not self._keep and not any(s.get("status") == "alive" for s in self.sessions()):
                self.call("stop")
                self._wait_until_gone()
        except ClientError:
            pass  # 收尾失败不影响结果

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
        session = self.call("open", "--path", str(index.resolve()), "--headless", "true")["sessionId"]
        with workspace() as folder:
            try:
                script = Path(folder) / "script.js"
                script.write_text(source, encoding="utf-8")
                return self.call("invoke", "--session", session, "--code-file", str(script), "--timeout", "120000")
            finally:
                self.call("session", "close", "--session", session, "--destroy")

    def show(self, index: Path) -> None:
        """在看得见的窗口里打开工程，留给用户。"""
        self.call("open", "--path", str(index.resolve()))  # 客户端的当前目录与我们不同，要给绝对路径
        self._keep = True


# ---- 被迫提前退出 ----


def own_command() -> list[str]:
    """再启动一个本程序要用的命令。打包成单个程序时没有 python -m 可用。"""
    return [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "portproof"]


def hand_over() -> None:
    """把收尾交给一个独立的进程，自己可以马上退出。

    AI 助手退出时只给 MCP 服务半秒左右（Claude Code 在 macOS 上是 0.5 秒，Windows 上 0.3 秒），来不及关掉打开的隐藏窗口。
    """
    clients = [{"executable": str(c.executable), "started": c._started, "before": None if c._before is None else sorted(c._before), "keep": c._keep} for c in list(_ACTIVE)]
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
            app._keep, app._before = item["keep"], None if item["before"] is None else set(item["before"])
            deadline = time.monotonic() + patience
            while time.monotonic() < deadline:  # 正在打开的窗口过一会儿才出现，多看几眼
                alive = [s for s in app.sessions() if s.get("status") == "alive"]
                ours = [s for s in alive if mark in (s.get("path") or "") or s["sessionId"] == item["started"]
                        or app._before is not None and s.get("headless") and s.get("origin") == "cli" and not s.get("path")]
                for s in ours:
                    app.call("session", "close", "--session", s["sessionId"], "--destroy")
                time.sleep(0.5)
            if app._before is not None and not app._keep and not any(s.get("status") == "alive" for s in app.sessions()):
                app._processes = app._running() - app._before
                app.call("stop")
                app._wait_until_gone()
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


# 等工程就绪，打开其中的 PCB，读出图元
_OPEN = """
let info;
for (let i = 0; i < 120 && !(info && info.data && info.data.length); i++) {
  await eda.dmt_Project.waitForReady(undefined, 10000);
  info = await eda.dmt_Project.getCurrentProjectInfo();
  if (!(info && info.data && info.data.length)) await new Promise(r => setTimeout(r, 250));
}
if (!info) throw new Error('工程没有打开');
const pcb = info.data.map(d => d.pcb || (d.itemType === 'PCB' ? d : null)).filter(Boolean)[0];
if (!pcb) throw new Error('工程里没有 PCB');
const tab = await eda.dmt_EditorControl.openDocument(pcb.uuid);
if (!await eda.dmt_EditorControl.waitForDocumentReady(tab, 60000)) throw new Error('PCB 没有就绪');
const count = {};
for (const [k, p] of Object.entries({COMPONENT: 'Component', PAD: 'Pad', LINE: 'Line', ARC: 'Arc', VIA: 'Via', FILL: 'Fill', REGION: 'Region', POLY: 'Polyline', STRING: 'String'}))
  count[k] = (await eda['pcb_Primitive' + p].getAllPrimitiveId()).length;
const comps = (await eda.pcb_PrimitiveComponent.getAll()).map(c => [c.getState_PrimitiveId(), c.getState_Designator(), c.getState_X(), c.getState_Y(), c.getState_Rotation(), c.getState_Layer()]);
const pads = (await eda.pcb_PrimitivePad.getAll()).map(p => [p.getState_PrimitiveId(), p.getState_PadNumber(), p.getState_X(), p.getState_Y(), p.getState_Net() || '']);
"""
_READ = _OPEN + "return { count, comps, pads };"
_READ_AND_EXPORT = _OPEN + """
const exportGerber = async () => {
  const f = await eda.pcb_ManufactureData.getGerberFile('export');
  if (!f) throw new Error('没有导出 Gerber');
  return new Promise((res, rej) => { const fr = new FileReader(); fr.onload = () => res(String(fr.result).split(',')[1]); fr.onerror = rej; fr.readAsDataURL(f); });
};
const runDrc = async () => (await eda.pcb_Drc.checkDetailed()).violations.map(v => [v.errorType, v.obj1, v.obj1Type, v.obj2 || '', v.obj2Type || '', v.minDistance === undefined ? null : v.minDistance]);
const gerber = await exportGerber(), drc = await runDrc();
const strings = (await eda.pcb_PrimitiveString.getAll()).map(t => t.getState_Text());
const descriptions = (await eda.pcb_PrimitiveComponent.getAll()).map(c => [c.getState_Designator(), (c.getState_OtherProperty() || {}).Description || '']);
let rebuilt = null;
if (hasPlanes) {
  await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
  rebuilt = { drc: await runDrc(), gerber: await exportGerber() };
}
return { count, comps, pads, drc, strings, descriptions, gerber, rebuilt };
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


def read_and_export(client: Client, index: Path, has_planes: bool) -> dict:
    """打开工程，读回图元和文字，跑 DRC，导出制造文件；有内电层时再重建一次，另导出一份。不保存。"""
    return client.run(index, f"const hasPlanes = {json.dumps(has_planes)};" + _READ_AND_EXPORT)


def move_save_reopen(client: Client, index: Path) -> tuple[dict, dict]:
    """把第一个器件移动 MOVE，保存、关闭，在新窗口里重新打开。返回移动前和重开后读到的内容。"""
    return client.run(index, _MOVE_AND_SAVE), client.run(index, _READ)


def unpack(archive: str, folder: Path) -> Path:
    """客户端返回的制造文件压缩包（base64）解到 folder。只取文件名，不理会包里的目录。"""
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(archive))) as z:
        for info in z.infolist():
            if not info.is_dir():
                (folder / PurePosixPath(info.filename).name).write_bytes(z.read(info))
    return folder
