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

    def test_successful_integration_publishes_views_only_on_request(self):
        from unittest.mock import Mock, patch
        from sipath import harness, signoff
        from sipath.steps import finish

        frame = Mock()
        frame.spec = {"frame": {"magic": {"top": "chip", "wrapper_cell": "openframe_project_wrapper"},
                                "die": [100, 100], "wrapper_origin": [0, 0]}}
        wrapper = SimpleNamespace(outputs={"gds": self.files["wrapper_gds"]})
        for params in ({}, {"assembly_views": False}, {"assembly_views": True}):
            with self.subTest(params=params), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(harness, "get", return_value=frame), \
                    patch.object(finish, "_wrapper_source", return_value=wrapper) as source, \
                    patch.object(signoff, "_runner"), patch.object(signoff, "_magic", return_value="SIPATH_DONE"), \
                    patch.object(signoff, "run_tool") as chipcheck, \
                    patch.object(assembly, "preflight") as preflight, patch.object(assembly, "publish") as publish:
                root = Path(tmp)
                ctx = SimpleNamespace(design=SimpleNamespace(harness="openframe", harness_options={}),
                                      params=params, pdk=SimpleNamespace(signoff={}), parent=wrapper,
                                      path=lambda name: str(root / name), outputs={}, metrics={})
                # Stand in for the files Magic and the KLayout chip check would produce.
                (root / "chip.gds").write_bytes(b"chip")
                (root / "chipcheck.json").write_text(self.check.read_text())
                finish.integrate(ctx)
                chipcheck.assert_called_once()
                self.assertTrue(ctx.metrics["chip_check_pass"])
                self.assertEqual(ctx.outputs["chip_gds"], str(root / "chip.gds"))
                source.assert_called_once_with(wrapper, powered=bool(params.get("assembly_views")))
                if params.get("assembly_views"):
                    preflight.assert_called_once_with(ctx)
                    publish.assert_called_once_with(ctx, frame, wrapper)
                else:
                    preflight.assert_not_called()
                    publish.assert_not_called()
                    self.assertNotIn("chip_assembly", ctx.outputs)
                    self.assertNotIn("assembly_views", ctx.outputs["checks"])
                    self.assertFalse((root / "chip_assembly.json").exists())

    def test_assembly_preflight_before_staging_and_at_publication(self):
        from unittest.mock import Mock, patch
        from sipath import harness, scheduler, signoff, verdict
        from sipath.steps import finish
        from sipath.fingerprint import file_hash

        spef = str(self.root / "ss.spef")
        Path(spef).write_text("original")
        parent = SimpleNamespace(id="extract.0", outputs={"spef_corners": {"ss": spef}},
                                 artifacts={spef: file_hash(spef)})
        ctx = SimpleNamespace(design=SimpleNamespace(harness="openframe", top="openframe_project_wrapper",
                                                     harness_options={}), params={"assembly_views": True},
                              parent=parent, pdk=SimpleNamespace(signoff_corners=lambda: [
                                  SimpleNamespace(name="ss", liberty="ss.lib")]))
        frame = Mock()
        frame.spec = {"frame": {"magic": True}}
        frame.prepare_frame = Mock(side_effect=RuntimeError("staged"))
        source = SimpleNamespace(outputs={"gds": "wrapper.gds"})
        ctx.path = lambda name: str(self.root / name)
        with patch.object(harness, "get", return_value=frame), \
                patch.object(finish, "_wrapper_source", return_value=source), \
                patch.object(verdict, "layout_verdict", return_value={"pass": False}) as verdict_mock, \
                patch.object(scheduler, "artifacts_changed", return_value=[]), \
                patch.object(signoff, "_magic") as magic:
            with self.assertRaisesRegex(ValueError, "passing wrapper"):
                finish.integrate(ctx)
            verdict_mock.return_value = {"pass": True}
            with patch.object(signoff, "_current_extraction", return_value=None):
                with self.assertRaisesRegex(ValueError, "current extraction"):
                    finish.integrate(ctx)
            parent.outputs["spef_corners"] = {}
            with self.assertRaisesRegex(ValueError, "every signoff corner"):
                finish.integrate(ctx)
            parent.outputs["spef_corners"] = {"ss": spef}
            frame.prepare_frame.assert_not_called()
            magic.assert_not_called()
            self.assertFalse((self.root / "frame_work").exists())
            with self.assertRaisesRegex(RuntimeError, "staged"):
                finish.integrate(ctx)
            Path(spef).write_text("changed")
            for check in (lambda: assembly.publish(ctx, frame, source), lambda: finish.integrate(ctx)):
                with self.assertRaisesRegex(signoff.SignoffError, "changed or unrecorded"):
                    check()
            frame.prepare_frame.assert_called_once()
            ctx.params.clear()
            with self.assertRaisesRegex(RuntimeError, "staged"):
                finish.integrate(ctx)
            self.assertEqual(frame.prepare_frame.call_count, 2)

    def test_failed_wrapper_blocks_publication_before_extraction(self):
        from unittest.mock import patch
        from sipath import signoff, verdict

        parent = SimpleNamespace(id="signoff.0", parent=None, outputs={"signoff": str(self.signoff)}, metrics={})
        ctx = SimpleNamespace(design=SimpleNamespace(harness="openframe", top="openframe_project_wrapper"),
                              parent=parent, outputs={}, path=lambda name: str(self.root / name))
        self.assertTrue(verdict.layout_verdict(parent)["pass"])

        # A passing verdict at staging cannot authorize publication after a required check fails.
        self.report.update({"pass": False, "failures": ["drc: violation"], "drc": {"pass": False}})
        self.signoff.write_text(json.dumps(self.report))
        self.assertFalse(verdict.layout_verdict(parent)["pass"])
        with patch.object(signoff, "_current_extraction", return_value=None) as extraction:
            with self.assertRaisesRegex(ValueError, "passing wrapper verification"):
                assembly.publish(ctx, None, None)
            extraction.assert_not_called()
        self.assertFalse((self.root / "chip_assembly.json").exists())
        self.assertEqual(ctx.outputs, {})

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
