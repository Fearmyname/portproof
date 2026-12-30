"""设计规则、网络类、差分对的翻译。客户端怎样在几条规则里选，见 docs/eprj3-format.md，都用小试验板在客户端里核对过。"""

import json
from dataclasses import replace

import pytest
from test_writer import MIL, arc, converted, mils, one_part, pad, records, track

from portproof.ir import Dielectric, DiffPair, Fill, Layer, Net, ObjectClass, Polygon, Region, Rule, Vertex, Via
from portproof.notes import CHANGED, PENDING, Notes
from portproof.rules import COPPER, HOLE, OUTLINE, SLOT, SMD, TH, TRACK, VIA, PourGaps, Scopes, judge, translate
from portproof.writer import convert

NETS = ["GND", "VCC", "HV", "D_P", "D_N", "A", "B"]
COPPERS = [(1, 1), (2, 15), (32, 2)]


def rule(kind, name, priority, scope1="All", scope2="All", **params):
    return Rule(name, kind, True, priority, scope1, scope2, params={k.replace("__", "."): v for k, v in params.items()})


def clearance(name, priority, gap, scope1="All", scope2="All", objects=""):
    return rule("Clearance", name, priority, scope1, scope2, GAP=f"{gap}mil", GENERICCLEARANCE=f"{gap}mil", OBJECTCLEARANCES=objects)


def board(*rules, classes=None, pairs=(), planes=False, polygons=()):
    layers = [Layer(1, "Top", False, 1), Layer(39, "GND", True, 1) if planes else Layer(2, "Mid", False, 1), Layer(32, "Bottom", False, 1)]
    made = one_part([pad(0, "1", 0, 0, 500, 500, size=(40, 40))], layers=layers, polygons=list(polygons))
    return replace(made, nets=[Net(k, n) for k, n in enumerate(NETS)], rules=list(rules), diff_pairs=[DiffPair(n, NETS.index(p), NETS.index(m)) for n, p, m in pairs],
                   classes=[ObjectClass(n, "net", tuple(m), False) for n, m in (classes or {}).items()])


def translated(*rules, stacked=False, **options):
    """stacked：板子有层压结构。"""
    notes, made = Notes(), board(*rules, **options)
    made = replace(made, layers=[replace(l, below=Dielectric("FR-4", 40000, 4.5)) for l in made.layers]) if stacked else made
    return translate(made, COPPERS, notes), notes


def table(out, name):
    return next(content for kind, n, _, content in out.rules if kind == "SAFE" and n == name)["safeSpacing"][0]["content"]


def test_scopes_keep_what_cannot_be_told_apart_from_no():
    """说不准的条件不能当成不成立：与“不成立”相与是不成立，与“成立”相或是成立，别的情形都说不准。"""
    known = {"yes": True, "no": False}
    value = lambda text: judge(text, lambda name, argument: known.get(name))
    assert [value(t) for t in ("yes", "no", "maybe", "", "not maybe", "yes and maybe", "no and maybe", "yes or maybe", "no or maybe")] == [True, False, None, None, None, None, False, True, None]
    assert value("NOT no AND (no OR yes)") is True and value("no or yes and no") is False
    assert value("(yes") is None and value("Width <= 0.3") is None and value("yes yes") is None  # 看不懂的写法
    scopes = Scopes(board(classes={"Power": ["GND", "VCC"]}, pairs=[("D", "D_P", "D_N")]))
    assert scopes("InNetClass('power')", "vcc") and scopes("InNet('G*')", "GND") and scopes("InDifferentialPair('D')", "D_N") and not scopes("InNet('GND')")
    assert scopes("IsVia", "GND", VIA) and not scopes("IsPad", "GND", VIA) and scopes("IsVia", "GND") is None
    # 按层生效的：覆盖了每个信号层才算
    assert scopes("OnLayer('Top') or OnLayer('mid layer 1') or OnBottomLayer") is True and scopes("OnTopLayer") is None and scopes("OnLayer('Drill Drawing')") is False
    assert scopes("OnMid or not OnMid") is True and scopes("InNet('HV') and OnLayer('Top')", "GND") is False
    assert scopes("InNet('HV') And Not InComponent('C1')", "HV") is True and scopes.exact("InNet('HV') And Not InComponent('C1')", "HV") is None


def test_clearance_table_takes_each_pair_of_objects():
    out, _ = translated(clearance("Clearance", 1, 5, objects="ClearanceObj_Track-ClearanceObj_Hole:98425;ClearanceObj_Arc-ClearanceObj_Hole:50000;ClearanceObj_Poly-ClearanceObj_Via:120000; - :3"),
                        rule("BoardOutlineClearance", "Edge", 1, GAP="8mil", OBJECTCLEARANCES="ClearanceObj_Poly-ClearanceObj_OutlineEdge:200000"),
                        rule("HoleToHoleClearance", "Holes", 1, GAP="0.25mm"), rule("ComponentClearance", "Parts", 1, GAP="-3mil"))
    got = table(out, "Clearance")
    assert [len(row) for row in got] == [*range(1, 13), 12]  # 下三角，最后一行是孔，没有孔对孔
    assert got[TRACK][TRACK] == 5 and got[HOLE][TRACK] == 9.8425 and got[COPPER][VIA] == 12  # 走线和圆弧在客户端是同一行，取大的
    assert got[OUTLINE][TRACK] == got[SLOT][TRACK] == 8 and got[OUTLINE][COPPER] == 20
    other = next(c for k, _, _, c in out.rules if k == "OTHER")
    assert other["holeClearance"] == pytest.approx(9.8425, abs=1e-4) and other["deviceClearance"] == 0


def test_rules_for_kinds_of_objects_change_cells_of_the_table():
    out, notes = translated(clearance("Pour", 1, 12, "InPolygon"), clearance("Via in pad", 2, 0, "IsVia and not IsComponentVia", "IsPad"), clearance("Clearance", 3, 6), clearance("Never", 4, 99, "IsTrack"))
    got = table(out, "Clearance")
    assert got[COPPER][TRACK] == got[COPPER][COPPER] == 12 and got[VIA][SMD] == got[VIA][TH] == 0 and got[VIA][VIA] == got[TRACK][TRACK] == 6
    assert got[OUTLINE][TRACK] == got[OUTLINE][COPPER] == 0 and got[SLOT][TRACK] == 6  # 没有“板边间距”规则：33 块板子的铺铜一直铺到板边，板内的开槽照样让开
    assert not out.selectors and [t for t in notes if "Via in pad" in t and "只迁移了一部分" in t] and not [t for t in notes if "Never" in t]  # 排在全体规则后面的，在 Altium 里也轮不到


def test_the_rule_that_wins_in_altium_is_given_to_each_net():
    out, _ = translated(rule("Width", "Power width", 1, "InNetClass('Power')", MINLIMIT="10mil", PREFEREDWIDTH="20mil", MAXLIMIT="100mil", TOPLAYER_PREFWIDTH="30mil"),
                        rule("Width", "VCC width", 2, "InNet('VCC')", MINLIMIT="1mil", PREFEREDWIDTH="1mil", MAXLIMIT="1mil"),
                        rule("Width", "Width", 3, MINLIMIT="5mil", PREFEREDWIDTH="6mil", MAXLIMIT="50mil"), classes={"Power": ["GND", "VCC"]})
    chosen = {k: v["TRACK"] for k, v in out.selectors.items() if "TRACK" in v}
    assert chosen == {("NET", "GND"): "Power width", ("NET", "VCC"): "Power width", ("NET_CLASS", "Power"): "Power width"}  # 只写在网络类上，客户端的 DRC 不理会
    rules = {n: (d, c["track"]) for k, n, d, c in out.rules if k == "TRACK"}
    assert set(rules) == {"Power width", "Width"} and rules["Width"][0] and not rules["Width"][1]["isOpen"]
    assert rules["Power width"][1]["isOpen"] and [c["stroDef"] for c in rules["Power width"][1]["content"]] == [30, 20, 20]
    assert out.nets == {"GND": {"netType": "Power"}, "VCC": {"netType": "Power"}}


def test_a_class_kept_away_from_everything_else():
    """高压类离别人远，自己人之间照旧。客户端对两个网络取大的那条，类里面要另外指定；写成网络类对网络类，不用一对一对地写。"""
    rules = clearance("HV", 1, 200, "InNetClass('High')", "Not InNetClass('High')"), clearance("Clearance", 2, 6)
    out, _ = translated(*rules, classes={"High": ["HV", "A", "B"]})
    assert {k: v["SAFE"] for k, v in out.selectors.items()} == {**{("NET", n): "HV" for n in ("HV", "A", "B")}, ("NET_CLASS", "High"): "HV", (("NET_CLASS", "High"), ("NET_CLASS", "High")): "Clearance"}
    assert out.order[("NET", "HV")] == 4 and out.order[("NET_CLASS", "High"), ("NET_CLASS", "High")] == 3
    made = board(*rules, classes={"High": ["HV", "A", "Low_b"]})
    out = translate(replace(made, nets=[Net(k, "Low_b" if n.name == "B" else n.name) for k, n in enumerate(made.nets)]), COPPERS, Notes())
    assert {k for k in out.selectors if isinstance(k[0], tuple)} == {(("NET", a), ("NET", b)) for a, b in (("HV", "A"), ("HV", "Low_b"), ("A", "Low_b"))}  # 有小写字母的，客户端不认网络类
    out, _ = translated(*rules, classes={"High": ["HV"]})
    assert not [k for k in out.selectors if isinstance(k[0], tuple)]  # 只有一个网络，没有“自己人”


def test_neighbours_in_a_divider_may_stay_close():
    """加测 X7：分压的一串网络，每个都离别人远，只有挨着的两级除外，写成 NOT ((Net = 'A') OR (Net = 'B'))。"""
    out, notes = translated(clearance("HV_1", 1, 106, "InNet('HV')", "NOT ((Net = 'A') OR (Net = 'B'))"), clearance("Clearance", 2, 8))
    assert {k: v["SAFE"] for k, v in out.selectors.items()} == {("NET", "HV"): "HV_1", (("NET", "HV"), ("NET", "A")): "Clearance", (("NET", "HV"), ("NET", "B")): "Clearance"}
    assert not list(notes)
    scopes = Scopes(board())
    assert scopes("Net <> 'GND'") is True and scopes("Net <> 'GND'", "GND") is False and scopes("Net = 'gnd'", "GND") is True
    assert scopes("Component = 'C1'") is False and scopes("Component <> 'C1'") is True and scopes.exact("Component <> 'C1'") is None
    assert [scopes(f"InNet('GND') and IsVia {text}", "GND", VIA) for text in ("= true", "= False", "<> False", "")] == [True, False, True, True] and scopes("IsVia = True", None, TH) is False


def test_a_net_allowed_closer_needs_a_rule_for_every_pair():
    out, _ = translated(clearance("Close", 1, 4, "InNet('GND')"), clearance("Clearance", 2, 8), classes={"Pair": ["D_P", "D_N"]})
    pairs = {frozenset(k) for k in out.selectors if isinstance(k[0], tuple)}
    assert pairs == {frozenset((("NET", "GND"), other)) for other in [("NET", n) for n in ("VCC", "HV", "A", "B")] + [("NET_CLASS", "Pair")]}
    assert all(v == {"SAFE": "Close"} for k, v in out.selectors.items() if isinstance(k[0], tuple))


def test_rules_for_single_parts_are_named_not_dropped():
    out, notes = translated(clearance("BGA", 1, 3, "InComponent('U1')"), clearance("HV", 2, 50, "InNet('HV')", "not InComponent('C53')"), clearance("Clearance", 3, 6), rule("FanoutControl", "Fanout", 1))
    assert {n for k, n, _, _ in out.rules if k == "SAFE"} == {"HV", "Clearance"} and out.selectors == {("NET", "HV"): {"SAFE": "HV"}}
    assert sorted(notes.effect(t) for t in notes) == [CHANGED, PENDING, PENDING]
    assert next(t for t in notes if "BGA" in t).startswith("间距规则 BGA 没有迁移") and "只迁移了一部分" in next(t for t in notes if "规则 HV" in t)


def test_only_rules_the_designer_set_ask_for_attention():
    """Altium 新建板子时自带二十来条嘉立创EDA 没有的规则，全列出来，要紧的几条反而看不到。"""
    idle = [rule("FanoutControl", "Fanout_BGA", 1, "IsBGA"), rule("RoutingTopology", "RoutingTopology", 1, TOPOLOGY="Shortest"), rule("HoleSize", "HoleSize", 1, MINLIMIT="1mil", MAXLIMIT="100mil"),
            rule("Height", "Height", 1, MINHEIGHT="0mil", MAXHEIGHT="71497.9375mil"), rule("SilkToSilkClearance", "SilkToSilkClearance", 1, SILKTOSILKCLEARANCE="0mil"), rule("RoomDefinition", "Sheet1", 1, "InComponentClass('Sheet1')"),
            rule("SilkToSolderMaskClearance", "SilkToSolderMaskClearance", 1, "IsPad", MINSILKSCREENTOMASKGAP="10mil"), rule("RoutingLayers", "RoutingLayers", 1, **{"TOP LAYER_V5": "TRUE", "MID LAYER 9_V5": "FALSE"})]
    _, notes = translated(clearance("Clearance", 1, 6), *idle)
    assert [notes.effect(t) for t in notes] == [CHANGED] and list(notes.values()) == [len(idle)]
    chosen = [rule("HoleSize", "HoleSize", 1, MINLIMIT="12mil", MAXLIMIT="100mil"), rule("MinimumAnnularRing", "Ring", 1, MINIMUMRING="4mil"), rule("MinimumAnnularRing", "Ring_1", 2, "IsVia", MINIMUMRING="3mil"),
              rule("Height", "Height", 1, MAXHEIGHT="200mil"), rule("RoutingLayers", "No inner", 1, **{"TOP LAYER_V5": "TRUE", "MID LAYER 1_V5": "FALSE"}), rule("SomethingNew", "New", 1)]
    _, notes = translated(clearance("Clearance", 1, 6), *idle, *chosen)
    assert {t: n for t, n in notes.items() if notes.effect(t) == PENDING} == {"这几种设计规则没有迁移：孔径范围、最小焊环、器件高度、允许布线的层、SomethingNew": 6}


def test_pads_join_the_pour_as_in_altium():
    style = lambda prefix, kind: {f"{prefix}__CONNECTSTYLE": kind, f"{prefix}__RELIEFCONDUCTORWIDTH": "9mil", f"{prefix}__AIRGAPWIDTH": "11mil", f"{prefix}__POLYGONRELIEFANGLE": "45 Angle"}
    square = tuple(Vertex(*mils(x, y)) for x, y in ((0, 0), (900, 0), (900, 900), (0, 900)))
    polygons = [Polygon(0, "BIG", 1, 0, "Solid", 0, square), Polygon(1, "VCC pour", 1, 1, "Solid", 1, square), Polygon(2, "BIG2", 32, 0, "Solid", 2, square), Polygon(3, "VCC low", 32, 1, "Solid", 3, square)]
    out, notes = translated(rule("PolygonConnect", "Direct for VCC", 1, "All", "IsNamedPolygon('VCC pour') Or IsNamedPolygon('VCC low')", CONNECTSTYLE="Direct"), rule("PolygonConnect", "One of two", 2, "All", "InNamedPolygon('BIG')", CONNECTSTYLE="Direct"),
                            rule("PolygonConnect", "Through", 3, "IsThruPin", **style("THPAD", "Direct"), **style("SMDPAD", "Relief")), rule("PolygonConnect", "Pads", 4, **style("THPAD", "Relief"), **style("SMDPAD", "Relief"), **style("VIA", "Relief")),
                            polygons=polygons)
    rules = {n: c for k, n, _, c in out.rules if k == "COPPER"}
    assert list(rules) == ["Pads、Through", "Direct for VCC"] and out.selectors == {("NET", "VCC"): {"COPPER": "Direct for VCC"}}  # 贴片焊盘和通孔焊盘归两条规则管
    first = rules["Pads、Through"]
    assert out.own == {0: ("DIRECT", 0.0, 0.0, 90)}  # GND 有两个铺铜，只有顶层的那个直接连：按网络写不出来，写在焊盘上
    out, _ = translated(rule("PolygonConnect", "Pour first", 1, "InNamedPolygon('VCC*')", "All", CONNECTSTYLE="Direct"), rule("PolygonConnect", "Pads", 2, **style("THPAD", "Relief"), **style("SMDPAD", "Relief")), polygons=polygons)
    assert out.selectors == {("NET", "VCC"): {"COPPER": "Pour first"}}  # 两个范围哪个说铺铜都行
    assert first["sglPad"]["content"][0] == {"layerId": 1, "connType": "DIVERGENCE", "spoSpac": 11, "spoWidth": 9, "spoAng": 45} and first["mulPad"]["content"][0]["connType"] == "DIRECT"
    assert [t for t in notes if "过孔" in t] and [t for t in notes if "写在了各个焊盘上" in t] and not [t for t in notes if "没有迁移" in t]


RELIEF = {"CONNECTSTYLE": "Relief", "RELIEFCONDUCTORWIDTH": "9mil", "AIRGAPWIDTH": "11mil"}


def corners(name, *points, **more):
    return Rule(name, "RoomDefinition", False, 1, "", "", params={f"{axis}{k}": f"{v}mil" for k, point in enumerate(points) for axis, v in zip(("VX", "VY"), point)} | more)


def three_pads(*rules, joined=(), polygons=None):
    """U1-1 在 (500, 500)，贴片，40 mil 见方；U2-1 在 (200, 200)，贴片；U2-2 在 (700, 700)，通孔。都是 GND，两面都有 GND 的铺铜。"""
    square = tuple(Vertex(*mils(x, y)) for x, y in ((0, 0), (900, 0), (900, 900), (0, 900)))
    made = board(*rules, polygons=polygons or [Polygon(0, "FRONT", 1, 0, "Solid", 0, square), Polygon(1, "BACK", 32, 0, "Solid", 1, square)])
    parts = [made.components[0], replace(made.components[0], index=1, designator="U2", footprint="EVEN")]
    made = replace(made, components=parts, pads=[pad(0, "1", 0, 0, 500, 500, size=(40, 40)), pad(1, "1", 1, 0, 200, 200), pad(2, "2", 1, 0, 700, 700, layer=74, hole=20)],
                   classes=[ObjectClass("Power", "pad", ("U1-1",), False), ObjectClass("Big", "component", ("U1",), False)])
    notes = Notes()
    return translate(made, COPPERS, notes, joined), notes, made


@pytest.mark.parametrize("scope", ["InComponent('U1')", "HasFootprint('odd')", "InPadClass('Power')", "InComponentClass('Big')", "WithinRoom('Corner')", "AsMM(PadXSize_AllLayers) > 1",
                                   "(ObjectKind = 'Pad') And (Name = 'U1-1')", "IsPad And OnTopLayer And Not HasFootprint('EVEN')"])
def test_a_rule_for_some_pads_is_written_on_those_pads(scope):
    """只管某个器件、封装、焊盘类、布局区域的连接规则，嘉立创EDA 的规则表达不了，写在焊盘自己身上。区域标着哪一面不影响。"""
    room = corners("Corner", (400, 400), (600, 400), (600, 600), (400, 600), LAYER="BOTTOM")
    for sides in ((scope, "All"), ("All", scope)):
        out, notes, made = three_pads(rule("PolygonConnect", "Some", 1, *sides, CONNECTSTYLE="Direct"), rule("PolygonConnect", "Rest", 2, **RELIEF), room)
        assert out.own == {0: ("DIRECT", 0.0, 0.0, 90)} and out.selectors == {} and not [t for t in notes if "没有迁移" in t]
    found = [r.body for r in records(converted(made)[2], "FOOTPRINT", "PAD")]
    assert sorted((b["num"], b["connectMode"] or "", b["spokeSpace"]) for b in found) == [("1", "", None), ("1", "DIRECT", None), ("2", "", None)]


def test_a_rule_that_cannot_be_judged_or_reaches_nothing_is_reported():
    unclear = corners("Round", (400, 400), (600, 400), (600, 600), KIND1="1")
    out, notes, _ = three_pads(rule("PolygonConnect", "Unclear", 1, "WithinRoom('Round')", CONNECTSTYLE="Direct"), rule("PolygonConnect", "Nobody", 2, "InPadClass('PowerPads')", CONNECTSTYLE="Direct"),
                               rule("PolygonConnect", "Rest", 3, **RELIEF), unclear)
    assert out.own == {} and [notes.effect(t) for t in notes if "Unclear 没有迁移" in t] == [PENDING]
    assert [(notes.effect(t), notes[t]) for t in notes if "没有管到任何焊盘" in t] == [(CHANGED, 1)]


def test_a_pad_has_one_connection_for_all_layers():
    """通孔焊盘在两面的连法不同时只能取一种：按多数的，一样多就取直接连，不会断。"""
    front = rule("PolygonConnect", "Front", 1, "All", "IsNamedPolygon('FRONT')", CONNECTSTYLE="Direct")
    out, notes, _ = three_pads(front, rule("PolygonConnect", "Rest", 2, **RELIEF))
    assert set(out.own) == {0, 1, 2} and out.own[2][0] == "DIRECT" and [notes[t] for t in notes if "只能有一种" in t] == [1]
    out, notes, _ = three_pads(front, rule("PolygonConnect", "Rest", 2, **RELIEF), rule("PlaneConnect", "Plane", 1, PLANECONNECTSTYLE="Relief", RELIEFCONDUCTORWIDTH="9mil", RELIEFAIRGAP="11mil"), joined=[2])
    assert out.own[2] == ("DIVERGENCE", 11.0, 9.0, 90)


def test_plane_connections_of_single_pads():
    plane = lambda name, priority, scope, kind: rule("PlaneConnect", name, priority, scope, PLANECONNECTSTYLE=kind, RELIEFCONDUCTORWIDTH="9mil", RELIEFAIRGAP="11mil")
    rules = plane("Some", 1, "InComponent('U2')", "Direct"), plane("Rest", 2, "All", "Relief")
    assert three_pads(*rules, joined=[2])[0].own == {2: ("DIRECT", 0.0, 0.0, 90)}
    assert three_pads(*rules)[0].own == {}  # 没有接着内电层的不用写


def test_spokes_of_a_single_pad_keep_their_size():
    thick = dict(CONNECTSTYLE="Relief", RELIEFCONDUCTORWIDTH="0.5mm", AIRGAPWIDTH="7mil", POLYGONRELIEFANGLE="45 Angle")
    _, _, made = three_pads(rule("PolygonConnect", "Thick", 1, "InComponent('U1')", **thick), rule("PolygonConnect", "Rest", 2, **RELIEF))
    own = next(r.body for r in records(converted(made)[2], "FOOTPRINT", "PAD") if r.body["connectMode"])
    assert (own["connectMode"], own["spokeSpace"], own["spokeWidth"], own["spokeAngle"]) == ("DIVERGENCE", 7, 19.685, 45)


def test_a_named_pour_keeps_its_wider_clearance():
    """盲测 7 号：铺铜按名称定了 10 mil，其余 4 mil。不带过去，重灌时铜会钻进走线缝里，铜皮多出一倍。"""
    square = tuple(Vertex(*mils(x, y)) for x, y in ((0, 0), (900, 0), (900, 900), (0, 900)))
    polygons = [Polygon(0, "BIG", 1, 0, "Solid", 0, square), Polygon(1, "BIG", 32, 0, "Solid", 1, square), Polygon(2, "VCC1", 1, 1, "Solid", 2, square), Polygon(3, "VCC2", 1, 1, "Solid", 3, square), Polygon(4, "CLOSE", 1, 2, "Solid", 4, square)]
    out, notes = translated(clearance("Wide", 1, 10, "InNamedPolygon('BIG')"), clearance("Half", 2, 12, "All", "InNamedPolygon('VCC1')"), clearance("Close", 3, 3, "InNamedPolygon('CLOSE')"), clearance("Clearance", 4, 4), polygons=polygons)
    assert out.copper == {("NET", "GND"): "Wide", ("NET", "VCC"): "Half"} and out.selectors == {("NET", "GND"): {}, ("NET", "VCC"): {}} and table(out, "Wide")[COPPER][TRACK] == 10 and table(out, "Clearance")[COPPER][TRACK] == 4
    assert [t for t in notes if "间距规则 Close 没有迁移" in t] and [t for t in notes if "网络 VCC 的几个铺铜" in t and "12 mil" in t] and len(notes) == 2  # 比默认更窄的写不出来；几个铺铜不一样的，按最宽的


def test_planes_have_their_own_clearance():
    rules = rule("PlaneClearance", "Plane", 2, CLEARANCE="20mil"), rule("PlaneClearance", "HV plane", 1, "InNet('HV')", CLEARANCE="60mil"), clearance("Clearance", 1, 6)
    out, _ = translated(*rules, planes=True)
    assert out.inner == {("NET", n): "HV plane" if n == "HV" else "Plane" for n in NETS} and table(out, "Plane")[HOLE][COPPER] == 20 and table(out, "Clearance")[HOLE][COPPER] == 6
    assert translated(*rules)[0].inner == {}  # 没有内电层的板子不用写


def test_differential_pairs_keep_their_own_rules():
    width = {f"{layer}_{name}WIDTH": v for layer in ("TOPLAYER", "MIDLAYER1", "BOTTOMLAYER") for name, v in (("MIN", "4mil"), ("PREF", "5mil"), ("MAX", "6mil"))}
    out, notes = translated(rule("DiffPairsRouting", "90 ohm", 1, "InDifferentialPair('USB')", MINLIMIT="5mil", MOSTFREQGAP="7mil", TOPLAYER_PREFGAP="8mil", **width), rule("DiffPairsRouting", "Pairs", 2, MINLIMIT="4mil", MOSTFREQGAP="4mil", **width),
                            pairs=[("USB", "D_P", "D_N"), ("AB", "A", "B")])
    assert out.nets["D_P"] == {"differentialName": "USB", "isPositiveNet": True} and out.nets["B"] == {"differentialName": "AB", "isPositiveNet": False}
    assert out.selectors == {("DIFF_PAIR", "USB"): {"DIFFER_ENTAIL": "90 ohm"}, ("DIFF_PAIR", "AB"): {}}
    own = next(c for k, n, _, c in out.rules if n == "90 ohm")
    assert [(g["spacMin"], g["spacDef"]) for g in own["spacing"]["content"]] == [(5, 8), (5, 7), (5, 7)] and own["stroWidth"]["content"][0] == {"layerId": 1, "stroMin": 4, "stroDef": 5, "stroMax": 6}
    assert not [t for t in notes if "差分对" in t]


PAIR = {"MINLIMIT": "5mil", "MOSTFREQGAP": "6mil", **{f"{layer}_{size}WIDTH": "7mil" for layer in ("TOPLAYER", "MIDLAYER1", "BOTTOMLAYER") for size in ("MIN", "PREF", "MAX")}}


def test_lengths_follow_the_nets_they_were_set_for():
    """线长只限制规则说到的网络。客户端自带的导入把第一条当成全部网络的默认规则，C3 上所有网络都跟着受限。"""
    rules = rule("Length", "USB length", 1, "InDifferentialPair('USB')", MINLIMIT="0mil", MAXLIMIT="4000mil"), rule("Length", "By delay", 2, "InNet('A')", MINLIMIT="0mil", MAXLIMIT="1mil", USEDELAYUNITS="TRUE", MINDELAY="0", MAXDELAY="50.5")
    written = lambda out: {n: (d, c["unit"], c["netLenMin"], c["netLenMax"]) for k, n, d, c in out.rules if k == "NET_LENGTH"}
    out, notes = translated(*rules, pairs=[("USB", "D_P", "D_N")], stacked=True)
    assert written(out) == {"线长不限": (True, "mil", 0, 0), "USB length": (False, "mil", 0, 4000), "By delay": (False, "ps", 0, 505)} and not list(notes)  # 客户端以 0.1 ps 为单位存
    assert {k for k, v in out.selectors.items() if "NET_LENGTH" in v} == {("NET", "D_P"), ("NET", "D_N"), ("NET", "A")}
    out, notes = translated(*rules, pairs=[("USB", "D_P", "D_N")])
    assert set(written(out)) == {"线长不限", "USB length"} and [t for t in notes if notes.effect(t) == PENDING][0].startswith("线长规则 By delay 没有迁移：是按延时定的")  # 没有层压结构，客户端算不出延时
    out, _ = translated(rule("Length", "Nothing here", 1, "InNet('CLK')", MINLIMIT="0mil", MAXLIMIT="40mil"))
    assert not [k for k, *_ in out.rules if k == "NET_LENGTH"]  # 板子上没有这个网络


def test_matched_lengths_inside_pairs_and_between_nets():
    """差分对里两根线的误差写进差分对规则，客户端的 DRC 会查；一组网络之间的写成等长组。"""
    inside, between = {"CHECKNETSINDIFFPAIR": "TRUE", "CHECKDIFFPAIRVSDIFFPAIR": "FALSE", "CHECKOTHERS": "FALSE"}, {"CHECKNETSINDIFFPAIR": "FALSE", "CHECKDIFFPAIRVSDIFFPAIR": "TRUE", "CHECKOTHERS": "TRUE"}
    out, notes = translated(rule("DiffPairsRouting", "90 ohm", 1, **PAIR), rule("MatchedLengths", "In pair", 1, "InAnyDifferentialPair", TOLERANCE="5mil", **inside), rule("MatchedLengths", "Bus", 2, "InNetClass('Bus')", TOLERANCE="1000mil", USEDELAYUNITS="TRUE", DELAYTOLERANCE="2.5", **between),
                            rule("MatchedLengths", "Again", 3, "InNetClass('Bus')", TOLERANCE="50mil", **between), rule("MatchedLengths", "Signals", 4, "InxSignalClass('PCIe')", TOLERANCE="4mil", **inside), rule("MatchedLengths", "Gone", 5, "InNetClass('Old')", TOLERANCE="4mil", **between),
                            pairs=[("USB", "D_P", "D_N")], classes={"Bus": ["A", "B", "HV"]}, stacked=True)
    pairs = {n: (d, c["toleranceUnit"], c["differPairLenTolerMax"]) for k, n, d, c in out.rules if k == "DIFFER_ENTAIL"}
    assert pairs == {"90 ohm": (True, "mil", 1000), "90 ohm、In pair": (False, "mil", 5)} and out.selectors["DIFF_PAIR", "USB"] == {"DIFFER_ENTAIL": "90 ohm、In pair"}
    assert [(n, d, c) for k, n, d, c in out.rules if k == "NET_LENGTH_TOLERANCE"][1:] == [("Bus", False, {"unit": "ps", "netLengthTolerance": 25})]  # 客户端以 0.1 ps 为单位存
    assert out.selectors["EQ_LEN_GRP", "Bus"] == {"NET_LENGTH_TOLERANCE": "Bus"} and {n for n, v in out.nets.items() if v.get("equalLengthGroupName") == "Bus"} == {"A", "B", "HV"}
    left = [t for t in notes if notes.effect(t) == PENDING]
    assert len(left) == 1 and left[0].endswith("：Again、Signals")  # 没有这个网络类的那条，在 Altium 里也不起作用，不用提醒


@pytest.mark.parametrize("scopes, flags, said", [
    (("InNetClass('Bus')", "InNetClass('Pair')"), "between", ("只迁移了一部分", "R2")),
    (("InNetClass('Bus') OR InxSignalClass('PCIe')",), "between", ("只迁移了一部分", "R1")),
    (("InNetClass('Bus') OR InxSignalClass('PCIe')",), "inside", ("只迁移了一部分", "R1")),
    (("All",), "both", ("只迁移了一部分", "R1")),
    (("NOT InNetClass('Missing')",), "between", ("没有迁移", "R1")),
    (("InNetClass('Bus')",), "both", None),
], ids=["网络在别的组里", "还管 xSignal", "差分对里还管 xSignal", "整块板子之间", "没有这个类的反面", "全迁移了"])
def test_what_a_matched_length_rule_loses_is_said(scopes, flags, said):
    flags = {"CHECKNETSINDIFFPAIR": str(flags != "between"), "CHECKDIFFPAIRVSDIFFPAIR": str(flags != "inside"), "CHECKOTHERS": str(flags != "inside")}
    rules = [rule("MatchedLengths", f"R{k}", k, scope, TOLERANCE="5mil", **flags) for k, scope in enumerate(scopes, 1)]
    _, notes = translated(rule("DiffPairsRouting", "90 ohm", 1, **PAIR), *rules, pairs=[("USB", "D_P", "D_N")], classes={"Bus": ["D_P", "D_N", "A", "HV"], "Pair": ["A", "B", "VCC"]})
    told = [(t.split("，")[0].removeprefix("这几条等长规则"), t.split("：")[-1]) for t in notes if "等长规则" in t]
    assert told == ([said] if said else [])


def test_nets_without_a_delay_are_free_of_the_default_rule_too():
    """按延时定、管全部网络的线长规则成了默认规则，算不出延时的网络要另外写成不限，不然 DRC 照样一条条地报。"""
    made = board(rule("Length", "By delay", 1, USEDELAYUNITS="TRUE", MINDELAY="0", MAXDELAY="50"), rule("Length", "Later", 2, MINLIMIT="0mil", MAXLIMIT="1mil"))
    made = replace(made, layers=[replace(l, below=Dielectric("PP", 40000, e)) for l, e in zip(made.layers, (4.0, 4.5, 4.5))], tracks=[track(0, 5, 2, (0, 0), (100, 0), 8), track(1, 6, 1, (0, 9), (100, 9), 8)])
    notes = Notes()
    out = translate(made, COPPERS, notes)
    assert [(n, d) for k, n, d, _ in out.rules if k == "NET_LENGTH"] == [("By delay", True), ("线长不限", False)] and {k: v for k, v in out.selectors.items() if "NET_LENGTH" in v} == {("NET", "A"): {"NET_LENGTH": "线长不限"}}
    assert [n for t, n in notes.items() if "客户端算不出延时" in t] == [1]


def test_delays_are_left_out_where_the_client_cannot_compute_them():
    """加测 X81：走过的内层上下两面介质不同时，客户端的 DRC 对每一对都报“算不出延时”。"""
    rules = [rule("DiffPairsRouting", "90 ohm", 1, **PAIR), rule("MatchedLengths", "In pair", 1, "InAnyDifferentialPair", CHECKNETSINDIFFPAIR="TRUE", USEDELAYUNITS="TRUE", DELAYTOLERANCE="1"),
             rule("Length", "By delay", 1, "InNet('A') Or InNet('B')", USEDELAYUNITS="TRUE", MINDELAY="0", MAXDELAY="50")]
    made = board(*rules, pairs=[("USB", "D_P", "D_N")])
    made = replace(made, layers=[replace(l, below=Dielectric("PP", 40000, e)) for l, e in zip(made.layers, (4.0, 4.5, 4.5))], tracks=[track(k, net, layer, (0, k), (100, k), 8) for k, (net, layer) in enumerate(((3, 1), (4, 2), (5, 2), (6, 32)))])
    notes = Notes()
    out = translate(made, COPPERS, notes)
    assert [c["toleranceUnit"] for k, _, _, c in out.rules if k == "DIFFER_ENTAIL"] == ["mil"] and out.selectors["DIFF_PAIR", "USB"] == {}  # D_N 走过中间层
    assert {k for k, v in out.selectors.items() if "NET_LENGTH" in v} == {("NET", "B")} and [n for t, n in notes.items() if "客户端算不出延时" in t] == [3]
    even = translate(replace(made, layers=[replace(l, below=Dielectric("PP", 40000, 4.5)) for l in made.layers]), COPPERS, Notes())
    assert even.selectors["DIFF_PAIR", "USB"] == {"DIFFER_ENTAIL": "90 ohm、In pair"} and ("NET", "A") in even.selectors


def test_the_gap_between_pours_and_keepouts_follows_the_rules():
    """按规则算出来的，与 159 块板子上灌好的铜皮对得上：C3 有一条“对禁止区 0 mil”，X73 写成 OnLayer('Keep-Out Layer')，B27 的区域和填充不一样。"""
    square = lambda a, b: tuple(Vertex(*mils(x, y)) for x, y in ((a, a), (b, a), (b, b), (a, b)))
    general = clearance("Clearance", 9, 10, objects="ClearanceObj_Fill-ClearanceObj_Poly:157480;ClearanceObj_Arc-ClearanceObj_Poly:70000")

    def gaps(*rules, polygons=(Polygon(0, "GND", 1, 0, "Solid", 0, square(100, 900)),), regions=(), layer=56):
        made = replace(board(*rules, general, polygons=polygons), regions=list(regions))
        find = PourGaps(made)
        return [find("tracks", track(0, None, layer, (100, 100), (900, 100), 8)), find("arcs", arc(0, None, layer, (500, 500), 50, (0, 360), 8)), find("regions", Region(0, layer, None, None, None, True, 0, square(400, 450))), find("fills", Fill(0, layer, None, None, *mils(400, 400), *mils(450, 450), 0.0))]

    assert gaps() == [10, 7, 10, 15.748] == gaps(layer=1) and gaps(layer=32) == [0] * 4  # 底层没有铺铜
    assert gaps(clearance("Keepout", 1, 0, "All", "IsKeepOut")) == [0] * 4 and gaps(clearance("Layer", 1, 6, "All", "OnLayer('Keep-Out Layer')")) == [6] * 4
    assert gaps(clearance("HV", 1, 99, "InNet('HV')")) == [10, 7, 10, 15.748] and gaps(clearance("GND", 1, 20, "InPolygon And InNet('GND')")) == [20] * 4
    assert gaps(regions=[Region(0, 1, None, 0, None, False, 0, square(107, 900))])[0] == 3  # 灌好的铜比规则近，按实际的，免得铜落进禁止区


def test_copper_of_the_same_net_may_cover_a_keepout():
    """S2 的底层有一块带着 GND 的禁止布线区，灌好的 GND 铜皮盖在上面。写成禁止铺铜，重灌以后就断开了。"""
    square = lambda a, b: tuple(Vertex(*mils(x, y)) for x, y in ((a, a), (b, a), (b, b), (a, b)))
    kept = lambda net: Region(0, 1, net, None, None, True, 0, square(400, 450))
    pour = lambda k, net, a, b: Polygon(k, f"P{k}", 1, net, "Solid", k, square(a, b))

    def forbidden(region, *pours):
        made = replace(board(clearance("Clearance", 1, 10), polygons=pours), regions=[region])
        _, conv, docs = converted(made)
        return {t for r in records(docs, "PCB", "REGION") for t in r.body["prohibitType"]}, [t for t in conv.notes if "带着网络的禁止布线区" in t]

    everything = {"TRACK", "VIA", "FILL", "COPPER"}
    ground, supply = NETS.index("GND"), NETS.index("VCC")
    assert forbidden(kept(ground), pour(0, ground, 100, 900)) == ({"TRACK", "VIA"}, ["带着网络的禁止布线区，旁边的铺铜都是同一个网络的，在 Altium 里不用躲它，没有写成禁止铺铜"])
    assert forbidden(kept(None), pour(0, ground, 100, 900)) == forbidden(kept(supply), pour(0, ground, 100, 900)) == (everything, [])
    assert forbidden(kept(ground), pour(0, ground, 100, 900), pour(1, supply, 455, 800)) == (everything, [])  # 旁边还有别的网络的，照样要躲


def test_rules_reach_the_project_file():
    made = board(clearance("HV", 1, 50, "InNet('HV')"), clearance("Clearance", 2, 6), rule("PlaneClearance", "Plane", 1, CLEARANCE="20mil"), classes={"Power": ["GND"]}, pairs=[("D", "D_P", "D_N")], planes=True)
    pcb = next(d for d in convert(made).documents if d.doc_type == "PCB")
    rules = {tuple(json.loads(r.id)[1:]): r.body for r in pcb.find("RULE")}
    assert rules["SAFE", "Clearance"]["ruleState"] == "DEFAULT" and rules["SAFE", "HV"]["ruleState"] == "NORMAL" and len([k for k, b in rules.items() if k[0] == "SAFE" and b["ruleState"] == "DEFAULT"]) == 1
    chosen = {json.dumps(json.loads(r.id)[1]): r.body for r in pcb.find("RULE_SELECTOR")}
    assert chosen['["NET", "HV"]'] == {"ruleOrder": 4, "ruleKeyValue": {"SAFE": "HV"}, "copperValue": {}, "innerPlaneValue": {"PLANE": "Plane"}}
    nets = {json.loads(r.id)[1]: r.body for r in pcb.find("NET")}
    assert nets["GND"]["netType"] == "Power" and nets["D_P"]["differentialName"] == "D" and nets["D_P"]["isPositiveNet"] and nets["A"]["netType"] is None


ROOM = corners("BGA", (400, 400), (600, 400), (600, 600), (400, 600), (400, 400))


def test_rules_inside_a_room_become_a_constraint_region():
    """只在布局区域里生效的间距、线宽、过孔规则写成约束区域：两边都是“有一个对象完全在里面就生效”，用试验板在客户端里核对过。"""
    width = rule("Width", "Thin", 1, "WithinRoom('bga')", MINLIMIT="3mil", PREFEREDWIDTH="4mil", MAXLIMIT="9mil"), rule("Width", "Width", 2, MINLIMIT="5mil", PREFEREDWIDTH="8mil", MAXLIMIT="99mil")
    out, notes, made = three_pads(clearance("Close", 1, 3, "(WithinRoom('BGA') OR WithinRoom('Gone'))"), clearance("Clearance", 2, 6), *width, ROOM)
    square = tuple(mils(x, y) for x, y in ((400, 400), (600, 400), (600, 600), (400, 600)))
    assert [(a.name, a.layer, a.corners, a.rules) for a in out.areas] == [("BGA", None, square, {"SAFE": "Close", "TRACK": "Thin"})]
    assert table(out, "Close")[TRACK][TRACK] == 3 and not [t for t in notes if "没有迁移" in t] and out.used >= {"Close", "Thin"}
    docs = converted(made)[2]
    region = next(r for r in records(docs, "PCB", "REGION") if r.body["regionType"] == "CONSTRAINT")
    assert region.body["layerId"] == 12 and region.body["name"] == "BGA" and region.body["prohibitType"] == [] and region.body["locked"] is False  # 少了 locked，客户端就不认这个区域
    chosen = {r.id: r.body for r in records(docs, "PCB", "RULE_SELECTOR")}[json.dumps(["RULE_SELECTOR", ["REGION", region.id]], separators=(",", ":"))]
    assert chosen["ruleKeyValue"] == {"SAFE": "Close", "TRACK": "Thin"} and chosen["ruleOrder"] == 2  # 比成对网络的 3、单个网络的 4 优先
    assert chosen["copperValue"] == chosen["innerPlaneValue"] == {}  # 写成 null，客户端 4.1.148 的 format validate 会报错


def test_a_room_leaves_out_the_pours_its_rule_leaves_out():
    """规则说了某个铺铜除外（All - InNamedPolygon('X')）的那一层不写，有内电层时也要一层一层写，不然那里让开的间距会跟着变小。"""
    out, _, _ = three_pads(clearance("Close", 1, 3, "WithinRoom('BGA')", "All - InNamedPolygon('BACK')"), clearance("Clearance", 2, 6), ROOM)
    assert [(a.name, a.layer) for a in out.areas] == [("BGA Top", 1), ("BGA Mid", 2)]  # 重名的，客户端打开时会自己改名
    out, notes = translated(clearance("Close", 1, 3, "All", "WithinRoom('BGA')"), clearance("Clearance", 2, 6), ROOM, planes=True)
    assert [a.layer for a in out.areas] == [1, 32] and not [t for t in notes if "没有迁移" in t]


@pytest.mark.parametrize("scope, priority, room", [("WithinRoom('BGA') And IsVia", 1, ROOM), ("WithinRoom('BGA') Or InNet('HV')", 1, ROOM), ("WithinRoom('BGA')", 3, ROOM), ("WithinRoom('BGA')", 1, corners("BGA", (400, 400), (600, 400), (600, 600), KIND1="1"))],
                         ids=["还有别的条件", "不只是区域", "排在按网络定的后面", "区域带圆弧"])
def test_a_room_rule_that_would_act_differently_is_reported(scope, priority, room):
    """约束区域在客户端里总是优先。本来排在按网络定的规则后面的，写了反而会盖住那条。"""
    out, notes, _ = three_pads(clearance("Close", priority, 3, scope), clearance("Ground", 2, 9, "InNet('GND')"), clearance("Clearance", 4, 6), room)
    assert out.areas == [] and [notes.effect(t) for t in notes if "规则 Close 没有迁移" in t or "规则 Close 只迁移了一部分" in t] == [PENDING]


def test_a_rule_for_the_vias_of_a_net_changes_the_table_of_that_pair():
    """C3：USB 线离别的东西 23.6 mil，只有 GND 的回流过孔可以近到 7.9 mil。成对的规则有自己的表，过孔那几格单独写。"""
    rules = clearance("Return", 1, 8, "InNetClass('USB')", "InNet('GND') And IsVia"), clearance("Shield", 2, 24, "InNetClass('USB')", "Not InNetClass('USB')"), clearance("Clearance", 3, 10)
    out, notes = translated(*rules, rule("PlaneClearance", "Plane", 1, CLEARANCE="9mil"), rule("BoardOutlineClearance", "Edge", 1, GAP="30mil"), classes={"USB": ["D_P", "D_N"]}, planes=True)
    pair = ("NET_CLASS", "USB"), ("NET", "GND")
    target = pair if pair in out.selectors else pair[::-1]
    assert out.selectors[target] == {"SAFE": "Return、Shield"} and out.used >= {"Return", "Shield"}
    found = table(out, "Return、Shield")
    assert found[VIA][TRACK] == found[VIA][VIA] == found[VIA][SMD] == 8 and found[TRACK][TRACK] == found[COPPER][TRACK] == 24
    assert found[OUTLINE][VIA] == 30  # 板边另有规则
    assert found[COPPER][VIA] == 24  # 表是对称的，分不出是 USB 的铺铜对 GND 的过孔，还是反过来。取大的，重灌时 GND 的铜才不会靠近 USB 的过孔
    assert out.inner[target] == "Plane"  # 内电层上照样用自己的，不跟着成对的变
    assert [notes.effect(t) for t in notes if "规则 Return 原来只对一边的对象放宽" in t] == [PENDING] and not [t for t in notes if "Return" in t and "迁移" in t]


def test_a_rule_for_a_known_and_an_unclear_room():
    round_room = corners("Round", (400, 400), (600, 400), (600, 600), KIND1="1")
    out, notes, _ = three_pads(clearance("Close", 1, 3, "WithinRoom('BGA') Or WithinRoom('Round')"), clearance("Clearance", 2, 6), ROOM, round_room)
    assert [a.name for a in out.areas] == ["BGA"] and [t for t in notes if "规则 Close 只迁移了一部分" in t] and not [t for t in notes if "Close 没有迁移" in t]


def test_rooms_beat_rules_for_the_vias_of_a_net():
    rules = clearance("Return", 1, 8, "InNet('HV')", "InNet('GND') And IsVia"), clearance("Room", 2, 5, "WithinRoom('BGA')"), clearance("Shield", 3, 24, "InNet('HV')"), clearance("Clearance", 4, 10)
    out, notes = translated(*rules, ROOM)
    assert [a.rules for a in out.areas] == [{"SAFE": "Room"}] and [t for t in notes if "Return 在约束区域里不起作用" in t]


def test_minus_means_except():
    known = {"yes": True, "no": False}
    value = lambda text: judge(text, lambda name, argument: known.get(name))
    assert [value(t) for t in ("yes - no", "yes - yes", "no - no", "yes - no - yes", "yes - maybe", "no - maybe", "yes - (no or yes)")] == [True, False, False, False, None, False, False]


def test_pairs_without_a_rule_of_their_own_are_not_limited():
    """盲测 29 号：只给两个差分对类定了规则。拿其中一条当所有差分对的默认，会多报两千多条违规。"""
    limits = dict(MINLIMIT="6mil", MOSTFREQGAP="7mil", MAXLIMIT="10mil", TOPLAYER_MINWIDTH="5mil", TOPLAYER_PREFWIDTH="6mil", TOPLAYER_MAXWIDTH="7mil", MIDLAYER1_MINWIDTH="5mil", MIDLAYER1_PREFWIDTH="6mil",
                  MIDLAYER1_MAXWIDTH="7mil", BOTTOMLAYER_MINWIDTH="5mil", BOTTOMLAYER_PREFWIDTH="6mil", BOTTOMLAYER_MAXWIDTH="7mil")
    out, _ = translated(rule("DiffPairsRouting", "USB", 1, "InDifferentialPair('D')", **limits), pairs=[("D", "D_P", "D_N"), ("E", "A", "B")])
    rules = {n: (d, c) for k, n, d, c in out.rules if k == "DIFFER_ENTAIL"}
    assert out.selectors["DIFF_PAIR", "D"] == {"DIFFER_ENTAIL": "USB"} and out.selectors["DIFF_PAIR", "E"] == {} and rules["默认差分对"][0] and not rules["USB"][0]
    loose, tight = rules["默认差分对"][1], rules["USB"][1]
    assert loose["stroWidth"]["content"][0] == {"layerId": 1, "stroMin": 0.1, "stroDef": 6, "stroMax": 1000} and loose["spacing"]["content"][0] == {"layerId": 1, "spacMin": 0.1, "spacDef": 7}
    assert tight["stroWidth"]["content"][0]["stroMin"] == 5 and tight["spacing"]["content"][0]["spacMin"] == 6


def test_clearance_without_a_general_rule():
    """盲测 22 号：只有“所有对象对铺铜”和“对 Keep-Out 层”两条。不写默认的，客户端用自己的 10 mil，重灌时铜会多让出一圈。"""
    out, notes = translated(clearance("poly", 1, 5.9, "All", "InPoly"), clearance("Clearance", 2, 4, "All", "OnLayer('Keep-Out Layer')"))
    assert [(n, d) for k, n, d, _ in out.rules if k == "SAFE"] == [("默认间距", True)]
    assert table(out, "默认间距")[TRACK][TRACK] == 4 and table(out, "默认间距")[COPPER][TRACK] == 5.9 and [notes.effect(t) for t in notes if "最小的 4 mil" in t] == [PENDING]


def test_blind_and_buried_vias_take_their_own_size_rule():
    size = lambda name, priority, scope, d: rule("RoutingVias", name, priority, scope, MINWIDTH=f"{d}mil", WIDTH=f"{d}mil", MAXWIDTH=f"{d}mil", MINHOLEWIDTH="4mil", HOLEWIDTH="4mil", MAXHOLEWIDTH="4mil")
    rules = size("Buried", 1, "IsBuriedVia", 9), size("Blind", 2, "IsBlindVia", 10), size("Thru", 3, "IsThruVia", 20)
    made = replace(board(*rules), vias=[Via(0, 0, *mils(100, 100), 9 * MIL, 4 * MIL, 1, 2, layers=(1, 2)), Via(1, 0, *mils(200, 100), 20 * MIL, 4 * MIL, 1, 32)])
    notes = Notes()
    out = translate(made, COPPERS, notes)
    assert out.spans == {(1, 2): "Blind"} and [(n, d) for k, n, d, _ in out.rules if k == "RADIUS"] == [("Thru", True), ("Blind", False)] and not [t for t in notes if "没有迁移" in t]
    blinds = next(r.body for r in records(converted(made)[2], "PCB", "RULE") if json.loads(r.id)[1] == "BLIND")["ruleContext"]["blinds"]["content"]
    assert [(b["name"], b["viaSizeRule"]) for b in blinds] == [("L1-L2", "Blind")]
    out, notes = translated(size("Any", 1, "InDrillLayerPair('Top - Bottom')", 20))  # 盲测 15 号：说的就是通孔
    assert [(n, d) for k, n, d, _ in out.rules if k == "RADIUS"] == [("Any", True)] and not list(notes)
    notes = Notes()  # 说不准的：孔的大小也不合，不能当成归它管
    out = translate(replace(made, rules=[size("Tiny", 1, "IsMicroVia", 8), size("Any", 2, "All", 9)]), COPPERS, notes)
    assert out.spans == {(1, 2): "Any"} and [t for t in notes if "过孔规则 Tiny 没有迁移" in t]


def test_each_kind_of_blind_via_takes_the_rule_that_governs_it():
    size = lambda name, priority, scope, d: rule("RoutingVias", name, priority, scope, MINWIDTH=f"{d}mil", WIDTH=f"{d}mil", MAXWIDTH=f"{d}mil", MINHOLEWIDTH="4mil", HOLEWIDTH="4mil", MAXHOLEWIDTH="4mil")
    via = lambda k, net, d, layers: Via(k, net, *mils(100 * k, 100), d * MIL, 4 * MIL, *((layers[0], layers[-1]) if layers else (1, 32)), layers=layers)
    radius = lambda out: {n: (d, c["minRadius"], c["defRadius"], c["maxRadius"]) for k, n, d, c in out.rules if k == "RADIUS"}
    vias = [via(0, 0, 8, (1, 2)), via(1, 0, 8, (1, 2)), via(2, 0, 20, (2, 32)), via(3, 0, 20, ()), via(4, 0, 12, (39, 32))]

    def drilled(*rules):
        notes = Notes()
        return translate(replace(board(*rules), vias=vias), COPPERS, notes), notes

    # S1：规则按钻的层对写，还是改版之前的，只有一条对得上现在的板子。别的过孔在 Altium 里没有规则管，不能拿客户端的默认值去查
    out, notes = drilled(size("Old", 1, "InDrillLayerPair('L1 - L6')", 30), size("Micro", 2, "InDrillLayerPair('Top - Mid')", 8))
    assert out.spans == {(1, 2): "Micro", (2, 32): "过孔大小不限", (39, 32): "过孔大小不限_2"}
    assert radius(out) == {"过孔大小不限": (True, 0.5, 10, 5000), "Micro": (False, 4, 4, 4), "过孔大小不限_2": (False, 0.5, 6, 5000)} and not [t for t in notes if "过孔规则" in t]
    # V17：两条规则按网络分，这一种盲孔全是 GND，就用 GND 那条
    out, _ = drilled(size("Shield", 1, "IsVia And InNet('GND')", 8), size("Rest", 2, "Not (IsVia And InNet('GND'))", 20))
    assert out.spans[1, 2] == "Shield" and radius(out)["Rest"][0] is True
    # X81：前一条说不准，过孔的大小只合它，不合后面确定的那条
    out, notes = drilled(size("Micro", 1, "IsMicroVia", 8), size("Rest", 2, "All", 20))
    assert out.spans == {(1, 2): "Micro", (2, 32): "Rest", (39, 32): "Rest"} and [t for t in notes if "过孔规则 Micro 的作用范围判断不了：IsMicroVia。照过孔的大小" in t]
    # V18：同一种盲孔里有两种大小，各归一条。客户端一种只能指定一条，合成一条，两种都不报错
    vias = [via(k, 0, d, (1, 2)) for k, d in enumerate((8, 8, 14))]
    out, notes = drilled(size("Micro", 1, "IsLinkedToPadViaTemplate('v8')", 8), size("Rest", 2, "All", 14))
    assert out.spans == {(1, 2): "Micro、Rest"} and radius(out)["Micro、Rest"] == (False, 4, 4, 7) and [t for t in notes if "Micro、Rest 管着同一种盲孔" in t]


def test_layers_with_their_own_width_rule_share_one():
    """V17：射频层一条，别的层一条，哪一条都管不到所有的层。"""
    width = lambda name, priority, scope, w: rule("Width", name, priority, scope, MINLIMIT=f"{w}mil", PREFEREDWIDTH=f"{w}mil", MAXLIMIT=f"{w}mil")
    out, notes = translated(width("RF", 1, "OnLayer('Bottom')", 4), width("Rest", 2, "Not OnLayer('Bottom')", 6))
    (name, default, content), = [(n, d, c) for k, n, d, c in out.rules if k == "TRACK"]
    assert (name, default) == ("Rest、RF", True) and content["track"]["isOpen"] and [(c["layerId"], c["stroDef"]) for c in content["track"]["content"]] == [(1, 6), (15, 6), (2, 4)]
    assert not [t for t in notes if "线宽规则" in t] and out.used >= {"RF", "Rest"}


def test_what_no_rule_covers_is_not_left_to_the_defaults_of_the_client():
    """客户端缺了哪一类规则，就拿自己的默认值去查，报出一堆原设计没有的违规。"""
    lines = [track(k, 0, 1, (100, 100 * k), (300, 100 * k), width=w) for k, w in enumerate((7, 7, 20))]
    out = translate(replace(board(clearance("Clearance", 1, 6)), tracks=lines), COPPERS, Notes())
    by = {k: (n, d, c) for k, n, d, c in out.rules}
    assert by["TRACK"][:2] == ("线宽不限", True) and by["TRACK"][2]["track"]["content"][0] == {"layerId": 1, "stroMin": 1, "stroDef": 7, "stroMax": 10000}
    assert by["RADIUS"][:2] == ("过孔大小不限", True) and by["OTHER"][2]["holeClearance"] == by["OTHER"][2]["deviceClearance"] == 0
    assert not translated()[0].rules  # 源文件里一条规则都没有的，不知道原来怎样，用客户端自己的


def test_every_pad_is_in_the_class_of_all_pads():
    out, notes = translated(rule("PolygonConnect", "Pads", 1, "InPadClass('All Pads')", **RELIEF))
    assert [(n, d) for k, n, d, _ in out.rules if k == "COPPER"] == [("Pads", True)] and out.own == {}


def test_a_board_is_converted_even_if_its_rules_cannot_be(monkeypatch):
    from portproof import writer

    monkeypatch.setattr(writer, "translate", lambda *_: 1 / 0)
    _, conv, docs = converted(board(clearance("Clearance", 1, 6), classes={"Power": ["GND"]}))
    assert [t for t in conv.notes if "都没有迁移" in t and "ZeroDivisionError" in t and conv.notes.effect(t) == PENDING] and records(docs, "FOOTPRINT", "PAD")
    assert next(r.body for r in records(docs, "PCB", "NET") if json.loads(r.id)[1] == "GND")["netType"] == "Power"  # 网络类和差分对照样在
