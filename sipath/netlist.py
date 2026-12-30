"""Minimal structural (gate-level) Verilog model, writer and parser.

Only the subset needed for flattened netlists: one module, scalar or bus
ports, wires, cell instances with named connections, and ``assign a = b``.
Hierarchy in a flat netlist is carried by escaped instance names such as
``\\u_add.fa_3 `` (Yosys ``flatten`` style, ``.`` separator).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

HIER_SEP = "."


def vname(name: str) -> str:
    """Return a Verilog identifier, escaping it when needed."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name):
        return name
    m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_$]*)\[(\d+)\]", name)
    if m:  # bus bit reference
        return name
    return "\\" + name + " "


@dataclass
class Instance:
    name: str
    cell: str
    conns: dict[str, str] = field(default_factory=dict)
    parameters: str = ""  # original #(...) binding, including literal and escaped values


@dataclass
class Port:
    name: str
    direction: str  # input | output | inout
    width: int = 0  # 0 = scalar
    lsb: int = 0  # the lowest index ([8:1]: 1)

    def bits(self) -> list[str]:
        if self.width == 0:
            return [self.name]
        return [f"{self.name}[{i}]" for i in range(self.lsb, self.lsb + self.width)]


@dataclass
class Module:
    name: str
    ports: list[Port] = field(default_factory=list)
    wires: list[str] = field(default_factory=list)
    instances: list[Instance] = field(default_factory=list)
    assigns: list[tuple[str, str]] = field(default_factory=list)  # (lhs, rhs)

    # -- construction helpers -------------------------------------------------
    def port(self, name, direction, width=0) -> list[str]:
        p = Port(name, direction, width)
        self.ports.append(p)
        return p.bits()

    def wire(self, name) -> str:
        self.wires.append(name)
        return name

    def inst(self, name, cell, **conns) -> Instance:
        i = Instance(name, cell, dict(conns))
        self.instances.append(i)
        return i

    def port_bits(self) -> dict[str, str]:
        return {b: p.direction for p in self.ports for b in p.bits()}

    # -- output ---------------------------------------------------------------
    def to_verilog(self) -> str:
        out = [f"module {self.name} ({', '.join(p.name for p in self.ports)});"]
        for p in self.ports:
            rng = f" [{p.lsb + p.width - 1}:{p.lsb}]" if p.width else ""
            out.append(f"  {p.direction}{rng} {p.name};")
        for w in self.wires:
            out.append(f"  wire {vname(w)};")
        for lhs, rhs in self.assigns:
            out.append(f"  assign {vname(lhs)} = {vname(rhs)};")
        for i in self.instances:
            conns = ", ".join(f".{pin}({expr})" for pin, expr in _group_bus_pins(i))
            prefix = f"{i.cell} {i.parameters}" if i.parameters else i.cell
            out.append(f"  {prefix} {vname(i.name)} ({conns});")
        out.append("endmodule")
        return "\n".join(out) + "\n"


def _group_bus_pins(inst: Instance):
    """Yield (pin, verilog expr). Bit connections ``P[i]`` become one bus
    connection ``.P({P[n-1], ..., P[0]})``; every bit 0..n-1 must be given."""
    buses: dict[str, dict[int, str]] = {}
    order: list[str] = []
    for pin, net in inst.conns.items():
        m = re.fullmatch(r"(\w+)\[(\d+)\]", pin)
        if m:
            base = m.group(1)
            if base not in buses:
                buses[base] = {}
                order.append(base)
            buses[base][int(m.group(2))] = net
        else:
            order.append(pin)
            buses.setdefault(pin, None)
    for pin in order:
        bits = buses[pin]
        if bits is None:
            yield pin, vname(inst.conns[pin])
            continue
        n = max(bits) + 1
        if set(bits) != set(range(n)):
            raise ValueError(f"{inst.name}: bus {pin} has gaps {sorted(set(range(n)) - set(bits))}")
        yield pin, "{" + ", ".join(vname(bits[k]) for k in reversed(range(n))) + "}"


# -- parser -------------------------------------------------------------------
_TOKEN = re.compile(
    r"\\(\S+)\s"              # escaped identifier
    r"|([A-Za-z_][A-Za-z0-9_$]*)"  # identifier
    r"|(\d+'[bBhHdD][0-9a-fA-FxXzZ_]+)"  # sized constant
    r"|(\d+)"
    r'|("(?:[^"\\]|\\.)*")'  # quoted parameter value
    r"|(\S)"
)


def without_comments(text: str) -> str:
    """A comment is whitespace. Punctuation inside an escaped identifier is part of its name."""
    return re.sub(r'\\\S+|"(?:[^"\\]|\\.)*"|//[^\n]*|/\*.*?\*/',
                  lambda m: " " if m[0].startswith("/") else m[0], text, flags=re.S)


def _tokens(text: str, keep_escapes: bool = False):
    text = without_comments(text)
    matches = iter(_TOKEN.finditer(text + " "))
    for m in matches:
        esc, ident, const, num, quoted, punct = m.groups()
        if punct == "#":
            opening = next(matches, None)
            if opening is None or opening[0] != "(":
                raise ValueError("expected a parenthesized parameter override")
            depth = 1
            for part in matches:
                depth += (part[0] == "(") - (part[0] == ")")
                if depth == 0:
                    yield ("parameters", text[m.start():part.end()])
                    break
            else:
                raise ValueError("unterminated instance parameter override")
        elif esc is not None:
            # An escaped scalar \bus[0] is a different object from bit 0 of bus.
            if keep_escapes and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", esc):
                esc = "\\" + esc + " "
            yield ("id", esc)
        elif ident is not None:
            yield ("id", ident)
        elif const is not None:
            yield ("const", const)
        elif num is not None:
            yield ("num", num)
        else:
            yield ("p", quoted or punct)


def parse_verilog(text: str, top: str | None = None, *, keep_escapes: bool = False,
                  assign_constants: bool = False, header_ports: bool = False) -> Module:
    """Parse a flat structural module (the first one, or ``top``). ``header_ports``: read the ports a module declares in
    its header, ``module m(input a)``, too; without it, such a module has no ``ports``, which callers rely on."""
    toks = list(_tokens(text, keep_escapes))
    pos = 0
    modules: dict[str, Module] = {}

    def peek(k=0):
        return toks[pos + k] if pos + k < len(toks) else ("eof", "")

    def take(expect=None):
        nonlocal pos
        t = toks[pos]
        pos += 1
        if expect is not None and t[1] != expect:
            raise ValueError(f"verilog parse: expected {expect!r}, got {t[1]!r}")
        return t

    def ref() -> str:
        """Net reference: name, name[i], or constant."""
        kind, val = take()
        if kind == "const":
            return val
        if peek()[1] == "[":
            take("[")
            idx = take()[1]
            take("]")
            return f"{val}[{idx}]"
        return val

    while peek()[0] != "eof":
        if peek()[1] != "module":
            take()
            continue
        take("module")
        mod = Module(take()[1])
        declared: dict[str, Port] = {}
        bounds: dict[str, tuple[int, int]] = {}  # declared bus -> (left, right) index as declared
        if peek()[1] == "(":
            depth, way, rng, last = 0, None, None, ""
            while True:
                kind, t = take()
                if way and kind == "num" and last == "[":  # a range in the header: [msb:lsb]
                    take(":")
                    rng = (int(t), int(take()[1]))
                elif kind == "id" and depth == 1:
                    if t in ("input", "output", "inout"):
                        way, rng = t if header_ports else None, None
                    elif way and t not in ("wire", "reg", "logic"):  # a port declared here, not in the body
                        declared[t] = Port(t, way, abs(rng[0] - rng[1]) + 1 if rng else 0, min(rng) if rng else 0)
                        if rng:
                            bounds[t] = rng
                depth += t == "("
                depth -= t == ")"
                last = t
                if depth == 0:
                    break
        take(";")

        def bits_of(consts: bool = False) -> list[str]:
            """An operand as bits, most significant first: name, name[i],
            name[a:b], or {operand, ...}; with ``consts`` (instance connections)
            a sized constant gives one 1'bX per bit."""
            if peek()[1] == "{":
                take("{")
                out = []
                while True:
                    out += bits_of(consts)
                    if peek()[1] == ",":
                        take(",")
                        continue
                    break
                take("}")
                return out
            kind, val = take()
            if kind == "const":
                if not consts:
                    raise ValueError(f"verilog parse: constant {val!r} in an assign is not supported "
                                     "(map constants to tie cells)")
                return _const_bits(val)
            if peek()[1] == "[":
                take("[")
                hi = int(take()[1])
                lo = hi
                if peek()[1] == ":":
                    take(":")
                    lo = int(take()[1])
                take("]")
                step = -1 if hi >= lo else 1
                return [f"{val}[{i}]" for i in range(hi, lo + step, step)]
            if val not in bounds:
                return [val]
            left, right = bounds[val]  # the whole bus, left index first (Verilog's order)
            step = -1 if left >= right else 1
            return [f"{val}[{i}]" for i in range(left, right + step, step)]

        while peek()[1] != "endmodule":
            kw = peek()[1]
            if kw in ("input", "output", "inout", "wire"):
                take()
                width, rng = 0, None
                if peek()[1] == "[":
                    take("[")
                    msb = int(take()[1])
                    take(":")
                    lsb = int(take()[1])
                    take("]")
                    width, rng = abs(msb - lsb) + 1, (msb, lsb)
                while True:
                    name = take()[1]
                    if rng:
                        bounds[name] = rng
                    else:
                        bounds.pop(name, None)
                    low = min(rng) if rng else 0
                    if kw == "wire":
                        if width:
                            mod.wires.extend(f"{name}[{i}]" for i in range(low, low + width))
                        else:
                            mod.wires.append(name)
                    else:
                        declared[name] = Port(name, kw, width, low)
                    if peek()[1] == ",":
                        take(",")
                        continue
                    break
                take(";")
            elif kw == "assign":
                take()
                lhs = bits_of()
                take("=")
                rhs = bits_of(consts=assign_constants)
                take(";")
                if len(lhs) != len(rhs):
                    raise ValueError(f"verilog parse: assign of {len(rhs)} bits to {len(lhs)}")
                mod.assigns += list(zip(lhs, rhs))
            else:
                cell = take()[1]
                parameters = take()[1] if peek()[0] == "parameters" else ""
                name = take()[1]
                take("(")
                inst = Instance(name, cell, parameters=parameters)
                while peek()[1] != ")":
                    take(".")
                    pin = take()[1]
                    if peek()[1] == "[":  # .P[i](net)
                        take("[")
                        pin = f"{pin}[{take()[1]}]"
                        take("]")
                    take("(")
                    if peek()[1] != ")":  # a net, a part-select, a vector or {msb, ..., lsb}
                        concat = peek()[1] == "{"
                        bits = bits_of(consts=True)
                        if len(bits) == 1 and not concat:
                            inst.conns[pin] = bits[0]
                        else:
                            for k, net in enumerate(reversed(bits)):
                                inst.conns[f"{pin}[{k}]"] = net
                    take(")")
                    if peek()[1] == ",":
                        take(",")
                take(")")
                take(";")
                mod.instances.append(inst)
        take("endmodule")
        mod.ports = list(declared.values())
        modules[mod.name] = mod
    if not modules:
        raise ValueError("no module found")
    if top is None:
        return next(iter(modules.values()))
    return modules[top]


def _const_bits(val: str) -> list[str]:
    """A Verilog constant (4'hf, 1'b0, 3'd5, 0) as 1'b0 / 1'b1 bits, most
    significant first."""
    m = re.fullmatch(r"(\d+)?'([bBhHdDoO])([0-9a-fA-FxXzZ_]+)", val)
    if not m:
        return [val]
    width = int(m.group(1)) if m.group(1) else 32
    base = {"b": 2, "h": 16, "d": 10, "o": 8}[m.group(2).lower()]
    digits = m.group(3).replace("_", "")
    if any(c in "xXzZ" for c in digits):
        return [val] if width == 1 else [f"1'b{digits[-1].lower()}"] * width
    v = int(digits, base)
    return [f"1'b{(v >> i) & 1}" for i in range(width - 1, -1, -1)]


def read_verilog(path, top=None, **options) -> Module:
    with open(path) as f:
        return parse_verilog(f.read(), top, **options)
