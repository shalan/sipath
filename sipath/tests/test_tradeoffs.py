"""Plots of tuning studies: what is drawn, named and linked, and what is left out with a reason."""
import contextlib
import io
import json
import random
import re
import tempfile
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

from sipath import tradeoffs, tune_goals

AREA, SLACK, HOLD = "extract.cell_area_um2", "signoff.wns", "signoff.whs"
TWO = {SLACK: "max", AREA: "min"}


def study(rows, objectives=TWO, constraints=None, status="completed", **extra):
    """A study as sipath tune reports it: the tuner's own code decides the results."""
    goals, trials = tune_goals.Goals(objectives, constraints or {}), []
    for i, row in enumerate(rows, 1):
        row = dict(dict(id=i, directory=f"trial-{i:04d}", params={"place.density": 0.4 + i / 100}), **row)
        trials.append(row if "status" in row else tune_goals.assess(row, goals))
    spec = dict(objectives=objectives, constraints=constraints or {}, space={"place.density": [0.5]})
    out = dict(campaign=dict(design="/private/place/chip.yaml", spec=spec, priorities=list(objectives)),
               status=status, trials=trials)
    return dict(out, **(tune_goals.select(trials, goals) if status == "completed" else {}), **extra)


def point(slack, area, **more):
    return dict(metrics={SLACK: slack, AREA: area, **more})


def draw(doc, x=None, y=None, links=None):
    """(SVG text, {mark class: how many points}, [labels])"""
    text = tradeoffs.svg(doc, *tradeoffs.pairs(doc, x, y)[0], links)
    root, ns = ET.fromstring(text), "{http://www.w3.org/2000/svg}"
    marks = {}
    for p in root.iter():
        if p.get("class") == "point":
            for m in p:
                if m.get("class") not in ("hit", None):
                    marks[m.get("class")] = marks.get(m.get("class"), 0) + 1
    return text, marks, [t.text for t in root.iter(ns + "text")]


class Tradeoffs(unittest.TestCase):
    def test_results_have_distinct_marks_units_and_limits(self):
        doc = study([point(0.3, 2100), point(0.2, 2000), point(0.1, 2200), point(-0.1, 1900)],
                    constraints={SLACK: {"min": 0}})
        text, marks, labels = draw(doc)
        self.assertEqual(marks, {"chosen": 1, "pareto": 1, "feasible": 1, "rejected": 1})
        self.assertEqual(text.count('class="bound"'), 1)
        for label in ("chosen: trial 1", "trial 2", "min 0 ns", f"{AREA} (µm²), lower is better",
                      f"{SLACK} (ns), higher is better", "rejected"):
            self.assertIn(label, labels)
        self.assertIn(f"{SLACK}=-0.1 violates min 0", text)  # the tooltip gives the reason

    def test_ties_name_every_trial_and_only_the_winner_is_chosen(self):
        same = point(0.25, 2100, **{HOLD: 0.1})
        doc = study([same, same, point(0.25, 2100, **{HOLD: -0.1})], constraints={HOLD: {"min": 0}})
        self.assertEqual((doc["winner"], doc["pareto"]), (1, [1, 2]))
        _, marks, labels = draw(doc)
        self.assertEqual(marks, {"chosen": 1, "pareto": 1, "rejected": 1})  # one point holding all three
        self.assertIn("chosen: trial 1 (same point: 2, 3)", labels)
        _, _, labels = draw(dict(doc, winner=None, pareto=[]))
        self.assertIn("trials 1, 2 (same point: 3)", labels)

    def test_missing_measurements_are_listed_not_plotted(self):
        doc = study([point(0.1, 2000), dict(metrics={SLACK: 0.2}), point(None, 2000), point(float("nan"), 2000),
                     point(0.1, float("inf")),
                     dict(status="failed", reason="step place: <b>stopped</b>"),
                     dict(status="pruned", reason="outside top 2 at place")])
        _, marks, _ = draw(doc)
        self.assertEqual(marks, {"chosen": 1})
        html = tradeoffs.page(doc, tradeoffs.pairs(doc), {}, "chip")
        self.assertIn("6 of 7 trials have no point here", html)
        self.assertIn("step place: &lt;b&gt;stopped&lt;/b&gt;", html)
        self.assertNotIn("<b>stopped", html)
        self.assertEqual(html.count("<tr class="), 7)

    def test_without_a_feasible_trial_nothing_is_chosen(self):
        rejected = study([point(-1.0, 2000), point(-2.0, 2100)], constraints={SLACK: {"min": 6}})
        text, marks, labels = draw(rejected)
        self.assertEqual(marks, {"rejected": 2})
        self.assertNotIn('class="front"', text)
        self.assertIn("↑ min 6 ns", labels)  # the limit is far above every trial
        self.assertIn("so none was chosen", tradeoffs.page(rejected, tradeoffs.pairs(rejected), {}, "chip"))
        failed = study([dict(status="failed", reason="synthesis")])
        _, marks, labels = draw(failed)
        self.assertEqual(marks, {})
        self.assertIn("No trial has both measurements.", labels)
        self.assertIn("no trials", tradeoffs.page(study([]), tradeoffs.pairs(study([])), {}, "chip"))

    def test_an_unfinished_study_has_no_winner(self):
        doc = study([point(0.1, 2000), dict(status="running"), dict(status="pending"),
                     dict(point(0.2, 1900), status="cancelled")], status="cancelled")
        self.assertEqual(draw(doc)[1], {"feasible": 1})
        self.assertIn("not complete (cancelled)", tradeoffs.page(doc, tradeoffs.pairs(doc), {}, "chip"))

    def test_the_line_agrees_with_the_tuner(self):
        for seed in range(200):
            r = random.Random(seed)
            sense = {SLACK: r.choice(["min", "max"]), AREA: r.choice(["min", "max"])}
            doc = study([point(r.randint(0, 6), r.randint(0, 6)) for _ in range(r.randint(1, 15))], sense)
            x, y = tradeoffs.pairs(doc)[0]
            line = tradeoffs.front([(x.values[i], y.values[i]) for i in x.values], x, y)
            self.assertEqual(set(line), {(x.values[i], y.values[i]) for i in doc["pareto"]}, seed)

    def test_choosing_metrics(self):
        power = "extract.power_total_w"
        doc = study([point(0.3, 2100, **{power: 2e-4, "place.hpwl_um": 5}), point(0.2, 2000, **{power: 1e-4})],
                    {**TWO, power: "min"}, {HOLD: {"min": 0}})
        named = [(x.name, y.name) for x, y in tradeoffs.pairs(doc)]
        self.assertEqual(named[0], (AREA, SLACK))
        self.assertEqual(len(named), 6)  # every pair of three objectives and the bounded metric
        first = tradeoffs.pairs(doc, x=power, y=AREA)[0]
        self.assertEqual((first[0].name, first[1].name), (power, AREA))
        self.assertEqual((first[0].unit, first[0].values), ("µW", {1: 200.0, 2: 100.0}))
        self.assertEqual(tradeoffs.pairs(doc, x="place.hpwl_um")[0][0].unit, "µm")
        for kw, why in ((dict(x="place.nothing"), f"no trial measured place.nothing. Try {SLACK}"),
                        (dict(x="extract.cell_area"), f"Try {AREA}"), (dict(x=AREA, y=AREA), "two different")):
            with self.assertRaisesRegex(ValueError, why):
                tradeoffs.pairs(doc, **kw)
        one = study([point(0.1, 2000), point(0.2, 2000)], {SLACK: "max"})
        self.assertEqual(tradeoffs.pairs(one)[0][0].name, "place.density")  # a single objective against the setting
        for name, unit in (("signoff.sta_wns_ss", "ns"), ("signoff.wns_ss", "ns"), ("synth.synth_area_um2", "µm²"),
                           ("extract.ir_worst_mV", "mV"), ("extract.power_total_w_ss_max", "W"),
                           ("place.power_total_w", "W"), ("route.drc", ""), ("place.density", "")):
            self.assertEqual(tradeoffs.unit(name), unit, name)

    def test_command_writes_a_page_or_one_plot_with_links(self):
        from sipath.__main__ import main
        with tempfile.TemporaryDirectory() as td:
            root = Path(td, "my study")
            (root / "trial-0001").mkdir(parents=True)
            (root / "trial-0002").mkdir()
            (root / "trial-0001" / "report.html").write_text("report")
            (root / "trial-0001" / "graph.json").write_text("{}")
            (root / "trial-0002" / "graph.json").write_text("{}")
            doc = study([point(0.3, 2100), point(0.2, 2000), point(0.1, 1900)])
            (root / "tuning.json").write_text(json.dumps(doc))

            def run(*args):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = main(["tradeoffs", *map(str, args)])
                return code, out.getvalue().strip(), err.getvalue()
            code, path, _ = run(root)
            self.assertEqual((code, path), (0, str(root / "tradeoffs.html")))
            html = Path(path).read_text()
            self.assertEqual(re.findall(r'<td><a href="([^"]+)"', html),
                             ["trial-0001/report.html", "trial-0002/graph.json"])
            self.assertNotIn("/private/place", html)
            self.assertNotRegex(html, r"(?:src|href)=['\"]?https?:")  # opens offline
            code, path, _ = run(root, "-o", Path(td, "doc", "plot.svg"), "--x", SLACK, "--y", AREA)
            self.assertEqual(code, 0)
            picture = Path(path).read_text()
            ET.fromstring(picture)
            self.assertIn('href="../my%20study/trial-0001/report.html"', picture)
            for args, why in (((root, "-o", "plot.png"), "expected an .html or .svg"), ((td,), "tuning.json is missing"),
                              ((root, "--x", "place.nothing"), "no trial measured place.nothing")):
                code, _, err = run(*args)
                self.assertEqual(code, 2)
                self.assertIn(why, err)
            (root / "tuning.json").write_text("[]")
            self.assertIn("not a tuning study", run(root)[2])


if __name__ == "__main__":
    unittest.main()
