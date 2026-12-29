"""Offline checks of the placement sensitivity experiment."""
import json
import math
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import synthesis_floorplans as sweep
import synthesis_matrix as m

ROOT = Path(__file__).parent
SOURCE = ROOT/"results/synthesis-3.1.json"


class SynthesisFloorplans(unittest.TestCase):
    def test_source_must_be_complete_and_match(self):
        ref = json.loads(SOURCE.read_text())
        for rows in ([], ref["results"][1:], ref["results"] * 2,
                     [dict(ref["results"][0], status="failed")]):
            with self.assertRaises(ValueError):
                sweep.validate_source(dict(ref, results=rows), ref["pdk"])
        for change in (dict(judge_sha256="changed"), dict(pdk="changed"), dict(tools={}), dict(corner="tt")):
            with self.assertRaises(ValueError):
                sweep.validate_source(dict(ref, **change), ref["pdk"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"gcd8/sipath/run/synth/0/gcd8.synth.v"
            path.parent.mkdir(parents=True)
            path.write_text("different")
            row = next(r for r in ref["results"] if r["recipe"] == "sipath")
            with self.assertRaisesRegex(ValueError, "changed mapped netlist"):
                sweep.netlist(Path(tmp), row, "gcd8")

    def test_replay_checks_mapped_and_reference_placement(self):
        work = dict(top="gcd8", clock_port="clk", clock_period_ns=10, sdc="constraints.sdc")
        log = "Placement target density: 0.6000\nMATRIX 10 2 30 1 0\nPLACED 10 2 30 -1 -2\n"
        row = dict(m.measurement(log, 10), design="gcd8", placed=m.measurement(log, 10, "PLACED"))

        def run(cmd, folder, *_):
            (folder/"judge.log").write_text(log)

        with tempfile.TemporaryDirectory() as tmp, patch.object(m, "run", run):
            for k, change in enumerate((dict(cells=3), dict(placed={}))):
                with self.assertRaisesRegex(ValueError, "differs from the source"):
                    sweep.measure(Path(tmp)/str(k), dict(row, **change), work, "lib", "net", m.PLACEMENT["gcd8"])
            with self.assertRaisesRegex(ValueError, "unconfirmed placement density"):
                sweep.measure(Path(tmp)/"adjusted", row, work, "lib", "net", sweep.plans("gcd8")["plus5"])

    def test_failures_and_ties_cannot_claim_a_reversal(self):
        values = [{"setup_slack_ns": x} for x in (2, -1, 3, 4, 5)]
        row = dict(design="gcd8", recipe="a", netlist="hash")
        with patch.object(sweep, "measure", side_effect=[values[0], subprocess.TimeoutExpired("judge", 1),
                                                       *values[2:]]):
            failed = sweep.replay("net", ROOT, row, {}, "lib")
        self.assertIn("error", failed["placements"]["plus5"])
        self.assertEqual(failed["placements"]["larger"], values[-1])
        self.assertIsNone(sweep.slacks(failed))
        peer = dict(row, recipe="b", placements={k: {"setup_slack_ns": 2} for k in sweep.plans("gcd8")})
        self.assertEqual(sweep.reversals([failed, peer]), [])
        self.assertIn("incomplete", sweep.table([failed, peer]))
        failed["placements"]["plus5"] = values[0]
        self.assertEqual(sweep.reversals([failed, peer]), [])  # equal or better
        failed["placements"]["plus5"] = values[1]
        self.assertEqual(sweep.reversals([failed, peer]), [["gcd8", "a", "b"]])

    def test_published_sweep(self):
        ref = json.loads(SOURCE.read_text())
        report = json.loads((ROOT/"results/synthesis-floorplans-3.1.json").read_text())
        sweep.validate_source(ref, report["pdk"])
        self.assertEqual(report["source_sha256"], m.flows.sha256(SOURCE))
        self.assertEqual(report["judge_sha256"], ref["judge_sha256"])
        self.assertEqual(report["openroad"], m.TOOLS["lln-openroad"])
        self.assertEqual(report["corner"], ref["corner"])
        self.assertEqual(report["floorplans"], {d: sweep.plans(d) for d in m.DESIGNS})
        self.assertEqual(len(report["results"]), len(ref["results"]))
        for row, old in zip(report["results"], ref["results"]):
            for key in ("design", "recipe", "netlist"):
                self.assertEqual(row[key], old[key])
            self.assertEqual(row["placements"]["reference"],
                             dict(old["placed"], target_density=old["floorplan"]["density"]))
            self.assertEqual(set(row["placements"]), set(sweep.plans(row["design"])))
            for label, placed in row["placements"].items():
                self.assertEqual(placed["target_density"], sweep.plans(row["design"])[label]["density"])
                for key in ("period_ns", "cells", "area_um2"):
                    self.assertEqual(placed[key], old[key])
                self.assertTrue(math.isfinite(placed["setup_slack_ns"]))
                self.assertTrue(-math.inf < placed["tns_ns"] <= 0)
                self.assertEqual(placed["setup_slack_ns"] < 0, placed["tns_ns"] < 0)
        self.assertIn(sweep.table(report["results"]), (ROOT/"synth/floorplans.md").read_text())
