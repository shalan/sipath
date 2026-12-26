// Two 4 KiB hard banks. Register the common address and data before fanout.
// The read selector follows the enabled bank through the SRAM's synchronous read.
`default_nettype none
module sram2 (
    input wire clk, en, write,
    input wire [10:0] addr,
    input wire [31:0] wdata,
    output reg [31:0] rdata
);
    reg [31:0] data_q;
    reg [10:0] addr_q;
    reg en_q, write_q;
    reg read_bank;
    wire [31:0] dout [0:1];
    always @(posedge clk) begin
        data_q <= wdata;
        addr_q <= addr;
        en_q <= en;
        write_q <= write;
        if (en_q && !write_q)
            read_bank <= addr_q[10];
        rdata <= dout[read_bank];
    end

    genvar i;
    generate
        for (i = 0; i < 2; i = i+1) begin : bank
            CF_SRAM_1024x32 u_ram (
                .CLKin(clk), .EN(en_q && addr_q[10] == i), .R_WB(!write_q),
                .AD(addr_q[9:0]), .DI(data_q), .BEN(32'hffffffff), .DO(dout[i]),
                .WLBI(1'b0), .WLOFF(1'b0), .TM(1'b0), .SM(1'b0),
                .ScanInCC(1'b0), .ScanInDL(1'b0), .ScanInDR(1'b0),
                .vpwrpc(1'b0), .vpwrac(1'b0), .ScanOutCC()
            );
        end
    endgenerate
endmodule
`default_nettype wire
