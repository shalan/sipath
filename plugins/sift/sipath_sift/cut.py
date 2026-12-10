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

import fnmatch
import re
from dataclasses import dataclass, field

from sipath.liberty import parse_function

from .netgraph import Graph

_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_BIT = re.compile(r"^(.+)\[(\d+)\]$")


@dataclass
class CutMap:
    pi: list = field(default_factory=list)  # [port bit] for sift_pi_<k>
    po: list = field(default_factory=list)  # [port bit] for sift_po_<k>
    ff: list = field(default_factory=list)  # [instance] for sift_ppi_<k> / sift_ppo_<k>
    held: dict = field(default_factory=dict)  # {port bit: value}
    masked: list = field(default_factory=list)

    def to_json(self) -> dict:
        return {"pi": self.pi, "po": self.po, "ff": self.ff, "held": self.held, "masked": self.masked}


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


def build(g: Graph, ff_order: list[str], holds: dict[str, int], masks: list[str], top: str = "sift_cut") -> tuple[str, CutMap]:
    """The cut netlist text and its map. ``ff_order``: the scan flip-flops (chain order); any other flip-flop,
    latch or black box is an error (no X handling in this release)."""
    mod, lib = g.mod, g.lib
    cmap = CutMap()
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
        if c.physical:
            continue
        if c.is_latch or c.clock_gate:
            problems.append(f"{i.name}: {i.cell} is a latch or clock gate")
            continue
        if c.is_flop:
            if i.name not in order:
                problems.append(f"{i.name}: flip-flop not in a scan chain")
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
            assigns.append(f"assign sift_ppo_{k} = {_verilog_expr(parse_function(c.seq.next_state), pin_ref)};")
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
    ports = []
    for p in mod.ports:
        for b in p.bits():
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
                if any(fnmatch.fnmatchcase(b, m) or fnmatch.fnmatchcase(p.name, m) for m in masks):
                    cmap.masked.append(b)
                    continue
                k = len(cmap.po)
                cmap.po.append(b)
                ports.append(("output", f"sift_po_{k}"))
                assigns.append(f"assign sift_po_{k} = {nm.ref(b)};")
            else:
                raise ValueError(f"inout port {b}: not supported in this release")
    cmap.ff = list(ff_order)
    ports += [("input", f"sift_ppi_{k}") for k in range(len(ff_order))]
    ports += [("output", f"sift_ppo_{k}") for k in range(len(ff_order))]
    out = [f"module {top} ({', '.join(n for _, n in ports)});"]
    out += [f"  {d} {n};" for d, n in ports]
    for b, idx in sorted(buses.items()):
        out.append(f"  wire [{max(idx)}:{min(idx)}] {_ident(b)};")
    out += [f"  wire {_ident(s)};" for s in sorted(scalars)]
    out += ["  " + a for a in assigns]
    out += insts
    out.append("endmodule")
    return "\n".join(out) + "\n", cmap
