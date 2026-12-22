"""读取 Altium Designer 二进制 PcbDoc，输出中间表示（见 ir.py）。

PcbDoc 是一个 CFB 复合文档。每类对象一个顶层存储区，比如 Pads6、Tracks6，里面有两个流：
  Header  u32，记录条数
  Data    记录依次排列，分帧方式有三种：
    属性记录    [u32 长度][|KEY=VALUE|... 文本]                  Board6、Nets6、Components6 等
    规则记录    [2 字节][u32 长度][文本]                           Rules6
    二进制图元  [u8 类型][N 个子记录，每个是 u32 长度 + 数据]      Pads6 N=6，Texts6 N=2，其余 N=1
读取时用 Header 声明的条数核对分帧结果。字段偏移见 docs/pcbdoc-format.md，
已在 tests/cases.toml 的 C1–C4（Altium 20.0–24.4 保存）上逐项核对。
"""

from __future__ import annotations

import re
import struct
from os import PathLike
from typing import Iterable

from .cfb import CompoundFile
from .ir import (
    BOTTOM_LAYER,
    TOP_LAYER,
    UNITS_PER_MIL,
    CLASS_KINDS,
    Arc,
    Board,
    Component,
    CopperOpening,
    DiffPair,
    Fill,
    Layer,
    MaskSetting,
    Net,
    ObjectClass,
    Pad,
    Polygon,
    Region,
    Rule,
    SmartUnion,
    StorageInfo,
    Text,
    Track,
    Vertex,
    Via,
    default_layer_name,
    is_copper,
    is_plane,
    layer_from_v7,
)

__all__ = [
    "PcbDocError",
    "Props",
    "detect_codepage",
    "read_pcbdoc",
    "split_binary",
    "split_props",
    "split_wide_strings",
]

NO_INDEX = 0xFFFF
PAD_SHAPES = {1: "round", 2: "rect", 3: "octagon"}
HOLE_SHAPES = {0: "round", 1: "square", 2: "slot"}
ALT_ROUNDED_RECT = 9  # sub6 里替代形状为 9 表示圆角矩形
# 走线、圆弧的铺铜索引为 0xFFFE 时表示内电层边界线。C2、C3 上实测：只出现在负片内电层，
# 无网络、不属于器件，沿板框围成一圈。
PLANE_BORDER = 0xFFFE
DEFAULT_CODEPAGE = "cp1252"
# 自动判定代码页时依次尝试；同分时排在前面的优先。
CODEPAGES = ("gbk", "big5", "shift_jis", "cp1252", "cp1251", "cp1250")

_PROPS, _RULE, _BINARY, _WIDE = "props", "rule", "binary", "wide"
# 存储区 → (分帧方式, 二进制记录的类型字节, 子记录个数)。只列出已在真实文件上核对过的。
FRAMING: dict[str, tuple[str, int, int]] = {
    "Board6": (_PROPS, 0, 0),
    "Nets6": (_PROPS, 0, 0),
    "Components6": (_PROPS, 0, 0),
    "Classes6": (_PROPS, 0, 0),
    "Polygons6": (_PROPS, 0, 0),
    "DifferentialPairs6": (_PROPS, 0, 0),
    "SmartUnions": (_PROPS, 0, 0),
    "ExtendedPrimitiveInformation": (_PROPS, 0, 0),
    "CustomMaskShapes": (_PROPS, 0, 0),
    "Rules6": (_RULE, 0, 0),
    "Arcs6": (_BINARY, 0x01, 1),
    "Pads6": (_BINARY, 0x02, 6),
    "Vias6": (_BINARY, 0x03, 1),
    "Tracks6": (_BINARY, 0x04, 1),
    "Texts6": (_BINARY, 0x05, 2),
    "Fills6": (_BINARY, 0x06, 1),
    "Regions6": (_BINARY, 0x0B, 1),
    "ShapeBasedRegions6": (_BINARY, 0x0B, 1),
    "BoardRegions": (_BINARY, 0x0B, 1),
    "ComponentBodies6": (_BINARY, 0x0C, 1),
    "ShapeBasedComponentBodies6": (_BINARY, 0x0C, 1),
    "WideStrings6": (_WIDE, 0, 0),
}
# 这些存储区要转成 IR，分帧失败就无法给出完整结果，直接报错而不是跳过。
_REQUIRED = {"Board6", "Nets6", "Components6", "Pads6", "Vias6", "Tracks6", "Arcs6", "Texts6", "WideStrings6"}


class PcbDocError(ValueError):
    """文件不是 PcbDoc，或者记录结构与预期不符。"""


# ---- 分帧 ----


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def split_props(data: bytes, prefix: int = 0, storage: str = "") -> list[bytes]:
    """切分属性记录；prefix 是每条记录前要跳过的字节数（Rules6 为 2）。"""
    records, pos, end = [], 0, len(data)
    while pos < end:
        pos += prefix
        if pos + 4 > end:
            raise PcbDocError(f"{storage} 第 {len(records) + 1} 条记录：长度字段被截断")
        size = _u32(data, pos) & 0x00FFFFFF  # 最高字节是标志位
        pos += 4
        if pos + size > end:
            raise PcbDocError(f"{storage} 第 {len(records) + 1} 条记录：长度 {size} 超出数据范围")
        records.append(data[pos : pos + size])
        pos += size
    return records


def split_binary(data: bytes, record_type: int, n_sub: int, storage: str = "") -> list[tuple[bytes, ...]]:
    """切分二进制图元记录：类型字节加 n_sub 个子记录。"""
    records: list[tuple[bytes, ...]] = []
    pos, end = 0, len(data)
    while pos < end:
        if data[pos] != record_type:
            raise PcbDocError(
                f"{storage} 第 {len(records) + 1} 条记录：类型字节是 {data[pos]:#04x}，应为 {record_type:#04x}"
            )
        pos += 1
        subs = []
        for _ in range(n_sub):
            if pos + 4 > end:
                raise PcbDocError(f"{storage} 第 {len(records) + 1} 条记录：子记录长度被截断")
            size = _u32(data, pos)
            pos += 4
            if pos + size > end:
                raise PcbDocError(f"{storage} 第 {len(records) + 1} 条记录：子记录长度 {size} 超出数据范围")
            subs.append(data[pos : pos + size])
            pos += size
        records.append(tuple(subs))
    return records


def split_wide_strings(data: bytes, storage: str = "WideStrings6") -> list[tuple[int, str]]:
    """WideStrings6：依次为 [u32 序号][u32 字节数][UTF-16LE 文本，含结尾 NUL]。"""
    entries, pos, end = [], 0, len(data)
    while pos < end:
        if pos + 8 > end:
            raise PcbDocError(f"{storage} 第 {len(entries) + 1} 条：头部被截断")
        index, size = struct.unpack_from("<II", data, pos)
        pos += 8
        if pos + size > end:
            raise PcbDocError(f"{storage} 第 {len(entries) + 1} 条：长度 {size} 超出数据范围")
        text = data[pos : pos + size].decode("utf-16-le", "replace")
        entries.append((index, text[:-1] if text.endswith("\0") else text))
        pos += size
    return entries


# ---- 属性记录 ----

_LENGTH = re.compile(r"\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*(mil|mm)?\s*", re.IGNORECASE)


def _codepoints(value: bytes) -> str | None:
    """UNICODE__ 字段：逗号分隔的十进制 UTF-16 码元。"""
    try:
        units = [int(part) for part in value.split(b",") if part.strip()]
    except ValueError:
        return None
    if any(u < 0 or u > 0x10FFFF for u in units):
        return None
    if all(u <= 0xFFFF for u in units):
        return struct.pack(f"<{len(units)}H", *units).decode("utf-16-le", "replace")
    return "".join(chr(u) for u in units)


class Props:
    """一条 |KEY=VALUE|... 属性记录。键统一转成大写，值保留原始字节、按需解码。

    同一个键的文本按以下顺序取值：
      1. UNICODE__KEY：UNICODE=EXISTS 时才有，逗号分隔的 UTF-16 码元；
      2. %UTF8%KEY：UTF-8；
      3. KEY 本身：8 位文本，按代码页解码。它是有损副本：中文 Windows 上存成 GBK，
         西文 Windows 上 Ω 会被写成 O。
    """

    __slots__ = ("_values",)

    def __init__(self, record: bytes) -> None:
        if record.endswith(b"\0"):
            record = record[:-1]
        values: dict[str, bytes] = {}
        for part in record.split(b"|"):
            key, sep, value = part.partition(b"=")
            if not sep:
                continue
            name = key.strip().decode("latin-1").upper()
            if name and name not in values:
                values[name] = value
        self._values = values

    def __contains__(self, key: str) -> bool:
        return key.upper() in self._values

    def keys(self) -> list[str]:
        return list(self._values)

    def raw(self, key: str) -> bytes | None:
        return self._values.get(key.upper())

    def unicode(self, key: str) -> str | None:
        """Unicode 副本；没有时返回 None。"""
        key = key.upper()
        listed = self._values.get("UNICODE__" + key)
        if listed is not None and b"EXISTS" in self._values.get("UNICODE", b"").upper():
            text = _codepoints(listed)
            if text is not None:
                return text
        utf8 = self._values.get("%UTF8%" + key)
        if utf8 is not None:
            return utf8.decode("utf-8", "replace")
        return None

    def unicode_keys(self) -> list[str]:
        """同时有 Unicode 副本和 8 位副本的键。"""
        keys = []
        for name in self._values:
            if name.startswith("UNICODE__"):
                base = name[len("UNICODE__") :]
            elif name.startswith("%UTF8%"):
                base = name[len("%UTF8%") :]
            else:
                continue
            if base in self._values and base not in keys and self.unicode(base) is not None:
                keys.append(base)
        return keys

    def text(self, key: str, codepage: str = DEFAULT_CODEPAGE, default: str = "") -> str:
        value = self.unicode(key)
        if value is not None:
            return value
        raw = self.raw(key)
        return default if raw is None else raw.decode(codepage, "replace")

    def int(self, key: str, default: int = 0) -> int:
        raw = self.raw(key)
        if raw is None:
            return default
        try:
            return int(raw.strip())
        except ValueError:
            try:
                return int(float(raw.strip()))
            except ValueError:
                return default

    def float(self, key: str, default: float = 0.0) -> float:
        raw = self.raw(key)
        if raw is None:
            return default
        try:
            return float(raw.strip())
        except ValueError:
            return default

    def bool(self, key: str, default: bool = False) -> bool:
        raw = self.raw(key)
        if raw is None:
            return default
        return raw.strip().upper() in (b"TRUE", b"T", b"1")

    def length(self, key: str, default: int = 0) -> int:
        """长度值，例如 "1000mil"、"25.4mm"；无单位按 mil 处理。返回内部单位。"""
        raw = self.raw(key)
        if raw is None:
            return default
        match = _LENGTH.fullmatch(raw.decode("latin-1"))
        if not match:
            raise PcbDocError(f"无法解析长度 {key}={raw!r}")
        number = float(match.group(1))
        mils = number / 0.0254 if (match.group(2) or "mil").lower() == "mm" else number
        return round(mils * UNITS_PER_MIL)


def detect_codepage(pairs: Iterable[tuple[str, bytes]]) -> tuple[str | None, int]:
    """用同一字符串的 Unicode 副本和 8 位副本判定代码页。

    只看 8 位副本里含非 ASCII 字节的那些对，选能逐字还原最多条的代码页。
    返回 (代码页, 还原成功的条数)；没有任何一对能还原时返回 (None, 0)。
    """
    informative = [(u, b) for u, b in pairs if any(x >= 0x80 for x in b)]
    best, best_score = None, 0
    for codepage in CODEPAGES:
        score = 0
        for text, raw in informative:
            try:
                if raw.decode(codepage) == text:
                    score += 1
            except UnicodeDecodeError:
                pass
        if score > best_score:
            best, best_score = codepage, score
    return best, best_score


# ---- 二进制字段 ----


def _index(value: int, limit: int | None, what: str, where: str) -> int | None:
    if value == NO_INDEX:
        return None
    if limit is not None and value >= limit:
        raise PcbDocError(f"{where}：{what}索引 {value} 越界（共 {limit} 个）")
    return value


def _need(sub: bytes, size: int, where: str) -> None:
    if len(sub) < size:
        raise PcbDocError(f"{where}：子记录只有 {len(sub)} 字节，至少需要 {size} 字节")


def _pascal(sub: bytes) -> bytes:
    """[u8 长度][字节] 形式的短字符串。"""
    return sub[1 : 1 + sub[0]] if sub else b""


def _pad_shape(code: int, alt: int | None) -> str:
    if alt == ALT_ROUNDED_RECT:
        return "rounded_rect"
    return PAD_SHAPES.get(code, f"code_{code}")


def _wide_index(sub1: bytes) -> int | None:
    # Texts6 子记录 1 偏移 115 处是 WideStrings6 的序号；子记录不足 123 字节的旧格式没有这个字段。
    return _u32(sub1, 115) if len(sub1) >= 123 else None


# ---- 读取 ----


def _declared_count(cf: CompoundFile, storage: str) -> int | None:
    header = cf.get(f"{storage}/Header")
    if header is None or len(header) < 4:
        return None
    return _u32(header, 0)


def _split_storage(name: str, data: bytes) -> list:
    kind, record_type, n_sub = FRAMING[name]
    if kind == _PROPS:
        return split_props(data, 0, name)
    if kind == _RULE:
        return split_props(data, 2, name)
    if kind == _WIDE:
        return split_wide_strings(data, name)
    return split_binary(data, record_type, n_sub, name)


def _format_version(cf: CompoundFile) -> str:
    """FileVersionInfo 记录了文件用到的各代格式，取最新一项，例如 "Release 20.0"。"""
    data = cf.get("FileVersionInfo/Data")
    if not data:
        return ""
    try:
        records = split_props(data, 0, "FileVersionInfo")
    except PcbDocError:
        return ""
    if not records:
        return ""
    info = Props(records[0])
    count = info.int("COUNT", 0)
    raw = info.raw(f"VER{count - 1}") if count > 0 else None
    return (_codepoints(raw) or "") if raw else ""


def _layer_stack(board: Props, codepage: str, warnings: list[str]) -> list[Layer]:
    """从顶层（编号 1）沿 LAYER{n}NEXT 走到底层（编号 32），途经的都是铜层。"""

    # PLANE{n}PULLBACK 的 n 只是序号，属于哪一层看同名的 .LAYER：C3 的第 2 条属于 PLANE3
    pullback = {layer_from_v7(board.text(f"PLANE{n}PULLBACK.LAYER")): board.length(f"PLANE{n}PULLBACK") for n in range(1, 17)
                if f"PLANE{n}PULLBACK" in board}

    def layer(layer_id: int) -> Layer:
        name = board.text(f"LAYER{layer_id}NAME", codepage) or default_layer_name(layer_id)
        thickness = board.length(f"LAYER{layer_id}COPTHICK")
        if not is_plane(layer_id):
            return Layer(layer_id, name, False, thickness)
        net = board.text(f"PLANE{layer_id - 38}NETNAME", codepage).strip()
        return Layer(layer_id, name, True, thickness, "" if net.startswith("(") else net, pullback.get(layer_id, 0))

    if f"LAYER{TOP_LAYER}NEXT" not in board:
        warnings.append("Board6 没有叠层信息，按两层板处理")
        return [layer(TOP_LAYER), layer(BOTTOM_LAYER)]
    layers: list[Layer] = []
    layer_id, seen = TOP_LAYER, set()
    while True:
        if not is_copper(layer_id):
            raise PcbDocError(f"Board6：铜层链指向非铜层编号 {layer_id}")
        if layer_id in seen:
            raise PcbDocError("Board6：铜层链成环")
        seen.add(layer_id)
        layers.append(layer(layer_id))
        if layer_id == BOTTOM_LAYER:
            return layers
        next_id = board.int(f"LAYER{layer_id}NEXT", 0)
        if next_id == 0:
            raise PcbDocError(f"Board6：铜层链在编号 {layer_id} 处中断，没有到达底层")
        layer_id = next_id


def _pad_mask(s: bytes) -> MaskSetting | None:
    """焊盘子记录 5 里的开窗设置。底面的阻焊扩展只在第 120 字节的标志为真时与顶面分开。"""
    if len(s) < 103:
        return None
    paste, top = struct.unpack_from("<2i", s, 86)
    bottom = struct.unpack_from("<i", s, 121)[0] if len(s) >= 125 and s[120] else top
    return MaskSetting((top, bottom), s[102] == _MANUAL, paste, s[101] == _MANUAL, _tented(s))


def _via_mask(s: bytes) -> MaskSetting | None:
    if len(s) < 67:
        return None
    top = struct.unpack_from("<i", s, 54)[0]
    bottom = struct.unpack_from("<i", s, 242)[0] if len(s) >= 246 and s[241] else top
    return MaskSetting((top, bottom), s[66] == _MANUAL, tented=_tented(s))


_MANUAL = 2  # 扩展量的模式：1 按规则，2 手动


def _tented(s: bytes) -> tuple[bool, bool]:
    return bool(s[1] & 0x20), bool(s[1] & 0x40)


_OPENING_KINDS = {"Track": "tracks", "Arc": "arcs", "Fill": "fills", "Region": "regions"}


def _copper_openings(records: list, cp: str, counts: dict[str, int], warnings: list[str]) -> list[CopperOpening]:
    """ExtendedPrimitiveInformation 里 TYPE=Mask 的记录：给走线、填充、区域等单独设置的开窗。"""
    def expansion(props: Props, name: str) -> int | str | None:
        mode = props.text(f"{name}MODE", cp).lower()
        return props.length(f"{name}_MANUAL") if mode == "manual" else "rule" if mode == "rule" else None

    out = []
    for i, record in enumerate(records):
        props = Props(record)
        if props.text("TYPE", cp) != "Mask":
            continue
        name, index = props.text("PRIMITIVEOBJECTID", cp), props.int("PRIMITIVEINDEX", -1)
        kind = _OPENING_KINDS.get(name)
        if kind is None or not 0 <= index < counts[kind]:
            warnings.append(f"ExtendedPrimitiveInformation 第 {i + 1} 条指向 {name} {index}，没有对应的图元")
            continue
        out.append(CopperOpening(kind, index, expansion(props, "SOLDERMASKEXPANSION"), expansion(props, "PASTEMASKEXPANSION")))
    return out


def _name_text(value: str) -> str:
    """铺铜的 NAME 按逗号分隔的字符码存放，例如 71,78,68 即 GND。"""
    if re.fullmatch(r"\d+(,\d+)+", value):
        decoded = _codepoints(value.encode("ascii"))
        if decoded is not None:
            return decoded
    return value


def _polygon(index: int, props: Props, cp: str, n_nets: int, warnings: list[str]) -> Polygon:
    net = props.int("NET", -1)
    if net >= n_nets:
        warnings.append(f"Polygons6 第 {index + 1} 条：网络索引 {net} 越界（共 {n_nets} 个）")
    keys = ("POLYGONTYPE", "POUROVER", "REMOVEDEAD", "GRIDSIZE", "TRACKWIDTH", "MINPRIMLENGTH", "USEOCTAGONS",
            "REMOVEISLANDSBYAREA", "AREATHRESHOLD", "REMOVENECKS", "NECKWIDTHTHRESHOLD", "ARCRESOLUTION", "SHELVED")
    return Polygon(
        index=index,
        name=_name_text(props.text("NAME", cp)),
        layer=layer_from_v7(props.text("LAYER", cp)),
        net=net if 0 <= net < n_nets else None,
        hatch=props.text("HATCHSTYLE", cp),
        pour_index=props.int("POURINDEX", 0),
        outline=tuple(_outline(props)),
        settings={k: props.text(k, cp) for k in keys if k in props},
    )


def _region(index: int, s: bytes, cp: str, n_nets: int, n_comps: int, n_polys: int) -> Region:
    """ShapeBasedRegions6 的一条记录：
    0 层，2 标志（0x02 为禁止布线），3 网络，5 所属铺铜，7 器件，14 孔洞数 u16，
    18 属性文本长度，之后是属性文本、顶点数 n、n+1 个顶点（每个 37 字节，最后一个重复第一个），
    再往后是各个孔洞：[u32 点数][点数 × (f64 x, f64 y)]。
    """
    where = f"ShapeBasedRegions6 第 {index + 1} 条"
    _need(s, 22, where)
    plen = _u32(s, 18)
    props = Props(s[22 : 22 + plen])
    pos = 22 + plen
    _need(s, pos + 4, where)
    n = _u32(s, pos)
    pos += 4
    _need(s, pos + 37 * (n + 1), where)
    outline = []
    for _ in range(n + 1):
        arc, x, y, cx, cy, radius = struct.unpack_from("<B5i", s, pos)
        start, end = struct.unpack_from("<2d", s, pos + 21)
        outline.append(Vertex(x, y, bool(arc), cx, cy, radius, start, end))
        pos += 37
    if len(outline) > 1 and (outline[-1].x, outline[-1].y) == (outline[0].x, outline[0].y):
        outline.pop()  # 去掉重复的闭合点
    holes = []
    for _ in range(struct.unpack_from("<H", s, 14)[0]):
        _need(s, pos + 4, where)
        m = _u32(s, pos)
        pos += 4
        _need(s, pos + 16 * m, where)
        holes.append(tuple((round(hx), round(hy)) for hx, hy in struct.iter_unpack("<2d", s[pos : pos + 16 * m])))
        pos += 16 * m
    if pos != len(s):
        raise PcbDocError(f"{where}：顶点和孔洞之后还剩 {len(s) - pos} 字节")
    return Region(
        index=index,
        layer=s[0],
        net=_index(struct.unpack_from("<H", s, 3)[0], n_nets, "网络", where),
        polygon=_index(struct.unpack_from("<H", s, 5)[0], n_polys, "铺铜", where),
        component=_index(struct.unpack_from("<H", s, 7)[0], n_comps, "器件", where),
        keepout=bool(s[2] & 0x02),
        kind=props.int("KIND", 0),
        outline=tuple(outline),
        holes=tuple(holes),
        name=props.text("NAME", cp).strip(),
        cutout=props.bool("ISBOARDCUTOUT", False),
    )


def _outline(board: Props) -> list[Vertex]:
    vertices, i = [], 0
    while f"VX{i}" in board and f"VY{i}" in board:
        vertices.append(
            Vertex(
                x=board.length(f"VX{i}"),
                y=board.length(f"VY{i}"),
                arc=board.int(f"KIND{i}", 0) != 0,
                cx=board.length(f"CX{i}"),
                cy=board.length(f"CY{i}"),
                radius=board.length(f"R{i}"),
                start_angle=board.float(f"SA{i}"),
                end_angle=board.float(f"EA{i}"),
            )
        )
        i += 1
    return vertices


def _texts(text_records: list, wide: dict[int, str], cp: str, n_comps: int) -> list[Text]:
    texts = []
    for i, (sub1, sub2) in enumerate(text_records):
        where = f"Texts6 第 {i + 1} 条"
        _need(sub1, 35, where)
        legacy = _pascal(sub2)
        index = _wide_index(sub1)
        if index is not None and index in wide:
            value, source = wide[index], "unicode"
            lossy = legacy.decode(cp, "replace") != value
        else:
            value, source, lossy = legacy.decode(cp, "replace"), "legacy", False
        flags = len(sub1) >= 123
        texts.append(
            Text(
                index=i,
                layer=sub1[0],
                component=_index(struct.unpack_from("<H", sub1, 7)[0], n_comps, "器件", where),
                x=struct.unpack_from("<i", sub1, 13)[0],
                y=struct.unpack_from("<i", sub1, 17)[0],
                height=struct.unpack_from("<i", sub1, 21)[0],
                rotation=struct.unpack_from("<d", sub1, 27)[0],
                text=value,
                is_designator=flags and sub1[41] != 0,
                is_comment=flags and sub1[40] != 0,
                source=source,
                legacy_lossy=lossy,
                # 35 镜像、36 笔画宽度、43 字体类型：C1–C4 里底层丝印的文字 35 都为 1，
                # 笔画宽度多为 10 mil，TrueType 文字（43 为 1）多为 0.1 mm
                mirrored=len(sub1) > 35 and sub1[35] != 0,
                stroke_width=struct.unpack_from("<i", sub1, 36)[0] if len(sub1) >= 40 else 0,
                font_type=sub1[43] if flags else 0,
                # 124、128 文字框的宽和高：C3 的 9 条可见文字与原厂丝印的笔画范围一致（差一个笔画宽度）
                box=struct.unpack_from("<2i", sub1, 124) if len(sub1) >= 132 else (0, 0),
            )
        )
    return texts


# 规则的元数据，不放进 Rule.params
_RULE_META = {
    "NAME", "RULEKIND", "ENABLED", "PRIORITY", "COMMENT", "SCOPE1EXPRESSION", "SCOPE2EXPRESSION",
    "SELECTION", "LAYER", "LOCKED", "POLYGONOUTLINE", "USERROUTED", "KEEPOUT", "UNIONINDEX",
    "UNIQUEID", "DEFINEDBYLOGICALDOCUMENT", "UNICODE",
}


def _rule(props: Props, cp: str) -> Rule:
    params = {
        key: props.text(key, cp)
        for key in props.keys()
        if key not in _RULE_META and not key.startswith(("UNICODE__", "%UTF8%"))
    }
    return Rule(
        name=props.text("NAME", cp),
        kind=props.text("RULEKIND", cp),
        enabled=props.bool("ENABLED", True),
        priority=props.int("PRIORITY", 0),
        scope1=props.text("SCOPE1EXPRESSION", cp),
        scope2=props.text("SCOPE2EXPRESSION", cp),
        comment=props.text("COMMENT", cp),
        params=params,
    )


def _object_class(props: Props, cp: str) -> ObjectClass:
    members, i = [], 0
    while f"M{i}" in props:
        members.append(props.text(f"M{i}", cp))
        i += 1
    kind = props.int("KIND", -1)
    return ObjectClass(props.text("NAME", cp), CLASS_KINDS.get(kind, f"kind_{kind}"), tuple(members), props.bool("SUPERCLASS"))


def read_pcbdoc(path: str | PathLike[str], codepage: str | None = None) -> Board:
    """读取一个二进制 PcbDoc。codepage 指定 8 位文本的代码页，默认自动判定。"""
    return read_compound(CompoundFile.open(path), str(path), codepage)


def read_compound(cf: CompoundFile, path: str = "", codepage: str | None = None) -> Board:
    if not cf.exists("Board6/Data"):
        raise PcbDocError("不是 PcbDoc：缺少 Board6 存储区")
    warnings: list[str] = []
    records: dict[str, list] = {}
    storages: list[StorageInfo] = []
    for name in cf.storages():
        declared = _declared_count(cf, name)
        parsed = None
        if name in FRAMING:
            data = cf.get(f"{name}/Data") or b""
            try:
                records[name] = _split_storage(name, data)
                parsed = len(records[name])
            except PcbDocError as exc:
                if name in _REQUIRED:
                    raise
                warnings.append(f"{exc}；该存储区暂不计数")
            if parsed is not None and declared is not None and parsed != declared:
                warnings.append(f"{name}：解析出 {parsed} 条，Header 声明 {declared} 条")
        storages.append(StorageInfo(name, declared, parsed))

    if not records.get("Board6"):
        raise PcbDocError("Board6 没有记录")
    board = Props(records["Board6"][0])
    wide = dict(records.get("WideStrings6", []))
    net_props = [Props(r) for r in records.get("Nets6", [])]
    comp_props = [Props(r) for r in records.get("Components6", [])]
    text_records = records.get("Texts6", [])

    # 代码页：先用 Unicode 副本与 8 位副本的对照判定，判定不了才用默认值。
    pairs: list[tuple[str, bytes]] = []
    for sub1, sub2 in text_records:
        index = _wide_index(sub1)
        if index is not None and index in wide:
            pairs.append((wide[index], _pascal(sub2)))
    for props in comp_props + net_props:
        for key in props.unicode_keys():
            pairs.append((props.unicode(key) or "", props.raw(key) or b""))
    if codepage:
        b"".decode(codepage)  # 不认识的代码页名在这里抛出 LookupError
        cp, cp_source = codepage, "given"
    else:
        detected, _ = detect_codepage(pairs)
        cp, cp_source = (detected, "detected") if detected else (DEFAULT_CODEPAGE, "default")

    unicode_props = lossy_props = 0
    for props in comp_props + net_props:
        for key in props.unicode_keys():
            unicode_props += 1
            if (props.raw(key) or b"").decode(cp, "replace") != props.unicode(key):
                lossy_props += 1

    layers = _layer_stack(board, cp, warnings)
    nets = [Net(i, p.text("NAME", cp)) for i, p in enumerate(net_props)]
    n_nets, n_comps = len(nets), len(comp_props)
    texts = _texts(text_records, wide, cp, n_comps)
    # 板上的位号以位号文字为准：原理图位号（SOURCEDESIGNATOR）可能没有同步，
    # 例如 C2 的测试点在原理图里是 TP16，板上显示 NetRfbb。
    shown: dict[int, str] = {}
    for t in texts:
        if t.is_designator and t.component is not None and t.text:
            shown.setdefault(t.component, t.text)
    components = [
        Component(
            index=i,
            designator=shown.get(i, p.text("SOURCEDESIGNATOR", cp)),
            footprint=p.text("PATTERN", cp),
            layer=p.text("LAYER", cp).upper(),
            x=p.length("X"),
            y=p.length("Y"),
            rotation=p.float("ROTATION"),
            description=p.text("SOURCEDESCRIPTION", cp),
            footprint_description=p.text("FOOTPRINTDESCRIPTION", cp),
            library_reference=p.text("SOURCELIBREFERENCE", cp),
            source_designator=p.text("SOURCEDESIGNATOR", cp),
            name_on=p.bool("NAMEON", True),
            comment_on=p.bool("COMMENTON", False),
        )
        for i, p in enumerate(comp_props)
    ]
    n_polys = len(records["Polygons6"]) if "Polygons6" in records else None

    pads = []
    for i, subs in enumerate(records.get("Pads6", [])):
        where = f"Pads6 第 {i + 1} 条"
        s5, s6 = subs[4], subs[5]
        _need(s5, 63, where)
        hole = struct.unpack_from("<i", s5, 45)[0]
        # sub6 在用到圆角、槽孔或分层尺寸时才有（长度 651、711、1131 等），前 596 字节的布局相同：
        #   262 孔形，263 槽长 i32，267 槽旋转 f64，532 起 32 层替代形状，564 起 32 层圆角百分比
        alt = (s6[532], s6[532 + 31]) if len(s6) >= 596 else (None, None)
        radius = (s6[564], s6[564 + 31]) if len(s6) >= 596 else (0, 0)
        hole_shape, slot_length, slot_rotation = "", 0, 0.0
        if hole > 0:
            hole_shape = HOLE_SHAPES.get(s6[262], f"code_{s6[262]}") if len(s6) >= 596 else "round"
            if hole_shape == "slot":
                slot_length = struct.unpack_from("<i", s6, 263)[0]
                slot_rotation = struct.unpack_from("<d", s6, 267)[0]
        shape_top, shape_bottom = _pad_shape(s5[49], alt[0]), _pad_shape(s5[51], alt[1])
        pads.append(
            Pad(
                index=i,
                name=_pascal(subs[0]).decode(cp, "replace"),
                component=_index(struct.unpack_from("<H", s5, 7)[0], n_comps, "器件", where),
                net=_index(struct.unpack_from("<H", s5, 3)[0], n_nets, "网络", where),
                layer=s5[0],
                x=struct.unpack_from("<i", s5, 13)[0],
                y=struct.unpack_from("<i", s5, 17)[0],
                size_top=struct.unpack_from("<ii", s5, 21),
                shape_top=shape_top,
                hole=hole,
                plated=s5[60] != 0,
                rotation=struct.unpack_from("<d", s5, 52)[0],
                size_bottom=struct.unpack_from("<ii", s5, 37),
                shape_bottom=shape_bottom,
                size_mid=struct.unpack_from("<ii", s5, 29),
                shape_mid=_pad_shape(s5[50], None),
                corner_radius=(radius[0] if shape_top == "rounded_rect" else 0, radius[1] if shape_bottom == "rounded_rect" else 0),
                hole_shape=hole_shape,
                slot_length=slot_length,
                slot_rotation=slot_rotation,
                stack_mode=s5[62],
                mask=_pad_mask(s5),
            )
        )

    vias = []
    for i, (s,) in enumerate(records.get("Vias6", [])):
        where = f"Vias6 第 {i + 1} 条"
        _need(s, 31, where)
        x, y, diameter, hole = struct.unpack_from("<4i", s, 13)
        vias.append(
            Via(i, _index(struct.unpack_from("<H", s, 3)[0], n_nets, "网络", where), x, y, diameter, hole, s[29], s[30],
                _index(struct.unpack_from("<H", s, 7)[0], n_comps, "器件", where), _via_mask(s))
        )

    tracks = []
    for i, (s,) in enumerate(records.get("Tracks6", [])):
        where = f"Tracks6 第 {i + 1} 条"
        _need(s, 33, where)
        net, polygon, component = struct.unpack_from("<3H", s, 3)
        x1, y1, x2, y2, width = struct.unpack_from("<5i", s, 13)
        border = polygon == PLANE_BORDER
        tracks.append(
            Track(
                i,
                _index(net, n_nets, "网络", where),
                s[0],
                _index(component, n_comps, "器件", where),
                None if border else _index(polygon, n_polys, "铺铜", where),
                x1,
                y1,
                x2,
                y2,
                width,
                border,
                bool(s[2] & 0x02),
                (struct.unpack_from("<I", s, 36)[0] or None) if len(s) >= 40 else None,
            )
        )

    arcs = []
    for i, (s,) in enumerate(records.get("Arcs6", [])):
        where = f"Arcs6 第 {i + 1} 条"
        _need(s, 45, where)
        net, polygon, component = struct.unpack_from("<3H", s, 3)
        cx, cy, radius = struct.unpack_from("<3i", s, 13)
        start_angle, end_angle = struct.unpack_from("<2d", s, 25)
        border = polygon == PLANE_BORDER
        arcs.append(
            Arc(
                i,
                _index(net, n_nets, "网络", where),
                s[0],
                _index(component, n_comps, "器件", where),
                None if border else _index(polygon, n_polys, "铺铜", where),
                cx,
                cy,
                radius,
                start_angle,
                end_angle,
                struct.unpack_from("<i", s, 41)[0],
                border,
                bool(s[2] & 0x02),
                (struct.unpack_from("<I", s, 48)[0] or None) if len(s) >= 52 else None,
            )
        )

    polygons = [_polygon(i, Props(r), cp, n_nets, warnings) for i, r in enumerate(records.get("Polygons6", []))]
    fills = []
    for i, (s,) in enumerate(records.get("Fills6", [])):
        where = f"Fills6 第 {i + 1} 条"
        _need(s, 37, where)
        x1, y1, x2, y2 = struct.unpack_from("<4i", s, 13)
        fills.append(
            Fill(i, s[0], _index(struct.unpack_from("<H", s, 3)[0], n_nets, "网络", where),
                 _index(struct.unpack_from("<H", s, 7)[0], n_comps, "器件", where), x1, y1, x2, y2,
                 struct.unpack_from("<d", s, 29)[0],
                 # 与走线、区域同一位。C3 铜层上的 120 个填充都带这个标志，原厂 Gerber 里都不是铜
                 keepout=bool(s[2] & 0x02))
        )
    regions = [
        _region(i, s, cp, n_nets, n_comps, len(polygons))
        for i, (s,) in enumerate(records.get("ShapeBasedRegions6", []))
    ]
    if "Regions6" in records and len(records["Regions6"]) != len(regions):
        warnings.append(f"Regions6 有 {len(records['Regions6'])} 条，ShapeBasedRegions6 有 {len(regions)} 条，两者应当一一对应")
    unions = [
        SmartUnion(p.int("UNIONINDEX", 0), p.int("UNIONTYPE", 0), p.text("NETNAME", cp), layer_from_v7(p.text("LAYER", cp)))
        for p in (Props(r) for r in records.get("SmartUnions", []))
    ]
    openings = _copper_openings(records.get("ExtendedPrimitiveInformation", []), cp,
                                {"tracks": len(tracks), "arcs": len(arcs), "fills": len(fills), "regions": len(regions)}, warnings)
    custom = sorted({Props(r).int("PRIMITIVEINDEX", -1) for r in records.get("CustomMaskShapes", [])} & set(range(len(pads))))
    rules = [_rule(Props(r), cp) for r in records.get("Rules6", [])]
    classes = [_object_class(Props(r), cp) for r in records.get("Classes6", [])]
    net_index = {n.name: n.index for n in nets}
    diff_pairs = []
    for props in (Props(r) for r in records.get("DifferentialPairs6", [])):
        positive, negative = props.text("POSITIVENETNAME", cp), props.text("NEGATIVENETNAME", cp)
        pair = DiffPair(props.text("NAME", cp), net_index.get(positive), net_index.get(negative))
        if pair.positive is None or pair.negative is None:
            warnings.append(f"差分对 {pair.name}：网络 {positive} 或 {negative} 不存在")
        diff_pairs.append(pair)

    return Board(
        path=path,
        format_version=_format_version(cf),
        codepage=cp,
        codepage_source=cp_source,
        layers=layers,
        outline=_outline(board),
        nets=nets,
        components=components,
        pads=pads,
        vias=vias,
        tracks=tracks,
        arcs=arcs,
        texts=texts,
        storages=storages,
        unicode_props=unicode_props,
        lossy_props=lossy_props,
        warnings=warnings,
        rules=rules,
        classes=classes,
        diff_pairs=diff_pairs,
        fills=fills,
        regions=regions,
        polygons=polygons,
        unions=unions,
        origin=(board.length("ORIGINX"), board.length("ORIGINY")),
        copper_openings=openings,
        custom_mask_pads=tuple(custom),
    )
