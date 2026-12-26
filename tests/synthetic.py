"""测试用的合成数据：最小的 CFB 文件，以及按读取器字段偏移构造的 PcbDoc 记录。

合成数据检查分帧、索引校验、编码选择等逻辑；字段偏移本身对不对，
由 tests/test_cases.py 在真实工程上核对。
"""

from __future__ import annotations

import math
import struct

ENDOFCHAIN, FREESECT, FATSECT, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
MIL = 10_000  # 内部单位


# ---- CFB ----


def _dirent(entry: dict) -> bytes:
    name = entry["name"].encode("utf-16-le") + b"\0\0"
    raw = bytearray(128)
    raw[: len(name)] = name
    struct.pack_into("<HBB3I", raw, 0x40, len(name), entry["type"], 1, entry["left"], entry["right"], entry["child"])
    struct.pack_into("<IQ", raw, 0x74, entry["start"], entry["size"])
    return bytes(raw)


def _empty_dirent() -> bytes:
    raw = bytearray(128)
    struct.pack_into("<3I", raw, 0x44, NOSTREAM, NOSTREAM, NOSTREAM)
    return bytes(raw)


def build_cfb(streams: dict[str, bytes], version: int = 3) -> bytes:
    """生成 CFB 文件。小于 4096 字节的流写进迷你流；兄弟节点用单链表串起来（读取器不要求红黑树）。

    普通扇区的顺序是：大流、迷你流容器、迷你 FAT、目录、FAT。
    """
    ss = 512 if version == 3 else 4096
    tree: dict = {}
    for path, data in streams.items():
        node = tree
        *dirs, leaf = path.split("/")
        for d in dirs:
            node = node.setdefault(d, {})
        node[leaf] = data
    entries = [dict(name="Root Entry", type=5, left=NOSTREAM, right=NOSTREAM, child=NOSTREAM, start=ENDOFCHAIN, size=0)]

    def add(node: dict) -> int:
        first, prev = NOSTREAM, None
        for name, value in node.items():
            index = len(entries)
            entry = dict(name=name, left=NOSTREAM, right=NOSTREAM, child=NOSTREAM, start=0, size=0)
            entries.append(entry)
            if isinstance(value, dict):
                entry["type"] = 1
                entry["child"] = add(value)
            else:
                entry["type"] = 2
                entry["data"] = value
            if prev is None:
                first = index
            else:
                entries[prev]["right"] = index
            prev = index
        return first

    entries[0]["child"] = add(tree)

    sectors: list[bytes] = []
    fat: list[int] = []

    def alloc(blob: bytes) -> int:
        if not blob:
            return ENDOFCHAIN
        n = -(-len(blob) // ss)
        start = len(sectors)
        for i in range(n):
            sectors.append(blob[i * ss : (i + 1) * ss].ljust(ss, b"\0"))
            fat.append(start + i + 1 if i < n - 1 else ENDOFCHAIN)
        return start

    mini, minifat = bytearray(), []
    for entry in entries:
        if entry["type"] != 2:
            continue
        data = entry["data"]
        entry["size"] = len(data)
        if not data:
            entry["start"] = ENDOFCHAIN
        elif len(data) >= 4096:
            entry["start"] = alloc(data)
        else:
            n, first = -(-len(data) // 64), len(mini) // 64
            entry["start"] = first
            minifat += [first + i + 1 for i in range(n - 1)] + [ENDOFCHAIN]
            mini += data.ljust(n * 64, b"\0")
    entries[0]["start"] = alloc(bytes(mini))
    entries[0]["size"] = len(mini)
    minifat_start = alloc(struct.pack(f"<{len(minifat)}I", *minifat)) if minifat else ENDOFCHAIN
    n_minifat = -(-len(minifat) * 4 // ss)
    dir_blob = b"".join(_dirent(e) for e in entries) + _empty_dirent() * ((-len(entries)) % (ss // 128))
    dir_start = alloc(dir_blob)

    per_fat = ss // 4
    n_fat = 1
    while n_fat * per_fat < len(sectors) + n_fat:
        n_fat += 1
    assert n_fat <= 109
    fat_start = len(sectors)
    fat += [FATSECT] * n_fat
    fat += [FREESECT] * (n_fat * per_fat - len(fat))
    fat_raw = struct.pack(f"<{len(fat)}I", *fat)
    sectors += [fat_raw[i * ss : (i + 1) * ss] for i in range(n_fat)]

    header = bytearray(512)
    header[:8] = SIGNATURE
    struct.pack_into("<5H", header, 0x18, 0x3E, version, 0xFFFE, 9 if version == 3 else 12, 6)
    struct.pack_into(
        "<9I",
        header,
        0x28,
        len(dir_blob) // ss if version == 4 else 0,
        n_fat,
        dir_start,
        0,
        4096,
        minifat_start,
        n_minifat,
        ENDOFCHAIN,
        0,
    )
    struct.pack_into("<109I", header, 0x4C, *(list(range(fat_start, fat_start + n_fat)) + [FREESECT] * (109 - n_fat)))
    return bytes(header).ljust(ss, b"\0") + b"".join(sectors)


def directory_offset(data: bytes, index: int) -> int:
    """第 index 个目录项在文件里的偏移（目录只占一个扇区时）。"""
    sector_size = 1 << struct.unpack_from("<H", data, 0x1E)[0]
    first_dir = struct.unpack_from("<I", data, 0x30)[0]
    return (first_dir + 1) * sector_size + index * 128


def fat_offset(data: bytes, sector: int) -> int:
    """普通扇区 sector 在 FAT 里的表项偏移（FAT 只占一个扇区时）。"""
    sector_size = 1 << struct.unpack_from("<H", data, 0x1E)[0]
    fat_sector = struct.unpack_from("<I", data, 0x4C)[0]
    return (fat_sector + 1) * sector_size + sector * 4


# ---- PcbDoc 记录 ----


def u32(value: int) -> bytes:
    return struct.pack("<I", value)


def codepoints(text: str) -> str:
    """UNICODE__ 字段的写法：逗号分隔的 UTF-16 码元。"""
    raw = text.encode("utf-16-le")
    return ",".join(str(u) for u in struct.unpack(f"<{len(raw) // 2}H", raw))


def prop_record(pairs: dict[str, str | bytes], prefix: bytes = b"") -> bytes:
    body = b"".join(
        b"|" + key.encode("latin-1") + b"=" + (value if isinstance(value, bytes) else value.encode("latin-1"))
        for key, value in pairs.items()
    )
    body += b"\0"
    return prefix + u32(len(body)) + body


def binary_record(record_type: int, *subs: bytes) -> bytes:
    return bytes([record_type]) + b"".join(u32(len(s)) + s for s in subs)


def pad_sub6(*, hole_shape: int = 0, slot_length: int = 0, slot_rotation: float = 0.0, alt_shape: int = 1, radius: int = 0, offset: tuple[int, int] = (0, 0),
             hidden: tuple[int, ...] = ()) -> bytes:
    """Pads6 子记录 6（651 字节）：孔形 @262、槽长 @263、槽旋转 @267、32 层铜皮中心的偏移 @275 和 @403、32 层替代形状 @532、32 层圆角百分比 @564、
    32 层去掉焊环的标志 @596。hidden 是去掉了焊环的层编号。"""
    s6 = bytearray(651)
    struct.pack_into("<32i", s6, 275, *[offset[0]] * 32)
    struct.pack_into("<32i", s6, 403, *[offset[1]] * 32)
    for layer in hidden:
        s6[595 + layer] = 1
    s6[262] = hole_shape
    struct.pack_into("<i", s6, 263, slot_length)
    struct.pack_into("<d", s6, 267, slot_rotation)
    s6[532:564] = bytes([alt_shape]) * 32
    s6[564:596] = bytes([radius]) * 32
    return bytes(s6)


def pad_record(
    name: str, *, net: int, component: int, x: int, y: int, hole: int = 0, layer: int = 1,
    shape: int = 2, size: tuple[int, int] = (20 * MIL, 24 * MIL), rotation: float = 90.0, sub6: bytes = b"",
    solder: int | None = None, solder_bottom: int | None = None, paste: int | None = None, tent: int = 0, from_hole: bool = False, planes: int = 0xFFFF,
    stored: tuple[int, int] | None = None,
) -> bytes:
    """solder、paste 给出手动的阻焊、锡膏扩展，不给时按规则；stored 是按规则、Altium 已经算好存下的（阻焊, 锡膏）扩展；solder_bottom 让底面与顶面分开；tent 0x20 为顶面盖油，0x40 为底面；from_hole：阻焊扩展从孔边算起。planes：连着哪几个内电层，一位一层。"""
    s5 = bytearray(185)
    struct.pack_into("<H", s5, 94, planes)
    s5[0], s5[1] = layer, 0x0C | tent
    struct.pack_into("<2i", s5, 86, paste or 0, solder or 0)
    s5[101], s5[102] = (0 if paste is None else 2), (0 if solder is None else 2)
    if stored is not None:
        struct.pack_into("<2i", s5, 86, stored[1], stored[0])
        s5[101], s5[102] = 1, 1
    s5[120] = int(solder_bottom is not None)
    struct.pack_into("<i", s5, 121, (solder or 0) if solder_bottom is None else solder_bottom)
    s5[125] = int(from_hole)
    struct.pack_into("<H", s5, 3, net)
    struct.pack_into("<H", s5, 7, component)
    struct.pack_into("<2i", s5, 13, x, y)
    for offset in (21, 29, 37):  # 顶层、中间层、底层尺寸
        struct.pack_into("<2i", s5, offset, *size)
    struct.pack_into("<i", s5, 45, hole)
    s5[49] = s5[50] = s5[51] = shape  # 1 圆形，2 矩形
    struct.pack_into("<d", s5, 52, rotation)
    s5[60] = 1  # 金属化
    name_bytes = name.encode("latin-1")
    return binary_record(0x02, bytes([len(name_bytes)]) + name_bytes, b"", b"", b"", bytes(s5), sub6)


def via_record(*, net: int, x: int, y: int, diameter: int, hole: int, component: int = 0xFFFF,
               solder: tuple[int, int] | None = None, tent: int = 0, hidden: tuple[int, ...] = (), stack: tuple[int, ...] = (), span: tuple[int, int] = (1, 32),
               from_hole: bool = False, table: int = 0, planes: int = 0xFFFF, stored: int | None = None) -> bytes:
    """from_hole：阻焊扩展从孔边算起。table：第 246 字节起那段各层的直径有几条，每条 9 个字节，后面的内容跟着往后挪。"""
    s = bytearray(321)
    struct.pack_into("<H", s, 58, planes)
    s[74] = 2 if stack else 0  # 各层的直径可以不同
    struct.pack_into("<32i", s, 75, *(stack or [diameter] * 32))
    for layer in hidden:  # 去掉了焊环的层
        s[208 + layer] = 1
    s[1] = 0x0C | tent
    s[66] = 0 if solder is None else 2
    if stored is not None:  # 按规则，Altium 已经算好存下的
        struct.pack_into("<i", s, 54, stored)
        s[66] = 1
    if solder is not None:
        struct.pack_into("<i", s, 54, solder[0])
        s[241] = int(solder[0] != solder[1])
        struct.pack_into("<i", s, 242, solder[1])
    struct.pack_into("<3H", s, 3, net, 0xFFFF, component)
    struct.pack_into("<4i", s, 13, x, y, diameter, hole)
    s[29], s[30] = span
    s[254], s[258] = 42, int(from_hole)
    if table:
        struct.pack_into("<2I", s, 246, table, 9)
        s[254:254] = b"".join(struct.pack("<Iib", 0x01800004, diameter, 0) for _ in range(table))
    return binary_record(0x03, bytes(s))


def track_record(*, net: int, layer: int, start: tuple[int, int], end: tuple[int, int], width: int, polygon: int = 0xFFFF,
                 keepout: bool = False) -> bytes:
    s = bytearray(49)
    s[0] = layer
    s[2] = 0x02 if keepout else 0
    struct.pack_into("<3H", s, 3, net, polygon, 0xFFFF)
    struct.pack_into("<5i", s, 13, *start, *end, width)
    return binary_record(0x04, bytes(s))


def arc_record(*, net: int, layer: int, center: tuple[int, int], radius: int, angles: tuple[float, float], width: int) -> bytes:
    s = bytearray(60)
    s[0] = layer
    struct.pack_into("<3H", s, 3, net, 0xFFFF, 0xFFFF)
    struct.pack_into("<3i", s, 13, *center, radius)
    struct.pack_into("<2d", s, 25, *angles)
    struct.pack_into("<i", s, 41, width)
    return binary_record(0x01, bytes(s))


def text_record(legacy: bytes, *, wide_index: int | None, component: int = 0xFFFF, designator: bool = False,
                layer: int = 33, mirrored: bool = False, stroke: int = 10 * MIL, font: int = 0, family: str = "", bold: bool = False,
                inverted: bool = False, margin: int = 0, framed: bool = False, justification: int = 0, box: tuple[int, int] = (0, 0)) -> bytes:
    s = bytearray(252 if wide_index is not None else 40)
    s[0] = layer  # 默认顶层丝印
    struct.pack_into("<H", s, 7, component)
    struct.pack_into("<3i", s, 13, 100 * MIL, 200 * MIL, 60 * MIL)
    struct.pack_into("<d", s, 27, 0.0)
    s[35] = int(mirrored)
    struct.pack_into("<i", s, 36, stroke)
    if wide_index is not None:
        s[41] = int(designator)
        s[43], s[44] = font, int(bold)
        name = family.encode("utf-16-le")
        s[46 : 46 + len(name)] = name
        s[110], s[132], s[230] = int(inverted), justification, int(framed)
        struct.pack_into("<i", s, 111, margin)
        struct.pack_into("<I", s, 115, wide_index)
        struct.pack_into("<2i", s, 124, *box)
    return binary_record(0x05, bytes(s), bytes([len(legacy)]) + legacy)


def wide_strings(entries: list[tuple[int, str]]) -> bytes:
    out = b""
    for index, text in entries:
        data = text.encode("utf-16-le") + b"\0\0"
        out += struct.pack("<II", index, len(data)) + data
    return out


def region_record(outline, *, layer: int = 1, net: int = 0xFFFF, polygon: int = 0xFFFF, component: int = 0xFFFF,
                  holes=(), keepout: bool = False, kind: int = 0, shape_based: bool = True, pad: int | None = None) -> bytes:
    """区域记录。outline 的元素是 (x, y)，或带圆弧的 (x, y, arc, cx, cy, radius, start, end)。
    shape_based 为真时按 ShapeBasedRegions6 写（37 字节一个顶点，末尾重复第一个），否则按 Regions6 写（双精度）。
    """
    props = (f"|V7_LAYER=TOP|NAME= |KIND={kind}|SUBPOLYINDEX=-1|UNIONINDEX=0|ARCRESOLUTION=0.5mil"
             f"|ISSHAPEBASED={'TRUE' if shape_based else 'FALSE'}|CAVITYHEIGHT=0mil" + (f"|PADINDEX={pad + 1}" if pad is not None else "") + "\0").encode("ascii")
    head = bytearray(18)
    head[0], head[1], head[2] = layer, 0x0C, 0x02 if keepout else 0
    struct.pack_into("<3H", head, 3, net, polygon, component)
    head[9:13] = b"\xff" * 4
    struct.pack_into("<H", head, 14, len(holes))
    # 统一成 (arc, x, y, cx, cy, radius, start, end)，与记录里的字段顺序一致
    vertices = [(v[2], v[0], v[1], *v[3:]) if len(v) == 8 else (False, v[0], v[1], 0, 0, 0, 0.0, 0.0) for v in outline]
    body = bytes(head) + u32(len(props)) + props + u32(len(vertices))
    if shape_based:
        for arc, x, y, cx, cy, r, start, end in vertices + vertices[:1]:
            body += struct.pack("<B5i2d", int(arc), x, y, cx, cy, r, start, end)
    else:
        body += b"".join(struct.pack("<2d", v[1], v[2]) for v in vertices)
    for hole in holes:
        body += u32(len(hole)) + b"".join(struct.pack("<2d", x, y) for x, y in hole)
    return binary_record(0x0B, body)


def fill_record(*, layer: int, x1: int, y1: int, x2: int, y2: int, rotation: float = 0.0, net: int = 0xFFFF, component: int = 0xFFFF,
                keepout: bool = False) -> bytes:
    s = bytearray(50)
    s[0] = layer
    s[2] = 0x02 if keepout else 0
    struct.pack_into("<3H", s, 3, net, 0xFFFF, component)
    struct.pack_into("<4i", s, 13, x1, y1, x2, y2)
    struct.pack_into("<d", s, 29, rotation)
    return binary_record(0x06, bytes(s))


def storage(name: str, records: list[bytes]) -> dict[str, bytes]:
    return {f"{name}/Header": u32(len(records)), f"{name}/Data": b"".join(records)}


RESISTOR_DESCRIPTION = "电阻 10kΩ"


def sample_pcbdoc(**replace: bytes) -> dict[str, bytes]:
    """一块合成板：顶层、内电层 1（GND Plane）、底层；器件 R1；网络 GND、VCC；
    一个不属于器件的安装孔焊盘、一个过孔、一条走线、一条内电层边界线、一段圆弧、两段文字。
    关键字参数按流路径替换内容，例如 sample_pcbdoc(**{"Vias6/Header": u32(5)})。
    """
    board = prop_record(
        {
            "LAYER1NAME": "Top",
            "LAYER1NEXT": "39",
            "LAYER1COPTHICK": "1.4mil",
            "LAYER39NAME": "GND Plane",
            "LAYER39NEXT": "32",
            "LAYER39COPTHICK": "0.7mil",
            "LAYER32NAME": "Bottom",
            "LAYER32NEXT": "0",
            "LAYER32COPTHICK": "1.4mil",
            "VX0": "0mil",
            "VY0": "0mil",
            "VX1": "2000mil",
            "VY1": "0mil",
            "VX2": "2000mil",
            "VY2": "25.4mm",
            "VX3": "0mil",
            "VY3": "1000mil",
            "ORIGINX": "100mil",
            "ORIGINY": "50mil",
        }
    )
    component = prop_record(
        {
            "SOURCEDESIGNATOR": "R1",
            "PATTERN": "R0402",
            "LAYER": "TOP",
            "X": "1000mil",
            "Y": "500mil",
            "ROTATION": "90.000",
            "NAMEON": "TRUE",
            "COMMENTON": "FALSE",
            "SOURCEDESCRIPTION": RESISTOR_DESCRIPTION.encode("gbk"),
            "UNICODE": "EXISTS",
            "UNICODE__SOURCEDESCRIPTION": codepoints(RESISTOR_DESCRIPTION),
        }
    )
    streams: dict[str, bytes] = {"FileHeader": u32(19) + "PCB 5.0 Bi".encode("utf-16-le")}
    streams.update(storage("Board6", [board]))
    streams.update(storage("Nets6", [prop_record({"NAME": "GND"}), prop_record({"NAME": "VCC"})]))
    streams.update(storage("Components6", [component]))
    streams.update(
        storage(
            "Pads6",
            [
                pad_record("1", net=0, component=0, x=980 * MIL, y=500 * MIL),
                pad_record("2", net=1, component=0, x=1020 * MIL, y=500 * MIL),
                pad_record("MH", net=0xFFFF, component=0xFFFF, x=100 * MIL, y=100 * MIL, hole=100 * MIL, layer=74),
            ],
        )
    )
    streams.update(storage("Vias6", [via_record(net=0, x=1500 * MIL, y=500 * MIL, diameter=24 * MIL, hole=12 * MIL)]))
    streams.update(
        storage(
            "Tracks6",
            [
                track_record(net=1, layer=1, start=(1020 * MIL, 500 * MIL), end=(1500 * MIL, 800 * MIL), width=10 * MIL),
                track_record(net=0xFFFF, layer=39, start=(20 * MIL, 20 * MIL), end=(1980 * MIL, 20 * MIL), width=20 * MIL, polygon=0xFFFE),
            ],
        )
    )
    streams.update(
        storage("Arcs6", [arc_record(net=0, layer=32, center=(1500 * MIL, 500 * MIL), radius=50 * MIL, angles=(0.0, 180.0), width=8 * MIL)])
    )
    streams.update(
        storage(
            "Texts6",
            [
                text_record(b"R1", wide_index=0, component=0, designator=True),
                text_record("排针".encode("gbk"), wide_index=1, layer=34, mirrored=True, stroke=4 * MIL, font=1),
            ],
        )
    )
    streams["WideStrings6/Header"] = u32(2)
    streams["WideStrings6/Data"] = wide_strings([(0, "R1"), (1, "排针")])
    rules = [
        {"NAME": "Width", "RULEKIND": "Width", "ENABLED": "TRUE", "PRIORITY": "1", "SCOPE1EXPRESSION": "All",
         "MINLIMIT": "6mil", "MAXLIMIT": "50mil", "PREFEREDWIDTH": "10mil", "SELECTION": "FALSE"},
        {"NAME": "GND gap", "RULEKIND": "Clearance", "ENABLED": "FALSE", "PRIORITY": "2", "SCOPE1EXPRESSION": "All",
         "SCOPE2EXPRESSION": "InNet('GND')", "GAP": "8mil"},
    ]
    streams.update(storage("Rules6", [prop_record(r, prefix=b"\x06\x00") for r in rules]))
    classes = [
        {"NAME": "All Nets", "KIND": "0", "SUPERCLASS": "TRUE"},
        {"NAME": "Power", "KIND": "0", "SUPERCLASS": "FALSE", "M0": "GND", "M1": "VCC"},
        {"NAME": "Inside Board Components", "KIND": "1", "M0": "R1"},
    ]
    streams.update(storage("Classes6", [prop_record(c) for c in classes]))
    streams.update(storage("DifferentialPairs6", [prop_record({"NAME": "PAIR", "POSITIVENETNAME": "VCC", "NEGATIVENETNAME": "GND"})]))
    streams.update(
        storage("FileVersionInfo", [prop_record({"COUNT": "2", "VER0": codepoints("Release 17.1"), "VER1": codepoints("Release 20.0")})])
    )
    streams.update(replace)
    return streams


def parts_pcbdoc(parts: list[tuple[str, str, dict[str, str | None]]], **replace: bytes) -> dict[str, bytes]:
    """合成板上的器件换成给定的几个，横着排开。parts 的每项是 (位号, 在原理图上的编号, {焊盘: 网络})。"""
    nets = list(dict.fromkeys(["GND", "VCC", *(net for _, _, pads in parts for net in pads.values() if net)]))
    at = lambda k: (200 + 150 * k) * MIL
    rows = [{"SOURCEDESIGNATOR": name, "PATTERN": f"PKG{len(pads)}", "LAYER": "TOP", "X": f"{200 + 150 * k}mil", "Y": "700mil", "ROTATION": "0", "NAMEON": "TRUE", "COMMENTON": "FALSE", "SOURCEUNIQUEID": uid,
             "SOURCELIBREFERENCE": "RES"} for k, (name, uid, pads) in enumerate(parts)]
    pads = [pad_record(number, net=nets.index(net) if net else 0xFFFF, component=k, x=at(k), y=(700 - 40 * j) * MIL, rotation=0) for k, (_, _, found) in enumerate(parts) for j, (number, net) in enumerate(found.items())]
    streams = sample_pcbdoc()
    streams.update({**storage("Nets6", [prop_record({"NAME": n}) for n in nets]), **storage("Components6", [prop_record(r) for r in rows]), **storage("Pads6", pads), **storage("Texts6", []),
                    "WideStrings6/Header": u32(0), "WideStrings6/Data": b"", **replace})
    return streams


# ---- 制造文件（与 sample_pcbdoc 对应） ----

INCH = 1000 * MIL

# (x, y, 孔径, 是否金属化)：过孔 #1 和安装孔焊盘 MH
SAMPLE_HOLES = [(1500 * MIL, 500 * MIL, 12 * MIL, True), (100 * MIL, 100 * MIL, 100 * MIL, True)]
# 闪光：(x, y, 孔径)。焊盘都是 20 × 24 mil 的矩形、旋转 90°，所以孔径是 24 × 20 mil；过孔直径 24 mil
PAD_APERTURE, VIA_APERTURE = "R,0.02400X0.02000", "C,0.02400"
# 顶层：R1 的两个贴片焊盘、MH、过孔；底层：MH、过孔
SAMPLE_TOP = [
    (980 * MIL, 500 * MIL, PAD_APERTURE),
    (1020 * MIL, 500 * MIL, PAD_APERTURE),
    (100 * MIL, 100 * MIL, PAD_APERTURE),
    (1500 * MIL, 500 * MIL, VIA_APERTURE),
]
SAMPLE_BOTTOM = [(100 * MIL, 100 * MIL, PAD_APERTURE), (1500 * MIL, 500 * MIL, VIA_APERTURE)]
# 顶层的一条走线，底层的一段半圆弧
SAMPLE_TOP_STROKES = [([(1020 * MIL, 500 * MIL), (1500 * MIL, 800 * MIL)], "C,0.01000")]
SAMPLE_BOTTOM_STROKES = [([(1500 * MIL + round(50 * MIL * math.cos(math.radians(a))), 500 * MIL + round(50 * MIL * math.sin(math.radians(a)))) for a in range(0, 181, 2)], "C,0.00800")]
SAMPLE_OUTLINE = [(0, 0), (2000 * MIL, 0), (2000 * MIL, 1000 * MIL), (0, 1000 * MIL), (0, 0)]


def excellon_text(holes, offset=(0, 0), zeros: str = "LZ", digits: tuple[int, int] = (2, 5)) -> str:
    """Altium 风格的 Excellon：英寸，按 zeros 省略零。坐标先减去 offset，模拟不同的坐标原点。"""
    n_int, n_dec = digits

    def num(value: int) -> str:
        inches = value / INCH
        body = f"{abs(inches):0{n_int + n_dec + 1}.{n_dec}f}".replace(".", "")
        body = body.rstrip("0") if zeros == "LZ" else body.lstrip("0")
        return ("-" if inches < 0 else "") + (body or "0")

    tools: dict[tuple[int, bool], int] = {}
    for _, _, diameter, plated in holes:
        tools.setdefault((diameter, plated), len(tools) + 1)
    lines = ["M48", f";FILE_FORMAT={n_int}:{n_dec}", f"INCH,{zeros}"]
    for plated in (True, False):
        defs = [(t, d) for (d, p), t in tools.items() if p == plated]
        if defs:
            lines.append(";TYPE=PLATED" if plated else ";TYPE=NON_PLATED")
            lines += [f"T{t}F00S00C{d / INCH:.5f}" for t, d in defs]
    lines.append("%")
    for (diameter, plated), tool in tools.items():
        lines.append(f"T{tool:02d}")
        lines += [f"X{num(x - offset[0])}Y{num(y - offset[1])}" for x, y, d, p in holes if (d, p) == (diameter, plated)]
    lines.append("M30")
    return "\n".join(lines) + "\n"


def gerber_text(flashes=(), path=(), offset=(0, 0), file_function: str = "", regions=(), strokes=()) -> str:
    """RS-274X / X2：英寸，2.5 格式。flashes 为 (x, y, 孔径定义)，path 为一条连续折线（例如板框），
    regions 为 (顶点列表, 是否暗极性) 的 G36/G37 区域，strokes 为 (折线的顶点, 孔径定义)，例如走线。
    """

    def xy(x: int, y: int) -> str:
        return f"X{round((x - offset[0]) / INCH * 1e5)}Y{round((y - offset[1]) / INCH * 1e5)}"

    apertures = {d: 20 + n for n, d in enumerate(dict.fromkeys([*(f[2] for f in flashes), *(d for _, d in strokes)]))}
    lines = [f"%TF.FileFunction,{file_function}*%"] if file_function else []
    lines += ["%FSLAX25Y25*%", "%MOIN*%", "%ADD11C,0.00100*%"]
    lines += [f"%ADD{code}{definition}*%" for definition, code in apertures.items()]
    lines += ["G01*", "G75*"]
    for x, y, definition in flashes:
        lines += [f"D{apertures[definition]}*", xy(x, y) + "D03*"]
    for points, code in [(path, 11)] * bool(path) + [(points, apertures[definition]) for points, definition in strokes]:
        lines += [f"D{code}*", xy(*points[0]) + "D02*"]
        lines += [xy(x, y) + "D01*" for x, y in points[1:]]
    for points, dark in regions:
        lines += ["%LPD*%" if dark else "%LPC*%", "G36*", xy(*points[0]) + "D02*"]
        lines += [xy(x, y) + "D01*" for x, y in points[1:]] + [xy(*points[0]) + "D01*", "G37*"]
    if regions:
        lines.append("%LPD*%")
    lines.append("M02*")
    return "\n".join(lines) + "\n"


# ---- 原理图 ----


def schdoc(records: list[dict], images: dict[str, bytes] | None = None, setup: dict | None = None, extra: list[dict] = ()) -> bytes:
    """一张原理图。每条记录是 {字段: 值}，owner 写成前面某条记录在列表里的序号，由这里换算（最前面有一条图纸设置）。
    extra 是 Additional 流里的记录（线束等），owner 是在 extra 里的序号。"""
    import zlib

    frame = lambda kind, raw: struct.pack("<I", kind << 24 | len(raw)) + raw

    def text(record: dict) -> bytes:
        out = b""
        for key, value in record.items():
            if key == "owner":
                key, value = "OwnerIndex", value + 1
            raw = value if isinstance(value, bytes) else str(value).encode("utf-8")
            if isinstance(value, str) and not raw.isascii():  # 新版本存两份，旧版本只有 8 位的那份（直接给字节）
                out += b"|%UTF8%" + key.encode() + b"=" + raw + b"||"
                raw = raw.decode("utf-8").encode("gbk", "replace")
            out += b"|" + key.encode() + b"=" + raw
        return out + b"\0"

    header = {"HEADER": "Protel for Windows - Schematic Capture Binary File Version 5.0", "Weight": len(records) + 1, "UniqueID": "SHEETUID"}
    sheet = {"RECORD": 31, "FontIdCount": 2, "Size1": 10, "FontName1": "Times New Roman", "Size2": 12, "FontName2": "Arial", "Bold2": "T", "BorderOn": "T", "SheetStyle": 0, **(setup or {})}
    storage = frame(0, b"|HEADER=Icon storage\0")
    for name, data in (images or {}).items():
        packed = zlib.compress(data)
        storage += frame(1, b"\xd0" + bytes([len(name)]) + name.encode() + struct.pack("<I", len(packed)) + packed)
    more = [{**{k: v for k, v in r.items() if k != "owner"}, **({"OwnerIndexAdditionalList": "T"} | ({"OwnerIndex": r["owner"]} if r["owner"] else {}) if "owner" in r else {})} for r in extra]  # 属于第 0 条的不写 OwnerIndex
    return build_cfb({"FileHeader": b"".join(frame(0, text(r)) for r in (header, sheet, *records)), "Storage": storage, "Additional": b"".join(frame(0, text(r)) for r in (header, *more))})


def sch_part(designator: str, x: float, y: float, pins: list[tuple[str, float, float, int]], uid: str, *, first: int, library: str = "RES", rotation: int = 0, mirrored: bool = False, part: int = 1,
             parts: int = 1, comment: str = "10K", parameters: dict | None = None, drawings: list[dict] = ()) -> list[dict]:
    """一个器件的记录。pins 的每项是 (引脚号, 靠器件一头的 X、Y, 方向)，坐标是图上的，长度 10。first 是它在列表里的序号。"""
    records = [{"RECORD": 1, "LibReference": library, "ComponentDescription": "电阻", "PartCount": parts + 1, "DisplayModeCount": 1, "OwnerPartId": -1, "Location.X": x, "Location.Y": y,
                "Orientation": rotation // 90, **({"IsMirrored": "T"} if mirrored else {}), "CurrentPartId": part, "UniqueID": uid}]
    records += [{"RECORD": 2, "owner": first, "OwnerPartId": part, "Electrical": 4, "PinConglomerate": direction // 90 | 0x38, "PinLength": 10, "Location.X": px, "Location.Y": py, "Name": f"P{number}",
                 "Designator": number} for number, px, py, direction in pins]
    records += [{**d, "owner": first} for d in drawings]
    records.append({"RECORD": 34, "owner": first, "OwnerPartId": -1, "Location.X": x, "Location.Y": y + 10, "Color": 8388608, "FontID": 1, "Text": designator, "Name": "Designator"})
    for name, value in {"Comment": comment, **(parameters or {})}.items():
        records.append({"RECORD": 41, "owner": first, "OwnerPartId": -1, "Location.X": x, "Location.Y": y - 10, "FontID": 1, "Text": value, "Name": name, **({} if name == "Comment" else {"IsHidden": "T"})})
    return records


def sch_wire(*points: tuple[float, float]) -> dict:
    return {"RECORD": 27, "OwnerPartId": -1, "LineWidth": 1, "Color": 8388608, "LocationCount": len(points)} | {f"{axis}{k}": v for k, p in enumerate(points, 1) for axis, v in zip("XY", p)}


def sch_bus(*points: tuple[float, float]) -> dict:
    return sch_wire(*points) | {"RECORD": 26, "LineWidth": 2}


def sch_label(x: float, y: float, text: str) -> dict:
    return {"RECORD": 25, "OwnerPartId": -1, "Location.X": x, "Location.Y": y, "Text": text, "FontID": 1, "Color": 128}


def sch_power(x: float, y: float, net: str, style: int = 2, rotation: int = 90) -> dict:
    return {"RECORD": 17, "OwnerPartId": -1, "Location.X": x, "Location.Y": y, "Style": style, "Orientation": rotation // 90, "Text": net, "ShowNetName": "T", "FontID": 1, "Color": 128}


def sch_port(x: float, y: float, name: str, io: int = 0, width: float = 50) -> dict:
    return {"RECORD": 18, "OwnerPartId": -1, "Location.X": x, "Location.Y": y, "Width": width, "Height": 10, "IOType": io, "Name": name, "FontID": 1, "AreaColor": 0x80FFFF, "TextColor": 128}


def sch_symbol(x: float, y: float, name: str, file: str, uid: str, entries: list[tuple[str, int, float]], *, first: int, size: tuple[float, float] = (100, 60)) -> list[dict]:
    """图纸符号。entries 的每项是 (名称, 哪一边, 离上边几个 10)。"""
    records = [{"RECORD": 15, "Location.X": x, "Location.Y": y, "XSize": size[0], "YSize": size[1], "UniqueID": uid, "IsSolid": "T", "AreaColor": 0xB0FFB0},
               {"RECORD": 32, "owner": first, "Text": name, "Location.X": x, "Location.Y": y + 10, "FontID": 1}, {"RECORD": 33, "owner": first, "Text": file, "Location.X": x, "Location.Y": y, "FontID": 1}]
    return records + [{"RECORD": 16, "owner": first, "Name": entry, "Side": side, "DistanceFromTop": down, "TextFontID": 1} for entry, side, down in entries]


def sch_mapped(first: int, footprint: str, pads: dict[str, list[str]], current: bool = True) -> list[dict]:
    """器件的一个封装，带引脚对应表。first 是器件的序号；这几条接在器件的记录后面，at 由调用的人算好。"""
    return [{"RECORD": 45, "ModelName": footprint, "ModelType": "PCBLIB", **({"IsCurrent": "T"} if current else {})}, {"RECORD": 46},
            *({"RECORD": 47, "DesIntf": pin, "DesImpCount": len(found), **{f"DesImp{k}": n for k, n in enumerate(found)}} for pin, found in pads.items())]


def with_footprint(records: list[dict], first: int, *models: tuple[str, dict[str, list[str]], bool]) -> list[dict]:
    """给 sch_part 的记录加上封装：每项是 (名称, {引脚号: [焊盘号]}, 是不是当前用的)。"""
    records = [*records, {"RECORD": 44, "owner": first}]
    group = first + len(records) - 1
    for name, pads, current in models:
        model, table, *rows = sch_mapped(first, name, pads, current)
        at = first + len(records)
        records += [{**model, "owner": group}, {**table, "owner": at}, *({**row, "owner": at + 1} for row in rows)]
    return records


def sch_harness(x: float, y: float, entries: list[tuple[str, float]], *, first: int, kind: str = "SPI", size: tuple[float, float] = (50, 60), side: int = 0, position: float = 30) -> list[dict]:
    """线束连接器，写在 Additional 流里。entries 是 (名称, 离上边几个 10)，在接线束的一边的对面。"""
    return [{"RECORD": 215, "Location.X": x, "Location.Y": y, "XSize": size[0], "YSize": size[1], "PrimaryConnectionPosition": position, **({"HarnessConnectorSide": side} if side else {}), "AreaColor": 0xFBF2ED, "Color": 0xC99F8F},
            *({"RECORD": 216, "owner": first, "Name": name, "Side": 1 - side, "DistanceFromTop": int(down), "DistanceFromTop_Frac1": round(down % 1 * 1_000_000), "TextFontID": 1} for name, down in entries),
            {"RECORD": 217, "owner": first, "Text": kind, "Location.X": x, "Location.Y": y, "FontID": 1}]


def sch_cable(*points: tuple[float, float]) -> dict:
    return sch_wire(*points) | {"RECORD": 218, "LineWidth": 2}
