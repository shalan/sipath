# SiPath layout gallery

These are physical implementations of the public examples at
[`2744d1d`](https://github.com/shalan/sipath/tree/2744d1d7eb3b54e5f34960e98c61d92ca9dacfbc).
Open a picture for the full render. The [source manifest](images/layouts/sources.json)
identifies each design, input GDS or ODB digest, attempt, tool image, PDK
release and run verdict. It also records the measurements behind the
placement, heatmap and coupling examples. Each verdict covers the checks
enabled for that design.

[Full die](#mcu8) · [Placement search](#gcd8) · [SRAM](#sram2) ·
[OpenFrame](#openframe) · [IHP](#ihp) · [eFPGA](#fabulous) ·
[UART](#uart-fifo) · [More designs](#more-designs) ·
[LibreLane import](#librelane-import) · [Reproduce](#reproduce)

## MCU8

[MCU8](../sipath/examples/mcu8.yaml) puts 39 pads around digital logic,
a memory, an ADC and a DAC on a 1.5 mm square SKY130A die. The two
views below show the die and the area inside its pad ring. Orange and
gold show the upper two metals. The fine teal lines are on met3.

| Complete die | Core detail |
|---|---|
| [![MCU8 pad ring and upper metal grid](images/layouts/previews/mcu8.png)](images/layouts/mcu8.png) | [![MCU8 memory and converter macros](images/layouts/mcu8-core.png)](images/layouts/mcu8-core.png) |

### Protecting a voltage reference

The same window in both layouts shows the low reference trace in teal.
In the second view two grounded traces run alongside it. Shield coverage
on this net was 65.76%. These renders show the physical wires. The
numbers below come from extraction over the **whole net**. The coupling report sums the worst
value for each pair of nets across the extracted corners.

| Guard and shields off | Guard and shields on |
|---|---|
| ![Single reference trace](images/layouts/unguarded-reference.png) | ![Parallel ground shields beside the reference](images/layouts/mcu8-reference.png) |

| Measurement on `ana.vref_lo` | Off | On |
|---|---:|---:|
| Worst coupling from digital nets | 31.07 fF | 0.09 fF |
| Total capacitance | 131.19 fF | 202.61 fF |

Both implementations passed the configured checks. The protected wire
picked up less coupling and more total load. On the high reference,
digital coupling still reached 11.23 fF. Check each reference separately.
SRAM and converter internals are abstracted during physical checks and
LVS checks several macros at their pins. See [analog routing](flow.md#analog-nets-route_analog)
and [verification limits](limits.md).

## GCD8

The [placement experiment](../sipath/examples/gcd8_macro_route_search.yaml)
starts from one floorplan. OpenROAD shows the three placement checkpoints
below. SiPath retained the two highest ranked placements plus the default,
built their clock trees, routed them and compared extracted setup slack.

| Default, 55% | 50% | 70% |
|---|---|---|
| ![Default placement](images/layouts/placement-55.png) | ![50 percent placement](images/layouts/placement-50.png) | ![70 percent placement](images/layouts/placement-70.png) |
| +3.854 ns setup | +4.069 ns setup | **+4.337 ns setup** |
| +0.175 ns hold | +0.122 ns hold | +0.177 ns hold |

[![Selected GCD8 routing](images/layouts/previews/gcd8.png)](images/layouts/gcd8.png)

The 70% branch reached signoff and exported views. The run passed with
a ten-cycle equivalence bound. Density is informational for an embedded
macro. Follow `decisions` and `parent` in `graph.json` to trace the
selected branch. See [recipe 17](examples.md#17-route-aware-search-an-openframe-wrapper-and-a-reusable-macro).

## SRAM2

[![Two facing SRAM banks with shared routing in the middle](images/layouts/sram2.png)](images/layouts/sram2.png)

The [8 KiB block](../sipath/examples/sram2.yaml) rotates two 4 KiB banks to
align their data pins across a 65 µm channel. Follow the shared bus through
the center. The configured checks passed. The GDS includes the memory layouts.
DRC and LVS check integration using abstracts for the SRAMs.

## OpenFrame

| User wrapper | Assembled chip |
|---|---|
| [![Wrapper with rows in the east strip](images/layouts/wrapper.png)](images/layouts/wrapper.png) | [![Integrated frame with pads and seal ring](images/layouts/previews/openframe.png)](images/layouts/openframe.png) |

The [OpenFrame example](../sipath/examples/openframe_gcd8_route_search.yaml)
uses a **four-bit** GCD and a 20 ns clock. Logic occupies a narrow strip
along the east edge. The assembly includes the seal ring.

The [template](../sipath/harnesses/sources/openframe/openframe_project_wrapper.def)
lists 917 pin entries. Four shapes repeat, and multiple supply shapes share
a terminal. The routed wrapper has 873 signal terminals and 14 supply
terminals. The harness check matched all 913 unique pin shapes.

Magic reported 567 pairs of shorted ports during extraction. Each pair
connects to the same per-pad loopback constant in the [wrapper RTL](../sipath/examples/rtl/openframe_gcd8.v).
For example, pad 0 is an input, so both `gpio_oeb[0]` and `gpio_dm0[0]`
connect to `gpio_loopback_one[0]`.

The run reports **OMITTED**. This recipe omits KLayout LVS at signoff and
requires Netgen LVS during ChipFoundry precheck. Netgen matched the
circuits uniquely. The structured ChipFoundry result marked all 12
required prechecks as passed. The text log also warned that the ERC
check returned `stat=4`. The detailed output-enable report recorded zero
errors and 29 warnings for unused GPIOs (15–43) without analog connections.

Optional Magic DRC and full-chip DRC were disabled. The assembly checks
cover wrapper identity, placement and seal-ring geometry.
See the [scope of the checks](signoff.md#tapeout-precheck).

## IHP

[![Routing of the SG13G2 eight-bit adder](images/layouts/previews/ihp.png)](images/layouts/ihp.png)

[ADD8](../sipath/examples/ihp_add8.yaml) starts from a netlist on IHP
SG13G2. The blue, teal and orange traces show Metal1 through Metal4.
Its embedded-macro checks passed. Review density again in the parent die.

## FABulous

| Logic tile | Fabric |
|---|---|
| [![One hardened logic tile](images/layouts/previews/logic.png)](images/layouts/logic.png) | [![Routed fabric assembled from hardened tiles](images/layouts/previews/fabric.png)](images/layouts/fabric.png) |

The [FABulous example](../plugins/fabulous/examples/tiny.yaml) reuses the
Driver and Logic views. The plugin checks each tile against the source
grid in the final database. The fabric and tile runs passed.

## UART FIFO

[![UART and FIFO routing](images/layouts/previews/uart.png)](images/layouts/uart.png)

The [UART macro](../sipath/examples/uart_fifo.yaml) passed. Both maps
come from `route_digital.0` in this run. The two peaks can occur in
different bins. Ask an [MCP agent](agents.md#the-tools) to compare the
maps before requesting another placement.

| Placement density | Routing demand |
|---|---|
| ![Density peaks at 97 percent](images/layouts/placement.svg) | ![Routing peaks at 60 percent](images/layouts/routing.svg) |
| 97% peak, 90% hotspot threshold | 60% peak, no bin reached 100% |

## More designs

| Example | View and scope |
|---|---|
| [SRAM8](../sipath/examples/sram8.yaml) | <a href="images/layouts/sram8.png"><img src="images/layouts/sram8.png" width="380" alt="Eight placed SRAM banks"></a><br>Macro placement only. Seed 1 placed all eight banks. Seed 2 could not place the last bank. Signoff omitted. |
| [AES at 8 ns](../bench/workloads/aes_8ns/workload.yaml) | <a href="images/layouts/aes.png"><img src="images/layouts/aes.png" width="380" alt="Placed AES standard cells and power grid"></a><br>Placed cells and power grid. This visualization run ends before CTS with equivalence off. See the separate [routed benchmarks](benchmarks.md#three-flows-one-judge). |
| [Bambu CRC8](../plugins/bambu/examples/crc8.yaml) | [![CRC8 implemented from C](images/layouts/previews/crc8.png)](images/layouts/crc8.png)<br>Generated RTL from C at 32 MHz. The implementation passed its configured checks. |

## LibreLane import

One [public GCD8 workload](../bench/workloads/gcd8/workload.yaml), two
implementations. We generated a Classic 3.0.16 configuration, ran Classic,
then imported **that same JSON** into SiPath. All 16 explicit keys mapped.
The importer highlighted differences including a 45% estimated placement
density in Classic and a 55% default in SiPath. We kept the exported YAML
unchanged. Read the [migration guide](classic.md) before accepting defaults.

[![Settings in the Classic snapshot alongside the proposed SiPath settings](images/classic-report.png)](images/classic-report.png)

The table above is a capture of the HTML report with path fields excluded
from the optional snapshot. Both flows exited successfully. The
[common layout checks](benchmarks.md#three-flows-one-judge) re-extracted
each routed database with the same 10 ns SDC and SKY130A decks.

| Common measurement | Classic | Imported design in SiPath |
|---|---:|---:|
| Worst setup / hold slack (ns) | +3.370 / +0.181 | +3.769 / +0.177 |
| Cell area (µm²) | 2,308.46 | 1,680.36 |
| Routed wire (µm) | 4,098 | 3,875 |
| Estimated power (mW) | 0.439 | 0.425 |
| DRC / antenna violations | 0 / 0 | 0 / 0 |
| Slew / capacitance / fanout violations | 33 / 0 / 0 | 0 / 0 / 0 |
| Common layout verdict | Failed on slew | Passed |

[![Routed GCD8 after import](images/layouts/previews/imported.png)](images/layouts/imported.png)

[Machine-readable results and input hashes](images/classic-comparison.json)

This is one block with one run per flow. Power uses default vectorless
activity. The common checks use 0.75 ns maximum transition and fanout 10.
They assess the reconstructed layouts. The SiPath producer also reported
bounded RTL equivalence for ten cycles. Classic did not report equivalence.
The [main comparison](../README.md#results) uses a different SiPath
configuration.

## Reproduce

Use fresh work directories from the repository root. These runs used the
locked ARM64 Docker image and installed SKY130A and IHP PDKs. See
[setup](pdks-and-runtimes.md#setup). Results can change with revisions,
threads, runtime and design inputs. Check each verdict and its notes.

```sh
export SIPATH_RUNTIME=docker SIPATH_THREADS=6
sipath run mcu8 runs/mcu8
sipath run gcd8_macro_route_search runs/gcd8_macro_route_search
sipath run ihp_add8 runs/ihp_add8
sipath run sram2 runs/sram2
sipath run uart_fifo runs/uart_fifo
python3 -m scripts.docs.gallery_runs unguarded
python3 -m scripts.docs.gallery_runs aes
export SIPATH_THREADS=4
python3 -m scripts.docs.gallery_runs sram8
sipath run openframe_gcd8_route_search runs/frame
```

For the import comparison use an ARM64 host with the locked LibreLane
image. The benchmark can complete with a failed layout check. Inspect
`record.json` before continuing. Run the following from a clean checkout.

```sh
python3 bench/flow_compare.py gcd8 --out runs/classic --flows librelane --cpus 4
source_config=runs/classic/gcd8/default/librelane.0/config.json
sipath import librelane "$source_config" --analyze --report runs/classic/migration.html
sipath import librelane "$source_config" --strict --output runs/classic/design.yaml
```

Review the warnings and run `sipath run runs/classic/design.yaml runs/classic/imported`
with four threads. Then run `python3 -m scripts.docs.compare_import` once
to recheck the imported implementation under the same layout policy.
Read `runs/classic/recheck/comparison.json` for the two sets of measurements.

In a second environment follow the [Bambu](../plugins/bambu/README.md)
and [FABulous](../plugins/fabulous/README.md) setup instructions, including
their external tools. Run the CRC8 example in `runs/bambu` and the
FABulous fabric command on `plugins/fabulous/examples/tiny.yaml` in
`runs/fab`, with `SIPATH_THREADS=5`.

Back in the original environment, install `klayout==0.30.14` for the
gallery renderer. Run `python3 -m scripts.docs.render_gallery --dest runs/previews`.
KLayout shows selected routing layers from GDS. OpenROAD renders the
placement ODBs and leaves working files in `runs/gallery-renders`.
The renderer reads trusted local run directories, checks
the design artifact digests and follows the selected chain. Keep the
databases and logs locally. Only publish reviewed renders and metadata.
