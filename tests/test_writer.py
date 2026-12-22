import json
import math
from dataclasses import replace

import pytest

from portproof import eprj3, readback, writer
from portproof.ir import Arc, Board, Component, CopperOpening, Fill, Layer, MaskSetting, Net, Pad, Polygon, Region, Rule, Text, Track, Vertex, Via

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


def arc(index, net, layer, center, radius, angles, width=6.0, comp=None):
    return Arc(index=index, net=net, layer=layer, component=comp, polygon=None, cx=round(center[0] * MIL), cy=round(center[1] * MIL),
               radius=round(radius * MIL), start_angle=angles[0], end_angle=angles[1], width=round(width * MIL))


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
            track(1, 0, 1, (900, 900), (900, 900), 12),  # 零长度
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
    fills = [r.body for r in records(docs, "PCB", "FILL")]
    dots = [f for f in fills if f["path"][0] == [894, 900, "ARC", -180, 906, 900, "ARC", -180, 894, 900]]
    assert [f["netName"] for f in dots] == ["GND"]  # 零长度走线 → 两段半圆围成的圆
    lines = [r.body for r in records(docs, "PCB", "LINE")]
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
    assert sorted(r.id for r in records(docs, "PCB", "RULE")) == ['["RULE","PASTE","pasteMaskExpansion"]', '["RULE","SOLDER","solderMaskExpansion"]', '["RULE","TRACK","mine"]']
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
