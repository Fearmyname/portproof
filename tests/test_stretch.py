"""扩展用例 S1、S2：读取结果与清单一致，与原厂文件逐层相减没有差别。数据约 80 MB，portproof fetch S1 S2 下载；没有下载的跳过，CI 里也不下载。"""

import pytest

from portproof.cases import check_expectations, default_data_dir, load_cases
from portproof.pcbdoc import FRAMING, read_pcbdoc
from portproof.precheck import load_sources, precheck

CASES = load_cases()


@pytest.mark.parametrize("name", [c.id for c in CASES.values() if c.role == "stretch"])
def test_the_big_boards_agree_with_their_factory_files(name):
    """S1 的内电层、S2 的底层阻焊，第一次跑的时候各有几处不同，都是我们读错了。"""
    case, data = CASES[name], default_data_dir()
    if not case.pcbdoc_path(data).is_file():
        pytest.skip(f"{name} 未下载，先运行 portproof fetch {name}")
    board = read_pcbdoc(case.pcbdoc_path(data))
    assert check_expectations(board, case.expect) == [] and board.warnings == []
    assert [s.name for s in board.storages if s.name in FRAMING and s.parsed != s.declared] == []
    report = precheck(board, load_sources(case.local_path(data, "gerber")))
    assert report.verdict == case.expect["precheck"] and all(c.status != "fail" for c in report.checks), [f"{c.title}：{c.summary}" for c in report.checks]
