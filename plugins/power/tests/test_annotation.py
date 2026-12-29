"""Exercise connectivity repairs without relying on foundry cell names."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sipath_power.annotation import (
    bus_ranges,
    project,
    projection,
    read_activity,
    routes,
)

from sipath.liberty import CellLibrary
from sipath.netlist import Module


def gate(function):
    pins = {p: {"direction": "input"} for p in ("A", "B") if p in function}
    pins["Y"] = {"direction": "output", "function": function}
    return {"pins": pins}


LIB = CellLibrary.from_dict({
    "repeat": gate("A"), "flip": gate("!A"), "and": gate("A*B"),
    "filler": {"liberty": False},
    "diode": {"pins": {"D": {"direction": "input"}}},
    "tie": {"pins": {"HI": {"direction": "output", "function": "1"}, "LO": {"direction": "output", "function": "0"}}},
    "flop": {"pins": {"D": {"direction": "input"}, "Q": {"direction": "output", "function": "IQ"},
                      "QN": {"direction": "output", "function": "IQN"}}}})


def saif(path, rows):
    path.write_text("(SAIFILE\n(DURATION 10)\n(INSTANCE dut\n(NET\n" + "".join(
        f"({pin} (T0 {10 - high}) (T1 {high}) (TX 0) (TZ 0) (TC {count}) (IG 0))\n" for pin, high, count in rows)
        + ")\n)\n)\n")


class AnnotationTest(unittest.TestCase):
    def test_projection_includes_a_tie_used_only_as_a_spare(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = SimpleNamespace(session=object(), design=SimpleNamespace(top="dut"), path=root.joinpath)
            (root / "power_layout.v").write_text(
                "module dut (a); input a; tie spare (); filler fill (); endmodule\n")
            src, dst = root / "avg.saif", root / "layout.saif"
            saif(src, [("a", 4, 2)])
            with (patch("sipath_power.annotation.write_verilog"),
                  patch("sipath_power.annotation.liberty.query", return_value=LIB) as query):
                mapping = projection(ctx, src, {})
            query.assert_called_once_with(ctx.session, {"tie", "filler"})
            project(src, dst, mapping)
            self.assertEqual(read_activity(dst)[2], {
                ("", "a"): ("6", "4", "0", "0", "2", "0"),
                ("spare", "HI"): ("0", "10", "0", "0", "0", "0"),
                ("spare", "LO"): ("10", "0", "0", "0", "0", "0"),
            })

    def test_disconnected_logic_keeps_only_measured_outputs(self):
        module = Module("dut")
        module.inst("spare", "flop")
        measured = {("spare", "Q"), ("spare", "D")}
        self.assertEqual(routes(module, LIB, measured), {("spare", "Q"): (("spare", "Q"), False)})

    def test_inserted_chain_and_repaired_pin_swap(self):
        module = Module("chip")
        module.port("d", "input", 2)
        module.port("y", "output")
        module.inst("buf", "repeat", A="d[0]", Y="n1")
        module.inst("inv", "flip", A="n1", Y="n2")
        module.inst("u/c[2]", "and", A="d[1]", B="n2", Y="y")
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp)/"source", Path(tmp)/"target"
            src.write_text(r"""(SAIFILE
 (DURATION 10)
 (INSTANCE dut
  (NET
   (d[0] (T0 1) (T1 9) (TX 0) (TZ 0) (TC 1) (IG 0))
   (d[1] (T0 5) (T1 5) (TX 0) (TZ 0) (TC 2) (IG 0))
  )
  (INSTANCE u
   (INSTANCE c\[2\]
    (NET
     (A (T0 1) (T1 9) (TX 0) (TZ 0) (TC 1) (IG 0))
     (B (T0 5) (T1 5) (TX 0) (TZ 0) (TC 2) (IG 0))
     (Y (T0 7) (T1 3) (TX 0) (TZ 0) (TC 3) (IG 0))
    )
   )
  )
 )
)
""")
            _, _, data = read_activity(src)
            mapped = routes(module, LIB, data)
            project(src, dst, mapped)
            _, _, result = read_activity(dst)
            self.assertEqual(result["buf", "Y"], data["", "d[0]"])
            self.assertEqual(result["inv", "Y"], ("9", "1", "0", "0", "1", "0"))
            self.assertEqual(result["u/c[2]", "A"], data["", "d[1]"])
            self.assertEqual(result["u/c[2]", "B"], result["inv", "Y"])
            self.assertEqual(result["", "y"], data["u/c[2]", "Y"])
            self.assertEqual(len(result), 10)

    def test_unresolved_drivers_never_use_old_sink_activity(self):
        m = Module("dut")
        m.inst("x", "repeat", A="floating", Y="wire")
        m.inst("n", "flip", A="loop", Y="loop")
        m.inst("a", "and", A="wire", B="loop", Y="shared")
        m.inst("b", "and", A="shared", B="loop", Y="shared")
        measured = {("a", "A"), ("a", "B"), ("a", "Y"), ("b", "Y")}
        self.assertEqual(routes(m, LIB, measured), {})

    def test_missing_activity_in_cycle_stops_measurement(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)/"cycle"
            src.write_text("(SAIFILE\n(DURATION 10)\n(INSTANCE dut\n(NET\n"
                           "(b (T0 0) (T1 0) (TX 0) (TZ 0) (TC 0) (IG 0))\n)\n)\n)\n")
            with self.assertRaisesRegex(ValueError, "missing driver"):
                project(src, src, {("buf", "A"): (("", "d"), True)})

    def test_invalid_duration_stops_projection_before_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "cycle"
            for header in ("", "(DURATION 0)", "(DURATION 1)\n(DURATION 2)"):
                with self.subTest(header=header):
                    original = (f"(SAIFILE\n{header}\n(INSTANCE dut\n(NET\n"
                                "(a (T0 4) (T1 6) (TX 0) (TZ 0) (TC 1) (IG 0))\n)\n)\n)\n")
                    src.write_text(original)
                    with self.assertRaisesRegex(ValueError, "DURATION"):
                        project(src, src, {("tie", "HI"): ("1", False)})
                    self.assertEqual(src.read_text(), original)

    def test_bus_bits_keep_their_declared_numbers(self):
        """The converter numbers every bus from its rightmost bit, 0 up, except a one-bit bus."""
        with tempfile.TemporaryDirectory() as tmp:
            vcd, src = Path(tmp)/"v", Path(tmp)/"s"
            vcd.write_text("$scope module tb $end\n $var wire 3 % up [7:9] $end\n $scope module dut $end\n"
                           "  $var wire 3 % up [0:2] $end\n  $var wire 2 & off [9:8] $end\n"
                           "  $var wire 1 ' one [5:5] $end\n  $var wire 1 # clk $end\n"
                           "  $scope module u $end\n   $var wire 2 ( off [0:1] $end\n  $upscope $end\n"
                           " $upscope $end\n$upscope $end\n$enddefinitions $end\n")
            ranges = bus_ranges(vcd, "tb.dut")
            self.assertEqual(ranges, {"up": (0, 2), "off": (9, 8), "one": (5, 5)})
            saif(src, [("up[0]", 1, 1), ("up[1]", 2, 2), ("up[2]", 3, 3), ("off[0]", 4, 4), ("off[1]", 5, 5),
                       ("one[5]", 6, 6), ("clk", 7, 7)])
            _, _, data = read_activity(src, ranges)
            self.assertEqual({pin: int(v[4]) for (_, pin), v in data.items()},
                             {"up[2]": 1, "up[1]": 2, "up[0]": 3, "off[8]": 4, "off[9]": 5, "one[5]": 6, "clk": 7})

    def test_cells_the_simulation_does_not_hold(self):
        """A diode takes its net's activity, a tie cell a constant, an output without a net its own."""
        m = Module("dut")
        m.port("d", "input")
        m.port("a", "inout")
        m.port("b", "inout")
        m.assigns.append(("b", "a"))
        m.inst("ANTENNA_1", "diode", D="d")
        m.inst("t", "tie", LO="low")
        m.inst("n", "flip", A="low", Y="high")
        m.inst("f", "flop", D="high", Q="q")
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp)/"s", Path(tmp)/"d"
            src.write_text("(SAIFILE\n(DURATION 10)\n(INSTANCE dut\n(NET\n(d (T0 4) (T1 6) (TX 0) (TZ 0) (TC 3) (IG 0))\n"
                           "(a (T0 10) (T1 0) (TX 0) (TZ 0) (TC 0) (IG 0))\n(b (T0 9) (T1 1) (TX 0) (TZ 0) (TC 1) "
                           "(IG 0))\n)\n(INSTANCE f\n(NET\n(Q (T0 1) (T1 9) (TX 0) (TZ 0) (TC 1) (IG 0))\n"
                           "(QN (T0 9) (T1 1) (TX 0) (TZ 0) (TC 1) (IG 0))\n)\n)\n)\n)\n")
            data = read_activity(src)[2]
            project(src, dst, routes(m, LIB, data))
            got = {k: tuple(map(int, v[:2])) + (int(v[4]),) for k, v in read_activity(dst)[2].items()}
        low, high = (10, 0, 0), (0, 10, 0)
        self.assertEqual(got, {("", "d"): (4, 6, 3), ("", "a"): low, ("", "b"): (9, 1, 1),
                               ("ANTENNA_1", "D"): (4, 6, 3), ("t", "LO"): low, ("t", "HI"): high,
                               ("n", "A"): low, ("n", "Y"): high, ("f", "D"): high,
                               ("f", "Q"): (1, 9, 1), ("f", "QN"): (9, 1, 1)})

