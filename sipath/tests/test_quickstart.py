import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from sipath import quickstart as qs


class Quickstart(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)/"placed block"
        stderr = contextlib.redirect_stderr(io.StringIO())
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
