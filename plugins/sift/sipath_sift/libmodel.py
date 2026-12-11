"""What SiFT needs to know about standard cells, read from Liberty.

A Liberty file is parsed once per process (``load``). For every cell the model
keeps its pins (direction, function, the ``test_cell`` signal type), its
sequential group (``ff`` with ``clocked_on``, ``next_state``, ``clear``,
``preset``, or ``latch``), whether it is an integrated clock gate, and its
``test_cell`` view. From that:

* flop: a cell with an ``ff`` group;
* scan flop: a flop whose ``test_cell`` names a ``test_scan_in``,
  ``test_scan_enable`` and ``test_scan_out`` pin;
* physical-only: no output pin and no sequential group (fill, tap, decap, diode);
* buffer / inverter: one input, one output, function equal to / the negation of the input;
* tie: one output whose function is the constant 0 or 1.

No cell-name patterns are used, so any Liberty with ``test_cell`` groups works.
"""
from __future__ import annotations

import fnmatch
import functools
import itertools
import os
import re
from dataclasses import dataclass, field

from sipath.liberty import truth_table, parse_function, variables

# ----------------------------------------------------------------- parsing
_TOKEN = re.compile(r'''
    (?P<ws>\s+|\\\n|/\*.*?\*/|//[^\n]*)
  | (?P<str>"(?:[^"\\]|\\.|\\\n)*")
  | (?P<punct>[(){}:;,])
  | (?P<word>[^\s(){}:;,"]+)
''', re.S | re.X)

# groups whose contents SiFT never reads: skipped by brace counting (most of a Liberty file)
_SKIP = {"timing", "internal_power", "leakage_power", "lu_table_template", "power_lut_template",
         "output_current_template", "normalized_driver_waveform", "operating_conditions", "receiver_capacitance",
         "output_current_rise", "output_current_fall", "ccsn_first_stage", "ccsn_last_stage", "pg_pin",
         "wire_load", "wire_load_selection", "dynamic_current", "intrinsic_parasitic", "leakage_current",
         "statetable"}


@dataclass
class Group:
    kind: str
    args: list
    attrs: dict = field(default_factory=dict)
    groups: list = field(default_factory=list)

    def sub(self, kind: str) -> list:
        return [g for g in self.groups if g.kind == kind]


def _unquote(s: str) -> str:
    if s.startswith('"') and s.endswith('"'):
        s = s[1:-1]
    return s.replace("\\\n", "").strip()


def _skip_group(text: str, pos: int) -> int:
    """``pos`` just after a group's ``{``: the position after its matching ``}`` (strings and comments respected)."""
    depth = 1
    n = len(text)
    while pos < n:
        c = text[pos]
        if c == '"':
            pos += 1
            while pos < n and text[pos] != '"':
                pos += 2 if text[pos] == "\\" else 1
        elif c == "/" and text.startswith("/*", pos):
            end = text.find("*/", pos + 2)
            pos = n if end < 0 else end + 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return pos + 1
        pos += 1
    raise ValueError("unbalanced braces in Liberty file")


def parse(text: str) -> Group:
    """The file's top group (``library``), with the groups in ``_SKIP`` left out."""
    toks: list[tuple[str, str, int]] = []
    pos, n = 0, len(text)
    root = Group("root", [])
    stack = [root]
    while pos < n:
        m = _TOKEN.match(text, pos)
        if not m:
            raise ValueError(f"Liberty: cannot read at {text[pos:pos + 40]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        tok = m.group(kind)
        if kind == "punct" and tok == "}":
            if len(stack) == 1:
                raise ValueError("Liberty: unexpected '}'")
            stack.pop()
            continue
        toks.append((kind, tok, pos))
        # a statement ends with ';' or begins a group with '{'
        if kind == "punct" and tok in ";{":
            stmt, toks = toks, []
            name = stmt[0][1]
            if tok == "{":
                args = [_unquote(t[1]) for t in stmt[1:-1] if t[0] != "punct"]
                if name in _SKIP:
                    pos = _skip_group(text, pos)
                    continue
                g = Group(name, args)
                stack[-1].groups.append(g)
                stack.append(g)
            elif len(stmt) >= 3 and stmt[1][1] == ":":
                stack[-1].attrs[name] = _unquote(" ".join(t[1] for t in stmt[2:-1]))
            else:  # complex attribute name(args);
                stack[-1].attrs.setdefault(name, [_unquote(t[1]) for t in stmt[1:-1] if t[0] != "punct"])
    lib = root.sub("library")
    if not lib:
        raise ValueError("Liberty: no library group")
    return lib[0]


# ----------------------------------------------------------------- the model
@dataclass
class Seq:
    kind: str  # ff | latch
    var: str  # the state variable (IQ)
    var_n: str  # its complement (IQ_N)
    clock: str = ""  # clocked_on (ff) / enable (latch)
    next_state: str = ""  # ff: next_state; latch: data_in
    clear: str = ""
    preset: str = ""


@dataclass
class LibCell:
    name: str
    pins: dict  # pin -> {"direction", "function", "signal_type"}
    seq: Seq | None = None
    test_seq: Seq | None = None  # the test_cell's ff: the cell's function in functional mode
    test_pins: dict = field(default_factory=dict)  # pin -> signal_type from test_cell
    clock_gate: str = ""
    dont_use: bool = False
    area: float = 0.0

    @property
    def inputs(self) -> list[str]:
        return [p for p, v in self.pins.items() if v["direction"] in ("input", "inout")]

    @property
    def outputs(self) -> list[str]:
        return [p for p, v in self.pins.items() if v["direction"] in ("output", "inout")]

    @property
    def is_flop(self) -> bool:
        return self.seq is not None and self.seq.kind == "ff"

    @property
    def is_latch(self) -> bool:
        return self.seq is not None and self.seq.kind == "latch"

    @property
    def scan_pins(self) -> dict | None:
        """{"si", "se", "so"} of a scan flop, else None."""
        if not self.is_flop:
            return None
        by = {v: p for p, v in self.test_pins.items()}
        if {"test_scan_in", "test_scan_enable", "test_scan_out"} <= set(by):
            return {"si": by["test_scan_in"], "se": by["test_scan_enable"], "so": by["test_scan_out"]}
        if {"test_scan_in", "test_scan_enable"} <= set(by):  # scan-out not named: the Q-like output
            q = next((p for p in self.outputs if self.pins[p].get("function", "").strip() == self.seq.var), None)
            if q:
                return {"si": by["test_scan_in"], "se": by["test_scan_enable"], "so": q}
        return None

    @property
    def physical(self) -> bool:
        return not self.outputs and self.seq is None and not self.clock_gate

    @property
    def cg_pins(self) -> dict | None:
        """An integrated clock gate's pins: {"clock", "out", "enable": [...], "test": [...]}, else None."""
        if not self.clock_gate:
            return None
        role = {r: [p for p, v in self.pins.items() if v.get("cg") == r] for r in ("clock", "enable", "test", "out")}
        if len(role["clock"]) != 1 or len(role["out"]) != 1:
            return None
        return {"clock": role["clock"][0], "out": role["out"][0], "enable": role["enable"], "test": role["test"]}

    def _single(self):
        ins, outs = self.inputs, self.outputs
        if len(ins) != 1 or len(outs) != 1 or self.seq or self.clock_gate:
            return None
        f = (self.pins[outs[0]].get("function") or "").strip()
        return ins[0], outs[0], f

    @property
    def is_buffer(self) -> bool:
        s = self._single()
        return bool(s and _same_fn(s[2], s[0], negate=False))

    @property
    def is_inverter(self) -> bool:
        s = self._single()
        return bool(s and _same_fn(s[2], s[0], negate=True))

    @property
    def tie_value(self) -> int | None:
        if self.inputs or len(self.outputs) != 1 or self.seq:
            return None
        f = (self.pins[self.outputs[0]].get("function") or "").strip()
        return {"0": 0, "1": 1}.get(f.replace(" ", ""))

    def output_kind(self, pin: str) -> str | None:
        """For a flop or latch output: "q" (the state), "qn" (its complement), else None."""
        if not self.seq:
            return None
        f = (self.pins.get(pin, {}).get("function") or "").replace(" ", "")
        if f == self.seq.var:
            return "q"
        if f in (self.seq.var_n, f"!{self.seq.var}", f"{self.seq.var}'"):
            return "qn"
        return None


def _same_fn(f: str, pin: str, negate: bool) -> bool:
    if not f:
        return False
    try:
        tree = parse_function(f)
    except ValueError:
        return False
    want = ("not", ("var", pin)) if negate else ("var", pin)
    return tree == want


def _seq(g: Group) -> Seq:
    a = g.attrs
    var = g.args[0] if g.args else ""
    var_n = g.args[1] if len(g.args) > 1 else ""
    if g.kind == "ff":
        return Seq("ff", var, var_n, a.get("clocked_on", ""), a.get("next_state", ""), a.get("clear", ""),
                   a.get("preset", ""))
    return Seq("latch", var, var_n, a.get("enable", ""), a.get("data_in", ""), a.get("clear", ""),
               a.get("preset", ""))


def _cell(g: Group) -> LibCell:
    pins = {}
    for p in g.sub("pin"):
        for name in p.args:
            pins[name] = {"direction": p.attrs.get("direction", ""), "function": p.attrs.get("function", ""),
                          "clock": p.attrs.get("clock", "") == "true", "three_state": p.attrs.get("three_state", ""),
                          "cg": next((r for r in ("clock", "enable", "test", "out")
                                      if p.attrs.get(f"clock_gate_{r}_pin", "") == "true"), "")}
    for b in g.sub("bus"):  # bus pins: members by name only (rare in standard cells)
        for name in b.args:
            pins[name] = {"direction": b.attrs.get("direction", ""), "function": b.attrs.get("function", ""),
                          "clock": False, "bus": True}
    seqs = g.sub("ff") + g.sub("latch")
    cell = LibCell(g.args[0], pins, _seq(seqs[0]) if seqs else None)
    cell.clock_gate = g.attrs.get("clock_gating_integrated_cell", "")
    cell.dont_use = g.attrs.get("dont_use", "false") == "true"
    try:
        cell.area = float(g.attrs.get("area", 0) or 0)
    except ValueError:
        pass
    for tc in g.sub("test_cell"):
        cell.test_pins = {name: p.attrs["signal_type"] for p in tc.sub("pin") for name in p.args
                          if "signal_type" in p.attrs}
        tseq = tc.sub("ff")
        if tseq:
            cell.test_seq = _seq(tseq[0])
    return cell


class Library:
    """The cells of one or more Liberty files (later files add cells, they never replace them)."""

    def __init__(self, cells: dict[str, LibCell]):
        self.cells = cells

    def __contains__(self, name):
        return name in self.cells

    def __getitem__(self, name) -> LibCell:
        return self.cells[name]

    def get(self, name):
        return self.cells.get(name)

    def scan_equivalent(self, cell: str) -> str | None:
        """A scan flop whose functional (test_cell) behaviour equals the non-scan flop ``cell``."""
        c = self.cells.get(cell)
        if not c or not c.is_flop:
            return None
        if c.scan_pins:
            return cell
        for s in self.cells.values():
            if s.scan_pins and s.test_seq and not s.dont_use and _equiv_seq(c, s):
                return s.name
        return None


    def find(self, fn: str, names: list[str], avoid=()):
        """The smallest usable one-output combinational cell computing ``fn`` over ``names``:
        (cell, {name: pin}, output pin), or None. Inputs may be in any order; ``avoid``: dont-use patterns."""
        want = truth_table(fn, names)
        best = None
        for c in self.cells.values():
            if any(fnmatch.fnmatchcase(c.name, p) for p in avoid):
                continue
            if c.dont_use or c.seq or c.clock_gate or len(c.outputs) != 1 or len(c.inputs) != len(names):
                continue
            f = c.pins[c.outputs[0]].get("function")
            if not f or c.pins[c.outputs[0]].get("three_state"):
                continue
            if best is not None and c.area >= best[0].area:
                continue
            for perm in itertools.permutations(c.inputs):
                try:
                    if truth_table(f, list(perm)) == want:
                        best = (c, dict(zip(names, perm)), c.outputs[0])
                        break
                except ValueError:
                    break
        return best


    def latch(self, active_high: bool, avoid=()):
        """The smallest usable plain latch (one enable pin, one data pin, a true output, no clear or preset)
        enabled when its enable pin is high (``active_high``) or low: (cell, enable pin, data pin, output pin)."""
        best = None
        for c in self.cells.values():
            if not c.is_latch or c.dont_use or c.seq.clear or c.seq.preset or any(
                    fnmatch.fnmatchcase(c.name, p) for p in avoid):
                continue
            en, d = _norm(c.seq.clock), _norm(c.seq.next_state)
            pin = en if active_high else (en[1:] if en.startswith("!") else None)
            if not pin or pin not in c.pins or d not in c.pins or len(c.inputs) != 2:
                continue
            q = [o for o in c.outputs if c.output_kind(o) == "q"]
            if q and (best is None or c.area < best[0].area):
                best = (c, pin, d, q[0])
        return best

    def tie(self, value: int, avoid=()):
        """The smallest usable cell with no inputs and an output at constant ``value``: (cell, output pin), or None."""
        want = {"0", "1'b0", "0'b0"} if not value else {"1", "1'b1"}
        best = None
        for c in self.cells.values():
            if c.dont_use or c.seq or c.inputs or any(fnmatch.fnmatchcase(c.name, p) for p in avoid):
                continue
            for o in c.outputs:
                if _norm(c.pins[o].get("function") or "") in want and (best is None or c.area < best[0].area):
                    best = (c, o)
        return best


def _norm(expr: str) -> str:
    return expr.replace(" ", "")


def _equiv_seq(c: LibCell, s: LibCell) -> bool:
    a, b = c.seq, s.test_seq
    return (_norm(a.clock) == _norm(b.clock) and _norm(a.next_state) == _norm(b.next_state)
            and _norm(a.clear) == _norm(b.clear) and _norm(a.preset) == _norm(b.preset))


@functools.lru_cache(maxsize=16)
def _load_one(path: str, mtime: float) -> dict[str, LibCell]:
    with open(path, errors="replace") as fh:
        lib = parse(fh.read())
    return {c.name: c for c in (_cell(g) for g in lib.sub("cell"))}


def load(*paths: str) -> Library:
    cells: dict[str, LibCell] = {}
    for p in paths:
        for name, c in _load_one(os.path.realpath(p), os.path.getmtime(p)).items():
            cells.setdefault(name, c)
    return Library(cells)


def fn_inputs(expr: str) -> set[str]:
    """The pin names a Liberty function reads."""
    return variables(parse_function(expr)) if expr.strip() else set()
