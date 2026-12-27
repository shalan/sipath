"""Run one bounded experiment, preserving each trial's ordinary SiPath graph."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sys
import threading
import time

from . import designfile, fingerprint, registry, report as run_report, tune_stages, tune_trial, tune_workers
from . import tune_goals as goals
from . import tune_space as space
from .report import write_snapshot as _write
from .scheduler import StepCancelled, StepFailed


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


COMPLETION_VERSION = 1
RETRIES = 2  # how often a trial starts again after its worker was lost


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
    def __init__(self, design, spec, workdir, *, config=None, workers=1):
        if type(workers) is not int or workers < 1:
            raise ValueError("workers must be a positive integer")
        self.config, self.workers = config, workers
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
        if workers > 1 and self.backend in registry.TUNERS and self.batch == 1:
            self.warnings.append(f"{self.backend} proposes one trial at a time, so only one runs at a time. "
                                 "Set batch_size in the tuning file to propose several.")
        self.identity = {"design": self.design, "spec": spec}
        self.identity["axes"] = list(self.space)
        self.identity["priorities"] = list(self.goals.directions)
        if self.stages:
            self.identity["stage_priorities"] = [list(s.goals.directions) for s in self.stages]
        json.dumps(self.identity, allow_nan=False)
        self.stopped = threading.Event()
        self.active = None
        self._pool = None  # the processes that measure trials, when several run at once
        self._config, self._resources = config, {}
        self._source = None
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
        flow, pool = self.active, self._pool
        if flow is not None:
            flow.cancel()
        if pool is not None:
            pool.cancel()

    def _opened(self, flow):
        self.active = flow
        if self.stopped.is_set():
            raise StepCancelled("tuning cancelled")

    def _trial(self, row, resume, stage, source):
        return tune_trial.Trial(self.design, str(self.path / row["directory"]),
                                space.overrides(row["params"], self.steps), row,
                                through=stage.through if stage else None, resume=resume, source=source)

    def evaluate(self, row, resume, *, stage=None):
        """Measure one trial through ``stage`` (None: to the end) and return its row. Its status stays "running"
        unless the trial failed by itself: ``_judge`` compares it with the goals."""
        trial = self._trial(row, resume, stage, self._source)
        try:
            tune_trial.measure(trial, config=self._config, opened=self._opened)
        except KeyboardInterrupt:
            self.stopped.set()
            raise
        finally:
            self.active = None
            if trial.supplies and not self.stopped.is_set():
                self._source = trial.workdir
        return trial.row

    def run(self, resume=False):
        import fcntl
        self.path.mkdir(parents=True, exist_ok=True)
        with (self.path / ".tune.lock").open("a") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError(f"{self.path} already has an active tuning job") from None
            target = self.path / "tuning.json"
            earlier = {}
            if resume:
                earlier = json.loads(target.read_text()) if target.is_file() else {}
                if earlier.get("campaign") != self.identity:
                    raise ValueError("resume needs the original design path and tuning specification")
            elif any(p.name != ".tune.lock" for p in self.path.iterdir()):
                raise ValueError("tuning needs an empty workdir or --resume")
            self._share_cores(earlier)
            if self._resources["at_once"] > 1:
                self._pool = tune_workers.Pool(keep=[lock.fileno()])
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

    def _share_cores(self, earlier):
        """Give each trial an equal part of the run's cores and memory. A study keeps the threads per trial that
        its ``earlier`` report names, on any number of workers: a large design's result may depend on them."""
        from .config import Config
        config = self.config or Config.load(**designfile.file_config(self.design))
        cores = int(config.threads)
        # A report without the number is from a version that gave every trial all cores.
        threads = (earlier.get("resources") or {}).get("threads", cores) if earlier else max(1, cores // self.workers)
        threads = min(threads, cores)
        at_once = min(self.workers, cores // threads)
        if at_once < self.workers:
            self.warnings.append(f"{at_once} of {self.workers} workers used: each trial takes {threads} of {cores} "
                                 "cores" + (". A study keeps the threads per trial it started with. Use a new "
                                            "directory to divide the cores again." if threads > 1 else "."))
        self._resources = dict(workers=self.workers, at_once=at_once, cores=cores, threads=threads)
        self._config = self.config
        if threads != cores or at_once > 1:
            self._config = config.replace(threads=threads, memory_gb=config.memory_gb / at_once)

    def _check_stop(self):
        if self.stopped.is_set():
            raise StepCancelled("tuning cancelled")

    def _propose(self, sampler, rows, size):
        """Ask for the next ``size`` points and add a row for each to ``rows``."""
        batch = []
        for _ in range(min(size, self.limit - len(rows))):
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
        return batch

    def _reused(self, row, stage):
        """The row with the measurements of an earlier trial at the same point, or None."""
        known = self._observations.get(self._key(row, stage))
        if known is None:
            return None
        origin, evidence = known
        result = dict(row, **copy.deepcopy(evidence), reused_from=origin)
        if not result.get("shared_steps"):
            result["sharing_skipped"] = f"reused measurements from trial {origin}"
        return result

    def _measure(self, row, resume, stage):
        """The row with its measurements: an earlier trial's at the same point, or its own."""
        if (known := self._reused(row, stage)) is not None:
            return known
        try:
            # A promoted trial reopens its own graph. Resume the entire
            # prefix so normal input and checkpoint validation applies.
            return self.evaluate(row, resume, **({"stage": stage} if stage else {}))
        except StepCancelled:  # also a StepFailed: it ends the study, not the trial
            raise
        except StepFailed as exc:
            # A budget too: this scheduler invocation belongs to one candidate.
            return tune_trial.failed(row, exc)

    def _results(self, rows, resume, stage, save):
        """Each of ``rows`` with its measured copy, in trial order. The caller judges one before it asks for the
        next, so the order in which trials finish decides nothing."""
        def begin(row):
            row.update(status="running", through=stage.through if stage else None)
            save()

        if self._pool is not None:
            yield from self._at_once(rows, resume, stage, begin)
            return
        for row in rows:
            self._check_stop()
            begin(row)
            yield row, self._measure(dict(row) if stage else row, resume, stage)

    def _at_once(self, rows, resume, stage, begin):
        """The same with several trials running. What a trial depends on stays as it is one at a time: it starts
        when every earlier one has settled which steps they can share, and takes them from the trial that would
        have supplied them. A repeated point waits for the trial that measures it."""
        trials, done, turn = {}, {}, 0  # position -> its Trial; -> its measured row, or the error that ends the study
        running, answers, lost = {}, {}, {}

        def start(i, again=False):
            source = next((trials[j].workdir for j in range(i - 1, -1, -1) if j in trials and trials[j].supplies),
                          self._source)
            trials[i] = self._trial(dict(rows[i]), resume or again, stage, source)
            running[i] = time.time()
            self._pool.start(i, trials[i], self._config)

        def adds_nothing(i):
            """Row ``i`` waits for the trial it repeats, and may yet have to run itself. The next ones need not wait
            for that if it would then find every shared step in its source: it has no steps of its own to offer."""
            if resume and (self.path / rows[i]["directory"] / "graph.json").is_file():
                return False
            earlier = [t for j, t in sorted(trials.items()) if j < i]
            suppliers = [t for t in earlier if t.supplies]
            return suppliers[-1].complete if suppliers else any(t.complete for t in earlier)

        while turn < len(rows):
            first = {}  # point -> the first trial that still has to be judged
            for i in range(turn, len(rows)):
                twin = first.setdefault(space.point_key(rows[i]["params"]), i)
                if i in done:
                    continue
                if i not in trials and (known := self._reused(rows[i], stage)) is not None:
                    begin(rows[i])
                    done[i] = known
                    continue
                if i not in trials and twin == i:
                    if len(running) < self._resources["at_once"] and not any(
                            isinstance(done.get(j), Exception) for j in range(turn, i)):  # it ends the study first
                        begin(rows[i])
                        start(i)
                    break
                if not (trials[i].settled if i in trials else adds_nothing(i)):
                    break
            if turn in done:
                result = done[turn]
                if isinstance(result, Exception):
                    raise result
                yield rows[turn], result
                turn += 1
                continue
            i, answer = self._pool.next()
            self._check_stop()
            if "settled" in answer:
                trials[i].settled, trials[i].supplies, trials[i].complete = True, answer["settled"], answer["complete"]
            elif "exit" not in answer:
                answers[i] = answer
            elif i in answers:
                done[i] = self._result(answers[i])
                trials[i].supplies = answers[i].get("supplies", False)
                self._account(rows[i], stage, running.pop(i))
            else:
                lost[i] = lost.get(i, 0) + 1
                self._account(rows[i], stage, running.pop(i), lost=True)
                if lost[i] > RETRIES:
                    done[i] = RuntimeError(f"trial {rows[i]['id']}: its worker ended {lost[i]} times without a result "
                                           f"(exit {answer['exit']}). Resume the study to try again")
                else:
                    start(i, again=True)
        self._source = next((t.workdir for _, t in sorted(trials.items(), reverse=True) if t.supplies), self._source)

    def _account(self, row, stage, started, lost=False):
        now = time.time()
        self._resources.setdefault("units", []).append(dict(
            trial=row["id"], through=stage.through if stage else None, started=round(started - self._started, 1),
            seconds=round(now - started, 1), **({"lost": True} if lost else {})))

    @staticmethod
    def _result(answer):
        if "row" in answer:
            return answer["row"]
        if "cancelled" in answer:
            return StepCancelled(answer["cancelled"])
        kind, text = answer["error"]
        return {"ValueError": ValueError, "TypeError": TypeError}.get(kind, RuntimeError)(text)

    @staticmethod
    def _key(row, stage):
        return stage.through if stage else None, space.point_key(row["params"])

    def _judge(self, row, stage):
        """Compare a measured row with the goals. The trials judged before it matter: call this in trial order."""
        # Steps record some metrics only when they apply (diodes a repair added). A name that an
        # earlier trial measured is valid: a later trial without it is rejected on its own.
        names = self._names.setdefault(stage.through if stage else None, set())
        names.update(row.get("metrics", {}))
        if row["status"] == "running":
            objective = stage.goals if stage else self.goals
            goals.check_names(names, objective)
            row = goals.assess(row, objective)
        key = self._key(row, stage)
        if key not in self._observations and row["status"] in ("feasible", "ineligible"):
            fields = ("directory", "metrics", "execution", "verification", "scope", "status", "reason", "shared_steps")
            evidence = {k: row[k] for k in fields if k in row}
            self._observations[key] = (row["id"], copy.deepcopy(evidence))
        return row

    def _batch(self, batch, resume, save, finish):
        candidates = batch
        for stage in [*self.stages, None]:
            measured = []
            for row, result in self._results(candidates, resume, stage, save):
                # Keep stage-local evidence on failure as well as success.
                result = self._judge(result, stage)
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
                    result = dict(result)
                    row.clear()
                    row.update(result)
                row.pop("through", None)
                save()
                self._check_stop()
                if not self.stages:
                    finish(row)
            if stage:
                stage.promote(measured)
                for row, result in zip(candidates, measured):
                    row.update(result)
                    row.pop("through", None)
                candidates = [r for r in candidates if r["status"] == "promoted"]
                save()
                resume = True
        if self.stages:
            for row in batch:
                finish(row)

    def _run(self, target, resume):
        # Replay proposals through Flow's normal fingerprint and checkpoint checks.
        # Cached summary scores alone cannot establish that an RTL input is unchanged.
        self._source = None  # the directory of the trial that supplies the shared steps
        self._observations = {}
        self._started = time.time()
        self._names = {}  # endpoint -> metric names recorded by any trial so far
        rows = []
        report = dict(campaign=self.identity, trials=rows, status="running", winner=None, warnings=self.warnings,
                      resources=self._resources,
                      design_digest=fingerprint.digest(designfile.read_file(self.design)))
        _write(target, report)
        try:
            sampler = self.sampler()
            report["backend"] = {"name": self.backend, "version": getattr(sampler, "version", None)}
            def save():
                _write(target, report)
                if self.on_update:
                    self.on_update(rows)

            def finish(row):
                sampler.tell(row)
                if self.on_trial:
                    self.on_trial(row)

            # A sampler that ignores results can propose everything at once, so that no worker waits for a group.
            size = self.limit if self._pool and not self.stages and isinstance(sampler, Builtin) else self.batch
            while len(rows) < self.limit:
                batch = self._propose(sampler, rows, size)
                if not batch:
                    break
                self._batch(batch, resume, save, finish)
                save()
                if len(batch) < size:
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
            if self._pool is not None:
                self._pool.stop()
                self._pool = None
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


def _progress(job):
    seen, warned = {}, []

    def update(rows):
        for warning in job.warnings[len(warned):]:
            print(f"sipath tune: warning: {warning}", file=sys.stderr)
            warned.append(warning)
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


def command(design, search, workdir, resume=False, config_path=None, workers=1):
    from .config import Config
    try:
        if not os.path.isfile(design):
            example = Path(__file__).parent / "examples" / f"{design}.yaml"
            if not example.is_file():
                raise ValueError(f"unknown design file or example {design!r}")
            design = str(example)
        config = Config.load(config_path, **designfile.file_config(design))
        job = Campaign(design, read_spec(search), workdir, config=config, workers=workers)
        job.on_update = _progress(job)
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
