"""不用记命令的用法：双击启动文件，或者把板子拖到它上面。Windows 免安装包里的两个启动文件运行的就是这里，见 tools/bundle.py。"""

from __future__ import annotations

import os
import shlex
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

from . import __version__
from .cli import COMMANDS, main as command
from .errors import is_expected, message
from .locate import as_path, belonging, listed, locate

WELCOME = f"""迁证 PortProof {__version__}：把 Altium 的板子转到嘉立创EDA 专业版，再逐层核对，出一份等价证书。

需要先装好嘉立创EDA 专业版（4.1.70 及以上），不需要 Altium。板子旁边有原理图（.SchDoc）的，一起转；有原厂的 Gerber 和钻孔文件，会自动拿来核对。
"""
FILL = "--fill-parts"  # portproof-补料号.cmd 放在最前面的
FILLING = """这一个启动文件还会补料号：没有立创商城编号的器件，到嘉立创的元件库里找，核对过的写进工程。为此会发出型号、值和尺寸，不发板子。
不想补的，用 portproof.cmd。
"""
ASK = "\n把 .PcbDoc 文件，或者放着它的文件夹，拖到这个窗口里，再按回车（直接按回车退出）：\n> "
WHICH = "\n转哪几块？输入前面的编号，几块之间用空格隔开；直接按回车是全部：\n> "
ISSUES = "https://github.com/Fearmyname/portproof/issues"


def dropped(text: str) -> list[Path]:
    """拖进窗口的路径，可以一次拖好几个。Windows 会加上引号，macOS 的终端会在空格、括号前面加反斜杠。"""
    whole = as_path(text)
    if whole.exists():
        return [whole]
    try:
        parts = [as_path(p) for p in shlex.split(text, posix=os.name != "nt")]
    except ValueError:  # 引号没有配对
        return [whole]
    return parts if parts and all(p.exists() for p in parts) else [whole]


def choose(target: Path, ask: Callable[[str], str]) -> list[Path]:
    """要转的板子。文件夹、工程里不止一块时列出来，让用户挑。"""
    boards, root = belonging(target)
    if len(boards) < 2:
        return [locate(target)]
    print(f"\n{target} 里有 {len(boards)} 块板：")
    for number, board in enumerate(boards, 1):
        print(f"{number:>3}. {listed([board], root).strip()}")
    while True:
        words = ask(WHICH).replace(",", " ").replace("，", " ").replace("、", " ").split()
        if all(w.isdecimal() and 1 <= int(w) <= len(boards) for w in words):
            return [boards[k] for k in dict.fromkeys(int(w) - 1 for w in words)] or boards
        print(f"请输入 1 到 {len(boards)} 之间的编号")


def handle(answer: str, migrate: Callable[[Path], int], ask: Callable[[str], str]) -> int:
    """迁移用户给的板子，返回最后一块的退出码。出了错也不退出：窗口一关，说明就看不到了。"""
    code = 0
    try:
        for target in dropped(answer):
            for board in choose(target, ask):
                print(f"\n======== {board.name} ========")
                code = migrate(board)
    except Exception as wrong:  # noqa: BLE001
        code = 2
        if is_expected(wrong):
            print(f"错误：{message(wrong)}")
        else:
            traceback.print_exc()
            print(f"\n这是程序的错，不是你的板子有问题。请把上面这一段发到 {ISSUES}，谢谢。")
    return code


def run(targets: list[str], migrate: Callable[[Path], int], ask: Callable[[str], str] = input, note: str = "") -> int:
    """先迁移拖到启动文件上的，再接着问还有没有，直到直接按回车。窗口是双击时专门开的，这样也不会一闪就没了。"""
    code = 0
    try:
        if not targets:
            print(WELCOME, end="\n" * bool(note))
        print(note, end="")
        for target in targets:
            code = handle(target, migrate, ask)
        while answer := ask(ASK).strip():
            code = handle(answer, migrate, ask)
    except (EOFError, KeyboardInterrupt):
        print()
    return code


def main(argv: list[str] | None = None) -> int:
    """后面跟的是子命令、选项，就和 portproof 命令一样；否则当成拖过来的板子。最前面是 --fill-parts 的，每一块都补料号。"""
    argv = sys.argv[1:] if argv is None else argv
    fill = argv[:1] == [FILL]
    if fill:
        argv = argv[1:]
    elif argv and (argv[0] in COMMANDS or argv[0].startswith("-")):
        return command(argv)
    for stream in (sys.stdout, sys.stderr):
        if reconfigure := getattr(stream, "reconfigure", None):
            reconfigure(errors="replace")
    return run(argv, lambda board: command(["migrate", str(board), "--browse"] + [FILL] * fill), note=FILLING * fill)


if __name__ == "__main__":
    sys.exit(main())
