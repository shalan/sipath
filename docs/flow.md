# How the flow works

Part of the [SiPath documentation](README.md).

New to the flow? [Follow GCD8 from RTL to a routed layout](blog/introducing-sipath.md).
If you already have a run directory, [read the selected result](#read-a-run).

(`synth`) → `floorplan` → (`macros`) → `physical` → `place` → `cts` →
`route_analog` → `route_digital` → `route_repair` → (`fill`) → `extract` →
`signoff` → (`views`, `integrate`). [Exploration](#exploration-mode) reports
a PPA estimate from global routing and skips detailed routing. `drc`,
`density`, `lvs`, `lvs_full`, `lvs_netgen`, `antenna`, `timing`, `magic_drc`,
`xor` and `harness` run single signoff checks.

## What each step needs

The order above is the reference flow, not a rule. Each step declares the
capabilities it needs from its parent chain and those it adds, and a flow may
list steps in any order that satisfies them. A step whose chain lacks one is
refused before any tool starts, naming what is missing and the step that gives
it: a design-file flow is checked as a whole before its first step runs (also
by `sipath run <file> --plan`, and `sipath validate` for the shipped examples),
`Flow.step` checks each step, and MCP's `run_step` checks before its job starts.

| step | needs | adds |
|---|---|---|
| `synth` | (RTL in the design) | netlist |
| `floorplan` | netlist (the design's, or synthesis') | floorplan |
| `macros` | floorplan | macros_placed |
| `physical` | floorplan | power_grid (grid, taps, endcaps) |
| `place` | floorplan, power_grid | placed |
| `cts` | placed | clock_tree |
| `route_analog` | placed | analog_routed |
| `route_digital` | placed | routed |
| `route_repair` | routed | |
| `fill` | routed | filled |
| `extract` | routed | parasitics |
| `signoff` | routed; parasitics when timing is among its checks | signoff, powered_netlist and gds when every variant streams it |
| check steps (`drc`, `lvs`, `timing`, ...) | as signoff for their checks | powered_netlist; gds for the checks that stream it |
| `views` | signoff, gds, parasitics | views |
| `integrate` | gds | chip_gds |
| `precheck` | gds, powered_netlist | |
| `ppa` | placed | |
| an ECO | routed | refreshes parasitics if the ECO extracts again |

Run `extract` after the last layout edit, including fill or a custom routing
step. An edit invalidates earlier parasitics. A replacement netlist also
requires a new physical implementation. Read-only checks preserve parasitics.
Without a current extraction, `ppa` reports a placement estimate and
timing signoff and `views` require a new extraction.

A plugin declares its own (`@registry.step("name", requires={"placed"},
provides={"..."})`, or `fn.requires` / `fn.provides` on a step imported by
path); `requires` may be a function of the step's parameters, as signoff's
is. A step that declares neither runs unchecked, with a warning, and the steps
after it are not checked either. Every attempt records its chain's
capabilities in `graph.json`.

A plugin's step also names the score its attempts are selected by when the
flow names none (`score="name"`): `auto` knows only sipath's own metrics, so
a plugin's tool step without one ends with "no score". Its tools see the
run's inputs, its work directory and the PDK files sipath reads; anything
else (a PDK's Verilog models, the plugin's data) is mounted first, with
`sipath.tools.run.mount(ctx, path)` or `run_tool(..., mounts=[...])`.

A plugin step's code is part of the run's identity, so a resume runs it
again after an edit: its module and the modules of the plugin's own that it
imports, transitively, including imports inside functions (#221). A package's
`__init__.py` that is only on the way to a module (`from . import x`, `import
pkg.x`) counts as a file without what it imports, so a plugin whose
`__init__` imports every step module does not make each step depend on all
of them; a name taken from the package itself (`from pkg import f`) follows
the `__init__` and its imports.

Registered steps also fingerprint their captured values and positional and
keyword defaults. This includes tool steps that report checks after signoff.
Opaque bindings prevent reuse. Put external policy in declared parameters
or stable, serializable bindings so changes are visible on resume.

Signoff fingerprints the enabled plugin check functions and their package
helpers, including installed plugins. Changing a checker reruns signoff
and its consumers while keeping the unaffected layout steps. For a
`functools.partial` checker, the target and its bound scalar, list, tuple
or dictionary arguments contribute to the fingerprint. For decorators
using `functools.wraps`, the wrapper's defining module and its local imports,
captured values and defaults count alongside the wrapped function.
An ordinary checker function also contributes its captured values and
positional and keyword defaults. Bound methods, callable instances and
opaque bindings prevent reuse of the affected signoff step.

A step adds its own results to the run's verdict (#219) with
`ctx.outputs["checks"] = {"dft": {"status": "passed", "required": True,
"detail": "...", "evidence": [path]}}`. Status is passed, failed,
inconclusive or skipped; required defaults to true. Such a check counts as
signoff's do: a required one that failed fails the verification and the exit
status, a later change to the design makes it stale, and a passed one whose
evidence file is missing is inconclusive. A name sipath uses for its own
checks (`drc`, `equivalence`, ...) is kept apart as `<step>:<name>`.
On the same layout, separate steps that publish the same check name retain
separate results. The later name is qualified with its step, so an advisory
pass cannot replace a required failure. After an ECO or another layout
change, rerunning `scan` replaces the stale step results for `scan` even
if the step name changed. Other stale checks still need to run again.

A plugin adds a part to the run report after its Steps table with
`@registry.report_section("Title")`: the function gets what the report is
made from (`run["chain"]`, the result's attempts, first step first;
`run["verification"]`; `run["workdir"]`) and returns Markdown, or None to
leave the section out. `sipath report <workdir>` loads the run's plugins
again for their sections.

## Floorplan and pads
- A soft macro takes its die, rows and pins from a DEF, or a die box or a
  utilization with pins placed at random, then by the cells after a first
  placement. PDK straps too wide for a small core are scaled to it.
- `Design(is_core=False)` (an embedded macro) routes up to the PDK's
  `max_layer_macro` (Sky130 met4, IHP Metal4); straps above it are refused.
  A die is always a core: `is_core: false` with `mode: die` is refused.
- Pad plan rules (`sipath.padplan`) are checked before any pad is placed:
  supply pads abut their return pad; a VDDIO/VSSIO pair on every edge with
  signal pads; at most 8 outputs per IO pair; core supply on at least 2
  edges; analog pads on an edge with VDDA/VSSA and never next to an output.
  A `pad_kinds` entry with an unknown kind or pad name is refused before the
  run. A signal pad without a kind is reported, as the output and analog rules
  pass over it.
- Every gpiov2 control pin is tied: core-domain pins from tie cells, `*_H`
  pins from the pad's own TIE_HI_ESD/TIE_LO_ESD; any floating pad input fails
  the floorplan. Pad timing comes from the PDK's pad Liberty per process: on
  mcu8 an input pad's PAD->IN is 1.35 ns at tt and an output pad's OUT->PAD
  5.24 ns at ss.
- The pad ring is generic: corner site and row depths from the corner cell,
  corner rotation from the edges its buses exit, pad rotations by trial
  (core-side pins must face the core), ring buses from the IO fillers.
  `examples/ihp_ring.py` closes the ring on IHP SG13G2 with nothing
  configured (rotations R0/R270/R0, against sky130's R180/R90/R180).

## Hard macros (`macroplace.py`)
- A macro with a `location` is frozen (LOCKED). Otherwise the `macros` step
  places it with one of four methods, and every attempt is scored the same
  way: a quick global and detailed placement and global route of the
  standard cells (then unplaced again); `macro_quick` = least overflow, then
  quick HPWL + 4 × analog HPWL.
- `random` (default): `samples` legal positions per macro on the row/site grid
  from `random.Random(seed)` (some against a core edge), each in every allowed
  orientation; the objective is macro-net HPWL + 4 × analog-net HPWL over
  placed terminals (pin-accurate, so orientation and pin side count).
- `bus` groups movable banks of the same master by the actual nets driving
  matching data bits. For example, try `{method: bus, orients: [R0, MX]}`
  as another `macros` variant alongside `random`. Use only orientations
  allowed by the macro and its power grid. The default recognizes common
  write ports such as `DI[0]` and `din0[0]`. Set `bus_ports: [WD]` for
  another exact port name. At least `bus_min_bits` (default 4) distinct
  nets must share the same set of banks. Buffers and muxes break a match.
  The search tries two facing rows or columns at grid-aligned anchors,
  preferring low summed per-bit HPWL between transformed input pin centers.
  Other banks, including groups without a legal candidate, use `random`.
  If they find no room beside the groups, every movable macro does, with
  the same seed.
  Fixed banks stay fixed. Inspect `outputs.bus_groups` for matches, fallback
  reasons and `input_hpwl_um`. This estimate excludes drivers and other
  loads. Compare the resulting congestion, power access and routed timing.
  The live test `LiveMacroPlacers.test_sram8_bus` uses the public `sram8`
  example with a 2300 µm die width so four banks fit along each side.
- `mpl`: `rtl_macro_placer` with keepouts as temporary blockages.
- `cdlns`: Team Macro Polo's CD-LNS placer from the Partcl/HRT Macro
  Placement Challenge 2026 (coordinate descent + large-neighbourhood search +
  annealing; the best-ranked CPU-only entry), run for `placer_seconds` in a
  separate Python with PyTorch (`sipath setup-placer`, config
  `placer_python`). SiPath exports the floorplan after a quick mixed-size
  global placement (macros with pin offsets, standard cells clustered into
  movable soft macros, IO pins, keepouts as fixed blocks), hands the placer a
  legal start with rule-aware spacing, and snaps the result to the grid.
  The placer schedules its phases on a clock. With `placer_budget: work`
  (the default) SiPath gives it a work clock that advances by the reference
  cost of its work (`third_party/work_clock.py`), so the same input and seed
  give the same placement on any machine. On sram8 the result matches the
  wall clock's within 1% in cost and iteration counts, at 20 s and 120 s.
  `placer_budget: time` keeps the wall clock, whose results vary with the
  machine's speed and load.
- Rules for every method: halo, `macro_channel` (no sliver channel between
  macros or to the core edge), `macro_pin_clearance` (space in front of pin
  edges), `analog_guard` (extra space around analog macros and a standard-cell
  blockage band; rows are cut under it). Results compared under
  [Benchmarks](benchmarks.md#macro-placement).

## Power (`physical`)
- Followpin rails plus straps. A die with pads gets a core ring joined to its
  supply pads; a macro gets one when asked (`PdnSpec(rings=True)`).
  Nothing else feeds a die's grid, so the plan and the run refuse a die whose
  `pad_supplies` put no supply pad on VDD or VSS, or whose `pdn` turns the
  ring or `ring_connect_to_pads` off. `physical` fails when a supply ends up
  joined to no pad. If a step of your own feeds the grid, set
  `pad_rules: {require_core_supply_connected: false}`.
  Endcaps and taps (`place_endcaps`, `place_tapcells`); the step fails unless
  the endcap count is twice the row-segment count, and on any row without a
  tap (row pieces too short for a tap are cut).
- The power connector (`sipath.powerconnect`) straps tabs pdngen cannot reach
  (under the cells' own upper-metal obstructions): the power pads' core-side
  tabs to the core ring, the analog macros' 1.8 V tabs to the grid. Each strap
  avoids other nets and obstructions and gets a via stack; a short between
  special nets fails the step. So does a grid-net tab left with no strap
  (`power_connections_failed` lists them with each direction's reason; a tab
  whose overlap with a reachable target is under the 1 µm strap minimum says
  `narrow` rather than out of reach).
- A macro whose tabs need geometry the generic strap cannot draw (a tab
  narrower than the strap minimum, an escape that bends around its
  obstructions) names a supply adapter: `supply_adapter: <name>` (a plugin's,
  `@registry.supply_adapter("name")`, or `module:function`) and
  `supply_adapter_options`. The adapter connects each of its grid-net tabs
  pdngen left off the grid, in place of the generic strap. It gets a
  `powerconnect.SupplyRequest`: the pin's shapes, the special wiring and the
  macro's obstructions in die coordinates, `draw` (special wiring and via
  arrays from the PDK's vias) and `connect` (the generic strap with this
  macro's own limits). It returns `{ok, why}`, and its word is not the
  connection: the step fails the pin when what it added leaves the die or
  crosses any macro's obstruction on that layer (other than on the pin's own
  metal, which an abstract's obstruction often covers), when no special shape of the
  net then touches the pin on the pin's layer, or when the adapter raises.
  Shorts between special nets fail the step as for straps, `extract` fails a
  grid `check_power_grid` finds unconnected, and signoff DRC checks
  enclosures and spacing. `power_connections` names the adapter on each of
  its pins (metric `power_straps_adapted`); the adapter's code is part of the
  run's identity, so a resume redoes `physical` after it changes: its module
  and the modules of its own it imports, transitively (a helper module
  edited counts; the standard library and installed packages do not), as for
  a plugin's steps. The global
  strap minimum is not lowered. `sipath/examples/plugin_example.py` has one
  (`listed_shapes`: boxes listed per pin in the design file).
- 3.3 V analog supplies (VDDA/VSSA) are routed from a launch point at the pad
  tab to the macro tabs on met3–met5 with a 2 µm rule, frozen as special nets
  and strapped to the pad.
- `extract` runs `check_power_grid` (against the pad terminals when they
  exist) and `analyze_power_grid` for every supply, and fails on a supply that
  is not connected ([Power-grid geometry](pdn-geometry.md)).

## Frozen cells (`dont_touch`)
- `dont_touch` lists `instances`, `nets_driven_by` (the nets those
  instances drive) and `nets`, as name patterns. `physical` sets OpenROAD's
  dont_touch on them after the supply hookup; the flags live in the database,
  so every later step keeps them: placement, CTS and repair neither resize,
  buffer nor remove them. A pattern matching nothing fails the step; the
  counts are the `dont_touch` output and the `dont_touch_instances` and
  `dont_touch_nets` metrics.
- Antenna repair releases the frozen nets for the repair alone and freezes
  them again after; the diodes it adds are listed (`dont_touch_diodes`).
  Analog and feedthrough nets are never released.
- The post-route DRV upsize skips frozen drivers (`drv_frozen`). Global
  placement's own sizing fails on a frozen net it must buffer (RSZ-3006):
  the step names the net and says to drop it from `nets_driven_by`.
- clkmix (`sipath/examples/clkmix.yaml`, the ring oscillator frozen: 8
  instances, 7 nets): after placement, CTS and post-route repair the seven
  inverters and the mux keep their masters and every delay-line net still has
  only its driver and load; DRC 0, LVS match, setup +1.28 ns and hold
  +0.10 ns over nine corners (2026-12-04; `LiveClkmix` checks the frozen
  masters and nets nightly).

## Placement and CTS
- `global_placement -timing_driven -routability_driven`,
  `estimate_parasitics -placement`, `repair_design`, `repair_timing`,
  `detailed_placement`, `improve_placement`, `optimize_mirroring`, then
  `check_placement`. `repair_tie_fanout` first: one tie cell per load.
- Repair keeps the PDK's `repair_margins.fanout` loads free below the fanout
  limit in effect (sky130: 1 below 10), here and on the global routes, and
  puts the limit back after. A diode added later by antenna repair is one
  more load, and a net repaired to exactly the limit then failed max fanout
  at signoff (#190: a picorv32 repeater with 10 loads and a diode).
- The target density global placement used is the `placement_density`
  metric. gpl raises a target below what the free area allows (GPL-0302), so
  every lower `density` places alike; the step's `density` output says when
  it was raised, and the run logs a warning (gcd8 at 65% core utilization:
  0.65, 0.7 and 0.8 all placed at 0.87).
- After legalization, a global route with `-allow_congestion` measures
  congestion (`grt_overflow`, report kept); `congestion_margin` reserves
  head-room on every layer, and the `routability_then_wns` score rejects a
  congested variant by score, not by a crash.
- Datapaths: `column` (one cell per row), `array` (abutted rows) and `slices`
  (`cells[bit][stage]`, stage columns aligned across bits), FIRM, placed
  before taps with tap slots reserved. After every sizing step `reabut`
  re-packs with the current masters and a structure check fails the attempt
  unless every cell sits where the packing puts it.
- Groups: `fence` is a `dbRegion` (EXCLUSIVE) plus a `dbGroup` (inserted cells
  join it if they drive a member, else are evicted); `cluster` is a
  `PHYSICAL_CLUSTER` group shelf-packed at its centroid after placement.
- CTS gets explicit `-clk_nets`; analog nets are refused as clock nets and
  their terminals must be unchanged after CTS.
- The nets are `clock_nets` as given, else the clock ports' nets, each
  followed through cells that are its only load and pass the clock on: a
  combinational standard cell with one output (a clock mux, a buffer, an
  inverter, an AND gate), up to eight in a row. TritonCTS skips a net with
  one sink, so a port that reached its flops through a mux got no tree and
  signoff failed max fanout on the mux (#222). The moved roots are in
  `cts_roots` (`{port net: [instance (master), ..., root net]}`).
- A clock-net pin on a combinational cell inside a timing loop (a ring
  oscillator's mux taking the reference clock) crashes TritonCTS; such pins
  are disconnected for `clock_tree_synthesis` and joined back to the net's
  root after it, unbuffered (`cts_lifted_pins`, logged as a warning; a
  `dont_touch` cell is released for the two pin edits alone). Clock
  gates outside loops (AND gates, integrated clock gates) are clocked as
  usual. The loops are written to `cts_loops.rpt`. `lift_clock_gates: all`
  lifts every combinational sink of a clock net, `none` none; when CTS dies
  with combinational sinks still on the net, the step names them instead of
  failing on a dead session. OpenROAD 26Q4-2853 crashes the same way.
- With a pin lifted, or a clock defined on a pin inside a timing loop (the
  ring's clock on its mux output), CTS runs without dummy loads
  (`cts_dummy_loads_off` gives the reasons). This is a precaution: no crash
  is known there once the loop pin is lifted. Multi-corner runs never use
  dummy loads (see [workarounds](workarounds.md)).
- `max_slew` (ns) and `max_cap` (pF) are the ceilings of CTS's wire-segment
  characterization (`configure_cts_characterization`), set as a pair:
  OpenROAD ignores either one alone and takes both from the buffer's Liberty.
  Given, they change the tree beyond the ceiling itself, because OpenROAD
  then also skips sizing its sink-buffer input capacitance: on aes (measured
  2026-12-04), the
  Liberty's own values (1.5 ns, 0.909 pF) build 806 clock buffers instead of
  190, worst sink slew 0.029 ns instead of 0.080 and skew 0.09 ns instead of
  0.07. The slew only binds below what the segments reach anyway: 0.2, 0.8
  and 1.5 ns built the same tree, 0.03 ns a different one (both OpenROAD
  26Q3-1867 and 26Q4-2853).
- Optional `sink_clustering_size` and `sink_clustering_levels` control the
  sink clustering passed to OpenROAD; `distance_between_buffers` sets buffer
  spacing in micrometres. sky130A sets `distance_between_buffers: 100` in its
  `step_defaults`: without it CTS left aes's upper H-tree levels unbuffered
  (measured 2026-11-16) and
  its root drove 16 level-4 buffers (fanout 17 against 10, 0.31 against
  0.2 pF at signoff); with it the root is clean for 6 more buffers and the
  same skew. Clustering settings only shape the leaves: three of them built
  the same tree. Leave the others unset to retain the tool defaults. Use
  explicit settings when the clock topology violates fanout or timing limits,
  and validate the result at signoff: they are not universal tuning values.
  The UART's initial clock root drove 16 loads against the PDK limit of 10;
  clustering size 8, two clustering levels and 20 µm buffer spacing fixed the
  violation without relaxing the limit.
- Adding these declared CTS parameters changes the resolved step parameters
  and their fingerprints. On resume, older recorded runs rerun `cts` and its
  descendants once; subsequent unchanged resumes can reuse the new results.

## Analog nets (`route_analog`)
- Routed alone first with their NDR (`create_ndr`/`assign_ndr`,
  `set_nets_to_route`), with temporary blockages keeping them off the
  pin-access layers over standard-cell rows. The wiring is rebuilt as
  special wiring, made `setSpecial` and `set_dont_touch`, and a signature of
  the shapes is compared after the digital route: a change fails the attempt.
  Before extraction the exact regular wiring is restored (OpenRCX skips
  special nets); `extract` fails if an analog net has no `*D_NET`.
- **Guard.** The router keeps only the minimum spacing from special wiring,
  so the NDR spacing alone would protect an analog wire only from what was
  routed before it. Obstructions around the frozen wiring (`guard`, default
  on; cut around pins) keep digital wires at the NDR spacing.
- **Shields** (`analog_shield: [nets]`, `shield.py`). OpenROAD's router does
  not shield signal nets, so SiPath draws the shields. A shielded net's NDR
  leaves room for one on each side; every straight segment then gets a
  minimum-width wire of `analog_shield_net` (default the core ground) on both
  sides at the minimum spacing, clipped by the spacing rule around every other
  shape on that layer. A piece is grounded by touching a ground shape, by a
  via where it crosses one on the next layer (pad flush with the inner edge,
  never on or beside another via), or by a tie strap outward on the next
  layer (`shield_tie_um`, default 30 µm, never on the pin-access layers). A
  piece that reaches no ground is dropped, never left floating; no sliver
  overlaps; coverage is reported per net.
- **Keep-away** (`analog_keepaway: true`): obstructions on the layers just
  above and below each shielded segment and its shields (not on pin-access
  layers, cut around pins).
- **Coupling report.** `extract` writes `analog_coupling.json`/`.md` from
  every corner's SPEF: per analog net its total capacitance, its coupling to
  digital nets (sum and largest aggressors, worst corner) and to the other
  analog nets. Metrics `analog_coupling_ff` / `analog_aggressor_ff`; step and
  regression limits bound them. Results under [Benchmarks](benchmarks.md#analog-coupling).

## Routing and repair
- `route_digital`: global route; repair on global-route parasitics in
  incremental mode; `repair_antennas`; detailed route; `check_antennas` and up
  to three antenna repair rounds; RCX to rank the variants (`drc_then_slack`).
  Each round's repair deletes the wires of the nets it changes and the
  detailed router routes them again from their guides (aes on a sparse die:
  185 violating nets, 261 diodes, 392 nets without wires, all routed again).
  Outputs `antenna_log` (`repair_antenna_log` in `route_repair`) keeps, per
  round and also when the attempt fails, the violations, the diodes, the nets
  the repair left without wires and those of them without guides, and the
  nets still without wires after the re-route, by name with their guide
  count. The detailed router skips a net without guides and still reports
  zero violations, so nets the re-route left without wires get one recovery
  route in the same session: global route for those nets only, then detailed
  route (`recovery` in the round: the nets, the router's violations, those
  still without wires; metric `antenna_recovered_nets`). Nets still without
  wires after it fail the attempt, as do violations above `max_drc` (#35).
  Before the post-global-route repair, `crash_bundle: true` (off by default:
  an aes attempt's database alone is 12-30 MB, a route search has dozens of
  attempts) saves `debug/pre-grt-repair/` inside the attempt directory. This contains an ODB,
  current SDC, routing guides, `repair.tcl`, a command journal, `replay.tcl`
  and a manifest with artifact hashes, resolved parameters, runtime and parent
  checkpoint. `outputs.pre_repair_bundle` links the manifest from `graph.json`,
  including after a native crash. These are **diagnostic artifacts**, never
  selectable checkpoints or evidence that routing passed. Turn it on in a
  `route_digital` variant to chase a native crash; no bundle is made when
  `repair_after_grt: false`. An export failure marks the bundle incomplete
  and stops the attempt before repair.

  Run `openroad -no_init -exit /absolute/path/to/replay.tcl` with the recorded
  tool build and the original input paths/mounts. Replay reloads the preceding
  checkpoint and repeats this attempt's commands through repair, rebuilding
  the router's in-memory state. It does **not** restore a process from the ODB
  and guides, and does not rerun earlier placement/CTS steps. Attempt output
  paths are redirected to a fresh `replay-*` directory beside the script;
  unchecked Tcl errors keep their original error policy. For a verified
  checkpoint load, the bundle retains a read-only copy of the exact input
  under `replay_input` in the manifest. Replay uses that copy even after
  the producer is gone. Keep other inputs and any parent without a bundled
  copy available and unchanged. The pre-repair snapshots are for
  inspection; this is a local reproduction aid, not a portable/minimized
  reproducer. Review commands from custom plugins for external side effects
  before replay. Bundles contain design data and local paths and are never
  uploaded automatically. Existing `debug_failed` remains a separate,
  best-effort database export **after** an error if OpenROAD is still alive.

- To require a measured gain, try
  `{step: route_repair, variants: [{guard_repair: true, drv_passes: 2}]}`.
  The opt-in guard starts from the parent's extracted timing. It uses the
  existing bounded resizing, buffering, legalization, equivalence and
  routing checks described below. After a changed pass it extracts again
  after antenna and minimum-area repair. It compares worst setup and
  hold independently across the loaded views. Positive slack can be spent
  down to zero. A new violation or a loss over 1 ps on a failing check
  rejects the candidate. It also compares raw violation counts and worst
  margins for slew, capacitance and fanout across all pins, including
  ports and macros. A change of up to 1 ps of slew or 0.001 pF in a worst
  margin that is already violated counts as no change. At least one
  violation measure must improve without another getting worse. Final
  signoff, corner analysis and waivers still apply separately.

  See `repair_guard.json` in the trial directory for the decision and
  measurements. A no-op records `unchanged`. On rejection, missing timing
  or electrical evidence, a repair requesting a retry, or a repaired layout
  with DRC or antenna violations, unrouted nets or cells outside their
  fence, the guard uses the scheduler's one fresh attempt from the original
  parent with `rounds: 0`. The selected attempt links back with `retry_of` and
  `retry_reason`. This skips sizing and timing edits, while the normal
  routing checks, antenna loop and fillers still run. Hard tool and
  equivalence failures still fail the attempt.
- `route_repair`: RCX; `repair_timing` (resize only, so structural equivalence
  is checked; cells with no output function, such as integrated clock gates,
  compare by their Liberty statetable and clock-gate class; hold buffers
  separately); re-route of the changed nets
  (`eco.patch_route`, a full re-route past a quarter of the nets); RCX again,
  at most two rounds; fillers, decaps swapped for fill cells past the PDK's
  layer cap (`cell_density_<layer>`, [PDKs](pdks-and-runtimes.md#pdks)).
  `drv_sizing` (on by default; `false` repairs timing only), when any
  standard-cell pin is over a slew or capacitance limit, also sizes up, on extracted parasitics, the
  drivers of nets whose standard cells see slew or capacitance within the PDK's
  repair margins of the limits (sky130: 15% and 10%, as `repair_design`
  keeps), then legalizes, patch-routes and extracts: placement estimates miss
  some local nets (a gcd packed at a strip's edge got wires twice their
  estimate), and a pin just under the limit before the patch is often over it
  after (aes at 10 ns sized only violators, 430 pins to 17, all 17 at
  0.75-0.78 ns at signoff and none in the report it sized from). A driver
  already at its largest size gets a buffer on its violating net instead
  (`drv_buffered`). On aes at 8 ns, estimates after global routing showed no
  slew violation and extraction after detailed routing showed 499 at the slow
  corner. With timing repair only, 494 remained at signoff. Sizing alone
  took three passes to 83, then 3 on one net driven by the only size of
  enable flip-flop. With sizing and buffers (the default), two passes took it
  to 79, then 0: 8 drivers buffered, 6 of them enable flip-flops. The run
  then signed off with 2.4% more cell area, 13 more minutes of post-route
  repair, and slow-corner setup slack of +0.33 ns where it had been +0.16.
  Margins apply only when the evaluated global limit equals the PDK
  default; custom limits are used as they are, including limits in sourced
  SDC files or Tcl conditionals. The captured effective limits are restored
  after reporting, including on failure. It sizes only when some pin is over a
  limit, never to a cell the equivalence check would reject (`drv_unsized`),
  and the drivers it sizes push neighbours aside: their re-routed nets
  can cross the limit, and this OpenROAD build cannot re-route twice in one
  process. So while violations remain, the flow runs `route_repair` again
  from its result in a fresh process (`route_repair_2`, `route_repair_3`; up
  to `drv_passes`, default 3, in all): aes at 10 ns went 443 → 2 → 8 (one
  net) → 0 and signed off clean. No pass follows one that ran with
  `rounds: 0` (repair off, including when a retry chose it) or whose repair
  changed no cell: a repeat would leave the same violations, so the attempt
  count stays one ([#126](https://github.com/shalan/sipath/issues/126)).
  Nor does one follow when it would not fit: each pass sizes up about as
  many drivers as the last, so when the cells, grown again by what the last
  pass added, would take more than `drv_max_util` (0.9) of the core, the
  passes stop. The run then continues from the last pass that legalized,
  and records why as `drv_passes_stopped`, which also appears in the
  verdict's notes. On gcd8 with a 0.15 ns transition limit, pass 1 took the
  cells from 1,667 to 2,300 µm² and pass 2 to 3,084 µm² (81% of the core).
  A third would have needed about 102%, so the run stops there with 437
  violations reported, where it used to fail legalization at 110.7%
  (DPL-0038; [#134](https://github.com/shalan/sipath/issues/134)).
  A later pass removes the first one's fillers
  before it legalizes and fills again after. During a bounded search, every
  branch completes its own passes before comparison; extra pass names retain
  the branch suffix (for example, `route_repair@place.1_2`). A failed extra
  pass drops that branch, while cancellation or budget exhaustion stops the run. An
  incremental patch can lose neighbouring nets:
  the detailed router rips up nets near the patch that have no global-route
  guides and cannot route them back, and this OpenROAD build cannot run the
  global router twice in one process. The attempt then ends with `RetryWith`
  and the scheduler runs one fresh attempt with a full re-route
  (`max_patch_nets: 0`), recorded as its `retry_of`. The same retry follows a
  router failure inside the patch (aes: `DRT-0206 checkConnectivity`). A
  global-router failure inside `repair_timing` itself retries without
  post-route timing repair (`rounds: 0`), recorded in the retry's
  `retry_reason` and outputs ([workarounds](workarounds.md)). A setup
  repair that leaves the worst slack (setup or hold) worse after its
  re-route and extraction than before it, by more than 1 ps, retries the
  same way without setup repair (`setup_repair: false`; hold repair and
  driver sizing still run). Sizing gains on the old routes, and re-routing
  the changed nets can cost more. On aes at 3.6 ns, setup repair sized
  3,280 cells and re-routed 10,669 nets: cell area went up 15% and the worst
  slack went from −2.32 to −2.67 ns. Rerun from the same routed checkpoint
  with the retry, the attempt that repaired setup (2,189 cells, −2.32 to
  −2.35 ns) was retried without it, and signoff ended at −2.32 ns at the slow
  corner (tt +0.29, ff +0.96; were +0.19, +0.90), no slew violation (were
  109; the driver sizing the first run did not have), and 136,157 µm² of
  cells where it had been 157,077. The failed
  attempt cost 12 minutes, and the retry 4.5.
- `fill`: OpenROAD `density_fill` with the PDK's fill rules, up to the
  design's top routing layer (an embedded macro leaves the layers above to its
  parent). An explicit `fill.layers` list for an embedded macro must also
  respect `max_route_layer`. Top-level designs can fill the full stack.
  Fill is streamed to the PDK's fill datatypes. Where the PDK gives
  `signoff.feol_fill_deck` (IHP), it also asks for transistor-layer fill, which
  signoff adds to the GDS (`feol: false` turns it off).
- Each attempt writes timing (per corner), clock skew, power and congestion
  reports.

## Read a run

Open `report.html` in the run directory and start at **Verification**.
Read the execution status, then the check rows and notes. A check’s
attempt ID tells you which log or report to open. For example, a ten-cycle
equivalence pass covers that bound from reset. A negative setup slack
means the design missed timing at that corner.

| Question | Evidence |
|---|---|
| Did the steps finish and what was verified? | Read `flow__execution__status` and `flow__verification__status` in `metrics.json`. [Verdict meanings](signoff.md#the-runs-verdict) |
| Which timing value am I seeing? | `timing__setup__ws` and `timing__hold__ws` summarize the selected chain. Look at the per-corner report for the limiting path and at the step prefix for an earlier estimate. |
| Which result produced the layout? | Start at `head` in `graph.json`. Match that ID to an entry in `attempts` and follow `parent` back through the selected branch. Use its signoff attempt’s `outputs.gds` for the block GDS. |
| Why did one placement win? | In a route search, `decisions` lists the scoring step, candidate attempt IDs, scores and winner. Trace each candidate’s parents back to `place` to find its density. |

### Inspect a selected branch with Python

Run this from the checkout root after the [quick start](../README.md#quick-start).
Change `run` to inspect another run directory. The scheduler helpers
follow the same ancestry as the report, even when the final step exports
views or a resume created more attempts.

```python
import json
from pathlib import Path

from sipath.scheduler import in_chain, run_chain

run = Path("runs/gcd8")
metrics = json.loads((run / "metrics.json").read_text())
graph = json.loads((run / "graph.json").read_text())
chain = run_chain(graph)
print("Execution", metrics["flow__execution__status"])
print("Verification", metrics["flow__verification__status"])
print("Selected steps", [attempt["id"] for attempt in chain])
signoff = in_chain(chain, "signoff")
gds = signoff.get("outputs", {}).get("gds")
print("Signoff GDS", gds or "none on this branch")
```

The [search example](examples.md#17-route-aware-search-an-openframe-wrapper-and-a-reusable-macro)
can end at `views` with `signoff` further back. It selects using extracted
slack. The winner’s final signoff slack can differ. An exploration has
no signoff GDS even when execution completed.

A path identifies an output. Check its verification before using it.
A later design change can make earlier checks stale. If evidence has
moved or changed, run `python3 -m sipath report runs/gcd8` with the correct
directory to refresh the report and metrics. This rechecks the recorded
evidence without rerunning the tools or rewriting `graph.json`.

## Metrics
- Every attempt records its metrics in `graph.json` (timing per corner,
  wirelength, DRC, design-rule violators, heatmap summaries, ...). OpenROAD
  steps also record `power_*_w`, the internal, switching, leakage and total
  power of the typical corner from the step's power report, and
  `power_total_w_<corner>`. They record `mem_peak_mb` too: the process's
  peak resident memory (VmHWM; Linux, so the Docker runs and native Linux).
- After every step `metrics.json` and `metrics.csv` (metric, value) sit
  beside `graph.json`. They hold the selected chain's metrics in METRICS2.1
  names, as ORFS and LibreLane write them: `<stage>__<category>__<metric>`
  per ORFS stage (synth, floorplan, detailedplace, cts, globalroute,
  detailedroute, finish), then the final values without a stage prefix.
  Synthesis estimates keep their prefix.
  For setup and hold, the latest signoff timing check on the selected
  layout supplies the corner values and their minimum. Without one, the
  extraction does. Read-only steps such as `drc` and `views` keep their
  own placement estimates under their stage prefix. A layout change
  invalidates earlier measurements. If a new analysis reports no finite
  slack for a check, the summary omits that value. It also omits total
  negative slack for a failed setup check in runs recorded before signoff
  kept that number.
  Run `python3 -m sipath report runs/gcd8-search` to regenerate reports
  and metrics for an existing search without rerunning implementation.
  Examples: `cts__timing__setup__ws`, `timing__setup__ws__corner:ss_max`,
  `route__wirelength`, `route__drc_errors`, `power__total`,
  `design__max_slew_violation__count`, `design__lvs_error__count`,
  `detailedroute__mem__peak`, `runtime__total` (seconds),
  `heatmap__rudy__hot_share`. The names follow those conventions; they have
  not been checked against either tool's dashboards.

## Heatmaps
- `place`, `cts`, `route_digital` and `extract` collect OpenROAD's heatmaps
  (`gui::dump_heatmap`, headless) after the attempt's checkpoint is saved, in
  the same process (`Ctx.after_save`). RUDY and the routing map start the
  global router, so taking them earlier could change the checkpoint; taken
  after the save they change neither it nor the metrics read before it (gcd8:
  all 242 metric values identical with and without). A failed collection is
  recorded in `after_save_errors` and never fails the attempt.
- Maps (step parameter `heatmaps`, `[]` for none): `placement` (density),
  `rudy`, `routing` (congestion; route_digital and extract), `pin` (density),
  `power`, `irdrop` (extract, after its IR analysis: the core power net on the
  rail layer). Grids: bins sized to give at most 100 per side (10 µm at
  least); RUDY and routing follow the global router's gcells, with the
  routing steps' layer range and capacities set. A map OpenROAD cannot give
  is recorded as unavailable, with its reason.
- Each map is `heatmaps/<map>.csv` in the attempt directory, summarised in
  `outputs["heatmaps"][map]`: unit, peak, p95, the share of hot bins (at least
  90% for placement, 100% for RUDY and routing, else 80% of the map's peak)
  and up to three hotspots (hot bins merged into 4-connected boxes) with the
  instances (without fill, taps and endcaps) or nets inside them. Metrics
  `heatmap_<map>_peak`, `_p95` and `_hot_share`.
- The run report draws the selected attempts' maps (`heatmaps/<map>.svg`)
  with a table of their summaries; MCP's `query_heatmap(run, attempt, map,
  box?, bins?)` returns a map's summary, and its bins when asked (`bins: true`
for all, `box` for those in a box).
- RUDY and the routing map have one bin per gcell: 316,020 on the OpenFrame
  die. A map finer than 100 × 100 is stored, and drawn, coarsened to at most
  100 per side, each bin the largest value it covers. Its summary and hotspots
  still come from the full map (`bins` is the full map's count, `stored_bins`
  the file's). An OpenFrame run's heatmaps went from about 200 MB to 4.8 MB,
  with the same summaries.
- Collection time per step: under 0.1 s on gcd8, 1.6 to 2.4 s on aes, and
  1.8 to 4.7 s on the OpenFrame die, against steps of 7 to 52 s there. On
  `extract`, RUDY reads higher than on `route_digital` when `fill` ran in
  between: metal fill takes routing capacity.

## Retrying placement with detailed-route feedback

Set `feedback_bins: 8` in a `route_digital` variant to collect an 8 × 8
grid over the core at the first detailed route, before antenna fixes. The
default (0) disables collection. Global-only runs produce no evidence.
The attempt writes `route_feedback.json` with micron boxes, via counts by
via name from ordinary DEF nets (excluding supplies), and DRC marker
centers from that same pass. Objects outside the core are ignored. This
snapshot describes that pass only, including any DRCs allowed by the run.

For example, from the repository root, with the normal SKY130 runtime
and two fresh work directories, use the Python API:

```python
from sipath import designfile, route_feedback

design, spec = designfile.load("sipath/examples/gcd8.yaml")
end = next(i for i, item in enumerate(spec) if item["step"] == "route_digital")
spec[end]["variants"] = [{"feedback_bins": 8}]
baseline = designfile.run(design, "runs/base", flow_steps=spec[:end + 1])
try:
    trial = route_feedback.retry(baseline, baseline.head, "runs/retry", limit=2)
    if trial is not None:
        try:
            print(baseline.head.metrics, trial.head.metrics)
        finally:
            trial.close()
finally:
    baseline.close()
```

If detailed routing finished but failed the DRC gate, keep the flow open
with `designfile.prepare` and catch `StepFailed` from `designfile.run_items`.
Pass the failed attempt from `flow.steps["route_digital"].attempts` to
`retry`. It can supply markers only when the DRC rejection, input identity,
replay parameters, feedback and DRC report digests all match. It supplies
no checkpoint. The trial starts before placement with the original limits
and iteration budget and can itself fail the DRC gate. A tool error,
cancellation or missing diagnostic is ineligible.

The helper checks the selected chain, recorded files and core area. It
prioritizes DRC tiles, then tiles with at least two vias and at least
1.5 times the median count across the grid. It adds up to `limit`
(default 6) partial blockages at `density` (default 70 percent), skips
already covered regions and keeps estimated utilization at or below 85
percent. It returns `None` if there is no intervention to try.

The new run forks immediately before placement. It repeats placement,
any intervening reference CTS and analog routing, and detailed routing
with the same parameters plus the selected blockages. See
`provenance.forked_from.route_feedback` in its graph. The baseline stays
intact. Extend both candidates through the same extraction and signoff
steps before choosing a result. A via hotspot alone does not establish
a routing problem.

Continue the trial with more steps on the open run, for example
`trial.step("route_repair", steps.route_repair, parent=trial.head)` after
`from sipath import steps`. A design file can also continue a closed fork
with `--resume` when the borrowed prefix has the same inputs, operations
and single variants. A fork pins only one attempt of a sweep. Specify that
variant explicitly or continue in Python. Include the retry's placement
blockages in the design file to retain the intervention when resuming.
A changed local step and its descendants follow normal resume rules.

Any change to the placement moves the timing of a small design, so compare
the trial with other placement seeds before crediting the feedback. `gcd8`
routes without violations. Over eight starting placements its setup slack
after routing changed by −235 to +227 ps with `limit=2` (+15 ps on average),
and by −261 to +284 ps with two random tiles instead (+27 ps).

### Compare placement retries before continuing

Use `route_feedback.compare` to minimize remaining DRC violations with
a fixed retry budget. Keep the source flow open and pass the selected
route or a completed route rejected by the DRC gate. For example, in the
Python example above, replace the call to `retry` and the handling of
`trial` with this code inside the `try` block.

```python
route = baseline.steps["route_digital"].attempts[-1]
result = route_feedback.compare(baseline, route, "runs/comparison",
                                limit=2, density=70)
print(result["winner"], result["trials"])
```

Use a new directory outside the source run. SiPath prepares the first
report in a hidden sibling directory and publishes both the report and
the run directory together. If startup stops before the run directory
appears, repeat the call at the same path with `resume=True` and the
original options. Keep the hidden `.sipath-start-*` directory until
recovery finishes. An existing run directory with a missing report
still requires investigation.

Each trial repeats the work from placement through detailed routing in
a separate fork. The original router iteration count, DRC and antenna
limits stay in force.
The default budget of three forks covers all distinct proposals. This can
cost one more placement and routing run than the previous default. Pass
`max_trials=2` to retain the earlier budget or `max_trials=1` to try only
the first proposal. The comparison skips duplicates and tries the rest
in this order.

- `fixed` uses the same tile set and density cap as `retry`.
- `focused` caps only the highest-ranked eligible tile.
- `gentle` keeps the full tile set and moves the cap halfway towards
  100%, rounded down.

The comparison closes the forks and updates `comparison.json` atomically
before and after each trial. A budget stop (for the run, a step or the
attempts), a cancellation or Ctrl-C saves the partial report and raises
the exception that stopped it. Check `status` for
`budget`, `cancelled` or `interrupted`. While unfinished, `winner` is
`None` and `best_so_far` considers only the baseline and finished trials.
If a tool session cannot start, OpenROAD exits unexpectedly, or an I/O
or subprocess error stops a trial, the comparison raises `StepFailed`
and records `interrupted` with the diagnostic in the trial's `message`.
Restore the tool or filesystem and resume to retry that trial. A layout
rejection still counts as a finished trial. So does the third time
OpenROAD dies, or reaches `command_timeout`, in the same step after
loading its design: the layout itself may cause that. An outage that
keeps the design from loading never counts.

If OpenROAD cannot write a routing report, DEF, guide or SPEF file,
the comparison preserves the trial for another attempt. Check the path
in `message`, restore write access or free disk space, then resume.
Output failures do not count toward the three lost sessions. A clean
DRC or antenna report can be empty. A DRC report used for feedback
must contain markers when the router reports violations. A SPEF file or
a feedback report that a full disk cut short counts as a failed write.

An input file edited during a trial also stops the comparison. Undo the
edit before resuming. An abrupt exit of the Python process leaves
`status` at `running`.

To continue, allow enough budget for the next step and repeat the call
with the same source route, directory and options.

```python
result = route_feedback.compare(baseline, route, "runs/comparison",
                                limit=2, density=70, resume=True)
```

Resume verifies the source, trial plan, saved graphs and their files.
It skips finished trials, including layout failures, and reuses valid
checkpoints within the interrupted fork. Calling it again after
`status` reaches `completed` returns the verified report without running
tools. Use a fresh directory if you change the plan, have a report from
before resume support, or need to restart a fork under strict
reproducibility.

A clean route needs no trials. A trial must complete detailed routing with all nets
routed, meet the original limits, and strictly reduce the DRC count.
Each completed route needs finite extracted worst setup and hold slack
and setup total negative slack (`tns`, in ns). A more negative TNS means
the sum of setup violations grew, even if the worst endpoint is unchanged.
Against a passing baseline a retry must preserve or improve all three
timing measurements and the antenna count.

The lowest eligible DRC count wins. Ties go to fewer antenna violations,
then to the smaller worst setup or hold violation, then to TNS closer to
zero. An exact tie keeps the earlier trial. With the normal zero-DRC
limit every qualified retry ties on DRC.

`winner` is the winning subdirectory name or `baseline` when the original
passes and no trial improves it. A DRC-rejected source has no final
timing or antenna result to compare. If none of its retries qualifies,
`winner` is `None`. A smaller violation count alone cannot rescue a
rejected route. The decision applies only to `route_digital`. Continue
with extraction and signoff before drawing conclusions about final quality.

A short SKY130 `gcd8` experiment shows why slack matters. All four routes used
`place.density=0.50`, `feedback_bins=8`, one detailed routing iteration,
`max_antenna=0`, and a diagnostic `max_drc=40` throughout. The comparison
used `limit=2`, `density=55` and the default budget of three trials.

| Route | DRC | Extracted setup (ns) | Extracted hold (ns) | Decision |
| --- | ---: | ---: | ---: | --- |
| Baseline | 40 | +4.084 | +0.124 | Original |
| Fixed, 55% | 19 | +3.900 | +0.172 | Lost setup slack |
| Focused, 55% | 56 | — | — | Failed DRC gate |
| Gentle, 77% | 20 | +4.461 | +0.146 | Selected |

The high DRC limit let the router reach extraction for this comparison.
All four layouts still had violations. Keep the normal zero-DRC policy
for implementation. The [UART experiment](benchmarks.md#placement-feedback-on-a-dense-uart)
compares full routes and random controls.

## Adaptive rounds
- A flow item's `adapt: {rounds: N, ...}` turns what a step's selected
  attempt measured into new attempts of the same step. Each round asks the
  step's adapter (`registry.ADAPTERS`) for proposals, runs those not tried
  yet from the same parent (`Flow.extend`), and selects again over all the
  step's attempts. With `adapt` and no `score`, the step ranks by
  `hotspots_then_wns`: global-route overflow, then the summed share of hot
  bins in the placement, RUDY and routing heatmaps, then setup slack.
- In a bounded search, each retained branch runs its own adaptive rounds.
  A step between `decide_at` and `verify_at` adapts only on finalists
  that reach it. The branch keeps its own proposals and selection on resume.
- The rounds stop after N, when nothing is hot, when the adapter proposes
  nothing new, or when no proposal scores better than the selection. Each
  new attempt records `adapted_from` and `adapt_reason`; the step records its
  `rounds` and why they stopped, so a resume replays them and runs nothing
  again. MCP's `adapt_step` runs more rounds on a step an agent ran.
- Resume reuses adaptive rounds only for the same adapter implementation,
  captured settings, argument defaults and options. Opaque state forces
  fresh proposals. Raising the round limit can extend that history. Lowering
  it below the executed rounds, changing the policy or removing `adapt`
  retires the old proposals. Matching baseline attempts can still be reused.
- `place` (the built-in adapter, options `maps` [placement, rudy],
  `max_density` 70, `density_step` 0.05, `min_density` 0.3, `max_blockages`
  6, `max_fill` 0.85) proposes two attempts:
  - **Local:** the same parameters plus partial placement blockages
    (`place` `blockages`: `create_blockage -max_density`) over the hotspot
    boxes not covered yet, highest peak first, skipping any whose blockage
    would leave the cells more than `max_fill` of the unblocked core.
    Blockages already in the attempt count at the density placement gives
    them: their own `max_density`, else 50% (the `blockages` default), not
    the adapter's `max_density`, which applies to its new boxes only
    ([#127](https://github.com/shalan/sipath/issues/127)).
    OpenROAD 26Q4's global placement adds a pin-density allowance to the
    cells' area (about 12% on gcd8) and stops (GPL-0301) when that exceeds
    the free area. They guide global placement only. The step removes
    exactly the blockages it created before legalization (fixed taps inside
    one fail `check_placement`), so the checkpoint carries none.
  - **Global:** a lower `density`, only while it stays above the cells'
    utilization, which global placement cannot spread below.
- Measured on gcd8 at 65% core utilization and density 0.8 (two rounds,
  OpenROAD before 26Q4; on 26Q4 `max_fill` keeps two of the three hotspots,
  and the hot share goes from 35.9% to 34.4%):
  - **Round 1:** blockages over three density hotspots took the hot share of
    the placement map from 20% to 8%, with setup slack 4.614 → 4.572 ns.
  - **Round 2:** no proposal scored better, so the rounds stopped.
  - **Signoff cost:** the spread placement left one net 0.03 ns over the slew
    limit after routing. With `route_repair` `drv_sizing` it signs off, at
    3.81 ns of slow-corner slack against 4.21 ns without the rounds.
  - **No win here:** this design had no routing congestion to relieve (RUDY
    had no hot bins).
- Measured on aes (35% core utilization, the benchmark's settings), which is
  congested: 8.8% of the RUDY bins over 100%, peak 136%. Blockages over the
  six hotspots lowered the RUDY peak to 124.5% but spread the congestion
  (8.8% → 9.0% hot RUDY bins, 2.7% → 3.3% hot placement bins), at −0.08 ns
  of setup slack; no lower density was proposed (0.50 is below the cells'
  53%). The round lost and the rounds stopped; the run then reproduced the
  baseline exactly (all 244 metric values). So far, on both designs,
  blockages move congestion rather than remove it.
- **Judged by the final result** ([strategies](benchmarks.md#strategies-judged-by-the-final-result)):
  on crowded gcd8, two rounds ended with 0.2 ns less slack at the typical
  corner, 0.4 ns at the worst one and 11 slew violations, against the defaults.
  Adaptive rounds therefore stay opt-in (`adapt:`), and are meant to run with
  a bounded search to extraction (`keep: 2`, `decide_at: extract`), where the
  baseline competes on the routed result and wins when the rounds did not
  help.

## Sweeps and ECOs

An ECO checkpoint can be reused only when the effective runner, its
captured arguments, parent and acceptance settings still match. This
applies to both `Flow.eco(fn=...)` and the registered default runner.
Unverifiable runner bindings force a new ECO attempt.
- Score identities include captured settings and argument defaults, including
  for ECOs and bounded-search decisions. A changed policy can rescore an intact sweep from
  recorded metrics. If the winner changes, downstream steps must follow
  the new selection. A score with opaque bindings cannot certify an old
  selection for reuse.
- `variants=[...]`, `parallel=N`, `score="<name>"` (default `auto`: setup slack
  when constrained, else wirelength); rejected attempts stay in `graph.json`.
  `fail_on_violation` makes a timing violation fail the attempt.
- **Forks.** The next step continues from the selected attempt; to carry on
  from another one, fork: `flow.fork(attempt, workdir)` (MCP `fork_run`)
  starts a new run in its own directory from any finished attempt, a rejected
  one included. The new graph holds that attempt and its ancestors, selected
  there and pointing at the original run's checkpoints (read, never written;
  each records `forked_from`), and continues with any step; the original run
  is not touched, and the fork resumes like any run. An attempt in the chain
  whose files differ from what it wrote (an edited SPEF, a truncated GDS) is
  refused, as a resume would run it again. The forked attempt is
  the fork's head (its result) until a step continues from it; a branch a
  bounded search kept can be forked too. Measured on dp8: the
  placement its score rejected, forked and routed, while the original
  `graph.json` stayed byte-identical.
- **Bounded search.** A step's score judges what that step can measure; a
  placement that looks best may route worse. `keep: k` with `decide_at:
  <later step>` carries the step's best k attempts, plus the baseline (the
  variant with no parameters, else the first) when it is not among them,
  through the following steps as branches, each step named
  `<step>@<attempt>` (`route_digital@place.2`) in the same graph; the kept
  attempts get status `kept`. A slack score at signoff uses the worst
  measured STA corner. A read-only check with placement estimates alone
  has no slack score. The original session metrics remain available for
  diagnostics and ECO comparisons with matching parasitics.
  At `decide_at` the branches' attempts are
  compared by that step's score (or `decide_score`), the decision is recorded
  in `graph.json` (`decisions`, with the branches that failed before it), the
  winner becomes the run's head and the run continues from it. Start a new
  `keep` search only after the earlier `verify_at` step, or after `decide_at`
  when there is no verification tail. A branch that
  fails ends there; the others go on. A cancel or a run budget is not a lost
  branch: the run stops, no comparison is recorded, and `--resume` finishes
  the search (a resumed comparison reuses its recorded decision when the
  candidates and the scoring policy are the same; another `decide_score`
  decides again over the same, reused candidates). A branch that failed is
  listed in the decision and noted by the verdict; it does not make the run's
  execution failed (every branch failing does). With a
  selector score (a rule over the attempts, such as `synth_select`), the
  branches are the rule's choice, then its choice among the rest, and so on;
  the baseline is found by its parameters; a selector as the deciding score
  is applied to the branches' attempts the same way (its reason recorded in
  the decision). Branches run one after
  another, each within the budgets; `--plan` shows the steps on branches.
- **Verified search** (`verify_at: signoff`, optional `finalists: n`). A
  score at `decide_at` cannot see a hold, slew, antenna or DRC failure that
  signoff finds later. With `verify_at` (a check step at or after
  `decide_at`: `signoff`, a check, or a named profile of signoff with its own
  `checks`), the branches are ranked at `decide_at` and then run on to
  `verify_at` one at a time, best first; the first whose checks on its layout
  all pass wins. A layout change expires earlier results. A scoped search
  may leave a stale check for a later signoff step that requires it in every
  variant. For example, DRC and LVS can select the winner before a full
  signoff reruns timing. A step-provided check can wait for a repeat of
  its producer with the same effective parameters. Current failures still
  disqualify a candidate. Macro views and final verification always judge
  the checks that actually ran. A required check stays stale until it runs
  again as required.
  A missing evidence file makes that candidate inconclusive. `finalists` caps how many are verified. The decision in
  `graph.json` lists each branch with its rank score and its outcome
  (`passed`, `failed` with what failed, or `unverified`: not reached), and
  `spent` (the attempt seconds and wall time verifying took). A finalist that
  failed is a handled branch; when none passes, the decision is recorded
  incomplete and the run fails with that list. With `verify_at` at
  `decide_at` (both `signoff`), every branch has run its checks before the
  ranking: each is recorded by its own verdict (one that passed after a
  better-ranked one is `passed`, not chosen), their attempt seconds are
  `spent`, and `finalists`, which could not cap anything there, is refused.
  A branch missing its value score is ineligible even if all measured
  branches fail verification. The decision records its missing score and
  any check already run. Selector scores do not need a numeric value.
  A value score that no branch has at `decide_at` (`min_power` where power
  is not measured) fails the search before anything is verified, instead of
  ranking on nothing (the decision is recorded incomplete, with the reason). `--plan` counts the steps
  after `decide_at` once per finalist (the most it can run). On resume the
  passing finalist and those before it are reused, but a failed signoff
  attempt runs again, as any failed attempt does. Objectives for the ranking:
  `min_area` (standard-cell area, `cell_area_um2`, recorded on every
  checkpoint) and `min_power` (`power_total_w`, vectorless, which `cts`,
  `route_digital`, `route_repair` and `extract` report; `fill` and `signoff`
  do not),
  next to the timing scores; the clock period comes from the SDC.
  Measured with `keep: 2` to `extract`: on gcd8 the selected placement
  (density 0.75) also won after extraction (setup slack 4.364 against 4.249
  ns for the baseline); on dp8 the two kept placements (target density 0.55
  and 0.45, both passed to global placement) came out the same, to the HPWL
  and the slack, for a reason not established yet, and the tie went to the
  selected branch.
- ECOs `resize` (`replace_cell`) and `buffer` (`insert_buffer`): refused unless
  the parent is the selected head of its chain; structural equivalence before
  routing; rejected if setup or hold slack drops by more than
  `max_slack_loss` (0.05 ns); only the touched nets are re-routed (a full route
  past `max_patch_nets`). Equivalence reads cell functions from the session's
  Liberty, so drive-strength classes and buffers are derived, not named.

## Frames and hardened macros
- Harnesses (`harness: openframe`, `caravel`, or a plugin's): the harness sets
  the die and every template pin, creates the frame's supply pins (user
  supplies strapped to the core ring), the power grid and routing limits.
  Template pins overhanging the boundary are clipped for routing and restored
  at signoff; the `harness` check compares the routed wrapper with the
  template (die, every pin by name, layer and rectangle); loopback nets stay
  plain wires. `examples/openframe_gcd8.yaml` puts a 4-bit gcd on the
  OpenFrame's east-edge pads.
- Pin channels: with a `core_region`, every used template pin farther than
  `pin_reach` (300 µm) from it gets `pin_channel_rows` (2) rows at its height,
  from the pin across the region, so its first buffer sits next to the pin (a
  frame pin can be millimetres from the rows, and no buffer inside the region
  fixes the slew of the wire to it). Global placement sees the region as the
  core with the channels blocked, so the logic places as without them, and
  the straps keep their place. After repair and legalization, each such pin's
  buffer chain is spaced along the rows; then every signal pin's chain nets
  are repaired with a wire limit (place `pin_max_wire`, 400 µm) and repair
  runs again on the legalized wires. In the OpenFrame example `resetb_l`
  (south edge, 2.35 mm from the east strip) gets one, and no standard cell
  exceeds the slew limit (before: 2.19 ns). `pin_channels: false` disables
  them; embedded macros have no port buffers.
- `integrate` (after signoff): Magic puts the signed-off wrapper GDS,
  unchanged, into the frame's layout (as the frame's own build does) and
  writes the chip GDS; KLayout checks one top cell, the frame's die, the
  wrapper placed once at its origin and identical to the signed-off GDS.
  `seal_ring: true` adds the harness's seal ring (OpenFrame:
  `advSeal_6um_gen`), which ChipFoundry otherwise adds at tape-out. KLayout
  places it centred on the die (OpenFrame: at −6, −6 µm, as ChipFoundry's
  compositor implies); its opening (3,396.8 × 4,996.8 µm) is smaller than the
  die, so it sits on the die's outer band. The chip check requires it once,
  centred, touching none of the frame's shapes on any layer, and reports its
  opening.
- `views`: abstract LEF, a timing Liberty per corner, GDS, LVS subcircuit,
  SPEF per corner, netlists with and without supply pins, and `macro.yaml`.
  Each corner's Liberty is written by `write_timing_model` in its own
  OpenROAD session, with that corner's library and SPEF and no other corner.
  Its header carries the corner's process, voltage and temperature. The
  models must have the same arcs, and no faster corner (ff < tt < ss, voltage
  no lower, interconnect no slower) may be slower than a slower one on any
  delay arc (`check_corner_order`). An arc with any entry at or below zero is
  a difference of two delays, such as a gated clock output's opposite-edge
  arc, and carries no corner order; it is left out of the check and listed
  (`view_model_unordered_arcs`). `corner_order_skip` leaves out further arcs
  by pin pattern. `sipath harden <design> <dir>` runs a design through
  signoff and `views`; a parent lists `{inst: u0, views: <dir>, location: [x,
  y]}` (`examples/gcd8_pair.yaml`). Library cells the macro's GDS carries are
  kept as the library's, so LVS pairs them. `views` takes the GDS and the
  signoff report from the attempt that wrote the GDS (a timing-only check
  after it writes none), and fails when a step between them may have changed
  the layout (fill, an ECO) or when that GDS is not the file signoff judged
  (changed since). The executed function determines whether the layout may
  change, even under an alias such as `{step: ppa, fn: fill}`. External
  `tool=True` steps preserve layout freshness. An external check that passes
  through `ctx.parent.checkpoint` lets the next OpenROAD step reload the same
  database. A custom OpenROAD step is
  treated as a writer unless it declares `layout_read_only = True` on its
  function or records `check_only` in its outputs. The views step records
  each file's content digest and the child's
  verdict (`signoff` in `macro.yaml`): every check on that layout, a later
  result for a check replacing an earlier one, so a DRC-only pass after a
  signoff that failed setup still reads failed (`checked_by` lists the
  attempts), and a later informational rerun of a required check does not
  replace it. The LVS reference (CDL) comes from the report whose LVS
  result stands on that layout, not from the nearest GDS (a DRC-only check
  streams its own); a passing LVS without its reference fails the step. The
  SPEFs the timing views come from must be the files extraction wrote. It
  also runs after a signoff
  that failed (with `fail_on_violation: false`), with a warning and
  `views_signoff_passed: false`; a parent then refuses those views unless
  the macro sets `allow_failed_signoff: true`. Legacy views may omit the
  signoff record. A supplied record must have a Boolean `pass` and valid
  details. The override applies only to a well-formed failed result.
  `harden` makes the views last
  (a flow that goes on after its `views` step has it moved to its end) and
  publishes them only when they are the selected head, the run's
  verdict has no failed or stale required check, their signoff passed
  (every report on the layout, not only the GDS's), and
  every file matches its digest, and the signoff attempt's own files are the
  ones it judged. A resume makes views whose files changed again. An export carries the child's `signoff.json` and, in
  `sipath-export.json`, the signoff attempt, the file list and the digests;
  a parent checks the descriptor and inherited LEF, GDS, CDL and timing
  models against that manifest at import and validation. Explicit parent
  overrides are independent inputs. External and intermediate directories
  without a manifest retain their existing behavior. On publication,
  the complete directory replaces the previous export in one exchange (Linux
  and macOS filesystems that support it), and files of the user's own in it
  are kept.
- Design templates: `sipath new <dir> --template openframe --set inputs=8
  --set outputs=6` writes a project (design file, wrapper with every frame
  port and the loopback ties, a starter core, SDC) that runs as generated.

## Exploration mode

`--explore` (or `run(..., explore=True)`) gives a first cut at PPA to set the
SDC before a full run: the design's own flow without the equivalence check,
detailed routing, post-route repair, fill, extraction, signoff, views or
integration, optimized at the typical corner only. Timing and power come from
global-routing parasitics (placement estimates when the flow stops before
routing). `ppa.json` / `ppa.md` and the run report give cell area,
utilization, WNS/TNS/WHS, total power, wirelength, and per clock the
estimated period and frequency for each active analysis corner.

For a path spanning `N` cycles the estimated period is
`period − setup_slack / N`. OpenSTA supplies the active edges, waveform
and setup multicycle exception. A rising-to-falling path with 50% duty
uses 0.5 cycles, or 1.5 with a two-cycle setup exception. At a 10 ns
period, −1 ns of slack on a half-cycle path implies 12 ns. The longest
estimate wins. `limiting_cycles` and `limiting_slack_ns` identify its
inputs. Raw setup slack can belong to another path.

One physical clock includes I/O paths, including virtual I/O clocks with
the same period. Unexplained design WNS or an unsupported timing window,
such as a latch or `set_max_delay` path, suppresses the estimate. With
several physical clocks, each clock covers the paths launched by its own
edge-triggered registers and checked by the same clock, clock-gating enables
and resets included. Check I/O, latches and crossings separately.
`register_slack_ns` gives the register paths alone in both cases.

This estimate assumes fixed delays and proportional clock waveforms. It
uses the worst path to each endpoint per query, separating rising and
falling register launches. Different exceptions sharing an endpoint and
launch polarity can hide a limiting path. Recheck the proposed period
in STA. Design-wide setup and hold still determine the timing verdict.

The suggested period adds the `ppa` margin (5% by default) to the longest
estimated period for that clock. Missing evidence leaves the affected cells
empty and suppresses the suggestion. Generated clocks receive no independent
SDC suggestion. The top-level clock fields use the typical corner and
`ppa_fmax_mhz` is populated only for a single real clock. See
`timing.clocks[].by_corner` for the matrix and `limiting_corner` for the
slowest complete view of each clock.

For route-aware placement searches that compare extracted setup slack,
`--explore` keeps the branches and compares their **global-routing setup
estimates**. The plan names the new decision step. Exploration skips
finalist verification and reports that omission. A macro-only flow such
as `sram8` stops at macro placement without a standard-cell PPA estimate.

## Inspecting search convergence

Reports include a **Search artifact convergence** table and `convergence.json`.
For each completed bounded-search decision, SiPath traces the successful
candidate branches and compares distinct attempts at the same logical stage.
Shared ancestry is excluded. Matching checkpoint bytes and matching DEF bytes
are reported separately, with SHA-256 prefixes and additional attempt seconds
relative to the first listed attempt. Missing artifacts remain unknown.

A match at placement does not imply a match after routing. Equal metrics do
not imply equal artifacts, and equal artifact bytes alone do not establish
identical timing context or downstream configuration. These diagnostics never
change selection or reuse checkpoints across branches. Additional attempt
seconds are observed work, not predicted wall-time savings; checkpoint and DEF
rows overlap and must not be added together. Use the first matching stage to
investigate unproductive variants before expanding a sweep.
