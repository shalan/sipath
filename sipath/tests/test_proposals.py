"""The proposer has no authority over design, budget, metrics or verification."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from sipath import proposals as p

DESIGN = str(Path(__file__).resolve().parents[1] / "examples/gcd8.yaml")


class ProposalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.wd = Path(tmp.name) / "work"
        self.spec = dict(space={"place.density": [0.5, 0.6, 0.7]}, max_trials=2,
                         objectives={"signoff.wns": "max"})
        self.baseline = {"place.density": 0.5}
        self.point = dict(params={"place.density": 0.6}, source="a" * 64)
        self.doc = dict(schema="sipath.proposals/v1", target="b" * 16, candidates=[self.point])

    def run_job(self):
        return p.evaluate(DESIGN, self.spec, self.baseline, self.doc, self.wd)

    def test_document_is_data_only(self):
        bad = [dict(self.doc, objectives={}), dict(self.doc, target="../../x"), dict(self.doc, candidates=[]),
               dict(self.doc, candidates=[self.point] * 2)]
        for change in (dict(script="file.py"), dict(metrics={}), dict(source="../x"), dict(params=self.baseline),
                       dict(params={"place.density": 0.61}), dict(params={"signoff.enabled": False})):
            bad.append(dict(self.doc, candidates=[dict(self.point, **change)]))
        with patch.object(p.designfile, "prepare") as launch:
            for i, doc in enumerate(bad):
                self.doc = doc
                self.wd = self.wd.parent / str(i)
                with self.assertRaises(ValueError):
                    self.run_job()
                self.assertEqual(json.loads((self.wd / "evaluation.json").read_text())["status"], "rejected")
            launch.assert_not_called()

    def test_strict_json_and_policy(self):
        for raw in ['{"a":1,"a":2}', '{"x":NaN}', '{"x":1e999}', ' ' * (1024 * 1024 + 1)]:
            self.wd.write_text(raw)
            with self.assertRaises(ValueError):
                p.read(self.wd)
        self.wd = self.wd.parent / "policy"
        self.spec.update(objectives={"place.wns": "max"})
        with self.assertRaisesRegex(ValueError, "only signoff"):
            self.run_job()

    def test_fresh_target_and_workdir(self):
        f = Mock(inputs={"digest": "e" * 16})
        with patch.object(p.designfile, "prepare", return_value=(f, [], None)), \
                patch.object(p.designfile, "run_items") as run:
            with self.assertRaisesRegex(ValueError, "trusted worker inputs"):
                self.run_job()
            f.close.assert_called_once()
            run.assert_not_called()
            with self.assertRaises(FileExistsError):
                self.run_job()

    def test_baseline_must_qualify_and_wins_ties(self):
        with patch.object(p, "_execute", return_value=dict(id=0, status="failed")) as execute:
            result = self.run_job()
            self.assertEqual(execute.call_count, 1)
            self.assertIsNone(result["winner"])
        for i, value in ((0, 2.0), (0, 2.0004), (1, 2.001), (1, 3.0)):  # slacks rank to 1 ps
            self.wd = self.wd.parent / f"tie-{value}"
            with patch.object(p, "_execute", side_effect=[
                    dict(id=0, status="feasible", metrics={"signoff.wns": 2}),
                    dict(id=1, status="feasible", metrics={"signoff.wns": value})]) as execute:
                self.assertEqual(self.run_job()["winner"], i)
                self.assertEqual(execute.call_count, 2)

    def test_failed_candidate_and_interruption(self):
        self.spec["max_trials"] = 3
        self.doc["candidates"].append(dict(params={"place.density": 0.7}, source="c" * 64))
        rows = [dict(id=0, status="feasible", metrics={"signoff.wns": 2}), dict(id=1, status="failed", metrics={}),
                dict(id=2, status="feasible", metrics={"signoff.wns": 3})]
        with patch.object(p, "_execute", side_effect=rows):
            self.assertEqual(self.run_job()["winner"], 2)
        self.wd = self.wd.parent / "stopped"
        with patch.object(p, "_execute", side_effect=[rows[0], KeyboardInterrupt]):
            result = self.run_job()
        self.assertEqual((result["status"], result["winner"], len(result["trials"])), ("cancelled", None, 1))
        self.assertEqual(json.loads((self.wd / "evaluation.json").read_text())["status"], "cancelled")

    def test_selected_evidence_and_worst_corner(self):
        target = self.doc["target"]
        gates = {g: dict(required=True, status="passed") for g in p.GATES}
        verified = dict(execution="completed", verification="passed", checks=gates)
        common = dict(checkpoint="cp", artifacts={"cp": "digest", "rpt": "digest"},
                      input_digest=target, status="selected")
        place = dict(common, step="place", id="place.0", params={"density": 0.6})
        sign = dict(common, step="signoff", id="signoff.0", operation="signoff", outputs={"signoff": "rpt"},
                    metrics=dict(wns=99, sta_wns_tt=3, sta_wns_ss=1))
        goals = p.tune_goals.Goals(self.spec["objectives"], {})
        with patch.object(p, "run_chain", return_value=[place, sign]), \
                patch.object(p.verdict, "verify", return_value=verified) as check:
            row = p.assess(self.point, {}, target, goals)
            check.assert_called_once_with({}, require_digests=True)
            self.assertEqual(row["metrics"], {"signoff.wns": 1})
            self.assertEqual(row["producers"], {"signoff.wns": "signoff.0"})
            place["outputs"] = dict(equiv=dict(result="equivalent for 10 cycles from reset"))
            self.assertEqual(p.assess(self.point, {}, target, goals)["status"], "feasible")
            place["outputs"]["equiv"].update(result="inconclusive (timeout)", on_timeout="pass")
            row = p.assess(self.point, {}, target, goals)
            self.assertEqual((row["status"], row["reason"]),
                             ("failed", "equivalence was not established: inconclusive (timeout)"))
            del place["outputs"]
            place["params"]["density"] = 0.7  # a step's own retry can replace it: this candidate fails, not the run
            row = p.assess(self.point, {}, target, goals)
            self.assertEqual((row["status"], row["metrics"]), ("failed", {}))
            self.assertIn("did not apply place.density=0.6, it ran with 0.7", row["reason"])
            gates["drc"]["status"] = "skipped"
            self.assertEqual(p.assess(self.point, {}, target, goals)["status"], "failed")
