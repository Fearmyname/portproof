"""补料号：给没有立创商城编号的器件找编号。编号对不上、没有写进 BOM 的，也重新找。

要把型号，或者值和尺寸，发到嘉立创的元件库去搜，所以用户同意才做；核对料号只发编号，见 parts.py。找到的三样都对得上才写进 BOM：

- 型号：图上写着厂家型号的，要一字不差，或者只是包装方式不同；
- 值和规格：没有型号、或者商城里没有这个型号的贴片电阻、电容、磁珠，按值和尺寸把商城里的料全部取回来，挑精度、耐压、介质、功率都不比图上差的，先挑基础库的；
- 封装：它的焊盘套得上板子的焊盘。

电感、电解电容、晶振、接插件、型号没有写全的芯片，光看值和封装分不清能不能互换，图上自己矛盾的也说不准。这些不替用户决定，说明原因，列出候选。
用户或者 AI 助手挑好的编号，也要过值和封装的核对才写进去。
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace

from .client import Question
from .ir import Board, Pad, natural_key
from .parts import _CHIPS, _KINDS, _PACKED, _PREFIXES, WRONG, Catalogue, Land, Marked, Stock, _models, _overlay, _plain, _same, _several, amount, board_lands, chip_sizes, drawn, judge, misfit, same_model
from .schematic import Design

_NOT_BOUGHT = re.compile(r"test[ _-]?(?:point|pad)|测试点|fiducial|光学点|基准点|mark ?点|mount(?:ing)?[ _-]?holes?|定位孔|安装孔|net[ _-]?tie|solder[ _-]?(?:bridge|jumper)|jumper[ _-]?solder|\blogo|title[ _-]?block", re.IGNORECASE)


class FillError(Exception):
    pass


# ---- 图上要的是什么 ----


@dataclass(frozen=True)
class Spec:
    """按值配的时候，料要够得上什么。图上没有写的是 None 或者空的。"""

    kind: str  # R、C、FB
    value: float
    size: str  # 0402
    tolerance: float | None = None  # ±%
    spread: float | None = None  # ±pF
    volts: float | None = None
    watts: float | None = None
    drift: float | None = None  # ppm/℃
    amps: float | None = None
    grade: str = ""  # 介质，例如 X7R


_CATEGORY = {"R": ("电阻", "贴片电阻"), "C": ("电容", "贴片电容(MLCC)"), "FB": ("磁珠/滤波器/EMI优化", "磁珠")}  # 商城里的分类
_GRADES = {"C0G": 6, "X8R": 5, "X7R": 4, "X7S": 3, "X7T": 3, "X6S": 2, "X5R": 1, "Y5V": 0, "Z5U": 0}  # 大的可以代替小的
_GRADE = re.compile(r"X[5-8][RSTP]|Y5V|Z5U|C0G|COG|NP0|NPO", re.IGNORECASE)
_POLAR = re.compile(  # 3528、7343 这些是钽电容的外形代号，陶瓷电容不用
    r"elec|elko|cap_?pol|polar|tantal|\btant?\b|钽|电解|铝|(?<![a-z])alu(?:m|_|\b)|\bcase[-_ ]?[a-ev]\b|\beia[-_ ]?\d{4}|(?<!\d)(?:1411|3528|2312|6032|2917|7343|7360)(?!\d)|polymer|固态|super ?cap|超级电容|\bfilm|薄膜|安规|\b[xy][12]\b", re.IGNORECASE)
_SPECIAL = re.compile(r"\b[np]tc\b|therm|varist|压敏|热敏|fus[ei]|保险|array|network|排阻|shunt|sens[ei]|检测|采样|surge|浪涌|sul(?:f|ph)ur|硫|\bpot\b|potentio|trim|可调|电位器", re.IGNORECASE)
_BEAD = re.compile(r"ferrite|bead|磁珠|@ ?\d+ ?mhz", re.IGNORECASE)
_METRIC = {"1005": "0402", "1608": "0603", "2012": "0805", "2125": "0805", "3216": "1206", "3225": "1210", "4532": "1812", "5025": "2010", "6332": "2512", "6432": "2512"}
_IPC = re.compile(r"(?:RES|CAP|IND|LED|FUS|BEA)C(\d{4})X?\d*", re.IGNORECASE)  # IPC 的封装名写的是公制：RESC0603X28N 是 0201，RESC1608X55N 是 0603
_SIZE = re.compile(rf"(?<![\d.])({'|'.join([*_CHIPS, *_METRIC])})(?![\d.])")


def _grade(text: str) -> str:
    """文字里的介质。NP0 就是 C0G。"""
    found = _GRADE.search(text)
    return found[0].upper().replace("COG", "C0G").replace("NP0", "C0G").replace("NPO", "C0G") if found else ""


def _size(lands: Sequence[Land], texts: Iterable[str]) -> str:
    """片式元件的尺寸。封装名、标注里写着的，焊盘也像，才算；没有写的，焊盘要明显像其中一个。0603 可能是公制的（就是 0201），看焊盘分得出来。"""
    if len(lands) != 2 or any(land[5] for land in lands):
        return ""
    away = chip_sizes(lands)
    near, second = list(away)[:2]
    close = lambda size: away[size] < 0.4 or away[size] - away[near] < 0.25  # 和 misfit() 的界限相同
    texts = list(texts)
    said = [{"0603": "0201", **_METRIC}.get(m, "") for text in texts for m in _IPC.findall(text)] + [_METRIC.get(m, m) for text in texts for m in _SIZE.findall(_IPC.sub(" ", text))]
    if found := next((size for size in said if size in away and close(size)), None):
        return found
    if said:
        return "0201" if "0603" in said and near == "0201" else ""
    return near if away[near] < 0.3 and away[second] - away[near] > 0.15 else ""


def _strictest(pattern: str, texts: Iterable[str], scale=lambda m: float(m[1]), pick=max) -> float | None:
    """几处写得不同的，照最严的。"""
    return pick((scale(m) for text in texts for m in re.finditer(pattern, text)), default=None)


def _kind(part: Marked, words: str) -> str:
    letters = re.match(r"[A-Za-z]*", part.designator)[0].upper()
    kinds = _PREFIXES.get(letters, ())
    if not kinds:  # 位号不按规矩写的，例如 P_R3、CINH
        chip = lambda letter, word: re.search(rf"\b{word}\b|(?:^|[\W_]){letter}[a-z]?[-_]?(?:{'|'.join([*_CHIPS, *_METRIC])})(?!\d)", words, re.IGNORECASE)
        return "R" if chip("r(?:es)?", "res(?:istor)?s?") or "电阻" in words else "C" if chip("c(?:ap)?", "cap(?:acitor)?s?") or "电容" in words else ""
    return kinds[0] if len(kinds) == 1 else "FB" if _BEAD.search(words) else "L"


def spec_of(part: Marked, lands: Sequence[Land], package: str) -> tuple[Spec | None, str]:
    """这个器件能不能按值配：(要够得上什么, 不能的原因)。"""
    labels = [text for _, text in part.labels]
    words = " ".join([package, *labels, *part.others])
    kind = _kind(part, words)
    if kind not in _CATEGORY:
        return None, ""
    name, read, unit, _ = _KINDS[kind]
    shown = [v for hidden, text in part.labels if not hidden for v in read(text, True)]
    every = [v for text in labels for v in read(text, True)]
    values, told = shown or every, read(part.description, False)
    if not values:
        return None, f"图上没有标{name}的值" + (f"，只有说明里写着 {amount(told[0], unit)}，说明常是照搬来的" if told else "")
    if other := next((v for v in every if not _same(v, values[0])), None):
        return None, f"图上标着几个不同的值：{amount(values[0], unit)}、{amount(other, unit)}"
    if told and not any(_same(v, values[0]) for v in told):
        return None, f"图上自己矛盾：标的是 {amount(values[0], unit)}，说明里写的是 {amount(told[0], unit)}"
    if special := (_POLAR if kind == "C" else _SPECIAL).search(re.sub(r"无极性|no[nt]?[ -]?polar\w*", "", words, flags=re.IGNORECASE)):
        return None, f"不是普通的贴片{name}（{special[0]}）"
    if kind == "R" and 0 < values[0] < 1:
        return None, "小于 1 Ω 的电阻要看功率和温漂"
    if not (size := _size(lands, [package, *labels, *part.limits.values(), *part.others])):
        return None, "看不出是哪个尺寸的贴片元件" if len(lands) == 2 else "不是两个焊盘的贴片元件"
    texts = [*labels, *part.limits.values(), part.description]
    number, of = r"(\d+(?:\.\d+)?)", lambda unit: rf"(?<![\w./])(\d*\.?\d+) ?({unit})(?![A-Za-z])"  # 1/16W 不是 16 W
    grades = [_grade(g) for text in texts for g in re.findall(rf"(?i)(?<![A-Za-z0-9])(?:{_GRADE.pattern})(?![A-Za-z0-9])", text)] or [_grade(text) for text in (*part.models, *part.others[-1:]) if _GRADE.search(text)]  # 型号里也写着：C1608X7R1H105K
    return Spec(
        kind, values[0], size, _strictest(rf"{number} ?%", texts, pick=min) if kind != "FB" and values[0] else None,
        _strictest(rf"(?:±|\+/?-) ?{number} ?pF", texts, pick=min) if kind == "C" else None,
        _strictest(r"(?<![\w.])(\d+(?:\.\d+)?) ?([kK]?)V(\d?)(?:DC)?(?![A-Za-z])", texts, lambda m: float(m[1] + f".{m[3] or 0}" * ("." not in m[1])) * (1000 if m[2] else 1)) if kind == "C" else None,
        max((w for w in (_strictest(r"(\d+) ?/ ?(\d+) ?[wW]", texts, lambda m: int(m[1]) / max(int(m[2]), 1)), _strictest(of("m?[wW]"), texts, lambda m: float(m[1]) / (1000 if m[2][0] == "m" else 1))) if w), default=None) if kind == "R" else None,
        _strictest(rf"{number} ?ppm", texts, pick=min) if kind == "R" and values[0] else None,
        _strictest(of("m?A"), texts, lambda m: float(m[1]) / (1000 if m[2][0] == "m" else 1)) if kind == "FB" else None,
        max(grades, key=lambda g: _GRADES.get(g, 0), default="") if kind == "C" else "",
    ), ""


_GENERIC = re.compile(  # 说的是封装、尺寸、数值，不是型号：RES0402、HDR1x2、D6.3xL5.4mm、1.5uH/1.7A
    rf"(?:[A-Z]+[-_]?)?(?:{'|'.join([*_CHIPS, *_METRIC])})(?:[-_]?[A-Z]+)?"
    r"|(?:HDR|HEADER|CONN?|PINS?|SOCKET|SIP|DIP|IDC|USB|LED|SW|XTAL|SMD|SMT|SOT|SOIC|T?SSOP|SOP|[A-Z]*QFN|[A-Z]*QFP|BGA|TO|SOD|RES|CAP|IND|CMP|TEMP|PCB)[-_ ]?[\dX.*\-_T]+[A-Z]{0,3}"
    r"|[A-Z]{0,2}[\d.]+(?:MM)?(?:[X*][A-Z]{0,2}[\d.]+(?:MM)?)+(?:-?\d*P)?"
    r"|(?=.*[A-Z%])[\d.]+(?:[PNUµμMKGR]?(?:[FHΩRVAWJ]|HZ|OHM)?|%)\d*(?:[/_,+\-][\d.]+(?:[PNUµμMKGR]?(?:[FHΩRVAWJ]|HZ|OHM)?|%)\d*)*", re.IGNORECASE)


def models_of(part: Marked) -> tuple[list[str], bool, str]:
    """(图上写着的厂家型号, 是不是专门写在那里的, 说不准的原因)。

    先看专门写型号的参数，再看标注，然后是库元件名、说明；只用最前面有的那一处，后面的常是照搬来的。接插件有纯数字的型号，只在前两处认。
    """
    whole = lambda text, least: [t] if (t := text.strip()) and re.fullmatch(rf"[A-Za-z0-9][A-Za-z0-9\-/.#+=(),_]{{{least - 1},39}}", t) and re.search(r"\d", t) and re.search(r"[A-Za-z]", t) else []
    digits = lambda text: re.findall(r"(?<![\w.\-])\d[\d\-]{6,20}\d(?![\w.\-])", text)
    levels = [[m for m in dict.fromkeys(re.sub(r"_C\d+$", "", m) for m in found) if not _GENERIC.fullmatch(m)] for found in (
        [m for text in part.models for m in (*whole(text, 4), *_models(text), *digits(text))], [m for _, text in part.labels for m in (*whole(text, 6), *_models(text), *digits(text))],
        _models(part.others[-1] if part.others and part.others[-1] != part.description else ""), _models(part.description))]
    best = next((k for k, found in enumerate(levels) if found), 0)
    if levels[0] and levels[1] and not any(same_model(a, b) for a in levels[0] for b in levels[1]):
        return [levels[1][0], levels[0][0]], True, f"图上写着两个型号：{levels[1][0]} 和 {levels[0][0]}"
    return levels[best][:3], best < 2, ""


# ---- 料够不够格 ----


def _figure(text: str) -> float | None:
    """62.5mW、1/16W、1kV、±100ppm/℃ 里的数，按基本单位。"""
    if m := re.search(r"(\d+) ?/ ?(\d+)", text):
        return int(m[1]) / max(int(m[2]), 1)
    m = re.search(r"(\d+(?:\.\d+)?) ?([mkK]?)", text)
    return float(m[1]) * {"m": 1e-3, "k": 1e3, "K": 1e3}.get(m[2], 1) if m else None


def _tolerance(stock: Stock, value: float) -> float | None:
    """精度，%。几皮法的电容写的是 ±0.25pF，换算过来。"""
    if m := re.search(r"(\d+(?:\.\d+)?) ?(%|pF)", stock.stated("精度")):
        return float(m[1]) if m[2] == "%" else float(m[1]) * 1e-10 / value if value else None
    return None


def lacks(spec: Spec, stock: Stock) -> str:
    """按值配的时候，这个料哪里不够格。都够的是空的。"""
    given = stock.measure
    if given is None or given[0] != spec.kind:
        return "商城没有写值"
    if abs(given[1] - spec.value) > 0.005 * max(given[1], spec.value):
        return "值不同"
    if stock.size != spec.size:
        return "尺寸不同"
    said, tolerance = {name: _figure(text) if (text := stock.stated(name)) else None for name in ("额定电压", "功率", "额定电流")}, _tolerance(stock, spec.value)
    asked = min((t for t in (spec.tolerance, spec.spread and spec.spread * 1e-10 / spec.value) if t), default=None)
    if asked and (tolerance is None or tolerance > asked * 1.001):
        return "精度低"
    if spec.volts and (said["额定电压"] or 0) < spec.volts:
        return "耐压低"
    if spec.watts and (said["功率"] or 0) < spec.watts * 0.95:  # 0.063 W 就是 1/16 W
        return "功率低"
    if spec.amps and (said["额定电流"] or 0) < spec.amps:
        return "电流小"
    if spec.drift and spec.drift < 100 and not ((drift := _figure(stock.stated("温度系数"))) and drift <= spec.drift):
        return "温漂大"
    if spec.kind == "C" and _GRADES.get(_grade(stock.stated("温度系数")), -1) < _GRADES.get(spec.grade, 1):  # 图上没有写介质的，不用 Y5V
        return "介质差"
    return ""


_SHORT = ("精度低", "耐压低", "功率低", "介质差", "电流小", "温漂大")  # 值和尺寸都对，规格差一点的
_MAKERS = re.compile(r"YAGEO|国巨|UNI-?ROYAL|厚声|SAMSUNG|三星|murata|村田|风华|三环|TDK|KEMET|AVX|PANASONIC|松下|VISHAY|威世|ROHM|罗姆|TAIYO|太诱|WALSIN|华新科|RALEC|旺诠|Viking|光颉|天二|大毅|KOA|Sunlord|顺络", re.IGNORECASE)


def _preference(spec: Spec, stock: Stock) -> tuple:
    """够格的里面先挑哪个：基础库的；规格离图上要的最近的，图上没有写的照常用的来；常见厂家的；编号小的，上架早。"""
    volts, tolerance = _figure(stock.stated("额定电压")) or 0, _tolerance(stock, spec.value)
    apart = int(abs(math.log2(max(tolerance, 0.01) / (spec.tolerance or {"R": 1, "C": 10 if spec.value >= 1e-9 else 5}.get(spec.kind, 25))))) if tolerance else 9  # 差不到一倍的算一样
    small = spec.kind == "C" and not spec.grade and spec.value <= 1e-10 and _grade(stock.stated("温度系数")) != "C0G"  # 100 pF 以下的都用 C0G
    if spec.kind == "C" and not spec.volts:  # 图上没有写耐压：50 V 以内挑高的
        volts = (-min(volts, 50), volts)
    if spec.kind == "FB" and not spec.amps:  # 没有写电流的磁珠，挑电流大的
        volts = -(_figure(stock.stated("额定电流")) or 0)
    return (small, not stock.basic, volts, apart, not _MAKERS.search(stock.maker), natural_key(stock.number))


def _exact(asked: str, given: str) -> int:
    """2：型号一字不差；1：只差包装方式，或者 5 写成了 5.0；0：不是同一个。商城有时在型号后面加上自己的编号。"""
    given = re.sub(r"_C\d+$", "", given.strip())
    if _plain(asked) == _plain(given):
        return 2
    pieces = [[float(t) if t[0].isdigit() else t for t in re.findall(r"\d+(?:\.\d+)?|[A-Z]+", _PACKED.sub("", text.upper()))] for text in (asked, given)]
    return int(pieces[0] == pieces[1] and len(_plain(_PACKED.sub("", asked))) >= 5)


def fits(lands: Sequence[Land], stock: Stock) -> bool:
    """确实套得上。misfit() 只在肯定装不上时才说话，这里反过来：没有取到封装、说不准的，都不算套得上。

    界限是拿 226 个编号本来就对的器件（三个焊盘以上）量的：220 个盖住了板上全部的焊盘，最少的盖住六成。
    """
    if not lands or not stock.lands or misfit(lands, stock):
        return False
    mean, lost, used, _ = _overlay(lands, stock.lands)
    covered = used * min(len(lands), len(stock.lands)) / len(lands)
    if all(land[5] for land in (*lands, *stock.lands)) and len(lands) == len(stock.lands) <= 3:
        return True  # 两三只脚的直插件，引线可以弯
    return bool(mean >= 0.5 and not lost and used >= 0.75 and covered >= 0.6 and len(stock.lands) <= len(lands) + 1)


# ---- 找 ----


@dataclass
class Need:
    """一组要找编号的器件：图上写的、板上画的都一样。"""

    parts: list[Marked]
    lands: list[Land]
    package: str  # PcbDoc 里的封装名
    spec: Spec | None = None
    models: list[str] = field(default_factory=list)
    named: bool = False  # 型号是专门写在参数或者标注里的，不是从库元件名、说明里猜的
    doubt: str = ""  # 图上自己说不准，不能替用户定的
    clash: bool = False  # 型号的值和标的不同
    stock: Stock | None = None  # 补上的料
    how: str = ""  # model：型号一样；value：值、尺寸和规格都够；given：用户或者 AI 助手挑的。没有补上的是空的
    remark: str = ""  # 补上了，但要用户看一眼的
    reason: str = ""  # 没有补上的原因
    options: list[Stock] = field(default_factory=list)  # 没有补上的，可以从这里面挑

    @property
    def designators(self) -> list[str]:
        return sorted({p.designator for p in self.parts}, key=natural_key)

    @property
    def label(self) -> str:
        """图上写的，给人看：标注，加上型号。"""
        texts = [text for hidden, text in self.parts[0].labels if not hidden] or [text for _, text in self.parts[0].labels] or self.parts[0].others[-1:]
        return " ".join(dict.fromkeys([*texts[:1], *self.models[:1]]))


@dataclass
class Filling:
    """补料号的结果，证书怎么写见 parts.PartsReport.to_check。trouble 不为空：没有做完，写着原因。"""

    needs: list[Need] = field(default_factory=list)
    unfitted: int = 0  # 图上标着不装的，没有找
    unused: list[str] = field(default_factory=list)  # 挑好的里面没有用上的位号
    trouble: str = ""

    @property
    def filled(self) -> list[Need]:
        return [n for n in self.needs if n.stock]

    @property
    def left(self) -> list[Need]:
        return [n for n in self.needs if not n.stock]

    @property
    def numbers(self) -> dict[tuple[int, int], str]:
        """写进工程的：(第几页, 器件记录) → 编号。"""
        return {unit: n.stock.number for n in self.filled for p in n.parts for unit in p.units}

    @property
    def lines(self) -> list[str]:
        """要用户看一眼的：补上了、但有说明的，和没有补上的。"""
        remarked: dict[tuple[str, str], list[str]] = defaultdict(list)
        for n in self.filled:
            if n.remark:
                remarked[f"{n.stock.number}（{n.stock.brief}）", n.remark].extend(n.designators)
        return [f"补的 {what}在 {_several(where)}{'' if len(where) > 6 else ' '}上：{remark}" for (what, remark), where in remarked.items()] + [
            f"{_several(n.designators)}{'' if len(n.designators) > 6 else ' '}没有补上：{n.reason}" + (f"。候选：{'、'.join(f'{o.number}（{o.name}，{o.size}）' for o in n.options)}" if n.options else "") for n in self.left] + (
            [f"{_several(self.unused)} 挑的编号没有用上：板上没有这个位号，或者它已经有对的编号"] if self.unused else [])

    def to_dict(self) -> dict:
        about = lambda s: {"number": s.number, "name": s.name, "size": s.size, "text": s.text, "maker": s.maker, "basic": s.basic}
        same: dict[tuple, list[Need]] = defaultdict(list)  # 图上写的一样、补的也一样的合在一起
        for n in self.filled:
            same[n.stock.number, n.how, n.remark, n.label].append(n)
        return {"trouble": self.trouble, "unfitted": self.unfitted, "unused": self.unused,
                "filled": [{**about(some[0].stock), "how": how, "remark": remark, "label": label, "components": sorted((d for n in some for d in n.designators), key=natural_key)} for (_, how, remark, label), some in same.items()],
                "left": [{"label": n.label, "package": n.package, "reason": n.reason, "components": n.designators, "options": [about(o) for o in n.options]} for n in self.left]}


def _copied(parts: list[Marked]) -> set[str]:
    """跟着符号抄来、没有改的文字：同样的型号、说明、隐藏的标注，旁边看得见的标注却是不同的值。X39 的 5.1k、1M、330R 都写着同一个 0 Ω 的型号。"""
    beside: dict[str, list[float]] = defaultdict(list)
    for part in parts:
        kinds = _PREFIXES.get(re.match(r"[A-Za-z]*", part.designator)[0].upper(), ())
        for kind in kinds:
            read = _KINDS[kind][1]
            if not (shown := [v for hidden, text in part.labels if not hidden for v in read(text, True)]):
                continue
            for text in {*part.models, *(t for hidden, t in part.labels if hidden and (read(t, True) or _models(t))), *([part.description] if read(part.description, False) else [])}:
                if not any(_same(shown[0], v, kind) for v in beside[text]):
                    beside[text].append(shown[0])
            break
    return {text for text, values in beside.items() if len(values) > 1}


def needs_of(board: Board, design: Design, project: dict[str, str] | None = None) -> Filling:
    """板上要买、又没有编号的器件，写的和画的都一样的归成一组。测试点、定位孔不用买；标着不装的不找。project：工程里现在的编号，见 parts.drawn。"""
    pads: dict[int | None, list[Pad]] = defaultdict(list)
    for pad in board.pads:
        pads[pad.component].append(pad)
    found, groups, parts = Filling(), {}, drawn(design, project)
    copied = _copied(parts)
    for part in parts:
        if part.component is None or part.number and part.written:
            continue
        lands, package = board_lands(board, part.component, pads[part.component]), board.components[part.component].footprint
        if copied:
            stale = part.description in copied
            part = replace(part, models=[m for m in part.models if m not in copied], labels=[(hidden, t) for hidden, t in part.labels if not (hidden and t in copied)],
                           description="" if stale else part.description, others=[t for t in part.others if not (stale and t == part.description)])
        labels = [text for _, text in part.labels]
        if not lands or _NOT_BOUGHT.search(" ".join([package, *labels, *part.others])) or len(lands) == 1 and not part.models:
            continue
        if not part.fitted:
            found.unfitted += 1
            continue
        key = (re.match(r"[A-Za-z]*", part.designator)[0].upper(), *labels, "", *part.models, "", *part.others, *part.limits.values(), package, tuple(sorted((n, *(round(v, 1) for v in place)) for n, *place in lands)))
        groups.setdefault(key, Need([], lands, package)).parts.append(part)
    found.needs = sorted(groups.values(), key=lambda n: natural_key(n.designators[0]))
    return found


def _refuse(need: Need, stock: Stock) -> tuple[str, bool]:
    """型号对得上的料为什么不能用，值是不是和图上的矛盾。能用的，原因是空的。"""
    status, why = judge(need.parts[0], stock, need.lands)
    unit = lambda: _KINDS[stock.measure[0]]
    if status == WRONG and "value" in why:
        return f"型号 {stock.name} 和图上标的对不上：它是 {amount(stock.measure[1], unit()[2])}，图上标的是 {why['value']}", True
    if status == WRONG:
        return f"型号 {stock.name} 装不上这块板：" + "；".join(text for kind, text in why.items() if kind in ("kind", "fit")), False
    if stock.measure is None and _kind(need.parts[0], need.package) in _CATEGORY:
        return f"商城没有写 {stock.name} 的值，核对不了", False
    if not fits(need.lands, stock):
        return f"型号 {stock.name} 有，但是焊盘和板上的套不上" if stock.lands else f"型号 {stock.name} 有，但是没有取到它的封装，核对不了", False
    return "", False


def _stem(model: str) -> str:
    """型号的前半截，用来找同一系列的：TPS74801RGWRM3 → TPS74801。"""
    found = re.match(r"[A-Za-z]*-?\d+", model)
    return found[0] if found and 5 <= len(found[0]) <= len(model) - 2 else ""


def _by_model(needs: list[Need], catalogue: Catalogue) -> None:
    """按厂家型号找。图上写着两个型号的，另一个的值或者封装对不上，才能定。型号没有写全、商城里没有的，列出相近的。"""
    needs = [n for n in needs if n.models]
    ask = lambda model: Question(model, count=200, start=_plain(model)[:5])  # 短的型号，例如 SS34，名字里碰巧有它的很多
    answers = iter(catalogue.search([ask(model) for n in needs for model in n.models]))
    found = [{s.number: s for _ in n.models for s in next(answers)} for n in needs]
    near = lambda need, stocks: sorted((s for s in stocks if any(_exact(m, s.name) or same_model(m, s.name) for m in need.models)), key=lambda s: (-max(_exact(m, s.name) for m in need.models), not s.basic, natural_key(s.number)))
    short = [k for k, n in enumerate(needs) if not n.spec and not near(n, found[k].values())]
    for k, more in zip(short, catalogue.search([ask(_stem(needs[k].models[0]) or needs[k].models[0]) for k in short])):
        found[k] = {s.number: s for s in more}
    listed = [near(n, stocks.values())[:6] for n, stocks in zip(needs, found)]
    measured = catalogue.with_lands(s for some in listed for s in some)
    for need, some in zip(needs, listed):
        some = [measured[s.number] for s in some]
        same = [s for s in some if any(_exact(m, s.name) for m in need.models)]
        refused = {s.number: _refuse(need, s) for s in same}
        good = [s for s in same if not refused[s.number][0]]
        if need.doubt and good:  # 另一个型号在商城里有，值或者封装对不上，就排除了
            settled = lambda m: any(_exact(m, s.name) for s in good) or (mine := [s for s in same if _exact(m, s.name)]) and all(refused[s.number][0] for s in mine)
            if all(same_model(good[0].name, s.name) for s in good) and all(settled(m) for m in need.models):
                need.doubt = ""
        if good and not need.doubt:
            need.stock, need.how = good[0], "model"
            continue
        need.clash = any(clash for _, clash in refused.values())
        need.reason = need.doubt or next((why for why, _ in refused.values() if why), "")
        need.options = (good or same or [s for s in some if not misfit(need.lands, s)])[:3]
        if not same:
            need.reason = need.doubt or (f"图上只写着 {need.models[0]}，分不清是哪一种" if need.options else f"商城里没有 {need.models[0]}" if need.named else "")


def _as_sold(value: float, kind: str) -> str:
    """商城里值的写法：4.99kΩ、100nF、2.2uH。"""
    return amount(value, _KINDS[kind][2]).replace(" ", "").replace("µ", "u")


def _question(spec: Spec, basic: bool) -> Question:
    """磁珠的 220Ω@100MHz 搜不准，把这个尺寸的全部取回来，最多的 0603 有一千三百多个。"""
    if spec.kind == "FB":
        return Question(spec.size, _CATEGORY["FB"], spec.size, 3000, rounds=10)
    return Question(f"{_as_sold(spec.value, spec.kind)} {spec.size}{' 基础库' * basic}", _CATEGORY[spec.kind], spec.size, 50 if basic else 3000, rounds=1 if basic else 10)


def _by_value(needs: list[Need], catalogue: Catalogue, ahead: Sequence[Question] = ()) -> None:
    """按值和尺寸配。先问基础库的，不够格再把这个值、这个尺寸的全部取回来挑。ahead：后面要问的，一起问省时间。"""
    for basic in (True, False):
        todo = sorted((n for n in needs if n.spec and not n.stock and not (basic and n.spec.kind == "FB")), key=lambda n: n.spec.kind != "FB")  # 磁珠要取回来的最多，先问
        answers = catalogue.search([_question(n.spec, basic) for n in todo] + [*ahead] * (not basic))
        good = [sorted((s for s in found if not lacks(n.spec, s)), key=lambda s: _preference(n.spec, s))[:4] for n, found in zip(todo, answers)]
        measured = catalogue.with_lands(s for found in good for s in found)
        for need, found, all_of_them in zip(todo, good, answers):
            need.stock = next((m for s in found if fits(need.lands, m := measured[s.number])), None)
            if need.stock and (need.clash or need.doubt):  # 型号和标的值矛盾，或者写着两个型号：照标的值配出来的只能当候选
                need.options, need.stock, need.spec = [need.stock, *need.options][:3], None, None
            elif need.stock:
                need.how, spec = "value", need.spec
                unsaid = "耐压" * (spec.kind == "C" and not spec.volts) + "电流" * (spec.kind == "FB" and not spec.amps)
                given = need.stock.stated("额定电压" if spec.kind == "C" else "额定电流") or "没有写"
                need.remark = f"图上没有写{unsaid}，选的是 {given}" if unsaid else ""
                if need.named:
                    need.remark = "；".join(filter(None, [f"{need.reason or '商城里没有 ' + need.models[0]}，按图上写的值和规格换的", need.remark]))
                need.reason, need.options = "", []
            elif not basic:
                why = Counter(lacks(need.spec, s) for s in all_of_them)
                right = sum(n for reason, n in why.items() if reason not in ("值不同", "商城没有写值", "尺寸不同"))
                asked = f"{amount(need.spec.value, _KINDS[need.spec.kind][2])}、{need.spec.size} 的{_KINDS[need.spec.kind][0]}"
                need.reason = "；".join(filter(None, [need.reason, f"商城里 {right} 个 {asked}都不够格：" + "、".join(f"{reason} {n} 个" for reason, n in why.most_common(6) if reason in _SHORT) if right else f"商城里没有搜到 {asked}"]))
                need.options = need.options or sorted((s for s in all_of_them if lacks(need.spec, s) in _SHORT), key=lambda s: _preference(need.spec, s))[:3]


_ACTIVE, _PASSIVE = re.compile(r"oscillator|有源|钟振|tcxo|\bxo\b", re.IGNORECASE), re.compile(r"crystal|晶体|无源|xtal", re.IGNORECASE)
_SIMILAR = {  # 种类 → [(图上写着这样的词, 分类)]；一个词也没有的，几类都找
    "L": [("", ("电感/线圈/变压器", "功率电感")), ("", ("电感/线圈/变压器", "贴片电感"))],
    "Y": [(_PASSIVE.pattern, ("振荡器/谐振器", "无源晶振")), (_ACTIVE.pattern, ("振荡器/谐振器", "有源晶振"))],
    "C": [("elec|elko|alum|电解|铝", ("电容", "贴片型铝电解电容")), ("tantal|钽", ("电容", "钽电容"))]}
_LAMP, _COLOURS = ("光电器件", "发光二极管/LED"), {"红色": "red|红", "绿色": "green|emerald|绿", "蓝色": "blue|蓝", "黄色": "yellow|黄", "白色": "white|白", "橙色": "orange|橙", "琥珀色": "amber|琥珀"}


def _unlike(lands: Sequence[Land], stock: Stock) -> float:
    """两边焊盘的外框差多少，0 是一样大。两个焊盘的元件，小的摆在大的焊盘上也算套得上，要靠这个分出先后。"""
    def frame(found: Sequence[Land]) -> list[float]:
        return sorted(max(land[k] + land[k + 2] / 2 for land in found) - min(land[k] - land[k + 2] / 2 for land in found) for k in (1, 2))

    return sum(abs(math.log(a / b)) for a, b in zip(frame(lands), frame(stock.lands)))


def _similar(needs: list[Need]) -> list[tuple[Need, list[Question], Callable[[Stock], object]]]:
    """值相同的电感、晶振、电解电容，颜色和尺寸相同的指示灯，去哪里找：[(哪一组, 问什么, 哪些算)]。"""
    found = []
    for need in needs:
        if need.stock or need.spec or need.options and not need.clash:
            continue
        part = need.parts[0]
        labels = [text for _, text in part.labels]
        words = " ".join([need.package, *labels, *part.others])
        kind, colours = _kind(part, words), [name for name, said in _COLOURS.items() if re.search(rf"(?<![A-Za-z])(?:{said})(?![a-z])", words, re.IGNORECASE)]
        values = [v for text in labels for v in _KINDS[kind][1](text, True)] if kind in _SIMILAR else []
        if values and values[0] and all(_same(v, values[0], kind) for v in values):
            asked = _strictest(r"(?<![\w.])(\d+(?:\.\d+)?) ?V(?![A-Za-z])", [*labels, *part.limits.values(), part.description]) if kind == "C" else None
            categories = [category for hint, category in _SIMILAR[kind] if hint and re.search(hint, words, re.IGNORECASE)] or [category for _, category in _SIMILAR[kind]]
            questions = [Question(_as_sold(values[0], kind), category, count=500, rounds=2) for category in categories]
            found.append((need, questions, lambda s, kind=kind, value=values[0], asked=asked: (m := s.measure) and m[0] == kind and _same(m[1], value, kind) and (not asked or (_figure(s.stated("额定电压")) or 0) >= asked)))
        elif not kind and len(colours) == 1 and re.search(r"(?<![A-Za-z])led|发光|指示灯", f"{part.designator} {words}", re.IGNORECASE) and (size := _size(need.lands, [need.package, *labels, *part.others])):
            found.append((need, [Question(size, _LAMP, size, 1000, rounds=2)], lambda s, colour=colours[0]: re.fullmatch(rf"\W?[翠冰]?{colour}", s.stated("发光颜色"))))
    return found


def _suggest(needs: list[Need], catalogue: Catalogue) -> None:
    """焊盘也套得上的，给用户当候选。能不能互换还要看电流、负载电容这些，不替用户定。"""
    todo = _similar(needs)
    answers = iter(catalogue.search([q for _, questions, _ in todo for q in questions]))
    good = [sorted({s.number: s for _ in questions for s in next(answers) if right(s) and not _differs(need.parts[0], s)[0]}.values(), key=lambda s: (not s.basic, len(_differs(need.parts[0], s)[1]), not _MAKERS.search(s.maker), natural_key(s.number)))[:80] for need, questions, right in todo]
    measured = catalogue.with_lands(s for found in good for s in found)
    for (need, *_), found in zip(todo, good):
        written = set(re.findall(r"\d+(?:\.\d+)?", need.package))  # 封装名里写着 D6.3 的，先列直径 6.3 的
        near = [((apart >= 0.25, len(_differs(need.parts[0], m)[1]), not written & set(re.findall(r"\d+(?:\.\d+)?", m.size)), round(apart, 1)), m) for s in found if fits(need.lands, m := measured[s.number]) and (apart := _unlike(need.lands, m)) < 0.5]
        need.options = [*(m for _, m in sorted(near, key=lambda o: o[0])), *need.options][:3]


def read_choices(text: str) -> dict[str, str]:
    """挑好的编号：C61,C62=C336196; X1=C2450562。一行一组也行。返回 {位号: 编号}。"""
    found = {}
    for group in filter(None, (t.strip() for t in re.split(r"[;；\n]+", text))):
        m = re.fullmatch(r"(.+?)\s*[=:：＝]\s*(C\d{2,9})", group, re.IGNORECASE)
        if not m:
            raise FillError(f"看不懂“{group[:60]}”。写成 位号=编号，例如 C61,C62=C336196; X1=C2450562")
        found |= {name: m[2].upper() for name in re.split(r"[,，、\s]+", m[1]) if name}
    return found


def _by_choice(needs: list[Need], catalogue: Catalogue, given: dict[str, str]) -> list[Need]:
    """用户或者 AI 助手挑好的。值和封装对不上的、商城里查不到的不用，说明原因。返回按挑的结果重新分过组的。"""
    given = {name.upper(): number for name, number in given.items()}
    found = []
    for need in needs:
        groups: dict[str, list[Marked]] = defaultdict(list)
        for part in need.parts:
            groups[given.get(part.designator.upper(), "")].append(part)
        found += [(number, Need(parts, need.lands, need.package)) for number, parts in groups.items()]
    catalogue.look_up(number for number, _ in found if number)
    for number, need in found:
        if not number or catalogue.trouble:
            continue
        stock = catalogue.found.get(number)
        reason, remark = _against(need, stock) if stock else ("商城里查不到", "")
        if reason:
            need.reason = f"挑的 {number}{f'（{stock.brief}）' if stock else ''}不能用：{reason}"
        else:
            need.stock, need.how, need.remark = stock, "given", "；".join(filter(None, ["不是照规则定的，是挑的，请确认", remark]))
    return [need for _, need in found]


def _differs(part: Marked, stock: Stock) -> tuple[str, list[str]]:
    """晶振和电感，值一样也不一定能互换：(不能用的原因, 和图上写的不同的)。有源晶振和无源的焊盘常常一样。"""
    words, kind = " ".join([*(t for _, t in part.labels), *part.limits.values(), *part.others]), stock.measure[0] if stock.measure else ""
    asked = lambda pattern: _strictest(pattern, [words], pick=min)
    if kind == "Y":
        active = bool(re.search(r"输出模式|工作电压|供电电流|工作电流", stock.text))
        if active and _PASSIVE.search(words) and not _ACTIVE.search(words) or not active and _ACTIVE.search(words):
            return "是有源的，图上是无源晶体" if active else "是无源的，图上是有源晶振", []
        load, drift = asked(r"(?<![\w.])(\d+(?:\.\d+)?) ?pF"), asked(r"(\d+(?:\.\d+)?) ?ppm")
        own_load, own_drift = (_figure(stock.stated(name)) for name in ("负载电容", "常温频差"))
        return "", ([f"负载电容是 {own_load:g} pF，图上写的是 {load:g} pF"] if load and own_load and own_load != load else []) + ([f"频差是 ±{own_drift:g} ppm，图上要 ±{drift:g} ppm"] if drift and own_drift and own_drift > drift else [])
    if kind == "L":
        amps, given = _strictest(r"(?<![\w./])(\d*\.?\d+) ?(m?)A(?![A-Za-z])", [words], lambda m: float(m[1]) / (1000 if m[2] else 1)), _figure(stock.stated("额定电流"))
        return "", [f"额定电流是 {given:g} A，图上要 {amps:g} A"] if amps and given and given < amps else []
    return "", []


def _against(need: Need, stock: Stock) -> tuple[str, str]:
    """一个料拿来用在这里：(不能用的原因, 要看一眼的)。"""
    status, why = judge(need.parts[0], stock, need.lands)
    reason, others = _differs(need.parts[0], stock)
    if reason:
        return reason, ""
    if status == WRONG:
        return "；".join(f"它是 {amount(stock.measure[1], _KINDS[stock.measure[0]][2])}，图上标的是 {text}" if kind == "value" else text for kind, text in why.items() if kind in ("value", "kind", "fit")), ""
    if not stock.lands:
        return "没有取到它的封装，核对不了", ""
    sure, ours, theirs = fits(need.lands, stock), len(need.lands), len(stock.lands)
    if not sure and not 0.6 <= theirs / ours <= 1.7:
        return f"焊盘个数差得多，它有 {theirs} 个，板上有 {ours} 个", ""
    unsure = "" if sure else "焊盘套不套得上说不准"
    return "", "；".join(filter(None, [unsure, *others, *(f"图上写的是 {text}" if kind == "model" else text for kind, text in why.items())]))


def fill(board: Board, design: Design, catalogue: Catalogue, given: dict[str, str] | None = None, *, others: bool = True) -> Filling:
    """给没有编号的器件找编号。given：用户或者 AI 助手挑好的，位号 → 编号，先用它；others 为假时，只用挑好的，别的不找。"""
    result, given = needs_of(board, design), given or {}
    names = {p.designator.upper() for n in result.needs for p in n.parts}
    result.unused = [name for name in given if name.upper() not in names]
    if given:
        result.needs = _by_choice(result.needs, catalogue, given)
    if not others:
        result.needs = [n for n in result.needs if n.stock or n.reason]
    todo, unfit = [n for n in result.needs if not n.stock and not n.reason], {}
    if todo and not catalogue.trouble:
        catalogue.say(f"到嘉立创的元件库给 {sum(len(n.parts) for n in todo)} 个没有编号的器件找编号，发的是型号，或者值和尺寸")
    for need in todo:
        part = need.parts[0]
        need.spec, unfit[id(need)] = spec_of(part, need.lands, need.package)
        need.models, need.named, need.doubt = models_of(part)
        if part.number and (wrong := catalogue.found.get(part.number)):  # 写错的编号，旁边的型号也是跟着抄来的
            need.models, need.doubt = [m for m in need.models if not same_model(m, wrong.name)], ""
        need.named = need.named and bool(need.models)
    _by_model(todo, catalogue)
    _by_value(todo, catalogue, [q for _, questions, _ in _similar(todo) for q in questions])
    _suggest(todo, catalogue)
    for need in todo:
        if not need.stock:
            wrong = need.parts[0].number
            need.reason = "；".join(dict.fromkeys(filter(None, [need.reason, unfit[id(need)]]))) or (f"写着的编号 {wrong} 对不上，又没有别的型号可用" if wrong else f"图上只写着“{need.label[:40]}”，看不出是哪个型号")
    if catalogue.trouble:  # 没有搜完：不能说商城里没有
        for need in result.needs:
            if not need.stock:
                need.reason, need.options = "没有查成", []
    result.trouble = catalogue.trouble
    result.needs.sort(key=lambda n: natural_key(n.designators[0]))
    return result


def search(need: Need | None, catalogue: Catalogue, words: str) -> list[tuple[Stock, str, str]]:
    """按词在商城里搜，逐个和 need 对照：[(料, 不能用的原因, 要看一眼的)]，能用的在前，最多 12 个。words 也可以是一个编号。"""
    if re.fullmatch(r"C\d{2,9}", words.strip(), re.IGNORECASE):
        catalogue.look_up([words.strip().upper()])
        found = [s for n, s in catalogue.found.items() if n == words.strip().upper()]
    else:
        found = list(catalogue.with_lands(catalogue.search([Question(words, count=60)])[0]).values())
    rows = [(s, *(_against(need, s) if need else ("", ""))) for s in found]
    return sorted(rows, key=lambda r: (bool(r[1]), bool(r[2]), not r[0].basic))[:12]


def look_for(board: Board, design: Design, catalogue: Catalogue, words: str, designator: str = "") -> list[tuple[Stock, str, str]]:
    """给用户或者 AI 助手挑：按词搜，和 designator 那个器件对照，见 search()。"""
    need = None
    if designator:
        need = next((n for n in needs_of(board, design).needs if designator.upper() in (d.upper() for d in n.designators)), None)
        if need is None:
            raise FillError(f"板上没有 {designator[:40]} 这个没有编号的器件")
    return search(need, catalogue, words)
