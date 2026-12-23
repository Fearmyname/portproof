"""逐层比对：把制造文件还原成图形，再与参照相减。

参照有两种。有原厂制造文件时用它，两边都是制造文件，不经过本项目的读取器，读取器出错也会露出来；
没有时由 PcbDoc 的读取结果推出每一层应有的铜皮和开窗。后者还用来把差异定位到具体的走线、焊盘。

坐标一律换到 PcbDoc 的坐标系，单位 mm。
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import shapely
from shapely import affinity, make_valid
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from .eprj3 import text_size
from .gerber import GerberError, _commands, _evaluate, is_gerber
from .ir import BOTTOM_LAYER, MULTI_LAYER, TOP_LAYER, Board, arc_step, encloses, flatten, from_mm, mm
from .masks import Masks, grown
from .notes import Notes
from .planes import solve_plane
from .precheck import MASK_LAYERS, _iter_files, _role
from .shapes import copper_shape

COPPER_TOLERANCE = 0.025  # mm：一边的铜超出另一边这么多才算差异
MASK_TOLERANCE = 0.01  # mm：阻焊、锡膏层更严
SILK_TOLERANCE = 0.05  # mm：丝印
OUTLINE_TOLERANCE = 0.02  # mm：板框和板内开槽的轮廓
CORNER_SIZE = 0.08  # mm：客户端把直角开窗的四角做成圆角，每角少掉的一块不会比它大（扩展 4 mil 时约 0.06 mm），也比最窄的焊盘小
PLANE_SIZE = 10  # mm：外接矩形的长边超过它才算内电层的整片铜，免得把断开的焊盘自己那一圈也算作接着
SEGMENTS = 12  # 四分之一圆的段数：0.5 mm 的圆，弦与弧最多差 1 µm
NOISE = 1e-5  # mm²，小于它的碎片是数值误差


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
    macros, apertures, unit, decimals = {}, {}, 1.0, 5
    current = None
    x = y = 0.0
    mode, operation, dark, region = 1, 2, True, False
    contour: list = []
    shapes: list = []
    strokes: dict = {}
    result = Polygon()

    def flush():
        nonlocal result, shapes, strokes
        for diameter, lines in strokes.items():
            shapes.append(unary_union([LineString(s) if len(set(s)) > 1 else Point(s[0]) for s in lines]).buffer(diameter / 2, quad_segs=SEGMENTS))
        if shapes:
            merged = unary_union(shapes)
            result = result.union(merged) if dark else result.difference(merged)
        shapes, strokes = [], {}

    def close():
        nonlocal contour
        if len(contour) > 3:
            polygon = Polygon(contour)
            # 带孔的铜皮常用零宽的缝把孔并进外轮廓。默认的修复方法在两条缝重合时会算错，要用 structure
            shapes.append(polygon if polygon.is_valid else make_valid(polygon, method="structure", keep_collapsed=False))
        contour = []

    for kind, word in _commands(text, name):
        if kind == "ext":
            if word.startswith("AM"):
                parts = [p for p in word[2:].split("*") if p]
                macros[parts[0]] = [p.split(",") for p in parts[1:]]
                continue
            for command in word.split("*"):
                if command.startswith("FS"):
                    decimals = int(re.search(r"X\d(\d)", command)[1])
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
        value = {k: int(v) * unit / 10**decimals for k, v in re.findall(r"([XYIJ])([-+]?\d+)", word)}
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


def pieces(shape) -> list[Polygon]:
    """图形拆成一块块，大的在前，数值误差造成的碎片不要。"""
    return sorted((p for p in getattr(shape, "geoms", [shape]) if p.geom_type == "Polygon" and p.area > NOISE), key=lambda p: -p.area)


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


def gerber_files(path: Path, board: Board) -> dict[int, tuple[str, str]]:
    """目录或 .zip 里各层对应的 Gerber：Altium 层编号 → (文件名, 内容)。

    先看 X2 文件属性，没有时按扩展名：GTL、GBL、Gn（中间层）、GPn（内电层）、GTS 等；嘉立创EDA 的内层看文件名。
    """
    by_extension = {"GTL": TOP_LAYER, "GBL": BOTTOM_LAYER, "GTO": 33, "GBO": 34}
    for layer in board.layers[1:-1]:
        by_extension[f"GP{layer.id - 38}" if layer.plane else f"G{layer.id - 1}"] = layer.id
    found: dict[int, tuple[str, str]] = {}
    for name, data in _iter_files(path):
        text = data.decode("latin-1")
        if not is_gerber(text):
            continue
        function = re.search(r"TF\.FileFunction,Copper,L(\d+)", text[:8192])
        inner = re.search(r"InnerLayer(\d+)\.G\d+$", name)
        number = int(function[1]) if function else int(inner[1]) + 1 if inner else 0
        role, legend = _role(name, text), re.search(r"TF\.FileFunction,Legend,(Top|Bot)", text[:8192])
        layer = (board.layers[number - 1].id if 0 < number <= len(board.layers) else role if role in MASK_LAYERS
                 else {"Top": 33, "Bot": 34}[legend[1]] if legend else by_extension.get(name.rsplit(".", 1)[-1].upper()))
        if layer is None:
            continue
        if layer in found:
            raise GerberError(f"同一层有两个 Gerber 文件：{found[layer][0]}、{name}")
        found[layer] = (name, text)
    return found


def gerber_shape(name: str, text: str, board: Board, offset: tuple[int, int], copper: bool = True):
    """一个 Gerber 文件的图形，换到 PcbDoc 的坐标系。

    负片铜层用板框减去画出来的部分还原成铜。阻焊层在 X2 属性里也标着“负”，但画出来的就是开窗，不用反转。
    """
    shape = affinity.translate(render(text, name), mm(offset[0]), mm(offset[1]))
    return outline_shape(board).difference(shape) if copper and _negative(name, text) else shape


def outline_shape(board: Board) -> Polygon:
    return Polygon([(mm(x), mm(y)) for x, y in flatten(board.outline)]) if encloses(board.outline) else Polygon()


def board_contours(board: Board) -> list[tuple[str, Polygon]]:
    """做板时要铣的轮廓：板框，加上板内开槽。"""
    found = [("板框", outline_shape(board))]
    for r in board.regions:
        if r.cutout and encloses(r.outline):
            owner = board.components[r.component].designator if r.component is not None else None
            found.append((f"开槽{f'（{owner}）' if owner else ''}", Polygon([(mm(x), mm(y)) for x, y in flatten(r.outline)])))
    return found


def gerber_contours(text: str, name: str, offset: tuple[int, int]) -> list[Polygon]:
    """轮廓层里线条围成的各个封闭图形，换到 PcbDoc 的坐标系。"""
    lines: list = []
    render(text, name, lines)
    found = [Polygon(p.exterior) for p in polygonize(unary_union(lines))] if lines else []
    return [affinity.translate(p, mm(offset[0]), mm(offset[1])) for p in found]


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
    """焊盘或开窗的图形。"""
    w, h = size
    if shape == "round":
        r = min(w, h) / 2
        body = (Point(0, 0) if w == h else LineString([(r - w / 2, r - h / 2), (w / 2 - r, h / 2 - r)])).buffer(r, quad_segs=SEGMENTS)
    elif shape == "octagon":
        c = min(w, h) / 4
        body = Polygon([(-w / 2 + c, -h / 2), (w / 2 - c, -h / 2), (w / 2, -h / 2 + c), (w / 2, h / 2 - c), (w / 2 - c, h / 2), (-w / 2 + c, h / 2), (-w / 2, h / 2 - c), (-w / 2, -h / 2 + c)])
    else:
        r = min(radius, w / 2 - 1e-6, h / 2 - 1e-6) if shape == "rounded_rect" else 0
        body = box(r - w / 2, r - h / 2, w / 2 - r, h / 2 - r)
        body = body.buffer(r, quad_segs=SEGMENTS) if r > 0 else body
    return affinity.translate(affinity.rotate(body, rotation, origin=(0, 0)) if rotation % 360 else body, x, y)


def owner(board: Board, kind: str, obj) -> str:
    """一个源图元叫什么：焊盘带位号，其余的按类别和序号。"""
    names = {"tracks": "走线", "arcs": "圆弧", "fills": "填充", "regions": "铜皮", "vias": "过孔", "texts": "文字"}
    if kind == "pads":
        return f"焊盘 {board.components[obj.component].designator if obj.component is not None else '自由焊盘'}.{obj.name}"
    return f"{names[kind]} #{obj.index + 1}"


class Source:
    """PcbDoc 的读取结果在每一层上应有的图形。"""

    def __init__(self, board: Board) -> None:
        self.board = board
        self.masks = Masks(board)
        self._primitives: dict[int, list[Primitive]] = {}
        self._trees: dict[int, STRtree] = {}

    def _owner(self, kind: str, obj) -> str:
        return owner(self.board, kind, obj)

    def _drawn(self, layer: int) -> Iterator[Primitive]:
        """直接画在这一层上的走线、圆弧、填充、区域。"""
        b = self.board
        for kind in ("tracks", "arcs", "fills", "regions"):
            for obj in getattr(b, kind):
                if obj.layer == layer and not obj.keepout:
                    shape = copper_shape(kind, obj, mm(1), SEGMENTS)
                    if shape is not None:
                        net = b.region_net(obj) if kind == "regions" else obj.net
                        yield Primitive(kind, obj.index, self._owner(kind, obj), b.net_name(net), shape)

    def primitives(self, layer: int) -> list[Primitive]:
        if layer not in self._primitives:
            build = self._mask if layer in MASK_LAYERS else self._plane if any(l.id == layer and l.plane for l in self.board.layers) else self._signal
            self._primitives[layer] = [p for p in build(layer) if not p.shape.is_empty]
        return self._primitives[layer]

    def _signal(self, layer: int) -> Iterator[Primitive]:
        b = self.board
        for p in b.pads:
            if p.layer != layer and p.layer != MULTI_LAYER and p.hole <= 0:
                continue
            shape, size, radius = p.on_side(layer)
            if layer not in (TOP_LAYER, BOTTOM_LAYER) and p.size_mid != (0, 0):
                shape, size = p.shape_mid or shape, p.size_mid
            yield Primitive("pads", p.index, self._owner("pads", p), b.net_name(p.net), _placed(shape, (mm(size[0]), mm(size[1])), mm(radius), p.rotation, mm(p.x), mm(p.y)))
        for v in b.vias:
            yield Primitive("vias", v.index, self._owner("vias", v), b.net_name(v.net), Point(mm(v.x), mm(v.y)).buffer(mm(v.diameter) / 2, quad_segs=SEGMENTS))
        yield from self._drawn(layer)

    def _plane(self, layer: int) -> Iterator[Primitive]:
        for k, piece in enumerate(solve_plane(self.board, layer, Notes()).pieces):
            rings = [[(x * 0.0254, y * 0.0254) for x, y in ring.polyline()] for ring in (piece.outline, *piece.holes)]
            shape = Polygon(rings[0], rings[1:])
            yield Primitive("planes", k, f"内电层铜皮 #{k + 1}", piece.net, shape if shape.is_valid else make_valid(shape))

    def _mask(self, layer: int) -> Iterator[Primitive]:
        b = self.board
        for w in self.masks.windows():
            if w.layer == layer:
                kind = f"{w.kind}s"
                obj = getattr(b, kind)[w.index]
                yield Primitive(kind, w.index, self._owner(kind, obj), b.net_name(obj.net), _placed(w.shape, (mm(w.width), mm(w.height)), mm(w.radius), w.rotation, mm(w.x), mm(w.y)))
        yield from self._drawn(layer)
        for kind in ("tracks", "arcs", "fills", "regions"):
            for obj in getattr(b, kind):
                for number, e in self.masks.on_copper(kind, obj):
                    if number == layer:
                        for part in grown(obj, e) if kind == "regions" else [obj]:
                            shape = copper_shape(kind, part, mm(1), SEGMENTS)
                            if shape is not None:
                                shape = shape if kind == "regions" or not e else shape.buffer(mm(e), join_style="mitre" if kind == "fills" else "round")
                                yield Primitive(kind, obj.index, self._owner(kind, obj), None, shape)

    def artwork(self, layer: int):
        return unary_union([p.shape for p in self.primitives(layer)])

    def texts(self, layer: int):
        """这一层上文字占的地方，只宽不窄：两边字体不同，文字的笔画对不上是正常的。"""
        return unary_union([p.shape for p in self.text_areas(layer)])

    def text_areas(self, layer: int) -> Iterator[Primitive]:
        for t in self.board.texts:
            if t.layer == layer and t.text.strip():
                h, lines = mm(t.height), t.text.splitlines()
                size = text_size(t)[0] * 0.0254  # 客户端的字号；每个字最多占这么宽（汉字），字母约 0.65
                wide = max(sum(1.0 if ord(ch) > 0x2E7F else 0.72 for ch in line) for line in lines) * size
                height = max(mm(t.box[1]), size * (len(lines) - 1) + h)
                area = box(-0.5 * h, -0.5 * h, max(mm(t.box[0]), wide) + 0.5 * h, height + 0.6 * h)
                area = affinity.scale(area, -1, 1, origin=(0, 0)) if t.mirrored else area
                yield Primitive("texts", t.index, self._owner("texts", t), None, affinity.translate(affinity.rotate(area, t.rotation, origin=(0, 0)), mm(t.x), mm(t.y)))

    def silk_clip(self, layer: int, openings):
        """客户端导出丝印时会剪掉压在同一面焊盘、过孔和阻焊开窗上的部分，盖了油的过孔也剪。"""
        side = TOP_LAYER if layer == 33 else BOTTOM_LAYER
        return unary_union([openings, *(p.shape for p in self.primitives(side) if p.kind in ("pads", "vias"))])

    def locate(self, layer: int, shape, limit: int = 3) -> list[Primitive]:
        """差异落在哪几个图元上：先取盖住它的，按重叠面积排；没有时取 0.2 mm 内最近的一个。"""
        items = self.primitives(layer)
        if not items:
            return []
        if layer not in self._trees:
            self._trees[layer] = STRtree([p.shape for p in items])
        near = [items[k] for k in self._trees[layer].query(shape.buffer(0.2))]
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

    @property
    def deviation(self) -> float:
        """两边不重合的总面积，mm²。"""
        return self.reference.symmetric_difference(self.client).area


def compare_layer(info: LayerInfo, reference, client, text_area=None, clip=None) -> LayerResult:
    """text_area：文字占的地方，单独统计。clip：客户端导出丝印时会剪掉的地方（焊盘、过孔、阻焊开窗），不比。"""
    clipped = 0.0
    if clip is not None:
        clipped = reference.intersection(clip).difference(client).area
        reference, client = reference.difference(clip), client.difference(clip)
    result = LayerResult(info, reference, client, [], clipped=clipped)
    for side, shape in (("missing", reference.difference(client.buffer(info.tolerance))), ("extra", client.difference(reference.buffer(info.tolerance)))):
        if text_area is not None and not text_area.is_empty:
            result.text_area += shape.intersection(text_area).area
            shape = shape.difference(text_area)
        for p in pieces(shape):
            x0, y0, x1, y1 = p.bounds
            if side == "missing" and info.kind in ("solder", "paste") and max(x1 - x0, y1 - y0) <= CORNER_SIZE:
                result.corners += 1
            else:
                result.differences.append(Difference(side, p))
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
            expected = unary_union([p.shape for p in source.primitives(layer) if p.shape.distance(d.shape) < 0.1])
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
