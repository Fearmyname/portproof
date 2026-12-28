"""内电层（负片）的铜皮：由 PcbDoc 的分区、网络和规则算出来。

Altium 的内电层只存分区（Polygons6 里的 Split Plane，带网络和外框），铜皮在出图时才生成：
每个分区整片是铜，再按每个孔挖掉一块。

- 孔的网络与分区不同，或者没有网络：挖掉直径为 孔径 + 2 × 间距 的圆（PlaneClearance）。
- 网络相同、直接连接：不挖。
- 网络相同、散热连接：孔外留一圈铜（扩展量），再挖一圈（空气隙），由几根 45° 的连线接到整片铜上（PlaneConnect）。

内电层上没有焊环。槽孔把圆换成两端半圆的跑道形。C2、C3 的 5 个内电层共 2624 个孔，
图案的位置和尺寸与原厂负片 Gerber 一一对应，算出的铜皮与原厂的差异都在 25 µm 以内。

布尔运算用 shapely，只有转换含内电层的板子时才会导入。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .ir import UNITS_PER_MIL, Board, encloses, flatten, joins
from .notes import ASSUMED, CHANGED, LOST, Notes
from .scope import Objects, first_match, rule_length, rules_of


class PlaneError(RuntimeError):
    """内电层没法处理，例如没有安装 shapely。"""


NESTED_MARGIN = round(0.4 * UNITS_PER_MIL)  # 约 10 µm，见 _without_nested()
SEGMENTS = 16  # 合并相互重叠的图案时，四分之一圆用几段折线：0.7 mm 的圆，弦与弧最多差 0.5 µm


@dataclass(frozen=True)
class Relief:
    """散热连接：孔边留 expansion 宽的铜环，外面是 air_gap 宽的空隙，entries 根 conductor 宽的连线。"""

    expansion: int
    air_gap: int
    conductor: int
    entries: int


@dataclass(frozen=True)
class PlaneHole:
    """一个孔在内电层上的接法，以及因此挖掉的图案。单位与 IR 相同。"""

    kind: str  # pad 或 via
    index: int  # 焊盘或过孔的序号
    x: int
    y: int
    hole: int  # 孔径，槽孔为槽宽
    slot: int  # 槽孔两端圆心的距离，圆孔为 0
    angle: float  # 槽的方向
    connect: str  # clear 不接，要避让；relief 散热连接；direct 直接连接，什么都不挖
    clearance: int = 0  # clear 时，孔边到铜的距离
    relief: Relief | None = None
    square: bool = False  # 方孔、长方孔：让开的也是方的，四个角是尖的（验收 V20）

    @property
    def outer(self) -> int:
        """挖掉的图案最外圈的直径。"""
        return self.hole + 2 * (self.relief.expansion + self.relief.air_gap if self.relief else self.clearance)


@dataclass(frozen=True)
class Ring:
    """一条闭合轮廓：[(x, y, 到下一点的扫过角)]，扫过角逆时针为正，0 为直线。单位 mil。"""

    points: tuple[tuple[float, float, float], ...]

    def polyline(self, step: float = 4.0) -> list[tuple[float, float]]:
        """圆弧按 step 度一段展开成折线。"""
        out = []
        for k, (x, y, sweep) in enumerate(self.points):
            out.append((x, y))
            if not sweep:
                continue
            nx, ny, _ = self.points[(k + 1) % len(self.points)]
            half = math.tan(math.radians(sweep / 2))  # 圆心在弦的中垂线上，距弦中点 弦长/2/tan(扫过角/2)
            t = 0.0 if abs(half) > 1e9 else 0.5 / half
            cx, cy = (x + nx) / 2 - (ny - y) * t, (y + ny) / 2 + (nx - x) * t
            r, start, n = math.hypot(x - cx, y - cy), math.atan2(y - cy, x - cx), max(2, math.ceil(abs(sweep) / step))
            out += [(cx + r * math.cos(start + math.radians(sweep) * i / n), cy + r * math.sin(start + math.radians(sweep) * i / n)) for i in range(1, n)]
        return out


@dataclass(frozen=True)
class Piece:
    """内电层上的一片铜：一个外轮廓减去若干孔。"""

    net: str | None
    outline: Ring  # 顺时针
    holes: tuple[Ring, ...]  # 逆时针
    isolated: bool = False  # 没有接到任何同网络的孔


@dataclass(frozen=True)
class Plane:
    """一个内电层的计算结果。"""

    pieces: list[Piece]
    # 接到这一层的通孔焊盘：焊盘序号 → 孔边往外多宽的一圈都是铜。不接这一层的焊盘不在其中
    rings: dict[int, int]


def zones(board: Board, layer: int, notes: Notes | None = None) -> list[tuple[int | None, object]]:
    """这一层的分区：[(网络序号, 多边形)]。"""
    try:
        from shapely.geometry import Polygon
    except ImportError as exc:
        raise PlaneError("转换含内电层的板子需要 shapely：python -m pip install shapely") from exc

    found = [(p.net, Polygon(flatten(p.outline)).buffer(0)) for p in board.polygons if p.layer == layer and encloses(p.outline)]
    if found:
        return _without_nested(found)
    info = next((l for l in board.layers if l.id == layer), None)
    net = next((n.index for n in board.nets if info and n.name == info.plane_net), None)
    if net is None or not encloses(board.outline):
        if notes is not None:
            notes.add(LOST, "内电层没有分区，也没有网络，未写出铜", at=[("layers", layer)])
        return []
    if notes is not None:
        notes.add(ASSUMED, "内电层没有存分区，按整层一个网络、从板边内缩处理（没有样本核对过）", at=[("layers", layer)])
    return [(net, Polygon(flatten(board.outline)).buffer(-info.pullback, join_style="mitre"))]


def _without_nested(areas: list[tuple[int | None, object]]) -> list[tuple[int | None, object]]:
    """小分区可以整个套在大分区里，大分区存的外框不会挖掉它。这里挖掉，否则那一块会同时属于两个网络。

    多挖 10 µm：分区的外框比分割线的边缩进去约 2 µm，只挖外框的话，贴着小分区会剩一圈细丝，网络还是大分区的。
    """
    out = []
    for k, (net, area) in enumerate(areas):
        inside = [other for j, (_, other) in enumerate(areas) if j != k and (other.area, j) < (area.area, k) and other.intersects(area)]
        for other in inside:
            area = area.difference(other.buffer(NESTED_MARGIN, join_style="mitre"))
        out.append((net, area))
    return out


def plane_holes(board: Board, layer: int, notes: Notes | None = None) -> list[PlaneHole]:
    """这一层上每个孔的接法。没有经过这一层的盲孔、埋孔不算。"""
    notes = Notes() if notes is None else notes
    areas = zones(board, layer)  # 没装 shapely 时在这里报错，下面再导入
    from shapely.geometry import Point
    from shapely.prepared import prep

    regions = [(net, prep(shape.buffer(1))) for net, shape in areas]
    connect, clearance, objects = rules_of(board, "PlaneConnect"), rules_of(board, "PlaneClearance"), Objects(board)
    out = []
    holes = [("pad", p) for p in board.pads if p.hole > 0] + [("via", v) for v in board.vias if v.hole > 0 and v.passes(layer)]
    recorded = {"pad": any(p.planes for p in board.pads), "via": any(v.planes for v in board.vias)}
    for kind, obj in holes:
        holds, here = objects.on(obj), [(f"{kind}s", obj.index)]
        slot, angle = 0, 0.0
        square = kind == "pad" and obj.hole_shape == "square"
        if kind == "pad" and (obj.slot or square):
            slot, angle = obj.slot, (obj.rotation + obj.slot_rotation) % 180
        body = Point(obj.x, obj.y).buffer(obj.hole / 2)  # 压着分区边界的孔也算在里面，孔心不必在界内
        place = (kind, obj.index, obj.x, obj.y, obj.hole, slot, angle)
        same = obj.net is not None and any(net == obj.net and zone.intersects(body) for net, zone in regions)
        if same and not joins(obj, layer):
            if recorded[kind]:
                notes.add(CHANGED, "网络和内电层相同、文件里记着没有连的孔，照着让开。在客户端里重建内电层以后会连上", at=here)
            else:  # 焊盘和过孔里只有一类有记录，另一类也许是没有记，见过的板子里没有这样的
                notes.add(ASSUMED, "网络和内电层相同，文件里却没有记着连上的孔，按没有连处理（没有样本核对过）", at=here)
        if same and joins(obj, layer):
            if square:
                notes.add(ASSUMED, "接着内电层的方孔，散热连接按圆孔、槽孔画（没有样本核对过）", at=here)
            rule = first_match(connect, holds, notes)
            if rule is None:
                notes.add(ASSUMED, "没有适用的内电层连接规则的孔，按直接连接处理", at=here)
                out.append(PlaneHole(*place, "direct"))
                continue
            prefix = "PAD." if kind == "pad" else "VIA."  # 新版 Altium 焊盘、过孔分开设，旧版只有一套
            style = rule.params.get(prefix + "PLANECONNECTSTYLE", rule.params.get("PLANECONNECTSTYLE", "Relief"))
            if style == "Direct":
                out.append(PlaneHole(*place, "direct"))
                continue
            if style != "NoConnect":
                entries = rule.params.get(prefix + "RELIEFENTRIES", rule.params.get("RELIEFENTRIES", "4"))
                relief = Relief(rule_length(rule, prefix + "RELIEFEXPANSION", "RELIEFEXPANSION"), rule_length(rule, prefix + "RELIEFAIRGAP", "RELIEFAIRGAP"),
                                rule_length(rule, prefix + "RELIEFCONDUCTORWIDTH", "RELIEFCONDUCTORWIDTH"), int(entries))
                if relief.entries != 4:
                    notes.add(ASSUMED, "连线不是 4 根的散热连接，连线方向没有核对过", at=here)
                out.append(PlaneHole(*place, "relief", relief=relief))
                continue
        rule = first_match(clearance, holds, notes)
        if rule is None:
            notes.add(ASSUMED, "没有适用的内电层间距规则的孔，按 20 mil 处理", at=here)
        out.append(PlaneHole(*place, "clear", clearance=rule_length(rule, "CLEARANCE") if rule else 20 * UNITS_PER_MIL, square=square))
    return out


def _axis(c: PlaneHole):
    """圆孔的圆心，或槽孔两端圆心的连线。"""
    from shapely.geometry import LineString, Point

    if not c.slot:
        return Point(c.x, c.y)
    a = math.radians(c.angle)
    dx, dy = c.slot / 2 * math.cos(a), c.slot / 2 * math.sin(a)
    return LineString([(c.x - dx, c.y - dy), (c.x + dx, c.y + dy)])


def _stadium(c: PlaneHole, diameter: float):
    return _axis(c).buffer(diameter / 2, quad_segs=SEGMENTS)


def _shape(c: PlaneHole):
    """挖掉的部分。散热连接是几段弧形的空隙。"""
    from shapely import affinity
    from shapely.geometry import LineString, box
    from shapely.ops import unary_union

    if c.square:
        half, long = c.outer / 2, (c.outer + c.slot) / 2
        return affinity.rotate(box(c.x - long, c.y - half, c.x + long, c.y + half), c.angle, origin=(c.x, c.y))
    outer = _stadium(c, c.outer)
    if c.relief is None:
        return outer
    a = math.radians(c.angle)
    spokes = []
    for k in range(c.relief.entries):
        turn = math.radians(45 + 360 * k / c.relief.entries)
        end = math.copysign(c.slot / 2, math.cos(turn))  # 槽孔的连线从两端的圆心引出
        x, y = c.x + end * math.cos(a), c.y + end * math.sin(a)
        spokes.append(LineString([(x, y), (x + c.outer * math.cos(a + turn), y + c.outer * math.sin(a + turn))]).buffer(c.relief.conductor / 2, cap_style="flat"))
    return outer.difference(_stadium(c, c.hole + 2 * c.relief.expansion)).difference(unary_union(spokes))


def _exact(c: PlaneHole) -> Ring:
    """单独一个避让图案的精确轮廓（圆弧），逆时针。"""
    if c.square:
        return _ring(list(_shape(c).exterior.coords), clockwise=False)
    x, y, r = c.x / UNITS_PER_MIL, c.y / UNITS_PER_MIL, c.outer / 2 / UNITS_PER_MIL
    if not c.slot:
        return Ring(((x - r, y, 180.0), (x + r, y, 180.0)))
    a, half = math.radians(c.angle), c.slot / 2 / UNITS_PER_MIL
    ux, uy = math.cos(a), math.sin(a)
    corners = [(half, -r, 180.0), (half, r, 0.0), (-half, r, 180.0), (-half, -r, 0.0)]
    return Ring(tuple((x + u * ux - v * uy, y + u * uy + v * ux, sweep) for u, v, sweep in corners))


def _ring(coordinates, clockwise: bool) -> Ring:
    points = [(x / UNITS_PER_MIL, y / UNITS_PER_MIL) for x, y in coordinates[:-1]]
    area = sum(points[k - 1][0] * points[k][1] - points[k][0] * points[k - 1][1] for k in range(len(points)))
    if (area > 0) == clockwise:
        points.reverse()
    return Ring(tuple((x, y, 0.0) for x, y in points))


DIRECT_RING = 10 * UNITS_PER_MIL  # 直接连接的焊盘在内电层上取多宽的一圈：四周本来就是整片铜，大小不影响结果


def solve_plane(board: Board, layer: int, notes: Notes | None = None) -> Plane:
    """这一层的全部铜皮，以及哪些通孔焊盘接在这一层上。

    互不接触的避让圆保留精确圆弧，相互重叠或碰到分区边界的合并成折线。
    """
    areas = zones(board, layer, notes)  # 没装 shapely 时在这里报错，下面再导入
    from shapely.geometry import Point
    from shapely.ops import unary_union
    from shapely.strtree import STRtree

    from .fonts import drawn_shape
    from .shapes import copper_shape, polygons_in

    # 内电层是负片，画在上面的线、填充、区域都表示去掉铜。分割线已经让出了位置，减不减都一样；边框线在分区以外
    drawn = [copper_shape(kind, o, segments=SEGMENTS) for kind in ("tracks", "arcs", "fills", "regions") for o in getattr(board, kind)
             if o.layer == layer and not o.keepout and not getattr(o, "plane_border", False)]
    drawn += [drawn_shape(board, t) for t in board.texts if t.layer == layer]
    voids = unary_union([s for s in drawn if s is not None and any(area.intersection(s).area > UNITS_PER_MIL ** 2 for _, area in areas)])
    if not voids.is_empty:
        areas = [(net, area.difference(voids)) for net, area in areas]
    holes_here = plane_holes(board, layer, notes)
    cuts = [h for h in holes_here if h.connect != "direct"]
    shapes = [_shape(c) for c in cuts]
    tree = STRtree(shapes) if shapes else None
    pieces: list[Piece] = []
    for net, area in areas:
        single, merged = [], []
        for k in (tree.query(area, predicate="intersects") if tree else []):
            alone = cuts[k].relief is None and len(tree.query(shapes[k], predicate="intersects")) == 1 and area.contains_properly(shapes[k])
            (single if alone else merged).append(k)
        copper = area.difference(unary_union([shapes[k] for k in merged])) if merged else area
        parts = [p for p in polygons_in(copper) if p.area > 0]
        holes: list[list[Ring]] = [[_ring(list(i.coords), clockwise=False) for i in p.interiors] for p in parts]
        lookup = STRtree(parts)
        for k in single:
            inside = [n for n in lookup.query(Point(cuts[k].x, cuts[k].y), predicate="within")]
            holes[inside[0]].append(_exact(cuts[k]))
        same_net = [Point(o.x, o.y) for o in [*board.pads, *(v for v in board.vias if v.passes(layer))] if o.hole > 0 and net is not None and o.net == net]
        reached = {int(n) for n in lookup.query(same_net, predicate="within")[1]} if same_net else set()
        pieces += [Piece(board.net_name(net), _ring(list(p.exterior.coords), clockwise=True), tuple(h), n not in reached)
                   for n, (p, h) in enumerate(zip(parts, holes))]

    rings = {}
    for h in holes_here:
        if h.kind != "pad" or h.connect == "clear":
            continue
        width = h.relief.expansion if h.relief else DIRECT_RING
        axis = _axis(h)
        # 邻近的避让圆或分区边界伸进这一圈时收窄，免得把让开的地方又填上铜
        near = [shapes[k].distance(axis) for k in (tree.query(axis.buffer(h.hole / 2 + width)) if tree else []) if cuts[k] is not h]
        near += [area.boundary.distance(axis) for _, area in areas if area.distance(Point(h.x, h.y)) <= 1]
        rings[h.index] = max(0, min(width, round(min(near) - h.hole / 2)))
    return Plane(pieces, rings)
