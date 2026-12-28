"""Trace validation and command tests using Verilator-style VCDs."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sipath_power.activity import cycle_files, trace_command, verilator, window
from sipath_power.profile import zero_activity

VCD = r"""$timescale 1ps $end
$scope module tb $end
$scope module dut $end
$var wire 1 ! clk $end
$var wire 1 ? slow $end
$scope module \u[1] $end
$var wire 1 % a $end
$upscope $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0!
0?
0%
#5000
1!
#10000
0!
1?
#11000
1%
#15000
1!
#20000
0!
0?
#21000
0%
#22000
1%
#23000
0%
#25000
1!
#30000
0!
1?
#35000
1!
#40000
0!
0?
"""


class TraceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vcd = self.root / "activity.vcd"
        self.vcd.write_text(VCD)
        self.cfg = SimpleNamespace(top="dut", sim_top="tb", period_ns=10, testbench="a b.sv",
                                   sources=["pkg.sv"], clock="clk", vcd_scope="tb.dut",
                                   scopes=[{"vcd_scope": r"tb.dut.\u[1]"}], allow_partial=False, max_cycles=4)

    def test_argv(self):
        build = verilator(self.cfg, "synth.v", 2)
        self.assertEqual(build[:3], ["verilator", "--binary", "--timing"])
        self.assertEqual(build[-4:], ["pkg.sv", "a b.sv", "synth.v", "/tmp/cells.v"])
        for mode in ("average", "peak", "glitch"):
            cmd = trace_command(self.cfg, "wave.vcd", "result", mode)
            self.assertEqual("--only-glitches" in cmd, mode == "glitch")
            self.assertEqual("--per-clock-cycle" in cmd, mode != "average")
            self.assertEqual(cmd[cmd.index("--limit-scope") + 1], self.cfg.vcd_scope)
            self.assertAlmostEqual(float(cmd[2]), 1e8, places=3)
            self.assertEqual(cmd[-1], "wave.vcd")

    def test_two_clocks_and_escaped_scope(self):
        self.assertEqual(window(self.vcd, self.cfg)["cycles"], 4)
        self.cfg.clock, self.cfg.period_ns = "slow", 20
        self.assertEqual(window(self.vcd, self.cfg)["cycles"], 2)
        self.cfg.vcd_scope = "tb.no_dut"
        with self.assertRaisesRegex(ValueError, "preserved hierarchical"):
            window(self.vcd, self.cfg)

    def test_limit_and_partial(self):
        self.cfg.max_cycles = 2
        info = window(self.vcd, self.cfg)
        self.assertEqual((info["cycles"], info["end_ticks"]), (2, 20000))
        self.assertNotIn("#21000", (self.root / info["file"]).read_text())
        self.assertEqual(self.vcd.read_text(), VCD)
        self.cfg.max_cycles = 10
        self.vcd.write_text(VCD + "#40050\n")
        with self.assertRaisesRegex(ValueError, "incomplete last"):
            window(self.vcd, self.cfg)
        self.cfg.allow_partial = True
        info = window(self.vcd, self.cfg)
        self.assertEqual(info["cycles"], 4)
        self.assertIn("50 ticks", info["warnings"][0])

    def test_vcd_clock_must_match_sdc(self):
        self.cfg.period_ns = 12
        with self.assertRaisesRegex(ValueError, "spacing"):
            window(self.vcd, self.cfg)
        self.cfg.period_ns = 2.0005
        with self.assertRaisesRegex(ValueError, "VCD ticks"):
            window(self.vcd, self.cfg)

    def test_missing_and_malformed(self):
        for sample in ("", "#0\n#1\n", VCD.replace("0!", "1!"), VCD.replace("#40000", "#34000"),
                       VCD.replace("$timescale", "$bad"), VCD.replace("#0\n", "#1000\n")):
            self.vcd.write_text(sample)
            with self.subTest(sample=sample[:20]), self.assertRaises(ValueError):
                window(self.vcd, self.cfg)

    def test_cycle_order_and_holes(self):
        for i in reversed(range(12)):
            (self.root / f"{i}.saif").touch()
        paths = cycle_files(self.root, 12)
        self.assertEqual(paths[10].name, "10.saif")
        paths[3].unlink()
        with self.assertRaisesRegex(ValueError, "consecutive"):
            cycle_files(self.root, 12)

    def test_empty_baseline(self):
        src = self.root / "a.saif"
        src.write_text("(DURATION 25)\n(a (T0 4) (T1 10) (TX 6) (TZ 5) (TC 3) (IG 2))\n")
        dest = self.root / "zero.saif"
        zero_activity(src, dest)
        self.assertIn("(T0 25) (T1 0) (TX 0) (TZ 0) (TC 0) (IG 0)", dest.read_text())
        src.write_text("")
        with self.assertRaisesRegex(ValueError, "empty SAIF"):
            zero_activity(src, dest)
