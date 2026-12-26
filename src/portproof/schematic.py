"""一个工程的全部原理图：哪些图、怎样一层套一层，以及每个引脚接在哪个网络上。

网络照 Altium 的办法算：导线的端点碰到别的导线、引脚、端口就算连上，交叉要有结点才连；同一张图里同名的网络标签和电源是一个网络；
图与图之间靠电源、端口和图纸入口，具体怎么连由工程的 HierarchyMode 决定。算得对不对，拿 PcbDoc 里 Altium 自己存的网络核对。
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from .ir import Board
from .schdoc import Part, Point, Sheet, SheetSymbol, Text, Wire, read_schdoc

AUTOMATIC, FLAT, HIERARCHICAL, GLOBAL, STRICT = range(5)  # HierarchyMode


class SchematicError(ValueError):
    """工程里没有原理图，或者对不上。"""


@dataclass
class Page:
    """一张图用在工程里的一处。同一个文件被几个图纸符号引用时，每处各算一页。"""

    sheet: Sheet
    path: str = ""  # 从顶层走到这里经过的图纸符号，写法与 PcbDoc 里的相同：\\EFBXKIVJ
    parent: Page | None = None
    symbol: SheetSymbol | None = None  # 代表这一页的图纸符号，在 parent 上
    channel: int | None = None  # 重复通道里的第几个


@dataclass
class Schematic:
    pages: list[Page]
    mode: int
    parameters: dict[str, str] = field(default_factory=dict)  # 工程的参数
    missing: list[str] = field(default_factory=list)  # 工程或图纸符号里写着、却找不到的文件


# ---- 工程文件 ----


def _sections(text: str) -> dict[str, dict[str, str]]:
    """INI 格式。名字里可以有等号以外的任何字符，所以不用 configparser。"""
    found, current = {}, {}
    for line in text.splitlines():
        if line.startswith("[") and line.rstrip().endswith("]"):
            current = found.setdefault(line.strip()[1:-1], {})
        elif "=" in line:
            key, _, value = line.partition("=")
            current.setdefault(key.strip(), value.strip())
    return found


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gbk", "replace")


def open_project(project: Path) -> Schematic:
    """.PrjPcb 里登记的原理图。"""
    sections = _sections(_read_text(project))
    design = sections.get("Design", {})
    listed = [s["DocumentPath"] for name, s in sections.items() if re.fullmatch(r"Document\d+", name) and s.get("DocumentPath", "").lower().endswith(".schdoc")]
    parameters = {s["Name"].lower(): s.get("Value", "") for name, s in sections.items() if re.fullmatch(r"Parameter\d+", name) and "Name" in s}
    files = [project.parent.joinpath(*PureWindowsPath(d).parts) for d in listed]
    return arrange(files, int(design.get("HierarchyMode", 0) or 0), parameters)


def listed_boards(project: Path) -> set[str]:
    """.PrjPcb 里登记的 PcbDoc，只要文件名，小写。"""
    return {PureWindowsPath(s["DocumentPath"]).name.lower() for s in _sections(_read_text(project)).values() if s.get("DocumentPath", "").lower().endswith(".pcbdoc")}


def arrange(files: list[Path], mode: int = AUTOMATIC, parameters: dict[str, str] | None = None) -> Schematic:
    """把几张图按图纸符号排成一层套一层，顶层在前，下面的紧跟着它。"""
    sheets, missing = {}, []
    for path in files:
        if path.is_file():
            sheets.setdefault(path.name.lower(), read_schdoc(path))
        else:
            missing.append(path.name)
    if not sheets:
        raise SchematicError("没有找到原理图")
    stems = {Path(name).stem: name for name in sheets}

    def target(symbol: SheetSymbol) -> str:
        """图纸符号指的是哪个文件。老图里写的扩展名可能还是 .sch。"""
        name = PureWindowsPath(symbol.file.text).name.lower() if symbol.file else ""
        return name if name in sheets else stems.get(PureWindowsPath(name).stem, name)

    used = {target(symbol) for sheet in sheets.values() for symbol in sheet.symbols}
    pages: list[Page] = []

    def add(sheet: Sheet, path: str, parent: Page | None, symbol: SheetSymbol | None, above: tuple[str, ...], channel: int | None = None) -> None:
        page = Page(sheet, path, parent, symbol, channel)
        pages.append(page)
        for child in sheet.symbols:
            name = target(child)
            if name in sheets and name not in above:
                for k in channels(child):
                    add(sheets[name], f"{path}\\{'' if k is None else k}{child.unique_id}", page, child, (*above, name), k)
            elif name and name not in sheets:
                missing.append(child.file.text)

    for name, sheet in sheets.items():
        if name not in used:
            add(sheet, "", None, None, (name,))
    if not pages:
        raise SchematicError("原理图互相套着，没有顶层")
    if mode == AUTOMATIC:
        mode = HIERARCHICAL if any(s.entries for page in pages for s in page.sheet.symbols) else FLAT if any(page.sheet.ports for page in pages) else GLOBAL
    return Schematic(pages, mode, parameters or {}, list(dict.fromkeys(missing)))


def channels(symbol: SheetSymbol) -> list[int | None]:
    """图纸符号的名称写成 Repeat(LED,1,8) 的，这张图用八次，PcbDoc 的路径里在编号前面加上序号：\\3YUJTSJBD。"""
    found = re.fullmatch(r"\s*Repeat\s*\([^,]*,\s*(\d+)\s*,\s*(\d+)\s*\)\s*", symbol.name.text if symbol.name else "", re.IGNORECASE)
    return list(range(int(found[1]), min(int(found[2]), int(found[1]) + 999) + 1)) if found else [None]


def members(name: str) -> list[str]:
    """总线名展开：D[0..3] → D0、D1、D2、D3。不是总线的返回空。"""
    found = re.fullmatch(r"(.*)\[\s*(\d+)\s*\.\.\s*(\d+)\s*\](.*)", name)
    if not found:
        return []
    first, last = int(found[2]), int(found[3])
    if abs(last - first) > 1023:
        return []
    return [f"{found[1]}{k}{found[4]}" for k in range(first, last + (1 if last >= first else -1), 1 if last >= first else -1)]


# ---- 网络 ----


class _Union:
    def __init__(self) -> None:
        self.parent: dict = {}

    def find(self, item):
        parent = self.parent.setdefault(item, item)
        while parent != self.parent[parent]:
            self.parent[parent] = self.parent[self.parent[parent]]
            parent = self.parent[parent]
        self.parent[item] = parent
        return parent

    def join(self, a, b) -> None:
        self.parent[self.find(a)] = self.find(b)


_SCALE = 100_000  # 坐标的小数部分以十万分之一为单位，乘上它就都是整数


def grid(p: Point) -> tuple[int, int]:
    """坐标换成整数，才能准确地比。"""
    return round(p[0] * _SCALE), round(p[1] * _SCALE)


def on_segment(p: tuple[int, int], a: tuple[int, int], b: tuple[int, int]) -> bool:
    """p 在线段 ab 上，端点也算。"""
    return (min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= p[1] <= max(a[1], b[1])
            and (b[0] - a[0]) * (p[1] - a[1]) == (b[1] - a[1]) * (p[0] - a[0]))


class Segments:
    """一张图上的导线，按位置分格，查一个点碰到哪几根。"""

    CELL = 100 * _SCALE

    def __init__(self, wires: list[Wire]) -> None:
        self.cells: dict[tuple[int, int], list] = defaultdict(list)
        for wire in wires:
            corners = [grid(p) for p in wire.points]
            for a, b in zip(corners, corners[1:]):
                for i in range(min(a[0], b[0]) // self.CELL, max(a[0], b[0]) // self.CELL + 1):
                    for j in range(min(a[1], b[1]) // self.CELL, max(a[1], b[1]) // self.CELL + 1):
                        self.cells[i, j].append((wire.index, a, b))

    def at(self, p: tuple[int, int]) -> list[int]:
        return list(dict.fromkeys(index for index, a, b in self.cells.get((p[0] // self.CELL, p[1] // self.CELL), ()) if on_segment(p, a, b)))


@dataclass
class Netlist:
    """pins：(第几页, 引脚记录的编号) → 网络；wires：(第几页, 导线) → 网络。网络用一个编号代表，names 是它在图上的各个名字。"""

    pins: dict[tuple[int, int], int]
    wires: dict[tuple[int, int], int]
    names: dict[int, list[str]]
    others: dict[tuple[int, str, int], int] = field(default_factory=dict)  # (第几页, "power"、"port"、"label"……, 记录) → 网络


class Bundles:
    """一张图上的总线。连着的总线算一束，端口和图纸入口接在上面，靠总线上的标签知道每一根在这张图里叫什么。"""

    def __init__(self, sheet: Sheet) -> None:
        self.sheet, union, segments = sheet, _Union(), Segments(sheet.buses)
        for bus in sheet.buses:
            for point in (bus.points[0], bus.points[-1]):
                for index in segments.at(grid(point)):
                    union.join(bus.index, index)
        for point in sheet.junctions:
            on = segments.at(grid(point))
            for index in on[1:]:
                union.join(on[0], index)
        self.at = lambda points: next((union.find(index) for p in points for index in segments.at(grid(p))[:1]), None)
        self.of = lambda bus: union.find(bus.index)
        self.labels: dict[int, list[Text]] = defaultdict(list)
        for label in sheet.labels:
            if members(label.text) and (bundle := self.at([(label.x, label.y)])) is not None:
                self.labels[bundle].append(label)

    def names(self, name: str, points) -> list[str]:
        """叫 name 的端口或入口，里面的每一根在这张图上的网络名。总线上标签的名字不同的，按次序对应。"""
        own, labels = members(name), [members(label.text) for label in self.labels.get(self.at(points), ())]
        if any({n.lower() for n in own} <= {n.lower() for n in found} for found in labels):
            return own
        return next((found for found in labels if len(found) == len(own)), own)

    def channel(self, name: str, points, k: int, first: int) -> str:
        """接到 Repeat(name) 上的总线里，第 k 个通道用的那一根。"""
        for label in self.labels.get(self.at(points), ()):
            found = members(label.text)
            if f"{name}{k}".lower() not in {n.lower() for n in found} and 0 <= k - first < len(found):
                return found[k - first]
        return f"{name}{k}"


_REPEAT = re.compile(r"\s*Repeat\s*\((.*)\)\s*", re.IGNORECASE)  # 图纸入口写成 Repeat(名称)：每个通道各接总线里的一根


def netlist(schematic: Schematic) -> Netlist:
    union, names = _Union(), defaultdict(list)
    mode = schematic.mode
    bundles = [Bundles(page.sheet) for page in schematic.pages]
    for number, page in enumerate(schematic.pages):
        sheet, here = page.sheet, lambda kind, index: (number, kind, index)
        segments = Segments(sheet.wires)
        spots: dict[tuple[int, int], list] = defaultdict(list)  # 会接线的点上有什么

        def touch(node, point: Point) -> None:
            spots[grid(point)].append(node)

        for wire in sheet.wires:
            union.find(here("wire", wire.index))
            for end in (wire.points[0], wire.points[-1]):
                touch(here("wire", wire.index), end)
        for part in sheet.parts:
            for pin in part.pins:
                node = here("pin", pin.index)
                union.find(node)
                if not pin.by_name:
                    touch(node, pin.end)
                    continue
                union.join(node, here("name", pin.net.lower()))  # 和放了一个电源端口一样
                if mode != STRICT:
                    union.join(node, ("power", pin.net.lower()))
                if mode == GLOBAL:
                    union.join(node, ("global", pin.net.lower()))
                names[node].append(pin.net)
        on_bus = {label.index for found in bundles[number].labels.values() for label in found}
        labels = [label for label in sheet.labels if label.text and label.index not in on_bus]
        for label in labels:
            touch(here("label", label.index), (label.x, label.y))
        for power in sheet.powers:
            touch(here("power", power.index), (power.x, power.y))
        for port in sheet.ports:
            for end in port.ends:
                touch(here("port", port.index), end)
        for symbol in sheet.symbols:
            for entry in symbol.entries:
                touch(here("entry", entry.index), (entry.x, entry.y))
        for point, nodes in spots.items():
            on = [here("wire", index) for index in segments.at(point)]
            for node in (*nodes[1:], *on):
                union.join(nodes[0], node)
        for point in sheet.junctions:
            on = segments.at(grid(point))
            for index in on[1:]:
                union.join(here("wire", on[0]), here("wire", index))

        # 名字相同的连在一起
        for label in labels:
            node, name = here("label", label.index), label.text.lower()
            union.join(node, here("name", name))
            if mode == GLOBAL:
                union.join(node, ("global", name))
            names[node].append(label.text)
        for power in sheet.powers:
            node, name = here("power", power.index), power.net.lower()
            union.join(node, here("name", name))
            if mode != STRICT and not power.off_sheet:
                union.join(node, ("power", name))
            elif power.off_sheet:
                union.join(node, ("off sheet", name))
            if mode == GLOBAL:
                union.join(node, ("global", name))
            names[node].append(power.net)
        for port in sheet.ports:
            node, name, above = here("port", port.index), port.name.lower(), []
            if mode in (HIERARCHICAL, STRICT) and page.symbol is not None:
                parent = next(k for k, p in enumerate(schematic.pages) if p is page.parent)
                above = [(parent, entry) for entry in page.symbol.entries]
            if members(port.name):  # 总线：里面的每一根分别相连
                for k, (own, local) in enumerate(zip(members(port.name), bundles[number].names(port.name, port.ends))):
                    union.join(here("name", local.lower()), (number, "member", port.index, k))
                    if not above:
                        union.join(here("name", local.lower()), ("global", own.lower()))
                    for parent, entry in above:
                        if entry.name.lower() == name:
                            union.join(here("name", local.lower()), (parent, "name", bundles[parent].names(entry.name, [(entry.x, entry.y)])[k].lower()))
                continue
            for parent, entry in above:
                if entry.name.lower() == name:
                    union.join(node, (parent, "entry", entry.index))
                elif page.channel is not None and (found := _REPEAT.fullmatch(entry.name)) and found[1].strip().lower() == name:
                    union.join(node, (parent, "name", bundles[parent].channel(found[1].strip(), [(entry.x, entry.y)], page.channel, channels(page.symbol)[0]).lower()))
            if not above:
                union.join(node, ("global", name))
            union.join(node, here("port name", name))
            names[node].append(port.name)
    roots: dict = {}
    number_of = lambda node: roots.setdefault(union.find(node), len(roots))
    pins = {(node[0], node[2]): number_of(node) for node in list(union.parent) if len(node) == 3 and node[1] == "pin"}
    wires = {(node[0], node[2]): number_of(node) for node in list(union.parent) if len(node) == 3 and node[1] == "wire"}
    called: dict[int, list[str]] = defaultdict(list)
    for node, found in names.items():
        called[number_of(node)] += [n for n in found if n not in called[number_of(node)]]
    others = {node: number_of(node) for node in list(union.parent) if len(node) == 3 and isinstance(node[2], int) and node[1] not in ("pin", "wire")}
    return Netlist(pins, wires, dict(called), others)


# ---- 与 PcbDoc 对照 ----


@dataclass
class Unit:
    page: int
    part: Part


def components(schematic: Schematic) -> list[list[Unit]]:
    """图上的器件，每个是它的全部部件。多部件的器件（例如引脚很多的芯片）可以分在几张图上，靠位号归到一起。"""
    groups: dict[tuple, list[Unit]] = defaultdict(list)
    for number, page in enumerate(schematic.pages):
        for part in page.sheet.parts:
            called = part.designator.text if part.designator else ""
            groups[("whole", called) if part.count > 1 and called and not called.endswith("?") else (number, part.index)].append(Unit(number, part))
    found = []
    for units in groups.values():
        by_number = defaultdict(list)
        for unit in units:
            by_number[unit.part.number].append(unit)
        if max(map(len, by_number.values())) == 1:
            found.append(units)
        else:  # 同一个部件出现了几次：是同一张图用了几次，每一次各是一套
            by_path = defaultdict(list)
            for unit in units:
                by_path[unit.page].append(unit)
            found += by_path.values()
    return found


@dataclass
class Match:
    """原理图和 PcbDoc 逐个引脚对照的结果。引脚写成 (位号, 引脚号)。"""

    component: dict[tuple[int, int], int]  # (第几页, 器件记录) → PcbDoc 里的第几个器件
    matched: int  # 两边都有的引脚
    different: list[tuple[str, str]]  # 接的不一样
    only_schematic: list[tuple[str, str]]
    only_board: list[tuple[str, str]]
    names: dict[int, str]  # 原理图上的网络 → PcbDoc 里的网络名
    designators: dict[int, str]  # PcbDoc 里的第几个器件 → 板上的位号


def match(schematic: Schematic, nets: Netlist, board: Board) -> Match:
    """器件靠原理图上的编号对应，不看位号：两边的位号可能没有同步。网络不看名字，只看连着的是不是同一批引脚。
    很老的 PcbDoc 里没有存编号，那样的器件才按位号对应。"""
    by_id = {c.source_id.split("@")[0]: c for c in board.components if c.source_id}  # @ 后面是装配变体的名字
    name_of = lambda c: c.source_designator or c.designator
    called = Counter(map(name_of, board.components))
    by_name = {name_of(c): c for c in board.components if not c.source_id and name_of(c) and called[name_of(c)] == 1}
    pads: dict[tuple[int, str], int | None] = {}
    for pad in board.pads:
        if pad.component is not None and pad.name:
            pads.setdefault((pad.component, pad.name), pad.net)
    component, ours, theirs, only_schematic = {}, {}, {}, []
    for units in components(schematic):
        # 几个部件分在几张图上的，PcbDoc 里记的是第一个部件那张图的路径，加上最后一个部件的编号（C3 的 U3）
        places, ids = {schematic.pages[u.page].path for u in units}, {u.part.unique_id for u in units}
        found = next((c for place in places for one in ids if (c := by_id.get(f"{place}\\{one}"))), None)
        if found is None and by_name and units[0].part.designator:
            found = by_name.get(units[0].part.designator.text)
        for unit in units:
            if found:
                component[unit.page, unit.part.index] = found.index
            for pin in unit.part.pins:
                if found and (found.index, pin.number) in pads:
                    key = found.designator, pin.number
                    ours[key], theirs[key] = nets.pins[unit.page, pin.index], pads[found.index, pin.number]
                else:
                    only_schematic.append((unit.part.designator.text if unit.part.designator else "", pin.number))
    left, right = defaultdict(set), defaultdict(set)
    for key, net in ours.items():
        left[net].add(key)
    for key, net in theirs.items():
        right[net if net is not None else key].add(key)
    different = sorted(key for key in ours if left[ours[key]] != right[theirs[key] if theirs[key] is not None else key])
    only_board = sorted((board.components[c].designator, name) for c, name in pads if (board.components[c].designator, name) not in theirs)
    votes: dict[int, Counter] = defaultdict(Counter)
    for key, net in ours.items():
        if theirs[key] is not None:
            votes[net][board.net_name(theirs[key])] += 1
    return Match(component, len(ours), different, sorted(only_schematic), only_board, {net: count.most_common(1)[0][0] for net, count in votes.items()},
                 {c.index: c.designator for c in board.components})


@dataclass
class Design:
    """一块板子的原理图：读出来的图，算出来的网表，以及和 PcbDoc 对照的结果。"""

    schematic: Schematic
    nets: Netlist
    match: Match
    project: Path | None = None  # 取自哪个 .PrjPcb；散放的 .SchDoc 没有

    @classmethod
    def of(cls, schematic: Schematic, board: Board, project: Path | None = None) -> "Design":
        nets = netlist(schematic)
        return cls(schematic, nets, match(schematic, nets, board), project)

    @property
    def files(self) -> list[Path]:
        return list(dict.fromkeys(Path(page.sheet.path) for page in self.schematic.pages))

    @property
    def unread(self) -> dict[int, int]:
        """没有读的记录：类型 → 条数。"""
        total: Counter = Counter()
        for sheet in {id(page.sheet): page.sheet for page in self.schematic.pages}.values():
            total.update(sheet.unread)
        return dict(total)

    def fits(self, board: Board) -> bool:
        """是不是这块板子的原理图。板上来自原理图的器件，至少一半要在图上找得到。"""
        known = sum(1 for c in board.components if c.source_id)
        found = len(set(self.match.component.values()))
        if known:
            return found * 2 >= known and found > 0
        return found * 2 >= len(board.components) and found > 0 and len(self.match.different) * 5 <= self.match.matched  # 只靠位号对应的，接法也要大致相同

    def designator(self, number: int, part: Part) -> str:
        """位号照图上的。同一张图用了几次的，图上的位号会重复，用 PCB 上的；板上没有的加上第几次。"""
        called, pages = part.designator.text if part.designator else "", self.schematic.pages
        same = [k for k, page in enumerate(pages) if page.sheet is pages[number].sheet]
        if len(same) == 1:
            return called
        comp = self.match.component.get((number, part.index))
        return self.match.designators[comp] if comp is not None else f"{called}_{same.index(number) + 1}"

    @property
    def descriptions(self) -> dict[int, str]:
        """PcbDoc 里的第几个器件 → 原理图上的描述。两边不同时照原理图的写：PcbDoc 里的在竖线处被截断（C3 的 L1），而且更新 PCB 时本来就会改成图上的。"""
        parts = {(number, part.index): part.description for number, page in enumerate(self.schematic.pages) for part in page.sheet.parts}
        return {comp: parts[key] for key, comp in reversed(self.match.component.items()) if parts[key]}

    def parameter(self, number: int, name: str) -> str | None:
        """标题栏、参数里引用的 =名称：先看图页自己的，再看工程的，最后是 Altium 自动算的几个。"""
        name, sheet, schematic = name.lower(), self.schematic.pages[number].sheet, self.schematic
        for found in (sheet.parameters.get(name), schematic.parameters.get(name)):
            if found not in (None, "*") and re.sub(r"^=\s*", "=", found.lower()) != f"={name}":  # 图页的参数写着 =自己 的，意思是用工程的
                return found
        automatic = {"sheetnumber": str(number + 1), "sheettotal": str(len(schematic.pages)), "documentname": Path(sheet.path).name, "documentfullpathandname": Path(sheet.path).name,
                     "projectname": schematic.parameters.get("projectname") or (self.project.name if self.project else None)}
        return automatic.get(name) or ("" if name in sheet.parameters else None)

    def value(self, number: int, part: Part, text: str) -> str:
        """器件参数的值。=Value 这样的，换成同一个器件的参数。"""
        return resolve(text, lambda name: next((p.text for p in part.parameters if p.name.lower() == name.lower()), None) or self.parameter(number, name))


def resolve(text: str, lookup, depth: int = 8) -> str:
    """=参数名 换成参数的值，=A + B 这样拼起来的也认。lookup 找不到返回 None，那就照原样显示。参数互相引用、绕成一圈的也照原样。"""
    if not text.startswith("=") or not depth:
        return text
    parts = []
    for piece in re.findall(r"'[^']*'|[^+]+", text[1:]):
        piece = piece.strip()
        if piece[:1] == "'":
            parts.append(piece[1:-1])
        elif piece:
            value = lookup(piece)
            if value is None:
                return text
            parts.append(resolve(value, lookup, depth - 1))
    return "".join(parts)


def related(files: list[Path], board: Board) -> list[Path]:
    """散放着的 .SchDoc 里哪些是这块板子的：图上有板子用到的器件，以及引用它们、被它们引用的。"""
    wanted = {c.source_id.split("@")[0].rsplit("\\", 1)[-1] for c in board.components if c.source_id}
    if not wanted:
        return files
    sheets = {path: read_schdoc(path) for path in files}
    name = lambda text: PureWindowsPath(text).stem.lower()
    calls = {path: {name(s.file.text) for s in sheet.symbols if s.file} for path, sheet in sheets.items()}
    chosen = {path for path, sheet in sheets.items() if any(part.unique_id in wanted for part in sheet.parts)}
    while more := {p for p in files if p not in chosen and (any(name(c.name) in calls[p] for c in chosen) or any(name(p.name) in calls[c] for c in chosen))}:
        chosen |= more
    return [p for p in files if p in chosen]
