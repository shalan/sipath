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

For a 1 KiB memory with a read/write port and an independent read port,
build the banked 1RW1R variant with the same compiler.

```sh
sipath-dffram build 256x32 runs/dual-compiler --variant 1RW1R --banked-dual-read \
    --dffram-root "$DFFRAM_ROOT" --pdk-root "$PDK_ROOT" > dual.yaml
sipath run dual.yaml runs/dual-child
```

The top is `RAM256_1RW1R`. Both outputs are registered. For 512 bytes
use `128x32`. Banked embedded builds reserve met5 for the parent by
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

The `--routed-dir` import of the 128 × 32 candidate from DFFRAM #211 counted 4,096 storage bits and measured 27,377.67 bits/mm². The siPath Netgen signoff recipe below returned a unique LVS match and zero DRC or density markers. The peak antenna ratio was 1.77475×. siPath reported 13 nets above the nominal antenna limit, 9,637 slew violations, 8,421 capacitance violations and 385 fanout violations. [Netgen signoff recipe](#dual-port-signoff) · [Routed layout and timing measurements](https://github.com/shalan/DFFRAM/blob/cc090928479d9bc93576f9ba171fd26d1431e1c9/benchmarks/orram/compiler-feedback.csv)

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
Use the same entry when reusing pregenerated views.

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

### Use a pregenerated 1RW1R macro

DFFRAM #207 supplies separate experimental 128 × 32 and 256 × 32 bundles
with receiver diodes and short metal jumps. Each has a matching siPath
`macro.yaml`, LEF, GDS, extracted SPICE, routed gate netlists and nine
Liberty and SDF corners. From the directory containing the parent YAML,
download the 1 KiB bundle and its manifest. For 512 B, set
`master=RAM128_1RW1R` and use seven address bits in the parent RTL.
[View inventory, checksums and verification](https://github.com/shalan/DFFRAM/blob/ef8e15abcc44b5109de6b35334cb7865f8322989/benchmarks/orram/receiver-diodes.md#downloading-the-verified-macro-views)

```sh
master=RAM256_1RW1R
rev=ef8e15abcc44b5109de6b35334cb7865f8322989
base="https://raw.githubusercontent.com/shalan/DFFRAM/$rev/benchmarks/orram/receiver-layouts"
mkdir -p "views/$master"
curl -fL "$base/$master/macro.yaml" -o "views/$master/macro.yaml"
curl -fL "$base/$master-views.tar.xz" -o "$master-views.tar.xz"
tar -xf "$master-views.tar.xz" -C views
(cd "views/$master" && sha256sum -c SHA256SUMS)
```

Instantiate the master as in the Verilog example above. Both manifests
record failed electrical signoff. For a parent placement experiment, opt
in on that instance in the parent YAML.

```yaml
macros:
  - inst: u_ram
    views: views/RAM256_1RW1R
    allow_failed_signoff: true
```

siPath loaded both bundles in separate test parents, synthesized the RTL
and placed the correct master as a locked block. Each parent resolved all
nine Liberty corners. The parent runs ended at macro placement.
[Parent binding and electrical check results](https://github.com/shalan/DFFRAM/blob/ef8e15abcc44b5109de6b35334cb7865f8322989/benchmarks/orram/receiver-diodes.md#importing-the-repaired-macro-in-sipath)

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

The 2026.12.12 banked compiler and the receiver-diode follow-up produced
different layouts. The plugin imported both sets of met4 routes, counted
4,096 and 8,192 storage bits and checked both 32-bit read buses. Density
uses stored bits divided by the full routed die area. The worst antenna
multiple is the measured ratio divided by the applicable foundry limit.

| Routed dual-port child | Layout | Bits/mm² | Antenna nets / pins | Worst antenna multiple |
| --- | --- | ---: | ---: | ---: |
| 128 × 32 | Original (#206) | 27,377.67 | 31 / 51 | 4.8198× |
| 128 × 32 | Receiver repair (#207) | 27,080.08 | 0 / 0 | 0.993325× |
| 256 × 32 | Original (#206) | 26,749.94 | 87 / 121 | 7.01595× |
| 256 × 32 | Receiver repair (#207) | 26,282.83 | 0 / 0 | 0.963× |

Both repaired children passed RTL, routed-gate simulation (896 checked
reads and 128 masked writes per size), KLayout and Magic DRC, stream-out
XOR and Netgen LVS. Extracted setup and hold passed at 16.5 ns in all nine
corners. siPath electrical signoff remains open on slew, capacitance and
fanout. The 1 KiB child reported 19,609, 16,903 and 787 flags respectively.
[Original benchmarks](https://github.com/AUCOHL/DFFRAM/blob/main/benchmarks/orram/1rw1r.md) ·
[Repaired layouts and comparison with registered ORRAM](https://github.com/shalan/DFFRAM/blob/ef8e15abcc44b5109de6b35334cb7865f8322989/benchmarks/orram/receiver-diodes.md)

The 32 × 32 embedded child also passed KLayout DRC and Netgen LVS. We
stopped a separate exploratory KLayout LVS run on a 32 × 32 child after
31 minutes without a result.

To reproduce the Netgen results, use this signoff entry in the generated
child YAML and run `sipath run` on that child.

```yaml
- step: signoff
  variants:
    - checks: [drc, density, lvs_netgen, antenna, setup, hold, drv, annotation, unconstrained, harness]
      require: [drc, density, lvs_netgen, antenna, setup, hold, drv, annotation, harness]
```
