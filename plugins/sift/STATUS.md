# SiFT status

## M3 (pattern quality and at-speed) — started 2026-12-12

Exit: at least 20 % fewer patterns; transition-fault coverage reported on picorv32.

| task | state |
|---|---|
| F2 fault classes, untestable report | done: Quaigh gives only totals, so `sift_atpg` grades the faults itself (`faults.py`, `atpg.faults`, on by default): stuck-at 0/1 on every pin of every cell of the test view, simulated bit-parallel against the patterns (the simulation agrees with Quaigh's responses on every compared bit: 5,989,199 on picorv32, and the two-phase and gated-flop views). Each fault the patterns miss gets a class and a reason: chain (shift path, clock tree, set/reset stuck active), tied, blocked (held inputs, masked outputs, test-mode bypasses), unused, redundant (ABC `sat` on a miter of the fault's cone, already in the image), undetected, aborted. `sift_faults.json`, a Faults section in the report, test and fault coverage in the verdict line, metrics `sift_test_coverage`, `sift_fault_coverage`, `sift_faults_untestable`, `sift_faults_missed`. Full flow: gcd8 100 % test coverage (3 redundant), dftbad 100 %, mixclk 100 %, picorv32 99.99 % of 50,114 faults (350 tied on `eoi`, 30 redundant, 3 testable faults Quaigh's patterns miss), graded in 9.2 s; none unexplained. `atpg.min_coverage` is still judged on Quaigh's figure. Coverage per hierarchy (F6) is left out: the routed netlists are flat |
| F1 compaction (at least 20 % fewer than 3,121 on picorv32) | done, M3's pattern exit met: with the grading's per-fault detection masks, `sift_atpg` keeps only the patterns needed to detect every fault the whole set detects (the patterns that alone detect a fault, a greedy set cover of the rest, then any kept pattern the others make unnecessary dropped), re-grades the kept set and stops if one detected fault is lost (`atpg.compact`, on by default). No change to Quaigh: 0.0.6 has no command to grade given patterns, so SiFT's grading judges, and `atpg.min_coverage` is now judged on SiFT's test coverage. `sift_prep`'s estimate is compacted the same way. Full flow: picorv32 3,121 to 1,148 patterns (63 % fewer), the same 42,735 faults detected, 99.99 % test coverage, test time 31.5 to 11.6 ms, replay passes (200 on Verilator, 64 on Icarus), estimate 1,161; gcd8 45 to 31, dftbad 16 to 15, mixclk 12 to 11, all replayed on Verilator and Icarus. Compaction takes about 10 s on picorv32 |
| F2 transition faults, launch-on-capture (phase A of DESIGN_M3_ATSPEED) | done, M3's exit met: `atpg.transition` (off by default). Quaigh 0.0.6 has stuck-at only, so SiFT makes them (`faults_tdf.py`): two copies of the capture cycle (frame 2's flops take frame 1's next state, inputs held, only the flops observed), slow-to-rise/fall on every cell pin; random patterns with fault dropping, structure, then one pattern per remaining fault from ABC (`sat; write_cex -n` on a two-frame miter with the launch condition), compaction and a re-grade. Classes: detected, scan_path, clock, tied, blocked, unused, untestable (SAT), undetected, aborted. The tester gives the two pulses at the SDC period (`at_speed.mode: external`); `patterns_tdf.json`, its own STIL (`_wft_fast`) and testbench under `patterns/transition/`, replayed like stuck-at; report section and verdict items. Full flow: picorv32 99.99 % test coverage (77.68 % fault coverage) of 50,114 faults at 24 ns, 1,473 patterns, 193 s, all replayed on Verilator, 64 on Icarus, 14.96 ms test time; gcd8 100 % in 57 patterns, dftbad 100 % in 22, both replayed on Verilator and Icarus; mixclk refused (two clocks). None of the faults proven untestable is detected by 65,536 more random patterns; replayed with one pulse, gcd8's patterns fail (53 of 57). Deviation from the design: one clock domain only (the design said one domain per capture); no example has several rising-edge domains |
| H2 on-chip clock control (phase B of DESIGN_M3_ATSPEED) | done for `access: direct`: `at_speed.mode: occ`. `sift_prep` puts a block at each clock port (`occ.py`): the library's latch-based clock gate, a library mux (slow clock `pins.shift_clock` while `test_mode & (scan_en | ~at_speed)`), and a controller (two synchronizer flops, a 2-bit counter, cleared by scan enable) that gives exactly two functional-clock pulses after scan enable falls; 14 cells on sky130 hd. New ports `sift_shift_clk`, `sift_at_speed`; the clock tree starts at `sift_occ_<clock>` (`clock_nets`). Rules, chains, test view and equivalence skip the block (equivalence proves its gate open with test mode 0); shift SDC on the slow clock, capture SDC at speed through gate and mux; stuck-at patterns on the slow clock, transition patterns with a free-running functional clock (STIL `Loop 8`); a gate-level pulse test in `sift_replay` (edges and narrowest phase at each block output: shift, at-speed capture at four phases, scan enable rising, stuck-at capture, function). Full flow, all DFT PASSED: gcd8 (55 transition patterns, 100 %), dftbad (divided clock and its clock gate behind the block, 21 patterns, 100 %), mixclk (two blocks, stuck-at only; 24/24 pulse checks), picorv32 (99.99 % transition test coverage, 1,465 patterns, all replayed on Verilator, 64 on Icarus; at-speed capture +10.89 ns at 24 ns, 9 corners). Negative tests on gcd8: at_speed held 0, or scan enable raised before the pulses, fails 20 of 20 patterns; a gate that never closes fails 5 of 12 pulse checks and 17 of 20 patterns. Deviations from the design: the slow clock is a new key `pins.shift_clock` (not a wider `pins.test_clock`); at-speed capture through the TAP (SCAN_AS) is not done, so `occ` needs `access: direct`; a clock made by logic behind a test clock mux takes the source clock's pulses |
| H2 at-speed capture through the TAP | done: `at_speed.mode: occ` with `access: jtag`. The TAP gets a private instruction SCAN_AS (0101): SCAN with `scan_as` on (test mode is on under both). The clock control's slow clock is the TAP's gated TCK (the wrapper puts no SCAN clock mux on its clocks), and `sift_shift_clk`, `sift_at_speed` and test mode become internal nets buffered from the TAP; the access view cuts them back into ports, so rules, test view, equivalence, timing and the direct replay are unchanged. Scan enable is low for 5 TCK periods between loads (simulated); SiFT adds Run-Test/Idle cycles when 8 functional periods and a TCK do not fit (`RUNTEST n TCK`). Transition patterns get their own SVF (`<top>_transition.svf`, the free-running functional clock stated in a comment) and a replay through the TAP pins with the PDK's models; output cells are not compared (transition faults are not observed at outputs). gcd8 (2 chains, 26 boundary cells): DFT PASSED, 58 transition patterns at 100 %, 8/8 through SCAN_AS, stuck-at 8/8 through SCAN, JTAG self-test 73/73, pulse test 12/12. Negative tests: the same patterns under SCAN fail 8 of 8; a 160 ns functional clock without idle cycles fails 7 of 8, with the 9 SiFT computes passes. The block now buffers its clock input (15 cells on gcd8): on OpenFrame the clock pad's net fed five of its clock pins at the 0.75 ns slew limit, and no clock tree buffers that net. OpenFrame example (clock on pad `gpio_in[0]`, TAP on pads 9-13, `access: jtag`): DFT PASSED, 4 transition patterns at 100 % (20 ns), 4/4 through SCAN_AS and 4/4 stuck-at through SCAN, JTAG self-test 27/27, pulse test 12/12, capture setup +13.24 ns; the frame's precheck and integration pass. `access: both` with the clock control is not done |

Seen on the way: sipath's synthesis equivalence now reports mixclk as inconclusive ("independent clock edges were not modeled"); earlier runs passed. SiFT's `sift_equiv` passes.

## After M2 — 2026-12-12

- Upstream fixes used: SiFT's tool steps declare `score="sift_done"` (sipath #196, for #158), so design files no
  longer need `score: sift_done` on them; the PDK's Verilog models are mounted with `sipath.tools.run.mount`
  (#196, for #159).
- IHP SG13G2, first run (gcd8, `access: direct`): design rules, `scan_replace` of all 28 flops (`dfrbpq_1` to
  `sdfrbp_1`; the image's library has scan flops for every flop type), one chain of 28, CTS, routing and
  extraction pass (setup +6.1 ns, hold +0.13 ns after CTS, 3 corners). Not further: sipath has no IHP signoff
  (no decks), so the SiFT checks, ATPG and replay cannot run. Two more gaps: (1) in Docker mode the IHP files
  exist only in the image, so sipath's RTL synthesis and `sift_prep`, which read the Liberty on the host, fail
  (FileNotFoundError on `/OpenROAD-flow-scripts/...`; filed as shalan/sipath#226); the run used a host copy of the image's platform tree and
  a PDK description pointing at it, and a netlist synthesized by Yosys in the image. (2) SiFT's JTAG hookup
  needs an active-low latch without reset; IHP has only `dllr`/`dllrq` (with reset), so `access: both|jtag`
  would stop in `sift_stitch` until SiFT accepts a latch with its reset tied off. An older IHP library (Fault's
  copy) has no `sdfrbp`, only `sdfbbp` with set and reset, which SiFT does not match to `dfrbp`.

## M2 (test architecture) — done 2026-12-11

Exit: picorv32 with chain count chosen by `sift_least_test_time`; an OpenFrame design with JTAG on GPIOs passes
ChipFoundry precheck.

| task | state |
|---|---|
| C2 several chains | done: chain length searched against OpenROAD's plan (its -max_chains alone makes one chain), unused scan-outs tied low; gcd8 4 x 7 and dftbad 7/7/7/5 through signoff, ATPG, replay and the independent STIL check (gcd8 367 cycles against 1,333 with one chain). picorv32 (1,596 flops) as four sift_stitch variants: 1 x 1,596, 4 x 399, 8 x 196-200, 16 x 97-100; chain wirelength 20.9, 23.7, 26.0 and 32.5 mm (difetto's one chain: 21.50 mm). `sift_shortest_chains` picked 16; through signoff (sift_equiv passed, 1,596 flops), 99.07 % coverage, 3,121 patterns, 31.5 ms at 100 ns (one chain would take 498 ms), 200 patterns on Verilator and 64 on Icarus pass. sipath's own RTL equivalence is inconclusive on picorv32 as in every earlier run |
| C2 clock domains, lockup latches | done on the new example mixclk (two clocks, both edges): no_mix one chain per domain; clock_mix one chain with falling-edge flops first and lockup latches between clocks on the same edge; capture modelled in two phases. Verilator, Icarus and the STIL check pass; 5 ns of skew between the clocks breaks shifting without lockups (159 and 162 mismatches) and not with them |
| C2 test-time target | done: `chains.test_time_ms`. Patterns hardly depend on the chain count (gcd8 45 with 1 or 4 chains), so `sift_prep` estimates them once (Quaigh on the prepared netlist, every flop scanned) and `sift_stitch` takes the fewest chains whose estimate plus 10 % meets the target; the report judges the final test time. gcd8 at 0.05 ms: estimate 42, 4 chains of 7, 45 patterns, 0.034 ms. Without a target `sift_least_test_time` still means the most chains |
| D1 boundary scan, D2 TAP | done: BC_1 cells on every functional pin but clocks, reset inputs and test pins; SiFT's own TAP (EXTEST, SAMPLE/PRELOAD, IDCODE, INTEST, BYPASS); Yosys maps it with the core as a black box and it is merged flat; BSDL. The TAP is held in reset during scan test (excluded from the chains, constant in the rules, the test view and sift_equiv). A JTAG self-test through the TAP pins runs in sift_replay on the routed netlist with the PDK's models. gcd8: 26 cells, 73/73 checks; dftbad: 26 cells, 87/87, with its test-mode fixes; equivalence, coverage, scan replay and the STIL check unchanged |
| F4 SVF, chains through JTAG | done: `access: both` adds a SCAN instruction (0100) with the chains behind the boundary register; TCK gated by the TAP clocks the core, resets forced inactive, test mode ORed with SCAN; `sift_stitch` adds per-chain muxes and TCK-low lockup latches, an OR on the scan enable and the TAP's return. `sift_replay` writes `<top>.svf` and replays patterns through the TAP pins on the routed netlist. gcd8: 54 bits, 44 patterns, 0.27 ms SVF; dftbad (test-mode fixes behind SCAN): 52 bits, 17 patterns; an independent SVF player with only the TAP pins driven: 1,628 and 714 bits, no mismatch; one flipped bit caught. mixclk refused (falling-edge flops). Needs `clock_nets` (CTS starts at the clock port otherwise) |
| D3 JTAG only (`access: jtag`) | done: no test pins; test mode from the TAP's SCAN select, the scan ports temporary in `sift_stitch` and removed at its end. The analyses read an access view (`access.py`): the test nets cut where the recorded pins' buffer trees begin, made ports again; the JTAG replays run on the netlist itself. TAP pins may be bits of the design's own ports (a harness's free pads), with `tap.pins.tdo_oeb`; `boundary_scan.include` limits the cells; pad-level BSDL. gcd8 and dftbad (5 test-mode fixes) through signoff with only their functional and TAP pins: every check passes (sift_timing shift +6.11 / +5.44 ns setup), 97.39 % and 98.87 % coverage, 8/8 patterns through the TAP, the full replay on the view; an independent SVF player driving only the TAP pins: 1,628 and 672 bits, no mismatch |
| D3 OpenFrame template | `openframe_sift` (`sipath new ... --template openframe_sift`): the frame's ports exactly, JTAG on the five pads after the core's, the flow through precheck and integrate. Through sift_stitch, CTS and analog routing (887 frame pins, no scan port left, one chain of 8). Detailed routing first stopped on DRT-0073 (no access point for a flop's D pin): the core region's rows started at y = 300 um, off the row grid and so off met1's tracks; sipath's harness now starts them on the row grid. The 4-in/4-out example now runs the whole flow: signoff clean; DFT PASSED (1 chain of 8, 99.67 % coverage in 6 patterns, test-mode timing shift +77.9 / capture +13.9 ns setup over 9 corners, 27/27 JTAG self-test checks, 6/6 patterns through the TAP, 6/6 replayed on Verilator and Icarus); chipIgnite precheck 12/12 pass, LVS and OEB included (Magic DRC listed as skipped); integrate done |
| M2 exit, picorv32 | done: `sift_least_test_time` chose 16 chains among `sift_stitch` variants of 1, 4, 8 and 16 (rerun on the D3 code). The score first had nothing to rank there: `sift_stitch` attempts have chain lengths but no pattern count, so every attempt was unscored and the step failed. `sift_stitch` now reports sift_prep's estimate (`sift_patterns_estimate`), the score uses it when ATPG's count is absent, and `atpg.estimate: true` asks for the estimate without a target (3,142 estimated in 175 s; ATPG then found 3,121). Signoff passes with the three SiFT checks; 99.07 % coverage; replay passes; test time 31.5 ms; DFT PASSED. Same chains, timing and coverage as before D3 |
| docs/sift.md, generated reference | done: `docs/sift.md` (user guide: setup, access modes, chains, rules, constraints, boundary scan, JTAG, OpenFrame, checks, outputs, troubleshooting, limits, results); `docs/reference.md` generated by `python3 -m sipath_sift docs` from what the plugin registers (extension keys with defaults, step parameters, checks, scores, templates), with a unit test that fails when it is stale. The README is now an overview that links to both |

## M1 (signoff) — done 2026-12-11

Exit: picorv32 passes sipath signoff with all four SiFT checks required; replay under 10 min; no test-net slew
violations.

| task | state |
|---|---|
| E2 `sift_equiv` | done: final netlist (scan enable and scan-in at 0) against the netlist before DFT, flip-flops matched by name; next state, clear, preset and outputs proven by Yosys, clocks traced. gcd8 5 s, picorv32 27 s (1,596 flops). Three broken gcd8 netlists (swapped D inputs, rewired reset, scan enable on a functional net) and one broken picorv32 are caught and named |
| E3 `sift_timing`, test-mode SDC; C3 test-net slew at nine corners | done; on gcd8: shift (scan enable 1, functional data pins and ports cut) and capture (design SDC, scan enable 0) through sipath's own signoff STA at all 9 corners, judging setup and hold, and slew/cap/fanout when signoff requires drv; gcd8 shift WNS +6.36 ns, WHS +0.17 ns (a scan-in path), capture as functional, no slew/cap/fanout violations. Shift hold paths are also timed in functional mode (sky130's scan-in checks do not depend on scan enable), so sipath's hold repair covers them. picorv32 (signoff without drv required, #190): signoff passes with `sift_chain`, `sift_equiv` (1,596 flops, 27 s class) and `sift_timing` (shift +15.72 / capture +11.36 ns setup, +0.041 ns hold at 9 corners); 99.06 % coverage; Verilator replay of a 200-pattern sample and 64 on Icarus, no mismatch |
| F5 Verilator replay | done: every pattern on Verilator with two-state cell models from Liberty (391 of 428 sky130 hd cells; latches, clock gates and three-state cells fall back to Icarus), plus the first 64 patterns on Icarus with the PDK's models. picorv32, 2,954 patterns: 13 s compile, 15 s replay on 8 processes, no mismatch (Icarus: 27 min). Corrupted expected bits are caught |
| E4 `sift_patterns` | by design not a signoff check: sipath generates patterns from signoff's netlist, after signoff. `sift_replay` fails the run on any mismatch; its verdict line comes with F6 |
| F3 pattern model with X; F4 STIL and testbench writers | done: patterns at the pins (load and unload per chain in shift order, inputs and expected outputs; X for chain padding, masked and unused outputs, the scan-outs during capture). `sift_replay` writes `patterns/<top>.stil` (IEEE 1450: signals, scan chains with inversions, one waveform table, load_unload with Shift and capture procedures) and `patterns/sift_tb.v` with its data, then replays exactly those. The STIL, expanded into cycles by an independent reader and simulated on the routed netlist with the PDK's models: gcd8 1,333 cycles and dftbad 458, picorv32's first 20 patterns 33,536 cycles (its STIL has all 2,954: 11 MB), no mismatch; one flipped scan-out bit and one flipped output caught at their cycles. Verilator 5.032 needs `-fno-life -fno-life-post` for the testbench's counters (found here) |
| B1/B2 design rules and test-mode fixes, faulty-design suite | rules judged with test mode's constants (propagated through Liberty); fixes for internal set/reset, clock gates (sky130 dlclkp swapped for sdlclkp), divided clocks (test clock mux), latches, macro outputs; rules re-run on the fixed netlist; test view and equivalence handle clock gates (enable folded into the next state), latches and macros. Unit suite: one design with every fixable structure, fixed, its test view and equivalence lined up. dftbad (RTL with an internal reset, a clock gate from synthesis, a divided clock and latches): four fixes, then signoff passes (DRC, LVS, setup, hold, slew/cap/fanout, `sift_chain`, `sift_equiv` over 26 flip-flops and 8 latches with clocks matched through the clock gate and the divider, `sift_timing` shift +6.07 / capture +5.00 ns), 98.64 % coverage in 16 patterns, replay 16/16 on Verilator and Icarus. With `fix: false`, sift_prep stops on the four findings. Macro blocking is unit-tested only (the example has no macro) |
| F6 report section, verdict lines | done: `sift_report.md`/`.html` from `sift_replay`: DFT verdict (design rules, three checks, coverage, replay; any failure fails it), limits, fixes and findings, chains, test-mode timing, coverage by fault class (Quaigh proves the undetected ones untestable but does not list them, so no breakdown by hierarchy yet), test time and data volume. A separate page: sipath has no plugin hook for report sections |
| C3 scan-enable buffering | done in M0 (picorv32: WNS +11.46 ns after stitching, was −19 ns) |

## M0 (foundation) — 2026-12-10

Done:

- Plugin skeleton: five steps, one signoff check, four scores, `extensions.sift` schema, entry point.
- `sift.json` per attempt; Liberty model from `ff` and `test_cell` groups (sky130 hd: 428 cells in 0.5 s, all 45
  flip-flop types have a scan equivalent).
- `sift_prep`: design rules (latch, clock gate, black box, internal and input-driven asynchronous resets, clocks,
  non-scannable flops), scan ports, hold constraints.
- `sift_scan` (OpenROAD `scan_replace`, exclusions through temporary `dont_touch`), `sift_stitch`
  (`execute_dft_plan`, `scan_opt -rebalance_chains`, chains traced on the netlist).
- `sift_atpg`: test view cut at the scan flops, Yosys BLIF, Quaigh ATPG and simulation.
- `sift_replay`: Icarus testbench shifting every pattern through the real chains of the routed netlist; a
  negative test (one scan-out bit and one output bit flipped) is caught.
- `sift_chain` signoff check.
- `sipath-sift-tools:0.1.0` image: the locked sipath-tools image plus Quaigh 0.0.6 (52 s build).
- 13 unit tests, no tools.

Results:

| design | flops | chains | coverage | patterns | replay | signoff |
|---|---|---|---|---|---|---|
| gcd8 | 28 | 1 × 28 | 97.25 % (743/764) | 45 | 45/45 pass | pass (DRC 0, LVS match, STA clean, sift_chain pass) |
| picorv32 | 1,596 | 1 × 1,596 | 99.06 % (46,211/46,650) | 2,954 | 2,954/2,954 pass (27 min) | pass (DRC 0, LVS match, WNS +11.7 ns, sift_chain pass); verification inconclusive (equivalence, #157) |

Open in M0:

- picorv32 end to end, compared with difetto (98.52 %, 2,447 patterns).
- Explain difetto's +115 % power on picorv32.

## Found while building M2

- A harness `core_region` whose bottom is not a multiple of the row height puts every row between the
  horizontal tracks (OpenFrame at y = 300 um: 0.12 um off met1's 0.34 um pitch). Most cells still get access
  points; sdfrtp_1's D pin does not when the instance lands where no off-grid via fits (DRT-0073, on 2 of 8
  flops, moving with the placement). Fixed in sipath (`harness.row_area` snaps the first row up).
- sipath's place step repairs every signal port's net with `rsz::repair_net_cmd` (no clock check, unlike
  repair_design) and skipped only `clock_ports`. A port named in `clock_nets` (OpenFrame's TCK pad) got a
  repeater before CTS, which then built a tree for the repeater alone (fanout 25 to 29 on TCK at signoff).
  Fixed in sipath: ports in `clock_nets` are skipped too.
- The JTAG hookup placed its scan-enable buffer at "the first ITerm on the net" after connecting its own
  output, so it could pick itself: unplaced at (0, 0), legalized to the die's corner. On the frame that put it
  2.5 mm from the chains (a 13-repeater chain, slew 7 ns). Fixed: next to the first load.
- Equivalence with TAP pins on existing pads: the gate holds TCK/TMS/TDI/TRST and masks TDO, but before DFT the
  same pads were unused inputs and a constant output ("inputs differ"). The gold side now holds and masks
  the same bits when it did not use them.
- The OpenFrame wrapper has inout pads (`analog_io`) the core never touches; the test view refused every inout.
  Inout bits with no cell on their net are now left out; one a cell uses is still an error.
- OpenROAD's timing network keeps a port destroyed in the same session; the next timing query (a `repair_net`, or
  sipath's own metrics after the step) reads it (ORD-2008, or a segfault in `write_def` through the scan-chain
  records that named it). The hookup now only disconnects the temporary scan ports, repoints the scan-chain records
  at the pins that replace them, and removes the ports in `ctx.before_save` (new in sipath: after the metrics,
  before `write_db`).
- Placement's `repair_design` removes buffers: the test-mode buffer from the TAP's select vanished and a view cut by
  net name no longer cut anything (dftbad's latches stayed closed in ATPG). The view now works from recorded pins
  (test mode's loads, the scan enable's and scan-ins' sinks, each scan-out's driver). Moving those pins straight
  onto the port hid the scan-enable buffer tree from `sift_timing` (29 slew violations), so the cut goes where the
  pins' buffer tree begins. `dont_touch` on the buffer was no way out: it also blocks buffering its input net
  (RSZ-3006).
- With TCK on a pad declared in the design's SDC, sift_prep took it for a scan clock; the TAP's pins are left out.

- The JTAG scan testbench first left SiFT's own scan ports open: the core's scan enable floated to X whenever the
  TAP's own scan enable was 0. The test-clock bypass fix (dftbad's divided clock) took the raw clock port, which
  TCK does not reach under SCAN; under `access: both` it takes the core clock net behind the SCAN mux.
- CTS (TritonCTS) found one sink on the clock port (the SCAN clock mux) and built no tree; signoff then failed
  max fanout (29 flops on the mux). A plugin cannot tell sipath's `cts` where a tree starts (SIPATH_ISSUES 12).

- The plan said to port the TAP from Fault. Fault's TAP (`JTAGStrings.swift`, `tap_top`) is the OpenCores JTAG TAP,
  LGPL-2.1, inside an Apache-2.0 file. SiFT's TAP and cells are written from the standard instead
  (`sipath_sift/rtl/sift_jtag.v`), so the package stays Apache-2.0 alone.
- `extensions.sift.exclude` reached `scan_replace` but SiFT's own exclusions did not: the TAP's flops became scan
  flops with open scan inputs (X in simulation, invisible to scan replay because trst_n held them in reset).
  sift.json now carries the full exclusion list.
- Held inputs were constant from time 0, so a reset held active (trst_n) never had an edge in simulation and the
  TAP came up in EXTEST. The STIL and the testbench now start with a `test_setup` cycle.
- OpenROAD's CTS clones a clock gate as `splitgate_<name>_<n>`; sift_equiv compared clock paths by gate name and
  failed dftbad with boundary scan. A clone now counts as its original (its enable is still proven).
- An input pin with a boundary cell reaches the core's asynchronous resets through the cell's mux, which the design
  rules did not see through, so they added test-mode reset gating. Reset inputs get no cell.

- Shift-mode SDC had no port loads: sipath's signoff then put its default 33.4 fF on every output, and mixclk's
  scan-out failed slew in shift mode only (functional mode used the design's 20 fF). The design SDC's loads,
  drivers, transitions and design-rule limits now go into the shift SDC too.
- Chain wirelength looked up instances by their Verilog names; OpenROAD keeps `x[0]_reg` as `x\[0\]_reg`, so
  every flop with a bus name was missing and M0/M1 wirelengths were too low (gcd8 4 chains: 3.7 um each, now
  177 to 309 um).

## Found while building M1

- Not filed yet (SIPATH_ISSUES.md 9 to 11): no hook for a plugin's report section or verdict lines; a step that
  re-runs with identical outputs still re-runs everything after it; `from . import x` made every SiFT step's
  fingerprint cover all of SiFT, so a report change re-ran picorv32's layout (SiFT now loads its modules by name).
- Verilator 5.032 loses updates to a counter in a timed `initial` block at -O3 (the testbench's mismatch count read
  0 after two mismatches); `-fno-life -fno-life-post` avoids it. Not yet reduced to a test case for Verilator.
- sipath's synthesis cannot map inferred latches, and a standard cell instantiated in RTL breaks its equivalence
  clock check (dftbad instantiates sky130 latches and turns synthesis equivalence off). Filed as shalan/sipath#194
  and #195, both fixed by shalan/sipath#211. The example still sets `equiv: "off"`; with #211 sipath's
  equivalence on dftbad runs but is inconclusive (its divided clock: `r3` on `div`).
- sky130's scan flip-flops time D setup/hold whatever scan enable is: `set_case_analysis` on scan enable alone
  leaves shift mode timing functional paths. Shift mode now cuts the scan flops' functional data pins.
- picorv32 with scan-enable buffering fails sipath signoff on one net: a placement repeater (`wire3365`, sipath's,
  present without SiFT too) drives 10 loads, routing adds an antenna diode, 11 > max fanout 10, and post-route
  repair leaves it. Filed as shalan/sipath#190 (open).

## Found while building M0: SiFT items

| item | effect | fix |
|---|---|---|
| `sift_stitch` leaves `scan_en` unbuffered (picorv32: one net, 1,596 pins) | WNS −19 ns after stitch, −26.6 ns after CTS, until route repair builds the tree (+11.3 ns, fanout ~9); signoff unaffected | fixed: `sift_stitch` repairs the scan-enable, scan-in and scan-out port nets (`rsz::repair_net_cmd`, 400 µm wire limit; gcd8: 6 buffers, scan-enable fanout ≤ 10) |
| Enable flops (`sedfxtp`) refer to their own state `IQ` in `next_state` | picorv32's register file stopped `sift_atpg` | fixed: the state maps to the flop's own pseudo-input; unit test added |

## Found while building M0: sipath items

Filed as shalan/sipath#157 to #161 (details in `SIPATH_ISSUES.md`): false equivalence failure on `'bx` RTL (#157), no default score for plugin tool steps (#158), tool-step mounts for plugins (#159), a unit test that fails with plugins installed (#160), an unrecognised SDC command disabling resume (#161). All five are fixed: #157 by shalan/sipath#200, #158 to #160 by #196, #161 by #197.
