// An always-on timer wakes a small accumulator on the core rail (two power domains, docs/power-domains.md).
module aon_timer (input clk, input rst_n, input load, input [7:0] period, output reg wake, output [7:0] now);
  reg [7:0] count;
  assign now = count;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      count <= 8'd0;
      wake <= 1'b0;
    end else if (load) begin
      count <= period;
      wake <= 1'b0;
    end else begin
      wake <= (count == 8'd1);
      if (count != 8'd0) count <= count - 8'd1;
    end
endmodule

module accumulator (input clk, input rst_n, input wake, input [7:0] a, input [7:0] b, output reg [15:0] sum);
  always @(posedge clk or negedge rst_n)
    if (!rst_n) sum <= 16'd0;
    else if (wake) sum <= sum + (a ^ b);
endmodule

module two_rail (input clk, input rst_n, input load, input [7:0] period, input [7:0] a, input [7:0] b,
                 output [15:0] sum, output [7:0] now);
  wire wake;
  aon_timer u_aon (.clk(clk), .rst_n(rst_n), .load(load), .period(period), .wake(wake), .now(now));
  accumulator u_core (.clk(clk), .rst_n(rst_n), .wake(wake), .a(a), .b(b), .sum(sum));
endmodule
