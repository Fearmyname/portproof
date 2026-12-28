"""命令行入口：portproof migrate | verify | report | parts | convert | inspect | precheck | cases | fetch | mcp。"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import sys
import threading
import webbrowser
from pathlib import Path

from . import __version__
from .cases import Case, CaseError, check_expectations, default_data_dir, fetch_case, load_cases, stale_files
from .errors import is_expected, message
from .ir import Board
from .locate import as_path, boards_in, listed, locate
from .pcbdoc import read_pcbdoc
from .precheck import PrecheckError, load_sources, precheck
from .project import write_record
from .render import conversion_report, display, render_conversion, render_filling, render_found, render_precheck, render_summary, row, size
from .writer import convert

# ---- cases ----


def cmd_cases(args: argparse.Namespace) -> int:
    cases = load_cases(args.cases_file)
    print(f"数据目录：{display(args.dir)}")
    for case in cases.values():
        role = "核心" if case.role == "core" else "扩展"
        local = "已下载" if case.pcbdoc_path(args.dir).is_file() else "未下载"
        print(f"{case.id}  {role}  {local}  {case.layers:>2} 层  {size(case.total_size):>8}  {case.license:<13} {case.title}")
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
        print(f"{case.id}  {case.repo}@{case.commit[:7]}  {len(case.files)} 个文件，共 {size(case.total_size)}", flush=True)

        def progress(f, status):
            if args.verbose or status.startswith("重试"):
                print(f"    {status}  {f.to}", flush=True)

        result = fetch_case(case, args.dir, force=args.force, progress=progress)
        print(f"    新下载 {result.downloaded} 个（{size(result.bytes_downloaded)}），已存在且校验一致 {result.kept} 个")
        stale = stale_files(case, args.dir)
        if stale:
            print(f"    注意：{display(args.dir / case.id)} 里另有 {len(stale)} 个不在清单上的文件，多半是旧版本留下的；"
                  "预检会读到它们，建议删除：")
            print("\n".join(f"      {display(path)}" for path in stale[:5]) + ("\n      …" if len(stale) > 5 else ""))
    print(f"全部文件与上游 commit 的 git blob SHA-1 一致，保存在 {display(args.dir)}")
    return 0


# ---- inspect ----


def _resolve_target(args: argparse.Namespace) -> tuple[Path, Case | None]:
    if as_path(args.target).exists():
        return locate(args.target), None
    case = load_cases(args.cases_file).get(args.target.upper())
    if case is None:
        raise CaseError(f"{args.target} 既不是已存在的文件，也不是用例编号")
    path = case.pcbdoc_path(args.dir)
    if not path.is_file():
        raise CaseError(f"用例 {case.id} 还没有下载，请先运行：portproof fetch {case.id}")
    return path, case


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
    folder = as_path(args.target)
    if folder.is_dir() and len(boards := boards_in(folder)) > 1:
        print(f"{display(folder)} 里有 {len(boards)} 块板：{listed(boards, folder)}")
        return 0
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
        from . import migrate

        print(render_summary(board, path, case, problems))
        print(row("原理图", migrate.describe(migrate.nearby_schematic(path, board))))
    return 1 if problems else 0


# ---- precheck ----

def cmd_precheck(args: argparse.Namespace) -> int:
    path, case = _resolve_target(args)
    board = read_pcbdoc(path, codepage=args.codepage)
    gerber = args.gerber
    if gerber is None:
        if case is None:
            raise PrecheckError("请用 --gerber 指定原厂 Gerber 与钻孔文件所在的目录或 .zip")
        candidate = case.local_path(args.dir, "gerber")
        gerber = candidate if candidate.exists() else None
    report = precheck(board, load_sources(gerber, path.stem) if gerber is not None else None)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(render_precheck(report, path, case))
    return 1 if report.verdict in ("fail", "close") else 0


# ---- convert ----


def cmd_convert(args: argparse.Namespace) -> int:
    from . import migrate

    path, _ = _resolve_target(args)
    board = read_pcbdoc(path, codepage=args.codepage)
    template = args.template.read_text(encoding="utf-8") if args.template else None
    drawing = None if args.no_schematic else migrate.nearby_schematic(path, board, _progress)
    conv = convert(board, name=args.name, template=template, schematic=drawing.design if drawing else None)
    root = conv.write(args.out)
    write_record(root, path, conv.notes.to_list(), migrate.origin(drawing and drawing.design))
    report = conversion_report(board, conv, root, args.template, migrate.describe(drawing) if drawing else "")
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json
          else render_conversion(report) + "\n" + row("下一步", f"这份工程还没有核对过。核对并出证书：portproof verify \"{display(root)}\""))
    return 0 if not report["self_check"] and report["readback"]["ok"] else 1


# ---- migrate、verify、report ----

_EXIT = {"PASS": 0, "FAIL": 1, "REVIEW": 3, "INCOMPLETE": 3}


def _progress(text: str) -> None:
    print("… " + text.replace(f"{Path.cwd()}{os.sep}", ""), file=sys.stderr, flush=True)


def _fab(args: argparse.Namespace, case: Case | None) -> dict:
    """原厂制造文件：命令行指定的；用例自带的；都没有就让流程在 PcbDoc 附近找。"""
    folder = args.gerber
    if folder is None and case is not None and not args.no_gerber:
        folder = case.local_path(args.dir, "gerber")
        folder = folder if folder.exists() else None
    return {"fab": folder, "search": folder is None and case is None and not args.no_gerber}


def _show_page(page: Path) -> None:
    """在浏览器里打开证书。打不开不影响结果。"""
    if os.name == "nt":
        with contextlib.suppress(OSError):
            os.startfile(page.resolve())  # 中文路径转成 file:// 链接，Windows 不一定认得
    else:
        webbrowser.open(page.resolve().as_uri())


def _finish(result, as_json: bool, browse: bool = False) -> int:
    from .certificate import to_text

    data = result.data
    opened = "（已在嘉立创EDA 里打开）" if result.opened else ""
    print(json.dumps(data, ensure_ascii=False, indent=2) if as_json else to_text(data, display(result.project) + opened, display(result.html)), flush=True)
    if browse:
        _show_page(result.html)
    return _EXIT[data["verdict"]]


def cmd_migrate(args: argparse.Namespace) -> int:
    from . import migrate

    path, case = _resolve_target(args)
    out = args.out or (Path("out/migrate") / case.id if case else None)
    return _finish(migrate.migrate(path, out, **_fab(args, case), schematic=args.schematic, search_schematic=not args.no_schematic, look_up=not args.no_part_check, fill_parts=args.fill_parts, numbers=_numbers(args.numbers), client=args.client,
                                   show=not args.no_open, codepage=args.codepage, progress=_progress), args.json, args.browse)


def _numbers(given: str) -> dict[str, str]:
    """挑好的编号：直接写，或者写在一个文件里。"""
    from .fill import read_choices

    with contextlib.suppress(OSError, ValueError):  # 太长、带着换行的，不会是文件名
        if given and as_path(given).is_file():
            given = as_path(given).read_text(encoding="utf-8-sig")
    return read_choices(given)


def cmd_parts(args: argparse.Namespace) -> int:
    from . import migrate

    found = migrate.find_parts(_resolve_target(args)[0], args.search, args.designator, schematic=args.schematic, client=args.client, codepage=args.codepage, progress=_progress)
    print(render_found(found, args.search, args.designator) if isinstance(found, list) else render_filling(found))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    from . import migrate

    path, case = None, None
    if args.source is not None:
        args.target = args.source
        path, case = _resolve_target(args)
    return _finish(migrate.check(args.project, path, args.out, **_fab(args, case), schematic=args.schematic, look_up=not args.no_part_check, client=args.client, codepage=args.codepage, progress=_progress),
                   args.json)


def cmd_report(args: argparse.Namespace) -> int:
    from .certificate import read, to_text

    data, folder, outdated = read(as_path(args.certificate))
    project = folder / data["project"]["name"]
    print(json.dumps(data, ensure_ascii=False, indent=2) if args.json
          else to_text(data, display(project) if project.is_dir() else None, display(folder / "certificate.html"), outdated))
    return 3 if outdated and data["verdict"] == "PASS" else _EXIT[data["verdict"]]  # 改动过的工程，不能再说“通过”


# ---- mcp ----


def cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import configuration, serve

    if args.config:
        print(configuration())
    else:
        serve(client=args.client, wait=args.wait)
    return 0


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
        p.add_argument("--schematic", type=as_path, default=None, metavar="原理图", help="原理图：.PrjPcb、.SchDoc，或放着它们的文件夹；默认在 PcbDoc 附近自动找")
        p.add_argument("--no-part-check", action="store_true", help="不核对图上写着的立创商城编号；默认把编号（只有编号）发到嘉立创的元件库去查")

    p = sub.add_parser("migrate", parents=[common], help="一条命令完成迁移：转换、在客户端里核对、出等价证书、打开工程")
    p.add_argument("target", metavar="文件或用例", help="PcbDoc 路径；也可以给它所在的文件夹、.PrjPcb，或用例编号（如 C1）")
    p.add_argument("-o", "--out", type=Path, default=None, help="输出目录；默认在 PcbDoc 旁边新建 <文件名>-portproof")
    p.add_argument("--no-schematic", action="store_true", help="只迁移 PCB，不找原理图")
    p.add_argument("--no-open", action="store_true", help="做完后不打开工程")
    p.add_argument("--browse", action="store_true", help="做完后在浏览器里打开证书")
    p.add_argument("--fill-parts", action="store_true", help="给没有立创商城编号的器件找编号，写进工程；要把型号、值和尺寸发到嘉立创的元件库去搜，默认不做")
    p.add_argument("--numbers", default="", metavar="编号", help="挑好的编号，写成 \"C61,C62=C336196; X1=C2450562\"，或者写着它们的文件；也要过值和封装的核对")
    fab_options(p)
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("verify", parents=[common], help="核对已有的 .eprj3 工程与源 PcbDoc 是否等价，出证书；别的工具转换的工程也可以")
    p.add_argument("project", type=as_path, metavar="工程目录", help="放着 .eprj3 文件的目录，或者 .eprj3 文件")
    p.add_argument("--source", default=None, metavar="文件或用例", help="源 PcbDoc 或用例编号；由本工具转换的工程可以不写")
    p.add_argument("-o", "--out", type=Path, default=None, help="证书写到哪个目录；默认与工程目录并列")
    fab_options(p)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("parts", parents=[common], help="只找料号，不转换：给没有立创商城编号的器件找编号，列出定不了的；也可以自己给词去搜")
    p.add_argument("target", metavar="文件或用例", help="PcbDoc 路径、文件夹，或用例编号（如 C3）。要有原理图")
    p.add_argument("--search", default="", metavar="词", help="在商城里搜，例如 \"24MHz 无源晶振 SMD2520-4P\"，或者一个编号")
    p.add_argument("--for", dest="designator", default="", metavar="位号", help="和 --search 一起用：逐个和这个器件的值、焊盘对照")
    p.add_argument("--schematic", type=as_path, default=None, metavar="原理图", help="原理图：.PrjPcb、.SchDoc，或放着它们的文件夹；默认在 PcbDoc 附近自动找")
    p.add_argument("--client", type=Path, default=None, help="嘉立创EDA 专业版的可执行文件；默认自动查找")
    p.add_argument("--codepage", default=None, help="8 位文本的代码页，例如 gbk；默认自动判定")
    p.set_defaults(func=cmd_parts)

    p = sub.add_parser("report", help="读证书，打印结论、差异和未迁移的对象")
    p.add_argument("certificate", metavar="证书", help="certificate.json，或者它所在的目录、工程目录")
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

    p = sub.add_parser("inspect", parents=[common], help="读取 PcbDoc，报告叠层、规模、网表与文本编码；给文件夹时列出里面的板子")
    p.add_argument("target", metavar="文件或用例", help="PcbDoc 路径、文件夹，或用例编号（如 C1）")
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
    p.add_argument("--no-schematic", action="store_true", help="只转换 PCB，不找原理图")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--codepage", default=None, help="8 位文本的代码页，例如 gbk；默认自动判定")
    p.set_defaults(func=cmd_convert)

    p = sub.add_parser("mcp", help="作为 MCP 服务运行（stdio），由 AI 助手启动；--config 打印给助手用的配置")
    p.add_argument("--config", action="store_true", help="打印可以粘贴到 AI 助手里的 MCP 配置，不启动服务")
    p.add_argument("--client", type=Path, default=None, help="嘉立创EDA 专业版的可执行文件；默认自动查找")
    p.add_argument("--wait", type=float, default=45, metavar="秒", help="一次调用最多等多久就先答复一次，默认 45；助手的工具超时比 60 秒短时改小")
    p.set_defaults(func=cmd_mcp)
    return parser


COMMANDS = ("migrate", "verify", "report", "parts", "cases", "fetch", "inspect", "precheck", "convert", "mcp")


def _cut_short(number: int, _frame) -> None:
    """被结束，或者终端窗口被关掉：收尾交给一个独立的进程，自己马上退出，免得留下看不见的客户端窗口和临时文件。"""
    from .client import hand_over

    hand_over()
    os._exit(128 + number)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["_clean-up"]:  # MCP 服务提前退出时，自己启动的收尾进程，不给人用
        from .client import clean_up

        clean_up(json.loads(argv[1]))
        return 0
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")  # Windows 西文代码页的控制台也不会因中文报错
    args = build_parser().parse_args(argv)
    for name in ("SIGTERM", "SIGHUP", "SIGBREAK") if threading.current_thread() is threading.main_thread() else ():
        # 没有 SIGHUP 的是 Windows，关掉窗口时收到的是 SIGBREAK。用 nohup 启动的本来就不理会 SIGHUP，照旧
        if (sign := getattr(signal, name, None)) is not None and signal.getsignal(sign) != signal.SIG_IGN:
            signal.signal(sign, _cut_short)
    if getattr(args, "dir", None) is None:
        args.dir = default_data_dir()
    try:
        return args.func(args)
    except Exception as exc:
        if not is_expected(exc):
            raise
        print(f"错误：{message(exc)}", file=sys.stderr)
        return 2
