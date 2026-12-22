"""阻焊和锡膏开窗：每个焊盘、过孔、铜皮在阻焊层、锡膏层上比自己大多少。

Altium 里焊盘和过孔要么按规则（SolderMaskExpansion、PasteMaskExpansion），要么自己设一个扩展量；还可以逐面盖油。
走线、圆弧、填充、区域默认不开窗，单独设置的才有。直接画在阻焊层、锡膏层上的图元不在这里，按普通图元写出。

对全部对象生效的那条规则写成客户端的默认规则，按它走的焊盘和过孔就继续“按规则”，以后新加的也跟着原设计走。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .ir import BOTTOM_LAYER, TOP_LAYER, Board, Pad, Region, Rule, Vertex, Via, flatten
from .notes import ASSUMED, Notes
from .scope import RuleError, first_match, rule_length, rules_of, subject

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


class Masks:
    """一块板的开窗。default 是对全部对象生效的规则；没有这样的规则时为 None，每个开窗都要单独写。"""

    def __init__(self, board: Board, notes: Notes | None = None) -> None:
        self.board = board
        self.notes = Notes() if notes is None else notes
        self._solder_rules, self._paste_rules = self._usable("SolderMaskExpansion"), self._usable("PasteMaskExpansion")
        solder, paste = (next((r for r in rules if r.scope1.strip().lower() in ("", "all")), None) for rules in (self._solder_rules, self._paste_rules))
        self.default = Opening(self._solder_of(solder), rule_length(paste, "EXPANSION")) if solder and paste else None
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

    def _solder_of(self, rule: Rule) -> tuple[int | None, int | None]:
        value = rule_length(rule, "EXPANSION")
        tented = [rule.params.get(f"ISTENTING{side}", "").upper() == "TRUE" for side in ("TOP", "BOTTOM")]
        if any(tented):
            self.notes.add(ASSUMED, "阻焊规则里的盖油选项没有样本核对过")
        return (None if tented[0] else value, None if tented[1] else value)

    def opening(self, obj: Pad | Via) -> Opening | None:
        """焊盘或过孔的开窗；None 表示完全按默认规则，不用单独写。"""
        opening, by_default = self._resolve(obj)
        return None if by_default else opening

    def windows(self) -> list[Window]:
        """全部焊盘和过孔开的窗，不含铜皮单独设置的和直接画在阻焊层、锡膏层上的。"""
        out = []
        for kind, obj in [("pad", p) for p in self.board.pads] + [("via", v) for v in self.board.vias]:
            opening, _ = self._resolve(obj)
            for k, side in enumerate(_SIDES):
                if opening is None or kind == "pad" and obj.hole == 0 and obj.layer != side:
                    continue
                shape, (width, height), radius = obj.on_side(side) if kind == "pad" else ("round", (obj.diameter, obj.diameter), 0)
                paste = opening.paste if kind == "pad" and obj.hole == 0 else None  # 通孔焊盘、过孔不开锡膏窗
                for layer, e in ((_SOLDER[side], opening.solder[k]), (_PASTE[side], paste)):
                    if e is not None and min(width, height) + 2 * e > 0:
                        rounded = max(0, radius + e) if shape == "rounded_rect" else 0
                        out.append(Window(layer, kind, obj.index, obj.x, obj.y, width + 2 * e, height + 2 * e, getattr(obj, "rotation", 0.0), shape, rounded, e))
        return out

    def _resolve(self, obj: Pad | Via) -> tuple[Opening | None, bool]:
        """(开窗, 是不是完全按默认规则)。"""
        setting = obj.mask
        if setting is None:
            self.notes.add(ASSUMED, "焊盘、过孔的记录里没有开窗设置，按默认规则")
            return self.default, True
        pad = isinstance(obj, Pad)
        item = subject(self.board, obj, "pad" if pad else "via")
        solder, paste = setting.solder, setting.paste
        if not setting.solder_manual:
            rule = first_match(self._solder_rules, item, self.notes)
            solder = self._solder_of(rule) if rule else solder  # 没有适用的规则时用记录里存的值
        if not setting.paste_manual:
            rule = first_match(self._paste_rules, item, self.notes) if pad else None
            paste = rule_length(rule, "EXPANSION") if rule else paste
        solder = tuple(None if tent else e for e, tent in zip(solder, setting.tented))
        if self.default and not setting.solder_manual and not setting.paste_manual and solder == self.default.solder and (not pad or paste == self.default.paste):
            return self.default, True
        sizes = [obj.on_side(side)[1] if pad else (obj.diameter, obj.diameter) for side in _SIDES]
        solder = tuple(None if e is None or min(size) + 2 * e <= 0 else e for e, size in zip(solder, sizes))  # 缩没了就是不开窗
        if pad and obj.hole == 0:  # 贴片焊盘只有一面，另一面写成一样的
            side = 1 if obj.layer == BOTTOM_LAYER else 0
            solder = (solder[side], solder[side])
            paste = None if min(sizes[side]) + 2 * paste <= 0 else paste
        return Opening(solder, paste), False

    def on_copper(self, kind: str, obj) -> list[tuple[int, int]]:
        """走线、圆弧、填充、区域单独设置的开窗：[(阻焊层或锡膏层的 Altium 编号, 扩展量)]。"""
        setting = self._copper.get((kind, obj.index))
        if setting is None or obj.layer not in _SIDES:
            return []
        item, out = subject(self.board, obj, kind), []
        for layers, value, rules in ((_SOLDER, setting.solder, self._solder_rules), (_PASTE, setting.paste, self._paste_rules)):
            if value == "rule":
                rule = first_match(rules, item, self.notes)
                value = rule_length(rule, "EXPANSION") if rule else 0
            if value is not None:
                out.append((layers[obj.layer], value))
        return out


def grown(region: Region, expansion: int) -> list[Region]:
    """把区域每边放大 expansion，拐角保持尖角。可能变成几块，也可能缩没。"""
    if expansion == 0:
        return [region]
    try:
        from shapely.geometry import Polygon
    except ImportError as exc:
        raise MaskError("放大铜皮的开窗需要 shapely：python -m pip install shapely") from exc
    shape = Polygon(flatten(region.outline), region.holes).buffer(expansion, join_style="mitre")
    corners = lambda ring: [(round(x), round(y)) for x, y in ring.coords[:-1]]
    return [replace(region, outline=tuple(Vertex(x, y) for x, y in corners(p.exterior)), holes=tuple(tuple(corners(h)) for h in p.interiors))
            for p in getattr(shape, "geoms", [shape]) if p.area > 0]
