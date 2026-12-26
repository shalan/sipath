"""Exercise selected-chain export and rejection of damaged provenance."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sipath import experiments, fingerprint, tune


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
                          campaign=dict(spec=dict(objectives={"place.hpwl_um": "min"}, max_trials=2,
                                                  space={"place.density": [0.5]}),
                                        priorities=["place.hpwl_um"]))

    def export(self):
        (self.run / "graph.json").write_text(json.dumps(self.graph))
        (self.root / "tuning.json").write_text(json.dumps(self.study))
        return experiments.export(self.root)

    def test_completion_version_and_additive_metadata(self):
        # Captured with the unversioned writer on 5b17ea6. This also fixes the v1 digest inputs.
        old = dict(attempted=1, reason="exhausted", digest="eedacc6794fe1686")
        current = tune.completion(self.study)
        self.assertEqual(current, old)  # The original reader checks whole-record equality.
        self.study["completion"] = old
        self.assertEqual(self.export()["attempted"], 1)
        self.study["completion_version"] = 1
        for record in (current, dict(current, metadata={"note": "future optional field"})):
            with self.subTest(record=record):
                self.study["completion"] = record
                result = self.export()
                self.assertEqual(result["schema"], "sipath.experiments/v1")
                self.assertEqual(result["attempted"], 1)
        # A future writer may also add a field that earlier reports lack.
        del self.study["completion_version"]
        self.study["completion"] = old
        with patch.object(tune, "completion", return_value=dict(current, note="new")) as writer:
            self.export()
            writer.assert_called_once_with(self.study, version=1)

    def test_completion_rejects_unknown_versions_and_incomplete_evidence(self):
        self.study["completion_version"] = 1
        with self.assertRaisesRegex(ValueError, "completion record"):
            self.export()
        saved = self.study["completion"] = tune.completion(self.study)
        for version in (0, 2, True, 1.0, "1", None):
            self.study["completion_version"] = version
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "unsupported.*version"):
                self.export()
        del self.study["completion_version"]
        for versioned in (False, True):
            if versioned:
                self.study["completion_version"] = 1
            for key in ("attempted", "reason", "digest"):
                self.study["completion"] = {k: v for k, v in saved.items() if k != key}
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "completion record"):
                    self.export()
            for bad in (dict(attempted=2), dict(attempted=1.0), dict(attempted=True), dict(reason="max_trials"), dict(digest="")):
                self.study["completion"] = dict(saved, **bad)
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "completion record"):
                    self.export()

    def test_truncated_duplicate_has_no_missing_graph(self):
        spec = self.study["campaign"]["spec"]
        spec["backend"] = "random"
        self.study["trials"].append(dict(self.row, id=2, reused_from=1))
        saved = self.study["completion"] = tune.completion(self.study)
        result = self.export()
        self.assertEqual((result["attempted"], len(result["trials"])), (2, 1))
        self.study["trials"].pop()
        for completion in (saved, dict(saved, attempted=1), None):
            self.study["completion"] = completion
            with self.assertRaisesRegex(ValueError, "completion record"):
                self.export()
        # Even without a completion record the built-in samplers have known lengths.
        del self.study["completion"]
        with self.assertRaisesRegex(ValueError, "random trial history"):
            self.export()

    def test_grid_exhaustion_and_truncated_legacy_studies(self):
        spec = self.study["campaign"]["spec"]
        self.assertEqual(self.export()["attempted"], 1)  # one possible point, budget two
        spec["space"].update({"place.seed": dict(low=1, high=3),
                              "place.density": dict(low=0.5, high=0.8, step=0.1)})
        spec["max_trials"] = 100
        self.assertEqual(tune.space.grid_size(spec["space"]), 12)
        with self.assertRaisesRegex(ValueError, "grid trial history"):
            self.export()
        self.study["completion"] = tune.completion(self.study)
        with self.assertRaisesRegex(ValueError, "grid trial history"):
            self.export()
        spec["space"] = {"place.density": [0.5, 0.6]}
        spec["max_trials"] = 1
        del self.study["completion"]
        self.assertEqual(self.export()["attempted"], 1)  # budget binds first

    def test_plugin_exhaustion_requires_evidence(self):
        self.study["campaign"]["spec"]["backend"] = "plugin"
        with self.assertRaisesRegex(ValueError, "resume"):
            self.export()
        record = self.study["completion"] = tune.completion(self.study)
        self.assertEqual(self.export()["attempted"], 1)
        for bad in (dict(record, attempted=True), dict(record, reason="max_trials"), dict(record, digest="")):
            self.study["completion"] = bad
            with self.assertRaisesRegex(ValueError, "completion record"):
                self.export()
        self.study["completion"] = record
        self.row["status"] = "pruned"
        with self.assertRaisesRegex(ValueError, "completion record"):
            self.export()

    def test_missing_signoff_does_not_become_verified(self):
        self.assertEqual(self.export()["trials"][0]["status"], "unverified")
        self.assertEqual(experiments.export(self.run, target=True)["schema"], "sipath.profile/v1")
        self.odb.write_text("new")
        with self.assertRaisesRegex(ValueError, "artifacts"):
            self.export()

    def test_technology_comes_from_the_graph(self):
        old = self.export()["profile"]["technology"]
        self.assertEqual(old, fingerprint.digest({}))  # a graph from before the identity was recorded
        self.graph["inputs"]["pdk"]["technology"] = "0123456789abcdef"
        self.assertEqual(self.export()["profile"]["technology"], "0123456789abcdef")

    def test_changed_or_mixed_inputs_stop_the_export(self):
        sdc = self.root / "chip.sdc"
        sdc.write_text("create_clock -period 10")
        self.graph["inputs"]["files"] = {str(sdc): fingerprint.file_hash(sdc)}
        self.export()
        sdc.write_text("create_clock -period 5")
        for call in (self.export, lambda: experiments.export(self.run, target=True)):
            with self.assertRaisesRegex(ValueError, "changed input chip.sdc"):
                call()
        sdc.unlink()
        with self.assertRaisesRegex(ValueError, "changed input chip.sdc"):
            self.export()
        self.graph["inputs"]["files"] = {}
        self.a["input_digest"] = "b"  # a step that ran on other inputs
        with self.assertRaisesRegex(ValueError, "mixed input"):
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
        campaign["spec"].update(objectives={"place.wns": "max"}, backend="random")
        self.row["metrics"] = {"place.wns": -0.5}
        self.study["trials"].append(dict(self.row, id=2, reused_from=1))
        with patch.object(experiments.verdict, "verify", return_value={
                "verification": "passed", "execution": "completed", "checks": {"setup": {"status": "passed"}}}):
            result = self.export()
            self.assertEqual(len(result["trials"]), 1)
            self.assertEqual(result["trials"][0]["metrics"]["place.wns"], -0.5)
            self.assertNotIn(str(self.root), json.dumps(result))
        self.row["status"] = "failed"
        self.study["trials"].pop()  # failed trials are not reused
        campaign["spec"]["max_trials"] = 1
        item = self.export()["trials"][0]
        self.assertEqual(item["status"], "failed")
        self.assertEqual(item["metrics"], {})

    def test_repeated_point_of_a_staged_study(self):
        # Trial 1 is pruned. Its point comes back twice, shares its directory and is promoted once.
        self.row.update(status="pruned", metrics={})
        final = dict(self.row, id=2, status="feasible", metrics={"place.hpwl_um": 55})
        self.study["trials"] += [final, dict(self.row, id=3)]
        self.study["campaign"]["spec"].update(max_trials=3, backend="random", stages=[{"through": "floorplan"}])
        result = self.export()
        self.assertEqual([(t["trial"], t["metrics"]) for t in result["trials"]], [(2, {"place.hpwl_um": 55})])
        self.assertEqual(result["attempted"], 3)
        final["params"] = {"place.density": 0.6}
        with self.assertRaisesRegex(ValueError, "directory"):
            self.export()
        final["params"] = self.row["params"]
        del self.study["campaign"]["spec"]["stages"]
        with self.assertRaisesRegex(ValueError, "directory"):
            self.export()

    def test_staged_seed_keeps_its_origin_when_a_later_proposal_wins(self):
        point = {"params": self.row["params"], "source": "a" * 64}
        self.study["campaign"]["spec"].update(max_trials=3, backend="random", stages=[{"through": "floorplan"}],
                                               initial_trials=[point])
        final = dict(self.row, id=2)
        self.row.update(status="pruned", metrics={}, initial_source=point["source"])
        repeat = dict(final, id=3, reused_from=2)
        self.study["trials"].extend([final, repeat])
        observation, = self.export()["trials"]
        self.assertEqual(observation["trial"], 2)
        self.assertEqual(observation["initial_source"], point["source"])
        self.assertEqual(observation["proposal_trials"], [1, 2, 3])
        repeat["reused_from"] = 3
        with self.assertRaisesRegex(ValueError, "invalid reused"):
            self.export()
        repeat["reused_from"] = 2
        final["reused_from"] = 1  # would hide its measurement behind the pruned trial
        with self.assertRaisesRegex(ValueError, "reused trial differs"):
            self.export()
        del final["reused_from"]
        self.row["initial_source"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "initial point"):
            self.export()

    def test_retry_that_replaced_a_tuned_parameter(self):
        self.a["params"] = {"density": 0.7}
        with self.assertRaisesRegex(ValueError, "parameter"):
            self.export()
        self.a["retry_of"] = "place.0"
        item = self.export()["trials"][0]
        self.assertEqual((item["status"], item["replaced"], item["metrics"]), ("unverified", {"place.density": 0.7}, {}))

    def test_failed_trial_with_a_passed_run(self):
        self.row.update(status="failed")
        with patch.object(experiments.verdict, "verify", return_value={
                "verification": "passed", "execution": "completed", "checks": {}}):
            with self.assertRaisesRegex(ValueError, "its run passed"):
                self.export()
            self.row.update(status="pruned")  # a stage can end after signoff
            self.assertEqual(self.export()["trials"][0]["status"], "pruned")
