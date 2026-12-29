"""Offline integrity checks for the published synthesis experiment."""
import hashlib
import json
import math
from pathlib import Path
import unittest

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
