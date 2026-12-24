module alu_tb;
    reg  [3:0] a;
    reg  [3:0] b;
    reg  [1:0] op;
    wire [3:0] y;
    wire zero;

    integer errors;

    alu dut (
        .a(a),
        .b(b),
        .op(op),
        .y(y),
        .zero(zero)
    );

    task check;
        input [3:0] ta;
        input [3:0] tb;
        input [1:0] top;
        input [3:0] expected_y;
        input       expected_zero;
        begin
            a = ta;
            b = tb;
            op = top;
            #1;
            if (y !== expected_y || zero !== expected_zero) begin
                $error("op=%b a=%0d b=%0d: got y=%0d zero=%b, expected y=%0d zero=%b",
                       top, ta, tb, y, zero, expected_y, expected_zero);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        errors = 0;

        // ADD
        check(4'd3,  4'd5,  2'b00, 4'd8,  1'b0);
        check(4'd15, 4'd1,  2'b00, 4'd0,  1'b1);

        // SUB
        check(4'd9,  4'd4,  2'b01, 4'd5,  1'b0);
        check(4'd6,  4'd6,  2'b01, 4'd0,  1'b1);

        // AND
        check(4'b1100, 4'b1010, 2'b10, 4'b1000, 1'b0);
        check(4'b1100, 4'b0011, 2'b10, 4'b0000, 1'b1);

        // OR
        check(4'b1100, 4'b1010, 2'b11, 4'b1110, 1'b0);
        check(4'b0000, 4'b0000, 2'b11, 4'b0000, 1'b1);

        if (errors == 0)
            $display("PASS: all 8 ALU checks passed");
        else
            $display("FAIL: %0d ALU checks failed", errors);

        $finish;
    end
endmodule
