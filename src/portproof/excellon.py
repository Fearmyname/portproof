"""读取 Excellon 钻孔文件（Altium 的 NC Drill 输出），供源一致性预检使用。

只实现 Altium 实际写出的语法：
  文件头  M48 到 %：;FILE_FORMAT=整数位:小数位，INCH / METRIC 及 LZ / TZ，
          刀具定义 T<n>…C<直径>，以及 Altium 用 ;TYPE=PLATED、;TYPE=NON_PLATED 注释标出的金属化属性
  正文    T<n> 换刀；X…Y… 钻孔，坐标可以只写一个轴，另一个轴沿用上一个值；
          G00 X…Y… / M15 / G01 X…Y… / M16 铣出的槽孔，以及 X…Y…G85X…Y… 写法的槽孔
坐标与直径换算为内部单位（1/10000 mil）。认不出的指令记进 warnings，不静默丢弃。

LZ 表示保留前导零、省略末尾零，读数时在右边补零；TZ 表示保留末尾零、省略前导零。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ir import from_inch, from_mm

__all__ = ["DrillFile", "DrillHit", "ExcellonError", "parse_excellon"]


class ExcellonError(ValueError):
    """不是 Excellon 文件，或者用到了不支持的写法。"""


@dataclass(frozen=True)
class DrillHit:
    x: int
    y: int
    diameter: int
    plated: bool | None  # 文件没有标明时为 None
    tool: int
    end: tuple[int, int] | None = None  # 槽孔的终点；圆孔为 None

    @property
    def is_slot(self) -> bool:
        return self.end is not None

    @property
    def center(self) -> tuple[int, int]:
        if self.end is None:
            return self.x, self.y
        return round((self.x + self.end[0]) / 2), round((self.y + self.end[1]) / 2)


@dataclass
class DrillFile:
    name: str
    units: str  # "inch" 或 "mm"
    digits: tuple[int, int]  # 整数位、小数位
    zeros: str | None  # "LZ"、"TZ"，没写时为 None
    tools: dict[int, int] = field(default_factory=dict)  # 刀具号 → 直径
    hits: list[DrillHit] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tool_step: int = 0  # 刀具直径最后一位是多少，内部单位

    @property
    def step(self) -> int:
        """坐标最后一位是多少，内部单位。"""
        return (from_inch if self.units == "inch" else from_mm)(10 ** -self.digits[1])


_TOOL_DEF = re.compile(r"T(\d+)(?:[A-BD-Z][-+\d.]*)*C(\d*\.?\d+)")
_TOOL_SELECT = re.compile(r"T(\d+)")
_UNITS = re.compile(r"(INCH|METRIC)(?:,(LZ|TZ))?(?:,(0+)\.(0+))?")
_COORDS = re.compile(r"(?:X([-+]?[\d.]+))?(?:Y([-+]?[\d.]+))?")


def is_excellon(text: str) -> bool:
    """第一条不是注释的内容为 M48。嘉立创EDA 导出的文件在 M48 前面有几行注释。"""
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith(";"):
            return line == "M48"
    return False


def parse_excellon(text: str, name: str = "") -> DrillFile:
    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    if not is_excellon(text):
        raise ExcellonError(f"{name}：不是 Excellon 文件（第一行应为 M48）")
    lines.remove("M48")  # M48 前面的注释留在文件头里，嘉立创EDA 把 ;TYPE=PLATED 写在那里

    units = zeros = None
    digits: tuple[int, int] | None = None
    plated: bool | None = None
    tool_defs: dict[int, tuple[float, bool | None]] = {}
    warnings: list[str] = []
    decimals = 0

    # ---- 文件头 ----
    i = 0
    while i < len(lines) and lines[i] not in ("%", "M95"):
        line = lines[i]
        i += 1
        if line.startswith(";"):
            key, _, value = line[1:].partition("=")
            if key == "FILE_FORMAT":
                a, _, b = value.partition(":")
                digits = (int(a), int(b))
            elif key == "TYPE":
                plated = {"PLATED": True, "NON_PLATED": False}.get(value)
            continue
        match = _UNITS.fullmatch(line)
        if match:
            units = "inch" if match.group(1) == "INCH" else "mm"
            zeros = match.group(2)
            if match.group(3) and not digits:
                digits = (len(match.group(3)), len(match.group(4)))
            continue
        if line in ("M71", "M72"):
            units = "mm" if line == "M71" else "inch"
            continue
        match = _TOOL_DEF.fullmatch(line)
        if match:
            tool_defs[int(match.group(1))] = (float(match.group(2)), plated)
            decimals = max(decimals, len(match.group(2).partition(".")[2]))
            continue
        if line in ("FMAT,2", "ICI,OFF", "VER,1", "G90"):
            continue
        warnings.append(f"{name}：文件头里不认识的行 {line!r}")
    if i == len(lines):
        raise ExcellonError(f"{name}：文件头没有以 % 结束")

    if units is None:
        units = "inch"
        warnings.append(f"{name}：文件头没有写单位，按英寸处理")
    if digits is None:
        digits = (2, 4) if units == "inch" else (3, 3)
        warnings.append(f"{name}：文件头没有写坐标格式，按 {digits[0]}:{digits[1]} 处理")
    to_units = from_inch if units == "inch" else from_mm
    n_int, n_dec = digits

    def number(token: str) -> int:
        if "." in token:
            return to_units(float(token))
        sign = -1 if token.startswith("-") else 1
        body = token.lstrip("+-")
        if zeros == "LZ":
            body = body.ljust(n_int + n_dec, "0")
        return to_units(sign * int(body) / 10**n_dec)

    result = DrillFile(name, units, digits, zeros, {t: to_units(d) for t, (d, _) in tool_defs.items()}, [], warnings, to_units(10 ** -decimals))

    # ---- 正文 ----
    tool: int | None = None
    x = y = None
    route = False  # G00/G01 铣槽模式；G05 回到钻孔模式
    plunge: tuple[int, int] | None = None

    def move(coords: str) -> None:
        nonlocal x, y
        match = _COORDS.fullmatch(coords)
        if not match or not coords:
            raise ExcellonError(f"{name}：无法解析坐标 {coords!r}")
        if match.group(1) is not None:
            x = number(match.group(1))
        if match.group(2) is not None:
            y = number(match.group(2))
        if x is None or y is None:
            raise ExcellonError(f"{name}：第一个坐标缺少 X 或 Y")

    def hit(end: tuple[int, int] | None = None, start: tuple[int, int] | None = None) -> None:
        if tool is None or tool not in tool_defs:
            raise ExcellonError(f"{name}：钻孔前没有选中已定义的刀具")
        sx, sy = start if start else (x, y)
        result.hits.append(DrillHit(sx, sy, result.tools[tool], tool_defs[tool][1], tool, end))

    for line in lines[i + 1 :]:
        if line.startswith(";") or line in ("G90", "G05", "M17", "M71", "M72"):
            if line == "G05":
                route = False
            continue
        if line in ("M30", "M00"):
            break
        if line == "G91":
            raise ExcellonError(f"{name}：不支持增量坐标（G91）")
        if line == "M15":
            plunge = (x, y)
            continue
        if line == "M16":
            if plunge is not None and (x, y) != plunge:
                hit(end=(x, y), start=plunge)
            plunge = None
            continue
        match = _TOOL_SELECT.fullmatch(line)
        if match:
            tool = int(match.group(1))
            if tool and tool not in tool_defs:
                raise ExcellonError(f"{name}：刀具 T{tool} 没有在文件头定义")
            continue
        if line.startswith(("G00", "G01")):
            route = True
            if len(line) > 3:
                move(line[3:])
            continue
        if line[0] in "XY":
            if "G85" in line:
                first, _, second = line.partition("G85")
                move(first)
                start = (x, y)
                move(second)
                hit(end=(x, y), start=start)
            else:
                move(line)
                if not route:
                    hit()
            continue
        warnings.append(f"{name}：正文里不认识的行 {line!r}")
    return result
