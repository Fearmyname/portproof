import pytest

from portproof.excellon import ExcellonError, is_excellon, parse_excellon
from portproof.ir import from_inch, from_mm

# C1 的写法：英寸，2:5，LZ（保留前导零、省略末尾零），一个文件里同时有金属化和非金属化刀具
ALTIUM_LZ = """\
M48
;Layer_Color=9474304
;FILE_FORMAT=2:5
INCH,LZ
;TYPE=PLATED
T1F00S00C0.01181
;TYPE=NON_PLATED
T2F00S00C0.03543
%
T01
X0044Y00185
Y00595
T02
X0062327Y0052549
M30
"""


def test_altium_inch_leading_zeros():
    drill = parse_excellon(ALTIUM_LZ, "c1.TXT")
    assert (drill.units, drill.digits, drill.zeros, drill.warnings) == ("inch", (2, 5), "LZ", [])
    assert drill.tools == {1: from_inch(0.01181), 2: from_inch(0.03543)}
    hits = [(h.x, h.y, h.tool, h.plated) for h in drill.hits]
    assert hits == [
        (from_inch(0.44), from_inch(0.185), 1, True),
        (from_inch(0.44), from_inch(0.595), 1, True),  # 只写 Y：X 沿用上一个值
        (from_inch(0.62327), from_inch(0.52549), 2, False),
    ]


def test_trailing_zeros_with_negative_coordinates():
    text = "M48\n;FILE_FORMAT=2:4\nINCH,TZ\nT1C0.0280\n%\nT01\nX-8519Y32670\nX-10670\nM30\n"
    drill = parse_excellon(text)
    assert [(h.x, h.y) for h in drill.hits] == [
        (from_inch(-0.8519), from_inch(3.267)),
        (from_inch(-1.067), from_inch(3.267)),
    ]
    assert drill.hits[0].plated is None  # 没有 ;TYPE 注释


def test_metric_routed_and_g85_slots():
    text = """\
M48
;FILE_FORMAT=4:4
METRIC
;TYPE=PLATED
T05F00S00C0.5000
%
G90
G05
T05
G00X00152600Y00013650
M15
G01Y00019650
M16
X00100000Y00100000G85X00120000Y00100000
M30
"""
    drill = parse_excellon(text)
    routed, g85 = drill.hits
    assert routed.is_slot and routed.end == (from_mm(15.26), from_mm(1.965))
    assert routed.center == (from_mm(15.26), round((from_mm(1.365) + from_mm(1.965)) / 2))
    assert g85.diameter == from_mm(0.5) and (g85.x, g85.end) == (from_mm(10), (from_mm(12), from_mm(10)))


def test_decimal_coordinates_and_unknown_lines():
    text = "M48\nMETRIC\nT1C1.0\nFOO\n%\nT1\nX1.5Y-2.25\nBAR\nM30\n"
    drill = parse_excellon(text, "d.drl")
    assert [(h.x, h.y) for h in drill.hits] == [(from_mm(1.5), from_mm(-2.25))]
    assert len(drill.warnings) == 3  # 没写坐标格式、文件头里的 FOO、正文里的 BAR


def test_rejects_broken_files():
    assert is_excellon(ALTIUM_LZ) and not is_excellon("G04 gerber*\n")
    with pytest.raises(ExcellonError, match="M48"):
        parse_excellon("%FSLAX25Y25*%")
    with pytest.raises(ExcellonError, match="没有在文件头定义"):
        parse_excellon("M48\nINCH,LZ\nT1C0.01\n%\nT02\nX01Y01\n")
    with pytest.raises(ExcellonError, match="G91"):
        parse_excellon("M48\nINCH,LZ\nT1C0.01\n%\nG91\n")
    with pytest.raises(ExcellonError, match="文件头没有以 %"):
        parse_excellon("M48\nINCH,LZ\nT1C0.01\n")


def test_easyeda_header_has_comments_before_m48():
    """嘉立创EDA 导出的文件在 M48 前面写注释，金属化标记也在那里。"""
    text = "\n".join([";TYPE=NON_PLATED", ";Layer: NPTH_Through", ";EasyEDA Pro Client v4.1.128", "M48", "METRIC,LZ,0000.00000",
                      ";Hole size 1 = 0.90000 METRIC", "T01C0.90000", "%", "G05", "G90", "T01", "X10.58601Y46.355", "X15.62Y7.915G85X15.62Y7.315", "M30"])
    assert is_excellon(text)
    drill = parse_excellon(text)
    assert [(h.x, h.y, h.diameter, h.plated) for h in drill.hits] == [
        (from_mm(10.58601), from_mm(46.355), from_mm(0.9), False), (from_mm(15.62), from_mm(7.915), from_mm(0.9), False)]
    assert drill.hits[1].end == (from_mm(15.62), from_mm(7.315)) and not drill.warnings
