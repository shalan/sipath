import unittest

from sipath.design import Design, PdnSpec, Strap, Macro
from sipath.tests.common import sky130hd
from sipath.tools.openroad import tcl


class PdnGeometry(unittest.TestCase):
    def setUp(self):
        self.pdk = sky130hd("/p")
        self.d = Design("top", "top", "n.v", "c.sdc", "macro")
        self.d.pdn = PdnSpec(straps=[Strap("met4", 1.6, 153.6, 16.32, 1.7)], starts_with="POWER",
                             pin_layers=["met4"], connects=[("met1", "met4")])

    def script(self):
        return tcl.pdn(self.d.resolve(self.pdk), self.pdk)

    def test_pair_and_scoped_blockage(self):
        p = self.d.pdn
        p.obstructions = [dict(layer="met4", box=[1, 2, 3, 4])]
        p.skip_trim = True
        text = self.script()
        self.assertIn("-starts_with POWER -pins {met4}", text)
        self.assertIn("-width 1.6 -pitch 153.6 -offset 16.32 -spacing 1.7", text)
        self.assertAlmostEqual(p.straps[0].width + p.straps[0].spacing, 3.3)
        self.assertLess(text.index("dbObstruction_create"), text.index("pdngen -skip_trim"))
        self.assertLess(text.index("finally"), text.index("dbObstruction_destroy"))
        p.pin_layers = []
        self.assertIn("-dont_add_pins", self.script())

    def test_two_layers_and_macro(self):
        self.d.is_core = True
        self.d.macros = [Macro("u[0]", "macro.lef", supplies={"^VPWR$": "VDD", "^VGND$": "VSS"})]
        p = self.d.pdn
        p.straps.append(Strap("met5", 1.6, 150, 16, 2.0, "GROUND"))
        p.connects.append(("met4", "met5"))
        p.macro_connects = [("met4", "met5")]
        p.macro_halo = [2, 3]
        p.rings, p.ring_widths, p.ring_offsets, p.ring_spacings = True, [1, 2], [3, 4], [2, 3]
        text = self.script()
        for part in ("-spacing 2.0 -starts_with GROUND", "-halo {2 3}", "-widths {1 2} -spacings {2 3}",
                     "-core_offsets {3 4}", "add_pdn_connect -grid {mg_u[0]} -layers {met4 met5}", "^VPWR$"):
            self.assertIn(part, text)

    def test_bad_grid(self):
        for field, value in [("starts_with", "OTHER"), ("pin_layers", ["met5"]),
                             ("obstructions", [dict(layer="met4", box=[4, 1, 3, 2])]),
                             ("extend_to", "core_ring"), ("enable_rails", False)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.setUp()
                setattr(self.d.pdn, field, value)
                self.script()
        for value in (0, -1, float("nan"), 153):
            with self.assertRaises(ValueError):
                Strap("met4", 1.6, 153.6, 16, value).validate_pair()
        self.setUp()
        self.d.supply_names = {"VDD": "short", "VSS": "short"}
        with self.assertRaises(ValueError):
            self.script()
