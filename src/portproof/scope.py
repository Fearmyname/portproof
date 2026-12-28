"""Altium 设计规则的作用范围：对一个网络，或者板子上一个具体的对象，成不成立。

作用范围是表达式，例如 `All`、`InComponent('MH1') OR InNet('GND')`、`IsVia AND NOT InNetClass('Power')`、`PadIsPlated = 'False'`。
只支持能从 PcbDoc 直接判断的条件。不认识的、说不准的一律是 None，由调用方决定怎么办并如实报告，不能当成“不成立”悄悄跳过。
"""

from __future__ import annotations

import fnmatch
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

from .ir import BOTTOM_LAYER, KEEPOUT, MULTI_LAYER, TOP_LAYER, UNITS_PER_MIL, Arc, Board, Fill, Pad, Polygon, Region, Rule, Track, Via, default_layer_name
from .notes import ASSUMED, Notes


class RuleError(ValueError):
    """规则缺少需要的参数。"""


# ---- 规则：按优先级取第一条符合的 ----


def rules_of(board: Board, kind: str) -> list[Rule]:
    """某一类启用的规则，优先的在前。"""
    return sorted((r for r in board.rules if r.kind == kind and r.enabled), key=lambda r: r.priority)


def first_match(rules: list[Rule], holds: Callable[[str], bool | None], notes: Notes) -> Rule | None:
    """第一条管着眼前这个对象的规则。holds：一个作用范围对它成不成立，见 Objects.on()。说不准的跳过，并记进 notes。"""
    for rule in rules:
        if value := holds(rule.scope1):
            return rule
        if value is None:
            notes.add(ASSUMED, f"规则 {rule.name} 没有采用，判断不了它的作用范围：{rule.scope1}")
    return None


_LENGTH = re.compile(r"\s*([-+]?[\d.]+)\s*(mil|mm)?\s*", re.IGNORECASE)


def rule_length(rule: Rule, *names: str) -> int:
    """规则里的长度参数，内部单位。按顺序取第一个有值的。"""
    for name in names:
        match = _LENGTH.fullmatch(rule.params.get(name, ""))
        if match:
            return round(float(match.group(1)) * UNITS_PER_MIL / (0.0254 if (match.group(2) or "").lower() == "mm" else 1))
    raise RuleError(f"规则 {rule.name} 没有参数 {' 或 '.join(names)}")


# ---- 条件 ----

# 间距表的行，顺序是客户端的（接口 getCurrentRuleConfiguration 给出的名称）。列是前 12 个
ROWS = ("Track", "SMD Pad", "TH Pad", "SMD Test Point", "TH Test Point", "Via", "Fill Region/Teardrop", "Copper/Plane Zone", "Slot Region", "Line", "Text/Image", "Board Outline", "Hole")
TRACK, SMD, TH, SMD_TEST, TH_TEST, VIA, FILL, COPPER, SLOT, LINE, TEXT, OUTLINE, HOLE = range(13)
# 只看对象种类就能判断的条件，对哪几行成立
_KINDS = {"istrack": (TRACK, LINE), "isarc": (), "ispad": (SMD, TH, SMD_TEST, TH_TEST), "isthrupin": (TH, TH_TEST), "issmtpin": (SMD, SMD_TEST), "isvia": (VIA,), "isfill": (FILL,),
          "isregion": (FILL,), "ispoly": (COPPER,), "ispolygon": (COPPER,), "inpoly": (COPPER,), "inpolygon": (COPPER,), "istext": (TEXT,)}
KIND_WORDS = r"\b(?:" + "|".join(_KINDS) + r"|objectkind)\b"
_SPANS = {"isthruvia": "thru", "isblindvia": "blind", "isburiedvia": "buried", "ismicrovia": "micro"}
_OBJECT_KINDS = {"track": (TRACK, LINE), "pad": (SMD, TH, SMD_TEST, TH_TEST), "via": (VIA,), "fill": (FILL,), "region": (FILL,), "poly": (COPPER,), "text": (TEXT,), "component": ()}
# 只有个别对象才符合的条件。判断一条规则对一般的对象成不成立时当作不符合：“某网络，但某个器件除外”就等于“某网络”，例外的部分写进转换说明
_RARE = {"incomponent", "incomponentclass", "hasfootprint", "withinroom", "touchesroom", "inpadclass", "inviaclass", "iscomponentvia", "isstitchingvia", "innamedpolygon", "isnamedpolygon",
         "inpolygonclass", "iskeepout", "isnettiecomponent", "inanycomponent", "inxsignal", "inxsignalclass", "inregion", "istestpoint", "component", "footprint"}
_POURS = {"innamedpolygon", "isnamedpolygon", "inpolygonclass"}
_NAMED = r"\b(?:" + "|".join(_POURS) + r")\b"
_LAYERS = {"onlayer", "existsonlayer", "ontoplayer", "onbottomlayer", "onmid", "onouterlayer", "oncopper", "onsignal"}
LAYERED = r"\b(?:" + "|".join(_LAYERS) + r")\b"


_TOKEN = re.compile(r"""\s*(?:
    (?:As(?P<unit>MM|Mils)\s*\(\s*(?P<measure>[A-Za-z_]\w*)\s*\)|(?P<key>[A-Za-z_]\w*))\s*(?P<test><>|<=|>=|=|<|>)\s*(?:'(?P<value>[^']*)'|(?P<flag>true|false)\b|(?P<number>-?[\d.]+)(?![\w.]))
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
        if match["flag"]:  # IsVia = True 就是 IsVia
            if (match["flag"].lower() == "true") != (match["test"] == "="):
                tokens.append(("not", None, None))
            tokens.append(("name", match["measure"] or match["key"], None))
        elif match["test"]:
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
        self.whole = _plain(board.layers[0].name + board.layers[-1].name) if board.layers else ""
        self._known: dict[tuple, bool | None] = {}

    def __call__(self, expression: str, net: str | None = None, row: int | None = None, strict: bool = False, pour: int | None = None, layer: tuple[int, str] | None = None) -> bool | None:
        """net 为 None：一个没有任何特别规定的网络。row 为 None：不管是哪种对象；说到过孔时指通孔。pour：说的是这个网络的第几个铺铜，None 是全部。

        按层生效的，每个信号层都成立才算成立：两层板上“在顶层或在底层”就是全部。只管其中几层的说不准，除非用 layer（signals 里的一项）说明是哪一层。
        """
        key = expression, net and net.lower(), row, strict, pour, layer
        if key not in self._known and pour is None and row == COPPER and net and self.pours[key[1]] and re.search(_NAMED, expression, re.IGNORECASE):
            # 指名某几个铺铜的，这个网络的铺铜全都符合，才算对这个网络生效
            found = {self(expression, net, row, strict, k) for k in range(len(self.pours[key[1]]))}
            self._known[key] = found.pop() if len(found) == 1 else None if strict else False
        if key not in self._known:
            def on(layer: tuple[int, str]) -> bool | None:
                return judge(expression, lambda name, argument: self._pour(name, argument, key[1], pour) if name in _POURS and row == COPPER and argument
                             else self._layer(name, argument, layer) if name in _LAYERS
                             else (None if strict else isinstance(argument, Compare) and argument.test == "<>") if name in _RARE and not (name == "inpadclass" and argument and argument.lower() == "all pads")
                             else self._condition(name, argument, key[1], row))
            found = {on(l) for l in ([layer] if layer else self.signals if re.search(LAYERED, expression, re.IGNORECASE) else self.signals[:1] or [(0, "")])}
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

    def exact(self, expression: str, net: str | None = None, row: int | None = None, layer: tuple[int, str] | None = None) -> bool | None:
        return self(expression, net, row, True, layer=layer)

    def _condition(self, name: str, argument: str | Compare | None, net: str | None, row: int | None) -> bool | None:
        if name in ("all", "any"):
            return True
        if isinstance(argument, Compare):
            if name == "net":  # Net = 'GND' 就是 InNet('GND')（加测 X7）
                return argument(net or "")
            rows = _OBJECT_KINDS.get(str(argument.value).lower()) if name == "objectkind" and argument.test in ("=", "<>") else None
            return None if rows is None or row is None else (row in rows) == (argument.test == "=")
        if name in _KINDS and argument is None:
            return None if row is None else row in _KINDS[name]
        if name == "onmultilayer" and argument is None:
            return None if row is None else row in (TH, TH_TEST, VIA)
        if name in _SPANS or name == "indrilllayerpair" and argument:
            return None if row is None else row == VIA and (_SPANS[name] == "thru" if name in _SPANS else _plain(argument) == self.whole)
        if name == "inanydifferentialpair" and argument is None:
            return bool(net and self.pairs[net])
        if name == "inpadclass" and argument:  # 只有 All Pads 会走到这里
            return None if row is None else row in _KINDS["ispad"]
        groups = {"innet": {net} if net else set(), "innetclass": self.classes[net] | {"all nets"} if net else {"all nets"}, "indifferentialpair": self.pairs[net] if net else set(),
                  "indifferentialpairclass": self.pair_classes[net] | ({"all differential pairs"} if self.pairs[net] else set()) if net else set()}
        if name not in groups or argument is None:
            return None
        return _like(argument, groups[name])


class Objects:
    """判断规则对板子上一个具体的对象成不成立，说不准时是 None。

    只管某个器件、某个区域的规则，对一个网络说不准（Scopes），对一个具体的焊盘就都说得准。
    """

    def __init__(self, board: Board, scopes: Scopes | None = None) -> None:
        self.board, self.scopes = board, scopes or Scopes(board)
        self.classes: dict[str, dict[str, set[str]]] = {"component": defaultdict(set), "pad": defaultdict(set), "polygon": defaultdict(set)}  # 种类 → 名称 → 所属的类，都是小写
        for c in board.classes:
            for m in c.members if c.kind in self.classes else ():
                self.classes[c.kind][m.lower()].add(c.name.lower())
        self.rooms = {r.name.lower(): _room(r) for r in board.rules if r.kind == "RoomDefinition"}
        self.names = {r.name.lower(): r.name for r in board.rules if r.kind == "RoomDefinition"}
        self._known: dict[tuple, bool | None] = {}

    def on(self, obj: Pad | Via | Track | Arc | Fill | Region) -> Callable[[str], bool | None]:
        """一个作用范围对 obj 成不成立。"""
        return lambda expression: (self.pad(expression, obj) if isinstance(obj, Pad) else self.via(expression, obj) if isinstance(obj, Via)
                                   else self.drawn(expression, obj, TRACK if isinstance(obj, (Track, Arc)) else FILL))

    def pad(self, expression: str, p: Pad) -> bool | None:
        key = expression, "pad", p.index
        if key not in self._known:
            self._known[key] = judge(expression, lambda name, argument: self._of_pad(p, name, argument))
        return self._known[key]

    def via(self, expression: str, v: Via) -> bool | None:
        key = expression, "via", v.index
        if key not in self._known:
            self._known[key] = judge(expression, lambda name, argument: self._of_via(v, name, argument))
        return self._known[key]

    def pour(self, expression: str, q: Polygon) -> bool | None:
        key = expression, "pour", q.index
        if key not in self._known:
            self._known[key] = judge(expression, lambda name, argument: self._of_pour(q, name, argument))
        return self._known[key]

    def drawn(self, expression: str, o: Track | Arc | Fill | Region, row: int) -> bool | None:
        """o：走线、圆弧、填充、区域，包括禁止布线的。"""
        key = expression, "drawn", o.layer, o.component, o.net, o.keepout, row
        if key not in self._known:
            self._known[key] = judge(expression, lambda name, argument: self._of_drawn(o, row, name, argument))
        return self._known[key]

    def _of_drawn(self, o, row: int, name: str, argument: str | Compare | None) -> bool | None:
        if name == "iskeepout" and argument is None:
            return o.keepout or o.layer == KEEPOUT
        if name in _LAYERS:  # 画在 Keep-Out 层上的，规则可能写成 OnLayer('Keep-Out Layer')（加测 X73）；多层上的说不准
            return None if o.layer == MULTI_LAYER else self.scopes._layer(name, argument, self._layer(o.layer))
        if name == "inanycomponent" and argument is None:
            return o.component is not None
        groups = self._of_part(o.component)
        if name in groups:
            return None if argument is None else _like(argument, groups[name])
        return False if name in _RARE or name == "onmultilayer" else self._by_net(name, argument, o.net, row)

    def _of_part(self, component: int | None) -> dict[str, set[str]]:
        """说到器件的条件 → 这个器件符合的那些名称，都是小写。"""
        c = self.board.components[component] if component is not None else None
        return {"incomponent": {c.designator.lower()} if c else set(), "hasfootprint": {c.footprint.lower()} if c else set(),
                "incomponentclass": self.classes["component"][c.designator.lower()] | {"all components"} if c else set()}

    def _of_pad(self, p: Pad, name: str, argument: str | Compare | None) -> bool | None:
        through, row = p.layer == MULTI_LAYER, TH if p.layer == MULTI_LAYER else SMD
        comp = self.board.components[p.component] if p.component is not None else None
        own = f"{comp.designator if comp else 'Free'}-{p.name}"
        if isinstance(argument, Compare):
            same = p.size_top if p.stack_mode == 0 or not through else (None, None)  # 各层大小不同的，说不准
            sizes = {"padxsize_alllayers": same[0], "padysize_alllayers": same[1], "holesize": p.hole, "name": own, "component": comp.designator if comp else "", "footprint": comp.footprint if comp else "",
                     "padisplated": str(p.plated)}
            return argument(sizes[name]) if sizes.get(name) is not None else self._by_net(name, argument, p.net, row)
        if name == "padisplated" and argument is None:  # PadIsPlated = False 没有写引号的
            return p.plated
        if name in _LAYERS:
            if through:
                return self._of_multilayer(name, argument)
            return self.scopes._layer(name, argument, self._layer(p.layer))
        if name == "onmultilayer" and argument is None:
            return through
        if name == "inanycomponent" and argument is None:
            return comp is not None
        if name == "withinroom" and argument:
            return self._inside([(p.x, p.y)], argument)
        groups = {**self._of_part(p.component), "inpadclass": self.classes["pad"][own.lower()] | {"all pads"}}
        if name in groups:
            return None if argument is None else _like(argument, groups[name])
        return False if name in _POURS or name in ("iskeepout", "inviaclass", "iscomponentvia", "isstitchingvia") else self._by_net(name, argument, p.net, row)

    def _of_via(self, v: Via, name: str, argument: str | Compare | None) -> bool | None:
        ends = {l.id: l.name for l in self.board.layers}
        pair = _plain(ends.get(v.layer_start, "") + ends.get(v.layer_end, ""))  # 'L1 - L2' 这样写
        if isinstance(argument, Compare):
            if name.startswith("pad"):  # 只说焊盘的属性，过孔没有
                return False if argument.test == "=" else None
            if name == "drillpair" and isinstance(argument.value, str) and argument.test in ("=", "<>"):
                return (_plain(argument.value) == pair) == (argument.test == "=")
            return argument(v.hole) if name == "holesize" else self._by_net(name, argument, v.net, VIA)
        if name in _LAYERS:
            if name == "existsonlayer" and argument:
                return any(v.passes(l) and self.scopes._layer(name, argument, (l, title.lower())) for l, title in ends.items())
            return self._of_multilayer(name, argument)
        if name == "indrilllayerpair" and argument:
            return _plain(argument) == pair
        if name in _SPANS and argument is None:
            outer = v.passes(TOP_LAYER) + v.passes(BOTTOM_LAYER)
            return None if name == "ismicrovia" else _SPANS[name] == ("buried", "blind", "thru")[outer]
        if name in ("inanycomponent", "iscomponentvia") and argument is None:
            return v.component is not None
        if name == "withinroom" and argument:
            return self._inside([(v.x, v.y)], argument)
        groups = self._of_part(v.component)
        if name in groups:
            return None if argument is None else _like(argument, groups[name])
        if name == "onmultilayer" and argument is None:
            return True
        return False if name in _POURS or name in ("iskeepout", "inpadclass") else self._by_net(name, argument, v.net, VIA)

    @staticmethod
    def _of_multilayer(name: str, argument: str | None) -> bool | None:
        """说到层的条件，对通孔焊盘和过孔成不成立：它们在 Multi-Layer 上。"""
        if name == "onlayer" and argument:
            return _plain(argument) == "multilayer"
        return {"existsonlayer": True, "oncopper": True, "onouterlayer": None, "onsignal": None}.get(name, False)

    def _of_pour(self, q: Polygon, name: str, argument: str | Compare | None) -> bool | None:
        if isinstance(argument, Compare):
            if name.startswith(("pad", "via", "hole", "component", "footprint")):
                return False  # 说的是焊盘、过孔、器件
            return argument(q.name) if name == "name" else self._by_net(name, argument, q.net, COPPER)
        if name in _LAYERS:
            return self.scopes._layer(name, argument, self._layer(q.layer))
        if name in _POURS:
            return None if argument is None else _like(argument, self.classes["polygon"][q.name.lower()] | {"all polygons"} if name == "inpolygonclass" else {q.name.lower()})
        if name == "withinroom" and argument:
            return self._inside([(v.x, v.y) for v in q.outline], argument)
        if name in ("touchesroom", "inregion"):
            return None
        return False if name in _RARE or name == "onmultilayer" else self._by_net(name, argument, q.net, COPPER)

    def _by_net(self, name: str, argument: str | Compare | None, net: int | None, row: int) -> bool | None:
        own = self.board.net_name(net)
        if own is None and name == "innetclass":  # 没有网络的，不在 All Nets 里
            return False if isinstance(argument, str) else None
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
