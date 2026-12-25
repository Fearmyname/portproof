"""从铜皮重建连通性：哪些引脚实际连在一起。

只用各层的铜皮和孔，不看文件里写的网络名。同一层上连成一片的铜是一个节点，金属化孔把它碰到的各层铜连起来，盲孔、埋孔只连经过的那几层。
两份制造文件各算一遍，再比较引脚的分组，就知道转换有没有弄断或短接什么。
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely import box
from shapely.geometry import LineString, Point
from shapely.strtree import STRtree

from .ir import MULTI_LAYER, Board, mm
from .precheck import Sources, drill_layers
from .shapes import polygons_in

_CONTACT = 0.005  # mm：孔壁往里收这么多再判断碰没碰到铜，避免只在边上相切也算
_DUST = 1e-5  # mm²：比它小的不算铜
_JOIN = 0.001  # mm：相距不到两倍这个数的铜算连着。有的图形刚好边贴着边（例如拼出来的天线），差一点舍入就断开了


@dataclass(frozen=True)
class Hole:
    """一个孔，单位 mm。圆孔的两个端点相同。"""

    start: tuple[float, float]
    end: tuple[float, float]
    diameter: float
    plated: bool
    layers: tuple[int, ...] = ()  # 盲孔、埋孔经过的铜层；贯穿各层的为空，见 ir.Via.layers

    def passes(self, layer: int) -> bool:
        return not self.layers or layer in self.layers

    def shape(self, grow: float = 0.0):
        axis = LineString([self.start, self.end]) if self.start != self.end else Point(self.start)
        return axis.buffer(self.diameter / 2 + grow, quad_segs=12)


def holes_from_drills(board: Board, sources: Sources, offset: tuple[int, int]) -> list[Hole]:
    """钻孔文件里的全部孔，换到 PcbDoc 的坐标系。没有写明是否金属化的按金属化算。"""
    dx, dy = mm(offset[0]), mm(offset[1])
    out = []
    for hit, layers in ((h, layers) for d, layers in zip(sources.drills, drill_layers(board, sources, offset)) for h in d.hits):
        ends = sorted([(mm(hit.x) + dx, mm(hit.y) + dy), (mm(hit.end[0]) + dx, mm(hit.end[1]) + dy)] if hit.is_slot else [(mm(hit.x) + dx, mm(hit.y) + dy)] * 2)
        out.append(Hole(*ends, mm(hit.diameter), hit.plated is not False, layers))
    return out


def holes_from_board(board: Board) -> list[Hole]:
    out = [Hole((mm(v.x), mm(v.y)), (mm(v.x), mm(v.y)), mm(v.hole), True, v.layers) for v in board.vias if v.hole > 0]
    for p in (p for p in board.pads if p.hole > 0):
        half = mm(p.slot) / 2
        a = math.radians(p.rotation + p.slot_rotation)
        dx, dy = half * math.cos(a), half * math.sin(a)
        out.append(Hole(*sorted([(mm(p.x) - dx, mm(p.y) - dy), (mm(p.x) + dx, mm(p.y) + dy)]), mm(p.hole), p.plated))
    return out


def unique_holes(holes: list[Hole]) -> tuple[list[Hole], int]:
    """完全重合的孔只留一个，返回 (留下的, 去掉几个)。"""
    kept, seen = [], defaultdict(list)
    for h in holes:
        cells = [(round(h.start[0] * 100) + i, round(h.start[1] * 100) + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        if any(max(math.dist(h.start, o.start), math.dist(h.end, o.end)) <= 0.001 and abs(h.diameter - o.diameter) <= 0.005 and (h.plated, h.layers) == (o.plated, o.layers) for c in cells for o in seen.get(c, ())):
            continue
        seen[cells[4]].append(h)
        kept.append(h)
    return kept, len(holes) - len(kept)


def settled_holes(fab: list[Hole], board: list[Hole], precision: float) -> list[Hole]:
    """当参照用的孔：PcbDoc 的每个孔，原厂文件里对得上的用原厂的，对不上的（板子后来改过）用 PcbDoc 的。"""
    near, limit = defaultdict(list), max(0.01, precision)
    for k, h in enumerate(fab):
        near[round(h.start[0] * 10), round(h.start[1] * 10)].append(k)
    used, out = set(), []
    for h in board:
        cells = [(round(h.start[0] * 10) + i, round(h.start[1] * 10) + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        options = [(max(math.dist(h.start, fab[k].start), math.dist(h.end, fab[k].end)), k) for c in cells for k in near.get(c, ())
                   if k not in used and abs(fab[k].diameter - h.diameter) <= max(0.005, precision) and (fab[k].plated, fab[k].layers) == (h.plated, h.layers)]
        distance, k = min(options, default=(math.inf, -1))
        out.append(fab[k] if distance <= limit else h)
        if distance <= limit:
            used.add(k)
    return out


@dataclass
class Connectivity:
    """引脚分组：引脚 → 所在的连通块编号。没有落在铜上的引脚为 None。"""

    group: dict[int, int | None]  # 焊盘序号 → 连通块
    members: dict[int, list[int]] = field(default_factory=dict)  # 连通块 → 焊盘序号

    def partition(self) -> set[frozenset[int]]:
        """至少连着两个焊盘的各组。单独一个焊盘有没有铜，对连通性没有影响。"""
        return {frozenset(m) for m in self.members.values() if len(m) > 1}


def _reaching(shapes: np.ndarray, distance: float) -> np.ndarray:
    """各图形的外接矩形，每边放大 distance。"""
    return box(*(shapely.bounds(shapes) + [-distance, -distance, distance, distance]).T)


def connect(board: Board, layers: dict[int, object], holes: list[Hole], places: dict[int, tuple[float, float]] | None = None, slack: float = 0.0) -> Connectivity:
    """layers：Altium 铜层编号 → 铜皮。places：不在 PcbDoc 所写位置上的焊盘（序号 → 实际坐标，mm）。
    slack：坐标只精确到多少。位数少的文件里，刚好边贴着边的铜会舍入成隔着一点。"""
    where: dict[int, tuple[np.ndarray, int]] = {}
    count = 0
    for layer, copper in layers.items():
        # 零尺寸的焊盘会导出成一个点，那不是铜
        parts = polygons_in(copper)
        parts = parts[shapely.area(parts) > _DUST]
        shapely.prepare(parts)
        where[layer] = (parts, count)
        count += len(parts)
    parent = list(range(count + len(holes)))
    reach = _JOIN + slack / 2

    def find(k: int) -> int:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def touching(layer: int, shapes: list) -> list[tuple[int, int]]:
        """[(shapes 里的序号, 节点)]：碰到一起的。一次算完一层，比逐个求交快得多。"""
        parts, first = where[layer]
        if not len(parts) or not shapes:
            return []
        probes = np.array(shapes, dtype=object)
        near, k = STRtree(parts).query(_reaching(probes, reach))
        hit = shapely.dwithin(parts[k], probes[near], reach)
        return [(int(a), first + int(b)) for a, b in zip(near[hit], k[hit])]

    for parts, first in where.values():  # 同一层上挨着的连起来
        if len(parts):
            size, (a, b) = shapely.get_num_coordinates(parts), STRtree(parts).query(_reaching(parts, 2 * reach))
            once = (size[a] > size[b]) | (size[a] == size[b]) & (a < b)  # 每一对只查一次，拿顶点多的那个去比，它是备好索引的
            a, b = a[once], b[once]
            for i, j in np.column_stack([a, b])[shapely.dwithin(parts[a], parts[b], 2 * reach)].tolist():
                parent[find(first + i)] = find(first + j)
    plated = [(h, hole.shape(-_CONTACT)) for h, hole in enumerate(holes, count) if hole.plated]
    for layer in layers:
        here = [(h, wall) for h, wall in plated if holes[h - count].passes(layer)]
        for a, k in touching(layer, [wall for _, wall in here]):
            parent[find(k)] = find(here[a][0])
    # 贴片焊盘看中心落在哪片铜上；通孔焊盘的中心在孔里，看孔壁
    places = places or {}
    centre = lambda p: (mm(p.x), mm(p.y)) if p.hole > 0 else tuple(map(mm, p.centre(p.layer)))
    pads = board.copper_pads
    probes = [Point(places.get(p.index) or centre(p)).buffer(mm(p.hole) / 2 + _CONTACT if p.hole > 0 else 0.01) for p in pads]
    hits: dict[int, int] = {}
    for layer in layers:
        for a, k in touching(layer, probes):
            if pads[a].layer in (layer, MULTI_LAYER):
                hits.setdefault(a, k)
    group: dict[int, int | None] = {}
    members: dict[int, list[int]] = defaultdict(list)
    for a, p in enumerate(pads):
        group[p.index] = find(hits[a]) if a in hits else None
        if a in hits:
            members[group[p.index]].append(p.index)
    return Connectivity(group, dict(members))


@dataclass
class ConnectivityReport:
    pads: int
    same: bool  # 两边的分组完全相同
    broken: list[tuple[int, int]]  # 参照里连着、客户端里断开的焊盘对
    merged: list[tuple[int, int]]  # 参照里分开、客户端里连上的焊盘对
    shorted: list[list[str]]  # 客户端里连在一起的不同网络
    open_nets: list[str]  # 客户端里没有全部连通的网络
    shorted_before: list[list[str]]  # 参照里同样如此的
    open_before: list[str]


def _nets(board: Board, c: Connectivity) -> tuple[list[list[str]], list[str]]:
    shorted, where = [], defaultdict(set)
    for block, pads in c.members.items():
        names = sorted({board.net_name(board.pads[k].net) for k in pads} - {None})
        if len(names) > 1:
            shorted.append(names)
    for k, block in c.group.items():
        net = board.net_name(board.pads[k].net)
        if net is not None:
            where[net].add(block if block is not None else ("none", k))
    return sorted(shorted), sorted(n for n, blocks in where.items() if len(blocks) > 1)


def split_off(before: Connectivity, after: Connectivity) -> list[tuple[int, int]]:
    """before 里连着、after 里断开的。每断出一块举一对焊盘：(剩下最大的那块里的一个, 断出来的那块里的一个)。"""
    out = []
    for pads in before.members.values():
        parts: dict = defaultdict(list)
        for k in pads:
            parts[("none", k) if after.group.get(k) is None else after.group[k]].append(k)
        main, *rest = sorted(parts.values(), key=len, reverse=True)
        out += [(main[0], part[0]) for part in rest]
    return out


def compare_connectivity(board: Board, reference: Connectivity, client: Connectivity) -> ConnectivityReport:
    def differences(a: Connectivity, b: Connectivity) -> list[tuple[int, int]]:
        """a 里同组、b 里不同组的，每组举一对。"""
        out = []
        for pads in a.members.values():
            first = pads[0]
            other = next((k for k in pads[1:] if b.group.get(k) is None or b.group.get(k) != b.group.get(first)), None)
            if other is not None:
                out.append((first, other))
        return out

    shorted, opened = _nets(board, client)
    shorted_before, open_before = _nets(board, reference)
    return ConnectivityReport(len(board.copper_pads), reference.partition() == client.partition(), differences(reference, client), differences(client, reference),
                              shorted, opened, shorted_before, open_before)
