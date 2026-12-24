"""原厂制造文件当参照：导出选项造成的差别、位数少的坐标、零星几处改动。用合成的板子和文件。"""

import random
from dataclasses import replace

import pytest
from shapely import affinity
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union
from synthetic import excellon_text, gerber_text
from test_writer import MIL, make_board, mils, pad, track

from portproof.artwork import Source, beyond, gerber_files, grow, subtract
from portproof.ir import Component, Layer, Net, Vertex, Via, from_mm, mm
from portproof.precheck import load_sources, precheck
from portproof.reference import read_fab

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


def test_far_from_each_other_is_the_same_as_growing_everything():
    """beyond() 只放大碎片旁边的几块，结果要与整层放大再相减相同。"""
    rng = random.Random(7)
    spot = lambda: affinity.rotate(rng.choice([Point(rng.uniform(0, 20), rng.uniform(0, 20)).buffer(rng.uniform(.1, 2)), box(*(sorted(rng.uniform(0, 20) for _ in range(2)) * 2)),
                                               LineString([(rng.uniform(0, 20), rng.uniform(0, 20)) for _ in range(3)]).buffer(rng.uniform(.05, .4))]), rng.uniform(0, 90))
    for _ in range(12):
        parts = [spot() for _ in range(40)]
        a, b = unary_union(parts), unary_union([affinity.translate(p, rng.gauss(0, .02), rng.gauss(0, .02)) for p in parts[rng.randrange(4):]])
        fast, slow = beyond(a, b, .025), subtract(a, grow(b, .025))
        assert fast.symmetric_difference(slow).area < 1e-4 * max(1, slow.area)
    assert beyond(a, Point().buffer(1), .1).equals(a) and beyond(Point().buffer(1), b, .1).is_empty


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
