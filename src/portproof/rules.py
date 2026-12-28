"""设计规则、网络类、差分对：从 Altium 的写法翻译成嘉立创EDA 的。

两边的规则选法不同。Altium 是一张有优先级的表，每条规则带一个作用范围的表达式，对每个对象取第一条匹配的。嘉立创EDA 每一类规则
有一条默认的，再给个别网络、网络类、差分对、一对网络另外指定一条。所以这里不逐条翻译，而是对每个网络按 Altium 的办法找出
实际起作用的是哪条，不是默认那条的，再给这个网络指定。

按网络说不清的：只在布局区域里生效的写成约束区域；按器件、焊盘类、某个铺铜定的连接方式写在各个焊盘上；只管一个网络的过孔的，
写进这一对网络的间距表。还剩下的（某个器件的间距、某一层的规则）嘉立创EDA 表示不了，写进转换说明。
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace

from .eprj3 import num
from .ir import BOTTOM_LAYER, MULTI_LAYER, TOP_LAYER, UNITS_PER_MIL, Board, Pad, Polygon, Rule, Via, default_layer_name, flatten, is_copper, is_plane
from .notes import CHANGED, PENDING, Notes
from .scope import (COPPER, FILL, HOLE, KIND_WORDS, LAYERED, LINE, OUTLINE, ROWS, SLOT, SMD, SMD_TEST, TEXT, TH, TH_TEST, TRACK, VIA, Compare, Objects, RuleError, Scopes, _encloses, judge,
                    rule_length, rules_of)

# Altium 间距表里的对象是哪几行
_OBJECTS = {"Track": (TRACK, LINE), "Arc": (TRACK, LINE), "SMDPad": (SMD, SMD_TEST), "THPad": (TH, TH_TEST), "Via": (VIA,), "Fill": (FILL,), "Region": (FILL,), "Poly": (COPPER,),
            "Text": (TEXT,), "Hole": (HOLE,), "OutlineEdge": (OUTLINE, SLOT)}
MAX_PAIRS = 3000  # 一对一对指定间距的网络，最多写这么多对

TITLES = {"Clearance": "间距", "Width": "线宽", "RoutingVias": "过孔", "DiffPairsRouting": "差分对", "PolygonConnect": "铺铜连接", "PlaneConnect": "内电层连接",
          "HoleToHoleClearance": "孔到孔间距", "ComponentClearance": "器件间距", "BoardOutlineClearance": "板边间距", "PlaneClearance": "内电层间距", "Length": "线长", "MatchedLengths": "等长"}
_ELSEWHERE = {"SolderMaskExpansion", "PasteMaskExpansion", "ShortCircuit", "UnRoutedNet"}  # 在别处用掉了，或者客户端本来就检查


# 没有迁移的规则，多数在嘉立创EDA 里没有对应的写法。设计者改过的点名列出来；下面两种对接着改板没有影响，合在一起说一句。159 块板子每块都有二十条上下，全列出来反而看不到要紧的
_NOT_TAKEN = {
    "HoleSize": "孔径范围", "Height": "器件高度", "NetAntennae": "悬空的线头", "SilkToSilkClearance": "丝印间距", "MinimumSolderMaskSliver": "阻焊桥", "SilkToSolderMaskClearance": "丝印到开窗",
    "SilkscreenOverComponentPads": "丝印到开窗", "MinimumAnnularRing": "最小焊环", "MaxMinImpedance": "阻抗", "RoutingLayers": "允许布线的层", "AcuteAngle": "锐角",
    "ViasUnderSMD": "焊盘上打孔", "SMDNeckDown": "焊盘出线宽度", "SMDEntry": "焊盘进线方向", "SMDToCorner": "焊盘到拐角", "SMDToPlane": "焊盘到内电层", "MaximumViaCount": "过孔数量", "Creepage": "爬电距离", "ReturnPath": "回流路径",
}
_ALTIUM_ONLY = {"FanoutControl", "RoutingTopology", "RoutingCorners", "RoutingPriority", "LayerPairs", "UnpouredPolygon", "SilkToBoardRegionClearance", "SupplyNets", "RoomDefinition", "Testpoint", "TestPointUsage",
                "AssemblyTestpoint", "AssemblyTestPointUsage", "FabricationTestpoint", "FabricationTestPointUsage", "OvershootRising", "OvershootFalling", "UndershootRising", "UndershootFalling"}  # 自动布线、测试点检查、仿真用的，还有摆器件用的布局区域
_AS_CREATED = {"HoleSize": {"MINLIMIT": 1, "MAXLIMIT": 100}, "Height": {"MINHEIGHT": 0, "MAXHEIGHT": 1000}, "SilkToSilkClearance": {"SILKTOSILKCLEARANCE": 10}, "MinimumSolderMaskSliver": {"MINSOLDERMASKWIDTH": 10},
               "SilkToSolderMaskClearance": {"MINSILKSCREENTOMASKGAP": 10}, "SilkscreenOverComponentPads": {"MINSILKSCREENTOMASKGAP": 10}, "NetAntennae": {"NETANTENNAETOLERANCE": 0}}  # 新建板子时自带的值，mil
_NO_LIMIT = 10000  # 上限到了 254 mm，就等于没有限制，mil


# ---- 结果 ----


@dataclass(frozen=True)
class Area:
    """约束区域：完全在里面的东西用另外的规则，比按网络指定的优先。"""

    name: str
    layer: int | None  # Altium 的层编号；None 是所有层
    corners: tuple[tuple[int, int], ...]  # 内部单位
    rules: dict[str, str] = field(default_factory=dict, compare=False)  # {类型: 规则名}


@dataclass
class RuleSet:
    rules: list[tuple[str, str, bool, dict]] = field(default_factory=list)  # (类型, 名称, 是不是默认, 内容)
    selectors: dict[tuple, dict[str, str]] = field(default_factory=dict)  # 选择器标识（JSON 用的列表写成 tuple 存）→ {类型: 规则名}
    order: dict[tuple, int] = field(default_factory=dict)  # 选择器标识 → 优先级，数值小的优先
    inner: dict[tuple, str] = field(default_factory=dict)  # 选择器标识 → 在内电层上用哪条间距规则
    copper: dict[tuple, str] = field(default_factory=dict)  # 选择器标识 → 这个网络的铺铜用哪条间距规则
    nets: dict[str, dict] = field(default_factory=dict)  # 网络 → 网络类、差分对
    used: set[str] = field(default_factory=set)  # 翻译出来的 Altium 规则
    areas: list[Area] = field(default_factory=list)
    spans: dict[tuple[int, ...], str] = field(default_factory=dict)  # 盲孔、埋孔经过的铜层（同 Via.layers）→ 过孔大小用哪条规则
    own: dict[int, tuple[str, float, float, int]] = field(default_factory=dict)  # 焊盘序号 → 它自己的连接方式，见 _connection()。没有的跟着规则走

    def name(self, kind: str, wanted: str) -> str:
        """同一类里不能重名。"""
        taken, name, k = {n for t, n, _, _ in self.rules if t == kind}, wanted or kind, 1
        while name in taken:
            k += 1
            name = f"{wanted}_{k}"
        return name

    def select(self, target: tuple, kind: str, rule: str, order: int) -> None:
        self.selectors.setdefault(target, {})[kind] = rule
        self.order[target] = order

    def select_copper(self, net: str, rule: str, plane: bool = False) -> None:
        self.selectors.setdefault(("NET", net), {})
        self.order.setdefault(("NET", net), 4)
        (self.inner if plane else self.copper)["NET", net] = rule


def _value(rule: Rule, *names: str) -> float | None:
    """规则里的长度，mil。没有这个参数时是 None。"""
    try:
        return rule_length(rule, *names) / UNITS_PER_MIL
    except RuleError:
        return None


def translate(board: Board, copper: list[tuple[int, int]], notes: Notes, joined: Iterable[int] = ()) -> RuleSet:
    """copper：各铜层的 (Altium 编号, 嘉立创EDA 编号)，从顶层到底层。joined：接着内电层的焊盘。"""
    out, scopes = RuleSet(), Scopes(board)
    objects, names = Objects(board, scopes), [n.name for n in board.nets]
    _nets(board, out, notes)
    _clearance(board, scopes, objects, names, out, notes)
    _plane_clearance(board, scopes, names, out, notes)
    for kind, target, build, loose in (("Width", "TRACK", _width, _any_width(board)), ("RoutingVias", "RADIUS", _via, _any_via(board))) if board.rules else ():
        _per_net(board, scopes, objects, names, out, notes, kind, target, lambda rule, build=build: build(rule, copper), loose)
    _own_connections(board, objects, out, notes, {
        "PolygonConnect": _connect(board, scopes, names, out, notes, "PolygonConnect", "COPPER"), "PlaneConnect": _connect(board, scopes, names, out, notes, "PlaneConnect", "PLANE")}, set(joined))
    untimed = _untimed(board)
    inside = _pairs(board, scopes, out, notes, copper, untimed)
    if rules_of(board, "Length"):
        _per_net(board, scopes, objects, names, out, notes, "Length", "NET_LENGTH", lambda rule: _length(rule, bool(board.stackup)), Rule("线长不限", "Length", True, 10**6, "All", "All", params={"MINLIMIT": "0mil", "MAXLIMIT": "0mil"}), untimed)
    _matched(board, scopes, names, out, notes, inside)
    rest = [r for r in board.rules if r.enabled and r.kind not in TITLES and r.kind not in _ELSEWHERE]
    idle = [r for r in rest if _is_idle(board, r)]
    if chosen := [r for r in rest if not any(r is i for i in idle)]:
        notes.add(PENDING, "这几种设计规则没有迁移：" + "、".join(dict.fromkeys(_NOT_TAKEN.get(r.kind, r.kind) for r in chosen)), len(chosen))
    if idle:
        notes.add(CHANGED, "没有改过的默认设计规则、宽到等于没有限制的，和只给 Altium 自动布线、测试点检查用的，没有写出，不影响接着改板", len(idle))
    return out


def _is_idle(board: Board, rule: Rule) -> bool:
    """这条规则不迁移，对接着改板有没有影响：没有返回 True。"""
    if rule.kind in _ALTIUM_ONLY:
        return True
    if rule.kind == "RoutingLayers":  # 有没有哪个铜层不让布线。参数名是 MID LAYER 1_V5，中间没有短横
        return not any(rule.params.get(f"{default_layer_name(l.id).upper().replace('-', ' ')}_V5", "").upper() == "FALSE" for l in board.layers if not l.plane)
    if rule.scope1.strip().lower() not in ("", "all", "ispad") or rule.kind not in _AS_CREATED:
        return False

    def is_unset(name: str, created: float) -> bool:
        own = _value(rule, name)
        return own is None or own == created or (own >= _NO_LIMIT if name.startswith("MAX") else own == 0)

    return all(is_unset(name, created) for name, created in _AS_CREATED[rule.kind].items())


def without_rules(board: Board) -> RuleSet:
    """只有网络类和差分对，没有规则。"""
    out = RuleSet()
    _nets(board, out, Notes())
    return out


def _rooms(expression: str) -> list[str]:
    """表达式只说了在哪几个布局区域里（WithinRoom('A') OR WithinRoom('B')）时，是哪几个。还有别的条件的不算。"""
    found: dict[str, None] = {}

    def collect(name: str, argument: str | Compare | None) -> bool | None:
        if name != "withinroom" or not isinstance(argument, str):
            return None
        found[argument.lower()] = None
        return False

    if judge(expression, collect) is not False:
        return []
    return list(found) if all(judge(expression, lambda name, argument: isinstance(argument, str) and argument.lower() == one) for one in found) else []


def _in_rooms(objects: Objects, out: RuleSet, notes: Notes, rule: Rule, target: str, write: Callable[[Rule], str]) -> bool:
    """只管布局区域里面的规则写成约束区域。返回写出来了没有。

    Altium 的 WithinRoom 和客户端的约束区域一样：两个对象里有一个完全在区域里就生效，跨出去的不算。用试验板在客户端里核对过。
    """
    board, scopes = objects.board, objects.scopes
    rooms, other = next(((r, o) for r, o in ((_rooms(rule.scope1), rule.scope2), (_rooms(rule.scope2), rule.scope1)) if r and scopes(o) is True), ([], ""))
    known = [r for r in rooms if objects.rooms.get(r, ())]
    unclear = [r for r in rooms if objects.rooms.get(r, ()) is None]  # 带圆弧边的。板子上没有的区域不算
    if not rooms or unclear and not known:
        return False
    if unclear:
        _partly(notes, rule)
    for room in known:
        # 规则说了某个铺铜除外的（All - InNamedPolygon('X')），那一层不写：重灌时离得远一点是安全的。
        # 有内电层时也要分层写：写成所有层的，内电层上让开过孔的间距也会跟着变
        barred = {q.layer for q in board.polygons if objects.pour(other, q) is False}
        layers = [l.id for l in board.layers if not l.plane]
        titles = {l.id: l.name for l in board.layers}
        for layer in [None] if not barred and len(layers) == len(board.layers) else [k for k in layers if k not in barred]:
            # 名称不能重复，不然客户端打开时会自己改名
            area = Area(objects.names[room] + (f" {titles[layer]}" if layer else ""), layer, tuple(objects.rooms[room]))
            area = next((a for a in out.areas if a == area), None) or (out.areas.append(area) or area)
            area.rules.setdefault(target, write(rule))  # 几条规则管同一个区域时，优先级高的先来
    return True


def _range(rule: Rule) -> str:
    """作用范围，写给人看。太长的截断。"""
    first, second = (s.strip() if s.strip().lower() not in ("", "all") else "" for s in (rule.scope1, rule.scope2))
    text = f"{first} 对 {second}" if first and second else first or second or "All"
    return text if len(text) <= 160 else text[:159] + "…"


def _skip(notes: Notes, rule: Rule) -> None:
    notes.add(PENDING, f"{TITLES[rule.kind]}规则 {rule.name} 没有迁移，它只管一部分对象：{_range(rule)}。嘉立创EDA 只能按网络、网络类、差分对来指定")


def _partly(notes: Notes, rule: Rule) -> None:
    notes.add(PENDING, f"{TITLES[rule.kind]}规则 {rule.name} 只迁移了一部分：{_range(rule)}。按网络说的写了，只涉及个别器件、区域的条件没有写")


def _nets(board: Board, out: RuleSet, notes: Notes) -> None:
    several = 0
    for c in board.classes_of("net"):
        for net in c.members:
            several += "netType" in out.nets.get(net, {})
            out.nets.setdefault(net, {}).setdefault("netType", c.name)
    if several:
        notes.add(CHANGED, "嘉立创EDA 里一个网络只能属于一个网络类，同时属于几个的只写了第一个", several)
    for d in board.diff_pairs:
        positive, negative = board.net_name(d.positive), board.net_name(d.negative)
        if not (positive and negative):
            notes.add(PENDING, "只有一个网络的差分对没有迁移")
            continue
        for net, side in ((positive, True), (negative, False)):
            out.nets.setdefault(net, {}).update(differentialName=d.name, isPositiveNet=side)


def _members(board: Board) -> dict[str, list[str]]:
    """网络类 → 写在它名下的网络（一个网络只算进第一个类）。"""
    found, taken = {}, set()
    for c in board.classes_of("net"):
        found[c.name] = [n for n in c.members if n not in taken]
        taken.update(c.members)
    return found


def _assign(board: Board, out: RuleSet, kind: str, chosen: dict[str, str]) -> None:
    """把规则指定给网络。整个网络类都用同一条的，类上也写一份，以后往类里加网络就跟着走。"""
    for net, rule in chosen.items():
        out.select(("NET", net), kind, rule, 4)
    for name, nets in _members(board).items():
        if nets and len({chosen.get(n) for n in nets}) == 1 and nets[0] in chosen:
            out.select(("NET_CLASS", name), kind, chosen[nets[0]], 4)


def _distinct(items: Iterable) -> list:
    """去掉重复的规则（或规则的组合），按出现的先后。规则里有字典，不能直接当字典的键。"""
    return list({(tuple(map(id, i)) if isinstance(i, tuple) else id(i)): i for i in items}.values())


def _first(rules: Iterable[Rule], fits: Callable[[Rule], bool | None]) -> Rule | None:
    return next((r for r in rules if fits(r)), None)


def _any_width(board: Board) -> Rule:
    """原设计没有规则管到的线宽。写一条不限的，免得客户端拿自己的默认值去查，报出原设计没有的违规。新画的线照板上最常见的宽度，过孔也这样。"""
    widths = Counter(t.width for t in board.tracks if t.net is not None and is_copper(t.layer))
    normal = widths.most_common(1)[0][0] / UNITS_PER_MIL if widths else 10
    return Rule("线宽不限", "Width", True, 10**6, "All", "All", params={"MINLIMIT": "1mil", "PREFEREDWIDTH": f"{normal}mil", "MAXLIMIT": "10000mil"})


def _any_via(board: Board, layers: tuple[int, ...] = ()) -> Rule:
    """同上，没有规则管到的过孔。layers：哪一种盲孔、埋孔，空的是通孔。S1 的规则还是改版之前的，2293 个过孔里只有一种归它们管。"""
    sizes = Counter((v.diameter, v.hole) for v in board.vias if v.layers == layers and v.hole > 0)
    width, hole = (v / UNITS_PER_MIL for v in (sizes.most_common(1)[0][0] if sizes else (24 * UNITS_PER_MIL, 12 * UNITS_PER_MIL)))
    return Rule("过孔大小不限", "RoutingVias", True, 10**6, "All", "All", params={
        "MINWIDTH": "1mil", "WIDTH": f"{width}mil", "MAXWIDTH": "10000mil", "MINHOLEWIDTH": "1mil", "HOLEWIDTH": f"{hole}mil", "MAXHOLEWIDTH": "10000mil"})


def _by_layer(found: dict[int, Rule]) -> Rule:
    """各层归不同的线宽规则管：合成一条，每一层用自己的值。V17 的射频层单独有一条，别的层是 Not OnLayer('L6_RF_QD')。"""
    parts = _distinct(found.values())
    params = dict(parts[0].params)
    for layer, rule in found.items():
        for own, general in zip(("MINWIDTH", "PREFWIDTH", "MAXWIDTH"), ("MINLIMIT", "PREFEREDWIDTH", "MAXLIMIT")):
            name = f"{_layer_prefix(layer)}_{own}"
            params[name] = rule.params.get(name) or rule.params.get(general, "")
    return replace(parts[0], name="、".join(r.name for r in parts), priority=min(r.priority for r in parts), params=params)


def _widest(rules: list[Rule]) -> Rule:
    """几条过孔规则合成一条：范围取最宽的，新过孔的大小照第一条。"""
    ends = {name: f"{pick(_value(r, name) for r in rules)}mil" for name, pick in (("MINWIDTH", min), ("MAXWIDTH", max), ("MINHOLEWIDTH", min), ("MAXHOLEWIDTH", max))}
    return replace(rules[0], name="、".join(r.name for r in rules), params={**rules[0].params, **ends})


def _fits_via(rule: Rule, v: Via) -> bool:
    """过孔的大小合不合这条规则。"""
    low, high, low_hole, high_hole = (_value(rule, name) for name in ("MINWIDTH", "MAXWIDTH", "MINHOLEWIDTH", "MAXHOLEWIDTH"))
    return low - 0.01 <= v.diameter / UNITS_PER_MIL <= high + 0.01 and low_hole - 0.01 <= v.hole / UNITS_PER_MIL <= high_hole + 0.01


def _via_rule(objects: Objects, rules: list[Rule], v: Via) -> Rule | None:
    """管着这个过孔的规则。前面有说不准的（IsMicroVia、按过孔模板认的），孔的大小合那一条、又不合后面确定的，就是那一条（加测 X81，验收 V18）。"""
    sure = _first(rules, lambda r: objects.via(r.scope1, v))
    if sure is None or not _fits_via(sure, v):
        return _first(rules[:rules.index(sure)] if sure else rules, lambda r: objects.via(r.scope1, v) is None and _fits_via(r, v)) or sure
    return sure


def _per_net(board: Board, scopes: Scopes, objects: Objects, names: list[str], out: RuleSet, notes: Notes, kind: str, target: str, build: Callable[[Rule], dict | None], fallback: Rule,
             untimed: set[str] = frozenset()) -> None:
    """只看网络的规则（线宽、过孔、线长）。fallback：别的规则都没有管到的网络用它。untimed：见 _untimed()，按延时定的规则不给它们。"""
    row = VIA if kind == "RoutingVias" else None
    rules = [r for r in rules_of(board, kind) if build(r) is not None] + [fallback]
    for rule in rules_of(board, kind) if kind == "Length" else ():
        if build(rule) is None:
            notes.add(PENDING, f"{TITLES[kind]}规则 {rule.name} 没有迁移：是按延时定的，板子却没有层压结构，算不出延时")
    layers = scopes.signals if kind == "Width" and any(re.search(LAYERED, r.scope1, re.IGNORECASE) for r in rules) else [None]
    merged: dict[tuple[int, ...], Rule] = {}
    parts: dict[int, list[Rule]] = {}  # 合成的规则 → 由哪几条合成

    def pick(net: str | None) -> Rule:
        found = [_first(rules, lambda r: scopes(r.scope1, net, row, layer=layer)) for layer in layers]
        if all(r is found[0] for r in found):
            return found[0]
        key = tuple(map(id, found))
        if key not in merged:
            merged[key] = _by_layer({layer[0]: r for layer, r in zip(layers, found)})
            parts[id(merged[key])] = found
        return merged[key]

    default, chosen = pick(None), {n: pick(n) for n in names}
    if mute := [n for n, r in chosen.items() if n.lower() in untimed and _flag(r, "USEDELAYUNITS")]:
        notes.add(PENDING, _NO_DELAY, len(mute))
        chosen.update(dict.fromkeys(mute, fallback))
    chosen = {n: r for n, r in chosen.items() if r is not default}
    if kind == "Length" and default is fallback and not chosen:  # 客户端本来就不查线长，不用写
        return _leftover(notes, scopes, names, rules, [])
    written: dict[int, str] = {}

    def use(rule: Rule) -> str:
        if id(rule) not in written:
            written[id(rule)] = out.name(target, rule.name)
            out.rules.append((target, written[id(rule)], rule is default, build(rule)))
            out.used.update(r.name for r in parts.get(id(rule), [rule]))
        return written[id(rule)]

    use(default)
    _assign(board, out, target, {n: use(r) for n, r in chosen.items()})
    drilled = _spans(board, objects, rules[:-1], fallback, parts, notes) if row == VIA else {}
    out.spans.update({layers: use(rule) for layers, rule in drilled.items()})
    first = min(r.priority for r in (default, *chosen.values()))
    placed = [r for r in rules if r.priority < first and _in_rooms(objects, out, notes, r, target, use)]
    used = [p for r in (default, *chosen.values(), *drilled.values()) for p in parts.get(id(r), [r])]
    unclear = [r for r in rules if any(objects.via(r.scope1, v) is None for v in board.vias if v.layers)] if drilled else []
    for rule in unclear:
        if any(rule is u for u in used):
            notes.add(PENDING, f"过孔规则 {rule.name} 的作用范围判断不了：{_range(rule)}。照过孔的大小，认定它管着这样大的盲孔、埋孔")
        else:
            _skip(notes, rule)
    _leftover(notes, scopes, names, [r for r in rules if not any(r is p for p in (*placed, *unclear))], used, (row,), layers)


def _spans(board: Board, objects: Objects, rules: list[Rule], fallback: Rule, parts: dict[int, list[Rule]], notes: Notes) -> dict[tuple[int, ...], Rule]:
    """每一种盲孔、埋孔用哪条过孔规则。客户端一种只能指定一条：里面的过孔归几条规则管的（验收 V18 有两种孔径），合成一条，取最宽的范围。"""
    kinds: dict[tuple[int, ...], list[Via]] = defaultdict(list)
    for v in board.vias:
        if v.layers and v.hole > 0:
            kinds[v.layers].append(v)
    size = lambda rule: (rule.params["WIDTH"], rule.params["HOLEWIDTH"])
    loose, merged, found = {size(fallback): fallback}, {}, {}  # 不限大小的，新过孔一样大的合用一条
    for layers, vias in kinds.items():
        spare = _any_via(board, layers)
        spare = loose.setdefault(size(spare), spare)
        by = {id(r): r for r in rules} | {id(spare): spare}
        key = tuple(k for k, _ in Counter(id(_via_rule(objects, rules, v) or spare) for v in vias).most_common())  # 管得最多的在前
        if len(key) > 1 and key not in merged:
            merged[key] = _widest([by[k] for k in key])
            parts[id(merged[key])] = [by[k] for k in key]
            notes.add(PENDING, f"过孔规则 {merged[key].name} 管着同一种盲孔、埋孔里的不同过孔，嘉立创EDA 一种只能指定一条，合成了一条，取最宽的范围")
        found[layers] = merged[key] if len(key) > 1 else by[key[0]]
    return found


def _leftover(notes: Notes, scopes: Scopes, names: list[str], rules: list[Rule], used: list[Rule], rows: tuple[int | None, ...] = (None,), layers: Iterable = (None,)) -> None:
    """作用范围没有完全照搬的规则，要告诉用户。没有用上、又不是因为被前面的规则盖住的，是没有迁移；用上了的，是只迁移了一部分。"""
    for rule in rules:
        if not any(scopes.exact(e, n, row, layer) is None for e in (rule.scope1, rule.scope2) for n in (None, *names) for row in rows for layer in layers):
            continue
        if not any(rule is u for u in used):
            _skip(notes, rule)
        else:
            _partly(notes, rule)


# ---- 线宽、过孔、差分对 ----


def _layer_prefix(layer: int) -> str | None:
    """各层单独的数值，参数名以什么开头。内电层上不布线，没有。"""
    return "TOPLAYER" if layer == TOP_LAYER else "BOTTOMLAYER" if layer == BOTTOM_LAYER else f"MIDLAYER{layer - 1}" if 2 <= layer <= 31 else None


def _widths(rule: Rule, copper: list[tuple[int, int]], base: tuple[str, str, str]) -> list[dict] | None:
    content = []
    for altium, ours in copper:
        prefix = _layer_prefix(altium)
        low, normal, high = (next((v for name in ([f"{prefix}_{own}"] if prefix else []) + [general] if name and (v := _value(rule, name)) is not None), None)
                             for own, general in zip(("MINWIDTH", "PREFWIDTH", "MAXWIDTH"), base))
        content.append((ours, low, normal, high))
    known = [c for c in content if None not in c]
    if not known:
        return None
    fill = known[0][1:]  # 内电层没有单独的数值，跟着顶层写
    return [dict(zip(("layerId", "stroMin", "stroDef", "stroMax"), (ours, *(num(a if a is not None else b) for a, b in zip(v, fill))))) for ours, *v in content]


def _same_on_all_layers(content: list[dict]) -> bool:
    return len({tuple(v for k, v in c.items() if k != "layerId") for c in content}) == 1


def _width(rule: Rule, copper: list[tuple[int, int]]) -> dict | None:
    content = _widths(rule, copper, ("MINLIMIT", "PREFEREDWIDTH", "MAXLIMIT"))
    return content and {"unit": "mil", "track": {"isOpen": not _same_on_all_layers(content), "content": content}}


def _via(rule: Rule, copper: list[tuple[int, int]]) -> dict | None:
    values = [_value(rule, name) for name in ("MINWIDTH", "WIDTH", "MAXWIDTH", "MINHOLEWIDTH", "HOLEWIDTH", "MAXHOLEWIDTH")]
    return None if None in values else {"unit": "mil"} | {k: num(v / 2) for k, v in zip(("minRadius", "defRadius", "maxRadius", "minInner", "defInner", "maxInner"), values)}


def _pair_rule(rule: Rule, copper: list[tuple[int, int]]) -> dict | None:
    widths = _widths(rule, copper, ("", "", ""))
    low, normal = _value(rule, "MINLIMIT"), _value(rule, "MOSTFREQGAP", "MINLIMIT")
    if widths is None or low is None:
        return None
    gaps = []
    for altium, ours in copper:
        prefix = _layer_prefix(altium)
        own = lambda name, general: v if prefix and (v := _value(rule, f"{prefix}_{name}")) is not None else general
        gaps.append({"layerId": ours, "spacMin": num(own("MINGAP", low)), "spacDef": num(own("PREFGAP", normal))})
    # 长度误差在 Altium 里归等长规则管，见 _pairs()。没有那样的规则时放到最宽，免得报出原设计没有的违规
    return {"unit": "mil", "stroWidth": {"isOpen": not _same_on_all_layers(widths), "content": widths}, "spacing": {"isOpen": not _same_on_all_layers(gaps), "content": gaps},
            "toleranceUnit": "mil", "differPairLenTolerMax": 1000}


def _pairs(board: Board, scopes: Scopes, out: RuleSet, notes: Notes, copper: list[tuple[int, int]], untimed: set[str]) -> list[Rule]:
    """返回用上了哪几条等长规则。"""
    rules = [r for r in rules_of(board, "DiffPairsRouting") if _pair_rule(r, copper) is not None]
    if not rules:
        return []
    whole = {d.name: (board.net_name(d.positive), board.net_name(d.negative)) for d in board.diff_pairs}
    whole = {name: nets for name, nets in whole.items() if all(nets)}
    default = _first(rules, lambda r: scopes(r.scope1)) or replace(rules[-1], name="默认差分对")
    free = default not in rules  # 只给个别差分对定过规则，别的在 Altium 里不受限制：默认的照最后一条的常用值写，上下限放开（盲测 29 号）
    fits = lambda r, nets: scopes(r.scope1, nets[0]) and scopes(r.scope1, nets[1])
    chosen = {name: _first(rules, lambda r: fits(r, nets)) or default for name, nets in whole.items()}
    # 两根线长度能差多少，由管“差分对内”的等长规则定
    inside = [r for r in rules_of(board, "MatchedLengths") if _flag(r, "CHECKNETSINDIFFPAIR") and _tolerance(r, bool(board.stackup))]
    close = {name: _first(inside, lambda r: fits(r, nets)) for name, nets in whole.items()}
    used = _distinct(r for r in close.values() if r)
    if mute := [n for n, r in close.items() if r and _flag(r, "USEDELAYUNITS") and untimed & {x.lower() for x in whole[n]}]:
        notes.add(PENDING, _NO_DELAY, 2 * len(mute))
        close.update(dict.fromkeys(mute))
    written = {}
    for rule, limit in [(default, None), *_distinct((chosen[n], close[n]) for n in whole if chosen[n] is not default or close[n])]:
        label, content = "、".join(r.name for r in (rule, limit) if r), _pair_rule(rule, copper)
        written[id(rule), id(limit)] = out.name("DIFFER_ENTAIL", label)
        if free and rule is default:
            for c in content["stroWidth"]["content"]:
                c.update(stroMin=0.1, stroMax=1000)
            for c in content["spacing"]["content"]:
                c.update(spacMin=0.1)
        if limit:
            content["toleranceUnit"], content["differPairLenTolerMax"] = _tolerance(limit, True)
            out.used.add(limit.name)
        out.rules.append(("DIFFER_ENTAIL", written[id(rule), id(limit)], rule is default and limit is None, content))
        out.used.add(rule.name)
    for name in whole:
        out.selectors.setdefault(("DIFF_PAIR", name), {})
        out.order[("DIFF_PAIR", name)] = 4
        if chosen[name] is not default or close[name]:
            out.select(("DIFF_PAIR", name), "DIFFER_ENTAIL", written[id(chosen[name]), id(close[name])], 4)
    _leftover(notes, scopes, [n for nets in whole.values() for n in nets], rules, [default, *chosen.values()])
    return used


# ---- 线长、等长 ----

_NO_DELAY = "按延时定的线长和误差，有的网络没有写：它们走过的内层，上下两面介质的介电常数不同，客户端算不出延时"


def _untimed(board: Board) -> set[str]:
    """客户端算不出延时的网络，小写：走过的内层，上下两面介质的介电常数不同。给它们写按延时定的规则，DRC 会一条条地报“算不出来”（加测 X80、X81）。"""
    uneven = {layer.id for above, layer in zip(board.layers, board.layers[1:-1]) if above.below and layer.below and above.below.permittivity != layer.below.permittivity}
    return {name.lower() for o in (*board.tracks, *board.arcs) if o.layer in uneven and (name := board.net_name(o.net))}


def _flag(rule: Rule, name: str) -> bool:
    return rule.params.get(name, "").upper() == "TRUE"


def _delays(rule: Rule, stacked: bool, *names: str) -> list[float] | None:
    """按延时定的数值，客户端以 0.1 ps 为单位存。stacked：板子有层压结构。没有的话客户端算不出延时，每个网络都会报错。"""
    try:
        return [num(float(rule.params[name]) * 10) for name in names] if stacked else None
    except (KeyError, ValueError):
        return None


def _tolerance(rule: Rule, stacked: bool) -> tuple[str, float] | None:
    """等长规则允许差多少：(单位, 数值)。"""
    if _flag(rule, "USEDELAYUNITS"):
        return ("ps", found[0]) if (found := _delays(rule, stacked, "DELAYTOLERANCE")) else None
    return ("mil", num(value)) if (value := _value(rule, "TOLERANCE")) is not None else None


def _length(rule: Rule, stacked: bool) -> dict | None:
    """线长的范围。上限为 0 是不限。"""
    if _flag(rule, "USEDELAYUNITS"):
        unit, limits = "ps", _delays(rule, stacked, "MINDELAY", "MAXDELAY")
    else:
        unit, limits = "mil", [_value(rule, "MINLIMIT"), _value(rule, "MAXLIMIT")]
    return None if limits is None or None in limits else {"unit": unit, "netLenMin": num(limits[0]), "netLenMax": num(limits[1])}


def _matched(board: Board, scopes: Scopes, names: list[str], out: RuleSet, notes: Notes, used: list[Rule]) -> None:
    """一组网络之间的长度误差写成等长组。一个网络只能在一个组里，归优先级高的那条。used：差分对里面已经用上的几条，见 _pairs()。

    客户端 4.1.128 的 DRC 不查组里的误差，调等长时能看到。没有指定基准网络，Altium 也是默认拿最长的当基准。
    """
    taken: set[str] = set()
    left, partly = [], []
    for rule in rules_of(board, "MatchedLengths"):
        between = _flag(rule, "CHECKDIFFPAIRVSDIFFPAIR") or _flag(rule, "CHECKOTHERS")
        covered = [n for n in names if scopes(rule.scope1, n)] if scopes(rule.scope1) is False else []
        members = [n for n in covered if n not in taken]
        limit = _tolerance(rule, bool(board.stackup))
        grouped = between and limit and len(members) > 1
        if grouped:
            taken.update(members)
            if not any(kind == "NET_LENGTH_TOLERANCE" for kind, *_ in out.rules):
                out.rules.append(("NET_LENGTH_TOLERANCE", "netLengthTolerance", True, {"unit": "mil", "netLengthTolerance": 1000}))  # 客户端自己的默认值
            name = out.name("NET_LENGTH_TOLERANCE", rule.name)
            out.rules.append(("NET_LENGTH_TOLERANCE", name, False, dict(zip(("unit", "netLengthTolerance"), limit))))
            out.select(("EQ_LEN_GRP", name), "NET_LENGTH_TOLERANCE", name, 4)
            for net in members:
                out.nets.setdefault(net, {})["equalLengthGroupName"] = name
            out.used.add(rule.name)
        if not grouped and not any(rule is r for r in used):
            if covered or not _reaches_nothing(rule, board):
                left.append(rule.name)
        elif between and (not grouped or len(members) < len(covered)) or any(scopes.exact(rule.scope1, n) is None for n in (None, *names)):
            partly.append(rule.name)
    if partly:
        notes.add(PENDING, "这几条等长规则只迁移了一部分，没有迁移的是 xSignal 之间的、整块板子之间的，还有已经在别的等长组里的网络：" + "、".join(partly), len(partly))
    if left:
        notes.add(PENDING, "这几条等长规则没有迁移，它们管的不是网络（例如 xSignal）、网络已经在别的等长组里，或者按延时定却没有层压结构：" + "、".join(left), len(left))


def _reaches_nothing(rule: Rule, board: Board) -> bool:
    """规则只说了网络类、差分对类，这块板子上却没有这样的类：在 Altium 里也不起作用，不用提醒。"""
    known = {c.name.lower() for c in board.classes} | {d.name.lower() for d in board.diff_pairs} | {n.name.lower() for n in board.nets}
    said: list[str] = []
    clear = judge(rule.scope1, lambda name, argument: said.append(argument.lower()) or False if name in ("innet", "innetclass", "indifferentialpair", "indifferentialpairclass") and isinstance(argument, str) else None)
    return clear is False and not known & set(said)


# ---- 铺铜、内电层与焊盘的连接 ----


def _style(rule: Rule, prefix: str, names: tuple[str, str, str]) -> tuple[str, float, float] | None:
    """(连接方式, 间隙, 连线宽度)。新格式按贴片焊盘、通孔焊盘、过孔各写一套，旧格式只有一套。"""
    style, width, gap = names
    text = (rule.params.get(f"{prefix}.{style}") or rule.params.get(style) or "").lower()
    if not text:
        return None
    if text == "relief":
        w, g = _value(rule, f"{prefix}.{width}", width), _value(rule, f"{prefix}.{gap}", gap)
        return ("DIVERGENCE", g, w) if w and g is not None else None
    return ("DIRECT", 0.0, 0.0) if text == "direct" else ("NON_CONNECT", 0.0, 0.0)


# 连接规则 → (参数名, 哪种焊盘用哪个前缀)。铺铜按贴片焊盘、通孔焊盘分开定，内电层只有通孔焊盘
_CONNECTS = {"PolygonConnect": (("CONNECTSTYLE", "RELIEFCONDUCTORWIDTH", "AIRGAPWIDTH"), {SMD: "SMDPAD", TH: "THPAD"}),
             "PlaneConnect": (("PLANECONNECTSTYLE", "RELIEFCONDUCTORWIDTH", "RELIEFAIRGAP"), {TH: "PAD"})}


def _connection(rule: Rule, row: int) -> tuple[str, float, float, int] | None:
    """一条连接规则给一种焊盘定的 (连接方式, 间隙, 连线宽度, 角度)。"""
    params, prefixes = _CONNECTS[rule.kind]
    style, prefix = _style(rule, prefixes[row], params), prefixes[row]
    return style and (*style, 45 if "45" in (rule.params.get(f"{prefix}.POLYGONRELIEFANGLE") or rule.params.get("POLYGONRELIEFANGLE") or "") else 90)


def _connect(board: Board, scopes: Scopes, names: list[str], out: RuleSet, notes: Notes, kind: str, target: str) -> Callable[[str, int], tuple | None]:
    """按网络定的连接规则。同一个网络的两种焊盘可能归两条规则管。返回的函数给出：按写进去的规则，这个网络的这种焊盘怎么连。"""
    pour, (params, prefixes) = kind == "PolygonConnect", _CONNECTS[kind]
    rules = [r for r in rules_of(board, kind) if any(_connection(r, row) for row in prefixes)]
    # 铺铜连接规则的两个范围，一个说焊盘，一个说铺铜，先后不定
    fits = (lambda r, net, row: (scopes(r.scope1, net, row) and scopes(r.scope2, net, COPPER)) or (scopes(r.scope1, net, COPPER) and scopes(r.scope2, net, row))) if pour else (
        lambda r, net, row: scopes(r.scope1, net, row) and scopes(r.scope2, net, row))
    pick = lambda net: tuple(_first([r for r in rules if _connection(r, row)], lambda r: fits(r, net, row)) for row in prefixes)
    default = pick(None)
    if None in default:
        return lambda net, row: None
    chosen = {n: p for n in names if None not in (p := pick(n)) and any(a is not b for a, b in zip(p, default))}

    def build(picked: tuple[Rule, ...]) -> dict:
        pads = []
        for rule, row in zip(picked, prefixes):
            style, gap, width, angle = _connection(rule, row)
            pads.append({"isOpen": True, "content": [{"layerId": 1, "connType": style, "spoSpac": num(gap), "spoWidth": num(width), "spoAng": angle}]})
        if not pour:
            return {"unit": "mil", "mulPad": pads[0]}
        return {"unit": "mil", "sglPad": pads[0], "mulPad": pads[1], "track": {"isOpen": True, "content": [{"layerId": 1, "connType": "DIRECT"}]}}

    written = {}
    for picked in [default, *_distinct(chosen.values())]:
        wanted = "、".join(dict.fromkeys(r.name for r in picked))
        written[tuple(map(id, picked))] = out.name(target, wanted)
        out.rules.append((target, written[tuple(map(id, picked))], picked is default, build(picked)))
        out.used.update(r.name for r in picked)
    _assign(board, out, target, {n: written[tuple(map(id, p))] for n, p in chosen.items()})
    if pour and any((_style(r, "VIA", params) or ("DIRECT",))[0] == "DIVERGENCE" for r in default if "VIA.CONNECTSTYLE" in r.params):
        notes.add(CHANGED, "铺铜与过孔原来用热焊盘连接，嘉立创EDA 里过孔总是直接连，重新灌铜以后不同")
    return lambda net, row: _connection(chosen.get(net, default)[list(prefixes).index(row)], row)


def _own_connections(board: Board, objects: Objects, out: RuleSet, notes: Notes, follow: dict[str, Callable[[str, int], tuple | None]], joined: set[int]) -> None:
    """按器件、焊盘类、布局区域或者某一个铺铜定的连接规则，按网络写不出来，写在一个个焊盘上。

    对每个焊盘和盖着它的每个铺铜，按优先级找真正管它们的那条规则；和按网络写的不一样，才给焊盘单独写。
    用 75 块板子灌好的铜皮核对过：约 7000 个焊盘，判断的与 Altium 灌出来的只有 18 处不同。
    """
    rules = {kind: [r for r in rules_of(board, kind) if any(_connection(r, row) for row in prefixes)] for kind, (_, prefixes) in _CONNECTS.items()}
    pours: dict[int | None, list[tuple[Polygon, list[tuple[float, float]]]]] = defaultdict(list)
    signals = {l.id for l in board.layers if not l.plane}
    for q in board.polygons:
        if q.layer in signals:
            pours[q.net].append((q, flatten(q.outline)))
    both = lambda a, b: False if False in (a, b) else None if None in (a, b) else True
    hit, vague, several = set(), set(), 0

    def governing(kind: str, row: int, p: Pad, q: Polygon | None) -> tuple | None:
        for r in rules[kind]:
            if not _connection(r, row):
                continue
            ways = [both(objects.pad(r.scope1, p), objects.pad(r.scope2, p))] if q is None else [
                both(objects.pad(r.scope1, p), objects.pour(r.scope2, q)), both(objects.pour(r.scope1, q), objects.pad(r.scope2, p))]
            if True in ways:
                hit.add(id(r))
                return _connection(r, row)
            if None in ways:
                vague.add(id(r))
        return None

    for p in board.pads:
        net = board.net_name(p.net)
        if not net or p.graphic or p.buried:
            continue
        row = TH if p.layer == MULTI_LAYER else SMD
        wanted = [(governing("PolygonConnect", row, p, q), follow["PolygonConnect"](net, row)) for q, corners in pours[p.net]
                  if (row == TH or q.layer == p.layer) and _under(p, q.layer, corners)]
        if p.index in joined:
            wanted.append((governing("PlaneConnect", TH, p, None), follow["PlaneConnect"](net, TH)))
        wanted = [(own, rule) for own, rule in wanted if own]
        if all(own == rule for own, rule in wanted):
            continue
        styles = [own for own, _ in wanted]
        several += len(set(styles)) > 1
        out.own[p.index] = max(styles, key=lambda s: (styles.count(s), s[0] == "DIRECT"))
    if out.own:
        notes.add(CHANGED, "Altium 按器件、区域、焊盘类或某一个铺铜定的连接方式，写在了各个焊盘上，以后新放的焊盘不会跟着变", len(out.own))
    if several:
        notes.add(PENDING, "焊盘与几处铜皮的连接方式原来不同，嘉立创EDA 里一个焊盘只能有一种，按多数的写，重新灌铜以后有出入", several)
    for r in (r for kind in rules.values() for r in kind):
        if id(r) in vague:
            notes.add(PENDING, f"{TITLES[r.kind]}规则 {r.name} 没有迁移，判断不了它管哪些焊盘：{_range(r)}")
        elif id(r) in hit:
            out.used.add(r.name)
    idle = [r for kind in rules.values() for r in kind if id(r) not in hit | vague and r.name not in out.used and not _is_all(r)]
    if idle:
        notes.add(CHANGED, "在这块板子上没有管到任何焊盘的铺铜、内电层连接规则，没有迁移", len(idle))


def _is_all(rule: Rule) -> bool:
    return all(s.strip().lower() in ("", "all") for s in (rule.scope1, rule.scope2))


def _under(p: Pad, layer: int, corners: list[tuple[float, float]]) -> bool:
    """焊盘有没有碰到铺铜的外框以内：看中心和四个角。"""
    x, y = p.centre(layer)
    w, h = (v / 2 for v in p.on_side(layer)[1])
    c, s = math.cos(math.radians(p.rotation)), math.sin(math.radians(p.rotation))
    return any(_encloses(corners, x + a * w * c - b * h * s, y + a * w * s + b * h * c) for a, b in ((0, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)))


# ---- 间距 ----


def _table(rule: Rule, outline: Rule | None) -> list[list[float]]:
    """一条间距规则的整张表。两种对象的间距取它自己写的，没有写的用总的间距；到板边、挖槽的取板边规则。

    没有板边规则时，Altium 不管离板边多远：159 块板子里有 33 块，铺铜一直铺到板边。板内的开槽照样按总的间距让开。
    """
    general = _value(rule, "GENERICCLEARANCE", "GAP") or 0.0
    table = [[general] * min(k + 1, len(ROWS) - 1) for k in range(len(ROWS))]
    for row in range(len(ROWS)) if outline is None else ():
        _put(table, row, OUTLINE, 0.0)
    _cells(table, rule.params.get("OBJECTCLEARANCES", ""))
    edge = _value(outline, "GENERICCLEARANCE", "GAP") if outline else None
    if edge is not None:
        for row in range(len(ROWS)):
            for side in (OUTLINE, SLOT):
                _put(table, row, side, edge)
        _cells(table, outline.params.get("OBJECTCLEARANCES", ""))
    return table


class PourGaps:
    """铺铜离禁止布线的图元要多远，mil。

    Altium 把禁止布线的线、圆弧、填充当成普通的图形，铺铜照间距规则让开：159 块板子上灌好的铜皮都是这样，C3 另有一条“对禁止区 0 mil”，就贴着灌。
    客户端的禁止区没有间距，铺铜贴着它灌，所以要把禁止铺铜的范围放大这么多。“铺铜挖空”在两边都没有间距。
    """

    KINDS = {"tracks": "Track", "arcs": "Arc", "fills": "Fill", "regions": "Region"}

    def __init__(self, board: Board) -> None:
        self.board, self.objects = board, Objects(board, Scopes(board))
        self.rules = [r for r in rules_of(board, "Clearance") if _value(r, "GENERICCLEARANCE", "GAP") is not None]
        self.pours = [(q, (min(v.x for v in q.outline), min(v.y for v in q.outline), max(v.x for v in q.outline), max(v.y for v in q.outline)))
                      for q in board.polygons if q.layer is not None and is_copper(q.layer) and not is_plane(q.layer) and q.outline]
        self._between: dict[tuple, float] = {}
        self._copper: dict[int, tuple] = {}

    def __call__(self, kind: str, o) -> float:
        """旁边几个铺铜的间距不同时取大的。灌好的铜皮比规则还近的（原设计的铺铜旧了），按实际的距离，免得铜皮落进禁止区。"""
        from .shapes import copper_shape

        shape = copper_shape(kind, o)
        if shape is None or shape.is_empty:
            return 0.0
        left, low, right, high = shape.bounds
        pours = [p for p in self.pours if p[0].layer == o.layer or not is_copper(o.layer)]
        there = [(self.between(q, kind, o), max(x0 - right, left - x1, y0 - high, low - y1) / UNITS_PER_MIL) for q, (x0, y0, x1, y1) in pours]
        near = [gap for gap, away in there if away < gap]
        if not near:  # 旁边没有铺铜的，按多数的写，同一种封装就不用分成两个
            return Counter(gap for gap, _ in there).most_common(1)[0][0] if there else 0.0
        gap = max(near)
        around = shape.buffer(gap * UNITS_PER_MIL)
        for layer in {q.layer for q, _ in pours}:
            parts, tree = self._poured(layer)
            for k in tree.query(around):
                real = parts[k].distance(shape) / UNITS_PER_MIL
                if real < gap - 0.02:
                    gap = math.floor(real * 10) / 10
        return gap

    def only_own(self, kind: str, o) -> bool:
        """它带着网络，碰得着它的铺铜也都是这个网络的。Altium 的间距只管不同的网络，这样的铺铜不躲它：S2 的 7 块全都盖着铜皮，写成禁止铺铜的话，重灌以后就断开了。"""
        from shapely.geometry import Polygon as Shape

        from .shapes import copper_shape

        shape = copper_shape(kind, o) if o.net is not None else None
        if shape is None or shape.is_empty:
            return False
        near = [q for q, _ in self.pours if q.layer == o.layer and Shape(flatten(q.outline)).buffer(0).distance(shape) <= self.between(q, kind, o) * UNITS_PER_MIL]
        return bool(near) and all(q.net == o.net for q in near)

    def between(self, q: Polygon, kind: str, o) -> float:
        """按规则，这个铺铜离这个图元要多远。"""
        key = q.index, kind, o.layer, o.component, o.net
        if key not in self._between:
            row = TRACK if kind in ("tracks", "arcs") else FILL
            pour, kept = lambda e: self.objects.pour(e, q), lambda e: self.objects.drawn(e, o, row)
            rule = _first(self.rules, lambda r: (pour(r.scope1) and kept(r.scope2)) or (pour(r.scope2) and kept(r.scope1)))
            self._between[key] = _own_gap(rule, "Poly", self.KINDS[kind]) if rule else 0.0
        return self._between[key]

    def _poured(self, layer: int) -> tuple:
        """这一层上灌好的铜皮。"""
        from shapely.strtree import STRtree

        from .shapes import copper_shape

        if layer not in self._copper:
            parts = [shape for r in self.board.regions if r.layer == layer and r.polygon is not None and (shape := copper_shape("regions", r)) is not None and not shape.is_empty]
            self._copper[layer] = parts, STRtree(parts)
        return self._copper[layer]


def _own_gap(rule: Rule, one: str, two: str) -> float:
    """一条间距规则对两种对象定的值，mil。对象分得比客户端细：圆弧和走线、区域和填充，值可以不同（盲测 B27、用例 C4）。"""
    for part in rule.params.get("OBJECTCLEARANCES", "").split(";"):
        objects, _, value = part.partition(":")
        if {o.strip().removeprefix("ClearanceObj_") for o in objects.split("-")} == {one, two} and value.strip().isdigit():
            return int(value) / UNITS_PER_MIL
    return _value(rule, "GENERICCLEARANCE", "GAP") or 0.0


def _spacing(table: list[list[float]]) -> dict:
    return {"unit": "mil", "isForAll": "ALL", "safeSpacing": [{"layerId": 1, "content": [[num(v) for v in row] for row in table], "isOpen": True, "columnNames": []}]}


def _put(table: list[list[float]], a: int, b: int, value: float) -> None:
    high, low = max(a, b), min(a, b)
    if low < len(table[high]):
        table[high][low] = value


def _cells(table: list[list[float]], text: str) -> None:
    """OBJECTCLEARANCES，例如 ClearanceObj_Track-ClearanceObj_Hole:98425，单位是 1/10000 mil。走线和圆弧在客户端是同一行，取大的。"""
    found: dict[tuple[int, int], float] = {}
    for part in filter(None, text.split(";")):
        objects, _, value = part.partition(":")
        sides = [_OBJECTS.get(o.strip().removeprefix("ClearanceObj_"), ()) for o in objects.split("-")]
        if len(sides) == 2 and value.strip().lstrip("-").isdigit():
            for a in sides[0]:
                for b in sides[1]:
                    key = max(a, b), min(a, b)
                    found[key] = max(found.get(key, 0.0), int(value) / UNITS_PER_MIL)
    for (a, b), value in found.items():
        _put(table, a, b, value)


def _clearance(board: Board, scopes: Scopes, objects: Objects, names: list[str], out: RuleSet, notes: Notes) -> None:
    rules = [r for r in rules_of(board, "Clearance") if _value(r, "GENERICCLEARANCE", "GAP") is not None]
    outline = _first(rules_of(board, "BoardOutlineClearance"), lambda r: scopes(r.scope1) and scopes(r.scope2))
    other = {kind: _first(rules_of(board, kind), lambda r: scopes(r.scope1) and scopes(r.scope2)) for kind in ("ComponentClearance", "HoleToHoleClearance")}
    gaps = {kind: _value(r, "GAP") if r else None for kind, r in other.items()}
    if board.rules:  # 两样都没有规则管的写成 0，不查：客户端的默认值会报出原设计没有的违规（S1 的孔间距 1331 条）
        out.rules.append(("OTHER", next((r.name for r in other.values() if r), "器件和孔的间距不限"), True, {
            "unit": "mil", "deviceClearance": num(max(0.0, gaps["ComponentClearance"] or 0.0)), "thru2SmdClearance": 0, "holeClearance": num(max(0.0, gaps["HoleToHoleClearance"] or 0.0))}))
        out.used.update(r.name for r in other.values() if r)
    for kind, used in (*other.items(), ("BoardOutlineClearance", outline)):
        for rule in rules_of(board, kind):
            if rule is not used and not (used and rule.priority > used.priority):
                _skip(notes, rule)
    # 只看对象种类的规则（例如 InPolygon 对 All）改的是表里的几格
    by_kind = lambda expression: [scopes(expression, None, row) for row in range(HOLE)]
    plain = lambda expression: scopes(expression) is True
    typed = {id(r): (by_kind(r.scope1), by_kind(r.scope2)) for r in rules if not (plain(r.scope1) and plain(r.scope2))}
    typed = {k: v for k, v in typed.items() if None not in v[0] + v[1] and True in v[0] and True in v[1]
             and all(scopes(e, n, row) == scopes(e, None, row) for r in rules if id(r) == k for e in (r.scope1, r.scope2) for n in names for row in (TRACK, VIA))}
    default = _first(rules, lambda r: plain(r.scope1) and plain(r.scope2) and id(r) not in typed)
    if not rules:
        return
    if default is None:  # 没有对所有对象都生效的，不写的话客户端用自己的 10 mil（盲测 22 号）
        least = min(_value(r, "GENERICCLEARANCE", "GAP") for r in rules)
        default = Rule("默认间距", "Clearance", True, max(r.priority for r in rules) + 1, "All", "All", params={"GAP": f"{least}mil"})
        rules.append(default)
        notes.add(PENDING, f"原设计没有对所有对象都生效的间距规则，别的规则没有管到的，按各条里最小的 {num(least)} mil 写")

    def build(rule: Rule) -> dict:
        table = _table(rule, outline)
        for special in reversed(rules[: next(k for k, r in enumerate(rules) if r is rule)]):  # 优先级比它高的
            if id(special) in typed:
                own, (first, second) = _table(special, outline), typed[id(special)]
                for a in range(HOLE):
                    for b in range(HOLE):
                        if first[a] and second[b] and OUTLINE not in (a, b) and SLOT not in (a, b):
                            _put(table, a, b, own[max(a, b)][min(a, b)])
        return _spacing(table)

    netwise = [r for r in rules if id(r) not in typed]
    fits = lambda r, a, b: (scopes(r.scope1, a) and scopes(r.scope2, b)) or (scopes(r.scope1, b) and scopes(r.scope2, a))
    alone = {n: _first(netwise, lambda r: fits(r, n, None)) or default for n in names}  # 对一个没有特别规定的网络
    written: dict[int, str] = {}

    def use(rule: Rule) -> str:
        if id(rule) not in written:
            written[id(rule)] = out.name("SAFE", rule.name)
            out.rules.append(("SAFE", written[id(rule)], rule is default, build(rule)))
            out.used.add(rule.name)
        return written[id(rule)]

    use(default)
    _assign(board, out, "SAFE", {n: use(r) for n, r in alone.items() if r is not default})
    done = [default, *alone.values()]
    # 指名铺铜的规则（InNamedPolygon）。客户端能给一个网络的铺铜单独定间距，但不能再分是哪一个，而且总是取大的。
    # 所以各个铺铜不一样时按最宽的来：铜离得远一点是安全的，近了可能短路
    poured, gap = [], lambda rule: build(rule)["safeSpacing"][0]["content"][COPPER][TRACK]
    for n in (n for n in names if scopes.pours[n.lower()]):
        each = lambda k: _first(netwise, lambda r: (scopes(r.scope1, n, COPPER, pour=k) and scopes(r.scope2, None, TRACK)) or (scopes(r.scope2, n, COPPER, pour=k) and scopes(r.scope1, None, TRACK)))
        own = [each(k) or alone[n] for k in range(len(scopes.pours[n.lower()]))]
        widest = max(own, key=gap)
        if gap(widest) > gap(alone[n]):
            out.select_copper(n, use(widest))
            poured.append(widest)
        if len({gap(r) for r in own}) > 1:
            notes.add(PENDING, f"网络 {n} 的几个铺铜原来的间距不同，嘉立创EDA 里只能一起定，重新灌铜时都按最宽的 {num(gap(widest))} mil")
    # 客户端对两个网络取两条规则里大的那个。Altium 不是这样定的，就一对一对地指定；能按网络类合起来的合起来
    kinds: dict[tuple, list[tuple[str, str, int]]] = defaultdict(list)  # 在各条规则里情形都相同的网络 → [(选择器种类, 名称, 有几个网络)]
    situation = lambda n: tuple((scopes(r.scope1, n), scopes(r.scope2, n)) for r in netwise)
    classed: dict[str, str] = {}
    for name, nets in _members(board).items():
        # 名称里有小写字母的不能靠网络类：客户端把类里的网络名变成大写，对不上板上的，规则就不起作用
        if nets and len({situation(n) for n in nets}) == 1 and all(n == n.upper() for n in nets):
            kinds[situation(nets[0])].append(("NET_CLASS", name, len(nets)))
            classed.update(dict.fromkeys(nets, name))
    for n in names:
        if n not in classed:
            kinds[situation(n)].append(("NET", n, 1))
    example = {k: next(n for n in names if situation(n) == k) for k in kinds}
    tables = {}
    table = lambda rule: tables.setdefault(id(rule), build(rule)["safeSpacing"][0]["content"])
    larger = lambda a, b: a if a is b else [[max(x, y) for x, y in zip(p, q)] for p, q in zip(a, b)]
    order, too_many = list(kinds), []
    # 又看网络、又看对象种类的规则（InNet('GND') And IsVia）：改的是这一对网络的表里的几格
    mixed = [r for r in netwise if re.search(KIND_WORDS, f"{r.scope1} {r.scope2}", re.IGNORECASE)]
    cell = lambda r, a, i, b, j: bool((scopes(r.scope1, a, i) and scopes(r.scope2, b, j)) or (scopes(r.scope1, b, j) and scopes(r.scope2, a, i)))
    own_rows = [k for k in range(HOLE) if k not in (OUTLINE, SLOT)]  # 板边、挖槽另有规则
    blended: dict[tuple, str] = {}
    loose, merged = {}, {}  # 只对其中一边的过孔（等）放宽的规则；写进了某一对网络的表里的规则。都是 id → 规则
    for i, one in enumerate(order):
        for two in order[i:]:
            a, b = example[one], example[two]
            rule = _first(netwise, lambda r: fits(r, a, b)) or default
            found, parts = table(rule), []
            for special in reversed([r for r in mixed if r.priority < rule.priority]):
                cells = [(x, y, cell(special, a, x, b, y), cell(special, a, y, b, x)) for x in own_rows for y in own_rows if y <= x]
                cells = [c for c in cells if c[2] or c[3]]
                if not cells:
                    continue
                own, found = _table(special, None), [list(row) for row in found]
                parts.insert(0, special)
                for x, y, one_way, other_way in cells:
                    if y >= len(found[x]) or one_way != other_way and COPPER in (x, y) and own[x][y] < found[x][y]:
                        continue  # 分不出是谁的铺铜、谁的过孔时不放宽，不然重灌以后铜会靠得太近
                    if one_way != other_way and own[x][y] < found[x][y]:
                        loose[id(special)] = special
                    found[x][y] = num(own[x][y])
            if found == larger(table(alone[a]), table(alone[b])):
                continue
            pairs = [(u, v) for k, u in enumerate(kinds[one]) for v in (kinds[two][k:] if one is two else kinds[two]) if u is not v or u[2] > 1]
            if len(pairs) + sum(isinstance(k[0], tuple) for k in out.selectors) > MAX_PAIRS:
                too_many.append(rule.name)
                continue
            done.append(rule)
            if parts:
                key = id(rule), *map(id, parts)
                if key not in blended:
                    blended[key] = out.name("SAFE", "、".join(r.name for r in (*parts, rule)))
                    out.rules.append(("SAFE", blended[key], False, _spacing(found)))
                    out.used.update(r.name for r in parts)
                    merged.update((id(r), r) for r in parts)
            for u, v in pairs:
                out.select((u[:2], v[:2]), "SAFE", blended[key] if parts else use(rule), 3)
    for rule in loose.values():
        notes.add(PENDING, f"间距规则 {rule.name} 原来只对一边的对象放宽：{_range(rule)}。嘉立创EDA 分不出是哪一边，两边的都按放宽的查")
    if too_many:
        notes.add(PENDING, "有的间距规则要一对网络一对网络地指定，对数太多，没有迁移：" + "、".join(dict.fromkeys(too_many))[:200], len(dict.fromkeys(too_many)))
    out.used.update(r.name for r in rules if id(r) in typed)
    # 约束区域在客户端里总是优先，所以只写本来就排在按网络定的规则前面的
    first = min(r.priority for r in done)
    placed = [r for r in netwise if r.priority < first and _in_rooms(objects, out, notes, r, "SAFE", use)]
    beaten = [r.name for r in merged.values() if any(r.priority < p.priority for p in placed)]
    if beaten:
        notes.add(PENDING, f"间距规则 {'、'.join(beaten)} 在约束区域里不起作用：嘉立创EDA 里区域的规则总是优先", len(beaten))
    for rule in merged.values():
        if any(scopes(e, n, row, True) is None for e in (rule.scope1, rule.scope2) for n in (None, *names) for row in range(HOLE)):
            _partly(notes, rule)
    _leftover(notes, scopes, names, [r for r in netwise if r.name not in too_many and id(r) not in merged and not any(r is p for p in (*poured, *placed))], done)
    for rule in _distinct(poured):  # 说的是哪个铺铜，上面已经分清了；还有别的说不准的才提示
        if any(scopes(e, n, COPPER, True, k) is None for e in (rule.scope1, rule.scope2) for n in names for k in range(len(scopes.pours[n.lower()]))):
            _partly(notes, rule)
    _leftover(notes, scopes, names, [r for r in rules if id(r) in typed], rules, tuple(range(HOLE)))


def _plane_clearance(board: Board, scopes: Scopes, names: list[str], out: RuleSet, notes: Notes) -> None:
    """过孔、通孔焊盘穿过不相连的内电层时让开多少，两边都是从孔边算起。

    客户端的间距表里铺铜和内电层是同一行，Altium 分开定。所以另写一条间距规则，让每个网络在内电层上用它。
    """
    rules = [r for r in rules_of(board, "PlaneClearance") if _value(r, "CLEARANCE") is not None]
    default = _first(rules, lambda r: scopes(r.scope1))
    if default is None or not any(l.plane for l in board.layers):
        return
    chosen = {n: _first(rules, lambda r: scopes(r.scope1, n)) or default for n in names}
    written = {}
    for rule in _distinct([default, *chosen.values()]):
        gap = num(_value(rule, "CLEARANCE"))
        written[id(rule)] = out.name("SAFE", rule.name)
        out.rules.append(("SAFE", written[id(rule)], False, {"unit": "mil", "isForAll": "ALL", "safeSpacing": [
            {"layerId": 1, "content": [[gap] * min(k + 1, len(ROWS) - 1) for k in range(len(ROWS))], "isOpen": True, "columnNames": []}]}))
        out.used.add(rule.name)
    for n, rule in chosen.items():
        out.select_copper(n, written[id(rule)], plane=True)
    if len(written) == 1:  # 成对指定的比单个网络的优先，不跟着写的话，内电层上就按成对的间距让开
        out.inner.update((target, *written.values()) for target in out.selectors if isinstance(target[0], tuple))
    _leftover(notes, scopes, names, rules, [default, *chosen.values()], (TH, VIA))
