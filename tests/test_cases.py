"""在真实工程 C1–C4 上核对读取器和写入器。数据按 tests/cases.toml 下载：portproof fetch；未下载的用例跳过。"""

import functools
import os

import pytest

from portproof import eprj3, readback
from portproof.cases import check_expectations, default_data_dir, load_cases
from portproof.cli import main
from portproof.ir import BOTTOM_LAYER, TOP_LAYER
from portproof.pcbdoc import FRAMING, read_pcbdoc
from portproof.precheck import load_sources, precheck
from portproof.writer import convert

CASES = load_cases()
CORE = [c.id for c in CASES.values() if c.role == "core"]


@functools.cache
def _read(case_id):
    return read_pcbdoc(CASES[case_id].pcbdoc_path(default_data_dir()))


@pytest.fixture(params=CORE)
def case_board(request):
    case = CASES[request.param]
    if not case.pcbdoc_path(default_data_dir()).is_file():
        message = f"{case.id} 未下载，先运行 portproof fetch {case.id}"
        if os.environ.get("PORTPROOF_REQUIRE_CASES"):  # CI 里设置：缺数据算失败，不能悄悄跳过
            pytest.fail(message)
        pytest.skip(message)
    return case, _read(case.id)


def test_matches_manifest_expectations(case_board):
    case, board = case_board
    assert check_expectations(board, case.expect) == []


def test_record_counts_match_headers(case_board):
    _, board = case_board
    framed = [s for s in board.storages if s.name in FRAMING]
    mismatched = [(s.name, s.declared, s.parsed) for s in framed if s.parsed != s.declared]
    assert framed and mismatched == []
    assert board.warnings == []


def test_netlist_is_self_consistent(case_board):
    _, board = case_board
    assert board.pin_conflicts() == {}
    assert {p.net for p in board.pads if p.net is not None} == set(range(len(board.nets)))  # 每个网络都连着焊盘
    assert all((v.layer_start, v.layer_end) == (TOP_LAYER, BOTTOM_LAYER) for v in board.vias)  # 核心用例只有通孔


def test_classes_and_pairs_cross_check(case_board):
    _, board = case_board
    # Altium 自动维护的“板内器件”类用的是板上的位号，应该和读出的位号完全一致
    inside = next(c for c in board.classes if c.name == "Inside Board Components")
    assert set(inside.members) == {c.designator for c in board.components}
    nets = {n.name for n in board.nets}
    assert all(set(c.members) <= nets for c in board.classes_of("net"))
    assert all(d.positive is not None and d.negative is not None for d in board.diff_pairs)


def test_texts_come_from_utf16_copy(case_board):
    _, board = case_board
    assert board.texts and all(t.source == "unicode" for t in board.texts)


def test_inspect_command(case_board, capsys):
    case, _ = case_board
    assert main(["inspect", case.id]) == 0
    assert f"与 tests/cases.toml 中 {case.id} 的预期全部一致" in capsys.readouterr().out


def test_source_precheck(case_board):
    case, board = case_board
    gerber = case.local_path(default_data_dir(), "gerber")
    report = precheck(board, load_sources(gerber) if gerber.exists() else None)
    assert report.verdict == case.expect["precheck"], [f"{c.title}：{c.summary}" for c in report.checks]


def test_converts_to_eprj3_with_exact_readback(case_board):
    """写出的 .epcb2 自查无问题；按写入器的放置约定回读，焊盘级网表与源文件逐个一致，焊盘位置偏差不到 0.001 mil。"""
    _, board = case_board
    conv = convert(board, ms=1_700_000_000_000)
    docs = eprj3.loads(conv.files[f"pcb/{conv.pcb_title}.epcb2"])
    assert eprj3.check(docs) == []
    cmp = readback.compare(board, docs)
    assert cmp.ok, (cmp.net_diffs[:5], cmp.pads_missing, cmp.worst_offset)
