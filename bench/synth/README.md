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

The [28 measurements](../results/synthesis-3.1.json) cover four designs,
each with seven recipes. Each cell below gives **worst setup slack in ns /
cell area in µm²** after technology mapping. Positive slack meets the
specified period in this pre-layout estimate.

| Design | Period (ns) | Earlier settings | Classic 3.1 defaults | Classic 3.1 slow map | Classic 3.1 best strategy | SiPath auto |
|---|---:|---:|---:|---:|---:|---:|
| GCD8 | 10 | +3.271 / 1,740 | +5.048 / 2,178 | +5.218 / 2,265 | +5.614 / 2,103 | +5.022 / 1,435 |
| AES | 3.6 | −7.313 / 90,145 | −4.286 / 122,240 | −3.984 / 122,367 | −1.642 / 123,089 | −1.325 / 81,108 |
| ZX16 AHB CPU | 10 | −8.620 / 22,345 | −2.200 / 27,415 | −1.916 / 27,609 | +0.117 / 27,050 | +1.068 / 22,946 |
| 32-bit MAC | 18 | −18.224 / 56,897 | −13.378 / 74,324 | −11.986 / 75,302 | −8.271 / 55,612 | +0.733 / 72,353 |

The earlier settings reproduce the saved GCD8 project choices of `AREA 0`,
Booth off and arithmetic tree off in the **same 3.1.0 driver**. The current
recipe uses `DELAY 4`, Booth on and arithmetic tree on. Both map at typical.
The slow-map control changes only the mapping library to SS. SiPath tries
several recipes and keeps one, so the best-strategy column gives Classic the
same chance: of its nine strategies at SS, `AREA 3` has the best slack on
every design here. The remaining two controls switch off Booth or the
arithmetic tree separately. Disabling Booth improved the MAC slack to
−9.652 ns at 83,147 µm². Disabling the tree alone left area and slack
unchanged in these four runs.

Each netlist was read back into the same OpenROAD wheel with the same design
SDC, technology and cell LEFs and SS 100 °C 1.60 V Liberty. The SiPath
synthesizer uses the locked tools image and an automatic ABC sweep at the
slow corner. The other rows use Pyosys 0.72 with one strategy each.
Different tools, cell policies and optimization effort affect results.
Classic excludes most drive-1 cells and maps mainly to drive 2, SiPath mainly
to drive 1. That accounts for much of the area difference, and without wire
load the timing check favors the smaller cells. These slacks do not predict
the slack after placement.
There is one run per case, with no routed parasitics, no equivalence proof
and no physical verification. AES missed its 3.6 ns goal in every case.
Keep the [routed comparisons](../../docs/benchmarks.md) separate.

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
Use a new directory for each invocation. Inspect `matrix.json` and each
case's logs. Failed cases remain visible and the command exits nonzero.
A measured negative slack counts as a completed measurement.
