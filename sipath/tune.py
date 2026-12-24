"""Run one bounded experiment, preserving each trial's ordinary SiPath graph."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import threading

from . import designfile, registry, scores, verdict
from . import tune_goals as goals
from . import tune_space as space
from .scheduler import BudgetExceeded, StepCancelled, StepFailed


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
            for key, value in attempt.metrics.items():
                if type(value) in (int, float):
                    out[f"{name}.{key}"] = scores.json_metrics(value)
    return out


class Builtin:
    """Fixed proposals need no feedback."""
    def __init__(self, points):
        self.points = points

    def ask(self, trial_id):
        return next(self.points, None)

    def tell(self, row):
        pass


class Campaign:
    def __init__(self, design, spec, workdir):
        if not isinstance(spec, dict):
            raise ValueError("expected a tuning specification mapping")
        extra = spec.keys() - {"max_trials", "space", "objectives", "constraints", "backend", "seed"}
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
        self.goals = goals.parse(spec, self.steps)
        self.identity = {"design": self.design, "spec": spec}
        self.identity["axes"] = list(self.space)
        self.identity["priorities"] = list(self.goals.directions)
        json.dumps(self.identity, allow_nan=False)
        self.stopped = threading.Event()
        self.active = None

    def sampler(self):
        if self.backend in registry.TUNERS:
            return registry.TUNERS[self.backend](self.space, self.goals, self.seed)
        return Builtin(space.grid(self.space) if self.backend == "grid" else space.sampled(self.space, self.seed))

    def cancel(self):
        self.stopped.set()
        flow = self.active
        if flow is not None:
            flow.cancel()

    def evaluate(self, row, resume):
        wd = self.path / row["directory"]
        changes = space.overrides(row["params"], self.steps)
        flow, items, cfg = designfile.prepare(self.design, str(wd), overrides=changes,
                                         resume=resume and (wd / "graph.json").is_file())
        self.active = flow
        try:
            if self.stopped.is_set():
                raise StepCancelled("tuning cancelled")
            designfile.run_items(flow, items, cfg)
            v = flow.verification()
            row.update(metrics=_metrics(flow, items), execution=v["execution"], verification=v["verification"])
            if verdict.exit_code(v):
                return dict(row, status="failed", reason=f'{v["execution"]}, verification {v["verification"]}')
            return goals.assess(row, self.goals)
        except KeyboardInterrupt:
            self.cancel()
            raise
        finally:
            self.active = None
            flow.close()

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
            return self._run(target, resume)

    def _run(self, target, resume):
        # Replay proposals through Flow's normal fingerprint and checkpoint checks.
        # Cached summary scores alone cannot establish that an RTL input is unchanged.
        rows = []
        report = dict(campaign=self.identity, trials=rows, status="running", winner=None)
        _write(target, report)
        try:
            sampler = self.sampler()
            report["backend"] = {"name": self.backend, "version": getattr(sampler, "version", None)}
            for i in range(1, self.limit + 1):
                if self.stopped.is_set():
                    raise StepCancelled("tuning cancelled")
                point = sampler.ask(i)
                if point is None:
                    break
                space.validate_point(self.space, point)
                row = dict(id=i, directory=f"trial-{i:04d}", params=point, status="running")
                rows.append(row)
                _write(target, report)
                try:
                    rows[-1] = self.evaluate(row, resume)
                except (BudgetExceeded, StepCancelled):
                    raise
                except StepFailed as exc:
                    rows[-1] = dict(row, status="failed", reason=str(exc))
                if self.stopped.is_set():
                    raise StepCancelled("tuning cancelled")
                sampler.tell(rows[-1])
                _write(target, report)
            report.update(goals.select(rows, self.goals), status="completed")
        except (KeyboardInterrupt, StepCancelled, BudgetExceeded) as exc:
            reason = str(exc) or "interrupted"
            report.update(status="budget" if isinstance(exc, BudgetExceeded) else "cancelled", reason=reason)
        except Exception as exc:
            report.update(status="error", reason=str(exc))
            raise
        finally:
            for row in rows:
                if row["status"] == "running":
                    row.update(status=report["status"], reason=report.get("reason", "stopped"))
            _write(target, report)
        return report


def command(design, search, workdir, resume=False):
    try:
        job = Campaign(design, read_spec(search), workdir)
        result = job.run(resume=resume)
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        print(f"sipath tune: {exc}", file=sys.stderr)
        return 2
    print(f'{result["status"]}, {len(result["trials"])} trials, winner {result["winner"]}')
    print(job.path / "tuning.json")
    if result["status"] != "completed":
        return 3
    return 0 if result["winner"] else 1
