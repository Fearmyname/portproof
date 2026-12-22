import pytest

from portproof.scope import ScopeError, Subject, matches

VIA = Subject("via", "GND", None, None, frozenset({"All Nets", "Power"}))
PAD = Subject("pad", "VCC", "MH1", "HOLE_3MM", frozenset({"All Nets"}))


@pytest.mark.parametrize("expression, via, pad", [
    ("All", True, True),
    ("", True, True),
    ("IsVIA", True, False),
    ("InNet('gnd')", True, False),  # 名称不分大小写
    ("InNetClass('Power')", True, False),
    ("InComponent('MH1') OR InComponent('MH2')", False, True),
    ("(HasFootprint('HOLE_3MM') AND InNet('GND')) OR IsVia", True, False),
    ("NOT IsVia AND InNet('VCC')", False, True),
    ("IsPad OR IsVia AND InNet('VCC')", False, True),  # AND 先于 OR
])
def test_expressions(expression, via, pad):
    assert (matches(expression, VIA), matches(expression, PAD)) == (via, pad)


@pytest.mark.parametrize("expression", ["WithinRoom('Room1')", "IsPad OR WithinRoom('Room1')", "InNet", "All('x')", "(All", "InNet('A') InNet('B')", "HoleSize > 10"])
def test_unsupported_expressions_are_errors(expression):
    """不能当成“不匹配”悄悄跳过，哪怕前半句已经成立。"""
    with pytest.raises(ScopeError):
        matches(expression, PAD)
