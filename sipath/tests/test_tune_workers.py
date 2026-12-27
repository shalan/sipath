"""Tuning with several trials at once: any finishing order, lost workers, cancellation. No PDK or tools needed."""
from dataclasses import asdict
import contextlib
import io
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import time
from unittest.mock import patch

from sipath import __main__, designfile, registry, tune, tune_trial, tune_workers
from sipath.config import Config
from sipath.scheduler import Flow
from .test_tune import DESIGN, Fixture, search

STEPS = ("initial", "common", "place", "extract")


def prepare(design, wd, overrides, resume, config=None, body=None):
    """A flow of four stand-in steps. ``body(trial, step, ctx)`` runs in each."""
    from sipath import Design, demo
    from sipath.tests.common import sky130hd
    root, trial = Path(wd).parents[1], int(Path(wd).name[-4:])
    flow = Flow(Design("fake", "fake", str(root / "x.v"), "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), wd,
                demo.fake_factory(), validate_inputs=False, resume=resume, config=config or Config())

    def make(step):
        plain = demo.fake_step(delay=0)

        def run(ctx):
            if body:
                body(trial, step, ctx)
            plain(ctx)
        return run
    return flow, [(s, s, make(s), dict(step=s, **overrides.get(s, {}))) for s in STEPS], flow.config


class Killed(BaseException):
    pass


class Shuffled:
    """Stands in for ``tune_workers.Pool``. A worker does its work at once. Its answers arrive in a random order
    among those of the others. ``lose`` holds how often each trial's worker is lost, and before which step."""
    def __init__(self, seed=0, lose=None):
        self.random, self.lose = random.Random(seed), dict(lose or {})
        self.live, self.settled, self.most, self.threads, self.started = {}, set(), 0, set(), []
        self.failed = []

    def __call__(self, keep=()):
        return self

    def start(self, key, trial, config):
        early = [k for k in self.live if k < key and k not in self.settled]
        assert not early, f"trial {trial.row['id']} started before {early} settled what they share"
        assert not any(k < key for k in self.failed), "a trial started after an error that ends the study"
        assert trial.workdir not in [w for w, _ in self.live.values()], "two workers in one folder"
        said, number = [], trial.row["id"]
        times, step = self.lose.get(number, (0, None))
        self.lose[number] = times - 1, step
        self.settled.discard(key)
        self.threads.add(config.threads)
        self.started.append(number)
        original = designfile.run_items

        def run_items(flow, items, cfg, **options):
            if times > 0 and (stop := [i for i, item in enumerate(items) if item[0] == step]):
                if stop[0]:
                    original(flow, items[:stop[0]], cfg, **options)
                raise Killed
            return original(flow, items, cfg, **options)
        with patch.object(designfile, "run_items", run_items), contextlib.suppress(Killed):
            trial = tune_trial.Trial(**json.loads(json.dumps(asdict(trial))))
            tune_workers.work(trial, config, lambda flow: None, lambda **what: said.append(json.loads(json.dumps(what))))
        lost = not said or "settled" in said[-1]
        self.live[key] = trial.workdir, [*said, {"exit": -9 if lost else 0}]
        self.most = max(self.most, len(self.live))

    def next(self):
        assert self.live, "the study waits, but nothing runs"
        key = self.random.choice(sorted(self.live))
        answer = self.live[key][1].pop(0)
        if "settled" in answer:
            self.settled.add(key)
        self.failed += [key] * ("error" in answer)
        if "exit" in answer:
            del self.live[key]
        return key, answer

    def stop(self):
        self.live.clear()


class Trials(Fixture):
    def setUp(self):
        super().setUp()
        (self.root / "x.v").write_text("one")

    def job(self, spec=None, workers=1, threads=12, **config):
        return tune.Campaign(DESIGN, spec or search(), self.wd, config=Config(threads=threads, **config), workers=workers)

    @staticmethod
    def evidence(report):
        """What a study found, without how long it took and how it was run."""
        def clean(x):
            if isinstance(x, dict):
                return {k: clean(v) for k, v in x.items()
                        if k not in ("resources", "warnings", "completion") and not k.endswith(("seconds", "mem_peak_mb"))}
            return [clean(v) for v in x] if isinstance(x, list) else x
        return clean(json.loads(json.dumps(report)))


class OrderTests(Trials):
    def compare(self, spec, body=None, lose=None, seeds=4):
        with patch.object(designfile, "prepare", lambda *a, **k: prepare(*a, body=body, **k)):
            self.wd = self.root / "one"
            told = []
            job = self.job(spec)
            job.on_trial = lambda row: told.append(row["id"])
            one = job.run()
            self.assertEqual(told, [t["id"] for t in one["trials"]])
            for seed in range(seeds):
                pool = Shuffled(seed, lose)
                self.wd = self.root / f"several-{seed}"
                with self.subTest(seed=seed), patch.object(tune_workers, "Pool", pool):
                    again, job = [], self.job(spec, workers=3)
                    job.on_trial = lambda row: again.append(row["id"])
                    several = job.run()
                    self.assertGreater(pool.most, 1)
                    self.assertEqual(self.evidence(several), self.evidence(one))
                    self.assertEqual(again, told)
                    self.assertEqual(self.evidence(self.report()), self.evidence(one))
                    tune.check_completion(self.report())
                    # The same study again, one trial at a time.
                    self.assertEqual(self.evidence(self.job(spec).run(resume=True))["winner"], one["winner"])
        return one, several, pool

    def test_any_order_with_repeated_points_failures_and_lost_workers(self):
        def body(trial, step, ctx):
            if (trial, step) in ((1, "common"), (4, "extract")):
                raise RuntimeError("stand-in failure")
        spec = search(space={"place.density": [0.5, 0.6, 0.7, 0.8]}, max_trials=9, backend="random", seed=3)
        one, several, _ = self.compare(spec, body, lose={2: (1, "common"), 3: (2, "extract")})
        self.assertEqual({t["status"] for t in one["trials"]}, {"failed", "feasible"})
        self.assertTrue(any("reused_from" in t for t in one["trials"]))
        lost = [u["trial"] for u in several["resources"]["units"] if u.get("lost")]
        self.assertEqual(sorted(lost), [2, 3, 3])

    def test_any_order_in_a_staged_study(self):
        spec = search(space={"place.density": [0.5, 0.6, 0.7, 0.8]}, max_trials=8, backend="random", seed=1, batch_size=4,
                      stages=[dict(through="place", keep=2, objectives={"place.wns": "max"})])
        one, several, pool = self.compare(spec, lose={3: (1, "place")})
        self.assertIn("pruned", [t["status"] for t in one["trials"]])
        self.assertEqual({u["through"] for u in several["resources"]["units"]}, {"place", None})

    def test_a_retried_shared_step_is_not_waited_for(self):
        """Its result cannot be shared, so the next trial runs the step itself, as it would one at a time."""
        from sipath.scheduler import RetryWith

        def body(trial, step, ctx):
            if (trial, step) == (1, "common") and not ctx.params.get("seed"):
                raise RetryWith({"seed": 3}, reason="again")
        one, *_ = self.compare(search(max_trials=3), body)
        self.assertEqual([t.get("shared_steps") for t in one["trials"]], [[], ["initial"], ["initial", "common"]])

    def test_when_the_next_trial_can_start(self):
        """After the last step they share, or the first one that cannot be shared. At once when this one only borrows."""
        from sipath.scheduler import RetryWith

        def body(trial, step, ctx):
            ran.append(step)
            if step == retried and not ctx.params.get("seed"):
                raise RetryWith({"seed": 3}, reason="again")
        source = None
        with patch.object(designfile, "prepare", lambda *a, **k: prepare(*a, body=body, **k)):
            for i, (retried, expected, supplies, complete) in enumerate((
                    (None, ["initial", "common"], True, True), ("common", ["initial", "common", "common"], True, False),
                    ("initial", ["initial", "initial"], False, False), ("borrow", [], False, True)), 1):
                ran, told = [], []
                folder = self.wd / f"trial-{i:04d}"
                source = str(self.wd / "trial-0001") if retried == "borrow" else None
                trial = tune_trial.Trial(DESIGN, str(folder), {"place": {"density": 0.5}}, {"id": i}, source=source)
                with self.subTest(retried=retried):
                    tune_trial.measure(trial, settled=lambda: told.append((list(ran), trial.supplies, trial.complete)))
                    self.assertEqual(told, [(expected, supplies, complete)])

    def test_every_trial_borrows_from_the_one_that_ran_the_steps(self):
        _, several, _ = self.compare(search(max_trials=3), seeds=2)
        for study in ("one", "several-0", "several-1"):
            for trial in (2, 3):
                graph = json.loads((self.root / study / f"trial-{trial:04d}" / "graph.json").read_text())
                sources = [Path(a["forked_from"]).name for a in graph["attempts"] if a.get("forked_from")]
                self.assertEqual(sources, ["trial-0001:initial.0", "trial-0001:common.0"])

    def test_a_replaced_worker_keeps_the_finished_steps(self):
        ran = []
        self.compare(search(), lambda trial, step, ctx: ran.append((trial, step)), lose={1: (1, "extract")}, seeds=1)
        self.assertEqual([s for t, s in ran if t == 1], [*STEPS, *STEPS])  # once in each of the two studies

    def test_an_error_ends_the_study_in_its_turn(self):
        def body(trial, step, ctx):
            if trial == 1 and step == "extract":
                raise RuntimeError("stand-in failure")
        original = designfile.run_items

        def run_items(flow, items, cfg, **options):
            if "trial-0002" in flow.workdir:
                raise ValueError("no such tool")
            return original(flow, items, cfg, **options)
        with patch.object(designfile, "prepare", lambda *a, **k: prepare(*a, body=body, **k)):
            for seed in range(4):
                self.wd = self.root / f"error-{seed}"
                pool = Shuffled(seed)
                with patch.object(designfile, "run_items", run_items), patch.object(tune_workers, "Pool", pool), \
                        self.assertRaisesRegex(ValueError, "no such tool"):
                    self.job(search(max_trials=3), workers=2).run()
                report = self.report()
                self.assertEqual((report["status"], report["trials"][0]["status"]), ("error", "failed"))
                with patch.object(tune_workers, "Pool", Shuffled(seed)):
                    self.assertEqual(self.job(search(max_trials=3), workers=3).run(resume=True)["status"], "completed")

    def test_a_repeated_point_still_runs_before_a_later_error(self):
        """Trial 2 waits for trial 1, which fails. Meanwhile trial 3 has hit an error that ends the study."""
        def body(trial, step, ctx):
            if trial == 1 and step == "extract":
                raise RuntimeError("stand-in failure")
        original = designfile.run_items

        def run_items(flow, items, cfg, **options):
            if "trial-0003" in flow.workdir:
                raise ValueError("no such tool")
            return original(flow, items, cfg, **options)

        class Same(tune.Builtin):
            def __init__(self, *_):
                super().__init__(iter([{"place.density": d} for d in (0.5, 0.5, 0.7)]))
        with patch.object(designfile, "prepare", lambda *a, **k: prepare(*a, body=body, **k)), \
                patch.object(designfile, "run_items", run_items), patch.object(tune.Campaign, "sampler", Same):
            for seed in range(5):
                self.wd = self.root / f"repeated-{seed}"
                with self.subTest(seed=seed), patch.object(tune_workers, "Pool", Shuffled(seed)), \
                        self.assertRaisesRegex(ValueError, "no such tool"):
                    self.job(search(max_trials=3), workers=3).run()
                self.assertEqual([t["status"] for t in self.report()["trials"]][:2], ["failed", "feasible"])

    def test_a_waiting_repeated_point_may_supply_the_steps_after_an_edit(self):
        """Trial 3 repeats the point of trial 2, and trial 4 that of trial 1. After the edit trials 1 and 2 fail, so
        both run themselves. Trial 3 then runs shared steps that trial 4 takes from it, so trial 4 must not start
        while trial 3 waits: trial 3 has a graph from before the edit, or trial 2 has less to offer, or both."""
        class Points(tune.Builtin):
            def __init__(self, *_):
                super().__init__(iter([{"place.density": d} for d in (0.5, 0.7, 0.7, 0.5)]))

        def body(trial, step, ctx):
            if (trial, step) in faults[(self.root / "x.v").read_text()]:
                raise RuntimeError("stand-in failure")
        cases = {"own graph": ([(2, "extract")], [(1, "extract"), (2, "extract")], ["trial-0003"] * 2),
                 "less to offer": ([], [(1, "extract"), (2, "common")], ["trial-0002", "trial-0003"]),
                 "both": ([(2, "extract")], [(1, "extract"), (2, "common")], ["trial-0003"] * 2)}
        with patch.object(designfile, "prepare", lambda *a, **k: prepare(*a, body=body, **k)), \
                patch.object(tune.Campaign, "sampler", Points):
            for case, (before, after, sources) in cases.items():
                faults, one = {"one": before, "two": after}, None
                for seed in (None, 0, 1, 2):
                    self.wd = self.root / f"{case}-{seed}"
                    with self.subTest(case=case, seed=seed), patch.object(tune_workers, "Pool", Shuffled(seed)):
                        for text in ("one", "two"):
                            (self.root / "x.v").write_text(text)
                            job = self.job(search(max_trials=4), workers=1 if seed is None else 4)
                            report = self.evidence(job.run(resume=text == "two"))
                        one = one or report
                        self.assertEqual(report, one)
                        graph = json.loads((self.wd / "trial-0004" / "graph.json").read_text())
                        self.assertEqual([Path(a["forked_from"]).name.split(":")[0] for a in graph["attempts"]
                                          if a.get("forked_from")], sources)

    def test_a_worker_that_is_always_lost_ends_the_study(self):
        pool = Shuffled(lose={2: (9, "place")})
        with patch.object(designfile, "prepare", prepare), patch.object(tune_workers, "Pool", pool):
            with self.assertRaisesRegex(RuntimeError, r"trial 2: its worker ended 3 times .*exit -9.*Resume"):
                self.job(workers=2).run()
            self.assertEqual(pool.started, [1, 2, 2, 2])
            pool.lose.clear()
            self.assertEqual(self.job(workers=2).run(resume=True)["status"], "completed")

    def test_plugin_samplers_get_groups(self):
        class Sampler:
            def __init__(self, *_):
                self.points = iter((0.5, 0.7, 0.8, 0.5))

            def ask(self, i):
                log.append(f"ask {i}")
                return {"place.density": next(self.points)}

            def tell(self, row):
                log.append(f"tell {row['id']}")
        with patch.dict(registry.TUNERS, {"groups": Sampler}), patch.object(designfile, "prepare", prepare):
            for size, most, expected in ((None, 1, "ask 1,tell 1,ask 2,tell 2,ask 3,tell 3,ask 4,tell 4"),
                                         (2, 2, "ask 1,ask 2,tell 1,tell 2,ask 3,ask 4,tell 3,tell 4")):
                for workers in (1, 3):
                    log, pool = [], Shuffled()
                    self.wd = self.root / f"groups-{size}-{workers}"
                    with self.subTest(size=size, workers=workers), patch.object(tune_workers, "Pool", pool):
                        job = self.job(search(backend="groups", max_trials=4, **({"batch_size": size} if size else {})),
                                       workers=workers)
                        self.assertEqual(any("proposes one trial at a time" in w for w in job.warnings),
                                         workers > 1 and size is None)
                        job.run()
                        self.assertEqual(",".join(log), expected)
                        self.assertEqual(pool.most, most if workers > 1 else 0)


class ShareTests(Trials):
    def run_with(self, workers, resume=False, **config):
        pool = Shuffled()
        with patch.object(designfile, "prepare", prepare), patch.object(tune_workers, "Pool", pool):
            job = self.job(search(max_trials=3), workers=workers, **config)
            result = job.run(resume=resume)
        r = result["resources"]
        return (r["at_once"], r["threads"], r["cores"]), pool, job

    def test_a_study_keeps_its_threads_per_trial(self):
        share, pool, job = self.run_with(4)
        self.assertEqual((share, pool.threads, job.warnings), ((4, 3, 12), {3}, []))
        self.assertEqual(self.run_with(1, resume=True)[0], (1, 3, 12))
        share, pool, job = self.run_with(8, resume=True)
        self.assertEqual((share, pool.threads), ((4, 3, 12), {3}))
        self.assertIn("4 of 8 workers used", job.warnings[0])
        self.assertEqual(self.run_with(4, resume=True, threads=2)[0], (1, 2, 2))
        # An earlier version gave every trial all cores and kept no record of it.
        old = self.report()
        del old["resources"]
        (self.wd / "tuning.json").write_text(json.dumps(old))
        self.assertEqual(self.run_with(4, resume=True)[0], (1, 12, 12))

    def test_more_workers_than_cores_and_memory(self):
        share, _, job = self.run_with(5, threads=2, memory_gb=8)
        self.assertEqual((share, job._config.memory_gb), ((2, 1, 2), 4))
        self.assertIn("2 of 5 workers used", job.warnings[0])
        self.wd = self.root / "single"
        share, pool, job = self.run_with(1, memory_gb=8)
        self.assertEqual((share, pool.most, job._config), ((1, 12, 12), 0, job.config))

    def test_options(self):
        for bad in (0, -1, 1.5, True, "2"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "workers"):
                self.job(workers=bad)
        spec = self.root / "search.yaml"
        spec.write_text(json.dumps(search()))
        for value, code in (("x", 2), ("0", 2)):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(__main__.main(["tune", DESIGN, str(spec), str(self.wd), "--workers", value]), code)
            self.assertIn("workers", err.getvalue())
        self.assertFalse(self.wd.exists())
        pool = Shuffled()
        with patch.object(designfile, "prepare", prepare), patch.object(tune_workers, "Pool", pool), \
                patch.dict(os.environ, {"SIPATH_THREADS": "2"}), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(__main__.main(["tune", DESIGN, str(spec), str(self.wd), "--workers", "3"]), 0)
        self.assertEqual(pool.most, 2)
        self.assertEqual(err.getvalue().count("2 of 3 workers used"), 1)

    def test_mcp(self):
        from sipath.mcp_server import Server, ToolError
        server, pool = Server(emit=lambda note: None), Shuffled()
        args = dict(design="gcd8", spec=search(), workdir=str(self.wd), background=False)
        with self.assertRaisesRegex(ToolError, "workers"):
            server.start_tuning(**args, workers=0)
        with patch.object(designfile, "prepare", prepare), patch.object(tune_workers, "Pool", pool), \
                patch.dict(os.environ, {"SIPATH_THREADS": "4"}):
            self.assertEqual(server.start_tuning(**args, workers=2)["winner"], 1)
        self.assertEqual((pool.most, self.report()["resources"]["threads"]), (2, 2))


def tool(trial, step, ctx):
    """A native tool that runs while ``slow`` exists, if its trial is named there."""
    from sipath.tools import process
    root = Path(ctx.dir).parents[3]
    (root / f"worker-{trial}-{os.getpid()}").write_text(str(os.getsid(0)))
    if step == "place":
        code = ("import os, sys, time\nslow, beat = sys.argv[1:]\n"
                "def on():\n try: return open(slow).read()\n except OSError: return ''\n"
                f"while '{trial}' in on().split():\n open(beat, 'w').close(); time.sleep(0.02)")
        process.run([sys.executable, "-c", code, str(root / "slow"), str(root / f"beat-{trial}-{os.getpid()}")],
                    tracker=ctx.processes)


def worker():
    """What the workers of ProcessTests run instead of ``tune_workers.main`` alone."""
    original = Flow.cancel

    def cancel(flow):  # as with Docker: the step ends at once, and stopping its container takes longer
        original(flow)
        time.sleep(0.3)
        (Path(flow.workdir).parents[1] / f"stopped-{os.getpid()}").touch()
    with patch.object(designfile, "prepare", lambda *a, **k: prepare(*a, body=tool, **k)), \
            patch.object(Flow, "cancel", cancel):
        return tune_workers.main()


START = ("import sys; sys.path.insert(0, sys.argv.pop(1)); from sipath.tests import test_tune_workers as t; "
         "sys.exit(t.worker())")
STUDY = ("import sys; from pathlib import Path; from sipath import tune, tune_workers; "
         "from sipath.tests import test_tune_workers as t; tune_workers.START = t.START; "
         "job = t.Trials(); job.wd = Path(sys.argv[1]); "
         "print(job.job(t.search(max_trials=3), workers=3).run()['status'])")


class ProcessTests(Trials):
    """Real worker processes with a real native tool. The steps are stand-ins."""
    def setUp(self):
        super().setUp()
        patcher = patch.object(tune_workers, "START", START)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.release)
        self.spec = search(max_trials=3)
        with patch.object(designfile, "prepare", prepare):
            self.expected = self.evidence(self.job(self.spec).run())
        self.wd = self.root / "several"

    def release(self):
        with contextlib.suppress(FileNotFoundError):
            (self.root / "slow").unlink()

    def slow(self, *trials):
        (self.root / "slow").write_text(" ".join(map(str, trials)))

    def beating(self, *trials):
        """The process IDs of the workers whose tool runs now, by trial."""
        now = time.time()
        found = {int(p.name.split("-")[1]): int(p.name.split("-")[2]) for p in self.root.glob("beat-*")
                 if now - p.stat().st_mtime < 0.5}
        return found if set(trials) <= set(found) else None

    def until(self, what, limit=30):
        end = time.monotonic() + limit
        while not (result := what()):
            self.assertLess(time.monotonic(), end, "timed out")
            time.sleep(0.02)
        return result

    def begin(self, workers=3):
        """Run the study in a thread. Returns the job and a function that waits for its report."""
        from concurrent.futures import ThreadPoolExecutor
        job, pool = self.job(self.spec, workers=workers), ThreadPoolExecutor(1)
        self.addCleanup(pool.shutdown)
        self.addCleanup(job.cancel)
        future = pool.submit(job.run)
        return job, lambda: future.result(30)

    def test_same_result_from_separate_processes(self):
        self.slow(1, 2, 3)
        _, result = self.begin()
        workers = self.until(lambda: self.beating(1, 2, 3))
        self.release()
        self.assertEqual(self.evidence(result()), self.expected)
        self.assertEqual(len({*workers.values(), os.getpid()}), 4)
        for trial, pid in workers.items():  # a session each: Ctrl-C reaches only the study
            self.assertEqual((self.root / f"worker-{trial}-{pid}").read_text(), str(pid))

    def test_killed_worker_is_replaced_after_its_tool_ended(self):
        self.slow(2)
        job, result = self.begin()
        pid = self.until(lambda: self.beating(2))[2]
        lost, _ = job._pool.live[1]
        self.assertEqual(lost.pid, pid)
        os.kill(pid, signal.SIGKILL)
        self.until(lambda: lost.returncode is not None)
        time.sleep(1)
        self.assertEqual(self.beating(2), {2: pid})  # the tool goes on, and nobody else uses the folder
        self.assertIs(job._pool.live[1][0], lost)
        self.release()
        report = result()
        self.assertEqual(self.evidence(report), self.expected)
        self.assertEqual(len(list(self.root.glob("worker-2-*"))), 2)
        self.assertEqual([u["trial"] for u in report["resources"]["units"] if u.get("lost")], [2])

    def test_terminated_worker_stops_its_tool_and_is_replaced(self):
        self.slow(2)
        _, result = self.begin()
        pid = self.until(lambda: self.beating(2))[2]
        os.kill(pid, signal.SIGTERM)
        self.until(lambda: self.beating(2) not in (None, {2: pid}))  # the next worker's tool
        self.assertTrue((self.root / f"stopped-{pid}").exists())
        self.release()
        report = result()
        self.assertEqual(self.evidence(report), self.expected)
        self.assertEqual([u["trial"] for u in report["resources"]["units"] if u.get("lost")], [2])

    def test_cancel_stops_every_worker_and_resumes(self):
        self.slow(1, 2, 3)
        job, result = self.begin()
        workers = self.until(lambda: self.beating(1, 2, 3))
        job.cancel()
        report = result()
        for pid in workers.values():  # the study ends after its tools
            self.assertTrue((self.root / f"stopped-{pid}").exists())
        self.assertEqual([t["status"] for t in report["trials"]], ["cancelled"] * 3)
        self.assertIsNone(job._pool)
        self.release()
        self.assertEqual(self.evidence(self.job(self.spec, workers=2).run(resume=True)), self.expected)

    def test_workers_end_with_the_study_and_keep_its_lock_until_then(self):
        self.slow(1, 2, 3)
        study = subprocess.Popen([sys.executable, "-c", STUDY, str(self.wd)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(study.wait)
        self.addCleanup(study.kill)
        workers = self.until(lambda: self.beating(1, 2, 3))
        for pid in workers.values():
            os.kill(pid, signal.SIGSTOP)  # they cannot notice yet
        study.kill()
        study.wait()
        try:
            with self.assertRaisesRegex(ValueError, "active tuning job"):
                self.job(self.spec).run(resume=True)
        finally:
            for pid in workers.values():
                os.kill(pid, signal.SIGCONT)
        self.until(lambda: not self.beating())
        self.release()

        def resume():
            with contextlib.suppress(ValueError):
                return self.job(self.spec, workers=3).run(resume=True)
        self.assertEqual(self.evidence(self.until(resume)), self.expected)


class LeftoverTests(Trials):
    def test_containers_of_a_dead_process_are_stopped(self):
        from sipath.tools.openroad import session
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        here, runner = str(self.root / "run"), session.DockerRunner("img@sha256:" + "0" * 64)
        listed = [("a", gone.pid, here), ("b", gone.pid, here + "/place/0"), ("c", os.getpid(), here),
                  ("d", gone.pid, here + "2/place/0")]
        calls = []

        def run(cmd, **options):
            calls.append(cmd)
            text = "".join(f"{i} {pid} {folder}\n" for i, pid, folder in listed) if cmd[1] == "ps" else ""
            return subprocess.CompletedProcess(cmd, 0, text, "")
        with patch.object(session.subprocess, "run", run):
            runner.stop_left(here)
            self.assertEqual(calls[1:], [["docker", "kill", "a", "b"]])
            for missing in (FileNotFoundError("docker"), subprocess.TimeoutExpired("docker", 60)):
                with patch.object(session.subprocess, "run", side_effect=missing):
                    runner.stop_left(here)
        for cmd in (runner.command(here, "n"), runner.gui_command(here, "x.tcl")[0], runner.tool_command(here, ["klayout"])):
            labels = [b for a, b in zip(cmd, cmd[1:]) if a == "--label"]
            self.assertEqual(labels, [f"sipath.pid={os.getpid()}", f"sipath.dir={here}"])

    def test_worker_gets_the_same_trial_and_settings(self):
        config = Config(threads=3, budget_s=7)
        trial = tune_trial.Trial(DESIGN, str(self.wd), {"place": {"variants": [{"density": 0.5}]}}, {"id": 1}, source="s")
        pool = tune_workers.Pool()
        pool.command = lambda: [sys.executable, "-c", "print(input())"]
        pool.start(1, trial, config)
        sent = pool.next()[1]
        self.assertEqual(tune_trial.Trial(**sent["trial"]), trial)
        again = Config(**sent["config"])
        self.assertEqual((again, again._default_roles), (config, config._default_roles))
        self.assertTrue(config._default_roles)
        self.assertEqual(pool.next(), (1, {"exit": 0}))

    def test_every_ended_worker_is_cleared(self):
        with patch.object(tune_workers.DockerRunner, "stop_left") as stop:
            for code, expected in (("print('{\"row\": 1}')", [(1, {"row": 1}), (1, {"exit": 0})]),
                                   ("print('{\"row\": ', end=''); sys.exit(3)", [(1, {"exit": 3})])):
                pool = tune_workers.Pool()
                pool.command = lambda: [sys.executable, "-c", "import sys; " + code]
                pool.start(1, tune_trial.Trial(DESIGN, str(self.wd), {}, {"id": 1}), Config())
                self.assertEqual([pool.next() for _ in expected], expected)
                self.assertEqual(pool.live, {})
        self.assertEqual([c.args for c in stop.call_args_list], [(str(self.wd),)] * 2)

    def test_only_a_used_folder_is_searched(self):
        from sipath import Design, demo
        from sipath.tests.common import sky130hd
        found, factory = [], demo.fake_factory()
        runner = type("Runner", (), {"stop_left": lambda self, workdir: found.append(workdir)})()
        for expected in (0, 1):
            flow = Flow(Design("fake", "fake", str(self.root / "x.v"), "x.sdc", "macro", floorplan_def="x.def"),
                        sky130hd("/p"), str(self.wd), factory, runner=runner, validate_inputs=False, config=Config())
            (self.wd / "left").touch()
            flow.close()
            self.assertEqual(found, [str(self.wd)] * expected)

    def test_closed_run_is_free_while_a_tool_still_has_the_lock(self):
        flow, *_ = prepare(DESIGN, str(self.wd / "trial-0001"), {}, False)
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE, pass_fds=(flow._lock_fd,))
        self.addCleanup(child.wait)
        self.addCleanup(child.stdin.close)
        flow.close()
        prepare(DESIGN, str(self.wd / "trial-0001"), {}, True)[0].close()
