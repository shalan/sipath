"""Two-state cell models from Liberty, for Verilator.

Each cell the netlist uses becomes a small module: combinational outputs as
``assign`` from their Liberty ``function``; a flip-flop as one ``always`` block
on its clock edge and its asynchronous clear and preset (clear first); a latch
as a level-sensitive ``always``; an integrated clock gate as its enable latch
and the gating AND (or OR); a macro as its pins with outputs at 0 (test mode
blocks them). Cells without outputs (fill, tap, decap, diode) and cells missing
from Liberty with no connections become empty modules. Three-state outputs and
macros with bus pins are refused: replay them on Icarus.

These models come from the same Liberty functions as the ATPG test view, so a
replay on them checks the chains, the shift order and the pattern mapping; the
Icarus sample on the PDK's Verilog models checks the functions themselves.
"""
from __future__ import annotations

import re

from sipath.liberty import parse_function, variables

from .cut import _verilog_expr

_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


class Unsupported(ValueError):
    pass


def _edge(expr: str) -> tuple[str, str]:
    """('posedge'|'negedge', pin) for a one-pin clock or async expression (CLK, !CLK_N, (!RESET_B))."""
    e = expr.replace(" ", "").strip("()")
    neg = e.startswith("!")
    pin = e.lstrip("!").strip("()")
    if not _ID.fullmatch(pin):
        raise Unsupported(f"edge expression {expr!r} is not one pin")
    return ("negedge" if neg else "posedge"), pin


def cell_module(c) -> str:
    """The Verilog module of one Liberty cell."""
    from .drc import is_macro
    ins, outs = c.inputs, c.outputs
    if any(c.pins[o].get("three_state") for o in outs):
        raise Unsupported(f"{c.name}: three-state output")
    ports = ins + outs
    lines = [f"module {c.name} ({', '.join(ports)});"]
    lines += [f"  input {p};" for p in ins] + [f"  output {p};" for p in outs]
    ref = lambda v: v  # noqa: E731
    if c.clock_gate:
        cg = c.cg_pins
        kind = c.clock_gate
        if cg is None or not (kind.startswith("latch_posedge") or kind.startswith("latch_negedge")):
            raise Unsupported(f"{c.name}: clock gate {kind!r}")
        en = " | ".join(cg["enable"] + cg["test"]) or "1'b0"
        pos = kind.startswith("latch_posedge")
        lines.append("  reg en;")
        lines.append(f"  always @* if ({'!' if pos else ''}{cg['clock']}) en = {en};")
        lines.append(f"  assign {cg['out']} = " + (f"{cg['clock']} & en;" if pos else f"{cg['clock']} | ~en;"))
        lines.append("endmodule")
        return "\n".join(lines)
    if is_macro(c):
        if any(c.pins[p].get("bus") for p in ports):
            raise Unsupported(f"{c.name}: macro with bus pins")
        lines += [f"  assign {o} = 1'b0;" for o in outs]
        lines.append("endmodule")
        return "\n".join(lines)
    if c.is_latch:
        s = c.seq
        lines.append(f"  reg {s.var};")
        lines.append(f"  wire {s.var_n} = ~{s.var};")
        body = []
        for fn, val in ((s.clear, "1'b0"), (s.preset, "1'b1")):
            if fn:
                body.append(f"if ({_verilog_expr(parse_function(fn), ref)}) {s.var} = {val};")
        body.append(f"if ({_verilog_expr(parse_function(s.clock), ref)}) {s.var} = "
                    f"{_verilog_expr(parse_function(s.next_state), ref)};")
        lines.append("  always @*\n    " + "\n    else ".join(body))
    elif c.seq is not None:
        s = c.seq
        lines.append(f"  reg {s.var};")
        lines.append(f"  wire {s.var_n} = ~{s.var};")
        edge, clk = _edge(s.clock)
        sens = [f"{edge} {clk}"]
        body = []
        for kind, fn, val in (("clear", s.clear, "1'b0"), ("preset", s.preset, "1'b1")):
            if not fn:
                continue
            e, pin = _edge(fn)
            sens.append(f"{e} {pin}")
            cond = pin if e == "posedge" else f"!{pin}"
            body.append(f"if ({cond}) {s.var} <= {val};")
        nxt = _verilog_expr(parse_function(s.next_state), ref)
        body.append(f"{s.var} <= {nxt};")
        lines.append(f"  always @({' or '.join(sens)})")
        lines.append("    " + "\n    else ".join(body))
    for o in outs:
        fn = c.pins[o].get("function")
        if not fn:
            raise Unsupported(f"{c.name}.{o}: no function")
        lines.append(f"  assign {o} = {_verilog_expr(parse_function(fn), ref)};")
    lines.append("endmodule")
    return "\n".join(lines)


def models(g) -> str:
    """Models for every cell type in the graph's netlist."""
    out, seen = [], set()
    for inst in g.mod.instances:
        if inst.cell in seen:
            continue
        seen.add(inst.cell)
        c = g.lib.get(inst.cell)
        if c is None:
            if inst.conns:
                raise Unsupported(f"{inst.cell}: no Liberty view")
            out.append(f"module {inst.cell} ();\nendmodule")
            continue
        out.append(cell_module(c))
    return "// SiFT: two-state cell models from Liberty (sipath_sift.simmodels)\n" + "\n\n".join(out) + "\n"
