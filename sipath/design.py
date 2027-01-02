"""Design description handed to the flow. Two modes:

* ``mode="macro"``: soft macro; ``floorplan_def`` gives die, rows and pins.
* ``mode="die"``: MCU die; ``die``, ``pads`` (edge + order) and ``macros``.

Every file is checked before an OpenROAD process is started; a missing input
is a failed run (``MissingInput``), never a skipped step.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path


def check_data_directory(path, *outside):
    """Require a dedicated input tree, separate from project and run roots."""
    root = Path(path)
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"expected an existing, non-symlink RTL data directory: {root}")
    for other in outside:
        if Path(other).resolve().is_relative_to(root.resolve()):
            raise ValueError(f"RTL data directory {root} cannot contain {other}")


def rtl_directory_files(path):
    """Re-scan on every fingerprint, including file additions and removals."""
    check_data_directory(path)
    pending, files = [Path(path)], []
    while pending:
        for entry in pending.pop().iterdir():
            if entry.is_symlink():
                raise ValueError(f"symlink in RTL data directory: {entry}")
            if entry.is_dir():
                pending.append(entry)
            elif entry.is_file():
                files.append(str(entry))
            else:
                raise ValueError(f"expected regular file in RTL data directory: {entry}")
    return sorted(files)


def digital_name(name):
    """Compare bus bits in user and OpenDB spelling. Preserve other escapes."""
    return name.replace(r"\[", "[").replace(r"\]", "]")


def digital_pattern(selector):
    """Only * is special in a digital net selector."""
    return re.compile(".*".join(re.escape(part) for part in digital_name(selector).split("*")))


class MissingInput(FileNotFoundError):
    pass


# what a design's constraint_coverage can require or exclude (sipath.coverage finds it)
COVERAGE_CATEGORIES = {
    "clocks": "generated clocks without a master, registers without a clock",
    "inputs": "input ports without an input delay",
    "outputs": "output ports without an output delay",
    "io_delays": "inconsistent input and output delays",
    "endpoints": "register and macro pins no constrained path ends at",
    "unmatched": "SDC commands with objects that do not exist",
    "changes": "differences from the run's first record, normally the synthesized netlist's",
}


def coverage_policy_problems(policy) -> list[str]:
    """What is wrong with a design's ``constraint_coverage``."""
    if not isinstance(policy, dict):
        return ["constraint_coverage takes require and exclude"]
    out = [f"constraint_coverage: unknown key {k!r} (require, exclude)" for k in policy if k not in ("require", "exclude")]
    require, exclude = policy.get("require") or [], policy.get("exclude") or {}
    if not isinstance(require, list) or not isinstance(exclude, dict):
        return [*out, "constraint_coverage: require is a list of categories, exclude maps a category to name patterns"]
    if bad := [k for k in (*require, *exclude) if k not in COVERAGE_CATEGORIES]:
        out.append(f"constraint_coverage: unknown categories {bad} (one of {', '.join(COVERAGE_CATEGORIES)})")
    if not all(isinstance(v, list) and all(isinstance(x, str) and x for x in v) for v in exclude.values()):
        out.append("constraint_coverage: exclude maps a category to a list of name patterns")
    return out


@dataclass
class Strap:
    layer: str
    width: float
    pitch: float
    offset: float = 0.0
    spacing: float | None = None  # edge-to-edge within the VDD/VSS pair
    starts_with: str | None = None

    def validate_pair(self):
        from math import isfinite
        if self.starts_with not in (None, "POWER", "GROUND"):
            raise ValueError("invalid stripe starts_with")
        vals = (self.width, self.pitch, self.offset)
        if (any(type(x) not in (float, int) or not isfinite(x) for x in vals)
                or self.width <= 0 or self.pitch <= 2*self.width or self.offset < 0):
            raise ValueError("PDN stripe needs a positive width, sufficient pitch and non-negative offset")
        if self.spacing is not None and (
                type(self.spacing) not in (float, int) or not isfinite(self.spacing)
                or self.spacing <= 0 or self.pitch <= 2*self.width+self.spacing):
            raise ValueError("PDN pitch must leave a gap after two positive widths and their spacing")


@dataclass
class PdnSpec:
    """Power grid. Fields left None take the PDK's defaults (``pdn`` section)."""
    rail_layer: str | None = None
    rail_width: float | None = None
    straps: list[Strap] | None = None
    connects: list[tuple[str, str]] | None = None
    rings: bool | None = None  # unset: on for a die with pads, off otherwise
    ring_connect_to_pads: bool | None = None  # join the core ring to the supply pads; unset: on for a die's ring
    ring_pad_layers: tuple = ()  # pad pin layers the ring may connect to
    ring_layers: tuple[str, str] | None = None
    ring_width: float | None = None
    ring_spacing: float | None = None
    ring_core_offset: float | None = None
    macro_connects: list[tuple[str, str]] = field(default_factory=list)
    straps_from_pdk: bool = False  # set by Design.resolve: straps are the PDK's defaults
    starts_with: str | None = None
    pin_layers: list | None = None
    ring_widths: tuple | None = None
    ring_spacings: tuple | None = None
    ring_offsets: tuple | None = None
    allow_out_of_die: bool = False
    enable_rails: bool = True
    skip_trim: bool = False
    extend_to: str | None = None
    macro_halo: tuple | None = None
    obstructions: list = field(default_factory=list)
    connects_from_pdk: bool = field(default=False, init=False)

    def requires_connectivity(self):
        return not self.enable_rails or bool(self.obstructions) or self.skip_trim

    def effective_connects(self, pdk):
        """Validate and emit the same edges, including explicit ring-corner vias."""
        pairs = list(self.connects or [])
        if self.rings and not any(set(c) == set(self.ring_layers) for c in pairs):
            pairs.append(tuple(sorted(self.ring_layers, key=pdk.layers.index)))
        return pairs

    def _check_connections(self, pdk, active):
        if self.enable_rails and not self.straps and not self.rings and not self.connects:
            return  # a followpin-only grid
        cell = getattr(pdk, "pdn_defaults", {}).get("rail_layer", self.rail_layer)
        label = "pdn.connects (inherited from PDK)" if self.connects_from_pdk else "pdn.connects"
        edges = self.effective_connects(pdk)
        if not edges or cell not in active:
            raise ValueError(f"{label} needs a grid path to the cell supply layer {cell}")
        adjacent = {layer: set() for layer in active}
        for pair in edges:
            if len(pair) != 2:
                raise ValueError(f"{label} requires a pair of layers, got {pair}")
            a, b = pair
            unknown = set(pair) - set(pdk.layers)
            if unknown:
                raise ValueError(f"{label} {pair} uses unknown PDN layers {sorted(unknown)}")
            if a == b:
                raise ValueError(f"{label} repeats layer {a} in {pair}, expected distinct endpoints")
            inactive = set(pair) - active
            if inactive:
                raise ValueError(f"{label} {pair} uses inactive grid layers {sorted(inactive)}. "
                                 f"Active layers are {sorted(active)}")
            adjacent[a].add(b)
            adjacent[b].add(a)
        seen, todo = set(), [cell]
        while todo:
            current = todo.pop()
            seen.add(current)
            todo.extend(adjacent[current] - seen)
        if active - seen:
            raise ValueError(f"{label} cannot reach {sorted(active - seen)} from cell layer {cell}")

    def _check_dimensions(self, d, pdk):
        from math import isfinite
        from .pdk import tech_lef_geometry
        import warnings
        path = getattr(pdk, "tech_lef", None)
        rules = tech_lef_geometry(path)
        if not rules:
            warnings.warn(f"PDN minimum width and spacing checks skipped: no local technology "
                          f"LEF geometry ({path or 'unspecified'})", stacklevel=2)

        def check(label, layer, width, *gaps, gap_source=""):
            if hasattr(pdk, 'layers') and layer not in pdk.layers:
                raise ValueError(f"{label}: unknown PDN layer {layer}")
            min_width, min_gap = rules.get(layer, (0, 0))
            if not isfinite(width) or width <= 0 or width < min_width:
                raise ValueError(f"{label}: {layer} width {width} violates minimum {min_width} um")
            for gap in gaps:
                if not isfinite(gap) or gap <= 0 or gap + 1e-9 < min_gap:
                    raise ValueError(f"{label}: {layer} spacing {gap:g} violates minimum {min_gap} um{gap_source}")

        def stripe(label, st):
            try:
                st.validate_pair()
            except ValueError as exc:
                raise ValueError(f"{label} ({st.layer}): {exc}") from exc
            if st.spacing is None:
                check(label, st.layer, st.width, st.pitch / 2 - st.width,
                      gap_source=f" (gap derived from pitch {st.pitch:g} and width {st.width:g})")
                return
            gap = st.spacing
            check(label, st.layer, st.width, gap, st.pitch - 2*st.width - gap)

        if self.enable_rails:
            check("pdn.rail_width", self.rail_layer, self.rail_width)
        for st in self.straps:
            stripe("pdn.straps", st)
        for m in d.macros:
            for st in m.grid_stripes or []:
                stripe(f"{m.inst}.grid_stripes", st)
        if self.rings:
            if len(self.ring_layers) != 2 or len(set(self.ring_layers)) != 2:
                raise ValueError("pdn.ring_layers requires two distinct layers")
            for layer in self.ring_layers:
                if layer not in pdk.layers:
                    raise ValueError(f"pdn.ring_layers: unknown PDN layer {layer}")
                if not d.is_core and pdk.layer_index(layer) > pdk.layer_index(pdk.max_layer_macro):
                    raise ValueError(f"pdn.ring_layers: embedded macro cannot use {layer} rings "
                                     f"(top layer {pdk.max_layer_macro}). Choose layers within the macro stack.")
            for i, layer in enumerate(self.ring_layers):
                check("pdn.rings", layer, self.ring_widths[i] if self.ring_widths else self.ring_width,
                      self.ring_spacings[i] if self.ring_spacings else self.ring_spacing)

    def check_grid(self, d, pdk):
        from math import isfinite
        domains = (d.net("VDD"), d.net("VSS"))
        if domains[0] == domains[1] or any(not isinstance(n, str) or not n.strip() for n in domains):
            raise ValueError("CORE requires one distinct power and ground net")
        if self.starts_with not in (None, "POWER", "GROUND"):
            raise ValueError("invalid PDN starts_with")
        if self.extend_to not in (None, "core_ring", "boundary", "core"):
            raise ValueError("invalid PDN extend_to")
        if not self.rings and (self.allow_out_of_die or self.extend_to == "core_ring"):
            raise ValueError("requested PDN option requires a core ring")
        for key in ("ring_widths", "ring_spacings", "ring_offsets", "macro_halo"):
            v = getattr(self, key)
            if v is None:
                continue
            if key != "macro_halo" and not self.rings:
                raise ValueError(f"pdn.{key} requires rings")
            if len(v) != 2 or any(type(n) not in (int, float) or not isfinite(n) or n < 0 for n in v):
                raise ValueError(f"pdn.{key} requires two non-negative lengths")
            if key in ("ring_widths", "ring_spacings") and min(v) == 0:
                raise ValueError(f"pdn.{key} must be positive")
        self._check_dimensions(d, pdk)
        active = {s.layer for s in self.straps}
        if self.enable_rails:
            active.add(self.rail_layer)
        if self.rings:
            active.update(self.ring_layers)
        self._check_connections(pdk, active)
        if self.pin_layers is not None:
            pins = self.pin_layers
            if len(pins) != len(set(pins)) or set(pins) - (active & set(pdk.layers)):
                raise ValueError("pdn.pin_layers must select distinct active grid layers")
        for obs in self.obstructions:
            box = obs["box"]
            if (obs["layer"] not in pdk.layers or len(box) != 4
                    or not all(type(x) in (int, float) and isfinite(x) for x in box)
                    or box[0] >= box[2] or box[1] >= box[3]):
                raise ValueError("pdn.obstructions needs valid routing layers and ordered boxes")


@dataclass
class Macro:
    inst: str
    lef: str
    lib: str | dict | None = None  # one Liberty for all corners, or {corner: path}
    location: tuple[float, float] | None = None  # microns, lower-left; None = autoplace
    orient: str = "R0"
    halo: float = 10.0
    # supply pin regex -> net. Nets other than VDD/VSS (e.g. VDDA) get logical
    # connections only; the PDN builds the VDD/VSS grid.
    supplies: dict = field(default_factory=lambda: {"^VDD$": "VDD", "^VSS$": "VSS"})
    # macro PDN grid; None = connect with PdnSpec.macro_connects only
    grid_stripes: list | None = None  # [Strap]
    grid_connects: list | None = None  # [(layer, layer)]
    grid_halo: float = 5.0
    orients: list | None = None  # orientations the autoplacer may try (None: just ``orient``)
    gds: str | None = None  # layout for signoff (DRC/LVS); LEF-only macros cannot be signed off
    cdl: str | None = None  # transistor/subcircuit netlist for LVS
    # "blackbox": LVS checks only the chip's connections to the macro's pins
    # (the macro is its LEF abstract on the LVS side; no cdl needed). Without
    # it, a macro with no cdl makes LVS fail. "flatten" expands the macro
    # on both sides of standard-cell LVS, retaining its contents.
    lvs: str | None = None
    # True: physical signoff uses the LEF abstract (pins, blockages) instead of
    # the GDS: DRC checks the chip around the macro, not its insides, and LVS
    # treats it as a black box. The written GDS still carries the macro's GDS.
    abstract: bool = False
    # no lib: write a black-box Liberty model from the LEF (sipath.blackbox); None: the design's auto_blackbox
    auto_blackbox: bool | None = None
    analog: bool | None = None  # None: analog if it connects to an analog net or analog supply
    sram: str | None = None  # one of the PDK's SRAM macros (its sram table): lef and lib from there
    grid_starts_with: str | None = None  # POWER or GROUND; None keeps OpenROAD default
    # supply pins pdngen leaves off the grid: connected by this adapter (a registered name or module:function,
    # sipath.registry) instead of the generic strap, with these options (sipath.powerconnect.SupplyRequest)
    supply_adapter: str | None = None
    supply_adapter_options: dict = field(default_factory=dict)
    view_digests: dict = field(default_factory=dict, repr=False)  # inherited, including the manifest
    verilog_pwr: str | None = None  # powered macro netlist for hierarchical Netgen LVS

    def verify_views(self):
        from .fingerprint import file_hash
        for path, expected in self.view_digests.items():
            actual = file_hash(path)
            if not expected or actual != expected:
                raise ValueError(f"macro {self.inst}: export digest mismatch for {path}: "
                                 f"expected {expected or 'unrecorded'}, got {actual or 'missing'}")


@dataclass
class Pad:
    inst: str
    edge: str  # north | south | east | west
    order: int
    master: str = ""


@dataclass
class Group:
    """Cells grouped by hierarchy prefix. ``fence`` makes a dbRegion (members
    must be inside, others outside); ``cluster`` packs members together."""
    name: str
    prefix: str
    kind: str  # "fence" | "cluster"
    box: tuple[float, float, float, float] | None = None  # fence box, microns
    utilization: float = 0.7  # cluster packing density


@dataclass
class Datapath:
    """Structured placement. ``kind="column"``: cells abutted bottom-to-top,
    one per row. ``kind="array"``: rows of cells abutted left-to-right,
    stacked bottom-to-top. ``kind="slices"``: generic bit-slice structure,
    ``cells[bit][stage]`` (``None`` for a stage a bit does not have); one row
    per bit, each stage a column as wide as its widest cell, so stage k of
    every bit starts at the same x; ``stage_gap`` sites between columns;
    ``rows_per_slice`` > 1 spaces the slices out (the unused rows stay free)."""
    name: str
    kind: str
    cells: list  # column: [inst]; array/slices: [[inst, ...], ...]
    origin: tuple[float, float]  # microns, lower-left of the structure
    stage_gap: int = 0
    rows_per_slice: int = 1


@dataclass
class Design:
    name: str
    top: str
    netlist: str | None  # gate-level Verilog; None with rtl (the synth step writes it)
    sdc: str
    mode: str  # "macro" | "die"
    pin_placement: dict = field(default_factory=dict, kw_only=True)
    floorplan_def: str | None = None
    die: tuple[float, float, float, float] | None = None
    core_margin: float = 0.0
    pads: list[Pad] = field(default_factory=list)
    pad_masters: dict = field(default_factory=dict)  # role -> master (corner, fill list, ...)
    macros: list[Macro] = field(default_factory=list)
    analog_nets: list[str] = field(default_factory=list)
    # fields left None/"" below take the PDK's defaults (Design.resolve)
    analog_ndr: dict | None = None  # {"width": {layer: um}, "spacing": {layer: um}}
    # analog wires may not use these layers over standard-cell rows (they would
    # block cell pin access); outside rows (macro halos, pads, die edge) they may
    analog_row_blocked_layers: tuple | None = None
    extra_lefs: list[str] = field(default_factory=list)
    extra_libs: list[str] = field(default_factory=list)
    is_core: bool | None = None  # DESIGN_IS_CORE; unset: a die is one, a macro is not
    clock_min_layer: str | None = field(default=None, kw_only=True)
    clock_max_layer: str | None = field(default=None, kw_only=True)
    routing_obstructions: list = field(default_factory=list, kw_only=True)
    digital_ndrs: list = field(default_factory=list, kw_only=True)
    global_routing: dict = field(default_factory=dict, kw_only=True)
    min_route_layer: str = ""
    max_route_layer: str = ""  # default: the PDK's core or embedded-macro top layer
    pdn: PdnSpec = field(default_factory=PdnSpec)
    groups: list[Group] = field(default_factory=list)
    datapaths: list[Datapath] = field(default_factory=list)
    clock_ports: list[str] = field(default_factory=lambda: ["clk"])
    clock_nets: list[str] = field(default_factory=list)  # explicit CTS nets (else nets of clock_ports)
    keepouts: list = field(default_factory=list)  # boxes (um) the macro autoplacer must avoid
    macro_channel: float = 0.0  # um; facing macros (and macro to core edge, unless against it) at least this apart
    macro_pin_clearance: float = 0.0  # um of free space in front of a macro edge that carries signal pins
    analog_guard: float = 0.0  # um of extra space around analog macros (other macros and standard cells)
    layer_adjustments: dict = field(default_factory=dict)  # layer -> GRT capacity reduction (overrides PDK)
    pad_supplies: dict = field(default_factory=dict)  # IO-cell pin regex -> net (e.g. "^VCCD$": "VDD")
    pad_kinds: dict = field(default_factory=dict)  # signal pad inst -> input|output|analog (pad rules)
    pad_rules: object = None  # padplan.PadRules; None = defaults
    analog_supplies: list = field(default_factory=list)  # supply nets routed like analog nets (e.g. VDDA)
    analog_supply_layers: tuple | None = None  # (lowest, highest): wide upper metal only
    analog_supply_ndr: dict | None = None
    analog_shield: list = field(default_factory=list)  # analog nets with grounded shield wires beside them
    analog_shield_net: str = ""  # the shields' net; default: the core ground
    analog_keepaway: bool = False  # obstructions on the layers above/below shielded nets (no digital wires there)
    pdk: str = ""  # PDK description name or file (used by design files and the CLI)
    dont_use: list = field(default_factory=list)  # extra cell patterns this design never uses
    allow_excluded: list = field(default_factory=list)  # PDK-excluded cells this design uses on purpose (waivers)
    step_defaults: dict = field(default_factory=dict)  # {step: {param: value}} (sipath.params), over the PDK's
    auto_blackbox: bool = False  # macros without lib get a black-box Liberty model from their LEF (opt-in)
    # PDK core supply net -> its name in this design (e.g. a harness's {VDD: vccd1, VSS: vssd1});
    # applies to the standard-cell supplies, the PDN, macro and pad supply maps and signoff
    supply_names: dict = field(default_factory=dict)
    harness: str | None = None  # a frame (sipath.harness): the design is its wrapper
    harness_options: dict = field(default_factory=dict)  # e.g. {core_region: [x0, y0, x1, y1]} (um): rows only there
    plugins: list = field(default_factory=list)  # modules imported before the design file is checked (sipath.registry)
    extensions: dict = field(default_factory=dict)  # plugin namespace -> its settings (checked by the plugin's schema)
    # RTL input (instead of netlist): the synth step writes the netlist
    rtl: list = field(default_factory=list)  # Verilog / SystemVerilog files
    # a routed OpenROAD database from another flow (ORFS, LibreLane): the run starts from it instead of the
    # netlist, so extract and signoff judge that flow's layout (netlist: its final netlist)
    layout: str | None = None
    rtl_defines: dict = field(default_factory=dict)  # name -> value ("" for a bare define)
    rtl_includes: list = field(default_factory=list)  # include directories
    rtl_parameters: dict = field(default_factory=dict)  # top-level parameter -> numeric literal (synthesis and lint)
    rtl_verilog: list = field(default_factory=list)  # read by Yosys's own Verilog reader before slang (functional)
    rtl_blackboxes: list = field(default_factory=list)  # interface-only Verilog (macros, with power pins)
    rtl_keep_hierarchy: bool = False  # slang keeps the hierarchy (hierarchical inout ports); Yosys still flattens
    # macro mode without floorplan_def: die (with core_margin) or core_utilization; pins placed by the flow
    core_utilization: float | None = None  # target core utilization (0..1) after synthesis
    aspect_ratio: float = 1.0  # core height / width with core_utilization
    signoff_sdc: str | None = None  # independent signoff constraints (signoff / timing STA); unset: sdc
    dont_touch: dict = field(default_factory=dict)  # {instances, nets_driven_by, nets}: glob patterns frozen after physical
    timing_loops: str = "fail"  # combinational timing loops at signoff: fail, or accept (intended, e.g. a ring oscillator)
    timing_loop_cuts: list = field(default_factory=list)  # instance pins lifted for timing analysis (#44): inst/pin
    rtl_generator: str | None = None  # registered step which produces Verilog for synthesis
    generator_inputs: list[str] = field(default_factory=list)
    generator_tool: dict = field(default_factory=dict)  # resolved tool identity used in this run
    rtl_data: list = field(default_factory=list)  # memory initialization and other RTL data files
    rtl_data_dirs: list[str] = field(default_factory=list, kw_only=True)  # resolved directory defines

    core_margins: dict | None = field(default=None, kw_only=True)
    core_area: tuple | None = field(default=None, kw_only=True)
    row_rules: dict = field(default_factory=dict, kw_only=True)
    constraint_coverage: dict = field(default_factory=dict, kw_only=True)  # {require, exclude}: sipath.coverage
    power_domains: list = field(default_factory=list, kw_only=True)  # rails and what is on each: sipath.power_domains
    direct_crossings: list = field(default_factory=list, kw_only=True)  # approved without a crossing cell: sipath.crossings

    def __post_init__(self):
        self.pin_placement = pin_settings(self.pin_placement)
        if self.is_core is None:
            self.is_core = self.mode == "die"

    def core_geometry(self, site=None):
        """Check the source of the core and return B/T/L/R insets and optional box in microns."""
        from math import isfinite

        def length(x):
            return type(x) in (float, int) and isfinite(x) and x >= 0

        def box(coords, key):
            if (len(coords) != 4 or not all(length(x) for x in coords)
                    or coords[2] <= coords[0] or coords[3] <= coords[1]):
                raise ValueError(f"{key} needs an ordered, finite rectangle in microns")
            if self.die and any(coords[i] < self.die[i] or coords[i+2] > self.die[i+2] for i in (0, 1)):
                raise ValueError(f"{key} must fit inside the die")

        rules = self.row_rules or {}
        sides = ("bottom", "top", "left", "right")
        insets = [self.core_margin] * 4
        if self.core_margins is not None or self.core_area is not None or rules:
            if self.floorplan_def or self.harness:
                raise ValueError("DEF and harness own their core geometry and rows")
            if self.die and self.core_utilization is not None:
                raise ValueError("choose die or core_utilization")
            if self.core_margins is not None:
                if set(self.core_margins) != set(sides) or self.core_area is not None or self.core_margin:
                    raise ValueError("core_margins needs four sides and no other core sizing")
                insets = [self.core_margins[k] for k in sides]
            if not all(length(n) for n in insets):
                raise ValueError("core margins must be finite non-negative lengths in microns")
            if self.core_area is not None and (not self.die or self.core_margin):
                raise ValueError("core_area requires die without core_margin")
            if self.die:
                box(self.die, "die")
            for key in ("halo_x", "halo_y", "min_width"):
                if key in rules and not length(rules[key]):
                    raise ValueError(f"row_rules.{key} must be a non-negative length in microns")
            for key in ("additional_sites", "flip_sites"):
                names = rules.get(key, [])
                if isinstance(names, list) and all(isinstance(n, str) and n.strip() for n in names) and len(names) == len(set(names)):
                    continue
                raise ValueError(f"row_rules.{key} needs unique site names")
            if site:
                more = rules.get("additional_sites", [])
                if site in more or set(rules.get("flip_sites", [])) - {site, *more}:
                    raise ValueError("flip_sites must select initialized sites, additional_sites must omit primary")
            for rect in rules.get("obstructions", []):
                box(rect, "row_rules.obstructions")
        if not self.die:
            return insets, None
        x, y, u, v = self.die
        b, t, l, r = insets
        core = self.core_area if self.core_area is not None else (x+l, y+b, u-r, v-t)
        if self.core_area is None and (self.core_margin or self.core_margins is not None or rules):
            if x+l >= u-r or y+b >= v-t:
                key = "core_margins" if self.core_margins is not None else "core_margin"
                raise ValueError(f"{key}: no positive core remains inside die")
        if self.core_area is not None or self.core_margins is not None or rules:
            box(core, "core_area")
        return insets, core

    def floorplan_notes(self):
        """Describe inactive row settings without warning each time the design is resolved."""
        if self.macros or not self.row_rules:
            return []
        keys = [f"row_rules.{k}" for k in ("halo_x", "halo_y") if k in self.row_rules]
        if not keys:
            return []
        return [f"{', '.join(keys)} ignored because the design has no macros. "
                "Remove unused halos or specify macro instances to cut rows around them."]

    def pad_notes(self, pdk) -> list[str]:
        """Signal pads the pad plan's output and analog rules pass over."""
        from .padplan import signals_without_kind
        pads = signals_without_kind(self.pads, pdk.io_roles, self.pad_kinds) if pdk is not None else []
        if not pads:
            return []
        return [f"{len(pads)} signal pad(s) without a kind (pad_kinds: input, output or analog): the rules for output "
                f"and analog pads do not see them: {', '.join(pads[:6])}{', ...' if len(pads) > 6 else ''}"]

    def resolve(self, pdk) -> "Design":
        """Fill every field left unset from the PDK's defaults (idempotent)."""
        import copy
        if self.mode == "die" and not self.is_core:
            raise ValueError("is_core: false does not go with mode: die, the chip's top level. Leave is_core out; "
                             "max_route_layer limits its routing")
        self.pin_placement = pin_settings(self.pin_placement)
        if self.pin_placement:
            check_pin_placement(self.pin_placement, self.floorplan_def, self.harness, self.mode, self.die, pdk)
            if self.netlist and os.path.isfile(self.netlist):
                self.check_pin_names(self.netlist, pdk)
        self.core_geometry(pdk.site)
        if self.row_rules:
            rules = self.row_rules
            requested = set(rules.get("additional_sites", [])) | set(rules.get("flip_sites", []))
            if requested:
                from .lef import site_names
                paths = [pdk.tech_lef, *pdk.cell_lefs, *self.extra_lefs, *(m.lef for m in self.macros)]
                # Runner-only LEFs are checked against the linked database below.
                if all(p and os.path.isfile(p) for p in paths):
                    unknown = requested - site_names(tuple(paths))
                    if unknown:
                        raise ValueError(f"row_rules: unknown LEF sites {sorted(unknown)}")
        pd, an = pdk.pdn_defaults, pdk.analog_defaults
        if not self.min_route_layer:
            self.min_route_layer = pdk.min_layer
        if not self.max_route_layer:
            self.max_route_layer = pdk.max_layer_core if self.is_core else pdk.max_layer_macro
        if self.clock_min_layer is not None or self.clock_max_layer is not None or self.routing_obstructions or self.digital_ndrs or self.global_routing:
            self.route_limits(pdk)
        p = self.pdn
        if p.rings is None:
            p.rings = self.mode == "die" and bool(self.pads)
        if p.ring_connect_to_pads is None:
            p.ring_connect_to_pads = self.mode == "die" and p.rings
        # Some PDKs need a wider mesh and extra vias to reach their core ring.
        # Apply these defaults only to that pair. Explicit grid choices still win.
        if (self.is_core and p.rings and pd.get("ring_grid") and
                (p.ring_layers is None or set(p.ring_layers) == set(pd["ring_layers"]))):
            pd = {**pd, **pd["ring_grid"]}
        if p.rail_layer is None:
            p.rail_layer = pd.get("rail_layer", pdk.layers[0])
        if p.rail_width is None:
            p.rail_width = pd["rail_width"]
        macro = not self.is_core
        if p.straps is None:
            key = "straps_macro" if macro and "straps_macro" in pd else "straps"
            p.straps = [Strap(**s) for s in pd.get(key, [])]
            p.straps_from_pdk = True  # may be scaled down to a small core (steps.fit_straps)
        if p.connects is None:
            key = "connects_macro" if macro and "connects_macro" in pd else "connects"
            p.connects = [tuple(c) for c in pd.get(key, [])]
            p.connects_from_pdk = True
        for f, default in (("ring_width", 2.0), ("ring_spacing", 1.6), ("ring_core_offset", 2.0)):
            if getattr(p, f) is None:
                setattr(p, f, pd.get(f, default))
        if p.ring_layers is None:
            p.ring_layers = tuple(pd.get("ring_layers", pdk.layers[-2:]))
        p.check_grid(self, pdk)
        if self.analog_ndr is None:
            self.analog_ndr = copy.deepcopy(an["ndr"])
        if self.analog_row_blocked_layers is None:
            self.analog_row_blocked_layers = tuple(an.get("row_blocked_layers", ()))
        if self.analog_supply_layers is None:
            self.analog_supply_layers = tuple(an.get("supply_layers", pdk.layers[-3:]))
        if self.analog_supply_ndr is None:
            self.analog_supply_ndr = copy.deepcopy(an["supply_ndr"])
        if not self.pad_masters.get("corner") and pdk.io_corner and self.mode == "die":
            self.pad_masters = dict(self.pad_masters, corner=pdk.io_corner)
        if not self.pad_masters.get("fill") and pdk.io_fill and self.mode == "die":
            self.pad_masters = dict(self.pad_masters, fill=list(pdk.io_fill))
        if self.mode == "die" and pdk.io_lefs:  # the IO library views the pad ring uses
            used = {p.master for p in self.pads} | {self.pad_masters.get("corner")} | set(self.pad_masters.get("fill", []))
            for m in sorted(x for x in used if x):
                lef = pdk.io_lefs.get(m)
                if lef and lef not in self.extra_lefs:
                    self.extra_lefs.append(lef)
        return self

    def signal_pin_names(self, names, pdk):
        """Use the same supply aliases for netlist and linked signal coverage."""
        supplies = {self.net("VDD"), self.net("VSS"), *self.analog_supplies, *self.supply_names.values(),
                    *(self.net(x[k]) for x in self.power_domains for k in ("supply", "ground"))}
        patterns = []
        for entry in getattr(pdk, "power_pins", ()):
            supplies.add(self.net(entry["net"]))
            patterns.append(re.compile(entry["pin"]))
        return {n for n in names if n not in supplies and not any(p.fullmatch(n) for p in patterns)}

    def check_pin_names(self, netlist, pdk=None):
        cfg = self.pin_placement
        if not cfg or not cfg.get("groups") or not (cfg.get("strict", True) or cfg.get("require_all_ports")):
            return
        from .netlist import read_verilog
        ports = read_verilog(netlist, self.top).port_bits()
        if ports:  # ANSI or generated declarations may only be visible after linking.
            selected = {p for g in cfg["groups"] for p in g["pins"]}
            signals = self.signal_pin_names(ports, pdk)
            missing = selected - signals
            if cfg.get("require_all_ports") and signals - selected:
                raise ValueError(f"ports without a pin group: {sorted(signals - selected)}")
            if missing and cfg.get("strict", True):
                raise ValueError(f"unmatched pin constraints: {sorted(missing)}")

    def root_capabilities(self) -> set:
        """What the design itself gives the first step: its netlist (instead of RTL), and with a ``layout`` (a
        routed database from another flow) everything up to routing."""
        if self.layout:
            return {"netlist", "floorplan", "power_grid", "placed", "clock_tree", "routed"}
        return {"netlist"} if (self.netlist and not self.rtl) else set()

    def input_files(self) -> list[str]:
        files = [self.sdc, *self.extra_lefs, *self.extra_libs, *self.rtl, *self.rtl_verilog, *self.rtl_blackboxes,
                 *self.generator_inputs, *self.rtl_data]
        for root in self.rtl_data_dirs:
            files.extend(rtl_directory_files(root))
        if self.layout:
            files.append(self.layout)
        if self.signoff_sdc:
            files.append(self.signoff_sdc)
        if self.netlist or not (self.rtl or self.rtl_generator):
            files.append(self.netlist)
        if self.mode == "macro" and self.floorplan_def:
            files.append(self.floorplan_def)
        for m in self.macros:
            files.append(m.lef)
            files.extend(m.view_digests)
            if isinstance(m.lib, dict):
                files += list(m.lib.values())
            elif m.lib:
                files.append(m.lib)
            files += [f for f in (m.gds, m.cdl, m.verilog_pwr) if f]
        return files

    def route_limits(self, pdk):
        """Resolve independent ranges. Digital shapes must respect signal routing bounds."""
        from math import isfinite
        layers = list(pdk.layers)
        lo = self.min_route_layer
        hi = self.max_route_layer
        cmin = self.clock_min_layer
        cmax = self.clock_max_layer if self.clock_max_layer is not None else hi
        # A core's default signal ceiling is a routing policy, not a stack limit.
        top = layers[-1] if self.is_core else pdk.max_layer_macro
        if cmin is None:
            preferred = getattr(pdk, "clock_min_layer", None)
            cmin = lo
            if preferred in layers and lo in layers and cmax in layers:
                if layers.index(lo) <= layers.index(preferred) <= layers.index(cmax):
                    cmin = preferred
        floor = layers[0]  # min_layer is a default, just like max_layer_core
        for a, b in ((lo, hi), (cmin, cmax)):
            if (a not in layers or b not in layers or not
                    layers.index(floor) <= layers.index(a) <= layers.index(b) <= layers.index(top)):
                raise ValueError(f"invalid routing range {a}-{b}, allowed {floor}-{top}")
        signals = layers[layers.index(lo):layers.index(hi)+1]
        clocks = layers[layers.index(cmin):layers.index(cmax)+1]
        for obs in self.routing_obstructions:
            rect = obs["box"]
            if (obs["layer"] not in signals + clocks or len(rect) != 4
                    or any(type(v) not in (float, int) or not isfinite(v) for v in rect)
                    or rect[0] >= rect[2] or rect[1] >= rect[3]):
                raise ValueError("routing_obstructions needs an active layer and an ordered box in microns")
        names = {"ANALOG", "ANALOG_SH", "ASUPPLY"}
        clocks_known = set(self.clock_ports) | set(self.clock_nets)
        via_names = None
        all_via_lefs_local = True
        for rule in self.digital_ndrs:
            name = rule["name"]
            if (not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or name in names
                    or re.fullmatch(r"CTS_NDR_\d+", name)):
                raise ValueError(f"invalid, reserved or duplicate digital rule name {name}")
            names.add(name)
            if not rule["nets"] or any(not isinstance(n, str) or not n.strip() for n in rule["nets"]):
                raise ValueError(f"{name} needs net selectors")
            for selector in rule["nets"]:
                if "*" in selector:
                    continue  # wildcard expansion filters clock nets in the linked database
                pattern = digital_pattern(selector)
                hits = sorted(n for n in clocks_known if pattern.fullmatch(digital_name(n)))
                if hits:
                    raise ValueError(f"{name}: {selector!r} selects clock nets managed by CTS: {hits}")
            if not (rule.get("width") or rule.get("spacing")):
                raise ValueError(f"{name} needs layer widths or spacings")
            for arg in ("width", "spacing"):
                for layer, v in rule.get(arg, {}).items():
                    if layer not in signals or type(v) not in (int, float) or not isfinite(v) or v <= 0:
                        raise ValueError(f"invalid digital_ndrs {arg} for {layer}")
            if any(not isinstance(v, str) or not v.strip() for v in rule.get("vias", [])):
                raise ValueError(f"invalid vias for {name}")
            if rule.get("vias") and os.path.isfile(pdk.tech_lef):
                from .lef import tech_vias
                if via_names is None:
                    via_names = tech_vias(pdk.tech_lef)
                    for path in set(self.extra_lefs) | {m.lef for m in self.macros}:
                        if path and os.path.isfile(path):
                            via_names.update(tech_vias(path))
                        else:
                            all_via_lefs_local = False
                unknown = set(rule["vias"]) - via_names
                # A runner-only LEF may supply the via. Always check findVia at installation.
                if unknown and all_via_lefs_local:
                    raise ValueError(f"{name}: unknown technology vias {sorted(unknown)}")
        for k, minimum in (("macro_extension", 0), ("congestion_iterations", 1)):
            x = self.global_routing.get(k, minimum)
            if type(x) is not int or x < minimum:
                raise ValueError(f"global_routing.{k} must be an integer >= {minimum}")
        return cmin, cmax

    def net(self, name: str) -> str:
        """A supply net's name in this design (supply_names applied)."""
        return self.supply_names.get(name, name)

    def is_ground(self, net: str) -> bool:
        """``net`` (a name in this design) is a ground: the design's VSS, or a net whose logical name (the
        supply_names key that maps to it, else its own) is a ground's (VSS*, GND*, VGND*). A declared power domain
        says it itself."""
        for x in self.power_domains:
            if net in (self.net(x["supply"]), self.net(x["ground"])):
                return net == self.net(x["ground"])
        logical = [k for k, v in self.supply_names.items() if v == net] or [net]
        return net == self.net("VSS") or any(n.upper().startswith(("VSS", "GND", "VGND")) for n in logical)

    def excluded_in(self, netlist: str, pdk) -> list[str]:
        """Cells of ``netlist`` the PDK or the design excludes (waivers left out)."""
        if not (pdk.exclude or self.dont_use):
            return []
        from .netlist import read_verilog
        try:
            used = {i.cell for i in read_verilog(netlist, self.top).instances}
        except Exception:  # not parseable here: OpenROAD's read reports it
            return []
        return sorted(c for c in used if pdk.excluded(c, self.dont_use) and c not in self.allow_excluded)

    def problems(self, pdk=None) -> list[str]:
        """What is wrong with the description itself, apart from missing files. A plan and a run apply the same rules."""
        problems = []
        for m in self.macros:
            m.verify_views()
            if m.lvs not in (None, "blackbox", "flatten"):
                problems.append(f"macro {m.inst}: lvs must be 'blackbox', 'flatten' or absent, got {m.lvs!r}")
            if m.lvs == "flatten" and (m.abstract or not m.gds or not m.cdl):
                problems.append(f"macro {m.inst}: lvs flatten requires full GDS and CDL views")
        if self.pin_placement:
            check_pin_placement(self.pin_placement, self.floorplan_def, self.harness, self.mode)
        if self.mode not in ("macro", "die"):
            problems.append(f"unknown mode {self.mode!r}")
        if self.mode == "macro" and not (self.floorplan_def or self.die or self.core_utilization or self.harness):
            problems.append("macro mode needs floorplan_def, die or core_utilization")
        if not self.netlist and not self.rtl and not self.rtl_generator:
            problems.append("needs netlist (gate level) or rtl (synthesized by the synth step)")
        if self.layout and self.rtl:
            problems.append("layout starts from a routed database: give its netlist, not rtl")
        if self.core_utilization is not None and not 0 < self.core_utilization < 1:
            problems.append(f"core_utilization must be in (0, 1), not {self.core_utilization}")
        for inc in self.rtl_includes:
            if not os.path.isdir(inc):
                problems.append(f"rtl include directory {inc} not found")
        if self.mode == "die" and not self.die:
            problems.append("die mode needs die box")
        from .padplan import kind_problems
        problems += kind_problems(self.pads, self.pad_kinds)
        stray = [n for n in self.analog_shield if n not in self.analog_nets]
        if stray:
            problems.append(f"analog_shield names nets that are not analog_nets: {stray}")
        if self.analog_keepaway and not self.analog_shield:
            problems.append("analog_keepaway applies to the analog_shield nets; none given")
        if pdk is not None:
            self.resolve(pdk)
            top = pdk.layer_index(pdk.max_layer_macro)
            if not self.is_core and self.max_route_layer in pdk.layers and pdk.layer_index(self.max_route_layer) > top:
                problems.append(f"embedded macro (DESIGN_IS_CORE false) cannot route on {self.max_route_layer} "
                                f"(top layer {pdk.max_layer_macro})")
            for s in self.pdn.straps:
                if not self.is_core and s.layer in pdk.layers and pdk.layer_index(s.layer) > top:
                    problems.append(f"embedded macro cannot use {s.layer} straps (top layer {pdk.max_layer_macro})")
            for ly in (self.min_route_layer, self.max_route_layer, *(s.layer for s in self.pdn.straps)):
                if ly not in pdk.layers:
                    problems.append(f"{ly} is not a routing layer of {pdk.name}")
            lo, hi = self.min_route_layer, self.max_route_layer
            if lo in pdk.layers and hi in pdk.layers and pdk.layer_index(lo) > pdk.layer_index(hi):
                problems.append(f"min_route_layer {lo} is above max_route_layer {hi}")
        if pdk is not None and self.netlist and os.path.isfile(self.netlist):
            bad = self.excluded_in(self.netlist, pdk)
            if bad:
                problems.append(f"netlist instantiates cells excluded by the PDK ({', '.join(pdk.exclude_sources) or 'list'}) "
                                f"or the design: {bad}; replace them or waive with allow_excluded")
        bad_dt = set(self.dont_touch or {}) - {"instances", "nets_driven_by", "nets"}
        if bad_dt or not all(isinstance(v, list) and all(isinstance(x, str) and x for x in v)
                             for v in (self.dont_touch or {}).values()):
            problems.append("dont_touch takes instances, nets_driven_by and nets, each a list of name patterns"
                            + (f" (unknown: {sorted(bad_dt)})" if bad_dt else ""))
        cuts = self.timing_loop_cuts or []
        if not isinstance(cuts, list) or not all(isinstance(c, str) and re.fullmatch(r"[^\s/][^\s]*/[^\s/]+", c)
                                                 for c in cuts):
            problems.append(f"timing_loop_cuts takes instance pins, inst/pin (no patterns): {cuts}")
        problems += coverage_policy_problems(self.constraint_coverage or {})
        if self.power_domains or self.direct_crossings:
            from . import power_domains
            problems += power_domains.problems(self, pdk)
        return problems

    def validate(self, pdk=None, check_pdk_files: bool = True, runner_prefixes: tuple[str, ...] = ()):
        """Check the description and that every host-side input exists.

        Paths under ``runner_prefixes`` live where OpenROAD runs (e.g. inside
        the container); they are checked by the session before any read."""
        def local(f):
            return not any(str(f).startswith(p) for p in runner_prefixes)

        problems = self.problems(pdk)
        missing = [f for f in self.input_files() if f is None or (local(f) and not os.path.isfile(f))]
        if pdk is not None and check_pdk_files:
            missing += [f for f in pdk.files() if local(f) and not os.path.isfile(f)]
        if missing:
            problems.append("missing input files:\n  " + "\n  ".join(str(m) for m in missing))
        if problems:
            raise MissingInput("; ".join(problems))


def pin_settings(cfg, errors=None):
    """Validate the shape for Python and file callers. Optional nulls inherit defaults."""
    from .fields import PIN_PLACEMENT, check_object
    if cfg is None:
        return {}
    if not isinstance(cfg, dict):
        raise ValueError(f"pin_placement: expected a mapping, got {type(cfg).__name__}")
    if not cfg:
        return cfg
    structural = []
    check_object("pin_placement", PIN_PLACEMENT, cfg, structural)
    if structural:
        if errors is None:
            raise ValueError("\n".join(structural))
        errors.extend(structural)
        # Keep independent semantic checks, but suppress consequences of a malformed input.
        invalid = {e.split(":", 1)[0].split("[")[0] for e in structural}
        if "pin_placement.groups" in invalid:
            invalid.add("pin_placement.require_all_ports")
        if "pin_placement.min_distance" in invalid:
            invalid.add("pin_placement.in_tracks")
        cfg = {k: v for k, v in cfg.items() if f"pin_placement.{k}" not in invalid}
    if any(v is None for v in cfg.values()):
        return {k: v for k, v in cfg.items() if v is not None}
    return cfg


def check_pin_placement(cfg, template=None, harness=None, mode="macro", die=None, pdk=None):
    from math import isfinite

    structural = []
    cfg = pin_settings(cfg, structural)
    if not cfg:
        if structural:
            raise ValueError("\n".join(structural))
        return
    errors = []
    if harness or mode == "die":  # schema.validate diagnoses an unknown mode itself
        errors.append("requires a soft macro without harness-owned pins")
    if template and set(cfg) - {"strict", "copy_power_pins"}:
        errors.append("floorplan_def owns placement, only strict and copy_power_pins apply")
    if not template and "copy_power_pins" in cfg:
        errors.append("copy_power_pins needs a floorplan_def")
    distance = cfg.get("min_distance")
    if cfg.get("in_tracks") and type(distance) is not int:
        errors.append("in_tracks requires min_distance in whole tracks")
        distance = None
    for k in ("min_distance", "corner_avoidance", "length", "extension", "thickness"):
        if k not in cfg:
            continue
        values = cfg[k] if k in ("length", "extension", "thickness") else [cfg[k]]
        for n in values:
            if (type(n) not in (float, int) or not isfinite(n) or n < 0
                    or (n == 0 and k not in ("extension", "corner_avoidance"))
                    or (k == "thickness" and int(n) != n)):
                errors.append(f"invalid {k}")
                if k == "min_distance":
                    distance = None
                break
    if cfg.get("require_all_ports") and not cfg.get("groups"):
        errors.append("require_all_ports requires pin groups")
    if cfg.get("annealing") and cfg.get("groups"):
        errors.append("annealing does not preserve ordered pin groups")

    def interval(region):
        if not isinstance(region, str):
            errors.append(f"invalid pin region {region!r}")
            return None
        m = re.fullmatch(r"(left|right|top|bottom):(?:\*|(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?))", region)
        if not m or (m[2] and not (float(m[2]) < float(m[3]) and isfinite(float(m[3])))):
            errors.append(f"invalid pin region {region!r}")
            return None
        edge = m[1]
        axis = int(edge in ("left", "right"))
        bounds = (die[axis], die[axis+2]) if die else (0, float("inf"))
        start, end = (float(m[2]), float(m[3])) if m[2] else bounds
        if start < bounds[0] or end > bounds[1]:
            errors.append(f"pin region {region} lies outside die")
            return None
        return edge, start, end

    def register(region, intervals, kind):
        current = interval(region)
        if current:
            edge, start, end = current
            if any(e == edge and max(lo, start) < min(hi, end) for e, lo, hi in intervals):
                errors.append(f"overlapping pin {kind} at {region}")
            intervals.append(current)
        return current

    blocked, taken, seen = [], [], set()
    for region in cfg.get("exclude", []):
        register(region, blocked, "exclusions")
    for group in cfg.get("groups", []):
        pins = group["pins"]
        if not pins or any(not isinstance(n, str) or not n.strip() for n in pins):
            errors.append("pin group requires non-empty literal names")
        elif len(set(pins)) != len(pins) or seen.intersection(pins):
            errors.append("pin assigned more than once")
        else:
            seen.update(pins)
        region = group["region"]
        current = register(region, taken, "groups")
        if not current:
            continue
        edge, start, end = current
        pitch = 0
        if pdk and len(pdk.pin_layers) == 2:
            horizontal = edge in ("left", "right")
            layer = pdk.pin_layers[0 if horizontal else 1]
            axis = "y" if horizontal else "x"
            match = re.search(rf"(?m)^make_tracks\s+{re.escape(layer)}\s+.*?-{axis}_pitch\s+([\d.]+)",
                              pdk.tracks_script)
            if match:
                pitch = float(match[1])
        gap = pitch
        if distance is not None:
            gap = max(pitch, pitch * distance if cfg.get("in_tracks") else distance)
        # Upper bound on contiguous slots. The placer checks actual track alignment.
        free = [(start, end)]
        for e, lo, hi in blocked:
            if e == edge:
                free = [(a, b) for x, y in free for a, b in ((x, min(y, lo)), (max(x, hi), y)) if b > a]
        if not any(b-a + 1e-9 >= gap*(len(pins)-1) for a, b in free):
            errors.append(f"pin group cannot fit available interval {region}")
    if structural or errors:
        raise ValueError("\n".join(structural + [f"pin_placement: {msg}" for msg in errors]))
