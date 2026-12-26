"""Measure one trial of a tuning study in its own directory.

Nothing here depends on another trial's result. ``measure`` gets what it
needs as plain data (paths, parameters, step names) and fills in the
trial's row with what it found, so a trial means the same wherever and
whenever it runs. Comparing rows with the goals and with each other is
left to the study (``tune.Campaign``).
"""
from __future__ import annotations

from dataclasses import dataclass
import os

from . import designfile, report, scores, tune_stages, verdict
from .scheduler import Flow


@dataclass
class Trial:
    design: str  # the design file
    workdir: str
    overrides: dict  # tune_space.overrides: what this trial changes in the flow's steps
    row: dict  # its entry in the study's report, filled in as the trial goes: a failure keeps what came before it
    through: str | None = None  # the last step to run (None: the whole flow)
    resume: bool = False
    source: str | None = None  # the directory of a finished trial that ran the steps all trials share
    supplies: bool = False  # set by measure: later trials can take those steps from this one


def metrics(flow, items):
    # A rejected placement may also have been routed. Only the winning chain counts.
    out = {}
    names = {name for name, *_ in items}
    for name, *rest in items:
        attempt = flow.result(name)
        if rest and rest[0] == "route_repair":
            # drv_passes records repeated repair as <step>_2, <step>_3. The last pass is the step's result.
            n = 2
            while attempt and f"{name}_{n}" not in names and (later := flow.result(f"{name}_{n}")):
                attempt, n = later, n + 1
        if attempt:
            for key, value in report.measured(attempt).items():
                if value is None or type(value) in (int, float):  # null: measured, without a usable value
                    out[f"{name}.{key}"] = scores.json_metrics(value)
    return out


def verification(flow, items, plan):
    """The verdict on ``items``. A resumed trial's graph also holds the steps after a stage's endpoint.
    Whether those were stopped, failed or passed says nothing about the stage."""
    names = {name for name, *_ in items}
    later = {name for name, *_ in plan} - names
    if not later or not isinstance(flow, Flow):
        return flow.verification()

    def mine(step):
        base = step.partition("@")[0]  # a search branch; drv_passes records <step>_2, _3
        return base not in later and (base in names or base.rpartition("_")[0] in names)

    g = flow.graph()
    g["attempts"] = [a for a in g["attempts"] if a.get("external") or mine(a["step"])]
    g["steps"] = {name: s for name, s in g["steps"].items() if mine(name)}
    g["decisions"] = [d for d in g.get("decisions") or [] if mine(d["at"])]
    return verdict.verify(g)


def scope(v):
    """Include what the selected chain established, including omissions."""
    checks = {name: {"status": detail["status"], "required": detail["required"]}
              for name, detail in v.get("checks", {}).items()}
    return dict(execution=v["execution"], verification=v["verification"], checks=checks,
                omitted=v.get("omitted", []), notes=v.get("notes", []))


def measure(trial: Trial, *, config=None, opened=None):
    """Run ``trial`` and fill in its row. A failure raises StepFailed or BudgetExceeded, a cancellation StepCancelled.

    ``opened`` is called with the trial's flow before its first step: the caller can cancel it from then on, and
    may raise to stop it there."""
    row, options = trial.row, {"config": config} if config is not None else {}
    resume = trial.resume and os.path.isfile(os.path.join(trial.workdir, "graph.json"))
    flow, items, cfg = designfile.prepare(trial.design, trial.workdir, overrides=trial.overrides, resume=resume,
                                          **options)
    names = []  # the steps whose results every trial can share
    try:
        if opened:
            opened(flow)
        plan = items
        if trial.through:
            items = tune_stages.prefix(items, trial.through)
        skipped = "no earlier source trial"
        if isinstance(flow, Flow):
            for name, _, _, item in items:
                if name in trial.overrides or item.get("keep", 1) > 1 or item.get("adapt"):
                    break
                names.append(name)
            if trial.source is not None:
                skipped = flow.seed_prefix(trial.source, names)
            if any(r.selected.forked_from and r.selected.input_digest != flow.inputs["digest"]
                   for r in flow.steps.values()):
                # This trial had shared steps. An edit since then makes them run again.
                skipped = "shared steps are out of date: " + "; ".join(flow.input_changes)
        # Keep the reason even when the first attempted step fails.
        if skipped and isinstance(flow, Flow):
            row.setdefault("sharing_skipped", skipped)
        designfile.run_items(flow, items, cfg)
        if isinstance(flow, Flow):
            row["shared_steps"] = [name for name, *_ in items if (a := flow.result(name)) and a.forked_from]
            if row["shared_steps"]:
                row.pop("sharing_skipped", None)
            else:
                row.setdefault("sharing_skipped", "step revalidation required a rerun")
        v = verification(flow, items, plan)
        row.update(metrics=metrics(flow, items), execution=v["execution"], verification=v["verification"],
                   scope=scope(v))
        if verdict.exit_code(v):
            row.update(status="failed", reason=f'{v["execution"]}, verification {v["verification"]}')
    except KeyboardInterrupt:
        flow.cancel()
        raise
    finally:
        flow.close()
        # A timeout or step failure leaves earlier selections intact. A trial
        # that had to rebuild the prefix can replace a damaged source, and one
        # that ran the common steps its source stopped before has more to
        # offer. A trial that only borrowed adds nothing.
        trial.supplies = (isinstance(flow, Flow) and flow.head is not None
                          and (not any(a.forked_from for a in flow.attempts)
                               or any((a := flow.result(n)) and not a.forked_from for n in names)))
