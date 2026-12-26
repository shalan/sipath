"""Exercise selected-chain export and rejection of damaged provenance."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sipath import experiments, fingerprint


class ExperimentExport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run = self.root / "trial-0001"
        self.run.mkdir()
        self.odb = self.run / "layout.odb"
        self.odb.write_text("test")
        self.a = dict(id="place.0", operation="place", step="place", params={"density": 0.5},
                      metrics={"hpwl_um": 55}, outputs={}, status="selected", input_digest="a",
                      checkpoint=str(self.odb), artifacts={str(self.odb): fingerprint.file_hash(self.odb)})
        self.graph = dict(head="place.0", attempts=[self.a], steps={"place": {"selected": "place.0"}},
                          design="demo", pdk="test", inputs=dict(digest="a", files={}, pdk={}, tools="v1",
                                                                  code={}, config={}, plugin_code={}))
        self.row = dict(status="feasible", id=1, params={"place.density": 0.5}, directory="trial-0001",
                        metrics={"place.hpwl_um": 55})
        self.study = dict(status="completed", trials=[self.row],
                          campaign=dict(spec=dict(objectives={"place.hpwl_um": "min"}, max_trials=2),
                                        priorities=["place.hpwl_um"]))

    def export(self):
        (self.run / "graph.json").write_text(json.dumps(self.graph))
        (self.root / "tuning.json").write_text(json.dumps(self.study))
        return experiments.export(self.root)

    def test_missing_signoff_does_not_become_verified(self):
        self.assertEqual(self.export()["trials"][0]["status"], "unverified")
        self.assertEqual(experiments.export(self.run, target=True)["schema"], "sipath.profile/v1")
        self.odb.write_text("new")
        with self.assertRaisesRegex(ValueError, "artifacts"):
            self.export()

    def test_changed_params_measurements_or_study(self):
        self.row["params"]["place.density"] = 0.7
        with self.assertRaisesRegex(ValueError, "parameter"):
            self.export()
        self.row["params"]["place.density"] = 0.5
        self.row["metrics"]["place.hpwl_um"] = 0
        with self.assertRaisesRegex(ValueError, "measurement"):
            self.export()
        self.study["status"] = "running"
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.export()

    def test_signoff_uses_sta_and_preserves_failures(self):
        self.a.update(operation="signoff", metrics={"wns": 50, "sta_wns_ss": -0.5, "sta_wns_tt": 0.2})
        campaign = self.study["campaign"]
        campaign.update(priorities=["place.wns"])
        campaign["spec"]["objectives"] = {"place.wns": "max"}
        self.row["metrics"] = {"place.wns": -0.5}
        self.study["trials"].append(dict(self.row, id=2, reused_from=1))
        with patch.object(experiments.verdict, "verify", return_value={
                "verification": "passed", "execution": "completed", "checks": {"setup": {"status": "passed"}}}):
            result = self.export()
            self.assertEqual(len(result["trials"]), 1)
            self.assertEqual(result["trials"][0]["metrics"]["place.wns"], -0.5)
            self.assertNotIn(str(self.root), json.dumps(result))
        self.row["status"] = "failed"
        item = self.export()["trials"][0]
        self.assertEqual(item["status"], "failed")
        self.assertEqual(item["metrics"], {})
