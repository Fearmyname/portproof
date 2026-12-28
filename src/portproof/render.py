"""显示给人看的文字：读取摘要、预检报告、转换报告、找到的料号。命令行和 MCP 服务共用。"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from . import __version__, eprj3, readback
from .cases import Case
from .ir import Board, mm
from .precheck import PrecheckReport, same_offset
from .writer import Conversion

if TYPE_CHECKING:  # 这两个模块要用 numpy，命令行一启动就加载它太慢
    from .fill import Filling
    from .parts import Stock

_LABEL_WIDTH = 4  # 标签按 4 个汉字宽度对齐，不足处补全角空格


def row(label: str, value: str) -> str:
    return f"{label}{'　' * (_LABEL_WIDTH - len(label))}  {value}"


def display(path: Path, full: bool = False) -> str:
    """在当前目录之下的路径显示为相对路径。full：总是写完整路径，给 AI 助手用，它的当前目录可能不同。"""
    if full:
        return str(Path(path).resolve())
    try:
        return str(Path(path).resolve().relative_to(Path.cwd().resolve()))
    except (OSError, ValueError):
        return str(path)


def size(n: int) -> str:
    if n >= 1 << 20:
        return f"{n / (1 << 20):.1f} MB"
    if n >= 1 << 10:
        return f"{n / (1 << 10):.1f} KB"
    return f"{n} B"


# 迁移时要映射的规则类别
_RULE_LABELS = {
    "Width": "线宽",
    "Clearance": "间距",
    "RoutingVias": "过孔",
    "DiffPairsRouting": "差分对",
    "HoleSize": "孔径",
    "MinimumAnnularRing": "最小环宽",
    "PlaneConnect": "内电层连接",
    "PlaneClearance": "内电层间距",
    "PolygonConnect": "铺铜连接",
    "SolderMaskExpansion": "阻焊扩展",
    "PasteMaskExpansion": "锡膏扩展",
}


_PAD_SHAPE_LABELS = {"rect": "矩形", "round": "圆形或长圆形", "rounded_rect": "圆角矩形", "octagon": "八边形"}
_HOLE_SHAPE_LABELS = {"round": "圆孔", "slot": "槽孔", "square": "方孔"}


def _pad_row(summary: dict) -> list[str]:
    shapes = " · ".join(f"{_PAD_SHAPE_LABELS.get(k, k)} {n}" for k, n in summary["pad_shapes"].items())
    holes = " · ".join(f"{_HOLE_SHAPE_LABELS.get(k, k)} {n}" for k, n in summary["hole_shapes"].items())
    return [row("焊盘形状", shapes + (f"；通孔：{holes}" if holes else ""))] if shapes else []


def _design_rows(board: Board) -> list[str]:
    rules = board.rules
    if not rules and not board.classes and not board.diff_pairs:
        return []
    kinds = Counter(r.kind for r in rules)
    main = [f"{label} {kinds[kind]}" for kind, label in _RULE_LABELS.items() if kinds.get(kind)]
    others = sum(n for kind, n in kinds.items() if kind not in _RULE_LABELS)
    detail = " · ".join(main + ([f"其他 {others}"] if others else []))
    rows = [row("规则", f"{len(rules)} 条，启用 {sum(1 for r in rules if r.enabled)} 条：{detail}")]
    net_classes = board.classes_of("net")
    if net_classes:
        names = "、".join(f"{c.name}（{len(c.members)} 个网络）" for c in net_classes)
        rows.append(row("网络类", names))
    if board.diff_pairs:
        first = board.diff_pairs[0]
        example = f"{first.name}：{board.net_name(first.positive)} / {board.net_name(first.negative)}"
        rows.append(row("差分对", f"{len(board.diff_pairs)} 对，例如 {example}"))
    return rows


def render_summary(board: Board, path: Path, case: Case | None = None, problems: list[str] | None = None, full: bool = False) -> str:
    s = board.summary()
    c, enc, pins, st = s["counts"], s["text_encoding"], s["pins"], s["storages"]
    title = f"{case.id} · {case.title}" if case else path.name
    lines = [f"迁证 PortProof {__version__} · inspect · {title}"]
    lines.append(row("文件", f"{display(path, full)}（{size(path.stat().st_size)}）"))
    lines.append(row("格式版本", s["format_version"] or "未知"))
    stack = " → ".join(layer["name"] + ("*" if layer["plane"] else "") for layer in s["copper_layers"])
    planes = sum(1 for layer in s["copper_layers"] if layer["plane"])
    plane_note = f"（* 为负片内电层，共 {planes} 层）" if planes else ""
    lines.append(row("铜层", f"{len(s['copper_layers'])} 层：{stack}{plane_note}"))
    if s["outline"]["bbox_mm"]:
        width, height = s["outline"]["bbox_mm"]
        lines.append(row("板框", f"{s['outline']['vertices']} 个顶点，外接矩形 {width:.2f} × {height:.2f} mm"))
    lines.append(
        row(
            "规模",
            f"网络 {c['nets']} · 器件 {c['components']} · 焊盘 {c['pads']}（通孔 {c['through_hole_pads']}）"
            f" · 过孔 {c['vias']}" + (f"（盲孔、埋孔 {c['blind_vias']}）" if c["blind_vias"] else "") + f" · 走线 {c['tracks']} · 圆弧 {c['arcs']}",
        )
    )
    lines.append(
        row(
            "",
            f"文字 {c['texts']} · 填充 {c['fills']} · 区域 {c['regions']} · 铺铜 {c['polygons']}"
            f" · 规则 {c['rules']} · 类别 {c['classes']} · 差分对 {c['differential_pairs']}",
        )
    )
    lines.append(
        row("网表", f"{pins['total']} 个引脚（位号.焊盘号），未连网络 {pins['unconnected']}，网络冲突 {pins['conflicts']}")
    )
    lines += _pad_row(s)
    pours = s["pours"]
    if pours["polygons"] or pours["other_regions"] or pours["fills"]:
        keepout = f"（其中禁止布线 {pours['keepout_regions']} 块）" if pours["keepout_regions"] else ""
        lines.append(row("铺铜", f"{pours['polygons']} 个，灌出铜皮 {pours['poured_regions']} 块；"
                                 f"另有区域 {pours['other_regions']} 块{keepout}、填充 {pours['fills']} 个"
                                 + (f"（其中禁止布线 {pours['keepout_fills']} 个）" if pours["keepout_fills"] else "")))
    lines += _design_rows(board)
    lines.append(
        row(
            "文本编码",
            f"文字 {enc['texts_from_unicode']}/{c['texts']} 条取自 UTF-16 副本，"
            f"器件与网络属性 {enc['props_from_unicode']} 处取自 Unicode 副本",
        )
    )
    source = {
        "given": "命令行指定",
        "detected": "由 Unicode 副本与 8 位副本对照判定",
        "default": "没有可对照的样本，取默认值",
    }[enc["codepage_source"]]
    lines.append(row("", f"8 位副本的代码页：{enc['codepage']}（{source}）"))
    if enc["texts_lossy_legacy_copy"] or enc["props_lossy_legacy_copy"]:
        lines.append(
            row(
                "",
                f"8 位副本有损：文字 {enc['texts_lossy_legacy_copy']} 条、属性 {enc['props_lossy_legacy_copy']} 处，"
                "已以 Unicode 副本为准",
            )
        )
    lines.append(
        row(
            "记录核对",
            f"{st['checked']} 个存储区的解析条数与 Header 声明值核对，一致 {st['consistent']} 个；"
            f"另有 {st['not_parsed']} 个存储区暂不解析",
        )
    )
    lines += [row("警告", w) for w in s["warnings"]]
    if case is not None:
        if not case.expect:
            lines.append(row("预期", f"tests/cases.toml 里 {case.id} 还没有预期值"))
        elif problems:
            lines.append(row("预期", f"与 {case.id} 的预期有 {len(problems)} 处不一致："))
            lines += [row("", f"· {p}") for p in problems]
        else:
            lines.append(row("预期", f"与 tests/cases.toml 中 {case.id} 的预期全部一致"))
    return "\n".join(lines)


# ---- 预检 ----

_STATUS = {"pass": "一致", "fail": "不一致", "skip": "跳过"}
_VERDICT = {
    "pass": "一致：原厂制造文件与 PcbDoc 是同一版本，可以作为真值 B",
    "close": "是同一块板子，但上面列出的几处不同：可能是导出制造文件以后又改过，也可能是本工具没有读对。这几处要人确认，其余可以作为真值 B",
    "fail": "不一致：多半不是同一版本，也可能是本工具没有读对。不能直接作为真值 B",
}


def _offset_text(offset, mirrored: bool = False) -> str:
    return f"制造文件坐标{'左右翻过来（x 取反）再' if mirrored else ''}加上 ({mm(offset[0]):.3f}, {mm(offset[1]):.3f}) mm 即为 PcbDoc 坐标"


def render_precheck(report: PrecheckReport, path: Path, case: Case | None) -> str:
    title = f"{case.id} · {case.title}" if case else path.name
    lines = [f"迁证 PortProof {__version__} · precheck · {title}"]
    lines.append(row("源文件", display(path)))
    lines.append(row("制造文件", display(Path(report.sources)) if report.sources else "无"))
    if report.drill_offset and report.gerber_offset and (report.mirrored or not same_offset(report.drill_offset, report.gerber_offset)):
        lines.append(row("坐标偏移", "钻孔：" + _offset_text(report.drill_offset)))
        lines.append(row("", "Gerber：" + _offset_text(report.gerber_offset, report.mirrored)))
    elif report.drill_offset or report.gerber_offset:
        lines.append(row("坐标偏移", _offset_text(report.drill_offset or report.gerber_offset, report.mirrored and not report.drill_offset)))
    for check in report.checks:
        if check.key == "sources":
            continue  # 没有制造文件：只在结论里说明
        lines.append(row(check.title, f"{_STATUS[check.status]}：{check.summary}"))
        lines += [row("", f"· {example}") for example in check.examples]
    lines += [row("警告", w) for w in report.warnings]
    verdict = report.verdict
    reason = next((c.summary for c in report.checks if c.status == "skip"), "")
    lines.append(row("结论", _VERDICT.get(verdict, f"跳过：{reason}")))
    return "\n".join(lines)


# ---- 转换 ----


def _part(stock: Stock) -> str:
    return f"{stock.number}  {stock.name}，{stock.size}{'，基础库' if stock.basic else ''}，{stock.maker}  {stock.text}"


def render_filling(filling: Filling) -> str:
    """给没有编号的器件找到了什么，和没有定下来的。"""
    from .parts import _several

    count = lambda needs: sum(len(n.designators) for n in needs)
    who = lambda n: f"{_several(n.designators)}（{n.label}）"
    lines = [f"没有立创商城编号的器件 {count(filling.needs)} 个：照规则定下来 {count(filling.filled)} 个，没有定的 {count(filling.left)} 个" + (f"；图上标着不装的 {filling.unfitted} 个没有找" if filling.unfitted else "")]
    if filling.filled:
        lines += ["", "定下来的："] + [f"  {who(n)}\n      {_part(n.stock)}" + (f"\n      要看一眼：{n.remark}" if n.remark else "") for n in filling.filled]
    if filling.left:
        lines += ["", "没有定的："]
        for n in filling.left:
            lines += [f"  {who(n)}，封装 {n.package}", f"      {n.reason}"] + [f"      候选  {_part(o)}" for o in n.options]
    return "\n".join(lines)


def render_found(found: list[tuple[Stock, str, str]], words: str, designator: str) -> str:
    """按词搜到的，和 designator 的值、焊盘对不对得上。对得上也不一定能互换，型号、方向、线数这些要人来看。"""
    if not found:
        return f"商城里没有搜到“{words}”，换个说法再试"
    against = lambda reason, remark: ("" if not designator else f"\n      对不上 {designator}：{reason}" if reason else f"\n      和 {designator} 的值、焊盘对得上" + (f"。不同的：{remark}" if remark else ""))
    return "\n".join([f"搜“{words}”找到的："] + [f"  {_part(stock)}{against(reason, remark)}" for stock, reason, remark in found])


def conversion_report(board: Board, conv: Conversion, root: Path, template: Path | None = None, schematic: str = "") -> dict:
    """写出工程以后的自查和回读。schematic：转换了哪些原理图，或者为什么没有。"""
    problems = eprj3.check(eprj3.loads(conv.files[f"pcb/{conv.pcb_title}.epcb2"]))
    cmp = readback.compare(board, conv.documents)
    pcb_file = root / "pcb" / f"{conv.pcb_title}.epcb2"
    return {
        "project": str(root),
        "index": str(root / f"{conv.name}.eprj3"),
        "pcb": str(pcb_file),
        "template": str(template) if template else None,
        "schematic": schematic,
        "documents": {"footprints": conv.footprints, "devices": conv.devices, "pcb": 1},
        "records": dict(conv.counts.most_common()),
        "footprint_variants": conv.shared_footprints,
        "notes": conv.notes.to_list(),
        "self_check": problems,
        "readback": {
            "ok": cmp.ok,
            "pins": cmp.pins,
            "pins_read": cmp.pins_read,
            "net_diffs": [{"pin": list(k), "source": a, "read": b} for k, a, b in cmp.net_diffs],
            "pads": cmp.pads,
            "pads_read": cmp.pads_read,
            "pads_missing": cmp.pads_missing,
            "worst_offset_mil": round(cmp.worst_offset, 6),
        },
    }


def render_conversion(report: dict, full: bool = False) -> str:
    docs = report["documents"]
    rb = report["readback"]
    records = "、".join(f"{k} {v}" for k, v in report["records"].items())
    lines = [
        row("工程", display(Path(report["project"]), full)),
        row("文件", display(Path(report["pcb"]), full)),
        *([row("模板", display(Path(report["template"])))] if report["template"] else []),
        row("文档", f"封装 {docs['footprints']}、器件 {docs['devices']}、PCB 1"),
        row("记录", records),
        *([row("原理图", report["schematic"])] if report["schematic"] else []),
    ]
    if report["footprint_variants"]:
        variants = "、".join(f"{k} {v} 种" for k, v in report["footprint_variants"].items())
        lines.append(row("封装变体", f"同名封装的几何或内电层接法不同，分别写出：{variants}"))
    if rb["ok"]:
        lines.append(row("回读", f"焊盘级网表 {rb['pins']} 个引脚与源文件一致；焊盘 {rb['pads']} 个，位置最大偏差 {rb['worst_offset_mil']:.4f} mil"))
    else:
        lines.append(row("回读", f"不一致：引脚 {rb['pins']}→{rb['pins_read']}，网络不同 {len(rb['net_diffs'])} 个，"
                                  f"焊盘 {rb['pads']}→{rb['pads_read']}，缺 {rb['pads_missing']} 个，位置最大偏差 {rb['worst_offset_mil']:.4f} mil"))
        for d in rb["net_diffs"][:10]:
            lines.append(f"      {d['pin'][0]}.{d['pin'][1]}：源文件 {d['source']}，回读 {d['read']}")
    problems = report["self_check"]
    lines.append(row("自查", "0 个问题" if not problems else f"{len(problems)} 个问题"))
    lines += [f"      {p}" for p in problems[:20]]
    if report["notes"]:
        lines.append(row("说明", "以下对象做了近似处理或暂未迁移"))
        lines += [f"      {n['note']}：{n['count']}" for n in report["notes"]]
    return "\n".join(lines)
