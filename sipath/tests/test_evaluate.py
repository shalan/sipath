"""Evaluator-owned receipts and real verdict processing on small recorded graphs."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sipath import evaluate
from sipath.fingerprint import file_hash


class Evaluation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.policy = dict(baseline=self.run_record("base"), rank=["setup_ns", "cell_area_um2"], require=[])

    def run_record(self, name, *, setup=1.0, area=22, change=None, report_change=None):
        root = self.root / name
        root.mkdir()
        attempts, steps = [], {}

        def save(a, key, text):
            path = root / key
            path.write_text(text)
            a["artifacts"][str(path)] = file_hash(str(path))
            return str(path)

        def stage(op, **metrics):
            key = op + ".0"
            a = dict(id=key, step=op, status="selected", operation=op, params={}, metrics=metrics,
                     parent=attempts[-1]["id"] if attempts else None, modifies_layout=op != "signoff",
                     input_digest="design", outputs={}, artifacts={})
            a["checkpoint"] = save(a, key, "checkpoint")
            steps[op] = dict(selected=key)
            attempts.append(a)
            return a

        sy = stage("synth")
        sy["outputs"]["equiv"] = dict(result="equivalent for 10 cycles from reset", depth=10)
        ex = stage("extract", parasitics="rcx", cell_area_um2=area, power_total_w=0.005)
        spefs = {"ss": save(ex, "ss.spef", "extracted")}
        ex["outputs"]["spef_corners"] = spefs
        so = stage("signoff", wns=999, whs=999)
        outputs = so["outputs"]
        for key in ("gds", "verilog", "def_"):
            outputs[key] = save(so, key, key)
        checks = [k for k in evaluate.GATES if k != "equivalence"] + ["harness"]
        timing = dict(spef_corners=spefs, spef_digests={"ss": file_hash(spefs["ss"])},
                      corners={"ss": dict(wns=setup, whs=0.1)}, expected_corners=["ss"],
                      sdc=dict(role="implementation", library_slew=False, clocks=[], digest="clock"),
                      drv_clean=True, drv_scope="core", drv_cap=0, drv_slew=0, drv_fanout=0,
                      unannotated_loaded=[], unconstrained=[])
        report = dict(checks=checks, required=checks, timing=timing, gds=dict(file=outputs["gds"]),
                      lvs=dict(match=True), drc=dict(count=0), density=dict(count=0), antenna=dict(violations=0),
                      harness=dict(skipped="no harness"), failures=[])
        report["pass"] = True
        if report_change:
            report_change(report)
        outputs["signoff"] = save(so, "signoff.json", json.dumps(report))
        graph = dict(design="chip", pdk="test", inputs=dict(digest="design"), attempts=attempts,
                     head=so["id"], steps=steps, verification={"verification": "passed"})
        if change:
            change(graph)
        (root / "graph.json").write_text(json.dumps(graph))
        return evaluate.receipt(name, root)

    def test_fixed_producers_and_ties(self):
        a = self.run_record("a", setup=1.2, area=25)
        b = self.run_record("b", setup=1.2, area=25)
        result = evaluate.compare(self.policy, [b, a, self.run_record("tie")])
        self.assertEqual(result["order"], ["a", "b", "base", "tie"], result)
        self.assertEqual(result["runs"][1]["values"]["setup_ns"], 1.2)
        self.assertEqual(result["runs"][1]["delta"]["cell_area_um2"], 3)
        self.assertEqual(result["runs"][1]["producers"]["setup_ns"]["corner"], "ss")
        self.assertEqual(evaluate.compare(self.policy, [a, b])["winner"], "a")
        # less than 1 ps of slack decides nothing: the smaller layout wins, and the baseline a tie
        noise = [self.run_record("noise", setup=1.0002), self.run_record("small", setup=0.9998, area=20)]
        result = evaluate.compare(self.policy, noise)
        self.assertEqual(result["order"], ["small", "base", "noise"])
        self.assertAlmostEqual(result["runs"][1]["delta"]["setup_ns"], 0.0002)
        with self.assertRaises(ValueError):
            evaluate.compare(dict(self.policy, rank=["wns"]), [])
        with self.assertRaises(ValueError):
            evaluate.compare(self.policy, [a, a])

    def test_reject_candidate(self):
        bad = [
            self.run_record("stamp", change=lambda g: g["attempts"][1].update(input_digest="another")),
            self.run_record("pdk", change=lambda g: g.update(pdk="other")),
            self.run_record("missing", setup=None),
            self.run_record("nan", area=float("nan")),
            self.run_record("failed", report_change=lambda r: r.update(failures=["lvs: mismatch"], **{"pass": False})),
            self.run_record("drc", report_change=lambda r: r["drc"].update(count=1)),
            self.run_record("negative", setup=-0.1),
            self.run_record("drv", report_change=lambda r: r["timing"].update(drv_slew=1)),
            self.run_record("equiv", change=lambda g: g["attempts"][0]["outputs"]["equiv"].update(
                result="inconclusive", accepted=True)),
            self.run_record("stale", report_change=lambda r: r["timing"]["spef_digests"].update(ss="other")),
            self.run_record("clock", report_change=lambda r: r["timing"]["sdc"].update(digest="other")),
            self.run_record("changed"),
            self.run_record("gds"),
        ]
        (self.root / "changed" / "graph.json").write_text("{}")
        (self.root / "gds" / "gds").write_text("different layout")
        result = evaluate.compare(self.policy, bad)
        self.assertEqual(result["order"], ["base"], result)
        self.assertTrue(all(r.get("reason") for r in result["runs"][1:]))
        self.assertIn("graph changed", result["runs"][-2]["reason"])
        self.assertIn("artifact integrity", result["runs"][-1]["reason"])

    def test_no_winner(self):
        candidate = self.run_record("candidate")
        stricter = dict(self.policy, require=["magic_drc"])
        self.assertIsNone(evaluate.compare(stricter, [candidate])["winner"])
        (self.root / "base" / "ss.spef").unlink()
        self.assertIsNone(evaluate.compare(self.policy, [candidate])["winner"])
