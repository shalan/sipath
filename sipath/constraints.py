"""Clocks and I/O conditions of synthesis, as OpenSTA evaluates them (#737).

ABC takes one delay target, one driving cell and one output load. ``abc_inputs`` finds them. An SDC that states
them literally (one clock, one value for all ports) is read as text. Any other SDC (Tcl arithmetic, a sourced
file, several or generated clocks, loads per port) is evaluated by OpenSTA on a quickly mapped netlist first.
The synthesized netlist's own evaluation (``parse``) then has to agree with what ABC was given (``differences``).
"""
from __future__ import annotations

import math
import os
import re

from .sdc import _split_tcl, clock_arguments, clock_commands

SCHEMA = 1  # of the record parse() returns: outputs["constraints"] of a synth attempt
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_CLOCKS = ("create_clock", "create_generated_clock")
_BOUNDARY = ("set_driving_cell", "set_load")
# commands that run other text, or decide whether what follows runs
_INDIRECT = {"source", "read_sdc", "eval", "uplevel", "proc", "namespace", "interp", "rename", "return", "exit"}


class Computed(ValueError):
    """The SDC does not state the value literally; the message says why."""


# ------------------------------------------------------------------ the SDC as text
def _plain(word: str) -> str:
    return word[1:-1] if (word[:1], word[-1:]) in (("{", "}"), ('"', '"')) else word


def _commands(text: str, wanted) -> list[tuple[list[str], dict]]:
    """(words, variables) of every ``wanted`` command, if all of them stand at the top level of the script."""
    lines = clock_commands(text)
    if not lines and text.strip():
        raise Computed("its Tcl is incomplete")
    env: dict[str, str | None] = {}
    found = []
    for line in lines:
        words = _split_tcl(line, words=True)
        head = words[0].removeprefix("::")
        if head in wanted:
            found.append((words, dict(env)))
        elif head in _INDIRECT:
            raise Computed(f"it uses {head}")
        elif any(re.search(rf"\b{name}\b", line) for name in wanted):
            raise Computed(f"it runs {next(n for n in wanted if re.search(rf'{n}', line))} inside {head}")
        elif re.search(r"\b(?:return|exit)\b", line):
            raise Computed(f"it can stop inside {head}")
        elif head == "set" and len(words) == 3:
            env[words[1]] = None if words[1] in env or re.search(r"[$\[\\]", words[2]) else _plain(words[2])
        else:  # a loop or a condition may assign variables, incr and append change one
            for name in re.findall(r"\b(?:set|incr|append|lappend)\s+(\w+)", line):
                env[name] = None
    return found


def _number(word: str, env: dict, what: str) -> float:
    value = word if word.startswith("{") else _plain(word)
    if name := re.fullmatch(r"\$(?:(\w+)|\{(\w+)\})", value):
        value = env.get(name[1] or name[2])
    value = _plain(value or "")
    if not _NUMBER.fullmatch(value) or not math.isfinite(float(value)):
        raise Computed(f"{what} is computed ({word})")
    return float(value)


def literal_period_ps(text: str) -> float:
    """The period of an SDC with exactly one clock, on a port or pin, with a literal period; else Computed."""
    found = _commands(text, _CLOCKS)
    if len(found) != 1 or found[0][0][0].removeprefix("::") != "create_clock":
        raise Computed(f"it has {len(found)} clock commands" if found else "it creates no clock at its top level")
    words, env = found[0]
    period, sources = clock_arguments(" ".join(words))
    if period is None or not sources:
        raise Computed("its clock is virtual or has no plain -period")
    ps = _number(period, env, "the clock period") * 1000
    if ps <= 0:
        raise Computed("the clock period is not positive")
    return ps


def literal_boundary(text: str) -> tuple[str | None, float | None]:
    """(driving cell, output load in the SDC's unit) of an SDC with at most one ``set_driving_cell`` for all
    inputs and one ``set_load`` for all outputs (None: it has no such command); else Computed."""
    cell = load = None
    seen = set()
    for words, env in _commands(text, _BOUNDARY):
        head = words[0].removeprefix("::")
        if head in seen:
            raise Computed(f"it has several {head} commands")
        seen.add(head)
        args, positional = iter(words[1:]), []
        for word in args:
            if head == "set_driving_cell" and word == "-lib_cell":
                cell = _plain(next(args, ""))
            elif head == "set_driving_cell" and word in ("-pin", "-library"):
                next(args, None)
            elif word.startswith("-") and not _NUMBER.fullmatch(word):
                if word != "-pin_load":  # -min, -rise, -wire_load, ...: several values
                    raise Computed(f"{head} uses {word}")
            else:
                positional.append(word)
        ports = "[all_inputs]", "[all_inputs -no_clocks]"
        if head == "set_load":
            if len(positional) != 2:
                raise Computed("set_load has an unusual form")
            load, ports = _number(positional[0], env, "the output load"), ("[all_outputs]",)
        if not positional or " ".join(positional[-1].split()) not in ports:
            raise Computed(f"{head} is not for all ports")
        if head == "set_driving_cell" and (not cell or "$" in cell or "[" in cell):
            raise Computed("the driving cell is computed")
    return cell and cell.split("/")[-1], load


# ------------------------------------------------------------------ the SDC as evaluated
_EVALUATE = r"""
set __ev [open @EVALUATED@ w]
if {[catch {
  @CLOCKS@
  puts $__ev "CLOCKS $__ck_o"
  puts $__ev "INPUTS [lmap p [all_inputs -no_clocks] {get_full_name $p}]"
  puts $__ev "OUTPUTS [lmap p [all_outputs] {get_full_name $p}]"
  write_sdc -no_timestamp -digits 6 @APPLIED@
  set __f [open @APPLIED@]; set __t [read $__f]; close $__f
  # the clocks that reach the source pin of each generated clock (a port has no such property)
  foreach {- __n __s} [regexp -all -inline -line \
      {^create_generated_clock -name (\S+).*? -source \[get_pins \{([^\}]*)\}\]} $__t] {
    puts $__ev "MASTER [list $__n [lmap c [get_property [get_pins $__s] clocks] {get_name $c}]]"
  }
} __err]} { puts $__ev "FAILED [string map {\n { }} $__err]" }
close $__ev
"""


def _evaluated(applied: str) -> str:
    """The file with the evaluation, next to the SDC as applied. Not the tool's output: OpenROAD garbles lines
    longer than 4 KiB there, and a list of ports soon is."""
    return os.path.splitext(applied)[0] + ".evaluated"


def read_tcl(sdc: str) -> str:
    """Tcl that reads ``sdc`` in a script of its own, watched as a flow session does it."""
    from .tools.openroad.tcl import SDC_WATCH, read_sdc
    return SDC_WATCH + read_sdc(sdc)


def evaluate_tcl(applied: str) -> str:
    """Tcl that records the evaluation of the SDC read before: it resolves the generated clocks and writes the
    constraints as ``applied`` and the file ``parse`` reads. Its own failure is recorded, and fails nothing."""
    from .tools.openroad.ops.report import CLOCKS_TCL
    from .tools.openroad.tcl import q
    evaluated = q(_evaluated(applied))
    return f"file delete {q(applied)} {evaluated}\n" + _EVALUATE.replace("@CLOCKS@", CLOCKS_TCL.strip()).replace(
        "@APPLIED@", q(applied)).replace("@EVALUATED@", evaluated)


def _names(word: str) -> list[str]:
    """Object names in a write_sdc argument: ``[get_ports {a}]`` or ``[list [get_clocks {a}] ...]``."""
    return [m[1] if m[1] is not None else m[2]
            for m in re.finditer(r"\[get_\w+\s+(?:\{([^}]*)\}|([^\s\]]+))\]", word)]


def _applied(text: str) -> dict:
    """What write_sdc's text says of the ports, the generated clocks and the clocks' relations."""
    loads, cells, generated, relations = {}, {}, {}, []
    for line in clock_commands(text):
        words = _split_tcl(line, words=True)
        head, args = words[0], words[1:]
        options = {w: args[i + 1] if i + 1 < len(args) else "" for i, w in enumerate(args) if w.startswith("-")}
        if head == "set_load":
            kind = "wire" if "-wire_load" in args else "pin"
            value = next((float(w) for w in args if _NUMBER.fullmatch(w)), None)
            for port in _names(args[-1]) if value is not None else ():
                loads.setdefault(port, {})[kind] = max(value, loads.get(port, {}).get(kind, 0.0))
        elif head == "set_driving_cell" and options.get("-lib_cell"):
            for port in _names(args[-1]):
                cells[port] = _plain(options["-lib_cell"])
        elif head == "create_generated_clock":
            how = {k[1:]: float(options[k]) for k in ("-divide_by", "-multiply_by", "-duty_cycle")
                   if _NUMBER.fullmatch(options.get(k, ""))}
            how |= {k[1:]: _plain(options[k]) for k in ("-edges", "-edge_shift") if k in options}
            how |= {k[1:]: True for k in ("-invert", "-combinational") if k in options}
            generated[_plain(options.get("-name", ""))] = {
                "source_pin": next(iter(_names(options.get("-source", ""))), None),
                "master": next(iter(_names(options.get("-master_clock", ""))), None), "by": how}
        elif head == "set_clock_groups":
            kind = next((k[1:] for k in ("-asynchronous", "-logically_exclusive", "-physically_exclusive")
                         if k in args), "unknown")
            groups = [_names(args[i + 1]) for i, w in enumerate(args[:-1]) if w == "-group"]
            relations.append({"type": kind, "groups": groups})
        elif head == "set_false_path" and all("get_clocks" in options.get(k, "") for k in ("-from", "-to")):
            relations.append({"type": "false_path", "from": _names(options["-from"]), "to": _names(options["-to"])})
    return {"loads": {p: sum(v.values()) for p, v in loads.items()}, "cells": cells, "generated": generated,
            "relations": relations}


def _common(values: dict, ports: list) -> dict:
    """The value most ports have (ties: the larger), and how many have another."""
    count: dict = {}
    for p in ports:
        count[values.get(p)] = count.get(values.get(p), 0) + 1
    if not count:
        return {"value": None, "ports": 0, "others": 0}
    value = max(count, key=lambda v: (count[v], v is not None, v if v is not None else 0))
    return {"value": value, "ports": len(ports), "others": len(ports) - count[value]}


def parse(output: str, applied: str, unit_ff: float) -> dict:
    """The record of one evaluation, from the tool's ``output`` and the files it wrote (``applied``). ``unit_ff``: fF
    per capacitance unit of the SDC. Keys: ``clocks`` ({name, period_ns, waveform_ns, sources, virtual, generated}
    and for a generated clock master, source_pin, by; period_ns None: OpenSTA found no master clock for it),
    ``relations`` between clocks, ``boundary``, ``warnings`` (OpenSTA's, while it read the SDC) and
    ``unresolved`` (what it could not evaluate)."""
    from .tools.openroad.ops.report import parse_clocks
    from .tools.openroad.tcl import tcl_words
    try:
        with open(_evaluated(applied), errors="replace") as f:
            text = f.read()
    except OSError:
        text = ""
    value = {m[1]: m[2] for m in re.finditer(r"^(CLOCKS|INPUTS|OUTPUTS|FAILED) ?(.*)$", text, re.M)}
    read = re.search(r"^SIPATH_SDC_BEGIN$(.*?)^SIPATH_SDC_END$", output, re.M | re.S)
    warnings = list(dict.fromkeys(re.findall(r"^\[WARNING (STA-\d+\].*)$", read[1] if read else "", re.M)))
    rec: dict = {"schema": SCHEMA, "engine": "OpenSTA", "applied": applied,
                 "warnings": ["[" + w for w in warnings[:50]], "warning_count": len(warnings)}
    if "FAILED" in value or not {"CLOCKS", "INPUTS", "OUTPUTS"} <= set(value) or not os.path.isfile(applied):
        return {**rec, "error": value.get("FAILED") or "OpenSTA wrote no evaluation"}
    with open(applied, errors="replace") as f:
        sdc = _applied(f.read())
    clocks, unresolved = parse_clocks(value["CLOCKS"]), []
    masters = {name: tcl_words(found) for name, found in
               (tcl_words(m) for m in re.findall(r"^MASTER (.*)$", text, re.M))}
    for c in clocks:
        if not c["generated"]:
            continue
        g = sdc["generated"].get(c["name"], {})
        pin = g.get("source_pin")
        arriving = [m for m in masters.get(c["name"]) or
                    [x["name"] for x in clocks if any(src["name"] == pin for src in x["sources"])] if m != c["name"]]
        c.update(source_pin=pin, master=g.get("master") or (arriving[0] if len(arriving) == 1 else None),
                 by=g.get("by", {}))
        if not c["period_ns"]:
            c["period_ns"] = None
            unresolved.append(f"generated clock {c['name']}: no master clock reaches its source {pin}")
        elif not c["master"]:
            unresolved.append(f"generated clock {c['name']}: {len(arriving)} clocks reach its source {pin} and the "
                              "SDC names no -master_clock")
    inputs, outputs = tcl_words(value["INPUTS"]), tcl_words(value["OUTPUTS"])
    load = _common({p: round(v * unit_ff, 4) for p, v in sdc["loads"].items()}, outputs)
    cell = _common(sdc["cells"], inputs)
    known = [round(sdc["loads"].get(p, 0.0) * unit_ff, 4) for p in outputs]
    rec.update(clocks=clocks, relations=sdc["relations"], unresolved=unresolved, boundary={
        "driving_cell": cell["value"], "inputs": cell["ports"], "inputs_other": cell["others"],
        "load_ff": load["value"], "outputs": load["ports"], "outputs_other": load["others"],
        "load_range_ff": [min(known), max(known)] if known else None})
    return rec


# ------------------------------------------------------------------ one target and one boundary for ABC
def target_clock(clocks: list[dict], name: str | None = None) -> dict:
    """The clock ``abc_target: period`` stands for: ``name``, else the first one the SDC creates that is not
    virtual. ``ambiguous``: others have another period and none was named, so the choice is a guess."""
    real = [c for c in clocks if not c["virtual"]]
    if name:
        clock = next((c for c in real if c["name"] == name), None)
        if clock is None:
            raise ValueError(f"synth: abc_target_clock {name!r} is not a clock with a source in the SDC: "
                             f"{[c['name'] for c in real]}")
    else:
        clock = next((c for c in real if c["period_ns"]), None)
    if clock is None or not clock["period_ns"]:
        raise ValueError(f"synth: OpenSTA found no period for {f'the clock {name}' if name else 'any clock'} of the "
                         "SDC; set abc_period_ps")
    others = {c["name"]: c["period_ns"] for c in real if c["period_ns"] != clock["period_ns"]}
    return {"clock": clock["name"], "period_ps": round(clock["period_ns"] * 1000, 3), "others": others,
            "ambiguous": any(others.values()) and not name}


def failure(e: Exception) -> str:
    """One line on why the tool failed: its first error, with the SDC warnings that led to it. The exception holds
    only the end of the log, which is a Tcl stack trace."""
    text = str(e)
    if (log := re.search(r"\(log ([^\n]+?)\)", text)) and os.path.isfile(log[1]):
        with open(log[1], errors="replace") as f:
            text = f.read()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip(" >")]
    first = next((i for i, ln in enumerate(lines) if re.match(r"\[?ERROR\b", ln)), None)
    if first is None:
        return lines[-1][:300] if lines else type(e).__name__
    before = [ln for ln in lines[:first] if ln.startswith("[WARNING STA-")][-2:]
    return "; ".join([lines[first], *before])[:400]


def _pdk_boundary(pdk, d) -> tuple[str | None, float | None]:
    """The PDK's driving cell and output load for an embedded macro (a die's ports are pads: none)."""
    c = dict(pdk.constraints or {}) if d.mode == "macro" else {}
    cell = c["driving_cell"][0] if c.get("driving_cell") else None
    return cell, float(c["output_load"]) if c.get("output_load") is not None else None


def abc_inputs(d, pdk, p: dict, unit_ff: float, evaluate) -> dict:
    """What ABC is given and where it comes from: ``{target_ps, period_ps, driving_cell, load_ff, clock,
    target_from, boundary_from, evaluated_because, limits, notes}``. ``evaluate()`` returns ``parse``'s record of
    the SDC on a quickly mapped netlist; it is called only when the SDC does not state the values literally.
    ``limits``: what one target and one boundary leave out. ``notes``: what the user should look at."""
    from .synth import abc_target_ps, clock_period_ps
    mode, name, fixed = p.get("abc_target", "none"), p.get("abc_target_clock"), p.get("abc_period_ps")
    from_sdc = mode == "period" and not fixed
    if name and not from_sdc:
        raise ValueError("synth: abc_target_clock names the clock of abc_target: period; it has no effect with "
                         f"{'abc_period_ps' if mode == 'period' else f'abc_target: {mode}'}")
    with open(d.sdc, errors="replace") as f:
        text = f.read()
    out = {"target_ps": None, "period_ps": fixed, "driving_cell": None, "load_ff": None, "clock": None,
           "target_from": "none" if mode in (None, "", "none") else "abc_period_ps" if mode == "period" else "abc_target",
           "boundary_from": "none", "evaluated_because": [], "limits": [], "notes": []}
    why, boundary = out["evaluated_because"], None
    if from_sdc:
        out["target_from"] = "SDC text"
        try:
            if name:
                raise Computed("abc_target_clock names a clock")
            out["period_ps"] = literal_period_ps(text)
        except Computed as e:
            why.append(str(e))
    elif not fixed:
        out["period_ps"] = clock_period_ps(d.sdc)  # reported only; the synthesized netlist's evaluation replaces it
    if p.get("abc_boundary", True):
        try:
            cell, load = literal_boundary(text)
            pdk_cell, pdk_load = _pdk_boundary(pdk, d)
            out["boundary_from"] = "PDK" if cell is None and load is None else "SDC text"
            boundary = cell or pdk_cell, (load if load is not None else pdk_load or 0.0) * unit_ff
        except Computed as e:
            if str(e) not in why:
                why.append(str(e))
    if why:
        try:
            ev = evaluate()
            error = ev.get("error")
        except Exception as e:  # noqa: BLE001 - a tool failure: reported below, with what it means here
            ev, error = {}, failure(e)
        if error and from_sdc and not out["period_ps"]:
            raise ValueError(f"synth: abc_target=period needs the SDC's clock, and OpenSTA could not evaluate the "
                             f"SDC ({'; '.join(why)}): {error}; set abc_period_ps")
        if from_sdc and not out["period_ps"]:
            clock = target_clock(ev["clocks"], name)
            out.update(target_from="OpenSTA", period_ps=clock["period_ps"], clock=clock["clock"])
            _target_limits(out, clock)
            out["notes"] += ev["unresolved"]
        if p.get("abc_boundary", True) and boundary is None:
            if error:
                cell, load = _pdk_boundary(pdk, d)
                boundary = cell, (load or 0.0) * unit_ff
                out["boundary_from"] = "PDK"
                out["notes"].append(f"the SDC's driving cell and load could not be evaluated ({error}): ABC got the "
                                    f"PDK's {cell or 'none'}")
            else:
                b = ev["boundary"]
                boundary = b["driving_cell"], b["load_ff"] or 0.0
                out["boundary_from"] = "OpenSTA"
                _boundary_limits(out, b)
    if boundary and boundary[0]:
        out["driving_cell"], out["load_ff"] = boundary[0], round(boundary[1], 4)
    else:
        out["boundary_from"] = "none"
    out["target_ps"] = abc_target_ps(mode, out["period_ps"])
    return out


def _target_limits(out: dict, clock: dict):
    if clock["others"]:
        others = ", ".join(f"{n} {p:g} ns" if p else f"{n} unresolved" for n, p in clock["others"].items())
        out["limits"].append(f"ABC maps every path to one target, {clock['clock']}'s {clock['period_ps'] / 1000:g} "
                             f"ns; not modelled: {others}")
    if clock["ambiguous"]:
        out["notes"].append(f"abc_target: period is ambiguous: the clocks have different periods, and the first, "
                            f"{clock['clock']}, was taken; name one with abc_target_clock")


def _boundary_limits(out: dict, b: dict):
    if b["outputs_other"]:
        lo, hi = b["load_range_ff"]
        out["limits"].append(f"ABC gets one output load, {b['load_ff'] or 0:g} fF; {b['outputs_other']} of "
                             f"{b['outputs']} outputs have another ({lo:g} to {hi:g} fF)")
    if b["inputs_other"]:
        out["limits"].append(f"ABC gets one driving cell, {b['driving_cell']}; {b['inputs_other']} of {b['inputs']} "
                             "inputs have another or none")


def differences(used: dict, ev: dict) -> list[str]:
    """Where the evaluation of the synthesized netlist disagrees with what ABC was given (empty: nowhere)."""
    out = []
    if used["target_from"] in ("SDC text", "OpenSTA"):
        try:
            now = target_clock(ev["clocks"], used["clock"])["period_ps"]
        except ValueError as e:
            now = str(e)
        if not isinstance(now, float) or not math.isclose(now, used["period_ps"], rel_tol=1e-5):
            out.append(f"the delay target used {used['period_ps']:g} ps, the evaluated clock has "
                       f"{f'{now:g} ps' if isinstance(now, float) else now}")
    if used["boundary_from"] != "none":
        b = ev["boundary"]
        if b["inputs"] and used["driving_cell"] != b["driving_cell"]:
            out.append(f"the driving cell used {used['driving_cell']}, evaluated {b['driving_cell']}")
        if b["outputs"] and not math.isclose(used["load_ff"], b["load_ff"] or 0.0, rel_tol=1e-4, abs_tol=1e-3):
            out.append(f"the output load used {used['load_ff']:g} fF, evaluated {b['load_ff'] or 0:g} fF")
    return out
