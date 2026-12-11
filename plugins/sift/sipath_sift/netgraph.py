"""A gate-level netlist as a graph (drivers and loads per net), with the
Liberty model, for tracing: scan chains from scan-in to scan-out, and a
signal back to the input that drives it through buffers and inverters."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from sipath.netlist import Module, parse_verilog

from .libmodel import Library

CONSTS = {"1'b0": 0, "1'b1": 1}


@dataclass(frozen=True)
class Pin:
    inst: str  # "" for a top-level port
    pin: str  # the port name for a top-level port


class Graph:
    def __init__(self, mod: Module, lib: Library):
        self.mod, self.lib = mod, lib
        self.insts = {i.name: i for i in mod.instances}
        self._parent: dict[str, str] = {}
        self._portset = set(mod.port_bits())
        for lhs, rhs in mod.assigns:
            self._union(lhs, rhs)
        self.drivers: dict[str, list[Pin]] = defaultdict(list)
        self.loads: dict[str, list[Pin]] = defaultdict(list)
        self.port_dir = mod.port_bits()
        for bit, d in self.port_dir.items():
            n = self.net(bit)
            (self.drivers if d == "input" else self.loads)[n].append(Pin("", bit))
        self.unknown_cells: set[str] = set()
        for i in mod.instances:
            c = lib.get(i.cell)
            for pin, net in i.conns.items():
                n = self.net(net)
                base = pin.split("[")[0]
                if c is None:
                    self.unknown_cells.add(i.cell)
                    self.loads[n].append(Pin(i.name, pin))
                    continue
                d = c.pins.get(base, {}).get("direction", "input")
                (self.drivers if d == "output" else self.loads)[n].append(Pin(i.name, pin))

    @classmethod
    def read(cls, path: str, top: str, lib: Library) -> "Graph":
        with open(path) as fh:
            return cls(parse_verilog(fh.read(), top, assign_constants=True), lib)

    # union-find over assign aliases
    def _find(self, n: str) -> str:
        p = self._parent.get(n, n)
        if p != n:
            p = self._find(p)
            self._parent[n] = p
        return p

    def _union(self, a: str, b: str):
        ra, rb = self._find(a), self._find(b)
        if ra == rb:
            return
        if rb in CONSTS or (ra not in CONSTS and rb in self._portset):  # keep constants and ports as roots
            ra, rb = rb, ra
        self._parent[rb] = ra

    def net(self, name: str) -> str:
        return self._find(name)

    def floating(self, bit: str) -> bool:
        """Whether port ``bit`` connects to nothing: its net has no cell pin and no other port (an inout pad the
        design leaves alone, such as a harness's analog pins)."""
        n = self.net(bit)
        return all(not p.inst and p.pin == bit for p in self.drivers.get(n, []) + self.loads.get(n, []))

    def cell(self, inst: str):
        return self.lib.get(self.insts[inst].cell)

    def pin_net(self, inst: str, pin: str) -> str | None:
        n = self.insts[inst].conns.get(pin)
        return self.net(n) if n is not None else None

    # ------------------------------------------------------------------ tracing
    def source(self, net: str, limit: int = 64) -> tuple[Pin | int | None, bool]:
        """What drives ``net`` through buffers and inverters: a top-level input Pin, a constant (0/1), another
        cell's output Pin, or None (undriven); and whether an odd number of inverters lies in between."""
        inv = False
        n = self.net(net)
        for _ in range(limit):
            if n in CONSTS:
                return CONSTS[n] ^ inv, False
            drv = self.drivers.get(n) or []
            if len(drv) != 1:
                return None, inv
            d = drv[0]
            if not d.inst:
                return d, inv
            c = self.cell(d.inst)
            if c is not None and (c.is_buffer or c.is_inverter):
                inv ^= c.is_inverter
                n = self.pin_net(d.inst, c.inputs[0])
                if n is None:
                    return None, inv
                continue
            if c is not None and c.tie_value is not None:
                return c.tie_value ^ inv, False
            if c is not None and c.pins.get(d.pin.split("[")[0], {}).get("function", "").strip() in ("0", "1"):
                return int(c.pins[d.pin]["function"].strip()) ^ inv, False
            return d, inv
        return None, inv

    def sinks(self, net: str, limit: int = 100000) -> list[tuple[Pin, bool]]:
        """The non-buffer loads reached from ``net`` through buffers and inverters, each with its inversion."""
        out, seen = [], set()
        todo = [(self.net(net), False)]
        while todo and len(seen) < limit:
            n, inv = todo.pop()
            if (n, inv) in seen:
                continue
            seen.add((n, inv))
            for ld in self.loads.get(n, []):
                if ld.inst:
                    c = self.cell(ld.inst)
                    if c is not None and (c.is_buffer or c.is_inverter):
                        o = self.pin_net(ld.inst, c.outputs[0])
                        if o is not None:
                            todo.append((o, inv ^ c.is_inverter))
                        continue
                out.append((ld, inv))
        return out


LOCKUP = "sift_lockup_"  # lockup latches SiFT inserts between clock domains of one chain


def trace_chain(g: Graph, si_port: str, so_ports: set[str], limit: int = 1_000_000,
                through: dict[str, tuple[str, str]] | None = None) -> dict:
    """Follow one chain from the top-level input ``si_port``: scan-in pin of a scan flop, its scan-out pin, the
    next flop's scan-in pin, ... until a scan-out port, through SiFT's lockup latches (``LOCKUP``). Returns
    {"si", "so", "cells", "inverted": [...], "lockups": [{"before": k, "inst"}], "error"}; ``inverted[k]`` says
    whether the path into cell k (or, last, into the port) inverts. ``through``: {instance: (input pin, output
    pin)} passed like a wire (the muxes that put the TAP in front of each chain: their scan-port input)."""
    through = through or {}
    cells, inverted, lockups = [], [], []
    net = g.net(si_port)
    seen = set()
    carry = False

    def done(so=None, error=None):
        return {"si": si_port, "so": so, "cells": cells, "inverted": inverted, "lockups": lockups, "error": error}
    for _ in range(limit):
        hits = []
        for ld, inv in g.sinks(net):
            if not ld.inst:
                if ld.pin in so_ports:
                    hits.append(("port", ld.pin, inv))
                continue
            c = g.cell(ld.inst)
            sp = c.scan_pins if c is not None else None
            if sp and ld.pin == sp["si"]:
                hits.append(("cell", ld.inst, inv))
            elif ld.inst.startswith(LOCKUP) and c is not None and c.is_latch and ld.pin == c.seq.next_state.strip():
                hits.append(("lockup", ld.inst, inv))
            elif ld.inst in through and ld.pin == through[ld.inst][0]:
                hits.append(("through", ld.inst, inv))
        if len(hits) != 1:
            where = f"after {cells[-1]}" if cells else f"from {si_port}"
            what = "no scan-in pin or scan-out port" if not hits else f"{len(hits)} branches {[h[1] for h in hits][:4]}"
            return done(error=f"chain broken {where}: {what}")
        kind, name, inv = hits[0]
        if kind == "through":
            if name in seen:
                return done(error=f"chain loops back to {name}")
            seen.add(name)
            net = g.pin_net(name, through[name][1])
            if net is None:
                return done(error=f"{name} has no output")
            carry ^= inv
            continue
        if kind == "lockup":
            if name in seen:
                return done(error=f"chain loops back to {name}")
            seen.add(name)
            lockups.append({"before": len(cells), "inst": name})
            c = g.cell(name)
            q = [o for o in c.outputs if c.output_kind(o) in ("q", "qn")]
            net = g.pin_net(name, q[0]) if q else None
            if net is None:
                return done(error=f"lockup latch {name} has no output")
            carry ^= inv ^ (c.output_kind(q[0]) == "qn")
            continue
        inverted.append(inv ^ carry)
        carry = False
        if kind == "port":
            return done(so=name)
        if name in seen:
            return done(error=f"chain loops back to {name}")
        seen.add(name)
        cells.append(name)
        c = g.cell(name)
        net = g.pin_net(name, c.scan_pins["so"])
        if net is None:
            return done(error=f"scan-out pin {c.scan_pins['so']} of {name} unconnected")
    return done(error="chain longer than the limit")
