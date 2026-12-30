# Timing, area and electrical violations after repair

The [28 paired cases](../results/synthesis-repair-3.1.json) start with
the [same mapped and globally placed netlists](README.md#compare-synthesis-recipes-with-a-common-timing-check).
Every original result, netlist hash and input hash matched the earlier run.

Worst setup slack improves in 22 of 28 cases. Every case uses more cell
area. Only the seven GCD8 runs meet the target at this corner.

Nine cases still have electrical violations. All seven AES recipes have
slew violations. For SiPath and `classic-best`, the counts reproduce the
separate AES check from [the original review](https://github.com/shalan/sipath/pull/713#pullrequestreview-6549294010).
The `classic-baseline` CPU and MAC also have slew and capacitance violations.
Fixing them could change the slack and area of these nine cases.

For SiPath the ZX16 CPU improves from −0.369 to −0.008 ns and the MAC
from −2.239 to −0.311 ns. Both still miss setup. On AES the slack improves
from −2.972 to −1.261 ns as cell area rises from 81,108 to 93,198 µm².
GCD8 already meets timing. Some recipes lose a little slack on that design.

The table is for one floorplan per design. Repeating the repair of two
recipes on four more (density raised by 5 and 10 points, and the core side
5% smaller and larger at the higher density) gave these ranges of worst
setup slack in ns. They were measured separately and are not in the JSON.

| Design | classic-best | sipath |
|---|---:|---:|
| gcd8 | +5.412 to +5.459 | +4.315 to +4.562 |
| aes | -1.465 to -1.293 | -1.530 to -1.261 |
| zx16_core_ahb | -0.539 to -0.408 | -0.055 to +0.033 |
| mul32_mac | -8.502 to -8.077 | -0.781 to -0.197 |

SiPath keeps its lead on the CPU and the MAC, and its CPU meets the target
on one of the five. On AES each recipe leads on some floorplans, SiPath on
two and `classic-best` on three. SiPath has less TNS and about 30% less
cell area on all five.

## Results

Each pair reads **globally placed → repaired and legalized** at SS 100 °C
1.60 V. Setup is worst setup slack. TNS is total negative slack. A negative
result is a measured timing miss. The final column counts maximum slew,
capacitance and fanout violations after legalization, in that order.

| Design | Recipe | Setup (ns) | TNS (ns) | Cells | Cell area (µm²) | Final slew/cap/fanout |
|---|---|---:|---:|---:|---:|---:|
| gcd8 | classic-baseline | +3.037 → +3.037 | 0.00 → 0.00 | 126 → 133 | 1,740 → 1,769 | 0/0/0 |
| gcd8 | classic-current | +4.935 → +4.906 | 0.00 → 0.00 | 184 → 188 | 2,178 → 2,193 | 0/0/0 |
| gcd8 | classic-slow | +5.106 → +5.080 | 0.00 → 0.00 | 184 → 188 | 2,265 → 2,280 | 0/0/0 |
| gcd8 | classic-best | +5.425 → +5.412 | 0.00 → 0.00 | 194 → 197 | 2,103 → 2,117 | 0/0/0 |
| gcd8 | classic-no-tree | +4.935 → +4.906 | 0.00 → 0.00 | 184 → 188 | 2,178 → 2,193 | 0/0/0 |
| gcd8 | classic-no-booth | +4.935 → +4.906 | 0.00 → 0.00 | 184 → 188 | 2,178 → 2,193 | 0/0/0 |
| gcd8 | sipath | +4.225 → +4.315 | 0.00 → 0.00 | 177 → 192 | 1,435 → 1,493 | 0/0/0 |
| aes | classic-baseline | -8.960 → -3.621 | -1278.95 → -557.65 | 8,614 → 10,170 | 90,145 → 105,260 | 207/0/0 |
| aes | classic-current | -5.160 → -3.424 | -1362.81 → -862.58 | 13,164 → 13,549 | 122,240 → 132,010 | 152/0/2 |
| aes | classic-slow | -5.253 → -3.354 | -1448.88 → -786.03 | 13,163 → 13,543 | 122,367 → 132,319 | 179/0/1 |
| aes | classic-best | -2.928 → -1.388 | -830.85 → -301.53 | 14,971 → 15,318 | 123,089 → 132,590 | 11/0/3 |
| aes | classic-no-tree | -5.160 → -3.424 | -1362.81 → -862.58 | 13,164 → 13,549 | 122,240 → 132,010 | 152/0/2 |
| aes | classic-no-booth | -5.160 → -3.424 | -1362.81 → -862.58 | 13,164 → 13,549 | 122,240 → 132,010 | 152/0/2 |
| aes | sipath | -2.972 → -1.261 | -407.90 → -242.14 | 13,454 → 13,872 | 81,108 → 93,198 | 24/0/6 |
| zx16_core_ahb | classic-baseline | -10.312 → -5.789 | -1134.08 → -779.53 | 2,023 → 2,148 | 22,345 → 24,096 | 31/2/0 |
| zx16_core_ahb | classic-current | -2.837 → -2.142 | -398.14 → -278.81 | 2,658 → 2,751 | 27,415 → 30,008 | 0/0/0 |
| zx16_core_ahb | classic-slow | -2.723 → -1.938 | -399.08 → -248.99 | 2,658 → 2,786 | 27,609 → 30,678 | 0/0/0 |
| zx16_core_ahb | classic-best | -1.361 → -0.435 | -138.47 → -41.06 | 3,163 → 3,175 | 27,050 → 27,386 | 0/0/0 |
| zx16_core_ahb | classic-no-tree | -2.837 → -2.142 | -398.14 → -278.81 | 2,658 → 2,751 | 27,415 → 30,008 | 0/0/0 |
| zx16_core_ahb | classic-no-booth | -2.837 → -2.142 | -398.14 → -278.81 | 2,658 → 2,751 | 27,415 → 30,008 | 0/0/0 |
| zx16_core_ahb | sipath | -0.369 → -0.008 | -14.43 → -0.04 | 3,265 → 3,281 | 22,946 → 23,148 | 0/0/0 |
| mul32_mac | classic-baseline | -19.840 → -13.791 | -519.04 → -275.86 | 6,201 → 6,379 | 56,897 → 58,929 | 51/1/0 |
| mul32_mac | classic-current | -15.307 → -12.862 | -284.17 → -193.69 | 7,615 → 7,744 | 74,324 → 76,771 | 0/0/0 |
| mul32_mac | classic-slow | -13.973 → -11.552 | -233.72 → -156.44 | 7,599 → 7,856 | 75,302 → 79,694 | 0/0/0 |
| mul32_mac | classic-best | -9.768 → -8.265 | -115.48 → -85.37 | 6,356 → 6,555 | 55,612 → 57,865 | 0/0/0 |
| mul32_mac | classic-no-tree | -15.307 → -12.862 | -284.17 → -193.69 | 7,615 → 7,744 | 74,324 → 76,771 | 0/0/0 |
| mul32_mac | classic-no-booth | -11.372 → -8.544 | -191.89 → -95.74 | 8,184 → 8,541 | 83,147 → 88,998 | 0/0/0 |
| mul32_mac | sipath | -2.239 → -0.311 | -2.24 → -0.31 | 13,246 → 13,277 | 72,353 → 74,784 | 0/0/0 |

## Method

After recording the global placement observation, OpenROAD applies the
same SKY130A HD resizing exclusions for each producer, including cells
without a LEF master. The report records the profile patterns and exact
exclusions in `repair_dont_use`. Original mapped cells are left in place
unless changed by repair.

1. Run `repair_design` with the netlist's design constraints and library limits.
2. Refresh placement RC and run `repair_timing -setup -repair_tns 100`.
3. Run detailed placement and check legality.
4. Refresh placement RC again before measuring cell count, area, setup and TNS.
5. Query OpenSTA's maximum slew, capacitance and fanout violation counts
   at that same point. The counts include all pins checked by OpenSTA
   under the design SDC and library limits. A pin can violate several rules.

The delta includes legalization. It cannot isolate the effects of each
repair pass. This is a single pre-CTS run per case with ideal clocks.
There is no hold repair, routing, extraction, equivalence check or signoff.

## Reproduce

Use the [matrix environment and inputs](README.md#reproduce) and a new
directory. The normal two-stage command still works without the flag.

```bash
python bench/synthesis_matrix.py runs/repaired --repair
python -m unittest discover -s bench -p test_synthesis_matrix.py
```

The output includes `matrix.json`, the original two-stage table in
`matrix.md`, and the paired table in `repair.md`. Each case has its own
`judge.tcl` and `judge.log`. A failed or incomplete repair leaves prior
measurements in JSON, marks that case failed and returns a nonzero exit
status.

Inspect `repaired.drv_slew`, `repaired.drv_cap` and `repaired.drv_fanout`
in each result. The corresponding `repaired.rpt` lists the violating pins.
Setup repair and legalization can introduce violations after `repair_design`.
A nonzero count is a valid measurement. Missing or malformed counters fail
the case and leave completed measurements available for inspection.
