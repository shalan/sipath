"""Offline integrity checks for the published synthesis experiment."""
import hashlib
import json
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

    def test_committed_inputs_and_measurements(self):
        path = Path(__file__).with_name("results")/"synthesis-3.1.json"
        report = json.loads(path.read_text())
        self.assertEqual(report["tools"], m.TOOLS)
        self.assertEqual(report["judge_sha256"], hashlib.sha256(m.JUDGE.encode()).hexdigest())
        rows = report["results"]
        expected = {(d, r) for d in m.DESIGNS for r in m.RECIPES}
        self.assertEqual(len(rows), len(expected))
        self.assertEqual({(r["design"], r["recipe"]) for r in rows}, expected)
        for design in m.DESIGNS:
            group = [r for r in rows if r["design"] == design]
            for r in group:
                self.assertEqual(r["status"], "measured")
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
