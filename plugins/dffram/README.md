# DFFRAM plugin for siPath

This plugin builds SKY130 HD and IHP SG13G2 1RW or 1RW1R RAM from its
word count and width, or imports an existing routed run as a siPath child. DFFRAM owns
elaboration, structured placement and routing.
The plugin imports the exact run's OpenDB, gate netlist and SDC and registers
a `dffram_density` step through `sipath.plugins`. The step counts physical
storage cells, checks the width of each read bus against the input word width,
and measures the die area. siPath then runs extraction and its normal signoff.
A parent always sees a hard macro. If a views directory already exists for
the required shape and port configuration, bind the parent instance directly
to that directory as shown below.

## SKY130A 1RW1R parents

Use the byte-write, latch-based 512 B or 1 KiB hard macro without a local
DFFRAM checkout. From the siPath repository root, install the plugin and
use the [locked toolchain](../../docs/testing.md) with Docker and SKY130A.
`PDK_ROOT` must contain `sky130A` from open_pdks
`8afc8346a57fe1ab7934ba5a6056ea8b43078e71`.

```sh
python -m pip install . ./plugins/dffram
sipath-dffram example 128x32 runs/ram128
sipath run runs/ram128/parent.yaml runs/parent128
sipath-dffram example 256x32 runs/ram256
sipath run runs/ram256/parent.yaml runs/parent256
```

Each `example` needs a new directory. It downloads the corresponding
[AUCOHL/DFFRAM archive at `a1ba2f2`](https://github.com/AUCOHL/DFFRAM/tree/a1ba2f245e7adefc3e78ac12f1553e585e5a658a/benchmarks/orram/local-read), verifies its pinned SHA-256
before extraction and checks the child's signoff verdict. For offline use
append `--archive /path/to/RAM128_1RW1R-views.tar.xz` or its 256-word
counterpart. The directory contains the unmodified child views alongside
`parent.v`, `parent.sdc` and `parent.yaml`.

To reuse the 1 KiB macro, copy the entire `RAM256_1RW1R` directory beside
your design file. Use the [RTL port mapping](#use-a-child-in-a-parent)
and bind the instance as follows.

```yaml
macros:
  - inst: u_ram
    views: RAM256_1RW1R
    lvs: flatten
    verilog_pwr: RAM256_1RW1R/pnl/RAM256_1RW1R.pnl.v
    location: [55.2, 48.96]
    halo: 8
```

For 512 B, use `RAM128_1RW1R` throughout the binding and RTL, with 7-bit
word addresses instead of 8. Both ports sample on the rising edge of
`CLK`. The child manifest binds LEF, GDS, SPICE, nine Liberty files and
the `VPWR`/`VGND` supply mapping. With `lvs: flatten`, KLayout expands the RAM
on both the GDS and SPICE sides before comparing all cells and connections.
This avoids a long search among equivalent RAM pins. Netgen independently
checks the hierarchy using the powered gate netlist to retain bus ordering.
Connect the macro's met4 supply pins to the parent's met5 grid as in
[the parent template](sipath_dffram/parent.yaml.in).

### Routed parent results

Both examples passed siPath signoff **without waivers**. Each design is a
standalone parent with one hard macro, direct connections to its ports and
a parent power grid. A design that adds logic, changes loads or moves the
RAM needs its own parent signoff.

| Child | Parent die (µm) | Unrouted nets | Routing DRC | KLayout DRC / density | Antenna | KLayout / Netgen LVS | Worst setup / hold (ns) |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 128 × 32 | 490 × 540 | 0 | 0 | 0 / 0 | 0 | pass / pass | +2.679 / +0.615 |
| 256 × 32 | 490 × 976 | 0 | 0 | 0 / 0 | 0 | pass / pass | +1.484 / +1.346 |

The [nine-corner parent timing results](parent-timing.csv) use extracted
parasitics, a 16.5 ns clock, 0.25 ns uncertainty, 3.3 ns input and output
delays and a 33.4 fF output load. Both minima occurred at `ss_max`.
There were zero slew, capacitance or fanout violations, no electrical
exclusions, no unconstrained endpoints and no missing load annotations.
The standalone parents have no chip harness. Parent equivalence checks
the logic at the macro boundary. See [child verification](#dual-port-signoff)
for RTL and gate simulations inside each RAM.

The table comes from the locked Linux ARM64 tools with two threads.
[Linux AMD64 CI](https://github.com/shalan/sipath/actions/runs/53254312138)
passed both installed examples and resumed each without new attempts.
Inspect `report.md` and `signoff/0/signoff.json` in each run directory.
The [live tests](tests/test_live.py) require both LVS engines, full GDS
and all nine timing corners. As a separate negative test, tying one
128 × 32 latch data input to ground in a copy of the reference made
KLayout reject the unchanged layout.

## IHP SG13G2

Four pregenerated latch macros provide byte writes at 128 × 32 (512 B)
and 256 × 32 (1 KiB), with either one read/write port or an additional
independent read port. Each archive includes its siPath `macro.yaml`,
GDS, LEF, gate netlists, CDL, extracted SPICE, nominal SPEF, and Liberty
and SDF for `tt_nom`, `ss_nom` and `ff_nom`.
[Verified IHP macro downloads](https://github.com/AUCOHL/DFFRAM/releases/tag/ihp-sg13g2-x32-v1)

Install siPath and this plugin with `python -m pip install . ./plugins/dffram`
from the siPath repository. Use the IHP-Open-PDK revision that produced the
layouts. The `ihp-sg13g2-dffram` siPath profile checks this revision and
loads its matching extraction rules. The following example obtains the 1 KiB
dual-port macro from the release. Run it from your parent project.

```sh
git clone https://github.com/IHP-GmbH/IHP-Open-PDK.git ihp-pdk
git -C ihp-pdk checkout --detach c4b8b4e5e7a05f375cca3815d51b3a37721fbf5c
export PDK_ROOT="$PWD/ihp-pdk"
bundle=ihp-sg13g2-256x32-1rw1r
mkdir -p views
gh release download ihp-sg13g2-x32-v1 --repo AUCOHL/DFFRAM \
    --pattern "$bundle.tar.gz" --pattern SHA256SUMS --dir views
(cd views && grep "  $bundle.tar.gz$" SHA256SUMS | sha256sum -c -)
tar -xzf "views/$bundle.tar.gz" -C views
(cd "views/$bundle" && sha256sum -c SHA256SUMS)
```

Instantiate `RAM256_1RW1R` in the parent RTL as in the example below.
Use the following entries in the parent design. The child routes signals
through Metal5. Its LEF exposes vertical `VPWR` and `VGND` pins on
TopMetal1, where the parent's horizontal TopMetal2 straps can reach them.
The manifests record the child's electrical signoff findings. The per-instance
opt-in allows parent integration with those findings recorded.

```yaml
pdk: ihp-sg13g2-dffram
is_core: true
macros:
  - inst: u_ram
    views: views/ihp-sg13g2-256x32-1rw1r
    location: [60, 60]
    grid_connects: [[TopMetal1, TopMetal2]]
    allow_failed_signoff: true
```

For a source build, install LibreLane 3.0.17 in the compiler environment,
point `DFFRAM_ROOT` to the [native compiler](https://github.com/AUCOHL/DFFRAM/commit/ce066b858ae6b608af7dfb14f99f23821e709788),
and use the same `PDK_ROOT`. The CLI selects the native cell library,
four routing threads and one jumper-repair pass. Omit `--variant 1RW1R`
for a single port. A full or resumed signoff run can also be imported.

```sh
sipath-dffram build 128x32 runs/ihp-compiler --pdk ihp-sg13g2 --variant 1RW1R \
    --dffram-root "$DFFRAM_ROOT" --pdk-root "$PDK_ROOT" \
    --compiler-python /path/to/librelane3/bin/python > ihp-child.yaml
sipath-dffram import runs/ihp-compiler/build/ihp-sg13g2-sg13g2_stdcell-latch/RAM128_1RW1R/runs/child > ihp-child.yaml
sipath run ihp-child.yaml runs/ihp-child
```

The routed child uses the core routing stack for assessment. Its explicit
clock-gate allowance covers the `sg13g2_lgcp_1` cells that DFFRAM instantiates
on byte-write enables. Separate RTL parents connected both supplies on each
of the four macros with zero special-net shorts. Test parents registering the
macro outputs also completed detailed routing with zero routing violations
and zero unrouted nets. A fresh plugin
build of the 128 × 32 1RW macro reproduced its released routed DEF and gate
netlist byte for byte.
[Layout, timing and verification results](https://github.com/AUCOHL/DFFRAM/blob/main/benchmarks/ihp/README.md)

## Run a child

Install siPath and the plugin from the root of the siPath checkout. Building
a SKY130 child also requires a DFFRAM checkout, SKY130 open_pdks and a Python
environment with the DFFRAM compiler's LibreLane dependencies.
[DFFRAM compiler and setup](https://github.com/AUCOHL/DFFRAM)

```sh
python -m pip install . ./plugins/dffram
sipath plugins
sipath-dffram build 256x32 runs/ram256-compiler --dffram-root "$DFFRAM_ROOT" --pdk-root "$PDK_ROOT" > child.yaml
sipath run child.yaml runs/dffram-child
```

Set `DFFRAM_ROOT` to the compiler checkout and `PDK_ROOT` to the directory
containing `sky130A`. The compiler job creates a new directory with its own
build and products. Pass `--compiler-python /path/to/python` to select a
separate LibreLane Python environment. The default is latch storage on
SKY130A. This example builds a 1 KiB macro with four byte-write enables.
With the released DFFRAM compiler, add
`--word-rows byte --compact-read-drivers` to the build command to put
one word per row and its controls beside the corresponding byte. Use
`--word-rows edge` to put controls at the bank edge, or
`--word-rows paired` to place two words side by side. The compiler also
supports `--pack-control-columns` and `--balance-mux-rows` with its
hierarchical placer. The release archive also provides pregenerated views
for seven 1RW configurations, including 128 × 32 and 256 × 32, and a
32 × 32 2R1W register file. [DFFRAM 2026.12.13 release and macro inventory](https://github.com/AUCOHL/DFFRAM/releases/tag/2026.12.13)

### Compile a local-read 1RW1R child

Use [DFFRAM at `a1ba2f2`](https://github.com/AUCOHL/DFFRAM/tree/a1ba2f245e7adefc3e78ac12f1553e585e5a658a)
or a checkout supporting `--local-dual-read`. The `2026.12.13` release
predates this option. The SKY130A examples use LibreLane 2.4.2.

```sh
sipath-dffram build 256x32 runs/dual-compiler --variant 1RW1R --local-dual-read \
    --dffram-root "$DFFRAM_ROOT" --pdk-root "$PDK_ROOT" > dual.yaml
sipath run dual.yaml runs/dual-child
```

For 512 B, use `128x32`. This mode requires SKY130 HD, latch storage and
`--variant 1RW1R`. It selects the local read trees, receiver diodes and
placement strategy. Leave out `--word-rows`, `--compact-read-drivers`,
`--pack-control-columns`, `--balance-mux-rows` and `--banked-dual-read`.
The older banked architecture is still available separately.

With the pinned compiler, the DEF after power-grid generation matched all
19,157 component placements and 119 pins for 128 words, and all 38,363
placements and 121 pins for 256 words. Signal connectivity matched in
both cases.

**Use [the prebuilt examples](#sky130a-1rw1r-parents) for waiver-free
integration.** The compiler generates a new route. The published children
include [repairs specific to their final DEFs](https://github.com/AUCOHL/DFFRAM/tree/a1ba2f245e7adefc3e78ac12f1553e585e5a658a/benchmarks/orram/local-read#replay-the-final-wire-repairs).
A fresh 128 × 32 build with LibreLane 2.4.2 and OpenROAD `edf00dff99`
passed routing DRC, Magic DRC, stream-out XOR and Netgen LVS. Running
`check_antennas` on its final ODB found 19 nets and 23 pins above the
nominal limit, peaking at 2.9724× on met3. The two nets in that build's
`final/metrics.json` came from global routing. Check the final database
and require signoff before reusing a new build.

Both local and banked embedded builds reserve met5 for the parent by
setting the signal routing ceiling to met4. The importer checks any supplied routed DEF even
when the producer declares met4. A met5 build needs a complete DEF. The
density step also checks a fresh DEF from the loaded SKY130 database before
extraction. An unused met5 track grid is accepted.
Met5 wires, shapes or vias require a new embedded route.
[DFFRAM dual-port PPA and gate verification](https://github.com/AUCOHL/DFFRAM/blob/main/benchmarks/orram/1rw1r.md)

### Build with routed antenna feedback

Point `DFFRAM_ROOT` to a compiler checkout containing commit `cc09092` from DFFRAM #211 to use the pin-placement, antenna-feedback and jumper options. Ordinary builds also work with the released compiler. [Compiler revision and build guide](https://github.com/shalan/DFFRAM/blob/cc090928479d9bc93576f9ba171fd26d1431e1c9/docs/Usage.md#pin-placement-and-detailed-route-antenna-feedback)

This example builds a 512-byte 1RW1R RAM twice. OpenROAD first assigns macro pins using the placed cells and reports receivers whose detailed-route antenna ratio exceeds twice the foundry limit. The second build uses that map to place diodes beside their receivers.

```sh
set -- --dffram-root "$DFFRAM_ROOT" --pdk-root "$PDK_ROOT" \
  --variant 1RW1R --banked-dual-read --pin-placement wirelength --antenna-feedback 2
sipath-dffram build 128x32 runs/ram128-base "$@" > ram128-base.yaml
base=runs/ram128-base/build/sky130A-sky130_fd_sc_hd-latch/RAM128_1RW1R/runs/child
sipath-dffram build 128x32 runs/ram128-diodes "$@" \
  --receiver-diode-map "$base"/*-dffram-antennafeedback/receivers.csv \
  --propose-jumpers > ram128-diodes.yaml
sipath run ram128-diodes.yaml runs/ram128-child
```

The generated YAML selects the second build's detailed route. The feedback step writes `antenna.rpt`, `receivers.csv` and `other-terminals.csv`. The multiple selects diode targets. siPath's antenna signoff checks the nominal foundry rules.

With `--propose-jumpers`, the feedback step also writes a separate `jumpers/ram.def` and `jumpers/jumps.csv`. The plugin caps these proposals at met4 to reserve met5 for the parent. To use a jumper candidate, reopen and verify it, then import its matching views using `--routed-dir`. Use the new macro's LEF when the pin placement changes. [Measured 128 × 32 and 1024 × 32 results](https://github.com/shalan/DFFRAM/blob/cc090928479d9bc93576f9ba171fd26d1431e1c9/benchmarks/1024x32/README.md#compiler-feedback-results)

The `--routed-dir` import of the 128 × 32 candidate from DFFRAM #211 counted 4,096 storage bits and measured 27,377.67 bits/mm². The earlier siPath Netgen run returned a unique LVS match and zero DRC or density markers. The peak antenna ratio was 1.77475×. siPath reported 13 nets above the nominal antenna limit, 9,637 slew violations, 8,421 capacitance violations and 385 fanout violations. [Current child results](#dual-port-signoff) · [Routed layout and timing measurements](https://github.com/shalan/DFFRAM/blob/cc090928479d9bc93576f9ba171fd26d1431e1c9/benchmarks/orram/compiler-feedback.csv)

### Import a routed child

To use an existing run, the equivalent import command is

```sh
sipath-dffram import runs/ram256-compiler/build/sky130A-sky130_fd_sc_hd-latch/RAM256/runs/child > child.yaml
```

For a DFFRAM benchmark routed with the separate OpenROAD comparison
script, use the producer run and the exact routed directory together.
The plugin reads the routed OpenDB, gate Verilog and SDC, checks the LEF
master and dimensions against the producer, and requires an empty routing
DRC report. The density step rechecks connectivity on the loaded OpenDB.

```sh
sipath-dffram import "$DFFRAM_RUN" --routed-dir compare-256/dffram > dual.yaml
sipath run dual.yaml runs/dual-child
```

Pass the directory of a run that reached detailed routing. DFFRAM's shared
`products/RAM256` directory can be overwritten by other word widths and
storage modes. The generated design records absolute paths to this run and
maps the DFFRAM power and ground names into siPath. Keep the run directory
available while siPath uses it.

The `dffram_density` attempt in `graph.json` records word count, data width,
physical storage bits, die dimensions and stored bits/mm². To read its result,
run the following command on the child build.

```sh
jq '.. | objects | select(has("dffram_bits_per_mm2")) | {dffram_storage_bits, dffram_bits_per_mm2}' runs/dffram-child/graph.json
```

## Use a child in a parent

Generate or import the 256 × 32 dual-port child into `dual.yaml` as above.
Once the child passes signoff, export its physical and timing views.

```sh
sipath harden dual.yaml views/ram256x32-1rw1r
```

In the parent RTL, instantiate the 1 KiB master. The addresses are 8-bit
word indices, `byte_we` has four bits, and each data bus is 32 bits.

```verilog
RAM256_1RW1R u_ram (
    .CLK(clk),
    .EN0(en_rw), .WE0(byte_we), .A0(addr_rw), .Di0(wdata), .Do0(rdata_rw),
    .EN1(en_r), .A1(addr_r), .Do1(rdata_r)
);
```

In the parent design YAML, point that instance to the exported directory.
For hierarchical Netgen LVS also supply the powered gate netlist as in
[the published examples](#sky130a-1rw1r-parents).

```yaml
macros:
  - inst: u_ram
    views: views/ram256x32-1rw1r
```

DFFRAM itself writes per-corner Liberty and SDF during post-route STA.
On the 128 × 32 and 256 × 32 SKY130 HD benchmarks that produced nine of
each. The largest compiler configuration is 2048 × 64 (16 KiB), or
2048 × 32 (8 KiB) for a 32-bit datapath. The banked dual-port RTL was
elaborated at both sizes. The routed 1RW1R benchmarks cover 512 B and
1 KiB. [Downloadable macro timing models and size limits](https://github.com/AUCOHL/DFFRAM/blob/main/benchmarks/orram/1rw1r.md#macro-timing-views)

siPath resolves child views when loading the parent design. This makes macro
generation and qualification a separate child job. Its RTL-generator interface
supplies Verilog to synthesis. The build command takes the shape and storage
type of a byte-masked 1RW or 1RW1R child. Reusing qualified builds across parents
would require keys for source, PDK, settings and tool revisions. Distinct
shapes also need distinct Verilog/LEF/GDS master names to coexist in one
parent. The current compiler uses the same `RAM32` master for multiple widths.
[siPath macro views contract](../../docs/design-files.md) ·
[siPath plugin registry](../../sipath/registry.py)

### Single-port integration results

The SKY130A evaluation includes an exploratory parent built from a real
32 × 32 latch macro. It bound all nine Liberty process/RC corners, the LEF,
GDS and extracted SPICE, and placed the instance. The parent's
`allow_failed_signoff` setting was explicit because the child had outstanding
violations. The parent run ended at macro placement. The DFFRAM comparison
records the physical checks and the registered-read test.
[Measured results](https://github.com/shalan/DFFRAM/blob/3b44021f912a2f3cc0a40a918148426d9d72d80f/benchmarks/orram/README.md#sipath-hard-macro-integration)

The plugin counted 8,192 storage bits in both the released and the
registered word-row 256 × 32 macros. The released die measured
809.60 × 533.12 µm, or 18,980 bits/mm². The word-row die measured
366.62 × 701.76 µm, or 31,841 bits/mm². At 128 × 32 the plugin counted
4,096 bits and measured 31,636 bits/mm². Both word-row children passed
independent KLayout DRC and Netgen LVS. The nine-corner checks reported
worst setup slacks of −0.005 and −1.725 ns for 128 and 256 words,
with 24 and 55 antenna violations and electrical violations.
[32-bit measurements and placement](https://github.com/AUCOHL/DFFRAM/blob/main/benchmarks/orram/x32.md)

### Dual-port signoff

The [SKY130A local-read children](https://github.com/AUCOHL/DFFRAM/tree/a1ba2f245e7adefc3e78ac12f1553e585e5a658a/benchmarks/orram/local-read) passed both-port simulations
at RTL, after power-grid generation and on routed gates with all 16 byte
masks at every address. They passed connectivity, routing DRC, nominal
antenna, KLayout and Magic DRC, density, stream-out XOR, KLayout LVS and
Netgen LVS. There were zero slew, capacitance or fanout violations.

| Child | Layout (µm) | Bits/mm² | Peak antenna / limit | Worst setup / hold (ns) |
| --- | ---: | ---: | ---: | ---: |
| 128 × 32 | 378.12 × 440.64 | 24,584 | 0.983825× | +1.768 / +0.571 |
| 256 × 32 | 378.58 × 875.84 | 24,706 | 0.970375× | +1.607 / +1.309 |

Density includes the full routed child die. Slacks are the worst across
nine PVT/RC corners with a 16.5 ns clock. The published measurements show
lower area, shorter setup-limited period and lower estimated workload power
than registered ORRAM for both sizes across all nine matched corners.
[Per-corner results](https://github.com/AUCOHL/DFFRAM/blob/a1ba2f245e7adefc3e78ac12f1553e585e5a658a/benchmarks/orram/local-read/corners.csv) ·
[Verification and route hashes](https://github.com/AUCOHL/DFFRAM/blob/a1ba2f245e7adefc3e78ac12f1553e585e5a658a/benchmarks/orram/local-read/signoff.csv)

These figures apply only to the published children. Earlier [banked and
receiver-diode layouts](https://github.com/AUCOHL/DFFRAM/blob/main/benchmarks/orram/receiver-diodes.md)
have different electrical results.
