"""Pure parsing helpers for headers, env vars, tool arguments, and targets."""

import json
from pathlib import Path
from typing import Any

from mcp_cli.models import HttpTarget, StdioTarget, Target, UsageError


def parse_headers(raw_headers: list[str]) -> dict[str, str]:
    """Parse repeatable HTTP header strings in 'Name: Value' format."""
    headers: dict[str, str] = {}
    for item in raw_headers:
        if ":" not in item:
            raise UsageError(
                f"Invalid header {item!r}: expected 'Name: Value' format"
            )
        name, value = item.split(":", 1)
        name = name.strip()
        value = value.strip()
        if not name:
            raise UsageError(
                f"Invalid header {item!r}: header name cannot be empty"
            )
        headers[name] = value
    return headers


def parse_env_vars(raw_envs: list[str]) -> dict[str, str]:
    """Parse repeatable environment variable strings in 'KEY=VALUE' format."""
    env: dict[str, str] = {}
    for item in raw_envs:
        if "=" not in item:
            raise UsageError(
                f"Invalid env var {item!r}: expected 'KEY=VALUE' format"
            )
        key, value = item.split("=", 1)
        if not key:
            raise UsageError(
                f"Invalid environment variable {item!r}: key cannot be empty"
            )
        env[key] = value
    return env


def _parse_json_object(raw_text: str, source: str) -> dict[str, Any]:
    """Parse raw text as a JSON object, raising UsageError on failure."""
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise UsageError(f"Invalid JSON in {source}: {exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise UsageError(
            f"Expected a JSON object in {source}, got {type(parsed).__name__}"
        )
    return parsed


def parse_tool_arguments(
    args_raw: str | None,
    kv_args: list[str],
    stdin_text: str | None = None,
) -> dict[str, Any]:
    """Build tool arguments from --args JSON/file/stdin and -a key=val pairs."""
    if args_raw == "-":
        if stdin_text is None or not stdin_text.strip():
            raise UsageError("Expected JSON object on stdin for '--args -'")
        result = _parse_json_object(stdin_text, "stdin")
    elif args_raw is not None and args_raw.startswith("@"):
        file_path = Path(args_raw[1:])
        if not str(file_path):
            raise UsageError("Missing file path after '@' in --args")
        try:
            content = file_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise UsageError(
                f"Could not read arguments file '{file_path}': {exc}"
            ) from exc
        result = _parse_json_object(content, f"file '{file_path}'")
    elif args_raw is not None:
        result = _parse_json_object(args_raw, "--args")
    elif stdin_text is not None and stdin_text.strip():
        result = _parse_json_object(stdin_text, "stdin")
    else:
        result = {}

    for item in kv_args:
        idx_colon_eq = item.find(":=")
        idx_eq = item.find("=")
        if idx_colon_eq != -1 and (idx_eq == -1 or idx_colon_eq < idx_eq):
            key = item[:idx_colon_eq]
            raw_val = item[idx_colon_eq + 2 :]
            if not key:
                raise UsageError(
                    f"Invalid argument {item!r}: key cannot be empty"
                )
            try:
                value: Any = json.loads(raw_val)
            except json.JSONDecodeError as exc:
                raise UsageError(
                    f"Invalid JSON value for '{key}:=' in {item!r}: {exc.msg}"
                ) from exc
        elif idx_eq != -1:
            key = item[:idx_eq]
            value = item[idx_eq + 1 :]
            if not key:
                raise UsageError(
                    f"Invalid argument {item!r}: key cannot be empty"
                )
        else:
            raise UsageError(
                f"Invalid argument {item!r}: "
                "expected 'key=value' or 'key:=json_value'"
            )
        result[key] = value

    return result


def resolve_target(
    url: str | None,
    cmd: str | None,
    cmd_args: list[str],
    headers: list[str],
    envs: list[str],
    cwd: str | None,
) -> Target | None:
    """Validate transport flags and build HttpTarget, StdioTarget, or None."""
    if url is not None and cmd is not None:
        raise UsageError("Cannot specify both --url and --cmd")

    if url is not None:
        if cmd_args or envs or cwd is not None:
            raise UsageError(
                "--cmd-arg, --env, and --cwd are only valid with --cmd"
            )
        return HttpTarget(url=url, headers=parse_headers(headers))

    if cmd is not None:
        if headers:
            raise UsageError("--header is only valid with --url")
        return StdioTarget(
            command=cmd,
            args=list(cmd_args),
            env=parse_env_vars(envs),
            cwd=cwd,
        )

    if cmd_args or headers or envs or cwd is not None:
        raise UsageError(
            "Transport modifiers (--cmd-arg, --header, --env, --cwd) "
            "require --url or --cmd"
        )
    return None
