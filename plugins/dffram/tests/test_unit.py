"""Exercise the installed plugin without an EDA toolchain or PDK."""

import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sipath import designfile
from sipath.pdk import load as load_pdk
from sipath.toolchain import lock, pdk_status
from sipath_dffram import dffram_density, example
from sipath_dffram.import_run import build_child, child_design, embedded_routing_limit, main


class DfframPluginTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name).resolve() / "runs" / "child"
        self.final = self.run_dir / "final"
        self.final.mkdir(parents=True)
        self.state = self.run_dir / "14-openroad-detailedrouting" / "state_out.json"
        self.state.parent.mkdir()
        self.state.write_text("{}")
        config = {
            "DESIGN_NAME": "RAM32",
            "BUILDING_BLOCKS": "ram",
            "PDK": "sky130A",
            "STD_CELL_LIBRARY": "sky130_fd_sc_hd",
            "RT_MAX_LAYER": "met4",
            "VDD_PIN": "VPWR",
            "GND_PIN": "VGND",
        }
        (self.run_dir / "resolved.json").write_text(json.dumps(config))
        metrics = {"design__die__bbox": "0 0 250 100", "route__drc_errors": 0}
        (self.final / "metrics.json").write_text(json.dumps(metrics))
        for name in ("odb/RAM32.odb", "nl/RAM32.nl.v", "sdc/RAM32.sdc"):
            path = self.final / name
            path.parent.mkdir()
            path.write_text("view fixture\n")

    def test_installed_entry_points_load_a_routed_child(self):
        registry = subprocess.check_output([sys.executable, "-m", "sipath", "plugins"])
        self.assertIn("dffram_density", json.loads(registry)["steps"])
        child = self.run_dir / "child.yaml"
        child.write_bytes(
            subprocess.check_output(["sipath-dffram", "import", self.run_dir])
        )
        design, flow = designfile.load(str(child))
        self.assertEqual(design.top, "RAM32")
        self.assertEqual(Path(design.layout), self.final / "odb/RAM32.odb")
        self.assertEqual(design.supply_names, {"VDD": "VPWR", "VSS": "VGND"})
        self.assertEqual(
            [step["step"] for step in flow], ["dffram_density", "extract", "signoff"]
        )
        self.assertEqual(designfile.flow_problems(design, flow), [])

    def test_placement_only_snapshot_is_rejected(self):
        self.state.unlink()
        with self.assertRaisesRegex(ValueError, "no detailed-routing result"):
            child_design(self.run_dir)

    def test_native_ihp_snapshot_keeps_layers_supplies_and_clock_gates(self):
        self.state.unlink()
        cfg = self.run_dir / "resolved.json"
        run = json.loads(cfg.read_text())
        run.update(PDK="ihp-sg13g2", STD_CELL_LIBRARY="sg13g2_stdcell", RT_MAX_LAYER="Metal5")
        cfg.write_text(json.dumps(run))
        metrics = self.final / "metrics.json"
        metrics.write_text(json.dumps({**json.loads(metrics.read_text()), "route__wirelength": 1200}))
        child = child_design(self.run_dir)
        self.assertEqual(child["pdk"], "ihp-sg13g2-dffram")
        self.assertEqual(child["max_route_layer"], "Metal5")
        self.assertTrue(child["is_core"])
        self.assertEqual(child["allow_excluded"], ["sg13g2_lgcp_1"])
        self.assertEqual(child["supply_names"], {"VDD": "VPWR", "VSS": "VGND"})
        cfg.write_text(json.dumps({**run, "STD_CELL_LIBRARY": "sky130_fd_sc_hd"}))
        with self.assertRaisesRegex(ValueError, "SG13G2"):
            child_design(self.run_dir)

    def test_embedded_layer_checks_routed_geometry(self):
        routed = self.run_dir / "RAM32.def"
        prefix = (
            "TRACKS Y 1700 DO 17 STEP 3400 LAYER met5 ;\n"
            "VIAS 1 ;\n- via4_5_1600 + VIARULE M3M4_PR + LAYERS met3 via3 met4 ;\nEND VIAS\n"
            "NONDEFAULTRULES 1 ;\n- CTS_NDR_0 + LAYER met5 WIDTH 1600 SPACING 3600 ;\n"
            "END NONDEFAULTRULES\nNETS 1 ;\n"
        )
        routed.write_text(prefix + "- n + ROUTED met4 ( 0 0 ) ( 0 1000 ) ;\nEND NETS\nEND DESIGN\n")
        self.assertEqual(embedded_routing_limit("met5", routed), "met4")
        for geometry in ("met5", "M4M5_PR", "via4"):
            routed.write_text(prefix + f"- n + ROUTED met4 ( 0 0 ) {geometry} ;\nEND NETS\nEND DESIGN\n")
            with self.assertRaisesRegex(ValueError, "reserves met5"):
                embedded_routing_limit("met5", routed)

    def test_declared_met4_does_not_override_available_routing_evidence(self):
        routed = self.final / "def/RAM32.def"
        routed.parent.mkdir()
        routed.write_text("NETS 1 ;\n- n + ROUTED met5 ( 0 0 ) ( 0 1000 ) ;\nEND NETS\nEND DESIGN\n")
        with self.assertRaisesRegex(ValueError, "reserves met5"):
            child_design(self.run_dir)
        routed.write_text("TRACKS X 0 DO 3 STEP 10 LAYER met5 ;\nNETS 0 ;\nEND NETS\nEND DESIGN\n")
        self.assertEqual(child_design(self.run_dir)["max_route_layer"], "met4")

    def test_loaded_sky130_database_must_also_reserve_met5(self):
        ctx = SimpleNamespace(
            design=SimpleNamespace(top="RAM32", is_core=False), dir=self.run_dir,
            session=Mock(), pdk=SimpleNamespace(name="sky130A"), metrics={},
        )
        ctx.session.value.return_value = "1024 32 32 0 250 100"

        def snapshot(command):
            self.assertTrue(command.startswith("write_def "))
            path = Path(command.split(" ", 1)[1].strip('{}"'))
            path.write_text(geometry + "\nNETS 0 ;\nEND NETS\nEND DESIGN\n")

        ctx.session.run.side_effect = snapshot
        for geometry in ("+ LAYER met5", "+ ROUTED met5", "+ ROUTED met4 ( 0 0 ) M4M5_PR"):
            with self.assertRaisesRegex(ValueError, "reserves met5"):
                dffram_density(ctx)
        ctx.session.value.assert_not_called()
        geometry = "TRACKS X 0 DO 3 STEP 10 LAYER met5 ;"
        dffram_density(ctx)
        self.assertEqual(ctx.metrics["dffram_storage_bits"], 1024)

    def test_separate_routed_views_use_the_actual_macro_and_constraints(self):
        self.state.unlink()
        routed = self.run_dir / "common-router"
        routed.mkdir()
        (routed / "route.drc").touch()
        (routed / "ram.lef").write_text("MACRO RAM32\n  SIZE 250 BY 100 ;\nEND RAM32\n")
        (routed / "ram.def").write_text("NETS 1 ;\nEND NETS\nEND DESIGN\n")
        for name in ("ram.v", "ram.odb", "ram.sdc"):
            (routed / name).write_text("view fixture\n")
        child = child_design(self.run_dir, routed)
        self.assertEqual(Path(child["layout"]), routed / "ram.odb")
        self.assertEqual(Path(child["sdc"]), routed / "ram.sdc")
        (routed / "ram.lef").write_text("MACRO RAM32\n  SIZE 100 BY 250 ;\nEND RAM32\n")
        with self.assertRaisesRegex(ValueError, "dimensions differ"):
            child_design(self.run_dir, routed)
        (routed / "route.drc").write_text("spacing violation\n")
        with self.assertRaisesRegex(ValueError, "zero-violation"):
            child_design(self.run_dir, routed)

    def test_missing_routed_view_is_rejected(self):
        (self.final / "nl/RAM32.nl.v").unlink()
        with self.assertRaisesRegex(ValueError, "missing or empty DFFRAM view"):
            child_design(self.run_dir)

    def test_child_paths_resolve_symlinked_views_for_container_mounts(self):
        layout = self.final / "odb/RAM32.odb"
        target = self.run_dir.parent / "separate.odb"
        layout.rename(target)
        layout.symlink_to(target)
        self.assertEqual(Path(child_design(self.run_dir)["layout"]), target)

    def test_build_uses_an_isolated_job_for_the_requested_shape(self):
        compiler = self.run_dir / "sources"
        for name in ("models", "platforms", "librelane_plugin_dffram"):
            (compiler / name).mkdir(parents=True)
        (compiler / "dffram.py").touch()
        pdk_root = self.run_dir / "pdks"
        (pdk_root / "sky130A").mkdir(parents=True)
        workdir = self.run_dir / "new-job"
        args = SimpleNamespace(
            size="256x32",
            dffram_root=compiler,
            pdk_root=pdk_root,
            pdk="sky130A",
            workdir=workdir,
            compiler_python=sys.executable,
            storage="dff",
            variant="1RW",
            banked_dual_read=False,
            local_dual_read=False,
            pack_control_columns=False,
            compact_read_drivers=True,
            balance_mux_rows=False,
            word_rows="byte",
            pin_placement=None,
            antenna_feedback=None,
            receiver_diode_map=None,
            propose_jumpers=False,
        )
        with patch("sipath_dffram.import_run.subprocess.run") as invoke:
            run_dir = build_child(args)
            self.assertEqual(invoke.call_args.kwargs["cwd"], workdir)
            self.assertIn("--dff", invoke.call_args.args[0])
            self.assertIn("--compact-read-drivers", invoke.call_args.args[0])
            self.assertEqual(invoke.call_args.args[0][-3:-1], ["--word-rows", "byte"])
            self.assertEqual(invoke.call_args.args[0][-1], "256x32")
            for flag in (
                "--pin-placement", "--antenna-feedback", "--receiver-diode-map",
                "--propose-jumpers", "--local-dual-read"
            ):
                self.assertNotIn(flag, invoke.call_args.args[0])
            self.assertEqual(
                run_dir, workdir / "build/sky130A-sky130_fd_sc_hd-dff/RAM256/runs/child"
            )
            self.assertTrue((workdir / "models").samefile(compiler / "models"))
            with self.assertRaises(FileExistsError):
                build_child(args)
            invoke.assert_called_once()

        args.workdir = self.run_dir / "dual-job"
        args.variant = "1RW1R"
        args.banked_dual_read = True
        args.word_rows = None
        with patch("sipath_dffram.import_run.subprocess.run") as invoke:
            run_dir = build_child(args)
            cmd = invoke.call_args.args[0]
            self.assertEqual(cmd[cmd.index("-v") + 1], "1RW1R")
            self.assertIn("--banked-dual-read", cmd)
            self.assertIn("RT_MAX_LAYER=met4", cmd)
            self.assertEqual(run_dir.parents[1].name, "RAM256_1RW1R")

        receiver_map = self.run_dir / "prior receivers.csv"
        receiver_map.write_text("net,pin\n")
        args.workdir = self.run_dir / "feedback-job"
        args.variant = "1RW"
        args.banked_dual_read = False
        args.word_rows = "byte"
        args.pin_placement = "wirelength"
        args.antenna_feedback = Decimal("2.25")
        args.receiver_diode_map = Path(os.path.relpath(receiver_map))
        args.propose_jumpers = True
        with patch("sipath_dffram.import_run.subprocess.run") as invoke:
            build_child(args)
            cmd = invoke.call_args.args[0]
            self.assertEqual(cmd[cmd.index("--pin-placement") + 1], "wirelength")
            self.assertEqual(cmd[cmd.index("--antenna-feedback") + 1], "2.25")
            self.assertEqual(cmd[cmd.index("--receiver-diode-map") + 1], str(receiver_map))
            self.assertIn("--propose-jumpers", cmd)
            self.assertIn("RT_MAX_LAYER=met4", cmd)

        args.pdk = "ihp-sg13g2"
        args.workdir = self.run_dir / "ihp-job"
        args.variant = "1RW1R"
        args.word_rows = args.antenna_feedback = args.receiver_diode_map = None
        args.compact_read_drivers = args.propose_jumpers = False
        pdk_dir = pdk_root / args.pdk
        excludes = pdk_dir / "libs.tech/librelane/sg13g2_stdcell/pnr_exclude.cells"
        excludes.parent.mkdir(parents=True)
        excludes.write_text("sg13g2_lgcp_1\n")
        (excludes.parent / "tracks.info").write_text("Metal2 X 0.0 0.48\nMetal2 Y 0.0 0.42\n")
        versions = lock()["pdks"][args.pdk]
        (pdk_dir / "SOURCES").write_text(f"IHP-Open-PDK {versions['version']}\n")
        with self.assertRaisesRegex(RuntimeError, "requires ihp-sg13g2"):
            build_child(args)
        self.assertFalse(args.workdir.exists())
        (pdk_dir / "SOURCES").write_text(f"IHP-Open-PDK {versions['profiles']['dffram']}\n")
        profile = load_pdk("ihp-sg13g2-dffram", pdk_root=str(pdk_root))
        self.assertTrue(pdk_status(profile)["match"])
        self.assertFalse(pdk_status(load_pdk("ihp-sg13g2", pdk_root=str(pdk_root)))["match"])
        self.assertEqual({c.name for c in profile.analysis_corners()}, {"ss_nom", "tt_nom", "ff_nom"})
        self.assertTrue(all(c.rcx_rules.endswith("/librelane/IHP_rcx_patterns.rules")
                            for c in profile.analysis_corners()))
        with patch("sipath_dffram.import_run.subprocess.run") as invoke:
            produced = build_child(args)
            cmd = invoke.call_args.args[0]
            self.assertEqual(cmd[cmd.index("-s") + 1], "sg13g2_stdcell")
            self.assertIn("DRT_ANTENNA_REPAIR_ITERS=1", cmd)
            self.assertNotIn("RT_MAX_LAYER=met4", cmd)
            self.assertEqual(produced, args.workdir / "build/ihp-sg13g2-sg13g2_stdcell-dff/RAM256_1RW1R/runs/child")

    def test_local_dual_read_compiler_command(self):
        for name in ("models", "platforms", "librelane_plugin_dffram", "sky130A"):
            (self.run_dir / name).mkdir()
        (self.run_dir / "dffram.py").touch()
        for words in (128, 256):
            size = f"{words}x32"
            args = ["sipath-dffram", "build", size, str(self.run_dir / size),
                    "--variant", "1RW1R", "--local-dual-read",
                    "--dffram-root", str(self.run_dir), "--pdk-root", str(self.run_dir)]
            with self.subTest(size=size), patch.object(sys, "argv", args), \
                    patch("sipath_dffram.import_run.subprocess.run") as invoke, \
                    patch("sipath_dffram.import_run.child_design", return_value={}) as child, \
                    patch("sys.stdout"):
                main()
                cmd = invoke.call_args.args[0]
                self.assertEqual(cmd[-1], size)
                self.assertEqual(cmd[cmd.index("-v") + 1], "1RW1R")
                self.assertEqual(cmd.count("--local-dual-read"), 1)
                self.assertNotIn("--banked-dual-read", cmd)
                self.assertIn("--latch", cmd)
                self.assertIn("GRT_ADJUSTMENT=0", cmd)
                self.assertIn("RT_MAX_LAYER=met4", cmd)
                self.assertEqual(child.call_args.args[0].parents[1].name, f"RAM{words}_1RW1R")

    def test_invalid_local_dual_read_does_not_launch_a_build(self):
        work = self.run_dir / "invalid-job"
        for size, flags in (
            ("128x32", []), ("64x32", ["--variant", "1RW1R"]), ("128x64", ["--variant", "1RW1R"]),
            *(("256x32", ["--variant", "1RW1R", *extra]) for extra in (
                ["--storage", "dff"], ["--pdk", "ihp-sg13g2"], ["--banked-dual-read"],
                ["--word-rows", "byte"], ["--compact-read-drivers"], ["--pack-control-columns"],
                ["--balance-mux-rows"],
            )),
        ):
            args = ["sipath-dffram", "build", size, str(work), "--local-dual-read", *flags,
                    "--dffram-root", str(self.run_dir), "--pdk-root", str(self.run_dir)]
            with self.subTest(size=size, flags=flags):
                result = subprocess.run(args, capture_output=True, text=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn("--local-dual-read", result.stderr)
                self.assertFalse(work.exists())

    def test_example_binds_pinned_child_with_no_waivers(self):
        archive = self.run_dir / "test.tar.xz"
        view = self.run_dir / "macro.yaml"
        for size, msb in (("128x32", 6), ("256x32", 7)):
            master = f"RAM{size.split('x')[0]}_1RW1R"
            work = self.run_dir / size
            for passed in (False, True):
                status = {"pass": passed, "failures": [] if passed else ["hold"]}
                view.write_text(json.dumps({"macros": [{"lef": "ram.lef", "signoff": status}]}))
                with tarfile.open(archive, "w:xz") as bundle:
                    bundle.add(view, arcname=f"{master}/macro.yaml")
                digest = hashlib.sha256(archive.read_bytes()).hexdigest()
                with self.subTest(size=size, passed=passed), patch.dict(example.SHA256, {size: digest}):
                    if not passed:
                        with self.assertRaisesRegex(ValueError, "passing child signoff"):
                            example.prepare_parent(size, work, archive)
                        self.assertFalse(work.exists())
                        continue
                    path = example.prepare_parent(size, work, archive)
                    design, flow = designfile.load(str(path))
                    macro, = design.macros
                    self.assertEqual(macro.lef, str(work / master / "ram.lef"))
                    self.assertEqual(macro.verilog_pwr, str(work / master / "pnl" / f"{master}.pnl.v"))
                    self.assertFalse(macro.abstract)
                    self.assertEqual(macro.lvs, "flatten")
                    self.assertNotIn("allow_failed_signoff", path.read_text())
                    self.assertIn(f"[{msb}:0] a0, a1", (work / "parent.v").read_text())
                    self.assertIn(f"{master} u_ram", (work / "parent.v").read_text())
                    self.assertIn("-period 16.5", (work / "parent.sdc").read_text())
                    self.assertEqual(flow[-1]["step"], "signoff")
                    config, = flow[-1]["variants"]
                    self.assertEqual(config["require"], config["checks"])
                    self.assertTrue({"lvs", "lvs_netgen", "drv", "unconstrained"} <= set(config["require"]))
                    with self.assertRaises(FileExistsError):
                        example.prepare_parent(size, work, archive)

    def test_example_rejects_wrong_archive_before_extracting(self):
        work = self.run_dir / "example"
        cmd = ["sipath-dffram", "example", "128x32", str(work), "--archive", str(self.state)]
        result = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("SHA-256 mismatch", result.stderr)
        self.assertFalse(work.exists())

    def test_invalid_feedback_options_fail_before_creating_a_job(self):
        work = self.run_dir / "invalid-job"
        command = [
            "sipath-dffram", "build", "32x32", str(work),
            "--dffram-root", str(self.run_dir), "--pdk-root", str(self.run_dir),
        ]
        for options, message in (
            (["--antenna-feedback", "nan"], "finite antenna multiple"),
            (["--antenna-feedback", "0.9"], "finite antenna multiple"),
            (["--antenna-feedback", "bad"], "finite antenna multiple"),
            (["--propose-jumpers"], "requires --antenna-feedback"),
            (["--receiver-diode-map", str(self.run_dir / "absent.csv")], "missing receiver diode map"),
        ):
            with self.subTest(options=options):
                result = subprocess.run(command + options, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(work.exists())

    def test_density_checks_physical_capacity(self):
        ctx = SimpleNamespace(
            design=SimpleNamespace(top="RAM32"), pdk=SimpleNamespace(name="ihp-sg13g2"), session=Mock(), metrics={}
        )
        ctx.session.value.return_value = "1024 32 32 0 250 100"
        dffram_density(ctx)
        self.assertEqual(ctx.metrics["dffram_bits_per_mm2"], 40_960)
        ctx.session.value.return_value = "1023 32 32 0 250 100"
        with self.assertRaisesRegex(ValueError, "1023 storage cells"):
            dffram_density(ctx)
        ctx.design.top = "RAM32_1RW1R"
        ctx.session.value.return_value = "1024 32 32 32 250 100"
        dffram_density(ctx)
        self.assertEqual(ctx.metrics["dffram_storage_bits"], 1024)
        ctx.session.value.return_value = "1024 32 32 31 250 100"
        with self.assertRaisesRegex(ValueError, "read-bus widths"):
            dffram_density(ctx)
