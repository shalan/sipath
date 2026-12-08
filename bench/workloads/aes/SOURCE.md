# aes: inputs and their origin

`rtl/` is the AES-128 cipher core from OpenCores (`aes_core`, Rudolf
Usselmann, ASICs World Services; BSD-style licence in `rtl/LICENSE`) as
OpenROAD-flow-scripts ships it (`flow/designs/src/aes`). `orfs/` holds ORFS's
sky130hd configuration of it (`flow/designs/sky130hd/aes`: `config.mk`,
`constraint.sdc`, `fastroute.tcl`). Both were copied unchanged from the locked
ORFS image `openroad/orfs@sha256:751a77afcade9882b51427e6d9d079b8e270e7a8f4aa66df2d0659457d1c29fd`
(`images.orfs` in `sipath/toolchain.json`).

`workload.yaml` gives every flow the same inputs from these files: the RTL
(all of `rtl/*.v`, top `aes_cipher_top`), `orfs/constraint.sdc` (a 3.6 ns
clock with 0.71 ns latency, 20% I/O delays), 35% core utilization, aspect 1,
2 µm core margin, routing up to met5. `bench/flow_compare.py` records the
SHA-256 of every input file with each run.
