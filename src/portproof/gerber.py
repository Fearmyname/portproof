"""读取 Gerber（RS-274X 与 X2）里源一致性预检要用的部分：闪光（焊盘、过孔）的位置、
图形的外接矩形，以及 X2 的文件与孔径属性。不渲染图形。

支持 FS、MO、AD、AM（跳过宏内容）、TF / TA / TD 属性，G01 / G02 / G03 / G74 / G75 插补，
G36 / G37 区域，D01 / D02 / D03 操作，以及旧式的 G54Dnn、G70 / G71。
坐标换算为内部单位（1/10000 mil）。不支持的写法抛出 GerberError 或记进 warnings。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .ir import from_inch, from_mm

__all__ = ["Flash", "GerberError", "GerberLayer", "is_gerber", "parse_gerber"]


class GerberError(ValueError):
    """不是 Gerber 文件，或者用到了不支持的写法。"""


@dataclass(frozen=True)
class Flash:
    x: int
    y: int
    aperture: int  # D 码
    function: str = ""  # X2 的 AperFunction，例如 "SMDPad,CuDef"、"ViaPad"；没有属性时为空


@dataclass
class GerberLayer:
    name: str
    file_function: str = ""  # X2 的 FileFunction，例如 "Copper,L1,Top"、"Profile,NP"
    apertures: dict[int, str] = field(default_factory=dict)  # D 码 → 定义，例如 "C,0.0100"
    flashes: list[Flash] = field(default_factory=list)  # 只含暗极性（LPD）的闪光
    clear_flashes: int = 0  # 亮极性（LPC）的闪光个数，它们是挖空而不是焊盘
    draws: int = 0  # D01 次数（直线、圆弧、区域边界）
    bbox: tuple[int, int, int, int] | None = None  # 线条中心线、圆弧、闪光中心的外接矩形，不含线宽
    warnings: list[str] = field(default_factory=list)


def is_gerber(text: str) -> bool:
    return "%FS" in text[:8192]


_COORD = re.compile(r"([XYIJ])([-+]?\d+)")
_WORD = re.compile(r"((?:[XYIJ][-+]?\d+)*)(D0?[123])?")


def parse_gerber(text: str, name: str = "") -> GerberLayer:
    layer = GerberLayer(name)
    fmt: tuple[str, int, int] | None = None  # (省零方式, 整数位, 小数位)
    to_units = None
    aperture_attr = ""
    aperture_funcs: dict[int, str] = {}
    current_aperture: int | None = None
    interpolation = "G01"
    multi_quadrant = False
    dark = True
    x = y = 0
    last_op = None
    xmin = ymin = math.inf
    xmax = ymax = -math.inf

    def grow(px: float, py: float) -> None:
        nonlocal xmin, ymin, xmax, ymax
        xmin, ymin, xmax, ymax = min(xmin, px), min(ymin, py), max(xmax, px), max(ymax, py)

    def number(token: str) -> int:
        if fmt is None or to_units is None:
            raise GerberError(f"{name}：坐标出现在格式（FS）或单位（MO）定义之前")
        zero, n_int, n_dec = fmt
        sign = -1 if token.startswith("-") else 1
        body = token.lstrip("+-")
        if zero == "T":
            body = body.ljust(n_int + n_dec, "0")
        return to_units(sign * int(body) / 10**n_dec)

    def arc(x0: int, y0: int, x1: int, y1: int, i: int, j: int) -> None:
        if not multi_quadrant:
            layer.warnings.append(f"{name}：单象限圆弧（G74）按端点计入外接矩形")
            grow(x1, y1)
            return
        cx, cy = x0 + i, y0 + j
        r = math.hypot(i, j)
        a0 = math.atan2(y0 - cy, x0 - cx)
        a1 = math.atan2(y1 - cy, x1 - cx)
        ccw = interpolation == "G03"
        sweep = (a1 - a0) % (2 * math.pi) if ccw else (a0 - a1) % (2 * math.pi)
        if sweep == 0:
            sweep = 2 * math.pi  # 起点等于终点：整圆
        grow(x1, y1)
        for k in range(4):  # 0°、90°、180°、270° 处的极值点落在圆弧上时计入
            angle = k * math.pi / 2
            offset = (angle - a0) % (2 * math.pi) if ccw else (a0 - angle) % (2 * math.pi)
            if offset <= sweep:
                grow(cx + r * math.cos(angle), cy + r * math.sin(angle))

    def operate(word: str) -> None:
        nonlocal x, y, last_op
        match = _WORD.fullmatch(word)
        if not match:
            raise GerberError(f"{name}：无法解析命令 {word!r}")
        coords = dict(_COORD.findall(match.group(1)))
        op = match.group(2)
        if op is None:
            if not coords:
                return
            if last_op is None:
                raise GerberError(f"{name}：坐标 {word!r} 没有 D01/D02/D03")
            op = last_op  # 旧式写法：沿用上一个操作码
            layer.warnings.append(f"{name}：坐标沿用上一个操作码 {op}（已废弃的写法）")
        op = "D0" + op[-1]
        nx = number(coords["X"]) if "X" in coords else x
        ny = number(coords["Y"]) if "Y" in coords else y
        if op == "D01":
            if interpolation == "G01":
                grow(x, y)
                grow(nx, ny)
            else:
                grow(x, y)
                arc(x, y, nx, ny, number(coords.get("I", "0")), number(coords.get("J", "0")))
            layer.draws += 1
        elif op == "D03":
            if current_aperture is None:
                raise GerberError(f"{name}：闪光前没有选中孔径")
            if dark:
                layer.flashes.append(Flash(nx, ny, current_aperture, aperture_funcs.get(current_aperture, "")))
                grow(nx, ny)
            else:
                layer.clear_flashes += 1
        x, y, last_op = nx, ny, op

    for kind, body in _commands(text, name):
        if kind == "ext":
            head = body[:2]
            if head == "FS":
                match = re.fullmatch(r"FS([LT])([AI])X(\d)(\d)Y(\d)(\d)", body.split("*")[0])
                if not match:
                    raise GerberError(f"{name}：不支持的坐标格式 {body!r}")
                if match.group(2) == "I":
                    raise GerberError(f"{name}：不支持增量坐标")
                fmt = (match.group(1), int(match.group(3)), int(match.group(4)))
            elif head == "MO":
                to_units = from_inch if body.startswith("MOIN") else from_mm
            elif head == "AD":
                match = re.fullmatch(r"ADD(\d+)(.*)", body.split("*")[0])
                if not match:
                    raise GerberError(f"{name}：无法解析孔径定义 {body!r}")
                number_ = int(match.group(1))
                layer.apertures[number_] = match.group(2)
                aperture_funcs[number_] = aperture_attr
            elif head == "TF":
                key, _, value = body.split("*")[0][3:].partition(",")
                if key == "FileFunction":
                    layer.file_function = value
            elif head == "TA":
                key, _, value = body.split("*")[0][3:].partition(",")
                if key == "AperFunction":
                    aperture_attr = value
            elif head == "TD":
                target = body.split("*")[0][2:]
                if target in ("", ".AperFunction"):
                    aperture_attr = ""
            elif head == "LP":
                dark = not body.startswith("LPC")
            elif head == "SR":
                match = re.match(r"SRX(\d+)Y(\d+)", body)
                if match and (int(match.group(1)) > 1 or int(match.group(2)) > 1):
                    layer.warnings.append(f"{name}：忽略了重复排列（SR），闪光位置可能不全")
            # AM（孔径宏）、LP（极性）、TO（对象属性）、IP、OF 等与位置无关，不处理
            continue

        word = body
        while word.startswith("G"):
            match = re.match(r"G0*(\d+)", word)
            code = int(match.group(1))
            word = word[match.end() :]
            if code == 4:  # G04 注释
                word = ""
            elif code in (1, 2, 3):
                interpolation = f"G0{code}"
            elif code == 74:
                multi_quadrant = False
            elif code == 75:
                multi_quadrant = True
            elif code == 70:
                to_units = from_inch
            elif code == 71:
                to_units = from_mm
            elif code == 91:
                raise GerberError(f"{name}：不支持增量坐标（G91）")
            elif code not in (36, 37, 54, 55, 90):
                layer.warnings.append(f"{name}：忽略了指令 G{code:02d}")
        if not word:
            continue
        if word in ("M02", "M00", "M01"):
            break
        match = re.fullmatch(r"D(\d+)", word)
        if match and int(match.group(1)) >= 10:
            current_aperture = int(match.group(1))
            if current_aperture not in layer.apertures:
                raise GerberError(f"{name}：选中了未定义的孔径 D{current_aperture}")
            continue
        operate(word)

    if xmin != math.inf:
        layer.bbox = (round(xmin), round(ymin), round(xmax), round(ymax))
    return layer


def _commands(text: str, name: str):
    """把文件切成命令：("ext", 扩展命令块) 或 ("word", 普通命令)，已去掉空白。"""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif c == "%":
            j = text.find("%", i + 1)
            if j < 0:
                raise GerberError(f"{name}：扩展命令缺少结尾的 %")
            block = "".join(text[i + 1 : j].split())
            if block:
                yield "ext", block
            i = j + 1
        else:
            j = text.find("*", i)
            if j < 0:
                tail = text[i:].strip()
                if tail:
                    raise GerberError(f"{name}：命令 {tail[:20]!r} 缺少结尾的 *")
                return
            raw = text[i:j]
            word = raw.strip() if raw.lstrip().startswith("G04") else "".join(raw.split())
            if word:
                yield "word", word
            i = j + 1
