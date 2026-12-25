"""把一块板转换成嘉立创EDA 工程，在客户端里跑一遍 DRC，给每一条违规找出原因（指标 T6）。

    python tools/drc_reasons.py 板子.PcbDoc
    python tools/drc_reasons.py C1 C2 C3          # 用例编号，先用 portproof fetch 下载

做法：对违规里的两个对象，按 Altium 自己的规则表重新找一遍该用哪条、要求多少，再与客户端量到的距离比。
- 原设计就有：按原来的规则也不满足；或者本来就是孤立的铜皮、没有连上的网络、不合规则的线宽和过孔。
- 量法不同：器件间距，客户端按封装里全部图形的外框量，Altium 按三维模型量。
- 客户端查得更严：按原来的规则是满足的，嘉立创EDA 的规则分不了那么细。
- 说不清：上面几种都不是，要人来看。转换错了的会落在这里，或者表现为铜皮与原厂不同（见证书）。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from portproof import client as eda, eprj3, rules  # noqa: E402
from portproof.cases import default_data_dir, load_cases  # noqa: E402
from portproof.pcbdoc import read_pcbdoc  # noqa: E402
from portproof.scope import rules_of  # noqa: E402
from portproof.writer import convert  # noqa: E402

DESIGN, MEASURE, STRICT, UNCLEAR = "原设计就有", "量法不同", "客户端查得更严", "说不清"
ROWS = {"Track": rules.TRACK, "SMD Pad": rules.SMD, "TH Pad": rules.TH, "Via": rules.VIA, "Fill Region": rules.FILL, "Copper Region(Filled)": rules.COPPER, "Plane Zone": rules.COPPER, "Hole": rules.HOLE,
        "Board Outline": rules.OUTLINE, "Line": rules.LINE}
DRC = eda._OPEN + """
return (await eda.pcb_Drc.checkDetailed()).violations.map(v => [v.errorType, v.obj1Type || '', v.obj2Type || '', v.obj1 || '', v.obj2 || '', v.clearance ?? null, v.minDistance ?? null]);"""


def nets_of(documents) -> dict[str, str]:
    """图元编号 → 网络。"""
    found = {}
    for r in next(d for d in documents if d.doc_type == "PCB").records:
        if r.type == "PAD_NET":
            _, component, _, local = json.loads(r.id)
            found[component + local] = r.body["padNet"]
        elif r.body and "netName" in r.body:
            found[r.id] = r.body["netName"]
    return found


class Judge:
    """按 Altium 的规则表，两个对象之间要多少间距。"""

    def __init__(self, board) -> None:
        self.scopes, self.rules = rules.Scopes(board), rules_of(board, "Clearance")
        self.edge, self.plane = (next(iter(rules_of(board, kind)), None) for kind in ("BoardOutlineClearance", "PlaneClearance"))

    def needed(self, kinds: tuple[str, str], nets: tuple[str | None, str | None]) -> float | None:
        if "Plane Zone" in kinds:
            return rules._value(self.plane, "CLEARANCE") if self.plane else None
        if "Prohibited Region" in kinds:
            return 0.0
        a, b = (ROWS.get(k) for k in kinds)
        if a is None or b is None:
            return None
        body = lambda row: rules.VIA if row == rules.HOLE else row  # 孔归孔所在的过孔
        fits = lambda rule, one, other: self.scopes(rule.scope1, one[0], body(one[1])) and self.scopes(rule.scope2, other[0], body(other[1]))
        left, right = (nets[0], a), (nets[1], b)
        rule = next((r for r in self.rules if fits(r, left, right) or fits(r, right, left)), None)
        return rules._table(rule, self.edge)[max(a, b)][min(a, b)] if rule else None


def reason(judge: Judge, nets: dict[str, str], kind: str, a_type: str, b_type: str, a: str, b: str, needs: float | None, gap: float | None) -> str:
    """客户端给的距离以 10 mil 为单位。"""
    if kind == "Other Spacing" and "Device" in (a_type, b_type):
        return MEASURE
    if kind in ("No Connection", "Track Error", "Via Size", "Other Spacing"):  # 用的就是原设计的数
        return DESIGN
    if kind != "Safe Spacing" or gap is None:
        return UNCLEAR
    needed = judge.needed((a_type, b_type), (nets.get(a) or None, nets.get(b) or None))
    if gap <= 1e-6:  # 碰上了。贴着禁止区、板边是原来画的；两块铜相碰，要人来看是不是转换错了
        return DESIGN if {"Prohibited Region", "Board Outline"} & {a_type, b_type} else UNCLEAR
    if needed is None:
        return UNCLEAR
    return DESIGN if gap * 10 < needed - 1e-3 else STRICT


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("targets", nargs="+", metavar="文件或用例", help="PcbDoc 路径，或用例编号")
    parser.add_argument("--cases-file", type=Path, help="测试工程清单，默认 tests/cases.toml")
    args = parser.parse_args()
    cases, total = load_cases(args.cases_file), Counter()
    with eda.Client() as app:
        for target in args.targets:
            case = cases.get(target.upper())
            source = case.pcbdoc_path(default_data_dir()) if case else Path(target)
            if not source.is_file():
                raise SystemExit(f"找不到 {source}" + ("，先用 portproof fetch 下载" if case else ""))
            board = read_pcbdoc(source)
            conversion = convert(board)
            with eda.workspace() as temp:
                project = conversion.write(Path(temp))
                index = next(project.glob("*.eprj3"))
                nets = nets_of(eprj3.loads(next(project.glob("pcb/*.epcb2")).read_text(encoding="utf-8")))
                for attempt in (1, 2, 3):
                    try:
                        found = app.run(index, DRC)
                        break
                    except eda.WindowGone:
                        if attempt == 3:
                            raise
            judge = Judge(board)
            why = Counter((reason(judge, nets, *row), row[0], *sorted(row[1:3])) for row in found)
            total.update({k: sum(n for key, n in why.items() if key[0] == k) for k in (DESIGN, MEASURE, STRICT, UNCLEAR)})
            print(f"\n{target}：{len(found)} 条")
            for (k, kind, *objects), n in why.most_common():
                print(f"  {n:5}  {k}  {kind} {' 与 '.join(filter(None, objects))}")
    print("\n合计：" + "，".join(f"{k} {total[k]} 条" for k in (DESIGN, MEASURE, STRICT, UNCLEAR)))
    return 1 if total[UNCLEAR] else 0


if __name__ == "__main__":
    sys.exit(main())
