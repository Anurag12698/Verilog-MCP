"""Path and identifier validation for verilog-mcp."""

from __future__ import annotations

import os
import re
from pathlib import Path

ALLOWED_EXTENSIONS = frozenset({".v", ".sv"})
ALLOWED_DATA_EXTENSIONS = frozenset({".hex", ".mem", ".bin", ".dat", ".txt"})
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*", re.ASCII)


class SecurityError(ValueError):
    """Raised when a file path, workspace, or module name fails validation."""


def get_workspace() -> Path:
    """Return the resolved workspace directory.

    Uses the VERILOG_WORKSPACE environment variable when set and non-empty;
    otherwise falls back to the current working directory.
    """
    raw = os.environ.get("VERILOG_WORKSPACE")
    base = Path(raw).expanduser() if raw else Path.cwd()
    workspace = base.resolve()
    if not workspace.exists():
        raise SecurityError(f"Workspace directory does not exist: {workspace}")
    if not workspace.is_dir():
        raise SecurityError(f"Workspace path is not a directory: {workspace}")
    return workspace


def validate_file(
    file_path: str,
    workspace: Path | None = None,
    *,
    allowed_extensions: frozenset[str] = ALLOWED_EXTENSIONS,
) -> Path:
    """Validate a single file path against the workspace and allowed extensions.

    Only existing regular files with an extension in `allowed_extensions` that
    resolve inside the workspace are accepted. Symlinks pointing outside the
    workspace are rejected.
    """
    if not isinstance(file_path, str) or not file_path.strip():
        raise SecurityError("File path must be a non-empty string.")
    if any(ch in file_path for ch in ("\x00", "\n", "\r")):
        raise SecurityError("File path contains forbidden control characters.")

    ws = get_workspace() if workspace is None else workspace.resolve()
    resolved = (ws / file_path).resolve()

    if not resolved.is_relative_to(ws):
        raise SecurityError(
            f"Access denied: '{file_path}' resolves outside the workspace."
        )
    if not resolved.exists():
        raise SecurityError(f"File does not exist: '{file_path}'.")
    if not resolved.is_file():
        raise SecurityError(f"Path is not a regular file: '{file_path}'.")
    if resolved.suffix not in allowed_extensions:
        allowed_list = ", ".join(sorted(allowed_extensions))
        raise SecurityError(
            f"Unsupported file extension '{resolved.suffix}' for '{file_path}'. "
            f"Only {allowed_list} files are allowed."
        )
    return resolved


def validate_files(files: list[str], workspace: Path | None = None) -> list[Path]:
    """Validate a non-empty list of Verilog/SystemVerilog source files."""
    if not isinstance(files, (list, tuple)) or len(files) == 0:
        raise SecurityError("At least one source file must be provided.")
    ws = get_workspace() if workspace is None else workspace.resolve()
    return [validate_file(f, workspace=ws) for f in files]


def validate_data_files(files: list[str], workspace: Path | None = None) -> list[Path]:
    """Validate a list of simulation data files (e.g. for $readmemh/$readmemb)."""
    if not isinstance(files, (list, tuple)):
        raise SecurityError("data_files must be a list of file paths.")
    ws = get_workspace() if workspace is None else workspace.resolve()
    return [
        validate_file(f, workspace=ws, allowed_extensions=ALLOWED_DATA_EXTENSIONS)
        for f in files
    ]


def validate_top_module(top_module: str) -> str:
    """Validate that top_module is a plain ASCII Verilog identifier."""
    if not isinstance(top_module, str) or not top_module:
        raise SecurityError("top_module must be a non-empty string.")
    if _IDENTIFIER_RE.fullmatch(top_module) is None:
        raise SecurityError(
            f"Invalid top_module identifier: {top_module!r}. "
            "Must match [A-Za-z_][A-Za-z0-9_]*."
        )
    return top_module
