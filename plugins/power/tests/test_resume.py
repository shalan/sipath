"""Exercise the actual scheduler and its evidence hashes without an EDA installation."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sipath_power import power_activity, power_profile
from sipath_power.activity import simulation_inputs
from sipath_power.config import resolve
from test_commands import VCD

from sipath import demo, fingerprint, pdk
from sipath.design import Design
from sipath.scheduler import Flow
from sipath.tools.openroad.session import FakeSession, Result


class Session(FakeSession):
    annotation = "saif 4\nunannotated 0\n"

    def run(self, script, check=True, timeout=None):
        if script.startswith("write_verilog "):
            Path(script.split(" ", 1)[1].strip("{}")).write_text(
                "module dut (a, b, c, d); input a; output b, c, d; "
                "assign b = a; assign c = a; assign d = a; endmodule\n")
        if "read_saif " in script:
            return Result(0, "", "Annotated 4 pin activities.\nTotal 0.1 0.2 0.3 0.6\n")
        if script.startswith("report_activity_annotation"):
            return Result(0, "", self.annotation)
        return super().run(script, check, timeout)


def extract(ctx):
    path = Path(ctx.path("dut.spef"))
    path.write_text("mock SPEF")
    ctx.outputs["spef_corners"] = {c.name: str(path) for c in ctx.pdk.analysis_corners()}
    ctx.metrics["wns"] = 1


extract.requires = {"netlist"}
extract.provides = {"parasitics"}


class ResumeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "run"
        self.pdk = pdk.load("sky130hd", platforms=tmp.name)
        lib = Path(self.pdk.typical().liberty)
        lib.parent.mkdir(parents=True, exist_ok=True)
        lib.write_text("model")
        self.tb = self.root / "tb.sv"
        self.tb.write_text("stimulus")
        self.lock = self.root / "power-image.id"
        self.lock.write_text("sha256:" + "a" * 64)
        self.aux = self.root / "helper.sv"
        self.aux.write_text("source")
        sdc = self.root / "tb.sdc"
        sdc.write_text("create_clock -period 10 [get_ports clk]\ncreate_clock -period 20 [get_ports slow]\n")
        gate = self.root / "dut.v"
        gate.write_text("module dut; endmodule")
        self.options = {"testbench": "tb.sv", "sources": ["helper.sv"], "sim_top": "tb",
                        "vcd_scope": "tb.dut", "clock": "clk", "cycle_origin": "time_zero"}
        self.d = Design("dut", "dut", str(gate), str(sdc), "macro", die=(0, 0, 76, 76),
                        extensions={"power": self.options}, clock_ports=["clk", "slow"])
        self.builds = 0

    def tool(self, ctx, argv, log, **kw):
        if argv[0] == "sh":
            for name in ("verilator", "yosys", "trace2power", "openroad"):
                Path(ctx.path(name + ".version")).write_text(f"{name} {kw['image']}")
            if "/tmp/sim" in argv[2]:
                self.builds += 1
                Path(ctx.path("activity.vcd")).write_text(VCD)
            return
        path = Path(argv[argv.index("--output") + 1])

        def emit(file, ticks):
            file.write_text(f"(SAIFILE\n(DURATION {ticks})\n(INSTANCE dut\n(NET\n"
                            "(a (T0 1) (T1 1) (TX 0) (TZ 0) (TC 1) (IG 0))\n)\n)\n)\n")
        if "--per-clock-cycle" in argv:
            for i in range(4):
                emit(path / f"{i}.saif", 10000)
        else:
            emit(path, 40000)

    def execute(self, mode=None):
        def factory(w):
            return Session(w, responses={"::flow_metrics": demo.fake_metrics({}),
                                         "::flow_timing_prep": "rcx", "ord::openroad_version": "test"})

        with patch("sipath_power.activity.run_tool", self.tool):
            flow = Flow(self.d, self.pdk, str(self.work), factory, runner=SimpleNamespace(kind="docker", tool_command=None),
                        validate_inputs=False, resume=(self.work / "graph.json").exists())
            try:
                a = flow.step("extract", extract, score="setup_wns").selected
                b = flow.step("power_activity", power_activity, parent=a).selected
                c = flow.step("power_profile", power_profile, parent=b,
                              variants=[{"mode": mode}] if mode else None).selected
                self.last = (a, b, c)
                return a.id, b.id, c.id
            finally:
                flow.close()

    def test_same_inputs_and_mode_change(self):
        a, b, c = self.execute()
        self.assertEqual((a, b, c), self.execute())
        x, y, z = self.execute("peak")
        self.assertEqual((x, y), (a, b))
        self.assertNotEqual(z, c)
        self.assertEqual(self.last[-1].metrics["power_profile_cycles"], 4)
        self.assertEqual(self.builds, 1)
        self.assertEqual(list((Path(self.last[-1].dir) / "peak").glob("*.saif")), [])

    def test_insufficient_coverage_skips_sweep_and_budget(self):
        self.options.update(modes=["glitch"], peak_budget_w=0.7)
        with (patch.object(Session, "annotation", "saif 4\nunannotated 1\nUnannotated pins:\n u/A\n"),
              patch("sipath_power.profile.sweep") as sweep):
            self.execute()
        sweep.assert_not_called()
        profile = self.last[-1]
        self.assertEqual(profile.metrics["power_activity_coverage"], 0.8)
        self.assertNotIn("power_peak_w", profile.metrics)
        verdict = profile.outputs["checks"]["power_profile"]
        self.assertEqual(verdict["status"], "inconclusive")
        self.assertIn("budget was not evaluated", verdict["detail"])
        self.assertTrue(Path(profile.outputs["power_result"]).is_file())

    def test_debug_retention_and_digests(self):
        self.options["keep_cycle_saif"] = True
        self.execute("glitch")
        profile = self.last[-1]
        for kind in ("peak", "glitch"):
            paths = profile.outputs["power_cycle_saif"][kind]
            self.assertEqual(len(paths), 4)
            for path in paths:
                self.assertTrue(Path(path).is_file())
                self.assertIn(path, profile.artifacts)

    def test_testbench_auxiliary_and_image_change(self):
        old = self.execute()
        for path, content in [(self.tb, "different"), (self.aux, "different"), (self.lock, "sha256:" + "b"*64)]:
            path.write_text(content)
            new = self.execute()
            self.assertEqual(new[0], old[0])
            self.assertNotEqual(new[1], old[1])
            self.assertNotEqual(new[2], old[2])
            old = new
        self.assertEqual(self.builds, 4)

    def test_layout_and_spef_change(self):
        ids = self.execute()
        for what in ("spef", "checkpoint"):
            a = self.last[0]
            path = a.checkpoint if what == "checkpoint" else a.outputs["spef_corners"]["tt"]
            Path(path).write_text("changed")
            new = self.execute()
            self.assertNotEqual(ids[2], new[2])
            manifest = json.loads(Path(self.last[1].outputs["power_activity"]).read_text())
            self.assertTrue(manifest["vcd_reused_from"])
            ids = new
        self.assertEqual(self.builds, 1)

    def test_corrupt_vcd_and_clock_change(self):
        self.execute()
        Path(self.last[1].outputs["power_vcd"]).write_text("corrupt")
        self.execute()
        self.assertEqual(self.builds, 2)
        self.options["clock"] = "slow"
        self.execute()
        self.assertEqual(self.builds, 3)

    def test_report_code_is_profile_only(self):
        a, b = map(fingerprint.step_code, (power_activity, power_profile))
        original = fingerprint.file_hash

        def changed(path):
            return "changed" if Path(path).name == "report.py" else original(path)
        with patch.object(fingerprint, "file_hash", changed):
            self.assertEqual(fingerprint.step_code(power_activity), a)
            self.assertNotEqual(fingerprint.step_code(power_profile), b)

    def test_vcd_identity_tracks_scope_and_netlist_but_ignores_mode(self):
        def inputs():
            return simulation_inputs(resolve(self.d, self.pdk), self.d.netlist)

        old = inputs()
        self.options["modes"] = ["glitch"]
        self.assertEqual(inputs(), old)
        self.options["vcd_scope"] = "other.dut"
        self.assertNotEqual(inputs(), old)
        self.options["vcd_scope"] = "tb.dut"
        Path(self.d.netlist).write_text("module replacement; endmodule")
        self.assertNotEqual(inputs(), old)
