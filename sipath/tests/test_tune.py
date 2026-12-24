"""No PDK required. Exercise the campaign boundary with instrumented flows."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from sipath import __main__, designfile, tune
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

    def test_repeated_repair_reports_its_last_pass(self):
        from types import SimpleNamespace as NS
        from sipath.scheduler import Flow
        def measured(steps, items):
            head = None
            for step, slew in steps:
                head = NS(step=step, metrics={"drv_slew": slew}, parent=head)
            flow = NS(head=head)
            flow.result = lambda step=None: Flow.result(flow, step)
            return tune._metrics(flow, [(name, name.removesuffix("_2"), None, {}) for name in items])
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
            self.assertEqual(job.run()["status"], "budget")
        with self.assertRaisesRegex(ValueError, "empty"):
            self.job().run()
        with self.assertRaisesRegex(ValueError, "original"):
            self.job(search(max_trials=3)).run(resume=True)
        job = self.simulate(lambda d: {"extract.wns": -d})
        self.assertEqual(job.run(resume=True)["winner"], 1)
        job = self.simulate(lambda d: {"extract.wns": d})
        self.assertEqual(job.run(resume=True)["winner"], 2)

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
