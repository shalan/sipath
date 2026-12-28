"""The standalone and SiPath reports must describe the same evidence."""
import csv
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from sipath_power.report import publish, section
from sipath_power.results import check, save, summarize

from sipath import report


class ReportTest(unittest.TestCase):
    def test_average_and_peak(self):
        for peak in (False, True):
            with self.subTest(peak=peak), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                dest = root / "power_profile" / "0"
                dest.mkdir(parents=True)
                p = {"internal_w": 0.2, "switching_w": 0.1, "leakage_w": 0.1, "total_w": 0.4}
                result = {"schema_version": 1, "design": "demo", "sim_top": "tb", "clock": "clk",
                          "vcd_scope": "tb.dut", "period_ns": 10, "corner": "tt", "warnings": [],
                          "average": p, "peak": {}, "cycles": [], "glitch": {}, "scopes": [],
                          "coverage": {"annotated_pins": 5, "fraction": 1, "unannotated_pins": 0},
                          "peak_budget_w": None, "min_coverage": 1.0, "tool_versions": {},
                          "window": {"start_ns": 5.0, "origin": "rising_edge"}}
                if peak:
                    summarize(result, p, p, [p], [p])
                check(result)
                save(dest, result)
                files = publish(dest, result, {k: str(root/k) for k in
                                               ("power_activity", "power_vcd", "power_saif")})
                self.assertEqual(json.loads(Path(files["JSON"]).read_text()), result)
                with Path(files["Average CSV"]).open() as f:
                    self.assertEqual(len(list(csv.reader(f))), 2)
                run = {"workdir": tmp, "chain": [{"outputs": {"power_files": files}}]}
                html = report.to_html(section(run), "demo")
                self.assertIn("supplied stimulus", html)
                self.assertIn('href="power_profile/0/power_result.json"', html)
                if peak:
                    ET.parse(files["Plot"])
                    self.assertIn('src="power_profile/0/power_cycles.svg"', html)
                    self.assertIn("glitch", html)
                else:
                    self.assertNotIn("power_cycles", html)
                run["chain"].append({"modifies_layout": True})
                self.assertEqual(section(run), "")
