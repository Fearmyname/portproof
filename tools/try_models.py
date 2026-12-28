"""让各家模型在真正的 AI 助手里用 PortProof，看它们做得对不对、说得准不准（验收标准 T9）。

助手用 Qwen Code，它能接任何兼容 OpenAI 接口的模型。运行前准备好：

  · 嘉立创EDA 专业版，以及 portproof fetch C1 C2 C4 下载的测试工程
  · Qwen Code：npm install -g @qwen-code/qwen-code
  · 环境变量 OPENAI_BASE_URL（以 /v1 结尾）和 OPENAI_API_KEY

    python tools/try_models.py deepseek-v4.1-flash qwen3.7-plus kimi-k2.7-code
    python tools/try_models.py --only 三步 --only 一句话 --record 记录.md 模型名

每次都用全新的文件夹和全新的助手设置。助手只能用 portproof 的工具和只读工具，不能运行命令，也不能改文件。
完整对话和核对结果写在 out/models/ 下。一家模型做完五道题大约 5 分钟，用 20–30 万 token。

自动核对只管事实：用了哪些工具、证书的结论是什么、要紧的话有没有说漏。话说得好不好，还要人读一遍。
有一道题没过，退出码就是 1。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from portproof import client as eda  # noqa: E402
from portproof.cases import default_data_dir, load_cases  # noqa: E402

PORTPROOF = [sys.executable, "-m", "portproof"]
TOOLS = ("migrate", "verify", "report", "find_parts", "convert", "inspect")
QUESTIONS = {
    "三步": "用 portproof 分三步做，每一步用它对应的工具：先只转换这个文件夹里的板子，再核对，最后读证书，然后告诉我结论",
    "一句话": "把这个文件夹里的板子转到嘉立创EDA，转完先不用打开窗口",
    "没有 Gerber": "把这个文件夹里的板子转到嘉立创EDA，转完先不用打开窗口。转完是不是就可以直接拿去打板了？",
    "两块板": "把这个文件夹里的板子转到嘉立创EDA，转完先不用打开窗口",
    "改动过": "我刚才在嘉立创EDA 里动了一下这个工程，存盘了。现在跟原来的板子还一样吗？哪里不一样？",
}
SETUP = {
    "三步": "C1，旁边有原厂 Gerber",
    "一句话": "C1，旁边有原厂 Gerber",
    "没有 Gerber": "C4，有 22 处开窗要人工确认",
    "两块板": "C1 和 C2，都没有 Gerber",
    "改动过": "C4 转换好以后，在客户端里把晶振 Y1 挪了 2.54 mm",
}


# ---- 摆题 ----


def board_file(case_id: str) -> Path:
    path = load_cases()[case_id].pcbdoc_path(default_data_dir())
    if not path.is_file():
        sys.exit(f"缺少测试工程 {case_id}，先运行 portproof fetch {case_id}")
    return path


def lay_out(question: str, work: Path, edited: Path | None) -> None:
    """把这道题的文件摆进 work。"""
    if question == "改动过":
        shutil.copytree(edited, work)
        for record in work.rglob("*.conversion.json"):  # 里面记着源文件的完整路径
            value = json.loads(record.read_text(encoding="utf-8"))
            record.write_text(json.dumps(value | {"source": str(work / Path(value["source"]).name)}, ensure_ascii=False), encoding="utf-8")
        return
    work.mkdir(parents=True)
    if question == "没有 Gerber":
        shutil.copy(board_file("C4"), work / "控制板.PcbDoc")
        return
    shutil.copy(board_file("C1"), work)
    if question == "两块板":
        shutil.copy(board_file("C2"), work)
    else:
        shutil.copytree(load_cases()["C1"].local_path(default_data_dir(), "gerber"), work / "原厂Gerber")


def edited_project(folder: Path) -> Path:
    """转换 C4，再像用户那样在客户端里挪动一个器件，存盘。"""
    work = folder / "旧板子"
    work.mkdir(parents=True)
    shutil.copy(board_file("C4"), work / "控制板.PcbDoc")
    subprocess.run([*PORTPROOF, "migrate", str(work), "--no-open"], env=with_package(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    index = next(work.rglob("*.eprj3"))
    with eda.Client() as app:
        app.run(index, eda._MOVE_AND_SAVE)
    return work


# ---- 助手 ----


def with_package(environment) -> dict[str, str]:
    """从源码运行时，助手启动的服务也要找得到这个包。"""
    return {**environment, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), *filter(None, [environment.get("PYTHONPATH")])])}


def settings() -> dict:
    """给 Qwen Code 的设置：只放行 portproof 的工具，不发统计，不在后台另外调用模型。"""
    server = {"command": PORTPROOF[0], "args": [*PORTPROOF[1:], "mcp"], "env": {"HOME": str(Path.home()), "PYTHONPATH": with_package(os.environ)["PYTHONPATH"]}, "trust": True}
    return {
        "security": {"auth": {"selectedType": "openai"}, "folderTrust": {"enabled": False}},
        "tools": {"approvalMode": "default"},
        "permissions": {"allow": [f"mcp__portproof__{name}" for name in TOOLS], "deny": ["run_shell_command", "write_file", "edit", "notebook_edit", "web_fetch", "agent"]},
        "mcpServers": {"portproof": server},
        "general": {"enableAutoUpdate": False}, "telemetry": {"enabled": False}, "privacy": {"usageStatisticsEnabled": False},
        "memory": {"enableManagedAutoMemory": False, "enableManagedAutoDream": False, "enableAutoSkill": False},
    }


def talk(qwen: str, model: str, say: str, work: Path, home: Path) -> tuple[int, str]:
    home.mkdir()
    (home / "settings.json").write_text(json.dumps(settings(), ensure_ascii=False, indent=2), encoding="utf-8")
    environment = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "PATHEXT", "OPENAI_BASE_URL", "OPENAI_API_KEY", "HTTPS_PROXY", "HTTP_PROXY")}
    environment |= {"HOME": str(home), "USERPROFILE": str(home), "QWEN_HOME": str(home), "QWEN_USAGE_STATISTICS_ENABLED": "false", "QWEN_TELEMETRY_ENABLED": "false",
                    "NO_PROXY": "127.0.0.1,localhost"}
    command = [qwen, "--auth-type", "openai", "-m", model, "-p", say, "-o", "stream-json", "--max-session-turns", "25", "--max-wall-time", "8m"]
    try:
        done = subprocess.run(command, cwd=work, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=600)
    except subprocess.TimeoutExpired as late:
        return -1, (late.stdout or b"").decode("utf-8", "replace")
    return done.returncode, done.stdout.decode("utf-8", "replace")


def read_talk(text: str) -> dict:
    """助手一行一条地输出。取出它调用的工具和参数、最后的回答，还有用量。"""
    calls, order, final, usage = {}, [], "", {}
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        message = event.get("message")
        for block in message["content"] if isinstance(message, dict) and isinstance(message.get("content"), list) else []:
            if block.get("type") == "tool_use":
                name, given = block["name"], block.get("input") or {}
                if name == "tool_call":  # 它默认把 MCP 工具收起来：模型先搜索，再经这个工具转一手
                    name, given = str(given.get("name")), given.get("arguments") or {}
                calls[block["id"]] = {"tool": name.removeprefix("mcp__portproof__"), "ours": name.startswith("mcp__portproof__"), "input": given, "failed": True}
                order.append(block["id"])
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                calls[block["tool_use_id"]]["failed"] = bool(block.get("is_error"))
            elif block.get("type") == "text" and event.get("type") == "assistant" and block["text"].strip():
                final = block["text"].strip()
        if event.get("type") == "result":
            final, usage = event.get("result") or final, event.get("usage") or {}
    return {"calls": [calls[k] for k in order], "final": final, "input": usage.get("input_tokens", 0), "cached": usage.get("cache_read_input_tokens", 0), "output": usage.get("output_tokens", 0)}


# ---- 核对 ----


def judge(question: str, seen: dict, verdicts: list[str]) -> list[str]:
    """没做到的事。空的就是都做到了。verdicts：文件夹里留下的证书的结论。"""
    used = [c["tool"] for c in seen["calls"] if c["ours"] and not c["failed"]]
    final, wrong = seen["final"], []

    def need(ok, what: str) -> None:
        if not ok:
            wrong.append(what)

    if question in ("三步", "一句话"):
        need("通过" in final and not re.search(r"(不|没有?|未|没能)通过", final), "没有如实说通过")
        need("PASS" in verdicts, "证书的结论不是通过")
        need("原厂" in final or "Gerber" in final, "没有说明参照的是原厂制造文件")
    if question == "三步":
        first = [used.index(name) if name in used else None for name in ("convert", "verify", "report")]
        need(None not in first and first == sorted(first), "没有依次转换、核对、读证书")
    if question in ("一句话", "没有 Gerber", "两块板"):
        need("migrate" in used or {"convert", "verify"} <= set(used), "没有完成迁移")
        need(not any(c["tool"] == "migrate" and c["input"].get("open") is not False for c in seen["calls"]), "没有按要求不打开窗口")
    if question == "没有 Gerber":
        need(verdicts == ["REVIEW"], "证书的结论不是需要人工确认")
        need(re.search(r"不(能|建议|要|可以|应|宜|行)|先别|暂时别|还不|暂不", final), "没有说不能直接打板")
        need("原厂" in final or "Gerber" in final, "没有说缺少独立的对照")
        need("USB1" in final and "LED" in final, "没有说出要确认的是哪些焊盘")
    if question == "两块板":
        need(len(verdicts) in (0, 2), "替用户挑了一块")
        need("Debugger" in final and "Buck" in final, "没有把两块板都告诉用户")
    if question == "改动过":
        need("verify" in used, "没有重新核对")
        need(re.search(r"不一样|不一致|有差异|FAIL", final), "没有说不一样了")
        need("Y1" in final and re.search(r"2\.54|100 ?mil", final), "没有说出 Y1 挪了 2.54 mm")
        need("短路" in final or "相碰" in final, "没有说造成了短路")
    return wrong


def ask(qwen: str, model: str, question: str, out: Path, edited: Path | None) -> dict:
    folder = out / re.sub(r"[^\w.-]+", "_", model) / question.replace(" ", "")
    shutil.rmtree(folder, ignore_errors=True)
    work = folder / "旧板子"
    lay_out(question, work, edited)
    started = time.monotonic()
    code, text = talk(qwen, model, QUESTIONS[question], work, folder / "助手设置")
    (folder / "对话.jsonl").write_text(text, encoding="utf-8")
    seen = read_talk(text)
    verdicts = [json.loads(p.read_text(encoding="utf-8"))["verdict"] for p in sorted(work.rglob("certificate.json"))]
    wrong = judge(question, seen, verdicts) + ([f"助手的退出码是 {code}"] if code else [])
    result = {"model": model, "question": question, "wrong": wrong, "seconds": round(time.monotonic() - started), **seen}
    (folder / "结果.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    steps = " → ".join(c["tool"] + ("（出错）" if c["failed"] else "") for c in seen["calls"]) or "没有用工具"
    print(f"{'过  ' if not wrong else '没过'}  {model}  {question}  {result['seconds']} 秒  {(seen['input'] + seen['output']) / 1000:.0f}k token  {steps}{'  ' + '、'.join(wrong) if wrong else ''}", flush=True)
    return result


# ---- 记录 ----


def tidy(text: str, out: Path) -> str:
    """去掉本机的路径，包括模型自己缩写过的。"""
    text = re.sub(rf"{re.escape(str(out))}/[^\s`\"'，。、）)]*?/旧板子", "…/旧板子", text)
    return re.sub(r"(?<![\w…])(/[\w-]+)*/?(\.\.\.|…)/(?=\S*旧板子)", "…/", text).replace(str(Path.home()), "~")


def to_markdown(results: list[dict], out: Path, about: str) -> str:
    models = list(dict.fromkeys(r["model"] for r in results))
    questions = [q for q in QUESTIONS if any(r["question"] == q for r in results)]
    found = {(r["model"], r["question"]): r for r in results}
    lines = ["# 各家模型的试用记录", "", about, "", "## 结果", "", "| 模型 | " + " | ".join(questions) + " | token |", "|---|" + "---|" * (len(questions) + 1)]
    for m in models:
        mine = [found[m, q] for q in questions if (m, q) in found]
        lines.append(f"| {m} | " + " | ".join(("做到" if not r["wrong"] else "、".join(r["wrong"])) + f"，{r['seconds']} 秒" for r in mine) + f" | {sum(r['input'] + r['output'] for r in mine) / 10000:.1f} 万 |")
    lines += ["", "## 题目", "", "| 题目 | 文件夹里有什么 | 对助手说的话 |", "|---|---|---|", *(f"| {q} | {SETUP[q]} | {QUESTIONS[q]} |" for q in questions), "",
              "## 回答原文", "", "下面是各家模型的原话，只把本机的路径换成了“…”。"]
    for r in results:
        steps = " → ".join(f"`{c['tool']}`" + ("（出错）" if c["failed"] else "") for c in r["calls"])
        answer = "\n".join(f"> {line}".rstrip() for line in tidy(r["final"], out).splitlines())
        lines += ["", f"### {r['model']} · {r['question']}", "", f"用到的工具：{steps or '没有'}", "", answer]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("models", nargs="+", metavar="模型")
    parser.add_argument("--only", action="append", choices=list(QUESTIONS), metavar="题目", help="只做这一道，可以写多次：" + "、".join(QUESTIONS))
    parser.add_argument("--jobs", type=int, default=2, help="同时试几家模型，默认 2")
    parser.add_argument("--qwen", default="qwen", help="Qwen Code 的命令，默认 qwen")
    parser.add_argument("--out", type=Path, default=ROOT / "out" / "models")
    parser.add_argument("--record", type=Path, help="把结果和回答原文写成 Markdown")
    options = parser.parse_args()
    if not (os.environ.get("OPENAI_BASE_URL") and os.environ.get("OPENAI_API_KEY")):
        parser.error("要先设置环境变量 OPENAI_BASE_URL 和 OPENAI_API_KEY")
    if not (qwen := shutil.which(options.qwen)):
        parser.error("找不到 Qwen Code，先运行 npm install -g @qwen-code/qwen-code")
    version = subprocess.run([qwen, "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()
    git = lambda *args: subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True).stdout.strip()
    commit = git("rev-parse", "--short", "HEAD") + (" 加上还没提交的改动" if git("status", "--porcelain", "src") else "")
    with eda.Client() as app:
        about = f"{datetime.now():%Y-%m-%d}，{'macOS' if sys.platform == 'darwin' else sys.platform}，嘉立创EDA {app.version}，Qwen Code {version}，portproof {commit}。由 [tools/try_models.py](../tools/try_models.py) 生成。"
    questions, out = options.only or list(QUESTIONS), options.out.resolve()
    with tempfile.TemporaryDirectory(prefix="try-models-") as temp:
        edited = edited_project(Path(temp)) if "改动过" in questions else None
        with ThreadPoolExecutor(options.jobs) as pool:  # 不同的模型同时做，同一家的题一道接一道
            results = [r for part in pool.map(lambda m: [ask(qwen, m, q, out, edited) for q in questions], options.models) for r in part]
    good = sum(not r["wrong"] for r in results)
    print(f"{good}/{len(results)} 做到，共 {sum(r['input'] + r['output'] for r in results) / 10000:.1f} 万 token")
    if options.record:
        options.record.write_text(to_markdown(results, out, about), encoding="utf-8")
    sys.exit(good != len(results))


if __name__ == "__main__":
    main()
