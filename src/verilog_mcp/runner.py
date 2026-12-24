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
HEAD_BYTES = 8 * 1024  # 8 KiB
TAIL_BYTES = 8 * 1024  # 8 KiB
MAX_OUTPUT_BYTES = HEAD_BYTES + TAIL_BYTES  # 16 KiB per stream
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


class _StreamCapture:
    """Bounded capture keeping a fixed head and a rolling tail per stream."""

    def __init__(self, max_bytes: int) -> None:
        self._head_limit = max_bytes // 2
        self._tail_limit = max_bytes - self._head_limit
        self._head = bytearray()
        self._tail = bytearray()
        self._dropped_bytes = 0

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        head_space = self._head_limit - len(self._head)
        if head_space > 0:
            self._head.extend(chunk[:head_space])
            chunk = chunk[head_space:]
        if not chunk:
            return
        if self._tail_limit == 0:
            self._dropped_bytes += len(chunk)
            return
        if len(chunk) >= self._tail_limit:
            self._dropped_bytes += len(self._tail) + (len(chunk) - self._tail_limit)
            self._tail[:] = chunk[-self._tail_limit :]
        else:
            overflow = len(self._tail) + len(chunk) - self._tail_limit
            if overflow > 0:
                self._dropped_bytes += overflow
                del self._tail[:overflow]
            self._tail.extend(chunk)

    def finish(self) -> tuple[str, bool]:
        if self._dropped_bytes == 0:
            raw = bytes(self._head + self._tail)
            return raw.decode("utf-8", errors="replace"), False

        dropped = self._dropped_bytes
        head_bytes = bytes(self._head)
        tail_bytes = bytes(self._tail)

        # Trim head and tail to complete lines when a newline boundary exists.
        head_nl = head_bytes.rfind(b"\n")
        if head_nl >= 0:
            dropped += len(head_bytes) - (head_nl + 1)
            head_bytes = head_bytes[: head_nl + 1]

        tail_nl = tail_bytes.find(b"\n")
        if 0 <= tail_nl < len(tail_bytes) - 1:
            dropped += tail_nl + 1
            tail_bytes = tail_bytes[tail_nl + 1 :]

        head_text = head_bytes.decode("utf-8", errors="replace")
        tail_text = tail_bytes.decode("utf-8", errors="replace")
        marker = f"... [{dropped} bytes truncated] ..."

        parts: list[str] = []
        if head_text:
            parts.append(head_text if head_text.endswith("\n") else head_text + "\n")
        parts.append(marker + ("\n" if tail_text else ""))
        if tail_text:
            parts.append(tail_text)
        return "".join(parts), True


def _drain_stream(stream, capture: _StreamCapture) -> None:
    """Read a subprocess pipe to EOF into a bounded head+tail capture."""
    try:
        while True:
            chunk = stream.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            capture.feed(chunk)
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
    except FileNotFoundError as exc:
        if cwd is not None and (str(exc.filename) == str(cwd) or not Path(cwd).exists()):
            detail = f"Working directory not found: {cwd}"
        else:
            detail = f"Command not found: {cmd[0]}"
        return CommandResult(
            returncode=None,
            stdout="",
            stderr=detail,
            timed_out=False,
            stdout_truncated=False,
            stderr_truncated=False,
            duration_sec=time.monotonic() - start,
        )
    except NotADirectoryError:
        return CommandResult(
            returncode=None,
            stdout="",
            stderr=f"Working directory is not a directory: {cwd}",
            timed_out=False,
            stdout_truncated=False,
            stderr_truncated=False,
            duration_sec=time.monotonic() - start,
        )

    stdout_capture = _StreamCapture(max_output_bytes)
    stderr_capture = _StreamCapture(max_output_bytes)

    stdout_thread = threading.Thread(
        target=_drain_stream,
        args=(proc.stdout, stdout_capture),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=_drain_stream,
        args=(proc.stderr, stderr_capture),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        if proc.poll() is None:
            _kill_process_group(proc.pid)
            proc.wait()

    stdout_thread.join(timeout=2.0)
    stderr_thread.join(timeout=2.0)

    stdout_text, stdout_truncated = stdout_capture.finish()
    stderr_text, stderr_truncated = stderr_capture.finish()

    duration = time.monotonic() - start
    return CommandResult(
        returncode=None if timed_out else proc.returncode,
        stdout=stdout_text,
        stderr=stderr_text,
        timed_out=timed_out,
        stdout_truncated=stdout_truncated,
        stderr_truncated=stderr_truncated,
        duration_sec=duration,
    )
