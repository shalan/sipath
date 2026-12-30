"""Inventory integrity independently of the physical integration tools."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sipath import assembly
from sipath.params import SIGNOFF_REQUIRED
from sipath.verdict import TIMING


class Assembly(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.files = {}
        for key in ("chip_gds", "wrapper_gds", "wrapper", "powered_wrapper", "frame_io", "frame_top",
                    "signoff", "chipcheck", "wrapper_sdc", "model:pad"):
            path = self.root / key
            path.write_text(key)
            self.files[key] = str(path)
        self.signoff = Path(self.files["signoff"])
        self.report = {"pass": True, "checks": list(SIGNOFF_REQUIRED), "required": list(SIGNOFF_REQUIRED),
                       "failures": []}
        for check in SIGNOFF_REQUIRED:
            self.report["timing" if check in TIMING else check] = {"pass": True}
        self.signoff.write_text(json.dumps(self.report))
        self.check = Path(self.files["chipcheck"])
        self.check.write_text(json.dumps({"pass": True, "tops": ["chip"]}))
        self.corner = {k: self.root / k for k in ("liberty", "spef")}
        for k, path in self.corner.items():
            path.write_text(k)
        self.path = self.root / "manifest.json"

    def write(self):
        return assembly.write(self.path, signoff_id="signoff.0", top="chip", wrapper="wrapper", files=self.files,
                              corners={"slow": self.corner}, pads={"gpio[1]": {"input": "gpio_in[1]"}})

    def read(self):
        return assembly.load(self.path, self.files["chip_gds"], self.files["wrapper_gds"])

    def test_partial_wrapper_signoff(self):
        full = self.write()
        self.assertEqual(full["wrapper_qualification"]["status"], "qualified")
        self.assertEqual(full["wrapper_qualification"]["omitted_checks"], [])
        for check in ("drc", "lvs"):
            self.report["checks"].remove(check)
            self.report["required"].remove(check)
            del self.report[check]
        self.signoff.write_text(json.dumps(self.report))
        partial = self.write()
        self.assertEqual(self.read(), partial)
        self.assertEqual(partial["wrapper_qualification"]["status"], "functional_only")
        self.assertEqual(partial["wrapper_qualification"]["omitted_checks"], ["drc", "lvs"])
        partial["wrapper_qualification"] = full["wrapper_qualification"]
        partial["identity"] = assembly._identity(partial)
        self.path.write_text(json.dumps(partial))
        with self.assertRaisesRegex(ValueError, "qualification"):
            self.read()

    def test_unproven_wrapper_checks(self):
        self.report["density"] = {"skipped": "parent layout"}
        self.report["required"].remove("drc")
        self.report["failures"] = ["drc: violation"]
        del self.report["lvs"]
        self.signoff.write_text(json.dumps(self.report))
        qualification = self.write()["wrapper_qualification"]
        self.assertEqual(qualification["status"], "functional_only")
        self.assertEqual(qualification["omitted_checks"], ["density", "lvs"])
        self.assertEqual(qualification["informational_checks"], ["drc"])
        self.assertEqual(qualification["failed_checks"], ["drc"])
        self.report["required"].append("drc")
        self.report["pass"] = False
        self.signoff.write_text(json.dumps(self.report))
        with self.assertRaisesRegex(ValueError, "wrapper signoff failed"):
            self.write()

    def test_integrity(self):
        manifest = self.write()
        self.assertEqual(self.read(), manifest)
        for f in [*self.files.values(), *self.corner.values()]:
            path = Path(f)
            saved = path.read_bytes()
            path.write_bytes(saved + b"changed")
            with self.subTest(f=f), self.assertRaises(ValueError):
                self.read()
            path.write_bytes(saved)
        manifest["pads"] = {}
        self.path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "manifest"):
            self.read()

    def test_binding(self):
        self.write()
        with self.assertRaisesRegex(ValueError, "another chip_gds"):
            assembly.load(self.path, self.files["wrapper_gds"], self.files["wrapper_gds"])
        self.check.write_text(json.dumps({"pass": True, "tops": ["other"]}))
        with self.assertRaisesRegex(ValueError, "integrated top"):
            self.write()
        self.corner.pop("spef")
        with self.assertRaisesRegex(ValueError, "missing wrapper timing"):
            self.write()

    def test_current_rejects_missing_and_obsolete_assembly(self):
        older = SimpleNamespace(outputs={"chip_gds": "old", "chip_assembly": "old.json"})
        newer = SimpleNamespace(outputs={"chip_gds": "new"}, parent=older)
        with self.assertRaisesRegex(ValueError, "assembly_views"):
            assembly.current(SimpleNamespace(parent=newer))
        eco = SimpleNamespace(id="eco.1", kind="eco", outputs={}, parent=older)
        with self.assertRaisesRegex(ValueError, "layout changed"):
            assembly.current(SimpleNamespace(parent=eco))
