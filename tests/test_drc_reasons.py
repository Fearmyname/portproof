"""DRC 违规归因的脚本（tools/drc_reasons.py）：同一条违规，按原设计的规则该怎么说。"""

import sys
from dataclasses import replace
from pathlib import Path

import pytest
from test_rules import board, clearance, rule
from test_writer import track

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import drc_reasons as tool  # noqa: E402

NETS = {"p": "D_P", "n": "D_N", "g": "GND", "h": "HV"}


@pytest.mark.parametrize("violation, expected", [
    (("Safe Spacing", "Track", "Track", "p", "h", 1.0, 0.5), tool.DESIGN),  # 要求 10 mil，只有 5 mil
    (("Safe Spacing", "Via", "Track", "g", "p", 2.4, 1.2), tool.STRICT),  # 原设计允许 GND 的过孔近到 8 mil
    (("Safe Spacing", "Hole", "Track", "g", "p", 2.4, 1.2), tool.STRICT),  # 孔跟着它的过孔算
    (("Safe Spacing", "Hole", "Plane Zone", "p", "g", 1.0, 0.95), tool.STRICT),  # 内电层另有规则，9 mil
    (("Safe Spacing", "Hole", "Plane Zone", "p", "g", 1.0, 0.85), tool.DESIGN),
    (("Safe Spacing", "Prohibited Region", "Track", "x", "p", 0, 0), tool.DESIGN),
    (("Safe Spacing", "Track", "Track", "p", "g", 1.0, 0), tool.UNCLEAR),  # 两个网络的铜相碰，不能说是原设计的
    (("Other Spacing", "Device", "Device", "a", "b", 1.0, 0), tool.MEASURE),
    (("Via Size", "", "", "g", "", None, None), tool.DESIGN),
    (("Net Length Range", "", "", "", "", None, None), tool.DESIGN),
    (("Safe Spacing", "Text", "Text", "x", "y", 1.0, 0.5), tool.STRICT),  # 两段都没有网络的字
    (("Safe Spacing", "Text", "Track", "x", "p", 1.0, 0.5), tool.DESIGN),
    (("Safe Spacing", "Text", "Copper Region(Filled)", "x", "g", 1.0, 0), tool.MEASURE),  # 客户端按整行字的外框量
    (("Safe Spacing", "SMD Pad", "Slot Region", "p", "", 1.0, 0.5), tool.DESIGN),
    (("Safe Spacing", "Slot Region", "Slot Region", "", "", 1.0, 0), tool.DESIGN),
    (("Differential Pair Error", "Track", "Track", "p", "g", 1.0, 0.5), tool.UNCLEAR),  # 不是一对
    (("Differential Pair Error", "Track", "Track", "p", "n", 1.0, 0.5), tool.DESIGN),
    (("Differential Pair Error", "", "", "", "", None, None), tool.DESIGN),  # 两根线的长度差超了
])
def test_each_violation_gets_a_reason(violation, expected):
    judge = tool.Judge(board(clearance("Return", 1, 8, "InNet('D_*')", "InNet('GND') And IsVia"), clearance("Clearance", 2, 10), rule("PlaneClearance", "Plane", 1, CLEARANCE="9mil"), planes=True, pairs=[("USB", "D_P", "D_N")]))
    assert tool.reason(judge, NETS, *violation) == expected


def test_copper_without_a_net_that_always_lay_on_a_net_is_the_designers():
    """加测 X47：GND 焊盘里的散热过孔没有写网络。原设计里没有碰着的，照样要人来看。"""
    made = replace(board(clearance("Clearance", 1, 10)), tracks=[track(0, 0, 1, (0, 0), (100, 0), 8), track(1, 5, 1, (0, 50), (100, 50), 8), track(2, None, 1, (50, 0), (50, 20), 8)])
    judge = tool.Judge(made)
    assert [tool.reason(judge, {"g": "GND", "a": "A", "x": ""}, "Safe Spacing", "Track", "Via", one, "x", 1.0, 0) for one in "ga"] == [tool.DESIGN, tool.UNCLEAR]
