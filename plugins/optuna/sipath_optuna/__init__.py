"""Use the SiPath evaluator as the source of truth for an in-memory Optuna study."""


def register():
    from sipath import registry
    registry.register_tuner("optuna", Backend)


def _violations(trial):
    return trial.user_attrs["violations"]


class Backend:
    def __init__(self, axes, goals, seed):
        import optuna
        self.axes, self.goals = axes, goals
        self.version = optuna.__version__
        self.pending = {}
        sampler = optuna.samplers.TPESampler(seed=seed, n_startup_trials=3,
                                             constraints_func=_violations if goals.bounds else None)
        directions = ["maximize" if d == "max" else "minimize" for d in goals.directions.values()]
        self.study = optuna.create_study(sampler=sampler, directions=directions)

    def enqueue(self, params):
        """A waiting trial receives feedback only after SiPath measures it here."""
        self.study.enqueue_trial(params)

    def ask(self, trial_id):
        trial = self.study.ask()
        self.pending[trial_id] = trial
        for name, axis in self.axes.items():
            if axis.choices:
                trial.suggest_categorical(name, axis.choices)
            elif axis.kind == "int":
                trial.suggest_int(name, axis.low, axis.high, step=axis.step)
            else:
                trial.suggest_float(name, axis.low, axis.high, step=axis.step)
        return trial.params

    def tell(self, row):
        from optuna.trial import TrialState
        from sipath.tune_goals import finite
        trial = self.pending.pop(row["id"])
        metrics = row.get("metrics", {})
        values = [metrics.get(name) for name in self.goals.directions]
        if row["status"] == "pruned":
            # Optuna can invoke constraints_func on PRUNED trials. No final
            # constraint has been measured. Never rank that as feasible.
            if self.goals.bounds:
                trial.set_user_attr("violations", [float("inf") for b in self.goals.bounds.values() for _ in b])
            self.study.tell(trial, state=TrialState.PRUNED)
        elif (row["status"] not in ("feasible", "ineligible") or not all(map(finite, values))
              or not all(finite(metrics.get(k)) for k in self.goals.bounds)):
            self.study.tell(trial, state=TrialState.FAIL)
        else:
            if self.goals.bounds:
                # Positive distances are violations. Preserve measured infeasible
                # observations for the sampler without making them eligible.
                trial.set_user_attr("violations", [
                    (bound - metrics[k]) if side == "min" else (metrics[k] - bound)
                    for k, limits in self.goals.bounds.items() for side, bound in limits.items()])
            self.study.tell(trial, values)
