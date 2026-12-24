"""内电层铜皮的计算。真实工程上的核对在 test_cases.py（与原厂负片逐孔对照）。"""

import math
import sys
from collections import Counter
from dataclasses import replace

import pytest

from portproof.ir import Board, Component, Layer, Net, Pad, Polygon, Rule, Vertex, Via
from portproof.notes import Notes
from portproof.planes import DIRECT_RING, PlaneError, Relief, plane_holes, solve_plane
from portproof.scope import RuleError

MIL = 10_000
GND, VCC, SIG = 0, 1, 2


def square(x0, y0, x1, y1):
    return tuple(Vertex(x * MIL, y * MIL) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)))


def via(index, net, x, y, hole=10):
    return Via(index=index, net=net, x=x * MIL, y=y * MIL, diameter=2 * hole * MIL, hole=hole * MIL, layer_start=1, layer_end=32)


def pad(index, net, x, y, hole=40, comp=None, **kw):
    return Pad(index=index, name=str(index), component=comp, net=net, layer=74, x=x * MIL, y=y * MIL, size_top=(60 * MIL, 60 * MIL), shape_top="round",
               hole=hole * MIL, plated=True, rotation=kw.pop("rotation", 0.0), hole_shape=kw.pop("hole_shape", "round"), **kw)


CONNECT = {"PAD.PLANECONNECTSTYLE": "Relief", "PAD.RELIEFEXPANSION": "20mil", "PAD.RELIEFAIRGAP": "10mil", "PAD.RELIEFCONDUCTORWIDTH": "0.254mm",
           "PAD.RELIEFENTRIES": "4", "VIA.PLANECONNECTSTYLE": "Direct"}
RULES = [Rule("Connect", "PlaneConnect", True, 2, "All", params=CONNECT), Rule("Gap", "PlaneClearance", True, 1, "All", params={"CLEARANCE": "15mil"})]


def board(**kw):
    base = dict(
        path="p.PcbDoc", format_version="", codepage="gbk", codepage_source="given",
        layers=[Layer(1, "Top", False, 1), Layer(39, "PWR", True, 1), Layer(32, "Bottom", False, 1)],
        outline=list(square(0, 0, 2000, 1000)), nets=[Net(0, "GND"), Net(1, "VCC"), Net(2, "SIG")], components=[], pads=[], vias=[], tracks=[], arcs=[], texts=[],
        storages=[], unicode_props=0, lossy_props=0, rules=RULES,
        polygons=[Polygon(0, "", 39, GND, "", 0, square(20, 20, 990, 980)), Polygon(1, "", 39, VCC, "", 0, square(1010, 20, 1980, 980))],
    )
    return Board(**{**base, **kw})


def plane_pieces(b, layer, notes=None):
    return solve_plane(b, layer, notes).pieces


def area(ring):
    """带圆弧的环的面积：多边形部分加上每段圆弧的弓形。"""
    total, points = 0.0, ring.points
    for k, (x, y, sweep) in enumerate(points):
        nx, ny, _ = points[(k + 1) % len(points)]
        total += (x * ny - nx * y) / 2
        if sweep:
            s = math.radians(sweep)
            r = math.dist((x, y), (nx, ny)) / 2 / abs(math.sin(s / 2))
            total += r * r * (s - math.sin(s)) / 2
    return total


def test_holes_follow_net_and_rules():
    b = board(vias=[via(0, GND, 300, 300), via(1, SIG, 400, 300), via(2, GND, 1300, 300), via(3, None, 500, 300)],
              pads=[pad(0, GND, 300, 600), pad(1, VCC, 300, 800, hole=20, hole_shape="slot", slot_length=70 * MIL, slot_rotation=90.0)])
    found = {(h.x // MIL, h.y // MIL): h for h in plane_holes(b, 39)}
    assert found[(300, 300)].connect == "direct"  # GND 过孔在 GND 分区里，规则是直接连接
    assert found[(400, 300)].connect == "clear" and found[(400, 300)].outer == found[(500, 300)].outer == 40 * MIL  # 孔径 10 + 两边各 15
    assert found[(1300, 300)].connect == "clear"  # GND 过孔落在 VCC 分区里，要避让
    assert found[(300, 600)].relief == Relief(20 * MIL, 10 * MIL, 10 * MIL, 4) and found[(300, 600)].outer == 100 * MIL
    slot = found[(300, 800)]
    assert (slot.connect, slot.slot, slot.angle, slot.outer) == ("clear", 50 * MIL, 90.0, 50 * MIL)


def test_a_blind_via_that_stops_above_leaves_the_plane_alone():
    through, stopped, buried = via(0, SIG, 300, 300), replace(via(1, SIG, 500, 300), layers=(1, 2)), replace(via(2, GND, 700, 300), layers=(39, 32))
    layers = [Layer(1, "Top", False, 1), Layer(2, "Mid", False, 1), Layer(39, "PWR", True, 1), Layer(32, "Bottom", False, 1)]
    assert [(h.index, h.connect) for h in plane_holes(board(layers=layers, vias=[through, stopped, buried]), 39)] == [(0, "clear"), (2, "direct")]


def test_rings_of_connected_pads():
    """接到内电层的通孔焊盘给出孔边都是铜的那一圈有多宽；旁边的避让圆、分区边界伸进来时收窄。"""
    direct = Rule("Direct", "PlaneConnect", True, 1, "InNet('VCC')", params={"PLANECONNECTSTYLE": "Direct"})
    b = board(rules=[*RULES, direct], vias=[via(0, SIG, 645, 300)],
              pads=[pad(0, GND, 300, 300), pad(1, GND, 600, 300), pad(2, VCC, 300, 600), pad(3, None, 300, 800), pad(4, VCC, 1300, 300),
                    pad(5, GND, 960, 600), pad(6, GND, 975, 800)])
    # 1 右边 5 mil 处是过孔的避让圆；5 离分区边界 10 mil；6 的孔已经压到边界上
    assert solve_plane(b, 39).rings == {0: 20 * MIL, 1: 5 * MIL, 4: DIRECT_RING, 5: 10 * MIL, 6: 0}


def test_pieces_keep_exact_circles_and_merge_overlaps():
    b = board(vias=[via(0, SIG, 200, 200), via(1, SIG, 400, 200), via(2, SIG, 430, 200)])
    left = next(p for p in plane_pieces(b, 39) if p.net == "GND")
    assert [len(h.points) for h in sorted(left.holes, key=lambda h: len(h.points))][0] == 2 and len(left.holes) == 2  # 单独的写成两段半圆，重叠的两个并成一个
    circle, distance = math.pi * 20 ** 2, 30
    lens = 2 * 20 ** 2 * math.acos(distance / 40) - distance / 2 * math.sqrt(4 * 20 ** 2 - distance ** 2)
    copper = -area(left.outline) - sum(area(h) for h in left.holes) - (970 * 960 - 3 * circle + lens)
    assert 0 <= copper <= 2 * (circle - 32 * 20 ** 2 * math.sin(math.pi / 32))  # 只有合并的两个圆换成了内接 64 边形，铜略多一点
    assert area(left.outline) < 0 < min(area(h) for h in left.holes)  # 外轮廓顺时针，孔逆时针


def test_relief_leaves_four_spokes():
    b = board(pads=[pad(0, GND, 500, 500)])
    left = next(p for p in plane_pieces(b, 39) if p.net == "GND")
    assert len(left.holes) == 4 and not left.isolated
    ring = math.pi * (50 ** 2 - 40 ** 2)
    assert sum(area(h) for h in left.holes) == pytest.approx(ring - 4 * 10 * 10, rel=0.02)


def test_isolated_copper_is_marked():
    """避让圆把分区的一角切下来，这一角没有接到任何孔。"""
    b = board(vias=[via(0, GND, 700, 700), via(1, SIG, 30, 30, hole=20), via(2, SIG, 60, 30, hole=20), via(3, SIG, 30, 60, hole=20), via(4, SIG, 60, 60, hole=20)],
              rules=[RULES[0], Rule("Gap", "PlaneClearance", True, 1, "All", params={"CLEARANCE": "1mil"})])
    pieces = [p for p in plane_pieces(b, 39) if p.net == "GND"]
    assert Counter(p.isolated for p in pieces)[False] == 1 and any(p.isolated for p in pieces)
    assert all(-area(p.outline) < 100 for p in pieces if p.isolated)


def test_component_rule_overrides_and_unsupported_scope_is_reported():
    comp = Component(index=0, designator="MH1", footprint="HOLE", layer="TOP", x=0, y=0, rotation=0.0)
    direct = Rule("MH", "PlaneConnect", True, 1, "InComponent('MH1')", params={"PLANECONNECTSTYLE": "Direct"})
    room = Rule("Room", "PlaneConnect", True, 0, "WithinRoom('R')", params={"PLANECONNECTSTYLE": "Direct"})
    b = board(components=[comp], pads=[pad(0, GND, 300, 300, comp=0), pad(1, GND, 600, 300)], rules=[*RULES, direct, room])
    notes = Notes()
    assert [(h.x // MIL, h.connect) for h in plane_holes(b, 39, notes)] == [(300, "direct"), (600, "relief")]
    assert any("Room 没有采用" in n and "WithinRoom" in n for n in notes)


def test_plane_without_zones_uses_its_net_and_pullback():
    layers = [Layer(1, "Top", False, 1), Layer(39, "GND", True, 1, plane_net="GND", pullback=20 * MIL), Layer(32, "Bottom", False, 1)]
    notes = Notes()
    pieces = plane_pieces(board(polygons=[], layers=layers), 39, notes)
    assert [p.net for p in pieces] == ["GND"] and -area(pieces[0].outline) == pytest.approx(1960 * 960)
    assert any("没有样本核对过" in n for n in notes)
    assert plane_pieces(board(polygons=[]), 39) == []  # 不知道网络，不能猜


def test_rule_without_a_clearance_is_reported():
    broken = Rule("Gap", "PlaneClearance", True, 1, "All", params={})
    with pytest.raises(RuleError, match="规则 Gap 没有参数 CLEARANCE"):
        plane_pieces(board(vias=[via(0, SIG, 300, 300)], rules=[RULES[0], broken]), 39)


def test_missing_shapely_is_explained(monkeypatch):
    monkeypatch.setitem(sys.modules, "shapely.geometry", None)
    with pytest.raises(PlaneError, match="pip install shapely"):
        plane_pieces(board(), 39)


def test_a_zone_inside_another_is_cut_out_of_it():
    """小分区整个套在大分区里，存的大分区外框里没有挖掉它（盲测 B13）。分割线画在两者之间，外框离线边还差 2 µm。"""
    from portproof.ir import Track

    inner = Polygon(1, "", 39, VCC, "", 0, square(400, 400, 600, 600))
    corners = [(395, 395), (605, 395), (605, 605), (395, 605)]
    lines = [Track(k, None, 39, None, None, a[0] * MIL, a[1] * MIL, b[0] * MIL, b[1] * MIL, round(9.9 * MIL)) for k, (a, b) in enumerate(zip(corners, corners[1:] + corners[:1]))]
    b = board(polygons=[Polygon(0, "", 39, GND, "", 0, square(20, 20, 980, 980)), inner], tracks=lines, vias=[via(0, GND, 500, 500), via(1, VCC, 450, 450)])
    pieces = plane_pieces(b, 39)
    assert sorted(p.net for p in pieces) == ["GND", "VCC"]  # 没有剩下细丝
    ground = next(p for p in pieces if p.net == "GND")
    assert area(ground.outline) * -1 - sum(area(h) for h in ground.holes) == pytest.approx(960 * 960 - 219.9 * 219.9, rel=1e-3)
    assert {(h.index, h.connect) for h in plane_holes(b, 39)} == {(0, "clear"), (1, "direct")}  # 小分区里的 GND 过孔不接
