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
from dataclasses import replace
from os import PathLike
from typing import Iterable

from .cfb import CompoundFile
from .fonts import FontSet
from .ir import (
    BOTTOM_LAYER,
    FORBID_ALL,
    MULTI_LAYER,
    NO_LAYER,
    TOP_LAYER,
    UNITS_PER_MIL,
    CLASS_KINDS,
    Arc,
    Board,
    Component,
    CopperOpening,
    Dielectric,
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
    release,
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
    "Dimensions6": (_RULE, 0, 0),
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
    """切分属性记录；prefix 是每条记录前要跳过的字节数（Rules6、Dimensions6 为 2）。"""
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
    """WideStrings6：依次为 [u32 序号][u32 字节数][UTF-16LE 文本，含结尾 NUL]。

    空文本的字节数写的是 2，但后面没有数据，连 NUL 也没有。
    """
    entries, pos, end = [], 0, len(data)
    while pos < end:
        if pos + 8 > end:
            raise PcbDocError(f"{storage} 第 {len(entries) + 1} 条：头部被截断")
        index, size = struct.unpack_from("<II", data, pos)
        pos += 8
        if size <= 2:
            size = 0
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


def _dielectric(board: Props, prefix: str, codepage: str) -> Dielectric | None:
    """一层介质或阻焊的材料、厚度、介电常数，参数名是 LAYER1DIELMATERIAL、TOPMATERIAL 这样的。没有写厚度的不算，写得看不懂的也不算。"""
    try:
        thickness = board.length(f"{prefix}HEIGHT")
    except PcbDocError:
        return None
    return Dielectric(board.text(f"{prefix}MATERIAL", codepage).strip(), thickness, board.float(f"{prefix}CONST")) if thickness > 0 else None


def _layer_stack(board: Props, codepage: str, warnings: list[str]) -> list[Layer]:
    """从顶层（编号 1）沿 LAYER{n}NEXT 走到底层（编号 32），途经的都是铜层。"""

    # PLANE{n}PULLBACK 的 n 只是序号，属于哪一层看同名的 .LAYER：C3 的第 2 条属于 PLANE3
    pullback = {layer_from_v7(board.text(f"PLANE{n}PULLBACK.LAYER")): board.length(f"PLANE{n}PULLBACK") for n in range(1, 17)
                if f"PLANE{n}PULLBACK" in board}

    def layer(layer_id: int) -> Layer:
        name = board.text(f"LAYER{layer_id}NAME", codepage) or default_layer_name(layer_id)
        thickness = board.length(f"LAYER{layer_id}COPTHICK")
        below = _dielectric(board, f"LAYER{layer_id}DIEL", codepage) if layer_id != BOTTOM_LAYER else None
        if not is_plane(layer_id):
            return Layer(layer_id, name, False, thickness, below=below)
        net = board.text(f"PLANE{layer_id - 38}NETNAME", codepage).strip()
        return Layer(layer_id, name, True, thickness, "" if net.startswith("(") else net, pullback.get(layer_id, 0), below)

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
    return MaskSetting((top, bottom), s[102] == _MANUAL, paste, s[101] == _MANUAL, _tented(s), len(s) > 125 and s[125] == 1, (s[102] == _BY_RULE, s[101] == _BY_RULE))


def _via_mask(s: bytes) -> MaskSetting | None:
    if len(s) < 67:
        return None
    top = struct.unpack_from("<i", s, 54)[0]
    bottom = struct.unpack_from("<i", s, 242)[0] if len(s) >= 246 and s[241] else top
    return MaskSetting((top, bottom), s[66] == _MANUAL, tented=_tented(s), from_hole=_from_hole_edge(s), settled=(s[66] == _BY_RULE, False))


def _from_hole_edge(s: bytes) -> bool:
    """过孔的阻焊扩展是不是从孔边算起。

    第 246 字节起是一段各层的直径：[u32 条数][u32 每条字节数][各条]，长短不定；之后是 [u32 长度][标志 u8][两个 GUID …]。
    按规则的过孔，标志与规则的 SOLDERMASKFROMHOLE 一致（盲测 B14 有 589 个）。
    """
    if len(s) < 259:
        return False
    count, size = struct.unpack_from("<2I", s, 246)
    at = 254 + count * size + 4
    return at < len(s) and s[at] == 1


_BY_RULE, _MANUAL = 1, 2  # 扩展量的模式：1 按规则，数已经算好；2 手动；0 按规则，还没有算（B3、X35、X59、X67、V20 共 16 个焊盘）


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


def _custom_masks(records: list[Props], pads: list[Pad], regions: list[Region], cp: str) -> tuple[int, ...]:
    """CustomMaskShapes：焊盘在某个阻焊层、锡膏层上另设的开窗形状，写作 SPMn.LAYER、SHAPE、XSIZE、YSIZE。

    返回需要人看一眼的焊盘。那一层本来就设成不开窗的不算：盲测 B27 的 14 个就是这样，原厂文件里也没有开窗。
    """
    found = set()
    for props in records:
        index = props.int("PRIMITIVEINDEX", -1)
        if not 0 <= index < len(pads):
            continue
        pad, n = pads[index], 0
        while f"SPM{n}.LAYER" in props:
            layer, n = layer_from_v7(props.text(f"SPM{n}.LAYER", cp)), n + 1
            if pad.mask is None or layer not in (35, 36, 37, 38):
                found.add(index)
                continue
            side = TOP_LAYER if layer in (35, 37) else BOTTOM_LAYER
            manual = pad.mask.paste_manual if layer in (35, 36) else pad.mask.solder_manual
            grown = pad.mask.paste if layer in (35, 36) else pad.mask.solder[0 if side == TOP_LAYER else 1]
            if not (manual and min(pad.copper_size(side, regions)) + 2 * grown <= 0):
                found.add(index)
    return tuple(sorted(found))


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


def _spread(items: list, layers: list[int]) -> int:
    """画在多层（Multi-Layer）上的走线、圆弧、填充、区域，每个信号层上都有一份铜。原来那条改到第一层，其余各层各加一条，返回有几条。
    禁止布线的、挖空铺铜的、板内开槽不是铜，不动。"""
    found = [o for o in items if o.layer == MULTI_LAYER and not o.keepout and not getattr(o, "kind", 0) and not getattr(o, "cutout", False) and getattr(o, "pad", None) is None]
    for o in found:
        items[o.index] = replace(o, layer=layers[0])
        items += [replace(o, index=len(items) + k, layer=layer) for k, layer in enumerate(layers[1:])]
    return len(found)


def _shelve(polygons: list[Polygon], *copper: list) -> None:
    """搁置的铺铜连同它的铜皮，改成不在任何一层上（加测 X52：两个铺铜都搁置着，原厂文件里没有它们）。"""
    shelved = {q.index for q in polygons if q.shelved}
    for q in shelved:
        polygons[q] = replace(polygons[q], layer=None)
    for items in copper if shelved else ():
        for o in [o for o in items if o.polygon in shelved]:
            items[o.index] = replace(o, layer=NO_LAYER)


def _pour_nets(polygons: list[Polygon], *lines: list) -> None:
    """铺铜画出来的线自己不写网络，网络记在铺铜上：网格状的（盲测 B2 有近五万条），还有“无填充”只画边框和热焊盘的（加测 X56）。"""
    for items in lines:
        for o in [o for o in items if o.net is None and o.polygon is not None and polygons[o.polygon].net is not None]:
            items[o.index] = replace(o, net=polygons[o.polygon].net)


def _via_stack(record: bytes, diameter: int) -> tuple[tuple[int, ...], frozenset[int]]:
    """过孔各层的直径，第 75 字节起 32 个 i32，第一个是顶层。都与 diameter 相同时返回空。

    另外返回直径为 0 的中间层：那一层上没有焊环（盲测 D39 的 759 个过孔就是这样去掉焊环的）。
    """
    sizes = struct.unpack_from("<32i", record, 75) if len(record) >= 203 and record[74] else ()  # 74 为 0 是各层相同
    bare = frozenset(n for n, size in enumerate(sizes, 1) if size <= 0 and TOP_LAYER < n < BOTTOM_LAYER)
    sizes = tuple(diameter if n in bare else size for n, size in enumerate(sizes, 1))
    return sizes if any(size != diameter for size in sizes) else (), bare


def _passed(start: int, end: int, stack: list[Layer]) -> tuple[int, ...]:
    """盲孔、埋孔经过的铜层，按叠层顺序。贯穿各层的返回空；起止层不在叠层里的也按通孔。"""
    ids = [l.id for l in stack]
    if start not in ids or end not in ids:
        return ()
    first, last = sorted((ids.index(start), ids.index(end)))
    return () if last - first == len(ids) - 1 else tuple(ids[first:last + 1])


def _hidden(record: bytes, base: int) -> frozenset[int]:
    """去掉了焊环的中间信号层。从 base 起每层一个字节，第一个是顶层（编号 1），1 表示去掉。"""
    return frozenset(n for n in range(2, 32) if record[base + n - 1] == 1) if len(record) >= base + 32 else frozenset()


def _region(index: int, s: bytes, cp: str, n_nets: int, n_comps: int, n_polys: int, n_pads: int) -> Region:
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
    pad = props.int("PADINDEX", 0) - 1  # 从 1 数起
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
        pad=pad if 0 <= pad < n_pads else None,
        forbids=props.int("KEEPOUTRESTRICTIONS", 0) & FORBID_ALL or FORBID_ALL,
    )


def _forbids(s: bytes, at: int) -> int:
    """走线、圆弧、填充的记录里，禁止布线的具体禁什么。旧版本的记录短，没有这个字节；为 0 的也当作全都禁。"""
    return (s[at] & FORBID_ALL if len(s) > at and s[2] & 0x02 else 0) or FORBID_ALL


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
                font=sub1[46:110].decode("utf-16-le", "replace").split("\0")[0] if flags and sub1[43] == 1 else "",
                bold=flags and sub1[44] != 0,
                italic=flags and sub1[45] != 0,
                # 110 反白、111 底边宽、132 对齐、230 固定大小的文字框：盲测 B1、B20、B27 的 48 条反白文字与原厂丝印一致
                inverted=flags and sub1[110] != 0,
                margin=struct.unpack_from("<i", sub1, 111)[0] if flags else 0,
                framed=len(sub1) > 230 and sub1[230] != 0,
                justification=sub1[132] if len(sub1) > 132 and 1 <= sub1[132] <= 9 else 3,
            )
        )
    return texts


_UNIT_NAMES = {"millimeters": ("mm", 0.0254), "centimeters": ("cm", 0.00254), "inches": ("in", 0.001), "mils": ("mil", 1.0)}  # 单位名和 1 mil 是多少


def _dimension(props: Props, cp: str, first: int) -> tuple[list[Track], Text | None] | None:
    """尺寸标注画出来的线和数值。文件里只存参数，Altium 输出时才画。只会横平竖直的线性标注（DIMENSIONKIND 为 1），别的返回 None。

    画法是用盲测 B5 的 4 个标注对着原厂丝印文件推出来的，位置都在 0.01 mil 以内：
    两条引出线从被标注的对象外面 10 mil 起，超出标注线 10 mil；箭头是两笔 60 × ±20 mil；标注线在文字处断开。
    """
    angle = props.float("ANGLE") % 360
    if props.int("DIMENSIONKIND") != 1 or props.int("REFERENCES_COUNT") != 2 or min(angle % 90, 90 - angle % 90) > 0.01:
        return None
    layer, upright = layer_from_v7(props.text("LAYER", cp)), 45 < angle % 180 < 135
    size = lambda key: props.length(key)
    ends = sorted((size(f"REFERENCE{k}POINTY"), size(f"REFERENCE{k}POINTX")) if upright else (size(f"REFERENCE{k}POINTX"), size(f"REFERENCE{k}POINTY")) for k in (0, 1))
    line, width = size("X1") if upright else size("Y1"), size("LINEWIDTH")
    low, high = (size("LX"), size("HX")) if upright else (size("LY"), size("HY"))
    side = 1 if line > ends[0][1] else -1  # 标注线在对象的哪一边
    outer = line + side * size("EXTENSIONPICKGAP")
    inner = low + width // 2 if side > 0 else high - width // 2  # 外接框的边就是引出线的起点
    along, gap = size("TEXT1Y") if upright else size("TEXT1X"), size("TEXTGAP") + size("TEXTLINEWIDTH")
    a, b = ends[0][0], ends[1][0]
    reach, half = size("ARROWSIZE"), size("ARROWSIZE") // 3
    strokes = [((a, line), (along - gap, line), width), ((a + b - along - gap, line), (b, line), width), ((a, inner), (a, outer), size("EXTENSIONLINEWIDTH")), ((b, inner), (b, outer), size("EXTENSIONLINEWIDTH"))]
    strokes += [((tip, line), (tip + sign * reach, line + up * half), size("ARROWLINEWIDTH")) for tip, sign in ((a, 1), (b, -1)) for up in (1, -1)]
    turn = (lambda p: (p[1], p[0])) if upright else (lambda p: p)
    tracks = [Track(first + k, None, layer, None, None, *turn(p), *turn(q), w, dimension=True) for k, (p, q, w) in enumerate(strokes) if w > 0]
    unit, scale = _UNIT_NAMES.get(props.text("TEXTDIMENSIONUNIT", cp).lower(), ("mil", 1.0))
    value = f"{(b - a) / UNITS_PER_MIL * scale:.{max(0, props.int('TEXTPRECISION', 2))}f}"
    shown = props.text("TEXTPREFIX", cp) + props.text("TEXTFORMAT", cp, "10").replace("10", value, 1).replace("mil", unit) + props.text("TEXTSUFFIX", cp)
    text = Text(-1, layer, None, size("TEXT1X"), size("TEXT1Y"), size("TEXTHEIGHT"), props.float("TEXT1ANGLE"), shown, False, False, "dimension", False,
                props.bool("TEXT1MIRROR"), size("TEXTLINEWIDTH"), 1 if props.bool("USETTFONTS") else 0)
    return tracks, text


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
            source_id=p.text("SOURCEUNIQUEID", cp),
        )
        for i, p in enumerate(comp_props)
    ]
    n_polys = len(records["Polygons6"]) if "Polygons6" in records else None
    regions = [
        _region(i, s, cp, n_nets, n_comps, n_polys or 0, len(records.get("Pads6", [])))
        for i, (s,) in enumerate(records.get("ShapeBasedRegions6", []))
    ]
    stack = [l.id for l in layers if not l.plane]
    custom: dict[int, list[tuple[int, int]]] = {}
    for r in regions:
        if r.pad is not None:
            custom.setdefault(r.pad, []).extend((layer, r.index) for layer in (stack if r.layer == MULTI_LAYER else [r.layer]))

    pads = []
    version = _format_version(cf)
    old = release(version) < 18  # 八边形焊盘的画法变了，见 OCTAGONS_CHANGED
    for i, subs in enumerate(records.get("Pads6", [])):
        where = f"Pads6 第 {i + 1} 条"
        s5, s6 = subs[4], subs[5]
        _need(s5, 63, where)
        # 只有放在 Multi-Layer 上的焊盘才钻孔。放在别的层上的，孔径字段可能还留着数，Altium 不钻
        hole = struct.unpack_from("<i", s5, 45)[0] if s5[0] == MULTI_LAYER else 0
        # sub6 在用到圆角、槽孔或分层尺寸时才有（长度 651、711、1131 等），前 596 字节的布局相同：
        #   262 孔形，263 槽长 i32，267 槽旋转 f64，275、403 起 32 层铜皮中心的 x、y 偏移，532 起 32 层替代形状，564 起 32 层圆角百分比
        alt = (s6[532], s6[532 + 31], s6[532 + 1]) if len(s6) >= 596 else (None, None, None)
        radius = (s6[564], s6[564 + 31], s6[564 + 1]) if len(s6) >= 596 else (0, 0, 0)
        hole_shape, slot_length, slot_rotation = "", 0, 0.0
        if hole > 0:
            hole_shape = HOLE_SHAPES.get(s6[262], f"code_{s6[262]}") if len(s6) >= 596 else "round"
            if hole_shape in ("slot", "square"):  # 长方孔也有长度（盲测 D22）
                slot_length = struct.unpack_from("<i", s6, 263)[0]
                slot_rotation = struct.unpack_from("<d", s6, 267)[0]
                if 0 < slot_length < hole:  # 长度填得比宽度小：钻出来是横过来的
                    hole, slot_length, slot_rotation = slot_length, hole, (slot_rotation + 90) % 360
        offsets = tuple(tuple(struct.unpack_from("<i", s6, base + 4 * k)[0] for base in (275, 403)) for k in (0, 1, 31)) if len(s6) >= 596 else ()
        shape_top, shape_bottom, shape_mid = _pad_shape(s5[49], alt[0]), _pad_shape(s5[51], alt[1]), _pad_shape(s5[50], alt[2])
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
                shape_mid=shape_mid,
                corner_radius=tuple(r if shape == "rounded_rect" else 0 for r, shape in zip(radius, (shape_top, shape_bottom, shape_mid))),
                hole_shape=hole_shape,
                slot_length=slot_length,
                slot_rotation=slot_rotation,
                stack_mode=s5[62],
                mask=_pad_mask(s5),
                offsets=offsets if any(map(any, offsets)) else (),
                hidden=_hidden(s6, 596) if hole > 0 else frozenset(),
                custom=tuple(custom.get(i, ())),
                regular_octagon=old,
                planes=struct.unpack_from("<H", s5, 94)[0] if len(s5) >= 96 else None,
            )
        )

    vias = []
    for i, (s,) in enumerate(records.get("Vias6", [])):
        where = f"Vias6 第 {i + 1} 条"
        _need(s, 31, where)
        x, y, diameter, hole = struct.unpack_from("<4i", s, 13)
        sizes, bare = _via_stack(s, diameter)
        vias.append(
            Via(i, _index(struct.unpack_from("<H", s, 3)[0], n_nets, "网络", where), x, y, diameter, hole, s[29], s[30],
                _index(struct.unpack_from("<H", s, 7)[0], n_comps, "器件", where), _via_mask(s), _hidden(s, 209) | bare, sizes, _passed(s[29], s[30], layers),
                struct.unpack_from("<H", s, 58)[0] if len(s) >= 60 else None)
        )
    if not any(o.planes for o in (*pads, *vias)):  # 焊盘、过孔都没有记过一次，是这个版本不记，不是全都不连
        pads, vias = ([replace(o, planes=None) for o in items] for items in (pads, vias))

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
                forbids=_forbids(s, 45),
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
                _forbids(s, 56),
            )
        )

    everywhere = _spread(tracks, stack) + _spread(arcs, stack)
    lost_dimensions = []
    for props in (Props(r) for r in records.get("Dimensions6", [])):
        layer = layer_from_v7(props.text("LAYER", cp))
        if layer is None or not (is_copper(layer) or 33 <= layer <= 38):
            continue  # 画在机械层、钻孔图上的不影响制造
        if props.int("DIMENSIONKIND", 0) == 8:
            continue  # 旧式的标注：线和数值另存成了普通的走线和文字（盲测 D12）
        drawn = _dimension(props, cp, len(tracks))
        if drawn is None:
            lost_dimensions.append((layer, props.length("X1"), props.length("Y1")))
            continue
        tracks += drawn[0]
        texts.append(replace(drawn[1], index=len(texts)))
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
                 keepout=bool(s[2] & 0x02), forbids=_forbids(s, 46))
        )
    if "Regions6" in records and len(records["Regions6"]) != len(regions):
        warnings.append(f"Regions6 有 {len(records['Regions6'])} 条，ShapeBasedRegions6 有 {len(regions)} 条，两者应当一一对应")
    _shelve(polygons, tracks, arcs, regions)
    _pour_nets(polygons, tracks, arcs)
    everywhere += _spread(fills, stack) + _spread(regions, stack)
    if everywhere and any(l.plane for l in layers):
        warnings.append(f"有 {everywhere} 个图元画在多层上，按每个信号层各有一份铜处理；内电层上会怎样没有核对过")
    unions = [
        SmartUnion(p.int("UNIONINDEX", 0), p.int("UNIONTYPE", 0), p.text("NETNAME", cp), layer_from_v7(p.text("LAYER", cp)))
        for p in (Props(r) for r in records.get("SmartUnions", []))
    ]
    openings = _copper_openings(records.get("ExtendedPrimitiveInformation", []), cp,
                                {"tracks": len(tracks), "arcs": len(arcs), "fills": len(fills), "regions": len(regions)}, warnings)
    odd_masks = _custom_masks([Props(r) for r in records.get("CustomMaskShapes", [])], pads, regions, cp)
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
        format_version=version,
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
        custom_mask_pads=odd_masks,
        lost_dimensions=tuple(lost_dimensions),
        fonts=FontSet(cf.get("EmbeddedFonts6/Data") or b"") if any(t.font_type == 1 for t in texts) else None,
        solder_mask=(_dielectric(board, "TOP", cp), _dielectric(board, "BOTTOM", cp)),
    )
