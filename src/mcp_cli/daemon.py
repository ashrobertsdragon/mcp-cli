"""Background single-session Unix domain socket daemon and IPC client."""

import argparse
import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp_cli.client import McpClientSession
from mcp_cli.models import (
    DaemonError,
    ExitCode,
    McpCliError,
    McpConnectionError,
    McpProtocolError,
    Target,
    ToolNotFoundError,
    UsageError,
    redact_target,
    target_from_dict,
    target_to_dict,
)

IPC_STREAM_LIMIT = 64 * 1024 * 1024


def default_socket_path(override: str | None = None) -> Path:
    """Resolve the Unix domain socket path for the single active session."""
    if override:
        return Path(override)
    env_override = os.environ.get("MCP_CLI_SOCKET")
    if env_override:
        return Path(env_override)
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR")
    if xdg_runtime:
        return Path(xdg_runtime) / "mcp-cli" / "session.sock"
    return Path(f"/tmp/mcp-cli-{os.getuid()}") / "session.sock"


def _error_from_payload(error_data: dict[str, Any]) -> McpCliError:
    """Reconstruct a typed McpCliError from a daemon JSON error payload."""
    code = str(error_data.get("code") or "error")
    message = str(error_data.get("message") or "Unknown daemon error")
    details = error_data.get("details")
    if not isinstance(details, dict):
        details = None
    if code == "tool_not_found":
        tool_name = (
            str(details.get("tool"))
            if details and "tool" in details
            else message
        )
        return ToolNotFoundError(tool_name)
    if code == "usage_error":
        return UsageError(message, details=details)
    if code in {"connection_error", "timeout"}:
        return McpConnectionError(message, code=code, details=details)
    if code in {"protocol_error", "mcp_error"}:
        return McpProtocolError(message, code=code, details=details)
    if code == "daemon_error":
        return DaemonError(message, details=details)
    return McpCliError(
        message, code=code, exit_code=ExitCode.ERROR, details=details
    )


def _unlink_if_exists(path: Path) -> None:
    """Remove a socket file if it exists, ignoring FileNotFoundError."""
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


async def daemon_request(
    socket_path: Path,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float = 30.0,
) -> Any:
    """Send a single NDJSON RPC request to the daemon and return its result."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(
                str(socket_path), limit=IPC_STREAM_LIMIT
            ),
            timeout=min(timeout, 5.0),
        )
    except FileNotFoundError as exc:
        raise DaemonError(
            "No active session. Run `mcp-cli connect` or specify --url / --cmd."
        ) from exc
    except (ConnectionRefusedError, OSError) as exc:
        _unlink_if_exists(socket_path)
        raise DaemonError(
            "No active session (removed stale socket). "
            "Run `mcp-cli connect` or specify --url / --cmd."
        ) from exc

    try:
        req = {"method": method, "params": params or {}}
        writer.write((json.dumps(req) + "\n").encode("utf-8"))
        await writer.drain()
        raw_line = await asyncio.wait_for(
            reader.readline(), timeout=timeout + 5.0
        )
        if not raw_line:
            raise DaemonError("Daemon closed connection unexpectedly")
        payload = json.loads(raw_line.decode("utf-8"))
        if not isinstance(payload, dict):
            raise DaemonError("Invalid response payload from daemon")
        if not payload.get("ok"):
            err = payload.get("error")
            if isinstance(err, dict):
                raise _error_from_payload(err)
            raise DaemonError("Daemon returned an unspecified error")
        return payload.get("result")
    except TimeoutError as exc:
        raise McpConnectionError(
            f"Daemon request '{method}' timed out", code="timeout"
        ) from exc
    except json.JSONDecodeError as exc:
        raise DaemonError(
            f"Invalid JSON response from daemon: {exc.msg}"
        ) from exc
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


async def daemon_status(
    socket_path: Path, *, timeout: float = 5.0
) -> dict[str, Any]:
    """Query daemon status, returning disconnected state when none is active."""
    try:
        result = await daemon_request(socket_path, "status", timeout=timeout)
    except DaemonError:
        return {"connected": False, "socket": str(socket_path)}
    if isinstance(result, dict):
        return result
    return {"connected": False, "socket": str(socket_path)}


async def stop_daemon(
    socket_path: Path, *, timeout: float = 5.0
) -> dict[str, Any]:
    """Stop the active daemon if running and wait for socket removal."""
    if not socket_path.exists():
        return {
            "disconnected": False,
            "wasConnected": False,
            "socket": str(socket_path),
        }

    try:
        await daemon_request(socket_path, "shutdown", timeout=timeout)
    except DaemonError:
        return {
            "disconnected": False,
            "wasConnected": False,
            "socket": str(socket_path),
        }

    deadline = time.monotonic() + timeout
    while socket_path.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)

    if socket_path.exists():
        _unlink_if_exists(socket_path)

    return {
        "disconnected": True,
        "wasConnected": True,
        "socket": str(socket_path),
    }


async def start_daemon(
    socket_path: Path,
    target: Target,
    *,
    timeout: float = 30.0,
    idle_timeout: float = 1800.0,
    verbose: bool = False,
) -> dict[str, Any]:
    """Start a background daemon, auto-replacing any existing session."""
    await stop_daemon(socket_path, timeout=min(timeout, 5.0))

    cmd = [
        sys.executable,
        "-m",
        "mcp_cli.daemon",
        "--detach",
        "--socket",
        str(socket_path),
        "--timeout",
        str(timeout),
        "--idle-timeout",
        str(idle_timeout),
    ]
    if verbose:
        cmd.append("--verbose")

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )

    assert proc.stdin is not None
    assert proc.stdout is not None
    assert proc.stderr is not None

    target_bytes = json.dumps(target_to_dict(target)).encode("utf-8")
    proc.stdin.write(target_bytes)
    await proc.stdin.drain()
    proc.stdin.close()

    try:
        line_bytes = await asyncio.wait_for(
            proc.stdout.readline(), timeout=timeout + 5.0
        )
    except TimeoutError as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise McpConnectionError(
            "Timed out waiting for daemon startup", code="timeout"
        ) from exc

    if not line_bytes:
        stderr_bytes = await proc.stderr.read()
        await proc.wait()
        stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
        msg = stderr_text or "Daemon exited without reporting readiness"
        raise DaemonError(msg)

    await proc.wait()

    try:
        payload = json.loads(line_bytes.decode("utf-8"))
    except json.JSONDecodeError as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise DaemonError(
            f"Invalid daemon readiness payload: {exc.msg}"
        ) from exc

    if not isinstance(payload, dict) or not payload.get("ok"):
        await proc.wait()
        err = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(err, dict):
            raise _error_from_payload(err)
        raise DaemonError("Daemon failed to start")

    result = payload.get("result")
    if isinstance(result, dict):
        return result
    return {"connected": True, "socket": str(socket_path)}


def _emit_readiness(payload: dict[str, Any]) -> None:
    """Write a single JSON readiness line to stdout and flush immediately."""
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


async def _run_daemon_async(
    socket_path: Path,
    target: Target,
    *,
    connect_timeout: float,
    idle_timeout: float,
    verbose: bool,
) -> int:
    """Run the Unix domain socket server holding one live McpClientSession."""
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(socket_path.parent, 0o700)

    log_path = socket_path.with_suffix(".log") if verbose else Path(os.devnull)
    with log_path.open(
        "a" if verbose else "w", encoding="utf-8"
    ) as errlog_file:
        return await _run_daemon_with_errlog(
            socket_path,
            target,
            connect_timeout=connect_timeout,
            idle_timeout=idle_timeout,
            verbose=verbose,
            errlog_file=errlog_file,
        )


async def _run_daemon_with_errlog(
    socket_path: Path,
    target: Target,
    *,
    connect_timeout: float,
    idle_timeout: float,
    verbose: bool,
    errlog_file: Any,
) -> int:
    """Run the Unix domain socket server with an opened errlog file."""
    try:
        async with McpClientSession(
            target,
            timeout=connect_timeout,
            verbose=verbose,
            is_daemon=True,
            errlog=errlog_file,
        ) as mcp_session:
            _unlink_if_exists(socket_path)
            started_at = datetime.now(UTC).isoformat()
            started_mono = time.monotonic()
            last_activity_mono = started_mono
            active_requests = 0
            shutdown_event = asyncio.Event()

            def build_status() -> dict[str, Any]:
                now_mono = time.monotonic()
                return {
                    "connected": True,
                    "pid": os.getpid(),
                    "socket": str(socket_path),
                    "startedAt": started_at,
                    "uptimeSeconds": round(now_mono - started_mono, 2),
                    "idleSeconds": round(now_mono - last_activity_mono, 2),
                    "idleTimeoutSeconds": idle_timeout,
                    "target": redact_target(target),
                    "server": mcp_session.info(),
                }

            async def handle_client(
                reader: asyncio.StreamReader,
                writer: asyncio.StreamWriter,
            ) -> None:
                nonlocal active_requests, last_activity_mono
                active_requests += 1
                try:
                    raw_line = await reader.readline()
                    if not raw_line:
                        return
                    try:
                        req = json.loads(raw_line.decode("utf-8"))
                    except json.JSONDecodeError as exc:
                        resp: dict[str, Any] = {
                            "ok": False,
                            "error": UsageError(
                                f"Invalid request JSON: {exc.msg}"
                            ).to_dict(),
                        }
                    else:
                        method = req.get("method")
                        params = req.get("params") or {}
                        req_timeout = float(
                            params.get("timeout") or connect_timeout
                        )
                        try:
                            if method == "status":
                                resp = {"ok": True, "result": build_status()}
                            elif method == "shutdown":
                                resp = {
                                    "ok": True,
                                    "result": {"shuttingDown": True},
                                }
                                shutdown_event.set()
                            elif method == "info":
                                last_activity_mono = time.monotonic()
                                resp = {
                                    "ok": True,
                                    "result": mcp_session.info(),
                                }
                            elif method == "ping":
                                last_activity_mono = time.monotonic()
                                resp = {
                                    "ok": True,
                                    "result": await mcp_session.ping(
                                        timeout=req_timeout
                                    ),
                                }
                            elif method == "tools":
                                last_activity_mono = time.monotonic()
                                resp = {
                                    "ok": True,
                                    "result": await mcp_session.list_tools(
                                        timeout=req_timeout
                                    ),
                                }
                            elif method == "tool":
                                last_activity_mono = time.monotonic()
                                tool_name = str(params.get("name") or "")
                                resp = {
                                    "ok": True,
                                    "result": await mcp_session.get_tool(
                                        tool_name, timeout=req_timeout
                                    ),
                                }
                            elif method == "call":
                                last_activity_mono = time.monotonic()
                                tool_name = str(params.get("name") or "")
                                arguments = params.get("arguments") or {}
                                resp = {
                                    "ok": True,
                                    "result": await mcp_session.call_tool(
                                        tool_name,
                                        arguments,
                                        timeout=req_timeout,
                                    ),
                                }
                            else:
                                resp = {
                                    "ok": False,
                                    "error": DaemonError(
                                        f"Unknown daemon method: {method!r}"
                                    ).to_dict(),
                                }
                        except McpCliError as exc:
                            resp = {"ok": False, "error": exc.to_dict()}
                        except Exception as exc:
                            resp = {
                                "ok": False,
                                "error": McpCliError(
                                    str(exc), code="internal_error"
                                ).to_dict(),
                            }

                    writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                    await writer.drain()
                finally:
                    active_requests -= 1
                    writer.close()
                    with contextlib.suppress(Exception):
                        await writer.wait_closed()

            server = await asyncio.start_unix_server(
                handle_client,
                path=str(socket_path),
                limit=IPC_STREAM_LIMIT,
            )
            with contextlib.suppress(OSError):
                os.chmod(socket_path, 0o600)

            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                with contextlib.suppress(NotImplementedError):
                    loop.add_signal_handler(sig, shutdown_event.set)

            async def idle_watchdog() -> None:
                if idle_timeout <= 0:
                    return
                while not shutdown_event.is_set():
                    await asyncio.sleep(0.25)
                    if (
                        active_requests == 0
                        and (time.monotonic() - last_activity_mono)
                        >= idle_timeout
                    ):
                        shutdown_event.set()
                        return

            watchdog_task = asyncio.create_task(idle_watchdog())
            try:
                _emit_readiness({"ok": True, "result": build_status()})
                devnull_in = os.open(os.devnull, os.O_RDONLY)
                os.dup2(devnull_in, 0)
                os.close(devnull_in)
                os.dup2(errlog_file.fileno(), 1)
                os.dup2(errlog_file.fileno(), 2)
                await shutdown_event.wait()
            finally:
                watchdog_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watchdog_task
                server.close()
                with contextlib.suppress(Exception):
                    await server.wait_closed()
                _unlink_if_exists(socket_path)
    except McpCliError as exc:
        _emit_readiness({"ok": False, "error": exc.to_dict()})
        return 1
    except Exception as exc:
        _emit_readiness({"ok": False, "error": DaemonError(str(exc)).to_dict()})
        return 1
    return 0


def _launch_detached(args: argparse.Namespace, raw_target: str) -> None:
    """Spawn daemon in a detached session, relay readiness, and exit."""
    cmd = [
        sys.executable,
        "-m",
        "mcp_cli.daemon",
        "--socket",
        args.socket,
        "--timeout",
        str(args.timeout),
        "--idle-timeout",
        str(args.idle_timeout),
    ]
    if args.verbose:
        cmd.append("--verbose")

    child = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        close_fds=True,
    )
    assert child.stdin is not None
    assert child.stdout is not None
    assert child.stderr is not None

    child.stdin.write(raw_target.encode("utf-8"))
    child.stdin.flush()
    child.stdin.close()

    line = child.stdout.readline()
    if not line:
        stderr_text = (
            child.stderr.read().decode("utf-8", errors="replace").strip()
        )
        child.wait()
        msg = stderr_text or "Daemon exited without reporting readiness"
        _emit_readiness({"ok": False, "error": DaemonError(msg).to_dict()})
        os._exit(1)

    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()
    child.stdout.close()
    child.stderr.close()
    os._exit(0)


def main(argv: list[str] | None = None) -> int:
    """Entrypoint for the background daemon subprocess."""
    parser = argparse.ArgumentParser(
        description="mcp-cli background session daemon"
    )
    parser.add_argument("--socket", required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--idle-timeout", type=float, default=1800.0)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--detach", action="store_true")
    args = parser.parse_args(argv)

    raw_target = sys.stdin.read()
    if args.detach:
        _launch_detached(args, raw_target)
        return 0

    try:
        target = target_from_dict(json.loads(raw_target))
    except Exception as exc:
        _emit_readiness(
            {
                "ok": False,
                "error": DaemonError(f"Invalid target: {exc}").to_dict(),
            }
        )
        return 1

    return asyncio.run(
        _run_daemon_async(
            Path(args.socket),
            target,
            connect_timeout=args.timeout,
            idle_timeout=args.idle_timeout,
            verbose=args.verbose,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
