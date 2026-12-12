# sipath issues found while building SiFT

Filed on 2026-12-10 as shalan/sipath#157 to #161, #190, #194 and #195 (all but #190 fixed in sipath as of
2026-12-11; each section says by which pull request). Items 9 to 12 filed on 2026-12-11 as #219 to #222.

Ordered by how much they cost a plugin author or a user today.

## 1. [#157](https://github.com/shalan/sipath/issues/157) synth: bounded equivalence fails falsely on RTL that assigns `'bx`

**Status:** fixed by [#200](https://github.com/shalan/sipath/pull/200).

**Seen on:** picorv32 (the RTL assigns `'bx` in 25 places on purpose and
leaves datapath registers unreset).

**What happens:** `synth` stops with "the netlist differs from the RTL within
10 cycles from reset". With `-make_outputs` the counterexample at cycle 8
(reset asserted again) is X against a defined value only:

| output | RTL (gold) | netlist (gate) |
|---|---|---|
| `pcpi_rs1` (= `reg_op1`) | `0…0` | `00x…x` |
| `pcpi_insn` | `x…x` | `0…0` |
| `trace_data` | `x…x` | `0…0` |

`miter -ignore_gold_x` hides the last two; the first fails because the gold
side is defined and the gate side, an unreset flop, is still X.

**Workaround:** `variants: [{equiv: induct, equiv_on_timeout: warn}]`
(verdict inconclusive: induction leaves 1,345 register-file pairs unproven).

**Proposal:** treat a gate-side X as a mismatch only where the gold value does
not itself come from an X assignment or an unreset register (e.g. run the
miter with both sides' unreset registers tied to the same free variables), or
compare from the first cycle after every register has been written.

## 2. [#158](https://github.com/shalan/sipath/issues/158) A plugin's tool steps cannot be selected by the default score

**Status:** fixed by [#196](https://github.com/shalan/sipath/pull/196).

**What happens:** a tool step registered by a plugin finishes (`status: ok`)
and is then rejected with "no score": `scores.auto` recognises only sipath's
own tool-step metrics (`synth_area_um2`, `chip_check_pass`,
`precheck_pass`). Every SiFT tool step needs `score: sift_done` in each design
file.

**Proposal:** `registry.step(..., score="name")` declaring the step's default
score (used when the flow item names none); or `auto` falling back to "any
finished attempt" for a step whose metrics it does not know.

## 3. [#159](https://github.com/shalan/sipath/issues/159) Tool steps see only the directories sipath mounts

**Status:** fixed by [#196](https://github.com/shalan/sipath/pull/196).

**What happens:** a tool step that needs a PDK file sipath does not use itself
(here the cell Verilog models, `libs.ref/<lib>/verilog`) gets "No such file or
directory" inside the container. SiFT works around it with
`runner(ctx).mount(dir)`, which is not documented for plugins.

**Proposal:** document `runner.mount()` for plugins (or a `ctx.mount(path)`),
or mount the whole PDK tree read-only for tool steps.

## 4. [#160](https://github.com/shalan/sipath/issues/160) Unit test `TypedConfig.test_resolution_order` fails with a plugin installed

**Status:** fixed by [#196](https://github.com/shalan/sipath/pull/196).

**What happens:** with any plugin installed that registers a signoff check
(SiFT's `sift_chain`), `params.resolve("signoff", {})["checks"]` includes it
and the test's comparison with `params.SIGNOFF_CHECKS` fails. CI does not see
it (no plugins installed); a developer with plugins installed does.

**Proposal:** compare against the built-in checks only, or run the unit tests
with entry-point plugins disabled.

## 5. [#161](https://github.com/shalan/sipath/issues/161) An SDC with an unrecognised command silently disables resume

**Status:** fixed by [#197](https://github.com/shalan/sipath/pull/197).

**What happens:** `set_input_delay … [delete_from_list [all_inputs] [get_ports clk]]`
makes the SDC "unverified"; every resume then re-runs every step, with one
WARNING line per step. On picorv32 that is the whole flow each time.

**Proposal:** recognise `delete_from_list` / `remove_from_collection` (pure
queries), and print the reason once at the start of the run with the line
that caused it.

## 6. [#190](https://github.com/shalan/sipath/issues/190) An antenna diode pushes a net over max fanout after post-route repair

**Status:** open.

**Seen on:** picorv32 with SiFT's scan-enable buffering (placement shifts slightly).

**What happens:** placement repair inserts a wire repeater (`wire3365`, `buf_8`) driving exactly 10 loads
(sky130 `max_fanout` 10). Global-route antenna repair adds a diode on that net; the diode's pin counts as a load
in signoff STA, so signoff fails with "drv: fanout 1" (`wire3365/X`, limit 10, fanout 11). Three route-repair
rounds leave it. Without SiFT the same repeater exists but gets no diode, so the failure depends on routing.

**Proposal:** after antenna repair, repair fanout on nets that gained diodes (or leave one load of headroom on
the fanout limit in placement repair, as `repair_margins` do for slew and capacitance).

## 7. [#194](https://github.com/shalan/sipath/issues/194) Synthesis cannot map inferred latches

**Status:** fixed by [#211](https://github.com/shalan/sipath/pull/211).

**Seen on:** `examples/rtl/dftbad.v` with an `always @*` latch.

**What happens:** every synthesis variant fails with "cells left unmapped (no Liberty cell: latches or unsupported
logic?): ['$_DLATCH_P_']", though sky130 hd has latches (`dlxtp`, `dlxtn`, `dlxbp`, ...).

**Proposal:** map `$_DLATCH_*` to the Liberty's latches (Yosys `dfflibmap` maps latches since 0.40, or a small
techmap to the PDK's cells), or say in the error that latches are not supported by design.

## 8. [#195](https://github.com/shalan/sipath/issues/195) A standard cell instantiated in RTL breaks synthesis's equivalence clock check

**Status:** fixed by [#211](https://github.com/shalan/sipath/pull/211).

**Seen on:** `examples/rtl/dftbad.v` with `sky130_fd_sc_hd__dlxtp_1` instantiated (the workaround for #194).

**What happens:** synthesis itself succeeds, but the clock check fails: "Module `\sky130_fd_sc_hd__dlxtp_1'
referenced in module `\dftbad' ... is not part of the design", so the step fails unless `equiv: off`.

**Proposal:** read the standard-cell Liberty (`read_liberty -lib`) in the equivalence scripts, as synthesis does, so
instantiated cells are known.

## 9. [#219](https://github.com/shalan/sipath/issues/219) A plugin cannot add a section to the run report or a line to the verdict

**Seen on:** SiFT's report (F6).

**What happens:** `report.markdown` and `verdict.verify` know only sipath's own steps and signoff checks. A plugin
check's result appears as one row of the signoff table, and anything else a plugin establishes (coverage, pattern
replay, test time) has no place in `report.md` or in the verdict. SiFT writes `sift_report.md` from `sift_replay`
and lists it under the attempt's reports, so the run report links it under Files only.

**Proposal:** `registry.report_section(name, fn)` with `fn(run_report) -> markdown` called after the Steps table,
and a way for a step to add a check to the verdict (for example `ctx.outputs["checks"] = {name: {status,
required, detail}}` read by `verify` along the chain), so a plugin's failed check fails the run's verification.

## 10. [#220](https://github.com/shalan/sipath/issues/220) A re-run step with byte-identical outputs still makes every later step run again

**Seen on:** picorv32 after a change to SiFT's report code: `sift_prep` ran again (its fingerprint changed), wrote
exactly the same files, and placement, CTS, routing and signoff all ran again (about 25 minutes).

**What happens:** `_recorded` makes a step stale when its parent's id changed. sipath already records
`artifact_digests` per attempt but does not use them for reuse.

**Proposal:** when a step's new attempt has the same artifact digests as the recorded one it replaced, keep the
recorded children (their parent is equivalent), and note it in the run's stale list as "reused: parent re-ran
with identical outputs".

## 11. [#221](https://github.com/shalan/sipath/issues/221) `from . import x` makes a step depend on its whole package

**Seen on:** SiFT, whose `__init__.py` imports every module to register the steps.

**What happens:** `fingerprint._imports` records `from . import drc` as both `pkg.drc` and `pkg`, and
`local_module_files` then follows the package's `__init__.py` and everything it imports. Every SiFT step's
fingerprint covered all of SiFT. Modules that are imported lazily (inside a function) are missed instead when the
fingerprint is computed before they are imported, so a change to them does not re-run the step.

**Proposal:** for `from . import x`, record `pkg.x` and follow `pkg/__init__.py` as a file without its imports;
and read lazy imports from the AST whether or not the module is loaded yet. SiFT works around both: its
`__init__.py` loads the step modules by name, and it has no lazy imports of its own modules.

## 12. [#222](https://github.com/shalan/sipath/issues/222) A clock tree cannot start behind a clock mux unless the design names the net

**Seen on:** SiFT with `access: both`, where each core clock goes through a mux (the functional clock or the
TAP's gated TCK) before its flip-flops.

**What happens:** `cts` builds trees on `design.clock_nets`, else on the nets of the clock ports. From the port,
TritonCTS finds one sink (the mux), prints "Net clk has 1 sinks. Skipping" and builds nothing, and the mux then
drives every flip-flop: signoff fails max fanout (gcd8: 29 on a `mux2_1`). A plugin that adds the mux cannot
change where the tree starts, so SiFT asks the user to set `clock_nets: [sift_c_clk]`.

**Proposal:** let a step record clock-tree roots for later steps (a checkpoint field, say `cts_roots`, that
`clock_nets()` reads before the clock ports), or follow a clock port through a single combinational cell whose
output carries the clock to the sinks.

