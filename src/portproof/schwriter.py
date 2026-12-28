"""把原理图写成嘉立创EDA 的图页（.esch2）：一张图一页，坐标原样带过去，两边都是 10 mil 一格、Y 轴向上。

写法以客户端自己存盘的文件和它对 Altium 原理图的导入为准，字段含义见 `lceda-pro doc format`。

- 器件：图形、引脚换算到符号自己的坐标系，一样的共用一个符号文档。位号、参数的文字留在原来的位置。
- 网络：嘉立创EDA 里同名的网络在各页之间是连着的。所以每根导线都写明网络名，用 PcbDoc 里的名字；原来没有标签的不显示。
- 直接碰在一起、中间没有导线的引脚和电源，嘉立创EDA 不算连上。把其中一个缩短一截，补上一小段导线，看起来不变。
- 隐藏的引脚（老式芯片的电源脚）靠名字接网络，嘉立创EDA 没有这个办法。在器件边上补一小段导线，写上网络名。
- 网络标签直接放在引脚上、没有导线的，也缩短引脚、补上导线，标签写在导线上。
- 总线照样写成总线，名字 D[0..7] 换成嘉立创EDA 的写法 D[0:7]。哪根导线是哪个网络，看导线自己的名字。
- 图纸符号和它的入口画成图形。图与图之间靠网络名连，不用层次图。同一张图用了几次的，每次各写一页，位号用 PCB 上的。
"""

from __future__ import annotations

import base64
import json
import math
import re
import struct
import zlib
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache

from . import eprj3
from .eprj3 import Document, IdMaker, new_document, num
from .notes import CHANGED, PENDING, Notes
from .parts import number_of
from .schdoc import Drawing, Entry, Font, Mark, Part, Pin, Point, Port, Power, Sheet, SheetSymbol, Text, Wire
from .schematic import Bundles, Cables, Design, Page, Segments, components, grid as _grid, Unit, members, on_segment as _on, resolve

_ALIGN = [f"{h}_{v}" for v in ("BOTTOM", "MIDDLE", "TOP") for h in ("LEFT", "CENTER", "RIGHT")]
_FLIPPED = [2, 1, 0, 5, 4, 3, 8, 7, 6]  # 左右翻转以后的对齐方式
_DASHES = ("SOLID", "SHORT_DASH", "DOT", "DOT_DASH")
_WIDTHS = (1, 1, 3, 5)  # 最细、细、中、粗
_PIN_TYPES = ("IN", "BI", "OUT", "Open Collector", "Passive", "HIZ", "Open Emitter", "Power")
_PART, _NETFLAG, _NETPORT, _FRAME, _GRAPHIC, _PAIR = 2, 18, 19, 20, 21, 31  # 符号的种类
# Altium 画图时默认的颜色，换成嘉立创EDA 主题的默认色；用户自己改过的照原样
_DEFAULT_INK = {0x800000, 0xFF0000, 0x000080, 0x000000}  # 导线和文字、器件图形、矩形和网络标签、黑色（写成 0xBBGGRR）
_DEFAULT_FILL = {0xB0FFFF}  # 器件外形的浅黄色
_OWN_KEYS = {  # 嘉立创EDA 自己要用的属性名。Altium 的参数叫这些名字的，后面加上 (Altium)
    "symbol", "device", "designator", "name", "unique id", "footprint", "footprints", "add into bom", "convert to pcb", "net", "global net name", "relevance", "3d model", "3d model title", "3d model transform",
    "channel id", "group id", "reuse block", "batch reuse", "multi-part group", "origin footprint", "symbolname", "devicename", "footprintname", "no_connect", "_netlabel_", "pin name", "pin number", "pin type"}


def ink(color: int | None, defaults: set[int] = _DEFAULT_INK) -> str | None:
    """0xBBGGRR → #RRGGBB；默认的颜色写 None，跟着主题走。"""
    if color is None or color in defaults:
        return None
    return f"#{color & 0xFF:02X}{color >> 8 & 0xFF:02X}{color >> 16 & 0xFF:02X}"


def _turn(p: Point, angle: int) -> Point:
    x, y = p
    for _ in range(angle // 90 % 4):
        x, y = -y, x
    return x, y


@dataclass(frozen=True)
class Frame:
    """图上的坐标换算到符号自己的坐标系。器件先转再左右翻，所以反过来先翻再往回转。"""

    x: float = 0
    y: float = 0
    rotation: int = 0
    mirrored: bool = False

    def __call__(self, p: Point) -> Point:
        x, y = p[0] - self.x, p[1] - self.y
        return _turn((-x if self.mirrored else x, y), 360 - self.rotation)

    def angle(self, angle: float) -> float:
        return ((180 - angle if self.mirrored else angle) - self.rotation) % 360

    @property
    def sideways(self) -> bool:
        return self.rotation % 180 == 90


# ---- 图元 ----


def _line(d: Drawing) -> dict:
    return {"strokeColor": ink(d.color), "strokeStyle": _DASHES[d.dash] if 0 <= d.dash < 4 else "SOLID", "strokeWidth": _WIDTHS[d.width] if 0 <= d.width < 4 else 1,
            "fillColor": ink(d.fill, _DEFAULT_FILL) if d.fill is not None else None, "fillStyle": "SOLID" if d.fill is not None else "NONE"}


def _dots(points, closed: bool = False) -> list[dict]:
    """折线的顶点。闭合的要把起点再写一遍，只写 closed 客户端不画最后一条边。"""
    points = list(points)
    return [{"x": num(x), "y": num(y)} for x, y in points + points[:1] * closed]


def _curve(d: Drawing, start: float, sweep: float) -> list[Point]:
    """圆弧、椭圆弧上的一串点。"""
    (cx, cy), (rx, ry) = d.points[0], d.radius
    steps = max(2, math.ceil(abs(sweep) / 10))
    return [(cx + rx * math.cos(a), cy + ry * math.sin(a)) for a in (math.radians(start + sweep * k / steps) for k in range(steps + 1))]


def drawing_items(d: Drawing, frame: Frame) -> list[tuple[str, dict]]:
    """一个画图的图元 → [(类型, 内容)]。"""
    style = _line(d)
    if d.kind == "poly":
        points = [frame(p) for p in d.points]
        return [("POLY", {"points": _dots(points, d.closed and points[0] != points[-1]), "closed": d.closed, **style})] if len(set(points)) > 1 else []
    if d.kind == "rect":
        (x1, y1), (x2, y2) = (frame(p) for p in d.points)
        rx, ry = d.radius[::-1] if frame.sideways else d.radius
        return [("RECT", {"dotX1": num(min(x1, x2)), "dotY1": num(max(y1, y2)), "dotX2": num(max(x1, x2)), "dotY2": num(min(y1, y2)), "radiusX": num(rx), "radiusY": num(ry), "rotation": 0, **style})]
    if d.kind == "bezier":
        count = (len(d.points) - 1) // 3 * 3 + 1
        return [("BEZIER", {"controls": [num(v) for p in d.points[:count] for v in frame(p)], **style})]
    if d.kind in ("ellipse", "arc"):
        (rx, ry), (start, end) = d.radius, d.angles
        sweep = (end - start) % 360 or 360
        if rx <= 0 or ry <= 0:
            return []
        if d.kind == "ellipse" or sweep == 360:
            x, y = frame(d.points[0])
            if rx == ry:
                return [("CIRCLE", {"centerX": num(x), "centerY": num(y), "radius": num(rx), **style})]
            rx, ry = (ry, rx) if frame.sideways else (rx, ry)
            return [("ELLIPSE", {"centerX": num(x), "centerY": num(y), "radiusX": num(rx), "radiusY": num(ry), "rotation": 0, **style})]
        if d.closed:  # 扇形
            return [("POLY", {"points": _dots((frame(p) for p in [d.points[0], *_curve(d, start, sweep)]), True), "closed": True, **style})]
        if rx != ry:
            return [("POLY", {"points": _dots(frame(p) for p in _curve(d, start, sweep)), "closed": False, **style})]
        (x1, y1), (x2, y2), (x3, y3) = (frame((d.points[0][0] + rx * math.cos(a), d.points[0][1] + rx * math.sin(a))) for a in map(math.radians, (start, start + sweep / 2, start + sweep)))
        return [("ARC", {"startX": num(x1), "startY": num(y1), "referX": num(x2), "referY": num(y2), "endX": num(x3), "endY": num(y3), **style})]
    if d.kind == "image" and (content := picture(d.data)):
        (x1, y1), (x2, y2) = d.points  # 图片在图上总是正着的。客户端让它跟着器件转、跟着翻，要先往回转、先翻一次，绕着左上角
        x, y = frame((x1, y2))
        turn = frame.rotation if frame.mirrored else 360 - frame.rotation
        return [("OBJ", {"fileName": "", "startX": num(x), "startY": num(y), "width": num(x2 - x1), "height": num(y2 - y1), "rotation": turn % 360, "isMirror": frame.mirrored, "content": content})]
    return []


def _font(font: Font, color: int | None) -> dict:
    return {"color": ink(color), "fillColor": None, "fontFamily": font.name or None, "fontSize": num(font.size), "strikeout": False, "underline": font.underline, "italic": font.italic,
            "fontWeight": font.bold}


def _width(text: str, font: Font) -> float:
    """一行字大约多宽。字号 10 的字，全身宽是 8.64（量出来的）。"""
    name = font.name.lower()
    if any(w in name for w in ("consol", "courier", "mono")):
        ems = sum(1.0 if ord(c) > 0x2E7F else 0.55 for c in text)
    else:
        kind = lambda c: 1.0 if ord(c) > 0x2E7F else 0.27 if c in " .,:;'|!il" else 0.68 if c.isupper() else 0.5
        ems = sum(map(kind, text)) * (1.08 if font.bold else 1.0)
    return ems * 0.864 * font.size


def _wrapped(t: Text) -> str:
    """文本框里的文字按框的宽度折行。字宽是估的，多放宽一点，免得本来放得下的一行被折断。"""
    room, lines = (t.box[2] - t.box[0]) * 1.08, []
    for line in t.text.replace("\r", "").split("\n"):
        current = ""
        for word in re.findall(r"[^\u2e80-\uffff\s]+\s*|\s+|.", line):
            if current.strip() and _width((current + word).rstrip(), t.font) > room:
                lines.append(current.rstrip())
                current = ""
            current += word
        lines.append(current.rstrip())
    return "\n".join(lines)


def text_items(t: Text, value: str, frame: Frame) -> list[tuple[str, dict]]:
    """图上的说明文字。带框的连边框、底色一起写。"""
    if not value.strip():
        return []
    if t.box is None:
        x, y = frame((t.x, t.y))
        align = _FLIPPED[t.align % 9] if frame.mirrored else t.align % 9
        return [("TEXT", {"x": num(x), "y": num(y), "rotation": round((t.rotation - frame.rotation) % 360), "value": value, "align": _ALIGN[align], **_font(t.font, t.color)})]
    x1, y1, x2, y2 = t.box
    items = []
    if t.border is not None or t.background not in (None, 0xFFFFFF):
        items += drawing_items(Drawing(t.index, "rect", ((x1, y1), (x2, y2)), True, color=t.border if t.border is not None else t.background, fill=t.background), frame)
    column = {0: 0, 1: 0, 2: 1, 3: 2}.get(t.align, 0)  # 文本框的对齐：1 左，2 中，3 右
    x, y = frame(((x1, (x1 + x2) / 2, x2)[column], y2))
    return items + [("TEXT", {"x": num(x), "y": num(y), "rotation": 0, "value": _wrapped(Text(0, 0, 0, value, t.font, box=t.box)), "align": _ALIGN[6 + column], **_font(t.font, t.color)})]


# ---- 图片 ----


@lru_cache(32)  # 每页的图框里常常是同一个标志
def picture(data: bytes) -> str:
    """嵌入的图片写成 data: 链接。位图转成 PNG，小得多。认不出的不写。"""
    if data[:2] == b"BM":
        data = _png(data)
    kind = "png" if data[:4] == b"\x89PNG" else "jpeg" if data[:2] == b"\xff\xd8" else "gif" if data[:3] == b"GIF" else ""
    return f"data:image/{kind};base64,{base64.b64encode(data).decode()}" if kind else ""


def _png(bmp: bytes) -> bytes:
    """没有压缩的位图（1、4、8、24、32 位）转成 PNG。别的返回空。"""
    try:
        offset, header, width, height, _, bits, packed = struct.unpack_from("<IIiiHHI", bmp, 10)
        used = struct.unpack_from("<I", bmp, 46)[0] if header >= 40 else 0
        if packed not in (0, 3) or bits not in (1, 4, 8, 24, 32) or width <= 0 or not height:
            return b""
        stride, rows = (width * bits + 31) // 32 * 4, []
        table = [bmp[14 + header + 4 * k : 17 + header + 4 * k][::-1] for k in range(used or 1 << bits)] if bits <= 8 else []
        for k in range(abs(height)):
            row = bmp[offset + (k if height < 0 else abs(height) - 1 - k) * stride :][:stride]
            if bits >= 24:
                step, pixels = bits // 8, bytearray(width * 3)
                for channel in range(3):
                    pixels[2 - channel :: 3] = row[channel : width * step : step]
            else:
                mask, per = (1 << bits) - 1, 8 // bits
                pixels = b"".join(table[row[i // per] >> (8 - bits * (i % per + 1)) & mask] for i in range(width))
            rows.append(b"\0" + bytes(pixels))
        chunk = lambda name, body: struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, abs(height), 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")
    except (struct.error, IndexError, ValueError):
        return b""


# ---- 写出 ----

_POWER_SHAPES = {  # 电源端口的图形，朝右画，单位 10 mil：竖着的几道、折线，以及名字离接线点多远
    2: ([(10, 5)], [], 12), 4: ([(10, 10), (13, 7), (16, 4), (19, 1)], [], 22), 5: ([], [[(10, 10), (16, 0), (10, -10), (10, 10)]], 18),
    6: ([], [[(20, 15), (10, 10), (10, -10), (20, 5)], [(10, 0), (20, -5)], [(10, 0), (20, 10)]], 22), 1: ([], [[(10, 0), (10, 5), (16, 0), (10, -5), (10, 0)]], 18),
    3: ([], [[(10, 0), (12, 3), (14, 0), (16, -3), (18, 0)]], 20), 8: ([(16, 10), (20, 6), (24, 2)], [], 26), 9: ([(16, 10), (20, 6), (24, 2)], [], 30), 10: ([(20, 10)], [], 22),
    7: ([], [[(10, 5), (20, 0), (10, -5)]], 22),
}


_UNREAD = {3: "器件符号里的 IEEE 图形，除了圆圈都没有画出来"}


@dataclass
class _Symbol:
    uuid: str
    title: str
    doc: Document
    part_ids: dict[int, str]  # 第几个部件 → PART 的编号
    pin_ids: dict[tuple[int, int], str]  # (第几个部件, 第几个引脚) → PIN 的编号
    device: str = ""


@dataclass
class SchematicFiles:
    files: dict[str, str]
    title: str
    uuid: str
    sheets: list[tuple[str, str]]  # 各页的 (编号, 名称)
    names: dict[int, str]  # 网络 → 写出的名字
    symbols: int = 0


class SchematicWriter:
    def __init__(self, design: Design, ids: IdMaker, client: str, owner: str, ms: int, notes: Notes) -> None:
        self.design, self.schematic, self.nets, self.match, self.ids = design, design.schematic, design.nets, design.match, ids
        self.client, self.owner, self.ms, self.notes = client, owner, ms, notes
        schematic = self.schematic
        self.names = self._net_names()
        self.symbols: dict[str, _Symbol] = {}
        self.titles: Counter = Counter()
        self.loose: dict[tuple[int, int], str] = {}
        self.whole = {(number, part.index): [Unit(number, part)] for number, page in enumerate(schematic.pages) for part in page.sheet.parts}  # 屏蔽掉的器件不算在下面
        self.whole |= {(u.page, u.part.index): units for units in components(schematic) for u in units}
        self.cables = [Cables(page.sheet) for page in schematic.pages]
        self.stubs: dict[tuple[int, int], tuple[Pin, Point]] = {}  # 单独给一小段导线的引脚 → (写出来放在哪里, 导线的另一头)
        self.unused: set[tuple[int, int]] = set()  # 隐藏、什么都不接的引脚
        self.aside: dict[tuple[int, int], Pin] = {}  # 隐藏、什么都不接的引脚，原来的地方有别的东西 → 写出来放在哪里
        self.placed_pins = [self._pins_by_place(number, page.sheet) for number, page in enumerate(schematic.pages)]  # 各页上靠位置接线的引脚
        self.tags = [{_grid((t.x, t.y)): t for t in reversed(page.sheet.labels) if t.text and not members(t.text)} for page in schematic.pages]  # 各页上的网络标签。叠在一起的只留一个
        self.bare = [_bare_contacts(page.sheet, pins, tags) for page, pins, tags in zip(schematic.pages, self.placed_pins, self.tags)]  # 各页上没有导线、直接碰在一起的点
        self.idle = self.unused | {(number, pin.index) for number, (page, pins) in enumerate(zip(schematic.pages, self.placed_pins)) for pin in _untouched(page.sheet, pins, self.bare[number])}  # 什么都没有接的引脚
        self.shorter = {(number, pin.index) for number, contacts in enumerate(self.bare) for pins in contacts.values() for pin in pins if pin.length > 0}  # 要缩短的引脚
        self.almost = {(number, index) for number, page in enumerate(schematic.pages) for index in self._almost(number, page.sheet)} - self.shorter  # 离别的导线太近，也要缩短

    def _pins_by_place(self, number: int, sheet: Sheet) -> list[Pin]:
        """一页上靠位置接线的引脚。有两种引脚不靠位置：隐藏、直接写明网络的，以及空着、靠编号相同算作接上的。
        正好压在同一个网络的导线、引脚上的，和一般的引脚一样写；其余的单独给一小段导线。
        隐藏的长度改成 0，因为嘉立创EDA 里隐藏的引脚照样画出线来；那里要是有别的网络，就挪到旁边。
        隐藏、又没有写网络的什么都不接。压在别的东西上时也要挪开，嘉立创EDA 会当成接上了。"""
        placed, named, dead = [], [], []
        for part in sheet.parts:
            for pin in part.pins:
                (named if pin.by_name or (number, pin.index) in self.nets.spare else dead if pin.hidden else placed).append(pin)
        if not named and not dead:
            return placed
        nets, wires, touched, taken = self.nets, Segments(sheet.wires), defaultdict(set), {}
        for pin in placed:
            touched[_grid(pin.end)].add(nets.pins[number, pin.index])
        for power in sheet.powers:
            touched[_grid((power.x, power.y))].add(nets.others.get((number, "power", power.index)))
        for port in sheet.ports:
            for end in port.ends:
                touched[_grid(end)].add(nets.others.get((number, "port", port.index)))
        stems = [(p.end, (p.x, p.y)) for p in placed] + [port.ends for port in sheet.ports]
        stems += [((p.x, p.y), tuple(map(sum, zip((p.x, p.y), _turn((20, 0), p.rotation))))) for p in sheet.powers]
        busy = Segments([*sheet.wires, *sheet.buses, *(Wire(-1, ends) for ends in stems)])
        for pin in named:
            net, spot = nets.pins[number, pin.index], _grid(pin.end)
            if touched.get(spot, set()) | {nets.wires[number, index] for index in wires.at(spot)} == {net}:
                placed.append(pin)
                continue
            if pin.hidden:
                options = ((replace(pin, x=pin.x + dx, y=pin.y + dy, length=0), 0) for dx, dy in (_turn(step, pin.direction) for step in _NEARBY))
            else:
                options = ((pin, turn) for turn in (0, 90, 270, 180))
            for moved, turn in options:
                dx, dy = _turn((5, 0), pin.direction + turn)
                far = moved.end[0] + dx, moved.end[1] + dy
                ends = _grid(moved.end), _grid(far)
                if all(taken.get(p, net) == net for p in ends) and not busy.at(ends[1]) and not (pin.hidden and busy.at(ends[0])):  # 看得见的引脚不能挪，它空着，那里就没有接线（X69 的 ANT1 压在另一个引脚的线上）
                    taken.update(dict.fromkeys(ends, net))
                    self.stubs[number, pin.index] = moved, far
                    break
        for pin in dead:
            spot = _grid(pin.end)
            if spot in touched or spot in taken or busy.at(spot):  # 电源端口缩短以后补的导线也要让开（V4 的 U6）
                nearby = (replace(pin, x=pin.x + dx, y=pin.y + dy, length=0) for dx, dy in (_turn(step, pin.direction) for step in _NEARBY))
                pin = self.aside[number, pin.index] = next((moved for moved in nearby if _grid(moved.end) not in taken and not busy.at(_grid(moved.end))), pin)
            taken[_grid(pin.end)] = None
            self.unused.add((number, pin.index))
        return placed

    def _almost(self, number: int, sheet: Sheet) -> list[int]:
        """差一点点没有碰着导线的引脚：Altium 不算连上，嘉立创EDA 差到 2.5 mil 都算（D33 的 U1.14 差 1.5 mil，PcbDoc 里没有连）。"""
        corners = sorted((*p, wire.index) for wire in sheet.wires if not sheet.masked(*wire.points) for p in wire.points)
        found = []
        for pin in self.placed_pins[number]:
            x, y = pin.end
            for cx, cy, wire in corners[bisect_left(corners, (x - _NEAR,)) :]:
                if cx > x + _NEAR:
                    break
                if abs(cy - y) <= _NEAR and self.nets.wires[number, wire] != self.nets.pins[number, pin.index] and pin.length > 0:
                    found.append(pin.index)
                    break
        return found

    # ---- 网络名 ----

    def _net_names(self) -> dict[int, str]:
        """每个网络写成什么名字。先用 PcbDoc 里的；板上没有的用图上的标签；都没有、又接着几个引脚的，照 Altium 的习惯取一个。"""
        names, taken = {}, set()
        for net, name in self.match.names.items():
            if name not in taken or name in self.match.twins:
                names[net] = name
                taken.add(name)
        pins = defaultdict(list)
        for page_number, page in enumerate(self.schematic.pages):
            for part in page.sheet.parts:
                for pin in part.pins:
                    pins[self.nets.pins[page_number, pin.index]].append((part.designator.text if part.designator else "", pin.number))
        for net in sorted({*self.nets.names, *pins, *self.nets.wires.values()} - names.keys()):
            called = self.nets.names.get(net)
            if not called and len(pins.get(net, ())) < 2:
                continue
            base = called[0] if called else "Net{}_{}".format(*min(pins[net], key=lambda p: (_natural(p[0]), _natural(p[1]))))
            name, k = base, 1
            while name in taken:
                k += 1
                name = f"{base}_{k}"
            names[net] = name
            taken.add(name)
        return names

    # ---- 符号和器件文档 ----

    def _symbol(self, title: str, kind: int, parts: list[tuple[int, str, list, list]], attributes: list[tuple[str, dict]]) -> _Symbol:
        """parts 的每项是 (第几个部件, 名称, [引脚], [其他图元])，都已经在符号自己的坐标系里。内容相同的共用一个。"""
        key = json.dumps([title, kind, parts, attributes], ensure_ascii=False, sort_keys=True, default=str)
        if key in self.symbols:
            return self.symbols[key]
        self.titles[title] += 1
        shown = title if self.titles[title] == 1 else f"{title}_{self.titles[title]}"
        uuid = self.ids.hex16("symbol", key)
        doc = new_document("SYMBOL", uuid, self.client, self.ms)
        doc.add("META", "META", {"title": shown, "description": "", "tags": [], "docType": kind, "source": ""})
        doc.add("CANVAS", "CANVAS", {"originX": 0, "originY": 0, "yAxisDirection": "up"})
        symbol, z = _Symbol(uuid, shown, doc, {}, {}), 0

        def add(type_: str, part: str, body: dict) -> str:
            nonlocal z
            z += 1
            doc.add(type_, f"e{z}", {"partId": part, "groupId": "", "locked": False, "zIndex": z, **body, "yAxisDirection": "up"})
            return f"e{z}"

        for number, name, pins, items in parts:
            part = symbol.part_ids[number] = "-1" if kind == _PAIR else self.ids.hex16("part", key, number)
            doc.add("PART", part, {"title": name})
            for type_, body in items:
                add(type_, part, body)
            for k, (body, texts) in enumerate(pins):
                pin = symbol.pin_ids[number, k] = add("PIN", part, body)
                for name_, text in texts:
                    add("ATTR", part, {"parentId": pin, "key": name_, "keyVisible": False, **text})
            for name_, text in attributes:
                add("ATTR", part, {"parentId": part, "key": name_, "keyVisible": False, **text})
        self.symbols[key] = symbol
        return symbol

    def _device(self, symbol: _Symbol, attributes: dict[str, str]) -> Document:
        """不在 PCB 上的东西（电源、端口、图框，以及没有放到板上的器件）自己的器件文档。"""
        uuid = symbol.device = self.ids.hex16("schematic-device", symbol.uuid, json.dumps(attributes, ensure_ascii=False, sort_keys=True))
        doc = new_document("DEVICE", uuid, self.client, self.ms)
        doc.add("META", "META", {"title": symbol.title, "tags": [], "source": "", "images": [], "attributes": {"Symbol": symbol.uuid, "SymbolName": _reference(symbol.title, symbol.uuid), **attributes}})
        return doc

    def part_symbol(self, page: int, part: Part, kind: int = _PART) -> _Symbol:
        """器件的符号。几个部件分开放的，每条记录里都存着全部部件；各取画出来的那一份，合成一个符号，这样几个部件用的是同一个。"""
        units = self.whole[page, part.index]
        drawn, parts, part = {u.part.number: u for u in units}, [], units[0].part  # 几个部件写的库元件名可能不同（X14 的 IMU），都照第一个的，不然成了两个符号
        for number in range(1, max(u.part.count for u in units) + 1):
            where, one = (drawn[number].page, drawn[number].part) if number in drawn else (units[0].page, part)
            if number not in one.units:
                continue
            frame, (pins, drawings, texts) = Frame(one.x, one.y, one.rotation, one.mirrored), one.units[number]
            items = [item for d in drawings for item in drawing_items(d, frame)] + [item for t in texts for item in text_items(t, t.text, frame)]
            if not items and not pins:  # 一个图形都没有的符号，客户端当作异常数据，整个工程都不肯更新 PCB
                items = drawing_items(Drawing(0, "ellipse", ((one.x, one.y),), True, (3, 3)), frame)
            parts.append((number, _letter(number) if part.count > 1 else "1", [self._pin(self.stubs.get((where, p.index), (p,))[0], frame, _gap(p) if (where, p.index) in self.shorter | self.almost else 0) for p in self._apart(where, [self.aside.get((where, p.index), p) for p in pins])], items))
        prefix = re.sub(r"[\d?]+.*$", "", part.designator.text if part.designator else "") or "U"
        return self._symbol(part.library_reference or "符号", kind, parts, [("Designator", _hidden(f"{prefix}?")), ("Name", _hidden(""))])

    def _apart(self, page: int, pins: list[Pin]) -> list[Pin]:
        """一个引脚接几个焊盘的，写成叠在一起的几个引脚。没有接线的要错开，叠在一起又不接线，客户端当作严重错误。"""
        copies, found = Counter(), []
        for pin in pins:
            k = copies[pin.index]
            copies[pin.index] += 1
            loose = k and (page, pin.index) in self.idle
            found.append(replace(pin, length=pin.length / (k + 1) if pin.length else 0, x=pin.x if pin.length else pin.x + k) if loose else pin)
        return found

    def _pin(self, pin: Pin, frame: Frame, gap: float) -> tuple[dict, list]:
        out = round(frame.angle(pin.direction))  # 从器件往外
        dx, dy = _turn((1, 0), out)
        inner, length = frame((pin.x, pin.y)), pin.length - gap
        x, y = inner[0] + dx * length, inner[1] + dy * length
        upright, back = out % 180 == 90, out in (180, 270)
        style = lambda shown: {"valueVisible": shown, "rotation": 90 if upright else 0, **_font(Font(), None)}
        shape = ("INVERTED_CLOCK" if pin.clock else "INVERTED") if pin.inverted else "CLOCK" if pin.clock else "NONE"
        kind = _PIN_TYPES[pin.electrical] if 0 <= pin.electrical < len(_PIN_TYPES) else "Passive"
        return ({"display": not pin.hidden, "x": num(x), "y": num(y), "length": num(length), "rotation": (out + 180) % 360, "color": None, "pinShape": shape}, [
            ("Pin Name", {"value": overlined(pin.name), "x": num(inner[0] - 8 * dx), "y": num(inner[1] - 8 * dy), "align": "LEFT_MIDDLE" if back else "RIGHT_MIDDLE", **style(pin.show_name and not pin.hidden)}),
            ("Pin Number", {"value": pin.number, "x": num(inner[0] + 5 * dx), "y": num(inner[1] + 5 * dy), "align": "RIGHT_BOTTOM" if back else "LEFT_BOTTOM", **style(pin.show_number and not pin.hidden)}),
            ("Pin Type", {"value": kind, "x": None, "y": None, "align": "LEFT_BOTTOM", **style(False)})])

    def unplaced(self, number: int, part: Part) -> str:
        """板上没有的器件自己的编号。同一个器件的几个部件要相同。"""
        first = min((u.page, u.part.index) for u in self.whole[number, part.index])
        if first not in self.loose:
            self.loose[first] = "sch" + self.ids.hex16("unique", *first)
        return self.loose[first]

    def attributes(self, number: int, part: Part) -> list[tuple[str, str, Text | None]]:
        """器件的参数：[(名称, 值, 图上的文字)]。Altium 的 Comment 就是嘉立创EDA 的 Name。"""
        comment = next((p for p in part.parameters if p.name.lower() == "comment"), None)
        found = [("Name", self.design.value(number, part, comment.text) if comment else part.library_reference, comment)]
        found += [("Description", part.description, None)] * bool(part.description) + [("Multi-Part Group", "", None)] * (part.count > 1)
        same = lambda p: " ".join(self.design.value(number, part, p.text).split()) == " ".join(part.description.split())
        found.append(("Add into BOM", "no" if part.kind in (2, 4, 5) else "yes", None))
        done, rejected, filled = {"comment"}, (number, part.index) in self.design.rejected, self.design.filled.get((number, part.index), "")
        for p in part.parameters:
            key = p.name.strip()
            if key and key.lower() not in done:
                done.add(key.lower())
                own = key.lower() in _OWN_KEYS or key.lower() == "description" and bool(part.description) or (rejected or filled) and key.lower() == "supplier part" or filled and key.lower() == "supplier"
                if key.lower() != "description" or not own or not same(p):  # 另有一个叫 Description 的参数，和器件的描述一样的不用再写
                    found.append((f"{key} (Altium)" if own else key, self.design.value(number, part, p.text), p))
        return found + [(key, value, None) for key, value in _for_the_bom({key: value for key, value, _ in found}, rejected, filled).items()]

    def _missing_pictures(self) -> None:
        sheets = [page.sheet for page in self.schematic.pages]
        drawn = [d for s in sheets for d in (*s.frame_drawings, *s.drawings, *(d for p in s.parts if p.number in p.units for d in p.units[p.number][1])) if d.kind == "image" and not picture(d.data)]
        for text, count in (("图片没有嵌在 .SchDoc 里，里面只写着图片文件的路径，没有画出来", sum(not d.data for d in drawn)), ("图片的格式不认识，没有画出来", sum(bool(d.data) for d in drawn))):
            if count:
                self.notes.add(PENDING, text, count)

    # ---- 一页 ----

    def write(self, title: str, board: str, devices: dict[int, tuple[str, str, Document]], unique: dict[int, str], placed: dict[tuple[int, int], int],
              footprints: dict[str, Document] | None = None) -> SchematicFiles:
        """devices：PcbDoc 里的器件 → (器件文档的编号, 名称, 文档)，与 PCB 共用同一个器件。unique：PcbDoc 里的器件 → 两边认同一个器件用的编号。
        placed：(第几页, 器件记录) → PcbDoc 里的器件。footprints：封装的编号 → 文档，用到的在图页里也存一份。"""
        self.packages = {}
        for kind, count in self.design.unread.items():
            self.notes.add(PENDING, _UNREAD.get(kind, f"原理图里类型为 {kind} 的记录，不认识，没有迁移"), count)
        self._missing_pictures()
        for uuid, doc in (footprints or {}).items():
            self.packages.setdefault(doc.records[0].body["title"].lower(), uuid)
        uuid = self.ids.hex16("schematic", title)
        head = new_document("SCH", uuid, self.client, self.ms)
        head.add("META", "META", {"title": title, "source": "", "board": board, "zIndex": None})
        files, sheets, used = {f"sch/{title}/{title}.ecfg": eprj3.dumps([head])}, [], set()
        for number, page in enumerate(self.schematic.pages):
            name = base = _file_name(page.sheet.name)
            k = 1
            while name.lower() in used:
                k += 1
                name = f"{base}_{k}"
            used.add(name.lower())
            page_uuid = self.ids.hex16("sheet", number, name)
            sheets.append((page_uuid, name))
            files[f"sch/{title}/{name}.esch2"] = eprj3.dumps(_PageWriter(self, number, page, name, page_uuid, uuid, devices, unique, placed, footprints or {}).documents())
        return SchematicFiles(files, title, uuid, sheets, self.names, len(self.symbols))


class _PageWriter:
    def __init__(self, writer: SchematicWriter, number: int, page: Page, name: str, uuid: str, schematic: str, devices, unique, placed, footprints) -> None:
        self.w, self.number, self.page, self.sheet = writer, number, page, page.sheet
        self.devices, self.unique, self.placed, self.footprints = devices, unique, placed, footprints
        self.pins: dict[Point, list[str]] = defaultdict(list)  # 接线点 → 那里的引脚，写成 器件编号-引脚编号
        self.tagged: set[tuple[int, int]] = set()  # 标签已经写出的接线点
        self.doc = new_document("SCH_PAGE", uuid, writer.client, writer.ms)
        self.doc.add("META", "META", {"title": name, "schematic": schematic, "source": "", "zIndex": number + 1})
        self.doc.add("CANVAS", "CANVAS", {"originX": 0, "originY": 0, "yAxisDirection": "up"})
        self.library: dict[str, Document] = {}  # 这一页用到的符号、器件文档
        self.z = 0

    def documents(self) -> list[Document]:
        self._frame()
        for d in self.sheet.drawings:
            for item in drawing_items(d, Frame()):
                self._add(*item, "drawing", d.index)
        for symbol in self.sheet.symbols:
            self._sheet_symbol(symbol)
        self._harnesses()
        for x0, y0, x1, y1 in self.sheet.masks:  # 编译屏蔽，嘉立创EDA 里叫屏蔽区域，两边的规则相同
            self._add("MASK_REGION", {"dotX1": num(x0), "dotY1": num(y1), "dotX2": num(x1), "dotY2": num(y0), "expandWidth": num(x1 - x0), "expandHeight": num(y1 - y0), "maskExpand": True,
                                      "strokeColor": None, "strokeWidth": 1, "strokeStyle": "SOLID", "fillColor": None, "fillStyle": "SOLID"}, "mask", x0, y0, x1, y1)
        for t in self.sheet.texts:
            for k, item in enumerate(text_items(t, self._resolved(t.text), Frame())):
                self._add(*item, "text", t.index, k)
        self._buses()
        self._wires()
        self._bridges()
        for power in self.sheet.powers:
            self._power(power)
        for port in self.sheet.ports:
            self._port(port)
        for part in self.sheet.parts:
            self._part(part)
        for mark in self.sheet.directives:
            self._directive(mark)
        self._no_connects()
        order = {"SYMBOL": 0, "FOOTPRINT": 1, "DEVICE": 2}
        return [*sorted(self.library.values(), key=lambda d: order[d.doc_type]), self.doc]

    # ---- 小零件 ----

    def _add(self, type_: str, body: dict, *key) -> str:
        self.z += 1
        id_ = self.w.ids.hex16("sch", self.number, type_, *key)
        self.doc.add(type_, id_, {"partId": "", "groupId": "", "locked": False, "zIndex": self.z, **body, "yAxisDirection": "up"})
        return id_

    def _attr(self, parent: str, key: str, value: str, text: dict | None = None) -> None:
        self._add("ATTR", {"parentId": parent, "key": key, "keyVisible": False, **_hidden(value), **(text or {})}, parent, key)

    def _component(self, symbol: _Symbol, device: str, part: int, x: float, y: float, rotation: int, mirrored: bool, *key) -> str:
        id_ = self._add("COMPONENT", {"partId": symbol.part_ids[part], "x": num(x), "y": num(y), "rotation": rotation, "isMirror": mirrored, "attrs": {}}, *key)
        self.library.setdefault(symbol.uuid, symbol.doc)
        self._attr(id_, "Symbol", symbol.uuid)
        self._attr(id_, "Device", device)
        return id_

    def _own(self, symbol: _Symbol, attributes: dict[str, str]) -> str:
        device = self.w._device(symbol, attributes)
        self.library.setdefault(device.uuid, device)
        return device.uuid

    def _resolved(self, text: str) -> str:
        return resolve(text, lambda name: self.w.design.parameter(self.number, name))

    # ---- 图框 ----

    def _frame(self) -> None:
        sheet = self.sheet
        items = [item for d in sheet.frame_drawings for item in drawing_items(d, Frame())]
        items += [item for t in sheet.frame_texts for item in text_items(t, self._resolved(t.text), Frame())]
        title = sheet.template.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0] or "图框"
        settings = {"Width": str(num(sheet.width)), "Height": str(num(sheet.height)), "Border": "1" if sheet.border else "0", "X Region Count": str(sheet.zones[0]), "Y Region Count": str(sheet.zones[1]),
                    "Blade Width": str(num(sheet.margin)), "Region Start": "1", "Title Block": "1", "Title Block Position": "3", "Color": ""}
        symbol = self.w._symbol(title, _FRAME, [(1, "1", [], items)], [])
        id_ = self._component(symbol, self._own(symbol, settings), 1, 0, 0, 0, False, "frame")
        for key, value in settings.items():
            self._attr(id_, key, value)

    def _sheet_symbol(self, s: SheetSymbol) -> None:
        """图纸符号画成图形：框、入口和文字。图与图之间靠网络名连。"""
        self.w.notes.add(CHANGED, "图纸符号画成图形，每张图是单独的一页，图与图之间靠网络名连接")
        box = Drawing(s.index, "rect", ((s.x, s.y - s.height), (s.x + s.width, s.y)), True, color=s.color, width=1, fill=s.fill)
        self._add(*drawing_items(box, Frame())[0], "sheet symbol", s.index)
        for t in (s.name, s.file):
            if t is not None and not t.hidden:
                for item in text_items(t, t.text, Frame()):
                    self._add(*item, "sheet symbol text", t.index)
        for e in s.entries:
            self._entry(e, s.color)

    def _entry(self, e: Entry, color: int | None) -> None:
        """图纸符号、线束连接器边上的入口：一个小三角，加上名称。"""
        inward = _turn((1, 0), {0: 0, 1: 180, 2: 270, 3: 90}[e.side])
        shape = [(e.x, e.y), (e.x + 4 * inward[0] + 3 * inward[1], e.y + 4 * inward[1] + 3 * inward[0]), (e.x + 4 * inward[0] - 3 * inward[1], e.y + 4 * inward[1] - 3 * inward[0])]
        self._add(*drawing_items(Drawing(e.index, "poly", tuple(shape), True, color=color, width=1), Frame())[0], "entry", e.index)
        label = Text(e.index, e.x + 7 * inward[0], e.y + 7 * inward[1], e.name, e.font, e.color, 90 if e.side > 1 else 0, {0: 3, 1: 5, 2: 5, 3: 3}[e.side])
        for item in text_items(label, overlined(e.name), Frame()):
            self._add(*item, "entry text", e.index)

    def _harnesses(self) -> None:
        """线束画成图形。嘉立创EDA 没有线束，里面的每根线靠网络名连。"""
        for cable in self.sheet.cables:
            for item in drawing_items(Drawing(cable.index, "poly", cable.points, color=cable.color, width=2), Frame()):
                self._add(*item, "cable", cable.index)
        for h in self.sheet.harnesses:
            self.w.notes.add(CHANGED, "线束和线束连接器画成图形，里面的每根线靠网络名连接：嘉立创EDA 没有线束")
            box = Drawing(h.index, "rect", ((h.x, h.y - h.height), (h.x + h.width, h.y)), True, color=h.color, width=1, fill=h.fill)
            self._add(*drawing_items(box, Frame())[0], "harness", h.index)
            if h.kind is not None and not h.kind.hidden:
                for item in text_items(h.kind, h.kind.text, Frame()):
                    self._add(*item, "harness text", h.index)
            for e in h.entries:
                self._entry(e, h.color)

    # ---- 总线和导线 ----

    def _buses(self) -> None:
        sheet, bundles, groups = self.sheet, Bundles(self.sheet), defaultdict(list)
        for bus in sheet.buses:
            groups[bundles.of(bus)].append(bus)
        named = [(port.name, port.ends) for port in sheet.ports] + [(e.name, [(e.x, e.y)]) for s in sheet.symbols for e in s.entries]
        for bundle, buses in groups.items():
            group = self._add("BUS", {"busEntry": {}}, "bus", bundle)
            lines = [(bus, a, b) for bus in buses for a, b in zip(bus.points, bus.points[1:]) if a != b]
            label, *others = bundles.labels.get(bundle) or [None]
            if label is not None:
                self._attr(group, "NET", _bus_name(label.text), {"valueVisible": True, "x": num(label.x), "y": num(label.y), "rotation": label.rotation, "align": _ALIGN[label.align % 9], **_font(label.font, label.color)})
            elif lines and (name := next((name for name, ends in named if members(name) and bundles.at(ends) == bundle), None)):
                self._attr(group, "NET", _bus_name(name), self._faint([(a, b) for _, a, b in lines], False))
            for t in others:
                self._add(*text_items(t, t.text, Frame())[0], "bus label", t.index)
            for j, (bus, a, b) in enumerate(lines):
                self._add("LINE", _segment(group, a, b, ink(bus.color), _WIDTHS[min(max(bus.width, 0), 3)]), "bus", bundle, j)
        for entry in sheet.entries:  # 总线入口只是一小段斜线
            self._add("POLY", {"points": _dots(entry.points), "closed": False, "strokeColor": ink(entry.color), "strokeStyle": "SOLID", "strokeWidth": 1, "fillColor": None, "fillStyle": "NONE"}, "bus entry", entry.index)

    def _wires(self) -> None:
        """连着的导线写成一组，写明网络名；客户端只认同一组里的连接。一组上有几个标签的，按标签分成几组，每组显示一个，靠名字相连。"""
        stops, colors, spots = self._stops(), {w.index: w for w in self.sheet.wires}, self.w.tags[self.number]
        pieces, breaks = [], _Stops([*stops, *((t.x, t.y) for t in spots.values())])  # (导线的编号, 起点, 终点)：在每个接点、标签处断开
        for wire in self.sheet.wires:
            points = _broken(wire, breaks)
            pieces += [(wire.index, a, b) for a, b in zip(points, points[1:])]
        near = defaultdict(list)
        for k, (_, a, b) in enumerate(pieces):
            near[_grid(a)].append(k)
            near[_grid(b)].append(k)
        cables = Segments(self.sheet.cables)
        for spot in sorted(spots.keys() - near.keys() - self.w.bare[self.number].keys()):  # 压在线束上的是线束的名称；悬空的本来就不起作用
            label = spots[spot]
            if not cables.at(spot):
                self.w.notes.add(PENDING, "没有压在导线上的网络标签，原来就不起作用，写成了文字")
            for item in text_items(replace(label, box=None), overlined(label.text), Frame()):
                self._add(*item, "loose label", label.index)
        flags = {_grid((p.x, p.y)) for p in self.sheet.powers} | {_grid(end) for port in self.sheet.ports for end in port.ends}
        for number, (owned, label) in enumerate(_groups(pieces, near, spots)):
            net = self.w.nets.wires[self.number, pieces[owned[0]][0]]
            group = self._add("WIRE", {}, "wire", number)
            if (name := self.w.names.get(net) or (overlined(label.text) if label is not None else None)) is not None:  # 屏蔽掉的导线没有网络，标签照原样写
                if label is not None:
                    shown = self._tag(label, name)
                else:
                    shown = self._faint([pieces[k][1:] for k in owned], bool(flags & {end for k in owned for end in (_grid(pieces[k][1]), _grid(pieces[k][2]))}))
                self._attr(group, "NET", name, shown)
            for j, k in enumerate(owned):
                index, a, b = pieces[k]
                wire = colors[index]
                self._add("LINE", _segment(group, a, b, ink(wire.color), None if wire.width <= 1 else _WIDTHS[min(wire.width, 3)]), "wire", number, j)

    def _tag(self, label: Text, name: str) -> dict:
        """网络标签写在原来的位置。"""
        if overlined(label.text) != name:
            self.w.notes.add(CHANGED, "网络标签改成了 PcbDoc 里的网络名：嘉立创EDA 里一个网络只有一个名字")
        return {"valueVisible": True, "x": num(label.x), "y": num(label.y), "rotation": label.rotation, "align": _ALIGN[label.align % 9], **_font(label.font, label.color)}

    def _faint(self, lines: list[tuple[Point, Point]], flagged: bool) -> dict:
        """原来没有标签的网络，名字怎么写。接着电源、端口的可以不显示；别的客户端一定会显示，用浅灰色的小字写在最长的一段上，不抢眼。"""
        a, b = max(lines, key=lambda l: (abs(l[0][0] - l[1][0]) + abs(l[0][1] - l[1][1]), abs(l[0][0] - l[1][0])))
        middle = {"x": num((a[0] + b[0]) / 2), "y": num((a[1] + b[1]) / 2), "rotation": 0 if a[1] == b[1] else 90, "align": "CENTER_BOTTOM"}
        return middle if flagged else {**middle, **_font(Font(), None), "color": "#B4B4B4", "fontSize": 4, "valueVisible": True}

    def _bridge(self, a: Point, b: Point, net: int | None, *key, **shown) -> None:
        """补上的一小段导线，从接线点 a 到 b。接线点上有网络标签的，显示在这段导线上。"""
        group = self._add("WIRE", {}, "bridge", *key)
        if (name := self.w.names.get(net)) is not None:
            label = self.w.tags[self.number].get(_grid(a)) if _grid(a) in self.w.bare[self.number] and _grid(a) not in self.tagged else None
            self.tagged.add(_grid(a))
            self._attr(group, "NET", name, self._tag(label, name) if label else {**self._faint([(a, b)], key[0] in ("power", "port")), **shown})
        self._add("LINE", _segment(group, a, b), "bridge", *key)

    def _bridges(self) -> None:
        done = set()
        for pin in (pin for part in self.sheet.parts for pin in part.pins):
            net, (x, y) = self.w.nets.pins[self.number, pin.index], pin.end
            if near := (self.number, pin.index) in self.w.almost:
                comp = self.placed.get((self.number, next(part.index for part in self.sheet.parts if any(p is pin for p in part.pins))))
                self.w.notes.add(PENDING, "引脚离导线的端点不到 3 mil，却没有连上：原设计就是这样，Altium 没有连。看一眼是不是画的时候没有对准", at=[("components", comp)] if comp is not None else ())
            if (self.number, pin.index) in self.w.shorter or near and (self.number, pin.index) not in self.w.idle:
                dx, dy = _turn((1, 0), pin.direction)
                self._bridge((x, y), (x - dx * _gap(pin), y - dy * _gap(pin)), net, "pin", pin.index)
            elif (stub := self.w.stubs.get((self.number, pin.index))) is not None and stub[0].end not in done:
                near, far = stub[0].end, stub[1]
                done.add(near)
                self.w.notes.add(CHANGED, "隐藏的引脚靠名字接到网络，嘉立创EDA 没有这个办法，在器件边上补了一小段写着网络名的导线" if pin.by_name else
                                 "几个部件都画了同一个引脚，只有一处接了线。嘉立创EDA 里编号相同的引脚要接同一个网络，空着的补了一小段写着网络名的导线")
                beyond = far[0] + (far[0] - near[0]) * 0.6, far[1] + (far[1] - near[1]) * 0.6  # 名字从导线外面的一头往外写
                self._bridge(near, far, net, "stub", pin.index, x=num(beyond[0]), y=num(beyond[1]), align="LEFT_MIDDLE" if far[0] > near[0] or far[1] > near[1] else "RIGHT_MIDDLE")
        for spot, pins in self.w.bare[self.number].items():  # 引脚没有长度可以缩短的，往外补一段
            for pin in pins if len(pins) == 1 and pins[0].length <= 0 else ():
                dx, dy = _turn((5, 0), pin.direction)
                self._bridge(pin.end, (pin.end[0] + dx, pin.end[1] + dy), self.w.nets.pins[self.number, pin.index], "pin", pin.index)

    def _stops(self) -> list[Point]:
        """导线上要断开的点：别的导线的端点、引脚、电源、端口和手工结点。"""
        sheet = self.sheet
        return [*(p for w in sheet.wires for p in (w.points[0], w.points[-1])), *(pin.end for pin in self.w.placed_pins[self.number]), *((p.x, p.y) for p in sheet.powers),
                *(end for port in sheet.ports for end in port.ends), *((e.x, e.y) for s in sheet.symbols for e in s.entries), *sheet.junctions]

    # ---- 电源和端口 ----

    def _net_at(self, kind: str, index: int) -> int | None:
        return self.w.nets.others.get((self.number, kind, index))

    def _power(self, p: Power) -> None:
        name = self.w.names.get(self._net_at("power", p.index), p.net)
        if name != p.net:
            self.w.notes.add(CHANGED, "电源端口改成了 PcbDoc 里的网络名：嘉立创EDA 里一个网络只有一个名字")
        bars, lines, away = _POWER_SHAPES.get(p.style, ([], [], 18))
        plain = {"strokeColor": ink(p.color), "strokeStyle": "SOLID", "strokeWidth": 1, "fillColor": None, "fillStyle": "NONE"}
        items = [("POLY", {"points": _dots([(x, h), (x, -h)]), "closed": False, **plain}) for x, h in bars] + [("POLY", {"points": _dots(line), "closed": False, **plain}) for line in lines]
        if p.style == 0 or p.style not in _POWER_SHAPES:
            items = [("CIRCLE", {"centerX": 13, "centerY": 0, "radius": 3, **plain})]
        stem, at = {7: 20, 8: 16, 9: 16, 10: 20}.get(p.style, 10), (p.x, p.y)
        if _grid(at) in self.w.bare[self.number]:  # 直接贴在引脚上：竖杆改用导线画
            step = _turn((stem, 0), p.rotation)
            self._bridge(at, (at[0] + step[0], at[1] + step[1]), self._net_at("power", p.index), "power", p.index)
            at, items, stem = (at[0] + step[0], at[1] + step[1]), [(kind, _shifted(body, -stem)) for kind, body in items], 0
        pin = ({"display": True, "x": 0, "y": 0, "length": stem, "rotation": 0, "color": None, "pinShape": "NONE"}, _plain_pin("1", "IN"))
        symbol = self.w._symbol(name, _NETFLAG, [(1, "1", [pin], items)], [("Name", _hidden(name)), ("Global Net Name", _hidden(name))])
        id_ = self._component(symbol, self._own(symbol, {"Name": name, "Global Net Name": name}), 1, *at, p.rotation, False, "power", p.index)
        size = p.font.size
        x, y, align = {0: (away, -size / 2, 0), 90: (0, away, 1), 180: (-away, -size / 2, 2), 270: (0, -away - size, 1)}[p.rotation]
        self._attr(id_, "Name", name, {"valueVisible": p.show, "x": num(p.x + x), "y": num(p.y + y), "rotation": 0, "align": _ALIGN[align], **_font(p.font, p.color)})
        self._attr(id_, "Global Net Name", name)

    def _port(self, p: Port) -> None:
        name = self.w.names.get(self._net_at("port", p.index), p.name)
        if name != p.name and self.w.cables[self.number].of(("port", p.index)) is None:
            self.w.notes.add(CHANGED, "端口改成了 PcbDoc 里的网络名：嘉立创EDA 里一个网络只有一个名字")
        busy = {_grid(q) for q in self._stops_without(p)} | {_grid(q) for w in (*self.sheet.wires, *self.sheet.buses) for q in w.points}
        length, half, tip = p.width, p.height / 2, min(p.height / 2, p.width / 2)
        near, far = p.ends
        end = far if _grid(near) not in busy and _grid(far) in busy else near  # 接了线的一头是符号的原点
        turn = 90 if p.vertical else 0
        if end == far:
            turn += 180
        if _grid(end) in self.w.bare[self.number] and length > 20:  # 直接贴在引脚上：端口缩短一截，补上导线
            step = _turn((10, 0), turn)
            moved = end[0] + step[0], end[1] + step[1]
            self._bridge(end, moved, self._net_at("port", p.index), "port", p.index)
            near, far = (moved, far) if end == near else (near, moved)
            end, length = moved, length - 10
        left, right = (0 if p.io in (0, 1) else tip), (0 if p.io in (0, 2) else tip)  # 输出尖头朝外，输入朝里，双向两头都尖
        if end == near:
            left, right = (tip if p.io in (2, 3) else 0), (tip if p.io in (1, 3) else 0)
        shape = [(left, half), (0, 0), (left, -half), (length - right, -half), (length, 0), (length - right, half), (left, half)]
        if self.w.cables[self.number].of(("port", p.index)) is not None:
            corners = tuple((end[0] + q[0], end[1] + q[1]) for q in (_turn(q, turn % 360) for q in shape[:-1]))
            self._add(*drawing_items(Drawing(p.index, "poly", tuple(dict.fromkeys(corners)), True, color=p.color, width=1, fill=p.fill), Frame())[0], "port", p.index)
            (x1, y1), (x2, y2) = sorted((near, far))
            for item in text_items(Text(p.index, (x1 + x2) / 2, (y1 + y2) / 2, p.name, p.font, p.text_color, 90 if p.vertical else 0, 4), p.name, Frame()):
                self._add(*item, "port text", p.index)
            return
        items = [("POLY", {"points": _dots(dict.fromkeys(shape[:-1]), True), "closed": True, "strokeColor": ink(p.color), "strokeStyle": "SOLID", "strokeWidth": 1, "fillColor": ink(p.fill, {0x80FFFF}), "fillStyle": "SOLID"})]
        pin = ({"display": True, "x": 0, "y": 0, "length": 0, "rotation": 0, "color": None, "pinShape": "NONE"}, _plain_pin("1", ("BI", "OUT", "IN", "BI")[p.io % 4]))
        symbol = self.w._symbol(name, _NETPORT, [(1, "1", [pin], items)], [("Name", _hidden(name))])
        id_ = self._component(symbol, self._own(symbol, {"Name": name}), 1, *end, turn % 360, False, "port", p.index)
        (x1, y1), (x2, y2) = sorted((near, far))
        x, y = {1: (x1, y1), 2: (x2, y2)}.get(p.align, ((x1 + x2) / 2, (y1 + y2) / 2))
        inset = {1: 5, 2: -5}.get(p.align, 0)
        x, y = (x, y + inset) if p.vertical else (x + inset, y)
        self._attr(id_, "Name", name, {"valueVisible": True, "x": num(x), "y": num(y), "rotation": 90 if p.vertical else 0, "align": {1: "LEFT_MIDDLE", 2: "RIGHT_MIDDLE"}.get(p.align, "CENTER_MIDDLE"),
                                       **_font(p.font, p.text_color)})

    def _stops_without(self, port: Port) -> list[Point]:
        sheet = self.sheet
        return [*(pin.end for pin in self.w.placed_pins[self.number]), *((p.x, p.y) for p in sheet.powers), *(end for q in sheet.ports if q is not port for end in q.ends)]

    def _directive(self, mark: Mark) -> None:
        """参数标记：差分对画成两条并排的线，别的（例如归到哪个网络类）画成小圆圈，写上名字。只是给人看的，规则和差分对本身写在 PCB 上。"""
        pair = any(p.name.lower() == "differentialpair" for p in mark.parameters)
        plain = {"strokeColor": None, "strokeStyle": "SOLID", "strokeWidth": 1, "fillColor": None, "fillStyle": "NONE"}
        lines = [[(0, 0), (5, 5), (9, 5), (11, 3), (15, 3), (17, 5), (21, 5)], [(5, 8), (9, 8), (11, 10), (15, 10), (17, 8), (21, 8)]] if pair else [[(0, 0), (6, 6)], [(10, 7), (10, 11)], [(10, 13), (10, 14)]]
        items = [("POLY", {"points": _dots(line), "closed": False, **plain}) for line in lines] + ([] if pair else [("CIRCLE", {"centerX": 10, "centerY": 10, "radius": 6, **plain})])
        symbol = self.w._symbol(mark.name or "参数", _PAIR if pair else _GRAPHIC, [(1, "-1" if pair else "1", [], items)], [("Name", _hidden(mark.name))])
        own = {"Name": mark.name, "Add into BOM": "no", "Convert to PCB": "no", **({"DifferentialPair": "True"} if pair else {})}
        id_ = self._component(symbol, self._own(symbol, own), 1, mark.x, mark.y, 0, False, "directive", mark.index)
        self._attr(id_, "Name", mark.name, {"valueVisible": not pair, "x": num(mark.x + 18), "y": num(mark.y + 6), "align": "LEFT_BOTTOM"})
        for p in mark.parameters:
            if p.name and p.name.lower() not in _OWN_KEYS:
                self._attr(id_, p.name, p.text)

    # ---- 器件 ----

    def _part(self, part: Part) -> None:
        w = self.w
        comp = self.placed.get((self.number, part.index))
        mounted = next((w.packages[f.lower()] for f in part.footprints[:1] if f.lower() in w.packages), "") if comp is None and part.kind not in (1, 2) else ""
        plain = comp is None and not mounted and part.kind in (2, 4, 5) and not any(pins for pins, *_ in part.units.values())  # 标题栏之类：没有引脚，不在板上，也不进 BOM
        symbol = w.part_symbol(self.number, part, _GRAPHIC if plain else _PART)
        designator, footprint, written = w.design.designator(self.number, part), "", part.designator.text if part.designator else ""
        if designator != written:
            w.notes.add(PENDING if re.fullmatch(re.escape(written) + r"_\d+", designator) and (comp is None or designator != w.match.designators[comp]) else CHANGED,
                        "位号重复的器件，图上加了序号：嘉立创EDA 按位号认器件，不能重复" if comp is None or designator != w.match.designators[comp] else "位号用 PCB 上的：同一张图用了几次，或者原设计在整块板子上另外编过位号")
        if comp is not None:
            device, _, doc = self.devices[comp]
            self.library.setdefault(device, doc)
            unique, footprint = self.unique[comp], doc.records[0].body["attributes"].get("Footprint", "")
        else:  # 板上没有。板上别处有同名封装的就用它，更新 PCB 时会补到板上，和 Altium 里一样；没有封装的写成“不转 PCB”，否则客户端整个不肯更新 PCB
            footprint = mounted
            device = self._own(symbol, {"Designator": re.sub(r"[\d?]+.*$", "", designator) + "?", "Name": part.library_reference, "Description": part.description, "Add into BOM": "yes",
                                        "Convert to PCB": "yes" if footprint else "no", **({"Footprint": footprint} if footprint else {})})
            unique = w.unplaced(self.number, part)
        if footprint in self.footprints:
            self.library.setdefault(footprint, self.footprints[footprint])
        id_ = self._component(symbol, device, part.number, part.x, part.y, part.rotation, part.mirrored, "part", part.index)
        shown = lambda t: {"valueVisible": not t.hidden, "x": num(t.x), "y": num(t.y), "rotation": t.rotation, "align": _ALIGN[t.align % 9], **_font(t.font, t.color)}
        self._attr(id_, "Designator", designator, shown(part.designator) if part.designator else None)
        self._attr(id_, "Unique ID", unique)
        self._attr(id_, "Channel ID", unique)  # 不写的话客户端自己取一个，与 PCB 上的不同，就说两边不一致
        if footprint:
            self._attr(id_, "Footprint", footprint)
        elif part.footprints:
            self._attr(id_, "Origin Footprint", part.footprints[0])
        self._attr(id_, "Convert to PCB", "yes" if footprint else "no")
        for key, value, text in w.attributes(self.number, part):
            self._attr(id_, key, value, shown(text) if text else None)
            if text is None and key in ("Manufacturer", "Manufacturer Part", "Supplier Part"):
                w.notes.add(CHANGED, {"Supplier Part": "补上的立创商城编号，写在 BOM 认的“供应商编号”里。是哪些，见“料号”那一项" if (self.number, part.index) in w.design.filled else
                                      "器件参数里的立创商城编号，另写了一份到 BOM 认的“供应商编号”里"}.get(key, "器件参数里的制造商、制造商料号，另写了一份到 BOM 认的名称里"))
        for k, pin in enumerate(part.pins):
            if (self.number, pin.index) not in w.stubs:
                self.pins[pin.end].append(f"{id_}-{symbol.pin_ids[part.number, k]}")

    def _no_connects(self) -> None:
        """不查错标记：只有放在引脚上的能写，写成引脚的“非连接标识”。"""
        for mark in self.sheet.no_erc:
            pins = self.pins.get((mark.x, mark.y), [])
            wired = any((mark.x, mark.y) in (w.points[0], w.points[-1]) for w in self.sheet.wires)
            if not pins or wired:
                self.w.notes.add(PENDING, "不查错标记（No ERC）放在导线上的没有写出，嘉立创EDA 只能放在引脚上")
                continue
            for pin in pins:
                self._attr(pin, "NO_CONNECT", "yes", {"x": num(mark.x), "y": num(mark.y)})


# ---- 小工具 ----


_BOM = {  # 嘉立创EDA 的 BOM 认的名称 → Altium 里常见的写法，去掉空格和符号、不分大小写地比
    "Manufacturer": ("manufacturer1", "manufacturername", "mfr", "mfg", "mfrname", "mfgname", "制造商", "厂家", "厂商", "品牌"),
    "Manufacturer Part": ("manufacturerpartnumber", "manufacturerpartnumber1", "manufacturerpart1", "mpn", "mfrpart", "mfrpartnumber", "mfgpart", "mfgpartnumber", "partnumber", "制造商编号", "制造商料号", "制造商零件编号", "厂家型号", "厂商型号"),
}


def _for_the_bom(own: dict[str, str], rejected: bool = False, filled: str = "") -> dict[str, str]:
    """BOM 要用、却写在别的名称下面的参数，另写一份：制造商、制造商料号，以及立创商城编号（C 加数字），客户端下单认的是“供应商编号”（Supplier Part）。

    rejected：编号和图上的值或者板上的封装对不上（见 parts.py），不写。filled：补上的编号（见 fill.py），图上原来的供应商和编号改名留着。
    """
    present = {key.lower() for key, value in own.items() if value.strip()}
    plain = {re.sub(r"[\W_]+", "", key).lower(): value.strip() for key, value in reversed(own.items()) if value.strip()}
    found = {name: value for name, others in _BOM.items() if name.lower() not in present and (value := next((plain[o] for o in others if o in plain), ""))}
    if filled:
        found |= {"Supplier Part": filled, "Supplier": "LCSC"}
    elif "supplier part" not in present and not rejected and (number := number_of(own)):
        found |= {"Supplier Part": number} | ({} if "supplier" in present else {"Supplier": "LCSC"})
    return {key: value for key, value in found.items() if key.lower() not in {k.lower() for k in own}}


_NEAR = 0.3  # 引脚和导线的端点差这么一点，客户端就算连上了（量出来的，0.2 连，0.3 不连）
_NEARBY = sorted(((along, aside) for along in range(-60, 61, 5) for aside in range(-100, 101, 5)), key=lambda d: (3 * abs(d[0]) + abs(d[1]), d[0] > 0, d[1] > 0))  # 引脚朝右时往哪里挪，从近到远。先往两边挪，网络名才不会叠在一起


def _bare_contacts(sheet: Sheet, placed: list[Pin], tags: dict[tuple[int, int], Text]) -> dict[tuple[int, int], list[Pin]]:
    """没有导线、几样东西直接碰在一起的点 → 其中要缩短的引脚。有电源或端口的，缩短电源、端口就行；只有引脚的，留一个，其余的缩短；
    只有一个引脚、上面是网络标签或者图纸入口的，缩短它自己。都没有长度可以缩短的，留一个，由它往外补一段。"""
    wired = [(_grid(a), _grid(b)) for w in sheet.wires for a, b in zip(w.points, w.points[1:])]
    pins, others = defaultdict(list), Counter(_grid((p.x, p.y)) for p in sheet.powers) + Counter(_grid(end) for port in sheet.ports for end in port.ends)
    for pin in placed:
        pins[_grid(pin.end)].append(pin)
    found, entries = {}, {_grid((e.x, e.y)) for s in (*sheet.symbols, *sheet.harnesses) for e in s.entries}  # 入口只画成图形，要靠导线上的网络名
    for point in pins.keys() | others.keys():
        here = list({p.index: p for p in reversed(pins.get(point, []))}.values())[::-1]  # 一个引脚接几个焊盘的，算一个
        if len(here) + others[point] + (point in tags) + (point in entries) > 1 and not any(_on(point, a, b) for a, b in wired):
            found[point] = [p for p in here[1 if others[point] or len(here) > 1 else 0 :] if p.length > 0] or ([] if others[point] else [p for p in here if p.length > 0][:1] or here[:1])
    return found


def _untouched(sheet: Sheet, placed: list[Pin], bare: dict) -> list[Pin]:
    """没有碰着导线，也没有碰着别的东西的引脚。"""
    wires = Segments(sheet.wires)
    return [pin for pin in placed if (spot := _grid(pin.end)) not in bare and not wires.at(spot)]


def _gap(pin: Pin) -> float:
    """缩短多少。"""
    return min(5.0, pin.length / 2)


def _segment(group: str, a: Point, b: Point, color: str | None = None, width: int | None = None) -> dict:
    return {"lineGroup": group, "startX": num(a[0]), "startY": num(a[1]), "endX": num(b[0]), "endY": num(b[1]), "strokeColor": color, "strokeStyle": None, "strokeWidth": width, "fillColor": None, "fillStyle": None}


def _bus_name(name: str) -> str:
    """D[0..7] → D[0:7]"""
    return re.sub(r"\[\s*(\d+)\s*\.\.\s*(\d+)\s*\]", r"[\1:\2]", name)


def _shifted(body: dict, dx: float) -> dict:
    """图形沿 X 挪动。电源符号里只有折线和圆。"""
    if "points" in body:
        return {**body, "points": [{"x": num(q["x"] + dx), "y": q["y"]} for q in body["points"]]}
    return {**body, "centerX": num(body["centerX"] + dx)}


def _natural(text: str) -> list:
    return [(0, int(p)) if p.isdigit() else (1, p) for p in re.findall(r"\d+|\D+", text)]


def _letter(number: int) -> str:
    return chr(64 + number) if number <= 26 else str(number)


def _reference(name: str, uuid: str) -> str:
    return json.dumps({"name": name, "uuid": uuid, "source": ""}, ensure_ascii=False, separators=(",", ":"))


def _file_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "图页"


def _hidden(value: str) -> dict:
    return {"value": value, "valueVisible": False, "x": None, "y": None, "rotation": 0, "align": "LEFT_BOTTOM", **_font(Font(), None)}


def _plain_pin(number: str, kind: str) -> list[tuple[str, dict]]:
    return [("Pin Name", _hidden(number)), ("Pin Number", _hidden(number)), ("Pin Type", _hidden(kind))]


def overlined(name: str) -> str:
    r"""上划线：Altium 在每个字母后面加反斜杠（R\S\T\），嘉立创EDA 在前后各加一个波浪号（~RST~）。"""
    if "\\" not in name:
        return name
    return re.sub(r"(?:[^\\]\\)+", lambda m: "~" + m[0].replace("\\", "") + "~", name)


class _Stops:
    """导线上要断开的点。导线几乎都是横平竖直的，按行、按列各存一份，查的时候只看同一行、同一列。"""

    def __init__(self, points: list[Point]) -> None:
        self.points, self.columns, self.rows = {_grid(p): p for p in points}, defaultdict(list), defaultdict(list)
        for spot in self.points:
            self.columns[spot[0]].append(spot)
            self.rows[spot[1]].append(spot)

    def between(self, a: tuple[int, int], b: tuple[int, int]) -> list[Point]:
        near = self.columns.get(a[0], ()) if a[0] == b[0] else self.rows.get(a[1], ()) if a[1] == b[1] else self.points
        return [self.points[spot] for spot in near if spot not in (a, b) and _on(spot, a, b)]


def _broken(wire: Wire, stops: _Stops) -> list[Point]:
    """导线的各个顶点，加上中间要断开的点。"""
    points = [wire.points[0]]
    for a, b in zip(wire.points, wire.points[1:]):
        ga, gb = _grid(a), _grid(b)
        points += sorted(stops.between(ga, gb), key=lambda p: (p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2)
        if gb != ga:
            points.append(b)
    return points


def _groups(pieces: list[tuple[int, Point, Point]], near: dict[tuple[int, int], list[int]], spots: dict[tuple[int, int], Text]) -> list[tuple[list[int], Text | None]]:
    """把首尾相接的小段归成组：[(其中的小段, 标签)]。一片连着的导线上有几个标签时，从各个标签出发往外分，每段归最近的那个。"""
    left, found = set(range(len(pieces))), []
    ends = [(_grid(a), _grid(b)) for _, a, b in pieces]
    while left:
        whole, todo = set(), [min(left)]
        while todo:  # 整片连着的
            k = todo.pop()
            if k not in whole:
                whole.add(k)
                todo += [n for end in ends[k] for n in near[end] if n not in whole]
        left -= whole
        marks = sorted({end for k in whole for end in ends[k] if end in spots})
        if len(marks) < 2:
            found.append((sorted(whole), spots[marks[0]] if marks else None))
            continue
        owner, waiting = {}, []
        for mark in marks:  # 每个标签先占紧挨着它的一段
            free = sorted(k for k in near[mark] if k not in owner)
            if free:
                owner[free[0]] = mark
                waiting.append(free[0])
        for k in waiting:
            for n in sorted(n for end in ends[k] for n in near[end]):
                if n not in owner:
                    owner[n] = owner[k]
                    waiting.append(n)
        for mark in dict.fromkeys(owner.values()):
            found.append((sorted(k for k, m in owner.items() if m == mark), spots[mark]))
    return found
