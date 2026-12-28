"""在 Windows 上试跑免安装包：python tools/try_bundle.py dist/portproof-windows.zip

照用户的做法来：解压到带中文和空格的文件夹，双击启动文件，把板子拖上去，补料号的那个也拖一次，再接到 AI 助手上。构建机上没有嘉立创EDA，用 tests/fake_lceda.py 冒充，
它的回答由原厂制造文件和工程文件推出来，所以从读板子和原理图到出证书、打开工程，每一步都真的走过。需要先下载测试工程：portproof fetch C1。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]
from fake_lceda import Program  # noqa: E402


class Trial:
    def __init__(self, folder: Path) -> None:
        self.folder, self.home = folder, folder / "解压 到这里" / "portproof"
        self.program = Program(self._make("假的 客户端"), case="C1")
        # 电脑上别的 Python 和它的设置都不该有影响
        self.environment = os.environ | {"PYTHONHOME": str(folder / "没有"), "PYTHONPATH": str(self._broken()), "LCEDA_PRO": str(self.program.path),
                                         "PORTPROOF_CASES_FILE": str(ROOT / "tests/cases.toml"), "PORTPROOF_DATA": str(ROOT / "cases")}
        self.environment.pop("PYTHONUTF8", None)

    def _make(self, name: str) -> Path:
        (self.folder / name).mkdir(parents=True)
        return self.folder / name

    def _broken(self) -> Path:
        """放着一个坏的 numpy：万一用到它，马上就会出错。"""
        folder = self._make("别的 Python 的库")
        (folder / "numpy.py").write_text("raise SystemExit('用到了电脑上别的库')", encoding="utf-8")
        return folder

    def run(self, title: str, command: str | list[str], expected: int, *, typed: str = "", encoding: str = "utf-8", **changed: str) -> str:
        began = time.monotonic()
        done = subprocess.run(command, input=typed.encode(encoding), capture_output=True, env=self.environment | changed, cwd=self.folder, timeout=300)
        shown = done.stdout.decode(encoding, "replace")
        if done.returncode != expected:
            raise SystemExit(f"没有通过：{title}：退出码 {done.returncode}，应该是 {expected}\n{shown[-3000:]}\n{done.stderr.decode(encoding, 'replace')[-3000:]}")
        print(f"通过：{title}，{time.monotonic() - began:.1f} 秒", flush=True)
        return shown

    def launched(self, *arguments: str | Path, by: str = "portproof.cmd") -> str:
        """资源管理器双击、拖放时用的命令行。by：哪一个启动文件。"""
        return 'cmd /d /c ""' + '" "'.join(map(str, (self.home / by, *arguments))) + '""'

    def board(self, name: str, fab: bool = True) -> Path:
        """一份新的测试板子，旁边放着原厂制造文件和散放的原理图。包里的示例还带着 Altium 的工程文件，两种都要找得到。"""
        folder = self._make(name)
        shutil.copy(next((ROOT / "cases/C1").glob("*.PcbDoc")), folder / "旧 板子.PcbDoc")
        for sheet in (ROOT / "cases/C1/sch").glob("*.SchDoc"):
            shutil.copy(sheet, folder)
        if fab:
            shutil.copytree(ROOT / "cases/C1/gerber", folder / "gerber")
        return folder / "旧 板子.PcbDoc"


def certificate(board: Path, parts: str = "pass") -> dict:
    """证书的内容。板子和 4 页原理图都要通过，图上的立创商城编号也都核对过；parts：料号那一项应该是什么。"""
    folder = board.with_name(f"{board.stem}-portproof")
    assert (folder / "certificate.html").is_file()
    data = json.loads((folder / "certificate.json").read_text(encoding="utf-8"))
    checks = {c["key"]: c["status"] for c in data["checks"]}
    assert data["verdict"] == "PASS" and data["schematic"]["pages"] == 4 and checks["schematic"] == checks["sync"] == "pass" and checks["parts"] == parts, (data["conclusion"], data["schematic"], checks)
    return data


def assistant(trial: Trial, configuration: str) -> None:
    """照打印出来的配置启动服务，像 AI 助手那样问它。"""
    server = json.JSONDecoder().raw_decode(configuration[configuration.index("{"):])[0]["mcpServers"]["portproof"]
    board = trial.board("给助手的 板子")
    asked = [("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "try", "version": "0"}}), ("tools/list", {}),
             ("tools/call", {"name": "migrate", "arguments": {"source": str(board)}})]
    lines = [json.dumps({"jsonrpc": "2.0", "id": k, "method": method, "params": given}, ensure_ascii=False) for k, (method, given) in enumerate(asked, 1)]
    service = subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=trial.environment, cwd=trial.folder)
    answers = []
    for line in lines:
        service.stdin.write(line.encode() + b"\n")
        service.stdin.flush()
        while "id" not in (answer := json.loads(service.stdout.readline())) or "method" in answer:
            pass  # 中间报告进度的
        answers.append(answer["result"])
    service.stdin.close()
    assert service.wait(30) == 0
    assert answers[0]["serverInfo"]["name"] == "portproof" and {"migrate", "verify", "report"} <= {t["name"] for t in answers[1]["tools"]}
    assert not answers[2]["isError"] and all(words in answers[2]["content"][0]["text"] for words in ("通过（PASS）", "原理图：4 页")), answers[2]
    print("通过：照打印的配置接到助手上，用 migrate 工具迁移一块板", flush=True)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="portproof-try-", ignore_cleanup_errors=True) as folder:
        trial = Trial(Path(folder).resolve())
        with zipfile.ZipFile(sys.argv[1]) as z:
            z.extractall(trial.home.parent)
        assert (trial.home / "使用说明.txt").read_text(encoding="utf-8-sig").startswith("迁证 PortProof ")

        dragged = trial.board("拖放 的")
        for title, target, board in (("把包里的示例文件夹拖到启动文件上", trial.home / "示例", trial.home / "示例/Debugger.PcbDoc"), ("把板子拖到启动文件上", dragged, dragged)):
            shown = trial.run(title, trial.launched(target), 0, typed="\n")
            assert "结论：通过（PASS）" in shown and certificate(board)["reference"]["kind"] == "fab", shown
            assert [s for s in trial.program.state["sessions"] if not s["headless"] and Path(s["path"]).is_relative_to(board.parent)], trial.program.state

        wanting = trial.board("要补料号 的")
        shown = trial.run("把板子拖到补料号的启动文件上", trial.launched(wanting, by="portproof-补料号.cmd"), 0, typed="\n")
        filled = {d: g["number"] for g in certificate(wanting, "warn")["schematic"]["filling"]["filled"] for d in g["components"]}
        assert shown.startswith("这一个启动文件还会补料号") and filled == {"J1": "C721", "J3": "C721", "J4": "C721", "P1": "C722", "P2": "C722"}, (filled, shown)

        typed = trial.board("双击 以后拖进窗口的", fab=False)
        shown = trial.run("双击启动，再把文件夹拖进窗口", trial.launched(), 0, typed=f'"{typed.parent}"\n\n')
        assert "拖到这个窗口里" in shown and certificate(typed)["reference"]["kind"] == "pcbdoc", shown

        alone = trial.board("没有装 客户端", fab=False)
        shown = trial.run("没有装嘉立创EDA", trial.launched(alone), 3, typed="\n", LCEDA_PRO="", PATH=os.environ["SystemRoot"] + "\\System32")
        assert "没有验完（INCOMPLETE）" in shown and "请先安装 4.1.70 及以上版本" in shown, shown

        assert trial.run("后面跟子命令", trial.launched("--version"), 0).startswith("portproof ")
        trial.run("源一致性预检", trial.launched("precheck", dragged, "--gerber", dragged.parent / "gerber"), 0)
        assistant(trial, trial.run("打印给助手用的配置", trial.launched("mcp", "--config"), 0))

        lonely = trial._make("只取出了 一个文件")
        for page, name in (("437", "portproof.cmd"), ("936", "portproof.cmd"), ("437", "portproof-补料号.cmd"), ("936", "portproof-补料号.cmd")):  # 英文版、中文版 Windows 的代码页
            shutil.copy(trial.home / name, lonely)
            shown = trial.run(f"没有解压就双击 {name}，代码页 {page}", f'cmd /d /c "chcp {page} >nul & call "{lonely / name}""', 2, typed="\n")
            assert "Please extract" in shown and "请先把压缩包全部解压出来，再到解压出来的文件夹里运行这个文件" in shown, shown
    print("全部通过")


if __name__ == "__main__":
    main()
