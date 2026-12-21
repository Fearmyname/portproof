"""把中间表示写成嘉立创EDA 专业版 .eprj3 文件夹工程（官方 CLI for AI 文档第 9 节，Workflow B）。

输出两个文件：

    <工程名>/<工程名>.eprj3       工程索引
    <工程名>/pcb/<PCB 名>.epcb2    依次是封装（FOOTPRINT）、器件（DEVICE）、PCB 三类文档

坐标单位是 mil，Y 轴向上，与 Altium 相同，不做翻转。默认是保真模式：铺铜写成 Altium 已经灌好的
铜皮（FILL），不写铺铜外框，铜皮与原厂完全一致；只写外框、由客户端重新灌铜的可编辑模式留到 W5。

封装从板上器件的实际图元反推：把属于器件的焊盘、走线、文字等换算到器件自己的坐标系，几何完全相同的
器件共用一个封装文档。底层器件按“先在封装坐标系里左右镜像、再旋转、再平移”的约定反推，
这一约定还没有用客户端核对（见 docs/eprj3-format.md 的待确认清单）。
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import eprj3
from .eprj3 import Document, IdMaker, new_document, num, ring_path
from .ir import (
    BOTTOM_LAYER,
    MULTI_LAYER,
    TOP_LAYER,
    UNITS_PER_MIL,
    Board,
    Component,
    Pad,
    Vertex,
    natural_key,
    signed_sweep,
)

# 嘉立创EDA 的层编号（ELayerCode）
E_TOP, E_BOTTOM = 1, 2
E_TOP_SILK, E_BOT_SILK = 3, 4
E_OUTLINE, E_MULTI, E_DOCUMENT, E_MECHANICAL = 11, 12, 13, 14
E_INNER1 = 15
E_DRILL_DRAWING = 56

# Altium 层编号 → 嘉立创EDA 层编号（固定部分）
_FIXED_LAYERS = {
    1: E_TOP, 32: E_BOTTOM,
    33: E_TOP_SILK, 34: E_BOT_SILK,
    35: 7, 36: 8,  # 锡膏
    37: 5, 38: 6,  # 阻焊
    55: E_DRILL_DRAWING, 73: E_DRILL_DRAWING,
    74: E_MULTI,
}
# 底层器件的封装按顶层定义，属于它的图元要换到对面那一层
_FLIP = {1: 32, 32: 1, 33: 34, 34: 33, 35: 36, 36: 35, 37: 38, 38: 37}
KEEPOUT = 56  # Altium 的 Keep-Out Layer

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
MIN_SWEEP = 0.1  # 小于它的圆弧写成直线：客户端丢弃 0.01° 以下的圆弧，0.1° 的弧与弦最多差 r·1.2e-7
FULL_SWEEP = 359.9  # 超过它的圆弧拆成两段：起点终点重合的圆弧客户端会丢弃
KEEPOUT_TYPES = ["TRACK", "VIA", "FILL", "COPPER"]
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
    """器件的放置：位置（mil）、旋转角（逆时针）、是否在底层。

    封装坐标 → 板上坐标：底层先 x 取反，再旋转 angle，再平移到 (x, y)。local() 是它的逆运算。
    """

    x: float
    y: float
    angle: float
    bottom: bool

    @classmethod
    def of(cls, comp: Component) -> "Placement":
        return cls(mil(comp.x), mil(comp.y), comp.rotation % 360, comp.layer == "BOTTOM")

    def local(self, x: float, y: float) -> tuple[float, float]:
        dx, dy = x - self.x, y - self.y
        a = math.radians(-self.angle)
        lx, ly = dx * math.cos(a) - dy * math.sin(a), dx * math.sin(a) + dy * math.cos(a)
        return (-lx, ly) if self.bottom else (lx, ly)

    def to_board(self, lx: float, ly: float) -> tuple[float, float]:
        if self.bottom:
            lx = -lx
        a = math.radians(self.angle)
        return self.x + lx * math.cos(a) - ly * math.sin(a), self.y + lx * math.sin(a) + ly * math.cos(a)

    def direction(self, angle: float) -> float:
        """板上的方向角 → 封装坐标系里的方向角。"""
        a = angle - self.angle
        return (180 - a) % 360 if self.bottom else a % 360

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
        sweep = signed_sweep(v, outline[(k + 1) % n])
        cx, cy = frame.xy(v.cx, v.cy) if sweep else (0.0, 0.0)
        ring.append((x, y, frame.sweep(sweep), cx, cy))
    return _split_full_arcs(_dedupe(ring))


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


def keyhole(outer: list[tuple], holes: list[list[tuple[float, float]]]) -> list[tuple]:
    """把带孔的区域连成一个环：从每个孔最右的点向 +x 引一条零宽的缝接到外轮廓上。

    客户端的 FILL 把路径里的多个子路径当成并列的独立多边形，不能表示孔，所以把孔并进外轮廓。
    外轮廓顺时针、孔逆时针（与客户端的约定相同）。孔按最右点从右到左处理，射线最先碰到的
    边（外轮廓或已并入的孔）一定可见，缝不会穿过别的边。
    """
    ring = _oriented(outer, clockwise=True)
    for hole in sorted(holes, key=lambda h: -max(p[0] for p in h)):
        pts = [(x, y, 0.0, 0.0, 0.0) for x, y in hole]
        pts = _oriented(_dedupe(pts), clockwise=False)
        if len(pts) < 3:
            continue
        m = max(range(len(pts)), key=lambda i: (pts[i][0], -pts[i][1]))
        mx, my = pts[m][:2]
        hits = list(_ray_hits(ring, mx, my))
        if not hits:
            raise ValueError("孔不在外轮廓内")
        _, k, (ix, iy), first = min(hits, key=lambda h: h[0])
        px, py, s, cx, cy = ring[k]
        rotated = pts[m:] + pts[:m]
        bridge = [(px, py, first, cx, cy), (ix, iy, 0.0, 0.0, 0.0)]
        bridge += rotated
        bridge += [(mx, my, 0.0, 0.0, 0.0), (ix, iy, s - first, cx, cy)]
        ring = ring[:k] + bridge + ring[k + 1 :]
        ring = _dedupe(ring)
    return ring


def _ring_tokens(ring: list[tuple]) -> list:
    """环的路径。从坐标最小的顶点起笔，同一形状无论原来从哪个顶点开始都写成同样的路径。"""
    start = min(range(len(ring)), key=lambda k: (round(ring[k][0], 3), round(ring[k][1], 3)))
    ring = ring[start:] + ring[:start]
    return ring_path([(x, y, num(s, 6) if s else 0) for x, y, s, _, _ in ring])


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


def _pad_def(shape: str, size: tuple[int, int], radius: int) -> dict:
    w, h = mil(size[0]), mil(size[1])
    if shape == "round":
        if size[0] == size[1]:
            return {"padType": "ELLIPSE", "width": num(w), "height": num(h)}
        return {"padType": "OVAL", "width": num(w), "height": num(h)}
    if shape == "rounded_rect":
        return {"padType": "RECT", "width": num(w), "height": num(h), "radius": num(mil(radius))}
    if shape == "octagon":
        c = min(w, h) / 4  # 倒角取短边的 1/4：沿用常见做法，尚未与 Gerber 的八边形光圈核对
        hw, hh = w / 2, h / 2
        corners = [(-hw + c, -hh), (hw - c, -hh), (hw, -hh + c), (hw, hh - c), (hw - c, hh), (-hw + c, hh), (-hw, hh - c), (-hw, -hh + c)]
        return {"padType": "POLYGON", "path": eprj3.polyline_path(corners + corners[:1])}
    return {"padType": "RECT", "width": num(w), "height": num(h), "radius": 0}


def _hole_def(pad: Pad) -> dict | None:
    if pad.hole <= 0:
        return None
    d = num(mil(pad.hole))
    if pad.hole_shape == "slot" and pad.slot_length > pad.hole:
        return {"holeType": "SLOT", "width": num(mil(pad.slot_length)), "height": d}
    if pad.hole_shape == "square":
        return {"holeType": "RECT", "width": d, "height": d}
    return {"holeType": "ROUND", "width": d, "height": d}


def pad_item(pad: Pad, frame: Frame, net: str) -> Item:
    """焊盘。默认形状取本坐标系顶层那一面；另一面形状不同时写进 specialPad。"""
    x, y = frame.xy(pad.x, pad.y)
    if pad.layer == MULTI_LAYER or pad.hole > 0:
        layer = E_MULTI
        top_side = frame.side(TOP_LAYER)  # 本坐标系的顶层对应 Altium 的哪一面
        default = _pad_def(*pad.on_side(top_side))
        other = _pad_def(*pad.on_side(_FLIP[top_side]))
        special = [] if other == default else [{"startLayer": E_BOTTOM, "endLayer": E_BOTTOM, "pad": other}]
    else:
        layer = E_TOP if frame.side(pad.layer) == TOP_LAYER else E_BOTTOM
        default = _pad_def(*pad.on_side(pad.layer))
        special = []
    angle = frame.direction(pad.rotation)
    if default.get("padType") != "POLYGON":
        angle %= 180  # 这几种形状转 180° 不变
    relative = 0.0
    if pad.hole_shape == "slot":
        relative = (-pad.slot_rotation if frame.flip else pad.slot_rotation) % 180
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
        "padOffsetX": 0,
        "padOffsetY": 0,
        "relativeAngle": num(relative, 6),
        "plated": pad.plated if pad.hole > 0 else True,
        "padType": "NORMAL",
        "topSolderExpansion": None,
        "bottomSolderExpansion": None,
        "topPasteExpansion": None,
        "bottomPasteExpansion": None,
        "connectMode": None,
        "spokeSpace": None,
        "spokeWidth": None,
        "spokeAngle": None,
        "unusedInnerLayers": [],
        "padLen": 0,
        "propagationDelay": 0,
        "attrsMap": {},
    }
    return Item("PAD", body, net, pad.name)


def _line(x1, y1, x2, y2, width, layer, net="") -> Item:
    """直线。两个端点按坐标排序：Altium 旋转器件时会调换走线的起点和终点，排序后同一封装的
    各个实例才能写成同样的记录。"""
    if (round(x2, 3), round(y2, 3)) < (round(x1, 3), round(y1, 3)):
        x1, y1, x2, y2 = x2, y2, x1, y1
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


def _dot(x, y, width, layer, net="") -> Item:
    """零长度的线：客户端会丢弃，改写成同样大小的圆形填充。"""
    return _fill([["CIRCLE", num(x), num(y), num(width / 2)]], layer, net)


def _keepout(path: list, layer: int) -> Item:
    return Item("REGION", {
        "groupId": 0, "layerId": layer, "width": FILL_STROKE, "prohibitType": list(KEEPOUT_TYPES),
        "path": path, "regionType": "PROHIBIT", "name": "",
    })


class Converter:
    """一次转换的状态：编号、层映射、计数和说明。"""

    def __init__(self, board: Board, ids: IdMaker) -> None:
        self.board = board
        self.ids = ids
        self.layers = LayerMap(board)
        self.notes: Counter = Counter()

    def net(self, index: int | None) -> str:
        return self.board.net_name(index) or ""

    def note(self, text: str, n: int = 1) -> None:
        self.notes[text] += n

    # ---- 各类图元 ----

    def track_items(self, t, frame: Frame) -> list[Item]:
        if t.plane_border:
            self.note("内电层分割线未写出（内电层留到 W5）")
            return []
        x1, y1 = frame.xy(t.x1, t.y1)
        x2, y2 = frame.xy(t.x2, t.y2)
        w = mil(t.width)
        if t.keepout or t.layer == KEEPOUT:
            return self._keepout_line(t.layer, frame, x1, y1, x2, y2, w)
        layer = frame.layer(t.layer)
        if layer is None:
            self.note(f"Altium 第 {t.layer} 层没有对应的层，走线未写出")
            return []
        if w <= 0:
            self.note("线宽为 0 的走线未写出")
            return []
        if math.hypot(x2 - x1, y2 - y1) < MIN_LINE:
            self.note("零长度走线写成圆形填充")
            return [_dot((x1 + x2) / 2, (y1 + y2) / 2, w, layer, self.net(t.net))]
        return [_line(x1, y1, x2, y2, w, layer, self.net(t.net))]

    def _keepout_line(self, layer_id, frame, x1, y1, x2, y2, w) -> list[Item]:
        layer = E_MULTI if layer_id == KEEPOUT else frame.layer(layer_id)
        if layer is None or w <= 0:
            self.note("禁止布线线条未写出（层或线宽无法对应）")
            return []
        self.note("禁止布线线条写成禁止区域")
        if math.hypot(x2 - x1, y2 - y1) < MIN_LINE:
            return [_keepout([["CIRCLE", num((x1 + x2) / 2), num((y1 + y2) / 2), num(w / 2)]], layer)]
        return [_keepout([_ring_tokens(_capsule(x1, y1, x2, y2, w / 2))], layer)]

    def arc_items(self, a, frame: Frame) -> list[Item]:
        if a.plane_border:
            self.note("内电层分割线未写出（内电层留到 W5）")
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
            layer = E_MULTI if a.layer == KEEPOUT else frame.layer(a.layer)
            band = _arc_band(cx, cy, r, a.start_angle, sweep, w / 2) if layer is not None else None
            if band is None:
                self.note("禁止布线圆弧未写出（层或尺寸无法对应）")
                return []
            self.note("禁止布线圆弧写成禁止区域")
            local = [(*tf(x, y), frame.sweep(s), *tf(ccx, ccy)) for x, y, s, ccx, ccy in band]
            return [_keepout([_ring_tokens(_oriented(local, clockwise=True))], layer)]
        layer = frame.layer(a.layer)
        if layer is None:
            self.note(f"Altium 第 {a.layer} 层没有对应的层，圆弧未写出")
            return []
        if w <= 0:
            self.note("线宽为 0 的圆弧未写出")
            return []
        net = self.net(a.net)
        start, end = at(a.start_angle), at(a.start_angle + sweep)
        if sweep < MIN_SWEEP or r <= 0:
            (x1, y1), (x2, y2) = tf(*start), tf(*end)
            if math.hypot(x2 - x1, y2 - y1) < MIN_LINE:
                self.note("极小圆弧写成圆形填充")
                return [_dot((x1 + x2) / 2, (y1 + y2) / 2, w, layer, net)]
            self.note(f"扫过角小于 {MIN_SWEEP}° 的圆弧写成直线")
            return [_line(x1, y1, x2, y2, w, layer, net)]
        pieces = [(a.start_angle, sweep)]
        if sweep > FULL_SWEEP:
            self.note("整圆拆成两段半圆弧")
            pieces = [(a.start_angle, sweep / 2), (a.start_angle + sweep / 2, sweep / 2)]
        items = []
        for a0, s in pieces:
            (x1, y1), (x2, y2) = tf(*at(a0)), tf(*at(a0 + s))
            s = frame.sweep(s)
            if s < 0:  # 统一写成逆时针，底层器件镜像后的圆弧也一样
                x1, y1, x2, y2, s = x2, y2, x1, y1, -s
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
        if f.layer == KEEPOUT:
            self.note("禁止布线填充写成禁止区域")
            return [_keepout([ring], E_MULTI)]
        layer = frame.layer(f.layer)
        if layer is None:
            self.note(f"Altium 第 {f.layer} 层没有对应的层，填充未写出")
            return []
        return [_fill([ring], layer, self.net(f.net))]

    def region_items(self, r, frame: Frame) -> list[Item]:
        if r.kind != 0:
            self.note(f"KIND={r.kind} 的区域（铺铜挖空等）未写出：灌好的铜皮已经避开了它")
            return []
        if len(r.outline) < 3:
            self.note("顶点不足 3 个的区域未写出")
            return []
        outer = _outline_ring(r.outline, frame)
        holes = [[frame.xy(x, y) for x, y in hole] for hole in r.holes]
        try:
            ring = keyhole(outer, holes) if holes else _oriented(outer, clockwise=True)
        except ValueError:
            self.note("孔落在外轮廓之外的区域未写出")
            return []
        if holes:
            self.note("带孔的铜皮用零宽的缝把孔并进外轮廓")
        path = [_ring_tokens(ring)]
        if r.keepout or r.layer == KEEPOUT:
            layer = E_MULTI if r.layer == KEEPOUT else frame.layer(r.layer)
            if layer is None:
                self.note("禁止布线区域未写出（层无法对应）")
                return []
            self.note("禁止布线区域写成禁止区域")
            return [_keepout(path, layer)]
        layer = frame.layer(r.layer)
        if layer is None:
            self.note(f"Altium 第 {r.layer} 层没有对应的层，区域未写出")
            return []
        if r.polygon is not None:
            self.note("铺铜灌出的铜皮写成填充（保真模式）")
        return [_fill(path, layer, self.net(self.board.region_net(r)))]

    def via_item(self, v, frame: Frame) -> Item:
        x, y = frame.xy(v.x, v.y)
        if (v.layer_start, v.layer_end) != (TOP_LAYER, BOTTOM_LAYER):
            self.note("盲埋孔按通孔写出（盲埋孔规则留到 W5）")
        return Item("VIA", {
            "groupId": 0, "netName": "", "ruleName": "", "centerX": num(x), "centerY": num(y),
            "holeDiameter": num(mil(v.hole)), "viaDiameter": num(mil(v.diameter)), "viaType": "NORMAL",
            "topSolderExpansion": None, "bottomSolderExpansion": None, "unusedInnerLayers": [],
        }, self.net(v.net))

    def text_body(self, t, frame: Frame, text: str) -> dict | None:
        layer = frame.layer(t.layer)
        if layer is None:
            self.note(f"Altium 第 {t.layer} 层没有对应的层，文字未写出")
            return None
        x, y = frame.xy(t.x, t.y)
        height = mil(t.height)
        stroke = mil(t.stroke_width) if t.stroke_width > 0 else height / 10
        if t.font_type != 0:
            self.note("TrueType 文字改用默认笔画字体")
        return {
            "layerId": layer, "x": num(x), "y": num(y), "fontFamily": "default",
            "fontSize": num(height), "strokeWidth": num(stroke), "bold": 0, "italic": 0,
            "origin": "LEFT_BOTTOM", "angle": num(frame.direction(t.rotation), 6),
            "reverse": False, "expansion": 0, "mirror": t.mirrored != frame.flip,
        }

    def string_item(self, t, frame: Frame, text: str) -> Item | None:
        body = self.text_body(t, frame, text)
        if body is None:
            return None
        layer = body.pop("layerId")
        return Item("STRING", {"groupId": 0, "layerId": layer, "x": body.pop("x"), "y": body.pop("y"), "text": text, **body})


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
    notes: Counter
    footprints: int
    devices: int
    shared_footprints: dict[str, int] = field(default_factory=dict)  # 同名但几何不同的封装：名称 → 种数

    def write(self, out_dir: str | Path) -> Path:
        root = Path(out_dir) / self.name
        for rel, text in self.files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="")
        return root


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
) -> Conversion:
    """把一块板转换成 .eprj3 工程。template 是客户端新建空工程里 PCB 文件（.epcb2）的文本，
    用它的层、规则、画布等模板记录；不给时用内置的最小模板（只有层和画布）。"""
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
            comp = getattr(p, "component", None)
            (owned[comp][kind] if comp is not None and comp in owned else free[kind]).append(p)

    # ---- 封装：每个器件的图元换算到封装坐标系，几何相同的共用一个封装文档
    instances: list[_Instance] = []
    texts_of: dict[int, dict[str, object]] = {}
    board_strings: list[tuple[int, Item]] = []  # 随实例变化的文字（.Designator 等），放在板上而不进封装
    for comp in board.components:
        frame = Frame(conv.layers, Placement.of(comp))
        prims = owned[comp.index]
        items: list[Item] = [pad_item(p, frame, conv.net(p.net)) for p in prims["pads"]]
        for t in prims["tracks"]:
            items += conv.track_items(t, frame)
        for a in prims["arcs"]:
            items += conv.arc_items(a, frame)
        for f in prims["fills"]:
            items += conv.fill_items(f, frame)
        for r in prims["regions"]:
            items += conv.region_items(r, frame)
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
                conv.note("封装里的 .Designator、.Comment 换成实际文字，作为板上文字写出")
                item = conv.string_item(t, Frame(conv.layers), value)
                if item:
                    board_strings.append((t.index, item))
                continue
            item = conv.string_item(t, frame, t.text)
            if item:
                items.append(item)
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

    # ---- 器件：库引用和封装都相同的器件共用一个 DEVICE 文档
    devices: dict[tuple[str, str], tuple[str, str, Document]] = {}
    device_titles: Counter = Counter()
    for inst in sorted(instances, key=lambda i: natural_key(i.comp.designator)):
        key = (inst.comp.library_reference or inst.comp.footprint, inst.footprint.uuid)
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
            },
        })
        devices[key] = (uuid, title, doc)

    # ---- PCB 文档
    pcb = _pcb_preamble(board, conv.layers, pcb_uuid, board_uuid, pcb_title, client, ms, template)
    for n in board.nets:
        pcb.add("NET", json.dumps(["NET", n.name], ensure_ascii=False, separators=(",", ":")), {
            "netType": None, "specialColor": None, "retLine": True,
            "differentialName": None, "isPositiveNet": False, "equalLengthGroupName": None,
        })
    if len(board.outline) >= 2:
        outline = _outline_ring(board.outline, Frame(conv.layers))
        pcb.add("POLY", ids.hex16("outline"), {
            "partitionId": "", "groupId": 0, "netName": "", "layerId": E_OUTLINE, "width": OUTLINE_WIDTH,
            "path": _ring_tokens(outline), "locked": False, "zIndex": -1, "polyType": "BOARD_OUTLINE",
        })
    else:
        conv.note("板框不足 2 个顶点，未写出")

    for k, inst in enumerate(sorted(instances, key=lambda i: i.comp.index), 1):
        dev_uuid, dev_title, _ = devices[(inst.comp.library_reference or inst.comp.footprint, inst.footprint.uuid)]
        _component_block(pcb, inst, texts_of[inst.comp.index], k, ids, conv, dev_uuid, dev_title)

    board_frame = Frame(conv.layers)
    for p in free["pads"]:
        _add_item(pcb, ids, "pad", p.index, pad_item(p, board_frame, conv.net(p.net)))
    for v in free["vias"]:
        _add_item(pcb, ids, "via", v.index, conv.via_item(v, board_frame))
    for kind, fn in (("tracks", conv.track_items), ("arcs", conv.arc_items), ("fills", conv.fill_items), ("regions", conv.region_items)):
        for p in free[kind]:
            for j, item in enumerate(fn(p, board_frame)):
                _add_item(pcb, ids, kind, p.index, item, j)
    for t in free["texts"]:
        item = conv.string_item(t, board_frame, t.text)
        if item:
            _add_item(pcb, ids, "text", t.index, item)
    for index, item in board_strings:
        _add_item(pcb, ids, "text", index, item)
    if board.polygons:
        conv.note("铺铜定义未写出铺铜外框（保真模式；可编辑模式留到 W5）", len(board.polygons))
    if board.rules:
        conv.note("Altium 设计规则未迁移（规则映射留到 W5）", len(board.rules))
    if board.diff_pairs:
        conv.note("差分对未迁移（留到 W5）", len(board.diff_pairs))

    documents = [fp.doc for fp in footprints] + [d for _, _, d in devices.values()] + [pcb]
    counts = Counter()
    for doc in documents:
        counts.update(r.type for r in doc.records)
    files = {
        f"{name}.eprj3": _index(name, pcb_title, pcb_uuid, board_uuid, owner, ms),
        f"pcb/{pcb_title}.epcb2": eprj3.dumps(documents),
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


def _component_block(pcb: Document, inst: _Instance, shown: dict, k: int, ids: IdMaker, conv: Converter, dev_uuid: str, dev_title: str) -> None:
    comp, fp = inst.comp, inst.footprint
    cid = ids.hex16("component", comp.index)
    place = Placement.of(comp)
    pad_ids = [f"e{j}" for j, item in enumerate(inst.items, 1) if item.type == "PAD"]
    pcb.add("COMPONENT", cid, {
        "partitionId": "", "groupId": 0, "layerId": E_BOTTOM if place.bottom else E_TOP,
        "x": num(place.x), "y": num(place.y), "angle": num(place.angle, 6),
        "attrs": {
            "Reuse Block": "", "Group ID": "", "Channel ID": "", "Unique ID": f"gge{k}",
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
    attrs.append(_attr(cid, fp.attr_designator, "Designator", comp.designator, int(fp.attr_designator[1:]), text, comp.name_on and text is not None))
    comment = shown.get("comment")
    if comment is not None and comp.comment_on:
        text = conv.text_body(comment, board_frame, comment.text)
        if text is not None:
            n = len(inst.items) + 3
            attrs.append(_attr(cid, f"e{n}", "Comment", comment.text, n, text, True))
            conv.note("显示的注释文字写成器件属性 Comment")
    for attr_id, body in attrs:
        pcb.add("ATTR", attr_id, body)
    for j, item in enumerate(inst.items, 1):
        if not item.net:
            continue
        if item.type == "PAD":
            pcb.add("PAD_NET", json.dumps(["PAD_NET", cid, item.num, f"e{j}"], ensure_ascii=False, separators=(",", ":")), {
                "partitionId": "", "padNet": item.net, "padLen": None, "propagationDelay": None, "attrsMap": {},
            })
        else:
            pcb.add("FOOTPRINT_NET", json.dumps(["FOOTPRINT_NET", cid, f"e{j}"], ensure_ascii=False, separators=(",", ":")), {"net": item.net})
            conv.note("封装里带网络的铜皮、走线或过孔用 FOOTPRINT_NET 记网络")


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


def _index(name: str, pcb_title: str, pcb_uuid: str, board_uuid: str, owner: str, ms: int) -> str:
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
            "schematics": {},
            "sheets": {},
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
