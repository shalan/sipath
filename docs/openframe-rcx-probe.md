## Investigating the GPIO 8 and GPIO 12 outliers

Run a controlled comparison on a sealed GCD8 assembly. Use the same PDK,
SiPath tools and OpenSTA as in [the hierarchical experiment](hierarchical-timing.md).
Allow space for an isolated reference and two new routed DEF copies.

```sh
python3 -m bench.openframe_rcx_probe runs/sealed/integrate/0/chip_assembly.json runs/probe
```

Start with `probe.json`. A complete run writes the report and exits 3 because
full-chip timing remains inconclusive. A timing violation exits 1. A missing
report means the comparison did not finish. The command never edits the
source DEF, changes the normal extraction or selects a preferred SPEF.

### The controlled change

The original joined experiment uses 330 nm wide Metal3 on the
GPIO 8 extension. For this sensitivity test **both** copies use 300 nm,
the SKY130 default. Both declare the same rule. The only DEF difference
is whether the extension names it with `TAPERRULE M3DEFAULT`. The original
330 nm route stays in `reference/`.

OpenDB dumps the decoded metal and via boxes before each extraction.
The probe compares the sorted lists for GPIO 8, net7 and GPIO 12 and
rejects any mismatch. It traces the resistance nodes in both SPEF net
sections, reconciles both copies of each mutual term and counts it once.
OpenSTA then times both joined controls with the same budget and libraries.
The slack table in the report is explicit minus implicit, in ps.

The reduced circuit has a third run, `closer`. It uses no rule and moves
net7 80 nm nearer to GPIO 8. This tests the cause given below.

### Results on the sealed example

On OpenROAD `26Q4-2853-g93e80ffb10`, SKY130A nominal RC, TT, the two GCD8
runs agreed on all 43 watched boxes. The reduced example agreed on all five.

| Circuit | Implicit width | Explicit equal width | Change in mutual C |
| --- | ---: | ---: | ---: |
| GCD8, GPIO 8 to net7 | 14.7228 fF | 17.5970 fF | +2.8742 fF |
| Two nets, four pins, one via | 15.0981 fF | 17.9551 fF | +2.8570 fF |

| External path | Setup change | Hold change |
| --- | ---: | ---: |
| GPIO 8 | −3.7498 ps | +3.2514 ps |
| GPIO 12 | −6.5126 ps | +7.5965 ps |

GPIO 12 is downstream of the other side of this coupling. In the GCD8
wrapper, net7 connects the result bit 2 register to the input of wire7.
See the `PATH_12_min` sections in `gcd8/*/joined_nom/sta.log`.
The named rule changes the extracted loading seen by that path even
though the output route stays fixed.

### The cause, and which value is right

With the rule in use, OpenRCX gives the Metal2 wire of GPIO 8 the width of
Metal3, the layer on the other side of its via. The wire is 140 nm wide.
Extracted as 300 nm wide, its edge is 80 nm nearer to net7. The `closer`
run gives the explicit value without any rule: 17.9551 fF,
`explicit_minus_closer_ff` 0.

**The implicit value is the one the rule deck gives for the drawn wires.**
The deck has 0.07322 fF/µm for two Metal2 wires at this spacing. The two
wires run side by side for 206.21 µm, which gives 15.0981 fF. The same two
wires without the via and the Metal3 extension give the same value.

The same substitution explains every other layer pair tried. Two parallel
wires of 200 µm, one of them with a rule and a via:

| Wire | Layer across the via | Without the rule | With the rule |
| --- | --- | ---: | ---: |
| Metal2 | Metal3 | 14.6434 fF | 17.4143 fF (+18.9%) |
| Metal3 | Metal2 | 17.9037 fF | 16.2451 fF (−9.3%) |
| Metal4 | Metal5 | 8.2579 fF | 11.9907 fF (+45.2%) |
| Metal5 | Metal4 | 11.3217 fF | 8.4904 fF (−25.0%) |

Layers of equal default width show no change (Metal1 with Metal2, Metal3
with Metal4). A wire on one layer only is not affected. When the whole net
has the rule, the wrong width is the one the rule gives the other layer.

Clock nets have a rule in normal SiPath runs (`CTS_NDR_0`). With the rule
removed and the same wires, their total capacitance changes by at most 1.3%
on the routed GCD8 and MCU8. A long ruled wire next to a Metal4 to Metal5
via would see more.

**The fault is known and fixed in OpenROAD.** Before it extracts, OpenRCX
rewrites each net as paths that start at the driver and run through the
vias. In `26Q4-2853`, `dbWireShapeItr`, which OpenRCX reads the wires with,
keeps the width of a ruled path's first layer after a via. The box check of
this probe reads the wires with `dbWirePathItr`, which is right, so its
boxes agree. [OpenROAD#12941](https://github.com/The-OpenROAD-Project/OpenROAD/pull/12941),
merged on 2026-12-29, corrects it. With a build that has the fix, expect the
explicit and implicit values to agree. This has not been run here.

### Effect on the hierarchical comparison

The original reimported wrapper minus joined residuals were +3.7423 ps
for GPIO 8 setup and −7.4396 ps for GPIO 12 hold. Against the implicit
control these become −0.0133 ps and +0.1569 ps. This localizes the main
discrepancy to the joined DEF, whose extension uses a rule. The
hierarchical method is not affected at these two ports. The experiment does
not measure the accuracy of the deck. Do not change design widths or
subtract these differences for signoff.

### Replaying the small case

Each `reduced/{implicit,explicit,closer}/rcx/` directory contains a two-net
`joined.def` and a `probe.tcl` with the original technology LEF and rule
deck paths. Run `openroad -no_init -no_splash -exit probe.tcl` inside
each directory with those paths mounted. Compare the `BOX` lines and
the mutual term between W and Y in `joined.spef`. This part needs no
standard cell LEF, pad files, wrapper database or timing engine.
The numerical difference is an observation on the pinned build.
A future build can legitimately produce zero difference.
