"""On-chip clock control (``at_speed.mode: occ``): the launch and capture pulses from the functional clock.

One block per clock domain, at the clock port, ahead of every load of the
port's net (the clock tree starts at the block's output, ``sift_occ_<clock>``):

* an integrated clock gate (the library's, latch-based) on the functional clock;
* a library mux that selects the slow test clock (``pins.shift_clock``) or the
  gated functional clock: the slow clock while ``test_mode & (scan_en |
  ~at_speed)``, the gated one otherwise (test mode 0: the functional clock,
  the gate open);
* a controller on the functional clock: two synchronizer flops and a pulse
  counter, cleared while scan enable is 1. When scan enable falls (with test
  mode and at_speed at 1) it opens the gate for exactly ``PULSES`` cycles of
  the functional clock: launch and capture.

The protocol that keeps the clock mux glitch-free: the tester leaves the slow
clock low when it changes scan enable; the gated clock is low then (the
controller is cleared, or done). After scan enable falls the tester waits at
least ``SETTLE`` functional periods (two to synchronize, two pulses, margin)
before it raises scan enable again.

The block's flops are test control, not scanned; its cells are kept out of the
test view (their outputs reach only clock pins).
"""
from __future__ import annotations

import fnmatch
import re

PREFIX = "sift_occ_"
PULSES = 2  # launch and capture
SYNC = 2  # synchronizer flops on scan enable's fall
SETTLE = 8  # functional periods the tester waits after scan enable falls


def out_net(clock: str) -> str:
    """The domain clock the block drives (the clock tree's root)."""
    return PREFIX + re.sub(r"[^A-Za-z0-9_]", "_", clock)


def is_occ(name: str) -> bool:
    return name.startswith(PREFIX)


def find_icg(lib, avoid=()):
    """The library's latch-based clock gate on the rising edge (GCLK = CLK & latched enable), smallest, one
    without a test-enable pin first: (cell, pins {clock, enable, test, out})."""
    cands = []
    for c in lib.cells.values():
        cg = c.cg_pins
        if (not cg or not (c.clock_gate or "").startswith("latch_posedge") or c.dont_use
                or any(fnmatch.fnmatchcase(c.name, p) for p in avoid) or len(cg["enable"]) != 1):
            continue
        cands.append((bool(cg["test"]), c.area, c.name, c))
    if not cands:
        return None
    c = min(cands)[3]
    return c, c.cg_pins


def find_clock_buffer(lib, avoid=()):
    """A buffer for the block's clock input: the smallest clock buffer (a name with ``clkbuf``), else the smallest
    buffer: (cell, {"a": pin}, out), or None."""
    cands = []
    for c in lib.cells.values():
        if c.dont_use or not c.is_buffer or any(fnmatch.fnmatchcase(c.name, p) for p in avoid):
            continue
        cands.append(("clkbuf" not in c.name.lower(), c.area, c.name, c))
    if not cands:
        return None
    c = min(cands)[3]
    return c, {"a": c.inputs[0]}, c.outputs[0]


def rtl(n: int, icg, mux, buf=None) -> str:
    """The block for ``n`` domains as Verilog: the controller as RTL, the gate and the mux as library cells
    (``icg``: (cell, cg_pins); ``mux``: (cell, {a, b, s}, out) from Library.find). ``buf`` (as ``find_clock_buffer``):
    one buffer at each clock input (``<PREFIX>ckbuf_<k>``), so the clock port's net, which no clock tree buffers,
    has a single load however far the pin is from the block."""
    ic, cg = icg
    mc, mp, mo = mux
    ports = ["slow", "tm", "se", "at_speed"] + [f"fast_{k}" for k in range(n)] + [f"out_{k}" for k in range(n)]
    L = [f"module sift_occ ({', '.join(ports)});",
         "  input slow, tm, se, at_speed;",
         *[f"  input fast_{k};" for k in range(n)],
         *[f"  output out_{k};" for k in range(n)],
         "  wire sel = tm & (se | ~at_speed);  // the slow clock: shift, and every capture without at_speed"]
    w = max(1, PULSES.bit_length())
    for k in range(n):
        test = f", .{cg['test'][0]}(1'b0)" if cg["test"] else ""
        fk = f"fast_{k}"
        if buf is not None:
            fk = f"fck_{k}"
            L += [f"  wire {fk};", f"  {buf[0].name} {PREFIX}ckbuf_{k} (.{buf[1]['a']}(fast_{k}), .{buf[2]}({fk}));"]
        L += [f"  reg [{SYNC - 1}:0] sync_{k};",
              f"  reg [{w - 1}:0] cnt_{k};",
              f"  always @(posedge {fk} or posedge se)",
              f"    if (se) begin sync_{k} <= 0; cnt_{k} <= 0; end",
              f"    else begin",
              f"      sync_{k} <= {{sync_{k}[{SYNC - 2}:0], 1'b1}};" if SYNC > 1 else f"      sync_{k} <= 1'b1;",
              f"      if (sync_{k}[{SYNC - 1}] && cnt_{k} != {w}'d{PULSES}) cnt_{k} <= cnt_{k} + {w}'d1;",
              f"    end",
              f"  wire en_{k} = ~tm | (sync_{k}[{SYNC - 1}] & (cnt_{k} != {w}'d{PULSES}));",
              f"  wire gclk_{k};",
              f"  {ic.name} {PREFIX}icg_{k} (.{cg['clock']}({fk}), .{cg['enable'][0]}(en_{k}){test}, "
              f".{cg['out']}(gclk_{k}));",
              f"  {mc.name} {PREFIX}mux_{k} (.{mp['a']}(gclk_{k}), .{mp['b']}(slow), .{mp['s']}(sel), .{mo}(out_{k}));"]
    L.append("endmodule")
    return "\n".join(L) + "\n"


SYNTH = """read_liberty -lib -overwrite -setattr liberty_cell {std}
read_verilog {rtl}
hierarchy -check -top sift_occ
synth -top sift_occ -flatten
opt -purge
dfflibmap -liberty {std} {du}
opt
abc -liberty {std} {du}
setundef -zero
splitnets
opt_clean -purge
{ties}
opt_clean -purge
check -assert
write_verilog -noattr -noexpr -nohex -nodec {out}
"""


def synthesize(ctx, n: int, icg, mux, std: str, dont_use, tie_hi, tie_lo, buf=None):
    """The block for ``n`` domains mapped on the library (Yosys): a sipath Module."""
    from sipath.netlist import parse_verilog
    from sipath.tools import yosys
    src, out, ys = ctx.path("sift_occ.v"), ctx.path("sift_occ_mapped.v"), ctx.path("sift_occ.ys")
    with open(src, "w") as fh:
        fh.write(rtl(n, icg, mux, buf))
    ties = []
    if tie_hi:
        ties.append(f"-hicell {tie_hi[0]} {tie_hi[1]}")
    if tie_lo:
        ties.append(f"-locell {tie_lo[0]} {tie_lo[1]}")
    with open(ys, "w") as fh:
        fh.write(SYNTH.format(std=std, rtl=src, out=out, du=" ".join(f"-dont_use {p}" for p in dont_use),
                              ties=f"hilomap -singleton {' '.join(ties)}" if ties else ""))
    yosys.script(ctx, ys, ctx.path("sift_occ.yosys.log"), ctx.path("sift_occ.yosys.out"))
    with open(out) as fh:
        return parse_verilog(fh.read(), "sift_occ")


def insert(mod, block, clocks: list[str], slow: str, tm: str, se: str, at_speed: str) -> dict:
    """``block`` (``synthesize``) merged into ``mod``: every load of each clock port's net moved to the block's
    output for it (``out_net``), the block's cells named ``sift_occ_*``. Returns the record for sift.json."""
    names = {i.name for i in mod.instances} | set(mod.wires) | set(mod.port_bits())
    for i in mod.instances:
        names.update(i.conns.values())
    outs = [out_net(c) for c in clocks]
    clash = [n for n in outs if n in names] + sorted(n for n in names if n.startswith(PREFIX))
    if clash:
        raise RuntimeError(f"sift_prep: the design already has nets or cells named like the clock control's: "
                           f"{clash[:5]}")
    for c, o in zip(clocks, outs):  # every load of the clock moves to the block's output
        for i in mod.instances:
            for p, n in i.conns.items():
                if n == c:
                    i.conns[p] = o
        mod.assigns = [(a, o if b == c else b) for a, b in mod.assigns]
        mod.wires.append(o)
    ren = {"slow": slow, "tm": tm, "se": se, "at_speed": at_speed}
    for k, (c, o) in enumerate(zip(clocks, outs)):
        ren[f"fast_{k}"], ren[f"out_{k}"] = c, o
    k = 0

    def net(n):
        nonlocal k
        if n in ren or n.startswith("1'b"):
            return ren.get(n, n)
        ren[n] = f"{PREFIX}n{k}"
        k += 1
        mod.wires.append(ren[n])
        return ren[n]

    cells, flops = [], 0
    j = 0
    for i in block.instances:
        name = i.name if i.name.startswith(PREFIX) else f"{PREFIX}{j}"
        j += not i.name.startswith(PREFIX)
        mod.inst(name, i.cell, **{p: net(n) for p, n in i.conns.items()})
        cells.append(name)
    for a, b in block.assigns:
        mod.assigns.append((net(a), net(b)))
    return {"domains": [{"clock": c, "out": o, "icg": f"{PREFIX}icg_{n}", "mux": f"{PREFIX}mux_{n}"}
                        for n, (c, o) in enumerate(zip(clocks, outs))],
            "slow": slow, "at_speed": at_speed, "pulses": PULSES, "sync": SYNC, "settle": SETTLE,
            "cells": len(cells)}


def count_flops(mod, lib) -> int:
    return sum(1 for i in mod.instances if is_occ(i.name) and (c := lib.get(i.cell)) is not None and c.is_flop)


# ------------------------------------------------------------------ the pulse test
def pulse_testbench(top: str, ports, rec: dict, tm: str, se: str, holds: dict[str, int], fast_ns: float,
                    slow_ns: float = 100.0, captures: int = 4) -> str:
    """A gate-level testbench (Icarus, the PDK's cell models) for the clock control alone: with the functional
    clock running free at ``fast_ns``, it counts the rising edges at each domain's clock (the block's mux output)
    and the narrowest high and low phase, and checks: shift (scan enable 1) passes the slow clock and nothing
    else; each fall of scan enable with at_speed 1 gives exactly ``PULSES`` pulses, whatever its phase to the
    functional clock, and none when scan enable rises again; with at_speed 0 the capture is the slow clock's
    pulse alone; with test mode 0 the functional clock passes. Prints SIFT_OCC_FAIL lines and one
    SIFT_OCC_RESULT line."""
    F, S = float(fast_ns), float(slow_ns)
    doms = rec["domains"]
    fast = {d["clock"] for d in doms}
    slow, asp = rec["slow"], rec["at_speed"]
    L = ["`timescale 1ns/1ps", f"// SiFT clock-control pulse test for {top}: {len(doms)} domain(s), functional clock "
         f"{F:g} ns, slow clock {S:g} ns.", "module sift_occ_tb;",
         "  reg sift_fast = 0, sift_slow = 0, sift_se = 1, sift_tm = 1, sift_as = 1;",
         "  integer sift_checks = 0, sift_failed = 0, sift_k;"]
    conns = []
    for p in ports:
        rng = f" [{p.lsb + p.width - 1}:{p.lsb}]" if p.width else ""
        nm = p.name if not p.width else p.name
        L.append(f"  wire{rng} {_vid(nm)};")
        conns.append(f".{_vid(nm)}({_vid(nm)})")
        if p.direction != "input":
            continue
        for b in p.bits():
            if b in fast:
                v = "sift_fast"
            elif b == slow:
                v = "sift_slow"
            elif b == se:
                v = "sift_se"
            elif b == tm:
                v = "sift_tm"
            elif b == asp:
                v = "sift_as"
            else:
                v = f"1'b{int(holds.get(b, 0))}"
            L.append(f"  assign {_vbit(b)} = {v};")
    L.append(f"  {_vid(top)} sift_dut ({', '.join(conns)});")
    L.append(f"  always #({F / 2:g}) sift_fast = ~sift_fast;")
    for k, d in enumerate(doms):
        probe = f"sift_dut.{d['mux']}.X"
        L += [f"  integer sift_n{k} = 0; realtime sift_r{k} = 0, sift_f{k} = 0, sift_w{k} = 1e9, sift_m{k} = 1e9;",
              f"  always @(posedge {probe}) begin sift_n{k} = sift_n{k} + 1;"
              f" if ($realtime - sift_f{k} < sift_w{k}) sift_w{k} = $realtime - sift_f{k}; sift_r{k} = $realtime; end",
              f"  always @(negedge {probe}) begin"
              f" if ($realtime - sift_r{k} < sift_w{k}) sift_w{k} = $realtime - sift_r{k}; sift_f{k} = $realtime; end"]
    zero = " ".join(f"sift_n{k} = 0; sift_w{k} = 1e9;" for k in range(len(doms)))  # edges keep their real times

    def check(what: str, lo: int, hi: int, width: bool = False) -> list[str]:
        out = []
        for k, d in enumerate(doms):
            cond = f"sift_n{k} < {lo} || sift_n{k} > {hi}" + (f" || sift_w{k} < {0.3 * F:g}" if width else "")
            if width:  # the narrowest phase over every check of pulse widths
                out.append(f"    if (sift_w{k} < sift_m{k}) sift_m{k} = sift_w{k};")
            out.append(f"    sift_checks = sift_checks + 1; if ({cond}) begin sift_failed = sift_failed + 1; "
                       f"$display(\"SIFT_OCC_FAIL {d['clock']}: {what}: %0d pulse(s) (want {lo}"
                       f"{'' if lo == hi else f'..{hi}'}), narrowest phase %0.3f ns\", sift_n{k}, sift_w{k}); end")
        return out
    slow_pulse = f"#({S * 0.5:g}); sift_slow = 1; #({S * 0.4:g}); sift_slow = 0; #({S * 0.1:g});"
    settle = rec.get("settle") or SETTLE
    P = int(rec.get("pulses") or PULSES)
    L += ["  initial begin", f"    #({4 * F:g});  // the controller cleared (scan enable 1)",
          f"    {zero}", "    repeat (4) begin " + slow_pulse + " end"]
    L += check("shift passes the slow clock only", 4, 4)
    L += [f"    for (sift_k = 0; sift_k < {captures}; sift_k = sift_k + 1) begin",
          f"      #({F:g} * sift_k / {captures} + {F / 7:g});  // scan enable falls at another phase each time",
          f"      {zero}", f"      sift_se = 0; #({settle * F:g});"]
    L += ["  " + x for x in check("at-speed capture", P, P, width=True)]
    L += [f"      {zero}", f"      sift_se = 1; #({4 * F:g});"]
    L += ["  " + x for x in check("scan enable rising", 0, 0)]
    L += ["    end", "    sift_as = 0;", f"    {zero}", f"    sift_se = 0; #({settle * F:g});"]
    L += check("stuck-at capture without the slow clock", 0, 0)
    L += [f"    {slow_pulse}"]
    L += check("stuck-at capture on the slow clock", 1, 1)
    L += ["    sift_se = 1; sift_as = 1; sift_tm = 0;", f"    #({F:g}); {zero}", f"    #({10 * F:g});"]
    L += check("functional clock (test mode 0)", 9, 11, width=True)
    L += [f'    $display("SIFT_OCC_WIDTH {d["clock"]} %0.3f", sift_m{k});' for k, d in enumerate(doms)]
    L += ['    $display("SIFT_OCC_RESULT checks=%0d failed=%0d", sift_checks, sift_failed);', "    $finish;",
          "  end", "endmodule"]
    return "\n".join(L) + "\n"


_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def _vid(name: str) -> str:
    return name if _SIMPLE.fullmatch(name) else "\\" + name + " "


def _vbit(bit: str) -> str:
    m = re.fullmatch(r"(.+)\[(\d+)\]", bit)
    return f"{_vid(m.group(1))}[{m.group(2)}]" if m else _vid(bit)
