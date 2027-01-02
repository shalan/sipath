"""The design file, declared: every key with its type and doc.

Used to check a design file before anything is built (unknown keys and wrong
types are errors that name the key path), to write its JSON Schema
(``python3 -m sipath schema``) and the reference (``python3 -m sipath docs``).
A test keeps the declarations in step with the dataclasses they fill
(Design, Macro, Pad, Group, Datapath, PdnSpec, Strap, PadRules, Config).
"""
from __future__ import annotations

import os
from dataclasses import replace

from .fields import F, PIN_PLACEMENT, Field, check_object


DEFINE_FILE = {
    "file": F("path", "file relative to the design, included in RTL data", required=True),
    "quoted": F("bool", "wrap the path in Verilog double quotes", required=True),
}
DEFINE_DIRECTORY = {
    "directory": F("path", "relative directory of RTL data files, tracked recursively", required=True),
    "quoted": DEFINE_FILE["quoted"],
}

STRAP = {
    "layer": F("str", "routing layer", required=True),
    "width": F("number", "strap width (um)", required=True),
    "pitch": F("number", "strap pitch (um)", required=True),
    "offset": F("number", "offset of the first strap from the grid origin (um)"),
    "spacing": F("number", "Pair edge gap (um), defaults to tool spacing"),
    "starts_with": F("str", "First stripe polarity", choices=("POWER", "GROUND")),
}
PDN = {
    "starts_with": F("str", "First grid stripe", choices=("POWER", "GROUND")),
    "pin_layers": F("list[str]", "Grid pin layers, empty or omitted leaves -pins unset"),
    "ring_widths": F("point", "Widths (um) in ring_layers order"),
    "ring_spacings": F("point", "Spacings (um) in ring_layers order"),
    "ring_offsets": F("point", "Offsets (um) in ring_layers order"),
    "allow_out_of_die": F("bool", "Allow rings outside the die"),
    "enable_rails": F("bool", "Add followpin rails (default true)"),
    "skip_trim": F("bool", "Keep untrimmed PDN geometry"),
    "extend_to": F("str", "Stripe extent", choices=("core", "core_ring", "boundary")),
    "macro_halo": F("point", "Horizontal and vertical clearance (um) for boundary macro grids"),
    "obstructions": F("list[object]", "Block only during grid generation", fields={
        "layer": F("str", "PDK layer name", required=True), "box": F("box", "Rectangle (um)", required=True)}),
    "rail_layer": F("str", "standard-cell rail layer; default: the PDK's"),
    "rail_width": F("number", "rail width (um); default: the PDK's"),
    "straps": F("list[object]", "core straps, bottom to top; default: the PDK's", fields=STRAP),
    "connects": F("list[pair]", "layer pairs joined by vias; default: the PDK's"),
    "rings": F("bool", "core ring (default: on for a die with pads, off otherwise)"),
    "ring_connect_to_pads": F("bool", "join the core ring to the supply pads of the same net (default: on for a die with a ring)"),
    "ring_pad_layers": F("list[str]", "pad pin layers the ring may connect to"),
    "ring_layers": F("list[str]", "one horizontal and one vertical layer, in either order"),
    "ring_width": F("number", "ring width (um)"),
    "ring_spacing": F("number", "ring spacing (um)"),
    "ring_core_offset": F("number", "ring offset from the core (um)"),
    "macro_connects": F("list[pair]", "layer pairs joining macro pins to the grid"),
}
MACRO = {
    "inst": F("str", "instance name in the netlist", required=True),
    "lef": F("path", "abstract LEF (required unless views gives it)"),
    "sram": F("str", "one of the PDK's SRAM macros (the PDK description's sram table): lef and lib come "
                     "from the PDK"),
    "views": F("path", "a hardened macro's views directory (python3 -m sipath harden, or the views step): "
                       "lef, gds, lib, cdl, verilog_pwr and supplies come from its macro.yaml unless given here"),
    "allow_failed_signoff": F("bool", "use views whose own signoff failed (their macro.yaml records it): "
                                      "exploration only; refused otherwise"),
    "lib": F("lib", "Liberty: one file, or {corner or process: file}; null for none"),
    "location": F("point", "lower-left (um); null: autoplaced by the macros step"),
    "orient": F("str", "orientation", choices=("R0", "R90", "R180", "R270", "MX", "MY", "MXR90", "MYR90")),
    "orients": F("list[str]", "orientations the autoplacer may try"),
    "halo": F("number", "placement halo (um)"),
    "supplies": F("dict", "supply pin regex -> net"),
    "grid_stripes": F("list[object]", "macro power grid straps", fields=STRAP),
    "grid_connects": F("list[pair]", "macro grid layer pairs"),
    "grid_starts_with": F("str", "first macro grid stripe polarity; omitted keeps OpenROAD default", choices=("POWER", "GROUND")),
    "grid_halo": F("number", "macro grid halo (um)"),
    "supply_adapter": F("str", "supply pins pdngen leaves off the grid are connected by this adapter (a plugin's "
                               "registered name, or module:function) instead of the generic strap; what it draws "
                               "is checked like a strap"),
    "supply_adapter_options": F("dict", "options the supply adapter reads (req.options)"),
    "gds": F("path", "layout for signoff and the written GDS"),
    "cdl": F("path", "transistor/subcircuit netlist for LVS"),
    "verilog_pwr": F("path", "powered gate netlist for hierarchical Magic + Netgen LVS"),
    "lvs": F("str", "blackbox checks pin connections only. flatten expands the macro on both sides of "
             "standard-cell LVS with a supporting deck", choices=("blackbox", "flatten")),
    "abstract": F("bool", "signoff on the LEF abstract (DRC around it, LVS black box); the written GDS "
                          "still carries its GDS"),
    "analog": F("bool", "analog macro; null: decided from its nets and supplies"),
    "auto_blackbox": F("bool", "no lib: write a black-box Liberty model from the LEF (pins, directions, no timing "
                                "arcs); null: the design's auto_blackbox"),
}
PAD = {
    "inst": F("str", "pad instance name", required=True),
    "edge": F("str", "die edge", required=True, choices=("north", "south", "east", "west")),
    "order": F("int", "position along the edge (0 first)", required=True),
    "master": F("str", "IO cell master"),
}
PAD_RULES = {
    "max_outputs_per_io_pair": F("int", "output pads per VDDIO/VSSIO pair"),
    "min_core_supply_edges": F("int", "edges that need a core supply pair"),
    "require_io_supply_per_edge": F("bool", "a VDDIO/VSSIO pair on every edge with signal pads"),
    "require_supply_pairs_adjacent": F("bool", "supply pads next to their ground pad"),
    "analog_needs_analog_supply": F("bool", "analog pads need a VDDA/VSSA pair on their edge"),
    "analog_not_next_to_outputs": F("bool", "no analog pad next to an output pad"),
    "require_core_supply_connected": F("bool", "the core ring joins the supply pads, and pad_supplies puts one on VDD "
                                       "and one on VSS; false: something else feeds the power grid"),
}
GROUP = {
    "name": F("str", "group name", required=True),
    "prefix": F("str", "hierarchy prefix of the members", required=True),
    "kind": F("str", "fence: a region; cluster: packed together", required=True, choices=("fence", "cluster")),
    "box": F("box", "fence region (um)"),
    "utilization": F("number", "cluster packing density"),
}
DATAPATH = {
    "name": F("str", "structure name", required=True),
    "kind": F("str", "column, array or slices", required=True, choices=("column", "array", "slices")),
    "cells": F("list", "column: [inst]; array/slices: [[inst, ...], ...]", required=True),
    "origin": F("point", "lower-left of the structure (um)", required=True),
    "stage_gap": F("int", "sites between stage columns (slices)"),
    "rows_per_slice": F("int", "rows per slice (slices)"),
}
POWER_DOMAIN = {
    "name": F("str", "domain name", required=True),
    "supply": F("str", "its supply net (before supply_names)", required=True),
    "ground": F("str", "its return net; domains may share one", required=True),
    "voltage": F("number", "supply voltage (V), in whole millivolts", required=True),
    "always_on": F("bool", "stays powered when other domains are off"),
    "instances": F("list[str]", "standard cells: hierarchical paths (u_aon, u_sys.u_wake), each with everything "
                                "below it; the domain on VDD/VSS owns the cells no path names"),
    "region": F("box", "the box (um) for the rows and rails of its standard cells; required with instances, "
                       "except in the domain on VDD/VSS"),
    "macros": F("list[str]", "hard macros by instance name, * and ? only; every macro needs one domain"),
    "pads": F("list[str]", "pads by instance name, * and ? only; every pad needs one domain"),
    "pins": F("dict", "further supply pins of its standard cells: pin regex -> net of a declared domain"),
    "signals": F("list[str]", "ports, and macro or pad pins (u_adc/D[*]), at this domain's level, * and ? only; a port no "
                              "domain names is at the level of the domain on VDD/VSS, a pin where its library says"),
}
DIRECT_CROSSING = {
    "from": F("str", "the driver's domain", required=True),
    "to": F("str", "the receiver's domain", required=True),
    "without": F("list[str]", "what the crossing does without: level_shifter, isolation", required=True),
    "nets": F("list[str]", "only these nets, * and ? only; unset: every net from one to the other"),
    "reason": F("str", "why it is safe, for the reader of the report", required=True),
}
CONFIG = {
    "strict_reproducibility": F("bool", "serialize attempts and include execution resources in resume fingerprints; "
                               "does not guarantee tool determinism"),
    "threads": F("int", "the run's cores: one attempt's OpenROAD threads, shared among attempts running at once and "
                        "among a signoff's concurrent checks (default: every core, as ORFS; two thirds of them on "
                        "macOS, where Docker's VM shares the cores with the host)"),
    "command_timeout": F("number", "seconds before a Tcl command is abandoned"),
    "parallel_cap": F("int", "attempts at once across a step (0: as asked)"),
    "budget_s": F("number", "wall-time budget of a run in seconds (0: none): past it, running attempts stop with "
                            "status budget; --resume continues"),
    "step_budget_s": F("number", "a time box per step in seconds (0: none): attempts not finished stop (budget) and "
                                 "the step selects among those that finished"),
    "max_attempts": F("int", "most attempts a run starts (0: none); the rest end with status budget"),
    "memory_gb": F("number", "memory budget in GB (0: none): fewer attempts at once when the step's recorded peak "
                             "memory says they would not fit"),
    "container_cpus": F("number", "CPU limit per container"),
    "container_memory": F("str", "memory limit per container (e.g. 8g)"),
    "image": F("str", "physical-design image (default the qualified SiPath tools image locked in toolchain.json, else the ORFS image; name@sha256:... pins it)"),
    "placer_python": F("str", "Python with PyTorch for the macros method cdlns (sipath setup-placer)"),
    "magic_image": F("str", "image with Magic for the signoff checks magic_drc and xor (docker/magic)"),
    "openroad_binary": F("str", "OpenROAD inside the image (default the ORFS install path, which the SiPath tools image keeps; openroad for an image with it on PATH)"),
    "platform": F("str", "image platform: linux/amd64, or linux/arm64 for a native arm64 image"),
    "native_tools": F("list[str]", "tools run on the host instead of the image (klayout, yosys, magic): faster than emulation"),
    "runtime": F("str", "where OpenROAD, Yosys and KLayout run: auto ($SIPATH_OPENROAD, then openroad on PATH, "
                        "then the locked tools unpacked by install-tools, else the locked image), native, or docker",
                 choices=("auto", "native", "docker")),
    "tools_root": F("str", "the locked image's tools unpacked by sipath install-tools (default "
                           "~/.cache/sipath/orfs-root)"),
    "tool_timeout": F("number", "seconds one signoff tool run (KLayout DRC/LVS, Magic) may take"),
    "require_digest": F("bool", "refuse an image not pinned by digest (default on)"),
    "precheck_image": F("str", "image with ChipFoundry's cf-precheck and its tools (precheck step)"),
    "require_pdk_release": F("bool", "refuse an open_pdks tree whose release is not the locked one (default on)"),
    "debug_failed": F("bool", "write a debug checkpoint for a failed attempt"),
    "log_level": F("str", "sipath logger level", choices=("DEBUG", "INFO", "WARNING", "ERROR")),
    "snapshots": F("str", "a layout picture after every step (_pictures/<attempt>.png, in the report): off, "
                          "selected (each step's selected attempt) or all (every finished attempt)",
                   choices=("off", "selected", "all")),
}
FLOW_STEP = {
    "step": F("str", "step name: a registered step, any name with fn, or module:function (a step function "
                     "imported by path)", required=True),
    "fn": F("str", "step function when step is another name: a registered step or module:function"),
    "variants": F("list[dict]", "one parameter dict per attempt (see Step parameters)"),
    "score": F("str", "named score that picks the best attempt"),
    "parallel": F("int", "attempts at once"),
    "adapt": F("dict", "adaptive rounds: {rounds: N, ...the step adapter's options}; each round turns what the "
                       "selected attempt measured (place: its heatmaps' hotspots) into new attempts of the same step, "
                       "and the step selects again over all of them (score: hotspots_then_wns unless given)"),
    "sweep": F("any", "synth: an objective (delay, area, balanced: its five measured ABC recipes) or a list of "
                      "recipes, one attempt each; selected by synth_select unless score is given"),
    "synth_opts_sweep": F("list", "synth: front-end option sets, e.g. [[], [booth], [adder=kogge-stone]]; every "
                                  "recipe runs with each"),
    "keep": F("int", "bounded search: carry this step's best keep attempts (by its score; the baseline, the "
                     "variant with no parameters or else the first, always among them) through the following "
                     "steps as branches, each step named <step>@<attempt>, to decide_at"),
    "decide_at": F("str", "with keep: the later step where the branches are compared (its score, or decide_score) "
                          "and the run continues from the winner"),
    "decide_score": F("str", "with keep: the named score for that comparison (default: decide_at's score, else auto)"),
    "verify_at": F("str", "with keep: a check step at or after decide_at (signoff, or a named profile of it); the "
                          "branches, ranked at decide_at, run to it one at a time, best first, and the first whose "
                          "checks pass wins; each is recorded passed, failed or unverified"),
    "finalists": F("int", "with verify_at: how many of the ranked branches may be verified (default: all)"),
}
DESIGN = {
    "name": F("str", "run and report name", required=True),
    "top": F("str", "top module", required=True),
    "mode": F("str", "macro: soft macro from floorplan_def; die: pad ring, die, macros", required=True,
              choices=("macro", "die")),
    "pdk": F("str", "PDK description name (sipath/pdks) or path", required=True),
    "description": F("str", "free text"),
    "netlist": F("path", "flattened gate-level Verilog (or give rtl)"),
    "layout": F("path", "a routed OpenROAD database from another flow (ORFS, LibreLane): the run starts from it instead of the netlist (default flow: extract, signoff), so SiPath's checks judge that layout; netlist: its final netlist"),
    "rtl": F("list[path]", "RTL (Verilog/SystemVerilog) files; the synth step writes the netlist"),
    "rtl_defines": F("dict", 'RTL defines map names to literals ("" for bare), {file: rom/boot.hex, quoted: true} or {directory: rom, quoted: true}'),
    "rtl_data": F("list[path]", "additional RTL inputs such as ROM initialization files (mounted and fingerprinted)"),
    "rtl_includes": F("list[path]", "RTL include directories"),
    "rtl_parameters": F("dict", "top-level parameters: name -> numeric literal (e.g. 1, 32'h2000_0000), for synthesis and lint"),
    "rtl_verilog": F("list[path]", "RTL read by Yosys's own Verilog reader before slang (functional, not black boxes)"),
    "rtl_blackboxes": F("list[path]", "interface-only Verilog (e.g. macros with their power pins), read before the RTL"),
    "rtl_keep_hierarchy": F("bool", "slang keeps the hierarchy (hierarchical inout ports); synthesis still flattens"),
    "sdc": F("path", "timing constraints (implementation: synthesis, repair, CTS; also signoff without "
                     "signoff_sdc)", required=True),
    "dont_touch": F("dict", "cells and nets no step may resize, buffer, clone or remove (hand-built circuits): "
                            "{instances: [...], nets_driven_by: [...], nets: [...]}, each a list of name patterns "
                            "(Tcl string match); applied in physical after the supply hookup, held by every later "
                            "step; a pattern that matches nothing fails; antenna repair may still add a diode to a "
                            "frozen net (listed in its log)"),
    "timing_loops": F("str", "combinational timing loops found by signoff's STA (check_setup -loops): fail (the "
                             "default: the levelizer breaks a loop where it first meets it, so arrivals and slews in its "
                             "domain are unreliable) or accept (intended loops, listed in the verdict)",
                      choices=("fail", "accept")),
    "timing_loop_cuts": F("list[str]", "instance pins (inst/pin) where intended combinational loops are cut for "
                                       "timing (#44): lifted from their nets, their pin capacitance kept as a load, in "
                                       "every timing report, timing and design repair and signoff STA, and connected "
                                       "again before anything else runs; set_disable_timing does not move where "
                                       "OpenSTA breaks a loop"),
    "signoff_sdc": F("path", "independent signoff constraints for the signoff / timing STA (independent STA "
                             "compares evaluated port clocks with sdc's); unset: sdc"),
    "constraint_coverage": F("object", "what the SDC must cover at every stage (#738); unset: recorded, never fatal", fields={
        "require": F("list[str]", "categories that fail the stage when they find something: clocks, inputs, outputs, "
                                  "io_delays, endpoints, unmatched, changes"),
        "exclude": F("dict", "intended gaps: {category: [name patterns]}, * and ? only")}),
    "power_domains": F("list[object]", "supplies, returns, voltages and what each supplies (#739); unset: one domain, "
                                       "VDD and VSS", fields=POWER_DOMAIN),
    "direct_crossings": F("list[object]", "signals between two power domains approved without a level shifter or an "
                                          "isolation cell (#740)", fields=DIRECT_CROSSING),
    "floorplan_def": F("path", "macro mode: die, rows and pins (else die or core_utilization, pins placed "
                                "by the flow)"),
    "die": F("box", "die area (um); die mode, or macro mode without floorplan_def"),
    "core_margins": F("object", "Independent die insets (um), replaces core_margin", fields={
        k: F("number", f"{k} inset (um)", required=True) for k in ("bottom", "top", "left", "right")}),
    "core_area": F("box", "Absolute core rectangle (um) within die, replaces insets"),
    "row_rules": F("object", "Generated rows only", fields={
        "additional_sites": F("list[str]", "Additional LEF sites"),
        "flip_sites": F("list[str]", "Sites starting with the opposite row orientation"),
        "halo_x": F("number", "Horizontal macro row-cut halo (um)"),
        "halo_y": F("number", "Vertical macro row-cut halo (um)"),
        "min_width": F("number", "Minimum row fragment after cuts (um), subject to tap safety"),
        "obstructions": F("list[box]", "Permanent hard placement blockages (um)")}),
    "core_margin": F("number", "core inset from the die (um)"),
    "core_utilization": F("number", "macro mode without floorplan_def or die: target core utilization (0..1)"),
    "aspect_ratio": F("number", "core height / width with core_utilization (default 1)"),
    "pads": F("list[object]", "die mode: pad ring, per edge and order", fields=PAD),
    "pad_masters": F("dict", "pad ring roles -> masters (corner, fill, geometry overrides)"),
    "pad_kinds": F("dict", "signal pad -> input, output or analog (pad rules)"),
    "pad_supplies": F("dict", "IO-cell supply pin regex -> net"),
    "pad_rules": F("object", "pad plan rules", fields=PAD_RULES),
    "macros": F("list[object]", "hard macros", fields=MACRO),
    "analog_nets": F("list[str]", "nets routed first with an NDR and frozen"),
    "analog_ndr": F("dict", "analog NDR: {width: {layer: um}, spacing: {layer: um}}"),
    "analog_row_blocked_layers": F("list[str]", "layers analog routes may not use over rows"),
    "analog_supplies": F("list[str]", "supply nets routed like analog nets (e.g. VDDA)"),
    "analog_supply_layers": F("list[str]", "lowest and highest layer of analog supplies"),
    "analog_supply_ndr": F("dict", "NDR of analog supplies"),
    "analog_shield": F("list[str]", "analog nets with grounded shield wires on both sides (route_analog)"),
    "analog_shield_net": F("str", "net of the shields; default: the core ground"),
    "analog_keepaway": F("bool", "no digital wiring on the layers just above and below the shielded nets"),
    "extra_lefs": F("list[path]", "more LEFs (black boxes, pads)"),
    "extra_libs": F("list[path]", "more Liberty files"),
    "is_core": F("bool", "the design is a chip core (routing to the PDK's top layer); false: embedded macro (default: "
                      "true for mode: die, which refuses false, else false)"),
    "min_route_layer": F("str", "lowest routing layer; default: the PDK's"),
    "max_route_layer": F("str", "highest routing layer; default: the PDK's core or macro top"),
    "pdn": F("object", "power grid; unset fields take the PDK's", fields=PDN),
    "groups": F("list[object]", "hierarchy groups (fences, clusters)", fields=GROUP),
    "datapaths": F("list[object]", "structured placement", fields=DATAPATH),
    "clock_ports": F("list[str]", "clock ports (CTS nets); default: the ports of the SDC's create_clock "
                                  "commands, else clk"),
    "clock_nets": F("list[str]", "explicit CTS nets (else the clock ports' nets, followed through single-load "
                                 "combinational cells such as a clock mux)"),
    "keepouts": F("list[box]", "boxes the macro autoplacer avoids (um)"),
    "macro_channel": F("number", "space between facing macros (um)"),
    "macro_pin_clearance": F("number", "space in front of macro edges with signal pins (um)"),
    "analog_guard": F("number", "extra space around analog macros (um)"),
    "clock_min_layer": F("str", "Clock route floor, defaults to PDK within signal range"),
    "clock_max_layer": F("str", "Clock route ceiling, defaults to signal ceiling"),
    "routing_obstructions": F("list[object]", "Persistent blockages installed before digital routing", fields={
        "layer": F("str", "Active routing layer", required=True),
        "box": F("box", "Rectangle (um)", required=True)}),
    "digital_ndrs": F("list[object]", "Non-default rules for digital nets", fields={
        "name": F("str", "Unique rule identifier", required=True),
        "nets": F("list[str]", "Net names, * matches any substring including bus indices", required=True),
        "width": F("dict", "Layer to width (um)"), "spacing": F("dict", "Layer to spacing (um)"),
        "vias": F("list[str]", "Named vias")}),
    "global_routing": F("object", "Global digital route settings", fields={
        "macro_extension": F("int", "Extra macro blockage in GCells"),
        "congestion_iterations": F("int", "Overflow iterations (default 50)"),
        "allow_congestion": F("bool", "Continue global route on overflow, keep DRC gates")}),
    "layer_adjustments": F("dict", "layer -> global-route capacity reduction (over the PDK's)"),
    "dont_use": F("list[str]", "more cell patterns never used"),
    "allow_excluded": F("list[str]", "PDK-excluded cells used on purpose (waivers)"),
    "step_defaults": F("dict", "{step: {param: value}}: parameter defaults over the PDK's"),
    "auto_blackbox": F("bool", "macros without lib get a black-box Liberty model written from their LEF (off by "
                                "default; a macro's own auto_blackbox overrides)"),
    "harness": F("str", "a frame (sipath/harnesses: openframe, caravel; or a plugin's): the design becomes its "
                        "wrapper (template die and pins, user supplies, PDN); mode, floorplan and die come from it"),
    "harness_options": F("dict", "harness settings, e.g. {core_region: [x0, y0, x1, y1]} (um): standard-cell rows "
                                 "only there (a wrapper is mostly empty), plus a channel of rows (pin_channel_rows, "
                                 "default 2) to each used pin farther than pin_reach um (default 300) from it, "
                                 "for repair to buffer the pin's net next to the pin (pin_channels: false: none)"),
    "supply_names": F("dict", "PDK core supply net -> its name in this design, e.g. {VDD: vccd1, VSS: vssd1} "
                               "(standard-cell supplies, PDN, macro and pad supply maps, signoff)"),
    "plugins": F("list[str]", "Python modules imported before this file is checked; they register steps, scores, "
                              "signoff checks, harnesses and extension keys (sipath.registry)"),
    "extensions": F("dict", "plugin namespace -> its settings, checked against the keys the plugin registered"),
    "config": F("object", "run configuration (also SIPATH_* environment, --config)", fields=CONFIG),
    "pin_placement": F("object", "Macro pin placement or DEF interface checks", fields=PIN_PLACEMENT),
    "inputs": F("object", "generated inputs", fields={"generate": F("str", "module:function that writes them")}),
    "flow": F("list[object]", "steps in order; default: the standard chain", fields=FLOW_STEP),
}

# design-file key -> dataclass field, where they differ (no difference today)
FILE_ONLY = {"description", "config", "inputs", "flow", "views", "allow_failed_signoff"}  # not Design fields (views: read into a Macro)
INTERNAL = {"view_digests", "straps_from_pdk", "connects_from_pdk", "rtl_generator", "generator_inputs",
            "generator_tool", "rtl_data_dirs"}  # resolved by the flow


def validate(data: dict, required: bool = True) -> None:
    """Raise ValueError listing every unknown key and wrong type."""
    errors: list = []
    spec = DESIGN if required else {k: replace(f, required=False) for k, f in DESIGN.items()}
    # The Python API and design files share the pin shape and semantic checks.
    check_object("", spec, {k: v for k, v in data.items() if k != "pin_placement"}, errors)
    if isinstance(data.get("rtl_defines"), dict):
        for name, value in data["rtl_defines"].items():
            if isinstance(value, list):
                errors.append(f"rtl_defines.{name}: expected a scalar, file or directory definition")
            if isinstance(value, dict):
                key = f"rtl_defines.{name}"
                kind = "directory" if "directory" in value else "file"
                check_object(key, DEFINE_DIRECTORY if kind == "directory" else DEFINE_FILE, value, errors)
                path = value.get(kind)
                if isinstance(path, str) and (not path or os.path.isabs(path) or
                                              any(c in path for c in '"\r\n\x00')):
                    errors.append(f"{key}.{kind}: expected a relative {kind} path")
    if data.get("pin_placement") is not None:
        from .design import check_pin_placement
        die = None if any(e.startswith("die:") for e in errors) else data.get("die")
        try:
            check_pin_placement(data["pin_placement"], data.get("floorplan_def"), data.get("harness"),
                                data.get("mode", "macro"), die)
        except ValueError as exc:
            errors.extend(str(exc).splitlines())
        except TypeError as exc:
            errors.append(f"pin_placement: {exc}")
    if data.get("harness"):  # the harness gives the floorplan: a die or floorplan here would be ignored
        for k in ("floorplan_def", "die", "core_utilization"):
            if data.get(k) is not None:
                errors.append(f"{k}: not allowed with harness (the frame's wrapper template sets it)")
    if not errors and any(k in data for k in ("core_margin", "core_margins", "core_area", "row_rules")):
        from .design import Design
        if sum(data.get(k) is not None for k in ("core_margin", "core_margins", "core_area")) > 1:
            errors.append("choose one of core_margin, core_margins and core_area")
        keys = ("die", "core_margin", "core_margins", "core_area", "core_utilization",
                "floorplan_def", "harness", "row_rules")
        try:
            Design("", "", None, "", "macro", **{k: data[k] for k in keys if k in data}).core_geometry()
        except (TypeError, ValueError) as e:
            errors.append(f"core geometry: {e}")
    for k, m in enumerate(data.get("macros") or []):
        if isinstance(m, dict) and not m.get("lef") and not m.get("views") and not m.get("sram"):
            errors.append(f"macros[{k}]: lef, views or sram is required")
    from . import registry
    extensions = data.get("extensions") if isinstance(data.get("extensions"), dict) else {}
    generator = registry.rtl_generator(extensions)
    if generator and (data.get("rtl") or data.get("netlist") or data.get("layout")):
        errors.append(f"extensions.{generator}: an RTL generator supplies the design's RTL; choose one input source")
    if required and not (data.get("netlist") or data.get("rtl") or generator):
        errors.append("netlist or rtl: one is required unless a plugin generates RTL")
    for ns, val in extensions.items():
        if ns not in registry.EXTENSIONS:
            errors.append(f"extensions.{ns}: no plugin registered this namespace (known: {sorted(registry.EXTENSIONS)})")
        elif not isinstance(val, dict):
            errors.append(f"extensions.{ns}: expected a mapping")
        else:
            check_object(f"extensions.{ns}", registry.EXTENSIONS[ns], val, errors)
    if errors:
        raise ValueError("design file:\n  " + "\n  ".join(errors))


def json_schema() -> dict:
    """JSON Schema (draft 2020-12) of a design file."""
    def one(f: Field) -> dict:
        t = f.type
        base = {"description": f.doc}
        js = {"str": "string", "path": "string", "int": "integer", "number": "number", "bool": "boolean",
              "dict": "object"}
        if t in js:
            out = {"type": js[t]}
        elif t == "box":
            out = {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4}
        elif t == "point":
            out = {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}
        elif t == "lib":
            out = {"oneOf": [{"type": "string"}, {"type": "object", "additionalProperties": {"type": "string"}},
                             {"type": "null"}]}
        elif t == "object":
            out = obj(f.fields or {})
        elif t == "any":
            out = {}
        else:
            item = t[5:-1] if "[" in t else ""
            if item == "object":
                items = obj(f.fields or {})
            elif item == "pair":
                items = {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2}
            elif item == "box":
                items = {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4}
            elif item:
                items = one(Field(item, ""))
                items.pop("description", None)
            else:
                items = {}
            out = {"type": "array", "items": items}
        if f.choices:
            out["enum"] = list(f.choices)
        if "type" in out and not f.required and t not in ("object",):
            out["type"] = [out["type"], "null"] if isinstance(out["type"], str) else out["type"]
        return {**base, **out}

    def obj(spec: dict) -> dict:
        return {"type": "object", "additionalProperties": False,
                "properties": {k: one(f) for k, f in spec.items()},
                "required": [k for k, f in spec.items() if f.required]}
    design = obj(DESIGN)
    design["properties"]["rtl_defines"]["additionalProperties"] = {
        "oneOf": [{"type": ["string", "number", "boolean", "null"]}, obj(DEFINE_FILE), obj(DEFINE_DIRECTORY)]}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "flow design file", **design}


def markdown() -> str:
    """Reference tables of the design file."""
    out = ["## Design file", "",
           "YAML or JSON; relative paths are relative to the file. Keys not listed are errors.", ""]

    def table(title, spec, level="###"):
        out.extend([f"{level} {title}", "", "| key | type | required | description |", "|---|---|---|---|"])
        nested = []
        for k, f in spec.items():
            doc = f.doc + (f" (one of: {', '.join(f.choices)})" if f.choices else "")
            out.append(f"| `{k}` | {f.type} | {'yes' if f.required else ''} | {doc} |")
            if f.fields:
                nested.append((f"{title} → {k}" if title != "top level" else k, f.fields))
        out.append("")
        for t, s in nested:
            table(t, s)
    table("top level", DESIGN)
    return "\n".join(out)
