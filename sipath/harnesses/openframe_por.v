// Digital power-on reset for OpenFrame functional replay only. No analog ramp timing.
`timescale 1ns/1ps
module simple_por(input vdd1v8, vdd3v3, vss1v8, vss3v3, output por_l, porb_h, porb_l);
    wire power_ok = vdd1v8 & vdd3v3 & ~vss1v8 & ~vss3v3;
    assign #(100, 1) porb_h = power_ok;
    assign #(100, 1) porb_l = power_ok;
    assign por_l = ~porb_l;
endmodule
