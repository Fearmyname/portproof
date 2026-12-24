"""读取 Gerber（RS-274X 与 X2）里源一致性预检要用的部分：闪光（焊盘、过孔）的位置、
图形的外接矩形，以及 X2 的文件与孔径属性。不渲染图形。

支持 FS、MO、AD、AM（跳过宏内容）、TF / TA / TD 属性，G01 / G02 / G03 / G74 / G75 插补，
G36 / G37 区域，D01 / D02 / D03 操作，以及旧式的 G54Dnn、G70 / G71。
坐标换算为内部单位（1/10000 mil）。不支持的写法抛出 GerberError 或记进 warnings。
"""

from __future__ import annotations

import ast
import math
import operator
import re
from dataclasses import dataclass, field

from .ir import from_inch, from_mm

__all__ = ["ApertureShape", "Contour", "Flash", "GerberError", "GerberLayer", "aperture_shape", "is_gerber", "parse_gerber"]


class GerberError(ValueError):
    """不是 Gerber 文件，或者用到了不支持的写法。"""


@dataclass(frozen=True)
class Flash:
    x: int
    y: int
    aperture: int  # D 码
    function: str = ""  # X2 的 AperFunction，例如 "SMDPad,CuDef"、"ViaPad"；没有属性时为空


@dataclass(frozen=True)
class Contour:
    """区域（G36/G37）里的一条闭合轮廓。圆弧已按不超过 2° 一段展开成折线。"""

    points: tuple[tuple[int, int], ...]
    dark: bool = True  # 亮极性（LPC）的区域是挖空

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return min(xs), min(ys), max(xs), max(ys)

    @property
    def area(self) -> float:
        """多边形面积（内部单位的平方），不计方向。"""
        pts = self.points
        return abs(sum(pts[k - 1][0] * pts[k][1] - pts[k][0] * pts[k - 1][1] for k in range(len(pts)))) / 2


@dataclass
class GerberLayer:
    name: str
    file_function: str = ""  # X2 的 FileFunction，例如 "Copper,L1,Top"、"Profile,NP"
    apertures: dict[int, str] = field(default_factory=dict)  # D 码 → 定义，例如 "C,0.0100"
    macros: dict[str, list[list[str]]] = field(default_factory=dict)  # 孔径宏 → 图元，每个图元是参数列表
    units: str = ""  # "inch" 或 "mm"
    flashes: list[Flash] = field(default_factory=list)  # 只含暗极性（LPD）的闪光
    clear_flashes: int = 0  # 亮极性（LPC）的闪光个数，它们是挖空而不是焊盘
    regions: list[Contour] = field(default_factory=list)  # G36/G37 区域的各条轮廓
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
    in_region = False
    contour: list[tuple[float, float]] = []

    def close_contour() -> None:
        if len(contour) >= 3:
            layer.regions.append(Contour(tuple((round(x_), round(y_)) for x_, y_ in contour), dark))
        contour.clear()

    def arc_points(x0: int, y0: int, x1: int, y1: int, i: int, j: int) -> list[tuple[float, float]]:
        """圆弧展开成折线（不含起点），每段不超过 2°。"""
        cx, cy = x0 + i, y0 + j
        r = math.hypot(i, j)
        a0 = math.atan2(y0 - cy, x0 - cx)
        a1 = math.atan2(y1 - cy, x1 - cx)
        ccw = interpolation == "G03"
        sweep = (a1 - a0) % (2 * math.pi) if ccw else (a0 - a1) % (2 * math.pi)
        if sweep == 0:
            sweep = 2 * math.pi
        n = max(1, math.ceil(sweep / math.radians(2)))
        step = sweep / n if ccw else -sweep / n
        pts = [(cx + r * math.cos(a0 + step * k), cy + r * math.sin(a0 + step * k)) for k in range(1, n)]
        return pts + [(x1, y1)]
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
                segment = [(nx, ny)]
            else:
                grow(x, y)
                i_, j_ = number(coords.get("I", "0")), number(coords.get("J", "0"))
                arc(x, y, nx, ny, i_, j_)
                segment = arc_points(x, y, nx, ny, i_, j_) if multi_quadrant else [(nx, ny)]
            if in_region:
                if not contour:
                    contour.append((x, y))
                contour.extend(segment)
            layer.draws += 1
        elif op == "D02" and in_region:
            close_contour()  # 区域里的 D02 开始一条新轮廓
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
                match = re.fullmatch(r"FS([LTD]?)([AI])X(\d)(\d)Y(\d)(\d)", body.split("*")[0])
                if not match:
                    raise GerberError(f"{name}：不支持的坐标格式 {body!r}")
                if match.group(2) == "I":
                    raise GerberError(f"{name}：不支持增量坐标")
                fmt = ("T" if match.group(1) == "T" else "L", int(match.group(3)), int(match.group(4)))  # 没有写省略哪头的零，就是都没有省略
            elif head == "MO":
                layer.units = "inch" if body.startswith("MOIN") else "mm"
                to_units = from_inch if layer.units == "inch" else from_mm
            elif head == "AM":
                name, *primitives = body[2:].split("*")
                layer.macros[name] = [prim.split(",") for prim in primitives if prim]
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
            # LP 以外的 TO（对象属性）、IP、OF 等与位置无关，不处理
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
                to_units, layer.units = from_inch, "inch"
            elif code == 71:
                to_units, layer.units = from_mm, "mm"
            elif code == 91:
                raise GerberError(f"{name}：不支持增量坐标（G91）")
            elif code == 36:
                in_region = True
                contour.clear()
            elif code == 37:
                close_contour()
                in_region = False
            elif code not in (54, 55, 90):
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


# ---- 孔径的外形 ----


@dataclass(frozen=True)
class ApertureShape:
    """孔径闪光后的外形：类别和外接矩形（内部单位，已含宏里的旋转）。"""

    kind: str  # circle / rect / obround / polygon / macro
    width: int
    height: int
    corner_radius: int = 0  # 宏里由圆形图元给出的圆角半径（Altium 的圆角矩形宏）；其他为 0


_ARITHMETIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _evaluate(expr: str, variables: dict[int, float]) -> float:
    """宏参数：数字、$n 变量和 + - x / 运算。"""
    source = re.sub(r"\$(\d+)", lambda m: repr(variables.get(int(m.group(1)), 0.0)), expr).replace("x", "*").replace("X", "*")

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = walk(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
            return _ARITHMETIC[type(node.op)](walk(node.left), walk(node.right))
        raise GerberError(f"不支持的宏表达式 {expr!r}")

    try:
        return walk(ast.parse(source, mode="eval"))
    except SyntaxError as exc:
        raise GerberError(f"不支持的宏表达式 {expr!r}") from exc


def _rotate(x: float, y: float, degrees: float) -> tuple[float, float]:
    a = math.radians(degrees)
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


def _macro_points(primitives: list[list[str]], args: list[float]) -> tuple[list[tuple[float, float]], list[float]]:
    """宏里所有曝光图元的外轮廓点，以及圆形图元的直径（文件单位）。"""
    variables = {i + 1: v for i, v in enumerate(args)}
    points: list[tuple[float, float]] = []
    circles: list[float] = []
    for prim in primitives:
        head = prim[0]
        if head.startswith("$"):  # $n=表达式
            name, _, expr = head.partition("=")
            variables[int(name[1:])] = _evaluate(expr, variables)
            continue
        if not head or head[0] == "0":  # 0 号图元是注释
            continue
        code = int(head)
        v = [_evaluate(x, variables) for x in prim[1:]]
        if code == 7:  # 热焊盘：没有曝光参数，按外圆计
            (cx, cy), r = _rotate(v[0], v[1], v[5] if len(v) > 5 else 0), v[2] / 2
            points += [(cx - r, cy - r), (cx + r, cy + r)]
            continue
        if not v or v[0] != 1:  # 只计曝光开启的图元
            continue
        if code == 1:
            r = v[1] / 2
            cx, cy = _rotate(v[2], v[3], v[4] if len(v) > 4 else 0)
            points += [(cx - r, cy - r), (cx + r, cy + r)]
            circles.append(v[1])
        elif code == 20:
            width, x1, y1, x2, y2, rot = v[1], v[2], v[3], v[4], v[5], v[6] if len(v) > 6 else 0
            length = math.hypot(x2 - x1, y2 - y1) or 1.0
            nx, ny = -(y2 - y1) / length * width / 2, (x2 - x1) / length * width / 2
            points += [_rotate(px, py, rot) for px, py in ((x1 + nx, y1 + ny), (x1 - nx, y1 - ny), (x2 + nx, y2 + ny), (x2 - nx, y2 - ny))]
        elif code == 21:
            w, h, cx, cy, rot = v[1], v[2], v[3], v[4], v[5] if len(v) > 5 else 0
            points += [_rotate(cx + dx * w / 2, cy + dy * h / 2, rot) for dx in (-1, 1) for dy in (-1, 1)]
        elif code == 4:
            n = int(v[1])
            coords = v[2 : 4 + 2 * n]
            rot = v[4 + 2 * n] if len(v) > 4 + 2 * n else 0
            points += [_rotate(coords[k], coords[k + 1], rot) for k in range(0, len(coords) - 1, 2)]
        elif code == 5:
            n, cx, cy, d, rot = int(v[1]), v[2], v[3], v[4], v[5] if len(v) > 5 else 0
            points += [
                _rotate(cx + d / 2 * math.cos(2 * math.pi * k / n), cy + d / 2 * math.sin(2 * math.pi * k / n), rot)
                for k in range(n)
            ]
        else:
            raise GerberError(f"不支持的宏图元 {code}")
    return points, circles


def aperture_shape(layer: GerberLayer, code: int) -> ApertureShape | None:
    """D 码对应孔径的外形。标准孔径 C/R/O/P 直接取尺寸，宏孔径按各图元的外接矩形求并集。"""
    definition = layer.apertures.get(code)
    if definition is None or not layer.units:
        return None
    to_units = from_inch if layer.units == "inch" else from_mm
    template, _, params = definition.partition(",")
    args = [float(x) for x in params.split("X")] if params else []
    if template == "C":
        return ApertureShape("circle", to_units(args[0]), to_units(args[0]))
    if template in ("R", "O"):
        return ApertureShape("rect" if template == "R" else "obround", to_units(args[0]), to_units(args[1]))
    if template == "P":
        d, n = args[0], int(args[1])
        rot = args[2] if len(args) > 2 else 0
        xs, ys = zip(*(_rotate(d / 2 * math.cos(2 * math.pi * k / n), d / 2 * math.sin(2 * math.pi * k / n), rot) for k in range(n)))
        return ApertureShape("polygon", to_units(max(xs) - min(xs)), to_units(max(ys) - min(ys)))
    primitives = layer.macros.get(template)
    if primitives is None:
        return None
    points, circles = _macro_points(primitives, args)
    if not points:
        return None
    xs, ys = zip(*points)
    radius = to_units(circles[0] / 2) if circles and len(set(circles)) == 1 else 0
    return ApertureShape("macro", to_units(max(xs) - min(xs)), to_units(max(ys) - min(ys)), radius)
