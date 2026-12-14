"""Mock MCP server fixture supporting both stdio and Streamable HTTP transports."""

import argparse
import asyncio
import os
import sys
from collections.abc import Awaitable, Callable
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent


def create_server() -> MCPServer:
    """Create and configure the mock MCPServer instance with test tools."""
    server = MCPServer("mock-mcp-server")
    state = {"count": 0}

    @server.tool()
    def echo(message: str) -> str:
        """Echo back the given message."""
        return message

    @server.tool()
    def add(a: int, b: int) -> int:
        """Add two integers together."""
        return a + b

    @server.tool()
    def get_env(name: str) -> str:
        """Return the value of an environment variable or empty string."""
        return os.environ.get(name, "")

    @server.tool()
    def get_cwd() -> str:
        """Return the current working directory of the server process."""
        return os.getcwd()

    @server.tool()
    def fail_tool(message: str = "boom") -> CallToolResult:
        """Return an MCP CallToolResult marked with isError=True."""
        return CallToolResult(
            content=[TextContent(type="text", text=message)],
            is_error=True,
        )

    @server.tool()
    def counter() -> int:
        """Increment and return an in-memory session counter."""
        state["count"] += 1
        return state["count"]

    @server.tool()
    async def slow_tool(seconds: float = 2.0) -> str:
        """Sleep for the requested number of seconds before returning."""
        await asyncio.sleep(seconds)
        return f"slept {seconds}"

    @server.tool()
    def noisy_tool(message: str = "stderr-noise") -> str:
        """Write a message to stderr and return it."""
        sys.stderr.write(f"{message}\n")
        sys.stderr.flush()
        return message

    return server


def _wrap_auth_middleware(
    asgi_app: Any,
    required_key: str,
    required_value: str,
) -> Callable[[dict[str, Any], Any, Any], Awaitable[None]]:
    """Wrap an ASGI app to require a specific HTTP header."""
    expected_name = required_key.lower().encode("latin-1")
    expected_val = required_value.encode("latin-1")

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            if headers.get(expected_name) != expected_val:
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [(b"content-type", b"text/plain")],
                    }
                )
                await send(
                    {"type": "http.response.body", "body": b"Unauthorized"}
                )
                return
        await asgi_app(scope, receive, send)

    return app


def main(argv: list[str] | None = None) -> None:
    """Run the mock MCP server over stdio or Streamable HTTP."""
    parser = argparse.ArgumentParser(description="Mock MCP server for tests")
    parser.add_argument("--http", action="store_true")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--require-header", default=None)
    args = parser.parse_args(argv)

    server = create_server()
    if args.http:
        asgi_app: Any = server.streamable_http_app()
        if args.require_header:
            key, value = args.require_header.split("=", 1)
            asgi_app = _wrap_auth_middleware(
                asgi_app, key.strip(), value.strip()
            )
        uvicorn.run(
            asgi_app, host="127.0.0.1", port=args.port, log_level="warning"
        )
        return

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
