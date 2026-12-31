import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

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
        empty = self.script()
        self.assertNotIn("-dont_add_pins", empty)
        self.assertNotIn("-pins ", empty)
        p.pin_layers = None
        self.assertEqual(empty, self.script())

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
                     "-core_offsets $__ring_offsets", "add_pdn_connect -grid {mg_u[0]} -layers {met4 met5}", "^VPWR$"):
            self.assertIn(part, text)

    @unittest.skipUnless(shutil.which("tclsh"), "needs tclsh")
    def test_ring_offsets_in_both_layer_orders(self):
        p = self.d.pdn
        p.rings, p.ring_offsets = True, [3, 4]
        fake = """
namespace eval ord { proc get_db_tech {} { return tech } }
proc tech {op layer} { return $layer }
proc met4 {op} { return VERTICAL }
proc met3 {op} { return HORIZONTAL }
proc add_pdn_ring {args} { puts [lindex $args [expr {[lsearch -exact $args -core_offsets] + 1}]] }
"""
        for layers, expected in [(["met3", "met4"], "4 3"), (["met4", "met3"], "3 4")]:
            p.ring_layers = layers
            commands = [line for line in self.script().splitlines() if "__ring_offsets" in line]
            result = subprocess.run(["tclsh"], input=fake + "\n".join(commands) + "\n",
                                    capture_output=True, text=True, check=True)
            self.assertEqual(result.stderr, "")
            self.assertEqual(result.stdout.strip(), expected)

    def test_extraction_refuses_an_unconnected_supply(self):
        """#779: by default; ``false`` only records it, unless the grid's description needs the check."""
        from types import SimpleNamespace
        from sipath.steps.finish import _require_grid
        good = {"connected": True, "unconnected_instances": [], "unconnected_shapes": 0}
        bad = {"connected": False, "unconnected_instances": ["_1_", "_2_", "_3_", "_4_"], "unconnected_shapes": 7}
        ctx = SimpleNamespace(params={}, design=self.d)
        _require_grid(ctx, {"VDD": good, "VSS": good})
        for given in ({}, {"require_grid_connected": True}):
            ctx.params = given
            with self.assertRaisesRegex(RuntimeError, r"VDD: 7 shape\(s\), 4 instance\(s\), e.g. _1_, _2_, _3_ \("):
                _require_grid(ctx, {"VDD": bad, "VSS": good})
        ctx.params = {"require_grid_connected": False}
        _require_grid(ctx, {"VDD": bad, "VSS": good})
        self.d.pdn.skip_trim = True
        with self.assertRaisesRegex(RuntimeError, "power grid not connected"):
            _require_grid(ctx, {"VDD": bad, "VSS": good})

    def test_cell_path_and_required_extraction(self):
        from sipath.params import resolve
        p = self.d.pdn
        def required():
            return resolve("extract", {"require_grid_connected": False}, self.pdk, self.d)["require_grid_connected"]
        self.assertFalse(required())
        self.assertTrue(resolve("extract", {}, self.pdk, self.d)["require_grid_connected"])
        p.skip_trim = True
        self.assertTrue(required())
        p.skip_trim = False
        p.obstructions = [dict(layer="met4", box=[1, 2, 3, 4])]
        self.assertTrue(required())
        p.obstructions = []
        p.enable_rails = False
        self.assertTrue(required())
        p.straps.append(Strap("met5", 2, 20))
        for p.connects in ([], [("met4", "met5")]):
            with self.assertRaisesRegex(ValueError, "cell supply layer met1"):
                self.d.resolve(self.pdk)
        p.straps.append(Strap("met1", 0.48, 20))
        with self.assertRaisesRegex(ValueError, "cannot reach"):
            self.d.resolve(self.pdk)
        p.connects.append(("met4", "met1"))
        self.assertNotIn("-followpins", self.script())

    def test_lef_minimums_and_macro_pairs(self):
        p = self.d.pdn
        m = Macro("ram", "ram.lef", grid_stripes=[Strap("met4", 1.6, 4, 0, 2)])
        self.d.macros = [m]
        with self.assertRaisesRegex(ValueError, "pitch"):
            self.d.resolve(self.pdk)
        with tempfile.TemporaryDirectory() as tmp:
            lef = Path(tmp) / "tech.lef"
            lef.write_text("""LAYER met4
 TYPE ROUTING ;
 WIDTH 0.4 ;
 MINWIDTH 0.3 ;
 SPACINGTABLE
 PARALLELRUNLENGTH 0
 WIDTH 0 0.3
 WIDTH 3 0.4 ;
END met4
LAYER met3
 TYPE ROUTING ;
 WIDTH 0.3 ;
 SPACING 0.3 ;
END met3
""")
            self.pdk.tech_lef = str(lef)
            m.grid_stripes = [Strap("met4", 1.6, 20, 0, 0.05)]
            with self.assertRaisesRegex(ValueError, "ram.grid_stripes.*spacing"):
                self.d.resolve(self.pdk)
            m.grid_stripes[0].spacing = 0.3
            p.straps[0].spacing = 0.05
            with self.assertRaisesRegex(ValueError, "met4 spacing"):
                self.d.resolve(self.pdk)
            p.straps[0].spacing = 150.3  # 0.1 um to the next pair
            with self.assertRaisesRegex(ValueError, "met4 spacing"):
                self.d.resolve(self.pdk)
            p.straps[0].spacing = 1.7
            p.rings, p.ring_layers = True, ["met3", "met4"]
            p.ring_widths = [0.01, 0.3]
            with self.assertRaisesRegex(ValueError, "met3 width"):
                self.d.resolve(self.pdk)
            p.ring_widths, p.ring_spacings = [0.3, 0.3], [0.05, 1.7]
            with self.assertRaisesRegex(ValueError, "met3 spacing"):
                self.d.resolve(self.pdk)
            p.ring_spacings = [0.3, 1.7]
            self.d.resolve(self.pdk)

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

    def test_lightweight_pdk_without_local_lef(self):
        from types import SimpleNamespace
        self.d.pdn = PdnSpec(rail_layer="metal1", rail_width=0.2, straps=[], connects=[])
        with self.assertWarnsRegex(UserWarning, "minimum width and spacing checks skipped"):
            script = tcl.pdn(self.d, SimpleNamespace(power_pins=[]))
        self.assertIn("-layer metal1 -width 0.2 -followpins", script)

    def test_embedded_ring_respects_parent_layers(self):
        from sipath.pdk import load
        for pdk, lo, hi, reserved in (
                (self.pdk, "met3", "met4", "met5"),
                (load("ihp-sg13g2-orfs", platforms="/p"), "Metal3", "Metal4", "TopMetal1")):
            self.d = Design("top", "top", "n.v", "c.sdc", "macro")
            for pair in (None, [reserved, hi], [hi, reserved]):
                with self.subTest(layers=pair, top=hi):
                    self.d.pdn = PdnSpec(rings=True, ring_layers=pair)
                    with self.assertRaisesRegex(ValueError, f"ring_layers: embedded macro.*{reserved}.*{hi}"):
                        self.d.resolve(pdk)
            self.d.pdn = PdnSpec(rings=True, ring_layers=[lo, hi])
            self.d.resolve(pdk)
            self.assertIn((lo, hi), self.d.pdn.effective_connects(pdk))

    def test_ihp_orfs_core_ring_defaults_are_scoped(self):
        from sipath.pdk import load
        pdk = load("ihp-sg13g2-orfs", platforms="/p")

        def core(**options):
            return Design("top", "top", "n.v", "c.sdc", "macro", is_core=True,
                          pdn=PdnSpec(**options)).resolve(pdk)

        plain = core()
        self.assertEqual(plain.pdn.straps[0].width, 1.8)
        self.assertEqual(plain.pdn.effective_connects(pdk), [("Metal1", "Metal4")])
        for pair in (None, ["TopMetal2", "TopMetal1"]):
            d = core(rings=True, ring_layers=pair)
            text = tcl.pdn(d.resolve(pdk), pdk)
            self.assertIn("-layer Metal4 -width 2.2", text)
            self.assertIn("-spacings 2.0", text)
            for layers in ("Metal1 Metal4", "Metal4 TopMetal2", "TopMetal1 TopMetal2"):
                self.assertEqual(text.count(f"add_pdn_connect -grid grid -layers {{{layers}}}"), 1)
        lower = core(rings=True, ring_layers=["Metal3", "Metal4"])
        self.assertEqual(lower.pdn.straps[0].width, 1.8)
        self.assertNotIn("TopMetal", tcl.pdn(lower, pdk))
        custom = core(rings=True, straps=[Strap("Metal4", 3, 30, 15)], ring_spacing=3,
                      connects=[("Metal1", "Metal4"), ("Metal4", "TopMetal2")])
        self.assertEqual((custom.pdn.straps[0].width, custom.pdn.ring_spacing), (3, 3))
        with self.assertRaisesRegex(ValueError, "cannot reach"):
            core(rings=True, connects=[("Metal1", "Metal4")])
        self.assertEqual(core().pdn.straps[0].width, 1.8)

    def test_ring_stack_checked_before_width(self):
        p = self.d.pdn
        p.rings, p.ring_layers, p.ring_width = True, ["met4", "met5"], -1
        with self.assertRaisesRegex(ValueError, "embedded macro.*met5"):
            self.script()
        self.d.is_core = True
        with self.assertRaisesRegex(ValueError, "met4 width"):
            self.script()

    def test_unknown_connection_layer_is_not_an_inactive_layer(self):
        self.d.pdn.connects = [("met1", "metx")]
        with self.assertRaisesRegex(ValueError, "unknown PDN layers.*metx"):
            self.script()
        self.d.pdn.connects = None
        self.pdk.pdn_defaults["connects"] = [["met1", "metx"]]
        self.d.is_core = True
        with self.assertRaisesRegex(ValueError, "inherited from PDK.*unknown PDN layers.*metx"):
            self.script()

    def test_connect_each_ring_once(self):
        self.d.is_core = True
        p = self.d.pdn
        p.rings, p.ring_layers = True, ["met5", "met4"]
        line = "add_pdn_connect -grid grid -layers {met4 met5}"
        self.assertEqual(self.script().count(line), 1)
        self.assertEqual(p.connects, [("met1", "met4")])
        p.connects.append(("met4", "met5"))
        self.assertEqual(self.script().count(line), 1)
        p.ring_layers = ["met2", "met3"]
        p.connects.pop()
        with self.assertRaisesRegex(ValueError, "cannot reach"):
            self.script()

    def test_grid_diagnostics(self):
        self.d.macros = [Macro("ram", "ram.lef", grid_stripes=[Strap("met4", 2, 3)])]
        with self.assertRaisesRegex(ValueError, "ram.grid_stripes.*pitch"):
            self.script()
        self.d.macros = []
        self.d.pdn.connects = None
        self.pdk.pdn_defaults["connects"] = [["met1", "met4"], ["met4", "met5"]]
        self.d.is_core = True
        with self.assertRaisesRegex(ValueError, "inherited from PDK.*inactive grid layers.*met5"):
            self.script()
        self.d.pdn = PdnSpec(connects=[("met1", "met1")])
        with self.assertRaisesRegex(ValueError, "repeats layer met1"):
            self.script()
        self.d.pdn.connects = [("met1", "met4")]
        self.d.pdn.straps = [Strap("met4", 1.6, 3.3)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.lef"
            path.write_text("Layer met4\n Type Routing ;\n Width 0.3 ;\n Spacing 0.3 ;\nEnd met4\n")
            self.pdk.tech_lef = str(path)
            with self.assertRaisesRegex(ValueError, "derived from pitch 3.3"):
                self.script()
            self.d.pdn.straps = [Strap("met4", 0.1, 3.3)]
            with self.assertRaisesRegex(ValueError, "met4 width") as caught:
                self.script()
            self.assertNotIn("derived from pitch", str(caught.exception))
