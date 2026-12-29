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
    // The first rising edge is at 5 ns. Drive a burst during cycles 3..9.
    #30 start = 1;
    repeat (7) begin
      a = ~a;
      b = a ^ 8'h55;
      #10;
    end
    start = 0;
    #54 $finish;  // finish on the rising edge at 165 ns
  end
endmodule
