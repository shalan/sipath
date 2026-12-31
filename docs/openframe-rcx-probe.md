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

The original reimported wrapper minus joined residuals were +3.7423 ps
for GPIO 8 setup and −7.4396 ps for GPIO 12 hold. Against the implicit
control these become −0.0133 ps and +0.1569 ps. This localizes the main
discrepancy to a rule representation effect in the DEF to SPEF flow.
The experiment cannot establish which capacitance is physically correct
or which internal OpenROAD routine causes the discrepancy. Do not
change design widths or subtract these differences for signoff.

### Replaying the small case

Each `reduced/{implicit,explicit}/rcx/` directory contains a two-net
`joined.def` and a `probe.tcl` with the original technology LEF and rule
deck paths. Run `openroad -no_init -no_splash -exit probe.tcl` inside
each directory with those paths mounted. Compare the `BOX` lines and
the mutual term between W and Y in `joined.spef`. This part needs no
standard cell LEF, pad files, wrapper database or timing engine.
The numerical difference is an observation on the pinned build.
A future build can legitimately produce zero difference.
