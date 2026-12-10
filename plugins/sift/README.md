# SiFT — design-for-test for sipath

**SiFT** (*Silicon Fault Test*) is a [sipath](https://github.com/shalan/sipath)
plugin that adds scan insertion, test pattern generation and pattern replay to
sipath's RTL-to-GDS flow. It lives in sipath's repository as its own
package (`plugins/sift`, distribution `sipath-sift`): sipath does not depend
on it, and it brings its own tools image. This is milestone M0 (one or more chains, stuck-at ATPG, replay on the routed netlist).

## Steps and checks

| step | after | kind | does |
|---|---|---|---|
| `sift_prep` | `synth` | tool | DFT design rules; scan ports (`scan_en`, `scan_in_<k>`, `scan_out_<k>`); hold constraints for asynchronous resets driven by inputs; `sift.json` |
| `sift_scan` | `floorplan` | OpenROAD | `scan_replace`; excluded and `dont_touch` instances keep their flip-flops |
| `sift_stitch` | `place` | OpenROAD | `execute_dft_plan`, `scan_opt -rebalance_chains`; chains traced and recorded |
| `sift_atpg` | `signoff` | tool | the routed netlist's capture cycle cut at the scan flops, BLIF by Yosys, Quaigh ATPG and simulation |
| `sift_replay` | `sift_atpg` | tool | every pattern shifted through the real chains of the routed netlist in Icarus Verilog |

Signoff check `sift_chain` (required): each chain traced on the final netlist,
cell for cell as stitched. Scores: `sift_done` (for SiFT's tool steps; sipath's
`auto` score knows only its own), `sift_shortest_chains`, `sift_best_coverage`,
`sift_least_test_time`. Metrics: `sift_*` in every attempt.

## Use

```bash
# from the repository root
python3 -m pip install -e . -e plugins/sift
docker build -t sipath-sift-tools:0.1.0 plugins/sift/docker   # sipath's locked image + Quaigh
python3 -m sipath run plugins/sift/examples/gcd8_sift.yaml runs/gcd8_sift
```

A design file loads the plugin and configures it under `extensions.sift`:

```yaml
plugins: [sipath_sift]
extensions:
  sift:
    chains: {max: 4, clock_mixing: no_mix}
    exclude: [u_ro_*]
    constraints: {hold: {mode_sel: 0}, mask_outputs: [dbg_*]}
```

Quaigh runs in `sipath-sift-tools:0.1.0` when sipath uses Docker
(`$SIFT_TOOLS_IMAGE` overrides it); with native tools it must be on `PATH`.

## Limits of this release

- Full scan only: latches, integrated clock gates, black boxes, internally
  driven asynchronous resets and unscanned flip-flops stop `sift_prep` or
  `sift_atpg` (no X handling yet).
- One clock domain in replay; no boundary scan or TAP; no test-mode SDC.
- `sift_replay` uses Icarus Verilog (Verilator comes in M1).

## Tests

```bash
python3 -m unittest discover plugins/sift/tests      # no tools, under a second
```

## License

Apache-2.0, as sipath. `examples/rtl/picorv32.v` is PicoRV32 (ISC, its
header kept); the gcd8 example uses sipath's own RTL.
