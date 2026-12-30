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
   instances: [u_aon], region: [6, 50, 60, 104]}
```

```bash
python3 -m sipath run sipath/examples/two_rail.yaml runs/two_rail
```

| Field | Meaning |
|---|---|
| `name` | An identifier. `core` is reserved by OpenROAD when the domain has a region |
| `supply`, `ground` | The nets, before `supply_names` renames them. A supply belongs to one domain. Domains may share a ground |
| `voltage` | In volts, down to a millivolt |
| `always_on` | The domain stays powered when others are off. Recorded for the crossing checks. It changes nothing in the layout |
| `instances` | Hierarchical paths of blocks (`u_aon`, `u_sys.u_wake`, `g[1].u`), each with everything below it |
| `region` | The box in µm for the rows and rails of those cells |
| `macros`, `pads` | Instance names. `*` and `?` are wildcards |
| `pins` | Further supply pins of the domain's standard cells: pin pattern to net, as for a cell with a second supply |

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

## What is refused

All problems in the design file are listed together, before anything runs:

- a net in `supplies`, `pad_supplies` or `pins` that no domain declares;
- a supply in two domains, or a net used as both supply and ground;
- a macro or pad without a domain, or in two;
- a macro or pad with no pin on the supply and ground of its own domain;
- a macro on a supply nothing builds: no grid, and not in `analog_supplies`;
- a pattern that matches nothing, or a domain with nothing on its supply;
- standard cells at another voltage than the PDK's library;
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
cell found inside joins the domain if it drives one of its cells, else it is
moved out. A cell that the netlist gives to another domain is always moved.

**Extraction** fails if a rail does not reach all its cells.

**Signoff** reads the powered netlist back and compares every supply pin with
the declaration. The result is the required check `power_domains` in the
verdict. LVS then confirms that the layout matches that netlist.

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
another one. `signoff.json` keeps its keys.

## Limits

- Nothing checks the signals between domains yet: levels, isolation, or an
  unpowered driver ([#740](https://github.com/shalan/sipath/issues/740)).
  `two_rail.yaml` has such crossings and no isolation cells, so it shows the
  supplies, not a design to power down.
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
