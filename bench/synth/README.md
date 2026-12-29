# Synthesis benchmark

Sixteen designs with their SDCs from [shalan/synth_flow](https://github.com/shalan/synth_flow)
(commit 8e6e5b7, Apache-2.0, Mohamed Shalan): twelve in-house designs under
`designs/` (copied with their constraints) and four external IPs fetched at
pinned commits by `fetch_external.sh` into `external/` (not committed).
`manifest.yaml` lists files, tops, clocks and periods; paths are relative to
this directory.

```bash
bench/synth/fetch_external.sh                    # once: zxip, zx16, ms_psram_ahb, uart_apb_master
python3 bench/synth_bench.py                     # every design, default synth parameters
python3 bench/synth_bench.py alu32 --set abc_sweep=delay --tag delayset
python3 bench/synth_bench.py --frontend-sweep --tag fe   # plus Booth / prefix-adder front ends
```

Results go to `runs/bench_synth/<tag>.csv` and `.md`, next to synth_flow's
best pre-repair result per design (`reference_synth_flow.csv`, from its
`baseline-noD` run: same slow-corner Liberty, OpenSTA with wire load, no ABC
delay target, no post-synthesis repairs).

## Compare synthesis recipes with a common timing check

The [28 runs](../results/synthesis-3.1.json) each measure the same netlist
twice. Each pair reads **mapped without wire load → globally placed with
estimated wire parasitics**. Setup is worst setup slack. Negative values
miss the target. TNS is total negative slack. Placement changes wire delay
while cell area stays constant because the experiment stops before repair.

| Design | Recipe | Period (ns) | Setup (ns) | TNS (ns) | Cell area (µm²) |
|---|---|---:|---:|---:|---:|
| gcd8 | classic-baseline | 10 | +3.271 → +3.037 | 0.00 → 0.00 | 1,740 → 1,740 |
| gcd8 | classic-current | 10 | +5.048 → +4.935 | 0.00 → 0.00 | 2,178 → 2,178 |
| gcd8 | classic-slow | 10 | +5.218 → +5.106 | 0.00 → 0.00 | 2,265 → 2,265 |
| gcd8 | classic-best | 10 | +5.614 → +5.425 | 0.00 → 0.00 | 2,103 → 2,103 |
| gcd8 | classic-no-tree | 10 | +5.048 → +4.935 | 0.00 → 0.00 | 2,178 → 2,178 |
| gcd8 | classic-no-booth | 10 | +5.048 → +4.935 | 0.00 → 0.00 | 2,178 → 2,178 |
| gcd8 | sipath | 10 | +5.022 → +4.225 | 0.00 → 0.00 | 1,435 → 1,435 |
| aes | classic-baseline | 3.6 | -7.313 → -8.960 | -972.22 → -1278.95 | 90,145 → 90,145 |
| aes | classic-current | 3.6 | -4.286 → -5.160 | -914.46 → -1362.81 | 122,240 → 122,240 |
| aes | classic-slow | 3.6 | -3.984 → -5.253 | -946.06 → -1448.88 | 122,367 → 122,367 |
| aes | classic-best | 3.6 | -1.642 → -2.928 | -418.58 → -830.85 | 123,089 → 123,089 |
| aes | classic-no-tree | 3.6 | -4.286 → -5.160 | -914.46 → -1362.81 | 122,240 → 122,240 |
| aes | classic-no-booth | 3.6 | -4.286 → -5.160 | -914.46 → -1362.81 | 122,240 → 122,240 |
| aes | sipath | 3.6 | -1.325 → -2.972 | -169.56 → -407.90 | 81,108 → 81,108 |
| zx16_core_ahb | classic-baseline | 10 | -8.620 → -10.312 | -855.64 → -1134.08 | 22,345 → 22,345 |
| zx16_core_ahb | classic-current | 10 | -2.200 → -2.837 | -249.86 → -398.14 | 27,415 → 27,415 |
| zx16_core_ahb | classic-slow | 10 | -1.916 → -2.723 | -254.93 → -399.08 | 27,609 → 27,609 |
| zx16_core_ahb | classic-best | 10 | +0.117 → -1.361 | 0.00 → -138.47 | 27,050 → 27,050 |
| zx16_core_ahb | classic-no-tree | 10 | -2.200 → -2.837 | -249.86 → -398.14 | 27,415 → 27,415 |
| zx16_core_ahb | classic-no-booth | 10 | -2.200 → -2.837 | -249.86 → -398.14 | 27,415 → 27,415 |
| zx16_core_ahb | sipath | 10 | +1.068 → -0.369 | 0.00 → -14.43 | 22,946 → 22,946 |
| mul32_mac | classic-baseline | 18 | -18.224 → -19.840 | -450.07 → -519.04 | 56,897 → 56,897 |
| mul32_mac | classic-current | 18 | -13.378 → -15.307 | -211.54 → -284.17 | 74,324 → 74,324 |
| mul32_mac | classic-slow | 18 | -11.986 → -13.973 | -165.93 → -233.72 | 75,302 → 75,302 |
| mul32_mac | classic-best | 18 | -8.271 → -9.768 | -74.03 → -115.48 | 55,612 → 55,612 |
| mul32_mac | classic-no-tree | 18 | -13.378 → -15.307 | -211.54 → -284.17 | 74,324 → 74,324 |
| mul32_mac | classic-no-booth | 18 | -9.652 → -11.372 | -119.36 → -191.89 | 83,147 → 83,147 |
| mul32_mac | sipath | 18 | +0.733 → -2.239 | 0.00 → -2.24 | 72,353 → 72,353 |

Wire delay changes the conclusion for three runs. SiPath on the ZX16 AHB
CPU and the 32-bit MAC, and `classic-best` on the CPU, meet the target
after mapping and miss it after placement. AES misses 3.6 ns for every
recipe. There SiPath and `classic-best` have the same worst slack after
placement, within the spread below, and SiPath has half the TNS and 34%
less cell area.

The placed slacks depend on the floorplan. With the density changed by
−0.05 to +0.10, the core side by 5%, or the same 50% utilization for every
netlist, the worst slack of `classic-current`, `classic-best` and SiPath
moved by up to 0.6 ns on the MAC, 0.4 ns on the CPU, 0.3 ns on AES and
0.1 ns on GCD8. The order of the three stayed the same on GCD8, the CPU and the MAC.
On AES, SiPath and `classic-best` changed places.

`classic-baseline` replays the earlier GCD8 settings (AREA 0, Booth off,
arithmetic tree off) in the same 3.1.0 driver. `classic-current` uses
DELAY 4 with Booth and the tree enabled. Both map at typical. The
`classic-no-tree` and `classic-no-booth` controls disable one feature
each. `classic-slow` changes only the mapping library to SS.
`classic-best` is the fixed AREA 3 recipe at SS with Booth and tree enabled
on all designs, including the MAC. This was the best of nine strategies
for mapped setup in the earlier sweep. SiPath uses the locked tools image
and an automatic ABC sweep at the slow corner. The other rows use Pyosys
0.72 with one strategy each.

The shared OpenROAD judge reads the design SDC, technology and cell LEFs
and SS 100 °C 1.60 V Liberty. For every recipe the square core side in µm
and target placement density are fixed by design. GCD8 uses 68 and 0.60,
AES 452 and 0.70, ZX16 215 and 0.70, and the MAC 372 and 0.70. The judge
uses two threads, a 6 µm core margin, pin placement on met3/met2, global
placement and placement-based RC estimates using met2 for signals and
met3 for clocks.

Classic excludes most drive-1 cells and maps mainly to drive 2. SiPath maps
mainly to drive 1. Smaller cells can look favorable without wire load.
Cell policies, synthesis tools and search effort all affect this comparison.
Each case ran once. There is no repair, clock tree, routing, extraction,
equivalence proof, physical verification or signoff. See the separate
[routed comparisons](../../docs/benchmarks.md).

### Reproduce

The recorded host was macOS arm64 with Python 3.12, the qualified SiPath
Docker image and the locked SKY130A PDK. Start in the repository root with
those prerequisites installed. The CPU uses the pinned ZX16 revision in
the benchmark manifest. Fetch external sources in a fresh checkout.

```bash
python3.12 -m venv .matrix
. .matrix/bin/activate
python -m pip install -e . librelane==3.1.0 pyosys==0.72 lln-openroad==26.4.post5
bench/synth/fetch_external.sh
export SIPATH_RUNTIME=docker
python bench/synthesis_matrix.py runs/matrix
python -m unittest discover -s bench -p test_synthesis_matrix.py
```

For a short run, add `--designs gcd8 --recipes classic-current sipath`.
Use a new directory for each invocation. Inspect `matrix.json`, the
`matrix.md` table and each case's logs. Failed cases remain visible and the command exits nonzero.
A measured negative slack counts as a completed measurement.

## After electrical and setup repair

Use `--repair` to extend the same experiment through setup repair and
legalization. See the [paired results and reproduction steps](repair.md)
for the timing improvement and the area cost of each recipe.
