"""走线、圆弧、填充、区域的图形。逐层比对、内电层铜皮和开窗共用。需要 shapely。"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import shapely
from shapely import affinity, make_valid
from shapely.geometry import LineString, Point, Polygon, box

from .ir import UNITS_PER_MIL, Vertex, arc_step, encloses, flatten


def arc_points(cx: float, cy: float, r: float, start: float, sweep: float, step: float = 4.0) -> list[tuple[float, float]]:
    """圆弧按最多 step 度一段展开成折线，角度单位为度。"""
    n = max(2, int(abs(sweep) / step) + 1)
    return [(cx + r * math.cos(math.radians(start + sweep * k / n)), cy + r * math.sin(math.radians(start + sweep * k / n))) for k in range(n + 1)]


def copper_shape(kind: str, obj, unit: float = 1.0, segments: int = 12):
    """kind 为 tracks / arcs / fills / regions。unit 是一个内部单位换算成多少；没有宽度、面积的返回 None。"""
    if kind == "tracks":
        ends = [(obj.x1 * unit, obj.y1 * unit), (obj.x2 * unit, obj.y2 * unit)]
        return (LineString(ends) if ends[0] != ends[1] else Point(ends[0])).buffer(obj.width * unit / 2, quad_segs=segments) if obj.width > 0 else None
    if kind == "arcs":
        if obj.width <= 0 or obj.radius <= 0:
            return None
        sweep = (obj.end_angle - obj.start_angle) % 360 or 360.0
        return LineString(arc_points(obj.cx * unit, obj.cy * unit, obj.radius * unit, obj.start_angle, sweep, min(4.0, arc_step(obj.radius)))).buffer(obj.width * unit / 2, quad_segs=segments)
    if kind == "fills":
        shape = box(min(obj.x1, obj.x2) * unit, min(obj.y1, obj.y2) * unit, max(obj.x1, obj.x2) * unit, max(obj.y1, obj.y2) * unit)
        return affinity.rotate(shape, obj.rotation, origin="center") if obj.rotation % 360 else shape
    if obj.kind != 0 or not encloses(obj.outline):
        return None
    if apart := islands(obj):
        return shapely.union_all([copper_shape(kind, part, unit) for part in apart])
    outline, *holes = [[(x * unit, y * unit) for x, y in ring] for ring in (flatten(obj.outline), *obj.holes) if len(ring) >= 3]
    shape = Polygon(outline, holes)
    if shape.is_valid:
        return shape
    # 轮廓和每个孔各自理顺，再把孔挖掉。整个拿去修，几个孔重叠的地方会填上铜（加测 X82 的孔还自己碰到自己）；
    # 换成 method="structure" 也不行，轮廓来回画过的窄缝会填上铜，原厂文件里那里是空的（盲测 B5）
    parts = polygons_in(_solid(outline).difference(shapely.union_all([_solid(hole) for hole in holes])))
    return parts[0] if len(parts) == 1 else shapely.multipolygons(parts)


def _solid(ring):
    """一圈顶点围成的图形，自己碰到自己的整理成合法的。"""
    return shape if (shape := Polygon(ring)).is_valid else make_valid(shape)


def _loose(region) -> tuple[list, bool]:
    """(整个在外轮廓外面的孔, 有没有孔一部分在里面、一部分伸到了外面)。没有面积的不算：有的“孔”只是贴在外面的一条线（B14、D6、D33、X68、X73）。"""
    holes = [h for h in region.holes if len(h) >= 3]
    if not holes:
        return [], False
    shapely.prepare(outline := Polygon(flatten(region.outline)))
    points, owner = np.concatenate([np.asarray(h) for h in holes]), np.repeat(np.arange(len(holes)), [len(h) for h in holes])
    odd = np.unique(owner[~shapely.intersects_xy(outline, points[:, 0], points[:, 1])])  # 有顶点在外面的。正常的板子上一个都没有
    whole, outside, across = _solid(flatten(region.outline)) if len(odd) else None, [], False
    for k in odd.tolist():
        hole = _solid(holes[k])
        if hole.area <= UNITS_PER_MIL ** 2 or hole.difference(whole).area <= UNITS_PER_MIL ** 2:
            continue
        if hole.intersection(whole).area <= UNITS_PER_MIL ** 2:
            outside.append(holes[k])
        else:
            across = True
    return outside, across


def islands(region) -> list:
    """有的“孔”画在外轮廓的外面，Altium 把它们画成实心的（验收 V14 丝印上的图案）。拆成几块：外轮廓带着里面的孔，外面的各自一块。没有这样的孔时返回空。"""
    outside = _loose(region)[0]
    kept = tuple(h for h in region.holes if not any(h is o for o in outside))
    return [replace(region, holes=kept), *(replace(region, outline=tuple(Vertex(x, y) for x, y in h), holes=()) for h in outside)] if outside else []


def reaches_out(region) -> bool:
    """有没有孔一部分伸到了外轮廓的外面。"""
    return _loose(region)[1]


def polygons_in(shape) -> np.ndarray:
    """图形里的每一个多边形，线和点不要。混在一起的图形里可能还套着一组多边形，要一直拆到底（加测 X82 的一大片铺铜就是这样丢的）。"""
    parts = shapely.get_parts(shape)
    while (shapely.get_type_id(parts) > 3).any():  # 3 是多边形，再大的都是几个合在一起的
        parts = shapely.get_parts(parts)
    return parts[(shapely.get_type_id(parts) == 3) & ~shapely.is_empty(parts)]
