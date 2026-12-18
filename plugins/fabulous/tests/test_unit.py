import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import yaml
from sipath_fabulous.build import generate, inside, physical_tile_rtl, read_spec
from sipath_fabulous.check import tile_grid


HERE = Path(__file__).resolve().parent
EXAMPLE = HERE.parent / "examples" / "tiny.yaml"


class FabricPlugin(unittest.TestCase):
    def test_manifest_rejects_bad_geometry_and_project_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            spec = yaml.safe_load(EXAMPLE.read_text())
            for field, value in (("channel_um", 1), ("halo_um", -1), ("pdk", "unknown"),
                                 ("tile_size_um", [0, 2]), ("models", "not-a-list")):
                config = root / "manifest.yaml"
                config.write_text(yaml.safe_dump(dict(spec, **{field: value})))
                with self.subTest(field), self.assertRaises(ValueError):
                    read_spec(config)
            (root / "project").mkdir()
            with self.assertRaisesRegex(ValueError, "outside"):
                inside(root / "project", "../manifest.yaml")

    def test_one_track_pin_is_scalar_and_wider_buses_keep_their_bits(self):
        rtl = "  input [0:0] A,\n  output [1:0] AA,\nassign AA[0] = A[0];\n"
        self.assertEqual(physical_tile_rtl(rtl), "  input A,\n  output [1:0] AA,\nassign AA[0] = A;\n")

    def test_installed_grid_check_allows_standalone_signoff_but_requires_a_real_fabric_grid(self):
        from sipath import params, signoff, verdict
        from unittest.mock import patch
        policy = params.DECLARED["signoff"]
        self.assertIn("fabulous_grid", policy["checks"].default)
        self.assertIn("fabulous_grid", policy["require"].default)
        design = SimpleNamespace(top="gcd8", extensions={}, mode="macro", harness=None, is_core=False)
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(signoff.tcl, "global_connect", return_value=""), \
                patch.object(signoff, "fix_zero_ext_corners", return_value=[]), \
                patch.object(signoff, "fix_short_end_jogs", return_value=[]), \
                patch.object(signoff, "_route_widths", return_value={}):
            ctx = SimpleNamespace(design=design, session=Mock(), pdk=None, threads=1, metrics={}, outputs={},
                                  path=lambda name: str(Path(tmp) / name),
                                  params={"checks": ["fabulous_grid"], "require": policy["require"].default})
            self.assertTrue(signoff.run(ctx)["pass"])
            saved = verdict.signoff_evidence(ctx.outputs, ctx.metrics)
            self.assertEqual(saved["fabulous_grid"], {"pass": True, "applicable": False,
                                                        "skipped": "standalone design"})
            design.extensions["fabulous"] = {}
            with self.assertRaisesRegex(signoff.SignoffError, "no expected FABulous tile grid"):
                signoff.run(ctx)

    def test_signoff_detects_wrong_origin_orientation_master_and_extra_blocks(self):
        design = SimpleNamespace(extensions={"fabulous": {"grid": {"row0": {"master": "Logic", "x": 3, "y": 4}}}})
        ctx = SimpleNamespace(design=design, session=Mock())
        good = "row0 Logic 3000 4000 R0"
        for rows, passes in ((good, True), ("", False), (good + "\nunexpected Logic 0 0 R0", False),
                             (good + "\n" + good, False), ("row0 Logic 3001 4000 R0", False),
                             ("row0 Driver 3000 4000 R0", False), ("row0 Logic 3000 4000 R180", False)):
            ctx.session.value.side_effect = [rows, 1000]
            with self.subTest(rows):
                self.assertEqual(tile_grid(ctx, {})["pass"], passes)

    @unittest.skipUnless(importlib.util.find_spec("fabulous") and shutil.which("yosys") and
                         shutil.which("iverilog"), "requires FABulous, Yosys and Icarus")
    def test_generated_fabric_serial_configuration_and_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            sources, grid, parent = generate(read_spec(EXAMPLE), root)
            self.assertEqual(grid, [["Driver", "Logic"], ["Driver", "Logic"]])
            # Each tile build includes the project's configuration cell. Compile that shared source once.
            files = {Path(p).read_bytes(): p for paths in sources.values() for p in paths}
            subprocess.run(["iverilog", "-g2012", "-s", "fabric_tb", "-o", "sim", str(HERE / "fabric_tb.v"),
                            str(parent), *files.values()], cwd=root, check=True)
            result = subprocess.run(["vvp", "sim"], cwd=root, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("64 configurations x 4 input combinations matched", result.stdout)
