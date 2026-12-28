// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
module pair_tb;
  logic a = 0, b = 0, clk = 0;
  wire x, y;
  pair dut (.*);
  always #5 clk = ~clk;
  initial begin
    $dumpfile("activity.vcd");
    $dumpvars(0, pair_tb);
    #17 a = 1;     // single transition in cycle 1, counting from the 5 ns edge
    #10 a = 0;
    #1 a = 1;
    #1 a = 0;      // repeated transitions in cycle 2
    #26 $finish;   // finish on the rising edge at 55 ns
  end
endmodule
