# Signoff

Part of the [SiPath documentation](README.md). See the [independent SKY130 profile](independent-signoff.md) for a runnable comparison of DRC, LVS and stream-out engines.

For a design inside a frame, wrapper signoff and assembly alone leave
[final-chip verification](chip-signoff.md) omitted. Run `chip_signoff`
after `integrate` with independent evidence for the complete assembly.

The `signoff` step (`sipath/signoff.py`) checks the final database. Each
check can also run as a step of its own. The deck names and nine timing
corners below describe SKY130A. [IHP SG13G2](pdks-and-runtimes.md#pdks)
uses its own full-device LVS deck and three timing corners.

- **GDS.** The routed DEF streamed with every cell's layout, supply nets
  labelled. A cell no GDS defines (a LEF-only macro) makes DRC/LVS impossible
  and fails them. Each macro's GDS keeps its own cells: names that clash with
  a library or another macro are renamed, not merged; library GDS load
  first-definition-wins. When the chain's `fill` step asked for it, the PDK's
  `feol_fill_deck` fills the transistor layers on this GDS, around hardened
  macros and pads. The fill is added to every GDS the checks read, and `xor`
  leaves those layers out, since Magic streams the DEF, which has no such
  fill. The summary's `feol_fill` gives the shapes per layer.
- **KLayout reports.** Each DRC group and density report must identify
  the expected top cell and have a single `items` collection inside
  `report-database`. An empty collection means zero markers. Missing or
  malformed results stop signoff before any group totals are combined.
- **DRC.** open_pdks `sky130A_mr.drc`, its rule groups in parallel processes
  (`drc_split`; aes 209 s to 156 s); every marker counts, also by owner (`top`
  or the macro or library whose cell it is in).
- **Density.** Metal density with the PDK's deck: gating for top-level
  layouts, reported for embedded macros. A top-level layout fails the
  check when its PDK gives no `density_deck` (the message names it) or the
  deck logs no layer's density. Without a deck, an embedded macro skips it. A
  layout without area (empty, or no die boundary) is an error at any level.
  For each layer the deck logs,
  `density.layers` in `signoff.json` gives the density over the whole die,
  the limits, and the area below the minimum (`missing_um2`) or above the
  maximum (`excess_um2`). The run report lists each layer's headroom, also
  for a failed signoff, for example `8.9 um2 (0.07 points) short`. IHP's deck
  logs the areas and limits. SKY130's deck logs neither, so its limits come
  from the PDK description (`signoff.density_limits`) and its headroom is in
  points only. A limit that neither gives is left out. Rules on smaller
  windows of the die, such as IHP's `AFil.g2` and `AFil.g3`, can still fail
  the check, but have no headroom here.
- **Rule decks.** A resume fingerprints each rule deck (DRC, LVS, density) and what it pulls in:
  `# %include` (relative to the including file, transitively),
  `require_relative`, and `load` of an absolute path. A deck with a computed
  include, a load-path or working-directory dependent `require`/`load`, or
  code that reads files (any `File` method but path arithmetic such as
  `join` and `dirname`, `IO`, `Dir`, `YAML`, `open`, the DSL's `source`,
  `layout` or `schematic` given a literal path or a variable, e.g.
  `layout(golden_path)`, rather than SiPath's own `$input`) or the
  environment cannot be
  fingerprinted from its text: a resume reruns the checks (and what
  continued from them) and records why; the layout they checked is reused.
  A deck that reads data files names them, one per line, relative to
  itself: `# sipath-input: mode.txt`. They are fingerprinted with the inputs
  (and mounted for a container), and the deck's file reads count as covered;
  reading the environment, running commands or evaluating strings still
  cannot be.
- **LVS.** `sipath/pdks/sky130/sky130_stdcell.lvs` (derived from ORFS's deck)
  against a reference netlist from `write_cdl` after the supply connections
  are re-applied: only the subcircuits the design uses, tie cells as the poly
  shorts their layout is, supplies as ports. Black boxes (macros with
  `lvs: blackbox` or `abstract: true`, and the PDK's `signoff.lvs_blackbox`
  masters: Sky130's IO cells) are compared as their pins only and listed in
  `lvs.blackboxed`. A macro with neither a `cdl` nor `lvs: blackbox` fails LVS.
- **Antennas** (`check_antennas`).
- **Timing**, in a fresh OpenROAD process from only the final netlist,
  Liberty, SDC and per-corner SPEF: setup and hold on all nine corners,
  slew/cap/fanout on standard cells, parasitic annotation (a loaded net
  without parasitics fails), unconstrained endpoints.
  - **Constraints.** The design's `sdc` by default; `signoff_sdc` gives
    signoff its own (fingerprinted with the inputs; its port clocks must match
    `sdc`'s). Independent STA evaluates the two SDC files in separate processes
    and compares their actual clock source ports; `source`, variables and Tcl
    control flow are supported. Virtual clocks and internal clock pins do not
    enter this port comparison. A mismatch fails timing signoff (not the static
    input-file check). `timing.sdc.clock_ports` records both sets, and
    `sta/implementation/applied.sdc` keeps the implementation probe's constraints.
    The constraints as applied, PDK rules then the SDC, are written
    to `sta/applied.sdc`, and `timing.sdc` records the file, its role, its
    digest, the applied copy and the clocks as evaluated (`clocks`: name, period
    in ns, source pins and ports; none for a virtual clock). A resume hashes both SDC files and the
    files they `source` or `read_sdc`, transitively: literal absolute paths,
    or paths built from variables set to literals (`set dir /x`, `source $dir/clock.sdc`).
    Variables, `expr`, loops, conditions, design queries and
    `delete_from_list` on them need nothing more. A script that reads the environment (`$::env`), files or
    processes (`open`, `glob`, `exec`, `file`), evaluates built strings
    (`eval`, `subst`) or sources a relative or computed path cannot be
    fingerprinted from its text: a resume reruns every attempt, says so once
    at its start with the first such statement (`line N: ...`), and records
    why in the graph. `library_slew: true` judges slew by the
    Liberty limits: the PDK's `max_transition` is not applied and any
    `set_max_transition` left in the SDC fails the check. Capacitance and
    fanout limits stay.
  - **Constraint coverage.** What the signoff SDC constrains is compared with
    the synthesized netlist's record in `sta/signoff_coverage.rpt`. A design's
    `constraint_coverage` can make a gap or a change fatal
    ([constraint coverage](constraint-coverage.md)).
  - **Electrical scope.** `drv_scope: core` (default) counts standard-cell
    pins, the pins the PDK limits are written for; IO-ring cells, hard macros
    and top-level ports are reported apart (`drv_excluded`, by master type and
    the first 50 pins). `drv_scope: all` counts every violator, macro and port
    pins against their Liberty and SDC limits. On dp8, the two analog ports
    at exactly the 0.75 ns PDK limit pass in core scope and fail in all.
  - **Timing loops.** `check_setup -loops` lists every combinational loop
    and the pin where OpenSTA cuts it (`timing_loops`; every step's timing
    report also warns). Paths through a cut are not timed, so with the
    default `timing_loops: fail` setup, hold and DRV fail as `unreliable`,
    naming the cut points; `timing_loops: accept` declares the loops intended
    (a ring oscillator) and the verdict notes them.
  - **Timing-loop cuts.** `timing_loop_cuts` names instance pins
    (`u_ring_mux/A0`, no patterns) where the design's loops are opened for
    timing analysis. A temporary instance of the same receiver presents the
    same library pin on the original net while the real feedback pin is
    disconnected. The temporary instance has timing disabled. This preserves
    the receiver's corner-specific capacitance and the SDC's wire loads.
    SiPath applies the cut for every timing report, the repairs before routing
    (`repair_design` and `repair_timing` after placement and after the clock
    tree), the routed design-rule sizing and its violator reports, and the
    whole signoff analysis (`loop_cuts` in the timing section). Liberty
    characterization applies the same cuts in each corner before reading
    the extracted SPEF. Implementation restores the pins and removes the
    temporary instances before saving its database. The clock tree, the
    loop list CTS works from (`lift_clock_gates`) and the repairs that run
    while global routing (a lifted pin would get no route) see the design
    connected. A `dont_touch` instance or net is released for the two pin
    edits alone. Reading a SPEF with a pin lifted warns once per corner that
    the pin is not on its net (STA-1651); the pin's wire capacitance stays on
    the net. On clkmix, `[u_ring_mux/A0]` leaves `check_setup -loops` empty
    in every step and signoff passes with the default `timing_loops: fail`;
    the ring domain's slews, arrivals and slacks are the same as with
    OpenSTA's own cut there (at the mux output), which now no step depends on.
  The timing reader already converts nonfinite STA values to missing results,
  which fail the required setup/hold checks. The judgment function also rejects
  nonfinite values defensively in reports supplied outside that reader.
  For offline judgment, an explicit expected-corner list takes precedence;
  otherwise the report's `expected_corners` is authoritative and preserves
  the PDK's order. Older reports without that list use their recorded corners.
- **Opt-in:** `magic_drc` (Magic `drc(full)`), `xor` (Magic's stream-out of the
  routed DEF against KLayout's; fill not compared), `lvs_full`: full-device
  LVS with the PDK's own deck (open_pdks `sky130.lvs`: high-voltage MOS, MIM
  caps, resistors, diodes), also as `sipath lvs <gds> <top> <schematic...> --pdk <name>`
  for a macro. Schematics are prepared for the deck (device aliases, the
  device prefix on CDL models, cell SPICE for black boxes, parallel MOS merged
  as the deck merges the layout's). KLayout's deep mode can leave some of a
  cell's devices in the circuit above it (ten of the 32 in the hs library's
  `dfrtp_1`), and the cell then fails on its own. After such a mismatch the
  deck runs once more with these cells expanded into their parent circuits,
  so every device and net is still compared; the result lists them as
  `expanded_cells`. The driver reports missing or empty
  reachable subcircuits before comparison. Supply authentic missing views
  with `--lib`. See [full-device qualification](device-lvs.md) for the
  remaining DP8 tie and diode discrepancies and the ADC dependency.
  `lvs_netgen`: a second LVS engine, the open sky130 path that LibreLane and
  ChipFoundry's precheck use. Magic reads the GDS and extracts its devices and
  connections (`ext2spice lvs`, no parasitics) in the Magic image; Netgen
  compares that netlist with the powered netlist signoff writes
  (`write_verilog -include_pwr_gnd`) over the PDK's full cell SPICE, with the
  PDK's Netgen setup (`signoff.netgen_setup`), in the image that carries
  Netgen (`precheck_image`; the SiPath tools image has both). A match with
  device property errors is not a match. It pairs cells KLayout's
  standard-cell deck cannot (`a21oi_2` and the other cells in
  `sipath/pdks/sky130/lvs_exclude_*.cells`): on LibreLane's gcd8 layout the
  KLayout deck failed on `a21oi_2` and Netgen matched uniquely, and Netgen
  reported a mismatch when one input of one cell was rewired in the netlist.

  For hierarchical Netgen LVS, set `verilog_pwr` on each hard macro or in
  its `macro.yaml`. Netgen reads each distinct powered child netlist once
  before the powered parent so vector ports retain their declared ordering.
  Paths in the design are relative to the design file. Inherited paths are
  relative to the views directory. KLayout LVS uses the macro's `cdl`.
  If a Magic SPICE file repeats a PDK cell as an empty subcircuit, siPath
  uses the PDK devices after checking that the pin order agrees.

  The SKY130 standard-cell deck supports `lvs: flatten` on macros with
  GDS and CDL. KLayout expands each requested master into its parent in
  both the extracted and reference circuits. The internal devices and
  connections remain in the comparison. This can speed up highly regular
  arrays. The check fails if either circuit is absent or the deck does
  not confirm every requested master. Signoff records these masters in
  `lvs.flattened`. Netgen keeps the hierarchy.
  [DFFRAM example](../plugins/dffram/README.md#sky130a-1rw1r-parents)

Extracted timing requires a readable SPEF mapping for every signoff corner. Corners may
share a file. Before launching STA, SiPath verifies each distinct SPEF against the
extraction attempt. A changed or unrecorded file requires fresh extraction.
The timing record lists `spef_corners` and `spef_digests` and gives each corner's
annotation counts or pin lists and report path in `annotation_by_corner`. The top-level
unannotated pin lists combine the corners.

`signoff.json` holds every result; a failed required check fails the attempt.
Measured (gcd8, dp8 and dp8_hs are signed off by the nightly live tests; mcu8's
figures are from 2026-10-19):
- gcd8, dp8 and dp8_hs: DRC 0, density clean, LVS match, antennas 0, timing
  met on nine corners.
- mcu8 (ChipFoundry macros signed off as abstracts, their GDS merged into the
  written GDS): DRC 0, LVS match (macros and IO cells as black boxes),
  antennas 0, setup +8.83 ns and hold +0.099 ns over nine corners, design
  rules clean, with all four analog nets shielded. On the full layouts the
  deck finds 95 markers inside the vendor cells (ADC: 86 `capm.2b_a`, 6
  `hvtp.2`, 2 `nsdm.1`; DAC: 1 `nwell.6`), for ChipFoundry to address.

Found by signoff and fixed (DRC alone sees none of the LVS ones):
- A VDD–VSS short: a strap's landing patch crossed a VSS stripe. Landings now
  avoid other nets on every layer they cross, and every step that adds straps
  fails if special shapes of two nets touch (`special_shorts`).
- Floating ESD clamps: the plain `*_hvc` power pads leave their clamp
  terminals to be routed; mcu8 uses the `*_clamped` pads, as Caravel does.
- 158 untapped row pieces beside the SRAM with floating n-wells: such pieces
  are cut and a row without a tap fails `physical`.
- Strap vias next to the router's own (merged, illegal cuts), off-grid pin
  edges copied from vendor LEFs and a notch to a fill shape: mcu8's top-level
  DRC went from 12 markers to 0.
- OpenRCX re-orders each net's wire and drops the router's minimum-area
  patches; every extraction restores the routing from a DEF written just
  before (geometry checked). OpenROAD 26Q4-5233 leaves the wires alone, so
  the router's patches right after a via stay in the DEF. Magic 8.3.685 reads
  such a patch on the layer before the via and drops the via, which fails the
  Magic XOR (gcd8: four layers); the restore rewrites those nets too. A post-route minimum-area repair stays as a
  safety net and normally finds nothing.
- Cells added after the power grid (CTS buffers, fillers, ties, diodes) had
  unconnected supply pins; global connections are re-applied after every step
  that adds cells.

## The run's verdict

A finished run is not a verified one, so every run states both
(`sipath/verdict.py`). It reads the selected chain from the first step to the
last, with every check any attempt in it ran: synthesis' equivalence check,
`signoff` and the check steps (each check's own result, a later attempt
overriding an earlier one; on the same layout, a later attempt that runs a
check as informational does not replace a required result, and says so in
the notes), and cf-precheck's checks. Signoff and the check steps record
`check_only`, so a check step under another name (`- {step: timing_audit,
fn: timing}`) is not taken for a step that changed the layout. It writes the result to
`graph.json` (`verification`), at the top of the run report, into
`metrics.json` (`flow__verification__status`, `flow__execution__status` and
counts), into MCP's `run_step` result, and as the CLI's last line.
`sipath report` judges the files again and
[shows both verdicts](troubleshooting.md#after-execution) when they differ.

- **Execution:** `completed`, `failed` (the latest step's attempts failed or
  were interrupted), `cancelled`, `budget` (a run budget stopped it; `--resume`
  continues). A step whose attempts all ran and were
  rejected (an ECO that lost slack) is a note, not a failure, and the verdict
  covers the chain up to the latest step that selected an attempt.
- **Verification:** `passed` (every check that ran passed and the standard
  ones all ran: equivalence for an RTL design, and every check signoff
  requires by default). A passing equivalence check can cover a finite
  cycle or sample bound. Read its method and detail before claiming a proof.
  Other outcomes include `failed` (a required check failed, also when
  `fail_on_violation: false` let the step pass), `inconclusive` (nothing
  failed, something could not be decided: an equivalence timeout),
  `omitted` (nothing failed or undecided, but standard checks did not run: no
  signoff, a subset of checks, equivalence off or skipped) or `completed` (no
  check ran at all).
- **The result is the run's head** (`head` in `graph.json`): the latest
  selection on the main chain, a bounded search's winner, an accepted ECO.
  The verdict, the report, `metrics.json`, the CLI and the benchmark export all
  read the result through that head's ancestry, never through another
  branch's selection; so do `sipath render`/`draw` without an attempt (an
  attempt or a branch's step named explicitly shows that one) and the
  regression limits.
- **A check holds for the design it saw.** A check followed on the chain by a
  step that changes the design (an ECO, a re-route, fill) is `stale`, not
  passed, with what changed it; the run's verification is then `omitted` until
  the check runs again. A required check must run again as required: an
  informational rerun is listed beside it as `<step>:<check>` and leaves it
  stale. The RTL-to-netlist equivalence of synthesis is kept:
  later netlist changes check their own (ECOs and post-route repair).
- **What limits the checks that ran**, listed as notes: black boxes LVS
  checked at their pins only, abstract macros whose insides DRC did not see,
  unconstrained endpoints and pad ports, density judged in the parent for an
  embedded macro, equivalence checked at the macros' boundary only, a timeout accepted as a pass (`equiv_on_timeout: pass`), a
  failure that did not fail its step, a check that failed but was not
  required.

The aes benchmark run of 2026-10-21, for example, read `execution completed;
verification FAILED; failed: setup, drv; inconclusive: equivalence`, with the
note that its signoff ran with `fail_on_violation: false` (aes's equivalence
has been proven since [#135](https://github.com/shalan/sipath/issues/135)).

A completed attempt that recorded signoff needs its readable `signoff.json` to verify.
If the report is lost or damaged, the verdict is inconclusive. Resume reruns the check
and its descendants and keeps the previous attempts in the graph.

Each plugin receives a private copy of the accumulated results. SiPath
snapshots its return value immediately, including nested data. On replay,
the recorded `pass` of each plugin must agree with the failure list.
Legacy reports containing only the plugin name remain readable.

Plugin checks return a Boolean `pass`. By default a check applies to the
design. If a required measurement is unavailable, return `pass: false`
with a reason. A required check cannot both pass and skip a measurement.

An installed plugin can explicitly declare that its check does not apply
to this design. For example, FABulous returns the following for a design
without a fabric.

```python
{"pass": True, "applicable": False, "skipped": "standalone design"}
```

`applicable` must be a Boolean. When false, the plugin must return a
successful callback and a nonempty skip reason. The report keeps the
configured policy. The verdict records the check as skipped and excludes
it from the required measurements for this design. This cannot clear an
earlier required failure or satisfy a stale check. SiPath validates the
same fields on execution and replay. Advisory plugins may report skips
without declaring applicability. Built-in checks keep their own rules.

## Tapeout precheck

The `precheck` step runs ChipFoundry's own tapeout precheck,
[cf-precheck](https://github.com/chipfoundry/cf-precheck), on a signed-off
harness design (OpenFrame today). SiPath does not re-implement it: it runs the
tool itself, pinned, and reads its results.

- **Pinned:** cf-precheck 1.3.7, in the SiPath tools image by default (on a
  platform without a qualified image, in the separate precheck image,
  `docker/precheck`: KLayout, Magic, Netgen 1.5.325, CVC 1.1.7, GNU awk), locked by digest in
  `sipath/toolchain.json` and verified by `toolchain --check`; the golden files
  it compares against (the frame's top netlist, the empty wrapper GDS, the
  Makefile) are fetched at the frame's pinned commit
  (`sipath/harnesses/sources/openframe/golden`, checksums in `SHA256SUMS`).
  cf-precheck makes no network calls; it is updated deliberately, never before
  a run.
- **Project:** the step exports the run in cf-precheck's layout:
  `gds/<wrapper>.gds` (the signed-off GDS), `verilog/gl/<wrapper>.v` (the netlist
  with supply pins that signoff writes) and `lvs/<wrapper>/lvs_config.json`
  (cf-precheck's own configuration for the flat wrapper).
- **Results:** `outputs["precheck"]` lists every check as pass, fail or skip
  with its details, from cf-precheck's `.cf/project.json`; a missing result,
  or the tool's verdict disagreeing with its checks, is a failure. A failed
  check fails the step unless `fail_on_violation: false`; `skip` and
  `magic_drc` pass through to the tool.

The result must identify a supported suite version, supply a Boolean
`passed` field and report a known status for every mandatory check in that
version. Only explicit skips and disabled optional Magic DRC may be absent.
The check inventory must be reviewed when cf-precheck is upgraded.

A skipped precheck keeps the last measured result and its producer.
Clearing a failure requires a passing rerun. With no earlier measurement,
a check listed in `skip` can skip without making verification incomplete.
The same applies to optional Magic DRC unless `magic_drc: true` was set.
An unexpected skip remains an omission until the check runs. The precheck result records
the effective `skip` and `magic_drc` settings in `options`, including
defaults inherited from the design or PDK.

A nonzero process exit with a passing report, a timeout or an abnormal
termination fails execution even when `fail_on_violation` is false. Only
an ordinary violation exit accompanied by a consistent failing check can
be handled by that option. The attempt retains the tool diagnostics.

On the OpenFrame example (gcd on the east-edge pads, signed off without
KLayout LVS under Rosetta) all 12 checks pass: top cell, XOR against the
golden wrapper, KLayout FEOL, BEOL, off-grid, density, pin labels and zero
area, spikes, illegal cell names, LVS (Magic extraction and Netgen) and OEB
(CVC: 0 errors; 29 warnings for the unused GPIOs, which default to analog
mode). Magic DRC is optional and was not run.

Found by running it: SiPath's signoff squared a zero-extension point the
router writes right after a via (`( * * 0 )`, no metal) as if it were a corner,
which drew a zero-length met1 path; cf-precheck's zero-area and spike checks
flagged it and SiPath's own DRC did not. Repeated points are now left alone.


## Stage views and comparison policies

Select optimization views before a step loads the checkpoint. A list replaces the
PDK optimization subset for that attempt. It does not trim the extraction or
independent signoff views. For example, in a design file use

```yaml
step_defaults:
  place: {analysis_corners: [tt_nom]}
  cts: {analysis_corners: [tt_nom, ss_max, ff_min]}
  signoff:
    timing_policy: {setup: ["tt_*"], hold: ["*"], slew: [], cap: []}
```

In `--explore` mode SiPath checks selector names for errors and uses only
the typical corner for optimization. The plan and run flag this override
when a retained stage selects `analysis_corners`, including through defaults.
A normal run keeps the requested stage views. A null `step_defaults` entry
(for example, a step with all its settings commented out) contributes no
overrides and keeps lower-priority defaults.

The optional policy adds per-view electrical reports and a `policy_comparison`
to the timing result. For multiple views the flow selects the scene or corner
syntax supported by the OpenROAD build. Keys are setup, hold, slew, cap and fanout. Globs match
SiPath corner names. Omitted checks use all corners. An empty list reports
all violations as warnings in this comparison. Unknown patterns fail.
The native signoff verdict remains strict. Missing evidence prevents a clean
comparison. Keep raw counts by corner since a pin can occur more than once.

Variants competing within a step must use the same ordered optimization views.
Both planning and execution validate explicit corner lists and policies against
the PDK, including defaults for stages outside the active flow. Include the
PDK typical view for CTS whenever possible. If an explicit subset omits that
view, the first selected view supplies the library used for CTS dummy loads.
The PDK-wide default still requires the configured typical corner.

The CLI and both run reports identify the advisory comparison, its scope and
counts. A comparison failure alone cannot change native pass or fail criteria.
Missing evidence still fails the affected required checks.
