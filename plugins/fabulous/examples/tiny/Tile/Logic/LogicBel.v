(* FABulous, BelMap, lut0=0, lut1=1 *)
module LogicBel #(parameter integer NoConfigBits = 2) (
    input wire I,
    (* FABulous, EXTERNAL *) output wire Y,
    (* FABulous, GLOBAL *) input wire [NoConfigBits-1:0] ConfigBits
);
    assign Y = I ? ConfigBits[1] : ConfigBits[0];
endmodule
