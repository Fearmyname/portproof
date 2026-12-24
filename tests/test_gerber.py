import pytest

from portproof.gerber import GerberError, aperture_shape, is_gerber, parse_gerber
from portproof.ir import from_inch, from_mm


@pytest.mark.parametrize("header, x", [("FSLAX23Y23", "1500"), ("FSAX23Y23", "01500"), ("FSDAX23Y23", "01500"), ("FSTAX23Y23", "015")])
def test_which_zeros_are_left_out(header, x):
    """Altium 16 的文件不写省略哪一头的零，意思是都没有省略（盲测 14 号）。"""
    layer = parse_gerber(f"%{header}*%\n%MOIN*%\n%ADD10C,0.01*%\nD10*\nX{x}Y{x}D03*\nM02*\n")
    assert [(f.x, f.y) for f in layer.flashes] == [(from_inch(1.5), from_inch(1.5))]

# C1 的写法：RS-274X，英寸，2.5 格式，省略前导零
RS274X = """\
G04 Layer: Mechanical 1*
%FSLAX25Y25*%
%MOIN*%
G70*
G01*
G75*
%ADD10C,0.03937*%
%ADD11R,0.05118X0.05118*%
D10*
X-0Y0D02*
Y207000D01*
X118500Y207000D01*
G54D11*
X10000Y20000D03*
D03*
M02*
"""


def test_rs274x_draws_and_flashes():
    layer = parse_gerber(RS274X, "board.GM1")
    assert layer.apertures == {10: "C,0.03937", 11: "R,0.05118X0.05118"}
    assert layer.draws == 2
    assert layer.bbox == (0, 0, from_inch(1.185), from_inch(2.07))
    assert [(f.x, f.y, f.aperture) for f in layer.flashes] == [(from_inch(0.1), from_inch(0.2), 11)] * 2
    assert layer.file_function == "" and layer.warnings == []


def test_x2_attributes_polarity_and_arcs():
    text = """\
%TF.FileFunction,Profile,NP*%
%FSLAX45Y45*%
%MOMM*%
%TA.AperFunction,ViaPad*%
%ADD10C,0.60000*%
%TD*%
%ADD11C,0.02540*%
D10*
X500000Y500000D03*
%LPC*%
X600000Y500000D03*
%LPD*%
D11*
G75*
X400000Y0D02*
G03*
X400000Y0I0J400000D01*
M02*
"""
    layer = parse_gerber(text, "profile.gbr")
    assert layer.file_function == "Profile,NP"
    assert [(f.x, f.y, f.function) for f in layer.flashes] == [(from_mm(5), from_mm(5), "ViaPad")]
    assert layer.clear_flashes == 1
    # 逆时针整圆：圆心 (4, 4)，半径 4，外接矩形是 0..8 × 0..8，加上闪光点
    assert layer.bbox == (0, 0, 2 * from_mm(4), 2 * from_mm(4))
    assert layer.warnings == []


def test_single_quadrant_arcs_only_count_endpoints():
    text = "%FSLAX45Y45*%\n%MOMM*%\n%ADD10C,0.1*%\nD10*\nX400000Y0D02*\nG03*\nX400000Y0I0J400000D01*\nM02*\n"
    layer = parse_gerber(text)  # 没写 G75：按规范默认单象限，不推算极值点，并给出警告
    assert layer.bbox == (from_mm(4), 0, from_mm(4), 0)
    assert "G74" in layer.warnings[0]


def test_quarter_arc_only_adds_extremes_it_passes():
    text = "%FSLAX45Y45*%\n%MOMM*%\n%ADD10C,0.1*%\nD10*\nG75*\nX400000Y0D02*\nG02*\nX0Y400000I0J400000D01*\nM02*\n"
    # 顺时针从 (4, 0) 绕圆心 (4, 4) 到 (0, 4)：只经过 270° 到 180° 这一段，外接矩形不会扩到 8
    assert parse_gerber(text).bbox == (0, 0, from_mm(4), from_mm(4))


def test_trailing_zero_format_and_metric_switch():
    text = "%FSTAX24Y24*%\n%MOIN*%\nG71*\n%ADD10C,0.1*%\nD10*\nX15Y25D03*\nM02*\n"
    # T：省略末尾零，2 位整数 + 4 位小数 → X15 即 15.0000，G71 把单位改成毫米
    flash = parse_gerber(text).flashes[0]
    assert (flash.x, flash.y) == (from_mm(15), from_mm(25))


def test_aperture_shapes_including_macros():
    text = """\
%FSLAX25Y25*%
%MOMM*%
%AMROUNDEDRECTD18*
21,1,0.50000,0.10000,0,0,180.0*
21,1,0.40000,0.20000,0,0,180.0*
1,1,0.10000,-0.20000,0.05000*
1,1,0.10000,0.20000,0.05000*
1,1,0.10000,0.20000,-0.05000*
1,1,0.10000,-0.20000,-0.05000*%
%AMROTRECT*
0 rotated rectangle, comment primitive*
4,1,4,-0.5,-0.25,0.5,-0.25,0.5,0.25,-0.5,0.25,-0.5,-0.25,90*%
%AMSCALED*
$2=$1x2*
21,1,$2,$1,0,0,0*%
%ADD10C,0.30000*%
%ADD11R,1.00000X0.50000*%
%ADD12O,1.20000X0.60000*%
%ADD13P,1.00000X4X45.0*%
%ADD14ROUNDEDRECTD18*%
%ADD15ROTRECT*%
%ADD16SCALED,0.5*%
M02*
"""
    layer = parse_gerber(text)
    shape = {code: aperture_shape(layer, code) for code in layer.apertures}
    assert (shape[10].kind, shape[10].width) == ("circle", from_mm(0.3))
    assert (shape[11].kind, shape[11].width, shape[11].height) == ("rect", from_mm(1), from_mm(0.5))
    assert (shape[12].kind, shape[12].height) == ("obround", from_mm(0.6))
    assert shape[13].kind == "polygon" and abs(shape[13].width - from_mm(0.5 * 2 ** 0.5)) <= 1  # 转 45° 的正方形
    assert (shape[14].kind, shape[14].width, shape[14].height, shape[14].corner_radius) == ("macro", from_mm(0.5), from_mm(0.2), from_mm(0.05))
    assert (shape[15].width, shape[15].height) == (from_mm(0.5), from_mm(1))  # 宏里转了 90°
    assert (shape[16].width, shape[16].height) == (from_mm(1), from_mm(0.5))  # $2 = $1 × 2
    assert aperture_shape(layer, 99) is None


def test_rejects_broken_files():
    assert is_gerber(RS274X) and not is_gerber("M48\n")
    with pytest.raises(GerberError, match="之前"):
        parse_gerber("%ADD10C,0.1*%\nD10*\nX1Y1D03*\n")
    with pytest.raises(GerberError, match="未定义的孔径"):
        parse_gerber("%FSLAX25Y25*%\n%MOIN*%\nD12*\n")
    with pytest.raises(GerberError, match="增量"):
        parse_gerber("%FSLIX25Y25*%\n")
    with pytest.raises(GerberError, match="缺少结尾的 %"):
        parse_gerber("%FSLAX25Y25*\n")
