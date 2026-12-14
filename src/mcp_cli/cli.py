"""Typer CLI entrypoint for mcp-cli."""

import asyncio
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import click
import typer

from mcp_cli import __version__
from mcp_cli.client import McpClientSession
from mcp_cli.daemon import (
    daemon_request,
    daemon_status,
    default_socket_path,
    start_daemon,
    stop_daemon,
)
from mcp_cli.models import ExitCode, McpCliError, Target, UsageError
from mcp_cli.output import (
    emit_error,
    emit_json,
    render_call_result,
    render_disconnect,
    render_info,
    render_ping,
    render_status,
    render_tool_detail,
    render_tools,
)
from mcp_cli.parsing import parse_tool_arguments, resolve_target

app = typer.Typer(
    name="mcp-cli",
    help=(
        "Stateless curl-style MCP client with single-session background daemon."
    ),
    no_args_is_help=True,
    add_completion=False,
)


@dataclass(slots=True)
class GlobalOptions:
    """Merged root and subcommand CLI options."""

    url: str | None = None
    cmd: str | None = None
    cmd_args: list[str] = field(default_factory=list)
    headers: list[str] = field(default_factory=list)
    envs: list[str] = field(default_factory=list)
    cwd: str | None = None
    pretty: bool = False
    timeout: float | None = None
    socket: str | None = None
    verbose: bool = False

    def effective_timeout(self) -> float:
        """Return validated positive timeout in seconds."""
        value = 30.0 if self.timeout is None else self.timeout
        if value <= 0:
            raise UsageError("--timeout must be greater than 0")
        return value

    def resolved_socket_path(self) -> Path:
        """Return the resolved Unix domain socket path."""
        return default_socket_path(self.socket)

    def resolved_target(self) -> Target | None:
        """Validate and return an explicit Target or None."""
        return resolve_target(
            url=self.url,
            cmd=self.cmd,
            cmd_args=self.cmd_args,
            headers=self.headers,
            envs=self.envs,
            cwd=self.cwd,
        )


def _merge_options(
    ctx: typer.Context,
    *,
    url: str | None = None,
    cmd: str | None = None,
    cmd_args: list[str] | None = None,
    headers: list[str] | None = None,
    envs: list[str] | None = None,
    cwd: str | None = None,
    pretty: bool = False,
    timeout: float | None = None,
    socket: str | None = None,
    verbose: bool = False,
) -> GlobalOptions:
    """Merge subcommand-level options on top of root-level GlobalOptions."""
    root = ctx.obj if isinstance(ctx.obj, GlobalOptions) else GlobalOptions()
    return GlobalOptions(
        url=url if url is not None else root.url,
        cmd=cmd if cmd is not None else root.cmd,
        cmd_args=[*root.cmd_args, *(cmd_args or [])],
        headers=[*root.headers, *(headers or [])],
        envs=[*root.envs, *(envs or [])],
        cwd=cwd if cwd is not None else root.cwd,
        pretty=root.pretty or pretty,
        timeout=timeout if timeout is not None else root.timeout,
        socket=socket if socket is not None else root.socket,
        verbose=root.verbose or verbose,
    )


def _version_callback(value: bool) -> None:
    """Print version and exit when --version is passed."""
    if value:
        typer.echo(f"mcp-cli {__version__}")
        raise typer.Exit()


UrlOption = Annotated[
    str | None,
    typer.Option("--url", help="Streamable HTTP MCP server URL."),
]
CmdOption = Annotated[
    str | None,
    typer.Option("--cmd", help="Stdio MCP server executable command."),
]
CmdArgOption = Annotated[
    list[str] | None,
    typer.Option("--cmd-arg", help="Repeatable argument passed to --cmd."),
]
HeaderOption = Annotated[
    list[str] | None,
    typer.Option(
        "-H", "--header", help="Repeatable HTTP header ('Name: Value')."
    ),
]
EnvOption = Annotated[
    list[str] | None,
    typer.Option("-e", "--env", help="Repeatable stdio env var ('KEY=VALUE')."),
]
CwdOption = Annotated[
    str | None,
    typer.Option("--cwd", help="Working directory for stdio server."),
]
PrettyOption = Annotated[
    bool,
    typer.Option(
        "--pretty", help="Render human-readable Rich output instead of JSON."
    ),
]
TimeoutOption = Annotated[
    float | None,
    typer.Option(
        "--timeout", help="Request/connect timeout in seconds (default: 30)."
    ),
]
SocketOption = Annotated[
    str | None,
    typer.Option(
        "--socket", help="Override background daemon Unix socket path."
    ),
]
VerboseOption = Annotated[
    bool,
    typer.Option("-v", "--verbose", help="Show stdio server stderr output."),
]


@app.callback()
def root_callback(
    ctx: typer.Context,
    url: UrlOption = None,
    cmd: CmdOption = None,
    cmd_arg: CmdArgOption = None,
    header: HeaderOption = None,
    env: EnvOption = None,
    cwd: CwdOption = None,
    pretty: PrettyOption = False,
    timeout: TimeoutOption = None,
    socket: SocketOption = None,
    verbose: VerboseOption = False,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show mcp-cli version and exit.",
        ),
    ] = False,
) -> None:
    """Configure shared transport and output options."""
    ctx.obj = GlobalOptions(
        url=url,
        cmd=cmd,
        cmd_args=list(cmd_arg or []),
        headers=list(header or []),
        envs=list(env or []),
        cwd=cwd,
        pretty=pretty,
        timeout=timeout,
        socket=socket,
        verbose=verbose,
    )


async def _execute_with_target_or_daemon(
    opts: GlobalOptions,
    method: str,
    params: dict[str, Any] | None = None,
) -> Any:
    """Run an MCP operation one-shot or via the active daemon."""
    target = opts.resolved_target()
    timeout = opts.effective_timeout()
    if target is not None:
        async with McpClientSession(
            target, timeout=timeout, verbose=opts.verbose
        ) as session:
            if method == "info":
                return session.info()
            if method == "ping":
                return await session.ping(timeout=timeout)
            if method == "tools":
                return await session.list_tools(timeout=timeout)
            if method == "tool":
                return await session.get_tool(
                    str((params or {}).get("name", "")), timeout=timeout
                )
            if method == "call":
                p = params or {}
                return await session.call_tool(
                    str(p.get("name", "")),
                    p.get("arguments") or {},
                    timeout=timeout,
                )
            raise UsageError(f"Unsupported operation: {method}")

    req_params = dict(params or {})
    req_params["timeout"] = timeout
    return await daemon_request(
        opts.resolved_socket_path(),
        method,
        req_params,
        timeout=timeout,
    )


@app.command()
def connect(
    ctx: typer.Context,
    url: UrlOption = None,
    cmd: CmdOption = None,
    cmd_arg: CmdArgOption = None,
    header: HeaderOption = None,
    env: EnvOption = None,
    cwd: CwdOption = None,
    pretty: PrettyOption = False,
    timeout: TimeoutOption = None,
    socket: SocketOption = None,
    verbose: VerboseOption = False,
    idle_timeout: Annotated[
        float,
        typer.Option(
            "--idle-timeout",
            help=(
                "Idle auto-expire timeout in seconds "
                "(0 to disable, default: 1800)."
            ),
        ),
    ] = 1800.0,
) -> None:
    """Connect to an MCP server in a persistent background daemon session."""
    if idle_timeout < 0:
        raise UsageError("--idle-timeout must be >= 0")
    opts = _merge_options(
        ctx,
        url=url,
        cmd=cmd,
        cmd_args=cmd_arg,
        headers=header,
        envs=env,
        cwd=cwd,
        pretty=pretty,
        timeout=timeout,
        socket=socket,
        verbose=verbose,
    )
    target = opts.resolved_target()
    if target is None:
        raise UsageError("connect requires an explicit target (--url or --cmd)")

    eff_timeout = opts.effective_timeout()
    result = asyncio.run(
        start_daemon(
            opts.resolved_socket_path(),
            target,
            timeout=eff_timeout,
            idle_timeout=idle_timeout,
            verbose=opts.verbose,
        )
    )
    if opts.pretty:
        render_status(result)
    else:
        emit_json(result)


@app.command()
def disconnect(
    ctx: typer.Context,
    pretty: PrettyOption = False,
    timeout: TimeoutOption = None,
    socket: SocketOption = None,
) -> None:
    """Disconnect and stop the active background daemon session."""
    opts = _merge_options(ctx, pretty=pretty, timeout=timeout, socket=socket)
    result = asyncio.run(
        stop_daemon(
            opts.resolved_socket_path(),
            timeout=min(opts.effective_timeout(), 5.0),
        )
    )
    if opts.pretty:
        render_disconnect(result)
    else:
        emit_json(result)


@app.command()
def status(
    ctx: typer.Context,
    pretty: PrettyOption = False,
    timeout: TimeoutOption = None,
    socket: SocketOption = None,
) -> None:
    """Show the status of the active background daemon session."""
    opts = _merge_options(ctx, pretty=pretty, timeout=timeout, socket=socket)
    result = asyncio.run(
        daemon_status(
            opts.resolved_socket_path(),
            timeout=min(opts.effective_timeout(), 5.0),
        )
    )
    if opts.pretty:
        render_status(result)
    else:
        emit_json(result)


@app.command()
def info(
    ctx: typer.Context,
    url: UrlOption = None,
    cmd: CmdOption = None,
    cmd_arg: CmdArgOption = None,
    header: HeaderOption = None,
    env: EnvOption = None,
    cwd: CwdOption = None,
    pretty: PrettyOption = False,
    timeout: TimeoutOption = None,
    socket: SocketOption = None,
    verbose: VerboseOption = False,
) -> None:
    """Show MCP server info and capabilities from initialization."""
    opts = _merge_options(
        ctx,
        url=url,
        cmd=cmd,
        cmd_args=cmd_arg,
        headers=header,
        envs=env,
        cwd=cwd,
        pretty=pretty,
        timeout=timeout,
        socket=socket,
        verbose=verbose,
    )
    result = asyncio.run(_execute_with_target_or_daemon(opts, "info"))
    if opts.pretty:
        render_info(result)
    else:
        emit_json(result)


@app.command()
def ping(
    ctx: typer.Context,
    url: UrlOption = None,
    cmd: CmdOption = None,
    cmd_arg: CmdArgOption = None,
    header: HeaderOption = None,
    env: EnvOption = None,
    cwd: CwdOption = None,
    pretty: PrettyOption = False,
    timeout: TimeoutOption = None,
    socket: SocketOption = None,
    verbose: VerboseOption = False,
) -> None:
    """Ping the MCP server and measure round-trip latency."""
    opts = _merge_options(
        ctx,
        url=url,
        cmd=cmd,
        cmd_args=cmd_arg,
        headers=header,
        envs=env,
        cwd=cwd,
        pretty=pretty,
        timeout=timeout,
        socket=socket,
        verbose=verbose,
    )
    result = asyncio.run(_execute_with_target_or_daemon(opts, "ping"))
    if opts.pretty:
        render_ping(result)
    else:
        emit_json(result)


@app.command()
def tools(
    ctx: typer.Context,
    tool_name: Annotated[
        str | None,
        typer.Argument(
            help="Optional tool name to inspect its full inputSchema."
        ),
    ] = None,
    url: UrlOption = None,
    cmd: CmdOption = None,
    cmd_arg: CmdArgOption = None,
    header: HeaderOption = None,
    env: EnvOption = None,
    cwd: CwdOption = None,
    pretty: PrettyOption = False,
    timeout: TimeoutOption = None,
    socket: SocketOption = None,
    verbose: VerboseOption = False,
) -> None:
    """List available tools, or show the full schema for a specific tool."""
    opts = _merge_options(
        ctx,
        url=url,
        cmd=cmd,
        cmd_args=cmd_arg,
        headers=header,
        envs=env,
        cwd=cwd,
        pretty=pretty,
        timeout=timeout,
        socket=socket,
        verbose=verbose,
    )
    if tool_name is None:
        result = asyncio.run(_execute_with_target_or_daemon(opts, "tools"))
        if opts.pretty:
            render_tools(result)
        else:
            emit_json(result)
    else:
        result = asyncio.run(
            _execute_with_target_or_daemon(opts, "tool", {"name": tool_name})
        )
        if opts.pretty:
            render_tool_detail(result)
        else:
            emit_json(result)


@app.command()
def call(
    ctx: typer.Context,
    tool_name: Annotated[
        str, typer.Argument(help="Name of the MCP tool to invoke.")
    ],
    args_raw: Annotated[
        str | None,
        typer.Option(
            "--args", help="JSON object string, '@file.json', or '-' for stdin."
        ),
    ] = None,
    arg: Annotated[
        list[str] | None,
        typer.Option(
            "-a",
            "--arg",
            help="Repeatable argument ('key=str' or 'key:=json').",
        ),
    ] = None,
    url: UrlOption = None,
    cmd: CmdOption = None,
    cmd_arg: CmdArgOption = None,
    header: HeaderOption = None,
    env: EnvOption = None,
    cwd: CwdOption = None,
    pretty: PrettyOption = False,
    timeout: TimeoutOption = None,
    socket: SocketOption = None,
    verbose: VerboseOption = False,
) -> None:
    """Call an MCP tool with JSON and/or key=value arguments."""
    opts = _merge_options(
        ctx,
        url=url,
        cmd=cmd,
        cmd_args=cmd_arg,
        headers=header,
        envs=env,
        cwd=cwd,
        pretty=pretty,
        timeout=timeout,
        socket=socket,
        verbose=verbose,
    )
    stdin_text: str | None = None
    if args_raw == "-" or (args_raw is None and not sys.stdin.isatty()):
        stdin_text = sys.stdin.read()

    parsed_args = parse_tool_arguments(
        args_raw, list(arg or []), stdin_text=stdin_text
    )
    result = asyncio.run(
        _execute_with_target_or_daemon(
            opts,
            "call",
            {"name": tool_name, "arguments": parsed_args},
        )
    )
    if opts.pretty:
        render_call_result(result)
    else:
        emit_json(result)

    if isinstance(result, dict) and result.get("isError") is True:
        raise typer.Exit(code=ExitCode.TOOL_ERROR)


def main() -> None:
    """Run mcp-cli with structured error handling and exit codes."""
    pretty_err = "--pretty" in sys.argv
    try:
        exit_code = app(standalone_mode=False)
        if isinstance(exit_code, int) and exit_code != 0:
            sys.exit(exit_code)
    except (click.exceptions.Exit, typer.Exit) as exc:
        sys.exit(exc.exit_code)
    except click.exceptions.UsageError as exc:
        emit_error(UsageError(exc.format_message()), pretty=pretty_err)
        sys.exit(ExitCode.USAGE)
    except McpCliError as exc:
        emit_error(exc, pretty=pretty_err)
        sys.exit(exc.exit_code)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        emit_error(
            McpCliError(str(exc), code="internal_error"), pretty=pretty_err
        )
        sys.exit(ExitCode.ERROR)


if __name__ == "__main__":
    main()
