"""A small two-row write bus, with no PDK or OpenROAD dependency."""
from types import SimpleNamespace
import unittest
from unittest.mock import DEFAULT, Mock, patch

from sipath import busplace, macroplace, params
from sipath.macroplace import MacroBox, Rules, orient_side, oriented_size


class BusPlacement(unittest.TestCase):
    def test_fanout_signatures(self):
        params.check("macros", {"method": "bus", "bus_min_bits": 3})
        data = {f"din0[{i}]": f"w[{i}]" for i in range(4)}
        controls = {f"addr[{i}]": f"a[{i}]" for i in range(8)}
        pins = {n: {**data, **controls, "clk": "clk", "reset": "rst"} for n in "dcba"}
        pins["x"] = {**controls, **{pin: "tied" for pin in data}}
        names, port, nets = busplace.shared(pins)[0]
        self.assertEqual((names, port, len(nets)), (tuple("abcd"), "din0", 4))
        self.assertEqual(len(busplace.shared(pins, ["addr"])[0][0]), 5)
        pins["d"]["din0[1]"] = "other"
        self.assertFalse(busplace.shared(pins))
        self.assertEqual(busplace.shared(pins, minimum=3)[0][0], names)
        self.assertFalse(busplace.shared({n: {p: "tie" for p in data} for n in "ab"}))

    def plan(self, allowed=("R0", "MX"), keepouts=(), placed=None, center=True):
        banks = [SimpleNamespace(inst=name, orient="R0") for name in "abcd"]

        def mbox(m, o, x, y):
            w, h = oriented_size(100, 60, o)
            return MacroBox(m.inst, (x, y, x + w, y + h), 4, frozenset([orient_side("bottom", o, 100, 60)]))
        return busplace.channel(banks, (100, 60), [(15, 1), (85, 1)], dict.fromkeys("abcd", allowed),
                                (0, 0, 500, 500), (3, 5, 10, 10), keepouts, placed or [],
                                Rules(channel=10, pin_clearance=20), mbox, center)

    def test_channel_span_and_grid(self):
        cost, trial = self.plan()
        self.assertEqual(cost, 2 * (120 + 22))
        self.assertEqual([o for _, o, _, _ in trial], ["MX", "R0"] * 2)
        self.assertTrue(all((x - 3) % 10 == (y - 5) % 10 == 0 for _, _, x, y in trial))
        self.assertEqual(self.plan(), (cost, trial))
        self.assertIsNone(self.plan(("R0",)))
        self.assertIsNone(self.plan(keepouts=[(0, 0, 500, 500)]))
        self.assertIsNone(self.plan(placed=[MacroBox("fixed", (1, 1, 499, 499), 0)]))
        self.assertIsNotNone(self.plan(("R90", "R270")))
        # a group that is not every macro keeps to an edge, at the same cost
        edge, corner = self.plan(center=False)
        self.assertEqual((edge, min(x for _, _, x, _ in corner)), (cost, 13))
        self.assertLess(min(x for _, _, x, _ in corner), min(x for _, _, x, _ in trial))

    def test_groups_that_block_the_rest_are_dropped(self):
        # "small" in the middle of the core leaves no room for "large": both by the seeded search, large first
        sizes = {"large": (600, 600, frozenset()), "small": (100, 100, frozenset())}
        macros = [SimpleNamespace(inst=n, location=None, orients=None, orient="R0", halo=0) for n in sizes]
        design = SimpleNamespace(macros=macros, keepouts=[], analog_nets=[], analog_supplies=[], macro_channel=0,
                                 macro_pin_clearance=0, analog_guard=0, row_rules=None)
        ctx = SimpleNamespace(design=design, session=Mock(), params={"method": "bus", "evaluate": False}, pdk=None,
                              outputs={}, metrics={})

        def groups(ctx, autos, core, grid, keepouts, placed, *rest):
            placed.append(MacroBox("small", (450, 450, 550, 550), 0))
            ctx.outputs["bus_groups"] = [{"banks": ["small"], "input_hpwl_um": 5.0},
                                         {"fallback": "no legal facing candidate"}]
            return {"small": {"mode": "auto", "method": "bus"}}
        with (patch.multiple(macroplace.ops, load_helpers=DEFAULT, set_position=DEFAULT, unplace=DEFAULT,
                             cut_rows=DEFAULT, first_row=Mock(return_value=(0, 0, 1, 1)),
                             try_position=Mock(return_value=(1.0, 0.0)), macro_hpwl=Mock(return_value=0.0),
                             macro_hpwl_skipped=Mock(return_value=0)) as ops,
              patch.object(macroplace.db_ops, "dbu", return_value=1),
              patch("sipath.chip._core", return_value=(0, 0, 1000, 1000)),
              patch.object(macroplace, "_analog_insts", return_value=set()),
              patch.object(macroplace, "row_min_width", return_value=1),
              patch.object(macroplace, "_master_sides", side_effect=lambda ctx, inst: sizes[inst]),
              patch("sipath.busplace.place_groups", side_effect=groups)):
            out = macroplace.place(ctx)
            ops["unplace"].assert_called_once_with(ctx.session, ["large", "small"])
        self.assertEqual({k: v["method"] for k, v in out.items()}, {"large": "random", "small": "random"})
        self.assertEqual(ctx.outputs["macro_rule_check"], {"large": "ok", "small": "ok"})
        self.assertEqual([r["fallback"] for r in ctx.outputs["bus_groups"]],
                         ["no legal position for large beside the groups", "no legal facing candidate"])
        self.assertNotIn("input_hpwl_um", ctx.outputs["bus_groups"][0])
