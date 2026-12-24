"""Tests for verilog_mcp.parsers."""

from __future__ import annotations

import json

import pytest

from verilog_mcp.parsers import (
    parse_iverilog_diagnostics,
    parse_yosys_errors,
    parse_yosys_stats,
)


def test_parse_iverilog_syntax_error_without_label() -> None:
    stderr = "tests/fixtures/broken.v:3: syntax error\nI give up.\n"
    diags = parse_iverilog_diagnostics(stderr)
    assert diags == [
        {
            "file": "tests/fixtures/broken.v",
            "line": 3,
            "severity": "error",
            "message": "syntax error",
        }
    ]


def test_parse_iverilog_error_with_continuation_line() -> None:
    stderr = (
        'error: Unable to find the root module "nonexistent" in the Verilog source.\n'
        "     : Perhaps ``-s nonexistent'' is incorrect?\n"
        "1 error(s) during elaboration.\n"
    )
    diags = parse_iverilog_diagnostics(stderr)
    assert len(diags) == 1
    assert diags[0]["file"] is None
    assert diags[0]["line"] is None
    assert diags[0]["severity"] == "error"
    assert "nonexistent" in diags[0]["message"]
    assert "Perhaps" in diags[0]["message"]


def test_parse_iverilog_file_line_continuation() -> None:
    stderr = (
        "/tmp/dup.v:3: error: 'x' has already been declared in this scope.\n"
        "/tmp/dup.v:2:      : It was declared here as a net.\n"
    )
    diags = parse_iverilog_diagnostics(stderr)
    assert diags == [
        {
            "file": "/tmp/dup.v",
            "line": 3,
            "severity": "error",
            "message": (
                "'x' has already been declared in this scope. "
                "/tmp/dup.v:2: It was declared here as a net."
            ),
        }
    ]


def test_parse_iverilog_warning_and_explicit_error() -> None:
    stderr = (
        "top.v:4: warning: implicit net foo\n"
        "top.v:9: error: unknown module bar\n"
    )
    diags = parse_iverilog_diagnostics(stderr)
    assert diags == [
        {
            "file": "top.v",
            "line": 4,
            "severity": "warning",
            "message": "implicit net foo",
        },
        {
            "file": "top.v",
            "line": 9,
            "severity": "error",
            "message": "unknown module bar",
        },
    ]


def test_parse_yosys_stats_reads_design_block() -> None:
    payload = {
        "creator": "Yosys 0.33",
        "modules": {"\\counter": {"num_cells": 999, "num_cells_by_type": {}}},
        "design": {
            "num_cells": 10,
            "num_cells_by_type": {
                "$_ANDNOT_": 1,
                "$_DFF_P_": 4,
                "$_NAND_": 1,
                "$_NOT_": 1,
                "$_XNOR_": 1,
                "$_XOR_": 2,
            },
        },
    }
    stats = parse_yosys_stats(json.dumps(payload))
    assert stats["num_cells"] == 10
    assert stats["num_cells_by_type"]["$_DFF_P_"] == 4


@pytest.mark.parametrize("bad_json", ["not json", "{}", '{"design": {}}', '{"design": {"num_cells": 1, "num_cells_by_type": []}}'])
def test_parse_yosys_stats_rejects_invalid_payloads(bad_json: str) -> None:
    with pytest.raises(ValueError):
        parse_yosys_stats(bad_json)


def test_parse_yosys_errors() -> None:
    stderr = (
        "tests/fixtures/broken.v:3: ERROR: syntax error, unexpected TOK_ENDMODULE\n"
        "ERROR: Module `nonexistent' not found!\n"
    )
    errors = parse_yosys_errors(stderr)
    assert len(errors) == 2
    assert "TOK_ENDMODULE" in errors[0]
    assert "nonexistent" in errors[1]


def test_parse_vvp_errors_extracts_dollar_error_and_ignores_plain_text() -> None:
    from verilog_mcp.parsers import parse_vvp_errors

    stdout = (
        "out_msg\n"
        "FAIL: arbitrary printed text is ignored\n"
        "ERROR: /tmp/err_tb.v:4: bad value: 7\n"
        "       Time: 0  Scope: err_tb\n"
        "ERROR: /tmp/err_tb.v:5: second error\n"
        "       Time: 10  Scope: err_tb.dut\n"
        "after\n"
    )
    errors = parse_vvp_errors(stdout)
    assert errors == [
        {
            "file": "/tmp/err_tb.v",
            "line": 4,
            "message": "bad value: 7",
            "time": "0",
            "scope": "err_tb",
        },
        {
            "file": "/tmp/err_tb.v",
            "line": 5,
            "message": "second error",
            "time": "10",
            "scope": "err_tb.dut",
        },
    ]
