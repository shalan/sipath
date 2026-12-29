"""Nightly qualification with the installed plugin, real EDA tools and SKY130A."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sipath_power.activity import cycle_files, digest, trace_command, write_clock_gates
from sipath_power.annotation import read_activity
from sipath_power.config import resolve
from test_commands import VCD

from sipath import designfile, pdk

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@unittest.skipUnless(os.getenv("SIPATH_PLUGIN_LIVE") == "1", "set SIPATH_PLUGIN_LIVE=1 for physical signoff")
class LivePower(unittest.TestCase):
    def setUp(self):
        keep = os.environ.get("SIPATH_PLUGIN_KEEP")
        if keep:
            self.root = Path(tempfile.mkdtemp(dir=keep)).resolve()
        else:
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            self.root = Path(tmp.name).resolve()
        self.examples = self.root / "examples"
        shutil.copytree(EXAMPLES, self.examples)
        self.work = self.root / "run"

    def execute(self, design):
        cmd = [sys.executable, "-I", "-m", "sipath", "run", str(design), str(self.work), "-v"]
        if (self.work / "graph.json").exists():
            cmd.append("--resume")
        subprocess.run(cmd, check=True, timeout=1800)
        graph = json.loads((self.work / "graph.json").read_text())
        self.assertEqual(graph["verification"]["verification"], "passed")
        ids = {name: step["selected"] for name, step in graph["steps"].items()}
        selected = {a["step"]: a for a in graph["attempts"] if ids.get(a["step"]) == a["id"]}
        extraction = selected["extract"]
        activity, profile = selected["power_activity"], selected["power_profile"]
        self.assertFalse(activity["modifies_layout"] or profile["modifies_layout"])
        self.assertEqual(activity["checkpoint"], extraction["checkpoint"])
        self.assertEqual(digest(profile["checkpoint"]), digest(extraction["checkpoint"]))
        result = json.loads(Path(profile["outputs"]["power_result"]).read_text())
        self.assertEqual(result["extraction"]["attempt"], extraction["id"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["coverage"]["fraction"], 1)
        self.assertEqual(result["coverage"]["mapped_pins"], result["coverage"]["annotated_pins"])
        for mode in ("peak", "glitch"):
            self.assertFalse(list((Path(profile["dir"]) / mode).glob("*.saif")))
        self.assertGreater(result["average"]["total_w"], 0)
        self.assertIn("Simulation-based power", (self.work / "report.html").read_text())
        self.assertNotIn("power_total_w", profile["metrics"])
        metrics = json.loads((self.work / "metrics.json").read_text())
        self.assertEqual(metrics["power_activity_total_w"], result["average"]["total_w"])
        self.assertEqual(metrics["power__total"], extraction["metrics"]["power_total_w"])
        self.assertIn("power_activity_total_w", (self.work / "metrics.csv").read_text())
        return ids, result

    def test_gcd8_signoff_resume_stimulus_and_modes(self):
        design = self.examples / "gcd8_power.yaml"
        rtl = EXAMPLES.parents[2] / "sipath/examples/rtl/gcd8.v"
        shutil.copyfile(rtl, self.examples / "gcd8.v")
        design.write_text(design.read_text().replace("../../../sipath/examples/rtl/", ""))
        ids, r = self.execute(design)
        self.assertEqual(len(r["cycles"]), 16)
        self.assertGreater(r["peak"]["total_w"], 480e-6)
        self.assertIn(r["peak"]["cycle"], range(3, 10))
        self.assertEqual(r["peak"]["time_ns"], 5 + r["peak"]["cycle"] * 10)
        self.assertIn("Power per cycle", (self.work / "report.html").read_text())
        self.assertEqual((ids, r), self.execute(design))
        # Shift clock and workload together. Only absolute timestamps may change.
        tb = self.examples / "tb/gcd8_power_tb.sv"
        original = tb.read_text()
        for delay, stimulus in [
            (0, original.replace("logic clk = 0", "logic clk = 1")),
            (2, original.replace("always #5 clk = ~clk;", "initial begin #2 clk = 1; forever #5 clk = ~clk; end")),
        ]:
            tb.write_text(stimulus.replace("#11 rst_n", f"#{6 + delay} rst_n"))
            shifted_ids, shifted = self.execute(design)
            self.assertEqual(shifted_ids["extract"], ids["extract"])
            self.assertNotEqual(shifted_ids["power_activity"], ids["power_activity"])
            self.assertEqual(shifted["window"]["start_ns"], delay)
            self.assertEqual(shifted["peak"]["time_ns"], r["peak"]["time_ns"] - 5 + delay)
            self.assertEqual(shifted["average"], r["average"])
            self.assertEqual(shifted["cycles"], [{**c, "time_ns": c["time_ns"] - 5 + delay} for c in r["cycles"]])
        design.write_text(design.read_text().replace("- step: power_profile",
                                                     "- step: power_profile\n  variants: [{mode: average}]"))
        avg_ids, avg = self.execute(design)
        self.assertEqual(avg_ids["power_activity"], shifted_ids["power_activity"])
        self.assertNotEqual(avg_ids["power_profile"], shifted_ids["power_profile"])
        self.assertEqual(avg["average"], r["average"])
        self.assertEqual(avg["cycles"], [])
        tb.write_text(tb.read_text().replace("a = ~a", "a = 8'h01"))
        new_ids, changed = self.execute(design)
        self.assertEqual(new_ids["extract"], ids["extract"])
        self.assertNotEqual(new_ids["power_activity"], avg_ids["power_activity"])
        self.assertNotEqual(new_ids["power_profile"], avg_ids["power_profile"])
        self.assertNotEqual(changed["average"], avg["average"])

    def test_preserved_hierarchy_and_glitches(self):
        _, r = self.execute(self.examples / "hierarchical_power.yaml")
        whole, left, right = r["scopes"]
        self.assertEqual(whole["average"], r["average"])
        self.assertGreater(left["average"]["switching_w"], right["average"]["switching_w"])
        self.assertGreater(r["cycles"][2]["glitch_w"], 0)
        self.assertAlmostEqual(r["cycles"][1]["glitch_w"], 0, delta=1e-12)
        self.assertEqual(r["peak"]["cycle"], 2)

    def test_spare_tie_does_not_block_peak_analysis(self):
        netlist = self.examples / "tb/pair.v"
        body, end = netlist.read_text().rsplit("endmodule", 1)
        netlist.write_text(body + "  sky130_fd_sc_hd__conb_1 spare (.HI(), .LO());\nendmodule" + end)
        _, result = self.execute(self.examples / "hierarchical_power.yaml")
        self.assertTrue(result["peak"])
        _, _, pins = read_activity(self.work / "power_profile/0/power_layout.saif")
        duration = str(result["window"]["duration_ticks"])
        self.assertEqual(pins["spare", "HI"], ("0", duration, "0", "0", "0", "0"))
        self.assertEqual(pins["spare", "LO"], (duration, "0", "0", "0", "0", "0"))

    def test_clock_gate_models(self):
        write_clock_gates(self.root / "clock_gates")
        tb = ["module gates; reg CLK = 0, GATE = 0, SCE = 0; wire [5:0] g;"]
        for i, strength in enumerate((1, 2, 4)):
            tb += [f"sky130_fd_sc_hd__dlclkp_{strength} a{i} (g[{i}], GATE, CLK);",
                   f"sky130_fd_sc_hd__sdlclkp_{strength} s{i} (g[{i+3}], SCE, GATE, CLK);"]
        tb.append("""
          initial begin
            #1 CLK = 1; #1 GATE = 1; #1 if (g !== 0) $fatal;
            CLK = 0; #1 CLK = 1; #1 GATE = 0; #1 if (g !== 6'h3f) $fatal;
            CLK = 0; #1 SCE = 1; #1 if (g !== 0) $fatal;
            CLK = 1; #1 SCE = 0; #1 if (g !== 6'h38) $fatal;
            CLK = 0; #1 CLK = 1; #1 if (g !== 0) $fatal;
            $finish;
          end
          endmodule
        """)
        (self.root / "gates.sv").write_text("\n".join(tb))
        image = (self.examples / "power-image.id").read_text().strip()
        subprocess.run(["docker", "run", "--rm", "--network", "none",
                        "-v", f"{self.root}:/data", "-w", "/data", image, "sh", "-ec",
                        ("verilator --binary --timing -Wno-fatal -y clock_gates --top-module gates "
                         "--Mdir /tmp/obj -o /tmp/sim gates.sv && /tmp/sim")], check=True, timeout=180)

    def test_trace2power_escaped_module_two_clocks_and_empty_cycles(self):
        d, _ = designfile.load(str(self.examples / "gcd8_power.yaml"))
        d.extensions["power"]["vcd_scope"] = "tb.dut"
        cfg = resolve(d, pdk.load("sky130A"))
        (self.root / "two.vcd").write_text(VCD)
        cmd = trace_command(cfg, "two.vcd", "changes", "glitch")
        subprocess.run(["docker", "run", "--rm", "--network", "none",
                        "-v", f"{self.root}:/data", "-w", "/data", cfg.image, *cmd], check=True, timeout=60)
        paths = cycle_files(self.root / "changes", 4)
        counts = [int(re.search(r"\(a .*?\(TC (\d+)\)", path.read_text())[1]) for path in paths]
        self.assertEqual(counts, [0, 0, 3, 0])
