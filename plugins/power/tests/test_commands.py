"""Trace validation and command tests using Verilator-style VCDs."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sipath_power.activity import cycle_files, trace_command, verilator, window
from sipath_power.annotation import read_activity
from sipath_power.profile import sweep, zero_activity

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


class ReplayActivity(unittest.TestCase):
    def test_reuse_selected_sdf_and_reject_wrong_scope_corner_or_changed_trace(self):
        import json
        from sipath.fingerprint import file_hash
        from sipath_power.activity import digest, gls_activity
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            tb, gate, trace, report = [str(root / f) for f in ("tb.v", "gates.v", "trace.vcd", "gls.json")]
            for path in (tb, gate):
                Path(path).write_text(path)
            Path(trace).write_text(VCD)
            cfg = SimpleNamespace(top="block", sim_top="tb", vcd_scope="tb.dut", testbench=tb, sources=(),
                                  corner="slow", clock="clk", scopes=(), period_ns=10, cycle_origin="time_zero",
                                  max_cycles=100, allow_partial=False)
            row = {"activity": "sdf_iopath", "sdf": {"corner": "slow"}, "seed": 7, "pass": True,
                   "scope": "tb.dut", "top": "block", "testbench": tb, "netlist": gate,
                   "inputs": {p: digest(p) for p in (gate, tb)}, "waveform": {"sha256": digest(trace), "file": trace}}
            Path(report).write_text(json.dumps(row))
            parent = SimpleNamespace(operation="gls", id="gls.0", outputs={"gls": report, "gls_vcd": trace},
                                     artifacts={p: file_hash(p) for p in (report, trace)})
            ctx = SimpleNamespace(parent=parent)
            dest = root / "activity.vcd"
            self.assertEqual(gls_activity(ctx, cfg, dest)[2]["mode"], "sdf_iopath")
            self.assertEqual(digest(dest), digest(trace))
            self.assertEqual(window(dest, cfg)["cycles"], 4)
            cfg.cycle_origin = "rising_edge"
            with self.assertRaisesRegex(ValueError, "incomplete last clock period"):
                window(dest, cfg)
            cfg.corner = "fast"
            with self.assertRaisesRegex(ValueError, "corner"):
                gls_activity(ctx, cfg, dest)
            cfg.corner, cfg.vcd_scope = "slow", "tb.other"
            with self.assertRaisesRegex(ValueError, "scope"):
                gls_activity(ctx, cfg, dest)
            cfg.vcd_scope = "tb.dut"
            Path(trace).write_text("changed")
            with self.assertRaisesRegex(ValueError, "evidence"):
                gls_activity(ctx, cfg, dest)


class TraceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vcd = self.root / "activity.vcd"
        self.vcd.write_text(VCD)
        self.cfg = SimpleNamespace(top="dut", sim_top="tb", period_ns=10, testbench="a b.sv",
                                   sources=["pkg.sv"], clock="clk", vcd_scope="tb.dut", cycle_origin="time_zero",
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

    def test_clock_phase_rebases_identical_stimulus_including_vector_state(self):
        self.cfg.cycle_origin = "rising_edge"
        self.cfg.max_cycles = 2
        self.cfg.scopes = []
        traces = []
        for offset in (0, 2000, 5000):
            header = VCD.split("#0")[0].replace("$var wire 1 ? slow", "$var wire 2 & bus $end\n$var wire 1 ? slow")
            prefix = "#0\n0!\n0?\n0%\nb00 &\n" if offset else ""
            body = f"#{offset}\n1!\n0?\n0%\nb10 &\n"
            body += f"#{offset+5000}\n0!\n#{offset+7000}\n1%\n#{offset+10000}\n1!\n"
            body += f"#{offset+15000}\n0!\n#{offset+20000}\n1!\n"
            self.vcd.write_text(header + prefix + body)
            info = window(self.vcd, self.cfg)
            self.assertEqual(info["start_ns"], offset/1000)
            self.assertEqual(info["duration_ticks"], 20000)
            traces.append((self.root / info["file"]).read_text())
        self.assertEqual(traces, [traces[0]] * 3)

    def test_falling_edge_skips_initial_high_phase(self):
        self.cfg.cycle_origin = "falling_edge"
        self.cfg.max_cycles = 3
        self.vcd.write_text(VCD.replace("0!", "tmp!").replace("1!", "0!").replace("tmp!", "1!"))
        info = window(self.vcd, self.cfg)
        self.assertEqual((info["start_ns"], info["end_ticks"]), (5, 35000))
        self.assertIn("#0\n0!\n", (self.root / info["file"]).read_text())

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

    def test_sweep_constants_are_independent_of_signal_order(self):
        self.cfg.keep_cycle_saif = False
        ctx = SimpleNamespace(dir=self.root)
        info = {"cycles": 1, "ticks_per_cycle": 10000}
        mapping = {("tie", "HI"): ("1", False), ("tie", "LO"): ("0", False),
                   ("load", "A"): ("1", True), ("load", "B"): (("", "a"), False)}
        # trace2power clears excluded rows in glitch-only SAIF. Such rows
        # carry no duration, even when they precede the first active signal.
        active = "(a (T0 4000) (T1 6000) (TX 0) (TZ 0) (TC 3) (IG 0))"
        cleared = "(clk (T0 0) (T1 0) (TX 0) (TZ 0) (TC 0) (IG 0))"
        for mode in ("peak", "glitch"):
            for rows in ((active, cleared), (cleared, active)):
                with self.subTest(mode=mode, first=rows[0]):
                    path = self.root / f"{mode}.saif"
                    path.write_text("(SAIFILE\n(DURATION 10000)\n(INSTANCE dut\n(NET\n"
                                    + "\n".join(rows) + "\n)\n)\n)\n")
                    with patch("sipath_power.profile.convert", return_value=[path]):
                        pins, = sweep(ctx, self.cfg, mode, self.vcd, info, mapping,
                                      lambda p, *_: read_activity(p)[2])
                    ticks = "10000" if mode == "peak" else "0"
                    self.assertEqual(pins["tie", "HI"], ("0", ticks, "0", "0", "0", "0"))
                    self.assertEqual(pins["tie", "LO"], (ticks, "0", "0", "0", "0", "0"))
                    self.assertEqual(pins["load", "A"], pins["tie", "LO"])
                    self.assertEqual(pins["load", "B"], ("4000", "6000", "0", "0", "3", "0"))

    def test_failed_sweep_cleans_single_and_multi_cycle_output(self):
        self.cfg.keep_cycle_saif = False
        ctx = SimpleNamespace(dir=self.root)
        for n in [1, 3]:
            directory = self.root / "peak"
            directory.mkdir(exist_ok=True)
            paths = [self.root / "peak.saif"] if n == 1 else [directory / f"{i}.saif" for i in range(n)]
            for path in paths:
                path.write_text("missing activity")
            with (patch("sipath_power.profile.convert", return_value=paths),
                  self.assertRaisesRegex(ValueError, "incomplete")):
                sweep(ctx, self.cfg, "peak", self.vcd, {"cycles": n}, {}, None)
            self.assertFalse(any(p.exists() for p in paths))
            self.assertEqual(self.vcd.read_text(), VCD)
