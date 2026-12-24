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


def test_run_command_kills_process_group_on_unexpected_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import signal
    import subprocess

    real_popen = subprocess.Popen
    spawned: list[subprocess.Popen] = []

    class BoomPopen(real_popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            spawned.append(self)

        def wait(self, timeout=None):
            if timeout is not None:
                raise RuntimeError("boom")
            return super().wait(timeout=timeout)

    monkeypatch.setattr(subprocess, "Popen", BoomPopen)

    try:
        with pytest.raises(RuntimeError, match="boom"):
            run_command([sys.executable, "-c", "import time; time.sleep(30)"], timeout_sec=5)
        assert len(spawned) == 1
        assert spawned[0].poll() is not None
    finally:
        for proc in spawned:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()


def test_run_command_caps_output_size() -> None:
    result = run_command(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('A' * 2500 + 'Z' * 2500); sys.stderr.write('E' * 2500 + 'W' * 2500)",
        ],
        max_output_bytes=128,
    )
    assert result.returncode == 0
    assert result.stdout_truncated is True
    assert result.stderr_truncated is True
    assert result.stdout.startswith("A" * 64)
    assert result.stdout.endswith("Z" * 64)
    assert "4872 bytes truncated" in result.stdout
    assert result.stderr.startswith("E" * 64)
    assert result.stderr.endswith("W" * 64)
    assert "4872 bytes truncated" in result.stderr


def test_run_command_head_and_tail_trim_to_complete_lines() -> None:
    script = (
        "for i in range(2000):\n"
        "    print(f'LINE-{i:04d} abcdefghijklmnopqrstuvwxyz')\n"
    )
    result = run_command([sys.executable, "-c", script])
    assert result.returncode == 0
    assert result.stdout_truncated is True
    assert "bytes truncated" in result.stdout
    lines = result.stdout.splitlines()
    # First line is intact
    assert lines[0] == "LINE-0000 abcdefghijklmnopqrstuvwxyz"
    # Last line is intact
    assert lines[-1] == "LINE-1999 abcdefghijklmnopqrstuvwxyz"
    # Every non-marker line is a complete line (no partial LINE-xxxx fragments)
    marker_lines = [ln for ln in lines if "bytes truncated" in ln]
    assert len(marker_lines) == 1
    non_marker = [ln for ln in lines if ln != marker_lines[0]]
    assert all(ln.startswith("LINE-") and ln.endswith("abcdefghijklmnopqrstuvwxyz") for ln in non_marker)


def test_run_command_default_head_and_tail_8kib_each() -> None:
    # 10 KiB of 'H', 10 KiB of 'M', 10 KiB of 'T' -> keeps 8 KiB head and 8 KiB tail
    script = "import sys; sys.stdout.write('H' * 10240 + 'M' * 10240 + 'T' * 10240)"
    result = run_command([sys.executable, "-c", script])
    assert result.returncode == 0
    assert result.stdout_truncated is True
    assert result.stdout.startswith("H" * 8192)
    assert result.stdout.endswith("T" * 8192)
    assert "M" not in result.stdout
    assert "14336 bytes truncated" in result.stdout


def test_run_command_missing_executable() -> None:
    result = run_command(["definitely_not_a_real_binary_xyz123"])
    assert result.returncode is None
    assert result.timed_out is False
    assert "Command not found" in result.stderr


def test_run_command_missing_cwd(tmp_path: Path) -> None:
    missing_dir = tmp_path / "does_not_exist"
    result = run_command([sys.executable, "-c", "pass"], cwd=missing_dir)
    assert result.returncode is None
    assert result.timed_out is False
    assert "Command not found" not in result.stderr
    assert "Working directory" in result.stderr
    assert str(missing_dir) in result.stderr


def test_run_command_cwd_is_file(tmp_path: Path) -> None:
    not_a_dir = tmp_path / "file.txt"
    not_a_dir.write_text("hi\n")
    result = run_command([sys.executable, "-c", "pass"], cwd=not_a_dir)
    assert result.returncode is None
    assert result.timed_out is False
    assert "Command not found" not in result.stderr
    assert "Working directory" in result.stderr
    assert str(not_a_dir) in result.stderr


@pytest.mark.parametrize("bad_cmd", [[], "echo hi", ["echo", 123]])
def test_run_command_rejects_invalid_cmd(bad_cmd) -> None:
    with pytest.raises(RunnerError):
        run_command(bad_cmd)


@pytest.mark.parametrize("bad_timeout", [0, -1, float("nan"), float("inf"), True, "5", MAX_TIMEOUT_SEC + 1])
def test_validate_timeout_rejects_invalid_values(bad_timeout) -> None:
    with pytest.raises(RunnerError):
        validate_timeout(bad_timeout)
