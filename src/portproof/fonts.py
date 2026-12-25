"""TrueType 文字的字形，取自嵌在 PcbDoc 里的字体（EmbeddedFonts6），电脑上不用装。

嘉立创EDA 的文字换成了自己的默认字体，丝印上只是样子不同；铜层上的字是铜，宽一点就可能碰到旁边的走线，
图标字体里的图案则根本没有对应的字。这两种按原来的字形画出来。

字形怎么摆，是在 8 种字体、Release 16 到 24 的文件上与原厂 Gerber 量出来的，误差在字高的 0.3% 以内：
字高是整个字框的高度，即字体的 usWinAscent + usWinDescent；基线过锚点；第一个字的墨迹（不是字框）从锚点开始。
"""

from __future__ import annotations

import math
import re
import struct
import zlib
from dataclasses import dataclass

from .ir import UNITS_PER_MIL, Board, Text, is_copper

FLATNESS = 0.04 * UNITS_PER_MIL  # 曲线拆成折线，最多差 1 µm
MASK_LAYERS = (35, 36, 37, 38)  # 锡膏、阻焊


@dataclass
class _Entry:
    family: str
    bold: bool
    italic: bool
    data: bytes  # zlib 压缩过的字体文件


class FontSet:
    """EmbeddedFonts6：依次为三个名称（全名、字体名、样式）、粗体、斜体、一个恒为 1 的字节、压缩后的长度、数据。

    名称是 [u32 字节数][UTF-16LE，含结尾 NUL]，与 WideStrings6 一样，空名称的字节数写的是 2，后面没有数据。
    字体用到时才解压。读不懂的字体当成没有。
    """

    def __init__(self, stream: bytes = b"") -> None:
        self._entries: list[_Entry] = []
        self._fonts: dict[tuple[str, bool, bool], TrueType | None] = {}
        self.shapes: dict[int, object] = {}  # 文字序号 → 算好的字形
        pos = 0
        try:
            while pos < len(stream):
                names = []
                for _ in range(3):
                    size = struct.unpack_from("<I", stream, pos)[0]
                    size = 0 if size <= 2 else size
                    names.append(stream[pos + 4 : pos + 4 + size].decode("utf-16-le", "replace").rstrip("\0"))
                    pos += 4 + size
                bold, italic, _, size = struct.unpack_from("<3BI", stream, pos)
                self._entries.append(_Entry(names[1], bool(bold), bool(italic), stream[pos + 7 : pos + 7 + size]))
                pos += 7 + size
        except struct.error:
            pass  # 后面的读不出来，前面的照用

    @property
    def names(self) -> list[tuple[str, bool, bool]]:
        return [(e.family, e.bold, e.italic) for e in self._entries]

    def get(self, family: str, bold: bool, italic: bool) -> "TrueType | None":
        """没有嵌入同样粗细的字体时返回 None：那时 Altium 用的是系统临时加粗、倾斜的，算不出来。"""
        key = (family, bold, italic)
        if key not in self._fonts:
            entry = next((e for e in self._entries if (e.family, e.bold, e.italic) == key), None)
            try:
                self._fonts[key] = TrueType(zlib.decompress(entry.data)) if entry else None
            except (zlib.error, struct.error, IndexError, KeyError, ValueError):
                self._fonts[key] = None
        return self._fonts[key]


class TrueType:
    """一个 TrueType 字体：字符到字形、字宽、轮廓。"""

    def __init__(self, data: bytes) -> None:
        self.data = data
        count = struct.unpack_from(">H", data, 4)[0]
        tables = {data[12 + 16 * k : 16 + 16 * k].decode("latin-1"): struct.unpack_from(">I", data, 20 + 16 * k)[0] for k in range(count)}
        # 从字体集合（.ttc，例如宋体、微软雅黑）里取出来的，表的位置仍按集合文件算，要减去前面少掉的一截。
        # head 表的第 12 字节起是固定的标记，拿它对位
        shift = tables["head"] + 12 - data.index(b"\x5f\x0f\x3c\xf5")
        self._at = {name: offset - shift for name, offset in tables.items()}
        head = self._at["head"]
        self._long = struct.unpack_from(">h", data, head + 50)[0]
        self._metrics = struct.unpack_from(">H", data, self._at["hhea"] + 34)[0]
        self.height = sum(struct.unpack_from(">HH", data, self._at["OS/2"] + 74))  # usWinAscent + usWinDescent
        self._glyphs = self._cmap()
        self._at["glyf"], self.height or 1 / 0  # 没有 TrueType 轮廓、没有高度的用不了

    def _cmap(self) -> dict[int, int]:
        data, base = self.data, self._at["cmap"]
        best = None
        for k in range(struct.unpack_from(">H", data, base + 2)[0]):
            platform, encoding, offset = struct.unpack_from(">HHI", data, base + 4 + 8 * k)
            kind = struct.unpack_from(">H", data, base + offset)[0]
            rank = {(3, 10): 4, (0, 4): 3, (3, 1): 3, (0, 3): 2, (3, 0): 1}.get((platform, encoding), 0)
            if kind in (4, 12) and (best is None or rank > best[0]):
                best = (rank, base + offset, kind)
        if best is None:
            raise ValueError("没有认识的字符表")
        _, at, kind = best
        glyphs = {}
        if kind == 12:
            for k in range(struct.unpack_from(">I", data, at + 12)[0]):
                first, last, glyph = struct.unpack_from(">III", data, at + 16 + 12 * k)
                glyphs.update((c, glyph + c - first) for c in range(first, last + 1))
            return glyphs
        n = struct.unpack_from(">H", data, at + 6)[0] // 2
        last, first = struct.unpack_from(f">{n}H", data, at + 14), struct.unpack_from(f">{n}H", data, at + 16 + 2 * n)
        delta, ranges = struct.unpack_from(f">{n}h", data, at + 16 + 4 * n), at + 16 + 6 * n
        for k in range(n):
            skip = struct.unpack_from(">H", data, ranges + 2 * k)[0]
            for c in range(first[k], min(last[k], 0xFFFE) + 1):
                glyph = c + delta[k]
                if skip:
                    place = ranges + 2 * k + skip + 2 * (c - first[k])
                    glyph = struct.unpack_from(">H", data, place)[0] if place + 2 <= len(data) else 0
                    glyph += delta[k] if glyph else 0
                if glyph & 0xFFFF:
                    glyphs[c] = glyph & 0xFFFF
        return glyphs

    def glyph(self, char: str) -> int:
        """字形编号，0 为没有这个字。符号字体的字符在 F000 以后。"""
        return self._glyphs.get(ord(char)) or self._glyphs.get(0xF000 + ord(char)) or 0

    def advance(self, glyph: int) -> int:
        return struct.unpack_from(">H", self.data, self._at["hmtx"] + 4 * min(glyph, self._metrics - 1))[0]

    def contours(self, glyph: int, depth: int = 0) -> list[list[tuple[float, float, bool]]]:
        """轮廓：每条是 [(x, y, 在不在曲线上)]，单位为字体自己的。"""
        data, loca = self.data, self._at["loca"]
        start, end = struct.unpack_from(">II", data, loca + 4 * glyph) if self._long else [2 * v for v in struct.unpack_from(">HH", data, loca + 2 * glyph)]
        if start == end:
            return []
        at = self._at["glyf"] + start
        count, at = struct.unpack_from(">h", data, at)[0], at + 10
        if count < 0:
            return self._compound(at, depth)
        ends = struct.unpack_from(f">{count}H", data, at)
        at += 2 * count
        at += 2 + struct.unpack_from(">H", data, at)[0]  # 跳过提示指令
        flags: list[int] = []
        while len(flags) <= ends[-1]:
            flags.append(data[at])
            at += 1
            if flags[-1] & 8:
                flags += flags[-1:] * data[at]
                at += 1
        axes = []
        for short, same in ((2, 16), (4, 32)):
            value, axis = 0, []
            for flag in flags:
                if flag & short:
                    value += data[at] if flag & same else -data[at]
                    at += 1
                elif not flag & same:
                    value += struct.unpack_from(">h", data, at)[0]
                    at += 2
                axis.append(value)
            axes.append(axis)
        points = [(x, y, bool(flag & 1)) for x, y, flag in zip(*axes, flags)]
        return [points[a:b + 1] for a, b in zip((0, *(e + 1 for e in ends)), ends)]

    def _compound(self, at: int, depth: int) -> list[list[tuple[float, float, bool]]]:
        """由别的字形拼成的，例如带重音的字母。"""
        data, out = self.data, []
        while True:
            flags, part = struct.unpack_from(">HH", data, at)
            dx, dy = struct.unpack_from(">hh" if flags & 1 else ">bb", data, at + 4)
            at += 8 if flags & 1 else 6
            a, b, c, d = 1.0, 0.0, 0.0, 1.0
            if flags & 0x08:
                a = d = struct.unpack_from(">h", data, at)[0] / 16384
                at += 2
            elif flags & 0x40:
                a, d = (v / 16384 for v in struct.unpack_from(">hh", data, at))
                at += 4
            elif flags & 0x80:
                a, b, c, d = (v / 16384 for v in struct.unpack_from(">4h", data, at))
                at += 8
            if depth < 5:
                out += [[(x * a + y * c + dx, x * b + y * d + dy, on) for x, y, on in contour] for contour in self.contours(part, depth + 1)]
            if not flags & 0x20:
                return out


def _polyline(contour: list[tuple[float, float, bool]], scale: float) -> list[tuple[float, float]]:
    """二次曲线的轮廓展开成折线，已乘上 scale。"""
    points = []
    for k, (x, y, on) in enumerate(contour):
        nx, ny, next_on = contour[(k + 1) % len(contour)]
        points.append((x * scale, y * scale, on))
        if not on and not next_on:  # 相邻两个控制点之间，曲线过它们的中点
            points.append(((x + nx) / 2 * scale, (y + ny) / 2 * scale, True))
    first = next((k for k, p in enumerate(points) if p[2]), 0)
    points = points[first:] + points[:first]
    out = []
    for k, (x, y, on) in enumerate(points):
        if on:
            out.append((x, y))
            continue
        (x0, y0), (x2, y2, _) = out[-1] if out else (x, y), points[(k + 1) % len(points)]
        n = max(1, math.ceil(math.sqrt(math.hypot(x0 - 2 * x + x2, y0 - 2 * y + y2) / 4 / FLATNESS)))
        out += [((1 - t) ** 2 * x0 + 2 * t * (1 - t) * x + t * t * x2, (1 - t) ** 2 * y0 + 2 * t * (1 - t) * y + t * t * y2) for t in (i / n for i in range(1, n))]
    return out


def _filled(rings: list[list[tuple[float, float]]]):
    """几条轮廓围成的墨迹：绕着一点转的圈数，顺时针减逆时针不为 0 的地方。多数字体外圈顺时针、里圈逆时针，图标字体常常反过来。"""
    from shapely.geometry import Polygon

    shapes = [(p if p.is_valid else p.buffer(0), 1 if p.exterior.is_ccw else -1) for p in map(Polygon, rings) if p.area > 0]
    shapes.sort(key=lambda t: -t[0].area)  # 从大到小，圆环里面再有的字也不会丢
    out = Polygon()
    for k, (shape, _) in enumerate(shapes):
        own = shape  # 去掉里面更小的轮廓，剩下的才归这一条管
        for other, _ in shapes[k + 1 :]:
            own = own.difference(other)
        inside = (shape if own.is_empty else own).representative_point()
        out = out.union(shape) if sum(turn for other, turn in shapes if other.contains(inside)) else out.difference(shape)
    return out


def outline(font: TrueType, line: str, height: float):
    """一行字的 (形状, 长度)：基线在 y = 0，墨迹从 x = 0 开始。有字体里没有的字，或者全是空格，返回 None。

    首尾的空格也占地方：以空格开头的，从空格算起（盲测 D35 的反白标签两头各有一个空格）。
    """
    from shapely import affinity
    from shapely.geometry import Polygon

    scale, x, whole = height / font.height, 0.0, Polygon()
    for char in line:
        glyph = font.glyph(char)
        if not glyph:
            return None
        whole = whole.union(affinity.translate(_filled([ring for contour in font.contours(glyph) if len(ring := _polyline(contour, scale)) > 2]), x, 0))
        x += font.advance(glyph) * scale
    if whole.is_empty:
        return None
    start, end = 0.0 if line[0].isspace() else whole.bounds[0], x if line[-1].isspace() else whole.bounds[2]
    return affinity.translate(whole, -start, 0), end - start


def text_shape(board: Board, text: Text):
    """TrueType 文字在板上的形状，单位与 IR 相同。画不出来的返回 None：字体没有嵌在文件里，没有文字框却有好几行，
    或者是 .Layer_Name 这样输出时才换成内容的特殊字符串。"""
    lines = text.text.splitlines()
    if text.font_type != 1 or board.fonts is None or not lines or len(lines) > 1 and not text.framed or any(re.match(r"\s*\.[A-Za-z_]", line) for line in lines):
        return None
    if text.index not in board.fonts.shapes:
        board.fonts.shapes[text.index] = _placed(board, text)
    return board.fonts.shapes[text.index]


def _in_frame(text: Text, font: TrueType):
    """固定大小的文字框里的字，按对齐方式摆好。有字体里没有的字，或者放不下、要换行的，返回 None。

    一行一行按墨迹往下排：上一行墨迹的底边到下一行墨迹的顶边，隔着大写字母高度的 20%；空行也占一个大写字母的高度。
    整块墨迹再靠上、居中或者靠下。在 5 种字体、8 块板子的原厂丝印上量出来的，差几微米（盲测 B12、B20、D22、D35，加测 X17、X30、X72、X74）。
    """
    from shapely import affinity
    from shapely.ops import unary_union

    (width, height), margin = text.box, text.margin if text.inverted else 0
    column, row = divmod(text.justification - 1, 3)
    lines = [outline(font, line, text.height) if line.strip() else (None, 0.0) for line in text.text.splitlines()]
    capital = outline(font, "H", text.height) if len(lines) > 1 else (None, 0.0)
    if capital is None or any(line is None or line[1] > width - 2 * margin + UNITS_PER_MIL for line in lines):
        return None
    tall = capital[0].bounds[3] if capital[0] else 0.0
    spans = [(ink.bounds[1], ink.bounds[3]) if ink else (0.0, tall) for ink, _ in lines]
    total = sum(y1 - y0 for y0, y1 in spans) + 0.2 * tall * (len(lines) - 1)
    top, placed = (height - margin, (height + total) / 2, margin + total)[row], []
    for (ink, length), (y0, y1) in zip(lines, spans):
        if ink:
            placed.append(affinity.translate(ink, (margin, (width - length) / 2, width - margin - length)[column], top - y1))
        top -= y1 - y0 + 0.2 * tall
    return unary_union(placed) if placed else None


def _placed(board: Board, text: Text):
    from shapely import affinity
    from shapely.geometry import box

    font = board.fonts.get(text.font, text.bold, text.italic)
    length = 0.0
    if font is None:
        shape = None
    elif text.framed:
        shape = _in_frame(text, font)
    else:
        shape, length = outline(font, text.text, text.height) or (None, 0.0)
    if shape is None:
        return None
    if text.inverted:
        _, y0, _, y1 = shape.bounds
        block = box(0, 0, *text.box) if text.framed else box(-text.margin, y0 - text.margin, length + text.margin, y1 + text.margin)
        shape = block.difference(shape)
    if text.mirrored:
        shape = affinity.scale(shape, -1, 1, origin=(0, 0))
    return affinity.translate(affinity.rotate(shape, text.rotation, origin=(0, 0)), text.x, text.y)


def wrapped(board: Board, text: Text) -> str:
    """文字框里的字按框宽换行，与 Altium 一样只在空格处断开。嵌了字体的按字宽算，没有的按每个字母 0.55 倍字高估计。"""
    width = text.box[0]
    if not text.framed or width <= 0:
        return text.text
    font = board.fonts.get(text.font, text.bold, text.italic) if text.font_type == 1 and board.fonts else None

    def size(line: str) -> float:
        if font:
            return sum(font.advance(font.glyph(c)) for c in line) * text.height / font.height
        return sum(1.0 if ord(c) > 0x2E7F else 0.55 for c in line) * text.height

    lines = []
    for paragraph in text.text.splitlines():
        line = ""
        for word in paragraph.split(" "):
            if line and size(f"{line} {word}") > width:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}" if line else word
        lines.append(line)
    return "\n".join(lines)


def drawn_shape(board: Board, text: Text):
    """不能写成普通文字、要照字形画出来的，给出形状；其余的返回 None。

    铜层上的字是铜（内电层上是镂空），阻焊、锡膏层上的是开窗，换一种字体就换了电路和开窗；
    图标字体的图案在 Unicode 的自用区，嘉立创EDA 的字体里没有；反白的字，客户端 4.1.128 的默认字体画不出底
    （reverse 只对汉字有效）。位号和注释要留作器件的属性，不在此列。
    """
    if text.component is not None and (text.is_designator or text.is_comment):
        return None
    if text.inverted or is_copper(text.layer) or text.layer in MASK_LAYERS or any("\ue000" <= c <= "\uf8ff" for c in text.text):
        return text_shape(board, text)
    return None
