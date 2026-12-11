// mixclk: two clocks and both edges, for SiFT's clock-domain handling.
//   ca_*: clk_a rising   cn_*: clk_a falling   cb_*: clk_b rising
// Data crosses between all three, so a chain that mixes them needs care
// (falling-edge flops ahead of rising-edge ones, lockup latches between clocks)
// and capture sees paths from one domain into another.
module mixclk (
    input  wire       clk_a,
    input  wire       clk_b,
    input  wire       rst_n,
    input  wire [7:0] din,
    output wire [7:0] dout
);
    reg [7:0] ca_acc, cn_mix, cb_out;
    always @(posedge clk_a or negedge rst_n)
        if (!rst_n) ca_acc <= 8'd0;
        else        ca_acc <= ca_acc + din;
    always @(negedge clk_a or negedge rst_n)
        if (!rst_n) cn_mix <= 8'd0;
        else        cn_mix <= {ca_acc[3:0], ca_acc[7:4]} ^ cb_out;
    always @(posedge clk_b or negedge rst_n)
        if (!rst_n) cb_out <= 8'd0;
        else        cb_out <= cn_mix + {cb_out[6:0], cb_out[7]};
    assign dout = cb_out ^ ca_acc;
endmodule
