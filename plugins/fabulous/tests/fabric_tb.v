// The last shifted bit is nearest CONFin. The two LUT bits shift MSB first within each tile.
module fabric_tb;
    reg clk = 0, serial_in = 0;
    reg [1:0] a;
    wire [1:0] y;
    wire serial_out;
    integer pattern, bit_index, data, previous_pattern;
    reg expected0, expected1;
    tiny_fabric dut (.CONF_CLK(clk), .CONFin(serial_in), .CONFout(serial_out),
                     .Tile_X0Y0_B_A(a[0]), .Tile_X0Y1_B_A(a[1]),
                     .Tile_X1Y0_B_Y(y[0]), .Tile_X1Y1_B_Y(y[1]));

    initial begin
        for (pattern = 0; pattern < 64; pattern = pattern + 1) begin
            for (bit_index = 5; bit_index >= 0; bit_index = bit_index - 1) begin
                serial_in = pattern[bit_index];
                #2;
                if (pattern > 0 && serial_out !== previous_pattern[bit_index])
                    $fatal(1, "scan-out mismatch at configuration %d bit %d", pattern, bit_index);
                clk = 1;
                #2;
                clk = 0;
            end
            for (data = 0; data < 4; data = data + 1) begin
                a = data;
                #1;
                expected0 = (a[0] ^ pattern[0]) ? pattern[1] : pattern[2];
                expected1 = (a[1] ^ pattern[3]) ? pattern[4] : pattern[5];
                if (y !== {expected1, expected0})
                    $fatal(1, "configuration=%b inputs=%b outputs=%b expected=%b%b",
                           pattern[5:0], a, y, expected1, expected0);
            end
            previous_pattern = pattern;
        end
        $display("64 configurations x 4 input combinations matched");
        $finish;
    end
endmodule
