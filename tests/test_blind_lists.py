"""盲测和加测的清单能读，留作验收的板子确实是按文档里写的规则取的，不是人挑的。"""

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


def test_the_schematics_kept_for_acceptance_are_the_first_of_each_group():
    """原理图的清单：按 .SchDoc 的张数分三组，每组照 SHA-256 从小到大，前面的留作验收。板子必须是以前清单里有的那一块。"""
    known = {k: c for name in ("cases", "blind", "blind2", "blind3") for k, c in load_cases(ROOT / "tests" / f"{name}.toml").items()}
    groups = defaultdict(list)
    for case in load_cases(ROOT / "tests" / "sheets.toml").values():
        board = known[case.id]
        assert (case.repo, case.commit, case.pcbdoc, case.license) == (board.repo, board.commit, board.pcbdoc, board.license)
        assert case.adds and all(f.to.startswith("sch/") and f.path.lower().endswith((".schdoc", ".prjpcb")) for f in case.files)
        path = next(f.path for f in board.files if f.to == board.pcbdoc)
        pages = sum(f.path.lower().endswith(".schdoc") for f in case.files)
        groups[1 if pages == 1 else 2 if pages <= 5 else 6].append((hashlib.sha256(f"{case.repo}/{path}@{case.commit}".encode()).hexdigest(), case.focus))
    assert {g: [focus for _, focus in sorted(found)].index("先测") for g, found in groups.items()} == {1: 15, 2: 15, 6: 10}
    assert sum(focus == "验收" for found in groups.values() for _, focus in found) == 40 and sum(map(len, groups.values())) == 177


@pytest.mark.parametrize("name", ["blind", "blind2", "blind3"])
def test_the_list_and_the_document_agree(name):
    cases = load_cases(ROOT / "tests" / f"{name}.toml")
    page = (ROOT / "docs" / {"blind": "blind-test.md", "blind2": "blind-test-2.md", "blind3": "blind-test-3.md"}[name]).read_text(encoding="utf-8")
    listed = set(re.findall(r"https://github\.com/([^/]+/[^/]+)/blob/([0-9a-f]{40})/", page))
    assert listed == {(c.repo, c.commit) for c in cases.values()}


def _boards(name, skip=()):
    return {f.blob for c in load_cases(ROOT / "tests" / f"{name}.toml").values() if c.id not in skip for f in c.files if f.to == c.pcbdoc}


def test_no_board_is_used_twice():
    """第一次用过的板子不能再出现在第二份清单里；没有用到、也没有下载过的候补可以。"""
    second = _boards("blind2")
    assert len(second) == 68 and not second & (_boards("cases") | _boards("blind", skip=("R4", "R5", "R6", "R7")))


def test_the_extra_list_stays_away_from_the_boards_kept_for_acceptance():
    """加测的板子和留作验收、候补的不能是同一个作者，否则验收的就不算没见过了；也不能和以前的任何一块重复。"""
    extra = load_cases(ROOT / "tests" / "blind3.toml")
    kept = [c for c in load_cases(ROOT / "tests" / "blind2.toml").values() if c.focus != "先测"]
    author = lambda case: case.repo.split("/")[0].lower()
    assert len(kept) == 28 and not {author(c) for c in extra.values()} & {author(c) for c in kept}
    boards = _boards("blind3")
    assert len(extra) == len(boards) == 83 and not boards & (_boards("cases") | _boards("blind") | _boards("blind2"))


def test_the_extra_list_is_numbered_in_hash_order():
    cases = load_cases(ROOT / "tests" / "blind3.toml")
    keys = {i: hashlib.sha256(f"{c.repo}/{next(f.path for f in c.files if f.to == c.pcbdoc)}@{c.commit}".encode()).hexdigest() for i, c in cases.items()}
    group = lambda i: next(b for b in (5, 3, 0) if cases[i].layers >= b)
    assert list(cases) == sorted(cases, key=lambda i: (group(i), keys[i])) == [f"X{k}" for k in range(1, 84)]
