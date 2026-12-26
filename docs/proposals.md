# Evaluate parameter suggestions

Run the baseline and candidates again on a trusted SiPath worker. This command
accepts data from another process, such as [SiPath Lab](https://github.com/shalan/sipath-lab).
It does not require Lab or execute submitted code.

```sh
python -m sipath.proposals sipath/examples/uart_fifo.yaml policy.json baseline.json proposals.json runs/compare
```

The operator supplies the design, installed tools, plugins, policy, baseline,
resource limits and a **new** output directory. Only `proposals.json` comes
from the proposer. Keep the worker checkout and inputs under operator control.
Like a regular SiPath run, a design file can refer to trusted executable code.

An example `policy.json` reserves one of two full runs for the baseline.

```json
{
  "max_trials": 2,
  "space": {"place.density": [0.55, 0.65, 0.75]},
  "objectives": {"signoff.wns": "max", "extract.cell_area_um2": "min"},
  "constraints": {"signoff.whs": {"min": 0}}
}
```

Use `{"place.density": 0.55}` as `baseline.json`. All points must cover the
exact set of tuning axes, satisfy their bounds and differ from one another.
Use an unstaged grid or random policy. No sampler runs. A comparison supports
the reference `extract` and `signoff` steps and these measurements only.

- `signoff.wns`, `signoff.whs`, `signoff.tns`
- `extract.cell_area_um2`

An example `proposals.json` follows. Replace the placeholder target with
`inputs.digest` from a trusted checkpoint of this design on this worker.
The digest includes tool and code identity. Use a 64-character lowercase hex
source identifier for traceability. An identifier alone cannot prove origin.

```json
{
  "schema": "sipath.proposals/v1",
  "target": "0123456789abcdef",
  "candidates": [
    {"params": {"place.density": 0.65},
     "source": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
  ]
}
```

Inputs use strict JSON for the baseline and proposal, capped at 1 MiB each.
Extra fields, duplicate keys, non-finite numbers, stale inputs and uploaded
scores or paths are rejected. A fresh worker run supplies measurement and
verification evidence for each point. Setup, hold, unconstrained paths, DRV,
parasitic annotation, DRC, LVS, antenna and density checks must pass, as must
the flow's overall verdict and any other required checks. A flow omitting any
of these checks cannot qualify in this version.

Read `evaluation.json` and the individual trial graphs in the output directory.
The report records policy, source labels, graph digests, metric producers,
rejections and the winner. A failed baseline stops comparison. Candidate
failures count against the budget and cannot win. A candidate also fails if
a step's own retry replaced a suggested parameter. Slacks rank to 1 ps and
ties favor baseline ID 0.
Exit 0 means a comparison completed, including when the baseline won.
Exit 1 means the baseline failed to qualify. Exit 2 means invalid input
or a worker error. Exit 3 means it was interrupted. A stopped comparison
cannot be resumed. This command never installs a plugin or changes a design.
