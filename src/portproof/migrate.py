"""完整的流程：迁移一块板，或者核对一个已有的工程。命令行和 MCP 服务都从这里走。"""

from __future__ import annotations

import json
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import certificate, client as eda
from .ir import Board
from .locate import find_fab
from .pcbdoc import read_pcbdoc
from .precheck import FabSet, PrecheckError
from .project import find_project, project_digest, read_record, sha256, write_record
from .verify import Certificate, VerifyError, verify
from .writer import Conversion, convert

Progress = Callable[[str], None]


def _quiet(text: str) -> None:
    pass


@dataclass
class Result:
    folder: Path
    project: Path
    certificate: Certificate
    json: Path
    html: Path
    opened: bool = False

    @property
    def data(self) -> dict:
        return json.loads(self.json.read_text(encoding="utf-8"))


def nearby_fab(source: Path, board: Board, progress: Progress = _quiet) -> FabSet | None:
    """PcbDoc 附近的原厂制造文件，找到什么、为什么没用都说清楚。看样子是这块板子的、却对不上的也返回，由证书提醒用户。"""
    progress("找原厂制造文件")
    found, others = find_fab(source, board)
    if found and found.report.verdict != "fail":
        progress(f"找到原厂制造文件 {found.path}，与 PcbDoc " + ("是同一版本" if found.report.verdict == "pass" else "是同一块板子，但有几处不同"))
        return found
    for path, reason in list(others.items())[:3]:
        progress(f"没有采用 {path}：{reason}")
    progress(("" if others else "附近没有原厂制造文件，") + "改用 PcbDoc 的读取结果作参照")
    return found


def _reference(source: Path, board: Board, fab: Path | None, search: bool, progress: Progress) -> Path | FabSet | None:
    if fab is not None and not fab.exists():
        raise PrecheckError(f"找不到制造文件：{fab}")
    return fab if fab is not None or not search else nearby_fab(source, board, progress)


# ---- 输出目录 ----


def default_folder(source: Path) -> Path:
    return source.resolve().parent / f"{source.stem}-portproof"


def _unchanged(folder: Path) -> list[Path] | None:
    """folder 里本工具写出的东西；工程被改动过，或者不是本工具的结果，返回 None。"""
    try:
        record = next(iter(folder.glob("*.conversion.json")))
        project = record.with_name(record.name.removesuffix(".conversion.json"))
        digest = json.loads(record.read_text(encoding="utf-8")).get("digest")
        if digest is None:  # 0.1 早期的转换记录没有摘要，看证书里的
            digest = json.loads((folder / "certificate.json").read_text(encoding="utf-8"))["project"]["digest"]
        if project_digest(project) != digest:
            return None
    except (StopIteration, OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return [project, record, folder / "certificate.json", folder / "certificate.html", folder / "gerber"]


def output_folder(wanted: Path, client: str | Path | None = None, *, replace_verified: bool = True) -> Path:
    """可以放心写入的输出目录。

    已有的结果没有被改动过、也没有在客户端里开着，才替换；否则另起一个带编号的，绝不冲掉用户改过的工程。
    replace_verified 为假时，已经出过证书的也不替换。
    """
    for number in range(1, 1000):
        folder = wanted if number == 1 else wanted.with_name(f"{wanted.name}-{number}")
        if not folder.exists() or not any(folder.iterdir()):
            return folder
        ours = _unchanged(folder) if replace_verified or not (folder / "certificate.json").exists() else None
        if ours is not None and not any(p.resolve().is_relative_to(folder.resolve()) for p in eda.open_projects(client)):
            for path in ours:  # 只删自己写的，用户另外放进来的文件留着
                shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
            return folder
    raise OSError(f"{wanted} 已经有太多份结果，请另外指定输出目录")


# ---- 流程 ----


def write_project(conversion: Conversion, source: Path, out: Path, client: str | Path | None = None) -> tuple[Path, Path]:
    """只转换、不核对时，把工程写到 out 下，返回 (输出目录, 工程目录)。没核对过的，不能顶替已经核对过的结果。"""
    folder = output_folder(out, client, replace_verified=False)
    project = conversion.write(folder)
    write_record(project, source, conversion.notes.to_list())
    return folder, project


def run(board: Board, source: Path, out: Path, *, fab: Path | FabSet | None, client: str | Path | None = None, show: bool = False,
        progress: Progress = _quiet, stop: threading.Event | None = None) -> Result:
    """转换 board，核对并出证书，写到 out 下。没有客户端时只转换，证书的结论是没有验完。

    全程在临时目录里做，做完才放进 out：不管在哪一步中断，用户的文件夹里都不会出现没有核对过的半成品。
    """
    progress("转换")
    conversion = convert(board)
    notes = conversion.notes.to_list()
    with eda.workspace() as temp:
        staged = Path(temp) / "result"
        draft = conversion.write(staged)
        write_record(draft, source, notes)
        progress("连接嘉立创EDA")
        try:
            with eda.Client(client, stop) as app:
                cert = verify(board, source, draft, fab=fab, client=app, notes=notes, exported=staged / "gerber", progress=progress)
                result = _publish(cert, staged, draft, out, client)
                if show:
                    progress("打开工程")
                    try:
                        app.show(result.project / f"{conversion.name}.eprj3")
                        result.opened = True
                    except eda.ClientError as exc:  # 已经核对完了，窗口打不开不影响结论
                        progress(f"工程没有打开：{exc}")
                return result
        except eda.ClientError as exc:
            progress(f"客户端没法用：{exc}")
            cert = verify(board, source, draft, fab=fab, notes=notes)
            cert.trouble = str(exc)
            for item in cert.checks:
                item.summary = "客户端没法用，没有做"
            return _publish(cert, staged, draft, out, client)


def _publish(cert: Certificate, staged: Path, draft: Path, out: Path, client: str | Path | None) -> Result:
    """写出证书，把做完的结果从临时目录搬到用户的文件夹。"""
    cert.changed = False
    certificate.write(cert, staged)
    folder = output_folder(out, client)
    folder.mkdir(parents=True, exist_ok=True)
    for path in staged.iterdir():
        shutil.move(path, folder / path.name)
    cert.project = folder / draft.name
    return Result(folder, cert.project, cert, folder / "certificate.json", folder / "certificate.html")


def migrate(source: Path, out: Path | None = None, *, fab: Path | None = None, search: bool = True, client: str | Path | None = None, show: bool = False,
            codepage: str | None = None, progress: Progress = _quiet, stop: threading.Event | None = None) -> Result:
    """迁移一块板的全部步骤。没有指定 fab、search 为真时，在 PcbDoc 附近找原厂制造文件。"""
    progress("读取 PcbDoc")
    board = read_pcbdoc(source, codepage=codepage)
    fab = _reference(source, board, fab, search, progress)
    return run(board, source, out or default_folder(source), fab=fab, client=client, show=show, progress=progress, stop=stop)


def check(project: Path, source: Path | None = None, out: Path | None = None, *, fab: Path | None = None, search: bool = True, client: str | Path | None = None,
          codepage: str | None = None, progress: Progress = _quiet, stop: threading.Event | None = None) -> Result:
    """核对一个已有的工程，出证书，写在工程目录旁边。由本工具转换的工程，源文件可以不给。

    没有客户端就没法核对，直接报错：不能用一份“没有验完”盖掉已有的证书。
    """
    project = find_project(project)
    record = read_record(project)
    if source is None:
        if record is None:
            raise VerifyError(f"不知道 {project} 是从哪个 PcbDoc 转换来的，请指定源文件")
        source = Path(record["source"])
        if not source.is_file():
            raise VerifyError(f"源文件 {source} 已经不在原来的位置，请指定它现在的位置")
    progress("读取 PcbDoc")
    board = read_pcbdoc(source, codepage=codepage)
    fab = _reference(source, board, fab, search, progress)
    notes = record["notes"] if record and record.get("sha256") == sha256(source) else None
    out = out or project.resolve().parent
    progress("连接嘉立创EDA")
    with eda.Client(client, stop) as app:
        cert = verify(board, source, project, fab=fab, client=app, notes=notes, converted=record is not None, progress=progress)
    if record and record.get("digest"):
        cert.changed = record["digest"] != project_digest(project)
    data, page = certificate.write(cert, out)
    return Result(out, project, cert, data, page)
