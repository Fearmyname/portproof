"""等价证书的三种样子：JSON 给程序和 Agent 读，HTML 给人看（单个文件，不联网），文字摘要给命令行。"""

from __future__ import annotations

import json
import re
from html import escape
from pathlib import Path

import numpy as np
import shapely

from .artwork import outline_shape, overlap
from .notes import ASSUMED, CHANGED, EFFECTS, LOST, PENDING
from .precheck import PrecheckError
from .project import project_digest
from .shapes import polygons_in
from .verify import VERDICTS, Certificate

STATUS = {"pass": "通过", "fail": "没通过", "skip": "没有做", "warn": "要确认"}
CAUSES = {
    "conversion": "PcbDoc 里不是这样，是转换或客户端造成的",
    "moved": "器件挪了位置造成的",
    "source": "与 PcbDoc 的读取结果一致，但与原厂文件不同：可能是读取有误，也可能是原厂文件与 PcbDoc 本身不同",
}
SIDES = {"missing": "少了", "extra": "多了"}
NOT_COVERED = [
    "丝印文字的字形：两边字体不同，只核对了文字内容和图形",
    "设计规则：迁移了嘉立创EDA 能表示的，没有逐条核对客户端 DRC 报的间距、线宽违规与 Altium 是否相同",
    "机械层、装配层和三维模型",
    "设计本身对不对：证书只说明转换前后一样",
]
NOT_COVERED_ELSEWHERE = {"设计规则": "设计规则：没有核对"}  # 工程不是迁证转换的，换成这样说
MAX_CROPS = 24  # HTML 里最多画这么多处差异的局部图，全部差异都在 JSON 里
MAX_HOLES = 20_000  # 一层上的小孔多到这个数，图上就不画看不见的
ISSUES = "https://github.com/Fearmyname/portproof/issues"
DOWNLOAD = "https://lceda.cn/page/download"
RELEASES = "https://github.com/Fearmyname/portproof/releases/latest"
TESTED = (4, 1, 148)  # 完整核对过的最新一版客户端。出了更新的，先拿 C1–C4 跑一遍，再改这里


def schema() -> dict:
    return json.loads((Path(__file__).parent / "schema" / "certificate-1.json").read_text(encoding="utf-8"))


# ---- 文字摘要 ----


def one_line(text: str, limit: int = 300) -> str:
    """板子里的名字写进摘要之前：去掉换行、控制字符和改变显示方向的字符，过长的截断。"""
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]+", " ", str(text))
    return text if len(text) <= limit else text[: limit - 1] + "…"


OUTDATED = "工程在出证书以后被改动过。下面的结论说的是改动之前的工程，要知道现在的情况，请重新核对。"


def by_portproof(data: dict) -> bool:
    """工程是不是迁证转换的。别的工具转换的没有转换记录，有没有改动过也就不知道。早期的证书没有这一项，那时只核对自己转换的。"""
    return data["project"].get("changed", False) is not None


def not_covered(data: dict) -> list[str]:
    lines, found = list(NOT_COVERED), data.get("schematic")  # 0.1 的证书没有原理图这一项，那时只迁移 PCB
    if not by_portproof(data):
        lines = [next((other for start, other in NOT_COVERED_ELSEWHERE.items() if line.startswith(start)), line) for line in lines]
    if found and found["files"]:
        drawn = "原理图的样子：逐个核对了器件、参数、引脚和网络，图形、文字摆在哪里没有逐个比"
    else:
        drawn = f"原理图{one_line(found['trouble'])}" if found else "原理图：没有迁移" if by_portproof(data) else "原理图：没有核对"
    looked_up = ["料号：只比了值、型号、封装、精度和耐压，功率、温度系数、库存这些没有看"] if (c := _parts_check(data)) and c["status"] != "skip" else []
    return [*lines[:-1], drawn, *looked_up, lines[-1]]


def _parts_check(data: dict) -> dict | None:
    """料号那一项。图上没有立创商城编号的没有。"""
    return next((c for c in data["checks"] if c["key"] == "parts"), None)


def different_pins(data: dict) -> list[str]:
    """从原理图上读出来的接法与 PcbDoc 不同的引脚，写成 位号.引脚号。"""
    return ((data.get("schematic") or {}).get("board") or {}).get("different") or []


def part_numbers(data: dict) -> list[str]:
    """对不上、或者要确认的立创商城编号，每个编号一条。"""
    found = _parts_check(data)
    return [one_line(e, 200) for e in found["examples"]] if found else []


def _about_parts(data: dict) -> list[str]:
    """料号要用户做什么。"""
    counts, lines = (_parts_check(data) or {}).get("details", {}), []
    if wrong := counts.get("wrong"):
        kept = counts["wrong_in_bom"]
        what = "没有写进 BOM，贴片下单之前要补上对的" if not kept else f"{'其中 ' + str(kept) + ' 个' if kept < wrong else ''}还写在工程里，贴片下单之前要改掉"
        lines.append(f"有 {wrong} 个器件的立创商城编号对不上，{what}。是哪些、为什么，证书的“料号”那一项里都列着。在嘉立创EDA 里把对的填进器件的“供应商编号”，再核对一次，新填的也会查。")
    if doubt := counts.get("doubt"):
        lines.append(f"有 {doubt} 个器件的立创商城编号和图上写的型号或规格不同，可能是有意用的替代料，下单之前看一眼。")
    found = data.get("schematic") or {}
    if filling := found.get("filling"):
        count = lambda groups: sum(len(g["components"]) for g in groups)
        if filling["trouble"]:
            lines.append(f"料号没有补完：{one_line(filling['trouble'])}。原因解决以后，再迁移一次。")
        if filling["filled"]:
            lines.append(f"补上的 {count(filling['filled'])} 个立创商城编号，下单之前过一遍：没有查库存和价格，图上没有写全的规格是照常用的选的。每一个的依据，都列在网页证书的“补上的料号”里。")
        if filling["left"] and not filling["trouble"]:
            lines.append(f"还有 {count(filling['left'])} 个器件没有补上编号，原因和候选也列在那里。挑好以后，在嘉立创EDA 里填进器件的“供应商编号”，再核对一次；也可以重新迁移一次，把挑好的一起写进去。")
    elif missing := found.get("unnumbered"):
        lines.append(f"有 {missing} 个要买的器件没有立创商城编号。想让迁证去找，重新迁移一次：命令行里加 --fill-parts，Windows 免安装包里把板子拖到 portproof-补料号.cmd 上。会把型号、值和尺寸发到嘉立创的元件库去搜。")
    return lines


def schematic_line(data: dict) -> str | None:
    """这一次迁移了哪些原理图。没有这一项的返回 None。"""
    found = data.get("schematic")
    if not found:
        return None
    if not found["files"]:
        return one_line(found["trouble"])
    names = "、".join(one_line(f["file"], 60) for f in found["files"][:4]) + (f" 等 {len(found['files'])} 个文件" if len(found["files"]) > 4 else "")
    return f"{found['pages']} 页，{names}" + (f"（{one_line(found['project'], 60)}）" if found["project"] else "")


def causes_of(data: dict) -> dict[str, str]:
    """差异的原因怎么说。工程改动过时，分不清是改的还是转换错的。"""
    return CAUSES | ({"conversion": "PcbDoc 里不是这样，是改动过的地方，或者转换造成的"} if data["project"].get("changed") else {})


def advice(data: dict) -> list[str]:
    """接下来该做什么。命令行里给人看，AI 助手也照这个转告用户。"""
    return _advice(data) + _about_client(data) + (_about_parts(data) if data["verdict"] != "INCOMPLETE" else [])


def _about_client(data: dict) -> list[str]:
    """客户端比我们测过的新，又没有核对成功的，原因可能只是新版客户端变了：4.1.148 查格式变严时，板子没有错的也都没通过。"""
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", data["client"]["version"] or "")
    if data["verdict"] not in ("FAIL", "INCOMPLETE") or not found or tuple(map(int, found.groups())) <= TESTED:
        return []
    return [f"你的嘉立创EDA 是 {found[0]}，比这一版迁证测过的 {'.'.join(map(str, TESTED))} 新，问题可能出在这里。先到 {RELEASES} 看看有没有新版迁证，更新以后再核对一次。"]


def _advice(data: dict) -> list[str]:
    lacking = "、".join(data["reference"].get("absent") or [])  # 0.3.1 及以前的证书没有这一项
    verdict, recheck = data["verdict"], f"手上有带{lacking}的原厂文件时，拿来再核对一次" if lacking else "手上有这块板的 Gerber 和钻孔文件时，拿来再核对一次"
    if verdict == "PASS":
        pending = any(n["effect"] == PENDING for n in data["exceptions"])
        lines = ["可以在嘉立创EDA 里接着用这份工程。" + "要接着改板，先看一遍“继续改板之前要知道”的那几条。" * pending]
        if data["reference"]["kind"] != "fab":
            lines.append(f"没有能对照的原厂制造文件，结论的依据是 PcbDoc 的读取结果，读错了是看不出来的。{recheck}，更稳妥。")
        return lines
    doubtful = any(n["effect"] in (LOST, ASSUMED) for n in data["exceptions"])
    unsure = doubtful and bool(data["reference"]["kind"] != "fab" or lacking)
    confirm = "请逐个确认没有迁移或按推测处理的对象，确认之前不要拿去制板。列出了名称和坐标的，在嘉立创EDA 里找到它，与 Altium 里的原设计对照。"
    if verdict == "REVIEW" and gaps_of(data)[0]:
        return ["请对照原设计，看一遍原厂文件与从 PcbDoc 读出来的不同的那几处。工程里写的是读出来的样子：要是导出 Gerber 以后确实改过板子，就可以接着用。"
                "没有改过，说明手上的 PcbDoc 不是出 Gerber 的那一版，或者是本工具没有读对，确认之前不要拿去制板。"] + [confirm] * unsure
    if verdict == "REVIEW" and unmatched(data):
        return ["先确认手上的 Gerber 和 PcbDoc 是不是同一个版本，确认之前不要拿去制板。", "是别的版本：找到同一版本的 Gerber 和钻孔文件，再核对一次。",
                f"是同一个版本：说明本工具没有读对，不要用这份工程，请到 {ISSUES} 反馈。"] + [confirm] * doubtful
    if verdict == "REVIEW" and (pins := different_pins(data)):
        return [f"请对照原设计，看一遍原理图上的接法和 PCB 不同的那 {len(pins)} 个引脚，“原理图与 PCB”那一项里列着。原设计的原理图和 PCB 本来就没有同步，就可以接着用；"
                f"不是这样，说明本工具没有读对，请到 {ISSUES} 反馈。"] + [confirm, f"{recheck}，更稳妥。"] * unsure
    if verdict == "REVIEW":
        return [confirm, f"{recheck}，就能得出明确的结论。"]
    if verdict == "INCOMPLETE":
        return ["工程已经转换好，但没有核对过，不能当作没问题。",
                f"先解决上面说的原因，再运行一次。电脑上没有嘉立创EDA 专业版的，到 {DOWNLOAD} 下载 4.1.70 及以上版本。"]
    causes = {d["cause"] for d in data["differences"]}
    lines = ["先不要拿这份工程去制板。每处差异的局部图在 certificate.html 里。"]
    if data["project"].get("changed"):
        return lines + ["工程在转换以后被改动过，你改的地方也会列为差异。逐处看一遍：除了你改的，其余都不该有。",
                        f"有不是你改的差异，请到 {ISSUES} 反馈。"]
    if "source" in causes:
        lines.append("与 PcbDoc 一致、但与原厂文件不同的，先确认手上的 Gerber 和 PcbDoc 是不是同一次输出。")
    if not by_portproof(data):
        return lines + ["没有找到迁证的转换记录，这份工程应该是别的工具转换的，差异出在那个工具上。可以照着清单在嘉立创EDA 里改好，再核对一次；也可以用 portproof migrate 重新转换一份。"]
    if "conversion" in causes or any(c["status"] == "fail" and c["key"] not in ("copper", "openings", "silk") for c in data["checks"]):
        lines.append(f"“转换或客户端造成的”差异是本工具的问题，请到 {ISSUES} 反馈。附上 certificate.json 更容易查清（里面有位号和网络名，没有整板设计）。")
    return lines


def to_text(data: dict, project: str | None = None, page: str | None = None, outdated: bool = False) -> str:
    """由证书的 JSON 得出的摘要，命令行显示，AI 助手也读它。project、page 是工程和网页证书的位置。

    板上的自由文字（丝印、器件描述）不写进来，只说有几处不同：它们会进入 AI 助手的上下文，不能让板子里的一句话被当成指令。
    """
    reference = data["reference"]
    lines = ([f"注意：{OUTDATED}", ""] if outdated else []) + [f"结论：{VERDICTS[data['verdict']]}（{data['verdict']}）", one_line(data["conclusion"]), "",
             f"源文件：{one_line(data['source']['file'])}（{one_line(data['source']['format'])}）", f"工程：{project or one_line(data['project']['name'])}"]
    lines += [f"原理图：{drawn}"] if (drawn := schematic_line(data)) else []
    causes = causes_of(data)
    lines += ([f"证书：{page}"] if page else []) + [f"参照：{one_line(reference['note'])}", f"客户端：{data['client']['version'] or '没有用到'}", "", "核对项目："]
    for c in data["checks"]:
        lines.append(f"  [{STATUS[c['status']]}] {c['title']}：{one_line(c['summary'], 500)}")
        lines += ["      · 原文见证书"] if c["key"] == "texts" and c["examples"] else [f"      · {one_line(e, 200)}" for e in c["examples"][:5]]
        lines += [f"      · 其余 {len(c['examples']) - 5} 条见证书"] if c["key"] == "parts" and len(c["examples"]) > 5 else []
    if data["differences"]:
        lines += ["", f"差异 {len(data['differences'])} 处（坐标与 Altium、嘉立创EDA 界面上显示的相同，单位 mm）："]
        listed = largest(data)
        for d in listed:
            lines.append(f"  {one_line(d['title'], 60)}：({d['at_mm'][0]}, {d['at_mm'][1]}) {SIDES[d['side']]} {d['area_mm2']} mm²" + (f"，在{sources_text(d)}" if d["source"] else "") + f"。{causes[d['cause']]}")
        if len(data["differences"]) > len(listed):
            lines.append(f"  其余 {len(data['differences']) - len(listed)} 处见 certificate.json" + ("，也都是器件挪了位置造成的" if _moved_only(data, listed) else ""))
    count, places = gaps_of(data)
    if count:
        lines += ["", f"原厂文件与从 PcbDoc 读出来的不同的 {count} 处，工程跟的是读出来的（坐标同上，单位 mm）："] + [f"  {line}" for line in places[:10]] + ([f"  其余 {count - 10} 处见 certificate.json"] if count > 10 else [])
    if apart := unmatched(data):
        lines += ["", "原厂文件与从 PcbDoc 读出来的对不上的（坐标是制造文件里的，单位 mm）："]
        for c in apart:
            lines += [f"  {c['title']}：{one_line(c['summary'], 500)}"] + [f"      · {one_line(e, 160)}" for e in c["examples"][:3]]
    for effect, title in ((LOST, EFFECTS[LOST]), (ASSUMED, EFFECTS[ASSUMED]), (PENDING, EFFECTS[PENDING])):
        items = [n for n in data["exceptions"] if n["effect"] == effect]
        if items:
            lines += ["", f"{title}："]
            for n in items:
                lines += [f"  {one_line(n['note'])}：{n['count']}"] + ([f"      {'、'.join(where(n))}{more(n)}"] if n.get("objects") else [])
    lines += ["", "接下来："] + [f"  {line}" for line in advice(data)]
    return "\n".join(lines)


def read(path: Path) -> tuple[dict, Path, bool]:
    """读证书。path 可以是 certificate.json、certificate.html、它们所在的文件夹，也可以是工程文件夹或里面的 .eprj3 文件。

    返回 (证书内容, 证书所在的文件夹, 工程在出证书以后有没有改动过)。
    """
    path = path.parent if path.suffix.lower() == ".eprj3" and path.is_file() else path
    options = [path / "certificate.json", path.parent / "certificate.json"] if path.is_dir() else [path.with_suffix(".json") if path.suffix.lower() == ".html" else path]
    source = next((p for p in options if p.is_file()), options[0])
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
        if not data["schema"].startswith("portproof/certificate/"):
            raise ValueError(data["schema"])
        to_text(data)  # 字段齐全才算数
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PrecheckError(f"{source} 不是 PortProof 的证书") from exc
    project = source.parent / data["project"]["name"]
    return data, source.parent, project.is_dir() and project_digest(project) != data["project"]["digest"]


def unmatched(data: dict) -> list[dict]:
    """有原厂制造文件，却对不上、没有拿来作参照时，预检没有通过的那几项。"""
    reference = data["reference"]
    return [] if reference["kind"] == "fab" else [c for c in reference.get("precheck") or [] if c["status"] == "fail"]


def gaps_of(data: dict) -> tuple[int, list[str]]:
    """原厂文件与从 PcbDoc 读出来的不同的地方：(一共几处, 逐处的说明)。早期的证书没有这一项。"""
    gaps = data["reference"].get("gaps") or {"count": 0, "places": []}
    lines = []
    for g in gaps["places"]:
        if g["at_mm"] is None:
            lines.append(one_line(g["title"], 160))
        else:
            lines.append(f"{one_line(g['title'], 60)}：({g['at_mm'][0]}, {g['at_mm'][1]}) 只有{'原厂文件' if g['side'] == 'fab' else ' PcbDoc '}里有的图形 {g['area_mm2']} mm²" + (f"，在{one_line(g['near'], 80)}" if g["near"] else ""))
    return gaps["count"], lines


MAX_LISTED = 20  # 摘要里最多列这么多处差异


def largest(data: dict) -> list[dict]:
    """摘要里列出的差异，从大到小。器件挪了位置造成的，结论里已经说了是谁，只举几处；其余的才要逐处看。"""
    ordered = sorted(data["differences"], key=lambda d: -d["area_mm2"])
    others, moved = ([d for d in ordered if (d["cause"] == "moved") == wanted] for wanted in (False, True))
    return others[:MAX_LISTED] + moved[:4]


def _moved_only(data: dict, listed: list[dict]) -> bool:
    return all(d["cause"] == "moved" for d in data["differences"] if d not in listed)


def where(note: dict, limit: int = MAX_LISTED) -> list[str]:
    """一条说明讲的是哪些图元，带坐标，用户照着能找到。"""
    return [one_line(o["label"], 60) + (f" ({o['at_mm'][0]}, {o['at_mm'][1]})" if o["at_mm"] else "") for o in note.get("objects", [])[:limit]]


def more(note: dict, limit: int = MAX_LISTED) -> str:
    return " 等，其余见证书" if len(note.get("objects", [])) > limit else ""


def sources_text(d: dict) -> str:
    return "、".join(one_line(s["label"], 60) + (f"（{one_line(s['net'], 60)}）" if s["net"] else "") for s in d["source"][:4]) + ("等" if len(d["source"]) > 4 else "")


# ---- 图 ----


def _dotted(shape) -> bool:
    """小孔多到画不清楚，例如网格状的铺铜。"""
    return shapely.get_num_interior_rings(polygons_in(shape)).sum() > MAX_HOLES


class _Canvas:
    """板上的一块区域画成 SVG。坐标取整数，省地方：整层图 1 mm 为 100，局部放大图为 1000。"""

    def __init__(self, bounds: tuple[float, float, float, float], margin: float, detail: float, scale: int = 100) -> None:
        x0, y0, x1, y1 = bounds
        self.x0, self.y1, self.scale = x0 - margin, y1 + margin, scale
        self.width, self.height = max(1, round((x1 - x0 + 2 * margin) * scale)), max(1, round((y1 - y0 + 2 * margin) * scale))
        self.detail = detail  # 画图时允许的偏差，mm

    def xy(self, x: float, y: float) -> tuple[int, int]:
        return round((x - self.x0) * self.scale), round((self.y1 - y) * self.scale)

    def path(self, shape, css: str) -> str:
        if shape.is_empty:
            return ""
        parts = polygons_in(shape)
        if _dotted(parts):
            parts = polygons_in(self._without_dots(parts))
        if self.detail:  # 一块一块地简化：整个拿去，块多时会算不完
            parts = polygons_in(shapely.simplify(parts, self.detail, preserve_topology=False))
        out = []
        for polygon in parts:
            for ring in (polygon.exterior, *polygon.interiors):
                points = [self.xy(x, y) for x, y in ring.coords]
                steps = [(bx - ax, by - ay) for (ax, ay), (bx, by) in zip(points, points[1:-1]) if (ax, ay) != (bx, by)]
                if len(steps) >= 2:
                    out.append(f"M{points[0][0]} {points[0][1]}l" + " ".join(f"{dx} {dy}" for dx, dy in steps) + "z")
        return f'<path class="{css}" d="{"".join(out)}"/>' if out else ""

    def _without_dots(self, parts):
        """网格状的铺铜有几十万个小孔，全画出来，证书有几十 MB，也看不清。放大到两千个像素宽还占不满一格的不画，剩下的只画最大的 MAX_HOLES 个。

        这样的图形是沿格子边挨着的许多块（见 artwork.merge），被格子边切开的小孔成了边上的缺口。去掉小孔以后拼成一整块，
        缺口又合成小孔，再去掉一次。
        """
        area = lambda rings: shapely.area(shapely.polygons(rings))
        sizes = np.sort(area(np.array([r for p in parts for r in getattr(p, "interiors", ())], dtype=object)))
        least = max((max(self.width, self.height) / self.scale / 2000) ** 2, sizes[-MAX_HOLES] * 1.001)
        solid = lambda polygons: [shapely.Polygon(p.exterior, [r for r in p.interiors if area(r) > least]) for p in polygons]
        return shapely.multipolygons(solid(polygons_in(shapely.union_all(solid(parts)))))

    def svg(self, body: str, label: str) -> str:
        return f'<svg viewBox="0 0 {self.width} {self.height}" role="img" aria-label="{escape(label)}">{body}</svg>'


def _layer_figure(cert: Certificate, result, board_edge) -> str:
    canvas = _Canvas(board_edge.bounds, 1.0, 0.03)
    info = result.info
    body = canvas.path(board_edge, "edge") + canvas.path(result.client, info.kind)
    for side in ("missing", "extra"):
        for d in (d for d in result.differences if d.side == side):
            body += canvas.path(d.shape, side)
    radius = max(canvas.width, canvas.height) // 60
    for d in result.differences[:200]:
        x, y = canvas.xy(d.shape.centroid.x, d.shape.centroid.y)
        body += f'<circle class="mark" cx="{x}" cy="{y}" r="{radius}"/>'
    count = len(result.differences)
    facts = f"{count} 处差异" if count else "没有差异"
    if info.kind == "silk":
        detail = f"文字的字体不同，笔画出入 {result.text_area:.2f} mm²，不算差异"
    else:
        detail = f"参照 {result.reference.area:.2f} mm²，客户端 {result.client.area:.2f} mm²，边缘出入共 {result.deviation:.3f} mm²"
    if info.title in cert.absent:
        detail += "。原厂文件里没有这一层，参照的是 PcbDoc 的读取结果"
    if _dotted(result.client):
        detail += "。网格状铺铜的小孔太密，图上没有画，比对时都算在内"
    return (f'<figure class="{"bad" if count else "good"}">{canvas.svg(body, info.title)}<figcaption><strong>{escape(info.title)}</strong>'
            f'<span class="tag">{facts}</span><small>{detail}</small></figcaption></figure>')


def _difference_rows(cert: Certificate, data: dict) -> str:
    items = [(r, d) for r in cert.layers for d in r.differences]
    items.sort(key=lambda t: -t[1].area)
    rows = []
    for result, d in items[:MAX_CROPS]:
        entry = cert._difference(result, d)
        x0, y0, x1, y1 = d.shape.bounds
        size = max(x1 - x0, y1 - y0, 0.6)
        cx, cy, half = (x0 + x1) / 2, (y0 + y1) / 2, size * 0.9 + 0.6
        window = (cx - half, cy - half, cx + half, cy + half)
        canvas = _Canvas(window, 0, 0.002, 1000)
        from shapely.geometry import box

        frame = box(*window)
        body = canvas.path(overlap(result.client, frame), result.info.kind) + canvas.path(d.shape, d.side)
        rows.append(f'<tr><td class="crop">{canvas.svg(body, entry["title"])}<small>{2 * half:.1f} mm 见方</small></td><td><strong>{escape(entry["title"])}</strong><br>'
                    f'({entry["at_mm"][0]}, {entry["at_mm"][1]}) {SIDES[d.side]} {entry["area_mm2"]} mm²'
                    + (f'<br>源图元：{escape(sources_text(entry))}' if entry["source"] else "") + f'<br><span class="muted">{causes_of(data)[d.cause]}</span></td></tr>')
    more = f'<p class="muted">共 {len(items)} 处，这里画出最大的 {MAX_CROPS} 处，全部在 certificate.json 里。</p>' if len(items) > MAX_CROPS else ""
    return f'<table class="differences">{"".join(rows)}</table>{more}'


# ---- HTML ----

_STYLE = """
:root{color-scheme:light dark;--bg:#fbfaf8;--card:#fff;--ink:#1d1c1a;--muted:#6b6862;--line:#e2dfd8;--good:#1a7f4b;--bad:#c4281c;--warn:#9a6700;--idle:#5b6472;
--copper:#c98a4b;--plane:#b98f62;--solder:#5f9e7c;--paste:#8b94a3;--silk:#6d6a78;--edge:#f3efe6;--missing:#d92d20;--extra:#1d5fd1}
@media (prefers-color-scheme:dark){:root{--bg:#171614;--card:#201f1c;--ink:#edeae3;--muted:#a39f95;--line:#38352f;--good:#4cc38a;--bad:#ff7a6e;--warn:#e2b13c;--idle:#a3adbd;
--copper:#c08347;--plane:#a67f55;--solder:#5b9676;--paste:#7f8898;--silk:#a9a5b8;--edge:#2a2823;--missing:#ff5f52;--extra:#6ea2ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.65 -apple-system,"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 20px 64px}h1{font-size:20px;margin:0 0 4px;font-weight:600}h2{font-size:17px;margin:40px 0 12px}
.muted,small{color:var(--muted)}small{font-size:13px}.verdict{margin:20px 0 8px;padding:20px 24px;border-radius:10px;background:var(--card);border:1px solid var(--line);border-left:6px solid var(--tone)}
.verdict b{display:block;font-size:30px;line-height:1.3;color:var(--tone)}.verdict p{margin:6px 0 0;font-size:16px}
.PASS{--tone:var(--good)}.FAIL{--tone:var(--bad)}.REVIEW{--tone:var(--warn)}.INCOMPLETE{--tone:var(--idle)}
dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 18px;margin:16px 0}dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%;background:var(--card);border:1px solid var(--line);border-radius:8px}td,th{padding:9px 14px;border-top:1px solid var(--line);text-align:left;vertical-align:top}tr:first-child td{border-top:0}
td.state{white-space:nowrap;font-weight:600}.pass{color:var(--good)}.fail{color:var(--bad)}.skip{color:var(--idle)}.warn{color:var(--warn)}td ul{margin:4px 0 0;padding-left:18px;color:var(--muted)}td.name{white-space:nowrap}
.layers{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}figure{margin:0;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden;cursor:zoom-in}
figure.bad{border-color:var(--bad)}figure.big{grid-column:1/-1;cursor:zoom-out}figure svg{display:block;width:100%;height:auto;max-height:86vh}figcaption{padding:10px 14px;display:grid;grid-template-columns:1fr auto;gap:2px 10px}figcaption small{grid-column:1/-1}
.tag{font-size:13px;color:var(--good)}.bad .tag{color:var(--bad)}path{fill-rule:evenodd;stroke:none}.edge{fill:var(--edge)}.copper{fill:var(--copper)}.plane{fill:var(--plane)}.solder{fill:var(--solder)}.paste{fill:var(--paste)}.silk{fill:var(--silk)}
.missing{fill:var(--missing)}.extra{fill:var(--extra)}.mark{fill:none;stroke:var(--missing);stroke-width:12}.crop{width:180px}.crop svg{width:160px;height:160px;background:var(--edge);display:block}
.key{display:inline-block;width:12px;height:12px;border-radius:2px;margin:0 4px 0 14px;vertical-align:-1px}details{margin:8px 0}summary{cursor:pointer}ul.plain{margin:6px 0;padding-left:20px}
@media (max-width:600px){td.name{white-space:normal}.crop{width:120px}.crop svg{width:110px;height:110px}}@media print{figure{break-inside:avoid}body{background:#fff}}
"""


def _listed(data: dict, check: dict) -> list[str]:
    """一项检查里要用户看的。料号要逐个去改，全部列出来，位号也列全；原理图上接法不同的引脚也列全。"""
    if check["status"] not in ("fail", "warn"):
        return [escape("、".join(different_pins(data)))] if check["key"] == "sync" and different_pins(data) else []
    if check["key"] != "parts":
        return [escape(e) for e in check["examples"][:8]]
    numbers = [n for n in data["schematic"]["parts"]["numbers"] if n["status"] in ("wrong", "doubt")]  # 补料号的另有一节，见 _filled()
    return [escape(line) + (f'<br>全部 {len(n["components"])} 个：{escape("、".join(n["components"]))}' if len(n["components"]) > 6 else "") for line, n in zip(check["examples"], numbers)]


_HOW = {"model": "型号和图上的一样", "value": "值、尺寸和规格都够", "given": "挑好的编号"}


def _filled(data: dict) -> str:
    """补上的料号：每个编号补在哪里、凭什么，和没有补上的。"""
    filling = (data.get("schematic") or {}).get("filling")
    if not filling or not filling["filled"] and not filling["left"]:
        return ""
    count = lambda groups: sum(len(g["components"]) for g in groups)
    who = lambda group: f'<td class="name">{len(group["components"])}</td><td>{escape("、".join(group["components"]))}<br><span class="muted">{escape(group["label"])}</span></td>'
    about = lambda part: f'{escape(part["number"])}　{escape(part["name"])}，{escape(part["size"])}{"，基础库" if part["basic"] else ""}<br><span class="muted">{escape(part["maker"])} {escape(part["text"])}</span>'
    text = f'<h2>补上的料号</h2><p>图上没有写立创商城编号、这次补上的有 {count(filling["filled"])} 个器件。没有查库存和价格，下单之前过一遍。' + (f'图上标着不装的 {filling["unfitted"]} 个没有找。' if filling["unfitted"] else "") + "</p>"
    if filling["filled"]:
        first = sorted(filling["filled"], key=lambda g: not g["remark"])  # 要看一眼的在前
        text += '<table><tr><th>个数</th><th>位号，图上写的</th><th>补的编号</th><th>依据</th></tr>' + "".join(
            f'<tr>{who(g)}<td>{about(g)}</td><td>{_HOW[g["how"]]}' + (f'<br><span class="warn">{escape(g["remark"])}</span>' if g["remark"] else "") + "</td></tr>" for g in first) + "</table>"
    if filling["left"]:
        text += f'<h2>没有补上的 {count(filling["left"])} 个</h2><table><tr><th>个数</th><th>位号，图上写的</th><th>原因</th><th>候选</th></tr>' + "".join(
            f'<tr>{who(g)}<td>{escape(g["reason"])}</td><td>{"<br>".join(about(o) for o in g["options"]) or "没有"}</td></tr>' for g in filling["left"]) + "</table>"
    return text


def to_html(cert: Certificate) -> str:
    data = cert.to_dict()
    b = data["board"]
    checks = "".join(
        f'<tr><td class="name">{escape(c["title"])}</td><td class="state {c["status"]}">{STATUS[c["status"]]}</td><td>{escape(c["summary"])}'
        + (f'<ul>{"".join(f"<li>{e}</li>" for e in listed)}</ul>' if (listed := _listed(data, c)) else "") + "</td></tr>" for c in data["checks"])
    sheets = [("原理图", drawn)] if (drawn := schematic_line(data)) else []
    parts = [
        f'<h1>等价证书 · {escape(data["source"]["file"])}</h1><p class="muted">Altium Designer → 嘉立创EDA 专业版，由迁证 PortProof {escape(data["tool"]["version"])} 核对</p>',
        f'<section class="verdict {data["verdict"]}"><b>{VERDICTS[data["verdict"]]}</b><p>{escape(data["conclusion"])}</p></section>',
        "<h2>接下来</h2><ul class=\"plain\">" + "".join(f"<li>{escape(line)}</li>" for line in advice(data)) + "</ul>",
        "<dl>" + "".join(f"<dt>{k}</dt><dd>{escape(str(v))}</dd>" for k, v in [
            *sheets, ("参照", data["reference"]["note"]), ("板子", f'{b["width_mm"]:g} × {b["height_mm"]:g} mm，{b["copper_layers"]} 个铜层，{b["components"]} 个器件，{b["pads"]} 个焊盘，{b["nets"]} 个网络，{b["vias"]} 个过孔'),
            ("工程", data["project"]["name"]), ("客户端", f'嘉立创EDA 专业版 {data["client"]["version"]}' if data["client"]["version"] else "没有用到"), ("时间", data["created"].replace("T", " ")),
        ]) + "</dl>",
        f"<h2>核对结果</h2><table>{checks}</table>",
        _filled(data),
    ]
    if data["differences"]:
        parts.append(f'<h2>差异</h2><p>坐标与 Altium、嘉立创EDA 界面上显示的相同，单位 mm。<span class="key" style="background:var(--missing)"></span>参照里有、工程里没有'
                     f'<span class="key" style="background:var(--extra)"></span>工程里多出来的</p>{_difference_rows(cert, data)}')
    count, places = gaps_of(data)
    if count:
        parts.append(f'<h2>原厂文件与从 PcbDoc 读出来的不同的 {count} 处</h2><p>可能是导出制造文件以后又改过板子，也可能是本工具没有读对。工程跟的是读出来的，请对照原设计确认。坐标单位 mm。</p>'
                     f'<ul class="plain">{"".join(f"<li>{escape(line)}</li>" for line in places)}</ul>')
    if apart := unmatched(data):
        rows = "".join(f'<li>{escape(c["title"])}：{escape(c["summary"])}<ul>{"".join(f"<li>{escape(e)}</li>" for e in c["examples"][:8])}</ul></li>' for c in apart)
        parts.append(f'<h2>原厂文件与从 PcbDoc 读出来的对不上的</h2><p>可能是别的版本的文件，也可能是本工具没有读对，要先弄清是哪一种。坐标是制造文件里的，单位 mm，可以直接在 Gerber 查看器里对照。</p><ul class="plain">{rows}</ul>')
    if cert.layers:
        edge = outline_shape(cert.board)
        parts.append('<h2>逐层图</h2><p class="muted">画的是嘉立创EDA 导出的制造文件，有差异的地方用圆圈标出。点一下放大。</p>'
                     f'<div class="layers">{"".join(_layer_figure(cert, r, edge) for r in cert.layers if not (r.reference.is_empty and r.client.is_empty))}</div>')
    if data["exceptions"]:
        parts.append("<h2>转换说明</h2>")
        for effect in (LOST, ASSUMED, PENDING, CHANGED):
            items = [n for n in data["exceptions"] if n["effect"] == effect]
            if items:
                listed = "".join(f'<li>{escape(n["note"])}：{n["count"]}' + (f'<br><span class="muted">{escape("、".join(where(n, len(n["objects"]))))}</span>' if n.get("objects") else "") + "</li>" for n in items)
                parts.append(f'<details{" open" if effect in (LOST, ASSUMED) else ""}><summary>{EFFECTS[effect]}（{len(items)} 类）</summary><ul class="plain">{listed}</ul></details>')
    parts.append(f'<h2>证书不包括什么</h2><ul class="plain">{"".join(f"<li>{escape(t)}</li>" for t in not_covered(data))}</ul>')
    parts.append("<h2>核对这份证书</h2><p>证书说的是下面这两份文件，改动过就不再适用。</p><dl>"
                 f'<dt>源文件 SHA-256</dt><dd>{data["source"]["sha256"]}</dd><dt>工程摘要</dt><dd>{data["project"]["digest"]}</dd></dl>')
    script = "document.querySelectorAll('figure').forEach(f=>f.addEventListener('click',()=>f.classList.toggle('big')))"
    return (f'<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>等价证书 · {escape(data["source"]["file"])}</title><style>{_STYLE}</style></head><body><main>{"".join(parts)}</main><script>{script}</script></body></html>\n')


def write(cert: Certificate, folder: Path) -> tuple[Path, Path]:
    """写出 certificate.json 和 certificate.html。"""
    folder.mkdir(parents=True, exist_ok=True)
    data, page = folder / "certificate.json", folder / "certificate.html"
    data.write_text(json.dumps(cert.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    page.write_text(to_html(cert), encoding="utf-8")
    return data, page
