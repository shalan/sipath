<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/sipath-logo-dark.svg">
    <img src="docs/logo/sipath-logo.svg" alt="SiPath" width="420">
  </picture>
</p>

# SiPath — an open-source RTL-to-GDS flow

[![unit](https://github.com/shalan/sipath/actions/workflows/unit.yml/badge.svg)](https://github.com/shalan/sipath/actions/workflows/unit.yml)
[![live](https://github.com/shalan/sipath/actions/workflows/live.yml/badge.svg)](https://github.com/shalan/sipath/actions/workflows/live.yml)
[![Open the tutorial in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/shalan/sipath/blob/main/notebooks/sipath_tutorial.ipynb)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/shalan/sipath?quickstart=1)

SiPath takes Verilog, SystemVerilog or a netlist through physical design
with Yosys, OpenROAD and KLayout. Describe your design in YAML and run it
from the command line, Python or an [AI agent over MCP](docs/agents.md).
The reference flow streams GDS during signoff on a supported PDK.
Exploration stops at global routing. Custom flows choose their own checks.

**Which placement should you keep?** SiPath can carry several candidates
through routing and extraction, compare their timing, then sign off the
winner. The run records each attempt, its input fingerprints, its parent and
its metrics. You can trace the final layout back to the choices that produced it.

[Quick start](#quick-start) · [Reference flow](#the-reference-flow) ·
[Results](#results) · [Examples](docs/examples.md) ·
[Documentation](#documentation) · [Known limits](docs/limits.md)

## Quick start

Try the [tutorial in Colab](https://colab.research.google.com/github/shalan/sipath/blob/main/notebooks/sipath_tutorial.ipynb)
or [open a Codespace](https://codespaces.new/shalan/sipath?quickstart=1).
Colab uses older tools (OpenROAD 26Q3) than the Docker image (26Q4), so its
numbers can differ from those shown here. For a local run, start with Python 3.10 or later, Git and a running Docker
engine on macOS or Linux. The [setup guide](docs/pdks-and-runtimes.md#setup)
also covers native Linux x86-64.

### Set up a local checkout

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

The PDK installs on the host. Docker supplies the EDA tools. Check that
`doctor` finds the locked image and the SKY130A PDK before continuing. If
it reports a problem, see [Troubleshooting](docs/troubleshooting.md).

The `export` lasts for this shell only. In a new one, SiPath would use an
`openroad` on your `PATH` before Docker, and other tools make `--resume` run
every step again. To set it each time you activate the environment:

```bash
echo 'export SIPATH_RUNTIME=docker' >> .venv/bin/activate
```

`sipath` and `python3 -m sipath` are the same command.

### Route an eight-bit GCD block

[The design](sipath/examples/gcd8.yaml) uses a 10 ns clock. Preview the
plan, run it, then render the result.

```bash
python3 -m sipath run gcd8 runs/gcd8 --plan
python3 -m sipath run gcd8 runs/gcd8
python3 -m sipath report runs/gcd8 --render
```

The recorded run took [51 seconds](bench/results/flows/gcd8/default/sipath.0/record.json)
with 12 cores. A successful run ends with this line:

```text
execution completed; verification PASSED; 1 notes
```

<a href="docs/blog/introducing-sipath.md"><img src="docs/blog/gcd8-routed.png" width="255" align="right" alt="Routed GCD8 block on SKY130A"></a>

Open **`runs/gcd8/report.html`**. Look for the verification verdict, the
equivalence method and the setup and hold slacks. The [illustrated walkthrough](docs/blog/introducing-sipath.md)
explains the layout shown here.

- `layout.png` shows the routed block.
- `metrics.json` and `metrics.csv` expose measurements and status to scripts.
- `graph.json` records the attempts. Follow `head` to the selected result.
  If the run directory was empty, the GDS is `signoff/0/gcd8.gds`. After
  `--resume` or `--fresh`, use the selected signoff attempt's `outputs.gds`.

To continue after an interruption, run `sipath run gcd8 runs/gcd8 --resume`.
Use a new work directory for a separate experiment. Use `--fresh` only
when you intend to start over.

<br clear="right">

### Read the verdict

**Execution** tells you whether the steps finished. **Verification** tells
you what the checks established. An exit code of 0 can also accompany
partial verification. In the report, the **Verification** line is the
verdict. The **Signoff: PASS** heading further down covers only the checks
of the signoff step, so the two can differ.

| What you see | How to interpret it |
|---|---|
| `PASSED` | The configured verification passed. Read the notes for its scope. GCD8 can pass with ten cycles of bounded equivalence. |
| `COMPLETED` | No verification check ran. This is expected for the exploration example below. |
| `OMITTED` | Some checks ran, but standard checks are missing or stale. |
| `INCONCLUSIVE` | Evidence is missing or a check could not decide. Inspect the named check before relying on the result. |
| `FAILED` | A required check failed. Follow its report to the failing corner, rule or design element. |

For automation, read `flow__execution__status` and `flow__verification__status`
in `metrics.json`, where the values are in lower case (`passed`). For
`run`, an execution failure or failed verification returns
1. Inconclusive verification, a budget stop or cancellation returns 3.
See [verdict details](docs/signoff.md#the-runs-verdict).

Check the equivalence detail in the report. A bounded pass covers only
the stated cycles or samples from reset. Induction can prove equivalence
under the [stated assumptions](docs/synthesis.md). A timeout without a
decisive result is inconclusive by default.

## Why SiPath

**Try a second placement without losing the first.** The
[route-aware GCD8 example](sipath/examples/gcd8_macro_route_search.yaml)
compares the default placement with densities 0.50 and 0.70. It keeps the
best two placements plus the baseline if needed, routes the retained
branches, and selects by extracted setup slack. Only the winner continues
to signoff and reusable macro views.

```bash
python3 -m sipath run gcd8_macro_route_search runs/gcd8-search --plan
python3 -m sipath run gcd8_macro_route_search runs/gcd8-search
```

Open `runs/gcd8-search/graph.json` and compare the scores in `decisions`.
Follow each candidate's `parent` links back to placement. The baseline can win.
[Recipe 17](docs/examples.md#17-route-aware-search-an-openframe-wrapper-and-a-reusable-macro)
shows how to interpret the experiment and repeat it on OpenFrame.

**Need an early estimate?** Run `sipath run gcd8 runs/estimate --explore`.
It estimates power, performance and area at the typical corner using global
routing. It skips equivalence, detailed routing, extraction and signoff.
[Explore mode](docs/flow.md#exploration-mode) explains the suggested clock.

## The reference flow

A design with no `flow:` uses the default chain. RTL starts at synthesis,
a netlist starts at floorplanning, and an existing routed database starts
at extraction. A custom flow replaces the chain and must satisfy each
step's [prerequisites](docs/flow.md#what-each-step-needs).

<img src="docs/diagrams/flow.svg" width="100%" alt="SiPath's flow: a design file, the Python API or an AI agent over MCP drives an attempt graph. The reference chain runs synth, floorplan, macros, physical, place, cts, then route_analog, route_digital, route_repair, fill, extract and signoff. Inside every step, variants run as attempts in parallel, a score selects one and the next step continues from it; others are kept as branches or rejected. Placement can run adaptive rounds, a failed repair patch is retried with a full re-route, and ECOs patch the signed-off result. A run gives its verdict, the layout and reports, hardened views and, for harness designs, precheck and chip integration.">

SiPath adds macro placement when the design contains macros, fill when
the PDK supplies fill rules, and signoff when the PDK supplies a signoff
configuration. Each OpenROAD attempt has its own process. Tool steps such
as synthesis and chip assembly invoke their own tools.

| Target | Implementation and verification scope |
|---|---|
| SKY130A with the locked PDK | Optimize at `tt_nom`, `ss_max` and `ff_min`. Check setup and hold at nine process and interconnect combinations during signoff. |
| IHP SG13G2 | Check three timing corners with nominal interconnect. Use the IHP decks for DRC, density and full-device LVS. Install with `sipath install-pdk ihp-sg13g2`. |
| Embedded macros | Report density for the parent design to judge. SKY130 uses standard-cell LVS by default. Electrical checks default to standard-cell pins. |

The [signoff guide](docs/signoff.md) covers the required checks and
optional decks. Review the [known limits](docs/limits.md) before using a
result for tapeout.

## Results

### SiPath, ORFS and LibreLane under one judge

On the recorded SKY130 workloads, only SiPath passed the common layout
checks on GCD8 at 10 ns and AES at 8 ns. At 3.6 ns, all three AES layouts
missed setup. SiPath took longer than both other flows on all three workloads.

The judge re-extracts each routed database and streams a fresh GDS.
**The 8 ns AES layout passed, while SiPath exited 3** because RTL
equivalence timed out. The [benchmark report](docs/benchmarks.md#three-flows-one-judge)
separates the delivered GDS, reconstructed layout, and producer verdict.
It also records tool versions, machine load and reruns.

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

## Features

| Goal | Where to start |
|---|---|
| Tune implementation parameters | [Campaigns, objectives and resume](docs/tuning.md) |
| Choose a synthesis strategy and interpret equivalence | [Synthesis and proof methods](docs/synthesis.md) |
| Compare placements, inspect congestion or make an ECO | [Heatmaps](docs/flow.md#heatmaps), [adaptive rounds](docs/flow.md#adaptive-rounds), [sweeps and ECOs](docs/flow.md#sweeps-and-ecos) |
| Place hard macros and route sensitive analog nets | [Macro placement](docs/examples.md#5-hard-macros-comparing-placers), [analog routing and shields](docs/examples.md#6-analog-nets-guard-shields-coupling-limits) |
| Build a chip with a custom pad ring | [MCU8 full-die example](docs/examples.md#7-a-full-die-with-a-pad-ring) |
| Harden a block for a parent design | [GCD8 pair](docs/examples.md#9-hardened-macros-in-a-parent-design), [UART with FIFOs](docs/uart-fifo.md) |
| Automate a placement experiment | [MCP walkthrough](docs/agents.md), [Python example](docs/examples.md#12-an-eco-from-python) |

## Chip targets and templates

`sipath templates` lists the installed starters. Use `sipath new myproj --template openframe`
to generate a project.

| Target | Scope |
|---|---|
| [ChipFoundry OpenFrame](docs/examples.md#8-an-openframe-chip-prechecked-with-its-seal-ring) | SKY130A and SKY130B wrapper checks, optional ChipFoundry precheck, chip assembly and optional seal ring. The built-in template targets SKY130A. |
| Caravel | Experimental wrapper checks only. Power stripes and chip assembly are outside this support. |
| Full die | SKY130 includes a signed-off pad-ring example. The IHP example demonstrates ring generation and closure. |
| Macro | SKY130 and IHP blocks. `sipath harden` exports views for a parent design. |

The [OpenFrame source inventory](sipath/harnesses/sources/SOURCES.txt)
lists the pinned files. The default [precheck](docs/signoff.md#tapeout-precheck)
covers 12 checks, with Magic DRC optional. See each design's `flow:` for
the checks it actually runs.

## Plugins

| Plugin | What it adds |
|---|---|
| [SiFT](https://github.com/shalan/sift-dft) | Scan, ATPG, routed pattern replay and the `openframe_sift` starter |
| [Bambu](plugins/bambu/README.md) | C-to-RTL synthesis with a CRC-8 example |
| [FABulous](plugins/fabulous/README.md) | Hardened eFPGA tiles, fabric assembly and grid checks |
| [Optuna](plugins/optuna/README.md) | Seeded parameter tuning with feedback from measured trials |
| [DFFRAM](plugins/dffram/README.md) | Build or import 1RW and 1RW1R RAMs for SKY130 HD and IHP SG13G2 |

Install a plugin into the same Python environment as SiPath, for example
`python3 -m pip install -e plugins/bambu`. Installed plugins load automatically.
Use `sipath plugins` to inspect registrations. When switching revisions,
check for older installed plugins that may still contribute signoff checks.

[SiPath CI](docs/testing.md#ci-github-actions) runs unit tests for Bambu,
FABulous and DFFRAM on every PR and physical design tests for Bambu and
FABulous nightly. [SiFT’s own CI](https://github.com/shalan/sift-dft/blob/main/.github/workflows/unit.yml)
tests against SiPath’s `main` branch.

## EDA tools

The qualified [SiPath Docker image](docs/pdks-and-runtimes.md#the-sipath-tools-image)
ships the EDA binaries for Linux AMD64 and ARM64. SiPath pins the image
by digest and the PDK release by commit in [the toolchain lock](sipath/toolchain.json).
Use `sipath doctor` to see the selected runtime and `sipath toolchain --check`
to compare installed versions.

The native Linux installer uses the separate locked ORFS toolset. Magic,
Netgen and precheck still require Docker. The optional CD-LNS placer uses
a separate Python environment with CPU PyTorch, set up by `sipath setup-placer`.

<details>
<summary>Tool versions in the qualified SiPath image</summary>

| tool | version | what SiPath uses it for |
|---|---|---|
| [OpenROAD](https://github.com/The-OpenROAD-Project/OpenROAD) (OpenSTA, OpenRCX, PDNSim, RePlAce, TritonCTS, FastRoute, TritonRoute, Resizer, ICeWall) | 26Q4-2853-g93e80ffb10 | floorplan to extraction in live sessions; timing at synthesis and nine-corner signoff STA; antenna checks; heatmaps; layout pictures |
| [Yosys](https://github.com/YosysHQ/yosys) with ABC and slang | 0.68+ | synthesis and the ABC recipe sweep, SystemVerilog through slang, lint, equivalence (induction, bounded) |
| [Verilator](https://github.com/verilator/verilator), [Icarus Verilog](https://github.com/steveicarus/iverilog) | 5.032, 12.0 | RTL lint (`--lint-only -Wall`); simulation in tests |
| [KLayout](https://github.com/KLayout/klayout) | 0.30.13 | GDS stream-out, DRC, density, standard-cell and full-device LVS, XOR, seal ring, chip check |
| [Magic](https://github.com/RTimothyEdwards/magic) | 8.3.685 | chip assembly into a frame (`integrate`); optional Magic DRC and XOR |
| [cf-precheck](https://pypi.org/project/cf-precheck/), with [Netgen](https://github.com/RTimothyEdwards/netgen) and [CVC](https://github.com/d-m-bailey/cvc) | 1.3.7 (Netgen 1.5.325, CVC 1.1.7) | ChipFoundry's tapeout precheck on harness designs: LVS (Netgen), OEB and ERC (CVC), XOR, DRC |
| [Quaigh](https://github.com/Coloquinte/quaigh) | 0.0.6 | ATPG and fault simulation for the [SiFT](https://github.com/shalan/sift-dft) DFT plugin |

</details>

## Documentation

Run `python3 -m sipath --help` for the full command list. Use
`sipath run <design> --plan` to preview the steps and resource budget.

The [documentation index](docs/README.md) lists every guide by task. It also
covers [moving from ORFS or LibreLane](docs/README.md#coming-from-orfs-or-librelane)
and [returning to an old run](docs/README.md#returning-to-an-old-run).

## Repository

The [Python package](sipath/) contains the scheduler, steps and examples.
[Plugins](plugins/), [benchmarks](bench/), [CI scripts](scripts/) and
[Docker builds](docker/) live alongside it. See the
[project history](PLAN.md) and the [issue tracker](https://github.com/shalan/sipath/issues).

## License

SiPath is licensed under the [Apache License 2.0](LICENSE). Third-party files keep their own terms:
- `sipath/pdks/sky130/sky130_stdcell.lvs` derives from OpenROAD-flow-scripts (BSD 3-Clause);
- `sipath/klayout/stream.py` follows ORFS `def2stream.py` (BSD 3-Clause);
- the ChipFoundry IP views under `sipath/examples/inputs/chipfoundry/` keep their vendors'
  licenses, as listed in `SOURCES.txt`;
- the CD-LNS macro placer and the challenge's `Benchmark` under `sipath/third_party/`
  (Apache-2.0, unchanged; provenance in its `README.md`).
