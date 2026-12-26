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
The digest includes tool and code identity and the absolute paths of the input
and PDK files, so a proposal is valid only in the checkout that produced the
digest. Another folder or computer refuses it. Use a 64-character lowercase hex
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
of these checks cannot qualify in this version. In a flow from RTL, synthesis
equivalence must be established. An undecided check does not qualify, even if
the design accepts it with `equiv_on_timeout: pass`.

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

## Confirm the result with the independent evaluator

[`sipath.evaluate`](evaluation.md) reads the signoff report and the extraction
files itself and compares the proof scope of the runs. Its receipt for a trial
has the same digest as `graph_sha256` in `evaluation.json`. To check a winner
from trial 1 against the baseline:

```sh
python -m sipath.evaluate policy runs/compare/trial-0000 --rank setup_ns cell_area_um2 > reference.json
python -m sipath.evaluate record trial-1 runs/compare/trial-0001 > trial-1.json
python -m sipath.evaluate compare reference.json trial-1.json
```

This needs a flow from RTL that ends with `extract` and `signoff`, such as
`gcd8`. `uart_fifo` continues with `views` and is refused there. Use the same
objective order in both policies.
