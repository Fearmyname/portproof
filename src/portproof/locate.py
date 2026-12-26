"""找文件：用户说的是哪块板，它的原理图和原厂制造文件在哪里。"""

from __future__ import annotations

import contextlib
import re
from datetime import datetime
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .cfb import CFBError
from .excellon import ExcellonError
from .gerber import GerberError
from .ir import Board
from .precheck import FabSet, PrecheckError, load_sources, precheck
from .project import is_result
from .schdoc import SchDocError
from .schematic import Design, SchematicError, arrange, listed_boards, open_project, related

_GERBER_NAME = re.compile(r"\.(gtl|gbl|gbr|ger)$", re.IGNORECASE)
_FAB_FOLDER = re.compile(r"gerber|fab|output|cam|制造|生产|光绘|打样", re.IGNORECASE)
_MAX_FILES = 5000  # 找文件时最多看这么多个，免得把整个硬盘翻一遍
_MAX_CANDIDATES = 8


class LocateError(ValueError):
    """不知道用户说的是哪块板。说明里列出找到的，用户或 AI 助手看了就能指定。"""


def walk(root: Path, depth: int, budget: list[int]):
    """root 下的文件，最多往里 depth 层，总数受 budget 限制。不跟随链接，跳过隐藏目录和本工具以前的输出。"""
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return
    for entry in entries:
        if budget[0] <= 0 or entry.name.startswith(".") or entry.is_symlink():
            continue
        if entry.is_dir():
            if depth > 0 and not is_result(entry):
                yield from walk(entry, depth - 1, budget)
        else:
            budget[0] -= 1
            yield entry


# ---- 哪块板 ----


def as_path(text: str | Path) -> Path:
    """用户或 AI 助手写的路径：去掉外面的引号，认识 ~ 和 file:// 链接。"""
    cleaned = str(text).strip().strip("\"'“”‘’").strip()
    if cleaned.lower().startswith("file:"):
        cleaned = url2pathname(urlsplit(cleaned).path)
    return Path(cleaned).expanduser()


def boards_in(folder: Path) -> list[Path]:
    return [p for p in walk(folder, 3, [_MAX_FILES]) if p.suffix.lower() == ".pcbdoc"]


def _boards_of_project(project: Path) -> list[Path]:
    """Altium 工程文件（.PrjPcb，INI 格式）里登记的 PcbDoc。旧版本用本地代码页保存。"""
    data = project.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gbk", errors="replace")
    listed = [project.parent.joinpath(*PureWindowsPath(m[1].strip()).parts) for m in re.finditer(r"^DocumentPath=(.+\.PcbDoc)\s*$", text, re.IGNORECASE | re.MULTILINE)]
    return [p for p in listed if p.is_file()] or boards_in(project.parent)


def listed(boards: list[Path], root: Path) -> str:
    """每个文件一行：名字、大小、修改日期。"""
    lines = []
    for p in boards[:12]:
        info = p.stat()
        name = p.relative_to(root) if p.is_relative_to(root) else p
        lines.append(f"\n  {name}（{info.st_size / 1024:.0f} KB，{datetime.fromtimestamp(info.st_mtime):%Y-%m-%d} 修改）")
    return "".join(lines) + (f"\n  …共 {len(boards)} 个" if len(boards) > 12 else "")


def belonging(path: Path) -> tuple[list[Path], Path]:
    """文件夹或 .PrjPcb 里的板子，和列出来时的起点。别的文件没有。"""
    if path.is_dir():
        return boards_in(path), path
    if path.suffix.lower() == ".prjpcb" and path.is_file():
        return _boards_of_project(path), path.parent
    return [], path.parent


def locate(target: str | Path) -> Path:
    """用户说的板子对应哪个 PcbDoc 文件。

    可以给 .PcbDoc，也可以给 .PrjPcb 或放着它们的文件夹，里面只有一块板就用它。
    """
    path = as_path(target)
    boards, root = belonging(path)
    if path.is_file() and path.suffix.lower() != ".prjpcb":
        if path.suffix.lower() == ".schdoc":
            raise LocateError(f"{path.name} 是原理图。请给这块板的 .PcbDoc 文件，放在旁边的原理图会一起迁移")
        return path
    if not path.exists():
        near = boards_in(path.parent) if path.parent.is_dir() and path.parent != path else []
        relative = "" if path.is_absolute() else f"（相对路径，当前目录是 {Path.cwd()}；请改用完整路径）"
        raise LocateError(f"找不到 {path}{relative}" + (f"。{path.parent} 里有这些 PcbDoc：{listed(near, path.parent)}" if near else ""))
    if len(boards) == 1:
        return boards[0]
    if not boards:
        raise LocateError(f"{path} 里没有 .PcbDoc 文件")
    raise LocateError(f"{path} 里有 {len(boards)} 个 PcbDoc，请指定一个：{listed(boards, root)}")


# ---- 原理图 ----

_SCH_FOLDER = re.compile(r"sch|原理图|电路图", re.IGNORECASE)
_MAX_SHEETS = 80  # 旁边散放的 .SchDoc 最多看这么多个，离得近的先看


def open_schematic(path: Path, board: Board) -> Design:
    """用户指定的原理图：.PrjPcb、.SchDoc，或者放着 .SchDoc 的文件夹。对不上的报错。"""
    path = as_path(path)
    if path.is_dir():
        projects = [p for p in walk(path, 3, [_MAX_FILES]) if p.suffix.lower() == ".prjpcb"]
        sheets = [p for p in walk(path, 3, [_MAX_FILES]) if p.suffix.lower() == ".schdoc"]
        design = Design.of(open_project(projects[0]), board, projects[0]) if len(projects) == 1 else Design.of(arrange(related(sheets, board) or sheets), board)
    elif path.suffix.lower() == ".prjpcb":
        design = Design.of(open_project(path), board, path)
    elif path.is_file():
        design = Design.of(arrange([path]), board)
    else:
        raise LocateError(f"找不到原理图 {path}")
    if not design.fits(board):
        raise SchematicError(f"{path.name} 与 {Path(board.path).name} 对不上：板上的 {len(board.components)} 个器件，图上只找到 {len(set(design.match.component.values()))} 个")
    return design


def find_schematic(pcbdoc: Path, board: Board) -> tuple[Design | None, dict[Path, str]]:
    """这块板子的原理图，以及看过但没有采用的和原因。

    先看登记着这个 PcbDoc 的工程（.PrjPcb），再看旁边散放的 .SchDoc。图上的器件和 PcbDoc 里记的编号对得上才算，
    文件夹里放着几块板子，也不会拿错。
    """
    near, others = list(walk(pcbdoc.parent, 3, [_MAX_FILES])), {}
    above = [p for folder in list(pcbdoc.parent.parents)[:2] for p in walk(folder, 0, [_MAX_FILES])]
    projects = [p for p in near + above if p.suffix.lower() == ".prjpcb"]
    projects.sort(key=lambda p: pcbdoc.name.lower() not in listed_boards(p))
    for project in projects[:_MAX_CANDIDATES]:
        try:
            design = Design.of(open_project(project), board, project)
        except (SchDocError, SchematicError, CFBError, OSError) as exc:
            others[project] = str(exc)
            continue
        if design.fits(board):
            return design, others
        others[project] = "里面的原理图与这块板子对不上"
    sheets = [p for p in near if p.suffix.lower() == ".schdoc"]
    if not sheets:
        with contextlib.suppress(OSError):
            for folder in sorted(d for d in pcbdoc.parent.parent.iterdir() if d.is_dir() and d != pcbdoc.parent and _SCH_FOLDER.search(d.name) and not is_result(d)):
                sheets += [p for p in walk(folder, 2, [_MAX_FILES]) if p.suffix.lower() == ".schdoc"]
    if sheets and not any(p in others for p in projects):
        try:
            chosen = related(sorted(sheets, key=lambda p: len(p.parts))[:_MAX_SHEETS], board)
            if chosen and (design := Design.of(arrange(chosen), board)).fits(board):
                return design, others
            others[sheets[0].parent] = "里面的原理图与这块板子对不上"
        except (SchDocError, SchematicError, CFBError, OSError) as exc:
            others[sheets[0].parent] = str(exc)
    return None, others


# ---- 原厂制造文件 ----


def find_fab(pcbdoc: Path, board: Board) -> tuple[FabSet | None, dict[Path, str]]:
    """在 PcbDoc 附近找原厂制造文件：同一目录往里 3 层，再看上一级里名字像制造输出的文件夹。

    返回 (与 PcbDoc 对得上的一套, 看过但没有采用的和原因)。完全对得上的优先，其次是只有几处不同的。
    都没有时，给出看样子是这块板子的、却对不上的那一套：不能拿来作参照，但证书要因此提醒用户，不能当作没有看见。
    """
    from .artwork import Source

    budget, found = [_MAX_FILES], []
    near = list(walk(pcbdoc.parent, 3, budget))
    try:
        siblings = [d for d in pcbdoc.parent.parent.iterdir() if d.is_dir() and d != pcbdoc.parent and _FAB_FOLDER.search(d.name) and not is_result(d)]
    except OSError:
        siblings = []
    for path in near + [f for d in sorted(siblings) for f in walk(d, 2, budget)]:
        place = path if path.suffix.lower() == ".zip" else path.parent if _GERBER_NAME.search(path.name) else None
        if place is None:
            continue
        options = [place] if place == pcbdoc.parent or place.suffix.lower() == ".zip" else [place, place.parent]  # 钻孔文件常在旁边的文件夹里
        found += [p for p in options if p not in found and p not in (pcbdoc.parent.parent, *pcbdoc.parent.parents)]
    best, suspect, others = None, None, {}
    def refuse(path: Path, reason: str) -> None:
        if not any(o.is_relative_to(path) for o in others):  # 里层的文件夹已经说过，外层就不再重复
            others[path] = reason

    source = None
    for path in found[:_MAX_CANDIDATES]:
        if best and all(best[0][:2]) and best[1].path.is_relative_to(path):
            continue  # 里层的已经完全对得上，也有钻孔文件，外层不用再算一遍
        try:
            sources = load_sources(path, pcbdoc.stem)
            if sources.top is None or sources.bottom is None:
                continue
            if sources.from_easyeda:
                refuse(path, "是嘉立创EDA 导出的，不是原厂文件")
                continue
            source = source or Source(board)
            report = precheck(board, sources, source)
        except (PrecheckError, GerberError, ExcellonError, OSError):
            continue
        score = (report.verdict == "pass", bool(sources.drills), len(sources.masks))
        if report.verdict not in ("pass", "close"):
            refuse(path, "与从 PcbDoc 读出来的对不上")
            if suspect is None and report.related:
                suspect = FabSet(path, sources, report, source)
        elif best is None or score > best[0]:
            best = (score, FabSet(path, sources, report, source))
    return (best[1] if best else suspect), others
