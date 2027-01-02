<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/sipath-logo-dark.svg">
    <img src="docs/logo/sipath-logo.svg" alt="SiPath" width="340">
  </picture>
</p>

<h1 align="center">Physical design for engineers and AI agents.</h1>

**SiPath is an open-source RTL-to-GDS flow for exploring, implementing and
verifying chip designs.** By default it [compares six synthesis recipes](#synthesis-and-equivalence).
Try several placements from one floorplan, choose between them using
extracted timing and inspect [the constraints applied at signoff](#sdc-and-timing-signoff).
With [SiFT](#design-for-test-with-sift), replay manufacturing tests on
the routed netlist.

Run the same experiment from YAML, from Python or with an AI agent over
MCP. [SiPath Lab](#sipath-lab) can suggest where to start the next experiment.

**[Quick start](#quick-start)** · [AI agents](#physical-design-with-ai-agents) · [Migrate from LibreLane](#coming-from-librelane) · [Flow](#the-reference-flow) · [Features](#features) · [Layouts](docs/gallery.md) · [Results](#results) · [Docs](docs/README.md)

[![unit](https://github.com/shalan/sipath/actions/workflows/unit.yml/badge.svg)](https://github.com/shalan/sipath/actions/workflows/unit.yml)
[![live](https://github.com/shalan/sipath/actions/workflows/live.yml/badge.svg)](https://github.com/shalan/sipath/actions/workflows/live.yml)
[![Open the tutorial in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/shalan/sipath/blob/main/notebooks/sipath_tutorial.ipynb)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/shalan/sipath?quickstart=1)
[![License](https://img.shields.io/badge/license-Apache%202.0-25216F)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-25216F)](pyproject.toml)

<table>
  <tr>
    <td rowspan="2" align="center">
      <a href="docs/gallery.md#mcu8"><img width="456" src="docs/images/layouts/previews/mcu8.png" alt="Routed MCU8 die with 39 pads, SRAM, ADC and DAC"></a><br>
      <strong>MCU8</strong> · Mixed-signal die
    </td>
    <td align="center">
      <a href="docs/gallery.md#sram2"><img width="245" src="docs/images/layouts/previews/sram2.png" alt="Two SRAM banks facing a shared bus"></a><br>
      <strong>SRAM2</strong> · 8 KiB memory
    </td>
  </tr>
  <tr>
    <td align="center">
      <a href="docs/gallery.md#fabulous"><img width="245" src="docs/images/layouts/previews/fabric.png" alt="Four hardened tiles routed as a FABulous fabric"></a><br>
      <strong>FABulous</strong> · eFPGA fabric
    </td>
  </tr>
</table>

*SKY130A layouts rendered from GDS. Select a layout to inspect the run and its verification scope.*

## Why SiPath

Would you keep a placement that gains 215 ps of setup slack but loses
52 ps of hold margin? On a small GCD block, a third placement improved both.
SiPath keeps the alternatives together so you can make that decision after
routing, inspect the measurements and return to a different branch.

Other decisions leave the same kind of evidence.

- **Which netlist to place.** Six synthesis recipes compete, and the smallest
  netlist that meets setup [wins and is checked against the RTL](#synthesis-and-equivalence).
- **Which constraints were checked.** Implementation and signoff can use
  separate SDC files. SiPath [saves what each one applied](#sdc-and-timing-signoff).
- **Whether the chip can be tested.** The optional SiFT plugin adds scan chains
  and [replays test patterns on the routed netlist](#design-for-test-with-sift).

### SiPath in action

The [GCD8 experiment](sipath/examples/gcd8_macro_route_search.yaml) shares
synthesis and the floorplan. This one step tries three densities and
keeps the best two plus the default if it would otherwise drop out.

```yaml
- step: place
  variants: [{}, {density: 0.50}, {density: 0.70}]
  parallel: 3
  score: routability_then_wns
  keep: 2
  decide_at: extract
  decide_score: setup_wns
```

Each surviving branch gets its own clock tree, routing and parasitic
extraction. Here is what [this run](docs/gallery.md#gcd8) measured at extraction.

| Placement density | Setup slack | Hold slack |
|---|---:|---:|
| 55% (default) | +3.854 ns | +0.175 ns |
| 50% | +4.069 ns | +0.122 ns |
| **70%** | **+4.337 ns** | **+0.177 ns** |

The highest setup slack won. Only that branch continued to signoff and
exported macro views. On a [more crowded block](docs/benchmarks.md#strategies-judged-by-the-final-result)
the default won, at the cost of routing extra candidates. Try the
[recipe](docs/examples.md#17-route-aware-search-an-openframe-wrapper-and-a-reusable-macro)
with `sipath run gcd8_macro_route_search runs/gcd8-search`.

<details>
<summary>Follow all three branches from placement to signoff</summary>

![Three placement variants compared on extracted setup slack](docs/diagrams/route-aware-search.svg)

</details>

## Physical design with AI agents

Through the [Model Context Protocol (MCP)](docs/agents.md), an agent can
run steps, fork checkpoints, compare heatmaps, make ECOs and monitor
tuning jobs. Ask it a question you can check against the run.

> On the routed UART FIFO, compare placement density with routing demand.
> Do any routing bins reach capacity? Show the evidence before changing placement.

In the [UART run](docs/gallery.md#uart-fifo), `query_heatmap` returned
a peak density of 97%. Routing demand peaked at 60% across 361 bins.
No routing bin reached the 100% threshold. These maps alone give no
reason to move the cells.

| Placement density | Routing demand |
|---|---|
| ![UART placement density map, peak 97 percent](docs/images/layouts/placement.svg) | ![UART routing map, peak 60 percent](docs/images/layouts/routing.svg) |

<details>
<summary>Inspect the agent workflow and try another question</summary>

![MCP calls and the evidence behind the UART decision](docs/diagrams/ai-workflow.svg)

> Run a six-trial search on GCD8. Maximize setup slack with nonnegative
> hold slack. Explain any rejected trials and propose a follow-up search.

Use `start_tuning` and `tuning_results` for measurements, then
`diagnose_tuning` and `propose_refinement` for changes tied to recorded
attempts. [Review a proposed search](docs/agents.md#suggesting-the-next-search)
before accepting it. A refinement cannot change the objectives, constraints
or budget.

</details>

## Architecture

One run is a graph of attempts. Each records its parent, input fingerprints,
metrics and artifacts. Follow `head` in `graph.json` to the chosen result
and `decisions` to the alternatives. A changed constraint, tool or PDK can
invalidate a checkpoint. [Inspect or resume a run](docs/flow.md#read-a-run).

<img src="docs/diagrams/ecosystem.svg" width="610" alt="YAML and CLI, Python and agents over MCP share the SiPath implementation engine and its evidence. SiPath Lab indexes trusted exports.">

### Exploration and optimization

- **Estimate power, performance and area** with `sipath run gcd8 runs/estimate --explore`. This
  [fast path](docs/flow.md#exploration-mode) stops at global routing with
  typical-corner estimates and skips equivalence and signoff. Inspect
  [each clock's limiting slack and cycle count](docs/benchmarks.md#exploration-mode)
  in `ppa.json`. Frequency estimates account for opposite edges and setup
  multicycle constraints.
- **Improve a layout** with [adaptive placement](docs/flow.md#adaptive-rounds),
  [routing feedback](docs/flow.md#retrying-placement-with-detailed-route-feedback)
  or an [ECO](docs/flow.md#sweeps-and-ecos).
- **Tune a design** with bounded [campaigns](docs/tuning.md), staged
  evaluation, parallel workers and optional [Optuna](plugins/optuna/README.md).
  Inspect the verification scope of the winning trial. A partial flow can win.

<details>
<summary>Compare area and slack across eight GCD8 trials</summary>

![The fastest GCD8 trial also uses the most cell area](docs/diagrams/tuning-tradeoffs.svg)

[Reproduce a trade-off plot](docs/tuning.md#plotting-trade-offs) or
[check a result independently](docs/evaluation.md).

</details>

## SiPath Lab

[SiPath Lab](https://github.com/shalan/sipath-lab) is a separate,
offline companion. Index trusted [experiment exports](docs/tuning.md#exporting-trusted-experiments)
locally, inspect why an earlier setting might apply and seed a new
campaign. SiPath [measures the suggestion again](docs/proposals.md)
against the target design's baseline and policy.

In a [held-out test](https://github.com/shalan/sipath-lab/blob/main/docs/transfer.md),
65% density won a three-point GCD8 study. On UART FIFO it lost 0.321 ns
of setup slack and added 80.08 µm² of cell area against the 55% baseline.
Recording that result lets Lab avoid the same transfer for those goals.

<details>
<summary>See how Lab evaluates a transfer</summary>

![Test one recommendation against the cold UART baseline and record the regression](docs/diagrams/lab-transfer.svg)

</details>

The reference flow, tuning and Lab's local recommendations all work
without an LLM. Agents can already operate SiPath. Lab's own
[agent and algorithm experiments](https://github.com/shalan/sipath-lab/issues/2)
are planned separately.

## Quick start

Try the [Colab tutorial](https://colab.research.google.com/github/shalan/sipath/blob/main/notebooks/sipath_tutorial.ipynb)
or [open a Codespace](https://codespaces.new/shalan/sipath?quickstart=1).
Colab uses OpenROAD 26Q3. The Docker image uses 26Q4, so results can differ.

### Place GCD8 without Docker

The [Python wheel quick start](docs/quickstart.md) runs on Ubuntu 24.04
(x86-64 and Arm64) and macOS 26 (Apple silicon) with Python 3.12.

```bash
git clone https://github.com/shalan/sipath.git
cd sipath
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install '.[quickstart]'
sipath quickstart runs/first --install-pdk
```

`--install-pdk` lets Ciel download the pinned SKY130 release (several GB) if needed.
It reuses a matching installation and refuses to replace a conflicting one.
Omit the flag to work offline with the PDK installed.

Inspect `runs/first/gcd8.placed.def` and `runs/first/summary.json`. The
[three hosts](docs/benchmarks.md#quick-start-on-linux-and-macos) placed
153 cells and reported +6.344 ns setup and +0.322 ns hold at the typical
corner. Choose a fresh output directory to repeat the exercise.

### Set up a local checkout

For routing and signoff, start with Git, Python 3.10 or later and Docker
running on Linux or macOS. If you just placed GCD8 above, stay in the
active environment and start at `python3 -m pip install -e . ciel==2.6.1`.
The [setup guide](docs/pdks-and-runtimes.md#setup) also covers native Linux x86-64.

```bash
git clone https://github.com/shalan/sipath.git
cd sipath
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e . ciel==2.6.1
python3 -m sipath install-pdk
export SIPATH_RUNTIME=docker
docker pull "$(python3 -c 'from sipath.config import Config; print(Config.load().image)')"
python3 -m sipath doctor
```

`doctor` should find the locked tool image and a SKY130A PDK on the host.
See [troubleshooting](docs/troubleshooting.md) if either is missing.
Repeat the `export` in new shells. A different runtime can invalidate
previous checkpoints. `sipath` and `python3 -m sipath` are equivalent.

### Route an eight-bit GCD block

Preview the plan for [GCD8](sipath/examples/gcd8.yaml) at 10 ns, then run it
and render its layout.

```bash
python3 -m sipath run gcd8 runs/gcd8 --plan
python3 -m sipath run gcd8 runs/gcd8
python3 -m sipath report runs/gcd8 --render
```

In a successful GCD8 run, the second command ends with a summary like this.

```text
execution completed; verification PASSED; 1 notes
```

Open [the walkthrough](docs/blog/introducing-sipath.md) alongside
**`runs/gcd8/report.html`**. Compare the setup and hold margins, check
the equivalence method and open `layout.png`. After an interruption,
use `sipath run gcd8 runs/gcd8 --resume`. Use a separate directory
for a new experiment.

### Read the verdict

**Execution** tells you whether the steps finished. **Verification**
tells you what the checks established. An exit code of 0 can accompany
partial verification. Read the report's overall **Verification** line
even when the signoff step passed. GCD8 passed with ten cycles of
bounded RTL equivalence. Behavior beyond that bound remains unproved.

<details>
<summary>Interpret the verdict and find the selected GDS</summary>

| What you see | How to interpret it |
|---|---|
| `PASSED` | The configured verification passed. Read the notes for its scope. GCD8 can pass with ten cycles of bounded equivalence. |
| `COMPLETED` | No verification check ran. Expect this for a run that skips verification. |
| `OMITTED` | Some checks ran, but standard checks are missing or stale. |
| `INCONCLUSIVE` | Evidence is missing or a check could not decide. Inspect the named check before relying on the result. |
| `FAILED` | A required check failed. Follow its report to the failing corner, rule or design element. |

For automation, read `flow__execution__status` and `flow__verification__status`
in `metrics.json`, where the values are in lower case (`passed`). For
`run`, an execution failure or failed verification returns
1. Inconclusive verification, a budget stop or cancellation returns 3.

For a fresh GCD8 run, look in `signoff/0/gcd8.gds`. After a restart,
follow `head` in `graph.json` to the selected signoff attempt and its
`outputs.gds`. [Read the verification policy](docs/signoff.md#the-runs-verdict).

</details>

**Connect an agent** with the included [Claude Code configuration](.mcp.json)
or register `python3 -m sipath mcp` as a stdio server in your client.
Review [tool permissions](docs/agents.md#with-claude-code) first.
Keep `query_checkpoint` on per-call approval because it executes Tcl.

## Coming from LibreLane

SiPath reads **LibreLane Classic JSON or version 3 YAML** for SKY130A HD
embedded blocks. Bring your implementation SDC. Analyze the original
configuration without installing a PDK, then review the report before
exporting. Substitute `config.yaml` for `config.json` if you use YAML.

```sh
sipath import librelane config.json --analyze --report migration.html
sipath import librelane config.json --strict --output design.yaml
```

Review the defaults, warnings and paths in the report. Add
`--resolved runs/bench/resolved.json` if you have a Classic snapshot.
Strict export stops on unresolved settings. Check the exported plan
with `sipath run design.yaml --plan` before implementing the block.

The [3.1 migration guide](docs/classic.md#migrating-31-projects) covers
`{DESIGN_DIR}` and `{PDK}` references, descending macro arrays and
[portable ROM file defines](docs/design-files.md#rtl-data-files).
The [429-entry inventory](docs/classic-3.1.md) distinguishes what the
flow supports from what the importer translates automatically.

In the [GCD8 migration from Classic 3.0.16](docs/gallery.md#librelane-import), all 16 explicit
settings mapped. The report still flagged a 45% estimated Classic density
versus SiPath's 55% default. Under the same layout checks, the Classic run
had 33 slew violations and the imported run had zero. This comparison
covers one block. Recheck timing and physical rules on yours.

<details>
<summary>See the migration steps and the actual comparison report</summary>

![Analyze the Classic configuration, review differences, export YAML and verify](docs/diagrams/librelane.svg)

![GCD8 Classic snapshot and proposed SiPath settings](docs/images/classic-report.png)

[Supported settings and limitations](docs/classic.md) ·
[Start from an ORFS or LibreLane netlist](docs/README.md#coming-from-orfs-or-librelane)

</details>

## The reference flow

With no `flow:` override, RTL starts at synthesis, a netlist at floorplanning
and a routed database at extraction. SiPath adds macro placement when
macros are present, fill when the PDK provides rules and signoff when it
provides a signoff configuration.

<img src="docs/diagrams/flow.svg" width="590" alt="RTL through synthesis, floorplan, macro placement, power, placement, CTS, analog and digital routing, repair, fill, extraction and signoff. Alternative entries start from a netlist or a routed database.">

Each OpenROAD attempt runs in its own process. A custom `flow:` replaces
the default chain. Check the [step prerequisites](docs/flow.md#what-each-step-needs)
and preview your design with `sipath run design.yaml --plan`.

## Features

| Design task | What you can control |
|---|---|
| [Synthesis](docs/synthesis.md) | Try Booth multiplication, alternative adder architectures and [clock gating](docs/synthesis.md#clock-gating). |
| [Timing](docs/flow.md#exploration-mode) | See how half-cycle and multicycle paths affect the suggested period for each clock and which corner limits it. |
| [Macro placement](docs/examples.md#5-hard-macros-comparing-placers) | Fix locations, group banks by shared bus bits or compare seeded search, OpenROAD MPL and CD-LNS. |
| [Pins](docs/pin-placement.md) and [power](docs/pdn-geometry.md) | Place pins, check templates and configure rails, rings and stripes. |
| [Placement and CTS](docs/flow.md#placement-and-cts) | Try densities and inspect timing and congestion before routing. |
| [Routing and repair](docs/digital-routing.md) | Set layer ranges, blockages and net rules. [Retry placement](docs/flow.md#retrying-placement-with-detailed-route-feedback) using detailed routing feedback. |
| [Hierarchy](docs/flow.md#frames-and-hardened-macros) | Harden a block and reuse its views in a [parent design](docs/uart-fifo.md). |
| [Verification](docs/signoff.md) | Inspect DRC, density, LVS, antenna, electrical and timing checks and their scope. |
| [Automation](docs/examples.md#12-an-eco-from-python) | Script ECOs in Python or [drive a search over MCP](docs/agents.md#running-a-tuning-campaign). |

### Synthesis and equivalence

All six ABC recipes met the 10 ns setup target on [GCD8](docs/blog/introducing-sipath.md#which-netlist-goes-to-placement).
SiPath chose a netlist with **19% less cell area** than the fastest mapping.
By default, OpenSTA estimates setup slack at the slow corner. Among
netlists that meet setup, SiPath picks the one with the least cell area.
If all miss, it picks the best slack. In `graph.json`, the synthesis attempt's
`outputs.abc_sweep` lists the alternatives and explains the choice.

SiPath checks the selected netlist against the RTL. The
[equivalence result](docs/synthesis.md) distinguishes an induction proof
from a check over a bounded number of cycles. A timeout is inconclusive
by default.

### SDC and timing signoff

Use a tighter slew target during implementation and the Liberty limits at
signoff. With separate `sdc` and `signoff_sdc` files, SiPath evaluates each
in its own process, saves both applied constraint sets and fails timing
signoff if the clock source ports differ. Set `library_slew: true` to judge
slew by the Liberty limits, since [signoff](docs/signoff.md) otherwise applies
the PDK's own transition limit. A transition override left in the signoff
SDC then fails the check.
[Try the two-file example](docs/blog/introducing-sipath.md#which-constraints-did-signoff-use).

### Design for test with SiFT

The optional [SiFT plugin](https://github.com/shalan/sift-dft) adds design
for test (DFT) to the flow. It replaces flip-flops with scan cells before
placement and stitches chains afterward. At signoff it checks chain integrity,
functional equivalence with test mode off, and shift and capture timing.
It then generates and grades test patterns on the final netlist and
[replays them on the routed design](docs/blog/introducing-sipath.md#can-the-tester-reach-the-logic).

In [SiFT's PicoRV32 experiment](https://github.com/shalan/sift-dft/blob/95e75530c4b1284fabc3a3cef114ce323b21614c/docs/sift.md#results),
two scan channels served 40 compressed chains. Compared with two
uncompressed chains, test time fell from **87.81 ms to 2.85 ms** (about
31× faster) and test data shrank by a factor of 11.3 at the same
**99.98% test coverage**.

<details>
<summary>Follow scan insertion through routed replay</summary>

![SiFT hooks and checks at successive implementation stages](docs/diagrams/dft.svg)

See [the OpenFrame starter](https://github.com/shalan/sift-dft/blob/main/docs/sift.md#an-openframe-chip)
and the plugin's guidance on JTAG, BSDL and at-speed tests.

</details>

### Analog and mixed-signal integration

[MCU8](docs/gallery.md#mcu8) integrates SRAM, an ADC and a DAC. SiPath
reserves space around analog macros, routes sensitive nets ahead of
digital signals and measures coupling after extraction.

| Low reference without protection | With guard spacing and grounded shields |
|---|---|
| ![One teal reference trace](docs/images/layouts/unguarded-reference.png) | ![Ground shields run alongside the reference](docs/images/layouts/mcu8-reference.png) |

The pictures show the same segment. Across the **whole net**, worst
digital coupling fell from **31.07 to 0.09 fF** while total capacitance
rose from **131.19 to 202.61 fF**. The high reference still saw 11.23 fF
of digital coupling. Check the load and isolation on each net.

<details>
<summary>See the routing rules and verification boundary</summary>

![Analog guards, shield wires and extracted coupling checks](docs/diagrams/analog.svg)

Some [physical checks](docs/limits.md) use macro abstracts and LVS checks
their interfaces. Verify analog internals separately. See the
[guard, shield and coupling settings](docs/examples.md#6-analog-nets-guard-shields-coupling-limits).

</details>

## Results

### Choosing between SiPath, ORFS and LibreLane

| Workflow | Configuration and exploration |
|---|---|
| [ORFS](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/20253ba8421cf2d9e57001da128d8b7e37b40468/docs/user/FlowVariables.md) | Set Make variables for the reference flow. [AutoTuner](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/20253ba8421cf2d9e57001da128d8b7e37b40468/docs/user/InstructionsForAutoTuner.md) searches a JSON space with Ray. [Claude Code](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/20253ba8421cf2d9e57001da128d8b7e37b40468/docs/user/ClaudeCode.md) can work inside the container. |
| [LibreLane Classic](https://github.com/librelane/librelane/blob/cacba4a2c0b0c5a4319753752f88ea6276c0a79f/librelane/flows/classic.py) | Run a configured sequence of steps. Use [synthesis exploration](https://github.com/librelane/librelane/blob/cacba4a2c0b0c5a4319753752f88ea6276c0a79f/librelane/flows/synth_explore.py) or write a [custom Python flow](https://github.com/librelane/librelane/blob/cacba4a2c0b0c5a4319753752f88ea6276c0a79f/docs/source/usage/writing_custom_flows.md). |
| [SiPath](docs/flow.md) | The default synthesis step selects a mapping by timing and area. Branch inside a run from YAML, Python or MCP to compare placements after extraction. |

Choose SiPath when you want to postpone a decision until routed evidence
is available. Budget for the extra routing work and checkpoint storage.
If you already have a layout, [evaluate it independently](docs/evaluation.md)
before moving the whole design.

### Does synthesis timing survive placement?

On the ZX16 CPU at 10 ns, SiPath's setup slack went from **+1.068 ns
after mapping** to **−0.369 ns after global placement**. Repair and
legalization brought it to **−0.008 ns**, still short of the target.
On AES, changing placement density alone reversed the order of two
synthesis recipes. The [four-design study](docs/benchmarks.md#synthesis-comparison-with-31-mapping-defaults)
compares timing and cell area before clock tree synthesis. The routed
layouts below come from a separate experiment.

### SiPath, ORFS and LibreLane under one judge

In the recorded SKY130 comparison, only SiPath passed the common layout
checks on GCD8 at 10 ns and AES at 8 ns. At 3.6 ns, **all three AES layouts
missed setup**. SiPath took longer on every workload. On GCD8 it took
51 seconds against 24 for ORFS and 48 for LibreLane.

The judge re-extracts each routed database and streams a fresh GDS.
**The 8 ns SiPath AES layout passed, but the flow exited 3** because RTL
equivalence timed out. The [benchmark report](docs/benchmarks.md#three-flows-one-judge)
separates reconstructed layout checks, delivered GDS and producer verdicts.
These are individual workloads and settings. The GCD8 configuration here
differs from the [Classic import experiment](docs/gallery.md#librelane-import).

<details>
<summary>Compare all nine runs, including timing, area, power, violations and wall time</summary>

<!-- table:flows_readme -->
| design (clock) | flow | common layout judge | flow exit | RTL equivalence | setup WNS tt / ss / ff (ns) | slew / cap / fanout violations | cell area (µm²) | wirelength (µm) | power (mW) | wall (s) | commit |
|---|---|---|---|---|---|---|---|---|---|---|---|
| gcd8 (10 ns) | **SiPath** | **passes** | 0 | bounded (10 cycles) | +6.83 / +3.85 / +7.98 | 0 / 0 / 0 | 1,690 | 3,537 | 0.423 | 51 | b83e083e9b87 |
| gcd8 (10 ns) | ORFS | fails: slew/cap/fanout | 0 | unreported | +7.27 / +4.59 / +8.08 | 38 / 0 / 0 | 1,897 | 4,292 | 0.323 | 24 | b83e083e9b87 |
| gcd8 (10 ns) | LibreLane | fails: slew/cap/fanout | 0 | unreported | +6.61 / +3.37 / +7.78 | 33 / 0 / 0 | 2,308 | 4,098 | 0.439 | 48 | b83e083e9b87 |
| aes (8 ns) | **SiPath** | **passes** | 3 | inconclusive (timeout) | +2.71 / +0.03 / +3.74 | 0 / 0 / 0 | 94,190 | 529,087 | 21.9 | 6,278 | 57c946e51646 |
| aes (8 ns) | ORFS | fails: setup, slew/cap/fanout | 0 | unreported | +2.51 / −1.67 / +3.75 | 3,712 / 1 / 0 | 97,826 | 531,380 | 25.8 | 842 | c44e592202d4 |
| aes (8 ns) | LibreLane | fails: density, setup, slew/cap/fanout | 0 | unreported | +1.82 / −1.81 / +3.29 | 3,508 / 0 / 11 | 115,696 | 596,690 | 29.5 | 4,984 | c44e592202d4 |
| aes (3.6 ns, ORFS's clock) | **SiPath** | fails: setup | 1 | proved by induction | +0.18 / −2.39 / +0.87 | 0 / 0 / 0 | 144,260 | 594,302 | 66.6 | 3,049 | 57c946e51646 |
| aes (3.6 ns, ORFS's clock) | ORFS | fails: setup, slew/cap/fanout | 0 | unreported | −0.31 / −4.01 / +0.77 | 1,449 / 1 / 0 | 116,652 | 577,164 | 65.7 | 834 | b83e083e9b87 |
| aes (3.6 ns, ORFS's clock) | LibreLane | fails: density, setup, slew/cap/fanout | 2 | unreported | −2.01 / −6.31 / −0.44 | 3,580 / 0 / 12 | 115,501 | 595,245 | 65.4 | 933 | b83e083e9b87 |
<!-- /table -->

Each row represents one recorded run. `unreported` means no equivalence
result was recorded. The commit identifies SiPath or the comparison
harness. Wall times are indicative because the machine was shared.
[Source records](bench/results/flows/) · [Comparison script](bench/flow_compare.py)

</details>

### More results

See [SiPath designs run through ORFS](docs/benchmarks.md#sipaths-own-designs-through-orfs),
the [synthesis sweep on `synth_flow` designs](docs/benchmarks.md#synthesis-bench),
[MCU8 analog coupling](docs/benchmarks.md#analog-coupling),
[SRAM8 macro placement](docs/benchmarks.md#macro-placement),
[OpenFrame precheck results](docs/signoff.md#tapeout-precheck) and
[GCD8 exploration time](docs/benchmarks.md#exploration-mode).

## Chip targets and templates

Use `sipath templates` to list starters or `sipath new myproj --template openframe`
to create a SKY130A project.

| Target | Scope |
|---|---|
| SKY130A | Optimize at `tt_nom`, `ss_max` and `ff_min`. Check setup and hold across nine process and interconnect combinations at signoff. |
| IHP SG13G2 | Three timing corners with nominal interconnect, IHP DRC, density and full-device LVS. Use `sipath install-pdk ihp-sg13g2`. |
| Embedded macros | Export parent views with `sipath harden`. The parent judges density. SKY130 defaults to standard-cell LVS and electrical checks at standard-cell pins. |
| [Full die](docs/examples.md#7-a-full-die-with-a-pad-ring) | Custom pad ring on SKY130. The IHP example demonstrates ring generation and closure. |
| [ChipFoundry OpenFrame](docs/examples.md#8-an-openframe-chip-prechecked-with-its-seal-ring) | SKY130A and SKY130B wrapper checks, optional precheck, assembly and optional seal ring. [Pinned sources](sipath/harnesses/sources/SOURCES.txt). |
| Caravel | Experimental wrapper checks only. Power stripes and chip assembly are outside this support. |

Review each design's `flow:` and the [known limits](docs/limits.md)
before using a result for tapeout.

### Example gallery

| [GCD8 macro](docs/gallery.md#gcd8) | [OpenFrame chip](docs/gallery.md#openframe) | [IHP ADD8](docs/gallery.md#ihp) |
|---|---|---|
| [![Routed winning GCD8 layout](docs/images/layouts/previews/gcd8.png)](docs/images/layouts/gcd8.png) | [![Assembled OpenFrame chip](docs/images/layouts/previews/openframe.png)](docs/images/layouts/openframe.png) | [![SG13G2 adder routing](docs/images/layouts/previews/ihp.png)](docs/images/layouts/ihp.png) |
| Selected at extraction | Precheck passed, overall verification omitted | Embedded macro checks passed |

[Browse ten designs](docs/gallery.md) including SRAM8, AES, UART FIFO
and Bambu CRC8, or [try one of 17 recipes](docs/examples.md).

## Plugins

| Plugin | What it adds |
|---|---|
| [SiFT](https://github.com/shalan/sift-dft) | Scan, ATPG, routed pattern replay and the `openframe_sift` starter |
| [SASIC](https://github.com/shalan/SASIC) | Structured-ASIC fabrics on SKY130: a design placed, clocked, repaired and routed on cells that are already there |
| [Bambu](plugins/bambu/README.md) | C-to-RTL synthesis with a CRC-8 example |
| [FABulous](plugins/fabulous/README.md) | Hardened eFPGA tiles, fabric assembly and grid checks |
| [Optuna](plugins/optuna/README.md) | Seeded parameter tuning with feedback from measured trials |
| [SiPath Power](plugins/power/README.md) | Measure average and per-cycle power for a simulated workload on an extracted SKY130A layout and check a peak budget |
| [DFFRAM](plugins/dffram/README.md) | Use [verified SKY130A 128 × 32 and 256 × 32 1RW1R macros](plugins/dffram/README.md#sky130a-1rw1r-parents) or build and import SKY130 HD and IHP SG13G2 RAMs |

Install a plugin in SiPath's Python environment, for example with
`python3 -m pip install -e plugins/bambu`. Plugins load automatically.
Use `sipath plugins` to see which ones can contribute checks.

## EDA tools

The [Docker image](docs/pdks-and-runtimes.md#the-sipath-tools-image)
supports Linux AMD64 and ARM64. The [toolchain lock](sipath/toolchain.json)
pins the image digest and PDK revision. Use `sipath doctor` to inspect
the runtime and `sipath toolchain --check` to compare versions.

Native Linux uses a separate locked ORFS toolset. Magic, Netgen and
precheck still require Docker. Use `sipath setup-placer` for the optional
CD-LNS placer and its CPU PyTorch environment.

<details>
<summary>Tool versions in the qualified SiPath image</summary>

| tool | version | what SiPath uses it for |
|---|---|---|
| [OpenROAD](https://github.com/The-OpenROAD-Project/OpenROAD) (OpenSTA, OpenRCX, PDNSim, RePlAce, TritonCTS, FastRoute, TritonRoute, Resizer, ICeWall) | 26Q4-2853-g93e80ffb10 | floorplan to extraction in live sessions, timing at synthesis and nine-corner signoff STA, antenna checks, heatmaps, layout pictures |
| [Yosys](https://github.com/YosysHQ/yosys) with ABC and slang | 0.68+ | synthesis and the ABC recipe sweep, SystemVerilog through slang, lint, equivalence (induction, bounded) |
| [Verilator](https://github.com/verilator/verilator), [Icarus Verilog](https://github.com/steveicarus/iverilog) | 5.032, 12.0 | RTL lint (`--lint-only -Wall`), simulation in tests |
| [KLayout](https://github.com/KLayout/klayout) | 0.30.13 | GDS stream-out, DRC, density, standard-cell and full-device LVS, XOR, seal ring, chip check |
| [Magic](https://github.com/RTimothyEdwards/magic) | 8.3.685 | chip assembly into a frame (`integrate`), optional Magic DRC and XOR |
| [cf-precheck](https://pypi.org/project/cf-precheck/), with [Netgen](https://github.com/RTimothyEdwards/netgen) and [CVC](https://github.com/d-m-bailey/cvc) | 1.3.7 (Netgen 1.5.325, CVC 1.1.7) | ChipFoundry's tapeout checks on harness designs including LVS (Netgen), OEB and ERC (CVC), XOR, DRC |
| [Quaigh](https://github.com/Coloquinte/quaigh) | 0.0.6 | ATPG and fault simulation for the [SiFT](https://github.com/shalan/sift-dft) DFT plugin |

</details>

## Documentation

[Documentation by task](docs/README.md) · [Parameter reference](docs/reference.md) ·
[Return to an old run](docs/README.md#returning-to-an-old-run) ·
[Known limits](docs/limits.md) · [Testing and CI](docs/testing.md)

## Repository

Find the [Python package](sipath/), [plugins](plugins/), [benchmarks](bench/),
[CI scripts](scripts/) and [Docker builds](docker/). See the [project history](PLAN.md),
[release notes](CHANGELOG.md) and [open issues](https://github.com/shalan/sipath/issues)
for current development. Include the toolchain and run verdict when reporting a problem.

## License

SiPath uses the [Apache License 2.0](LICENSE). Third-party files retain their own terms.

- `sipath/pdks/sky130/sky130_stdcell.lvs` derives from OpenROAD-flow-scripts (BSD 3-Clause).
- `sipath/klayout/stream.py` follows ORFS `def2stream.py` (BSD 3-Clause).
- [ChipFoundry IP views](sipath/examples/inputs/chipfoundry/SOURCES.txt) retain the vendors' licenses.
- The CD-LNS macro placer and the challenge's `Benchmark` under [third_party](sipath/third_party/) are unchanged and licensed under Apache-2.0. See the [provenance](sipath/third_party/README.md).
