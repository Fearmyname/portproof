"""嘉立创EDA 专业版 .eprj3 工程的记录格式：读写、编号和引用检查。

.eprj3 是文件夹工程：一个索引文件（<工程名>.eprj3，JSON）加若干源文件。PCB 源文件
pcb/<PCB 名>.epcb2 是一串记录，每条一行：

    {"type":"<类型>","ticket":<逻辑时钟>,"id":"<编号>"}||{<内容>}

记录之间用 "|" 加换行（LF）分隔，最后一条后面没有分隔符。内容为空串表示删除该记录。
文件里依次是若干文档，每个文档以 DOCHEAD 记录开头（DOCHEAD 没有 id）。

这里只管记录本身，Altium 到嘉立创EDA 的映射在 writer.py。格式依据和各来源之间的出入见
docs/eprj3-format.md；最终以客户端的 `lceda-pro format validate` 为准，check() 只是写盘前的自查。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field

from .ir import UNITS_PER_MIL

SEPARATOR = "|\n"
EDIT_VERSION = "2.3.0"  # 官方示例工程里每个 DOCHEAD 都是这个值

_HEX16 = re.compile(r"[0-9a-f]{16}")


class Eprj3Error(ValueError):
    """源文件不能按记录格式解析。"""


@dataclass
class Record:
    type: str
    id: str | None  # DOCHEAD 没有 id
    body: dict | None  # None：内容为空串，即删除标记
    ticket: int | None = None


@dataclass
class Document:
    """一个文档：DOCHEAD 的内容加其后的记录。"""

    head: dict
    records: list[Record] = field(default_factory=list)
    head_ticket: int | None = None
    _seen: tuple[int, int] = field(default=(-1, 0), repr=False, compare=False)  # (算过的记录条数, 其中最大的 ticket)

    @property
    def doc_type(self) -> str:
        return self.head.get("docType", "")

    @property
    def uuid(self) -> str:
        return self.head.get("uuid", "")

    def next_ticket(self) -> int:
        """最大的 ticket 加一。记住上次的结果，只在有人绕过 add() 改了 records 时才重新扫一遍。"""
        if self._seen[0] != len(self.records):
            highest = max((r.ticket for r in self.records if r.ticket is not None), default=0)
            self._seen = len(self.records), max(highest, self.head_ticket or 0)
        return self._seen[1] + 1

    def add(self, type_: str, id_: str, body: dict) -> Record:
        """追加一条记录，ticket 取当前文档里最大的加一。"""
        record = Record(type_, id_, body, self.next_ticket())
        self.records.append(record)
        self._seen = len(self.records), record.ticket
        return record

    def find(self, type_: str) -> list[Record]:
        return [r for r in self.records if r.type == type_]


def new_document(doc_type: str, uuid: str, client: str, ms: int) -> Document:
    """新文档。DOCHEAD 的字段和官方示例一致：docType、client、uuid、updateTime、version、editVersion、user。"""
    head = {
        "docType": doc_type,
        "client": client,
        "uuid": uuid,
        "updateTime": ms,
        "version": str(ms),
        "editVersion": EDIT_VERSION,
        "user": {},
    }
    return Document(head, [], head_ticket=1)


def is_copper(layer: int) -> bool:
    """嘉立创EDA 的铜层编号：1 顶层，2 底层，15–46 内层。"""
    return layer in (1, 2) or 15 <= layer <= 46


def num(value: float, digits: int = 4) -> int | float:
    """写入用的数值：保留 digits 位小数（mil 下 4 位即 Altium 的内部精度），整数写成整数。"""
    rounded = round(float(value), digits)
    if rounded == int(rounded):
        return int(rounded)
    return rounded


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def record_line(record: Record) -> str:
    shell: dict = {"type": record.type}
    if record.ticket is not None:
        shell["ticket"] = record.ticket
    if record.id is not None:
        shell["id"] = record.id
    return _dumps(shell) + "||" + ("" if record.body is None else _dumps(record.body))


def dumps(documents: list[Document]) -> str:
    lines = []
    for doc in documents:
        lines.append(record_line(Record("DOCHEAD", None, doc.head, doc.head_ticket)))
        lines.extend(record_line(r) for r in doc.records)
    return SEPARATOR.join(lines)


def loads(text: str) -> list[Document]:
    """按记录格式解析一个源文件。容忍末尾多一个分隔符或换行。"""
    documents: list[Document] = []
    for n, line in enumerate(text.rstrip("\n").split(SEPARATOR), 1):
        if not line:
            continue
        shell_text, sep, payload = line.partition("||")
        if not sep:
            raise Eprj3Error(f"第 {n} 行没有 '||'")
        if payload.endswith("|"):
            payload = payload[:-1]  # 末行多写的分隔符；JSON 对象总以 } 结尾，不会误删
        try:
            shell = json.loads(shell_text)
            body = json.loads(payload) if payload else None
        except json.JSONDecodeError as exc:
            raise Eprj3Error(f"第 {n} 行不是合法 JSON：{exc}") from exc
        if not isinstance(shell, dict) or "type" not in shell:
            raise Eprj3Error(f"第 {n} 行的外壳没有 type")
        if shell["type"] == "DOCHEAD":
            if not isinstance(body, dict):
                raise Eprj3Error(f"第 {n} 行：DOCHEAD 没有内容")
            documents.append(Document(body, [], shell.get("ticket")))
            continue
        if not documents:
            raise Eprj3Error(f"第 {n} 行：第一个文档前缺少 DOCHEAD")
        documents[-1].records.append(Record(shell["type"], shell.get("id"), body, shell.get("ticket")))
    return documents


class IdMaker:
    """确定性的编号：同一 seed、同一组键总得到同一个编号，重新转换的结果可以直接 diff。"""

    def __init__(self, seed: str) -> None:
        self.seed = seed
        self.used: set[str] = set()

    def _make(self, length: int, parts: tuple) -> str:
        key = "\x00".join(str(p) for p in parts)
        for salt in range(1000):
            digest = hashlib.sha256(f"{self.seed}\x00{key}\x00{salt}".encode()).hexdigest()[:length]
            if digest not in self.used:
                self.used.add(digest)
                return digest
        raise RuntimeError("编号冲突过多")

    def hex16(self, *parts) -> str:
        return self._make(16, parts)

    def hex32(self, *parts) -> str:
        return self._make(32, parts)


def ring_path(points, angle_scale: int = 1) -> list:
    """闭合环的路径：[x0, y0, "L", x1, y1, ..., "ARC", 角度, x, y, ...]，最后回到起点。

    points 的每项是 (x, y, sweep)：sweep 为从这个点到下一个点的圆弧扫过角（度，逆时针为正），
    0 表示直线。连续的直线共用一个 "L"，每段圆弧各写一个 "ARC" 和角度。
    LAYER_FILL 里的角度放大 10 倍（angle_scale=10），这是客户端自己存盘的写法。
    """
    if not points:
        return []
    out: list = [num(points[0][0]), num(points[0][1])]
    mode = None
    n = len(points)
    for k in range(n):
        x, y, sweep = points[(k + 1) % n][0], points[(k + 1) % n][1], points[k][2]
        if sweep:
            out += ["ARC", num(sweep * angle_scale, 6), num(x), num(y)]
            mode = "ARC"
        else:
            if mode != "L":
                out.append("L")
                mode = "L"
            out += [num(x), num(y)]
    return out


def polyline_path(points: list[tuple[float, float]]) -> list:
    """不闭合的折线路径：[x0, y0, "L", x1, y1, ...]。"""
    out: list = [num(points[0][0]), num(points[0][1]), "L"]
    for x, y in points[1:]:
        out += [num(x), num(y)]
    return out


def path_points(path: list) -> list[tuple[float, float]]:
    """路径里出现的各个端点（不展开圆弧），用来做外接矩形之类的粗查。"""
    if not path or isinstance(path[0], str):
        return []
    points = [(path[0], path[1])]
    k, mode = 2, None
    while k < len(path):
        token = path[k]
        if token in ("L", "ARC", "CARC", "C"):
            mode = token
            k += 1
            if mode in ("ARC", "CARC"):
                k += 1  # 角度
            continue
        points.append((path[k], path[k + 1]))
        k += 2
        if mode in ("ARC", "CARC"):
            mode = None
    return points


# ---------------------------------------------------------------- 写盘前自查

# 带网络名、需要指向已有 NET 的记录类型及其字段
_NET_FIELDS = {"LINE": "netName", "ARC": "netName", "VIA": "netName", "PAD": "netName", "FILL": "netName", "POUR": "netName", "POLY": "netName"}


def _net_name(record: Record) -> str | None:
    try:
        key = json.loads(record.id or "")
    except json.JSONDecodeError:
        return None
    return key[1] if isinstance(key, list) and len(key) == 2 and key[0] == "NET" else None


def check(documents: list[Document]) -> list[str]:
    """写盘前的结构与引用自查，返回问题列表（中文）。客户端的 format validate 才是最终裁决。

    查的内容：文档头字段、文档 uuid 唯一、文档内 id 与 ticket 唯一，器件的 Footprint、Device 属性
    指向已有文档，PAD_NET 指向已有器件、已有网络和封装里编号相同的焊盘，FOOTPRINT_NET 指向封装里的图元，
    pinSwapInfo 的键对得上焊盘，图元引用的网络都已定义，有板框，器件的 ticket 小于它的属性的 ticket，
    以及客户端读入时会整条丢弃的退化图元（零长度线、零角度或整圆的圆弧、非正线宽）。
    """
    problems: list[str] = []
    by_uuid: dict[str, Document] = {}
    for n, doc in enumerate(documents, 1):
        where = f"第 {n} 个文档（{doc.doc_type or '?'}）"
        for key in ("docType", "client", "uuid"):
            if not doc.head.get(key):
                problems.append(f"{where}：DOCHEAD 缺少 {key}")
        for key in ("client", "uuid"):
            if doc.head.get(key) and not _HEX16.fullmatch(doc.head[key]):
                problems.append(f"{where}：DOCHEAD.{key} 不是 16 位小写十六进制")
        if doc.uuid in by_uuid:
            problems.append(f"{where}：uuid {doc.uuid} 重复")
        by_uuid[doc.uuid] = doc
        ids, tickets = set(), set()
        for r in doc.records:
            if r.id is None:
                problems.append(f"{where}：{r.type} 记录没有 id")
            elif r.id in ids:
                problems.append(f"{where}：id {r.id} 重复")
            ids.add(r.id)
            if not isinstance(r.ticket, int) or r.ticket <= 0:
                problems.append(f"{where}：{r.type} {r.id} 的 ticket 不是正整数")
            elif r.ticket in tickets:
                problems.append(f"{where}：ticket {r.ticket} 重复")
            tickets.add(r.ticket)
        if doc.doc_type in ("PCB", "FOOTPRINT"):
            problems += _check_geometry(doc, where)

    footprints = {d.uuid: d for d in documents if d.doc_type == "FOOTPRINT"}
    devices = {d.uuid: d for d in documents if d.doc_type == "DEVICE"}
    for doc in devices.values():
        meta = next((r.body for r in doc.records if r.type == "META" and r.body), {})
        fp = (meta.get("attributes") or {}).get("Footprint")
        if fp and fp not in footprints:
            problems.append(f"器件文档 {doc.uuid}：Footprint 指向不存在的封装 {fp}")

    for doc in (d for d in documents if d.doc_type == "PCB"):
        problems += _check_pcb(doc, footprints, devices)
    if not any(d.doc_type == "PCB" for d in documents):
        problems.append("没有 PCB 文档")
    return problems


def text_size(t) -> tuple[float, float, float, float]:
    """文字在客户端里的 (字号, 笔画宽度, 要抬高多少, 要往书写方向挪多少)，单位 mil，使大写字母与原来一样高、底边和起笔对齐。

    客户端 4.1.128 的默认字体，字号 f、笔画宽 s 时，大写字母连笔画高 0.655 f + 0.35 s，底边在锚点上方 0.219 f − 0.22 s。
    Altium 的笔画字体，字高 h 是大写字母笔画中心线的高度，底边在锚点下方半个笔画；TrueType 字体的大写字母高约 0.66 h，底边就在锚点上。
    两边都是用原厂丝印和小试验量出来的。
    """
    h, s = t.height / UNITS_PER_MIL, t.stroke_width / UNITS_PER_MIL
    if t.font_type == 0:
        s = s if s > 0 else h / 10
        f, bottom, start = (h + 0.65 * s) / 0.655, -s / 2, -s / 2
    else:  # 笔画宽度对 TrueType 文字没有意义，C4 里有 10 mm 的
        f = 0.66 * h / 0.69
        s, bottom, start = f / 10, 0.0, 0.0
    return f, s, bottom - (0.219 * f - 0.22 * s), start


def text_anchor(t, size: float, stroke: float, rise: float, start: float) -> tuple[str, float, float]:
    """文字在客户端里的 (对齐方式, 锚点沿书写方向的位置, 锚点往上的位置)，单位 mil，从 Altium 的锚点量起。

    多数文字从锚点写起。放在固定大小的文字框里的，锚点是框的左下角，字按对齐方式摆在框里。客户端每行占的高度正好是字号，
    大写字母的顶边在行顶下方 0.126 f − 0.13 s 处，中线比行的中线高 0.0465 f − 0.045 s（小试验量出来的）。
    """
    column, row = divmod(t.justification - 1, 3)
    if not t.framed or t.justification == 3:
        return "LEFT_BOTTOM", start, rise
    width, height = (v / UNITS_PER_MIL for v in t.box)
    up = (height + 0.126 * size - 0.13 * stroke, height / 2 - 0.0465 * size + 0.045 * stroke, rise)[row]
    return f"{('LEFT', 'CENTER', 'RIGHT')[column]}_{('TOP', 'MIDDLE', 'BOTTOM')[row]}", width * column / 2 + (0.0 if column else start), up


_EXPANSIONS = {"PAD": ("topSolderExpansion", "bottomSolderExpansion", "topPasteExpansion", "bottomPasteExpansion"),
               "VIA": ("topSolderExpansion", "bottomSolderExpansion")}


def _check_geometry(doc: Document, where: str) -> list[str]:
    problems = []
    planes = {r.body.get("layerId") for r in doc.records if r.type == "LAYER" and r.body and r.body.get("layerType") == "PLANE"}
    for r in doc.records:
        b = r.body
        if not b:
            continue
        if r.type == "ARC" and doc.doc_type == "FOOTPRINT":
            problems.append(f"{where}：封装里有 ARC {r.id}，客户端读到它会中断，后面的器件全部丢失")
        elif r.type in _EXPANSIONS and len({b.get(k) is None for k in _EXPANSIONS[r.type]}) > 1:
            problems.append(f"{where}：{r.type} {r.id} 的开窗扩展只写了一部分，客户端会把其余的当成 0 或整条忽略")
        elif r.type in ("LINE", "ARC") and (not is_copper(b.get("layerId", 0)) or b.get("layerId") in planes):
            what = "内电层" if b.get("layerId") in planes else "非铜层"
            problems.append(f"{where}：{r.type} {r.id} 在{what} {b.get('layerId')} 上，客户端会丢弃")
        if r.type == "LINE" and "startX" in b:
            if math.hypot(b["endX"] - b["startX"], b["endY"] - b["startY"]) < 0.1:
                problems.append(f"{where}：LINE {r.id} 长度不足 0.1 mil，客户端会丢弃")
            if b.get("width", 0) <= 0:
                problems.append(f"{where}：LINE {r.id} 线宽不是正数")
        elif r.type == "ARC":
            angle = abs(b.get("angle") or 0)
            if angle < 0.01 or abs(angle - 360) < 0.01 or angle > 360:
                problems.append(f"{where}：ARC {r.id} 角度 {b.get('angle')} 会被客户端丢弃")
            if math.hypot(b["endX"] - b["startX"], b["endY"] - b["startY"]) < 1e-3:
                problems.append(f"{where}：ARC {r.id} 起点与终点重合，客户端会丢弃")
        elif r.type == "REGION" and b.get("width", 0) <= 0:
            problems.append(f"{where}：REGION {r.id} 线宽不是正数，客户端会丢弃")
    return problems


def _check_pcb(doc: Document, footprints: dict[str, Document], devices: dict[str, Document]) -> list[str]:
    where = f"PCB 文档 {doc.uuid}"
    problems = []
    nets = {name for name in (_net_name(r) for r in doc.records if r.type == "NET" and r.body is not None) if name is not None}
    components = {r.id: r for r in doc.records if r.type == "COMPONENT" and r.body}
    footprint_of: dict[str, Document] = {}
    attr_tickets: dict[str, list[int]] = {}
    for r in doc.records:
        if r.type != "ATTR" or not r.body:
            continue
        parent = r.body.get("parentId")
        if parent not in components:
            problems.append(f"{where}：属性 {r.id} 的 parentId {parent} 不是器件")
            continue
        attr_tickets.setdefault(parent, []).append(r.ticket or 0)
        key, value = r.body.get("key"), r.body.get("value")
        if key == "Footprint":
            if value in footprints:
                footprint_of[parent] = footprints[value]
            else:
                problems.append(f"{where}：器件 {parent} 的 Footprint 指向不存在的封装 {value}")
        elif key == "Device" and value not in devices:
            problems.append(f"{where}：器件 {parent} 的 Device 指向不存在的器件文档 {value}")
    for cid, comp in components.items():
        if cid not in footprint_of:
            problems.append(f"{where}：器件 {cid} 没有 Footprint 属性")
            continue
        if any(t <= (comp.ticket or 0) for t in attr_tickets.get(cid, [])):
            problems.append(f"{where}：器件 {cid} 的 ticket 不小于它的属性的 ticket")
        pads = {r.id for r in footprint_of[cid].records if r.type == "PAD"}
        for key in (comp.body.get("pinSwapInfo") or {}):
            if not key.startswith(cid) or key[len(cid):] not in pads:
                problems.append(f"{where}：器件 {cid} 的 pinSwapInfo 键 {key} 对不上封装里的焊盘")
    for r in doc.records:
        if r.type in ("PAD_NET", "FOOTPRINT_NET") and r.body is not None:
            try:
                key = json.loads(r.id or "")
            except json.JSONDecodeError:
                problems.append(f"{where}：{r.type} 的 id 不是 JSON 数组：{r.id}")
                continue
            cid = key[1] if len(key) > 1 else None
            if cid not in components:
                problems.append(f"{where}：{r.type} {r.id} 指向不存在的器件")
                continue
            fp = footprint_of.get(cid)
            local = key[-1]
            target = next((x for x in fp.records if x.id == local), None) if fp else None
            if target is None:
                problems.append(f"{where}：{r.type} {r.id} 指向封装里不存在的图元 {local}")
            elif r.type == "PAD_NET" and (target.type != "PAD" or (target.body or {}).get("num") != key[2]):
                problems.append(f"{where}：PAD_NET {r.id} 的焊盘号与封装里的焊盘不一致")
            net = r.body.get("padNet" if r.type == "PAD_NET" else "net")
            if net and net not in nets:
                problems.append(f"{where}：{r.type} {r.id} 的网络 {net} 没有定义")
        if r.type == "LAYER_FILL" and r.body:
            for name in sorted({f.get("netName") for f in r.body.get("fill", [])} - nets - {"", None}):
                problems.append(f"{where}：LAYER_FILL {r.id} 的网络 {name} 没有定义")
        field_name = _NET_FIELDS.get(r.type)
        if field_name and r.body:
            net = r.body.get(field_name)
            if net and net not in nets:
                problems.append(f"{where}：{r.type} {r.id} 的网络 {net} 没有定义")
    if not any(r.type == "POLY" and (r.body or {}).get("polyType") == "BOARD_OUTLINE" for r in doc.records):
        problems.append(f"{where}：没有板框（polyType 为 BOARD_OUTLINE 的 POLY）")
    return problems
