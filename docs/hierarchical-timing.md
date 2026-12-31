# Qualifying hierarchical timing views

Use the optional OpenSTA check to answer two questions. Which view did each master use at each corner? Did every required parent driver remain fully annotated after each instance read? The check runs in a new STA process per corner. Existing SiPath runs keep their normal Liberty-based timing.

## Run the example

Install OpenSTA (`sta` on PATH) and use the SKY130A HD Liberty directory from the SiPath PDK. Use a new output directory for each run.

```sh
python3 -m bench.qualify_hier_sta "$PDK_ROOT/sky130A/libs.ref/sky130_fd_sc_hd/lib" runs/hier
python3 -m sipath.hier_sta runs/hier/profile.json runs/repeat
```

The fixture has two instances of the same module in series. It uses two distinct SPEFs and two PVT corners. It compares the input-to-output path through both instances with the netlist plus SPEF view and with a scalar Liberty model. The scalar model exercises binding only. Its delays are synthetic.

| Case | Expected observation |
|---|---|
| Netlist plus SPEF | Parent net `p` remains fully annotated. The two reads add `u0/m` and `u1/m` in order. |
| Liberty | The two cells have timing arcs at their external pins. Only `p` is monitored. |
| Indexed paths | `indexed.json` selects `a[3]` through `u[3]/b[3]/X` to `y[3]`. Both corners retain `count[3]` and add the two child nets `u[3]/m[3]` and `u[4]/m[3]`. |
| Wrong bit or port | Binding `d[3]/X` to `count[4]` fails. A missing port (`a[7]`) and an entire bus (`a`) fail the boundary path check. |
| Missing through pin | `bad-through.json` requests `u[3]/b[7]/X` at both corners. Each log must identify that pin in the lookup error. A generic missing-path error fails the regression. |
| Missing child extraction | The affected slow corner fails. The fast corner still runs. |
| Lost parent annotation | After two intact child reads, deliberately replace the parent annotation with an incomplete connection to a hierarchical port. Both child nets remain covered. The partial parent net fails even when both slacks are positive. |

The injected loss tests the detector. The intact reads did not exhibit spontaneous annotation loss with OpenSTA 3.1.0.

## Bind to a SiPath run

For a real design, supply `--graph runs/design/graph.json` after a selected signoff. The checker verifies the recorded netlist and signoff report, the source SDC, corner identities and exact SPEF paths and digests. A later graph head, edited netlist or changed extraction is rejected. Without a graph this is a standalone experiment.

Use the generated `profile.json` as a starting point. Input paths resolve relative to that file. Supply trusted design files, especially the SDC, which the timing engine executes as Tcl.

* `top`, `netlist`, `sdc` and `drivers` identify the parent design. Drivers map literal leaf output pins to net names. Include explicit clock propagation in the SDC when needed.
* `instances` maps each instance to its master, lower-left location in micrometres, orientation and supply mapping. These are the declared physical identities. OpenSTA checks instance names and masters. Placement and power connectivity require separate physical verification.
* Each entry of `corners` supplies `libraries`, the parent `spef`, a `views` map and a `path`. The path gives the input port `from`, the ordered list of pins `through` and the output port `to`. Use leaf pins when expanding a child.
* Each master has exactly one view per corner. Use either `{"liberty":"macro.lib"}` or `{"netlist":"block.v","spef":"block.spef","drivers":{"b0/X":"m"}}`. The latter reads the netlist once and applies SPEF to every matching instance. There is no implicit fallback. Duplicate keys, missing views, undeclared instances of the selected master and overlapping Liberty models are errors.
* Use literal names for instances, pins, nets and ports. Write each bit with a nonnegative decimal index, for example `"drivers": {"d[3]/X": "count[3]"}`. Use the same spelling in `path` and in child views. Omit backslashes even when the OpenSTA annotation report escapes brackets. Each pin or port must resolve to exactly one object with that name. Bus ranges, wildcards and expressions are unsupported. Top and master names remain unindexed.
* Use plain SPEF with declared design, positive C (pF/fF), R (ohm/kohm) and T (ns/ps) units, and STA reports in nanoseconds. The checker requires a clean engine log, both setup and hold paths, and complete driver lists. Unsupported report formats fail closed.

Inspect `hierarchy.json`, the generated Tcl and the per-corner logs. Each corner records the file fingerprints, selected views, units, driver-to-net bindings, before and after sets, lost coverage, path endpoints and min/max slacks. Return code 0 means all declared checks passed, 1 means at least one failed and 2 indicates invalid invocation or preflight. The report counts unmonitored drivers. Its scope is the declared subset. Whole-design annotation, I/O completeness and release timing require the separate signoff checks.

## Audit the assembled OpenFrame GCD8 timing inputs

This diagnostic targets the pinned four-bit OpenFrame GCD8 example and
requires a native OpenSTA executable (`--sta` selects it). Use the GCD8
recipe with the following final step and leave that integration selected.
Run from a source checkout.

```yaml
- step: integrate
  variants: [{seal_ring: true, assembly_views: true, drc: true}]
```

```sh
python3 -m bench.openframe_timing runs/sealed/integrate/0/chip_assembly.json runs/timing-probe
```

The command checks the run graph, wrapper revision, seal and nine SKY130A
corners. It inventories the I/O Liberty **cell declarations**. A matching
filename can still describe a different master. None declares the frame's
`sky130_ef_io__gpiov2_pad`. The PDK's Verilog defines that pad as a module
holding only `sky130_fd_io__top_gpiov2`, with every pin on the pin of the same
name, and so does its layout, with extra metal. That inner pad has Liberty
models. The probe checks the module, writes it to `pad.v` and times through it.
It links the reference frame and powered wrapper at TT and checks the external
ports in OpenSTA. `paths_through_pads` counts the reported paths with a pad in them.
The generated `probe.sdc` projects the example's 20 ns period, 0.2 ns
uncertainty and 2 ns I/O delays onto GPIO 0 (clock), GPIOs 1–9 and resetb
(inputs), and GPIOs 10–14 (outputs). It is a diagnostic budget. It has no
board loads or extracted frame delays. Check `probe.log` for black boxes
and missing input or output paths. The TT probe never supplies chip slack.

**Without a chip profile the expected exit is 3, inconclusive.** Inspect
`timing-audit.json`, `io-cells.json`, `profile.example.json` and
`timing-deck.example.json`. The two templates show the missing inputs
for a trusted exporter. No placeholder is evidence.

### Check an independent timing bundle

Copy the templates to the bundle as `profile.json` and `timing-deck.json`.
Use the [release profile and report contract](chip-signoff.md) for the
timing subset. Resolve all paths relative to the profile. Provide the
integrated database, its independent export, powered chip netlist, actual
chip SDC, extraction deck and top SPEF at all nine corners. The timing deck
pins the assembly, exact port lists and per-corner standard-cell hashes.
Set each `io_liberty` and `io_sha256` to a single-cell GPIO model and
its SHA-256, normally of `sky130_fd_io__top_gpiov2`, linked through the PDK's
module as in `pad.v`. This probe supports multiline Liberty delay tables for both
edges of PAD to IN, OUT to PAD and OE_N to PAD. Select a characterized
model for the operating conditions. With a 3.3 V I/O supply the PDK has one at
TT (1.80 V, 3.30 V) and at SS 100 °C (1.60 V, 3.00 V). At FF −40 °C and 1.95 V
its fast I/O model is for 5.50 V only, so that corner needs a decision. Renaming
a cell cannot establish electrical equivalence.

Have the STA adapter bind the completed decks and inputs and record the
**observed** `timed_ports` in each timing corner alongside the standard
coverage and slack fields. Use the same keys and order as `ports` in the
deck. Include the raw log and its hash. Then run in a new output directory.

```sh
python3 -m bench.openframe_timing runs/sealed/integrate/0/chip_assembly.json runs/timing-audit --profile bundle/profile.json
```

Exit 0 means the supplied timing evidence is consistent. Exit 1 means
a reported timing or coverage failure. Missing, invalid or stale evidence
is inconclusive. This audit trusts the exporter to perform extraction,
model selection and STA. It cannot establish that those operations were
performed correctly. Only the complete release flow checks the database
export against GDS and evaluates the other signoff requirements.

## Extract the active OpenFrame GCD8 crossings

For the companion measurement with surrounding frame conductors, see
[OpenFrame GCD8 with quiet neighbors](openframe-coupling.md).

Run this diagnostic from the checkout. It needs a pinned SKY130A installation,
the SiPath KLayout and OpenROAD tools, and native OpenSTA (`--sta` selects
the executable). Use a new output directory. Keep the original run graph,
manifest and all referenced inputs in place.

```sh
python3 -m sipath run sipath/examples/openframe_gcd8_sealed.yaml runs/sealed
python3 -m bench.openframe_hier_sta runs/sealed/integrate/0/chip_assembly.json runs/hier
```

The expected chip timing exit is **3, inconclusive**. Inspect
`summary.json` for `diagnostic_status`, `errors`, `violations` and
each corner. A complete diagnostic can still have uncharacterized
corners. Negative reported slack gives exit 1. This benchmark cannot
produce a passing release profile.

### Geometry and extraction scope

1. Recheck the sealed assembly, powered interface, pad modes and
   [six physical fault controls](chip-signoff.md). From the actual GDS
   conductors recover the ten input routes (including clock on GPIO 0)
   and five output routes. Unsupported topology, via arrays, pin locations
   and changed references stop the measurement.
2. Project the supported Metal3 input jogs and Metal3 to Metal2 output
   jogs into a 15-net DEF. This approximation uses centerlines between
   terminals, a single 330 nm input width including the 350 nm end segment,
   350/260 nm output widths and a three-cut via. It omits other frame nets,
   fill and pad internals. The extraction covers the routes between the
   wrapper and the pad cells. The external connection, package and board
   are outside the model.
3. Run OpenRCX once per frame RC deck (min, nominal, max). Preserve
   the raw files. Translate the verified two-terminal pi networks into
   top-level SPEF with the exact pad instance and wrapper pin names.
   Check the extracted resistance, capacitance, topology and units.
4. Load frame SPEF **first**, then the matching wrapper SPEF with
   `read_spef -path user_project`. OpenSTA should see 15 partially
   annotated crossings after the first read and none after the second.
   Per-corner reports preserve the active drivers and all remaining
   uncovered drivers outside the wrapper. An incorrect driver set, lost
   annotation or a missing path through the data and clock pads invalidates
   the measurement.
5. For a nominal comparison, extract the wrapper DEF again unchanged.
   Then extend its routed wires to the pad contacts in a copy, extract
   the connected geometry in one pass and time it at TT. Separate the
   wrapper reimport difference from the extra capacitance. Time the
   wrapper extracted again with the same frame SPEF too (`reimport_nom`).
   Its difference from the joined timing leaves out the reimport. This comparison
   checks the projected active routes. A full-chip flat extraction is
   still required to quantify coupling to the rest of the frame.

Read the differences against the size of the effect. On the sealed GCD8 at TT,
the RC of the frame routes moves the slacks by at most 0.4 ps at the input
ports and 4.6 ps at the outputs. The reimport moves every port by 0.75 ps.
Without it, the two methods agree within 0.7 ps at 12 of the 14 ports. GPIO 8
differs by 3.7 ps and GPIO 12 by 7.4 ps. In the joined DEF, OpenRCX reports
2.9 fF more between the route of GPIO 8 and `net7`, which feeds GPIO 12. The
wires of both nets there are the same in the two DEFs, and `net7` is 57 um from
the added wire. The [controlled two-net and GCD8 experiment](openframe-rcx-probe.md)
reproduces the change when only an explicit default-width rule is selected
and all watched wire boxes agree. OpenRCX then extracts the Metal2 wire of
GPIO 8 with the width of Metal3. The error is in the joined DEF, not in the
hierarchical result. This comparison cannot establish the accuracy of the
frame contribution port by port.

### Corners and constraints

The diagnostic uses a propagated 20 ns clock, 0.2 ns uncertainty and
2 ns external delays from the example. The powered assignments set the
GPIO direction, drive mode and slow control. There is no external load
model, reset timing, full-chip internal timing verdict or release claim.
Read `diagnostic.sdc` before interpreting the slacks.

| Process | Core / I/O | Checks at min, nominal and max RC |
| --- | --- | --- |
| TT, 25 °C | 1.80 / 3.30 V | Setup and hold for GPIOs 1–14 |
| SS, 100 °C | 1.60 / 3.00 V | Setup and hold for GPIOs 1–14 |
| FF, −40 °C | 1.95 / 5.50 V | Skipped by default. Optional hold sensitivity only |

The pinned PDK lacks the required fast GPIO view for the 3.3 V supply
range. The 5.50 V experiment makes no assumption about conservatism.

### Repeat with cached frame parasitics

```sh
python3 -m bench.openframe_hier_sta runs/sealed/integrate/0/chip_assembly.json runs/second --reuse-frame runs/hier/rcx --ff-hold-proxy
```

Reuse requires matching route geometry, frame sources, extractor code,
tool identity, technology LEF, rule decks and raw SPEF hashes. The
boundary check, wrapper comparison and timing still run. A changed cache
fails visibly. Omit `--reuse-frame` to extract again.

| Evidence | Contents |
| --- | --- |
| `boundary/clusters.json` | Extracted cluster IDs, contacts, route bends and fault results |
| `rcx/extraction.json` | Input hashes, RC values, reuse flag and per-net nominal differences |
| `rcx/frame_*.spef` | Frame parasitics for hierarchical annotation |
| `<corner>/timing.json` and `sta.log` | Models, file hashes, black boxes, annotation counts and per-port slack |
| `summary.json` | Per-corner status, diagnostic slacks, and hierarchical and reimported minus joined slack in ps |
