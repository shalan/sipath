# SiFT — design-for-test for sipath

**SiFT** (*Silicon Fault Test*) is a [sipath](https://github.com/shalan/sipath)
plugin that adds scan insertion, test pattern generation and pattern replay to
sipath's RTL-to-GDS flow. It lives in sipath's repository as its own
package (`plugins/sift`, distribution `sipath-sift`): sipath does not depend
on it, and it brings its own tools image. This is milestone M1 in progress (M0: one or more chains, stuck-at ATPG,
replay on the routed netlist; M1 so far: equivalence and test-mode timing
checks, Verilator replay, design rules with test-mode fixes).

## Steps and checks

| step | after | kind | does |
|---|---|---|---|
| `sift_prep` | `synth` | tool | DFT design rules and test-mode fixes (below); scan ports (`scan_en`, `scan_in_<k>`, `scan_out_<k>`, `test_mode` when a fix needs it); hold constraints; `sift.json` |
| `sift_scan` | `floorplan` | OpenROAD | `scan_replace`; excluded and `dont_touch` instances keep their flip-flops |
| `sift_stitch` | `place` | OpenROAD | `execute_dft_plan`, `scan_opt -rebalance_chains`; chains traced and recorded |
| `sift_atpg` | `signoff` | tool | the routed netlist's capture cycle cut at the scan flops, BLIF by Yosys, Quaigh ATPG and simulation |
| `sift_replay` | `sift_atpg` | tool | writes the patterns for a tester (`patterns/<top>.stil`) and a self-checking testbench (`patterns/sift_tb.v`, data in `patterns/data`), then runs that testbench on the routed netlist: every pattern on Verilator with cell models from Liberty, a sample on Icarus with the PDK's models |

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

## Limits of this release

- Full scan only: unscanned flip-flops stop `sift_atpg`. Macro outputs are
  blocked in test mode, not tested through; a macro's own logic is not tested.
- Verilator replay models macros by their pins (outputs 0) and refuses macros
  with bus pins and three-state cells (Icarus then replays everything).
- One clock domain in replay; no boundary scan or TAP.

## Tests

```bash
python3 -m unittest discover plugins/sift/tests      # no tools, under a second
```

## License

Apache-2.0, as sipath. `examples/rtl/picorv32.v` is PicoRV32 (ISC, its
header kept); the gcd8 example uses sipath's own RTL.
