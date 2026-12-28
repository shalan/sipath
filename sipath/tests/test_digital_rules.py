import unittest
from unittest.mock import Mock

from sipath.design import Design
from sipath.tests.common import sky130hd
from sipath.tools.openroad import tcl
from sipath.tools.openroad.ops import route


class DigitalRules(unittest.TestCase):
    def setUp(self):
        self.pdk = sky130hd("/p")
        self.pdk.clock_min_layer = "met3"
        self.d = Design("top", "top", "n.v", "c.sdc", "macro").resolve(self.pdk)

    def test_ranges(self):
        d = self.d
        self.assertIn("-signal met1-met4 -clock met3-met4", tcl.routing_layers(d, self.pdk))
        d.clock_min_layer = "met1"
        self.assertIn("-signal met1-met4 -clock met1-met4", tcl.routing_layers(d, self.pdk))
        d.clock_max_layer = "met3"
        self.assertIn("-signal met1-met4 -clock met1-met3", tcl.routing_layers(d, self.pdk))
        for low, high in (("met4", "met2"), ("met1", "met5"), ("oops", "met4")):
            d.clock_min_layer, d.clock_max_layer = low, high
            with self.assertRaises(ValueError):
                d.resolve(self.pdk)

    def test_obstructions_and_bus(self):
        d, s = self.d, Mock()
        d.routing_obstructions = [dict(layer="met4", box=[40, 40, 43, 43])]
        d.digital_ndrs = [dict(name="WIDE", nets=["a[*]"], width=dict(met3=0.4))]
        s.value.return_value = "{{a[0]} {a[1]} a0 clk} {}"
        targets = route.install_constraints(s, d, self.pdk)
        self.assertEqual(targets, {"WIDE": ["a[0]", "a[1]"]})
        cmd = s.run.call_args_list[0].args[0]
        self.assertIn("create_obstruction -region {40 40 43 43} -layer met4", cmd)
        self.assertIn("assign_ndr -ndr WIDE -net {a[1]}", cmd)
        self.assertIn("getNonDefaultRule", s.run.call_args_list[-1].args[0])
        self.assertIn("-congestion_iterations 30 -allow_congestion",
                      route.global_route_digital("r", dict(congestion_iterations=30, allow_congestion=True)))
        with self.assertRaises(ValueError):
            route.expand_rules(d.digital_ndrs, {"a0"})
        with self.assertRaises(ValueError):
            route.expand_rules(d.digital_ndrs+[dict(name="X", nets=["a[0]"])], {"a[0]"})

    def test_invalid_constraints(self):
        for k, val in [("routing_obstructions", [dict(layer="met4", box=[3, 1, 2, 4])]),
                       ("global_routing", dict(congestion_iterations=0)),
                       ("digital_ndrs", [dict(name="X", nets=["a"], width={"met3": float("nan")})]),
                       ("digital_ndrs", [dict(name="Y", nets=["a"], spacing={"bad": 0.5})])]:
            with self.assertRaises(ValueError, msg=k):
                Design("d", "t", None, "s", "macro", **{k: val}).resolve(self.pdk)

    def test_internal_and_external_bus_bits(self):
        nets = {"a[3]", r"x\[3\]", r"x\[2\]", "x3", "x_3", "a?3"}
        def select(*patterns):
            return route.expand_rules([dict(name="W", nets=patterns)], nets)["W"]
        self.assertEqual(select("x[*]", "a[3]"), ["a[3]", r"x\[2\]", r"x\[3\]"])
        self.assertEqual(select("x[3]"), [r"x\[3\]"])
        self.assertEqual(select(r"x\[3\]"), [r"x\[3\]"])
        self.assertEqual(select("a?3"), ["a?3"])
        nets.add("x[3]")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            select("x[3]")

    def test_independent_core_and_clock_ranges(self):
        from sipath.pdk import load
        # Same routing stack and limits as ihp-sg13g2, without requiring a local kit.
        pdk = load("ihp-sg13g2-orfs", platforms="/p")
        d = Design("top", "top", "n.v", "c.sdc", "macro", is_core=True, max_route_layer="TopMetal1")
        baseline = tcl.routing_layers(d.resolve(pdk), pdk)
        d.global_routing = dict(congestion_iterations=60)
        self.assertEqual(tcl.routing_layers(d.resolve(pdk), pdk), baseline)
        d.max_route_layer, d.clock_max_layer = "Metal5", "TopMetal1"
        self.assertIn("-signal Metal2-Metal5 -clock Metal2-TopMetal1", tcl.routing_layers(d.resolve(pdk), pdk))
        d.is_core = False
        d.max_route_layer = "Metal4"
        with self.assertRaisesRegex(ValueError, "invalid routing range"):
            d.resolve(pdk)

    def test_clock_collisions_and_tech_vias(self):
        import tempfile
        from pathlib import Path
        d = self.d
        d.clock_nets = ["sys_clk"]
        for name, nets, error in [("ANALOG_SH", ["x[3]"], "reserved"), ("CTS_NDR_0", ["a"], "reserved"),
                                  ("WIDE", ["sys_clk"], "managed by CTS"), ("WIDE", ["clk"], "managed by CTS")]:
            d.digital_ndrs = [dict(name=name, nets=nets, width={"met3": 0.4})]
            with self.assertRaisesRegex(ValueError, error):
                d.resolve(self.pdk)
        d.digital_ndrs = [dict(name="W", nets=["x[*]"], width={"met3": 0.4}, vias=["BAD"])]
        with tempfile.TemporaryDirectory() as tmp:
            lef = Path(tmp) / "tech.lef"
            lef.write_text("VIA M3M4_PR DEFAULT\nEND M3M4_PR\nVIARULE BAD GENERATE\nEND BAD\n")
            self.pdk.tech_lef = str(lef)
            with self.assertRaisesRegex(ValueError, "unknown technology vias.*BAD"):
                d.resolve(self.pdk)
            d.digital_ndrs[0]["vias"] = ["M3M4_PR"]
            d.resolve(self.pdk)
            s = Mock()
            s.value.return_value = r"{{x\[0\]} {x\[1\]}} {}"
            targets = route.install_constraints(s, d, self.pdk)
            self.assertEqual(targets, {"W": [r"x\[0\]", r"x\[1\]"]})
            script = s.run.call_args_list[0].args[0]
            self.assertLess(script.index("findVia M3M4_PR"), script.index("create_ndr"))
            self.assertLess(script.rindex("getNonDefaultRule"), script.index("create_ndr"))
            self.assertIn("[$__prior getName]", script)
            self.assertIn("getSigType", script)

    def test_repair_requires_original_evidence(self):
        from sipath.steps.route import route_repair
        ctx = Mock(design=self.d, params={})
        self.d.layout = "imported.odb"
        self.d.digital_ndrs = [dict(name="W", nets=["x[3]"], width={"met3": 0.4})]
        ctx.ancestor_output.side_effect = KeyError("no producing step")
        with self.assertRaisesRegex(ValueError, "missing digital rule assignment evidence"):
            route_repair(ctx)
        ctx.session.run.assert_not_called()

    def _clean_route(self, ctx):
        import tempfile
        from pathlib import Path
        from sipath.tools.openroad.session import Result
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        ctx.path.side_effect = lambda name: str(Path(work.name) / name)

        def run(script):
            if "-output_drc " in script:
                report, = tcl.tcl_words(script.split("-output_drc ", 1)[1])
                Path(report).touch()
            return Result(0, "", "Number of violations = 0")

        ctx.session.run.side_effect = run

    def test_patch_options_for_subset_and_full_route(self):
        from unittest.mock import patch
        from sipath import eco
        self.d.global_routing = dict(macro_extension=2, congestion_iterations=63, allow_congestion=True)
        for limit, mode in ((4, "incremental"), (0, "full")):
            s = Mock()
            ctx = Mock(session=s, design=self.d, pdk=self.pdk, metrics={})
            self._clean_route(ctx)
            with (patch.object(eco, "_destroy_wires", return_value=1),
                  patch.object(eco, "_wire_signature", return_value={}),
                  patch.object(eco.eco_ops, "unwired_digital", return_value=[]),
                  patch("sipath.minarea.repair", return_value={})):
                result = eco.patch_route(ctx, {"x[3]"}, {}, "", limit)
            self.assertEqual(result["route_mode"], mode)
            commands = "\n".join(c.args[0] for c in s.run.call_args_list)
            self.assertIn("set_macro_extension 2", commands)
            self.assertIn("global_route -congestion_iterations 63 -allow_congestion", commands)
        self.assertIn("\nglobal_route\n", tcl.route_subset(["a"], "drc"))

    def test_ihp_via_spelling_and_extra_lefs(self):
        import tempfile
        from pathlib import Path
        from sipath.lef import tech_vias
        from sipath.pdk import load
        pdk = load("ihp-sg13g2-orfs", platforms="/p")
        d = Design("top", "top", "n.v", "c.sdc", "macro", is_core=True, clock_min_layer="Metal1",
                   min_route_layer="Metal1", digital_ndrs=[
                       dict(name="W", nets=["a[*]"], width={"Metal3": 0.4}, vias=["Via1_XX", "Via2_XX"])])
        with tempfile.TemporaryDirectory() as tmp:
            tech = Path(tmp) / "tech.lef"
            tech.write_text("Via  Via1_XX DEFAULT\nEnd Via1_XX\nViaRule excluded GENERATE\nEnd excluded\n")
            extra = Path(tmp) / "extra.lef"
            extra.write_text("via Via2_XX default\nend Via2_XX\n")
            self.assertEqual(tech_vias(str(tech)), {"Via1_XX"})
            pdk.tech_lef = str(tech)
            with self.assertRaisesRegex(ValueError, "Via2_XX"):
                d.resolve(pdk)
            d.extra_lefs = [str(extra)]
            self.assertIn("-signal Metal1-Metal5 -clock Metal1-Metal5", tcl.routing_layers(d.resolve(pdk), pdk))
            d.digital_ndrs[0]["vias"] = ["via1_xx"]
            with self.assertRaisesRegex(ValueError, "via1_xx"):
                d.resolve(pdk)

    def test_macro_via_and_runner_only_lefs(self):
        import tempfile
        from pathlib import Path
        from sipath.design import Macro
        d, s = self.d, Mock()
        rule = dict(name="WIDE", nets=["data"], width={"met3": 0.4}, vias=["MacroVia"])
        d.digital_ndrs = [rule]
        with tempfile.TemporaryDirectory() as tmp:
            tech, macro = Path(tmp, "tech.lef"), Path(tmp, "macro.lef")
            tech.write_text("VIA Via1\nEND Via1\n")
            macro.write_text("VIA MacroVia\nEND MacroVia\n")
            self.pdk.tech_lef = str(tech)
            d.macros = [Macro("mem", str(macro))]
            d.resolve(self.pdk)
            rule["vias"] = ["macrovia"]
            with self.assertRaisesRegex(ValueError, "WIDE.*macrovia"):
                d.resolve(self.pdk)
            s.value.return_value = "data {}"
            for paths in ([str(Path(tmp, "runner.lef"))], []):
                d.extra_lefs = paths
                if not paths:
                    d.macros[0].lef = str(Path(tmp, "remote-macro.lef"))
                d.resolve(self.pdk)
                s.reset_mock()
                route.install_constraints(s, d, self.pdk)
                script = s.run.call_args_list[0].args[0]
                self.assertIn("WIDE: unknown technology via macrovia in the linked database", script)
                self.assertLess(script.index("findVia macrovia"), script.index("create_ndr"))

    def test_wide_fill_obstructions_are_scoped_and_removed(self):
        from sipath.tools.openroad.ops import finish
        s = Mock()
        finish.density_fill(s, "fill.json", obstruct_unseen=True)
        self.assertNotIn("dbWirePathItr", s.run.call_args.args[0])
        finish.density_fill(s, "fill.json", obstruct_unseen=True, ndr_names=["WIDE"])
        script = s.run.call_args.args[0]
        self.assertIn("getNonDefaultRule", script)
        self.assertIn("[$lr getWidth] > [$layer getWidth]", script)
        self.assertLess(script.index("::__fill_wide_wires {WIDE}"), script.index("density_fill"))
        self.assertLess(script.index("density_fill"), script.index("dbObstruction_destroy"))
        self.assertLess(script.index("dbObstruction_destroy"), script.index("return -options"))

    def test_literal_generated_clocks_and_wildcards(self):
        d, s = self.d, Mock()
        rule = dict(name="WIDE", nets=["clknet_0_clk"], width={"met3": 0.4})
        d.digital_ndrs = [rule]
        s.value.return_value = r"clk_data {clknet_0_clk {clk\[2\]}}"
        for name in ("clknet_0_clk", "clk[2]"):
            rule["nets"] = ["clk*", name]
            with self.assertRaisesRegex(ValueError, "WIDE: clock net.*managed by CTS"):
                route.install_constraints(s, d, self.pdk)
        s.run.assert_not_called()
        rule["nets"] = ["clk*"]
        self.assertEqual(route.rule_targets(s, d), {"WIDE": ["clk_data"]})

    def test_clock_filter_and_antenna_recovery(self):
        from unittest.mock import patch
        from sipath.steps import common
        d, s = self.d, Mock()
        d.clock_nets = ["core_clk"]
        d.digital_ndrs = [dict(name="W", nets=["c*"], width={"met3": 0.4})]
        d.resolve(self.pdk)
        s.value.return_value = "{clk core_clk count} {}"
        self.assertEqual(route.rule_targets(s, d), {"W": ["count"]})
        self.assertIn("CTS_NDR_*", s.value.call_args.args[0])
        s.value.return_value = "{clk core_clk} {}"
        with self.assertRaisesRegex(ValueError, "no eligible"):
            route.rule_targets(s, d)
        d.global_routing = dict(macro_extension=1, congestion_iterations=37, allow_congestion=True)
        ctx = Mock(session=s, design=d, params={}, metrics={})
        self._clean_route(ctx)
        with patch.object(common.db, "unwired_nets", return_value=[]):
            self.assertEqual(common._recover_unwired(ctx, {}, [("count", 0)], "test"), [])
        self.assertEqual(s.run.call_args_list[-2].args[0], "set_macro_extension 1")
        self.assertIn("global_route -congestion_iterations 37 -allow_congestion", s.run.call_args.args[0])
