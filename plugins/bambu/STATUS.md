# Bambu HLS milestones

| Milestone | Acceptance criterion | Local qualification on SKY130A |
|---|---|---|
| C to RTL | Consume a declared C source and its project headers. Record the compiler identity and emit reusable Verilog. | Bambu 2026.11 produced the CRC controller, datapath and technology model. The run records the AMD64 image ID and 31.25 ns scheduling period. |
| Functional verification | Compare every legal transaction of the example against a separate C executable. | Icarus matched all 65,536 pairs of input bytes for CRC-8 polynomial `0x07`. The same test passed for `0x1D`. |
| Physical verification | Run the generated RTL through standard SiPath synthesis, detailed routing, extraction and required signoff checks. | The `0x07` design mapped to 88 cells. Register correspondence proved equivalence from reset. DRC, density, antenna, LVS, timing and electrical checks passed at 32 MHz. |
| Incremental build | An unchanged run reuses the selected attempts. A header-only change invalidates HLS and its descendants. | The live test changes only the polynomial in `crc8.h`, requires new HLS, synthesis and signoff attempts, and repeats both the physical and C/RTL checks. |

Qualification used the pinned AMD64 Bambu compiler image and the SiPath ARM64 implementation image. The exercised interface is a single-clock scalar function with active-high asynchronous reset, start, done and a return value. Memory interfaces, streaming protocols, multiple translation units and native compiler installations have separate qualification work ahead.
