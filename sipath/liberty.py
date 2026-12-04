"""Cell functions from Liberty, for the structural equivalence check.

A cell is described by its pins (direction, Liberty ``function`` for outputs)
as OpenSTA read them (``query``, in the live session: works for any PDK and
for files that live inside the runner) or from a dict (tests).

``CellLibrary`` derives from that, with no cell-name patterns:

* output pins: direction ``output`` (``internal`` state pins are ignored);
* function class: per output pin, the truth table of its function over the
  cell's input pins (state variables such as ``IQ`` are inputs of the table),
  plus the input pin names; drive strengths of the same function share it.
  An output with no ``function`` (an integrated clock gate's gated clock has
  only a ``state_function`` over a ``statetable``) is classed by its state
  function, the cell's statetable and its ``clock_gating_integrated_cell``
  kind, read from the cell's Liberty text; with none of these it is opaque
  (the cell's own name), equal to no other cell;
* buffer: one input, one output, output function == that input;
* inverter: likewise with the negated input;
* physical-only: no output pins (fill, decap, tap, antenna diode) or no
  Liberty view at all for a cell whose LEF type is not a logic type.
"""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field

from .tools.openroad.tcl import qlist, tcl_parse

# --------------------------------------------------------------- expressions
TOKEN = re.compile(r"\s*(?:(?P<id>[A-Za-z_][A-Za-z0-9_\[\]\.]*)|(?P<const>[01])|(?P<op>[!()'&*|+^]))")


def _tokens(expr: str) -> list[str]:
    out, pos = [], 0
    expr = expr.strip().strip('"')
    while pos < len(expr):
        if expr[pos].isspace():
            pos += 1
            continue
        m = TOKEN.match(expr, pos)
        if not m or m.end() == pos:
            raise ValueError(f"bad Liberty function {expr!r} at {expr[pos:]!r}")
        out.append(m.group(m.lastgroup))
        pos = m.end()
    return out


class _Parser:
    """Liberty function grammar: | + (or), ^ (xor), & * or juxtaposition (and),
    ! prefix / ' postfix (not), parentheses, 0/1."""

    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def take(self):
        if self.i >= len(self.t):
            raise ValueError("unexpected end of function")
        self.i += 1
        return self.t[self.i - 1]

    def parse(self):
        e = self.or_()
        if self.peek() is not None:
            raise ValueError(f"trailing tokens {self.t[self.i:]}")
        return e

    def or_(self):
        e = self.xor()
        while self.peek() in ("|", "+"):
            self.take()
            e = ("or", e, self.xor())
        return e

    def xor(self):
        e = self.and_()
        while self.peek() == "^":
            self.take()
            e = ("xor", e, self.and_())
        return e

    def and_(self):
        e = self.unary()
        while True:
            p = self.peek()
            if p in ("&", "*"):
                self.take()
                e = ("and", e, self.unary())
            elif p is not None and (p in ("!", "(", "0", "1") or p[0].isalpha() or p[0] == "_"):
                e = ("and", e, self.unary())  # juxtaposition
            else:
                return e

    def unary(self):
        if self.peek() == "!":
            self.take()
            return ("not", self.unary())
        e = self.atom()
        while self.peek() == "'":
            self.take()
            e = ("not", e)
        return e

    def atom(self):
        p = self.take() if self.peek() is not None else None
        if p is None:
            raise ValueError("unexpected end of function")
        if p == "(":
            e = self.or_()
            if self.take() != ")":
                raise ValueError("missing )")
            return e
        if p in ("0", "1"):
            return ("const", p == "1")
        if p[0].isalpha() or p[0] == "_":
            return ("var", p)
        raise ValueError(f"unexpected token {p!r}")


def parse_function(expr: str):
    return _Parser(_tokens(expr)).parse()


def variables(tree) -> set[str]:
    if tree[0] == "var":
        return {tree[1]}
    if tree[0] == "const":
        return set()
    return set().union(*(variables(t) for t in tree[1:]))


def evaluate(tree, env: dict) -> bool:
    k = tree[0]
    if k == "var":
        return env[tree[1]]
    if k == "const":
        return tree[1]
    if k == "not":
        return not evaluate(tree[1], env)
    a, b = evaluate(tree[1], env), evaluate(tree[2], env)
    return (a and b) if k == "and" else (a or b) if k == "or" else (a != b)


def truth_table(expr: str, inputs: list[str]) -> tuple:
    tree = parse_function(expr)
    extra = sorted(variables(tree) - set(inputs))  # state variables (IQ, IQN, ...)
    names = list(inputs) + extra
    if len(names) > 12:
        raise ValueError(f"function {expr!r} has too many inputs for a truth table")
    return tuple(evaluate(tree, dict(zip(names, bits))) for bits in itertools.product((False, True), repeat=len(names)))


# --------------------------------------------------------------- cells
LOGIC_TYPES = {"CORE", "BLOCK", "PAD", "PAD_INPUT", "PAD_OUTPUT", "PAD_INOUT", "CORE_TIEHIGH", "CORE_TIELOW"}


@dataclass
class Cell:
    name: str
    pins: dict  # pin -> {"direction": ..., "function": ...}
    lef_type: str = "CORE"
    liberty: bool = True
    _cls: tuple | None = field(default=None, repr=False)

    @property
    def inputs(self) -> list[str]:
        return sorted(p for p, v in self.pins.items() if v["direction"] in ("input", "inout"))

    @property
    def outputs(self) -> list[str]:
        return sorted(p for p, v in self.pins.items() if v["direction"] == "output")

    @property
    def physical(self) -> bool:
        if self.lef_type.startswith("PAD") or self.lef_type == "BLOCK":
            return False
        if not self.liberty:
            return self.lef_type not in LOGIC_TYPES
        return not self.outputs

    def function_class(self) -> tuple:
        if self._cls is None:
            ins = self.inputs
            outs = []
            for o in self.outputs:
                f = self.pins[o].get("function") or ""
                if f:
                    outs.append((o, truth_table(f, ins)))
                elif self.pins[o].get("state_function"):  # statetable cells: the same table, the same function
                    outs.append((o, ("state", self.pins[o]["state_function"], self.pins[o].get("statetable", ""),
                                     self.pins[o].get("clock_gate", ""))))
                else:
                    outs.append((o, ("opaque", self.name)))
            self._cls = (tuple(ins), tuple(outs))
        return self._cls

    @property
    def combinational(self) -> bool:
        """Outputs that are all functions of the input pins alone: no state
        variable (a flop's IQ), no statetable (a latch or clock gate)."""
        if not self.outputs:
            return False
        ins = set(self.inputs)
        for o in self.outputs:
            f = self.pins[o].get("function") or ""
            if not f or variables(parse_function(f)) - ins:
                return False
        return True

    @property
    def opaque(self) -> bool:
        """An output whose function is unknown: the cell equals no other."""
        return any(c[0] == "opaque" for _, c in self.function_class()[1])

    def _single(self):
        ins, outs = self.inputs, self.outputs
        if len(ins) != 1 or len(outs) != 1:
            return None
        f = self.pins[outs[0]].get("function") or ""
        return (ins[0], outs[0], truth_table(f, ins) if f else None)

    @property
    def is_buffer(self) -> bool:
        s = self._single()
        return bool(s and s[2] == (False, True))

    @property
    def buffer_pins(self) -> tuple[str, str]:
        s = self._single()
        return s[0], s[1]

    @property
    def is_inverter(self) -> bool:
        s = self._single()
        return bool(s and s[2] == (True, False))


class CellLibrary:
    def __init__(self, cells: dict[str, Cell]):
        self.cells = cells

    @classmethod
    def from_dict(cls, data: dict) -> "CellLibrary":
        """{cell: {"type": LEF type, "liberty": bool, "pins": {pin: {"direction", "function"}}}}"""
        return cls({n: Cell(n, v.get("pins", {}), v.get("type", "CORE"), v.get("liberty", True))
                    for n, v in data.items()})

    def __getitem__(self, name) -> Cell:
        try:
            return self.cells[name]
        except KeyError:
            raise KeyError(f"cell {name} not in the library description") from None

    def __contains__(self, name):
        return name in self.cells


QUERY_TCL = r"""
proc ::flow_cell_info {names} {
  set out {}
  foreach n $names {
    set m [[ord::get_db] findMaster $n]
    set type [expr {$m eq "NULL" ? "UNKNOWN" : [$m getType]}]
    set lc [lindex [get_lib_cells -quiet */$n] 0]
    set pins {}
    if {$lc ne ""} {
      foreach p [get_lib_pins -of_objects $lc] {
        if {[$p is_bus] || [$p is_bundle]} {
          set it [$p member_iterator]
          while {[$it has_next]} {
            set b [$it next]
            lappend pins [list [get_full_name $b] [sta::liberty_port_direction $b] [$b function]]
          }
          $it finish
          continue
        }
        lappend pins [list [get_property $p name] [sta::liberty_port_direction $p] [$p function]]
      }
    } elseif {$m ne "NULL"} {
      foreach mt [$m getMTerms] {
        lappend pins [list [$mt getName] [string tolower [$mt getIoType]] {}]
      }
    }
    set text {}
    if {$lc ne ""} {
      foreach p [get_lib_pins -of_objects $lc] {
        if {[sta::liberty_port_direction $p] eq "output" && [$p function] eq ""} {
          set text [::flow_cell_lib_text $n [get_property [$lc liberty_library] filename]]
          break
        }
      }
    }
    lappend out [list $n $type [expr {$lc ne ""}] $pins $text]
  }
  return $out
}
# the Liberty text of cell <name> in <file> (each file read once): for the
# attributes OpenSTA keeps to itself (state_function, statetable, clock gating)
proc ::flow_cell_lib_text {name file} {
  if {![info exists ::flow_lib_text($file)]} {
    if {[catch {set fh [open $file]} err]} { return {} }
    set ::flow_lib_text($file) [read $fh]
    close $fh
  }
  set t $::flow_lib_text($file)
  set a -1
  foreach head [list "cell (\"$name\")" "cell(\"$name\")" "cell ($name)" "cell($name)"] {
    set a [string first $head $t]
    if {$a >= 0} break
  }
  if {$a < 0} { return {} }
  # up to the next cell group
  if {[regexp -indices -start [expr {$a + 4}] {\n\s*cell\s*\(} $t e]} { return [string range $t $a [lindex $e 0]] }
  return [string range $t $a end]
}
"""


def query(session, masters) -> CellLibrary:
    """Cell descriptions for ``masters`` from the live session (Liberty via
    OpenSTA, LEF type via OpenDB)."""
    session.run(QUERY_TCL)
    data = {}
    for n, typ, has_lib, pins, *text in tcl_parse(session.value(f"::flow_cell_info {qlist(sorted(set(masters)))}")):
        pd = {}
        for p in pins:
            name, direction, function = (p + ["", ""])[:3] if isinstance(p, list) else (p, "", "")
            name = name.split("/")[-1]
            direction = {"bidirect": "inout", "tristate": "output"}.get(direction, direction)
            pd[name] = {"direction": direction, "function": function}
        if text and text[0]:
            for pin, attrs in state_attributes(text[0]).items():
                if pin in pd and not pd[pin]["function"]:
                    pd[pin].update(attrs)
        data[n] = {"type": typ, "liberty": has_lib == "1", "pins": pd}
    return CellLibrary.from_dict(data)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def state_attributes(cell_text: str) -> dict[str, dict]:
    """{output pin: {"state_function", "statetable", "clock_gate"}} from one
    cell's Liberty text, for the outputs that have a ``state_function``: the
    function, the cell's statetable (header and table) with whitespace runs
    made single spaces, and its ``clock_gating_integrated_cell`` kind."""
    cg = re.search(r'clock_gating_integrated_cell\s*:\s*"?([^";\s]+)', cell_text)
    st = re.search(r'statetable\s*\(([^)]*)\)\s*\{[^}]*?table\s*:\s*"((?:[^"\\]|\\.)*)"', cell_text, re.S)
    table = _norm(st.group(1) + ":" + st.group(2).replace("\\\n", "")) if st else ""
    out = {}
    pins = list(re.finditer(r'\bpin\s*\(\s*"?([^")\s]+)"?\s*\)', cell_text))
    for k, m in enumerate(pins):
        body = cell_text[m.end():pins[k + 1].start() if k + 1 < len(pins) else len(cell_text)]
        sf = re.search(r'state_function\s*:\s*"([^"]*)"', body)
        if sf:
            out[m.group(1)] = {"state_function": _norm(sf.group(1)), "statetable": table,
                               "clock_gate": cg.group(1) if cg else ""}
    return out
