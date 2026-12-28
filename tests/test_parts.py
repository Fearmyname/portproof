"""图上写着的立创商城编号：读得对不对数值，套得对不对封装，对不上的有没有真的不写进 BOM。"""

import json
from dataclasses import replace

import pytest
from fake_client import CASES, FakeClient, as_drawn, board_of, fab_as_export, fab_of, valid
from fake_lceda import Program
from synthetic import build_cfb, parts_pcbdoc, sch_part
from test_schematic import project

from portproof import certificate, client as eda, eprj3, mcp_server, migrate
from portproof.cases import default_data_dir, load_cases
from portproof.cli import main
from portproof.parts import DOUBT, GOOD, WRONG, Catalogue, Marked, Stock, _is_fitted, amount, check_parts, farads, henries, hertz, impedance, judge, marked, misfit, number_of, ohms, same_model
from portproof.pcbdoc import read_pcbdoc
from portproof.schematic import Design
from portproof.writer import convert

# ---- 读数值 ----

LABELS = [
    (ohms, {"10K": 1e4, "10k 1%": 1e4, "4K7": 4700, "4k7R": 4700, "0R": 0, "0": 0, "0R1": 0.1, "R005": 0.005, "R47": 0.47, "470": 470, "1M": 1e6, "2.2 kOhm": 2200, "5mR": 0.005, "0.5mΩ": 0.0005, "10K0402": 1e4,
            "0402R-27R": 27, "0402R-0R0": 0, "0,005": 0.005, "0,0402": 0, "4,7k": 4700, "47,5 kOhms": 47500, "100 1/4W": 100, "100K /NC": 1e5, "1.5KΩ (1501) ±1%": 1500, "10kΩ ±100ppm/℃": 1e4, "10K欧": 1e4, "100 不贴": 100,
            "0402": None, "0402 100": None, "560050363012": None, "6-1625890-6": None, "TFCR0805-8W-E-13R0DT-1K": None, "CRCW060310K0FKEA": None, "620 MOHM": None, "DNP": None}),
    (farads, {"100nF": 1e-7, ".1uF": 1e-7, "0.1µF": 1e-7, "100n": 1e-7, "4u7": 4.7e-6, "2.2uF/25V": 2.2e-6, "104": 1e-7, "1,500 pF": 1.5e-9, "100nF\\NC": 1e-7, "10uF±20%": 1e-5, "1F": 1,
              "100": None, "470mF": None, "2N3904": None, "CC0402KRX7R7BB104": None}),
    (henries, {"10uH": 1e-5, "4u7": 4.7e-6, "4R7": 4.7e-6, "0.22μH": 2.2e-7, "2.2 uH- DR125-2R2-R": 2.2e-6, "600R@100MHz": None}),
    (impedance, {"600R@100MHz": 600, "600 @ 100Mhz": 600, "1k @ 100Mhz": 1000, "120R": 120, "600": 600, "1KR_100MHz/200mA": 1000, "742792651": None, "40mR, 3A 25%": None, "2.2uH 0.61A 97mR": None, "SRR1260-100M": None}),
    (hertz, {"8MHz": 8e6, "8M": 8e6, "32.768K": 32768, "32K768": 32768, "ABLS-25.000MHZ-B4-T": 25e6, "16.000 MHz 20pF": 16e6, "X322525MOB4SI": None}),
]


@pytest.mark.parametrize("read, text, value", [(read, text, value) for read, cases in LABELS for text, value in cases.items()])
def test_values_are_read_the_way_people_write_them(read, text, value):
    found = read(text, True)
    assert found == [] if value is None else found[0] == pytest.approx(value)


@pytest.mark.parametrize("read, text, value", [
    (ohms, "RES SMD 53.6K OHM 1% 1/16W 0402", 53600), (ohms, "RES_330R_0603_5%", 330), (ohms, "100", None), (farads, "CAP CER .10UF 50V X5R 10% 0402", 1e-7), (farads, "Capacitor, C0G, ±0.1pF, 50V", None), (farads, "100n", None),
    (henries, "Inductor, 500mA, ±0.1ｎH, 170mOhm", None), (impedance, "FERRITE BEAD, 0.1OHM, 2A, 0805, 600R/100MHz", 600), (hertz, "8M", None)])
def test_in_a_description_only_what_is_spelled_out_counts(read, text, value):
    assert read(text) == ([] if value is None else [pytest.approx(value)])


def test_a_label_may_offer_a_choice():
    assert ohms("180k/110k", True) == [180e3, 110e3] and ohms("0805 0 / (10k)", True) == [0, 1e4]


def test_amounts_are_written_the_usual_way():
    assert [amount(v, u) for v, u in ((0, "Ω"), (4990, "Ω"), (5e-4, "Ω"), (4.7e-3, "F"), (3e-13, "F"), (2.2e-9, "H"), (32768, "Hz"))] == ["0 Ω", "4.99 kΩ", "0.5 mΩ", "4700 µF", "0.3 pF", "2.2 nH", "32.768 kHz"]


@pytest.mark.parametrize("text, measure", [
    ("电阻类型:厚膜电阻;阻值:10kΩ;精度:±1%", ("R", 1e4)), ("容值:1mF;额定电压:16V", ("C", 1e-3)), ("电感值:4.7uH;额定电流:1A", ("L", 4.7e-6)), ("阻抗@频率:600Ω@100MHz;误差:±25%", ("FB", 600)),
    ("晶振类型:贴片晶振;频率:32.768kHz;常温频差:±20ppm", ("Y", 32768)), ("连接器类型:板端;频率:6GHz;阻抗:50Ω", None), ("接口类型:SPI;时钟频率(fc):133MHz", None), ("", None)])
def test_what_the_shop_says_about_a_part(text, measure):
    assert Stock("C1", "", "", text).measure == (measure and (measure[0], pytest.approx(measure[1])))


# ---- 编号和型号 ----


def test_only_shop_numbers_count():
    assert number_of({"LCSC": "C8304", "Supplier Part": " C17 "}) == "C17" and number_of({"立创商城编号": "C8304"}) == "C8304" and number_of({"SuppliersPartNumber": "C25744"}) == "C25744"
    assert number_of({"Supplier Footprint": "C1206"}) == number_of({"Supplier": "C0402"}) == number_of({"Value": "C104", "Supplier Part Number 1": "595-LM358"}) == number_of({}) == ""


@pytest.mark.parametrize("a, b, same", [
    ("TPS54331", "TPS54331DR", True), ("74HC595D,118", "74HC595D", True), ("LM1117MP-3.3", "LM1117MPX-3.3/NOPB", True), ("XL1509-5E1", "XL1509-5.0E1", True), ("XL-1615RGBC-WS2812B", "XL-1615RGBC-2812B", True),
    ("WJ2EDGVC-5.08-2P", "WJ2EDGVC-5.08-02P-14-00A", True), ("PD4E1U06", "TPD4E1U06DCKR", True), ("LM1117MP-3.3", "LM1117MP-5.0", False), ("CH340C", "CH340G", False), ("STM32F103C8T6", "STM32F103CBT6", False),
    ("IRF7401TRPBF", "IRF7402TRPBF", False), ("SS34", "SS36", False), ("LM358", "LM324", False), ("USBLC6-2SC6", "USBLC6-2P6", False)])
def test_packing_does_not_make_another_model(a, b, same):
    assert same_model(a, b) is same_model(b, a) is same


# ---- 逐个判断 ----

RESISTOR = Stock("C25744", "0402WGF1002TCE", "", "阻值:10kΩ;精度:±1%")


def part(*labels, designator="R1", models=(), others=(), **limits):
    """labels：显示在图上的直接写，藏着的写成 (True, 内容)。"""
    return Marked("C1", True, designator, [(0, 0)], 0, [t if isinstance(t, tuple) else (False, t) for t in labels], list(models), list(others), limits)


@pytest.mark.parametrize("drawn, stock, status, reason", [
    (part("10K"), RESISTOR, GOOD, None),
    (part("103"), RESISTOR, GOOD, None),  # 印在料上的代码
    (part("4.7k"), RESISTOR, WRONG, "4.7 kΩ"),
    (part("180k/10k"), RESISTOR, GOOD, None),
    (part("4.7k", (True, "10K")), RESISTOR, WRONG, "4.7 kΩ"),  # 图上看得见的才算数：藏着的 Value 和编号一样，都是照搬来的
    (part((True, "4.7k"), (True, "10K")), RESISTOR, GOOD, None),
    (part("电阻", others=["RES 4.7K OHM 1%"]), RESISTOR, DOUBT, "4.7 kΩ"),  # 说明常是照搬来的，不能凭它说编号错了
    (part("10k 0.1%"), RESISTOR, DOUBT, "精度要 ±0.1%，编号是 ±1%"),
    (part("10k 5%"), RESISTOR, GOOD, None),
    (part("10k", **{"%": "±0.5%"}), RESISTOR, DOUBT, "精度要 ±0.5%，编号是 ±1%"),
    (part("0R 1%"), Stock("C1", "", "", "阻值:0Ω;精度:±5%"), GOOD, None),
    (part("100nF 50V", designator="C1"), Stock("C1", "", "", "容值:100nF;额定电压:16V"), DOUBT, "耐压要 50 V，编号是 16 V"),
    (part("100nF", designator="C1"), RESISTOR, WRONG, "图上是电容，编号是电阻"),
    (part("10uH", designator="L1"), Stock("C1", "", "", "阻抗@频率:600Ω@100MHz"), WRONG, "图上是电感，编号是磁珠"),
    (part("BLM18PG121SN1D", designator="FB1"), Stock("C1", "BLM18PG121SN1D", "", "阻抗@频率:120Ω@100MHz"), GOOD, None),
    (part("32K", designator="Y1"), Stock("C1", "", "", "频率:32.768kHz;常温频差:±20ppm"), GOOD, None),
    (part("12MHz", designator="Y1"), Stock("C1", "", "", "频率:12.288MHz;常温频差:±20ppm"), WRONG, "12 MHz"),
    (part("STM32F103C8T6", designator="U1"), Stock("C1", "STM32F103C8T6", "", ""), GOOD, None),
    (part("主控", designator="U1", models=["STM32F103C8T6"]), Stock("C1", "GD32F103C8T6", "", ""), DOUBT, "STM32F103C8T6"),
    (part("主控", designator="U1"), Stock("C1", "GD32F103C8T6", "", ""), GOOD, None)])  # 图上没有说是哪个型号
def test_a_number_is_held_against_what_is_drawn(drawn, stock, status, reason):
    found, why = judge(drawn, stock, [])
    assert found == status and list(why.values()) == ([reason] if reason else [])


# ---- 装不装得上 ----


def chip(size, gap, wide, high):
    return Stock("C1", "", size, "", (("1", -gap / 2, 0, wide, high, False), ("2", gap / 2, 0, wide, high, False)))


def row(count, pitch, across, width=0.6, length=1.5, hole=False):
    """两排引脚。across：两排的中心距。"""
    side = [(k * pitch - (count / 2 - 1) * pitch / 2, y) for y in (-across / 2, across / 2) for k in range(count // 2)]
    return tuple((str(k), x, y, width, length, hole) for k, (x, y) in enumerate(side, 1))


SOIC, WIDE = Stock("C1", "", "SOIC-8", "", row(8, 1.27, 5.4)), Stock("C1", "", "SOIC-8-208mil", "", row(8, 1.27, 7.8))
C0402, C0603, C0805 = chip("0402", 0.86, 0.56, 0.54), chip("0603", 1.5, 0.8, 0.86), chip("0805", 1.9, 1.0, 1.35)


def turned(lands, a=0, dx=0.0, dy=0.0):
    for _ in range(a):
        lands = [(n, -y, x, h, w, hole) for n, x, y, w, h, hole in lands]
    return [(n, x + dx, y + dy, w, h, hole) for n, x, y, w, h, hole in lands]


def test_a_part_fits_whichever_way_it_is_drawn():
    for stock in (C0402, C0603, C0805, SOIC, WIDE):
        for a in range(4):
            assert misfit(turned(stock.lands, a, 3.1, -2.2), stock) == ""
    thermal = [*turned(SOIC.lands), ("9", 0, 0, 2.4, 3.0, False)]
    assert misfit(thermal, SOIC) == ""  # 板上多一个散热焊盘
    generous = [(n, x * 1.15, y, w * 1.3, h * 1.3, hole) for n, x, y, w, h, hole in C0603.lands]
    assert misfit(generous, C0603) == ""  # 焊盘画得大一些，手工焊接用


def test_a_part_of_another_size_does_not_fit():
    assert misfit(turned(C0402.lands), C0603) == "板上的焊盘像 0402" and misfit(turned(C0603.lands, 1), C0402) == "板上的焊盘像 0603" and misfit(turned(C0603.lands), C0805) == "板上的焊盘像 0603"
    assert misfit(turned(SOIC.lands), WIDE) == misfit(turned(WIDE.lands), SOIC) == "引脚落不到板上的焊盘里"
    longer = [(n, x, y, w, 2.2, hole) for n, x, y, w, h, hole in SOIC.lands]
    assert misfit(longer, SOIC) == "" and misfit(longer, replace(WIDE, lands=row(8, 1.27, 7.4, length=2.0))) == "引脚和板上的焊盘错开 1.0 mm"  # 焊盘长，宽体的引脚搭得着一半
    tab = [("1", -2.3, 6, 1, 2.5, False), ("2", 2.3, 6, 1, 2.5, False), ("3", 0, -1, 10.5, 9, False)]
    assert misfit(tab, SOIC)  # 整个芯片都在一个散热焊盘上：每只引脚都落在焊盘里，可是落的是同一个
    holes = Stock("C1", "", "DIP-8", "", row(8, 2.54, 7.62, 1.6, 1.6, True))
    assert misfit(turned(SOIC.lands), holes) == "是直插的，板上是贴片焊盘" and misfit(turned(holes.lands), SOIC) == "是贴片的，板上是插件孔"


def test_where_it_cannot_be_told_nothing_is_said():
    axial = [("1", -5.08, 0, 1.6, 1.6, True), ("2", 5.08, 0, 1.6, 1.6, True)]
    upright = Stock("C1", "", "直插", "", (("1", -1.27, 0, 1.6, 1.6, True), ("2", 1.27, 0, 1.6, 1.6, True)))
    assert misfit(axial, upright) == "" and misfit(axial, Stock("C1", "", "", "")) == "" and misfit([], C0402) == ""  # 引线可以弯；没有取到封装；不在板上


# ---- 到元件库里查 ----


class Shop:
    """只会查编号的客户端。online 为假：没有联网，回答的是客户端自带的元件库，里面没有只在商城里才有的那两个。"""

    def __init__(self, parts=(), trouble="", error=None, online=True):
        self.parts, self.trouble, self.error, self.asked = dict(parts) | dict.fromkeys(["C2295", "C8304"] if online else [], ""), trouble, error, []

    def ask(self, source, seconds):
        self.asked.append(json.loads(source.split("numbers = ")[1].split(", seconds")[0]))
        if self.error:
            raise self.error
        return {"parts": {n: {"name": "", "size": "", "text": text, "footprint": ""} for n, text in self.parts.items()}, "lands": {}, "trouble": self.trouble}


def test_only_numbers_leave_the_computer_and_each_only_once():
    shop, said = Shop({"C17": "阻值:1kΩ"}), []
    catalogue = Catalogue(shop, say=said.append)
    catalogue.look_up(["C17", "C999"])
    catalogue.look_up(["C999", "C17"])
    assert shop.asked == [["C17", "C999", "C2295", "C8304"]] and set(catalogue.found) == {"C17", "C2295", "C8304"} and not catalogue.trouble
    catalogue.look_up(["C8304", "C9000", "C5"])
    assert shop.asked[1:] == [["C5", "C9000", "C2295", "C8304"]] and len(said) == 2 and all("只发编号" in text for text in said)  # 发之前先说一声；固定的两个放在最后问


@pytest.mark.parametrize("shop, words", [
    (Shop(online=False), "没有联网"),  # “全离线”：什么都没有问
    (Shop({"C17": "阻值:1kΩ", "C25744": "阻值:10kΩ"}, online=False), "没有联网"),  # 窗口打开以后才断网：回答的是自带的元件库
    (Shop(trouble="等了 30 秒没有回答"), "等了 30 秒没有回答"),
    (Shop(error=eda.WindowGone("窗口没了")), "窗口没了"),
])
def test_a_shop_out_of_reach_is_not_a_missing_part(shop, words):
    """没有联网，不能说编号在商城里查不到，也不能拿客户端自带的元件库来核对：真客户端里试过，1107 个器件有 387 个在里面查不到，还有封装画得不一样、把对的编号说成装不上的。"""
    catalogue = Catalogue(shop)
    catalogue.look_up(["C17"])
    catalogue.look_up(["C18"])
    assert words in catalogue.trouble and not catalogue.found and len(shop.asked) == 1


def test_the_question_is_put_in_the_window_that_is_already_open(tmp_path):
    """自己启动的客户端有一个占位的窗口，不另开；用户自己的客户端里另开一个隐藏的，问完关掉。"""
    ours = Program(tmp_path, reply={"parts": {}, "lands": {}, "trouble": ""})
    with eda.Client(ours.path) as app:
        assert eda.look_up(app, ["C17"])["parts"] == {} and len(ours.state["sessions"]) == 1
    folder = tmp_path / "users"
    folder.mkdir()
    theirs = Program(folder, running=True, sessions=[{"sessionId": "1", "status": "alive", "path": "", "headless": False, "origin": "user"}], reply={"parts": {}, "lands": {}, "trouble": ""})
    with eda.Client(theirs.path) as app:
        eda.look_up(app, ["C17"])
        assert [s["sessionId"] for s in theirs.state["sessions"]] == ["1"]
    assert [c["command"] for c in theirs.calls].count("open") == 1 and "--headless" in next(c["args"] for c in theirs.calls if c["command"] == "open")


# ---- 整个流程 ----

needs_c1 = pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")


def checked(data):
    return next((c for c in data["checks"] if c["key"] == "parts"), None)


def numbers_in(project):
    """工程的原理图里，每个位号的“供应商编号”。"""
    found = {}
    for path in (project / "sch").rglob("*.esch2"):
        own = {}
        for r in (r for d in eprj3.loads(path.read_text(encoding="utf-8")) if d.doc_type == "SCH_PAGE" for r in d.records if r.type == "ATTR" and r.body):
            own.setdefault(r.body["parentId"], {})[r.body["key"]] = r.body["value"]
        found |= {a["Designator"]: a.get("Supplier Part") for a in own.values() if "Designator" in a}
    return found


@pytest.fixture
def c1(monkeypatch):
    """C1 和它的原理图，外加一个元件库：里面的料正好都是图上标的那个。"""
    board, source = board_of("C1"), load_cases()["C1"].pcbdoc_path(default_data_dir())
    client = FakeClient(board, fab_as_export("C1"))
    client.library = as_drawn(board, migrate.nearby_schematic(source, board).design)
    monkeypatch.setattr(migrate.eda, "Client", lambda *given: client)
    monkeypatch.setattr(migrate.eda, "open_projects", lambda *given: [])
    client.migrate = lambda out, **more: migrate.run(board, source, out, fab=fab_of("C1"), drawing=migrate.nearby_schematic(source, board), **more)
    client.check = lambda project, **more: migrate.check(project, source, project.parent, fab=fab_of("C1"), **more)
    return client


@needs_c1
def test_right_numbers_go_into_the_bom(c1, tmp_path):
    result = c1.migrate(tmp_path / "out")
    data, found = result.data, checked(result.data)
    valid(data, certificate.schema())
    assert data["verdict"] == "PASS" and found["status"] == "pass" and "34 个器件写着立创商城编号，共 21 种：逐个查过，没有发现对不上的" in found["summary"]
    assert len(c1.asked) == 1 and len(c1.asked[0]) == 21 and all(n[0] == "C" and n[1:].isdigit() for n in c1.asked[0])  # 只问一次，只发编号
    assert "商城" not in data["conclusion"] and not any("对不上" in line for line in certificate.advice(data)) and any(line.startswith("料号：只比了") for line in certificate.not_covered(data))
    assert numbers_in(result.project)["R3"] == "C25741" and {n["status"] for n in data["schematic"]["parts"]["numbers"]} == {"good"}


@needs_c1
def test_wrong_numbers_stay_out_of_the_bom_and_are_named(c1, tmp_path):
    c1.library["C25741"]["text"] = "阻值:47kΩ;精度:±1%"  # R3、R4、R11 图上标的是 100 kΩ
    c1.library["C13585"]["lands"] = [["1", -30, -10, -10, 10, False], ["2", 10, -10, 30, 10, False]]  # C10 的封装小了一大截
    c1.library["C8304"]["name"] = "GD32F103CBT6"
    del c1.library["C2297"]
    result = c1.migrate(tmp_path / "out")
    data, found, now = result.data, checked(result.data), numbers_in(result.project)
    valid(data, certificate.schema())
    assert data["verdict"] == "PASS" and found["status"] == "warn" and found["details"] == {"components": 34, "numbers": 21, "wrong": 4, "wrong_in_bom": 0, "doubt": 1, "unknown": 1}
    assert [now[d] for d in ("R3", "R4", "R11", "C10")] == [None] * 4 and (now["U1"], now["D2"], now["R5"]) == ("C8304", "C2297", "C25087")  # 要确认的、查不到的照旧
    assert found["examples"][0] == "C25741（47 kΩ）写在 R3、R4、R11 上：图上标的是 100 kΩ" and "C13585" in found["examples"][1] and "图上写的是 STM32F103CBT6" in found["examples"][2] and "C2297" in found["summary"]
    assert "有 4 个器件的立创商城编号和图上的值或者板上的封装对不上，没有写进 BOM" in data["conclusion"]
    told, page = certificate.to_text(data), result.html.read_text(encoding="utf-8")
    assert "[要确认] 料号" in told and "贴片下单之前要补上对的" in told and "可能是有意用的替代料" in told and all(e.split("（")[0] in page for e in found["examples"])
    assert [e.split("（")[0] for e in found["examples"]] == [n["number"] for n in data["schematic"]["parts"]["numbers"][:3]]  # 网页靠次序相同把位号列全
    reply = mcp_server._certificate_reply(data, result.folder).data
    assert reply["part_numbers"] == found["examples"] and reply["problems"] == [] and any("补上对的" in step for step in reply["next_steps"])
    assert next(c for c in data["checks"] if c["key"] == "schematic")["status"] == "pass"  # 原来的参数都还在


@needs_c1
def test_the_page_lists_every_part_to_be_changed(c1, tmp_path):
    c1.library["C1525"]["text"] = "容值:10nF"  # 图上标着 100 nF 的有 7 个
    result = c1.migrate(tmp_path / "out")
    assert "写在 C3、C4、C5、C6、C7、C8 等 7 个上" in certificate.to_text(result.data) and "全部 7 个：C3、C4、C5、C6、C7、C8、C11<" in result.html.read_text(encoding="utf-8")


@needs_c1
def test_numbers_the_user_filled_in_later_are_checked_too(c1, tmp_path):
    """补上编号以后再核对一次：看的是工程里现在写着的。"""
    c1.library["C25741"]["text"] = "阻值:47kΩ;精度:±1%"
    project = c1.migrate(tmp_path / "out").project
    c1.library |= {"C99001": c1.library["C25741"] | {"text": "阻值:100kΩ;精度:±1%"}, "C99002": c1.library["C25741"] | {"text": "阻值:1MΩ;精度:±1%"}}
    fill = {"R3": "C99001", "R4": "C99002"}

    def filled(read):
        netlist = json.loads(read["netlist"])
        for c in netlist["components"].values():
            c["props"] |= {"Supplier Part": fill[d]} if (d := c["props"]["Designator"]) in fill else {}
        read["netlist"] = json.dumps(netlist)

    c1.change_sheets = filled
    data = c1.check(project).data
    found = {(n["number"], n["status"], n["in_bom"]): n["components"] for n in data["schematic"]["parts"]["numbers"] if n["status"] != "good" or n["number"] == "C99001"}
    assert found == {("C99001", "good", True): ["R3"], ("C99002", "wrong", True): ["R4"], ("C25741", "wrong", False): ["R11"]}
    assert "有 2 个器件的立创商城编号和图上的值或者板上的封装对不上，其中 1 个还写在工程的 BOM 里。" in data["conclusion"]
    assert "有 1 个和图上的值或者板上的封装对不上，还写在工程的 BOM 里；有 1 个" in checked(data)["summary"] and "其中 1 个还写在工程里，贴片下单之前要改掉" in " ".join(certificate.advice(data))


@needs_c1
@pytest.mark.parametrize("words", ["查询时客户端出错了（断线了）", "嘉立创的元件库查不了，多半是没有联网"])
def test_without_the_shop_the_numbers_are_kept_and_that_is_said(c1, tmp_path, monkeypatch, words):
    """出错了，或者没有联网、回答的是客户端自带的元件库：里面说对不上的不能信，编号一个也不动。"""
    c1.library["C25741"]["text"] = "阻值:47kΩ"
    ask = c1.ask

    def gone(source, seconds):
        if "断线了" in words:
            raise eda.ClientError("断线了")
        reply = ask(source, seconds)
        return reply | {"parts": {n: part for n, part in reply["parts"].items() if n not in ("C2295", "C8304")}}

    monkeypatch.setattr(c1, "ask", gone)
    result = c1.migrate(tmp_path / "a")
    found = checked(result.data)
    assert result.data["verdict"] == "PASS" and found["status"] == "skip" and f"没有核对：{words}" in found["summary"] and "自己对一遍" in found["summary"]
    assert numbers_in(result.project)["R3"] == "C25741" and result.data["schematic"]["parts"]["trouble"]
    valid(result.data, certificate.schema())


@needs_c1
def test_nothing_is_sent_when_the_user_says_so(c1, tmp_path):
    result = c1.migrate(tmp_path / "out", look_up=False)
    assert c1.asked == [] and checked(result.data)["status"] == "skip" and "按要求不查" in checked(result.data)["summary"] and numbers_in(result.project)["R3"] == "C25741"
    assert c1.check(result.project, look_up=False).data["verdict"] == "PASS" and c1.asked == []


@needs_c1
def test_the_same_switch_on_the_command_line_and_for_assistants(c1, tmp_path, capsys):
    source = str(load_cases()["C1"].pcbdoc_path(default_data_dir()))
    told = lambda *words: (main([*words]), capsys.readouterr().out)
    code, text = told("migrate", source, "-o", str(tmp_path / "a"), "--no-open", "--no-part-check")
    assert code == 0 and "[没有做] 料号" in text and "按要求不查" in text
    code, text = told("verify", str(next((tmp_path / "a").glob("*/*.eprj3"))), "--no-part-check")
    assert code == 0 and "按要求不查" in text
    use = lambda name, **given: mcp_server.TOOLS[name].run(given, mcp_server.Task(), None).data
    done = use("migrate", source=source, out=str(tmp_path / "b"), open=False, check_parts=False)
    for data in (done, use("verify", project=done["project"], check_parts=False)):
        assert any("没有核对：按要求不查" in c["summary"] for c in data["checks"] if c["status"] == "skip")
    assert c1.asked == []
    assert use("verify", project=done["project"])["part_numbers"] == [] and len(c1.asked) == 1  # 不说就查


@needs_c1
def test_a_mistake_in_the_part_check_does_not_take_the_rest_down(c1, tmp_path, monkeypatch):
    from portproof import parts

    monkeypatch.setattr(parts, "judge", lambda *given: 1 / 0)
    data = c1.migrate(tmp_path / "out").data
    assert data["verdict"] == "PASS" and checked(data)["status"] == "skip" and "ZeroDivisionError" in checked(data)["summary"]


def drawn(name, x, label="10K", **parameters):
    """图上的一个电阻，带着参数。"""
    return lambda first: sch_part(name, x, 100, [("1", x - 10, 100, 180), ("2", x + 10, 100, 0)], f"U{name}", first=first, comment=label, parameters=parameters)


def small(tmp_path, *items):
    """板子上只有 R1，图上可以多几个。返回 (板子, 原理图)。"""
    path = tmp_path / "b.PcbDoc"
    path.write_bytes(build_cfb(parts_pcbdoc([("R1", "\\UR1", {"1": "VCC", "2": "GND"})])))
    board = read_pcbdoc(path)
    return board, Design.of(project(tmp_path, a=list(items)), board)


def test_a_rejected_number_is_kept_under_another_name(tmp_path):
    """图上的参数正好就叫 Supplier Part：改个名字留着，两边都不能再出现在 BOM 认的名称下面。"""
    board, design = small(tmp_path, drawn("R1", 100, **{"Supplier Part": "C17", "Supplier": "LCSC"}))
    report = check_parts(board, design, Catalogue(Shop({"C17": "阻值:1kΩ"})))
    assert [(f.number, f.status, f.designators, f.reasons) for f in report.findings] == [("C17", WRONG, ["R1"], ["图上标的是 10 kΩ"])]
    for rejected, names in ((frozenset(), {"Supplier Part": "C17"}), (report.rejected, {"Supplier Part (Altium)": "C17"})):
        design.rejected = rejected
        done = convert(board, schematic=design, ms=0)
        page = next(d for name, text in done.files.items() if name.endswith(".esch2") for d in eprj3.loads(text) if d.doc_type == "SCH_PAGE")
        on_sheet = {r.body["key"]: r.body["value"] for r in page.records if r.type == "ATTR"}
        on_board = next(r.body["attrs"] for r in done.documents[-1].records if r.type == "COMPONENT")
        for own in (on_sheet, on_board):
            assert {k: v for k, v in own.items() if k.startswith("Supplier Part")} == names


def test_a_part_that_is_not_on_the_board_is_only_mentioned(tmp_path):
    board, design = small(tmp_path, drawn("R1", 100, "1K", LCSC="C17"), drawn("R2", 200, "4.7K", LCSC="C17"))
    report = check_parts(board, design, Catalogue(Shop({"C17": "阻值:1kΩ"})))
    assert [(f.status, f.designators) for f in report.findings] == [(DOUBT, ["R2"]), (GOOD, ["R1"])] and not report.rejected
    assert report.findings[0].line == "C17（1 kΩ）写在 R2 上：图上标的是 4.7 kΩ；板上没有这个器件"


def test_what_counts_as_the_label(tmp_path):
    """标注写的就是位号，等于没有标；写着值的参数名称可以带单位；不进 BOM 的器件不查。"""
    board, design = small(tmp_path, drawn("R1", 100, "R1", LCSC="C17", **{"Resistance (Ohms)": "10000", "Voltage Rating": "50V", "MPN": "RC0402"}), drawn("R2", 200, LCSC="没有"), drawn("R3", 300))
    found, = marked(design)
    assert found.labels == [(True, "10000")] and found.limits["V"] == "50V" and found.models == ["RC0402"] and found.written and found.component == 0
    assert check_parts(board, small(tmp_path, drawn("R1", 100))[1], Catalogue(Shop())) is None  # 图上没有编号：没有这一项，也不去问


@pytest.mark.parametrize("labels, parameters, fitted", [
    (["10k"], {}, True), (["NC"], {}, False), (["0.1uF±10%/16V/NC"], {}, False), (["10K, DNP"], {}, False), (["不贴"], {}, False), (["Do not populate"], {}, False), (["Not Fitted"], {}, False), (["NF"], {}, False),
    (["47 nF"], {}, True), (["NCP1117"], {}, True), (["NC7SZ125"], {}, True),  # 单位和型号里的不算
    (["10k"], {"DNP": "DNP"}, False), (["10k"], {"Do Not Install": "DNI"}, False), (["10k"], {"Assembly Instruction": "DNP"}, False), (["10k"], {"Mounted": "No"}, False), (["10k"], {"Fitted": "Not Fitted"}, False),
    (["10k"], {"DNP": "No"}, True), (["10k"], {"Mounted": "Yes"}, True), (["10k"], {"Mounting Type": "Surface Mount"}, True), (["10k"], {"Add into BOM": "no"}, False)])
def test_parts_that_are_not_to_be_fitted(labels, parameters, fitted):
    assert _is_fitted(labels, parameters) == fitted


def test_the_project_counts_not_the_drawing(tmp_path):
    """project 是工程里现在写着的：改过的以它为准，拿掉的不算写在 BOM 里，别家的编号不管。"""
    _, design = small(tmp_path, drawn("R1", 100, LCSC="C17"))
    now = lambda value: [(m.number, m.written) for m in marked(design, {"R1": value} if value is not None else {})]
    assert now(None) == [("C17", True)] and now("C17") == [("C17", True)] and now("C99") == [("C99", True)] and now("") == now("595-LM358") == [("C17", False)]
