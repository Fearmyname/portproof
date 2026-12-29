"""原厂制造文件当参照：导出选项造成的差别、位数少的坐标、零星几处改动。用合成的板子和文件。"""

import math
import random
import re
from dataclasses import replace

import numpy as np
import pytest
import shapely
from shapely import affinity
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import unary_union
from synthetic import excellon_text, gerber_text
from test_writer import MIL, make_board, mils, pad, track

from portproof import artwork
from portproof.artwork import Source, beyond, compare_layer, gerber_files, layer_list, subtract
from portproof.connectivity import connect
from portproof.ir import Arc, Component, Layer, MaskSetting, Net, Region, Vertex, Via, from_mm, mm
from portproof.precheck import load_sources, precheck
from portproof.reference import read_fab
from portproof.render import render_precheck
from portproof.shapes import polygons_in

STACK = [Layer(1, "Top", False, 1), Layer(2, "Mid1", False, 1), Layer(3, "Mid2", False, 1), Layer(32, "Bottom", False, 1)]
FILES = {1: ("top.gbr", "Copper,L1,Top,Signal"), 2: ("mid1.gbr", "Copper,L2,Inr,Signal"), 3: ("mid2.gbr", "Copper,L3,Inr,Signal"), 32: ("bottom.gbr", "Copper,L4,Bot,Signal"),
         33: ("silk.gbr", "Legend,Top")}


def board(**kw):
    """四层板：顶层两个贴片焊盘和一条走线，三个过孔，机械层 1 上一个方框。"""
    comp = Component(index=0, designator="U1", footprint="X", layer="TOP", x=500 * MIL, y=500 * MIL, rotation=0.0)
    pads = [pad(0, "1", 0, 0, 300, 500, size=(60, 40)), pad(1, "2", 0, 1, 700, 520, size=(60, 40)), pad(2, "3", 0, 1, 420, 760, size=(30, 50))]
    vias = [Via(k, net, round(x * MIL), round(y * MIL), 30 * MIL, 12 * MIL, 1, 32) for k, (net, x, y) in enumerate(((0, 300, 300), (1, 900, 520), (2, 600, 800)))]
    tracks = [track(0, 1, 1, (700, 520), (900, 520), 12), track(1, 0, 2, (300, 300), (1200, 300), 20), track(2, None, 33, (100, 100), (400, 100), 8)]
    frame = [(50, 50), (1450, 50), (1450, 950), (50, 950), (50, 50)]
    tracks += [track(10 + k, None, 57, a, b, 10) for k, (a, b) in enumerate(zip(frame, frame[1:]))]
    base = dict(layers=STACK, components=[comp], pads=pads, vias=vias, tracks=tracks, texts=[], arcs=[], fills=[], regions=[], nets=[Net(0, "GND"), Net(1, "VCC"), Net(2, "NC")],
                outline=[Vertex(*mils(x, y)) for x, y in frame[:-1]])
    return make_board(**{**base, **kw})


def write_fab(folder, b, change=lambda layer, shape: shape, text=lambda t: t):
    """照读取结果画出一套原厂文件。change 可以改动某一层的图形，text 改动文件内容。"""
    folder.mkdir()
    source = Source(b)
    for layer, (name, function) in FILES.items():
        shape = change(layer, source.artwork(layer))
        rings = [(r, dark) for g in getattr(shape, "geoms", [shape]) if not g.is_empty for r, dark in [(g.exterior, True), *((h, False) for h in g.interiors)]]
        rings.sort(key=lambda t: -box(*t[0].bounds).area)
        # 坐标平移量是用焊盘和过孔的闪光求的，在它们中间各放一个小点，不影响图形
        flashes = [(p.x, p.y, "C,0.00100") for p in [*(p for p in b.pads if p.layer == layer), *b.vias] if layer in (1, 32)]
        regions = [([(from_mm(x), from_mm(y)) for x, y in r.coords[:-1]], dark) for r, dark in rings]
        (folder / name).write_text(text(gerber_text(flashes, regions=regions, file_function=function)))
    (folder / "drill.txt").write_text(excellon_text([(v.x, v.y, v.hole, True) for v in b.vias]))
    return folder


def fab(folder, b):
    sources = load_sources(folder)
    return read_fab(b, sources, (0, 0), Source(b)), precheck(b, sources)


def test_a_thread_of_copper_is_nothing():
    """验收 V20：宽度写成 0 的焊盘，客户端画出 1 µm 宽的一条，原厂文件里没有。单独一条这么细的铜，哪种工艺都做不出来；宽一点的照样算。"""
    info = next(i for i in layer_list(board()) if i.altium == 1)
    count = lambda width: len(compare_layer(info, box(0, 0, 1, 1), unary_union([box(0, 0, 1, 1), box(3, 0, 3 + width, 1.27)])).differences)
    assert (count(0.001), count(0.01)) == (0, 1) and len(compare_layer(info, unary_union([box(0, 0, 1, 1), box(3, 0, 3.001, 1.27)]), box(0, 0, 1, 1)).differences) == 0


def test_far_from_each_other_is_the_same_as_growing_everything():
    """beyond() 只放大碎片旁边的几块，结果要与整层放大再相减相同。"""
    rng = random.Random(7)
    spot = lambda: affinity.rotate(rng.choice([Point(rng.uniform(0, 20), rng.uniform(0, 20)).buffer(rng.uniform(.1, 2)), box(*(sorted(rng.uniform(0, 20) for _ in range(2)) * 2)),
                                               LineString([(rng.uniform(0, 20), rng.uniform(0, 20)) for _ in range(3)]).buffer(rng.uniform(.05, .4))]), rng.uniform(0, 90))
    for _ in range(12):
        parts = [spot() for _ in range(40)]
        a, b = unary_union(parts), unary_union([affinity.translate(p, rng.gauss(0, .02), rng.gauss(0, .02)) for p in parts[rng.randrange(4):]])
        fast, slow = beyond(a, b, .025), subtract(a, b.buffer(.025, quad_segs=8))
        assert fast.symmetric_difference(slow).area < 1e-4 * max(1, slow.area)
    assert beyond(a, Point().buffer(1), .1).equals(a) and beyond(Point().buffer(1), b, .1).is_empty


def test_dense_layers_worked_out_in_cells_come_out_the_same(monkeypatch):
    """网格状的铺铜一层有几十万个小孔，要按格子分块算（盲测 2 号）。结果要与整个拿去算的相同。"""
    rng = random.Random(3)
    lines = [LineString([(x, -1), (x, 30)]) for x in range(0, 31)] + [LineString([(-1, y), (30, y)]) for y in range(0, 31)]
    shapes = [line.buffer(.2) for line in lines] + [Point(rng.uniform(0, 30), rng.uniform(0, 30)).buffer(.7) for _ in range(20)]
    moved = [affinity.translate(s, .01, .01) for s in shapes[:-3]] + [box(11.5, 11.5, 12.5, 12.5)]  # 多出的一块正好压在格子边上
    whole, other = unary_union(shapes), unary_union(moved)
    wanted = [whole, whole.difference(other), whole.intersection(other), whole.difference(other.buffer(.025, quad_segs=8)), other.difference(whole.buffer(.025, quad_segs=8))]
    monkeypatch.setattr(artwork, "MANY", 10)
    monkeypatch.setattr(artwork, "BIG", 100)
    a, b = artwork.merge(shapes), artwork.merge(moved)
    assert len(a.geoms) > 4 and all(p.is_valid for p in a.geoms)  # 没有拼起来，是沿格子边挨着的一块块
    for got, expected in zip([a, subtract(a, b), artwork.overlap(a, b), beyond(a, b, .025), beyond(b, a, .025)], wanted):
        pieces = unary_union(list(got.geoms)) if hasattr(got, "geoms") else got
        assert pieces.symmetric_difference(expected).area < 1e-6 and got.area == pytest.approx(expected.area, abs=1e-6)
    # 没有按格子切过的图形也能参加：先切开再算
    assert unary_union(list(subtract(whole, b).geoms)).symmetric_difference(wanted[1]).area < 1e-6
    pads = [pad(k, "1", None, 0, x / .0254, y / .0254) for k, (x, y) in enumerate([(1, 1), (29, 28), (12, 12.5)])]
    alone = box(40, 40, 41, 41)  # 离得远的一块
    found = connect(make_board(pads=[*pads, pad(3, "1", None, 0, 40.5 / .0254, 40.5 / .0254)]), {1: MultiPolygon([*a.geoms, alone])}, [])
    assert found.partition() == {frozenset({0, 1, 2})} and found.group[3] is not None


def cut_trace(seed):
    """一段弯折的走线，沿一条竖线切成挨在一起的两块。"""
    r = random.Random(seed)
    x, y = r.uniform(100, 250), r.uniform(100, 250)
    points = [(x, y)]
    for _ in range(r.randint(2, 5)):
        turn, length = math.radians(r.choice((0, 45, 90, 135, 180, 225, 270, 315))), r.uniform(0.2, 4)
        x, y = x + length * math.cos(turn), y + length * math.sin(turn)
        points.append((x, y))
    trace = LineString(points).buffer(r.choice((0.0762, 0.1, 0.127, 0.2)), quad_segs=r.choice((8, 12, 16)))
    x0, y0, x1, y1 = trace.bounds
    cut = r.uniform(x0, x1)
    return trace, shapely.multipolygons(artwork._polygons(np.array([shapely.clip_by_rect(trace, x0, y0, cut, y1), shapely.clip_by_rect(trace, cut, y0, x1, y1)], dtype=object)))


@pytest.mark.parametrize("seed", [11, 479, 5223])
def test_pieces_side_by_side_are_not_lost(seed, monkeypatch):
    """盲测 12 号：分格计算时，边挨着边的两块铜整个拿去放大，GEOS 会悄悄丢掉一块，于是报出并不存在的差异。六千个随机的里面有三个会这样，就是这三个。"""
    trace, halves = cut_trace(seed)
    assert artwork._grown(halves, .025).symmetric_difference(trace.buffer(.025, quad_segs=8)).area < 1e-4
    monkeypatch.setattr(artwork, "BIG", 10)
    assert all(cell.is_valid for cell in artwork._cells(halves).values())
    thin = trace.buffer(.0002)  # 两边差 0.2 µm，远在容差以内
    assert beyond(thin, halves, .025).area < 1e-9 and beyond(halves, trace.buffer(-.0002), .025).area < 1e-9
    gap = box(*trace.centroid.buffer(.3).bounds)
    missing = trace.difference(trace.difference(gap).buffer(.025, quad_segs=8)).area
    assert missing > .01 and beyond(halves, subtract(halves, gap), .025).area == pytest.approx(missing, abs=1e-4)  # 真的缺一段照样查得出来


def test_a_mechanical_layer_added_to_every_plot_is_ignored(tmp_path):
    b = board()
    frame = Source(b)
    border = unary_union([LineString([(mm(t.x1), mm(t.y1)), (mm(t.x2), mm(t.y2))]).buffer(mm(t.width) / 2) for t in b.tracks if t.layer == 57])
    art, report = fab(write_fab(tmp_path / "fab", b, lambda layer, shape: unary_union([shape, border])), b)
    assert art.overlays == ["Mechanical 1"] and report.verdict == "pass"
    assert "已去掉" in next(c for c in report.checks if c.key == "copper").summary
    assert art.layers[1].shape.symmetric_difference(frame.artwork(1)).area < 0.01
    # 只叠加在铜层上的不是这个选项，要当差别
    _, report = fab(write_fab(tmp_path / "some", b, lambda layer, shape: unary_union([shape, border]) if layer in (1, 2, 3, 32) else shape), b)
    assert report.verdict == "fail"


def test_rings_left_out_on_middle_layers(tmp_path):
    """没有勾 Include unconnected mid-layer pads 时，中间层上没有连接的焊环不输出。碰到别的网络的不能补，那是真的不同。"""
    b = board()
    lonely = {2: [1, 2], 3: [0, 1, 2]}  # 第 2 层只有 0 号过孔连着走线
    drop = lambda layer, shape: shape.difference(unary_union([Point(mm(b.vias[k].x), mm(b.vias[k].y)).buffer(mm(b.vias[k].diameter) / 2 + 0.01) for k in lonely.get(layer, [])]))
    art, report = fab(write_fab(tmp_path / "fab", b, drop), b)
    assert [art.layers[k].rings for k in (1, 2, 3, 32)] == [0, 2, 3, 0] and report.verdict == "pass"
    assert "5 个没有连接的焊环" in next(c for c in report.checks if c.key == "copper").summary
    crossing = replace(b, tracks=[*b.tracks, track(20, 0, 3, (600, 700), (600, 900), 10)])  # GND 走线从 NC 过孔上穿过
    art, report = fab(write_fab(tmp_path / "short", crossing, drop), crossing)
    assert art.layers[3].rings == 2 and report.verdict != "pass"


def test_ring_left_out_of_a_pad_without_a_hole(tmp_path):
    """画在各层上、没有孔的定位点，中间层上没有连接的那一份同样可以不输出（盲测 D31）。"""
    b = board(pads=[pad(0, "1", 0, 0, 300, 500, size=(60, 40)), pad(1, "FID", None, None, 1000, 700, layer=74, size=(40, 40), shape="round")])
    drop = lambda layer, shape: shape.difference(Point(*(mm(v) for v in mils(1000, 700))).buffer(1)) if layer in (2, 3) else shape
    art, report = fab(write_fab(tmp_path / "fab", b, drop), b)
    assert [art.layers[k].rings for k in (2, 3)] == [1, 1] and report.verdict == "pass"


def test_ring_of_a_pad_that_falls_apart_when_shrunk(tmp_path):
    """异形的定位焊盘，两块之间只连着一根细脖子：往里收一点就断成两块，不能因此出错。"""
    from portproof.ir import Region

    bell = tuple(Vertex(*mils(1000 + x, 700 + y)) for x, y in ((-40, -20), (-10, -20), (-10, -1), (10, -1), (10, -20), (40, -20), (40, 20), (10, 20), (10, 1), (-10, 1), (-10, 20), (-40, 20)))
    flat = pad(0, "FID", None, None, 1000, 700, layer=74, size=(2, 2), shape="round", custom=((2, 0),))
    b = board(pads=[pad(0, "1", 0, 0, 300, 500, size=(60, 40)), replace(flat, index=1)], regions=[Region(0, 2, None, None, None, False, 0, bell, pad=1)])
    drop = lambda layer, shape: shape.difference(Point(*(mm(v) for v in mils(1000, 700))).buffer(2)) if layer == 2 else shape
    art, _ = fab(write_fab(tmp_path / "fab", b, drop), b)
    assert art.layers[2].rings == 1


def _corners(*points):
    return tuple(Vertex(*mils(x, y)) for x, y in points)


def test_a_pour_whose_holes_touch_themselves_is_not_lost():
    """加测 X82：一大片铺铜有两个孔自己碰到自己，修复以后是“一组多边形加几条线”，合并时整片铜都丢了，报出 4972 mm² 的差异。"""
    ring = lambda *points: tuple(mils(x, y) for x, y in points)
    spike = ring((300, 300), (400, 300), (400, 400), (400, 460), (400, 400), (300, 400))  # 伸出去又原路回来
    apart, crossing = ring((900, 0), (1000, 0), (1000, 1000), (900, 1000)), ring((350, 350), (500, 350), (500, 500), (350, 500))  # 一个把铜皮切成两块，一个与别的孔重叠
    region = Region(0, 1, 0, None, None, False, 0, _corners((0, 0), (2000, 0), (2000, 1000), (0, 1000)), (spike, apart, crossing))
    board = make_board(components=[], pads=[], tracks=[], arcs=[], fills=[], vias=[], texts=[], regions=[region])
    side = mm(100 * MIL)
    want = (20 * 10 - 1 * 10 - 1 - 1.5 * 1.5 + 0.5 * 0.5) * side * side  # 孔重叠的地方也是孔
    assert Source(board).artwork(1).area == pytest.approx(want, rel=1e-6)
    # 盲测 B5：轮廓绕了一圈多，两圈都包着的窄缝，原厂文件里没有铜
    folded = replace(region, outline=_corners((50, 900), (950, 900), (950, 0), (0, 0), (0, 950), (1000, 950), (1000, 850)), holes=())
    copper = Source(replace(board, regions=[folded])).artwork(1)
    assert [copper.covers(Point(mm(x * MIL), mm(y * MIL))) for x, y in ((500, 400), (800, 930), (800, 880))] == [True, True, False]
    mixed = shapely.GeometryCollection([MultiPolygon([box(0, 0, 1, 1), box(2, 0, 3, 1)]), LineString([(0, 0), (1, 1)]), shapely.GeometryCollection([box(5, 5, 6, 6), Point(1, 1)])])
    assert len(polygons_in(mixed)) == 3 and len(artwork.pieces(mixed)) == 3 and len(polygons_in(shapely.Polygon())) == 0


def test_lines_drawn_with_one_pen_are_all_there():
    """C3 底层丝印里的三条线。GEOS 3.13 把它们一起加粗会丢掉第三条，所以依赖里写明要 shapely 2.2 以上。"""
    lines = [((54.28684, 3.84645), (54.28684, 3.57987)), ((54.28684, 3.57987), (54.42013, 3.44658)), ((54.02026, 3.57987), (53.88697, 3.71316))]
    at = lambda point: "".join(f"{axis}{round(v * 1e5)}" for axis, v in zip("XY", point))
    shape = artwork.render("%FSLAX35Y35*%\n%MOMM*%\n%ADD10C,0.1524*%\nD10*\n" + "".join(f"{at(a)}D02*\n{at(b)}D01*\n" for a, b in lines) + "M02*")
    assert [shape.covers(LineString(line)) for line in lines] == [True] * 3


def test_copper_that_will_be_drilled_away_does_not_count(tmp_path):
    """去掉焊环的过孔，有的 Altium 在孔的正中画一个和孔一样大的圆点（盲测 D39 有 1785 处）。比孔大的照样要报。"""
    b = board()
    b = replace(b, vias=[replace(v, hidden=frozenset({2, 3})) for v in b.vias])
    dots = lambda size: lambda layer, shape: shape.union(unary_union([Point(mm(v.x), mm(v.y)).buffer(mm(size) / 2) for v in b.vias])) if layer == 3 else shape
    art, report = fab(write_fab(tmp_path / "fab", b, dots(12 * MIL)), b)
    copper = next(c for c in report.checks if c.key == "copper")
    assert report.verdict == "pass" and copper.details["drilled"] == 3 and "3 处整个在孔里，会被钻掉，不算" in copper.summary
    assert art.patched(3, Source(b)).area == pytest.approx(Source(b).artwork(3).area, abs=1e-6)  # 当参照用时，换成读取结果
    _, report = fab(write_fab(tmp_path / "big", b, dots(18 * MIL)), b)
    assert report.verdict != "pass" and next(c for c in report.checks if c.key == "copper").details["drilled"] == 0


def test_a_set_plotted_as_a_mirror_image_is_turned_back(tmp_path):
    """盲测 D12：整套 Gerber 左右镜像输出，钻孔文件没有镜像。转换以后的结果要是反的，不能替它翻回来。"""
    b = board()
    folder = write_fab(tmp_path / "fab", b)
    for name, _ in FILES.values():
        text = re.sub(r"(?m)^X(-?\d+)", lambda m: f"X{-int(m[1])}", (folder / name).read_text())
        (folder / name).write_text(text)
    sources = load_sources(folder)
    report = precheck(b, sources)
    assert report.verdict == "pass" and report.mirrored and any("镜像" in w for w in report.warnings)
    assert "左右翻过来（x 取反）再加上" in render_precheck(report, folder, None)
    ours = load_sources(folder)
    ours.from_easyeda = True
    assert precheck(b, ours).verdict == "fail" and not ours.mirrored


def test_a_few_changes_after_plotting_leave_the_files_usable(tmp_path):
    """零星几处不同：原厂文件照样当参照，这几处换成 PcbDoc 的读取结果。到处都不同就是别的版本。"""
    b = board()
    bump = Point(mm(900 * MIL), mm(560 * MIL)).buffer(0.06)
    art, report = fab(write_fab(tmp_path / "close", b, lambda layer, shape: unary_union([shape, bump]) if layer == 1 else shape), b)
    assert report.verdict == "close" and [layer.info.altium for layer, _ in art.differences("copper")] == [1]
    source = Source(b)
    assert not art.layers[1].shape.intersection(bump).is_empty and art.patched(1, source).intersection(bump).is_empty
    assert art.patched(1, source).symmetric_difference(source.artwork(1)).area < 0.01 and art.patched(2, source) is art.layers[2].shape
    _, report = fab(write_fab(tmp_path / "other", b, lambda layer, shape: affinity.translate(shape, 0.3 if layer == 1 else 0, 0)), b)
    assert report.verdict == "fail"


def test_differences_too_small_to_matter_do_not_count(tmp_path):
    """铺铜重灌时的舍入，会让拐角差出容差几微米（盲测候补 2）。面积不到 0.001 mm² 的不算差别，但要提一句，参照里也换成 PcbDoc 的。"""
    b = board()
    corner = box(mm(730 * MIL), mm(530 * MIL), mm(730 * MIL) + 0.045, mm(530 * MIL) + 0.04)  # 贴着焊盘右边，超出容差 0.02 × 0.04 mm
    art, report = fab(write_fab(tmp_path / "fab", b, lambda layer, shape: unary_union([shape, corner]) if layer == 1 else shape), b)
    copper = next(c for c in report.checks if c.key == "copper")
    assert report.verdict == "pass" and copper.details["trifles"] == 1 and "另有 1 处每处不到 0.001 mm²" in copper.summary
    assert art.differences("copper") == [] and art.patched(1, Source(b)).intersection(corner).area < 1e-5


def test_letters_may_differ_by_a_hair(tmp_path):
    """验收 V7、V12、V18：照字形画的字，原厂文件把曲线拆得粗一些，或者个别符号差几十微米。笔画的边挪了不到字高 3% 的不算。

    写错了字要照样报出来，哪怕笔画很细：反白的字里，细笔画填掉以后，整个都离底很近。
    """
    from test_fonts import board as with_fonts, label

    word = lambda value, height, **kw: replace(label(value, layer=33, **kw), x=200 * MIL, y=600 * MIL, height=height * MIL)
    plate = replace(board(), fonts=with_fonts().fonts, tracks=[], texts=[word("IO", 170, inverted=True, margin=20 * MIL)])
    inside = box(*Source(plate).artwork(33).bounds).buffer(-0.2)
    slid = lambda by: lambda layer, shape: unary_union([shape.difference(inside), affinity.translate(shape, by, 0).intersection(inside)]) if layer == 33 else shape
    art, report = fab(write_fab(tmp_path / "hair", plate, slid(0.09)), plate)  # 字高的 2%
    silk = next(c for c in report.checks if c.key == "silk")
    assert report.verdict == "pass" and silk.details["letters"] > 0 and "不到字高的 3%" in silk.summary
    assert art.patched(33, Source(plate)).symmetric_difference(Source(plate).artwork(33)).area < 1e-3  # 当参照时换成 PcbDoc 里的字
    assert fab(write_fab(tmp_path / "wide", plate, slid(0.4)), plate)[1].verdict == "close"  # 差了一整个笔画
    stroke, ring = sorted((h.bounds for h in map(Polygon, Source(plate).artwork(33).geoms[0].interiors)), key=lambda b: b[0])[:2]  # 字母 I 和 O 在底上挖掉的地方
    thin = lambda x: box(x - .06, stroke[1], x + .06, stroke[3])  # 0.12 mm 宽的一笔，不到字高的 3%
    between, within = thin((stroke[2] + ring[0]) / 2), thin((stroke[0] + stroke[2]) / 2)
    for name, change in (("filled", lambda shape: shape.difference(between)), ("added", lambda shape: shape.union(within))):
        assert fab(write_fab(tmp_path / name, plate, lambda layer, shape: change(shape) if layer == 33 else shape), plate)[1].verdict == "close"


def test_arcs_drawn_as_chords_are_not_a_difference(tmp_path):
    """勾了 Use Software Arcs 时，圆弧画成折线，离真正的圆弧可以差到容差以外（盲测 24 号）。圆弧以外的地方照样要比。"""
    chords = lambda layer, shape: unary_union([shape.difference(ring), coarse]) if layer == 1 else shape
    centre, radius = (mm(1000 * MIL), mm(700 * MIL)), mm(150 * MIL)
    ring = Point(centre).buffer(radius + .06).difference(Point(centre).buffer(radius - .06))
    corners = [(centre[0] + radius * math.cos(math.radians(a)), centre[1] + radius * math.sin(math.radians(a))) for a in range(0, 361, 15)]
    coarse = LineString(corners).buffer(mm(4 * MIL))
    b = board(arcs=[Arc(index=0, net=None, layer=1, component=None, polygon=None, cx=1000 * MIL, cy=700 * MIL, radius=150 * MIL, start_angle=0.0, end_angle=360.0, width=8 * MIL)])
    art, report = fab(write_fab(tmp_path / "chords", b, chords), b)
    copper = next(c for c in report.checks if c.key == "copper")
    assert report.verdict == "pass" and copper.details["chords"] >= 24 and "圆弧画成了折线" in copper.summary
    assert art.patched(1, Source(b)).symmetric_difference(Source(b).artwork(1)).area < 0.01  # 当参照时换成真正的圆弧
    with_arcs = write_fab(tmp_path / "arcs", b, chords, lambda t: t.replace("G75*", "G75*\nG03*\nG01*"))  # 文件里有圆弧，就不是这个选项
    assert fab(with_arcs, b)[1].verdict != "pass"
    bump = Point(centre).buffer(.2)
    _, report = fab(write_fab(tmp_path / "bump", b, lambda layer, shape: unary_union([chords(layer, shape), bump]) if layer == 1 else shape), b)
    assert report.verdict == "close"


def test_openings_alone_never_make_it_another_version(tmp_path):
    """孔和铜层都对得上，只有开窗不同：不管多少处，都是同一块板子，要列出来请人看。

    当成别的版本丢开原厂文件，就会拿我们自己的读取结果作参照，给出“通过”（盲测 22 号）。"""
    b, open_by = board(), MaskSetting((4 * MIL, 4 * MIL), True)
    b = replace(b, pads=[replace(p, mask=open_by) for p in b.pads], vias=[replace(v, mask=open_by) for v in b.vias])
    folder = write_fab(tmp_path / "fab", b)
    source = Source(b)
    for layer, name, function in ((37, "mask.gbr", "Soldermask,Top"), (38, "mask2.gbr", "Soldermask,Bot")):
        parts = [p.shape for p in source.primitives(layer) if p.kind != "vias"]  # 原厂文件里过孔全盖了油，PcbDoc 里没有
        rings = [([(from_mm(x), from_mm(y)) for x, y in s.exterior.coords[:-1]], True) for s in parts]
        (folder / name).write_text(gerber_text(regions=rings, file_function=function))
    art, report = fab(folder, b)
    openings = next(c for c in report.checks if c.key == "openings")
    assert openings.status == "fail" and openings.details["differences"] == 2 * len(b.vias) and report.verdict == "close"
    assert next(c for c in report.checks if c.key == "copper").status == "pass"


def openings(folder, b, change):
    """两面的阻焊层照读取结果画，change 可以改动，得出开窗这一项的核对结果。"""
    write_fab(folder, b)
    for layer, name, function in ((37, "mask.gbr", "Soldermask,Top"), (38, "mask2.gbr", "Soldermask,Bot")):
        shape = change(Source(b).artwork(layer))
        rings = [(r, dark) for g in getattr(shape, "geoms", [shape]) if not g.is_empty for r, dark in [(g.exterior, True), *((h, False) for h in g.interiors)]]
        rings.sort(key=lambda t: -box(*t[0].bounds).area)
        (folder / name).write_text(gerber_text(regions=[([(from_mm(x), from_mm(y)) for x, y in r.coords[:-1]], dark) for r, dark in rings], file_function=function))
    return next(c for c in fab(folder, b)[1].checks if c.key == "openings")


def test_a_pad_among_letters_on_the_mask_is_compared_as_strictly_as_ever(tmp_path):
    """放宽的只是字的边。焊盘在字 O 的中间，开窗只差 0.06 mm，不到字高的 3%，照样要报。"""
    from test_fonts import board as with_fonts, label

    b = board()
    b = replace(b, fonts=with_fonts().fonts, pads=[replace(p, mask=MaskSetting((4 * MIL, 4 * MIL), True)) for p in b.pads],
                texts=[replace(label("IO", layer=37), x=220 * MIL, y=620 * MIL, height=400 * MIL)])
    own = box(mm(400 * MIL), mm(730 * MIL), mm(440 * MIL), mm(790 * MIL))  # 焊盘 3 的开窗在这一块里
    assert Source(b).artwork(37).intersection(own.buffer(.1)).area == pytest.approx(mm(38 * MIL) * mm(58 * MIL), rel=1e-3)
    others = lambda shape: shape.difference(own.buffer(.1))
    moved = openings(tmp_path / "moved", b, lambda shape: shape.intersection(own.buffer(.1)).union(affinity.translate(others(shape), .09, 0)) if shape.intersects(own) else shape)
    assert moved.status == "fail" and moved.details["letters"] > 0  # 旁边两个焊盘也跟着挪了，它们不能放过
    alone = replace(b, pads=[replace(b.pads[2], index=0)])
    assert openings(tmp_path / "letters", alone, lambda shape: shape.intersection(own.buffer(.1)).union(affinity.translate(others(shape), .09, 0)) if shape.intersects(own) else shape).status == "pass"
    wider = openings(tmp_path / "wider", alone, lambda shape: others(shape).union(shape.intersection(own.buffer(.1)).buffer(.06, join_style="mitre")) if shape.intersects(own) else shape)
    assert wider.status == "fail" and wider.details["letters"] == 0


def test_coarse_coordinates_loosen_the_tolerance(tmp_path):
    """有的原厂文件坐标只精确到 1 mil。"""
    def coarse(text):
        lines = [f"X{round(int(l[1:l.index('Y')]) / 100)}Y{round(int(l[l.index('Y') + 1 : l.index('D')]) / 100)}{l[l.index('D'):]}" if l.startswith("X") else l for l in text.splitlines()]
        return "\n".join(lines).replace("%FSLAX25Y25*%", "%FSLAX23Y23*%")

    b = board(pads=[pad(0, "1", 0, 0, 300.4, 500.4, size=(60.6, 40.6)), pad(1, "2", 0, 1, 700.4, 520.4, size=(60, 40)), pad(2, "3", 0, 1, 420, 760, size=(30, 50))])
    art, report = fab(write_fab(tmp_path / "fab", b, text=coarse), b)
    assert art.slack == pytest.approx(0.0254) and report.verdict == "pass"
    assert "只精确到 0.025 mm" in next(c for c in report.checks if c.key == "copper").summary


def test_layer_order_is_taken_from_the_file(tmp_path):
    """.G1、.G2 按叠层次序编号，不是 Altium 内部的层编号；文件里写着次序的，以它为准。"""
    b = board(layers=[STACK[0], STACK[2], STACK[1], STACK[3]])  # 内部编号 3 的在上面
    for name, order in (("a.G1", None), ("a.G2", None), ("x.gbr", 3)):
        (tmp_path / name).write_text((f"G04 Layer_Physical_Order={order}*\n" if order else "") + gerber_text([(0, 0, "C,0.01")]))
    assert {layer: name for layer, (name, _) in gerber_files(tmp_path, b).items()} == {3: "a.G1", 2: "a.G2"}
    (tmp_path / "a.G2").unlink()
    assert gerber_files(tmp_path, b)[2][0] == "x.gbr"  # 从上数第 3 层
