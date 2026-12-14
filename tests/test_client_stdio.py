"""Integration tests for McpClientSession over stdio transport."""

import sys
from pathlib import Path

import pytest
from tests.conftest import MOCK_SERVER_PATH

from mcp_cli.client import McpClientSession
from mcp_cli.models import McpConnectionError, StdioTarget, ToolNotFoundError


async def test_stdio_info_ping_tools_and_calls(
    stdio_target: StdioTarget,
    tmp_path: Path,
) -> None:
    """Exercise info, ping, tools listing, get_tool, and tool calls over stdio."""
    target = StdioTarget(
        command=stdio_target.command,
        args=stdio_target.args,
        env={"MCP_TEST_ENV": "hello-env"},
        cwd=str(tmp_path),
    )
    async with McpClientSession(target, timeout=10.0) as session:
        info = session.info()
        assert info["serverInfo"]["name"] == "mock-mcp-server"
        assert "protocolVersion" in info

        pong = await session.ping()
        assert pong["ok"] is True
        assert isinstance(pong["latencyMs"], float)

        tools_res = await session.list_tools()
        names = {t["name"] for t in tools_res["tools"]}
        assert {
            "echo",
            "add",
            "get_env",
            "get_cwd",
            "fail_tool",
            "counter",
        } <= names

        add_tool = await session.get_tool("add")
        assert add_tool["name"] == "add"
        assert "inputSchema" in add_tool

        with pytest.raises(ToolNotFoundError):
            await session.get_tool("nonexistent_tool")

        echo_res = await session.call_tool("echo", {"message": "hello"})
        assert echo_res.get("isError", False) is False
        assert echo_res["content"][0]["text"] == "hello"

        add_res = await session.call_tool("add", {"a": 2, "b": 5})
        assert add_res["content"][0]["text"] == "7"

        env_res = await session.call_tool("get_env", {"name": "MCP_TEST_ENV"})
        assert env_res["content"][0]["text"] == "hello-env"

        cwd_res = await session.call_tool("get_cwd", {})
        assert cwd_res["content"][0]["text"] == str(tmp_path)

        fail_res = await session.call_tool(
            "fail_tool", {"message": "bad input"}
        )
        assert fail_res["isError"] is True
        assert fail_res["content"][0]["text"] == "bad input"


async def test_stdio_timeout_raises_connection_error(
    stdio_target: StdioTarget,
) -> None:
    """Ensure slow tool calls exceeding timeout raise McpConnectionError with code='timeout'."""
    async with McpClientSession(stdio_target, timeout=10.0) as session:
        with pytest.raises(McpConnectionError) as exc_info:
            await session.call_tool("slow_tool", {"seconds": 2.0}, timeout=0.2)
        assert exc_info.value.code == "timeout"


async def test_stdio_bad_command_raises_connection_error() -> None:
    """Ensure launching a nonexistent stdio command raises McpConnectionError."""
    bad = StdioTarget(
        command=sys.executable,
        args=[str(MOCK_SERVER_PATH.parent / "does_not_exist.py")],
        env={},
        cwd=None,
    )
    with pytest.raises(McpConnectionError):
        async with McpClientSession(bad, timeout=3.0):
            pass
