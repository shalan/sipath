// Test-only synchronous memory for checking the sram2 wrapper's bank selection.
// This model covers normal reads and full-word writes only.
module CF_SRAM_1024x32 (
    input wire CLKin, EN, R_WB,
    input wire [9:0] AD,
    input wire [31:0] DI, BEN,
    output reg [31:0] DO,
    input wire WLBI, WLOFF, TM, SM, ScanInCC, ScanInDL, ScanInDR, vpwrpc, vpwrac,
    output wire ScanOutCC
);
    reg [31:0] words [0:1023];
    assign ScanOutCC = 0;
    always @(posedge CLKin) begin
        if (EN) begin
            if (R_WB)
                DO <= words[AD];
            else if (BEN === 32'hffffffff)
                words[AD] <= DI;
            else
                $fatal(1, "Bad write mask");
        end
    end
endmodule

module tb;
    reg clk = 0, en = 0, write = 0;
    reg [10:0] addr = 0;
    reg [31:0] wdata = 0;
    wire [31:0] rdata;
    sram2 dut (.clk(clk), .en(en), .write(write), .addr(addr), .wdata(wdata), .rdata(rdata));
    always #5 clk = ~clk;

    task tick(input enable, input wr, input [10:0] word, input [31:0] data);
        begin
            @(negedge clk);
            en = enable;
            write = wr;
            addr = word;
            wdata = data;
            @(posedge clk);
            #1;
        end
    endtask

    initial begin
        // Different data at the same low address in each bank.
        tick(1, 1,    0, 32'hdeadbeef);
        tick(1, 1, 1024, 32'h12345678);
        tick(1, 1, 1023, 32'hfedcba98);
        tick(1, 1, 2047, 32'h87654321);
        tick(0, 1, 1024, 32'hffffffff);
        // Input register, synchronous memory, output register.
        tick(1, 0, 1023, 0);
        tick(1, 0, 1024, 0);
        tick(1, 0,    0, 0);
        if (rdata !== 32'hfedcba98) $fatal(1, "Word 1023");
        tick(1, 0, 2047, 0);
        if (rdata !== 32'h12345678) $fatal(1, "Word 1024");
        tick(0, 0,    0, 0);
        if (rdata !== 32'hdeadbeef) $fatal(1, "Word 0");
        tick(0, 0,    0, 0);
        if (rdata !== 32'h87654321) $fatal(1, "Word 2047");
        $display("PASS");
        $finish;
    end
endmodule
