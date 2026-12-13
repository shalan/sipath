"""Boundary scan and the TAP (IEEE 1149.1): the wrapper around the core, the BSDL, and a JTAG self-test.

``plan`` decides which pins get a boundary cell (every functional pin but the
excluded ones: clocks, SiFT's own test pins, the JTAG pins) and their order from
TDI to TDO. ``wrapper`` writes the Verilog that puts the cells and SiFT's TAP
(rtl/sift_jtag.v) around the core; sift_prep synthesizes it with the design's
library. ``bsdl`` describes the result; ``testbench`` checks every instruction
through the JTAG pins alone.

Every JTAG flip-flop is reset by trst_n. Held low during scan test, the TAP
stays in Test-Logic-Reset and every cell passes its pin straight through.
"""
from __future__ import annotations

import os
import re

RTL = os.path.join(os.path.dirname(__file__), "rtl", "sift_jtag.v")
PREFIX = "sift_jtag_"  # every instance the TAP and the cells add
SCAN_PREFIX = "sift_jtag_scan_"  # the chains' hookup to the TAP (sift_stitch): muxes, lockup latches, OR, return
SCAN_RET = SCAN_PREFIX + "ret_buf"
SCAN_IR = "0100"  # the chains through JTAG (a private instruction in the BSDL)
SCAN_AS_IR = "0101"  # the same with the capture at speed by the clock controls (at_speed.mode occ)
TEST_HOLDS = {"trst_n": 0, "tck": 0, "tms": 1, "tdi": 0}  # during scan test (keys: tap.pins)
IR = {"EXTEST": "0000", "SAMPLE": "0001", "PRELOAD": "0001", "IDCODE": "0010", "INTEST": "0011",
      "BYPASS": "1111"}
_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_BIT = re.compile(r"^(.+)\[(\d+)\]$")


def _ident(name: str) -> str:
    return name if _SIMPLE.fullmatch(name) else "\\" + name + " "


def plan(ports, exclude: set[str], order: str = "name", include=None) -> list[dict]:
    """The boundary register, TDI first: [{"cell": k, "bit", "port", "dir": input|output}]. ``ports``: the
    design's ports (name, direction, width, lsb); ``exclude``: port names (or bits) without a cell; ``include``:
    patterns (fnmatch) of the bits that get one, when given (the rest pass straight through). Inout ports with a
    cell are refused for now."""
    from .names import any_match
    cells = []
    for p in sorted(ports, key=lambda p: p.name) if order == "name" else ports:
        if p.name in exclude:
            continue
        bits = [b for b in p.bits() if b not in exclude
                and (include is None or any_match(b, include))]
        if bits and p.direction not in ("input", "output"):
            raise ValueError(f"boundary scan: inout port {p.name} is not supported yet")
        for b in bits:
            cells.append({"cell": len(cells), "bit": b, "port": p.name, "dir": p.direction})
    return cells


def bound_pins(pins: dict, ports) -> set[str]:
    """The TAP pins (``pins``: tck, tms, tdi, tdo, trst_n and tdo_oeb) that are bits of the design's own ports (a
    harness's pads), not ports of their own."""
    have = {b for p in ports for b in p.bits()}
    return {v for v in pins.values() if v and v in have}


class Pad:
    """A scalar port (name, direction) for the pad-level BSDL."""
    width = 0
    lsb = 0

    def __init__(self, name: str, direction: str):
        self.name, self.direction = name, direction


def _pin(pins: dict, k: str, bound: set[str]) -> str:
    return _ref(pins[k]) if pins[k] in bound else _ident(pins[k])


def _tb_pins(pins: dict, ports):
    """A testbench's TAP pins: (refs tck, tms, tdi, tdo, trst_n; declarations; the DUT's port names; the port
    bits the TAP uses). Pins on the design's port bits are driven through those ports' regs."""
    bound = bound_pins(pins, ports)
    refs = tuple(_pin(pins, k, bound) for k in ("tck", "tms", "tdi", "tdo", "trst_n"))
    tck, tms, tdi, tdo, trst = refs
    decl, init = [], []
    for k, ref, v in (("tck", tck, 0), ("tms", tms, 1), ("tdi", tdi, 0), ("trst_n", trst, 1)):
        (init if pins[k] in bound else decl).append((ref, v))
    lines = ([f"  reg {', '.join(f'{r} = {v}' for r, v in decl)};"] if decl else []) + \
        ([] if pins["tdo"] in bound else [f"  wire {tdo};"])
    names = [p.name for p in ports] + [pins[k] for k in ("tck", "tms", "tdi", "trst_n", "tdo") if pins[k] not in bound]
    return refs, lines, names, bound, init


def _decl(p, prefix: str = "") -> str:
    rng = f"[{p.lsb + p.width - 1}:{p.lsb}] " if p.width else ""
    return f"{rng}{_ident(prefix + p.name)}"


def _ref(bit: str, prefix: str = "") -> str:
    m = _BIT.match(bit)
    if m:
        return f"{_ident(prefix + m.group(1))}[{m.group(2)}]"
    return _ident(prefix + bit)


def wrapper(top: str, core: str, ports, cells: list[dict], pins: dict, idcode: int, scan: dict | None = None) -> str:
    """The new top: ``top``'s functional ports and the JTAG pins (``pins``: tck, tms, tdi, tdo, trst_n), the core
    (module ``core``, instance ``sift_core``), SiFT's TAP (``sift_jtag_tap``) and one cell per entry of ``cells``
    (``sift_jtag_bsr_<k>``). Pins without a cell connect straight through. ``scan``: the chains through JTAG:
    {"clocks": [ports], "resets": {port: inactive value}, "buffer": (cell, in pin, out pin), "mux": (cell, a0, a1,
    s, x)}: under SCAN the clocks are the TAP's gated TCK (one library mux per clock, ``<SCAN_PREFIX>clkmux_<k>``,
    driving the core's clock net ``sift_c_<clock>``: the clock tree starts there) and the resets inactive; the TAP's scan-out return is the buffer ``SCAN_RET`` (on the
    boundary register's end until sift_stitch moves it to the last chain's scan-out); the TAP's scan enable is the
    net ``sift_scan_se`` (sift_stitch ORs it into the chains' scan enable). With ``scan["at_speed"]`` the TAP has
    SCAN_AS too: the nets ``sift_scan_clk`` and ``sift_scan_as`` stay for the clock controls (sift_prep connects
    them), and the clocks they serve are not in ``scan["clocks"]`` (no SCAN clock mux)."""
    n = len(cells)
    bound = bound_pins(pins, ports)  # pins on the design's own port bits: no new port
    own = [k for k in ("tck", "tms", "tdi", "trst_n", "tdo") if pins[k] not in bound]
    names = [p.name for p in ports] + [pins[k] for k in own]
    out = [f"module {_ident(top)} ({', '.join(_ident(x) for x in names)});"]
    for p in ports:
        out.append(f"  {p.direction} {_decl(p)};")
    out += [f"  input {_ident(pins[k])};" for k in own if k != "tdo"]
    if "tdo" in own:
        out.append(f"  output {_ident(pins['tdo'])};")
    for p in ports:
        if p.direction != "inout":  # an inout goes straight to the core
            out.append(f"  wire {_decl(p, 'sift_c_')};")
    oeb = pins.get("tdo_oeb")
    if oeb:
        out.append("  wire sift_tdo_en;")
    out.append(f"  wire [{n}:0] sift_bs_chain;")
    out.append("  wire sift_bs_shift, sift_bs_capture, sift_bs_capture_in, sift_bs_update, sift_bs_mode_out, "
               "sift_bs_mode_in;")
    at_speed = bool((scan or {}).get("at_speed"))
    out.append(("  (* keep *) wire sift_scan_clk;" if at_speed else "  wire sift_scan_clk;") + " wire sift_scan_ret;")
    keep = "  (* keep *) wire" if scan else "  wire"
    out.append(f"{keep} sift_scan_se;")  # sift_stitch connects to these by name
    out.append(f"{keep} sift_scan_sel;")
    if at_speed:  # sift_prep connects the clock controls to these by name
        out.append("  (* keep *) wire sift_scan_as;")
    out.append(f"  assign sift_bs_chain[0] = {_pin(pins, 'tdi', bound)};")
    tck, trst = _pin(pins, "tck", bound), _pin(pins, "trst_n", bound)
    ret = "sift_scan_ret" if scan else "1'b0"
    out.append(f"  sift_tap #(.IDCODE(32'h{idcode:08x}), .HAS_SCAN({1 if scan else 0}), "
               f".HAS_AT_SPEED({int(at_speed)})) sift_jtag_tap (.tck({tck}), "
               f".tms({_pin(pins, 'tms', bound)}), .tdi({_pin(pins, 'tdi', bound)}), .trst_n({trst}), "
               f".tdo({_pin(pins, 'tdo', bound)}), .tdo_en({'sift_tdo_en' if oeb else ''}), "
               ".bsr_shift(sift_bs_shift), .bsr_capture(sift_bs_capture), "
               ".bsr_update(sift_bs_update), .mode_out(sift_bs_mode_out), .mode_in(sift_bs_mode_in), "
               f".bsr_capture_in(sift_bs_capture_in), .bsr_tdo(sift_bs_chain[{n}]), .scan_sel(sift_scan_sel), "
               f".scan_se(sift_scan_se), .scan_clk(sift_scan_clk), .scan_as({'sift_scan_as' if at_speed else ''}), "
               f".scan_tdo({ret}));")
    if scan:
        cell, a, x = scan["buffer"]
        out.append(f"  {cell} {SCAN_RET} (.{a}(sift_bs_chain[{n}]), .{x}(sift_scan_ret));")
    if oeb:  # TDO's pad drives only while shifting (the enable is active low)
        out.append(f"  assign {_ref(oeb)} = ~sift_tdo_en;")
    conns = ", ".join(f".{_ident(p.name)}({_ident(('' if p.direction == 'inout' else 'sift_c_') + p.name)})"
                      for p in ports)
    out.append(f"  {_ident(core)} sift_core ({conns});")
    tap_out = {pins["tdo"], oeb} & bound  # outputs the TAP drives in place of the core
    has = {c["bit"]: c for c in cells}
    clocks = list((scan or {}).get("clocks") or [])
    resets = dict((scan or {}).get("resets") or {})
    for p in ports:
        for b in p.bits():
            c = has.get(b)
            if p.direction == "inout" or b in tap_out:
                continue
            if c is None:
                if p.direction == "input":
                    src = _ref(b)
                    if b in clocks:
                        mc, a0, a1, sp, xp = scan["mux"]
                        out.append(f"  {mc} {SCAN_PREFIX}clkmux_{clocks.index(b)} (.{a0}({src}), .{a1}(sift_scan_clk), "
                                   f".{sp}(sift_scan_sel), .{xp}({_ref(b, 'sift_c_')}));")
                        continue
                    if b in resets:
                        src = f"sift_scan_sel ? 1'b{int(resets[b])} : {src}"
                    out.append(f"  assign {_ref(b, 'sift_c_')} = {src};")
                else:
                    out.append(f"  assign {_ref(b)} = {_ref(b, 'sift_c_')};")
                continue
            k = c["cell"]
            inp = p.direction == "input"
            pi, po = (_ref(b), _ref(b, "sift_c_")) if inp else (_ref(b, "sift_c_"), _ref(b))
            mode = "sift_bs_mode_in" if inp else "sift_bs_mode_out"
            out.append(f"  sift_bsr_cell sift_jtag_bsr_{k} (.tck({tck}), .trst_n({trst}), .shift(sift_bs_shift), "
                       f".capture({'sift_bs_capture_in' if inp else 'sift_bs_capture'}), .update(sift_bs_update), "
                       f".mode({mode}), .scan({'sift_scan_sel' if inp else '1' + chr(39) + 'b0'}), "
                       f".si(sift_bs_chain[{k}]), .pi({pi}), .so(sift_bs_chain[{k + 1}]), .po({po}));")
    out.append("endmodule")
    return "\n".join(out) + "\n"


def bsdl(top: str, ports, cells: list[dict], pins: dict, idcode: int, tck_hz: float = 10e6,
         linkage: list[tuple[str, str]] = (), scan: bool = False, at_speed: bool = False) -> str:
    """The BSDL (IEEE 1149.1-2001) of the wrapped design. Pins are numbered in port order (a macro has no
    package); cell 0 is the one next to TDO. ``linkage``: (name, direction) of other ports without a cell (scan
    test ports), listed as in or out bits. With TAP pins on bits of the design's ports (a harness's pads), BSDL's
    TAP ports must be scalars: the entity then lists one ``bit`` per pad with a cell and per TAP pin, named after
    the bit (``gpio_in[9]`` -> ``gpio_in_9``), and leaves the design's other pins out."""
    ent = top
    plist, pin_map, num = [], [], 1
    bound = bound_pins(pins, ports)
    pad = (lambda b: re.sub(r"\[(\d+)\]$", r"_\1", b)) if bound else (lambda b: b)
    pins = {k: pad(v) if v in bound else v for k, v in pins.items()}
    jt = [(pins["tck"], "in"), (pins["tms"], "in"), (pins["tdi"], "in"), (pins["trst_n"], "in"), (pins["tdo"], "out")]
    if bound:  # pads, not the wrapper's vectors
        ports = [Pad(pad(c["bit"]), c["dir"]) for c in cells]
        cells = [{**c, "bit": pad(c["bit"])} for c in cells]
    for p in ports:
        kind = "in" if p.direction == "input" else "out"
        if p.width:
            hi = p.lsb + p.width - 1
            plist.append(f"    {p.name} : {kind} bit_vector({hi} downto {p.lsb})")
            pin_map.append(f"{p.name}:(" + ",".join(str(num + i) for i in range(p.width)) + ")")
            num += p.width
        else:
            plist.append(f"    {p.name} : {kind} bit")
            pin_map.append(f"{p.name}:{num}")
            num += 1
    jt = [(n, "in" if dr == "input" else "out") for n, dr in linkage] + jt
    for name, kind in jt:
        plist.append(f"    {name} : {kind} bit")
        pin_map.append(f"{name}:{num}")
        num += 1
    n = len(cells)

    def bsdl_bit(b):
        m = _BIT.match(b)
        return f"{m.group(1)}({m.group(2)})" if m else b
    reg = []
    for c in reversed(cells):  # BSDL numbers from TDO
        func = "input" if c["dir"] == "input" else "output2"
        reg.append(f'    "{n - 1 - c["cell"]} (BC_1, {bsdl_bit(c["bit"])}, {func}, X)')
    idbits = f"{idcode:032b}"
    priv = [("SCAN", SCAN_IR)] if scan else []
    priv += [("SCAN_AS", SCAN_AS_IR)] if scan and at_speed else []
    ops_ = ", ".join(f"{k} ({v})" for k, v in [*IR.items(), *priv])
    lines = [
        f"-- BSDL for {top}, written by SiFT. Cell 0 is next to TDO."
        + ("\n-- The pads with a boundary cell and the TAP's; the design's other pins are not listed." if bound else ""),
        f"entity {ent} is",
        '  generic (PHYSICAL_PIN_MAP : string := "DIE");',
        "  port (",
        ";\n".join(plist),
        "  );",
        "  use STD_1149_1_2001.all;",
        f'  attribute COMPONENT_CONFORMANCE of {ent} : entity is "STD_1149_1_2001";',
        f"  attribute PIN_MAP of {ent} : entity is PHYSICAL_PIN_MAP;",
        "  constant DIE : PIN_MAP_STRING :=",
        "    " + " &\n    ".join(f'"{x}' + ("," if i < len(pin_map) - 1 else "") + '"'
                                   for i, x in enumerate(pin_map)) + ";",
        f"  attribute TAP_SCAN_IN of {pins['tdi']} : signal is true;",
        f"  attribute TAP_SCAN_MODE of {pins['tms']} : signal is true;",
        f"  attribute TAP_SCAN_OUT of {pins['tdo']} : signal is true;",
        f"  attribute TAP_SCAN_CLOCK of {pins['tck']} : signal is ({tck_hz:.1e}, BOTH);",
        f"  attribute TAP_SCAN_RESET of {pins['trst_n']} : signal is true;",
        f"  attribute INSTRUCTION_LENGTH of {ent} : entity is 4;",
        f'  attribute INSTRUCTION_OPCODE of {ent} : entity is "{ops_}";',
        f'  attribute INSTRUCTION_CAPTURE of {ent} : entity is "0001";',
        # an opcode left out would mean BYPASS; SCAN selects the chains (private: not for board test)
        *([f'  attribute INSTRUCTION_PRIVATE of {ent} : entity is "{", ".join(k for k, _ in priv)}";'] if priv else []),
        f'  attribute IDCODE_REGISTER of {ent} : entity is "{idbits}";',
        f"  attribute REGISTER_ACCESS of {ent} : entity is",
        '    "BOUNDARY (EXTEST, SAMPLE, PRELOAD, INTEST), BYPASS (BYPASS), DEVICE_ID (IDCODE)";',
        f"  attribute BOUNDARY_LENGTH of {ent} : entity is {n};",
        f"  attribute BOUNDARY_REGISTER of {ent} : entity is",
        " &\n".join(r + ("," if i < n - 1 else "") + '"' for i, r in enumerate(reg)) + ";",
        f"end {ent};",
    ]
    return "\n".join(lines) + "\n"


def testbench(top: str, ports, cells: list[dict], pins: dict, idcode: int, holds: dict[str, int],
              period: float = 100.0, seed: int = 1, probe=None) -> str:
    """A self-checking testbench (module sift_jtag_tb, instance sift_dut) that drives only the JTAG pins and the
    design's inputs: IDCODE after reset, the instruction capture value, BYPASS, SAMPLE (inputs and outputs
    captured), PRELOAD then EXTEST (outputs driven from the cells), INTEST (inputs isolated from the core).
    ``holds``: inputs kept at a value (clocks 0, resets inactive). ``probe(bit)``: whether the core-side net
    sift_c_<bit> exists in the netlist (the INTEST check reads it; default every one). Prints SIFT_JTAG_FAIL
    lines and SIFT_JTAG_RESULT checks=<n> failed=<n>."""
    import random
    rnd = random.Random(seed)
    n = len(cells)
    (tck, tms, tdi, tdo, trst), pin_lines, names, bound, pin_init = _tb_pins(pins, ports)
    ins = [b for p in ports if p.direction == "input" for b in p.bits() if b not in bound]
    outs = [b for p in ports if p.direction == "output" for b in p.bits() if b not in bound]
    free = [b for b in ins if b not in holds]
    h = period / 2
    L = []
    L.append(f"// SiFT JTAG self-test for {top}: drives only the JTAG pins and the design's inputs.")
    L.append("`timescale 1ns/1ps")
    L.append("module sift_jtag_tb;")
    for p in ports:
        kind = "reg" if p.direction == "input" else "wire"
        L.append(f"  {kind} {_decl(p)};")
    L += pin_lines
    L.append(f"  {_ident(top)} sift_dut ({', '.join(f'.{_ident(x)}({_ident(x)})' for x in names)});")
    L.append("  integer sift_checks = 0, sift_failed = 0, sift_i;")
    L.append(f"  reg [{max(n, 32) - 1}:0] sift_out;")
    # tms and tdi change after the falling edge; tdo is sampled half a period later, as tck rises
    L.append("  reg sift_tdo;")
    L.append("  task sift_clock(input t, input d); begin "
             f"{tms} = t; {tdi} = d; #{h:g} sift_tdo = {tdo}; {tck} = 1; #{h:g} {tck} = 0; end endtask")
    L.append("  task sift_shift_ir(input [3:0] v, output [3:0] o); integer k; begin "
             "sift_clock(1, 0); sift_clock(1, 0); sift_clock(0, 0); sift_clock(0, 0); "
             "for (k = 0; k < 4; k = k + 1) begin sift_clock(k == 3, v[k]); o[k] = sift_tdo; end "
             "sift_clock(1, 0); sift_clock(0, 0); end endtask")
    w = max(n, 32)
    # sift_shift_dr: Idle -> shift len bits -> Update-DR -> Idle; with pause, it stops in Pause-DR and
    # sift_resume goes on to Update-DR and Idle
    L.append(f"  task sift_shift_dr_p(input [{w - 1}:0] v, input integer len, input pause); integer k; begin "
             "sift_clock(1, 0); sift_clock(0, 0); sift_clock(0, 0); "
             "for (k = 0; k < len; k = k + 1) begin sift_clock(k == len - 1, v[k]); sift_out[k] = sift_tdo; end "
             "if (pause) sift_clock(0, 0); else begin sift_clock(1, 0); sift_clock(0, 0); end end endtask")
    L.append(f"  task sift_shift_dr(input [{w - 1}:0] v, input integer len); sift_shift_dr_p(v, len, 0); endtask")
    L.append("  task sift_resume; begin sift_clock(1, 0); sift_clock(1, 0); sift_clock(0, 0); end endtask")
    L.append("  task sift_check(input [1023:0] what, input ok); begin sift_checks = sift_checks + 1; "
             "if (!ok) begin sift_failed = sift_failed + 1; $display(\"SIFT_JTAG_FAIL %0s\", what); end end endtask")
    L.append("  reg [3:0] sift_ir_out;")
    L.append("  initial begin")
    for b in ins:
        L.append(f"    {_ref(b)} = 1'b{holds.get(b, 0)};")
    for r, v in pin_init:
        L.append(f"    {r} = 1'b{v};")
    L.append(f"    #{period:g} {trst} = 0; #{period:g} {trst} = 1; #{period:g};  // a falling edge resets the TAP")
    L.append("    repeat (5) sift_clock(1, 0); sift_clock(0, 0);  // Test-Logic-Reset, then Run-Test/Idle")
    # 1. IDCODE after reset
    L.append(f"    sift_shift_dr(0, 32); sift_check(\"IDCODE after reset\", sift_out[31:0] === 32'h{idcode:08x});")
    # 2. IR capture
    L.append(f"    sift_shift_ir(4'b{IR['BYPASS']}, sift_ir_out); "
             "sift_check(\"instruction capture 0001\", sift_ir_out === 4'b0001);")
    # 3. BYPASS: one bit of delay
    pat = rnd.getrandbits(16)
    L.append(f"    sift_shift_dr(16'h{pat:04x}, 17); "
             f"sift_check(\"BYPASS delays by one bit\", sift_out[16:0] === {{16'h{pat:04x}, 1'b0}});")
    # cells: bit k of a vector = cell k; shifting order: the first bit in ends next to TDO (cell n-1)

    def vec(vals):  # {cell: value} -> the shift-in vector (index = order of shifting)
        return "".join(str(vals[n - 1 - j]) for j in reversed(range(n)))
    if n:
        # 4. SAMPLE: inputs at random values; capture shows inputs and core outputs
        vin = {b: rnd.getrandbits(1) for b in free}
        for b, v in vin.items():
            L.append(f"    {_ref(b)} = 1'b{v};")
        L.append(f"    sift_shift_ir(4'b{IR['SAMPLE']}, sift_ir_out); #1;")
        L.append(f"    sift_shift_dr(0, {n});")
        for c in cells:
            j = n - 1 - c["cell"]  # out index: cell n-1 comes out first
            if c["dir"] == "input":
                L.append(f"    sift_check(\"SAMPLE input {c['bit']}\", sift_out[{j}] === {_ref(c['bit'])});")
            else:
                L.append(f"    sift_check(\"SAMPLE output {c['bit']}\", sift_out[{j}] === {_ref(c['bit'])});")
        # 5. PRELOAD, then EXTEST: the output pins show the preloaded values
        pre = {c["cell"]: rnd.getrandbits(1) for c in cells}
        L.append(f"    sift_shift_dr({n}'b{vec(pre)}, {n});")
        L.append(f"    sift_shift_ir(4'b{IR['EXTEST']}, sift_ir_out); #1;")
        for c in cells:
            if c["dir"] == "output":
                L.append(f"    sift_check(\"EXTEST drives {c['bit']}\", {_ref(c['bit'])} === 1'b{pre[c['cell']]});")
        # 5b. a new pattern shifted in under EXTEST: the pins keep the old one until Update-DR
        nxt = {c["cell"]: 1 - pre[c["cell"]] for c in cells}
        L.append(f"    sift_shift_dr_p({n}'b{vec(nxt)}, {n}, 1); #1;")
        for c in cells:
            if c["dir"] == "output":
                L.append(f"    sift_check(\"EXTEST holds {c['bit']} while shifting\", "
                         f"{_ref(c['bit'])} === 1'b{pre[c['cell']]});")
        L.append("    sift_resume; #1;")
        for c in cells:
            if c["dir"] == "output":
                L.append(f"    sift_check(\"EXTEST updates {c['bit']}\", {_ref(c['bit'])} === 1'b{nxt[c['cell']]});")
        # 6. INTEST: preload the input cells, then the core sees them whatever the pins do
        pre2 = {c["cell"]: rnd.getrandbits(1) for c in cells}
        L.append(f"    sift_shift_ir(4'b{IR['SAMPLE']}, sift_ir_out); sift_shift_dr({n}'b{vec(pre2)}, {n});")
        L.append(f"    sift_shift_ir(4'b{IR['INTEST']}, sift_ir_out); #1;")
        cin = [c for c in cells if c["dir"] == "input" and c["bit"] in vin and (probe is None or probe(c["bit"]))]
        for c in cin:
            L.append(f"    sift_check(\"INTEST drives the core's {c['bit']}\", "
                     f"sift_dut.{_ref(c['bit'], 'sift_c_')} === 1'b{pre2[c['cell']]});")
    L.append("    sift_shift_ir(4'b1111, sift_ir_out);")
    L.append("    $display(\"SIFT_JTAG_RESULT checks=%0d failed=%0d\", sift_checks, sift_failed);")
    L.append("    $finish;")
    L.append("  end")
    L.append("endmodule")
    return "\n".join(L) + "\n"


def stub(core: str, ports) -> str:
    """A black box of the core for synthesizing the wrapper alone."""
    out = [f"(* blackbox *) module {_ident(core)} ({', '.join(_ident(p.name) for p in ports)});"]
    out += [f"  {p.direction} {_decl(p)};" for p in ports]
    return "\n".join(out + ["endmodule"]) + "\n"


SYNTH = """read_liberty -lib -overwrite -setattr liberty_cell {std}
read_verilog {stub}
read_verilog {wrapper} {rtl}
hierarchy -check -top {top}
synth -top {top} -flatten
rename -hide w:* x:* %d w:sift_c_* %d w:sift_scan_* %d w:sift_bs_chain %d
rename -hide c:* c:sift_core %d c:sift_jtag_scan_* %d
opt -purge
dfflibmap -liberty {std} {du}
opt
abc -liberty {std} {du}
setundef -zero
splitnets
opt_clean -purge
{ties}
opt_clean -purge
rename -enumerate -pattern sift_jtag_% c:*
rename -enumerate -pattern sift_jtag_n% w:*
check -assert
write_verilog -noattr -noexpr -nohex -nodec {out}
"""


def synth_script(top: str, std: str, dont_use: list[str], tie_hi, tie_lo, files: dict) -> str:
    """Yosys: the wrapper (``files``: stub, wrapper, rtl, out) mapped on ``std``, the core a black box; cells
    named sift_jtag_<n>, internal nets sift_jtag_n<n>."""
    ties = []
    if tie_hi:
        ties.append(f"-hicell {tie_hi[0]} {tie_hi[1]}")
    if tie_lo:
        ties.append(f"-locell {tie_lo[0]} {tie_lo[1]}")
    return SYNTH.format(std=std, top=_ident(top), du=" ".join(f"-dont_use {p}" for p in dont_use),
                        ties=f"hilomap -singleton {' '.join(ties)}" if ties else "", **files)


def merge(core_mod, wrap_mod, pins: dict):
    """One flat module: ``wrap_mod`` (the synthesized wrapper, its core instance ``sift_core``) with the core's
    instances in place of that instance. The core's port nets become the nets ``sift_core`` connects; every other
    core net keeps its name. Returns the merged Module (named as the core)."""
    from sipath.netlist import Module
    inst = next((i for i in wrap_mod.instances if i.name == "sift_core"), None)
    if inst is None:
        raise RuntimeError("boundary scan: the synthesized wrapper has no sift_core instance")
    ren = {}
    for b in core_mod.port_bits():
        if b not in inst.conns:
            raise RuntimeError(f"boundary scan: core port {b} is not connected in the wrapper")
        ren[b] = inst.conns[b]
    ours = {n for i in wrap_mod.instances for n in i.conns.values()} | set(wrap_mod.wires)
    clash = sorted(n for n in ({i.name for i in core_mod.instances} | set(core_mod.wires))
                   if n.startswith(("sift_jtag_", "sift_c_")) or (n in ours and n not in ren))
    if clash:
        raise RuntimeError(f"boundary scan: names of the design collide with the wrapper's: {clash[:5]}")
    out = Module(core_mod.name)
    out.ports = list(wrap_mod.ports)
    out.wires = list(dict.fromkeys(list(wrap_mod.wires) + [ren.get(w, w) for w in core_mod.wires]))
    out.assigns = list(wrap_mod.assigns) + [(ren.get(a, a), ren.get(b, b)) for a, b in core_mod.assigns]
    for i in wrap_mod.instances:
        if i.name != "sift_core":
            out.instances.append(i)
    for i in core_mod.instances:
        i.conns = {p: ren.get(n, n) for p, n in i.conns.items()}
        out.instances.append(i)
    return out


def test_mode_net(mod, lib, tm: str, avoid) -> dict:
    """access: jtag: test mode is no port: the net ``tm`` (the port drc.apply made) becomes an internal net driven
    by a buffer from the TAP's SCAN select (on exactly when the chains are reached). A fix record."""
    from .edit import Editor
    f = lib.find("a", ["a"], avoid)
    if f is None:
        raise RuntimeError("sift_prep: no buffer in the library for test mode under SCAN")
    c, pins, o = f
    mod.ports = [p for p in mod.ports if p.name != tm]
    if tm not in mod.wires:
        mod.wires.append(tm)
    inst = Editor(mod, prefix=SCAN_PREFIX).cell("tm_buf", c.name, {pins["a"]: "sift_scan_sel", o: tm})
    return {"fix": "scan_tm", "what": "test mode is the TAP's SCAN select (no test-mode pin)", "added": [inst]}


def tap_net(mod, lib, src: str, net: str, name: str, what: str, avoid) -> dict:
    """access: jtag: the net ``net`` (a port of that name, if any, goes) driven by a buffer (``<SCAN_PREFIX><name>``)
    from the TAP's net ``src``. A fix record."""
    from .edit import Editor
    f = lib.find("a", ["a"], avoid)
    if f is None:
        raise RuntimeError(f"sift_prep: no buffer in the library for {net} under the TAP")
    c, pins, o = f
    mod.ports = [p for p in mod.ports if p.name != net]
    if net not in mod.wires:
        mod.wires.append(net)
    inst = Editor(mod, prefix=SCAN_PREFIX).cell(name, c.name, {pins["a"]: src, o: net})
    return {"fix": f"scan_{name}", "what": what, "added": [inst]}


def test_mode_or(mod, lib, tm: str, avoid) -> dict:
    """Every load of the test-mode net moved to OR(test mode, the TAP's SCAN select): a fix record."""
    from .edit import Editor
    f = lib.find("a|b", ["a", "b"], avoid)
    if f is None:
        raise RuntimeError("sift_prep: no OR gate in the library for test mode under SCAN")
    c, pins, o = f
    ed = Editor(mod, prefix=SCAN_PREFIX)
    loads = [(i, p) for i in mod.instances for p, n in i.conns.items()
             if n == tm and not (lib.get(i.cell) and p in lib[i.cell].outputs)]
    net = ed.net("tm")
    inst = ed.cell("tm_or", c.name, {pins["a"]: tm, pins["b"]: "sift_scan_sel", o: net})
    for i, p in loads:
        i.conns[p] = net
    return {"fix": "scan_tm", "what": f"test mode also on under the TAP's SCAN instruction ({len(loads)} pin(s))",
            "added": [inst]}


# ------------------------------------------------------------------ the chains through JTAG: SVF
def scan_streams(mdl, cells: list[dict], ports, outputs: bool = True) -> dict:
    """The SCAN data register's bit streams for each pattern of the pattern model ``mdl`` (sipath_sift.patterns):
    the register is the boundary cells (0 next to TDI) then chain 0 ... chain K-1 (TAP order = ``mdl.chains``).
    Returns {"length", "tdi": [str per pattern], "tdo": [str per pattern + 1], "mask": [...]}: character t is the
    bit shifted in (or out) at shift t, first shifted first. ``tdo[p]`` / ``mask[p]`` belong to the shift that loads
    pattern p and unloads pattern p - 1 (all masked for p = 0); the last one unloads only. ``outputs`` False: the
    output cells are not compared (SCAN_AS: they capture after the two pulses, and transition patterns do not
    observe outputs)."""
    pis = {b: k for k, b in enumerate(mdl.pi)}
    held = {n: v for n, r, v in mdl.inputs if r in ("held", "tie")}
    pos = {b: k for k, b in enumerate(mdl.po)}
    n = len(cells)
    T = n + sum(ch["length"] for ch in mdl.chains)

    def bsr_in(pt):  # shifted last: cell n-1 first ... cell 0 last
        out = []
        for c in reversed(cells):
            b = c["bit"]
            if c["dir"] == "input":
                out.append(pt["pi"][pis[b]] if b in pis else str(held.get(b, 0)))
            else:
                out.append("0")
        return "".join(out).replace("X", "0")

    def bsr_out(pt):  # unloaded last: cell n-1 first
        out = []
        for c in reversed(cells):
            b = c["bit"]
            out.append(pt["po"][pos[b]] if outputs and c["dir"] == "output" and b in pos else "X")
        return "".join(out)
    tdi, tdo = [], []
    for pt in mdl.patterns:
        s = "".join(ld[len(ld) - ch["length"]:] for ld, ch in reversed(list(zip(pt["load"], mdl.chains))))
        tdi.append((s + bsr_in(pt)).replace("X", "0"))
    tdi.append("0" * T)
    tdo.append("X" * T)
    for pt in mdl.patterns:
        s = "".join(ul[:ch["length"]] for ul, ch in reversed(list(zip(pt["unload"], mdl.chains))))
        tdo.append(s + bsr_out(pt))
    for v in tdi + tdo:
        assert len(v) == T, (len(v), T)
    return {"length": T, "tdi": tdi, "tdo": tdo}


def at_speed_idle(tck_ns: float, fast_ns: float, settle: int) -> int:
    """Run-Test/Idle cycles after each SDR under SCAN_AS: scan enable is low for 5 TCK periods plus these (Exit1-DR
    to the next Shift-DR), which must hold the clock control's ``settle`` functional periods and one TCK more."""
    import math
    return max(0, math.ceil((settle * fast_ns + tck_ns) / tck_ns) - 5)


def _hex(bits: str, care: bool = False) -> str:
    """SVF hex of a bit string, character t = bit t (shifted first = least significant); X as 0 (or as the mask)."""
    v = 0
    for t, ch in enumerate(bits):
        if (ch != "X") if care else (ch == "1"):
            v |= 1 << t
    return f"{v:0{max(1, -(-len(bits) // 4))}x}"


def svf(top: str, streams: dict, tck_period_ns: float = 100.0, title: str = "", ir: str = SCAN_IR,
        idle: int = 0, clocks: dict | None = None) -> str:
    """Serial Vector Format: reset the TAP (TRST and five TMS), load SCAN (or ``ir``), then one SDR per pattern (the
    last unloads only): each SDR's Capture-DR is the capture of the pattern loaded before it. ``idle``: TCK cycles
    in Run-Test/Idle after each SDR (RUNTEST). ``clocks``: {port: period in ns} of functional clocks the tester
    runs free all along (SCAN_AS: the clock controls take their pulses from them), stated in comments: SVF has
    no other way to say it."""
    T = streams["length"]
    kind = "transition (launch-on-capture, SCAN_AS)" if ir == SCAN_AS_IR else "stuck-at"
    L = [f"! {title or top}: {kind} scan patterns through the TAP (SiFT)",
         f"! {len(streams['tdi']) - 1} patterns, data register of {T} bits (boundary register then the chains)"]
    L += [f"! {c} must run free at {p:g} ns during the whole test (the on-chip clock control's launch and capture)"
          for c, p in (clocks or {}).items()]
    L += [f"FREQUENCY {1e9 / tck_period_ns:.6g} HZ;", "TRST ON;", "TRST OFF;", "ENDIR IDLE;", "ENDDR IDLE;",
          "STATE RESET;", "STATE IDLE;", f"SIR 4 TDI ({int(ir, 2):x});"]
    # SIR's TDI: bit 0 shifted first, as the TAP's instruction register takes it (SCAN_IR is written MSB first)
    for p, (ti, to) in enumerate(zip(streams["tdi"], streams["tdo"])):
        if p == 0:
            L.append(f"SDR {T} TDI ({_hex(ti)});")
        else:
            L.append(f"! pattern {p - 1}" + (" unload" if p == len(streams["tdi"]) - 1 else f", load {p}"))
            L.append(f"SDR {T} TDI ({_hex(ti)}) TDO ({_hex(to)}) MASK ({_hex(to, True)});")
        if idle and p < len(streams["tdi"]) - 1:
            L.append(f"RUNTEST {idle} TCK;")
    L.append("STATE RESET;")
    return "\n".join(L) + "\n"


def scan_testbench(top: str, ports, pins: dict, streams: dict, holds: dict[str, int], period: float = 100.0,
                   first: int = 0, count: int | None = None, extra=(), ir: str = SCAN_IR, idle: int = 0,
                   clocks: dict | None = None) -> str:
    """A self-checking testbench (module sift_jtag_scan_tb) doing what the SVF does through the TAP pins, for
    patterns ``first`` .. ``first + count - 1`` (their loads and unloads): TRST, SCAN, then the SDRs. ``extra``:
    the top's other ports (the scan ports), inputs held at ``holds``. Prints
    SIFT_SCAN_FAIL lines and SIFT_SCAN_RESULT patterns=<n> failed=<n> mismatches=<n>. ``ir``, ``idle``,
    ``clocks``: as for ``svf`` (the clocks toggle from the start, first edge at half their period)."""
    T = streams["length"]
    np_ = len(streams["tdi"]) - 1
    count = np_ - first if count is None else min(count, np_ - first)
    h = period / 2
    L = ["`timescale 1ns/1ps", f"// SiFT: scan patterns {first}..{first + count - 1} of {top} through the TAP "
         f"({'SCAN_AS' if ir == SCAN_AS_IR else 'SCAN'}, {T}-bit data register)", "module sift_jtag_scan_tb;"]
    ports = list(ports) + list(extra)
    (tck, tms, tdi, tdo, trst), pin_lines, names, bound, pin_init = _tb_pins(pins, ports)
    for p in ports:
        kind = "reg" if p.direction == "input" else "wire"
        L.append(f"  {kind} {_decl(p)};")
    L += pin_lines
    L.append(f"  {_ident(top)} sift_dut ({', '.join(f'.{_ident(x)}({_ident(x)})' for x in names)});")
    L += ["  integer sift_bad, sift_failed = 0, sift_mism = 0, sift_k;", "  reg sift_tdo;",
          f"  reg [{T - 1}:0] sift_out, sift_in, sift_want, sift_care;",
          "  task sift_clock(input t, input d); begin "
          f"{tms} = t; {tdi} = d; #{h:g} sift_tdo = {tdo}; {tck} = 1; #{h:g} {tck} = 0; end endtask",
          "  task sift_sdr; begin sift_clock(1, 0); sift_clock(0, 0); sift_clock(0, 0); "
          f"for (sift_k = 0; sift_k < {T}; sift_k = sift_k + 1) begin sift_clock(sift_k == {T - 1}, sift_in[sift_k]); "
          "sift_out[sift_k] = sift_tdo; end sift_clock(1, 0); sift_clock(0, 0);"
          + (f" repeat ({idle}) sift_clock(0, 0);" if idle else "") + " end endtask",
          "  task sift_sir(input [3:0] v); integer k; begin sift_clock(1, 0); sift_clock(1, 0); sift_clock(0, 0); "
          "sift_clock(0, 0); for (k = 0; k < 4; k = k + 1) sift_clock(k == 3, v[k]); sift_clock(1, 0); "
          "sift_clock(0, 0); end endtask",
          "  initial begin"]
    for p in ports:
        if p.direction == "input":
            for b in p.bits():
                if b not in bound:
                    L.append(f"    {_ref(b)} = 1'b{holds.get(b, 0)};")
    for r, v in pin_init:
        L.append(f"    {r} = 1'b{v};")
    L.append(f"    #{period:g} {trst} = 0; #{period:g} {trst} = 1; #{period:g};")
    L.append("    repeat (5) sift_clock(1, 0); sift_clock(0, 0);")
    L.append(f"    sift_sir(4'b{ir});")

    def lit(bits, care=False):
        return f"{T}'h{_hex(bits, care)}"
    for j in range(first, first + count + 1):  # SDR j loads pattern j (if any) and unloads pattern j - 1
        ti = streams["tdi"][j] if j < first + count else "0" * T
        L.append(f"    sift_in = {lit(ti)}; sift_sdr;")
        if j > first:
            to = streams["tdo"][j]
            L.append(f"    sift_want = {lit(to)}; sift_care = {lit(to, True)};")
            L.append("    sift_bad = 0; for (sift_k = 0; sift_k < " + str(T) + "; sift_k = sift_k + 1) "
                     "if (sift_care[sift_k] && sift_out[sift_k] !== sift_want[sift_k]) sift_bad = sift_bad + 1;")
            L.append(f"    if (sift_bad) begin sift_failed = sift_failed + 1; sift_mism = sift_mism + sift_bad; "
                     f"$display(\"SIFT_SCAN_FAIL pattern=%0d mismatches=%0d\", {j - 1}, sift_bad); end")
    L.append(f"    $display(\"SIFT_SCAN_RESULT patterns=%0d failed=%0d mismatches=%0d\", {count}, sift_failed, "
             "sift_mism);")
    L += ["    $finish;", "  end"]
    L += [f"  always #({p / 2:g}) {_ref(c)} = ~{_ref(c)};  // runs free: the clock control's pulses"
          for c, p in (clocks or {}).items()]
    L += ["endmodule"]
    return "\n".join(L) + "\n"
