import types
import zipfile

from synthetic import (
    MIL,
    SAMPLE_BOTTOM,
    SAMPLE_HOLES,
    SAMPLE_OUTLINE,
    SAMPLE_TOP,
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
from portproof.ir import Vertex
from portproof.pcbdoc import read_compound
from portproof.precheck import align_points, load_sources, outline_bbox, precheck

OFFSET = (-300 * MIL, 250 * MIL)  # 制造文件的坐标原点与 PcbDoc 不同
BOARD = read_compound(CompoundFile(build_cfb(sample_pcbdoc())), "synthetic.PcbDoc")


def write_set(directory, *, holes=SAMPLE_HOLES, top=SAMPLE_TOP, bottom=SAMPLE_BOTTOM, outline=SAMPLE_OUTLINE, offset=OFFSET):
    directory.mkdir()
    (directory / "board-RoundHoles.TXT").write_text(excellon_text(holes, offset))
    (directory / "top.gbr").write_text(gerber_text(top, offset=offset, file_function="Copper,L1,Top,Signal"))
    (directory / "bottom.gbr").write_text(gerber_text(bottom, offset=offset, file_function="Copper,L4,Bot,Signal"))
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
    assert statuses(report) == {"drills": "pass", "pads_top": "pass", "pads_bottom": "pass", "copper": "pass", "openings": "skip", "outline": "pass"}
    assert report.drill_offset == report.gerber_offset == OFFSET
    drills = report.checks[0].details
    assert (drills["expected"], drills["matched"], drills["missing"], drills["extra"]) == (2, 2, 0, 0)
    assert report.to_dict()["drill_offset_mm"] == [-7.62, 6.35]


def test_moved_via_is_reported_on_every_layer(tmp_path):
    moved = (1505 * MIL, 500 * MIL)  # 过孔挪了 5 mil（0.127 mm），超出 0.01 mm 的容差
    holes = [(*moved, 12 * MIL, True), SAMPLE_HOLES[1]]
    top = SAMPLE_TOP[:3] + [(*moved, VIA_APERTURE)]
    bottom = [SAMPLE_BOTTOM[0], (*moved, VIA_APERTURE)]
    report = precheck(BOARD, load_sources(write_set(tmp_path / "gerber", holes=holes, top=top, bottom=bottom)))
    assert report.verdict == "fail"
    assert statuses(report) == {"drills": "fail", "pads_top": "fail", "pads_bottom": "fail", "copper": "pass", "openings": "skip", "outline": "pass"}
    drills = report.checks[0]
    assert (drills.details["missing"], drills.details["extra"]) == (1, 1)
    assert drills.examples[0].startswith("过孔 #1 (45.720, 6.350)")  # 坐标换算到制造文件的坐标系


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
    pads_top = report.checks[1]
    assert (pads_top.status, pads_top.details["shape_mismatch"]) == ("fail", 1)
    assert pads_top.examples == ["过孔 #1 (45.720, 6.350)：PcbDoc 为圆形 0.610 × 0.610 mm，Gerber 为圆形 0.762 × 0.762 mm"]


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
        z.writestr("out/board.GTL", gerber_text(SAMPLE_TOP, offset=OFFSET))
        z.writestr("out/board.GBL", gerber_text(SAMPLE_BOTTOM, offset=OFFSET))
        z.writestr("out/board.GKO", gerber_text(offset=OFFSET))  # 空的禁止布线层：没有图形，不算候选
        z.writestr("out/board.GM1", gerber_text(path=SAMPLE_OUTLINE, offset=OFFSET))
        z.writestr("out/board.GTO", "%FSLAX25Y25*%\nthis layer is not read*\n")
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
    assert statuses(report) == {"drills": "pass", "pads_top": "skip", "pads_bottom": "skip", "copper": "skip", "openings": "skip", "outline": "skip"}
    assert precheck(BOARD, None).verdict == "skip"


SQUARE = [(1000 * MIL, 300 * MIL), (1200 * MIL, 300 * MIL), (1200 * MIL, 500 * MIL), (1000 * MIL, 500 * MIL)]
HOLE = [(1050 * MIL, 350 * MIL), (1100 * MIL, 350 * MIL), (1100 * MIL, 400 * MIL), (1050 * MIL, 400 * MIL)]
NEIGHBOUR = [(1200 * MIL, 300 * MIL), (1300 * MIL, 300 * MIL), (1300 * MIL, 400 * MIL), (1200 * MIL, 400 * MIL)]


def board_with_regions(*records):
    streams = sample_pcbdoc(**storage("ShapeBasedRegions6", list(records)), **storage("Regions6", list(records)))
    return read_compound(CompoundFile(build_cfb(streams)), "regions.PcbDoc")


def copper_check(tmp_path, board, contours):
    folder = tmp_path / "gerber"
    folder.parent.mkdir(parents=True, exist_ok=True)
    write_set(folder)
    (folder / "top.gbr").write_text(
        gerber_text(SAMPLE_TOP, offset=OFFSET, file_function="Copper,L1,Top,Signal", regions=contours)
    )
    return check(precheck(board, load_sources(folder)), "copper")


def test_copper_regions_and_holes(tmp_path):
    board = board_with_regions(region_record(SQUARE, net=0, holes=[HOLE]), region_record(SQUARE, keepout=True))
    result = copper_check(tmp_path, board, [(SQUARE, True), (HOLE, False)])
    assert result.status == "pass" and result.details["holes"] == 1  # 禁止布线区域不要求出现在 Gerber 里
    result = copper_check(tmp_path / "missing", board, [(HOLE, False)])
    assert result.status == "fail" and result.details["missing"] == 1
    assert result.examples[0].startswith("顶层铜皮 (33.020, 1.270)–(38.100, 6.350)")  # 制造文件的坐标系


def test_touching_regions_merged_by_altium(tmp_path):
    board = board_with_regions(region_record(SQUARE, net=0), region_record(NEIGHBOUR, net=0))
    union = [(1000 * MIL, 300 * MIL), (1300 * MIL, 300 * MIL), (1300 * MIL, 400 * MIL), (1200 * MIL, 400 * MIL),
             (1200 * MIL, 500 * MIL), (1000 * MIL, 500 * MIL)]
    result = copper_check(tmp_path, board, [(union, True)])
    assert result.status == "pass" and "2 块被 Altium 合并成 1 个轮廓" in result.summary


def test_align_points_finds_the_shift():
    ref = [(0, 0), (1000, 0), (0, 2500), (777, 333)]
    moved = [(x - 40, y + 70) for x, y in ref[::-1]]  # 顺序打乱，整体平移
    assert align_points(ref, moved, 10) == (40, -70)
    assert align_points([], moved) is None


def test_outline_bbox_includes_arc_extremes():
    # 两个顶点之间是一段半圆（圆心 (0, 0)，半径 10，0° 到 180°），最高点 y = 10 不是顶点
    board = types.SimpleNamespace(outline=[Vertex(10, 0), Vertex(-10, 0, True, 0, 0, 10, 0.0, 180.0)])
    assert outline_bbox(board) == (-10, 0, 10, 10)


def test_drill_file_repeated_inside_another_is_ignored(tmp_path):
    """嘉立创EDA 除了总的钻孔文件，还单独导出一份只有过孔的，里面的孔是重复的。"""
    (tmp_path / "all.drl").write_text(excellon_text(SAMPLE_HOLES), encoding="utf-8")
    (tmp_path / "vias.drl").write_text(excellon_text(SAMPLE_HOLES[:1]), encoding="utf-8")
    sources = load_sources(tmp_path)
    assert [d.name for d in sources.drills] == ["all.drl"]
    assert any("vias.drl：1 个孔都已包含在 all.drl 里" in w for w in sources.warnings)
    (tmp_path / "vias.drl").write_text(excellon_text([(123 * MIL, 456 * MIL, 12 * MIL, True)]), encoding="utf-8")
    assert len(load_sources(tmp_path).drills) == 2  # 孔不重复的文件要保留
