"""Tests for verilog_mcp.runner."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from verilog_mcp.runner import (
    MAX_TIMEOUT_SEC,
    RunnerError,
    run_command,
    validate_timeout,
)


def test_run_command_captures_stdout_and_stderr() -> None:
    result = run_command(
        [sys.executable, "-c", "import sys; print('hello'); print('oops', file=sys.stderr)"]
    )
    assert result.returncode == 0
    assert result.stdout == "hello\n"
    assert result.stderr == "oops\n"
    assert result.timed_out is False
    assert result.stdout_truncated is False
    assert result.stderr_truncated is False
    assert result.duration_sec >= 0


def test_run_command_nonzero_exit_code() -> None:
    result = run_command([sys.executable, "-c", "import sys; sys.exit(7)"])
    assert result.returncode == 7
    assert result.timed_out is False


def test_run_command_respects_cwd(tmp_path: Path) -> None:
    result = run_command([sys.executable, "-c", "import os; print(os.getcwd())"], cwd=tmp_path)
    assert result.returncode == 0
    assert Path(result.stdout.strip()).resolve() == tmp_path.resolve()


def test_run_command_times_out_and_kills_process() -> None:
    result = run_command(
        [sys.executable, "-c", "import time; print('before', flush=True); time.sleep(30)"],
        timeout_sec=0.3,
    )
    assert result.timed_out is True
    assert result.returncode is None
    assert "before" in result.stdout
    assert result.duration_sec < 5.0


def test_run_command_caps_output_size() -> None:
    result = run_command(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('A' * 5000); sys.stderr.write('E' * 5000)",
        ],
        max_output_bytes=128,
    )
    assert result.returncode == 0
    assert result.stdout_truncated is True
    assert result.stderr_truncated is True
    assert result.stdout == "A" * 128
    assert result.stderr == "E" * 128


def test_run_command_missing_executable() -> None:
    result = run_command(["definitely_not_a_real_binary_xyz123"])
    assert result.returncode is None
    assert result.timed_out is False
    assert "Command not found" in result.stderr


@pytest.mark.parametrize("bad_cmd", [[], "echo hi", ["echo", 123]])
def test_run_command_rejects_invalid_cmd(bad_cmd) -> None:
    with pytest.raises(RunnerError):
        run_command(bad_cmd)


@pytest.mark.parametrize("bad_timeout", [0, -1, float("nan"), float("inf"), True, "5", MAX_TIMEOUT_SEC + 1])
def test_validate_timeout_rejects_invalid_values(bad_timeout) -> None:
    with pytest.raises(RunnerError):
        validate_timeout(bad_timeout)
