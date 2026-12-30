import json
import math
from dataclasses import replace

import pytest

from portproof import eprj3, readback, writer
from portproof.artwork import Source, pad_copper
from portproof.masks import Masks
from portproof.ir import Arc, Board, Component, CopperOpening, Dielectric, Fill, Layer, MaskSetting, Net, Pad, Polygon, Region, Rule, Text, Track, Vertex, Via

MIL = 10_000
MS = 1_700_000_000_000


def mils(*values):
    return tuple(round(v * MIL) for v in values)


def pad(index, name, comp, net, x, y, *, layer=1, size=(20, 24), shape="rect", rotation=0.0, hole=0.0, **kw):
    return Pad(index=index, name=name, component=comp, net=net, layer=layer, x=round(x * MIL), y=round(y * MIL),
               size_top=mils(*size), shape_top=shape, hole=round(hole * MIL), plated=kw.pop("plated", True), rotation=rotation, **kw)


def track(index, net, layer, start, end, width=8.0, comp=None, **kw):
    return Track(index=index, net=net, layer=layer, component=comp, polygon=None, x1=round(start[0] * MIL), y1=round(start[1] * MIL),
                 x2=round(end[0] * MIL), y2=round(end[1] * MIL), width=round(width * MIL), **kw)


def arc(index, net, layer, center, radius, angles, width=6.0, comp=None, **kw):
    return Arc(index=index, net=net, layer=layer, component=comp, polygon=None, cx=round(center[0] * MIL), cy=round(center[1] * MIL),
               radius=round(radius * MIL), start_angle=angles[0], end_angle=angles[1], width=round(width * MIL), **kw)


def text(index, value, x, y, *, comp=None, layer=33, designator=False):
    return Text(index=index, layer=layer, component=comp, x=round(x * MIL), y=round(y * MIL), height=60 * MIL, rotation=0.0, text=value,
                is_designator=designator, is_comment=False, source="unicode", legacy_lossy=False, stroke_width=10 * MIL)


def altium_xy(x, y, angle, bottom, lx, ly):
    """Altium 的放置：底层器件先左右翻转，再旋转，再平移。这里单独写一遍，不借用写入器的换算，否则公式错了也测不出来。"""
    if bottom:
        lx = -lx
    a = math.radians(angle)
    return x + lx * math.cos(a) - ly * math.sin(a), y + lx * math.sin(a) + ly * math.cos(a)


def resistor(index, designator, x, y, angle, bottom, first_pad, nets):
    """0402 电阻：封装坐标里焊盘在 (-20, 0)、(20, 0)，丝印一条线在 y=15。按 Altium 的放置算出板上坐标。"""
    def place(lx, ly):
        return altium_xy(x, y, angle, bottom, lx, ly)

    side = 32 if bottom else 1
    silk = 34 if bottom else 33
    pads = []
    for k, (name, lx) in enumerate((("1", -20), ("2", 20))):
        bx, by = place(lx, 0)
        pads.append(pad(first_pad + k, name, index, nets[k], bx, by, layer=side, rotation=angle))
    tracks = [track(100 + index, None, silk, place(-25, 15), place(25, 15), 5, comp=index)]
    comp = Component(index=index, designator=designator, footprint="R0402", layer="BOTTOM" if bottom else "TOP",
                     x=round(x * MIL), y=round(y * MIL), rotation=angle, library_reference="RES 10k")
    return comp, pads, tracks


def make_board(**kw):
    r1, r1_pads, r1_silk = resistor(0, "R1", 500, 500, 0, False, 0, (0, 1))
    r2, r2_pads, r2_silk = resistor(1, "R2", 800, 500, 90, False, 2, (1, 2))
    r3, r3_pads, r3_silk = resistor(2, "R3", 1200, 500, 0, True, 4, (2, 0))
    j1 = Component(index=3, designator="J1", footprint="CONN", layer="TOP", x=1500 * MIL, y=800 * MIL, rotation=0.0)
    pads = r1_pads + r2_pads + r3_pads + [
        pad(6, "1", 3, 0, 1500, 800, layer=74, size=(60, 60), shape="round", hole=35, hole_shape="round"),
        pad(7, "2", 3, 1, 1600, 800, layer=74, size=(80, 40), shape="round", hole=20, hole_shape="slot",
            slot_length=50 * MIL, slot_rotation=90.0),
        pad(8, "3", 3, 2, 1700, 800, size=(40, 20), shape="rounded_rect", corner_radius=(50, 50)),
        pad(9, "4", 3, None, 1800, 800, layer=74, size=(60, 60), shape="octagon", hole=30, hole_shape="square"),
        pad(10, "MH", None, None, 100, 100, layer=74, size=(100, 100), shape="round", hole=100, hole_shape="round", plated=False),
    ]
    region = Region(index=0, layer=1, net=0, polygon=None, component=None, keepout=False, kind=0,
                    outline=tuple(Vertex(*mils(x, y)) for x, y in ((100, 300), (400, 300), (400, 600), (100, 600))),
                    holes=(tuple(mils(x, y) for x, y in ((200, 400), (300, 400), (300, 500), (200, 500))),))
    base = dict(
        path="/tmp/样板 A.PcbDoc", format_version="", codepage="gbk", codepage_source="given",
        layers=[Layer(1, "Top", False, 14000), Layer(39, "GND", True, 7000), Layer(32, "Bottom", False, 14000)],
        outline=[Vertex(0, 0), Vertex(*mils(2000, 0)), Vertex(*mils(2000, 1000)), Vertex(*mils(0, 1000))],
        nets=[Net(0, "GND"), Net(1, "VCC"), Net(2, "SIG")],
        components=[r1, r2, r3, j1],
        pads=pads,
        vias=[Via(index=0, net=0, x=900 * MIL, y=900 * MIL, diameter=24 * MIL, hole=12 * MIL, layer_start=1, layer_end=32)],
        tracks=r1_silk + r2_silk + r3_silk + [
            track(0, 1, 1, (520, 500), (800, 480), 10),
            track(1, 0, 1, (960, 900), (960, 900), 12),  # 零长度
            track(2, None, 56, (0, 950), (2000, 950), 10),  # Keep-Out 层上的线
            track(3, None, 39, (20, 20), (1980, 20), 20, plane_border=True),
        ],
        arcs=[arc(0, 2, 32, (1000, 200), 50, (30.0, 30.0)), arc(1, 2, 1, (1000, 400), 400, (10.0, 10.05))],
        texts=[text(0, "R1", 480, 540, comp=0, designator=True), text(1, "迁证", 50, 950)],
        storages=[], unicode_props=0, lossy_props=0,
        fills=[Fill(index=0, layer=1, net=1, component=None, x1=1300 * MIL, y1=100 * MIL, x2=1400 * MIL, y2=150 * MIL, rotation=45.0)],
        regions=[region],
        origin=(100 * MIL, 50 * MIL),
    )
    base.update(kw)
    return Board(**base)


def converted(board=None, **kw):
    board = board or make_board()
    conv = writer.convert(board, ms=MS, **kw)
    docs = eprj3.loads(conv.files[f"pcb/{conv.pcb_title}.epcb2"])
    return board, conv, docs


def records(docs, doc_type, type_):
    return [r for d in docs if d.doc_type == doc_type for r in d.records if r.type == type_]


@pytest.mark.parametrize("angle", [0, 90, 135, 270])
@pytest.mark.parametrize("bottom", [False, True])
def test_placement_round_trip(angle, bottom):
    place = writer.Placement(100.0, 50.0, angle, bottom)
    for x, y in [(130.0, 50.0), (100.0, 80.0), (-20.5, 7.25)]:
        assert place.to_board(*place.local(x, y)) == pytest.approx((x, y))
    if angle == 0:
        assert place.local(100, 80) == pytest.approx((0, -30 if bottom else 30))  # 客户端的底层：上下翻转
        assert place.direction(10) == pytest.approx(350 if bottom else 10)


@pytest.mark.parametrize("rotation", [0, 45, 90, 180, 270])
def test_bottom_components_match_altium(rotation):
    """Altium 左右翻转、客户端上下翻转，差 180°：写出的角度要补上，否则对称器件的两个焊盘会对调。"""
    comp = Component(index=0, designator="U1", footprint="F", layer="BOTTOM", x=1000 * MIL, y=2000 * MIL, rotation=float(rotation))
    place = writer.Placement.of(comp)
    assert place.angle == (rotation + 180) % 360
    for lx, ly in [(-20, 0), (20, 0), (15, 40)]:
        assert place.to_board(lx, ly) == pytest.approx(altium_xy(1000, 2000, rotation, True, lx, ly))


def test_keyhole_square_with_square_hole():
    outer = [(0, 0, 0, 0, 0), (100, 0, 0, 0, 0), (100, 100, 0, 0, 0), (0, 100, 0, 0, 0)]
    ring = writer.keyhole(outer, [[(40, 40), (60, 40), (60, 60), (40, 60)]])
    assert writer._signed_area(writer._flat(ring)) == pytest.approx(-(100 * 100 - 20 * 20))  # 外轮廓顺时针，孔被挖掉
    assert {(40, 40), (60, 40), (60, 60), (40, 60)} <= {(round(p[0], 6), round(p[1], 6)) for p in ring}


def test_keyhole_ray_can_split_an_arc():
    # D 形：左边直线，右边是圆心 (50, 50)、半径 50 的半圆；孔的射线打在半圆上
    outer = [(0, 0, 0, 0, 0), (50, 0, 180, 50, 50), (50, 100, 0, 0, 0), (0, 100, 0, 0, 0)]
    ring = writer.keyhole(outer, [[(60, 45), (70, 45), (70, 55), (60, 55)]])
    area = abs(writer._signed_area(writer._flat(ring, step=0.25)))
    assert area == pytest.approx(50 * 100 + math.pi * 50 * 50 / 2 - 100, abs=1)
    arcs = [p for p in ring if p[2]]
    assert len(arcs) == 2 and sum(abs(p[2]) for p in arcs) == pytest.approx(180)  # 半圆在射线落点处分成两段
    assert all((p[3], p[4]) == (50, 50) for p in arcs)


def test_converts_synthetic_board_with_exact_readback():
    board, conv, docs = converted()
    assert eprj3.check(docs) == []
    assert readback.compare(board, docs).ok
    # R1、R2（转 90°）、R3（底层）是同一个封装
    assert conv.footprints == 2 and conv.devices == 2
    comps = {r.id: r.body for r in records(docs, "PCB", "COMPONENT")}
    assert sorted((c["layerId"], c["angle"]) for c in comps.values()) == [(1, 0), (1, 0), (1, 90), (2, 180)]
    assert conv.name == "a" and conv.pcb_title == "样板 A"
    assert set(conv.files) == {"a.eprj3", "pcb/样板 A.epcb2"}
    index = json.loads(conv.files["a.eprj3"])
    pcb = next(d for d in docs if d.doc_type == "PCB")
    assert index["format"] == "folder" and pcb.uuid in index["profile"]["pcbs"]
    assert next(r.body for r in pcb.records if r.type == "CANVAS")[ "originX"] == 100  # 显示坐标的零点 = Altium 用户原点


def test_pad_shapes_and_holes():
    _, _, docs = converted()
    pads = {(r.body["num"], r.body["layerId"]): r.body for r in records(docs, "FOOTPRINT", "PAD")}
    assert pads[("1", 12)]["defaultPad"] == {"padType": "ELLIPSE", "width": 60, "height": 60}
    assert pads[("1", 12)]["hole"] == {"holeType": "ROUND", "width": 35, "height": 35}
    slot = pads[("2", 12)]
    assert slot["defaultPad"] == {"padType": "OVAL", "width": 80, "height": 40}
    assert slot["hole"] == {"holeType": "SLOT", "width": 50, "height": 20} and slot["relativeAngle"] == 90
    assert pads[("3", 1)]["defaultPad"] == {"padType": "RECT", "width": 40, "height": 20, "radius": 50}  # 百分比，不是 mil
    octagon = pads[("4", 12)]
    assert octagon["defaultPad"]["padType"] == "POLYGON" and octagon["hole"]["holeType"] == "RECT"
    corners = eprj3.path_points(octagon["defaultPad"]["path"])  # J1 在 (1500, 800)，这个焊盘在 (1800, 800)
    assert len(corners) == 9 and (min(x for x, _ in corners), max(x for x, _ in corners)) == (270, 330)  # 封装里的绝对坐标
    free = records(docs, "PCB", "PAD")
    assert [(p.body["num"], p.body["plated"], p.body["layerId"]) for p in free] == [("MH", False, 12)]


def test_degenerate_primitives_are_rewritten():
    _, conv, docs = converted()
    arcs = records(docs, "PCB", "ARC")
    assert [a.body["angle"] for a in arcs] == [180, 180]  # 整圆拆成两段
    lines = [r.body for r in records(docs, "PCB", "LINE")]
    dots = [r.body for r in records(docs, "PCB", "FILL") if r.body["path"][0] == [954, 900, "ARC", -180, 966, 900, "ARC", -180, 954, 900]]
    assert [f["netName"] for f in dots] == ["GND"]  # 零长度走线 → 两段半圆围成的圆
    assert any(l["netName"] == "SIG" and l["layerId"] == 1 for l in lines)  # 扫过角 0.05° 的圆弧 → 直线
    keepouts = records(docs, "PCB", "REGION")
    assert len(keepouts) == 1 and keepouts[0].body["regionType"] == "PROHIBIT" and keepouts[0].body["layerId"] == 12
    notes = dict(conv.notes)
    assert notes["零长度走线写成圆形填充"] == 1 and notes["整圆拆成两段半圆弧"] == 1
    assert notes["内电层没有分区，也没有网络，未写出铜"] == 1  # 这块合成板的内电层什么都没有
    assert not [r for r in records(docs, "PCB", "LINE") if r.body["layerId"] >= 15]
    assert notes["带孔的铜皮用零宽的缝把孔并进外轮廓"] == 1


def test_region_with_hole_becomes_one_ring():
    _, _, docs = converted()
    region = next(r.body for r in records(docs, "PCB", "FILL") if "L" in r.body["path"][0] and r.body["netName"] == "GND")
    assert len(region["path"]) == 1  # 一个环，不靠填充规则挖孔
    points = eprj3.path_points(region["path"][0])
    assert (300, 500) in points and (100, 300) in points
    rotated = next(r.body for r in records(docs, "PCB", "FILL") if r.body["netName"] == "VCC")
    xs = [p[0] for p in eprj3.path_points(rotated["path"][0])]
    assert max(xs) - min(xs) == pytest.approx(75 * math.sqrt(2), abs=1e-3)  # 100×50 的填充转 45°


def test_designator_and_nets():
    _, _, docs = converted()
    attrs = {(r.body["parentId"], r.body["key"]): r.body for r in records(docs, "PCB", "ATTR")}
    designators = {b["value"]: b for (_, key), b in attrs.items() if key == "Designator"}
    shown = designators["R1"]  # 位号文字的位置和字号与板上文字同一套换算，见 test_texts_read_the_same_way_as_in_altium
    assert shown["valueVisible"] and (shown["x"], shown["y"]) == pytest.approx((475, 514.966), abs=1e-3)
    assert shown["fontSize"] == pytest.approx(101.527, abs=1e-3) and shown["strokeWidth"] == 10
    assert not designators["R2"]["valueVisible"]  # 没有位号文字
    pad_nets = {tuple(json.loads(r.id)[2:3]) + (r.body["padNet"],) for r in records(docs, "PCB", "PAD_NET")}
    assert ("1", "GND") in pad_nets and ("2", "VCC") in pad_nets
    nets = [json.loads(r.id)[1] for r in records(docs, "PCB", "NET")]
    assert nets == ["GND", "VCC", "SIG"]
    strings = [r.body for r in records(docs, "PCB", "STRING")]
    assert [(s["text"], s["layerId"]) for s in strings] == [("迁证", 3)]


def test_conversion_is_deterministic():
    _, a, _ = converted()
    _, b, _ = converted()
    assert a.files == b.files


def test_template_records_are_kept_and_inner_layers_enabled():
    tpl = eprj3.new_document("PCB", "0123456789abcdef", "fedcba9876543210", 1)
    tpl.add("META", "META", {"title": "PCB1", "parent": "", "source": "", "board": "ffffffffffffffff", "zIndex": None})
    tpl.add("CANVAS", "CANVAS", {"originX": 0, "originY": 0, "unit": "mil"})
    tpl.add("LAYER", '["LAYER",1]', {"layerId": 1, "layerType": "TOP", "layerName": "Top Layer", "use": True})
    tpl.add("LAYER", '["LAYER",15]', {"layerId": 15, "layerType": "SIGNAL", "layerName": "Inner1", "use": False})
    tpl.add("RULE", '["RULE","TRACK","copperThickness1oz"]', {"ruleState": "DEFAULT"})
    tpl.add("NET", '["NET","OLD"]', {"netType": None})
    tpl.add("LINE", "aaaaaaaaaaaaaaaa", {"netName": "OLD"})
    _, _, docs = converted(template=eprj3.dumps([tpl]))
    pcb = next(d for d in docs if d.doc_type == "PCB")
    types = {r.type for r in pcb.records}
    assert "RULE" in types
    assert '["NET","OLD"]' not in {r.id for r in pcb.records}
    inner = next(r.body for r in pcb.records if r.id == '["LAYER",15]')
    assert (inner["layerType"], inner["layerName"], inner["use"]) == ("PLANE", "GND", True)
    canvas = next(r.body for r in pcb.records if r.type == "CANVAS")
    assert (canvas["originX"], canvas["originY"], canvas["unit"]) == (100, 50, "mil")
    assert eprj3.check(docs) == []


def test_template_without_pcb_is_an_error():
    sch = eprj3.new_document("SCH_PAGE", "0123456789abcdef", "fedcba9876543210", 1)
    with pytest.raises(eprj3.Eprj3Error, match="没有 PCB 文档"):
        converted(template=eprj3.dumps([sch]))


def test_same_named_footprints_that_differ_are_kept_apart():
    board = make_board()
    moved = [p if p.index != 5 else pad(5, "2", 2, 0, 1200 - 25, 500, layer=32) for p in board.pads]  # R3 的焊盘 2 挪了 5 mil
    _, conv, docs = converted(make_board(pads=moved))
    assert conv.shared_footprints == {"R0402": 2}
    assert {r.body["title"] for r in records(docs, "FOOTPRINT", "META")} == {"R0402", "R0402_2", "CONN"}
    assert eprj3.check(docs) == []


def test_template_missing_inner_layer_gets_one():
    tpl = eprj3.new_document("PCB", "0123456789abcdef", "fedcba9876543210", 1)
    tpl.add("LAYER", '["LAYER",1]', {"layerId": 1, "layerType": "TOP", "layerName": "Top Layer", "use": True})
    _, _, docs = converted(template=eprj3.dumps([tpl]))
    pcb = next(d for d in docs if d.doc_type == "PCB")
    inner = next(r.body for r in pcb.records if r.id == '["LAYER",15]')
    assert (inner["layerType"], inner["use"]) == ("PLANE", True)
    assert eprj3.check(docs) == []


def client_text(body):
    """客户端 4.1.128 怎样放置一条文字：(起点, 书写方向, 朝上方向)。用小试验量出的约定，与写入器的公式分开写。

    顶面各层：不镜像时照常，镜像时书写方向反过来；底面各层正好相反。角度 φ 的镜像文字，书写方向是 (−cos φ, sin φ)。
    """
    a = math.radians(body["angle"])
    if body["mirror"] == (body["layerId"] in (2, 4, 6, 8)):
        return (body["x"], body["y"]), (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    return (body["x"], body["y"]), (-math.cos(a), math.sin(a)), (math.sin(a), math.cos(a))


@pytest.mark.parametrize("layer, mirrored", [(33, False), (34, True), (33, True), (34, False)])
@pytest.mark.parametrize("rotation", [0, 90, 200])
def test_texts_read_the_same_way_as_in_altium(layer, mirrored, rotation):
    """底层文字在客户端里会自动镜像，再写 mirror 就成了反字。按 Altium 的约定（先翻转再旋转）另算一遍来核对。"""
    t = replace(text(50, "R1", 800, 600, layer=layer), rotation=float(rotation), mirrored=mirrored, height=40 * MIL, stroke_width=8 * MIL)
    _, _, docs = converted(make_board(texts=[t]))
    (body,) = [r.body for r in records(docs, "PCB", "STRING")]
    (x, y), run, up = client_text(body)
    a = math.radians(rotation)
    want_run, want_up = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    if mirrored:
        want_run = (-want_run[0], -want_run[1])
    assert run == pytest.approx(want_run, abs=1e-6) and up == pytest.approx(want_up, abs=1e-6)
    # 大写字母的底边在锚点下方半个笔画，顶边在字高加半个笔画；起笔在锚点外半个笔画
    f, s = body["fontSize"], body["strokeWidth"]
    bottom = (x - 800) * up[0] + (y - 600) * up[1] + 0.219 * f - 0.22 * s
    start = (x - 800) * run[0] + (y - 600) * run[1]
    assert (bottom, bottom + 0.655 * f + 0.35 * s, start) == pytest.approx((-4, 44, -4), abs=0.01)


def test_text_inside_a_bottom_footprint_reads_normally():
    """封装总是按顶层画，底层器件里的镜像文字在封装里是正字，由客户端放到底面时翻过去。"""
    comp = Component(index=0, designator="U9", footprint="F", layer="BOTTOM", x=500 * MIL, y=500 * MIL, rotation=30.0)
    t = replace(text(5, "A", 520, 540, comp=0, layer=34), rotation=30.0, mirrored=True, height=40 * MIL, stroke_width=8 * MIL)
    _, _, docs = converted(make_board(components=[comp], pads=[pad(0, "1", 0, 0, 500, 500, layer=32)], texts=[t], tracks=[], arcs=[], fills=[], regions=[]))
    (body,) = [r.body for r in records(docs, "FOOTPRINT", "STRING")]
    assert (body["layerId"], body["mirror"], body["angle"]) == (3, False, 0)


def test_only_board_copper_is_written_as_line_or_arc():
    """客户端丢弃非铜层上的 LINE、ARC；封装里出现 ARC 时，这个器件和后面的器件都读不出来。"""
    board = make_board()
    silk = [track(50, None, 33, (10, 10), (90, 10)), track(51, None, 57, (10, 20), (90, 20))]
    arcs = [arc(50, None, 33, (500, 520), 10, (0.0, 90.0), comp=0), arc(51, None, 34, (300, 900), 20, (0.0, 180.0)), arc(52, 2, 1, (300, 800), 20, (0.0, 180.0))]
    _, _, docs = converted(make_board(tracks=board.tracks + silk, arcs=arcs))
    assert not records(docs, "FOOTPRINT", "LINE") and not records(docs, "FOOTPRINT", "ARC")
    assert {r.body["layerId"] for r in records(docs, "PCB", "LINE")} == {1}
    assert [r.body["layerId"] for r in records(docs, "PCB", "ARC")] == [1]
    drawn = [r.body for r in records(docs, "PCB", "POLY") if r.body["polyType"] == "NORMAL"]
    assert sorted((b["layerId"], b["path"][2]) for b in drawn) == [(3, "L"), (4, "ARC"), (14, "L"), (15, "L")]  # 15 是内电层上的分割线
    assert [10, 20, "ARC", 90, 0, 30] in [r.body["path"] for r in records(docs, "FOOTPRINT", "POLY")]
    assert eprj3.check(docs) == []


def test_component_copper_with_a_net_is_written_on_the_board():
    """客户端不认封装内图元的网络：散热焊盘下的过孔、加大焊盘的铜皮留在封装里就成了无网络的铜。"""
    board = make_board()
    vias = board.vias + [Via(index=1, net=0, x=500 * MIL, y=500 * MIL, diameter=20 * MIL, hole=10 * MIL, layer_start=1, layer_end=32, component=0),
                         Via(index=2, net=None, x=510 * MIL, y=520 * MIL, diameter=20 * MIL, hole=10 * MIL, layer_start=1, layer_end=32, component=0)]
    fills = [Fill(index=0, layer=1, net=1, component=0, x1=505 * MIL, y1=490 * MIL, x2=540 * MIL, y2=510 * MIL, rotation=0.0)]
    _, conv, docs = converted(make_board(vias=vias, fills=fills))
    assert sorted(r.body["netName"] for r in records(docs, "PCB", "VIA")) == ["GND", "GND"]
    assert len(records(docs, "FOOTPRINT", "VIA")) == 1  # 没有网络的定位孔留在封装里
    assert "VCC" in [r.body["netName"] for r in records(docs, "PCB", "FILL")] and not records(docs, "PCB", "FOOTPRINT_NET")
    assert conv.notes["属于器件、带网络的铜皮和过孔写成板上的图元，移动器件时不会跟着走"] == 2


def test_keepout_fill_is_not_copper():
    fill = Fill(index=0, layer=1, net=None, component=None, x1=0, y1=0, x2=100 * MIL, y2=50 * MIL, rotation=0.0, keepout=True)
    _, conv, docs = converted(make_board(fills=[fill], tracks=[], regions=[]))
    assert not records(docs, "PCB", "FILL")
    region = records(docs, "PCB", "REGION")[0].body
    assert (region["layerId"], region["regionType"]) == (1, "PROHIBIT") and conv.notes["禁止布线填充写成禁止区域"] == 1


def test_components_with_different_descriptions_keep_their_own():
    board = make_board()
    parts = [replace(c, description={"R1": "电阻 10kΩ", "R2": "电阻 10kΩ", "R3": "Resistor"}.get(c.designator, "")) for c in board.components]
    _, conv, docs = converted(make_board(components=parts))
    assert conv.footprints == 2 and conv.devices == 3  # 封装照样共用，R3 的描述不同，单独一个器件文档
    described = {d.uuid: r.body["attributes"]["Description"] for d in docs if d.doc_type == "DEVICE" for r in d.records if r.type == "META"}
    attrs = {(r.body["parentId"], r.body["key"]): r.body["value"] for r in records(docs, "PCB", "ATTR")}
    names = {cid: v for (cid, key), v in attrs.items() if key == "Designator"}
    assert {names[cid]: described[v] for (cid, key), v in attrs.items() if key == "Device"} == {"R1": "电阻 10kΩ", "R2": "电阻 10kΩ", "R3": "Resistor", "J1": ""}


def test_truetype_text_gets_a_sensible_stroke():
    """TrueType 文字的笔画宽度字段没有意义，C4 里 2 mm 高的字写着 10 mm。"""
    label = replace(text(1, "迁证", 50, 950), font_type=1, stroke_width=round(393.7 * MIL))
    _, _, docs = converted(make_board(texts=[label]))
    assert [r.body["strokeWidth"] for r in records(docs, "PCB", "STRING")] == [pytest.approx(5.739, abs=1e-3)]  # 字号的 1/10


def test_text_without_height_keeps_the_smallest_size_the_format_allows():
    """X80 的机械层上有两条字高是 0 的文字，在 Altium 里看不见。字号写 0，客户端 4.1.148 的 format validate 会报错。"""
    flat = replace(text(1, "CONNECTOR B", 50, 950), height=0, stroke_width=0)
    _, _, docs = converted(make_board(texts=[flat]))
    assert [(r.body["text"], r.body["fontSize"], r.body["strokeWidth"]) for r in records(docs, "PCB", "STRING")] == [("CONNECTOR B", 1, 0)]


def test_plane_copper_and_split_lines():
    """内电层：铜皮写进 LAYER_FILL，角度放大 10 倍；分割线、边框线写成 POLY；孔在内电层上没有焊环。"""
    def zone(index, net, x0, x1):
        corners = ((x0, 20), (x1, 20), (x1, 980), (x0, 980))
        return Polygon(index, "", 39, net, "", 0, tuple(Vertex(*mils(x, y)) for x, y in corners))

    board = make_board()
    rules = [Rule("C", "PlaneConnect", True, 1, "All", params={"PLANECONNECTSTYLE": "Direct"}), Rule("G", "PlaneClearance", True, 1, "All", params={"CLEARANCE": "10mil"})]
    split = [track(60, None, 39, (1000, 0), (1000, 1000), 20), track(61, None, 39, (0, 0), (2000, 0), 40, plane_border=True)]
    _, _, docs = converted(make_board(polygons=[zone(0, 0, 20, 990), zone(1, 1, 1010, 1980)], rules=rules, tracks=board.tracks[:3] + split))
    layer = records(docs, "PCB", "LAYER_FILL")
    assert [r.id for r in layer] == ['["LAYER_FILL",15]'] and {f["netName"] for f in layer[0].body["fill"]} == {"GND", "VCC"}
    paths = [p for f in layer[0].body["fill"] for p in f["path"]]
    assert [80, 100, "ARC", 1800, 120, 100, "ARC", 1800, 80, 100] not in paths and [40, 100, "ARC", 1800, 160, 100, "ARC", 1800, 40, 100] in paths  # 安装孔 100 + 两边各 10
    lines = [r.body for r in records(docs, "PCB", "POLY") if r.body["layerId"] == 15]
    assert [(b["path"], b["width"]) for b in lines] == [([1000, 0, "L", 1000, 1000], 20), ([0, 0, "L", 2000, 0], 40)]
    assert all(r.body["unusedInnerLayers"] == [15] for r in records(docs, "PCB", "VIA"))
    assert eprj3.check(docs) == []
    layer[0].body["fill"][0]["netName"] = "NOPE"
    assert any("LAYER_FILL" in p and "NOPE" in p for p in eprj3.check(docs))


def test_through_pads_tell_the_client_which_planes_they_join():
    """接着内电层的焊盘写出它在这一层的形状，不接的隐藏。都隐藏的话，客户端重建内电层后 GND 引脚会断开。"""
    whole = Polygon(0, "", 39, 1, "", 0, tuple(Vertex(*mils(x, y)) for x, y in ((20, 20), (1980, 20), (1980, 980), (20, 980))))  # 整层 VCC
    relief = {"PLANECONNECTSTYLE": "Relief", "RELIEFEXPANSION": "8mil", "RELIEFAIRGAP": "10mil", "RELIEFCONDUCTORWIDTH": "10mil", "RELIEFENTRIES": "4"}
    rules = [Rule("C", "PlaneConnect", True, 1, "All", params=relief), Rule("G", "PlaneClearance", True, 1, "All", params={"CLEARANCE": "10mil"})]
    board = make_board()
    # J2、J3 与 J1 同一种封装。J2 的 2 脚接 GND 而不是 VCC；J3 接法与 J1 相同，但 2 脚旁边有过孔，那圈铜只剩 4 mil
    j1, offsets = board.components[3], {4: -900, 5: -450}
    comps = board.components + [replace(j1, index=i, designator=f"J{i - 2}", x=j1.x + dx * MIL) for i, dx in offsets.items()]
    pads = board.pads[:-1] + [replace(p, index=100 * i + p.index, component=i, x=p.x + dx * MIL, net=0 if i == 4 and p.name == "2" else p.net)
                              for i, dx in offsets.items() for p in board.pads if p.component == 3]
    near = Via(index=9, net=2, x=(1600 - 450 + 10 + 4 + 14) * MIL, y=800 * MIL, diameter=12 * MIL, hole=8 * MIL, layer_start=1, layer_end=32)
    _, conv, docs = converted(make_board(components=comps, pads=pads, vias=[near], polygons=[whole], rules=rules))
    assert conv.shared_footprints == {"CONN": 2}
    names = {r.body["parentId"]: r.body["value"] for r in records(docs, "PCB", "ATTR") if r.body["key"] == "Designator"}
    uuid = {names[r.body["parentId"]]: r.body["value"] for r in records(docs, "PCB", "ATTR") if r.body["key"] == "Footprint"}
    assert uuid["J1"] == uuid["J3"] != uuid["J2"]
    pad = {d.uuid: {r.body["num"]: r.body for r in d.records if r.type == "PAD"} for d in docs if d.doc_type == "FOOTPRINT"}
    joined, cut = pad[uuid["J1"]]["2"], pad[uuid["J2"]]["2"]
    # 槽孔 20 × 50，槽与焊盘的长边垂直；最窄的一圈是 J3 的 4 mil
    assert joined["specialPad"] == [{"startLayer": 15, "endLayer": 15, "pad": {"padType": "OVAL", "width": 28, "height": 58}}]
    assert joined["unusedInnerLayers"] == [] and joined["defaultPad"]["width"] == 80
    assert cut["specialPad"] == [] and cut["unusedInnerLayers"] == [15]
    assert pad[uuid["J1"]]["3"]["unusedInnerLayers"] == []  # 贴片焊盘与内电层无关


MASK_RULES = [Rule("Solder", "SolderMaskExpansion", True, 1, "All", params={"EXPANSION": "2.5mil"}), Rule("Paste", "PasteMaskExpansion", True, 1, "All", params={"EXPANSION": "-1mil"})]
EXPANSIONS = ("topSolderExpansion", "bottomSolderExpansion", "topPasteExpansion", "bottomPasteExpansion")


def test_mask_openings_follow_the_rule_or_carry_all_values():
    """按规则的留空，另写一条默认规则；自己设过的把几个值全写上：只写一部分，客户端会把其余的当成 0。"""
    board = make_board()
    by_rule, never = MaskSetting((25_000, 25_000), False, -10_000), -393_700_787
    special = {6: MaskSetting((10_000, 30_000), True, 0), 8: MaskSetting((0, 0), True, never, True)}
    pads = [replace(p, mask=special.get(p.index, by_rule)) for p in board.pads]
    vias = [replace(board.vias[0], index=i, x=(900 + 100 * i) * MIL, mask=m) for i, m in enumerate((by_rule, replace(by_rule, tented=(True, False))))]
    _, _, docs = converted(make_board(pads=pads, vias=vias, rules=MASK_RULES))
    rules = {json.loads(r.id)[1]: r.body["ruleContext"] for r in records(docs, "PCB", "RULE")}
    assert [rules["SOLDER"][k] for k in ("padTopExpan", "padBotExpan", "viaTopExpan", "viaBotExpan")] == [2.5] * 4 and rules["PASTE"]["padTopExpan"] == -1
    written = {r.body["num"]: [r.body[k] for k in EXPANSIONS] for d in docs if d.doc_type == "FOOTPRINT" and any(r.body and r.body.get("title") == "CONN" for r in d.records) for r in d.records if r.type == "PAD"}
    assert written == {"1": [1, 3, -1, -1], "2": [None] * 4, "3": [0, 0, -1000, -1000], "4": [None] * 4}
    assert [[r.body[k] for k in EXPANSIONS[:2]] for r in records(docs, "PCB", "VIA")] == [[None, None], [-1000, 2.5]]
    assert eprj3.check(docs) == []


def test_mask_openings_swap_sides_in_bottom_footprints():
    """封装总是按顶层画：底层器件的通孔焊盘，板上顶面的开窗对应封装里的底面。"""
    comp = Component(index=0, designator="J9", footprint="TH", layer="BOTTOM", x=500 * MIL, y=500 * MIL, rotation=0.0)
    one = replace(pad(0, "1", 0, 0, 500, 500, layer=74, size=(60, 60), shape="round", hole=30, hole_shape="round"), mask=MaskSetting((10_000, 30_000), True))
    _, _, docs = converted(make_board(components=[comp], pads=[one], texts=[], tracks=[], arcs=[], fills=[], regions=[], rules=MASK_RULES))
    (body,) = [r.body for r in records(docs, "FOOTPRINT", "PAD")]
    assert [body[k] for k in EXPANSIONS[:2]] == [3, 1]


def test_mask_rules_replace_those_of_the_template():
    tpl = eprj3.new_document("PCB", "0123456789abcdef", "0123456789abcdef", 1)
    tpl.add("RULE", '["RULE","SOLDER","mine"]', {"ruleState": "DEFAULT", "ruleContext": {"padTopExpan": 9}})
    tpl.add("RULE", '["RULE","TRACK","mine"]', {"ruleState": "DEFAULT", "ruleContext": {}})
    _, _, docs = converted(make_board(rules=MASK_RULES), template=eprj3.dumps([tpl]))
    kept = ['["RULE","OTHER","器件和孔的间距不限"]', '["RULE","PASTE","pasteMaskExpansion"]', '["RULE","RADIUS","过孔大小不限"]', '["RULE","SOLDER","solderMaskExpansion"]', '["RULE","TRACK","线宽不限"]']
    assert sorted(r.id for r in records(docs, "PCB", "RULE")) == kept  # 模板里的都换掉了：原设计没有线宽规则，也不能用模板的
    _, _, docs = converted(template=eprj3.dumps([tpl]))  # 源文件里没有开窗规则时不动模板的
    assert '["RULE","SOLDER","mine"]' in [r.id for r in records(docs, "PCB", "RULE")]


def test_openings_set_on_copper_become_shapes_on_the_mask_layers():
    """接了网络的铜皮写在板上，它的开窗也写在板上；没接网络的留在封装里，开窗跟着进封装。"""
    board = make_board()
    fills = board.fills + [Fill(index=1, layer=1, net=None, component=0, x1=505 * MIL, y1=490 * MIL, x2=540 * MIL, y2=510 * MIL, rotation=0.0)]
    openings = [CopperOpening("regions", 0, 0, None), CopperOpening("fills", 0, "rule", 0), CopperOpening("fills", 1, 10_000, None), CopperOpening("tracks", 0, 5_000, None)]
    _, _, docs = converted(make_board(fills=fills, copper_openings=openings, rules=MASK_RULES))
    on = lambda kind, record, layer: [r.body for r in records(docs, kind, record) if r.body["layerId"] == layer]
    fill, region = on("PCB", "FILL", 5)
    copper = next(b for b in on("PCB", "FILL", 1) if b["netName"] == "GND" and len(b["path"][0]) == len(region["path"][0]))
    assert region["path"] == copper["path"] and region["netName"] == ""
    assert len(on("PCB", "FILL", 7)) == 1  # 填充的锡膏开窗，扩展 0
    xs = [v for v in fill["path"][0] if not isinstance(v, str)]
    assert max(xs) - min(xs) > 0
    (track,) = [b for b in on("PCB", "POLY", 5)]
    assert track["width"] == 11 and track["path"] == [520, 500, "L", 800, 480]  # 线宽 10，两边各扩 0.5
    (own,) = on("FOOTPRINT", "FILL", 5)
    assert sorted({v for v in own["path"][0] if not isinstance(v, str)}) == [-11, 4, 11, 41]
    _, _, docs = converted(make_board(fills=fills, copper_openings=[CopperOpening("fills", 0, -200 * MIL, None)], rules=MASK_RULES))
    assert not [r for r in records(docs, "PCB", "FILL") if r.body["layerId"] == 5]  # 缩没了的不写，也不能翻过来


def outline_arcs(path):
    """路径里的圆弧：[(起点, 扫过角, 终点)]，由端点和扫过角倒推出圆心和半径，和客户端的算法一样。"""
    out, point, k = [], (path[0], path[1]), 2
    mode = "L"
    while k < len(path):
        if isinstance(path[k], str):
            mode, k = path[k], k + 1
            continue
        if mode == "ARC":
            sweep, x, y = path[k:k + 3]
            half = math.radians(sweep) / 2
            t = 0.5 / math.tan(half) if abs(math.sin(half)) < 1 else 0.0
            centre = (point[0] + x) / 2 - (y - point[1]) * t, (point[1] + y) / 2 + (x - point[0]) * t
            out.append((centre, math.dist(centre, point), sweep))
            point, k = (x, y), k + 3
        else:
            point, k = (path[k], path[k + 1]), k + 2
    return out


def test_board_outline_arc_whose_end_is_off_the_circle():
    """大圆弧的终点离圆周 1 mil：Altium 照圆心和半径画。直接用端点倒推，圆心会偏，整段弧都不对。"""
    r, cx, cy = 700.0, 1000.0, 800.0
    on = lambda angle, radius: (cx + radius * math.cos(math.radians(angle)), cy + radius * math.sin(math.radians(angle)))
    (x0, y0), (x1, y1) = on(60, r), on(120, r + 1)
    outline = [Vertex(*mils(x0, y0), arc=True, cx=round(cx * MIL), cy=round(cy * MIL), radius=round(r * MIL), start_angle=120.0, end_angle=60.0), Vertex(*mils(x1, y1)), Vertex(*mils(cx, cy + 900))]
    _, _, docs = converted(make_board(outline=outline))
    (path,) = [r.body["path"] for r in records(docs, "PCB", "POLY") if r.body["polyType"] == "BOARD_OUTLINE"]
    (centre, radius, sweep), = outline_arcs(path)
    assert centre == pytest.approx((cx, cy), abs=0.01) and radius == pytest.approx(r, abs=0.01) and sweep == pytest.approx(-300, abs=0.01)


def test_round_cutout_is_two_half_circles_on_the_multi_layer():
    """板内开槽写成多层上的填充，客户端当成槽孔。整圆的起点和终点重合，要拆成两段，否则客户端会丢掉。"""
    ring = (Vertex(*mils(540, 500), arc=True, cx=500 * MIL, cy=500 * MIL, radius=40 * MIL, start_angle=0.0, end_angle=360.0),)
    hole = Region(index=7, layer=56, net=None, polygon=None, component=0, keepout=False, kind=0, outline=ring, cutout=True)
    square = replace(hole, index=8, component=None, outline=tuple(Vertex(*mils(x, y)) for x, y in ((900, 100), (950, 100), (950, 150), (900, 150))))
    _, _, docs = converted(make_board(regions=[hole, square]))
    (inside,) = [r.body for r in records(docs, "FOOTPRINT", "FILL") if r.body["layerId"] == 12]
    arcs = outline_arcs(inside["path"][0])
    assert [round(abs(s)) for _, _, s in arcs] == [180, 180] and all(radius == pytest.approx(40) for _, radius, _ in arcs)
    assert [len(r.body["path"][0]) for r in records(docs, "PCB", "FILL") if r.body["layerId"] == 12] == [11]
    assert not [r for r in records(docs, "PCB", "REGION") if r.body["layerId"] == 12 and len(r.body["path"][0]) == 11]  # 不再当成禁止布线区


# ---- 盲测查出来的几种焊盘、铜皮和文字 ----


def one_part(pads, *, layer="TOP", rotation=0.0, layers=None, **kw):
    """一个放在 (500, 500) 的器件，只有给定的焊盘；默认两层板。"""
    comp = Component(index=0, designator="U1", footprint="ODD", layer=layer, x=500 * MIL, y=500 * MIL, rotation=rotation)
    base = dict(components=[comp], pads=pads, texts=[], tracks=[], arcs=[], fills=[], regions=[], vias=[], layers=layers or [Layer(1, "Top", False, 1), Layer(32, "Bottom", False, 1)])
    return make_board(**{**base, **kw})


@pytest.mark.parametrize("layer", ["TOP", "BOTTOM"])
@pytest.mark.parametrize("angle", [0, 30, 180, 270])
def test_hole_off_the_centre_of_its_pad(layer, angle):
    """Altium 的坐标是孔，偏移从孔指向铜皮；客户端的坐标是铜皮中心，偏移从那里指向孔，随焊盘转。用真的客户端逐种方向核对过。"""
    shifted = pad(0, "1", 0, 0, 600, 500, layer=74, size=(100, 50), hole=30, hole_shape="round", rotation=angle, offsets=(mils(30, 10),) * 3)
    board, _, docs = converted(one_part([shifted], layer=layer, rotation=float(angle)))
    assert readback.compare(board, docs).ok  # 读回的是孔的位置
    body = records(docs, "FOOTPRINT", "PAD")[0].body
    comp = records(docs, "PCB", "COMPONENT")[0].body
    x, y = writer.Placement(comp["x"], comp["y"], comp["angle"], comp["layerId"] == 2).to_board(body["centerX"], body["centerY"])
    assert (x, y) == pytest.approx([v / MIL for v in shifted.centre(1)], abs=1e-3)
    assert math.hypot(body["padOffsetX"], body["padOffsetY"]) == pytest.approx(math.hypot(30, 10), abs=1e-3)


def l_shape(x, y, s=1):
    return tuple(Vertex(*mils(x + dx, y + s * dy)) for dx, dy in ((-60, -30), (90, -30), (90, 20), (20, 20), (20, 70), (-60, 70)))


def custom(p, *shapes):
    """自定义形状的焊盘和它的区域。shapes：(层, 轮廓)。"""
    return replace(p, custom=tuple((layer, k) for k, (layer, _) in enumerate(shapes))), [Region(k, layer, None, None, p.component, False, 0, ring, pad=p.index) for k, (layer, ring) in enumerate(shapes)]


def test_custom_pad_on_one_side_is_a_polygon_pad():
    p, regions = custom(pad(0, "1", 0, 0, 600, 500, size=(20, 20), shape="round"), (1, l_shape(600, 500)))
    board, _, docs = converted(one_part([p], regions=regions))
    body = records(docs, "FOOTPRINT", "PAD")[0].body
    assert body["defaultPad"]["padType"] == "POLYGON" and set(eprj3.path_points(body["defaultPad"]["path"])) == {(v.x / MIL - 500, v.y / MIL - 500) for v in l_shape(600, 500)}
    assert not records(docs, "PCB", "FILL") and readback.compare(board, docs).ok


@pytest.mark.parametrize("shapes, layers, polygon", [
    ([(1, l_shape(600, 500)), (32, l_shape(600, 500))], 2, True),  # 两面一样
    ([(32, l_shape(600, 500))], 2, False),  # 只有底面是异形
    ([(1, l_shape(600, 500)), (32, l_shape(600, 500, -1))], 2, False),  # 两面不一样
    ([(1, l_shape(600, 500)), (32, l_shape(600, 500))], 3, False),  # 中间层上是普通的圆
])
def test_custom_through_pad(shapes, layers, polygon):
    """客户端的一个焊盘只有一个多边形，各层都照它画。各层形状不同时，写成现成形状，多出来的铜皮和开窗写成板上的填充。"""
    stack = [Layer(1, "Top", False, 1), *[Layer(2, "Mid", False, 1)] * (layers - 2), Layer(32, "Bottom", False, 1)]
    p, regions = custom(pad(0, "1", 0, 0, 600, 500, layer=74, size=(50, 50), shape="round", hole=30, hole_shape="round", mask=MaskSetting((4 * MIL, 4 * MIL), True)), *shapes)
    board, conv, docs = converted(one_part([p], regions=regions, layers=stack))
    body, fills = records(docs, "FOOTPRINT", "PAD")[0].body, [r.body for r in records(docs, "PCB", "FILL")]
    assert eprj3.check(docs) == [] and readback.compare(board, docs).ok
    if polygon:
        assert body["defaultPad"]["padType"] == "POLYGON" and body["specialPad"] == [] and not fills
        return
    assert body["defaultPad"]["padType"] == "ELLIPSE" and body["specialPad"] == []
    sides = {1: 1, 32: 2}
    assert sorted((f["layerId"], f["netName"]) for f in fills) == sorted([(sides[layer], "GND") for layer, _ in shapes] + [({1: 5, 32: 6}[layer], "") for layer, _ in shapes])
    masks = [p for f in fills if f["layerId"] in (5, 6) for p in eprj3.path_points(f["path"][0])]
    assert (min(x for x, _ in masks), max(x for x, _ in masks)) == pytest.approx((536, 694))  # 开窗每边放大 4
    assert conv.notes["各层形状不同的异形焊盘，多出来的铜皮和开窗写成了板上的填充，移动器件时不会跟着走"] == 1


def test_custom_shape_replaces_the_basic_one():
    """盲测 D25：基本形状比自定义的区域长，伸出去的部分原厂文件里没有。"""
    small = tuple(Vertex(*mils(x, y)) for x, y in ((580, 480), (620, 480), (620, 520), (580, 520)))
    flat, regions = custom(pad(0, "1", 0, 0, 600, 500, size=(120, 20), shape="round"), (1, small))
    board, _, docs = converted(one_part([flat], regions=regions))
    assert pad_copper(board, flat, 1, 1 / MIL).bounds == (580, 480, 620, 520)
    assert set(eprj3.path_points(records(docs, "FOOTPRINT", "PAD")[0].body["defaultPad"]["path"])) == {(80, -20), (120, -20), (120, 20), (80, 20)}
    # 通孔焊盘只有底面是这样：焊盘的那一面缩到和孔一样大，区域另写成填充
    drilled, regions = custom(pad(0, "1", 0, 0, 600, 500, layer=74, size=(120, 20), shape="octagon", hole=12, hole_shape="round"), (32, small))
    _, _, docs = converted(one_part([drilled], regions=regions))
    body = records(docs, "FOOTPRINT", "PAD")[0].body
    assert body["defaultPad"] == {"padType": "OVAL", "width": 120, "height": 20}
    assert body["specialPad"] == [{"startLayer": 2, "endLayer": 2, "pad": {"padType": "ELLIPSE", "width": 12, "height": 12}}]
    areas = {f["layerId"]: abs(writer._signed_area(eprj3.path_points(f["path"][0]))) for f in (r.body for r in records(docs, "PCB", "FILL")) if f["netName"]}
    assert areas == {1: pytest.approx(120 * 20 - 2 * 5 * 5), 2: pytest.approx(1600)}  # 顶面的八边形、底面的区域


def areas(docs, doc_type, layer, net=None):
    """某一层上各个填充的面积，平方 mil。"""
    return sorted(round(abs(writer._signed_area(eprj3.path_points(r.body["path"][0])))) for r in records(docs, doc_type, "FILL")
                  if r.body["layerId"] == layer and (net is None or r.body["netName"] == net))


@pytest.mark.parametrize("side, rotation", [("TOP", 0.0), ("BOTTOM", 90.0)])
def test_surface_pad_with_a_hole_or_in_several_pieces(side, rotation):
    """贴片焊盘只有一层：最大的一块写成多边形焊盘，里面的洞用零宽的缝连出去，其余几块写成填充。不能写成基本形状，那会把洞填上。"""
    layer, paint = (1, (5, 7)) if side == "TOP" else (32, (6, 8))
    ring = Region(0, layer, None, None, 0, False, 0, tuple(Vertex(*mils(x, y)) for x, y in ((570, 470), (630, 470), (630, 530), (570, 530))),
                  (tuple(mils(x, y) for x, y in ((580, 480), (620, 480), (620, 520), (580, 520))),), pad=0)
    loose = replace(ring, index=1, holes=(), outline=tuple(Vertex(*mils(x, y)) for x, y in ((650, 490), (670, 490), (670, 510), (650, 510))))
    p = pad(0, "1", 0, 0, 600, 500, layer=layer, size=(60, 60), shape="round", mask=MaskSetting((4 * MIL, 4 * MIL), True, 0, True), custom=((layer, 0), (layer, 1)))
    board, conv, docs = converted(one_part([p], regions=[ring, loose], layer=side, rotation=rotation))
    body = records(docs, "FOOTPRINT", "PAD")[0].body
    assert body["defaultPad"]["padType"] == "POLYGON" and abs(writer._signed_area(eprj3.path_points(body["defaultPad"]["path"]))) == pytest.approx(60 * 60 - 40 * 40)
    assert areas(docs, "PCB", 1 if side == "TOP" else 2, "GND") == [400]
    assert [areas(docs, "PCB", k) for k in paint] == [[pytest.approx(28 * 28, abs=15)], [400]]  # 阻焊每边大 4，拐角是圆的；锡膏一样大
    assert pad_copper(board, p, layer, 1 / MIL).area == pytest.approx(2000 + 400) and any("不连在一起的异形焊盘" in n for n in conv.notes)


def test_custom_through_pad_that_joins_a_plane():
    """接着内电层就不能写成多边形焊盘。基本形状伸出自定义形状的，每一层都要缩回去，中间层也不例外。"""
    small = lambda half: tuple(Vertex(*mils(x, y)) for x, y in ((600 - half, 500 - half), (600 + half, 500 - half), (600 + half, 500 + half), (600 - half, 500 + half)))
    stack = [Layer(1, "Top", False, 1), Layer(2, "Mid1", False, 1), Layer(3, "Mid2", False, 1), Layer(32, "Bottom", False, 1)]
    p, regions = custom(pad(0, "1", 0, 0, 600, 500, layer=74, size=(120, 20), shape="round", hole=12, hole_shape="round"), (1, small(20)), (2, small(22)), (32, small(24)))
    board, _, docs = converted(one_part([p], regions=regions, layers=stack))
    body = records(docs, "FOOTPRINT", "PAD")[0].body
    assert body["defaultPad"] == {"padType": "ELLIPSE", "width": 12, "height": 12} and body["specialPad"] == []  # 各层都和孔一样大，会被钻掉
    oval = 120 * 20 - (4 - math.pi) * 10 * 10
    assert [areas(docs, "PCB", k, "GND") for k in (1, 15, 16, 2)] == [[1600], [44 * 44], [pytest.approx(oval, abs=10)], [48 * 48]]  # 第三层没有自定义形状，补上基本形状
    assert eprj3.check(docs) == [] and readback.compare(board, docs).ok


def test_drawn_and_buried_pads_keep_their_custom_shape():
    layers = [Layer(1, "Top", False, 1), Layer(2, "Mid", False, 1), Layer(32, "Bottom", False, 1)]
    drawn, first = custom(pad(0, "1", 0, None, 600, 500, layer=35, size=(20, 20), shape="round"), (35, l_shape(600, 500)))
    buried, second = custom(pad(1, "2", 0, 1, 600, 800, layer=2, size=(20, 20), shape="round"), (2, l_shape(600, 800)))
    buried = replace(buried, custom=((2, 1),))
    board, _, docs = converted(one_part([drawn, buried], regions=first + [replace(second[0], index=1)], layers=layers))
    whole = round(150 * 50 + 80 * 50)
    assert areas(docs, "FOOTPRINT", 7) == [whole] == areas(docs, "PCB", 15, "VCC")
    assert Source(board).artwork(35).area / 0.0254**2 == pytest.approx(whole) == Source(board).artwork(2).area / 0.0254**2


def test_guesses_are_owned_up_to():
    """没有原厂文件作证时，靠猜的地方要让结论停在“需要人工确认”。"""
    lost = Via(0, 1, 700 * MIL, 500 * MIL, 24 * MIL, 12 * MIL, 1, 7)  # 第 7 层不在叠层里
    bare = Via(1, 1, 800 * MIL, 500 * MIL, 30 * MIL, 12 * MIL, 1, 32, mask=MaskSetting((4 * MIL, 4 * MIL), True), stack=(0, *[30 * MIL] * 31))
    octagon = pad(0, "1", 0, 0, 600, 500, size=(60, 60), shape="octagon")
    for version, unsure in (("Release 17.1", False), ("Release 20.0", True), ("Release 23.6", False)):
        _, conv, docs = converted(one_part([octagon], vias=[lost, bare], format_version=version))
        assert any("八边形焊盘" in n for n in conv.notes) == unsure
    assert conv.notes.effect("起止层不在叠层里的过孔写成了通孔") == "lost" and conv.notes.effect("过孔在顶面或底面上的直径比孔还小，按那一面没有焊环处理") == "assumed"
    written = records(docs, "PCB", "VIA")[1].body
    assert (written["viaDiameter"], written["topSolderExpansion"], written["bottomSolderExpansion"]) == (12, -2, 13)  # 开窗照原来的大小：顶面 8，底面 38
    assert (len(areas(docs, "PCB", 1, "VCC")), len(areas(docs, "PCB", 2, "VCC"))) == (0, 1)  # 底面的焊环写成填充


def test_octagon_without_copper_on_one_side():
    """底面尺寸是 0 的八边形焊盘，开窗又比焊盘大：算倒角时不能除以 0。"""
    p = pad(0, "1", 0, 0, 600, 500, layer=74, size=(60, 60), shape="octagon", hole=30, hole_shape="round", size_mid=mils(60, 60), shape_mid="round", size_bottom=(0, 0), shape_bottom="octagon",
            stack_mode=1, mask=MaskSetting((4 * MIL, 4 * MIL), True))
    board, conv, docs = converted(one_part([p]))
    assert {(w.layer, w.width // MIL, w.radius // MIL) for w in Masks(board).windows()} == {(37, 68, 17), (38, 8, 2)}
    assert areas(docs, "PCB", 1, "GND") == [60 * 60 - 2 * 15 * 15] and areas(docs, "PCB", 2) == [] and not any("没有面积" in n for n in conv.notes)


def test_blind_and_buried_vias_name_the_layers_they_pass():
    """起止层写在规则里，过孔用名字引用。客户端照此按每一对层各出一个钻孔文件，用盲测 D38 核对过。"""
    layers = [Layer(1, "Top", False, 1), Layer(4, "In1", False, 1), Layer(39, "GND", True, 1), Layer(3, "In3", False, 1), Layer(32, "Bottom", False, 1)]
    spans = [(), (1, 4), (4, 39, 3), (1, 4)]
    vias = [Via(k, 1, (600 + 50 * k) * MIL, 500 * MIL, 10 * MIL, 4 * MIL, 1, 32, component=0 if k == 3 else None, layers=s) for k, s in enumerate(spans)]
    board, conv, docs = converted(one_part([], layers=layers, vias=vias))
    assert not records(docs, "FOOTPRINT", "VIA")  # 封装里没有内层，属于器件的也写在板上
    assert [(r.body["viaType"], r.body["ruleName"], r.body["unusedInnerLayers"]) for r in records(docs, "PCB", "VIA")] == [
        ("NORMAL", "", [16]), ("BLIND", "L1-L2", []), ("BLIND", "L2-L4", [16]), ("BLIND", "L1-L2", [])]
    (rule,) = [r for r in records(docs, "PCB", "RULE") if json.loads(r.id)[1] == "BLIND"]
    assert [(c["name"], c["staLayerId"], c["endLayerId"]) for c in rule.body["ruleContext"]["blinds"]["content"]] == [("L1-L2", 1, 15), ("L2-L4", 15, 17)]
    assert not any("写成了通孔" in n for n in conv.notes) and readback.compare(board, docs).ok
    assert not any("盲孔" in n for n in conv.notes)  # 经过内电层的，照通孔的规则避让或连接，用验收 V20 的 1057 处核对过，不再算推测
    _, _, docs = converted()
    assert not [r for r in records(docs, "PCB", "RULE") if json.loads(r.id)[1] == "BLIND"]


def test_designator_whose_text_was_emptied_is_hidden():
    """盲测 D14：位号文字是空的，Altium 不画；照器件上记的位号写出来，板上就多了字。"""
    texts = [text(0, "", 480, 540, comp=0, designator=True), text(1, "R2", 780, 540, comp=1, designator=True)]
    _, _, docs = converted(make_board(texts=texts))
    shown = {r.body["value"]: r.body["valueVisible"] for r in records(docs, "PCB", "ATTR") if r.body["key"] == "Designator"}
    assert shown["R1"] is False and shown["R2"] is True


def test_tented_drawing_on_the_mask_layer_is_not_written():
    pads = [pad(k, str(k), 0, None, 520, 500 + 60 * k, layer=37, mask=MaskSetting((0, 0), False, tented=(tent, False))) for k, tent in enumerate((True, False))]
    _, conv, docs = converted(one_part(pads))
    assert len(records(docs, "FOOTPRINT", "FILL")) == 1 and any("设了盖油" in n for n in conv.notes)


def test_rectangular_hole_is_written_as_a_slot():
    """写成 RECT，客户端只钻中间一个圆孔，引脚就插不进去了（盲测 D22）。正方形的照写，它和 Altium 都钻一个圆孔。"""
    long = pad(0, "1", 0, 0, 600, 500, layer=74, size=(80, 80), shape="round", hole=20, hole_shape="square", slot_length=50 * MIL, slot_rotation=90.0)
    _, conv, docs = converted(one_part([long, replace(long, index=1, name="2", y=700 * MIL, slot_length=0, slot_rotation=0.0)]))
    assert [r.body["hole"] for r in records(docs, "FOOTPRINT", "PAD")] == [{"holeType": "SLOT", "width": 50, "height": 20}, {"holeType": "RECT", "width": 20, "height": 20}]
    assert records(docs, "FOOTPRINT", "PAD")[0].body["relativeAngle"] == 90 and sum(n.startswith("长方孔写成了槽孔") for n in conv.notes) == 1


@pytest.mark.parametrize("size, regular, cut", [((60, 60), False, 15), ((60, 60), True, 60 * (1 - math.sqrt(0.5))), ((80, 40), True, 10)])
def test_corners_of_an_octagon(size, regular, cut):
    """切短边的四分之一；旧版 Altium 把长宽相等的画成正八边形。原厂的光圈就是这样（盲测 D22 是第一种，B2、D14 是第二种，B4、B5、B23 是第三种）。"""
    p = pad(0, "1", 0, 0, 600, 500, size=size, shape="octagon", regular_octagon=regular)
    board, _, docs = converted(one_part([p, pad(1, "", 0, None, 600, 700, size=size, shape="octagon", regular_octagon=regular, layer=33)]))
    corners = lambda points: sorted({(round(x, 2), round(y, 2)) for x, y in points})
    w, h = size[0] / 2, size[1] / 2
    wanted = corners([(sx * x + 100, sy * y) for x, y in ((w - cut, h), (w, h - cut)) for sx in (1, -1) for sy in (1, -1)])  # 器件在 (500, 500)
    assert corners(eprj3.path_points(records(docs, "FOOTPRINT", "PAD")[0].body["defaultPad"]["path"])) == wanted
    drawn = eprj3.path_points(records(docs, "FOOTPRINT", "FILL")[0].body["path"][0])  # 画在丝印上的
    assert corners((x, y - 200) for x, y in drawn) == wanted
    assert pad_copper(board, p, 1, 1 / MIL).area == pytest.approx(size[0] * size[1] - 2 * cut * cut)


def test_pad_without_copper_on_one_side():
    """各层分开设尺寸时，某一层是 0 就是那一层没有铜，不能照顶层的画（盲测 B2 的 USB 座定位脚）。"""
    p = pad(0, "0", 0, 0, 600, 500, layer=74, size=(40, 40), shape="round", hole=32, hole_shape="round", size_mid=mils(40, 40), shape_mid="round", size_bottom=(0, 0), shape_bottom="round", stack_mode=1)
    board, _, docs = converted(one_part([p]))
    assert not pad_copper(board, p, 1).is_empty and pad_copper(board, p, 32).is_empty
    body = records(docs, "FOOTPRINT", "PAD")[0].body
    assert body["defaultPad"] == {"padType": "ELLIPSE", "width": 40, "height": 40}
    assert body["specialPad"] == [{"startLayer": 2, "endLayer": 2, "pad": {"padType": "ELLIPSE", "width": 0, "height": 0}}]
    assert pad_copper(board, replace(p, stack_mode=0), 32).equals(pad_copper(board, p, 1))  # 各层相同的焊盘，另外两个尺寸可以不写


def test_octagon_that_joins_a_plane_is_not_a_polygon_pad():
    """写成多边形的话，内电层上的那一圈也会变成整个八边形，把散热连接的空隙填掉。"""
    plane = Polygon(0, "", 39, 0, "", 0, tuple(Vertex(*mils(x, y)) for x, y in ((20, 20), (1980, 20), (1980, 980), (20, 980))))
    connect = Rule("C", "PlaneConnect", True, 1, "All", params={"PLANECONNECTSTYLE": "Relief", "RELIEFEXPANSION": "20mil", "RELIEFAIRGAP": "10mil", "RELIEFCONDUCTORWIDTH": "10mil", "RELIEFENTRIES": "4"})
    layers = [Layer(1, "Top", False, 1), Layer(39, "GND", True, 1), Layer(32, "Bottom", False, 1)]
    octagon = pad(0, "1", 0, 0, 600, 500, layer=74, size=(80, 80), shape="octagon", hole=30, hole_shape="round")
    for net, kind, fills in ((0, "ELLIPSE", 2), (1, "POLYGON", 0)):
        _, _, docs = converted(one_part([replace(octagon, net=net)], layers=layers, polygons=[plane], rules=[connect]))
        body = records(docs, "FOOTPRINT", "PAD")[0].body
        assert body["defaultPad"]["padType"] == kind and len([r for r in records(docs, "PCB", "FILL") if r.body["layerId"] in (1, 2)]) == fills


def test_pads_drawn_on_silkscreen_and_on_inner_layers_are_not_pads():
    layers = [Layer(1, "Top", False, 1), Layer(2, "Mid", False, 1), Layer(32, "Bottom", False, 1)]
    pads = [pad(0, "1", 0, 0, 480, 500), pad(1, "2", 0, 1, 520, 500, layer=33), pad(2, "3", 0, 1, 520, 540, layer=2)]
    board, conv, docs = converted(one_part(pads, layers=layers))
    assert [r.body["num"] for r in records(docs, "FOOTPRINT", "PAD")] == ["1"] and readback.compare(board, docs).ok
    assert [r.body["layerId"] for r in records(docs, "FOOTPRINT", "FILL")] == [3]  # 丝印上的只是图形
    assert [(r.body["layerId"], r.body["netName"]) for r in records(docs, "PCB", "FILL")] == [(15, "VCC")]  # 内层上的是带网络的铜
    assert [p.name for p in board.copper_pads] == ["1", "3"] and [p.name for p in board.placed_pads] == ["1"]
    assert board.pad_netlist() == {("U1", "1"): "GND", ("U1", "3"): "VCC"}
    assert conv.notes["只画在内层上的焊盘写成了那一层的铜皮，器件里少了这个脚"] == 1


def test_removed_rings_stay_removed():
    """Altium 去掉了没用的焊环，铺铜就靠得更近；把焊环画回去会和铺铜短路。"""
    layers = [Layer(1, "Top", False, 1), Layer(2, "Mid1", False, 1), Layer(3, "Mid2", False, 1), Layer(32, "Bottom", False, 1)]
    p = pad(0, "1", 0, 0, 600, 500, layer=74, size=(60, 60), shape="round", hole=30, hole_shape="round", hidden=frozenset({3}))
    v = Via(index=0, net=1, x=700 * MIL, y=500 * MIL, diameter=24 * MIL, hole=12 * MIL, layer_start=1, layer_end=32, hidden=frozenset({2, 3}))
    _, _, docs = converted(one_part([p], layers=layers, vias=[v]))
    assert records(docs, "FOOTPRINT", "PAD")[0].body["unusedInnerLayers"] == [16]
    assert records(docs, "PCB", "VIA")[0].body["unusedInnerLayers"] == [15, 16]


def test_copper_whose_outline_touches_itself_is_split():
    """客户端会把这种轮廓中间围住的空洞也填上（盲测 B5）。"""
    ring = [(0, 0), (100, 0), (100, 50), (100, 100), (0, 100), (0, 0), (20, 20), (20, 80), (80, 80), (100, 50), (80, 20), (20, 20)]
    region = Region(0, 1, 0, None, None, False, 0, tuple(Vertex(*mils(x, y)) for x, y in ring))
    _, conv, docs = converted(one_part([], regions=[region]))
    fills = [r.body["path"][0] for r in records(docs, "PCB", "FILL")]
    flat = [eprj3.path_points(path) for path in fills]
    assert sum(abs(writer._signed_area(points)) for points in flat) == pytest.approx(100 * 100 - 60 * 60 - 600)  # 中间的六边形是空的
    assert conv.notes["轮廓自己碰到自己的铜皮，拆成规整的几块再写"] == 1


def test_copper_that_crosses_itself_like_an_8_is_not_lost():
    """两个泪滴头对头交叉成一个 8 字：两半的有向面积正好抵消，不能因此当成没有面积（盲测 B12，少了 30 块铜皮）。"""
    eight = [(0, 0), (100, 100), (0, 100), (100, 0)]
    region = Region(0, 1, 0, None, None, False, 0, tuple(Vertex(*mils(x, y)) for x, y in eight))
    board, conv, docs = converted(one_part([], regions=[region]))
    fills = [eprj3.path_points(r.body["path"][0]) for r in records(docs, "PCB", "FILL")]
    assert len(fills) == 2 and [abs(writer._signed_area(points)) for points in fills] == pytest.approx([2500, 2500])
    assert not any("没有面积" in n for n in conv.notes) and readback.compare(board, docs).ok


def test_copper_without_area_and_repeated_net_names():
    line = Region(0, 1, 0, None, None, False, 0, tuple(Vertex(*mils(x, 0)) for x in (0, 50, 100)))
    _, conv, docs = converted(one_part([], regions=[line], nets=[Net(0, "A"), Net(1, "B"), Net(2, "A")]))
    assert not records(docs, "PCB", "FILL") and conv.notes["没有面积的铜皮（顶点都在一条线上）未写出"] == 1
    assert [json.loads(r.id)[1] for r in records(docs, "PCB", "NET")] == ["A", "B"]


def test_empty_texts_and_texts_on_planes_are_not_written():
    """客户端不收空的文字；内电层上的字是镂空的，写成文字反而多出铜，可能短路（盲测 B13）。"""
    texts = [text(0, "  ", 100, 100), text(1, "GND", 100, 200, layer=39), text(2, "OK", 100, 300)]
    _, conv, docs = converted(make_board(texts=texts))
    assert [r.body["text"] for r in records(docs, "PCB", "STRING")] == ["OK"]
    assert conv.notes["内电层上的文字未写出：原来是在铜皮上镂空的字，不影响连接"] == 1


@pytest.mark.parametrize("justification, origin, along, up", [(1, "LEFT_TOP", 0, 1), (5, "CENTER_MIDDLE", 0.5, 0.5), (9, "RIGHT_BOTTOM", 1, 0)])
def test_framed_text_follows_its_alignment(justification, origin, along, up):
    framed = replace(text(0, "AB", 100, 200), framed=True, box=mils(400, 300), justification=justification)
    _, _, docs = converted(make_board(texts=[framed]))
    body = records(docs, "PCB", "STRING")[0].body
    assert body["origin"] == origin and body["x"] == pytest.approx(100 + 400 * along, abs=6)
    assert body["y"] == pytest.approx(200 + 300 * up, abs=0.25 * body["fontSize"])


def test_truetype_copper_text_keeps_its_shape():
    from test_fonts import board as with_fonts, label

    b = with_fonts(texts=[label("IO"), replace(label("O", layer=33, inverted=True, margin=5 * MIL), index=1, y=500 * MIL), replace(label("IO", layer=33), index=2, y=700 * MIL)])
    _, conv, docs = converted(b)
    fills = [r.body for r in records(docs, "PCB", "FILL") if r.body["netName"] == ""]
    assert sorted(f["layerId"] for f in fills) == [1, 1, 1, 3, 3]  # I、环、环里的点；反白的底，和环里的那一点以外的部分
    assert [r.body["text"] for r in records(docs, "PCB", "STRING")] == ["IO"]
    assert conv.notes["铜层、开窗层上的 TrueType 文字、反白的标签和图标字体的图案，照原来的字形写成填充：样子不变，但不能再当文字改"] == 2


def test_vias_and_pads_without_a_hole_are_copper_dots():
    """有人拿没有孔的过孔画定位点。写成过孔，客户端会输出直径 0.001 mm 的钻孔（盲测候补 2）。"""
    layers = [Layer(1, "Top", False, 1), Layer(2, "Mid", False, 1), Layer(32, "Bottom", False, 1)]
    mask = MaskSetting((4 * MIL, 6 * MIL), True)
    dot = Via(index=0, net=1, x=700 * MIL, y=500 * MIL, diameter=40 * MIL, hole=0, layer_start=1, layer_end=32, mask=mask, hidden=frozenset({2}))
    flat = pad(0, "1", 0, 0, 600, 500, layer=74, size=(60, 30), mask=mask)
    board, conv, docs = converted(one_part([flat], layers=layers, vias=[dot]))
    assert eprj3.check(docs) == [] and readback.compare(board, docs).ok
    body = records(docs, "FOOTPRINT", "PAD")[0].body
    assert (body["layerId"], body["hole"], body["topSolderExpansion"], body["topPasteExpansion"]) == (1, None, 4, -1000) and not records(docs, "PCB", "VIA")
    def boxes(net):
        out = []
        for f in (r.body for r in records(docs, "PCB", "FILL") if r.body["netName"] == net):
            xs = [x for x, _ in eprj3.path_points(f["path"][0])]
            out.append((f["layerId"], round(max(xs) - min(xs), 3)))
        return sorted(out)
    assert boxes("VCC") == [(1, 40), (2, 40)]  # 过孔在顶层、底层，中间层去掉了焊环
    assert boxes("GND") == [(2, 60), (15, 60)]  # 焊盘在底层和中间层，顶层的是贴片焊盘
    assert boxes("") == [(5, 48), (6, 52), (6, 72)]  # 开窗：过孔两面，焊盘的底面


def test_undrilled_pad_with_a_shape_of_its_own_on_each_side():
    """各层都有、没有孔的异形焊盘：顶层写成贴片焊盘，形状要跟着顶层的走，其余各层写成填充（盲测 B19）。"""
    layers = [Layer(1, "Top", False, 1), Layer(2, "Mid", False, 1), Layer(32, "Bottom", False, 1)]
    p, regions = custom(pad(0, "1", 0, 0, 600, 500, layer=74, size=(20, 20), shape="round", mask=MaskSetting((4 * MIL, 4 * MIL), True)), (1, l_shape(600, 500)), (32, l_shape(600, 500, -1)))
    board, _, docs = converted(one_part([p], regions=regions, layers=layers))
    body = records(docs, "FOOTPRINT", "PAD")[0].body
    assert (body["layerId"], body["hole"], body["defaultPad"]["padType"]) == (1, None, "POLYGON")
    assert set(eprj3.path_points(body["defaultPad"]["path"])) == {(v.x / MIL - 500, v.y / MIL - 500) for v in l_shape(600, 500)}
    fills = {r.body["layerId"]: eprj3.path_points(r.body["path"][0]) for r in records(docs, "PCB", "FILL") if r.body["netName"] == "GND"}
    assert sorted(fills) == [2, 15] and max(x for x, _ in fills[15]) - min(x for x, _ in fills[15]) == pytest.approx(20)  # 中间层上是普通的圆
    assert eprj3.check(docs) == [] and readback.compare(board, docs).ok


def test_undrilled_pad_opens_both_sides_but_no_paste():
    flat = pad(0, "1", 0, 0, 600, 500, layer=74, size=(60, 30), mask=MaskSetting((4 * MIL, 6 * MIL), True, 0, True))
    assert [(w.layer, w.width // MIL) for w in Masks(one_part([flat])).windows()] == [(37, 68), (38, 72)]


def test_a_panel_of_other_boards_says_so():
    """拼板文件里只有对别的 PcbDoc 的引用，板子本身不在里面。"""
    from portproof.ir import StorageInfo

    _, conv, _ = converted(make_board(storages=[StorageInfo("EmbeddedBoards6", 2, None)]))
    assert conv.notes["拼板里嵌入的板子没有迁移，请直接转换单块板的 PcbDoc"] == 2
    assert conv.notes.effect("拼板里嵌入的板子没有迁移，请直接转换单块板的 PcbDoc") == "lost"


def test_via_with_a_size_of_its_own_on_each_side():
    """客户端的过孔只有一个直径。按最小的写，大出来的写成填充。"""
    layers = [Layer(1, "Top", False, 1), Layer(2, "Mid", False, 1), Layer(32, "Bottom", False, 1)]
    v = Via(index=0, net=1, x=700 * MIL, y=500 * MIL, diameter=60 * MIL, hole=12 * MIL, layer_start=1, layer_end=32, mask=MaskSetting((4 * MIL, 4 * MIL), True),
            stack=(60 * MIL, *[24 * MIL] * 30, 40 * MIL))
    board, conv, docs = converted(one_part([], layers=layers, vias=[v]))
    assert records(docs, "PCB", "VIA")[0].body["viaDiameter"] == 24 and conv.notes["各层大小不同的过孔按最小的写，大出来的铜皮和开窗写成了填充"] == 1
    sizes = {}
    for f in (r.body for r in records(docs, "PCB", "FILL")):
        xs = [x for x, _ in eprj3.path_points(f["path"][0])]
        sizes[f["layerId"], f["netName"]] = round(max(xs) - min(xs), 3)
    assert sizes == {(1, "VCC"): 60, (2, "VCC"): 40, (5, ""): 68, (6, ""): 48}


def _square(x, y, half):
    return tuple(Vertex(*mils(x + dx, y + dy)) for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half)))


def test_a_pour_keeps_its_outline_and_its_copper():
    """铺铜写成 POUR（外框、网络、次序）加 POURED（灌好的铜皮，坐标单位是 10 mil），客户端导出时原样用后者，用户重灌时按前者重新算。"""
    round_corner = (Vertex(*mils(100, 100)), Vertex(*mils(900, 100), True, *mils(900, 200), 100 * MIL, 270.0, 0.0), Vertex(*mils(1000, 200)), Vertex(*mils(1000, 900)), Vertex(*mils(100, 900)))
    settings = lambda dead: {"REMOVEDEAD": dead, "REMOVENECKS": "TRUE", "NECKWIDTHTHRESHOLD": "7.5mil"}
    polygons = [Polygon(0, "GND top", 1, 0, "Solid", 7, round_corner, settings("TRUE")), Polygon(1, "GND top", 32, 1, "Solid", 3, _square(500, 500, 300), settings("FALSE")),
                Polygon(2, "空的", 1, 0, "Solid", 1, _square(500, 500, 100)), Polygon(3, "网格", 1, 0, "45Degree", 2, _square(500, 500, 100)), Polygon(4, "开窗", 37, None, "Solid", 4, _square(500, 500, 100))]
    hole = tuple(mils(x, y) for x, y in ((400, 400), (400, 600), (600, 600), (600, 400)))
    regions = [Region(0, 1, None, 0, None, False, 0, _square(500, 500, 350), (hole,)), Region(1, 1, None, 0, None, False, 0, _square(950, 500, 20)), Region(2, 32, None, 1, None, False, 0, _square(500, 500, 290)),
               Region(3, 1, 0, None, None, False, 0, _square(1500, 500, 50)), Region(4, 1, None, None, None, False, 1, _square(300, 300, 30)), Region(5, 37, None, 4, None, False, 0, _square(1500, 700, 50))]
    board, conv, docs = converted(one_part([pad(0, "1", 0, 0, 1700, 300, size=(40, 40))], polygons=polygons, regions=regions))
    pours, poured = {r.body["name"]: r for r in records(docs, "PCB", "POUR")}, {json.loads(r.id)[1]: r.body["pourFill"] for r in records(docs, "PCB", "POURED")}
    assert set(pours) == {"GND top", "GND top_1"} and set(poured) == {r.id for r in pours.values()}  # 重名的加编号；没有铜的、网格状的不写
    first, second = pours["GND top"].body, pours["GND top_1"].body
    assert (first["order"], first["keepIsland"], first["layerId"], first["netName"]) == (7, False, 1, "GND") and (second["order"], second["keepIsland"], second["layerId"]) == (3, True, 2)
    assert first["pourType"] == second["pourType"] == {"pourType": "SOLID", "fineness": 0}  # 不是 0 时，客户端导出会给灌好的铜皮描一圈边
    assert "ARC" in first["path"][0] and len(first["path"]) == 1
    pieces = poured[pours["GND top"].id]
    assert [len(p["path"]) for p in pieces] == [2, 1] and all(p["fill"] and p["strokeWidth"] == 0 for p in pieces) and len({p["id"] for p in pieces}) == 2  # 第一块带一个孔
    outer = [v for v in pieces[0]["path"][0] if isinstance(v, (int, float))]
    assert (min(outer), max(outer)) == (15, 85)
    assert sorted(r.body["layerId"] for r in records(docs, "PCB", "FILL")) == [1, 5]  # 不属于铺铜的区域，还有画在阻焊层上的铺铜（客户端不输出那里的），照旧写成填充
    cutout = next(r.body for r in records(docs, "PCB", "REGION"))
    assert cutout["prohibitType"] == ["COPPER"] and cutout["regionType"] == "PROHIBIT"
    assert conv.notes["没有灌出铜皮的铺铜没有写出"] == 1 and conv.notes["网格状的铺铜，以及画在阻焊、丝印等层上的铺铜，照灌好的样子写，不能重新灌"] == 2


def test_the_layer_stack_keeps_copper_and_dielectrics():
    """层压结构：铜厚，介质的材料、厚度、介电常数，从上往下排。阻抗、走线延时要靠它算。"""
    core, prepreg, mask = Dielectric("Core", 169291, 4.6), Dielectric("2116", 47047, 4.45), Dielectric("SM-001", 10000, 4.0)
    layers = [Layer(1, "Top", False, 13780, below=prepreg), Layer(39, "GND", True, 6890, below=core), Layer(2, "Sig", False, 6890, below=prepreg), Layer(32, "Bottom", False, 13780)]
    stack = lambda board: [(json.loads(r.id)[1], r.body["material"], r.body["thickness"], r.body["permittivity"]) for r in sorted(records(converted(board)[2], "PCB", "LAYER_PHYS"), key=lambda r: r.body["zIndex"])]
    board = one_part([pad(0, "1", 0, 0, 500, 500, size=(40, 40))], layers=layers, solder_mask=(mask, mask))
    assert stack(board) == [(3, "", 0, 0), (7, "", 0, 0), (5, "SM-001", 1, 4), (1, "", 1.378, 0), (361, "2116", 4.7047, 4.45), (15, "", 0.689, 0), (362, "Core", 16.9291, 4.6), (16, "", 0.689, 0), (363, "2116", 4.7047, 4.45), (2, "", 1.378, 0),
                            (6, "SM-001", 1, 4), (8, "", 0, 0), (4, "", 0, 0)]
    assert {json.loads(r.id)[1] for r in records(converted(board)[2], "PCB", "LAYER") if r.body["layerType"] == "SUBSTRATE"} == {361, 362, 363}
    untouched = [Layer(1, "Top", False, 14000, below=Dielectric("FR-4", 126000, 4.8)), Layer(32, "Bottom", False, 14000)]
    assert stack(replace(board, layers=untouched)) == [] and not any("层压结构" in n for n in converted(replace(board, layers=untouched))[1].notes)  # 新建两层板时的默认值，设计者没有设过
    assert stack(replace(board, layers=[replace(layers[0], below=None), *layers[1:]])) == [] and any("层压结构没有写出" in n for n in converted(replace(board, layers=[replace(layers[0], below=None), *layers[1:]]))[1].notes)


def test_a_pour_added_later_is_poured_first():
    """加测 X18：继电器触点上的小铺铜次序排在大片的地后面，是后来加的，只单独灌过。照原来的次序全部重灌，它会被地盖掉，触点就断开了。"""
    hole = tuple((v.x, v.y) for v in _square(500, 500, 120))
    copper = [Region(0, 1, None, 0, None, False, 0, _square(500, 500, 400), (hole,)), Region(1, 1, None, 1, None, False, 0, _square(500, 500, 100)), Region(2, 1, None, 2, None, False, 0, _square(1500, 500, 100))]

    def written(small):
        polygons = [Polygon(0, "地", 1, 0, "Solid", 16, _square(500, 500, 400)), Polygon(1, "触点", 1, 1, "Solid", small, _square(500, 500, 100)), Polygon(2, "另一处", 1, 2, "Solid", 30, _square(1500, 500, 100))]
        _, conv, docs = converted(one_part([pad(0, "1", 0, 0, 1700, 300, size=(40, 40))], polygons=polygons, regions=copper))
        return {r.body["name"]: r.body["order"] for r in records(docs, "PCB", "POUR")}, sum(n for text, n in conv.notes.items() if "按实际的先后写" in text)

    assert written(22) == ({"触点": 0, "地": 1, "另一处": 2}, 1)
    assert written(3) == ({"触点": 3, "地": 16, "另一处": 30}, 0)  # 本来就对的，次序照抄


@pytest.mark.parametrize("mirror", [1, -1], ids=["原样", "左右翻转"])
@pytest.mark.parametrize("pours, order", [
    ([("地", 0, 400, "上"), ("A", -60, 100, "中"), ("B", 60, 100, "下")], ["A", "B", "地"]),
    ([("地", 0, 200, "下"), ("P1", 420, 100, "上"), ("L", 260, 100, "中")], ["P1", "L", "地"]),
], ids=["两个都压在地上", "一个只压着另一个"])
def test_pours_already_in_order_stay_so(mirror, pours, order):
    """只把排错了的提前，不能顺手把本来对的一对弄反：重灌以后，先灌的那个就会丢掉两个重叠的地方。"""
    from shapely.geometry import box
    from shapely.ops import unary_union

    shapes = [box(500 + mirror * x - half, 500 - half, 500 + mirror * x + half, 500 + half) for _, x, half, _ in pours]
    first = sorted(range(len(pours)), key=lambda k: order.index(pours[k][0]))
    polygons, copper = [], []
    for k, (name, x, half, _) in enumerate(pours):
        left = shapes[k].difference(unary_union([shapes[j] for j in first[:first.index(k)]]).buffer(5, join_style="mitre"))
        ring = lambda points: tuple(mils(*p) for p in list(points)[:-1])
        polygons.append(Polygon(k, name, 1, k, "Solid", k, tuple(Vertex(*p) for p in ring(shapes[k].exterior.coords))))
        copper += [Region(len(copper) + j, 1, None, k, None, False, 0, tuple(Vertex(*p) for p in ring(part.exterior.coords)), tuple(ring(h.coords) for h in part.interiors)) for j, part in enumerate(getattr(left, "geoms", [left]))]
    docs = converted(one_part([pad(0, "1", 0, 0, 1700, 300, size=(40, 40))], polygons=polygons, regions=copper))[2]
    assert [r.body["name"] for r in sorted(records(docs, "PCB", "POUR"), key=lambda r: r.body["order"])] == order


@pytest.mark.parametrize("forbids, types", [(31, ["TRACK", "VIA", "FILL", "COPPER"]), (4, ["FILL", "COPPER"]), (3, ["TRACK", "VIA"]), (24, None)], ids=["全都禁", "只禁铺铜", "只禁走线和过孔", "只禁焊盘"])
def test_a_keepout_forbids_what_it_did(forbids, types):
    """C3 的 120 块禁止区都是只禁铺铜，走线照样从上面过。写成全都禁，用户就没法改线，客户端也会报一堆违规。"""
    kept = dict(keepout=True, forbids=forbids)
    corners = tuple(Vertex(*mils(x, y)) for x, y in ((0, 0), (90, 0), (90, 90), (0, 90)))
    board = one_part([pad(0, "1", 0, 0, 600, 500)], tracks=[track(0, None, 1, (100, 100), (200, 100), **kept)], arcs=[replace(arc(0, None, 1, (300, 300), 50, (0, 90)), **kept)],
                     fills=[Fill(0, 1, None, None, *mils(400, 400), *mils(450, 450), 0.0, **kept)], regions=[Region(0, 1, None, None, None, True, 0, corners, forbids=forbids)])
    _, conv, docs = converted(board)
    assert [r.body["prohibitType"] for r in records(docs, "PCB", "REGION")] == ([types] * 4 if types else [])
    assert dict(conv.notes).get("只禁止放焊盘的禁止布线区没有写出，嘉立创EDA 没有对应的") == (None if types else 4)


def test_a_dot_under_other_copper_is_not_written():
    """布线时留在拐角上的零长度走线，已经在同一网络的走线、圆弧或过孔里面，不用再写一遍（C3、B10）。露出来一点的、压在别的网络上的照写。"""
    dot = lambda k, x, y, w=8, net=0: track(k, net, 1, (x, y), (x, y), w)
    drawn = [track(0, 0, 1, (100, 100), (300, 100), 8), dot(1, 300, 100), dot(2, 200, 100, 10), dot(3, 200, 101), dot(4, 200, 100, net=1), dot(5, 450, 300), dot(6, 350, 300), dot(7, 700, 700), dot(8, 712, 700)]
    curve = [arc(0, 0, 1, (400, 300), 50, (-90, 90), 8)]
    via = Via(0, 0, *mils(700, 700), 30 * MIL, 12 * MIL, 1, 32)
    _, conv, docs = converted(one_part([pad(0, "1", 0, 0, 600, 500)], tracks=drawn, arcs=curve, vias=[via]))
    centres = sorted((round((p[0] + p[4]) / 2), round(p[1]), r.body["netName"]) for r in records(docs, "PCB", "FILL") for p in [r.body["path"][0]])
    assert centres == [(200, 100, "GND"), (200, 100, "VCC"), (200, 101, "GND"), (350, 300, "GND"), (712, 700, "GND")]  # 2、4、3、6、8 号
    assert dict(conv.notes)["零长度走线没有写出：同一网络的走线或过孔把它整个盖住了，铜皮不变"] == 3


def enclosed(body):
    """禁止区、铺铜外框围成的图形，mil。圆弧照客户端的办法，由两端和扫过角倒推圆心。"""
    from shapely.geometry import Polygon as Shape

    path, mode, k = body["path"][0], "L", 2
    points = [(path[0], path[1])]
    while k < len(path):
        if isinstance(path[k], str):
            mode, k = path[k], k + 1
        elif mode == "ARC":
            sweep, x, y = path[k:k + 3]
            (x0, y0), half, k = points[-1], math.radians(sweep) / 2, k + 3
            assert math.hypot(x - x0, y - y0) > 1e-3, "起点终点重合的圆弧，客户端算不出圆心"
            cx, cy = (x0 + x) / 2 - (y - y0) / 2 / math.tan(half), (y0 + y) / 2 + (x - x0) / 2 / math.tan(half)
            points += [(cx + (x0 - cx) * math.cos(a) - (y0 - cy) * math.sin(a), cy + (x0 - cx) * math.sin(a) + (y0 - cy) * math.cos(a)) for a in (2 * half * j / 90 for j in range(1, 91))]
        else:
            points.append((path[k], path[k + 1]))
            k += 2
    return Shape(points)


def test_a_round_keepout_line_stays_a_ring():
    """加测 X3：安装孔外面一整圈的禁止布线圆弧，写成了起点终点重合的圆弧，客户端当它是空的，重灌时把铜灌到孔边上。"""
    from shapely import union_all
    from shapely.geometry import Point

    rings = [arc(0, None, 56, (300, 300), 150, (0, 360), 10), arc(1, None, 56, (900, 300), 5, (0, 360), 40), arc(2, None, 56, (900, 900), 150, (0, 270), 10)]
    shapes = [enclosed(r.body) for r in records(converted(one_part([pad(0, "1", 0, 0, 600, 500)], arcs=rings))[2], "PCB", "REGION")]
    assert len(shapes) == 4 and all(s.is_valid for s in shapes)  # 整圈的拆成两半；线粗得盖住圆心的是一个实心圆
    ring, disc = union_all([s for s in shapes if s.bounds[2] < 600]), next(s for s in shapes if s.bounds[0] > 800 and s.bounds[3] < 600)
    assert ring.area == pytest.approx(math.pi * (155**2 - 145**2), rel=0.02) and len(ring.interiors) == 1 and not ring.contains(Point(300, 300))
    assert disc.area == pytest.approx(math.pi * 25**2, rel=0.02) and disc.contains(Point(900, 300))


def test_a_hole_outside_its_outline_is_a_piece_of_its_own():
    """验收 V14：丝印上的图案，有两个“孔”画在外轮廓的外面。Altium 把它们画成实心的，我们当成孔去挖，什么也没留下。"""
    from portproof.shapes import copper_shape, islands

    ring = lambda x, y, half: tuple((v.x, v.y) for v in _square(x, y, half))
    line = (mils(450, 200), mils(450, 400), mils(450, 300))  # 贴在外面、没有面积的，不是小块
    region = Region(0, 33, None, None, None, False, 0, _square(300, 300, 100), (ring(300, 300, 40), line, ring(700, 300, 30)))
    assert islands(replace(region, holes=(region.holes[0], line))) == [] and [len(part.holes) for part in islands(region)] == [2, 0]
    assert copper_shape("regions", region).area / MIL**2 == pytest.approx(200**2 - 80**2 + 60**2)
    _, conv, docs = converted(one_part([pad(0, "1", 0, 0, 1700, 300, size=(40, 40))], regions=[region]))
    drawn = [r.body for r in records(docs, "PCB", "FILL") if r.body["layerId"] == 3]
    assert sorted(round(enclosed(b).buffer(0).area) for b in drawn) == [60**2, 200**2 - 80**2] and not any("未写出" in n for n in conv.notes)


@pytest.mark.parametrize("hole, area, pieces", [
    (((150, 290), (450, 290), (450, 310), (150, 310)), 200 * 180, 2),  # 横着穿过去的一条，顶点全在外面：是孔，把铜皮断成两半
    (((400, 400), (450, 400), (450, 450), (400, 450)), 200 * 200 + 50 * 50, 2),  # 只有一个角碰到，在外面：是实心的一块
    (((400, 250), (450, 250), (450, 350), (400, 350)), 200 * 200 + 50 * 100, 2),  # 贴着一条边，在外面
    (((420, 250), (420.005, 250), (420.005, 350), (420, 350)), 200 * 200, 1),  # 在外面，细得看不见：不管它，铜皮照样要写
    (((350, 250), (450, 250), (450, 350), (350, 350)), 200 * 200 - 50 * 100, 1),  # 一半在里面：挖掉里面的部分
    (((100, 100), (500, 100), (500, 500), (100, 500)), 0, 0),  # 把轮廓整个围住：什么都不剩
], ids=["穿过去", "碰到角", "贴着边", "细丝", "伸出去", "围住"])
def test_holes_that_reach_out_of_the_outline(hole, area, pieces):
    """审查时想到的，187 块板子里没有。不论哪一种，读出来的和写出去的要一样，不能整块铜皮都不写。"""
    from portproof.shapes import copper_shape

    region = Region(0, 1, None, None, None, False, 0, _square(300, 300, 100), (tuple(mils(x, y) for x, y in hole),))
    assert copper_shape("regions", region).area / MIL**2 == pytest.approx(area, abs=1)
    _, conv, docs = converted(one_part([pad(0, "1", 0, 0, 1700, 300, size=(40, 40))], regions=[region]))
    drawn = [round(enclosed(r.body).buffer(0).area) for r in records(docs, "PCB", "FILL") if r.body["layerId"] == 1]
    assert (sum(drawn), len(drawn)) == (pytest.approx(area, abs=1), pieces) and not any(conv.notes.effect(n) == "lost" for n in conv.notes)


def test_a_mounting_hole_without_copper_keeps_its_hole():
    """验收 W2：30 个安装孔的焊盘没有铜，大小写着 0，形状写着八边形。照八边形写出的多边形没有面积，客户端把孔也一起丢掉。"""
    free = [pad(k, "MNT", None, None, 700 + 100 * k, 500, layer=74, size=size, shape="octagon", hole=90, plated=False) for k, size in enumerate(((0, 0), (0, 60), (60, 60)), 1)]
    _, conv, docs = converted(replace(one_part([]), pads=[pad(0, "1", 0, 0, 600, 500), *free]))
    pads = [r.body for r in records(docs, "PCB", "PAD")]
    assert [(p["defaultPad"]["padType"], p["defaultPad"].get("width"), p["hole"]["width"], p["plated"]) for p in pads] == [("ELLIPSE", 0, 90, False), ("OVAL", 0, 90, False), ("POLYGON", None, 90, False)]


def test_a_cutout_inside_a_part_goes_with_the_part():
    """盲测 D38：天线封装里带着一块“铺铜挖空”，画在多层上。灌好的铜皮每一层都避开了它，不写的话重灌就填上了。"""
    corners = tuple(Vertex(*mils(x, y)) for x, y in ((580, 520), (620, 520), (620, 560), (580, 560)))
    _, conv, docs = converted(one_part([pad(0, "1", 0, 0, 600, 500)], regions=[Region(0, 74, None, None, 0, False, 1, corners)]))
    found = [r.body for r in records(docs, "FOOTPRINT", "REGION")]
    assert [(r["layerId"], r["prohibitType"]) for r in found] == [(12, ["COPPER"])] and enclosed(found[0]).area == pytest.approx(1600, rel=0.01)
    assert not any("KIND=1" in n for n in conv.notes)


def test_a_pour_with_an_island_cut_out_keeps_the_hole():
    """加测 X79：铺铜外框用一条零宽的缝把中间的空洞接到外圈上，客户端重灌时把空洞灌满。缝撑开 0.02 mil 就认得。"""
    from shapely.geometry import Point

    outline = [(100, 100), (900, 100), (900, 500), (700, 500), (700, 300), (300, 300), (300, 700), (700, 700), (700, 500), (900, 500), (900, 900), (100, 900)]
    polygons = [Polygon(0, "环", 1, 0, "Solid", 0, tuple(Vertex(*mils(*p)) for p in outline))]
    copper = [Region(0, 1, None, 0, None, False, 0, _square(500, 500, 390), (tuple((v.x, v.y) for v in _square(500, 500, 210)),))]
    docs = converted(one_part([pad(0, "1", 0, 0, 1700, 300, size=(40, 40))], polygons=polygons, regions=copper))[2]
    frame = enclosed(records(docs, "PCB", "POUR")[0].body)
    assert frame.is_valid and not frame.contains(Point(500, 500)) and frame.area == pytest.approx(800**2 - 400**2, abs=10) and frame.contains(Point(110, 890))


def test_pours_keep_their_distance_from_keepouts():
    """Altium 的铺铜离禁止布线的线按间距规则让开，客户端则贴着禁止区灌。所以禁止铺铜的范围要大一圈，走线、过孔照原来的。"""
    rules = [Rule("Clearance", "Clearance", True, 1, "All", "All", params={"GAP": "10mil", "GENERICCLEARANCE": "10mil"})]
    polygons, line = [Polygon(0, "GND", 1, 0, "Solid", 0, _square(500, 500, 400))], track(0, None, 56, (100, 100), (900, 100), 8)
    regions = lambda **kw: [(r.body["prohibitType"], [round(v, 1) for v in enclosed(r.body).bounds]) for r in records(converted(one_part([pad(0, "1", 0, 0, 1700, 300, size=(40, 40))], **{"polygons": polygons, "tracks": [line], "rules": rules} | kw))[2], "PCB", "REGION")]
    assert regions() == [(["TRACK", "VIA", "FILL"], [96, 96, 904, 104]), (["COPPER"], [86, 86, 914, 114])]
    assert regions(polygons=[]) == regions(rules=[]) == [(["TRACK", "VIA", "FILL", "COPPER"], [96, 96, 904, 104])]


def test_keepouts_are_a_hair_smaller():
    """铜常常正好贴着禁止区的边，客户端把这也当成间距为 0 的违规（C3 有 91 条）。往里收 0.02 mil 就不报了；带圆弧的保持原样。"""
    kept = dict(keepout=True, forbids=4)
    corners = tuple(Vertex(*mils(x, y)) for x, y in ((0, 0), (90, 0), (90, 90), (0, 90)))
    board = one_part([pad(0, "1", 0, 0, 600, 500)], tracks=[track(0, None, 1, (100, 200), (200, 200), 10, **kept)], fills=[Fill(0, 1, None, None, *mils(400, 400), *mils(450, 420), 0.0, **kept)],
                     regions=[Region(0, 1, None, None, None, False, 1, corners)])
    paths = [r.body["path"][0] for r in records(converted(board)[2], "PCB", "REGION")]
    numbers = [[v for v in p if not isinstance(v, str)] for p in paths]
    boxes = sorted((min(n[::2]), max(n[::2])) for n in numbers if len(n) == 10)
    assert boxes == [(0.02, 89.98), (400.02, 449.98)]  # 铺铜挖空、填充
    line = next(p for p in paths if "ARC" in p)
    assert sorted({v for v in line if not isinstance(v, str) and 190 < v < 210}) == [195.02, 200, 204.98]  # 线条
