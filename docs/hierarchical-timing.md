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
