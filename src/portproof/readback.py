"""从写出的 .epcb2 回读焊盘：位号、焊盘号、板上位置和网络。用来自查写入器，不经过客户端。

封装里的焊盘按 writer.Placement 的约定换回板上坐标（底层器件先左右镜像，再旋转、平移）。
这个约定是写入器自己的假设，要等客户端导出的 Gerber 来核对；这里只证明“写出去的东西按同一约定
能还原成原来的板子”，即网表和焊盘位置在写入过程中没有丢失或错位。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

from .eprj3 import Document
from .ir import MULTI_LAYER, TOP_LAYER, UNITS_PER_MIL, Board, natural_key
from .writer import Placement


@dataclass(frozen=True)
class ReadPad:
    designator: str | None  # 自由焊盘为 None
    num: str
    x: float  # mil，板上坐标
    y: float
    net: str | None
    plated: bool
    hole: dict | None


def pads(documents: list[Document]) -> list[ReadPad]:
    footprints = {d.uuid: d for d in documents if d.doc_type == "FOOTPRINT"}
    out: list[ReadPad] = []
    for pcb in (d for d in documents if d.doc_type == "PCB"):
        components = {r.id: r.body for r in pcb.records if r.type == "COMPONENT" and r.body}
        footprint_of, designator_of = {}, {}
        for r in pcb.records:
            if r.type == "ATTR" and r.body and r.body.get("parentId") in components:
                if r.body["key"] == "Footprint":
                    footprint_of[r.body["parentId"]] = footprints[r.body["value"]]
                elif r.body["key"] == "Designator":
                    designator_of[r.body["parentId"]] = r.body["value"]
        nets = {}
        for r in pcb.records:
            if r.type == "PAD_NET" and r.body is not None:
                _, cid, _, local = json.loads(r.id)
                nets[(cid, local)] = r.body.get("padNet") or None
        for cid, comp in components.items():
            place = Placement(comp["x"], comp["y"], comp["angle"], comp["layerId"] == 2)
            for r in footprint_of[cid].records:
                if r.type != "PAD" or not r.body:
                    continue
                x, y = place.to_board(*_hole_or_centre(r.body))
                out.append(ReadPad(designator_of.get(cid), r.body["num"], x, y, nets.get((cid, r.id)), r.body["plated"], r.body["hole"]))
        for r in pcb.records:
            if r.type == "PAD" and r.body:
                b = r.body
                out.append(ReadPad(None, b["num"], *_hole_or_centre(b), b.get("netName") or None, b["plated"], b["hole"]))
    return out


def _hole_or_centre(body: dict) -> tuple[float, float]:
    """通孔焊盘的孔心，贴片焊盘的中心。centerX、centerY 是铜皮的中心，padOffset 从那里指向孔，方向随 padAngle 转。"""
    a = math.radians(body["padAngle"])
    dx, dy = body.get("padOffsetX") or 0, body.get("padOffsetY") or 0
    return body["centerX"] + dx * math.cos(a) - dy * math.sin(a), body["centerY"] + dx * math.sin(a) + dy * math.cos(a)


def pad_netlist(documents: list[Document]) -> dict[tuple[str, str], str | None]:
    """焊盘级网表，规则与 Board.pad_netlist 相同：同一位号、同一焊盘号的多个焊盘合并，取名称排序后的第一个网络。"""
    pins: dict[tuple[str, str], set] = {}
    for p in pads(documents):
        if p.designator is None:
            continue
        pins.setdefault((p.designator, p.num), set()).add(p.net)
    netlist = {}
    for key, nets in pins.items():
        named = sorted(n for n in nets if n is not None)
        netlist[key] = named[0] if named else None
    return dict(sorted(netlist.items(), key=lambda kv: (natural_key(kv[0][0]), natural_key(kv[0][1]))))


@dataclass
class Comparison:
    """回读结果与源文件的对照。"""

    pins: int  # 源文件的引脚数（位号 + 焊盘号）
    pins_read: int
    net_diffs: list[tuple[tuple[str, str], str | None, str | None]] = field(default_factory=list)  # (引脚, 源文件, 回读)
    pads: int = 0
    pads_read: int = 0
    pads_missing: int = 0  # 源文件里有、回读里找不到同位号同编号的焊盘
    worst_offset: float = 0.0  # 焊盘位置的最大偏差，mil

    @property
    def ok(self) -> bool:
        return not self.net_diffs and self.pins == self.pins_read and self.pads == self.pads_read and not self.pads_missing and self.worst_offset < 0.01  # 共用封装时容许差 0.005 mil，见 writer.SAME_TOLERANCE


def compare(board: Board, documents: list[Document]) -> Comparison:
    """回读的焊盘级网表、焊盘数量和位置，与读取器从 PcbDoc 得到的逐项对照。"""
    want, got = board.pad_netlist(board.placed_pads), pad_netlist(documents)
    diffs = [(k, want.get(k), got.get(k)) for k in sorted(set(want) | set(got), key=lambda k: (natural_key(k[0]), natural_key(k[1]))) if want.get(k) != got.get(k)]
    read = pads(documents)
    by_key: dict[tuple, list[ReadPad]] = {}
    for p in read:
        by_key.setdefault((p.designator, p.num), []).append(p)
    missing, worst = 0, 0.0
    for pad in board.placed_pads:
        designator = board.components[pad.component].designator if pad.component is not None else None
        candidates = by_key.get((designator, pad.name), [])
        if not candidates:
            missing += 1
            continue
        x, y = (v / UNITS_PER_MIL for v in ((pad.x, pad.y) if pad.hole > 0 else pad.centre(TOP_LAYER if pad.layer == MULTI_LAYER else pad.layer)))
        worst = max(worst, min(math.hypot(c.x - x, c.y - y) for c in candidates))
    return Comparison(len(want), len(got), diffs, len(board.placed_pads), len(read), missing, worst)
