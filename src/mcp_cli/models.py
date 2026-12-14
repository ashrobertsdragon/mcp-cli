"""Core data models, target definitions, and error hierarchy for mcp-cli."""

from dataclasses import dataclass
from enum import IntEnum
from typing import Any


class ExitCode(IntEnum):
    """CLI process exit codes."""

    OK = 0
    ERROR = 1
    USAGE = 2
    TOOL_ERROR = 3


@dataclass(frozen=True, slots=True)
class StdioTarget:
    """Configuration for connecting to an MCP server over stdio."""

    command: str
    args: list[str]
    env: dict[str, str]
    cwd: str | None


@dataclass(frozen=True, slots=True)
class HttpTarget:
    """Configuration for connecting to an MCP server over Streamable HTTP."""

    url: str
    headers: dict[str, str]


Target = StdioTarget | HttpTarget


def target_to_dict(target: Target) -> dict[str, Any]:
    """Serialize a Target into a JSON-compatible dictionary."""
    if isinstance(target, HttpTarget):
        return {
            "transport": "http",
            "url": target.url,
            "headers": dict(target.headers),
        }
    return {
        "transport": "stdio",
        "command": target.command,
        "args": list(target.args),
        "env": dict(target.env),
        "cwd": target.cwd,
    }


def target_from_dict(data: dict[str, Any]) -> Target:
    """Deserialize a Target from a dictionary representation."""
    transport = data.get("transport")
    if transport == "http":
        url = data.get("url")
        if not isinstance(url, str) or not url:
            raise ValueError("HTTP target requires a non-empty 'url'")
        raw_headers = data.get("headers") or {}
        if not isinstance(raw_headers, dict):
            raise ValueError("HTTP target 'headers' must be a mapping")
        return HttpTarget(
            url=url,
            headers={str(k): str(v) for k, v in raw_headers.items()},
        )
    if transport == "stdio":
        command = data.get("command")
        if not isinstance(command, str) or not command:
            raise ValueError("Stdio target requires a non-empty 'command'")
        raw_args = data.get("args") or []
        raw_env = data.get("env") or {}
        cwd = data.get("cwd")
        if not isinstance(raw_args, list):
            raise ValueError("Stdio target 'args' must be a list")
        if not isinstance(raw_env, dict):
            raise ValueError("Stdio target 'env' must be a mapping")
        if cwd is not None and not isinstance(cwd, str):
            raise ValueError("Stdio target 'cwd' must be a string or null")
        return StdioTarget(
            command=command,
            args=[str(a) for a in raw_args],
            env={str(k): str(v) for k, v in raw_env.items()},
            cwd=cwd,
        )
    raise ValueError(f"Unsupported transport: {transport!r}")


def redact_target(target: Target) -> dict[str, Any]:
    """Return a secret-redacted target summary suitable for status output."""
    if isinstance(target, HttpTarget):
        return {
            "transport": "http",
            "url": target.url,
            "headerNames": sorted(target.headers.keys()),
        }
    return {
        "transport": "stdio",
        "command": target.command,
        "args": list(target.args),
        "cwd": target.cwd,
        "envKeys": sorted(target.env.keys()),
    }


class McpCliError(Exception):
    """Base structured error for mcp-cli operations."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "error",
        exit_code: ExitCode = ExitCode.ERROR,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Initialize a structured CLI error."""
        super().__init__(message)
        self.message = message
        self.code = code
        self.exit_code = exit_code
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        """Serialize error fields into a JSON-compatible dictionary."""
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.details is not None:
            payload["details"] = self.details
        return payload


class UsageError(McpCliError):
    """CLI usage or argument validation error."""

    def __init__(
        self, message: str, *, details: dict[str, Any] | None = None
    ) -> None:
        """Initialize a usage error with exit code 2."""
        super().__init__(
            message,
            code="usage_error",
            exit_code=ExitCode.USAGE,
            details=details,
        )


class McpConnectionError(McpCliError):
    """Transport or connection-level failure when talking to an MCP server."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "connection_error",
        details: dict[str, Any] | None = None,
    ) -> None:
        """Initialize a connection error."""
        super().__init__(
            message,
            code=code,
            exit_code=ExitCode.ERROR,
            details=details,
        )


class McpProtocolError(McpCliError):
    """MCP JSON-RPC protocol error returned by the server or SDK."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "protocol_error",
        details: dict[str, Any] | None = None,
    ) -> None:
        """Initialize a protocol error."""
        super().__init__(
            message,
            code=code,
            exit_code=ExitCode.ERROR,
            details=details,
        )


class DaemonError(McpCliError):
    """Background session daemon lifecycle or IPC error."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "daemon_error",
        details: dict[str, Any] | None = None,
    ) -> None:
        """Initialize a daemon error."""
        super().__init__(
            message,
            code=code,
            exit_code=ExitCode.ERROR,
            details=details,
        )


class ToolNotFoundError(McpCliError):
    """Requested tool was not advertised by the MCP server."""

    def __init__(self, tool_name: str) -> None:
        """Initialize a tool-not-found error."""
        super().__init__(
            f"Tool not found: {tool_name}",
            code="tool_not_found",
            exit_code=ExitCode.ERROR,
            details={"tool": tool_name},
        )
