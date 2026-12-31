# PDKs and runtimes

Part of the [SiPath documentation](README.md).

## PDKs

The [target matrix](design-files.md#choose-a-target) maps each example,
harness and starter to its PDK and the checks it exercises.

A PDK description (`sipath/pdks/*.yaml`, or a path to one) names the views,
routing stack, special cells (tap/endcap optional, tie hi/lo, diode, CTS
buffers), supply pins, PDN and analog defaults, RC, tracks, corners, the IO
library, the SRAM macros and the signoff decks. The library code names no
PDK layer or cell (a unit test greps for it); the same code runs IHP SG13G2.

**Sky130 is first class** (`pdk: sky130A` or `sky130B`): every view comes from
an open_pdks tree (`$PDK_ROOT`, default `~/.ciel`, as installed by ciel),
mounted into the container.
- **Release pinned.** `sipath/toolchain.json` locks open_pdks `8afc8346…`.
  Every run reads the tree's `SOURCES` file (else ciel's `versions/<commit>`
  path) and records it in its provenance (`pdk_release`). A tree of another
  release, or one that says none, is refused unless `SIPATH_REQUIRE_PDK=0`,
  and that run records the mismatch. `python3 -m sipath install-pdk` installs
  the locked release with the libraries SiPath uses (ciel's default set lacks
  the hs cells; the lock lists them); `toolchain --check` compares the
  installed trees and names missing libraries.
- **Views.** hd standard cells (fd + ef LEFs), the nom tech LEF, `tracks.info`,
  `sky130_ef_io` pads with their gpiov2 Liberty, the OpenRAM
  `sky130_sram_macros` (a design names one with `sram:`).
- **Corners.** Nine signoff corners, tt/ss/ff (tt_025C_1v80, ss_100C_1v60,
  ff_n40C_1v95) × nom/min/max interconnect, each with its own Liberty and RCX
  rules. The RCX rules follow the PDK's own `libs.tech/openlane/config.tcl`
  (as OpenLane and LibreLane read it): the Calibre-derived set on sky130A, the
  `spef_extractor` set on sky130B, which the release ships no Calibre rules
  for (variable `${rcx_source}`; see [the limits](#sky130b-interconnect-corners)).
  Estimation RC is the calibrated nominal table scaled per layer and
  via by each corner's tech LEF. Extraction runs once per RCX rule file (3
  SPEFs), each read into the 3 corners that share it. Placement, CTS and
  routing repair on `optimize_corners` (tt_nom, ss_max, ff_min): on aes, nine
  corners made each parasitics estimate ~18x slower (143 s against 8 s);
  signoff still checks all nine.
- **Design rules.** Max transition 0.75 ns, max fanout 10, max capacitance
  0.2 pF, applied before the design's SDC. Boundary defaults (inv_2 driving
  cell, 33.4 fF output load) apply to embedded macros only, since a die's
  ports are bond pads. Standard-cell slew/cap/fanout violators are counted
  (`drv_*`); IO-ring, pad, macro and port violators are listed apart.
- **Reference flow settings.** Tap distance 13 µm; clock nets on met3 and up;
  CTS clkbuf_2/4/8 with a clkbuf_16 root; decap and fill cells; met4/met5
  straps (153.6/153.18 µm) and core ring; repair margins (setup 0.025 ns, hold
  0.1 ns after placement and CTS, 0.05 ns after global route).
- **Decaps against the li1 density rule.** Fillers go in decaps first, and a
  decap covers 80–90% of its area with li1 (logic about 50%, fill cells 6%),
  while the density deck's `li1.pd.1d` wants at least 40% of the die clear of
  li1. `cells.fill_max_density: {li1: 0.58}` caps what the cells may cover
  (0.02 left for li1 outside them): past it, decaps spread evenly over the
  rows become fill cells until it holds. The cover is read from the cell LEFs,
  which match the GDS to 0.1% on the cells the flow places. aes at 6.5 ns,
  half its die decaps after repair, covered 66.8% and failed the deck; with
  the cap, 2,641 of 12,291 decaps become fill cells and the cells cover 57.8%.
- **Excluded cells.** Each Sky130 description reads the PDK's
  `drc_exclude.cells` (53 hd, 51 hs cells: all `lpflow`, some drives,
  `xor3`/`xnor3`, `mux4_4`, `fa_4`, ...). Sizing, buffering and CTS cannot
  choose them, a netlist that uses one is refused at validation (waive with
  `allow_excluded`), and an ECO to one is refused. Designs add patterns with
  `dont_use`.
- **High-speed library.** `pdk: sky130A_hs` (extends sky130A) runs on
  `sky130_fd_sc_hs` (unit site 0.48 × 3.33 µm, its own tracks, special cells
  and boundary defaults). Example: `sipath/examples/dp8_hs.yaml`.

**Platform-only flows.** `sky130hd` and `ihp-sg13g2-orfs` use ORFS
platform files. They have no signoff decks, so the default flow stops
after extraction. For signoff, select the full `sky130A`, `sky130B` or
`ihp-sg13g2` PDK and install its locked release. With native tools, set
`$SIPATH_PLATFORMS` to an ORFS `flow/platforms` directory if needed.
With Docker, SiPath copies the platform directories such a description names out of
the image once per image (into `~/.cache/sipath/platforms/<image id>`,
`$SIPATH_PLATFORM_CACHE` for another place; about 110 MB for IHP) and mounts
the copy. It needs the copy because it reads some of those files itself, such
as the Liberty for synthesis and lint. OpenROAD reads the same copy.

**IHP SG13G2** (`pdk: ihp-sg13g2`): IHP-Open-PDK, installed by ciel
(`python3 -m sipath install-pdk ihp-sg13g2`) and pinned in `toolchain.json`
like Sky130. The description (`sipath/pdks/ihp-sg13g2.yaml`) takes everything
from the PDK:

- the `sg13g2_stdcell` views and three corners, `tt_nom`, `ss_nom` (1.08 V,
  125 °C) and `ff_nom` (1.32 V, −40 °C), which share the PDK's nominal
  interconnect rules.
- tracks and the cells place and route leave out (`pnr_exclude.cells`) from
  the PDK's LibreLane configuration;
- the sg13g2 IO pads, for pad rings (`sipath/examples/ihp_ring.py`).

Signoff runs the PDK's own decks:

- the KLayout DRC deck (main rule table, deep mode);
- its density deck;
- its full-device KLayout LVS against the netlist written from the design,
  which is the `lvs` check here, as the PDK has no standard-cell-only deck;
- antennas and timing at the three corners.

The decks read files beside themselves (the DRC deck its rule values), so a
Docker run mounts the pinned release's whole tree. The fill step adds
Metal1–TopMetal2 fill with OpenROAD after the PDK's own filler (squares 0.42 µm
from metal, TopMetal 3 µm) over the whole die (`signoff.fill_area: die`;
`density_fill` alone fills only the core rows), every layer for a top-level
design. Narrow gaps between routes, where the PDK's squares do not fit, get
1 µm bars and squares 0.5 µm apart (density_fill's second, "opc", class).
TopMetal1/2 start with the PDK's 5 × 10 µm rectangle. The same rectangle turned,
then 5 µm squares, fill what it leaves, such as the strips beside a core ring.

The fill step also asks for Activ and GatPoly fill, which signoff adds to the
streamed GDS with `sipath/pdks/ihp/feol_fill.drc`: the OpenROAD database has no
transistor layers, but the GDS has every cell's. The deck uses the PDK's own
filler pattern (`sg13g2_filler_ActGatP.lym`): 3.4 µm Activ squares on a 5 µm
raster, each crossed by a 5 × 1.4 µm GatPoly bar. It keeps the PDK's keep-out
distances and fills the die, or the fill step's `area`, leaving out hardened
macros and pads, which carry their own fill. The fill is computed once, then
added to every GDS signoff checks. Inside the standard-cell rows the well
keep-outs leave no room for the pattern, so it goes around the core. The strips
around a small core are only a few squares wide, so the start of the raster
decides how many fit. The deck counts the squares with KLayout's `auto_origin`
and with one raster from (0, 0), keeps the fuller one, and logs both counts in
`feol_fill.log`. Density can therefore move up or down by a point or two when the
die or core margin changes slightly.

### IHP GCD8 margin sweep

For the shipped RTL and 10 ns SDC, use `is_core: true`, utilization 0.35
and `core_margin: 8.0` for a compact passing control. This sizes the die
from utilization. A fixed die or a different power ring needs its own sweep.

| Margin (µm) | Die (µm²) | Activ (%) | Metal2 (%) | Density |
|---:|---:|---:|---:|---|
| 6 | 9,805.95 | 33.6213 | 34.8838 | AFil.g and M2.j |
| 7 | 10,206.05 | 34.3100 | 35.5612 | AFil.g |
| 8 | 10,614.15 | 37.1857 | 36.6351 | Pass |
| 9 | 11,030.25 | 33.9503 | 36.0726 | AFil.g |
| 10 | 11,454.35 | 35.8187 | 35.4804 | Pass |
| 12 | 12,326.55 | 34.5310 | 36.8806 | AFil.g |
| 14 | 13,230.75 | 34.7853 | 38.5986 | AFil.g |
| 16 | 14,166.95 | 36.8641 | 38.7183 | Pass |
| 24 | 18,231.75 | 38.1003 | 41.0138 | Pass |
| 40 | 27,897.35 | 40.8710 | 42.8620 | Pass |

Both minima are 35%. Each percentage is the density deck's layer fraction
times 100 over its total die area, including eligible fill. At 6 µm the
deficits are 135.19 µm² Activ and 11.39 µm² Metal2. The 8 µm control costs
8.24% more die area and fits 85 Activ squares versus 29. At 9 µm only 67
fit. The fill raster and keep-outs change discretely. A larger margin alone
does not guarantee a pass.

All ten runs had zero main-deck DRC and antenna violations, matching LVS,
clean electrical checks and positive setup and hold slack across all three
corners. For the measured inputs see the
[locked image, PDK and file fingerprints](../bench/ihp-gcd8/inputs.json)
and [areas and worst slacks](../bench/ihp-gcd8/measurements.csv).

Run `SIPATH_THREADS=4 python3 -m bench.ihp_margin runs/ihp-margins` in
the pinned ARM64 environment. Use a fresh directory. The benchmark checks
the deliberate failures, preserves each graph, layout, raw report and log,
and writes the CSV. Rerun with `--collect` to validate those saved runs.

With the 40 µm margin the die meets every density rule and signs off: DRC 0
with the main deck and with the PDK's `sg13g2_maximal.drc`, LVS matches, no
antenna violations. With 6 µm the routed core leaves too little free area:
Activ and Metal2 fall short, and density fails. An embedded macro reports
density without failing.

`sipath/examples/ihp_add8.yaml` runs a soft macro through signoff.

`pdk: ihp-sg13g2-orfs` is the earlier description from the ORFS platform files
in the image: place and route, without signoff
decks.

### SKY130B interconnect corners

The pinned release has no Calibre-derived RCX rules for sky130B, so
`pdk: sky130B` uses the PDK's `spef_extractor` rules. Two limits follow:

- **The min and max corners change resistance only.** Their capacitance tables
  equal the nominal ones. On a routed GCD8, the total capacitance is 0.285 pF
  in all three rule files, and the resistance changes by ±4%.
- **The capacitance is probably too low.** SKY130A ships both rule sets. On one
  routed GCD8 there, the `spef_extractor` rules give 0.304 pF and the Calibre
  rules 0.547 pF.

Treat SKY130B delays, hold slack and coupling as estimates. The release's third
set, `magic`, is no way out: its nominal capacitance (1.28 pF) is below both its
min (2.42 pF) and its max (2.53 pF).

### The PDK's SRAM macros

The Liberty files of `sky130_sram_macros` limit the slew of the `addr` and
`wmask` inputs to 0.04 ns, the end of their characterized range. No buffer of
the hd library reaches that at the slow corner, so placement stops:

```
RSZ-0090 Max transition time for pin u_ram/addr0[0] at corner ss_max is 0.040ns. Best achievable transition time is 0.051ns
```

To use such a macro, raise the limit in a copy of its Liberty file:

```bash
sed 's/max_transition *: 0.04;/max_transition : 0.75;/' "$PDK_ROOT/sky130A/libs.ref/sky130_sram_macros/lib/sky130_sram_1kbyte_1rw1r_32x256_8_TT_1p8V_25C.lib" > sram_1k.lib
```

```yaml
macros:
- inst: u_ram
  sram: sky130_sram_1kbyte_1rw1r_32x256_8
  lib: sram_1k.lib
  gds: <PDK_ROOT>/sky130A/libs.ref/sky130_sram_macros/gds/sky130_sram_1kbyte_1rw1r_32x256_8.gds
  lvs: blackbox
  abstract: true
  halo: 15.0
  grid_connects: [[met4, met5]]
  supplies: {"^vccd1$": VDD, "^vssd1$": VSS}
```

A small block with this macro passes signoff (`test_pdk_sram`). Two limits remain:

- **Timing of the macro.** Its setup and hold values are the same over the whole
  characterized range, so the raised limit changes none of them. Slower inputs
  are outside that range all the same. The library also has one corner only
  (tt, 1.8 V, 25 °C), which every signoff corner then uses.
- **The inside of the macro.** DRC and LVS see its LEF abstract: they check the
  connections to it, not its layout.

## Setup

Run the commands below from the checkout root in an active Python 3.10+
virtual environment. Choose one tool runtime for your first run.

| Where | What to install | How to check |
|---|---|---|
| Host, either runtime | Git, Python, SiPath, `ciel` and the pinned PDK tree (`$PDK_ROOT`, default `~/.ciel`) | `sipath doctor` shows the selected PDK and missing views. |
| Docker on macOS or Linux | The qualified SiPath image for AMD64 or ARM64 contains OpenROAD, Yosys, KLayout, Magic, Netgen, CVC and cf-precheck. | Set `SIPATH_RUNTIME=docker`. Check the selected digest and platform with `sipath doctor`. |
| Native Linux x86-64, glibc 2.35+ | `sipath install-tools` unpacks OpenROAD, Yosys and KLayout from the locked ORFS image. Magic, Netgen and ChipFoundry precheck still require Docker. | Use `auto` in a clean shell. Check the OpenROAD path and how `sipath doctor` found it. |
| Optional CD-LNS macro placer | `sipath setup-placer` creates a separate host Python environment with CPU PyTorch and NumPy. | Check the placer Python reported by `sipath doctor`. |

Each setup ends with `python3 -m sipath doctor`,
which checks the machine (runtime, images, native tools, the PDK release and
every view its description names, optional tools), says what a run would use,
gives the fix for each problem and exits 1 when a run could not start
(`--deep` also runs every locked image and compares its tools' versions with
the lock).

**macOS and Linux (Docker).** The default is the qualified SiPath tools
image's child for the host's architecture (arm64 on Apple silicon, natively);
it carries Magic, Netgen and the precheck as well, so one pull covers every
check:

```bash
python3 -m pip install -e . ciel==2.6.1
python3 -m sipath install-pdk
export SIPATH_RUNTIME=docker
docker pull "$(python3 -c 'from sipath.config import Config; print(Config.load().image)')"
python3 -m sipath doctor
```

The `export` lasts for one shell. Add it to `.venv/bin/activate` or your
shell's startup file to keep it.

`image`, `magic_image` and `precheck_image` are each overridden on their own:
setting `image` alone leaves Magic and the precheck on the SiPath tools image.
On a platform without a qualified record all three fall back to the split
images: the ORFS image, and Magic and the precheck built on it (`docker build
--platform linux/amd64 -t sipath/orfs-magic:8.3.685 docker/magic`, then
`docker/precheck`). A locally built image has another
digest than the lock's: name it as
[recipe 8](examples.md#8-an-openframe-chip-prechecked-with-its-seal-ring)
shows (`SIPATH_MAGIC_IMAGE`, `SIPATH_PRECHECK_IMAGE`).

**Linux x86_64 (native).** Use the ORFS toolset for the core flow.
If you previously selected Docker, switch back to automatic discovery.

```bash
python3 -m pip install -e . ciel==2.6.1
python3 -m sipath install-pdk
python3 -m sipath install-tools
export SIPATH_RUNTIME=auto
python3 -m sipath doctor
```

**Colab.** The [tutorial notebook](../notebooks/sipath_tutorial.ipynb) does
the Linux native path in its first cells.

## Runtimes

**Which runtime.** `runtime` (`SIPATH_RUNTIME`) chooses: `auto` (the
default), `native` or `docker`. `auto` takes the first of `$SIPATH_OPENROAD`,
`openroad` on PATH, the locked tools unpacked by `install-tools` (below), and
the configured image (by default the qualified SiPath tools image) if it is
pulled. `native` stops before the image, and
`docker` takes only the image. So on Linux, once `install-tools` has run, runs
use the native tools with nothing else to set; elsewhere, or without it, they
use Docker. Native tools from the ORFS installer can differ from the
qualified SiPath Docker builds. Record the runtime and versions when
comparing runs. SiPath warns and skips an unpacked tree from an older
image lock. Host directories are
mounted at the same path, so file names in Tcl are the same inside and
outside. On Linux the containers run as the calling user, so the files they
write stay the user's (`SIPATH_DOCKER_AS_ROOT=1` keeps the image's user).

Without Docker, on Linux x86_64 with glibc 2.35 or newer (Ubuntu 22.04+, Colab),
`python3 -m sipath install-tools [dir]` downloads the locked ORFS image's
layers from the registry, checks each against its digest and unpacks them
(1.6 GB to download; without ORFS's test designs and headers, 4 GB unpacked) into `dir` (default
`~/.cache/sipath/orfs-root`; another directory goes in `tools_root`,
`SIPATH_TOOLS_ROOT`). Its `sipath-bin/` holds `openroad`, `sta`, `yosys`,
`yosys-abc` and `klayout` wrappers that run the image's binaries with the
image's libraries; the steps call them and read the image's platform tree, with
nothing on PATH. Magic, Netgen and precheck still run in Docker. When
you set `image` explicitly, SiPath uses the unpacked tools only if their
source digest matches that exact image.

On Apple silicon, runs use the SiPath tools image's arm64 child natively.
`SIPATH_PLATFORM=linux/amd64` selects its amd64 child instead (under Rosetta),
for instance to compare with a CI result. Other options:
- another arm64 image with the tools on PATH, e.g. LibreLane's multi-arch image
  3.0.16, by the digest `sipath/toolchain.json` records for it
  (`images.librelane_arm64`; a tag is refused while `require_digest` is on):

  ```bash
  export SIPATH_OPENROAD_IMAGE=ghcr.io/librelane/librelane@sha256:02d50f259d483979e126ef188a50f5b61e1d285b9d538312f280b087439b0302
  export SIPATH_OPENROAD_BINARY=openroad SIPATH_PLATFORM=linux/arm64
  export SIPATH_MAGIC_IMAGE="$SIPATH_OPENROAD_IMAGE"   # the same image for the Magic checks
  ```

  Its tool versions differ (OpenROAD 2026-02-17, Yosys 0.62), so results
  differ slightly (gcd8: 158 against 165 cells). Measurements under
  [Benchmarks](benchmarks.md#rosetta-amd64-against-native-arm64).
- `native_tools` (`SIPATH_NATIVE_TOOLS=yosys,klayout`): those tools run on the
  host while OpenROAD stays in the image (gcd8 synthesis 10.0 s to 4.4 s with
  Homebrew's Yosys).

Magic (opt-in checks) runs from `config.magic_image`: the SiPath tools image by
default, or, with the split images, `sipath/orfs-magic`
(`docker build --platform linux/amd64 -t sipath/orfs-magic:8.3.685 docker/magic`, on the locked ORFS
image). Each run's
provenance records the image digest, platform, binary, tool versions and the
PDK release.

### The SiPath tools image

`docker/sipath` builds one image with every tool a run calls, from pinned
sources, for linux/amd64 and linux/arm64 alike, so both architectures carry
the same versions (`images.sipath` in `sipath/toolchain.json`): OpenROAD and
Yosys as OpenROAD-flow-scripts builds them at a pinned commit (OpenROAD
26Q4-2853-g93e80ffb10, Yosys 0.68+ with slang), KLayout 0.30.13, Magic
8.3.685, Netgen 1.5.325, CVC 1.1.7, cf-precheck 1.3.7, Icarus and Verilator.
The runtime starts from a digest-pinned Ubuntu base and signed archive snapshot.
The image copies the ORFS flow data, EDA binaries, signoff scripts and two Python
environments from the builders. Python runtime distributions have locked SHA-256 hashes.
Its layout is the ORFS image's (`/OpenROAD-flow-scripts/tools/install`,
`flow/platforms`), so the same image serves as `image`, `magic_image` and
`precheck_image`, and on Apple silicon it runs natively:

```bash
docker buildx build --platform linux/arm64 -t sipath/tools:dev-arm64 docker/sipath   # about an hour
python3 -m sipath qualify --image sipath/tools:dev-arm64 --platform linux/arm64 --suite full
```

Configuration selects the published child digest for the requested architecture when
its full qualification record includes a passing OpenFrame precheck. Otherwise it
keeps the locked split images. Explicit image overrides take precedence.
`sipath doctor` reports the selected runtime's qualification, and `toolchain --check`
probes each distinct image once on the selected platform.

`sipath qualify` checks that the candidate reports
the locked tool versions and runs live designs through the flow with their
assertions and regression limits ([testing](testing.md#qualifying-a-tools-image)).
The `images` workflow (run by hand) builds both architectures on native
GitHub runners. A quick run publishes architecture-specific staging tags. A release
requires the full suite and a successful OpenFrame ChipFoundry precheck (including
Netgen LVS) for each exact child digest. The publish job verifies both records
against the source commit and joins those immutable manifests under one tag on
ghcr.io; its summary gives the digest and the qualification records that go
into `images.sipath`.

The lock holds `ghcr.io/shalan/sipath-tools:26q4.2` (index digest
`sha256:81cd3702…`), published by images run 49273964738 at `22d9d3b`; both
children passed the full suite, all 13 classes, and OpenFrame's
cf-precheck with Netgen LVS (12 checks passed; the precheck skipped its
Magic DRC check). The records, with each class's time, are `images.sipath.qualified`.
26q4.2 is 26q4.1 plus Quaigh 0.0.6 (ATPG and fault simulation, for the SiFT
DFT plugin); every other tool is the same version.
On an Apple silicon Mac (18 cores) with no `SIPATH_*` settings, SiPath
selected the arm64 child (`sha256:adf95721…`), `doctor --deep` and
`toolchain --check` agreed with the lock, and
`python3 -m sipath run sipath/examples/gcd8.yaml` took 139 s from RTL to a
signed-off GDS: equivalence, DRC, density, LVS, antenna, setup, hold, DRV and
annotation passed (sky130A, open_pdks 8afc8346; 2026-12-14, with other jobs
keeping the load average near 50). For 26q4.1 on the same Mac, following the
README's install steps with Python and the PDK already installed, took 402 s
for the first pull and 136 s for the same run.

**A failed promotion changes nothing.** The publish job runs only after both
architectures pass, and the lock changes only by a commit, so during a failed
promotion runs keep the last qualified digests (and, without a record for a
platform, the split images). To reproduce a failure, take the child digest
from the qualify job's log and run the suite on a machine of that
architecture, keeping the run directories; the record's `tail` holds the
failing class's output:

```bash
python3 -m sipath qualify --image ghcr.io/shalan/sipath-tools@sha256:<child> --platform linux/arm64 --suite full --keep qual-runs
```

A single class runs with `python3 -m sipath.tests.run_live <Class>` under the
same `SIPATH_*_IMAGE` settings. What this OpenROAD build changed, and how the
flow handles both builds, is under [workarounds](workarounds.md#openroad-26q4).

**Runs are resumable.** `graph.json` records every attempt: params, parent,
status, checkpoint, metrics, process, timing (phases and slowest Tcl
commands), the OpenROAD transcript tail of a failed attempt, the run
configuration and provenance. `--resume` rebuilds the graph: a step asked
again with the same parent, variants and score, on the same inputs, returns its
recorded result; attempts of an interrupted sweep that finished are kept and
only the rest run.

**A step that runs again to the same result keeps what followed it** (#220).
A step whose recorded parent ran again in the resume is reused when:

- the new attempt is of the same step with the same parameters, including
  policy values that a later step can read through `ctx.parent.params`;
- it wrote byte-identical files: compared by path in its directory, with the
  attempt id in a file name not counted, and the old attempt's files intact;
- its outputs, metrics and capabilities are the same, excluding only the
  top-level run metrics `mem_peak_mb`, `openroad_threads` and `seconds`.
  A plugin output such as `clock.period_s` always participates in comparison;
- the steps before it are the same in this sense;
- the step itself is unchanged: its fingerprint, computed on the old parent,
  matches the recorded one, so its own code, variants and score count.

The reused step's attempts move to the new parent, and the steps after it are
reused as usual. The CLI prints `reused: <step>: its parent re-ran (... -> ...)
with identical outputs`, and `graph.json` lists the step under `reused`. A
plugin step edited elsewhere in its module runs again, but its result is
unchanged, so placement and routing are not run again.

**A resume never reuses an obsolete result.** Every run records what its
results depend on (`fingerprint.py`, `inputs` in `graph.json`): the content of
every input file (RTL and its include directories, netlist, SDC, floorplan
DEF, macro LEF, Liberty, GDS and CDL, extra views), the resolved design
description (design-file keys and the PDK defaults they take), the PDK
description and release, the tools (image digests, binaries, native tool
versions, plugin code) and the configuration keys that change results
(images, binaries, runtime, the placer's Python). Threads, timeouts and
container limits are left out: they change how long a run takes, not what it
produces. Every attempt's fingerprint chains these with its step, parameters,
the step's declared defaults and its parent's fingerprint. On `--resume`, a
step whose fingerprint differs runs again, and so does every step after it;
its recorded attempts stay in `graph.json` as `stale`, with the reason (`x.sdc
changed`, `its parent changed`, `its variants or score changed`), and the run
report and the CLI list them. Every step reads the SDC, the Liberty and the
LEF views, so any input change re-runs the flow from its first step; a change
to a step's variants re-runs from that step. A graph written before
fingerprints is resumed as before, with a warning that its inputs were not
checked. SiPath's own code is part of the fingerprint (its version and a
digest of its sources): a resume after the code changed runs again and says
so. The parameters fingerprinted are the ones execution resolves (the
variant, the design's and the PDK's `step_defaults`, the declared defaults),
as are those that prerequisites and admission judge, and each attempt
records the threads it ran with. Each finished attempt also records the
content digest of the files it wrote (its checkpoint and every output in its
directory, logs aside: GDS, SPEF, netlists, reports); a resume reuses it only
while they are unchanged, so a truncated GDS or a lost SPEF runs that step
again, and the steps after it. An attempt recorded without those digests (an
older graph) runs again. A selected attempt's directory is never deleted, and no attempt
directory is reused. The library logs to the `sipath` logger and is silent
unless the caller configures logging.

## Run configuration

From a file (`--config`, `$SIPATH_CONFIG`), `SIPATH_*` variables, or a design
file's `config:` section (all keys in the [reference](reference.md)). Later
ones win: the defaults, then the file, then `SIPATH_*`, then the design file's
`config:`, so a design file's `parallel_cap: 4` holds against
`SIPATH_PARALLEL_CAP=1`; change the design file to change it:

- **threads:** the run's cores: every core by default, as ORFS (two thirds
  of them on macOS, where Docker's VM shares the host); shared among a step's
  attempts running at once, and inside a signoff among its concurrent checks
  (DRC and its rule groups, LVS, full LVS, STA), so they add up to the budget
  instead of each taking every core; a step's `threads` parameter asks for a
  number per attempt, and fewer attempts run at once when those would not fit;
- **budgets:** `budget_s` (the run's wall time: running attempts stop with
  status `budget` and `--resume` continues), `step_budget_s` (a time box per
  step: attempts not finished by then stop and the step selects among those
  that finished), `max_attempts`, and `memory_gb` (fewer attempts at once when
  the step's peak memory, recorded by an earlier attempt, says they would not
  fit). `graph.json` records each step's allocation (attempts at once, threads
  each, what limited it), and the verdict's execution status says `budget`.
  `sipath run <design> [workdir] --plan` shows the allocation before anything
  runs: each step's attempts, how many at once, threads each, a signoff's
  concurrent checks and their share, the times and memory peaks a previous run
  in `workdir` recorded, and what the budgets will cut;
- **timeouts** (per command and per signoff tool), the **parallel cap**,
  container CPU and memory limits, **debug checkpoints** of failed attempts,
  the log level;
- **images and tools:** the OpenROAD image (pinned by digest; an unpinned
  image is refused unless `SIPATH_REQUIRE_DIGEST=0`), the Magic image, native
  tools on the host, the OpenROAD binary, the platform, the macro placer's
  Python;
- **PDK release:** a PDK tree of another release is refused unless
  `SIPATH_REQUIRE_PDK=0`.


### Strict reproducibility and thread experiments

Set `strict_reproducibility: true` in run configuration, or
`SIPATH_STRICT_REPRODUCIBILITY=1`, to serialize attempts and keep their
OpenROAD thread allocation stable even on partial resume and retry. Explicit
per-step thread settings still apply. `threads`, container CPU/memory limits,
and recorded runtime resource settings then participate in cache identity;
changing them invalidates reuse. Switching into or out of strict mode also
invalidates reuse. Legacy graphs lacking fingerprints are refused in strict
mode; use a fresh directory. Forked graphs cannot be resumed in strict mode:
`Flow.fork` copies a selected ancestry without the original step fingerprints,
so strict reuse cannot validate those steps. Start a fresh fully fingerprinted
run when strict resume is required. Ordinary-mode fork resume is unchanged.
`--plan` reflects serial admission.

This is conservative cache behavior, not a promise of bit-identical output.
Tool internals, machine differences and nondeterminism can still change a
result. Ordinary mode retains resource-flexible resume for compatibility;
thread count is not assumed empirically invariant. Timeouts and run budgets
remain stop controls, not proof that two successful tool runs are identical.

Run fresh repeated physical experiments with:

```bash
python3 bench/thread_repro.py sipath/examples/gcd8.yaml --threads 1 2 4 --repeats 2 --out runs/thread-repro
```

The command refuses an existing output directory, runs sequentially with
strict configuration, and records every exit status, observed thread counts,
input/tool provenance, configuration, selected-stage metrics and artifact
hashes in `comparison.json`. Failed runs remain in the record and cause a
nonzero exit. Comparisons include both the first run and the first repeat
with the same thread count, so within-count variation is visible separately.
Checkpoint and DEF hashes compare exact bytes, not semantic equivalence;
missing artifacts are unknown rather than equal. Reports describe observed
variation only, not a global determinism guarantee.
