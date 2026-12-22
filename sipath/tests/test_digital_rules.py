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
        s.value.return_value = "{a[0]} {a[1]} a0 clk"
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
