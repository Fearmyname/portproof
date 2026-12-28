"""补料号：图上要什么读得对不对，商城里的料挑得对不对，说不准的有没有老实说。"""

import re
from dataclasses import replace

import pytest
from fake_client import CASES, FakeClient, as_drawn, board_of, fab_as_export, fab_of, valid
from synthetic import build_cfb, parts_pcbdoc
from test_mcp import talk, text_of  # noqa: F401
from test_parts import Shop, checked, numbers_in, small

from portproof import certificate, client as eda, fill as f, migrate
from portproof.cases import default_data_dir, load_cases
from portproof.cli import main
from portproof.ir import natural_key
from portproof.parts import _CHIPS, _DRAWN, Catalogue, Marked, PartsReport, Stock, board_lands

# ---- 图上要的是什么 ----


def pads(size, scale=1.0):
    """一个片式元件平常画的两个焊盘。"""
    length, width = _CHIPS[size]
    return [(n, side * length * _DRAWN[0] / 2 * scale, 0.0, length * 0.5, width * _DRAWN[1] * scale, False) for n, side in (("1", -1), ("2", 1))]


def drawn(designator, *labels, description="", models=(), hidden=(), library="", **limits):
    return Marked("", False, designator, [(0, 1)], 0, [(False, t) for t in labels] + [(True, t) for t in hidden], list(models), [t for t in (description, library) if t], {"%": "", "V": ""} | limits, description)


def spec(part, size="0402", package=None):
    return f.spec_of(part, pads(size), package or size)


def asked(part, size="0402", package=None):
    found, reason = spec(part, size, package)
    assert found, reason
    return {k: v for k, v in vars(found).items() if v not in (None, "")}


@pytest.mark.parametrize("part, size, wanted", [
    (drawn("R1", "10k"), "0402", {"kind": "R", "value": 1e4, "size": "0402"}),
    (drawn("R1", "10k", description="RES 10K OHM 1/16W 1% 0402 SMD"), "0402", {"tolerance": 1, "watts": 1 / 16}),  # 1/16W 不是 16 W
    (drawn("R1", "499", description="RES SMD 499 OHM 0.1% 0.063W(1/16W) 25ppm/C"), "0603", {"tolerance": 0.1, "watts": 0.063, "drift": 25}),
    (drawn("R1", "0R", description="RES 0 OHM JUMPER 1/10W 5%"), "0603", {"value": 0, "watts": 0.1}),  # 0 Ω 不讲精度
    (drawn("R1", "10k 5%", description="RES 10K 1%"), "0402", {"tolerance": 1}),  # 几处不同，照最严的
    (drawn("C1", "100nF", description="CAP CER 0.1UF 16V 10% X5R"), "0402", {"kind": "C", "volts": 16, "tolerance": 10, "grade": "X5R"}),
    (drawn("C1", "10uF 6V3"), "0603", {"volts": 6.3}),
    (drawn("C1", "2.2pF", description="CAP CER 2.2PF 50V NP0", **{"%": "±0.25pF"}), "0402", {"spread": 0.25, "grade": "C0G"}),
    (drawn("C1", "1u", models=["C1608X7R1H105K080AB"]), "0603", {"grade": "X7R"}),  # 介质在型号里
    (drawn("FB1", "220 @ 100MHz", description="Chip Ferrite Bead, 220Ω @ 100MHz, 0.045Ω, 25%, 2A"), "0805", {"kind": "FB", "value": 220, "amps": 2}),
    (drawn("L3", "600R@100MHz"), "0603", {"kind": "FB", "value": 600}),
    (drawn("R_HS_1", "4.7k", library="RES_0402"), "0402", {"kind": "R", "value": 4700}),  # 位号不按规矩写
])
def test_what_the_drawing_asks_for(part, size, wanted):
    found = asked(part, size)
    assert {k: found.get(k) for k in wanted} == {k: pytest.approx(v) if isinstance(v, float) else v for k, v in wanted.items()}


@pytest.mark.parametrize("part, size, reason", [
    (drawn("C1", "=Value", description="CAP CER 470PF 50V"), "0402", "图上没有标电容的值，只有说明里写着 470 pF"),
    (drawn("R1", "2K", description="Resistor 330 Ohm 5%"), "0603", "图上自己矛盾：标的是 2 kΩ，说明里写的是 330 Ω"),
    (drawn("R1", "100k", hidden=["1K"]), "0402", "图上标着几个不同的值：100 kΩ、1 kΩ"),
    (drawn("C1", "47uF", description="CAP ALUM 47UF 35V"), "1206", "不是普通的贴片电容（ALUM）"),
    (drawn("C2", "100uF"), "1210", "不是普通的贴片电容（3528）"),  # 盲测里补错的那个：钽电容的外形代号
    (drawn("R1", "10k", description="NTC Thermistor 10k"), "0402", "不是普通的贴片电阻（NTC）"),
    (drawn("R1", "5mR"), "2512", "小于 1 Ω"),
    (drawn("U1", "LM358"), "0402", ""),
])
def test_what_cannot_be_chosen_by_value_is_said(part, size, reason):
    found, why = spec(part, size, "CAPC_3528_X08N" if "3528" in reason else None)
    assert found is None and why.startswith(reason) and bool(why) == bool(reason)


def test_no_polarity_is_not_polarised():
    assert spec(drawn("C1", "1u", description="Low ESR. No polarity, non-polarised"), "0603")[0]


@pytest.mark.parametrize("size, package, found", [
    ("0402", "RESC1005X55N", "0402"), ("0201", "RESC0603X28N", "0201"), ("0603", "CAPC1608X90N", "0603"), ("0603", "R0603", "0603"), ("0201", "C0603", "0201"),  # IPC 的写法是公制；0603 也可能是公制的
    ("0805", "footprint 7", "0805"), ("0805", "R0402", ""), ("1206", "CAP 3216", "1206")])
def test_the_size_is_told_from_the_name_and_the_pads(size, package, found):
    assert f._size(pads(size), [package]) == found


def test_pads_that_could_be_two_sizes_need_a_name():
    between = [(n, x * 1.15, y, w, h * 1.2, hole) for n, x, y, w, h, hole in pads("0603")]
    assert f._size(between, ["R0603"]) == "0603" and f._size(between, ["footprint"]) == ""
    assert f._size(pads("0603") + [("3", 5, 0, 1, 1, False)], ["0603"]) == "" == f._size([(*p[:5], True) for p in pads("0603")], ["0603"])


# ---- 型号 ----


@pytest.mark.parametrize("part, models, named", [
    (drawn("U1", "LM358DR"), ["LM358DR"], True),
    (drawn("R1", "10k", models=["RC0402FR-0710KL"]), ["RC0402FR-0710KL"], True),
    (drawn("J1", "692122030100"), ["692122030100"], True), (drawn("J1", "47590-0001"), ["47590-0001"], True),  # 接插件有纯数字的型号
    (drawn("J1", "U.FL-R-SMT-1(10)"), ["U.FL-R-SMT-1(10)"], True), (drawn("U2", "LSM6DSRTR"), ["LSM6DSRTR"], True),
    (drawn("U1", "", library="TPS74801RGW"), ["TPS74801RGW"], False),
    (drawn("R1", "10k", models=["0805W8F0000T5E_C17477"]), ["0805W8F0000T5E"], True),  # 商城加上的编号
    (drawn("C1", "100uF D6.3xL5.4mm"), [], False), (drawn("L1", "1.5uH/1.7A"), [], False), (drawn("J1", "HDR1x2", library="Header 2X20"), [], False), (drawn("R1", "10k", library="RES_0402"), [], False),
    (drawn("C1", "16V/10uF"), [], False), (drawn("LED1", "LED0603", library="SOT-23"), [], False)])
def test_the_models_on_the_drawing(part, models, named):
    assert f.models_of(part) == (models, named if models else False, "") or not models and f.models_of(part)[0] == []


def test_two_different_models_are_a_doubt():
    models, named, doubt = f.models_of(drawn("U1", "LM2596-5V", models=["TPS54331DR"]))
    assert models == ["LM2596-5V", "TPS54331DR"] and named and doubt == "图上写着两个型号：LM2596-5V 和 TPS54331DR"
    assert f.models_of(drawn("U1", "TPS74801RGWRM3", models=["TPS74801RGWTG4"]))[2] == ""  # 只差包装


@pytest.mark.parametrize("asked, given, grade", [
    ("BLM21PG221SN1D", "BLM21PG221SN1D", 2), ("47590-0001", "475900001", 2), ("12401610E4#2A", "12401610E4#2A", 2), ("0805W8F1002T5E", "0805W8F1002T5E_C17414", 2),
    ("SMAJ5.0A-13-F", "SMAJ5.0A", 1), ("XL1509-5E1", "XL1509-5.0E1", 1), ("TPS74801RGWRM3", "TPS74801RGWTG4", 1),
    ("XL1509-5.0E1", "XL1509-3.3E1", 0), ("CH340C", "CH340G", 0), ("LM358", "LM358DR", 0), ("SS34", "SS34-E3", 0)])
def test_the_same_model_or_not(asked, given, grade):
    assert f._exact(asked, given) == grade


# ---- 够不够格 ----


def stock(number, text, size="0402", name="", basic=False, maker=""):
    return Stock(number, name, size, text, tuple(pads(size)) if size in _CHIPS else (), maker, basic, number)


def test_nothing_worse_than_the_drawing_asks():
    r, c = f.Spec("R", 1e4, "0402", tolerance=1, watts=0.063, drift=50), f.Spec("C", 1e-7, "0402", tolerance=10, volts=16, grade="X5R")
    reasons = [
        (r, "阻值:10kΩ;精度:±1%;功率:62.5mW;温度系数:±50ppm/℃", ""), (r, "阻值:10kΩ;精度:±5%;功率:62.5mW;温度系数:±50ppm/℃", "精度低"), (r, "阻值:10kΩ;精度:±1%;功率:50mW;温度系数:±50ppm/℃", "功率低"),
        (r, "阻值:10kΩ;精度:±1%;功率:62.5mW;温度系数:±100ppm/℃", "温漂大"), (r, "阻值:10.2kΩ;精度:±1%", "值不同"), (r, "电阻类型:厚膜电阻", "商城没有写值"),
        (c, "容值:100nF;精度:±10%;额定电压:16V;温度系数:X7R", ""), (c, "容值:100nF;精度:±10%;额定电压:10V;温度系数:X7R", "耐压低"), (c, "容值:100nF;精度:±20%;额定电压:50V;温度系数:X7R", "精度低"),
        (c, "容值:100nF;精度:±10%;额定电压:50V;温度系数:Y5V", "介质差"), (c, "容值:100nF;精度:±10%;额定电压:50V;材质(温度系数):-", "介质差")]
    assert [f.lacks(s, stock("C1", text)) for s, text, _ in reasons] == [why for *_, why in reasons]
    assert f.lacks(r, stock("C1", "阻值:10kΩ;精度:±1%;功率:62.5mW;温度系数:±50ppm/℃", "0603")) == "尺寸不同"
    small = f.Spec("C", 2.2e-12, "0402", spread=0.25)
    assert [f.lacks(small, stock("C1", f"容值:2.2pF;精度:{t};温度系数:C0G")) for t in ("±0.25pF", "±0.1pF", "±0.5pF", "±5%", "±20%")] == ["", "", "精度低", "", "精度低"]
    assert f.lacks(f.Spec("C", 1e-6, "0603", grade="X8R"), stock("C1", "容值:1uF;温度系数:X7R", "0603")) == "介质差"  # 耐温低一档
    assert f.lacks(f.Spec("FB", 220, "0805", amps=2), stock("C1", "阻抗@频率:220Ω@100MHz;额定电流:1A", "0805")) == "电流小"


def test_which_of_the_good_ones_comes_first():
    pick = lambda spec, *stocks: [s.number for s in sorted(stocks, key=lambda s: f._preference(spec, s))]
    caps = [stock(n, f"容值:100nF;精度:±10%;额定电压:{v};温度系数:X7R", basic=b) for n, v, b in (("C1", "16V", True), ("C2", "50V", True), ("C3", "25V", False), ("C4", "250V", False))]
    assert pick(f.Spec("C", 1e-7, "0402"), *caps) == ["C2", "C1", "C4", "C3"]  # 图上没有写耐压：50 V 以内挑高的
    assert pick(f.Spec("C", 1e-7, "0402", volts=10), *caps) == ["C1", "C2", "C3", "C4"]  # 写了的挑最近的
    makers = [stock("C9", "阻值:10kΩ;精度:±1%", maker="YAGEO(国巨)"), stock("C5", "阻值:10kΩ;精度:±1%", maker="某厂"), stock("C8", "阻值:10kΩ;精度:±0.1%", maker="YAGEO(国巨)"), stock("C7", "阻值:10kΩ;精度:±5%", basic=True)]
    assert pick(f.Spec("R", 1e4, "0402"), *makers) == ["C7", "C9", "C5", "C8"]
    beads = [stock(n, f"阻抗@频率:600Ω@100MHz;额定电流:{a}", "0603") for n, a in (("C1", "200mA"), ("C2", "2A"), ("C3", "500mA"))]
    assert pick(f.Spec("FB", 600, "0603"), *beads) == ["C2", "C3", "C1"]  # 没有写电流，挑大的
    tiny = [stock("C1", "容值:22pF;精度:±5%;温度系数:X7R", basic=True), stock("C2", "容值:22pF;精度:±5%;温度系数:C0G")]
    assert pick(f.Spec("C", 2.2e-11, "0402"), *tiny) == ["C2", "C1"]


def test_a_part_has_to_fit_for_sure():
    """核对料号时，说不准就不作声；补料号反过来，说不准就不算。"""
    good = stock("C1", "", "0402")
    assert f.fits(pads("0402"), good) and not f.fits(pads("0402"), replace(good, lands=())) and not f.fits([], good) and not f.fits(pads("0402"), stock("C2", "", "0805"))
    rows = [(str(k), k * 1.27, y, 0.6, 1.5, False) for y in (0, 5.4) for k in range(4)]
    chip = Stock("C3", "", "SOIC-8", "", tuple(rows))
    assert f.fits(rows, chip) and not f.fits([(n, x, y * 1.6, w, h, o) for n, x, y, w, h, o in rows], chip) and not f.fits(rows[:3], chip) and not f.fits(rows, replace(chip, lands=chip.lands[:1]))  # 引脚少很多的，也不是它
    button = [(n, x, y, 1, 1, False) for n, x, y in (("1", -3, 2), ("1", 3, 2), ("2", -3, -2), ("2", 3, -2))]
    assert f.fits(button, Stock("C5", "", "", "", tuple((str(k), *place) for k, (_, *place) in enumerate(button))))  # 按键的两只脚同号
    pins = [(str(k), k * 2.54, 0, 1.6, 1.6, True) for k in range(2)]
    assert f.fits(pins, Stock("C4", "", "直插", "", tuple((n, x * 2, y, w, h, o) for n, x, y, w, h, o in pins)))  # 引线可以弯


def test_words_copied_along_with_a_symbol_do_not_count():
    """X39 的 5.1k、1M 都写着同一个 0 Ω 的型号；说明也一样。没有数值、也不是型号的词留着。"""
    base = dict(models=["RC1206JR-070RL"], description="RES SMD 0 OHM JUMPER 1/4W 1206", hidden=["0Ω", "50V"])
    parts = [drawn("R1", "5.1k", **base), drawn("R3", "1M", **base), drawn("R9", "330R", models=["RC0603FR-07330RL"])]
    assert f._copied(parts) == {"RC1206JR-070RL", "RES SMD 0 OHM JUMPER 1/4W 1206", "0Ω"}
    assert f._copied(parts[:1] + parts[2:]) == set() == f._copied([drawn("R1", "10k", **base), drawn("R2", "10K", **base)])  # 只和一种值在一起：图上自己矛盾，说不准


# ---- 在商城里找 ----


class Store(Shop):
    """可以搜的元件库：parts 是 [Stock]。"""

    def __init__(self, *parts, online=True):
        super().__init__(online=online)
        self.client = FakeClient(None, {})
        self.client.library = {p.number: {"name": p.name, "size": p.size, "text": p.text, "basic": p.basic, "maker": p.maker, "lands": [[n, *(v / 0.0254 for v in (x - w / 2, y - h / 2, x + w / 2, y + h / 2)), o] for n, x, y, w, h, o in p.lands]} for p in parts}
        self.online = online

    def ask(self, source, seconds):
        if not self.online:
            return {"found": [None] * source.count('"start"'), "parts": {}, "lands": {}, "trouble": ""}
        return self.client.ask(source, seconds)


def needs(*parts, size="0402", package=None):
    """几个器件各成一组，焊盘都是 size 的。"""
    return [f.Need([p], pads(size), package or size) for p in parts]


def find(store, groups, monkeypatch, kept=None, **more):
    """kept：以前搜过、留着的答案。"""
    monkeypatch.setattr(f, "needs_of", lambda *given: f.Filling(groups))
    return f.fill(None, None, Catalogue(store, answers={} if kept is None else kept), **more)


RESISTORS = [stock("C25744", "阻值:10kΩ;精度:±1%;功率:62.5mW", name="0402WGF1002TCE", basic=True), stock("C60490", "阻值:10kΩ;精度:±1%;功率:62.5mW", name="RC0402FR-0710KL", maker="YAGEO"),
             stock("C190095", "阻值:10kΩ;精度:±0.1%;功率:62.5mW", name="RT0402BRD0710KL", maker="YAGEO"), stock("C95177", "阻值:0Ω;精度:±5%", name="RC0402JR-070RL")]


def test_the_model_first_then_a_basic_part_then_all_of_them(monkeypatch):
    store = Store(*RESISTORS)
    groups = needs(drawn("R1", "10k", models=["RC0402FR-0710KL"]), drawn("R2", "10k"), drawn("R3", "10k 0.1%"), drawn("R4", "10k", models=["ERJ-2RKF1002X"]), drawn("R5", "11k"))
    r1, r2, r3, r4, r5 = find(store, groups, monkeypatch).needs
    assert [(n.stock and n.stock.number, n.how) for n in (r1, r2, r3, r4, r5)] == [("C60490", "model"), ("C25744", "value"), ("C190095", "value"), ("C25744", "value"), (None, "")]
    assert (r1.remark, r2.remark, r4.remark) == ("", "", "商城里没有 ERJ-2RKF1002X，按图上写的值和规格换的") and r5.reason == "商城里没有搜到 11 kΩ、0402 的电阻"
    assert store.client.words.count("10kΩ 0402 基础库") == 1 and store.client.words.count("10kΩ 0402") == 1  # 一样的只问一次
    assert all(re.fullmatch(r"[\w.\-Ω ]+", w) and not re.search(r"\bR\d\b", w) for w in store.client.words)  # 发出去的只有型号、值和尺寸


def test_what_is_not_written_is_pointed_out(monkeypatch):
    store = Store(stock("C1525", "容值:100nF;精度:±10%;额定电压:16V;温度系数:X7R", basic=True), stock("C307331", "容值:100nF;精度:±10%;额定电压:50V;温度系数:X7R", basic=True))
    plain, told, high = find(store, needs(drawn("C1", "100n"), drawn("C2", "100nF 10V"), drawn("C3", "100nF 100V")), monkeypatch).needs
    assert (plain.stock.number, plain.remark) == ("C307331", "图上没有写耐压，选的是 50V") and (told.stock.number, told.remark) == ("C1525", "")
    assert high.stock is None and high.reason == "商城里 2 个 100 nF、0402 的电容都不够格：耐压低 2 个" and [o.number for o in high.options] == ["C1525", "C307331"]


def test_a_model_that_contradicts_the_label_is_not_trusted(monkeypatch):
    """型号的值和标的不同：说不准，两样都列出来给人挑。写着两个型号的，一个的值对不上，就排除了。"""
    store = Store(*RESISTORS)
    clash, two = find(store, needs(drawn("R1", "10k", models=["RC0402JR-070RL"]), drawn("R2", "10k", "RC0402JR-070RL", models=["RC0402FR-0710KL"])), monkeypatch).needs
    assert clash.stock is None and clash.reason == "型号 RC0402JR-070RL 和图上标的对不上：它是 0 Ω，图上标的是 10 kΩ" and [o.number for o in clash.options] == ["C25744", "C95177"]
    assert (two.stock.number, two.how) == ("C60490", "model")


def test_a_wrong_number_takes_its_model_with_it(monkeypatch):
    """B21：所有电阻都写着同一个 1 kΩ 的编号和型号。编号是错的，旁边的型号也不能信。"""
    store = Store(*RESISTORS, stock("C21190", "阻值:1kΩ;精度:±1%", "0603", name="0603WAF1001T5E", basic=True))
    catalogue = Catalogue(store)
    catalogue.look_up(["C21190"])
    part = replace(drawn("R1", "10K", models=["0603WAF1001T5E"]), number="C21190")
    monkeypatch.setattr(f, "needs_of", lambda *given: f.Filling(needs(part)))
    (need,) = f.fill(None, None, catalogue).needs
    assert (need.stock.number, need.how, need.remark) == ("C25744", "value", "")


def test_the_right_model_on_the_wrong_pads(monkeypatch):
    (need,) = find(Store(*RESISTORS, stock("C21", "阻值:10kΩ;精度:±1%", "0603", name="0603WAF1002T5E")), needs(drawn("R1", "10k", models=["0603WAF1002T5E"])), monkeypatch).needs
    assert need.stock.number == "C25744" and need.remark == "型号 0603WAF1002T5E 装不上这块板：板上的焊盘像 0402，按图上写的值和规格换的"


def test_an_unfinished_model_is_only_suggested(monkeypatch):
    rows = tuple((str(k), k * 1.27, y, 0.6, 1.5, False) for y in (0, 5.4) for k in range(4))
    store = Store(Stock("C5423", "LM358DR", "SOIC-8", "放大器数:2", rows), Stock("C7950", "LM358DR2G", "SOIC-8", "放大器数:2", rows, basic=True), Stock("C99", "LM358P", "DIP-8", "", tuple((n, x * 2, y * 1.4, 1.6, 1.6, True) for n, x, y, *_ in rows)))
    monkeypatch.setattr(f, "needs_of", lambda *given: f.Filling([f.Need([drawn("U1", "LM358")], list(rows), "SO8"), f.Need([drawn("U2", "LM358DR")], list(rows), "SO8"), f.Need([drawn("U3", "ABC12345")], list(rows), "SO8")]))
    short, full, none = f.fill(None, None, Catalogue(store)).needs
    assert short.stock is None and short.reason == "图上只写着 LM358，分不清是哪一种" and [o.number for o in short.options] == ["C7950", "C5423"]  # 装不上的不列
    assert full.stock.number == "C5423" and none.reason == "商城里没有 ABC12345" and none.options == []


def test_crystals_inductors_and_lights_are_only_suggested(monkeypatch):
    four = tuple((str(k), x, y, 0.9, 0.8, False) for k, (x, y) in enumerate(((-0.8, -0.6), (0.8, -0.6), (0.8, 0.6), (-0.8, 0.6))))
    store = Store(Stock("C252263", "7E24000E20UCG", "SMD2520-4P", "晶振类型:贴片晶振;频率:24MHz;常温频差:±10ppm;负载电容:20pF", four), Stock("C1", "8E25", "SMD2520-4P", "频率:25MHz;常温频差:±10ppm", four),
                  stock("C2297", "发光颜色:翠绿色", "0805", basic=True), stock("C84256", "发光颜色:红色", "0805", basic=True), stock("C5", "发光颜色:红色,翠绿色", "0805"),
                  stock("C100", "电感值:2.2uH;额定电流:1A", "0805"), stock("C101", "电感值:2.2uH;额定电流:2A", "1206"))
    monkeypatch.setattr(f, "needs_of", lambda *given: f.Filling([f.Need([drawn("X1", "24MHz", description="Crystal")], list(four), "XTAL"), *needs(drawn("LED1", "0805 Green"), drawn("L1", "2.2uH"), drawn("LED2", "LED"), size="0805")]))
    coil, light, any_light, crystal = f.fill(None, None, Catalogue(store)).needs
    assert [[o.number for o in n.options] for n in (crystal, light, coil, any_light)] == [["C252263"], ["C2297"], ["C100"], []] and not any(n.stock for n in (crystal, light, coil, any_light))
    assert crystal.reason == "图上只写着“24MHz”，看不出是哪个型号"


def test_the_same_frequency_is_not_enough():
    """C3 的 X1：24 MHz、10 pF 的无源晶体。有源的焊盘一样，不能互换；负载电容、频差不同的要说出来。"""
    four = [(str(k), x, y, 0.9, 0.8, False) for k, (x, y) in enumerate(((-0.8, -0.6), (0.8, -0.6), (0.8, 0.6), (-0.8, 0.6)))]
    crystal = lambda number, text: Stock(number, "", "SMD2520-4P", f"频率:24MHz;{text}", tuple(four))
    active, right, other = crystal("C1", "常温频差:±20ppm;输出模式:CMOS;工作电压:1.8V"), crystal("C2", "常温频差:±10ppm;外接负载电容:10pF"), crystal("C3", "常温频差:±30ppm;负载电容:20pF")
    need = lambda text: f.Need([drawn("X1", "24MHz", description=text)], four, "XTAL")
    assert [f._against(need("24 MHz +/-10ppm Crystal 10pF 50 Ohms"), s) for s in (active, right, other)] == [("是有源的，图上是无源晶体", ""), ("", ""), ("", "负载电容是 20 pF，图上写的是 10 pF；频差是 ±30 ppm，图上要 ±10 ppm")]
    assert f._against(need("OSC 24MHz oscillator CMOS"), right)[0] == "是无源的，图上是有源晶振" and f._against(need("24MHz"), active) == ("", "")
    coil = lambda amps: stock("C4", f"电感值:2.2uH;额定电流:{amps}", "0805")
    assert [f._against(f.Need([drawn("L1", "2.2uH", description="Inductor 2.2uH 1.5A")], pads("0805"), "L"), coil(a))[1] for a in ("2A", "800mA")] == ["", "额定电流是 0.8 A，图上要 1.5 A"]


def test_without_the_shop_nothing_is_filled(monkeypatch):
    r = find(Store(online=False), needs(drawn("R1", "10k")), monkeypatch)
    assert "没有联网" in r.trouble and r.filled == [] and r.numbers == {} and r.left[0].reason == "没有查成"


def test_the_old_library_in_the_client_does_not_count(monkeypatch):
    """窗口打开以后才断网：搜得到东西，可那是客户端自带的旧元件库。先问两个只有商城里才有的编号，查不到就不搜。"""
    store = Store(*RESISTORS)
    ask = store.client.ask
    monkeypatch.setattr(store.client, "ask", lambda source, seconds: ask(source, seconds) | ({"parts": {}} if "getByLcscIds" in source else {}))
    r = find(store, needs(drawn("R1", "10k")), monkeypatch)
    assert "没有联网" in r.trouble and r.numbers == {} and store.client.words == [] and store.client.asked == [["C2295", "C8304"]]


def test_answers_do_not_count_when_the_network_went_away_meanwhile(monkeypatch):
    """搜到一半断了网，后面的是客户端自带的旧元件库回答的：这一批都不作数，也不留给下一次。网络恢复以后重新搜。"""
    store, kept = Store(*RESISTORS), {}
    ask, cut = store.client.ask, [False]

    def meanwhile(source, seconds):
        reply = ask(source, seconds)
        cut[0] |= "const questions = " in source  # 搜完这一批，网就断了
        return reply | {"parts": {}} if "getByLcscIds" in source and cut[0] else reply

    monkeypatch.setattr(store.client, "ask", meanwhile)
    r = find(store, needs(drawn("R1", "10k")), monkeypatch, kept)
    assert "没有联网" in r.trouble and r.numbers == {} and kept == {} and store.client.words
    assert find(Store(*RESISTORS), needs(drawn("R1", "10k")), monkeypatch, kept).numbers and kept


def test_a_question_that_failed_is_not_a_missing_part(monkeypatch):
    """搜出错的词再搜一遍；还不行，不能说成商城里没有。"""
    store, failing = Store(*RESISTORS), []

    def search(client, questions, ask=eda.search):
        reply = ask(client, questions)
        return reply | {"found": [None if q.words in failing and (failing.remove(q.words) or True) else a for q, a in zip(questions, reply["found"])]}

    monkeypatch.setattr(eda, "search", search)
    failing += ["10kΩ 0402 基础库"]
    assert find(store, needs(drawn("R1", "10k"), drawn("R2", "0R")), monkeypatch).numbers and not failing
    failing += ["10kΩ 0402 基础库"] * 2
    r = find(store, needs(drawn("R1", "10k"), drawn("R2", "0R")), monkeypatch)
    assert r.trouble == "有 1 个词没有搜成，过一会儿再试" and r.left[0].reason == "没有查成" and "补料号没有做完" in PartsReport(0).to_check(r).summary


# ---- 挑好的编号 ----


def test_choices_are_written_in_a_simple_way():
    assert f.read_choices("C61,C62、C74 = C336196; X1=c252263\nL1：C409622") == {"C61": "C336196", "C62": "C336196", "C74": "C336196", "X1": "C252263", "L1": "C409622"} and f.read_choices("") == {}
    with pytest.raises(f.FillError, match="X1 C5.*位号=编号"):
        f.read_choices("X1 C5")


def test_a_choice_is_checked_like_any_other(monkeypatch):
    store = Store(*RESISTORS, stock("C21", "阻值:10kΩ;精度:±1%", "1206", name="1206W4F1002T5E"))
    groups = [f.Need([drawn(d, "10k") for d in ("R1", "R2", "R3", "R4", "R5")], pads("0402"), "0402")]
    r = find(store, groups, monkeypatch, given={"r1": "C190095", "R2": "C95177", "R3": "C21", "R4": "C77777", "R99": "C25744"})
    by = {n.designators[0]: n for n in r.needs}
    assert (by["R1"].stock.number, by["R1"].how, by["R1"].remark) == ("C190095", "given", "不是照规则定的，是挑的，请确认") and by["R5"].stock.number == "C25744"
    assert [by[d].reason for d in ("R2", "R3", "R4")] == ["挑的 C95177（0 Ω，0402）不能用：它是 0 Ω，图上标的是 10 kΩ", "挑的 C21（10 kΩ，1206）不能用：板上的焊盘像 0402", "挑的 C77777不能用：商城里查不到"]
    assert r.unused == ["R99"] and r.lines[-1] == "R99 挑的编号没有用上：板上没有这个位号，或者它已经有对的编号"
    only = find(store, [f.Need([drawn(d, "10k") for d in ("R1", "R2")], pads("0402"), "0402")], monkeypatch, given={"R1": "C190095"}, others=False)
    assert [n.designators for n in only.needs] == [["R1"]]  # 没有要求补别的


# ---- 整个流程 ----

needs_c1 = pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
needs_c3 = pytest.mark.skipif("C3" not in CASES, reason="C3 未下载")


@pytest.fixture
def c1(monkeypatch):
    """C1：34 个器件写着编号，7 个没有：4 种接插件和一个断路器。商城里有其中两种。"""
    board, source = board_of("C1"), load_cases()["C1"].pcbdoc_path(default_data_dir())
    client = FakeClient(board, fab_as_export("C1"))
    design = migrate.nearby_schematic(source, board).design
    lands = lambda name: [[n, *(v / 0.0254 for v in (x - w / 2, y - h / 2, x + w / 2, y + h / 2)), o] for n, x, y, w, h, o in board_lands(board, next(k for k, c in enumerate(board.components) if c.designator == name))]
    client.library = as_drawn(board, design) | {"C721": {"name": "M22-2510205", "size": "插件", "text": "", "lands": lands("J1")}, "C722": {"name": "61300411121", "size": "插件", "text": "", "lands": lands("P1")},
                                                "C723": {"name": "67503-1020", "size": "SMD", "text": "", "lands": [["1", 0, 0, 40, 40, False]]}, "C724": {"name": "675031020 ALT", "size": "SMD", "text": "", "lands": lands("J2")}}
    monkeypatch.setattr(migrate.eda, "Client", lambda *given: client)
    monkeypatch.setattr(migrate.eda, "open_projects", lambda *given: [])
    client.source = source
    client.migrate = lambda out, **more: migrate.run(board, source, out, fab=fab_of("C1"), drawing=migrate.nearby_schematic(source, board), **more)
    client.check = lambda project, **more: migrate.check(project, source, project.parent, fab=fab_of("C1"), **more)
    return client


@needs_c1
def test_only_when_asked(c1, tmp_path):
    result = c1.migrate(tmp_path / "out")
    assert c1.words == [] and "filling" not in result.data["schematic"] and result.data["schematic"]["unnumbered"] == 7
    assert any("有 7 个要买的器件没有立创商城编号" in line and "--fill-parts" in line for line in certificate.advice(result.data))


@needs_c1
def test_filled_numbers_are_written_checked_and_listed(c1, tmp_path):
    result = c1.migrate(tmp_path / "out", fill_parts=True, numbers={"J2": "C724"})
    data, found, now = result.data, checked(result.data), numbers_in(result.project)
    valid(data, certificate.schema())
    assert data["verdict"] == "PASS" and [now[d] for d in ("J1", "J3", "J4", "P1", "P2", "J2", "CB1", "R3")] == ["C721"] * 3 + ["C722"] * 2 + ["C724", None, "C25741"]
    assert "图上 34 个器件写着立创商城编号，另有 6 个是后来补上的，共 24 种：逐个查过" in found["summary"] and "补上的里有 1 个要看一眼；还有 1 个没有补上" in found["summary"] and found["status"] == "warn"
    asked = [numbers for numbers in c1.asked if numbers != ["C2295", "C8304"]]  # 只问固定那两个的，是在确认还连着商城
    assert len(asked) == 3 and {"C721", "C722"} <= set(asked[-1])  # 写进工程的编号，又照编号查了一遍
    filling = data["schematic"]["filling"]
    assert [(g["number"], g["how"], g["components"]) for g in filling["filled"]] == [("C721", "model", ["J1", "J3", "J4"]), ("C724", "given", ["J2"]), ("C722", "model", ["P1", "P2"])] and data["schematic"]["unnumbered"] == 1
    assert [g["components"] for g in filling["left"]] == [["CB1"]] and "看不出是哪个型号" in filling["left"][0]["reason"]
    told, page = certificate.to_text(data), result.html.read_text(encoding="utf-8")
    assert "补的 C724（675031020 ALT，SMD）在 J2 上：不是照规则定的，是挑的，请确认" in told and "还有 1 个器件没有补上编号" in told
    assert page.index("补上的料号") < page.index("C724") < page.index("C721") and "没有补上的 1 个" in page  # 要看一眼的在前
    assert any(n["note"].startswith("补上的立创商城编号") for n in data["exceptions"]) and next(c for c in data["checks"] if c["key"] == "schematic")["status"] == "pass"
    again = c1.check(result.project).data  # 以后再核对：编号还在，还认得出是后来补的
    assert "另有 6 个是后来补上的" in checked(again)["summary"] and checked(again)["status"] == "pass" and "filling" not in again["schematic"]


@needs_c1
def test_wrong_numbers_are_replaced_and_counted_apart(c1, tmp_path):
    """写错的编号换成对的：证书里说清楚图上写着几个、换过几个、补了几个。"""
    c1.library["C25741"]["text"] = "阻值:47kΩ;精度:±1%"  # R3、R4、R11 图上标的是 100 kΩ
    c1.library["C7001"] = {"name": "0402WGF1003XYZ", "size": "0402", "text": "阻值:100kΩ;精度:±1%;功率:62.5mW", "basic": True, "lands": c1.library["C25741"]["lands"]}
    result = c1.migrate(tmp_path / "out", fill_parts=True)
    found, now = checked(result.data), numbers_in(result.project)
    assert [now[d] for d in ("R3", "R4", "R11", "R5")] == ["C7001"] * 3 + ["C25087"]
    assert found["summary"].startswith("图上 34 个器件写着立创商城编号，其中 3 个后来换过，另有 5 个是后来补上的，共 23 种：逐个查过，没有发现对不上的") and found["details"]["changed"] == 3 and found["details"]["added"] == 5
    assert "对不上" not in result.data["conclusion"]


@needs_c1
def test_without_a_network_the_reason_is_given_once(c1, tmp_path, monkeypatch):
    ask, said = c1.ask, []
    monkeypatch.setattr(c1, "ask", lambda source, seconds: ask(source, seconds) | ({"parts": {}} if "getByLcscIds" in source else {}))
    result = c1.migrate(tmp_path / "out", fill_parts=True, progress=said.append)
    found, told = checked(result.data), certificate.advice(result.data)
    assert found["status"] == "skip" and "没有核对，也没有补料号：嘉立创的元件库查不了" in found["summary"] and found["summary"].count("没有联网") == 1 and c1.words == []
    assert any("料号没有补完" in line and "再迁移一次" in line for line in told) and not any("没有补上编号" in line for line in told) and not any("找编号" in line for line in said)
    assert numbers_in(result.project)["R3"] == "C25741" and numbers_in(result.project)["J1"] is None


@needs_c1
def test_a_supplier_from_elsewhere_keeps_its_entry_under_another_name(tmp_path):
    """图上写的是别家的编号：改个名字留着，“供应商编号”写补上的。"""
    from test_parts import drawn as on_sheet

    from portproof import eprj3
    from portproof.writer import convert

    board, design = small(tmp_path, on_sheet("R1", 100, "10K", **{"Supplier": "Digi-Key", "Supplier Part": "311-10KJRCT-ND"}))
    design.filled = {unit: "C25744" for n in f.needs_of(board, design).needs for p in n.parts for unit in p.units}
    done = convert(board, schematic=design, ms=0)
    page = next(d for name, text in done.files.items() if name.endswith(".esch2") for d in eprj3.loads(text) if d.doc_type == "SCH_PAGE")
    for own in ({r.body["key"]: r.body["value"] for r in page.records if r.type == "ATTR"}, next(r.body["attrs"] for r in done.documents[-1].records if r.type == "COMPONENT")):
        assert {k: v for k, v in own.items() if k.startswith("Supplier")} == {"Supplier": "LCSC", "Supplier Part": "C25744", "Supplier (Altium)": "Digi-Key", "Supplier Part (Altium)": "311-10KJRCT-ND"}


def test_the_line_in_the_certificate_reads_well_in_every_case():
    part = drawn("X1", "24MHz")
    left = f.Need([part], [], "XTAL", reason="商城里没有 ABM10N", options=[Stock("C252263", "7E24", "SMD2520-4P", "")])
    line = lambda filling: PartsReport(0).to_check(filling)
    assert line(f.Filling([])).summary == "图上没有写立创商城编号，也没有要补的" and line(f.Filling([])).status == "pass"
    assert line(f.Filling([left])).summary == "图上没有写立创商城编号，还有 1 个没有补上" and line(f.Filling([left])).examples == ["X1 没有补上：商城里没有 ABM10N。候选：C252263（7E24，SMD2520-4P）"]


def test_a_board_without_a_drawing_says_so(tmp_path, monkeypatch):
    path = tmp_path / "b.PcbDoc"
    path.write_bytes(build_cfb(parts_pcbdoc([("R1", "\\UR1", {"1": "VCC", "2": "GND"})])))
    with pytest.raises(migrate.SchematicError, match="料号要照着原理图找"):
        migrate.find_parts(path)
    drawing = migrate.SchematicReport(None, "没有迁移：附近没有")
    assert not migrate._fill(None, drawing, True, {}, lambda text: None) and drawing.to_dict()["filling"]["trouble"] == "没有原理图"


@needs_c3
def test_the_parts_of_a_real_board_fall_into_groups():
    """C3 有 182 个器件：18 个是测试点、定位孔和光学点，其余 164 个要买，归成 49 组。"""
    board, source = board_of("C3"), load_cases()["C3"].pcbdoc_path(default_data_dir())
    found = f.needs_of(board, migrate.nearby_schematic(source, board).design)
    parts = [d for n in found.needs for d in n.designators]
    assert len(parts) == len(set(parts)) == 164 and len(found.needs) == 49 and not any(d.startswith(("TP", "MH", "FD")) for d in parts) and [n.designators[0] for n in found.needs] == sorted((n.designators[0] for n in found.needs), key=natural_key)
    by = {n.designators[0]: n for n in found.needs}
    assert f.spec_of(by["R4"].parts[0], by["R4"].lands, by["R4"].package)[0].value == 2200  # 说明里写着 100 kΩ，那是抄来的：同样的说明旁边还标着 100k、470
    assert f.models_of(by["J3"].parts[0])[0] == ["692122030100"]


# ---- 命令行和助手 ----


@needs_c1
def test_finding_without_converting(c1, monkeypatch, capsys):
    assert main(["parts", "C1"]) == 0
    told = capsys.readouterr().out
    assert "没有立创商城编号的器件 7 个：照规则定下来 5 个，没有定的 2 个" in told and "J1、J3、J4（M22-2510205）" in told and "C721" in told and "CB1" in told
    assert main(["parts", "C1", "--search", "67503-1020", "--for", "J2"]) == 0 and "对不上 J2：焊盘个数差得多" in capsys.readouterr().out
    assert main(["parts", "C1", "--search", "C724", "--for", "J2"]) == 0 and "和 J2 的值、焊盘对得上" in capsys.readouterr().out
    assert main(["parts", "C1", "--search", "nothing"]) == 0 and "换个说法再试" in capsys.readouterr().out
    assert main(["parts", "C1", "--search", "x", "--for", "R3"]) == 2 and "板上没有 R3 这个没有编号的器件" in capsys.readouterr().err


@needs_c1
def test_numbers_can_come_from_a_file(c1, tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(migrate, "migrate", lambda *given, **more: seen.update(more) or (_ for _ in ()).throw(eda.ClientError("到此为止")))
    (tmp_path / "numbers.txt").write_text("J2=C724\nCB1=C55\n", encoding="utf-8")
    assert main(["migrate", "C1", "--fill-parts", "--numbers", str(tmp_path / "numbers.txt")]) == 2 and seen["numbers"] == {"J2": "C724", "CB1": "C55"} and seen["fill_parts"] is True
    assert main(["migrate", "C1", "--numbers", "J2=C724"]) == 2 and seen["numbers"] == {"J2": "C724"} and seen["fill_parts"] is False
    assert main(["migrate", "C1"]) == 2 and seen["numbers"] == {}


@needs_c1
def test_assistants_find_choose_and_write(c1, tmp_path, talk):  # noqa: F811
    use = talk().call
    first = use("find_parts", source=str(c1.source))
    data = first["structuredContent"]
    assert (data["settled_total"], data["left_total"]) == (5, 2) and [(g["number"], g["count"], g["designators"]) for g in data["settled"]] == [("C721", 3, ["J1", "J3", "J4"]), ("C722", 2, ["P1", "P2"])] and [g["designators"] for g in data["left"]] == [["CB1"], ["J2"]] and "fill_parts" in text_of(first)
    found = use("find_parts", source=str(c1.source), words="675031020", designator="J2")["structuredContent"]["found"]
    assert [(p["number"], p["usable"]) for p in found] == [("C724", True)]
    searched = list(c1.words)
    done = use("migrate", source=str(c1.source), out=str(tmp_path / "out"), fill_parts=True, numbers="J2=C724", open=False)["structuredContent"]
    assert c1.words == searched and "M22-2510205" in searched  # 刚才搜过的，不再搜一遍
    assert done["parts_filled"] == 6 and [g["designators"] for g in done["parts_left"]] == [["CB1"]] and done["verdict"] == "PASS"
    wrong = use("migrate", source=str(c1.source), numbers="J2 C724")
    assert wrong["isError"] and "位号=编号" in text_of(wrong)
