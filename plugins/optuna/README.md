# Optuna tuning plugin for SiPath

From a SiPath checkout, install both packages in the same Python environment.

```sh
python -m pip install . ./plugins/optuna
sipath plugins
sipath tune sipath/examples/gcd8.yaml plugins/optuna/examples/gcd8.yaml runs/gcd-optuna
python -m unittest discover -s plugins/optuna/tests
```

Choose `backend: optuna` in a [tuning file](../../docs/tuning.md).
The plugin registers through `sipath.plugins`. Optuna is imported only
for an Optuna campaign. Seeded TPE starts with three observations, then
uses prior measurements to suggest discrete or continuous settings. Short
campaigns may end during startup. Repeated points count against the trial budget. SiPath reuses successful
measurements for identical settings at the same stage during one campaign.
When staging, set `batch_size` below `max_trials` for feedback between batches.
To run [several trials at once](../../docs/tuning.md#running-several-trials-at-once)
without stages, set `batch_size` to the number of workers.

Each experiment owns an in-memory study. Resume recreates it from the seed
and replays the proposals with scheduler-validated measurements. There is
no second persistent database to synchronize. Keep the same Optuna version,
seed and search definition. Changed measurements can change later proposals.
Missing objectives or constraint values and failed tool runs become failed
trials. Measured constraint violations go to Optuna's experimental
`constraints_func` interface. SiPath applies its own hard bounds and checks
before choosing a winner.
