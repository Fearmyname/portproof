"""阻焊和锡膏开窗：每个焊盘、过孔、铜皮在阻焊层、锡膏层上比自己大多少。

Altium 里焊盘和过孔要么按规则（SolderMaskExpansion、PasteMaskExpansion），要么自己设一个扩展量；还可以逐面盖油。
走线、圆弧、填充、区域默认不开窗，单独设置的才有。直接画在阻焊层、锡膏层上的图元不在这里，按普通图元写出。

对全部对象生效的那条规则写成客户端的默认规则，按它走的焊盘和过孔就继续“按规则”，以后新加的也跟着原设计走。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from .ir import BOTTOM_LAYER, MULTI_LAYER, TOP_LAYER, Arc, Board, Fill, Pad, Rule, Track, Vertex, Via, octagon_cut
from .notes import ASSUMED, Notes
from .scope import Objects, RuleError, first_match, rule_length, rules_of

_SIDES = (TOP_LAYER, BOTTOM_LAYER)
_SOLDER, _PASTE = {TOP_LAYER: 37, BOTTOM_LAYER: 38}, {TOP_LAYER: 35, BOTTOM_LAYER: 36}  # 铜层 → 同一面的阻焊层、锡膏层


class MaskError(RuntimeError):
    """开窗没法处理，例如没有安装 shapely。"""


@dataclass(frozen=True)
class Opening:
    """开窗比焊盘每边大多少：(顶面, 底面)，None 为不开窗。"""

    solder: tuple[int | None, int | None]
    paste: int | None


@dataclass(frozen=True)
class Window:
    """一个焊盘或过孔在阻焊层、锡膏层上开的窗。宽高是没有旋转时的尺寸，单位与 IR 相同。"""

    layer: int  # Altium 编号：37、38 为顶面、底面阻焊，35、36 为顶面、底面锡膏
    kind: str  # pad 或 via
    index: int
    x: int
    y: int
    width: int
    height: int
    rotation: float
    shape: str  # 与焊盘相同：round / rect / octagon / rounded_rect
    radius: int  # 圆角矩形的圆角半径
    expansion: int  # 每边比焊盘大多少
    custom: int | None = None  # 自定义形状的焊盘：对应的铜层。形状要由那一层的铜皮放大得到，宽、高只是基本形状的


def _share(rule: Rule) -> float:
    """锡膏规则可以写成面积放大、缩小百分之几（PERCENT），不写每边多少：−0.12 是缩小 12%。没有这样写的为 0。"""
    try:
        return max(-1.0, float(rule.params.get("PERCENT") or 0) / 100)
    except ValueError:
        return 0.0


class Masks:
    """一块板的开窗。default 是对全部对象生效的规则；没有这样的规则时为 None，每个开窗都要单独写。"""

    def __init__(self, board: Board, notes: Notes | None = None) -> None:
        self.board = board
        self.notes = Notes() if notes is None else notes
        self._objects = Objects(board)
        self._solder_rules, self._paste_rules = self._usable("SolderMaskExpansion"), self._usable("PasteMaskExpansion")
        solder, paste = (next((r for r in rules if r.scope1.strip().lower() in ("", "all")), None) for rules in (self._solder_rules, self._paste_rules))
        self.default = Opening(self._solder_of(solder), rule_length(paste, "EXPANSION")) if solder and paste and not _share(paste) else None
        self._copper = {(o.kind, o.index): o for o in board.copper_openings}

    def _usable(self, kind: str) -> list[Rule]:
        """某一类开窗规则。没有写扩展量的不能用，归它管的焊盘和过孔改用记录里存的值。"""
        rules = []
        for rule in rules_of(self.board, kind):
            try:
                rule_length(rule, "EXPANSION")
                rules.append(rule)
            except RuleError as exc:
                self.notes.add(ASSUMED, f"开窗{exc}，没有采用")
        return rules

    @staticmethod
    def _expansions(rule: Rule) -> tuple[int, int]:
        """规则给的扩展量：(顶面, 底面)。新版 Altium 的两面可以分开设。"""
        top = rule_length(rule, "EXPANSION")
        apart = rule.params.get("USESEPARATEEXPANSIONS", "").upper() == "TRUE" and "EXPANSIONBOTTOM" in rule.params
        return top, rule_length(rule, "EXPANSIONBOTTOM") if apart else top

    def _solder_of(self, rule: Rule, obj: Pad | Via | None = None) -> tuple[int | None, int | None]:
        """规则给 obj 的阻焊扩展：(顶面, 底面)，None 为盖油。规则可以从孔边算起，换算成从铜皮边上算起的。"""
        expansions = self._expansions(rule)
        if obj is not None and rule.params.get("SOLDERMASKFROMHOLE", "").upper() == "TRUE":
            expansions = self._from_hole(obj, expansions)
        return tuple(None if rule.params.get(f"ISTENTING{side}", "").upper() == "TRUE" else e for side, e in zip(("TOP", "BOTTOM"), expansions))

    def _agreed(self, by_rule: tuple, stored: tuple, which: list[int], obj: Pad | Via) -> tuple:
        """照规则算的与 Altium 存在记录里的不同时，以存的为准，并且说一声：多半是规则里有我们不认识的写法。187 块板子里只有按面积缩放的锡膏规则这样，已经认得了。"""
        apart = [k for k in which if abs(by_rule[k] - stored[k]) > 1]
        if apart:
            self.notes.add(ASSUMED, "照规则算出来的开窗与文件里存的不同，按存的处理", at=[("pads" if isinstance(obj, Pad) else "vias", obj.index)])
        return tuple(stored[k] if k in apart else e for k, e in enumerate(by_rule))

    def _paste_of(self, rule: Rule, pad: Pad) -> int:
        """规则给焊盘的锡膏扩展。按面积缩放的，每个焊盘算出来的不同：四边各挪同样多，使长乘宽正好变成那么多（V20 的 U9，20 个焊盘与文件里存的、原厂画的都相同）。"""
        if not (share := _share(rule)):
            return rule_length(rule, "EXPANSION")
        w, h = self._size(pad, BOTTOM_LAYER if pad.layer == BOTTOM_LAYER else TOP_LAYER)
        return round((math.sqrt((w + h) ** 2 + 4 * w * h * share) - w - h) / 4)

    def _from_hole(self, obj: Pad | Via, expansions: tuple[int, int]) -> tuple[int, int]:
        """从孔边算起的扩展量，换算成从铜皮边上算起的。开窗的形状就是放大了的孔，孔在正中、四周焊环一样宽时才换算得了；没有孔的照原样。"""
        if obj.hole <= 0:
            return expansions
        long = obj.slot_length if isinstance(obj, Pad) and obj.slot else obj.hole
        turn = obj.slot_rotation % 180 if isinstance(obj, Pad) and obj.slot else 0
        hole = (long, obj.hole) if turn == 0 else (obj.hole, long) if turn == 90 else None
        out = []
        for side, e in zip(_SIDES, expansions):
            w, h = self._size(obj, side)
            round_ends = isinstance(obj, Via) or obj.hole_shape != "square" and not any(layer == side for layer, _ in obj.custom) and (
                (shape := obj.on_side(side))[0] == "round" or shape[0] == "rounded_rect" and 2 * shape[2] >= min(w, h) - 2)
            if hole is None or not round_ends or abs((w - hole[0]) - (h - hole[1])) > 2 or getattr(obj, "offsets", ()):
                self.notes.add(ASSUMED, "从孔边算起的开窗，孔和焊盘形状不同或者不同心的，仍按从铜皮边上算起处理", at=[("pads", obj.index)])
                out.append(e)
            else:
                out.append(round((hole[0] + 2 * e - w) / 2))
        return tuple(out)

    def opening(self, obj: Pad | Via) -> Opening | None:
        """焊盘或过孔的开窗；None 表示完全按默认规则，不用单独写。"""
        opening, by_default = self._resolve(obj)
        return None if by_default else opening

    def windows(self) -> list[Window]:
        """全部焊盘和过孔开的窗，不含铜皮单独设置的和直接画在阻焊层、锡膏层上的。"""
        return [w for obj in (*self.board.copper_pads, *self.board.vias) for w in self.windows_of(obj)]

    def windows_of(self, obj: Pad | Via) -> list[Window]:
        """一个焊盘或过孔开的窗。"""
        out, kind, opening = [], "pad" if isinstance(obj, Pad) else "via", self._resolve(obj)[0]
        for k, side in enumerate(_SIDES):
            if opening is None or kind == "pad" and obj.hole == 0 and obj.layer not in (side, MULTI_LAYER) or kind == "via" and not obj.passes(side):
                continue
            shape, (width, height), radius = obj.on_side(side) if kind == "pad" else ("round", (obj.on_layer(side),) * 2, 0)
            x, y = obj.centre(side) if kind == "pad" else (obj.x, obj.y)
            custom = side if kind == "pad" and any(layer == side for layer, _ in obj.custom) else None
            paste = opening.paste if kind == "pad" and obj.layer == side else None  # 通孔焊盘、过孔不开锡膏窗
            for layer, e in ((_SOLDER[side], opening.solder[k]), (_PASTE[side], paste)):
                if e is not None and min(self._size(obj, side)) + 2 * e > 0:
                    rounded = max(0, radius + e) if shape == "rounded_rect" else round(octagon_cut(width + 2 * e, height + 2 * e, obj.regular_octagon)) if shape == "octagon" else 0
                    out.append(Window(layer, kind, obj.index, x, y, width + 2 * e, height + 2 * e, getattr(obj, "rotation", 0.0), shape, rounded, e, custom))
        return out

    def _size(self, obj: Pad | Via, side: int) -> tuple[int, int]:
        """铜皮的宽和高，用来判断开窗会不会缩没。"""
        if isinstance(obj, Via):
            return (obj.on_layer(side),) * 2
        return obj.copper_size(side, self.board.regions)

    def _resolve(self, obj: Pad | Via) -> tuple[Opening | None, bool]:
        """(开窗, 是不是完全按默认规则)。"""
        setting = obj.mask
        if setting is None:
            self.notes.add(ASSUMED, "焊盘、过孔的记录里没有开窗设置，按默认规则")
            return self.default, True
        pad = isinstance(obj, Pad)
        holds = self._objects.on(obj)
        solder, paste = setting.solder, setting.paste
        if setting.solder_manual:
            solder = self._from_hole(obj, solder) if setting.from_hole else solder
        else:
            rule = first_match(self._solder_rules, holds, self.notes)
            solder = self._solder_of(rule, obj) if rule else solder  # 没有适用的规则时用记录里存的值
            if setting.settled[0] and rule and rule.params.get("SOLDERMASKFROMHOLE", "").upper() != "TRUE":  # 从孔边算起的，存的是规则里的数，不能直接比
                open_sides = [k for k, side in enumerate(_SIDES) if solder[k] is not None and not setting.tented[k] and (not pad or obj.layer in (side, MULTI_LAYER))]
                solder = self._agreed(solder, setting.solder, open_sides, obj)
        if pad and not setting.paste_manual and (rule := first_match(self._paste_rules, holds, self.notes)):
            paste = self._paste_of(rule, obj)
            if setting.settled[1] and obj.layer in _SIDES:
                paste = setting.paste if _share(rule) else self._agreed((paste,), (setting.paste,), [0], obj)[0]
        solder = tuple(None if tent else e for e, tent in zip(solder, setting.tented))
        undrilled = pad and obj.hole == 0 and obj.layer == MULTI_LAYER
        if self.default and not setting.solder_manual and not setting.paste_manual and solder == self.default.solder and (not pad or paste == self.default.paste) and not undrilled:
            return self.default, True
        sizes = [self._size(obj, side) for side in _SIDES]
        solder = tuple(None if e is None or min(size) + 2 * e <= 0 else e for e, size in zip(solder, sizes))  # 缩没了就是不开窗
        if undrilled:  # 各层都有、却没有孔的焊盘，与通孔焊盘一样不开锡膏窗
            return Opening(solder, None), False
        if pad and obj.hole == 0:  # 贴片焊盘只有一面，另一面写成一样的
            side = 1 if obj.layer == BOTTOM_LAYER else 0
            solder = (solder[side], solder[side])
            paste = None if min(sizes[side]) + 2 * paste <= 0 else paste
        return Opening(solder, paste), False

    def on_copper(self, kind: str, obj) -> list[tuple[int, int]]:
        """走线、圆弧、填充、区域单独设置的开窗：[(阻焊层或锡膏层的 Altium 编号, 扩展量)]。"""
        setting = self._copper.get((kind, obj.index))
        if setting is None or obj.layer not in _SIDES or obj.keepout:  # 禁止布线的图形不输出到制造文件，带着开窗设置也不开（S2）
            return []
        holds, out = self._objects.on(obj), []
        for layers, value, rules in ((_SOLDER, setting.solder, self._solder_rules), (_PASTE, setting.paste, self._paste_rules)):
            if value == "rule":
                rule = first_match(rules, holds, self.notes)
                if rule and _share(rule):
                    self.notes.add(ASSUMED, "按面积百分比缩放的锡膏规则，用在铜皮上的按不缩放处理（没有样本核对过）", at=[(kind, obj.index)])
                value = self._expansions(rule)[_SIDES.index(obj.layer)] if rule else 0
            if value is not None:
                out.append((layers[obj.layer], value))
        return out


def grown(obj, expansion: int) -> list:
    """把走线、圆弧、填充或区域每边放大 expansion 以后的图元，expansion 可以为负。缩没了的返回空，区域可能变成几块。

    走线、圆弧改的是线宽，与 Altium 相同：半径小的圆弧变窄以后，中间会露出一个小洞（盲测 D23）。区域的拐角是圆的，填充的是直角。
    """
    if expansion == 0:
        return [obj]
    if isinstance(obj, (Track, Arc)):
        width = obj.width + 2 * expansion
        return [replace(obj, width=width)] if width > 0 else []
    if isinstance(obj, Fill):
        (x1, x2), (y1, y2) = sorted((obj.x1, obj.x2)), sorted((obj.y1, obj.y2))
        x1, y1, x2, y2 = x1 - expansion, y1 - expansion, x2 + expansion, y2 + expansion
        return [replace(obj, x1=x1, y1=y1, x2=x2, y2=y2)] if x1 < x2 and y1 < y2 else []  # 缩过了头的不能翻过来（盲测 D38）
    try:
        from .shapes import copper_shape, polygons_in
    except ImportError as exc:
        raise MaskError("放大铜皮的开窗需要 shapely：python -m pip install shapely") from exc
    if (whole := copper_shape("regions", replace(obj, kind=0))) is None:
        return []
    shape = whole.buffer(expansion, quad_segs=12)  # copper_shape 已经把自己交叉的轮廓理顺了，直接放大会少掉一半
    corners = lambda ring: [(round(x), round(y)) for x, y in ring.coords[:-1]]
    return [replace(obj, outline=tuple(Vertex(x, y) for x, y in corners(p.exterior)), holes=tuple(tuple(corners(h)) for h in p.interiors))
            for p in polygons_in(shape) if p.area > 0]
