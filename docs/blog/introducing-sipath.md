# Introducing SiPath

*21 December 2026. Commands and numbers are from SiPath
[`f396b6e`](https://github.com/shalan/sipath/tree/f396b6ee3f0a999f9d639ad99ad4a1ed2a20119b)
unless a linked record says otherwise.*

Open-source silicon already has working flows. LibreLane, the successor
to OpenLane, and OpenROAD-flow-scripts (ORFS) take RTL to GDS with Yosys,
OpenROAD and KLayout, and designs built with them have taped out on open
shuttles.

SiPath runs the same tools. It is built for the questions that come after
the first GDS:

- **Which layout should you keep?** A denser placement shortens the wires,
  but you only know whether it routes and meets timing after routing it.
- **What did the checks actually establish?** A zero exit code does not
  show that the netlist matches the RTL, or that the slow corner meets
  timing.
- **Can you get the same result next month?** Tools, PDKs and flow scripts
  all change.

This post shows how SiPath answers those questions on a small block. It
also compares SiPath with ORFS and LibreLane under one judge, explains how
to move a design over in stages, and lists what SiPath does not do yet.

## Keep every candidate, choose on measured results

In a linear flow, comparing two placements means two runs and a
comparison you build yourself. In SiPath a run is a graph of attempts.
Each attempt records its parent, parameters, input fingerprints, metrics
and outputs. A step can try several variants in parallel, keep more than
one and decide later, once better evidence exists.

The [route-aware GCD8 example](../../sipath/examples/gcd8_macro_route_search.yaml)
tries three placement densities and carries them through routing and
parasitic extraction. It then selects by extracted setup slack. Only the
winner goes on to signoff and exports views for a parent design:

```yaml
- step: place
  variants: [{}, {density: 0.50}, {density: 0.70}]
  score: routability_then_wns   # rank the placements
  keep: 2                       # keep the best two, plus the default
  decide_at: extract            # choose after routing and extraction
  decide_score: setup_wns
```

In our run the 0.70 placement had the shortest wirelength estimate and,
after routing and extraction, the best setup slack:

| placement | wirelength estimate after placement | setup slack after extraction |
|---|---|---|
| default density | 2,850 µm | +3.854 ns |
| density 0.50 | 2,994 µm | +4.069 ns |
| density 0.70 (selected) | 2,764 µm | +4.337 ns |

The selected layout then passed signoff. The whole run took 88 seconds.
The estimate and the measurement agreed here, but they do not always, and
the default placement can win. Either way, the losing branches stay in
`graph.json`. You can follow any of them back to synthesis or continue
from it later.

## A verdict that says what was checked

SiPath separates two questions. *Execution* asks whether the steps
finished. *Verification* asks what the checks established. The verdict is
`PASSED`, `FAILED`, `INCONCLUSIVE`, `OMITTED` or `COMPLETED`. `run` exits
with 1 for a failure and 3 when a check could not decide, so a CI job can
tell a broken layout from an open question.

On SKY130A the default checks cover three areas:

- **RTL equivalence.** Synthesis compares the netlist with the RTL and
  names its method. On AES at a 3.6 ns clock, induction proved
  equivalence from reset. On GCD8 the report says “equivalent for 10
  cycles from reset”, a bounded check rather than a proof. By default a
  timeout counts as inconclusive, not as a pass.
- **Timing at every corner.** Optimization targets the typical, slow and
  fast corners. Signoff checks setup, hold, slew, capacitance and fanout
  at nine process and interconnect combinations.
- **Physical checks.** KLayout DRC, metal density, LVS, antennas and
  parasitic annotation. Netgen LVS and Magic DRC are optional.

The report links each check to the attempt that produced it and lists what
it left out. For example, density on an embedded macro is judged again in
its parent. See [the run's verdict](../signoff.md#the-runs-verdict).

## Reproducible by default

SiPath pins the EDA image by digest and the PDK by commit in one
[toolchain lock](../../sipath/toolchain.json). `sipath doctor` shows what
a machine will use. Every attempt fingerprints the design, its input
files, the PDK, the tool versions, its parameters and SiPath's own code.
`--resume` reuses an attempt only when all of these match, so a resumed run
does not mix results from two toolchains. After a SiPath upgrade every step
runs again.

## One design file, three ways to drive it

The smallest RTL design file has seven lines:

```yaml
name: my_block
top: gcd8
mode: macro
pdk: sky130A
rtl: [gcd8.v]
sdc: gcd8.sdc
core_utilization: 0.4
```

SiPath reads the clock port and period from the SDC. Without a `flow:`
list it runs the reference flow to signoff. You can drive the same steps
from the command line, from Python, or through an
[MCP server](../agents.md) that lets an AI agent work on a live OpenROAD
session. An agent can open a run, try placements, read congestion heatmaps
and make an ECO, but the design's required checks still decide the
verdict.

## From a block to a chip

- **Macros.** `sipath harden` exports LEF, GDS, CDL and per-corner
  Liberty views for a parent design.
- **OpenFrame.** `sipath new myproj --template openframe` starts a
  ChipFoundry OpenFrame project with wrapper checks, ChipFoundry's precheck
  and chip assembly.
- **Full dies.** The SKY130 MCU example has a custom pad ring and passes
  signoff.
- **PDKs.** SKY130A and SKY130B, and IHP SG13G2 with IHP's DRC, density
  and LVS decks.
- **Plugins.** [SiFT](https://github.com/shalan/sift-dft) adds scan and
  ATPG, [Bambu](../../plugins/bambu/README.md) C-to-RTL synthesis,
  [FABulous](../../plugins/fabulous/README.md) eFPGA fabrics and
  [DFFRAM](../../plugins/dffram/README.md) RAM macros.

## Try it on one block

The repository includes an eight-bit greatest-common-divisor circuit with
a 10 ns clock on SKY130A. After the [quick start](../../README.md#quick-start)
setup, run:

```bash
python3 -m sipath run gcd8 runs/gcd8 --plan
python3 -m sipath run gcd8 runs/gcd8
python3 -m sipath report runs/gcd8 --render
```

The first command prints the plan before any tool starts. The second runs
it, and the third writes `report.html` and the picture below.

![Routed SKY130A layout of the eight-bit GCD block](gcd8-routed.png)

Our run took 54 seconds on an Apple-silicon Mac with the locked arm64
image. It ended with `execution completed; verification PASSED`.
Synthesis mapped 177 cells. The worst setup slack across the nine
corners was +3.854 ns and the worst hold slack +0.175 ns. Signoff found
zero DRC markers and zero antenna violations, and LVS matched.

To trace a number, find the setup slack in `report.html`, then
`timing__setup__ws` in `runs/gcd8/metrics.json`. Follow `head` in
`runs/gcd8/graph.json` back through each attempt's `parent` to the
placement and synthesis that produced it.

## SiPath, ORFS and LibreLane under one judge

The [benchmark](../benchmarks.md#three-flows-one-judge) runs all three
flows from the same RTL, SDC, utilization and routing limits. It then
judges every routed database the same way: SiPath re-extracts it and runs
its own signoff on it, with the PDK's reference slew and fanout limits
added to the SDC that every flow reads.

| workload | flow | common judge | worst setup, slow corner | slew violations | wall time |
|---|---|---|---|---|---|
| GCD8, 10 ns | SiPath | passes | +3.85 ns | 0 | 51 s |
| GCD8, 10 ns | ORFS | fails | +4.59 ns | 38 | 24 s |
| GCD8, 10 ns | LibreLane | fails | +3.37 ns | 33 | 48 s |
| AES, 8 ns | SiPath | passes | +0.03 ns | 0 | 6,278 s |
| AES, 8 ns | ORFS | fails | −1.67 ns | 3,712 | 842 s |
| AES, 8 ns | LibreLane | fails | −1.81 ns | 3,508 | 4,984 s |

Read the rows with their limits:

- **On GCD8, slow-corner slew is the only failure for ORFS and
  LibreLane.** Both repair design rules at the typical corner, and the
  judge checks all nine.
- **SiPath's own 8 ns AES run did not pass verification.** Its layout
  passed the judge, but the run exited 3 because RTL equivalence timed
  out. At ORFS's 3.6 ns clock no flow met timing at the slow corner.
- **SiPath was the slowest flow on every workload.** On AES at 8 ns it took
  about 7.5 times as long as ORFS.
- **Each row is a single run on a shared machine**, recorded 9–14 December
  2026. The judge has since added a check for unconstrained endpoints, and
  [#463](https://github.com/shalan/sipath/issues/463) tracks re-judging
  the records. The [source records](../../bench/results/flows/) hold the
  tool versions, image digests and machine load.

## Moving a design over

You do not have to switch in one step.

**1. Judge a layout you already have.** Point a design file at your flow's
routed OpenROAD database and its final netlist. SiPath runs extraction and
its signoff on that layout, and your flow stays unchanged. The benchmark
judges ORFS and LibreLane this way.

```yaml
name: my_block_judge
top: my_block
mode: macro
pdk: sky130A
netlist: runs/TAG/final/nl/my_block.nl.v   # LibreLane; ORFS: results/.../6_final.v
layout: runs/TAG/final/odb/my_block.odb    # LibreLane; ORFS: results/.../6_final.odb
sdc: my_block.sdc
core_utilization: 0.4                      # required; the layout keeps its floorplan
supply_names: {VDD: VPWR, VSS: VGND}       # LibreLane's supply net names
```

Then run `python3 -m sipath run my_block_judge.yaml runs/judge`. Pointed
at GCD8's own routed database, this file reproduced SiPath's signoff
numbers in 7 seconds. Without RTL there is no equivalence check, so the
verdict covers the layout only. If the layout uses cells the PDK excludes,
list them in `allow_excluded`.

**2. Start from your netlist.** Remove `layout:` and point `netlist:` at
your synthesis output. SiPath then floorplans, places and routes it, and
your synthesis stays where it is.

**3. Move the whole flow.** Most settings map directly:

| LibreLane | ORFS | SiPath design file |
|---|---|---|
| `DESIGN_NAME` | `DESIGN_NAME` | `top` |
| `VERILOG_FILES` | `VERILOG_FILES` | `rtl` |
| `CLOCK_PORT`, `CLOCK_PERIOD`, `PNR_SDC_FILE` | `SDC_FILE` | `sdc` |
| `FP_CORE_UTIL` (percent) | `CORE_UTILIZATION` (percent) | `core_utilization` (fraction) |
| `FP_ASPECT_RATIO` | `CORE_ASPECT_RATIO` | `aspect_ratio` |
| `DIE_AREA` | `DIE_AREA` | `die` |
| `RT_MAX_LAYER` | `MAX_ROUTING_LAYER` | `max_route_layer` |
| `PL_TARGET_DENSITY_PCT` (percent) | `PLACE_DENSITY` | `density` on the `place` step |

`metrics.json` uses the METRICS2.1 names that ORFS and LibreLane write,
such as `timing__setup__ws` and `route__wirelength`. Scripts that read
those names have a starting point, though the names have not been checked
against either tool's dashboards. The [design file guide](../design-files.md)
and the [parameter reference](../reference.md) cover the rest.

## Where SiPath is not ready yet

- **Speed.** It was the slowest of the three flows on every benchmark
  workload.
- **PDKs.** SKY130 and IHP SG13G2 only. GF180MCU is not supported.
- **One voltage domain.** There is no 3.3 V cell region, level shifting
  or voltage-aware check.
- **Caravel.** Only experimental wrapper checks. OpenFrame is the
  supported harness.
- **Simulation.** There is no gate-level simulation.
- **Releases.** SiPath is at 0.1.0 with no tagged release yet. Install it
  from a clone. The [release notes](../../CHANGELOG.md) list changes by
  commit.

Read the [known limits](../limits.md) before you use a result for tapeout.

## Get started

1. Follow the [quick start](../../README.md#quick-start), or open the
   [tutorial in Colab](https://colab.research.google.com/github/shalan/sipath/blob/main/notebooks/sipath_tutorial.ipynb).
   Colab uses a different tool build, so its numbers will differ from
   the ones above.
2. Run your last LibreLane or ORFS layout through SiPath's signoff with
   the design file above.
3. Pick a recipe from the [17 example flows](../examples.md).

If SiPath's judge disagrees with your flow, or a setting has no
equivalent, [open an issue](https://github.com/shalan/sipath/issues).
Those reports show us what to fix first.
