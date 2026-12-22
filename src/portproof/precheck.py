"""源一致性预检：确认原厂 Gerber、钻孔文件与 PcbDoc 是同一版本。

真值 B 要拿原厂制造文件和嘉立创EDA 的导出结果比对。如果制造文件生成之后 PcbDoc 又改过，
比出来的差异就不是转换造成的，所以先做预检。比这几样东西：

  钻孔  每个过孔、通孔焊盘的位置、孔径和是否金属化，与钻孔文件里的孔逐个配对；
  焊盘  顶层、底层每个焊盘和过孔的位置，与铜层 Gerber 里的闪光逐个配对；
  铜皮  顶层、底层的铜皮区域，与铜层 Gerber 的区域轮廓比较；
  开窗  每个焊盘和过孔在阻焊层、锡膏层上的开窗，与这几层 Gerber 里的闪光逐个配对；
  板框  板框的外接矩形，与轮廓层（X2 的 Profile，或 GKO、GM1 等机械层）比较。

制造文件的坐标原点通常和 PcbDoc 不同：先用投票法找出平移量（抽一部分点，统计它们与 PcbDoc
各点的坐标差，票数最多的就是平移量），再按位置配对。报告里的坐标都换算到制造文件的坐标系，
方便在 Gerber 查看器里对照。
"""

from __future__ import annotations

import math
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .excellon import DrillFile, ExcellonError, is_excellon, parse_excellon
from .gerber import ApertureShape, GerberError, GerberLayer, aperture_shape, is_gerber, parse_gerber
from .ir import BOTTOM_LAYER, MULTI_LAYER, TOP_LAYER, Board, flatten, from_mm, mm, polygon_area
from .masks import Masks
from .project import is_result

__all__ = ["Check", "PrecheckError", "PrecheckReport", "Sources", "load_sources", "precheck"]

POSITION_TOLERANCE = from_mm(0.01)  # 与验收标准 T5 的孔位容差相同
DIAMETER_TOLERANCE = from_mm(0.005)  # 吸收钻孔文件里直径的舍入，例如 0.3 mm 写成 0.01181 英寸
SHAPE_TOLERANCE = from_mm(0.005)  # 焊盘外形与 Gerber 孔径的尺寸容差
AREA_TOLERANCE = 0.005  # 铜皮区域的相对面积容差：两边的圆弧都按折线展开，略有出入
OUTLINE_TOLERANCE = from_mm(0.02)
MAX_EXAMPLES = 10
MAX_MEMBER_SIZE = 64 << 20  # 压缩包里单个文件的上限，防止解压炸弹

_FILE_FUNCTION = re.compile(r"%TF\.FileFunction,([^*%]*)\*%")


class PrecheckError(ValueError):
    """制造文件无法读取。"""


# ---- 读取制造文件 ----


@dataclass
class Sources:
    """一组制造文件：只解析预检用得到的铜层、阻焊层、锡膏层、轮廓层和钻孔文件。"""

    label: str
    drills: list[DrillFile] = field(default_factory=list)
    top: GerberLayer | None = None
    bottom: GerberLayer | None = None
    masks: dict[int, GerberLayer] = field(default_factory=dict)  # 阻焊层、锡膏层，键是 Altium 层编号（见 MASK_LAYERS）
    outlines: list[GerberLayer] = field(default_factory=list)  # 候选轮廓层，X2 的 Profile 排在最前
    files: int = 0  # 读到的文件总数
    from_easyeda: bool = False  # 文件头写明是嘉立创EDA 导出的：那是转换以后的结果，不能当原厂文件用
    software: str = ""  # 文件头写明的输出软件和版本，例如 Altium Designer 24.4.1
    warnings: list[str] = field(default_factory=list)


_SOFTWARE = re.compile(r"TF\.GenerationSoftware,[^,*\r\n]*,([^,*\r\n]{1,60}),([\w.]{1,20})")
_EASYEDA = re.compile(r"^(?:G04|;)\s*(?:EasyEDA|LCEDA|JLCEDA|嘉立创)", re.IGNORECASE | re.MULTILINE)


def _iter_files(path: Path):
    """依次给出 (文件名, 内容)。目录递归读取，.zip 在内存里读取，不解压到磁盘。

    里面如果有本工具以前的输出，整个跳过：那是客户端导出的，不是原厂文件。
    """
    if path.is_dir():
        for child in sorted(path.iterdir()):
            if not (child.is_dir() and is_result(child)):
                yield from _iter_files(child)
    elif path.suffix.lower() == ".zip":
        try:
            archive = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            raise PrecheckError(f"{path.name} 不是有效的 zip 文件") from exc
        with archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                if info.file_size > MAX_MEMBER_SIZE:
                    raise PrecheckError(f"{path.name} 里的 {info.filename} 超过 {MAX_MEMBER_SIZE >> 20} MB，不读取")
                yield info.filename.rsplit("/", 1)[-1], archive.read(info)
    else:
        yield path.name, path.read_bytes()


MASK_LAYERS = {37: "顶层阻焊", 38: "底层阻焊", 35: "顶层锡膏", 36: "底层锡膏"}
_MASK_FUNCTIONS = {"Soldermask,Top": 37, "Soldermask,Bot": 38, "Paste,Top": 35, "Paste,Bot": 36}
_MASK_EXTENSIONS = {"GTS": 37, "GBS": 38, "GTP": 35, "GBP": 36}


def _role(name: str, text: str) -> str | int:
    """按 X2 文件属性判断用途；没有属性时按 Altium 的扩展名约定。"""
    match = _FILE_FUNCTION.search(text[:8192])
    if match:
        function = match.group(1)
        if function.startswith("Profile"):
            return "outline"
        if function.startswith("Copper,L1,"):
            return "top"
        if function.startswith("Copper,") and ",Bot" in function:
            return "bottom"
        return _MASK_FUNCTIONS.get(",".join(function.split(",")[:2]), "other")
    ext = name.rsplit(".", 1)[-1].upper() if "." in name else ""
    if ext == "GTL":
        return "top"
    if ext == "GBL":
        return "bottom"
    if ext == "GKO" or re.fullmatch(r"GM\d+", ext):
        return "outline"
    return _MASK_EXTENSIONS.get(ext, "other")


def load_sources(path: str | Path) -> Sources:
    path = Path(path)
    if not path.exists():
        raise PrecheckError(f"找不到制造文件：{path}")
    sources = Sources(str(path))
    outlines: list[tuple[int, str, GerberLayer]] = []
    for name, data in _iter_files(path):
        sources.files += 1
        text = data.decode("latin-1")
        try:
            if (is_excellon(text) or is_gerber(text)) and _EASYEDA.search(text[:1000]):
                sources.from_easyeda = True
            if not sources.software and (made := _SOFTWARE.search(text[:8192])):
                sources.software = " ".join(part.strip() for part in made.groups())
            if is_excellon(text):
                drill = parse_excellon(text, name)
                sources.drills.append(drill)
                sources.warnings += drill.warnings
            elif is_gerber(text):
                role = _role(name, text)
                if role == "other":
                    continue
                layer = parse_gerber(text, name)
                sources.warnings += layer.warnings
                if role in ("top", "bottom"):
                    if getattr(sources, role) is not None:
                        sources.warnings.append(f"{name}：已有{'顶' if role == 'top' else '底'}层铜皮文件，忽略这一个")
                    else:
                        setattr(sources, role, layer)
                elif role in MASK_LAYERS:
                    if role in sources.masks:
                        sources.warnings.append(f"{name}：已有{MASK_LAYERS[role]}文件，忽略这一个")
                    else:
                        sources.masks[role] = layer
                elif layer.bbox is not None:
                    rank = 0 if layer.file_function.startswith("Profile") else 1 if name.upper().endswith(".GKO") else 2
                    outlines.append((rank, name, layer))
        except (ExcellonError, GerberError) as exc:
            raise PrecheckError(str(exc)) from exc
    sources.outlines = [layer for _, _, layer in sorted(outlines, key=lambda t: (t[0], _natural(t[1])))]
    sources.drills = _without_duplicates(sources.drills, sources.warnings)
    return sources


def _without_duplicates(drills: list[DrillFile], warnings: list[str]) -> list[DrillFile]:
    """去掉内容完全包含在另一个文件里的钻孔文件。嘉立创EDA 除了总的 PTH 文件，还单独导出一份只有过孔的，孔是重复的。"""
    keep = []
    for k, drill in enumerate(drills):
        hits = {(h.x, h.y, h.diameter, h.end) for h in drill.hits}
        others = [(j, o, {(h.x, h.y, h.diameter, h.end) for h in o.hits}) for j, o in enumerate(drills) if j != k]
        inside = [o for j, o, theirs in others if hits < theirs or hits == theirs and j < k]  # 板上只有过孔时两份完全相同，留前一份
        if hits and inside:
            warnings.append(f"{drill.name}：{len(drill.hits)} 个孔都已包含在 {inside[0].name} 里，忽略这个文件")
        else:
            keep.append(drill)
    return keep


def _natural(name: str) -> list:
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name)]


# ---- 配对 ----


def _pair(ref: list[tuple[int, int]], moved: list[tuple[int, int]], offset: tuple[int, int], tol: int, prefer=None):
    """把 moved 平移 offset 后与 ref 逐点配对，返回 [(ref 序号, moved 序号)]。每个点最多配一次。

    同一位置有几个点时（例如盘中孔：焊盘中心打过孔），先比距离，再用 prefer(ref 序号, moved 序号)
    挑属性也相符的那个。
    """
    cell = max(tol, 1)
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, (x, y) in enumerate(ref):
        grid[(x // cell, y // cell)].append(i)
    used: set[int] = set()
    pairs = []
    for j, (x, y) in enumerate(moved):
        x, y = x + offset[0], y + offset[1]
        best = None
        for gx in (x // cell - 1, x // cell, x // cell + 1):
            for gy in (y // cell - 1, y // cell, y // cell + 1):
                for i in grid.get((gx, gy), ()):
                    if i in used:
                        continue
                    d = max(abs(ref[i][0] - x), abs(ref[i][1] - y))
                    if d > tol:
                        continue
                    key = (d, 0 if prefer is None or prefer(i, j) else 1)
                    if best is None or key < best[0]:
                        best = (key, i)
        if best is not None:
            used.add(best[1])
            pairs.append((best[1], j))
    return pairs


def _candidates(ref: list[tuple[int, int]], moved: list[tuple[int, int]], tol: int = POSITION_TOLERANCE, keep: int = 5):
    """投票求候选平移量：抽一部分 moved 点，统计它们与 ref 各点的坐标差，返回票数最多的几个。"""
    if not ref or not moved:
        return []
    sample = moved[:: max(1, len(moved) // 64)]
    votes = Counter((round((ax - bx) / tol), round((ay - by) / tol)) for bx, by in sample for ax, ay in ref)
    return [(kx * tol, ky * tol) for (kx, ky), _ in votes.most_common(keep)]


def _best_offset(groups, candidates, tol: int = POSITION_TOLERANCE) -> tuple[int, int] | None:
    """在候选里挑让各组 (ref, moved) 配上总点数最多的平移量，同分取排在前面的；再用配上的点求平均。"""
    best, best_pairs, best_count = None, [], -1
    for offset in candidates:
        pairs = [_pair(ref, moved, offset, 2 * tol) for ref, moved in groups]
        count = sum(len(p) for p in pairs)
        if count > best_count:
            best, best_pairs, best_count = offset, pairs, count
    if best is None or best_count == 0:
        return best
    dx = [ref[i][0] - moved[j][0] for (ref, moved), pairs in zip(groups, best_pairs) for i, j in pairs]
    dy = [ref[i][1] - moved[j][1] for (ref, moved), pairs in zip(groups, best_pairs) for i, j in pairs]
    return round(sum(dx) / len(dx)), round(sum(dy) / len(dy))


def align_points(ref, moved, tol: int = POSITION_TOLERANCE) -> tuple[int, int] | None:
    """求让 moved 平移后与 ref 对上最多的平移量（ref ≈ moved + 平移量），点集为空时返回 None。"""
    group = (list(ref), list(moved))
    return _best_offset([group], _candidates(*group, tol=tol), tol=tol)


# ---- 报告 ----


@dataclass
class Check:
    key: str  # drills / pads_top / pads_bottom / copper / openings / outline
    title: str
    status: str  # pass / fail / skip
    summary: str
    details: dict = field(default_factory=dict)
    examples: list[str] = field(default_factory=list)


@dataclass
class PrecheckReport:
    pcbdoc: str
    sources: str
    drill_offset: tuple[int, int] | None
    gerber_offset: tuple[int, int] | None
    checks: list[Check]
    warnings: list[str] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        statuses = {c.status for c in self.checks}
        if "fail" in statuses:
            return "fail"
        return "pass" if "pass" in statuses else "skip"

    def to_dict(self) -> dict:
        def offset(value):
            return None if value is None else [round(mm(value[0]), 4), round(mm(value[1]), 4)]

        return {
            "pcbdoc": self.pcbdoc,
            "sources": self.sources,
            "verdict": self.verdict,
            "drill_offset_mm": offset(self.drill_offset),
            "gerber_offset_mm": offset(self.gerber_offset),
            "checks": [
                {"key": c.key, "status": c.status, "summary": c.summary, "details": c.details, "examples": c.examples}
                for c in self.checks
            ],
            "warnings": list(self.warnings),
        }


def _pick(groups: list[list[str]], limit: int = MAX_EXAMPLES) -> list[str]:
    """从几类差异里轮流挑示例，每一类都能露面。"""
    picked: list[str] = []
    queues = [list(g) for g in groups if g]
    while queues and len(picked) < limit:
        for queue in list(queues):
            if len(picked) == limit:
                break
            picked.append(queue.pop(0))
            if not queue:
                queues.remove(queue)
    return picked


def _xy(x: float, y: float) -> str:
    return f"({mm(x):.3f}, {mm(y):.3f})"


@dataclass(frozen=True)
class _Item:
    x: int
    y: int
    label: str
    diameter: int = 0
    plated: bool | None = None
    slot_length: int = 0  # 槽孔全长；圆孔为 0
    look: tuple[str, int, int, int] | None = None  # 某一面上的外形：(类别, 外接宽, 外接高, 圆角半径)


_SHAPE_NAMES = {
    "circle": "圆形",
    "obround": "长圆形",
    "rect": "矩形",
    "rounded_rect": "圆角矩形",
    "octagon": "八边形",
    "polygon": "正多边形",
    "macro": "宏孔径",
}


def _pad_look(pad, side: int) -> tuple[str, int, int, int]:
    """焊盘在某一面的外形，已按焊盘旋转角求出外接矩形。"""
    shape, size, radius = pad.on_side(side)
    return _turned(shape, size, radius, pad.rotation)


def _turned(shape: str, size: tuple[int, int], radius: int, rotation: float) -> tuple[str, int, int, int]:
    sx, sy = size
    if shape == "round":
        kind, r = ("circle", sx / 2) if sx == sy else ("obround", min(sx, sy) / 2)
    elif shape == "rounded_rect":
        kind, r = "rounded_rect", radius
    else:
        kind, r = shape, 0
    a = math.radians(rotation)
    c, s = abs(math.cos(a)), abs(math.sin(a))
    inner_w, inner_h = sx - 2 * r, sy - 2 * r
    width = inner_w * c + inner_h * s + 2 * r
    height = inner_w * s + inner_h * c + 2 * r
    return kind, round(width), round(height), radius if kind == "rounded_rect" else 0


def _look_matches(look: tuple[str, int, int, int], aperture: ApertureShape) -> bool:
    kind, width, height, radius = look
    if abs(width - aperture.width) > SHAPE_TOLERANCE or abs(height - aperture.height) > SHAPE_TOLERANCE:
        return False
    if kind == "circle":
        return aperture.kind in ("circle", "macro")
    if kind == "obround":
        return aperture.kind in ("obround", "macro")
    if kind == "rect":
        return aperture.kind in ("rect", "macro")
    if kind == "octagon":
        return aperture.kind in ("polygon", "macro")
    if kind == "rounded_rect":
        if aperture.kind == "macro":
            return abs(aperture.corner_radius - radius) <= SHAPE_TOLERANCE
        if aperture.kind == "rect":
            return radius <= SHAPE_TOLERANCE
        return aperture.kind in ("obround", "circle") and abs(radius - min(width, height) / 2) <= SHAPE_TOLERANCE
    return False


def _look_text(kind: str, width: float, height: float) -> str:
    return f"{_SHAPE_NAMES.get(kind, kind)} {mm(width):.3f} × {mm(height):.3f} mm"


def _pad_label(board: Board, pad) -> str:
    owner = board.components[pad.component].designator if pad.component is not None else "自由焊盘"
    return f"焊盘 {owner}.{pad.name}"


def _holes(board: Board) -> list[_Item]:
    items = [_Item(v.x, v.y, f"过孔 #{v.index + 1}", v.hole, True) for v in board.vias]
    items += [
        _Item(p.x, p.y, _pad_label(board, p), p.hole, p.plated, p.slot_length if p.hole_shape == "slot" else 0)
        for p in board.pads
        if p.hole > 0
    ]
    return items


def _flash_targets(board: Board, side: int) -> list[_Item]:
    items = [
        _Item(p.x, p.y, _pad_label(board, p), look=_pad_look(p, side))
        for p in board.pads
        if p.layer in (side, MULTI_LAYER)
    ]
    items += [
        _Item(v.x, v.y, f"过孔 #{v.index + 1}", look=("circle", v.diameter, v.diameter, 0))
        for v in board.vias
        if (side == TOP_LAYER and v.layer_start == TOP_LAYER) or (side == BOTTOM_LAYER and v.layer_end == BOTTOM_LAYER)
    ]
    return items


def _check_drills(board: Board, sources: Sources, hint: tuple[int, int] | None) -> tuple[Check, tuple[int, int] | None]:
    """hint 是 Gerber 的平移量：钻孔文件通常与 Gerber 同一个原点，配上的孔数相同时优先用它。"""
    if not sources.drills:
        return Check("drills", "钻孔", "skip", "没有钻孔文件"), None
    expected = _holes(board)
    hits = [h for d in sources.drills for h in d.hits]
    if not expected and not hits:
        return Check("drills", "钻孔", "pass", "PcbDoc 和钻孔文件都没有孔"), None
    group = ([(e.x, e.y) for e in expected], [h.center for h in hits])
    offset = _best_offset([group], ([hint] if hint else []) + _candidates(*group))
    if offset is None:
        return Check("drills", "钻孔", "fail", f"PcbDoc 有 {len(expected)} 个孔，钻孔文件有 {len(hits)} 个"), None
    pairs = _pair(*group, offset, POSITION_TOLERANCE,
                  prefer=lambda i, j: abs(expected[i].diameter - hits[j].diameter) <= DIAMETER_TOLERANCE)
    dx, dy = offset
    paired_e = {i for i, _ in pairs}
    paired_h = {j for _, j in pairs}
    diameter_bad = [(i, j) for i, j in pairs if abs(expected[i].diameter - hits[j].diameter) > DIAMETER_TOLERANCE]
    plating_bad = [(i, j) for i, j in pairs if hits[j].plated is not None and hits[j].plated != expected[i].plated]
    slot_bad = [(i, j) for i, j in pairs if not _slot_matches(expected[i], hits[j])]
    missing = [i for i in range(len(expected)) if i not in paired_e]
    extra = [j for j in range(len(hits)) if j not in paired_h]
    examples = _pick(
        [
            [f"{expected[i].label} {_xy(expected[i].x - dx, expected[i].y - dy)}，"
             f"孔径 {mm(expected[i].diameter):.3f} mm：钻孔文件里没有" for i in missing],
            [f"钻孔文件的{'槽孔' if hits[j].is_slot else '孔'} {_xy(*hits[j].center)}，"
             f"孔径 {mm(hits[j].diameter):.3f} mm：PcbDoc 里没有" for j in extra],
            [f"{expected[i].label} {_xy(*hits[j].center)}：孔径 {mm(expected[i].diameter):.3f} mm，"
             f"钻孔文件为 {mm(hits[j].diameter):.3f} mm" for i, j in diameter_bad],
            [f"{expected[i].label} {_xy(*hits[j].center)}：PcbDoc 为{'金属化' if expected[i].plated else '非金属化'}，"
             "钻孔文件相反" for i, j in plating_bad],
            [f"{expected[i].label} {_xy(*hits[j].center)}：PcbDoc 为{_slot_text(expected[i].slot_length)}，"
             f"钻孔文件为{_slot_text(_hit_slot_length(hits[j]))}" for i, j in slot_bad],
        ]
    )
    error = max(
        (max(abs(expected[i].x - hits[j].center[0] - dx), abs(expected[i].y - hits[j].center[1] - dy)) for i, j in pairs),
        default=0,
    )
    details = {
        "expected": len(expected),
        "actual": len(hits),
        "matched": len(pairs),
        "missing": len(missing),
        "extra": len(extra),
        "diameter_mismatch": len(diameter_bad),
        "plating_mismatch": len(plating_bad),
        "slot_mismatch": len(slot_bad),
        "max_position_error_mm": round(mm(error), 5),
        "slots": sum(1 for h in hits if h.is_slot),
    }
    if not (missing or extra or diameter_bad or plating_bad or slot_bad):
        slots = details["slots"]
        same = f"孔径、PTH/NPTH 和 {slots} 个槽孔的槽长都一致" if slots else "孔径和 PTH/NPTH 都一致"
        summary = f"{len(hits)} 个孔全部对上（位置最大偏差 {mm(error):.4f} mm），{same}"
        return Check("drills", "钻孔", "pass", summary, details), offset
    parts = [f"PcbDoc {len(expected)} 个孔，钻孔文件 {len(hits)} 个，对上 {len(pairs)} 个"]
    if missing:
        parts.append(f"PcbDoc 有 {len(missing)} 个孔在钻孔文件里找不到")
    if extra:
        parts.append(f"钻孔文件多出 {len(extra)} 个")
    if diameter_bad:
        parts.append(f"孔径不同 {len(diameter_bad)} 个")
    if plating_bad:
        parts.append(f"金属化属性不同 {len(plating_bad)} 个")
    if slot_bad:
        parts.append(f"槽孔不同 {len(slot_bad)} 个")
    return Check("drills", "钻孔", "fail", "；".join(parts), details, examples), offset


def _hit_slot_length(hit) -> int:
    """钻孔文件里槽孔的全长：铣刀走过的长度加一个刀具直径；圆孔为 0。"""
    if not hit.is_slot:
        return 0
    return round(math.hypot(hit.end[0] - hit.x, hit.end[1] - hit.y)) + hit.diameter


def _slot_matches(item: _Item, hit) -> bool:
    length = _hit_slot_length(hit)
    if bool(item.slot_length) != bool(length):
        return False
    return abs(item.slot_length - length) <= POSITION_TOLERANCE


def _slot_text(length: int) -> str:
    return f"长 {mm(length):.3f} mm 的槽孔" if length else "圆孔"


def _check_pads(board: Board, layer: GerberLayer | None, side: int, offset) -> Check:
    key, title = ("pads_top", "顶层焊盘") if side == TOP_LAYER else ("pads_bottom", "底层焊盘")
    if layer is None:
        return Check(key, title, "skip", f"没有{title[:2]}铜皮 Gerber")
    expected = _flash_targets(board, side)
    flashes = layer.flashes
    if not expected and not flashes:
        return Check(key, title, "pass", f"PcbDoc 这一面没有焊盘和过孔，{layer.name} 也没有闪光")
    ref = [(e.x, e.y) for e in expected]
    moved = [(f.x, f.y) for f in flashes]
    if offset is None:
        return Check(key, title, "fail", f"PcbDoc 有 {len(expected)} 个焊盘和过孔，{layer.name} 里有 {len(flashes)} 个闪光")
    shapes: dict[int, ApertureShape | None] = {}

    def shape_of(code: int) -> ApertureShape | None:
        if code not in shapes:
            shapes[code] = aperture_shape(layer, code)
        return shapes[code]

    def same_look(i: int, j: int) -> bool:
        aperture = shape_of(flashes[j].aperture)
        return expected[i].look is not None and aperture is not None and _look_matches(expected[i].look, aperture)

    pairs = _pair(ref, moved, offset, POSITION_TOLERANCE, prefer=same_look)
    dx, dy = offset
    paired_e = {i for i, _ in pairs}
    paired_f = {j for _, j in pairs}
    missing = [i for i in range(len(expected)) if i not in paired_e]
    extra = [j for j in range(len(flashes)) if j not in paired_f]
    shape_bad = []
    for i, j in pairs:
        if expected[i].look is not None and shape_of(flashes[j].aperture) is not None and not same_look(i, j):
            shape_bad.append((i, j))
    details = {
        "file": layer.name,
        "expected": len(expected),
        "actual": len(flashes),
        "matched": len(pairs),
        "missing": len(missing),
        "extra": len(extra),
        "shape_mismatch": len(shape_bad),
        "shape_checked": sum(1 for i, j in pairs if expected[i].look is not None and shapes.get(flashes[j].aperture)),
    }
    if not missing and not extra and not shape_bad:
        checked = details["shape_checked"]
        tail = "位置、形状和尺寸都一致" if checked == len(pairs) else f"其中 {checked} 个核对了形状和尺寸，也都一致"
        summary = f"{len(pairs)} 个焊盘和过孔与 {layer.name} 的闪光全部对上，{tail}"
        return Check(key, title, "pass", summary, details)
    examples = _pick(
        [
            [f"{expected[i].label} {_xy(expected[i].x - dx, expected[i].y - dy)}：Gerber 里没有" for i in missing],
            [f"Gerber 闪光 {_xy(flashes[j].x, flashes[j].y)}（D{flashes[j].aperture} "
             f"{layer.apertures.get(flashes[j].aperture, '')}）：PcbDoc 里没有" for j in extra],
            [f"{expected[i].label} {_xy(flashes[j].x, flashes[j].y)}：PcbDoc 为{_look_text(*expected[i].look[:3])}，"
             f"Gerber 为{_look_text(shapes[flashes[j].aperture].kind, shapes[flashes[j].aperture].width, shapes[flashes[j].aperture].height)}"
             for i, j in shape_bad],
        ]
    )
    parts = [f"PcbDoc {len(expected)} 个焊盘和过孔，{layer.name} 有 {len(flashes)} 个闪光，对上 {len(pairs)} 个"]
    if missing:
        parts.append(f"PcbDoc 有 {len(missing)} 个在 Gerber 里找不到")
    if extra:
        parts.append(f"Gerber 多出 {len(extra)} 个")
    if shape_bad:
        parts.append(f"形状或尺寸不同 {len(shape_bad)} 个")
    summary = "；".join(parts)
    return Check(key, title, "fail", summary, details, examples)


Box = tuple[float, float, float, float]


def _box(points) -> Box:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _box_distance(a: Box, b: Box) -> float:
    return max(abs(a[k] - b[k]) for k in range(4))


def _box_inside(inner: Box, outer: Box, tol: float = OUTLINE_TOLERANCE) -> bool:
    return inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol


def _area_close(a: float, b: float) -> bool:
    return abs(a - b) <= AREA_TOLERANCE * max(a, b, 1.0)


def _box_text(box: Box) -> str:
    return f"{_xy(box[0], box[1])}–{_xy(box[2], box[3])}"


def _fill_box(fill, dx: int, dy: int) -> Box:
    """填充的外接矩形：两个对角点围成的矩形绕中心旋转。"""
    cx, cy = (fill.x1 + fill.x2) / 2, (fill.y1 + fill.y2) / 2
    a = math.radians(fill.rotation)
    corners = [
        (cx + (x - cx) * math.cos(a) - (y - cy) * math.sin(a) - dx, cy + (x - cx) * math.sin(a) + (y - cy) * math.cos(a) - dy)
        for x in (fill.x1, fill.x2)
        for y in (fill.y1, fill.y2)
    ]
    return _box(corners)


def _check_copper(board: Board, sources: Sources, offset) -> Check:
    """铜皮区域与 Gerber 的区域轮廓（G36/G37）比对。

    Altium 输出时会把相互接触或重叠的同层铜皮合成一个轮廓，所以除了一对一配对，还承认两种情况：
    一个轮廓正好是几块铜皮外接矩形的并（合并），以及一块铜皮完全落在某个轮廓里（覆盖）。
    孔洞与亮极性的区域逐个配对；被合并或覆盖的铜皮，它的孔洞可以没有对应。
    """
    sides = [(side, layer) for side, layer in ((TOP_LAYER, sources.top), (BOTTOM_LAYER, sources.bottom)) if layer]
    if not sides:
        return Check("copper", "铜皮区域", "skip", "没有顶层或底层铜皮 Gerber")
    if offset is None:
        return Check("copper", "铜皮区域", "skip", "没有求出 Gerber 的坐标平移量")
    dx, dy = offset
    totals = Counter()
    missing, extra, holes_extra, holes_missing = [], [], [], []
    for side, layer in sides:
        name = "顶层" if side == TOP_LAYER else "底层"
        shapes = []
        for region in board.regions:
            if region.layer != side or region.keepout or region.kind != 0:
                continue
            points = [(x - dx, y - dy) for x, y in flatten(region.outline)]
            shapes.append((region, _box(points), polygon_area(points)))
        dark = [c for c in layer.regions if c.dark]
        clear = [c for c in layer.regions if not c.dark]
        used: set[int] = set()
        matched: set[int] = set()
        for k, (_, box, area) in enumerate(shapes):
            best = None
            for j, contour in enumerate(dark):
                if j in used or not _area_close(area, contour.area):
                    continue
                d = _box_distance(box, contour.bbox)
                if d <= OUTLINE_TOLERANCE and (best is None or d < best[0]):
                    best = (d, j)
            if best is not None:
                used.add(best[1])
                matched.add(k)
        rest = [k for k in range(len(shapes)) if k not in matched]
        merged: set[int] = set()
        for j, contour in enumerate(dark):
            if j in used:
                continue
            inside = [k for k in rest if k not in merged and _box_inside(shapes[k][1], contour.bbox)]
            if len(inside) >= 2:
                union = _box([pt for k in inside for pt in (shapes[k][1][:2], shapes[k][1][2:])])
                if _box_distance(union, contour.bbox) <= OUTLINE_TOLERANCE:
                    used.add(j)
                    merged.update(inside)
                    totals["merged_contours"] += 1
        covered = {k for k in rest if k not in merged and any(_box_inside(shapes[k][1], c.bbox) for c in dark)}
        fills = [_fill_box(f, dx, dy) for f in board.fills if f.layer == side and not f.keepout]
        for j, contour in enumerate(dark):
            if j not in used and any(_box_distance(box, contour.bbox) <= OUTLINE_TOLERANCE for box in fills):
                used.add(j)
                totals["fill_contours"] += 1
        missing += [f"{name}铜皮 {_box_text(shapes[k][1])}：Gerber 里没有对应的区域"
                    for k in rest if k not in merged and k not in covered]
        extra += [f"{name} Gerber 区域 {_box_text(c.bbox)}：PcbDoc 里没有对应的铜皮" for j, c in enumerate(dark) if j not in used]
        # 孔洞
        hole_shapes = []
        for k, (region, _, _) in enumerate(shapes):
            for hole in region.holes:
                points = [(x - dx, y - dy) for x, y in hole]
                hole_shapes.append((k, _box(points), polygon_area(points)))
        used_clear: set[int] = set()
        for k, box, area in hole_shapes:
            best = None
            for j, contour in enumerate(clear):
                if j in used_clear or not _area_close(area, contour.area):
                    continue
                d = _box_distance(box, contour.bbox)
                if d <= OUTLINE_TOLERANCE and (best is None or d < best[0]):
                    best = (d, j)
            if best is not None:
                used_clear.add(best[1])
                totals["holes"] += 1
            elif k in matched:
                holes_missing.append(f"{name}铜皮孔洞 {_box_text(box)}：Gerber 里没有对应的挖空")
            else:
                totals["holes_skipped"] += 1
        holes_extra += [f"{name} Gerber 挖空 {_box_text(c.bbox)}：PcbDoc 里没有对应的孔洞" for j, c in enumerate(clear) if j not in used_clear]
        totals["regions"] += len(shapes)
        totals["matched"] += len(matched)
        totals["merged_regions"] += len(merged)
        totals["covered"] += len(covered)
        totals["contours"] += len(dark)
    details = dict(totals) | {"missing": len(missing), "extra": len(extra), "hole_mismatch": len(holes_extra) + len(holes_missing)}
    if not totals["regions"] and not totals["contours"] and not holes_extra:
        return Check("copper", "铜皮区域", "pass", "PcbDoc 和 Gerber 的顶层、底层都没有铜皮区域", details)
    if not (missing or extra or holes_extra or holes_missing):
        notes = []
        if totals["merged_regions"]:
            notes.append(f"{totals['merged_regions']} 块被 Altium 合并成 {totals['merged_contours']} 个轮廓")
        if totals["covered"]:
            notes.append(f"{totals['covered']} 块落在别的铜皮里")
        if totals["holes_skipped"]:
            notes.append(f"这些铜皮上的 {totals['holes_skipped']} 个孔洞不单独比对")
        summary = (f"{totals['regions']} 块铜皮和 {totals['holes']} 个孔洞与 Gerber 的区域轮廓全部对上"
                   + (f"（其中 {'，'.join(notes)}）" if notes else ""))
        return Check("copper", "铜皮区域", "pass", summary, details)
    parts = [f"PcbDoc {totals['regions']} 块铜皮，Gerber {totals['contours']} 个区域轮廓"]
    if missing:
        parts.append(f"PcbDoc 有 {len(missing)} 块在 Gerber 里找不到")
    if extra:
        parts.append(f"Gerber 多出 {len(extra)} 个区域")
    if holes_extra or holes_missing:
        parts.append(f"孔洞对不上 {len(holes_extra) + len(holes_missing)} 个")
    return Check("copper", "铜皮区域", "fail", "；".join(parts), details, _pick([missing, extra, holes_missing, holes_extra]))


def _check_openings(board: Board, sources: Sources, offset) -> Check:
    """阻焊层、锡膏层上的开窗。

    焊盘和过孔的开窗按规则和各自的设置推出来，与 Gerber 的闪光逐个配对，比位置、形状和尺寸。
    直接画在这几层上的填充、区域，以及给铜皮单独设置的开窗，与剩下的闪光和区域轮廓比外接矩形。线条不比。

    直角焊盘的开窗，Altium 画成直角，嘉立创EDA 把四角做成圆角，半径等于扩展量；两种画法都算一致。
    """
    key, title = "openings", "开窗"
    if not sources.masks:
        return Check(key, title, "skip", "没有阻焊层和锡膏层 Gerber")
    if offset is None:
        return Check(key, title, "skip", "没有求出 Gerber 的坐标平移量")
    if any(o.mask is None for o in (*board.pads, *board.vias)):
        return Check(key, title, "skip", "文件较旧，焊盘或过孔的记录里没有开窗设置")
    dx, dy = offset
    masks = Masks(board)
    windows: dict[int, list] = defaultdict(list)
    for w in masks.windows():
        owner = _pad_label(board, board.pads[w.index]) if w.kind == "pad" else f"过孔 #{w.index + 1}"
        windows[w.layer].append((w, _Item(w.x, w.y, owner, look=_turned(w.shape, (w.width, w.height), w.radius, w.rotation))))
    drawn: dict[int, list[Box]] = defaultdict(list)
    for kind in ("fills", "regions"):
        for shape in getattr(board, kind):
            if shape.keepout:
                continue
            for layer, e in [(shape.layer, 0)] if shape.layer in MASK_LAYERS else masks.on_copper(kind, shape):
                box = _fill_box(shape, dx, dy) if kind == "fills" else _box([(x - dx, y - dy) for x, y in flatten(shape.outline)])
                drawn[layer].append((box[0] - e, box[1] - e, box[2] + e, box[3] + e))
    totals, per_layer, absent = Counter(), {}, []
    missing, extra, shape_bad = [], [], []
    for number, name in MASK_LAYERS.items():
        expected, boxes, gerber = [item for _, item in windows[number]], drawn[number], sources.masks.get(number)
        if gerber is None:
            if expected or boxes:
                absent.append(name)
            continue
        looks = {code: aperture_shape(gerber, code) for code in gerber.apertures}

        def same(i: int, j: int) -> bool:
            aperture, window = looks.get(gerber.flashes[j].aperture), windows[number][i][0]
            if aperture is None:
                return False
            if window.shape == "rect" and aperture.kind == "macro" and 0 < aperture.corner_radius <= window.expansion + SHAPE_TOLERANCE:
                return _look_matches(_turned("rounded_rect", (window.width, window.height), aperture.corner_radius, window.rotation), aperture)
            return _look_matches(expected[i].look, aperture)

        pairs = _pair([(e.x, e.y) for e in expected], [(f.x, f.y) for f in gerber.flashes], offset, POSITION_TOLERANCE, prefer=same)
        paired_e, paired_f = {i for i, _ in pairs}, {j for _, j in pairs}
        missing += [f"{name}：{e.label} {_xy(e.x - dx, e.y - dy)} 应当开窗，Gerber 里没有" for i, e in enumerate(expected) if i not in paired_e]
        for i, j in pairs:
            if not same(i, j):
                flash, aperture = gerber.flashes[j], looks.get(gerber.flashes[j].aperture)
                shape_bad.append(f"{name}：{expected[i].label} {_xy(flash.x, flash.y)} 应为{_look_text(*expected[i].look[:3])}，"
                                 f"Gerber 为{_look_text(aperture.kind, aperture.width, aperture.height) if aperture else '不认识的孔径'}")
        rest = [c.bbox for c in gerber.regions if c.dark]
        for j, flash in enumerate(gerber.flashes):
            if j not in paired_f:
                a = looks.get(flash.aperture)
                w, h = (a.width / 2, a.height / 2) if a else (0, 0)
                rest.append((flash.x - w, flash.y - h, flash.x + w, flash.y + h))
        for box in boxes:
            k = min(range(len(rest)), key=lambda k: _box_distance(box, rest[k]), default=None)
            if k is None or _box_distance(box, rest[k]) > OUTLINE_TOLERANCE:
                missing.append(f"{name}：画在这一层的图形 {_box_text(box)}，Gerber 里没有")
            else:
                rest.pop(k)
                totals["drawn"] += 1
        extra += [f"{name}：Gerber 的开窗 {_box_text(box)}，PcbDoc 里没有" for box in rest]
        totals["windows"] += len(pairs)
        per_layer[name] = len(expected) + len(boxes)
    details = dict(totals) | {"layers": per_layer, "absent": absent, "missing": len(missing), "extra": len(extra), "shape_mismatch": len(shape_bad)}
    listed = "、".join(f"{name} {n}" for name, n in per_layer.items())
    if missing or extra or shape_bad:
        parts = [f"应有开窗：{listed}"] + [f"{what} {len(items)} 个" for what, items in (("Gerber 里缺", missing), ("Gerber 多出", extra), ("形状或尺寸不同", shape_bad)) if items]
        return Check(key, title, "fail", "；".join(parts), details, _pick([missing, extra, shape_bad]))
    summary = f"{totals['windows'] + totals['drawn']} 个开窗全部对上（{listed}），位置、形状和尺寸都一致"
    if absent:
        summary += f"；没有{'、'.join(absent)}文件，未比较"
    return Check(key, title, "pass", summary, details)


def outline_bbox(board: Board) -> tuple[int, int, int, int] | None:
    """板框外接矩形：顶点，加上圆弧经过的 0°、90°、180°、270° 极值点。"""
    if not board.outline:
        return None
    xs, ys = [], []
    for v in board.outline:
        xs.append(v.x)
        ys.append(v.y)
        if v.arc and v.radius > 0:
            sweep = (v.end_angle - v.start_angle) % 360 or 360
            for k in range(4):
                if (k * 90 - v.start_angle) % 360 <= sweep:
                    xs.append(v.cx + v.radius * math.cos(math.radians(k * 90)))
                    ys.append(v.cy + v.radius * math.sin(math.radians(k * 90)))
    return round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))


def _check_outline(board: Board, sources: Sources, offset) -> Check:
    box = outline_bbox(board)
    if box is None:
        return Check("outline", "板框", "skip", "PcbDoc 没有板框")
    if not sources.outlines:
        return Check("outline", "板框", "skip", "没有轮廓层（X2 的 Profile，或 GKO、GM 机械层）")
    width, height = box[2] - box[0], box[3] - box[1]
    size = f"{mm(width):.2f} × {mm(height):.2f} mm"
    tried = []
    for layer in sources.outlines:
        gx0, gy0, gx1, gy1 = layer.bbox
        size_error = max(abs((gx1 - gx0) - width), abs((gy1 - gy0) - height))
        position_error = 0 if offset is None else max(abs(box[0] - offset[0] - gx0), abs(box[1] - offset[1] - gy0))
        details = {"file": layer.name, "pcbdoc_mm": [round(mm(width), 3), round(mm(height), 3)],
                   "gerber_mm": [round(mm(gx1 - gx0), 3), round(mm(gy1 - gy0), 3)]}
        if size_error <= OUTLINE_TOLERANCE and position_error <= OUTLINE_TOLERANCE:
            return Check("outline", "板框", "pass", f"{layer.name} 的外接矩形与 PcbDoc 板框同为 {size}", details)
        tried.append(f"{layer.name} {mm(gx1 - gx0):.2f} × {mm(gy1 - gy0):.2f} mm")
        if layer.file_function.startswith("Profile"):
            return Check("outline", "板框", "fail", f"PcbDoc 板框 {size}，{tried[-1]}", details)
    summary = f"没有找到与 PcbDoc 板框（{size}）一致的轮廓层；候选：{'、'.join(tried[:4])}"
    return Check("outline", "板框", "skip", summary, {"pcbdoc_mm": [round(mm(width), 3), round(mm(height), 3)]})


def same_offset(a: tuple[int, int] | None, b: tuple[int, int] | None) -> bool:
    """两个平移量在位置容差内相同。"""
    if a is None or b is None:
        return a is b
    return max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= POSITION_TOLERANCE


def precheck(board: Board, sources: Sources | None) -> PrecheckReport:
    """对一块板做源一致性预检。sources 为 None 表示没有制造文件，结论为 skip。"""
    if sources is None:
        check = Check("sources", "制造文件", "skip", "没有原厂 Gerber 或钻孔文件，无法预检")
        return PrecheckReport(board.path, "", None, None, [check])
    side_layers = [(side, layer) for side, layer in ((TOP_LAYER, sources.top), (BOTTOM_LAYER, sources.bottom)) if layer]
    # 同一套 Gerber 共用一个原点：顶层、底层的焊盘一起求平移量，板框也沿用它
    groups = [([(e.x, e.y) for e in _flash_targets(board, side)], [(f.x, f.y) for f in layer.flashes]) for side, layer in side_layers]
    gerber_offset = _best_offset(groups, [c for group in groups for c in _candidates(*group)])
    drills, drill_offset = _check_drills(board, sources, gerber_offset)
    pads = {side: _check_pads(board, layer, side, gerber_offset) for side, layer in ((TOP_LAYER, sources.top), (BOTTOM_LAYER, sources.bottom))}
    outline = _check_outline(board, sources, gerber_offset if gerber_offset is not None else drill_offset)
    warnings = list(sources.warnings)
    both_reliable = drills.status == "pass" and bool(side_layers) and all(pads[side].status == "pass" for side, _ in side_layers)
    if both_reliable and not same_offset(drill_offset, gerber_offset):
        warnings.append("钻孔文件与 Gerber 的坐标原点不同，各自按自己的平移量比对")
    copper, openings = _check_copper(board, sources, gerber_offset), _check_openings(board, sources, gerber_offset)
    checks = [drills, pads[TOP_LAYER], pads[BOTTOM_LAYER], copper, openings, outline]
    return PrecheckReport(board.path, sources.label, drill_offset, gerber_offset, checks, warnings)
