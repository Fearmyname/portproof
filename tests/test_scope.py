"""规则的作用范围，对板子上一个具体的对象成不成立。对一个网络的判断在 test_rules.py。"""

from dataclasses import replace

import pytest
from test_planes import GND, MIL, SIG, VCC, board, pad, via

from portproof.ir import Component, Fill, ObjectClass, Rule, Track
from portproof.notes import Notes
from portproof.scope import Objects, first_match

CORNERS = {f"V{axis}{k}": f"{value}mil" for k, corner in enumerate(((0, 0), (450, 0), (450, 500), (0, 500))) for axis, value in zip("XY", corner)}
BOARD = board(
    components=[Component(index=0, designator="MH1", footprint="HOLE_3MM", layer="TOP", x=0, y=0, rotation=0.0)],
    pads=[pad(0, VCC, 300, 300, hole=120, comp=0), replace(pad(1, None, 600, 300, hole=120), plated=False)],
    vias=[via(0, GND, 400, 300), replace(via(1, SIG, 700, 300, hole=4), layer_end=39, layers=(1, 39))],
    classes=[ObjectClass("Power", "net", ("GND",), False), ObjectClass("All Nets", "net", ("GND", "VCC", "SIG"), True), ObjectClass("Screws", "pad", ("MH1-0",), False),
             ObjectClass("Holes", "component", ("MH1",), False)],
    rules=[Rule("Corner", "RoomDefinition", True, 1, "All", params=CORNERS)])
VIA, BLIND, PAD, HOLE = BOARD.vias[0], BOARD.vias[1], BOARD.pads[0], BOARD.pads[1]


@pytest.mark.parametrize("expression, of_via, of_pad", [
    ("All", True, True),
    ("", True, True),
    ("IsVIA", True, False),
    ("InNet('gnd')", True, False),  # 名称不分大小写
    ("InNetClass('Power')", True, False),
    ("InComponent('MH1') OR InComponent('MH2')", False, True),
    ("(HasFootprint('HOLE_3MM') AND InNet('GND')) OR IsVia", True, False),
    ("NOT IsVia AND InNet('VCC')", False, True),
    ("IsPad OR IsVia AND InNet('VCC')", False, True),  # AND 先于 OR
    ("InPadClass('screws')", False, True),  # 类里写的是“位号-焊盘号”
    ("InPadClass('All Pads')", False, True),
    ("InComponentClass('Holes')", False, True),
    ("InPadClass('没有这个类')", False, False),
    ("WithinRoom('Corner')", True, True),
    ("AsMils(HoleSize) > 100", False, True),
    ("OnLayer('Multi-Layer')", True, True),
    ("OnLayer('Top')", False, False),
    ("PadIsPlated = 'True'", False, True),
    ("IsVia OR InNamedUnion('U')", True, None),  # 前半句已经成立，后半句认不认识都一样
])
def test_expressions(expression, of_via, of_pad):
    objects = Objects(BOARD)
    assert (objects.on(VIA)(expression), objects.on(PAD)(expression)) == (of_via, of_pad)


@pytest.mark.parametrize("expression", ["InNamedUnion('U')", "IsPad AND InNamedUnion('U')", "InNet", "(All", "InNet('A') InNet('B')", "HoleSize > 10", "PadIsPlated ~ 1"])
def test_what_cannot_be_judged_is_not_taken_for_a_no(expression):
    """HoleSize > 10 没有写单位，单位跟着 Altium 当时的设置走。"""
    assert Objects(BOARD).on(PAD)(expression) is None


def test_holes_without_plating_can_be_told_apart():
    """S1 有一条规则专管不金属化的孔。过孔没有这个属性，不能算进去。"""
    for expression in ("PadIsPlated = 'False'", "PadIsPlated = False"):
        assert [Objects(BOARD).on(o)(expression) for o in (PAD, HOLE)] == [False, True]
    assert Objects(BOARD).on(VIA)("PadIsPlated = 'False'") is False


def test_vias_know_which_layers_they_join():
    objects = Objects(BOARD)
    says = lambda expression: [objects.on(v)(expression) for v in (VIA, BLIND)]
    assert says("IsThruVia") == [True, False] and says("IsBlindVia") == [False, True] and says("IsBuriedVia") == [False, False]
    assert says("InDrillLayerPair('Top - PWR')") == says("DrillPair = 'Top - PWR'") == [False, True] and says("ExistsOnLayer('Bottom')") == [True, False]


def test_drawn_copper_is_told_by_its_own_flags():
    kept = Fill(index=0, layer=1, net=GND, component=None, x1=0, y1=0, x2=MIL, y2=MIL, rotation=0.0, keepout=True)
    line = Track(index=0, net=GND, layer=1, component=None, polygon=None, x1=0, y1=0, x2=MIL, y2=0, width=MIL)
    objects = Objects(BOARD)
    assert [objects.on(o)("IsKeepOut AND InNet('GND')") for o in (kept, line)] == [True, False]
    assert [objects.on(o)("IsTrack") for o in (kept, line)] == [False, True]


def test_the_first_rule_that_holds_wins_and_unclear_ones_are_reported():
    rules = [Rule("Union", "PlaneClearance", True, 1, "InNamedUnion('U')"), Rule("Screws", "PlaneClearance", True, 2, "InComponent('MH1')"), Rule("Rest", "PlaneClearance", True, 3, "All")]
    notes, objects = Notes(), Objects(BOARD)
    assert [first_match(rules, objects.on(o), notes).name for o in (PAD, VIA)] == ["Screws", "Rest"]
    assert notes == {"规则 Union 没有采用，判断不了它的作用范围：InNamedUnion('U')": 2}
    assert first_match(rules[:1], objects.on(PAD), notes) is None


def test_a_hole_without_a_net_outside_the_room():
    says = Objects(BOARD).on(HOLE)
    assert (says("WithinRoom('Corner')"), says("InNetClass('All Nets')"), says("InNet('GND')")) == (False, False, False)
