"""DFT design rules on the synthesized netlist, judged with test mode's constants, and the fixes for them.

The rules ask what scan test needs: during shift (scan enable 1) and capture
(scan enable 0), with the test-mode port at 1 and the held inputs at their
values, every flip-flop must be clocked from a clock port, its asynchronous set
and reset must be inactive, every clock gate must pass the clock while
shifting, every latch must be transparent, and nothing unknown (a macro's
outputs, an undriven net) may reach the logic ATPG sees. Values come from
constant propagation through the Liberty functions (``propagate``).

Each finding is {"rule", "severity", "what", "fix"}. Findings sift_prep can
repair carry an action in the returned to-do list; ``apply`` adds the logic,
all of it transparent with test mode at 0:

* ``async_internal`` (set/reset driven by logic): an OR / AND-NOT gate with test mode forces the pin inactive;
* ``clock_gate`` (clock gate without a test enable): its test-enable pin tied to scan enable, or the cell swapped
  for the library's clock gate with one, or an OR with scan enable on its enable;
* ``clock_internal`` (clock from logic: a divider, a mux): a mux selects the test clock in test mode;
* ``latch`` (latch not transparent in test): its enable forced active by test mode;
* ``x_source`` (macro output reaching logic): the output forced to 0 by test mode.

Other rules: ``async_input`` (a set/reset from an input: held inactive, info), ``non_scannable`` (warning),
``black_box`` (no Liberty view: error), ``undriven`` (warning), ``comb_loop`` (error), ``x_output``
(a macro output on a primary output: error; mask the output).
"""
from __future__ import annotations

import fnmatch

from .names import any_match
import itertools
from collections import deque

from sipath.liberty import evaluate, parse_function, variables

from .netgraph import CONSTS, Graph, Pin
from .occ import is_occ

MAX_FREE = 8  # most unknown inputs a cell output is enumerated over


# ------------------------------------------------------------------ constants
class _Fns:
    """Parsed output functions per cell type."""

    def __init__(self, lib):
        self.lib, self.cache = lib, {}

    def outputs(self, cell: str):
        if cell not in self.cache:
            c = self.lib.get(cell)
            out = []
            if c is not None and c.seq is None and not c.clock_gate:
                for o in c.outputs:
                    f = c.pins[o].get("function")
                    if f and not c.pins[o].get("three_state"):
                        t = parse_function(f)
                        out.append((o, t, sorted(variables(t))))
            self.cache[cell] = out
        return self.cache[cell]


def _const_eval(tree, names, val_of):
    """0/1 when the function is constant given the known inputs, else None."""
    env, free = {}, []
    for n in names:
        v = val_of(n)
        if v is None:
            free.append(n)
        else:
            env[n] = bool(v)
    if len(free) > MAX_FREE:
        return None
    seen = set()
    for bits in itertools.product((False, True), repeat=len(free)):
        env.update(zip(free, bits))
        seen.add(evaluate(tree, env))
        if len(seen) > 1:
            return None
    return int(seen.pop())


def held_state(seq, pin_val) -> int | None:
    """A flip-flop's state when its clear or preset is held active by constants (clear wins when both are), else
    None."""
    for fn, q in ((seq.clear, 0), (seq.preset, 1)):
        if fn and _const_eval(parse_function(fn), sorted(variables(parse_function(fn))), pin_val) == 1:
            return q
    return None


def propagate(g: Graph, port_vals: dict[str, int], fns: _Fns | None = None) -> dict[str, int]:
    """{net: 0|1} for every net constant with the given input ports fixed (combinational cells and latches whose
    enable is constant-active; flip-flops, clock gates and macros are not looked through)."""
    fns = fns or _Fns(g.lib)
    val: dict[str, int] = {n: v for n, v in CONSTS.items()}
    for p, v in port_vals.items():
        if p in g.port_dir:
            val[g.net(p)] = v
    work = deque(g.mod.instances)
    queued = {i.name for i in g.mod.instances}

    def set_net(net, v):
        if net is None or net in val:
            return
        val[net] = v
        for ld in g.loads.get(net, []):
            if ld.inst and ld.inst not in queued:
                queued.add(ld.inst)
                work.append(g.insts[ld.inst])

    while work:
        i = work.popleft()
        queued.discard(i.name)

        def pin_val(p, _i=i):
            n = _i.conns.get(p)
            return val.get(g.net(n)) if n is not None else None
        c = g.lib.get(i.cell)
        if c is not None and c.is_latch:
            s = c.seq
            en = _const_eval(parse_function(s.clock), sorted(variables(parse_function(s.clock))), pin_val)
            if en == 1:
                d = _const_eval(parse_function(s.next_state), sorted(variables(parse_function(s.next_state))),
                                pin_val)
                if d is not None:
                    for o in c.outputs:
                        k = c.output_kind(o)
                        if k and i.conns.get(o) is not None:
                            set_net(g.net(i.conns[o]), d if k == "q" else 1 - d)
            continue
        if c is not None and c.is_flop:  # held in clear or preset: a constant (the TAP while trst_n is low)
            q = held_state(c.seq, pin_val)
            if q is not None:
                for o in c.outputs:
                    k = c.output_kind(o)
                    if k and i.conns.get(o) is not None:
                        set_net(g.net(i.conns[o]), q if k == "q" else 1 - q)
            continue
        for o, tree, names in fns.outputs(i.cell):
            n = i.conns.get(o)
            if n is None or g.net(n) in val:
                continue
            v = _const_eval(tree, names, pin_val)
            if v is not None:
                set_net(g.net(n), v)
    return val


def _reduce_to_one(tree, names, val_of):
    """(pin, inverted) when the function is a single free input or its complement, else None."""
    env, free = {}, []
    for n in names:
        v = val_of(n)
        if v is None:
            free.append(n)
        else:
            env[n] = bool(v)
    for f in free:
        rest = [x for x in free if x != f]
        if len(rest) > MAX_FREE:
            return None
        follows = inverts = True
        for bits in itertools.product((False, True), repeat=len(rest)):
            env.update(zip(rest, bits))
            for fv in (False, True):
                env[f] = fv
                r = evaluate(tree, env)
                follows &= r == fv
                inverts &= r != fv
            if not (follows or inverts):
                break
        if follows or inverts:
            return f, inverts
    return None


def clock_root(g: Graph, net: str, vals: dict[str, int], fns: _Fns | None = None, limit: int = 256):
    """Where a clock comes from in test mode, through buffers, inverters, clock gates (their clock pin) and cells
    that reduce to a buffer or inverter under ``vals`` (a bypass mux): ("port", name, inverted, gates),
    ("const", value, ...), ("cell", Pin, ...) or ("undriven", None, ...)."""
    fns = fns or _Fns(g.lib)
    inv, gates = False, []
    n = g.net(net)
    for _ in range(limit):
        if n in CONSTS:
            return "const", CONSTS[n], inv, gates
        if n in vals:
            return "const", vals[n], inv, gates
        drv = g.drivers.get(n) or []
        if len(drv) != 1:
            return "undriven", None, inv, gates
        d = drv[0]
        if not d.inst:
            return "port", d.pin, inv, gates
        i = g.insts[d.inst]
        c = g.lib.get(i.cell)
        nxt = None
        if c is not None and c.cg_pins and d.pin == c.cg_pins["out"]:
            gates.append(d.inst)
            nxt = i.conns.get(c.cg_pins["clock"])
        elif c is not None:
            fo = [f for f in fns.outputs(i.cell) if f[0] == d.pin]
            if fo:
                _, tree, names = fo[0]

                def pin_val(p, _i=i):
                    x = _i.conns.get(p)
                    return vals.get(g.net(x)) if x is not None else None
                r = _reduce_to_one(tree, names, pin_val)
                if r:
                    inv ^= r[1]
                    nxt = i.conns.get(r[0])
        if nxt is None:
            return "cell", d, inv, gates
        n = g.net(nxt)
    return "undriven", None, inv, gates


def _value_of(expr: str, pin_val) -> int | None:
    t = parse_function(expr)
    return _const_eval(t, sorted(variables(t)), pin_val)


def _forcing_value(expr: str, pin: str, want: bool) -> int | None:
    """The value of ``pin`` that makes the single-pin expression ``want``."""
    tree = parse_function(expr)
    if variables(tree) != {pin}:
        return None
    for v in (0, 1):
        if evaluate(tree, {pin: bool(v)}) == want:
            return v
    return None


def is_macro(c) -> bool:
    """A cell whose outputs SiFT cannot model: no sequential group, not a clock gate, an output without a
    function (memories, analog and other hard macros)."""
    return c is not None and c.seq is None and not c.clock_gate and bool(c.outputs) and any(
        not c.pins[o].get("function") for o in c.outputs)


def comb_loops(g: Graph, fns: _Fns, limit: int = 5) -> list[list[str]]:
    """Up to ``limit`` combinational cycles (instance names), latches counted as combinational."""
    succ: dict[str, list[str]] = {}
    for i in g.mod.instances:
        c = g.lib.get(i.cell)
        if c is None or c.is_flop or c.clock_gate or is_macro(c):
            continue
        outs = [o for o, _, _ in fns.outputs(i.cell)] if not c.is_latch else c.outputs
        nxt = []
        for o in outs:
            n = i.conns.get(o)
            for ld in g.loads.get(g.net(n), []) if n is not None else []:
                if ld.inst:
                    nxt.append(ld.inst)
        succ[i.name] = nxt
    color: dict[str, int] = {}
    loops = []
    for root in succ:
        if root in color:
            continue
        stack = [(root, iter(succ[root]))]
        path = [root]
        color[root] = 1
        while stack:
            node, it = stack[-1]
            for nx in it:
                if nx not in succ:
                    continue
                if color.get(nx) == 1:
                    loops.append(path[path.index(nx):] + [nx])
                    if len(loops) >= limit:
                        return loops
                    continue
                if nx not in color:
                    color[nx] = 1
                    path.append(nx)
                    stack.append((nx, iter(succ[nx])))
                    break
            else:
                color[node] = 2
                stack.pop()
                path.pop()
    return loops


# ------------------------------------------------------------------ the rules
def check(g: Graph, clock_ports: list[str], exclude: list[str], se: str = "scan_en", tm: str = "test_mode",
          user_holds: dict | None = None) -> tuple[list[dict], dict, dict, list[tuple]]:
    """(findings, holds {port: value}, flop summary, to-do actions for ``apply``)."""
    found: list[dict] = []
    holds: dict[str, int] = {}
    seen: set = set()
    fns = _Fns(g.lib)
    todo: dict[tuple, list] = {}

    def add(rule, severity, what, fix=""):
        if (rule, what) not in seen:
            seen.add((rule, what))
            found.append({"rule": rule, "severity": severity, "what": what, "fix": fix})

    def act(key, load=None):
        lst = todo.setdefault(key, [])
        if load is not None:
            lst.append(load)

    flops = []
    for inst in g.mod.instances:
        c = g.lib.get(inst.cell)
        if is_occ(inst.name):
            continue  # SiFT's clock control: test control on the clock path, checked by its pulse test
        if c is None:
            if inst.conns:
                add("black_box", "error", f"{inst.name} ({inst.cell}) has no Liberty view",
                    "give the macro a Liberty model (its pin directions at least)")
        elif c.is_flop:
            flops.append((inst, c))
    _pre = {}

    def pre():  # constants from the user's holds alone (the TAP in reset)
        if "v" not in _pre:
            _pre["v"] = propagate(g, dict(user_holds or {}), fns)
        return _pre["v"]

    def excluded_(inst):
        return any_match(inst.name, exclude)
    # 1. asynchronous set/reset straight from an input: held inactive (not for flops kept out of the chains)
    for inst, c in flops:
        if excluded_(inst):
            continue
        for expr in (c.seq.clear, c.seq.preset):
            for pin in sorted(_pins_of(expr)):
                net = g.pin_net(inst.name, pin)
                src, inv = g.source(net) if net else (None, False)
                if net and not (isinstance(src, Pin) and not src.inst):
                    # through cells that the user's constants make a buffer (the TAP's SCAN mux on a reset input)
                    kind, what, inv2, gates = clock_root(g, net, pre(), fns)
                    if kind == "port" and not gates:
                        src, inv = Pin("", what), inv2
                if isinstance(src, Pin) and not src.inst and src.pin != tm:
                    v = _forcing_value(expr, pin, False)
                    if v is None:
                        add("async_internal", "error", f"{inst.name}.{pin}: set/reset function {expr!r} not understood")
                        continue
                    want = v ^ int(inv)
                    if holds.get(src.pin, want) != want:
                        add("async_internal", "error", f"{src.pin} must be both 0 and 1 to keep every set/reset "
                            "inactive")
                    holds[src.pin] = want
                    add("async_input", "info", f"{src.pin} drives asynchronous set/reset: held at {want} during test")
    base = {**(user_holds or {}), **holds}
    if tm in g.port_dir:
        base[tm] = 1
    shift = propagate(g, {**base, se: 1}, fns)
    capture = propagate(g, {**base, se: 0}, fns)

    def pin_val(vals, inst):
        def f(p):
            n = inst.conns.get(p)
            return vals.get(g.net(n)) if n is not None else None
        return f
    # 2. flip-flops: scan equivalent, clock, set/reset
    nflops = scannable = excluded = 0
    for inst, c in flops:
        nflops += 1
        if excluded_(inst):
            excluded += 1
            # out of the chains: the test view needs it constant, held in clear or preset by the test constants
            if held_state(c.seq, pin_val(shift, inst)) is None or held_state(c.seq, pin_val(capture, inst)) is None:
                add("excluded", "warning", f"{inst.name} is excluded from scan but not held in clear or preset "
                    "during test: sift_atpg cannot model it")
            continue
        if g.lib.scan_equivalent(inst.cell) is None:
            add("non_scannable", "warning", f"{inst.name} ({inst.cell}) has no scan equivalent in the library")
        else:
            scannable += 1
        for pin in sorted(_pins_of(c.seq.clock)):
            net = g.pin_net(inst.name, pin)
            if net is None:
                add("clock_internal", "error", f"clock pin {inst.name}.{pin} is unconnected")
                continue
            kind, what, _, _ = clock_root(g, net, capture, fns)
            if kind == "port":
                if what not in clock_ports:
                    add("clock_internal", "warning", f"clock of {inst.name} comes from {what}, not an SDC clock")
            elif kind == "cell":
                act(("bypass", net), (inst.name, pin))
            else:
                add("clock_internal", "error", f"clock of {inst.name} is {kind} {what if what is not None else ''}"
                    "in test mode".replace("  ", " "))
        for expr in (c.seq.clear, c.seq.preset):
            if not expr.strip():
                continue
            if _value_of(expr, pin_val(shift, inst)) == 0 and _value_of(expr, pin_val(capture, inst)) == 0:
                continue
            for pin in sorted(_pins_of(expr)):
                net = g.pin_net(inst.name, pin)
                v = _forcing_value(expr, pin, False)
                if net is None or v is None:
                    add("async_internal", "error", f"{inst.name}.{pin}: set/reset {expr!r} cannot be held inactive")
                    continue
                act(("force", net, v, "rst"), (inst.name, pin))
    # 3. clock gates, latches, macros
    for inst in g.mod.instances:
        c = g.lib.get(inst.cell)
        if c is None or is_occ(inst.name):
            continue
        if c.clock_gate:
            cg = c.cg_pins
            if cg is None:
                add("clock_gate", "error", f"{inst.name} ({inst.cell}): clock-gate pins not understood")
                continue
            vals = [pin_val(shift, inst)(p) for p in cg["enable"] + cg["test"]]
            if 1 not in vals:
                act(("icg", inst.name))
        elif c.is_latch:
            en = c.seq.clock
            if _value_of(en, pin_val(shift, inst)) == 1 and _value_of(en, pin_val(capture, inst)) == 1:
                add("latch", "info", f"latch {inst.name} is transparent in test mode")
                continue
            pins = sorted(_pins_of(en))
            v = _forcing_value(en, pins[0], True) if len(pins) == 1 else None
            net = g.pin_net(inst.name, pins[0]) if len(pins) == 1 else None
            if v is None or net is None:
                add("latch", "error", f"latch {inst.name}: enable {en!r} cannot be forced")
                continue
            act(("force", net, v, "lat"), (inst.name, pins[0]))
        elif is_macro(c):
            for o in c.outputs:
                net = g.pin_net(inst.name, o)
                if net is None:
                    continue
                for ld in g.loads.get(net, []):
                    if not ld.inst:
                        add("x_output", "error", f"macro output {inst.name}.{o} drives output {ld.pin}",
                            "add the output to constraints.mask_outputs")
                        continue
                    lc = g.lib.get(g.insts[ld.inst].cell)
                    outs = [g.pin_net(ld.inst, p) for p in (lc.outputs if lc else [])]
                    if outs and all(n is not None and n in capture and n in shift for n in outs):
                        continue  # blocked: the load's outputs are constant in test mode
                    act(("force", net, 0, "xblk"), (ld.inst, ld.pin))
    # 4. undriven nets, combinational loops
    for net, lds in g.loads.items():
        if net in CONSTS or g.drivers.get(net) or net in shift:
            continue
        cells = [ld for ld in lds if ld.inst]
        if cells:
            add("undriven", "warning", f"net {net} drives {len(cells)} pin(s) but has no driver (unknown in test)")
    for loop in comb_loops(g, fns):
        add("comb_loop", "error", "combinational loop through " + " -> ".join(loop[:6]) + (" ..." if len(loop) > 6
                                                                                          else ""))
    actions = [(*k, v) for k, v in todo.items()]
    for a in actions:  # one finding per fix, naming what it covers
        loads = a[-1]
        some = ", ".join(i for i, _ in loads[:3]) + (f" and {len(loads) - 3} more" if len(loads) > 3 else "")
        if a[0] == "bypass":
            add("clock_internal", "error", f"clock net {a[1]} is made by logic ({len(loads)} flip-flop(s): {some})",
                "fixable: a test-mode mux selects the test clock")
        elif a[0] == "icg":
            add("clock_gate", "error", f"clock gate {a[1]} may stop the clock while shifting",
                "fixable: its test enable on scan enable")
        elif a[3] == "rst":
            add("async_internal", "error", f"asynchronous set/reset from logic ({a[1]}) is active or unknown in test "
                f"mode ({len(loads)} flip-flop(s): {some})", "fixable: test mode holds it inactive")
        elif a[3] == "lat":
            add("latch", "error", f"latch enable {a[1]} is not active in test mode ({len(loads)} latch(es): {some})",
                "fixable: test mode opens them")
        else:
            add("x_source", "error", f"macro output {a[1]} reaches logic in test mode ({len(loads)} load(s): {some})",
                "fixable: test mode forces it to 0")
    return found, holds, {"flops": nflops, "scannable": scannable, "excluded": excluded}, actions


def _pins_of(expr: str) -> set[str]:
    return variables(parse_function(expr)) if expr.strip() else set()


# ------------------------------------------------------------------ the fixes
def apply(mod, lib, actions: list[tuple], tm: str, se: str, test_clock: str | None, avoid=()) -> list[dict]:
    """Add the test-mode logic for ``actions`` (from ``check``) to ``mod``; returns one record per fix."""
    from .edit import Editor
    ed = Editor(mod)
    out = []
    if not actions:
        return out
    ed.input(tm)

    def gate(fn, names, what):
        f = lib.find(fn, names, avoid)
        if f is None:
            raise RuntimeError(f"sift_prep: no cell computes {fn} for {what}")
        return f

    def force(net, value, loads, tag):
        c, pins, o = gate("a|t" if value else "a&!t", ["a", "t"], f"forcing {net} to {value}")
        new = ed.net(f"{tag}_{net}_t")
        inst = ed.cell(f"{tag}_{net}", c.name, {pins["a"]: net, pins["t"]: tm, o: new})
        for i, p in loads:
            ed.connect(i, p, new)
        return inst

    for a in actions:
        kind = a[0]
        if kind == "force":
            _, net, value, tag, loads = a
            inst = force(net, value, loads, tag)
            what = {"rst": "set/reset held inactive", "lat": "latch opened", "xblk": "macro output blocked"}[tag]
            out.append({"fix": tag, "what": f"{what}: {net} ({len(loads)} pin(s))", "added": [inst]})
        elif kind == "bypass":
            _, net, loads = a
            if not test_clock:
                raise RuntimeError("sift_prep: a clock comes from logic and there is no test clock (no SDC clock "
                                   "port; set extensions.sift.pins.test_clock)")
            c, pins, o = gate("(a&!s)|(b&s)", ["a", "b", "s"], "the clock bypass")
            new = ed.net(f"tclk_{net}_t")
            inst = ed.cell(f"tclk_{net}", c.name, {pins["a"]: net, pins["b"]: test_clock, pins["s"]: tm, o: new})
            for i, p in loads:
                ed.connect(i, p, new)
            out.append({"fix": "bypass", "what": f"test clock {test_clock} for {net} ({len(loads)} flop(s))",
                        "added": [inst]})
        elif kind == "icg":
            _, name, _ = a
            i = ed.insts[name]
            c = lib.get(i.cell)
            cg = c.cg_pins
            if cg["test"]:
                tp = cg["test"][0]
                cur = i.conns.get(tp)
                if cur is None or cur in CONSTS:
                    ed.connect(name, tp, se)
                    out.append({"fix": "icg", "what": f"{name}: {tp} tied to {se}", "added": []})
                else:
                    cc, pins, o = gate("a|t", ["a", "t"], "a clock-gate test enable")
                    new = ed.net(f"cgte_{name}_t")
                    inst = ed.cell(f"cgte_{name}", cc.name, {pins["a"]: cur, pins["t"]: se, o: new})
                    ed.connect(name, tp, new)
                    out.append({"fix": "icg", "what": f"{name}: {tp} ORed with {se}", "added": [inst]})
                continue
            alt = _icg_with_test(lib, c, avoid)
            if alt is not None:
                ed.swap(name, alt.name)
                ed.connect(name, alt.cg_pins["test"][0], se)
                out.append({"fix": "icg", "what": f"{name}: {c.name} -> {alt.name}, test enable on {se}",
                            "added": []})
                continue
            en = cg["enable"][0]
            cc, pins, o = gate("a|t", ["a", "t"], "a clock-gate enable")
            new = ed.net(f"cgen_{name}_t")
            inst = ed.cell(f"cgen_{name}", cc.name, {pins["a"]: i.conns[en], pins["t"]: se, o: new})
            ed.connect(name, en, new)
            out.append({"fix": "icg", "what": f"{name}: enable ORed with {se}", "added": [inst]})
    return out


def _icg_with_test(lib, c, avoid=()):
    """The library's clock gate like ``c`` (same kind, same pin names) with a test-enable pin, same drive suffix
    when there is one."""
    cg = c.cg_pins
    cands = []
    for s in lib.cells.values():
        sp = s.cg_pins
        if (not sp or not sp["test"] or s.dont_use or any(fnmatch.fnmatchcase(s.name, p) for p in avoid)
                or sp["clock"] != cg["clock"] or sp["out"] != cg["out"] or sp["enable"] != cg["enable"]
                or not s.clock_gate.startswith(c.clock_gate)):
            continue
        cands.append(s)
    if not cands:
        return None
    suffix = c.name.rsplit("_", 1)[-1]
    same = [s for s in cands if s.name.rsplit("_", 1)[-1] == suffix]
    return min(same or cands, key=lambda s: s.area)
