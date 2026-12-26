"""Evidence and proposals from a tuning study: what the rules see, what a proposal may change, and the log."""
import contextlib
import copy
import io
import json
from pathlib import Path
import random
import re
import shlex
import shutil
import tempfile
import unittest
from unittest import mock

from sipath import designfile, fingerprint, refine, tune, tune_goals, tune_space
from sipath.__main__ import main
from sipath.mcp_server import Server

DESIGN = Path(__file__).parents[1] / "examples" / "gcd8.yaml"
DENSITY, ITERS, WNS, WHS = "place.density", "route_digital.iters", "signoff.wns", "signoff.whs"


class Study(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "a study"

    def study(self, rows, space, *, status="completed", inputs=None, **spec):
        """``rows``: (params, wns or a failure reason, more metrics). The tuner's own code decides the results."""
        spec = {"max_trials": len(rows), "space": space, "objectives": {WNS: "max"}, **spec}
        goals, trials = tune_goals.parse(spec, ["place", "extract", "signoff"]), []
        for i, (params, result, *more) in enumerate(rows, 1):
            row = dict(id=i, directory=f"trial-{i:04d}", params=params)
            wd = self.root / row["directory"]
            attempt = lambda step, **kw: dict(dict(
                id=f"{step}.0", step=step, operation=step, status="selected", parent=None, params={}, outputs={},
                metrics={}, error=None, dir=str(wd / step / "0")), **kw)
            place = attempt("place", metrics=dict(wns=1.5, whs=0.1, tns=0, parasitics="placement", grt_overflow=0))
            if isinstance(result, str):
                last = attempt("route_digital", status="failed", parent="place.0", metrics={"drc": 7}, error=result)
                row.update(status="failed", reason=f"step route_digital: {result}", **(more[0] if more else {}))
                (wd / "route_digital" / "0").mkdir(parents=True)
                (wd / "route_digital" / "0" / "drc.rpt").write_text("violation")
                (wd / "route_digital" / "0" / "congestion.rpt").touch()  # nothing to read there
            else:
                metrics = {WNS: result, **(more[0] if more else {})}
                last = attempt("signoff", parent="place.0", metrics=dict(sta_wns_ss=result, wns=9, parasitics="rcx"))
                row = tune_goals.assess(dict(row, metrics=metrics), goals)
            wd.mkdir(parents=True, exist_ok=True)
            head = "place.0" if isinstance(result, str) else "signoff.0"
            (wd / "graph.json").write_text(json.dumps(dict(attempts=[place, last], head=head, steps={},
                                                           inputs=dict(files=inputs or {}))))
            trials.append(row)
        doc = dict(campaign=dict(design=str(DESIGN), spec=spec, axes=list(space), priorities=list(goals.directions)),
                   trials=trials, status=status, backend=dict(name=spec.get("backend", "grid"), version=None))
        doc["design_digest"] = fingerprint.digest(designfile.read_file(str(DESIGN)))
        if status == "completed":
            doc.update(tune_goals.select(trials, goals))
            doc["completion"] = tune.completion(doc)
        (self.root / "tuning.json").write_text(json.dumps(doc))
        return doc

    def densities(self, *slacks, values=(0.5, 0.6, 0.7), **kw):
        return self.study([({DENSITY: v}, w) for v, w in zip(values, slacks)], {DENSITY: list(values)}, **kw)

    def proposal(self, values=[0.6, 0.65], **change):
        study = json.loads((self.root / "tuning.json").read_text())
        return dict(schema=refine.SCHEMA, study=tune.completion(study)["digest"], author="tester", changes=[
            dict(dict(axis=DENSITY, values=values, reason="slack peaks here", evidence=["trial-0002/signoff.0"]),
                 **change)])

    def log(self):
        path = self.root / "refine" / "decisions.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

    def changed(self):
        d = refine.diagnose(self.root)
        return {c["axis"]: c["values"] for c in (d["proposal"] or {"changes": []})["changes"]}, d


class Evidence(Study):
    def test_timing_routing_and_failures_name_their_attempts(self):
        self.study([({DENSITY: 0.5}, 0.3), ({DENSITY: 0.6}, f"RuntimeError: 7 DRC violations in {self.root}/x | <b>")],
                   {DENSITY: [0.5, 0.6]})
        d = refine.diagnose(self.root)
        good, bad = d["trials"]
        self.assertEqual([(t["attempt"], t["basis"], t["wns"]) for t in good["timing"]],
                         [("trial-0001/place.0", "placement estimate", 1.5), ("trial-0001/signoff.0", "signoff", 0.3)])
        self.assertEqual(good["routing"], [{"attempt": "trial-0001/place.0", "grt_overflow": 0}])
        self.assertEqual((bad["failures"][0]["attempt"], bad["failures"][0]["drc"], bad["failures"][0]["files"]),
                         ("trial-0002/route_digital.0", 7, ["trial-0002/route_digital/0/drc.rpt"]))
        self.assertNotIn(str(self.root), json.dumps(d))  # evidence can be handed on without local paths
        self.assertNotIn(str(DESIGN.parent), json.dumps(d))
        text = refine.markdown(d)
        self.assertIn("(../trial-0002/route_digital/0/drc.rpt)", text)
        self.assertIn("x \\| &lt;b>", text)
        axes = {t["axis"]: t for t in d["tunable"]}
        self.assertEqual((axes[DENSITY]["type"], axes[ITERS]["type"]), ("float", "int"))
        self.assertNotIn("route_digital.max_drc", axes)  # a verification limit is not offered

    def test_every_link_leads_to_a_file(self):
        self.study([({DENSITY: 0.5}, 0.3), ({DENSITY: 0.6}, "RuntimeError: broken"), ({DENSITY: 0.7}, 0.1)], {DENSITY: [0.5, 0.6, 0.7]})
        for n, steps in ((1, ("place", "signoff")), (2, ("place",)), (3, ("signoff",))):
            for step in steps:
                (self.root / f"trial-000{n}" / step / "0").mkdir(parents=True)
        path = self.root / "trial-0003" / "graph.json"  # its placement came from the first trial
        graph = json.loads(path.read_text())
        graph["attempts"][0]["dir"] = str(self.root / "trial-0001" / "place" / "0")
        path.write_text(json.dumps(graph))
        refine.write(self.root)
        text = (self.root / "refine" / "diagnosis.md").read_text()
        links = re.findall(r"\[([^]]+)\]\(([^)]+)\)", text)
        self.assertEqual(dict(links)["trial-0003/place.0"], "../trial-0001/place/0")
        self.assertGreater(len(links), 12)
        for _, target in links:
            self.assertTrue((self.root / "refine" / target).exists(), target)

    def test_an_estimate_after_extraction_is_left_out(self):
        self.densities(0.1, 0.3, 0.2)
        path = self.root / "trial-0002" / "graph.json"
        graph = json.loads(path.read_text())
        place, signoff = graph["attempts"]
        step = lambda name, parent, wns, basis: dict(place, id=f"{name}.0", step=name, parent=parent,
                                                     metrics=dict(wns=wns, parasitics=basis))
        graph["attempts"] = [place, step("route_digital", "place.0", 0.4, "rcx"), step("fill", "route_digital.0", 1.2, "placement"),
                             step("extract", "fill.0", 0.3, "rcx"), dict(signoff, parent="extract.0")]
        path.write_text(json.dumps(graph))
        self.assertEqual([(t["attempt"][11:], t["basis"], t["wns"]) for t in refine.diagnose(self.root)["trials"][1]["timing"]],
                         [("place.0", "placement estimate", 1.5), ("route_digital.0", "extracted", 0.4),
                          ("extract.0", "extracted", 0.3), ("signoff.0", "signoff", 0.3)])

    def test_a_repeated_trial_counts_once(self):
        doc = self.densities(0.3, 0.1, 0.2, backend="random", max_trials=4)
        again = dict(doc["trials"][0], id=4, reused_from=1)
        doc["trials"].append(again)
        for winner in (1, 4):
            doc["winner"] = winner
            doc["completion"] = tune.completion(doc)
            (self.root / "tuning.json").write_text(json.dumps(doc))
            changes, d = self.changed()
            self.assertEqual(changes, {DENSITY: [0.4, 0.5, 0.55]})
            self.assertEqual((d["trials"][3]["same_as"], "timing" in d["trials"][3]), (1, False))
            self.assertIn("trial 1 has", d["findings"][-1]["text"])
            self.assertEqual(len(d["findings"][-1]["evidence"]), 3)
            self.assertIn("same run as trial 1", refine.markdown(d))

    def test_every_study_state_can_be_read(self):
        for status in ("cancelled", "error", "running"):
            with self.subTest(status=status):
                doc = self.densities(0.1, 0.2, 0.3, status=status)
                doc["trials"].append(dict(id=4, directory="trial-0004", params={DENSITY: 0.8}, status="pending"))
                (self.root / "tuning.json").write_text(json.dumps(doc))
                paths = refine.write(self.root)
                self.assertEqual([Path(p).name for p in paths], ["diagnosis.md", "diagnosis.json"])
                with self.assertRaisesRegex(ValueError, "resume"):
                    refine.check(self.root, self.proposal())
                shutil.rmtree(self.root)

    def test_a_shortened_study_is_refused(self):
        doc = self.densities(0.1, 0.2, 0.3)
        doc["trials"].pop()
        (self.root / "tuning.json").write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "completion record"):
            refine.diagnose(self.root)

    def test_completion_records_are_read_as_the_exporter_reads_them(self):
        doc = self.densities(0.1, 0.3, 0.2)
        path, study = self.root / "tuning.json", doc["completion"]["digest"]
        noted = dict(doc["completion"], note="a later release")
        for change in (dict(completion_version=1), dict(completion=noted), dict(completion=noted, completion_version=1)):
            path.write_text(json.dumps(dict(doc, **change)))
            self.assertEqual(refine.diagnose(self.root)["study"], study)
            refine.check(self.root, self.proposal())
        path.write_text(json.dumps(dict(doc, completion_version=2)))
        with self.assertRaisesRegex(ValueError, "unsupported tuning completion record version 2"):
            refine.diagnose(self.root)


class Rules(Study):
    def test_search_around_the_best_value(self):
        for slacks, want in (((0.1, 0.3, 0.2), [0.55, 0.6, 0.65]), ((0.3, 0.2, 0.1), [0.4, 0.5, 0.55]),
                             ((0.1, 0.2, 0.3), [0.65, 0.7, 0.8])):
            with self.subTest(slacks=slacks):
                self.densities(*slacks)
                self.assertEqual(self.changed()[0], {DENSITY: want})
                shutil.rmtree(self.root)
        self.densities(0.1, 0.2, values=(0.9, 1.0))  # the parameter's own limit
        self.assertEqual(self.changed()[0], {DENSITY: [0.95, 1.0]})

    def test_a_value_that_always_fails_is_dropped_and_explains_its_failures(self):
        rows = [({DENSITY: d, ITERS: i}, "RuntimeError: 9 DRC violations" if i == 2 else w)
                for d, w in ((0.5, 0.1), (0.6, 0.3), (0.7, 0.2)) for i in (2, 64)]
        self.study(rows, {DENSITY: [0.5, 0.6, 0.7], ITERS: [2, 64]})
        changes, d = self.changed()
        self.assertEqual(changes, {ITERS: [64], DENSITY: [0.55, 0.6, 0.65]})
        first = d["proposal"]["changes"][0]
        self.assertEqual(first["evidence"], [f"trial-000{n}/route_digital.0" for n in (1, 3, 5)])
        self.assertIn("9 DRC violations", first["reason"])

    def test_one_failure_with_two_explanations_changes_nothing(self):
        self.study([({DENSITY: 0.5, ITERS: 64}, 0.1), ({DENSITY: 0.7, ITERS: 2}, "RuntimeError: 9 DRC violations")],
                   {DENSITY: [0.5, 0.7], ITERS: [2, 64]}, backend="random")
        self.assertEqual(self.changed()[0], {})  # nothing worked with a second value of either axis
        self.assertFalse(any("Every trial" in f["text"] for f in self.changed()[1]["findings"]))

    def test_no_proposal_for_points_already_tried(self):
        self.study([({ITERS: 2}, "RuntimeError: 9 DRC violations"), ({ITERS: 64}, 0.1)], {ITERS: [2, 64]})
        changes, d = self.changed()
        self.assertEqual(changes, {})
        self.assertIn("Every trial with route_digital.iters 2", d["findings"][0]["text"])
        self.assertIn("already tried", d["no_proposal"])
        self.assertEqual([Path(p).name for p in refine.write(self.root)], ["diagnosis.md", "diagnosis.json"])

    def test_running_out_of_budget_does_not_condemn_a_value(self):
        self.study([({DENSITY: 0.5}, 0.2), ({DENSITY: 0.6}, 0.1), ({DENSITY: 0.7}, "BudgetExceeded", {"execution": "budget"})],
                   {DENSITY: [0.5, 0.6, 0.7]})
        findings = " ".join(f["text"] for f in self.changed()[1]["findings"])
        self.assertIn("Trial 3 ran out", findings)
        self.assertNotIn("Every trial", findings)

    def test_a_sampled_range_keeps_the_half_around_the_best(self):
        for space, values, want in (
                (dict(low=0.4, high=0.8), (0.5312, 0.6031, 0.77), dict(low=0.503, high=0.703)),
                (dict(low=0.6, high=1.0), (0.7, 0.98, 0.65), dict(low=0.88, high=1.0)),  # the parameter's limit
                (dict(low=0.05, high=0.45), (0.06, 0.1, 0.4), dict(low=0.05, high=0.16)),
                (dict(low=0.4, high=0.8, step=0.05), (0.5, 0.6, 0.75), dict(low=0.5, high=0.7, step=0.05)),
                (dict(low=0.5, high=0.7, step=0.1), (0.5, 0.6, 0.7), [0.55, 0.6, 0.65])):  # a grid tried in full
            with self.subTest(space=space):
                slacks = (0.3, 0.1, 0.2) if values[0] == 0.06 else (0.1, 0.3, 0.2)
                self.study([({DENSITY: v}, w) for v, w in zip(values, slacks)], {DENSITY: space}, backend="random")
                self.assertEqual(self.changed()[0], {DENSITY: want})
                shutil.rmtree(self.root)
        self.study([({ITERS: 1}, 0.3), ({ITERS: 5}, 0.1)], {ITERS: dict(low=1, high=9)}, backend="random")
        self.assertEqual(self.changed()[0], {ITERS: dict(low=1, high=3, step=1)})
        shutil.rmtree(self.root)
        self.study([({DENSITY: 0.5}, 0.1), ({DENSITY: 0.6}, 0.3), ({DENSITY: 0.71}, "RuntimeError: broken")],
                   {DENSITY: dict(low=0.4, high=0.8)}, backend="random")
        changes, d = self.changed()  # one failed sample does not remove a value from a range
        self.assertEqual(changes, {DENSITY: dict(low=0.5, high=0.7)})
        self.assertFalse(any("Every trial" in f["text"] for f in d["findings"]))

    def test_an_axis_without_effect_is_fixed(self):
        self.study([({DENSITY: d, "place.timing_driven": t}, w) for d, w in ((0.5, 0.1), (0.6, 0.2)) for t in (True, False)],
                   {DENSITY: [0.5, 0.6], "place.timing_driven": [True, False]})
        self.assertEqual(self.changed()[0]["place.timing_driven"], [True])
        path = self.root / "tuning.json"
        doc = json.loads(path.read_text())
        doc["trials"].append(dict(doc["trials"][0], id=5, reused_from=1))
        doc["campaign"]["spec"]["max_trials"] = 5
        doc["completion"] = tune.completion(doc)
        path.write_text(json.dumps(doc))
        self.assertIn("place.timing_driven changed no measured objective or constraint (trials 1, 2, 3, 4).",
                      [f["text"] for f in self.changed()[1]["findings"]])  # not the repeated one

    def test_no_qualified_trial(self):
        self.densities(-0.1, -0.2, -0.3, constraints={WNS: {"min": 0}})
        changes, d = self.changed()
        self.assertEqual(changes, {DENSITY: [0.4, 0.5, 0.55]})
        self.assertIn("Trial 1 came closest", d["findings"][0]["text"])
        shutil.rmtree(self.root)
        self.densities(-0.1, -0.2, -0.3, constraints={WNS: {"min": 5}})  # far beyond what the axis moves
        changes, d = self.changed()
        self.assertEqual(changes, {})
        self.assertIn("unlikely to close the gap", d["findings"][0]["text"])
        shutil.rmtree(self.root)
        rows = [({DENSITY: v}, w, {WHS: h}) for v, w, h in ((0.5, -0.1, 0.2), (0.6, -0.2, -0.1))]  # one trial breaks both
        self.study(rows, {DENSITY: [0.5, 0.6]}, constraints={WNS: {"min": 0}, WHS: {"min": 0}})
        changes, d = self.changed()
        self.assertEqual((changes, d["findings"][0]["text"]), ({}, "No trial qualified."))

    def test_the_rules_propose_only_what_validation_accepts(self):
        r, accepted = random.Random(4), 0
        for _ in range(60):
            space = {DENSITY: sorted(r.sample([0.3, 0.45, 0.5, 0.62, 0.7, 0.85, 1.0], r.randint(1, 4)))}
            if r.random() < 0.6:
                space[ITERS] = sorted(r.sample([1, 2, 3, 8, 64], r.randint(1, 3)))
            if r.random() < 0.4:
                space["synth.abc"] = ["speed", "area"]
            axes = {k: tune_space.Axis("categorical", tuple(v)) for k, v in space.items()}
            rows = [(p, "RuntimeError: broken" if r.random() < 0.3 else r.choice([-0.2, 0.1, 0.4]), {WHS: r.choice([-1, 1])})
                    for p in tune_space.grid(axes)]
            bounds = {"constraints": {WHS: {"min": 0}}} if r.random() < 0.5 else {}
            doc = self.study(rows, space, **bounds)
            d = refine.diagnose(self.root)
            if d["proposal"]:
                result = refine.check(self.root, d["proposal"])
                accepted += 1
                same = {k: v for k, v in result["spec"].items() if k not in ("space", "initial_trials")}
                self.assertEqual(same, {k: v for k, v in doc["campaign"]["spec"].items() if k != "space"})
                self.assertEqual(result["spec"]["space"].keys(), space.keys())
            shutil.rmtree(self.root)
        self.assertGreater(accepted, 20)


class Proposals(Study):
    def test_invalid_and_unsupported_proposals(self):
        self.densities(0.1, 0.3, 0.2)
        good = self.proposal()
        self.assertEqual(refine.check(self.root, good)["new_points"], 1)
        change = good["changes"][0]
        cases = [
            (dict(good, constraints={WNS: {"min": -5}}), "cannot set objectives, constraints, the budget"),
            (dict(good, max_trials=500), "cannot set"),
            ({k: v for k, v in good.items() if k != "author"}, "exactly the fields"),
            (dict(good, schema="sipath.refinement/v2"), "expected sipath.refinement/v1"),
            (dict(good, study="0" * 16), "another study"),
            (dict(good, author="a\nb"), "printable"), (dict(good, changes=[]), "at least one change"),
            (dict(good, changes=[change, change]), "named once"), ([good], "exactly the fields")]
        cases += [(self.proposal(**kw), why) for kw, why in (
            (dict(axis="signoff.checks"), "not a tunable"), (dict(axis="route_digital.max_drc"), "not a tunable"),
            (dict(axis="nothing.density"), "unknown flow step"), (dict(axis=["place"]), "expected an axis"),
            (dict(values=[0.5, 7.0]), "above the maximum"), (dict(values=[]), "empty"), (dict(values=["dense"]), "expected float"),
            (dict(values=[0.6, None]), "finite"), (dict(values=dict(low=0.5, high=0.7)), "needs a step"),
            (dict(values=[0.7, 0.6, 0.5]), "does not change"), (dict(values=[0.5, 0.6]), "already tried"),
            (dict(reason=" "), "reason"), (dict(reason="x" * 1001), "reason"), (dict(evidence=[]), "at least one attempt"),
            (dict(evidence=["trial-0009/place.0"]), "no such attempt"), (dict(evidence=["trial-0001/cts.0"]), "no such attempt"),
            (dict(evidence="trial-0001/place.0"), "at least one attempt"), (dict(confidence=0.9), "exactly the fields"))]
        for doc, why in cases:
            with self.subTest(why=why, doc=str(doc)[:80]), self.assertRaisesRegex(ValueError, why):
                refine.decide(self.root, doc, "accepted", out=self.root / "next.yaml")
        self.assertFalse((self.root / "next.yaml").exists())
        self.assertEqual({e["decision"] for e in self.log()}, {"invalid"})
        self.assertEqual(len(self.log()), len(cases))  # each with its reason
        self.assertTrue(all(e["reason"] for e in self.log()))

    def test_accept_writes_a_search_that_keeps_goals_and_budget(self):
        power = {"extract.power_total_w": {"max": 1e-05}}  # JSON writes a number that YAML reads as text
        rows = [({DENSITY: v}, w, {"extract.power_total_w": 1e-06}) for v, w in ((0.5, 0.1), (0.6, 0.3), (0.7, 0.2))]
        doc = self.study(rows, {DENSITY: [0.5, 0.6, 0.7]}, constraints=power, seed=5, backend="random",
                         initial_trials=[dict(source="old", params={DENSITY: 0.5})])
        out = self.root.parent / "next.yaml"
        proposal = self.proposal()
        result = refine.decide(self.root, proposal, "accepted", out=out, note="looks right")
        spec = tune.read_spec(out)
        self.assertEqual(spec, result["spec"])
        self.assertEqual(spec, dict(doc["campaign"]["spec"], space={DENSITY: [0.6, 0.65]}, initial_trials=[
            dict(source=f"study {proposal['study']} trial 2", params={DENSITY: 0.6})]))
        tune.Campaign(DESIGN, spec, self.root.parent / "follow-up")  # the tuner accepts it
        entry, = self.log()
        self.assertEqual((entry["decision"], entry["proposal"], entry["note"], entry["written"], entry["spec"]),
                         ("accepted", proposal, "looks right", str(out), spec))
        with self.assertRaises(FileExistsError):  # an existing file stays
            refine.decide(self.root, proposal, "accepted", out=out)
        self.assertEqual(tune.read_spec(out), spec)
        self.assertEqual(refine.check(self.root, proposal, max_trials=9)["spec"]["max_trials"], 9)
        other = self.root.parent / "other.yaml"
        with mock.patch.object(tune, "read_spec", return_value={}), self.assertRaisesRegex(ValueError, "reads back differently"):
            refine.decide(self.root, proposal, "accepted", out=other)
        self.assertFalse(other.exists())
        self.assertEqual(len(self.log()), 1)

    def test_a_new_axis_starts_from_the_value_the_design_had(self):
        self.densities(0.1, 0.3, 0.2)
        wide = self.proposal(axis="route_digital.iters", values=[32, 64])
        base = {t["axis"]: t.get("current") for t in refine.diagnose(self.root)["tunable"]}[ITERS]
        self.assertEqual(base, 64)
        result = refine.check(self.root, wide)
        self.assertEqual(result["spec"]["initial_trials"][0]["params"], {DENSITY: 0.6, ITERS: 64})
        self.assertEqual((result["points"], result["new_points"]), (6, 3))
        self.assertIn("budget is 3", result["warnings"][-1])
        away = refine.check(self.root, self.proposal(axis=ITERS, values=[16, 32]))
        self.assertNotIn("initial_trials", away["spec"])
        self.assertIn("outside the new space", away["warnings"][0])

    def test_changed_inputs_make_the_evidence_stale(self):
        source = self.root.parent / "chip.v"
        source.write_text("module a; endmodule")
        self.densities(0.1, 0.3, 0.2, inputs={str(source): fingerprint.file_hash(str(source))})
        proposal = self.proposal()
        refine.check(self.root, proposal)
        source.write_text("module a; wire b; endmodule")
        with self.assertRaisesRegex(ValueError, "changed input chip.v"):
            refine.check(self.root, proposal)

    def test_a_changed_design_file_makes_the_evidence_stale(self):
        doc = self.densities(0.1, 0.3, 0.2)
        proposal, target = self.proposal(), self.root / "tuning.json"
        self.assertEqual(refine.check(self.root, proposal)["warnings"], [])
        target.write_text(json.dumps(dict(doc, design_digest="0" * 16)))
        with self.assertRaisesRegex(ValueError, "changed design file gcd8.yaml"):
            refine.check(self.root, proposal)
        self.assertIn("changed design file", refine.diagnose(self.root)["no_proposal"])
        doc.pop("design_digest")  # a study from before the digest was recorded
        target.write_text(json.dumps(doc))
        self.assertIn("cannot tell whether gcd8.yaml changed", refine.check(self.root, proposal)["warnings"][0])
        doc["campaign"]["design"] = str(self.root / "gone.yaml")
        doc["completion"] = tune.completion(doc)
        target.write_text(json.dumps(doc))
        d = refine.diagnose(self.root)  # the evidence stays readable
        self.assertEqual((d["trials"][1]["metrics"], d["proposal"]), ({WNS: 0.3}, None))
        self.assertIn("gone.yaml", d["no_proposal"])

    def test_the_tuner_records_the_design_it_measured(self):
        design = self.root.parent / "chip" / "gcd8.yaml"
        shutil.copytree(DESIGN.parent / "rtl", design.parent / "rtl")
        shutil.copy(DESIGN, design)
        job = tune.Campaign(design, dict(max_trials=2, space={DENSITY: [0.5, 0.6]}, objectives={WNS: "max"}), self.root)

        def evaluate(row, resume):
            wd = self.root / row["directory"]
            wd.mkdir()
            wd.joinpath("graph.json").write_text(json.dumps(dict(steps={}, head="signoff.0", attempts=[dict(
                id="signoff.0", step="signoff", status="selected", parent=None, dir=str(wd), metrics={})])))
            return tune_goals.assess(dict(row, metrics={WNS: row["params"][DENSITY]}), job.goals)
        job.evaluate = evaluate
        self.assertEqual(job.run()["winner"], 2)
        proposal = self.proposal(values=[0.6, 0.7])
        self.assertEqual(refine.check(self.root, proposal)["warnings"], [])
        design.write_text("# a comment changes nothing\n" + design.read_text())
        refine.check(self.root, proposal)
        design.write_text(design.read_text().replace("core_utilization: 0.35", "core_utilization: 0.5"))
        with self.assertRaisesRegex(ValueError, "changed design file"):
            refine.check(self.root, proposal)

    def test_the_same_range_written_differently_is_no_change(self):
        rows = [({ITERS: v}, w) for v, w in ((8, 0.1), (9, 0.3), (10, 0.2))]
        self.study(rows, {ITERS: dict(low=8, high=10)})
        with self.assertRaisesRegex(ValueError, "does not change"):
            refine.check(self.root, self.proposal(axis=ITERS, values=dict(low=8, high=10, step=1)))

    def test_command(self):
        self.densities(0.1, 0.3, 0.2)

        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(["refine", *map(str, args)])
            return code, out.getvalue(), err.getvalue()
        code, out, _ = run(self.root)
        files = out.splitlines()
        self.assertEqual((code, [Path(f).name for f in files]), (0, ["diagnosis.md", "diagnosis.json", "proposal-rules.json"]))
        self.assertEqual(self.log(), [])  # reading decides nothing
        target = self.root.parent / "next.yaml"
        code, out, _ = run(self.root, "--accept", files[2], "-o", target, "--max-trials", 4)
        self.assertEqual(code, 0)
        self.assertIn("[0.5, 0.6, 0.7] -> [0.55, 0.6, 0.65]", out)
        self.assertIn("3 points, 2 not tried before, budget 4 trials", out)
        self.assertIn(shlex.join(["sipath", "tune", str(DESIGN), str(target)]), out)
        self.assertEqual(run(self.root, "--reject", files[2], "--note", "too narrow")[0], 0)
        self.assertEqual([(e["decision"], e["note"]) for e in self.log()], [("accepted", ""), ("rejected", "too narrow")])
        big = self.root.parent / "big.json"
        big.write_text(json.dumps(dict(self.proposal(), note="x" * refine.MAX_BYTES)))
        code, _, err = run(self.root, "--accept", big, "-o", self.root.parent / "other.yaml")
        self.assertEqual((code, self.log()[-1]["proposal"]), (2, None))  # too large to keep, but logged
        self.assertIn("exceeds 64 KiB", err)
        shutil.rmtree(self.root)
        self.densities(-3, -3.1, -3.2, constraints={WNS: {"min": 0}})
        (self.root / "refine").mkdir()
        (self.root / "refine" / "proposal-rules.json").write_text("{}")  # from an earlier look at the study
        (self.root / "refine" / "mine.json").write_text("{}")
        self.assertEqual(len(run(self.root)[1].splitlines()), 2)
        self.assertEqual({p.name for p in (self.root / "refine").iterdir()}, {"diagnosis.md", "diagnosis.json", "mine.json"})
        for args in ((self.root, "--accept", files[2]), (self.root, "-o", target), (self.root, "--max-trials", 3), (),
                     (self.root, "--accept", files[2], "--reject", files[2], "-o", target),
                     (self.root, "--accept", files[2], "-o", target, "--max-trials", "0")):
            self.assertEqual(run(*args)[0], 2, args)
        self.assertEqual(run(self.root.parent)[0], 2)  # not a study
        self.assertFalse((self.root.parent / "refine").exists())

    def test_mcp_can_propose_and_a_person_accepts(self):
        self.densities(0.1, 0.3, 0.2)
        server = Server()
        call = lambda name, **args: server.handle(dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(
            name=name, arguments=dict(workdir=str(self.root), **args))))["result"]
        d = call("diagnose_tuning")["structuredContent"]
        self.assertEqual(d["winner"], 2)
        proposal = copy.deepcopy(d["proposal"])
        proposal["author"] = "a model"
        result = call("propose_refinement", proposal=proposal)["structuredContent"]
        self.assertEqual(result["decision"], "proposed")
        self.assertIn(f"--accept {shlex.quote(result['file'])} -o", result["next"])
        bad = call("propose_refinement", proposal=dict(proposal, objectives={"place.hpwl_um": "min"}))
        self.assertTrue(bad["isError"])
        self.assertIn("cannot set objectives", str(bad))
        self.assertEqual([e["decision"] for e in self.log()], ["proposed", "invalid"])
        self.assertEqual(json.loads(Path(result["file"]).read_text()), proposal)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(refine.command(self.root, accept=result["file"], out=self.root.parent / "n.yaml"), 0)
        first, _, last = self.log()
        self.assertEqual((last["decision"], last["digest"]), ("accepted", first["digest"]))


if __name__ == "__main__":
    unittest.main()
