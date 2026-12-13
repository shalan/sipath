"""Equivalence of the final netlist with test inputs at their functional values and the netlist before DFT.

Both netlists are cut at every flip-flop and latch, matched by instance name
(scan replacement keeps names; placement and routing repairs do not rename
flip-flops), and at every macro (its outputs become inputs, its inputs
outputs). A flip-flop behind a clock gate has the gate's enable folded into its
next state. With test mode at 0, the test-mode logic sift_prep adds is
transparent, so it is checked like the rest. Yosys then proves, output by output, that each flip-flop's next
state, asynchronous clear and preset, and each primary output are the same
function of the primary inputs and the flip-flops' states, with scan enable
and the scan-in ports held at 0 and the scan-out ports left out. Clocks are
compared structurally: each flip-flop's clock pin must trace back, through
buffers, inverters and the same clock gates, to the same port with the same
polarity.

That is register correspondence, so it proves sequential equivalence from
any common state; it is exact for what DFT and layout repair are allowed to
change, and it fails on a flip-flop that was added, removed or renamed.
"""
from __future__ import annotations

import os
import re

from sipath.liberty import parse_function, variables

from .cut import build
from .jtag import PREFIX as JTAG
from .netgraph import LOCKUP, Graph
from .occ import is_occ

SCRIPT = """read_liberty -ignore_miss_func {lib}
read_verilog -noblackbox {gold}
read_verilog -noblackbox {gate}
hierarchy -check
flatten sift_gold sift_gate
proc
opt_clean
equiv_make sift_gold sift_gate sift_equiv
hierarchy -top sift_equiv
equiv_simple
equiv_status -assert
"""

# fallback when same-named internal nets differ (a repair reused a name): outputs only, one SAT problem
MITER = """read_liberty -ignore_miss_func {lib}
read_verilog -noblackbox {gold}
read_verilog -noblackbox {gate}
hierarchy -check
flatten sift_gold sift_gate
proc
opt_clean
miter -equiv -flatten -make_assert -make_outputs sift_gold sift_gate sift_miter
hierarchy -top sift_miter
sat -verify -prove-asserts -show-ports -timeout {timeout} sift_miter
"""

UNPROVEN = re.compile(r"Unproven \$equiv .*?: (\S+) (\S+)")


def flops(g: Graph) -> list[str]:
    """Flip-flops and latches: the state elements both netlists are cut at (not SiFT's lockup latches, on the scan
    path only, nor the TAP's flops, constant while trst_n holds it in reset)."""
    return sorted(i.name for i in g.mod.instances if (c := g.lib.get(i.cell)) is not None and c.seq is not None
                  and not i.name.startswith((LOCKUP, JTAG)) and not is_occ(i.name))


SPLIT_GATE = re.compile(r"splitgate_(.+)_\d+")  # OpenROAD's clone of a clock gate (CTS)


def _gate_name(name: str) -> str:
    """A clock gate's name, a clone under its original's (its enable is still proven with the next state)."""
    m = SPLIT_GATE.fullmatch(name)
    return m.group(1) if m else name


def clock_sources(g: Graph, names: list[str], holds: dict[str, int] | None = None) -> dict[str, str]:
    """{flop: its clocked_on expression with each pin replaced by where it comes from with ``holds`` applied
    (a port, a constant, a cell output), through buffers, inverters, cells that reduce to them (a test clock mux
    with test mode 0) and clock gates (named: ``clk@cg``), '!' for an odd number of inversions}. Latches are left
    out (their enable is compared as logic)."""
    from .drc import _Fns, clock_root, propagate
    fns = _Fns(g.lib)
    vals = propagate(g, holds or {}, fns)
    out = {}
    for name in names:
        i = g.insts[name]
        c = g.lib.get(i.cell)
        if not c.is_flop:
            continue
        expr = c.seq.clock
        for pin in sorted(variables(parse_function(expr)), key=len, reverse=True):
            net = i.conns.get(pin)
            kind, what, inv, gates = clock_root(g, net, vals, fns) if net else ("undriven", None, False, [])
            if kind == "port":
                w = what
            elif kind == "const":
                w = f"const{what}"
            elif kind == "cell":
                w = f"{what.inst}.{what.pin}"  # a divider or other logic
            else:
                w = "undriven"
            # SiFT's clock control is a clock buffer in function: its gate open (enable 1 with test mode 0)
            gates = [x for x in gates if not (is_occ(x) and _open(g, x, vals))]
            w += "".join(f"@{_gate_name(x)}" for x in gates)
            expr = re.sub(rf"\b{re.escape(pin)}\b", ("!" if inv else "") + w, expr)
        out[name] = expr
    return out


def _open(g: Graph, gate: str, vals: dict) -> bool:
    i = g.insts[gate]
    cg = g.lib.get(i.cell).cg_pins
    return any(vals.get(g.net(i.conns[p])) == 1 for p in cg["enable"] + cg["test"] if i.conns.get(p) is not None)


def prepare(gold: Graph, gate: Graph, gate_holds: dict[str, int], gate_masks: list[str]) -> dict:
    """Both cut netlists and what can be decided without a solver: flip-flops on one side only, ports that
    differ, clocks that differ."""
    f0, f1 = flops(gold), flops(gate)
    only_gold, only_gate = sorted(set(f0) - set(f1)), sorted(set(f1) - set(f0))
    res = {"flops": len(f0), "only_before": only_gold[:20], "only_after": only_gate[:20], "problems": []}
    if only_gold or only_gate:
        res["problems"].append(f"flip-flops differ: {len(only_gold)} only before DFT (e.g. {only_gold[:3]}), "
                               f"{len(only_gate)} only after (e.g. {only_gate[:3]})")
        return res
    kw = dict(sort_ports=True, async_outputs=True, latches="state", macros="cut")
    # pins the gate holds or masks that exist before DFT but did nothing there (TAP pins on a harness's pads):
    # the same on both sides. An input nothing used is held; an output (TDO, its enable) drove a constant
    gold_holds = {b: v for b, v in gate_holds.items() if b in gold.port_dir and gold.floating(b)}
    gold_masks = [b for b in gate_masks if gold.port_dir.get(b) == "output"]
    t0, m0 = build(gold, f0, gold_holds, gold_masks, top="sift_gold", **kw)
    t1, m1 = build(gate, f0, gate_holds, gate_masks, top="sift_gate", **kw)
    if m0.pi != m1.pi:
        res["problems"].append(f"inputs differ: {sorted(set(m0.pi) ^ set(m1.pi))[:6]}")
    if m0.po != m1.po:
        res["problems"].append(f"outputs differ: {sorted(set(m0.po) ^ set(m1.po))[:6]}")
    if m0.mi != m1.mi or m0.mo != m1.mo:
        res["problems"].append(f"macro pins differ: {sorted(set(m0.mi + m0.mo) ^ set(m1.mi + m1.mo))[:6]}")
    c0, c1 = clock_sources(gold, f0), clock_sources(gate, f0, gate_holds)
    bad = [n for n in c0 if c0[n] != c1.get(n)]
    if bad:
        res["problems"].append(f"{len(bad)} flip-flop clock(s) differ, e.g. {bad[0]}: {c0[bad[0]]} before, "
                               f"{c1[bad[0]]} after")
    res["clocks"] = sorted(set(c1.values()))
    res["texts"] = (t0, t1)
    res["map"] = {"pi": m0.pi, "po": m0.po, "ff": f0, "mi": m0.mi, "mo": m0.mo}
    return res


def name_of(cut_net: str, cmap: dict) -> str:
    """A cut port's design name (sift_ppo_12 -> the flop's next state, ...)."""
    m = re.match(r"\\?sift_(pi|po|ppi|ppo|clr|pre|mi|mo)_(\d+)", cut_net.split("_gold")[0].split("_gate")[0])
    if not m:
        return cut_net
    kind, k = m.group(1), int(m.group(2))
    if kind in ("pi", "po"):
        return cmap[kind][k]
    if kind in ("mi", "mo"):
        return cmap[kind][k] + (" (macro output)" if kind == "mi" else " (macro input)")
    what = {"ppi": "state", "ppo": "next state", "clr": "clear", "pre": "preset"}[kind]
    return f"{cmap['ff'][k]} {what}"


def run(ctx, gold_path: str, gate_path: str, top: str, lib, std_liberty: str, gate_holds: dict[str, int],
        gate_masks: list[str], prefix: str = "sift_equiv", timeout: int = 600) -> dict:
    """The comparison, Yosys run through sipath's tool runner; {'pass', 'reason', ...}."""
    from sipath.tools import yosys
    gold, gate = Graph.read(gold_path, top, lib), Graph.read(gate_path, top, lib)
    res = prepare(gold, gate, gate_holds, gate_masks)
    texts = res.pop("texts", None)
    if res["problems"]:
        return {"pass": False, "reason": "; ".join(res["problems"]), **res}
    paths = {k: ctx.path(f"{prefix}_{k}.v") for k in ("gold", "gate")}
    for k, t in zip(("gold", "gate"), texts):
        with open(paths[k], "w") as fh:
            fh.write(t)
    ys, log = ctx.path(f"{prefix}.ys"), ctx.path(f"{prefix}.log")
    with open(ys, "w") as fh:
        fh.write(SCRIPT.format(lib=std_liberty, **paths))
    try:
        yosys.script(ctx, ys, log, ctx.path(f"{prefix}.out"), timeout=timeout)
        return {"pass": True, "method": "paired nets (equiv_simple)", **_brief(res)}
    except Exception:  # noqa: BLE001  unproven pairs: decide on the outputs alone
        unproven = UNPROVEN.findall(_read(log))
    ys2, log2 = ctx.path(f"{prefix}_miter.ys"), ctx.path(f"{prefix}_miter.log")
    with open(ys2, "w") as fh:
        fh.write(MITER.format(lib=std_liberty, timeout=timeout, **paths))
    try:
        yosys.script(ctx, ys2, log2, ctx.path(f"{prefix}_miter.out"), timeout=timeout + 60)
    except Exception:  # noqa: BLE001
        pass
    text = _read(log2)
    if "SAT proof finished - no model found: SUCCESS" in text:
        return {"pass": True, "method": "outputs (miter)", "internal_names_differing": len(unproven), **_brief(res)}
    if "timeout" in text.lower() and "model found" not in text:
        return {"pass": False, "inconclusive": True, "reason": f"the miter timed out after {timeout} s", **_brief(res)}
    diff = [name_of(n, res["map"]) for n in differing(text)]
    return {"pass": False, "reason": "the final netlist differs from the netlist before DFT"
            + (f" at {diff[:5]}" if diff else "") + f" (counterexample: {log2})", "log": log2,
            "differing": diff[:50], **_brief(res)}


ROW = re.compile(r"^\s+\\(gold|gate)_(sift_\w+)\s+\S+\s+\S+\s+([01xz]+)\s*$", re.M)


def differing(sat_log: str) -> list[str]:
    """The cut outputs whose gold and gate values differ in the counterexample ``sat -show-ports`` printed."""
    vals: dict[str, dict[str, str]] = {}
    for side, name, bits in ROW.findall(sat_log):
        vals.setdefault(name, {})[side] = bits
    return sorted(n for n, v in vals.items() if len(v) == 2 and v["gold"] != v["gate"])


def _brief(res: dict) -> dict:
    return {k: res[k] for k in ("flops", "clocks") if k in res}


def _read(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    with open(path, errors="replace") as fh:
        return fh.read()
