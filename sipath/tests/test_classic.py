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
        for bad in [dict(DRT_THREADS=3), dict(CLOCK_PERIOD=11), dict(TOP_MARGIN_MULT=-1),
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
        from sipath.classic import PROFILE
        names = list(PROFILE["corners"])
        result = self.inspect(RSZ_CORNERS=names[:1], CTS_CORNERS=names, MAX_SLEW_VIOLATION_CORNERS=[""],
                              TIMING_VIOLATION_CORNERS=["*tt*"], GRT_MACRO_EXTENSION=1,
                              IO_PIN_MIN_DISTANCE_IN_TRACKS=True, IO_PIN_MIN_DISTANCE=3,
                              ROUTING_OBSTRUCTIONS=[["met4", 0, 1, 3, 4]], FP_PDN_MULTILAYER=False,
                              BOTTOM_MARGIN_MULT=2, TOP_MARGIN_MULT=2, LEFT_MARGIN_MULT=13, RIGHT_MARGIN_MULT=13)
        self.assertEqual(result["errors"], [])
        d = result["design"]
        self.assertTrue(d["step_defaults"]["extract"]["require_grid_connected"])
        self.assertEqual(d["step_defaults"]["signoff"]["timing_policy"]["slew"], [])
        self.assertEqual(len(d["step_defaults"]["signoff"]["timing_policy"]["setup"]), 3)
        self.assertEqual(len(d["step_defaults"]["cts"]["analysis_corners"]), 9)
        self.assertEqual(d["pin_placement"]["min_distance"], 3)
        self.assertEqual(d["core_margins"]["left"], 5.98)
        self.assertIn("Grid connectivity", report_html(result))
        self.assertEqual(d["pdn"]["straps"][0]["spacing"], 1.7)
        self.assertEqual(d["global_routing"]["macro_extension"], 1)
        # Translation is independent of the destination version. The target schema
        # owns feature admission, including stages supplied by other changes.
        self.assertEqual(d["clock_min_layer"], "met1")
        self.assertEqual(d["clock_max_layer"], "met4")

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

    def test_classic_relative_defaults_and_grid_gate(self):
        self.cfg.pop("FP_SIZING")
        self.cfg.pop("FP_CORE_UTIL")
        self.cfg.pop("PL_TIMING_DRIVEN")
        r = self.inspect(DIE_AREA=[0, 0, 80, 80])
        self.assertIn("LibreLane ignores DIE_AREA", str(r["errors"]))
        self.assertNotIn("die", r["design"])
        self.assertEqual(self.cli("--output", self.out), 1)
        r = self.inspect()
        self.assertEqual(r["errors"], [])
        d = r["design"]
        self.assertEqual(d["core_utilization"], 0.5)
        self.assertEqual(d["core_margins"], dict(top=10.88, bottom=10.88, left=5.52, right=5.52))
        self.assertFalse(d["step_defaults"]["place"]["timing_driven"])
        self.assertTrue(d["step_defaults"]["extract"]["require_grid_connected"])
        self.assertIn("PDN_MULTILAYER", {i["key"] for i in r["defaults"] if i["status"] == "different default"})
        self.assertFalse(self.inspect(FP_SIZING="absolute", DIE_AREA=[0, 0, 80, 80])["errors"])
        self.assertFalse(self.inspect(FP_PDN_CHECK_NODES=True)["errors"])

    def test_mapping_needs_validation(self):
        for bad, part in [
            (dict(CLOCK_NET="ref::$CLOCK_PORT"), "resolve"),
            (dict(VERILOG_DEFINES=["FOO=expr::2+2"]), "resolve"),
            (dict(MACROS={"mem": {"lef": ["pdk_dir::mem.lef"]}}), "resolve"),
            (dict(CLOCK_PORT=["refg::clk"]), "resolve"),
            (dict(PL_TIMING_DRIVEN="yes"), "expected a boolean"),
            (dict(PDN_CORE_RING=True, PDN_MULTILAYER=False), "requires PDN_MULTILAYER"),
            (dict(RUN_ANTENNA_REPAIR=False), "diode"),
            (dict(ERROR_ON_PDN_VIOLATIONS=False), "waived")]:
            r = self.inspect(**bad)
            self.assertIn(part, str(r["errors"]), bad)
            self.assertNotIn("mapped", {item["status"] for item in r["settings"]})

    def test_cli_preflight(self):
        self.inspect()
        unused = self.root / "unused.json"
        self.out.touch()
        self.assertEqual(self.cli("--report", unused, "--output", self.out), 2)
        self.assertFalse(unused.exists())
        self.assertEqual(self.cli("--report", unused, "--output", unused), 2)
        self.assertEqual(self.cli("--output", self.root/"missing"/"d.yaml"), 2)
        self.assertEqual(self.cli("--pdk", "unsupported"), 2)
        self.path.write_text("DESIGN_NAME: d")
        with self.assertRaisesRegex(ValueError, "only JSON"):
            read(self.path)

    def test_order_and_template_translation(self):
        cfg = self.src / "io.cfg"
        cfg.write_text("#N\nbus\\[1\\]\nbus\\[0\\]\n#E\nclk\n")
        r = self.inspect(FP_PIN_ORDER_CFG="io.cfg", ERRORS_ON_UNMATCHED_IO="both")
        self.assertEqual(r["errors"], [])
        self.assertEqual(next(x["status"] for x in r["settings"] if x["key"] == "FP_PIN_ORDER_CFG"), "partial")
        self.assertIn("Spacing differs", str(r["notes"]))
        pins = r["design"]["pin_placement"]
        self.assertEqual(pins["groups"][0], dict(region="top:*", pins=["bus[1]", "bus[0]"]))
        self.assertTrue(pins["require_all_ports"])
        ignored = dict(IO_PIN_PLACEMENT_MODE="annealing", IO_PIN_MIN_DISTANCE=3,
                       IO_PIN_MIN_DISTANCE_IN_TRACKS=True, IO_PIN_CORNER_AVOIDANCE=4,
                       IO_EXCLUDE_PIN_REGION=["top:0-5"])
        r = self.inspect(IO_PIN_ORDER_CFG="io.cfg", **ignored)
        self.assertEqual(r["errors"], [])
        self.assertEqual({row["key"] for row in r["settings"] if row["status"] == "ignored"}, set(ignored))
        self.assertEqual(set(r["design"]["pin_placement"]), {"groups", "strict", "require_all_ports"})
        for text, error in [("#N\nbus.*", "literal"), ("// comment\n#E\nclk", "literal"),
                            ("#N\nclk\n#S\nstart\n#N\nrst_n", "repeated")]:
            cfg.write_text(text)
            self.assertIn(error, str(self.inspect(FP_PIN_ORDER_CFG="io.cfg")["errors"]))

    def test_pin_only_templates_preserve_sizing_and_require_review(self):
        self.cfg.pop("FP_CORE_UTIL")
        self.cfg.pop("FP_SIZING")
        path = self.src / "template.def"
        path.write_text("ROW row site 0 0 N DO 10 BY 1 STEP 460 0 ;\n")
        r = self.inspect(FP_DEF_TEMPLATE="template.def")
        self.assertIn("missing DIEAREA, PINS", str(r["errors"]))
        path.write_text("DIEAREA ( 0 0 ) ( 80000 80000 ) ;\nPINS 1 ;\n- clk + NET clk ;\nEND PINS\n")
        r = self.inspect(FP_DEF_TEMPLATE="template.def", FP_TEMPLATE_MATCH_MODE="permissive",
                         FP_TEMPLATE_COPY_POWER_PINS=True)
        self.assertIn("copies pins only", str(r["errors"]))
        self.assertIn("geometry checks required", str(r["errors"]))
        self.assertEqual(r["design"]["core_utilization"], 0.5)
        self.assertEqual(r["design"]["core_margins"]["top"], 10.88)
        self.assertNotIn("pin_placement", r["design"])
        self.assertNotIn("floorplan_def", r["design"])
        self.assertEqual(self.cli("--output", self.out), 1)
        self.assertFalse(self.out.exists())
        r = self.inspect(FP_DEF_TEMPLATE="template.def", FP_SIZING="absolute", DIE_AREA=[0, 0, 80, 80])
        self.assertIn("copies pins only", str(r["errors"]))
        self.assertEqual(r["design"]["die"], [0, 0, 80, 80])
        self.assertNotIn("floorplan_def", r["design"])

    def test_fractional_margin_density_and_absolute_sizing(self):
        r = self.inspect(TOP_MARGIN_MULT=1.5)
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["design"]["core_margins"], dict(top=4.08, bottom=10.88, left=5.52, right=5.52))
        defaults = {row["key"]: row for row in r["defaults"]}
        self.assertEqual(defaults["PL_TARGET_DENSITY_PCT"]["value"], 45)
        self.assertIn("0.55", defaults["PL_TARGET_DENSITY_PCT"]["detail"])
        self.assertEqual(defaults["RT_MAX_LAYER"]["value"], "met5")
        self.assertNotIn("TOP_MARGIN_MULT", defaults)
        r = self.inspect(FP_SIZING="absolute", DIE_AREA=[0, 0, 80, 80], FP_ASPECT_RATIO=2,
                         CORE_AREA=[5, 5, 75, 75], TOP_MARGIN_MULT=2)
        self.assertEqual(r["errors"], [])
        self.assertTrue({"core_utilization", "core_margins", "aspect_ratio"}.isdisjoint(r["design"]))
        rows = {row["key"]: row["status"] for row in r["settings"]}
        self.assertEqual(rows["FP_ASPECT_RATIO"], "ignored")
        self.assertEqual(rows["TOP_MARGIN_MULT"], "ignored")
        self.assertEqual(rows["FP_CORE_UTIL"], "ignored")
        density = next(row for row in r["defaults"] if row["key"] == "PL_TARGET_DENSITY_PCT")
        self.assertIn("measured utilization + 10", density["value"])
        self.assertNotIn("45", str(density))

    def test_ring_top_metal_and_deep_input(self):
        for cfg in ({}, {"PDN_MULTILAYER": True}):
            r = self.inspect(PDN_CORE_RING=True, **cfg)
            self.assertIn("top metal", str(r["errors"]))
        self.path.write_text('{"deep":' + "[" * 1200 + '"x"' + "]" * 1200 + "}")
        self.assertEqual(self.cli("--output", self.out), 2)
        self.assertFalse(self.out.exists())

    def test_depth_limit_before_decode_and_report(self):
        from sipath.classic import MAX_JSON_DEPTH
        def nested(n):
            return '{"a":' + "[" * (n-1) + json.dumps('["\\' * 90) + "]" * (n-1) + "}"
        self.path.write_text(nested(MAX_JSON_DEPTH))
        self.assertIn("a", read(self.path))
        snapshot = self.root / "nested.json"
        snapshot.write_text(nested(MAX_JSON_DEPTH+1))
        report = self.root / "oversize.json"
        with patch("sipath.classic.json.loads", side_effect=AssertionError("decoded")):
            with self.assertRaisesRegex(ValueError, "nested.json: JSON nesting exceeds"):
                read(snapshot)
        self.inspect()
        self.assertEqual(self.cli("--analyze", "--resolved", snapshot, "--report", report), 2)
        self.assertFalse(report.exists())
        self.path.write_text(nested(3000))
        with self.assertRaisesRegex(ValueError, "config.json: JSON nesting exceeds"):
            read(self.path)
        self.assertEqual(self.cli("--output", self.out, "--report", report), 2)
        self.assertFalse(report.exists())
        self.assertFalse(self.out.exists())

    def test_thickness_axes_and_ignored_types(self):
        (self.src / "order.cfg").write_text("#E\nclk\n")
        pair = dict(IO_PIN_H_THICKNESS_MULT=4, IO_PIN_V_THICKNESS_MULT=2)
        for order, expected in (({}, [4, 2]), ({"FP_PIN_ORDER_CFG": "order.cfg"}, [2, 4])):
            r = self.inspect(**pair, **order)
            self.assertEqual(r["errors"], [])
            self.assertEqual(r["design"]["pin_placement"]["thickness"], expected)
            self.assertEqual("V thickness" in str(r["notes"]), bool(order))
        for key, value in [("IO_PIN_MIN_DISTANCE", "x"), ("IO_PIN_PLACEMENT_MODE", "bogus"),
                           ("IO_PIN_MIN_DISTANCE_IN_TRACKS", "bad"), ("IO_PIN_CORNER_AVOIDANCE", "wide"),
                           ("IO_EXCLUDE_PIN_REGION", [1])]:
            r = self.inspect(IO_PIN_ORDER_CFG="order.cfg", **{key: value})
            self.assertIn(key, str(r["errors"]))
        r = self.inspect(FP_SIZING="absolute", DIE_AREA=[0, 0, 80, 80], FP_ASPECT_RATIO="wide")
        self.assertIn("FP_ASPECT_RATIO", str(r["errors"]))

    def test_comment_keys_old_mode_and_single_util_error(self):
        r = self.inspect(IO_PIN_PLACEMENT_MODE="random_equidistant", **{"# comment": 1, "//note": "plain"})
        self.assertEqual(r["errors"], [])
        self.assertFalse(r["design"]["pin_placement"]["annealing"])
        self.assertIn("random_equidistant", str(r["notes"]))
        self.assertEqual(sum(x["status"] == "ignored" for x in r["settings"]), 2)
        for key, raw in [("//note", "ref::x"), ("#plan", [{"hidden": "expr::1"}])]:
            r = self.inspect(**{key: raw})
            self.assertIn(key + ": resolve", str(r["errors"]))
            self.assertEqual(self.cli("--output", self.out), 1)
            self.assertFalse(self.out.exists())
        for bad in ("wide", -1, 100):
            r = self.inspect(FP_CORE_UTIL=bad)
            self.assertEqual(len(r["errors"]), 1, r["errors"])
            self.assertIn("FP_CORE_UTIL", r["errors"][0])

    def test_json_version_normalizes_before_cross_field_checks(self):
        (self.src / "order.cfg").write_text("#E\nclk\n")
        for meta in ({}, {"meta": {"version": 1}}, {"meta": {"flow": "Classic"}}):
            with self.subTest(meta=meta):
                source = dict(FP_CORE_UTIL="45", TOP_MARGIN_MULT="1.5", CLOCK_PERIOD="10",
                              ROUTING_CORES="2", PL_TIMING_DRIVEN="false", VERILOG_DEFINES="A B=2",
                              IO_PIN_MIN_DISTANCE="2", IO_PIN_MIN_DISTANCE_IN_TRACKS="true",
                              IO_EXCLUDE_PIN_REGION="top:0-2 bottom:0-2")
                r = self.inspect(**meta, **source)
                self.assertEqual(r["errors"], [])
                d = r["design"]
                self.assertEqual(d["core_utilization"], 0.45)
                self.assertEqual(d["rtl_defines"], {"A": "", "B": "2"})
                self.assertIs(d["step_defaults"]["place"]["timing_driven"], False)
                self.assertEqual(d["pin_placement"]["min_distance"], 2)
                self.assertEqual(d["pin_placement"]["exclude"], ["top:0-2", "bottom:0-2"])
                self.assertIs(d["pin_placement"]["in_tracks"], True)
                self.assertEqual(d["step_defaults"]["route_digital"]["threads"], 2)
                self.assertEqual(next(x for x in r["defaults"] if x["key"] == "PL_TARGET_DENSITY_PCT")["value"], 55)
                rows = {x["key"]: x for x in r["settings"]}
                self.assertEqual(rows["FP_CORE_UTIL"]["value"], "45")
                r = self.inspect(**meta, **source, FP_PIN_ORDER_CFG="order.cfg")
                self.assertEqual(r["errors"], [])
                self.assertNotIn("min_distance", r["design"]["pin_placement"])
        self.assertEqual(self.cli("--output", self.out), 0)

    def test_dir_strings_are_path_lists_before_type_checking(self):
        folder = self.src / "my dir"
        folder.mkdir()
        for name in ("b.v", "a.v", "m.lef", "m.lib"):
            (folder / name).touch()
        paths = dict(VERILOG_FILES="dir::my dir/*.v", VERILOG_INCLUDE_DIRS="dir::my dir",
                     EXTRA_LEFS="dir::my dir/*.lef", EXTRA_LIBS="dir::my dir/*.lib")
        for meta in ({}, {"version": 1}, {"version": 2}, {"version": 3}):
            with self.subTest(meta=meta):
                result = self.inspect(meta=meta, **paths)
                self.assertEqual(result["errors"], [])
                design = result["design"]
                self.assertEqual(design["rtl"], ["input/my dir/a.v", "input/my dir/b.v"])
                self.assertEqual(design["rtl_includes"], ["input/my dir"])
                self.assertEqual(design["extra_lefs"], ["input/my dir/m.lef"])
                self.assertEqual(design["extra_libs"], ["input/my dir/m.lib"])
        self.assertEqual(self.cli("--output", self.out, "--strict"), 0)
        for path, problem in [("d.v", "expected a JSON array"), ("dir::missing/*.v", "input missing")]:
            result = self.inspect(meta={"version": 2}, VERILOG_FILES=path)
            self.assertIn(problem, str(result["errors"]))

    def test_comments_distinguish_expression_prefixes_from_prose(self):
        for prefix in ("ref::", "refg::", "expr::", "pdk_dir::"):
            for key in ("//note", "#plan"):
                with self.subTest(key=key, prefix=prefix):
                    note = f"see {prefix}x in the docs"
                    r = self.inspect(**{key: [note, {"nested": note}]})
                    self.assertEqual(r["errors"], [])
                    self.assertEqual(r["settings"][-1]["status"], "ignored")
                    r = self.inspect(**{key: [note, {"nested": prefix + "x"}]})
                    self.assertIn(key + ": resolve", str(r["errors"]))

    def test_strict_json_and_legacy_lists(self):
        (self.src / "order.cfg").write_text("#E\nclk\n")
        strict = dict(meta={"version": 2}, VERILOG_FILES=["dir::d.v"], IO_PIN_ORDER_CFG="order.cfg")
        self.assertEqual(self.inspect(**strict, IO_PIN_CORNER_AVOIDANCE=True)["errors"], [])
        for key, value in [("IO_PIN_MIN_DISTANCE", "2"), ("IO_PIN_MIN_DISTANCE_IN_TRACKS", 1),
                           ("IO_EXCLUDE_PIN_REGION", "top:1-3"), ("FP_CORE_UTIL", "45"),
                           ("PL_TIMING_DRIVEN", "true")]:
            r = self.inspect(**strict, **{key: value})
            self.assertEqual(len(r["errors"]), 1, r["errors"])
            self.assertIn(key, r["errors"][0])
        for sep in (",", ";", " "):
            r = self.inspect(VERILOG_DEFINES=sep.join(["A", "B", ""]), DIE_AREA="0 0 80 80",
                             FP_SIZING="absolute", PL_TIMING_DRIVEN=0)
            self.assertEqual(r["errors"], [])
            self.assertEqual(r["design"]["rtl_defines"], {"A": "", "B": ""})
        for key, value in (("FP_CORE_UTIL", "NaN"), ("FP_CORE_UTIL", "inf"), ("meta", {"version": "1"})):
            self.assertIn(key, str(self.inspect(**{key: value})["errors"]))

    def test_bad_padding_keeps_independent_default_rows(self):
        for value in ("wide", -1, None, "2.5"):
            r = self.inspect(GPL_CELL_PADDING=value)
            self.assertEqual(len(r["errors"]), 1, r["errors"])
            self.assertIn("GPL_CELL_PADDING", r["errors"][0])
            keys = {x["key"] for x in r["defaults"]}
            self.assertNotIn("PL_TARGET_DENSITY_PCT", keys)
            self.assertTrue({"PDN_MULTILAYER", "RT_MAX_LAYER", "ERROR_ON_PDN_VIOLATIONS"} <= keys)
        r = self.inspect(GPL_CELL_PADDING="2")
        self.assertEqual(next(x for x in r["defaults"] if x["key"] == "PL_TARGET_DENSITY_PCT")["value"], 55)
        self.assertIn("Review cell padding", str(r["errors"]))


class ClassicVersionThree(unittest.TestCase):
    def setUp(self):
        self.t = ClassicImport()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)
        self.t.cfg.pop("ROUTING_CORES")
        self.t.cfg.update(meta={"version": 3}, VERILOG_FILES="dir::{DESIGN_NAME}.v")

    def test_strict_round_trip(self):
        t = self.t
        r = t.inspect(VERILOG_DEFINES=["TOP={DESIGN_NAME}", "PERIOD={CLOCK_PERIOD}"],
                      PNR_SDC_FILE="dir::{DESIGN_NAME}.sdc", OPENROAD_THREADS=4)
        self.assertEqual(r["errors"], [])
        self.assertEqual(t.cli("--strict", "--output", t.out), 0)
        d, _ = designfile.load(str(t.out))
        self.assertEqual(d.rtl_defines, {"TOP": "d", "PERIOD": "10"})
        for step in ("floorplan", "place", "cts", "route_digital", "signoff"):
            self.assertEqual(d.step_defaults[step]["threads"], 4)
        self.assertNotIn("synth", d.step_defaults)
        self.assertIn("TOP={DESIGN_NAME}", report_html(r))
        self.assertIn("DELAY 4", report_html(r))
        r = t.inspect(meta={"version": 2}, VERILOG_FILES=["dir::d.v"], VERILOG_DEFINES=["A={DESIGN_NAME}"])
        self.assertEqual(r["design"]["rtl_defines"]["A"], "{DESIGN_NAME}")

    def test_review_required(self):
        t = self.t
        for extra in [dict(OPENROAD_THREADS=0), dict(OPENROAD_THREADS=3, DRT_THREADS=2),
                      dict(OPENROAD_THREADS=4, ROUTING_CORES=4), dict(meta={"version": 4}),
                      dict(SYNTH_ABC_NEW=True), dict(DRT_DISABLE_AUTO_TAPER=["foo"]),
                      *(dict(VERILOG_DEFINES=[f"A={s}"]) for s in
                        ["{FUTURE}", "{meta}", "{DESIGN_NAME.foo}", "{DESIGN_NAME[0]}",
                         "{DESIGN_NAME!r}", "{DESIGN_NAME:16}", "{", "{{abc}}", "{{DESIGN_NAME}}", "{{{{abc}}}}"])]:
            with self.subTest(extra=extra):
                self.assertTrue(t.inspect(**extra)["errors"])
                self.assertEqual(t.cli("--strict", "--output", t.out), 1)
                self.assertFalse(t.out.exists())

    def test_thread_alias_tracks_source_release(self):
        t = self.t
        for alias in ("ROUTING_CORES", "DRT_THREADS"):
            r = t.inspect(**{alias: 3})
            self.assertEqual(r["design"]["step_defaults"]["place"]["threads"], 3)
            t.inspect(meta={"version": 1}, VERILOG_FILES="dir::d.v", **{alias: 3})
            snap = t.root/"resolved.json"
            snap.write_text('{"OPENROAD_THREADS":3}')
            r = Importer(t.path, t.out, resolved=snap).run()
            self.assertEqual(r["errors"], [])
            self.assertEqual(r["design"]["step_defaults"]["cts"]["threads"], 3)
            snap.write_text('{"OPENROAD_THREADS":4}')
            self.assertTrue(Importer(t.path, t.out, resolved=snap).run()["errors"])

    def test_array(self):
        t = self.t
        for ext in ("lef", "gds"):
            (t.src/f"d.{ext}").touch()
        grid = dict(offset=[1, 2], step=[0.1, 4], dimensions=[2, 3])
        name = "u_{ROW}_{COL}_{SEQ}_{X}_{Y}"
        instances = {name: dict(array=grid, orientation="FN")}
        macro = dict(instances=instances, lef=["dir::{DESIGN_NAME}.lef"], gds=["dir::d.gds"])
        result = t.inspect(MACROS={"ram": macro})
        self.assertEqual(result["errors"], [])
        self.assertEqual(t.cli("--strict", "--output", t.out), 0)
        rows = result["design"]["macros"]
        self.assertEqual(len(rows), 6)
        self.assertEqual((rows[5]["inst"], rows[5]["location"], rows[5]["orient"]),
                         ("u_1_2_5_2_1", [1.2, 6], "MY"))
        for bad in [{"x": instances[name]}, {name: dict(instances[name], location=[0, 0])},
                    {name: dict(instances[name], orientation=False)},
                    {**instances, "u_1_2_5_2_1": {}}, {"u_{BAD}": instances[name]},
                    *({name: dict(array=dict(grid, dimensions=d))} for d in ([0, 2], [2, 0.5], [1, 65537]))]:
            self.assertTrue(t.inspect(MACROS={"ram": dict(macro, instances=bad)})["errors"])

    def test_project_symbols_and_descending_grid(self):
        import yaml
        t = self.t
        (t.src/"sky130A").mkdir()
        (t.src/"sky130A/d.lef").touch()
        (t.src/"d.gds").touch()
        grid = dict(offset=[0.2, 4], step=[-0.1, -4], dimensions=[2, 3])
        instances = {"u_{ROW}_{COL}_{SEQ}": dict(array=grid, orientation="FS")}
        macro = dict(instances=instances, lef=["dir::{PDK}/d.lef"], gds=["{DESIGN_DIR}/d.gds"])
        cfg = dict(t.cfg, VERILOG_FILES=["{DESIGN_DIR}/{DESIGN_NAME}.v"],
                   PNR_SDC_FILE="{DESIGN_DIR}/d.sdc", VERILOG_DEFINES=["TECH={PDK}"], MACROS={"ram": macro})
        for filename, write in (("config.json", json.dumps), ("config.yaml", lambda d: yaml.safe_dump(d, sort_keys=False))):
            t.path = t.src/filename
            t.path.write_text(write(cfg))
            with patch.dict("os.environ", PDK="other", DESIGN_DIR="wrong"):
                result = Importer(t.path, t.out).run()
            self.assertEqual(result["errors"], [])
            d = result["design"]
            self.assertEqual((d["rtl"], d["sdc"], d["rtl_defines"]), (["input/d.v"], "input/d.sdc", {"TECH": "sky130A"}))
            rows = d["macros"]
            self.assertEqual([r["location"] for r in rows], [[x, y] for y in (4, 0) for x in (0.2, 0.1, 0)])
            self.assertEqual(rows[-1], dict(inst="u_1_2_5", location=[0, 0], orient="MX",
                                            lef="input/sky130A/d.lef", gds="input/d.gds"))
            self.assertEqual(t.cli("--strict", "--output", t.out), 0)
            t.out.unlink()

    def test_file_defines_survive_relocation(self):
        from types import SimpleNamespace
        from sipath import synth
        from sipath.tools import yosys

        t = self.t
        (t.src/"d.v").write_text("""module d(input clk, output reg [7:0] q);
reg [7:0] mem[0:1];
initial $readmemh(`ROM, mem);
always @(posedge clk) q <= mem[0];
endmodule
""")
        (t.src/"d.hex").write_text("5a\n35\n")
        result = t.inspect(VERILOG_DEFINES=['ROM="{DESIGN_DIR}/{DESIGN_NAME}.hex"',
                                            'RAW={DESIGN_DIR}/d.hex', "N=3", "FLAG", 'TAG="top"'])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["design"]["rtl_defines"], {
            "ROM": {"file": "input/d.hex", "quoted": True}, "RAW": {"file": "input/d.hex", "quoted": False},
            "N": "3", "FLAG": "", "TAG": '"top"'})
        self.assertEqual(t.cli("--strict", "--output", t.out), 0)
        self.assertNotIn(str(t.src), t.out.read_text())
        original, _ = designfile.load(str(t.out))
        self.assertEqual(original.rtl_defines["RAW"], str(t.src/"d.hex"))
        moved = t.root/"different checkout"
        moved.mkdir()
        t.src.rename(moved/"input")
        t.out.rename(moved/t.out.name)
        d, _ = designfile.load(str(moved/t.out.name))
        rom = moved/"input/d.hex"
        self.assertEqual(d.rtl_defines["ROM"], f'"{rom}"')
        self.assertEqual(d.rtl_defines["RAW"], str(rom))
        self.assertEqual(d.rtl_data, [str(rom)])
        self.assertIn(str(rom), d.input_files())
        # A file-backed define uses one token even in a checkout with spaces.
        work = t.root/"work"
        work.mkdir()
        ctx = SimpleNamespace(design=d, dir=str(work))
        yosys._prepare_inputs(ctx)
        commands = synth._read_rtl(d, True)
        self.assertIn('-DROM=".sipath-data-', commands[0])
        self.assertIn('-DRAW=.sipath-data-', commands[0])
        self.assertIn('-DN=3 -DFLAG -DTAG="top"', commands[0])
        self.assertEqual(len(list(work.glob(".sipath-data-*"))), 1)
        rom.write_text("a5\n35\n")
        self.check_rom_bits(work, commands)

    def check_rom_bits(self, work, commands):
        import shutil
        import subprocess
        if shutil.which("yosys"):
            (work/"check.ys").write_text("\n".join(commands + ["proc", "memory", "opt", "write_json out.json"]))
            subprocess.run(["yosys", "-q", "-s", "check.ys"], cwd=work, check=True)
            bits = json.loads((work/"out.json").read_text())["modules"]["d"]["ports"]["q"]["bits"]
            self.assertEqual(bits, list("10100101"))

    def test_directory_defines_survive_relocation(self):
        from types import SimpleNamespace
        from sipath import fingerprint, synth
        from sipath.tools import yosys
        t = self.t
        (t.src/"rom/bank").mkdir(parents=True)
        (t.src/"rom/bank/boot.hex").write_text("5a\n35\n")
        (t.src/"d.v").write_text("""module d(input clk, output reg [7:0] q);
reg [7:0] mem[0:1];
initial $readmemh({`ROOT, "/bank/boot.hex"}, mem);
always @(posedge clk) q <= mem[0];
endmodule
""")
        r = t.inspect(VERILOG_DEFINES=['ROOT="{DESIGN_DIR}/rom"', 'RAW={DESIGN_DIR}/rom',
                                        'PREFIX="{DESIGN_DIR}/rom/"'])
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["design"]["rtl_defines"], {
            "ROOT": {"directory": "input/rom", "quoted": True},
            "RAW": {"directory": "input/rom", "quoted": False},
            "PREFIX": {"directory": "input/rom/", "quoted": True}})
        self.assertEqual(t.cli("--strict", "--output", t.out), 0)
        self.assertNotIn(str(t.src), t.out.read_text())
        moved = t.root/"another checkout"
        moved.mkdir()
        t.src.rename(moved/"input")
        t.out.rename(moved/t.out.name)
        d, _ = designfile.load(str(moved/t.out.name))
        root = moved/"input/rom"
        boot = root/"bank/boot.hex"
        self.assertEqual(d.rtl_defines, {"ROOT": f'"{root}"', "RAW": str(root), "PREFIX": f'"{root}/"'})
        self.assertEqual(d.rtl_data_dirs, [str(root)])
        self.assertEqual((d.rtl_data, d.rtl_includes), ([], []))
        self.assertEqual(d.input_files().count(str(boot)), 1)
        work = t.root/"work"
        work.mkdir()
        yosys._prepare_inputs(SimpleNamespace(design=d, dir=str(work)))
        link, = work.glob(".sipath-data-*")
        self.assertTrue(link.samefile(root))
        commands = synth._read_rtl(d, True)
        self.assertIn(f'-DROOT="{link.name}" -DRAW={link.name} -DPREFIX="{link.name}/"', commands[0])
        pdk = SimpleNamespace(files=lambda: [])
        before = fingerprint.inputs(d, pdk)
        self.assertIn(d.rtl[0], before["unverified_rtl"])
        self.assertIn(str(boot), before["files"])
        (moved/"unrelated.txt").touch()
        self.assertEqual(fingerprint.inputs(d, pdk)["digest"], before["digest"])
        boot.write_text("a5\n35\n")
        after = fingerprint.inputs(d, pdk)
        self.assertNotEqual(after["digest"], before["digest"])
        extra = root/"bank/other.hex"
        extra.touch()
        self.assertNotEqual(fingerprint.inputs(d, pdk)["digest"], after["digest"])
        extra.unlink()
        self.assertEqual(fingerprint.inputs(d, pdk)["digest"], after["digest"])
        self.check_rom_bits(work, commands)

    def test_directory_define_guards(self):
        from sipath import schema
        t = self.t
        root = t.src/"rom"
        root.mkdir()
        for spec in ({"directory": "rom"}, {"directory": 2, "quoted": True},
                     {"directory": "/rom", "quoted": False}, {"directory": "", "quoted": True},
                     {"directory": "rom", "quoted": True, "file": "d.v"}):
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "rtl_defines.ROOT"):
                schema.validate({"rtl_defines": {"ROOT": spec}}, required=False)
        (t.root/"outside").mkdir()
        for name in ("../outside", "rom/..", "d.v/"):
            with self.subTest(name=name):
                self.assertTrue(t.inspect(VERILOG_DEFINES=["ROOT={DESIGN_DIR}/" + name])["errors"])
        result = t.inspect(VERILOG_DEFINES=["ROOT={DESIGN_DIR}/rom"])
        self.assertIn("cannot contain", str(Importer(t.path, root/"design.yaml").run()["errors"]))
        # A separate export directory needs a relative path back to the project.
        t.out = t.root/"export/design.yaml"
        t.out.parent.mkdir()
        self.assertEqual(t.cli("--strict", "--output", t.out), 0)
        self.assertIn("../input/rom", t.out.read_text())
        self.assertEqual(designfile.load(str(t.out))[0].rtl_data_dirs, [str(root)])
        d = designfile.design_from_dict(result["design"], str(t.root))
        with self.assertRaisesRegex(ValueError, "cannot contain"):
            designfile.build(d, str(root/"runs"), None)
        self.assertFalse((root/"runs").exists())
        with self.assertRaisesRegex(ValueError, "cannot contain"):  # the plan refuses what the run would
            designfile.plan(d, str(root/"runs"))
        (root/"cycle").symlink_to(root, target_is_directory=True)
        self.assertIn("symlink", str(t.inspect(VERILOG_DEFINES=["ROOT={DESIGN_DIR}/rom"])["errors"]))
        with self.assertRaisesRegex(ValueError, "symlink"):
            d.input_files()
        (root/"cycle").unlink()
        root.rmdir()
        with self.assertRaisesRegex(ValueError, "RTL data directory"):
            d.input_files()
        root.touch()
        with self.assertRaisesRegex(ValueError, "RTL data directory"):
            designfile.design_from_dict(result["design"], str(t.root))

    def test_file_define_guards(self):
        from sipath import schema
        t = self.t
        (t.src/"d.hex").touch()
        for token in ("{DESIGN_DIR}/missing", "{DESIGN_DIR}", "{DESIGN_DIR}/.", "prefix{DESIGN_DIR}/d.hex",
                      "{DESIGN_DIR}/*.hex", "{DESIGN_DIR}//d.hex", '{DESIGN_DIR}/d.hex"',
                      "{DESIGN_DIR}/d.hex:{DESIGN_DIR}/d.hex"):
            with self.subTest(token=token):
                self.assertTrue(t.inspect(VERILOG_DEFINES=["ROM=" + token])["errors"])
                self.assertEqual(t.cli("--strict", "--output", t.out), 1)
                self.assertFalse(t.out.exists())
        old = t.inspect(meta={"version": 2}, VERILOG_FILES=["dir::d.v"],
                        VERILOG_DEFINES=["ROM={DESIGN_DIR}/d.hex"])
        self.assertEqual(old["design"]["rtl_defines"]["ROM"], "{DESIGN_DIR}/d.hex")
        indirect = t.inspect(PNR_SDC_FILE="{DESIGN_DIR}/d.sdc", VERILOG_DEFINES=["SDC={PNR_SDC_FILE}"])
        self.assertIn("direct {DESIGN_DIR}", str(indirect["errors"]))
        for spec in (["d.hex"], {"file": "d.hex"}, {"file": 3, "quoted": False}, {"file": "/tmp/d.hex", "quoted": True},
                     {"file": "d.hex", "quoted": "yes"}, {"file": "d.hex", "quoted": True, "extra": 2}):
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "rtl_defines.ROM"):
                schema.validate({"rtl_defines": {"ROM": spec}}, required=False)

    def test_project_context_and_grid_guards(self):
        t = self.t
        (t.src/"d.lef").touch()
        for extra in (dict(PDK="other"), dict(DESIGN_DIR="shadow"), dict(VERILOG_FILES="dir::{DESIGN_DIR}/d.v"),
                      dict(VERILOG_DEFINES=["DIR={PDK_ROOT}"])):
            self.assertTrue(t.inspect(**extra)["errors"])
        t.inspect(VERILOG_DEFINES=["TECH={PDK}"], PDK="sky130A")
        self.assertEqual(Importer(t.path, t.out).run()["errors"], [])
        self.assertTrue(Importer(t.path, t.out, pdk="wrong").run()["errors"])
        snap = t.root/"resolved.json"
        snap.write_text('{"PDK":"other"}')
        self.assertTrue(Importer(t.path, t.out, resolved=snap).run()["errors"])

        def grid(step, **kw):
            array = dict(offset=[2, 4], step=step, dimensions=[2, 3])
            macro = dict(lef=["dir::d.lef"], instances={"m_{SEQ}": dict(array=array)})
            return t.inspect(MACROS={"ram": macro}, **kw)

        for step in ([-2, 1], [1, -5], [0, -2], [-1, 0], [1e308, 1]):
            self.assertTrue(grid(step)["errors"], step)
        self.assertEqual(grid([-1, 2])["errors"], [])
        self.assertEqual(grid([1, -2])["errors"], [])
        errors = grid([-1, -1], FP_SIZING="absolute", DIE_AREA=[1, 0, 20, 20])["errors"]
        self.assertIn("outside the explicit die", str(errors))

    def test_numbers_keep_their_source_text(self):
        # the text Classic 3.1.0 substitutes for each number; 1.1 for 1.10 would name another file or directory
        t = self.t
        base = {k: v for k, v in t.cfg.items() if k != "FP_SIZING"}
        for text, want in [("1.10", "1.10"), ("2", "2"), ("1.0", "1.0"), ("0.00002", "0.00002"), ("1e1", "1E+1")]:
            body = json.dumps(base)[:-1] + f', "FP_ASPECT_RATIO": {text}, "VERILOG_DEFINES": ["A={{FP_ASPECT_RATIO}}"]}}'
            for name in ("config.json", "config.yaml"):  # the JSON text is also a YAML document
                t.path = t.src/name
                t.path.write_text(body)
                with self.subTest(text=text, name=name):
                    r = Importer(t.path, t.out).run()
                    self.assertEqual(r["design"]["rtl_defines"], {"A": want})

    def test_yaml_subset(self):
        t = self.t
        t.path = t.src/"config.yaml"
        t.path.write_text("""meta: {version: 3}
DESIGN_NAME: d
CLOCK_PORT: clk
CLOCK_PERIOD: 10.0
VERILOG_FILES: dir::{DESIGN_NAME}.v
PNR_SDC_FILE: dir::d.sdc
VERILOG_DEFINES:
  - TOP={DESIGN_NAME}
""")
        self.assertEqual(t.cli("--strict", "--output", t.out), 0)
        self.assertEqual(designfile.load(str(t.out))[0].rtl_defines["TOP"], "d")
        for bad in ["x: 1\nx: 2", "x: &a [*a]", "x: !!str yes", "x: 013", "x: [", "x: "+"["*33+"]"*33]:
            t.path.write_text("meta: {version: 3}\n"+bad)
            with self.assertRaises(ValueError):
                read(t.path)
