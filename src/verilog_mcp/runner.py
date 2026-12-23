"""Safe subprocess execution with timeouts, process-group cleanup, and output capping."""

from __future__ import annotations

import math
import os
import signal
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TIMEOUT_SEC = 10.0
MAX_TIMEOUT_SEC = 120.0
MAX_OUTPUT_BYTES = 64 * 1024  # 64 KiB per stream
_READ_CHUNK_BYTES = 4096


class RunnerError(ValueError):
    """Raised when runner inputs (command or timeout) are invalid."""


@dataclass(frozen=True)
class CommandResult:
    """Result of executing an external command."""

    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    stdout_truncated: bool
    stderr_truncated: bool
    duration_sec: float


def validate_timeout(timeout_sec: float | int) -> float:
    """Validate that timeout_sec is a finite positive number within bounds."""
    if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)):
        raise RunnerError("timeout_sec must be a number.")
    value = float(timeout_sec)
    if not math.isfinite(value) or value <= 0:
        raise RunnerError("timeout_sec must be a finite positive number.")
    if value > MAX_TIMEOUT_SEC:
        raise RunnerError(f"timeout_sec must be at most {MAX_TIMEOUT_SEC:g} seconds.")
    return value


def _drain_stream(
    stream,
    limit: int,
    buf: bytearray,
    flag: list[bool],
) -> None:
    """Read a subprocess pipe to EOF while storing at most `limit` bytes."""
    try:
        while True:
            chunk = stream.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            remaining = limit - len(buf)
            if remaining > 0:
                buf.extend(chunk[:remaining])
            if len(chunk) > remaining:
                flag[0] = True
    finally:
        stream.close()


def _kill_process_group(pid: int) -> None:
    """Terminate the whole process group started for a subprocess."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_command(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout_sec: float | int = DEFAULT_TIMEOUT_SEC,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
) -> CommandResult:
    """Run a command without a shell, enforcing a timeout and output byte cap.

    Stdout and stderr are drained in background threads so a noisy subprocess
    cannot exhaust memory or deadlock on a full pipe buffer. On timeout, the
    entire process group is killed with SIGKILL.
    """
    if isinstance(cmd, (str, bytes)) or not isinstance(cmd, Sequence) or len(cmd) == 0:
        raise RunnerError("cmd must be a non-empty sequence of strings.")
    if not all(isinstance(part, str) for part in cmd):
        raise RunnerError("All command arguments must be strings.")
    if isinstance(max_output_bytes, bool) or not isinstance(max_output_bytes, int) or max_output_bytes < 0:
        raise RunnerError("max_output_bytes must be a non-negative integer.")

    timeout = validate_timeout(timeout_sec)
    start = time.monotonic()

    try:
        proc = subprocess.Popen(
            list(cmd),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            start_new_session=True,
        )
    except FileNotFoundError:
        return CommandResult(
            returncode=None,
            stdout="",
            stderr=f"Command not found: {cmd[0]}",
            timed_out=False,
            stdout_truncated=False,
            stderr_truncated=False,
            duration_sec=time.monotonic() - start,
        )

    stdout_buf = bytearray()
    stderr_buf = bytearray()
    stdout_trunc = [False]
    stderr_trunc = [False]

    stdout_thread = threading.Thread(
        target=_drain_stream,
        args=(proc.stdout, max_output_bytes, stdout_buf, stdout_trunc),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=_drain_stream,
        args=(proc.stderr, max_output_bytes, stderr_buf, stderr_trunc),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_group(proc.pid)
        proc.wait()

    stdout_thread.join(timeout=2.0)
    stderr_thread.join(timeout=2.0)

    duration = time.monotonic() - start
    return CommandResult(
        returncode=None if timed_out else proc.returncode,
        stdout=stdout_buf.decode("utf-8", errors="replace"),
        stderr=stderr_buf.decode("utf-8", errors="replace"),
        timed_out=timed_out,
        stdout_truncated=stdout_trunc[0],
        stderr_truncated=stderr_trunc[0],
        duration_sec=duration,
    )
