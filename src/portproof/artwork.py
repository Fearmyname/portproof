"""逐层比对：把制造文件还原成图形，再与参照相减。

参照有两种。有原厂制造文件时用它，两边都是制造文件，不经过本项目的读取器，读取器出错也会露出来；
没有时由 PcbDoc 的读取结果推出每一层应有的铜皮和开窗。后者还用来把差异定位到具体的走线、焊盘。

坐标一律换到 PcbDoc 的坐标系，单位 mm。
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import shapely
from shapely import affinity, make_valid
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box
from shapely.ops import linemerge, polygonize, unary_union
from shapely.strtree import STRtree

from .eprj3 import text_size
from .fonts import drawn_shape, wrapped
from .gerber import GerberError, _commands, _evaluate, is_gerber
from .ir import BOTTOM_LAYER, MULTI_LAYER, TOP_LAYER, Board, arc_step, encloses, flatten, from_mm, mm
from .masks import Masks, grown
from .notes import Notes
from .planes import solve_plane
from .precheck import MASK_LAYERS, Sources, _iter_files, _role
from .shapes import copper_shape
from .shapes import polygons_in as _polygons

COPPER_TOLERANCE = 0.025  # mm：一边的铜超出另一边这么多才算差异
MASK_TOLERANCE = 0.01  # mm：阻焊、锡膏层更严
SILK_TOLERANCE = 0.05  # mm：丝印
OUTLINE_TOLERANCE = 0.02  # mm：板框和板内开槽的轮廓
HOLE_EDGE = 0.005  # mm：判断铜是不是在孔里时，孔往外放这么多
PLANE_SIZE = 10  # mm：外接矩形的长边超过它才算内电层的整片铜，免得把断开的焊盘自己那一圈也算作接着
SEGMENTS = 12  # 四分之一圆的段数：0.5 mm 的圆，弦与弧最多差 1 µm
NOISE = 1e-5  # mm²，小于它的碎片是数值误差
MANY, BIG, CELL = 4000, 250_000, 12.0  # 合并多少个图形、多少个顶点以上，按多大的格子（mm）分块做，见 merge()


# ---- Gerber → 图形 ----


def _macro(primitives: list[list[str]], args: list[float]):
    variables = {i + 1: a for i, a in enumerate(args)}
    shape = Polygon()
    for prim in primitives:
        if prim[0].startswith("$"):
            name, _, expr = prim[0].partition("=")
            variables[int(name[1:])] = _evaluate(expr, variables)
            continue
        if not prim[0] or prim[0][0] == "0":
            continue
        code, v = int(prim[0]), [_evaluate(x, variables) for x in prim[1:]]
        if code == 7:  # 热焊盘：圆环去掉十字，没有曝光参数
            centre, reach, half = Point(v[0], v[1]), v[2], v[4] / 2
            piece = centre.buffer(v[2] / 2, quad_segs=SEGMENTS).difference(centre.buffer(v[3] / 2, quad_segs=SEGMENTS))
            piece = piece.difference(box(v[0] - reach, v[1] - half, v[0] + reach, v[1] + half)).difference(box(v[0] - half, v[1] - reach, v[0] + half, v[1] + reach))
            shape = shape.union(affinity.rotate(piece, v[5] if len(v) > 5 else 0, origin=(0, 0)))
            continue
        if code == 1:
            piece, turn = Point(v[2], v[3]).buffer(v[1] / 2, quad_segs=SEGMENTS), v[4:5]
        elif code == 20:
            a, b = (v[2], v[3]), (v[4], v[5])
            piece, turn = (LineString([a, b]).buffer(v[1] / 2, cap_style="flat") if a != b else Polygon()), v[6:7]
        elif code == 21:
            piece, turn = box(v[3] - v[1] / 2, v[4] - v[2] / 2, v[3] + v[1] / 2, v[4] + v[2] / 2), v[5:6]
        elif code == 4:
            n = int(v[1])
            piece, turn = Polygon([(v[2 + 2 * k], v[3 + 2 * k]) for k in range(n + 1)]).buffer(0), v[4 + 2 * n : 5 + 2 * n]
        elif code == 5:
            n, r = int(v[1]), v[4] / 2
            piece, turn = Polygon([(v[2] + r * math.cos(2 * math.pi * k / n), v[3] + r * math.sin(2 * math.pi * k / n)) for k in range(n)]), v[5:6]
        else:
            raise GerberError(f"不支持的宏图元 {code}")
        if turn and turn[0]:
            piece = affinity.rotate(piece, turn[0], origin=(0, 0))
        shape = shape.union(piece) if v[0] == 1 else shape.difference(piece)
    return shape


def _aperture(definition: str, macros: dict) -> tuple:
    """(形状, 直径)；直径只有圆形孔径才有。"""
    kind, _, params = definition.partition(",")
    a = [float(x) for x in params.split("X")] if params else []
    if kind == "C":
        return Point(0, 0).buffer(a[0] / 2, quad_segs=SEGMENTS), a[0]
    if kind == "R":
        return box(-a[0] / 2, -a[1] / 2, a[0] / 2, a[1] / 2), None
    if kind == "O":
        r = min(a[0], a[1]) / 2
        dx, dy = a[0] / 2 - r, a[1] / 2 - r
        return (LineString([(-dx, -dy), (dx, dy)]) if dx or dy else Point(0, 0)).buffer(r, quad_segs=SEGMENTS), None
    if kind == "P":
        n, start = int(a[1]), math.radians(a[2]) if len(a) > 2 else 0
        return Polygon([(a[0] / 2 * math.cos(start + 2 * math.pi * k / n), a[0] / 2 * math.sin(start + 2 * math.pi * k / n)) for k in range(n)]), None
    return _macro(macros[kind], a), None


def _arc(x0, y0, x1, y1, i, j, ccw: bool) -> list[tuple[float, float]]:
    cx, cy, r = x0 + i, y0 + j, math.hypot(i, j)
    a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
    sweep = (a1 - a0) % (2 * math.pi) if ccw else -((a0 - a1) % (2 * math.pi))
    if abs(sweep) < 1e-9:
        sweep = 2 * math.pi if ccw else -2 * math.pi
    n = max(2, int(abs(sweep) / math.radians(min(4.0, arc_step(from_mm(r))))) + 1)
    return [(cx + r * math.cos(a0 + sweep * k / n), cy + r * math.sin(a0 + sweep * k / n)) for k in range(1, n)] + [(x1, y1)]


def render(text: str, name: str = "", lines: list | None = None):
    """把一个 Gerber 文件还原成图形（mm）。按先后顺序处理暗、亮极性。给了 lines 时，另把每一笔的中心线放进去。"""
    macros, apertures, unit, decimals, digits = {}, {}, 1.0, 5, 0
    current = None
    x = y = 0.0
    mode, operation, dark, region = 1, 2, True, False
    contour: list = []
    shapes: list = []
    strokes: dict = {}
    result = Polygon()

    def flush():
        nonlocal result, shapes, strokes
        for diameter, drawn in strokes.items():
            axes = [LineString(s) if len(set(s)) > 1 else Point(s[0]) for s in drawn]
            shapes += list(shapely.buffer(axes, diameter / 2, quad_segs=SEGMENTS)) if len(axes) > MANY else [unary_union(axes).buffer(diameter / 2, quad_segs=SEGMENTS)]
        if shapes:
            merged = merge(shapes)
            if not dark:
                result = subtract(result, merged)
            elif _big(result, merged):
                result = merge([result, merged]) if not result.is_empty else merged
            else:
                result = result.union(merged)
        shapes, strokes = [], {}

    def close():
        nonlocal contour
        if len(contour) > 3:
            polygon = Polygon(contour)
            # 带孔的铜皮常用零宽的缝把孔并进外轮廓。默认的修复方法在两条缝重合时会算错，要用 structure
            shapes.append(_solid(polygon))
        contour = []

    for kind, word in _commands(text, name):
        if kind == "ext":
            if word.startswith("AM"):
                parts = [p for p in word[2:].split("*") if p]
                macros[parts[0]] = [p.split(",") for p in parts[1:]]
                continue
            for command in word.split("*"):
                if command.startswith("FS"):
                    whole, decimals = map(int, re.search(r"X(\d)(\d)", command).groups())
                    digits = whole + decimals if command[2] == "T" else 0  # T：省略的是末尾的零，读数时要补回来
                elif command.startswith("MO"):
                    unit = 25.4 if command[2:] == "IN" else 1.0
                elif command.startswith("ADD"):
                    code, definition = re.match(r"ADD(\d+)(.*)", command).groups()
                    shape, diameter = _aperture(definition, macros)
                    apertures[int(code)] = (affinity.scale(shape, unit, unit, origin=(0, 0)), None if diameter is None else diameter * unit)
                elif command.startswith("LP") and (command[2] == "D") != dark:
                    flush()
                    dark = command[2] == "D"
                elif command.startswith("SR") and command not in ("SR", "SRX1Y1I0J0"):
                    raise GerberError(f"{name}：不支持拼板重复 {command}")
            continue
        if word.startswith("G04"):
            continue
        for g in map(int, re.findall(r"G0*(\d+)", word)):
            if g in (1, 2, 3):
                mode = g
            elif g == 36:
                region, contour = True, []
            elif g == 37:
                close()
                region = False
        word = re.sub(r"G0*\d+", "", word)
        select = re.fullmatch(r"D0*(\d+)", word)
        if select and int(select[1]) >= 10:
            current = int(select[1])
            continue
        if not word or word[0] not in "XYIJD":
            continue
        value = {k: int(sign + v.ljust(digits, "0")) * unit / 10**decimals for k, sign, v in re.findall(r"([XYIJ])([-+]?)(\d+)", word)}
        nx, ny, i, j = value.get("X", x), value.get("Y", y), value.get("I", 0.0), value.get("J", 0.0)
        match = re.search(r"D0*([123])$", word)
        operation = int(match[1]) if match else operation
        path = [(nx, ny)] if mode == 1 else _arc(x, y, nx, ny, i, j, mode == 3)
        if region:
            if operation == 2:
                close()
                contour = [(nx, ny)]
            else:
                contour += path
        elif operation == 3:
            shapes.append(affinity.translate(apertures[current][0], nx, ny))
        elif operation == 1:
            shape, diameter = apertures[current]
            points = [(x, y), *path]
            if lines is not None and len(set(points)) > 1:
                lines.append(LineString(points))
            if diameter is not None:
                strokes.setdefault(diameter, []).append(points)
            else:
                shapes += [MultiPoint([c for p in ends for c in affinity.translate(shape, *p).exterior.coords]).convex_hull for ends in zip(points, points[1:])]
        x, y = nx, ny
    flush()
    return result


def _clip(shape, *bounds: float):
    try:
        return shapely.clip_by_rect(shape, *bounds)
    except shapely.errors.GEOSException:  # 切完只剩一条线时会报错
        return shape.intersection(box(*bounds))


def around(shape, *bounds: float):
    """图形落在一个框里的部分，拼成一块。整个图形可能由许多紧挨着的小块组成（见 _in_cells），不能直接拿去相交、放大。"""
    parts = _polygons(shape)
    x0, y0, x1, y1 = shapely.bounds(parts).T
    return unary_union([_solid(_clip(p, *bounds)) for p in parts[(x0 <= bounds[2]) & (x1 >= bounds[0]) & (y0 <= bounds[3]) & (y1 >= bounds[1])]])


def _tiles(shape, limit: int = 150) -> list:
    """把图形切成一块块，每块最多 limit 个顶点。"""
    out, todo = [], [shape]
    while todo:
        g = todo.pop()
        if g.is_empty or g.geom_type not in ("Polygon", "MultiPolygon", "GeometryCollection"):
            continue
        if g.geom_type != "Polygon":
            todo += list(g.geoms)
        elif shapely.get_num_coordinates(g) <= limit:
            out.append(g)
        else:
            x0, y0, x1, y1 = g.bounds
            wide = x1 - x0 > y1 - y0
            middle = (x0 + x1) / 2 if wide else (y0 + y1) / 2
            todo += [_clip(g, x0, y0, middle, y1), _clip(g, middle, y0, x1, y1)] if wide else [_clip(g, x0, y0, x1, middle), _clip(g, x0, middle, x1, y1)]
    return out


# 顶点多到 BIG 以上的图形按 CELL 见方的格子一块一块地算。网格状的铺铜，一层有两万多段走线、近二十万个小孔，整个拿去合并
# 或者相减，要十几分钟、几 GB 内存（盲测 2 号），分块只要几秒。格子从坐标零点划起，各个图形的划法相同，算的时候一格对一格。
# 这样得到的大图形由沿格子边紧挨着的许多块组成：面积、点在不在里面都对，但不能直接整个拿去做布尔运算，要用下面这几个函数


def _big(*shapes) -> bool:
    return any(shapely.get_num_coordinates(s) > BIG for s in shapes)


def _in_cells(shapes: np.ndarray) -> dict[tuple[int, int], np.ndarray]:
    """一批多边形按格子切开：格子 → 落在里面的部分。"""
    bounds = shapely.bounds(shapes) / CELL
    low, high = np.floor(bounds[:, :2] + 1e-9).astype(int), np.ceil(bounds[:, 2:] - 1e-9).astype(int)
    found: dict[tuple[int, int], list] = {}
    for shape, (i0, j0), (i1, j1) in zip(shapes, low.tolist(), high.tolist()):
        if i1 - i0 <= 1 and j1 - j0 <= 1:
            found.setdefault((i0, j0), []).append(shape)
            continue
        for i in range(i0, i1):
            column = _clip(shape, i * CELL, j0 * CELL, (i + 1) * CELL, j1 * CELL)
            for j in range(j0, j1):
                piece = _clip(column, i * CELL, j * CELL, (i + 1) * CELL, (j + 1) * CELL)
                if not piece.is_empty:
                    found.setdefault((i, j), []).append(_solid(piece))
    return {cell: _polygons(np.array(parts, dtype=object)) for cell, parts in found.items()}


def _whole(parts: np.ndarray):
    """一格里的几块合成一个图形。边挨着边的几块只是放在一起，在 GEOS 看来不合法，整个拿去放大或者相减，偶尔会悄悄丢掉其中一块：
    比对时就会报出并不存在的差异（盲测 12 号），也可能漏掉真的差异。"""
    together = shapely.multipolygons(parts)
    return together if shapely.is_valid(together) else _solve(shapely.union_all, parts)


def _cells(shape) -> dict[tuple[int, int], object]:
    """一个图形按格子切开。"""
    return {cell: _whole(parts) for cell, parts in _in_cells(_polygons(shape)).items() if len(parts)}


def _sound(parts: np.ndarray) -> np.ndarray:
    """沿直线切开的多边形，切口处有时自己碰到自己，整理成合法的。"""
    broken = ~shapely.is_valid(parts)
    return _polygons(np.array([*parts[~broken], *map(_solid, parts[broken])], dtype=object)) if broken.any() else parts


def _grown(shape, distance: float):
    """每边放大 distance。一块一块地放大再合起来，原因见 _whole()。"""
    return shapely.union_all(shapely.buffer(_sound(_polygons(shape)), distance, quad_segs=8))


def _each(operation, items) -> list:
    """每一格算一次，几格一起算。"""
    with ThreadPoolExecutor(3) as pool:
        return list(pool.map(operation, items))


def _solve(operation, *shapes):
    try:
        return operation(*shapes)
    except shapely.errors.GEOSException:  # 个别图形会让 GEOS 报拓扑错误，把坐标取整到 1 nm 再算
        return operation(*shapes, grid_size=1e-6)


def assemble(parts):
    """互不重叠的几块拼成一个图形。顶点不多时真正合并，块与块之间就没有缝；太多时只是放在一起。"""
    parts = _polygons(np.array(list(parts), dtype=object))
    return unary_union(list(parts)) if shapely.get_num_coordinates(parts).sum() <= BIG else shapely.multipolygons(parts)


def merge(shapes):
    """合并许多图形。"""
    shapes = _polygons(np.array(list(shapes), dtype=object))
    if len(shapes) <= MANY and shapely.get_num_coordinates(shapes).sum() <= BIG:
        return unary_union(list(shapes))
    return assemble(_each(lambda parts: _solve(shapely.union_all, parts), _in_cells(shapes).values()))


def subtract(a, b):
    """a 减去 b。"""
    if _big(a, b):
        other = _cells(b)
        return assemble(_each(lambda item: _solve(shapely.difference, item[1], other[item[0]]) if item[0] in other else item[1], _cells(a).items()))
    try:
        return a.difference(b)
    except shapely.errors.GEOSException:  # 切成小块逐块减就行
        pieces_of_a, pieces_of_b = _tiles(a), _tiles(b)
        tree = STRtree(pieces_of_b)
        return shapely.union_all([shapely.difference(p, shapely.union_all([pieces_of_b[k] for k in tree.query(p)]), grid_size=1e-6) for p in pieces_of_a])


def overlap(a, b):
    """a 与 b 重合的部分。"""
    if not _big(a, b):
        return a.intersection(b)
    mine, other = _cells(a), _cells(b)
    return assemble(_each(lambda cell: _solve(shapely.intersection, mine[cell], other[cell]), mine.keys() & other.keys()))


def beyond(a, b, distance: float):
    """a 里离 b 超过 distance 的部分，即 a 减去每边放大 distance 的 b，但快得多。"""
    return _beyond(a, b, distance)[0]


def _beyond(a, b, distance: float) -> tuple[object, float]:
    """(a 里离 b 超过 distance 的部分, a 减去 b 的面积)。

    两边几乎相同，相减以后只剩一些碎片。绝大多数碎片就贴着 b，用不着把 b 整个放大，只放大碎片旁边的几小块。
    """
    if _big(a, b):
        return _beyond_in_cells(_cells(a), _cells(b), distance)
    rest = subtract(a, b)
    if rest.is_empty or b.is_empty:
        return rest, rest.area
    parts = _polygons(rest)
    parts = parts[shapely.area(parts) > 0]
    tiles = _sound(_polygons(np.array(_tiles(b), dtype=object)))
    if not len(parts) or not len(tiles):
        return unary_union(list(parts)), rest.area
    near = STRtree(tiles).query(parts, predicate="dwithin", distance=distance)
    used, places = np.unique(near[1], return_inverse=True)
    grown = shapely.buffer(tiles[used], distance, quad_segs=8)
    covered = np.unique(near[0][shapely.covers(grown[places], parts[near[0]])])
    keep, around = np.setdiff1d(np.arange(len(parts)), covered), {}
    for part, k in zip(near[0], places):
        around.setdefault(part, []).append(k)
    return unary_union([subtract(parts[k], unary_union(list(grown[around[k]]))) if k in around else parts[k] for k in keep]), rest.area


def _beyond_in_cells(a: dict, b: dict, distance: float) -> tuple[object, float]:
    def one(cell: tuple[int, int]):
        i, j = cell
        rest = _solve(shapely.difference, a[cell], b[cell]) if cell in b else a[cell]
        if rest.is_empty:
            return rest, 0.0
        window = i * CELL - distance, j * CELL - distance, (i + 1) * CELL + distance, (j + 1) * CELL + distance  # 旁边几格挨着的部分也算
        near = [_clip(b[c], *window) for c in ((x, y) for x in (i - 1, i, i + 1) for y in (j - 1, j, j + 1)) if c in b]
        near = [_grown(shape, distance) for shape in near if not shape.is_empty]
        return _solve(shapely.difference, rest, shapely.union_all(near)) if near else rest, rest.area

    found = _each(one, a)
    return assemble(shape for shape, _ in found), sum(area for _, area in found)


def resolution(text: str) -> float:
    """这份 Gerber 的坐标最少差多少，mm。位数够多（到 0.1 mil 或 2 µm）时算 0，位数少的比较时要放宽。"""
    digits, unit = re.search(r"%FS[LTAI]*X\d(\d)", text[:8192]), re.search(r"%MO(IN|MM)", text[:8192])
    step = (25.4 if unit and unit[1] == "IN" else 1.0) / 10 ** int(digits[1]) if digits else 0.0
    return step if step > 0.003 else 0.0


def pieces(shape) -> list[Polygon]:
    """图形拆成一块块，大的在前，数值误差造成的碎片不要。"""
    return sorted((p for p in _polygons(shape) if p.area > NOISE), key=lambda p: -p.area)


# ---- 层 ----


@dataclass(frozen=True)
class LayerInfo:
    """要比对的一层。number 是铜层从顶层数起的序号，阻焊、锡膏层为 0。"""

    altium: int
    name: str
    kind: str  # copper / plane / solder / paste / silk
    number: int = 0

    @property
    def tolerance(self) -> float:
        return {"solder": MASK_TOLERANCE, "paste": MASK_TOLERANCE, "silk": SILK_TOLERANCE}.get(self.kind, COPPER_TOLERANCE)

    @property
    def title(self) -> str:
        if self.number:
            return f"第 {self.number} 层 {self.name}" + ("（内电层）" if self.kind == "plane" else "")
        return self.name


SILK_LAYERS = {33: "顶层丝印", 34: "底层丝印"}


def layer_list(board: Board) -> list[LayerInfo]:
    copper = [LayerInfo(l.id, l.name, "plane" if l.plane else "copper", n) for n, l in enumerate(board.layers, 1)]
    masks = [LayerInfo(n, name, "solder" if n in (37, 38) else "paste") for n, name in MASK_LAYERS.items()]
    return copper + masks + [LayerInfo(n, name, "silk") for n, name in SILK_LAYERS.items()]


def _negative(name: str, text: str) -> bool:
    return "TF.FilePolarity,Negative" in text[:8192] or re.search(r"\.GP\d+$", name, re.IGNORECASE) is not None


def copper_number(text: str) -> int:
    """铜层 Gerber 自己写明是从上往下第几层铜；没有写的为 0。"""
    match = re.search(r"TF\.FileFunction,Copper,L(\d+)|G04 Layer_Physical_Order=(\d+)\*", text[:8192])
    return int(match[1] or match[2]) if match else 0


def gerber_files(sources: Path | Sources, board: Board) -> dict[int, tuple[str, str]]:
    """目录、.zip 或读好的一组制造文件里，各层对应的 Gerber：Altium 层编号 → (文件名, 内容)。

    先看 X2 文件属性，再看 Altium 写在注释里的叠层次序，都没有时按扩展名：GTL、GBL、Gn（中间层）、GPn（内电层）、GTS 等。
    n 是从上往下数第几个中间层、第几个内电层，不是 Altium 内部的层编号。嘉立创EDA 的内层看文件名。
    """
    by_extension = {"GTL": TOP_LAYER, "GBL": BOTTOM_LAYER, "GTO": 33, "GBO": 34}
    for kind in (False, True):
        for n, layer in enumerate((l for l in board.layers[1:-1] if l.plane == kind), 1):
            by_extension[f"GP{n}" if kind else f"G{n}"] = layer.id
    found: dict[int, tuple[str, str]] = {}
    gerbers = sources.gerbers if isinstance(sources, Sources) else [(name, data.decode("latin-1")) for name, data in _iter_files(sources)]
    for name, text in gerbers:
        if not is_gerber(text):
            continue
        number, inner = copper_number(text), re.search(r"InnerLayer(\d+)\.G\d+$", name)
        number = number or (int(inner[1]) + 1 if inner else 0)
        role, legend = _role(name, text), re.search(r"TF\.FileFunction,Legend,(Top|Bot)", text[:8192])
        layer = (board.layers[number - 1].id if 0 < number <= len(board.layers) else role if role in MASK_LAYERS
                 else {"Top": 33, "Bot": 34}[legend[1]] if legend else by_extension.get(name.rsplit(".", 1)[-1].upper()))
        if layer is None:
            continue
        if layer in found:  # 一个文件夹里放着几套输出：用与板子同名的那一套，都不同名就用先看到的
            stem = Path(board.path).stem.lower()
            if name.rsplit(".", 1)[0].lower() != stem or found[layer][0].rsplit(".", 1)[0].lower() == stem:
                continue
        found[layer] = (name, text)
    return found


def gerber_shape(name: str, text: str, board: Board, offset: tuple[int, int], copper: bool = True, mirrored: bool = False):
    """一个 Gerber 文件的图形，换到 PcbDoc 的坐标系。mirrored：整套是左右镜像输出的，见 precheck.Sources。

    负片铜层用板框减去画出来的部分还原成铜。阻焊层在 X2 属性里也标着“负”，但画出来的就是开窗，不用反转。
    """
    shape = render(text, name)
    shape = affinity.translate(affinity.scale(shape, -1, 1, origin=(0, 0)) if mirrored else shape, mm(offset[0]), mm(offset[1]))
    return outline_shape(board).difference(shape) if copper and _negative(name, text) else shape


def _solid(shape):
    """轮廓来回画过、自己碰到自己的，整理成合法的面。"""
    return shape if shape.is_valid else make_valid(shape, method="structure", keep_collapsed=False)


def _ring(vertices) -> Polygon:
    return Polygon([(mm(x), mm(y)) for x, y in flatten(vertices)]) if encloses(vertices) else Polygon()


def outline_shape(board: Board):
    """板框围成的面。"""
    return _solid(_ring(board.outline))


def board_contours(board: Board) -> list[tuple[str, Polygon]]:
    """做板时要铣的轮廓：板框，加上板内开槽。轮廓照文件里的样子，板边上有来回画过的线时不是合法的面（盲测 D1、D24、D30）。"""
    found = [("板框", _ring(board.outline))]
    for r in board.regions:
        if r.cutout and encloses(r.outline):
            owner = board.components[r.component].designator if r.component is not None else None
            found.append((f"开槽{f'（{owner}）' if owner else ''}", _ring(r.outline)))
    return found


def gerber_lines(text: str, name: str, offset: tuple[int, int]):
    """轮廓层里画的线（不管线宽），换到 PcbDoc 的坐标系。"""
    lines: list = []
    render(text, name, lines)
    return affinity.translate(unary_union(lines), mm(offset[0]), mm(offset[1])) if lines else LineString()


def compare_contours(wanted: list[tuple[str, Polygon]], drawn) -> tuple[list[tuple[str, Polygon]], list, list[str], float]:
    """轮廓层里的线与应有的轮廓两个方向对照：(没画全的轮廓, 多出来的线, 画全了却没有围拢的轮廓, 最大偏差 mm)。

    比的是线，不是线围成的一块块：开槽伸出板边时线会交叉，围成的块和原来的轮廓不是一一对应的（盲测 D11）；
    板边上几条线没有正好接上时，又会围出几个看不见的小块（D30）。
    """
    rings = unary_union([shape.exterior for _, shape in wanted])
    near = drawn.buffer(OUTLINE_TOLERANCE)
    missing = [(name, shape) for name, shape in wanted if not shape.exterior.difference(near).is_empty]
    rest = drawn.difference(rings.buffer(OUTLINE_TOLERANCE))
    extra = list(getattr(linemerge(rest) if rest.geom_type == "MultiLineString" else rest, "geoms", [rest])) if not rest.is_empty else []
    faces, leaking = [*polygonize(drawn)], []
    for name, shape in wanted:  # 围拢了的，里面的每一块都不会越过它；有缺口的，会和外面连成一块
        inner, outer = (_solid(shape).buffer(d) for d in (-OUTLINE_TOLERANCE, OUTLINE_TOLERANCE))
        inside = [f for f in faces if f.intersects(inner)]
        if not any(name is n for n, _ in missing) and not (all(outer.covers(f) for f in inside) and inner.difference(unary_union(inside)).area < NOISE):
            leaking.append(name)
    return missing, extra, leaking, 0.0 if drawn.is_empty else drawn.hausdorff_distance(rings)


# ---- PcbDoc → 图形 ----


@dataclass(frozen=True)
class Primitive:
    """源文件里的一个图元在某一层上的图形。"""

    kind: str  # pads / vias / tracks / arcs / fills / regions / planes / texts，与 Board 里的列表同名
    index: int
    label: str
    net: str | None
    shape: Polygon = field(compare=False, repr=False)


def _placed(shape: str, size: tuple[float, float], radius: float, rotation: float, x: float, y: float) -> Polygon:
    """焊盘或开窗的图形。radius 是圆角半径，八边形的是四角各切掉多少。"""
    w, h = size
    if shape == "round":
        r = min(w, h) / 2
        body = (Point(0, 0) if w == h else LineString([(r - w / 2, r - h / 2), (w / 2 - r, h / 2 - r)])).buffer(r, quad_segs=SEGMENTS)
    elif shape == "octagon":
        c = radius
        body = Polygon([(-w / 2 + c, -h / 2), (w / 2 - c, -h / 2), (w / 2, -h / 2 + c), (w / 2, h / 2 - c), (w / 2 - c, h / 2), (-w / 2 + c, h / 2), (-w / 2, h / 2 - c), (-w / 2, -h / 2 + c)])
    else:
        r = min(radius, w / 2 - 1e-6, h / 2 - 1e-6) if shape == "rounded_rect" else 0
        body = box(r - w / 2, r - h / 2, w / 2 - r, h / 2 - r)
        body = body.buffer(r, quad_segs=SEGMENTS) if r > 0 else body
    return affinity.translate(affinity.rotate(body, rotation, origin=(0, 0)) if rotation % 360 else body, x, y)


def pad_copper(board: Board, p, layer: int, unit: float = mm(1)) -> Polygon:
    """焊盘在某一铜层上的铜皮，或者画在丝印等层上的“焊盘”在那一层上的图形。unit 是一个内部单位换算成多少，默认 mm。

    自定义形状的就是另存的那块区域，基本形状伸出去的部分不画（盲测 D25）。
    """
    own = [s for side, k in p.custom if side == layer and (s := copper_shape("regions", board.regions[k], unit, SEGMENTS)) is not None]
    if own:
        return unary_union(own)
    side = TOP_LAYER if p.graphic else layer
    shape, size, radius = p.on_side(side)
    return _placed(shape, (size[0] * unit, size[1] * unit), radius * unit, p.rotation, *(v * unit for v in p.centre(side)))


def window_shape(board: Board, w, unit: float = mm(1)) -> Polygon:
    """一个焊盘或过孔的开窗（masks.Window）的形状。"""
    if w.custom is not None:
        return pad_copper(board, board.pads[w.index], w.custom, unit).buffer(w.expansion * unit, quad_segs=SEGMENTS)
    return _placed(w.shape, (w.width * unit, w.height * unit), w.radius * unit, w.rotation, w.x * unit, w.y * unit)


def owner(board: Board, kind: str, obj) -> str:
    """一个源图元叫什么：焊盘带位号，其余的按类别和序号。"""
    names = {"tracks": "走线", "arcs": "圆弧", "fills": "填充", "regions": "铜皮", "vias": "过孔", "texts": "文字"}
    if kind == "pads":
        return f"焊盘 {board.components[obj.component].designator if obj.component is not None else '自由焊盘'}.{obj.name}"
    if getattr(obj, "dimension", False):
        return "尺寸标注"
    return f"{names[kind]} #{obj.index + 1}"


class Source:
    """PcbDoc 的读取结果在每一层上应有的图形。"""

    def __init__(self, board: Board) -> None:
        self.board = board
        self.masks = Masks(board)
        self._primitives: dict[int, list[Primitive]] = {}
        self._trees: dict[int, STRtree] = {}
        self._texts: dict[int, object] = {}
        self._drilled: dict[int, STRtree] = {}

    def _owner(self, kind: str, obj) -> str:
        return owner(self.board, kind, obj)

    def _drawn(self, layer: int) -> Iterator[Primitive]:
        """直接画在这一层上的走线、圆弧、填充、区域，以及画在丝印等层上的“焊盘”。"""
        b = self.board
        for p in b.pads:
            if p.graphic and p.layer == layer and not p.covered:
                yield Primitive("pads", p.index, self._owner("pads", p), None, pad_copper(b, p, layer))
        for kind in ("tracks", "arcs", "fills", "regions"):
            for obj in getattr(b, kind):
                if obj.layer == layer and not obj.keepout and getattr(obj, "pad", None) is None:
                    shape = copper_shape(kind, obj, mm(1), SEGMENTS)
                    if shape is not None:
                        net = b.region_net(obj) if kind == "regions" else obj.net
                        yield Primitive(kind, obj.index, self._owner(kind, obj), b.net_name(net), shape)
        for t in b.texts:
            if t.layer == layer and (shape := drawn_shape(b, t)) is not None:
                yield Primitive("texts", t.index, self._owner("texts", t), None, affinity.scale(shape, mm(1), mm(1), origin=(0, 0)))

    def primitives(self, layer: int) -> list[Primitive]:
        if layer not in self._primitives:
            build = (self._mask if layer in MASK_LAYERS else self._drawn if layer in SILK_LAYERS
                     else self._plane if any(l.id == layer and l.plane for l in self.board.layers) else self._signal)
            self._primitives[layer] = [p for p in build(layer) if not p.shape.is_empty]
        return self._primitives[layer]

    def _signal(self, layer: int) -> Iterator[Primitive]:
        b = self.board
        for p in b.pads:
            if p.layer not in (layer, MULTI_LAYER) or layer in p.hidden:
                continue
            yield Primitive("pads", p.index, self._owner("pads", p), b.net_name(p.net), pad_copper(b, p, layer))
        for v in b.vias:
            if layer in v.hidden or not v.passes(layer):
                continue
            yield Primitive("vias", v.index, self._owner("vias", v), b.net_name(v.net), Point(mm(v.x), mm(v.y)).buffer(mm(v.on_layer(layer)) / 2, quad_segs=SEGMENTS))
        yield from self._drawn(layer)

    def _plane(self, layer: int) -> Iterator[Primitive]:
        for k, piece in enumerate(solve_plane(self.board, layer, Notes()).pieces):
            rings = [[(x * 0.0254, y * 0.0254) for x, y in ring.polyline()] for ring in (piece.outline, *piece.holes)]
            shape = Polygon(rings[0], rings[1:])
            yield Primitive("planes", k, f"内电层铜皮 #{k + 1}", piece.net, _solid(shape))

    def _mask(self, layer: int) -> Iterator[Primitive]:
        b = self.board
        for w in self.masks.windows():
            if w.layer == layer:
                kind = f"{w.kind}s"
                obj = getattr(b, kind)[w.index]
                yield Primitive(kind, w.index, self._owner(kind, obj), b.net_name(obj.net), window_shape(b, w))
        yield from self._drawn(layer)
        for kind in ("tracks", "arcs", "fills", "regions"):
            for obj in getattr(b, kind):
                for number, e in self.masks.on_copper(kind, obj):
                    if number == layer:
                        shapes = (copper_shape(kind, part, mm(1), SEGMENTS) for part in grown(obj, e))
                        yield from (Primitive(kind, obj.index, self._owner(kind, obj), None, shape) for shape in shapes if shape is not None)

    def drilled(self, layer: int, shape) -> bool:
        """这一小块铜是不是整个在孔里。会被钻掉，有没有都一样。"""
        if layer not in self._drilled:
            from .connectivity import holes_from_board

            self._drilled[layer] = STRtree([h.shape(HOLE_EDGE) for h in holes_from_board(self.board) if h.passes(layer)])
        return len(self._drilled[layer].query(shape, predicate="within")) > 0

    def arc_edges(self, layer: int, margin: float):
        """这一层上全部圆弧的边，往两边各加宽 margin：圆弧图元，以及区域轮廓里的圆弧。"""
        found = []
        for a in self.board.arcs:
            if a.layer == layer and not a.keepout and a.width > 0:
                band = copper_shape("arcs", a, mm(1), SEGMENTS)
                found.append(band.boundary.buffer(margin))
        for r in self.board.regions:
            if r.layer == layer and not r.keepout:
                for v, w in zip(r.outline, (*r.outline[1:], *r.outline[:1])):
                    if v.arc:
                        found.append(LineString([(mm(x), mm(y)) for x, y in flatten((v, w))[:-1]] + [(mm(w.x), mm(w.y))]).buffer(margin))
        return unary_union(found)

    def square_corners(self, layer: int):
        """客户端放大开窗时把尖角做成圆角，半径等于扩展量，圆弧正好从焊盘的角外面绕过去，不会盖住焊盘。这里给出因此可以少掉的部分。"""
        found = [w for w in self.masks.windows() if w.layer == layer and w.shape in ("rect", "octagon") and w.expansion > 0 and w.custom is None]
        if not found:
            return Polygon()
        cut = lambda w, e: w.radius * (1 - 2 * e * w.expansion / min(w.width, w.height)) if w.shape == "octagon" else 0
        pads, windows = ([_placed(w.shape, (mm(w.width - 2 * e * w.expansion), mm(w.height - 2 * e * w.expansion)), mm(cut(w, e)), w.rotation, mm(w.x), mm(w.y)) for w in found] for e in (1, 0))
        return unary_union(list(shapely.difference(windows, shapely.buffer(pads, [mm(w.expansion) for w in found], quad_segs=SEGMENTS))))

    def artwork(self, layer: int):
        return merge([p.shape for p in self.primitives(layer)])

    def texts(self, layer: int):
        """这一层上文字占的地方，只宽不窄：两边字体不同，文字的笔画对不上是正常的。"""
        if layer not in self._texts:
            self._texts[layer] = unary_union([p.shape for p in self.text_areas(layer)])
        return self._texts[layer]

    def text_areas(self, layer: int) -> Iterator[Primitive]:
        for t in self.board.texts:
            if t.layer == layer and self.board.shown(t) and drawn_shape(self.board, t) is None:
                h, lines, (width, height) = mm(t.height), wrapped(self.board, t).splitlines(), map(mm, t.box)
                size = text_size(t)[0] * 0.0254  # 客户端的字号；每个字最多占这么宽（汉字），字母约 0.65
                wide = max(sum(1.0 if ord(ch) > 0x2E7F else 0.72 for ch in line) for line in lines) * size
                high = size * (len(lines) - 1) + h
                column, row = divmod(t.justification - 1, 3) if t.framed else (0, 2)  # 文字框里的字按对齐方式摆放，可能超出框
                left, up = (width - wide) * column / 2, (height - high) * (2 - row) / 2
                area = box(min(0, left) - 0.5 * h, min(0, up) - max(0.5 * h, 0.4 * size), max(width, left + wide) + 0.5 * h, max(height, up + high) + 0.6 * h)  # 下划线低到字号的三分之一
                area = affinity.scale(area, -1, 1, origin=(0, 0)) if t.mirrored else area
                yield Primitive("texts", t.index, self._owner("texts", t), None, affinity.translate(affinity.rotate(area, t.rotation, origin=(0, 0)), mm(t.x), mm(t.y)))

    def letters(self, layer: int) -> list[tuple[object, float]]:
        """照字形画的字：图形，和笔画的边允许差多少 mm。

        原厂文件把大号字的曲线拆得较粗，或者用了另一版的同名字体，个别符号差几十微米（验收 V7、V12、V18）。允许差字高的 3%，最多 0.15 mm。
        """
        drawn = ((t, drawn_shape(self.board, t)) for t in self.board.texts if t.layer == layer and self.board.shown(t))
        return [(affinity.scale(shape, mm(1), mm(1), origin=(0, 0)), min(0.15, 0.03 * mm(t.height))) for t, shape in drawn if shape is not None and not shape.is_empty]

    def silk_clip(self, layer: int, openings):
        """客户端导出丝印时会剪掉压在同一面焊盘、过孔和阻焊开窗上的部分，盖了油的过孔也剪。"""
        side = TOP_LAYER if layer == 33 else BOTTOM_LAYER
        return unary_union([openings, *(p.shape for p in self.primitives(side) if p.kind in ("pads", "vias"))])

    def near(self, layer: int, shape, distance: float) -> list[Primitive]:
        """这一层上离 shape 不到 distance 的图元。"""
        items = self.primitives(layer)
        if layer not in self._trees:
            self._trees[layer] = STRtree([p.shape for p in items])
        return [items[k] for k in sorted(self._trees[layer].query(shape, predicate="dwithin", distance=distance))]

    def locate(self, layer: int, shape, limit: int = 3) -> list[Primitive]:
        """差异落在哪几个图元上：先取盖住它的，按重叠面积排；没有时取 0.2 mm 内最近的一个。"""
        near = self.near(layer, shape, 0.2)
        over = sorted(((p.shape.intersection(shape).area, k, p) for k, p in enumerate(near)), key=lambda t: (-t[0], t[1]))
        hit = [p for area, _, p in over if area > NOISE][:limit]
        return hit or sorted(near, key=lambda p: p.shape.distance(shape))[:1]


# ---- 比较 ----


@dataclass
class Difference:
    """一处差异。side：missing 是参照有、客户端没有，extra 反过来。"""

    side: str
    shape: Polygon
    cause: str = "conversion"  # conversion 转换或客户端造成 / moved 器件不在原来的位置 / source 与 PcbDoc 的读取结果一致、但与原厂文件不同
    sources: list[Primitive] = field(default_factory=list)

    @property
    def area(self) -> float:
        return self.shape.area


@dataclass
class LayerResult:
    info: LayerInfo
    reference: object
    client: object
    differences: list[Difference]
    corners: int = 0  # 直角开窗做成圆角的缺口数
    text_area: float = 0.0  # 文字范围里对不上的面积，mm²。两边字体不同，不算差异
    clipped: float = 0.0  # 丝印压在焊盘、过孔和开窗上、被客户端剪掉的面积，mm²。实际做板时那里也不印丝印
    deviation: float = 0.0  # 两边不重合的总面积，mm²
    drilled: int = 0  # 整个在孔里、会被钻掉的铜有几处，不在 differences 里


THREAD = 0.002  # mm：单独一条铜比它还细，哪种工艺都做不出来


def _without_threads(shape):
    """去掉单独的细丝：宽度写成 0 的焊盘，客户端会画出 1 µm 宽的一条，原厂文件里没有（验收 V20）。"""
    parts = _polygons(shape)
    if not len(parts):
        return shape
    thin = 2 * shapely.area(parts) < THREAD * shapely.length(parts)  # 细长条的面积除以半个周长，就是宽度
    return assemble(parts[~thin]) if thin.any() else shape


def compare_layer(info: LayerInfo, reference, client, text_area=None, clip=None, slack: float = 0.0, corners=None) -> LayerResult:
    """text_area：文字占的地方，单独统计。clip：客户端导出丝印时会剪掉的地方（焊盘、过孔、阻焊开窗），不比。slack：参照的坐标位数少，容差要多放宽多少。
    corners：直角开窗做成圆角可以少掉的部分，见 Source.square_corners()。"""
    clipped, tolerance = 0.0, info.tolerance + slack
    reference, client = _without_threads(reference), _without_threads(client)
    if clip is not None:
        clipped = subtract(overlap(reference, clip), client).area
        reference, client = subtract(reference, clip), subtract(client, clip)
    result = LayerResult(info, reference, client, [], clipped=clipped)
    for side, (shape, apart) in (("missing", _beyond(reference, client, tolerance)), ("extra", _beyond(client, reference, tolerance))):
        result.deviation += apart
        if text_area is not None and not text_area.is_empty:
            result.text_area += shape.intersection(text_area).area
            shape = subtract(shape, text_area)
        if side == "missing" and corners is not None and not corners.is_empty:
            rest = beyond(shape, corners, tolerance)
            result.corners = len(pieces(shape)) - len(pieces(rest))
            shape = rest
        result.differences += [Difference(side, p) for p in pieces(shape)]
    return result


@dataclass(frozen=True)
class Motion:
    """器件不在原来的位置：绕 centre 转 angle 度，再平移 (dx, dy)。单位 mm。"""

    designator: str
    dx: float
    dy: float
    angle: float
    centre: tuple[float, float]

    def __call__(self, shape):
        return affinity.translate(affinity.rotate(shape, self.angle, origin=self.centre), self.dx, self.dy)


def explain(result: LayerResult, source: Source, against_fab: bool, motions: dict[int, Motion] | None = None) -> None:
    """给每处差异找出对应的源图元，并归因。motions：不在原来位置的器件（序号 → 怎么动的）。

    器件挪走以后，新位置上多出来的图形压着的是别的器件，只看重叠会错怪它们，所以先看是不是挪过来的器件自己的。
    """
    layer, motions = result.info.altium, motions or {}
    mover = lambda p: motions.get(getattr(getattr(source.board, p.kind, None)[p.index], "component", None)) if p.kind != "planes" else None
    # 客户端给的坐标只到 0.1 mil，放宽到这一层的容差
    arrived = [replace(p, shape=move(p.shape).buffer(result.info.tolerance)) for p in (*source.primitives(layer), *source.text_areas(layer)) if (move := mover(p))] if motions else []
    for d in result.differences:
        if d.side == "extra" and arrived:
            over = sorted(((p.shape.intersection(d.shape).area, k) for k, p in enumerate(arrived) if p.shape.intersects(d.shape)), key=lambda t: (-t[0], t[1]))
            if sum(area for area, _ in over) > d.area / 2:
                d.sources, d.cause = [arrived[k] for area, k in over if area > NOISE][:3], "moved"
                continue
        d.sources = source.locate(layer, d.shape)
        if d.side == "missing" and d.sources and mover(d.sources[0]):
            d.cause = "moved"
            continue
        if against_fab and result.info.kind != "plane":  # 内电层的铜皮由本程序推算，不能拿它给自己作证
            expected = unary_union([p.shape for p in source.near(layer, d.shape, 0.1)])
            covered = expected.intersection(d.shape).area > d.area / 2
            d.cause = "source" if covered == (d.side == "extra") else "conversion"


def joined(copper, holes: list) -> list[bool]:
    """每个孔有没有接在内电层的整片铜上：孔壁外 25 µm 处的一圈里，有没有属于整片铜的部分。holes 见 connectivity.Hole。"""
    planes = [p for p in pieces(copper) if max(p.bounds[2] - p.bounds[0], p.bounds[3] - p.bounds[1]) > PLANE_SIZE]
    if not planes or not holes:
        return [False] * len(holes)
    # 沿每圈取 72 个点一次判断完。最细的散热连线也有几度宽，不会漏
    share = np.linspace(0, 1, 72, endpoint=False)
    points = shapely.line_interpolate_point(np.array([h.shape(COPPER_TOLERANCE).exterior for h in holes])[:, None], share[None, :], normalized=True)
    inside = np.zeros(points.shape, dtype=bool)
    shapely.prepare(planes)
    for plane in planes:
        inside |= shapely.contains_xy(plane, shapely.get_x(points), shapely.get_y(points))
    return [bool(n >= 2) for n in inside.sum(axis=1)]
