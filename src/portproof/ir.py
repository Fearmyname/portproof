"""中间表示（IR）：读取器的输出，也是后续映射器、校验器的输入。

坐标和尺寸保留 Altium 内部单位（1/10000 mil，约 2.54 nm）的整数，读取阶段不做舍入；
需要毫米时用 mm() 换算。坐标系与 Altium 相同：Y 轴向上。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

UNITS_PER_MIL = 10_000
UNITS_PER_INCH = 1000 * UNITS_PER_MIL
MM_PER_UNIT = 0.0254 / UNITS_PER_MIL

TOP_LAYER = 1
BOTTOM_LAYER = 32
MULTI_LAYER = 74
KEEPOUT = 56  # Keep-Out Layer，画在上面的线、圆弧、填充都是禁止布线
NO_LAYER = 0  # 不在任何一层上：搁置的铺铜和它的铜皮
FORBID_VIAS, FORBID_TRACKS, FORBID_COPPER, FORBID_ALL = 1, 2, 4, 31  # 禁止布线的图元具体禁什么，一位一种；8 是贴片焊盘，16 是通孔焊盘

_LAYER_NAMES = {
    1: "Top Layer",
    32: "Bottom Layer",
    33: "Top Overlay",
    34: "Bottom Overlay",
    35: "Top Paste",
    36: "Bottom Paste",
    37: "Top Solder",
    38: "Bottom Solder",
    55: "Drill Guide",
    56: "Keep-Out Layer",
    73: "Drill Drawing",
    74: "Multi-Layer",
}


def mm(value: float) -> float:
    """内部单位换算为毫米。"""
    return value * MM_PER_UNIT


def from_mm(value: float) -> int:
    """毫米换算为内部单位。"""
    return round(value / MM_PER_UNIT)


def from_inch(value: float) -> int:
    """英寸换算为内部单位。"""
    return round(value * UNITS_PER_INCH)


def is_copper(layer_id: int) -> bool:
    """1–32 为信号层，39–54 为内电层。"""
    return 1 <= layer_id <= 32 or 39 <= layer_id <= 54


def is_plane(layer_id: int) -> bool:
    """39–54 为负片内电层（Internal Plane 1–16）。"""
    return 39 <= layer_id <= 54


def joins(hole: Pad | Via, layer: int) -> bool:
    """文件里记着这个焊盘、过孔连着这个内电层没有：planes 一位一层，最低位是编号 39 的那层。没有记的（None）算连着，再按网络和位置判断。

    记着没有连的，Altium 输出时也不连，哪怕网络相同、位置也在分区里（验收 V20 有两个过孔）。反过来不一定：C3 有几个焊盘记着连上了，网络却不同。
    """
    return hole.planes is None or bool(hole.planes >> (layer - 39) & 1)


def default_layer_name(layer_id: int) -> str:
    """Altium 层编号的默认名称；工程里自定义的名称以 Board6 为准。"""
    if layer_id in _LAYER_NAMES:
        return _LAYER_NAMES[layer_id]
    if 2 <= layer_id <= 31:
        return f"Mid-Layer {layer_id - 1}"
    if is_plane(layer_id):
        return f"Internal Plane {layer_id - 38}"
    if 57 <= layer_id <= 72:
        return f"Mechanical {layer_id - 56}"
    return f"Layer {layer_id}"


_V7_FIXED = {
    "TOP": 1, "BOTTOM": 32, "TOPOVERLAY": 33, "BOTTOMOVERLAY": 34, "TOPPASTE": 35, "BOTTOMPASTE": 36,
    "TOPSOLDER": 37, "BOTTOMSOLDER": 38, "DRILLGUIDE": 55, "KEEPOUT": 56, "DRILLDRAWING": 73, "MULTILAYER": 74,
}


def layer_from_v7(name: str) -> int | None:
    """V7 层名换算为层编号：TOP、MID1、PLANE2、MECHANICAL15、TOPPASTE 等。认不出时返回 None。

    C1–C4 里核对过 TOP、MID1–MID4、BOTTOM、TOPOVERLAY、TOPPASTE、KEEPOUT、MECHANICAL6、MECHANICAL15；
    其余按同一套编号推出。
    """
    name = name.strip().upper()
    if name in _V7_FIXED:
        return _V7_FIXED[name]
    match = re.fullmatch(r"(MID|PLANE|MECHANICAL)(\d+)", name)
    if not match:
        return None
    n = int(match.group(2))
    base, limit = {"MID": (1, 30), "PLANE": (38, 16), "MECHANICAL": (56, 16)}[match.group(1)]
    return base + n if 1 <= n <= limit else None


def signed_sweep(v, nxt) -> float:
    """顶点 v 到下一个顶点 nxt 这段圆弧的扫过角（度）：逆时针为正，顺时针为负。

    圆弧本身总是从 start_angle 逆时针到 end_angle；轮廓走向可能与之相反，
    这时从 v 出发要顺时针走才能到 nxt。v 不是圆弧顶点时返回 0。

    角度由两个端点和圆心算出，起止角只用来判断走哪一边：两者有时差百分之几度，大圆弧按起止角画，
    圆心会偏几十微米。正好半圆时，两种走法扫过的角一样大，还要看 v 在起点还是在终点（盲测 B19 的异形焊盘）。
    """
    if not v.arc or v.radius <= 0:
        return 0.0
    sweep = (v.end_angle - v.start_angle) % 360 or 360
    a0 = math.degrees(math.atan2(v.y - v.cy, v.x - v.cx))
    a1 = math.degrees(math.atan2(nxt.y - v.cy, nxt.x - v.cx))
    turn = (a1 - a0) % 360

    def misfit(s: float) -> float:
        begin = v.start_angle if s > 0 else v.end_angle
        return abs(abs(s) - sweep) + abs((a0 - begin + 180) % 360 - 180)

    return min((turn, turn - 360), key=misfit)


def flatten(outline, step_degrees: float = 2.0) -> list[tuple[float, float]]:
    """把带圆弧的顶点序列展开成折线。arc 为真的顶点表示：从它到下一个顶点是一段圆弧，
    圆心 (cx, cy)、半径 radius，覆盖 start_angle 到 end_angle（逆时针，度）这一段。
    这一含义已用 C1–C3 的铜皮区域与 Gerber 区域的面积核对过。
    """
    points: list[tuple[float, float]] = []
    n = len(outline)
    for k, v in enumerate(outline):
        points.append((v.x, v.y))
        nxt = outline[(k + 1) % n]
        sweep = signed_sweep(v, nxt)
        if not sweep:
            continue
        a0 = math.atan2(v.y - v.cy, v.x - v.cx)
        steps = max(1, math.ceil(abs(sweep) / min(step_degrees, arc_step(v.radius))))
        # 两端的顶点不在圆周上时，圆弧仍照圆心和半径画，圆周上的端点也要算进来
        first, last = (int(abs(math.hypot(p.x - v.cx, p.y - v.cy) - v.radius) > 0.2 * UNITS_PER_MIL) for p in (v, nxt))
        for i in range(1 - first, steps + last):
            a = a0 + math.radians(sweep) * i / steps
            points.append((v.cx + v.radius * math.cos(a), v.cy + v.radius * math.sin(a)))
    return points


def arc_step(radius: float) -> float:
    """圆弧展开成折线时每段多少度，使弦与弧最多差 1 µm。radius 为内部单位。"""
    return max(0.1, math.degrees(2 * math.acos(max(0.0, 1 - 394 / radius)))) if radius > 394 else 90.0


def encloses(outline) -> bool:
    """顶点能不能围成一块：至少 3 个，或者带圆弧（圆形可以只有一两个顶点）。"""
    return len(outline) >= 3 or any(v.arc for v in outline)


def polygon_area(points) -> float:
    """简单多边形的面积（不计方向）。"""
    return abs(sum(points[k - 1][0] * points[k][1] - points[k][0] * points[k - 1][1] for k in range(len(points)))) / 2


def natural_key(text: str) -> list:
    """自然排序键：R2 排在 R10 前面。"""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


@dataclass(frozen=True)
class Dielectric:
    """绝缘的一层：两层铜之间的介质，或者表面的阻焊。"""

    material: str
    thickness: int
    permittivity: float  # 介电常数


@dataclass(frozen=True)
class Layer:
    id: int
    name: str
    plane: bool  # True：负片内电层
    copper_thickness: int
    plane_net: str = ""  # 内电层整层只有一个网络时的网络名（PLANE{n}NETNAME）；分成几块时为空，看 Polygon
    pullback: int = 0  # 内电层的铜从板边内缩多少
    below: Dielectric | None = None  # 与下一层铜之间的介质；底层没有


@dataclass(frozen=True)
class Vertex:
    """轮廓顶点。arc 为 True 时，从这个顶点到下一个顶点是一段圆弧：圆心 (cx, cy)、半径 radius，
    覆盖 start_angle 到 end_angle（逆时针，度）。这一约定已用 C1–C3 的铜皮区域与 Gerber 区域的面积核对；
    板框沿用同一约定，目前只核对过外接矩形。
    """

    x: int
    y: int
    arc: bool = False
    cx: int = 0
    cy: int = 0
    radius: int = 0
    start_angle: float = 0.0
    end_angle: float = 0.0


@dataclass(frozen=True)
class Net:
    index: int
    name: str


@dataclass(frozen=True)
class Component:
    index: int
    designator: str  # 板上的位号，取自位号文字；没有位号文字时同 source_designator
    footprint: str
    layer: str  # "TOP" 或 "BOTTOM"
    x: int
    y: int
    rotation: float
    description: str = ""
    footprint_description: str = ""
    library_reference: str = ""
    source_designator: str = ""  # 原理图里的位号（SOURCEDESIGNATOR），可能与板上的不同
    name_on: bool = True  # 位号文字是否显示（NAMEON）
    comment_on: bool = False  # 注释文字是否显示（COMMENTON）
    source_id: str = ""  # 对应原理图上哪个器件：依次是经过的图纸符号和器件自己的编号，例如 \\EFBXKIVJ\\KNEGNDED


@dataclass(frozen=True)
class MaskSetting:
    """焊盘、过孔自己的开窗设置。按规则时，扩展量是 Altium 存在记录里的规则值。

    扩展量是开窗比焊盘每边大多少，可以为负；Altium 用 −1000 mm 之类的值表示不开窗。
    """

    solder: tuple[int, int]  # 顶面、底面的阻焊扩展
    solder_manual: bool
    paste: int = 0  # 锡膏扩展，只对贴片焊盘有意义
    paste_manual: bool = False
    tented: tuple[bool, bool] = (False, False)  # 顶面、底面盖油，优先于扩展量
    from_hole: bool = False  # 手动的阻焊扩展从孔边算起，不是从铜皮边上（Altium 的 From Hole Edge）
    settled: tuple[bool, bool] = (False, False)  # 按规则的（阻焊, 锡膏）扩展量，是不是 Altium 算好存下的；不是的要自己照规则算


def release(version: str) -> float:
    """"Release 17.1" → 17.1。更早的格式没有这样写，算 0。"""
    match = re.fullmatch(r"Release (\d+(?:\.\d+)?)", version.strip())
    return float(match[1]) if match else 0.0


OCTAGONS_CHANGED = 17.1, 23.6  # 长宽相等的八边形焊盘：见过的最晚的旧画法、最早的新画法。中间从哪一版开始变的不知道


def octagon_cut(width: float, height: float, regular: bool = False) -> float:
    """八边形焊盘的四个角各切掉多少：短边的四分之一。

    旧版 Altium（regular）把长宽相等的画成正八边形。都是照原厂 Gerber 的光圈量的：17.1 的写成 P,…X8X22.5（盲测 B2、D14），
    25.5 的写成 OCTAGON 宏，切四分之一（D22）；长宽不等的，新旧版都切四分之一（B4、B5、B23）。
    """
    return width * (1 - math.tan(math.pi / 8)) / 2 if regular and width == height else min(width, height) / 4


@dataclass(frozen=True)
class CopperOpening:
    """走线、圆弧、填充、区域单独设置的开窗。扩展量为整数时是手动值，"rule" 为按规则，None 为不开窗。"""

    kind: str  # tracks / arcs / fills / regions，与 Board 里的列表同名
    index: int
    solder: int | str | None
    paste: int | str | None


@dataclass(frozen=True)
class Pad:
    """焊盘。形状为 round（长宽不等时是长圆形）、rect、octagon、rounded_rect。"""

    index: int
    name: str
    component: int | None
    net: int | None
    layer: int  # 74 = Multi-Layer（通孔焊盘）
    x: int
    y: int
    size_top: tuple[int, int]
    shape_top: str
    hole: int  # 孔径；槽孔为槽宽；0 为贴片焊盘
    plated: bool
    rotation: float
    size_bottom: tuple[int, int] = (0, 0)
    shape_bottom: str = ""
    size_mid: tuple[int, int] = (0, 0)
    shape_mid: str = ""
    corner_radius: tuple[int, int, int] = (0, 0, 0)  # 顶层、底层、中间层圆角：占短边一半的百分比（0–100），只对 rounded_rect 有意义
    hole_shape: str = ""  # round / square / slot；贴片焊盘为空。square 可以是长方形的
    slot_length: int = 0  # 槽孔、长方孔的全长，槽孔含两端半圆；圆孔、方孔为 0
    slot_rotation: float = 0.0
    stack_mode: int = 0  # 0 简单，1 顶-中-底，2 全叠层（各中间层的尺寸尚未展开）
    mask: MaskSetting | None = None  # None：记录太短，没有这些字段
    offsets: tuple[tuple[int, int], ...] = ()  # 铜皮中心相对 (x, y) 的偏移：顶层、中间层、底层，没有旋转时的方向；空表示都没有偏移
    hidden: frozenset[int] = frozenset()  # 去掉了焊环的中间信号层（Altium 的 Remove Unused Pad Shapes）。铺铜会靠得更近，把焊环画回去就可能短路
    custom: tuple[tuple[int, int], ...] = ()  # 自定义形状：((层, 区域序号), …)，这一层的铜皮就是那块区域，不含基本形状
    regular_octagon: bool = False  # 长宽相等的八边形画成正八边形，见 octagon_cut()
    planes: int | None = None  # 连着哪几个内电层，见 joins()

    @property
    def graphic(self) -> bool:
        """画在丝印、阻焊、锡膏、机械等层上的“焊盘”：只是一块图形，没有铜，也不是引脚。"""
        return self.layer != MULTI_LAYER and not is_copper(self.layer)

    @property
    def buried(self) -> bool:
        """只画在某个内层上的焊盘，例如放在内层的网络连接点。嘉立创EDA 的焊盘只能在顶层、底层或者贯穿各层。"""
        return self.layer not in (TOP_LAYER, BOTTOM_LAYER, MULTI_LAYER) and is_copper(self.layer)

    @property
    def covered(self) -> bool:
        """画在阻焊层上的“焊盘”，这一面又设了盖油：Altium 不输出它（盲测 D26）。"""
        return self.mask is not None and (self.layer == 37 and self.mask.tented[0] or self.layer == 38 and self.mask.tented[1])

    def centre(self, side: int) -> tuple[int, int]:
        """这一层上铜皮的中心。有偏移的焊盘，(x, y) 是孔的位置，铜皮不以它为中心；贴片焊盘也可以有偏移。"""
        if not self.offsets:
            return self.x, self.y
        dx, dy = self.offsets[0 if side == TOP_LAYER else 2 if side == BOTTOM_LAYER else 1]
        a = math.radians(self.rotation)
        return round(self.x + dx * math.cos(a) - dy * math.sin(a)), round(self.y + dx * math.sin(a) + dy * math.cos(a))

    def copper_size(self, side: int, regions: list["Region"]) -> tuple[int, int]:
        """铜皮的外接尺寸。自定义形状的按区域量，圆弧要展开：半圆只有两个顶点。"""
        own = [p for layer, index in self.custom if layer == side for p in flatten(regions[index].outline)]
        if not own:
            return self.on_side(side)[1]
        xs, ys = zip(*own)
        return round(max(xs) - min(xs)), round(max(ys) - min(ys))

    def on_side(self, side: int) -> tuple[str, tuple[int, int], int]:
        """某一层上的 (形状, 尺寸, 圆角半径)，圆角半径为内部单位；八边形的第三项是四角各切掉多少。中间层都一样，给哪一层的编号都行。

        顶、中、底分开设尺寸的焊盘，某一层的尺寸可以是 0，意思是那一层没有铜（盲测 B2 的 USB 座定位脚）。
        """
        apart = self.stack_mode == 1
        if side not in (TOP_LAYER, BOTTOM_LAYER) and (apart or self.size_mid != (0, 0)):
            shape, size, percent = self.shape_mid or self.shape_top, self.size_mid, self.corner_radius[2]
        elif side == BOTTOM_LAYER:
            shape, size, percent = self.shape_bottom or self.shape_top, self.size_bottom, self.corner_radius[1]
            if size == (0, 0) and not apart:
                size = self.size_top
        else:
            shape, size, percent = self.shape_top, self.size_top, self.corner_radius[0]
        radius = round(percent / 100 * min(size) / 2) if shape == "rounded_rect" else round(octagon_cut(*size, self.regular_octagon)) if shape == "octagon" else 0
        return shape, size, radius

    @property
    def slot(self) -> int:
        """长孔（槽孔、长方孔）的全长减去宽，也就是铣刀要走多远。圆孔、方孔为 0。"""
        return max(0, self.slot_length - self.hole) if self.hole > 0 else 0


@dataclass(frozen=True)
class Via:
    index: int
    net: int | None
    x: int
    y: int
    diameter: int
    hole: int
    layer_start: int
    layer_end: int
    component: int | None = None  # 属于器件的过孔，例如芯片散热焊盘下的过孔
    mask: MaskSetting | None = None
    hidden: frozenset[int] = frozenset()  # 同 Pad.hidden
    stack: tuple[int, ...] = ()  # 第 1–32 层各自的直径；各层都与 diameter 相同时为空
    layers: tuple[int, ...] = ()  # 盲孔、埋孔经过的铜层，按叠层顺序；通孔为空
    planes: int | None = None  # 连着哪几个内电层，见 joins()

    def passes(self, layer: int) -> bool:
        """有没有经过某一铜层。"""
        return not self.layers or layer in self.layers

    def on_layer(self, layer: int) -> int:
        """某一铜层上的直径。"""
        return self.stack[layer - 1] if self.stack and layer <= 32 else self.diameter


@dataclass(frozen=True)
class Track:
    index: int
    net: int | None
    layer: int
    component: int | None
    polygon: int | None
    x1: int
    y1: int
    x2: int
    y2: int
    width: int
    plane_border: bool = False  # 内电层边界线：铺铜索引为 0xFFFE，只出现在内电层上
    keepout: bool = False  # 禁止布线用的线，不输出到制造文件；标志位与区域相同（第 2 字节的 0x02）
    union: int | None = None  # 所属联合体（SmartUnions 的 UNIONINDEX），例如等长调节图案
    dimension: bool = False  # 尺寸标注上的线。文件里只存标注的参数，线是按参数画出来的，排在文件里的走线后面
    forbids: int = FORBID_ALL  # 禁止布线的图元具体禁什么（Altium 的 Keepout Restrictions），见 FORBID_ALL


@dataclass(frozen=True)
class Arc:
    index: int
    net: int | None
    layer: int
    component: int | None
    polygon: int | None
    cx: int
    cy: int
    radius: int
    start_angle: float
    end_angle: float
    width: int
    plane_border: bool = False  # 同 Track.plane_border
    keepout: bool = False  # 同 Track.keepout
    union: int | None = None  # 同 Track.union
    forbids: int = FORBID_ALL  # 同 Track.forbids


@dataclass(frozen=True)
class Text:
    index: int
    layer: int
    component: int | None
    x: int
    y: int
    height: int
    rotation: float
    text: str
    is_designator: bool
    is_comment: bool
    source: str  # "unicode"：取自 WideStrings6；"legacy"：8 位副本按代码页解码；"dimension"：尺寸标注的数值
    legacy_lossy: bool  # 8 位副本与 UTF-16 副本不一致（例如 Ω 被写成 O）
    mirrored: bool = False  # C1–C4 里底层丝印上的文字都是镜像的
    stroke_width: int = 0  # 笔画宽度；TrueType 文字也有这个值，但不参与绘制
    font_type: int = 0  # 0 笔画字体，1 TrueType，2 条形码
    box: tuple[int, int] = (0, 0)  # 文字框的宽和高；没有时为 0
    font: str = ""  # TrueType 字体名
    bold: bool = False
    italic: bool = False
    inverted: bool = False  # 反白：一块底，字是镂空的
    margin: int = 0  # 反白的底比字每边大多少
    framed: bool = False  # 放在固定大小的文字框里（尺寸见 box），锚点是框的左下角；否则锚点是字的起点
    justification: int = 3  # 文字在框里的位置：1–3 靠左，4–6 居中，7–9 靠右；每组依次为上、中、下


@dataclass(frozen=True)
class StorageInfo:
    """一个存储区的记录条数：declared 来自 Header 流，parsed 是实际分帧得到的条数。"""

    name: str
    declared: int | None
    parsed: int | None  # None：该存储区暂不解析，或分帧失败

    @property
    def consistent(self) -> bool | None:
        if self.parsed is None or self.declared is None:
            return None
        return self.parsed == self.declared


@dataclass(frozen=True)
class Fill:
    """矩形填充：两个对角点和旋转角。"""

    index: int
    layer: int
    net: int | None
    component: int | None
    x1: int
    y1: int
    x2: int
    y2: int
    rotation: float
    keepout: bool = False  # 同 Track.keepout：禁止布线区，不是铜
    forbids: int = FORBID_ALL  # 同 Track.forbids


@dataclass(frozen=True)
class Region:
    """实心区域：外轮廓（可带圆弧）减去若干孔洞。铺铜灌出来的铜皮也是区域，polygon 指向所属铺铜。"""

    index: int
    layer: int
    net: int | None  # 自由区域的网络；铺铜碎块的网络在所属铺铜上，见 Board.region_net
    polygon: int | None
    component: int | None
    keepout: bool  # 禁止布线区域，不输出到制造文件
    kind: int  # 属性 KIND：0 为铜皮或丝印等普通区域
    outline: tuple[Vertex, ...]
    holes: tuple[tuple[tuple[int, int], ...], ...] = ()
    name: str = ""
    cutout: bool = False  # 板内开槽（ISBOARDCUTOUT）：把这一块板子挖掉，例如连接器的定位孔
    pad: int | None = None  # 属于哪个自定义形状的焊盘（焊盘序号），见 Pad.custom
    forbids: int = FORBID_ALL  # 同 Track.forbids


@dataclass(frozen=True)
class Polygon:
    """铺铜的定义：外框、网络和灌铜设置。灌出来的铜皮是 polygon 指向它的那些 Region。搁置的（shelved）层是 None。"""

    index: int
    name: str
    layer: int | None
    net: int | None
    hatch: str  # Solid、90Degree、45Degree、None、Outline 等
    pour_index: int
    outline: tuple[Vertex, ...]
    settings: dict[str, str] = field(default_factory=dict)  # GRIDSIZE、TRACKWIDTH、REMOVEDEAD 等原文

    @property
    def shelved(self) -> bool:
        """搁置（Altium 的 Shelve）：铜皮还存在文件里，但不显示，输出制造文件时也没有。"""
        return self.settings.get("SHELVED", "").upper() == "TRUE"


# SmartUnions 的 UNIONTYPE。4 已核对：C3 的 14 个都在 USB 差分线网络上，KiCad 把它们导入为等长调节图案
UNION_TUNING = 4


@dataclass(frozen=True)
class SmartUnion:
    """联合体：把一组图元绑在一起的对象，例如等长调节图案（kind 4）。成员通过 Track.union 等指回来。"""

    index: int
    kind: int
    net_name: str
    layer: int | None


@dataclass(frozen=True)
class Rule:
    """一条设计规则。params 是规则自己的参数，值保留原文，例如 {"GAP": "6mil"}。"""

    name: str
    kind: str  # RULEKIND，例如 Clearance、Width、RoutingVias、DiffPairsRouting
    enabled: bool
    priority: int
    scope1: str  # SCOPE1EXPRESSION，例如 All、InNet('GND')、InNetClass('Power')
    scope2: str = ""  # 二元规则（如 Clearance）的第二个范围；一元规则为空
    comment: str = ""
    params: dict[str, str] = field(default_factory=dict)


# Classes6 的 KIND。已用 C1–C4 的成员核对过 0、1、2、3、4、6、7（例如 0 的成员都是网络名）
CLASS_KINDS = {
    0: "net",
    1: "component",
    2: "from_to",
    3: "pad",
    4: "layer",
    6: "differential_pair",
    7: "polygon",
}


@dataclass(frozen=True)
class ObjectClass:
    name: str
    kind: str  # 见 CLASS_KINDS；未核对过的编号写作 "kind_<n>"
    members: tuple[str, ...]
    builtin: bool  # Altium 自带的类，例如 All Nets、All Components


@dataclass(frozen=True)
class DiffPair:
    name: str
    positive: int | None  # 网络序号；网络不存在时为 None
    negative: int | None




@dataclass
class Board:
    path: str
    format_version: str
    codepage: str
    codepage_source: str  # "given" 指定 / "detected" 自动判定 / "default" 无证据时的默认值
    layers: list[Layer]
    outline: list[Vertex]
    nets: list[Net]
    components: list[Component]
    pads: list[Pad]
    vias: list[Via]
    tracks: list[Track]
    arcs: list[Arc]
    texts: list[Text]
    storages: list[StorageInfo]
    unicode_props: int  # 取自 Unicode 副本（UNICODE__ 或 %UTF8%）的属性值个数
    lossy_props: int  # 其中 8 位副本与 Unicode 副本不一致的个数
    warnings: list[str] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    classes: list[ObjectClass] = field(default_factory=list)
    diff_pairs: list[DiffPair] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    regions: list[Region] = field(default_factory=list)
    polygons: list[Polygon] = field(default_factory=list)
    unions: list[SmartUnion] = field(default_factory=list)
    origin: tuple[int, int] = (0, 0)  # 用户原点（ORIGINX、ORIGINY）：Altium 界面上显示的坐标以它为零点
    copper_openings: list[CopperOpening] = field(default_factory=list)
    custom_mask_pads: tuple[int, ...] = ()  # 在 CustomMaskShapes 里另存了开窗形状的焊盘，含义没有核对过，未采用
    lost_dimensions: tuple[tuple[int, int, int], ...] = ()  # 画在制造层上、但没有画出来的尺寸标注：(层, x, y)
    fonts: object = field(default=None, repr=False, compare=False)  # 嵌在文件里的字体，见 fonts.FontSet
    solder_mask: tuple[Dielectric | None, Dielectric | None] = (None, None)  # 顶面、底面阻焊的材料和厚度

    @property
    def copper_pads(self) -> list[Pad]:
        """真正的焊盘，不含画在丝印等层上的（见 Pad.graphic）。"""
        return [p for p in self.pads if not p.graphic]

    @property
    def placed_pads(self) -> list[Pad]:
        """在嘉立创EDA 里能写成焊盘的。只在内层上的写成了铜皮，不在其中（见 Pad.buried）。"""
        return [p for p in self.copper_pads if not p.buried]

    def shown(self, text: Text) -> bool:
        """这条文字画不画出来：空的不画，器件的位号和注释可以关掉。"""
        if not text.text.strip():
            return False
        if text.component is None:
            return True
        owner = self.components[text.component]
        return not (text.is_designator and not owner.name_on or text.is_comment and not owner.comment_on)

    @property
    def stackup(self) -> bool | None:
        """层压结构（铜厚、介质的厚度和介电常数）能不能用。None：两层板一直是新建时自带的 12.6 mil 芯板，设计者没有设过（159 块板子里有 72 块）。"""
        if len(self.layers) == 2 and self.layers[0].below == Dielectric("FR-4", 126000, 4.8):
            return None
        return bool(self.layers) and all(l.copper_thickness > 0 for l in self.layers) and all(l.below for l in self.layers[:-1])

    def region_net(self, region: Region) -> int | None:
        if region.net is not None or region.polygon is None:
            return region.net
        return self.polygons[region.polygon].net

    def storage_count(self, name: str) -> int | None:
        for info in self.storages:
            if info.name.upper() == name.upper():
                return info.parsed
        return None

    def net_name(self, index: int | None) -> str | None:
        return None if index is None else self.nets[index].name

    def _pins(self, pads: list[Pad] | None = None) -> dict[tuple[str, str], set[str | None]]:
        pins: dict[tuple[str, str], set[str | None]] = {}
        for pad in self.copper_pads if pads is None else pads:
            if pad.component is None:
                continue  # 不属于器件的自由焊盘不进网表
            key = (self.components[pad.component].designator, pad.name)
            pins.setdefault(key, set()).add(self.net_name(pad.net))
        return pins

    def pad_netlist(self, pads: list[Pad] | None = None) -> dict[tuple[str, str], str | None]:
        """焊盘级网表：(位号, 焊盘号) → 网络名，未连接为 None。pads 不给时是全部焊盘。

        同一器件里同名的多个焊盘（如散热焊盘分成几块）网络一致时合并为一个引脚；
        网络不一致的引脚见 pin_conflicts()，这里取名称排序后的第一个。
        """
        netlist = {}
        for key, nets in self._pins(pads).items():
            named = sorted(n for n in nets if n is not None)
            netlist[key] = named[0] if named else None
        return dict(sorted(netlist.items(), key=lambda kv: (natural_key(kv[0][0]), natural_key(kv[0][1]))))

    def pin_conflicts(self) -> dict[tuple[str, str], list[str | None]]:
        """同一位号、同一焊盘号却连到不同网络的引脚。"""
        return {
            key: sorted(nets, key=lambda n: (n is None, n or ""))
            for key, nets in self._pins().items()
            if len(nets) > 1
        }

    def counts(self) -> dict[str, int]:
        counts = {
            "nets": len(self.nets),
            "components": len(self.components),
            "pads": len(self.copper_pads),
            "through_hole_pads": sum(1 for p in self.pads if p.hole > 0),
            "pins": len(self._pins()),
            "vias": len(self.vias),
            "blind_vias": sum(1 for v in self.vias if v.layers),
            "tracks": len(self.tracks),
            "arcs": len(self.arcs),
            "texts": len(self.texts),
        }
        counts["fills"] = len(self.fills)
        counts["regions"] = len(self.regions)
        counts["polygons"] = len(self.polygons)
        counts["rules"] = len(self.rules)
        counts["classes"] = len(self.classes)
        counts["differential_pairs"] = len(self.diff_pairs)
        return counts

    def classes_of(self, kind: str, builtin: bool = False) -> list[ObjectClass]:
        return [c for c in self.classes if c.kind == kind and (builtin or not c.builtin)]

    def strings(self) -> list[str]:
        """全部已解码的文本：图元文字，以及器件的位号、封装、描述等字段。"""
        out = [t.text for t in self.texts]
        for c in self.components:
            out += [c.designator, c.footprint, c.description, c.footprint_description, c.library_reference]
        out += [n.name for n in self.nets]
        return [s for s in out if s]

    def summary(self) -> dict:
        """便于输出 JSON 的摘要，不含逐个图元。"""
        xs = [v.x for v in self.outline]
        ys = [v.y for v in self.outline]
        netlist = self.pad_netlist()
        checked = [s for s in self.storages if s.consistent is not None]
        return {
            "file": self.path,
            "format_version": self.format_version,
            "copper_layers": [{"id": l.id, "name": l.name, "plane": l.plane} for l in self.layers],
            "outline": {
                "vertices": len(self.outline),
                "bbox_mm": [round(mm(max(xs) - min(xs)), 3), round(mm(max(ys) - min(ys)), 3)] if xs else None,
            },
            "counts": self.counts(),
            "pins": {
                "total": len(netlist),
                "unconnected": sum(1 for n in netlist.values() if n is None),
                "conflicts": len(self.pin_conflicts()),
            },
            "text_encoding": {
                "codepage": self.codepage,
                "codepage_source": self.codepage_source,
                "texts_from_unicode": sum(1 for t in self.texts if t.source == "unicode"),
                "texts_from_legacy": sum(1 for t in self.texts if t.source == "legacy"),
                "texts_lossy_legacy_copy": sum(1 for t in self.texts if t.legacy_lossy),
                "props_from_unicode": self.unicode_props,
                "props_lossy_legacy_copy": self.lossy_props,
            },
            "storages": {
                "checked": len(checked),
                "consistent": sum(1 for s in checked if s.consistent),
                "not_parsed": sum(1 for s in self.storages if s.parsed is None),
                "list": [{"name": s.name, "declared": s.declared, "parsed": s.parsed} for s in self.storages],
            },
            "pours": {
                "polygons": len(self.polygons),
                "poured_regions": sum(1 for r in self.regions if r.polygon is not None),
                "other_regions": sum(1 for r in self.regions if r.polygon is None),
                "keepout_regions": sum(1 for r in self.regions if r.keepout),
                "fills": len(self.fills),
                "keepout_fills": sum(1 for f in self.fills if f.keepout),
            },
            "pad_shapes": dict(sorted(Counter(p.shape_top for p in self.copper_pads).items())),
            "hole_shapes": dict(sorted(Counter(p.hole_shape for p in self.pads if p.hole > 0).items())),
            "rules": {
                "total": len(self.rules),
                "enabled": sum(1 for r in self.rules if r.enabled),
                "by_kind": dict(sorted(Counter(r.kind for r in self.rules).items())),
            },
            "net_classes": [{"name": c.name, "members": len(c.members)} for c in self.classes_of("net")],
            "differential_pairs": [
                {"name": d.name, "positive": self.net_name(d.positive), "negative": self.net_name(d.negative)}
                for d in self.diff_pairs
            ],
            "warnings": list(self.warnings),
        }
