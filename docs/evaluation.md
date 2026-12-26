# Comparing physical optimization experiments

Use `sipath.evaluate` to rank physical variants of one RTL design under
a policy you set before trying them. It works offline. The comparison
process reads records and rechecks their evidence without loading the
optimizer, its plugins or a model.

## Trust and scope

The evaluator owns the checkout, input design, tools, verification work
directories, policy and receipts. Keep them outside the optimizer's write
access. A receipt pins the exact bytes of one trusted graph. It cannot
establish who produced a graph. **Never issue a receipt for a graph,
script or results directory supplied by an untrusted candidate.** Use
read-only snapshots while comparing. The commands do not provide process
isolation or authenticate third-party results.

The supported profile is a reference RTL flow ending with extraction
and signoff on the same selected chain. It requires synthesis equivalence,
DRC, density, LVS, antenna, setup, hold, electrical, annotation and
unconstrained-endpoint checks. A design without a harness may report the
built-in harness check as inapplicable. A bounded equivalence result
retains its bound. Review the reported scope, including macro black boxes,
electrical scope and clocks, before accepting a baseline.

### Run fresh physical verification

On the trusted worker, run the reference design to the final routed
checkpoint immediately before extraction. Fork it and independently
run the reference extraction and signoff operations in a new directory.
For example, from the repository root with the SKY130 toolchain configured:

```python
from sipath import designfile, evaluate

design, spec = designfile.load("sipath/examples/gcd8.yaml")
end = next(i for i, item in enumerate(spec) if item["step"] == "extract")
source = designfile.run(design, "runs/source", flow_steps=spec[:end])
try:
    evaluate.verify_layout(source, "runs/reference", "baseline")
finally:
    source.close()
```

For a placement trial, repeat with fresh directories, e.g. `runs/source-65`
and `runs/trial-65`, and pass
`overrides={"place": {"variants": [{"density": 0.65}]}}` to
`designfile.run`. Use the same worker, inputs and constraints. This
helper expects a trusted plugin-free flow. It keeps the original synthesis
proof and routed checkpoint. It does not run a new RTL equivalence proof.
The existing physical checks still determine what the layout proves.

## Pin, then compare

You can also use two completed reference runs from the trusted verification
worker. Keep each run and the files its fork references in place. Do not
resume a pinned run. The first `--resume` changes `graph.json` even when no
step runs again, and the receipt no longer matches.

1. Before launching the trials, pin the qualified reference and choose
   the objective order. Use `--require` for additional gates such as
   `magic_drc` when enabled on all runs.

   ```sh
   python -m sipath.evaluate policy runs/reference --rank setup_ns hold_ns cell_area_um2 > policy.json
   ```

2. After each independent verification, save its graph identity under a
   unique name and compare the results.

   ```sh
   python -m sipath.evaluate record density65 runs/trial-65 > density65.json
   python -m sipath.evaluate compare policy.json density65.json > evaluation.json
   ```

The command rechecks graph and artifact hashes, the selected chain and
the current verdict. It checks the actual signoff report against the
extraction's corner SPEFs and their recorded digests. Missing, stale,
failed or nonfinite evidence disqualifies a result. Inputs, proof scope,
SDC, corners, signoff checks and verification parameters must match the
reference. This deliberately excludes comparisons between tool versions
or design revisions.

The first objective takes precedence. Higher worst-corner setup and hold
slacks win, compared to 1 ps: a smaller difference leaves the decision to
the next objective. Lower cell area and optional `power_total_w` win. Slack comes
from the corner table in the final signoff report. Area and reported power
come from the matching extraction attempt. Use comparable activity inputs
when ranking power. The result lists producers, limiting corners, signed
deltas (trial minus baseline), scope, rejection reasons and the winner.
Ties favor the reference and then the lexicographically first name.
A qualifying reference remains eligible even if all trials fail.

Exit status 0 means there is a winner. A failed reference leaves no
winner and returns 1. Invalid CLI input or policy returns 2. Inspect
each run's `eligible` field even after exit 0.
