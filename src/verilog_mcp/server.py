"""MCP server exposing Icarus Verilog and Yosys tools over stdio."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from verilog_mcp.parsers import (
    parse_iverilog_diagnostics,
    parse_vvp_errors,
    parse_yosys_errors,
    parse_yosys_stats,
)
from verilog_mcp.runner import DEFAULT_TIMEOUT_SEC, run_command, validate_timeout
from verilog_mcp.security import (
    get_workspace,
    validate_data_files,
    validate_files,
    validate_top_module,
)

mcp = FastMCP("verilog-mcp")


@mcp.tool()
def compile_verilog(files: list[str], top_module: str) -> dict[str, Any]:
    """Compile Verilog/SystemVerilog files with Icarus Verilog (iverilog -g2012).

    Validates all files are existing .v/.sv files inside the workspace and that
    top_module is a plain ASCII identifier. Writes compiled output to a
    temporary directory and always includes raw stderr alongside parsed
    diagnostics.
    """
    validated_files = validate_files(files)
    top = validate_top_module(top_module)

    with tempfile.TemporaryDirectory(prefix="verilog_mcp_compile_") as tmpdir:
        tmp_path = Path(tmpdir)
        out_path = tmp_path / "design.out"
        cmd = [
            "iverilog",
            "-g2012",
            "-grelative-include",
            "-s",
            top,
            "-o",
            str(out_path),
            *(str(p) for p in validated_files),
        ]
        result = run_command(cmd, cwd=tmp_path, timeout_sec=DEFAULT_TIMEOUT_SEC)

    return {
        "success": result.returncode == 0 and not result.timed_out,
        "top_module": top,
        "returncode": result.returncode,
        "timed_out": result.timed_out,
        "diagnostics": parse_iverilog_diagnostics(result.stderr),
        "stdout": result.stdout,
        "stderr": result.stderr,
        "stdout_truncated": result.stdout_truncated,
        "stderr_truncated": result.stderr_truncated,
        "duration_sec": round(result.duration_sec, 4),
    }


@mcp.tool()
def run_simulation(
    files: list[str],
    top_module: str,
    timeout_sec: float = 10,
    data_files: list[str] | None = None,
) -> dict[str, Any]:
    """Compile with iverilog and simulate the testbench (top_module) with vvp.

    Compilation outputs and vvp's working directory are both placed inside an
    isolated temporary directory. Optional `data_files` (e.g. .hex/.mem/.bin/
    .dat/.txt inputs for $readmemh/$readmemb) are validated against the
    workspace and copied into the temp directory preserving relative paths so
    writes never modify the workspace. Enforces timeout_sec on both compilation
    and simulation and caps captured output size.

    Note: "success" only means compilation succeeded and vvp exited 0 without
    timing out — it does NOT imply testbench assertions passed. Inspect
    "runtime_errors" for $error output and "stdout" for testbench results.
    """
    workspace = get_workspace()
    validated_files = validate_files(files, workspace=workspace)
    validated_data_files = (
        validate_data_files(data_files, workspace=workspace)
        if data_files is not None
        else []
    )
    top = validate_top_module(top_module)
    timeout = validate_timeout(timeout_sec)

    with tempfile.TemporaryDirectory(prefix="verilog_mcp_sim_") as tmpdir:
        tmp_path = Path(tmpdir)
        sim_path = tmp_path / "sim.vvp"
        compile_cmd = [
            "iverilog",
            "-g2012",
            "-grelative-include",
            "-s",
            top,
            "-o",
            str(sim_path),
            *(str(p) for p in validated_files),
        ]
        compile_result = run_command(compile_cmd, cwd=tmp_path, timeout_sec=timeout)

        if compile_result.returncode != 0 or compile_result.timed_out:
            return {
                "success": False,
                "success_meaning": "compilation succeeded and vvp exited 0 without timing out (does not imply testbench assertions passed)",
                "stage": "compile",
                "top_module": top,
                "returncode": compile_result.returncode,
                "timed_out": compile_result.timed_out,
                "diagnostics": parse_iverilog_diagnostics(compile_result.stderr),
                "runtime_errors": [],
                "stdout": compile_result.stdout,
                "stderr": compile_result.stderr,
                "stdout_truncated": compile_result.stdout_truncated,
                "stderr_truncated": compile_result.stderr_truncated,
                "compile_stderr": compile_result.stderr,
                "duration_sec": round(compile_result.duration_sec, 4),
            }

        for data_path in validated_data_files:
            rel_path = data_path.relative_to(workspace)
            dest = tmp_path / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(data_path, dest)

        sim_result = run_command(
            ["vvp", "-n", str(sim_path)],
            cwd=tmp_path,
            timeout_sec=timeout,
        )

    return {
        "success": sim_result.returncode == 0 and not sim_result.timed_out,
        "success_meaning": "vvp exited 0 without timing out (does not imply testbench assertions passed)",
        "stage": "simulate",
        "top_module": top,
        "returncode": sim_result.returncode,
        "timed_out": sim_result.timed_out,
        "diagnostics": [],
        "runtime_errors": parse_vvp_errors(sim_result.stdout, sim_result.stderr),
        "stdout": sim_result.stdout,
        "stderr": sim_result.stderr,
        "stdout_truncated": sim_result.stdout_truncated,
        "stderr_truncated": sim_result.stderr_truncated,
        "compile_stderr": compile_result.stderr,
        "duration_sec": round(compile_result.duration_sec + sim_result.duration_sec, 4),
    }


@mcp.tool()
def synthesize_verilog(files: list[str], top_module: str) -> dict[str, Any]:
    """Synthesize Verilog/SystemVerilog files with Yosys and return cell counts.

    Source file paths are passed as positional CLI arguments (never interpolated
    into the Yosys script), top_module is validated as a plain identifier, and
    stats are written to a fixed relative filename inside a temporary directory
    using `tee -q -o stats.json stat -json`.
    """
    validated_files = validate_files(files)
    top = validate_top_module(top_module)

    with tempfile.TemporaryDirectory(prefix="verilog_mcp_synth_") as tmpdir:
        tmp_path = Path(tmpdir)
        stats_path = tmp_path / "stats.json"
        script = f"synth -top {top}; tee -q -o stats.json stat -json"
        cmd = [
            "yosys",
            "-q",
            "-p",
            script,
            *(str(p) for p in validated_files),
        ]
        result = run_command(cmd, cwd=tmp_path, timeout_sec=DEFAULT_TIMEOUT_SEC)

        stats: dict[str, Any] | None = None
        parse_error: str | None = None
        if result.returncode == 0 and not result.timed_out:
            if stats_path.is_file():
                try:
                    stats = parse_yosys_stats(stats_path.read_text(encoding="utf-8"))
                except ValueError as exc:
                    parse_error = str(exc)
            else:
                parse_error = "Yosys exited with status 0 but did not produce stats.json."

    success = result.returncode == 0 and not result.timed_out and stats is not None
    errors = parse_yosys_errors(result.stderr, result.stdout)
    if parse_error:
        errors.append(parse_error)

    return {
        "success": success,
        "top_module": top,
        "returncode": result.returncode,
        "timed_out": result.timed_out,
        "num_cells": stats["num_cells"] if stats else None,
        "num_cells_by_type": stats["num_cells_by_type"] if stats else None,
        "errors": errors,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "stdout_truncated": result.stdout_truncated,
        "stderr_truncated": result.stderr_truncated,
        "duration_sec": round(result.duration_sec, 4),
    }


def main() -> None:
    """Run the verilog-mcp FastMCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
