"""JSON and Rich pretty-printing output renderers for mcp-cli."""

import json
import sys
from typing import Any

from rich.console import Console
from rich.json import JSON as RICH_JSON
from rich.panel import Panel
from rich.table import Table

from mcp_cli.models import McpCliError


def emit_json(data: Any) -> None:
    """Write formatted JSON to stdout and flush."""
    sys.stdout.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def emit_error(error: McpCliError, *, pretty: bool = False) -> None:
    """Write a structured error to stderr as JSON or Rich-formatted panel."""
    if pretty:
        err_console = Console(stderr=True)
        body = f"[bold red]{error.code}[/bold red]: {error.message}"
        if error.details is not None:
            body += f"\n\n[dim]{json.dumps(error.details, indent=2)}[/dim]"
        err_console.print(Panel(body, title="Error", border_style="red"))
        return
    sys.stderr.write(
        json.dumps({"error": error.to_dict()}, indent=2, ensure_ascii=False)
        + "\n"
    )
    sys.stderr.flush()


def render_info(data: dict[str, Any]) -> None:
    """Render server InitializeResult with Rich."""
    console = Console()
    server_info = data.get("serverInfo") or {}
    name = server_info.get("name", "unknown")
    version = server_info.get("version", "")
    title = f"{name} {version}".strip()
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("Field", style="bold cyan")
    table.add_column("Value")
    table.add_row("Server", title)
    table.add_row("Protocol", str(data.get("protocolVersion", "unknown")))
    if data.get("instructions"):
        table.add_row("Instructions", str(data["instructions"]))
    capabilities = data.get("capabilities") or {}
    table.add_row(
        "Capabilities", ", ".join(sorted(capabilities.keys())) or "none"
    )
    console.print(Panel(table, title="MCP Server Info", border_style="cyan"))


def render_ping(data: dict[str, Any]) -> None:
    """Render ping result with Rich."""
    console = Console()
    latency = data.get("latencyMs", "?")
    console.print(f"[bold green]pong[/bold green] ({latency} ms)")


def render_tools(data: dict[str, Any]) -> None:
    """Render tool list as a Rich table."""
    console = Console()
    tools = data.get("tools") or []
    if not tools:
        console.print("[dim]No tools advertised by server.[/dim]")
        return
    table = Table(title=f"Tools ({len(tools)})", show_lines=False)
    table.add_column("Name", style="bold cyan", no_wrap=True)
    table.add_column("Description")
    table.add_column("Required Args", style="yellow")
    for tool in tools:
        schema = tool.get("inputSchema") or {}
        required = ", ".join(schema.get("required") or [])
        raw_desc = (tool.get("description") or "").strip()
        desc = raw_desc.splitlines()[0] if raw_desc else ""
        table.add_row(str(tool.get("name", "")), desc, required or "-")
    console.print(table)


def render_tool_detail(data: dict[str, Any]) -> None:
    """Render detailed tool metadata and inputSchema with Rich."""
    console = Console()
    name = str(data.get("name", "unknown"))
    desc = data.get("description") or ""
    if desc:
        console.print(f"[bold cyan]{name}[/bold cyan]: {desc}\n")
    else:
        console.print(f"[bold cyan]{name}[/bold cyan]\n")
    schema = data.get("inputSchema") or {}
    console.print(
        Panel(
            RICH_JSON.from_data(schema),
            title="inputSchema",
            border_style="cyan",
        )
    )
    if data.get("outputSchema") is not None:
        console.print(
            Panel(
                RICH_JSON.from_data(data["outputSchema"]),
                title="outputSchema",
                border_style="blue",
            )
        )


def render_call_result(data: dict[str, Any]) -> None:
    """Render a CallToolResult with Rich, styling isError in red."""
    console = Console()
    is_error = bool(data.get("isError"))
    border = "red" if is_error else "green"
    title = "Tool Error" if is_error else "Tool Result"

    parts: list[str] = []
    for item in data.get("content") or []:
        item_type = item.get("type")
        if item_type == "text":
            parts.append(str(item.get("text", "")))
        elif item_type == "image":
            mime = item.get("mimeType", "image/*")
            b64_len = len(str(item.get("data", "")))
            parts.append(f"[image: {mime}, {b64_len} base64 chars]")
        elif item_type == "audio":
            mime = item.get("mimeType", "audio/*")
            b64_len = len(str(item.get("data", "")))
            parts.append(f"[audio: {mime}, {b64_len} base64 chars]")
        elif item_type == "resource_link":
            parts.append(f"[resource_link: {item.get('uri', '')}]")
        elif item_type == "resource":
            res = item.get("resource") or {}
            uri = res.get("uri", "")
            text = res.get("text")
            if text is not None:
                parts.append(f"[resource: {uri}]\n{text}")
            else:
                parts.append(f"[resource: {uri}]")
        else:
            parts.append(json.dumps(item, ensure_ascii=False))

    if parts:
        body = "\n".join(parts)
        console.print(Panel(body, title=title, border_style=border))

    if data.get("structuredContent") is not None:
        console.print(
            Panel(
                RICH_JSON.from_data(data["structuredContent"]),
                title="structuredContent",
                border_style=border,
            )
        )

    if not parts and data.get("structuredContent") is None:
        console.print(
            Panel("[dim](empty result)[/dim]", title=title, border_style=border)
        )


def render_status(data: dict[str, Any]) -> None:
    """Render daemon session status with Rich."""
    console = Console()
    if not data.get("connected"):
        console.print(
            f"[dim]Disconnected[/dim] (socket: {data.get('socket', '')})"
        )
        return

    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("Field", style="bold cyan")
    table.add_column("Value")
    table.add_row("Connected", "[green]yes[/green]")
    table.add_row("PID", str(data.get("pid", "")))
    table.add_row("Socket", str(data.get("socket", "")))
    table.add_row("Uptime", f"{data.get('uptimeSeconds', 0)}s")
    table.add_row(
        "Idle",
        f"{data.get('idleSeconds', 0)}s / {data.get('idleTimeoutSeconds', 0)}s",
    )
    target = data.get("target") or {}
    if target.get("transport") == "http":
        table.add_row("Transport", f"http ({target.get('url', '')})")
        if target.get("headerNames"):
            table.add_row("Headers", ", ".join(target["headerNames"]))
    else:
        cmd_str = " ".join(
            [str(target.get("command", "")), *target.get("args", [])]
        ).strip()
        table.add_row("Transport", f"stdio ({cmd_str})")
        if target.get("cwd"):
            table.add_row("CWD", str(target["cwd"]))
        if target.get("envKeys"):
            table.add_row("Env Keys", ", ".join(target["envKeys"]))
    server_info = (data.get("server") or {}).get("serverInfo") or {}
    if server_info:
        s_name = server_info.get("name", "")
        s_ver = server_info.get("version", "")
        table.add_row("Server", f"{s_name} {s_ver}".strip())
    console.print(Panel(table, title="Session Status", border_style="green"))


def render_disconnect(data: dict[str, Any]) -> None:
    """Render daemon disconnect result with Rich."""
    console = Console()
    if data.get("disconnected"):
        console.print(
            f"[green]Disconnected[/green] (socket: {data.get('socket', '')})"
        )
    else:
        console.print(
            f"[dim]No active session[/dim] (socket: {data.get('socket', '')})"
        )
