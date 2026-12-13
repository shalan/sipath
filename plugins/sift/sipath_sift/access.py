"""The access view: with ``access: jtag`` the test ports (scan enable, scan-in and scan-out per chain, test mode;
with clock controls their slow clock and at-speed select)
are internal nets of the chip, driven by the TAP's hookup (sift_stitch, sift_prep), because the design may have no
pins to spare (a harness's wrapper has a fixed pin list). SiFT's analyses (design rules, test view and ATPG,
equivalence, chain tracing, the direct pattern replay, test-mode timing) work on ports. The access view is the
netlist with each such net cut from its driver and made a port again (and each scan-out net given an output
port): the design as the analyses know it from ``access: direct``. The JTAG replay in sift_replay runs on the
netlist itself, so the hookup is checked there, through the TAP pins alone.
"""
from __future__ import annotations

import os

from sipath.netlist import parse_verilog

from . import edit

CUT = "sift_cut_"


def virtual(db_: dict | None) -> bool:
    """Whether the test ports are internal nets (access: jtag)."""
    return bool(((db_ or {}).get("ports") or {}).get("virtual"))


def port_nets(db_: dict) -> tuple[list[str], list[str], dict[str, str], dict]:
    """(inputs, outputs, nets, pins): the virtual test ports; the net each is on when that is another name (a
    scan-out on its last flop's output net: sift_stitch records them); and the pins each stands for (sift_prep
    records test mode's loads, sift_stitch the scan enable's and scan-ins' and each scan-out's driver): placement
    and timing repair may remove or move the hookup's buffers, the cells' pins stay."""
    pt = db_["ports"]
    ins = [pt["se"], *pt["si"]] + ([pt["tm"]] if pt.get("tm") else [])
    ins += [pt[k] for k in ("shift_clock", "at_speed") if pt.get(k)]  # the clock controls' (at_speed.mode occ)
    hook = (db_.get("stitch") or {}).get("jtag_scan") or {}
    nets = hook.get("nets") or {}
    pins = {**(pt.get("pins") or {}), **(hook.get("pins") or {})}
    return ins, list(pt["so"]), {p: n for p, n in nets.items() if n != p}, pins


def sinks(g, net: str) -> list[list[str]]:
    """The cell input pins ``net`` reaches through buffers: [[instance, pin], ...]."""
    out, seen, todo = [], set(), [g.net(net)]
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        for ld in g.loads.get(n) or []:
            if not ld.inst:
                continue
            c = g.cell(ld.inst)
            if c is not None and c.is_buffer:
                todo += [g.pin_net(ld.inst, o) for o in c.outputs if g.pin_net(ld.inst, o)]
            else:
                out.append([ld.inst, ld.pin])
    return sorted(out)


def roots(g, pins: list[list[str]]) -> tuple[set[str], list[list[str]]]:
    """Where ``pins`` (cell inputs) begin: (nets, pins). From each pin up through buffers while the net above
    feeds only these pins (through buffers): the buffer trees repair built stay below the cut, so the analyses
    time them. A pin on a net that also feeds other logic (test mode's loads on the TAP's select once the
    buffer between them is gone) is returned itself: that net is not cut."""
    rec = {tuple(x) for x in pins}

    def covered(net):
        s = sinks(g, net)
        return bool(s) and all(tuple(x) in rec for x in s)
    out, alone = set(), []
    for inst, pin in pins:
        n = g.pin_net(inst, pin)
        if not covered(n):
            alone.append([inst, pin])
            continue
        for _ in range(64):
            drv = [d for d in g.drivers.get(n) or [] if d.inst]
            c = g.cell(drv[0].inst) if len(drv) == 1 else None
            if c is None or not c.is_buffer:
                break
            up = g.pin_net(drv[0].inst, next(p for p in g.insts[drv[0].inst].conns if p not in c.outputs))
            if not covered(up):
                break
            n = up
        out.add(n)
    return out, alone


def driver(g, net: str) -> list[str] | None:
    """The cell output pin that drives ``net``, back through buffers: [instance, pin], or None."""
    n = g.net(net)
    for _ in range(64):
        drv = [d for d in g.drivers.get(n) or [] if d.inst]
        if len(drv) != 1:
            return None
        c = g.cell(drv[0].inst)
        if c is None or not c.is_buffer:
            return [drv[0].inst, drv[0].pin]
        n = g.pin_net(drv[0].inst, next(p for p in g.insts[drv[0].inst].conns if p not in c.outputs))
    return None


def has_net(mod, net: str) -> bool:
    """Whether ``net`` is a wire of ``mod`` or a net its instances or assigns use."""
    return net in mod.wires or any(net in i.conns.values() for i in mod.instances) or \
        any(net in (a, b) for a, b in mod.assigns)


def cut(mod, lib, inputs: list[str], outputs: list[str], nets: dict[str, str] | None = None,
        pins: dict | None = None):
    """``mod`` with every output pin on an ``inputs`` net moved to its own net (``sift_cut_<net>``) and the net made
    an input port; each ``outputs`` net that exists gets an output port. Nets that are not in the netlist (a
    chain this run did not make) become ports with nothing attached. ``nets``: {port: net} for a port on a net of
    another name (joined by an assign). ``pins``: {port: [[instance, pin], ...]} for an input (the port drives
    the nets those pins begin at, ``roots``, cut from their drivers) or {port: [instance, pin]} for an output
    (the port joins that pin's net), where recorded."""
    from .netgraph import Graph
    nets, pins = nets or {}, pins or {}
    have = mod.port_bits()
    insts = {i.name: i for i in mod.instances}
    gone = [f"{x[0]}" for n in [*inputs, *outputs] if n in pins
            for x in (pins[n] if n in inputs else [pins[n]]) if x and x[0] not in insts]
    if gone:
        raise RuntimeError(f"access view: the netlist lost the test pins' cells {sorted(set(gone))[:5]}")
    g = Graph(mod, lib)
    tops = {n: roots(g, pins[n]) for n in inputs if pins.get(n)}
    # cut: the nets the inputs are on (or begin their pins), and always a net of the port's own name
    drive = {g.net(x) for x in [*(nets.get(n, n) for n in inputs if n not in tops), *inputs]}
    drive |= {r for t in tops.values() for r in t[0]}
    for i in mod.instances:
        c = lib.get(i.cell)
        outs = set(c.outputs) if c is not None else set()
        for p, n in list(i.conns.items()):
            if p in outs and g.net(n) in drive:
                i.conns[p] = f"{CUT}{n}_{i.name}"
    mod.assigns = [a for a in mod.assigns if g.net(a[0]) not in drive]
    # a port may still be listed, unconnected, in a netlist written in the session that removed it (OpenROAD's
    # timing network keeps it until the database is read again): joined to its net all the same
    for n in inputs:
        if n not in have:
            mod.ports.append(edit.Port(n, "input"))
        if n in tops:
            mod.assigns += [(r, n) for r in sorted(tops[n][0]) if r != n]
            for inst, pin in tops[n][1]:
                insts[inst].conns[pin] = n
        elif nets.get(n, n) != n:
            mod.assigns.append((nets[n], n))
    for n in outputs:
        if n not in have:
            mod.ports.append(edit.Port(n, "output"))
        net = insts[pins[n][0]].conns.get(pins[n][1]) if pins.get(n) else nets.get(n, n)
        if net and net != n:
            mod.assigns.append((n, net))
    return mod


def view(path: str, top: str, lib, db_: dict, out: str) -> str:
    """The netlist file the analyses read: ``path`` itself, or with virtual test ports the access view written to
    ``out`` (rewritten when ``path`` is newer)."""
    if not virtual(db_):
        return path
    if os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(path):
        return out
    with open(path) as fh:
        mod = parse_verilog(fh.read(), top, assign_constants=True)
    ins, outs, nets, pins = port_nets(db_)
    with open(out, "w") as fh:
        fh.write(edit.write(cut(mod, lib, ins, outs, nets, pins)))
    return out
