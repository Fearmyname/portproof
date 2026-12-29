"""核对一个 .eprj3 工程与源 PcbDoc 是否等价，得出证书的全部内容。

只看工程文件本身、客户端读到和导出的东西，以及原厂制造文件，不管工程是怎么转换来的，
所以官方导入器或别的工具转出来的工程也能核对。客户端的操作都在临时副本上做，不改动被核对的工程。
"""

from __future__ import annotations

import json
import math
import shutil
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.strtree import STRtree

from . import __version__, client as eda, eprj3
from .artwork import (LayerResult, Motion, Source, board_contours, compare_contours, compare_layer, explain, gerber_files, gerber_lines, gerber_shape, joined,
                      layer_list, outline_shape, owner)
from .connectivity import Connectivity, ConnectivityReport, compare_connectivity, connect, holes_from_board, holes_from_drills, settled_holes, split_off, unique_holes
from .fill import needs_of
from .fonts import drawn_shape
from .ir import MULTI_LAYER, TOP_LAYER, UNITS_PER_MIL, Board, is_plane, mm
from .notes import ASSUMED, LOST, PENDING
from .parts import PartsReport, check_parts
from .precheck import Check, FabSet, PrecheckReport, _iter_files, align, load_sources, precheck
from .project import VerifyError, project_digest, sha256
from .schverify import SchematicReport, check_schematic, check_sync
from .shapes import polygons_in

SCHEMA = "portproof/certificate/1"
PIN_TOLERANCE = 0.2  # mil：客户端接口返回的焊盘坐标只有 0.1 mil 的分辨率
DRILL_TOLERANCE = 0.01  # mm
DIAMETER_TOLERANCE = 0.0026  # mm：Altium 按英制写刀具直径，只到 0.0001 英寸，例如 1.000 mm 写成 0.0394 英寸

ATTEMPTS = 3  # 客户端的隐藏窗口崩溃或者卡住时，一共试几次

VERDICTS = {
    "PASS": "通过",
    "FAIL": "有差异",
    "REVIEW": "需要人工确认",
    "INCOMPLETE": "没有验完",
}


@dataclass
class Certificate:
    board: Board
    source: Path
    project: Path
    reference: str  # fab：原厂制造文件；pcbdoc：由 PcbDoc 的读取结果推出
    reference_note: str  # 为什么用这个参照
    fab: Path | None
    precheck: PrecheckReport | None
    client_version: str
    checks: list[Check] = field(default_factory=list)
    layers: list[LayerResult] = field(default_factory=list)
    connectivity: ConnectivityReport | None = None
    notes: list[dict] | None = None  # 转换说明；不是由本工具转换的工程没有
    exported: Path | None = None
    gaps: list[dict] = field(default_factory=list)  # 原厂文件与从 PcbDoc 读出来的不同的地方，工程跟的是 PcbDoc 的读取结果
    absent: list[str] = field(default_factory=list)  # 有原厂文件，但里面没有的层（空着的不算）和钻孔，改与 PcbDoc 的读取结果比
    changed: bool | None = None  # 工程在转换以后有没有被改动过；不是本工具转换的，不知道
    trouble: str = ""  # 客户端为什么没法用
    schematic: SchematicReport | None = None  # None：没有找过原理图
    created: datetime = field(default_factory=lambda: datetime.now().astimezone())

    @property
    def verdict(self) -> str:
        if any(c.status == "fail" for c in self.checks):
            return "FAIL"
        if any(c.status == "skip" and c.key in self.required for c in self.checks) or not self.required <= {c.key for c in self.checks}:
            return "INCOMPLETE"
        if self.schematic and self.schematic.doubts:
            return "REVIEW"
        return "REVIEW" if self.gaps or self.unmatched or self.doubts else "PASS"

    @property
    def doubts(self) -> list[dict]:
        """没有迁移或按推测处理的，又没有原厂文件可以作证，要人看一眼。原厂文件齐全时，影响制造的，逐层比对就会露出来。"""
        return [n for n in self.notes or [] if n["effect"] in (LOST, ASSUMED)] if self.reference != "fab" or self.absent else []

    @property
    def borrowed(self) -> list[str]:
        """原厂文件里没有、与 PcbDoc 的读取结果比的各项。"""
        return self.absent + ["板框"] * (self.reference == "fab" and any(c.key == "outline" and c.status == "skip" for c in (self.precheck.checks if self.precheck else [])))

    @property
    def required(self) -> set[str]:
        """少了哪一项都不能算验完。"""
        return _REQUIRED | ({"schematic", "sync"} if self.schematic and self.schematic.design else set())

    @property
    def unmatched(self) -> list[Check]:
        """有原厂制造文件，却没有一套对得上时，对不上的那几项。可能是别的版本，也可能是我们没有读对，不能拿自己的读取结果作参照就说通过。"""
        return [c for c in self.precheck.checks if c.status == "fail"] if self.precheck and self.reference != "fab" else []

    @property
    def conclusion(self) -> str:
        """料号对不上是原设计的事，不影响结论，可是照着 BOM 下单会买错料，要跟在后面说。"""
        found = next((c.details for c in self.checks if c.key == "parts" and c.details.get("wrong")), None) if self.verdict in ("PASS", "REVIEW") else None
        if not found:
            return self._conclusion()
        wrong, kept = found["wrong"], found["wrong_in_bom"]
        where = "没有写进 BOM" if not kept else f"{f'其中 {kept} 个' if kept < wrong else ''}还写在工程的 BOM 里"
        return f"{self._conclusion()}另外，有 {wrong} 个器件的立创商城编号和图上的值或者板上的封装对不上，{where}。"

    def _conclusion(self) -> str:
        against = "原厂制造文件" if self.reference == "fab" else "由 PcbDoc 推出的结果"
        except_for = f"；原厂文件里没有{'、'.join(self.borrowed)}，是与 PcbDoc 的读取结果比的" if self.borrowed else ""
        but = "。但" if self.borrowed else "，但"
        doubtful = f"有 {sum(n['count'] for n in self.doubts)} 个对象没有迁移或按推测处理，" + ("这几项又没有原厂文件可以作证" if self.absent else "又没有原厂制造文件可以对照")
        if self.verdict == "PASS":
            drawn = "原理图的器件、参数和网表与 SchDoc 一致，和 PCB 对得上。" if self.schematic and self.schematic.design else ""
            return f"转换后的工程与源文件等价：客户端导出的铜层、开窗、钻孔、板框和连通性都与{against}一致{except_for}。{drawn}"
        if self.verdict == "FAIL":
            failed = "有差异：" + "、".join(c.title for c in self.checks if c.status == "fail") + "没有通过，见下面的明细。"
            return failed + ("工程在转换以后被改动过，改动的地方也算在里面。" if self.changed else "") + self._blame()
        if self.verdict == "REVIEW" and self.gaps:
            # 挪动一个器件，每个焊盘、旁边的铺铜都会各算一处，说出是哪个器件，用户就知道看哪里了
            (part, count), = Counter(g["part"] for g in self.gaps if g["part"]).most_common(1) or [("", 0)]
            around = f"，大多在 {part} 附近" if count * 2 >= len(self.gaps) else ""
            return (f"有 {len(self.gaps)} 处，原厂制造文件与从 PcbDoc 读出来的不同{around}。可能是导出制造文件以后又改过板子，也可能是本工具没有读对；"
                    f"工程跟的是 PcbDoc 的读取结果，请对照原设计确认这几处。其余各项都与原厂制造文件一致{except_for}。" + (f"另外，{doubtful}，也要确认。" if self.doubts else ""))
        if self.verdict == "REVIEW" and self.unmatched:
            return (f"客户端导出的与从 PcbDoc 读出来的一致，但原厂制造文件与读出来的对不上（{'、'.join(c.title for c in self.unmatched)}），没有别的东西可以作证。"
                    "可能那是别的版本的文件，也可能是本工具没有读对，要先弄清是哪一种。")
        if self.verdict == "REVIEW":
            if pins := self.schematic.doubts if self.schematic else []:
                return (f"PCB 的各项比对都与{against}一致{except_for}{but}从原理图上读出来的接法，有 {len(pins)} 个引脚与 PcbDoc 里的不同。"
                        f"可能是原设计的原理图和 PCB 没有同步，也可能是本工具没有读对，请对照原设计确认。" + (f"另外，{doubtful}，也要确认。" if self.doubts else ""))
            return f"各项比对都与{against}一致{except_for}{but}{doubtful}，需要人工确认。"
        undone = "、".join(c.title for c in self.checks if c.status == "skip" and c.key in self.required)
        return f"没有验完：{undone}没有做，不能下结论。" + (f"原因：{self.trouble}" if self.trouble else "")

    def point(self, x: float, y: float) -> list[float]:
        return shown_at(self.board, x, y)

    def _blame(self) -> str:
        """图形差异里有多少是器件挪了位置带来的。"""
        differences = [d for r in self.layers for d in r.differences]
        moved = [d for d in differences if d.cause == "moved"]
        if not moved:
            return ""
        names = list(dict.fromkeys(self.board.components[c].designator for d in moved for p in d.sources[:1] if (c := getattr(self.board, p.kind)[p.index].component) is not None))
        who = "、".join(names[:5]) + (f" 等 {len(names)} 个器件" if len(names) > 5 else "")
        return f"{len(differences)} 处图形差异" + ("都" if len(moved) == len(differences) else f"中，{len(moved)} 处") + f"是 {who} 挪了位置造成的。"

    def to_dict(self) -> dict:
        checks = {c.key: c for c in self.checks}
        drill, pins = checks.get("drills"), checks.get("netlist")
        width, height = (outline_shape(self.board).bounds[k + 2] - outline_shape(self.board).bounds[k] for k in (0, 1)) if not outline_shape(self.board).is_empty else (0, 0)
        return {
            "schema": SCHEMA,
            "tool": {"name": "portproof", "version": __version__},
            "created": self.created.isoformat(timespec="seconds"),
            "verdict": self.verdict,
            "conclusion": self.conclusion,
            "source": {"file": self.source.name, "sha256": sha256(self.source), "format": self.board.format_version},
            "project": {"name": self.project.name, "digest": project_digest(self.project), "changed": self.changed},
            "board": {"copper_layers": len(self.board.layers), "components": len(self.board.components), "pads": len(self.board.copper_pads), "nets": len(self.board.nets),
                      "vias": len(self.board.vias), "width_mm": round(width, 3), "height_mm": round(height, 3)},
            "reference": {"kind": self.reference, "note": self.reference_note, "files": self.fab.name if self.fab else None, "absent": self.absent,
                          "precheck": [_check_dict(c) for c in self.precheck.checks] if self.precheck else None,
                          "gaps": {"count": len(self.gaps), "places": self.gaps[:200]}},
            "schematic": self.schematic.to_dict() if self.schematic else None,
            "client": {"version": self.client_version or None},
            "netlist": {"pads": pins.details.get("pads", 0) if pins else 0, "mismatch": pins.details.get("mismatch") if pins else None},
            "drill": {"holes": drill.details.get("expected", 0) if drill else 0, "mismatch": drill.details.get("mismatch") if drill else None},
            "checks": [_check_dict(c) for c in self.checks],
            "layers": [{"layer": r.info.altium, "title": r.info.title, "kind": r.info.kind, "tolerance_mm": r.info.tolerance, "reference_mm2": round(r.reference.area, 3),
                        "client_mm2": round(r.client.area, 3), "deviation_mm2": round(r.deviation, 3), "differences": len(r.differences), "rounded_corners": r.corners,
                        "text_mm2": round(r.text_area, 3)} for r in self.layers],
            "differences": [self._difference(r, d) for r in self.layers for d in r.differences],
            "exceptions": located(self.board, self.notes or []),
        }

    def _difference(self, result: LayerResult, d) -> dict:
        x0, y0, x1, y1 = d.shape.bounds
        centre = d.shape.representative_point()
        return {"layer": result.info.altium, "title": result.info.title, "side": d.side, "area_mm2": round(d.area, 4), "at_mm": self.point(centre.x, centre.y),
                "size_mm": [round(x1 - x0, 3), round(y1 - y0, 3)], "cause": d.cause,
                "source": [{"kind": p.kind, "index": p.index, "label": p.label, "net": p.net} for p in d.sources]}


def shown_at(board: Board, x: float, y: float) -> list[float]:
    """PcbDoc 坐标（mm）→ 相对用户原点的坐标，与 Altium、嘉立创EDA 界面上显示的相同。"""
    return [round(x - mm(board.origin[0]), 3), round(y - mm(board.origin[1]), 3)]


def located(board: Board, notes: list[dict]) -> list[dict]:
    """转换说明里记的是图元的类别和序号，换成用户找得到的名称、网络和坐标。"""
    def find(kind: str, index: int) -> dict | None:
        if kind == "layers":
            name = next((l.name for l in board.layers if l.id == index), None)
            return name and {"kind": kind, "index": index, "label": f"内电层 {name}", "net": None, "at_mm": None}
        if kind == "copper":  # 铜皮上的一处：[层, x, y, 多出多少 mm²]，少掉的是负数
            layer, x, y, area = index
            return {"kind": kind, "index": index, "label": _changed(board, layer, area), "net": None, "at_mm": shown_at(board, x, y)}
        items = getattr(board, kind) if kind in ("pads", "vias", "texts", "regions") else ()
        if not (isinstance(index, int) and 0 <= index < len(items)):
            return None  # 记录对不上源文件，例如换过源文件
        item = items[index]
        if kind == "regions":
            xs, ys = [v.x for v in item.outline], [v.y for v in item.outline]
            x, y, net = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, board.region_net(item)
        else:
            x, y, net = item.x, item.y, getattr(item, "net", None)
        return {"kind": kind, "index": index, "label": owner(board, kind, item), "net": board.net_name(net), "at_mm": shown_at(board, mm(x), mm(y))}

    return [{k: v for k, v in n.items() if k != "objects"} | ({"objects": [o for kind, index in n["objects"] if (o := find(kind, index))]} if n.get("objects") else {}) for n in notes]


def _changed(board: Board, layer: int, area: float) -> str:
    return f"{next(l.name for l in board.layers if l.id == layer)} {'多出' if area > 0 else '少掉'} {abs(area):.0f} mm²"


def _check_dict(c: Check) -> dict:
    return {"key": c.key, "title": c.title, "status": c.status, "summary": c.summary, "details": c.details, "examples": c.examples}


# 少了哪一项都不能算验完
_REQUIRED = {"format", "netlist", "drills", "outline", "copper", "openings", "connectivity"}


def project_files(project: Path) -> tuple[Path, Path]:
    """工程文件夹里的索引文件和 PCB 文件。"""
    index = next(iter(sorted(project.glob("*.eprj3"))), None)
    pcb = next(iter(sorted((project / "pcb").glob("*.epcb2"))), None)
    if index is None or pcb is None:
        raise VerifyError(f"{project} 不是完整的 .eprj3 工程：缺少{'索引文件（.eprj3）' if index is None else ' PCB 文件（pcb/*.epcb2）'}")
    return index, pcb


# ---- 工程文件与客户端读到的内容 ----


def _footprints_used(documents, pcb) -> list[str | None]:
    """每个器件用的是哪个封装。迁证写在器件自己的 Footprint 属性里；客户端自带的导入只写了 Device，封装记在那个 DEVICE 文档里。"""
    attributes, devices = defaultdict(dict), {}
    for r in pcb.records:
        if r.type == "ATTR" and r.body:
            attributes[r.body.get("parentId")][r.body.get("key")] = r.body.get("value")
    for d in documents:
        for r in d.records if d.doc_type == "DEVICE" else ():
            if r.type == "META" and r.body:
                body = json.loads(r.body) if isinstance(r.body, str) else r.body
                devices[d.uuid] = (body.get("attributes") or {}).get("Footprint")
    own = [attributes[r.id] for r in pcb.records if r.type == "COMPONENT" and r.body]
    return [a.get("Footprint") or devices.get(a.get("Device")) for a in own]


def _system_fonts(documents) -> bool:
    """有没有用系统字体写的文字。default 是客户端内置的。"""
    return any(r.body.get("fontFamily") not in (None, "", "default") for d in documents for r in d.records if r.type in ("STRING", "ATTR") and r.body)


def _is_line(path) -> bool:
    """填充的轮廓是不是一条来回的直线。"""
    outline = path[0] if isinstance(path, list) and len(path) == 1 and isinstance(path[0], list) else []
    numbers = [v for v in outline if isinstance(v, (int, float))]
    points = list(zip(numbers[::2], numbers[1::2]))
    return len(points) > 2 and {v for v in outline if isinstance(v, str)} == {"L"} and Polygon(points).area < 1e-6


def _expected_counts(documents) -> dict[str, int]:
    """客户端应该读到的图元个数：板上的，加上每个器件的封装里接口会列出来的（焊盘、过孔、禁止区域、圆弧）。

    没有字的文字、围不出面积的填充，客户端不列出来。迁证不写这样的东西，客户端自带的导入会写。
    """
    pcb = next(d for d in documents if d.doc_type == "PCB")
    footprints = {d.uuid: Counter(r.type for r in d.records) for d in documents if d.doc_type == "FOOTPRINT"}
    used = [footprints.get(uuid, Counter()) for uuid in _footprints_used(documents, pcb)]
    on_board = Counter(r.type for r in pcb.records if not (r.type == "STRING" and r.body and not r.body["text"] or r.type == "FILL" and r.body and _is_line(r.body.get("path"))))
    inside = {"PAD", "VIA", "REGION", "ARC"}
    return {k: on_board[k] + (sum(f[k] for f in used) if k in inside else 0)
            for k in ("COMPONENT", "PAD", "LINE", "ARC", "VIA", "FILL", "REGION", "POLY", "STRING")}


def _check_format(result: dict | list[dict], converted: bool = True) -> Check:
    """客户端的 format validate，几个文件的合在一起。converted：工程是不是迁证转换的。

    客户端自己存盘时追加的几条 PRIMITIVE 记录缺 display 字段，而它的校验器说这个字段必填。那不是工程的问题，单独说明，
    否则用户只要在客户端里存过盘，再核对就一定不通过。
    别的工具写的工程只作说明：客户端 4.1.128 自带的导入写出来的，它自己的校验器也不认（试过 40 个，个个报缺字段），却都能打开、能读全。
    """
    results = result if isinstance(result, list) else [result]
    problems = [p | {"in": r.get("file", "")} for r in results for p in r.get("problems", []) if p.get("severity") == "error"]
    own = [p for p in problems if (p.get("code"), p.get("type"), p.get("field")) == ("SCHEMA_REQUIRED", "PRIMITIVE", "display")]
    errors, warnings = sum(r["summary"].get("error", 0) for r in results) - len(own), sum(r["summary"].get("warning", 0) for r in results)
    text = f"客户端的 format validate：{errors} 个错误，{warnings} 个警告" + (f"；另有 {len(own)} 条是客户端自己存盘时写的，它的校验器不认，不算" if own else "")
    if errors and not converted:
        text += "。没有迁证的转换记录，当作别的工具转换的，这一项只作说明：客户端自带的导入写出来的工程，也过不了它自己的校验。能不能读全，看“图元个数”"
    examples = [f"{p['in']} 第 {p.get('fileLine', '?')} 行 {p.get('type', '')}：{p.get('message', '')}".strip() for p in problems if p not in own][:10]
    return Check("format", "格式校验", "fail" if errors and converted else "pass", text, {"errors": errors, "warnings": warnings, "from_client": len(own)}, examples)


def _check_counts(documents, read: dict) -> Check:
    want = _expected_counts(documents)
    differ = {k: (n, read["count"].get(k)) for k, n in want.items() if n != read["count"].get(k)}
    details = {k: {"written": n, "read": read["count"].get(k)} for k, n in want.items()}
    if differ:
        return Check("counts", "图元个数", "fail", f"{len(differ)} 类图元的个数不同", details, [f"{k}：工程文件里 {a} 个，客户端读到 {b} 个" for k, (a, b) in differ.items()])
    return Check("counts", "图元个数", "pass", f"工程文件里的 {sum(want.values())} 个图元，客户端全部读到", details)


def _areas(documents) -> dict[tuple, str]:
    """工程里的约束区域：(编号, 间距规则, 线宽规则, 过孔规则) → 名称。"""
    records = [r for d in documents if d.doc_type == "PCB" for r in d.records]
    chosen = {tuple(target): r.body["ruleKeyValue"] for r in records if r.type == "RULE_SELECTOR" and isinstance(target := json.loads(r.id)[1], list) and target[0] == "REGION"}
    return {(r.id, *(chosen.get(("REGION", r.id), {}).get(k) for k in ("SAFE", "TRACK", "RADIUS"))): r.body["name"]
            for r in records if r.type == "REGION" and r.body.get("regionType") == "CONSTRAINT"}


def _length_groups(documents) -> dict[str, set[str]]:
    """工程里的等长组：名称 → 网络，大写。"""
    found: dict[str, set[str]] = defaultdict(set)
    for r in (r for d in documents if d.doc_type == "PCB" for r in d.records):
        if r.type == "NET" and r.body and r.body.get("equalLengthGroupName"):
            found[r.body["equalLengthGroupName"]].add(json.loads(r.id)[1].upper())
    return dict(found)


def _check_groups(board: Board, read: dict, documents: Iterable = ()) -> Check:
    """网络类和差分对，与 PcbDoc 逐个对照；等长组、约束区域用的规则，与工程文件对照。
    嘉立创EDA 里一个网络只能属于一个网络类，同时属于几个的，在哪个里都算对。

    网络名不分大小写：客户端的接口把名称都变成了大写。
    """
    upper = lambda index: (board.net_name(index) or "").upper()
    exists = {n.name.upper() for n in board.nets}
    wanted = {c.name: {n.upper() for n in c.members} & exists for c in board.classes_of("net")}
    pairs = {(d.name, upper(d.positive), upper(d.negative)) for d in board.diff_pairs if upper(d.positive) and upper(d.negative)}
    areas, lengths = _areas(documents), _length_groups(documents)
    details = {"classes": len(wanted), "pairs": len(pairs), "areas": len(areas), "lengths": len(lengths)}
    if read.get("classes") is None or read.get("pairs") is None:
        return Check("groups", "网络类和差分对", "skip", "这一版客户端读不出来", details)
    found = {c["name"]: {n.upper() for n in c["nets"]} for c in read["classes"]}
    placed = {n for nets in found.values() for n in nets}
    problems = [f"网络类 {name} 少了 {'、'.join(sorted(lost)[:5])}" + (f" 等 {len(lost)} 个网络" if len(lost) > 5 else "") for name, nets in wanted.items() if (lost := nets - placed)]
    problems += [f"网络类 {name} 多了 {'、'.join(sorted(extra)[:5])}" + (f" 等 {len(extra)} 个网络" if len(extra) > 5 else "") for name, nets in found.items() if (extra := nets - wanted.get(name, set()))]
    now = {(p["name"], (p["positiveNet"] or "").upper(), (p["negativeNet"] or "").upper()) for p in read["pairs"]}
    problems += [f"差分对 {name}（{a} / {b}）没有" for name, a, b in sorted(pairs - now)] + [f"差分对 {name}（{a} / {b}）是多出来的" for name, a, b in sorted(now - pairs, key=str)]
    if areas and read.get("areas") is not None:
        problems += [f"约束区域 {name} 的规则没有读到" for key, name in areas.items() if key not in set(map(tuple, read["areas"]))]
    if lengths and read.get("lengths") is not None:
        seen = {g["name"]: {n.upper() for n in g["nets"]} for g in read["lengths"]}
        problems += [f"等长组 {name} 的网络与工程里写的不同" for name, nets in lengths.items() if seen.get(name) != nets]
    if problems:
        return Check("groups", "网络类和差分对", "fail", f"有 {len(problems)} 处不同", details, problems[:10])
    alike = f"{len(wanted)} 个网络类、{len(pairs)} 个差分对都一致" if wanted or pairs else "PcbDoc 里没有，工程里也没有"
    alike += f"；{len(lengths)} 个等长组都读到了" if lengths and read.get("lengths") is not None else ""
    return Check("groups", "网络类和差分对", "pass", alike + (f"；{len(areas)} 个约束区域的规则都读到了" if areas and read.get("areas") is not None else ""), details)


def _name(designator: str | None) -> str | None:
    """位号里看不见的字符不算。Altium 里清空了的位号，客户端自带的导入写成一个控制字符。"""
    return designator and "".join(ch for ch in designator if ch.isprintable()).strip()


def _place(pad) -> tuple[float, float]:
    """焊盘在客户端里的坐标，mm。客户端给的是铜皮的中心；Altium 给的是孔，铜皮偏在一边的焊盘两者不同。"""
    return tuple(map(mm, pad.centre(TOP_LAYER if pad.layer == MULTI_LAYER else pad.layer)))


def find_pads(board: Board, read: dict) -> dict[int, tuple[float, float]]:
    """客户端里各个焊盘的实际坐标，mm。只取位号和焊盘号都不重复的，才知道谁对谁。"""
    names = Counter(_name(c.designator) for c in board.components)
    designators, now, pads = {c[0]: _name(c[1]) for c in read["comps"]}, defaultdict(list), defaultdict(list)
    for _, number, x, y, _, part in read["pads"]:
        now[designators.get(part), number].append((x * 0.0254, y * 0.0254))
    for p in board.placed_pads:
        if p.component is not None and names[_name(board.components[p.component].designator)] == 1:
            pads[_name(board.components[p.component].designator), p.name].append(p.index)
    return {old[0]: now[key][0] for key, old in pads.items() if len(old) == 1 and len(now.get(key, ())) == 1}


def find_motions(board: Board, found: dict[int, tuple[float, float]]) -> dict[int, Motion]:
    """整体不在原来位置的器件。按焊盘算：客户端给的器件坐标只到 0.1 mil，底面的旋转角也与 Altium 量法不同。"""
    parts, limit, motions = defaultdict(list), PIN_TOLERANCE * 0.0254, {}
    for k, place in found.items():
        parts[board.pads[k].component].append((_place(board.pads[k]), place))
    for index, pairs in parts.items():
        if all(math.dist(a, b) <= limit for a, b in pairs):
            continue
        centre, target = (tuple(sum(p[side][k] for p in pairs) / len(pairs) for k in (0, 1)) for side in (0, 1))
        far = max(pairs, key=lambda p: math.dist(p[0], centre))
        turn = 0.0
        if math.dist(far[0], centre) > 0.1:
            old, new = (math.atan2(p[1] - c[1], p[0] - c[0]) for p, c in ((far[0], centre), (far[1], target)))
            turn = (math.degrees(new - old) + 180) % 360 - 180
        motion = Motion(board.components[index].designator, target[0] - centre[0], target[1] - centre[1], 0.0 if abs(turn) < 0.05 else turn, centre)
        if all(math.dist(motion(Point(a)).coords[0], b) <= 2 * limit for a, b in pairs):  # 焊盘之间的相对位置也变了的，不是整体移动
            motions[index] = motion
    return motions


def moved_pads(board: Board, found: dict[int, tuple[float, float]], motions: dict[int, Motion]) -> dict[int, tuple[float, float]]:
    """不在 PcbDoc 所写位置上的焊盘现在在哪里。编号重复的焊盘（例如几个接地脚都叫 5）跟着器件走。"""
    places = {p.index: motions[p.component](Point(_place(p))).coords[0] for p in board.placed_pads if p.component in motions}
    return places | {k: at for k, at in found.items() if math.dist(at, _place(board.pads[k])) > PIN_TOLERANCE * 0.0254}


def _check_pins(board: Board, read: dict, motions: dict[int, Motion]) -> Check:
    """逐个引脚对照：同一位号、同一焊盘号的位置和网络。对称器件转错 180° 只有这样才查得出来。"""
    designators = {c[0]: _name(c[1]) for c in read["comps"]}
    source = defaultdict(list)
    pads = board.placed_pads
    for p in pads:
        owner = _name(board.components[p.component].designator) if p.component is not None else None
        source[(owner, p.name)].append((*(v / 0.0254 for v in _place(p)), board.net_name(p.net) or ""))
    label = lambda key: f"{'自由焊盘' if key[0] is None else key[0] or '没有位号的器件'}.{key[1]}"
    via_there = lambda x, y, net: any(math.hypot(v.x / UNITS_PER_MIL - x, v.y / UNITS_PER_MIL - y) <= PIN_TOLERANCE and (board.net_name(v.net) or "") == net for v in board.vias)
    misplaced, nets, unknown, vias = [], [], [], 0
    for _, number, x, y, net, part in read["pads"]:
        key = (designators.get(part), number)
        if key not in source:
            if key[0] is None and via_there(x, y, net):  # 两面大小不同的过孔，客户端自带的导入写成焊盘，编号是“1-2”
                vias += 1
            else:
                unknown.append(f"{label(key)}：源文件里没有这个焊盘")
            continue
        px, py, want = min(source[key], key=lambda s: math.hypot(s[0] - x, s[1] - y))
        distance = math.hypot(px - x, py - y)
        if distance > PIN_TOLERANCE:
            misplaced.append(f"{label(key)}：位置差 {distance * 0.0254:.3f} mm")
        if net != want:
            nets.append(f"{label(key)}：源文件为 {want or '未连接'}，客户端为 {net or '未连接'}")
    missing = max(0, len(pads) - len(read["pads"]) + vias)
    moved = [f"器件 {m.designator} 整体移动了 ({round(m.dx, 2) + 0.0:.2f}, {round(m.dy, 2) + 0.0:.2f}) mm" + (f"，转了 {m.angle:.1f}°" if m.angle else "") for m in motions.values()]
    problems = nets + moved + misplaced + unknown + ([f"少了 {missing} 个焊盘"] if missing else [])
    details = {"pads": len(pads), "read": len(read["pads"]), "wrong_net": len(nets), "misplaced": len(misplaced), "unknown": len(unknown), "mismatch": len(nets) + len(misplaced) + len(unknown) + missing}
    if problems:
        return Check("netlist", "网表和引脚", "fail", f"{len(pads)} 个焊盘中，网络不同 {len(nets)} 个，位置不同 {len(misplaced)} 个，多出 {len(unknown)} 个，缺少 {missing} 个", details, problems[:10])
    buried = len(board.copper_pads) - len(pads)
    also = f"；另有 {buried} 个只在内层上的焊盘写成了铜皮，不在此列" if buried else ""
    also += f"；有 {vias} 个过孔写成了没有位号的焊盘" if vias else ""
    return Check("netlist", "网表和引脚", "pass", f"{len(pads)} 个焊盘逐个核对，位号、焊盘号、网络和位置都一致{also}", details)


def _check_texts(board: Board, documents, read: dict, descriptions: dict[int, str] = {}) -> Check:
    """板上文字和器件描述逐字对照。封装里的文字接口不列出来，不在此列。descriptions：第几个器件 → 原理图上的描述，有的话以它为准。"""
    pcb = next(d for d in documents if d.doc_type == "PCB")
    plain = lambda text: " ".join(text.split())  # 文字框里的字按框宽换过行，只比内容
    written, seen = (Counter(plain(t) for t in found if t.strip()) for found in ((r.body["text"] for r in pcb.records if r.type == "STRING"), read["strings"]))
    source = Counter(plain(t.text) for t in board.texts if t.component is None and t.text.strip() and not is_plane(t.layer) and drawn_shape(board, t) is None)
    differ = [f"板上文字 {t!r}" for t in (written - seen) + (seen - written) + (source - written)]
    expected, found = (Counter((_name(d), text) for d, text in rows) for rows in (((c.designator, descriptions.get(c.index, c.description)) for c in board.components), read["descriptions"]))  # 位号可能重复，不能拿它当键
    instead = dict((found - expected).elements())
    differ += [f"{designator} 的描述是 {description!r}，客户端读到 {instead.get(designator, '')!r}" for designator, description in (expected - found).elements()]
    chinese = sum(1 for t in read["strings"] + [d for _, d in read["descriptions"]] if any("\u4e00" <= ch <= "\u9fff" for ch in t))
    fuller = sum(1 for c in board.components if descriptions.get(c.index, c.description) != c.description)
    details = {"strings": len(read["strings"]), "descriptions": len(read["descriptions"]), "chinese": chinese, "differ": len(differ), "from_schematic": fuller}
    if differ:
        return Check("texts", "文字", "fail", f"{len(differ)} 处文字不同", details, differ[:10])
    also = f"；有 {fuller} 条描述原理图上写得与 PcbDoc 不同，照原理图的" if fuller else ""
    return Check("texts", "文字", "pass", f"板上文字 {len(read['strings'])} 条、器件描述 {len(read['descriptions'])} 条逐字一致" + (f"，含中文 {chinese} 条" if chinese else "") + also, details)


def touching_nets(source: Source) -> set[frozenset[str]]:
    """原设计里本来就碰在一起的网络，例如倒 F 天线接地的一端、用铜皮做的网络连接点。"""
    found = set()
    for layer in (l.id for l in source.board.layers if not l.plane):
        items = [p for p in source.primitives(layer) if p.net]
        if items:
            shapes = np.array([p.shape for p in items], dtype=object)
            found |= {frozenset((items[a].net, items[b].net)) for a, b in zip(*STRtree(shapes).query(shapes, predicate="intersects")) if items[a].net != items[b].net}
    return found


VIOLATIONS = {"Safe Spacing": "间距", "Other Spacing": "孔间距", "Track Error": "线宽", "Via Size": "过孔大小", "Differential Pair Error": "差分对", "No Connection": "未连接", "Net Length Range": "线长", "Net Length Tolerance": "等长"}


def _unconnected(found: list[tuple[str | None, str]], opened: list[str] | None) -> str:
    """客户端报的“未连接”说的是什么，说不清的返回空的。found 是每一条的网络和对象种类；opened 是原设计里就没有全部连通的网络，和原设计不一样的板子不给。

    客户端每条只给一个对象：没有和同网络其余部分连上的那个。网络在原设计里连通、又没有报它的焊盘的，报的就是没有接到焊盘的铜；照着形状另外数过，
    C3、X14、X64、X73 上这样的铜，个数和客户端报的正好一样。从铜皮看焊盘都连着、客户端却报了焊盘的，是有的接法它没有认出来：
    铜皮没有盖到焊盘的中心（D35），或者中间隔着没有网络的过孔（V18）。这种网络里也可能有没接到焊盘的铜（X69），不再细分。
    """
    if not found or opened is None or any("Pad" in kind and not net for net, kind in found):
        return ""
    pads = {net for net, kind in found if "Pad" in kind}
    apart, odd = [n for n, _ in found if n in opened], [n for n, _ in found if n not in opened and n in pads]
    loose = [{"Track": "走线", "Arc": "走线", "Via": "过孔"}.get(kind, "铜皮") for net, kind in found if net not in opened and net not in pads]
    parts = []
    for nets, why in ((apart, "原设计里就没有全部连通"), (odd, "那里有客户端没有认出来的接法")):
        if nets:
            names = sorted(set(nets))
            parts.append((len(nets), f"在 {'、'.join(names[:3])} {f'等 {len(names)} 个网络' if len(names) > 3 else ''}上，{why}"))
    if loose:
        parts.append((len(loose), "是没有接到焊盘的" + "、".join(k for k in ("铜皮", "走线", "过孔") if k in loose) + "，原设计就有"))
    told = f"报的 {len(found)} 条未连接" + ("" if opened else "不是断线：每个网络的焊盘都连着")
    if len(parts) == 1:
        return told + ("" if opened else "，它们") + parts[0][1]
    return told + ("，" if opened else "。") + "；".join(f"{n} 条{what}" for n, what in parts)


def _check_drc(documents, drc: list, known: set[frozenset[str]] = frozenset(), opened: list[str] | None = None) -> Check:
    """客户端 DRC 里两个不同网络的铜相碰。known：原设计里本来就碰在一起的网络，不算。opened 见 _unconnected。

    没有网络的铜碰到焊盘不算，天线、异形焊盘本来就这样画。间距、线宽等违规不在这里判断：原设计里也可能有。
    """
    pcb = next(d for d in documents if d.doc_type == "PCB")
    names = {r.body["parentId"]: r.body["value"] for r in pcb.records if r.type == "ATTR" and r.body and r.body.get("key") == "Designator"}
    pours = {r.id: r.body.get("netName") for r in pcb.records if r.type == "POUR" and r.body}
    net, label = {}, {}
    for r in pcb.records:
        if r.type == "PAD_NET":
            _, component, number, local = json.loads(r.id)
            net[component + local], label[component + local] = r.body["padNet"], f"{names.get(component, '?')}.{number}"
        elif r.type == "LAYER_FILL":
            for f in r.body["fill"]:
                net[f["id"]], label[f["id"]] = f["netName"], "内电层铜皮"
        elif r.type == "POURED" and r.body:  # 灌出来的铜皮各有各的编号，网络写在 POUR 上
            for f in r.body["pourFill"]:
                net[f["id"]], label[f["id"]] = pours.get(json.loads(r.id)[1]), "铺铜"
        elif r.body and "netName" in r.body:
            net[r.id], label[r.id] = r.body["netName"], {"FILL": "铜皮", "VIA": "过孔", "PAD": "焊盘"}.get(r.type, "走线")
    touching = [(a, b) for kind, a, a_type, b, b_type, gap in drc
                if kind == "Safe Spacing" and gap is not None and gap <= 1e-6 and "Prohibited Region" not in (a_type, b_type) and net.get(a) and net.get(b) and net[a] != net[b]]
    shorts = [f"{label.get(a, a)}（{net[a]}）与 {label.get(b, b)}（{net[b]}）相碰" for a, b in touching if frozenset((net[a], net[b])) not in known]
    others = Counter("器件间距" if kind == "Other Spacing" and "Device" in (a_type, b_type) else VIOLATIONS.get(kind, "其他") for kind, _, a_type, _, b_type, _ in drc)
    details, designed = {"shorts": len(shorts), "designed": len(touching) - len(shorts), "violations": dict(others.most_common())}, len(touching) - len(shorts)
    if shorts:
        return Check("drc", "短路", "fail", f"客户端 DRC 报不同网络的铜相碰 {len(shorts)} 处", details, shorts[:10])
    also = f"；另有 {designed} 处，原设计里这两个网络本来就碰在一起，不算" if designed else ""
    if told := _unconnected([(net.get(a), a_type) for kind, a, a_type, *_ in drc if kind == "No Connection"], opened):
        also += f"。{told}"
        del others["未连接"]
    also += "。" if told else "；"
    also += "按工程里的规则，另报了 " + "、".join(f"{k} {n} 条" for k, n in others.most_common()) + "，原设计里可能就有，没有逐条核对" if others else "没有报别的违规"
    also += "。器件间距两边的量法不同：客户端按封装里全部图形的外框量，机械层上的占位框也算，Altium 按三维模型，所以会多报" if others["器件间距"] else ""
    return Check("drc", "短路", "pass", f"客户端 DRC 没有报不同网络的铜相碰{also}", details)


def _check_round_trip(before: dict, after: dict) -> Check:
    moved = before["moved"]
    old, new = {c[0]: c for c in before["comps"]}, {c[0]: c for c in after["comps"]}
    old_pads, new_pads = {p[0]: p for p in before["pads"]}, {p[0]: p for p in after["pads"]}
    shift = {(round(new_pads[k][2] - p[2], 1), round(new_pads[k][3] - p[3], 1), new_pads[k][4] == p[4]) for k, p in old_pads.items() if p[5] == moved and k in new_pads}
    others = [c[1] for k, c in old.items() if k != moved and new.get(k) != c] + [k for k, p in old_pads.items() if p[5] != moved and new_pads.get(k) != p]
    name = old[moved][1]
    if not others and len(old) == len(new) and moved in new and abs(new[moved][2] - old[moved][2] - eda.MOVE) < 0.01 and shift <= {(float(eda.MOVE), 0.0, True)}:
        return Check("round_trip", "保存重开", "pass", f"在工程的副本里把 {name} 移动 {eda.MOVE} mil，保存、关闭、重新打开，只有它变了", {"component": name})
    return Check("round_trip", "保存重开", "fail", f"在工程的副本里移动 {name} 后保存重开，结果不对", {"component": name}, [f"{o} 也变了" for o in others[:10]])


# ---- 制造文件 ----


def _check_drills(reference: list, exported: list, against: str, precision: float = 0.0, repeated: int = 0, stack: tuple[int, ...] = (), borrowed: int = 0) -> Check:
    """逐孔一一配对。槽孔用两个端点比，方向不分先后。precision：参照的坐标位数少时，容差至少放到这么多。

    repeated：客户端导出的孔里完全重合的个数。stack：各铜层的编号，用来说明盲孔、埋孔钻的是第几层到第几层。
    borrowed：原厂文件里没有钻孔文件、改用 PcbDoc 读取结果的盲孔、埋孔个数。
    """
    limit, wide = max(DRILL_TOLERANCE, precision), max(DIAMETER_TOLERANCE, precision)
    near: dict[tuple, list[int]] = defaultdict(list)
    for k, h in enumerate(exported):
        near[(round(h.start[0], 1), round(h.start[1], 1))].append(k)
    used, unmatched, worst = set(), [], 0.0
    for h in reference:
        cells = [(round(h.start[0] + i / 10, 1), round(h.start[1] + j / 10, 1)) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        best = None
        for k in (k for cell in cells for k in near.get(cell, []) if k not in used):
            other = exported[k]
            distance = max(math.dist(h.start, other.start), math.dist(h.end, other.end))
            if distance <= limit and abs(other.diameter - h.diameter) <= wide and (other.plated, other.layers) == (h.plated, h.layers) and (best is None or distance < best[0]):
                best = (distance, k)
        if best is None:
            unmatched.append(h)
        else:
            used.add(best[1])
            worst = max(worst, best[0])
    extra = [h for k, h in enumerate(exported) if k not in used]
    slots, blind = sum(1 for h in reference if h.start != h.end), sum(1 for h in reference if h.layers)
    twice = f"；另有 {repeated} 个孔与别的孔完全重合（原设计里两个焊盘叠在一起），客户端会重复输出，下单前请板厂合并" if repeated else ""
    twice += f"；其中 {borrowed} 个盲孔、埋孔，原厂没有给钻孔文件，是与 PcbDoc 的读取结果比的" if borrowed else ""
    details = {"repeated": repeated, "expected": len(reference), "exported": len(exported), "matched": len(used), "slots": slots, "blind": blind, "worst_mm": round(worst, 5), "mismatch": len(unmatched) + len(extra)}
    depth = lambda h: f"，从第 {stack.index(h.layers[0]) + 1} 层到第 {stack.index(h.layers[-1]) + 1} 层" if h.layers else ""
    text = lambda h: f"({h.start[0]:.3f}, {h.start[1]:.3f}) 直径 {h.diameter:.3f} mm {'金属化' if h.plated else '非金属化'}{depth(h)}"
    if unmatched or extra:
        return Check("drills", "钻孔", "fail", f"{against.strip()} {len(reference)} 个孔，客户端 {len(exported)} 个，对上 {len(used)} 个{twice}", details,
                     [f"客户端缺：{text(h)}" for h in unmatched[:5]] + [f"客户端多：{text(h)}" for h in extra[:5]])
    special = "、".join([f"{slots} 个槽孔"] * bool(slots) + [f"{blind} 个盲孔、埋孔"] * bool(blind))
    same = "位置、孔径、金属化、钻的是哪几层都一致" if blind else "位置、孔径、金属化都一致"
    return Check("drills", "钻孔", "pass", f"{len(reference)} 个孔" + (f"（含 {special}）" if special else "") + f"与{against}逐个对上，{same}{twice}", details)


def _summary(key: str, title: str, results: list[LayerResult], against: str, absent: list[str] = ()) -> Check:
    count, gone = sum(len(r.differences) for r in results), [r.info.title for r in results if r.info.title in absent]
    compared = "、".join(f"{n} 层与{what}" for n, what in ((len(results) - len(gone), against), (len(gone), " PcbDoc 的读取结果")) if n) + "相减" + (f"（原厂文件里没有{'、'.join(gone)}）" if gone else "")
    tolerance = f"{results[0].info.tolerance * 1000:.0f} µm" if results else ""
    details = {"layers": len(results), "differences": count, "deviation_mm2": round(sum(r.deviation for r in results), 3), "reference_mm2": round(sum(r.reference.area for r in results), 3)}
    if not results:
        return Check(key, title, "pass", "这几层没有图形，原厂文件里也没有", details)
    extra = []
    corners, texts = sum(r.corners for r in results), sum(r.text_area for r in results)
    if corners:
        extra.append(f"客户端把直角开窗的四角做成圆角，有 {corners} 处，不算差异")
    if texts >= 0.005:
        extra.append(f"文字的字体不同，笔画差 {texts:.2f} mm²，不算差异")
    if drilled := sum(r.drilled for r in results):
        extra.append(f"有 {drilled} 处整个在孔里，会被钻掉，不算差异")
    if (clipped := sum(r.clipped for r in results)) >= 0.005:
        extra.append(f"压在焊盘、过孔和开窗上的丝印，客户端导出时会剪掉，共 {clipped:.2f} mm²")
    tail = "；" + "；".join(extra) if extra else ""
    if count:
        return Check(key, title, "fail", f"{compared}，超出 {tolerance} 的有 {count} 处{tail}", details,
                     [f"{r.info.title}：{len(r.differences)} 处，共 {sum(d.area for d in r.differences):.3f} mm²" for r in results if r.differences][:10])
    return Check(key, title, "pass", f"{compared}，没有超出 {tolerance} 的差别{tail}", details)


def _check_connectivity(board: Board, r: ConnectivityReport, against: str) -> Check:
    name = lambda k: (board.components[board.pads[k].component].designator if board.pads[k].component is not None else "自由焊盘") + "." + board.pads[k].name
    details = {"pads": r.pads, "broken": len(r.broken), "merged": len(r.merged), "open_nets": r.open_nets, "shorted_nets": r.shorted}
    if r.same:
        text = f"只看铜皮和孔重新连一遍，{r.pads} 个焊盘的连通关系与{against}完全相同"
        text += "，没有不同网络连在一起" if not r.shorted else f"；有 {len(r.shorted)} 处不同网络连在一起，原设计就是这样"
        text += f"；{'、'.join(r.open_nets[:5])} 没有全部连通，原设计就是这样" if r.open_nets else "，每个网络都连通"
        return Check("connectivity", "连通性", "pass", text, details)
    net = lambda k: board.net_name(board.pads[k].net) or "没有网络的焊盘"
    joined_now = lambda a, b: f"{net(a)} 与 {net(b)} 连在一起了，例如 {name(a)} 与 {name(b)}" if net(a) != net(b) else f"{net(a)} 的 {name(a)} 与 {name(b)} 本来是断开的，现在连上了"
    return Check("connectivity", "连通性", "fail", f"断开 {len(r.broken)} 组，多连 {len(r.merged)} 组", details,
                 [f"{net(a)} 的 {name(a)} 与 {name(b)} 断开了" for a, b in r.broken[:5]] + [joined_now(a, b) for a, b in r.merged[:5]])


def _skipped(reason: str, required: set[str]) -> list[Check]:
    titles = {"format": "格式校验", "netlist": "网表和引脚", "schematic": "原理图", "sync": "原理图与 PCB", "drills": "钻孔", "outline": "板框", "copper": "铜层", "openings": "阻焊和锡膏开窗", "connectivity": "连通性"}
    return [Check(key, title, "skip", reason) for key, title in titles.items() if key in required]


def choose_reference(board: Board, fab: Path | FabSet | None, source: Source | None = None) -> tuple[str, str, PrecheckReport | None, object]:
    """有原厂制造文件、而且与 PcbDoc 是同一版本，或者只有零星几处不同，才拿它作参照。"""
    if fab is None:
        return "pcbdoc", "没有原厂制造文件，参照由 PcbDoc 的读取结果推出", None, None
    known = isinstance(fab, FabSet)
    sources = fab.sources if known else load_sources(fab, Path(board.path).stem)
    if sources.from_easyeda:
        return "pcbdoc", "给出的制造文件是嘉立创EDA 导出的，不是 Altium 的原厂文件，拿它作参照等于自己证明自己，改用 PcbDoc 的读取结果", None, None
    report = fab.report if known else precheck(board, sources, source)
    if report.verdict == "fail":
        return "pcbdoc", "原厂制造文件" + (f" {fab.path.name} " if known else "") + "与从 PcbDoc 读出来的对不上，不能作参照，改用 PcbDoc 的读取结果", report, None
    if report.verdict == "skip" or report.gerber_offset is None or sources.top is None or sources.bottom is None:
        return "pcbdoc", "原厂制造文件不齐，不能作参照，改用 PcbDoc 的读取结果", report, None
    made = f"（由 {sources.software} 输出）" if sources.software else ""
    trifles = sum(len(layer.trifles) for layer in report.artwork.layers.values())
    also = f"；另有 {trifles} 处每处不到 0.001 mm² 的差别，小到不影响制造，不算" if trifles else ""
    letters = sum(len(layer.letters) for layer in report.artwork.layers.values())
    also += f"；有 {letters} 处只是字的笔画差一点，不到字高的 3%，不算" if letters else ""
    if report.verdict == "close":
        return "fab", f"原厂制造文件{made}与 PcbDoc 是同一块板子，以它为准；有几处与从 PcbDoc 读出来的不同，那几处以 PcbDoc 的读取结果为准，要人确认{also}", report, sources
    return "fab", f"原厂制造文件{made}与 PcbDoc 是同一版本，以它为准{also}", report, sources


def _gaps(board: Board, report: PrecheckReport, source: Source) -> list[dict]:
    """原厂文件与从 PcbDoc 读出来的不同的地方，坐标与界面上显示的相同。"""
    found = []
    for layer, d in sorted(report.artwork.differences("copper", "plane", "solder", "paste", "silk"), key=lambda t: -t[1].area):
        at, near = d.shape.representative_point(), source.locate(layer.info.altium, d.shape, 2)
        owners = [getattr(getattr(board, p.kind, None)[p.index], "component", None) for p in near if p.kind != "planes"]
        found.append({"title": layer.info.title, "at_mm": shown_at(board, at.x, at.y), "area_mm2": round(d.area, 4),
                      "side": "fab" if d.side == "missing" else "pcbdoc", "near": "、".join(p.label for p in near),
                      "part": next((board.components[k].designator for k in owners if k is not None), "")})
    drills = next(c for c in report.checks if c.key == "drills")
    return [{"title": f"钻孔：{e}", "at_mm": None, "area_mm2": None, "side": "both", "near": "", "part": ""} for e in (drills.examples if drills.status == "fail" else [])] + found


def verify(board: Board, source: Path, project: Path, *, fab: Path | FabSet | None = None, client: eda.Client | None = None, notes: list[dict] | None = None,
           converted: bool | None = None, exported: Path | None = None, schematic: SchematicReport | None = None, progress: Callable[[str], None] = lambda text: None) -> Certificate:
    """核对 project。client 为 None 时只能做不需要客户端的部分，结论为没有验完。

    converted：工程是不是迁证转换的；不给时看有没有 notes（转换说明），别的工具转换的没有。
    exported：把客户端导出的制造文件放到这个目录；不给时用完就删。
    schematic：原来的原理图；工程里没有原理图的，说明为什么没有。
    """
    index, pcb = project_files(project)
    documents = eprj3.loads(pcb.read_text(encoding="utf-8"))
    artwork = fab.source if isinstance(fab, FabSet) else Source(board)
    kind, why, report, sources = choose_reference(board, fab, artwork)
    cert = Certificate(board, source, project, kind, why, fab.path if isinstance(fab, FabSet) else fab, report, client.version if client else "", notes=notes, schematic=schematic)
    if kind == "fab" and report.verdict == "close":
        cert.gaps = _gaps(board, report, artwork)
    if client is None:
        cert.checks = _skipped("没有客户端，没有做", cert.required)
        return cert
    with eda.workspace() as folder:
        temp = Path(folder)
        converted = notes is not None if converted is None else converted
        rebuild = any(l.plane for l in board.layers) or any(r.type == "POUR" for d in documents if d.doc_type == "PCB" for r in d.records)

        def on_a_copy(name: str, work: Callable, *more):
            """在工程的副本里做。隐藏窗口崩溃或者卡住时换一份新的副本再做一次：原来那份可能只存了一半。"""
            for attempt in range(1, ATTEMPTS + 1):
                copy = temp / f"{name}{attempt}" / project.name
                shutil.copytree(project, copy)
                try:
                    return work(client, copy / index.name, *more)
                except eda.WindowGone:
                    if attempt == ATTEMPTS:
                        raise
                    progress("嘉立创EDA 的隐藏窗口崩溃或者卡住了，再试一次")

        progress("客户端打开工程、读回、导出")
        with ThreadPoolExecutor(2) as pool:
            reading = pool.submit(on_a_copy, "read", eda.read_and_export, rebuild, _system_fonts(documents))
            editing = pool.submit(on_a_copy, "edit", eda.move_save_reopen)
            drawing = pool.submit(on_a_copy, "sheets", eda.read_schematic) if schematic and schematic.design else None
            cert.checks.append(_check_format([client.validate(pcb), *(client.validate(p) | {"file": p.name} for p in sorted((project / "sch").rglob("*.e*")))], converted))
            read = reading.result()
            try:
                trip = _check_round_trip(*editing.result())
            except eda.ClientError as exc:
                trip = Check("round_trip", "保存重开", "fail", "在工程的副本里移动一个器件后保存重开，没有完成", {}, [str(exc)])
            if drawing:
                _check_drawing(cert, board, drawing)
        found = find_pads(board, read)
        motions = find_motions(board, found)
        cert.checks += [_check_counts(documents, read), _check_groups(board, read["groups"], documents), _check_pins(board, read, motions), _check_texts(board, documents, read, schematic.design.descriptions if schematic and schematic.design else {}), trip]
        progress("逐层比对")
        files = eda.unpack(read["gerber"], exported or temp / "gerber")
        again = read["rebuilt"] or {}
        rebuilt = eda.unpack(again["gerber"], temp / "rebuilt") if "gerber" in again else None
        if "error" in again:
            cert.checks.append(Check("planes", "重建内电层", "fail", "在客户端里重灌内电层和铺铜，没有做成", {}, [again["error"]]))
        _compare_files(cert, artwork, files, rebuilt, sources, motions, moved_pads(board, found, motions))
        same = all(c.status == "pass" for c in cert.checks if c.key in ("netlist", "copper", "connectivity"))
        cert.checks.append(_check_drc(documents, read["drc"], touching_nets(artwork), cert.connectivity.open_nets if same else None))
        cert.exported = exported
        if kind != "fab" and (exported or (project.parent / "gerber").is_dir()):
            cert.reference_note += "。与工程放在一起的 gerber 文件夹是这份工程自己导出的，不能当参照"
    order = ["format", "counts", "netlist", "groups", "schematic", "sync", "parts", "connectivity", "copper", "openings", "drills", "outline", "silk", "planes", "repour", "texts", "drc", "round_trip"]
    cert.checks.sort(key=lambda c: order.index(c.key))
    return cert


def _check_drawing(cert: Certificate, board: Board, reading) -> None:
    """原理图的两项，图上写着立创商城编号的再加一项。客户端没有读出来的，不影响 PCB 的核对。"""
    design = cert.schematic.design
    try:
        read = reading.result()
    except eda.ClientError as exc:
        cert.checks += [Check(key, title, "fail", "在客户端里读原理图，没有做成", {}, [str(exc)]) for key, title in (("schematic", "原理图"), ("sync", "原理图与 PCB"))]
        return
    sheet = check_schematic(design, board, read)
    sync, reminders = check_sync(design, board, read)
    cert.checks += [sheet, sync]
    cert.schematic.facts = {k: sheet.details[k] for k in ("components", "pins", "parameters") if k in sheet.details}
    if reminders:
        cert.notes = [*(cert.notes or []), *reminders]
    if cert.schematic.catalogue is None:
        return
    now = {c["props"].get("Designator", ""): str(c["props"].get("Supplier Part") or "") for c in json.loads(read["netlist"])["components"].values()} if read["netlist"] else None
    filling = cert.schematic.filling
    cert.schematic.unnumbered = sum(len(n.designators) for n in needs_of(board, design, now).needs)
    if (report := check_parts(board, design, cert.schematic.catalogue, now)) or filling:
        cert.schematic.parts = report = report or PartsReport(0)
        cert.checks.append(report.to_check(filling))


def _compare_files(cert: Certificate, source: Source, exported: Path, rebuilt: Path | None, fab_sources, motions: dict[int, Motion], places: dict[int, tuple[float, float]]) -> None:
    """客户端导出的制造文件与参照比对。"""
    board, against_fab = cert.board, cert.reference == "fab"
    against = "原厂文件" if against_fab else " PcbDoc "
    client_sources = load_sources(exported)
    offset, drill_offset = align(board, client_sources)
    offset = offset or board.origin
    ours = gerber_files(client_sources, board)
    fab = cert.precheck.artwork if against_fab else None
    theirs, slack = (fab.layers, fab.slack) if fab else ({}, 0.0)
    reference, client = {}, {}
    empty = set()  # 哪里都没有图形、原厂文件里也没有的层，不能算“与原厂文件比过”
    for info in layer_list(board):
        copper = info.kind in ("copper", "plane")
        if info.altium in theirs:
            reference[info.altium] = fab.patched(info.altium, source)
        else:
            reference[info.altium] = source.artwork(info.altium)
            if against_fab and not reference[info.altium].is_empty:
                cert.absent.append(info.title)
        client[info.altium] = gerber_shape(*ours[info.altium], board, offset, copper) if info.altium in ours else Polygon()  # 没有图形的层，客户端不导出文件
        if against_fab and info.altium not in theirs and reference[info.altium].is_empty and client[info.altium].is_empty:
            empty.add(info.altium)
        clip = source.silk_clip(info.altium, client[{33: 37, 34: 38}[info.altium]]) if info.kind == "silk" else None
        result = compare_layer(info, reference[info.altium], client[info.altium], source.texts(info.altium), clip, slack if info.altium in theirs else 0.0,
                               source.square_corners(info.altium) if info.kind in ("solder", "paste") else None)
        if copper:
            kept = [d for d in result.differences if not source.drilled(info.altium, d.shape)]
            result.differences, result.drilled = kept, len(result.differences) - len(kept)
        explain(result, source, info.altium in theirs, motions)
        cert.layers.append(result)
    compared = lambda key, title, *kinds: _summary(key, title, [r for r in cert.layers if r.info.kind in kinds and r.info.altium not in empty], against, cert.absent)
    cert.checks += [compared("copper", "铜层", "copper", "plane"), compared("openings", "阻焊和锡膏开窗", "solder", "paste")]
    client_holes, repeated = unique_holes(holes_from_drills(board, client_sources, drill_offset or offset))
    holes, precision = unique_holes(holes_from_board(board))[0], 0.0
    from_fab, unseen = against_fab and bool(fab_sources.drills), 0
    if from_fab:
        unseen = cert.precheck.checks[0].details.get("not_compared", 0)
        precision = max(0.6 * mm(max(d.step, d.tool_step)) for d in fab_sources.drills)
        holes = settled_holes(unique_holes(holes_from_drills(board, fab_sources, cert.precheck.drill_offset or cert.precheck.gerber_offset))[0], holes, precision)
    if against_fab and (unseen or not from_fab):
        cert.absent.append("部分盲孔、埋孔" if from_fab else "钻孔")
    if cert.borrowed:
        cert.reference_note += f"；原厂文件里没有{'、'.join(cert.borrowed)}，改用 PcbDoc 的读取结果"
    cert.checks.append(_check_drills(holes, client_holes, against if from_fab else " PcbDoc ", precision, repeated, tuple(l.id for l in board.layers), unseen))
    cert.checks.append(_check_outline(cert, exported, offset))
    cert.checks.append(compared("silk", "丝印图形", "silk"))
    ids = [l.id for l in board.layers]
    copper = {k: client[k] for k in ids}
    now = connect(board, copper, client_holes, places)
    cert.connectivity = compare_connectivity(board, connect(board, {k: reference[k] for k in ids}, holes, slack=slack), now)
    cert.checks.append(_check_connectivity(board, cert.connectivity, against))
    if rebuilt is not None:
        files = gerber_files(rebuilt, board)
        again = {k: gerber_shape(*files[k], board, offset) if k in files else Polygon() for k in ids}
        if any(l.plane for l in board.layers):
            cert.checks.append(_check_rebuilt(cert, again, reference, holes))
        cert.checks.append(_check_repour(cert, now, connect(board, again, client_holes, places), copper, again))


def _check_outline(cert: Certificate, exported: Path, offset) -> Check:
    """客户端轮廓层里画的线，与 PcbDoc 的板框和板内开槽逐条对照。"""
    wanted = board_contours(cert.board)
    if wanted[0][1].is_empty:
        return Check("outline", "板框", "skip", "PcbDoc 没有板框")
    text = next(((n, d.decode("latin-1")) for n, d in _iter_files(exported) if n.upper().endswith(".GKO")), None)
    lost, extra, leaking, worst = compare_contours(wanted, gerber_lines(text[1], text[0], offset) if text else LineString())
    size = lambda g: f"{g.bounds[2] - g.bounds[0]:.2f} × {g.bounds[3] - g.bounds[1]:.2f} mm"
    place = lambda g: "({}, {})".format(*cert.point(g.centroid.x, g.centroid.y))
    details = {"contours": len(wanted), "cutouts": len(wanted) - 1, "missing": len(lost), "extra": len(extra), "open": len(leaking), "worst_mm": round(worst, 5)}
    if lost or extra or leaking:
        found = [f"{len(lost)} 个没有对上"] * bool(lost) + [f"多出 {len(extra)} 处线"] * bool(extra) + [f"{len(leaking)} 个没有围拢"] * bool(leaking)
        examples = [f"{name}没有对上：中心 {place(shape)}，{size(shape)}" for name, shape in lost] + [f"{name}没有围拢" for name in leaking] + [f"客户端多出来的线：{place(line)} 附近，{size(line)}" for line in extra]
        return Check("outline", "板框", "fail", f"板框和板内开槽共 {len(wanted)} 个轮廓，" + "，".join(found), details, examples[:10])
    box = wanted[0][1].bounds
    return Check("outline", "板框", "pass", f"板框 {box[2] - box[0]:.2f} × {box[3] - box[1]:.2f} mm" + (f"，连同 {len(wanted) - 1} 处板内开槽" if len(wanted) > 1 else "") + "，形状一致", details)


def _changes(before: dict, after: dict, total: float) -> list[tuple[int, float, float, float]]:
    """重灌以后铜皮变化大的地方，从大到小：(层, x, y, 多出多少 mm²)。小板子上 1% 就算大，大板子上 20 mm² 就算。"""
    enough = max(2.0, min(20.0, total / 100))
    found = [(k, *part.representative_point().coords[0], sign * part.area) for k in after for sign, shape in ((1, after[k].difference(before[k])), (-1, before[k].difference(after[k])))
             for part in polygons_in(shape.buffer(-0.05).buffer(0.05)) if part.area >= enough]
    return sorted(found, key=lambda f: -abs(f[3]))


def _check_repour(cert: Certificate, now: Connectivity, then: Connectivity, before: dict, after: dict) -> Check:
    """把铺铜和内电层全部重灌以后，连通关系变不变。用户改了板子就要重灌，铜皮由客户端按自己的办法重新算，不比形状。
    只比重灌前后：灌之前就断开、连错的，已经在“连通性”里说过了（29 号的官方导入）。

    断开的不算差异：交到用户手上的工程是原样的，重灌以后客户端的 DRC 也会报“未连接”。记进转换说明，让用户心里有数。
    多数不是规则没有带全，就是原设计的铺铜本来就旧了，在 Altium 里重灌也会断。连到别的网络上才算没通过。
    铜皮变化大的地方也记下来：加测时靠它查出了没有带对的禁止区和铺铜外框。
    """
    board, r = cert.board, compare_connectivity(cert.board, now, then)
    broken = split_off(now, then)
    net = lambda k: board.net_name(board.pads[k].net)
    shorts = [(a, b) for a, b in r.merged if net(a) and net(b) and net(a) != net(b)]
    name = lambda k: (board.components[board.pads[k].component].designator if board.pads[k].component is not None else "自由焊盘") + "." + board.pads[k].name
    total, moved = sum(before[k].area for k in after), sum(before[k].symmetric_difference(after[k]).area for k in after)
    details = {"broken": len(broken), "shorts": len(shorts), "changed_mm2": round(moved, 2), "copper_mm2": round(total, 2)}
    size = f"铜皮的出入占 {moved / total:.1%}" if total else "没有铜皮"
    places = [] if shorts or not total else _changes(before, after, total)
    if places:
        size += f"，大的有 {len(places)} 处"
        details["places"] = [{"layer": k, "at_mm": cert.point(x, y), "area_mm2": round(area, 1)} for k, x, y, area in places[:50]]
        necks = any(area > 0 for *_, area in places) and any(q.settings.get("REMOVENECKS") == "TRUE" for q in board.polygons)
        cert.notes = [*(cert.notes or []), {"note": "重新灌铜以后铜皮变化大的地方，灌完要看一眼" + ("。多出来的多半是原来嫌太窄没有灌的，重灌之前在铺铜属性里打开“制造优化”会接近一些" if necks else ""), "count": len(places), "effect": PENDING,
                                            "objects": [["copper", [k, x, y, area]] for k, x, y, area in places[:50]]}]
    if shorts:
        return Check("repour", "重灌铺铜", "fail", f"在客户端里把铺铜全部重灌一遍，有 {len(shorts)} 处不同网络连在一起了", details, [f"{net(a)} 与 {net(b)} 连在一起了，例如 {name(a)} 与 {name(b)}" for a, b in shorts[:5]])
    if broken:
        cert.notes = [*(cert.notes or []), {"note": "重新灌铜以后会断开的连接，灌完要在客户端里补上", "count": len(broken), "effect": PENDING, "objects": [["pads", k] for k in dict.fromkeys(k for pair in broken for k in pair)][:200]}]
        return Check("repour", "重灌铺铜", "pass", f"在客户端里把铺铜全部重灌一遍，没有短路，{size}；有 {len(broken)} 处会断开，见转换说明", details)
    return Check("repour", "重灌铺铜", "pass", f"在客户端里把铺铜全部重灌一遍，连通关系不变，{size}", details)


def _check_rebuilt(cert: Certificate, after: dict, reference: dict, holes: list) -> Check:
    """在客户端里重建内电层以后，原来接在上面的孔是不是都还接着。客户端按自己的规则重建，所以不比形状。"""
    total, lost, examples = 0, 0, []
    for layer in (l for l in cert.board.layers if l.plane):
        here = [h for h in holes if h.passes(layer.id)]
        before, now = joined(reference[layer.id], here), joined(after[layer.id], here)
        gone = [h for h, a, b in zip(here, before, now) if a and not b]
        total, lost = total + sum(before), lost + len(gone)
        examples += [f"{layer.name}：({cert.point(*h.start)[0]}, {cert.point(*h.start)[1]}) 处的孔断开了" for h in gone[:3]]
    if lost:
        return Check("planes", "重建内电层", "fail", f"在客户端里重建内电层后，{total} 处连接断开了 {lost} 处", {"joined": total, "lost": lost}, examples[:10])
    return Check("planes", "重建内电层", "pass", f"在客户端里重建内电层后，原来接着的 {total} 处连接都还在", {"joined": total, "lost": 0})
