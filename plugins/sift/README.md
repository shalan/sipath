# SiFT — design-for-test for sipath

**SiFT** (*Silicon Fault Test*) is a [sipath](https://github.com/shalan/sipath)
plugin that adds scan insertion, test pattern generation and pattern replay to
sipath's RTL-to-GDS flow. It lives in sipath's repository as its own
package (`plugins/sift`, distribution `sipath-sift`): sipath does not depend
on it, and it brings its own tools image. M0 and M1 are done (scan, stuck-at
ATPG, replay on the routed netlist; design rules with test-mode fixes,
equivalence and test-mode timing checks, STIL, testbench and report). M2 is in
progress: several chains, clock domains, a test-time target, boundary scan with
a TAP, and the chains through JTAG with an SVF so far.

## Steps and checks

| step | after | kind | does |
|---|---|---|---|
| `sift_prep` | `synth` | tool | boundary scan and the TAP when enabled (below); DFT design rules and test-mode fixes (below); scan ports (`scan_en`, `scan_in_<k>`, `scan_out_<k>`, `test_mode` when a fix needs it); hold constraints; the pattern estimate for a test-time target; `sift.json` |
| `sift_scan` | `floorplan` | OpenROAD | `scan_replace`; excluded and `dont_touch` instances keep their flip-flops |
| `sift_stitch` | `place` | OpenROAD | `execute_dft_plan`, `scan_opt -rebalance_chains`, lockup latches between clocks; chains traced and recorded (below) |
| `sift_atpg` | `signoff` | tool | the routed netlist's capture cycle cut at the scan flops, BLIF by Yosys, Quaigh ATPG and simulation |
| `sift_replay` | `sift_atpg` | tool | writes the patterns for a tester (`patterns/<top>.stil`) and a self-checking testbench (`patterns/sift_tb.v`, data in `patterns/data`), then runs that testbench on the routed netlist: every pattern on Verilator with cell models from Liberty, a sample on Icarus with the PDK's models; with boundary scan, the JTAG self-test too |

Signoff checks (required; skipped in a flow without SiFT): `sift_chain`, each
chain traced on the final netlist cell for cell as stitched; `sift_equiv`, the
final netlist with scan enable and scan-in at 0 proven equal to the netlist
before DFT (flip-flops matched by name, Yosys); `sift_timing`, shift and capture
modes through sipath's own signoff STA at every corner (setup, hold, slew,
capacitance, fanout), from SDC that SiFT writes (`sift_shift.sdc`,
`sift_capture.sdc`; settings in `extensions.sift.timing`). Scores: `sift_done` (for SiFT's tool steps; sipath's
`auto` score knows only its own), `sift_shortest_chains`, `sift_best_coverage`,
`sift_least_test_time`. Metrics: `sift_*` in every attempt.

## Design rules and test-mode fixes

`sift_prep` judges the synthesized netlist as scan test will run it: shift
(scan enable 1) and capture (scan enable 0), test mode 1, held inputs at their
values, with constants propagated through the Liberty functions. It adds logic
for what it can fix, all of it transparent with `test_mode` at 0 (which
`sift_equiv` proves), then runs the rules again on the result:

| rule | finds | fix |
|---|---|---|
| `async_internal` | an asynchronous set or reset made by logic | an OR / AND-NOT gate with `test_mode` holds it inactive |
| `clock_gate` | an integrated clock gate that may stop the clock while shifting | its test enable on `scan_en`, or the library's clock gate with one swapped in, or an OR on its enable |
| `clock_internal` | a clock made by logic (a divider) | a mux selects the test clock (`pins.test_clock`, default the first SDC clock) |
| `latch` | a latch not transparent in test mode | `test_mode` forces its enable active |
| `x_source` | a macro output reaching logic | `test_mode` forces it to 0 |
| `async_input` | a set or reset driven by an input | held inactive during test (info) |
| `black_box`, `comb_loop`, `x_output` | a cell with no Liberty view, a combinational loop, a macro output on a primary output | none: errors (mask the output for `x_output`) |
| `non_scannable`, `undriven` | a flip-flop with no scan equivalent, a net with loads and no driver | none: warnings |

Fixes can be turned off (`extensions.sift.fix: false`); the findings are then
errors. `examples/dftbad_sift.yaml` has one of each fixable structure.

## Report and verdict

`sift_replay` also writes `sift_report.md` and `.html` (linked from sipath's
`report.md` under Files) and logs one line such as `DFT PASSED; 2 notes` (a warning
unless it passed; `sipath run -v` shows it always). The attempt's outputs keep it as `sift_verdict`.
The report opens with the DFT verdict, judged the way sipath judges a run:
design rules, `sift_chain`, `sift_equiv`, `sift_timing`, stuck-at coverage
(against `extensions.sift.atpg.min_coverage` when set) and replay each pass,
fail, are inconclusive or omitted; any failure fails it. Then the limits of
what was checked (patterns not replayed, excluded flops, macros blocked, latches
made transparent), the fixes and findings, chains, test-mode timing, coverage
by fault class, and test time and data volume. sipath has no hook yet for a
plugin's own report section, so this is a separate page.

## Patterns for a tester

`sift_replay`'s `patterns/` directory is the deliverable. Both files describe
the same cycles: period `extensions.sift.replay.period` (100 ns), inputs at 0,
outputs strobed at 40 %, clocks high from 50 % to 90 %. Each pattern is a
`load_unload` (scan enable 1, one cycle per shift of the longest chain; the
previous pattern's response comes out meanwhile) and a `capture` (scan enable 0,
one cycle). Scan data are pin values (inversions on the chain applied), first
character shifted first; X marks bits nobody compares. Held inputs keep their
value throughout.

```bash
iverilog -g2012 -o tb patterns/sift_tb.v <netlist> <cell models>
vvp tb +dir=patterns/data            # +start=N +np=M for a slice
```

## Use

```bash
# from the repository root
python3 -m pip install -e . -e plugins/sift
docker build -t sipath-sift-tools:0.1.0 plugins/sift/docker   # sipath's locked image + Quaigh
python3 -m sipath run plugins/sift/examples/gcd8_sift.yaml runs/gcd8_sift
```

A design file loads the plugin and configures it under `extensions.sift`:

```yaml
plugins: [sipath_sift]
extensions:
  sift:
    chains: {max: 4, clock_mixing: no_mix}
    exclude: [u_ro_*]
    constraints: {hold: {mode_sel: 0}, mask_outputs: [dbg_*]}
```

Quaigh runs in `sipath-sift-tools:0.1.0` when sipath uses Docker
(`$SIFT_TOOLS_IMAGE` overrides it); with native tools it must be on `PATH`.

## Chains and clock domains

`sift_prep` makes scan ports for `chains.max` chains; a `sift_stitch` variant may
use fewer (`max_chains`), and the scan-outs it leaves unused are driven low by a
tie cell. OpenROAD's `-max_chains` is only a bound, so `sift_stitch` searches the
shortest `-max_length` for which OpenROAD's own plan has at most that many
chains (each clock domain is split on its own).

Clock domains are a clock port and an edge. `clock_mixing: no_mix` (the
default) keeps each in its own chains, so it needs at least as many chains as
domains. `clock_mix` lets chains cross them: falling-edge flops must come first
in a chain (a rising-edge flop feeding a falling-edge one loses a bit on every
shift pulse; `sift_stitch` stops if OpenROAD's order has one), and where a chain
passes between two clocks on the same edge, `sift_stitch` adds a lockup latch
(`sift_lockup_<k>`): it closes on the launching flop's clock edge and opens half
a cycle later, so the next flop gets the old value whatever the skew between the
two clock pins. It adds no shift cycle; the chain check, equivalence and test
view see through it. In mixclk's single chain, 5 ns of skew between the clocks
breaks shifting without the latches and does not with them.

With `chains.test_time_ms`, `sift_stitch` picks the chain count itself: the
fewest chains (up to `chains.max`) whose test time at `replay.period` meets the
target. The pattern count hardly depends on the chains (gcd8: 45 patterns with 1
or 4), so `sift_prep` estimates it once, with Quaigh on the prepared netlist and
every flop scanned, and `sift_stitch` adds 10 % to it. Test time is
`(patterns × (L + 1) + L) × period` for a longest chain of L. The report compares
the final test time with the target (gcd8, 0.05 ms: 4 chains of 7, 0.034 ms).
Without a target, `sift_least_test_time` among `sift_stitch` variants always
picks the most chains.

In capture every clock pulses once (rising at 50 % of the cycle, falling at
90 %), so falling-edge flops capture after the rising-edge ones have changed.
The test view models this in two phases: the logic is repeated for the
falling-edge flops with the rising-edge flops' next state. Patterns and
expected values are exact; faults on the repeated gates count as their own,
so coverage is approximate in such designs (the report says so).

## Boundary scan

`boundary_scan: {enable: true}` puts an IEEE 1149.1 boundary register and a TAP
around the design in `sift_prep`:

```yaml
extensions:
  sift:
    boundary_scan: {enable: true, exclude: [dbg_*]}
    tap: {idcode: '0x1234567f', pins: {tck: tck, tms: tms, tdi: tdi, tdo: tdo, trst_n: trst_n}}
```

Every functional pin gets a BC_1 cell, except clocks, inputs that drive
asynchronous set/reset straight (scan test holds those at the pin), SiFT's test
ports, the TAP's pins and `exclude`. The TAP (`sipath_sift/rtl/sift_jtag.v`,
written for SiFT from the standard) has a 4-bit instruction register with
EXTEST 0000, SAMPLE/PRELOAD 0001, IDCODE 0010 (selected after reset), INTEST
0011 and BYPASS 1111. Yosys maps the TAP and the cells on the design's library
with the core as a black box; the result is merged into the flat netlist
(instances `sift_jtag_<n>`), and `sift_prep` writes `<top>.bsdl`.

The TAP's flip-flops stay out of the scan chains. During scan test trst_n is
held low, so the TAP sits in Test-Logic-Reset and every cell passes its pin
straight through; the design rules and the test view treat a flop held in clear
or preset as a constant. `sift_equiv` holds the TAP the same way, so it proves
the functional design unchanged through the cells. `sift_replay` then runs a
JTAG self-test through the TAP pins alone on the routed netlist with the PDK's
cell models: IDCODE after reset, the instruction capture value, BYPASS, SAMPLE
on every cell, PRELOAD then EXTEST (outputs hold while a new pattern shifts,
change at Update-DR), and INTEST (the core's inputs come from the cells). The
report has a line for it. gcd8 (`examples/gcd8_jtag_sift.yaml`): 26 cells, 111
TAP and cell flip-flops, 73 of 73 checks; coverage and scan replay unchanged.

### The chains through JTAG

`access: both` (with boundary scan) adds a sixth instruction, SCAN 0100, which
puts the chains behind the boundary register: TDI, the boundary cells, chain 0,
..., the last chain, TDO. The chains keep their own ports as well. The BSDL
lists SCAN as a private instruction.

```yaml
clock_nets: [sift_c_clk]          # the clock tree starts at the SCAN clock mux
extensions:
  sift:
    access: both
    boundary_scan: {enable: true}
```

Under SCAN the core's clocks come from TCK, gated by the TAP so they pulse only
in Capture-DR and Shift-DR; inputs that drive a reset are forced inactive and
test mode is on (an OR with the TAP's select). The input cells drive the core
from their shift stage, so a pattern's input values shift in with it, and the
output cells capture the core's outputs. `sift_stitch` adds the hookup after
stitching: per chain a mux on the scan-in (the port, or the previous segment
under SCAN) and a lockup latch open while TCK is low, an OR of the scan enable
with the TAP's, and the TAP's return from the last chain's scan-out. Only
rising-edge scan flops can sit behind the TAP; `sift_stitch` refuses others
(mixclk: use `direct`).

Each core clock goes through a library mux (`sift_jtag_scan_clkmux_<k>`) that
drives `sift_c_<clock>`. sipath builds clock trees from the clock ports or the
design's `clock_nets`, and a tree from the port would end at the mux, so
`sift_prep` asks for `clock_nets: [sift_c_<clock>, ...]`.

`sift_replay` writes `patterns/<top>.svf`: TRST, the TAP to Run-Test/Idle,
`SIR 4 TDI (4)`, then one `SDR` per pattern with TDI, TDO and MASK. Each SDR
unloads the previous pattern (its Capture-DR is that pattern's capture) and
loads the next; the last one only unloads. The unload checks the chains and the
output cells; input cells are masked. It also replays the first
`replay.jtag_sample` patterns (default 8, 0 for all) through the TAP pins alone
on the routed netlist with the PDK's models, and the report has a line for it.
gcd8: a 54-bit register, 44 patterns, 0.27 ms at a 100 ns TCK. dftbad (5
test-mode fixes): 52 bits, 17 patterns. An independent player that walks the
TAP from the SVF text alone, with every input but the TAP pins at 0, matched
all 1,628 and 714 checked bits; a flipped TDO bit failed.

### JTAG only: no test pins

`access: jtag` reaches the chains through the TAP alone: scan enable, the
scan-ins and scan-outs and test mode are internal nets, so the design gains no
pin but the TAP's (none at all when the TAP is on existing pins, below).
`sift_prep` drives test mode from the TAP's SCAN select (a buffer,
`sift_jtag_scan_tm_buf`); `sift_stitch` stitches to temporary ports, then the
hookup drives scan enable from the TAP (a buffer), wires each lockup latch
straight to its chain's scan-in, takes the TAP's return from the last chain's
scan-out, repoints OpenROAD's scan-chain records at those pins, and removes the
ports at the end of the step.

The analyses still work on ports. Each reads an *access view* of the netlist
(`sipath_sift/access.py`): every test net cut from its driver and made a port
again, a scan-out given an output port on its net. ATPG, the chain trace,
`sift_equiv`, `sift_timing` and the direct pattern replay read the view; the
JTAG self-test and the replay through the TAP run on the routed netlist itself,
which checks the hookup through the TAP pins alone. Timing of the chains in the
TCK domain is not checked yet: `sift_timing` times the view's direct access.

The TAP's pins can be bits of the design's own ports, a harness's pads, that
nothing uses: inputs that nothing loads, and for TDO an output driven by a
constant or straight from an input port (a harness's loopback), which the TAP
then drives instead. `tap.pins.tdo_oeb` names the pad's active-low output
enable, driven from the TAP's `tdo_en`. `boundary_scan.include` limits the cells
to the pads you use. With pins on port bits the BSDL lists the pads as scalar
ports (`gpio_in[9]` becomes `gpio_in_9`), since BSDL's TAP ports must be bits,
and leaves the design's other pins out.

```yaml
clock_nets: ["sift_c_gpio_in[0]"]
extensions:
  sift:
    access: jtag
    boundary_scan: {enable: true, include: ["gpio_in[1]", "gpio_out[5]"]}
    tap:
      pins: {tck: "gpio_in[9]", tms: "gpio_in[10]", tdi: "gpio_in[11]", trst_n: "gpio_in[12]",
             tdo: "gpio_out[13]", tdo_oeb: "gpio_oeb[13]"}
```

A TCK in the design's SDC (a pad) is not a scan clock: `sift_prep` leaves the
TAP's pins out of the clocks it reads there.

### The OpenFrame template

```sh
python3 -m sipath new my_chip --template openframe_sift --set inputs=4 --set outputs=4
python3 -m sipath run my_chip/design.yaml
```

writes an OpenFrame project (harness `openframe`) whose wrapper keeps the
frame's ports exactly: pad 0 the clock, the core's inputs and outputs, then TCK,
TMS, TDI and TRST_N on the next four pads and TDO (with its output enable) on
the fifth, 1 + inputs + outputs + 5 ≤ 15 pads on the east edge. The flow runs
SiFT with `access: jtag`, boundary cells on the core's pads, ATPG and the SVF,
signoff, `precheck` and `integrate`. Parameters: `name`, `core`, `inputs`,
`outputs`, `chains`, `clock_ns`, `tck_ns`, `idcode`.

TCK is a CTS root next to the core's clock (`clock_nets`), and CTS places its
buffers 40 um apart: the TAP and the boundary cells sit within about 100 um,
where the default spacing leaves the tree without a level and its root over
the fanout limit. The 4-in/4-out example runs the whole flow: DFT PASSED, the
precheck's 12 checks pass (LVS and OEB included).

The STIL and the pattern testbench begin with a `test_setup` cycle that gives
held inputs their opposite value first: a reset held from power-up, like
trst_n, then has an edge a simulator sees.

## Limits of this release

- Full scan only: a flip-flop outside the chains must be held in clear or preset
  during test (the TAP's are), else `sift_atpg` stops. The TAP itself is not
  covered by ATPG; the JTAG self-test checks it. Macro outputs are blocked in
  test mode, not tested through; a macro's own logic is not tested.
- Verilator replay models macros by their pins (outputs 0) and refuses macros
  with bus pins and three-state cells (Icarus then replays everything).
- Every clock pulses together in capture (no per-clock capture).
- Inout ports: only ones the logic leaves alone (a harness's analog pads); the
  analyses stop on an inout that a cell uses.
- Boundary scan: no cells on inout pins (refused; with `include` they pass
  through), no observe-only cells, and TCK is not in the design's SDC: add a
  `create_clock` for it to time the TAP (the OpenFrame template does).
  Behind the TAP (`access: both` or `jtag`) only rising-edge scan flops, and
  `clock_nets` must name the SCAN clock muxes' outputs. With `access: jtag` the
  chains' timing is checked through the access view's direct ports, not from
  TCK.
- OpenROAD fills chains to the length limit: chains can differ by more than
  one flop (dftbad: 7, 7, 7, 5), with the longest chain as short as possible.

## Tests

```bash
python3 -m unittest discover plugins/sift/tests      # no tools, under a second
```

## License

Apache-2.0, as sipath. `examples/rtl/picorv32.v` is PicoRV32 (ISC, its
header kept); the gcd8 example uses sipath's own RTL.
