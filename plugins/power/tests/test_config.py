"""Plugin installation, schemas and clock binding."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sipath_power import register
from sipath_power.config import resolve

from sipath import designfile, registry


class ConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sdc = self.root / "design.sdc"
        self.sdc.write_text("create_clock -period 10.0 [get_ports clk]\n")
        (self.root / "power-image.id").write_text("sha256:" + "a" * 64)
        (self.root / "tb.sv").write_text("module tb; endmodule")
        self.options = {"testbench": "tb.sv", "sim_top": "tb", "vcd_scope": "tb.dut"}
        self.design = SimpleNamespace(extensions={"power": self.options}, top="chip", sdc=str(self.sdc),
                                      clock_ports=["clk"])
        c = SimpleNamespace(name="tt", liberty="cells.lib")
        self.pdk = SimpleNamespace(typical=lambda: c, analysis_corners=lambda: [c])

    def cfg(self):
        return resolve(self.design, self.pdk)

    def test_docker_parent_matches_the_qualified_multiarch_image(self):
        plugin = Path(__file__).resolve().parents[1]
        lock = json.loads((plugin.parents[1] / "sipath/toolchain.json").read_text())
        recipe = (plugin / "docker/Dockerfile").read_text()
        stages = [line.split()[1] for line in recipe.splitlines() if line.startswith("FROM ")]
        self.assertEqual(stages[-1], lock["images"]["sipath"]["ref"])

    def test_minimum_coverage(self):
        self.assertEqual(self.cfg().min_coverage, 1.0)
        self.options["min_coverage"] = 0.98
        self.assertEqual(self.cfg().min_coverage, 0.98)
        for value in [0, -1, 1.01, float("nan"), float("inf"), False]:
            self.options["min_coverage"] = value
            with self.assertRaisesRegex(ValueError, "min_coverage"):
                self.cfg()

    def test_entry_points_without_explicit_import(self):
        data = json.loads(subprocess.check_output([sys.executable, "-m", "sipath", "plugins"], text=True))
        self.assertTrue({"power_profile", "power_activity"} <= set(data["steps"]))
        self.assertIn("power", data["extensions"])
        register()
        steps = registry.builtin_steps()
        self.assertTrue(steps["power_activity"].tool)
        self.assertTrue(steps["power_profile"].layout_read_only)
        self.assertEqual(steps["power_profile"].requires, {"power_activity", "parasitics"})

    def test_examples(self):
        for design in (Path(__file__).resolve().parents[1] / "examples").glob("*_power.yaml"):
            d, flow = designfile.load(str(design))
            self.assertIn("power", d.extensions)
            self.assertEqual([s["step"] for s in flow[-4:]],
                             ["extract", "power_activity", "power_profile", "signoff"])

    def test_defaults_and_clock_choice(self):
        cfg = self.cfg()
        self.assertEqual((cfg.top, cfg.period_ns, cfg.corner, cfg.modes), ("chip", 10, "tt", ("average",)))
        self.assertEqual(cfg.testbench, str(self.root / "tb.sv"))
        self.assertEqual(cfg.cycle_origin, "rising_edge")
        self.assertFalse(cfg.keep_cycle_saif)
        self.design.clock_ports.append("slow")
        with self.sdc.open("a") as f:
            f.write("create_clock -period 31.25 [get_ports slow]\n")
        with self.assertRaisesRegex(ValueError, "clock ports"):
            self.cfg()
        self.options.update(clock="slow", modes=["glitch"])
        self.assertEqual(self.cfg().period_ns, 31.25)
        self.assertEqual(self.cfg().modes, ("average", "peak", "glitch"))
        self.options["period_ns"] = 1
        with self.assertRaisesRegex(ValueError, "disagrees"):
            self.cfg()

    def test_unresolved_period(self):
        self.sdc.write_text("create_clock -period $period [get_ports clk]")
        with self.assertRaisesRegex(ValueError, "period_ns"):
            self.cfg()
        self.options["period_ns"] = 25
        self.assertEqual(self.cfg().period_ns, 25)

    def test_bound_period_and_self_contained_inputs(self):
        self.sdc.write_text("set period 12.5\ncreate_clock -period $period [get_ports clk]\n")
        self.assertEqual(self.cfg().period_ns, 12.5)
        for content in ('`include "hidden.svh"', 'initial $readmemh("vectors.hex", data);'):
            (self.root / "tb.sv").write_text(content)
            with self.assertRaisesRegex(ValueError, "self-contained"):
                self.cfg()

    def test_bad_values_and_missing_files(self):
        for key, value in [("testbench", "unknown"), ("sources", ["missing.sv"]), ("sim_top", "--bad"),
                           ("vcd_scope", ""), ("clock", "bad"), ("corner", "ss"), ("peak_budget_w", 1),
                           ("modes", ["fast"]), ("max_cycles", 0), ("timeout_s", False),
                           ("bad_flag", True), ("allow_partial", 1), ("sources", None),
                           ("cycle_origin", "guess"), ("keep_cycle_saif", 1)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                resolve(SimpleNamespace(**{**vars(self.design),
                        "extensions": {"power": {**self.options, key: value}}}), self.pdk)
        (self.root / "power-image.id").write_text("image:latest")
        with self.assertRaisesRegex(ValueError, "immutable"):
            self.cfg()

    def test_bad_scope(self):
        item = {"name": "block", "vcd_scope": "tb.dut.u", "netlist_instance": "v"}
        self.options["scopes"] = [item]
        with self.assertRaisesRegex(ValueError, "must match"):
            self.cfg()
        item["netlist_instance"] = "u"
        self.options["scopes"] = [item, item]
        with self.assertRaisesRegex(ValueError, "unique"):
            self.cfg()
