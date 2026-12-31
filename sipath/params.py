"""Step parameters, declared once: type, default, unit, allowed values, doc.

Every parameter a step reads is declared here. The declarations are used to

* check a variant before anything runs (unknown name, wrong type, value not
  allowed or out of range -> ValueError naming the step and the parameter);
* resolve the parameters an attempt sees: the variant's value, else the
  design file's ``step_defaults``, else the PDK description's
  ``step_defaults``, else the declared default (``ctx.params`` holds every
  declared parameter; the attempt records only what the variant gave);
* generate the reference documentation (``python3 -m sipath docs``) and the
  MCP ``describe_step`` schema.

A default of ``None`` means "not set": the step then uses what the doc says
(e.g. the design's own value).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .corner_policy import policy_error, resolve_policy

from .precheck_inventory import PRECHECK_INVENTORIES, precheck_inventory_error  # noqa: F401 (public API)

def _recipe_choices():
    from .recipes import ALIASES, names
    return names() + sorted(ALIASES)


TYPES = {"int": int, "float": (int, float), "bool": bool, "str": str, "list": list, "dict": dict}


@dataclass(frozen=True)
class Param:
    name: str
    type: str  # int | float | bool | str | list[str] | list[dict]
    default: Any
    doc: str
    unit: str = ""
    choices: tuple = ()  # allowed values (for a list: allowed items)
    min: float | None = None
    max: float | None = None
    validate: Any = None  # fn(value) -> an error text or None, for what type and choices cannot say

    def check(self, step: str, value) -> None:
        where = f"{step}.{self.name}"
        if value is None:
            return
        base, _, item = self.type.partition("[")
        want = TYPES[base]
        if isinstance(value, bool) and base in ("int", "float"):
            raise ValueError(f"{where}: expected {self.type}, got a bool ({value!r})")
        if not isinstance(value, want):
            raise ValueError(f"{where}: expected {self.type}, got {type(value).__name__} ({value!r})")
        values = value if base == "list" else [value]
        if item:
            it = TYPES[item.rstrip("]")]
            bad = [v for v in values if not isinstance(v, it)]
            if bad:
                raise ValueError(f"{where}: items must be {item.rstrip(']')}, got {bad[:3]!r}")
        if self.choices:
            bad = [v for v in values if v not in self.choices]
            if bad:
                raise ValueError(f"{where}: {bad[0]!r} is not one of {list(self.choices)}")
        for v in values:
            if self.min is not None and v < self.min:
                raise ValueError(f"{where}: {v!r} is below the minimum {self.min}")
            if self.max is not None and v > self.max:
                raise ValueError(f"{where}: {v!r} is above the maximum {self.max}")
        if self.validate is not None:
            err = self.validate(value)
            if err:
                raise ValueError(f"{where}: {err}")

    def schema(self) -> dict:
        base, _, item = self.type.partition("[")
        js = {"int": "integer", "float": "number", "bool": "boolean", "str": "string", "list": "array",
              "dict": "object"}
        out = {"type": js[base], "description": self.doc + (f" [{self.unit}]" if self.unit else "")}
        if item:
            out["items"] = {"type": js[item.rstrip("]")]}
            if self.choices:
                out["items"]["enum"] = list(self.choices)
        elif self.choices:
            out["enum"] = list(self.choices)
        if self.min is not None:
            out["minimum"] = self.min
        if self.max is not None:
            out["maximum"] = self.max
        if self.default is not None:
            out["default"] = list(self.default) if isinstance(self.default, tuple) else self.default
        return out


SIGNOFF_CHECKS = ("drc", "density", "lvs", "antenna", "setup", "hold", "drv", "annotation", "unconstrained",
                  "harness")
SIGNOFF_REQUIRED = ("drc", "density", "lvs", "antenna", "setup", "hold", "drv", "annotation", "harness")
# opt-in (need the Magic image, config magic_image): a second DRC engine and the stream-out XOR
SIGNOFF_OPTIONAL = ("magic_drc", "xor", "lvs_full", "lvs_netgen")

GDS_CHECKS = ("drc", "density", "magic_drc", "xor", "lvs", "lvs_netgen")
TIMING_CHECKS = ("setup", "hold", "drv", "annotation", "unconstrained")


def streams_gds(checks):
    return any(c in checks for c in GDS_CHECKS)


def signoff_jobs(checks):
    """Potential parallel jobs. All timing checks share one STA process."""
    jobs = [c for c in GDS_CHECKS if c in checks]
    if "lvs_full" in checks and "lvs" in checks:
        jobs.append("lvs_full")
    if any(c in checks for c in TIMING_CHECKS):
        jobs.append("sta")
    return jobs


# Plugins share the top-level signoff report with these fields. Core verdict
# identities must also remain unambiguous when reading reports without plugins.
def reserved_signoff_name(name: str) -> bool:
    return (name in {"equivalence", "precheck", "signoff", "timing", "checks", "required", "pass",
                     "verification_scope", "approved_abstracts",
                     "failures", "failure_ids", "seconds", "gds", "feol_fill", "corners_squared", "end_jogs_dropped"}
            or name.startswith(("precheck:", "signoff evidence")))


_ITERS = "detailed-router iterations"
_FAIL = "fail the attempt when setup or hold is not met after the step"

def _abc_sweep_error(v: str) -> str | None:
    """Why ``v`` names no recipe set (checked before a run, not inside the synthesis container)."""
    from . import recipes
    if v in ("auto", "off") or v in recipes.SETS:
        return None
    bad = [n.strip() for n in v.split(",") if n.strip() and recipes.ALIASES.get(n.strip(), n.strip()) not in recipes.names()]
    if bad or not v.strip(","):
        return (f"{bad[0] if bad else v!r} is not auto, off, {', '.join(sorted(recipes.SETS))} or a recipe "
                f"(python3 -m sipath docs lists them)")
    return None


STEP_PARAMS: dict[str, list[Param]] = {
    "chip_signoff": [
        Param("profile", "str", None, "assembled-chip evidence profile (relative to design YAML, absolute in Python). See docs/chip-signoff.md"),
    ],
    "synth": [
        Param("abc", "str", None, "one ABC recipe instead of abc_sweep (sipath/synth_recipes: 18 measured in "
              "shalan/synth_flow, plus area_map and speed_sizing; aliases delay, area, speed)",
              choices=tuple(_recipe_choices())),
        Param("abc_sweep", "str", "auto", "recipes mapped in this attempt, the netlist picked by synth_select "
              "(least area meeting timing, else synth_fallback's pick): auto (the delay set plus area_map), delay, "
              "area, balanced (synth_flow's top 5 each), off (delay_map_resyn alone), or recipe names separated "
              "by commas (one string, not a list)", validate=_abc_sweep_error),
        Param("synth_fallback", "str", "best_slack", "when no recipe meets timing at synthesis: best_slack (the "
              "fastest netlist; measured best end to end, docs/synthesis.md), knee (of the slack/area front, else "
              "best slack) or least_area",
              choices=("knee", "best_slack", "least_area")),
        Param("map_corner", "str", None, "corner whose Liberty dfflibmap and ABC map with: a corner name, typical, "
              "or (default) the timing corner, the slow one (bench: 12/16 designs meet timing against 10 at typical)"),
        Param("synth_abc", "bool", False, "keep Yosys's generic ABC pass in synth (default: synth -noabc, as "
              "synth_flow; measured mixed: better on aes, worse on gcd8)"),
        Param("abc_target", "str", "none", "ABC delay target ({D} in the recipe): none (measured best on most "
              "designs), period (the SDC clock), or a number of ps"),
        Param("abc_target_clock", "str", None, "the clock whose period abc_target: period stands for; default: the "
              "first the SDC creates that is not virtual, with a warning when others have another period"),
        Param("abc_period_ps", "float", None, "the period abc_target: period stands for, instead of the SDC's (read "
              "as text when it is literal and the only clock, else evaluated by OpenSTA before mapping)",
              unit="ps", min=1),
        Param("abc_wire_load", "bool", False, "ABC sizing (buffer, upsize, dnsize, stime) with the Liberty's "
              "wire-load model (-c; built into delay_map and delay_map_resyn)"),
        Param("abc_boundary", "bool", True, "give ABC the driving cell and output load (the SDC's, else the PDK's "
              "boundary defaults for a macro)"),
        Param("synth_opts", "list[str]", (), "front-end options: booth, adder=kogge-stone|han-carlson|sklansky, "
              "noshare, nofsm, noalumacc, opt_dff_sat, opt_full"),
        Param("keep_names", "bool", True, "name registers after the wire they drive (acc[3]_reg) through "
              "flattening"),
        Param("frontend", "str", "auto", "RTL reader: yosys (read_verilog -sv), slang (read_slang: full "
              "SystemVerilog; the image's Yosys must have it), auto (slang for .sv sources when available)",
              choices=("auto", "yosys", "slang")),
        Param("retime", "bool", False, "retime registers in generic synthesis (abc -dff, what synth -retime "
              "ran); flops with asynchronous set/reset are not moved"),
        Param("clock_gating", "bool", False, "insert integrated clock-gating cells (Yosys clockgate, Yosys 0.46 or "
              "later): each set of at least clock_gating_min_flops flops sharing a clock and an enable gets one ICG "
              "from the mapping Liberty (the smallest; the dont-use list applies) and loses its enables"),
        Param("clock_gating_min_flops", "int", 3, "fewest flops sharing a clock and an enable that get a clock gate "
              "(clockgate -min_net_size)", min=1),
        Param("verilator", "str", "auto", "Verilator lint (--lint-only -Wall): auto (when Verilator is found: "
              "host, native tool or image), on (required), off; errors fail, warnings counted by code",
              choices=("auto", "on", "off")),
        Param("timing", "bool", True, "estimate the netlist's setup slack (OpenSTA at timing_corner with the SDC "
              "and the Liberty's wire-load model): synth_wns_ns, synth_tns_ns, for scoring synthesis variants"),
        Param("timing_corner", "str", None, "corner of the estimate (default: the worst-setup corner of the "
              "PDK's optimize_corners, e.g. ss_max)"),
        Param("lint", "bool", True, "lint the RTL first (implicit nets, hierarchy, undriven / multiply driven "
              "nets, combinational loops are errors)"),
        Param("lint_strict", "bool", False, "fail on any lint warning (Yosys or Verilator)"),
        Param("equiv", "str", "auto", "check the netlist against the RTL: auto (registers paired by name, "
              "every pair proven by induction and equal after reset, or by induction over undefined values when not: "
              "no depth bound; pairs left unproven, neither holding, or a timeout: bounded), "
              "bounded (equal outputs within the equiv_depth bound from reset, every input sequence; on a timeout, "
              "induction), induct (induction only) or off", choices=("auto", "bounded", "induct", "off")),
        Param("equiv_depth", "int", 10, "bounded equivalence from reset: one cycle per unit for a single clock "
              "domain, two samples per unit for multiple domains", min=1),
        Param("equiv_undef_steps", "int", 3, "longest induction over undefined values, in cycles, when the base "
              "from reset does not hold (the RTL's never-set registers undefined, the netlist's in any state)",
              min=1),
        Param("equiv_reset", "str", None, "reset port and active level, e.g. rst_n:0 (default: found, in any case, "
              "among rst_n, resetn, reset_n, rstn, nrst, rst_ni, presetn, hresetn, aresetn, arst_n (active 0), "
              "rst, reset, arst (active 1); the level as the RTL uses the port when it says only one: "
              "negedge or if (!port) active 0, posedge or if (port) active 1)"),
        Param("equiv_timeout", "int", 600, "time limit of each method (bounded SAT, induction, its base, "
              "induction over undefined values); reached: inconclusive (reported, not passed)", unit="s", min=1),
        Param("equiv_on_timeout", "str", "warn", "when the equivalence check is inconclusive (timed out, "
              "signal pairs induction left unproven, or pairs not equal after reset): warn (the step passes, the "
              "run's verification verdict is inconclusive), fail (the step fails), or pass (accepted: the verdict "
              "counts the check as passed and notes the timeout)", choices=("warn", "fail", "pass")),
        Param("port_buffers", "bool", True, "buffer assignments between ports (off: a port-to-port assignment "
              "stays one net with two pins, e.g. a wrapper output tied to a frame loopback input)"),
    ],
    "floorplan": [],
    "macros": [
        Param("method", "str", "random", "macro placement: seeded random search with orientation search (random), "
              "OpenROAD's rtl_macro_placer (mpl), or Team Macro Polo's CD-LNS placer from the Partcl/HRT challenge "
              "(cdlns; needs placer_python), or facing banks sharing input bits (bus)",
              choices=("random", "mpl", "cdlns", "bus")),
        Param("bus_min_bits", "int", 4, "distinct shared data nets needed to form a facing group (bus)", min=2),
        Param("bus_ports", "list[str]", None, "input bus names without bit indices (bus). Default matches "
              "D, DI, DIN, DATA, WDATA, DATA_IN and D_IN, including port numbers, ignoring case"),
        Param("placer_seconds", "float", 120.0, "budget of the cdlns placer (seconds of work: see placer_budget)",
              unit="s", min=1),
        Param("placer_budget", "str", "work", "how the cdlns placer counts its budget: work (a clock that advances "
              "with the placer's own work: the same input and seed give the same placement on any machine) or time "
              "(the wall clock, as the placer was written: results vary with the machine's speed and load)",
              choices=("work", "time")),
        Param("seed", "int", 0, "random seed of the search"),
        Param("samples", "int", 40, "candidate locations tried per autoplaced macro", min=1),
        Param("orients", "list[str]", None, "orientations to try; default: each macro's orients, else its orient",
              choices=("R0", "R90", "R180", "R270", "MX", "MY", "MXR90", "MYR90")),
        Param("channel", "float", None, "minimum space between facing macros; default: the design's "
              "macro_channel", unit="um", min=0),
        Param("pin_clearance", "float", None, "free space in front of a macro edge with signal pins; default: "
              "the design's macro_pin_clearance", unit="um", min=0),
        Param("analog_guard", "float", None, "extra space around analog macros; default: the design's "
              "analog_guard", unit="um", min=0),
        Param("analog_weight", "float", 4.0, "weight of analog-net wirelength in the search objective", min=0),
        Param("evaluate", "bool", True, "score the result with a quick place + route (macro_quick score)"),
        Param("quick_density", "float", 0.6, "placement density of the quick evaluation", min=0.05, max=1.0),
        Param("target_util", "float", 0.25, "target utilization given to rtl_macro_placer (method mpl)",
              min=0.01, max=1.0),
    ],
    "physical": [],
    "gls": [
        Param("testbench", "str", None, "SystemVerilog testbench relative to the implementation SDC"),
        Param("models", "list[str]", [], "ordered cell and macro HDL models relative to that SDC"),
        Param("stimulus", "list[str]", [], "data files staged by basename in the simulation directory"),
        Param("sim_top", "str", "tb", "simulation top module"),
        Param("dut", "str", "dut", "direct instance name of the delivered design in sim_top"),
        Param("seed", "int", 1, "testbench +SIPATH_SEED value", min=0, max=2147483647),
        Param("waveform", "bool", True, "retain DUT VCD (always enabled for SDF)"),
        Param("timeout_s", "int", 300, "time limit for each simulator process", min=1),
        Param("sdf", "str", None, "optional delay-only SDF for the selected signoff netlist"),
        Param("corner", "str", None, "named corner of the supplied SDF"),
        Param("delay", "str", "typ", "delay triplet selection", choices=("min", "typ", "max")),
        Param("netlist_sha256", "str", None, "expected SHA-256 of the netlist used to generate SDF"),
        Param("sdf_sha256", "str", None, "expected SHA-256 of the selected SDF"),
    ],
    "place": [
        Param("density", "float", 0.55, "global placement target density", min=0.05, max=1.0),
        Param("blockages", "list[dict]", None, "partial placement blockages: [{box: [x0, y0, x1, y1] (um), "
              "max_density: % (default 50)}] that global placement fills to at most max_density (e.g. from a "
              "heatmap's hotspots); removed before legalization (fixed taps inside one fail check_placement), so "
              "legalization and the checkpoint do not see them"),
        Param("seed", "int", None, "global placement random seed; default: the tool's"),
        Param("routability_driven", "bool", True, "routability-driven global placement (ORFS's default; off "
              "left aes too congested to route)"),
        Param("improve_placement", "bool", True, "after detailed placement: improve_placement -max_displacement "
              "\"5 1\" and optimize_mirroring, as ORFS (skipped with fences)"),
        Param("timing_driven", "bool", True, "timing-driven global placement (off for designs whose pins are far "
              "from the cells, e.g. a mostly empty harness wrapper: repair_design then buffers the long wires)"),
        Param("repair_tie_fanout", "bool", True, "one tie cell per load, placed next to it"),
        Param("remove_buffers", "bool", False, "remove the netlist's buffers before placement"),
        Param("max_util", "float", None, "utilization limit for repair_design / repair_timing", min=0.01, max=1.0),
        Param("pin_max_wire", "float", 400.0, "harness designs: longest wire left on a signal pin's buffer chain "
              "(the nets from each pin through its buffers repaired with this wire length limit: a wrapper's pad "
              "nets run millimetres; longer wires end at the capacitance limit or collect antenna diodes, which "
              "count as fanout); 0: no limit", unit="um", min=0),
        Param("congestion_check", "bool", True, "global route after placement and record the congestion"),
        Param("congestion_margin", "float", 0.0, "extra layer capacity reduction for the congestion check",
              min=0, max=1),
    ],
    "cts": [
        Param("distance_between_buffers", "float", None, "clock-tree buffer spacing", unit="um", min=1),
        Param("sink_clustering_size", "int", None, "maximum sinks per clock-tree cluster", min=1),
        Param("sink_clustering_levels", "int", None, "clock-tree sink pre-clustering levels", min=1),
        Param("lift_clock_gates", "str", "loops", "combinational cells among a clock net's sinks (AND/OR clock "
              "gates, clock muxes) kept out of the tree while it is built and joined to the net's root after it: "
              "loops (those in a combinational timing loop, which crash this OpenROAD's CTS), all, or none",
              choices=("loops", "all", "none")),
        Param("max_slew", "float", None, "slew ceiling for CTS's wire-segment characterization "
              "(configure_cts_characterization -max_slew); set with max_cap: OpenROAD ignores either one alone and "
              "takes both from the buffer's Liberty", unit="ns", min=0.001),
        Param("max_cap", "float", None, "capacitance ceiling for CTS's characterization "
              "(configure_cts_characterization -max_cap); set with max_slew", unit="pF", min=0.0001),
    ],
    "route_analog": [
        Param("iters", "int", 20, _ITERS + " for the analog nets", min=1),
        Param("guard", "bool", True, "routing obstructions around the frozen analog wiring so digital wires keep "
              "the analog NDR spacing (the router keeps only the minimum spacing from special wiring)"),
        Param("shield_tie_um", "float", 30.0, "longest strap from a shield to ground when no ground shape crosses "
              "it (analog_shield)", unit="um", min=0),
    ],
    "route_digital": [
        Param("feedback_bins", "int", 0, "collect pre-antenna detailed-route vias and DRC markers for a "
              "placement retry (bins per core side, 0 disables)", min=0, max=128),
        Param("detailed", "bool", True, "detailed routing; off: stop after global routing and its repair, with "
              "PPA from global-route parasitics (explore mode)"),
        Param("iters", "int", 64, _ITERS, min=1),
        Param("max_drc", "int", 0, "routing DRC violations allowed", min=0),
        Param("antenna_repair", "bool", True, "insert diodes for antenna violations; false: no diodes "
              "(nor the antenna_rounds), and violations are allowed and reported: signoff's antenna check gives "
              "the worst ratio against its limit (leave antenna out of signoff's require to sign off with them)"),
        Param("antenna_rounds", "int", 3, "antenna repair rounds", min=0),
        Param("max_antenna", "int", 0, "antenna violations allowed", min=0),
        Param("pin_access", "bool", False, "pin access analysis before global routing, as ORFS (off: with it "
              "this OpenROAD build segfaults in a post-route repair_antennas after a re-route, mcu8)"),
        Param("crash_bundle", "bool", False, "save a local pre-repair ODB, SDC, guides and replay bundle "
              "before post-global-route repair (opt-in: tens of MB per attempt); never a selectable checkpoint"),
        Param("repair_after_grt", "bool", True, "repair timing on global-route parasitics, then re-route "
              "incrementally"),
        Param("fail_on_violation", "bool", False, _FAIL),
    ],
    "route_repair": [
        Param("guard_repair", "bool", False, "require extracted setup, hold and electrical improvement without "
              "regressing any violation class. Retry from the parent with rounds 0 on rejection"),
        Param("rounds", "int", 2, "post-route timing repair rounds on extracted parasitics (a failure of "
              "OpenROAD's incremental global router inside repair retries the attempt with 0)", min=0),
        Param("max_patch_nets", "int", None, "nets changed by repair above which the design is routed again "
              "instead of patched (default: a quarter of the signal nets, at least 40)", min=0),
        Param("drv_sizing", "bool", True, "also size up the drivers of nets whose standard cells see slew or "
              "capacitance within the PDK's repair margins of the limits on extracted parasitics, and buffer a "
              "driver already at its largest size, when any pin is over a limit (estimates miss some: wires "
              "doubled by detours; aes at 8 ns: 499 slow-corner slew violations after routing, none on the "
              "estimates); false: timing repair only"),
        Param("setup_repair", "bool", True, "repair setup by sizing on extracted parasitics; a pass whose "
              "re-route leaves the worst slack worse than it found it (by more than 1 ps) is retried without "
              "it (aes at 3.6 ns: 3,280 cells sized, cell area +15%, worst slack -2.32 to -2.67 ns after "
              "the re-route); hold repair and driver sizing run either way"),
        Param("drv_passes", "int", 3, "with drv_sizing: route_repair passes in all, each a fresh process from the "
              "previous one (<step>_2, <step>_3), while slew or capacitance violations remain: legalizing the "
              "sized drivers moves neighbours, and their re-routed nets can cross the limit; none after a pass "
              "with rounds 0 or one that changed no cell", min=1),
        Param("drv_max_util", "float", 0.9, "with drv_sizing: no further route_repair pass when the cells, grown "
              "again by as much as the last pass added, would take more than this share of the core (legalization "
              "fails above 100%, DPL-0038); the passes stop and the limit is reported as not met by sizing in this "
              "core", min=0.1, max=1.0),
        Param("antenna_repair", "bool", True, "insert diodes for antenna violations; false: no diodes "
              "(nor the antenna_rounds), and violations are allowed and reported: signoff's antenna check gives "
              "the worst ratio against its limit (leave antenna out of signoff's require to sign off with them)"),
        Param("antenna_rounds", "int", 3, "antenna repair rounds", min=0),
        Param("max_antenna", "int", 0, "antenna violations allowed", min=0),
        Param("fillers", "list[str]", None, "cells for the empty sites (default: the PDK's fill list, decaps "
              "first); e.g. fill cells only where most rows are empty and decaps would only add LVS devices"),
        Param("iters", "int", 64, _ITERS, min=1),
        Param("max_drc", "int", 0, "routing DRC violations allowed", min=0),
        Param("fail_on_violation", "bool", False, _FAIL),
    ],
    "fill": [
        Param("layers", "list[str]", None, "layers to fill (default: every layer in the fill rules for a "
              "top-level design, else those up to the design's top routing layer). An embedded macro cannot "
              "fill above max_route_layer"),
        Param("area", "list[float]", None, "fill only inside [x0, y0, x1, y1] (default: the PDK's "
              "signoff.fill_area: die, each layer its rules' space_to_outline from the edge, or core)", unit="um"),
        Param("feol", "bool", True, "also the transistor layers' fill (IHP: Activ, GatPoly) where the PDK gives "
              "signoff.feol_fill_deck: signoff runs the deck on the streamed GDS, which has the cells' layouts"),
    ],
    "integrate": [
        Param("assembly_views", "bool", False, "publish checked OpenFrame netlists, pad models and wrapper "
              "corner references for post-integration verification"),
        Param("drc", "bool", False, "full-chip KLayout DRC of the assembled chip (slow; the frame's IO cells "
              "carry their own waivers)"),
        Param("drc_required", "bool", True, "gate verification on post-seal DRC markers when enabled. "
              "Set false for an explicitly informational survey of frame rules"),
        Param("seal_ring", "bool", False, "add the harness's seal ring (frame.seal_ring) as the frame's "
              "compositor does, centred on the die (its opening may be smaller than the die, so it can sit on "
              "the die's outer band); the chip check requires it placed once, centred, touching none of the "
              "frame's shapes on any layer, and reports its opening"),
    ],
    "precheck": [
        Param("skip", "list[str]", [], "cf-precheck checks to skip (its names, e.g. lvs, xor)"),
        Param("magic_drc", "bool", False, "include cf-precheck's optional Magic DRC check"),
        Param("fail_on_violation", "bool", True, "fail the step when a check fails (results are written either way)"),
    ],
    "ppa": [
        Param("margin", "float", 0.05, "margin added to the achievable clock period in the suggested one",
              min=0, max=1),
    ],
    "views": [
        Param("corners", "list[str]", None, "analysis corners to write a timing Liberty for (default: all)"),
        Param("bloat_occupied_layers", "bool", True, "abstract LEF: layers the design uses are blocked whole "
              "(a parent routes over the macro only on layers it leaves free)"),
        Param("check_corner_order", "bool", True, "fail when the timing models disagree across corners: arcs "
              "missing from some, or a faster corner (process ff < tt < ss, voltage no lower, interconnect no "
              "slower) slower than a slower one on any delay arc; arcs with an entry at or below zero (a "
              "difference of two delays, e.g. a gated clock output's opposite-edge arc) are left out and listed"),
        Param("corner_order_skip", "list[str]", None, "pin or related-pin patterns (fnmatch) of further arcs to "
              "leave out of the corner-order check"),
    ],
    "extract": [
        Param("require_grid_connected", "bool", True, "fail when check_power_grid finds a supply net not "
              "connected to its terminals; false only records it (grid_connected). Always enabled for disabled "
              "rails, PDN obstructions, skip_trim or a power domain with a region"),
        Param("max_analog_coupling_ff", "float", None, "fail when an analog net's coupling to digital nets "
              "(sum, worst corner) exceeds this", unit="fF", min=0),
        Param("max_analog_aggressor_ff", "float", None, "fail when one digital net couples more than this onto "
              "an analog net (worst corner)", unit="fF", min=0),
        Param("fail_on_violation", "bool", False, _FAIL),
    ],
    "signoff": [
        Param("checks", "list[str]", SIGNOFF_CHECKS, "checks to run (opt-in: magic_drc and xor need the Magic "
              "image; lvs_full runs the PDK's full-device LVS deck and needs lvs and no black boxes; lvs_netgen is a "
              "second LVS engine: Magic's extraction compared by Netgen, as LibreLane and ChipFoundry's precheck do)",
              choices=SIGNOFF_CHECKS + SIGNOFF_OPTIONAL),
        Param("require", "list[str]", SIGNOFF_REQUIRED + SIGNOFF_OPTIONAL, "checks whose failure fails signoff "
              "(of those run)", choices=SIGNOFF_CHECKS + SIGNOFF_OPTIONAL),
        Param("fail_on_violation", "bool", True, "fail the attempt when a required check fails (signoff.json "
              "is written either way)"),
        Param("approved_abstracts", "list[str]", None, "exact set of approved abstract DRC and black-box "
              "LVS instance names. An empty list requires complete views"),
        Param("magic_drc_input", "str", "gds", "layout input to Magic DRC. A DEF read excludes metal fill",
              choices=("gds", "def")),
        Param("drc_split", "bool", True, "run the PDK's DRC rule groups (signoff.drc_groups) as concurrent "
              "processes and merge their reports"),
    ],
    "eco": [
        Param("ops", "list[dict]", None, "ECO operations: {op: resize, inst, master} or {op: buffer, net, "
              "master, loads?, name?}"),
        Param("max_patch_nets", "int", 25, "touched nets above which the design is routed again instead of "
              "patched", min=0),
        Param("iters", "int", 64, _ITERS + " for the patch route", min=1),
        Param("max_drc", "int", 0, "routing DRC violations allowed after the ECO", min=0),
    ],
}
# each signoff check (or group of checks) as a step of its own: `- step: drc` runs signoff with those
# checks only (lvs_full brings the LVS reference netlist it compares against)
CHECK_STEPS = {"drc": ("drc",), "density": ("density",), "lvs": ("lvs",), "lvs_full": ("lvs", "lvs_full"),
               "antenna": ("antenna",), "timing": ("setup", "hold", "drv", "annotation", "unconstrained"),
               "magic_drc": ("magic_drc",), "xor": ("xor",), "lvs_netgen": ("lvs_netgen",), "harness": ("harness",)}
for _name, _checks in CHECK_STEPS.items():
    _req = tuple(c for c in SIGNOFF_REQUIRED + SIGNOFF_OPTIONAL if c in _checks)
    STEP_PARAMS[_name] = [
        Param("require", "list[str]", _req, "of these checks, those whose failure fails the step", choices=_checks),
        Param("fail_on_violation", "bool", True, "fail the attempt when a required check fails (signoff.json "
              "is written either way)")]
    if "drc" in _checks:
        STEP_PARAMS[_name].append(Param("drc_split", "bool", True, "run the PDK's DRC rule groups as concurrent "
                                        "processes and merge their reports"))
# the electrical (drv) gate's scope wherever the independent STA runs
_DRV_SCOPE = Param("drv_scope", "str", "core", "pins the drv check counts: core (standard cells, the PDK's limits; "
                   "IO-ring cells, hard macros and top-level ports reported apart in drv_excluded) or all (every "
                   "violator fails, macro and port pins against their Liberty and SDC limits)", choices=("core", "all"))
_LIBRARY_SLEW = Param("library_slew", "bool", False, "judge slew by the Liberty limits: the PDK's max_transition is "
                      "not applied and a set_max_transition left in the SDC fails the check (give signoff a "
                      "signoff_sdc without one)")
for _step in ("signoff", "timing"):
    STEP_PARAMS[_step] += [_DRV_SCOPE, _LIBRARY_SLEW,
        Param("timing_policy", "dict", None, "compare setup, hold, slew, cap and fanout against per-check "
              "corner glob lists. An empty list means advisory. Native signoff still checks all corners",
              validate=policy_error)]
for _step in ("place", "cts", "route_digital", "route_repair"):
    STEP_PARAMS[_step].append(Param("analysis_corners", "list[str]", None,
        "ordered optimization corner names for this step, overriding the PDK subset for this attempt only",
        validate=lambda xs: "provide distinct corner names" if not xs or len(set(xs)) != len(xs) else None))
# every OpenROAD step (not the tool steps synth and integrate) takes these
COMMON = (Param("threads", "int", None, "OpenROAD threads for this step's attempts (set_thread_count; signoff: "
                "also KLayout DRC); unset: the run's threads, shared among the attempts running at once", min=1),)
TOOL_STEPS = ("synth", "integrate", "precheck", "chip_signoff")
for _step, _ps in STEP_PARAMS.items():
    if _step not in TOOL_STEPS:
        _ps.extend(p for p in COMMON if p.name not in {q.name for q in _ps})
# heatmaps collected after the checkpoint is saved (sipath.tools.openroad.heatmap): what each step can give
HEATMAP_MAPS = ("placement", "rudy", "routing", "pin", "power", "irdrop")
_HEATMAPS = {"place": ["placement", "rudy", "pin", "power"], "cts": ["placement", "rudy", "pin", "power"],
             "route_digital": ["placement", "rudy", "routing", "pin", "power"],
             "extract": ["placement", "rudy", "routing", "pin", "power", "irdrop"]}
for _step, _maps in _HEATMAPS.items():
    STEP_PARAMS[_step].append(Param(
        "heatmaps", "list[str]", _maps, "heatmaps written after the checkpoint is saved (gui::dump_heatmap; CSVs, "
        "summary metrics heatmap_<map>_peak|p95|hot_share, hotspots with their instances or nets); [] for none",
        choices=HEATMAP_MAPS))

DECLARED = {step: {p.name: p for p in ps} for step, ps in STEP_PARAMS.items()}
BUILTIN = {step: list(ps) for step, ps in STEP_PARAMS.items()}  # before any plugin registers (for the reference)


def check(step: str, variant: dict | None) -> None:
    """Raise ValueError for a parameter the step does not declare, or a value
    of the wrong type, not allowed or out of range."""
    if step not in DECLARED:
        raise ValueError(f"unknown step {step!r}; known: {sorted(DECLARED)}")
    if variant is None:
        return
    if not isinstance(variant, dict):
        raise ValueError(f"{step}: parameters must be a dict, not {variant!r}")
    decl = DECLARED[step]
    bad = sorted(set(variant) - set(decl))
    if bad:
        raise ValueError(f"{step}: unknown parameter(s) {bad}; known: {sorted(decl) or 'none'}")
    for k, v in variant.items():
        decl[k].check(step, v)


def check_defaults(where: str, table: dict | None) -> None:
    """Check a ``step_defaults`` table ({step: {param: value}})."""
    if not table:
        return
    if not isinstance(table, dict):
        raise ValueError(f"{where}: step_defaults must be a mapping of step -> parameters")
    for step, vals in table.items():
        try:
            check(step, vals)
        except ValueError as e:
            raise ValueError(f"{where} step_defaults: {e}") from e


def resolve(step: str, given: dict, pdk=None, design=None) -> dict:
    """Every declared parameter of ``step``: the given value, else the
    design's step_defaults, else the PDK's, else the declared default. A step
    that declares nothing (or an unknown function name) gets ``given``."""
    decl = DECLARED.get(step)
    if not decl:
        return dict(given)
    out = {}
    layers = [given, (getattr(design, "step_defaults", None) or {}).get(step) or {},
              (getattr(pdk, "step_defaults", None) or {}).get(step) or {}]
    for name, p in decl.items():
        for layer in layers:
            if name in layer:
                out[name] = layer[name]
                break
        else:
            out[name] = list(p.default) if isinstance(p.default, tuple) else p.default
    if step == "extract" and (getattr(design, "pdn", None) and design.pdn.requires_connectivity()
                              or any(x.get("region") for x in getattr(design, "power_domains", None) or [])):
        out["require_grid_connected"] = True
    out.update({k: v for k, v in given.items() if k not in decl})
    if pdk is not None and "analysis_corners" in decl and out["analysis_corners"] is not None:
        pdk.for_analysis(out["analysis_corners"])  # diagnose typos even in explore mode
        if getattr(pdk, "explore_only", False):
            out["analysis_corners"] = list(pdk.optimize_corners)
    if pdk is not None and "timing_policy" in decl and out["timing_policy"] is not None:
        resolve_policy(out["timing_policy"], [c.name for c in pdk.signoff_corners()])
    return out


def resolve_defaults(pdk, design):
    """Validate each source against this PDK even if overridden or outside the active chain."""
    if pdk is None:
        return
    for source in (pdk, design):
        for step, values in (getattr(source, "step_defaults", None) or {}).items():
            if values and any(key in values for key in ("timing_policy", "analysis_corners")):
                try:
                    resolve(step, values, pdk, design)
                except ValueError as exc:
                    raise ValueError(f"step_defaults.{step}: {exc}") from exc


def step_schema(step: str) -> dict:
    """JSON Schema of one variant of ``step``."""
    return {"type": "object", "additionalProperties": False,
            "properties": {p.name: p.schema() for p in STEP_PARAMS[step]}}


def markdown() -> str:
    """Reference tables of the built-in steps' parameters (plugins document their own)."""
    out = ["## Step parameters", "",
           "Set per attempt in `variants` (design file `flow:` or MCP `run_step`), or as defaults in a design "
           "file's or PDK description's `step_defaults: {step: {param: value}}`. Resolution: variant, then "
           "design, then PDK, then the default below.", ""]
    for step, ps in BUILTIN.items():
        out.append(f"### {step}")
        out.append("")
        if not ps:
            out += ["No parameters.", ""]
            continue
        out += ["| parameter | type | default | allowed | description |", "|---|---|---|---|---|"]
        for p in ps:
            d = "–" if p.default is None else (", ".join(p.default) if isinstance(p.default, tuple)
                                               else str(p.default).lower() if isinstance(p.default, bool)
                                               else str(p.default))
            allowed = ", ".join(map(str, p.choices)) if p.choices else (
                f"{'' if p.min is None else p.min}..{'' if p.max is None else p.max}"
                if p.min is not None or p.max is not None else "")
            unit = f" [{p.unit}]" if p.unit else ""
            out.append(f"| `{p.name}` | {p.type} | {d} | {allowed} | {p.doc}{unit} |")
        out.append("")
    return "\n".join(out)


BLOCKAGE_MAX_DENSITY = 50  # place.blockages: a blockage's max_density when it gives none (%)


def blockage_density(blockage: dict) -> float:
    """The max_density (%) a place.blockages entry gets: its own, else BLOCKAGE_MAX_DENSITY. The one rule for
    what OpenROAD is given and what adapt_place counts as already blocked (#127)."""
    md = blockage.get("max_density")
    return BLOCKAGE_MAX_DENSITY if md is None else md
