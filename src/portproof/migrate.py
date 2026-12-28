"""完整的流程：迁移一块板，或者核对一个已有的工程。命令行和 MCP 服务都从这里走。"""

from __future__ import annotations

import json
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import certificate, client as eda
from .fill import Filling, fill, look_for
from .ir import Board
from .locate import find_fab, find_schematic, open_schematic
from .parts import Catalogue, Stock, check_parts
from .pcbdoc import read_pcbdoc
from .precheck import FabSet, PrecheckError
from .project import find_project, project_digest, read_record, sha256, write_record
from .schdoc import SchDocError
from .schematic import Design, SchematicError, arrange, open_project
from .schverify import SchematicReport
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


def describe(drawing: SchematicReport) -> str:
    """找到了哪些原理图，一句话。"""
    if drawing.design is None:
        return drawing.trouble
    design = drawing.design
    return f"{len(design.schematic.pages)} 页" + (f"（{design.project.name}）" if design.project else f"（{'、'.join(p.name for p in design.files[:3])}{' 等' if len(design.files) > 3 else ''}）")


def nearby_schematic(source: Path, board: Board, progress: Progress = _quiet) -> SchematicReport:
    """PcbDoc 附近的原理图。没有找到、没有采用的，说明原因，照样迁移 PCB。"""
    progress("找原理图")
    design, others = find_schematic(source, board)
    if design is None:
        reason = "；".join(f"{path.name}：{why}" for path, why in list(others.items())[:3]) or "附近没有找到这块板子的 .SchDoc"
        progress(f"只迁移 PCB。{reason}")
        return SchematicReport(None, f"没有迁移：{reason}")
    found = SchematicReport(design)
    progress(f"找到原理图 {describe(found)}")
    for name in design.schematic.missing[:3]:
        progress(f"原理图里引用的 {name} 没有找到")
    return found


def _drawing(source: Path, board: Board, given: Path | None, search: bool, progress: Progress) -> SchematicReport:
    if given is not None:
        return SchematicReport(open_schematic(given, board))
    return nearby_schematic(source, board, progress) if search else SchematicReport(None, "没有迁移：按要求只转 PCB")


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


def origin(design: Design | None) -> dict | None:
    """写进转换记录的：原理图取自哪里。"""
    return design and {"project": str(design.project.resolve()) if design.project else None, "files": [str(p.resolve()) for p in design.files]}


def convert_all(board: Board, drawing: SchematicReport | None, progress: Progress = _quiet) -> Conversion:
    """转换 PCB 和原理图。原理图出了意外，不能连累 PCB：只转换 PCB，把原因写进证书。"""
    if drawing is None or drawing.design is None:
        return convert(board)
    try:
        return convert(board, schematic=drawing.design)
    except Exception as exc:  # noqa: BLE001
        drawing.design, drawing.trouble = None, f"没有迁移：转换原理图时程序出错（{type(exc).__name__}：{exc}），请到 {certificate.ISSUES} 反馈"
        progress(f"原理图{drawing.trouble}")
        return convert(board)


def write_project(conversion: Conversion, source: Path, out: Path, client: str | Path | None = None, design: Design | None = None) -> tuple[Path, Path]:
    """只转换、不核对时，把工程写到 out 下，返回 (输出目录, 工程目录)。没核对过的，不能顶替已经核对过的结果。"""
    folder = output_folder(out, client, replace_verified=False)
    project = conversion.write(folder)
    write_record(project, source, conversion.notes.to_list(), origin(design))
    return folder, project


_KEEP = 1800  # 秒
_searched: dict = {"since": float("-inf"), "answers": {}, "shapes": {}}  # 在商城里搜过的，留半个小时：助手先找料号、再迁移，同样的词不用搜两遍


def _shop(app: eda.Client, progress: Progress) -> Catalogue:
    if time.monotonic() - _searched["since"] > _KEEP:
        _searched.update(since=time.monotonic(), answers={}, shapes={})
    return Catalogue(app, say=progress, answers=_searched["answers"], shapes=_searched["shapes"])


def _catalogue(app: eda.Client, look_up: bool, progress: Progress) -> Catalogue:
    return _shop(app, progress) if look_up else Catalogue(trouble="按要求不查")


def _drop_wrong_numbers(board: Board, drawing: SchematicReport | None, progress: Progress) -> bool:
    """到嘉立创的元件库里查图上写着的编号。有对不上的返回 True，要重新转换：它们不能写进 BOM。"""
    if drawing is None or drawing.design is None or drawing.catalogue.trouble or not (report := check_parts(board, drawing.design, drawing.catalogue)):
        return False
    wrong = report.to_check().details.get("wrong", 0)
    progress(f"{report.total} 个器件的编号" + (f"没有核对：{report.trouble}" if report.trouble else f"里有 {wrong} 个对不上，不写进 BOM" if wrong else "没有发现对不上的"))
    drawing.design.rejected = report.rejected
    return bool(report.rejected)


def _fill(board: Board, drawing: SchematicReport | None, others: bool, numbers: dict[str, str], progress: Progress) -> bool:
    """补料号。补上了的返回 True，要重新转换。"""
    if drawing is None:
        return False
    if drawing.design is None:
        drawing.filling = Filling(trouble="没有原理图")
    else:
        drawing.filling = fill(board, drawing.design, drawing.catalogue, numbers, others=others)
        drawing.design.filled = drawing.filling.numbers
    count = lambda needs: sum(len(n.designators) for n in needs)
    left = count(drawing.filling.left)
    progress(f"料号没有补：{drawing.filling.trouble}" if drawing.filling.trouble else f"补上了 {count(drawing.filling.filled)} 个器件的编号" + (f"，还有 {left} 个没有补上" if left else ""))
    return bool(drawing.filling.filled)


def run(board: Board, source: Path, out: Path, *, fab: Path | FabSet | None, drawing: SchematicReport | None = None, client: str | Path | None = None, show: bool = False,
        look_up: bool = True, fill_parts: bool = False, numbers: dict[str, str] | None = None, progress: Progress = _quiet, stop: threading.Event | None = None) -> Result:
    """转换 board，核对并出证书，写到 out 下。没有客户端时只转换，证书的结论是没有验完。

    全程在临时目录里做，做完才放进 out：不管在哪一步中断，用户的文件夹里都不会出现没有核对过的半成品。
    look_up：把图上写着的立创商城编号发到嘉立创的元件库里核对。fill_parts：给没有编号的器件找编号，要发型号、值和尺寸，见 fill.py。numbers：挑好的编号，位号 → 编号。
    """
    with eda.workspace() as temp:
        def draw_up(name: str) -> tuple[Conversion, list[dict], Path, Path]:
            conversion, folder = convert_all(board, drawing, progress), Path(temp) / name
            written = conversion.write(folder)
            write_record(written, source, conversion.notes.to_list(), origin(drawing and drawing.design))
            return conversion, conversion.notes.to_list(), folder, written

        progress("转换")
        conversion, notes, staged, draft = draw_up("result")
        progress("连接嘉立创EDA")
        try:
            with eda.Client(client, stop) as app:
                if drawing:
                    drawing.catalogue = _catalogue(app, look_up or fill_parts or bool(numbers), progress)
                again = _drop_wrong_numbers(board, drawing, progress)
                if fill_parts or numbers:
                    again |= _fill(board, drawing, fill_parts, numbers or {}, progress)
                if again:
                    conversion, notes, staged, draft = draw_up("again")
                cert = verify(board, source, draft, fab=fab, client=app, notes=notes, exported=staged / "gerber", schematic=drawing, progress=progress)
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
            cert = verify(board, source, draft, fab=fab, notes=notes, schematic=drawing)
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


def migrate(source: Path, out: Path | None = None, *, fab: Path | None = None, search: bool = True, schematic: Path | None = None, search_schematic: bool = True, look_up: bool = True,
            fill_parts: bool = False, numbers: dict[str, str] | None = None, client: str | Path | None = None, show: bool = False, codepage: str | None = None, progress: Progress = _quiet, stop: threading.Event | None = None) -> Result:
    """迁移一块板的全部步骤。没有指定 fab、search 为真时，在 PcbDoc 附近找原厂制造文件；原理图也一样。"""
    progress("读取 PcbDoc")
    board = read_pcbdoc(source, codepage=codepage)
    drawing = _drawing(source, board, schematic, search_schematic, progress)
    fab = _reference(source, board, fab, search, progress)
    return run(board, source, out or default_folder(source), fab=fab, drawing=drawing, client=client, show=show, look_up=look_up, fill_parts=fill_parts, numbers=numbers, progress=progress, stop=stop)


def find_parts(source: Path, words: str = "", designator: str = "", *, schematic: Path | None = None, client: str | Path | None = None, codepage: str | None = None,
               progress: Progress = _quiet, stop: threading.Event | None = None) -> Filling | list[tuple[Stock, str, str]]:
    """只找料号，不转换。不给 words：照规则把能定的都找出来，说明定不了的；给了 words：按词搜，逐个和 designator 那个器件对照，见 fill.look_for。"""
    progress("读取 PcbDoc")
    board = read_pcbdoc(source, codepage=codepage)
    drawing = _drawing(source, board, schematic, True, progress)
    if drawing.design is None:
        raise SchematicError(f"料号要照着原理图找。{drawing.trouble.removeprefix('没有迁移：')}")
    progress("连接嘉立创EDA")
    with eda.Client(client, stop) as app:
        catalogue = _shop(app, progress)
        if report := check_parts(board, drawing.design, catalogue):  # 写错的编号也要重新找
            drawing.design.rejected = report.rejected
        found = look_for(board, drawing.design, catalogue, words, designator) if words else fill(board, drawing.design, catalogue)
    if catalogue.trouble:
        raise eda.ClientError(catalogue.trouble)
    return found


def _recorded(record: dict | None, project: Path, board: Board) -> SchematicReport | None:
    """核对已有的工程时，原来的原理图。转换记录里写着取自哪里。"""
    if not any((project / "sch").rglob("*.esch2")):
        return None
    origin = (record or {}).get("schematic")
    if not origin:
        return SchematicReport(None, "没有核对：工程里有原理图，但不知道它是从哪里来的，用 --schematic 指定原来的")
    try:
        found = origin["project"] and Path(origin["project"])
        return SchematicReport(Design.of(open_project(found) if found else arrange([Path(p) for p in origin["files"]]), board, found or None))
    except (SchDocError, SchematicError, OSError) as exc:
        return SchematicReport(None, f"没有核对：原来的原理图读不了（{exc}）")


def check(project: Path, source: Path | None = None, out: Path | None = None, *, fab: Path | None = None, search: bool = True, schematic: Path | None = None, look_up: bool = True,
          client: str | Path | None = None, codepage: str | None = None, progress: Progress = _quiet, stop: threading.Event | None = None) -> Result:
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
    drawing = SchematicReport(open_schematic(schematic, board)) if schematic is not None else _recorded(record, project, board)
    out = out or project.resolve().parent
    progress("连接嘉立创EDA")
    with eda.Client(client, stop) as app:
        if drawing:
            drawing.catalogue = _catalogue(app, look_up, progress)
        cert = verify(board, source, project, fab=fab, client=app, notes=notes, converted=record is not None, schematic=drawing, progress=progress)
    if record and record.get("digest"):
        cert.changed = record["digest"] != project_digest(project)
    data, page = certificate.write(cert, out)
    return Result(out, project, cert, data, page)
