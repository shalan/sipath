"""Inventory integrity independently of the physical integration tools."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sipath import assembly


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
