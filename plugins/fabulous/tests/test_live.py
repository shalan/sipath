"""Routed hierarchy, strict grid signoff and incremental tile builds on SKY130A."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from sipath_fabulous.build import build


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@unittest.skipUnless(os.getenv("SIPATH_PLUGIN_LIVE") == "1", "set SIPATH_PLUGIN_LIVE=1 for physical signoff")
class LiveFabric(unittest.TestCase):
    def test_four_instances_and_selective_tile_rebuild(self):
        keep = os.environ.get("SIPATH_PLUGIN_KEEP")
        with (nullcontext(tempfile.mkdtemp(dir=keep)) if keep else tempfile.TemporaryDirectory()) as tmp:
            root = Path(tmp).resolve()
            source, work = root / "example", root / "build"
            shutil.copytree(EXAMPLES, source)
            manifest = source / "tiny.yaml"

            def selections(name):
                graph = json.loads((work / "runs" / name / "graph.json").read_text())
                self.assertEqual(graph["verification"]["verification"], "passed")
                return {step: entry["selected"] for step, entry in graph["steps"].items()}

            build(manifest, work, "Driver")
            initial_driver = selections("Driver")
            self.assertFalse((work / "runs/Logic").exists())
            first = build(manifest, work)
            before = {name: selections(name) for name in ("Driver", "Logic", "tiny_fabric")}
            self.assertEqual(initial_driver, before["Driver"])
            self.assertEqual(len(first["grid"]), 4)
            checks = json.loads((Path(first["views"]) / "signoff.json").read_text())
            self.assertTrue(checks["pass"])
            self.assertTrue(checks["fabulous_grid"]["pass"])
            self.assertEqual(checks["fabulous_grid"]["tiles"], 4)
            self.assertEqual(checks["fabulous_grid"]["mismatches"], {})
            self.assertEqual(build(manifest, work)["tile_digests"], first["tile_digests"])
            self.assertEqual({name: selections(name) for name in before}, before)

            bel = source / "tiny/Tile/Driver/DriveBel.v"
            bel.write_text(bel.read_text().replace("A ^ ConfigBits[0]", "A ~^ ConfigBits[0]"))
            changed = build(manifest, work)
            self.assertEqual(selections("Logic"), before["Logic"])
            self.assertEqual(changed["tile_digests"]["Logic"], first["tile_digests"]["Logic"])
            self.assertNotEqual(changed["tile_digests"]["Driver"], first["tile_digests"]["Driver"])
            for name in ("Driver", "tiny_fabric"):
                for step in ("synth", "signoff"):
                    self.assertNotEqual(selections(name)[step], before[name][step])
            self.assertEqual(json.loads((work / "fabric-result.json").read_text())["status"], "passed")
