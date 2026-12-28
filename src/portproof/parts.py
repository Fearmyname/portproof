"""核对图上写着的立创商城编号：买回来的是不是图上标的那个料，装不装得上这块板。

编号会进 BOM，下单贴片照着它来。可是设计者常从别处复制符号，旧编号跟着带过来，没有改：B21 的电阻从 0 Ω 到 475 kΩ，写的全是同一个
1 kΩ 的编号。所以把编号发到嘉立创的元件库去查（只发编号），取回它的参数和封装，和图上、板上的比：

- 值：电阻、电容、电感、磁珠、晶振，和图上标的要一样；
- 封装：它的焊盘落不落得到板上的焊盘里；
- 型号和规格：图上写着别的型号，或者精度、耐压比图上要求的低。多半是有意用的替代料，只提醒。

前两样对不上的不写进 BOM，证书里点名。说不准的不下结论：冤枉一个对的编号，用户就不会再理会提醒了。
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import numpy as np

from . import client as eda
from .ir import BOTTOM_LAYER, MM_PER_UNIT, TOP_LAYER, Board, Pad, natural_key
from .precheck import Check
from .schematic import Design, components

if TYPE_CHECKING:
    from .fill import Filling

Land = tuple[str, float, float, float, float, bool]  # 一个焊盘：编号、中心 x、y、宽、高（mm）、有没有孔
WRONG, DOUBT, UNKNOWN, GOOD = "wrong", "doubt", "unknown", "good"


# ---- 图上写着什么 ----


_CODE = re.compile(r"C[1-9]\d{1,9}")
_SOLD = re.compile(r"supplier|lcsc|jlc|立创|商城|供应商", re.IGNORECASE)
_SIZED = re.compile(r"footprint|package|封装", re.IGNORECASE)  # 这些参数里的 C1206 说的是封装
_LABELS = [re.compile(rf"{name}\b", re.IGNORECASE) for name in ("comment", "value", "val", "阻值", "容值", "感值", "标称值", "resistance", "capacitance", "inductance", "impedance", "frequency")]  # 也有写成 Resistance (Ohms) 的
_MODEL = re.compile(r"manufact\w*[ _]*(?:part|prt|pn|编号)|mf[rg]\.?[ _]*(?:part|p/?n)|^mpn|^part ?number|厂[家商]型号|制造商.*[编料]号", re.IGNORECASE)


def number_of(parameters: dict[str, str]) -> str:
    """器件参数里的立创商城编号，C 加数字；没有的是空的。先看 BOM 认的“供应商编号”（Supplier Part）。"""
    found = {key: value.strip() for key, value in parameters.items() if _SOLD.search(key) and not _SIZED.search(key) and _CODE.fullmatch(value.strip())}
    return next((value for key, value in found.items() if key.lower() == "supplier part"), next(iter(found.values()), ""))


@dataclass
class Marked:
    """图上的一个器件，和它写着的编号。"""

    number: str  # 没有写的是空的
    written: bool  # 编号在工程的 BOM 里。对不上的不写进去
    designator: str
    units: list[tuple[int, int]]  # 它的各个部件：(第几页, 器件记录)
    component: int | None  # PcbDoc 里的第几个器件，不在板上的是 None
    labels: list[tuple[bool, str]]  # 标注和 Value 之类的参数：(是不是隐藏的, 内容)
    models: list[str]  # 写厂家型号的参数
    others: list[str]  # 说明、库元件名：常是照搬来的，和标注矛盾时不算数
    limits: dict[str, str]  # 单独写着的精度、耐压
    description: str = ""
    fitted: bool = True  # 图上标着不装的（NC、DNP）是假
    original: str = ""  # 图上写的编号。和 number 不同的，是补上的，或者用户后来填的


_UNFITTED = re.compile(r"(?<![A-Za-z0-9])(?:NC|N/C|DN[PFIMS]|不贴|不焊|空贴|[Uu]npopulated|(?:[Dd]o )?[Nn]ot? ?(?:[Ff]itted|[Mm]ount(?:ed)?|[Pp]opulated?|[Pp]laced?|[Ss]tuff(?:ed)?|[Aa]ssembled?|[Ii]nstall(?:ed)?|[Ff]it|[Pp]op))(?![A-Za-z0-9])")
_LEAVE_OUT = re.compile(r"dn[pfi]$|do ?not|not? ?fit", re.IGNORECASE)  # 这样的参数，写着“是”的不装
_PUT_IN = re.compile(r"fitted|mounted|populated?|installed|assembl\w*|add ?in(?:to)? ?bom", re.IGNORECASE)  # 这样的参数，写着“否”的不装


def _is_fitted(labels: Iterable[str], parameters: dict[str, str]) -> bool:
    said = lambda names, values: any(names.match(k) and re.fullmatch(values, v.strip(), re.IGNORECASE) for k, v in parameters.items())
    return not (any(_UNFITTED.search(t) or t.strip() in ("NF", "NM", "NP") for t in labels) or said(_LEAVE_OUT, r"yes|true|1|x|dn\w|是") or said(_PUT_IN, r"no|false|0|dn\w|not? .*|否"))


def drawn(design: Design, project: dict[str, str] | None = None) -> list[Marked]:
    """图上的器件，不进 BOM 的不算。

    project：工程里现在的“供应商编号”，位号 → 编号，没有的是空的。用户可能已经改过、补过，以它为准。
    """
    found = []
    for units in components(design.schematic):
        page, part = units[0].page, units[0].part
        texts = {t.name.strip(): (design.value(page, part, t.text).strip(), t.hidden) for t in reversed(part.parameters) if t.name.strip()}
        original, designator = number_of({k: v for k, (v, _) in texts.items()}), design.designator(page, part)
        now = (project or {}).get(designator)
        number, written = (now.strip(), True) if now and _CODE.fullmatch(now.strip()) else (original, bool(original) and now is None and (page, part.index) not in design.rejected)
        if part.kind in (2, 4, 5):
            continue
        labels = sorted((rank, hidden, v) for k, (v, hidden) in texts.items() if v and v != designator and (rank := next((n for n, name in enumerate(_LABELS) if name.match(k)), None)) is not None)
        limits = {kind: next((v for k, (v, _) in texts.items() if re.search(names, k, re.IGNORECASE) and v), "") for kind, names in (("%", "tolerance|精度"), ("V", "voltage|耐压|额定电压"))}
        found.append(Marked(number, written, designator, [(u.page, u.part.index) for u in units], design.match.component.get((page, part.index)), [(hidden, v) for _, hidden, v in labels],
                            [v for k, (v, _) in texts.items() if _MODEL.search(k) and v and not _CODE.fullmatch(v)], [t for t in (part.description, part.library_reference) if t], limits, part.description,
                            _is_fitted([v for _, _, v in labels], {k: v for k, (v, _) in texts.items()}), original))
    return found


def marked(design: Design, project: dict[str, str] | None = None) -> list[Marked]:
    """图上写着立创商城编号的器件，见 drawn()。"""
    return [part for part in drawn(design, project) if part.number]


# ---- 从文字里读出数值 ----


_CHIPS = {"0201": (0.6, 0.3), "0402": (1.0, 0.5), "0603": (1.6, 0.8), "0805": (2.0, 1.25), "1206": (3.2, 1.6), "1210": (3.2, 2.5), "1812": (4.5, 3.2), "2010": (5.0, 2.5), "2512": (6.35, 3.2)}  # 片式元件的长、宽，mm
_PACKAGE = rf"(?:SMD|SMT|FB|[RCL])?(?:{'|'.join(_CHIPS)}|01005|1005|1608|2012|3216|3225)[RCL]?"
_BESIDE = re.compile(rf"{_PACKAGE}|[\d.]+(?:%|\?|K?V|[MK]?W|[MU]?A|PPM|MM|[KM]?HZ|[MK]?[ΩR]|[PNUM]?[FH])?|[XYZ]\d[A-Z]|C0G|NP0|°?[^\W\d]+", re.IGNORECASE)  # 数值旁边常见的词：封装、精度、耐压、功率、介质，还有纯文字
_LEFT_OUT = re.compile(rf"{_PACKAGE}|[\d.]+[%W]|NC|DN[A-Z]|NM|[^\x00-\x7f]+", re.IGNORECASE)


def _tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).replace("μ", "u")
    text = re.sub(r"(?:±|\+ ?/ ?-|\+-) *[\d.,]+ *(?:%|[A-Za-zΩ]+)?|\d+ */ *\d+ *[Ww](?![A-Za-z])", " ", text)  # 允许的偏差、1/4W 都不是值
    text = re.sub(rf"(?<![\d.])0,(?=\d)(?!(?:{'|'.join(_CHIPS)})(?!\d))", "0.", text)  # 0,005：欧洲人的小数点。0,0402 是 0 Ω，封装 0402
    text = re.sub(r"(?<=\d),(?=\d{1,2}(?!\d))", ".", re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text))  # 1,500 是一千五，47,5 是四十七点五
    text = re.sub(r"(?<=\d) *MOHMS?(?![A-Za-z])", "?", text)  # 全用大写的，分不清是毫欧还是兆欧
    text = re.sub(r"(?i)\s*(?:ohms?(?![a-z])|欧姆?)", "Ω", text)
    text = re.sub(r"(?i)(?<=\d)\s*(kilo|mega?)(?=Ω|\b)", lambda m: "k" if m[1][0] in "kK" else "M", text)
    text = re.sub(r"(?<=\d)\s+(?=(?:[pnumkKMG]?[ΩFfHhR]|[PNU][FH]|[kKM]?[Hh][Zz]|[pnukKM])(?![A-Za-z0-9]))|\s*(?=@)|(?<=@)\s*", "", text)
    return [t for t in (re.sub(r"^\.(?!\d)|\.$", "", t.strip("~=:<>\"'")) for t in re.split(r"[\s,_/\\|;()\[\]{}+\-、]+", text)) if t]


def _number(token: str, scales: str, unit: str) -> float | None:
    """数、数量级、单位，例如 10kΩ、4.7uF；数量级也可以当小数点，例如 4k7、2u2。scales 里没有空格的，数量级不能省。"""
    prefix = rf"([{scales.replace(' ', '')}]){'?' if ' ' in scales else ''}"
    if m := re.fullmatch(rf"(\d*\.?\d+){prefix}(?:{unit})", token):
        value = m[1]
    elif m := re.fullmatch(rf"(\d+)([{scales.replace(' ', '')}])(\d{{1,3}})(?:{unit})", token):
        value = f"{m[1]}.{m[3]}"
    else:
        return None
    return float(value) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9}[m[2] if m[2] in "mMG" else m[2].lower()] if m[2] else float(value)


def _walk(text: str, sure: Callable[[str], float | None], short: Callable[[str], float | None] | None) -> list[float]:
    """一个词一个词地看，把读得出来的值都列出来。sure 只认单位写全的，在哪里都算；short 认 10k、100n 这样的省写，前面有认不出来的词就不算，
    那多半是型号：TFCR0805-8W-E-13R0DT-1K 里的 1K 是一盘的个数。"""
    found = []
    for t in _tokens(text):
        if (value := sure(t)) is not None or short and (value := short(t)) is not None:
            found.append(value)
        elif not _BESIDE.fullmatch(t):
            short = None
    return found


def _alone(text: str) -> str:
    """标注里除了封装、精度、功率、不贴，只有一个数的，就是那个数。"""
    tokens = _tokens(text)
    return tokens[0] if tokens and re.fullmatch(r"\d+(\.\d+)?", tokens[0]) and tokens[0] not in _CHIPS and all(_LEFT_OUT.fullmatch(t) for t in tokens[1:]) else ""


# 下面几个函数从文字里读出值，读不出来的是空的；180k/110k 这样标着几个的，都列出来。label：文字就是这个器件的标注，可以写得更省


def ohms(text: str, label: bool = False) -> list[float]:
    """标注里光写数字的也算，R47 是 0.47 Ω。"""
    def short(t: str) -> float | None:
        if m := re.fullmatch(r"(\d+)[Rr](\d+)[Rr]?", t):  # 4R7；10R0402 后面跟的是封装
            return float(m[1] if m[2] in _CHIPS else f"{m[1]}.{m[2]}")
        if (m := re.fullmatch(r"R(\d+)", t)) and m[1] not in _CHIPS and (m[1][0] == "0" or label and _tokens(text) == [t]):
            return float(f"0.{m[1]}")
        if (m := re.fullmatch(r"(\d*\.?\d+)[Rr]", t)) and m[1] not in _CHIPS:
            return float(m[1])
        return 0.0 if label and t == "0" else _number(re.sub(rf"(?<=[kKM])(?:{'|'.join(_CHIPS)})$", "", t), "mkKMG", "[Rr]?")

    found = _walk(text, lambda t: _number(t, "mkKMG ", "Ω(?:@.*)?|[Rr]?@.*"), short)
    return found or [float(n) for n in [_alone(text)] if label and n and float(n) <= 1e7]


def impedance(text: str, label: bool = False) -> list[float]:
    """磁珠在 100 MHz 时的阻抗。几十毫欧的是直流电阻，不算。"""
    found = _walk(text, lambda t: _number(t, "kK ", "Ω(?:@.*)?|[Rr]?@.*"), lambda t: v if (v := _number(t, "kK ", "[Rr]")) is not None else _number(t, "kK", ""))
    return [v for v in found or [float(n) for n in [_alone(text)] if label and n and len(n) <= 4] if v >= 5]


def farads(text: str, label: bool = False) -> list[float]:
    found = _walk(text, lambda t: _number(t, "pnuPNU", "[Ff]"), (lambda t: _number(t, "pnuPNU", "")) if label else None)
    if found or not label:
        return found
    if re.fullmatch(r"\d\d[1-7]", number := _alone(text)):  # 104 是 100 nF
        return [int(number[:2]) * 10 ** int(number[2]) * 1e-12]
    return _walk(text, lambda t: None, lambda t: float(m[1]) if (m := re.fullmatch(r"(\d*\.?\d+)F", t)) else None)  # 超级电容


def henries(text: str, label: bool = False) -> list[float]:
    def short(t: str) -> float | None:
        if m := re.fullmatch(r"(\d+)[Rr](\d{1,2})", t):  # 电感上的 4R7 是 4.7 µH
            return float(f"{m[1]}.{m[2]}") * 1e-6
        return _number(t, "nuNU", "")

    return _walk(text, lambda t: _number(t, "numNU", "[Hh]"), short if label else None)


def hertz(text: str, label: bool = False) -> list[float]:
    return _walk(text, lambda t: _number(t, "kKM", "[Hh][Zz]"), (lambda t: _number(t, "kKM", "")) if label else None)


_KINDS: dict[str, tuple[str, Callable[[str, bool], list[float]], str, str]] = {  # 种类 → 叫什么、怎么读、单位、商城的参数里叫什么
    "R": ("电阻", ohms, "Ω", "阻值"), "C": ("电容", farads, "F", "容值"), "L": ("电感", henries, "H", "电?感值"), "FB": ("磁珠", impedance, "Ω", "阻抗@频率"), "Y": ("晶振", hertz, "Hz", "频率")}
_PREFIXES = {"R": ("R",), "C": ("C",), "L": ("L", "FB"), "FB": ("FB", "L"), "Y": ("Y",), "X": ("Y",)}  # 位号的字母 → 可能是哪几种


def amount(value: float, unit: str) -> str:
    scales = [(1e6, "M"), (1e3, "k"), (1, "")] * (unit != "F") + [(1e-3, "m")] * (unit in "ΩH") + [(1e-6, "µ"), (1e-9, "n"), (1e-12, "p")] * (unit in "FH")
    scale, letter = next((s for s in scales if value >= s[0] * 0.9995), scales[-1] if value else (1, ""))
    return f"{value / scale:.{5 if unit == 'Hz' else 4}g} {letter}{unit}"


def _same(a: float, b: float, kind: str = "") -> bool:
    """标 2.7k 用 2.74k 的、标 5k 用 4.99k 的算一样：E24 的值取最近的 E96，最多差 1.5%；E96 里相邻的至少差 2%。晶振要准得多，只有 32.768 kHz 常常写成 32K。"""
    if kind == "Y":
        return abs(a - b) <= 0.004 * max(a, b) or {round(a), round(b)} <= {32000, 32768}
    return abs(a - b) <= 0.015 * max(abs(a), abs(b))


# ---- 商城里的料 ----


@dataclass(frozen=True)
class Stock:
    number: str
    name: str  # 厂家型号
    size: str  # 封装，例如 0603、SOIC-8
    text: str  # 各项参数，例如“阻值:10kΩ;精度:±1%;功率:62.5mW”
    lands: tuple[Land, ...] = ()
    maker: str = ""
    basic: bool = False  # 在嘉立创贴片的基础库里：不另收换料费
    footprint: str = ""  # 封装在元件库里的编号

    def stated(self, name: str) -> str:
        found = re.search(rf"(?:^|[;；])\s*[^:：;；]{{0,6}}{name}[^:：;；]*[:：]\s*([^;；]+)", self.text)
        return found[1].strip() if found else ""

    @property
    def measure(self) -> tuple[str, float] | None:
        """(种类, 值)。芯片、接插件之类没有值的是 None。写着频率的不都是晶振：天线座、蜂鸣器、无线模块也写。"""
        for kind, (_, read, _, name) in _KINDS.items():
            stated = re.sub(r"([\d.]+)mF", lambda m: f"{float(m[1]) * 1000:g}uF", self.stated(name))  # 1000 µF 写成 1mF
            if (kind != "Y" or self.stated("常温频差")) and (values := read(stated, True)):
                return kind, values[0]
        return None

    @property
    def brief(self) -> str:
        size = self.size if self.size not in ("", "-") else ""
        return "，".join(filter(None, [amount(self.measure[1], _KINDS[self.measure[0]][2]) if self.measure else self.name, size]))


def _read_lands(found: dict) -> dict[str, tuple[Land, ...]]:
    """客户端给的封装 → 焊盘。原来以 mil 为单位。"""
    return {key: tuple((str(n), (x0 + x1) / 2 * 0.0254, (y0 + y1) / 2 * 0.0254, (x1 - x0) * 0.0254, (y1 - y0) * 0.0254, bool(hole)) for n, x0, y0, x1, y1, hole in pads) for key, pads in found["lands"].items()}


def _read_stock(part: dict, number: str = "") -> Stock:
    """客户端给的一个料。说明里有的参数写了两遍，只留一遍。"""
    text = "".join(dict.fromkeys(re.findall(r"[^;；]+[;；]?", str(part["text"]))))
    return Stock(number or str(part["number"]), str(part["name"]), str(part["size"]), text, (), str(part.get("maker", "")), bool(part.get("basic")), str(part.get("footprint", "")))


_SHOP_ONLY = "C2295", "C8304"  # 商城里有、客户端自带的元件库里没有的。一个都查不到，就是没有联网，回答的是自带的那份


_OUT_OF_REACH = "嘉立创的元件库查不了，多半是没有联网，或者客户端在“全离线”模式"


@dataclass
class Catalogue:
    """嘉立创的元件库，经客户端查。查过的编号不再查。trouble 不为空：没有查成，写着原因。"""

    client: eda.Client | None = None
    trouble: str = ""
    say: Callable[[str], None] = lambda text: None  # 发出去之前先告诉用户
    found: dict[str, Stock] = field(default_factory=dict)
    asked: set[str] = field(default_factory=set)
    answers: dict[eda.Question, list[Stock]] = field(default_factory=dict)  # 搜过的
    shapes: dict[str, tuple[Land, ...]] = field(default_factory=dict)  # 取过的封装

    def look_up(self, numbers: Iterable[str]) -> None:
        wanted = sorted(set(numbers) - self.asked, key=natural_key)
        if self.trouble or not wanted:
            return
        self.say(f"到嘉立创的元件库查 {len(wanted)} 种立创商城编号，只发编号")
        self._ask(wanted)

    def _ask(self, wanted: list[str]) -> None:
        """照编号查，连同固定的那两个：它们查不到，就是没有联网。"""
        try:
            reply = eda.look_up(self.client, [n for n in wanted if n not in _SHOP_ONLY] + [*_SHOP_ONLY])  # 固定的放在最后：查到它们时还连着网，前面的也都是到商城查的
        except eda.ClientError as exc:
            self.trouble = f"查询时客户端出错了（{str(exc)[:200]}）"
            return
        if reply["trouble"] or not any(n in reply["parts"] for n in _SHOP_ONLY):
            self.trouble = _OUT_OF_REACH + (f"（{str(reply['trouble'])[:200]}）" if reply["trouble"] else "")
            return
        lands = _read_lands(reply)
        self.found |= {n: replace(_read_stock(p, n), lands=lands.get(p["footprint"], ())) for n, p in reply["parts"].items()}
        self.asked |= {*wanted, *_SHOP_ONLY}

    def search(self, questions: list[eda.Question]) -> list[list[Stock]]:
        """在元件库里搜，见 client.search。问过的不再问；没有封装的焊盘，要用的再取。

        搜到的先不作数，搜完再查一次固定的那两个编号，查得到才留下：搜到一半断了网，后面的是客户端自带的旧元件库回答的，分不清从哪一个开始。
        """
        new, again, got = [q for q in dict.fromkeys(questions) if q not in self.answers], True, {}
        if new and not self.trouble and not self.asked:  # 还没有和商城说上过话，先看看是不是真的联着网：断了网，客户端会拿自带的旧元件库来搜
            self._ask([])
        while new and not self.trouble:
            some, new = new[:40], new[40:]
            try:
                reply = eda.search(self.client, some)
            except eda.ClientError as exc:
                self.trouble = f"搜索时客户端出错了（{str(exc)[:200]}）"
                break
            if reply["trouble"] or again and all(answer is None for answer in reply["found"]):
                self.trouble = _OUT_OF_REACH + (f"（{str(reply['trouble'])[:200]}）" if reply["trouble"] else "")
                break
            got |= {q: [_read_stock(p) for p in answer] for q, answer in zip(some, reply["found"]) if answer is not None}
            if missed := [q for q in some if q not in got]:  # 没有问成的不能当成商城里没有：再问一遍，还不行就不做了
                new, again, self.trouble = [*new, *missed], False, "" if again else f"有 {len(missed)} 个词没有搜成，过一会儿再试"
        if got and not self.trouble:
            self._ask([])
        if not self.trouble:
            self.answers |= got
        return [self.answers.get(q, []) for q in questions]

    def with_lands(self, stocks: Iterable[Stock]) -> dict[str, Stock]:
        """取这些料的封装：{编号: 带着焊盘的料}。取不到的，焊盘是空的。"""
        stocks = {s.number: s for s in stocks}
        new = [f for f in dict.fromkeys(s.footprint for s in stocks.values()) if f and f not in self.shapes]
        for at in range(0, len(new) if not self.trouble else 0, 150):
            try:
                self.shapes |= {f: lands for f, lands in _read_lands(eda.footprints(self.client, new[at : at + 150])).items() if lands}  # 没有取到的不记，下次再取
            except eda.ClientError as exc:
                self.trouble = f"取封装时客户端出错了（{str(exc)[:200]}）"
                break
        return {n: replace(s, lands=self.shapes.get(s.footprint, ())) for n, s in stocks.items()}


# ---- 装不装得上 ----


def board_lands(board: Board, component: int, pads: Iterable[Pad] | None = None) -> list[Land]:
    """板上一个器件的焊盘，换到它自己的坐标系里。只是定位用、没有铜的孔不算。pads：已经挑出来的它的焊盘。"""
    c, found = board.components[component], []
    side, a = BOTTOM_LAYER if c.layer == "BOTTOM" else TOP_LAYER, math.radians(-c.rotation)
    for p in board.pads if pads is None else pads:
        if p.component != component or p.graphic or p.hole > 0 and not p.plated:
            continue
        width, height = (v * MM_PER_UNIT for v in p.copper_size(side, board.regions))
        if min(width, height) <= 0:
            continue
        x, y = p.centre(side)
        dx, dy, turn = (x - c.x) * MM_PER_UNIT, (y - c.y) * MM_PER_UNIT, math.radians(p.rotation - c.rotation)
        wide, high = abs(width * math.cos(turn)) + abs(height * math.sin(turn)), abs(width * math.sin(turn)) + abs(height * math.cos(turn))
        found.append((p.name, (dx * math.cos(a) - dy * math.sin(a)) * (-1 if side == BOTTOM_LAYER else 1), dx * math.sin(a) + dy * math.cos(a), wide, high, p.hole > 0))
    return found


_LIKE = "板上的焊盘像 "
_DRAWN = 0.93, 1.1  # 平常画的焊盘：中心距是料长的几倍，焊盘宽是料宽的几倍


def chip_sizes(lands: Sequence[Land]) -> dict[str, float]:
    """两个贴片焊盘离每个尺寸多远，最像的在前。中心距和焊盘宽一起看：0805 的小焊盘，光看中心距和 0603 的差不多。"""
    (_, x0, y0, w0, h0, _), (_, x1, y1, w1, h1, _) = lands
    along, across = math.hypot(x1 - x0, y1 - y0), min(h0, h1) if abs(x1 - x0) >= abs(y1 - y0) else min(w0, w1)
    away = {s: math.hypot(math.log(along / length / _DRAWN[0]), math.log(across / width / _DRAWN[1])) for s, (length, width) in _CHIPS.items()} if along > 0 else dict.fromkeys(_CHIPS, 0.0)
    return dict(sorted(away.items(), key=lambda s: s[1]))


def _overlay(board: Sequence[Land], stock: Sequence[Land]) -> tuple[float, int, float, float]:
    """把料的焊盘套到板上，取套得最好的一种摆法：(每只引脚平均有多少落在板上的焊盘里, 落空的有几只, 用到了几成板上的焊盘, 引脚和它落进的焊盘中心差多少 mm)。

    大小不同的，看小的那个有多少在大的里面。用到几成也要看：小芯片整个摆在一个散热焊盘上，每只引脚也都落在焊盘里。
    """
    corners = lambda p: (p[:, 0] - p[:, 2] / 2, p[:, 0] + p[:, 2] / 2, p[:, 1] - p[:, 3] / 2, p[:, 1] + p[:, 3] / 2)
    middle = lambda p: ((corners(p)[0].min() + corners(p)[1].max()) / 2, (corners(p)[2].min() + corners(p)[3].max()) / 2)
    extremes = lambda p: [int(k) for along in (p[:, 0] + p[:, 1], p[:, 0] - p[:, 1]) for k in (np.argmin(along), np.argmax(along))]
    b, names = np.array([land[1:5] for land in board], dtype=float), [land[0] for land in board]
    s, called = np.array([land[1:5] for land in stock], dtype=float), [land[0] for land in stock]
    pairs = [(names.index(n), k) for k, n in enumerate(called) if n in names][:12]
    bx0, bx1, by0, by1 = corners(b)
    smaller = np.minimum((b[:, 2] * b[:, 3])[:, None], (s[:, 2] * s[:, 3])[None, :])
    best = (-1.0, 0.0, 0, 0.0, 0.0)
    for _ in range(4):
        s = np.column_stack((-s[:, 1], s[:, 0], s[:, 3], s[:, 2]))
        sx0, sx1, sy0, sy1 = corners(s)
        # 外框对外框、重心对重心、编号相同的对编号相同的、四角对四角：两边多出几个定位脚时，光对外框会歪
        for dx, dy in (np.subtract(middle(b), middle(s)), b[:, :2].mean(0) - s[:, :2].mean(0), *(b[i, :2] - s[k, :2] for i, k in (*pairs, *zip(extremes(b), extremes(s))))):
            across = np.minimum(bx1[:, None], sx1 + dx) - np.maximum(bx0[:, None], sx0 + dx)
            along = np.minimum(by1[:, None], sy1 + dy) - np.maximum(by0[:, None], sy0 + dy)
            covered = np.where((across > 0) & (along > 0), across * along, 0.0) / smaller
            into, got = covered.argmax(0), covered.max(0)
            used = len(set(into[got >= 0.1].tolist())) / min(len(b), len(s))
            if got.mean() * used > best[0]:
                best = (got.mean() * used, got.mean(), int((got < 0.1).sum()), used, float(np.median(np.hypot(b[into, 0] - s[:, 0] - dx, b[into, 1] - s[:, 1] - dy))))
    return best[1:]


def misfit(board: Sequence[Land], stock: Stock) -> str:
    """装不上的原因。装得上的、判断不了的是空的。

    界限是拿 189 块板子上厂家型号查得到的 441 个器件、商城编号查得到的 366 行量出来的：报出来的都是真的装不上，没有一个冤枉的。
    """
    if not board or not stock.lands:
        return ""
    ours, theirs, count = sum(land[5] for land in board), sum(land[5] for land in stock.lands), len(stock.lands)
    if not ours and theirs == count:
        return "是直插的，板上是贴片焊盘"
    if len(board) == count == 2 and stock.size in _CHIPS and not ours:
        near, away = next(iter(sizes := chip_sizes(board))), sizes[stock.size]
        return _LIKE + near if away >= 0.4 and away - sizes[near] >= 0.25 else ""
    mean, lost, used, gap = _overlay(board, stock.lands)
    apart = count > 4 and not ours and not theirs and gap >= 0.75 and mean < 0.75  # 宽体的装在窄体的焊盘上，引脚只搭着一半
    if mean >= 0.55 and lost <= count // 5 and used >= 0.6 and not apart:
        return ""
    if ours == len(board) and not theirs:
        return "是贴片的，板上是插件孔"
    if (ours == len(board) or theirs == count) and max(len(board), count) <= 3:
        return ""  # 两三只脚的直插件，引线可以弯
    if mean < 0.5 or used < 0.6 or lost > count / 3 or count <= 4 and lost:
        return "引脚落不到板上的焊盘里"
    return f"引脚和板上的焊盘错开 {gap:.1f} mm" if apart else ""


# ---- 逐个判断 ----


_PACKED = re.compile(r"(?:[-/#,. ]*(?:TRPBF|TRG4|TR13|T/R|TR|TAPE|REEL7|REEL|RL7|RL|R7|PBF|NOPB|[RT]?(?:G4|E4|M3))|-(?:7-F|13-F|7|13|TP|F|G)|,\d{3})+$", re.IGNORECASE)  # 只说包装方式的后缀


def _plain(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def _models(text: str) -> list[str]:
    """文字里像厂家型号的词：字母和两个以上的数字混着写。52MHz、100mA 这样的是数值。只取这几种字符，图上的别的话带不出来。"""
    return [t for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-/.#+=]{3,39}", text)
            if len(re.findall(r"\d", t)) >= 2 and re.search(r"[A-Za-z]", t) and not re.fullmatch(r"[0-9a-f]{20,}|[\d.]+[A-Za-z]{1,4}|C\d+", t)]


def same_model(a: str, b: str) -> bool:
    """是不是同一个型号。包装方式不同的算同一个；一个里面含着另一个，多半是有一边没有写全，或者前面加了厂家名，也不算不同。"""
    x, y = sorted((_plain(_PACKED.sub("", t)) for t in (a, b)), key=len)
    if x and (x == y or len(x) >= 5 and x in y or len(x) >= 4 and y.startswith(x)):
        return True
    # 数都一样，字母只是多几个的也算：LM1117MP-3.3 和 LM1117MPX-3.3，XL1509-5E1 和 XL1509-5.0E1。CH340C 和 CH340G 不是一回事
    numbers = sorted(([float(n) for n in re.findall(r"\d+(?:\.\d+)?", _PACKED.sub("", t))] for t in (a, b)), key=len)
    letters = [re.findall(r"[A-Z]+", _PACKED.sub("", t.upper())) for t in (a, b)]
    within = lambda few, many: (rest := iter(many)) and all(any(group.startswith(one) for group in rest) for one in few)
    return bool(numbers[0]) and numbers[1][:len(numbers[0])] == numbers[0] and (within(*letters) or within(*reversed(letters)))


def judge(part: Marked, stock: Stock, lands: Sequence[Land]) -> tuple[str, dict[str, str]]:
    """(结论, 原因)。原因：value、kind、fit 是对不上的，model、limit 是要确认的。lands：板上的焊盘，不在板上的是空的。"""
    why: dict[str, str] = {}
    labels, values = [text for _, text in part.labels], []
    if stock.measure:
        kind, given = stock.measure
        name, read, unit, _ = _KINDS[kind]
        marked = [(hidden, v) for hidden, text in part.labels for v in read(text, True)]
        marked = [v for hidden, v in marked if not hidden] or [v for _, v in marked]  # 显示在图上的才算数：隐藏的常和编号一样，是照搬来的
        values = marked or [v for text in part.others for v in read(text, False)]
        others = [k for k in _PREFIXES.get(re.match(r"[A-Za-z]*", part.designator)[0].upper(), ()) if k != kind]
        if not values:
            if other := next((k for k in others if any(_KINDS[k][1](text, False) for text in labels)), None):
                why["kind"] = f"图上是{_KINDS[other][0]}，编号是{name}"
        elif not any(_same(v, given, kind) for v in values) and not (marked and _coded(labels, kind, given)):
            why["value" if marked else "model"] = amount(values[0], unit)
        elif given:  # 0 Ω 的不分精度
            why |= _limits(part, stock, kind)
    if not values and not why and stock.name:
        written = [*part.models, *labels, *part.others]
        models = [m for text in (*part.models, *labels) for m in _models(text)]
        if models and not any(same_model(text, stock.name) for text in (*written, *(m for text in written for m in _models(text)))):
            why["model"] = models[0]
    if reason := misfit(lands, stock):
        why["fit"] = reason
    return (WRONG if why.keys() & {"value", "kind", "fit"} else DOUBT if why else GOOD), why


def _coded(labels: list[str], kind: str, value: float) -> bool:
    """标注是印在料上的数字代码：103 是 10 kΩ，电感上的 100 是 10 µH。"""
    return any(re.fullmatch(r"\d{3,4}", t.strip()) and _same(int(t.strip()[:-1]) * 10 ** int(t.strip()[-1]) * {"C": 1e-12, "L": 1e-6}.get(kind, 1), value) for t in labels)


def _limits(part: Marked, stock: Stock, kind: str) -> dict[str, str]:
    """电阻的精度、电容的耐压，比图上要求的低。"""
    unit, name, pattern = ("%", "精度", r"(\d+(?:\.\d+)?)\s*%") if kind == "R" else ("V", "额定电压", r"(?<![\w.])(\d+(?:\.\d+)?)\s*V\b") if kind == "C" else ("", "", "")
    asked = next((float(m[1]) for text in (part.limits.get(unit, ""), *(text for _, text in part.labels)) if (m := re.search(pattern, text))), None) if unit else None
    given = re.search(pattern, stock.stated(name).replace("kV", "000V")) if asked else None
    if not given or (float(given[1]) <= asked if unit == "%" else float(given[1]) >= asked):
        return {}
    return {"limit": f"精度要 ±{asked:g}%，编号是 ±{float(given[1]):g}%" if unit == "%" else f"耐压要 {asked:g} V，编号是 {float(given[1]):g} V"}


# ---- 结果 ----


@dataclass
class Finding:
    """同一个编号、结论也相同的器件。"""

    number: str
    status: str
    written: bool  # 编号在工程的 BOM 里
    stock: Stock | None
    parts: list[Marked] = field(default_factory=list)
    why: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))

    @property
    def designators(self) -> list[str]:
        return sorted({p.designator for p in self.parts}, key=natural_key)

    @property
    def reasons(self) -> list[str]:
        found = {kind: list(dict.fromkeys(texts)) for kind, texts in self.why.items()}
        shown = lambda texts: "、".join(texts[:4]) + (f" 等 {len(texts)} 种" if len(texts) > 4 else "")
        like = [t.removeprefix(_LIKE) for t in found.get("fit", []) if t.startswith(_LIKE)]
        apart = ([_LIKE + "、".join(like)] if like else []) + [t for t in found.get("fit", []) if not t.startswith(_LIKE)]
        return [*([f"图上标的是 {shown(found['value'])}"] if "value" in found else []), *found.get("kind", []), *(f"{t}，装不上" for t in apart),
                *([f"图上写的是 {shown(found['model'])}"] if "model" in found else []), *found.get("limit", [])[:2], *found.get("off", [])]

    @property
    def line(self) -> str:
        what, where = f"{self.number}（{self.stock.brief}）" if self.stock else self.number, _several(self.designators)
        return f"{what}写在 {where}{'' if where.endswith('个') else ' '}上" + (f"：{'；'.join(self.reasons)}" if self.reasons else "")


@dataclass
class PartsReport:
    """trouble 不为空：没有核对，写着原因。"""

    total: int  # 有编号的器件有几个
    findings: list[Finding] = field(default_factory=list)  # 对不上的在前，还写在 BOM 里的最前；然后是要确认的
    trouble: str = ""

    def of(self, status: str) -> list[Finding]:
        return [f for f in self.findings if f.status == status]

    @property
    def rejected(self) -> frozenset[tuple[int, int]]:
        """编号对不上的器件，不能写进 BOM。"""
        return frozenset(unit for f in self.of(WRONG) for p in f.parts for unit in p.units)

    def to_check(self, filling: Filling | None = None) -> Check:
        """filling：这一次还补了料号。"""
        how_many = lambda right: len({p.designator for f in self.findings for p in f.parts if right(p)})
        changed, added = how_many(lambda p: p.original and p.number != p.original), how_many(lambda p: not p.original)
        start = f"图上 {self.total - added} 个器件写着立创商城编号" if self.total > added else "图上没有写立创商城编号" if added or filling else "图上写着立创商城编号"
        start += f"，其中 {changed} 个后来换过" * bool(changed) + f"，{'另有 ' if self.total > added else ''}{added} 个是后来补上的" * bool(added)
        left, lines = (sum(len(n.designators) for n in filling.left), filling.lines) if filling else (0, [])
        both = bool(filling and filling.trouble == self.trouble)
        if filling and filling.trouble and not both:
            start += f"，补料号没有做完：{filling.trouble}"
        if self.trouble:
            return Check("parts", "料号", "skip", f"{start}，没有核对{'，也没有补料号' * both}：{self.trouble}。写进 BOM 的是图上原来的编号，下单之前要自己对一遍", {"components": self.total})
        count = lambda found: sum(len(f.designators) for f in found)
        wrong, doubt, unknown = self.of(WRONG), self.of(DOUBT), self.of(UNKNOWN)
        bare = [f for f in self.findings if f.stock and not f.stock.lands]
        kept, dropped = ([f for f in wrong if f.written == written] for written in (True, False))
        numbers = {f.number for f in self.findings}
        details = {"components": self.total, "numbers": len(numbers), "wrong": count(wrong), "wrong_in_bom": count(kept), "doubt": count(doubt), "unknown": count(unknown)}
        remarked = sum(len(n.designators) for n in filling.filled if n.remark) if filling else 0
        details |= {k: v for k, v in (("changed", changed), ("added", added), ("remarked", remarked), ("left", left)) if v}
        found = [f"有 {count(kept)} 个和图上的值或者板上的封装对不上，还写在工程的 BOM 里"] * bool(kept) + [f"有 {count(dropped)} 个和图上的值或者板上的封装对不上，没有写进 BOM"] * bool(dropped)
        found += [f"有 {count(doubt)} 个的型号或规格和图上写的不同，可能是有意用的替代料"] * bool(doubt)
        found = found or ["逐个查过，没有发现对不上的"] * bool(numbers)
        found += [f"有 {count(unknown)} 个的编号在商城里查不到（{_several([f.number for f in unknown], 3)}）"] * bool(unknown)
        found += [f"有 {count(bare)} 个没有取到封装，只比了值和型号"] * bool(bare)
        found += [f"补上的里有 {remarked} 个要看一眼"] * bool(remarked) + [f"还有 {left} 个没有补上"] * bool(left)
        return Check("parts", "料号", "warn" if wrong or doubt or lines else "pass", f"{start}，共 {len(numbers)} 种：" + "；".join(found) if numbers else f"{start}，" + ("；".join(found) or "也没有要补的"), details, [f.line for f in (*wrong, *doubt)] + lines)

    def to_dict(self) -> dict:
        return {"components": self.total, "trouble": self.trouble, "numbers": [
            {"number": f.number, "status": f.status, "in_bom": f.written, "name": f.stock.name if f.stock else "", "size": f.stock.size if f.stock else "", "components": f.designators, "reasons": f.reasons}
            for f in self.findings]}


def _several(names: Iterable[str], limit: int = 6) -> str:
    names = list(dict.fromkeys(names))
    return "、".join(names[:limit]) + (f" 等 {len(names)} 个" if len(names) > limit else "")


def check_parts(board: Board, design: Design, catalogue: Catalogue, project: dict[str, str] | None = None) -> PartsReport | None:
    """核对图上写着的立创商城编号，project 见 marked()。图上没有编号的返回 None。出了意外，不能连累转换和其余的核对。"""
    found = []
    try:
        return _check(board, found, catalogue) if (found := marked(design, project)) else None
    except eda.Cancelled:
        raise
    except Exception as exc:  # noqa: BLE001
        catalogue.trouble = f"程序出错（{type(exc).__name__}：{exc}）"
        return PartsReport(len(found), trouble=catalogue.trouble)


def _check(board: Board, found: list[Marked], catalogue: Catalogue) -> PartsReport:
    """逐个核对。不在板上的器件没有封装可比，值不同也只提醒：板子上用不到它，不替用户拿掉。"""
    total = len({p.designator for p in found})
    catalogue.look_up(p.number for p in found)
    if catalogue.trouble:
        return PartsReport(total, trouble=catalogue.trouble)
    pads: dict[int | None, list[Pad]] = defaultdict(list)
    for pad in board.pads:
        pads[pad.component].append(pad)
    groups: dict[tuple[str, str, bool], Finding] = {}
    for part in found:
        stock, on_board = catalogue.found.get(part.number), part.component is not None
        status, why = judge(part, stock, board_lands(board, part.component, pads[part.component]) if on_board else []) if stock else (UNKNOWN, {})
        if status == WRONG and not on_board:
            status, why = DOUBT, why | {"off": "板上没有这个器件"}
        group = groups.setdefault((part.number, status, part.written), Finding(part.number, status, part.written, stock))
        group.parts.append(part)
        for kind, text in why.items():
            group.why[kind].append(text)
    return PartsReport(total, sorted(groups.values(), key=lambda f: ([WRONG, DOUBT, UNKNOWN, GOOD].index(f.status), not f.written, -len(f.parts), natural_key(f.number))))
