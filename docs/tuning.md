# Tuning an implementation

A campaign runs the design's own flow for each parameter set. Run from the
repository root with the same EDA tools and PDK as for `sipath run`.

```sh
sipath tune sipath/examples/gcd8.yaml bench/tuning/gcd8.yaml runs/gcd-tune
```

[This search](../bench/tuning/gcd8.yaml) varies placement density and
maximizes setup slack after extraction. Keys use the step name in the design
file and a parameter or metric name. Inspect `metrics.json` and the selected
attempts in `graph.json` of an ordinary run to choose metrics.

```yaml
max_trials: 3
space:
  place.density: [0.55, 0.65, 0.75]
objectives:
  extract.wns: max
```

Grid search visits the Cartesian product in file order (last axis fastest)
up to `max_trials`. Trials run sequentially. Each retains the design's normal
parallelism and per-run budgets. A tuned step needs one baseline variant
without its own sweep or adaptation. Its other parameters survive unchanged.
[Allowed knobs](../sipath/tune_space.py) cover synthesis, macros, placement,
CTS, digital routing and repair. Constraints, verification policies and
resource settings stay outside the search.

## Results and restart

Use an empty directory. Each `trial-NNNN/` holds its own graph and reports.
`tuning.json` records the specification, trial parameters, measurements on
the selected chain, verification state, failures and winning trial ID.
Use `min` or `max`. The first trial wins a tie. Missing or non-finite
measurements and failed or inconclusive required checks cannot win. The
winner inherits the design's verification scope. A flow ending at placement
does not confer signoff. When driver repair takes several passes, the
`route_repair` metrics are those of the last pass.

Add `--resume` with the same design path and search specification to recover
from interruption. SiPath replays proposals and validates the trial graphs
through normal scheduler resume, so changed inputs can invalidate checkpoints.
The campaign uses a POSIX advisory lock and atomic report replacement.
A fresh run refuses an existing campaign. Exit codes are 0 for a winner,
1 for no eligible trial, 2 for an input or execution error and 3 for
interruption or an exhausted scheduler budget.
