"""铜层、开窗层和钻孔比对：原厂制造文件与客户端导出的制造文件直接比（验收标准 T4 的铜层部分、T5）。

铜层、阻焊层、锡膏层：两边的 Gerber 都还原成图形后相减。钻孔：逐孔比位置、孔径、是否金属化和槽孔两端。

    python tools/client_check.py C1 C2 C3     # 先让客户端导出 Gerber
    python tools/layer_diff.py C1 C2 C3

两边都是制造文件，不经过本项目的 PcbDoc 解析器；读取器和写入器同时出错也会在这里露出来。
“超差”指一边的铜超出另一边 25 µm 以上的部分。原厂的内电层是负片，先用板框减去画出来的部分还原成铜
（边框线有 40 mil 宽，板框本身差几 mil 不影响结果）。

内电层再多比一项：在客户端里重建内电层以后，原来接在这一层上的孔还是不是都接着。
客户端按自己的规则重建，铜皮的形状会变，所以只比接没接上，不比面积。

阻焊层、锡膏层用更严的 10 µm。直角焊盘的开窗，客户端把四角做成圆角，半径等于扩展量，每个角因此缺一小块；
这样的缺口长宽都不到 0.08 mm，比最窄的焊盘（0.2 mm）还小，单独计数，不算超差。
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from shapely import affinity, make_valid
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from portproof.cases import default_data_dir, load_cases  # noqa: E402
from portproof.gerber import GerberError, _commands, _evaluate, is_gerber  # noqa: E402
from portproof.ir import flatten, mm  # noqa: E402
from portproof.pcbdoc import read_pcbdoc  # noqa: E402
from portproof.precheck import MASK_LAYERS, _role, load_sources, precheck  # noqa: E402

TOLERANCE = 0.025  # mm
DRILL_TOLERANCE = 0.01  # mm
DIAMETER_TOLERANCE = 0.0026  # mm：Altium 按英制写刀具直径，只到 0.0001 英寸，例如 1.000 mm 写成 0.0394 英寸
SEGMENTS = 12  # 四分之一圆的段数：0.5 mm 的圆，弦与弧最多差 1 µm
NOISE = 1e-5  # mm²，小于它的碎片是数值误差
MASK_TOLERANCE = 0.01  # mm
CORNER_SIZE = 0.08  # mm：直角变圆角的缺口不会比它大（扩展量 4 mil 时约 0.06 mm）
PLANE_SIZE = 10  # mm：外接矩形的长边超过它才算内电层的整片铜，免得把断开的焊盘自己那一圈也算作接着


def _macro(primitives: list[list[str]], args: list[float]):
    variables = {i + 1: a for i, a in enumerate(args)}
    shape = Polygon()
    for prim in primitives:
        if prim[0].startswith("$"):
            name, _, expr = prim[0].partition("=")
            variables[int(name[1:])] = _evaluate(expr, variables)
            continue
        if not prim[0] or prim[0][0] == "0":
            continue
        code, v = int(prim[0]), [_evaluate(x, variables) for x in prim[1:]]
        if code == 7:  # 热焊盘：圆环去掉十字，没有曝光参数
            centre, reach, half = Point(v[0], v[1]), v[2], v[4] / 2
            piece = centre.buffer(v[2] / 2, quad_segs=SEGMENTS).difference(centre.buffer(v[3] / 2, quad_segs=SEGMENTS))
            piece = piece.difference(box(v[0] - reach, v[1] - half, v[0] + reach, v[1] + half)).difference(box(v[0] - half, v[1] - reach, v[0] + half, v[1] + reach))
            shape = shape.union(affinity.rotate(piece, v[5] if len(v) > 5 else 0, origin=(0, 0)))
            continue
        if code == 1:
            piece, turn = Point(v[2], v[3]).buffer(v[1] / 2, quad_segs=SEGMENTS), v[4:5]
        elif code == 20:
            a, b = (v[2], v[3]), (v[4], v[5])
            piece, turn = (LineString([a, b]).buffer(v[1] / 2, cap_style="flat") if a != b else Polygon()), v[6:7]
        elif code == 21:
            piece, turn = box(v[3] - v[1] / 2, v[4] - v[2] / 2, v[3] + v[1] / 2, v[4] + v[2] / 2), v[5:6]
        elif code == 4:
            n = int(v[1])
            piece, turn = Polygon([(v[2 + 2 * k], v[3 + 2 * k]) for k in range(n + 1)]).buffer(0), v[4 + 2 * n : 5 + 2 * n]
        elif code == 5:
            n, r = int(v[1]), v[4] / 2
            piece, turn = Polygon([(v[2] + r * math.cos(2 * math.pi * k / n), v[3] + r * math.sin(2 * math.pi * k / n)) for k in range(n)]), v[5:6]
        else:
            raise GerberError(f"不支持的宏图元 {code}")
        if turn and turn[0]:
            piece = affinity.rotate(piece, turn[0], origin=(0, 0))
        shape = shape.union(piece) if v[0] == 1 else shape.difference(piece)
    return shape


def _aperture(definition: str, macros: dict) -> tuple:
    """(形状, 直径)；直径只有圆形孔径才有。"""
    kind, _, params = definition.partition(",")
    a = [float(x) for x in params.split("X")] if params else []
    if kind == "C":
        return Point(0, 0).buffer(a[0] / 2, quad_segs=SEGMENTS), a[0]
    if kind == "R":
        return box(-a[0] / 2, -a[1] / 2, a[0] / 2, a[1] / 2), None
    if kind == "O":
        r = min(a[0], a[1]) / 2
        dx, dy = a[0] / 2 - r, a[1] / 2 - r
        return (LineString([(-dx, -dy), (dx, dy)]) if dx or dy else Point(0, 0)).buffer(r, quad_segs=SEGMENTS), None
    if kind == "P":
        n, start = int(a[1]), math.radians(a[2]) if len(a) > 2 else 0
        return Polygon([(a[0] / 2 * math.cos(start + 2 * math.pi * k / n), a[0] / 2 * math.sin(start + 2 * math.pi * k / n)) for k in range(n)]), None
    return _macro(macros[kind], a), None


def _arc(x0, y0, x1, y1, i, j, ccw: bool) -> list[tuple[float, float]]:
    cx, cy, r = x0 + i, y0 + j, math.hypot(i, j)
    a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
    sweep = (a1 - a0) % (2 * math.pi) if ccw else -((a0 - a1) % (2 * math.pi))
    if abs(sweep) < 1e-9:
        sweep = 2 * math.pi if ccw else -2 * math.pi
    n = max(2, int(abs(sweep) / math.radians(4)) + 1)
    return [(cx + r * math.cos(a0 + sweep * k / n), cy + r * math.sin(a0 + sweep * k / n)) for k in range(1, n)] + [(x1, y1)]


def render(text: str, name: str = ""):
    """把一个 Gerber 文件还原成图形（mm）。按先后顺序处理暗、亮极性。"""
    macros, apertures, unit, decimals = {}, {}, 1.0, 5
    current = None
    x = y = 0.0
    mode, operation, dark, region = 1, 2, True, False
    contour: list = []
    shapes: list = []
    strokes: dict = {}
    result = Polygon()

    def flush():
        nonlocal result, shapes, strokes
        for diameter, lines in strokes.items():
            shapes.append(unary_union([LineString(s) if len(set(s)) > 1 else Point(s[0]) for s in lines]).buffer(diameter / 2, quad_segs=SEGMENTS))
        if shapes:
            merged = unary_union(shapes)
            result = result.union(merged) if dark else result.difference(merged)
        shapes, strokes = [], {}

    def close():
        nonlocal contour
        if len(contour) > 3:
            polygon = Polygon(contour)
            shapes.append(polygon if polygon.is_valid else make_valid(polygon))
        contour = []

    for kind, word in _commands(text, name):
        if kind == "ext":
            if word.startswith("AM"):
                parts = [p for p in word[2:].split("*") if p]
                macros[parts[0]] = [p.split(",") for p in parts[1:]]
                continue
            for command in word.split("*"):
                if command.startswith("FS"):
                    decimals = int(re.search(r"X\d(\d)", command)[1])
                elif command.startswith("MO"):
                    unit = 25.4 if command[2:] == "IN" else 1.0
                elif command.startswith("ADD"):
                    code, definition = re.match(r"ADD(\d+)(.*)", command).groups()
                    shape, diameter = _aperture(definition, macros)
                    apertures[int(code)] = (affinity.scale(shape, unit, unit, origin=(0, 0)), None if diameter is None else diameter * unit)
                elif command.startswith("LP") and (command[2] == "D") != dark:
                    flush()
                    dark = command[2] == "D"
                elif command.startswith("SR") and command not in ("SR", "SRX1Y1I0J0"):
                    raise GerberError(f"{name}：不支持拼板重复 {command}")
            continue
        if word.startswith("G04"):
            continue
        for g in map(int, re.findall(r"G0*(\d+)", word)):
            if g in (1, 2, 3):
                mode = g
            elif g == 36:
                region, contour = True, []
            elif g == 37:
                close()
                region = False
        word = re.sub(r"G0*\d+", "", word)
        select = re.fullmatch(r"D0*(\d+)", word)
        if select and int(select[1]) >= 10:
            current = int(select[1])
            continue
        if not word or word[0] not in "XYIJD":
            continue
        value = {k: int(v) * unit / 10**decimals for k, v in re.findall(r"([XYIJ])([-+]?\d+)", word)}
        nx, ny, i, j = value.get("X", x), value.get("Y", y), value.get("I", 0.0), value.get("J", 0.0)
        match = re.search(r"D0*([123])$", word)
        operation = int(match[1]) if match else operation
        path = [(nx, ny)] if mode == 1 else _arc(x, y, nx, ny, i, j, mode == 3)
        if region:
            if operation == 2:
                close()
                contour = [(nx, ny)]
            else:
                contour += path
        elif operation == 3:
            shapes.append(affinity.translate(apertures[current][0], nx, ny))
        elif operation == 1:
            shape, diameter = apertures[current]
            points = [(x, y), *path]
            if diameter is not None:
                strokes.setdefault(diameter, []).append(points)
            else:
                shapes += [MultiPoint([c for p in ends for c in affinity.translate(shape, *p).exterior.coords]).convex_hull for ends in zip(points, points[1:])]
        x, y = nx, ny
    flush()
    return result


def _texts(path: Path):
    for child in sorted(path.iterdir()):
        if child.suffix.lower() == ".zip":
            with zipfile.ZipFile(child) as archive:
                for name in archive.namelist():
                    if not name.endswith("/"):
                        yield name.rsplit("/", 1)[-1], archive.read(name).decode("latin-1")
        elif child.is_file():
            yield child.name, child.read_bytes().decode("latin-1")


def copper_layers(path: Path, board) -> dict[int, tuple[str, str]]:
    """铜层序号（1 为顶层）→ (文件名, 内容)。先看 X2 文件属性，没有时按扩展名：GTL、GBL、Gn（中间层）、GPn（内电层）。"""
    layers = {}
    by_extension = {"GTL": 1, "GBL": len(board.layers)}
    for number, layer in enumerate(board.layers, 1):
        by_extension.setdefault(f"GP{layer.id - 38}" if layer.plane else f"G{layer.id - 1}", number)
    for name, text in _texts(path):
        if not is_gerber(text):
            continue
        function = re.search(r"TF\.FileFunction,Copper,L(\d+)", text[:8192])
        inner = re.search(r"InnerLayer(\d+)\.G\d+$", name)  # 嘉立创EDA 的内层
        extension = name.rsplit(".", 1)[-1].upper()
        number = int(function[1]) if function else int(inner[1]) + 1 if inner else by_extension.get(extension)
        if number is None:
            continue
        if number in layers:
            raise GerberError(f"{path}：第 {number} 层有两个文件：{layers[number][0]}、{name}")
        layers[number] = (name, text)
    return layers


def _pieces(shape) -> list:
    return sorted((p for p in getattr(shape, "geoms", [shape]) if p.area > NOISE), key=lambda p: -p.area)


def _negative(name: str, text: str) -> bool:
    return "TF.FilePolarity,Negative" in text[:8192] or re.search(r"\.GP\d+$", name, re.IGNORECASE) is not None


def _copper(name: str, text: str, outline):
    drawn = render(text, name)
    return outline.difference(drawn) if _negative(name, text) else drawn


def joined(copper, holes: list) -> list[bool]:
    """每个孔有没有接在内电层的整片铜上：孔壁外 25 µm 处的一圈里，有没有属于整片铜的部分。"""
    planes = [p for p in _pieces(copper) if max(p.bounds[2] - p.bounds[0], p.bounds[3] - p.bounds[1]) > PLANE_SIZE]
    tree = STRtree(planes)
    out = []
    for (start, end), diameter, _ in holes:
        wall = (LineString([start, end]) if start != end else Point(start)).buffer(diameter / 2 + TOLERANCE, quad_segs=SEGMENTS).exterior
        out.append(sum(planes[k].intersection(wall).length for k in tree.query(wall)) > 0.02 * wall.length)
    return out


def compare(job: tuple) -> dict:
    label, original, exported, shift, outline, rebuilt, holes = job
    a, b = _copper(*original, Polygon(outline)), affinity.translate(_copper(*exported, None), *shift)
    missing, extra = _pieces(a.difference(b.buffer(TOLERANCE))), _pieces(b.difference(a.buffer(TOLERANCE)))
    report = {"layer": label, "original": a.area, "client": b.area, "difference": a.symmetric_difference(b).area,
              "missing": [(round(p.area, 4), [round(v, 2) for v in p.bounds]) for p in missing],
              "extra": [(round(p.area, 4), [round(v, 2) for v in p.bounds]) for p in extra]}
    if rebuilt:
        before, after = joined(a, holes), joined(affinity.translate(_copper(*rebuilt, None), *shift), holes)
        report["joined"] = sum(before)
        report["lost"] = [tuple(round(v, 2) for v in h[0][0]) for h, x, y in zip(holes, before, after) if x and not y]
        report["gained"] = sum(1 for x, y in zip(before, after) if y and not x)
    return report


def compare_mask(job: tuple) -> dict:
    """阻焊层或锡膏层。没有开窗的层，客户端不导出文件。"""
    label, original, exported, shift = job
    a, b = render(*reversed(original)), affinity.translate(render(*reversed(exported)), *shift) if exported else Polygon()
    size = lambda p: max(p.bounds[2] - p.bounds[0], p.bounds[3] - p.bounds[1])
    missing, extra = _pieces(a.difference(b.buffer(MASK_TOLERANCE))), _pieces(b.difference(a.buffer(MASK_TOLERANCE)))
    corners = [p for p in missing if size(p) <= CORNER_SIZE]
    boxes = lambda pieces: [(round(p.area, 4), [round(v, 2) for v in p.bounds]) for p in pieces]
    return {"layer": label, "original": a.area, "client": b.area, "difference": a.symmetric_difference(b).area, "corners": len(corners),
            "missing": boxes(p for p in missing if size(p) > CORNER_SIZE), "extra": boxes(extra)}


def mask_layers(path: Path) -> dict[int, tuple[str, str]]:
    """阻焊层、锡膏层：Altium 层编号 → (文件名, 内容)。"""
    return {role: (name, text) for name, text in _texts(path) if is_gerber(text) and (role := _role(name, text)) in MASK_LAYERS}


def drilled(sources, dx: float = 0.0, dy: float = 0.0) -> list[tuple]:
    """钻孔文件里的全部孔：[(两个端点, 直径, 是否金属化)]，圆孔的两个端点相同。单位 mm。"""
    out = []
    for hit in (h for d in sources.drills for h in d.hits):
        ends = sorted([(mm(hit.x) + dx, mm(hit.y) + dy), (mm(hit.end[0]) + dx, mm(hit.end[1]) + dy)] if hit.is_slot else [(mm(hit.x) + dx, mm(hit.y) + dy)] * 2)
        out.append((ends, mm(hit.diameter), hit.plated))
    return out


def compare_drills(original, exported, shift) -> tuple[bool, str]:
    """逐孔一一配对。槽孔用两个端点比，方向不分先后。"""
    a, b = drilled(original), drilled(exported, *shift)
    near: dict[tuple, list[int]] = {}
    for k, (ends, _, _) in enumerate(b):
        near.setdefault((round(ends[0][0], 1), round(ends[0][1], 1)), []).append(k)
    used, worst, worst_diameter, unmatched = set(), 0.0, 0.0, []
    for ends, diameter, plated in a:
        cx, cy = round(ends[0][0], 1), round(ends[0][1], 1)
        cells = [(round(cx + i / 10, 1), round(cy + j / 10, 1)) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        best = None
        for k in (k for cell in cells for k in near.get(cell, []) if k not in used):
            distance = max(math.dist(p, q) for p, q in zip(ends, b[k][0]))
            same = abs(b[k][1] - diameter) <= DIAMETER_TOLERANCE and b[k][2] == plated
            if distance <= DRILL_TOLERANCE and same and (best is None or distance < best[0]):
                best = (distance, k)
        if best is None:
            unmatched.append((tuple(round(v, 3) for v in ends[0]), round(diameter, 4), plated))
        else:
            used.add(best[1])
            worst, worst_diameter = max(worst, best[0]), max(worst_diameter, abs(b[best[1]][1] - diameter))
    ok = bool(a) and not unmatched and len(used) == len(b)
    slots = sum(1 for ends, _, _ in a if ends[0] != ends[1])
    text = (f"{'一致' if ok else '不一致'}。原厂 {len(a)} 个孔（槽孔 {slots} 个），客户端 {len(b)} 个，对上 {len(used)} 个；"
            f"位置最大相差 {worst:.4f} mm，孔径最大相差 {worst_diameter:.4f} mm" + ("，金属化全部相同" if ok else ""))
    return ok, text + "".join(f"\n      对不上：{u}" for u in unmatched[:3])


def main() -> int:
    parser = argparse.ArgumentParser(description="铜层、开窗层和钻孔比对：原厂与客户端导出的制造文件")
    parser.add_argument("cases", nargs="+", help="有原厂 Gerber 的用例，如 C1 C2 C3")
    parser.add_argument("--exported", type=Path, default=ROOT / "out" / "client-check", help="client_check.py 的输出目录")
    args = parser.parse_args()
    jobs, masks, drills, ok = [], [], [], True
    for case_id in map(str.upper, args.cases):
        case = load_cases()[case_id]
        board = read_pcbdoc(case.pcbdoc_path(default_data_dir()))
        original, exported = case.local_path(default_data_dir(), "gerber"), args.exported / case_id / "gerber"
        for path in (original, exported):
            if not path.is_dir():
                print(f"错误：没有 {path}", file=sys.stderr)
                return 2
        sources = [load_sources(p) for p in (original, exported)]
        ours, theirs = (precheck(board, s).to_dict()["gerber_offset_mm"] for s in sources)
        shift = (theirs[0] - ours[0], theirs[1] - ours[1])  # 两套文件的坐标原点可能不同
        same, text = compare_drills(*sources, shift)
        drills.append(f"{case_id} 钻孔：{text}")
        ok &= same
        a, b = copper_layers(original, board), copper_layers(exported, board)
        rebuilt = exported.with_name("gerber-rebuilt")
        c = copper_layers(rebuilt, board) if any(l.plane for l in board.layers) else {}
        holes = drilled(sources[0])
        windows = mask_layers(original), mask_layers(exported)
        for number, name in MASK_LAYERS.items():
            if number not in windows[0]:
                print(f"错误：{case_id} {name} 缺原厂文件", file=sys.stderr)
                return 2
            masks.append((f"{case_id} {name}", windows[0][number], windows[1].get(number), shift))
        outline = [(mm(x) - ours[0], mm(y) - ours[1]) for x, y in flatten(board.outline)]  # 换到原厂文件的坐标
        for number, layer in enumerate(board.layers, 1):
            label = f"{case_id} 第 {number} 层 {layer.name}{'（内电层）' if layer.plane else ''}"
            if number not in a or number not in b:
                print(f"错误：{label} 缺文件（原厂 {number in a}，客户端 {number in b}）", file=sys.stderr)
                return 2
            else:
                jobs.append((label, a[number], b[number], shift, outline, c[number] if layer.plane else None, holes))
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        for r in [*pool.map(compare, jobs), *pool.map(compare_mask, masks)]:
            same = not r["missing"] and not r["extra"]
            ok &= same and not r.get("lost")
            print(f"{r['layer']}：{'一致' if same else '不一致'}。原厂 {r['original']:.3f} mm²，客户端 {r['client']:.3f} mm²，"
                  f"两边共差 {r['difference']:.3f} mm²；超差：少 {len(r['missing'])} 处，多 {len(r['extra'])} 处"
                  + (f"；直角变圆角 {r['corners']} 处" if r.get("corners") else ""))
            for what, items in (("少", r["missing"]), ("多", r["extra"])):
                for area, bounds in items[:3]:
                    print(f"      {what} {area} mm²，范围 {bounds}")
            if "lost" in r:
                print(f"      客户端重建内电层后：原来接在这一层的 {r['joined']} 个孔"
                      + (f"断开了 {len(r['lost'])} 个，例如 {r['lost'][:3]}" if r["lost"] else "都还接着")
                      + (f"，另有 {r['gained']} 个新接上" if r["gained"] else ""))
    for line in drills:
        print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
