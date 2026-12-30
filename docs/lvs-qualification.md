# Reproducing SKY130 HD LVS results

The comparisons below use the same SiPath standard-cell deck, locked 26q4.2
KLayout images and SKY130A release `8afc8346a57fe1ab7934ba5a6056ea8b43078e71`.
They cover the wrapper and isolated cells. They do not qualify full-device
or assembled-chip LVS.

## OpenFrame wrapper

Run `sipath/examples/openframe_gcd8.yaml` and keep its signoff attempt.
For an A/B comparison use an **uncompacted** reference from before this
change or set `compact_empty_fill: []` in a copy of the PDK description.
Run from the repository root with the selected image available.

```sh
python3 -m bench.qualify_lvs --wrapper runs/of/signoff/0 --out runs/original --arch amd64
python3 -m bench.qualify_lvs --wrapper runs/of/signoff/0 --out runs/compact --arch amd64 --compact
```

The wrapper used for the experiment contained 382,041 calls to HD fill_1
and fill_2 with no devices. The standard deck already simplifies these away.
SiPath now removes the empty calls before KLayout reads them for this
harness. It checks master contents, supply pin order and paired rail
connections and records `empty_fill_calls_removed`. All GDS shapes and
the powered netlist remain unchanged. Netgen and the full-device comparison
use their own references.

| Runtime on an ARM64 host, two threads | Intact | One detached logic input |
|---|---:|---:|
| ARM64 | match in 34.1 s | mismatch in 42.2 s |
| AMD64 under emulation | match in 53.8 s | mismatch in 61.5 s |

The compact GDS/reference SHA-256 pair was identical across platforms.
The GDS digest was `d21333dd284fe1e53c648de7b4c4abf9353dbb2b5ac8641076b4a8b41d860570`.
Repeat on native AMD64 before changing the hosted precheck policy.

## Excluded cell matrix

```sh
python3 -m bench.qualify_lvs --pdk "$PDK_ROOT/sky130A" --arch arm64 --out runs/cdl
python3 -m bench.qualify_lvs --pdk "$PDK_ROOT/sky130A" --arch arm64 --out runs/fingers --fingers
```

The first command is a failing control. The reduced CDL reference failed
for all seven intact cells on ARM64. The second reads each cell's PDK
SPICE topology, checks the port order, and merges only transistors with
the same terminals, model and length. It retains distinct nodes inside
parallel series chains. Each negative control ties one MOS gate to its
source. On ARM64 and emulated AMD64, all seven intact references matched
and all seven damaged references failed. The exclusion list remains in
effect pending routed-design and library qualification. The per-cell
experiment uses a different reference source from production CDL.

Both commands require a new output directory. Each case writes a reference,
log and LVS database per trial. `results.json` records the image, host and
target architectures, input hashes, affected instance, duration, exit code
and verdict. A timeout, tool error or missing verdict never qualifies as
the expected mismatch. Use `--timeout` to bound each invocation in seconds.
