"""Stuck-at faults on the test view's cell pins: which the patterns detect, and why the others are not.

The test view (``sift_cut.v``, written by ``cut.build``) is the capture cycle: library cells, the scan flops
replaced by inputs (``sift_ppi_<k>``) and outputs (``sift_ppo_<k>``), held inputs as constants. Every pin of every
cell carries two faults, stuck-at 0 and stuck-at 1: an output pin's on the net it drives (every load sees it), an
input pin's on that pin alone. A cell of the two-phase view (``<top>_phase``, instantiated twice) is one cell: its
faults are injected into both copies.

``classify`` simulates the patterns on all faults at once per fault (one bit per pattern) and sorts the faults
nobody detects:

* ``chain``: the chain test finds it, not the capture patterns: a net of a clock tree, an asynchronous set
  or reset stuck active, the scan-enable tree stuck in capture, a scan-in path;
* ``tied``: the site is constant by the design's own logic (tie cells, constant functions) at the stuck value,
  or no change there can reach an output because of such constants;
* ``blocked``: the same, but only because of a test constraint: a held input, or an output that is masked;
* ``unused``: no path from the site to any output at all;
* ``redundant``: none of the above, and a SAT proof (ABC, on a miter of the fault's cone) shows no input
  detects it;
* ``undetected``: ABC finds an input that detects it: the patterns miss a testable fault;
* ``aborted``: ABC gave no answer within its limit.

Fault coverage is (detected + chain) / all; test coverage is (detected + chain) / (all - tied - blocked - unused -
redundant).
"""
from __future__ import annotations

import heapq
import itertools
import os
import re
from dataclasses import dataclass, field

from sipath.liberty import parse_function, variables

CLASSES = ("detected", "chain", "tied", "blocked", "unused", "redundant", "undetected", "aborted")
UNTESTABLE = ("tied", "blocked", "unused", "redundant")
MAX_FREE = 10  # most free inputs a gate's sensitivity is enumerated over


# --------------------------------------------------------------------------- the test view's Verilog
_TOKEN = re.compile(r"\s*(?:(?P<esc>\\\S+)\s?|(?P<id>[A-Za-z_][A-Za-z0-9_$]*)|(?P<const>1'b[01xz])|"
                    r"(?P<num>\d+)|(?P<op>[~&|^()\[\]?:]))")


def _tokens(text: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip():
                raise ValueError(f"test view: cannot read {text[pos:pos + 40]!r}")
            break
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


class _Expr:
    """``~ & ^ | ?:`` (Verilog precedence) over names, bit selects and 1'b constants, as a tree like sipath.liberty's:
    ("var", net) | ("const", bool) | ("not", t) | ("and"|"xor"|"or", a, b)."""

    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self):
        tree = self.cond()
        if self.i != len(self.t):
            raise ValueError(f"test view: trailing tokens in an expression: {self.t[self.i:]}")
        return tree

    def cond(self):
        c = self.binary(0)
        if self.peek() != ("op", "?"):
            return c
        self.take()
        a = self.cond()
        if self.take() != ("op", ":"):
            raise ValueError("test view: '?' without ':'")
        b = self.cond()
        return ("or", ("and", c, a), ("and", ("not", c), b))

    LEVELS = (("|", "or"), ("^", "xor"), ("&", "and"))

    def binary(self, level):
        if level == len(self.LEVELS):
            return self.unary()
        sym, name = self.LEVELS[level]
        tree = self.binary(level + 1)
        while self.peek() == ("op", sym):
            self.take()
            tree = (name, tree, self.binary(level + 1))
        return tree

    def unary(self):
        kind, val = self.take()
        if (kind, val) == ("op", "~"):
            return ("not", self.unary())
        if (kind, val) == ("op", "("):
            tree = self.cond()
            if self.take() != ("op", ")"):
                raise ValueError("test view: unbalanced parentheses")
            return tree
        if kind == "const":
            if val[-1] not in "01":
                raise ValueError(f"test view: {val} cannot be simulated")
            return ("const", val[-1] == "1")
        if kind in ("id", "esc"):
            return ("var", self.name(val))
        raise ValueError(f"test view: unexpected {val!r} in an expression")

    def name(self, base):
        base = base[1:] if base.startswith("\\") else base
        if self.peek() == ("op", "["):
            self.take()
            _, k = self.take()
            if self.take() != ("op", "]"):
                raise ValueError("test view: bad bit select")
            return f"{base}[{k}]"
        return base


def _expr(text: str):
    return _Expr(_tokens(text)).parse()


@dataclass
class _Module:
    name: str
    ports: list = field(default_factory=list)
    assigns: list = field(default_factory=list)  # (lhs net, tree)
    insts: list = field(default_factory=list)  # (cell or module, instance, {pin: tree})


def parse_view(text: str) -> dict[str, _Module]:
    """The modules of a test view."""
    mods, cur = {}, None
    for stmt in text.split(";"):
        s = stmt.strip()
        if not s:
            continue
        while s.startswith("endmodule"):
            cur = None
            s = s[len("endmodule"):].strip()
        if not s:
            continue
        head = s.split(None, 1)[0]
        if head == "module":
            name, _, rest = s[len("module"):].strip().partition("(")
            cur = mods.setdefault(name.strip(), _Module(name.strip()))
            cur.ports = [p.strip() for p in rest.rstrip(")").split(",") if p.strip()]
        elif head in ("input", "output", "wire"):
            continue
        elif head == "assign":
            lhs, _, rhs = s[len("assign"):].partition("=")
            cur.assigns.append((_expr(lhs.strip())[1], _expr(rhs)))
        else:  # an instance: <type> <name> (.PIN(expr), ...)
            m = re.match(r"(\S+)\s+(\\\S+\s|\S+)\s*\((.*)\)\s*$", s, re.S)
            if not m:
                raise ValueError(f"test view: cannot read {s[:80]!r}")
            typ, inst, body = m.group(1), m.group(2).strip().lstrip("\\"), m.group(3)
            conns = {}
            for pm in re.finditer(r"\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(", body):
                depth, j = 1, pm.end()
                while depth:
                    depth += {"(": 1, ")": -1}.get(body[j], 0)
                    j += 1
                arg = body[pm.end():j - 1].strip()
                if arg:
                    conns[pm.group(1)] = _expr(arg)
            cur.insts.append((typ, inst, conns))
    return mods


# --------------------------------------------------------------------------- the flat circuit
@dataclass
class Gate:
    out: int  # net index
    ins: list  # net indices, in the order of ``fn``'s arguments
    fn: object  # fn(M, *ints) -> int, bit-parallel
    tree: object  # function tree over ``names``
    names: list  # argument names of ``tree`` (cell pins, or net names for an assign)
    site: str | None = None  # instance (phase prefix removed) for a cell, None for an assign
    cell: str = ""
    pin: str = ""  # the output pin
    pins: list = field(default_factory=list)  # cell input pin per argument


def _compile(tree, args: list[str]):
    """A bit-parallel function of ``tree``: f(M, a0, a1, ...) with M the all-ones mask."""
    idx = {a: k for k, a in enumerate(args)}

    def emit(t):
        k = t[0]
        if k == "var":
            return f"a{idx[t[1]]}"
        if k == "const":
            return "M" if t[1] else "0"
        if k == "not":
            return f"(M ^ {emit(t[1])})"
        op = {"and": "&", "or": "|", "xor": "^"}[k]
        return f"({emit(t[1])} {op} {emit(t[2])})"
    src = f"lambda M, {', '.join(f'a{k}' for k in range(len(args)))}: {emit(tree)}" if args else \
        f"lambda M: {emit(tree)}"
    return eval(src)  # noqa: S307  (the tree is ours: names, constants and four operators)


class Circuit:
    """The test view flattened: nets, gates in topological order, inputs and outputs."""

    def __init__(self, text: str, lib, top: str = "sift_cut"):
        mods = parse_view(text)
        if top not in mods:
            raise ValueError(f"test view: no module {top}")
        self.lib = lib
        self.nets: dict[str, int] = {}
        self.names: list[str] = []
        self.gates: list[Gate] = []
        self.const_assign: dict[int, bool] = {}  # nets assigned a constant: held inputs (and macro outputs)
        self._fns: dict = {}
        m = mods[top]
        self.inputs = [p for p in m.ports if p.startswith(("sift_pi_", "sift_ppi_", "sift_mi_"))]
        self.outputs = [p for p in m.ports if p.startswith(("sift_po_", "sift_ppo_", "sift_mo_", "sift_clr_",
                                                            "sift_pre_"))]
        self._flatten(mods, m, "", {})
        self._order()

    def named(self, name: str) -> list[int]:
        """The nets called ``name``: the top's, and each copy's of a two-phase view."""
        return [self.nets[n] for n in (name, f"sift_p1.{name}", f"sift_p2.{name}") if n in self.nets]

    def net(self, name: str) -> int:
        k = self.nets.get(name)
        if k is None:
            k = self.nets[name] = len(self.names)
            self.names.append(name)
        return k

    def _cell_fns(self, cell: str):
        if cell not in self._fns:
            c = self.lib.get(cell)
            if c is None or c.seq is not None or c.clock_gate:
                raise ValueError(f"test view: {cell} is not a combinational library cell")
            out = []
            for o in c.outputs:
                f = c.pins[o].get("function")
                if not f or c.pins[o].get("three_state"):
                    continue
                t = parse_function(f)
                pins = sorted(variables(t))
                out.append((o, t, pins, _compile(t, pins)))
            self._fns[cell] = out
        return self._fns[cell]

    def _ref(self, tree, prefix, bind):
        """A net index for an expression that is a net name (port bindings of the phase module)."""
        if tree[0] != "var":
            raise ValueError("test view: a pin connected to an expression")
        n = tree[1]
        return bind[n] if n in bind else self.net(prefix + n)

    def _flatten(self, mods, m, prefix, bind):
        def nets_of(tree):
            return sorted(variables(tree))
        for lhs, tree in m.assigns:
            out = bind[lhs] if lhs in bind else self.net(prefix + lhs)
            if tree[0] == "const":
                self.const_assign[out] = tree[1]
            args = nets_of(tree)
            self.gates.append(Gate(out, [bind[a] if a in bind else self.net(prefix + a) for a in args],
                                   _compile(tree, args), tree, args))
        for typ, inst, conns in m.insts:
            if typ in mods:  # the phase module
                sub = {p: self._ref(t, prefix, bind) for p, t in conns.items()}
                self._flatten(mods, mods[typ], prefix + inst + ".", sub)
                continue
            site = inst  # a cell of the phase module: one site for both copies
            for o, t, pins, fn in self._cell_fns(typ):
                if o not in conns:
                    continue
                ins = [self._ref(conns[p], prefix, bind) if p in conns else self.net(f"{prefix}{inst}.{p}.open")
                       for p in pins]
                self.gates.append(Gate(self._ref(conns[o], prefix, bind), ins, fn, t, pins, site, typ, o, pins))

    def _order(self):
        drv = {}
        for k, g in enumerate(self.gates):
            if g.out in drv:
                raise ValueError(f"test view: net {self.names[g.out]} has two drivers")
            drv[g.out] = k
        inputs = {self.net(p) for p in self.inputs}
        state = [0] * len(self.gates)  # 0 new, 1 on the stack, 2 done
        order = []
        for root in range(len(self.gates)):
            if state[root]:
                continue
            stack = [(root, iter(self.gates[root].ins))]
            state[root] = 1
            while stack:
                k, it = stack[-1]
                for n in it:
                    j = drv.get(n)
                    if j is None or state[j] == 2:
                        continue
                    if state[j] == 1:
                        raise ValueError(f"test view: a combinational loop through {self.names[n]}")
                    state[j] = 1
                    stack.append((j, iter(self.gates[j].ins)))
                    break
                else:
                    state[k] = 2
                    order.append(k)
                    stack.pop()
        self.gates = [self.gates[k] for k in order]
        self.level = {g.out: i for i, g in enumerate(self.gates)}
        self.fanout: list[list[int]] = [[] for _ in self.names]
        for i, g in enumerate(self.gates):
            for n in g.ins:
                self.fanout[n].append(i)
        self.undriven = [n for n in range(len(self.names)) if n not in self.level and n not in inputs]
        self.input_nets = inputs
        self.out_nets = {self.nets[p] for p in self.outputs if p in self.nets}

    # ----------------------------------------------------------------------- simulation
    def simulate(self, inputs: dict[str, int], width: int) -> list[int]:
        M = (1 << width) - 1
        v = [0] * len(self.names)
        for p, bits in inputs.items():
            if p in self.nets:
                v[self.nets[p]] = bits
        for g in self.gates:
            v[g.out] = g.fn(M, *[v[n] for n in g.ins])
        return v

    def sites(self) -> list[tuple]:
        """Every fault: (site, cell, pin, direction, stuck value), one per pin and value of each cell (a cell of
        the phase module once)."""
        seen, out = set(), []
        for g in self.gates:
            if g.site is None:
                continue
            for pin, d in [(g.pin, "output")] + [(p, "input") for p in g.pins]:
                if (g.site, pin) in seen:
                    continue
                seen.add((g.site, pin))
                out += [(g.site, g.cell, pin, d, 0), (g.site, g.cell, pin, d, 1)]
        return out

    def where(self):
        """{(site, pin): [(gate index, argument index or None for the output)]} over every copy."""
        w: dict = {}
        for i, g in enumerate(self.gates):
            if g.site is None:
                continue
            w.setdefault((g.site, g.pin), []).append((i, None))
            for a, p in enumerate(g.pins):
                w.setdefault((g.site, p), []).append((i, a))
        return w


# --------------------------------------------------------------------------- fault simulation
def detect(c: Circuit, good: list[int], width: int, where, fault, outs=None) -> int:
    """The patterns that show the fault on an output (``outs``: the nets observed, default every output), one
    bit per pattern (0: none)."""
    site, _, pin, _, val = fault
    M = (1 << width) - 1
    forced = M if val else 0
    bad: dict[int, int] = {}
    heap: list[int] = []
    queued: set[int] = set()
    stuck_out: set[int] = set()
    stuck_in: dict[int, list[int]] = {}

    def queue(gi):
        if gi not in queued:
            queued.add(gi)
            heapq.heappush(heap, gi)
    for gi, a in where[(site, pin)]:
        g = c.gates[gi]
        if a is None:
            stuck_out.add(gi)
            if good[g.out] != forced:
                bad[g.out] = forced
                for gj in c.fanout[g.out]:
                    queue(gj)
        else:
            stuck_in.setdefault(gi, []).append(a)
            if good[g.ins[a]] != forced:
                queue(gi)
    while heap:
        gi = heapq.heappop(heap)
        queued.discard(gi)
        if gi in stuck_out:
            continue
        g = c.gates[gi]
        args = [bad.get(n, good[n]) for n in g.ins]
        for a in stuck_in.get(gi, ()):
            args[a] = forced
        v = g.fn(M, *args)
        if v != good[g.out]:
            if bad.get(g.out) == v:
                continue
            bad[g.out] = v
            for gj in c.fanout[g.out]:
                queue(gj)
        elif g.out in bad:
            del bad[g.out]
            for gj in c.fanout[g.out]:
                queue(gj)
    out = 0
    outs = c.out_nets if outs is None else outs
    for n, v in bad.items():
        if n in outs:
            out |= v ^ good[n]
    return out


def _bits(inputs: list[str], patterns: list[str]) -> dict[str, int]:
    bits = {p: 0 for p in inputs}
    for j, pat in enumerate(patterns):
        for p, b in zip(inputs, pat):
            if b == "1":
                bits[p] |= 1 << j
    return bits


def detected_masks(c: Circuit, inputs: list[str], patterns: list[str]) -> list[int]:
    """Per fault of ``c.sites()``: the patterns that detect it."""
    width = len(patterns)
    good = c.simulate(_bits(inputs, patterns), width)
    where = c.where()
    return [detect(c, good, width, where, f) for f in c.sites()]


# --------------------------------------------------------------------------- compaction
def compact(masks: list[int], width: int) -> list[int]:
    """The patterns to keep (indices, in order) so that every fault some pattern detects is still detected:
    the patterns that alone detect a fault, then a greedy set cover of the rest, then any kept pattern the
    others make unnecessary dropped (the ones detecting fewest faults tried first)."""
    masks = [m for m in masks if m]
    keep = {m.bit_length() - 1 for m in masks if m & (m - 1) == 0}
    kept = sum(1 << j for j in keep)
    by_pat: list[list[int]] = [[] for _ in range(width)]
    for k, m in enumerate(masks):
        if m & kept:
            continue
        while m:
            low = m & -m
            by_pat[low.bit_length() - 1].append(k)
            m ^= low
    covered: set[int] = set()
    heap = [(-len(x), j) for j, x in enumerate(by_pat) if x]
    heapq.heapify(heap)
    while heap:
        n, j = heapq.heappop(heap)
        new = sum(1 for k in by_pat[j] if k not in covered)
        if not new:
            continue
        if new < -n:  # stale count: back in the queue with the real one
            heapq.heappush(heap, (-new, j))
            continue
        keep.add(j)
        covered.update(by_pat[j])
    count = [0] * width
    for m in masks:
        while m:
            low = m & -m
            count[low.bit_length() - 1] += 1
            m ^= low
    for j in sorted(keep, key=lambda x: (count[x], x)):
        rest = sum(1 << x for x in keep if x != j)
        if all(m & rest for m in masks if m >> j & 1):
            keep.discard(j)
    return sorted(keep)


# --------------------------------------------------------------------------- structural analysis
def constants(c: Circuit, free=frozenset(), force=None) -> list:
    """0/1/None per net by constant propagation; nets in ``free`` count as unknown, nets in ``force`` take its
    values."""
    force = force or {}
    v: list = [None] * len(c.names)
    for n, b in c.const_assign.items():
        if n not in free:
            v[n] = int(b)
    v_force = dict(force)
    for n, b in v_force.items():
        v[n] = b
    for g in c.gates:
        if g.out in c.const_assign or g.out in v_force:
            continue
        known = {a: v[n] for a, n in zip(g.names, g.ins)}
        v[g.out] = _const(g.tree, g.names, known)
    return v


def _const(tree, names, known):
    from sipath.liberty import evaluate
    free = [a for a in names if known.get(a) is None]
    if len(free) > MAX_FREE:
        return None
    env = {a: bool(x) for a, x in known.items() if x is not None}
    seen = set()
    for bits in itertools.product((False, True), repeat=len(free)):
        env.update(zip(free, bits))
        seen.add(evaluate(tree, env))
        if len(seen) > 1:
            return None
    return int(seen.pop())


def _sensitive(g: Gate, a: int, known: list) -> bool:
    """Whether the gate's output can depend on argument ``a`` given the other arguments' constants."""
    from sipath.liberty import evaluate
    names = g.names
    free = [x for k, x in enumerate(names) if k != a and known[g.ins[k]] is None]
    if len(free) > MAX_FREE:
        return True
    env = {x: bool(known[g.ins[k]]) for k, x in enumerate(names) if k != a and known[g.ins[k]] is not None}
    for bits in itertools.product((False, True), repeat=len(free)):
        env.update(zip(free, bits))
        env[names[a]] = False
        lo = evaluate(g.tree, env)
        env[names[a]] = True
        if evaluate(g.tree, env) != lo:
            return True
    return False


def observable(c: Circuit, known: list, extra_outs=frozenset(), outs=None) -> list[bool]:
    """Per net: whether a change on it can reach an output (``outs``, default all, and ``extra_outs``) through
    gates not blocked by the constants ``known`` (None: no constants)."""
    obs = [False] * len(c.names)
    for n in (c.out_nets if outs is None else set(outs)) | set(extra_outs):
        obs[n] = True
    for g in reversed(c.gates):
        if not obs[g.out]:
            continue
        for a, n in enumerate(g.ins):
            if not obs[n] and (known is None or _sensitive(g, a, known)):
                obs[n] = True
    return obs


# --------------------------------------------------------------------------- SAT (ABC) on a miter
_ROWS: dict = {}


def blif_gate(lines: list, gate_ins: list[str], out: str, g: Gate, forced_args=None):
    """Append ``g`` as a BLIF .names node with inputs ``gate_ins`` and output ``out``; ``forced_args``: {argument:
    0/1} stuck arguments. Constant nodes have no fanins (ABC rejects a constant cover over inputs)."""
    from sipath.liberty import evaluate
    key = (id(g.tree), tuple(g.names), tuple(sorted((forced_args or {}).items())))
    if key not in _ROWS:
        rows = []
        for bits in itertools.product((0, 1), repeat=len(g.names)):
            env = dict(zip(g.names, [bool(b) for b in bits]))
            for a, v in (forced_args or {}).items():
                env[g.names[a]] = bool(v)
            if evaluate(g.tree, env):
                rows.append("".join(map(str, bits)))
        _ROWS[key] = (g.tree, rows)  # the tree kept alive so its id is not reused
    rows = _ROWS[key][1]
    if not rows:  # constant 0
        lines.append(f".names {out}")
    elif len(rows) == 2 ** len(gate_ins):  # constant 1
        lines.append(f".names {out}\n1")
    else:
        lines.append(".names " + " ".join(gate_ins + [out]))
        lines.extend(r + " 1" for r in rows)


def miter_blif(c: Circuit, where, fault) -> str:
    """A BLIF whose single output is 1 exactly for inputs that show ``fault`` on an output."""
    site, _, pin, _, val = fault
    copies = where[(site, pin)]
    seeds = set()
    stuck_out, stuck_in = set(), {}
    for gi, a in copies:
        if a is None:
            stuck_out.add(gi)
        else:
            stuck_in.setdefault(gi, set()).add(a)
        seeds.add(gi)
    cone, todo = set(), sorted(seeds)
    while todo:
        gi = todo.pop()
        if gi in cone:
            continue
        cone.add(gi)
        for gj in c.fanout[c.gates[gi].out]:
            todo.append(gj)
    outs = sorted({c.gates[gi].out for gi in cone} & c.out_nets)
    need, todo = set(), [c.level[n] for n in outs if n in c.level]
    while todo:  # the good circuit: the fan-in of the outputs the fault can reach
        gi = todo.pop()
        if gi in need:
            continue
        need.add(gi)
        todo += [c.level[n] for n in c.gates[gi].ins if n in c.level]
    for gi in cone:
        todo += [c.level[n] for n in c.gates[gi].ins if n in c.level]
    while todo:
        gi = todo.pop()
        if gi in need:
            continue
        need.add(gi)
        todo += [c.level[n] for n in c.gates[gi].ins if n in c.level]
    nm = lambda n: f"n{n}"  # noqa: E731
    fm = lambda n: f"f{n}" if c.level.get(n) in cone else f"n{n}"  # noqa: E731
    leaves = {n for gi in need | cone for n in c.gates[gi].ins if n not in c.level}
    ins = sorted(n for n in leaves if n in c.input_nets)
    lines = [".model miter", ".inputs " + " ".join(nm(n) for n in ins), ".outputs m"]
    lines += [f".names {nm(n)}" for n in sorted(leaves - set(ins))]  # undriven: 0, as in simulation

    def names(gate_ins, out, g, forced_args=None):
        blif_gate(lines, gate_ins, out, g, forced_args)
    for gi in sorted(need):
        g = c.gates[gi]
        names([nm(n) for n in g.ins], nm(g.out), g)
    for gi in sorted(cone):
        g = c.gates[gi]
        if gi in stuck_out:
            lines.append(f".names {fm(g.out)}")
            if val:
                lines.append("1")
            continue
        names([fm(n) for n in g.ins], fm(g.out), g, {a: val for a in stuck_in.get(gi, ())})
    diffs = []
    for k, n in enumerate(outs):
        lines.append(f".names {nm(n)} {fm(n)} d{k}\n10 1\n01 1")
        diffs.append(f"d{k}")
    if diffs:
        lines.append(".names " + " ".join(diffs) + " m")
        for k in range(len(diffs)):
            lines.append("-" * k + "1" + "-" * (len(diffs) - k - 1) + " 1")
    else:
        lines.append(".names m")
    lines.append(".end")
    return "\n".join(lines) + "\n"


ABC_SCRIPT = """set -u
for f in "$@"; do
  r=$(yosys-abc -q "read_blif $f; strash; sat -C {conflicts}" 2>&1 | tr '\\n' ' ')
  echo "$f: $r"
done
"""


def prove(ctx, c: Circuit, faults: list, conflicts: int = 100000, image=None) -> dict:
    """{fault index: "redundant" | "undetected" | "aborted"} by ABC's SAT on each fault's miter."""
    from sipath.tools.run import run_tool
    if not faults:
        return {}
    where = c.where()
    d = ctx.path("sift_faults_sat")
    os.makedirs(d, exist_ok=True)
    files = []
    for k, f in faults:
        p = os.path.join(d, f"f{k}.blif")
        with open(p, "w") as fh:
            fh.write(miter_blif(c, where, f))
        files.append(p)
    script = os.path.join(d, "prove.sh")
    with open(script, "w") as fh:
        fh.write(ABC_SCRIPT.format(conflicts=int(conflicts)))
    out = run_tool(ctx, ["sh", script, *files], ctx.path("sift_faults_sat.log"), image=image)
    res = {}
    for line in out.splitlines():
        m = re.match(r"\S*/f(\d+)\.blif: (.*)", line.strip())
        if not m:
            continue
        r = m.group(2).upper()
        res[int(m.group(1))] = ("redundant" if "UNSATISFIABLE" in r else "undetected" if "SATISFIABLE" in r
                                else "aborted")
    for k, _ in faults:
        res.setdefault(k, "aborted")
    return res


# --------------------------------------------------------------------------- the classification
def classify(c: Circuit, inputs: list[str], patterns: list[str], held: dict, masked_nets=(), se: str | None = None,
             roles=None, prover=None) -> dict:
    """Every fault's class. ``inputs``/``patterns``: Quaigh's input order and bit strings. ``held``: the
    held inputs (port bit: value), constants in the view; ``masked_nets``: nets of outputs never compared;
    ``se``: the scan-enable port (held at its capture value; shifting sets the other). ``roles(net, stuck)``:
    ("chain" | "blocked", why) for a net the view leaves without loads (clock and set/reset trees), else None.
    ``prover(list of (index, fault)) -> {index: class}`` settles the faults no structure explains."""
    width = len(patterns)
    if not width:
        raise ValueError("no patterns to grade")
    good = c.simulate(_bits(inputs, patterns), width)
    where = c.where()
    faults = c.sites()
    masks = []
    held_nets = {n for h in held for n in c.named(h)}
    masked = {n for m in masked_nets for n in c.named(m)}
    k_all = constants(c)
    k_design = constants(c, free=held_nets)
    obs_free = observable(c, None, masked)
    obs_design = observable(c, k_design)
    obs_all = observable(c, k_all)
    masked_obs = observable(c, k_all, masked)
    k_shift = obs_shift = None
    if se and c.named(se) and se in held:
        k_shift = constants(c, force={n: 1 - int(held[se]) for n in c.named(se)})
        obs_shift = observable(c, k_shift, outs=[c.nets[o] for o in c.outputs if o.startswith("sift_ppo_")
                                                 and o in c.nets])
    out, todo = [], []
    for k, f in enumerate(faults):
        site, cell, pin, d, val = f
        locs = where[(site, pin)]
        nets = [c.gates[gi].out if a is None else c.gates[gi].ins[a] for gi, a in locs]
        cls, why = None, ""
        masks.append(detect(c, good, width, where, f))
        if masks[-1]:
            cls = "detected"
        elif k_shift is not None and any(k_shift[n] != val for n in nets) and \
                _obs(c, locs, obs_shift, k_shift):
            cls, why = "chain", "on the shift path: the chain test finds it"
        elif not _obs(c, locs, obs_free, None):
            r = roles(c.names[nets[0]], val) if roles and nets else None
            cls, why = r if r else ("unused", "no path to an output")
        elif all(k_design[n] == val for n in nets):
            cls, why = "tied", f"the net is constant {val}"
        elif all(k_all[n] == val for n in nets):
            cls, why = "blocked", f"the net is constant {val} with the held inputs"
        elif not _obs(c, locs, obs_design, k_design):
            cls, why = "tied", "constants of the design's logic block every path to an output"
        elif not _obs(c, locs, masked_obs, k_all):
            cls, why = "blocked", "the held inputs block every path to an output"
        elif not _obs(c, locs, obs_all, k_all):
            cls, why = "blocked", "it reaches only masked outputs"
        else:
            todo.append((k, f))
        out.append({"site": site, "cell": cell, "pin": pin, "dir": d, "stuck": val, "class": cls, "why": why,
                    "net": re.sub(r"^sift_p[12]\.", "", c.names[nets[0]]) if nets else ""})
    if todo:
        res = prover(todo) if prover else {k: "aborted" for k, _ in todo}
        for k, _ in todo:
            out[k]["class"] = res.get(k, "aborted")
            out[k]["why"] = {"redundant": "proven untestable (SAT)",
                             "undetected": "testable (SAT), but no pattern detects it",
                             "aborted": "SAT gave no answer"}[out[k]["class"]]
    counts = {cl: 0 for cl in CLASSES}
    for f in out:
        counts[f["class"]] += 1
    total = len(out)
    found = counts["detected"] + counts["chain"]
    untestable = sum(counts[x] for x in UNTESTABLE)
    return {"model": "stuck-at", "sites": "cell pins of the capture cycle", "faults": total, "classes": counts,
            "fault_coverage_pct": round(100.0 * found / total, 2) if total else 100.0,
            "test_coverage_pct": round(100.0 * found / (total - untestable), 2) if total > untestable else 100.0,
            "list": out, "masks": masks}


def net_roles(g, chain_cells, held: dict, clocks=()):
    """``roles`` for classify from the netlist graph, for a net the test view leaves without loads (clock,
    set/reset and test-mode logic): the stuck value is traced forward through the logic with test mode's
    constants (clocks left free). It reaching a clock pin of a chain cell: the chain test finds it; a set or
    reset pin turned active: likewise; test mode's constants stopping it everywhere (a clock mux selecting the
    test clock, a reset forced inactive, the net already at that value): blocked."""
    from sipath.liberty import evaluate
    from .drc import _Fns, propagate
    chain_cells = set(chain_cells)
    fns = _Fns(g.lib)
    base = propagate(g, {p: v for p, v in held.items() if p not in set(clocks)}, fns)
    parsed: dict = {}

    def tree(expr):
        if expr not in parsed:
            t = parse_function(expr)
            parsed[expr] = (t, sorted(variables(t)))
        return parsed[expr]

    def ev(t, names, val_of):
        """0/1 when constant given the known values, else None."""
        free = [x for x in names if val_of(x) is None]
        if len(free) > MAX_FREE:
            return None
        env = {x: bool(val_of(x)) for x in names if val_of(x) is not None}
        seen = set()
        for bits in itertools.product((False, True), repeat=len(free)):
            env.update(zip(free, bits))
            seen.add(evaluate(t, env))
            if len(seen) > 1:
                return None
        return int(seen.pop())

    def roles(net, stuck):
        start = g.net(re.sub(r"^sift_p[12]\.", "", net))
        if start not in g.loads:
            return None
        if base.get(start) == stuck:
            return "blocked", f"the net is {stuck} in test mode anyway"
        fv = {start: stuck}  # nets the fault changes: 0/1, or None (changes, value not constant)
        todo, seen_inst = [start], set()
        clock = active = stopped = other = False
        while todo:
            n = todo.pop()
            for ld in g.loads.get(n, []):
                if not ld.inst:
                    other = True
                    continue
                inst = g.insts[ld.inst]
                cell = g.lib.get(inst.cell)
                if cell is None:
                    other = True
                    continue

                def val_of(pin, _i=inst):
                    m = _i.conns.get(pin)
                    if m is None:
                        return None
                    m = g.net(m)
                    return fv[m] if m in fv else base.get(m)
                if cell.seq is not None:
                    seq = cell.seq
                    if ld.pin in tree(seq.clock)[1]:
                        if ld.inst in chain_cells or ld.inst.startswith("sift_lockup_"):
                            clock = True
                        else:
                            other = True
                    for fn in (seq.clear, seq.preset):
                        if fn and ld.pin in tree(fn)[1]:
                            if ev(*tree(fn), val_of) == 1 and ld.inst in chain_cells:
                                active = True
                            elif ev(*tree(fn), val_of) == 0:
                                stopped = True
                            else:
                                other = True
                    continue
                cg = cell.cg_pins
                if cg:
                    if ld.pin == cg["clock"] and ld.inst not in seen_inst:
                        seen_inst.add(ld.inst)
                        o = inst.conns.get(cg["out"])
                        if o is not None and g.net(o) not in fv:
                            fv[g.net(o)] = None
                            todo.append(g.net(o))
                    else:
                        other = True
                    continue
                for o, t, names in fns.outputs(inst.cell):
                    on = inst.conns.get(o)
                    if on is None:
                        continue
                    on = g.net(on)
                    if on in fv:
                        continue
                    before = base.get(on)
                    after = ev(t, names, val_of)
                    if after is not None and after == before:
                        stopped = True
                        continue
                    if after is None and not _depends(t, names, ld.pin, val_of):
                        stopped = True
                        continue
                    fv[on] = after
                    todo.append(on)
        if clock:
            return "chain", "a clock net: the chain test finds it"
        if active:
            return "chain", "a set/reset turned active: the chain test finds it"
        if stopped and not other:
            return "blocked", "test mode's constants stop it (a clock or reset path test mode bypasses)"
        if other:
            return "unused", "it reaches only pins the test view does not model (a non-scan flip-flop's clock, a " \
                             "transparent latch's enable)"
        return None
    return roles


def _depends(t, names, pin, val_of) -> bool:
    """Whether a function can change with ``pin`` given the other pins' known values."""
    from sipath.liberty import evaluate
    free = [x for x in names if x != pin and val_of(x) is None]
    if len(free) > MAX_FREE:
        return True
    env = {x: bool(val_of(x)) for x in names if x != pin and val_of(x) is not None}
    for bits in itertools.product((False, True), repeat=len(free)):
        env.update(zip(free, bits))
        env[pin] = False
        lo = evaluate(t, env)
        env[pin] = True
        if evaluate(t, env) != lo:
            return True
    return False


def _obs(c, locs, obs, known) -> bool:
    for gi, a in locs:
        g = c.gates[gi]
        if a is None:
            if obs[g.out]:
                return True
        elif obs[g.out] and (known is None or _sensitive(g, a, known)):
            return True
    return False


def summary_by(faults: list[dict], key: str, classes=("tied", "blocked", "unused", "redundant", "undetected",
                                                     "aborted"), top: int = 10) -> list[tuple[str, int]]:
    """The ``top`` values of ``key`` among faults of ``classes``, with counts."""
    counts: dict[str, int] = {}
    for f in faults:
        if f["class"] in classes:
            counts[f[key]] = counts.get(f[key], 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]


def grade(ctx, lib, g, chain_cells, held: dict, se: str, masked, inputs, patterns, clocks=(), image=None,
          conflicts: int = 100000, path: str | None = None, compaction: bool = True) -> dict:
    """Classify every fault of the test view ``sift_cut.v`` in ctx's directory; write the list to ``path``
    (default sift_faults.json) and return the summary (no list). With ``compaction``, also ``keep``: the
    patterns to keep (indices), checked to detect every fault the whole set detects."""
    import json
    with open(ctx.path("sift_cut.v")) as fh:
        c = Circuit(fh.read(), lib)
    res = classify(c, inputs, patterns, held, masked, se=se, roles=net_roles(g, chain_cells, held, clocks),
                   prover=lambda todo: prove(ctx, c, todo, conflicts=conflicts, image=image))
    masks = res.pop("masks")
    if compaction:
        keep = compact(masks, len(patterns))
        after = detected_masks(c, inputs, [patterns[j] for j in keep])
        lost = sum(1 for a, b in zip(masks, after) if a and not b)
        if lost:
            raise RuntimeError(f"pattern compaction lost {lost} detected fault(s): a SiFT bug, please report it")
        res["keep"] = keep
    path = path or ctx.path("sift_faults.json")
    with open(path, "w") as fh:
        json.dump(res, fh)
    lst = res.pop("list")
    res["file"] = path
    res["by_cell"] = summary_by(lst, "cell")
    res["by_reason"] = summary_by(lst, "why", classes=CLASSES[1:], top=12)
    res["missed"] = [f"{f['site']}/{f['pin']} stuck-at-{f['stuck']} ({f['class']})" for f in lst
                     if f["class"] in ("undetected", "aborted")][:20]
    return res


def compacted_count(cut_text: str, lib, inputs, patterns) -> int:
    """How many of ``patterns`` compaction keeps on the test view ``cut_text`` (sift_prep's estimate)."""
    c = Circuit(cut_text, lib)
    return len(compact(detected_masks(c, inputs, patterns), len(patterns)))
