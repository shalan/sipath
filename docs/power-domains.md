# Power domains

Part of the [SiPath documentation](README.md).

By default a design has one power domain: every standard cell is on `VDD` and
`VSS`. `power_domains` declares more, and says which domain owns each block,
hard macro and pad
([#739](https://github.com/shalan/sipath/issues/739)). Synthesis, layout and
signoff all read the same declaration. A design without it runs as before.

## A two-rail macro

[`two_rail.yaml`](../sipath/examples/two_rail.yaml) keeps a timer on its own
supply, so that it can stay powered while the core is off:

```yaml
power_domains:
- {name: main, supply: VDD, ground: VSS, voltage: 1.8}
- {name: aon, supply: VDD_AON, ground: VSS, voltage: 1.8, always_on: true,
   instances: [u_aon], region: [6, 50, 60, 104],
   signals: [clk, rst_n, load, "period[*]", "now[*]"]}
```

```bash
python3 -m sipath run sipath/examples/two_rail.yaml runs/two_rail
```

| Field | Meaning |
|---|---|
| `name` | An identifier. `core` is reserved by OpenROAD when the domain has a region |
| `supply`, `ground` | The nets, before `supply_names` renames them. A supply belongs to one domain. Domains may share a ground |
| `voltage` | In volts, down to a millivolt |
| `always_on` | The domain stays powered when others are off. Signals into it then [need isolation](#signals-between-domains) |
| `instances` | Hierarchical paths of blocks (`u_aon`, `u_sys.u_wake`, `g[1].u`), each with everything below it |
| `region` | The box in µm for the rows and rails of those cells |
| `macros`, `pads` | Instance names. `*` and `?` are wildcards |
| `pins` | Further supply pins of the domain's standard cells: pin pattern to net, as for a cell with a second supply |
| `signals` | Ports, and macro or pad pins (`u_adc/D[*]`), at this domain's level. `*` and `?` are wildcards. A port no domain names is at the core's level |

One domain must be on `VDD` and `VSS`. It owns the cells no path names and
uses the die's own rows. Where paths are nested, the longest one decides.

For a chip with separate I/O and analog supplies, no region is needed. The
domains then state which macros and pads belong to which supply:

```yaml
power_domains:
- {name: core, supply: VDD, ground: VSS, voltage: 1.8, macros: [u_ram]}
- {name: io, supply: VDDIO, ground: VSSIO, voltage: 3.3, pads: ["pad_*"]}
- {name: analog, supply: VDDA, ground: VSSA, voltage: 3.3, macros: [u_adc, u_dac]}
analog_supplies: [VDDA, VSSA]
```

Each macro's `supplies` and the design's `pad_supplies` still map pins to
nets. The domains say which nets exist and who owns what.

## Signals between domains

SiPath checks every driver and receiver on two different supplies
([#740](https://github.com/shalan/sipath/issues/740)): after synthesis, at
floorplan, and at signoff on the powered netlist. The first two use the
supplies of the design file and stop the run before any layout.

| The signal goes | It needs |
|---|---|
| to a domain at another voltage | a level shifter for that direction and both voltages, or a receiver whose library declares input levels (`input_voltage`) that take the driver's voltage |
| from a domain that can be off to one that stays on | an isolation cell, or a level shifter with an enable pin, on the receiver's supply |

A domain can be off if it is not `always_on` and another one is. If no domain
is `always_on`, they are taken to switch together and need no isolation.

What a cell can do comes from the Liberty files: the supply of each pin,
`is_level_shifter` with its direction and voltage ranges, and
`is_isolation_cell`. SiPath does not insert these cells. Instantiate them in
the RTL, in the block whose supply they use. On Sky130 HD they are among the
cells the PDK excludes, so also name them in `allow_excluded`:

```verilog
sky130_fd_sc_hd__lpflow_inputiso0p_1 u_iso (.A(kick), .SLEEP(sleep), .X(go));
```

| Finding | Meaning |
|---|---|
| `missing_level_shifter`, `missing_isolation` | Nothing qualifies the crossing. The message names cells of the library that could |
| `reversed_level_shifter` | It shifts up where the signal goes down, or the reverse |
| `level_shifter_out_of_range` | A supply is outside the range its library states |
| `unpowered_crossing_cell` | One of its supply pins is open, or not on a declared supply or ground |
| `wrong_supply_on_crossing_cell` | The cell is there, but one side is on the wrong supply |
| `domain_short` | Two supplies are one net, outputs on two supplies drive one net, or an output drives a supply |
| `signal_supply_conflict`, `unused_signals` | `signals` contradicts the library or names a pin in two domains, or an entry matches nothing |
| `unknown_supply`, `unknown_cell`, `unknown_limits` | No library states the pin's supply, the cell or its range |

Unknown is not qualified: it stops the run like a violation, and the verdict
is `inconclusive` rather than `failed`. A macro or pad with several supplies
often has pins whose Liberty or LEF does not say which one they use. Put these
in `signals`.

A crossing that is safe without such a cell can be approved, with the reason:

```yaml
direct_crossings:
- {from: main, to: aon, without: [isolation], nets: [test_mode],
   reason: tied low on the board whenever VDD is off}
```

Without `nets`, the entry covers every signal from one domain to the other.
It still applies when the layout adds buffers to the net. The record counts
how many crossings used each entry.

**Buffers the tools add** must not undo this. A clock or repair buffer that
feeds an always-on block would stop with the core if it stood on the core's
supply. After placement, clock tree, routing repair and ECOs, SiPath moves
such a buffer into the block's region. One between a block that can be off and
its isolation cell goes into that block.

## What is refused

All problems in the design file are listed together, before anything runs:

- a net in `supplies`, `pad_supplies` or `pins` that no domain declares;
- a supply in two domains, or a net used as both supply and ground;
- a macro or pad without a domain, or in two;
- a macro or pad with no pin on the supply and ground of its own domain;
- a macro on a supply nothing builds: no grid, and not in `analog_supplies`;
- a pattern that matches nothing, or a domain with nothing on its supply;
- standard cells at another voltage than the PDK's library, the core domain's
  included;
- regions that overlap each other or a fence, or leave the die.

Later stages stop on what only the netlist or the layout can show:

- a path that names no block, or a block without cells;
- a supply pin that no pattern, or more than one net, matches;
- a power pin on a ground net, or the reverse;
- a macro in a region.

## What each stage does

**Synthesis** optimizes and maps each named block on its own, so no gate is
shared across a boundary, and flattens it afterwards. Its cells keep the
block's name (`u_aon.count[0]_reg`), which is how later stages find them.
The equivalence check covers the result.

**Floorplan and power grid.** OpenROAD gives each region its own rows and
keeps six row heights free around it. SiPath puts straps of the domain's
supply and ground in the region, places the ground straps in line with the
core's and joins them across the free rows.

**Supply connections.** SiPath connects every supply pin by its owner instead
of OpenROAD's global pattern. A cell that a tool adds, such as a buffer, tap
or filler, takes the supply of the region it is in.

**Placement, clock tree, repair and ECOs** keep the region exclusive. An added
cell found inside joins the domain if it drives one of its cells and the
[crossings](#signals-between-domains) stay legal, else it is moved out. A cell
that the netlist gives to another domain is always moved.

**Extraction** fails if a rail does not reach all its cells.

**Signoff** reads the powered netlist back and compares every supply pin with
the declaration. The result is the required check `power_domains` in the
verdict. The signals between domains are the required check `crossings`. LVS
then confirms that the layout matches that netlist.

## The record

`synth_power.json`, `floorplan_power.json` and `signoff_power.json` hold the
resolved intent with real net names:

```json
{"stage": "signoff", "schema": 1, "core": "main",
 "domains": {"aon": {"supply": "VDD_AON", "ground": "VSS", "millivolts": 1800, "always_on": true,
                     "instances": ["u_aon"], "macros": [], "pads": [], "region": [6, 50, 60, 104]}},
 "cell_pins": {"aon": [["^VPWR$", "VDD_AON"], ["^VGND$", "VSS"]]},
 "digest": "…", "cells": {"main": 116, "aon": 55}, "added": {"main": 698, "aon": 298},
 "checked_pins": 4410, "findings": []}
```

The `digest` identifies the intent. Signoff fails if the layout was built with
another one. `signals` and `direct_crossings` are not part of it, as they
change no layout. `signoff.json` keeps its keys.

`synth_crossings.json`, `floorplan_crossings.json` and
`signoff_crossings.json` hold the signals between domains:

```json
{"stage": "signoff", "schema": 1, "intent": "…", "status": "passed",
 "interfaces": [{"from": "aon", "to": "main", "kind": "same_voltage", "status": "qualified", "count": 21}],
 "crossings": [{"net": "u_aon.wake", "kind": "same_voltage", "status": "qualified",
                "driver": {"pin": "u_aon.wake_reg/Q", "master": "sky130_fd_sc_hd__dfrtp_1", "domain": "aon",
                           "supply": "VDD_AON", "millivolts": 1800},
                "receiver": {"pin": "_148_/A", "master": "sky130_fd_sc_hd__clkinv_1", "domain": "main",
                             "supply": "VDD", "millivolts": 1800}, "by": {"level": "same voltage"}}],
 "crossing_cells": [], "direct_crossings": [], "problems": {}, "findings": []}
```

A finding has the same `driver` and `receiver`, a `problem`, a `detail` for
people, and the crossing cell if there is one. The lists hold the first 500
entries. `crossing_count`, `finding_count` and `interfaces` are complete.

## Limits

- The crossing check is static. It does not check which signal enables an
  isolation cell, its polarity, or the order in which supplies switch. Test
  these in simulation.
- It compares the declared voltages with the library's limits, not their
  tolerance. It ignores grounds that differ between domains, and counts
  `analog_nets` without judging them.
- Some libraries describe their level shifters only in files for two supplies,
  such as Sky130 HVL's `_lv1v80` ones. Add the file to `extra_libs`, or the
  pins are `unknown_supply`.
- Standard cells run at the PDK library's voltage in every domain. The
  [voltage island](voltage-island.md) is a separate reference for two voltages.
- A region needs an embedded macro (`is_core: false`) with a `die` box. Its
  cells share the core's ground net.
- On at least one side of a region, leave room for core rows beside the six
  free row heights, about 46 µm on Sky130 HD. The floorplan
  [says so](workarounds.md#known-tool-behavior) when it is missing. Regions
  must also not be in line along the straps.
- A region must be wide enough for one ground and one supply strap. Give
  `pdn.straps` a smaller pitch if it is not.
- There are no power switches, and no import of UPF or of another flow's
  supplies ([#696](https://github.com/shalan/sipath/issues/696)).
