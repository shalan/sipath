// SPDX-License-Identifier: Apache-2.0
// Retain both module instances in the gate-level input.
module stage(input clk, input d, output q);
  wire n, r, s;
  sky130_fd_sc_hd__inv_2 g0 (.A(d), .Y(n));
  sky130_fd_sc_hd__inv_2 g1 (.A(n), .Y(r));
  sky130_fd_sc_hd__dfxtp_1 g2 (.CLK(clk), .D(r), .Q(s));
  sky130_fd_sc_hd__buf_2 g3 (.A(s), .X(q));
endmodule

module pair(input clk, input a, input b, output x, output y);
  stage u_left (.clk(clk), .d(a), .q(x));
  stage u_right (.clk(clk), .d(b), .q(y));
endmodule
