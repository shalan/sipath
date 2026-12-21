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
