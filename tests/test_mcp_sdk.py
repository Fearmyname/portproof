"""用官方 SDK 的客户端连接服务：协议对不对，以官方实现为准。

没有安装 mcp 时跳过。CI 里 1.x（先握手的旧版协议）和 2.x（2026-07-28 起的新版协议）各跑一遍。
"""

import asyncio
import sys
from pathlib import Path

import pytest
from synthetic import build_cfb, sample_pcbdoc

import portproof

mcp = pytest.importorskip("mcp", reason="没有安装官方 MCP SDK")
NEW = hasattr(mcp, "Client")
MODES = ["auto", "2026-07-28", "legacy"] if NEW else ["1.x"]


async def talk(mode, act):
    """连上服务，执行 act(session)，返回 (协议版本, 结果)。客户端指到一个不存在的位置，不去启动本机的嘉立创EDA。"""
    server = mcp.StdioServerParameters(command=sys.executable, args=["-m", "portproof", "mcp", "--client", str(Path(__file__).with_name("没有客户端"))],
                                       env={"PYTHONPATH": str(Path(portproof.__file__).parents[1])})
    if NEW:
        async with mcp.Client(server, mode=mode) as client:
            return client.protocol_version, await act(client)
    from mcp.client.stdio import stdio_client

    async with stdio_client(server) as streams, mcp.ClientSession(*streams) as session:
        return (await session.initialize()).protocolVersion, await act(session)


def field(result, name):
    """两个大版本的字段名不同：structured_content 与 structuredContent。"""
    old = name.split("_")[0] + "".join(part.title() for part in name.split("_")[1:])
    return getattr(result, name if NEW else old)


@pytest.fixture
def board(tmp_path):
    folder = tmp_path / "我的 板子"
    folder.mkdir()
    (folder / "示例.PcbDoc").write_bytes(build_cfb(sample_pcbdoc()))
    return folder / "示例.PcbDoc"


@pytest.mark.parametrize("mode", MODES)
def test_the_official_client_can_use_every_tool(mode, board):
    async def act(session):
        tools = (await session.list_tools()).tools
        seen = await session.call_tool("inspect", {"source": str(board)})
        done = await session.call_tool("migrate", {"source": str(board.parent)})  # 返回的数据由 SDK 按 outputSchema 检查
        converted = await session.call_tool("convert", {"source": str(board)})
        read = await session.call_tool("report", {"certificate": field(done, "structured_content")["certificate"]})
        wrong = await session.call_tool("migrate", {"file": str(board)})
        return tools, seen, done, converted, read, wrong

    version, (tools, seen, done, converted, read, wrong) = asyncio.run(asyncio.wait_for(talk(mode, act), 90))
    assert version == ("2026-07-28" if mode in ("auto", "2026-07-28") else "2025-11-25")
    assert [t.name for t in tools] == ["migrate", "verify", "report", "find_parts", "convert", "inspect"] and all(field(t, "input_schema") for t in tools)
    assert "示例.PcbDoc" in seen.content[0].text and not field(seen, "is_error")
    assert field(done, "structured_content")["verdict"] == "INCOMPLETE" and "没有客户端" in done.content[0].text
    assert field(converted, "structured_content")["verified"] is False and field(read, "structured_content")["verdict"] == "INCOMPLETE"
    assert field(wrong, "is_error") and "没有参数 file" in wrong.content[0].text
