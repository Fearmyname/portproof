"""Altium 设计规则的查找：按优先级找第一条作用范围匹配的。

作用范围是表达式，例如 `All`、`InComponent('MH1') OR InNet('GND')`、`IsVia AND NOT InNetClass('Power')`。
只支持能从 PcbDoc 直接判断的条件。遇到不认识的（WithinRoom、OnLayer 等）抛出 ScopeError，
由调用方决定怎么办并如实报告，不能当成“不匹配”悄悄跳过。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ir import UNITS_PER_MIL, Board, Rule
from .notes import ASSUMED, Notes


class ScopeError(ValueError):
    """表达式里有不支持的写法。"""


class RuleError(ValueError):
    """规则缺少需要的参数。"""


@dataclass(frozen=True)
class Subject:
    """被判断的对象。"""

    kind: str  # "pad" 或 "via"
    net: str | None = None
    component: str | None = None  # 位号
    footprint: str | None = None
    net_classes: frozenset[str] = field(default_factory=frozenset)


def subject(board: Board, obj, kind: str) -> Subject:
    comp = board.components[obj.component] if obj.component is not None else None
    net = board.net_name(obj.net)
    classes = frozenset(c.name for c in board.classes if c.kind == "net" and net is not None and (net in c.members or c.name == "All Nets"))
    return Subject(kind, net, comp.designator if comp else None, comp.footprint if comp else None, classes)


_TOKEN = re.compile(r"\s*(?:(\()|(\))|(\|\||\bOR\b)|(&&|\bAND\b)|(\bNOT\b|!)|([A-Za-z_]\w*)(?:\s*\(\s*'([^']*)'\s*\))?)", re.IGNORECASE)

# 名称 → (是否带参数, 判断函数)
_CONDITIONS = {
    "all": (False, lambda s, _: True),
    "any": (False, lambda s, _: True),
    "isvia": (False, lambda s, _: s.kind == "via"),
    "ispad": (False, lambda s, _: s.kind == "pad"),
    "innet": (True, lambda s, v: s.net is not None and s.net.lower() == v),
    "innetclass": (True, lambda s, v: v in {c.lower() for c in s.net_classes}),
    "incomponent": (True, lambda s, v: s.component is not None and s.component.lower() == v),
    "hasfootprint": (True, lambda s, v: s.footprint is not None and s.footprint.lower() == v),
}


def matches(expression: str, item: Subject) -> bool:
    """表达式对 item 是否成立。空表达式等同 All。优先级：NOT 高于 AND 高于 OR。"""
    tokens, position = [], 0
    text = expression.strip() or "All"
    while position < len(text):
        match = _TOKEN.match(text, position)
        if not match or match.end() == position:
            raise ScopeError(f"规则范围里有不支持的写法：{text[position:position + 30]!r}")
        tokens.append(match)
        position = match.end()
        if not text[position:].strip():
            break
    index = 0

    def peek(group: int) -> bool:
        return index < len(tokens) and tokens[index].group(group) is not None

    def either() -> bool:
        nonlocal index
        value = both()
        while peek(3):
            index += 1
            value = both() or value  # 先求值，右边不支持的写法也要报出来
        return value

    def both() -> bool:
        nonlocal index
        value = single()
        while peek(4):
            index += 1
            value = single() and value
        return value

    def single() -> bool:
        nonlocal index
        if index >= len(tokens):
            raise ScopeError(f"规则范围不完整：{expression!r}")
        if peek(5):
            index += 1
            return not single()
        if peek(1):
            index += 1
            value = either()
            if not peek(2):
                raise ScopeError(f"规则范围缺右括号：{expression!r}")
            index += 1
            return value
        name, argument = tokens[index].group(6), tokens[index].group(7)
        known = _CONDITIONS.get((name or "").lower())
        if known is None or known[0] != (argument is not None):
            raise ScopeError(f"规则范围里有不支持的条件：{tokens[index].group(0).strip()!r}")
        index += 1
        return known[1](item, (argument or "").lower())

    result = either()
    if index != len(tokens):
        raise ScopeError(f"规则范围有多余内容：{expression!r}")
    return result


def rules_of(board: Board, kind: str) -> list[Rule]:
    """某一类启用的规则，优先的在前。"""
    return sorted((r for r in board.rules if r.kind == kind and r.enabled), key=lambda r: r.priority)


def first_match(rules: list[Rule], item: Subject, notes: Notes) -> Rule | None:
    """第一条作用范围匹配的规则。范围判断不了的跳过，并记进 notes。"""
    for rule in rules:
        try:
            if matches(rule.scope1, item):
                return rule
        except ScopeError as exc:
            notes.add(ASSUMED, f"规则 {rule.name} 没有采用：{exc}")
    return None


_LENGTH = re.compile(r"\s*([-+]?[\d.]+)\s*(mil|mm)?\s*", re.IGNORECASE)


def rule_length(rule: Rule, *names: str) -> int:
    """规则里的长度参数，内部单位。按顺序取第一个有值的。"""
    for name in names:
        match = _LENGTH.fullmatch(rule.params.get(name, ""))
        if match:
            return round(float(match.group(1)) * UNITS_PER_MIL / (0.0254 if (match.group(2) or "").lower() == "mm" else 1))
    raise RuleError(f"规则 {rule.name} 没有参数 {' 或 '.join(names)}")
