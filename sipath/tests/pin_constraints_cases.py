import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from sipath.design import Design, check_pin_placement
from sipath.pincheck import pin_options, compare_abstract, prepare_template
from sipath.tests.common import sky130hd
from sipath.tools.openroad import tcl


class PinConstraints(unittest.TestCase):
    def setUp(self):
        self.pdk = sky130hd("/p")
        self.cfg = dict(groups=[dict(pins=["a[1]", "a[0]"], region="left:12-60")],
                        min_distance=3, in_tracks=True, length=[1, 1.2], thickness=[1, 1],
                        exclude=["left:0-10"], corner_avoidance=2, extension=[0, 0])
        d = Design("x", "x", None, "c.sdc", "macro", pin_placement=self.cfg)
        self.ctx = SimpleNamespace(session=Mock(), design=d, pdk=self.pdk, outputs={})

    def test_persistent_ordered_bus(self):
        check_pin_placement(self.cfg)
        a = tcl.place_pins(self.pdk, random=True, options=self.cfg)
        b = tcl.place_pins(self.pdk, options=self.cfg)
        self.assertIn("-pin_names {{a[1]} {a[0]}} -region left:12-60 -group -order", a)
        self.assertNotIn("set_io_pin_constraint", b)
        for cmd in (a, b):
            for part in ("-min_distance 3", "-min_distance_in_tracks", "-exclude left:0-10", "-ver_length 1.2"):
                self.assertIn(part, cmd)

    def test_strict_and_report(self):
        self.ctx.session.value.return_value = "{a[1]}"
        with self.assertRaisesRegex(ValueError, "unmatched"):
            pin_options(self.ctx)
        self.cfg["strict"] = False
        self.assertEqual(pin_options(self.ctx)["groups"][0]["pins"], ["a[1]"])
        self.assertEqual(self.ctx.outputs["unmatched_pins"], ["a[0]"])
        self.ctx.session.value.return_value = "{a[1]} other"
        self.cfg["require_all_ports"] = True
        with self.assertRaisesRegex(ValueError, "without a pin group"):
            pin_options(self.ctx)

    def test_reject(self):
        for bad in (dict(in_tracks=True), dict(exclude=["left:50-4"]), dict(thickness=[1, 0]),
                    dict(groups=self.cfg["groups"]*2), dict(min_distance=float("nan"))):
            with self.assertRaises(ValueError):
                check_pin_placement(bad)
        with self.assertRaises(ValueError):
            check_pin_placement(self.cfg, "fixed.def")

    def test_template_and_export(self):
        with tempfile.TemporaryDirectory() as td:
            template, lef = Path(td, "in.def"), Path(td, "out.lef")
            self.ctx.path = lambda n: str(Path(td, n))
            self.ctx.design.floorplan_def = str(template)
            self.ctx.design.pin_placement = dict(copy_power_pins=False)
            template.write_text("""UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 10000 10000 ) ;
PINS 2 ;
- a + NET a + USE SIGNAL + LAYER met3 ( 0 0 ) ( 1000 300 ) + FIXED ( 0 2000 ) N ;
- v + NET VDD + USE POWER + LAYER met4 ( 0 0 ) ( 1000 500 ) + FIXED ( 0 8000 ) N ;
END PINS
END DESIGN
""")
            self.ctx.session.value.return_value = "wrong"
            with self.assertRaisesRegex(ValueError, "interface"):
                prepare_template(self.ctx)
            self.ctx.session.value.return_value = "a"
            filtered = Path(prepare_template(self.ctx)).read_text()
            self.assertIn("PINS 1 ;", filtered)
            self.assertNotIn("VDD", filtered)
            self.assertIn("VDD", template.read_text())
            lef.write_text("PIN a\n USE SIGNAL ;\n PORT\n LAYER met3 ;\n RECT 0 2 1 2.3 ;\n END\nEND a\n")
            self.assertFalse(any(compare_abstract(self.ctx.design, lef).values()))
            lef.write_text(lef.read_text().replace("2.3", "2.4"))
            with self.assertRaisesRegex(ValueError, "changed"):
                compare_abstract(self.ctx.design, lef)

    def test_real_supply_abstract(self):
        from sipath.pincheck import interface_check
        lef = Path(__file__).parent / "fixtures" / "gcd8-supply-pins.lef"
        with tempfile.TemporaryDirectory() as td:
            template = Path(td, "power.def")
            template.write_text("""UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 76035 76035 ) ;
PINS 2 ;
- VDD + NET VDD + DIRECTION INOUT + USE POWER
 + PORT + LAYER met4 ( 0 0 ) ( 1600 54880 ) + FIXED ( 37380 10640 ) N ;
- VSS + NET VSS + DIRECTION INOUT + USE GROUND
 + PORT + LAYER met4 ( 0 0 ) ( 1600 60320 ) + FIXED ( 62770 7920 ) N ;
END PINS
END DESIGN
""")
            d = self.ctx.design
            d.floorplan_def, d.pin_placement = str(template), {"strict": True}
            self.ctx.ancestor_output = lambda k: {}
            self.assertFalse(any(compare_abstract(d, lef).values()))
            good = template.read_text()
            for key, val in (("INOUT", "OUTPUT"), ("37380", "37381")):
                template.write_text(good.replace(key, val, 1))
                with self.assertRaisesRegex(ValueError, "VDD"):
                    compare_abstract(d, lef)
            for strict in (True, False):
                d.pin_placement["strict"] = strict
                interface_check(self.ctx, str(lef))
                c = self.ctx.outputs["checks"]["pin_interface"]
                self.assertEqual((c["status"], c["required"]), ("failed", strict))

    def test_early_geometry_and_names(self):
        from sipath import schema
        self.pdk.tracks_script = "make_tracks met3 -x_pitch 0.68 -y_pitch 0.68"
        self.pdk.pin_layers = ("met3", "met2")
        for opts in (dict(annealing=True), dict(exclude=["left:5-70"]),
                     dict(groups=self.cfg["groups"]+[dict(pins=["clk"], region="left:12-60")]),
                     dict(groups=[dict(pins=list("abcdefgh"), region="left:7-8")])):
            with self.assertRaises(ValueError):
                check_pin_placement({**self.cfg, **opts}, pdk=self.pdk)
        with self.assertRaisesRegex(ValueError, "outside die"):
            check_pin_placement(self.cfg, die=(0, 0, 30, 30))
        with self.assertRaises(ValueError) as err:
            schema.validate(dict(unknown=1, pin_placement=dict(self.cfg, annealing=True)), required=False)
        self.assertIn("unknown key", str(err.exception))
        self.assertIn("annealing", str(err.exception))
        with tempfile.TemporaryDirectory() as td:
            netlist = Path(td, "n.v")
            netlist.write_text("module x(clk); input clk; endmodule")
            with self.assertRaisesRegex(ValueError, "unmatched"):
                self.ctx.design.check_pin_names(str(netlist))

    def test_signal_only_coverage_before_and_after_link(self):
        self.cfg["groups"] = [dict(pins=["clk", "gpio"], region="top:*")]
        self.cfg["require_all_ports"] = True
        d = self.ctx.design
        d.supply_names = {"VDD": "PWR", "VSS": "GND"}
        with tempfile.TemporaryDirectory() as td:
            netlist = Path(td, "n.v")
            netlist.write_text("module x(clk, gpio, VPWR, VGND, PWR, GND); input clk; "
                               "inout gpio, VPWR, VGND, PWR, GND; endmodule")
            self.ctx.session.value.return_value = "clk gpio VPWR VGND PWR GND"
            d.check_pin_names(str(netlist), self.pdk)
            self.assertEqual(pin_options(self.ctx)["groups"], self.cfg["groups"])
            self.cfg["groups"][0]["pins"] = ["clk"]
            with self.assertRaisesRegex(ValueError, r"without a pin group: \['gpio'\]"):
                d.check_pin_names(str(netlist), self.pdk)
            with self.assertRaisesRegex(ValueError, r"without a pin group: \['gpio'\]"):
                pin_options(self.ctx)

    def test_capacity_exclusions_and_combined_errors(self):
        from sipath import schema
        self.pdk.pin_layers = ("met3", "met2")
        self.pdk.tracks_script = "make_tracks met3 -x_pitch 0.68 -y_pitch 0.68"
        group = dict(pins=list("abcdefgh"), region="left:7-8")
        with self.assertRaisesRegex(ValueError, "cannot fit"):
            check_pin_placement(dict(groups=[group]), pdk=self.pdk)
        check_pin_placement(dict(exclude=["left:0-10", "left:10-15", "right:0-15"]))
        with self.assertRaisesRegex(ValueError, "overlapping pin exclusions"):
            check_pin_placement(dict(exclude=["left:*", "left:12-18"]))
        with self.assertRaises(ValueError) as err:
            schema.validate(dict(mode="typo", pin_placement=dict(
                annealing=True, groups=[group], min_distance=-1, thickness=[1, 0],
                exclude=["left:0-30", "left:20-40"], unknown=True)), required=False)
        for message in ("mode:", "unknown key", "annealing", "min_distance", "thickness", "overlapping"):
            self.assertIn(message, str(err.exception))
        self.assertNotIn("requires a soft macro", str(err.exception))

    def test_advisory_pin_failure_is_visible_in_summary(self):
        from sipath import verdict
        v = dict(execution="completed", verification="passed", notes=[], omitted=[],
                 checks={"pin_interface": dict(status="failed", required=False, attempt="views.0")})
        self.assertIn("Advisory pin_interface failed (views.0)", verdict.line(v))
        self.assertEqual(verdict.exit_code(v), 0)
        v["checks"]["pin_interface"]["status"] = "passed"
        self.assertNotIn("Advisory", verdict.line(v))

    def test_null_settings_use_defaults_through_placement(self):
        from sipath.designfile import design_from_dict
        raw = dict(groups=self.cfg["groups"], exclude=None, length=None, extension=None,
                   thickness=None, min_distance=None, corner_avoidance=0, strict=False)
        expected = dict(groups=self.cfg["groups"], corner_avoidance=0, strict=False)
        data = dict(name="x", top="x", mode="macro", pdk="sky130hd", netlist="x.v",
                    sdc="x.sdc", pin_placement=raw)
        d = design_from_dict(data, ".")
        self.assertEqual(d.pin_placement, expected)
        self.assertIn("exclude", raw)
        d.resolve(self.pdk)
        for random in (True, False):
            self.assertEqual(tcl.place_pins(self.pdk, random, raw),
                             tcl.place_pins(self.pdk, random, expected))
        d.pin_placement = dict(groups=None, exclude=None, copy_power_pins=None)
        self.assertEqual(d.resolve(self.pdk).pin_placement, {})
        with self.assertRaisesRegex(ValueError, "requires pin groups"):
            check_pin_placement(dict(groups=None, require_all_ports=True))

    def test_independent_pin_errors_keep_context(self):
        from sipath import schema
        cfg = dict(groups=[dict(region="left:*")], require_all_ports=True, min_distance="bad",
                   in_tracks=True, exclude=["side:*"])
        with self.assertRaises(ValueError) as err:
            schema.validate(dict(pin_placement=cfg), required=False)
        detail = str(err.exception)
        for text in ("pin_placement.groups[0].pins: required", "pin_placement.min_distance:",
                     "pin_placement: invalid pin region"):
            self.assertIn(text, detail)
        for text in ("requires pin groups", "in_tracks requires", "pin_placement: pin_placement:"):
            self.assertNotIn(text, detail)
        for distance in ("bad", float("inf"), -1, False):
            with self.assertRaises(ValueError) as err:
                check_pin_placement(dict(groups=self.cfg["groups"], min_distance=distance, exclude=["bad"]))
            lines = str(err.exception).splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(all(line.startswith("pin_placement") and line.count("pin_placement") == 1
                                for line in lines))
            self.assertNotIn("cannot fit", str(err.exception))

    def test_pin_tuples_preserve_order_and_constraints(self):
        from sipath import schema
        group = self.cfg["groups"][0]
        for groups, pins, exclude in [(tuple, list, list), (list, tuple, list),
                                      (list, list, tuple), (tuple, tuple, tuple)]:
            with self.subTest(groups=groups, pins=pins, exclude=exclude):
                cfg = dict(self.cfg, groups=groups([dict(group, pins=pins(group["pins"]))]),
                           exclude=exclude(self.cfg["exclude"]))
                check_pin_placement(cfg)
                schema.validate({"pin_placement": cfg}, required=False)
                d = Design("x", "x", None, "c.sdc", "macro", pin_placement=cfg)
                d.resolve(self.pdk)
                for random in (True, False):
                    self.assertEqual(tcl.place_pins(self.pdk, random=random, options=d.pin_placement),
                                     tcl.place_pins(self.pdk, random=random, options=self.cfg))

    def test_pin_tuple_items_and_unrelated_list_fields_still_checked(self):
        from sipath import schema
        for cfg, path in [
                (dict(groups=(None,)), "pin_placement.groups[0]: expected a mapping"),
                (dict(groups=(dict(pins=("a", 1), region="left:*"),)), "pin_placement.groups[0].pins[1]"),
                (dict(exclude=(False,)), "pin_placement.exclude[0]")]:
            with self.subTest(cfg=cfg), self.assertRaises(ValueError) as err:
                check_pin_placement(cfg)
            self.assertIn(path, str(err.exception))
        with self.assertRaisesRegex(ValueError, "rtl: expected list"):
            schema.validate({"rtl": ("a.v",)}, required=False)

    def test_malformed_api_inputs_name_the_field(self):
        from sipath import schema
        for cfg, path in [
                ([], "pin_placement: expected a mapping"),
                ({"groups": [None]}, "pin_placement.groups[0]: expected a mapping"),
                ({"groups": [{"region": "left:*"}]}, "pin_placement.groups[0].pins: required"),
                ({"groups": [{"pins": ["a"]}]}, "pin_placement.groups[0].region: required"),
                ({"groups": [{"pins": None, "region": "left:*"}]}, "pin_placement.groups[0].pins: required"),
                ({"groups": 1}, "pin_placement.groups: expected list"),
                ({"exclude": True}, "pin_placement.exclude: expected list"),
                ({"length": 1}, "pin_placement.length: expected point")]:
            for call in (lambda: check_pin_placement(cfg),
                         lambda: Design("d", "d", None, "d.sdc", "macro", pin_placement=cfg),
                         lambda: schema.validate({"pin_placement": cfg}, required=False)):
                with self.subTest(cfg=cfg), self.assertRaises(ValueError) as err:
                    call()
                self.assertIn(path, str(err.exception))

    def test_diagnostics_identify_placement_once(self):
        from sipath import schema
        cfg = dict(min_distance=-1, thickness=[0, 1])
        for call in (lambda: check_pin_placement(cfg, mode="die"),
                     lambda: schema.validate(dict(mode="die", pin_placement=cfg), required=False)):
            with self.assertRaises(ValueError) as err:
                call()
            lines = [m.strip() for m in str(err.exception).splitlines() if "pin_placement" in m]
            self.assertEqual(len(lines), 3)
            self.assertTrue(all(m.count("pin_placement") == 1 for m in lines))
            self.assertIn("pin_placement: invalid min_distance", lines)
            self.assertIn("pin_placement: requires a soft macro without harness-owned pins", lines)
