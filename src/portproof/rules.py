"""设计规则、网络类、差分对：从 Altium 的写法翻译成嘉立创EDA 的。

两边的规则选法不同。Altium 是一张有优先级的表，每条规则带一个作用范围的表达式，对每个对象取第一条匹配的。嘉立创EDA 每一类规则
有一条默认的，再给个别网络、网络类、差分对、一对网络另外指定一条。所以这里不逐条翻译，而是对每个网络按 Altium 的办法找出
实际起作用的是哪条，不是默认那条的，再给这个网络指定。

按网络说不清的：只在布局区域里生效的写成约束区域；按器件、焊盘类、某个铺铜定的连接方式写在各个焊盘上；只管一个网络的过孔的，
写进这一对网络的间距表。还剩下的（某个器件的间距、某一层的规则）嘉立创EDA 表示不了，写进转换说明。
"""

from __future__ import annotations

import fnmatch
import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace

from .eprj3 import num
from .ir import BOTTOM_LAYER, MULTI_LAYER, TOP_LAYER, UNITS_PER_MIL, Board, Pad, Polygon, Rule, default_layer_name, flatten
from .notes import CHANGED, PENDING, Notes
from .scope import RuleError, rule_length, rules_of

# 间距表的行，顺序是客户端的（接口 getCurrentRuleConfiguration 给出的名称）。列是前 12 个
ROWS = ("Track", "SMD Pad", "TH Pad", "SMD Test Point", "TH Test Point", "Via", "Fill Region/Teardrop", "Copper/Plane Zone", "Slot Region", "Line", "Text/Image", "Board Outline", "Hole")
TRACK, SMD, TH, SMD_TEST, TH_TEST, VIA, FILL, COPPER, SLOT, LINE, TEXT, OUTLINE, HOLE = range(13)
# Altium 间距表里的对象是哪几行
_OBJECTS = {"Track": (TRACK, LINE), "Arc": (TRACK, LINE), "SMDPad": (SMD, SMD_TEST), "THPad": (TH, TH_TEST), "Via": (VIA,), "Fill": (FILL,), "Region": (FILL,), "Poly": (COPPER,),
            "Text": (TEXT,), "Hole": (HOLE,), "OutlineEdge": (OUTLINE, SLOT)}
# 只看对象种类就能判断的条件，对哪几行成立
_KINDS = {"istrack": (TRACK, LINE), "isarc": (), "ispad": (SMD, TH, SMD_TEST, TH_TEST), "isthrupin": (TH, TH_TEST), "issmtpin": (SMD, SMD_TEST), "isvia": (VIA,), "isfill": (FILL,),
          "isregion": (FILL,), "ispoly": (COPPER,), "ispolygon": (COPPER,), "inpoly": (COPPER,), "inpolygon": (COPPER,), "istext": (TEXT,)}
_KIND_WORDS = r"\b(?:" + "|".join(_KINDS) + r"|objectkind)\b"
_SPANS = {"isthruvia": "thru", "isblindvia": "blind", "isburiedvia": "buried", "ismicrovia": "micro"}
_OBJECT_KINDS = {"track": (TRACK, LINE), "pad": (SMD, TH, SMD_TEST, TH_TEST), "via": (VIA,), "fill": (FILL,), "region": (FILL,), "poly": (COPPER,), "text": (TEXT,), "component": ()}
# 只有个别对象才符合的条件。判断一条规则对一般的对象成不成立时当作不符合：“某网络，但某个器件除外”就等于“某网络”，例外的部分写进转换说明
_RARE = {"incomponent", "incomponentclass", "hasfootprint", "withinroom", "touchesroom", "inpadclass", "inviaclass", "iscomponentvia", "isstitchingvia", "innamedpolygon", "isnamedpolygon",
         "inpolygonclass", "iskeepout", "isnettiecomponent", "inanycomponent", "inxsignal", "inxsignalclass", "inregion", "istestpoint"}
_POURS = {"innamedpolygon", "isnamedpolygon", "inpolygonclass"}
_NAMED = r"\b(?:" + "|".join(_POURS) + r")\b"
_LAYERS = {"onlayer", "existsonlayer", "ontoplayer", "onbottomlayer", "onmid", "onouterlayer", "oncopper", "onsignal"}
_LAYERED = r"\b(?:" + "|".join(_LAYERS) + r")\b"
MAX_PAIRS = 3000  # 一对一对指定间距的网络，最多写这么多对

TITLES = {"Clearance": "间距", "Width": "线宽", "RoutingVias": "过孔", "DiffPairsRouting": "差分对", "PolygonConnect": "铺铜连接", "PlaneConnect": "内电层连接",
          "HoleToHoleClearance": "孔到孔间距", "ComponentClearance": "器件间距", "BoardOutlineClearance": "板边间距", "PlaneClearance": "内电层间距"}
_ELSEWHERE = {"SolderMaskExpansion", "PasteMaskExpansion", "ShortCircuit", "UnRoutedNet"}  # 在别处用掉了，或者客户端本来就检查


# ---- 作用范围：对一个网络、一种对象成不成立，说不准时是 None ----

_TOKEN = re.compile(r"""\s*(?:
    (?:As(?P<unit>MM|Mils)\s*\(\s*(?P<measure>[A-Za-z_]\w*)\s*\)|(?P<key>[A-Za-z_]\w*))\s*(?P<test><>|<=|>=|=|<|>)\s*(?:'(?P<value>[^']*)'|(?P<number>-?[\d.]+)(?![\w.]))
    |(?P<open>\()|(?P<close>\))|(?P<or>\|\||\bOR\b)|(?P<and>&&|\bAND\b)|(?P<minus>-)|(?P<not>\bNOT\b|!)|(?P<name>[A-Za-z_]\w*)(?:\s*\(\s*'(?P<text>[^']*)'\s*\))?)""", re.IGNORECASE | re.VERBOSE)


@dataclass(frozen=True)
class Compare:
    """比较，例如 ObjectKind = 'Pad'、AsMM(HoleSize) > 3。"""

    test: str
    value: str | float  # 数字的单位见 unit；没有写单位的，单位跟着 Altium 当时的设置走，无从知道
    unit: float | None = None  # 1 是多少内部单位

    def __call__(self, own) -> bool | None:
        """own：文字；或者长度，内部单位。"""
        if isinstance(self.value, str) != isinstance(own, str) or (self.unit is None and not isinstance(own, str)):
            return None
        a, b = (own.lower(), self.value.lower()) if isinstance(own, str) else (own / self.unit, self.value)
        return {"=": a == b, "<>": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[self.test]


def judge(expression: str, condition: Callable[[str, str | Compare | None], bool | None]) -> bool | None:
    """求表达式的值。condition 给出单个条件成不成立，不认识的返回 None；写法看不懂时整个算 None。NOT 高于 AND 高于 OR。"""
    text, tokens, position = expression.strip() or "All", [], 0
    while text[position:].strip():
        match = _TOKEN.match(text, position)
        if not match:
            return None
        if match["test"]:
            unit = {"mm": UNITS_PER_MIL / 0.0254, "mils": UNITS_PER_MIL}[match["unit"].lower()] if match["unit"] else None
            tokens.append(("name", match["measure"] or match["key"], Compare(match["test"], match["value"] if match["value"] is not None else float(match["number"]), unit)))
        else:
            tokens.append((match.lastgroup if match.lastgroup != "text" else "name", match["name"], match["text"]))
        position = match.end()
    at = 0

    def peek(kind: str) -> bool:
        return at < len(tokens) and tokens[at][0] == kind

    def either() -> bool | None:
        nonlocal at
        values = [both()]
        while peek("or"):
            at += 1
            values.append(both())
        return True if True in values else None if None in values else False

    def both() -> bool | None:
        nonlocal at
        values = [single()]
        while peek("and") or peek("minus"):  # All - InNamedPolygon('X')：除了 X 以外的
            without = peek("minus")
            at += 1
            value = single()
            values.append(value if not without or value is None else not value)
        return False if False in values else None if None in values else True

    def single() -> bool | None:
        nonlocal at
        if peek("not"):
            at += 1
            value = single()
            return None if value is None else not value
        if peek("open"):
            at += 1
            value = either()
            if not peek("close"):
                raise SyntaxError
            at += 1
            return value
        if not peek("name"):
            raise SyntaxError
        _, name, argument = tokens[at]
        at += 1
        return condition(name.lower(), argument)

    try:
        value = either()
    except SyntaxError:
        return None
    return value if at == len(tokens) else None


class Scopes:
    """判断规则对哪些网络、哪种对象生效。直接调用是对一般的对象来说，见 _RARE；exact 是严格地说，有例外的算说不准。"""

    def __init__(self, board: Board) -> None:
        self.board = board
        self.classes: dict[str, set[str]] = defaultdict(set)  # 网络 → 所属网络类，都是小写
        self.pairs: dict[str, set[str]] = defaultdict(set)  # 网络 → 所属差分对
        self.pair_classes: dict[str, set[str]] = defaultdict(set)
        members = {c.name.lower(): {m.lower() for m in c.members} for c in board.classes if c.kind == "differential_pair"}
        for c in board.classes_of("net", builtin=True):
            for net in c.members:
                self.classes[net.lower()].add(c.name.lower())
        for d in board.diff_pairs:
            for net in (d.positive, d.negative):
                if name := board.net_name(net):
                    self.pairs[name.lower()].add(d.name.lower())
                    self.pair_classes[name.lower()] |= {k for k, m in members.items() if d.name.lower() in m}
        groups = {c.name.lower(): {m.lower() for m in c.members} for c in board.classes if c.kind == "polygon"}
        self.pours: dict[str, list[tuple[str, set[str]]]] = defaultdict(list)  # 网络 → 它在信号层上的各个铺铜：(名称, 所属铺铜类)
        signals = {l.id for l in board.layers if not l.plane}
        for q in board.polygons:
            if q.layer in signals and (name := board.net_name(q.net)):
                self.pours[name.lower()].append((q.name.lower(), {"all polygons"} | {k for k, m in groups.items() if q.name.lower() in m}))
        self.signals = [(l.id, l.name.lower()) for l in board.layers if not l.plane]
        self.span = "thru"  # 说到过孔时，是通孔、盲孔还是埋孔
        self.whole = _plain(board.layers[0].name + board.layers[-1].name) if board.layers else ""
        self._known: dict[tuple, bool | None] = {}

    def __call__(self, expression: str, net: str | None = None, row: int | None = None, strict: bool = False, pour: int | None = None) -> bool | None:
        """net 为 None：一个没有任何特别规定的网络。row 为 None：不管是哪种对象。pour：说的是这个网络的第几个铺铜，None 是全部。

        按层生效的，每个信号层都成立才算成立：两层板上“在顶层或在底层”就是全部。只管其中几层的说不准。
        """
        key = expression, net and net.lower(), row, strict, pour, self.span
        if key not in self._known and pour is None and row == COPPER and net and self.pours[key[1]] and re.search(_NAMED, expression, re.IGNORECASE):
            # 指名某几个铺铜的，这个网络的铺铜全都符合，才算对这个网络生效
            found = {self(expression, net, row, strict, k) for k in range(len(self.pours[key[1]]))}
            self._known[key] = found.pop() if len(found) == 1 else None if strict else False
        if key not in self._known:
            def on(layer: tuple[int, str]) -> bool | None:
                return judge(expression, lambda name, argument: self._pour(name, argument, key[1], pour) if name in _POURS and row == COPPER and argument
                             else self._layer(name, argument, layer) if name in _LAYERS
                             else (None if strict else False) if name in _RARE and not (name == "inpadclass" and argument and argument.lower() == "all pads") else self._condition(name, argument, key[1], row))
            found = {on(layer) for layer in (self.signals if re.search(_LAYERED, expression, re.IGNORECASE) else self.signals[:1] or [(0, "")])}
            self._known[key] = found.pop() if len(found) == 1 else None
        return self._known[key]

    def _layer(self, name: str, argument: str | None, layer: tuple[int, str]) -> bool | None:
        index, title = layer
        if name in ("onlayer", "existsonlayer"):
            return None if argument is None else _plain(argument) in (_plain(title), _plain(default_layer_name(index)))
        return {"ontoplayer": index == TOP_LAYER, "onbottomlayer": index == BOTTOM_LAYER, "onmid": index not in (TOP_LAYER, BOTTOM_LAYER), "onouterlayer": index in (TOP_LAYER, BOTTOM_LAYER),
                "oncopper": True, "onsignal": True}.get(name)

    def _pour(self, name: str, argument: str, net: str | None, pour: int | None) -> bool:
        """指名某个铺铜的条件，对这个网络的第几个铺铜成不成立。"""
        if name == "inpolygonclass" and argument.lower() == "all polygons":
            return True
        if pour is None:
            return False
        own, classes = self.pours[net][pour]
        return _like(argument, classes if name == "inpolygonclass" else {own})

    def exact(self, expression: str, net: str | None = None, row: int | None = None) -> bool | None:
        return self(expression, net, row, True)

    def _condition(self, name: str, argument: str | Compare | None, net: str | None, row: int | None) -> bool | None:
        if name in ("all", "any"):
            return True
        if isinstance(argument, Compare):
            rows = _OBJECT_KINDS.get(str(argument.value).lower()) if name == "objectkind" and argument.test in ("=", "<>") else None
            return None if rows is None or row is None else (row in rows) == (argument.test == "=")
        if name in _KINDS and argument is None:
            return None if row is None else row in _KINDS[name]
        if name == "onmultilayer" and argument is None:
            return None if row is None else row in (TH, TH_TEST, VIA)
        if name in _SPANS or name == "indrilllayerpair" and argument:
            return None if row is None else row == VIA and (_SPANS[name] == self.span if name in _SPANS else self.span == "thru" and _plain(argument) == self.whole)
        if name == "inpadclass" and argument:  # 只有 All Pads 会走到这里
            return None if row is None else row in _KINDS["ispad"]
        groups = {"innet": {net} if net else set(), "innetclass": self.classes[net] | {"all nets"} if net else {"all nets"}, "indifferentialpair": self.pairs[net] if net else set(),
                  "indifferentialpairclass": self.pair_classes[net] | ({"all differential pairs"} if self.pairs[net] else set()) if net else set()}
        if name not in groups or argument is None:
            return None
        return _like(argument, groups[name])


class Objects:
    """判断规则对板子上一个具体的焊盘、铺铜成不成立，说不准时是 None。

    只管某个器件、某个区域的规则，对一个网络说不准（Scopes），对一个具体的焊盘就都说得准。
    """

    def __init__(self, board: Board, scopes: Scopes) -> None:
        self.board, self.scopes = board, scopes
        self.classes: dict[str, dict[str, set[str]]] = {"component": defaultdict(set), "pad": defaultdict(set), "polygon": defaultdict(set)}  # 种类 → 名称 → 所属的类，都是小写
        for c in board.classes:
            for m in c.members if c.kind in self.classes else ():
                self.classes[c.kind][m.lower()].add(c.name.lower())
        self.rooms = {r.name.lower(): _room(r) for r in board.rules if r.kind == "RoomDefinition"}
        self.names = {r.name.lower(): r.name for r in board.rules if r.kind == "RoomDefinition"}
        self._known: dict[tuple, bool | None] = {}

    def pad(self, expression: str, p: Pad) -> bool | None:
        key = expression, "pad", p.index
        if key not in self._known:
            self._known[key] = judge(expression, lambda name, argument: self._of_pad(p, name, argument))
        return self._known[key]

    def pour(self, expression: str, q: Polygon) -> bool | None:
        key = expression, "pour", q.index
        if key not in self._known:
            self._known[key] = judge(expression, lambda name, argument: self._of_pour(q, name, argument))
        return self._known[key]

    def _of_pad(self, p: Pad, name: str, argument: str | Compare | None) -> bool | None:
        through, row = p.layer == MULTI_LAYER, TH if p.layer == MULTI_LAYER else SMD
        comp = self.board.components[p.component] if p.component is not None else None
        own = f"{comp.designator if comp else 'Free'}-{p.name}"
        if isinstance(argument, Compare):
            same = p.size_top if p.stack_mode == 0 or not through else (None, None)  # 各层大小不同的，说不准
            sizes = {"padxsize_alllayers": same[0], "padysize_alllayers": same[1], "holesize": p.hole, "name": own}
            return argument(sizes[name]) if sizes.get(name) is not None else self.scopes._condition(name, argument, None, row)
        if name in _LAYERS:
            if through:
                return {"existsonlayer": True, "oncopper": True, "onouterlayer": None, "onsignal": None}.get(name, False)
            return self.scopes._layer(name, argument, self._layer(p.layer))
        if name == "onmultilayer" and argument is None:
            return through
        if name == "inanycomponent" and argument is None:
            return comp is not None
        if name == "withinroom" and argument:
            return self._inside([(p.x, p.y)], argument)
        groups = {"incomponent": {comp.designator.lower()} if comp else set(), "hasfootprint": {comp.footprint.lower()} if comp else set(),
                  "incomponentclass": self.classes["component"][comp.designator.lower()] | {"all components"} if comp else set(), "inpadclass": self.classes["pad"][own.lower()] | {"all pads"}}
        if name in groups:
            return None if argument is None else _like(argument, groups[name])
        return False if name in _POURS or name == "iskeepout" else self._by_net(name, argument, p.net, row)

    def _of_pour(self, q: Polygon, name: str, argument: str | Compare | None) -> bool | None:
        if isinstance(argument, Compare):
            if name.startswith(("pad", "via", "hole", "component", "footprint")):
                return False  # 说的是焊盘、过孔、器件
            return argument(q.name) if name == "name" else self.scopes._condition(name, argument, None, COPPER)
        if name in _LAYERS:
            return self.scopes._layer(name, argument, self._layer(q.layer))
        if name in _POURS:
            return None if argument is None else _like(argument, self.classes["polygon"][q.name.lower()] | {"all polygons"} if name == "inpolygonclass" else {q.name.lower()})
        if name == "withinroom" and argument:
            return self._inside([(v.x, v.y) for v in q.outline], argument)
        if name in ("touchesroom", "inregion"):
            return None
        return False if name in _RARE or name == "onmultilayer" else self._by_net(name, argument, q.net, COPPER)

    def _by_net(self, name: str, argument: str | None, net: int | None, row: int) -> bool | None:
        own = self.board.net_name(net)
        return self.scopes._condition(name, argument, own and own.lower(), row)

    def _layer(self, layer: int | None) -> tuple[int, str]:
        return layer or 0, next((l.name.lower() for l in self.board.layers if l.id == layer), "")

    def _inside(self, points: list[tuple[int, int]], room: str) -> bool | None:
        """这些点是不是都在布局区域里。区域虽然标着顶层或底层，WithinRoom 却不分正反面：C3 底面的焊盘在标着顶层的区域里，灌出来的铜皮也是直连。"""
        corners = self.rooms.get(room.lower(), [])
        return None if corners is None else bool(corners) and all(_encloses(corners, *point) for point in points)


def _encloses(corners: list[tuple[float, float]], x: float, y: float) -> bool:
    within = False
    for (x0, y0), (x1, y1) in zip(corners, corners[1:] + corners[:1]):
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            within = not within
    return within


def _room(rule: Rule) -> list[tuple[int, int]] | None:
    """布局区域的各个角，内部单位。带圆弧边的、读不懂的是 None。"""
    corners, k = [], 0
    try:
        while f"VX{k}" in rule.params:
            if rule.params.get(f"KIND{k}", "0") != "0":
                return None
            corners.append((rule_length(rule, f"VX{k}"), rule_length(rule, f"VY{k}")))
            k += 1
    except RuleError:
        return None
    if corners and corners[0] == corners[-1]:
        corners.pop()
    return corners if len(corners) > 2 else None


def _plain(name: str) -> str:
    """层名，不分大小写、空格和连字符：Mid-Layer 1、Mid Layer 1 是同一层。"""
    return re.sub(r"[\s_-]+", "", name.lower())


def _like(pattern: str, names: set[str]) -> bool:
    """名称（已是小写）里有没有符合的。Altium 允许用 * 和 ?。"""
    pattern = pattern.lower()
    return any(fnmatch.fnmatchcase(n, pattern.replace("[", "[[]")) for n in names) if "*" in pattern or "?" in pattern else pattern in names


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
    spans: dict[str, str] = field(default_factory=dict)  # 盲孔（blind）、埋孔（buried）→ 过孔大小用哪条规则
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
    for kind, target, build in (("Width", "TRACK", _width), ("RoutingVias", "RADIUS", _via)):
        _per_net(board, scopes, objects, names, out, notes, kind, target, lambda rule, build=build: build(rule, copper))
    _own_connections(board, objects, out, notes, {
        "PolygonConnect": _connect(board, scopes, names, out, notes, "PolygonConnect", "COPPER"), "PlaneConnect": _connect(board, scopes, names, out, notes, "PlaneConnect", "PLANE")}, set(joined))
    _pairs(board, scopes, out, notes, copper)
    rest = [r for r in board.rules if r.enabled and r.kind not in TITLES and r.kind not in _ELSEWHERE]
    if rest:
        notes.add(PENDING, "嘉立创EDA 没有对应的设计规则（布线拓扑、扇出、测试点等），没有迁移", len(rest))
    return out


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


def _per_net(board: Board, scopes: Scopes, objects: Objects, names: list[str], out: RuleSet, notes: Notes, kind: str, target: str, build: Callable[[Rule], dict | None]) -> None:
    """只看网络的规则（线宽、过孔）。"""
    row = VIA if kind == "RoutingVias" else None
    rules = [r for r in rules_of(board, kind) if build(r) is not None]
    default = _first(rules, lambda r: scopes(r.scope1, None, row))
    if default is None:
        for rule in rules:
            _skip(notes, rule)
        return
    chosen = {n: r for n in names if (r := _first(rules, lambda r: scopes(r.scope1, n, row))) is not default and r is not None}
    written: dict[int, str] = {}

    def use(rule: Rule) -> str:
        if id(rule) not in written:
            written[id(rule)] = out.name(target, rule.name)
            out.rules.append((target, written[id(rule)], rule is default, build(rule)))
            out.used.add(rule.name)
        return written[id(rule)]

    use(default)
    _assign(board, out, target, {n: use(r) for n, r in chosen.items()})
    spans = {"blind" if TOP_LAYER in v.layers or BOTTOM_LAYER in v.layers else "buried" for v in board.vias if v.layers} if row == VIA else ()
    for scopes.span in sorted(spans):  # 盲孔、埋孔的大小单独指定
        if rule := _first(rules, lambda r: scopes(r.scope1, None, row)):
            out.spans[scopes.span] = use(rule)
    scopes.span = "thru"
    first = min(r.priority for r in (default, *chosen.values()))
    placed = [r for r in rules if r.priority < first and _in_rooms(objects, out, notes, r, target, use)]
    _leftover(notes, scopes, names, [r for r in rules if not any(r is p for p in placed)], [default, *chosen.values()], (row,))


def _leftover(notes: Notes, scopes: Scopes, names: list[str], rules: list[Rule], used: list[Rule], rows: tuple[int | None, ...] = (None,)) -> None:
    """作用范围没有完全照搬的规则，要告诉用户。没有用上、又不是因为被前面的规则盖住的，是没有迁移；用上了的，是只迁移了一部分。"""
    for rule in rules:
        vague = [(e, n, row) for e in (rule.scope1, rule.scope2) for n in (None, *names) for row in rows if scopes.exact(e, n, row) is None]
        if not vague:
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
    # 长度误差在 Altium 里归等长规则管，这里放到最宽，免得报出原设计没有的违规
    return {"unit": "mil", "stroWidth": {"isOpen": not _same_on_all_layers(widths), "content": widths}, "spacing": {"isOpen": not _same_on_all_layers(gaps), "content": gaps},
            "toleranceUnit": "mil", "differPairLenTolerMax": 1000}


def _pairs(board: Board, scopes: Scopes, out: RuleSet, notes: Notes, copper: list[tuple[int, int]]) -> None:
    rules = [r for r in rules_of(board, "DiffPairsRouting") if _pair_rule(r, copper) is not None]
    if not rules:
        return
    whole = {d.name: (board.net_name(d.positive), board.net_name(d.negative)) for d in board.diff_pairs}
    whole = {name: nets for name, nets in whole.items() if all(nets)}
    default = _first(rules, lambda r: scopes(r.scope1)) or replace(rules[-1], name="默认差分对")
    free = default not in rules  # 只给个别差分对定过规则，别的在 Altium 里不受限制：默认的照最后一条的常用值写，上下限放开（盲测 29 号）
    chosen = {name: _first(rules, lambda r: scopes(r.scope1, nets[0]) and scopes(r.scope1, nets[1])) or default for name, nets in whole.items()}
    written = {}
    for rule in [default, *_distinct(r for r in chosen.values() if r is not default)]:
        written[id(rule)], content = out.name("DIFFER_ENTAIL", rule.name), _pair_rule(rule, copper)
        if free and rule is default:
            for c in content["stroWidth"]["content"]:
                c.update(stroMin=0.1, stroMax=1000)
            for c in content["spacing"]["content"]:
                c.update(spacMin=0.1)
        out.rules.append(("DIFFER_ENTAIL", written[id(rule)], rule is default, content))
        out.used.add(rule.name)
    for name in whole:
        out.selectors.setdefault(("DIFF_PAIR", name), {})
        out.order[("DIFF_PAIR", name)] = 4
        if chosen[name] is not default:
            out.select(("DIFF_PAIR", name), "DIFFER_ENTAIL", written[id(chosen[name])], 4)
    _leftover(notes, scopes, [n for nets in whole.values() for n in nets], rules, [default, *chosen.values()])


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
    """一条间距规则的整张表。两种对象的间距取它自己写的，没有写的用总的间距；到板边、挖槽的取板边规则。"""
    general = _value(rule, "GENERICCLEARANCE", "GAP") or 0.0
    table = [[general] * min(k + 1, len(ROWS) - 1) for k in range(len(ROWS))]
    _cells(table, rule.params.get("OBJECTCLEARANCES", ""))
    edge = _value(outline, "GENERICCLEARANCE", "GAP") if outline else None
    if edge is not None:
        for row in range(len(ROWS)):
            for side in (OUTLINE, SLOT):
                _put(table, row, side, edge)
        _cells(table, outline.params.get("OBJECTCLEARANCES", ""))
    return table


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
    if any(v is not None for v in gaps.values()):
        out.rules.append(("OTHER", next(r.name for r in other.values() if r), True, {"unit": "mil", "deviceClearance": num(max(0.0, gaps["ComponentClearance"] or 0.0)), "thru2SmdClearance": 0,
                                                                                     "holeClearance": num(max(0.0, gaps["HoleToHoleClearance"] or 0.0))}))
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
    mixed = [r for r in netwise if re.search(_KIND_WORDS, f"{r.scope1} {r.scope2}", re.IGNORECASE)]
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
