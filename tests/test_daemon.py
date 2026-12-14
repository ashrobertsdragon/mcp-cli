"""Integration tests for the background Unix domain socket session daemon."""

import asyncio
from pathlib import Path

import pytest

from mcp_cli.daemon import (
    daemon_request,
    daemon_status,
    start_daemon,
    stop_daemon,
)
from mcp_cli.models import DaemonError, HttpTarget, StdioTarget


async def test_daemon_stdio_lifecycle_and_auto_replace(
    socket_path: Path,
    stdio_target: StdioTarget,
) -> None:
    """Test connect, stateful counter persistence, auto-replace, and disconnect."""
    initial = await daemon_status(socket_path)
    assert initial["connected"] is False

    target_with_secret = StdioTarget(
        command=stdio_target.command,
        args=stdio_target.args,
        env={"SECRET_TOKEN": "super-secret-value"},
        cwd=None,
    )
    status1 = await start_daemon(socket_path, target_with_secret, timeout=10.0)
    assert status1["connected"] is True
    assert status1["target"]["envKeys"] == ["SECRET_TOKEN"]
    assert "super-secret-value" not in str(status1)

    c1 = await daemon_request(
        socket_path, "call", {"name": "counter", "arguments": {}}
    )
    c2 = await daemon_request(
        socket_path, "call", {"name": "counter", "arguments": {}}
    )
    assert c1["content"][0]["text"] == "1"
    assert c2["content"][0]["text"] == "2"

    status2 = await start_daemon(socket_path, stdio_target, timeout=10.0)
    assert status2["connected"] is True
    assert status2["pid"] != status1["pid"]

    c3 = await daemon_request(
        socket_path, "call", {"name": "counter", "arguments": {}}
    )
    assert c3["content"][0]["text"] == "1"

    disc = await stop_daemon(socket_path)
    assert disc["disconnected"] is True
    assert disc["wasConnected"] is True
    assert not socket_path.exists()

    after = await daemon_status(socket_path)
    assert after["connected"] is False


async def test_daemon_http_redacts_headers(
    socket_path: Path,
    auth_http_server_url: str,
) -> None:
    """Verify HTTP daemon redacts header values in status output."""
    target = HttpTarget(
        url=auth_http_server_url,
        headers={"Authorization": "Bearer secret-token"},
    )
    status = await start_daemon(socket_path, target, timeout=10.0)
    assert status["connected"] is True
    assert status["target"]["headerNames"] == ["Authorization"]
    assert "secret-token" not in str(status)

    res = await daemon_request(
        socket_path,
        "call",
        {"name": "echo", "arguments": {"message": "http-daemon"}},
    )
    assert res["content"][0]["text"] == "http-daemon"

    await stop_daemon(socket_path)


async def test_daemon_idle_timeout_auto_expires(
    socket_path: Path,
    stdio_target: StdioTarget,
) -> None:
    """Verify daemon shuts down automatically after --idle-timeout."""
    status = await start_daemon(
        socket_path, stdio_target, timeout=10.0, idle_timeout=0.8
    )
    assert status["connected"] is True

    for _ in range(40):
        if not socket_path.exists():
            break
        await asyncio.sleep(0.1)

    assert not socket_path.exists()
    after = await daemon_status(socket_path)
    assert after["connected"] is False


async def test_daemon_stale_socket_cleanup(socket_path: Path) -> None:
    """Verify stale socket files are cleaned up and reported as disconnected."""
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    socket_path.write_text("stale", encoding="utf-8")

    with pytest.raises(DaemonError):
        await daemon_request(socket_path, "ping")
    assert not socket_path.exists()

    socket_path.write_text("stale", encoding="utf-8")
    status = await daemon_status(socket_path)
    assert status["connected"] is False
    assert not socket_path.exists()
