"""DFT design rules on the synthesized netlist (sift_prep).

Each finding is {"rule", "severity", "what", "fix"}; ``error`` findings stop
sift_prep. Rules in this release:

* ``non_scannable``: a flip-flop without a scan equivalent in the library (warning: it stays out of the chains);
* ``async_internal``: an asynchronous set or reset driven by logic, not by an input (error: needs test-mode
  gating, which comes with test-mode control);
* ``async_input``: an asynchronous set or reset driven by an input: that input is held inactive during test
  (info; becomes a hold constraint);
* ``clock_internal``: a flip-flop clock not driven by an input through buffers (warning);
* ``latch``: a latch (error: not scanned, and ATPG has no X handling yet);
* ``clock_gate``: an integrated clock gate (error: its test enable is not controlled yet);
* ``black_box``: an instance of a cell with no Liberty view, i.e. a macro (error: X source).
"""
from __future__ import annotations

import fnmatch

from sipath.liberty import evaluate, parse_function, variables

from .netgraph import Graph, Pin


def _inactive_value(expr: str, pin: str) -> int | None:
    """The value of ``pin`` that makes the (single-pin) set/reset expression false."""
    tree = parse_function(expr)
    if variables(tree) != {pin}:
        return None
    for v in (0, 1):
        if not evaluate(tree, {pin: bool(v)}):
            return v
    return None


def check(g: Graph, clock_ports: list[str], exclude: list[str]) -> tuple[list[dict], dict, dict]:
    """(findings, holds {port: value}, flop summary)."""
    found: list[dict] = []
    holds: dict[str, int] = {}
    flops = scannable = excluded = 0
    seen_rules: dict[tuple, int] = {}

    def add(rule, severity, what, fix=""):
        key = (rule, what)
        if key in seen_rules:
            return
        seen_rules[key] = 1
        found.append({"rule": rule, "severity": severity, "what": what, "fix": fix})

    for inst in g.mod.instances:
        c = g.lib.get(inst.cell)
        if c is None:
            if inst.conns:
                add("black_box", "error", f"{inst.name} ({inst.cell}) has no Liberty view",
                    "X-source handling for macros comes in a later release")
            continue
        if c.is_latch:
            add("latch", "error", f"{inst.name} ({inst.cell}) is a latch", "replace by a flip-flop, or wait for X handling")
            continue
        if c.clock_gate:
            add("clock_gate", "error", f"{inst.name} ({inst.cell}) is an integrated clock gate",
                "synthesize without clock_gating for now; test-enable control comes in a later release")
            continue
        if not c.is_flop:
            continue
        flops += 1
        if any(fnmatch.fnmatchcase(inst.name, p) for p in exclude):
            excluded += 1
            continue
        if g.lib.scan_equivalent(inst.cell) is None:
            add("non_scannable", "warning", f"{inst.name} ({inst.cell}) has no scan equivalent in the library")
        else:
            scannable += 1
        # clock
        for pin in sorted(_pins_of(c.seq.clock)):
            net = g.pin_net(inst.name, pin)
            src, _ = g.source(net) if net else (None, False)
            if not (isinstance(src, Pin) and not src.inst):
                add("clock_internal", "warning", f"clock of {inst.name} is not driven by an input",
                    "generated and gated clocks need a test clock mux")
            elif src.pin not in clock_ports:
                add("clock_internal", "warning", f"clock of {inst.name} comes from {src.pin}, not an SDC clock")
        # asynchronous set / reset
        for expr in (c.seq.clear, c.seq.preset):
            if not expr.strip():
                continue
            for pin in sorted(_pins_of(expr)):
                net = g.pin_net(inst.name, pin)
                src, inv = g.source(net) if net else (None, False)
                if isinstance(src, int):
                    continue  # tied off
                if isinstance(src, Pin) and not src.inst:
                    v = _inactive_value(expr, pin)
                    if v is None:
                        add("async_internal", "error", f"{inst.name}.{pin}: set/reset function {expr!r} not understood")
                        continue
                    want = v ^ int(inv)
                    if holds.get(src.pin, want) != want:
                        add("async_internal", "error", f"{src.pin} must be both 0 and 1 to keep every set/reset "
                            "inactive")
                    holds[src.pin] = want
                    add("async_input", "info", f"{src.pin} drives asynchronous set/reset: held at {want} during test")
                else:
                    add("async_internal", "error", f"asynchronous set/reset of {inst.name} ({pin}) is driven by logic",
                        "test-mode gating of internal resets comes in a later release")
    return found, holds, {"flops": flops, "scannable": scannable, "excluded": excluded}


def _pins_of(expr: str) -> set[str]:
    return variables(parse_function(expr)) if expr.strip() else set()
