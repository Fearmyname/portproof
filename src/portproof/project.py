"""转换出来的工程文件夹：摘要，以及和它放在一起的转换记录。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import __version__


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def project_digest(project: Path) -> str:
    """工程全部文件的摘要，用来确认证书说的是不是手上这一份。"""
    total = hashlib.sha256()
    for path in sorted(p for p in project.rglob("*") if p.is_file()):
        total.update(path.relative_to(project).as_posix().encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return total.hexdigest()


def record_path(project: Path) -> Path:
    return project.with_name(f"{project.name}.conversion.json")


def write_record(project: Path, source: Path, notes: list[dict]) -> Path:
    """记下源文件是哪个、哪些对象没有照原样迁移。verify 单独核对这个工程时要用。"""
    path = record_path(project)
    path.write_text(json.dumps({"tool": f"portproof {__version__}", "source": str(source.resolve()), "sha256": sha256(source), "notes": notes}, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def read_record(project: Path) -> dict | None:
    try:
        return json.loads(record_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
