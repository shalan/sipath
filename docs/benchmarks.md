# Benchmarks

Part of the [SiPath documentation](README.md).

Choose the measurement that answers your question.

- **Did my installation work?** Compare the [GCD8 quick start](#quick-start-on-linux-and-macos) at the typical corner.
- **Which netlist should I place?** Follow [four designs from mapping through repair](#synthesis-comparison-with-31-mapping-defaults) at the slow corner.
- **Which routed layout passes?** See [three flows under one judge](#three-flows-one-judge), including the checks each producer ran.

`python3 bench/tables.py --check` checks the generated ORFS, AES step,
strategy, README and [synthesis fallback](synthesis.md) tables against
[the records](../bench/results/). The other tables summarize the runs
described in their sections.

## Quick start on Linux and macOS

The [Python wheel exercise](quickstart.md) places GCD8 at 10 ns with
Pyosys 0.72, OpenROAD 26.4.post5 and the locked SKY130A HD library. On
[Ubuntu 24.04 x86-64 and Arm64](https://github.com/shalan/sipath/actions/runs/52555259120)
and macOS 26 on Apple silicon, Python 3.12 produced the same results to
the precision shown.

| Cells | Worst setup | Worst hold | Corner | Last check |
|---:|---:|---:|---|---|
| 153 | +6.344 ns | +0.322 ns | Typical (`tt_nom`) | Placement legality |

Compare `runs/first/summary.json` after the [quick start](../README.md#place-gcd8-without-docker).
The [PDK installation test](https://github.com/shalan/sipath/actions/runs/52556397325)
also exercises a fresh download and reuse. The slacks use placement-based
wire delays. This small exercise has its own synthesis script and stops
before clock tree synthesis (CTS), routing and signoff.

## Against ORFS

`python3 bench/orfs_compare.py gcd aes` runs ORFS's own sky130hd reference
designs through ORFS (`make` in the ORFS image) and through SiPath (sky130A,
the standard flow with fill) from the same RTL, SDC and core utilization. Both
final layouts are measured by the same code: setup WNS/TNS at the typical
corner (open_pdks tt Liberty, the design's SDC, each flow's own SPEF), routed
wirelength from the final DEF, logic cells and their area (no fill, tap, decap
or diode), the detailed router's DRC count and the PDK's KLayout DRC deck.
Wall time is the whole run, signoff included for SiPath, on an Apple-silicon
Mac under Rosetta (amd64 image), 12 threads: indicative only. ORFS's results
are its 2026-10-15 runs (same image), measured again.

**Completion is not signoff.** The benchmark appends `signoff` with
`fail_on_violation: false`, so a SiPath run finishes, and is measured, even
when signoff fails. The last column is the verdict of the run's
`signoff.json` (every required check: DRC, density, LVS, antennas, setup and
hold on all nine corners, slew/cap/fanout, annotation). ORFS has no signoff
step to compare. The generated tables in this page are written from the benchmark
records in `bench/results/` (`python3 bench/tables.py`; a test fails when a
table and its records disagree): each record holds the run's metrics, its
verdict, its step times, the SiPath commit (null for runs from before
commits were recorded), the image digest and open_pdks release, the machine,
the inputs' hashes, the overrides and the run directory it came from. The
SiPath rows are the default configuration's runs as of 2026-10-20 and 21
(`drv_sizing` and undoing a post-route setup repair that worsens slack became
defaults later, so the current defaults are not measured here), from
`bench/repeat_compare.py`, measured by the same code as ORFS's: how many
completed, and the median of those that did. A row counts a run only when it
recorded exit status 0, its own verdict does not say it failed, and it was
measured; a metric some of a row's runs lack shows its count ("(1 of 2)").
The last column names the SiPath code the runs ran (a commit, `*` for
uncommitted changes, `unrecorded` for runs from before commits were
recorded), and a record lists whatever else its run did not record in
`provenance_gaps` (for ORFS's rows: the image, which is the lock at export).
Each ORFS record also lists the ORFS settings SiPath's run does not take
(`orfs_unmapped`: aes's CTS clustering, placement density addon, pin
spacing, `TNS_END_PERCENT` and its synthesis options), so the comparison is
not like for like in those.

<!-- table:orfs -->
| design | flow | measured | WNS (ns) | TNS (ns) | wirelength (µm) | cells | cell area (µm²) | DRC (router / KLayout) | wall (s) | runs | signoff | SiPath code |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| gcd (1.1 ns) | ORFS | 10-15 | −1.465 | −65.09 | 11,786 | 473 | 5,319 | 0 / 0 | 321 | 1 | — | — |
| gcd (1.1 ns) | SiPath | 10-21 | −1.083 | −46.62 | 8,061 | 473 | 4,975 | 0 / 0 | 369 | 1 | failed 1/1: setup | unrecorded |
| aes | ORFS | 10-15 | −0.196 | −0.67 | 588,211 | 15,396 | 124,637 | 0 / 0 | 2,724 | 1 | — | — |
| aes | SiPath | 10-21 | +0.233 | 0.00 | 583,437 | 19,123 | 136,273 | 0 / 0 | 4,207 | 1 of 2 (DRT-0206) | failed 1/1: drv, setup | unrecorded |
<!-- /table -->

- **gcd** (a 1.1 ns clock, beyond what sky130 HD closes): SiPath ends 0.38 ns
  ahead of ORFS in WNS and 28% in TNS, with 32% less wire and 6% less cell
  area. Its wall time (369 s, one run, signoff included) is longer than ORFS's
  321 s; the former `knee` configuration's two runs, with the same netlist,
  took 251 and 253 s, so the difference is the machine's load. Signoff fails on setup (worst −3.079 ns
  over the nine corners; the clock is out of reach), with DRC 0, LVS match and
  antennas 0. Its post-route repair
  lost four nets in the incremental patch and was retried with a full re-route
  in a fresh process (see [How the flow works](flow.md#routing-and-repair)).
  With the 2026-10-16 defaults SiPath was 1.0 ns behind; the difference is the
  synthesis front end (slow-corner mapping, the recipe sweep).
- **aes**: timing met at tt (WNS +0.233 ns against ORFS's −0.196), with 1%
  less wire and 9% more cell area. Synthesis maps at the slow corner, where
  aes's clock cannot be met, so the selection takes the fastest netlist
  (`delay_map_resyn`, `synth_fallback: best_slack`, the default since
  2026-10-22; with the former `knee` default: −0.010 ns, 650,995 µm of wire,
  148,639 µm², see [synthesis](synthesis.md#the-fallback-when-nothing-meets-timing)).
  Wall time measured with other runs sharing the machine (the same `knee`
  netlist took 9,674 s once and 5,614 s the next time).
- **One aes run of two failed.** The first `best_slack` run stopped in
  post-route repair: the detailed router's connectivity check failed
  (`DRT-0206`) after an incremental patch. It ran before repair retried that
  failure with a full re-route (added the same evening), so the second run,
  from the same inputs, ran different code; it completed and is the row
  above. Neither recorded its commit.
- **aes signoff fails** on setup at the slow corners (−2.383 ns at ss_max;
  +0.222 ns at tt and +0.921 ns at ff; ORFS does not check ss) and on 34 slew,
  1 capacitance and 2 fanout violations. DRC 0, LVS match, antennas 0, hold
  met on all nine corners.
- **One input, one result.** A first aes run the same day closed at −0.328 ns
  (6,679 s) and failed LVS on `sky130_fd_sc_hd__o211ai_4`, a cell sizing chose
  that the KLayout deck cannot pair; excluding that cell (now one of seven)
  changes what sizing may pick, which explains the difference. Repeated gcd
  runs are identical at every step, down to the final WNS, so the flow itself
  is deterministic there; aes's repeats gave the same netlist every time, the
  same metrics for `knee` and `least_area`, and one routing failure for
  `best_slack` (above).
- Both flows route to met5 with the design's own routing adjustments (aes: 30%
  on every layer). ORFS's equivalence check (kepler-formal) is disabled
  (`LEC_CHECK=0`): its binary dies under Rosetta.

aes by step (seconds), from the same runs as the table: ORFS's stage times
from its own logs, SiPath's every attempt of each step (its 683 s of
synthesis include 600 s of an equivalence check that timed out, and its
post-route repair includes 393 s of an incremental patch that failed,
`DRT-0206`, before the full re-route it retried with):

<!-- table:aes_steps -->
| step | ORFS | SiPath |
|---|---|---|
| synthesis | 88 | 683 |
| floorplan, power, analog routing, fill | 9 | 17 |
| place | 83 | 115 |
| CTS | 26 | 72 |
| routing (ORFS: global, detailed, fill cells) | 2,292 | 967 |
| post-route repair | – | 1,419 |
| extraction | – | 26 |
| signoff (SiPath: DRC, LVS, nine-corner STA) | 51 | 908 |
| **tools, summed** | 2,549 | 4,207 |
| **whole run (wall)** | 2,724 | 4,207 |
<!-- /table -->


## Three flows, one judge

Both AES workloads declare `equiv_reset: "rst:0"` for SiPath synthesis in
default and tuned runs. In a new record, `flow_result.equivalence` identifies
the selected synthesis attempt, proof method, result and reset recorded by
the checker. A missing proof or reset is stored as null. The layout judge
scores physical signoff independently.

`python3 bench/flow_compare.py WORKLOAD` runs SiPath, ORFS and LibreLane
from the same RTL, SDC, core utilization, margin, top routing layer and power
grid style. It then judges every final layout the same way: a SiPath run
starts from the flow's routed database (`layout:` in a design file) and runs
extraction and signoff. The common layout verdict requires all of the
following checks to pass.

- DRC (the PDK's KLayout deck);
- metal density;
- LVS (KLayout or Netgen);
- antennas;
- setup and hold on all nine corners;
- slew, capacitance and fanout limits;
- parasitic annotation;
- constrained endpoints;
- the clock: after the SDC is evaluated, exactly one clock on the workload's
  clock port, at the workload's period.

The benchmark preserves the SDC's clock commands, including Tcl expressions
and separate virtual clocks. To reuse ORFS's AES SDC at 8 ns, `aes_8ns` sets
`clock_period_variable: clk_period` in its workload. This replaces the numeric
value in one standalone `set clk_period` command. The judge compares the
primary clock that OpenSTA applied and records it in `judge.clock`, alongside
any virtual clocks. On gcd8, a 4 ns row whose SDC kept a literal 10 ns clock had
passed with +4.02 ns of setup slack, where the same layout at 4 ns has
−1.98 ns ([#125](https://github.com/shalan/sipath/issues/125)).

The limits are the PDK reference configuration's (0.75 ns transition, fanout
10). They are added to the SDC that every flow and the judge read, so no flow
is judged against a limit it was not given. Cells the PDK excludes are allowed
and listed in the record.

Each record (`record.json`) holds:

- the budget: Docker CPU and memory limits, and the timeout, the same for every flow;
- the image digests, tool versions and open_pdks release;
- the SiPath commit;
- the machine and its load;
- the hashes of the inputs, outputs and generated configuration;
- the judge's verdict, with the SDC it read (`judge.inputs`: its hash when judged, so a rejudged row shows an amended SDC);
- each flow's own timing report.

A timeout or a missing final GDS or database is a failed run.
A rerun adds a run (`<flow>.<n>`, the next number free) beside those already
recorded and never replaces one, so a failed run stays in the scorecard until
its directory is deleted. `--judge-only` rechecks recorded runs
(all of them, or those `--run 0,2` names). A replay verifies the original
GDS, database and netlist hashes before starting. A mismatch leaves the
record unchanged and makes the command fail. A successful replay keeps
previous judgments under `judge_history` and writes fresh evidence in a
separate directory. The judge records the current SDC digest. This checks
artifact identity independently of the judge's database-derived layout.
`--repeat N` gives the pass count and the wall-time spread, and
`--config tuned` adds what each flow's own reference configuration sets
(`tuned:` in the workload). `--summary` prints the scorecard from the committed records: `python3 bench/flow_compare.py --summary --out bench/results/flows`.
The tables below also include measurements taken outside the judge.

Two workloads, measured 2026-12-14, one run each, from committed code. The
records name `b83e083e9b87` (gcd8, and the ORFS and LibreLane aes runs, where
it is the benchmark harness) and `57c946e51646` (SiPath's aes: the same code
plus a lint fix, without which synthesis stopped on aes's `#1` delays with the
image's Verilator 5.032, [#243](https://github.com/shalan/sipath/pull/243)). The tool versions
differ by flow: SiPath and ORFS ran in the SiPath tools image (OpenROAD
26Q4-2853, Yosys 0.68+, KLayout 0.30.13), LibreLane in its own (OpenROAD
dcf3613, Yosys 0.62, KLayout 0.30.7).

- **`gcd8`**: SiPath's example, 10 ns clock, routed to met4, no core ring.
- **`aes`**: ORFS's sky130hd reference design with its SDC (3.6 ns clock), routed to met5, with the top-level power grid: met1 rails, met4 and met5 straps, no core ring. That is what each flow built: none of the six aes layouts (both workloads) has a ring.

The machine was an Apple-silicon Mac running native arm64 images with 12 CPUs
and 24 GB per flow. Other jobs on the machine kept its load
between 2 and 24 (one-minute average, at the start and end of each flow) on 18
cores, so wall times are indicative only.

### Which result does each column describe?

| Evidence | What it measures | Where to verify it |
|---|---|---|
| Common layout judge | The judge re-extracts the routed database and streams a fresh GDS. Its verdict includes physical checks and timing. | `pass` and `judge` in each [record](../bench/results/flows/). All nine `judge.drc` counts are zero. Other checks can still fail. |
| Delivered GDS DRC | A separate KLayout check of the file emitted by the original flow. | The two tables below transcribe these counts. The underlying separate DRC reports were not archived in `record.json`. |
| Producer result | The original flow’s exit code and any reported RTL equivalence result. | `flow_result.exit` and `flow_result.equivalence` in the records and the [generated comparison](../README.md#results). |

For example, at 8 ns the ORFS AES delivery had 23 DRC errors. Its
regenerated GDS had zero, but the layout still failed timing and electrical
checks. At the same clock SiPath passed the layout checks and exited 3
because equivalence timed out. Use the producer result to assess RTL
verification and the delivered file to assess the actual handoff.

| workload | flow | common layout judge | wall (s) | delivered GDS DRC | LVS KLayout / Netgen | antenna | setup WNS tt / ss / ff (ns) | flow's own report, tt / ss / ff | worst hold (ns) | DRV slew/cap/fanout | cell area (µm²) | wirelength (µm) | power (mW, vectorless) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| gcd8 | SiPath | yes | 51 | 0 | ✓ / ✓ | 0 | +6.83 / +3.85 / +7.98 | +6.83 / +3.85 / +7.98 | +0.175 | 0/0/0 | 1,690 | 3,537 | 0.423 |
| gcd8 | ORFS | no | 24 | 0 | ✓ / ✓ | 0 | +7.27 / +4.59 / +8.08 | +7.30 / – / – | +0.100 | 38/0/0 | 1,897 | 4,292 | 0.323 |
| gcd8 | LibreLane | no | 48 | 0 | ✗ / ✓ | 0 | +6.61 / +3.37 / +7.78 | +6.61 / +3.37 / +7.78 | +0.181 | 33/0/0 | 2,308 | 4,098 | 0.439 |
| aes | SiPath | no | 3,049 | 0 | ✓ / ✓ | 0 | +0.18 / −2.39 / +0.87 | +0.18 / −2.39 / +0.87 | +0.056 | 0/0/0 | 144,260 | 594,302 | 66.6 |
| aes | ORFS | no | 834 | **18** | ✗ / ✓ | 0 | −0.31 / −4.01 / +0.77 | −0.17 / – / – | +0.282 | 1,449/1/0 | 116,652 | 577,164 | 65.7 |
| aes | LibreLane | no | 933 | 0 | ✗ / ✓ | 0 | −2.01 / −6.31 / −0.44 | −1.98 / −6.31 / −0.42 | +0.282 | 3,580/0/12 | 115,501 | 595,245 | 65.4 |

The separate KLayout checks used the PDK deck with FEOL, BEOL and
off-grid rules. On 2026-12-14 the delivered 3.6 ns ORFS AES layout had
18 errors, all `m3.6` (metal-3 area below 0.240 µm²). The 8 ns delivery
had 23. The other seven deliveries had none. Both ORFS AES layouts
already failed other checks. Tracking the delivered artifact in the
judge is part of [the benchmark follow-up](https://github.com/shalan/sipath/issues/113).

- **The judge agrees with each flow's own timing** wherever both analyse the same corner. SiPath's own signoff and the judge's, which reloads SiPath's routed database, give the same slack to the last digit, so starting from a database loses nothing. ORFS reports only the typical corner: on aes it reports −0.167 ns where the judge measures −0.153 at nominal RC (−0.31 is the worst RC corner). LibreLane reports nine corners, all within 30 ps of the judge. The differences in the table are therefore the layouts', not the measurement's.
- **On `gcd8`, only slow-corner slew blocks ORFS and LibreLane under the common judge.** Checked per corner with OpenSTA: ORFS has 38 violations at ss and none at tt or ff; LibreLane has 33 at ss and none at tt or ff. Both repair design rules at the typical corner, and the judge checks all nine. Before the limits were added to the common SDC, ORFS also had 8 fanout violations and LibreLane 5; with the limits, both have none.
- **On `aes`, no flow meets the slow corner at ORFS's 3.6 ns clock.** SiPath meets the typical and fast corners, and is 2.39 ns short at ss. ORFS misses typical by 0.17 ns by its own report, and LibreLane by 1.98 ns. SiPath got there with 24% more cell area than ORFS and 3.7 times its wall time:
  - The [SKY130A configuration](../sipath/pdks/sky130A.yaml) optimizes at `tt_nom`, `ss_max` and `ff_min`. Signoff checks nine combinations. SiPath’s slow-corner setup slack was 1.62 ns better than ORFS’s. These runs varied multiple settings, so they cannot isolate how much area or slack the optimization corners account for.
  - SiPath’s synthesis equivalence check proves the netlist equivalent by induction from reset over all 562 register and output pairs, with undefined RTL values as don't-cares ([#124](https://github.com/shalan/sipath/issues/124), [#135](https://github.com/shalan/sipath/issues/135)). The step log reports 389 s for synthesis including the proof. The other two producer records report no equivalence result.
  - Detailed routing took 13.5 minutes and post-route repair 13, in two steps (607 s and 187 s).
- **KLayout LVS fails on cells, not wiring.** On the ORFS and LibreLane aes layouts (and LibreLane's gcd8), KLayout's deck cannot compare some PDK-excluded cells those flows map to (`a2111oi_2`, `a21oi_2`, and others). Netgen, the open sky130 sign-off LVS, matches all six layouts. The judge's LVS passes when either engine matches, and a layout with one rewired pin fails Netgen (see [signoff](signoff.md)).
- **LibreLane's aes fails metal density.** Its li1 covers 61.8% of the die, where the density deck allows at most 60%; LibreLane fills the empty rows with decaps. SiPath caps li1 at 58% when it places fill.
- **Power is vectorless:** OpenSTA's default switching activity at the typical corner, not a workload trace.

**aes at 8 ns** (workload `aes_8ns`: the same RTL and ORFS SDC with the
clock period set to 8 ns, measured 2026-12-09, one run each). At 3.6 ns
every flow's typical-corner critical path was 4 to 5.6 ns, and the slow
corner is about twice as slow, so 8 ns is a clock the slow corner can meet.
Load from other jobs was 3 to 25 (one-minute average) at the start and end
of the runs. SiPath's row was measured 2026-12-14 at `57c946e51646`, at a load
of 32 at its start and 23 at its end; its earlier run (2026-12-09, at a load of
2 to 5) passed in 2,134 s with +0.33 ns at the slow corner and 91,530 µm².

| workload | flow | common layout judge | wall (s) | delivered GDS DRC | LVS KLayout / Netgen | antenna | setup WNS tt / ss / ff (ns) | flow's own report, tt / ss / ff | worst hold (ns) | DRV slew/cap/fanout | cell area (µm²) | wirelength (µm) | power (mW, vectorless) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| aes_8ns | SiPath | yes | 6,278 | 0 | ✓ / ✓ | 0 | +2.71 / +0.03 / +3.74 | +2.71 / +0.03 / +3.74 | +0.309 | 0/0/0 | 94,190 | 529,087 | 21.9 |
| aes_8ns | ORFS | no | 842 | **23** | ✗ / ✓ | 0 | +2.51 / −1.67 / +3.75 | +2.60 / – / – | +0.284 | 3,712/1/0 | 97,826 | 531,380 | 25.8 |
| aes_8ns | LibreLane | no | 4,984 | 0 | ✗ / ✓ | 0 | +1.82 / −1.81 / +3.29 | +1.83 / −1.82 / +3.29 | +0.282 | 3,508/0/11 | 115,696 | 596,690 | 29.5 |

- **Only SiPath passed the common layout checks.** The originating SiPath run exited 3 after an equivalence timeout. Its layout meets setup and hold on all nine corners with no design-rule violation, by 0.03 ns at the slow corner, and has the smallest cell area (4% below ORFS, 19% below LibreLane), wirelength and power.
- **A first SiPath run on 2026-12-14 failed.** Its post-route repair hit the step's one-hour limit: after a third antenna round inserted one diode, the detailed router logged its guide processing and nothing more for 79 minutes, where the round before had routed in 143 s. It produced no layout, and its record was overwritten by the rerun in the table (the harness numbers runs by repeat index). The machine's load was about 90 when this was found. Its synthesis check was inconclusive, as in the rerun.
- **SiPath's own verdict on the rerun is inconclusive.** The equivalence check found every one of the 562 register and output pairs inductive, but not all equal after reset, and its bounded check then timed out: synthesis took 2,213 s, against 389 s for the proof at 3.6 ns. The judge checks the layout only, so the row passes; SiPath's report says verification inconclusive. Detailed routing took 2,619 s (810 s at 3.6 ns, at a lower load).
- **SiPath's slew violations appear at detailed routing.** After clock-tree synthesis it had none, and design-rule repair on the global routes found none left. Extraction after detailed routing found 499 at the slow corner, the worst 0.23 ns over the 0.75 ns limit. The first run repaired timing only after routing and failed signoff on 494 of them, with 89,417 µm² of cells and +0.16 ns at the slow corner. Post-route repair now also sizes up their drivers, and buffers a driver already at its largest size (`route_repair` `drv_sizing`, on by default). In the 2026-12-09 rerun two passes took them to none, with 2.4% more cell area and +0.33 ns at the slow corner ([flow](flow.md)).
- **ORFS and LibreLane miss the slow corner by 1.7 and 1.8 ns.** ORFS reports the typical corner only, and LibreLane's own nine-corner report gives the judge's numbers. LibreLane's 83 minutes are mostly its post-CTS timing repair (71 minutes), which ended 0.43 ns short on its own analysis.
- **ORFS's delivered GDS has 23 DRC errors**, again all `m3.6`, where the judge's copy from its database has none (as at 3.6 ns).
- **The 3.6 ns findings hold:** KLayout LVS fails ORFS's and LibreLane's layouts on PDK-excluded cells while Netgen matches all three, and LibreLane's li1 density is 61.8% against the 60% limit.

Wall time is each flow's whole run. SiPath's includes its own signoff and
LibreLane's its own checks. ORFS runs no signoff. The judge's own run is not
in the wall column. Time to a judged result adds it (seconds, from the
records):

| workload | flow | wall | judge | to a judged result |
|---|---|---|---|---|
| aes | SiPath | 3,049 | 191 | 3,240 |
| aes | ORFS | 834 | 174 | 1,008 |
| aes | LibreLane | 933 | 98 | 1,031 |
| aes_8ns | SiPath (the only pass) | 6,278 | 188 | 6,465 |
| aes_8ns | ORFS | 842 | 115 | 957 |
| aes_8ns | LibreLane | 4,984 | 100 | 5,083 |


## SiPath's own designs through ORFS

Measured 2026-10-19 (ORFS: its 2026-10-16 runs, measured again); ihp_add8
rerun 2026-12-16. `python3 bench/orfs_compare.py sipath/examples/gcd8.yaml sipath/examples/dp8.yaml ...`
goes the other way: ORFS gets a generated `config.mk` with the design's netlist
(`SYNTH_NETLIST_FILES`) or RTL, SDC, floorplan DEF (or utilization and margin)
and top routing layer, on its platform for the PDK. It also gets what SiPath
reads from the design file, in ORFS's own terms: the analog nets
do-not-touch (`POST_FLOORPLAN_TCL`; without it ORFS's repair fails on dp8's
input-to-output analog net, RSZ-0074) and, where the design fixes its straps or
on IHP (the platform's core ring does not fit a macro's margin, PDN-0351),
SiPath's power grid (`PDN_TCL`). SiPath runs the design's own flow with
signoff added, with the PDK's own decks on IHP. Same measurement as above;
12 threads, Rosetta. The ihp_add8 rows are measured, and their GDS checked by
IHP's KLayout DRC deck (550 rules), in the SiPath tools image (native arm64):
the ORFS image's OpenROAD cannot read the databases of the OpenROAD SiPath
runs now. ORFS itself still runs in its image under Rosetta.

<!-- table:sipath_designs -->
| design | flow | WNS (ns) | wirelength (µm) | cells | cell area (µm²) | DRT / KLayout DRC | wall (s) | signoff |
|---|---|---|---|---|---|---|---|---|
| gcd8 (RTL) | ORFS | 7.165 | 4,220 | 211 | 1,973 | 0 / 0 | 168 (tools 66) | — |
| gcd8 (RTL) | SiPath | 7.154 | 3,460 | 202 | 1,667 | 0 / 0 | 64 | passed |
| dp8 | ORFS | 5.984 | 5,576 | 151 | 2,185 | 0 / 0 | 147 (tools 44) | — |
| dp8 | SiPath | 5.812 | 7,230 | 111 | 1,790 | 0 / 0 | 67 | passed |
| dp8_hs | ORFS | 7.658 | 5,816 | 151 | 2,610 | 0 / 0 | 150 (tools 47) | — |
| dp8_hs | SiPath | 7.514 | 7,328 | 111 | 2,442 | 0 / 0 | 81 | passed |
| ihp_add8 | ORFS | 8.408 | 2,252 | 117 | 2,097 | 0 / 0 | 139 (tools 29) | — |
| ihp_add8 | SiPath | 8.453 | 2,817 | 89 | 2,054 | 0 / 0 | 31 | passed |
<!-- /table -->

Timing is met with similar slack everywhere (TNS 0). SiPath uses 2–18% less
cell area: ORFS buffers every port (49 port buffers on dp8, which ends with 40
more cells than SiPath's) and SiPath does not for an embedded macro.
On gcd8 (plain placement) SiPath's wire is 18% shorter; on the datapath designs
it is 25–30% longer, the cost of the structured placement the design file asks
for (slices and arrays at a fixed origin, a cluster) and of the analog nets on
a wider non-default rule. ORFS's wall time is mostly per-stage process start-up
under Rosetta (its own stage times, from its logs, add up to 28–66 s); SiPath's includes
signoff (KLayout DRC, LVS, nine-corner STA: 19–24 s on sky130, 16 s on
ihp_add8). mcu8 and ihp_ring (pad
rings, hard macros, analog supplies) are not compared: they would need ORFS
footprint scripts written for them.

## Synthesis comparison with 3.1 mapping defaults

**Three of 28 cases met setup after mapping and missed it after
placement.** SiPath's ZX16 CPU and 32-bit multiply-accumulate unit (MAC)
both lost their margin, as did the CPU mapped with Classic AREA 3.
On the reference floorplans only GCD8 met setup after repair, with
all seven recipes.

### From mapping to repair

For each design, OpenROAD reads the same SDC and SKY130A HD slow library
(SS, 100 °C, 1.60 V) for every recipe. The three timing columns give
**worst setup slack in ns**. A negative value misses the target.

1. **Mapped** measures the netlist without wire load.
2. **Placed** adds estimated wire parasitics after global placement.
   The core dimensions and density target are fixed per design.
3. **Repaired** applies common cell exclusions, runs `repair_design` and
   setup repair, legalizes the placement and refreshes the parasitics.
   The change includes legalization. Cell area is shown before and after
   this step.

| Design (period) | Recipe | Mapped | Placed | Repaired | Cell area (µm²) |
|---|---|---:|---:|---:|---:|
| GCD8 (10 ns) | Classic DELAY 4 | +5.048 | +4.935 | +4.906 | 2,178 → 2,193 |
| GCD8 (10 ns) | Classic AREA 3 | +5.614 | +5.425 | +5.412 | 2,103 → 2,117 |
| GCD8 (10 ns) | SiPath auto | +5.022 | +4.225 | +4.315 | 1,435 → 1,493 |
| AES (3.6 ns) | Classic DELAY 4 | −4.286 | −5.160 | −3.424 | 122,240 → 132,010 |
| AES (3.6 ns) | Classic AREA 3 | −1.642 | −2.928 | −1.388 | 123,089 → 132,590 |
| AES (3.6 ns) | SiPath auto | −1.325 | −2.972 | −1.261 | 81,108 → 93,198 |
| ZX16 AHB (10 ns) | Classic DELAY 4 | −2.200 | −2.837 | −2.142 | 27,415 → 30,008 |
| ZX16 AHB (10 ns) | Classic AREA 3 | +0.117 | −1.361 | −0.435 | 27,050 → 27,386 |
| ZX16 AHB (10 ns) | SiPath auto | +1.068 | −0.369 | −0.008 | 22,946 → 23,148 |
| 32-bit MAC (18 ns) | Classic DELAY 4 | −13.378 | −15.307 | −12.862 | 74,324 → 76,771 |
| 32-bit MAC (18 ns) | Classic AREA 3 | −8.271 | −9.768 | −8.265 | 55,612 → 57,865 |
| 32-bit MAC (18 ns) | SiPath auto | +0.733 | −2.239 | −0.311 | 72,353 → 74,784 |

These three recipes show the difference between the LibreLane Classic
3.1.0 default (`classic-current`, DELAY 4 at typical), a stronger
fixed recipe (`classic-best`, AREA 3 at slow) and SiPath's automatic ABC
sweep at slow. AREA 3 had the best **mapped** slack in an earlier
nine-strategy sweep. Both Classic recipes enable Booth recoding and the
arithmetic tree. Classic uses mostly drive-2 cells and SiPath mostly
drive-1 cells. The synthesis tools, allowed cells and search effort differ.

Across [all seven recipes](../bench/synth/README.md#compare-synthesis-recipes-with-a-common-timing-check),
repair improved setup in **22 of 28** cases and increased area in **all 28**.
On GCD8, AREA 3 retained more slack than SiPath and used more cell area.
On the MAC, SiPath came closer to meeting setup at the cost of about
29% more cell area than AREA 3. On the CPU, −0.008 ns still misses setup.

### How much does the floorplan matter?

The [five-floorplan sweep](../bench/synth/floorplans.md) replayed all
28 netlists **before repair**. At the reference core size, the sweep
raised density by five and ten percentage points. At the higher target
it also varied the core side by ±5%. The driver checks the density
OpenROAD actually used and requires each reference result to match.

Only AES changed recipe order across the [140 placements](../bench/results/synthesis-floorplans-3.1.json).
With a 452 µm square core, AREA 3 led SiPath by 44 ps at 70% density.
At 80%, SiPath led by 133 ps. Neither met 3.6 ns.

The [separate post-repair checks](https://github.com/shalan/sipath/blob/e5a411f98a9a4bafab03eed58467400fe4c11b0d/bench/synth/repair.md)
also found that the AES lead changed with the floorplan. On the reference
floorplan, SiPath used about 30% less cell area than AREA 3 but still had
24 slew and 6 fanout violations, versus 11 and 3 for AREA 3. These counts
come from a separate electrical check. The repair table measures slack
and area without certifying electrical closure.

### Reproduce the comparison

Start with the [pinned tools, PDK and external inputs](../bench/synth/README.md#reproduce)
in the repository root. Keep the first run directory for the replay.

```bash
python bench/synthesis_matrix.py runs/matrix
python bench/synthesis_floorplans.py runs/matrix runs/floorplans --jobs 4
```

For the independent repair measurement, use the
[repair study revision](https://github.com/shalan/sipath/tree/e5a411f98a9a4bafab03eed58467400fe4c11b0d)
from [#713](https://github.com/shalan/sipath/pull/713) and a fresh directory.

```bash
python bench/synthesis_matrix.py runs/repaired --repair
```

Compare [the original measurements](../bench/results/synthesis-3.1.json)
with [the repair records](https://github.com/shalan/sipath/blob/e5a411f98a9a4bafab03eed58467400fe4c11b0d/bench/results/synthesis-repair-3.1.json)
by design, recipe and netlist hash. These are single pre-CTS observations
with ideal clocks. They cover no hold repair, routing, extraction,
equivalence proof or signoff. The [routed comparison](#three-flows-one-judge)
used different runs and tool versions.

## Synthesis bench

Measured 2026-10-17, and again on 2026-10-19 with identical results, under the
former synthesis fallback (`knee`; `best_slack` has been the default since
2026-10-22): for the designs that miss timing at synthesis the default now
picks the fastest netlist instead, so their row may differ.
`python3 bench/synth_bench.py` runs the synth step alone on shalan/synth_flow's
16 designs (`bench/synth`: 12 in-house designs and 4 external IPs at pinned
commits, each with its SDC) on sky130A, and lists the selected netlist next to
synth_flow's best pre-repair result per design (its `baseline-noD` run: the
same slow-corner Liberty, OpenSTA with wire load, no delay target, no
post-synthesis repairs). Slack at ss_max with the Liberty wire-load model;
the front-end sweep adds Kogge-Stone, Han-Carlson, Sklansky, Booth and
Booth + Kogge-Stone as attempts.

| design | period (ns) | SiPath WNS (ns) | area (µm²) | recipe | + front-end sweep: WNS | area | front end | synth_flow WNS | area |
|---|---|---|---|---|---|---|---|---|---|
| alu32 | 10 | −1.352 | 10,850 | delay_map_resyn | +0.841 | 11,936 | adder=kogge-stone | −0.922 | 10,870 |
| mul16_pipe | 9 | +0.474 | 17,922 | delay_map_resyn | +1.018 | 14,305 | booth | −0.411 | 12,463 |
| mul32_mac | 18 | +0.285 | 73,156 | delay_map | +0.054 | 62,125 | adder=han-carlson | −2.584 | 39,668 |
| fir8 | 12 | +1.347 | 15,664 | delay_map_resyn | +0.008 | 15,441 | adder=sklansky | +0.323 | 13,292 |
| aes_round | 8 | +0.751 | 59,641 | delay_syn2 | +0.751 | 59,641 | plain | +1.422 | 53,538 |
| sha256_core | 13 | +1.051 | 71,622 | delay_map_resyn | +1.051 | 71,622 | plain | −0.074 | 65,980 |
| crc32_8 | 4 | +0.360 | 2,791 | delay_map | +0.360 | 2,791 | plain | −0.030 | 2,153 |
| rr_arbiter16 | 6 | +0.116 | 3,791 | delay_map | +0.174 | 3,626 | adder=kogge-stone | −0.430 | 3,065 |
| uart | 4 | +0.308 | 4,079 | delay_map | +0.102 | 3,945 | adder=sklansky | +0.054 | 3,765 |
| spi_master | 4 | +0.326 | 4,770 | delay_map | +0.325 | 4,735 | adder=kogge-stone | +0.203 | 4,868 |
| apb_timer | 5 | −1.190 | 11,321 | delay_syn2 | −0.205 | 11,805 | adder=han-carlson | −0.065 | 11,347 |
| fifo_sync | 4 | +0.025 | 26,671 | delay_map | +0.020 | 26,603 | adder=kogge-stone | −0.602 | 27,948 |
| zx16_core_ahb | 10 | +0.933 | 22,401 | delay_map | +0.079 | 22,126 | adder=sklansky | −0.173 | 20,520 |
| zxip | 11 | −0.969 | 156,319 | delay_syn2 | −0.206 | 160,365 | adder=kogge-stone | −1.238 | 161,253 |
| ms_psram_ahb | 8 | −0.109 | 25,154 | delay_map_resyn | −0.109 | 25,154 | plain | +0.117 | 25,149 |
| uart_apb_sys | 10 | +3.698 | 17,748 | delay_choice_deep_v3 | +3.698 | 17,748 | plain | +3.971 | 16,917 |

| configuration | designs meeting timing | wall time, 16 designs |
|---|---|---|
| defaults (`abc_sweep: auto`, mapped at ss_max) | 12 | 156 s |
| defaults + front-end sweep | 13 | 702 s |
| mapped at the typical corner (`map_corner: typical`) | 10 | 158 s |
| typical corner + `abc_target: period` | 4 | 155 s |
| synth_flow, best pre-repair result per design | 6 | — |

The selection keeps the least area meeting timing, so a sweep can return less
slack at less area (fir8). SiPath often meets timing with more area than
synth_flow's runs (mul32_mac: 73k µm², meeting timing, against 40k missing by
2.6 ns); synth_flow maps with a stripped 120-cell Liberty and the full flow
there closes the remaining designs with OpenSTA-guided sizing after synthesis,
which SiPath leaves to OpenROAD after placement.

## Macro placement

Measured 2026-10-18. `examples/sram8.yaml` (eight sky130 1 KB SRAMs plus glue) and mcu8 (two
placed macros), each attempt scored by `macro_quick` (lower is better):

| design | method | macro-net HPWL (µm) | total quick HPWL (µm) | overflow | macro cost (µm) |
|---|---|---|---|---|---|
| sram8 | random, seed 1 | 150,547 | 574,065 | 7 | — |
| sram8 | cdlns | 146,339 | 628,305 | 39 | — |
| sram8 | mpl | fails (MPL-0003: no valid tiling) | | | — |
| mcu8 | random, best of 3 seeds | — | — | 0 | 53,061 |
| mcu8 | cdlns | — | — | 0 | 58,329 |
| mcu8 | mpl | — | — | — | 68,785 |

The `cdlns` rows were measured with the wall clock. Since 2026-10-22 the placer runs
on a work clock by default (`placer_budget: work`), so its result no longer varies
between runs ([hard macros](flow.md#hard-macros-macroplacepy)).

The random search wins on SiPath's score so far. cdlns gives the shortest
macro-net wiring on sram8, but it packs the SRAMs about 36 µm apart, and the
glue logic between them then routes with more overflow. The challenge's
proxy cost rewards that packing; SiPath judges by a quick route.

## Analog coupling

Measured 2026-10-18 and 19. Coupling from digital nets onto analog nets (worst corner), from
`analog_coupling.md`:

| design | net | unguarded, unshielded (fF) | guard + shields (fF) | shield coverage | total C (fF) |
|---|---|---|---|---|---|
| dp8 | ana_in[0] | 3.68 (2.78 from `clk`) | 0.00 | 93 % | 21 → 38 |
| mcu8 | vref_lo | 31.2 (from `core.pad_ch_0_i`) | 0.09 | 63 % | 130 → 196 |
| mcu8 | ana_in | 0.29 | 0.01 | 70 % | 65 → 115 |
| mcu8 | dac_out | 1.15 | 0.58 | 91 % | 47 → 96 |
| mcu8 | vref_hi | 9.8 | 9.7 | 47 % | 121 → 147 |

Both designs sign off clean with the shields (DRC 0, LVS match, antennas 0,
timing met). Before the guard, mcu8's router laid `core.pad_ch_0_i` 0.25 µm
from `vref_lo` for 340 µm, inside the analog NDR's spacing. `vref_hi`'s
remainder comes from met1/met2 digital runs about 2 µm beside its met3 run
along the ADC's pin edge: coupling between layers, which a same-layer shield
does not stop and the keep-away (as wide as the shields) does not reach.

## Rosetta (amd64) against native arm64

Measured 2026-10-16. `bench/arch_compare.py gcd8 aes` runs the
same flows on the ORFS image (amd64, Rosetta) and LibreLane's (arm64), one
after the other on an idle 18-core Apple M5 Max, 12 threads (wall seconds):

| run | amd64 (Rosetta) | arm64 (native) | arm64 gain |
|---|---|---|---|
| gcd8 explore | 17.5 | 11.0 | 1.59x |
| gcd8 full, to signoff | 63.5 | 34.0 | 1.87x |
| aes explore | 197.7 | 137.1 | 1.44x |
| aes full | 3,723 | crashed in post-route repair (2,061 s in) | — |

- Per step (gcd8 and the explore runs), arm64 is 1.3–2.7x faster on
  OpenROAD work and 2.7–4.8x on signoff tools (KLayout GDS 4.8x, density, LVS
  and DRC ~3x). In the full aes run its CTS is slower (71 s against 46 s).
- One detailed-routing iteration on aes is 1.5x faster natively (225 s
  against 341 s); the whole aes route takes the same time (1,169 s against
  1,160 s) because the older router converges more slowly (662 violations left
  after its 5th iteration against 288).
- aes synthesis is ~650 s on both: the RTL equivalence check runs to its
  timeout (inconclusive).
- LibreLane's OpenROAD segfaults in post-route `repair_timing` on aes
  (`grt::GlobalRouter::addDirtyNet` from a cell swap), the same family as its
  crash on the OpenFrame example: a bug of that build. The amd64 image stayed
  the default then; the default is now the SiPath tools image, native on
  arm64 ([PDKs and runtimes](pdks-and-runtimes.md)).
- Threads: with all 18 cores, Docker's VM leaves the host none; LibreLane's
  arm64 OpenROAD then takes 50 s for an aes global placement it does in 1.9 s
  at 12 threads (amd64: 3.2 s against 1.2 s), and detailed routing gains under
  5% past 12. On macOS the default is two thirds of the cores (`threads`;
  a step can take its own, e.g. `step_defaults: {place: {threads: 8}}`);
  12 threads also made the amd64 runs 3–34% faster than 18.

## Placement feedback on a dense UART

Run `python3 -m bench.route_feedback runs/uart-feedback --jobs 3` from
the repository root with a fresh output directory. Use one job for
sequential execution. The experiment uses the public SKY130 `uart_fifo`
design at 60% target core utilization. It varies placement density across
three starts. Each start shares its implementation through physical setup.

Each arm has a separate diagnostic fork with one detailed routing iteration
and an 8 × 8 marker grid. The feedback arm adds at most two partial placement
blockages from the baseline probe. The control samples the same number of
equal-area tiles uniformly without replacement, including empty tiles.
Both use a 55% density cap. Seeds are 621, 622 and 623 in start order.
All three arms run the full router separately from the diagnostic fork.
The DRC limit stays at zero. No diagnostic route supplies a scored layout.

| Density | First-iteration DRC markers | Worst setup (ns) | Cell area (µm²) |
| --- | --- | --- | --- |
| 72% | 126 / 183 / 208 | 12.915 / 12.912 / 12.955 | 6471 / 6482 / 6464 |
| 77% | 237 / 194 / 210 | 13.112 / 12.908 / 12.989 | 6476 / 6462 / 6500 |
| 82% | 271 / 266 / 294 | 13.162 / 12.995 / 12.741 | 6465 / 6511 / 6505 |

Each cell lists baseline, feedback and random in that order. All nine full
routes finished with zero DRC violations and passed embedded-macro signoff.
Density is informational in this flow. The [measurement record](data/uart-route-feedback.json)
includes hold slack, intervention boxes, image and PDK revisions and paired
deltas. SiPath base `2330713`, linux/arm64, 12 tool threads per job.

Feedback produced fewer early markers than random in all three starts, but
beat the untouched baseline in only two. Against baseline it averaged three
additional markers, 125 ps less setup slack and 14.6 µm² more cell area.
There is no demonstrated signoff benefit. Early routing pressure does not
establish persistent congestion. Test more designs and seeds before drawing
a general conclusion.

The runner writes a per-start report as arms finish and a final
`comparison.json`. Read the failed and skipped counts alongside the number
of pairs. A failed run contributes no invented timing or area and makes
the command return nonzero.

## Strategies, judged by the final result

`python3 bench/strategy_compare.py gcd8_crowded dp8 aes --repeats 2` runs each
design to signoff five ways and measures the end, not the step a strategy
changes: `defaults` (the reference flow), `sweep` (the default placement and
two densities in parallel, chosen at placement by `routability_then_wns`),
`adaptive` (two adaptive placement rounds), `search` (the sweep with `keep: 2`,
decided after extraction) and `adaptive_search` (adaptive rounds, then the
best two and the baseline carried to extraction). Measured as the other
benchmarks are (typical-corner slack, cells, cell area and routed wirelength
from the final DEF), plus the worst signoff corner's slack, slew violations,
DRC, wall time and the core-seconds the scheduler allocated. Runs went one at
a time; gcd8_crowded is gcd8 at 65% core utilization and placement density
0.8, the setting the adaptive rounds were first measured on; aes is the ORFS
benchmark's aes at its 3.6 ns clock (one run each, the sweep twice, measured
2026-10-22 and 23). Since 2026-10-26 (f0cdd4f) the script runs aes at 6.5 ns
(`bench/constraints/aes_6p5ns.sdc`), which no strategy's rows here measure:
rerunning the command gives 6.5 ns rows. The last column names the
code each row's runs ran; a cost ratio marked † is against defaults runs of
other code.

<!-- table:strategies -->
| design | strategy | runs | verification | WNS tt (ns) | WNS worst corner (ns) | cell area (µm²) | wirelength (µm) | DRC | slew viol. | wall (s) | core-s | core-s × defaults | SiPath code |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| gcd8_crowded | defaults | 2 | passed 2/2 | 6.981 | 4.213 | 1,672 | 3,438 | 0 | 0 | 70 | 725 | 1.00 | b09acdd |
| gcd8_crowded | sweep | 2 | passed 2/2 | 6.946 | 4.132 | 1,647 | 3,423 | 0 | 0 | 83 | 880 | 1.21 | b09acdd |
| gcd8_crowded | adaptive | 2 | failed 2/2: drv | 6.780 | 3.812 | 1,657 | 3,696 | 0 | 11 | 92 | 977 | 1.35 | b09acdd |
| gcd8_crowded | search | 2 | passed 2/2 | 6.981 | 4.213 | 1,672 | 3,438 | 0 | 0 | 121 | 1,330 | 1.83 | b09acdd |
| gcd8_crowded | adaptive_search | 2 | passed 2/2 | 6.981 | 4.213 | 1,672 | 3,438 | 0 | 0 | 169 | 1,896 | 2.61 | b09acdd |
| dp8 | defaults | 2 | passed 2/2 | 5.812 | 0.831 | 1,790 | 7,230 | 0 | 0 | 66 | 789 | 1.00 | dd0899a* |
| dp8 | sweep | 2 | passed 2/2 | 5.812 | 0.831 | 1,790 | 7,230 | 0 | 0 | 66 | 783 | 0.99 | dd0899a* |
| dp8 | adaptive | 2 | passed 2/2 | 5.812 | 0.831 | 1,790 | 7,230 | 0 | 0 | 70 | 839 | 1.06 | dd0899a* |
| dp8 | search | 2 | passed 2/2 | 5.812 | 0.831 | 1,790 | 7,230 | 0 | 0 | 107 | 1,276 | 1.62 | dd0899a* |
| dp8 | adaptive_search | 2 | passed 2/2 | 5.812 | 0.831 | 1,790 | 7,230 | 0 | 0 | 111 | 1,320 | 1.67 | dd0899a* |
| aes | defaults | 1 | failed 1/1: drv, setup | 0.233 | −2.383 | 136,273 | 583,437 | 0 | 34 | 3,807 | 37,420 | 1.00 | 5bc8ddb* |
| aes | sweep | 1 of 2 (timeout) | failed 1/1: drv, setup | 0.233 | −2.383 | 136,273 | 583,437 | 0 | 34 | 3,794 | 37,237 | 1.00† | 04ee8af, e895ae5 |
| aes | adaptive | 1 | failed 1/1: drv, setup | 0.233 | −2.383 | 136,273 | 583,437 | 0 | 34 | 5,269 | 39,031 | 1.04† | 04ee8af |
| aes | search | 1 | failed 1/1: drv, setup | 0.233 | −2.383 | 136,273 | 583,437 | 0 | 34 | 5,931 | 62,816 | 1.68† | 04ee8af |
| aes | adaptive_search | 1 | failed 1/1: drv, setup | 0.233 | −2.383 | 136,273 | 583,437 | 0 | 34 | 5,254 | 54,787 | 1.46† | 04ee8af |
<!-- /table -->

- **Every repeat gave the same result:** the same final DEF by digest
  (`final_def_sha256` in each record), the variation in wall time only (two
  runs that the machine's sleep stretched were run again).
- **No strategy beat the defaults on gcd8_crowded or dp8.** On gcd8_crowded
  the sweep's placement score picked density 0.9 (4.634 ns placement slack
  against the default's 4.614), which ended behind the defaults at signoff:
  0.035 ns less slack at the typical corner and 0.08 ns at the worst one,
  for 1.5% less cell area. Both searches, decided after extraction, ended
  with the defaults' final DEF; on dp8 every strategy ended with the same
  final DEF.
- **Adaptive rounds alone made gcd8_crowded worse at the end:** 0.2 ns less
  slack at the typical corner, 0.4 ns at the worst one, 11 slew violations
  against none, for a placement that looked better by its heatmaps; both
  runs fail verification on those slew violations (the table counts each
  row's verdicts over all its runs). Carried to extraction with the baseline
  kept (`adaptive_search`), the baseline won and the final result was the
  defaults', at the cost the last column gives.
- **The bounded search costs** the last column's multiple of the defaults'
  core-seconds with one extra branch, and returns the defaults' result when
  the baseline is best: it is insurance, not a gain, on these designs.
  Core-seconds are the scheduler's allocation (each attempt's seconds times
  its threads), not measured CPU; synthesis is apart.
- **aes: preliminary, one run each, across three revisions.** The defaults
  run is from 5bc8ddb with uncommitted changes (no source archive), the
  adaptive, search, adaptive_search and first sweep runs from 04ee8af, the
  second sweep run from e895ae5. Within that: every completed run ended with
  the same final DEF by digest, and every one started routing from the same
  placement and clock-tree checkpoint, byte for byte. That supports "no
  strategy changed the aes result in these runs", not a comparison under one
  source revision.
- **One aes run stalled.** The first sweep run started detailed routing from
  that same checkpoint and followed the other runs' violation counts
  iteration for iteration (16,778 down to 31), then stopped progressing in the
  iteration where they reached 0, and ran into the 4-hour command timeout;
  the search run on the same revision completed from the same checkpoint,
  and so did the second sweep run on e895ae5. It is counted as a failed run.
  Its cause is not established: a repeat of the sweep pinned to one revision
  (with the checkpoint and layout digests kept) is the open experiment.

## Exploration mode

Run `sipath run gcd8 runs/estimate --explore` with the
[full setup](../README.md#set-up-a-local-checkout). In a fresh run,
open `runs/estimate/route_digital/0/ppa.json` and inspect
`timing.clocks[].by_corner`. SiPath estimates each period as
`period − setup_slack / N`, where the
active clock edges and setup multicycle exception determine the path
window `N` in cycles. At 10 ns with −1 ns slack, a full cycle implies
11 ns and a half cycle implies 12 ns. The longest supported estimate
limits each clock.

On 2026-12-29, GCD8 at [`1e8e947`](https://github.com/shalan/sipath/tree/1e8e947e1b9c3952a1d1d86b14b2535cb52b0e6d)
used the locked Linux Arm64 image with 12 threads. At the typical corner
with global-routing parasitics, `clk` had +6.932489 ns of limiting slack
over one cycle. Subtracting that from 10 ns gives **3.067511 ns
(326 MHz)**. Adding the default 5% margin and rounding up to 0.01 ns
gave a **3.23 ns** period to test.

With several physical clocks, check I/O and clock crossings separately.
Missing evidence or an unsupported timing window can suppress an
estimate. [Review the assumptions](flow.md#exploration-mode) and rerun
static timing analysis at the proposed period.

An earlier run on 2026-10-19 used the ORFS image under Rosetta. It
reached global routing in 20 seconds, estimated 3.39 ns (295 MHz),
suggested 3.56 ns and reported 1,637 µm² of cells at 0.87 mW.

## Thread-count reproducibility observation

See [strict reproducibility](pdks-and-runtimes.md#strict-reproducibility-and-thread-experiments)
for the procedure. Repeat each thread count with fresh runs before assuming
that changing resources preserves physical results.

On 2026-10-26, six fresh `gcd8.yaml` runs (two each at 1, 2 and 4 threads)
completed with configured verification passed. Every available selected-stage
checkpoint and DEF matched byte for byte across all six runs, and the compared
metrics had no differences. Absent DEF outputs are unknown, not equality evidence.

| Threads | Repeat 1 (s) | Repeat 2 (s) |
|---|---:|---:|
| 1 | 84.8 | 87.5 |
| 2 | 79.0 | 77.7 |
| 4 | 75.4 | 76.2 |

The machine was macOS (Darwin 25.6.0), arm64, 18 logical cores, Python 3.14.7;
the locked `linux/amd64` ORFS image ran under emulation. The recorded base commit
was `1b33dc7d9b48-dirty`, with the strict-mode implementation under development:
code digest `7fc8c9155725a153`, tracked-diff digest `fb6597cec99fcde9`, and
untracked benchmark-driver digest `27c6214604b06aec`. This was **not a clean
committed-source benchmark**; it predates the driver's source-archive metadata.
The locked ORFS image digest was
`sha256:751a77afcade9882b51427e6d9d079b8e270e7a8f4aa66df2d0659457d1c29fd`,
and the open_pdks release was `8afc8346a57fe1ab7934ba5a6056ea8b43078e71`.

Other physical validation ran on the host concurrently. The elapsed times are
observations, not a controlled scaling comparison. Matching artifacts on one
small design do not establish general thread invariance or determinism.
