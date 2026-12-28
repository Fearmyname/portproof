"""用嘉立创EDA 客户端自带的导入转换一块板，存成本地工程，再用迁证的办法核对。docs/comparison.md 里的结果就是这样量的。

    python tools/client_import.py 板子.PcbDoc --gerber 原厂文件夹
    python tools/client_import.py D15 D16 --cases-file tests/blind2.toml     # 用例编号，先用 portproof fetch 下载
    python tools/client_import.py S2 --file cases/S2/ascii/ASCII_LimeSDR-USB_1v4.PcbDoc     # 导入同版的 ASCII 文件，照二进制的那份核对

需要嘉立创EDA 专业版 4.1.128，离线或半离线模式；更早的版本没有试过。
导入的选项都取对它有利的：过孔阻焊跟随原设计；板框先取“机械层 1”，对不上再取“Keepout 层”，留下差异少的那一份。
工程和证书写在 out/client-import/<名字>/ 下。有一块没有通过，退出码就是 1。
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from portproof import certificate, client as eda  # noqa: E402
from portproof.cases import default_data_dir, load_cases  # noqa: E402
from portproof.migrate import find_fab  # noqa: E402
from portproof.pcbdoc import read_pcbdoc  # noqa: E402
from portproof.verify import verify  # noqa: E402

OUTLINES = {"mechanical": "机械层 1", "keepout": "Keepout 层"}
PART = 900_000  # 客户端一次最多收 1 MB 代码，板子文件要分段送进去
MARK = "client-import.json"  # 有这个文件的目录才是本脚本写的，重做时可以换掉

_UPLOAD = "globalThis.upload = (globalThis.upload || '') + %s; return globalThis.upload.length;"
_IMPORT = """
const text = atob(globalThis.upload), bytes = Uint8Array.from(text, c => c.charCodeAt(0));
const file = new File([bytes], 'board.PcbDoc', { type: 'application/octet-stream' });
await eda.sys_FileManager.importProjectByProjectFile(file, 'Altium Designer',
  { importOption: 'ImportDocument', boardOutlineSource: %s, viaSolderMaskExpansion: 'custom', schematicObjectStyle: 'system', associateFootprint: true, associate3DModel: false },
  { operation: 'Offline Client Local Path', folderPath: %s, fileFormat: 'eprj3' });
return true;
"""


def import_board(app: eda.Client, source: Path, folder: Path, outline: str) -> Path:
    """在一个隐藏窗口里导入，返回工程目录。"""
    session = app.call("open", "--headless", "true", timeout=120)["sessionId"]
    with eda.workspace() as temp:
        script = Path(temp) / "script.js"

        def execute(code: str, seconds: int) -> None:
            script.write_text(code, encoding="utf-8")
            app.call("invoke", "--session", session, "--code-file", str(script), "--timeout", str(seconds * 1000), timeout=seconds + 30)

        try:
            data = base64.b64encode(source.read_bytes()).decode()
            for at in range(0, len(data), PART):
                execute(_UPLOAD % json.dumps(data[at:at + PART]), 60)
            execute(_IMPORT % (json.dumps(outline), json.dumps(str(folder.resolve()))), 240 + len(data) // 200_000)
        finally:
            app.call("session", "close", "--session", session, "--destroy")
    return next(folder.rglob("*.eprj3")).parent


def measure(app: eda.Client, source: Path, fab: Path | None, folder: Path, given: Path | None = None) -> dict:
    """导入、核对，把差异少的那一份留在 folder 里，返回它的证书。given：交给客户端导入的文件，默认就是 source。"""
    if folder.exists():
        if not (folder / MARK).is_file():
            raise SystemExit(f"{folder} 已经存在，不是本脚本写的，请换个地方（-o）")
        shutil.rmtree(folder)
    board, tried = read_pcbdoc(source), []
    with tempfile.TemporaryDirectory(prefix="portproof-import-") as temp:
        for outline, name in OUTLINES.items():
            place = Path(temp) / outline
            place.mkdir()
            cert = verify(board, source, import_board(app, given or source, place, outline), fab=fab, client=app)
            tried.append((sum(c.status == "fail" for c in cert.checks), len(tried), outline, cert))
            if next(c for c in cert.checks if c.key == "outline").status != "fail":
                break  # 板框对上了，不用再试另一种
        _, _, outline, cert = min(tried)
        certificate.write(cert, Path(temp) / outline)
        (Path(temp) / outline / MARK).write_text(json.dumps({"outline": OUTLINES[outline], "tried": [OUTLINES[t[2]] for t in tried]}, ensure_ascii=False), encoding="utf-8")
        shutil.copytree(Path(temp) / outline, folder)
    return cert.to_dict() | {"outline": OUTLINES[outline]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("targets", nargs="+", metavar="文件或用例", help="PcbDoc 路径，或用例编号")
    parser.add_argument("--gerber", type=Path, help="原厂 Gerber 和钻孔所在的文件夹；默认在 PcbDoc 附近找，用例用它自己的")
    parser.add_argument("--file", type=Path, help="交给客户端导入的文件，例如同版的 ASCII 导出；核对仍照目标里的二进制 PcbDoc。只能配一个目标")
    parser.add_argument("--cases-file", type=Path, help="测试工程清单，默认 tests/cases.toml")
    parser.add_argument("-o", "--out", type=Path, default=ROOT / "out" / "client-import", help="输出目录")
    args = parser.parse_args()
    if args.file and (len(args.targets) != 1 or not args.file.is_file()):
        parser.error("--file 只能配一个目标" if args.file.is_file() else f"找不到 {args.file}")
    cases, failed = load_cases(args.cases_file), 0
    with eda.Client() as app:
        print(f"嘉立创EDA 专业版 {app.version}")
        for target in args.targets:
            case = cases.get(target.upper())
            source = case.pcbdoc_path(default_data_dir()) if case else Path(target)
            if not source.is_file():
                raise SystemExit(f"找不到 {source}" + ("，先用 portproof fetch 下载" if case else "；用例编号要在 --cases-file 指定的清单里"))
            fab = args.gerber or (case.local_path(default_data_dir(), "gerber") if case else None)
            if fab is None:
                found = find_fab(source, read_pcbdoc(source))[0]
                fab = found.path if found else None
            data = measure(app, source, fab, args.out / (case.id if case else source.stem), args.file)
            wrong = [c for c in data["checks"] if c["status"] == "fail"]
            failed += data["verdict"] != "PASS"
            print(f"\n{target}：{certificate.VERDICTS[data['verdict']]}（板框取自{data['outline']}；参照：{data['reference']['note']}）")
            for c in wrong:
                print(f"  {c['title']}：{certificate.one_line(c['summary'])}")
    print(f"\n工程和证书在 {args.out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
