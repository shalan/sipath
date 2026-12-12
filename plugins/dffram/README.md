# DFFRAM plugin for siPath

This plugin builds a SKY130 HD 1RW or 1RW1R RAM from its word count and
width, or imports an existing routed run as a siPath child. DFFRAM owns
elaboration, structured placement and routing.
The plugin imports the exact run's OpenDB, gate netlist and SDC and registers
a `dffram_density` step through `sipath.plugins`. The step counts physical
storage cells, checks the width of each read bus against the input word width,
and measures the die area. siPath then runs extraction and its normal signoff.
A parent always sees a hard macro. If a views directory already exists for
the required shape and port configuration, bind the parent instance directly
to that directory as shown below.

## Run a child

Install siPath and the plugin from the root of the siPath checkout. Building
a child also requires a DFFRAM checkout, SKY130 open_pdks and a Python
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
With the experimental DFFRAM placer, add
`--word-rows byte --compact-read-drivers` to the build command to put
one word per row and its controls beside the corresponding byte. Use
`--word-rows edge` to put controls at the bank edge, or
`--word-rows paired` to place two words side by side. The compiler also
supports `--pack-control-columns` and `--balance-mux-rows` with its
hierarchical placer. These options require the corresponding DFFRAM branch.
[DFFRAM compiler changes](https://github.com/AUCOHL/DFFRAM/pull/206)

For a 1 KiB memory with a read/write port and an independent read port,
use the banked DFFRAM compiler from the companion draft.

```sh
sipath-dffram build 256x32 runs/dual-compiler --variant 1RW1R --banked-dual-read \
    --dffram-root "$DFFRAM_ROOT" --pdk-root "$PDK_ROOT" > dual.yaml
sipath run dual.yaml runs/dual-child
```

The top is `RAM256_1RW1R`. Both outputs are registered. For 512 bytes
use `128x32`. Banked embedded builds reserve met5 for the parent by
setting the signal routing ceiling to met4. If an older build allowed met5,
the importer checks the routed DEF. An unused met5 track grid is accepted.
Met5 wires, shapes or vias require a new embedded route.
[DFFRAM dual-port PPA and gate verification](https://github.com/shalan/DFFRAM/blob/shalan/orram-density-baseline/benchmarks/orram/1rw1r.md)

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
1 KiB. [Downloadable macro timing models and size limits](https://github.com/shalan/DFFRAM/blob/shalan/orram-density-baseline/benchmarks/orram/1rw1r.md#macro-timing-views)

siPath resolves child views when loading the parent design. This makes macro
generation and qualification a separate child job. Its RTL-generator interface
supplies Verilog to synthesis. The build command takes the shape and storage
type of a byte-masked 1RW or 1RW1R child. Reusing qualified builds across parents
would require keys for source, PDK, settings and tool revisions. Distinct
shapes also need distinct Verilog/LEF/GDS master names to coexist in one
parent. The current compiler uses the same `RAM32` master for multiple widths.
[siPath macro views contract](../../docs/design-files.md) ·
[siPath plugin registry](../../sipath/registry.py)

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
[32-bit measurements and placement](https://github.com/shalan/DFFRAM/blob/shalan/orram-density-baseline/benchmarks/orram/x32.md)

### Dual-port signoff

For 1RW1R, the build command produced a routed 32 × 32 embedded child.
For the larger benchmarks, `import --routed-dir` loaded the exact met4
comparison routes. The plugin checked both 32-bit read buses. Both larger
netlists passed the directed dual-read test and the 512-cycle checked workload.

| Routed dual-port child | Storage bits counted | Bits/mm² | siPath KLayout DRC | siPath Netgen LVS | Antenna violations |
| --- | ---: | ---: | ---: | --- | ---: |
| 128 × 32 | 4,096 | 27,377.67 | 0 | Match | 31 |
| 256 × 32 | 8,192 | 26,749.94 | 0 | Match | 87 |

These siPath checks used `lvs_netgen` as the LVS engine and kept the standard
antenna, timing and electrical requirements enabled. Full signoff failed on
antenna, maximum slew, capacitance and fanout. Both layouts also passed
the producer's Magic DRC, stream-out XOR and Netgen LVS.
[Dual-port physical checks, timing and power](https://github.com/shalan/DFFRAM/blob/shalan/orram-density-baseline/benchmarks/orram/1rw1r.md) · [Independent siPath results](https://github.com/shalan/DFFRAM/blob/shalan/orram-density-baseline/benchmarks/orram/1rw1r-sipath-checks.csv)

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
