"""量补料号准不准：把公开板子上本来就有的答案藏起来，让程序去补，再对答案。docs/fill-parts.md 里的数字就是这样量的。

    python tools/try_fill.py 编号                         # 图上写着立创商城编号、核对过没有错的，藏起编号
    python tools/try_fill.py 型号                         # 电阻和电容，藏起厂家型号，只凭值、尺寸和规格去配
    python tools/try_fill.py 型号 X13 X38                 # 只测这几块

先用 portproof fetch 下载板子和原理图：--cases-file 依次给 tests/ 里的 blind.toml、blind2.toml、blind3.toml、sheets.toml。
需要嘉立创EDA 专业版，要联网：搜的是嘉立创的元件库，全部测一遍要半个小时左右。

结果写在 out/fill/。原设计的答案自己就和图上的标注、焊盘矛盾的，单独算一类：补的照图上标的，不算错。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import warnings
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from portproof import client as eda, fill  # noqa: E402
from portproof.cases import default_data_dir, load_cases  # noqa: E402
from portproof.locate import find_schematic  # noqa: E402
from portproof.parts import _KINDS, GOOD, Catalogue, Marked, Stock, _plain, _same, amount, check_parts, drawn, misfit, same_model  # noqa: E402
from portproof.pcbdoc import read_pcbdoc  # noqa: E402

SAME, AS_GOOD, WORSE, OTHER, WRONG, ORIGINAL, OPEN = "和原来的一样", "一样好或者更好", "够图上写的，不如原来的", "是图上写的型号，原设计用的是替代料", "补错了", "原设计自己矛盾，照图上标的补", "没有补"


# ---- 藏答案 ----


def load(case: tuple[str, str]):
    warnings.simplefilter("ignore")
    try:
        board = read_pcbdoc(Path(case[1]))
        design, _ = find_schematic(Path(case[1]), board)
        return case[0], board, design
    except Exception as exc:  # noqa: BLE001  读不了的板子，原理图加测里已经写明了是哪些
        return case[0], None, f"{type(exc).__name__}：{exc}"


def hide(part: Marked, names: list[str]) -> Marked:
    """去掉答案：编号，以及 names 里的型号在各处的写法。"""
    plain = {_plain(n) for n in names if len(_plain(n)) >= 4}
    gone = lambda word: _plain(word) in plain or any(len(p) > 6 and (p in _plain(word) or len(_plain(word)) > 6 and _plain(word) in p) for p in plain)
    clean = lambda text: " ".join(w for w in text.split() if not gone(w)) if names else text
    return replace(part, number="", written=False, models=[] if names else part.models, labels=[(h, c) for h, t in part.labels if (c := clean(t))], others=[clean(t) for t in part.others], description=clean(part.description))


def answers(what: str, board, design, catalogue: Catalogue) -> dict[str, Stock]:
    """位号 → 原来用的料。"""
    if what == "编号":
        report = check_parts(board, design, catalogue)
        return {p.designator: f.stock for f in (report.findings if report else []) if f.status == GOOD for p in f.parts if p.component is not None}
    parts = [p for p in drawn(design) if p.component is not None and p.fitted and re.match(r"[RC]\d", p.designator) and p.models and re.search(r"\d", p.models[0]) and len(_plain(p.models[0])) >= 8]
    names = sorted({p.models[0].strip() for p in parts})
    found = {}
    for name, stocks in zip(names, catalogue.search([eda.Question(n, count=20) for n in names])):
        found[name] = next((s for s in stocks if fill._exact(name, s.name) == 2 and s.measure), None)
    return {p.designator: s for p in parts if (s := found[p.models[0].strip()])}


# ---- 对答案 ----


def compare(need: fill.Need, got: Stock, true: Stock, part: Marked) -> tuple[str, str]:
    """(哪一类, 差在哪里)。part：没有藏答案的。"""
    if got.number == true.number or got.name and _plain(got.name) == _plain(true.name):
        return SAME, ""
    a, b = got.measure, true.measure
    if same_model(got.name, true.name):
        return SAME, "包装不同"
    if need.how == "model":
        return OTHER, f"{got.name}，原来是 {true.name}"
    if not (a and b and a[0] == b[0]):
        return WRONG, f"{got.name}，原来是 {true.name}"
    shown = [v for hidden, text in part.labels if not hidden for v in _KINDS[b[0]][1](text, True)]
    if shown and not any(_same(v, b[1], b[0]) for v in shown):
        return ORIGINAL, f"标的是 {amount(shown[0], _KINDS[b[0]][2])}，型号却是 {amount(b[1], _KINDS[b[0]][2])} 的"
    if abs(a[1] - b[1]) > 0.011 * max(a[1], b[1]):
        return WRONG, f"值是 {amount(a[1], _KINDS[a[0]][2])}，原来是 {amount(b[1], _KINDS[b[0]][2])}"
    if got.size != true.size:
        if true.lands and misfit(need.lands, true) or fill._SIZE.search(need.package) and fill._size(need.lands, [need.package]) == got.size:
            return ORIGINAL, f"封装是 {need.package}，型号却是 {true.size} 的"
        return WRONG, f"尺寸是 {got.size}，原来是 {true.size}"
    tolerance, figure = [fill._tolerance(s, b[1]) for s in (got, true)], lambda name: [fill._figure(s.stated(name)) or 0 for s in (got, true)]
    grade = [fill._GRADES.get(fill._grade(s.stated("温度系数")), -1) for s in (got, true)]
    worse = [name for name, bad in (("精度", b[1] and tolerance[1] and (not tolerance[0] or tolerance[0] > tolerance[1] * 1.01)), ("耐压", b[0] == "C" and figure("额定电压")[0] < figure("额定电压")[1]),
                                    ("介质", b[0] == "C" and grade[0] < grade[1]), ("功率", b[0] == "R" and figure("功率")[0] < figure("功率")[1] * 0.95)) if bad]
    return (WORSE, "、".join(worse)) if worse else (AS_GOOD, "")


def measure(what: str, wanted: list[str], catalogue: Catalogue) -> list[dict]:
    cases = load_cases(ROOT / "tests" / "sheets.toml") | {c: k for c, k in load_cases().items() if c in ("C1", "C2", "C4")}  # C3 是写规则时用的，不算
    paths = [(c, str(k.pcbdoc_path(default_data_dir()))) for c, k in cases.items() if (not wanted or c in wanted) and k.pcbdoc_path(default_data_dir()).is_file()]
    rows = []
    with ProcessPoolExecutor(3) as pool:
        for case, board, design in pool.map(load, paths):
            if board is None or design is None:
                continue
            true = answers(what, board, design, catalogue)
            true |= {d: s for d, s in zip(true, map(catalogue.with_lands(true.values()).get, (s.number for s in true.values()))) if s}
            whole = {p.designator: p for p in drawn(design)}
            fill.drawn = lambda design, project=None: [hide(p, [p.models[0], true[p.designator].name] if what == "型号" else []) for p in drawn(design) if p.designator in true]
            try:
                found = fill.fill(board, design, catalogue)
            finally:
                fill.drawn = drawn
            if catalogue.trouble:
                sys.exit(catalogue.trouble)
            for n in found.needs:
                answer = true[n.designators[0]]
                kind, detail = compare(n, n.stock, answer, whole[n.designators[0]]) if n.stock else (OPEN, n.reason)
                rows.append({"case": case, "parts": n.designators, "label": n.label, "package": n.package, "result": kind, "detail": detail, "how": n.how, "remark": n.remark, "got": n.stock and n.stock.number, "answer": answer.number, "answer_name": answer.name,
                             "offered": any(o.number == answer.number or same_model(o.name, answer.name) for o in n.options), "need": n, "true": answer})
            if true:
                print(f"  {case}：{sum(len(n.designators) for n in found.needs)} 个器件，补上 {sum(len(n.designators) for n in found.filled)} 个", file=sys.stderr, flush=True)
    return rows


def table(rows: list[dict]) -> str:
    groups, parts = Counter(r["result"] for r in rows), Counter()
    for r in rows:
        parts[r["result"]] += len(r["parts"])
    lines = [f"{len({r['case'] for r in rows})} 块板子，{len(rows)} 组，{sum(parts.values())} 个器件", "", "| 结果 | 组 | 器件 |", "|---|---|---|"]
    lines += [f"| {k} | {groups[k]} | {parts[k]} |" for k in (SAME, AS_GOOD, WORSE, ORIGINAL, OTHER, WRONG, OPEN) if groups[k]]
    return "\n".join([*lines, "", f"没有补的 {groups[OPEN]} 组里，列出的候选中就有原来那个的 {sum(r['offered'] for r in rows if r['result'] == OPEN)} 组"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("编号", "型号"), help="藏起哪一样")
    parser.add_argument("cases", nargs="*", metavar="用例", help="只测这几块；不写就测全部下载好的")
    parser.add_argument("--out", type=Path, default=ROOT / "out" / "fill")
    options = parser.parse_args()
    options.out.mkdir(parents=True, exist_ok=True)
    with eda.Client() as app:
        rows = measure(options.what, [c.upper() for c in options.cases], Catalogue(app))
    (options.out / f"{options.what}.json").write_text(json.dumps([{k: v for k, v in r.items() if k not in ("need", "true")} for r in rows], ensure_ascii=False, indent=1), encoding="utf-8")
    print(table(rows))


if __name__ == "__main__":
    main()
