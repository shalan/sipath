"""The test view of a scanned netlist: one capture cycle as combinational logic.

Every scan flip-flop is cut: its state output becomes a pseudo-input
``sift_ppi_<k>`` and its next state a pseudo-output ``sift_ppo_<k>`` (the
flip-flop's Liberty ``next_state`` over the nets on its pins, so the scan mux
stays in the logic with scan enable held at 0). Primary inputs become
``sift_pi_<k>`` unless held by a constraint (asynchronous resets, scan enable,
clocks, ``constraints.hold``); primary outputs become ``sift_po_<k>`` unless
masked. Physical-only cells are dropped. Names are mapped back in ``CutMap``.
"""
from __future__ import annotations

from .names import any_match
import re
from dataclasses import dataclass, field

from sipath.liberty import parse_function, variables

from .jtag import SCAN_PREFIX as JTAG_SCAN
from .netgraph import LOCKUP, Graph
from .occ import is_occ

_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_BIT = re.compile(r"^(.+)\[(\d+)\]$")


@dataclass
class CutMap:
    pi: list = field(default_factory=list)  # [port bit] for sift_pi_<k>
    po: list = field(default_factory=list)  # [port bit] for sift_po_<k>
    ff: list = field(default_factory=list)  # [instance] for sift_ppi_<k> / sift_ppo_<k>
    held: dict = field(default_factory=dict)  # {port bit: value}
    masked: list = field(default_factory=list)
    mi: list = field(default_factory=list)  # [inst.pin] macro outputs cut to sift_mi_<k> (macros="cut")
    mo: list = field(default_factory=list)  # [inst.pin] macro inputs cut to sift_mo_<k>
    gated: int = 0  # flip-flops behind a clock gate (next state folded with the gate's enable)
    trailing: list = field(default_factory=list)  # [k]: flops capturing on the clock pulse's falling edge (edges)

    def to_json(self) -> dict:
        return {"pi": self.pi, "po": self.po, "ff": self.ff, "held": self.held, "masked": self.masked,
                "mi": self.mi, "mo": self.mo, "gated": self.gated, "trailing": self.trailing}


def _ident(name: str) -> str:
    return name if _SIMPLE.fullmatch(name) else "\\" + name + " "


class _Namer:
    def __init__(self, buses: set[str]):
        self.buses = buses

    def ref(self, net: str) -> str:
        if net in ("1'b0", "1'b1", "1'bx", "1'bz"):
            return net
        m = _BIT.match(net)
        if m and m.group(1) in self.buses:
            return f"{_ident(m.group(1))}[{m.group(2)}]"
        return _ident(net)


def _verilog_expr(tree, pin_ref) -> str:
    op = tree[0]
    if op == "var":
        return pin_ref(tree[1])
    if op == "const":
        return "1'b1" if tree[1] else "1'b0"
    if op == "not":
        return f"~({_verilog_expr(tree[1], pin_ref)})"
    sym = {"and": "&", "or": "|", "xor": "^"}[op]
    return "(" + f" {sym} ".join(_verilog_expr(t, pin_ref) for t in tree[1:]) + ")"


def build(g: Graph, ff_order: list[str], holds: dict[str, int], masks: list[str], top: str = "sift_cut",
          sort_ports: bool = False, async_outputs: bool = False, latches: str = "transparent",
          macros: str = "zero", edges: bool = False, clocks=()) -> tuple[str, CutMap]:
    """The cut netlist text and its map. ``ff_order``: the scan flip-flops (chain order); any other flip-flop or
    black box is an error. A flip-flop behind clock gates keeps its state unless every gate's enable (or test
    enable) is on. ``latches``: "transparent" (test mode: each latch's enable must be constant-active with
    ``holds``, its output is its data) or "state" (latches listed in ``ff_order`` are cut like flip-flops: the next
    state is the data while enabled). ``macros``: "zero" (outputs 0: blocked in test mode) or "cut" (outputs become
    inputs ``sift_mi_<k>``, inputs outputs ``sift_mo_<k>``). ``sort_ports``: primary inputs and outputs numbered in
    name order (two netlists whose ports were reordered line up). ``async_outputs``: each flop's asynchronous
    clear and preset functions as outputs ``sift_clr_<k>`` / ``sift_pre_<k>`` (constant 0 when the cell has none),
    for equivalence. ``edges``: the capture pulse as the tester applies it (clocks rise, then fall): flip-flops
    that capture on the falling edge see the rising-edge flip-flops' new state. With both kinds the logic becomes
    a module ``<top>_phase`` instantiated twice, the second with the rising-edge flops' next state as their
    state; falling-edge flops take their next state from the second. ``clocks``: the clock ports, left out of
    ``holds`` when tracing each flop's clock for its edge."""
    if edges and async_outputs:
        raise ValueError("edges and async_outputs do not go together")
    from .drc import clock_root, is_macro, propagate
    mod, lib = g.mod, g.lib
    cmap = CutMap()
    _vals = {}

    def vals():
        if "v" not in _vals:
            _vals["v"] = propagate(g, holds)
        return _vals["v"]

    def clock_vals():  # clocks held at 0 would make every clock net a constant: trace without them
        if "c" not in _vals:
            _vals["c"] = propagate(g, {p: v for p, v in holds.items() if p not in set(clocks)})
        return _vals["c"]
    macro_in: list[tuple[str, str]] = []
    has_gates = any((c := lib.get(i.cell)) is not None and c.clock_gate for i in mod.instances)
    order = {n: k for k, n in enumerate(ff_order)}
    # nets and buses to declare
    buses: dict[str, set[int]] = {}
    scalars: set[str] = set()

    def note(net: str):
        if net in ("1'b0", "1'b1", "1'bx", "1'bz"):
            return
        m = _BIT.match(net)
        if m:
            buses.setdefault(m.group(1), set()).add(int(m.group(2)))
        else:
            scalars.add(net)

    for p in mod.ports:
        for b in p.bits():
            note(b)
    for w in mod.wires:
        note(w)
    for lhs, rhs in mod.assigns:
        note(lhs)
        note(rhs)
    for i in mod.instances:
        for net in i.conns.values():
            note(net)
    scalars -= set(buses)
    nm = _Namer(set(buses))
    assigns: list[str] = []
    insts: list[str] = []
    problems: list[str] = []
    seen_ff = set()
    for i in mod.instances:
        c = lib.get(i.cell)
        if c is None:
            if i.conns:
                problems.append(f"{i.name}: {i.cell} has no Liberty view")
            continue
        if c.physical or c.clock_gate:
            continue  # a clock gate's output is a clock: folded into its flip-flops' next state
        if is_occ(i.name):  # the clock control: its outputs reach clock pins only (a clock is 0 in the view)
            for pin in c.outputs:
                if i.conns.get(pin) is not None:
                    assigns.append(f"assign {nm.ref(i.conns[pin])} = 1'b0;")
            continue
        if is_macro(c):
            for pin in c.outputs:
                net = i.conns.get(pin)
                if net is None:
                    continue
                if macros == "cut":
                    k = len(cmap.mi)
                    cmap.mi.append(f"{i.name}.{pin}")
                    assigns.append(f"assign {nm.ref(net)} = sift_mi_{k};")
                else:
                    assigns.append(f"assign {nm.ref(net)} = 1'b0;")
            macro_in += [(f"{i.name}.{pin}", i.conns[pin]) for pin in c.inputs if i.conns.get(pin) is not None]
            continue
        if c.is_latch and i.name.startswith(LOCKUP):  # on the scan path only: a wire for one capture cycle
            data = nm.ref(i.conns[c.seq.next_state.strip()]) if i.conns.get(c.seq.next_state.strip()) else "1'b0"
            for pin in c.outputs:
                net, kind = i.conns.get(pin), c.output_kind(pin)
                if net is not None and kind:
                    assigns.append(f"assign {nm.ref(net)} = {data if kind == 'q' else f'~({data})'};")
            continue
        if c.is_latch and latches == "transparent":
            def lat_ref(pin, _i=i):
                net = _i.conns.get(pin)
                if net is None:
                    raise ValueError(f"{_i.name}.{pin} is unconnected")
                return nm.ref(net)

            def lat_val(pin, _i=i):
                net = _i.conns.get(pin)
                return vals().get(g.net(net)) if net is not None else None
            from .drc import _value_of
            if _value_of(c.seq.clock, lat_val) != 1:
                problems.append(f"{i.name}: latch not transparent in test mode")
                continue
            data = _verilog_expr(parse_function(c.seq.next_state), lat_ref)
            for pin in c.outputs:
                net = i.conns.get(pin)
                kind = c.output_kind(pin)
                if net is not None and kind:
                    assigns.append(f"assign {nm.ref(net)} = {data if kind == 'q' else f'~({data})'};")
            continue
        if c.is_flop or c.is_latch:
            if i.name not in order and c.is_latch and i.name.startswith(JTAG_SCAN):
                # the chains' JTAG lockup latch: transparent while the TAP is held (TCK low)
                from .drc import _value_of
                if _value_of(c.seq.clock, lambda p, _i=i: vals().get(g.net(_i.conns[p])) if _i.conns.get(p) else None) != 1:
                    problems.append(f"{i.name}: latch not transparent in test mode")
                    continue
                d = i.conns.get(c.seq.next_state.strip())
                for pin in c.outputs:
                    net, kind = i.conns.get(pin), c.output_kind(pin)
                    if net is not None and kind and d is not None:
                        assigns.append(f"assign {nm.ref(net)} = {nm.ref(d) if kind == 'q' else f'~({nm.ref(d)})'};")
                continue
            if i.name not in order:
                held = None
                if c.is_flop:
                    from .drc import held_state
                    v = vals()
                    held = held_state(c.seq, lambda p, _i=i: v.get(g.net(_i.conns[p])) if _i.conns.get(p) else None)
                if held is None:
                    problems.append(f"{i.name}: flip-flop not in a scan chain")
                    continue
                for pin in c.outputs:  # held in clear or preset by the test constants
                    net, kind = i.conns.get(pin), c.output_kind(pin)
                    if net is not None and kind:
                        assigns.append(f"assign {nm.ref(net)} = 1'b{held if kind == 'q' else 1 - held};")
                continue
            k = order[i.name]
            seen_ff.add(i.name)
            for pin in c.outputs:
                net = i.conns.get(pin)
                if net is None:
                    continue
                kind = c.output_kind(pin)
                if kind == "q":
                    assigns.append(f"assign {nm.ref(net)} = sift_ppi_{k};")
                elif kind == "qn":
                    assigns.append(f"assign {nm.ref(net)} = ~sift_ppi_{k};")
                else:
                    problems.append(f"{i.name}.{pin}: output function {c.pins[pin].get('function')!r} not understood")

            def pin_ref(pin, _i=i, _k=k, _c=c):
                if pin == _c.seq.var:  # the flop's own state (enable flops: IQ when not enabled)
                    return f"sift_ppi_{_k}"
                if pin == _c.seq.var_n:
                    return f"(~sift_ppi_{_k})"
                net = _i.conns.get(pin)
                if net is None:
                    raise ValueError(f"{_i.name}.{pin} is unconnected")
                return nm.ref(net)
            nxt = _verilog_expr(parse_function(c.seq.next_state), pin_ref)
            if c.is_latch:
                en = _verilog_expr(parse_function(c.seq.clock), pin_ref)
                nxt = f"(({en}) ? ({nxt}) : sift_ppi_{k})"
            else:
                clk_pins = sorted(variables(parse_function(c.seq.clock)))
                gates = []
                for cp in clk_pins:
                    cn = i.conns.get(cp)
                    if cn is not None and has_gates:
                        gates += [x for x in clock_root(g, cn, vals())[3] if not is_occ(x)]
                if gates:
                    cmap.gated += 1
                    ens = []
                    for gname in gates:
                        gi = g.insts[gname]
                        cg = lib.get(gi.cell).cg_pins
                        terms = [nm.ref(gi.conns[p]) for p in cg["enable"] + cg["test"] if gi.conns.get(p) is not None]
                        ens.append("(" + (" | ".join(terms) or "1'b0") + ")")
                    nxt = f"(({' & '.join(ens)}) ? ({nxt}) : sift_ppi_{k})"
                if edges and _trailing(g, i, c, clock_vals()):
                    cmap.trailing.append(k)
            assigns.append(f"assign sift_ppo_{k} = {nxt};")
            if async_outputs:
                for name, fn in (("clr", c.seq.clear), ("pre", c.seq.preset)):
                    rhs = _verilog_expr(parse_function(fn), pin_ref) if fn else "1'b0"
                    assigns.append(f"assign sift_{name}_{k} = {rhs};")
            continue
        if any("[" in pin for pin in i.conns):
            problems.append(f"{i.name}: bus pins are not supported")
            continue
        conns = ", ".join(f".{pin}({nm.ref(net)})" for pin, net in i.conns.items())
        insts.append(f"  {i.cell} {_ident(i.name)} ({conns});")
    missing = [n for n in ff_order if n not in seen_ff]
    if missing:
        problems.append(f"{len(missing)} chain cell(s) not in the netlist, e.g. {missing[:3]}")
    if problems:
        raise ValueError("cannot build the test view: " + "; ".join(problems[:10]))
    for lhs, rhs in mod.assigns:
        assigns.append(f"assign {nm.ref(lhs)} = {nm.ref(rhs)};")
    if macros == "cut":
        for name, net in macro_in:
            cmap.mo.append(name)
            assigns.append(f"assign sift_mo_{len(cmap.mo) - 1} = {nm.ref(net)};")
    ports = []
    bits = [(p, b) for p in mod.ports for b in p.bits()]
    if sort_ports:
        bits.sort(key=lambda pb: pb[1])
    for p, b in bits:
        if p.direction == "input":
            if b in holds:
                cmap.held[b] = holds[b]
                assigns.append(f"assign {nm.ref(b)} = 1'b{holds[b]};")
            else:
                k = len(cmap.pi)
                cmap.pi.append(b)
                ports.append(("input", f"sift_pi_{k}"))
                assigns.append(f"assign {nm.ref(b)} = sift_pi_{k};")
        elif p.direction == "output":
            if any_match(b, masks) or any_match(p.name, masks):
                cmap.masked.append(b)
                continue
            k = len(cmap.po)
            cmap.po.append(b)
            ports.append(("output", f"sift_po_{k}"))
            assigns.append(f"assign sift_po_{k} = {nm.ref(b)};")
        elif not g.floating(b):  # an inout pad nothing uses is left out; one the logic uses is not supported
            raise ValueError(f"inout port {b}: not supported in this release")
    cmap.ff = list(ff_order)
    ports += [("input", f"sift_ppi_{k}") for k in range(len(ff_order))]
    ports += [("output", f"sift_ppo_{k}") for k in range(len(ff_order))]
    if async_outputs:
        ports += [("output", f"sift_{name}_{k}") for name in ("clr", "pre") for k in range(len(ff_order))]
    ports += [("input", f"sift_mi_{k}") for k in range(len(cmap.mi))]
    ports += [("output", f"sift_mo_{k}") for k in range(len(cmap.mo))]
    out = [f"module {top} ({', '.join(n for _, n in ports)});"]
    out += [f"  {d} {n};" for d, n in ports]
    for b, idx in sorted(buses.items()):
        out.append(f"  wire [{max(idx)}:{min(idx)}] {_ident(b)};")
    out += [f"  wire {_ident(s)};" for s in sorted(scalars)]
    out += ["  " + a for a in assigns]
    out += insts
    out.append("endmodule")
    if cmap.trailing and len(cmap.trailing) < len(ff_order):
        out[0] = out[0].replace(f"module {top} ", f"module {top}_phase ", 1)
        out += _two_phase(top, ports, set(cmap.trailing))
    return "\n".join(out) + "\n", cmap


def _trailing(g: Graph, inst, c, vals) -> bool:
    """Whether a flip-flop captures on the falling edge of its clock port's pulse: its Liberty clock function
    inverted, or an odd number of inversions in the clock tree."""
    from .drc import clock_root
    tree = parse_function(c.seq.clock)
    neg = tree[0] == "not"
    leaf = tree[1] if neg else tree
    if leaf[0] != "var" or inst.conns.get(leaf[1]) is None:
        return False
    root = clock_root(g, inst.conns[leaf[1]], vals)
    return neg != bool(root[2])


def _two_phase(top: str, ports: list[tuple[str, str]], trailing: set[int]) -> list[str]:
    """The wrapper: phase 1 from the loaded state; phase 2 with the rising-edge flops' next state."""
    def k_of(name):
        return int(name.rsplit("_", 1)[1])
    out = [f"module {top} ({', '.join(n for _, n in ports)});"]
    out += [f"  {d} {n};" for d, n in ports]
    ppo = [n for d, n in ports if n.startswith("sift_ppo_")]
    out += [f"  wire sift_p1_{n[5:]}, sift_p2_{n[5:]};" for n in ppo]
    p1, p2 = [], []
    for d, n in ports:
        if n.startswith("sift_ppo_"):
            p1.append(f".{n}(sift_p1_{n[5:]})")
            p2.append(f".{n}(sift_p2_{n[5:]})")
        elif n.startswith("sift_ppi_"):
            k = k_of(n)
            p1.append(f".{n}({n})")
            p2.append(f".{n}({n if k in trailing else f'sift_p1_ppo_{k}'})")
        elif d == "input":
            p1.append(f".{n}({n})")
            p2.append(f".{n}({n})")
        else:  # primary outputs are strobed before the pulse: phase 1
            p1.append(f".{n}({n})")
    out.append(f"  {top}_phase sift_p1 ({', '.join(p1)});")
    out.append(f"  {top}_phase sift_p2 ({', '.join(p2)});")
    out += [f"  assign {n} = {'sift_p2_' if k_of(n) in trailing else 'sift_p1_'}{n[5:]};" for n in ppo]
    out.append("endmodule")
    return out
