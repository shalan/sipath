// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
module gcd8_power_tb;
  logic clk = 0, rst_n = 0, start = 0;
  logic [7:0] a = 0, b = 0;
  wire [7:0] result;
  wire done;
  gcd8 dut (.*);
  always #5 clk = ~clk;
  initial begin
    $dumpfile("activity.vcd");
    $dumpvars(0, gcd8_power_tb);
    #11 rst_n = 1;
    // Idle on either side of a burst of alternating operands in cycles 4..10.
    #30 start = 1;
    repeat (7) begin
      a = ~a;
      b = a ^ 8'h55;
      #10;
    end
    start = 0;
    #49 $finish;
  end
endmodule
