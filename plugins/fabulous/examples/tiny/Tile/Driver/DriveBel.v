(* FABulous, BelMap, invert=0 *)
module DriveBel #(parameter integer NoConfigBits = 1) (
    (* FABulous, EXTERNAL *) input wire A,
    output wire O,
    (* FABulous, GLOBAL *) input wire [NoConfigBits-1:0] ConfigBits
);
    assign O = A ^ ConfigBits[0];
endmodule
