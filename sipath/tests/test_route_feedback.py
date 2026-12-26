"""Detailed-route feedback without tool or PDK dependencies."""
from types import SimpleNamespace
import unittest

from sipath import route_feedback as feedback


class RouteFeedback(unittest.TestCase):
    DEF = """SPECIALNETS 1 ;
- VDD + ROUTED m1 ( 50 0 ) supply ;
END SPECIALNETS
NETS 2 ;
- gnd + USE GROUND + ROUTED m1 ( 900 900 ) supply ;
- x + USE SIGNAL + ROUTED m1 ( 900 900 ) ( * 700 ) via_a
 NEW m2 ( 1000 1000 ) via_b ;
END NETS"""

    def test_units_boundaries_and_markers(self):
        vias = feedback._vias(self.DEF.splitlines(), 100)
        markers = feedback._markers("  bbox = (1.50, 0) - (2.5, 3.0) on Layer met2", 1)
        cells = feedback.tiles([0, 0, 10, 10], 2, vias, markers)
        self.assertEqual([c["box"] for c in cells], [[0, 0, 5, 5], [5, 5, 10, 10]])
        self.assertEqual(cells[0]["drc"], 1)
        self.assertEqual(cells[1]["by_via"], {"via_a": 1, "via_b": 1})
        self.assertEqual(cells[1]["vias"], 2)
        with self.assertRaises(ValueError):
            list(feedback._markers("", 1))
        with self.assertRaises(ValueError):
            list(feedback._vias(["NETS 1 ;"], 100))

    def test_caps_covered_and_stale(self):
        placement = SimpleNamespace(metrics={"cell_area_um2": 50, "std_util": 0.50}, params={})
        core = [0, 0, 10, 10]
        report = dict(core_um=core, bins=2, tiles=feedback.tiles(core, 2, [], []))
        self.assertEqual(feedback.propose(report, placement), [])
        report["tiles"] = feedback.tiles(core, 2, [(1, 1, "via")] * 5, [(9, 9)])
        chosen = feedback.propose(report, placement, limit=1)
        self.assertEqual(chosen, [{"box": [5, 5, 10, 10], "max_density": 70}])
        placement.params = {"blockages": chosen}
        self.assertEqual(feedback.propose(report, placement)[0]["box"], [0, 0, 5, 5])
        placement.metrics.update(cell_area_um2=83, std_util=0.83)
        self.assertFalse(feedback.propose(report, placement))
        with self.assertRaises(ValueError):
            feedback.propose(report, placement, density=100)
        placement.metrics["cell_area_um2"] = 200
        with self.assertRaisesRegex(ValueError, "same core"):
            feedback.propose(report, placement)
        placement.metrics.clear()
        with self.assertRaisesRegex(ValueError, "utilization"):
            feedback.propose(report, placement)
