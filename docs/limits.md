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
- [Full-device LVS](device-lvs.md) still disagrees on DP8's tie and diode
  cells. The ChipFoundry ADC lacks a decoder schematic and is reported
  as incomplete before comparison. Standard-cell LVS remains the usual gate.
- Standard cells run at one voltage. [Power domains](power-domains.md) can
  have separate supplies, and macros and pads other voltages. Signals between
  domains are checked, but level shifters and isolation cells are not inserted.
  The separate [HD/HVL reference island](voltage-island.md)
  implements two voltages, pin-fed rails and both crossing directions on one
  fixed template. Mixed-site placement is open.
- PDKs: Sky130 and IHP SG13G2, each with its PDK's signoff decks; no gf180mcu
  yet. IHP top-level density is sensitive to core placement. For the
  utilization-sized GCD8 control use an 8 µm margin and recheck all rules.
  At 6 µm Activ and Metal2 both miss 35%. The
  [IHP margin sweep](pdks-and-runtimes.md#ihp-gcd8-margin-sweep) also shows
  failures at some larger margins. The regression covers static signoff.
- Seven sky130 HD cells are kept out of synthesis and sizing: the KLayout LVS
  deck has pairing failures with the reduced CDL. In [per-cell tests](lvs-qualification.md)
  the PDK's finger-level SPICE topology resolves them. Routed qualification is pending.
- The ORFS platform descriptions `sky130hd` and `ihp-sg13g2-orfs` lack
  signoff decks. Their default flows end at extraction. The `sky130hd`
  description can fall back to typical-only analysis if its optional
  corner files are missing. Use `sky130A` or `ihp-sg13g2` with the pinned
  PDK for signoff. `sipath validate` lists the corners available to the
  shipped examples. Check `timing.corners` in `signoff.json` to see which
  corners the selected timing check actually analyzed.
- The original OpenFrame reference was expensive to simplify and failed
  to finish on AMD64. [Compacting empty fill calls](lvs-qualification.md)
  passed the intact wrapper and caught a wiring error on native ARM64
  and emulated AMD64. Native AMD64 qualification is still needed.
- On mcu8, `vref_hi` keeps 9.7 fF of coupling from digital wires on the layers
  below it.
- dp8's Magic-vs-KLayout XOR shows two sub-0.1 µm² differences on wide analog
  wires.
