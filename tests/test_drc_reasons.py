"""DRC 违规归因的脚本（tools/drc_reasons.py）：同一条违规，按原设计的规则该怎么说。"""

import sys
from pathlib import Path

import pytest
from test_rules import board, clearance, rule

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import drc_reasons as tool  # noqa: E402

NETS = {"p": "D_P", "g": "GND", "h": "HV"}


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
    (("Differential Pair Error", "Track", "Track", "p", "g", 1.0, 0.5), tool.UNCLEAR),
])
def test_each_violation_gets_a_reason(violation, expected):
    judge = tool.Judge(board(clearance("Return", 1, 8, "InNet('D_*')", "InNet('GND') And IsVia"), clearance("Clearance", 2, 10), rule("PlaneClearance", "Plane", 1, CLEARANCE="9mil"), planes=True))
    assert tool.reason(judge, NETS, *violation) == expected
