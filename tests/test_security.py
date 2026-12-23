"""Tests for verilog_mcp.security."""

from __future__ import annotations

from pathlib import Path

import pytest

from verilog_mcp.security import (
    SecurityError,
    get_workspace,
    validate_file,
    validate_files,
    validate_top_module,
)


def test_get_workspace_uses_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(tmp_path))
    assert get_workspace() == tmp_path.resolve()


def test_get_workspace_defaults_to_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VERILOG_WORKSPACE", raising=False)
    monkeypatch.chdir(tmp_path)
    assert get_workspace() == tmp_path.resolve()


def test_get_workspace_rejects_missing_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(tmp_path / "missing"))
    with pytest.raises(SecurityError, match="does not exist"):
        get_workspace()


def test_get_workspace_rejects_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "not_a_dir.v"
    f.write_text("module x; endmodule\n")
    monkeypatch.setenv("VERILOG_WORKSPACE", str(f))
    with pytest.raises(SecurityError, match="not a directory"):
        get_workspace()


def test_validate_files_accepts_valid_v_and_sv(tmp_path: Path) -> None:
    v_file = tmp_path / "counter.v"
    v_file.write_text("module counter; endmodule\n")
    sub = tmp_path / "sub"
    sub.mkdir()
    sv_file = sub / "alu.sv"
    sv_file.write_text("module alu; endmodule\n")

    result = validate_files(["counter.v", "sub/alu.sv", str(v_file)], workspace=tmp_path)
    assert result == [v_file.resolve(), sv_file.resolve(), v_file.resolve()]


def test_validate_files_rejects_empty_list(tmp_path: Path) -> None:
    with pytest.raises(SecurityError, match="At least one"):
        validate_files([], workspace=tmp_path)


def test_validate_file_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SecurityError, match="does not exist"):
        validate_file("nope.v", workspace=tmp_path)


def test_validate_file_rejects_directory_named_dot_v(tmp_path: Path) -> None:
    d = tmp_path / "dir.v"
    d.mkdir()
    with pytest.raises(SecurityError, match="not a regular file"):
        validate_file("dir.v", workspace=tmp_path)


def test_validate_file_rejects_wrong_extension(tmp_path: Path) -> None:
    txt = tmp_path / "notes.txt"
    txt.write_text("hi\n")
    with pytest.raises(SecurityError, match="Unsupported file extension"):
        validate_file("notes.txt", workspace=tmp_path)


@pytest.mark.parametrize("bad_path", ["", "   ", "a\x00.v", "a\nb.v", "a\rb.v"])
def test_validate_file_rejects_empty_or_control_chars(tmp_path: Path, bad_path: str) -> None:
    with pytest.raises(SecurityError):
        validate_file(bad_path, workspace=tmp_path)


def test_validate_file_blocks_path_traversal(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.v"
    outside.write_text("module outside; endmodule\n")

    for attempt in ("../outside.v", "sub/../../outside.v", str(outside)):
        with pytest.raises(SecurityError, match="outside the workspace"):
            validate_file(attempt, workspace=ws)


def test_validate_file_blocks_symlink_escape(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.v"
    outside.write_text("module outside; endmodule\n")

    link = ws / "escape.v"
    link.symlink_to(outside)

    with pytest.raises(SecurityError, match="outside the workspace"):
        validate_file("escape.v", workspace=ws)


def test_validate_file_blocks_dangling_symlink_escape(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    link = ws / "dangling.v"
    link.symlink_to(tmp_path / "does_not_exist.v")

    with pytest.raises(SecurityError, match="outside the workspace"):
        validate_file("dangling.v", workspace=ws)


def test_validate_file_blocks_symlink_to_disallowed_extension(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("secret\n")
    link = tmp_path / "disguised.v"
    link.symlink_to(secret)

    with pytest.raises(SecurityError, match="Unsupported file extension"):
        validate_file("disguised.v", workspace=tmp_path)


@pytest.mark.parametrize("name", ["counter", "_top", "tb_counter_1", "ALU32"])
def test_validate_top_module_accepts_plain_identifiers(name: str) -> None:
    assert validate_top_module(name) == name


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "123abc",
        "top module",
        "top;rm -rf /",
        "top\n",
        "top\nstat",
        'top"quote',
        "top'quote",
        "top$1",
        "top-module",
        "../counter",
        "módulo",
    ],
)
def test_validate_top_module_rejects_invalid_identifiers(bad_name: str) -> None:
    with pytest.raises(SecurityError):
        validate_top_module(bad_name)
