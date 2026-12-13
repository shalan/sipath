"""``extensions.sift`` in a design file: its schema (registered with sipath) and the resolved settings."""
from __future__ import annotations

import copy

from sipath import registry, schema

F = schema.Field

PINS = {
    "se": F("str", "scan-enable port (created by sift_prep when the design lacks it); default scan_en"),
    "tm": F("str", "test-mode port; default test_mode (created only when a test-mode fix needs it; held at 1 in test)"),
    "test_clock": F("str", "clock port a test clock mux selects for clocks made by logic; default the first SDC clock"),
    "shift_clock": F("str", "at_speed.mode occ: the slow test clock port (shift, and stuck-at capture); default "
                     "sift_shift_clk (access: jtag: an internal net from the TAP's gated TCK)"),
    "at_speed": F("str", "at_speed.mode occ: the port that selects the on-chip launch and capture pulses (1) or the "
                  "slow clock (0) for capture; default sift_at_speed (access: jtag: an internal net, on under SCAN_AS)"),
    "si": F("str", "scan-in port pattern, {} = chain number; default scan_in_{}"),
    "so": F("str", "scan-out port pattern, {} = chain number; default scan_out_{}"),
}
CHAINS = {
    "max": F("int", "most scan chains (ports are made for this many); default 1"),
    "max_length": F("int", "longest chain (OpenROAD set_dft_config -max_length)"),
    "clock_mixing": F("str", "no_mix: one clock and edge per chain; clock_mix: mixed", choices=("no_mix", "clock_mix")),
    "rebalance": F("bool", "scan_opt -rebalance_chains (default true)"),
    "test_time_ms": F("float", "test-time target: sift_stitch makes the fewest chains (up to max) whose estimated "
                      "test time at extensions.sift.replay.period meets it (patterns estimated by sift_prep, plus 10 %)"),
}
CONSTRAINTS = {
    "hold": F("dict", "inputs held during test: {port: 0|1}; asynchronous resets driven by an input are added"),
    "mask_outputs": F("list[str]", "outputs never compared (name patterns)"),
}
ATPG = {
    "min_coverage": F("number", "fail sift_atpg below this test coverage (%)"),
    "timeout": F("number", "Quaigh time limit (s); default the run's tool timeout"),
    "estimate": F("bool", "estimate the pattern count in sift_prep (Quaigh on the prepared netlist, every flop "
                  "scanned), so sift_least_test_time can rank sift_stitch variants; always on with "
                  "chains.test_time_ms (default false)"),
    "faults": F("bool", "grade every stuck-at fault on the cell pins of the test view and say why each undetected "
                "one is not (sift_faults.json, the report's Faults section); default true"),
    "sat_conflicts": F("int", "ABC's conflict limit per fault proof (redundant or missed); default 100000"),
    "compact": F("bool", "keep only the patterns needed to detect every fault the whole set detects (with "
                 "faults); default true"),
    "transition": F("bool", "also make launch-on-capture transition-fault patterns (patterns_tdf.json, "
                    "sift_faults_tdf.json; two clock pulses at the functional period after each load, see at_speed); "
                    "default false"),
    "transition_min_coverage": F("number", "fail sift_atpg below this transition test coverage (%)"),
    "transition_random": F("int", "at most this many batches of 1,024 random transition patterns before SAT; "
                           "default 8"),
    "transition_sat_conflicts": F("int", "ABC's conflict limit per transition fault; default 10000"),
    "jobs": F("int", "ABC processes in parallel for transition patterns; default 8"),
}
AT_SPEED = {
    "mode": F("str", "how the two capture pulses are made: external (the tester pulses the clock port at the "
              "functional period), occ (on-chip clock control: sift_prep adds a clock gate, a clock mux and a pulse "
              "counter at each clock port; shift runs on pins.shift_clock, the pulses come from the functional "
              "clock; with access: jtag the TAP's SCAN_AS instruction selects them, its gated TCK is the slow clock)",
              choices=("external", "occ")),
    "domains": F("list[str]", "occ: the clock ports that get the clock control; default every SDC clock port "
                 "clocking scan flops"),
    "period": F("number", "the period of the launch and capture pulses (ns); default the clock's period in the "
                "design's SDC"),
}
REPLAY = {
    "sample": F("int", "patterns replayed on the gate-level netlist (0: all); default 0"),
    "jobs": F("int", "simulator processes in parallel; default 8"),
    "simulator": F("str", "verilator (every pattern, cell models from Liberty) or icarus (the PDK's cell models)",
                   choices=("verilator", "icarus")),
    "icarus_sample": F("int", "with verilator: patterns also replayed on Icarus with the PDK's models; default 64"),
    "period": F("number", "tester cycle of the STIL and the testbench (ns); default 100"),
    "jtag_sample": F("int", "with the chains through JTAG: patterns replayed through the TAP (0: all); default 8"),
}
TIMING = {
    "shift_period": F("number", "scan shift clock period (ns); default the design's longest clock period"),
    "io_delay": F("number", "scan-in input and scan-out output delay, a fraction of the period; default 0.2"),
    "modes": F("list[str]", "test modes sift_timing checks; default [shift, capture]"),
}
BOUNDARY = {
    "enable": F("bool", "boundary scan: a BC_1 cell on every functional pin but clocks and test pins, and the TAP "
                "(default false)"),
    "exclude": F("list[str]", "ports (name patterns) without a cell; clocks, inputs straight to asynchronous "
                 "set/reset, SiFT's test ports and the TAP's pins never have one"),
    "include": F("list[str]", "only port bits matching these patterns get a cell (a harness's used pads); the "
                 "others pass straight through"),
}
TAP_PINS = {k: F("str", f"TAP {k}: a new port of that name (default {k}), or a bit of one of the design's own "
                 "ports nothing uses (a harness's pad, e.g. gpio_in[9]; for tdo an output bit driven by a constant "
                 "or a loopback)") for k in ("tck", "tms", "tdi", "tdo", "trst_n")}
TAP_PINS["tdo_oeb"] = F("str", "an output bit of the design's own ports that SiFT drives with TDO's active-low "
                        "output enable (a pad's oeb, e.g. gpio_oeb[13]); default none")
TAP = {
    "pins": F("object", "the TAP's pins", fields=TAP_PINS),
    "idcode": F("str", "32-bit IDCODE, hex (bit 0 must be 1); default 0x00000001"),
    "tck_period": F("number", "TCK period (ns) of the BSDL and the JTAG self-test; default 100"),
}
FIELDS = {
    "enable": F("bool", "false turns every SiFT step into a no-op (default true)"),
    "access": F("str", "how chains are reached: direct (scan ports), both (scan ports and the TAP's SCAN "
                "instruction, with boundary scan), jtag (the TAP only: no test pins but the TAP's)",
                choices=("direct", "jtag", "both")),
    "chains": F("object", "scan chains", fields=CHAINS),
    "exclude": F("list[str]", "flip-flop instances never scanned (name patterns); dont_touch instances are also kept"),
    "pins": F("object", "test ports", fields=PINS),
    "fix": F("bool", "add test-mode logic for what the design rules find: set/reset gating, clock-gate test enable, "
             "test clock mux, latch opening, macro output blocking (default true)"),
    "constraints": F("object", "test-mode constraints", fields=CONSTRAINTS),
    "atpg": F("object", "test pattern generation", fields=ATPG),
    "at_speed": F("object", "at-speed (transition) test", fields=AT_SPEED),
    "replay": F("object", "pattern replay on the gate-level netlist", fields=REPLAY),
    "timing": F("object", "test-mode timing (sift_timing)", fields=TIMING),
    "boundary_scan": F("object", "IEEE 1149.1 boundary scan", fields=BOUNDARY),
    "tap": F("object", "the JTAG TAP that comes with boundary scan", fields=TAP),
}

DEFAULTS = {
    "enable": True,
    "access": "direct",
    "chains": {"max": 1, "max_length": None, "clock_mixing": "no_mix", "rebalance": True, "test_time_ms": None},
    "exclude": [],
    "pins": {"se": "scan_en", "tm": "test_mode", "si": "scan_in_{}", "so": "scan_out_{}", "test_clock": None,
             "shift_clock": "sift_shift_clk", "at_speed": "sift_at_speed"},
    "fix": True,
    "constraints": {"hold": {}, "mask_outputs": []},
    "atpg": {"min_coverage": None, "timeout": None, "estimate": False, "faults": True, "sat_conflicts": 100000,
             "compact": True, "transition": False, "transition_min_coverage": None, "transition_random": 8,
             "transition_sat_conflicts": 10000, "jobs": None},
    "at_speed": {"mode": "external", "period": None, "domains": None},
    "replay": {"sample": 0, "jobs": None, "simulator": "verilator", "icarus_sample": 64, "period": 100, "jtag_sample": 8},
    "timing": {"shift_period": None, "io_delay": 0.2, "modes": ["shift", "capture"]},
    "boundary_scan": {"enable": False, "exclude": [], "include": None},
    "tap": {"pins": {**{k: k for k in ("tck", "tms", "tdi", "tdo", "trst_n")}, "tdo_oeb": None}, "idcode": "0x00000001",
            "tck_period": 100},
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
    if s["access"] in ("both", "jtag") and not s["boundary_scan"]["enable"]:
        raise ValueError(f"extensions.sift.access: {s['access']} needs the TAP: set boundary_scan.enable")
    try:
        idc = int(str(s["tap"]["idcode"]), 16)
    except ValueError:
        raise ValueError(f"extensions.sift.tap.idcode: {s['tap']['idcode']!r} is not hex") from None
    if not 0 < idc < 1 << 32 or not idc & 1:
        raise ValueError(f"extensions.sift.tap.idcode: {s['tap']['idcode']!r}: 32 bits with bit 0 set (IEEE 1149.1)")
    s["tap"]["idcode_int"] = idc
    if int(s["chains"]["max"] or 1) < 1:
        raise ValueError("extensions.sift.chains.max must be at least 1")
    for k, v in (s["constraints"]["hold"] or {}).items():
        if v not in (0, 1):
            raise ValueError(f"extensions.sift.constraints.hold.{k}: {v!r}, expected 0 or 1")
    if s["at_speed"]["mode"] == "occ" and s["access"] == "both":
        raise ValueError("extensions.sift.at_speed.mode: occ works with access: direct or jtag, not both, for now")
    bad = [m for m in s["timing"]["modes"] or [] if m not in ("shift", "capture")]
    if bad:
        raise ValueError(f"extensions.sift.timing.modes: {bad}; known: shift, capture")
    return s


def port_name(pattern: str, k: int) -> str:
    return pattern.replace("{}", str(k))
