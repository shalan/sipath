// Binary configuration storage for the FABulous flip-flop chain.
module config_dff(input wire D, input wire CLK, output reg Q, output wire QN);
    always @(posedge CLK) Q <= D;
    assign QN = ~Q;
endmodule
