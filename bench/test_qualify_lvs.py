from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from bench import qualify_lvs as lv


class Probe(unittest.TestCase):
    def test_tool_failure_cannot_qualify_as_a_negative_control(self):
        with tempfile.TemporaryDirectory() as td:
            report = Path(td) / "a.lvsdb"
            r = SimpleNamespace(rc=0, output="Netlists don't match", timed_out=False)
            self.assertEqual(lv.classify(r, report), "tool_error")
            report.write_text("example")
            self.assertEqual(lv.classify(r, report), "mismatch")
            r.timed_out = True
            self.assertEqual(lv.classify(r, report), "timeout")
            r.timed_out, r.rc = False, 1
            self.assertEqual(lv.classify(r, report), "tool_error")
            r.rc, r.output = 0, "Netlists match"
            self.assertEqual(lv.classify(r, report), "match")
            r.output += " Netlists don't match"
            self.assertEqual(lv.classify(r, report), "no_verdict")

    def test_open_is_inside_wrapper(self):
        src = ".SUBCKT " + lv.WRAPPER + " a b y\nXu a b g g v v y sky130_fd_sc_hd__nor2_1\n.ENDS\n"
        got, changed = lv.damage(src, lv.WRAPPER)
        self.assertEqual(changed, "Xu")
        self.assertEqual(got, src.replace("Xu a ", "Xu LVS_PROBE_OPEN "))

    def test_only_true_parallel_transistors_are_combined(self):
        cell = ".subckt a in out vss\n"
        for index, node in enumerate(["internal", "internal", "different"]):
            cell += f"X{index} out in {node} vss sky130_fd_pr__nfet_01v8 w=650000u l=150000u\n"
        cell += ".ends\n"
        ref = lv.spice_reference(cell, "a", cell)
        self.assertIn("W=1.3", ref)
        self.assertIn("different", ref)
        self.assertIn("W=0.65", ref)
        self.assertNotEqual(lv.damage(ref, "a")[0], ref)
        with self.assertRaises(ValueError):
            lv.spice_reference(cell, "a", cell.replace("in out", "out in"))
        with self.assertRaises(ValueError):
            lv.spice_reference(cell.replace("650000u", "nan"), "a", cell)
