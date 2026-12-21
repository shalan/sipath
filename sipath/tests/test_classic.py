import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sipath import designfile
from sipath.__main__ import main
from sipath.classic import Importer, read, report_html


class ClassicImport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "input"
        self.src.mkdir()
        self.path = self.src / "config.json"
        (self.src / "d.v").write_text("module d(input clk); endmodule")
        (self.src / "d.sdc").write_text("create_clock -name clk -period 10 [get_ports {clk}]\n")
        self.cfg = dict(DESIGN_NAME="d", CLOCK_PORT="clk", CLOCK_PERIOD=10, FP_SIZING="relative",
                        FP_CORE_UTIL=35, PNR_SDC_FILE="dir::d.sdc", VERILOG_FILES="dir::*.v",
                        ROUTING_CORES=2, PL_TIMING_DRIVEN=False)
        self.out = self.root / "design.yaml"

    def inspect(self, **more):
        self.path.write_text(json.dumps({**self.cfg, **more}))
        return Importer(self.path, self.out).run()

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main(["import", "librelane", str(self.path), *map(str, args)])

    def test_export(self):
        result = self.inspect(SIGNOFF_SDC_FILE="d.sdc", VERILOG_DEFINES=["A", "B=2"])
        self.assertFalse(result["errors"])
        self.assertEqual(self.cli("--output", self.out, "--strict"), 0)
        d, _ = designfile.load(str(self.out))
        self.assertEqual(d.rtl, [str(self.src / "d.v")])
        self.assertEqual(d.sdc, d.signoff_sdc)
        self.assertEqual(d.rtl_defines, {"A": "", "B": "2"})
        self.assertEqual(d.core_utilization, 0.35)
        self.assertFalse(d.step_defaults["place"]["timing_driven"])
        self.assertEqual(d.step_defaults["route_digital"]["threads"], 2)
        self.assertEqual(self.cli("--output", self.out), 2)

    def test_review_and_no_execution(self):
        with patch("sipath.registry.load_plugins", side_effect=AssertionError("imported plugin")):
            r = self.inspect(ODD="<script>", PDN_CFG="exec::bad", meta={"flow": "Custom"})
            self.assertNotIn("<script>", report_html(r))
            self.assertEqual(len(r["errors"]), 3)
            report = self.root / "r.json"
            self.assertEqual(self.cli("--analyze", "--report", report), 0)
            self.assertEqual(len(read(report)["settings"]), len(self.cfg)+3)
            self.assertEqual(self.cli("--strict"), 1)
            self.assertEqual(self.cli("--output", self.out), 1)
            self.assertFalse(self.out.exists())

    def test_conflicts_and_units(self):
        for bad in [dict(DRT_THREADS=3), dict(CLOCK_PERIOD=11), dict(TOP_MARGIN_MULT=1),
                    dict(VERILOG_FILES="expr::invalid"), dict(FP_CORE_UTIL=0),
                    dict(CLOCK_PORT="other"), dict(PDK="unknown"), dict(VERILOG_FILES="missing.v")]:
            with self.subTest(bad=bad):
                self.assertTrue(self.inspect(**bad)["errors"])
        self.path.write_text('{"k":1,"k":2}')
        self.assertEqual(self.cli("--analyze"), 2)

    def test_snapshot_does_not_override(self):
        self.inspect()
        snap = self.root / "snapshot.json"
        snap.write_text(json.dumps(dict(DESIGN_NAME="d", PDN_CFG="unused.tcl", RT_MAX_LAYER=None)))
        result = Importer(self.path, resolved=snap).run()
        self.assertFalse(result["errors"])
        self.assertEqual(result["settings"][-1]["status"], "context")
        self.assertNotIn("max_route_layer", result["design"])

    def test_macro_placement(self):
        (self.src / "ram.lef").touch()
        inst = {"location": [1, 2], "orientation": "FW"}
        r = self.inspect(MACROS={"ram": {"lef": ["ram.lef"], "instances": {"m": inst}}})
        self.assertFalse(r["errors"])
        self.assertEqual(r["design"]["macros"][0]["orient"], "MXR90")

    def test_stage_policy_and_physical_controls(self):
        from sipath import params, schema
        from sipath.classic import PROFILE
        names = list(PROFILE["corners"])
        result = self.inspect(RSZ_CORNERS=names[:1], CTS_CORNERS=names, MAX_SLEW_VIOLATION_CORNERS=[""],
                              TIMING_VIOLATION_CORNERS=["*tt*"], GRT_MACRO_EXTENSION=1,
                              IO_PIN_MIN_DISTANCE_IN_TRACKS=True, IO_PIN_MIN_DISTANCE=3,
                              ROUTING_OBSTRUCTIONS=[["met4", 0, 1, 3, 4]], FP_PDN_MULTILAYER=False,
                              BOTTOM_MARGIN_MULT=2, TOP_MARGIN_MULT=2, LEFT_MARGIN_MULT=13, RIGHT_MARGIN_MULT=13)
        d = result["design"]
        self.assertTrue(d["step_defaults"]["extract"]["require_grid_connected"])
        self.assertEqual(d["step_defaults"]["signoff"]["timing_policy"]["slew"], [])
        self.assertEqual(len(d["step_defaults"]["signoff"]["timing_policy"]["setup"]), 3)
        self.assertEqual(len(d["step_defaults"]["cts"]["analysis_corners"]), 9)
        self.assertEqual(d["pin_placement"]["min_distance"], 3)
        self.assertEqual(d["core_margins"]["left"], 5.98)
        self.assertIn("Grid connectivity", report_html(result))
        if ({"core_margins", "global_routing", "pin_placement"} <= set(schema.DESIGN)
                and "spacing" in schema.STRAP and "analysis_corners" in params.DECLARED["cts"]):
            self.assertFalse(result["errors"])
        else:
            self.assertTrue(result["errors"])

    def test_multiclock_macro(self):
        (self.src / "ram.lef").touch()
        (self.src / "d.sdc").write_text("create_clock -period 10 [get_ports clk]\n"
                                         "create_clock -period 10 [get_ports aux]\n")
        r = self.inspect(CLOCK_PORT=["clk", "aux"], MACROS={"ram": {"lef": "ram.lef", "instances":
                         {"u_ram": {"location": [10, 20], "orientation": "S"}}}})
        self.assertFalse(r["errors"])
        self.assertEqual(r["design"]["clock_ports"], ["clk", "aux"])
        self.assertEqual(r["design"]["macros"][0]["orient"], "R180")

    def test_block_unsafe_options(self):
        for bad in [dict(RUN_DRT=False), dict(RUN_FILL_INSERTION=False), dict(IO_PIN_H_LENGTH=1),
                    dict(TIMING_VIOLATION_CORNERS=["no_match*"]), dict(PDN_MULTILAYER=False, PDN_VPITCH=1),
                    dict(RT_CLOCK_MIN_LAYER="met4", RT_CLOCK_MAX_LAYER="met3")]:
            self.assertTrue(self.inspect(**bad)["errors"], bad)
