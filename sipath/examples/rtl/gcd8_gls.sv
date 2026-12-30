`timescale 1ns/1ps
module tb;
    reg clk = 0, rst_n = 0, start = 0;
    wire done;
    wire [7:0] result;
    integer seed;
    gcd8 dut(.clk(clk), .rst_n(rst_n), .start(start), .a(8'd84), .b(8'd36), .done(done), .result(result));
    always #5 clk = ~clk;
    initial begin
        if (!$value$plusargs("SIPATH_SEED=%d", seed)) $fatal(1, "missing seed");
        repeat (2 + seed % 3) @(negedge clk);
        rst_n = 1;
        @(negedge clk);
        start = 1;
        @(negedge clk);
        start = 0;
        repeat (32) begin
            @(negedge clk);
            if (done === 1'b1) begin
                if (result !== 8'd12) $fatal(1, "expected gcd(84, 36) = 12");
                $display("SIPATH_GLS_PASS");
                $finish;
            end
        end
        $fatal(1, "done deadline");
    end
endmodule
