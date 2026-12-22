"""命令行入口：portproof migrate | verify | report | convert | inspect | precheck | cases | fetch。"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from . import __version__, eprj3, readback
from .cases import (
    Case,
    CaseError,
    FetchError,
    check_expectations,
    default_data_dir,
    fetch_case,
    load_cases,
    stale_files,
)
from .cfb import CFBError
from .client import ClientError
from .gerber import GerberError
from .ir import Board, mm
from .masks import MaskError
from .pcbdoc import PcbDocError, read_pcbdoc
from .planes import PlaneError
from .precheck import PrecheckError, PrecheckReport, load_sources, precheck, same_offset
from .project import read_record, sha256, write_record
from .scope import RuleError
from .writer import Conversion, convert

_LABEL_WIDTH = 4  # 标签按 4 个汉字宽度对齐，不足处补全角空格


def _row(label: str, value: str) -> str:
    return f"{label}{'　' * (_LABEL_WIDTH - len(label))}  {value}"


def _display(path: Path) -> str:
    """在当前目录之下的路径显示为相对路径。"""
    try:
        return str(Path(path).resolve().relative_to(Path.cwd().resolve()))
    except (OSError, ValueError):
        return str(path)


def _size(n: int) -> str:
    if n >= 1 << 20:
        return f"{n / (1 << 20):.1f} MB"
    if n >= 1 << 10:
        return f"{n / (1 << 10):.1f} KB"
    return f"{n} B"


# ---- cases ----


def cmd_cases(args: argparse.Namespace) -> int:
    cases = load_cases(args.cases_file)
    print(f"数据目录：{_display(args.dir)}")
    for case in cases.values():
        role = "核心" if case.role == "core" else "扩展"
        local = "已下载" if case.pcbdoc_path(args.dir).is_file() else "未下载"
        print(f"{case.id}  {role}  {local}  {case.layers:>2} 层  {_size(case.total_size):>8}  {case.license:<13} {case.title}")
    return 0


# ---- fetch ----


def cmd_fetch(args: argparse.Namespace) -> int:
    cases = load_cases(args.cases_file)
    if args.all:
        ids = list(cases)
    elif args.ids:
        ids = [i.upper() for i in args.ids]
    else:
        ids = [c.id for c in cases.values() if c.role == "core"]
    unknown = [i for i in ids if i not in cases]
    if unknown:
        raise CaseError(f"没有这些用例：{', '.join(unknown)}；用 portproof cases 查看全部用例")
    for cid in ids:
        case = cases[cid]
        print(f"{case.id}  {case.repo}@{case.commit[:7]}  {len(case.files)} 个文件，共 {_size(case.total_size)}", flush=True)

        def progress(f, status):
            if args.verbose or status.startswith("重试"):
                print(f"    {status}  {f.to}", flush=True)

        result = fetch_case(case, args.dir, force=args.force, progress=progress)
        print(f"    新下载 {result.downloaded} 个（{_size(result.bytes_downloaded)}），已存在且校验一致 {result.kept} 个")
        stale = stale_files(case, args.dir)
        if stale:
            print(f"    注意：{_display(args.dir / case.id)} 里另有 {len(stale)} 个不在清单上的文件，多半是旧版本留下的；"
                  "预检会读到它们，建议删除：")
            print("\n".join(f"      {_display(path)}" for path in stale[:5]) + ("\n      …" if len(stale) > 5 else ""))
    print(f"全部文件与上游 commit 的 git blob SHA-1 一致，保存在 {_display(args.dir)}")
    return 0


# ---- inspect ----


def _resolve_target(args: argparse.Namespace) -> tuple[Path, Case | None]:
    path = Path(args.target)
    if path.exists():
        return path, None
    case = load_cases(args.cases_file).get(args.target.upper())
    if case is None:
        raise CaseError(f"{args.target} 既不是已存在的文件，也不是用例编号")
    path = case.pcbdoc_path(args.dir)
    if not path.is_file():
        raise CaseError(f"用例 {case.id} 还没有下载，请先运行：portproof fetch {case.id}")
    return path, case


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
    return [_row("焊盘形状", shapes + (f"；通孔：{holes}" if holes else ""))] if shapes else []


def _design_rows(board: Board) -> list[str]:
    rules = board.rules
    if not rules and not board.classes and not board.diff_pairs:
        return []
    kinds = Counter(r.kind for r in rules)
    main = [f"{label} {kinds[kind]}" for kind, label in _RULE_LABELS.items() if kinds.get(kind)]
    others = sum(n for kind, n in kinds.items() if kind not in _RULE_LABELS)
    detail = " · ".join(main + ([f"其他 {others}"] if others else []))
    rows = [_row("规则", f"{len(rules)} 条，启用 {sum(1 for r in rules if r.enabled)} 条：{detail}")]
    net_classes = board.classes_of("net")
    if net_classes:
        names = "、".join(f"{c.name}（{len(c.members)} 个网络）" for c in net_classes)
        rows.append(_row("网络类", names))
    if board.diff_pairs:
        first = board.diff_pairs[0]
        example = f"{first.name}：{board.net_name(first.positive)} / {board.net_name(first.negative)}"
        rows.append(_row("差分对", f"{len(board.diff_pairs)} 对，例如 {example}"))
    return rows


def render_summary(board: Board, path: Path, case: Case | None, problems: list[str] | None) -> str:
    s = board.summary()
    c, enc, pins, st = s["counts"], s["text_encoding"], s["pins"], s["storages"]
    title = f"{case.id} · {case.title}" if case else path.name
    lines = [f"迁证 PortProof {__version__} · inspect · {title}"]
    lines.append(_row("文件", f"{_display(path)}（{_size(path.stat().st_size)}）"))
    lines.append(_row("格式版本", s["format_version"] or "未知"))
    stack = " → ".join(layer["name"] + ("*" if layer["plane"] else "") for layer in s["copper_layers"])
    planes = sum(1 for layer in s["copper_layers"] if layer["plane"])
    plane_note = f"（* 为负片内电层，共 {planes} 层）" if planes else ""
    lines.append(_row("铜层", f"{len(s['copper_layers'])} 层：{stack}{plane_note}"))
    if s["outline"]["bbox_mm"]:
        width, height = s["outline"]["bbox_mm"]
        lines.append(_row("板框", f"{s['outline']['vertices']} 个顶点，外接矩形 {width:.2f} × {height:.2f} mm"))
    lines.append(
        _row(
            "规模",
            f"网络 {c['nets']} · 器件 {c['components']} · 焊盘 {c['pads']}（通孔 {c['through_hole_pads']}）"
            f" · 过孔 {c['vias']} · 走线 {c['tracks']} · 圆弧 {c['arcs']}",
        )
    )
    lines.append(
        _row(
            "",
            f"文字 {c['texts']} · 填充 {c['fills']} · 区域 {c['regions']} · 铺铜 {c['polygons']}"
            f" · 规则 {c['rules']} · 类别 {c['classes']} · 差分对 {c['differential_pairs']}",
        )
    )
    lines.append(
        _row("网表", f"{pins['total']} 个引脚（位号.焊盘号），未连网络 {pins['unconnected']}，网络冲突 {pins['conflicts']}")
    )
    lines += _pad_row(s)
    pours = s["pours"]
    if pours["polygons"] or pours["other_regions"] or pours["fills"]:
        keepout = f"（其中禁止布线 {pours['keepout_regions']} 块）" if pours["keepout_regions"] else ""
        lines.append(_row("铺铜", f"{pours['polygons']} 个，灌出铜皮 {pours['poured_regions']} 块；"
                                 f"另有区域 {pours['other_regions']} 块{keepout}、填充 {pours['fills']} 个"
                                 + (f"（其中禁止布线 {pours['keepout_fills']} 个）" if pours["keepout_fills"] else "")))
    lines += _design_rows(board)
    lines.append(
        _row(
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
    lines.append(_row("", f"8 位副本的代码页：{enc['codepage']}（{source}）"))
    if enc["texts_lossy_legacy_copy"] or enc["props_lossy_legacy_copy"]:
        lines.append(
            _row(
                "",
                f"8 位副本有损：文字 {enc['texts_lossy_legacy_copy']} 条、属性 {enc['props_lossy_legacy_copy']} 处，"
                "已以 Unicode 副本为准",
            )
        )
    lines.append(
        _row(
            "记录核对",
            f"{st['checked']} 个存储区的解析条数与 Header 声明值核对，一致 {st['consistent']} 个；"
            f"另有 {st['not_parsed']} 个存储区暂不解析",
        )
    )
    lines += [_row("警告", w) for w in s["warnings"]]
    if case is not None:
        if not case.expect:
            lines.append(_row("预期", f"tests/cases.toml 里 {case.id} 还没有预期值"))
        elif problems:
            lines.append(_row("预期", f"与 {case.id} 的预期有 {len(problems)} 处不一致："))
            lines += [_row("", f"· {p}") for p in problems]
        else:
            lines.append(_row("预期", f"与 tests/cases.toml 中 {case.id} 的预期全部一致"))
    return "\n".join(lines)


def _print_netlist(board: Board, as_json: bool) -> None:
    netlist = board.pad_netlist()
    if as_json:
        rows = [{"designator": d, "pad": p, "net": n} for (d, p), n in netlist.items()]
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        print("位号\t焊盘\t网络")
        for (designator, pad), net in netlist.items():
            print(f"{designator}\t{pad}\t{net or ''}")
    for (designator, pad), nets in board.pin_conflicts().items():
        names = "、".join(n or "（未连接）" for n in nets)
        print(f"警告：{designator}.{pad} 同时连到 {names}", file=sys.stderr)


def cmd_inspect(args: argparse.Namespace) -> int:
    path, case = _resolve_target(args)
    board = read_pcbdoc(path, codepage=args.codepage)
    if args.netlist:
        _print_netlist(board, args.json)
        return 0
    problems = check_expectations(board, case.expect) if case and case.expect else None
    if args.json:
        summary = board.summary()
        if case is not None:
            summary["case"] = {"id": case.id, "expectation_checked": bool(case.expect), "problems": problems or []}
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(render_summary(board, path, case, problems))
    return 1 if problems else 0


# ---- precheck ----

_STATUS = {"pass": "一致", "fail": "不一致", "skip": "跳过"}
_VERDICT = {
    "pass": "一致：原厂制造文件与 PcbDoc 是同一版本，可以作为真值 B",
    "fail": "不一致：原厂制造文件与 PcbDoc 不是同一版本，不能直接作为真值 B",
}


def _offset_text(offset) -> str:
    return f"制造文件坐标加上 ({mm(offset[0]):.3f}, {mm(offset[1]):.3f}) mm 即为 PcbDoc 坐标"


def render_precheck(report: PrecheckReport, path: Path, case: Case | None) -> str:
    title = f"{case.id} · {case.title}" if case else path.name
    lines = [f"迁证 PortProof {__version__} · precheck · {title}"]
    lines.append(_row("源文件", _display(path)))
    lines.append(_row("制造文件", _display(Path(report.sources)) if report.sources else "无"))
    if report.drill_offset and report.gerber_offset and not same_offset(report.drill_offset, report.gerber_offset):
        lines.append(_row("坐标偏移", "钻孔：" + _offset_text(report.drill_offset)))
        lines.append(_row("", "Gerber：" + _offset_text(report.gerber_offset)))
    elif report.drill_offset or report.gerber_offset:
        lines.append(_row("坐标偏移", _offset_text(report.drill_offset or report.gerber_offset)))
    for check in report.checks:
        if check.key == "sources":
            continue  # 没有制造文件：只在结论里说明
        lines.append(_row(check.title, f"{_STATUS[check.status]}：{check.summary}"))
        lines += [_row("", f"· {example}") for example in check.examples]
    lines += [_row("警告", w) for w in report.warnings]
    verdict = report.verdict
    reason = next((c.summary for c in report.checks if c.status == "skip"), "")
    lines.append(_row("结论", _VERDICT.get(verdict, f"跳过：{reason}")))
    return "\n".join(lines)


def cmd_precheck(args: argparse.Namespace) -> int:
    path, case = _resolve_target(args)
    board = read_pcbdoc(path, codepage=args.codepage)
    gerber = args.gerber
    if gerber is None:
        if case is None:
            raise PrecheckError("请用 --gerber 指定原厂 Gerber 与钻孔文件所在的目录或 .zip")
        candidate = case.local_path(args.dir, "gerber")
        gerber = candidate if candidate.exists() else None
    report = precheck(board, load_sources(gerber) if gerber is not None else None)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(render_precheck(report, path, case))
    return 1 if report.verdict == "fail" else 0


# ---- convert ----


def _conversion_report(conv: Conversion, root: Path, problems: list[str], cmp: readback.Comparison, template: Path | None) -> dict:
    pcb_file = root / "pcb" / f"{conv.pcb_title}.epcb2"
    return {
        "project": str(root),
        "index": str(root / f"{conv.name}.eprj3"),
        "pcb": str(pcb_file),
        "template": str(template) if template else None,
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


def render_conversion(report: dict) -> str:
    docs = report["documents"]
    rb = report["readback"]
    records = "、".join(f"{k} {v}" for k, v in report["records"].items())
    lines = [
        _row("工程", _display(Path(report["project"]))),
        _row("文件", _display(Path(report["pcb"]))),
        _row("模板", _display(Path(report["template"])) if report["template"] else "内置最小模板（只有层和画布）；建议用客户端新建空工程的 PCB 文件作模板"),
        _row("文档", f"封装 {docs['footprints']}、器件 {docs['devices']}、PCB 1"),
        _row("记录", records),
    ]
    if report["footprint_variants"]:
        variants = "、".join(f"{k} {v} 种" for k, v in report["footprint_variants"].items())
        lines.append(_row("封装变体", f"同名封装的几何或内电层接法不同，分别写出：{variants}"))
    if rb["ok"]:
        lines.append(_row("回读", f"焊盘级网表 {rb['pins']} 个引脚与源文件一致；焊盘 {rb['pads']} 个，位置最大偏差 {rb['worst_offset_mil']:.4f} mil"))
    else:
        lines.append(_row("回读", f"不一致：引脚 {rb['pins']}→{rb['pins_read']}，网络不同 {len(rb['net_diffs'])} 个，"
                                  f"焊盘 {rb['pads']}→{rb['pads_read']}，缺 {rb['pads_missing']} 个，位置最大偏差 {rb['worst_offset_mil']:.4f} mil"))
        for d in rb["net_diffs"][:10]:
            lines.append(f"      {d['pin'][0]}.{d['pin'][1]}：源文件 {d['source']}，回读 {d['read']}")
    problems = report["self_check"]
    lines.append(_row("自查", "0 个问题" if not problems else f"{len(problems)} 个问题"))
    lines += [f"      {p}" for p in problems[:20]]
    if report["notes"]:
        lines.append(_row("说明", "以下对象做了近似处理或暂未迁移"))
        lines += [f"      {n['note']}：{n['count']}" for n in report["notes"]]
    lines.append(_row("下一步", f"在装有嘉立创EDA 专业版（4.1.70 及以上）的电脑上运行 lceda-pro format validate --file \"{report['pcb']}\""))
    return "\n".join(lines)


def cmd_convert(args: argparse.Namespace) -> int:
    path, case = _resolve_target(args)
    board = read_pcbdoc(path, codepage=args.codepage)
    template = args.template.read_text(encoding="utf-8") if args.template else None
    conv = convert(board, name=args.name, template=template)
    root = conv.write(args.out)
    write_record(root, path, conv.notes.to_list())
    documents = conv.documents
    problems = eprj3.check(eprj3.loads(conv.files[f"pcb/{conv.pcb_title}.epcb2"]))
    cmp = readback.compare(board, documents)
    report = _conversion_report(conv, root, problems, cmp, args.template)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_conversion(report))
    return 0 if not problems and cmp.ok else 1


# ---- migrate、verify、report ----

_EXIT = {"PASS": 0, "FAIL": 1, "REVIEW": 3, "INCOMPLETE": 3}


def _progress(text: str) -> None:
    print(f"… {text}", file=sys.stderr, flush=True)


def _fab_folder(args: argparse.Namespace, path: Path, case: Case | None, board: Board) -> Path | None:
    """原厂制造文件：命令行指定的；用例自带的；否则在 PcbDoc 附近找。"""
    from .migrate import find_fab

    if args.no_gerber:
        return None
    if args.gerber is not None:
        if not args.gerber.exists():
            raise PrecheckError(f"找不到制造文件：{args.gerber}")
        return args.gerber
    if case is not None:
        folder = case.local_path(args.dir, "gerber")
        return folder if folder.exists() else None
    _progress("找原厂制造文件")
    found, others = find_fab(path, board)
    if found:
        _progress(f"找到 {_display(found)}，与 PcbDoc 是同一版本")
    else:
        seen = f"附近的 {'、'.join(_display(p) for p in others[:3])} 与 PcbDoc 对不上，没有采用；" if others else "附近没有原厂制造文件，"
        _progress(seen + "改用 PcbDoc 的读取结果作参照")
    return found


def _finish(cert_json: Path, cert_html: Path, as_json: bool, extra: list[str]) -> int:
    from .certificate import to_text

    data = json.loads(cert_json.read_text(encoding="utf-8"))
    print(json.dumps(data, ensure_ascii=False, indent=2) if as_json else "\n".join([to_text(data), "", *extra, f"证书：{_display(cert_html)}"]))
    return _EXIT[data["verdict"]]


def cmd_migrate(args: argparse.Namespace) -> int:
    from . import migrate

    path, case = _resolve_target(args)
    _progress("读取 PcbDoc")
    board = read_pcbdoc(path, codepage=args.codepage)
    out = args.out or (Path("out/migrate") / case.id if case else path.resolve().parent / f"{path.stem}-portproof")
    result = migrate.run(board, path, out, fab=_fab_folder(args, path, case, board), client=args.client, show=not args.no_open, progress=_progress)
    extra = [f"工程：{_display(result.project)}" + ("（已在嘉立创EDA 里打开）" if result.opened else "")]
    return _finish(result.json, result.html, args.json, extra)


def cmd_verify(args: argparse.Namespace) -> int:
    from . import certificate, client as eda
    from .verify import verify

    record = read_record(args.project)
    if args.source is None and record is None:
        raise PrecheckError("请用 --source 指定源 PcbDoc")
    args.target = args.source or record["source"]
    path, case = _resolve_target(args)
    board = read_pcbdoc(path, codepage=args.codepage)
    notes = record["notes"] if record and record.get("sha256") == sha256(path) else None
    with eda.Client(args.client) as app:
        cert = verify(board, path, args.project, fab=_fab_folder(args, path, case, board), client=app, notes=notes, progress=_progress)
    data, page = certificate.write(cert, args.out or args.project.parent)
    return _finish(data, page, args.json, [])


def cmd_report(args: argparse.Namespace) -> int:
    from .certificate import to_text

    path = args.certificate / "certificate.json" if args.certificate.is_dir() else args.certificate
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        text = to_text(data)
    except (ValueError, KeyError, TypeError) as exc:
        raise PrecheckError(f"{path} 不是 PortProof 的证书") from exc
    print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else text)
    return _EXIT[data["verdict"]]


# ---- 入口 ----


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="portproof",
        description="迁证 PortProof：读取 Altium Designer 二进制 PcbDoc，迁移到嘉立创EDA 专业版，并出具等价证书。"
        "多数情况下只需要 migrate：一条命令完成转换、核对和出证书。",
    )
    parser.add_argument("--version", action="version", version=f"portproof {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--cases-file", type=Path, default=None, help="测试工程清单，默认 tests/cases.toml")
    common.add_argument("--dir", type=Path, default=None, help="测试数据目录，默认 cases/，也可设环境变量 PORTPROOF_DATA")
    sub = parser.add_subparsers(dest="command", required=True, metavar="命令")

    def fab_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--gerber", type=Path, default=None, help="原厂 Gerber 与钻孔文件所在的目录或 .zip；默认在 PcbDoc 附近自动找")
        p.add_argument("--no-gerber", action="store_true", help="不用原厂制造文件，只与 PcbDoc 的读取结果核对")
        p.add_argument("--client", type=Path, default=None, help="嘉立创EDA 专业版的可执行文件；默认自动查找")
        p.add_argument("--json", action="store_true", help="输出证书的 JSON")
        p.add_argument("--codepage", default=None, help="8 位文本的代码页，例如 gbk；默认自动判定")

    p = sub.add_parser("migrate", parents=[common], help="一条命令完成迁移：转换、在客户端里核对、出等价证书、打开工程")
    p.add_argument("target", metavar="文件或用例", help="PcbDoc 路径，或用例编号（如 C1）")
    p.add_argument("-o", "--out", type=Path, default=None, help="输出目录；默认在 PcbDoc 旁边新建 <文件名>-portproof")
    p.add_argument("--no-open", action="store_true", help="做完后不打开工程")
    fab_options(p)
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("verify", parents=[common], help="核对已有的 .eprj3 工程与源 PcbDoc 是否等价，出证书；别的工具转换的工程也可以")
    p.add_argument("project", type=Path, metavar="工程目录", help="放着 .eprj3 文件的目录")
    p.add_argument("--source", default=None, metavar="文件或用例", help="源 PcbDoc 或用例编号；由本工具转换的工程可以不写")
    p.add_argument("-o", "--out", type=Path, default=None, help="证书写到哪个目录；默认与工程目录并列")
    fab_options(p)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("report", help="读证书，打印结论、差异和未迁移的对象")
    p.add_argument("certificate", type=Path, metavar="证书", help="certificate.json，或它所在的目录")
    p.add_argument("--json", action="store_true", help="原样输出 JSON")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("cases", parents=[common], help="列出测试工程")
    p.set_defaults(func=cmd_cases)

    p = sub.add_parser("fetch", parents=[common], help="按固定 commit 下载测试工程，并校验 git blob SHA-1")
    p.add_argument("ids", nargs="*", metavar="用例", help="用例编号；不写则下载核心用例 C1–C4")
    p.add_argument("--all", action="store_true", help="同时下载扩展用例 S1、S2（另需约 80 MB）")
    p.add_argument("--force", action="store_true", help="已存在的文件也重新下载")
    p.add_argument("-v", "--verbose", action="store_true", help="逐个文件显示进度")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("inspect", parents=[common], help="读取 PcbDoc，报告叠层、规模、网表与文本编码")
    p.add_argument("target", metavar="文件或用例", help="PcbDoc 路径，或用例编号（如 C1）")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--netlist", action="store_true", help="输出焊盘级网表：位号、焊盘号、网络")
    p.add_argument("--codepage", default=None, help="8 位文本的代码页，例如 gbk；默认自动判定")
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("precheck", parents=[common], help="源一致性预检：原厂 Gerber、钻孔文件与 PcbDoc 是否同一版本")
    p.add_argument("target", metavar="文件或用例", help="PcbDoc 路径，或用例编号（如 C3）")
    p.add_argument("--gerber", type=Path, default=None, help="原厂 Gerber 与钻孔文件所在的目录或 .zip；用例默认取 cases/<用例>/gerber")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--codepage", default=None, help="8 位文本的代码页，例如 gbk；默认自动判定")
    p.set_defaults(func=cmd_precheck)

    p = sub.add_parser("convert", parents=[common], help="转换为嘉立创EDA 专业版 .eprj3 工程")
    p.add_argument("target", metavar="文件或用例", help="PcbDoc 路径，或用例编号（如 C1）")
    p.add_argument("-o", "--out", type=Path, default=Path("out/eprj3"), help="输出目录，工程写在其下的 <工程名>/ 里；默认 out/eprj3")
    p.add_argument("--template", type=Path, default=None, help="客户端新建空工程里的 PCB 文件（.epcb2），沿用其中的层、规则等模板记录")
    p.add_argument("--name", default=None, help="工程名（小写字母、数字、连字符）；默认取 PcbDoc 文件名")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--codepage", default=None, help="8 位文本的代码页，例如 gbk；默认自动判定")
    p.set_defaults(func=cmd_convert)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")  # Windows 西文代码页的控制台也不会因中文报错
    args = build_parser().parse_args(argv)
    if getattr(args, "dir", None) is None:
        args.dir = default_data_dir()
    try:
        return args.func(args)
    except (CFBError, PcbDocError, CaseError, FetchError, PrecheckError, MaskError, PlaneError, RuleError, GerberError, ClientError, eprj3.Eprj3Error, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except LookupError as exc:
        print(f"错误：不认识的代码页（{exc}）", file=sys.stderr)
        return 2
