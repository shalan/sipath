# A two-voltage SKY130 reference island

The optional `sipath.islands` command builds a 40 × 40 µm reference block.
It tests the physical handoff from a resolved crossing list to a routed
GDS. The normal RTL-to-GDS flow remains single-domain. The adapter
supports one fixed feed-through topology with shared ground and both
supplies on. Other topologies and power states need separate qualification.

## Reproduce

Use the locked SKY130A installation, SiPath tools including OpenROAD,
KLayout and Icarus, and a host OpenSTA executable named `sta`. Docker runs use the selected
tools image for GDS generation, connectivity and damage checks. Native
runs need the KLayout Python bindings in the launching environment
(`python3 -m pip install klayout==0.30.14`). The `geometry_runtime` and
`klayout_db` fields in `island.json` identify the actual geometry runtime.
From a SiPath environment with the configured PDK root, run

```sh
python3 -m sipath.islands runs/island
python3 -m sipath.islands runs/reused --cells runs/island/cells.json
```

Use a new output directory each time. The first run inserts two
non-inverting interfaces. The second reuses both and inserts zero.
The pinned 1.8/3.3 V dual-rail Liberty must declare the expected
direction, cell type and supply pins. Unavailable cells and inconsistent
bindings fail the check.

| Slot | Role | Site | Output voltage |
|---|---|---|---|
| src | HD buffer | unithd | 1.8 V |
| up | HVL lsbuflv2hv_1 | unithvdbl | 3.3 V |
| high | HVL buffer | unithv | 3.3 V |
| down | HVL lsbufhv2lv_1 | unithvdbl | 1.8 V |
| sink | HD buffer | unithd | 1.8 V |

The HD row also contains two body taps. The combined DEF records the
three rows and fixed instances. The physical adapter checks the site
dimensions and signal and supply pin access against the installed LEFs.
OpenROAD's detailed placer rejects a combined 460/480 nm pitch check
with DPL-0051. The adapter projects the fixed rows into separate placement
databases and runs `check_placement -fixed` on each. The independent
combined-stream checks remain mandatory.

## Electrical and physical contract

* `insert(cells, crossings, approved)` consumes resolved single-sink
  edges and a mapping of millivolt pairs to approved cells and rails.
  The API leaves domain inference to the caller. `--cells` accepts existing
  bindings only for these reserved slots. `powered.v` gives the logical
  powered netlist. Physical-only taps appear in the placement and layout.
* The three Metal2 terminals feed Metal1 rail stripes and body contacts.
  Model one ideal source per wrapper terminal, with no package resistance.
  The VSS, VDD18 and VDD33 source centres are (1, 0.17), (2.5, 0.17) and
  (4, 0.17) µm. The two returns intentionally share VSS. This model has
  no independent ground isolation, load-current model or IR-drop result.
* The layout reader merges local interconnect and metals 1–3, follows
  physical cuts, and checks that each expected signal and supply group
  forms one component distinct from the others. It checks the wrapper
  labels, terminal locations, cell family, site alignment and a 3 µm
  template clearance between low- and high-domain nwells. Device interiors
  and full-chip ERC/LVS remain outside the connectivity check.
* Signal delays use one nominal RC section per routed wire, with
  centre-line lengths and contact resistance. The test requires a
  low–high–low replay using the powered PDK models, full annotation of the
  six signal nets and setup and hold paths through both interfaces.
  The clock is virtual at 10 ns, with 0.5 ns I/O delays, 0.1 ns input slew
  and a 5 fF output load. Timing uses TT at 25 °C and excludes coupling
  and supply variation. This is a feasibility test before multi-corner
  extraction and signoff.

## Inspect the results

Read `island.json`, `island.gds`, `placement.def`, `cells.json`, the raw
DRC reports, `timing.log` and `simulate.log`. The ARM64 control with the
locked SKY130A PDK, KLayout Python 0.30.14 and OpenSTA 3.1.0 produced
zero main-deck DRC markers and a measured 10.975 µm nwell gap.
Worst setup and hold slacks were +6.698 ns and +2.455 ns. A fresh run and
a replay with the existing bindings gave the same result.

The command also writes and checks four deliberately damaged layouts.
It must catch the disconnected 1.8 V source, a short to 3.3 V, a
5 nm placement offset and a low-voltage pin fed from the high rail.
A fifth control removes approval for the upward shifter. Inspect
`controls` for the diagnostic from each case.
