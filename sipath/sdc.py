"""SDC read without a tool: the clock ports a constraints file defines.

``clock_ports(path)`` returns the ports of its ``create_clock ... [get_ports X]``
commands, following simple ``set name value`` variables (ORFS writes
``set clk_port_name clk`` ... ``create_clock ... $clk_port``). Virtual clocks
(no port) are left out. Anything it cannot resolve gives no port, never a guess.
"""
from __future__ import annotations

import os
import re

_SET = re.compile(r"^\s*set\s+(\w+)\s+(.+?)\s*$")
_PORTS = re.compile(r"get_ports\s+(?:-\w+\s+)*(\{[^}]*\}|\"[^\"]*\"|[^\]\s]+)")  # options (-quiet) first


# A file-independent subset of Tcl. Other Tcl runs normally, and resume
# recomputes its results. Braced SDC arguments here are data, including buses.
_CONSTRAINTS = set("""
    create_clock create_generated_clock group_path set_clock_groups set_clock_latency
    set_clock_transition set_clock_uncertainty set_disable_timing set_driving_cell
    set_false_path set_ideal_network set_input_delay set_input_transition set_load
    set_max_capacitance set_max_delay set_max_fanout set_max_transition set_min_delay
    set_multicycle_path set_output_delay set_propagated_clock set_case_analysis
    set_clock_sense set_timing_derate set_units
""".split())
_ATOM = r"(?:[-+.\w/:*?]+|\{[^{}\\]*\})"
_QUERY = rf"\[(?:get_ports|get_pins|get_clocks|get_cells|get_nets|all_clocks|all_inputs|all_outputs|all_registers|current_design)(?:[ \t]+{_ATOM})*\]"
_ARGUMENTS = re.compile(rf"(?:[ \t]+(?:{_ATOM}|{_QUERY}))*")
_SOURCE = re.compile(r'(?:source|read_sdc)\s+(?:\{([^{}\\]+)\}|"([^"$\[\]\\]+)"|([-\w/.:+]+))')


def dependencies(*roots, allow_missing_roots=False):
    """Literal transitive paths and scripts whose external inputs are unknown.

    Bare relative Tcl paths depend on the tool's working directory, which can
    differ by attempt. Leave those and computed paths to the interpreter.
    """
    entries = {os.path.abspath(p) for p in roots if p}
    pending, visited, files, opaque = list(entries), set(), set(), set()
    while pending:
        path = pending.pop()
        if path in visited:
            continue
        visited.add(path)
        try:
            with open(path, encoding="utf-8") as stream:
                lines = stream.read().replace("\\\n", " ").split("\n")
        except (OSError, UnicodeError):
            if not (allow_missing_roots and path in entries and not os.path.exists(path)):
                opaque.add(path)
            continue
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            source = _SOURCE.fullmatch(line)
            if source:
                child = next(word for word in source.groups() if word is not None)
                if os.path.isabs(child) and os.path.normpath(child) == child:
                    files.add(child)
                    pending.append(child)
                    continue
            command = re.match(r"\w+", line)
            if not (command and command[0] in _CONSTRAINTS and _ARGUMENTS.fullmatch(line[command.end():])):
                opaque.add(path)
    return sorted(files), sorted(opaque)


def _subst(text: str, env: dict[str, str]) -> str:
    return re.sub(r"\$\{?(\w+)\}?", lambda m: env.get(m.group(1), m.group(0)), text)


def clock_ports(path: str) -> list[str]:
    """Clock ports of the ``create_clock`` commands of an SDC file, in order, each once."""
    env: dict[str, str] = {}
    out: list[str] = []
    with open(path, errors="replace") as f:
        text = f.read().replace("\\\n", " ")  # continued lines
    for line in text.splitlines():
        line = line.split("#", 1)[0] if not line.lstrip().startswith("#") else ""
        m = _SET.match(line)
        if m:
            env[m.group(1)] = _subst(m.group(2), env).strip()
            continue
        if not re.match(r"^\s*create_clock\b", line):
            continue
        for p in _PORTS.findall(_subst(line, env)):
            for name in p.strip("{}\"").split():
                if not name.startswith("$") and name not in out:
                    out.append(name)
    return out
