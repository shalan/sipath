# Introducing SiPath: why another RTL-to-GDS flow?

*26 December 2026, updated 30 December. The routed GCD8 walkthrough and
tuning runs use [`e3e3059`](https://github.com/shalan/sipath/tree/e3e305944309ba7dc9cfb60839606cf93577c8ce).
We ran the GCD8 synthesis, timing constraint and scan examples on SKY130A
with [`f555361`](https://github.com/shalan/sipath/tree/f55536162684cedd0650ef660e41124551a9ec16).
The comparisons link to their own records.*

You change one placement setting and gain 215 ps of setup margin. Would
you keep the change? On our eight-bit GCD block it also cost 52 ps of hold
margin. A third placement improved both. We know because we routed all
three from the same floorplan and kept the results.

## Why SiPath exists

Open-source silicon already has working flows. LibreLane, the successor
to OpenLane, and OpenROAD-flow-scripts (ORFS) take RTL to GDS with Yosys,
OpenROAD and KLayout, and designs built with them have taped out on open
shuttles. SiPath runs the same tools. We built it so a team could trace
a decision from the first mapping to the checks on the routed design.

- **[Which netlist should we place?](#which-netlist-goes-to-placement)**
  If six meet the target, how much area would we pay for extra slack?
- **[Which constraints did we check?](#which-constraints-did-signoff-use)**
  A margin we added to guide implementation can change a signoff verdict.
- **[Can we test the routed chip?](#can-the-tester-reach-the-logic)**
  A circuit can work in functional mode and fail to shift a scan pattern.

A team can answer these with scripts that copy checkpoints, launch jobs,
parse reports and track which results are still valid. As the design
changes, those scripts have to understand the same dependencies as the
flow itself. SiPath makes them part of the flow. You describe an experiment
in the same YAML file as the design, and the run records what was tried,
what was measured and why one implementation won.

## When to choose SiPath, ORFS or LibreLane

All three can run experiments. They differ in where the decision lives.

- **ORFS** is configured with [Make variables](https://openroad-flow-scripts.readthedocs.io/en/latest/user/FlowVariables.html).
  A forked flow variant can reuse the stages it shares with another one,
  and [AutoTuner](https://openroad-flow-scripts.readthedocs.io/en/latest/user/InstructionsForAutoTuner.html)
  sweeps or tunes parameters on one machine or a Ray cluster. It was the
  fastest flow in our comparison. Choose it for quick turnaround and for
  large searches across machines.
- **LibreLane** passes the design's files and metrics from step to step in
  a [State](https://librelane.readthedocs.io/en/latest/reference/architecture.html).
  You can replace steps of its Classic flow, or write a
  [Python flow](https://librelane.readthedocs.io/en/latest/usage/writing_custom_flows.html)
  that runs alternatives in parallel and picks one. Choose it when you want
  to assemble your own flow from its steps.
- **SiPath** has the decision built in. A few YAML fields carry several
  candidates through routing, keep the default in the race, choose on
  extracted timing and sign off the winner. The run then gives one verdict
  that a CI job can act on.

SiPath is worth trying when margins are tight and several layouts compete,
when someone else has to review why a layout was chosen, or when a script
or an AI agent runs the experiments. Stay with your current flow if it
already closes your blocks, if you need a PDK that SiPath lacks, or if
turnaround matters more than signoff at every corner. The
[limits below](#where-sipath-is-not-ready-yet) are part of that decision.

## Which netlist goes to placement?

For the [10 ns GCD8 block](../../sipath/examples/gcd8.yaml), the fastest
mapping offered 1.713 ns of extra setup slack at a cost of 333 µm².
The smallest mapping already had over 4 ns to spare. Here are the two
netlists from the same synthesis run.

| ABC recipe | Estimated setup slack | Cell area |
|---|---:|---:|
| `delay_map_resyn` | +6.519 ns | 1,768 µm² |
| **`area_map` (selected)** | **+4.806 ns** | **1,435 µm²** |

By default SiPath tries five recipes from its delay set plus `area_map`.
OpenSTA times each mapped netlist at the slow corner with the library's
wire-load model. All six met setup, so the smallest won. If all miss, the
[default policy](../synthesis.md#the-fallback-when-nothing-meets-timing)
keeps the best slack. In the [walkthrough](#try-it-on-one-block), open
`runs/gcd8/graph.json` and find `outputs.abc_sweep` on `synth.0`.
`results` lists the alternatives and `why` explains the choice.

You can run [a separate strategy comparison in LibreLane](https://github.com/librelane/librelane/blob/cacba4a2c0b0c5a4319753752f88ea6276c0a79f/librelane/flows/synth_explore.py)
or [choose an ABC script in ORFS](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/e6d1da77a540ea5a06ab35155dd2dccda34c57bf/flow/scripts/synth_preamble.tcl#L225-L234).
SiPath makes the competition part of `synth` and checks the selected
netlist against the RTL before placement. For a multiplier or adder,
you can also [try Booth recoding or different adder architectures](../examples.md#3-synthesis-recipes-front-ends-the-fallback).

## Would you pick the same netlist after placement?

At a 3.6 ns target, SiPath's AES netlist had 317 ps more setup slack
than LibreLane Classic's AREA 3 recipe after mapping. Add estimated wire
delay in a 452 µm square core and the choice depends on placement density.

| AES before clock tree synthesis | SiPath auto | Classic AREA 3 | More setup slack |
|---|---:|---:|---|
| Mapped, no wire load | −1.325 ns | −1.642 ns | SiPath by 317 ps |
| Placed at 70% density | −2.972 ns | −2.928 ns | Classic by 44 ps |
| Placed at 80% density | −2.652 ns | −2.785 ns | SiPath by 133 ps |

We held the netlists, constraints and slow-corner timing model fixed
between placements. The synthesis tools, allowed cells and search
effort differed. SiPath tried several ABC recipes. AREA 3 was the
strongest of nine Classic strategies for mapped slack in an earlier sweep.
Across [140 placements on four designs](../benchmarks.md#how-much-does-the-floorplan-matter),
only AES changed the order of the recipes.

Would repair settle it? At 70% density, after setup repair and legalization,
SiPath reached −1.261 ns using 93,198 µm² of cell area. AREA 3 reached
−1.388 ns using 132,590 µm². Both still missed setup. The
[repair records](../../bench/results/synthesis-repair-3.1.json) also show
24 slew and 6 fanout violations for SiPath, versus 11 and 3 for AREA 3.
Fixing them could change both area and slack. The order after repair
also depends on the floorplan. Over [five of them](../../bench/synth/repair.md), SiPath had
more slack on two and AREA 3 on three, while SiPath used about 30% less
cell area on all five. Given [those results](../benchmarks.md#from-mapping-to-repair),
we would keep the smaller netlist and check whether its area advantage
survives routing and electrical repair.

## Give the baseline a chance to win

Would a different placement density improve timing after routing? This is
the placement step of the [route-aware GCD8 example](../../sipath/examples/gcd8_macro_route_search.yaml):

```yaml
- step: place
  variants: [{}, {density: 0.50}, {density: 0.70}]
  score: routability_then_wns   # rank the placements
  keep: 2                       # keep the best two, plus the default
  decide_at: extract            # choose after routing and extraction
  decide_score: setup_wns
```

SiPath synthesizes and floorplans once. Each surviving candidate gets its
own clock tree, routing and extraction.

| Density | Setup after placement | Setup after extraction | Hold after extraction |
|---|---:|---:|---:|
| Default (0.55) | +4.155 ns | +3.854 ns | +0.175 ns |
| 0.50 | +4.338 ns | +4.069 ns | +0.122 ns |
| 0.70 (selected) | +4.581 ns | **+4.337 ns** | +0.177 ns |

Every candidate lost 0.2 to 0.3 ns of its estimated setup margin in
routing. The default ranked third after placement. It stayed in the race
as the baseline, and that is how we know what the others gained. Density
0.70 added 484 ps of setup and kept its hold margin. Only that branch went
on to signoff and exported views for a parent design. The whole run took
85 seconds.

The losing branches stay in `graph.json`, under `decisions`. You can
[rescore them](../flow.md#sweeps-and-ecos) with another rule or fork one and
continue from it. To let signoff decide, add `verify_at: signoff`. SiPath
then checks candidates in rank order until one passes.

## Search a wider space

For more than a few candidates, describe the search and its goal in a
[tuning file](../../bench/tuning/gcd8.yaml):

```yaml
max_trials: 3
space:
  place.density: [0.55, 0.65, 0.75]
objectives:
  extract.wns: max
```

```sh
python3 -m sipath tune gcd8 bench/tuning/gcd8.yaml runs/gcd8-tune
```

Each trial is an ordinary run with its own verdict, and one that fails a
required check cannot win. Later trials reuse the steps before placement.
Our study took 102 seconds, and all three layouts passed signoff.

| Density | Setup after extraction | Hold after extraction |
|---|---:|---:|
| 0.55 | +3.854 ns | +0.175 ns |
| 0.65 (winner) | **+4.323 ns** | +0.178 ns |
| 0.75 | +4.288 ns | +0.175 ns |

Denser was not always better: 0.75 lost setup against 0.65. You can bound
any measurement, prune weak candidates early or add a learning sampler.
The [tuning guide](../tuning.md) covers these.

## Which constraints did signoff use?

The Synopsys Design Constraints (SDC) file can affect mapping as well as
timing analysis. ABC models the block boundary with one driving cell and
one output load. The Yosys flows in
[ORFS](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/e6d1da77a540ea5a06ab35155dd2dccda34c57bf/flow/scripts/synth_preamble.tcl#L273-L277)
and [LibreLane](https://github.com/librelane/librelane/blob/cacba4a2c0b0c5a4319753752f88ea6276c0a79f/librelane/scripts/pyosys/synthesize.py#L322-L329)
take those values from configuration variables.
[SiPath](https://github.com/shalan/sipath/blob/f55536162684cedd0650ef660e41124551a9ec16/sipath/synth.py#L301-L331) can read simple
`set_driving_cell` and `set_load` declarations from the implementation
SDC and convert the load to femtofarads. This gives ABC a single
representative load even if the ports differ. Our GCD8 SDC specifies
neither value. In `outputs.abc_boundary` we found the PDK defaults for
this block, a `sky130_fd_sc_hd__inv_2` driver and 33.442 fF.

Now suppose we aim for a 0.60 ns transition during implementation while
the final layout must meet each pin's Liberty limit. How can we check
that our tighter target stayed out of signoff?

Like [LibreLane Classic](https://github.com/librelane/librelane/blob/cacba4a2c0b0c5a4319753752f88ea6276c0a79f/librelane/steps/openroad.py#L149-L190),
SiPath accepts separate implementation and signoff constraints. To try
this, copy [GCD8's SDC](../../sipath/examples/rtl/gcd8.sdc) to both
paths below, relative to your design YAML. Append
`set_max_transition 0.60 [current_design]` only to `implementation.sdc`.
Update these fields in the YAML.

```yaml
sdc: constraints/implementation.sdc
signoff_sdc: constraints/signoff.sdc
step_defaults:
  signoff:
    library_slew: true
```

Run the design in a fresh directory and compare the two files under
`signoff/0/`.

| File | What OpenSTA applied in our run |
|---|---|
| `sta/implementation/applied.sdc` | 10 ns on `clk`, 0.60 ns transition limit |
| `sta/applied.sdc` | 10 ns on `clk`, no SDC transition override |

SiPath evaluates the files in separate processes. A difference in the
clock source ports fails timing signoff. Check the periods and exceptions
yourself, since matching ports alone cannot establish the same timing
intent. `library_slew` is what makes the Liberty limits judge slew. Without
it, signoff applied the PDK's 0.75 ns limit to this block. With it, a
transition override in the signoff SDC fails the check. Capacitance and
fanout checks still apply.

The [signoff report](../signoff.md) records the evaluated clocks under
`timing.sdc` in `signoff.json`. On resume, SiPath tracks changes through
supported `source` and `read_sdc` dependencies. If Tcl builds a path it
cannot resolve statically, SiPath explains why and reruns the steps.

## A verdict that says what was checked

SiPath separates two questions. *Execution* asks whether the steps
finished. *Verification* asks what the checks established. The verdict is
`PASSED`, `FAILED`, `INCONCLUSIVE`, `OMITTED` or `COMPLETED`. `run` exits
with 1 for a failure and 3 when a check could not decide, so a CI job can
tell a broken layout from an open question.

On SKY130A the default checks cover three areas:

- **RTL equivalence.** Synthesis compares the netlist with the RTL and
  names its method. On AES at a 3.6 ns clock, induction proved
  equivalence from reset. On GCD8 the report says "equivalent for 10
  cycles from reset", which leaves later cycles unproven. By default a
  timeout leaves verification inconclusive.
- **Timing at every corner.** Optimization targets the typical, slow and
  fast corners. Signoff checks setup, hold, slew, capacitance and fanout
  at nine process and interconnect combinations.
- **Physical checks.** KLayout DRC, metal density, LVS, antennas and
  parasitic annotation. Netgen LVS and Magic DRC are optional.

The report links each check to the attempt that produced it and lists what
it left out. See [the run's verdict](../signoff.md#the-runs-verdict).

The two ends of an equivalence check matter. SiPath checks RTL against
the selected synthesis netlist. LibreLane Classic offers an optional,
experimental [RTL comparison with EQY](https://github.com/librelane/librelane/blob/cacba4a2c0b0c5a4319753752f88ea6276c0a79f/librelane/steps/yosys.py#L242-L266).
With Kepler Formal installed, [ORFS can check sequential equivalence](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/e6d1da77a540ea5a06ab35155dd2dccda34c57bf/flow/scripts/variables.yaml#L2030-L2052)
between the initial synthesis netlist and the final one. That catches
changes introduced later in physical implementation. SiPath's base flow
does not compare those two netlists.

## Can the tester reach the logic?

Imagine a clock gate that shuts off while the tester is shifting data.
The chip can pass functional timing while the scan chain stalls.
SiFT, the optional design for test (DFT) plugin, can [connect the gate's
test enable to scan enable](https://github.com/shalan/sift-dft/blob/95e75530c4b1284fabc3a3cef114ce323b21614c/docs/sift.md#design-rules-and-test-mode-fixes).
It rechecks the design rules after the fix and verifies that normal
operation is preserved.

We ran [SiFT's GCD8 example](https://github.com/shalan/sift-dft/blob/95e75530c4b1284fabc3a3cef114ce323b21614c/examples/gcd8_sift.yaml).
It needed no test-mode fixes. SiFT used [OpenROAD's scan support](https://github.com/The-OpenROAD-Project/OpenROAD/blob/51b519df387b40584a970e11160b1fbb3f869a05/openroad/dft/README.md)
to replace the flip-flops with scan cells and stitched one 28-cell chain
after placement. At signoff it traced the chain on the final netlist,
checked functional equivalence against the pre-scan netlist and timed
two modes at all nine corners. In shift mode the tester moves bits
through the chain. In capture mode the flops sample the response of the
logic.

| Mode | Worst setup slack | Worst hold slack |
|---|---:|---:|
| Shift | +6.113 ns | +0.169 ns |
| Capture | +4.108 ns | +0.169 ns |

After signoff, automatic test pattern generation (ATPG) produced 44
stuck-at patterns. Compaction kept 35. All 35 passed on the routed
netlist in both Verilator and Icarus, the latter using the PDK's cell
models. [Run the example with SiFT installed](https://github.com/shalan/sift-dft/blob/95e75530c4b1284fabc3a3cef114ce323b21614c/docs/sift.md#install)
and open `sift_replay/0/sift_report.md` in the run directory.

On a larger chip, tester time can drive the choice of chains. In a
[separate PicoRV32 study](https://github.com/shalan/sift-dft/blob/95e75530c4b1284fabc3a3cef114ce323b21614c/docs/sift.md#results),
two uncompressed chains took 87.81 ms. With the same two scan channels,
40 internal chains and a 171-cell codec took 2.85 ms at the same 99.98%
test coverage. That study replayed a sample of the patterns.

SiFT can also export STIL for a tester, BSDL for boundary scan and SVF
for JTAG access.
[Its tested scope](https://github.com/shalan/sift-dft/blob/95e75530c4b1284fabc3a3cef114ce323b21614c/docs/sift.md#limits)
is full scan on SKY130 HD. SRAM internals need separate testing, and
at-speed transition tests currently require a single clock domain.

## Three flows under one judge

The [routed benchmark](../benchmarks.md#three-flows-one-judge) used a
separate set of runs and tool versions. Each flow ran with its default
settings from the same RTL, SDC, utilization and routing limits for a given
workload. The SDC included the PDK's reference slew and fanout limits. We
re-extracted every routed database and ran the same layout checks on each
one.

| Workload | Flow | Common judge | Worst setup | Slew violations | Cell area | Wall time |
|---|---|---|---:|---:|---:|---:|
| GCD8, 10 ns | SiPath | passes | +3.85 ns | 0 | 1,690 µm² | 47 s |
| GCD8, 10 ns | ORFS | fails | +4.59 ns | 38 | 1,897 µm² | 24 s |
| GCD8, 10 ns | LibreLane | fails | +3.37 ns | 33 | 2,308 µm² | 45 s |
| AES, 8 ns | SiPath | passes | +0.03 ns | 0 | 94,190 µm² | 6,278 s |
| AES, 8 ns | ORFS | fails | −1.67 ns | 3,712 | 97,826 µm² | 842 s |
| AES, 8 ns | LibreLane | fails | −1.81 ns | 3,508 | 115,696 µm² | 4,984 s |

How can a signal arrive early and still switch too slowly? Setup slack
measures how far ahead of its deadline the data arrives. Slew measures how
long the transition itself takes. SiPath's
[post-route repair](../flow.md#routing-and-repair) reads slew from the
extracted routes, then strengthens or buffers the drivers. On an earlier
AES run the global routes showed no slew violation and the detailed routes
showed 499 at the slow corner.

Read the rows with their limits:

- **On GCD8, slow-corner slew is the only failure for ORFS and
  LibreLane.** Both repair design rules at the typical corner, and the
  judge checks all nine.
- **SiPath was the slowest flow on every workload.** On AES at 8 ns it took
  about 7.5 times as long as ORFS. The flows also run different checks of
  their own.
- **SiPath's own 8 ns AES run did not pass verification.** Its layout
  passed the judge, but the run exited 3 because RTL equivalence timed
  out.
- **At ORFS's 3.6 ns clock no flow met setup at the slow corner.** SiPath
  came closest, at −2.39 ns, and used the most cell area.
- **Each row is a single run on a shared machine.** The GCD8 rows are from
  19 December 2026, with [versions and hashes](gcd8-results.json). The
  [AES records](../../bench/results/flows/) are from 9–14 December, before
  the judge checked for unconstrained endpoints.
  [#463](https://github.com/shalan/sipath/issues/463) tracks judging them
  again.

<details>
<summary>Repeat the GCD8 comparison</summary>

On an ARM64 Docker host, follow the [full setup](../../README.md#set-up-a-local-checkout)
to install the PDK and the SiPath tools image. Pull the locked LibreLane
image, then run the comparison from the repository root.

```sh
docker pull "$(python3 -c 'from sipath.toolchain import image; print(image("librelane_arm64"))')"
python3 bench/flow_compare.py gcd8 --out runs/intro-compare
python3 bench/flow_compare.py --summary --out runs/intro-compare
```

The comparison returns a nonzero status if any layout fails. Each flow's
`record.json` is under `runs/intro-compare/gcd8/default/`.

</details>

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
session. All three read and write the same attempts. Ask an agent which
placement gained setup at the expense of hold, and you can check its answer
against the extracted numbers. The design's required checks still decide
the verdict.

The same file scales from a block to a chip:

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

The repository includes the [GCD block](../../sipath/examples/rtl/gcd8.v)
with a 10 ns clock on SKY130A. To see your first placement without
Docker, start in the repository root with a fresh Python 3.12 environment.

```bash
python -m pip install '.[quickstart]'
sipath quickstart runs/first --install-pdk
```

The flag lets Ciel fetch the locked SKY130 release if needed.
On [Linux and macOS](../benchmarks.md#quick-start-on-linux-and-macos),
`runs/first/summary.json` showed 153 cells with +6.344 ns setup and
+0.322 ns hold. These are typical-corner placement estimates. This
exercise ends before clock tree synthesis.

For a routed layout, follow the [full setup](../../README.md#set-up-a-local-checkout)
and start a fresh run with the reference flow.

```bash
python3 -m sipath run gcd8 runs/gcd8 --plan
python3 -m sipath run gcd8 runs/gcd8
python3 -m sipath report runs/gcd8 --render
```

The first command prints the plan before any tool starts. The second runs
it, and the third writes `report.html` and the picture below.

![Routed SKY130A layout of the eight-bit GCD block](gcd8-routed.png)

Our run took 46 seconds on an Apple-silicon Mac with the locked arm64
image. It ended with `execution completed; verification PASSED`.
Synthesis mapped 177 cells. The worst setup slack across the nine
corners was +3.854 ns and the worst hold slack +0.175 ns. Signoff found
zero DRC markers and zero antenna violations, and LVS matched.

To trace a number, find the setup slack in `report.html`, then
`timing__setup__ws` in `runs/gcd8/metrics.json`. Follow `head` in
`runs/gcd8/graph.json` back through each attempt's `parent` to the
placement and synthesis that produced it.

### How fast could the block run?

Try `sipath run gcd8 runs/estimate --explore` for a quick estimate with
global-routing parasitics. For a fresh run, open
`runs/estimate/route_digital/0/ppa.json`. The
[GCD8 example](../benchmarks.md#exploration-mode) shows how SiPath went
from a 3.068 ns period estimate to a 3.23 ns suggestion.

The available time depends on the launch and capture edges. For example,
with a 10 ns clock and −1 ns of slack, a full-cycle path needs an
estimated 11 ns period. A rising-to-falling path at 50% duty needs 12 ns
because it gets only half the period.

SiPath accounts for setup multicycle exceptions and reports estimates
per clock. With multiple physical clocks, check I/O and crossings
separately. Use the [estimate](../flow.md#exploration-mode) to choose
a period to test, then rerun timing analysis with that constraint.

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
numbers in 6 seconds. Without RTL there is no equivalence check, so the
verdict covers the layout only. If the layout uses cells the PDK excludes,
list them in `allow_excluded`.

**2. Start from your netlist.** Remove `layout:` and point `netlist:` at
your synthesis output. SiPath then floorplans, places and routes it, and
your synthesis stays where it is.

**3. Move the whole flow.** For a SKY130A HD embedded block, give the
[importer](../classic.md) your LibreLane Classic JSON or version 3 YAML
and a standalone implementation SDC. Start with the report, which you
can generate without a PDK. Review it before exporting.

```sh
sipath import librelane config.json --analyze --report migration.html
sipath import librelane config.json --strict --output design.yaml
```

If strict export stops, resolve the settings flagged in `migration.html`
and retry. Once the importer writes `design.yaml`, run
`sipath run design.yaml --plan` in its directory to check prerequisites.

All 16 explicit inputs in [our GCD8 example](../gallery.md#librelane-import)
mapped, yet the estimated placement density changed from 45% to a 55%
default. Check defaults as well as warnings. The [3.1 inventory](../classic-3.1.md)
reviews 428 settings plus metadata. Only a subset translates automatically.

Version 3 supports [project references and descending macro arrays](../classic.md#migrating-31-projects).
For example, a ROM define such as `ROM="{DESIGN_DIR}/rom/boot.hex"`
can become a [relative file reference](../design-files.md#rtl-data-files).
Move the ROM with the project and SiPath will resolve and fingerprint
the file at its new location.

For ORFS, translate the configuration by hand. Start with these settings.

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
- **Scale.** Tuning runs on one machine.
- **PDKs.** SKY130 and IHP SG13G2 only. GF180MCU is not supported.
- **Mixed voltage.** A [reference island](../voltage-island.md) routes
  1.8 V and 3.3 V from wrapper pins and inserts level shifters in both
  directions. The general placer still assumes a single site width.
- **Caravel.** Only experimental wrapper checks. OpenFrame is the
  supported harness.
- **Simulation.** The optional [gate replay](../gate-replay.md) runs a functional
  testbench or a limited set of SDF module path delays. Icarus cannot check
  SDF timing violations on this path. [SiFT](#can-the-tester-reach-the-logic)
  replays manufacturing test patterns on the routed netlist.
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
3. Pick a placement decision your team still debates. Keep today's layout
   as the baseline, agree on the checks a replacement must pass and let
   the run show what the change gained and what it cost.

If SiPath's judge disagrees with your flow, or a setting has no
equivalent, [open an issue](https://github.com/shalan/sipath/issues).
Those reports show us what to fix first.
