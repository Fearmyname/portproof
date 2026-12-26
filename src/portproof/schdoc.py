"""Altium 原理图（.SchDoc，二进制）的读取。

文件是 CFB 容器。FileHeader 流里是一条条属性记录，每条前面 4 字节是长度；第一条是文件头，后面的从 0 起编号，OwnerIndex 指的就是这个编号。
Additional 流里是新版本加的几类，Storage 流里是嵌入的图片。字段名的大小写各版本不同，一律转成大写。

坐标的单位是 10 mil，和嘉立创EDA 的原理图一样，Y 轴向上。角度都是逆时针的度数。
"""

from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass, field, replace
from pathlib import Path

from .cfb import CFBError, CompoundFile

Point = tuple[float, float]


class SchDocError(ValueError):
    """不是二进制的 SchDoc，或者文件损坏。"""


# ---- 中间表示 ----


@dataclass(frozen=True)
class Font:
    size: float = 10  # 磅
    name: str = ""
    bold: bool = False
    italic: bool = False
    underline: bool = False


@dataclass(frozen=True)
class Text:
    """位号、参数、网络标签、图上的说明文字。"""

    index: int
    x: float
    y: float
    text: str
    font: Font = Font()
    color: int | None = None  # 0xBBGGRR
    rotation: int = 0
    align: int = 0  # 0–8：从左下、中下、右下，到右上
    hidden: bool = False
    name: str = ""  # 参数名
    unique_id: str = ""
    box: tuple[float, float, float, float] | None = None  # 文本框的左、下、右、上；在框里自动换行
    background: int | None = None  # 文本框的底色
    border: int | None = None  # 文本框的边框颜色
    mirrored: bool = False


@dataclass(frozen=True)
class Drawing:
    """画图用的图元。kind：poly 折线（closed 时首尾相连）、rect、ellipse、arc、bezier、image。"""

    index: int
    kind: str
    points: tuple[Point, ...] = ()  # rect、image 是左下、右上两点；ellipse、arc 是圆心
    closed: bool = False
    radius: Point = (0, 0)  # 椭圆的两个半径；圆角矩形的圆角
    angles: tuple[float, float] = (0, 360)  # 圆弧从哪里到哪里
    color: int | None = None
    fill: int | None = None  # 不填充的为 None
    width: int = 0  # 0–3：最细、细、中、粗
    dash: int = 0  # 0–3：实线、虚线、点线、点划线
    file: str = ""  # 图片的文件名
    data: bytes = b""  # 嵌在文件里的图片


@dataclass(frozen=True)
class Pin:
    index: int
    x: float  # 靠器件的一头
    y: float
    length: float
    direction: int  # 从器件往外指的方向
    name: str
    number: str
    electrical: int = 0  # 0 输入，1 双向，2 输出，3 集电极开路，4 无源，5 高阻，6 发射极开路，7 电源
    show_name: bool = True
    show_number: bool = True
    hidden: bool = False
    net: str = ""  # 隐藏引脚直接接到的网络
    inverted: bool = False
    clock: bool = False
    unique_id: str = ""

    @property
    def end(self) -> Point:
        """接线的一头。"""
        dx, dy = _STEP[self.direction]
        return self.x + dx * self.length, self.y + dy * self.length

    @property
    def by_name(self) -> bool:
        """隐藏的引脚写明了网络，就直接接到那个网络上，不看它放在哪里。"""
        return self.hidden and bool(self.net)


@dataclass(frozen=True)
class Part:
    """图上的一个器件。多部件的器件，每个部件各有一条记录。"""

    index: int
    x: float
    y: float
    rotation: int
    mirrored: bool
    number: int  # 第几个部件，从 1 起
    count: int  # 一共几个部件
    library_reference: str
    description: str
    unique_id: str
    kind: int  # 0 标准，1 机械，2 图形，3 接网络的（进 BOM），4 接网络的（不进 BOM），5 标准（不进 BOM）
    designator: Text | None = None
    parameters: tuple[Text, ...] = ()
    units: dict[int, tuple[tuple[Pin, ...], tuple[Drawing, ...], tuple[Text, ...]]] = field(default_factory=dict)  # 第几个部件 → 它的引脚、图形和文字。没有画出来的也在里面
    footprints: tuple[str, ...] = ()  # 当前用的那个在最前面
    pads: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)  # 封装 → {引脚号: 焊盘号}，只有两边编号不同的
    renumbered: bool = False  # 引脚号已经换成了焊盘号

    @property
    def pins(self) -> tuple[Pin, ...]:
        """画出来的这个部件的引脚。"""
        return self.units.get(self.number, ((), (), ()))[0]

    def parameter(self, name: str) -> str | None:
        return next((p.text for p in self.parameters if p.name.lower() == name.lower()), None)

    def on(self, footprint: str) -> "Part":
        """引脚号换成这个封装的焊盘号。图上两边编号不同的，靠对应表相连；嘉立创EDA 没有对应表，编号要相同。
        一个引脚接几个焊盘的，变成叠在一起的几个引脚，只有第一个显示编号。"""
        table = {} if self.renumbered else next((t for name, t in self.pads.items() if name.lower() == footprint.lower()), {})
        if not table:
            return self

        def split(pin: Pin) -> list[Pin]:
            first, *others = table.get(pin.number, (pin.number,))
            return [replace(pin, number=first), *(replace(pin, number=n, show_name=False, show_number=False) for n in others)]

        return replace(self, units={k: (tuple(p for pin in pins for p in split(pin)), *rest) for k, (pins, *rest) in self.units.items()}, renumbered=True)


@dataclass(frozen=True)
class Wire:
    index: int
    points: tuple[Point, ...]
    color: int | None = None
    width: int = 1


@dataclass(frozen=True)
class Power:
    """电源端口。style：0 圆，1 箭头，2 横线，3 波浪，4 电源地，5 信号地，6 大地，7–10 是 GOST 的几种。"""

    index: int
    x: float
    y: float
    rotation: int
    style: int
    net: str
    show: bool = True
    color: int | None = None
    font: Font = Font()
    off_sheet: bool = False  # 离图连接器


@dataclass(frozen=True)
class Port:
    index: int
    x: float  # 左边或下边的一头
    y: float
    width: float
    height: float
    vertical: bool
    io: int  # 0 没有定，1 输出，2 输入，3 双向
    name: str
    color: int | None = None
    fill: int | None = None
    text_color: int | None = None
    font: Font = Font()
    harness: str = ""
    align: int = 0  # 文字：0 居中，1 靠左，2 靠右

    @property
    def ends(self) -> tuple[Point, Point]:
        return (self.x, self.y), ((self.x, self.y + self.width) if self.vertical else (self.x + self.width, self.y))


@dataclass(frozen=True)
class Entry:
    """图纸符号上的入口。"""

    index: int
    x: float
    y: float
    side: int  # 0 左，1 右，2 上，3 下
    name: str
    io: int = 0
    color: int | None = None
    font: Font = Font()
    harness: str = ""


@dataclass(frozen=True)
class SheetSymbol:
    """图纸符号：代表另外一张图。"""

    index: int
    x: float  # 左上角
    y: float
    width: float
    height: float
    unique_id: str
    name: Text | None
    file: Text | None
    entries: tuple[Entry, ...] = ()
    color: int | None = None
    fill: int | None = None


@dataclass(frozen=True)
class Harness:
    """线束连接器：一头接线束，另一头是里面的各根线。"""

    index: int
    x: float  # 左上角
    y: float
    width: float
    height: float
    side: int  # 哪一边接线束：0 左，1 右，2 上，3 下
    position: float  # 接线束的点离上边（在上、下两边的，离左边）多远
    kind: Text | None  # 线束的类型
    entries: tuple[Entry, ...] = ()
    color: int | None = None
    fill: int | None = None

    @property
    def end(self) -> Point:
        """接线束的一头。"""
        return _on_side(self.x, self.y, self.width, self.height, self.side, self.position)


@dataclass(frozen=True)
class Mark:
    """不查错标记（No ERC）和参数标记（差分对等）。"""

    index: int
    x: float
    y: float
    rotation: int = 0
    name: str = ""
    parameters: tuple[Text, ...] = ()


@dataclass
class Sheet:
    path: str
    unique_id: str
    width: float
    height: float
    color: int | None = None
    border: bool = True
    title_block: bool = False
    template: str = ""
    parts: list[Part] = field(default_factory=list)
    wires: list[Wire] = field(default_factory=list)
    buses: list[Wire] = field(default_factory=list)
    entries: list[Wire] = field(default_factory=list)  # 总线入口
    labels: list[Text] = field(default_factory=list)
    powers: list[Power] = field(default_factory=list)
    ports: list[Port] = field(default_factory=list)
    symbols: list[SheetSymbol] = field(default_factory=list)
    harnesses: list[Harness] = field(default_factory=list)
    cables: list[Wire] = field(default_factory=list)  # 线束
    junctions: list[Point] = field(default_factory=list)
    no_erc: list[Mark] = field(default_factory=list)
    directives: list[Mark] = field(default_factory=list)
    masks: list[tuple[float, float, float, float]] = field(default_factory=list)  # 编译屏蔽：左、下、右、上
    texts: list[Text] = field(default_factory=list)
    drawings: list[Drawing] = field(default_factory=list)
    frame_texts: list[Text] = field(default_factory=list)  # 图纸模板里的：图框、标题栏
    frame_drawings: list[Drawing] = field(default_factory=list)
    zones: tuple[int, int] = (4, 4)  # 图框横竖各分几个区
    margin: float = 20
    parameters: dict[str, str] = field(default_factory=dict)  # 图页的参数，标题栏里的 =Title 等取自这里
    unread: dict[int, int] = field(default_factory=dict)  # 没有读的记录：类型 → 条数

    @property
    def name(self) -> str:
        return Path(self.path).stem

    def masked(self, *points: Point) -> bool:
        """整个在一块编译屏蔽里面的，Altium 当作没有。碰着边的不算在里面（D37）。"""
        return any(all(x0 < x < x1 and y0 < y < y1 for x, y in points) for x0, y0, x1, y1 in self.masks)


# ---- 记录 ----

_STEP = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}
_EXTRA = 1_000_000  # Additional 流里的记录另外编号，加上这个数，免得和主要的记录混在一起
_STYLES = ((1150, 760), (1550, 1110), (2230, 1570), (3150, 2230), (4460, 3150), (950, 750), (1500, 950), (2000, 1500), (3200, 2000), (4200, 3200),
           (1100, 850), (1400, 850), (1700, 1100), (990, 790), (1540, 990), (2060, 1560), (3260, 2060), (4280, 3280))  # A4、A3……OrCAD E，宽 × 高
_KNOWN_INSIDE = {2, 4, 16, 28, 32, 33, 34, 41, 44, 45, 46, 47, 48, 209}  # 属于别的记录、已经跟着它读了的，或者与电路和图形无关的（模型、引脚对应表）
_BROKEN_BAR = "¦"  # 属性之间用竖线隔开，文字里的竖线在 UTF-8 副本里写成这个


class Record:
    """一条属性记录。文字优先取 UTF-8 副本，8 位副本按 codepage 解码。"""

    def __init__(self, index: int, raw: bytes, codepage: str) -> None:
        self.index, self.codepage, self.values = index, codepage, {}
        for part in raw.rstrip(b"\0").split(b"|"):
            key, equals, value = part.partition(b"=")
            if equals:
                self.values.setdefault(key.decode("latin-1").upper(), value)
        self.kind = self.int("RECORD", -1)

    def text(self, key: str, default: str = "") -> str:
        if (wide := self.values.get("%UTF8%" + key)) is not None:
            return wide.decode("utf-8", "replace").replace(_BROKEN_BAR, "|")
        value = self.values.get(key)
        if value is None:
            return default
        try:
            return value.decode("ascii")
        except UnicodeDecodeError:
            return value.decode(self.codepage, "replace")

    def int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.values[key])
        except (KeyError, ValueError):
            return default

    def number(self, key: str, default: float = 0.0) -> float:
        """带小数的长度、坐标：小数部分另外存着，单位是十万分之一。"""
        whole = self.values.get(key)
        rest = self.int(key + "_FRAC")
        try:
            return float(whole if whole is not None else default) + rest / 100_000
        except ValueError:
            return default

    def bool(self, key: str, default: bool = False) -> bool:
        value = self.values.get(key)
        return default if value is None else value in (b"T", b"TRUE", b"True")

    def color(self, key: str = "COLOR") -> int | None:
        """没有写的是 0，也就是黑色。"""
        return self.int(key) & 0xFFFFFF

    @property
    def owner(self) -> int | None:
        return self.int("OWNERINDEX") if "OWNERINDEX" in self.values else None

    @property
    def at(self) -> Point:
        return self.number("LOCATION.X"), self.number("LOCATION.Y")

    @property
    def corner(self) -> Point:
        return self.number("CORNER.X"), self.number("CORNER.Y")

    @property
    def rotation(self) -> int:
        return self.int("ORIENTATION") % 4 * 90

    @property
    def path(self) -> tuple[Point, ...]:
        """折线的各个顶点。超过 50 个的，多出来的另起一组名字。"""
        points = [(self.number(f"X{k}"), self.number(f"Y{k}")) for k in range(1, self.int("LOCATIONCOUNT") + 1)]
        return tuple(points + [(self.number(f"EX{k}"), self.number(f"EY{k}")) for k in range(1, self.int("EXTRALOCATIONCOUNT") + 1)])


def _numbered(pins: list[Pin]) -> tuple[Pin, ...]:
    """没有写引脚号的，给一个 NC：嘉立创EDA 不认没有编号的引脚。"""
    taken, found = {p.number for p in pins}, []
    for pin in pins:
        if not pin.number:
            free = next(n for n in ("NC", *(f"NC{k}" for k in range(2, len(pins) + 2))) if n not in taken)
            taken.add(free)
            pin = replace(pin, number=free, show_number=False)
        found.append(pin)
    return tuple(found)


def _on_side(x: float, y: float, width: float, height: float, side: int, along: float) -> Point:
    """方框边上的一点。x、y 是左上角；side：0 左，1 右，2 上，3 下。"""
    return ((x, y - along), (x + width, y - along), (x + along, y), (x + along, y - height))[side]


def _frames(data: bytes, where: str):
    """把流拆成 (种类, 内容)。种类 0 是属性记录，1 是二进制的。"""
    at = 0
    while at + 4 <= len(data):
        head = struct.unpack_from("<I", data, at)[0]
        size = head & 0xFFFFFF
        if at + 4 + size > len(data):
            raise SchDocError(f"{where}：记录超出流的末尾")
        yield head >> 24, data[at + 4 : at + 4 + size]
        at += 4 + size


def _codepage(raws: list[bytes]) -> str:
    """8 位文字的代码页：拿同一段文字的 UTF-8 副本和 8 位副本对照。没有可以对照的，按 GBK，不行再按西文。"""
    pairs = []
    for raw in raws:
        for part in raw.split(b"|%UTF8%")[1:]:
            key, _, wide = part.partition(b"=")
            wide = wide.split(b"|", 1)[0]
            plain = raw.partition(b"|" + key + b"=")[2].split(b"|", 1)[0]
            if plain and plain != wide:
                pairs.append((wide.decode("utf-8", "replace"), plain))
        if len(pairs) > 200:
            break
    if pairs:
        def fits(codepage: str) -> int:
            return sum(plain.decode(codepage, "replace") == wide for wide, plain in pairs)

        best = max(("gbk", "cp1252", "cp1251", "cp932", "big5", "cp949"), key=fits)
        if fits(best):
            return best
    try:
        for raw in raws:
            raw.decode("gbk")
        return "gbk"
    except UnicodeDecodeError:
        return "cp1252"


def _images(data: bytes) -> dict[str, bytes]:
    """嵌入的图片：文件名 → 内容。"""
    found = {}
    for kind, raw in _frames(data, "Storage"):
        if kind != 1 or raw[:1] != b"\xd0":
            continue
        end = 2 + raw[1]
        size = struct.unpack_from("<I", raw, end)[0]
        try:
            found[raw[2:end].decode("latin-1").lower()] = zlib.decompress(raw[end + 4 : end + 4 + size])
        except zlib.error:
            pass  # 图片坏了不影响电路
    return found


# ---- 读取 ----


def read_schdoc(path: str | Path) -> Sheet:
    try:
        cf = CompoundFile.open(path)
    except CFBError as exc:
        raise SchDocError(f"{Path(path).name} 不是二进制的 SchDoc（{exc}）") from exc
    return _aligned(_Reader(cf, str(path)).sheet)


def _aligned(sheet: Sheet) -> Sheet:
    """接线的点差一点点的，对齐成同一个坐标。用公制画的图，引脚的一头和导线的一头各自取整，差十万分之几到万分之二，Altium 照样算连上（D26、R2）。"""
    lines = [*sheet.wires, *sheet.buses, *sheet.cables, *sheet.entries]
    pins = [pin for part in sheet.parts for pin in part.pins]
    ends = [*(p for w in lines for p in w.points), *(pin.end for pin in pins), *((p.x, p.y) for p in (*sheet.powers, *sheet.labels, *sheet.no_erc)), *(end for p in sheet.ports for end in p.ends), *sheet.junctions,
            *((e.x, e.y) for s in (*sheet.symbols, *sheet.harnesses) for e in s.entries), *(h.end for h in sheet.harnesses)]
    across, up = _clusters(p[0] for p in ends), _clusters(p[1] for p in ends)
    if not across and not up:
        return sheet
    at = lambda p: (across.get(p[0], p[0]), up.get(p[1], p[1]))
    moved = lambda thing: replace(thing, **dict(zip("xy", at((thing.x, thing.y)))))

    def pin_(pin: Pin) -> Pin:
        x, y = at(pin.end)
        return replace(pin, y=y, length=abs(x - pin.x)) if pin.direction % 180 == 0 else replace(pin, x=x, length=abs(y - pin.y))

    def port_(port: Port) -> Port:
        (x, y), (x2, y2) = map(at, port.ends)
        return replace(port, x=x, y=y, width=y2 - y if port.vertical else x2 - x)

    for name in ("wires", "buses", "cables", "entries"):
        setattr(sheet, name, [replace(w, points=tuple(map(at, w.points))) for w in getattr(sheet, name)])
    for name in ("powers", "labels", "no_erc"):
        setattr(sheet, name, list(map(moved, getattr(sheet, name))))
    sheet.ports, sheet.junctions = list(map(port_, sheet.ports)), list(map(at, sheet.junctions))
    sheet.symbols = [replace(s, entries=tuple(map(moved, s.entries))) for s in sheet.symbols]
    sheet.parts = [replace(part, units={**part.units, part.number: (tuple(map(pin_, part.pins)), *part.units[part.number][1:])}) for part in sheet.parts]
    return sheet


def _clusters(values) -> dict[float, float]:
    """差不到 0.01（0.1 mil）的坐标 → 换成其中的哪一个。只列要换的。"""
    found, first, last = {}, None, None
    for v in sorted(set(values)):
        if last is None or v - last > 0.01:
            first = v
        elif v != first:
            found[v] = first
        last = v
    return found


class _Reader:
    def __init__(self, cf: CompoundFile, path: str) -> None:
        main = list(_frames(cf.get("FileHeader") or b"", "FileHeader"))
        if not main or b"Schematic Capture" not in main[0][1]:
            raise SchDocError(f"{Path(path).name} 里没有原理图")
        extra = list(_frames(cf.get("Additional") or b"", "Additional"))[1:]
        raws = [raw for kind, raw in main if kind == 0] + [raw for kind, raw in extra if kind == 0]
        codepage = _codepage(raws)
        header = Record(-1, main[0][1], codepage)
        self.records = [Record(k, raw, codepage) for k, (_, raw) in enumerate(main[1:])]
        self.extra = [Record(_EXTRA + k, raw, codepage) for k, (_, raw) in enumerate(extra)]
        self.images = _images(cf.get("Storage") or b"")
        self.children: dict[int, list[Record]] = {}
        for r in self.records:
            if r.owner is not None:
                self.children.setdefault(r.owner, []).append(r)
        for r in self.extra:
            if r.bool("OWNERINDEXADDITIONALLIST"):  # 属于第 0 条的，不写 OwnerIndex
                self.children.setdefault(_EXTRA + r.int("OWNERINDEX"), []).append(r)
        setup = next((r for r in self.records if r.kind == 31), Record(-1, b"", codepage))
        self.fonts = [Font()] + [Font(setup.number(f"SIZE{k}", 10), setup.text(f"FONTNAME{k}"), setup.bool(f"BOLD{k}"), setup.bool(f"ITALIC{k}"), setup.bool(f"UNDERLINE{k}"))
                                 for k in range(1, setup.int("FONTIDCOUNT") + 1)]
        self.sheet = self._sheet(setup, header, path)

    def _sheet(self, setup: Record, header: Record, path: str) -> Sheet:
        width, height = (setup.number("CUSTOMX"), setup.number("CUSTOMY")) if setup.bool("USECUSTOMSHEET") else _STYLES[min(setup.int("SHEETSTYLE"), len(_STYLES) - 1)]
        if setup.int("WORKSPACEORIENTATION") == 1 and not setup.bool("USECUSTOMSHEET"):
            width, height = height, width
        sheet = Sheet(path, header.text("UNIQUEID"), width, height, setup.color("AREACOLOR"), setup.bool("BORDERON"), setup.bool("TITLEBLOCKON"), setup.text("TEMPLATEFILENAME"))
        sheet.zones = (setup.int("CUSTOMXZONES", 4), setup.int("CUSTOMYZONES", 4)) if setup.bool("USECUSTOMSHEET") else (4 if width < 1300 else 6 if width < 1800 else 8, 4)
        sheet.margin = setup.number("CUSTOMMARGINWIDTH", 20)
        inside = {r.index for r in self.records if r.kind in (1, 2, 15)}  # 器件、引脚、图纸符号自己的东西，跟着它们读
        for r in self.records:
            if r.owner is None:
                self._place(sheet, r)
            elif r.owner not in inside and self._top(r.owner):
                self._place_in_frame(sheet, r)
            elif r.kind not in _KNOWN_INSIDE and not self._drawing(r):
                sheet.unread[r.kind] = sheet.unread.get(r.kind, 0) + 1
        for r in self.extra:
            if r.kind == 215:
                sheet.harnesses.append(self._harness(r))
            elif r.kind == 218:
                sheet.cables.append(Wire(r.index, r.path, r.color(), r.int("LINEWIDTH")))
            elif r.kind == 225 and len(points := r.path) > 2:  # 覆盖区域只画出来：它管的网络类、差分对，PCB 上已经有了
                sheet.drawings.append(Drawing(r.index, "poly", points, True, color=r.color(), dash=r.int("LINESTYLEEXT", r.int("LINESTYLE"))))
            elif r.kind not in (216, 217):
                sheet.unread[r.kind] = sheet.unread.get(r.kind, 0) + 1
        return sheet

    def _top(self, owner: int) -> bool:
        """属于图纸模板的。"""
        return owner < len(self.records) and self.records[owner].kind in (31, 39)

    def _place_in_frame(self, sheet: Sheet, r: Record) -> None:
        """图纸模板里的东西：图框、标题栏。里面的导线不接电，当线条画。"""
        if r.kind in (4, 28, 209, 25):
            sheet.frame_texts.append(self._text(r))
        elif r.kind in (26, 27) and len(points := r.path) > 1:
            sheet.frame_drawings.append(Drawing(r.index, "poly", points, color=r.color(), width=r.int("LINEWIDTH")))
        elif r.kind == 41:
            sheet.parameters.setdefault(r.text("NAME").lower(), r.text("TEXT"))
        elif drawing := self._drawing(r):
            sheet.frame_drawings.append(drawing)

    def _place(self, sheet: Sheet, r: Record) -> None:
        if r.kind == 1:
            sheet.parts.append(self._part(r))
        elif r.kind in (26, 27, 37):
            points = r.path if r.kind != 37 else (r.at, r.corner)
            {26: sheet.buses, 27: sheet.wires, 37: sheet.entries}[r.kind].append(Wire(r.index, points, r.color(), r.int("LINEWIDTH")))
        elif r.kind == 25:
            sheet.labels.append(self._text(r))
        elif r.kind == 17:
            sheet.powers.append(Power(r.index, *r.at, r.rotation, r.int("STYLE"), r.text("TEXT"), r.bool("SHOWNETNAME"), r.color(), self._font(r), r.bool("ISCROSSSHEETCONNECTOR")))
        elif r.kind == 18:
            style = r.int("STYLE")
            sheet.ports.append(Port(r.index, *r.at, r.number("WIDTH"), r.number("HEIGHT", 10) or 10, style >= 4, r.int("IOTYPE"), r.text("NAME"), r.color(), r.color("AREACOLOR"),
                                    r.color("TEXTCOLOR"), self._font(r), r.text("HARNESSTYPE"), r.int("ALIGNMENT")))
        elif r.kind == 15:
            sheet.symbols.append(self._symbol(r))
        elif r.kind == 29:
            sheet.junctions.append(r.at)
        elif r.kind == 22:
            sheet.no_erc.append(Mark(r.index, *r.at, r.rotation))
        elif r.kind == 211:
            if not r.bool("ISCOLLAPSED") and not r.bool("COLLAPSED"):  # 收起来的不起作用
                (x0, y0), (x1, y1) = r.at, r.corner
                sheet.masks.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
        elif r.kind == 43:
            sheet.directives.append(Mark(r.index, *r.at, r.rotation, r.text("NAME"), tuple(self._text(c) for c in self.children.get(r.index, []) if c.kind == 41)))
        elif r.kind == 41:
            sheet.parameters.setdefault(r.text("NAME").lower(), r.text("TEXT"))
        elif r.kind in (4, 28, 209):
            sheet.texts.append(self._text(r))
        elif drawing := self._drawing(r):
            sheet.drawings.append(drawing)
        elif r.kind not in (31, 39):
            sheet.unread[r.kind] = sheet.unread.get(r.kind, 0) + 1

    # ---- 器件和图纸符号 ----

    def _part(self, r: Record) -> Part:
        number, mode, count = r.int("CURRENTPARTID", 1), r.int("DISPLAYMODE"), max(1, r.int("PARTCOUNT", 2) - 1)
        footprints = [m for group in self.children.get(r.index, []) if group.kind == 44 for m in self.children.get(group.index, []) if m.kind == 45 and m.text("MODELTYPE").upper() == "PCBLIB"]
        footprints.sort(key=lambda m: not m.bool("ISCURRENT"))
        units = {}
        for unit in {number, *range(1, count + 1)}:  # 不属于哪个部件的（0、−1），每个部件都有
            mine = [c for c in self.children.get(r.index, []) if c.int("OWNERPARTDISPLAYMODE") == mode and c.int("OWNERPARTID", -1) in (unit, 0, -1)]
            units[unit] = (_numbered([self._pin(c) for c in mine if c.kind == 2]), tuple(d for c in mine if (d := self._drawing(c))), tuple(self._text(c) for c in mine if c.kind in (4, 28, 209)))
        return Part(r.index, *r.at, r.rotation, r.bool("ISMIRRORED"), number, count, r.text("LIBREFERENCE"), r.text("COMPONENTDESCRIPTION"), r.text("UNIQUEID"),
                    r.int("COMPONENTKINDVERSION2", r.int("COMPONENTKIND")),
                    next((self._text(c) for c in self.children.get(r.index, []) if c.kind == 34), None),
                    tuple(self._text(c) for c in self.children.get(r.index, []) if c.kind == 41),
                    units, tuple(dict.fromkeys(m.text("MODELNAME") for m in footprints)), {m.text("MODELNAME"): table for m in reversed(footprints) if (table := self._pads(m))})

    def _pads(self, model: Record) -> dict[str, tuple[str, ...]]:
        """引脚和焊盘的对应表：引脚号 → 焊盘号，只留两边不同的。一个引脚可以接几个焊盘。"""
        found = {}
        for table in (t for group in self.children.get(model.index, []) if group.kind == 46 for t in self.children.get(group.index, []) if t.kind == 47):
            pin, pads = table.text("DESINTF"), tuple(table.text(f"DESIMP{k}") for k in range(table.int("DESIMPCOUNT")))
            if pin and pads and pads != (pin,):
                found[pin] = pads
        return found

    def _pin(self, r: Record) -> Pin:
        bits, inner, outer = r.int("PINCONGLOMERATE"), r.int("SYMBOL_INNEREDGE"), r.int("SYMBOL_OUTEREDGE")
        net = next((c.text("TEXT") for c in self.children.get(r.index, []) if c.kind == 41 and c.text("NAME").lower() == "hiddennetname"), "")  # 写在引脚自己的参数里
        return Pin(r.index, *r.at, r.number("PINLENGTH"), bits % 4 * 90, r.text("NAME"), r.text("DESIGNATOR").strip(), r.int("ELECTRICAL"), bool(bits & 8), bool(bits & 16), bool(bits & 4),
                   net or r.text("HIDDENNETNAME"), outer in (1, 4, 17), inner == 3, r.text("UNIQUEID"))

    def _symbol(self, r: Record) -> SheetSymbol:
        x, y = r.at
        width, height, mine = r.number("XSIZE"), r.number("YSIZE"), self.children.get(r.index, [])
        found = {k: next((self._text(c) for c in mine if c.kind == k), None) for k in (32, 33)}
        return SheetSymbol(r.index, x, y, width, height, r.text("UNIQUEID"), found[32], found[33], self._entries(r, 16), r.color(), r.color("AREACOLOR") if r.bool("ISSOLID") else None)

    def _entries(self, r: Record, kind: int) -> tuple[Entry, ...]:
        """图纸符号、线束连接器边上的入口。"""
        found = []
        for c in self.children.get(r.index, []):
            if c.kind == kind:
                side, down = c.int("SIDE") % 4, c.int("DISTANCEFROMTOP") * 10 + c.int("DISTANCEFROMTOP_FRAC1") / 100_000
                place = _on_side(*r.at, r.number("XSIZE"), r.number("YSIZE"), side, down)
                found.append(Entry(c.index, *place, side, c.text("NAME"), c.int("IOTYPE"), c.color("TEXTCOLOR"), self._font(c, "TEXTFONTID"), c.text("HARNESSTYPE")))
        return tuple(found)

    def _harness(self, r: Record) -> Harness:
        kind = next((self._text(c) for c in self.children.get(r.index, []) if c.kind == 217), None)
        return Harness(r.index, *r.at, r.number("XSIZE"), r.number("YSIZE"), r.int("HARNESSCONNECTORSIDE") % 4, r.number("PRIMARYCONNECTIONPOSITION"), kind, self._entries(r, 216), r.color(), r.color("AREACOLOR"))

    # ---- 文字和图形 ----

    def _font(self, r: Record, key: str = "FONTID") -> Font:
        number = r.int(key)
        return self.fonts[number] if 0 < number < len(self.fonts) else self.fonts[min(1, len(self.fonts) - 1)]

    def _text(self, r: Record) -> Text:
        framed = r.kind in (28, 209)
        text = r.text("TEXT")
        if framed:
            text = re.sub("~([12~])", lambda m: {"1": "\n", "2": "|", "~": "~"}[m[1]], text)  # 文本框里的换行写成 ~1，竖线 ~2，波浪号 ~~
        plain = Text(r.index, *r.at, text, self._font(r), r.color("TEXTCOLOR" if framed else "COLOR"), r.rotation, r.int("JUSTIFICATION"), r.bool("ISHIDDEN"), r.text("NAME"),
                     r.text("UNIQUEID"), mirrored=r.bool("ISMIRRORED"))
        if not framed:
            return plain
        (x0, y0), (x1, y1) = r.at, r.corner
        return replace(plain, align=r.int("ALIGNMENT"), box=(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), background=r.color("AREACOLOR") if r.bool("ISSOLID") else None,
                       border=r.color() if r.bool("SHOWBORDER") else None)

    def _drawing(self, r: Record) -> Drawing | None:
        fill = r.color("AREACOLOR") if r.bool("ISSOLID") else None
        style = dict(color=r.color(), width=r.int("LINEWIDTH"), dash=r.int("LINESTYLEEXT", r.int("LINESTYLE")))
        if r.kind == 13:
            return Drawing(r.index, "poly", (r.at, r.corner), **style)
        if r.kind in (6, 7) and len(points := r.path) >= 2:
            return Drawing(r.index, "poly", points, r.kind == 7, fill=fill if r.kind == 7 else None, **style)
        if r.kind == 5 and len(points := r.path) >= 4:
            return Drawing(r.index, "bezier", points, **style)
        if r.kind in (10, 14):
            (x0, y0), (x1, y1) = r.at, r.corner
            rounding = (r.number("CORNERXRADIUS"), r.number("CORNERYRADIUS")) if r.kind == 10 else (0, 0)
            return Drawing(r.index, "rect", ((min(x0, x1), min(y0, y1)), (max(x0, x1), max(y0, y1))), True, rounding, fill=fill, **style)
        if r.kind == 8:
            return Drawing(r.index, "ellipse", (r.at,), True, (r.number("RADIUS"), r.number("SECONDARYRADIUS") or r.number("RADIUS")), fill=fill, **style)
        if r.kind in (9, 11, 12):
            second = r.number("SECONDARYRADIUS") if r.kind == 11 else 0
            start, end = r.number("STARTANGLE"), r.number("ENDANGLE", 360 if "ENDANGLE" not in r.values and r.kind != 9 else 0)
            return Drawing(r.index, "arc", (r.at,), r.kind == 9, (r.number("RADIUS"), second or r.number("RADIUS")), (start, end), fill=fill, **style)
        if r.kind == 3 and r.int("SYMBOL") == 1:  # IEEE 符号里的圆圈，客户端自带的导入也这样画。别的几十种没有样本
            return Drawing(r.index, "ellipse", (r.at,), True, (0.3 * r.number("SCALEFACTOR", 10),) * 2, **style)
        if r.kind == 30:
            (x0, y0), (x1, y1) = r.at, r.corner
            name = r.text("FILENAME")  # 记录里也有 Orientation，但 Altium 画的时候不转，照原样拉伸到框里（D27、D28）
            return Drawing(r.index, "image", ((min(x0, x1), min(y0, y1)), (max(x0, x1), max(y0, y1))), file=name, data=self.images.get(name.lower(), b""), **style)
        return None
