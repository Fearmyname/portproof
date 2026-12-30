"""把中间表示写成嘉立创EDA 专业版 .eprj3 文件夹工程（官方 CLI for AI 文档第 9 节，Workflow B）。

输出两个文件：

    <工程名>/<工程名>.eprj3       工程索引
    <工程名>/pcb/<PCB 名>.epcb2    依次是封装（FOOTPRINT）、器件（DEVICE）、PCB 三类文档

坐标单位是 mil，Y 轴向上，与 Altium 相同，不做翻转。铺铜写外框和设置（POUR），连同 Altium 已经灌好的铜皮（POURED）：
打开、导出时用的是灌好的铜皮，与原厂完全一致；以后改了板子，可以在客户端里重新灌。

封装从板上器件的实际图元反推：把属于器件的焊盘、走线、文字等换算到器件自己的坐标系，几何完全相同的
器件共用一个封装文档。底层器件的翻转约定见 Placement。
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import eprj3
from .eprj3 import Document, IdMaker, new_document, num, ring_path
from .fonts import drawn_shape, wrapped
from .masks import Masks, Opening, grown
from .notes import ASSUMED, CHANGED, LOST, PENDING, Notes
from .planes import Plane, solve_plane
from .rules import PourGaps, RuleSet, translate, without_rules
from .schematic import Design
from .ir import (
    BOTTOM_LAYER,
    FORBID_COPPER,
    FORBID_TRACKS,
    FORBID_VIAS,
    KEEPOUT,
    MULTI_LAYER,
    NO_LAYER,
    TOP_LAYER,
    UNITS_PER_MIL,
    Arc,
    Board,
    Component,
    Dielectric,
    MaskSetting,
    Pad,
    Region,
    Track,
    Vertex,
    is_copper,
    is_plane,
    natural_key,
    arc_step,
    encloses,
    flatten,
    release,
    signed_sweep,
    OCTAGONS_CHANGED,
)

# 嘉立创EDA 的层编号（ELayerCode）
E_TOP, E_BOTTOM = 1, 2
E_TOP_SILK, E_BOT_SILK = 3, 4
E_TOP_SOLDER, E_BOT_SOLDER, E_TOP_PASTE, E_BOT_PASTE = 5, 6, 7, 8
E_OUTLINE, E_MULTI, E_DOCUMENT, E_MECHANICAL = 11, 12, 13, 14
E_INNER1 = 15
E_SUBSTRATE = 361  # 第一层介质
E_DRILL_DRAWING = 56

# Altium 层编号 → 嘉立创EDA 层编号（固定部分）
_FIXED_LAYERS = {
    1: E_TOP, 32: E_BOTTOM,
    33: E_TOP_SILK, 34: E_BOT_SILK,
    35: E_TOP_PASTE, 36: E_BOT_PASTE,
    37: E_TOP_SOLDER, 38: E_BOT_SOLDER,
    55: E_DRILL_DRAWING, 73: E_DRILL_DRAWING,
    74: E_MULTI,
}
# 底层器件的封装按顶层定义，属于它的图元要换到对面那一层
_FLIP = {1: 32, 32: 1, 33: 34, 34: 33, 35: 36, 36: 35, 37: 38, 38: 37}

# 封装文档里的 19 条 LAYER 记录：层号、类型、名称、颜色，与官方示例封装文档一致
FOOTPRINT_LAYERS = [
    (1, "TOP", "Top Layer", "#FF0000", "#7F0000"),
    (2, "BOTTOM", "Bottom Layer", "#0000FF", "#00007F"),
    (3, "TOP_SILK", "Top Silkscreen Layer", "#FFCC00", "#7F6600"),
    (4, "BOT_SILK", "Bottom Silkscreen Layer", "#66CC33", "#336619"),
    (7, "TOP_PASTE_MASK", "Top Paste Mask Layer", "#808080", "#404040"),
    (8, "BOT_PASTE_MASK", "Bottom Paste Mask Layer", "#800000", "#400000"),
    (5, "TOP_SOLDER_MASK", "Top Solder Mask Layer", "#800080", "#400040"),
    (6, "BOT_SOLDER_MASK", "Bottom Solder Mask Layer", "#AA00FF", "#55007F"),
    (13, "DOCUMENT", "Document Layer", "#FFFFFF", "#7F7F7F"),
    (11, "OUTLINE", "Board Outline Layer", "#FF00FF", "#7F007F"),
    (12, "MULTI", "Multi-Layer", "#C0C0C0", "#606060"),
    (9, "TOP_ASSEMBLY", "Top Assembly Layer", "#33CC99", "#19664C"),
    (10, "BOT_ASSEMBLY", "Bottom Assembly Layer", "#5555FF", "#2A2A7F"),
    (14, "MECHANICAL", "Mechanical Layer", "#F022F0", "#781178"),
    (52, "COMPONENT_MODEL", "Component Model Layer", "#FFFFFF", "#7F7F7F"),
    (48, "COMPONENT_SHAPE", "Component Shape Layer", "#00CCCC", "#006666"),
    (51, "PIN_FLOATING", "Pin Floating Layer", "#FF99FF", "#7F4C7F"),
    (49, "COMPONENT_MARKING", "Component Marking Layer", "#66FFCC", "#337F66"),
    (50, "PIN_SOLDERING", "Pin Soldering Layer", "#CC9999", "#664C4C"),
]
_EXTRA_PCB_LAYERS = [
    (47, "HOLE", "Hole Layer", "#222222", "#111111"),
    (56, "DRILL_DRAWING", "Drill Drawing Layer", "#008080", "#004040"),
]
_INNER_COLORS = ["#999966", "#008000", "#00FF00", "#BC8E00", "#70DBFA", "#00CC66"]

# 客户端生成的模板里保留的记录类型：层、规则、画布、显示设置等；其余都是图元，换成本次转换的
TEMPLATE_TYPES = {
    "PRIMITIVE", "CANVAS", "LAYER", "LAYER_PHYS", "ACTIVE_LAYER", "RULE_TEMPLATE", "RULE", "SILK_OPTS",
    "D3_ATTRIBUTE", "PREFERENCE", "PANELIZE", "PANELIZE_STAMP", "PANELIZE_SIDE",
}

FILL_STROKE = 0.2  # 填充、禁止区域的描边宽度：与官方示例相同
OUTLINE_WIDTH = 10  # 板框线宽：与官方示例相同
MIN_LINE = 0.1  # 短于它的直线客户端读入时丢弃（mil）
MIN_AREA = 0.01  # 面积比它小的填充客户端读入时丢弃（平方 mil）
SLIM = 0.02  # 禁止区每边往里收这么多（mil）：铜正好贴着它的边时，客户端会报间距为 0 的违规（C3 有 91 条）
MIN_SWEEP = 0.1  # 小于它的圆弧写成直线：客户端丢弃 0.01° 以下的圆弧，0.1° 的弧与弦最多差 r·1.2e-7
FULL_SWEEP = 359.9  # 超过它的圆弧拆成两段：起点终点重合的圆弧客户端会丢弃
_SPECIAL_STRINGS = {".designator", ".comment"}


def mil(value: float) -> float:
    return value / UNITS_PER_MIL


# ---------------------------------------------------------------- 层与坐标


class LayerMap:
    """Altium 层 → 嘉立创EDA 层。内层按叠层顺序依次映射到 Inner1、Inner2……；
    机械层先全部并入 Mechanical Layer（14），按层拆开放到自定义层留到 W5。"""

    def __init__(self, board: Board) -> None:
        inner = [l for l in board.layers if l.id not in (TOP_LAYER, BOTTOM_LAYER)]
        self.inner = {l.id: (E_INNER1 + k, l) for k, l in enumerate(inner)}
        self.planes = [E_INNER1 + k for k, l in enumerate(inner) if l.plane]
        self.signals = [E_INNER1 + k for k, l in enumerate(inner) if not l.plane]

    def __call__(self, layer: int, flip: bool = False) -> int | None:
        if flip:
            layer = _FLIP.get(layer, layer)
        if layer in _FIXED_LAYERS:
            return _FIXED_LAYERS[layer]
        if layer in self.inner:
            return self.inner[layer][0]
        if 57 <= layer <= 72:
            return E_MECHANICAL
        return None


@dataclass(frozen=True)
class Placement:
    """器件在嘉立创EDA 里的放置：位置（mil）、旋转角（逆时针）、是否在底层。

    封装坐标 → 板上坐标：底层先上下翻转（y 取反），再旋转 angle，再平移到 (x, y)。local() 是它的逆运算。
    这是客户端 4.1.128 的约定，用 C3 的 90 个、C4 的 2 个底层器件逐个引脚核对过。

    Altium 的底层器件是先左右翻转（x 取反）再旋转，两者正好差 180°，见 of()。
    """

    x: float
    y: float
    angle: float
    bottom: bool

    @classmethod
    def of(cls, comp: Component) -> "Placement":
        """Altium 器件的放置。底层器件的角度加 180°，这样反推出来的封装与顶层器件的朝向一致，可以共用。"""
        bottom = comp.layer == "BOTTOM"
        return cls(mil(comp.x), mil(comp.y), (comp.rotation + (180 if bottom else 0)) % 360, bottom)

    def local(self, x: float, y: float) -> tuple[float, float]:
        dx, dy = x - self.x, y - self.y
        a = math.radians(-self.angle)
        lx, ly = dx * math.cos(a) - dy * math.sin(a), dx * math.sin(a) + dy * math.cos(a)
        return (lx, -ly) if self.bottom else (lx, ly)

    def to_board(self, lx: float, ly: float) -> tuple[float, float]:
        if self.bottom:
            ly = -ly
        a = math.radians(self.angle)
        return self.x + lx * math.cos(a) - ly * math.sin(a), self.y + lx * math.sin(a) + ly * math.cos(a)

    def direction(self, angle: float) -> float:
        """板上的方向角 → 封装坐标系里的方向角。"""
        a = angle - self.angle
        return -a % 360 if self.bottom else a % 360

    def sweep(self, sweep: float) -> float:
        return -sweep if self.bottom else sweep


class Frame:
    """写记录时用的坐标系：板上（placement 为 None）或某个器件的封装内。"""

    def __init__(self, layers: LayerMap, placement: Placement | None = None) -> None:
        self.layers = layers
        self.placement = placement
        self.flip = bool(placement and placement.bottom)

    def xy(self, x: float, y: float) -> tuple[float, float]:
        """内部单位的板上坐标 → 本坐标系里的 mil 坐标。"""
        bx, by = mil(x), mil(y)
        return self.placement.local(bx, by) if self.placement else (bx, by)

    def direction(self, angle: float) -> float:
        return self.placement.direction(angle) if self.placement else angle % 360

    def vector(self, x: float, y: float) -> tuple[float, float]:
        """板上的方向向量 → 本坐标系里的。"""
        if self.placement is None:
            return x, y
        (x0, y0), (x1, y1) = self.placement.local(self.placement.x, self.placement.y), self.placement.local(self.placement.x + x, self.placement.y + y)
        return x1 - x0, y1 - y0

    def sweep(self, sweep: float) -> float:
        return self.placement.sweep(sweep) if self.placement else sweep

    def layer(self, altium_layer: int) -> int | None:
        return self.layers(altium_layer, self.flip)

    def side(self, altium_side: int) -> int:
        """焊盘的一面（1 顶层 / 32 底层）在本坐标系里对应的面。"""
        return _FLIP.get(altium_side, altium_side) if self.flip else altium_side


# ---------------------------------------------------------------- 环（带圆弧的闭合轮廓）

# 环的每个点：(x, y, sweep, cx, cy)，sweep 是从这个点到下一个点的圆弧扫过角（度，逆时针为正），
# 0 为直线；(cx, cy) 是圆弧的圆心，直线时无意义。


def _outline_ring(outline: list[Vertex] | tuple[Vertex, ...], frame: Frame) -> list[tuple]:
    ring = []
    n = len(outline)
    for k, v in enumerate(outline):
        x, y = frame.xy(v.x, v.y)
        nxt = outline[(k + 1) % n]
        sweep = signed_sweep(v, nxt)
        cx, cy = frame.xy(v.cx, v.cy) if sweep else (0.0, 0.0)
        # 有的文件里，圆弧两端的顶点不在圆周上（盲测里见过差 21 µm 的）。Altium 照圆心和半径画，再用直线接上；
        # 客户端由端点和扫过角倒推圆心，大圆弧会整个偏掉。所以端点取圆周上的，差出来的一小段用直线补
        ends = [_on_circle(p, v) for p in (v, nxt)] if sweep else [None, None]
        if ends[0] is not None:
            ring.append((x, y, 0.0, 0.0, 0.0))
            x, y = frame.xy(*ends[0])
        ring.append((x, y, frame.sweep(sweep), cx, cy))
        if ends[1] is not None:
            ring.append((*frame.xy(*ends[1]), 0.0, 0.0, 0.0))
    return _split_full_arcs(_dedupe(ring))


def _on_circle(p: Vertex, arc: Vertex) -> tuple[float, float] | None:
    """p 离 arc 的圆周超过 5 µm 时，给出圆周上同一方向的点。"""
    distance = math.hypot(p.x - arc.cx, p.y - arc.cy)
    if distance == 0 or abs(distance - arc.radius) <= 0.2 * UNITS_PER_MIL:
        return None
    scale = arc.radius / distance
    return arc.cx + (p.x - arc.cx) * scale, arc.cy + (p.y - arc.cy) * scale


def _split_full_arcs(ring: list[tuple]) -> list[tuple]:
    """起点与终点重合（整圆）的圆弧拆成两段半圆。"""
    out = []
    n = len(ring)
    for k, (x, y, s, cx, cy) in enumerate(ring):
        nx_, ny_ = ring[(k + 1) % n][:2]
        if s and (abs(s) > FULL_SWEEP or math.hypot(nx_ - x, ny_ - y) < 1e-6):
            a0 = math.atan2(y - cy, x - cx)
            r = math.hypot(x - cx, y - cy)
            mid = a0 + math.radians(s / 2)
            out.append((x, y, s / 2, cx, cy))
            out.append((cx + r * math.cos(mid), cy + r * math.sin(mid), s / 2, cx, cy))
        else:
            out.append((x, y, s, cx, cy))
    return out


def _smooth(ring: list[tuple]) -> list[tuple[float, float]]:
    """折成很细的折线，圆弧处最多差 1 µm。"""
    return _flat(ring, min([5.0, *(arc_step(math.hypot(x - cx, y - cy) * UNITS_PER_MIL) for x, y, s, cx, cy in ring if s)]))


def _dedupe(ring: list[tuple], eps: float = 1e-6) -> list[tuple]:
    """去掉与下一点重合的点（零长度的边）；只有一个点的环保持原样。"""
    if len(ring) < 2:
        return ring
    out = []
    n = len(ring)
    for k, p in enumerate(ring):
        q = ring[(k + 1) % n]
        if math.hypot(q[0] - p[0], q[1] - p[1]) < eps and not (p[2] and abs(p[2]) > FULL_SWEEP):
            continue
        out.append(p)
    return out or ring[:1]


def _flat(ring: list[tuple], step: float = 5.0) -> list[tuple[float, float]]:
    pts = []
    for x, y, s, cx, cy in ring:
        pts.append((x, y))
        if s:
            a0 = math.atan2(y - cy, x - cx)
            r = math.hypot(x - cx, y - cy)
            steps = max(1, math.ceil(abs(s) / step))
            pts += [(cx + r * math.cos(a0 + math.radians(s) * i / steps), cy + r * math.sin(a0 + math.radians(s) * i / steps)) for i in range(1, steps)]
    return pts


def _signed_area(points: list[tuple[float, float]]) -> float:
    return sum(points[k - 1][0] * points[k][1] - points[k][0] * points[k - 1][1] for k in range(len(points))) / 2


def _reverse(ring: list[tuple]) -> list[tuple]:
    """反转环的走向：第 k 条边 (p_k → p_k+1, s_k) 变成 (p_k+1 → p_k, -s_k)。"""
    n = len(ring)
    out = [(ring[0][0], ring[0][1], -ring[n - 1][2], ring[n - 1][3], ring[n - 1][4])]
    for k in range(n - 1, 0, -1):
        prev = ring[k - 1]
        out.append((ring[k][0], ring[k][1], -prev[2], prev[3], prev[4]))
    return out


def _oriented(ring: list[tuple], clockwise: bool) -> list[tuple]:
    area = _signed_area(_flat(ring))
    return _reverse(ring) if (area > 0) == clockwise else ring


def _ray_hits(ring: list[tuple], mx: float, my: float):
    """从 (mx, my) 向 +x 的射线与环的交点：(距离, 边序号, 交点, 前半段扫过角)。"""
    n = len(ring)
    for k, (px, py, s, cx, cy) in enumerate(ring):
        qx, qy = ring[(k + 1) % n][:2]
        if not s:
            if (py > my) == (qy > my):
                continue  # 不跨过射线所在的水平线（含水平边）
            t = (my - py) / (qy - py)
            ix = px + t * (qx - px)
            if ix >= mx - 1e-9:
                yield ix - mx, k, (ix, my), 0.0
            continue
        r = math.hypot(px - cx, py - cy)
        dy = my - cy
        if abs(dy) > r:
            continue
        a_start = math.degrees(math.atan2(py - cy, px - cx))
        for ix in (cx + math.sqrt(r * r - dy * dy), cx - math.sqrt(r * r - dy * dy)):
            if ix < mx - 1e-9:
                continue
            a = math.degrees(math.atan2(my - cy, ix - cx))
            d = (a - a_start) % 360 if s > 0 else (a_start - a) % 360
            if d <= abs(s) + 1e-9:
                yield ix - mx, k, (ix, my), math.copysign(d, s)


def _pieces(shape) -> list:
    """图形分成的几块，大的在前。单位与 IR 相同。"""
    from .shapes import polygons_in

    return sorted((g for g in polygons_in(shape) if g.area > MIN_AREA * UNITS_PER_MIL**2), key=lambda g: -g.area)


def keyhole(outer: list[tuple], holes: list[list[tuple[float, float]]]) -> list[tuple]:
    """把带孔的区域连成一个环：从每个孔最右的点向 +x 引一条零宽的缝接到外轮廓上。

    客户端的 FILL 把路径里的多个子路径当成并列的独立多边形，不能表示孔，所以把孔并进外轮廓。
    外轮廓顺时针、孔逆时针（与客户端的约定相同）。孔按最右点从右到左处理，射线最先碰到的
    边（外轮廓或已并入的孔）一定可见，缝不会穿过别的边。
    """
    ring = list(_oriented(outer, clockwise=True))
    for hole in sorted(holes, key=lambda h: -max(p[0] for p in h)):
        pts = [(x, y, 0.0, 0.0, 0.0) for x, y in hole]
        pts = _oriented(_dedupe(pts), clockwise=False)
        if len(pts) < 3:
            continue
        m = max(range(len(pts)), key=lambda i: (pts[i][0], -pts[i][1]))
        mx, my = pts[m][:2]
        hits = list(_ray_hits(ring, mx, my))
        if not hits:
            if abs(_signed_area(_flat(pts))) < 1:
                continue  # 落在外面、细得看不见的，不能因为它丢掉整块铜皮
            raise ValueError("孔不在外轮廓内")
        _, k, (ix, iy), first = min(hits, key=lambda h: h[0])
        px, py, s, cx, cy = ring[k]
        rotated = pts[m:] + pts[:m]
        bridge = [(px, py, first, cx, cy), (ix, iy, 0.0, 0.0, 0.0)]
        bridge += rotated
        bridge += [(mx, my, 0.0, 0.0, 0.0), (ix, iy, s - first, cx, cy)]
        ring[k : k + 1] = bridge  # 缝落在顶点上时会有零长度的边，射线碰不到它们，最后一起去掉
    return _dedupe(ring) if holes else ring


def _ring_tokens(ring: list[tuple]) -> list:
    """环的路径。从坐标最小的顶点起笔，同一形状无论原来从哪个顶点开始都写成同样的路径。"""
    start = min(range(len(ring)), key=lambda k: (round(ring[k][0], 3), round(ring[k][1], 3)))
    ring = ring[start:] + ring[:start]
    return ring_path([(x, y, num(s, 6) if s else 0) for x, y, s, _, _ in ring])


def _slim(half: float) -> float:
    """禁止布线的线条，半宽减去 SLIM。"""
    return half - SLIM if half > 5 * SLIM else half


def _inset(ring: list[tuple]) -> list[tuple]:
    """禁止区的外框每边往里收 SLIM。带圆弧的、收完不成样子的保持原样。"""
    if len(ring) < 3 or any(s for _, _, s, *_ in ring):
        return ring
    from shapely.geometry import Polygon

    whole = Polygon([(x, y) for x, y, *_ in ring])
    less = whole.buffer(-SLIM, join_style="mitre") if whole.is_valid else whole
    if less.geom_type != "Polygon" or less.is_empty or not whole.is_valid:
        return ring
    return _oriented([(x, y, 0.0, 0.0, 0.0) for x, y in less.exterior.coords[:-1]], clockwise=True)


def _capsule(x1: float, y1: float, x2: float, y2: float, half: float) -> list[tuple]:
    """线段加宽成的跑道形（两端半圆），顺时针。"""
    length = math.hypot(x2 - x1, y2 - y1)
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    nx_, ny_ = -uy * half, ux * half
    return [
        (x1 + nx_, y1 + ny_, 0.0, 0, 0),
        (x2 + nx_, y2 + ny_, -180.0, x2, y2),
        (x2 - nx_, y2 - ny_, 0.0, 0, 0),
        (x1 - nx_, y1 - ny_, -180.0, x1, y1),
    ]


def _arc_band(cx: float, cy: float, r: float, a0: float, sweep: float, half: float) -> list[tuple] | None:
    """圆弧加宽成的弯带（两端半圆），sweep 为正；内半径不为正时返回 None。"""
    if r - half <= 0:
        return None
    a1 = a0 + sweep

    def at(radius, a):
        return cx + radius * math.cos(math.radians(a)), cy + radius * math.sin(math.radians(a))

    p1, p2, p3, p4 = at(r + half, a0), at(r + half, a1), at(r - half, a1), at(r - half, a0)
    e, s = at(r, a1), at(r, a0)
    ring = [(*p1, sweep, cx, cy), (*p2, 180.0, *e), (*p3, -sweep, cx, cy), (*p4, 180.0, *s)]
    return _oriented(ring, clockwise=True)


# ---------------------------------------------------------------- 图元记录的内容


@dataclass
class Item:
    """一个待写出的图元：记录类型、内容（不含 zIndex 等由所在文档决定的字段）和所属网络。"""

    type: str
    body: dict
    net: str = ""
    num: str | None = None  # 焊盘号

    def key(self) -> str:
        """排序用的粗键：数值取 1 位小数。同一封装的各个实例按它排序后逐项比较（见 same_items）。"""

        def rounded(v):
            if isinstance(v, float):
                return round(v, 1)
            if isinstance(v, list):
                return [rounded(x) for x in v]
            if isinstance(v, dict):
                return {k: rounded(x) for k, x in v.items()}
            return v

        return self.type + json.dumps(rounded(self.body), sort_keys=True, ensure_ascii=False)


SAME_TOLERANCE = 0.005  # mil，约 0.13 µm：Altium 里同一封装的各实例，坐标最多差 0.0001 mil
SAME_ANGLE_TOLERANCE = 0.01  # 度


def _close(a, b, angle: bool = False) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or isinstance(a, str) or a is None or b is None:
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if angle:
            d = abs(a - b) % 360
            return min(d, 360 - d) <= SAME_ANGLE_TOLERANCE
        return abs(a - b) <= SAME_TOLERANCE
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_close(x, y, angle) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_close(a[k], b[k], k in ("angle", "padAngle", "relativeAngle")) for k in a)
    return a == b


def same_items(a: list[Item], b: list[Item]) -> bool:
    """两组已排序的图元是否同一封装：逐项类型、焊盘号相同，数值在容差内。
    逐项比对通过时，两组的焊盘一一对应，焊盘网络可以按序号映射。"""
    return len(a) == len(b) and all(x.type == y.type and x.num == y.num and _close(x.body, y.body) for x, y in zip(a, b))


MIDDLE = 2  # 焊盘在各个中间层上的形状都一样，用第一个中间层的编号去查


def _top_only(pad: Pad) -> Pad:
    """各层都有、却没有孔的焊盘，写成顶层的贴片焊盘，其余各层上的见 Converter._undrilled()。别的焊盘原样返回。"""
    if pad.layer != MULTI_LAYER or pad.hole > 0:
        return pad
    return replace(pad, layer=TOP_LAYER, custom=tuple(c for c in pad.custom if c[0] == TOP_LAYER))


def _pad_def(pad: Pad, side: int, x: float, y: float, angle: float) -> dict:
    """焊盘在 Altium 某一层（1 顶层 / 32 底层 / 其余为中间层）的形状。(x, y) 和 angle 是焊盘在所写坐标系里的中心和转角。

    RECT 的 radius 是圆角占短边一半的百分比（0–100），与 Altium 的存法相同。格式文档写的是 mil，
    但用客户端 4.1.128 导出 Gerber 实测是百分比：40×20 mil 的焊盘写 25，圆角为 2.5 mil。
    """
    shape, size, radius = pad.on_side(side)
    w, h = mil(size[0]), mil(size[1])
    if shape == "round" or shape == "octagon" and min(size) <= 0:  # 没有面积的多边形，客户端会连孔一起丢掉（验收 W2 的 30 个安装孔）
        if size[0] == size[1]:
            return {"padType": "ELLIPSE", "width": num(w), "height": num(h)}
        return {"padType": "OVAL", "width": num(w), "height": num(h)}
    if shape == "rounded_rect":
        percent = pad.corner_radius[1 if side == BOTTOM_LAYER else 0 if side == TOP_LAYER else 2]
        return {"padType": "RECT", "width": num(w), "height": num(h), "radius": num(percent)}
    if shape == "octagon":
        # 多边形焊盘的路径是所在文档的绝对坐标，角度要先转好：客户端不会再按 centerX、centerY、padAngle 变换它
        c, hw, hh = mil(radius), w / 2, h / 2
        corners = [(-hw + c, -hh), (hw - c, -hh), (hw, -hh + c), (hw, hh - c), (hw - c, hh), (-hw + c, hh), (-hw, hh - c), (-hw, -hh + c)]
        cos, sin = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        placed = [(x + px * cos - py * sin, y + px * sin + py * cos) for px, py in corners]
        return {"padType": "POLYGON", "path": eprj3.polyline_path(placed + placed[:1])}
    return {"padType": "RECT", "width": num(w), "height": num(h), "radius": 0}


def _hole_def(pad: Pad) -> dict | None:
    if pad.hole <= 0:
        return None
    d = num(mil(pad.hole))
    if pad.slot:  # 长方孔也写成槽孔：写成 RECT，客户端 4.1.128 只钻中间一个圆孔。原厂的钻孔文件里也是用铣刀走一条槽（盲测 D22）
        return {"holeType": "SLOT", "width": num(mil(pad.slot_length)), "height": d}
    if pad.hole_shape == "square":
        return {"holeType": "RECT", "width": d, "height": d}
    return {"holeType": "ROUND", "width": d, "height": d}


def _plane_pad(pad: Pad, ring: int, relative: float) -> dict:
    """通孔焊盘在它接着的内电层上的形状：孔加上四周 ring 宽的一圈，这一圈在铜皮里本来就是铜。"""
    d = num(mil(pad.hole + 2 * ring))
    if pad.slot and min(relative % 90, -relative % 90) < SAME_ANGLE_TOLERANCE:
        long = num(mil(pad.slot_length + 2 * ring))
        along = min(relative, 180 - relative) < 45  # 槽沿着焊盘的宽度方向
        return {"padType": "OVAL", "width": long if along else d, "height": d if along else long}
    return {"padType": "ELLIPSE", "width": d, "height": d}  # 斜放的槽孔取中间的圆，同样不超出那一圈铜


def _plane_rings(board: Board, planes: dict[int, Plane]) -> dict[int, dict[int, int]]:
    """内电层 → {接到这一层的通孔焊盘：孔边那圈铜的宽度}。同一封装的同一个焊盘统一取最窄的：
    旁边的过孔不同，这一圈的宽窄就不同，不统一的话同一种封装会被拆成好几份。"""
    pads = {p.index: p for p in board.pads}

    def group(index: int) -> tuple:
        pad = pads[index]
        return (index,) if pad.component is None else (board.components[pad.component].footprint, pad.name)

    narrowest: dict[tuple, int] = {}
    for plane in planes.values():
        for index, ring in plane.rings.items():
            narrowest[group(index)] = min(ring, narrowest.get(group(index), ring))
    return {layer: {index: narrowest[group(index)] for index in plane.rings} for layer, plane in planes.items()}


def _hidden_layers(obj, frame: Frame) -> list[int]:
    """去掉了焊环的中间信号层，换成嘉立创EDA 的层编号。"""
    return sorted(code for code in map(frame.layers, obj.hidden) if code is not None)


def _hole_offset(pad: Pad, frame: Frame, angle: float) -> dict:
    """孔相对焊盘坐标的偏移。客户端的焊盘坐标是铜皮的中心，padOffset 从铜皮中心指向孔，方向随 padAngle 转；
    Altium 反过来，坐标是孔，偏移从孔指向铜皮。只有顶层的偏移写得下，各层偏移不同的没有见过。"""
    if pad.hole <= 0 or not pad.offsets:
        return {"padOffsetX": 0, "padOffsetY": 0}
    (hx, hy), (x, y), a = frame.xy(pad.x, pad.y), frame.xy(*pad.centre(TOP_LAYER)), math.radians(-angle)
    dx, dy = hx - x, hy - y
    return {"padOffsetX": num(dx * math.cos(a) - dy * math.sin(a)), "padOffsetY": num(dx * math.sin(a) + dy * math.cos(a))}


CLOSED = -1000  # 客户端用这个扩展量表示不开窗（盖油）


def _expansions(opening: Opening | None, frame: Frame, pad: bool) -> dict:
    """焊盘、过孔的开窗字段。要么全部留空、跟着规则走，要么全部写上：只写一部分时，客户端 4.1.128 会把
    焊盘上留空的那几个当成 0，过孔则整条不生效。"""
    def value(e: int | None) -> float:
        return CLOSED if e is None else num(mil(e))

    top, bottom = ("bottom", "top") if frame.flip else ("top", "bottom")
    fields = {f"{top}SolderExpansion": opening and value(opening.solder[0]), f"{bottom}SolderExpansion": opening and value(opening.solder[1])}
    if pad:
        fields.update({f"{side}PasteExpansion": opening and value(opening.paste) for side in ("top", "bottom")})
    return fields


def pad_item(pad: Pad, frame: Frame, net: str, rings: dict[int, dict[int, int]] | None = None, opening: Opening | None = None, outline: list | None = None,
             connection: tuple[str, float, float, int] | None = None) -> Item:
    """焊盘。默认形状取本坐标系顶层那一面；另一面、中间层、内电层形状不同时写进 specialPad。rings 见 _plane_rings()。
    outline：自定义形状的焊盘的轮廓路径，各层都一样，见 Converter._outline()。connection：与铺铜、内电层的连接方式，见 rules._connection()；没有时跟着规则走。

    Altium 的内电层上没有焊环，不接这一层的通孔焊盘在 unusedInnerLayers 里隐藏。接着的不能隐藏：
    客户端重建内电层时会把隐藏的焊盘当成不接，四周挖空；它在别的层还连着时，DRC 也不会报。
    """
    through = pad.layer == MULTI_LAYER
    x, y = frame.xy(*pad.centre(TOP_LAYER if through else pad.layer))
    angle = frame.direction(pad.rotation)

    def shape(side: int) -> dict:
        return {"padType": "POLYGON", "path": outline} if outline else _pad_def(pad, side, x, y, angle)

    if through:
        layer = E_MULTI
        top_side = frame.side(TOP_LAYER)  # 本坐标系的顶层对应 Altium 的哪一面
        default, other, middle = shape(top_side), shape(_FLIP[top_side]), shape(MIDDLE)
        special = [] if other == default else [{"startLayer": E_BOTTOM, "endLayer": E_BOTTOM, "pad": other}]
        if middle != default:
            special += [{"startLayer": code, "endLayer": code, "pad": middle} for code in frame.layers.signals if code not in map(frame.layers, pad.hidden)]
    else:
        layer = E_TOP if frame.side(pad.layer) == TOP_LAYER else E_BOTTOM
        default = shape(pad.layer)
        special = []
    if default.get("padType") != "POLYGON":
        angle %= 180  # 这几种形状转 180° 不变
    relative = 0.0
    if pad.slot:
        relative = (-pad.slot_rotation if frame.flip else pad.slot_rotation) % 180
    hidden = _hidden_layers(pad, frame)
    for inner, joined in (rings or {}).items() if pad.hole > 0 else ():
        if pad.index in joined:
            special.append({"startLayer": inner, "endLayer": inner, "pad": _plane_pad(pad, joined[pad.index], relative)})
        else:
            hidden.append(inner)
    body = {
        "groupId": 0,
        "netName": "",
        "layerId": layer,
        "num": pad.name,
        "centerX": num(x),
        "centerY": num(y),
        "padAngle": num(angle, 6),
        "hole": _hole_def(pad),
        "defaultPad": default,
        "specialPad": special,
        **_hole_offset(pad, frame, angle),
        "relativeAngle": num(relative, 6),
        "plated": pad.plated if pad.hole > 0 else True,
        "padType": "NORMAL",
        **_expansions(opening, frame, pad=True),
        **dict(zip(("connectMode", "spokeSpace", "spokeWidth", "spokeAngle"), (connection[0], *(map(num, connection[1:]) if connection[0] == "DIVERGENCE" else (None,) * 3)) if connection else (None,) * 4)),
        "unusedInnerLayers": hidden,
        "padLen": 0,
        "propagationDelay": 0,
        "attrsMap": {},
    }
    return Item("PAD", body, net, pad.name)


def _is_track(frame: Frame, layer: int) -> bool:
    """能不能写成 LINE、ARC。这两种记录在客户端（4.1.128）里只表示板上信号层的走线：
    写在非铜层、内电层上会被悄悄丢掉，导出的 Gerber 里也没有；封装里出现 ARC 更会让读入中断，
    这个器件和它后面的器件全部丢失。其余情形一律写成 POLY，编辑器自己也是这样写的。"""
    return frame.placement is None and eprj3.is_copper(layer) and layer not in frame.layers.planes


def _poly(path: list, width: float, layer: int, net: str = "") -> Item:
    return Item("POLY", {
        "groupId": 0, "netName": "", "layerId": layer, "width": num(width), "path": path, "polyType": "NORMAL",
    }, net)


def _line(x1, y1, x2, y2, width, layer, net="", track: bool = True) -> Item:
    """直线。两个端点按坐标排序：Altium 旋转器件时会调换走线的起点和终点，排序后同一封装的
    各个实例才能写成同样的记录。track 为假时写成 POLY（见 _is_track）。"""
    if (round(x2, 3), round(y2, 3)) < (round(x1, 3), round(y1, 3)):
        x1, y1, x2, y2 = x2, y2, x1, y1
    if not track:
        return _poly([num(x1), num(y1), "L", num(x2), num(y2)], width, layer, net)
    return Item("LINE", {
        "groupId": 0, "netName": "", "layerId": layer,
        "startX": num(x1), "startY": num(y1), "endX": num(x2), "endY": num(y2),
        "width": num(width),
    }, net)


def _fill(path: list, layer: int, net: str = "") -> Item:
    return Item("FILL", {
        "groupId": 0, "netName": "", "layerId": layer, "width": FILL_STROKE, "fillStyle": "SOLID",
        "path": path, "isBridgingCopper": False, "networkList": [], "refs": [],
    }, net)


def _pad_ring(pad: Pad, frame: Frame) -> list[tuple]:
    """焊盘形状的轮廓（带圆弧），已换到所写的坐标系。只用于没有写成焊盘的：图形，或者只在某个内层上的。"""
    side = pad.layer if pad.buried else TOP_LAYER
    shape, (w, h), radius = pad.on_side(side)
    w, h = mil(w) / 2, mil(h) / 2
    r = min(w, h) if shape == "round" else min(mil(radius), w, h) if shape == "rounded_rect" else 0.0
    if shape == "octagon":
        c = mil(radius)
        corners = [(-w + c, -h, 0), (w - c, -h, 0), (w, -h + c, 0), (w, h - c, 0), (w - c, h, 0), (-w + c, h, 0), (-w, h - c, 0), (-w, -h + c, 0)]
    elif r:
        # 每个角：直边的终点（从这里起 90° 圆弧）、下一条直边的起点
        corners = [(w - r, -h, 90), (w, -h + r, 0), (w, h - r, 90), (w - r, h, 0), (-w + r, h, 90), (-w, h - r, 0), (-w, -h + r, 90), (-w + r, -h, 0)]
    else:
        corners = [(-w, -h, 0), (w, -h, 0), (w, h, 0), (-w, h, 0)]
    centres = {0: (w - r, -h + r), 2: (w - r, h - r), 4: (-w + r, h - r), 6: (-w + r, -h + r)}
    x0, y0 = pad.centre(side)
    a = math.radians(pad.rotation)

    def place(px: float, py: float) -> tuple[float, float]:
        return frame.xy(x0 + (px * math.cos(a) - py * math.sin(a)) * UNITS_PER_MIL, y0 + (px * math.sin(a) + py * math.cos(a)) * UNITS_PER_MIL)

    return _dedupe([(*place(px, py), frame.sweep(float(s)), *(place(*centres[k]) if s else (0.0, 0.0))) for k, (px, py, s) in enumerate(corners)])


def _disc(x: float, y: float, r: float) -> list[tuple]:
    """圆：两段半圆。"""
    return [(x - r, y, -180.0, x, y), (x + r, y, -180.0, x, y)]


def _circle(x: float, y: float, r: float) -> list:
    """圆的路径。不用 ["CIRCLE", …]：客户端导出 Gerber 时会把那种写法的圆加粗 0.2 mil。"""
    return _ring_tokens(_disc(x, y, r))


def _dot(x, y, width, layer, net="") -> Item:
    """零长度的线：客户端会丢弃，改写成同样大小的圆形填充。"""
    return _fill([_circle(x, y, width / 2)], layer, net)


def _off(o: Track | Arc, x: float, y: float) -> float:
    """点到走线或圆弧中心线的距离。"""
    if isinstance(o, Track):
        dx, dy = o.x2 - o.x1, o.y2 - o.y1
        k = max(0.0, min(1.0, ((x - o.x1) * dx + (y - o.y1) * dy) / (dx * dx + dy * dy)))
        return math.hypot(x - o.x1 - k * dx, y - o.y1 - k * dy)
    angle, sweep = math.degrees(math.atan2(y - o.cy, x - o.cx)), (o.end_angle - o.start_angle) % 360 or 360.0
    if (angle - o.start_angle) % 360 <= sweep:
        return abs(math.hypot(x - o.cx, y - o.cy) - o.radius)
    return min(math.hypot(x - o.cx - o.radius * math.cos(math.radians(a)), y - o.cy - o.radius * math.sin(math.radians(a))) for a in (o.start_angle, o.end_angle))


def _slit(shape) -> list[tuple]:
    """带孔的多边形（mil）变成一个环：从每个孔往右划一条 0.02 mil 宽的缝，通到外面。

    零宽的缝，客户端在铺铜外框、禁止区里不认，会把孔当成实心的（加测 X79）；路径里写成两个环也一样。
    """
    from shapely.geometry import LineString, box
    from shapely.geometry import Polygon as Shape

    from .shapes import polygons_in

    solid = shape
    for hole in (h for h in shape.interiors if Shape(h).area > 100 * MIN_AREA):  # 交叉处的小圈圈不算（R2 有 16 个，面积都是 0）
        x, y = max(hole.coords)
        beyond = LineString([(x, y), (shape.bounds[2] + 1, y)]).intersection(shape)
        end = min((g for g in getattr(beyond, "geoms", [beyond]) if g.length > SLIM), key=lambda g: g.bounds[0], default=None)
        if end is not None:
            solid = solid.difference(box(x - SLIM, y - SLIM / 2, end.bounds[2] + SLIM, y + SLIM / 2))
    solid = max(polygons_in(solid), key=lambda p: p.area)
    return _oriented([(x, y, 0.0, 0.0, 0.0) for x, y in solid.exterior.coords[:-1]], clockwise=True)


def _keepout(path: list, layer: int, types: list[str]) -> Item:
    return Item("REGION", {
        "groupId": 0, "layerId": layer, "width": FILL_STROKE, "prohibitType": list(types),
        "path": path, "regionType": "PROHIBIT", "name": "",
    })


_BOTTOM_LAYERS = {2, 4, 6, 8, 10}  # 客户端里底面的铜层、丝印、阻焊、锡膏、装配层


class Converter:
    """一次转换的状态：编号、层映射、计数和说明。"""

    def __init__(self, board: Board, ids: IdMaker) -> None:
        self.board = board
        self.ids = ids
        self.layers = LayerMap(board)
        self.notes = Notes()
        self.planes = {self.layers(l.id): solve_plane(board, l.id, self.notes) for l in board.layers if l.plane}
        self.rings = _plane_rings(board, self.planes)
        self.masks = Masks(board, self.notes)
        self.rules = self._rules()
        self.gaps = PourGaps(board)
        # 能写成可以重新灌的铺铜的那些，以及各自灌好的铜皮：每块是 [外轮廓, 孔, …]。画在阻焊层、丝印层上的不算，客户端不输出那里的铺铜
        signals = {l.id for l in board.layers if not l.plane}
        self.pours: dict[int, list[list[list[tuple]]]] = {q.index: [] for q in board.polygons if q.layer in signals and q.hatch == "Solid" and encloses(q.outline)}
        self._strokes: dict[tuple[int, int], list] | None = None  # (层, 网络) → 走线和圆弧，见 _covered()
        self.shapes = [("tracks", self.track_items), ("arcs", self.arc_items), ("fills", self.fill_items), ("regions", self.region_items)]

    def _rules(self) -> RuleSet:
        """设计规则。写法五花八门，万一碰上处理不了的，只丢掉规则，板子照样转，并且说清楚。"""
        try:
            return translate(self.board, [(l.id, self.layers(l.id)) for l in self.board.layers], self.notes, {index for joined in self.rings.values() for index in joined})
        except Exception as exc:
            self.note(PENDING, f"设计规则都没有迁移，客户端用自己的默认规则：翻译时程序内部出错（{type(exc).__name__}：{exc}），请反馈给我们"[:200])
            return without_rules(self.board)

    def net(self, index: int | None) -> str:
        return self.board.net_name(index) or ""

    def note(self, effect: str, text: str, n: int = 1, at: Iterable[tuple[str, int]] = ()) -> None:
        self.notes.add(effect, text, n, at)

    def pad_items(self, p: Pad, frame: Frame) -> list[Item]:
        if p.graphic:
            return self._pad_graphic(p, frame)
        if p.buried:
            return self._pad_buried(p, frame)
        if p.slot and p.hole_shape == "square":
            self.note(CHANGED, "长方孔写成了槽孔：客户端导出长方孔时只钻中间一个圆孔。原厂也是用铣刀走槽，做出来两端都是圆的", at=[("pads", p.index)])
        opening, p = self.masks.opening(p), _top_only(p)
        outline, holes = self._outline(p) or (None, [])
        if outline is None and p.layer == MULTI_LAYER and self._odd_layers(p):
            p = self._plain(p)
        ring = _oriented(_outline_ring(outline, frame), clockwise=True) if outline else []
        path = _ring_tokens(keyhole(ring, [[frame.xy(x, y) for x, y in hole] for hole in holes]) if holes else ring) if ring else None
        return [pad_item(p, frame, self.net(p.net), self.rings, opening, path, self.rules.own.get(p.index))]

    def _signal_layers(self, p: Pad) -> list[int]:
        """焊盘在哪几个信号层上有铜。"""
        return [p.layer] if p.layer != MULTI_LAYER else [l.id for l in self.board.layers if not l.plane and l.id not in p.hidden]

    def _plain(self, p: Pad) -> Pad:
        """写不成一个多边形的异形通孔焊盘，写成最接近的现成形状，差的部分见 pad_extras()。

        八边形改成圆的。自定义形状没有盖住基本形状的那几层，缩到和孔一样大：那一圈本来没有铜，这样会被钻掉。
        """
        from .artwork import pad_copper

        sides = {TOP_LAYER: "top", BOTTOM_LAYER: "bottom"}
        own = replace(p, custom=(), **{f"{field}_{name}": p.on_side(side)[k] for side, name in ((MIDDLE, "mid"), (BOTTOM_LAYER, "bottom")) for k, field in enumerate(("shape", "size"))})
        bare = {sides.get(k, "mid") for k in self._signal_layers(p) if any(side == k for side, _ in p.custom)
                and pad_copper(self.board, own, k, 1.0).difference(pad_copper(self.board, p, k, 1.0)).area > MIN_AREA * UNITS_PER_MIL**2}
        shapes = {f"shape_{name}": "round" for name in ("top", "mid", "bottom") if name in bare or getattr(own, f"shape_{name}") == "octagon"}
        return replace(own, **{f"size_{name}": (p.hole, p.hole) for name in bare}, **shapes)

    def _pad_graphic(self, p: Pad, frame: Frame) -> list[Item]:
        """画在丝印、阻焊、锡膏、机械等层上的“焊盘”：没有铜，写成同样形状的填充。写成焊盘的话，板上会多出一块铜。"""
        layer = frame.layer(p.layer)
        if layer is None or p.layer == KEEPOUT:
            self.note(PENDING, "画在禁止布线层等层上的焊盘未写出（没有对应的层）")
            return []
        if p.covered:
            self.note(CHANGED, "画在阻焊层上、又设了盖油的焊盘，Altium 不输出，没有写出")
            return []
        self.note(CHANGED, "画在丝印、阻焊等层上的焊盘只是图形，写成填充")
        return self._pad_fill(p, frame, layer)

    def _pad_fill(self, p: Pad, frame: Frame, layer: int, net: str = "") -> list[Item]:
        """没有写成焊盘的“焊盘”：同样形状的填充。"""
        if any(side == p.layer for side, _ in p.custom):
            from .artwork import pad_copper

            return self.shape_items(pad_copper(self.board, p, p.layer, 1.0), frame, layer, net)
        return [_fill([_ring_tokens(_oriented(_pad_ring(p, frame), clockwise=True))], layer, net)]

    def _pad_buried(self, p: Pad, frame: Frame) -> list[Item]:
        """只在某个内层上的焊盘写成那一层的铜皮：客户端的焊盘只能在顶层、底层或者贯穿各层。"""
        if is_plane(p.layer) or (layer := frame.layer(p.layer)) is None:
            self.note(LOST, "画在内电层上的贴片焊盘未写出", at=[("pads", p.index)])
            return []
        self.note(CHANGED, "只画在内层上的焊盘写成了那一层的铜皮，器件里少了这个脚", at=[("pads", p.index)])
        return self._pad_fill(p, frame, layer, self.net(p.net))

    def _odd_layers(self, p: Pad) -> list[int]:
        """焊盘的铜皮在哪几层上不是客户端现成的形状：自定义形状，或者八边形。没有铜的安装孔不算。"""
        return [k for k in self._signal_layers(p) if any(side == k for side, _ in p.custom) or p.on_side(k)[0] == "octagon" and min(p.on_side(k)[1]) > 0]

    def _outline(self, p: Pad) -> tuple[list[Vertex], list] | None:
        """异形焊盘能写成一个多边形焊盘时，它在板上的 (轮廓, 里面的洞)。

        客户端的一个焊盘只有一个多边形：只要有一层写了多边形，各层都照它画，内电层上的那一圈也不例外。
        所以各层形状不同的、接着内电层的通孔焊盘不能这样写，连不成一整块的也不能。贴片焊盘只有一层，写最大的那一块，
        其余的见 pad_extras()。
        """
        odd = self._odd_layers(p)
        if not odd or p.layer == MULTI_LAYER and (len(odd) < len(self._signal_layers(p)) or any(p.index in joined for joined in self.rings.values())):
            return None
        from shapely.geometry import Polygon

        from .artwork import pad_copper

        whole, *others = [pad_copper(self.board, p, layer, 1.0) for layer in odd]
        if p.layer != MULTI_LAYER:
            whole = next(iter(_pieces(whole)), None)
        elif whole.geom_type != "Polygon" or whole.interiors or any(whole.symmetric_difference(o).area > MIN_AREA * UNITS_PER_MIL**2 for o in others):
            return None
        if whole is None:
            return None
        regions = [self.board.regions[k] for layer, k in p.custom if layer == odd[0]]
        if len(regions) == 1 and not whole.interiors and (one := Polygon(flatten(regions[0].outline))).is_valid and one.symmetric_difference(whole).area <= 1e-6 * whole.area:
            return list(regions[0].outline), []  # 整个就是那块区域，圆弧照原样
        return [Vertex(round(x), round(y)) for x, y in whole.exterior.coords[:-1]], [list(ring.coords[:-1]) for ring in whole.interiors]

    def pad_extras(self, p: Pad) -> list[Item]:
        """写不成一个多边形的异形焊盘，比现成形状多出来的铜皮和开窗，写成板上的填充。"""
        if p.layer == MULTI_LAYER and p.hole <= 0:
            return self.pad_extras(_top_only(p)) + self._undrilled(p)
        odd = self._odd_layers(p) if not p.graphic and not p.buried else []
        if not odd or p.layer == MULTI_LAYER and self._outline(p) is not None:
            return []
        from .artwork import SEGMENTS, pad_copper

        frame = Frame(self.layers)
        if p.layer != MULTI_LAYER:  # 最大的一块已经写成焊盘，连同它的开窗
            rest = _pieces(pad_copper(self.board, p, p.layer, 1.0))[1:]
            if rest:
                self.note(CHANGED, "不连在一起的异形焊盘，最大的一块写成焊盘，其余的写成了板上的填充，移动器件时不会跟着走", at=[("pads", p.index)])
            return [item for part in rest for item in self.shape_items(part, frame, self.layers(p.layer), self.net(p.net))] + [
                item for w in self.masks.windows_of(p) for part in rest for item in self.shape_items(part.buffer(w.expansion, quad_segs=SEGMENTS), frame, self.layers(w.layer))]
        self.note(CHANGED, "各层形状不同的异形焊盘，多出来的铜皮和开窗写成了板上的填充，移动器件时不会跟着走", at=[("pads", p.index)])
        plain = self._plain(p)
        shapes: dict[int, list[Region]] = {}
        for layer in odd + [k for k in self._signal_layers(p) if k not in odd and plain.on_side(k)[:2] != p.on_side(k)[:2]]:  # 中间层一起缩小时，别的中间层也要补
            shapes[layer] = [replace(self.board.regions[k], pad=None, component=None, net=p.net) for side, k in p.custom if side == layer]
            if not shapes[layer] and min(p.on_side(layer)[1]) > 0:  # 没有自定义形状的
                corners = pad_copper(self.board, replace(p, custom=()), layer, 1.0).exterior.coords[:-1]
                shapes[layer].append(Region(-1, layer, p.net, None, None, False, 0, tuple(Vertex(round(x), round(y)) for x, y in corners)))
        items = [item for regions in shapes.values() for r in regions for item in self.region_items(r, frame)]
        for w in self.masks.windows_of(p):
            for r in shapes.get(TOP_LAYER if w.layer in (35, 37) else BOTTOM_LAYER, []):
                items += [item for q in grown(r, w.expansion) for item in self.region_items(replace(q, layer=w.layer, net=None), frame)]
        return items

    def _undrilled(self, p: Pad) -> list[Item]:
        """各层都有、却没有孔的焊盘，在顶层以外各层上的铜皮和开窗。写成没有孔的通孔焊盘，客户端会输出直径 0.001 mm 的钻孔。"""
        from .artwork import pad_copper, window_shape

        self.note(CHANGED, "各层都有、却没有孔的焊盘写成顶层的贴片焊盘，其余各层上的写成铜皮", at=[("pads", p.index)])
        frame = Frame(self.layers)
        items = [item for l in self.board.layers if not l.plane and l.id != TOP_LAYER and l.id not in p.hidden
                 for item in self.shape_items(pad_copper(self.board, p, l.id, 1.0), frame, self.layers(l.id), self.net(p.net))]
        return items + [item for w in self.masks.windows_of(p) if w.layer in (36, 38) for item in self.shape_items(window_shape(self.board, w, 1.0), frame, self.layers(w.layer))]

    def opening_items(self, kind: str, p, frame: Frame) -> list[Item]:
        """给铜皮单独设置的开窗，写成阻焊层、锡膏层上的图元，与铜皮放在一起。"""
        items = []
        for layer, e in self.masks.on_copper(kind, p):
            plain = {"layer": layer, "net": None} | ({} if kind == "fills" else {"polygon": None})
            items += [item for shape in grown(p, e) for item in dict(self.shapes)[kind](replace(shape, **plain), frame)]
        return items

    def plane_void(self, path: list, layer: int | None) -> list[Item]:
        """内电层是负片，画在上面的填充、区域表示去掉铜。LAYER_FILL 的铜皮里已经减掉，另写成禁止内电层的区域，客户端重建时才不会填回去。"""
        if layer is None:
            return []
        self.note(CHANGED, "内电层上画的挖空写成禁止内电层的区域")
        return [_keepout(path, layer, ["PLANE"])]

    def split_line(self, p, frame: Frame) -> bool:
        """内电层上的线和圆弧（分割线、边框线）写成 POLY，其余情形不写。

        铜皮已经由 LAYER_FILL 给出，这些线是留给以后编辑用的：客户端重建内电层时按它们分区。
        没有分割线，C3 电源层的 8 个网络会被并成一个；没有边框线，铜会铺到离板边 10 mil 处。
        """
        return frame.placement is None and p.width > 0

    # ---- 各类图元 ----

    def track_items(self, t, frame: Frame) -> list[Item]:
        if is_plane(t.layer) and not self.split_line(t, frame):
            return []
        x1, y1 = frame.xy(t.x1, t.y1)
        x2, y2 = frame.xy(t.x2, t.y2)
        w = mil(t.width)
        if t.keepout or t.layer == KEEPOUT:
            return self._keepout_line(t, frame, x1, y1, x2, y2, w)
        layer = frame.layer(t.layer)
        if layer is None:
            self.note(PENDING, f"Altium 第 {t.layer} 层没有对应的层，走线未写出")
            return []
        if w <= 0:
            self.note(PENDING, "线宽为 0 的走线未写出")
            return []
        if math.hypot(x2 - x1, y2 - y1) < MIN_LINE:
            if self._covered(t):
                self.note(CHANGED, "零长度走线没有写出：同一网络的走线或过孔把它整个盖住了，铜皮不变")
                return []
            self.note(CHANGED, "零长度走线写成圆形填充")
            return [_dot((x1 + x2) / 2, (y1 + y2) / 2, w, layer, self.net(t.net))]
        return [_line(x1, y1, x2, y2, w, layer, self.net(t.net), _is_track(frame, layer))]

    def _covered(self, t) -> bool:
        """零长度走线是不是整个在同一网络、同一层的别的走线、圆弧或过孔里面。

        多半是布线时留在拐角上的点。写成填充没有必要，客户端还会按填充的间距去查，多报违规（C3）。
        """
        if t.net is None or t.component is not None:
            return False
        if self._strokes is None:
            self._strokes = defaultdict(list)
            for o in (*self.board.tracks, *self.board.arcs):
                if o.net is not None and not o.keepout and (isinstance(o, Arc) or math.hypot(o.x2 - o.x1, o.y2 - o.y1) >= MIN_LINE * UNITS_PER_MIL):
                    self._strokes[o.layer, o.net].append(o)
        x, y, slack = (t.x1 + t.x2) / 2, (t.y1 + t.y2) / 2, MIN_LINE / 2 * UNITS_PER_MIL  # 接头处常差一两个最小单位
        reach = lambda width: (width - t.width) / 2 + slack
        return any(_off(o, x, y) <= reach(o.width) for o in self._strokes[t.layer, t.net]) or any(
            v.net == t.net and v.passes(t.layer) and t.layer not in v.hidden and math.hypot(v.x - x, v.y - y) <= reach(v.on_layer(t.layer)) for v in self.board.vias)

    def _forbid(self, kind: str, obj, rings: list[list[tuple]], layer: int) -> list[Item]:
        """禁止布线的图元写成禁止区域，原来禁什么就禁什么。铺铜要离它一段距离的，禁止铺铜的范围另写一个大一圈的，见 PourGaps。"""
        from shapely import make_valid
        from shapely.geometry import Polygon as Shape

        from .shapes import polygons_in

        types = [name for bit, names in ((FORBID_TRACKS, ("TRACK",)), (FORBID_VIAS, ("VIA",)), (FORBID_COPPER, ("FILL", "COPPER"))) if obj.forbids & bit for name in names]
        if not types:
            self.note(PENDING, "只禁止放焊盘的禁止布线区没有写出，嘉立创EDA 没有对应的")
            return []
        if "COPPER" in types and self.gaps.only_own(kind, obj):
            self.note(CHANGED, "带着网络的禁止布线区，旁边的铺铜都是同一个网络的，在 Altium 里不用躲它，没有写成禁止铺铜")
            types = [t for t in types if t not in ("FILL", "COPPER")]
            if not types:
                return []
        gap = self.gaps(kind, obj) if "COPPER" in types else 0.0
        if gap <= SLIM:
            return [_keepout([_ring_tokens(ring)], layer, types) for ring in rings]
        types.remove("COPPER")
        wide = [part for ring in rings for part in polygons_in(make_valid(Shape(_smooth(ring))).buffer(gap, quad_segs=8))]  # 折线太粗的话，弯的内侧会多占一点，压到铜皮上（加测 X70）
        return [_keepout([_ring_tokens(ring)], layer, types) for ring in rings if types] + [_keepout([_ring_tokens(_slit(part))], layer, ["COPPER"]) for part in wide]

    def _keepout_line(self, t, frame, x1, y1, x2, y2, w) -> list[Item]:
        layer = E_MULTI if t.layer == KEEPOUT else frame.layer(t.layer)
        if layer is None or w <= 0:
            self.note(PENDING, "禁止布线线条未写出（层或线宽无法对应）")
            return []
        self.note(CHANGED, "禁止布线线条写成禁止区域")
        ring = _disc((x1 + x2) / 2, (y1 + y2) / 2, _slim(w / 2)) if math.hypot(x2 - x1, y2 - y1) < MIN_LINE else _capsule(x1, y1, x2, y2, _slim(w / 2))
        return self._forbid("tracks", t, [ring], layer)

    def arc_items(self, a, frame: Frame) -> list[Item]:
        if is_plane(a.layer) and not self.split_line(a, frame):
            return []
        sweep = (a.end_angle - a.start_angle) % 360 or 360.0
        r = mil(a.radius)
        cx, cy = mil(a.cx), mil(a.cy)
        w = mil(a.width)

        def at(angle):  # 板上 mil 坐标
            return cx + r * math.cos(math.radians(angle)), cy + r * math.sin(math.radians(angle))

        def tf(x, y):  # 板上 mil → 本坐标系
            return frame.placement.local(x, y) if frame.placement else (x, y)

        if a.keepout or a.layer == KEEPOUT:
            layer, half = E_MULTI if a.layer == KEEPOUT else frame.layer(a.layer), _slim(w / 2)
            # 整圈的拆成两个半圈：起点终点重合的圆弧，客户端算不出圆心，那个禁止区就成了空的，重灌时铜会灌进去（加测 X3 的安装孔）
            spans = [(a.start_angle, sweep)] if sweep <= FULL_SWEEP else [(a.start_angle, sweep / 2), (a.start_angle + sweep / 2, sweep / 2)]
            bands = [_arc_band(cx, cy, r, start, part, half) for start, part in spans] if layer is not None else [None]
            if layer is not None and sweep > FULL_SWEEP and r - half <= 0:  # 线粗得把圆心也盖住了
                bands = [_disc(cx, cy, r + half)]
            if None in bands:
                self.note(PENDING, "禁止布线圆弧未写出（层或尺寸无法对应）")
                return []
            self.note(CHANGED, "禁止布线圆弧写成禁止区域")
            rings = [_oriented([(*tf(x, y), frame.sweep(s), *tf(ccx, ccy)) for x, y, s, ccx, ccy in band], clockwise=True) for band in bands]
            return self._forbid("arcs", a, rings, layer)
        layer = frame.layer(a.layer)
        if layer is None:
            self.note(PENDING, f"Altium 第 {a.layer} 层没有对应的层，圆弧未写出")
            return []
        if w <= 0:
            self.note(PENDING, "线宽为 0 的圆弧未写出")
            return []
        net = self.net(a.net)
        start, end = at(a.start_angle), at(a.start_angle + sweep)
        if sweep < MIN_SWEEP or r <= 0:
            (x1, y1), (x2, y2) = tf(*start), tf(*end)
            if math.hypot(x2 - x1, y2 - y1) < MIN_LINE:
                self.note(CHANGED, "极小圆弧写成圆形填充")
                return [_dot((x1 + x2) / 2, (y1 + y2) / 2, w, layer, net)]
            self.note(CHANGED, f"扫过角小于 {MIN_SWEEP}° 的圆弧写成直线")
            return [_line(x1, y1, x2, y2, w, layer, net, _is_track(frame, layer))]
        pieces = [(a.start_angle, sweep)]
        if sweep > FULL_SWEEP:
            self.note(CHANGED, "整圆拆成两段半圆弧")
            pieces = [(a.start_angle, sweep / 2), (a.start_angle + sweep / 2, sweep / 2)]
        items = []
        for a0, s in pieces:
            (x1, y1), (x2, y2) = tf(*at(a0)), tf(*at(a0 + s))
            s = frame.sweep(s)
            if s < 0:  # 统一写成逆时针，底层器件镜像后的圆弧也一样
                x1, y1, x2, y2, s = x2, y2, x1, y1, -s
            if not _is_track(frame, layer):
                items.append(_poly([num(x1), num(y1), "ARC", num(s, 6), num(x2), num(y2)], w, layer, net))
                continue
            items.append(Item("ARC", {
                "groupId": 0, "layerId": layer, "netName": "",
                "startX": num(x1), "startY": num(y1), "endX": num(x2), "endY": num(y2),
                "angle": num(s, 6), "width": num(w), "arcType": "DOT",
            }, net))
        return items

    def fill_items(self, f, frame: Frame) -> list[Item]:
        cx, cy = (f.x1 + f.x2) / 2, (f.y1 + f.y2) / 2
        a = math.radians(f.rotation)
        corners = []
        for x, y in ((f.x1, f.y1), (f.x2, f.y1), (f.x2, f.y2), (f.x1, f.y2)):
            bx = cx + (x - cx) * math.cos(a) - (y - cy) * math.sin(a)
            by = cy + (x - cx) * math.sin(a) + (y - cy) * math.cos(a)
            corners.append((*frame.xy(bx, by), 0.0, 0.0, 0.0))
        ring = _ring_tokens(_oriented(corners, clockwise=True))
        if is_plane(f.layer):
            return self.plane_void([ring], frame.layer(f.layer))
        if f.keepout or f.layer == KEEPOUT:
            layer = E_MULTI if f.layer == KEEPOUT else frame.layer(f.layer)
            if layer is None:
                self.note(PENDING, "禁止布线填充未写出（层无法对应）")
                return []
            self.note(CHANGED, "禁止布线填充写成禁止区域")
            return self._forbid("fills", f, [_inset(_oriented(corners, clockwise=True))], layer)
        layer = frame.layer(f.layer)
        if layer is None:
            self.note(PENDING, f"Altium 第 {f.layer} 层没有对应的层，填充未写出")
            return []
        return [_fill([ring], layer, self.net(f.net))]

    def region_items(self, r, frame: Frame) -> list[Item]:
        from .shapes import islands, reaches_out

        if r.kind == 1 and encloses(r.outline) and not is_plane(r.layer) and (layer := E_MULTI if r.layer == MULTI_LAYER else frame.layer(r.layer)):
            self.note(CHANGED, "铺铜挖空写成禁止铺铜的区域")
            return [_keepout([_ring_tokens(_inset(_oriented(_outline_ring(r.outline, frame), clockwise=True)))], layer, ["COPPER"])]
        if r.kind != 0:
            self.note(CHANGED, f"KIND={r.kind} 的区域（铺铜挖空等）未写出：灌好的铜皮已经避开了它")
            return []
        if encloses(r.outline) and (apart := islands(r)):
            self.note(CHANGED, "写成“孔”、却画在外轮廓外面的小块，Altium 画成实心的，拆出来单独写")
            return [item for part in apart for item in self.region_items(part, frame)]
        outer = _outline_ring(r.outline, frame) if encloses(r.outline) else []
        if outer and r.pad is None and (parts := self._untangled(r)) is not None:  # 要先拆再看面积：交叉成 8 字的，两半的有向面积正好抵消（盲测 B12）
            self.note(CHANGED, "有孔伸到外轮廓外面的铜皮，照挖掉以后剩下的几块写" if reaches_out(r) else "轮廓自己碰到自己的铜皮，拆成规整的几块再写")
            return [item for part in parts for item in self.region_items(part, frame)]
        if len(outer) < 2 or abs(_signed_area(_flat(outer))) < MIN_AREA:
            self.note(CHANGED, "没有面积的铜皮（顶点都在一条线上）未写出")
            return []
        holes = [[frame.xy(x, y) for x, y in hole] for hole in r.holes]
        if r.polygon in self.pours and not (r.cutout or r.keepout):
            self.pours[r.polygon].append([_oriented(outer, clockwise=True)] + [_oriented([(x, y, 0.0, 0.0, 0.0) for x, y in hole], clockwise=False) for hole in holes])
            return []
        try:
            ring = keyhole(outer, holes) if holes else _oriented(outer, clockwise=True)
        except ValueError:
            self.note(LOST, "孔落在外轮廓之外的区域未写出", at=[("regions", r.index)])
            return []
        if holes:
            self.note(CHANGED, "带孔的铜皮用零宽的缝把孔并进外轮廓")
        path = [_ring_tokens(ring)]
        if is_plane(r.layer):
            return self.plane_void(path, frame.layer(r.layer))
        if r.cutout:
            return [_fill(path, E_MULTI)]  # 画在多层上的填充，客户端当成槽孔，把这一块板子挖掉
        if r.keepout or r.layer == KEEPOUT:
            layer = E_MULTI if r.layer == KEEPOUT else frame.layer(r.layer)
            if layer is None:
                self.note(PENDING, "禁止布线区域未写出（层无法对应）")
                return []
            self.note(CHANGED, "禁止布线区域写成禁止区域")
            from shapely.geometry import Polygon as Shape

            return self._forbid("regions", r, [_slit(Shape(_flat(outer), holes)) if holes else _inset(ring)], layer)
        layer = frame.layer(r.layer)
        if layer is None:
            self.note(PENDING, f"Altium 第 {r.layer} 层没有对应的层，区域未写出")
            return []
        if r.polygon is not None:
            self.note(CHANGED, "铺铜灌出的铜皮写成填充（保真模式）")
        return [_fill(path, layer, self.net(self.board.region_net(r)))]

    def _untangled(self, r) -> list | None:
        """轮廓自相交、自己碰到自己，或者有孔伸到外面的区域，拆成规整的几块；本来就规整的返回 None。客户端填充这种轮廓时，会把中间的空洞也填上。"""
        from shapely.geometry import Polygon

        from .shapes import copper_shape, polygons_in, reaches_out

        regular = Polygon(flatten(r.outline)).is_valid
        if regular and not reaches_out(r):
            return None
        fixed = copper_shape("regions", replace(r, kind=0))
        corners = lambda ring: [(round(x), round(y)) for x, y in ring.coords[:-1]]
        parts = [replace(r, outline=tuple(Vertex(x, y) for x, y in corners(p.exterior)), holes=tuple(tuple(corners(h)) for h in p.interiors))
                 for p in polygons_in(fixed) if p.area > MIN_AREA * UNITS_PER_MIL**2]
        done = [p for p in parts if Polygon(flatten(p.outline)).is_valid]  # 取整以后又碰到自己的，照原样写，免得没完没了
        return done if done or regular and not parts else None  # 孔把整个轮廓围住的，什么都不剩

    def via_items(self, v, frame: Frame) -> list[Item]:
        """没有孔的过孔，例如拿过孔画的定位点，写成各层上的圆形铜皮和开窗。写成过孔的话，客户端会输出直径 0.001 mm 的钻孔（盲测候补 2）。"""
        x, y = frame.xy(v.x, v.y)
        layers, windows = [l.id for l in self.board.layers if not l.plane and l.id not in v.hidden and v.passes(l.id)], self.masks.windows_of(v)
        dot = lambda k: _dot(x, y, mil(v.on_layer(k)), frame.layer(k), self.net(v.net))
        opening = lambda w: _dot(x, y, mil(w.width), frame.layer(w.layer))
        if v.hole <= 0:
            self.note(CHANGED, "没有孔的过孔写成了各层上的圆形铜皮", at=[("vias", v.index)])
            return [dot(k) for k in layers] + [opening(w) for w in windows]
        if not v.stack:
            return [self.via_item(v, frame)]
        self.note(CHANGED, "各层大小不同的过孔按最小的写，大出来的铜皮和开窗写成了填充", at=[("vias", v.index)])
        small, mask = min(map(v.on_layer, layers), default=v.diameter), v.mask
        if small < v.hole:  # 直径写着 0 的那一面没有焊环。写成与孔一样大，会被钻掉；开窗照原来的大小
            self.note(ASSUMED, "过孔在顶面或底面上的直径比孔还小，按那一面没有焊环处理", at=[("vias", v.index)])
            widths, small = {w.layer: w.width for w in windows}, v.hole
            mask = MaskSetting(tuple(round((widths.get(layer, -small) - small) / 2) for layer in (37, 38)), True)
        wide = [w for w in windows if v.on_layer(TOP_LAYER if w.layer == 37 else BOTTOM_LAYER) > small]
        return [self.via_item(replace(v, diameter=small, stack=(), mask=mask), frame), *(dot(k) for k in layers if v.on_layer(k) > small), *map(opening, wide)]

    def via_item(self, v, frame: Frame) -> Item:
        x, y = frame.xy(v.x, v.y)
        planes = [frame.layer(l.id) for l in self.board.layers if l.plane and v.passes(l.id)]
        if not v.layers and {v.layer_start, v.layer_end} != {self.board.layers[0].id, self.board.layers[-1].id}:
            self.note(LOST, "起止层不在叠层里的过孔写成了通孔", at=[("vias", v.index)])
        return Item("VIA", {
            "groupId": 0, "netName": "", "ruleName": self.span_name(v.layers) if v.layers else "", "centerX": num(x), "centerY": num(y),
            "holeDiameter": num(mil(v.hole)), "viaDiameter": num(mil(v.diameter)), "viaType": "BLIND" if v.layers else "NORMAL",
            **_expansions(self.masks.opening(v), frame, pad=False),
            "unusedInnerLayers": sorted([*planes, *_hidden_layers(v, frame)]),  # Altium 的内电层上没有焊环。过孔隐藏后重建照样接得上，与焊盘不同
        }, self.net(v.net))

    def span_name(self, layers: tuple[int, ...]) -> str:
        """盲孔、埋孔的名字，写明从第几层到第几层，例如 L1-L2。过孔的 ruleName 指向规则里同名的那一项，见 _via_rule()。"""
        ids = [l.id for l in self.board.layers]
        return f"L{ids.index(layers[0]) + 1}-L{ids.index(layers[-1]) + 1}"

    def text_body(self, t, frame: Frame, text: str) -> dict | None:
        layer = frame.layer(t.layer)
        if layer is None:
            self.note(PENDING, f"Altium 第 {t.layer} 层没有对应的层，文字未写出")
            return None
        if t.font_type == 2:
            self.note(LOST, "条形码写成了普通文字", at=[("texts", t.index)])
        elif t.font_type != 0:
            self.note(PENDING, "TrueType 文字改用默认笔画字体")
        if t.inverted:
            self.note(PENDING, "反白的标签写成了普通文字", at=[("texts", t.index)])
        size, stroke, *offsets = eprj3.text_size(t)
        origin, along, rise = eprj3.text_anchor(t, size, stroke, *offsets)
        size = max(size, 1)  # 字高是 0 的文字在 Altium 里看不见（X80 有两条）。格式要求至少是 1，客户端 4.1.148 起会查；1 mil 高照样看不见
        a = math.radians(t.rotation)
        # Altium 的镜像文字先左右翻转再旋转：从锚点出发的书写方向反过来，朝上的方向不变
        run, up = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
        rx, ry = frame.vector(*(run if not t.mirrored else (-run[0], -run[1])))
        ux, uy = frame.vector(*up)
        x, y = frame.xy(t.x, t.y)
        mirrored = rx * uy - ry * ux < 0  # 在本坐标系里看是不是反字
        return {
            "layerId": layer, "x": num(x + along * rx + rise * ux), "y": num(y + along * ry + rise * uy), "fontFamily": "default",
            "fontSize": num(size), "strokeWidth": num(stroke), "bold": 0, "italic": 0,
            "origin": origin, "angle": num(round(math.degrees(math.atan2(ry, -rx if mirrored else rx)), 6) % 360, 6),
            # 底面各层的文字客户端自己会镜像，mirror 是在这之上再翻一次
            "reverse": False, "expansion": 0, "mirror": mirrored != (layer in _BOTTOM_LAYERS),
        }

    def text_items(self, t, frame: Frame, text: str) -> list[Item]:
        """文字写成 STRING。铜层上的 TrueType 文字等照字形画成填充，见 fonts.drawn_shape()。"""
        shape = drawn_shape(self.board, t)
        if is_plane(t.layer):  # 内电层是负片，字是铜皮上的镂空。画得出来的，算铜皮时已经减掉
            if text.strip() and shape is None:
                self.note(CHANGED, "内电层上的文字未写出：原来是在铜皮上镂空的字，不影响连接", at=[("texts", t.index)])
            return []
        layer = frame.layer(t.layer)
        if shape is not None and layer is not None:
            self.note(CHANGED, "铜层、开窗层上的 TrueType 文字、反白的标签和图标字体的图案，照原来的字形写成填充：样子不变，但不能再当文字改", at=[("texts", t.index)])
            return self.shape_items(shape, frame, layer)
        body = self.text_body(t, frame, text) if text.strip() else None  # 空的文字客户端不收
        if body is None:
            return []
        layer = body.pop("layerId")
        return [Item("STRING", {"groupId": 0, "layerId": layer, "x": body.pop("x"), "y": body.pop("y"), "text": wrapped(self.board, replace(t, text=text)), **body})]

    def shape_items(self, shape, frame: Frame, layer: int, net: str = "") -> list[Item]:
        """任意形状写成填充，一块一个。shape 是板上的坐标，单位与 IR 相同。"""
        items = []
        for part in _pieces(shape):
            outer, *holes = [[frame.xy(x, y) for x, y in ring.coords[:-1]] for ring in (part.exterior, *part.interiors)]
            outer = _oriented([(x, y, 0.0, 0.0, 0.0) for x, y in outer], clockwise=True)
            items.append(_fill([_ring_tokens(keyhole(outer, holes) if holes else outer)], layer, net))
        return items


# ---------------------------------------------------------------- 封装与器件


@dataclass
class FootprintDoc:
    uuid: str
    title: str
    doc: Document
    attr_footprint: str  # 封装文档里 Footprint、Designator 两个属性的局部编号，器件属性沿用
    attr_designator: str
    items: list = field(default_factory=list)  # 写进封装的图元（第一个实例的），用来比对后来的实例
    count: int = 0


@dataclass
class _Instance:
    comp: Component
    items: list[Item]
    footprint: FootprintDoc | None = None


@dataclass
class Conversion:
    """转换结果：工程文件（相对路径 → 文本）、记录计数和说明。"""

    name: str
    pcb_title: str
    files: dict[str, str]
    documents: list[Document]
    counts: Counter
    notes: Notes
    footprints: int
    devices: int
    shared_footprints: dict[str, int] = field(default_factory=dict)  # 同名但几何或内电层接法不同的封装：名称 → 种数

    def write(self, out_dir: str | Path) -> Path:
        root = Path(out_dir) / self.name
        for rel, text in self.files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="")
        return root


def _netted_copper(board: Board, kind: str, p) -> bool:
    """器件里除焊盘以外、带网络的铜：散热焊盘下的过孔、加大焊盘的铜皮等。画在内层上的也算：封装里没有内层。"""
    if kind == "vias":
        return p.net is not None
    if kind in ("tracks", "arcs", "fills", "regions") and is_copper(p.layer) and not p.keepout:
        return p.layer not in (TOP_LAYER, BOTTOM_LAYER) or (board.region_net(p) if kind == "regions" else p.net) is not None
    return False


def project_name(stem: str) -> str:
    """工程名：只用小写字母、数字和连字符（与客户端 createProject 的要求一致）。"""
    name = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
    return name or "portproof"


def _file_title(stem: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", stem).strip() or "PCB1"


def _designator_prefix(designator: str) -> str:
    match = re.match(r"[A-Za-z_]+", designator)
    return (match.group(0) if match else "U") + "?"


def convert(
    board: Board,
    *,
    name: str | None = None,
    template: str | None = None,
    ms: int | None = None,
    schematic: Design | None = None,
) -> Conversion:
    """把一块板转换成 .eprj3 工程。template 是客户端新建空工程里 PCB 文件（.epcb2）的文本，
    用它的层、规则、画布等模板记录；不给时用内置的最小模板（只有层和画布）。给了 schematic 的，原理图写进同一个工程，和 PCB 共用器件。"""
    stem = Path(board.path).stem if board.path else "board"
    name = name or project_name(stem)
    pcb_title = _file_title(stem)
    ms = ms if ms is not None else int(datetime.now().timestamp() * 1000)
    ids = IdMaker(name)
    conv = Converter(board, ids)
    client = ids.hex16("client")
    owner = ids.hex32("owner")
    pcb_uuid, board_uuid = ids.hex16("pcb"), ids.hex16("board")

    owned: dict[int, dict[str, list]] = {c.index: {"pads": [], "tracks": [], "arcs": [], "fills": [], "regions": [], "vias": [], "texts": []} for c in board.components}
    free: dict[str, list] = {"pads": [], "tracks": [], "arcs": [], "fills": [], "regions": [], "vias": [], "texts": []}
    for kind in free:
        for p in getattr(board, kind):
            if getattr(p, "pad", None) is not None or getattr(p, "layer", None) == NO_LAYER:
                continue  # 自定义形状焊盘的铜皮，随焊盘一起写；搁置的铺铜不写
            comp = getattr(p, "component", None)
            if comp is None or comp not in owned or kind == "pads" and p.buried or kind == "vias" and (p.hole <= 0 or p.stack or p.layers):  # 封装里没有内层
                free[kind].append(p)
            elif _netted_copper(board, kind, p):
                # 客户端 4.1.128 不认封装内图元的网络（FOOTPRINT_NET 没有效果），留在封装里会变成无网络的铜
                free[kind].append(p)
                conv.note(CHANGED, "属于器件、带网络的铜皮和过孔写成板上的图元，移动器件时不会跟着走")
            else:
                owned[comp][kind].append(p)

    # ---- 封装：每个器件的图元换算到封装坐标系，几何相同的共用一个封装文档
    instances: list[_Instance] = []
    texts_of: dict[int, dict[str, object]] = {}
    board_strings: list[tuple[int, Item]] = []  # 随实例变化的文字（.Designator 等），放在板上而不进封装
    for comp in board.components:
        frame = Frame(conv.layers, Placement.of(comp))
        prims = owned[comp.index]
        items: list[Item] = [item for p in prims["pads"] for item in conv.pad_items(p, frame)]
        for kind, fn in conv.shapes:
            for p in prims[kind]:
                items += fn(p, frame) + conv.opening_items(kind, p, frame)
        for v in prims["vias"]:
            items.append(conv.via_item(v, frame))
        shown: dict[str, object] = {}
        for t in prims["texts"]:
            if t.is_designator:
                shown.setdefault("designator", t)
            elif t.is_comment:
                shown.setdefault("comment", t)
        for t in prims["texts"]:
            if t.is_designator or t.is_comment:
                continue
            if t.text.strip().lower() in _SPECIAL_STRINGS:
                comment = shown.get("comment")
                value = comp.designator if t.text.strip().lower() == ".designator" else (comment.text if comment else "")
                conv.note(CHANGED, "封装里的 .Designator、.Comment 换成实际文字，作为板上文字写出")
                board_strings += [(t.index, item) for item in conv.text_items(replace(t, text=value, font_type=0), Frame(conv.layers), value)]
                continue
            items += conv.text_items(t, frame, t.text)
        texts_of[comp.index] = shown
        items.sort(key=Item.key)
        instances.append(_Instance(comp, items))

    variants: dict[str, list[FootprintDoc]] = {}
    footprints: list[FootprintDoc] = []
    for inst in sorted(instances, key=lambda i: natural_key(i.comp.designator)):
        group = variants.setdefault(inst.comp.footprint, [])
        fp = next((v for v in group if same_items(v.items, inst.items)), None)
        if fp is None:
            title = inst.comp.footprint if not group else f"{inst.comp.footprint}_{len(group) + 1}"
            fp = _footprint_doc(inst, title, ids, client, owner, ms)
            group.append(fp)
            footprints.append(fp)
        fp.count += 1
        inst.footprint = fp

    # ---- 原理图上对应的器件，和它的符号
    drawn, found, symbols, parameters = None, None, {}, {}
    if schematic is not None:
        from .schwriter import SchematicWriter

        found = schematic.match
        drawn = SchematicWriter(schematic, ids, client, owner, ms, conv.notes)
        for (page, index), comp in found.component.items():
            if comp not in symbols:
                part = next(p for p in schematic.schematic.pages[page].sheet.parts if p.index == index)
                symbols[comp], parameters[comp] = drawn.part_symbol(page, part), {key: value for key, value, _ in drawn.attributes(page, part)}

    # ---- 器件：库引用、封装、描述和符号都相同的器件共用一个 DEVICE 文档
    devices: dict[tuple[str, ...], tuple[str, str, Document]] = {}
    device_titles: Counter = Counter()
    for inst in sorted(instances, key=lambda i: natural_key(i.comp.designator)):
        symbol = symbols.get(inst.comp.index)
        key = _device_key(inst, symbol)
        if key in devices:
            continue
        device_titles[key[0]] += 1
        k = device_titles[key[0]]
        title = key[0] if k == 1 else f"{key[0]}_{k}"
        uuid = ids.hex16("device", *key)
        doc = new_document("DEVICE", uuid, client, ms)
        fp = inst.footprint
        doc.add("META", "META", {
            "title": title,
            "tags": [],
            "source": f"{ids.hex32('device-source', *key)}|{owner}",
            "images": [],
            "attributes": {
                "Designator": _designator_prefix(inst.comp.designator),
                "Footprint": fp.uuid,
                "FootprintName": json.dumps({"name": fp.title, "uuid": fp.uuid, "source": ""}, ensure_ascii=False, separators=(",", ":")),
                "Name": inst.comp.library_reference or fp.title,
                "Description": inst.comp.description,
                "Add into BOM": "yes",
                "Convert to PCB": "yes",
                **({"Symbol": symbol.uuid, "SymbolName": json.dumps({"name": symbol.title, "uuid": symbol.uuid, "source": ""}, ensure_ascii=False, separators=(",", ":"))} if symbol else {}),
            },
        })
        devices[key] = (uuid, title, doc)

    # ---- PCB 文档
    pcb = _pcb_preamble(board, conv.layers, pcb_uuid, board_uuid, pcb_title, client, ms, template)
    _mask_rules(pcb, conv.masks.default)
    _via_rule(pcb, conv)
    _design_rules(pcb, conv.rules, conv, ids)
    _stackup(pcb, board, conv)
    unsure = [p.index for p in board.pads if p.shape_top == "octagon" and p.size_top[0] == p.size_top[1] > 0]
    if unsure and OCTAGONS_CHANGED[0] < release(board.format_version) < OCTAGONS_CHANGED[1]:
        conv.note(ASSUMED, "长宽相等的八边形焊盘，这个版本的 Altium 四角切掉多少，没有样本核对过", len(unsure), at=[("pads", k) for k in unsure])
    if board.custom_mask_pads:
        conv.note(ASSUMED, "焊盘另存的自定义开窗形状没有采用（含义没有核对过）", len(board.custom_mask_pads), at=[("pads", k) for k in board.custom_mask_pads])
    for name_ in dict.fromkeys(n.name for n in board.nets):  # 个别文件里有同名的网络，客户端按名称认，只写一次
        pcb.add("NET", json.dumps(["NET", name_], ensure_ascii=False, separators=(",", ":")), {
            "netType": None, "specialColor": None, "retLine": True,
            "differentialName": None, "isPositiveNet": False, "equalLengthGroupName": None,
        } | conv.rules.nets.get(name_, {}))
    if encloses(board.outline):
        outline = _outline_ring(board.outline, Frame(conv.layers))
        pcb.add("POLY", ids.hex16("outline"), {
            "partitionId": "", "groupId": 0, "netName": "", "layerId": E_OUTLINE, "width": OUTLINE_WIDTH,
            "path": _ring_tokens(outline), "locked": False, "zIndex": -1, "polyType": "BOARD_OUTLINE",
        })
    else:
        conv.note(LOST, "没有板框，或者板框围不成一块，未写出")

    device_of, unique = {}, {}
    for k, inst in enumerate(sorted(instances, key=lambda i: i.comp.index), 1):
        device_of[inst.comp.index] = dev_uuid, dev_title, _ = devices[_device_key(inst, symbols.get(inst.comp.index))]
        unique[inst.comp.index] = f"gge{k}"
        # 器件的参数，与器件文档里相同的不用写。原理图和 PCB 上写得一样，客户端才认为两边一致
        usual = devices[_device_key(inst, symbols.get(inst.comp.index))][2].records[0].body["attributes"]
        own = parameters.get(inst.comp.index)
        extra = None if own is None else {key: value for key, value in own.items() if usual.get(key) != value}
        _component_block(pcb, inst, texts_of[inst.comp.index], unique[inst.comp.index], ids, conv, dev_uuid, dev_title, extra)

    board_frame = Frame(conv.layers)
    for p in free["pads"]:
        for j, item in enumerate(conv.pad_items(p, board_frame)):
            _add_item(pcb, ids, "pad", p.index, item, j)
    for p in board.pads:
        for j, item in enumerate(conv.pad_extras(p)):
            _add_item(pcb, ids, "pad-extra", p.index, item, j)
    for v in free["vias"]:
        for j, item in enumerate(conv.via_items(v, board_frame)):
            _add_item(pcb, ids, "via", v.index, item, j)
    for kind, fn in conv.shapes:
        for p in free[kind]:
            for j, item in enumerate(fn(p, board_frame) + conv.opening_items(kind, p, board_frame)):
                _add_item(pcb, ids, kind, p.index, item, j)
    for t in free["texts"]:
        for j, item in enumerate(conv.text_items(t, board_frame, t.text)):
            _add_item(pcb, ids, "text", t.index, item, j)
    for index, item in board_strings:
        _add_item(pcb, ids, "text", index, item)
    for layer, plane in conv.planes.items():
        _plane_fill(pcb, layer, plane, ids, conv)
    _pours(pcb, ids, conv)
    if panel := next((s.declared for s in board.storages if s.name.upper() == "EMBEDDEDBOARDS6" and s.declared), 0):
        conv.note(LOST, "拼板里嵌入的板子没有迁移，请直接转换单块板的 PcbDoc", panel)
    if board.lost_dimensions:
        conv.note(LOST, "画在丝印等层上的尺寸标注没有迁移（目前只会横平竖直的线性标注）", len(board.lost_dimensions))

    documents = [fp.doc for fp in footprints] + [d for _, _, d in devices.values()] + [pcb]
    counts = Counter()
    for doc in documents:
        counts.update(r.type for r in doc.records)
    sheets = drawn.write(pcb_title, board_uuid, device_of, unique, found.component, {fp.uuid: fp.doc for fp in footprints}) if drawn else None
    files = {
        f"{name}.eprj3": _index(name, pcb_title, pcb_uuid, board_uuid, owner, ms, sheets),
        f"pcb/{pcb_title}.epcb2": eprj3.dumps(documents),
        **(sheets.files if sheets else {}),
    }
    return Conversion(
        name=name,
        pcb_title=pcb_title,
        files=files,
        documents=documents,
        counts=counts,
        notes=conv.notes,
        footprints=len(footprints),
        devices=len(devices),
        shared_footprints={t: len(g) for t, g in variants.items() if len(g) > 1},
    )


def _stackup(pcb: Document, board: Board, conv: Converter) -> None:
    """层压结构：铜厚，层与层之间介质的材料、厚度和介电常数，两面的阻焊。客户端按它算板厚、阻抗和走线的延时。"""
    if not board.stackup:  # 没有设过的不写，客户端按自己的 1.6 mm 板厚算
        if board.stackup is False:
            conv.note(PENDING, "层压结构没有写出：PcbDoc 里没有写全铜厚和介质厚度")
        return
    pcb.records = [r for r in pcb.records if r.type != "LAYER_PHYS" and not (r.type == "LAYER" and r.body and r.body.get("layerType") == "SUBSTRATE")]
    rows: list[tuple[int, Dielectric | int | None]] = [(E_TOP_SILK, None), (E_TOP_PASTE, None), (E_TOP_SOLDER, board.solder_mask[0])]
    for k, layer in enumerate(board.layers):
        rows.append((conv.layers(layer.id), layer.copper_thickness))
        if layer.below is not None and layer is not board.layers[-1]:
            rows.append((E_SUBSTRATE + k, layer.below))
            pcb.add("LAYER", f'["LAYER",{E_SUBSTRATE + k}]', {"layerId": E_SUBSTRATE + k, "layerType": "SUBSTRATE", "layerName": f"Dielectric {k + 1}", "use": False, "show": False, "locked": False,
                                                              "activeColor": "#ffffff", "activateTransparency": 1, "inactiveColor": "#ffffff", "inactiveTransparency": 1})
    rows += [(E_BOT_SOLDER, board.solder_mask[1]), (E_BOT_PASTE, None), (E_BOT_SILK, None)]
    for z, (layer_id, what) in enumerate(rows, 1):
        material, thickness, permittivity = (what.material, what.thickness, what.permittivity) if isinstance(what, Dielectric) else ("", what or 0, 0)
        pcb.add("LAYER_PHYS", f'["LAYER_PHYS",{layer_id}]', {"material": material, "thickness": num(mil(thickness)), "permittivity": num(permittivity), "lossTangent": 0, "isKeepIsland": False, "zIndex": z})


def _mask_rules(pcb: Document, default: Opening | None) -> None:
    """把 Altium 对全部对象生效的开窗规则写成客户端的默认规则，替换模板里的同类规则。数值单位是 mil，与 unit 无关。"""
    if default is None:
        return
    top, bottom, paste = (CLOSED if e is None else num(mil(e)) for e in (*default.solder, default.paste))
    pcb.records = [r for r in pcb.records if r.type != "RULE" or json.loads(r.id)[1] not in ("SOLDER", "PASTE")]
    pcb.add("RULE", '["RULE","PASTE","pasteMaskExpansion"]', {"ruleState": "DEFAULT", "ruleContext": {
        "unit": "mil", "padTopExpan": paste, "padBotExpan": paste, "testPointTopExpan": CLOSED, "testPointBotExpan": CLOSED}})
    pcb.add("RULE", '["RULE","SOLDER","solderMaskExpansion"]', {"ruleState": "DEFAULT", "ruleContext": {
        "unit": "mil", "padTopExpan": top, "padBotExpan": bottom, "viaTopExpan": top, "viaBotExpan": bottom,
        "testPointTopExpan": top, "testPointBotExpan": bottom}})


def _design_rules(pcb: Document, rules: RuleSet, conv: Converter, ids: IdMaker) -> None:
    """间距、线宽等规则，以及哪些网络、网络类、差分对、区域用哪一条。模板里的同类规则换掉。"""
    dumps = lambda *key: json.dumps(key, ensure_ascii=False, separators=(",", ":"))
    kinds = {kind for kind, _, _, _ in rules.rules}
    pcb.records = [r for r in pcb.records if r.type != "RULE" or json.loads(r.id)[1] not in kinds]
    for kind, name, default, content in rules.rules:
        pcb.add("RULE", dumps("RULE", kind, name), {"ruleState": "DEFAULT" if default else "NORMAL", "ruleContext": content})
    for target, chosen in rules.selectors.items():  # 没有另外指定的写空对象。写成 null，4.1.128 不管，4.1.148 的 format validate 会报错
        copper, inner = ({kind: found[target]} if target in found else {} for kind, found in (("COPPER", rules.copper), ("PLANE", rules.inner)))
        pcb.add("RULE_SELECTOR", dumps("RULE_SELECTOR", target), {"ruleOrder": rules.order[target], "ruleKeyValue": chosen, "copperValue": copper, "innerPlaneValue": inner})
    frame = Frame(conv.layers)
    for area in rules.areas:
        layer = E_MULTI if area.layer is None else conv.layers(area.layer)
        region = ids.hex16("area", area.name, layer)
        pcb.add("REGION", region, {"groupId": 0, "layerId": layer, "width": FILL_STROKE, "prohibitType": [], "path": [_ring_tokens([(*frame.xy(x, y), 0.0, 0.0, 0.0) for x, y in area.corners])],
                                   "regionType": "CONSTRAINT", "name": area.name, "locked": False})
        pcb.add("RULE_SELECTOR", dumps("RULE_SELECTOR", ("REGION", region)), {"ruleOrder": 2, "ruleKeyValue": area.rules, "copperValue": {}, "innerPlaneValue": {}})


def _via_rule(pcb: Document, conv: Converter) -> None:
    """盲孔、埋孔的起止层写在规则里，过孔用名字引用它。"""
    kinds = dict.fromkeys(v.layers for v in conv.board.vias if v.layers and v.hole > 0)
    if not kinds:
        return
    pcb.records = [r for r in pcb.records if r.type != "RULE" or json.loads(r.id)[1] != "BLIND"]
    pcb.add("RULE", '["RULE","BLIND","blindVia"]', {"ruleState": "DEFAULT", "ruleContext": {"blinds": {"content": [
        {"name": conv.span_name(k), "staLayerId": conv.layers(k[0]), "endLayerId": conv.layers(k[-1]), "viaSizeRule": conv.rules.spans.get(k, "viaSize")} for k in kinds]}}})


def _plane_fill(pcb: Document, layer: int, plane: Plane, ids: IdMaker, conv: Converter) -> None:
    """内电层的铜皮：LAYER_FILL，每片铜一项。客户端打开和导出时原样使用，不会重算。"""
    fill = []
    isolated = sum(1 for p in plane.pieces if p.isolated)
    if isolated:
        conv.note(CHANGED, "内电层上的孤立铜皮，原设计如此（过孔阵列之间切出的碎块），客户端 DRC 会报未连接", isolated)
    for k, piece in enumerate(plane.pieces):
        fill.append({
            "partitionId": "", "groupId": 0, "netName": piece.net or "", "layerId": layer, "width": 0,
            "path": [eprj3.ring_path(ring.points, angle_scale=10) for ring in (piece.outline, *piece.holes)],
            "locked": False, "zIndex": -1, "isBridgingCopper": False, "networkList": [], "refs": None, "specialColor": None,
            "id": ids.hex16("plane", layer, k),
        })
    if fill:
        pcb.add("LAYER_FILL", f'["LAYER_FILL",{layer}]', {"fill": fill})


def _pour_order(board: Board) -> tuple[dict[int, int], int]:
    """铺铜 → 灌铜的次序，另外返回有几个改过。先灌的占着地方，后灌的绕开它。

    一般次序小的先灌（159 块板子上，铜皮说得出先后的 542 对里有 527 对）。其余的是设计者后来加的，只单独灌过那一个：照原来的次序全部重灌，
    它就会被大片的地盖掉，连着的焊盘也就断开了（盲测 B24，加测 X18）。灌好的铜皮说明了谁在先，按实际的先后排。
    """
    from shapely import union_all
    from shapely.geometry import Polygon as Shape
    from shapely.strtree import STRtree

    from .shapes import copper_shape

    copper: dict[int, list] = {}
    for r in board.regions:
        if r.polygon is not None and not (r.cutout or r.keepout) and (shape := copper_shape("regions", r)) is not None:
            copper.setdefault(r.polygon, []).append(shape)
    pours = sorted((q for q in board.polygons if q.index in copper and q.layer is not None and encloses(q.outline)), key=lambda q: (q.pour_index, q.index))
    frames = [Shape(flatten(q.outline)).buffer(0) for q in pours]
    poured = {q.index: union_all(copper[q.index]) for q in pours}
    before, moved = ([set() for _ in pours] for _ in range(2))  # 第几个 → 铜皮说明在它之前灌的；其中原来排在它后面的
    for a, b in STRtree(frames).query(frames, predicate="intersects").T.tolist() if pours else ():
        if a < b and pours[a].layer == pours[b].layer and pours[a].net != pours[b].net:
            shared = frames[a].intersection(frames[b])
            early, late = (poured[pours[k].index].intersection(shared).area for k in (a, b))
            if late > 0.2 * shared.area and early < 0.25 * late:
                before[a].add(b)
                moved[a].add(b)
            elif early > 0.2 * shared.area and late < 0.25 * early:  # 本来就对的，挪别的时候不能弄反
                before[b].add(a)
    if not any(moved):
        return {q.index: q.pour_index for q in pours}, 0
    # 从后往前排，每次取次序最大、又没有谁要排在它后面的。先后绕成圈的，没有哪种次序能全照顾到，先顾原来排反的
    held, held_back = (Counter(k for earlier in graph for k in earlier) for graph in (before, moved))
    order, rest = [], list(range(len(pours)))
    while rest:
        k = next((k for k in reversed(rest) if not held[k]), None)
        k = k if k is not None else next((k for k in reversed(rest) if not held_back[k]), rest[-1])
        rest.remove(k)
        order.append(k)
        held.subtract(before[k])
        held_back.subtract(moved[k])
    return {pours[k].index: n for n, k in enumerate(reversed(order))}, len(set().union(*moved))


def _pour_frame(q: Polygon, frame: Frame) -> list[tuple]:
    """铺铜的外框。中间有空洞的，Altium 用零宽的缝把空洞接到外圈上，客户端重灌时会把空洞灌满（加测 X79 多出 824 mm²），见 _slit()。"""
    from shapely.geometry import Polygon as Shape

    from .shapes import copper_shape, polygons_in

    ring = _oriented(_outline_ring(q.outline, frame), clockwise=True)
    if Shape(_flat(ring)).is_valid:
        return ring
    outline = [frame.xy(x, y) for x, y in flatten(q.outline)]
    whole = max(polygons_in(copper_shape("regions", Region(0, 1, None, None, None, False, 0, tuple(Vertex(x, y) for x, y in outline)))), key=lambda p: p.area, default=None)
    return _slit(whole) if whole is not None and any(Shape(h).area > 100 * MIN_AREA for h in whole.interiors) else ring


def _pours(pcb: Document, ids: IdMaker, conv: Converter) -> None:
    """铺铜：POUR 是外框和设置，POURED 是灌好的铜皮，坐标单位是 10 mil。客户端打开和导出时原样用 POURED，用户重灌时才按规则重新算。

    fineness（最小覆铜细度）对应 Altium 的“去掉细颈”，但只能写 0：不是 0 时，客户端导出会给灌好的铜皮描一圈边，铜就变样了。
    """
    frame, names = Frame(conv.layers), Counter()
    empty, (order, moved) = 0, _pour_order(conv.board)
    for q in conv.board.polygons:
        pieces = conv.pours.get(q.index)
        if not pieces:
            empty += pieces is not None
            continue
        names[q.name] += 1
        pour = ids.hex16("pour", q.index)
        pcb.add("POUR", pour, {
            "partitionId": "", "groupId": 0, "layerId": conv.layers(q.layer), "locked": False, "zIndex": -1, "netName": conv.net(q.net), "width": FILL_STROKE,
            "name": q.name if names[q.name] == 1 else f"{q.name}_{names[q.name] - 1}", "order": order.get(q.index, q.pour_index),
            "path": [_ring_tokens(_pour_frame(q, frame))],
            "pourType": {"pourType": "SOLID", "fineness": 0}, "keepIsland": q.settings.get("REMOVEDEAD") != "TRUE",
        })
        pcb.add("POURED", json.dumps(["POURED", pour], separators=(",", ":")), {"pourFill": [
            {"id": ids.hex16("poured", q.index, k), "fill": True, "strokeWidth": 0, "path": [ring_path([(x / 10, y / 10, num(s, 6) if s else 0) for x, y, s, _, _ in ring]) for ring in rings]}
            for k, rings in enumerate(pieces)]})
    if moved:
        conv.note(CHANGED, "铺铜的次序按实际的先后写：照原来的次序全部重灌，它们会被别的铺铜盖掉", moved)
    if empty:
        conv.note(PENDING, "没有灌出铜皮的铺铜没有写出", empty)
    if shelved := sum(q.shelved for q in conv.board.polygons):
        conv.note(PENDING, "搁置（Shelve）的铺铜没有写出：Altium 输出制造文件时也没有它们。要用的话，在 Altium 里恢复以后重新转，或者在嘉立创EDA 里重画", shelved)
    fixed = sum(1 for q in conv.board.polygons if q.index not in conv.pours and not q.shelved and (q.layer is None or not is_plane(q.layer)))
    if fixed:
        conv.note(PENDING, "网格状的铺铜，以及画在阻焊、丝印等层上的铺铜，照灌好的样子写，不能重新灌", fixed)


def _device_key(inst: _Instance, symbol=None) -> tuple[str, ...]:
    """描述也要算进去：C4 的 R8 与别的电阻库引用、封装都相同，描述不同。"""
    key = inst.comp.library_reference or inst.comp.footprint, inst.footprint.uuid, inst.comp.description
    return (*key, symbol.uuid) if symbol else key


def _add_item(doc: Document, ids: IdMaker, kind: str, index: int, item: Item, part: int = 0) -> None:
    body = {"partitionId": "", **item.body}
    if item.type in ("LINE", "ARC", "FILL", "PAD", "VIA", "POLY", "POUR"):
        body["netName"] = item.net
    body.setdefault("locked", False)
    if item.type != "VIA":
        body.setdefault("zIndex", -1)
    doc.add(item.type, ids.hex16(kind, index, part), body)


def _footprint_doc(inst: _Instance, title: str, ids: IdMaker, client: str, owner: str, ms: int) -> FootprintDoc:
    uuid = ids.hex16("footprint", title)
    doc = new_document("FOOTPRINT", uuid, client, ms)
    doc.add("META", "META", {
        "title": title,
        "description": inst.comp.footprint_description,
        "tags": [],
        "source": f"{ids.hex32('footprint-source', title)}|{owner}",
    })
    for layer_id, layer_type, layer_name, active, inactive in FOOTPRINT_LAYERS:
        doc.add("LAYER", f'["LAYER",{layer_id}]', {
            "layerType": layer_type, "layerName": layer_name, "use": True, "show": True, "locked": False,
            "activeColor": active, "activateTransparency": 1, "inactiveColor": inactive, "inactiveTransparency": 1,
        })
    doc.add("ACTIVE_LAYER", "ACTIVE_LAYER", {"layerId": 1})
    doc.add("CANVAS", "CANVAS", {
        "originX": 0, "originY": 0, "unit": "mm", "gridXSize": 10, "gridYSize": 10, "snapXSize": 0.5,
        "snapYSize": 0.5, "gridType": "NONE", "multiGridType": "NONE", "highlightValue": 0.5, "layerBrightness": "NORMAL",
    })
    for k, item in enumerate(inst.items, 1):
        body = dict(item.body)
        body["locked"] = False
        body["zIndex"] = k
        doc.add(item.type, f"e{k}", body)
    n = len(inst.items)
    attr_ids = (f"e{n + 1}", f"e{n + 2}")
    for local, (key, value) in zip(attr_ids, (("Footprint", title), ("Designator", _designator_prefix(inst.comp.designator)))):
        doc.add("ATTR", local, {
            "groupId": 0, "parentId": "", "layerId": E_TOP_SILK, "x": None, "y": None, "key": key, "value": value,
            "keyVisible": False, "valueVisible": False, "fontFamily": "default", "fontSize": 45, "strokeWidth": 6,
            "bold": 0, "italic": 0, "origin": "LEFT_BOTTOM", "angle": 0, "reverse": False, "expansion": 0,
            "mirror": False, "locked": False, "zIndex": int(local[1:]),
        })
    return FootprintDoc(uuid, title, doc, *attr_ids, items=inst.items)


def _attr(cid: str, local: str, key: str, value: str, z: int, text: dict | None, visible: bool) -> tuple[str, dict]:
    body = {
        "partitionId": "", "groupID": 0, "parentId": cid, "layerId": E_TOP_SILK, "x": None, "y": None,
        "key": key, "value": value, "keyVisible": False, "valueVisible": visible,
        "fontFamily": "default", "fontSize": 45, "strokeWidth": 6, "bold": 0, "italic": 0,
        "origin": "LEFT_BOTTOM", "angle": 0, "reverse": False, "expansion": 0, "mirror": False,
        "locked": False, "zIndex": z, "specialColor": None,
    }
    if text:
        body.update(text)
    return cid + local, body


def _component_block(pcb: Document, inst: _Instance, shown: dict, unique: str, ids: IdMaker, conv: Converter, dev_uuid: str, dev_title: str, parameters: dict[str, str] | None) -> None:
    """parameters：器件在原理图上的参数；原理图上没有这个器件的为 None。"""
    comp, fp = inst.comp, inst.footprint
    cid = ids.hex16("component", comp.index)
    place = Placement.of(comp)
    pad_ids = [f"e{j}" for j, item in enumerate(inst.items, 1) if item.type == "PAD"]
    pcb.add("COMPONENT", cid, {
        "partitionId": "", "groupId": 0, "layerId": E_BOTTOM if place.bottom else E_TOP,
        "x": num(place.x), "y": num(place.y), "angle": num(place.angle, 6),
        "attrs": {
            "Reuse Block": "", "Group ID": "", "Channel ID": "" if parameters is None else unique, "Unique ID": unique, **(parameters or {}),
            "DeviceName": json.dumps({"name": dev_title, "source": "", "uuid": dev_uuid}, ensure_ascii=False, separators=(",", ":")),
        },
        "locked": False, "zIndex": -1, "pinSwap": False,
        "pinSwapInfo": {cid + e: {"pinClass": "", "differentialPairClass": ""} for e in pad_ids},
        "footprintPrimitives": True,
    })
    board_frame = Frame(conv.layers)
    attrs = [_attr(cid, "e0", "Device", dev_uuid, -1, None, False), _attr(cid, fp.attr_footprint, "Footprint", fp.uuid, int(fp.attr_footprint[1:]), None, False)]
    designator = shown.get("designator")
    text = conv.text_body(designator, board_frame, comp.designator) if designator is not None else None
    visible = comp.name_on and text is not None and designator.text.strip() != ""  # 位号文字被清空的，Altium 不画（盲测 D14）
    attrs.append(_attr(cid, fp.attr_designator, "Designator", comp.designator, int(fp.attr_designator[1:]), text, visible))
    comment = shown.get("comment")
    if comment is not None and comp.comment_on:
        text = conv.text_body(comment, board_frame, comment.text)
        if text is not None:
            n = len(inst.items) + 3
            attrs.append(_attr(cid, f"e{n}", "Comment", comment.text, n, text, True))
            conv.note(CHANGED, "显示的注释文字写成器件属性 Comment")
    for attr_id, body in attrs:
        pcb.add("ATTR", attr_id, body)
    for j, item in enumerate(inst.items, 1):
        if item.type == "PAD" and (item.net or parameters is not None):  # 有原理图时，没有接线的焊盘也写一条空的，否则客户端说两边的网表不一致
            pcb.add("PAD_NET", json.dumps(["PAD_NET", cid, item.num, f"e{j}"], ensure_ascii=False, separators=(",", ":")), {
                "partitionId": "", "padNet": item.net or "", "padLen": None, "propagationDelay": None, "attrsMap": {},
            })


# ---------------------------------------------------------------- PCB 文档的模板记录与工程索引


def _inner_layer_body(layer_id: int, k: int, altium_layer) -> dict:
    color = _INNER_COLORS[k % len(_INNER_COLORS)]
    return {
        "layerId": layer_id, "layerType": "PLANE" if altium_layer.plane else "SIGNAL",
        "layerName": altium_layer.name or f"Inner{k + 1}", "use": True, "show": True, "locked": False,
        "activeColor": color, "activateTransparency": 1, "inactiveColor": color, "inactiveTransparency": 1,
    }


def _pcb_preamble(board: Board, layers: LayerMap, pcb_uuid: str, board_uuid: str, title: str, client: str, ms: int, template: str | None) -> Document:
    pcb = new_document("PCB", pcb_uuid, client, ms)
    meta = {"title": title, "parent": "", "source": "", "board": board_uuid, "zIndex": None}
    origin = {"originX": num(mil(board.origin[0])), "originY": num(mil(board.origin[1]))}
    inner = {layer_id: (k, l) for k, (layer_id, l) in enumerate(sorted(layers.inner.values(), key=lambda v: v[0]))}
    if template is not None:
        docs = [d for d in eprj3.loads(template) if d.doc_type == "PCB"]
        if not docs:
            raise eprj3.Eprj3Error("模板里没有 PCB 文档")
        pcb.records.append(eprj3.Record("META", "META", meta, 2))
        for r in docs[0].records:
            if r.type not in TEMPLATE_TYPES or r.body is None:
                continue
            body = dict(r.body)
            if r.type == "CANVAS":
                body.update(origin)
            if r.type == "LAYER":
                layer_id = body.get("layerId") or json.loads(r.id)[1]
                if layer_id in inner:
                    body = _inner_layer_body(layer_id, inner[layer_id][0], inner[layer_id][1])
            pcb.records.append(eprj3.Record(r.type, r.id, body, r.ticket))
        tickets = [r.ticket for r in pcb.records if r.ticket is not None]
        if len(set(tickets)) != len(tickets):  # 模板 ticket 与 META 的冲突时整体重编
            for t, r in enumerate(pcb.records, 2):
                r.ticket = t
        present = {r.id for r in pcb.records if r.type == "LAYER"}
        for layer_id, (k, l) in sorted(inner.items()):  # 模板里没有的内层补上
            if f'["LAYER",{layer_id}]' not in present:
                pcb.add("LAYER", f'["LAYER",{layer_id}]', _inner_layer_body(layer_id, k, l))
        return pcb
    pcb.add("META", "META", meta)
    pcb.add("CANVAS", "CANVAS", {
        **origin, "unit": "mil", "gridXSize": 5, "gridYSize": 5, "snapXSize": 5, "snapYSize": 5,
        "altSnapXSize": 1, "altSnapYSize": 1, "gridType": "GRID", "multiGridType": "NONE", "multiGridRatio": 5,
        "highlightValue": 0.5, "layerBrightness": "NORMAL",
    })
    for layer_id, layer_type, layer_name, active, inactive in sorted(FOOTPRINT_LAYERS + _EXTRA_PCB_LAYERS):
        pcb.add("LAYER", f'["LAYER",{layer_id}]', {
            "layerId": layer_id, "layerType": layer_type, "layerName": layer_name, "use": True, "show": True,
            "locked": False, "activeColor": active, "activateTransparency": 1, "inactiveColor": inactive,
            "inactiveTransparency": 1,
        })
    for layer_id, (k, l) in sorted(inner.items()):
        pcb.add("LAYER", f'["LAYER",{layer_id}]', _inner_layer_body(layer_id, k, l))
    pcb.add("ACTIVE_LAYER", "ACTIVE_LAYER", {"layerId": 1})
    return pcb


def _index(name: str, pcb_title: str, pcb_uuid: str, board_uuid: str, owner: str, ms: int, drawn=None) -> str:
    """drawn：原理图，见 schwriter.SchematicFiles。"""
    stamp = datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M:%S")
    index = {
        "name": name,
        "owner_uuid": owner,
        "creator_uuid": owner,
        "created_at": stamp,
        "updated_at": stamp,
        "modifier_uuid": owner,
        "content": "",
        "archive": False,
        "cbb_project": 0,
        "thumb": "",
        "ticket": 1,
        "g_ticket": 1,
        "boards": [],
        "block_symbol_attrs_groups": {},
        "default_sheet": "",
        "branch_uuid": "",
        "pcb_count": 0,
        "format": "folder",
        "config": {"defaultSheet": "", "settings": {}},
        "profile": {
            "boards": {board_uuid: {"uuid": board_uuid, "title": "Board1", "zIndex": 1}},
            "schematics": {drawn.uuid: {"uuid": drawn.uuid, "name": drawn.title, "board": board_uuid, "source": "", "version": str(ms), "updateTime": ms}} if drawn else {},
            "sheets": {uuid: {"uuid": uuid, "title": title, "schematic_uuid": drawn.uuid, "zIndex": k, "source": "", "version": str(ms), "updateTime": ms}
                       for k, (uuid, title) in enumerate(drawn.sheets if drawn else (), 1)},
            "pcbs": {pcb_uuid: {
                "uuid": pcb_uuid, "title": pcb_title, "board": board_uuid, "parent_uuid": "",
                "source": "", "version": str(ms), "updateTime": ms,
            }},
            "panels": {},
            "blockSymbols": {},
            "owner": {"uuid": owner},
            "simSchematics": {},
            "simulations": {},
        },
    }
    return json.dumps(index, ensure_ascii=False, indent=2)
