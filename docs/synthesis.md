# Synthesis

Part of the [SiPath documentation](README.md).

The `synth` step turns RTL into a flat gate-level netlist with Yosys (a tool
step: no OpenROAD process). Its defaults come from measurements, its own and
[shalan/synth_flow](https://github.com/shalan/synth_flow)'s (16 designs, OpenSTA
at the slow corner with the Liberty wire-load model).

1. **Read.** Yosys's Verilog reader, or slang for SystemVerilog
   (`frontend: auto|yosys|slang`; `auto` takes slang for `.sv` sources when the
   image's Yosys has `read_slang`, built in or as the plugin). Lint, synthesis
   and the equivalence check read the RTL the same way
   (`examples/gcd8_sv.yaml`: package, enum, packed struct, function).
2. **Lint.** Yosys: implicit nets, hierarchy errors, undriven or multiply
   driven nets and combinational loops are errors, through either reader. A
   name used without a declaration is an implicit net, unless its source sets
   `` `default_nettype wire`` itself. Loops through several modules count too
   (`lint_loops.log` lists their cells and wires); one through arithmetic is
   confirmed on gates first. Verilator
   `--lint-only -Wall` when found (`verilator: auto|on|off`; host, native tool
   or image); library cells and macros the RTL instantiates get stub modules.
   Delays such as `q <= #1 d` are ignored (`--no-timing`), as synthesis
   ignores them.
   Warnings are counted, `lint_strict` makes them fatal.
3. **Generic synthesis.** `synth -flatten -noabc` with the front-end options
   (`synth_opts`: `booth`, `adder=kogge-stone|han-carlson|sklansky`, `noshare`,
   `nofsm`, `noalumacc`, `opt_dff_sat`, `opt_full`), optional retiming
   (`retime`), registers named after the wire they drive (`acc[3]_reg`,
   `keep_names`). With `clock_gating: true` (off by default), integrated
   clock-gating cells next ([clock gating](#clock-gating)).
4. **Mapping at the slow corner** (`map_corner`, default the timing corner):
   flops by `dfflibmap`, latches to the Liberty's smallest plain latch of each
   enable polarity (sky130 hd: `dlxtp_1`, `dlxtn_1`; a latch with a reset gets
   it as logic on its data and enable; [#194](https://github.com/shalan/sipath/issues/194)),
   logic by ABC with a recipe and the boundary model, the
   SDC's driving cell and output load (else the PDK's defaults for a macro),
   written as ABC's two-line constraint file in fF. ABC's reader knows only
   those two statements; an SDC handed to it as is loses the load
   (`set_load -pin_load` reads as 0), so SiPath resolves the SDC itself
   ([clocks and I/O conditions](#clocks-and-io-conditions)).
5. **Recipe sweep and selection.** `abc_sweep` maps with several recipes in
   the same attempt (default `auto`: synth_flow's five delay recipes plus
   `area_map`; `delay`, `area`, `balanced`, recipe names separated by commas, or
   `off`). Each netlist is
   timed by OpenSTA at the slow corner with the wire-load model
   (`synth_wns_ns`, `synth_tns_ns`), and `synth_select` keeps the least area
   that meets timing, else (no recipe meets timing) the fastest netlist
   (`synth_fallback: best_slack`, the default; or `knee` of the slack/area
   front, `least_area`). `abc:
   <recipe>` maps with one recipe. No ABC delay target by default
   (`abc_target: none|period|<ps>`).
6. **Checks and proof.** An unmapped cell (e.g. a latch in a Liberty with no
   plain latch) or an excluded cell fails the step. The selected netlist is
   then checked against the RTL (Yosys, cell functions from the Liberty file,
   on both sides: a standard cell the RTL instantiates is its function there
   too, unless the RTL defines a module of that name;
   [#195](https://github.com/shalan/sipath/issues/195)). A latch, on either
   side, is a register that holds its value while its enable is off, and
   starts as a flop does in each proof below. The base check does not pair
   latches, so a design with latches is proven by the induction over
   undefined values or the bounded check:
   - **clocks first**: the SAT checks below step every flop at once,
     whatever clocks it, so they cannot see a flop on the wrong clock or
     edge. Each flop's clock is followed back through buffers and inverters
     to an input port (an inverter flips the edge), in the RTL and in the
     netlist. A netlist flop clocked from a port or edge no RTL flop uses,
     or other than the RTL register of its name, fails the step
     ([#137](https://github.com/shalan/sipath/issues/137)); the result
     records the `clocks` it found. A clock made by logic gives an
     inconclusive result. Reading a previous gated-clock result also
     requires a recorded clock-domain check.
   - **several clocks**: with more than one clock domain (two clocks, or
     both edges of one), stepping every flop at once would prove the netlist
     only for clocks that always tick together, so a register moved across
     a clock crossing would pass. Yosys `clk2fflogic` compares successive
     samples of each clock on both sides. A held level causes no edge,
     including when the same pin is also used as data or both polarities
     are used. Asynchronous controls and transparent latches are lowered
     with the same sampled model. The result records
     `model: sampled clock transitions`. Older multi-clock proofs need
     to be rerun because their clock model could miss a legal trace.
     For a bounded check, SiPath uses `2 * equiv_depth` samples because
     successive active edges require an intervening opposite level.
     The default depth of 10 gives 20 samples, including the initial
     sample. The number of active edges depends on reset and each clock's
     waveform. A clock can stay idle for the whole trace. The output records
     the configured `depth` and the SAT bound in `samples`. Earlier bounded
     multi-clock results that lack this bound require a rerun.
   - **macros**: a design with hard macros (or `rtl_blackboxes`) is checked
     at their boundary ([#14](https://github.com/shalan/sipath/issues/14)).
     SiPath retains each opaque instance through elaboration, including one
     with unused outputs. Liberty declares the mapped interface when
     available. An HDL black-box declaration also supports stub-only macros.
     Each instance's outputs become inputs shared by
     the RTL and the netlist, and its inputs become outputs compared every
     cycle. A wrong address, data, chip-select or clock connection of a
     macro is found (sram8: one SRAM's `csb0`, `addr0`, `din0` or `dout1`
     rewired, each refused); what the macro does inside is not checked, and
     the result records `macro_boundary` with the instance and pin counts
     and the separator used for the generated port names. A missing instance,
     different type, different effective parameters, or mismatched pin
     widths or connections fails the check. A bidirectional pin on either
     side makes the boundary inconclusive.
   - **induction** (first, with `equiv: auto`, the default; alone with
     `equiv: induct`): signals of the same name are paired (the netlist
     names a register bit's output `name[i]`, and the RTL is split to
     single-bit wires to match) and proven by induction, every pair assumed
     equal in the two cycles before; pairs it leaves get each one's logic
     proven up to the paired signals, and induction again. That is the
     induction step: once every pair is equal for two cycles, they stay
     equal for every input sequence. A pair left unproven (a register
     synthesis merged, duplicated, retimed or re-encoded has no partner) is
     not a counterexample.
   - **base from reset**, when every pair is proven: every pair equal in
     the first two cycles, reset held in the first, for every input
     sequence and every power-up state. A register the RTL never resets
     may power up in any state, so each paired register starts with the
     netlist register's power-up value; every other register on either
     side starts free. Only the step and its base together are a proof. A
     netlist flop that holds a value the RTL has as a constant (#124) passes
     the step and fails the base. So does a register synthesis moved
     through logic: on aes, Yosys registers each S-box's output where the
     RTL registers its input, and those 160 netlist registers have no RTL
     register to share a power-up value with.
   - **induction over undefined values**, when the base does not hold
     ([#135](https://github.com/shalan/sipath/issues/135)): the same
     signals, compared every cycle in a miter, by temporal induction. The
     RTL keeps each declared initialization bit. Its remaining register
     bits start undefined, as in the bounded check. The netlist registers
     may start in any defined state and stay defined. Before accepting an
     induction proof, SiPath checks that the reset, initialization, and
     definedness assumptions admit a power-up trace. A saved undefined-aware
     result without this witness requires re-verification. In the base case,
     reset is held in the first cycle and every compared signal must agree
     wherever the RTL is defined for k cycles. The induction step checks
     that agreement extends to the next cycle. k grows to `equiv_undef_steps` (3).
     For example, two uninitialized registers that always capture the same
     data on the same enable may compare equal in the netlist from power-up.
     Their RTL comparison is undefined until the first write. Different
     explicit initial values make that same tie-high implementation fail.
     Proven, the netlist matches the RTL in every cycle of every input
     sequence, except where the RTL's value depends on a register it never
     set: those values are don't-cares, as in the bounded check. This is
     what covers a register moved through logic: on aes the netlist keeps
     `w[3]` and also registers `S-box(w[3])`, two registers that disagree
     at power-up, which no single RTL power-up state can match, but which
     agree wherever the RTL's value is defined. A difference it finds may be
     an internal signal, not an output, so the bounded check then decides.
     A netlist with an undefined constant skips it: holding the netlist's
     flops defined would contradict that constant. If the miter cannot be
     built, the output says why (`error`) and the bounded check decides.
   - **clock gates as enables**: Yosys has no function for an integrated
     clock-gating cell (its Liberty gives a state table), so the check reads
     a copy of the netlist in which each ICG is what it does each cycle, an
     enable: every flop it gates is clocked by the ICG's clock and loads
     `GATE ? D : Q`. That holds when the gate's setup and hold to its clock
     are met, which static timing checks. The result records
     `clock_gates_as_enables`. An ICG kind other than a plain latch-based one
     (`latch_posedge`, `latch_negedge`), an ICG clocked by another, or a gated
     clock reaching anything but a single-bit flop's clock pin fails the
     step.
   - **bounded**, when pairs stay unproven, neither the base nor the
     induction over undefined values holds, or they time out (or first, with `equiv: bounded`, then induction on its
     timeout): a miter checks equal outputs for every input sequence within
     `equiv_timeout` (600 s). For a single clock domain, `equiv_depth`
     counts cycles (default 10). For several domains the bound is twice
     that many samples. A configured reset is asserted at the first step.
     The RTL's registers start undefined, so outputs that depend on a register
     it never set are don't-cares; the netlist's start at any defined value,
     as hardware powers up (`flops` in the output counts both). Both used to
     start undefined, and the netlist's gates spread an undefined value
     further than the RTL's muxes do: picorv32, whose RTL leaves datapath
     registers unreset and assigns `'bx`, failed with differences of X
     against a defined value only (#157). A netlist register that should
     have been reset still differs, from some power-up value. An RTL
     register bit with a declared initial value starts at it (#163). A
     first SAT run finds a power-up state these assumptions admit; without
     one the proof would hold of nothing, and the step fails. A
     counterexample fails the step.

   aes at 3.6 ns (measured 2026-12-10): induction proves the step for all
   562 pairs (434 register bits and the outputs) in 72 s, and the base check
   fails in 7 s on the 160 registers synthesis moved behind the S-boxes. The
   induction over undefined values then proves it at length 2 in 305 s,
   with all 554 RTL flop bits starting undefined and all 562 netlist flop
   bits in any state: equivalent, 388 s in all. Before #135 the bounded
   check ran out its 600 s there and aes was inconclusive (711 s); before
   #124 the step alone was reported as a proof. The same netlist with one
   NAND made a NOR left 16 pairs unproven, and the bounded check found the
   difference (331 s). Run directly on an aes netlist (synthesized at 8 ns),
   the induction over undefined values does not prove it with one NAND made
   a NOR or one OR made an AND: its base finds a difference within 3 and 4
   cycles. gcd8: Yosys re-encodes its state machine, so induction leaves the
   3 state and done pairs (of 27) in about a second and the bounded check
   decides. The outcome is in the attempt's
   `equiv` metric and output:

   | `equiv` | meaning | the step |
   |---|---|---|
   | `equivalent by register correspondence (N signal pairs, induction from reset)` | every pair proven, and equal after reset (`bounded` in the output when `equiv: bounded` timed out first) | succeeds |
   | `equivalent by induction from reset (N signal pairs, induction length K; undefined RTL values as don't-cares)` | every pair proven, the base does not hold, and the induction over undefined values does (`undef_induction` in the output) | succeeds |
   | `equivalent for N cycles from reset` | bounded, single domain: no difference within N cycles (`induction` in the output: what induction left, or its base and the induction over undefined values that did not hold) | succeeds |
   | `equivalent for N samples from reset` | bounded, multiple domains: no difference within N samples across all clock waveforms | succeeds |
   | `mismatch` | bounded: a counterexample (in the error, and `equiv.log`) | fails |
   | `inconclusive (induction: N of M signal pairs unproven; bounded: timeout)` | `auto`: neither decided (`induction.unproven` lists the pairs) | succeeds (`equiv_on_timeout: fail`: fails) |
   | `inconclusive (all N signal pairs inductive, but not all equal after reset)` | `induct` alone, or `bounded` timed out first: the step holds, its base does not (`base` in the output) | succeeds (`equiv_on_timeout: fail`: fails) |
   | `inconclusive (N of M signal pairs unproven)` | `bounded` timed out, then induction proved some pairs, not all, or `induct` alone (`unproven` lists them) | succeeds (`equiv_on_timeout: fail`: fails) |
   | `inconclusive (timeout)` | induction ran out of time (after `bounded` timed out, or alone) | succeeds (`equiv_on_timeout: fail`: fails) |
   | `skipped` | recorded before the check took macros (#14): synthesize again | succeeds |
   | (none) | `equiv: off` | succeeds |

   The reset comes from `equiv_reset`, or else from the port names
   (`rst_n`, `PRESETn`, ... active low; `rst`, `reset`, `arst` active
   high). A name is a guess, so the RTL decides the level when it uses the
   port only one way (`negedge rst` or `if (!rst)`: active low; `posedge`
   or `if (rst)`: active high), and the step records that as `equiv_reset`
   in its outputs. The AES of the [benchmarks](benchmarks.md) names its
   active-low reset `rst` (`if(!rst) dcnt <= 4'h0`): it was held at 1, out
   of reset; it is now checked with `rst=0`. All 562 register pairs are
   inductive, but the state registers (`sa00`, ...) are never reset and
   synthesis moved them behind the S-boxes, so the base check starts them
   free on both sides and finds `text_out` different in the second cycle;
   the induction over undefined values proves it.

   A run that ends without a result (no verdict and no timeout in the log)
   fails the step. `equiv_on_timeout` decides what an inconclusive result
   does: `warn` (the default: the step passes, the run's
   [verdict](signoff.md#the-runs-verdict) is inconclusive), `fail` (the step
   fails) or `pass` (accepted: the verdict counts it as passed and says so in
   a note).

Recipes live in `sipath/synth_recipes/`: 18 from synth_flow (with its notes)
plus SiPath's `area_map` and `speed_sizing`; a new one is a `.abc` file there.
Its objective sets (top five per objective on its bench) are the `abc_sweep`
names. A sweep can also be separate attempts, front ends included:

```yaml
flow:
- step: synth
  sweep: delay                                  # or area, balanced, or a list of recipes
  synth_opts_sweep: [[], [booth], [adder=kogge-stone], [adder=han-carlson]]
```

Each recipe x front end becomes an attempt, picked by `synth_select`.

Why these defaults (numbers from the [synthesis bench](benchmarks.md#synthesis-bench)):
- **No delay target.** With `abc_target: period`, 4 of 16 designs meet timing
  against 10 without (both mapped at the typical corner); synth_flow found
  the target worse on 190 of 256 runs. ABC relaxes against its own wireless
  model, slack OpenSTA does not see.
- **Mapped at the slow corner.** 12 of 16 meet timing against 10 mapping at
  the typical corner; slack better on 14 designs.
- **Boundary model.** On aes it gains 1.7–3 ns of slack for 1–2% area.
- **Judged at the slow corner with wire load.** Judged at the typical corner
  without wires, the estimate shared ABC's blind spot and favoured the delay
  target.
- **A sweep, not one recipe.** No recipe wins everywhere: `area_map` is the
  smallest on gcd8 at 10 ns and the slowest on aes at 3.6 ns.

Macros without a Liberty file: with `auto_blackbox: true` (on the design, or
per macro), a black-box model is written from the macro's LEF into
`<workdir>/models/` (pin directions with buses, a default pin capacitance,
the LEF's area, no timing arcs, supply pins left out). Yosys resolves the
instance with it and OpenROAD links against it; paths through the macro are
not timed, and the run's provenance lists each model and any pin whose
direction had to be assumed. It is off by default: without it, synthesis
fails and the message names the macros and the ways out.

## Clocks and I/O conditions

ABC takes one delay target, one driving cell and one output load. An SDC can
hold several clocks, a load per port and any Tcl. SiPath finds ABC's values
in two ways ([#737](https://github.com/shalan/sipath/issues/737)):

- **As text**, when the SDC states them literally: one clock with a source,
  one `set_driving_cell` for all inputs, one `set_load` for all outputs. No
  tool runs for this.
- **Evaluated by OpenSTA before mapping**, otherwise: Tcl arithmetic, a loop
  or condition, a sourced file, several or generated clocks, loads per port.
  The same front end maps the design once with a plain `map`, so registers
  already have the names the SDC uses. On PicoRV32 this took 8 s.

| ABC gets | From the evaluated SDC |
|---|---|
| Delay target (only with `abc_target: period`) | The period of `abc_target_clock`. Without it, the first clock the SDC creates that is not virtual, with a warning if another clock has another period |
| Driving cell | The one most inputs have, clocks left out |
| Output load | The one most outputs have (pin and wire load together) |

`abc_period_ps` replaces the SDC's period. An SDC that OpenSTA cannot read
fails synthesis with OpenSTA's message.

After mapping, the timing estimate reads the SDC on the netlist, and SiPath
compares that evaluation with what ABC was given. A difference is a warning.
Three outputs of the attempt keep the evidence:

- `abc_inputs`: the target, the cell and the load, where each came from
  (`target_from`, `boundary_from`), why an evaluation was needed
  (`evaluated_because`), what one value leaves out (`limits`) and the
  warnings (`notes`).
- `constraints`: the evaluation on the selected netlist (`schema: 1`).
  `clocks` has each clock's name, period, waveform and sources, and for a
  generated clock its master, source pin and divider or multiplier.
  `relations` has the clock groups and the false paths between clocks.
  `unresolved` lists generated clocks without a master, and `warnings` what
  OpenSTA could not match while it read the SDC. `applied` is the SDC as
  OpenSTA wrote it back.
- `abc_sweep`: the recipes compared. `why` says when some of them failed.

**Limits.** A single target cannot describe paths between clocks or a second
period, and ABC does not see exceptions, I/O delays or uncertainty. The
OpenSTA estimate after mapping uses all of them, and recipes are chosen by
that estimate. With `timing: false` there is no evaluation after mapping.

[Constraint coverage](constraint-coverage.md) records which clocks, ports,
endpoints and exceptions the SDC reaches, here and at every later stage.

## Clock gating

`clock_gating: true` (off by default) puts an integrated clock-gating cell
(ICG) in front of each set of flops that share a clock and an enable, using
Yosys's `clockgate` pass. It needs Yosys 0.46 or later: the step checks
`yosys -V` first and stops on an older one. The image has 0.68. After generic
synthesis and before `dfflibmap`:

```
dfflegalize -cell $_DFF_?_ 01 -cell $_DFFE_??_ 01 ... (every flop type but $_SDFFE_)
opt_merge
opt_clean
clockgate -liberty <mapping Liberty> -min_net_size <clock_gating_min_flops> -dont_use ...
opt_clean
```

- **`dfflegalize`** turns reset-over-enable flops (`$_SDFFE_`) into
  enable-over-reset ones, which `clockgate` can take. `opt_merge` and
  `opt_clean` then merge the enable logic it duplicates; without them those
  flops end up in groups of one.
- **`clockgate`** takes the smallest ICG in the Liberty that the flow's
  dont-use list allows (sky130 HD: `dlclkp_1`). It gates sets of at least
  `clock_gating_min_flops` flops (3 by default). The Liberty is read as a
  black box first, as every synthesis run does.
- **No usable cell:** `clock_gating` is refused before the run when the
  dont-use list leaves no ICG. This is the case for `ihp-sg13g2`, whose PDK
  excludes both of its ICGs (`sg13g2_lgcp_1`, `sg13g2_slgcp_1`) from place and
  route.
- **After synthesis:**
  - `synth_clock_gates` counts the ICGs in the netlist.
  - The equivalence check reads each one as an enable.
  - OpenROAD's CTS treats ICGs as part of the clock network: it splits each
    one per sink cluster and sizes the copies to drive like a clock buffer
    (`CTS-0233`, `CTS-0232` in its log). On gcd8 no max-capacitance, slew or
    fanout violation was left after CTS or at signoff.
  - Static timing checks each ICG's enable against its clock (a
    clock-gating setup and hold check).

gcd8 at 10 ns (sky130A, same run otherwise, measured 2026-12-09):

| | off | on |
|---|---|---|
| ICGs (synthesis; after CTS) | 0 | 3 `dlclkp_1`, each gating one 8-bit register (`x`, `y`, `result`); 7 after CTS split them (2 `dlclkp_2`, 5 `dlclkp_4`) |
| Synthesized cells; area | 177; 1,435 µm² | 149; 1,299 µm² (−9.5%) |
| Synthesis setup slack (ss) | 4.806 ns | 4.786 ns |
| Instances after CTS; at signoff | 296; 565 | 256; 493 |
| Signoff setup / hold slack | 4.219 / 0.175 ns | 4.366 / 0.142 ns |
| Worst ICG enable check, setup / hold (ss) | — | 5.38 / 1.11 ns |
| Equivalence | 10 cycles from reset | 10 cycles from reset (ICGs as enables) |
| DRC, LVS, antenna, max cap/slew/fanout | clean | clean |
| gcd8 testbench, synthesized and signoff netlists | pass | pass |

The power the flow reports drops from 0.418 to 0.200 mW, but that figure comes
from OpenSTA's default switching activity, not from simulation. It is not a
measured saving.

Two larger designs (sky130A, measured 2026-12-10):

| | uart_fifo off | uart_fifo on | aes, synthesis only, off | aes, synthesis only, on |
|---|---|---|---|---|
| Flops gated | – | 110 of 129, by 17 ICGs (3 to 9 flops each); 28 after CTS | – | 131 of 562, by 2 ICGs (128 and 3 flops) |
| Synthesis area | 5,525 µm² | 4,926 µm² (−10.8%) | 81,108 µm² | 73,892 µm² (−8.9%) |
| Signoff cell area | 6,387 µm² | 6,011 µm² (−5.9%) | – | – |
| Signoff setup / hold slack | 13.24 / 0.103 ns | 13.72 / 0.101 ns | – | – |
| DRC, LVS, max cap/slew/fanout | clean | clean | – | – |
| Equivalence | 10 cycles from reset | 10 cycles from reset | equivalent by induction over undefined values | equivalent by induction over undefined values (ICGs as enables) |

aes's equivalence was inconclusive in the runs that measured the rest of this
table, gated or not; the equivalence row is the rerun described next. Since
[#135](https://github.com/shalan/sipath/issues/135) both are proven
(synthesis-only reruns at 3.6 ns, 2026-12-10: 388 s ungated, 387 s with its
2 ICGs checked as enables). The uart_fifo ICG enable checks were not
reported separately; signoff timing passed with them.

## The fallback when nothing meets timing

Measured 2026-10-21, each design to signoff with each fallback (`least_area`
was worst on timing everywhere, and is not shown). The default changed from
`knee` to `best_slack` on these results. Written from the records in
`bench/results/`: the synthesized netlist's area, and for the ORFS designs
also the final cell area after repair (they move in opposite directions on
aes: the faster netlist is 4% larger, and needs less repair).

<!-- table:fallback -->
| design | slack at ss_max: knee | best_slack | synthesized area (µm²) | final cell area (µm²) | routed wirelength (µm) | slew violations | runs (knee / best_slack) |
|---|---|---|---|---|---|---|---|
| aes (ORFS) | −3.460 ns | −2.383 ns | 77,743 → 81,108 | 148,639 → 136,273 | 650,995 → 583,437 | 127 → 34 | completed / completed |
| gcd (ORFS, 1.1 ns) | −3.079 ns | −3.079 ns | same | same | same | same | completed / completed |
| alu32 (10 ns) | −1.990 ns | −1.209 ns | 10,723 → 12,314 | – | 58,270 → 74,224 | 25 → 42 | failed: signoff / failed: signoff |
| apb_timer (5 ns) | −0.970 ns | −0.234 ns | 11,321 → 11,627 | – | 35,813 → 38,187 | 0 → 14 | failed: signoff / failed: signoff |
<!-- /table -->

alu32's and apb_timer's runs failed signoff (`fail_on_violation` on, the
default; the last column): their numbers are read from the signoff report
each run wrote, and their records carry no commit or input hashes.
`best_slack` gives the better slow-corner slack on three designs and ties on
the fourth; its cost in area, wire and slew violations depends on the design
(`route_repair`'s `drv_sizing` sizes up the drivers of slew violators after
routing). None of the four meets timing at the slow corner with either.
`bench/repeat_compare.py` reruns the comparison.

