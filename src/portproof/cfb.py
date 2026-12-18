"""只读的 CFB 复合文档解析器（Compound File Binary，又称 OLE2 结构化存储）。

Altium Designer 的二进制 .PcbDoc、.SchDoc、.PcbLib 都装在 CFB 容器里。本模块只用标准库，
按微软公开的 [MS-CFB] 规范实现读取：文件头、DIFAT、扇区分配表（FAT）、目录树和迷你流。

输入文件按不可信处理：每条扇区链都检查越界和成环，流长度不能超过文件本身，
结构损坏时抛出 CFBError，不会死循环，也不会按伪造的长度分配超大内存。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from os import PathLike
from typing import NamedTuple, Sequence

__all__ = ["CFBError", "CompoundFile", "Entry", "STORAGE", "STREAM"]

SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")

ENDOFCHAIN = 0xFFFFFFFE  # 扇区链结束
FREESECT = 0xFFFFFFFF  # 空闲扇区
NOSTREAM = 0xFFFFFFFF  # 目录树里的空指针

STORAGE = 1
STREAM = 2
ROOT = 5

_DIRENT_SIZE = 128
_MINI_SECTOR_SIZE = 64


class CFBError(ValueError):
    """不是 CFB 文件，或者文件结构已经损坏。"""


@dataclass(frozen=True)
class Entry:
    """目录树中的一项。path 以 "/" 分隔，例如 "Pads6/Data"。"""

    path: str
    kind: int
    start: int
    size: int

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


class _Dirent(NamedTuple):
    name: str
    kind: int
    left: int
    right: int
    child: int
    start: int
    size: int


class CompoundFile:
    """载入内存的 CFB 文件。路径不区分大小写，例如 ``cf.read("Board6/Data")``。"""

    def __init__(self, data: bytes) -> None:
        if len(data) < 512 or data[:8] != SIGNATURE:
            raise CFBError("不是 CFB 复合文档：文件头不是 D0 CF 11 E0 A1 B1 1A E1")
        self._data = data
        major, byte_order, sector_shift, mini_shift = struct.unpack_from("<4H", data, 0x1A)
        if byte_order != 0xFFFE:
            raise CFBError(f"字节序标记应为 0xFFFE，实际是 {byte_order:#06x}")
        if (major, sector_shift) not in ((3, 9), (4, 12)):
            raise CFBError(f"不支持的 CFB 版本：主版本 {major}，扇区位移 {sector_shift}")
        if mini_shift != 6:
            raise CFBError(f"迷你扇区位移应为 6，实际是 {mini_shift}")
        self.version = major
        self.sector_size = 1 << sector_shift
        (n_fat, first_dir, _txn, cutoff, first_minifat, _n_minifat, first_difat, _n_difat) = (
            struct.unpack_from("<8I", data, 0x2C)
        )
        if cutoff == 0:
            raise CFBError("迷你流阈值为 0")
        self.mini_cutoff = cutoff
        # 文件头占第一个扇区大小的位置，之后才是 0 号扇区。
        self._n_sectors = max(0, -(-(len(data) - self.sector_size) // self.sector_size))

        self._fat = self._load_fat(n_fat, first_difat)
        self._dirents = self._load_directory(first_dir)
        root = self._dirents[0]
        if root.kind != ROOT:
            raise CFBError("第一个目录项不是根目录")
        self._entries = self._build_tree()
        self._mini_stream = self._read_regular(root.start, root.size) if root.size else b""
        self._minifat = self._load_table(first_minifat)

    @classmethod
    def open(cls, path: str | PathLike[str]) -> "CompoundFile":
        with open(path, "rb") as fh:
            return cls(fh.read())

    # ---- 查询 ----

    def entries(self) -> list[Entry]:
        """全部存储区和流，按路径排序。"""
        return sorted(self._entries.values(), key=lambda e: e.path)

    def storages(self) -> list[str]:
        """顶层存储区名称，按名称排序。"""
        return sorted(e.path for e in self._entries.values() if e.kind == STORAGE and "/" not in e.path)

    def exists(self, path: str) -> bool:
        return path.upper() in self._entries

    def read(self, path: str) -> bytes:
        """读取一个流的全部内容；路径不存在时抛出 KeyError。"""
        entry = self._entries.get(path.upper())
        if entry is None:
            raise KeyError(path)
        if entry.kind != STREAM:
            raise CFBError(f"{entry.path} 是存储区，不是流")
        if entry.size < self.mini_cutoff:
            return self._read_mini(entry.start, entry.size)
        return self._read_regular(entry.start, entry.size)

    def get(self, path: str, default: bytes | None = None) -> bytes | None:
        """读取一个流；不存在时返回 default。"""
        try:
            return self.read(path)
        except KeyError:
            return default

    # ---- 内部实现 ----

    def _sector(self, sid: int) -> bytes:
        if sid >= self._n_sectors:
            raise CFBError(f"扇区号 {sid:#x} 超出文件范围（共 {self._n_sectors} 个扇区）")
        start = (sid + 1) * self.sector_size
        return self._data[start : start + self.sector_size]

    def _full_sector(self, sid: int) -> bytes:
        return self._sector(sid).ljust(self.sector_size, b"\0")

    def _chain(self, start: int, table: Sequence[int]) -> list[int]:
        chain: list[int] = []
        sid = start
        while sid != ENDOFCHAIN:
            if sid >= len(table):
                raise CFBError(f"扇区链指向不存在的扇区 {sid:#x}")
            if len(chain) >= len(table):
                raise CFBError("扇区链成环")
            chain.append(sid)
            sid = table[sid]
        return chain

    def _load_fat(self, n_fat: int, first_difat: int) -> tuple[int, ...]:
        if n_fat == 0 or n_fat > self._n_sectors:
            raise CFBError(f"FAT 扇区数 {n_fat} 与文件大小不符")
        ids = list(struct.unpack_from("<109I", self._data, 0x4C))
        per_sector = self.sector_size // 4
        sid, hops = first_difat, 0
        while len(ids) < n_fat and sid not in (ENDOFCHAIN, FREESECT):
            hops += 1
            if hops > self._n_sectors:
                raise CFBError("DIFAT 链成环")
            values = struct.unpack(f"<{per_sector}I", self._full_sector(sid))
            ids.extend(values[:-1])
            sid = values[-1]
        ids = ids[:n_fat]
        if len(ids) < n_fat or any(s >= self._n_sectors for s in ids):
            raise CFBError("FAT 扇区列表损坏")
        raw = b"".join(self._full_sector(s) for s in ids)
        return struct.unpack(f"<{len(raw) // 4}I", raw)

    def _load_table(self, first: int) -> tuple[int, ...]:
        if first in (ENDOFCHAIN, FREESECT):
            return ()
        raw = b"".join(self._full_sector(s) for s in self._chain(first, self._fat))
        return struct.unpack(f"<{len(raw) // 4}I", raw)

    def _load_directory(self, first_dir: int) -> list[_Dirent]:
        raw = b"".join(self._full_sector(s) for s in self._chain(first_dir, self._fat))
        if not raw:
            raise CFBError("目录为空")
        dirents = []
        for off in range(0, len(raw) - _DIRENT_SIZE + 1, _DIRENT_SIZE):
            name_len, kind = struct.unpack_from("<HB", raw, off + 0x40)
            left, right, child = struct.unpack_from("<3I", raw, off + 0x44)
            (start,) = struct.unpack_from("<I", raw, off + 0x74)
            (size,) = struct.unpack_from("<Q", raw, off + 0x78)
            if self.version == 3:
                size &= 0xFFFFFFFF  # v3 只用低 32 位，高位可能是垃圾
            name_bytes = min(max(name_len - 2, 0), 62)
            name = raw[off : off + name_bytes].decode("utf-16-le", "replace")
            dirents.append(_Dirent(name, kind, left, right, child, start, size))
        return dirents

    def _build_tree(self) -> dict[str, Entry]:
        entries: dict[str, Entry] = {}
        visited = {0}
        stack = [(self._dirents[0].child, "")]
        while stack:
            index, prefix = stack.pop()
            if index == NOSTREAM:
                continue
            if index >= len(self._dirents) or index in visited:
                raise CFBError("目录树损坏：节点越界或成环")
            visited.add(index)
            d = self._dirents[index]
            if d.kind not in (STORAGE, STREAM) or not d.name or "/" in d.name:
                raise CFBError(f"目录项 {index} 非法")
            path = prefix + d.name
            key = path.upper()
            if key in entries:
                raise CFBError(f"目录树里有重名项：{path}")
            entries[key] = Entry(path, d.kind, d.start, d.size)
            stack.append((d.left, prefix))
            stack.append((d.right, prefix))
            if d.kind == STORAGE:
                stack.append((d.child, path + "/"))
        return entries

    def _read_regular(self, start: int, size: int) -> bytes:
        if size == 0:
            return b""
        if size > len(self._data):
            raise CFBError(f"流长度 {size} 超过文件大小")
        chain = self._chain(start, self._fat)
        need = -(-size // self.sector_size)
        if len(chain) < need:
            raise CFBError("流被截断：扇区链短于声明长度")
        data = b"".join(self._sector(s) for s in chain[:need])
        if len(data) < size:
            raise CFBError("流被截断：文件提前结束")
        return data[:size]

    def _read_mini(self, start: int, size: int) -> bytes:
        if size == 0:
            return b""
        chain = self._chain(start, self._minifat)
        need = -(-size // _MINI_SECTOR_SIZE)
        if len(chain) < need:
            raise CFBError("迷你流被截断：扇区链短于声明长度")
        parts = []
        for sid in chain[:need]:
            off = sid * _MINI_SECTOR_SIZE
            if off >= len(self._mini_stream):
                raise CFBError(f"迷你扇区 {sid} 超出迷你流范围")
            parts.append(self._mini_stream[off : off + _MINI_SECTOR_SIZE])
        data = b"".join(parts)
        if len(data) < size:
            raise CFBError("迷你流被截断")
        return data[:size]
