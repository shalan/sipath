"""Test the installed entry point and real TPE, without a PDK or EDA binaries."""
import json
from pathlib import Path
import tempfile
import unittest

from optuna.trial import TrialState

import sipath
from sipath import registry, tune
from sipath.scheduler import StepFailed

DESIGN = Path(sipath.__file__).parent / "examples/gcd8.yaml"
EXAMPLE = Path(__file__).resolve().parents[1] / "examples/gcd8.yaml"


class OptunaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.wd = Path(tmp.name) / "run"
        self.job = tune.Campaign(DESIGN, tune.read_spec(EXAMPLE), self.wd)

    def test_initial_trial_is_measured_by_the_target(self):
        spec = dict(max_trials=2, backend="optuna", space={"place.density": [0.5, 0.7]},
                    objectives={"extract.wns": "max"},
                    initial_trials=[dict(source="history", params={"place.density": 0.7})])
        sampler = tune.Campaign(DESIGN, spec, self.wd).sampler()
        self.assertEqual(sampler.ask(1), {"place.density": 0.7})
        self.assertIsNone(sampler.study.trials[0].values)
        sampler.tell(dict(id=1, status="feasible", metrics={"extract.wns": -1.2}))
        self.assertEqual(sampler.study.trials[0].values, [-1.2])
        self.assertEqual(len(sampler.study.trials), 1)

    def test_initial_trials_on_ranges_and_booleans(self):
        space = {"place.density": {"low": 0.45, "high": 0.75, "step": 0.05}, "place.seed": {"low": 1, "high": 8},
                 "place.pin_max_wire": {"low": 100.0, "high": 500.0}, "place.timing_driven": [True, False]}
        points = [{"place.density": 0.6, "place.seed": 3, "place.pin_max_wire": 123.456789, "place.timing_driven": False},
                  {"place.seed": 8, "place.density": 0.75, "place.pin_max_wire": 500, "place.timing_driven": True}]
        spec = dict(max_trials=3, backend="optuna", space=space, objectives={"extract.wns": "max"},
                    initial_trials=[dict(source=f"history-{i}", params=p) for i, p in enumerate(points)])
        job = tune.Campaign(DESIGN, spec, self.wd)
        sampler = job.sampler()
        for i, point in enumerate(points, 1):
            asked = sampler.ask(i)
            tune.space.validate_point(job.space, asked)
            self.assertEqual(asked, point)
        self.assertEqual(sampler.ask(3).keys(), space.keys())

    def test_discovery_directions_and_outcomes(self):
        self.assertIn("optuna", registry.loaded()["tuners"])
        sampler = self.job.sampler()
        self.assertEqual([d.name for d in sampler.study.directions], ["MAXIMIZE", "MINIMIZE"])
        for i, status in enumerate(("failed", "pruned", "ineligible", "ineligible", "feasible")):
            point = sampler.ask(i)
            tune.space.validate_point(self.job.space, point)
            metrics = {} if i < 3 else {"extract.wns": i - 4, "place.hpwl_um": 40}
            sampler.tell(dict(id=i, status=status, metrics=metrics))
        self.assertFalse(sampler.pending)
        trials = sampler.study.trials
        self.assertEqual([t.state for t in trials], [TrialState.FAIL, TrialState.PRUNED, TrialState.FAIL,
                                                     TrialState.COMPLETE, TrialState.COMPLETE])
        self.assertGreater(trials[1].user_attrs["violations"][0], 0)
        self.assertEqual(trials[3].user_attrs["violations"], [1])
        self.assertEqual(trials[4].user_attrs["violations"], [0])

    def test_campaign_replays_once_and_recovers_from_failure(self):
        def run(resume):
            job = tune.Campaign(DESIGN, tune.read_spec(EXAMPLE), self.wd)
            sampler = job.sampler()
            job.sampler = lambda: sampler
            def evaluate(row, resume, **kwargs):
                if row["id"] == 2:
                    raise StepFailed("routing")
                row["metrics"] = {"extract.wns": row["params"]["place.density"], "place.hpwl_um": 42}
                return tune.goals.assess(row, job.goals)
            job.evaluate = evaluate
            result = job.run(resume=resume)
            self.assertEqual(len(sampler.study.trials), job.limit)
            self.assertEqual(sampler.study.trials[1].state, TrialState.FAIL)
            self.assertLessEqual(result["winner"], job.limit)
            return json.loads((self.wd / "tuning.json").read_text())
        self.assertEqual(run(False), run(True))

    def test_continuous_sampling(self):
        spec = dict(tune.read_spec(EXAMPLE), space={"place.density": {"low": 0.4, "high": 0.6}})
        sampler = tune.Campaign(DESIGN, spec, self.wd).sampler()
        self.assertTrue(0.4 <= sampler.ask(1)["place.density"] <= 0.6)
