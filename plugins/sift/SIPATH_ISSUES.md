# sipath issues found while building SiFT

Filed on 2026-12-10 as shalan/sipath#157 to #161.

Ordered by how much they cost a plugin author or a user today.

## 1. [#157](https://github.com/shalan/sipath/issues/157) synth: bounded equivalence fails falsely on RTL that assigns `'bx`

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

**What happens:** a tool step registered by a plugin finishes (`status: ok`)
and is then rejected with "no score": `scores.auto` recognises only sipath's
own tool-step metrics (`synth_area_um2`, `chip_check_pass`,
`precheck_pass`). Every SiFT tool step needs `score: sift_done` in each design
file.

**Proposal:** `registry.step(..., score="name")` declaring the step's default
score (used when the flow item names none); or `auto` falling back to "any
finished attempt" for a step whose metrics it does not know.

## 3. [#159](https://github.com/shalan/sipath/issues/159) Tool steps see only the directories sipath mounts

**What happens:** a tool step that needs a PDK file sipath does not use itself
(here the cell Verilog models, `libs.ref/<lib>/verilog`) gets "No such file or
directory" inside the container. SiFT works around it with
`runner(ctx).mount(dir)`, which is not documented for plugins.

**Proposal:** document `runner.mount()` for plugins (or a `ctx.mount(path)`),
or mount the whole PDK tree read-only for tool steps.

## 4. [#160](https://github.com/shalan/sipath/issues/160) Unit test `TypedConfig.test_resolution_order` fails with a plugin installed

**What happens:** with any plugin installed that registers a signoff check
(SiFT's `sift_chain`), `params.resolve("signoff", {})["checks"]` includes it
and the test's comparison with `params.SIGNOFF_CHECKS` fails. CI does not see
it (no plugins installed); a developer with plugins installed does.

**Proposal:** compare against the built-in checks only, or run the unit tests
with entry-point plugins disabled.

## 5. [#161](https://github.com/shalan/sipath/issues/161) An SDC with an unrecognised command silently disables resume

**What happens:** `set_input_delay … [delete_from_list [all_inputs] [get_ports clk]]`
makes the SDC "unverified"; every resume then re-runs every step, with one
WARNING line per step. On picorv32 that is the whole flow each time.

**Proposal:** recognise `delete_from_list` / `remove_from_collection` (pure
queries), and print the reason once at the start of the run with the line
that caused it.
