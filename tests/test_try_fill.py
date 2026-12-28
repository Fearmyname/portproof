"""量补料号的脚本自己对不对：藏干净了没有，归类对不对。"""

import importlib.util
from dataclasses import replace
from pathlib import Path

from test_fill import drawn, pads, stock

from portproof import fill as f

_spec = importlib.util.spec_from_file_location("try_fill", Path(__file__).parents[1] / "tools" / "try_fill.py")
trial = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trial)


def test_the_answer_is_hidden_everywhere():
    part = drawn("R1", "10k RC0402FR-0710KL", description="RES 10K RC0402FR-0710KL 1%", models=["RC0402FR-0710KL"], library="RC0402FR-0710KL_1")
    gone = trial.hide(part, ["RC0402FR-0710KL"])
    assert gone.models == [] and "0710KL" not in str((gone.labels, gone.others, gone.description)) and gone.labels == [(False, "10k")] and gone.description == "RES 10K 1%"
    assert trial.hide(part, []).models == ["RC0402FR-0710KL"]  # 藏的是编号时，型号留着


def test_the_kinds_of_results():
    need = lambda how="value", size="0402", package="R0402": f.Need([drawn("R1", "10k")], pads(size), package, how=how)
    good, better, five, zero = stock("C1", "阻值:10kΩ;精度:±1%;功率:62.5mW"), stock("C2", "阻值:10kΩ;精度:±0.1%;功率:100mW"), stock("C3", "阻值:10kΩ;精度:±5%;功率:62.5mW"), stock("C4", "阻值:0Ω;精度:±5%", name="RC0402JR-070RL")
    kind = lambda got, true, n=need(), part=drawn("R1", "10k"): trial.compare(n, got, true, part)[0]
    assert [kind(good, good), kind(better, good), kind(five, good), kind(good, zero)] == [trial.SAME, trial.AS_GOOD, trial.WORSE, trial.ORIGINAL]
    assert kind(stock("C5", "阻值:11kΩ"), good) == trial.WRONG and kind(stock("C6", "", name="LM358DR"), stock("C7", "", name="NE5532DR"), need("model")) == trial.OTHER
    big = stock("C8", "阻值:10kΩ;精度:±1%;功率:62.5mW", "0805")
    assert kind(good, big) == trial.ORIGINAL and trial.compare(need(package="网络1"), good, replace(big, lands=()), drawn("R1", "10k"))[0] == trial.WRONG  # 焊盘、封装名说得清的，才算原设计的错


def test_the_table_adds_up():
    rows = [{"case": "X1", "parts": ["R1", "R2"], "result": trial.SAME, "offered": False}, {"case": "X2", "parts": ["R1"], "result": trial.OPEN, "offered": True}]
    assert trial.table(rows).splitlines()[0] == "2 块板子，2 组，3 个器件" and "| 和原来的一样 | 1 | 2 |" in trial.table(rows) and "没有补的 1 组里，列出的候选中就有原来那个的 1 组" in trial.table(rows)
