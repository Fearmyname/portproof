"""转换出来的工程文件夹：摘要，以及和它放在一起的转换记录。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import __version__


class VerifyError(RuntimeError):
    """工程不完整，或者不知道它是从哪里来的，没法核对。"""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def project_digest(project: Path) -> str:
    """工程全部文件的摘要，用来确认证书说的是不是手上这一份。"""
    total = hashlib.sha256()
    for path in sorted(p for p in project.rglob("*") if p.is_file()):
        total.update(path.relative_to(project).as_posix().encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return total.hexdigest()


def find_project(path: Path) -> Path:
    """工程目录。也可以给里面的 .eprj3 文件，或者外面那一层结果目录。"""
    folder = path.parent if path.is_file() else path
    if folder.is_dir() and not any(folder.glob("*.eprj3")):
        inside = [p for p in folder.iterdir() if p.is_dir() and any(p.glob("*.eprj3"))]
        if len(inside) == 1:
            return inside[0]
    return folder


def is_result(folder: Path) -> bool:
    """本工具写出的结果目录：里面有转换记录。找板子、找原厂制造文件时要跳过它。"""
    return any(folder.glob("*.conversion.json"))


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


def record_path(project: Path) -> Path:
    return project.with_name(f"{project.name}.conversion.json")


def write_record(project: Path, source: Path, notes: list[dict], schematic: dict | None = None) -> Path:
    """记下源文件是哪个、哪些对象没有照原样迁移，以及工程此刻的摘要。单独核对这个工程、判断它有没有被改动过时要用。

    schematic：原理图取自哪里，{"project": .PrjPcb 或 None, "files": [.SchDoc, …]}。
    """
    path = record_path(project)
    record = {"tool": f"portproof {__version__}", "source": str(source.resolve()), "sha256": sha256(source), "digest": project_digest(project), "notes": notes}
    path.write_text(json.dumps(record | ({"schematic": schematic} if schematic else {}), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def read_record(project: Path) -> dict | None:
    try:
        return json.loads(record_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
