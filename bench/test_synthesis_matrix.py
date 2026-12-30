"""Offline integrity checks for the published synthesis experiment."""
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import synthesis_matrix as m


class SynthesisMatrix(unittest.TestCase):
    def test_require_measured_timing(self):
        for bad in ("", "MATRIX 8 2 30 1 0", "MATRIX 10 0 30 1 0", "MATRIX 10 2 30 inf 0",
                    "MATRIX 10 2 30 nan 0", "MATRIX 10 2 30 1e30 0", "MATRIX 10 2 30 1 0\nMATRIX 10 2 30 1 0"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                m.measurement(bad, 10)
        self.assertEqual(m.measurement("MATRIX 10 2 30 -1 -2", 10)["setup_slack_ns"], -1)

    def test_placement_requires_independent_evidence(self):
        mapped = "MATRIX 10 2 30 1 0\n"
        placed = "PLACED 10 2 30 -0.5 -1"
        self.assertEqual(m.measurement(mapped + placed, 10, "PLACED")["tns_ns"], -1)
        self.assertEqual(m.measurement(mapped + placed, 10)["setup_slack_ns"], 1)
        for bad in ("", placed + "\n" + placed, "PLACED 5 2 30 0 0", "PLACED 10 2 30 nan 0",
                    "PLACED 10 2 30 -1 -inf", "PLACED 10 2 30 -1 1", "PLACED 10 0 30 0 0"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                m.measurement(mapped + bad, 10, "PLACED")

    def test_repair_preserves_prior_stages(self):
        prefix = "MATRIX 10 2 30 1 0\nPLACED 10 2 30 -2 -2\n"
        valid = "REPAIRED 10 3 40 -0.5 -1\n"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            log = folder/"judge.log"
            for suffix in ("", valid * 2, "REPAIRED 5 3 40 1 0", "REPAIRED 10 3 40 inf 0"):
                log.write_text(prefix + suffix)
                row = {}
                with self.subTest(suffix=suffix), patch.object(m, "run"), self.assertRaises(ValueError):
                    m.judge(row, folder, {}, 10, True)
                self.assertEqual(row["setup_slack_ns"], 1)
                self.assertEqual(row["placed"]["setup_slack_ns"], -2)
                self.assertNotIn("repaired", row)
            log.write_text(prefix)
            for failure in (subprocess.TimeoutExpired("openroad", 900), subprocess.CalledProcessError(1, "openroad")):
                row = {}
                with patch.object(m, "run", side_effect=failure), self.assertRaises(type(failure)):
                    m.judge(row, folder, {}, 10, True)
                self.assertEqual(row["placed"]["tns_ns"], -2)
                self.assertNotIn("repaired", row)
            with patch.object(m, "run"):
                row = {}
                m.judge(row, folder, {}, 10, False)
                self.assertEqual((folder/"judge.tcl").read_text(), m.JUDGE)
                self.assertNotIn("repaired", row)
                log.write_text(prefix + valid)
                m.judge(row, folder, {}, 10, True)
                self.assertEqual((folder/"judge.tcl").read_text(), m.JUDGE + m.REPAIR)
                self.assertEqual(row["repaired"]["setup_slack_ns"], -0.5)

    def test_published_repair(self):
        root = Path(__file__).parent
        original = json.loads((root/"results/synthesis-3.1.json").read_text())
        report = json.loads((root/"results/synthesis-repair-3.1.json").read_text())
        self.assertEqual(report["judge_sha256"], hashlib.sha256((m.JUDGE + m.REPAIR).encode()).hexdigest())
        self.assertIn("sky130_fd_sc_hd__lpflow_*", report["repair_dont_use"])
        for key in ("tools", "pdk", "corner"):
            self.assertEqual(report[key], original[key])
        self.assertIn(m.repair_table(report["results"]), (root/"synth/repair.md").read_text())
        self.assertEqual(len(report["results"]), len(original["results"]))
        for row, before in zip(report["results"], original["results"]):
            repaired = row.pop("repaired")
            self.assertEqual(row, before)
            self.assertEqual(repaired["period_ns"], row["period_ns"])
            self.assertGreater(repaired["cells"], 0)
            self.assertTrue(0 < repaired["area_um2"] < math.inf)
            self.assertTrue(math.isfinite(repaired["setup_slack_ns"]))
            self.assertTrue(-math.inf < repaired["tns_ns"] <= 0)
            self.assertEqual(repaired["setup_slack_ns"] < 0, repaired["tns_ns"] < 0)

    def test_committed_inputs_and_measurements(self):
        path = Path(__file__).with_name("results")/"synthesis-3.1.json"
        report = json.loads(path.read_text())
        self.assertEqual(report["tools"], m.TOOLS)
        self.assertEqual(report["judge_sha256"], hashlib.sha256(m.JUDGE.encode()).hexdigest())
        rows = report["results"]
        expected = {(d, r) for d in m.DESIGNS for r in m.RECIPES}
        self.assertEqual(len(rows), len(expected))
        self.assertEqual({(r["design"], r["recipe"]) for r in rows}, expected)
        self.assertIn(m.comparison_table(rows), (path.parents[1]/"synth/README.md").read_text())
        for design in m.DESIGNS:
            group = [r for r in rows if r["design"] == design]
            for r in group:
                self.assertEqual(r["status"], "measured")
                self.assertEqual(r["floorplan"], m.PLACEMENT[design])
                self.assertEqual(r["placed"]["period_ns"], r["period_ns"])
                for stage in (r, r["placed"]):
                    self.assertGreater(stage["cells"], 0)
                    self.assertTrue(0 < stage["area_um2"] < math.inf)
                    self.assertTrue(math.isfinite(stage["setup_slack_ns"]))
                    self.assertTrue(-math.inf < stage["tns_ns"] <= 0)
                    self.assertEqual(stage["setup_slack_ns"] < 0, stage["tns_ns"] < 0)
                self.assertEqual(r["inputs"], group[0]["inputs"])
                self.assertEqual(r["period_ns"], group[0]["period_ns"])
                self.assertRegex(r["netlist"], "^[0-9a-f]{64}$")
                self.assertTrue(r["scripts"])
                self.assertEqual(r["requested"], m.RECIPES[r["recipe"]])
                if r["recipe"] == "sipath":
                    self.assertIn(r["settings"]["abc_recipe"] + ".abc", r["scripts"])
                    self.assertEqual(r["settings"]["equiv"], "off")
                else:
                    for k, v in r["requested"].items():
                        self.assertEqual(r["settings"]["map_corner" if k == "SYNTH_CORNER" else k], v)


if __name__ == "__main__":
    unittest.main()
