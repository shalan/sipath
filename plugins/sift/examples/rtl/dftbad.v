// dftbad: a small design with one of each structure scan test cannot use as it is.
// sift_prep finds them and adds test-mode logic (test_mode = 1 during test):
//   soft_rst      an asynchronous reset made by logic          -> forced inactive
//   r2 (en)       an enable that synthesis makes a clock gate  -> test enable on scan_en
//   div           a divided clock for r3                       -> test clock mux
//   l             a latch                                      -> forced transparent
module dftbad (
  input clk,
  input rst_n,
  input [7:0] a,
  input en,
  input lat_en,
  output [7:0] y,
  output [7:0] z
);
  reg soft_rst;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) soft_rst <= 1'b0;
    else soft_rst <= a[0] & a[1] & a[2];
  wire rst_int_n = rst_n & ~soft_rst;

  reg [7:0] r1;
  always @(posedge clk or negedge rst_int_n)
    if (!rst_int_n) r1 <= 8'd0;
    else r1 <= r1 + a;

  reg [7:0] r2;
  always @(posedge clk)
    if (en) r2 <= r1 ^ a;

  reg div;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) div <= 1'b0;
    else div <= ~div;

  reg [7:0] r3;
  always @(posedge div)
    r3 <= r2 + 8'd1;

  // a latch, instantiated as a sky130 cell (written before sipath mapped inferred latches, shalan/sipath#194)
  wire [7:0] l;
  genvar i;
  generate
    for (i = 0; i < 8; i = i + 1) begin : lat
      sky130_fd_sc_hd__dlxtp_1 u (.D(r3[i]), .GATE(lat_en), .Q(l[i]));
    end
  endgenerate

  assign y = l ^ r1;
  assign z = r2;
endmodule
