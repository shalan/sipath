"""Exercise connectivity repairs without relying on foundry cell names."""
import tempfile
import unittest
from pathlib import Path

from sipath_power.annotation import project, read_activity, routes

from sipath.liberty import CellLibrary
from sipath.netlist import Module


def gate(function):
    pins = {p: {"direction": "input"} for p in ("A", "B") if p in function}
    pins["Y"] = {"direction": "output", "function": function}
    return {"pins": pins}


LIB = CellLibrary.from_dict({"repeat": gate("A"), "flip": gate("!A"), "and": gate("A*B")})


class AnnotationTest(unittest.TestCase):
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
            src.write_text("(SAIFILE\n(INSTANCE dut\n(NET\n"
                           "(b (T0 0) (T1 0) (TX 0) (TZ 0) (TC 0) (IG 0))\n)\n)\n)\n")
            with self.assertRaisesRegex(ValueError, "missing driver"):
                project(src, src, {("buf", "A"): (("", "d"), True)})
