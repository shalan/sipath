# Independent verification of a SKY130 block

Run the shipped GCD8 profile with the locked tools and SKY130A. The runner needs Magic and Netgen as well as the standard tools.

```sh
python3 -m sipath run sipath/examples/gcd8_independent.yaml runs/independent
python3 -m unittest sipath.tests.test_live.LiveMagic.test_gcd8_engines_and_faults
python3 -m unittest sipath.tests.test_live.LiveMacroEquivalence
```

Inspect `graph.json` for the selected attempts and combined verification verdict. The example collects every finding before judging the required checks. A completed run can have failed verification. An engine that could not start has no valid result. Check the failed attempt and its logs.

| Evidence | What the check sees | Limit |
|---|---|---|
| KLayout and Magic DRC | The final GCD8 GDS, actual technology decks and split rule reports | An abstracted KLayout rerun has a separate layout identity. Magic can also read DEF with library GDS and technology LEF. |
| Stream comparison | KLayout GDS versus Magic's independent DEF stream | Magic omits DEF fill. Inspect the exact ignored layers before interpreting a zero count. |
| KLayout LVS | Standard-cell deck, supply-aware reference CDL and the recorded black boxes | A black box checks connections only. The standard-cell deck simplifies devices. |
| Magic and Netgen LVS | GDS devices extracted with unique labels and compared against powered Verilog over PDK cell SPICE | Separate engine, comparison and setup. A mismatch from either engine fails verification. |
| Timing | Final netlist, applied constraints and extracted SPEF across every configured signoff corner | Missing or changed extraction invalidates timing. |
| Equivalence | RTL and mapped logic on the selected branch | The verdict records the proof method or bound. A finite bound is limited to the reported cycles. |

The individual entries in `signoff/0/signoff.json` retain the original diagnostics. `verification_scope` adds the effective inputs, file fingerprints, reports, exclusions and engine outcomes. The fingerprints use SiPath's standard short SHA-256 format. The `failed` flag includes policy failures, including unapproved exclusions, even when the engine itself reported a match. A missing reference is inconclusive. Tool exceptions fail the attempt.

The profile sets `approved_abstracts: []`. For a hierarchical design, supply the exact union of instance names represented by DRC abstracts or LVS black boxes. Extra approvals, duplicate names and unapproved instances fail the corresponding checks. Omitting the option preserves the previous policy. `magic_drc_input: gds` is the default. Selecting `def` requires layouts for all macro masters and excludes fill. Magic builds the DEF's vias itself, so it can report markers the GDS does not have: 9 via overlaps on DP8, whose GDS is clean. Judge the layout by its GDS. The option does not affect Magic device extraction.

## Qualification boundaries

* GCD8 is an embedded block. Density is informational for that mode, and the harness check is inapplicable. The live test keeps its layout fixed and checks a disconnected reference input and an input tied to ground. It expects a Netgen mismatch in both cases.
* The separate SRAM8 test checks the wrapper against eight abstract SRAM interfaces and changes address, select, data and instance connections. A boundary proof leaves the memory contents and transistor interiors outside its scope.
* For an OpenFrame run the wrapper and the assembled chip have distinct top cells. A passing wrapper cannot qualify the assembled stream. Use a separate verification record for the assembly, including its own extracted timing and independently sourced references.
* Device-level comparison needs complete references. Keep qualification for DP8, unavailable ADC schematic views, platform-dependent runtimes and excluded cells separate from this block result.
