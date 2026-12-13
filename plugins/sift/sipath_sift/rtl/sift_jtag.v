// SiFT's IEEE 1149.1 test access port and boundary-scan cells.
// Written for SiFT from the standard (Apache-2.0, as sipath); no third-party code.
//
// Instructions (IR_LEN 4): EXTEST 0000, SAMPLE/PRELOAD 0001, IDCODE 0010, INTEST 0011,
// SCAN 0100 (with HAS_SCAN), SCAN_AS 0101 (with HAS_AT_SPEED), BYPASS 1111 (and every code
// not listed). IDCODE is selected in Test-Logic-Reset.
//
// SCAN: the data register is the boundary register followed by the scan chains (bsr_tdo
// -> chain 0 -> ... -> scan_tdo). The core's clocks are TCK, enabled only for the rising
// edges that end Capture-DR (capture, scan enable 0) and Shift-DR (shift, scan enable 1);
// enable and scan enable change on TCK falling. Input cells drive the core from their
// shift stage and do not capture; output cells capture the core's outputs.
// Every flip-flop is reset by trst_n: held low during scan test, the TAP stays in
// Test-Logic-Reset and every boundary cell passes its pin straight through.
//
// SCAN_AS: SCAN with at_speed on, for an on-chip clock control at each clock: scan_clk is its
// slow clock, scan_sel its test mode. Scan enable falls in Exit1-DR and rises again in the next
// Shift-DR, at least five TCK periods later (more with Run-Test/Idle cycles between); in that
// time the clock control gives two pulses of the functional clock (launch and capture). The
// TCK edge ending Capture-DR does not reach the core: the clock control has the functional
// clock selected then.

module sift_tap #(
    parameter [31:0] IDCODE = 32'h00000001,
    parameter HAS_SCAN = 0,
    parameter HAS_AT_SPEED = 0
) (
    input  wire tck,
    input  wire tms,
    input  wire tdi,
    input  wire trst_n,
    output reg  tdo,
    output reg  tdo_en,
    // boundary register control
    output wire bsr_shift,     // Shift-DR with the boundary register selected
    output wire bsr_capture,   // Capture-DR with the boundary register selected
    output wire bsr_update,    // Update-DR with the boundary register selected (cells update on tck falling)
    output wire mode_out,      // EXTEST: output cells drive the pins from their update stage
    output wire mode_in,       // INTEST: input cells drive the core from their update stage
    output wire bsr_capture_in, // capture for input cells (not under SCAN)
    input  wire bsr_tdo,       // last cell of the boundary register
    // scan chains through JTAG (HAS_SCAN)
    output wire scan_sel,      // SCAN is the instruction: the core's clocks, scan enable and resets follow the TAP
    output reg  scan_se,       // the core's scan enable under SCAN
    output wire scan_clk,      // TCK, gated: the core's clock under SCAN
    output wire scan_as,       // SCAN_AS is the instruction: the clock controls give the capture at speed
    input  wire scan_tdo       // last chain's scan-out
);
    localparam [3:0] EXIT2_DR = 4'h0, EXIT1_DR = 4'h1, SHIFT_DR = 4'h2, PAUSE_DR = 4'h3,
                     SELECT_IR = 4'h4, UPDATE_DR = 4'h5, CAPTURE_DR = 4'h6, SELECT_DR = 4'h7,
                     EXIT2_IR = 4'h8, EXIT1_IR = 4'h9, SHIFT_IR = 4'hA, PAUSE_IR = 4'hB,
                     IDLE = 4'hC, UPDATE_IR = 4'hD, CAPTURE_IR = 4'hE, RESET = 4'hF;
    localparam [3:0] I_EXTEST = 4'b0000, I_SAMPLE = 4'b0001, I_IDCODE = 4'b0010, I_INTEST = 4'b0011,
                     I_SCAN = 4'b0100, I_SCAN_AS = 4'b0101, I_BYPASS = 4'b1111;

    reg [3:0] state, next;
    always @(*) begin
        case (state)
            RESET:      next = tms ? RESET : IDLE;
            IDLE:       next = tms ? SELECT_DR : IDLE;
            SELECT_DR:  next = tms ? SELECT_IR : CAPTURE_DR;
            CAPTURE_DR: next = tms ? EXIT1_DR : SHIFT_DR;
            SHIFT_DR:   next = tms ? EXIT1_DR : SHIFT_DR;
            EXIT1_DR:   next = tms ? UPDATE_DR : PAUSE_DR;
            PAUSE_DR:   next = tms ? EXIT2_DR : PAUSE_DR;
            EXIT2_DR:   next = tms ? UPDATE_DR : SHIFT_DR;
            UPDATE_DR:  next = tms ? SELECT_DR : IDLE;
            SELECT_IR:  next = tms ? RESET : CAPTURE_IR;
            CAPTURE_IR: next = tms ? EXIT1_IR : SHIFT_IR;
            SHIFT_IR:   next = tms ? EXIT1_IR : SHIFT_IR;
            EXIT1_IR:   next = tms ? UPDATE_IR : PAUSE_IR;
            PAUSE_IR:   next = tms ? EXIT2_IR : PAUSE_IR;
            EXIT2_IR:   next = tms ? UPDATE_IR : SHIFT_IR;
            default:    next = tms ? SELECT_DR : IDLE;   // UPDATE_IR
        endcase
    end
    always @(posedge tck or negedge trst_n)
        if (!trst_n) state <= RESET;
        else         state <= next;

    // instruction register: shifted on tck rising, updated on tck falling
    reg [3:0] ir_sh, ir;
    always @(posedge tck or negedge trst_n)
        if (!trst_n)                 ir_sh <= 4'b0001;
        else if (state == CAPTURE_IR) ir_sh <= 4'b0001;          // 01 in the two bits next to TDO
        else if (state == SHIFT_IR)   ir_sh <= {tdi, ir_sh[3:1]};
    always @(negedge tck or negedge trst_n)
        if (!trst_n)                 ir <= I_IDCODE;
        else if (state == RESET)      ir <= I_IDCODE;
        else if (state == UPDATE_IR)  ir <= ir_sh;

    assign scan_as  = HAS_SCAN && HAS_AT_SPEED && (ir == I_SCAN_AS);
    assign scan_sel = (HAS_SCAN && (ir == I_SCAN)) || scan_as;
    wire sel_bsr = (ir == I_EXTEST) | (ir == I_SAMPLE) | (ir == I_INTEST) | scan_sel;
    wire sel_id  = (ir == I_IDCODE);

    // data registers: BYPASS and IDCODE here, the boundary register outside
    reg bypass;
    reg [31:0] id;
    always @(posedge tck or negedge trst_n)
        if (!trst_n) begin
            bypass <= 1'b0;
            id <= 32'd0;
        end else begin
            if (state == CAPTURE_DR)    bypass <= 1'b0;
            else if (state == SHIFT_DR) bypass <= tdi;
            if (state == CAPTURE_DR)    id <= IDCODE;
            else if (state == SHIFT_DR) id <= {tdi, id[31:1]};
        end

    assign bsr_shift   = sel_bsr & (state == SHIFT_DR);
    assign bsr_capture = sel_bsr & (state == CAPTURE_DR);
    assign bsr_update  = sel_bsr & (state == UPDATE_DR);
    assign mode_out    = (ir == I_EXTEST);
    assign mode_in     = (ir == I_INTEST);
    assign bsr_capture_in = bsr_capture & ~scan_sel;

    // SCAN: the core's clock enable and scan enable for the next TCK rising edge
    reg scan_en_clk;
    always @(negedge tck or negedge trst_n)
        if (!trst_n) begin
            scan_en_clk <= 1'b0;
            scan_se <= 1'b0;
        end else begin
            scan_en_clk <= scan_sel & ((state == SHIFT_DR) | (state == CAPTURE_DR));
            scan_se <= scan_sel & (state == SHIFT_DR);
        end
    assign scan_clk = tck & scan_en_clk;

    // TDO changes on tck falling
    always @(negedge tck or negedge trst_n)
        if (!trst_n) begin
            tdo <= 1'b0;
            tdo_en <= 1'b0;
        end else begin
            tdo_en <= (state == SHIFT_IR) | (state == SHIFT_DR);
            if (state == SHIFT_IR)  tdo <= ir_sh[0];
            else if (scan_sel)      tdo <= scan_tdo;
            else if (sel_bsr)       tdo <= bsr_tdo;
            else if (sel_id)        tdo <= id[0];
            else                    tdo <= bypass;
        end
endmodule

// One boundary cell (BC_1): a shift/capture stage on tck rising, an update stage on tck falling.
// pi: the value it observes (an input pin, or the core's output); po: what it drives
// (the core's input, or the output pin): pi, or the update stage when mode is on, or the
// shift stage when scan is on (input cells under SCAN).
module sift_bsr_cell (
    input  wire tck,
    input  wire trst_n,
    input  wire shift,
    input  wire capture,
    input  wire update,
    input  wire mode,
    input  wire scan,
    input  wire si,
    input  wire pi,
    output reg  so,
    output wire po
);
    reg upd;
    always @(posedge tck or negedge trst_n)
        if (!trst_n)      so <= 1'b0;
        else if (shift)   so <= si;
        else if (capture) so <= pi;
    always @(negedge tck or negedge trst_n)
        if (!trst_n)      upd <= 1'b0;
        else if (update)  upd <= so;
    assign po = scan ? so : mode ? upd : pi;
endmodule
