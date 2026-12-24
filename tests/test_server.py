"""End-to-end tests for verilog_mcp.server tools (iverilog, vvp, Yosys)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from verilog_mcp.security import SecurityError
from verilog_mcp.server import (
    compile_verilog,
    run_simulation,
    synthesize_verilog,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_compile_valid_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(FIXTURES_DIR))
    result = compile_verilog(["counter.v"], "counter")
    assert result["success"] is True
    assert result["returncode"] == 0
    assert result["timed_out"] is False
    assert result["diagnostics"] == []
    assert result["stderr"] == ""


def test_compile_syntax_error_broken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(FIXTURES_DIR))
    result = compile_verilog(["broken.v"], "broken")
    assert result["success"] is False
    assert result["returncode"] != 0
    assert "broken.v:3: syntax error" in result["stderr"]
    assert len(result["diagnostics"]) == 1
    assert result["diagnostics"][0]["line"] == 3
    assert result["diagnostics"][0]["severity"] == "error"
    assert result["diagnostics"][0]["message"] == "syntax error"


def test_compile_missing_top_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(FIXTURES_DIR))
    result = compile_verilog(["counter.v"], "does_not_exist")
    assert result["success"] is False
    assert "does_not_exist" in result["stderr"]
    assert len(result["diagnostics"]) == 1


def test_compile_and_simulate_relative_include(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(tmp_path))
    sub = tmp_path / "rtl"
    sub.mkdir()
    (sub / "defs.vh").write_text("`define INC_VAL 42\n")
    (sub / "inc_mod.v").write_text(
        """
module inc_mod(output [7:0] y);
  `include "defs.vh"
  assign y = `INC_VAL;
endmodule
""".lstrip()
    )
    (sub / "inc_tb.v").write_text(
        """
module inc_tb;
  wire [7:0] y;
  inc_mod dut(.y(y));
  initial begin
    #1;
    $display("INC_Y=%0d", y);
  end
endmodule
""".lstrip()
    )

    compile_res = compile_verilog(["rtl/inc_mod.v"], "inc_mod")
    assert compile_res["success"] is True, compile_res["stderr"]

    sim_res = run_simulation(["rtl/inc_mod.v", "rtl/inc_tb.v"], "inc_tb", timeout_sec=5)
    assert sim_res["success"] is True, sim_res["stderr"]
    assert "INC_Y=42" in sim_res["stdout"]


def test_simulate_valid_testbench_runs_in_temp_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(tmp_path))
    counter = tmp_path / "counter.v"
    counter.write_text((FIXTURES_DIR / "counter.v").read_text())

    tb = tmp_path / "tb_counter.v"
    tb.write_text(
        """
module tb_counter;
  reg clk = 0;
  wire [3:0] q;
  integer fd;
  counter dut(.clk(clk), .q(q));
  initial begin
    #1 clk = 1; #1 clk = 0;
    #1 clk = 1; #1 clk = 0;
    $display("SIM_OK q=%0d", q);
    fd = $fopen("side_effect.txt", "w");
    $fwrite(fd, "written");
    $fclose(fd);
    $finish;
  end
endmodule
""".lstrip()
    )

    result = run_simulation(["counter.v", "tb_counter.v"], "tb_counter", timeout_sec=5)
    assert result["success"] is True
    assert result["stage"] == "simulate"
    assert result["timed_out"] is False
    assert "SIM_OK" in result["stdout"]
    # Ensure vvp ran in the temporary directory, not the workspace.
    assert not (tmp_path / "side_effect.txt").exists()


def test_simulate_hanging_testbench_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(tmp_path))
    tb = tmp_path / "hang_tb.v"
    tb.write_text(
        """
module hang_tb;
  reg clk = 0;
  initial begin
    $display("STARTING_HANG");
    forever #1 clk = ~clk;
  end
endmodule
""".lstrip()
    )

    result = run_simulation(["hang_tb.v"], "hang_tb", timeout_sec=0.5)
    assert result["success"] is False
    assert result["stage"] == "simulate"
    assert result["timed_out"] is True
    assert result["returncode"] is None
    assert result["duration_sec"] < 5.0


def test_simulate_dollar_stop_does_not_open_interactive_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(tmp_path))
    tb = tmp_path / "stop_tb.v"
    tb.write_text(
        """
module stop_tb;
  initial begin
    $display("BEFORE_STOP");
    $stop;
    $display("AFTER_STOP");
  end
endmodule
""".lstrip()
    )

    result = run_simulation(["stop_tb.v"], "stop_tb", timeout_sec=5)
    assert result["success"] is True
    assert result["timed_out"] is False
    assert "BEFORE_STOP" in result["stdout"]
    assert "$stop called" in result["stdout"]
    assert "** VVP Stop" not in result["stdout"]
    assert "AFTER_STOP" not in result["stdout"]


def test_simulate_surfaces_dollar_error_and_clarifies_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(tmp_path))
    tb = tmp_path / "err_tb.v"
    tb.write_text(
        """
module err_tb;
  initial begin
    $display("FAIL: plain text only");
    $error("assertion boom");
  end
endmodule
""".lstrip()
    )

    result = run_simulation(["err_tb.v"], "err_tb", timeout_sec=5)
    # success still means only that vvp exited 0 without timing out
    assert result["success"] is True
    assert result["returncode"] == 0
    assert "vvp exited 0" in result["success_meaning"]
    assert "assertion" in result["success_meaning"].lower()
    assert len(result["runtime_errors"]) == 1
    assert result["runtime_errors"][0]["line"] == 4
    assert result["runtime_errors"][0]["message"] == "assertion boom"
    assert result["runtime_errors"][0]["scope"] == "err_tb"
    assert "vvp exited 0" in (run_simulation.__doc__ or "")


def test_simulate_relative_readmemh_and_readmemb_with_data_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(tmp_path))
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    hex_file = data_dir / "init.hex"
    hex_file.write_text("AA\nBB\n")
    bin_file = data_dir / "bits.mem"
    bin_file.write_text("1010\n0101\n")

    tb = tmp_path / "mem_tb.v"
    tb.write_text(
        """
module mem_tb;
  reg [7:0] hmem [0:1];
  reg [3:0] bmem [0:1];
  integer fd;
  initial begin
    $readmemh("data/init.hex", hmem);
    $readmemb("data/bits.mem", bmem);
    $display("HEX=%02X_%02X BIN=%b_%b", hmem[0], hmem[1], bmem[0], bmem[1]);
    fd = $fopen("data/init.hex", "w");
    $fwrite(fd, "OVERWRITTEN\\n");
    $fclose(fd);
  end
endmodule
""".lstrip()
    )

    result = run_simulation(
        ["mem_tb.v"],
        "mem_tb",
        timeout_sec=5,
        data_files=["data/init.hex", "data/bits.mem"],
    )
    assert result["success"] is True, result["stderr"]
    assert "HEX=aa_bb BIN=1010_0101" in result["stdout"]
    # Copying into the temp dir keeps the workspace file safe from writes.
    assert hex_file.read_text() == "AA\nBB\n"


def test_simulate_data_files_blocks_traversal_symlink_and_bad_ext(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    tb = ws / "tb.v"
    tb.write_text("module tb; endmodule\n")
    outside = tmp_path / "outside.hex"
    outside.write_text("FF\n")
    (ws / "escape.hex").symlink_to(outside)
    (ws / "bad.py").write_text("x = 1\n")

    monkeypatch.setenv("VERILOG_WORKSPACE", str(ws))

    with pytest.raises(SecurityError, match="outside the workspace"):
        run_simulation(["tb.v"], "tb", data_files=["../outside.hex"])
    with pytest.raises(SecurityError, match="outside the workspace"):
        run_simulation(["tb.v"], "tb", data_files=["escape.hex"])
    with pytest.raises(SecurityError, match="Unsupported file extension"):
        run_simulation(["tb.v"], "tb", data_files=["bad.py"])


def test_synthesize_counter_cell_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(FIXTURES_DIR))
    result = synthesize_verilog(["counter.v"], "counter")
    assert result["success"] is True
    assert result["num_cells"] == 10
    assert result["num_cells_by_type"]["$_DFF_P_"] == 4
    assert result["errors"] == []


def test_synthesize_syntax_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(FIXTURES_DIR))
    result = synthesize_verilog(["broken.v"], "broken")
    assert result["success"] is False
    assert result["num_cells"] is None
    assert result["num_cells_by_type"] is None
    assert len(result["errors"]) >= 1
    assert "syntax error" in result["stderr"]


def test_synthesize_filename_cannot_inject_yosys_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERILOG_WORKSPACE", str(tmp_path))
    evil_name = 'a; touch injected_file "x".v'
    (tmp_path / evil_name).write_text((FIXTURES_DIR / "counter.v").read_text())

    result = synthesize_verilog([evil_name], "counter")
    assert result["success"] is True
    assert result["num_cells"] == 10
    assert not (tmp_path / "injected_file").exists()


def test_tools_block_path_traversal_and_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.v"
    outside.write_text((FIXTURES_DIR / "counter.v").read_text())
    (ws / "escape.v").symlink_to(outside)

    monkeypatch.setenv("VERILOG_WORKSPACE", str(ws))

    for tool_fn in (compile_verilog, run_simulation, synthesize_verilog):
        with pytest.raises(SecurityError, match="outside the workspace"):
            tool_fn(["../outside.v"], "counter")
        with pytest.raises(SecurityError, match="outside the workspace"):
            tool_fn(["escape.v"], "counter")
        with pytest.raises(SecurityError):
            tool_fn(["escape.v"], "counter; echo injected")


def test_mcp_stdio_protocol_roundtrip() -> None:
    """Verify the FastMCP server speaks clean stdio JSON-RPC and exposes all 3 tools."""
    import anyio

    async def _run() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "verilog_mcp.server"],
            env={"VERILOG_WORKSPACE": str(FIXTURES_DIR)},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                names = {tool.name for tool in tools_resp.tools}
                assert names == {
                    "compile_verilog",
                    "run_simulation",
                    "synthesize_verilog",
                }

                synth_resp = await session.call_tool(
                    "synthesize_verilog",
                    {"files": ["counter.v"], "top_module": "counter"},
                )
                assert synth_resp.isError is False
                payload = json.loads(synth_resp.content[0].text)
                assert payload["success"] is True
                assert payload["num_cells"] == 10
                assert payload["num_cells_by_type"]["$_DFF_P_"] == 4

                compile_resp = await session.call_tool(
                    "compile_verilog",
                    {"files": ["broken.v"], "top_module": "broken"},
                )
                assert compile_resp.isError is False
                broken_payload = json.loads(compile_resp.content[0].text)
                assert broken_payload["success"] is False
                assert "broken.v:3: syntax error" in broken_payload["stderr"]

    anyio.run(_run)
