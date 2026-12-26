"""Run one bounded experiment, preserving each trial's ordinary SiPath graph."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import threading

from . import designfile, fingerprint, registry, report as run_report, scores, tune_stages, verdict
from . import tune_goals as goals
from . import tune_space as space
from .scheduler import BudgetExceeded, Flow, StepCancelled, StepFailed


def read_spec(path):
    import yaml

    class Loader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            pairs = self.construct_pairs(node, deep)
            if any(not isinstance(k, str) for k, _ in pairs) or len(dict(pairs)) != len(pairs):
                raise ValueError("expected unique string keys in tuning file")
            return dict(pairs)

    with open(path) as f:
        try:
            return yaml.load(f, Loader=Loader)
        except yaml.YAMLError as exc:
            raise ValueError(str(exc)) from exc


def _write(path, report):
    # Readers (including MCP) always see a complete snapshot.
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        try:
            json.dump(report, f, indent=2, allow_nan=False)
            f.write("\n")
            f.close()
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


COMPLETION_VERSION = 1


def completion(report, *, version=COMPLETION_VERSION):
    """Reproduce the completion evidence for a given record version."""
    if type(version) is not int or version != 1:
        raise ValueError(f"unsupported tuning completion record version {version!r}")
    # Version 1 retains the original unversioned digest, including repeated proposals.
    count = len(report["trials"])
    budget = report["campaign"]["spec"]["max_trials"]
    return dict(attempted=count, reason="max_trials" if count == budget else "exhausted",
                digest=fingerprint.digest([report["campaign"], report.get("backend"), report["trials"]]))


def check_completion(study):
    """Raise ValueError if a study's completion record does not fit its trials. Does nothing without a record."""
    if "completion" not in study and "completion_version" not in study:
        return
    saved = study.get("completion")
    if not isinstance(saved, dict):
        raise ValueError("invalid tuning completion record")
    # Check only the evidence required by the saved format. Absent version means
    # the original three-field record. Extra metadata can vary between releases.
    expected = completion(study, version=study.get("completion_version", 1))
    if type(saved.get("attempted")) is not int or any(
            saved.get(key) != expected[key] for key in ("attempted", "reason", "digest")):
        raise ValueError("trial history differs from the completion record")


_measured = run_report.measured


def _metrics(flow, items):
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
            for key, value in _measured(attempt).items():
                if value is None or type(value) in (int, float):  # null: measured, without a usable value
                    out[f"{name}.{key}"] = scores.json_metrics(value)
    return out


def _verification(flow, items, plan):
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


def _scope(v):
    """Include what the selected chain established, including omissions."""
    checks = {name: {"status": detail["status"], "required": detail["required"]}
              for name, detail in v.get("checks", {}).items()}
    return dict(execution=v["execution"], verification=v["verification"], checks=checks,
                omitted=v.get("omitted", []), notes=v.get("notes", []))


class Builtin:
    """Fixed proposals need no feedback."""
    def __init__(self, points):
        self.points = points

    def ask(self, trial_id):
        return next(self.points, None)

    def tell(self, row):
        pass


def initial_trials(entries, axes, limit):
    """Import parameters, never scores, files, or execution settings."""
    if not isinstance(entries, list) or len(entries) > limit:
        raise ValueError("initial_trials must be a list within max_trials")
    pending, seen = [], set()
    for i, item in enumerate(entries, 1):
        key = f"initial_trials[{i - 1}]"
        if not isinstance(item, dict) or set(item) != {"params", "source"}:
            raise ValueError(f"{key}: expected exactly params and source")
        source = item["source"]
        if not isinstance(source, str) or not source.strip() or len(source) > 128 or not source.isprintable():
            raise ValueError(f"{key}: expected a short printable source identifier")
        point = copy.deepcopy(item["params"])
        try:
            space.validate_point(axes, point)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"{key}: {exc}") from exc
        identity = space.point_key(point)
        if identity in seen:
            raise ValueError(f"{key}: duplicate initial point")
        seen.add(identity)
        pending.append(dict(params=point, source=source))
    return pending


class Campaign:
    def __init__(self, design, spec, workdir, *, config=None):
        self.config = config
        if not isinstance(spec, dict):
            raise ValueError("expected a tuning specification mapping")
        extra = spec.keys() - {"max_trials", "space", "objectives", "constraints", "backend", "seed",
                               "stages", "batch_size", "initial_trials"}
        if extra:
            raise ValueError(f"unknown tuning options: {sorted(extra)}")
        self.limit = spec.get("max_trials")
        if type(self.limit) is not int or self.limit < 1:
            raise ValueError("max_trials must be a positive integer")
        self.path = Path(workdir).resolve()
        self.design = str(Path(design).resolve())
        _, items = designfile.load(self.design, generate=False)
        self.steps = {item["step"]: item for item in items}
        if len(items) != len(self.steps):
            raise ValueError("tuning needs distinct step names")
        self.backend = spec.get("backend", "grid")
        self.seed = spec.get("seed", 0)
        if not isinstance(self.backend, str) or self.backend not in ("grid", "random", *registry.TUNERS):
            hint = " (install with python -m pip install ./plugins/optuna)" if self.backend == "optuna" else ""
            raise ValueError(f"unknown tuning backend {self.backend!r}{hint}")
        if type(self.seed) is not int or not 0 <= self.seed < 2**32:
            raise ValueError("seed must be an unsigned 32-bit integer")
        self.space = space.parse(spec.get("space"), self.steps, self.backend)
        self.initial = initial_trials(spec.get("initial_trials", []), self.space, self.limit)
        self.goals = goals.parse(spec, self.steps)
        self.stages, self.batch = tune_stages.parse(spec, self.steps, self.limit)
        self.warnings = []
        if self.backend == "optuna" and self.stages and self.batch == self.limit:
            self.warnings.append("Optuna receives no feedback before the last proposal in a single staged batch. "
                                 "Use batch_size below max_trials and keep within the batch size.")
        self.identity = {"design": self.design, "spec": spec}
        self.identity["axes"] = list(self.space)
        self.identity["priorities"] = list(self.goals.directions)
        if self.stages:
            self.identity["stage_priorities"] = [list(s.goals.directions) for s in self.stages]
        json.dumps(self.identity, allow_nan=False)
        self.stopped = threading.Event()
        self.active = None
        self._prefix_source = None
        self.on_trial = None
        self.on_update = None

    def priorities(self):
        return {"objectives": self.goals.priorities(),
                "stages": [dict(through=s.through, objectives=s.goals.priorities()) for s in self.stages]}

    def sampler(self):
        if self.backend in registry.TUNERS:
            sampler = registry.TUNERS[self.backend](self.space, self.goals, self.seed)
            if self.initial:
                if not callable(getattr(sampler, "enqueue", None)):
                    raise ValueError(f"{self.backend} does not support initial_trials")
                for item in self.initial:
                    sampler.enqueue(dict(item["params"]))
            return sampler

        def points():
            for item in self.initial:
                yield dict(item["params"])
            if self.backend == "grid":
                queued = {space.point_key(item["params"]) for item in self.initial}
                yield from (p for p in space.grid(self.space) if space.point_key(p) not in queued)
            else:
                yield from space.sampled(self.space, self.seed)
        return Builtin(points())

    def cancel(self):
        self.stopped.set()
        flow = self.active
        if flow is not None:
            flow.cancel()

    def evaluate(self, row, resume, *, stage=None):
        wd = self.path / row["directory"]
        changes = space.overrides(row["params"], self.steps)
        options = {"config": self.config} if self.config is not None else {}
        flow, items, cfg = designfile.prepare(self.design, str(wd), overrides=changes,
                                              resume=resume and (wd / "graph.json").is_file(), **options)
        self.active = flow
        names = []  # the steps whose results every trial can share
        try:
            if self.stopped.is_set():
                raise StepCancelled("tuning cancelled")
            plan = items
            if stage:
                items = stage.prefix(items)
            skipped = "no earlier source trial"
            if isinstance(flow, Flow):
                for name, _, _, item in items:
                    if name in changes or item.get("keep", 1) > 1 or item.get("adapt"):
                        break
                    names.append(name)
                if self._prefix_source is not None:
                    skipped = flow.seed_prefix(self._prefix_source, names)
                if any(r.selected.forked_from and r.selected.input_digest != flow.inputs["digest"]
                       for r in flow.steps.values()):
                    # This trial had shared steps. An edit since then makes them run again.
                    skipped = "shared steps are out of date: " + "; ".join(flow.input_changes)
            # Keep the reason even when the first attempted step fails.
            if skipped and isinstance(flow, Flow):
                row.setdefault("sharing_skipped", skipped)
            designfile.run_items(flow, items, cfg)
            if isinstance(flow, Flow):
                row["shared_steps"] = [name for name, *_ in items
                                       if (a := flow.result(name)) and a.forked_from]
                if row["shared_steps"]:
                    row.pop("sharing_skipped", None)
                else:
                    row.setdefault("sharing_skipped", "step revalidation required a rerun")
            v = _verification(flow, items, plan)
            row.update(metrics=_metrics(flow, items), execution=v["execution"], verification=v["verification"],
                       scope=_scope(v))
            # Steps record some metrics only when they apply (diodes a repair added). A name that an
            # earlier trial measured is valid: a later trial without it is rejected on its own.
            measured = self._measured.setdefault(stage.through if stage else None, set())
            measured.update(row["metrics"])
            if verdict.exit_code(v):
                return dict(row, status="failed", reason=f'{v["execution"]}, verification {v["verification"]}')
            objective = stage.goals if stage else self.goals
            goals.check_names(measured, objective)
            return goals.assess(row, objective)
        except KeyboardInterrupt:
            self.cancel()
            raise
        finally:
            self.active = None
            flow.close()
            # A timeout or step failure leaves earlier selections intact.
            # A trial that had to rebuild the prefix can replace a damaged
            # source, and one that ran the common steps its source stopped
            # before has more to offer. A trial that only borrowed adds nothing.
            if (isinstance(flow, Flow) and flow.head is not None and not self.stopped.is_set()
                    and (not any(a.forked_from for a in flow.attempts)
                         or any((a := flow.result(n)) and not a.forked_from for n in names))):
                self._prefix_source = flow

    def run(self, resume=False):
        import fcntl
        self.path.mkdir(parents=True, exist_ok=True)
        with (self.path / ".tune.lock").open("a") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError(f"{self.path} already has an active tuning job") from None
            target = self.path / "tuning.json"
            if resume:
                if not target.is_file() or json.loads(target.read_text()).get("campaign") != self.identity:
                    raise ValueError("resume needs the original design path and tuning specification")
            elif any(p.name != ".tune.lock" for p in self.path.iterdir()):
                raise ValueError("tuning needs an empty workdir or --resume")
            if not resume:
                return self._run(target, False)
            # A replay touches the scheduler's live graphs but never publishes
            # a partial replacement for the last report. Keep its diagnostics
            # alongside that report if a tool is missing or the user stops it.
            replay = self.path / "tuning.replay.json"
            report = self._run(replay, True)
            if report["status"] == "completed":
                os.replace(replay, target)
            return report

    def _check_stop(self):
        if self.stopped.is_set():
            raise StepCancelled("tuning cancelled")

    def _batch(self, batch, resume, save):
        candidates = batch
        for stage in [*self.stages, None]:
            measured = []
            for row in candidates:
                self._check_stop()
                row.update(status="running", through=stage.through if stage else None)
                save()
                key = (row["through"], space.point_key(row["params"]))
                try:
                    # Keep stage-local evidence on failure as well as success.
                    trial = dict(row) if stage else row
                    # A promoted trial reopens its own graph. Resume the entire
                    # prefix so normal input and checkpoint validation applies.
                    if key in self._observations:
                        origin, evidence = self._observations[key]
                        result = dict(row, **copy.deepcopy(evidence), reused_from=origin)
                        if not result.get("shared_steps"):
                            result["sharing_skipped"] = f"reused measurements from trial {origin}"
                    elif stage:
                        result = self.evaluate(trial, resume, stage=stage)
                    else:
                        result = self.evaluate(trial, resume)
                except StepCancelled:
                    raise
                except BudgetExceeded as exc:
                    # This scheduler invocation belongs to one candidate.
                    result = dict(trial, status="failed", execution="budget", reason=str(exc))
                except StepFailed as exc:
                    result = dict(trial, status="failed", reason=str(exc))
                if key not in self._observations and result["status"] in ("feasible", "ineligible"):
                    fields = ("directory", "metrics", "execution", "verification", "scope", "status", "reason", "shared_steps")
                    evidence = {k: result[k] for k in fields if k in result}
                    self._observations[key] = (row["id"], copy.deepcopy(evidence))
                if stage:
                    # Make this measurement durable before evaluating another
                    # candidate. Promotion replaces the provisional record.
                    measured.append(result)
                    status = "failed" if result["status"] == "failed" else "awaiting promotion"
                    record = stage.observation(result, status)
                    row.update(status=status, directory=result["directory"], stages=[*row.get("stages", []), record])
                    if status == "failed":
                        row["reason"] = result.get("reason")
                else:
                    row.update(result)
                row.pop("through", None)
                save()
                self._check_stop()
            if stage:
                stage.promote(measured)
                for row, result in zip(candidates, measured):
                    row.update(result)
                    row.pop("through", None)
                candidates = [r for r in candidates if r["status"] == "promoted"]
                save()
                resume = True

    def _run(self, target, resume):
        # Replay proposals through Flow's normal fingerprint and checkpoint checks.
        # Cached summary scores alone cannot establish that an RTL input is unchanged.
        self._prefix_source = None
        self._observations = {}
        self._measured = {}  # endpoint -> metric names recorded by any trial so far
        rows = []
        report = dict(campaign=self.identity, trials=rows, status="running", winner=None, warnings=self.warnings,
                      design_digest=fingerprint.digest(designfile.read_file(self.design)))
        _write(target, report)
        try:
            sampler = self.sampler()
            report["backend"] = {"name": self.backend, "version": getattr(sampler, "version", None)}
            def save():
                _write(target, report)
                if self.on_update:
                    self.on_update(rows)

            while len(rows) < self.limit:
                batch = []
                for _ in range(min(self.batch, self.limit - len(rows))):
                    self._check_stop()
                    i = len(rows) + 1
                    point = sampler.ask(i)
                    if point is None:
                        if i <= len(self.initial):
                            raise ValueError(f"{self.backend} omitted initial trial {i}")
                        break
                    space.validate_point(self.space, point)
                    row = dict(id=i, directory=f"trial-{i:04d}", params=point, status="pending")
                    if i <= len(self.initial):
                        item = self.initial[i - 1]
                        if space.point_key(point) != space.point_key(item["params"]):
                            raise ValueError(f"{self.backend} did not honor initial trial {i}")
                        row["initial_source"] = item["source"]
                    rows.append(row)
                    batch.append(row)
                if not batch:
                    break
                self._batch(batch, resume, save)
                for row in batch:
                    sampler.tell(row)
                    if self.on_trial:
                        self.on_trial(row)
                save()
                if len(batch) < self.batch:
                    break
            self._check_stop()
            report.update(goals.select(rows, self.goals), status="completed")
        except (KeyboardInterrupt, StepCancelled) as exc:
            reason = str(exc) or "interrupted"
            report.update(status="cancelled", reason=reason)
        except Exception as exc:
            report.update(status="error", reason=str(exc))
            raise
        finally:
            self._prefix_source = None
            self._observations.clear()
            for row in rows:
                if row["status"] == "running":
                    row.update(status=report["status"], reason=report.get("reason", "stopped"))
            if report["status"] == "completed":
                report["winner_scope"] = next((r.get("scope") for r in rows if r["id"] == report["winner"]), None)
                # Older readers compare the entire completion dict. Keep the version beside it.
                report["completion_version"] = COMPLETION_VERSION
                report["completion"] = completion(report)
            _write(target, report)
            if self.on_update:  # the end reaches viewers too, also when an error stops the study
                self.on_update(rows)
        return report


def _progress():
    seen = {}

    def update(rows):
        for row in rows:
            trial, state = row["id"], row["status"]
            if state == "pending" or seen.get(trial) == state:
                continue
            seen[trial] = state
            endpoint = row.get("through")
            if state in ("pruned", "promoted", "awaiting promotion"):
                endpoint = row["stages"][-1]["through"]
            detail = f" through {endpoint}" if endpoint else ""
            if row.get("reused_from"):
                detail += f" (measurements from trial {row['reused_from']})"
            if row.get("reason"):
                detail += f" — {row['reason']}"
            print(f"trial {trial} {state}{detail}", file=sys.stderr, flush=True)

    return update


def _show_winner(result):
    if not result["winner"]:
        return
    row = next(r for r in result["trials"] if r["id"] == result["winner"])
    print("parameters", json.dumps(row["params"], sort_keys=True))
    scope = result.get("winner_scope") or {}
    print("verification", scope.get("verification", "unknown"))
    for key, check in scope.get("checks", {}).items():
        print(f"  {key} {check['status']}")
    for omitted in scope.get("omitted", []):
        print("  omitted", omitted)


def command(design, search, workdir, resume=False, config_path=None):
    from .config import Config
    try:
        if not os.path.isfile(design):
            example = Path(__file__).parent / "examples" / f"{design}.yaml"
            if not example.is_file():
                raise ValueError(f"unknown design file or example {design!r}")
            design = str(example)
        config = Config.load(config_path, **designfile.file_config(design))
        job = Campaign(design, read_spec(search), workdir, config=config)
        job.on_update = _progress()
        for warning in job.warnings:
            print(f"sipath tune: warning: {warning}", file=sys.stderr)
        result = job.run(resume=resume)
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        print(f"sipath tune: {exc}", file=sys.stderr)
        return 2
    _show_winner(result)
    print(f'{result["status"]}, {len(result["trials"])} trials, winner {result["winner"]}')
    print(job.path / ("tuning.replay.json" if resume and result["status"] != "completed" else "tuning.json"))
    if result["status"] != "completed":
        return 3
    return 0 if result["winner"] else 1
