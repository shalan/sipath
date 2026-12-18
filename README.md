<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo/sipath-logo-dark.svg">
    <img src="docs/logo/sipath-logo.svg" alt="SiPath" width="420">
  </picture>
</p>

# SiPath — the path to silicon, steered by AI

[![unit](https://github.com/shalan/sipath/actions/workflows/unit.yml/badge.svg)](https://github.com/shalan/sipath/actions/workflows/unit.yml)
[![live](https://github.com/shalan/sipath/actions/workflows/live.yml/badge.svg)](https://github.com/shalan/sipath/actions/workflows/live.yml)
[![Open the tutorial in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/shalan/sipath/blob/main/notebooks/sipath_tutorial.ipynb)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/shalan/sipath?quickstart=1)

**SiPath is the open-source RTL-to-GDS flow that signs off.** Give it RTL (or
a netlist) and a short YAML design file. It returns a routed, extracted layout
and a GDS that passed timing on all nine corners, DRC, LVS, antennas, metal
density and the slew, capacitance and fanout limits. If any of those checks
fails, the run fails and says which one. It runs OpenROAD, Yosys, KLayout,
Magic and Netgen from images locked by digest, on Sky130. IHP SG13G2 support
is newer: runs use the PDK's own signoff decks, and a top-level die meets the
density rules only with free area around its core
([known limits](docs/limits.md)).

**SiPath passed the common layout checks on gcd8 and 8 ns AES.**
SiPath, OpenROAD-flow-scripts (ORFS) and LibreLane received the same RTL,
constraints and CPU budget. The judge used SiPath extraction and signoff
on each routed database, including a fresh GDS stream and nine timing
corners. The originating flow's exit code and RTL equivalence result are
reported separately. The 8 ns AES layout passed while SiPath exited 3
because its equivalence check timed out. No layout passed at 3.6 ns.

The table shows one recorded run per row. “Unreported” means the record
contains no equivalence result. See [Results](#results) for the treatment
of the original GDS, run times and repeat counts.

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

## Why SiPath

- **Signoff decides the result.** Every run ends in nine-corner STA, DRC
  and density, LVS, antenna checks and design-rule limits, and any failed
  required check fails the run. SiPath repairs timing at every corner, not
  only the typical one. This is why its layouts are the ones that pass in
  the table above.
- **It searches.** A step can run several variants in parallel. A score
  chooses the attempt that the next step continues from, and the run keeps
  every attempt. Adaptive rounds turn a placement's hotspots into the next
  attempts. Explore mode gives a first PPA estimate and a suggested clock in
  about 20 seconds (gcd8).
- **Built for AI agents.** Through its MCP server, an agent works with the
  same runs a person does: it opens runs, launches sweeps, reads metrics,
  heatmaps and pictures, and runs ECOs that are checked for equivalence.
- **Whole chips, not only blocks.**
  - Pad rings generated from rules.
  - Hard macros placed by random search, OpenROAD's mpl or the CD-LNS placer.
  - Analog nets routed first, with guards and shields: digital coupling on
    mcu8's `vref_lo` falls from 31.2 fF to 0.09 fF.
  - OpenFrame chips assembled and passed through ChipFoundry's own tapeout
    precheck (12 of 12 checks).
- **Synthesis is formally checked.** An equivalence check proves the netlist
  matches the RTL, or the run says it could not: its verification is then
  inconclusive, never passed. For aes at 3.6 ns the proof is an induction from
  reset over all 562 registers and outputs.
- **Every run can be repeated.**
  - Tool images are pinned by digest and open_pdks by commit, qualified on
    amd64 and arm64.
  - Every benchmark row is a record: SiPath commit, image digest, hashes of
    the inputs, the machine and its load.
- **Plugins extend it.** [SiFT](https://github.com/shalan/sift-dft) adds design for test.
  [Bambu](plugins/bambu/README.md) adds high-level synthesis from C,
  [FABulous](plugins/fabulous/README.md) eFPGA fabrics and
  [DFFRAM](plugins/dffram/README.md) standard-cell RAMs. Your own steps,
  scores and checks plug in the same way.

## Contents

[Quick start](#quick-start) · [Results](#results) · [Features](#features) ·
[The reference flow](#the-reference-flow) · [EDA tools](#eda-tools) ·
[Chip targets and templates](#chip-targets-and-templates) · [Plugins](#plugins) ·
[Documentation](#documentation) · [Repository](#repository) · [License](#license)

## Quick start

Follow an eight-bit circuit from RTL to a routed layout in [Introducing SiPath](docs/blog/introducing-sipath.md).

To try it without installing anything, open the
[tutorial notebook](notebooks/sipath_tutorial.ipynb) in Colab or Codespaces
(the badges above): it runs the example flows (the full mcu8 and OpenFrame runs,
an hour each, are left commented out).

SiPath needs Python 3.10+ and either Docker or, on Linux x86_64,
`python3 -m sipath install-tools`, which unpacks the locked image's OpenROAD,
Yosys and KLayout; runs then use those without Docker (`runtime: auto`;
`SIPATH_RUNTIME=docker` keeps the image; an `openroad` already on `PATH`, or
`$SIPATH_OPENROAD`, comes first). The tool images and the open_pdks release
are locked in `sipath/toolchain.json`.

```bash
python3 -m pip install -e . ciel               # the sipath package and console script; ciel installs PDKs
python3 -m sipath install-pdk                  # the locked open_pdks release (sky130) through ciel
docker pull "$(python3 -c 'from sipath.config import Config; print(Config.load().image)')"
                                               # or, on Linux x86_64 without Docker: python3 -m sipath install-tools
python3 -m sipath doctor                       # ready? what a run would use, and the fix for anything missing
```

One setup path per runtime (macOS with Docker, Linux native, Colab), with the
Magic and precheck images, is in [PDKs and runtimes](docs/pdks-and-runtimes.md#setup).

Run a design (more in [example flows](docs/examples.md)):

```bash
python3 -m sipath run sipath/examples/gcd8.yaml               # RTL to signoff (soft macro, sky130A)
python3 -m sipath run sipath/examples/gcd8.yaml runs/x --explore   # first-cut PPA in under a minute
python3 -m sipath run mcu8                                     # a die: pad ring, hard macros, analog
python3 -m sipath run mcu8 runs/mcu8 --resume                  # continue an interrupted run (--fresh: start over)
python3 -m sipath report runs/gcd8 --render                    # the run's report page
```

`run` exits 0 when no required check failed, 1 when the run or a required
check failed, 3 when a check is inconclusive or a budget or cancel stopped it;
a workdir that already holds a run needs `--resume` or `--fresh`.

To start with a C function, the [Bambu HLS plugin](plugins/bambu/README.md) compiles a CRC-8 accelerator
and feeds its generated Verilog into the SKY130 reference flow.

Other commands:

| command | what it does |
|---|---|
| `sipath doctor` | is this machine ready, what a run would use, and the fix for anything missing |
| `sipath run <design> --plan` | what a run would do before it runs: attempts, how many at once, threads, budgets |
| `sipath pdks`, `sipath templates` | PDK descriptions; design templates (`sipath new <dir> --template openframe`) |
| `sipath harden <design> <dir>` | a design's hardened-macro views (LEF, Liberty, GDS, SPEF) |
| `sipath install-tools [dir]` | the locked ORFS image's tools without Docker (Linux x86_64, glibc 2.35+: Colab, Ubuntu 22.04+) |
| `sipath setup-placer` | the Python with CPU PyTorch for the CD-LNS macro placer |
| `sipath render <run> [step]`, `sipath draw` | OpenROAD's layout picture, or a schematic SVG, of a step's checkpoint (`all`: every step); `sipath run ... --snapshots` draws one after every step |
| `sipath lvs <gds> <top> <spice> --pdk <name>` | full-device LVS of a layout with the PDK's own deck |
| `sipath limits <run> <design>` | a run against its regression limits |
| `sipath validate`, `sipath docs`, `sipath schema` | check the shipped examples (your own file: `sipath run <file> --plan`); regenerate the reference; JSON Schema |
| `sipath qualify --image <ref> [--platform linux/arm64] [--suite quick\|full]` | judge a tools image: the locked tool versions, then live designs through the flow ([testing](docs/testing.md#qualifying-a-tools-image)) |
| `docker build ... docker/magic`, then `docker build ... docker/precheck` | only on a platform without a qualified SiPath tools image (which carries them): the Magic image, then the precheck image built on it (ChipFoundry's cf-precheck, Netgen, CVC); the commands are in [PDKs and runtimes](docs/pdks-and-runtimes.md#setup) |
| `sipath mcp` | the MCP server, on stdio |
| `python3 -m unittest sipath.tests.test_unit` | unit tests (no tools, seconds) |
| `python3 -m sipath.tests.run_live -j 4` | live tests: real runs, in parallel |
| `scripts/ci_local.sh [unit\|live\|all]` | the GitHub Actions checks on this machine ([testing](docs/testing.md#ci-on-this-machine)) |
| `python3 bench/orfs_compare.py gcd aes`, `python3 bench/repeat_compare.py aes` | the benchmark against OpenROAD-flow-scripts: ORFS's run and one SiPath run; SiPath's repeated runs (the tables' SiPath rows) |
| `python3 bench/flow_compare.py bench/workloads/aes/workload.yaml` | SiPath, ORFS and LibreLane on the same inputs and budget, every layout judged by the same signoff ([benchmarks](docs/benchmarks.md#three-flows-one-judge)) |

## Results

### SiPath, ORFS and LibreLane under one judge

`python3 bench/flow_compare.py WORKLOAD` gives the three flows the same inputs:

- the same RTL and SDC;
- the same core utilization and margin;
- the same top routing layer and power-grid style;
- the same Docker CPU, memory and time budget.

The common judge reads each producer's database and netlist, runs extraction
and streams its own GDS. A pass applies to that reconstructed layout. The
judge evaluates all of the following conditions.

- no KLayout DRC errors, and metal density within the limits;
- an LVS match (KLayout or Netgen);
- no antenna violations;
- setup and hold met on all nine corners;
- no slew, capacitance or fanout violations;
- full parasitic annotation and every endpoint constrained.

Each row of the table at the top is one run. Its record in
`bench/results/flows/` holds:

- the commit, image digests, tool versions and open_pdks release;
- hashes of the inputs and outputs;
- the machine and its load;
- the judge's report.

The table is generated from those records (`python3 bench/tables.py`), and a
unit test fails when the table and the records disagree. The commit column
shows the SiPath code that ran; on ORFS and LibreLane rows, that is the
benchmark harness. A `*` means the run had uncommitted changes. Wall times come
from an Apple-silicon Mac (native arm64 images) shared with other jobs, so they
are only indicative.

What the table shows:

- **Only SiPath passed the layout checks on gcd8 and 8 ns AES.**
  - On gcd8, ORFS and LibreLane failed only on slew violations at the slow
    corner, because they repair design rules at the typical corner only.
  - On aes at 8 ns, SiPath met setup and hold on all nine corners with no
    design-rule violation, with 0.03 ns to spare at the slow corner. ORFS
    missed it by 1.7 ns and LibreLane by 1.8 ns.
- **SiPath's layouts were also the smallest.** On aes at 8 ns, SiPath's cell
  area was 4% below ORFS's and 19% below LibreLane's, with the least
  wirelength and power of the three. On gcd8, its cell area was 11% below
  ORFS's and 27% below LibreLane's, with the least wirelength.
- **At ORFS's own 3.6 ns clock, no flow passed, and SiPath came closest.**
  SiPath met timing at the typical and fast corners and missed the slow corner
  by 2.39 ns. ORFS missed by 4.01 ns and LibreLane by 6.31 ns, with 1,449 and
  3,580 slew violations; SiPath had none. That margin cost 24% more cell
  area.
- **SiPath reports the same numbers as the judge.** SiPath's own signoff and
  the judge give the same slack to the last digit. ORFS reports the typical
  corner only.
- **SiPath took more wall time.** SiPath took longer than ORFS and
  LibreLane on every workload in the table. Its wall time includes its own
  signoff, repair at every corner and the equivalence check. Its aes runs
  shared the machine with other jobs (one-minute load up to 32 on 18 cores at
  the start or end of a run): an earlier aes run at 8 ns took 2,134 s at a
  load of 2 to 5. A first run at 8 ns in this
  set failed, with post-route repair stopped by its one-hour limit; the row is
  its rerun ([benchmarks](docs/benchmarks.md#three-flows-one-judge)).
- **One error was outside these numbers.** ORFS's delivered aes GDS had 18
  KLayout DRC errors (23 at 8 ns), all `m3.6`. The judge checks a GDS it writes
  itself from each flow's database, and that copy is clean
  ([#113](https://github.com/shalan/sipath/issues/113)).

The method and every finding are in
[benchmarks](docs/benchmarks.md#three-flows-one-judge).

### More results

| benchmark | result |
|---|---|
| SiPath's designs through ORFS (gcd8, dp8, dp8_hs, ihp_add8) | timing met in both flows; SiPath 2–18% less cell area |
| Synthesis, shalan/synth_flow's 16 designs | 12 meet timing with the defaults, 13 with the front-end sweep (synth_flow before repair: 6) |
| Analog coupling, mcu8 `vref_lo` | 31.2 fF from a digital net → 0.09 fF with the guard and shields; signoff clean |
| Macro placement, sram8 (eight SRAMs) | random search beats CD-LNS on the quick placement's HPWL and global-route overflow (574k vs 628k µm, 7 vs 39; HPWL, not routed wirelength) |
| ChipFoundry precheck, OpenFrame example | 12 of 12 checks pass (LVS with Netgen, OEB with CVC, XOR, KLayout DRC); Magic DRC optional |
| Explore mode, gcd8 | 20 s from RTL to a PPA first cut and a suggested clock (2026-10-19, amd64 image under Rosetta) |

Every table, its method and its date are in [benchmarks](docs/benchmarks.md).
What SiPath does not do yet is in [known limits](docs/limits.md).

## Features

| area | what SiPath does |
|---|---|
| **Inputs** | Design files checked against a schema before anything runs; typed step parameters (variant > design > PDK > default); PDKs as data; images locked by digest and the open_pdks release by commit; plugins, and steps named by import path ([design files](docs/design-files.md)) |
| **Synthesis** | Verilog or SystemVerilog (slang), linted by Yosys (and Verilator when found); ABC with 20 recipes (18 measured in synth_flow) at the slow corner, the netlist picked by least area meeting timing; Booth and prefix-adder variants; optional clock gating (Yosys `clockgate`); RTL-to-netlist equivalence, by induction then bounded ([synthesis](docs/synthesis.md)) |
| **Floorplan and chip** | Soft macro (from a DEF, a die box or a utilization) or full die with a pad ring generated from rules; the OpenFrame harness with the wrapper checked pin by pin, assembled into the frame's chip (optional seal ring); Caravel's wrapper checks only (experimental: no chip assembly, its power stripes not verified) |
| **Hard macros** | Fixed, or placed by a random search with orientation search, OpenROAD's mpl, or the CD-LNS placer from the Macro Placement Challenge 2026; halo, channel, pin-clearance and analog-guard rules; scored by a quick place and route |
| **Power** | Power grid (rings, straps scaled to the design), straps to supply pins the grid cannot reach, 3.3 V analog supplies routed with a wide rule; grid and IR checks |
| **Placement and CTS** | Timing- and routability-driven placement; fences, clusters and structured datapaths (column, array, bit-slice) kept intact through sizing; cells and nets frozen by `dont_touch`; clock gates (AND gates, integrated clock gates) and ring oscillators through CTS |
| **Analog nets** | Routed first with a non-default rule and frozen; guarded against later digital wiring; optional grounded shields and adjacent-layer keep-away; coupling to digital nets reported and bounded |
| **Routing and repair** | Digital routing with repair and antenna loops; post-route timing repair on extracted parasitics that re-routes only the changed nets (a full re-route, in a fresh attempt, when a patch fails); metal fill ([flow](docs/flow.md)) |
| **Signoff** | KLayout DRC and density, standard-cell LVS, antennas, nine-corner STA (combinational loops fail it unless cut at named pins or declared intended), harness conformance; opt-in Magic DRC, XOR, full-device LVS and Netgen LVS; every check also a step of its own; every run states its execution and verification status apart, with what was not checked ([signoff](docs/signoff.md)) |
| **Tapeout precheck** | ChipFoundry's own precheck (cf-precheck, pinned) on a signed-off OpenFrame design: the project exported in its layout, run in a pinned image with Magic, Netgen and CVC, its results per check ([signoff](docs/signoff.md#tapeout-precheck)) |
| **Exploration** | Variants of a step in parallel, chosen by named scores; resume and cancel; an explore mode that gives PPA and a suggested clock in under a minute; adaptive rounds that turn a placement's hotspots into the next attempts ([flow](docs/flow.md#adaptive-rounds)); ECOs checked for equivalence |
| **Metrics** | Every attempt's metrics in `graph.json`, with power and peak memory per step; `metrics.json` and `metrics.csv` following METRICS2.1 naming ([flow](docs/flow.md#metrics)) |
| **Heatmaps** | Placement density, RUDY, routing congestion, pin density, power after place, CTS, routing and extraction, IR drop after extraction (OpenROAD's own maps, taken after the checkpoint is saved); peak, p95, hot share and the hotspots with the instances or nets inside; in the run report and over MCP ([flow](docs/flow.md#heatmaps)) |
| **Agents** | MCP server: runs, steps, adaptive rounds, ECOs, background jobs with progress, checkpoint queries, heatmaps and pictures ([agents](docs/agents.md)) |
| **Quality** | Regression limits per design; unit and live tests; CI on GitHub Actions: unit tests and the plugins' tests on pushes to `main` and on pull requests; live tests and the Bambu and FABulous physical suites nightly, each opening an issue when it fails |

## The reference flow

A design file without `flow:` runs this chain. A `flow:` list replaces it:
any order, your own steps, several variants per step and a score to choose.
Every step runs as one or more attempts, in parallel, and the next step
continues from the attempt its score selects. An OpenROAD step's attempt is
its own OpenROAD process; tool steps (synthesis in Yosys, `integrate` in
Magic, `precheck` in its image) run their tools instead, with no OpenROAD
session. Every
attempt is kept in `graph.json`.

<img src="docs/diagrams/flow.svg" width="100%" alt="SiPath's flow: a design file, the Python API or an AI agent over MCP drives an attempt graph. The reference chain runs synth, floorplan, macros, physical, place, cts, then route_analog, route_digital, route_repair, fill, extract and signoff. Inside every step, variants run as attempts in parallel, a score selects one and the next step continues from it; others are kept as branches or rejected. Placement can run adaptive rounds, a failed repair patch is retried with a full re-route, and ECOs patch the signed-off result. A run gives its verdict, the layout and reports, hardened views and, for harness designs, precheck and chip integration.">

`fill` and `signoff` run when the PDK has fill rules and signoff decks; a
netlist design starts at `floorplan`. Each box is a step with typed
parameters ([reference](docs/reference.md)); [how the flow
works](docs/flow.md) describes them, with the loops: adaptive rounds,
bounded search (`keep`, decided at a later step), retries and ECOs. The
diagram is drawn by `docs/diagrams/flow_diagram.py`.

## EDA tools

Versions are the ones locked in `sipath/toolchain.json` (images pinned by
digest); `python3 -m sipath toolchain --check` compares what is installed.
With Docker, runs use the SiPath tools image (`docker/sipath`), one image with
every tool below, built from pinned sources and qualified on linux/amd64 and
linux/arm64 alike: `ghcr.io/shalan/sipath-tools:26q4.2`, the child for the
host's architecture by digest, so Apple silicon runs natively
([PDKs and runtimes](docs/pdks-and-runtimes.md#the-sipath-tools-image)).

| tool | version | what SiPath uses it for |
|---|---|---|
| [OpenROAD](https://github.com/The-OpenROAD-Project/OpenROAD) (OpenSTA, OpenRCX, PDNSim, RePlAce, TritonCTS, FastRoute, TritonRoute, Resizer, ICeWall) | 26Q4-2853-g93e80ffb10 | floorplan to extraction in live sessions; timing at synthesis and nine-corner signoff STA; antenna checks; heatmaps; layout pictures |
| [Yosys](https://github.com/YosysHQ/yosys) with ABC and slang | 0.68+ | synthesis and the ABC recipe sweep, SystemVerilog through slang, lint, equivalence (induction, bounded) |
| [Verilator](https://github.com/verilator/verilator), [Icarus Verilog](https://github.com/steveicarus/iverilog) | 5.032, 12.0 | RTL lint (`--lint-only -Wall`); simulation in tests |
| [KLayout](https://github.com/KLayout/klayout) | 0.30.13 | GDS stream-out, DRC, density, standard-cell and full-device LVS, XOR, seal ring, chip check |
| [Magic](https://github.com/RTimothyEdwards/magic) | 8.3.685 | chip assembly into a frame (`integrate`); optional Magic DRC and XOR |
| [cf-precheck](https://pypi.org/project/cf-precheck/), with [Netgen](https://github.com/RTimothyEdwards/netgen) and [CVC](https://github.com/d-m-bailey/cvc) | 1.3.7 (Netgen 1.5.325, CVC 1.1.7) | ChipFoundry's tapeout precheck on harness designs: LVS (Netgen), OEB and ERC (CVC), XOR, DRC |
| [Quaigh](https://github.com/Coloquinte/quaigh) | 0.0.6 | ATPG and fault simulation for the [SiFT](https://github.com/shalan/sift-dft) DFT plugin |
| [open_pdks](https://github.com/RTimothyEdwards/open_pdks) via [ciel](https://github.com/fossi-foundation/ciel) | 8afc8346 | the Sky130 PDK: sky130A/B, hd and hs cells, IO, SRAM macros (`python3 -m sipath install-pdk`) |
| CD-LNS macro placer (PyTorch) | vendored | the `cdlns` macro placement method (`python3 -m sipath setup-placer`) |

Without Docker, `install-tools` unpacks the locked ORFS image (OpenROAD
26Q3-1867-g84e3ff1eb2, Yosys 0.68, KLayout 0.30.7) on Linux x86_64; the
split ORFS, Magic and precheck images it comes with remain the Docker default
for a platform without a qualified record, and an explicit image override
always wins.

## Chip targets and templates

A harness is a chip frame that SiPath checks a design against. A template is
a starter project for one. `sipath templates` lists the templates, and
`sipath new <dir> --template <name>` writes one.

| target | PDKs | what SiPath checks | template |
|---|---|---|---|
| [ChipFoundry OpenFrame](https://github.com/chipfoundry/caravel): 44 GPIOs, 3588 × 5188 µm die | sky130A, sky130B | the wrapper pin by pin, chip assembly in the frame with the seal ring, and ChipFoundry's own precheck (12 of 12 checks) | `openframe` (sky130A); `openframe_sift` with the SiFT plugin |
| Caravel user area | sky130A, sky130B | the wrapper only (experimental: no chip assembly, and its power stripes are not verified) | none |
| Full die with a pad ring generated from rules (`mode: die`) | Sky130, IHP SG13G2 | on Sky130, the pad ring and the whole die through signoff (mcu8); on IHP, the ring is generated and closed, and signoff of a full pad-ring die is not shown yet ([known limits](docs/limits.md)) | none |
| Soft or hard macro (`mode: macro`) | Sky130, IHP SG13G2 | the block through signoff; `sipath harden` exports its views | none: start from an [example](sipath/examples) |

The OpenFrame files are ChipFoundry's at a pinned commit, with their
checksums ([sources](sipath/harnesses/sources/SOURCES.txt)).

## Plugins

Plugins add steps, scores, signoff checks, harnesses, templates and macro
supply adapters. Their steps run in the flow like the built-in ones, and
their checks join the run's verdict and report.

An installed plugin loads by itself. A design file can also load a plugin
module with `plugins: [module]`. `sipath plugins` lists the loaded plugins
and what each one registers.

```bash
python3 -m pip install -e . -e plugins/bambu
python3 -m sipath plugins
```

| plugin | where it plugs in | what it adds |
|---|---|---|
| [SiFT](https://github.com/shalan/sift-dft) (own repository) | steps after synthesis, floorplan and placement; ATPG and pattern replay after signoff | design for test: scan chains, ATPG with fault grading and compaction, transition faults with on-chip clock control, scan compression, boundary scan with a TAP, and pattern replay on the routed netlist, with three signoff checks |
| [Bambu HLS](plugins/bambu/README.md) | before synthesis: it generates the RTL | C to silicon: compiles a C function (a CRC-8 accelerator in the example) and feeds its Verilog into the reference flow |
| [FABulous](plugins/fabulous/README.md) | its own command: each tile type hardened once as a macro, then the fabric as their parent, with a required signoff check | eFPGA: hardens two tile types and assembles a four-tile SKY130 fabric, checking the configuration chain and each tile's placement |
| [DFFRAM](plugins/dffram/README.md) | a RAM built or imported as a child design, used by a parent as a hard macro | Build or import SKY130 HD and IHP SG13G2 1RW and 1RW1R RAMs. Four [pregenerated SG13G2 macros](plugins/dffram/README.md#ihp-sg13g2) cover 128 × 32 and 256 × 32 with three timing corners. All four passed detailed routing in test parents. |

Bambu, FABulous and DFFRAM run their unit tests on every pull request, and
the Bambu and FABulous physical suites run nightly. SiFT is tested in its own
repository against SiPath's main.

The [UART/FIFO example](docs/uart-fifo.md) exercises a single-clock serial
peripheral, reusable macro export, and OpenFrame echo integration.

## Documentation

| document | contents |
|---|---|
| [Tutorial notebook](notebooks/sipath_tutorial.ipynb) | the example flows, runnable in Colab or Codespaces |
| [Example flows](docs/examples.md) | recipes, one feature each: RTL to signoff, explore mode, synthesis and placement sweeps, macro placers, analog shields, a full die, an OpenFrame chip with precheck and seal ring, hardened macros, custom steps, resume, ECOs, an agent session, regression limits, a design-space exploration in parallel, route-aware search for OpenFrame and a GCD8 macro |
| [How the flow works](docs/flow.md) | each step: floorplan and pads, hard macros, power, placement and CTS, analog nets, routing and repair, sweeps and ECOs, frames and hardened macros |
| [Synthesis](docs/synthesis.md) | the synth step, its recipes and why its defaults are what they are |
| [PDKs and runtimes](docs/pdks-and-runtimes.md) | Sky130 (open_pdks, release pinning, corners, excluded cells), IHP, where OpenROAD comes from, arm64 and native tools, resumable runs |
| [Signoff](docs/signoff.md) | every check, what it measures, and what it found |
| [Design files and examples](docs/design-files.md) | the design file, field by field, and the examples (mcu8 in detail) |
| [Agents (MCP)](docs/agents.md) | the MCP server's tools, jobs and resources |
| [Benchmarks](docs/benchmarks.md) | SiPath, ORFS and LibreLane under one judge, against ORFS both ways, synthesis, macro placement, analog coupling, amd64 against arm64, explore mode |
| [Known limits](docs/limits.md) | what SiPath does not do yet, and where it falls short |
| [Reference](docs/reference.md) | every design-file key and step parameter (generated by `sipath docs`) |
| [Tests, limits and CI](docs/testing.md) | unit and live tests, regression limits, the GitHub Actions workflows |
| [Modules](docs/modules.md) | what each source file does |
| [Workarounds](docs/workarounds.md) | behaviour of this OpenROAD build that the flow works around |

## Repository

| path | contents |
|---|---|
| `sipath/` | the package: flow, steps (`sipath/steps/`), signoff, PDK descriptions (`pdks/`), harnesses, examples, tests |
| `sipath/toolchain.json` | the locked images, tool versions and open_pdks release |
| `bench/` | benchmarks against ORFS and LibreLane (`flow_compare.py`, workloads in `bench/workloads/`), synthesis and architectures, and repeated runs |
| `scripts/` | the CI checks run locally (`ci_local.sh`) and the wheel check the unit workflow shares |
| `docker/` | recipes for the images SiPath builds itself: the SiPath tools image (`docker/sipath`, amd64 and arm64), Magic, the precheck image |
| `docs/` | the documentation above |
| `PLAN.md` | the original plan and its review items (history); the live backlog is the [issue tracker](https://github.com/shalan/sipath/issues) |

## License

SiPath is licensed under the [Apache License 2.0](LICENSE). Third-party files keep their own terms:
- `sipath/pdks/sky130/sky130_stdcell.lvs` derives from OpenROAD-flow-scripts (BSD 3-Clause);
- `sipath/klayout/stream.py` follows ORFS `def2stream.py` (BSD 3-Clause);
- the ChipFoundry IP views under `sipath/examples/inputs/chipfoundry/` keep their vendors'
  licenses, as listed in `SOURCES.txt`;
- the CD-LNS macro placer and the challenge's `Benchmark` under `sipath/third_party/`
  (Apache-2.0, unchanged; provenance in its `README.md`).
