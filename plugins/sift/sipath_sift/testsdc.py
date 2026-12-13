"""Test-mode constraints: the shift and capture SDC that sift_timing checks.

Shift: scan enable 1; every clock port that clocks a scan flop gets a clock at
the shift period; scan-in and scan-out ports carry input and output delays;
other ports are false paths (they do not take part in shifting); held inputs
(asynchronous resets, ``constraints.hold``) are constants; port loads, drivers,
transitions and design-rule limits are the design SDC's.

Capture: the design's own SDC, then scan enable 0, held inputs constant, and
the scan ports constrained against the design's first clock.

With on-chip clock control (``occ`` in sift.json) shift runs on the slow
clock alone (the block's controller is held cleared by scan enable), and
capture is the at-speed capture: at_speed 1, so the design's clocks reach the
flops through the block's clock gate and mux at their functional period (the
gate's clock-gating check included); a stuck-at capture on the slow clock
times like a shift cycle with slower data paths, so it adds nothing.
"""
from __future__ import annotations

import re

from sipath.tools.openroad.tcl import q

_CLOCK = re.compile(r"create_clock\b(?P<args>[^\n]*)")
_PERIOD = re.compile(r"-period\s+([\d.eE+-]+)")
_NAME = re.compile(r"-name\s+(\{[^}]*\}|\"[^\"]*\"|\S+)")
_PORTS = re.compile(r"get_ports\s+(\{[^}]*\}|\"[^\"]*\"|[^\]\s]+)")
_UNCERTAINTY = re.compile(r"set_clock_uncertainty\s+(?:-\w+\s+)*([\d.eE+-]+)")
# the design's port environment and design-rule limits: the same in shift mode as in function
_ENVIRONMENT = re.compile(r"^[ \t]*(set_load|set_driving_cell|set_input_transition|set_max_transition|"
                          r"set_max_capacitance|set_max_fanout)\b[^\n]*", re.M)


def environment(sdc_text: str) -> list[str]:
    """The design SDC's one-line port-environment and design-rule statements (loads, drivers, transitions, limits)."""
    return [m.group(0).strip() for m in _ENVIRONMENT.finditer(sdc_text)]


def design_clocks(sdc_text: str) -> list[dict]:
    """create_clock statements with a literal period: [{name, period, ports}]."""
    out = []
    for m in _CLOCK.finditer(sdc_text):
        args = m.group("args")
        per = _PERIOD.search(args)
        if not per:
            continue
        ports = [p.strip("{}\"") for p in _PORTS.findall(args)]
        ports = [w for p in ports for w in p.split()]
        name = _NAME.search(args)
        out.append({"name": name.group(1).strip("{}\"") if name else (ports[0] if ports else None),
                    "period": float(per.group(1)), "ports": ports})
    return out


def _ports(names) -> str:
    return "[get_ports {" + " ".join(sorted(names)) + "}]"


def sta_name(pin: str) -> str:
    """A hierarchical pin name as an SDC pattern: brackets escaped (get_pins reads them as wildcards)."""
    return pin.replace("[", "\\[").replace("]", "\\]")


def data_pins(g, cells: list[str]) -> list[str]:
    """The functional data pins of scan flip-flops (next-state inputs other than scan-in and scan enable, e.g.
    D and DE): their setup and hold checks do not depend on scan enable in the Liberty, so shift mode cuts
    them."""
    from sipath.liberty import parse_function, variables
    out = []
    for inst in cells:
        c = g.cell(inst)
        sp = c.scan_pins or {}
        skip = {sp.get("si"), sp.get("se"), c.seq.var, c.seq.var_n}
        out += [f"{inst}/{p}" for p in sorted(variables(parse_function(c.seq.next_state)) - skip)]
    return out


def shift(db_: dict, inputs: list[str], outputs: list[str], design_sdc: str, period: float | None,
          io_delay: float, functional_pins: list[str] = ()) -> tuple[str, float]:
    """The shift-mode SDC and the period used. ``inputs``/``outputs``: the design's port names (buses by name);
    ``functional_pins``: scan flip-flop data pins (``data_pins``), cut as false paths."""
    ports = db_["ports"]
    clocks = list(db_["constraints"].get("clocks") or [])
    if db_.get("occ"):
        clocks = [db_["occ"]["slow"]]
    if not clocks:
        raise ValueError("no clock port drives the scan flip-flops")
    found = design_clocks(design_sdc)
    if period is None:
        period = max((c["period"] for c in found), default=None)
        if period is None:
            raise ValueError("no create_clock -period in the design SDC: set extensions.sift.timing.shift_period")
    unc = _UNCERTAINTY.search(design_sdc)
    holds = {p: v for p, v in (db_["constraints"].get("hold") or {}).items() if p not in clocks}
    si, so = list(ports["si"]), list(ports["so"])
    lines = [f"# SiFT shift mode: {ports['se']} = 1, shift clock period {period:g} ns"]
    names = []
    for c in clocks:
        name = f"sift_shift_{c}"
        names.append(name)
        lines.append(f"create_clock -name {name} -period {period:g} [get_ports {q(c)}]")
    if unc:
        lines.append(f"set_clock_uncertainty {unc.group(1)} [all_clocks]")
    env = environment(design_sdc)
    if env:
        lines += ["# the design's port environment and limits", *env]
    lines.append(f"set_case_analysis 1 [get_ports {q(ports['se'])}]")
    lines += [f"set_case_analysis {v} [get_ports {q(p)}]" for p, v in sorted(holds.items())]
    d = io_delay * period
    lines.append(f"set_input_delay {d:g} -clock {names[0]} {_ports(si)}")
    lines.append(f"set_output_delay {d:g} -clock {names[0]} {_ports(so)}")
    test = {ports["se"], *si, *so, *clocks, *holds}
    other_in = [p for p in inputs if p not in test]
    other_out = [p for p in outputs if p not in test]
    if other_in:
        lines.append(f"set_false_path -from {_ports(other_in)}")
    if other_out:
        lines.append(f"set_false_path -to {_ports(other_out)}")
    if functional_pins:
        lines.append("# functional data pins of the scan flip-flops: not on a shift path")
        lines.append("set_false_path -to [get_pins {" + " ".join(sta_name(p) for p in functional_pins) + "}]")
    return "\n".join(lines) + "\n", period


def capture(db_: dict, design_sdc: str, io_delay: float) -> str:
    """The capture-mode SDC: the design's, then scan enable 0, holds and scan-port delays."""
    ports = db_["ports"]
    clocks = list(db_["constraints"].get("clocks") or [])
    found = [c for c in design_clocks(design_sdc) if c["name"]]
    if not found:
        raise ValueError("no create_clock -period in the design SDC: capture mode has no clock to time against")
    ref = next((c for c in found if set(c["ports"]) & set(clocks)), found[0])
    holds = {p: v for p, v in (db_["constraints"].get("hold") or {}).items() if p not in clocks}
    occ = db_.get("occ")
    if occ:
        holds[occ["at_speed"]] = 1  # launch and capture through the clock control, at the functional period
    d = io_delay * ref["period"]
    lines = [design_sdc.rstrip(), "", f"# SiFT capture mode: {ports['se']} = 0"
             + (f", {occ['at_speed']} = 1 (at speed, through the clock control)" if occ else ""),
             f"set_case_analysis 0 [get_ports {q(ports['se'])}]"]
    lines += [f"set_case_analysis {v} [get_ports {q(p)}]" for p, v in sorted(holds.items())]
    lines.append(f"set_input_delay {d:g} -clock {ref['name']} {_ports(ports['si'])}")
    lines.append(f"set_output_delay {d:g} -clock {ref['name']} {_ports(ports['so'])}")
    return "\n".join(lines) + "\n"
