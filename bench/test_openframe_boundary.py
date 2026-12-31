"""Regression tests against the pinned netlists. Live geometry controls run in KLayout."""
from copy import deepcopy
from pathlib import Path
import unittest

from bench.openframe_boundary import ROLES, compare, reference


class OpenFrameBoundary(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / "sipath/harnesses/sources/openframe"
        self.top = (root / "golden/verilog/gl/caravel_openframe.v").read_text()
        self.io = (root / "chip_io_openframe.v").read_text()
        self.wrapper = """module openframe_project_wrapper ();
 input [43:0] gpio_in;
 output [43:0] gpio_out;
 output [43:0] gpio_oeb;
 inout vccd1;
 inout vccd2;
 inout vssd1;
 inout vssd2;
endmodule"""
        self.pads = {f"gpio[{i}]": {key: f"{net}[{i}]" for key, net in ROLES.values()} for i in range(44)}

    def expected(self):
        return reference(self.top, self.io, self.wrapper, self.pads)

    def test_powered_reference(self):
        nets = self.expected()
        self.assertEqual(len(nets["pads"]), 132)
        self.assertEqual(nets["pads"]["gpio[0].IN"], "gpio_in[0]")
        self.assertEqual(nets["pads"]["gpio[43].OE_N"], "gpio_oeb[43]")
        self.assertEqual(nets["supplies"], {n: n + "_core" for n in ("vccd1", "vccd2", "vssd1", "vssd2")})

    def test_bad_top_order_or_supply(self):
        top = self.top
        for before, after in ((r"\gpio_in[42]", r"\gpio_in[41]"), ("vccd1(vccd1_core)", "vccd1(vccd2_core)")):
            self.top = top.replace(before, after)
            with self.assertRaises(ValueError):
                self.expected()

    def test_wrong_pad_or_duplicate(self):
        io = self.io
        for before, after in ((".PAD(gpio[0])", ".PAD(gpio[1])"), (".IN(gpio_in[0])", ".IN(gpio_in[1])"),
                              (".IN(gpio_in[0])", ".IN(gpio_in[0]), .IN(gpio_in[0])")):
            self.io = io.replace(before, after)
            with self.assertRaises(ValueError):
                self.expected()

    def test_missing_power_pin_or_wrong_handoff(self):
        self.pads["gpio[0]"]["input"] = "gpio_in[1]"
        with self.assertRaisesRegex(ValueError, "manifest"):
            self.expected()
        self.pads["gpio[0]"]["input"] = "gpio_in[0]"
        self.wrapper = self.wrapper.replace("inout vssd2;", "// inout vssd2;")
        with self.assertRaisesRegex(ValueError, "vssd2"):
            self.expected()

    def test_each_fault_must_have_the_right_signature(self):
        expected = self.expected()
        swap = deepcopy(expected)
        for role in ROLES:
            a, b = f"gpio[0].{role}", f"gpio[1].{role}"
            swap["pads"][a], swap["pads"][b] = swap["pads"][b], swap["pads"][a]
        raw = {"intact": {"connections": deepcopy(expected)}, "pad_swap": {"connections": swap},
               "open": {"error": "open gpio_in[0] on 70 at contact"},
               "rail_open": {"error": "open vccd1 on 70 at contact"},
               "domain_tie": {"error": "short between vccd1_core and vccd2_core"},
               "rail_short": {"error": "short between vccd1_core and vssd1_core"},
               "control_short": {"error": "short between gpio_in[5] and gpio_slow_sel[5]"}}
        controls, errors = compare(expected, raw)
        self.assertFalse(errors)
        for fault in controls:
            bad = dict(raw, **{fault: {"error": "unrelated"}})
            self.assertFalse(compare(expected, bad)[0][fault])
            self.assertTrue(compare(expected, bad)[1])
        del raw["intact"]["connections"]["supplies"]["vssd1"]
        self.assertIn("vssd1", compare(expected, raw)[1][0])
        raw["intact"] = {"error": "short"}
        self.assertEqual(compare(expected, raw)[1], ["short"])
