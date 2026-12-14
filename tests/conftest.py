"""Pytest fixtures for mcp-cli unit, transport, daemon, and CLI tests."""

import asyncio
import contextlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from pathlib import Path

import pytest

from mcp_cli.daemon import stop_daemon
from mcp_cli.models import StdioTarget

MOCK_SERVER_PATH = Path(__file__).parent / "fixtures" / "mock_mcp_server.py"


def _free_port() -> int:
    """Allocate an ephemeral localhost TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_port(
    port: int, proc: subprocess.Popen[bytes], timeout: float = 10.0
) -> None:
    """Poll a localhost TCP port until accepting connections or timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raw_err = proc.stderr.read() if proc.stderr else b""
            stderr_data = raw_err.decode("utf-8", errors="replace")
            raise RuntimeError(f"Mock HTTP server exited early: {stderr_data}")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise TimeoutError(
        f"Mock HTTP server did not bind port {port} within {timeout}s"
    )


@contextlib.contextmanager
def _running_http_server(require_header: str | None = None) -> Generator[str]:
    """Start the mock Streamable HTTP MCP server in a subprocess."""
    port = _free_port()
    cmd = [
        sys.executable,
        str(MOCK_SERVER_PATH),
        "--http",
        "--port",
        str(port),
    ]
    if require_header is not None:
        cmd.extend(["--require-header", require_header])
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_for_port(port, proc)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)


@pytest.fixture
def stdio_target() -> StdioTarget:
    """Return a StdioTarget pointing to the mock stdio MCP server."""
    return StdioTarget(
        command=sys.executable,
        args=[str(MOCK_SERVER_PATH)],
        env={},
        cwd=None,
    )


@pytest.fixture
def http_server_url() -> Generator[str]:
    """Yield the URL of a running unauthenticated mock Streamable HTTP server."""
    with _running_http_server() as url:
        yield url


@pytest.fixture
def auth_http_server_url() -> Generator[str]:
    """Yield the URL of a running mock Streamable HTTP server requiring Authorization."""
    with _running_http_server(
        require_header="Authorization=Bearer secret-token"
    ) as url:
        yield url


@pytest.fixture
def socket_path() -> Generator[Path]:
    """Yield a short temporary Unix socket path and clean up any running daemon."""
    temp_dir = Path(tempfile.mkdtemp(prefix="mcpcli_"))
    sock = temp_dir / "s.sock"
    try:
        yield sock
    finally:
        with contextlib.suppress(Exception):
            asyncio.run(stop_daemon(sock, timeout=2.0))
        shutil.rmtree(temp_dir, ignore_errors=True)
