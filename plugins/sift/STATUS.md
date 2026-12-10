# SiFT status

## M0 (foundation) — in progress, 2026-12-10

Done:

- Plugin skeleton: five steps, one signoff check, four scores, `extensions.sift` schema, entry point.
- `sift.json` per attempt; Liberty model from `ff` and `test_cell` groups (sky130 hd: 428 cells in 0.5 s, all 45
  flip-flop types have a scan equivalent).
- `sift_prep`: design rules (latch, clock gate, black box, internal and input-driven asynchronous resets, clocks,
  non-scannable flops), scan ports, hold constraints.
- `sift_scan` (OpenROAD `scan_replace`, exclusions through temporary `dont_touch`), `sift_stitch`
  (`execute_dft_plan`, `scan_opt -rebalance_chains`, chains traced on the netlist).
- `sift_atpg`: test view cut at the scan flops, Yosys BLIF, Quaigh ATPG and simulation.
- `sift_replay`: Icarus testbench shifting every pattern through the real chains of the routed netlist; a
  negative test (one scan-out bit and one output bit flipped) is caught.
- `sift_chain` signoff check.
- `sipath-sift-tools:0.1.0` image: the locked sipath-tools image plus Quaigh 0.0.6 (52 s build).
- 13 unit tests, no tools.

Results:

| design | flops | chains | coverage | patterns | replay | signoff |
|---|---|---|---|---|---|---|
| gcd8 | 28 | 1 × 28 | 97.25 % (743/764) | 45 | 45/45 pass | pass (DRC 0, LVS match, STA clean, sift_chain pass) |
| picorv32 | | | | | | running (first attempt stopped in sipath's `synth` equivalence check, see below) |

Open in M0:

- picorv32 end to end, compared with difetto (98.52 %, 2,447 patterns).
- Explain difetto's +115 % power on picorv32.

## Found while building M0: SiFT items

| item | effect | fix |
|---|---|---|
| `sift_stitch` leaves `scan_en` unbuffered (picorv32: one net, 1,596 pins) | WNS −19 ns after stitch, −26.6 ns after CTS, until route repair builds the tree (+11.3 ns, fanout ~9); signoff unaffected | fixed: `sift_stitch` repairs the scan-enable, scan-in and scan-out port nets (`rsz::repair_net_cmd`, 400 µm wire limit; gcd8: 6 buffers, scan-enable fanout ≤ 10) |
| Enable flops (`sedfxtp`) refer to their own state `IQ` in `next_state` | picorv32's register file stopped `sift_atpg` | fixed: the state maps to the flop's own pseudo-input; unit test added |

## Found while building M0: sipath items

Filed as shalan/sipath#157 to #161 (details in `SIPATH_ISSUES.md`): false equivalence failure on `'bx` RTL (#157), no default score for plugin tool steps (#158), tool-step mounts for plugins (#159), a unit test that fails with plugins installed (#160), an unrecognised SDC command disabling resume (#161).
