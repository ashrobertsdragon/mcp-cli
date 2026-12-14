"""Unit tests for header, env var, tool argument, and target parsing."""

from pathlib import Path

import pytest

from mcp_cli.models import HttpTarget, StdioTarget, UsageError
from mcp_cli.parsing import (
    parse_env_vars,
    parse_headers,
    parse_tool_arguments,
    resolve_target,
)


def test_parse_headers_valid() -> None:
    """Parse standard and colon-containing header values."""
    parsed = parse_headers(
        ["Authorization: Bearer tok:123", "X-Custom:  value "]
    )
    assert parsed == {"Authorization": "Bearer tok:123", "X-Custom": "value"}


@pytest.mark.parametrize(
    "raw", ["NoColon", ": missing-name", "   : blank-name"]
)
def test_parse_headers_invalid(raw: str) -> None:
    """Reject malformed headers with UsageError."""
    with pytest.raises(UsageError):
        parse_headers([raw])


def test_parse_env_vars_valid() -> None:
    """Parse KEY=VALUE pairs including equals signs in values."""
    parsed = parse_env_vars(["FOO=bar", "CONN=a=1;b=2", "EMPTY="])
    assert parsed == {"FOO": "bar", "CONN": "a=1;b=2", "EMPTY": ""}


@pytest.mark.parametrize("raw", ["NO_EQUALS", "=missing-key"])
def test_parse_env_vars_invalid(raw: str) -> None:
    """Reject malformed env vars with UsageError."""
    with pytest.raises(UsageError):
        parse_env_vars([raw])


def test_parse_tool_arguments_json_and_kv_overlay() -> None:
    """Overlay -a key=value and key:=json on top of --args JSON."""
    result = parse_tool_arguments(
        '{"a": 1, "b": "old", "keep": true}',
        ["b=new", "a:=42", "flag:=false", "items:=[1, 2]", "expr=x:=y"],
    )
    assert result == {
        "a": 42,
        "b": "new",
        "keep": True,
        "flag": False,
        "items": [1, 2],
        "expr": "x:=y",
    }


def test_parse_tool_arguments_from_file(tmp_path: Path) -> None:
    """Load JSON object from @file.json."""
    args_file = tmp_path / "args.json"
    args_file.write_text(
        '{"message": "from-file", "count": 3}', encoding="utf-8"
    )
    result = parse_tool_arguments(f"@{args_file}", ["count:=4"])
    assert result == {"message": "from-file", "count": 4}


def test_parse_tool_arguments_from_stdin() -> None:
    """Load JSON object from explicit '--args -' and implicit piped stdin."""
    assert parse_tool_arguments("-", [], stdin_text='{"x": 10}') == {"x": 10}
    assert parse_tool_arguments(None, ["y=hi"], stdin_text='{"x": 10}') == {
        "x": 10,
        "y": "hi",
    }


@pytest.mark.parametrize(
    ("args_raw", "kv_args", "stdin_text"),
    [
        ("not-json", [], None),
        ("[1, 2, 3]", [], None),
        ("-", [], ""),
        ("@/nonexistent/path/does_not_exist.json", [], None),
        (None, ["no_equals"], None),
        (None, ["=empty"], None),
        (None, [":=123"], None),
        (None, ["bad:=not_json"], None),
    ],
)
def test_parse_tool_arguments_errors(
    args_raw: str | None,
    kv_args: list[str],
    stdin_text: str | None,
) -> None:
    """Reject invalid JSON, non-object payloads, missing files, and bad kv syntax."""
    with pytest.raises(UsageError):
        parse_tool_arguments(args_raw, kv_args, stdin_text=stdin_text)


def test_resolve_target_variants() -> None:
    """Resolve HTTP, stdio, and None targets cleanly."""
    http = resolve_target(
        "http://localhost:8000/mcp", None, [], ["X-A: 1"], [], None
    )
    assert http == HttpTarget(
        url="http://localhost:8000/mcp", headers={"X-A": "1"}
    )

    stdio = resolve_target(None, "python", ["-m", "srv"], [], ["K=V"], "/tmp")
    assert stdio == StdioTarget(
        command="python", args=["-m", "srv"], env={"K": "V"}, cwd="/tmp"
    )

    assert resolve_target(None, None, [], [], [], None) is None


@pytest.mark.parametrize(
    ("url", "cmd", "cmd_args", "headers", "envs", "cwd"),
    [
        ("http://x", "python", [], [], [], None),
        ("http://x", None, ["--flag"], [], [], None),
        ("http://x", None, [], [], ["K=V"], None),
        ("http://x", None, [], [], [], "/tmp"),
        (None, "python", [], ["H: 1"], [], None),
        (None, None, ["--arg"], [], [], None),
        (None, None, [], ["H: 1"], [], None),
        (None, None, [], [], ["K=V"], None),
        (None, None, [], [], [], "/tmp"),
    ],
)
def test_resolve_target_conflicts(
    url: str | None,
    cmd: str | None,
    cmd_args: list[str],
    headers: list[str],
    envs: list[str],
    cwd: str | None,
) -> None:
    """Reject conflicting or orphaned transport options."""
    with pytest.raises(UsageError):
        resolve_target(url, cmd, cmd_args, headers, envs, cwd)
