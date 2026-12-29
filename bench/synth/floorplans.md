# How sensitive is setup slack to the floorplan?

The [140 placements](../results/synthesis-floorplans-3.1.json) reuse the
[28 mapped netlists](../results/synthesis-3.1.json). Only AES changes
recipe order. In a 452 µm square core, `classic-best` leads SiPath by
0.044 ns at density 0.70. At 0.80 SiPath leads by 0.133 ns. Neither meets
the target. The three other AES reversals below involve three recipes
with equal timing at all five points.

## Controlled comparisons

The square core side and placement density are shared by all recipes of
a design. The reference uses the [original settings](README.md#compare-synthesis-recipes-with-a-common-timing-check).

- Compare **Reference, +5 pp and +10 pp** to vary target density alone.
  The second and third settings add five and ten percentage points.
- Compare **Smaller, +10 pp and Larger** to vary core side alone. They
  use 95%, 100% and 105% of the original side at the higher density.

The higher density keeps the smaller core feasible for every netlist.
In preliminary trials OpenROAD increased some targets automatically.
The driver now requires the reported target to match the requested value.
The reference placement must also reproduce the source row exactly.

## Worst setup slack in ns

Higher is better. The minimum and maximum span the five measured
placements. A pair changes order only if each recipe leads at least once
on the same set of floorplans. Comparisons use the values saved in JSON.

| Design | Recipe | Reference | +5 pp | +10 pp | Smaller | Larger | Min | Max |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| gcd8 | classic-baseline | +3.037 | +3.051 | +3.064 | +3.066 | +3.067 | +3.037 | +3.067 |
| gcd8 | classic-current | +4.935 | +4.937 | +4.935 | +4.925 | +4.911 | +4.911 | +4.937 |
| gcd8 | classic-slow | +5.106 | +5.112 | +5.117 | +5.123 | +5.119 | +5.106 | +5.123 |
| gcd8 | classic-best | +5.425 | +5.428 | +5.442 | +5.479 | +5.418 | +5.418 | +5.479 |
| gcd8 | classic-no-tree | +4.935 | +4.937 | +4.935 | +4.925 | +4.911 | +4.911 | +4.937 |
| gcd8 | classic-no-booth | +4.935 | +4.937 | +4.935 | +4.925 | +4.911 | +4.911 | +4.937 |
| gcd8 | sipath | +4.225 | +4.209 | +4.280 | +4.298 | +4.312 | +4.209 | +4.312 |
| aes | classic-baseline | -8.960 | -8.830 | -8.795 | -8.846 | -8.806 | -8.960 | -8.795 |
| aes | classic-current | -5.160 | -5.181 | -5.273 | -5.198 | -5.336 | -5.336 | -5.160 |
| aes | classic-slow | -5.253 | -5.216 | -5.151 | -5.026 | -5.356 | -5.356 | -5.026 |
| aes | classic-best | -2.928 | -2.796 | -2.785 | -2.711 | -2.907 | -2.928 | -2.711 |
| aes | classic-no-tree | -5.160 | -5.181 | -5.273 | -5.198 | -5.336 | -5.336 | -5.160 |
| aes | classic-no-booth | -5.160 | -5.181 | -5.273 | -5.198 | -5.336 | -5.336 | -5.160 |
| aes | sipath | -2.972 | -2.920 | -2.652 | -2.688 | -2.777 | -2.972 | -2.652 |
| zx16_core_ahb | classic-baseline | -10.312 | -10.226 | -10.052 | -10.108 | -10.105 | -10.312 | -10.052 |
| zx16_core_ahb | classic-current | -2.837 | -2.848 | -2.784 | -2.707 | -2.789 | -2.848 | -2.707 |
| zx16_core_ahb | classic-slow | -2.723 | -2.710 | -2.665 | -2.632 | -2.728 | -2.728 | -2.632 |
| zx16_core_ahb | classic-best | -1.361 | -1.253 | -1.221 | -1.155 | -1.197 | -1.361 | -1.155 |
| zx16_core_ahb | classic-no-tree | -2.837 | -2.848 | -2.784 | -2.707 | -2.789 | -2.848 | -2.707 |
| zx16_core_ahb | classic-no-booth | -2.837 | -2.848 | -2.784 | -2.707 | -2.789 | -2.848 | -2.707 |
| zx16_core_ahb | sipath | -0.369 | -0.399 | -0.286 | -0.288 | -0.210 | -0.399 | -0.210 |
| mul32_mac | classic-baseline | -19.840 | -19.725 | -19.693 | -19.498 | -19.538 | -19.840 | -19.498 |
| mul32_mac | classic-current | -15.307 | -15.143 | -14.993 | -15.658 | -15.543 | -15.658 | -14.993 |
| mul32_mac | classic-slow | -13.973 | -13.958 | -13.906 | -13.744 | -14.159 | -14.159 | -13.744 |
| mul32_mac | classic-best | -9.768 | -9.755 | -9.623 | -9.298 | -9.231 | -9.768 | -9.231 |
| mul32_mac | classic-no-tree | -15.307 | -15.143 | -14.993 | -15.658 | -15.543 | -15.658 | -14.993 |
| mul32_mac | classic-no-booth | -11.372 | -11.087 | -10.868 | -10.919 | -11.614 | -11.614 | -10.868 |
| mul32_mac | sipath | -2.239 | -2.296 | -2.191 | -1.966 | -1.881 | -2.296 | -1.881 |

Pairs that exchange the lead in setup slack

- aes — classic-current and classic-slow
- aes — classic-slow and classic-no-tree
- aes — classic-slow and classic-no-booth
- aes — classic-best and sipath

## Reproduce

Start with the [two-stage matrix](README.md#reproduce) and retain its run
directory. Replay validates the original netlists, design inputs, judge
digest, tool pins and locked PDK. Each job runs OpenROAD with two threads.

```bash
python bench/synthesis_matrix.py runs/matrix
python bench/synthesis_floorplans.py runs/matrix runs/floorplans --jobs 4
python -m unittest discover -s bench -p 'test_synthesis*.py'
```

A smaller matrix such as `--designs gcd8 --recipes classic-current sipath`
also works. Supply those options to the first command. Use new output
directories for both commands.

Inspect `floorplans.json` for each setup slack, TNS, cell count, cell area
and observed density target. The floorplan definitions give the requested
core dimensions before site snapping. Each case retains its script and
log. Failed placements return a nonzero status. Their rows keep successful
measurements in JSON and are excluded from ranges and pair comparisons
in `floorplans.md`.

This sweep measures one global placement per point with estimated wire RC
at SS 100 °C 1.60 V. It does not measure run-to-run variation, repair,
clock trees, routed parasitics or signoff.
