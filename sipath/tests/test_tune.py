"""No PDK required. Exercise the campaign boundary with instrumented flows."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from sipath import __main__, designfile, tune, tune_trial
from sipath.scheduler import BudgetExceeded, StepFailed

DESIGN = str(Path(__file__).resolve().parents[1] / "examples/gcd8.yaml")


def search(**extra):
    return {"space": {"place.density": [0.5, 0.7, 0.8]}, "max_trials": 2,
            "objectives": {"extract.wns": "max"}, **extra}


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.wd = self.root / "study"

    def job(self, spec=None):
        return tune.Campaign(DESIGN, spec or search(), self.wd)

    def report(self):
        return json.loads((self.wd / "tuning.json").read_text())

    def simulate(self, measure):
        def evaluate(row, resume):
            row["metrics"] = measure(row["params"]["place.density"])
            return tune.goals.assess(row, job.goals)
        job = self.job()
        job.evaluate = evaluate
        return job


class CampaignTests(Fixture):
    def test_initial_trials_replay_and_grid_budget(self):
        import copy
        first = {"source": "experiment-1", "params": {"place.density": 0.8}}
        spec = search(max_trials=3, initial_trials=[first])
        original = copy.deepcopy(spec)
        for resume in (False, True):
            job = self.job(spec)
            seen = []

            def evaluate(row, replay):
                seen.append(row["params"]["place.density"])
                return dict(row, metrics={"extract.wns": -len(seen)}, status="feasible")
            job.evaluate = evaluate
            result = job.run(resume=resume)
            self.assertEqual(seen, [0.8, 0.5, 0.7])
            self.assertEqual(result["trials"][0]["initial_source"], first["source"])
            self.assertNotIn("initial_source", result["trials"][1])
            self.assertEqual(spec, original)
        with self.assertRaisesRegex(ValueError, "original"):
            self.job(search(initial_trials=[dict(first, source="another")])).run(resume=True)
        self.assertEqual(self.job(search(backend="random", initial_trials=[first])).sampler().ask(1),
                         first["params"])

    def test_resume_republishes_an_unversioned_completion_record(self):
        job = self.simulate(lambda density: {"extract.wns": density})
        job.run()
        old = self.report()
        self.assertEqual(old.pop("completion_version"), 1)
        (self.wd / "tuning.json").write_text(json.dumps(old))
        job.run(resume=True)
        replay = self.report()
        self.assertEqual(replay["completion_version"], 1)
        self.assertEqual(replay["completion"], old["completion"])
        self.assertEqual(replay["winner"], old["winner"])

    def test_grid_exhaustion_counts_the_seed_once_on_resume(self):
        seed = {"source": "old-run", "params": {"place.density": 0.8}}
        for resume in (False, True):
            job = self.job(search(max_trials=9, initial_trials=[seed]))
            job.evaluate = lambda r, replay: dict(r, status="feasible", metrics={"extract.wns": 0})
            result = job.run(resume)
            saved = self.report()
            self.assertEqual(saved["completion"], tune.completion(result))
            self.assertEqual(saved["completion"]["attempted"], 3)
            self.assertEqual(saved["completion"]["reason"], "exhausted")

    def test_initial_trials_reject_bad_or_duplicate_params(self):
        point = dict(source="x", params={"place.density": 0.5})
        for seeds in (None, {}, [point, point], [point] * 3, [dict(point, metrics={})],
                      [dict(point, source="")], [dict(point, source="x\n")],
                      [dict(point, params={})], [dict(point, params={"place.density": True})],
                      [dict(point, params={"place.density": 0.1})], [dict(point, params={"signoff.require": []})]):
            with self.subTest(seeds=seeds), self.assertRaisesRegex(ValueError, "initial_trials"):
                self.job(search(initial_trials=seeds))
        self.assertFalse(self.wd.exists())

    def test_command_and_scheduler(self):
        spec = self.root / "space.yaml"
        spec.write_text(json.dumps(search()))
        flow = Mock()
        flow.verification.return_value = dict(execution="completed", verification="passed")
        flow.result.side_effect = [Mock(metrics={"wns": 1}), Mock(metrics={"wns": 2})]
        with patch.object(designfile, "prepare", return_value=(flow, [("extract",)], flow.config)) as prep, \
                patch.object(designfile, "run_items") as run, contextlib.redirect_stdout(io.StringIO()):
            rc = __main__.main(["tune", DESIGN, str(spec), str(self.wd)])
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(flow.close.call_count, 2)
        self.assertEqual(self.report()["winner"], 2)
        self.assertEqual([c.kwargs["overrides"]["place"]["variants"][0]["density"]
                          for c in prep.call_args_list], [0.5, 0.7])
        self.assertNotEqual(prep.call_args_list[0].args[1], prep.call_args_list[1].args[1])

    def test_timing_is_what_the_step_measured(self):
        from types import SimpleNamespace as NS
        def measured(step, metrics, **outputs):
            attempt = NS(step=step, metrics=metrics, outputs=outputs)
            return tune_trial.metrics(Mock(result=Mock(return_value=attempt)), [(step,)])
        estimate = {"parasitics": "placement", "wns": 0.2, "tns": 0.0, "whs": 0.3, "wns_ss": 0.2, "wns_ff": 0.9, "drc": 0}
        sta = {"sta_wns_ss": -0.05, "sta_wns_tt": 0.4, "sta_tns_ss": -0.3, "sta_tns_tt": 0.0,
               "sta_whs_ss": 0.4, "sta_whs_tt": 0.1}
        kept = {"signoff.drc": 0}
        # signoff: the worst corner STA measured, also under a corner's own name
        got = measured("signoff", {**estimate, **sta}, check_only="signoff")
        self.assertEqual(got, {**kept, **{f"signoff.{k}": v for k, v in sta.items()}, "signoff.wns": -0.05,
                               "signoff.tns": -0.3, "signoff.whs": 0.1, "signoff.wns_ss": -0.05})
        # STA without a finite slack is no measurement, and not the estimate either
        got = measured("signoff", {**estimate, "sta_wns_ss": None}, check_only="signoff")
        self.assertEqual(got, {**kept, "signoff.sta_wns_ss": None, "signoff.wns": None})
        # a step that only reads the layout and has no STA
        self.assertEqual(measured("signoff", estimate, check_only="signoff"), kept)
        self.assertEqual(measured("views", estimate), {"views.drc": 0})
        # these are the steps' own timing: a changed layout, extracted wires, the ppa summary
        for step, metrics, outputs in (("place", estimate, {}), ("extract", {**estimate, "parasitics": "rcx"}, {}),
                                       ("ppa", estimate, {"ppa": {}}), ("ppa", {**estimate, "parasitics": "rcx"}, {})):
            with self.subTest(step=step, parasitics=metrics["parasitics"]):
                self.assertEqual(measured(step, metrics, **outputs)[f"{step}.wns"], 0.2)

    def test_signoff_objective_ranks_the_measured_slack(self):
        from types import SimpleNamespace as NS
        rows = []
        goal = tune.goals.parse({"objectives": {"signoff.wns": "max"}, "constraints": {"signoff.wns": {"min": 0}}},
                                {"signoff": {}})
        # gcd8 at densities 0.55, 0.65 and 0.75, then a layout that misses setup: (estimate, slow corner)
        for i, (estimate, slack) in enumerate(((4.035, 3.854), (4.458, 4.323), (4.467, 4.288), (0.204, -0.054)), 1):
            attempt = NS(step="signoff", outputs={"check_only": "signoff"}, metrics={
                "parasitics": "placement", "wns": estimate, "sta_wns_ss": slack, "sta_wns_tt": slack + 2})
            metrics = tune_trial.metrics(Mock(result=Mock(return_value=attempt)), [("signoff",)])
            rows.append(tune.goals.assess({"id": i, "metrics": metrics}, goal))
        self.assertEqual(tune.goals.select(rows, goal), {"winner": 2, "pareto": [2]})
        self.assertEqual(rows[3]["reason"], "signoff.wns=-0.054 violates min 0")

    def test_repeated_repair_reports_its_last_pass(self):
        from types import SimpleNamespace as NS
        from sipath.scheduler import Flow
        def measured(steps, items):
            head = None
            for step, slew in steps:
                head = NS(step=step, metrics={"drv_slew": slew}, parent=head)
            flow = NS(head=head)
            flow.result = lambda step=None: Flow.result(flow, step)
            return tune_trial.metrics(flow, [(name, name.removesuffix("_2"), None, {}) for name in items])
        chain = [("place", 9), ("route_repair", 6), ("route_repair_2", 13), ("route_repair_3", 0), ("extract", 0)]
        self.assertEqual(measured(chain, ["place", "route_repair", "extract"]),
                         {"place.drv_slew": 9, "route_repair.drv_slew": 0, "extract.drv_slew": 0})
        # a design's own step of that name keeps its measurements apart
        self.assertEqual(measured(chain[:3], ["place", "route_repair", "route_repair_2"]),
                         {"place.drv_slew": 9, "route_repair.drv_slew": 6, "route_repair_2.drv_slew": 13})

    def test_failure_and_missing_metrics_are_ineligible(self):
        def run(density):
            if density == 0.5:
                raise StepFailed("routing")
            return {}
        job = self.simulate(run)
        self.assertIsNone(job.run()["winner"])
        self.assertEqual([t["status"] for t in self.report()["trials"]], ["failed", "ineligible"])

    def test_failed_verification_never_wins(self):
        flow = Mock()
        flow.verification.return_value = dict(execution="completed", verification="failed")
        flow.result.return_value.metrics = {"wns": 2}
        with patch.object(designfile, "prepare", return_value=(flow, [("extract",)], flow.config)), \
                patch.object(designfile, "run_items"):
            self.assertIsNone(self.job().run()["winner"])
        self.assertEqual(self.report()["trials"][0]["verification"], "failed")

    def test_resume_revalidates_through_scheduler(self):
        job = self.job()
        with patch.object(job, "evaluate", side_effect=BudgetExceeded("stop")):
            stopped = job.run()
            self.assertEqual(stopped["status"], "completed")
            self.assertIsNone(stopped["winner"])
            self.assertEqual([r["execution"] for r in stopped["trials"]], ["budget", "budget"])
        with self.assertRaisesRegex(ValueError, "empty"):
            self.job().run()
        with self.assertRaisesRegex(ValueError, "original"):
            self.job(search(max_trials=3)).run(resume=True)
        job = self.simulate(lambda d: {"extract.wns": -d})
        self.assertEqual(job.run(resume=True)["winner"], 1)
        job = self.simulate(lambda d: {"extract.wns": d})
        self.assertEqual(job.run(resume=True)["winner"], 2)

    def test_budget_is_local_to_one_trial_even_in_a_stage(self):
        for stages in ([], [{"through": "place", "objectives": {"place.wns": "max"}, "keep": 2}]):
            self.wd = self.root / f"trial-{len(stages)}"
            job = self.job(search(max_trials=3, stages=stages))
            def evaluate(row, resume, stage=None):
                if row["id"] == 2:
                    raise BudgetExceeded("budget_s expired")
                return dict(row, status="feasible", metrics={"place.wns": 0, "extract.wns": -row["id"]})
            job.evaluate = evaluate
            for resume in (False, True):
                report = job.run(resume=resume)
                self.assertEqual(report["winner"], 1)
                self.assertEqual([r["status"] for r in report["trials"]], ["feasible", "failed", "feasible"])
                self.assertIn("budget_s", report["trials"][1]["reason"])

    def test_replay_progress_is_not_the_published_report(self):
        self.simulate(lambda d: {"extract.wns": d}).run()
        target = self.wd / "tuning.json"
        replay = self.wd / "tuning.replay.json"
        previous = target.read_bytes()
        job = self.job()
        with patch.object(job, "evaluate", side_effect=FileNotFoundError("no OpenROAD")):
            with self.assertRaisesRegex(FileNotFoundError, "OpenROAD"):
                job.run(resume=True)
        self.assertEqual(json.loads(replay.read_text())["status"], "error")
        self.assertNotIn("completion", json.loads(replay.read_text()))
        self.assertNotIn("completion_version", json.loads(replay.read_text()))
        self.assertEqual(target.read_bytes(), previous)
        job.cancel()
        self.assertEqual(job.run(resume=True)["status"], "cancelled")
        self.assertEqual(target.read_bytes(), previous)
        self.assertEqual(json.loads(replay.read_text())["status"], "cancelled")
        self.simulate(lambda d: {"extract.wns": -d}).run(resume=True)
        self.assertFalse(replay.exists())
        self.assertEqual(self.report()["winner"], 1)

    def test_cancel_and_ownership(self):
        def run(density):
            with self.assertRaisesRegex(ValueError, "active"):
                self.job().run(resume=True)
            job.cancel()
            return {"extract.wns": density}
        job = self.simulate(run)
        result = job.run()
        self.assertEqual(result["status"], "cancelled")
        self.assertIsNone(result["winner"])
        self.assertEqual(len(result["trials"]), 1)

    def test_reject_unsafe_parameters_and_bad_limits(self):
        for name in ("place.missing", "signoff.require", "synth.equiv", "absent.seed", "place.analysis_corners"):
            with self.subTest(name), self.assertRaises(ValueError):
                self.job(search(space={name: [True]}))
        for n in (0, True, -2, 0.6):
            with self.assertRaisesRegex(ValueError, "max_trials"):
                self.job(search(max_trials=n))
        self.assertFalse(self.wd.exists())

    def test_policy_is_fixed_even_for_step_aliases(self):
        for step, knob, value in (("macros", "placer_budget", "time"), ("macros", "placer_seconds", 40),
                                  ("route_repair", "antenna_repair", False),
                                  ("route_digital", "antenna_repair", False)):
            for name in (step, "alternative"):
                with self.subTest(step=step, knob=knob, name=name), self.assertRaisesRegex(ValueError, "not a tunable"):
                    tune.space.parse({name + "." + knob: [value]}, {name: {"fn": step}})
        steps = {"route": {"fn": "route_digital", "variants": [{"antenna_repair": True}]}}
        point = next(tune.space.grid(tune.space.parse({"route.antenna_rounds": [2]}, steps)))
        applied = tune.space.overrides(point, steps)
        self.assertEqual(applied["route"]["variants"], [{"antenna_repair": True, "antenna_rounds": 2}])

    def test_no_silent_duplicate_keys(self):
        file = self.root / "spec.yaml"
        file.write_text("space:\n  place.seed: [1]\n  place.seed: [2]\n")
        with self.assertRaisesRegex(ValueError, "unique"):
            tune.read_spec(file)


class SpaceTests(Fixture):
    def test_precision_and_order(self):
        j = self.job(search(space={"place.density": {"low": 0.5, "high": 0.7, "step": 0.1},
                                   "place.timing_driven": [True, False]}))
        self.assertEqual(list(tune.space.grid(j.space)),
                         [{"place.density": d, "place.timing_driven": t}
                          for d in (0.5, 0.6, 0.7) for t in (True, False)])

    def test_lazy_and_seeded(self):
        job = self.job(search(space={"place.seed": {"low": 1, "high": 10**12}}))
        self.assertEqual(next(tune.space.grid(job.space)), {"place.seed": 1})
        j = self.job(search(backend="random", space={"place.density": {"low": 0.4, "high": 0.9}}))
        def draws(seed):
            sampler = tune.space.sampled(j.space, seed)
            return [next(sampler)["place.density"] for _ in range(10)]
        self.assertEqual(draws(42), draws(42))
        self.assertNotEqual(draws(42), draws(43))
        self.assertTrue(all(0.4 <= v <= 0.9 for v in draws(42)))

    def test_invalid_ranges(self):
        for key, spec in [
            ("place.density", {"low": 0.1, "high": 0.8}),
            ("place.density", {"low": 0.5, "high": 0.8, "step": 0.2}),
            ("place.density", {"low": 0.3, "high": 1.1, "step": 0.2}),
            ("place.density", {"low": 0.3, "high": float("nan"), "step": 0.2}),
            ("place.seed", {"low": 1, "high": 4, "step": 1.5}),
            ("place.seed", {"low": 4, "high": 1}),
            ("place.seed", {"low": 1, "high": 4, "step": 0}),
            ("place.seed", [True]), ("place.seed", [1, 1]), ("place.seed", []),
            ("place.timing_driven", {"low": 1, "high": 4})
        ]:
            with self.subTest(key=key, spec=spec), self.assertRaises(ValueError):
                self.job(search(space={key: spec}))
        with self.assertRaisesRegex(ValueError, "overrides"):
            self.job(search(space={"synth.abc": ["delay"], "synth.abc_sweep": ["auto"]}))

    def test_preserve_baseline(self):
        base = {"place": {"variants": [{"seed": 3, "density": 0.6}]}}
        changed = tune.space.overrides({"place.density": 0.5}, base)
        self.assertEqual(changed["place"]["variants"], [{"seed": 3, "density": 0.5}])
        self.assertEqual(base["place"]["variants"][0]["density"], 0.6)


class ObjectiveTests(Fixture):
    spec = search(objectives={"extract.wns": "max", "place.hpwl_um": "min"},
                  constraints={"extract.wns": {"min": 0}, "cts.wns": {"min": 0, "max": 5}})

    def test_constraints_and_partial_order(self):
        goal = self.job(self.spec).goals
        def trial(i, slack, wire, clock=0):
            row = dict(id=i, metrics={"extract.wns": slack, "place.hpwl_um": wire, "cts.wns": clock})
            return tune.goals.assess(row, goal)
        rows = [trial(1, 1, 20), trial(2, 0, 10), trial(3, 1, 21), trial(4, 3, 1, 6),
                trial(5, -1, 4), trial(6, 1, 20, 5), trial(7, 8, float("inf")), trial(8, 2, 4, None)]
        self.assertIn("violates max", rows[3]["reason"])
        self.assertEqual(tune.goals.select(rows[::-1], goal), {"winner": 1, "pareto": [1, 6, 2]})
        self.assertEqual(tune.goals.select(rows[6:], goal), {"winner": None, "pareto": []})
        reversed_goals = self.job(dict(self.spec, objectives={"place.hpwl_um": "min", "extract.wns": "max"}))
        self.assertEqual(tune.goals.select(rows, reversed_goals.goals)["winner"], 2)

    def test_bad_goals(self):
        for limits in ({"min": True}, {"max": float("nan")}, {"min": 2, "max": 1}, {}, {"gt": 0}):
            with self.assertRaises(ValueError):
                self.job(search(constraints={"extract.wns": limits}))
        for obj in ({}, {"absent.metric": "min"}, {"place.wns": "better"}):
            with self.assertRaises(ValueError):
                self.job(search(objectives=obj))

    def test_priority_change_rejects_resume(self):
        job = self.job(self.spec)
        job.cancel()
        job.run()
        spec = dict(self.spec, objectives=dict(reversed(list(self.spec["objectives"].items()))))
        with self.assertRaisesRegex(ValueError, "original"):
            self.job(spec).run(resume=True)


class BackendTests(Fixture):
    def test_missing_optuna_plugin(self):
        with patch.dict(tune.registry.TUNERS, clear=True), patch.object(tune.registry, "load_entry_points"):
            with self.assertRaisesRegex(ValueError, "install ./plugins/optuna"):
                self.job(search(backend="optuna"))

    def test_reject_out_of_domain_proposals(self):
        job = self.job()
        for point in ({"place.density": 0.91}, {"signoff.require": []}, {}):
            with self.assertRaises(ValueError):
                tune.space.validate_point(job.space, point)


class StageTests(Fixture):
    spec = search(max_trials=3, stages=[{"through": "place", "objectives": {"place.wns": "max"}, "keep": 2},
                                        {"through": "extract", "objectives": {"extract.wns": "max"}, "keep": 1}])

    def test_checkpoint_promotion_and_replay(self):
        from sipath import Design, Flow, demo
        from sipath.tests.common import sky130hd
        def prepare(design, wd, overrides, resume):
            d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
            flow = Flow(d, sky130hd("/p"), wd, demo.fake_factory(), validate_inputs=False, resume=resume)
            items = [(s, s, demo.fake_step(delay=0), dict(step=s, **overrides.get(s, {})))
                     for s in ("place", "extract", "last")]
            return flow, items, flow.config
        with patch.object(designfile, "prepare", side_effect=prepare):
            result = self.job(self.spec).run()
            self.assertIsNotNone(result["winner"])
            trial_dirs = [self.wd / row["directory"] for row in result["trials"]]
            def attempts():
                return [[(a["step"], a["finished_at"]) for a in json.loads((wd / "graph.json").read_text())["attempts"]]
                        for wd in trial_dirs]
            before = attempts()
            self.assertEqual(sorted(len(v) for v in before), [1, 2, 3])
            self.assertEqual(self.job(self.spec).run(resume=True)["winner"], result["winner"])
            self.assertEqual(attempts(), before)
        self.assertEqual(sum(r["status"] == "pruned" for r in result["trials"]), 2)
        for row in result["trials"]:
            if row["status"] == "pruned":
                self.assertNotIn("metrics", row)
                self.assertTrue(row["stages"][-1]["reason"])

    def staged_flow(self, broken):
        """A real scheduler with fake steps. ``broken`` maps (trial, step) to what stops that attempt."""
        from sipath import Design, Flow, demo
        from sipath.tests.common import sky130hd
        base = demo.fake_step(delay=0)

        def step(name):
            def fn(ctx):
                trial = int(Path(self.flow.workdir).name[-1])
                how = broken.get((trial, name))
                if how == "cancel":
                    self.study.cancel()
                if how == "budget":
                    self.flow._budget_stopped.add(f"{name}.0")
                if how:
                    raise RuntimeError("the tool stopped")
                base(ctx)
                if name == "place":
                    ctx.metrics["wns"] = float(10 - trial)  # trial 1 leads at the stage
                if name == "extract":
                    ctx.metrics["wns"] = float(trial)  # the last trial leads at the end
            return fn

        steps = {s: step(s) for s in ("place", "cts", "extract")}

        def prepare(design, wd, overrides, resume):
            d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
            self.flow = Flow(d, sky130hd("/p"), wd, demo.fake_factory(), validate_inputs=False, resume=resume)
            return self.flow, [(s, s, fn, dict(step=s, **overrides.get(s, {}))) for s, fn in steps.items()], self.flow.config

        return patch.object(designfile, "prepare", side_effect=prepare)

    def study_run(self, keep, resume=False):
        self.study = self.job(search(stages=[dict(through="place", keep=keep, objectives={"place.wns": "max"})]))
        return self.study.run(resume=resume)

    def test_trial_stopped_after_its_stage_continues_on_resume(self):
        for how in ("cancel", "budget", "crash"):
            with self.subTest(how):
                self.wd, broken = self.root / how, {(2, "cts"): how}
                with self.staged_flow(broken):
                    self.assertNotEqual(self.study_run(keep=2)["winner"], 2)
                    broken.clear()
                    result = self.study_run(keep=2, resume=True)
                self.assertEqual([r["status"] for r in result["trials"]], ["feasible", "feasible"])
                self.assertEqual(result["winner"], 2)

    def test_later_failure_does_not_change_promotion_on_resume(self):
        with self.staged_flow({(1, "extract"): "crash"}):
            first = self.study_run(keep=1)
            again = self.study_run(keep=1, resume=True)
        self.assertIsNone(first["winner"])
        self.assertEqual([r["status"] for r in first["trials"]], ["failed", "pruned"])
        self.assertEqual(again, first)

    def test_failed_finalist_and_budget(self):
        job = self.job(self.spec)
        def evaluate(row, resume, stage=None):
            if stage:
                row["metrics"] = {stage.through + ".wns": row["id"]}
                return tune.goals.assess(row, stage.goals)
            self.assertTrue(resume)
            raise StepFailed("required check")
        job.evaluate = evaluate
        result = job.run()
        self.assertIsNone(result["winner"])
        self.assertEqual(result["trials"][2]["reason"], "required check")
        self.assertEqual(result["pareto"], [])

    def test_stage_validation(self):
        stage = self.spec["stages"][0]
        for stages in ([stage, stage], [dict(stage, through="signoff")], [dict(stage, keep=0)],
                       [dict(stage, objectives={"extract.wns": "max"})], [dict(stage, unknown=True)]):
            with self.assertRaises(ValueError):
                self.job(search(stages=stages))

    def test_feedback_between_batches(self):
        job = self.job(search(max_trials=3, stages=[dict(self.spec["stages"][0], keep=1)], batch_size=2))
        sampler = Mock(version="test")
        sampler.ask.side_effect = lambda i: {"place.density": [0.5, 0.7, 0.8][i-1]}
        job.sampler = lambda: sampler
        def evaluate(row, resume, stage=None):
            row["metrics"] = {"place.wns": row["id"], "extract.wns": -row["id"]}
            return tune.goals.assess(row, stage.goals if stage else job.goals)
        job.evaluate = evaluate
        result = job.run()
        self.assertEqual(result["winner"], 2)
        self.assertEqual([c[0] for c in sampler.method_calls], ["ask", "ask", "tell", "tell", "ask", "tell"])


class MCPTests(Fixture):
    def setUp(self):
        super().setUp()
        from sipath.mcp_server import Server
        self.notes = []
        self.server = Server(emit=self.notes.append)
        self.args = dict(design="gcd8", spec=search(), workdir=str(self.wd))

    def call(self, name, **args):
        request = {"jsonrpc": "2.0", "method": "tools/call", "id": 31,
                   "params": {"name": name, "arguments": args, "_meta": {"progressToken": "test"}}}
        reply = self.server.handle(request)
        self.assertNotIn("error", reply)
        json.dumps(reply, allow_nan=False)
        return reply["result"]

    def test_paged_results_and_replay(self):
        def measurements(job, row, resume):
            row["metrics"] = {"extract.wns": row["id"] * (-1 if resume else 1)}
            return tune.goals.assess(row, job.goals)
        with patch.object(tune.Campaign, "evaluate", measurements):
            reply = self.call("start_tuning", **self.args, background=False)
            self.assertFalse(reply["isError"], reply)
            result = reply["structuredContent"]
            self.assertEqual(result["winner"], 2)
            old_id = result["job_id"]
            self.assertEqual([n["params"]["progress"] for n in self.notes], [1, 2])
            self.assertTrue(self.call("start_tuning", **self.args, background=False)["isError"])
            new = self.call("start_tuning", **self.args, resume=True, background=False)
            self.assertEqual(new["structuredContent"]["winner"], 1)
        page = self.call("tuning_results", job_id=old_id, offset=1, limit=1)["structuredContent"]
        self.assertEqual((page["count"], page["winner"], page["trials"][0]["id"]), (2, 2, 2))
        view = self.call("job_status", job_id=old_id)["structuredContent"]
        self.assertEqual(view["status"], "done")
        self.assertNotIn("_rows", view)
        self.assertTrue(self.call("tuning_results", job_id=old_id, limit=-1)["isError"])

    def test_background_cancellation_and_ownership(self):
        import threading
        entered = threading.Event()
        def wait(job, row, resume):
            entered.set()
            self.assertTrue(job.stopped.wait(5))
            return dict(row, status="feasible")
        with patch.object(tune.Campaign, "evaluate", wait):
            first = self.call("start_tuning", **self.args)
            jid = first["structuredContent"]["job_id"]
            self.assertTrue(entered.wait(5))
            self.assertTrue(self.call("start_tuning", **self.args, resume=True)["isError"])
            collision = self.call("open_run", design="gcd8", workdir=str(self.wd / "trial-0001"))
            self.assertTrue(collision["isError"])
            self.assertIn("overlaps", collision["content"][0]["text"])
            res = self.call("cancel_job", job_id=jid)["structuredContent"]
        self.assertEqual(res["status"], "cancelled")
        self.assertIsNone(self.report()["winner"])
        self.assertNotIn("winner", self.call("tuning_results", job_id=jid)["structuredContent"])

    def test_errors_are_tool_errors(self):
        args = dict(self.args, spec=search(space={"signoff.require": [False]}))
        self.assertTrue(self.call("start_tuning", **args)["isError"])
        self.assertTrue(self.call("tuning_results", job_id="unknown")["isError"])
        self.assertFalse(self.wd.exists())


from .test_experiments import ExperimentExport


class PriorityTests(Fixture):
    def test_order_survives_sorted_json_at_both_levels(self):
        priorities = [{"metric": "place.wns", "goal": "max"}, {"metric": "place.hpwl_um", "goal": "min"}]
        spec = search(objectives=priorities, stages=[dict(through="place", keep=1, objectives=priorities)])
        job = self.job(json.loads(json.dumps(spec, sort_keys=True)))
        self.assertEqual(job.priorities()["objectives"], priorities)
        self.assertEqual(job.priorities()["stages"][0]["objectives"], priorities)
        rows = [dict(id=i, status="feasible", metrics={"place.wns": i, "place.hpwl_um": i}) for i in [1, 2]]
        for goal in (job.goals, job.stages[0].goals):
            self.assertEqual(tune.goals.select(rows, goal)["winner"], 2)
        for bad in ([], ["place.wns"], priorities * 2, [{"metric": "place.wns", "goal": "wrong"}],
                    [{"metric": "place.wns"}], [{"metric": "place.wns", "goal": "min", "extra": 1}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.job(search(objectives=bad))

    def test_mcp_reports_selected_scope_and_priorities(self):
        from sipath.mcp_server import Server
        service = Server()
        flow = Mock()
        flow.verification.side_effect = [
            dict(execution="completed", verification="omitted", checks={"setup": dict(status="passed", required=True)},
                 omitted=["signoff (not run)"]), dict(execution="completed", verification="failed")]
        flow.result.side_effect = [Mock(metrics={"wns": 1}), Mock(metrics={"wns": 3})]
        priorities = [{"metric": "extract.wns", "goal": "max"}]
        with patch.object(designfile, "prepare", return_value=(flow, [("extract",)], flow.config)), \
                patch.object(designfile, "run_items"):
            result = service.start_tuning("gcd8", search(objectives=priorities), str(self.wd), background=False)
        self.assertEqual(result["priorities"]["objectives"], priorities)
        self.assertEqual(result["winner"], 1)
        scope = result["winner_scope"]
        self.assertEqual(scope["verification"], "omitted")
        self.assertEqual(scope["checks"]["setup"], {"status": "passed", "required": True})
        self.assertEqual(scope["omitted"], ["signoff (not run)"])
        self.assertEqual(service.job_status(result["job_id"])["result"]["winner_scope"], scope)
        self.assertEqual(service.tuning_results(result["job_id"])["winner_scope"], scope)
        self.assertEqual(self.report()["winner_scope"], scope)

    def test_no_scope_without_winner(self):
        job = self.simulate(lambda _: {"extract.wns": None})
        self.assertIsNone(job.run()["winner_scope"])


class LiveProgressTests(Fixture):
    def test_interrupted_stage_keeps_measurements_and_pending_state(self):
        import threading
        from sipath.mcp_server import Server
        from sipath.scheduler import StepCancelled
        job = Server()
        waiting = threading.Event()
        spec = search(max_trials=3, stages=[dict(through="place", keep=1, objectives={"place.wns": "max"})])
        def evaluate(campaign, row, resume, stage=None):
            if row["id"] == 2:
                waiting.set()
                self.assertTrue(campaign.stopped.wait(5))
                raise StepCancelled("second candidate stopped")
            return dict(row, metrics={"place.wns": 3.1}, verification="omitted", status="feasible")
        with patch.object(tune.Campaign, "evaluate", evaluate):
            jid = job.start_tuning("gcd8", spec, str(self.wd))["job_id"]
            self.assertTrue(waiting.wait(5))
            page = job.tuning_results(jid)
            self.assertEqual(page["count"], 3)
            self.assertEqual([r["status"] for r in page["trials"]], ["awaiting promotion", "running", "pending"])
            self.assertNotIn("winner", page)
            self.assertEqual(self.report()["trials"], page["trials"])
            self.assertTrue(any(e.get("through") == "place" and e["event"] == "stage"
                                for e in job.job_status(jid)["events"]))
            self.assertEqual(job.cancel_job(jid)["status"], "cancelled")
        first, second, third = self.report()["trials"]
        self.assertEqual(first["stages"][0]["metrics"]["place.wns"], 3.1)
        self.assertEqual(second["reason"], "second candidate stopped")
        self.assertNotIn("reason", first)
        self.assertNotIn("reason", third)
        self.assertEqual(third["status"], "pending")
        self.assertEqual(page["trials"][1]["status"], "running")

    def test_error_reaches_the_published_trials(self):
        from sipath.mcp_server import Server
        def evaluate(campaign, row, resume, stage=None):
            if row["id"] == 2:
                raise ValueError("bad measurement")
            return dict(row, metrics={"extract.wns": 1}, status="feasible")
        server = Server()
        with patch.object(tune.Campaign, "evaluate", evaluate):
            job = server.start_tuning("gcd8", search(), str(self.wd))["job_id"]
            server.jobs[job]["thread"].join(5)
        page = server.tuning_results(job)
        self.assertEqual(page["status"], "failed")
        self.assertEqual([r["status"] for r in page["trials"]], ["feasible", "error"])
        self.assertEqual(self.report()["trials"], page["trials"])

    def test_decisions_and_close_inspected_trial_before_resume(self):
        from sipath.mcp_server import Server, ToolError
        server = Server()
        spec = search(stages=[dict(through="place", keep=1, objectives={"place.wns": "max"})])
        def evaluate(campaign, row, resume, stage=None):
            return dict(row, metrics={"place.wns": 1, "extract.wns": 2}, status="feasible")
        with patch.object(tune.Campaign, "evaluate", evaluate):
            first = server.start_tuning("gcd8", spec, str(self.wd), background=False)
            jid = first["job_id"]
            events = server.job_status(jid)["events"]
            self.assertEqual({e["status"] for e in events if e["event"] == "stage"},
                             {"awaiting promotion", "pruned", "promoted"})
            trial = Mock(workdir=str(self.wd / "trial-0001"))
            server.runs["inspect"] = dict(flow=trial, job="busy")
            server.jobs["busy"] = dict(status="running", id="busy")
            with self.assertRaisesRegex(ToolError, "busy"):
                server.close_run("inspect")
            trial.close.assert_not_called()
            server.jobs["busy"]["status"] = "done"
            with self.assertRaisesRegex(ToolError, "overlaps"):
                server.start_tuning("gcd8", spec, str(self.wd), resume=True)
            self.assertTrue(server.call("close_run", {"run_id": "inspect"})["closed"])
            trial.close.assert_called_once()
            with self.assertRaisesRegex(ToolError, "unknown"):
                server.close_run("inspect")
            again = server.start_tuning("gcd8", spec, str(self.wd), resume=True, background=False)
            self.assertEqual(first["winner"], again["winner"])
            self.assertEqual(server.tuning_results(jid)["count"], 2)


class FeedbackTests(Fixture):
    def test_unknown_metric_stops_after_first_successful_candidate(self):
        for key in ("objectives", "constraints", "stages"):
            self.wd = self.root / key
            bad = {"place.wsn": "max"}
            spec = search(**{key: {"objectives": bad, "constraints": {"place.wsn": {"min": 0}},
                                   "stages": [{"through": "place", "keep": 1, "objectives": bad}]}[key]})
            flow = Mock()
            flow.result.return_value.metrics = {"wns": 2.0}
            flow.verification.return_value = dict(execution="completed", verification="passed")
            with patch.object(designfile, "prepare", return_value=(flow, [("place",), ("extract",)], flow.config)), \
                    patch.object(designfile, "run_items") as run, \
                    self.assertRaisesRegex(ValueError, r"place.wsn.*place.wns"):
                self.job(spec).run()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(self.report()["status"], "error")
        tune.goals.check_names({"extract.wns": None}, self.job().goals)

    def test_metric_missing_from_a_later_trial_rejects_only_that_trial(self):
        for second in ({"wns": 3.0}, {"wns": 3.0, "diodes": None}):
            self.wd = self.root / f"optional-{len(second)}"
            spec = search(constraints={"extract.diodes": {"max": 5}})
            for resume in (False, True):
                flow = Mock()
                flow.result.side_effect = [Mock(metrics={"wns": 2.0, "diodes": 2}), Mock(metrics=second)]
                flow.verification.return_value = dict(execution="completed", verification="passed")
                with patch.object(designfile, "prepare", return_value=(flow, [("extract",)], flow.config)), \
                        patch.object(designfile, "run_items"):
                    report = self.job(spec).run(resume=resume)
                self.assertEqual((report["status"], report["winner"]), ("completed", 1))
                self.assertEqual([t["status"] for t in report["trials"]], ["feasible", "ineligible"])
                self.assertIn("missing or non-finite extract.diodes", report["trials"][1]["reason"])

    def test_duplicates_cost_one_evaluation_but_each_gets_feedback(self):
        job = self.job(search(backend="random", max_trials=4, space={"place.density": [0.5]}))
        sampler = Mock(version="test")
        sampler.ask.return_value = {"place.density": 0.5}
        job.sampler = lambda: sampler
        job.evaluate = Mock(side_effect=lambda r, resume: dict(r, metrics={"extract.wns": 1}, status="feasible"))
        for resume in (False, True):
            report = job.run(resume)
            self.assertEqual(report["pareto"], [1, 2, 3, 4])
            self.assertEqual(report["completion"]["attempted"], 4)
            self.assertEqual(report["completion"]["reason"], "max_trials")
            self.assertEqual(report["trials"][3]["reused_from"], 1)
            self.assertEqual(report["trials"][3]["directory"], "trial-0001")
        self.assertEqual(job.evaluate.call_count, 2)
        self.assertEqual(sampler.tell.call_count, 8)

    def test_stage_keeps_distinct_parameters_and_records_duplicates_on_replay(self):
        # The second distinct candidate looks worse at placement, but wins after extraction.
        for keep in (2, 3):
            with self.subTest(keep=keep):
                self.wd = self.root / f"keep-{keep}"
                spec = search(backend="random", max_trials=3, space={"place.density": [0.7, 0.8]},
                              stages=[dict(through="place", objectives={"place.wns": "max"}, keep=keep)])
                reports = []
                for resume in (False, True):
                    calls = []
                    def evaluate(row, resume, stage=None):
                        density = row["params"]["place.density"]
                        calls.append((row["id"], bool(stage)))
                        scores = {"place.wns": density} if stage else {"extract.wns": 1 - density}
                        return dict(row, status="feasible", metrics=scores)

                    job = self.job(spec)
                    job.evaluate = evaluate
                    sampler = Mock(version="test")
                    sampler.ask.side_effect = [{"place.density": v} for v in (0.8, 0.8, 0.7)]
                    job.sampler = lambda: sampler
                    report = job.run(resume)
                    reports.append(report)
                    self.assertEqual(report["winner"], 3)
                    self.assertEqual(calls, [(1, True), (3, True), (1, False), (3, False)])
                    self.assertEqual(sampler.tell.call_count, 3)
                    first, repeat, other = (r["stages"][0] for r in report["trials"])
                    self.assertEqual([first["decision"], repeat["decision"], other["decision"]],
                                     ["promoted", "pruned", "promoted"])
                    self.assertEqual(repeat["metrics"], first["metrics"])
                    self.assertEqual(repeat["reused_from"], 1)
                    self.assertIn("duplicate", repeat["reason"])
                self.assertEqual(reports[0], reports[1])

    def test_duplicate_stages_never_supply_final_measurements(self):
        # An identical point can still earn a place in a later batch.
        job = self.job(search(backend="random", space={"place.density": [0.5]}, batch_size=1,
                              stages=[dict(through="place", objectives={"place.wns": "max"}, keep=1)]))
        calls = []
        def evaluate(r, resume, stage=None):
            calls.append(bool(stage))
            return dict(r, metrics={"place.wns": 2} if stage else {"extract.wns": 3}, status="feasible")
        job.evaluate = evaluate
        trial = job.run()["trials"][1]
        self.assertEqual(calls, [True, False])
        self.assertEqual(trial["stages"][0]["metrics"], {"place.wns": 2})
        self.assertEqual(trial["metrics"], {"extract.wns": 3})
        self.assertEqual(trial["stages"][0]["reused_from"], 1)

    def test_no_reuse_of_failure(self):
        job = self.job(search(backend="random", space={"place.density": [0.5]}))
        def evaluate(r, resume):
            if r["id"] == 1:
                raise StepFailed("first failed")
            return dict(r, status="feasible", metrics={"extract.wns": 2})
        job.evaluate = evaluate
        self.assertEqual(job.run()["winner"], 2)

    def test_warn_only_for_single_batch_optuna(self):
        stages = [dict(through="place", objectives={"place.wns": "max"}, keep=1)]
        with patch.dict(tune.registry.TUNERS, {"optuna": Mock()}), patch.object(tune.registry, "load_entry_points"):
            self.assertIn("batch_size", self.job(search(backend="optuna", stages=stages)).warnings[0])
            self.assertFalse(self.job(search(backend="optuna", stages=stages, batch_size=1)).warnings)
            self.assertFalse(self.job(search(backend="grid", stages=stages)).warnings)
            self.assertFalse(self.job(search(backend="optuna")).warnings)


class PreparedInputTests(Fixture):
    def flow(self, name, *, harness=False, model=False, deck=None, template=None, resume=False):
        from types import SimpleNamespace
        from sipath import Design, Flow, demo
        from sipath.design import Macro
        from sipath.harness import get
        from sipath.tests.common import sky130hd
        wd = self.root / name
        wd.mkdir(exist_ok=resume)
        pdk = sky130hd("/p")
        if deck:
            pdk.signoff["drc_deck"] = str(deck)
        design = Design("fake", "openframe_project_wrapper", "x.v", "x.sdc", "macro", floorplan_def="x.def")
        prov = {}
        if harness:
            design.harness = "openframe"
            frame = get("openframe")
            prov["harness"] = frame.apply(design, SimpleNamespace(name="sky130A", site="unithd"), str(wd))
        if template:
            path = wd / template
            path.write_text("same")
            design.floorplan_def = str(path)
        if model:
            path = wd / "models" / "unit.lib"
            path.parent.mkdir(exist_ok=resume)
            path.write_text("unit")
            design.macros = [Macro("u", "unit.lef", lib=str(path))]
            prov["blackbox_models"] = {"u": {"lib": str(path)}}
        flow = Flow(design, pdk, str(wd), demo.fake_factory(), validate_inputs=False, provenance=prov,
                    resume=resume)
        self.addCleanup(flow.close)
        return flow

    def test_openframe_shares_but_checks_prepared_files_and_keeps_real_paths(self):
        from sipath import demo
        a, b = (self.flow(n, harness=True, model=True) for n in ("a", "b"))
        self.assertEqual(a.inputs["digest"], b.inputs["digest"])
        self.assertNotEqual(a.design.floorplan_def, b.design.floorplan_def)
        self.assertEqual(b.provenance["harness"]["floorplan_def"], b.design.floorplan_def)
        fn = demo.fake_step(delay=0)
        selected = a.step("initial", fn).selected
        b.seed_prefix(a.workdir, ["initial"])
        self.assertEqual(b.step("initial", fn).selected.checkpoint, selected.checkpoint)
        fork = a.fork(selected, str(self.root / "fork"))
        self.addCleanup(fork.close)
        self.assertEqual(a.inputs["digest"], fork.inputs["digest"])
        with Path(a.design.floorplan_def).open("a") as f:
            f.write("# changed\n")
        c = self.flow("c", harness=True, model=True)
        c.seed_prefix(a.workdir, ["initial"])
        self.assertFalse(c.attempts)
        Path(c.design.macros[0].lib).write_text("modified")
        with self.assertRaisesRegex(StepFailed, "unit.lib changed"):
            c.verify_active_inputs()

    def test_reopened_fork_continues_with_its_own_prepared_files(self):
        from sipath import demo
        fn = demo.fake_step(delay=0)
        source = self.flow("source", harness=True, model=True)
        first = source.step("first", fn).selected
        fork = source.fork(first, str(self.root / "fork"))
        second = fork.step("second", fn, parent=fork.head).selected
        fork.close()
        # Opening the directory prepares the harness and the models there, as designfile.prepare does.
        again = self.flow("fork", harness=True, model=True, resume=True)
        self.assertEqual(again.input_changes, [])
        for path in (again.design.floorplan_def, again.design.macros[0].lib):
            self.assertIn(self.root / "fork", Path(path).parents)
        self.assertEqual(again.head.checkpoint, second.checkpoint)
        repeated = again.step("second", fn, parent=again.steps["first"].selected).selected
        self.assertEqual(repeated.finished_at, second.finished_at)
        self.assertEqual(again.step("third", fn, parent=repeated).selected.status, "selected")

    def test_failed_stage_reports_why_no_steps_were_shared(self):
        from sipath import demo

        def limited(design, wd, overrides, resume):
            flow = self.flow(wd)
            flow.config.max_attempts = 1
            items = [(s, s, demo.fake_step(delay=0), dict(step=s, **overrides.get(s, {})))
                     for s in ("place", "extract", "last")]
            return flow, items, flow.config

        stage = dict(through="extract", keep=1, objectives={"extract.wns": "max"})
        with patch.object(designfile, "prepare", limited):
            a, b = self.job(search(stages=[stage])).run()["trials"]
        self.assertEqual([a["status"], b["status"]], ["failed", "failed"])
        self.assertEqual(a["stages"][0]["execution"], "budget")
        # The first step is tuned. That holds for every trial, whichever ran first.
        self.assertEqual([a["sharing_skipped"], b["sharing_skipped"]],
                         ["no common steps before tuning or branching"] * 2)

    def test_user_paths_keep_their_identity(self):
        a, b = (self.flow(n, template="user.def") for n in ("a", "b"))
        self.assertNotEqual(a.inputs["digest"], b.inputs["digest"])

    def test_unverified_deck_stops_before_the_check_even_under_an_alias(self):
        from sipath import demo
        deck = self.root / "audit.drc"
        deck.write_text('m = ENV["RULES"]\n')
        a, b = (self.flow(n, deck=deck) for n in ("a", "b"))
        self.assertTrue(a.inputs["unverified_decks"])
        fn = demo.fake_step(delay=0)
        layout = a.step("initial", fn).selected
        check = a.step("audit", fn, parent=layout).selected
        check.metrics["signoff_pass"] = 1
        a.step("later", fn, parent=check)
        b.seed_prefix(a.workdir, ["initial", "audit", "later"])
        self.assertEqual(list(b.steps), ["initial"])
        reused = b.step("initial", fn).selected
        self.assertEqual(reused.checkpoint, layout.checkpoint)
        repeated = b.step("audit", fn, parent=reused).selected
        self.assertNotEqual(repeated.checkpoint, check.checkpoint)


class SharedPrefixTests(Fixture):
    def prepare(self, design, wd, overrides, resume):
        from sipath import Design, Flow, demo
        from sipath.config import Config
        from sipath.tests.common import sky130hd
        d = Design("fake", "fake", str(self.root/"x.v"), "x.sdc", "macro", floorplan_def="x.def")
        flow = Flow(d, sky130hd("/p"), wd, demo.fake_factory(), validate_inputs=False, resume=resume,
                    config=Config(strict_reproducibility=getattr(self, "strict", False)))
        items = [(s, s, demo.fake_step(delay=0), dict(step=s, **overrides.get(s, {})))
                 for s in ("initial", "common", "place", "extract")]
        return flow, items, flow.config

    def graph(self, trial):
        return json.loads((self.wd / f"trial-{trial:04d}" / "graph.json").read_text())["attempts"]

    def test_prefix_reused_and_revalidated_on_resume(self):
        rtl = self.root / "x.v"
        rtl.write_text("version one")
        with patch.object(designfile, "prepare", self.prepare):
            report = self.job().run()
            self.assertEqual(report["trials"][1]["shared_steps"], ["initial", "common"])
            first, second = self.graph(1), self.graph(2)
            self.assertEqual(first[1]["checkpoint"], second[1]["checkpoint"])
            self.assertNotEqual(first[2]["checkpoint"], second[2]["checkpoint"])
            self.assertNotIn("forked_from", first[0])
            self.assertEqual(second[0]["finished_at"], first[0]["finished_at"])
            self.job().run(resume=True)
            self.assertEqual([a["finished_at"] for a in self.graph(2)], [a["finished_at"] for a in second])
            rtl.write_text("version two")
            self.job().run(resume=True)
            self.assertNotEqual(self.graph(2)[-1]["finished_at"], second[-1]["finished_at"])
            self.assertNotEqual(self.graph(2)[-1]["input_digest"], second[-1]["input_digest"])

    def test_resume_names_the_edit_that_ended_sharing(self):
        rtl = self.root / "x.v"
        # The edit may also break the first step, of this trial or of every trial.
        for broken in ((), ("trial-0002",), ("trial-0001", "trial-0002")):
            with self.subTest(broken=broken), patch.object(designfile, "prepare", self.prepare):
                self.wd = self.root / f"edit-{len(broken)}"
                rtl.write_text("version one")
                self.assertEqual(self.job().run()["trials"][1]["shared_steps"], ["initial", "common"])
                self.assertNotIn("sharing_skipped", self.job().run(resume=True)["trials"][1])
                rtl.write_text("version two")
                with self.interrupt(broken, "initial", StepFailed):
                    first, second = self.job().run(resume=True)["trials"]
                self.assertEqual(second["status"], "failed" if broken else "feasible")
                self.assertFalse(second.get("shared_steps"))
                self.assertEqual(second["sharing_skipped"], "shared steps are out of date: x.v changed")
                self.assertEqual(first["sharing_skipped"], "no earlier source trial")

    def test_trial_with_shared_steps_opens_on_its_own(self):
        with patch.object(designfile, "prepare", self.prepare):
            self.job().run()
        from sipath import Design, Flow, demo
        from sipath.tests.common import sky130hd
        runner = Mock(threads=1)
        d = Design("fake", "fake", str(self.root/"x.v"), "x.sdc", "macro", floorplan_def="x.def")
        flow = Flow(d, sky130hd("/p"), str(self.wd / "trial-0002"), demo.fake_factory(), validate_inputs=False,
                    resume=True, runner=runner)
        self.addCleanup(flow.close)
        mounted = [Path(p).resolve() for call in runner.mount.call_args_list for p in call.args]
        for step in ("initial", "common"):
            checkpoint = Path(flow.steps[step].selected.checkpoint).resolve()
            self.assertIn((self.wd / "trial-0001").resolve(), checkpoint.parents)
            self.assertTrue(any(p in checkpoint.parents for p in mounted), (checkpoint, mounted))

    def interrupt_first(self, step, error):
        return self.interrupt(["trial-0001"], step, error)

    def interrupt(self, trials, step, error):
        original = designfile.run_items
        def run(flow, items, cfg):
            if (trial := Path(flow.workdir).name) in trials:
                stop = next(i for i, item in enumerate(items) if item[0] == step)
                if stop:
                    original(flow, items[:stop], cfg)
                raise error(f"{trial} stopped")
            return original(flow, items, cfg)
        return patch.object(designfile, "run_items", run)

    def test_failed_first_trial_can_still_supply_selected_steps(self):
        with patch.object(designfile, "prepare", self.prepare):
            for step, exc, expected in (("extract", StepFailed, ["initial", "common"]),
                                        ("place", BudgetExceeded, ["initial", "common"]),
                                        ("common", StepFailed, ["initial"])):
                with self.subTest(step=step), self.interrupt_first(step, exc):
                    self.wd = self.root / step
                    for resume in (False, True):
                        report = self.job().run(resume)
                        failed, winner = report["trials"]
                        self.assertEqual(failed["status"], "failed")
                        self.assertIn("trial-0001 stopped", failed["reason"])
                        self.assertEqual(report["winner"], 2)
                        self.assertEqual(winner["shared_steps"], expected)
                        self.assertEqual([a["step"] for a in self.graph(2) if a.get("forked_from")], expected)

    def test_scheduler_budget_preserves_prefix_for_the_next_trial(self):
        def limited(*args, **kwargs):
            flow, items, cfg = self.prepare(*args, **kwargs)
            cfg.max_attempts = 3
            return flow, items, cfg

        with patch.object(designfile, "prepare", limited):
            report = self.job().run()
        first, second = report["trials"]
        self.assertEqual((first["status"], first["execution"]), ("failed", "budget"))
        self.assertEqual(self.graph(1)[-1]["status"], "budget")
        self.assertEqual(second["shared_steps"], ["initial", "common"])
        self.assertEqual(report["winner"], 2)

    def test_partial_prefix_is_completed_once_for_all_later_trials(self):
        # Trial 1 stops before "common". Trial 2 borrows "initial" and runs "common" for every later trial.
        with patch.object(designfile, "prepare", self.prepare), self.interrupt_first("common", BudgetExceeded):
            for resume in (False, True):
                report = self.job(search(max_trials=4, space={"place.density": [0.5, 0.6, 0.7, 0.8]})).run(resume)
                self.assertEqual([t.get("shared_steps", []) for t in report["trials"]],
                                 [[], ["initial"], ["initial", "common"], ["initial", "common"]])
        first, second = self.graph(1), self.graph(2)
        root = (self.wd / "trial-0001").resolve(), (self.wd / "trial-0002").resolve()
        for trial in (3, 4):
            initial, common = self.graph(trial)[:2]
            self.assertEqual(initial["checkpoint"], first[0]["checkpoint"])
            self.assertEqual(common["checkpoint"], second[1]["checkpoint"])
            # Each borrowed attempt names the trial that made it, not the one it was read through.
            self.assertEqual([Path(a["forked_from"].rpartition(":")[0]).resolve() for a in (initial, common)],
                             list(root))

    def test_damage_to_either_source_of_a_joined_prefix_disables_sharing(self):
        for trial, step in ((1, 0), (2, 1)):
            with self.subTest(trial=trial), patch.object(designfile, "prepare", self.prepare), \
                    self.interrupt_first("common", BudgetExceeded):
                self.wd = self.root / f"damage-{trial}"
                job = self.job(search(max_trials=4, space={"place.density": [0.5, 0.6, 0.7, 0.8]}))
                def damage(row):
                    if row["id"] == 2:
                        Path(self.graph(trial)[step]["checkpoint"]).write_text("corrupt")
                job.on_trial = damage
                third, fourth = job.run()["trials"][2:]
                self.assertEqual(third["shared_steps"], [])
                self.assertEqual(third["status"], "feasible")
                # The trial that rebuilt both steps is the next source.
                self.assertEqual(fourth["shared_steps"], ["initial", "common"])
                self.assertEqual([a["checkpoint"] for a in self.graph(4)[:2]],
                                 [a["checkpoint"] for a in self.graph(3)[:2]])

    def test_empty_or_damaged_prefix_allows_a_later_source(self):
        for step in ("initial", "place"):
            with self.subTest(step=step), patch.object(designfile, "prepare", self.prepare), \
                    self.interrupt_first(step, StepFailed):
                self.wd = self.root / step
                job = self.job(search(max_trials=3))
                def damage(row):
                    if step == "place" and row["id"] == 1:
                        Path(self.graph(1)[0]["checkpoint"]).write_text("corrupt")
                job.on_trial = damage
                first, second, third = job.run()["trials"]
                self.assertEqual(first["status"], "failed")
                self.assertEqual(second["shared_steps"], [])
                self.assertIn("no earlier source trial" if step == "initial" else "files differ", second["sharing_skipped"])
                self.assertEqual(third["shared_steps"], ["initial", "common"])
                self.assertEqual(self.graph(2)[0]["checkpoint"], self.graph(3)[0]["checkpoint"])

    def test_damage_disables_sharing(self):
        job = self.job()
        def damage(row):
            if row["id"] == 1:
                Path(self.graph(1)[1]["checkpoint"]).write_text("changed")
        job.on_trial = damage
        with patch.object(designfile, "prepare", self.prepare):
            job.run()
        self.assertTrue(all("forked_from" not in a for a in self.graph(2)))

    def test_cancelled_step_ends_the_study_not_the_trial(self):
        def prepare(*args, **kwargs):
            flow, items, cfg = self.prepare(*args, **kwargs)
            if "trial-0002" in flow.workdir:
                items[2] = (*items[2][:2], stop, items[2][3])
            return flow, items, cfg

        def stop(ctx):
            job.cancel()
            raise RuntimeError("killed")

        for stages in ([], [dict(through="place", keep=1, objectives={"place.wns": "max"})]):
            with self.subTest(stages=len(stages)), patch.object(designfile, "prepare", prepare):
                self.wd = self.root / f"cancel-{len(stages)}"
                job = self.job(search(max_trials=3, stages=stages))
                report = job.run()
                self.assertEqual(report["status"], "cancelled")
                self.assertIn("step place cancelled", report["reason"])
                self.assertEqual(report["trials"][1]["status"], "cancelled")
                self.assertNotIn("completion", report)
                # It resumes to the result of a study that was never stopped.
                with patch.object(designfile, "prepare", self.prepare):
                    self.assertEqual(self.job(search(max_trials=3, stages=stages)).run(resume=True)["status"], "completed")

    def test_stop_before_the_first_step_and_during_a_step(self):
        flows = []
        def prepare(*args, **kwargs):
            flows.append(self.prepare(*args, **kwargs))
            if self.early:
                job.cancel()  # the trial's flow is not known to the study yet
            return flows[-1]

        for self.early in (True, False):
            with self.subTest(early=self.early), patch.object(designfile, "prepare", prepare), \
                    self.interrupt([] if self.early else ["trial-0001"], "place", KeyboardInterrupt):
                self.wd = self.root / f"stop-{self.early}"
                job = self.job()
                report = job.run()
                flow, _, _ = flows.pop()
                self.assertFalse(flows)  # the second trial never starts
                self.assertEqual([t["status"] for t in report["trials"]], ["cancelled"])
                self.assertEqual([a.step for a in flow.attempts], [] if self.early else ["initial", "common"])
                self.assertTrue(job.stopped.is_set())
                self.assertEqual(flow.cancelled, not self.early)
                self.assertIsNone(flow._lock_fd)

    def test_a_study_starts_over_each_time_it_runs(self):
        job = self.job(search(constraints={"extract.diodes": {"max": 5}}))
        with patch.object(designfile, "prepare", self.prepare):
            with patch.object(tune_trial, "metrics", return_value={"extract.wns": 1, "extract.diodes": 2}):
                first = job.run()
                self.assertEqual(job.run(resume=True), first)
            self.assertEqual(first["trials"][0]["sharing_skipped"], "no earlier source trial")
            # A metric name that only the earlier run measured is unknown to this one.
            with patch.object(tune_trial, "metrics", return_value={"extract.wns": 1}), \
                    self.assertRaisesRegex(ValueError, "extract.diodes"):
                job.run(resume=True)

    def test_records_of_an_edit_do_not_end_sharing(self):
        # Trial 1 keeps its first attempts as stale records after the edit. They are not part of its result.
        rtl = self.root / "x.v"
        with patch.object(designfile, "prepare", self.prepare):
            for resume, text in ((False, "version one"), (True, "version two"), (True, "version two")):
                rtl.write_text(text)
                job = self.job(search(max_trials=2))
                if not resume or not (self.wd / "tuning.replay.json").exists():
                    job.on_trial = lambda row: job.cancel()  # stop before trial 2
                self.assertEqual(job.run(resume)["status"], "cancelled" if job.on_trial else "completed")
        self.assertIn("stale", [a["status"] for a in self.graph(1)])
        self.assertEqual(self.report()["trials"][1]["shared_steps"], ["initial", "common"])
        self.assertEqual(self.graph(1)[-3]["checkpoint"], self.graph(2)[1]["checkpoint"])

    def test_shared_steps_need_only_the_finished_graph(self):
        with patch.object(designfile, "prepare", self.prepare):
            self.job().run()
            source = str(self.wd / "trial-0001")
            graph = Path(source) / "graph.json"
            original = graph.read_text()
            names = ["initial", "common"]
            flow, _, _ = self.prepare(DESIGN, str(self.wd / "fresh"), {}, False)
            self.addCleanup(flow.close)
            for text, reason in (("{", "cannot read the graph"), ("[]", "cannot read the graph"),
                                 ("{}", "input identities differ"), (None, "cannot read the graph")):
                graph.write_text(text) if text is not None else graph.unlink()
                self.assertIn(reason, flow.seed_prefix(source, names))
                self.assertFalse(flow.attempts or flow.steps)
            # A sweep, a retry, an adaptive round or a kept branch is not a plain single selection.
            for change in (lambda g: g["attempts"].append(dict(g["attempts"][1], id="common.1", status="rejected")),
                           lambda g: g["attempts"][1].update(retry_of="common.9"),
                           lambda g: g["attempts"][1].update(status="ok"),
                           lambda g: g["attempts"][1].update(parent=None),
                           lambda g: g["steps"]["common"].update(rounds=[{}]),
                           lambda g: g["steps"]["common"].update(kept=["common.0"]),
                           lambda g: g["steps"]["common"].update(selected=None)):
                g = json.loads(original)
                change(g)
                prefix, _ = flow._recorded_prefix(g, source, names)
                self.assertEqual([run.name for run in prefix], ["initial"])
            graph.write_text(original)
            self.assertIsNone(flow.seed_prefix(source, names))
            self.assertIn("own graph", flow.seed_prefix(source, names))
            # The folders of a source that borrowed its own first steps are mounted too.
            second = str(self.wd / "trial-0002")
            other, _, _ = self.prepare(DESIGN, str(self.wd / "other"), {}, False)
            self.addCleanup(other.close)
            other.runner = Mock()
            self.assertIsNone(other.seed_prefix(second, names))
            other.runner.mount.assert_called_once_with(second, *[a.dir for a in flow.attempts])
        borrowed, recorded = flow.graph()["attempts"], json.loads(original)["attempts"][:2]
        for a, b in zip(borrowed, recorded, strict=True):
            self.assertEqual(a.pop("forked_from"), f"{source}:{b['id']}")
            self.assertEqual(dict(json.loads(json.dumps(a)), resumed=False), b)

    def test_strict_reproducibility_runs_each_candidate(self):
        self.strict = True
        with patch.object(designfile, "prepare", self.prepare):
            job = self.job()
            result = job.run()
            self.assertIn("strict", result["trials"][1]["sharing_skipped"])
            job.run(resume=True)
        self.assertTrue(all("forked_from" not in a for a in self.graph(2)))


from .test_proposals import ProposalTests


class CommandTests(Fixture):
    def test_example_name_config_priority_and_progress(self):
        import os
        cfg = self.root / "runner.yaml"
        cfg.write_text("threads: 2\nparallel_cap: 5\nbudget_s: 24\n")
        study = self.root / "search.json"
        study.write_text(json.dumps(search()))
        flow = Mock()
        flow.verification.return_value = dict(execution="completed", verification="omitted",
                                              checks={"setup": dict(status="passed", required=True)},
                                              omitted=["signoff (not run)"])
        flow.result.side_effect = [Mock(metrics={"wns": 1}), Mock(metrics={"wns": 2})]
        out, err = io.StringIO(), io.StringIO()
        def prepare(design, wd, overrides, resume, config):
            self.assertEqual(Path(design), Path(DESIGN))
            self.assertEqual(config.threads, 4)       # environment beats the file
            self.assertEqual(config.parallel_cap, 3)  # design beats the environment
            self.assertEqual(config.budget_s, 24)
            if "trial-0002" in wd:
                self.assertIn("trial 1 feasible", err.getvalue())
            return flow, [("extract",)], config
        with patch.dict(os.environ, {"SIPATH_THREADS": "4", "SIPATH_PARALLEL_CAP": "6", "SIPATH_BUDGET": ""}), \
                patch.object(designfile, "file_config", return_value={"parallel_cap": 3}), \
                patch.object(designfile, "prepare", prepare), patch.object(designfile, "run_items"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = __main__.main(["tune", "gcd8", str(study), str(self.wd), "--config", str(cfg)])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("trial 2 feasible", err.getvalue())
        self.assertIn('"place.density": 0.7', out.getvalue())
        self.assertIn("setup passed", out.getvalue())
        self.assertIn("omitted signoff (not run)", out.getvalue())

    def test_unknown_example_is_an_input_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(__main__.main(["tune", "missing-example", "spec", str(self.wd)]), 2)
        self.assertIn("unknown design", err.getvalue())
        self.assertFalse(self.wd.exists())
