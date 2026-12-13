# SiFT user guide

SiFT (*Silicon Fault Test*) adds design for test to a sipath flow: scan chains,
stuck-at test patterns, boundary scan with a JTAG TAP, and checks that all of it
works on the routed netlist before you tape out. This guide is the how-to; every
key and parameter is listed in the [reference](reference.md), which is generated
from the code.

Contents: [what you get](#what-you-get) · [install](#install) ·
[add SiFT to a design](#add-sift-to-a-design) · [reaching the chains](#how-the-tester-reaches-the-chains) ·
[chains](#chains) · [design rules](#design-rules-and-test-mode-fixes) ·
[test constraints](#test-constraints) · [boundary scan](#boundary-scan-and-the-tap) ·
[chains through JTAG](#the-chains-through-jtag) · [OpenFrame](#an-openframe-chip) ·
[signoff](#signoff-checks) · [outputs](#outputs) · [troubleshooting](#troubleshooting) ·
[limits](#limits) · [results](#results)

## What you get

A run with SiFT gives you, besides sipath's usual results:

- a netlist with scan flip-flops stitched into one or more chains, optionally
  behind a boundary register and a TAP;
- three signoff checks that must pass: the chains trace as stitched
  (`sift_chain`), the design is unchanged in functional mode (`sift_equiv`),
  and test mode meets timing at every corner (`sift_timing`);
- stuck-at patterns with their coverage, written for a tester as STIL, as a
  self-checking Verilog testbench, and, with JTAG, as SVF;
- the patterns replayed on the routed gate-level netlist, so the files you hand
  over are known to pass on the layout you tape out;
- a BSDL file when there is boundary scan;
- a DFT report with one verdict line.

## Install

SiFT is a separate package in sipath's repository (`plugins/sift`, distribution
`sipath-sift`). From the repository root:

```bash
python3 -m pip install -e . -e plugins/sift
```

```bash
docker build -t sipath-sift-tools:0.1.0 plugins/sift/docker
```

The image is sipath's locked tools image plus Quaigh, the ATPG engine. sipath
uses it when it runs tools in Docker; `$SIFT_TOOLS_IMAGE` names another. With
native tools, `quaigh` must be on `PATH`. Then run an example:

```bash
python3 -m sipath run plugins/sift/examples/gcd8_sift.yaml runs/gcd8_sift -v
```

`-v` prints SiFT's verdict line (`DFT PASSED; ...`) at the end. The examples:

| file | shows |
|---|---|
| `examples/gcd8_sift.yaml` | the smallest flow: one chain, scan ports |
| `examples/dftbad_sift.yaml` | a design with one of each fixable design-rule problem |
| `examples/mixclk_sift.yaml` | two clocks on both edges, lockup latches |
| `examples/gcd8_jtag_sift.yaml` | boundary scan, a TAP and the chains through JTAG |
| `examples/picorv32_sift.yaml` | a 1,596-flop CPU in one chain (the comparison with difetto); the guide's [chain section](#chains) shows its several-chain setup |

## Add SiFT to a design

Load the plugin, configure it under `extensions.sift`, and put SiFT's five steps
into the flow:

```yaml
plugins: [sipath_sift]
extensions:
  sift:
    chains: {max: 4}
flow:
- step: synth
- step: sift_prep        # design rules, test-mode fixes, scan ports, boundary scan
- step: floorplan
- step: sift_scan        # flip-flops become scan flip-flops
- step: physical
- step: place
- step: sift_stitch      # chains stitched on the placed design
- step: cts
- step: route_analog
- step: route_digital
- step: route_repair
- step: fill
- step: extract
- step: signoff          # runs sift_chain, sift_equiv and sift_timing with sipath's checks
- step: sift_atpg        # patterns from the signed-off netlist
- step: sift_replay      # patterns replayed; STIL, testbench, SVF, report
```

The order matters. The steps declare what they need: `sift_prep` needs a
netlist, `sift_scan` a floorplan, `sift_stitch` a placement, and `sift_atpg` a
signed-off netlist. Stitching after placement lets the chain order follow the
layout. Patterns come after signoff because they are generated from the netlist
that tapes out. SiFT's tool steps choose among their attempts by their own
score, `sift_done`; a flow item's `score:` overrides it.

`extensions.sift.enable: false` turns every SiFT step into a no-op, which gives
a run without DFT from the same design file to compare against.

## How the tester reaches the chains

`extensions.sift.access` decides which pins the tester uses:

| `access` | test pins added | needs | use it when |
|---|---|---|---|
| `direct` (default) | `scan_en`, `scan_in_<k>`, `scan_out_<k>`, and `test_mode` if a fix needs it | nothing more | the design is a macro or the chip has pins to spare |
| `both` | the scan ports and the five TAP pins | `boundary_scan.enable` | you want boundary scan, plus fast scan through the ports |
| `jtag` | none but the TAP's, and none at all if the TAP uses pads the design leaves unused | `boundary_scan.enable` | the chip has no pins to spare, e.g. OpenFrame |

With `direct` the chains run at the shift clock you choose. Through JTAG every
pattern goes through the boundary register at TCK, so test time is longer; see
[the chains through JTAG](#the-chains-through-jtag).

## Chains

`sift_prep` makes scan ports for `chains.max` chains. `sift_stitch` stitches at
most that many, or fewer when a variant asks with `max_chains`; it drives the
scan-outs it leaves unused low. OpenROAD treats the chain count only as an
upper bound, so `sift_stitch` searches for the shortest chain length at which
OpenROAD's plan has at most that many chains. OpenROAD fills chains up to that
length, so chains can differ by more than one flop (dftbad: 7, 7, 7, 5).

**Pick the chain count by test time.** Test time is
`(patterns × (L + 1) + L) × period`, where L is the longest chain and the
period is `replay.period` (default 100 ns). The pattern count hardly changes
with the number of chains (gcd8: 45 patterns with either 1 or 4), so more
chains are almost always faster. Set a target and SiFT chooses:

```yaml
extensions:
  sift:
    chains: {max: 8, test_time_ms: 0.05}
```

`sift_prep` estimates the pattern count once, by running Quaigh on the prepared
netlist with every flop scanned and compacting the result as `sift_atpg` will.
`sift_stitch` adds 10 % to the estimate and
takes the fewest chains, up to `max`, that meet the target. The report compares
the final test time with the target.

**Or compare variants.** Run `sift_stitch` as variants and let a score choose:

```yaml
extensions:
  sift:
    chains: {max: 16}
    atpg: {estimate: true}        # sift_prep estimates the pattern count
flow:
- step: sift_stitch
  variants: [{max_chains: 1}, {max_chains: 4}, {max_chains: 8}, {max_chains: 16}]
  score: sift_least_test_time
```

`sift_least_test_time` ranks attempts by shift cycles, (longest chain + 1) ×
patterns. On `sift_stitch` attempts the pattern count is `sift_prep`'s
estimate, so set `atpg.estimate` (it is on with `chains.test_time_ms`). Without
it, the attempts have no score and the step fails with `no score`.
`sift_shortest_chains` needs no estimate: it prefers the shortest longest
chain, then the least scan wiring. Since the pattern count hardly moves with
the chains, both usually pick the most chains. A target is the way to ask for
fewer.

**Clock domains.** A domain is a clock port plus an edge.

- `clock_mixing: no_mix` (the default) keeps each domain in chains of its own,
  so you need at least one chain per domain.
- `clock_mix` lets a chain cross domains:
  - falling-edge flops come first in the chain;
  - between two clocks on the same edge, `sift_stitch` adds a lockup latch
    (`sift_lockup_<k>`), which holds the bit for half a cycle so clock skew
    cannot corrupt it;
  - the latch adds no shift cycle.

  In mixclk's single chain, 5 ns of skew between the clocks breaks shifting
  without the latches but not with them.

In capture every clock pulses once: rising edges at 50 % of the cycle, falling
edges at 90 %. The test view models those two phases exactly. Faults on the
gates it repeats for the second phase count separately, so coverage in
mixed-edge designs is approximate, and the report says so.

**Leaving flops out.** `exclude: [u_sync_*]` keeps those instances as plain
flip-flops; so does `dont_touch` on the instance. A flop outside the chains must
be held in clear or preset during test, or `sift_atpg` stops (see
[limits](#limits)).

## Design rules and test-mode fixes

`sift_prep` checks the synthesized netlist the way scan test will run it:
shift and capture, `test_mode` at 1, held inputs at their values, constants
propagated through the cells' Liberty functions. For each problem it can fix,
it adds logic that is transparent when `test_mode` is 0 (`sift_equiv` proves
that later). It then checks the fixed netlist again.

| rule | finds | fix |
|---|---|---|
| `async_internal` | an asynchronous set or reset made by logic | an OR / AND-NOT with `test_mode` holds it inactive |
| `clock_gate` | a clock gate that may stop the clock while shifting | its test enable on `scan_en`, a library clock gate with one swapped in, or an OR on its enable |
| `clock_internal` | a clock made by logic (a divider) | a mux selects the test clock (`pins.test_clock`, default the first SDC clock) |
| `latch` | a latch not transparent in test mode | `test_mode` forces its enable active |
| `x_source` | a macro output reaching logic | `test_mode` forces it to 0 |
| `async_input` | a set or reset driven by an input | held inactive during test (info) |
| `black_box`, `comb_loop`, `x_output` | a cell with no Liberty view, a combinational loop, a macro output on a primary output | none: errors (mask the output for `x_output`) |
| `non_scannable`, `undriven` | a flip-flop with no scan equivalent, a net with loads and no driver | none: warnings |

`fix: false` turns the fixes off, and the findings become errors. To see the
findings without stopping, run `sift_prep` with `variants: [{strict: false}]`.
The findings are in the attempt's `sift_drc.json` and in the report.
`examples/dftbad_sift.yaml` has one of each fixable structure.

## Test constraints

```yaml
extensions:
  sift:
    constraints:
      hold: {mode_sel: 0, bist_en: 0}   # inputs held during test
      mask_outputs: [dbg_*]             # outputs never compared
```

Inputs that drive an asynchronous set or reset are added to `hold` on their
own, at their inactive value. A held input keeps its value for the whole test.
The STIL and the testbench begin with one `test_setup` cycle that gives every
held input its opposite value first, so that a reset held from power-up still
has an edge a simulator sees.

Name patterns (`exclude`, `mask_outputs`, `boundary_scan.include`) match a name
exactly first, then as a shell glob. A bus bit like `gpio_oeb[13]` therefore
matches itself, even though `[13]` would be a character class in a glob.

## Boundary scan and the TAP

```yaml
extensions:
  sift:
    boundary_scan: {enable: true, exclude: [dbg_*]}
    tap: {idcode: '0x1234567f'}
```

`sift_prep` puts an IEEE 1149.1 boundary register and a TAP around the design
and writes `<top>.bsdl`:

- **Which pins get a cell:** every functional pin gets a BC_1 cell, except
  clocks, inputs that drive an asynchronous set or reset directly, SiFT's own
  test ports, the TAP's pins and `exclude`. `include` limits the cells to the
  bits you name.
- **The TAP:** a 4-bit instruction register with EXTEST 0000,
  SAMPLE/PRELOAD 0001, IDCODE 0010 (selected after reset), INTEST 0011 and
  BYPASS 1111. `access: both` or `jtag` adds SCAN 0100, which the BSDL lists
  as private.
- **How it is built:** Yosys maps the TAP and the cells on the design's own
  library, with the core as a black box, and the result is merged into the flat
  netlist (instances `sift_jtag_<n>`). SiFT's TAP is written from the standard
  (`sipath_sift/rtl/sift_jtag.v`).
- **During scan test:** the TAP's flip-flops stay out of the chains, and
  `trst_n` is held low. The TAP therefore stays in Test-Logic-Reset and every
  cell passes its pin straight through.
- **How the TAP is tested:** ATPG does not cover it. Instead `sift_replay` runs
  a JTAG self-test through the TAP pins on the routed netlist: IDCODE, BYPASS,
  SAMPLE on every cell, PRELOAD and EXTEST, and INTEST.

**TAP pins on existing pads.** By default the TAP gets five new ports (`tck`,
`tms`, `tdi`, `tdo`, `trst_n`). On a harness with fixed pads, name bits the
design leaves unused instead:

- for the inputs, input bits that nothing loads;
- for TDO, an output bit driven by a constant or straight from an input (a
  loopback), which the TAP then drives instead;
- `tdo_oeb` names the pad's active-low output enable, which SiFT drives from
  the TAP.

```yaml
extensions:
  sift:
    access: jtag
    boundary_scan: {enable: true, include: ["gpio_in[1]", "gpio_out[5]"]}
    tap:
      pins: {tck: "gpio_in[9]", tms: "gpio_in[10]", tdi: "gpio_in[11]", trst_n: "gpio_in[12]",
             tdo: "gpio_out[13]", tdo_oeb: "gpio_oeb[13]"}
```

With pins on port bits, the BSDL lists those pads as scalar ports (`gpio_in[9]`
becomes `gpio_in_9`, since BSDL TAP ports must be single bits) and leaves the
design's other pins out.

**TCK and timing.** SiFT does not add TCK to the design's SDC. Add a
`create_clock` for it if you want the TAP timed, as the OpenFrame template
does. A TCK declared in the SDC is not taken for a scan clock.

## The chains through JTAG

With `access: both` or `jtag`, the SCAN instruction puts the chains behind the
boundary register: TDI, the boundary cells, chain 0, …, the last chain, TDO.

- **Clocks:** each core clock goes through a mux (`sift_jtag_scan_clkmux_<k>`)
  that switches it to TCK under SCAN, gated so it pulses only in Capture-DR and
  Shift-DR.
- **Reset and test mode:** inputs that drive a reset are forced inactive, and
  test mode is on.
- **Shifting:** the input cells drive the core from their shift stage, so a
  pattern's input values shift in with it, and the output cells capture the
  core's outputs.
- **Hookup:** `sift_stitch` adds, per chain, a mux on the scan-in and a lockup
  latch that is open while TCK is low. It ORs the scan enable with the TAP's,
  and routes the last scan-out back to the TAP.

**Clock trees.** Name the muxes' outputs in `clock_nets`, so that CTS builds
the tree from the mux rather than from the port. A tree from the port would end
at the mux:

```yaml
clock_nets: [sift_c_clk]        # sift_c_<clock> for each core clock
```

**JTAG only.** With `access: jtag`, scan enable, the scan-ins, the scan-outs and
test mode are internal nets, and test mode comes from the TAP's SCAN select.
`sift_stitch` stitches to temporary ports, wires the hookup straight to the
chains, and removes the ports at the end of the step. The checks and ATPG still
need ports, so they read an *access view*: the netlist with each test net cut
and made a port again. The JTAG self-test and the replay through the TAP run on
the real netlist, which checks the hookup through the TAP pins alone.

**SVF.** `sift_replay` writes `patterns/<top>.svf`:

- TRST, then the TAP to Run-Test/Idle;
- `SIR 4 TDI (4)` to select SCAN;
- one `SDR` per pattern, with TDI, TDO and MASK.

Each SDR unloads the previous pattern's response and loads the next pattern;
input cells are masked. The first `replay.jtag_sample` patterns (default 8; 0
for all) are also replayed through the TAP pins on the routed netlist.

Only rising-edge scan flops can sit behind the TAP; `sift_stitch` refuses
others. For mixclk, use `direct`.

## An OpenFrame chip

```bash
python3 -m sipath new my_chip --template openframe_sift --set inputs=4 --set outputs=4
```

```bash
python3 -m sipath run my_chip/design.yaml
```

This writes a ChipFoundry OpenFrame project whose wrapper keeps the frame's
ports exactly:

- **Pads:** pad 0 is the clock, then the core's inputs and outputs, then TCK,
  TMS, TDI and TRST_N, and TDO with its output enable on the fifth. That is
  1 + inputs + outputs + 5 ≤ 15 pads on the east edge.
- **DFT:** `access: jtag`, boundary cells on the core's pads, and as many
  chains as you ask for (`chains`), all behind the TAP.
- **Flow:** synthesis through signoff, ATPG and the SVF, then sipath's
  `precheck` and `integrate`.

Replace `rtl/<core>.v` with your own core, keeping its ports. The template's
parameters are listed in the [reference](reference.md#openframe_sift).

The template makes TCK a CTS root next to the core clock (`clock_nets`). It
also sets the CTS buffer spacing to 40 µm: the TAP and the boundary cells sit
within about 100 µm of each other, and with the default spacing the tree gets
no level and its root exceeds the fanout limit. The 4-in/4-out example runs the
whole flow:

- DFT PASSED;
- signoff clean at 9 corners;
- all 12 precheck checks pass, LVS and OEB included;
- about 17 minutes of signoff on 8 cores.

## Signoff checks

The three checks are registered as required, so sipath's `signoff` fails on any
of them. Each is skipped in a flow without SiFT.

| check | proves | fails when |
|---|---|---|
| `sift_chain` | each chain traced on the final netlist, cell for cell as `sift_stitch` recorded it | a repair step broke or reordered a chain |
| `sift_equiv` | with scan enable, scan-in and test mode at 0, the final netlist computes what the netlist before DFT computed: flops matched by name, every next state, clear, preset and output proven by Yosys, clocks traced | DFT changed the function; the report names the flop or output |
| `sift_timing` | shift (scan enable 1) and capture (the design's SDC, scan enable 0) through sipath's signoff STA at every corner: setup, hold, and slew, capacitance and fanout when signoff requires `drv` | a test-mode path fails |

`sift_timing` writes its SDC to the signoff attempt as `sift_shift.sdc` and
`sift_capture.sdc`. Settings are in `extensions.sift.timing`: the shift period
(default: the design's longest clock period), the scan port I/O delay, and the
modes to check. With `access: jtag`, the chains are timed through the access
view's ports, not from TCK.

## Outputs

| where | what |
|---|---|
| `sift_prep/<n>/sift.json` | SiFT's database: ports, exclusions, fixes, holds, pattern estimate (chains added by `sift_stitch`) |
| `sift_prep/<n>/sift_drc.json` | the design-rule findings: rule, severity, what, and the fix applied |
| `sift_prep/<n>/<top>.bsdl` | BSDL, with boundary scan |
| `signoff/<n>/sift_shift.sdc`, `sift_capture.sdc` | the test-mode SDC that `sift_timing` used; `sift_equiv*` its proof scripts and logs |
| `sift_atpg/<n>/patterns.json` | the patterns (compacted) and their expected responses |
| `sift_atpg/<n>/sift_faults.json` | every stuck-at fault with its class and the reason (see [fault classes](#fault-classes)) |
| `sift_atpg/<n>/patterns_tdf.json`, `sift_faults_tdf.json` | with `atpg.transition`: the transition patterns, and every transition fault with its class (see [transition faults](#transition-faults)) |
| `sift_replay/<n>/patterns/<top>.stil` | the patterns for a tester (IEEE 1450) |
| `sift_replay/<n>/patterns/sift_tb.v`, `patterns/data/` | a self-checking testbench for the patterns |
| `sift_replay/<n>/patterns/<top>.svf` | the patterns through JTAG, with `access: both` or `jtag` |
| `sift_replay/<n>/patterns/transition/` | with `atpg.transition`: `<top>_transition.stil`, its testbench and data |
| `sift_replay/<n>/sift_report.md`, `.html` | the DFT report |

**Timing of the pattern files.** The STIL and the testbench describe the same
cycles:

- period `replay.period`;
- inputs applied at 0, outputs strobed at 40 %;
- clocks high from 50 % to 90 %.

Each pattern is a `load_unload` (scan enable 1, one cycle per bit of the
longest chain, during which the previous response shifts out) followed by one
`capture` cycle. Scan data are pin values with the chain's inversions applied,
first character shifted first; X marks a bit nobody compares. To run the
testbench yourself:

```bash
iverilog -g2012 -o tb patterns/sift_tb.v <netlist> <cell models>
```

```bash
vvp tb +dir=patterns/data            # +start=N +np=M for a slice
```

**The report.** The report opens with the verdict, judged the way sipath
judges a run. Each of these passes, fails, is inconclusive or is omitted, and
any failure fails the verdict:

- design rules;
- the three checks;
- coverage (SiFT's test coverage), against `atpg.min_coverage` if you set it;
- replay;
- with `atpg.transition`: transition coverage, against
  `atpg.transition_min_coverage` if you set it, and the transition replay.

It then lists:

- the limits of what was checked (patterns not replayed, excluded flops,
  blocked macros, latches made transparent);
- the fixes and findings;
- the chains with their wirelength;
- test-mode timing;
- coverage, and every fault's class with the commonest reasons;
- test time and data volume.

sipath's `report.md` links to it. The verdict is also logged as one line and
kept in the attempt's outputs as `sift_verdict`.

**Metrics** (`sift_*` in every attempt, so sipath's tables and scores see them):

- `sift_drc_errors`, `sift_drc_warnings`;
- `sift_chain_max_length`, `sift_scan_wl_um`, `sift_unchained`;
- `sift_patterns` (after compaction), `sift_coverage` (Quaigh's figure);
- `sift_test_coverage`, `sift_fault_coverage`, `sift_faults_untestable`, `sift_faults_missed` (SiFT's grading);
- `sift_patterns_quaigh` (Quaigh's count before compaction);
- `sift_replay_failed`;
- with `atpg.transition`: `sift_tdf_test_coverage`, `sift_tdf_fault_coverage`,
  `sift_tdf_patterns`, `sift_tdf_untestable`, `sift_tdf_missed`, `sift_tdf_s`,
  `sift_tdf_replayed`, `sift_tdf_test_time_ms`.

### Fault classes

Quaigh reports only a total. With `atpg.faults` (on by default) `sift_atpg`
then grades the faults itself, on the routed netlist.

The faults are stuck-at 0 and stuck-at 1 on every input and output pin of every
cell in the test view (the capture cycle). Each is simulated against the
patterns, and each one the patterns miss gets a class:

| class | meaning |
|---|---|
| detected | a capture pattern shows it on an output or a scan flop |
| chain | only the chain test (shifting) shows it: the clock tree, a set or reset stuck active, the scan-enable tree stuck in its shift value, the scan path between flops |
| tied | untestable: the net is constant, or the design's own constants block every path from it |
| blocked | untestable in test mode: a held input or a masked output blocks it, or test mode bypasses it (a functional clock behind the test-clock mux, a reset forced inactive) |
| unused | untestable: no path to any output, or it reaches only what the test view does not model (a non-scan flop's clock, a transparent latch's enable) |
| redundant | untestable: ABC's SAT solver proves that no input shows it |
| undetected | testable (SAT finds an input that shows it), but no pattern does |
| aborted | SAT gave no answer within `atpg.sat_conflicts` |

The classes give two coverage figures:

- **Test coverage** is (detected + chain) / (all − tied − blocked − unused −
  redundant). This is the usual figure.
- **Fault coverage** is (detected + chain) / all.

SiFT's fault list is not Quaigh's: Quaigh counts collapsed faults on its own
network. `atpg.min_coverage` is judged on SiFT's test coverage, and the report
also shows Quaigh's figure, which is for Quaigh's patterns before compaction.
The simulation is checked against Quaigh's responses: they agree on every
compared bit (about 6 million on picorv32).

### Compaction

With `atpg.compact` (on by default, with `atpg.faults`), `sift_atpg` keeps only
the patterns needed to detect every fault that the whole set detects:

1. It keeps the patterns that alone detect some fault.
2. It covers the remaining faults greedily, taking the pattern that detects the
   most not-yet-covered faults each time.
3. It drops any kept pattern that the others make unnecessary.

It then re-grades the kept set, and stops with an error if a single detected
fault is lost. `patterns.json`, the STIL, the testbench and the SVF hold the
kept patterns; Quaigh's whole set stays in `quaigh.patterns`. `sift_prep`'s
pattern estimate is compacted the same way, so `chains.test_time_ms` and
`sift_least_test_time` see the count the chains will really carry.

Any undetected or aborted faults are listed by name in the report.

### Transition faults

With `atpg.transition: true`, `sift_atpg` also makes at-speed patterns for
transition faults, by launch-on-capture. Each pattern is:

1. a scan load at the shift period;
2. a cycle with scan enable 0 and no clock pulse;
3. two clock pulses one at-speed period apart. The first (launch) loads the
   next state, which makes nets switch; the second (capture) catches what the
   switching nets produce;
4. the scan unload, which compares the flops.

Inputs keep their values across both pulses and outputs are not strobed at
speed, so only the flops are compared. The at-speed period is the clock's period
in the design's SDC, or `at_speed.period`. With `at_speed.mode: external` (the
default) the tester gives the pulses on the clock port; with `occ` the chip
makes them (see [On-chip clock control](#on-chip-clock-control)).

The faults are slow-to-rise and slow-to-fall on every input and output pin of
every cell, the same sites as stuck-at. A slow-to-rise fault is detected when
the net is 0 after the load and stuck-at 0 after the launch changes a captured
flop.

`sift_atpg` makes the patterns itself, because Quaigh has stuck-at faults only:

1. **Random patterns**, in batches of 1,024 (at most
   `atpg.transition_random`), each fault dropped once a pattern detects it.
   On picorv32 random patterns detect about half the faults.
2. **Structure** settles some of the rest (see the classes below).
3. **One pattern per remaining fault from ABC's SAT solver**, on a miter of the
   two capture cycles with the launch condition. ABC's counterexample is the
   pattern; the inputs it leaves free are filled at random, and each new pattern
   is simulated against the faults still left. `atpg.jobs` ABC processes run in
   parallel; `atpg.transition_sat_conflicts` limits each proof.
4. **Compaction and grading** as for stuck-at, with the same check.

| class | meaning | counted |
|---|---|---|
| detected | a pattern launches it and the capture pulse catches it in a flop | yes |
| scan_path | only on the shift path: scan enable is 0 in both capture cycles, so shifting exercises it at shift speed only | excluded |
| clock | a clock or asynchronous set/reset net: a slow edge there is not a data-path transition | excluded |
| tied | the net never switches, or the design's own constants block it | excluded |
| blocked | test mode keeps the net constant (the scan-enable tree, held inputs) or blocks it, or only outputs (not strobed at speed) see it | excluded |
| unused | no path to any output | excluded |
| untestable | SAT proves that no loaded state launches and captures it (for example a pin a primary input drives: inputs do not change between the pulses) | excluded |
| undetected | testable, but no pattern detects it | against |
| aborted | SAT gave no answer within its limit | against |

Test coverage is detected / (all − excluded); fault coverage is detected / all.
Fault coverage is much lower than for stuck-at: the scan path, the scan-enable
tree and the faults launch-on-capture cannot launch are a large share of a
design.

The patterns go to `patterns_tdf.json`. `sift_replay` writes them as their own
STIL (a second waveform table, `_wft_fast`, at the at-speed period, clock high
from 25 % to 75 %), testbench and data under `patterns/transition/`, and
replays them like the stuck-at patterns. Replay checks each pattern's logic, not
its timing. The timing they test is that of `sift_timing`'s capture mode: the
design's SDC with scan enable 0, at the same period.

### On-chip clock control

A tester or a board often cannot pulse a clock pin twice at 10 or 24 ns. With

```yaml
clock_nets: [sift_occ_clk]      # one per clock: sift_occ_<clock port>
extensions:
  sift:
    at_speed: {mode: occ}
```

`sift_prep` puts a small block at each clock port (`at_speed.domains`, default
every SDC clock port that clocks scan flops), ahead of every load of the
port's net:

- a clock buffer at its input, so the clock pin's net has one load: no
  clock tree buffers that net, and on a pad far from the core (OpenFrame)
  five clock pins on it exceeded the slew limit;
- the library's latch-based clock gate on the functional clock;
- a mux that selects the slow test clock, a new port `pins.shift_clock`
  (default `sift_shift_clk`), while `test_mode & (scan_en | ~at_speed)`, and
  the gated functional clock otherwise;
- a controller on the functional clock: two flops that synchronize scan
  enable's fall, and a counter that then opens the gate for exactly two
  cycles. It is cleared while scan enable is 1.

A new port `pins.at_speed` (default `sift_at_speed`) chooses the capture: 0
for stuck-at (the slow clock pulses once, as before), 1 for transition. On
gcd8 the block is 15 cells, four of them flops. With test mode 0 the gate is
open and the mux passes the functional clock, so the chip runs as before.

What a tester does:

| step | test_mode | at_speed | scan_en | clocks |
|---|---|---|---|---|
| shift | 1 | either | 1 | slow clock pulses; the functional clock may run |
| stuck-at capture | 1 | 0 | 0 | one slow clock pulse |
| transition capture | 1 | 1 | 0 | the functional clock running; wait 8 of its periods, the block pulses twice |
| function | 0 | either | 0 | the functional clock |

Change scan enable only while the slow clock is low: the block's mux then
switches between two low clocks and cannot glitch. The block's output net
(`sift_occ_<clock>`) is where the clock tree starts, so the design must name it
in `clock_nets`; `sift_prep` stops with the names when it does not.

The rest of the flow follows:

- the block's flops are kept out of the chains and the test view (its
  outputs reach clock pins only), and the design rules skip it;
- `sift_equiv` holds the two new ports at 0 and test mode at 0, and treats the
  block's gate as a buffer once it proves the gate's enable is 1 there;
- `sift_timing`'s shift mode runs on the slow clock alone; its capture mode
  sets `at_speed` to 1, so the design's clocks reach the flops through the gate
  and the mux at their functional period, with the gate's clock-gating check;
- the stuck-at testbench and STIL shift and capture on the slow clock with the
  functional clock at 0. The transition testbench runs the functional clock
  free at the at-speed period, asynchronous to the slow clock; the transition
  STIL's capture is one vector with scan enable 0, then a `Loop 8` of
  functional clock pulses;
- `sift_replay` adds a pulse test on the final netlist with the PDK's models
  (`sift_occ_tb.v`, Icarus): it counts the edges and the narrowest phase at
  each block's output. Shift passes the slow clock only; each fall of scan
  enable gives exactly two pulses at four different phases to the functional
  clock, and none when scan enable rises; stuck-at capture is the slow pulse
  alone; test mode 0 passes the functional clock. The report's "clock control"
  item is its result.

#### Through JTAG

With `access: jtag` the chip has no test pins, so the TAP drives the block:

```yaml
clock_nets: [sift_occ_clk]
extensions:
  sift:
    access: jtag
    boundary_scan: {enable: true}
    at_speed: {mode: occ}
```

- the TAP gets a private instruction, SCAN_AS (0101), next to SCAN (0100).
  Both select the chains; SCAN_AS also turns at-speed capture on. Test mode
  is on under either;
- the block's slow clock is the TAP's gated TCK, the clock SCAN already uses
  for shift and capture. The wrapper puts no SCAN clock mux on a clock that
  has a block: the block's own mux does that job. `sift_shift_clk` and
  `sift_at_speed` become internal nets driven from the TAP, like test mode;
- stuck-at patterns run under SCAN as before: the block passes TCK's capture
  pulse at the end of Capture-DR;
- transition patterns run under SCAN_AS. Scan enable falls in Exit1-DR and
  rises in the next Shift-DR, at least five TCK periods later; the block
  gives its two pulses in that time, and TCK's own pulse in Capture-DR does
  not reach the flops. When five TCK periods are shorter than eight functional
  periods and one TCK, SiFT adds Run-Test/Idle cycles after each SDR
  (`RUNTEST n TCK` in the SVF). The output cells are not compared: they
  capture after the two pulses, and transition faults are not observed at
  outputs anyway.

The functional clock pin must run free during the whole transition test. SVF
cannot say that, so `<top>_transition.svf` states it in a comment; the
testbench (`sift_jtag_scan_tdf_tb.v`) drives it. `sift_replay` runs the first
`replay.jtag_sample` transition patterns through the TAP pins with the PDK's
models, as it does for stuck-at, and the report's "transition patterns through
JTAG" item is the result. The pulse test runs on the access view (the TAP's
nets cut into ports), so the TAP's side is checked by that replay.

`access: both` with the clock control is not supported yet.

## Troubleshooting

| message or symptom | cause and what to do |
|---|---|
| `sift_prep: N DFT design-rule error(s)` | Unfixable rules (black box, combinational loop, macro output on a pin) or `fix: false`. Read `sift_drc.json`; mask an `x_output`, or run `{strict: false}` to see everything first. |
| `access: jtag needs the TAP: set boundary_scan.enable` | `both` and `jtag` reach the chains through the TAP, so boundary scan must be on. |
| `max_chains N but sift_prep made scan ports for M` | Raise `chains.max`. The ports are made in `sift_prep`, before stitching. |
| `K clock domains need that many chains under no_mix` | Raise `chains.max`, or set `clock_mixing: clock_mix`. |
| `the chains through JTAG need rising-edge scan flip-flops` | Use `access: direct` for designs with falling-edge flops. |
| `inout port …: not supported in this release` | An inout that logic uses. Inouts nothing touches (analog pads) are skipped. |
| `sift_atpg` stops on a flop outside the chains | An excluded flop that is not held in clear or preset. Hold its reset in `constraints.hold`, or scan it. |
| signoff fails max fanout on the clock mux or TCK | CTS started at the port: name `sift_c_<clock>` (and a TCK pad) in `clock_nets`. In a small region, set the CTS step's `distance_between_buffers` (the OpenFrame template uses 40). |
| `sift_timing` slew violations on `scan_en` | Keep `sift_stitch`'s `buffer_scan_nets` on, or lower `scan_max_wire`. |
| `sift_equiv` fails | The final netlist does not compute what the netlist before DFT did. The report names the differing flop or output; a run that changed the netlist after `sift_stitch` (an ECO, a hand edit) is the usual cause. Keep the run and report it otherwise. |
| replay mismatches | The patterns do not pass on the routed netlist. This is a real bug; the log names the pattern and the bit. Keep the run and report it. |
| `no transition patterns: … clocks` or `… both clock edges` | Transition patterns are made for one clock domain with rising-edge (or only falling-edge) flops in this release; the stuck-at patterns are unaffected. The report lists transition coverage as omitted. |
| `no clock period in the design's SDC` | Set `at_speed.period` (ns). |
| `with at_speed.mode occ the clock trees start at the clock control's outputs` | Add the listed `sift_occ_<clock>` nets to the design's `clock_nets`. |
| `at_speed.mode: occ works with access: direct or jtag, not both, for now` | Use `access: jtag` (the TAP's SCAN_AS) or `direct`. |
| Quaigh not found | Build `sipath-sift-tools:0.1.0` (see [install](#install)), or put `quaigh` on `PATH` for native tools. |

## Limits

- **Full scan only.** A flop outside the chains must be held in clear or preset
  during test, as the TAP's flops are.
- **Macros:** their outputs are blocked in test mode, and a macro's own logic is
  not tested.
- **At speed:** launch-on-capture transition faults only, one clock domain,
  and not with flops on both clock edges. On-chip clock control works with
  `access: direct` or `jtag`, not `both`; clocks made
  by logic behind a test clock mux take the source clock's pulses, so their
  flops are tested at the source clock's period. No launch-on-shift, path-delay or
  small-delay patterns, and no compression yet.
- **Fault classes:** "chain" is judged structurally (the net is on the shift
  path, or it drives clock or set/reset pins of chain flops); the chain test is
  not simulated fault by fault.
- **One capture pulse:** every clock pulses together in capture; there is no
  per-clock capture.
- **Inout ports:** only ones the logic leaves alone.
- **Boundary scan:** no cells on inout pins and no observe-only cells.
- **Behind the TAP:** only rising-edge scan flops, and `clock_nets` must name
  the SCAN clock muxes' outputs.
- **JTAG-only timing:** with `access: jtag`, the chains' timing is checked
  through the access view's ports, not from TCK.
- **Verilator replay:** it models macros by their pins and refuses macros with
  bus pins and three-state cells; Icarus then replays everything, more slowly.
- **Tested on:** sky130 only (`sky130_fd_sc_hd`), on the designs below. Other
  libraries need scan equivalents for their flops, a mux, an OR, a tie cell and
  an active-low latch.

## Results

All on sky130 hd, through sipath's full flow and signoff:

| design | flops | access | chains | coverage | patterns | replay |
|---|---|---|---|---|---|---|
| gcd8 | 28 | direct | 4 × 7 | 97.27 % | 45 | 45/45, plus the independent STIL check |
| dftbad (4 test-mode fixes) | 26 | direct | 7, 7, 7, 5 | 98.65 % | 19 | 19/19 |
| mixclk (two clocks, both edges) | 24 | direct, `clock_mix` | 1 × 24, lockup latches | 99.03 % | 12 | 12/12, also with 5 ns of skew between the clocks |
| gcd8 with JTAG (26 boundary cells) | 28 | both | 2 × 14 | 97.39 % | 44 | 44/44; JTAG self-test 73/73; SVF checked by an independent player |
| picorv32 | 1,596 | direct | 16 × 97–100, chosen by `sift_least_test_time` among 1, 4, 8, 16 | 99.07 % | 3,121 (estimate 3,142) | 200 on Verilator, 64 on Icarus; test time 31.5 ms |
| OpenFrame example (4 in / 4 out) | 8 | jtag | 1 × 8 | 99.67 % | 6 | 6/6 direct and through JTAG; precheck 12/12 |

Fault classes from `sift_atpg`'s own grading. The runs are the example
design files (`examples/`) and picorv32 with `sift_least_test_time` (16 chains),
2026-12-12:

| design | Quaigh | faults on cell pins | detected | chain | untestable | missed | test coverage | fault coverage | grading |
|---|---|---|---|---|---|---|---|---|---|
| gcd8 | 97.25 % | 1,166 | 1,097 | 50 | 19 (16 blocked, 3 redundant) | 0 | 100 % | 98.37 % | 0.9 s |
| dftbad | 98.64 % | 616 | 550 | 45 | 21 (20 blocked, 1 unused) | 0 | 100 % | 96.59 % | < 0.1 s |
| mixclk | 99.03 % | 708 | 652 | 46 | 10 blocked | 0 | 100 % | 98.59 % | < 0.1 s |
| picorv32 | 99.07 % | 50,114 | 42,735 | 6,996 | 380 (350 tied, 30 redundant) | 3 | 99.99 % | 99.24 % | 9.2 s |

With compaction, the same runs keep 31 of 45 patterns (gcd8), 15 of 16
(dftbad), 11 of 12 (mixclk) and 1,148 of 3,121 (picorv32, 63 % fewer). Each
compacted set detects the same faults and passes replay. picorv32's test time
falls from 31.5 ms to 11.6 ms.

Transition faults (launch-on-capture, `atpg.transition: true`), same designs,
2026-12-12:

| design | at-speed period | faults | detected | excluded or untestable | missed | test coverage | fault coverage | patterns | replay | time |
|---|---|---|---|---|---|---|---|---|---|---|
| gcd8 | 10 ns | 1,166 | 1,021 | 145 (65 untestable, 44 blocked, 36 clock) | 0 | 100 % | 87.56 % | 57 | 57/57 on Verilator and Icarus | 4.3 s |
| dftbad | 10 ns | 616 | 356 | 260 (156 blocked, 66 untestable, 33 clock, 4 scan path, 1 unused) | 0 | 100 % | 57.79 % | 22 | 22/22 on Verilator and Icarus | 5.7 s |
| mixclk | | | | | | | | | refused: two clocks | |
| picorv32 | 24 ns | 50,114 | 38,930 | 11,181 (5,176 scan path, 2,215 untestable, 2,026 blocked, 1,064 clock, 700 tied) | 3 aborted | 99.99 % | 77.68 % | 1,473 (from 2,483) | all 1,473 on Verilator, 64 on Icarus | 193 s |

On picorv32, 7,168 random patterns detect 24,434 faults; 5,214 ABC runs make
the rest, and each SAT pattern detects the fault it was made for. None of the
2,215 faults proven untestable is detected by 65,536 more random patterns.
Replayed with one capture pulse instead of two, 53 of gcd8's 57 patterns fail,
so the expected values really are those of the second pulse. picorv32's
transition test takes 14.96 ms at a 100 ns shift period.

With on-chip clock control (`at_speed.mode: occ`, `clock_nets: [sift_occ_clk]`),
same designs, 2026-12-12; every run's DFT verdict passed:

| design | block | pulse test | transition patterns | transition test coverage | replay | at-speed capture timing |
|---|---|---|---|---|---|---|
| gcd8 | 14 cells on `clk` | 12/12 at 10 ns | 55 | 100 % | 55/55 on Verilator and Icarus; stuck-at 33/33 | +3.71 ns |
| dftbad (divided clock, clock gate) | 14 cells on `clk` | 12/12 at 10 ns | 21 | 100 % | 21/21 on Verilator and Icarus; stuck-at 17/17 | +4.09 ns |
| mixclk | 25 cells on `clk_a`, `clk_b` | 24/24 at 10 ns | refused: two clocks | | stuck-at 12/12 | +1.10 ns |
| picorv32 | 14 cells on `clk` | 12/12 at 24 ns | 1,465 | 99.99 % | all 1,465 on Verilator, 64 on Icarus | +10.89 ns |

Through JTAG (`access: jtag`, the TAP's SCAN_AS), 2026-12-13, both DFT PASSED:

| design | block | pulse test | transition patterns | through SCAN_AS | stuck-at through SCAN | JTAG self-test | at-speed capture setup |
|---|---|---|---|---|---|---|---|
| gcd8 (2 chains, 26 boundary cells) | 15 cells on `clk` | 12/12 at 10 ns | 58, 100 % | 8/8 | 8/8 | 73/73 | +3.52 ns |
| OpenFrame example (clock on a pad) | 15 cells on `gpio_in[0]` | 12/12 at 20 ns | 4, 100 % | 4/4 | 4/4 | 27/27 | +13.24 ns |

The OpenFrame run also passes the frame's precheck. On gcd8, the transition
patterns loaded under SCAN instead of SCAN_AS fail 8 of 8; with a 160 ns
functional clock and no Run-Test/Idle cycles 7 of 8 fail (scan enable rises
before the pulses), and with the 9 cycles SiFT computes for that clock all
pass.

On gcd8, holding `at_speed` at 0 or raising scan enable before the pulses
makes all 20 replayed patterns fail, and a block whose gate never closes fails
5 of the 12 pulse checks (6 pulses instead of 2) and 17 of 20 patterns.

picorv32's 350 tied faults are on `eoi`, an output that is constant 0 with
interrupts off. Its 3 missed faults are testable, and SAT found an input for
each, but none of Quaigh's patterns detects them.
