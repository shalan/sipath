import unittest

from sipath import params, signoff
from sipath.corner_policy import compare, resolve_policy
from sipath.pdk import Corner, Pdk


class CornerPolicy(unittest.TestCase):
    def test_attempt_views(self):
        from sipath.tests.common import sky130hd
        pdk = sky130hd("/p")
        names = [f"c{i}" for i in range(9)]
        pdk.corners = [Corner(n, n+".lib", n+".rules") for n in names]
        pdk.optimize_corners = names[:3]
        for stage, selected in [("place", names[:1]), ("cts", names), ("route_digital", names)]:
            args = params.resolve(stage, {"analysis_corners": selected}, pdk)
            view = pdk.for_analysis(args["analysis_corners"])
            self.assertEqual([c.name for c in view.analysis_corners()], selected)
            self.assertEqual(len(view.signoff_corners()), 9)
            self.assertEqual(len(pdk.analysis_corners()), 3)
        for bad in ([], ["oops"], ["c1", "c1"]):
            with self.assertRaises(ValueError):
                params.resolve("place", {"analysis_corners": bad}, pdk)

    def test_comparison_does_not_relax_native_verdict(self):
        st = dict(expected_corners=["ss", "tt"], drv_scope="core", drv_slew=2, drv_clean=False,
                  drv_cap=0, drv_fanout=0, spef_corners={"ss": "ss.spef", "tt": "tt.spef"},
                  corners={n: dict(wns=0.2, whs=0.1) for n in ("tt", "ss")},
                  drv_by_corner={n: dict(drv_slew=2 if n == "ss" else 0, drv_cap=0, drv_fanout=0)
                                 for n in ("tt", "ss")})
        policy = {"setup": ["t*"], "slew": []}
        result = st["policy_comparison"] = compare(policy, st)
        self.assertTrue(result["policy_clean"])
        self.assertEqual(result["warnings"], [{"corner": "ss", "check": "slew", "value": 2}])
        self.assertTrue(signoff.sta_failures(st, ["drv"]))
        self.assertFalse(compare({}, st)["policy_clean"])
        del st["spef_corners"]["ss"]
        result = st["policy_comparison"] = compare(policy, st)
        self.assertFalse(result["policy_clean"])
        self.assertTrue(signoff.sta_failures(st, ["setup"]))
        with self.assertRaises(ValueError):
            resolve_policy({"slew": ["bad*"]}, ["tt"])
        with self.assertRaises(ValueError):
            params.check("signoff", {"timing_policy": {"cap": [""]}})

    def test_bad_defaults_cannot_erase_other_checks(self):
        from types import SimpleNamespace
        from sipath import scheduler
        from sipath.tests.common import sky130hd
        p = sky130hd("/p")
        name = p.signoff_corners()[0].name
        d = SimpleNamespace(step_defaults=dict(
            place=dict(analysis_corners=["typo"], density=0.42),
            signoff=dict(timing_policy=dict(slew=["not_a_view"]), drv_scope="all", checks=["magic_drc"])))
        for stage in ("place", "signoff"):
            with self.assertRaises(ValueError):
                scheduler.resolve_step_params(None, stage, {}, p, d)
        with self.assertRaises(ValueError):
            params.resolve_defaults(p, d)
        d.step_defaults["place"]["analysis_corners"] = [name]
        d.step_defaults["signoff"]["timing_policy"]["slew"] = ["*"]
        params.resolve_defaults(p, d)
        self.assertEqual(scheduler.resolve_step_params(None, "signoff", {}, p, d)["checks"], ["magic_drc"])
        self.assertEqual(scheduler.resolve_step_params(None, "place", {}, p, d)["density"], 0.42)
        self.assertEqual(scheduler.resolve_step_params(None, "custom", {"unknown": 1}, p, d), {"unknown": 1})

    def test_no_mixed_view_scores(self):
        from sipath import scheduler
        profiles = [{"analysis_corners": ["fast"]}, {"analysis_corners": ["slow"]}]
        with self.assertRaisesRegex(ValueError, "same analysis_corners"):
            scheduler.chain_problems(set(), [("place", lambda ctx: None, profiles)])
        scheduler.comparable_views("place", [profiles[0], profiles[0]])

    def test_advisory_visible_without_changing_verdict(self):
        from unittest.mock import patch
        from sipath import verdict
        notes = []
        report = dict(checks=[], failures=[], required=[], timing=dict(
            policy_comparison=dict(policy_clean=False, scope="all", failures=[{}], warnings=[{}])))
        with patch.object(verdict, "signoff_evidence", return_value=report):
            verdict._signoff(dict(id="timing.0"), {}, notes)
        line = verdict.line(dict(execution="completed", verification="passed", checks={}, notes=notes, omitted=[]))
        self.assertIn("Advisory timing policy", line)
        self.assertIn("1 failures", line)
        self.assertIn("PASSED", line)

    def test_null_defaults_and_explore_override(self):
        from types import SimpleNamespace
        from sipath import scheduler
        from sipath.tests.common import sky130hd
        p = sky130hd("/p")
        p.corners = [Corner(n, n+".lib", n+".rules") for n in ("tt", "ss", "ff")]
        p.step_defaults = {"place": {"density": 0.42}, "cts": None}
        d = SimpleNamespace(step_defaults={"place": None, "cts": {"analysis_corners": ["ss", "ff"]},
                                           "signoff": {"drv_scope": "all"}})
        params.check_defaults("design", d.step_defaults)
        self.assertEqual(params.resolve("place", {}, p, d)["density"], 0.42)
        self.assertEqual(params.resolve("signoff", {}, p, d)["drv_scope"], "all")
        fast = p.for_exploration()
        self.assertEqual(params.resolve("cts", {}, fast, d)["analysis_corners"], ["tt"])
        self.assertEqual(params.resolve("cts", {"analysis_corners": ["ff"]}, fast, d)["analysis_corners"], ["tt"])
        self.assertEqual(params.resolve("cts", {}, p, d)["analysis_corners"], ["ss", "ff"])
        self.assertEqual(len(fast.signoff_corners()), 3)
        alias = SimpleNamespace(declared_as="cts")
        with self.assertRaisesRegex(ValueError, r"step build_tree \(cts\).*analysis_corners"):
            scheduler.resolve_step_params(alias, "build_tree", {"analysis_corners": ["bogus"]}, fast, d)

    def test_cli_run_diagnoses_invalid_variant(self):
        import contextlib
        import io
        import tempfile
        from unittest.mock import patch
        from sipath.__main__ import main
        with tempfile.TemporaryDirectory() as root, patch("sipath.designfile.run",
                side_effect=ValueError("step place: analysis_corners: bad selector")):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(main(["run", "gcd8", root + "/out"]), 1)
            self.assertIn("step place: analysis_corners", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())

    def test_refused_resume_keeps_budget_verdict(self):
        import contextlib
        import io
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from sipath.__main__ import main
        from sipath.scheduler import MissingPrerequisite

        with tempfile.TemporaryDirectory() as root, patch("sipath.designfile.run",
                side_effect=MissingPrerequisite("place needs power_grid")):
            graph = Path(root, "graph.json")
            graph.write_text(json.dumps(dict(steps={"place": {"selected": None}},
                attempts=[dict(step="place", id="place.0", status="budget", outputs={}, metrics={})])))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["run", "gcd8", root, "--resume"]), 3)
            for text in ("MissingPrerequisite: place needs power_grid", str(graph), "execution budget"):
                self.assertIn(text, out.getvalue())

    def test_fresh_refusal_preserves_old_graph_but_never_reports_it(self):
        import contextlib
        import io
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from sipath.__main__ import main
        from sipath.scheduler import BudgetExceeded, MissingPrerequisite

        with tempfile.TemporaryDirectory() as root:
            graph = Path(root, "graph.json")
            budget = json.dumps(dict(steps={"place": {"selected": None}},
                attempts=[dict(step="place", id="place.0", status="budget", outputs={}, metrics={})]))
            for previous in (budget, "invalid old graph"):
                graph.write_text(previous)
                for cmd, args in [("run", []), ("harden", ["out"])]:
                    out = io.StringIO()
                    with (patch("sipath.designfile." + cmd, side_effect=MissingPrerequisite("place needs power_grid")),
                          contextlib.redirect_stdout(out)):
                        self.assertEqual(main([cmd, "gcd8", *args, root, "--fresh"]), 1)
                    self.assertIn("place needs power_grid", out.getvalue())
                    self.assertNotIn("graph:", out.getvalue())
                    self.assertNotIn("execution budget", out.getvalue())
                    self.assertEqual(graph.read_text(), previous)

            def stop(*args, **kwargs):
                tmp = graph.with_suffix(".tmp")
                tmp.write_text(budget)
                tmp.replace(graph)
                raise BudgetExceeded("new budget")

            graph.write_text(budget)
            out = io.StringIO()
            with patch("sipath.designfile.run", stop), contextlib.redirect_stdout(out):
                self.assertEqual(main(["run", "gcd8", root, "--fresh"]), 3)
            self.assertIn("execution budget", out.getvalue())

    def test_explore_reports_only_retained_view_selections(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from sipath import designfile, scheduler
        from sipath.design import Design
        from sipath.tests.common import sky130hd

        pdk = sky130hd("/p")
        pdk.corners = [Corner(n, n+".lib", n+".rules") for n in ("tt", "ss", "ff")]
        d = Design("top", "top", "n.v", "c.sdc", "macro", pdk=pdk)
        selected = {"analysis_corners": ["ss"]}
        stage = dict(step="placement", fn="place")
        spec = [stage, dict(step="route_repair", variants=[selected])]
        fast = pdk.for_exploration()
        flow = SimpleNamespace(root_capabilities=set(), pdk=fast,
            _resolve=lambda fn, name, v: scheduler.resolve_step_params(fn, name, v, fast, d))

        def check(expected):
            plan = designfile.plan(d, flow_steps=spec, explore=True)
            self.assertEqual(plan["notes"].count(designfile.EXPLORE_VIEWS), expected)
            with (patch.object(designfile, "build", return_value=flow),
                  patch.object(designfile, "chain_problems", return_value=[]),
                  patch.object(designfile, "run_items"), patch.object(designfile.log, "warning") as warning):
                designfile.run(d, "unused", runner=object(), flow_steps=spec, explore=True)
            self.assertEqual(sum(designfile.EXPLORE_VIEWS in args for args, _ in warning.call_args_list), expected)

        check(0)  # only the dropped step selects corners
        stage["variants"] = [dict(selected), dict(selected)]
        check(1)
        stage.pop("variants")
        d.step_defaults = {"place": selected}
        check(1)
        d.step_defaults = {"place": None}
        pdk.step_defaults = fast.step_defaults = {"place": selected}
        check(1)
