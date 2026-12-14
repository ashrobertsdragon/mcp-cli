"""End-to-end subprocess CLI tests for mcp-cli."""

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.conftest import MOCK_SERVER_PATH


def _run_cli(
    args: list[str],
    *,
    socket_path: Path,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run mcp-cli as a subprocess with an isolated socket path."""
    env = dict(os.environ)
    env["MCP_CLI_SOCKET"] = str(socket_path)
    return subprocess.run(
        [sys.executable, "-m", "mcp_cli.cli", *args],
        input=stdin_text,
        stdin=None if stdin_text is not None else subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=20.0,
    )


def test_cli_oneshot_stdio_root_and_subcommand_flags(
    socket_path: Path,
) -> None:
    """Verify JSON-first output, root vs subcommand flags, and --cmd-arg=-flag syntax."""
    proc1 = _run_cli(
        [
            "--cmd",
            sys.executable,
            "--cmd-arg",
            str(MOCK_SERVER_PATH),
            "tools",
        ],
        socket_path=socket_path,
    )
    assert proc1.returncode == 0, proc1.stderr
    tools_payload = json.loads(proc1.stdout)
    assert any(t["name"] == "echo" for t in tools_payload["tools"])

    proc2 = _run_cli(
        [
            "tools",
            "add",
            "--cmd",
            sys.executable,
            f"--cmd-arg={MOCK_SERVER_PATH}",
        ],
        socket_path=socket_path,
    )
    assert proc2.returncode == 0, proc2.stderr
    tool_payload = json.loads(proc2.stdout)
    assert tool_payload["name"] == "add"
    assert "inputSchema" in tool_payload


def test_cli_call_args_stdin_and_exit_codes(
    socket_path: Path,
    http_server_url: str,
) -> None:
    """Verify argument parsing, piped stdin, isError exit code 3, and usage exit code 2."""
    proc_ok = _run_cli(
        [
            "call",
            "add",
            "--url",
            http_server_url,
            "-a",
            "a:=3",
            "-a",
            "b:=4",
        ],
        socket_path=socket_path,
    )
    assert proc_ok.returncode == 0, proc_ok.stderr
    assert json.loads(proc_ok.stdout)["content"][0]["text"] == "7"

    proc_stdin = _run_cli(
        ["call", "echo", "--url", http_server_url, "--args", "-"],
        socket_path=socket_path,
        stdin_text='{"message": "piped"}',
    )
    assert proc_stdin.returncode == 0, proc_stdin.stderr
    assert json.loads(proc_stdin.stdout)["content"][0]["text"] == "piped"

    proc_tool_err = _run_cli(
        ["call", "fail_tool", "--url", http_server_url, "-a", "message=nope"],
        socket_path=socket_path,
    )
    assert proc_tool_err.returncode == 3
    err_result = json.loads(proc_tool_err.stdout)
    assert err_result["isError"] is True
    assert err_result["content"][0]["text"] == "nope"

    proc_usage = _run_cli(
        ["call", "echo", "-a", "bad_kv"], socket_path=socket_path
    )
    assert proc_usage.returncode == 2
    usage_err = json.loads(proc_usage.stderr)
    assert usage_err["error"]["code"] == "usage_error"


def test_cli_daemon_workflow_and_oneshot_override(
    socket_path: Path,
    http_server_url: str,
) -> None:
    """Verify connect, stateful daemon calls, one-shot override, and disconnect via CLI."""
    conn = _run_cli(
        [
            "connect",
            "--cmd",
            sys.executable,
            "--cmd-arg",
            str(MOCK_SERVER_PATH),
        ],
        socket_path=socket_path,
    )
    assert conn.returncode == 0, conn.stderr
    assert json.loads(conn.stdout)["connected"] is True

    c1 = _run_cli(["call", "counter"], socket_path=socket_path)
    assert c1.returncode == 0, c1.stderr
    assert json.loads(c1.stdout)["content"][0]["text"] == "1"

    oneshot = _run_cli(
        ["call", "add", "--url", http_server_url, "-a", "a:=1", "-a", "b:=2"],
        socket_path=socket_path,
    )
    assert oneshot.returncode == 0, oneshot.stderr
    assert json.loads(oneshot.stdout)["content"][0]["text"] == "3"

    c2 = _run_cli(["call", "counter"], socket_path=socket_path)
    assert c2.returncode == 0, c2.stderr
    assert json.loads(c2.stdout)["content"][0]["text"] == "2"

    disc = _run_cli(["disconnect"], socket_path=socket_path)
    assert disc.returncode == 0, disc.stderr
    assert json.loads(disc.stdout)["disconnected"] is True

    no_session = _run_cli(["ping"], socket_path=socket_path)
    assert no_session.returncode == 1
    assert json.loads(no_session.stderr)["error"]["code"] == "daemon_error"


def test_cli_stderr_suppression_verbose_and_pretty(socket_path: Path) -> None:
    """Verify stdio server stderr is suppressed by default and shown with -v, plus --pretty."""
    quiet = _run_cli(
        [
            "call",
            "noisy_tool",
            "--cmd",
            sys.executable,
            "--cmd-arg",
            str(MOCK_SERVER_PATH),
        ],
        socket_path=socket_path,
    )
    assert quiet.returncode == 0
    assert "stderr-noise" not in quiet.stderr

    noisy = _run_cli(
        [
            "-v",
            "call",
            "noisy_tool",
            "--cmd",
            sys.executable,
            "--cmd-arg",
            str(MOCK_SERVER_PATH),
        ],
        socket_path=socket_path,
    )
    assert noisy.returncode == 0
    assert "stderr-noise" in noisy.stderr

    pretty = _run_cli(
        [
            "info",
            "--pretty",
            "--cmd",
            sys.executable,
            "--cmd-arg",
            str(MOCK_SERVER_PATH),
        ],
        socket_path=socket_path,
    )
    assert pretty.returncode == 0
    assert "mock-mcp-server" in pretty.stdout
