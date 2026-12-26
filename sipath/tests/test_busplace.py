"""A small two-row write bus, with no PDK or OpenROAD dependency."""
from types import SimpleNamespace
import unittest

from sipath import busplace, params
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

    def plan(self, allowed=("R0", "MX"), keepouts=(), placed=None):
        banks = [SimpleNamespace(inst=name, orient="R0") for name in "abcd"]

        def mbox(m, o, x, y):
            w, h = oriented_size(100, 60, o)
            return MacroBox(m.inst, (x, y, x + w, y + h), 4, frozenset([orient_side("bottom", o, 100, 60)]))
        return busplace.channel(banks, (100, 60), [(15, 1), (85, 1)], dict.fromkeys("abcd", allowed),
                                (0, 0, 500, 500), (3, 5, 10, 10), keepouts, placed or [],
                                Rules(channel=10, pin_clearance=20), mbox)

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
