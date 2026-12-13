# SiFT — design-for-test for sipath

**SiFT** (*Silicon Fault Test*) is a [sipath](https://github.com/shalan/sipath)
plugin that adds design for test to sipath's RTL-to-GDS flow:

- scan chains, with test-mode fixes for designs that are not scan-ready;
- stuck-at test patterns (Quaigh), replayed on the routed netlist;
- IEEE 1149.1 boundary scan with a TAP, and the chains reachable through JTAG
  alone;
- three signoff checks: chains, equivalence and test-mode timing;
- files for a tester: STIL, a Verilog testbench, SVF and BSDL.

It lives in sipath's repository as its own package (`plugins/sift`,
distribution `sipath-sift`). sipath does not depend on it, and it brings its own
tools image.

- **[User guide](docs/sift.md)**: setup, configuration, JTAG and OpenFrame,
  outputs, troubleshooting and limits.
- **[Reference](docs/reference.md)**: every `extensions.sift` key, step
  parameter, check, score and template, generated from the code.
- **[Status](STATUS.md)**: milestones and what was found while building them.

## Quick start

```bash
# from the repository root
python3 -m pip install -e . -e plugins/sift
```

```bash
docker build -t sipath-sift-tools:0.1.0 plugins/sift/docker   # sipath's locked image + Quaigh
```

```bash
python3 -m sipath run plugins/sift/examples/gcd8_sift.yaml runs/gcd8_sift -v
```

A design file loads the plugin, configures it under `extensions.sift`, and
places SiFT's steps in its flow (see [the guide](docs/sift.md#add-sift-to-a-design)):

```yaml
plugins: [sipath_sift]
extensions:
  sift:
    chains: {max: 4, test_time_ms: 0.5}
    exclude: [u_sync_*]
    constraints: {hold: {mode_sel: 0}, mask_outputs: [dbg_*]}
```

For a ChipFoundry OpenFrame chip with JTAG on five GPIO pads and no other test
pins:

```bash
python3 -m sipath new my_chip --template openframe_sift --set inputs=4 --set outputs=4
```

## Steps and checks

| step | after | kind | does |
|---|---|---|---|
| `sift_prep` | `synth` | tool | DFT design rules and test-mode fixes; scan ports; boundary scan and the TAP; the pattern estimate for a test-time target; `sift.json` |
| `sift_scan` | `floorplan` | OpenROAD | `scan_replace`; excluded and `dont_touch` instances keep their flip-flops |
| `sift_stitch` | `place` | OpenROAD | chains stitched and balanced, lockup latches between clocks, the JTAG hookup; chains traced and recorded |
| `sift_atpg` | `signoff` | tool | stuck-at ATPG with Quaigh on the signed-off netlist |
| `sift_replay` | `sift_atpg` | tool | STIL, testbench and SVF; every pattern replayed on the routed netlist (Verilator, a sample on Icarus); the JTAG self-test; the DFT report and verdict |

Signoff checks, all required: `sift_chain`, `sift_equiv` and `sift_timing`.

Scores:

- `sift_done`, the default for SiFT's tool steps;
- `sift_shortest_chains`;
- `sift_best_coverage`;
- `sift_least_test_time`.

Every attempt records `sift_*` metrics.

## State

M0 (foundation), M1 (signoff) and M2 (test architecture) are done:

- several chains, clock domains, a test-time target;
- boundary scan, the chains through JTAG, and JTAG-only access;
- an OpenFrame template that passes signoff and ChipFoundry's precheck.

M3 has started: `sift_atpg` now grades every stuck-at fault and says why
each missed one is missed ([fault classes](docs/sift.md#fault-classes)), and
it keeps only the patterns needed to detect the same faults
([compaction](docs/sift.md#compaction); picorv32: 1,148 instead of 3,121).
With `atpg.transition` it also makes at-speed patterns for transition faults by
launch-on-capture ([transition faults](docs/sift.md#transition-faults);
picorv32: 99.99 % test coverage, 1,473 patterns). The tester gives the two
clock pulses, or with `at_speed.mode: occ` a small block at each clock port
makes them from the functional clock while the tester shifts on a slow clock
or, through JTAG, on TCK under the TAP's SCAN_AS instruction
([on-chip clock control](docs/sift.md#on-chip-clock-control)).

It is tested on sky130 hd only. It supports full scan, stuck-at and
transition faults, and on-chip clock control with direct scan access or
through the TAP; it does not yet do compression. See
[limits](docs/sift.md#limits).

## Tests

```bash
python3 -m unittest discover plugins/sift/tests      # no tools, a few seconds
```

```bash
python3 -m sipath_sift docs                          # regenerate docs/reference.md
```

A unit test fails when `docs/reference.md` is out of date.

## License

Apache-2.0, as sipath. `examples/rtl/picorv32.v` is PicoRV32 (ISC, with its
header kept); the gcd8 example uses sipath's own RTL. SiFT's TAP and boundary
cells (`sipath_sift/rtl/sift_jtag.v`) are written from the standard.
