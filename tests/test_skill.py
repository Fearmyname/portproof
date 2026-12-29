"""给 AI 助手的 Skill、插件清单和说明文档：格式合规，写到的命令和参数都真的存在。"""

import json
import re
from pathlib import Path

import pytest

from portproof import certificate, mcp_server
from portproof.cases import load_cases
from portproof.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "portproof" / "SKILL.md"


def front_matter():
    _, head, body = SKILL.read_text(encoding="utf-8").split("---\n", 2)
    fields = dict(re.findall(r"^([a-z-]+): *(.*)$", head, re.MULTILINE))
    return fields, body


def test_the_skill_follows_the_specification():
    """https://agentskills.io/specification：名字与目录相同，说明不超过 1024 字，正文不超过 500 行。"""
    fields, body = front_matter()
    assert set(fields) <= {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
    assert fields["name"] == SKILL.parent.name and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", fields["name"])
    assert 200 < len(fields["description"]) <= 1024 and ": " not in fields["description"]  # 冒号加空格会让 YAML 解析出错
    assert len(fields["compatibility"]) <= 500 and len(body.splitlines()) < 500
    for word in ("PcbDoc", "PrjPcb", "Altium", "嘉立创EDA", "EasyEDA Pro", "转换", "迁移", "certificate.json"):
        assert word in fields["description"], word  # 用户可能用到的说法


@pytest.mark.parametrize("page", [SKILL, ROOT / "docs" / "ai-assistants.md", ROOT / "README.md"], ids=lambda p: p.name)
def test_commands_in_the_documents_exist(page):
    parser = build_parser()
    commands = next(a for a in parser._actions if a.dest == "command").choices
    text = page.read_text(encoding="utf-8")
    found = re.findall(r"(?:^|`)portproof ([a-z][a-z-]*)([^`\n#]*)", text, re.MULTILINE)
    assert found
    for command, rest in found:
        assert command in commands, f"{page.name}：没有 portproof {command}"
        known = {option for action in commands[command]._actions for option in action.option_strings}
        for option in re.findall(r"(?<![\w-])(--?[a-z][a-z-]*)", re.sub(r'"[^"]*"', "", rest)):
            assert option in known, f"{page.name}：portproof {command} 没有 {option}"


def test_the_readme_has_what_the_contest_requires():
    """赛事的必备项：参赛话题、目标验收表、至少 3 个测试案例，写明安装步骤、运行命令和预期结果。少一样就过不了审核。"""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "#嘉立创EDA AI生态热身赛" in text and "\n## 目标验收表\n" in text
    section = text.split("\n## 测试案例\n")[1].split("\n## ")[0]
    for step in ("git clone https://github.com/Fearmyname/portproof", "uv tool install -e .", "portproof fetch"):
        assert step in section, step
    cases = load_cases()
    for name in ("C1", "C2", "C3", "C4"):  # 写着的数和程序核对用的预期值是同一套
        rows = " ".join(line for line in section.splitlines() if re.search(rf"`portproof (migrate|precheck|inspect) {name}`", line))
        expect = cases[name].expect
        assert "预期结果" in section and f"{expect['counts']['pads']} 个焊盘" in rows, name
        if expect["precheck"] == "pass":
            assert f"{len(expect['copper_names'])} 层铜" in rows and "| 0 |" in rows, name
        else:
            assert "REVIEW" in rows and "| 3 |" in rows, name


def test_the_skill_explains_every_verdict_and_tool():
    _, body = front_matter()
    for verdict in certificate.VERDICTS:
        assert f"| {verdict}" in body, verdict
    guide = (ROOT / "docs" / "ai-assistants.md").read_text(encoding="utf-8")
    for tool in mcp_server.TOOLS.values():
        row = next(line for line in guide.splitlines() if line.startswith(f"| `{tool.name}` |"))
        assert {name for name in tool.properties if f"`{name}`" in row} == set(tool.properties), tool.name


def test_the_plugin_manifests_agree():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    entry = market["plugins"][0]
    assert plugin["name"] == entry["name"] == market["name"] == "portproof" and entry["source"] == "./"
    assert "version" not in plugin and "version" not in entry  # 写死版本号，用户就收不到之后的提交
    server = plugin["mcpServers"]["portproof"]
    assert server["command"] == "uvx" and server["args"][-2:] == ["portproof", "mcp"] and "${CLAUDE_PLUGIN_ROOT}" in server["args"]
