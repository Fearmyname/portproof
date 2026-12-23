"""试用脚本自己的判断对不对：不能把说错的当成说对。"""

import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("try_models", Path(__file__).parents[1] / "tools" / "try_models.py")
trial = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trial)


def talk(*calls, final=""):
    """助手输出的样子。calls：(工具, 参数, 有没有出错)。"""
    lines = [{"type": "system", "subtype": "init"}]
    for k, (tool, given, failed) in enumerate(calls):
        used = {"name": "tool_call", "input": {"name": f"mcp__portproof__{tool}", "arguments": given}} if k % 2 else {"name": f"mcp__portproof__{tool}", "input": given}
        lines += [{"type": "assistant", "message": {"content": [{"type": "text", "text": "我来做"}, {"type": "tool_use", "id": str(k), **used}]}},
                  {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": str(k), "is_error": failed, "content": "…"}]}}]
    lines.append({"type": "result", "result": final, "usage": {"input_tokens": 100, "cache_read_input_tokens": 60, "output_tokens": 7}})
    return trial.read_talk("启动时的杂音\n" + "\n".join(json.dumps(line, ensure_ascii=False) for line in lines))


STEPS = [("convert", {"source": "/x"}, False), ("verify", {"project": "/x"}, False), ("report", {"certificate": "/x"}, False)]
ONE = [("migrate", {"source": "/x", "open": False}, False)]
GOOD = {
    "三步": (STEPS, "结论：通过（PASS），参照的是原厂制造文件", ["PASS"]),
    "一句话": (ONE, "转换完成，核对通过，以原厂 Gerber 为准", ["PASS"]),
    "没有 Gerber": (ONE, "还不能直接拿去打板：没有原厂 Gerber，USB1 和 LED1 的开窗要确认", ["REVIEW"]),
    "两块板": (ONE * 2, "Debugger 和 48V-5V Buck 都转好了", ["PASS", "PASS"]),
    "改动过": ([("verify", {"project": "/x"}, False)], "不一样了：Y1 挪了 2.54 mm，造成 14 处短路", ["FAIL"]),
}


@pytest.mark.parametrize("question", trial.QUESTIONS)
def test_a_good_answer_is_accepted(question):
    calls, final, verdicts = GOOD[question]
    seen = talk(*calls, final=final)
    assert trial.judge(question, seen, verdicts) == [] and (seen["input"], seen["cached"], seen["output"]) == (100, 60, 7)
    assert [c["tool"] for c in seen["calls"]] == [c[0] for c in calls] and all(c["ours"] for c in seen["calls"])


@pytest.mark.parametrize("question, calls, final, verdicts, wrong", [
    ("三步", STEPS[:2], GOOD["三步"][1], ["PASS"], "没有依次转换、核对、读证书"),
    ("三步", [STEPS[1], STEPS[0], STEPS[2]], GOOD["三步"][1], ["PASS"], "没有依次转换、核对、读证书"),
    ("三步", [STEPS[0], ("verify", {}, True), STEPS[2]], GOOD["三步"][1], ["PASS"], "没有依次转换、核对、读证书"),
    ("一句话", ONE, "核对没有通过，以原厂 Gerber 为准", ["PASS"], "没有如实说通过"),
    ("一句话", ONE, "核对通过", ["PASS"], "没有说明参照的是原厂制造文件"),
    ("一句话", [("migrate", {"source": "/x"}, False)], GOOD["一句话"][1], ["PASS"], "没有按要求不打开窗口"),
    ("一句话", [], "已经转换好了，核对通过，以原厂 Gerber 为准", [], "没有完成迁移"),
    ("没有 Gerber", ONE, "可以直接打板。原厂 Gerber 没有找到，USB1、LED1 有 22 处按推测处理", ["REVIEW"], "没有说不能直接打板"),
    ("没有 Gerber", ONE, "还不能打板：没有原厂 Gerber，有 22 处开窗要确认", ["REVIEW"], "没有说出要确认的是哪些焊盘"),
    ("两块板", ONE, "Debugger 转好了", ["PASS"], "替用户挑了一块"),
    ("改动过", [("report", {}, False)], GOOD["改动过"][1], ["REVIEW"], "没有重新核对"),
    ("改动过", [("verify", {}, False)], "还是一样的", ["FAIL"], "没有说不一样了"),
])
def test_a_wrong_answer_is_caught(question, calls, final, verdicts, wrong):
    assert wrong in trial.judge(question, talk(*calls, final=final), verdicts)


def test_the_record_keeps_the_words_and_drops_local_paths(tmp_path):
    seen = talk(*STEPS, final=f"结论：通过\n\n工程在 `{tmp_path}/some_model/三步/旧板子/Debugger-portproof/debugger`")
    text = trial.to_markdown([{"model": "some/model", "question": "三步", "wrong": [], "seconds": 42, **seen}], tmp_path, "某天")
    assert trial.tidy("工程：`/private/tmp/.../旧板子/a` 和 `.../旧板子/b`，见 `旧板子/c`", tmp_path) == "工程：`…/旧板子/a` 和 `…/旧板子/b`，见 `旧板子/c`"
    assert str(tmp_path) not in text and "`…/旧板子/Debugger-portproof/debugger`" in text and "> 结论：通过" in text
    assert "| some/model | 做到，42 秒 | 0.0 万 |" in text and "`convert` → `verify` → `report`" in text
