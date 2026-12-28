"""核对原理图：客户端读出来的器件、参数、引脚和网络，与 SchDoc 逐条对照；再在副本里按原理图更新 PCB，看会不会改动板子。"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .ir import MULTI_LAYER, UNITS_PER_MIL, Board
from .notes import PENDING
from .fill import Filling
from .parts import Catalogue, PartsReport
from .precheck import Check
from .project import sha256
from .schematic import Design, components


@dataclass
class SchematicReport:
    """证书里关于原理图的部分。没有的，trouble 说明是没有迁移还是没有核对，以及原因。"""

    design: Design | None
    trouble: str = ""
    facts: dict = field(default_factory=dict)
    catalogue: Catalogue | None = None  # 到哪里查图上的立创商城编号；None：不核对料号
    parts: PartsReport | None = None  # None：图上没有编号
    filling: Filling | None = None  # 这一次补的料号；None：没有要求补
    unnumbered: int = 0  # 要买、又没有立创商城编号的器件有几个

    @property
    def doubts(self) -> list[tuple[str, str]]:
        """原理图与 PcbDoc 接法不同的引脚。可能是原设计没有同步，也可能是没有读对，要人确认。"""
        return self.design.match.different if self.design else []

    def to_dict(self) -> dict:
        if self.design is None:
            return {"files": [], "project": None, "trouble": self.trouble, **({"filling": self.filling.to_dict()} if self.filling else {})}
        found = self.design.match
        return {"files": [{"file": p.name, "sha256": sha256(p)} for p in self.design.files], "project": self.design.project.name if self.design.project else None, "trouble": "", "pages": len(self.design.schematic.pages),
                **self.facts, "board": {"matched": found.matched, "different": [".".join(p) for p in found.different[:200]], "only_schematic": len(found.only_schematic), "only_board": len(found.only_board)},
                **({"parts": self.parts.to_dict()} if self.parts else {}), **({"filling": self.filling.to_dict()} if self.filling else {}), "unnumbered": self.unnumbered}


def _several(names, limit: int = 5) -> str:
    names = list(dict.fromkeys(names))
    return "、".join(names[:limit]) + (f" 等 {len(names)} 个" if len(names) > limit else "")


@dataclass
class _Expected:
    """图上的一个器件，几个部件合在一起。"""

    designator: str
    aside: bool = False  # 不在板上，也没有封装可用，写成“不转到 PCB”
    pins: dict[str, int] = field(default_factory=dict)  # 引脚号 → 网络
    parameters: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))  # 小写的名称 → 值；几个部件写得不同的，都算


def _expected(design: Design, board: Board) -> dict[tuple, _Expected]:
    """→ {器件: 图上的样子}。键是 PcbDoc 里的第几个器件；板上没有的，用它在图上的位置。"""
    found, footprints = {}, {c.footprint.lower() for c in board.components}
    for units in components(design.schematic):
        first = units[0]
        comp = design.match.component.get((first.page, first.part.index))
        aside = comp is None and (first.part.kind in (1, 2) or not first.part.footprints or first.part.footprints[0].lower() not in footprints)
        one = found.setdefault(("board", comp) if comp is not None else ("sheet", first.page, first.part.index), _Expected(design.designator(first.page, first.part), aside))
        for unit in units:
            for pin in unit.part.pins:
                one.pins[pin.number] = design.nets.pins[unit.page, pin.index]
            seen = set()
            for p in unit.part.parameters:
                name = p.name.strip().lower()
                if name and name not in seen:  # 同名的只有第一个算
                    seen.add(name)
                    one.parameters[name].add(design.value(unit.page, unit.part, p.text))
    return found


def _alone(design: Design) -> set[int]:
    """只接着一个引脚、图上也没有给名字的网络，等于没有连接。空着的引脚、引脚上一小段没有接到别处的导线都是这样：Altium 不给它们网络，
    嘉立创EDA 只要有导线就给一个网络名。两边叫什么不同，不算差异。"""
    return {net for net, count in Counter(design.nets.pins.values()).items() if count == 1 and not design.nets.names.get(net)}


def check_schematic(design: Design, board: Board, read: dict) -> Check:
    """客户端网表里的每个器件、参数、引脚，与 SchDoc 一一对照。

    网络既看名字，也看分组：板上有的网络，名字要和 PcbDoc 里的一样；哪些引脚连在一起，要和图上的一样。
    """
    pages = sum(len(p) for p in read["pages"])
    fatal = [p for p in read["problems"] if p.get("type") == "fatalError"]
    if read["netlist"] is None:
        return Check("schematic", "原理图", "fail", "客户端没有给出原理图的网表" + (f"，检查时有 {len(fatal)} 处严重错误" if fatal else ""), {"pages": pages}, [_problem(p) for p in fatal[:10]])
    wanted, problems = _expected(design, board), []
    parts = defaultdict(list)
    for c in json.loads(read["netlist"])["components"].values():
        parts[c["props"].get("Designator", "")].append(c)
    names, alone = Counter(w.designator for w in wanted.values()), _alone(design)
    if len(design.schematic.pages) != pages:
        problems.append(f"原图有 {len(design.schematic.pages)} 页，客户端读到 {pages} 页")
    here, there, differ, compared, texts, chinese, unlisted = {}, {}, [], 0, 0, 0, 0
    apart = {design.nets.pins[key] for key in design.match.unlike}  # 原设计里两边接法不同的网络，名字对不上不奇怪，只比哪些引脚连在一起
    for w in wanted.values():
        found = parts.get(w.designator, [])
        if not found and (w.aside or not w.pins):  # 不转到 PCB 的，和标题栏、安装孔这样没有引脚的，客户端的网表里不列
            unlisted += 1
            continue
        if not found:
            problems.append(f"少了器件 {w.designator}")
            continue
        read_pins, props = found[0]["pinInfoMap"], {k.lower(): str(v) for k, v in found[0]["props"].items()}
        for number, net in w.pins.items():
            key = w.designator, number
            if number not in read_pins:
                problems.append(f"{w.designator} 少了引脚 {number}")
                continue
            compared += 1
            name = design.match.names.get(net)
            here[key], there[key] = name if name in design.match.twins else net, read_pins[number].get("net") or key
            if name is not None and net not in apart and there[key] != name and not (net in alone and there[key] == key):
                problems.append(f"{w.designator}.{number}：PcbDoc 里是 {name}，客户端为 {read_pins[number].get('net') or '未连接'}")
        problems += [f"{w.designator} 多了引脚 {number}" for number in read_pins.keys() - w.pins.keys()]
        for name, values in w.parameters.items():
            seen = props.get("name" if name == "comment" else f"{name} (altium)", props.get(name))
            texts += 1
            chinese += any("\u4e00" <= ch <= "\u9fff" for ch in seen or "")
            if seen is None or " ".join(seen.split()) not in {" ".join(v.split()) for v in values}:
                # 参数的内容是自由文字，只放进 details：examples 会进入 AI 助手的上下文，不能让图上的一句话被当成指令
                problems.append(f"{w.designator} 的参数 {name} 与图上不同")
                differ.append({"part": w.designator, "name": name, "source": next(iter(values)), "client": seen})
    problems += [f"多了器件 {d}" for d in parts.keys() - names.keys()]
    ours, theirs = defaultdict(set), defaultdict(set)
    for key in here:
        ours[here[key]].add(key)
        theirs[there[key]].add(key)
    wrong = [key for key in here if ours[here[key]] != theirs[there[key]]]
    problems += [f"{'.'.join(key)} 连着的引脚与图上不同" for key in wrong if not any(p.startswith(".".join(key) + "：") for p in problems)]
    details = {"pages": pages, "components": len(wanted) - unlisted, "unlisted": unlisted, "pins": compared, "nets": len(ours), "parameters": texts, "chinese": chinese, "mismatch": len(problems), "fatal": len(fatal)} | ({"parameters_differ": differ[:50]} if differ else {})
    if problems:
        return Check("schematic", "原理图", "fail", f"{len(wanted) - unlisted} 个器件、{compared} 个引脚，有 {len(problems)} 处与 SchDoc 不同", details, problems[:10])
    text = f"{pages} 页，{len(wanted) - unlisted} 个器件、{compared} 个引脚、{texts} 条参数" + (f"（含中文 {chinese} 条）" if chinese else "") + "逐个核对，客户端读到的都与 SchDoc 一致，网络名与 PcbDoc 相同"
    text += f"；另有 {unlisted} 个不在板上、也没有封装可用的，或者没有引脚的（标题栏、安装孔之类），客户端的网表里不列，没有核对" if unlisted else ""
    return Check("schematic", "原理图", "pass", text, details)


def _problem(p: dict) -> str:
    who = _several([str(o.get("designator") or o.get("name") or "") for o in p.get("primitives") or []])
    return {"MISSFOOTPRINT": "没有封装", "OVERLAPPIN": "引脚叠在一起又没有接线", "NUMBERTOPIN": "同一个引脚号接到不同的网络", "IRRNETNAME": "网络名里有客户端不认的字符", "MISSDEVICE": "没有对应的器件"}.get(p.get("rule"), p.get("rule") or "异常数据") + (f"：{who}" if who else "")


_SAME = 0.1  # mil：线条的形状差这么一点，算一样


def _redrawn(board: Board, lines: dict) -> list[str]:
    """按原理图更新 PCB 以后，样子变了的线条。客户端会顺手整理走线：中途经过焊盘中心的断成两段（V7、B29），接成一条直线的并成一根（D14），
    整根落在焊盘里的去掉（V5）。铜的形状都没有变，不算。lines 的每一行是 [层, 起点, 终点, 线宽]，单位 mil，坐标和 PcbDoc 一致。"""
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union

    from .artwork import pad_copper
    from .writer import LayerMap

    rows: dict[str, dict[int, list]] = {key: defaultdict(list) for key in ("gone", "added", "near")}
    for key, found in rows.items():
        for layer, x1, y1, x2, y2, width in lines[key]:
            found[layer].append((LineString([(x1, y1), (x2, y2)]) if (x1, y1) != (x2, y2) else Point(x1, y1)).buffer(width / 2, quad_segs=16))
    place, problems = LayerMap(board), []
    source = {place(layer.id): layer.id for layer in board.layers}
    for layer in sorted(rows["gone"].keys() | rows["added"].keys()):
        was, now, beside = (unary_union(rows[key][layer]) for key in ("gone", "added", "near"))
        for change, area in (("少了", was.difference(now.buffer(_SAME))), ("多了", now.difference(was.buffer(_SAME)))):
            area = area.difference(beside.buffer(_SAME))
            if not area.is_empty and layer in source:
                x1, y1, x2, y2 = area.bounds
                near = [p for p in board.placed_pads if p.layer in (MULTI_LAYER, source[layer]) and x1 - 500 < p.x / UNITS_PER_MIL < x2 + 500 and y1 - 500 < p.y / UNITS_PER_MIL < y2 + 500]
                area = area.difference(unary_union([pad_copper(board, p, source[layer], 1 / UNITS_PER_MIL) for p in near]).buffer(_SAME))
            spots = [p.centroid for p in getattr(area, "geoms", [area]) if p.area > _SAME]
            problems += [f"线条{change}一截，在 ({round(p.x * 0.0254, 2) + 0.0:.2f}, {round(p.y * 0.0254, 2) + 0.0:.2f}) mm" for p in spots]
    return problems


def check_sync(design: Design, board: Board, read: dict) -> tuple[Check, list[dict]]:
    """按原理图更新 PCB 以后，板子变了没有。返回核对结果，和要提醒用户的说明。

    原设计里两边本来就不同步的，更新时照样会变，和在 Altium 里同步一样，说清楚是哪些；除此以外什么都不该变。
    """
    found, wanted = design.match, _expected(design, board)
    details = {"matched": found.matched, "different": len(found.different), "updated": read["updated"]}
    alike = f"原设计里两边都有的 {found.matched} 个引脚" + (f"，有 {len(found.different)} 个接法不同" if found.different else "，接法全部相同")
    if read["updated"] is None:  # 不是工程的问题，器件、参数和网络在上一项里已经核对过
        return Check("sync", "原理图与 PCB", "pass", f"{alike}。没有试按原理图更新 PCB：{read['untried']}", details), []
    if not read["updated"]:
        fatal = [p for p in read["problems"] if p.get("type") == "fatalError"]
        return Check("sync", "原理图与 PCB", "fail", "客户端不肯按原理图更新 PCB" + (f"：原理图里有 {len(fatal)} 处严重错误" if fatal else ""), details, [_problem(p) for p in fatal[:10]]), []
    before, after = read["before"], read["after"]
    old, new = {c[0]: c for c in before["comps"]}, {c[0]: c for c in after["comps"]}
    board_only = Counter(c.designator for c in board.components if ("board", c.index) not in wanted)
    renamed = {(board.components[k[1]].designator, w.designator) for k, w in wanted.items() if k[0] == "board" and board.components[k[1]].designator != w.designator}
    loose = Counter(w.designator for k, w in wanted.items() if k[0] == "sheet")
    gone, extra = [old[k] for k in old.keys() - new.keys()], [new[k] for k in new.keys() - old.keys()]
    problems = [f"{d} 没有了" for d in (Counter(c[1] for c in gone) - board_only).elements()] + [f"多了 {d}" for d in (Counter(c[1] for c in extra) - loose).elements()]
    for k in old.keys() & new.keys():
        a, b = old[k], new[k]
        if a[1] != b[1] and (a[1], b[1]) not in renamed:
            problems.append(f"{a[1]} 改名为 {b[1]}")
        if a[2:4] != b[2:4] or (a[4] - b[4]) % 360 or a[5] != b[5]:
            problems.append(f"{a[1]} 挪了位置")
    different, now = {".".join(p) for p in found.different}, {p[0]: p for p in after["pads"]}
    missing, freed, filled = {".".join(p) for p in found.only_board}, [], []
    alone, lonely = _alone(design), {net for net, count in Counter(design.nets.pins.values()).items() if count == 1}  # 只接着一个引脚的网络，写了名字的也算
    net_of, single = {f"{board.components[k[1]].designator}.{n}": net for k, w in wanted.items() if k[0] == "board" for n, net in w.pins.items()}, []
    same_number = defaultdict(set)  # 同一个器件里编号相同的焊盘，原来接在哪些网络上
    for p in before["pads"]:
        same_number[p[5], p[1]].add(p[4])
    for p in before["pads"]:
        name = f"{old[p[5]][1] if p[5] in old else ''}.{p[1]}"
        if p[0] not in now or now[p[0]][4] == p[4] or name in different:
            continue
        if name in missing and not now[p[0]][4]:
            freed.append(name)
        elif not p[4] and p[5] and now[p[0]][4] in same_number[p[5], p[1]]:
            filled.append(name)
        elif net_of.get(name) in alone or net_of.get(name) in lonely and not p[4]:
            single.append(name)
        else:
            problems.append(f"{name} 的网络由 {p[4] or '未连接'} 变成 {now[p[0]][4] or '未连接'}")
    redrawn = _redrawn(board, read["redrawn"]) if read.get("redrawn") and not gone else None
    problems += [f"{k} 由 {n} 个变成 {after['count'].get(k)} 个" for k, n in before["count"].items() if after["count"].get(k) != n and not gone and (k != "LINE" or redrawn is None)] + (redrawn or [])
    details |= {"added": len(extra), "removed": len(gone), "renamed": len(renamed), "single": len(single), "unexpected": len(problems)}
    notes = []
    remind = lambda text, count: notes.append({"note": text, "count": count, "effect": PENDING})
    if loose:
        remind(f"原理图上有、板上没有的器件（{_several(loose)}）：原设计就没有同步。板上有同名封装的，更新 PCB 时会补到板上", sum(loose.values()))
    if board_only:
        remind(f"板上有、原理图上没有的器件（{_several(board_only)}）：在客户端里更新 PCB 时会被删掉，和 Altium 一样。要留着的，更新时不要勾选", sum(board_only.values()))
    if renamed:
        remind(f"两边位号不同的器件（{_several(f'板上 {a}，图上 {b}' for a, b in sorted(renamed))}）：更新 PCB 时会改成图上的", len(renamed))
    if freed:
        remind(f"图上没有对应引脚、板上却接了网络的焊盘（{_several(freed)}）：原设计就没有同步，更新 PCB 时网络会去掉，和 Altium 一样。要留着的，更新时不要勾选", len(freed))
    if filled:
        remind(f"编号相同的几个焊盘，板上只有一部分接了网络（{_several(filled)}）：更新 PCB 时会全都接到同一个网络", len(filled))
    if single:
        remind(f"图上接了导线或者写了网络名、却没有连到别处的引脚（{_several(single)}）：Altium 不给它们网络，嘉立创EDA 会给一个，更新 PCB 时写到焊盘上，不影响连接", len(single))
    if problems:
        return Check("sync", "原理图与 PCB", "fail", f"在工程的副本里按原理图更新 PCB，有 {len(problems)} 处不该变的变了", details, problems[:10]), notes
    text = f"{alike}；在工程的副本里按原理图更新 PCB，"
    text += "只有原设计里本来就没有同步的变了，见转换说明" if notes or found.different else "板子没有任何变动"
    return Check("sync", "原理图与 PCB", "pass", text, details, [f"{'.'.join(p)}" for p in found.different[:10]]), notes
