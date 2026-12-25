"""原厂制造文件的图形：逐层还原，换到 PcbDoc 的坐标系，再与 PcbDoc 的读取结果相减。

相减没有差别，就说明原厂文件与 PcbDoc 是同一版本，可以当参照。有差别时分三种情况：

- Altium 的导出选项造成的，不算差别。目前认得四种：把某个机械层叠加到每一张图上（Mechanical Layers to Add to All
  Plots）；不输出中间层上没有连接的焊环（没有勾 Include unconnected mid-layer pads）；圆弧画成折线（Use Software Arcs）；
  整套图左右镜像（Mirror）。孔里的铜会被钻掉，有没有也不算差别。
- 孔和铜层对得上，或者只有零星几处不同：是同一块板子。不同的地方可能是导出 Gerber 以后又改过，也可能是我们没有读对，
  都要列出来请人看。这几处改用 PcbDoc 的读取结果，其余照样以原厂文件为准，见 patched()。
  其中小到不影响制造的（见 TRIFLE），多半是铺铜重灌时的舍入，不算差别，只提一句。
- 孔或铜层到处都对不上：是别的版本，不能当参照。
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import shapely
import shapely.prepared
from shapely import STRtree
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from .artwork import (NOISE, Difference, LayerInfo, LayerResult, Source, around, assemble, beyond, compare_layer, copper_number, gerber_files, gerber_shape,
                      layer_list, merge, overlap, resolution, subtract)
from .ir import BOTTOM_LAYER, MULTI_LAYER, TOP_LAYER, Board, default_layer_name, mm
from .precheck import Sources
from .shapes import copper_shape

COVERED = 0.02  # mm：判断机械层是不是整个出现在一张图上时的余量
AROUND = 0.05  # mm：改用 PcbDoc 的读取结果时，比有差别的地方往外多取这么多
MECHANICAL = range(56, 73)  # Keep-Out 和 Mechanical 1–16
CHORD = 0.1  # mm：圆弧画成折线时，折线离圆弧最远这么多。盲测里见过 0.08
TRIFLE = 0.001  # mm²：超出容差的部分比它还小，相当于 0.03 mm 见方，最细的走线也有它的两三倍宽


@dataclass
class FabLayer:
    """原厂的一层。shape 已经去掉导出选项带来的差别。result 是它与 PcbDoc 读取结果相减的结果，missing 是原厂有、读取结果没有。"""

    info: LayerInfo
    file: str
    shape: object
    result: LayerResult
    rings: int = 0  # 补回来的焊环个数
    trifles: list[Difference] = field(default_factory=list)  # 小到可以忽略的差别，不在 result.differences 里
    chords: list[Difference] = field(default_factory=list)  # 圆弧画成折线带来的差别，同样不在里面
    drilled: list[Difference] = field(default_factory=list)  # 整个在孔里、会被钻掉的，同样不在里面
    letters: list[Difference] = field(default_factory=list)  # 字的笔画差一点点，见 _letters()，同样不在里面
    texts: object = None  # 有这种差别的字占的地方
    arcs: object = None  # 整个文件没有一段圆弧、板上却有时，全部圆弧的边占的地方


@dataclass
class FabArtwork:
    layers: dict[int, FabLayer] = field(default_factory=dict)  # Altium 层编号 → 那一层
    overlays: list[str] = field(default_factory=list)  # 叠加到每一张图上的机械层
    slack: float = 0.0  # mm：原厂文件坐标的位数少，比较时要多放宽这么多
    copper_layers: int = 0  # 原厂文件自己写明有几层铜，没有写的为 0

    def differences(self, *kinds: str) -> list[tuple[FabLayer, Difference]]:
        return [(layer, d) for layer in self.layers.values() if layer.info.kind in kinds for d in layer.result.differences]

    def patched(self, layer: int, source: Source):
        """当参照用的图形：与 PcbDoc 对不上的那几处、画成折线的圆弧、笔画差一点的字，换成 PcbDoc 的读取结果。"""
        found = self.layers[layer]
        changed = found.result.differences + found.trifles + found.drilled
        zones = [unary_union([d.shape for d in changed]).buffer(found.info.tolerance + self.slack + AROUND)] if changed else []
        zones += [z for z in (found.arcs, found.texts) if z is not None]  # 差得恰好在容差上下的，也不拿来比
        if not zones:
            return found.shape
        zone = unary_union(zones)
        return assemble([subtract(found.shape, zone), overlap(source.artwork(layer), zone)])


def _overlays(board: Board, raw: dict[int, object], planes: set[int]) -> dict[int, object]:
    """整个出现在每一张图上的机械层：Altium 层编号 → 图形。内电层是负片，叠加上去表现为少了铜。"""
    found = {}
    if len(raw) < 3:
        return found
    for number in MECHANICAL:
        shapes = [copper_shape(kind, o, mm(1)) for kind in ("tracks", "arcs", "fills", "regions") for o in getattr(board, kind) if o.layer == number]
        shape = unary_union([s for s in shapes if s is not None])
        if shape.is_empty:
            continue
        limit = shape.area / 1000
        if all((overlap(shape.buffer(-COVERED), art) if layer in planes else beyond(shape, art, COVERED)).area <= limit for layer, art in raw.items()):
            found[number] = shape
    return found


def _with_rings(board: Board, source: Source, layer: int, shape) -> tuple[object, int]:
    """把原厂文件省略的焊环补回来。只补碰不到别的网络的：碰得到就不是没用的焊环，要当差别报出来。"""
    items = source.primitives(layer)
    # 焊环靠里一点取一圈点，看有没有铜。贴着铜皮的焊环，边上会有一点重叠，所以不取边上的点
    # 各层都有的焊盘没有孔也算，例如拿来当基准点的（盲测 D31）
    through = lambda p: p.kind == "vias" and board.vias[p.index].hole > 0 or p.kind == "pads" and board.pads[p.index].layer == MULTI_LAYER
    rings = [(p, core) for p in items if through(p) and not (core := p.shape.buffer(-0.03)).is_empty]
    if not rings:
        return shape, 0
    biggest = lambda core: max(getattr(core, "geoms", [core]), key=lambda g: g.area)  # 异形的焊盘往里收一点可能断成几块
    points = shapely.line_interpolate_point(np.array([biggest(core).exterior for _, core in rings])[:, None], np.linspace(0, 1, 24, endpoint=False)[None, :], normalized=True)
    shapely.prepare(shape)
    absent = shapely.contains_xy(shape, shapely.get_x(points), shapely.get_y(points)).mean(axis=1) < 0.5
    tree = STRtree([p.shape for p in items])
    add = [p.shape for (p, _), gone in zip(rings, absent) if gone and all(items[k].net == p.net for k in tree.query(p.shape, predicate="intersects"))]
    return (merge([shape, *add]), len(add)) if add else (shape, 0)


def _letters(texts: list[tuple[object, float]], found: list[Difference], fab, mine, slack: float) -> tuple[list[Difference], object]:
    """(found 里只是字的笔画差一点点的, 这些字占的地方)。texts：各个字的图形和允许差多少，见 Source.letters()。铜层上的字不走这里。

    只有笔画的边挪了一点的才算：差出来的这一小块紧挨着字的边（旁边焊盘的开窗不能跟着放过去），既贴着对方的图形，也贴着自己这边图形的边。
    写错了字，多出来的笔画离对方的图形远；反白的字写错了，填掉的笔画离自己这边的边远，哪怕笔画很细。
    """
    tree, hair, zones = STRtree([d.shape for d in found]), set(), []
    for shape, width in texts:
        allowed = width + slack
        near = [k for k in tree.query(box(*shape.bounds).buffer(allowed), predicate="covers").tolist() if k not in hair]
        if not near:
            continue
        band = shape.boundary.buffer(allowed)
        shapely.prepare(band)
        moved = [k for k in near if band.covers(found[k].shape) and _only_the_edge_moved(found[k], fab, mine, allowed)]
        if moved:
            hair.update(moved)
            zones.append(shape.buffer(allowed + AROUND))
    return [found[k] for k in sorted(hair)], unary_union(zones) if zones else None


def _only_the_edge_moved(d: Difference, fab, mine, allowed: float) -> bool:
    window = box(*d.shape.bounds).buffer(allowed + AROUND).bounds
    own, other = (around(s, *window) for s in ((fab, mine) if d.side == "missing" else (mine, fab)))
    return beyond(d.shape, other, allowed).area < NOISE and own.buffer(-allowed).intersection(d.shape).area < NOISE


def read_fab(board: Board, sources: Sources, offset: tuple[int, int], source: Source) -> FabArtwork:
    """sources 里每一层的图形，以及它与 PcbDoc 读取结果的差别。"""
    files = gerber_files(sources, board)
    infos = {info.altium: info for info in layer_list(board) if info.altium in files}
    planes = {n for n, info in infos.items() if info.kind == "plane"}
    pool = ThreadPoolExecutor(3)  # 图形运算不占着解释器，几层一起算能快不少
    raw = dict(zip(infos, pool.map(lambda n: gerber_shape(*files[n], board, offset, infos[n].kind in ("copper", "plane"), sources.mirrored), infos)))
    overlays = _overlays(board, raw, planes)
    added = unary_union(list(overlays.values())).buffer(0.002) if overlays else Polygon()
    art = FabArtwork(overlays=[default_layer_name(n) for n in overlays], slack=max((resolution(text) for _, text in files.values()), default=0.0),
                     copper_layers=max((copper_number(text) for _, text in sources.gerbers), default=0))

    def compare(n: int) -> FabLayer:
        info, mine, shape, rings = infos[n], source.artwork(n), raw[n], 0
        if overlays:
            shape = unary_union([shape, added.intersection(mine)]) if n in planes else subtract(shape, subtract(added, mine))
        if info.kind == "copper" and n not in (TOP_LAYER, BOTTOM_LAYER):
            shape, rings = _with_rings(board, source, n, shape)
        texts = unary_union([source.texts(n), *(source.texts(m) for m in overlays)])
        result = compare_layer(info, shape, mine, texts, slack=art.slack)
        chords, arcs = [], None
        if not re.search(r"(?m)^G0?[23](?!\d)", files[n][1]):
            arcs = source.arc_edges(n, info.tolerance + art.slack + CHORD)
            near = shapely.prepared.prep(arcs)
            chords = [d for d in result.differences if near.covers(d.shape)]
            arcs = None if arcs.is_empty else arcs
        # 去掉焊环的过孔，有的 Altium 会在孔的正中画一个和孔一样大的圆点（盲测 D39）
        drilled = [d for d in result.differences if source.drilled(n, d.shape)] if info.kind in ("copper", "plane") else []
        rest = [d for d in result.differences if not any(d is c for c in chords + drilled)]
        letters, wording = _letters(source.letters(n), rest, shape, mine, art.slack) if info.kind in ("silk", "solder", "paste") and rest else ([], None)
        rest = [d for d in rest if not any(d is c for c in letters)]
        trifles = [d for d in rest if d.area < TRIFLE]
        result.differences = [d for d in rest if d.area >= TRIFLE]
        return FabLayer(info, files[n][0], shape, result, rings, trifles, chords, drilled, letters, wording, arcs)

    with pool:
        art.layers = dict(zip(infos, pool.map(compare, infos)))
    return art
