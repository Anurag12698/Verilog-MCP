# verilog-mcp

An MCP (Model Context Protocol) server wrapping **Icarus Verilog** (`iverilog` / `vvp`) and **Yosys** over stdio, built with `FastMCP` (`mcp<2`).

## Requirements

- Python >= 3.12 and `uv`
- `iverilog` and `vvp` (tested with Icarus Verilog 12.0)
- `yosys` (tested with Yosys 0.33)

## Setup & Tests

```bash
uv sync
uv run pytest -v
```

The installed console script entry point is `verilog-mcp`, which runs `verilog_mcp.server:main` over stdio.

## Tools

| Tool | Parameters | Description |
| :--- | :--- | :--- |
| `compile_verilog` | `files: list[str]`, `top_module: str` | Compiles with `iverilog -g2012 -grelative-include -s <top_module>` into a temporary directory (so relative `` `include `` works next to each source file). Parses diagnostics (including Icarus errors without an `error:` prefix like `broken.v:3: syntax error`, and `file:line:      : ...` continuation lines) and always returns raw `stderr`. |
| `run_simulation` | `files: list[str]`, `top_module: str`, `timeout_sec: float = 10`, `data_files: list[str] \| None = None` | Compiles with `iverilog -g2012 -grelative-include` and runs the testbench (`top_module`) with `vvp -n` (non-interactive, so `$stop` exits cleanly) inside a temporary directory. Optional `data_files` (`.hex`, `.mem`, `.bin`, `.dat`, `.txt` for `$readmemh`/`$readmemb`) are validated against the workspace and copied into the temp dir preserving relative paths. Kills the process group in `finally` if still running, caps captured stdout/stderr to an 8 KiB head + 8 KiB rolling tail per stream (with complete-line trimming and a truncation marker), includes `success_meaning` clarifying that `success` only means `vvp` exited `0` without timing out, and surfaces `$error` messages separately in `runtime_errors` (without guessing pass/fail from arbitrary printed text). |
| `synthesize_verilog` | `files: list[str]`, `top_module: str` | Runs `yosys -q -p "synth -top <top_module>; tee -q -o stats.json stat -json" <files...>` in a temporary directory and returns `num_cells` and `num_cells_by_type` from the JSON `design` block. |

## Antigravity MCP Configuration

Per the current Antigravity MCP documentation (`https://antigravity.google/docs/mcp.md` and `agy-customizations/docs/mcp_servers.md`), local stdio MCP servers are configured in `~/.gemini/config/mcp_config.json` (global) or `plugins/<plugin_name>/mcp_config.json` (plugin-scoped) under `mcpServers`:

```json
{
  "mcpServers": {
    "verilog-mcp": {
      "command": "/home/nurag/verilog-mcp/.venv/bin/verilog-mcp",
      "env": {
        "VERILOG_WORKSPACE": "/path/to/your/verilog/workspace"
      }
    }
  }
}
```

You can also invoke it via `uv`:

```json
{
  "mcpServers": {
    "verilog-mcp": {
      "command": "/home/nurag/.local/bin/uv",
      "args": ["run", "--directory", "/home/nurag/verilog-mcp", "verilog-mcp"],
      "env": {
        "VERILOG_WORKSPACE": "/path/to/your/verilog/workspace"
      }
    }
  }
}
```

When `VERILOG_WORKSPACE` is unset, the server falls back to its current working directory.

In Antigravity, you can inspect connected MCP servers under **Additional Options (...) > MCP Servers** (or **Plugins > Installed > MCP Servers** in the App, or `/mcp` in the `agy` CLI).

## Demo

![verilog-mcp demo](demo/demo.gif)

`demo/alu.v` is a 4-bit ALU (`ADD`, `SUB`, `AND`, `OR`, plus `zero`) with one deliberate syntax error (a missing `;` on line 13). `demo/alu_tb.v` runs 8 checks across all operations and reports mismatches with `$error`.

After fixing line 13 in `demo/alu.v`:
- `run_simulation` prints `PASS: all 8 ALU checks passed`.
- `synthesize_verilog` reports **57 generic logic cells** (unmapped Yosys internal cells such as `$_ANDNOT_`, `$_XOR_`, `$_MUX_` — **not** gates on a real chip, because this flow does not map to a target standard-cell library).

After recording or trying the demo, restore the deliberate bug with `git restore demo/alu.v`.

## Running in Docker (OS-Level Isolation)

Because path validation alone cannot stop Verilog directives (`` `include ``, `$readmemh`/`$readmemb`, `$fopen`) from accessing files outside the workspace, run untrusted Verilog inside a hardened container.

### Build

```bash
docker build -t verilog-mcp:latest .
```

### Run over stdio

```bash
docker run -i --rm \
  --network none \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  --memory=512m \
  --pids-limit=128 \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  -v /path/to/your/verilog/workspace:/workspace:ro \
  verilog-mcp:latest
```

Note the `-i` flag (without `-t`) so stdin/stdout stay clean for MCP JSON-RPC.

### Matching `mcp_config.json` entry

```json
{
  "mcpServers": {
    "verilog-mcp": {
      "command": "docker",
      "args": [
        "run",
        "-i",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=256m",
        "--memory=512m",
        "--pids-limit=128",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "-v",
        "/path/to/your/verilog/workspace:/workspace:ro",
        "verilog-mcp:latest"
      ]
    }
  }
}
```

## Security Model & Known Limitations

What is enforced by the Python server:
- Only existing regular `.v` and `.sv` source files (and `.hex`, `.mem`, `.bin`, `.dat`, `.txt` for `run_simulation`'s `data_files`) that resolve inside `VERILOG_WORKSPACE` (via `Path.resolve()` and `is_relative_to()`) are accepted. Path traversal (`../`) and symlink escapes are rejected before checking file existence.
- `data_files` are copied (not symlinked) into the temporary directory preserving relative paths, so simulation writes cannot modify workspace files.
- `top_module` must be a plain ASCII identifier matching `[A-Za-z_][A-Za-z0-9_]*`.
- All subprocesses run with `shell=False`, explicit timeouts (capped at 120 s), process-group `SIGKILL` cleanup in a `finally` block if still running (on timeout or unexpected error), `stdin=DEVNULL`, and an 8 KiB head + 8 KiB rolling tail output cap per stream (trimmed to complete lines where possible, keeping raw bytes for a single huge line without newlines, with a `... [N bytes truncated] ...` marker).
- Yosys receives source files as positional CLI arguments (never interpolated into the `-p` script string) and writes `stats.json` to a fixed relative filename inside a temporary directory.
- All build, simulation, and synthesis outputs run in a temporary directory (`vvp` uses it as its working directory).
- Nothing is ever printed to `stdout` (required for stdio JSON-RPC).

Known limitations:
- **In-language file access:** Path validation only checks the file paths passed directly to the MCP tools. It does **not** prevent Verilog source code from using `` `include ``, `$readmemh` / `$readmemb`, or `$fopen` to read or write files outside `VERILOG_WORKSPACE` when processed by `iverilog`, `vvp`, or `yosys`. Running directly on the host offers no isolation against malicious Verilog — use the hardened Docker setup above (or another OS-level sandbox/container).
- **What Docker does and does not isolate:** With `--network none --read-only --tmpfs /tmp:... --memory=512m --pids-limit=128 --cap-drop=ALL --security-opt=no-new-privileges -v <ws>:/workspace:ro`, Verilog cannot reach the network, write to the mounted workspace, read host files outside the mount, escalate privileges, or fork-bomb/OOM the host. It can still read *any* file inside the mounted workspace (via `` `include ``, `$readmemh`, `$fopen`) and write scratch data into the 256 MiB `/tmp` tmpfs. It also does not cap CPU shares unless you additionally pass `--cpus=...`.
- **Generic synthesis counts:** `synthesize_verilog` reports Yosys unmapped generic logic cells (`$_AND_`, `$_XOR_`, `$_DFF_P_`, etc.), not technology-mapped gates on a real chip.
- **Container verification:** Built (`verilog-mcp:latest`) and tested over stdio MCP with the exact flags above as `uid=10001(verilog)`. Confirmed `compile_verilog`, `run_simulation`, and `synthesize_verilog` (`counter.v` → 10 generic logic cells, 4 `$_DFF_P_`), `$fopen` read of a host file outside the mount returned `fd=0`, `` `include `` of that host file failed with `not found`, and `$fopen("/workspace/pwned.txt", "w")` returned `fd=0` without creating the file on the host.
