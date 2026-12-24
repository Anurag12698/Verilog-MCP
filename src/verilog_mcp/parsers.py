"""Parsers for Icarus Verilog diagnostics and Yosys synthesis stats."""

from __future__ import annotations

import json
from typing import Any
import re

# Matches e.g.:
#   /tmp/dup.v:2:      : It was declared here as a net.
_IVERILOG_FILE_LINE_CONT_RE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):\s+:\s*(?P<message>.+)$"
)

# Matches e.g.:
#   broken.v:3: syntax error
#   foo.v:12: error: something bad
#   foo.v:5: warning: unused wire
_IVERILOG_FILE_LINE_RE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):\s*(?:(?P<severity>error|warning|sorry):\s*)?(?P<message>.+)$",
    re.IGNORECASE,
)

# Matches e.g.:
#   error: Unable to find the root module "nonexistent" in the Verilog source.
_IVERILOG_LABEL_RE = re.compile(
    r"^(?P<severity>error|warning|sorry):\s*(?P<message>.+)$",
    re.IGNORECASE,
)

_IVERILOG_NOISE_RE = re.compile(
    r"^(?:I give up\.|\d+\s+error\(s\)\s+during\s+elaboration\.)$",
    re.IGNORECASE,
)

_YOSYS_ERROR_RE = re.compile(r"(?:^|:\s*)(ERROR:\s*.+)$")

# Matches real Icarus Verilog vvp $error output:
#   ERROR: /tmp/err_tb.v:4: bad value: 7
#          Time: 0  Scope: err_tb
_VVP_ERROR_RE = re.compile(
    r"^ERROR:\s+(?P<file>.+?):(?P<line>\d+):\s*(?P<message>.*)$"
)
_VVP_TIME_SCOPE_RE = re.compile(
    r"^\s*Time:\s*(?P<time>\S+)\s+Scope:\s*(?P<scope>\S+)\s*$"
)


def parse_iverilog_diagnostics(stderr: str) -> list[dict[str, Any]]:
    """Parse structured diagnostics from Icarus Verilog stderr.

    Icarus emits syntax errors without an 'error:' label (for example,
    'broken.v:3: syntax error'), so file:line messages without an explicit
    severity prefix are classified as 'error'.
    """
    diagnostics: list[dict[str, Any]] = []
    for raw_line in stderr.splitlines():
        line = raw_line.strip()
        if not line or _IVERILOG_NOISE_RE.match(line):
            continue

        match = _IVERILOG_FILE_LINE_CONT_RE.match(line)
        if match:
            if diagnostics:
                extra = match.group("message").strip()
                if extra:
                    loc = f"{match.group('file')}:{match.group('line')}:"
                    diagnostics[-1]["message"] = (
                        f"{diagnostics[-1]['message']} {loc} {extra}"
                    )
            continue

        match = _IVERILOG_FILE_LINE_RE.match(line)
        if match:
            severity = (match.group("severity") or "error").lower()
            diagnostics.append(
                {
                    "file": match.group("file"),
                    "line": int(match.group("line")),
                    "severity": severity,
                    "message": match.group("message").strip(),
                }
            )
            continue

        match = _IVERILOG_LABEL_RE.match(line)
        if match:
            diagnostics.append(
                {
                    "file": None,
                    "line": None,
                    "severity": match.group("severity").lower(),
                    "message": match.group("message").strip(),
                }
            )
            continue

        # Attach indented continuation lines (e.g., "     : Perhaps ...") to the
        # preceding diagnostic message when present.
        if line.startswith(":") and diagnostics:
            extra = line[1:].strip()
            if extra:
                diagnostics[-1]["message"] = f"{diagnostics[-1]['message']} {extra}"

    return diagnostics


def parse_yosys_stats(stats_json_text: str) -> dict[str, Any]:
    """Parse the 'design' block from Yosys `stat -json` output."""
    try:
        payload = json.loads(stats_json_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Failed to parse Yosys stats JSON: {exc}") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("design"), dict):
        raise ValueError("Yosys stats JSON is missing a 'design' object.")

    design = payload["design"]
    if "num_cells" not in design or "num_cells_by_type" not in design:
        raise ValueError(
            "Yosys 'design' block is missing 'num_cells' or 'num_cells_by_type'."
        )

    num_cells_by_type = design["num_cells_by_type"]
    if not isinstance(num_cells_by_type, dict):
        raise ValueError("Yosys 'num_cells_by_type' must be an object.")

    return {
        "num_cells": int(design["num_cells"]),
        "num_cells_by_type": {str(k): int(v) for k, v in num_cells_by_type.items()},
    }


def parse_yosys_errors(stderr: str, stdout: str = "") -> list[str]:
    """Extract Yosys ERROR lines from stderr (and stdout if present)."""
    errors: list[str] = []
    for text in (stderr, stdout):
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            match = _YOSYS_ERROR_RE.search(line)
            if match:
                errors.append(line)
    return errors


def parse_vvp_errors(stdout: str, stderr: str = "") -> list[dict[str, Any]]:
    """Extract structured Icarus Verilog `$error` messages from vvp output.

    Does not guess pass/fail from arbitrary printed text (such as `$display`).
    """
    errors: list[dict[str, Any]] = []
    for text in (stdout, stderr):
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            match = _VVP_ERROR_RE.match(lines[i])
            if not match:
                i += 1
                continue
            time_val: str | None = None
            scope_val: str | None = None
            if i + 1 < len(lines):
                meta = _VVP_TIME_SCOPE_RE.match(lines[i + 1])
                if meta:
                    time_val = meta.group("time")
                    scope_val = meta.group("scope")
                    i += 1
            errors.append(
                {
                    "file": match.group("file"),
                    "line": int(match.group("line")),
                    "message": match.group("message").strip(),
                    "time": time_val,
                    "scope": scope_val,
                }
            )
            i += 1
    return errors
