import math
import types
import zipfile
from collections import Counter
from dataclasses import replace

import pytest

from synthetic import (
    MIL,
    SAMPLE_BOTTOM,
    SAMPLE_BOTTOM_STROKES,
    SAMPLE_HOLES,
    SAMPLE_OUTLINE,
    SAMPLE_TOP,
    SAMPLE_TOP_STROKES,
    VIA_APERTURE,
    build_cfb,
    excellon_text,
    gerber_text,
    pad_record,
    pad_sub6,
    region_record,
    sample_pcbdoc,
    storage,
)

from portproof.cfb import CompoundFile
from portproof.connectivity import holes_from_drills
from portproof.ir import Layer, Vertex, Via, signed_sweep
from portproof.pcbdoc import read_compound
from portproof.precheck import align_points, drill_layers, load_sources, outline_bbox, precheck

OFFSET = (-300 * MIL, 250 * MIL)  # 制造文件的坐标原点与 PcbDoc 不同
BOARD = read_compound(CompoundFile(build_cfb(sample_pcbdoc())), "synthetic.PcbDoc")


def write_set(directory, *, holes=SAMPLE_HOLES, top=SAMPLE_TOP, bottom=SAMPLE_BOTTOM, outline=SAMPLE_OUTLINE, offset=OFFSET, regions=()):
    directory.mkdir()
    (directory / "board-RoundHoles.TXT").write_text(excellon_text(holes, offset))
    (directory / "top.gbr").write_text(gerber_text(top, offset=offset, file_function="Copper,L1,Top,Signal", regions=regions, strokes=SAMPLE_TOP_STROKES))
    (directory / "bottom.gbr").write_text(gerber_text(bottom, offset=offset, file_function="Copper,L3,Bot,Signal", strokes=SAMPLE_BOTTOM_STROKES))
    (directory / "profile.gbr").write_text(gerber_text(path=outline, offset=offset, file_function="Profile,NP"))
    (directory / "board.DRR").write_text("drill report, not a drill file\n")
    return directory


def statuses(report):
    return {c.key: c.status for c in report.checks}


def check(report, key):
    return next(c for c in report.checks if c.key == key)


def test_consistent_files_pass(tmp_path):
    report = precheck(BOARD, load_sources(write_set(tmp_path / "gerber")))
    assert report.verdict == "pass"
    assert statuses(report) == {"drills": "pass", "copper": "pass", "openings": "skip", "silk": "skip", "outline": "pass"}
    assert check(report, "copper").details == {"layers": 2, "differences": 0, "area_mm2": 0, "trifles": 0, "chords": 0, "drilled": 0, "letters": 0, "rings": 0, "absent": []}
    assert report.drill_offset == report.gerber_offset == OFFSET
    drills = report.checks[0].details
    assert (drills["expected"], drills["matched"], drills["missing"], drills["extra"]) == (2, 2, 0, 0)
    assert report.to_dict()["drill_offset_mm"] == [-7.62, 6.35]


def test_moved_via_is_reported_in_drills_and_copper(tmp_path):
    moved = (1505 * MIL, 500 * MIL)  # 过孔挪了 5 mil（0.127 mm），超出 0.01 mm 的容差
    holes = [(*moved, 12 * MIL, True), SAMPLE_HOLES[1]]
    top = SAMPLE_TOP[:3] + [(*moved, VIA_APERTURE)]
    bottom = [SAMPLE_BOTTOM[0], (*moved, VIA_APERTURE)]
    report = precheck(BOARD, load_sources(write_set(tmp_path / "gerber", holes=holes, top=top, bottom=bottom)))
    assert report.verdict == "fail"
    assert statuses(report) == {"drills": "fail", "copper": "fail", "openings": "skip", "silk": "skip", "outline": "pass"}
    copper = check(report, "copper")
    assert copper.details["differences"] == 4  # 顶层、底层各有一处多出来、一处少掉的月牙
    assert any("过孔 #1" in e and "原厂文件少了" in e for e in copper.examples)
    drills = report.checks[0]
    assert (drills.details["missing"], drills.details["extra"]) == (1, 1)
    assert drills.examples[0].startswith("过孔 #1 (45.720, 6.350)")  # 坐标换算到制造文件的坐标系


def test_more_copper_layers_than_the_board_is_another_version(tmp_path):
    folder = write_set(tmp_path / "gerber")
    (folder / "bottom.gbr").write_text((folder / "bottom.gbr").read_text().replace("Copper,L3,Bot", "Copper,L4,Bot"))
    report = precheck(BOARD, load_sources(folder))
    assert report.verdict == "fail"
    assert "原厂文件有 4 层铜，PcbDoc 有 3 层" in check(report, "copper").summary


def test_diameter_and_plating_mismatch(tmp_path):
    holes = [(1500 * MIL, 500 * MIL, 13 * MIL, True), (100 * MIL, 100 * MIL, 100 * MIL, False)]
    report = precheck(BOARD, load_sources(write_set(tmp_path / "gerber", holes=holes)))
    drills = report.checks[0]
    assert drills.status == "fail"
    assert (drills.details["diameter_mismatch"], drills.details["plating_mismatch"]) == (1, 1)
    assert any("钻孔文件为 0.330 mm" in e for e in drills.examples)


def test_wrong_via_size_is_a_shape_difference(tmp_path):
    top = SAMPLE_TOP[:3] + [(1500 * MIL, 500 * MIL, "C,0.03000")]  # 过孔直径 24 mil，Gerber 写成 30 mil
    report = precheck(BOARD, load_sources(write_set(tmp_path / "gerber", top=top)))
    copper = check(report, "copper")
    assert (copper.status, copper.details["differences"]) == ("fail", 1)
    assert copper.examples[0].startswith("第 1 层 Top (") and copper.examples[0].endswith("mm²，在过孔 #1") and "原厂文件多出" in copper.examples[0]
    assert copper.details["area_mm2"] == pytest.approx(math.pi / 4 * (0.762**2 - 0.6596**2), abs=0.001)  # 先放宽 25 µm 再减


def test_slot_length_is_compared(tmp_path):
    slot = pad_record("1", net=0, component=0, x=500 * MIL, y=500 * MIL, hole=20 * MIL, layer=74, shape=1,
                      size=(40 * MIL, 80 * MIL), rotation=0.0, sub6=pad_sub6(hole_shape=2, slot_length=60 * MIL))
    board = read_compound(CompoundFile(build_cfb(sample_pcbdoc(**storage("Pads6", [slot])))), "slot.PcbDoc")
    assert (board.pads[0].hole_shape, board.pads[0].slot_length) == ("slot", 60 * MIL)

    def drills(length_mil):  # G85 槽孔：两端圆心相距 (槽长 - 槽宽)
        half = (length_mil - 20) / 2 / 1000
        return ("M48\nINCH,TZ\n;TYPE=PLATED\nT1C0.0200\nT2C0.0120\n%\nT01\n"
                f"X{0.5:.4f}Y{0.5 - half:.4f}G85X{0.5:.4f}Y{0.5 + half:.4f}\nT02\nX1.5000Y0.5000\nM30\n")

    for length, status in ((60, "pass"), (70, "fail")):
        folder = tmp_path / f"slot{length}"
        folder.mkdir()
        (folder / "board.TXT").write_text(drills(length))
        check = precheck(board, load_sources(folder)).checks[0]
        assert check.status == status, check.summary
    assert check.details["slot_mismatch"] == 1
    assert "PcbDoc 为长 1.524 mm 的槽孔，钻孔文件为长 1.778 mm 的槽孔" in check.examples[0]


def test_profile_of_another_size_fails(tmp_path):
    outline = [(0, 0), (2000 * MIL, 0), (2000 * MIL, 900 * MIL), (0, 900 * MIL), (0, 0)]
    report = precheck(BOARD, load_sources(write_set(tmp_path / "gerber", outline=outline)))
    assert statuses(report)["outline"] == "fail"


def test_altium_names_inside_zip(tmp_path):
    archive = tmp_path / "outputs.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("out/board.TXT", excellon_text(SAMPLE_HOLES, OFFSET, zeros="TZ", digits=(2, 4)))
        z.writestr("out/board.GTL", gerber_text(SAMPLE_TOP, offset=OFFSET, strokes=SAMPLE_TOP_STROKES))
        z.writestr("out/board.GBL", gerber_text(SAMPLE_BOTTOM, offset=OFFSET, strokes=SAMPLE_BOTTOM_STROKES))
        z.writestr("out/board.GKO", gerber_text(offset=OFFSET))  # 空的禁止布线层：没有图形，不算候选
        z.writestr("out/board.GM1", gerber_text(path=SAMPLE_OUTLINE, offset=OFFSET))
        z.writestr("out/board.GTO", gerber_text(offset=OFFSET))
    sources = load_sources(archive)
    assert [layer.name for layer in sources.outlines] == ["board.GM1"]
    report = precheck(BOARD, sources)
    assert report.verdict == "pass"
    assert "board.GM1" in check(report, "outline").summary


def test_partial_sets_and_missing_sources(tmp_path):
    only_drills = tmp_path / "drills"
    only_drills.mkdir()
    (only_drills / "board.TXT").write_text(excellon_text(SAMPLE_HOLES))
    report = precheck(BOARD, load_sources(only_drills))
    assert report.verdict == "pass"
    assert statuses(report) == {"drills": "pass", "copper": "skip", "openings": "skip", "silk": "skip", "outline": "skip"}
    assert precheck(BOARD, None).verdict == "skip"


SQUARE = [(1000 * MIL, 300 * MIL), (1200 * MIL, 300 * MIL), (1200 * MIL, 500 * MIL), (1000 * MIL, 500 * MIL)]
HOLE = [(1050 * MIL, 350 * MIL), (1100 * MIL, 350 * MIL), (1100 * MIL, 400 * MIL), (1050 * MIL, 400 * MIL)]
NEIGHBOUR = [(1200 * MIL, 300 * MIL), (1300 * MIL, 300 * MIL), (1300 * MIL, 400 * MIL), (1200 * MIL, 400 * MIL)]


def board_with_regions(*records):
    streams = sample_pcbdoc(**storage("ShapeBasedRegions6", list(records)), **storage("Regions6", list(records)))
    return read_compound(CompoundFile(build_cfb(streams)), "regions.PcbDoc")


def copper_check(tmp_path, board, contours):
    tmp_path.mkdir(exist_ok=True)
    return check(precheck(board, load_sources(write_set(tmp_path / "gerber", regions=contours))), "copper")


def test_copper_regions_and_holes(tmp_path):
    board = board_with_regions(region_record(SQUARE, net=0, holes=[HOLE]), region_record(SQUARE, keepout=True))
    result = copper_check(tmp_path, board, [(SQUARE, True), (HOLE, False)])
    assert result.status == "pass"  # 禁止布线区域不要求出现在 Gerber 里
    result = copper_check(tmp_path / "missing", board, [])
    assert result.status == "fail" and result.details["differences"] == 1
    assert "原厂文件少了" in result.examples[0] and result.examples[0].endswith("在铜皮 #1")
    result = copper_check(tmp_path / "filled", board, [(SQUARE, True)])  # 孔被填上了
    assert result.details["differences"] == 1 and "原厂文件多出" in result.examples[0]


def test_touching_regions_merged_by_altium(tmp_path):
    board = board_with_regions(region_record(SQUARE, net=0), region_record(NEIGHBOUR, net=0))
    union = [(1000 * MIL, 300 * MIL), (1300 * MIL, 300 * MIL), (1300 * MIL, 400 * MIL), (1200 * MIL, 400 * MIL),
             (1200 * MIL, 500 * MIL), (1000 * MIL, 500 * MIL)]
    assert copper_check(tmp_path, board, [(union, True)]).status == "pass"


def test_align_points_finds_the_shift():
    ref = [(0, 0), (1000, 0), (0, 2500), (777, 333)]
    moved = [(x - 40, y + 70) for x, y in ref[::-1]]  # 顺序打乱，整体平移
    assert align_points(ref, moved, 10) == (40, -70)
    assert align_points([], moved) is None


def test_outline_bbox_includes_arc_extremes():
    # 两个顶点之间是一段半圆（圆心 (0, 0)，半径 10，0° 到 180°），最高点 y = 10 不是顶点
    board = types.SimpleNamespace(outline=[Vertex(10, 0), Vertex(-10, 0, True, 0, 0, 10, 0.0, 180.0)])
    assert outline_bbox(board) == (-10, 0, 10, 10)


def test_half_circles_go_the_right_way_round():
    """正好半圆时，顺着走和倒着走扫过的角一样大，要看顶点在圆弧的起点还是终点（盲测 19、24 号）。"""
    right, left = Vertex(10, 0, True, 0, 0, 10, 0.0, 180.0), Vertex(-10, 0)
    assert signed_sweep(right, left) == pytest.approx(180)  # 从起点出发，逆时针，经过上面
    assert signed_sweep(replace(right, start_angle=180.0, end_angle=360.0), left) == pytest.approx(-180)  # 从终点出发，顺时针，经过下面
    top = Vertex(0, 10, True, 0, 0, 10, 270.0, 90.0)
    assert signed_sweep(top, Vertex(0, -10)) == pytest.approx(-180) and signed_sweep(replace(top, start_angle=90.0, end_angle=270.0), Vertex(0, -10)) == pytest.approx(180)
    # 不是半圆的照旧：四分之三圆和四分之一圆
    assert signed_sweep(Vertex(10, 0, True, 0, 0, 10, 0.0, 90.0), Vertex(0, 10)) == pytest.approx(90)
    assert signed_sweep(Vertex(10, 0, True, 0, 0, 10, 90.0, 360.0), Vertex(0, 10)) == pytest.approx(-270)


def test_drill_file_repeated_inside_another_is_ignored(tmp_path):
    """嘉立创EDA 除了总的钻孔文件，还单独导出一份只有过孔的，里面的孔是重复的。"""
    (tmp_path / "all.drl").write_text(excellon_text(SAMPLE_HOLES), encoding="utf-8")
    (tmp_path / "vias.drl").write_text(excellon_text(SAMPLE_HOLES[:1]), encoding="utf-8")
    sources = load_sources(tmp_path)
    assert [d.name for d in sources.drills] == ["all.drl"]
    assert any("vias.drl：1 个孔都已包含在 all.drl 里" in w for w in sources.warnings)
    (tmp_path / "vias.drl").write_text(excellon_text([(123 * MIL, 456 * MIL, 12 * MIL, True)]), encoding="utf-8")
    assert len(load_sources(tmp_path).drills) == 2  # 孔不重复的文件要保留


def test_a_second_set_of_drill_files_with_other_digits_is_ignored(tmp_path):
    """加测 X1：输出文件夹里有两份，一份把镀铜和不镀铜的分开，小数位也不同，坐标和孔径的末位对不上。"""
    odd = lambda value: value + round(0.37 * MIL)
    holes = [(odd(x), odd(y), odd(d), plated) for x, y, d, plated in SAMPLE_HOLES] + [(odd(555 * MIL), odd(444 * MIL), 125 * MIL, False)]
    (tmp_path / "b-RoundHoles.TXT").write_text(excellon_text(holes, digits=(2, 4)), encoding="utf-8")
    for name, plated in (("b-RoundHoles-Plated.TXT", True), ("b-RoundHoles-NonPlated.TXT", False)):
        (tmp_path / name).write_text(excellon_text([h for h in holes if h[3] == plated]), encoding="utf-8")
    sources = load_sources(tmp_path)
    assert [d.name for d in sources.drills] == ["b-RoundHoles.TXT"] and len(sources.drills[0].hits) == len(holes)
    (tmp_path / "b-RoundHoles-Plated.TXT").write_text(excellon_text([(x + round(0.5 * MIL), *rest) for x, *rest in holes if rest[-1]]), encoding="utf-8")
    assert len(load_sources(tmp_path).drills) == 2  # 挪开 0.5 mil 就不是同一批孔


def test_drill_files_left_over_from_an_earlier_output_are_ignored(tmp_path):
    """加测 X1：以前输出的钻孔文件留在文件夹里，坐标原点也不同。钻孔报告里列着最后一次输出了哪几个。"""
    folder = write_set(tmp_path / "gerber")
    (folder / "board-RoundHoles.TXT").rename(folder / "电机-RoundHoles-Plated.TXT")
    (folder / "电机-RoundHoles.TXT").write_text(excellon_text(SAMPLE_HOLES, (OFFSET[0] + 1000 * MIL, OFFSET[1])))
    assert check(precheck(BOARD, load_sources(folder)), "drills").details["extra"] == len(SAMPLE_HOLES)
    report = "Layer Pair : Top Layer to Bottom Layer\r\nASCII Plated RoundHoles File : {}\r\nEIA File   : 电机.DRL\r\n"
    (folder / "board.DRR").write_bytes(report.format("电机-RoundHoles-Plated.TXT").encode("gbk"))
    sources = load_sources(folder)
    assert [d.name for d in sources.drills] == ["电机-RoundHoles-Plated.TXT"] and any("电机-RoundHoles.TXT 不在钻孔报告" in w for w in sources.warnings)
    assert precheck(BOARD, sources).verdict == "pass"
    (folder / "board.DRR").write_bytes(report.format("别的板子.TXT").encode("gbk"))
    assert len(load_sources(folder).drills) == 2  # 报告列出的文件不在这里，就不知道它说的是不是这一套


STACKED = [(700 * MIL, 300 * MIL, 4 * MIL, True)]  # 三种过孔叠在同一个位置


def hdi_board():
    """四层板：两个通孔，一处叠着的盲孔、埋孔，另有一个单独的盲孔。"""
    layers = [Layer(1, "Top", False, 1), Layer(5, "In1", False, 1), Layer(3, "In2", False, 1), Layer(32, "Bottom", False, 1)]  # 编号不按顺序，和盲测 D38 一样
    spots = [(100, 100, 12, ()), (900, 800, 12, ()), (700, 300, 4, (1, 5)), (700, 300, 4, (5, 3)), (700, 300, 4, (3, 32)), (300, 650, 4, (1, 5))]
    vias = [Via(k, 0, x * MIL, y * MIL, 20 * MIL, hole * MIL, *((span[0], span[-1]) if span else (1, 32)), layers=span) for k, (x, y, hole, span) in enumerate(spots)]
    return replace(BOARD, layers=layers, pads=[], vias=vias)


THROUGH, BLIND = [(100 * MIL, 100 * MIL, 12 * MIL, True), (900 * MIL, 800 * MIL, 12 * MIL, True)], [*STACKED, (300 * MIL, 650 * MIL, 4 * MIL, True)]


@pytest.mark.parametrize("names", [("b.TXT", "b.TX1", "b.TX2", "b.TX3"), ("Drill_PTH_Through.DRL", "Drill_PTH_Top_to_Inner1.DRL", "Drill_PTH_Inner1_to_Inner2.DRL", "Drill_PTH_Inner2_to_Bottom.DRL")])
def test_every_pair_of_layers_has_its_own_drill_file(tmp_path, names):
    """叠在一起的盲孔、埋孔，几个文件里的坐标完全相同，那不是重复的文件。"""
    board = hdi_board()
    for name, holes in zip(names, (THROUGH, BLIND, STACKED, STACKED)):
        (tmp_path / name).write_text(excellon_text(holes, OFFSET))
    sources = load_sources(tmp_path)
    layers = dict(zip([d.name for d in sources.drills], drill_layers(board, sources, OFFSET)))
    assert layers[names[0]] == () and layers[names[1]] == (1, 5) and {layers[n] for n in names[2:]} == {(5, 3), (3, 32)}
    result = precheck(board, sources).checks[0]
    assert (result.status, result.details["expected"], result.details["actual"]) == ("pass", 6, 6)
    assert Counter(h.layers for h in holes_from_drills(board, sources, OFFSET)) == Counter({(): 2, (1, 5): 2, (5, 3): 1, (3, 32): 1})
    if names[1].startswith("Drill"):  # 文件名写着起止层的，照它说的对，钻错了层要报出来
        (tmp_path / names[1]).rename(tmp_path / "Drill_PTH_Top_to_Inner2.DRL")
        wrong = precheck(board, load_sources(tmp_path)).checks[0]
        assert wrong.status == "fail" and wrong.details["extra"] == 2


def test_blind_holes_without_a_drill_file_are_not_compared(tmp_path):
    """盲测 D38 的仓库里只有通孔的钻孔文件。"""
    (tmp_path / "b.TXT").write_text(excellon_text(THROUGH, OFFSET))
    result = precheck(hdi_board(), load_sources(tmp_path)).checks[0]
    assert result.status == "pass" and "另有 4 个盲孔、埋孔，原厂文件里没有它们的钻孔文件，没有比" in result.summary
    assert precheck(replace(hdi_board(), vias=hdi_board().vias[:1]), load_sources(tmp_path)).checks[0].status == "fail"


def test_a_rectangular_hole_is_a_slot_in_the_drill_file(tmp_path):
    """长方孔也是用铣刀走一条槽（盲测 D22）。"""
    record = pad_record("1", net=0, component=0, x=500 * MIL, y=500 * MIL, hole=60 * MIL, layer=74, shape=1, size=(90 * MIL, 90 * MIL), rotation=0.0, sub6=pad_sub6(hole_shape=1, slot_length=20 * MIL))
    board = read_compound(CompoundFile(build_cfb(sample_pcbdoc(**storage("Pads6", [record])))), "rect.PcbDoc")
    (tmp_path / "board.TXT").write_text("M48\nINCH,TZ\n;TYPE=PLATED\nT1C0.0200\nT2C0.0120\n%\nT01\nX0.5000Y0.4800G85X0.5000Y0.5200\nT02\nX1.5000Y0.5000\nM30\n")
    assert precheck(board, load_sources(tmp_path)).checks[0].status == "pass"
