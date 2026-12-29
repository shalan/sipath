"""OpenSTA report handling and conservative verdicts."""
import unittest

from sipath_power.openroad import parse_coverage, parse_power, scoped
from sipath_power.results import check, metrics, summarize


def power(value):
    return {"internal_w": value, "switching_w": 0, "leakage_w": 0, "total_w": value}


class ResultsTest(unittest.TestCase):
    def setUp(self):
        self.r = {"warnings": [], "average": power(7), "period_ns": 10,
                  "coverage": {"annotated_pins": 10, "fraction": 1.0}, "min_coverage": 1,
                  "peak_budget_w": None, "window": {"start_ns": 5.0}}

    def test_minimum_coverage_and_budget(self):
        self.r.update(peak_budget_w=480e-6, peak={"total_w": 470.40e-6})
        self.r["coverage"].update(annotated_pins=1, fraction=1/721)
        self.assertEqual(check(self.r), "inconclusive")
        self.assertIn("below", self.r["warnings"][-1])
        self.r.update(min_coverage=0.95, warnings=[])
        self.r["coverage"].update(annotated_pins=95, fraction=0.95)
        self.assertEqual(check(self.r), "passed")
        self.r["peak"]["total_w"] = 503.44e-6
        self.assertEqual(check(self.r), "failed")

    def test_real_format_and_invalid_reports(self):
        text = "Sequential 1 2 3 6\nTotal 2.0e-4 1.0e-4 4.0e-9 3.00004e-4 100.0%\n"
        self.assertEqual(parse_power(text)["switching_w"], .0001)
        for bad in ["", "Total 1 2", text + text, "Total 1 2 3 NaN", "Total 1 2 3 9"]:
            with self.assertRaises(ValueError):
                parse_power(bad)
        ann = parse_coverage("saif    3\nunannotated  1\nUnannotated pins:\n clkbuf/X\n")
        self.assertEqual((ann["fraction"], ann["unannotated"]), (0.75, ["clkbuf/X"]))
        for bad in ("", "saif 4\n", "saif 1\nunannotated 1"):
            with self.assertRaises(ValueError):
                parse_coverage(bad)

    def test_scope_requires_matching_descendants_and_activity(self):
        cells = " 1 2 3 6 u/a\n 2 2 1 5 u/sub/b\n 4 4 4 12 u_other/a\n"
        scopes = [{"netlist_instance": "."}, {"netlist_instance": "u"}]
        whole, block = scoped(scopes, power(30), cells, "saif 5\n saif u/a/D\n")
        self.assertEqual(whole["average"], power(30))
        self.assertEqual((block["instances"], block["average"]["total_w"]), (2, 11))
        with self.assertRaisesRegex(ValueError, "hierarchical"):
            scoped(scopes, {}, "1 2 3 6 u_other/a", "")
        with self.assertRaisesRegex(ValueError, "no SAIF pins"):
            scoped(scopes, {}, cells, " saif u_other/a/D")

    def test_peak_time_glitch_and_budget(self):
        summarize(self.r, power(2), power(2), list(map(power, [4, 9, 8])),
                  list(map(power, [2, 5, 2])))
        self.assertEqual(check(self.r), "passed")
        m = metrics(self.r)
        self.assertNotIn("power_total_w", m)
        self.assertEqual((m["power_peak_cycle"], m["power_peak_time_ns"], m["power_profile_cycles"]),
                         (1, 15, 3))
        self.assertEqual(self.r["cycles"][1]["glitch_raw"]["total_w"], 5)
        self.assertEqual((m["power_glitch_w"], m["power_glitch_ratio"]), (1, 1/7))
        self.r["peak_budget_w"] = 8
        self.assertEqual(check(self.r), "failed")

    def test_inconclusive_and_missing(self):
        self.r["coverage"]["annotated_pins"] = 0
        summarize(self.r, power(2), power(3), [power(4)], [power(1)])
        self.assertEqual(check(self.r), "inconclusive")
        self.assertEqual(self.r["cycles"][0]["glitch_w"], -1)
        self.assertEqual(len(self.r["warnings"]), 3)
        for totals, glitches in (([], []), ([power(1), power(2)], [power(3)])):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                summarize(self.r, power(1), power(1), totals, glitches)
