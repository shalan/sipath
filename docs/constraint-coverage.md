# Constraint coverage

An SDC can lose part of its meaning without an error. OpenSTA drops a path
exception whose registers are gone and prints a warning. A wildcard that
matched eight registers and now matches seven prints nothing. A register
without a clock is not timed at all.

SiPath records what the SDC constrains at every stage that has timing, and
compares each stage with the synthesized netlist
([#738](https://github.com/shalan/sipath/issues/738)). Without a policy it
only records and warns. Existing designs run as before.

## What is recorded

| Stage | Timing |
|---|---|
| `before mapping`, when synthesis evaluates the SDC [before ABC runs](synthesis.md#clocks-and-io-conditions) or a policy requires something | estimate |
| `synth`, `cts`, and `route` without detailed routing | estimate |
| `route`, `repair`, `extract`, `signoff` | extracted |

Every record holds the kind of timing (`estimate` or `extracted`), the
parasitics behind it and the worst setup and hold slack, so an estimate cannot
be read as extracted timing. It also holds:

- **Clocks:** period, waveform, master and the number of registers each one
  reaches, and the registers without a clock.
- **Ports:** the delays of every input and output, and the ports without one.
  A port with a false path or `set_max_delay` of its own (`-from` the input or
  `-to` the output, nothing else) or a constant is listed as excepted. Analog
  ports and ports that only join pads are listed apart.
- **Endpoints:** their number, and the register and macro pins without a
  constrained path.
- **SDC commands:** each one as written, with its line, the objects it matched
  and those it did not find. A command in a loop is recorded each time it runs.

The attempt's `constraint_coverage` output gives the counts and two files:
`<stage>_coverage.rpt` to read and `<stage>_coverage.json` (`schema: 1`) with
all names. For signoff they are in `sta/`. `signoff.json` does not change.

## The categories

| Category | Finds |
|---|---|
| `clocks` | Generated clocks without a master, registers without a clock |
| `inputs`, `outputs` | Ports without an input or output delay |
| `io_delays` | A minimum above the maximum, only one of the two, no clock, or a delay as long as the clock period |
| `endpoints` | Register and macro pins no constrained path ends at |
| `unmatched` | Commands with objects that do not exist |
| `changes` | Differences from the synthesized netlist: a clock gone or changed, a port's delay gone or changed, a register that lost its clock, a pin no longer constrained, a command that matches other objects |

SiPath warns about new findings in `clocks`, `io_delays`, `unmatched` and
`changes`. The other categories are in the report only: many designs leave
ports open on purpose.

## A policy

```yaml
constraint_coverage:
  require: [clocks, endpoints, unmatched, changes]
  exclude:
    clocks: ["u_sync/*"]
    unmatched: ["u_debug/*"]
```

- `require` lists the categories that must be empty. A stage that finds
  something in one of them fails and names the first three objects. With a
  policy, synthesis checks the SDC on a quickly mapped netlist first, so a gap
  fails before the ABC recipes run. A stage without a record fails too.
- `exclude` names intended gaps, by category. `*` and `?` are wildcards.
  Brackets are part of the name, so `data[3]` is one bit. What it excludes
  stays in the record, and a pattern that matches nothing at the first stage
  is reported.

At signoff the policy applies to `signoff_sdc` when the design has one. With
`fail_on_violation: false` the signoff step records failures and goes on.

## Names between stages

Registers, macros and ports keep their names from synthesis to signoff, so
records compare by name. SiPath names a register bit `count[3]_reg`. An SDC
from another flow may say `count_reg[3]`, which then shows under `unmatched`.

A plugin step that renames instances says so in its outputs, as a mapping or
the path of a JSON file with one:

```python
ctx.outputs["name_map"] = {"count[3]_reg": "count_bank/bit3"}
```

The maps of several steps are combined. The map only relates the names: an
exception that no longer matches the renamed register is still a change.

## Limits

- The number of endpoints may differ between stages: repair and clock gating
  add cells. It is recorded and is not a finding.
- When signoff reads another SDC file, clocks, port delays, registers and
  endpoints are compared, and its commands are not.
- Only the first 1,000 objects of a command are recorded by name. Beyond that
  a change is found by their number.
- A design that starts from a netlist, or with `timing: false` at synthesis,
  has no record of the synthesized netlist. Its first stage with timing, CTS,
  is then the reference.
