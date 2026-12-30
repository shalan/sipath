# Known limits

Part of the [SiPath documentation](README.md).

- RTL-to-netlist equivalence is a proof only by register correspondence:
  from reset, or by induction with the RTL's never-set registers undefined
  (their values are don't-cares). A [bounded check](synthesis.md) covers
  `equiv_depth` cycles for one clock domain (10 by default). With multiple
  domains it covers `2 × equiv_depth` samples (20 by default). Idle clocks
  and reset can reduce the number of active edges in each domain. Rerun
  older multi-clock checks that lack a recorded sample bound.
  A design whose synthesis merges, duplicates or re-encodes
  registers can stay inconclusive. aes, whose S-box registers Yosys moves,
  is proven by the induction over undefined values.
- Full-device LVS with the PDK's deck runs but matches neither dp8 nor the
  ChipFoundry ADC yet; the standard-cell LVS is the gating check.
- No second voltage domain: 3.3 V analog supplies reach macro pins from
  supply pads, but there is no 3.3 V cell region, level shifting or
  voltage-aware check, and 3.3 V supplies from wrapper pins are not routed.
- PDKs: Sky130 and IHP SG13G2, each with its PDK's signoff decks; no gf180mcu
  yet. IHP top-level density is sensitive to core placement. For the
  utilization-sized GCD8 control use an 8 µm margin and recheck all rules.
  At 6 µm Activ and Metal2 both miss 35%. The
  [IHP margin sweep](pdks-and-runtimes.md#ihp-gcd8-margin-sweep) also shows
  failures at some larger margins. The regression covers static signoff.
- Seven sky130 HD cells are kept out of synthesis and sizing: the KLayout LVS
  deck cannot pair them.
- The ORFS platform descriptions `sky130hd` and `ihp-sg13g2-orfs` lack
  signoff decks. Their default flows end at extraction. The `sky130hd`
  description can fall back to typical-only analysis if its optional
  corner files are missing. Use `sky130A` or `ihp-sg13g2` with the pinned
  PDK for signoff. `sipath validate` lists the corners available to the
  shipped examples. Check `timing.corners` in `signoff.json` to see which
  corners the selected timing check actually analyzed.
- The amd64 image's KLayout does not finish the OpenFrame wrapper's LVS
  (under Rosetta, and on CI's native runners); the arm64 runtime matches it in
  843 s, and ChipFoundry's precheck (Netgen LVS) passes it.
- On mcu8, `vref_hi` keeps 9.7 fF of coupling from digital wires on the layers
  below it.
- dp8's Magic-vs-KLayout XOR shows two sub-0.1 µm² differences on wide analog
  wires.
