"""``extensions.sift`` in a design file: its schema (registered with sipath) and the resolved settings."""
from __future__ import annotations

import copy

from sipath import registry, schema

F = schema.Field

PINS = {
    "se": F("str", "scan-enable port (created by sift_prep when the design lacks it); default scan_en"),
    "tm": F("str", "test-mode port; default test_mode (created only when a test-mode fix needs it; held at 1 in test)"),
    "test_clock": F("str", "clock port a test clock mux selects for clocks made by logic; default the first SDC clock"),
    "si": F("str", "scan-in port pattern, {} = chain number; default scan_in_{}"),
    "so": F("str", "scan-out port pattern, {} = chain number; default scan_out_{}"),
}
CHAINS = {
    "max": F("int", "most scan chains (ports are made for this many); default 1"),
    "max_length": F("int", "longest chain (OpenROAD set_dft_config -max_length)"),
    "clock_mixing": F("str", "no_mix: one clock and edge per chain; clock_mix: mixed", choices=("no_mix", "clock_mix")),
    "rebalance": F("bool", "scan_opt -rebalance_chains (default true)"),
}
CONSTRAINTS = {
    "hold": F("dict", "inputs held during test: {port: 0|1}; asynchronous resets driven by an input are added"),
    "mask_outputs": F("list[str]", "outputs never compared (name patterns)"),
}
ATPG = {
    "min_coverage": F("number", "fail sift_atpg below this test coverage (%)"),
    "timeout": F("number", "Quaigh time limit (s); default the run's tool timeout"),
}
REPLAY = {
    "sample": F("int", "patterns replayed on the gate-level netlist (0: all); default 0"),
    "jobs": F("int", "simulator processes in parallel; default 8"),
    "simulator": F("str", "verilator (every pattern, cell models from Liberty) or icarus (the PDK's cell models)",
                   choices=("verilator", "icarus")),
    "icarus_sample": F("int", "with verilator: patterns also replayed on Icarus with the PDK's models; default 64"),
    "period": F("number", "tester cycle of the STIL and the testbench (ns); default 100"),
}
TIMING = {
    "shift_period": F("number", "scan shift clock period (ns); default the design's longest clock period"),
    "io_delay": F("number", "scan-in input and scan-out output delay, a fraction of the period; default 0.2"),
    "modes": F("list[str]", "test modes sift_timing checks; default [shift, capture]"),
}
FIELDS = {
    "enable": F("bool", "false turns every SiFT step into a no-op (default true)"),
    "access": F("str", "how chains are reached: direct (scan ports); jtag and both come with the TAP",
                choices=("direct", "jtag", "both")),
    "chains": F("object", "scan chains", fields=CHAINS),
    "exclude": F("list[str]", "flip-flop instances never scanned (name patterns); dont_touch instances are also kept"),
    "pins": F("object", "test ports", fields=PINS),
    "fix": F("bool", "add test-mode logic for what the design rules find: set/reset gating, clock-gate test enable, "
             "test clock mux, latch opening, macro output blocking (default true)"),
    "constraints": F("object", "test-mode constraints", fields=CONSTRAINTS),
    "atpg": F("object", "test pattern generation", fields=ATPG),
    "replay": F("object", "pattern replay on the gate-level netlist", fields=REPLAY),
    "timing": F("object", "test-mode timing (sift_timing)", fields=TIMING),
    "boundary_scan": F("dict", "boundary scan (not in this release)"),
    "tap": F("dict", "JTAG TAP (not in this release)"),
}

DEFAULTS = {
    "enable": True,
    "access": "direct",
    "chains": {"max": 1, "max_length": None, "clock_mixing": "no_mix", "rebalance": True},
    "exclude": [],
    "pins": {"se": "scan_en", "tm": "test_mode", "si": "scan_in_{}", "so": "scan_out_{}", "test_clock": None},
    "fix": True,
    "constraints": {"hold": {}, "mask_outputs": []},
    "atpg": {"min_coverage": None, "timeout": None},
    "replay": {"sample": 0, "jobs": None, "simulator": "verilator", "icarus_sample": 64, "period": 100},
    "timing": {"shift_period": None, "io_delay": 0.2, "modes": ["shift", "capture"]},
    "boundary_scan": None,
    "tap": None,
}

registry.register_extension("sift", FIELDS)


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def settings(design) -> dict:
    """The design's ``extensions.sift`` over the defaults; refuses what this release does not do."""
    s = _merge(DEFAULTS, (getattr(design, "extensions", None) or {}).get("sift") or {})
    if s["access"] != "direct":
        raise ValueError(f"extensions.sift.access: {s['access']!r} needs the JTAG TAP, which this release does not "
                         "have yet; use direct")
    for k in ("boundary_scan", "tap"):
        if s.get(k):
            raise ValueError(f"extensions.sift.{k}: not in this release (planned for M2)")
    if int(s["chains"]["max"] or 1) < 1:
        raise ValueError("extensions.sift.chains.max must be at least 1")
    for k, v in (s["constraints"]["hold"] or {}).items():
        if v not in (0, 1):
            raise ValueError(f"extensions.sift.constraints.hold.{k}: {v!r}, expected 0 or 1")
    bad = [m for m in s["timing"]["modes"] or [] if m not in ("shift", "capture")]
    if bad:
        raise ValueError(f"extensions.sift.timing.modes: {bad}; known: shift, capture")
    return s


def port_name(pattern: str, k: int) -> str:
    return pattern.replace("{}", str(k))
