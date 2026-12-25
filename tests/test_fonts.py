"""嵌入字体的字形。真实字体上的核对在盲测的板子上做过：C2、B1、B4、B5、B8、B16、B20、B25、B26、B27 的 483 条文字，有 477 条与原厂丝印相差不到 30 µm。"""

import struct
import zlib
from dataclasses import replace

import pytest
from shapely.geometry import box
from test_writer import MIL, make_board, text

from portproof.fonts import FontSet, TrueType, drawn_shape, text_shape, wrapped
from portproof.shapes import polygons_in

EM = 1000


def square(x0, y0, x1, y1, clockwise=True):
    points = [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]
    return points if clockwise else points[::-1]


def _simple(contours) -> bytes:
    if not contours:
        return b""
    points = [p for c in contours for p in c]
    ends, total = [], 0
    for c in contours:
        total += len(c)
        ends.append(total - 1)
    deltas = lambda k: b"".join(struct.pack(">h", b[k] - a[k]) for a, b in zip([(0, 0, 1), *points], points))
    head = struct.pack(">5h", len(contours), 0, 0, EM, EM) + struct.pack(f">{len(ends)}H", *ends) + struct.pack(">H", 0)
    glyph = head + bytes(p[2] if len(p) > 2 else 1 for p in points) + deltas(0) + deltas(1)
    return glyph + b"\0" * (len(glyph) % 2)


def build_font(glyphs: dict[str, tuple[int, list]], *, shift: int = 0, ascent: int = 800, descent: int = 200) -> bytes:
    """最小的 TrueType 字体。glyphs：字符 → (字宽, 轮廓)。shift：模拟从字体集合里取出来的，表的位置都多出这么多。"""
    data = [_simple([]), *(_simple(contours) for _, contours in glyphs.values())]
    offsets = [0]
    for g in data:
        offsets.append(offsets[-1] + len(g))
    codes = sorted((ord(c), k) for k, c in enumerate(glyphs, 1))
    segments = [(c, c, (k - c) & 0xFFFF) for c, k in codes] + [(0xFFFF, 0xFFFF, 1)]
    n = len(segments)
    table = struct.pack(">HHH HHHH", 4, 16 + 8 * n, 0, 2 * n, 0, 0, 0) + struct.pack(f">{n}H", *(s[1] for s in segments)) + b"\0\0"
    table += struct.pack(f">{n}H", *(s[0] for s in segments)) + struct.pack(f">{n}H", *(s[2] for s in segments)) + struct.pack(f">{n}H", *[0] * n)
    os2 = bytearray(96)
    struct.pack_into(">HH", os2, 74, ascent, descent)
    head = bytearray(54)
    struct.pack_into(">I", head, 12, 0x5F0F3CF5)
    struct.pack_into(">H", head, 18, EM)
    struct.pack_into(">h", head, 50, 1)
    tables = {
        "OS/2": bytes(os2), "cmap": struct.pack(">HHHHI", 0, 1, 3, 1, 12) + table, "glyf": b"".join(data) or b"\0\0", "head": bytes(head),
        "hhea": struct.pack(">I3h", 0x10000, ascent, -descent, 0) + b"\0" * 24 + struct.pack(">H", len(data)),
        "hmtx": b"".join(struct.pack(">Hh", w, 0) for w in (500, *(w for w, _ in glyphs.values()))), "loca": struct.pack(f">{len(offsets)}I", *offsets),
    }
    out, at = struct.pack(">IHHHH", 0x10000, len(tables), 0, 0, 0), 12 + 16 * len(tables)
    for name, body in tables.items():
        out += name.encode() + struct.pack(">III", 0, at + shift, len(body))
        at += len(body)
    return out + b"".join(tables.values())


GLYPHS = {
    "I": (300, [square(100, 0, 200, 700)]),
    "O": (900, [square(100, 0, 800, 700), square(200, 100, 700, 600, clockwise=False), square(400, 300, 500, 400)]),  # 环里还有一点
    " ": (400, []),
    "H": (500, [square(100, 0, 400, 700)]),  # 大写字母的高度从它量
    "g": (300, [square(100, -200, 200, 500)]),
}


def entry(names, bold, italic, font) -> bytes:
    out = b""
    for name in names:
        raw = name.encode("utf-16-le") + b"\0\0"
        out += struct.pack("<I", len(raw)) + (raw if name else b"")  # 空名称写着 2 字节，却没有数据
    data = zlib.compress(font)
    return out + bytes([bold, italic, 1]) + struct.pack("<I", len(data)) + data


def board(**kw):
    stream = entry(("测试体", "测试体", ""), 0, 0, build_font(GLYPHS)) + entry(("Test Bold", "测试体", "Bold"), 1, 0, build_font(GLYPHS, shift=32))
    return replace(make_board(), fonts=FontSet(stream), **kw)


def label(value, layer=1, **kw):
    kw = {"height": 100 * MIL, "font_type": 1, "font": "测试体", **kw}
    return replace(text(0, value, 500, 300, layer=layer), **kw)


def bounds(shape):
    return tuple(round(v / MIL, 3) for v in shape.bounds)


def test_font_records_and_fonts_from_a_collection():
    fonts = board().fonts
    assert fonts.names == [("测试体", False, False), ("测试体", True, False)]
    for bold in (False, True):  # 粗体那个的表位置多出 32，是从 .ttc 里取出来的样子
        font = fonts.get("测试体", bold, False)
        assert font.height == 1000 and font.advance(font.glyph("O")) == 900 and font.glyph("X") == 0
    assert fonts.get("测试体", False, True) is None  # 没有嵌入斜体：Altium 是临时倾斜的，算不出来
    assert FontSet(entry(("坏", "坏", ""), 0, 0, b"\0" * 40)).get("坏", False, False) is None


def test_text_starts_at_the_anchor_on_the_baseline():
    """字高是整个字框的高度，墨迹（不是字框）从锚点开始。"""
    shape = text_shape(board(), label("IO"))
    assert bounds(shape) == (500, 300, 600, 370)  # I 的墨迹宽 10；O 的字框从 20 处起，墨迹在字框里再往右 10
    ring, dot = 70 * 70 - 50 * 50, 10 * 10
    assert shape.area / MIL**2 == pytest.approx(10 * 70 + ring + dot)
    assert bounds(text_shape(board(), replace(label("IO"), index=1, rotation=90.0))) == (430, 300, 500, 400)
    assert bounds(text_shape(board(), replace(label("IO"), index=2, mirrored=True))) == (400, 300, 500, 370)


def test_outlines_drawn_the_other_way_round_are_still_solid():
    """图标字体的外圈常常是逆时针的。"""
    flipped = {"O": (900, [c[::-1] for c in GLYPHS["O"][1]])}
    fonts = FontSet(entry(("图标", "图标", ""), 0, 0, build_font(flipped)))
    b = replace(make_board(), fonts=fonts)
    assert text_shape(b, label("O", font="图标")).area == pytest.approx(text_shape(board(), label("O")).area)


def test_curves_become_fine_polylines():
    """四个控制点围成的圆：控制点在外接正方形的边中点之间，曲线过边的中点。"""
    round_dot = [(500, 0, 1), (0, 0, 0), (0, 500, 1), (0, 1000, 0), (500, 1000, 1), (1000, 1000, 0), (1000, 500, 1), (1000, 0, 0)]
    b = replace(make_board(), fonts=FontSet(entry(("圆", "圆", ""), 0, 0, build_font({"o": (1000, [round_dot])}))))
    shape = text_shape(b, label("o", font="圆"))
    assert bounds(shape) == (500, 300, 600, 400)
    assert shape.area / MIL**2 == pytest.approx(100 * 100 * 5 / 6, rel=1e-3)  # 每个角被二次曲线切掉 1/24


@pytest.mark.parametrize("frame, block, ink", [
    ({}, (495, 295, 515, 375), (500, 300, 510, 370)),  # 底比字每边大 5
    ({"framed": True, "box": (80 * MIL, 120 * MIL), "justification": 4}, (500, 300, 580, 420), (535, 345, 545, 415)),  # 居中靠上
    ({"framed": True, "box": (80 * MIL, 120 * MIL), "justification": 8}, (500, 300, 580, 420), (565, 325, 575, 395)),  # 靠右居中
])
def test_reversed_labels(frame, block, ink):
    shape = text_shape(board(), label("I", layer=33, inverted=True, margin=5 * MIL, **frame))
    assert bounds(shape) == block
    hole = box(*shape.bounds).difference(shape)
    assert bounds(hole) == ink and hole.area == pytest.approx(10 * 70 * MIL**2)


@pytest.mark.parametrize("words, justification, rows", [
    ("I\nH", 4, [(225, 295), (141, 211)]),  # 靠上：离框边 5；两行的墨迹隔 14，是大写字母高度的 20%
    ("I\nH", 5, [(157, 227), (73, 143)]),
    ("I\nH", 6, [(89, 159), (5, 75)]),
    ("\r\nI", 4, [(141, 211)]),  # 盲测 B12：开头的空行也占一个大写字母的高度
    ("g\nI", 4, [(225, 295), (141, 211)]),  # 按墨迹排，不看基线
    ("g", 6, [(5, 75)]),
])
def test_lines_in_a_frame_are_stacked_by_their_ink(words, justification, rows):
    shape = text_shape(board(), label(words, layer=33, inverted=True, margin=5 * MIL, framed=True, box=(80 * MIL, 300 * MIL), justification=justification))
    assert bounds(shape) == (500, 300, 580, 600)
    holes = sorted((bounds(p)[1::2] for p in polygons_in(box(*shape.bounds).difference(shape))), reverse=True)
    assert holes == [(300 + low, 300 + high) for low, high in rows]


def test_plain_text_at_the_bottom_of_a_frame_rests_on_its_ink():
    """带 g、p、y 的字，贴着框底的是下伸的那一笔，不是基线（加测 X72、盲测 D22）。"""
    framed = lambda words, index: replace(label(words, framed=True, box=(200 * MIL, 100 * MIL), justification=3), index=index)
    assert bounds(text_shape(board(), framed("gI", 0)))[1::2] == (300, 390) and bounds(text_shape(board(), framed("I", 1)))[1::2] == (300, 370)
    assert text_shape(board(), framed("IOIOIO", 2)) is None  # 放不下，要换行的


def test_spaces_at_the_ends_take_room():
    """盲测 D35 的反白标签两头各有一个空格，底随着变宽。"""
    assert bounds(text_shape(board(), label(" I ", layer=33, inverted=True, margin=5 * MIL))) == (495, 295, 615, 375)  # 两个空格各 40，I 的字框 30
    assert bounds(text_shape(board(), replace(label(" I"), index=1))) == (550, 300, 560, 370)
    centred = label(" I ", layer=33, inverted=True, margin=5 * MIL, framed=True, box=(200 * MIL, 120 * MIL), justification=4)
    shape = text_shape(board(), replace(centred, index=2))
    assert bounds(shape) == (500, 300, 700, 420) and bounds(box(*shape.bounds).difference(shape))[::2] == (595, 605)


def test_which_texts_are_drawn_and_which_stay_text():
    b = board()
    assert drawn_shape(b, label("IO", layer=33)) is None  # 丝印上的照样写成文字，能改
    assert drawn_shape(b, label("IO", layer=1)) is not None and drawn_shape(b, label("IO", layer=37)) is not None
    assert drawn_shape(b, label("I", layer=33, inverted=True, margin=0)) is not None
    for bad in (label("IX"), label("I\nO"), label(".Layer_Name"), label("IO", bold=True, italic=True), label(" "), label("IO", font_type=0)):
        assert drawn_shape(b, replace(bad, index=9)) is None  # 字体里没有的字、没有框的多行、特殊字符串、没有嵌入的样式
        b.fonts.shapes.clear()
    assert drawn_shape(b, replace(label("IO"), component=0, is_designator=True)) is None  # 位号要留作属性


def test_framed_text_wraps_at_spaces():
    b = board()
    framed = label("IO IO IO", framed=True, box=(300 * MIL, 300 * MIL))  # 每个 IO 宽 120，空格 40
    assert wrapped(b, framed) == "IO IO\nIO"
    assert wrapped(b, replace(framed, framed=False)) == "IO IO IO"
    assert wrapped(b, replace(framed, font_type=0, text="一二 三四", box=(250 * MIL, 0))) == "一二\n三四"


def test_long_format_character_table():
    """Unicode 基本平面以外的字在 format 12 的表里。"""
    font = bytearray(build_font(GLYPHS))
    at = struct.unpack_from(">I", font, 12 + 16 + 8)[0]  # 第二张表是 cmap
    glyph = TrueType(bytes(font)).glyph("I")
    table = struct.pack(">HHII I III", 12, 0, 28, 0, 1, 0x1F600, 0x1F600, glyph)
    struct.pack_into(">HHHHI", font, at, 0, 1, 3, 10, len(font) - at)
    assert TrueType(bytes(font) + table).glyph("\U0001f600") == glyph
