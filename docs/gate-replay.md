# Gate-level replay

The optional `gls` step runs Icarus Verilog. It needs no power plugin. Place it immediately after synthesis for a functional check or after signoff for the delivered netlist. A layout edit requires a new export. The step passes the checkpoint through and records the exact selected source, file hashes, simulator versions, commands and logs in `gls.json`.

## Reproduce the routed GCD8 test

Run this from the project root with the locked SKY130A PDK available. The script derives a design file from the supplied GCD8 example and keeps the project paths explicit.

```python
import os, pathlib, subprocess, sys, yaml
base = pathlib.Path("sipath/examples").resolve()
d = yaml.safe_load((base / "gcd8.yaml").read_text())
d["rtl"] = [str(base / f) for f in d["rtl"]]
d["sdc"] = str(base / d["sdc"])
v = pathlib.Path(os.environ["PDK_ROOT"]).resolve() / "sky130A/libs.ref/sky130_fd_sc_hd/verilog"
d["flow"].append({"step": "gls", "variants": [{
    "testbench": "gcd8_gls.sv",
    "models": [str(v / "primitives.v"), str(v / "sky130_fd_sc_hd.v")],
    "sim_top": "tb", "dut": "dut", "seed": 1, "waveform": True
}]})
pathlib.Path("gcd8-replay.yaml").write_text(yaml.safe_dump(d))
subprocess.run([sys.executable, "-m", "sipath", "run", "gcd8-replay.yaml", "runs/gcd8-replay"], check=True)
```

The testbench checks `gcd(84,36) = 12` and the completion deadline. Supply all cell and macro modules in compilation order. Paths resolve relative to the implementation SDC. Declare data files in `stimulus` for staging by basename. Use self-contained HDL with no extra includes or untracked file reads. The step defines `FUNCTIONAL` and an empty `UNIT_DELAY` for functional replay. Read the integer plusarg `SIPATH_SEED` in your bench. It is recorded even if the bench ignores it.

The DUT must be a direct child of the simulation top. The driver owns waveform capture. Print the single line `SIPATH_GLS_PASS` exactly once on completion. Use `$fatal`, `$error`, `SIPATH_GLS_FAIL` or `SIPATH_GLS_TIMING_ERROR` to report failures. An unresolved module, timeout, unsupported annotation or missing completion cannot produce a passing check. Look at the required `gls` check in the verification verdict as well as execution status. Each simulator process has a separate `timeout_s` limit.

## Delay-only SDF

Supply `sdf`, `corner`, `netlist_sha256` and `sdf_sha256` together after signoff. Use the SHA-256 pair recorded by the SDF producer for the selected final Verilog and delay file. Select `delay: min`, `typ` or `max` within that file. The caller identifies the corner. The step verifies the hashes and hierarchy and cannot independently prove how an external producer computed the delays.

This first profile accepts a small subset of SDF. Every leaf module needs one explicit CELL with its matching type and unconditional ABSOLUTE IOPATH delays. Model and file time units must agree. The report records the complete declared arc list and leaf count. Warnings invalidate annotation. Conditional paths, interconnect, timing checks and unresolved instances are unsupported. A testbench deadline failure is a functional observation. It cannot substitute for setup and hold STA. Use an SDF-capable simulator with timing checks for that purpose.

Run `python3 -m unittest sipath.tests.test_unit.GateSimulation` with Icarus installed. The timed fixture applies a 2 ns delay and checks an output transition at 7 ns. The controls include an early deadline, corrupted connection, unsupported annotation, missing model, changed netlist and timeout.

## Use the activity for power analysis

With the power plugin installed, keep the normal power configuration and select the replay explicitly.

Use `- step: power_activity` with `variants: [{from_gls: true}]` immediately after `gls`, followed by `- step: power_profile`. Set `extensions.power.vcd_scope` to the actual DUT path, such as `tb.dut`. Use the same simulation top, testbench and SDF corner. The plugin verifies the selected evidence before copying the waveform. It preserves the measured trace interval and the exact analysis window. Delayed switching comes from simulated transitions. The power and glitch energy remain estimates. A normal power run continues to use its own functional simulation and never picks a delayed VCD from the cache.
