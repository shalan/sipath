"""Small edits to a flat gate-level netlist (sipath's ``Module``) and writing it back as Verilog.

sift_prep's test-mode fixes add a few gates and move a few pins: ``Editor``
makes the new nets and instances with names that cannot collide, and
``write`` emits the whole module (bus wires declared as buses, so the names of
the synthesized netlist are kept).
"""
from __future__ import annotations

import re

from sipath.netlist import Module, Port, _group_bus_pins  # noqa: F401  (Port: for callers)

_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_BIT = re.compile(r"^(.+)\[(\d+)\]$")
CONST = ("1'b0", "1'b1", "1'bx", "1'bz")


def _ident(name: str) -> str:
    return name if _SIMPLE.fullmatch(name) else "\\" + name + " "


def write(mod: Module) -> str:
    """The module as structural Verilog."""
    buses: dict[str, set[int]] = {}
    scalars: list[str] = []
    seen: set[str] = set()
    port_names = {p.name for p in mod.ports}

    def note(net: str):
        if net in CONST or net in seen:
            return
        seen.add(net)
        m = _BIT.match(net)
        if m:
            buses.setdefault(m.group(1), set()).add(int(m.group(2)))
        else:
            scalars.append(net)

    for p in mod.ports:
        for b in p.bits():
            seen.add(b)
    for w in mod.wires:
        note(w)
    for lhs, rhs in mod.assigns:
        note(lhs)
        note(rhs)
    for i in mod.instances:
        for net in i.conns.values():
            note(net)
    bus_names = set(buses) | {p.name for p in mod.ports if p.width}

    def ref(net: str) -> str:
        if net in CONST:
            return net
        m = _BIT.match(net)
        if m and m.group(1) in bus_names:
            return f"{_ident(m.group(1))}[{m.group(2)}]"
        return _ident(net)

    out = [f"module {mod.name} ({', '.join(_ident(p.name) for p in mod.ports)});"]
    for p in mod.ports:
        rng = f" [{p.lsb + p.width - 1}:{p.lsb}]" if p.width else ""
        out.append(f"  {p.direction}{rng} {_ident(p.name)};")
    for b, idx in sorted(buses.items()):
        if b not in port_names:
            out.append(f"  wire [{max(idx)}:{min(idx)}] {_ident(b)};")
    out += [f"  wire {_ident(s)};" for s in scalars if s not in port_names and s not in buses]
    for lhs, rhs in mod.assigns:
        out.append(f"  assign {ref(lhs)} = {ref(rhs)};")
    for i in mod.instances:
        conns = []
        for pin, expr in _group_bus_pins(i):
            if expr.startswith("{"):  # a bus pin: rebuild with our references
                bits = [i.conns[f"{pin}[{k}]"] for k in reversed(range(expr.count(",") + 1))]
                expr = "{" + ", ".join(ref(b) for b in bits) + "}"
            else:
                expr = ref(i.conns[pin])
            conns.append(f".{pin}({expr})")
        out.append(f"  {i.cell} {_ident(i.name)} ({', '.join(conns)});")
    out.append("endmodule")
    return "\n".join(out) + "\n"


class Editor:
    """New nets, instances and ports for a module, with names that do not collide."""

    def __init__(self, mod: Module, prefix: str = "sift_"):
        self.mod, self.prefix = mod, prefix
        self.names = {i.name for i in mod.instances} | set(mod.wires) | set(mod.port_bits())
        for i in mod.instances:
            self.names.update(i.conns.values())
        self.insts = {i.name: i for i in mod.instances}
        self.added: list[str] = []

    def fresh(self, base: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_]", "_", f"{self.prefix}{base}")
        name, k = base, 0
        while name in self.names:
            k += 1
            name = f"{base}_{k}"
        self.names.add(name)
        return name

    def net(self, base: str) -> str:
        n = self.fresh(base)
        self.mod.wires.append(n)
        return n

    def cell(self, base: str, cell: str, conns: dict[str, str]) -> str:
        name = self.fresh(base)
        inst = self.mod.inst(name, cell, **conns)
        self.insts[name] = inst
        self.added.append(name)
        return name

    def input(self, name: str) -> str:
        if name in self.mod.port_bits():
            return name
        self.mod.ports.append(Port(name, "input"))
        self.names.add(name)
        return name

    def connect(self, inst: str, pin: str, net: str):
        self.insts[inst].conns[pin] = net

    def swap(self, inst: str, cell: str):
        self.insts[inst].cell = cell
