# DFFRAM plugin for siPath

This prototype builds a single-port SKY130 HD RAM from its word count and
width, or imports an existing routed run as a siPath child. DFFRAM owns
elaboration, structured placement and routing.
The plugin imports the exact run's OpenDB, gate netlist and SDC and registers
a `dffram_density` step through `sipath.plugins`. The step counts physical
storage cells, checks capacity against the top-level data pins and word count,
and measures the die area. siPath then runs extraction and its normal signoff.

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

To use an existing run, the equivalent import command is

```sh
sipath-dffram import runs/ram256-compiler/build/sky130A-sky130_fd_sc_hd-latch/RAM256/runs/child > child.yaml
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

After qualifying the RTL interface and the routed child, use siPath's
`harden` command to publish its views. A parent instantiates the actual
Verilog master, then binds that instance to the exported directory.

```sh
sipath harden child.yaml views/ram256x32-latch
```

```yaml
macros:
  - inst: u_ram
    views: views/ram256x32-latch
```

siPath resolves child views when loading the parent design. This makes macro
generation and qualification a separate child job. Its RTL-generator interface
supplies Verilog to synthesis. The build command takes the shape and storage
type of a byte-masked 1RW child. Reusing qualified builds across parents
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
