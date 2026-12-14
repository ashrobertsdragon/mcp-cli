"""Integration tests for McpClientSession over Streamable HTTP transport."""

import pytest

from mcp_cli.client import McpClientSession
from mcp_cli.models import HttpTarget, McpCliError


async def test_http_info_ping_tools_and_call(http_server_url: str) -> None:
    """Exercise info, ping, tools, and call over Streamable HTTP."""
    target = HttpTarget(url=http_server_url, headers={})
    async with McpClientSession(target, timeout=10.0) as session:
        info = session.info()
        assert info["serverInfo"]["name"] == "mock-mcp-server"

        pong = await session.ping()
        assert pong["ok"] is True

        tools_res = await session.list_tools()
        assert any(t["name"] == "add" for t in tools_res["tools"])

        call_res = await session.call_tool("add", {"a": 10, "b": 15})
        assert call_res["content"][0]["text"] == "25"


async def test_http_headers_auth_success_and_failure(
    auth_http_server_url: str,
) -> None:
    """Verify -H headers are sent on Streamable HTTP and unauthorized requests fail."""
    unauth = HttpTarget(url=auth_http_server_url, headers={})
    with pytest.raises(McpCliError):
        async with McpClientSession(unauth, timeout=5.0):
            pass

    authed = HttpTarget(
        url=auth_http_server_url,
        headers={"Authorization": "Bearer secret-token"},
    )
    async with McpClientSession(authed, timeout=10.0) as session:
        res = await session.call_tool("echo", {"message": "authorized"})
        assert res["content"][0]["text"] == "authorized"
