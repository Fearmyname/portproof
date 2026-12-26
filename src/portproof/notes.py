"""转换说明：哪些对象没有照原样迁移，对制造结果有没有影响。证书据此判断结论。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

LOST = "lost"  # 没有写出，可能影响制造结果
ASSUMED = "assumed"  # 按推测处理，没有真实工程核对过，可能影响制造结果
PENDING = "pending"  # 不影响制造出来的板子，但继续改板之前要知道，例如没有迁移的设计规则、原设计里没有同步的原理图
CHANGED = "changed"  # 换了一种写法，结果等价

EFFECTS = {LOST: "没有迁移，可能影响制造结果", ASSUMED: "按推测处理，没有样本核对过", PENDING: "不影响制造，但继续改板之前要知道", CHANGED: "换了写法，结果等价"}


MAX_OBJECTS = 200  # 每条说明最多记这么多个图元


class Notes(Counter):
    """说明文字 → 次数。effects 记下每条的影响，没有标明的按 LOST 处理：宁可多提醒，不能漏掉。"""

    def __init__(self) -> None:
        super().__init__()
        self.effects: dict[str, str] = {}
        self.objects: dict[str, dict[tuple[str, int], None]] = {}

    def add(self, effect: str, text: str, n: int = 1, at: Iterable[tuple[str, int]] = ()) -> None:
        """at：说的是哪些图元，写成 (类别, 序号)，类别与 Board 里的列表同名。要用户去确认的都应当给，不然用户没法照做。"""
        self[text] += n
        self.effects[text] = effect
        for place in at:
            if len(self.objects.setdefault(text, {})) < MAX_OBJECTS:
                self.objects[text][place] = None

    def effect(self, text: str) -> str:
        return self.effects.get(text, LOST)

    def to_list(self) -> list[dict]:
        order = list(EFFECTS)
        return [{"note": text, "count": n, "effect": self.effect(text)} | ({"objects": [list(o) for o in self.objects[text]]} if text in self.objects else {})
                for text, n in sorted(self.items(), key=lambda kv: (order.index(self.effect(kv[0])), -kv[1], kv[0]))]
