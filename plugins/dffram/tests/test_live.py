# SPDX-License-Identifier: Apache-2.0
"""Route and sign off both installed SKY130A examples with the locked tools."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

CHECKS = {"drc", "density", "lvs", "lvs_netgen", "antenna", "setup", "hold",
          "drv", "annotation", "unconstrained", "harness"}
CORNERS = {f"{pvt}_{rc}" for pvt in ("ss", "tt", "ff") for rc in ("min", "nom", "max")}


@unittest.skipUnless(os.getenv("SIPATH_PLUGIN_LIVE") == "1", "set SIPATH_PLUGIN_LIVE=1 for physical signoff")
class LiveDffram(unittest.TestCase):
    def test_128x32(self):
        self.qualify(128)

    def test_256x32(self):
        self.qualify(256)

    def qualify(self, words):
        keep = os.environ.get("SIPATH_PLUGIN_KEEP")
        if keep:
            root = Path(tempfile.mkdtemp(prefix=f"ram{words}-", dir=keep)).resolve()
        else:
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            root = Path(tmp.name).resolve()
        project, work = root / "project", root / "run"
        subprocess.run(["sipath-dffram", "example", f"{words}x32", project], check=True, timeout=300)
        design = project / "parent.yaml"
        macro, = yaml.safe_load(design.read_text())["macros"]
        self.assertNotIn("allow_failed_signoff", macro)
        master = f"RAM{words}_1RW1R"
        self.assertEqual(macro["views"], master)
        command = [sys.executable, "-I", "-m", "sipath", "run", design, work]
        subprocess.run(command, check=True, timeout=2400)
        graph = json.loads((work / "graph.json").read_text())
        self.assertEqual(graph["verification"]["verification"], "passed")
        self.assertEqual(graph["verification"]["checks"]["equivalence"]["status"], "passed")
        selected = {step["selected"] for step in graph["steps"].values()}
        attempts = {a["step"]: a for a in graph["attempts"] if a["id"] in selected}
        route = attempts["route_digital"]["metrics"]
        for metric in ("drc", "unrouted_nets", "antenna_violations"):
            self.assertEqual(route[metric], 0, metric)
        result = json.loads(Path(attempts["signoff"]["outputs"]["signoff"]).read_text())
        self.assertTrue(result["pass"], result["failures"])
        self.assertEqual(result["failures"], [])
        self.assertEqual(set(result["required"]), CHECKS)
        self.assertEqual(set(result["checks"]), CHECKS)
        for key in ("empty", "orphan", "macros_without_gds"):
            self.assertFalse(result["gds"][key], key)
        self.assertFalse(result["drc"]["abstract_macros"])
        self.assertFalse(result["lvs"]["blackboxed"])
        self.assertEqual(result["lvs"]["flattened"], [master])
        self.assertEqual(result["lvs"]["errors"], 0)
        self.assertFalse(result["lvs"]["missing"])
        self.assertTrue(result["lvs"]["match"])
        self.assertTrue(result["lvs_netgen"]["match"])
        self.assertIn(str(project / master / "pnl" / f"{master}.pnl.v"),
                      result["lvs_netgen"]["reference_sources"])
        self.assertEqual(result["drc"]["count"], 0)
        self.assertEqual(result["density"]["count"], 0)
        self.assertEqual(result["antenna"]["violations"], 0)
        timing = result["timing"]
        self.assertEqual(set(timing["corners"]), CORNERS)
        self.assertEqual(set(timing["spef_corners"]), CORNERS)
        for corner, slack in timing["corners"].items():
            for metric in ("wns", "whs"):
                self.assertGreaterEqual(slack[metric], 0, f"{corner} {metric}")
        for key in ("drv_slew", "drv_cap", "drv_fanout", "drv_excluded", "unconstrained",
                    "timing_loops", "unannotated_loaded", "unannotated_dangling", "partially_annotated"):
            self.assertFalse(timing[key], key)

        setup = min(c["wns"] for c in timing["corners"].values())
        hold = min(c["whs"] for c in timing["corners"].values())
        print(f"{master} parent at 16.5 ns across {len(CORNERS)} corners, "
              f"worst setup {setup:+.3f} ns, hold {hold:+.3f} ns", flush=True)

        subprocess.run([*command, "--resume"], check=True, timeout=300)
        resumed = json.loads((work / "graph.json").read_text())
        self.assertEqual(resumed["verification"]["verification"], "passed")
        self.assertEqual([a["id"] for a in resumed["attempts"]], [a["id"] for a in graph["attempts"]])
