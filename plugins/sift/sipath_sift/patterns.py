"""Test patterns at the device pins, and the files that carry them: STIL for a tester, a Verilog testbench.

``model`` turns ATPG's patterns (values of the test view's pseudo inputs and
outputs) into what a tester applies and expects at the pins, per pattern:

* ``load``: one string per chain, the scan-in values in shift order (first character shifted first);
* ``pi``: the primary inputs during capture;
* ``po``: the expected outputs before the capture clock;
* ``unload``: one string per chain, the scan-out values expected while the *next* pattern is loaded.

Characters are 0, 1 and X (don't care: padding of a chain shorter than the
longest, masked or unused outputs). Inversions on a chain are already applied:
the strings are pin values.

Both writers describe the same cycles. Every cycle of period P drives the
inputs at 0, strobes the outputs at 0.4 P and pulses every clock port high
from 0.5 P to 0.9 P. A pattern is ``load_unload`` (scan enable 1, one cycle per
shift, the longest chain's length) then ``capture`` (scan enable 0, one cycle);
a last ``load_unload`` unloads the last response. Transition (launch-on-capture) patterns capture differently:
one cycle with scan enable 0 and no clock pulse, then two cycles of the at-speed period F, the clock high from
0.25 F to 0.75 F: the first pulse launches, the second captures one period F later; outputs are not compared.
With on-chip clock control (``at_speed.mode: occ``) the clock ports above are the slow shift clock; the
functional clocks are 0 in stuck-at patterns, and in transition patterns they run free at F while the
capture is a cycle with scan enable 0 followed by ``settle`` periods F in which the block makes the two
pulses itself.
Held inputs (asynchronous
resets, test mode, ``constraints.hold``) keep their value throughout; primary
inputs are 0 while shifting. Before the first pattern, ``test_setup`` gives the
held inputs their opposite value for one cycle, then their value: a reset held
active from power-up (the TAP's trst_n) has an edge a simulator sees.
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass, field


@dataclass
class Model:
    top: str
    period: float  # ns
    inputs: list  # [(port bit, role, held value or None)] role: clock|fast|se|si|pi|held|tie
    outputs: list  # [(port bit, role)] role: so|po|x
    chains: list  # [{"si", "so", "length", "cells", "inverted": [indices of inverting links]}]
    L: int
    patterns: list = field(default_factory=list)  # [{"load": [...], "pi": str, "po": str, "unload": [...]}]
    pulses: int = 1  # capture pulses: 1 (stuck-at) or 2 (launch-on-capture, at fast_period)
    fast_period: float | None = None  # ns
    kind: str = "stuck-at"
    settle: int = 0  # on-chip clock control: periods F of the free-running functional clock per capture

    @property
    def fast(self) -> list[str]:
        return [n for n, r, _ in self.inputs if r == "fast"]

    @property
    def pi(self) -> list[str]:
        return [n for n, r, _ in self.inputs if r == "pi"]

    @property
    def po(self) -> list[str]:
        """Outputs compared during capture (chain scan-outs excluded), in order; X where never compared."""
        return [n for n, r in self.outputs if r != "so"]

    @property
    def clocks(self) -> list[str]:
        return [n for n, r, _ in self.inputs if r == "clock"]

    @property
    def se(self) -> str:
        return next(n for n, r, _ in self.inputs if r == "se")


def model(g, db_: dict, pat: dict, chains: list[dict], period: float = 100.0) -> Model:
    """The pin-level patterns of ``pat`` (patterns.json) on the netlist graph ``g`` with traced ``chains``."""
    ins, outs, m = pat["inputs"], pat["outputs"], pat["map"]
    pos_in = {n: k for k, n in enumerate(ins)}
    pos_out = {n: k for k, n in enumerate(outs)}
    ff_k = {inst: k for k, inst in enumerate(m["ff"])}
    clocks = set(db_["constraints"].get("clocks") or [])
    se = db_["ports"]["se"]
    si_used = {ch["si"] for ch in chains}
    so_used = {ch["so"] for ch in chains}
    pi_k = {b: k for k, b in enumerate(m["pi"])}
    po_k = {b: k for k, b in enumerate(m["po"])}
    held = dict(m.get("held") or {})
    tdf = int(pat.get("pulses") or 1) == 2
    occ = db_.get("occ") or {}
    fast = {d["clock"] for d in occ.get("domains") or []}
    if occ:
        clocks -= fast  # the shift clock remains
        held[occ["at_speed"]] = int(tdf)
    inputs, outputs = [], []
    for p in g.mod.ports:
        for b in p.bits():
            if p.direction == "input":
                if b in fast:
                    inputs.append((b, "fast", None) if tdf else (b, "tie", 0))
                elif b in clocks:
                    inputs.append((b, "clock", None))
                elif b == se:
                    inputs.append((b, "se", None))
                elif b in si_used:
                    inputs.append((b, "si", None))
                elif b in held:
                    inputs.append((b, "held", int(held[b])))
                elif b in pi_k:
                    inputs.append((b, "pi", None))
                else:
                    inputs.append((b, "tie", 0))
            elif p.direction == "output":
                outputs.append((b, "so" if b in so_used else "po" if b in po_k else "x"))
            elif not g.floating(b):  # an inout pad nothing uses stays unconnected
                raise ValueError(f"inout port {b}: not supported")
    L = max(ch["length"] for ch in chains)
    mod = Model(g.mod.name, float(period), inputs, outputs, chains, L)
    if tdf:
        mod.pulses, mod.fast_period, mod.kind = 2, float(pat["period_ns"]), "transition"
        if occ:
            mod.settle = int(occ.get("settle") or 8)
    # inversion parity from scan-in to each cell and from each cell to scan-out
    par_in, par_out = [], []
    for ch in chains:
        inv = set(ch["inverted"])  # link j feeds cell j; link length feeds the scan-out port
        acc, pin = 0, []
        for j in range(ch["length"]):
            acc ^= j in inv
            pin.append(acc)
        total = acc ^ (ch["length"] in inv)
        par_in.append(pin)
        par_out.append([total ^ pin[j] for j in range(ch["length"])])
    pis, pos = mod.pi, mod.po
    for bits, resp in zip(pat["patterns"], pat["responses"]):
        loads, unloads = [], []
        for c, ch in enumerate(chains):
            n = ch["length"]
            ld, ul = ["X"] * L, ["X"] * L
            for j, inst in enumerate(ch["cells"]):
                k = ff_k[inst]
                ld[L - 1 - j] = str(int(bits[pos_in[f"sift_ppi_{k}"]]) ^ par_in[c][j])  # last shift lands in cell 0
                ul[n - 1 - j] = str(int(resp[pos_out[f"sift_ppo_{k}"]]) ^ par_out[c][j])  # last cell comes out first
            loads.append("".join(ld))
            unloads.append("".join(ul))
        pi = "".join(bits[pos_in[f"sift_pi_{pi_k[b]}"]] for b in pis)
        po = "".join(resp[pos_out[f"sift_po_{po_k[b]}"]] if b in po_k else "X" for b in pos)
        mod.patterns.append({"load": loads, "pi": pi, "po": po, "unload": unloads})
    return mod


# ------------------------------------------------------------------ STIL
def _q(name: str) -> str:
    return '"' + name.replace('"', "") + '"'


def _group(names: list[str]) -> str:
    return "'" + " + ".join(_q(n) for n in names) + "'"


def stil(mod: Model, title: str = "", date: str | None = None) -> str:
    """IEEE 1450-1999 STIL of the model: signals, scan chains, one waveform table, the load_unload and capture
    procedures, and one Call pair per pattern."""
    P = mod.period
    t = lambda f: f"'{P * f:g}ns'"  # noqa: E731
    ins = [n for n, _, _ in mod.inputs]
    outs = [n for n, _ in mod.outputs]
    si = [ch["si"] for ch in mod.chains]
    so = [ch["so"] for ch in mod.chains]
    clocks = mod.clocks
    fast = mod.fast
    data_in = [n for n in ins if n not in clocks and n not in fast]
    pis, pos = mod.pi, mod.po
    fixed = [(n, v) for n, r, v in mod.inputs if r in ("held", "tie")]
    date = date or datetime.date.today().isoformat()
    L = []
    L += ["STIL 1.0;", "", "Header {", f'  Title "{title or mod.top} {mod.kind} scan patterns";', f'  Date "{date}";',
          '  Source "SiFT (sipath_sift)";',
          f'  History {{ Ann {{* {len(mod.patterns)} patterns, {len(mod.chains)} chain(s), longest {mod.L} *}} }}',
          "}", "", "Signals {"]
    for n, r, _ in mod.inputs:
        L.append(f"  {_q(n)} In" + (" { ScanIn; }" if r == "si" else ";"))
    for n, r in mod.outputs:
        L.append(f"  {_q(n)} Out" + (" { ScanOut; }" if r == "so" else ";"))
    L += ["}", "", "SignalGroups {", f"  \"_in\" = {_group(data_in)};", f"  \"_out\" = {_group(outs)};"]
    if clocks:
        L.append(f"  \"_clk\" = {_group(clocks)};")
    if fast:
        L.append(f"  \"_fast\" = {_group(fast)};")
    if pis:
        L.append(f"  \"_pi\" = {_group(pis)};")
    if pos:
        L.append(f"  \"_po\" = {_group(pos)};")
    L += [f"  \"_si\" = {_group(si)} {{ ScanIn; }}", f"  \"_so\" = {_group(so)} {{ ScanOut; }}", "}", "",
          "ScanStructures {"]
    for k, ch in enumerate(mod.chains):
        cells = []
        for j, c in enumerate(ch["cells"]):
            if j in ch["inverted"]:
                cells.append("!")
            cells.append(_q(c))
        L += [f"  ScanChain \"chain{k}\" {{", f"    ScanLength {ch['length']};", f"    ScanIn {_q(ch['si'])};",
              f"    ScanOut {_q(ch['so'])};", f"    ScanInversion {len(ch['inverted']) % 2};"]
        if clocks:
            L.append(f"    ScanMasterClock {' '.join(_q(c) for c in clocks)};")
        for a in range(0, len(cells), 8):
            L.append(("    ScanCells " if a == 0 else "      ") + " ".join(cells[a:a + 8])
                     + (";" if a + 8 >= len(cells) else ""))
        L.append("  }")
    L += ["}", "", "Timing {", '  WaveformTable "_wft" {', f"    Period {t(1)};", "    Waveforms {",
          f'      "_in" {{ 01 {{ {t(0)} D/U; }} }}', f'      "_out" {{ LHX {{ {t(0)} X; {t(0.4)} L/H/X; {t(0.5)} X; }} }}']
    if clocks:
        L.append(f'      "_clk" {{ 0P {{ {t(0)} D; {t(0.5)} D/U; {t(0.9)} D; }} }}')
    if fast:
        L.append(f'      "_fast" {{ 0 {{ {t(0)} D; }} }}')
    L += ["    }", "  }"]
    if mod.pulses == 2:  # launch and capture at speed
        Fp = mod.fast_period
        tf = lambda f: f"'{Fp * f:g}ns'"  # noqa: E731
        L += ['  WaveformTable "_wft_fast" {', f"    Period {tf(1)};", "    Waveforms {",
              f'      "_in" {{ 01 {{ {tf(0)} D/U; }} }}', f'      "_out" {{ X {{ {tf(0)} X; }} }}']
        if clocks:
            L.append(f'      "_clk" {{ 0P {{ {tf(0)} D; {tf(0.25)} D/U; {tf(0.75)} D; }} }}')
        if fast:
            L.append(f'      "_fast" {{ 0P {{ {tf(0)} D; {tf(0.25)} D/U; {tf(0.75)} D; }} }}')
        L += ["    }", "  }"]
    L += ["}", "", 'PatternBurst "_burst" { PatList { "_patterns"; } }', "",
          'PatternExec { PatternBurst "_burst"; }', "", "Procedures {", '  "load_unload" {', '    W "_wft";']
    shift_v = [f'"{mod.se}" = 1;'] + [f"{_q(n)} = {v};" for n, v in fixed]
    shift_v += ([f'"_pi" = {"0" * len(pis)};'] if pis else []) + ([f'"_po" = {"X" * len(pos)};'] if pos else [])
    shift_v += ['"_clk" = ' + "P" * len(clocks) + ";"] if clocks else []
    shift_v += ['"_fast" = ' + "0" * len(fast) + ";"] if fast else []
    scan_v = [f"{_q(x)} = #;" for x in si + so]  # one scan data stream per scan-in and scan-out pin
    L += ["    Shift { V { " + " ".join(shift_v + scan_v) + " } }", "  }", '  "capture" {',
          '    W "_wft";']
    cap_v = [f'"{mod.se}" = 0;'] + [f"{_q(n)} = {v};" for n, v in fixed]
    cap_v += ['"_si" = ' + "0" * len(si) + ";", '"_so" = ' + "X" * len(so) + ";"]
    cap_v += ([f'"_pi" = \\r{len(pis)} #;'] if pis else []) + ([f'"_po" = \\r{len(pos)} #;'] if pos else [])
    if mod.pulses == 2 and fast:  # scan enable falls; the clock control makes the pulses from the functional clock
        cap_v += ['"_clk" = ' + "0" * len(clocks) + ";"] if clocks else []
        cap_v += ['"_fast" = ' + "0" * len(fast) + ";"]
        L += ["    V { " + " ".join(cap_v) + " }", '    W "_wft_fast";',
              f'    Loop {mod.settle} {{ V {{ "_fast" = ' + "P" * len(fast) + "; } }", "  }", "}", ""]
    elif mod.pulses == 2:  # a cycle without a pulse for scan enable to settle, then launch and capture at speed
        cap_v += ['"_clk" = ' + "0" * len(clocks) + ";"] if clocks else []
        L += ["    V { " + " ".join(cap_v) + " }", '    W "_wft_fast";']
        L += ['    V { "_clk" = ' + "P" * len(clocks) + "; }"] * 2 if clocks else []
        L += ["  }", "}", ""]
    else:
        cap_v += ['"_clk" = ' + "P" * len(clocks) + ";"] if clocks else []
        L += ["    V { " + " ".join(cap_v) + " }", "  }", "}", ""]
    setup = [f'"{mod.se}" = 0;'] + ([f'"_pi" = {"0" * len(pis)};'] if pis else [])
    setup += ['"_si" = ' + "0" * len(si) + ";", '"_so" = ' + "X" * len(so) + ";"]
    setup += ([f'"_po" = {"X" * len(pos)};'] if pos else []) + (['"_clk" = ' + "0" * len(clocks) + ";"] if clocks else [])
    setup += ['"_fast" = ' + "0" * len(fast) + ";"] if fast else []
    L += ["MacroDefs {", '  "test_setup" {', '    W "_wft";',
          "    V { " + " ".join(setup + [f"{_q(n)} = {1 - int(v)};" for n, v in fixed]) + " }",
          "    V { " + " ".join(f"{_q(n)} = {v};" for n, v in fixed) + " }" if fixed else "", "  }", "}", ""]
    L += ['Pattern "_patterns" {', '  W "_wft";', '  "setup": Macro "test_setup";']

    def scan(pins: list[str], strings: list[str], out: bool) -> str:
        # one data stream per scan pin, first character shifted first
        return " ".join(f"{_q(pin)} = " + (s.replace("0", "L").replace("1", "H") if out else s.replace("X", "0"))
                        + ";" for pin, s in zip(pins, strings))
    prev = None
    for p, pt in enumerate(mod.patterns + [None]):
        calls = []
        if pt is not None:
            calls.append(scan(si, pt["load"], False))
        if prev is not None:
            calls.append(scan(so, prev["unload"], True))
        label = f'  "pattern {p}": ' if pt is not None else '  "unload": '
        L.append(label + 'Call "load_unload" { ' + " ".join(calls) + " }")
        if pt is not None:
            cv = ([f'"_pi" = {pt["pi"]};'] if pis else [])
            cv += ([f'"_po" = {pt["po"].replace("0", "L").replace("1", "H")};'] if pos else [])
            L.append('    Call "capture" { ' + " ".join(cv) + " }")
        prev = pt
    L += ["}", ""]
    return "\n".join(L)


# ------------------------------------------------------------------ testbench
def mem_files(mod: Model) -> dict[str, str]:
    """$readmemb data for ``testbench``: load (X as 0), unload with its care mask, pi, po with its care mask; one
    word per pattern and chain (load, unload) or per pattern (pi, po), first character the most significant bit."""
    def val(s):
        return s.replace("X", "0")

    def care(s):
        return "".join("0" if ch == "X" else "1" for ch in s)
    nc = len(mod.chains)
    f = {"load": [], "unload": [], "ucare": [], "pi": [], "po": [], "pocare": []}
    for pt in mod.patterns:
        for c in range(nc):
            f["load"].append(val(pt["load"][c]))
            f["unload"].append(val(pt["unload"][c]))
            f["ucare"].append(care(pt["unload"][c]))
        f["pi"].append(pt["pi"] or "0")
        f["po"].append(val(pt["po"]) or "0")
        f["pocare"].append(care(pt["po"]) or "0")
    return {k: "\n".join(v) + "\n" for k, v in f.items()}


def _ref(bit: str) -> str:
    import re
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*(\[\d+\])?", bit):
        return bit
    return "\\" + bit + " "


def testbench(mod: Model, g) -> str:
    """A self-checking Verilog testbench applying the model's cycles to ``mod.top`` (any Verilog simulator):
    ``+sift_dir=<data directory>`` (default .), ``+sift_start=<first pattern>`` (default 0), ``+sift_np=<patterns>`` (default
    all from sift_start). Prints SIFT_FAIL lines and one SIFT_RESULT line."""
    P = mod.period
    nc, L, n = len(mod.chains), mod.L, len(mod.patterns)
    pis, pos = mod.pi, mod.po
    npi, npo = max(len(pis), 1), max(len(pos), 1)
    t4, t1 = f"{P * 0.4:g}", f"{P * 0.1:g}"
    out = ["`timescale 1ns/1ps", "`default_nettype wire",
           f"// SiFT pattern testbench for {mod.top}: {n} patterns, {nc} chain(s), {L} shifts per load.",
           f"// Each cycle ({P:g} ns): inputs at 0, outputs strobed at {P * 0.4:g} ns, clocks high from "
           f"{P * 0.5:g} to {P * 0.9:g} ns.",
           *([f"// {mod.kind}: capture is a cycle without a pulse, then launch and capture pulses {mod.fast_period:g} ns "
              "apart (clock high for half of it)."] if mod.pulses == 2 and not mod.fast else []),
           *([f"// {mod.kind} with on-chip clock control: the functional clock runs free at {mod.fast_period:g} ns; "
              f"capture is scan enable 0 for {P * 0.6:g} + {mod.settle} x {mod.fast_period:g} ns, the clock control "
              "pulsing twice."] if mod.fast else []),
           "// Icarus: iverilog -g2012 sift_tb.v <netlist> <cell models>; vvp a.out +dir=data [+start=N +np=M]",
           "// With Verilator use --binary --timing -fno-life -fno-life-post (5.032 loses the mismatch count without)",
           "module sift_tb;"]
    for port in g.mod.ports:
        rng = f" [{port.lsb + port.width - 1}:{port.lsb}]" if port.width else ""
        out.append(f"  wire{rng} {_ref(port.name) if not port.width else port.name};")
    out += ["  reg sift_clk_r = 0, sift_fast_r = 0, sift_se_r = 1, sift_setup_r = 1;", f"  reg [{nc - 1}:0] sift_si_r = 0;", f"  reg [{npi - 1}:0] sift_piv = 0;",
            f"  reg [{L - 1}:0] sift_load_mem [0:{n * nc - 1}];", f"  reg [{L - 1}:0] sift_unload_mem [0:{n * nc - 1}];",
            f"  reg [{L - 1}:0] sift_ucare_mem [0:{n * nc - 1}];", f"  reg [{npi - 1}:0] sift_pi_mem [0:{n - 1}];",
            f"  reg [{npo - 1}:0] sift_po_mem [0:{n - 1}];", f"  reg [{npo - 1}:0] sift_pocare_mem [0:{n - 1}];"]
    sis = [ch["si"] for ch in mod.chains]
    for b, role, v in mod.inputs:
        if role == "clock":
            out.append(f"  assign {_ref(b)} = sift_clk_r;")
        elif role == "fast":  # free-running functional clock: the clock control makes the pulses from it
            out.append(f"  assign {_ref(b)} = sift_fast_r;")
        elif role == "se":
            out.append(f"  assign {_ref(b)} = sift_se_r;")
        elif role == "si":
            out.append(f"  assign {_ref(b)} = sift_si_r[{sis.index(b)}];")
        elif role == "pi":
            out.append(f"  assign {_ref(b)} = sift_piv[{npi - 1 - pis.index(b)}];")
        else:  # held: the opposite value during the setup cycle
            out.append(f"  assign {_ref(b)} = sift_setup_r ? 1'b{1 - int(v)} : 1'b{v};")
    sift_pov = ", ".join(_ref(b) for b in pos) if pos else "1'b0"
    sift_sov = ", ".join(_ref(ch["so"]) for ch in reversed(mod.chains))
    out += [f"  wire [{npo - 1}:0] sift_pov = {{{sift_pov}}};", f"  wire [{nc - 1}:0] sift_sov = {{{sift_sov}}};"]
    conns = ", ".join(f".{_ref(pt.name) if not pt.width else pt.name}({_ref(pt.name) if not pt.width else pt.name})"
                      for pt in g.mod.ports)
    out.append(f"  {_ref(mod.top)} sift_dut ({conns});")
    out.append(f"""
  integer sift_np, sift_start, sift_last, sift_p, sift_t, sift_c, sift_fails, sift_mism, sift_bad;
  reg sift_pof;
  reg [8*512-1:0] sift_dir;
{{fast_always}}  task sift_cycle_clock; begin #({t1}); sift_clk_r = 1; #({t4}); sift_clk_r = 0; #({t1}); end endtask
  task sift_fast_pulse; begin #({(mod.fast_period or P) * 0.25:g}); sift_clk_r = 1; #({(mod.fast_period or P) * 0.5:g}); sift_clk_r = 0; #({(mod.fast_period or P) * 0.25:g}); end endtask
  initial begin
    if (!$value$plusargs("dir=%s", sift_dir)) sift_dir = ".";
    if (!$value$plusargs("start=%d", sift_start)) sift_start = 0;
    if (!$value$plusargs("np=%d", sift_np)) sift_np = {n} - sift_start;
    sift_last = sift_start + sift_np;
    $readmemb({{sift_dir, "/load.mem"}}, sift_load_mem);
    $readmemb({{sift_dir, "/unload.mem"}}, sift_unload_mem);
    $readmemb({{sift_dir, "/ucare.mem"}}, sift_ucare_mem);
    $readmemb({{sift_dir, "/pi.mem"}}, sift_pi_mem);
    $readmemb({{sift_dir, "/po.mem"}}, sift_po_mem);
    $readmemb({{sift_dir, "/pocare.mem"}}, sift_pocare_mem);
    sift_fails = 0; sift_mism = 0; sift_pof = 0;
    sift_se_r = 0; #({P:g}); sift_setup_r = 0; #({P:g});  // test_setup
    for (sift_p = sift_start; sift_p <= sift_last; sift_p = sift_p + 1) begin
      sift_bad = 0;
      // load_unload: load pattern sift_p, unload the response of pattern sift_p-1
      sift_se_r = 1; sift_piv = 0;
      for (sift_t = 0; sift_t < {L}; sift_t = sift_t + 1) begin
        for (sift_c = 0; sift_c < {nc}; sift_c = sift_c + 1)
          sift_si_r[sift_c] = (sift_p < sift_last) ? sift_load_mem[sift_p*{nc}+sift_c][{L - 1}-sift_t] : 1'b0;
        #({t4});
        if (sift_p > sift_start) for (sift_c = 0; sift_c < {nc}; sift_c = sift_c + 1)
          if (sift_ucare_mem[(sift_p-1)*{nc}+sift_c][{L - 1}-sift_t] && sift_sov[sift_c] !== sift_unload_mem[(sift_p-1)*{nc}+sift_c][{L - 1}-sift_t]) begin
            if (sift_bad < 4) $display("SIFT_FAIL pattern=%0d chain=%0d shift=%0d got=%b want=%b", sift_p-1, sift_c, sift_t, sift_sov[sift_c],
                                  sift_unload_mem[(sift_p-1)*{nc}+sift_c][{L - 1}-sift_t]);
            sift_bad = sift_bad + 1; sift_mism = sift_mism + 1;
          end
        sift_cycle_clock;
      end
      if (sift_p > sift_start && (sift_bad || sift_pof)) sift_fails = sift_fails + 1;
      if (sift_p < sift_last) begin
        // capture
        sift_se_r = 0; sift_si_r = 0; sift_piv = sift_pi_mem[sift_p]; #({t4});
        sift_pof = 0;
        if (((sift_pov ^ sift_po_mem[sift_p]) & sift_pocare_mem[sift_p]) !== {npo}'b0) begin
          $display("SIFT_FAIL pattern=%0d outputs got=%b want=%b care=%b", sift_p, sift_pov, sift_po_mem[sift_p], sift_pocare_mem[sift_p]);
          sift_mism = sift_mism + 1; sift_pof = 1;
        end
{{CAPTURE}}
      end
    end
    $display("SIFT_RESULT patterns=%0d failed=%0d mismatches=%0d", sift_np, sift_fails, sift_mism);
    $finish;
  end
endmodule
""")
    if mod.fast:
        cap = f"        #({P * 0.6:g}); #({mod.settle * mod.fast_period:g});  // the clock control's launch and capture"
    elif mod.pulses == 2:
        cap = "        #({rest}); sift_fast_pulse; sift_fast_pulse;  // launch, capture".format(rest=f"{P * 0.6:g}")
    else:
        cap = "        sift_cycle_clock;"
    out[-1] = out[-1].replace("{CAPTURE}", cap)
    half = (mod.fast_period or P) / 2
    out[-1] = out[-1].replace("{fast_always}", f"  always #({half:g}) sift_fast_r = ~sift_fast_r;\n" if mod.fast else "")
    return "\n".join(out)
