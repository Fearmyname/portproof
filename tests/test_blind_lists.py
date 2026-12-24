"""两份盲测清单能读，留作验收的板子确实是按文档里写的规则取的，不是人挑的。"""

import hashlib
import re
from collections import defaultdict
from pathlib import Path

import pytest

from portproof.cases import load_cases

ROOT = Path(__file__).resolve().parents[1]


def _by_layers(cases, bounds):
    """按铜层分组，每组按“仓库/文件路径@完整 commit”的 SHA-256 从小到大排。"""
    groups = defaultdict(list)
    for case in cases:
        path = next(f.path for f in case.files if f.to == case.pcbdoc)
        group = max(b for b in bounds if case.layers >= b) if case.layers >= min(bounds) else min(bounds)
        groups[group].append((hashlib.sha256(f"{case.repo}/{path}@{case.commit}".encode()).hexdigest(), case.focus))
    return {group: [focus for _, focus in sorted(found)] for group, found in groups.items()}


def test_the_ten_boards_kept_for_the_first_acceptance():
    cases = [c for c in load_cases(ROOT / "tests" / "blind.toml").values() if c.focus != "候补"]
    for group, count in ((2, 4), (4, 3), (6, 2), (8, 1)):
        order = _by_layers(cases, (2, 4, 6, 8))[group]
        assert order == ["验收"] * count + ["先测"] * (len(order) - count)


def test_the_second_list_is_taken_in_order():
    """第二份清单从哪一块到哪一块都由这个顺序决定，候补也排在后面。"""
    order = _by_layers(load_cases(ROOT / "tests" / "blind2.toml").values(), (2, 3, 5))
    assert order == {2: ["验收"] * 8 + ["先测"] * 24 + ["候补"] * 5, 3: ["验收"] * 8 + ["先测"] * 12 + ["候补"] * 3, 5: ["验收"] * 4 + ["先测"] * 4}


@pytest.mark.parametrize("name", ["blind", "blind2"])
def test_the_list_and_the_document_agree(name):
    cases = load_cases(ROOT / "tests" / f"{name}.toml")
    page = (ROOT / "docs" / {"blind": "blind-test.md", "blind2": "blind-test-2.md"}[name]).read_text(encoding="utf-8")
    listed = set(re.findall(r"https://github\.com/([^/]+/[^/]+)/blob/([0-9a-f]{40})/", page))
    assert listed == {(c.repo, c.commit) for c in cases.values()}


def test_no_board_is_used_twice():
    """第一次用过的板子不能再出现在第二份清单里；没有用到、也没有下载过的候补可以。"""
    boards = lambda name, skip=(): {f.blob for c in load_cases(ROOT / "tests" / f"{name}.toml").values() if c.id not in skip for f in c.files if f.to == c.pcbdoc}
    second = boards("blind2")
    assert len(second) == 68 and not second & (boards("cases") | boards("blind", skip=("R4", "R5", "R6", "R7")))
