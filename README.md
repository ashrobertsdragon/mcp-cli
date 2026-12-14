# mcp-cli

A stateless, `curl`-style CLI client for [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) servers with an optional single-session background daemon.

## Features

- **Modern MCP transports**: Connects over `stdio` (`--cmd`, `--cmd-arg`) and Streamable HTTP (`--url`).
- **Tools-focused primitives**: `info`, `ping`, `tools [tool_name]`, and `call <tool_name>`.
- **JSON-first output**: Clean JSON on `stdout` for scripting and `jq`, with `--pretty` for Rich human-readable formatting and structured JSON errors on `stderr`.
- **Flexible tool arguments**: Pass JSON via `--args '{...}'`, `--args @file.json`, `--args -` / piped `stdin`, and/or overlay HTTPie-style `-a key=str` and `-a count:=5` pairs.
- **Transport-level options**: Repeatable `-H/--header` for HTTP and `-e/--env` + `--cwd` for `stdio`.
- **Single-session background daemon**: `connect` / `disconnect` / `status` keep one persistent MCP session alive over a Unix domain socket, with automatic session replacement and configurable `--idle-timeout` (default 30 minutes).

## Requirements

- Python `>=3.12`
- [`uv`](https://docs.astral.sh/uv/)

## Quick Start

1. **Install dependencies**:

   ```bash
   uv sync
   ```

2. **One-shot inspection and tool invocation**:

   ```bash
   # Streamable HTTP
   uv run mcp-cli --url http://localhost:8000/mcp info
   uv run mcp-cli --url http://localhost:8000/mcp -H "Authorization: Bearer token" tools
   uv run mcp-cli call add --url http://localhost:8000/mcp -a a:=2 -a b:=3

   # Stdio
   uv run mcp-cli --cmd python --cmd-arg server.py tools
   uv run mcp-cli call echo --cmd npx --cmd-arg=-y --cmd-arg @modelcontextprotocol/server-everything -a message=hello
   ```

3. **Persistent background session**:

   ```bash
   uv run mcp-cli connect --cmd python --cmd-arg server.py
   uv run mcp-cli status --pretty
   uv run mcp-cli tools
   uv run mcp-cli call counter
   uv run mcp-cli disconnect
   ```

## Commands & Options

### Commands

| Command | Description |
| :--- | :--- |
| `connect` | Start a persistent background daemon session for `--url` or `--cmd` (auto-replaces any active session). |
| `disconnect` | Stop the active background daemon session. |
| `status` | Show active session status (secret header values and env var values are redacted). |
| `info` | Show server `InitializeResult` (`protocolVersion`, `serverInfo`, `capabilities`). |
| `ping` | Send an MCP ping and report round-trip latency in milliseconds. |
| `tools [tool_name]` | List all tools, or show the full `inputSchema` for a specific tool. |
| `call <tool_name>` | Invoke a tool and print its `CallToolResult`. |

### Shared Options

Shared transport and output options can be placed either before or after the subcommand:

- `--url <url>`: Streamable HTTP MCP server URL.
- `--cmd <binary>`: Stdio MCP server executable.
- `--cmd-arg <arg>`: Repeatable argument passed to `--cmd` (use `--cmd-arg=-flag` for values starting with `-`).
- `-H, --header <Name: Value>`: Repeatable HTTP header.
- `-e, --env <KEY=VALUE>`: Repeatable stdio environment variable.
- `--cwd <path>`: Working directory for stdio server.
- `--pretty`: Render Rich human-readable output instead of JSON.
- `--timeout <seconds>`: Request and connection timeout in seconds (default: `30`).
- `--socket <path>`: Override Unix socket path (defaults to `$MCP_CLI_SOCKET`, then `$XDG_RUNTIME_DIR/mcp-cli/session.sock`, then `/tmp/mcp-cli-<uid>/session.sock`).
- `-v, --verbose`: Forward stdio server `stderr` (suppressed by default).
- `--version`: Print version and exit.

### `connect` and `call` Specific Options

- `connect --idle-timeout <seconds>`: Idle auto-expire timeout in seconds (`0` disables; default `1800`).
- `call --args <json|@file|->`: Base JSON object string, `@file.json` path, or `-` to read from `stdin` (piped `stdin` is also read automatically when `--args` is omitted).
- `call -a, --arg <key=val|key:=json>`: Repeatable argument overlaid onto `--args` (`=` for string values, `:=` for JSON-parsed values).

## Exit Codes

| Code | Meaning |
| :--- | :--- |
| `0` | Success. |
| `1` | Connection, timeout, protocol, or daemon error. |
| `2` | CLI usage or argument validation error. |
| `3` | Tool executed and returned `isError: true` (result JSON is still written to `stdout`). |

## Development

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyrefly check
uv run pytest -v
```

## License

[MIT](LICENSE)
