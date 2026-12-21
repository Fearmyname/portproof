"""中间表示（IR）：读取器的输出，也是后续映射器、校验器的输入。

坐标和尺寸保留 Altium 内部单位（1/10000 mil，约 2.54 nm）的整数，读取阶段不做舍入；
需要毫米时用 mm() 换算。坐标系与 Altium 相同：Y 轴向上。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

UNITS_PER_MIL = 10_000
UNITS_PER_INCH = 1000 * UNITS_PER_MIL
MM_PER_UNIT = 0.0254 / UNITS_PER_MIL

TOP_LAYER = 1
BOTTOM_LAYER = 32
MULTI_LAYER = 74

_LAYER_NAMES = {
    1: "Top Layer",
    32: "Bottom Layer",
    33: "Top Overlay",
    34: "Bottom Overlay",
    35: "Top Paste",
    36: "Bottom Paste",
    37: "Top Solder",
    38: "Bottom Solder",
    55: "Drill Guide",
    56: "Keep-Out Layer",
    73: "Drill Drawing",
    74: "Multi-Layer",
}


def mm(value: float) -> float:
    """内部单位换算为毫米。"""
    return value * MM_PER_UNIT


def from_mm(value: float) -> int:
    """毫米换算为内部单位。"""
    return round(value / MM_PER_UNIT)


def from_inch(value: float) -> int:
    """英寸换算为内部单位。"""
    return round(value * UNITS_PER_INCH)


def is_copper(layer_id: int) -> bool:
    """1–32 为信号层，39–54 为内电层。"""
    return 1 <= layer_id <= 32 or 39 <= layer_id <= 54


def is_plane(layer_id: int) -> bool:
    """39–54 为负片内电层（Internal Plane 1–16）。"""
    return 39 <= layer_id <= 54


def default_layer_name(layer_id: int) -> str:
    """Altium 层编号的默认名称；工程里自定义的名称以 Board6 为准。"""
    if layer_id in _LAYER_NAMES:
        return _LAYER_NAMES[layer_id]
    if 2 <= layer_id <= 31:
        return f"Mid-Layer {layer_id - 1}"
    if is_plane(layer_id):
        return f"Internal Plane {layer_id - 38}"
    if 57 <= layer_id <= 72:
        return f"Mechanical {layer_id - 56}"
    return f"Layer {layer_id}"


def natural_key(text: str) -> list:
    """自然排序键：R2 排在 R10 前面。"""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


@dataclass(frozen=True)
class Layer:
    id: int
    name: str
    plane: bool  # True：负片内电层
    copper_thickness: int


@dataclass(frozen=True)
class Vertex:
    """板框顶点。arc 为 True 时该顶点带一段圆弧（圆心、半径、起止角）。

    圆弧与相邻顶点如何连接，留到写入器阶段用原厂 Gerber 核对后再确定。
    """

    x: int
    y: int
    arc: bool = False
    cx: int = 0
    cy: int = 0
    radius: int = 0
    start_angle: float = 0.0
    end_angle: float = 0.0


@dataclass(frozen=True)
class Net:
    index: int
    name: str


@dataclass(frozen=True)
class Component:
    index: int
    designator: str
    footprint: str
    layer: str  # "TOP" 或 "BOTTOM"
    x: int
    y: int
    rotation: float
    description: str = ""
    footprint_description: str = ""
    library_reference: str = ""


@dataclass(frozen=True)
class Pad:
    index: int
    name: str
    component: int | None
    net: int | None
    layer: int  # 74 = Multi-Layer（通孔焊盘）
    x: int
    y: int
    size_top: tuple[int, int]
    shape_top: int
    hole: int
    plated: bool
    rotation: float


@dataclass(frozen=True)
class Via:
    index: int
    net: int | None
    x: int
    y: int
    diameter: int
    hole: int
    layer_start: int
    layer_end: int


@dataclass(frozen=True)
class Track:
    index: int
    net: int | None
    layer: int
    component: int | None
    polygon: int | None
    x1: int
    y1: int
    x2: int
    y2: int
    width: int
    plane_border: bool = False  # 内电层边界线：铺铜索引为 0xFFFE，只出现在内电层上


@dataclass(frozen=True)
class Arc:
    index: int
    net: int | None
    layer: int
    component: int | None
    polygon: int | None
    cx: int
    cy: int
    radius: int
    start_angle: float
    end_angle: float
    width: int
    plane_border: bool = False  # 同 Track.plane_border


@dataclass(frozen=True)
class Text:
    index: int
    layer: int
    component: int | None
    x: int
    y: int
    height: int
    rotation: float
    text: str
    is_designator: bool
    is_comment: bool
    source: str  # "unicode"：取自 WideStrings6；"legacy"：8 位副本按代码页解码
    legacy_lossy: bool  # 8 位副本与 UTF-16 副本不一致（例如 Ω 被写成 O）


@dataclass(frozen=True)
class StorageInfo:
    """一个存储区的记录条数：declared 来自 Header 流，parsed 是实际分帧得到的条数。"""

    name: str
    declared: int | None
    parsed: int | None  # None：该存储区暂不解析，或分帧失败

    @property
    def consistent(self) -> bool | None:
        if self.parsed is None or self.declared is None:
            return None
        return self.parsed == self.declared


# Board.counts() 里只统计条数、尚未转成 IR 的存储区
COUNTED_STORAGES = {
    "fills": "Fills6",
    "regions": "Regions6",
    "polygons": "Polygons6",
    "rules": "Rules6",
    "classes": "Classes6",
    "differential_pairs": "DifferentialPairs6",
}


@dataclass
class Board:
    path: str
    format_version: str
    codepage: str
    codepage_source: str  # "given" 指定 / "detected" 自动判定 / "default" 无证据时的默认值
    layers: list[Layer]
    outline: list[Vertex]
    nets: list[Net]
    components: list[Component]
    pads: list[Pad]
    vias: list[Via]
    tracks: list[Track]
    arcs: list[Arc]
    texts: list[Text]
    storages: list[StorageInfo]
    unicode_props: int  # 取自 Unicode 副本（UNICODE__ 或 %UTF8%）的属性值个数
    lossy_props: int  # 其中 8 位副本与 Unicode 副本不一致的个数
    warnings: list[str] = field(default_factory=list)

    def storage_count(self, name: str) -> int | None:
        for info in self.storages:
            if info.name.upper() == name.upper():
                return info.parsed
        return None

    def net_name(self, index: int | None) -> str | None:
        return None if index is None else self.nets[index].name

    def _pins(self) -> dict[tuple[str, str], set[str | None]]:
        pins: dict[tuple[str, str], set[str | None]] = {}
        for pad in self.pads:
            if pad.component is None:
                continue  # 不属于器件的自由焊盘不进网表
            key = (self.components[pad.component].designator, pad.name)
            pins.setdefault(key, set()).add(self.net_name(pad.net))
        return pins

    def pad_netlist(self) -> dict[tuple[str, str], str | None]:
        """焊盘级网表：(位号, 焊盘号) → 网络名，未连接为 None。

        同一器件里同名的多个焊盘（如散热焊盘分成几块）网络一致时合并为一个引脚；
        网络不一致的引脚见 pin_conflicts()，这里取名称排序后的第一个。
        """
        netlist = {}
        for key, nets in self._pins().items():
            named = sorted(n for n in nets if n is not None)
            netlist[key] = named[0] if named else None
        return dict(sorted(netlist.items(), key=lambda kv: (natural_key(kv[0][0]), natural_key(kv[0][1]))))

    def pin_conflicts(self) -> dict[tuple[str, str], list[str | None]]:
        """同一位号、同一焊盘号却连到不同网络的引脚。"""
        return {
            key: sorted(nets, key=lambda n: (n is None, n or ""))
            for key, nets in self._pins().items()
            if len(nets) > 1
        }

    def counts(self) -> dict[str, int]:
        counts = {
            "nets": len(self.nets),
            "components": len(self.components),
            "pads": len(self.pads),
            "through_hole_pads": sum(1 for p in self.pads if p.hole > 0),
            "pins": len(self._pins()),
            "vias": len(self.vias),
            "tracks": len(self.tracks),
            "arcs": len(self.arcs),
            "texts": len(self.texts),
        }
        for key, storage in COUNTED_STORAGES.items():
            counts[key] = self.storage_count(storage) or 0
        return counts

    def strings(self) -> list[str]:
        """全部已解码的文本：图元文字，以及器件的位号、封装、描述等字段。"""
        out = [t.text for t in self.texts]
        for c in self.components:
            out += [c.designator, c.footprint, c.description, c.footprint_description, c.library_reference]
        out += [n.name for n in self.nets]
        return [s for s in out if s]

    def summary(self) -> dict:
        """便于输出 JSON 的摘要，不含逐个图元。"""
        xs = [v.x for v in self.outline]
        ys = [v.y for v in self.outline]
        netlist = self.pad_netlist()
        checked = [s for s in self.storages if s.consistent is not None]
        return {
            "file": self.path,
            "format_version": self.format_version,
            "copper_layers": [{"id": l.id, "name": l.name, "plane": l.plane} for l in self.layers],
            "outline": {
                "vertices": len(self.outline),
                "bbox_mm": [round(mm(max(xs) - min(xs)), 3), round(mm(max(ys) - min(ys)), 3)] if xs else None,
            },
            "counts": self.counts(),
            "pins": {
                "total": len(netlist),
                "unconnected": sum(1 for n in netlist.values() if n is None),
                "conflicts": len(self.pin_conflicts()),
            },
            "text_encoding": {
                "codepage": self.codepage,
                "codepage_source": self.codepage_source,
                "texts_from_unicode": sum(1 for t in self.texts if t.source == "unicode"),
                "texts_from_legacy": sum(1 for t in self.texts if t.source == "legacy"),
                "texts_lossy_legacy_copy": sum(1 for t in self.texts if t.legacy_lossy),
                "props_from_unicode": self.unicode_props,
                "props_lossy_legacy_copy": self.lossy_props,
            },
            "storages": {
                "checked": len(checked),
                "consistent": sum(1 for s in checked if s.consistent),
                "not_parsed": sum(1 for s in self.storages if s.parsed is None),
                "list": [{"name": s.name, "declared": s.declared, "parsed": s.parsed} for s in self.storages],
            },
            "warnings": list(self.warnings),
        }
