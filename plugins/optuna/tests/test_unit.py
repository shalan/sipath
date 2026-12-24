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
