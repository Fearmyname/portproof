"""一条命令完成迁移：找到原厂制造文件，转换，在客户端里核对，出证书。"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import certificate, client as eda
from .excellon import ExcellonError
from .gerber import GerberError
from .ir import Board
from .precheck import PrecheckError, load_sources, precheck
from .project import project_digest, write_record
from .verify import Certificate, verify
from .writer import convert

_GERBER_NAME = re.compile(r"\.(gtl|gbl|gbr|ger)$", re.IGNORECASE)
_FAB_FOLDER = re.compile(r"gerber|fab|output|cam|制造|生产|光绘|打样", re.IGNORECASE)
_MAX_FILES = 5000  # 找制造文件时最多看这么多个文件，免得把整个硬盘翻一遍
_MAX_CANDIDATES = 8


def _walk(root: Path, depth: int, budget: list[int]):
    """root 下的文件，最多往里 depth 层，总数受 budget 限制。不跟随链接，跳过隐藏目录。"""
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return
    for entry in entries:
        if budget[0] <= 0 or entry.name.startswith(".") or entry.is_symlink():
            continue
        if entry.is_dir():
            if depth > 0:
                yield from _walk(entry, depth - 1, budget)
        else:
            budget[0] -= 1
            yield entry


def find_fab(pcbdoc: Path, board: Board) -> tuple[Path | None, list[Path]]:
    """在 PcbDoc 附近找原厂制造文件：同一目录往里 3 层，再看上一级里名字像制造输出的文件夹。

    返回 (与 PcbDoc 对得上的一套, 看过但对不上的)。对不上的可能是别的板子或别的版本，不拿来作参照。
    """
    budget, found = [_MAX_FILES], []
    near = list(_walk(pcbdoc.parent, 3, budget))
    try:
        siblings = [d for d in pcbdoc.parent.parent.iterdir() if d.is_dir() and d != pcbdoc.parent and _FAB_FOLDER.search(d.name)]
    except OSError:
        siblings = []
    for path in near + [f for d in sorted(siblings) for f in _walk(d, 2, budget)]:
        place = path if path.suffix.lower() == ".zip" else path.parent if _GERBER_NAME.search(path.name) else None
        if place is None:
            continue
        options = [place] if place == pcbdoc.parent or place.suffix.lower() == ".zip" else [place, place.parent]  # 钻孔文件常在旁边的文件夹里
        found += [p for p in options if p not in found and p not in (pcbdoc.parent.parent, *pcbdoc.parent.parents)]
    best, others = None, []
    for path in found[:_MAX_CANDIDATES]:
        try:
            sources = load_sources(path)
            if sources.top is None or sources.bottom is None:
                continue
            report = precheck(board, sources)
        except (PrecheckError, GerberError, ExcellonError, OSError):
            continue
        score = (bool(sources.drills), len(sources.masks))
        if report.verdict != "pass":
            others.append(path)
        elif best is None or score > best[0]:
            best = (score, path)
    return (best[1] if best else None), others


def output_folder(wanted: Path) -> Path:
    """可以放心写入的输出目录。已有的结果没有被改动过才覆盖，否则另起一个带编号的，绝不冲掉用户改过的工程。"""
    for number in range(1, 1000):
        folder = wanted if number == 1 else wanted.with_name(f"{wanted.name}-{number}")
        if not folder.exists() or not any(folder.iterdir()):
            return folder
        try:
            data = json.loads((folder / "certificate.json").read_text(encoding="utf-8"))
            if data["schema"].startswith("portproof/certificate/") and project_digest(folder / data["project"]["name"]) == data["project"]["digest"]:
                shutil.rmtree(folder)
                return folder
        except (OSError, ValueError, KeyError, TypeError):
            continue
    raise OSError(f"{wanted} 已经有太多份结果，请用 -o 另外指定输出目录")


@dataclass
class Result:
    folder: Path
    project: Path
    certificate: Certificate
    json: Path
    html: Path
    opened: bool = False


def run(board: Board, source: Path, out: Path, *, fab: Path | None, client: str | Path | None = None, show: bool = False,
        progress: Callable[[str], None] = lambda text: None) -> Result:
    """转换 board，写到 out 下，核对并出证书。没有客户端时只转换，证书的结论是没有验完。"""
    folder = output_folder(out)
    progress("转换")
    conversion = convert(board)
    project = conversion.write(folder)
    notes = conversion.notes.to_list()
    write_record(project, source, notes)
    try:
        with eda.Client(client) as app:
            cert = verify(board, source, project, fab=fab, client=app, notes=notes, exported=folder / "gerber", progress=progress)
            data, page = certificate.write(cert, folder)
            result = Result(folder, project, cert, data, page)
            if show:
                progress("打开工程")
                app.show(project / f"{conversion.name}.eprj3")
                result.opened = True
            return result
    except eda.ClientError as exc:
        progress(f"客户端没法用：{exc}")
        cert = verify(board, source, project, fab=fab, notes=notes)
        for check in cert.checks:
            check.summary = f"没有做：{exc}"
        data, page = certificate.write(cert, folder)
        return Result(folder, project, cert, data, page)
