"""Async MCP client session wrapper for stdio and Streamable HTTP transports."""

import asyncio
import contextlib
import os
import sys
import time
from types import TracebackType
from typing import Any, Self, TextIO

import httpx2
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import (
    create_mcp_http_client,
    streamable_http_client,
)
from mcp.shared.exceptions import MCPError

from mcp_cli import __version__
from mcp_cli.models import (
    HttpTarget,
    McpConnectionError,
    McpProtocolError,
    StdioTarget,
    Target,
    ToolNotFoundError,
)


def _unwrap_exception(exc: BaseException) -> BaseException:
    """Unwrap ExceptionGroup / BaseExceptionGroup to its primary leaf."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _translate_exception(
    exc: BaseException, context: str
) -> McpConnectionError | McpProtocolError:
    """Convert transport, timeout, and SDK exceptions into CLI errors."""
    leaf = _unwrap_exception(exc)
    if isinstance(leaf, MCPError):
        if leaf.error.code == types.CONNECTION_CLOSED:
            return McpConnectionError(f"{context}: {leaf.error.message}")
        if leaf.error.code == getattr(types, "REQUEST_TIMEOUT", None):
            return McpConnectionError(f"{context} timed out", code="timeout")
        return McpProtocolError(
            leaf.error.message,
            code="mcp_error",
            details={"rpcCode": leaf.error.code, "data": leaf.error.data},
        )
    if isinstance(leaf, TimeoutError):
        return McpConnectionError(f"{context} timed out", code="timeout")
    return McpConnectionError(f"{context}: {leaf}")


class McpClientSession:
    """Async context manager managing an initialized MCP ClientSession."""

    def __init__(
        self,
        target: Target,
        *,
        timeout: float = 30.0,
        verbose: bool = False,
        is_daemon: bool = False,
        errlog: TextIO | None = None,
    ) -> None:
        """Configure a session for the given target and transport options."""
        self.target = target
        self.timeout = timeout
        self.verbose = verbose
        self.is_daemon = is_daemon
        self._errlog = errlog
        self._exit_stack: contextlib.AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._init_result: types.InitializeResult | None = None

    async def __aenter__(self) -> Self:
        """Open transport, create ClientSession, and initialize MCP."""
        stack = contextlib.AsyncExitStack()
        try:
            if isinstance(self.target, StdioTarget):
                if self._errlog is not None:
                    resolved_errlog = self._errlog
                elif self.verbose:
                    resolved_errlog = sys.stderr
                else:
                    resolved_errlog = stack.enter_context(
                        os.fdopen(
                            os.open(os.devnull, os.O_WRONLY),
                            "w",
                            encoding="utf-8",
                        )
                    )
                params = StdioServerParameters(
                    command=self.target.command,
                    args=self.target.args,
                    env=self.target.env or None,
                    cwd=self.target.cwd,
                )
                read_stream, write_stream = await stack.enter_async_context(
                    stdio_client(params, errlog=resolved_errlog)
                )
            elif isinstance(self.target, HttpTarget):
                read_timeout: float | None = (
                    None if self.is_daemon else max(self.timeout, 300.0)
                )
                http_client = create_mcp_http_client(
                    headers=self.target.headers or None,
                    timeout=httpx2.Timeout(self.timeout, read=read_timeout),
                )
                await stack.enter_async_context(http_client)
                read_stream, write_stream = await stack.enter_async_context(
                    streamable_http_client(
                        self.target.url, http_client=http_client
                    )
                )
            else:
                raise McpConnectionError(f"Unsupported target: {self.target!r}")

            session = await stack.enter_async_context(
                ClientSession(
                    read_stream,
                    write_stream,
                    read_timeout_seconds=self.timeout,
                    client_info=types.Implementation(
                        name="mcp-cli", version=__version__
                    ),
                )
            )
            self._init_result = await asyncio.wait_for(
                session.initialize(), timeout=self.timeout
            )
            self._session = session
            self._exit_stack = stack
            return self
        except Exception as exc:
            await stack.aclose()
            if isinstance(exc, (McpConnectionError, McpProtocolError)):
                raise
            raise _translate_exception(
                exc, "Failed to connect to MCP server"
            ) from exc

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Close the MCP session and underlying transport cleanly."""
        if self._exit_stack is not None:
            try:
                await self._exit_stack.aclose()
            finally:
                self._exit_stack = None
                self._session = None

    def _require_session(self) -> ClientSession:
        """Return the active ClientSession or raise McpConnectionError."""
        if self._session is None:
            raise McpConnectionError("MCP session is not connected")
        return self._session

    def info(self) -> dict[str, Any]:
        """Return InitializeResult serialized as canonical camelCase JSON."""
        if self._init_result is None:
            raise McpConnectionError("MCP session is not initialized")
        return self._init_result.model_dump(
            mode="json", by_alias=True, exclude_none=True
        )

    async def ping(self, *, timeout: float | None = None) -> dict[str, Any]:
        """Send an MCP ping and return latency in milliseconds."""
        session = self._require_session()
        eff = self.timeout if timeout is None else timeout
        start = time.perf_counter()
        try:
            await asyncio.wait_for(session.send_ping(), timeout=eff)
        except Exception as exc:
            raise _translate_exception(exc, "Ping failed") from exc
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return {"ok": True, "latencyMs": elapsed_ms}

    async def list_tools(
        self, *, timeout: float | None = None
    ) -> dict[str, Any]:
        """List all tools advertised by the server across all pages."""
        session = self._require_session()
        eff = self.timeout if timeout is None else timeout
        all_tools: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        try:
            while True:
                params = (
                    types.PaginatedRequestParams(cursor=cursor)
                    if cursor is not None
                    else None
                )
                res = await asyncio.wait_for(
                    session.list_tools(params=params), timeout=eff
                )
                for tool in res.tools:
                    all_tools.append(
                        tool.model_dump(
                            mode="json", by_alias=True, exclude_none=True
                        )
                    )
                if not res.next_cursor:
                    break
                if res.next_cursor in seen_cursors:
                    break
                seen_cursors.add(res.next_cursor)
                cursor = res.next_cursor
        except Exception as exc:
            raise _translate_exception(exc, "Failed to list tools") from exc
        return {"tools": all_tools}

    async def get_tool(
        self, name: str, *, timeout: float | None = None
    ) -> dict[str, Any]:
        """Return the schema and metadata for a single tool by name."""
        tools_payload = await self.list_tools(timeout=timeout)
        for tool in tools_payload["tools"]:
            if tool.get("name") == name:
                return tool
        raise ToolNotFoundError(name)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Invoke a tool and return its serialized CallToolResult."""
        session = self._require_session()
        eff = self.timeout if timeout is None else timeout
        try:
            res = await asyncio.wait_for(
                session.call_tool(
                    name, arguments=arguments or {}, read_timeout_seconds=eff
                ),
                timeout=eff,
            )
        except Exception as exc:
            raise _translate_exception(
                exc, f"Tool call '{name}' failed"
            ) from exc
        return res.model_dump(mode="json", by_alias=True, exclude_none=True)
