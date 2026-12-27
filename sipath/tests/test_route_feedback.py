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
            branch.attempts = [SimpleNamespace(status="failed", input_digest="in", failure_types=(),
                                               outputs={"route_drc_rejection": 22})]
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
            branch.attempts = [SimpleNamespace(status="failed", input_digest="in", failure_types=(),
                                               outputs={"route_drc_rejection": 22})]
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

    @staticmethod
    def _example(tmp):
        """Real scheduler, graphs, checkpoints and feedback. Only the EDA operations are stand-ins."""
        from sipath import Design, demo, load_pdk

        def place(ctx):
            ctx.metrics.update(cell_area_um2=40, std_util=0.4, wns=1.0)

        def route_digital(ctx):
            boxes = ctx.parent.params.get("blockages") or []
            if len(boxes) == 1:
                raise RuntimeError("focused route failed")
            drc = 2 if not boxes else int(boxes[0]["max_density"] == 70)
            ctx.metrics.update(drc=drc, antenna_violations=0, unrouted_nets=0, parasitics="rcx",
                               wns=1.0, whs=0.1, tns=0.0)
            if not boxes:
                path = Path(ctx.path("route_feedback.json"))
                path.write_text(json.dumps(dict(attempt=ctx.attempt.id, fingerprint=ctx.attempt.fingerprint,
                                                core_um=[0, 0, 10, 10], bins=2,
                                                tiles=feedback.tiles([0, 0, 10, 10], 2, [], [(1, 1), (8, 8)]))))
                ctx.outputs["route_feedback"] = str(path)

        flow = feedback.Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"),
                             load_pdk("sky130hd", platforms="/p"), str(tmp / "source"),
                             demo.fake_factory(), validate_inputs=False)
        parent = flow.step("prefix", demo.fake_step(delay=0)).selected
        placed = flow.step("place", place, parent).selected
        route = flow.step("route_digital", route_digital, placed, [dict(feedback_bins=2, max_drc=2)]).selected
        return flow, route, patch.multiple("sipath.steps", place=place, route_digital=route_digital)

    def test_resume_final_trial(self):
        from dataclasses import replace

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            dest = root / "comparison"
            report = dest / "comparison.json"
            source = root / "source" / "graph.json"
            original = source.read_bytes()
            fork = flow.fork

            def limit_last(parent, folder):
                branch = fork(parent, folder)
                if Path(folder).name == "gentle":
                    branch.config = replace(branch.config, max_attempts=1)
                return branch

            with operations:
                with patch.object(flow, "fork", side_effect=limit_last), self.assertRaises(feedback.BudgetExceeded):
                    feedback.compare(flow, route, dest)
                partial = json.loads(report.read_text())
                self.assertEqual((partial["status"], partial["winner"], partial["best_so_far"]),
                                 ("budget", None, "fixed"))
                self.assertEqual([t["status"] for t in partial["trials"]], ["completed", "failed", "budget"])
                self.assertNotIn("error", partial["trials"][-1])
                self.assertNotIn("drc", partial["trials"][-1])
                graphs = [dest / t["name"] / "graph.json" for t in partial["trials"]]
                before = [g.read_bytes() for g in graphs[:2]]
                with patch.object(flow, "fork", side_effect=AssertionError("unexpected new fork")):
                    result = feedback.compare(flow, route, dest, resume=True)
                    self.assertEqual([g.read_bytes() for g in graphs[:2]], before)
                    gentle = json.loads(graphs[2].read_text())
                    self.assertTrue(next(a for a in gentle["attempts"] if a["operation"] == "place")["resumed"])
                    self.assertEqual((result["status"], result["winner"]), ("completed", "gentle"))
                    self.assertEqual(result, json.loads(report.read_text()))
                    self.assertEqual(feedback.compare(flow, route, dest, resume=True), result)
                control = feedback.compare(flow, route, root / "control")
                self.assertEqual(control["winner"], result["winner"])
                for a, b in zip(control["trials"], result["trials"], strict=True):
                    self.assertEqual((a["name"], a["reason"], a.get("drc")), (b["name"], b["reason"], b.get("drc")))
                self.assertEqual(source.read_bytes(), original)

    def test_step_time_budget_is_not_a_layout_failure(self):
        import time
        from dataclasses import replace

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            fork, slow = flow.fork, []

            def limit_last(parent, folder):
                branch = fork(parent, folder)
                if Path(folder).name == "gentle":
                    branch.config = replace(branch.config, step_budget_s=0.05)
                    slow.append(branch)
                return branch

            admitted = feedback.Flow._run_attempt

            def run_attempt(branch, attempt, fn, together):
                if branch in slow:
                    time.sleep(0.2)
                return admitted(branch, attempt, fn, together)

            with operations:
                with patch.object(flow, "fork", side_effect=limit_last), \
                        patch.object(feedback.Flow, "_run_attempt", run_attempt), \
                        self.assertRaisesRegex(feedback.BudgetExceeded, "step budget"):
                    feedback.compare(flow, route, root / "comparison")
                partial = json.loads((root / "comparison" / "comparison.json").read_text())
                self.assertEqual((partial["status"], partial["winner"], partial["best_so_far"]),
                                 ("budget", None, "fixed"))
                self.assertEqual([t["status"] for t in partial["trials"]], ["completed", "failed", "budget"])
                # With enough time the stopped trial runs again, and wins.
                self.assertEqual(feedback.compare(flow, route, root / "comparison", resume=True)["winner"], "gentle")

    def test_lost_session_is_retryable(self):
        from sipath.tools.openroad.session import SessionDied

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            dest = root / "comparison"
            original = (root / "source" / "graph.json").read_bytes()
            start = flow.session_factory

            def unavailable(folder):
                if Path(folder).parent.name == "place":
                    raise RuntimeError("runner unavailable")
                return start(folder)

            def interrupted(folder):
                session = start(folder)
                if Path(folder).parent.name == "route_digital" and "gentle" in Path(folder).parts:
                    session.run = Mock(side_effect=SessionDied("tool exited"))
                return session

            with operations:
                with patch.object(flow, "session_factory", unavailable), \
                        self.assertRaisesRegex(feedback.StepFailed, "runner unavailable"):
                    feedback.compare(flow, route, dest)
                report = dest / "comparison.json"
                self.assertEqual([t["name"] for t in json.loads(report.read_text())["trials"]], ["fixed"])
                with patch.object(flow, "session_factory", interrupted), \
                        self.assertRaisesRegex(feedback.StepFailed, "tool exited"):
                    feedback.compare(flow, route, dest, resume=True)
                partial = json.loads(report.read_text())
                self.assertEqual([t["status"] for t in partial["trials"]], ["completed", "failed", "interrupted"])
                self.assertEqual((partial["status"], partial["winner"], partial["best_so_far"]),
                                 ("interrupted", None, "fixed"))
                self.assertIn("SessionDied", partial["trials"][-1]["message"])
                self.assertNotIn("error", partial["trials"][-1])
                graphs = [dest / name / "graph.json" for name in ("fixed", "focused")]
                before = [p.read_bytes() for p in graphs]
                result = feedback.compare(flow, route, dest, resume=True)
                self.assertEqual(before, [p.read_bytes() for p in graphs])
                gentle = json.loads((dest / "gentle" / "graph.json").read_text())
                self.assertTrue(next(a for a in gentle["attempts"] if a["operation"] == "place")["resumed"])
                control = feedback.compare(flow, route, root / "control")
                self.assertEqual(result["winner"], "gentle")
                self.assertEqual(result["winner"], control["winner"])
                self.assertEqual(result, feedback.compare(flow, route, dest, resume=True))
                self.assertEqual(original, (root / "source" / "graph.json").read_bytes())

    def test_process_and_io_failures_inside_steps(self):
        from subprocess import CalledProcessError
        from sipath.tools.openroad.session import SessionDied

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            start = flow.session_factory
            dest = root / "comparison"
            wrapped = RuntimeError("clock tree synthesis stopped")
            wrapped.__cause__ = SessionDied("lost process")

            def broken(folder):
                session = start(folder)
                session.run = Mock(side_effect=error)
                return session

            with operations:
                for i, error in enumerate((wrapped, BrokenPipeError(), CalledProcessError(125, "docker"))):
                    with self.subTest(error=error), patch.object(flow, "session_factory", broken), \
                            self.assertRaises(feedback.StepFailed):
                        feedback.compare(flow, route, dest, resume=bool(i))
                    report = json.loads((dest / "comparison.json").read_text())
                    self.assertEqual(report["status"], "interrupted")
                    self.assertIsNone(report["winner"])
                self.assertEqual(feedback.compare(flow, route, dest, resume=True)["winner"], "gentle")

    def test_crash_on_every_resume(self):
        """A layout that crashes OpenROAD each time must not keep the other trials from running."""
        from sipath.tools.openroad.session import SessionDied

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            start, dest, down = flow.session_factory, root / "comparison", []

            def crash(folder):
                session = start(folder)
                if Path(folder).parent.name == "route_digital" and "fixed" in Path(folder).parts:
                    # Without its tool the session dies loading the design. This layout kills it after that.
                    setattr(session, "run" if down else "value", Mock(side_effect=SessionDied("signal 11")))
                return session

            def stopped(lost, **options):
                with self.assertRaisesRegex(feedback.StepFailed, "signal 11"):
                    feedback.compare(flow, route, dest, **options)
                report = json.loads((dest / "comparison.json").read_text())
                self.assertEqual((report["status"], report["winner"]), ("interrupted", None))
                self.assertEqual(report["trials"][-1].get("lost_sessions"), lost)

            with operations, patch.object(flow, "session_factory", crash):
                stopped({"route_digital": 1})
                down.append(True)
                for _ in range(feedback.LOSSES + 1):  # an outage never counts, however long it lasts
                    stopped({"route_digital": 1}, resume=True)
                down.clear()
                stopped({"route_digital": 2}, resume=True)
                result = feedback.compare(flow, route, dest, resume=True)
            self.assertEqual([t["status"] for t in result["trials"]], ["failed", "failed", "completed"])
            self.assertIn("OpenROAD was lost 3 times in route_digital", result["trials"][0]["error"])
            self.assertNotIn("lost_sessions", result["trials"][0])
            self.assertEqual(result["winner"], "gentle")

    def test_result_files_that_cannot_be_written(self):
        """The process still ran: a full disk is never held against the layout, however long it lasts."""
        from sipath.tools.openroad.session import ResultsNotWritten

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            start, dest = flow.session_factory, root / "comparison"

            def full(folder):
                session = start(folder)
                if "gentle" in Path(folder).parts and Path(folder).parent.name == "route_digital":
                    session.value = Mock(side_effect=ResultsNotWritten("cannot write result files: no space left"))
                return session

            with operations:
                for i in range(feedback.LOSSES + 1):
                    with patch.object(flow, "session_factory", full), \
                            self.assertRaisesRegex(feedback.StepFailed, "no space left"):
                        feedback.compare(flow, route, dest, resume=bool(i))
                    report = json.loads((dest / "comparison.json").read_text())
                    self.assertEqual(report["status"], "interrupted")
                    self.assertNotIn("lost_sessions", report["trials"][-1])
                self.assertEqual(feedback.compare(flow, route, dest, resume=True)["winner"], "gentle")

    def test_log_that_cannot_be_written(self):
        """run() waits for the reader. If a full disk ended it, a run would stop only at command_timeout."""
        import errno
        import queue
        from sipath.tools.openroad.session import OpenRoadSession

        session = OpenRoadSession.__new__(OpenRoadSession)
        session.lines, session.log, session.proc = queue.Queue(), Mock(), Mock(stdout=["a\n", "b\n"])
        session.log.write.side_effect = [OSError(errno.ENOSPC, "No space left on device"), None]
        session._read()
        self.assertEqual([session.lines.get_nowait() for _ in range(3)], ["a\n", "b\n", None])
        self.assertEqual(session.log.write.call_count, 2)  # it goes on once there is room

    def test_checkpoint_that_cannot_be_written(self):
        """OpenROAD reports a disk that fills up in write_db as an ordinary Tcl error."""
        from sipath.tools.openroad.session import TclError

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            start = flow.session_factory

            def full(folder):
                session = start(folder)
                run = session.run

                def write(script, **options):
                    if script.startswith("write_db"):
                        raise TclError(script, "ios_base::clear: unspecified iostream_category error", "", "")
                    return run(script, **options)

                if "gentle" in Path(folder).parts:
                    session.run = write
                return session

            with operations:
                with patch.object(flow, "session_factory", full), \
                        self.assertRaisesRegex(feedback.StepFailed, "cannot write the checkpoint"):
                    feedback.compare(flow, route, root / "comparison")
                result = feedback.compare(flow, route, root / "comparison", resume=True)
            self.assertEqual(result["winner"], "gentle")

    def test_drc_report_failure_is_not_a_router_crash_or_rejection(self):
        from sipath.tools.openroad.session import TclError

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            start = flow.session_factory
            dest = root / "comparison"
            original = (root / "source" / "graph.json").read_bytes()

            def blocked(folder):
                session = start(folder)
                if "gentle" in Path(folder).parts and Path(folder).parent.name == "route_digital":
                    path = str(Path(folder) / "drc.rpt")
                    error = TclError("detailed_route -output_drc " + path, "ODB-0269", "",
                                     f"[ERROR ODB-0269] Unable to open {path} to write markers")
                    # Exercise the real operation and scheduler in the last trial.
                    session.value = lambda *args: feedback.route_ops.detailed_route(
                        Mock(run=Mock(side_effect=error)), path, 1)
                return session

            with operations:
                for i in range(feedback.LOSSES + 1):
                    with patch.object(flow, "session_factory", blocked), \
                            self.assertRaisesRegex(feedback.StepFailed, "OSError.*drc.rpt"):
                        feedback.compare(flow, route, dest, resume=bool(i))
                    report = json.loads((dest / "comparison.json").read_text())
                    self.assertEqual(report["status"], "interrupted")
                    self.assertEqual((report["winner"], report["best_so_far"]), (None, "fixed"))
                    self.assertEqual([t["status"] for t in report["trials"]], ["completed", "failed", "interrupted"])
                    self.assertNotIn("lost_sessions", report["trials"][-1])
                    self.assertIn("ODB-0269", report["trials"][-1]["message"])
                with patch.object(flow, "fork", side_effect=AssertionError("unexpected new fork")):
                    result = feedback.compare(flow, route, dest, resume=True)
                self.assertEqual(result["winner"], "gentle")
                self.assertEqual(result["winner"], feedback.compare(flow, route, root / "control")["winner"])
                self.assertEqual(original, (root / "source" / "graph.json").read_bytes())

    def test_distinguish_report_writes_from_design_errors(self):
        from sipath.tools.openroad.ops import report, route
        from sipath.tools.openroad.session import Result, TclError

        with tempfile.TemporaryDirectory() as tmp:
            session = Mock()
            path = str(Path(tmp) / "out [0].rpt")
            script = route.global_route_digital(path)
            for code, call in (("GRT-0116", lambda: route.run_global_route(session, script, path)),
                               ("DRT-0073", lambda: route.detailed_route(session, path, 2))):
                # The target in the script, or an unrelated warning, must not turn congestion into I/O.
                failure = TclError(script, code, "", f"[WARNING] Could not open {path}")
                session.run.side_effect = failure
                with self.assertRaises(TclError) as raised:
                    call()
                self.assertIs(raised.exception, failure)

            stream_error = "ios_base::clear: unspecified iostream_category error"
            for message, call in (("ODB-0307", lambda: route.write_guides(session, path)),
                                  (stream_error, lambda: route.write_def(session, path)),
                                  ("No space left on device", lambda: route.detailed_route(session, path, 1)),
                                  (f"Failed to open '{path}.1' for writing", lambda: route.write_def(session, path)),
                                  (f"cannot write {path}", lambda: route.check_antennas(session, path)),
                                  (f"couldn't open \"{path}\"", lambda: route.run_global_route(session, script, path))):
                error = TclError(script, message, "", "")
                session.run.side_effect = error
                with self.assertRaises(OSError) as raised:
                    call()
                self.assertIn(path, str(raised.exception))
                self.assertIs(raised.exception.__cause__, error)

            session.run.side_effect = None
            session.run.return_value = Result(1, "no clock defined", "")
            self.assertEqual(report.to_file(session, path, "report_clock_skew").rc, 1)
            session.run.return_value = Result(1, f"cannot open {path} for writing", "")
            with self.assertRaises(OSError):
                report.to_file(session, path, "report_clock_skew")

    def test_required_outputs_and_empty_reports(self):
        from sipath.tools.openroad.ops import report, route
        from sipath.tools.openroad.session import Result, TclError

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "test.rpt"
            path = str(target)
            session = Mock()
            ok = Result(0, "", "")
            session.run.return_value = ok
            # No congestion report is required after a successful global route.
            route.run_global_route(session, "global_route", path)
            with self.assertRaisesRegex(OSError, "test.rpt"):
                report.to_file(session, path, "report_checks")
            with self.assertRaises(OSError):
                route.check_antennas(session, path)
            target.write_text("stale")
            with self.assertRaises(OSError):
                route.detailed_route(session, path, 1)

            def empty(script):
                target.write_text("")
                return ok

            session.run.side_effect = empty
            self.assertIs(route.detailed_route(session, path, 1), ok)
            with self.assertRaises(OSError):
                route.write_def(session, path)
            with patch.object(route.tcl, "spef_paths", return_value={"tt": path}), \
                    patch.object(route.tcl, "rcx", return_value="extract; write_spef; read_spef"):
                session.run.side_effect = TclError("extract", "RCX-0123", "", "")
                with self.assertRaises(TclError):
                    route.rcx(session, None, path)
                read_error = f"cannot read file {path}."
                session.run.side_effect = TclError("read_spef", read_error, "", "")
                with self.assertRaises(TclError):
                    route.rcx(session, None, path)
                for name in (path, "{" + path + "}"):
                    log = f'[INFO RCX-0137] Can\'t open file "{name}" to write spef.'
                    session.run.side_effect = TclError("read_spef", read_error, "", log)
                    with self.assertRaises(OSError):
                        route.rcx(session, None, path)

    def test_spef_cut_short_by_a_full_disk(self):
        """write_spef does not notice. Reading the file back fails, or loads only some of the nets."""
        from sipath.tools.openroad.ops import route
        from sipath.tools.openroad.session import Result, TclError

        with tempfile.TemporaryDirectory() as tmp:
            target, session = Path(tmp) / "r.spef", Mock()
            whole = '*SPEF "ieee 1481-1999"\n*D_NET *1 0.1\n*CONN\n*END\n'
            syntax = TclError("read_spef", "STA-1670", "", "")

            def write(text, error=None):
                def run(script):
                    target.write_text(text)
                    if error:
                        raise error
                    return Result(0, "", "")
                session.run.side_effect = run

            with patch.object(route.tcl, "spef_paths", return_value={"tt": str(target)}), \
                    patch.object(route.tcl, "rcx", return_value="extract; write_spef; read_spef"):
                for left in ("", whole[:30], whole[:-3], whole[:-5]):
                    for error in (syntax, None):
                        write(left, error)
                        with self.assertRaisesRegex(OSError, "r.spef"):
                            route.rcx(session, None, str(target))
                write(whole)
                route.rcx(session, None, str(target))
                # A complete file, or an older one that this extraction never reached, is not the disk's fault.
                write(whole, syntax)
                with self.assertRaises(TclError):
                    route.rcx(session, None, str(target))
                target.write_text(whole[:30])
                session.run.side_effect = TclError("extract", "RCX-0123", "", "")
                with self.assertRaises(TclError):
                    route.rcx(session, None, str(target))

    def test_every_def_of_a_routing_step_reports_a_failed_write(self):
        """Restoring the wires after extraction, normalizing them and freezing analog nets write a DEF too."""
        from sipath import analog, wires
        from sipath.tools.openroad.session import TclError

        with tempfile.TemporaryDirectory() as tmp:
            before, path = Path(tmp) / "before.def", str(Path(tmp) / "missing" / "check.def")
            before.write_text(self.DEF)

            def run(script, **options):
                raise TclError(script, f"Failed to open '{path}.1' for writing", "", "")

            session = Mock(run=run, value=Mock(return_value="1"))
            for call in (lambda: wires.restore(session, str(before), path), lambda: wires.normalize(session, path),
                         lambda: analog.freeze_nets(session, ["x"], path)):
                with self.assertRaisesRegex(OSError, "cannot write output .*check.def"):
                    call()

    def test_empty_feedback_report_requires_zero_violations(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = Mock(path=lambda name: str(Path(tmp) / name), outputs={})
            ctx.attempt.id, ctx.attempt.fingerprint = "route.0", "abc"
            Path(ctx.path("drc.rpt")).touch()
            Path(ctx.path("feedback.def")).write_text(self.DEF)
            with patch.object(feedback.db, "dbu", return_value=100), \
                    patch("sipath.chip._core", return_value=[0, 0, 1000, 1000]), \
                    patch.object(feedback.route_ops, "write_def"):
                with self.assertRaisesRegex(OSError, "drc.rpt"):
                    feedback.record(ctx, 2, 1)
                marker = "violation type: Short\n\tsrcs: net:a net:b\n\tbbox = (1.00, 1.00) - (2.00, 2.00) on Layer met1\n"
                for left in (marker[:20], marker + marker[:50], marker + marker[:-1]):  # a full disk cuts it anywhere
                    Path(ctx.path("drc.rpt")).write_text(left)
                    with self.assertRaisesRegex(OSError, "incomplete DRC report"):
                        feedback.record(ctx, 2, 3)
                Path(ctx.path("drc.rpt")).write_text(marker)
                with self.assertRaisesRegex(ValueError, "1 boxes for 2 violations"):
                    feedback.record(ctx, 2, 2)
                self.assertNotIn("route_feedback", ctx.outputs)
                feedback.record(ctx, 2, 1)
                Path(ctx.path("drc.rpt")).write_text("")
                feedback.record(ctx, 2, 0)
                self.assertTrue(Path(ctx.outputs["route_feedback"]).is_file())

    def test_edit_undone_during_a_trial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            start, trial, current = flow.session_factory, feedback._trial, feedback.Flow._current_inputs
            dest, edited, edits = root / "comparison", [], []

            def edit(folder):  # after the attempt has read its inputs
                if Path(folder).parent.name == "route_digital" and "gentle" in Path(folder).parts and not edits:
                    edited.append(True)
                    edits.append(True)
                return start(folder)

            def undo(*args):
                try:
                    return trial(*args)
                finally:
                    edited.clear()

            def inputs(run):
                return dict(current(run), digest="edited") if edited else current(run)

            with operations, patch.object(feedback.Flow, "_current_inputs", inputs), \
                    patch.object(flow, "session_factory", edit), patch.object(feedback, "_trial", undo):
                with self.assertRaisesRegex(feedback.StepFailed, "inputs changed"):
                    feedback.compare(flow, route, dest)
                self.assertEqual(feedback.compare(flow, route, dest, resume=True)["winner"], "gentle")

    def test_inputs_edited_during_a_trial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            dest, current, edited = root / "comparison", feedback.Flow._current_inputs, []
            trial = feedback._trial

            def edit(branch, *args):
                if Path(branch.workdir).name == "gentle":
                    edited.append(True)
                return trial(branch, *args)

            def inputs(run):
                return dict(current(run), digest="edited") if edited else current(run)

            with operations, patch.object(feedback.Flow, "_current_inputs", inputs):
                with patch.object(feedback, "_trial", edit), \
                        self.assertRaisesRegex(feedback.StepFailed, "inputs changed"):
                    feedback.compare(flow, route, dest)
                partial = json.loads((dest / "comparison.json").read_text())
                self.assertEqual([t["status"] for t in partial["trials"]], ["completed", "failed", "interrupted"])
                self.assertIn("inputs changed", partial["trials"][-1]["message"])
                edited.clear()  # the edit is undone: the stopped trial runs again, and wins
                self.assertEqual(feedback.compare(flow, route, dest, resume=True)["winner"], "gentle")

    def test_stop_while_a_fork_is_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            save = feedback.Flow.save_graph
            for name in ("fixed", "gentle"):
                for stop, status in ((KeyboardInterrupt, "interrupted"), (RuntimeError, "running")):
                    dest = root / f"{name}-{status}"

                    def before_graph(branch):
                        if Path(branch.workdir).name == name:
                            raise stop("stop")
                        save(branch)

                    with self.subTest(name=name, status=status), operations:
                        with patch.object(feedback.Flow, "save_graph", before_graph), self.assertRaises(stop):
                            feedback.compare(flow, route, dest)
                        self.assertTrue((dest / name).is_dir())
                        self.assertFalse((dest / name / "graph.json").exists())
                        partial = json.loads((dest / "comparison.json").read_text())
                        self.assertEqual((partial["status"], partial["trials"][-1]["status"]), (status, status))
                        self.assertEqual(feedback.compare(flow, route, dest, resume=True)["winner"], "gentle")

    def test_resume_stops_and_validation(self):
        import fcntl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            dest = root / "comparison"
            report = dest / "comparison.json"

            def resume(**kw):
                return feedback.compare(flow, route, dest, resume=True, **kw)

            with operations:
                with self.assertRaisesRegex(ValueError, "comparison.json"):
                    resume()
                self.assertFalse(dest.exists())
                # Stop between writing the fork's borrowed prefix and running placement.
                for i, (stop, status) in enumerate(((feedback.StepCancelled, "cancelled"),
                                                    (KeyboardInterrupt, "interrupted"))):
                    with patch.object(feedback, "_replay", side_effect=stop("stop")), self.assertRaises(stop):
                        feedback.compare(flow, route, dest, resume=bool(i))
                    partial = json.loads(report.read_text())
                    self.assertEqual((partial["status"], partial["trials"][0]["status"]), (status, status))
                    self.assertIsNone(partial["winner"])
                snapshot = report.read_bytes()
                with (dest / ".comparison.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    with self.assertRaisesRegex(ValueError, "active comparison"):
                        resume()
                for change in ({"limit": 2}, {"density": 60}, {"max_trials": 1}):
                    with self.assertRaisesRegex(ValueError, "comparison plan"):
                        resume(**change)
                with patch.dict(route.params, max_antenna=1), self.assertRaisesRegex(ValueError, "parameters"):
                    resume()
                self.assertEqual(report.read_bytes(), snapshot)
                partial["trials"][0]["status"] = "completed"
                report.write_text(json.dumps(partial))
                with self.assertRaisesRegex(ValueError, "changed comparison.json"):
                    resume()
                report.write_bytes(snapshot)
                self.assertEqual(resume()["winner"], "gentle")

                # Revalidate completed work even when there are no more trials to run.
                snapshot = report.read_bytes()
                graph = dest / "fixed" / "graph.json"
                original = graph.read_bytes()
                graph.write_bytes(original + b" ")
                with self.assertRaisesRegex(ValueError, "changed comparison graph"):
                    resume()
                graph.write_bytes(original)
                Path(json.loads(original)["attempts"][-1]["checkpoint"]).write_text("corrupt")
                with self.assertRaisesRegex(ValueError, "files differ"):
                    resume()
                self.assertEqual(report.read_bytes(), snapshot)

    def test_stop_before_first_comparison_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            source = root / "source" / "graph.json"
            before = source.read_bytes()
            with operations:
                for i, (stop, target) in enumerate(((KeyboardInterrupt, feedback), (OSError, Path))):
                    dest = root / f"stopped-{i}"
                    # Lose the first write, or lose publication after the write succeeded.
                    method = "write_snapshot" if target is feedback else "rename"
                    with patch.object(target, method, side_effect=stop("stop")), \
                            patch.object(flow, "fork", side_effect=AssertionError("early trial")), \
                            self.assertRaises(stop):
                        feedback.compare(flow, route, dest)
                    self.assertFalse(dest.exists())
                    with self.assertRaisesRegex(FileExistsError, "resume=True"):
                        feedback.compare(flow, route, dest)
                    stage, = root.glob(".sipath-start-*")
                    # A killed writer may leave an unpublished file. Refuse unrelated files.
                    (stage / (feedback.SNAPSHOT_TEMP_PREFIX + "partial")).write_bytes(b"{")
                    foreign = stage / "tmp-data"
                    foreign.write_text("preserve me")
                    with self.assertRaisesRegex(ValueError, "unexpected file"):
                        feedback.compare(flow, route, dest, resume=True)
                    self.assertEqual(foreign.read_text(), "preserve me")
                    foreign.unlink()
                    with self.assertRaisesRegex(ValueError, "comparison.json"):
                        feedback.compare(flow, route, dest, density=60, resume=True)
                    result = feedback.compare(flow, route, dest, resume=True)
                    self.assertEqual(result["winner"], "gentle")
                    self.assertEqual(result, feedback.compare(flow, route, dest, resume=True))
                    self.assertFalse(list(root.glob(".sipath-start-*")))
                    self.assertFalse(list(dest.glob(feedback.SNAPSHOT_TEMP_PREFIX + "*")))
                self.assertEqual(source.read_bytes(), before)

    def test_startup_lock_and_missing_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            dest = root / "comparison"
            write = feedback.write_snapshot

            def concurrent(path, report):
                # The same lock protects the staging directory and the published comparison.
                with self.assertRaisesRegex(ValueError, "active comparison"):
                    feedback.compare(flow, route, dest, resume=True)
                write(path, report)

            with operations:
                with patch.object(feedback, "write_snapshot", concurrent):
                    result = feedback.compare(flow, route, dest, max_trials=3)
                self.assertEqual(result["winner"], "gentle")
                (dest / "comparison.json").unlink()
                empty = root / "unrelated"
                empty.mkdir()
                for folder in (dest, empty):
                    with self.assertRaisesRegex(ValueError, "comparison.json"):
                        feedback.compare(flow, route, folder, resume=True)
                    with self.assertRaises(FileExistsError):
                        feedback.compare(flow, route, folder)
                self.assertTrue((dest / "fixed" / "graph.json").is_file())
                self.assertFalse(list(empty.iterdir()))

    def test_resume_after_process_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow, route, operations = self._example(root)
            self.addCleanup(flow.close)
            dest = root / "comparison"
            report = dest / "comparison.json"
            with operations:
                # An unhandled crash before fork creation leaves the last atomic snapshot.
                with patch.object(flow, "fork", side_effect=RuntimeError("crash")), self.assertRaises(RuntimeError):
                    feedback.compare(flow, route, dest)
                self.assertEqual(json.loads(report.read_text())["status"], "running")
                # Reload the source and simulate another exit with a child graph on disk.
                flow.close()
                reopened = feedback.Flow(flow.design, flow.pdk, flow.workdir, flow.session_factory,
                                         validate_inputs=False, resume=True)
                self.addCleanup(reopened.close)
                with patch.object(feedback, "_trial", side_effect=RuntimeError("crash")), self.assertRaises(
                        RuntimeError):
                    feedback.compare(reopened, reopened.head, dest, resume=True)
                graph = dest / "fixed" / "graph.json"
                original = graph.read_bytes()
                snapshot = report.read_bytes()
                for change, message in (
                        (lambda g: g["provenance"]["forked_from"].update(attempt="another.0"), "interrupted fork"),
                        (lambda g: g["inputs"].update(digest="other"), "interrupted fork"),
                        (lambda g: g["attempts"][-1].update(fingerprint="other"), "invalid placement parent")):
                    other = json.loads(original)
                    change(other)
                    graph.write_text(json.dumps(other))
                    with self.assertRaisesRegex(ValueError, message):
                        feedback.compare(reopened, reopened.head, dest, resume=True)
                    self.assertEqual(report.read_bytes(), snapshot)
                graph.write_bytes(original)
                (dest / "fixed").rename(root / "elsewhere")
                (dest / "fixed").symlink_to(root / "elsewhere")
                with self.assertRaisesRegex(ValueError, "unexpected link"):
                    feedback.compare(reopened, reopened.head, dest, resume=True)
                (dest / "fixed").unlink()
                (root / "elsewhere").rename(dest / "fixed")
                graph.write_bytes(original)
                # A fork that has run a step is never replaced, even without its graph.
                (dest / "fixed" / "place").mkdir()
                graph.unlink()
                with self.assertRaisesRegex(ValueError, "missing interrupted"):
                    feedback.compare(reopened, reopened.head, dest, resume=True)
                self.assertEqual(report.read_bytes(), snapshot)
                (dest / "fixed" / "place").rmdir()
                graph.write_bytes(original)
                self.assertEqual(feedback.compare(reopened, reopened.head, dest, resume=True)["winner"], "gentle")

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
