// vectors.hex contains the independently compiled C results, indexed by {crc, data}.
module crc8_tb;
    reg clk = 0;
    always #5 clk = ~clk;
    reg reset = 1, start = 0;
    reg [7:0] crc, data;
    wire done;
    wire [7:0] result;
    reg [7:0] expected [0:65535];
    integer i, cycles;

    crc8_byte dut (.clk(clk), .reset(reset), .start_port(start),
                   .crc(crc), .data(data), .done_port(done), .return_port(result));

    initial begin
        $readmemh("vectors.hex", expected);
        repeat (3) @(negedge clk);
        reset = 0;
        for (i = 0; i < 65536; i = i + 1) begin
            @(negedge clk);
            {crc, data} = i;
            start = 1;
            @(negedge clk);
            start = 0;
            cycles = 1;
            while (done !== 1 && cycles < 32) begin
                @(negedge clk);
                cycles = cycles + 1;
            end
            if (done !== 1 || result !== expected[i])
                $fatal(1, "crc=%h data=%h got=%h expected=%h done=%b", crc, data, result, expected[i], done);
        end
        $display("65536 C/RTL transactions matched");
        $finish;
    end
endmodule
