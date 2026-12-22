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
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath

MOVE = 100  # mil：保存重开检查里把器件移动多远


class ClientError(RuntimeError):
    """找不到客户端，或者命令执行失败。"""


def _candidates() -> list[Path]:
    """各系统上的默认安装位置。macOS 的核对过；Windows 的取自官方 CLI 文档，没有实际试过。"""
    if sys.platform == "darwin":
        return sorted(Path("/Applications").glob("*EDA*.app/Contents/MacOS/LCEDA-Pro"))
    roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    folders = [Path(r) for r in roots if r] + [Path(r) / "Programs" for r in roots if r] + [Path("/opt")]
    return [f / name / f"{name}{suffix}" for f in folders for name in ("lceda-pro", "easyeda-pro") for suffix in (".exe", "")]


def find_client(given: str | Path | None = None) -> Path:
    """可执行文件：先看参数，再看环境变量 LCEDA_PRO、PATH，最后是默认安装位置。"""
    for path in (given, os.environ.get("LCEDA_PRO"), shutil.which("lceda-pro"), shutil.which("easyeda-pro"), *_candidates()):
        if path and Path(path).is_file():
            return Path(path)
    raise ClientError("找不到嘉立创EDA 专业版。请先安装 4.1.70 及以上版本；装在别处的，用 --client 或环境变量 LCEDA_PRO 指定可执行文件")


class Client:
    """with Client(...) as client: 进入时确保客户端在运行，退出时恢复原状。"""

    def __init__(self, executable: str | Path | None = None) -> None:
        self.executable = find_client(executable)
        self.version = ""
        self._started: str | None = None  # 由我们启动时，那个隐藏窗口的会话编号
        self._keep = False

    def call(self, *args: str, timeout: float = 150) -> dict:
        try:
            done = subprocess.run([str(self.executable), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise ClientError(f"客户端没有在 {timeout:.0f} 秒内完成：{' '.join(args[:2])}") from exc
        try:
            reply = json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            raise ClientError(f"客户端的回答看不懂：{' '.join(args[:2])}：{(done.stdout + done.stderr).strip()[:300]}") from exc
        if not reply.get("ok"):
            raise ClientError(f"客户端报错：{' '.join(args[:2])}：{json.dumps(reply.get('error'), ensure_ascii=False)[:400]}")
        return reply["value"]

    def __enter__(self) -> "Client":
        doctor = self.call("doctor")
        if not doctor.get("connected"):
            for attempt in range(4):  # 刚退出的客户端要过一会儿才退完，这时启动会失败
                try:
                    self._started = self.call("open", "--headless", "true")["sessionId"]
                    break
                except ClientError:
                    if attempt == 3:
                        raise
                    time.sleep(5)
            doctor = self.call("doctor")
            if not doctor.get("connected"):
                raise ClientError("嘉立创EDA 专业版没有启动成功，请手动打开它再试")
        self.version = doctor.get("bridgeVersion") or ""
        return self

    def __exit__(self, *exc) -> None:
        if self._started is None:
            return
        try:
            self.call("session", "close", "--session", self._started, "--destroy")
            if not self._keep and not any(s.get("status") == "alive" for s in self.sessions()):
                self.call("stop")
        except ClientError:
            pass  # 收尾失败不影响结果

    def sessions(self) -> list[dict]:
        value = self.call("session", "list")
        return value if isinstance(value, list) else value.get("sessions", [])

    def validate(self, pcb: Path) -> dict:
        """format validate 的统计：{"error": n, "warning": n}。"""
        return self.call("format", "validate", "--file", str(pcb.resolve()))["summary"]

    def run(self, index: Path, source: str) -> dict:
        """在新的隐藏窗口里打开工程，执行一段脚本，然后关掉这个窗口。"""
        session = self.call("open", "--path", str(index.resolve()), "--headless", "true")["sessionId"]
        with tempfile.TemporaryDirectory(prefix="portproof-", ignore_cleanup_errors=True) as folder:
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
