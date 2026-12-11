# SiFT status

## M2 (test architecture) — started 2026-12-11

Exit: picorv32 with chain count chosen by `sift_least_test_time`; an OpenFrame design with JTAG on GPIOs passes
ChipFoundry precheck.

| task | state |
|---|---|
| C2 several chains | done: chain length searched against OpenROAD's plan (its -max_chains alone makes one chain), unused scan-outs tied low; gcd8 4 x 7 and dftbad 7/7/7/5 through signoff, ATPG, replay and the independent STIL check (gcd8 367 cycles against 1,333 with one chain). picorv32 (1,596 flops) as four sift_stitch variants: 1 x 1,596, 4 x 399, 8 x 196-200, 16 x 97-100; chain wirelength 20.9, 23.7, 26.0 and 32.5 mm (difetto's one chain: 21.50 mm). `sift_shortest_chains` picked 16; through signoff (sift_equiv passed, 1,596 flops), 99.07 % coverage, 3,121 patterns, 31.5 ms at 100 ns (one chain would take 498 ms), 200 patterns on Verilator and 64 on Icarus pass. sipath's own RTL equivalence is inconclusive on picorv32 as in every earlier run |
| C2 clock domains, lockup latches | done on the new example mixclk (two clocks, both edges): no_mix one chain per domain; clock_mix one chain with falling-edge flops first and lockup latches between clocks on the same edge; capture modelled in two phases. Verilator, Icarus and the STIL check pass; 5 ns of skew between the clocks breaks shifting without lockups (159 and 162 mismatches) and not with them |
| C2 test-time target | done: `chains.test_time_ms`. Patterns hardly depend on the chain count (gcd8 45 with 1 or 4 chains), so `sift_prep` estimates them once (Quaigh on the prepared netlist, every flop scanned) and `sift_stitch` takes the fewest chains whose estimate plus 10 % meets the target; the report judges the final test time. gcd8 at 0.05 ms: estimate 42, 4 chains of 7, 45 patterns, 0.034 ms. Without a target `sift_least_test_time` still means the most chains |
| D1 boundary scan, D2 TAP | done: BC_1 cells on every functional pin but clocks, reset inputs and test pins; SiFT's own TAP (EXTEST, SAMPLE/PRELOAD, IDCODE, INTEST, BYPASS); Yosys maps it with the core as a black box and it is merged flat; BSDL. The TAP is held in reset during scan test (excluded from the chains, constant in the rules, the test view and sift_equiv). A JTAG self-test through the TAP pins runs in sift_replay on the routed netlist with the PDK's models. gcd8: 26 cells, 73/73 checks; dftbad: 26 cells, 87/87, with its test-mode fixes; equivalence, coverage, scan replay and the STIL check unchanged |
| F4 SVF, chains through JTAG | done: `access: both` adds a SCAN instruction (0100) with the chains behind the boundary register; TCK gated by the TAP clocks the core, resets forced inactive, test mode ORed with SCAN; `sift_stitch` adds per-chain muxes and TCK-low lockup latches, an OR on the scan enable and the TAP's return. `sift_replay` writes `<top>.svf` and replays patterns through the TAP pins on the routed netlist. gcd8: 54 bits, 44 patterns, 0.27 ms SVF; dftbad (test-mode fixes behind SCAN): 52 bits, 17 patterns; an independent SVF player with only the TAP pins driven: 1,628 and 714 bits, no mismatch; one flipped bit caught. mixclk refused (falling-edge flops). Needs `clock_nets` (CTS starts at the clock port otherwise) |
| D3 OpenFrame; docs/sift.md | not started |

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
  and #195.
- sky130's scan flip-flops time D setup/hold whatever scan enable is: `set_case_analysis` on scan enable alone
  leaves shift mode timing functional paths. Shift mode now cuts the scan flops' functional data pins.
- picorv32 with scan-enable buffering fails sipath signoff on one net: a placement repeater (`wire3365`, sipath's,
  present without SiFT too) drives 10 loads, routing adds an antenna diode, 11 > max fanout 10, and post-route
  repair leaves it. Filed as shalan/sipath#190.

## Found while building M0: SiFT items

| item | effect | fix |
|---|---|---|
| `sift_stitch` leaves `scan_en` unbuffered (picorv32: one net, 1,596 pins) | WNS −19 ns after stitch, −26.6 ns after CTS, until route repair builds the tree (+11.3 ns, fanout ~9); signoff unaffected | fixed: `sift_stitch` repairs the scan-enable, scan-in and scan-out port nets (`rsz::repair_net_cmd`, 400 µm wire limit; gcd8: 6 buffers, scan-enable fanout ≤ 10) |
| Enable flops (`sedfxtp`) refer to their own state `IQ` in `next_state` | picorv32's register file stopped `sift_atpg` | fixed: the state maps to the flop's own pseudo-input; unit test added |

## Found while building M0: sipath items

Filed as shalan/sipath#157 to #161 (details in `SIPATH_ISSUES.md`): false equivalence failure on `'bx` RTL (#157), no default score for plugin tool steps (#158), tool-step mounts for plugins (#159), a unit test that fails with plugins installed (#160), an unrecognised SDC command disabling resume (#161).
