"""源一致性预检：确认原厂 Gerber、钻孔文件与 PcbDoc 是同一版本。

真值 B 要拿原厂制造文件和嘉立创EDA 的导出结果比对。如果制造文件生成之后 PcbDoc 又改过，
比出来的差异就不是转换造成的，所以先做预检。比这几样东西：

  钻孔  每个过孔、通孔焊盘的位置、孔径和是否金属化，与钻孔文件里的孔逐个配对；
  铜层  每个铜层的 Gerber 还原成图形，与 PcbDoc 的读取结果相减，含内层和负片内电层；
  开窗  阻焊层、锡膏层，同样逐层相减；
  丝印  线条和图形相减，文字的字体不同，不比；
  板框  板框的外接矩形，与轮廓层（X2 的 Profile，或 GKO、GM1 等机械层）比较。

制造文件的坐标原点通常和 PcbDoc 不同：先用投票法找出平移量（抽一部分焊盘和过孔，统计它们与 PcbDoc
各点的坐标差，票数最多的就是平移量），再比较。报告里的坐标都换算到制造文件的坐标系，
方便在 Gerber 查看器里对照。图形相减在 reference.py。
"""

from __future__ import annotations

import math
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .excellon import DrillFile, ExcellonError, is_excellon, parse_excellon
from .gerber import GerberError, GerberLayer, is_gerber, parse_gerber
from .ir import BOTTOM_LAYER, MULTI_LAYER, TOP_LAYER, Board, from_mm, mm
from .project import is_result

__all__ = ["Check", "PrecheckError", "PrecheckReport", "Sources", "align", "load_sources", "precheck"]

POSITION_TOLERANCE = from_mm(0.01)  # 与验收标准 T5 的孔位容差相同
DIAMETER_TOLERANCE = from_mm(0.005)  # 吸收钻孔文件里直径的舍入，例如 0.3 mm 写成 0.01181 英寸
OUTLINE_TOLERANCE = from_mm(0.02)
SAME_HOLES, SAME_AREA = 0.01, 0.005  # 对不上的孔不超过 1%、图形面积不超过 0.5%，算同一版本改了几处；超过就是别的版本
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
    gerbers: list[tuple[str, str]] = field(default_factory=list)  # 全部 Gerber 文件：(文件名, 内容)
    files: int = 0  # 读到的文件总数
    from_easyeda: bool = False  # 文件头写明是嘉立创EDA 导出的：那是转换以后的结果，不能当原厂文件用
    software: str = ""  # 文件头写明的输出软件和版本，例如 Altium Designer 24.4.1
    mirrored: bool = False  # 整套 Gerber 是左右镜像输出的，由 align() 认出来。钻孔文件不镜像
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


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0].lower()


def load_sources(path: str | Path, stem: str = "") -> Sources:
    """stem：板子的文件名（不含扩展名）。一个文件夹里放着几套输出时，用与它同名的那一套。"""
    path, stem = Path(path), stem.lower()
    if not path.exists():
        raise PrecheckError(f"找不到制造文件：{path}")
    sources = Sources(str(path))
    outlines: list[tuple[int, str, GerberLayer]] = []
    reported: list[bytes] = []
    for name, data in _iter_files(path):
        sources.files += 1
        if name.lower().endswith(".drr"):
            reported += _DRILL_REPORT.findall(data)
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
                sources.gerbers.append((name, text))
                role = _role(name, text)
                if role == "other":
                    continue
                layer = parse_gerber(text, name)
                sources.warnings += layer.warnings
                if role in ("top", "bottom") or role in MASK_LAYERS:
                    known = getattr(sources, role) if role in ("top", "bottom") else sources.masks.get(role)
                    if known is not None:
                        keep, drop = (layer, known) if _stem(name) == stem != _stem(known.name) else (known, layer)
                        what = {"top": "顶层铜皮", "bottom": "底层铜皮"}.get(role) or MASK_LAYERS[role]
                        sources.warnings.append(f"有两个{what}文件，用 {keep.name}，忽略 {drop.name}")
                        layer = keep
                    if role in MASK_LAYERS:
                        sources.masks[role] = layer
                    else:
                        setattr(sources, role, layer)
                elif layer.bbox is not None:
                    rank = 0 if layer.file_function.startswith("Profile") else 1 if name.upper().endswith(".GKO") else 2
                    outlines.append((rank, name, layer))
        except (ExcellonError, GerberError) as exc:
            raise PrecheckError(str(exc)) from exc
    sources.outlines = [layer for _, _, layer in sorted(outlines, key=lambda t: (t[0], _natural(t[1])))]
    ours = [d for d in sources.drills if stem and d.name.lower().startswith(stem)]
    if ours and len(ours) < len(sources.drills):
        sources.warnings.append(f"钻孔文件只用与板子同名的 {len(ours)} 个，忽略 {'、'.join(d.name for d in sources.drills if d not in ours)}")
        sources.drills = ours
    sources.drills = _without_duplicates(_last_output(sources.drills, reported, sources.warnings), sources.warnings)
    return sources


_DRILL_REPORT = re.compile(rb"(?m)^ASCII [^:\r\n]*File *: *([^\r\n]*[^\r\n ])")


def _last_output(drills: list[DrillFile], reported: list[bytes], warnings: list[str]) -> list[DrillFile]:
    """Altium 每次输出钻孔文件，都重写一份钻孔报告（.DRR），列出这一次写了哪几个文件。报告里没有的，是以前按别的设置输出、
    一直留在文件夹里的，同一批孔又有一份，坐标原点还可能不同（加测 X1）。报告列出的文件要全都在，才按它说的来。"""
    names = {d.name.lower() for d in drills}
    found = [next((n for code in ("utf-8", "gbk", "latin-1") if (n := raw.decode(code, "replace").lower()) in names), None) for raw in reported]
    old = [d for d in drills if d.hits and d.name.lower() not in found]
    if not old or not found or None in found:
        return drills
    warnings.append(f"{'、'.join(d.name for d in old)} 不在钻孔报告（.DRR）里，是以前输出留下的，忽略")
    return [d for d in drills if d not in old]


_DRILL_PAIR = re.compile(r"_(Top|Inner\d+)_to_(Inner\d+|Bottom)(?=\.|$)", re.IGNORECASE)  # 嘉立创EDA 盲埋孔的钻孔文件名
_ALTIUM_PAIR = re.compile(r"\.TX\d+$", re.IGNORECASE)  # Altium 的


def _same_hit(a, b) -> bool:
    """两份钻孔文件里的两个孔是不是同一个。单位和小数位可以不同，容许舍入的差别；槽孔的起点和终点可以对调。"""
    near = lambda p, q: max(abs(p[0] - q[0]), abs(p[1] - q[1])) <= POSITION_TOLERANCE
    if a.is_slot != b.is_slot or abs(a.diameter - b.diameter) > DIAMETER_TOLERANCE:
        return False
    start, end = ((a.x, a.y), (b.x, b.y)), (a.end or (a.x, a.y), b.end or (b.x, b.y))
    return near(*start) and near(*end) or near(start[0], end[1]) and near(end[0], start[1])


def _inside(drill: DrillFile, other: DrillFile) -> bool:
    """drill 里的孔是不是 other 里全都有。"""
    if not drill.hits or len(drill.hits) > len(other.hits):
        return False
    alike = lambda i, j: _same_hit(other.hits[i], drill.hits[j])
    pairs = _pair([h.center for h in other.hits], [h.center for h in drill.hits], (0, 0), POSITION_TOLERANCE, alike)
    return len(pairs) == len(drill.hits) and all(alike(i, j) for i, j in pairs)


def _without_duplicates(drills: list[DrillFile], warnings: list[str]) -> list[DrillFile]:
    """去掉内容完全包含在另一个文件里的钻孔文件。嘉立创EDA 除了总的 PTH 文件，还单独导出一份只有过孔的，孔是重复的；
    Altium 的输出文件夹里可能有两份，一份把镀铜和不镀铜的分开，一份没有分（加测 X1）。

    盲孔、埋孔一层叠一层地打时，不同层的钻孔文件里坐标可以完全相同，那不是重复。
    """
    pair = lambda name: (found := _DRILL_PAIR.search(name) or _ALTIUM_PAIR.search(name)) and found[0].lower()
    keep = []
    for k, drill in enumerate(drills):
        inside = [o for j, o in enumerate(drills) if j != k and pair(o.name) == pair(drill.name) and _inside(drill, o) and (j < k or not _inside(o, drill))]  # 两份完全相同时留前一份
        if inside:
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
    key: str  # drills / copper / openings / silk / outline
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
    artwork: object = None  # 原厂各层的图形，见 reference.FabArtwork
    close: bool = False  # 是同一块板子，但有对不上的地方，见 _nearly_same()
    mirrored: bool = False  # 见 Sources.mirrored

    @property
    def verdict(self) -> str:
        """pass 同一版本；close 同一块板子，但有几处不同；fail 别的版本；skip 没法比。"""
        statuses = {c.status for c in self.checks}
        if "fail" in statuses:
            return "close" if self.close else "fail"
        return "pass" if "pass" in statuses else "skip"

    @property
    def related(self) -> bool:
        """看样子是这块板子的文件：板框一样大，或者至少一半的孔对得上。"""
        checks = {c.key: c for c in self.checks}
        holes = checks["drills"].details if "drills" in checks else {}
        return "outline" in checks and checks["outline"].status == "pass" or 2 * holes.get("matched", 0) >= holes.get("expected", 0) > 0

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


@dataclass
class FabSet:
    """一套原厂制造文件，连同已经做好的预检，后面不用再算一遍。source 是预检时算好的 artwork.Source。"""

    path: Path
    sources: Sources
    report: PrecheckReport
    source: object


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
    slot_length: int = 0  # 槽孔、长方孔的全长；圆孔为 0。长方孔也是用铣刀走一条槽
    layers: tuple[int, ...] = ()  # 盲孔、埋孔经过的铜层，见 ir.Via.layers


def _pad_label(board: Board, pad) -> str:
    owner = board.components[pad.component].designator if pad.component is not None else "自由焊盘"
    return f"焊盘 {owner}.{pad.name}"


def _holes(board: Board) -> list[_Item]:
    items = [_Item(v.x, v.y, f"过孔 #{v.index + 1}", v.hole, True, layers=v.layers) for v in board.vias if v.hole > 0]
    items += [
        _Item(p.x, p.y, _pad_label(board, p), p.hole, p.plated, p.slot_length if p.slot else 0)
        for p in board.pads
        if p.hole > 0
    ]
    return items


def _flash_targets(board: Board, side: int) -> list[tuple[int, int]]:
    """这一面上焊盘和过孔的中心，用来求坐标的平移量。"""
    return [p.centre(side) for p in board.pads if p.layer in (side, MULTI_LAYER)] + [
        (v.x, v.y) for v in board.vias if v.passes(side)
    ]


def merge_repeated(points: list[tuple]) -> tuple[list[int], int]:
    """同一位置、同样大小的孔只留一个：板上有两个焊盘叠在一起时，Altium 只钻一次。返回 (留下的序号, 去掉几个)。

    points：[(x, y, 直径, 槽长, 种类)]，种类不同的不算重复：是否金属化、钻的是哪几层。
    """
    seen, keep = {}, []
    for k, (x, y, diameter, length, kind) in enumerate(points):
        cell = round(x / POSITION_TOLERANCE), round(y / POSITION_TOLERANCE)
        near = [j for i in (-1, 0, 1) for n in (-1, 0, 1) for j in seen.get((cell[0] + i, cell[1] + n), ())]
        if any(math.dist(points[j][:2], (x, y)) <= POSITION_TOLERANCE / 10 and abs(points[j][2] - diameter) <= DIAMETER_TOLERANCE
               and abs(points[j][3] - length) <= DIAMETER_TOLERANCE and points[j][4] == kind for j in near):
            continue
        seen.setdefault(cell, []).append(k)
        keep.append(k)
    return keep, len(points) - len(keep)


def drill_layers(board: Board, sources: Sources, offset: tuple[int, int]) -> list[tuple[int, ...]]:
    """每个钻孔文件钻的是哪几层，与 sources.drills 一一对应；通孔的为空，见 ir.Via.layers。

    盲孔、埋孔每一对层单独一个钻孔文件。嘉立创EDA 导出的，文件名里写着起止层（Drill_PTH_Top_to_Inner1.DRL）；
    别家的看里面的孔与哪一种过孔对上得最多，一样多时取个数最接近的。一层叠一层打的孔，几个文件里的坐标可以完全相同，
    所以每一对层只认领一个文件。
    """
    out: list = [()] * len(sources.drills)
    if not any(v.layers for v in board.vias):
        return out
    ids, holes = [l.id for l in board.layers], defaultdict(list)
    for item in _holes(board):
        holes[item.layers].append((item.x, item.y))
    place = lambda name: {"top": 0, "bottom": len(ids) - 1}[name] if name in ("top", "bottom") else int(name.removeprefix("inner"))
    fits = []
    for n, drill in enumerate(sources.drills):
        if named := _DRILL_PAIR.search(drill.name):
            first, last = sorted(place(name.lower()) for name in named.groups())
            out[n] = () if last - first >= len(ids) - 1 else tuple(ids[first:last + 1])
        elif not sources.from_easyeda:
            points = [h.center for h in drill.hits]
            fits += [(-len(_pair(at, points, offset, POSITION_TOLERANCE)), abs(len(at) - len(points)), n, layers) for layers, at in holes.items()]
    settled, taken = set(), set()
    for _, _, n, layers in sorted(fits):
        if n not in settled and layers not in taken:
            out[n] = layers
            settled.add(n)
            taken |= {layers} if layers else set()  # 通孔可以分成金属化、非金属化几个文件
    return out


def _drill_offset(board: Board, sources: Sources, hint: tuple[int, int] | None) -> tuple[int, int] | None:
    """hint 是 Gerber 的平移量：钻孔文件通常与 Gerber 同一个原点，配上的孔数相同时优先用它。"""
    group = ([(e.x, e.y) for e in _holes(board)], [h.center for d in sources.drills for h in d.hits])
    return _best_offset([group], ([hint] if hint else []) + _candidates(*group))


def _check_drills(board: Board, sources: Sources, hint: tuple[int, int] | None) -> tuple[Check, tuple[int, int] | None]:
    if not sources.drills:
        return Check("drills", "钻孔", "skip", "没有钻孔文件"), None
    expected = _holes(board)
    count = sum(len(d.hits) for d in sources.drills)
    if not expected and not count:
        return Check("drills", "钻孔", "pass", "PcbDoc 和钻孔文件都没有孔"), None
    offset = _drill_offset(board, sources, hint)
    if offset is None:
        return Check("drills", "钻孔", "fail", f"PcbDoc 有 {len(expected)} 个孔，钻孔文件有 {count} 个"), None
    given = drill_layers(board, sources, offset)
    unseen = sum(1 for e in expected if e.layers and e.layers not in given)
    expected = [e for e in expected if not e.layers or e.layers in given]
    kept, repeated = merge_repeated([(e.x, e.y, e.diameter, e.slot_length, (e.plated, e.layers)) for e in expected])
    expected = [expected[k] for k in kept]
    found = [(h, layers) for d, layers in zip(sources.drills, given) for h in d.hits]
    found = [found[k] for k in merge_repeated([(*h.center, h.diameter, _hit_slot_length(h), (h.plated, layers)) for h, layers in found])[0]]
    hits = [h for h, _ in found]
    # 坐标、直径写的位数少时，按最后一位的一半放宽
    position = max(POSITION_TOLERANCE, *(round(0.6 * d.step) for d in sources.drills))
    diameter = max(DIAMETER_TOLERANCE, *(round(0.6 * d.tool_step) for d in sources.drills))
    pairs = []
    for layers in sorted({e.layers for e in expected}):  # 盲孔、埋孔只与同样几层的配
        a, b = [i for i, e in enumerate(expected) if e.layers == layers], [j for j, (_, k) in enumerate(found) if k == layers]
        pairs += [(a[i], b[j]) for i, j in _pair([(expected[i].x, expected[i].y) for i in a], [hits[j].center for j in b], offset, position,
                                                 prefer=lambda i, j: abs(expected[a[i]].diameter - hits[b[j]].diameter) <= diameter)]
    dx, dy = offset
    paired_e = {i for i, _ in pairs}
    paired_h = {j for _, j in pairs}
    diameter_bad = [(i, j) for i, j in pairs if abs(expected[i].diameter - hits[j].diameter) > diameter]
    plating_bad = [(i, j) for i, j in pairs if hits[j].plated is not None and hits[j].plated != expected[i].plated]
    slot_bad = [(i, j) for i, j in pairs if not _slot_matches(expected[i], hits[j], position)]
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
        "repeated": repeated,
        "diameter_mismatch": len(diameter_bad),
        "plating_mismatch": len(plating_bad),
        "slot_mismatch": len(slot_bad),
        "max_position_error_mm": round(mm(error), 5),
        "slots": sum(1 for h in hits if h.is_slot),
        "not_compared": unseen,
    }
    twice = f"；PcbDoc 里另有 {repeated} 个孔与别的孔完全重合，只钻一次" if repeated else ""
    twice += f"；另有 {unseen} 个盲孔、埋孔，原厂文件里没有它们的钻孔文件，没有比" if unseen else ""
    if not (missing or extra or diameter_bad or plating_bad or slot_bad):
        slots = details["slots"]
        same = f"孔径、PTH/NPTH 和 {slots} 个槽孔的槽长都一致" if slots else "孔径和 PTH/NPTH 都一致"
        summary = f"{len(hits)} 个孔全部对上（位置最大偏差 {mm(error):.4f} mm），{same}{twice}"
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
    return Check("drills", "钻孔", "fail", "；".join(parts) + twice, details, examples), offset


def _hit_slot_length(hit) -> int:
    """钻孔文件里槽孔的全长：铣刀走过的长度加一个刀具直径；圆孔为 0。"""
    if not hit.is_slot:
        return 0
    return round(math.hypot(hit.end[0] - hit.x, hit.end[1] - hit.y)) + hit.diameter


def _slot_matches(item: _Item, hit, tolerance: int) -> bool:
    length = _hit_slot_length(hit)
    if bool(item.slot_length) != bool(length):
        return False
    return abs(item.slot_length - length) <= tolerance


def _slot_text(length: int) -> str:
    return f"长 {mm(length):.3f} mm 的槽孔" if length else "圆孔"


def _check_artwork(art, source, offset: tuple[int, int], key: str, title: str, kinds: tuple[str, ...], expected: list[int], mirrored: bool = False) -> Check:
    """逐层相减的结果。expected：板子上有图形的层，原厂文件里没有的要说明。"""
    layers = [layer for layer in art.layers.values() if layer.info.kind in kinds]
    absent = [layer.title for layer in expected if layer.altium not in art.layers and not source.artwork(layer.altium).is_empty]
    if key == "copper" and art.copper_layers > len(source.board.layers):
        return Check(key, title, "fail", f"原厂文件有 {art.copper_layers} 层铜，PcbDoc 有 {len(source.board.layers)} 层", {"layers": art.copper_layers})
    if not layers:
        return Check(key, title, "skip", f"没有{title}的 Gerber")
    found = sorted(art.differences(*kinds), key=lambda t: -t[1].area)
    rings, tolerance = sum(layer.rings for layer in layers), (layers[0].info.tolerance + art.slack) * 1000
    trifles, chords, drilled, letters = (sum(len(getattr(layer, k)) for layer in layers) for k in ("trifles", "chords", "drilled", "letters"))
    details = {"layers": len(layers), "differences": len(found), "area_mm2": round(sum(d.area for _, d in found), 4), "trifles": trifles, "chords": chords, "drilled": drilled, "letters": letters, "rings": rings, "absent": absent}
    notes = []
    if chords:
        notes.append(f"原厂文件把圆弧画成了折线，有 {chords} 处因此超出容差，不算")
    if trifles:
        notes.append(f"另有 {trifles} 处每处不到 0.001 mm²，小到不影响制造，不算")
    if drilled:
        notes.append(f"有 {drilled} 处整个在孔里，会被钻掉，不算")
    if letters:
        notes.append(f"有 {letters} 处只是字的笔画差一点，不到字高的 3%，不算")
    if rings:
        notes.append(f"中间层上 {rings} 个没有连接的焊环，原厂文件没有输出，不影响连接")
    if art.overlays:
        notes.append(f"原厂文件的每一层都叠加了 {'、'.join(art.overlays)} 的图形，已去掉")
    if art.slack:
        notes.append(f"原厂文件的坐标只精确到 {art.slack:.3f} mm，容差相应放宽")
    if absent:
        notes.append(f"原厂文件里没有{'、'.join(absent)}，没有比")
    tail = "；" + "；".join(notes) if notes else ""
    if not found:
        return Check(key, title, "pass", f"{len(layers)} 层与 PcbDoc 的读取结果相减，没有超出 {tolerance:.0f} µm 的差别{tail}", details)
    dx, dy = mm(offset[0]), mm(offset[1])
    examples = []
    for layer, d in found[:MAX_EXAMPLES]:
        at, near = d.shape.representative_point(), source.locate(layer.info.altium, d.shape, 2)
        where = f"，在{'、'.join(p.label for p in near)}" if near else ""
        examples.append(f"{layer.info.title} ({dx - at.x if mirrored else at.x - dx:.3f}, {at.y - dy:.3f})：{'原厂文件多出' if d.side == 'missing' else '原厂文件少了'} {d.area:.4f} mm²{where}")
    return Check(key, title, "fail", f"{len(layers)} 层与 PcbDoc 的读取结果相减，超出 {tolerance:.0f} µm 的有 {len(found)} 处，共 {details['area_mm2']:.3f} mm²{tail}", details, examples)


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
        gx0, gy0, gx1, gy1 = layer.bbox if not sources.mirrored else (-layer.bbox[2], layer.bbox[1], -layer.bbox[0], layer.bbox[3])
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


def align(board: Board, sources: Sources) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    """制造文件坐标加上多少就是 PcbDoc 的坐标：(Gerber 的平移量, 钻孔文件的平移量)。

    整套 Gerber 左右镜像输出的（盲测 D12），记在 sources.mirrored 里，平移量是翻回来以后的。只有底层几张镜像的还不认得。
    """
    def attempt(sign: int):
        # 同一套 Gerber 共用一个原点：顶层、底层的焊盘一起求平移量，板框也沿用它
        groups = [(_flash_targets(board, side), [(sign * f.x, f.y) for f in layer.flashes]) for side, layer in ((TOP_LAYER, sources.top), (BOTTOM_LAYER, sources.bottom)) if layer]
        offset = _best_offset(groups, [c for group in groups for c in _candidates(*group)])
        matched = sum(len(_pair(*group, offset, POSITION_TOLERANCE)) for group in groups) if offset is not None else 0
        return offset, matched, sum(min(len(a), len(b)) for a, b in groups)

    gerber, matched, possible = attempt(1)
    if 2 * matched < possible and not sources.from_easyeda:  # 转换以后的结果是反的就是反的，不能替它翻回来
        flipped, more, _ = attempt(-1)
        if more > 2 * matched and 2 * more > possible:
            gerber, sources.mirrored = flipped, True
    return gerber, _drill_offset(board, sources, None if sources.mirrored else gerber) if sources.drills else None


def precheck(board: Board, sources: Sources | None, source=None) -> PrecheckReport:
    """对一块板做源一致性预检。sources 为 None 表示没有制造文件，结论为 skip。source：已有的 artwork.Source，省得再算一遍。"""
    if sources is None:
        check = Check("sources", "制造文件", "skip", "没有原厂 Gerber 或钻孔文件，无法预检")
        return PrecheckReport(board.path, "", None, None, [check])
    from .artwork import Source, layer_list
    from .reference import read_fab

    gerber_offset = align(board, sources)[0]
    drills, drill_offset = _check_drills(board, sources, None if sources.mirrored else gerber_offset)
    outline = _check_outline(board, sources, gerber_offset if gerber_offset is not None else drill_offset)
    warnings, art, parts = list(sources.warnings), None, []
    if gerber_offset is None:
        parts = [Check(key, title, "skip", "没有求出 Gerber 的坐标平移量") for key, title in (("copper", "铜层"), ("openings", "开窗"), ("silk", "丝印"))]
    else:
        source = source or Source(board)
        art = read_fab(board, sources, gerber_offset, source)
        infos = layer_list(board)
        for key, title, kinds in (("copper", "铜层", ("copper", "plane")), ("openings", "开窗", ("solder", "paste")), ("silk", "丝印", ("silk",))):
            parts.append(_check_artwork(art, source, gerber_offset, key, title, kinds, [i for i in infos if i.kind in kinds], sources.mirrored))
        if sources.mirrored:
            warnings.append("整套 Gerber 是左右镜像输出的（Altium 的 Mirror 选项），已经翻回来再比")
        elif drills.status == "pass" and parts[0].status == "pass" and not same_offset(drill_offset, gerber_offset):
            warnings.append("钻孔文件与 Gerber 的坐标原点不同，各自按自己的平移量比对")
    report = PrecheckReport(board.path, sources.label, drill_offset, gerber_offset, [drills, *parts, outline], warnings, art, mirrored=sources.mirrored)
    report.close = _nearly_same(drills, art, outline, len(board.layers))
    return report


def _nearly_same(drills: Check, art, outline: Check, copper_layers: int) -> bool:
    """是同一块板子，只有局部不同：孔和铜层对得上，或者只有零星几处不同。

    开窗、丝印不同不说明是别的版本，不管有多少处都要列出来请人看：可能是后来改了过孔盖油（盲测 22 号），也可能是我们没有读对。
    当成别的版本丢开原厂文件，反而会拿我们自己的读取结果作参照，给出“通过”。
    """
    copper = [layer for layer in art.layers.values() if layer.info.kind in ("copper", "plane")] if art else []
    if not copper or outline.status == "fail" or art.copper_layers > copper_layers:
        return False
    wrong = sum(drills.details.get(k, 0) for k in ("missing", "extra", "diameter_mismatch", "plating_mismatch", "slot_mismatch"))
    return (wrong <= SAME_HOLES * max(1, drills.details.get("expected", 0))
            and sum(d.area for _, d in art.differences("copper", "plane")) <= SAME_AREA * sum(layer.shape.area for layer in copper))
