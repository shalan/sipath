"""Detailed-route feedback without tool or PDK dependencies."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch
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

    def test_reject_incomplete_diagnostics_and_non_drc_failures(self):
        route = SimpleNamespace(status="failed", operation="route_digital", params={}, checkpoint=None,
                                error="LayoutRejected: refused", artifacts={"/drc.rpt": "hash"},
                                outputs={"route_drc_rejection": 2, "route_drc_report": "/drc.rpt"})
        flow = SimpleNamespace(pdk=None, design=None, attempts=[route], inputs={"digest": "abc"})
        with patch.object(feedback.params_mod, "resolve", return_value={"detailed": True, "max_drc": 0}):
            for change in (dict(error="RuntimeError: tool died"), dict(artifacts=None), dict(outputs={}),
                           dict(checkpoint="discarded.odb")):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "DRC gate"):
                    feedback.retry(flow, SimpleNamespace(**{**vars(route), **change}), "unused")
            route.input_digest = "old"
            with self.assertRaisesRegex(ValueError, "this run"):
                feedback.retry(flow, route, "unused")

    def test_bounded_alternatives(self):
        fixed = [dict(box=[i, 0, i + 1, 1], max_density=60) for i in range(2)]
        proposals = dict(feedback._alternatives(fixed))
        self.assertEqual(list(proposals), ["fixed", "focused", "gentle"])
        self.assertEqual(proposals["focused"], fixed[:1])
        self.assertEqual([b["max_density"] for b in proposals["gentle"]], [80, 80])
        self.assertEqual(fixed[0]["max_density"], 60)
        self.assertEqual(len(list(feedback._alternatives([dict(fixed[0], max_density=99)]))), 1)
        self.assertFalse(list(feedback._alternatives([])))
        for bad in (True, 1.5, 0, 4):
            with self.assertRaisesRegex(ValueError, "max_trials"):
                feedback.compare(None, None, "unused", max_trials=bad)

    def test_route_evidence(self):
        settings = dict(max_drc=4, max_antenna=0)
        metrics = dict(drc=4, antenna_violations=0, unrouted_nets=0, parasitics="rcx", wns=-.2, whs=.2, tns=-1.25)
        route = SimpleNamespace(status="selected", operation="route_digital", metrics=metrics)
        self.assertEqual(feedback._measure(route, settings)["drc"], 4)
        self.assertEqual(feedback._measure(route, settings)["tns"], -1.25)
        for value in (None, True, "0", float("inf"), float("-inf"), float("nan"), .1):
            route.metrics = dict(metrics, tns=value)
            with self.subTest(tns=value), self.assertRaisesRegex(ValueError, "setup TNS"):
                feedback._measure(route, settings)
        del route.metrics["tns"]
        with self.assertRaisesRegex(ValueError, "setup TNS"):
            feedback._measure(route, settings)
        route.metrics = metrics
        for change in (dict(drc=True), dict(drc=-1), dict(drc=5), dict(antenna_violations=1),
                       dict(unrouted_nets=1), dict(parasitics="placement"), dict(wns=float("nan")), dict(whs=None)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                feedback._measure(SimpleNamespace(**{**vars(route), "metrics": {**metrics, **change}}), settings)

    def test_setup_tns_guard_and_tie_break(self):
        baseline = dict(eligible=True, drc=4, antenna_violations=1, wns=-.2, whs=.1, tns=-1.5)
        fixed = dict(name="fixed", drc=0, antenna_violations=0, wns=-.2, whs=.1, tns=-1.50001)
        self.assertEqual(feedback._choice(baseline, [fixed]), "baseline")
        self.assertEqual(fixed["reason"], "setup TNS regression")
        for source in (baseline, dict(eligible=False, drc=40)):
            first = dict(fixed, tns=-1.5)
            second = dict(first, name="gentle", tns=-.9)
            self.assertEqual(feedback._choice(source, [first, second]), "gentle")
            self.assertEqual(feedback._choice(source, [first, dict(second, tns=-1.5)]), "fixed")
            # Improved TNS cannot displace another trial with a smaller worst violation.
            self.assertEqual(feedback._choice(source, [dict(first, wns=-.1), second]), "fixed")

    def test_keep_baseline_or_decline_failed_routes(self):
        base = dict(drc=4, antenna_violations=1, wns=0.2, whs=0.1, tns=0)
        accepted = dict(base, eligible=True)
        for change in (dict(drc=5), {}, dict(drc=3, wns=0.19999), dict(drc=2, whs=0.09),
                       dict(drc=1, antenna_violations=2), dict(drc=0, error="failed")):
            with self.subTest(change=change):
                self.assertEqual(feedback._choice(accepted, [dict(base, name="test", **change)]), "baseline")
        trials = [dict(base, name=name, drc=n) for name, n in (("fixed", 3), ("focused", 1), ("gentle", 1))]
        self.assertEqual(feedback._choice(accepted, trials), "focused")
        self.assertEqual(trials[1]["reason"], "selected")
        # Equal DRC counts: fewer antenna violations, then the smaller setup or hold violation, then the order.
        for worse in (dict(antenna_violations=2), dict(wns=-0.3), dict(whs=-0.01)):
            for source in (dict(eligible=False, drc=40), dict(accepted, wns=-1, whs=-1, antenna_violations=2)):
                with self.subTest(worse=worse, eligible=source["eligible"]):
                    trials = [dict(base, name="fixed", drc=0) | worse, dict(base, name="gentle", drc=0)]
                    self.assertEqual(feedback._choice(source, trials), "gentle")
        # Extra positive slack does not displace an earlier trial.
        trials = [dict(base, name="fixed", drc=0), dict(base, name="gentle", drc=0, wns=2)]
        self.assertEqual(feedback._choice(accepted, trials), "fixed")
        rejected = dict(eligible=False, drc=40)
        self.assertIsNone(feedback._choice(rejected, [dict(name="fixed", drc=10, error="failed")]))
        self.assertEqual(feedback._choice(rejected, [dict(base, name="fixed")]), "fixed")

    def test_compare_closes_forks_and_propagates_resource_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            flow = Mock(workdir=str(Path(tmp) / "source"))
            route = SimpleNamespace(id="route.0", status="failed", parent=object(), fingerprint="abc", artifacts={},
                                    outputs={"route_drc_rejection": 40})
            branch = flow.fork.return_value
            branch.attempts = [SimpleNamespace(outputs={"route_drc_rejection": 22})]
            boxes = [dict(max_density=70, box=[0, 0, 1, 1])]
            plan = ([route], [], boxes, dict(max_drc=0, max_antenna=0, iters=1))
            with patch.object(feedback, "_prepare", return_value=plan), patch.object(feedback, "_replay") as replay:
                dest = Path(tmp) / "out"
                replay.side_effect = feedback.StepFailed("DRC rejection")
                result = feedback.compare(flow, route, dest, max_trials=1)
                self.assertEqual(json.loads((dest / "comparison.json").read_text()), result)
                self.assertEqual(result["trials"][0]["drc"], 22)
                self.assertIsNone(result["winner"])
                branch.close.assert_called_once()
                with self.assertRaises(FileExistsError):
                    feedback.compare(flow, route, dest)
                with self.assertRaisesRegex(ValueError, "outside"):
                    feedback.compare(flow, route, Path(flow.workdir) / "child")
                for stop in (feedback.StepCancelled, feedback.BudgetExceeded):
                    replay.side_effect = stop("stop")
                    with self.assertRaises(stop):
                        feedback.compare(flow, route, Path(tmp) / stop.__name__)
                self.assertEqual(branch.close.call_count, 3)
                self.assertEqual(replay.call_count, 3)

    def test_default_includes_gentle_and_explicit_budgets_still_bind(self):
        with tempfile.TemporaryDirectory() as tmp:
            flow = Mock(workdir=str(Path(tmp) / "source"))
            route = SimpleNamespace(id="route.0", status="failed", parent=object(), fingerprint="abc", artifacts={},
                                    outputs={"route_drc_rejection": 40})
            branch = flow.fork.return_value
            branch.attempts = [SimpleNamespace(outputs={"route_drc_rejection": 22})]
            branch.head = SimpleNamespace(operation="route_digital", status="selected",
                                          metrics=dict(drc=0, antenna_violations=0, unrouted_nets=0,
                                                       parasitics="rcx", wns=1.2, whs=.2, tns=0))
            boxes = [dict(max_density=70, box=[i, 0, i + 1, 1]) for i in range(2)]
            plan = ([route], [], boxes, dict(max_drc=0, max_antenna=0, iters=1))
            for budget in (None, 1, 2, 3):
                options = {} if budget is None else {"max_trials": budget}
                count = 3 if budget is None else budget
                failures = [feedback.StepFailed("DRC rejection")] * 2
                with self.subTest(budget=budget), patch.object(feedback, "_prepare", return_value=plan), \
                        patch.object(feedback, "_replay", side_effect=[*failures, None]) as replay:
                    result = feedback.compare(flow, route, Path(tmp) / str(budget), **options)
                    self.assertEqual(result["max_trials"], count)
                    self.assertEqual(replay.call_count, count)
                    self.assertEqual([t["name"] for t in result["trials"]], ["fixed", "focused", "gentle"][:count])
                    self.assertEqual(result["winner"], "gentle" if count == 3 else None)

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
