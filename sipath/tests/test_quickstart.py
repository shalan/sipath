import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sipath import quickstart as qs


class Quickstart(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)/"placed block"
        self.stderr = io.StringIO()
        stderr = contextlib.redirect_stderr(self.stderr)
        stderr.__enter__()
        self.addCleanup(stderr.__exit__, None, None, None)

    def test_optional_tools_and_no_overwrite(self):
        with patch.object(qs, "tools", side_effect=qs.PackageNotFoundError("pyosys")), patch.object(qs, "technology") as pdk:
            self.assertEqual(qs.main([str(self.out)]), 2)
            pdk.assert_not_called()
            self.assertFalse(self.out.exists())
        self.out.mkdir()
        with patch.object(qs, "tools") as tools:
            self.assertEqual(qs.main([str(self.out)]), 2)
            tools.assert_not_called()

    def test_pdk_install_is_opt_in(self):
        with patch.dict(os.environ, PDK_ROOT=str(self.out)), patch.object(subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "--install-pdk"):
                qs.technology(False)
            run.assert_not_called()
            run.side_effect = subprocess.CalledProcessError(1, "ciel")
            with self.assertRaises(subprocess.CalledProcessError):
                qs.technology(True)
            self.assertIn(str(self.out), run.call_args.args[0])

    def test_enable_and_reuse_exact_release(self):
        root = self.out.parent / "new root"
        revision = qs.lock()["pdks"]["sky130"]["version"]
        tree = root / "sky130A"
        view = tree / "view"
        profile = SimpleNamespace(tech_lef=view, cell_lef=[view],
                                  typical=lambda: SimpleNamespace(liberty=tree / "cells.lib"))

        def enable(cmd, check):
            self.assertTrue(check)
            self.assertEqual(cmd, [qs.sys.executable, "-m", *qs.install_command("sky130", str(root))])
            tree.mkdir(parents=True)
            (tree / "SOURCES").write_text("open_pdks " + revision)
            view.write_text("LEF")
            (tree / "cells.lib").write_text("Liberty")

        with patch.dict(os.environ, PDK_ROOT=str(root)), patch.object(subprocess, "run", side_effect=enable) as run, \
                patch("sipath.pdk.load", return_value=profile):
            for install in (True, True, False):
                self.assertEqual(qs.technology(install), (profile, revision))
            (tree / "cells.lib").write_text("")
            with self.assertRaisesRegex(ValueError, "cells.lib"):
                qs.technology(True)
            run.assert_called_once()

    def test_installer_must_enable_the_locked_tree(self):
        tree = self.out / "sky130A"
        with patch.dict(os.environ, PDK_ROOT=str(self.out)), patch.object(subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "Missing enabled"):
                qs.technology(True)
            run.assert_called_once()
            run.reset_mock()
            tree.mkdir(parents=True)
            for revision in ("0" * 40, qs.lock()["pdks"]["sky130"]["version"][:8], ""):
                (tree / "SOURCES").write_text("open_pdks " + revision)
                with self.assertRaisesRegex(ValueError, "differs"):
                    qs.technology(True)
                self.assertEqual((tree / "SOURCES").read_text(), "open_pdks " + revision)
            run.assert_not_called()

    def test_keep_existing_family_links(self):
        self.out.mkdir()
        with patch.dict(os.environ, PDK_ROOT=str(self.out)), patch.object(subprocess, "run") as run:
            for variant, target in (("sky130B", self.out.parent), ("sky130A", self.out / "missing")):
                link = self.out / variant
                link.symlink_to(target)
                with self.assertRaisesRegex(ValueError, "Refusing to replace"):
                    qs.technology(True)
                self.assertEqual(link.readlink(), target)
                link.unlink()
            run.assert_not_called()

    @unittest.skipUnless(os.environ.get("SIPATH_QUICKSTART_INSTALL_LIVE") == "1",
                         "opt in to downloading the PDK in a temporary directory")
    def test_fresh_install_and_reuse(self):
        root = self.out.parent / "pdk"
        root.mkdir()
        with patch.dict(os.environ, PDK_ROOT=str(root)):
            self.assertEqual(qs.main([str(self.out), "--install-pdk"]), 0, self.stderr.getvalue())
            result = json.loads((self.out / "summary.json").read_text())
            self.assertEqual(result["pdk_revision"], qs.lock()["pdks"]["sky130"]["version"])
            self.assertGreater(result["cells"], 0)
            self.assertTrue((self.out / "gcd8.placed.def").stat().st_size)
            with patch.object(subprocess, "run") as installer:
                self.assertEqual(qs.technology(True)[1], result["pdk_revision"])
                installer.assert_not_called()

    def test_tool_failure_preserves_log(self):
        with patch.object(qs, "tools", return_value="openroad"), patch.object(qs, "technology") as tech, \
                patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "yosys")) as run:
            pdk = tech.return_value[0]
            pdk.typical.return_value.liberty = qs.EXAMPLE/"gcd8.v"
            pdk.dont_use, pdk.exclude = ["lp_*"], ["bad_1"]
            tech.return_value = pdk, "fixture"
            self.assertEqual(qs.main([str(self.out)]), 1)
            self.assertEqual(run.call_args.kwargs["env"]["QS_DONT_USE"], "-dont_use lp_* -dont_use bad_1")
            self.assertTrue((self.out/"synth.log").exists())
            self.assertFalse((self.out/"summary.json").exists())

    @unittest.skipUnless(os.environ.get("SIPATH_QUICKSTART_LIVE") == "1", "requires wheels and SKY130A")
    def test_placed_gcd(self):
        self.assertEqual(qs.main([str(self.out)]), 0)
        result = json.loads((self.out/"summary.json").read_text())
        self.assertGreater(result["cells"], 0)
        self.assertFalse(result["signoff"])
        self.assertIn("DESIGN gcd8", (self.out/"gcd8.placed.def").read_text())
        self.assertNotIn("lpflow", (self.out/"gcd8.mapped.v").read_text())  # the PDK's dont_use cells
