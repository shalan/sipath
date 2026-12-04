// clkmix: a small public netlist with the clocking structures of a frequency
// multiplier (issues #36-#39), hand-instantiated sky130_fd_sc_hd cells:
//   * a ring oscillator: a 7-inverter delay line closed through a 2:1 mux
//     (A0 = the line's output, A1 = clk), the clock "ring" defined on the mux
//     output; u_sel, clocked by the ring, drives the mux select (a second
//     loop through its clock-to-Q arc). Both loops are intended;
//   * an integrated clock gate (dlclkp_1) on the ring clock, enabled from the
//     ring domain, clocking a 4-bit counter;
//   * an AND clock gate (and2_2) on the port clock clk, its enable held by a
//     latch transparent while clk is low (dlxtn_1), as an AND gate needs; clk
//     also clocks 16 flops directly, the gated clock 8 more.
module clkmix (clk, clk_en, rst_n, ring_en, en, d, q, gq, cq);
  input clk, clk_en, rst_n, ring_en, en;
  input [3:0] d;
  output [3:0] q, gq, cq;

  wire ring_clk, ring_fb, sel_q, en_q, gclk, clk_g, clk_en_l;
  wire dl1, dl2, dl3, dl4, dl5, dl6;
  wire [3:0] r1, r2, r3, r4, g1, cnt, nxt;
  wire c01, c012;

  // ring oscillator: delay line (u_dl_*) closed through the mux
  sky130_fd_sc_hd__mux2_1 u_ring_mux (.A0(ring_fb), .A1(clk), .S(sel_q), .X(ring_clk));
  sky130_fd_sc_hd__inv_2 u_dl_0 (.A(ring_clk), .Y(dl1));
  sky130_fd_sc_hd__inv_2 u_dl_1 (.A(dl1), .Y(dl2));
  sky130_fd_sc_hd__inv_2 u_dl_2 (.A(dl2), .Y(dl3));
  sky130_fd_sc_hd__inv_2 u_dl_3 (.A(dl3), .Y(dl4));
  sky130_fd_sc_hd__inv_2 u_dl_4 (.A(dl4), .Y(dl5));
  sky130_fd_sc_hd__inv_2 u_dl_5 (.A(dl5), .Y(dl6));
  sky130_fd_sc_hd__inv_2 u_dl_6 (.A(dl6), .Y(ring_fb));
  sky130_fd_sc_hd__dfrtp_1 u_sel (.CLK(ring_clk), .D(ring_en), .RESET_B(rst_n), .Q(sel_q));

  // integrated clock gate on the ring clock, and the counter it clocks
  sky130_fd_sc_hd__dfxtp_1 u_en (.CLK(ring_clk), .D(en), .Q(en_q));
  sky130_fd_sc_hd__dlclkp_1 u_icg (.CLK(ring_clk), .GATE(en_q), .GCLK(gclk));
  sky130_fd_sc_hd__inv_2 u_n0 (.A(cnt[0]), .Y(nxt[0]));
  sky130_fd_sc_hd__xor2_1 u_n1 (.A(cnt[1]), .B(cnt[0]), .X(nxt[1]));
  sky130_fd_sc_hd__and2_1 u_c01 (.A(cnt[1]), .B(cnt[0]), .X(c01));
  sky130_fd_sc_hd__xor2_1 u_n2 (.A(cnt[2]), .B(c01), .X(nxt[2]));
  sky130_fd_sc_hd__and2_1 u_c012 (.A(cnt[2]), .B(c01), .X(c012));
  sky130_fd_sc_hd__xor2_1 u_n3 (.A(cnt[3]), .B(c012), .X(nxt[3]));
  sky130_fd_sc_hd__dfxtp_1 u_cnt_0 (.CLK(gclk), .D(nxt[0]), .Q(cnt[0]));
  sky130_fd_sc_hd__dfxtp_1 u_cnt_1 (.CLK(gclk), .D(nxt[1]), .Q(cnt[1]));
  sky130_fd_sc_hd__dfxtp_1 u_cnt_2 (.CLK(gclk), .D(nxt[2]), .Q(cnt[2]));
  sky130_fd_sc_hd__dfxtp_1 u_cnt_3 (.CLK(gclk), .D(nxt[3]), .Q(cnt[3]));
  sky130_fd_sc_hd__buf_2 u_cq_0 (.A(cnt[0]), .X(cq[0]));
  sky130_fd_sc_hd__buf_2 u_cq_1 (.A(cnt[1]), .X(cq[1]));
  sky130_fd_sc_hd__buf_2 u_cq_2 (.A(cnt[2]), .X(cq[2]));
  sky130_fd_sc_hd__buf_2 u_cq_3 (.A(cnt[3]), .X(cq[3]));

  // port clock: 16 flops directly, and an AND clock gate clocking 8 more
  sky130_fd_sc_hd__dlxtn_1 u_cglat (.D(clk_en), .GATE_N(clk), .Q(clk_en_l));
  sky130_fd_sc_hd__and2_2 u_cgand (.A(clk), .B(clk_en_l), .X(clk_g));
  sky130_fd_sc_hd__dfxtp_1 u_r1_0 (.CLK(clk), .D(d[0]), .Q(r1[0]));
  sky130_fd_sc_hd__dfxtp_1 u_r1_1 (.CLK(clk), .D(d[1]), .Q(r1[1]));
  sky130_fd_sc_hd__dfxtp_1 u_r1_2 (.CLK(clk), .D(d[2]), .Q(r1[2]));
  sky130_fd_sc_hd__dfxtp_1 u_r1_3 (.CLK(clk), .D(d[3]), .Q(r1[3]));
  sky130_fd_sc_hd__dfxtp_1 u_r2_0 (.CLK(clk), .D(r1[0]), .Q(r2[0]));
  sky130_fd_sc_hd__dfxtp_1 u_r2_1 (.CLK(clk), .D(r1[1]), .Q(r2[1]));
  sky130_fd_sc_hd__dfxtp_1 u_r2_2 (.CLK(clk), .D(r1[2]), .Q(r2[2]));
  sky130_fd_sc_hd__dfxtp_1 u_r2_3 (.CLK(clk), .D(r1[3]), .Q(r2[3]));
  sky130_fd_sc_hd__dfxtp_1 u_r3_0 (.CLK(clk), .D(r2[0]), .Q(r3[0]));
  sky130_fd_sc_hd__dfxtp_1 u_r3_1 (.CLK(clk), .D(r2[1]), .Q(r3[1]));
  sky130_fd_sc_hd__dfxtp_1 u_r3_2 (.CLK(clk), .D(r2[2]), .Q(r3[2]));
  sky130_fd_sc_hd__dfxtp_1 u_r3_3 (.CLK(clk), .D(r2[3]), .Q(r3[3]));
  sky130_fd_sc_hd__dfxtp_1 u_r4_0 (.CLK(clk), .D(r3[0]), .Q(r4[0]));
  sky130_fd_sc_hd__dfxtp_1 u_r4_1 (.CLK(clk), .D(r3[1]), .Q(r4[1]));
  sky130_fd_sc_hd__dfxtp_1 u_r4_2 (.CLK(clk), .D(r3[2]), .Q(r4[2]));
  sky130_fd_sc_hd__dfxtp_1 u_r4_3 (.CLK(clk), .D(r3[3]), .Q(r4[3]));
  sky130_fd_sc_hd__buf_2 u_q_0 (.A(r4[0]), .X(q[0]));
  sky130_fd_sc_hd__buf_2 u_q_1 (.A(r4[1]), .X(q[1]));
  sky130_fd_sc_hd__buf_2 u_q_2 (.A(r4[2]), .X(q[2]));
  sky130_fd_sc_hd__buf_2 u_q_3 (.A(r4[3]), .X(q[3]));
  sky130_fd_sc_hd__dfxtp_1 u_g1_0 (.CLK(clk_g), .D(r4[0]), .Q(g1[0]));
  sky130_fd_sc_hd__dfxtp_1 u_g1_1 (.CLK(clk_g), .D(r4[1]), .Q(g1[1]));
  sky130_fd_sc_hd__dfxtp_1 u_g1_2 (.CLK(clk_g), .D(r4[2]), .Q(g1[2]));
  sky130_fd_sc_hd__dfxtp_1 u_g1_3 (.CLK(clk_g), .D(r4[3]), .Q(g1[3]));
  sky130_fd_sc_hd__dfxtp_1 u_g2_0 (.CLK(clk_g), .D(g1[0]), .Q(gq[0]));
  sky130_fd_sc_hd__dfxtp_1 u_g2_1 (.CLK(clk_g), .D(g1[1]), .Q(gq[1]));
  sky130_fd_sc_hd__dfxtp_1 u_g2_2 (.CLK(clk_g), .D(g1[2]), .Q(gq[2]));
  sky130_fd_sc_hd__dfxtp_1 u_g2_3 (.CLK(clk_g), .D(g1[3]), .Q(gq[3]));
endmodule
