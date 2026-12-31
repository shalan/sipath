"""Offline regressions for quiet frame loading on the OpenFrame example."""
from copy import deepcopy
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from bench import openframe_coupling as cp
from bench.openframe_coupling import rcx


def fixture():
    """One neighbor per crossing, with mutual C at both ends of each signal."""
    rows = []
    names = {}
    for i, port in enumerate(rcx.PORTS):
        a, b = (f"P{i}", f"W{i}") if i < 10 else (f"W{i}", f"P{i}")
        names[f"C{i}"] = {"port": port}
        rows.append((f"F{i}", a, b, f"3 P{i} A{i} 0.00025\n4 B{i} W{i} 0.0005"))
        rows.append((f"C{i}", f"A{i}", f"B{i}", f"3 A{i} P{i} 0.00025\n4 W{i} B{i} 0.0005"))
    body = f'*DESIGN "{rcx.TOP}"\n*T_UNIT 1 NS\n*C_UNIT 1 PF\n*R_UNIT 1 OHM\n*NAME_MAP\n'
    body += "".join(f"*{k} {name}\n" for k, (name, *_) in enumerate(rows, 1))
    for k, (_, a, b, caps) in enumerate(rows, 1):
        body += (f"*D_NET *{k} 0.00375\n*CONN\n*P {a} I\n*P {b} O\n"
                 f"*CAP\n1 {a} 0.001\n2 {b} 0.002\n{caps}\n*RES\n1 {a} {b} 10\n*END\n")
    return body, names


class CouplingTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw, self.quiet = self.root / "raw.spef", self.root / "quiet.spef"
        self.source, self.mapping = fixture()

    def fold(self, text):
        self.raw.write_text(text)
        return cp.grounded(self.raw, self.quiet, self.mapping)

    def test_quiet_load_stays_at_its_endpoint_and_counts_once(self):
        rows = self.fold(self.source)
        self.assertEqual(self.raw.read_text(), self.source)
        self.assertEqual(rows["gpio_in[0]"]["quiet_pf"], {"P0": 0.00125, "W0": 0.0025})
        self.assertAlmostEqual(rows["gpio_out[12]"]["quiet_pf"]["W12"], 0.0015)
        self.assertAlmostEqual(rows["gpio_out[12]"]["quiet_pf"]["P12"], 0.00225)
        out = self.root / "mapped.spef"
        nets = rcx.frame_spef(self.quiet, out)
        self.assertEqual(len(nets), 15)
        self.assertTrue(all(v == {"pf": 0.00375, "ohm": 10.0} for v in nets.values()))
        self.assertIn("user_project:gpio_out[12] 0.0015", out.read_text())
        self.assertNotIn(" B12 ", out.read_text())

    def test_reject_inconsistent_networks(self):
        for old, new in [("0.00375", "0.00376"), ("0.00025", "nan"), ("0.00025", "-0.00025"),
                         ("*P P0 I", "*P P0 O"), ("*1 F0", "*1 F1"), ("*2 C0", "*2 C3"),
                         ("1 P0 W0 10", "1 P1 W0 10"), ("1 P0 0.001", "1 W0 0.001"),
                         ("P0 A0", "P0 A91"), ("P0 A0", "P0 P1"), ("P0 A0", "P0 A1"),
                         ("A0 P0", "B0 P0"), ("0.00025", "0.00025\n5 P0 A0 0.00025")]:
            with self.subTest(change=(old, new)), self.assertRaises(ValueError):
                self.fold(self.source.replace(old, new, 1))
        # The totals and both copies stay consistent here: only the check named can see the fault.
        head, first, second, rest = self.source.split("*D_NET ", 3)

        def rebuild(a, b, more=""):
            return "*D_NET ".join((head, a, b, rest + more))
        for text, why in (
                (rebuild(first, second, "*D_NET " + first), "unexpected two-terminal network"),
                (rebuild(first.replace("3 P0 A0", "5 P0 0\n3 P0 A0"), second), "duplicate ground"),
                (rebuild(first.replace("0.00375", "0.0035").replace("1 P0 0.001", "1 P0 0.00125").replace(
                    "3 P0 A0 0.00025", "3 P0 A0 -0.00025"), second), "invalid capacitance"),
                (rebuild(first, second.replace("0.00375", "0.00376").replace("0.00025", "0.00026")), "asymmetric"),
                (rebuild(*(n.replace("0.00375", "0.004").replace("0.00025", "0.00025\n5 P0 A0 0.00025")
                           for n in (first, second))), "duplicate mutual")):
            with self.subTest(why=why), self.assertRaisesRegex(ValueError, why):
                self.fold(text)
        with self.assertRaises(ValueError):
            self.fold(self.source.partition("*D_NET *30 ")[0])

    def test_no_silent_return_to_isolated_model(self):
        missing = self.source.replace("0.00375", "0.003").replace("0.00025", "0").replace("0.0005", "0")
        with self.assertRaisesRegex(ValueError, "no measured coupling"):
            self.fold(missing)
        self.mapping["C0"]["port"] = "gpio_in[1]"
        with self.assertRaisesRegex(ValueError, "cross-window"):
            self.fold(self.source)

    def test_projection_and_decoded_shape_check(self):
        routes, boxes = {}, {}
        for i, name in enumerate(rcx.PORTS):
            routes[name] = {"pad": [1000, 800], "wrapper": [50, 1800], "bend": 500,
                            "via": None if i < 10 else 1000}
            boxes[name] = [[3, i+1, 100, 200, 431, 850], [2, i+1, 500, 200, 1050, 460]]
        body, mapping = cp.project(routes, boxes)
        self.assertEqual(mapping["C0"]["def_nm"], [100, 200, 430, 850])
        self.assertEqual(mapping["C1"]["def_nm"], [500, 200, 1050, 460])
        for line in ("PINS 90 ;", "NETS 45 ;", "NONDEFAULTRULES 4 ;",
                     "ROUTED met3 ( 265 200 0 ) ( 265 850 0 )", "ROUTED met2 ( 500 330 0 ) ( 1050 330 0 )"):
            self.assertIn(line, body)
        log = "".join(f"CONTEXT {n} {m['layer']} " + " ".join(map(str, m["def_nm"])) + "\n"
                      for n, m in mapping.items())
        cp.audit_shapes(log, mapping)
        # Each rule widens the layer of its own conductor only.
        self.assertIn("LAYER met2 WIDTH 140 + LAYER met3 WIDTH 330 + LAYER met4 WIDTH 300", body)
        self.assertIn("LAYER met2 WIDTH 260 + LAYER met3 WIDTH 300 + LAYER met4 WIDTH 300", body)
        for bad in ([3, 0, 100, 200, 431, 850], [6, 1, 100, 200, 431, 850], [3, 1, 100, 200, 101, 850]):
            with self.assertRaisesRegex(ValueError, "invalid conductor"):
                cp.project(routes, dict(boxes, **{rcx.PORTS[0]: [bad]}))
        for wrong in ("", log + log, log.replace("met2", "met3"), log.replace("430", "431")):
            with self.assertRaises(ValueError):
                cp.audit_shapes(wrong, mapping)
        boxes.pop(rcx.PORTS[0])
        with self.assertRaises(ValueError):
            cp.project(routes, boxes)

    def test_window_comparison_checks_both_ends_and_all_corners(self):
        values = {"total_pf": 0.01, "mutual_pf": 0.003, "quiet_pf": {"W": 0.003, "P": 0.007}}
        corners = {c: {"nets": {p: deepcopy(values) for p in rcx.PORTS}} for c in rcx.RC}
        data = {m: {"corners": deepcopy(corners)} for m in cp.MARGINS}
        self.assertFalse(any(cp.check_windows(data).values()))
        for field, value in (("total_pf", 0.011), ("mutual_pf", 0.002), ("total_pf", float("nan")),
                             ("quiet_pf", {"W": 0.004, "P": 0.006})):
            wrong = deepcopy(data)
            wrong[12000]["corners"]["max"]["nets"]["gpio_out[14]"][field] = value
            with self.assertRaises(ValueError):
                cp.check_windows(wrong)
        data.pop(6000)
        with self.assertRaises(ValueError):
            cp.check_windows(data)

    def test_only_frame_spef_may_change(self):
        base = self.root / "isolated"
        (base / "rcx").mkdir(parents=True)
        frame = "rcx/frame_min.spef"
        (base / frame).write_text("test")
        def inputs(root, digest):
            return {"inputs_sha256": {str(root / frame): digest, str(root / "pad.v"): "pad",
                                      str(root / "diagnostic.sdc"): "constraints", "wrapper.spef": "original"}}
        before, after = inputs(base, cp.sha(base / frame)), inputs(self.root, "new")
        measured = {"corners": {"min": {"spef_sha256": "new"}}}
        cp.check_inputs(self.root, base, "ss_min", before, after, measured)
        for name in after["inputs_sha256"]:
            wrong = deepcopy(after)
            wrong["inputs_sha256"][name] = "different"
            with self.assertRaises(ValueError):
                cp.check_inputs(self.root, base, "ss_min", before, wrong, measured)

    def test_timing_deltas_violations_and_corner_errors(self):
        base = self.root / "isolated"
        base.mkdir()
        for name in ("diagnostic.sdc", "pad.v"):
            (base / name).write_text("test")
        data = {"sta": {"binary": str(base / "pad.v"), "sha256": cp.sha(base / "pad.v")}, "corners": {}}
        report = {"corners": {}, "violations": [], "errors": []}
        for c in cp.CORNERS:
            (base / c).mkdir()
            cp.write(base / c / "timing.json", {})
            data["corners"][c] = {"slack_ns": {"gpio[12]": {"hold_ns": 0.2}},
                                  "report_sha256": cp.sha(base / c / "timing.json")}
        def analyze(_, root, binary, name, views):
            (root / name).mkdir()
            if name == "tt_min":
                raise ValueError("stale")
            bad = name == "ss_max"
            return {"slack_ns": {"gpio[12]": {"hold_ns": -0.01 if bad else 0.201}},
                    "violations": ["hold"] if bad else [], "status": "diagnostic"}
        with patch.object(cp.sta, "analyze", side_effect=analyze) as calls, patch.object(cp, "check_inputs"):
            cp.timing({}, self.root, base, data, {}, report)
        self.assertEqual([c.args[3] for c in calls.call_args_list], list(cp.CORNERS[:6]))
        self.assertEqual(report["corners"]["ff_min"]["status"], "uncharacterized")
        self.assertEqual(report["corners"]["ss_nom"]["quiet_minus_isolated_ps"]["gpio[12]"]["hold"], 1.0)
        self.assertEqual(report["violations"], ["ss_max: hold"])
        self.assertEqual(report["errors"], ["tt_min: stale"])

        data["corners"]["tt_nom"]["report_sha256"] = "older"
        report = {"corners": {}, "violations": [], "errors": []}
        for c in cp.CORNERS[:6]:
            (self.root / c / "timing.json").unlink(missing_ok=True)
            (self.root / c).rmdir()
        with patch.object(cp.sta, "analyze", side_effect=analyze), patch.object(cp, "check_inputs"):
            cp.timing({}, self.root, base, data, {}, report)
        self.assertIn("tt_nom: changed isolated timing report", report["errors"])
        self.assertEqual(report["corners"]["tt_nom"]["status"], "inconclusive")

    def test_reuse_binds_geometry_corner_and_threshold(self):
        routes, boxes = {}, {}
        for i, name in enumerate(rcx.PORTS):
            routes[name] = {"pad": [1000, 800], "wrapper": [50, 1800], "bend": 500,
                            "via": None if i < 10 else 1000}
            boxes[name] = [[3, i+1, 100, 200, 430, 850]]
        # C0 to C14 follow the lexical order of the projected ports.
        mapping = cp.project(routes, boxes)[1]
        keys = {m["port"]: name[1:] for name, m in mapping.items()}
        raw = re.sub(r"\b([ABC])(\d+)\b", lambda m: m[1] + keys[rcx.PORTS[int(m[2])]], self.source)
        intact = {"routes": routes, "neighbors": {"6000": boxes, "12000": boxes}, "cluster_pins": {}}
        lef = self.root / "tech.lef"
        lef.write_text("tech")
        decks, isolated = {}, {}
        for c in rcx.RC:
            decks[c] = self.root / f"{c}.rules"
            decks[c].write_text(c)
            isolated[c] = {"nets": {p: {"pf": 0.003, "ohm": 10} for p in rcx.PORTS}}
        reference = {"identity": {"tools": {"id": "test"}}, "assembly_identity": "sealed", "corners": isolated}
        cache = self.root / "cache"

        def measure(_, root, c, tech, deck, neighbors):
            self.assertEqual((tech, deck), (lef, decks[c]))
            (root / f"{c}.spef").write_text(f"*DATE {c}\n" + raw)

        def extract(name, reuse=cache, margin=6000):
            return cp.extract(self.root / name, margin, intact, lef, decks, reference, reuse)

        with patch.object(rcx, "engine", return_value=(None, {"id": "test"})), \
                patch.object(cp, "measure", side_effect=measure) as calls:
            first = extract("cache", None)
            self.assertEqual(calls.call_count, 3)
            self.assertEqual(first["corners"], extract("reuse")["corners"])
            self.assertEqual(calls.call_count, 3)
            # Total against the isolated wire: the mutual terms alone would hide the change of the ground part.
            row = first["corners"]["nom"]["nets"]["gpio_out[12]"]
            self.assertAlmostEqual(row["change_pf"], 0.00075)
            reference["corners"]["nom"]["nets"]["gpio_out[12]"]["pf"] = 0.002
            row = extract("total")["corners"]["nom"]["nets"]["gpio_out[12]"]
            self.assertAlmostEqual(row["change_pf"], 0.00175)
            self.assertAlmostEqual(row["mutual_pf"], 0.00075)
            with self.assertRaisesRegex(ValueError, "changed"):
                extract("window", margin=12000)
            reference["corners"]["max"]["nets"]["gpio_in[3]"]["ohm"] = 11
            with self.assertRaisesRegex(ValueError, r"resistance on gpio_in\[3\]"):
                extract("resistance")
            reference["corners"]["max"]["nets"]["gpio_in[3]"]["ohm"] = 10
            reference["identity"]["tools"] = {"id": "other"}
            with self.assertRaisesRegex(ValueError, "changed extraction tools"):
                extract("tools")
            reference["identity"]["tools"] = {"id": "test"}
            with patch.object(cp, "THRESHOLD_FF", 1.0), self.assertRaisesRegex(ValueError, "changed"):
                extract("threshold")
            boxes[rcx.PORTS[0]][0][4] += 1
            with self.assertRaisesRegex(ValueError, "changed"):
                extract("geometry")
            boxes[rcx.PORTS[0]][0][4] -= 1
            (cache / "nom.spef").write_text((cache / "max.spef").read_text())
            with self.assertRaisesRegex(ValueError, "nom: stale frame SPEF"):
                extract("swapped")

    def test_incomplete_reference_cannot_produce_coupled_slacks(self):
        manifest = self.root / "integrate/0/chip_assembly.json"
        cp.write(self.root / "graph.json", {})

        def incomplete(_, base, binary, source, margins):
            self.assertEqual(tuple(margins), (6000, 12000, 20000))
            base.mkdir()
            cp.write(base / "summary.json", {"diagnostic_status": "incomplete",
                                             "errors": ["missing library"], "violations": []})
            return 3

        out = self.root / "result"
        with patch.object(cp, "checked", return_value={"identity": "fixture"}), \
                patch.object(cp.sta, "run", side_effect=incomplete), patch.object(cp, "timing") as timing, \
                patch("builtins.print"):
            self.assertEqual(cp.run(manifest, out, "sta"), 3)
            timing.assert_not_called()
        result = cp.read(out / "summary.json")
        self.assertFalse(result["release_qualified"])
        self.assertIn("incomplete isolated", result["errors"][0])
        self.assertEqual(result["diagnostic_status"], "incomplete")
        self.assertEqual(result["corners"], {})

    def test_run_times_the_largest_window_and_reports_the_outcome(self):
        manifest = self.root / "integrate/0/chip_assembly.json"
        cp.write(self.root / "graph.json", {})
        state = {"violations": [], "errors": [], "stale": False}

        def isolated(_, base, binary, source, margins):
            for name, value in (("boundary/clusters.json", {"intact": {}}), ("rcx/extraction.json", {})):
                (base / name).parent.mkdir(parents=True)
                cp.write(base / name, value)
            cp.write(base / "boundary/boundary.json", {"raw_sha256": cp.sha(base / "boundary/clusters.json"),
                                                       "assembly_identity": "fixture"})
            cp.write(base / "summary.json", {
                "diagnostic_status": "complete", "errors": [], "violations": [], "gds_sha256": "gds", "sta": {},
                "extraction_sha256": "older" if state["stale"] else cp.sha(base / "rcx/extraction.json")})
            return 3

        def extract(root, margin, intact, lef, decks, reference, reuse):
            self.assertEqual((lef, decks, reuse), ("tech", "decks", None))
            root.mkdir()
            report = {"margin": margin, "rectangles": 1, "clusters": 1, "reused": False}
            cp.write(root / "extraction.json", report)
            return report

        def timing(data, root, base, summary, measured, report):
            self.assertEqual(measured["margin"], 20000)
            self.assertEqual(cp.read(root / "rcx/extraction.json")["margin"], 20000)  # the folder STA reads
            report["violations"] += state["violations"]
            report["errors"] += state["errors"]

        def run(name):
            code = cp.run(manifest, self.root / name, "sta")
            return code, cp.read(self.root / name / "summary.json")

        with patch.object(cp, "checked", return_value={"identity": "fixture"}), \
                patch.object(rcx, "source_files", return_value=(None, ["tech", "cells"], "decks")), \
                patch.object(cp.sta, "run", side_effect=isolated), patch.object(cp, "extract", side_effect=extract), \
                patch.object(cp, "check_windows", return_value={}), \
                patch.object(cp, "timing", side_effect=timing) as timed, patch("builtins.print"):
            code, result = run("good")
            self.assertEqual((code, result["diagnostic_status"], result["errors"]), (3, "complete", []))
            self.assertEqual({k: v["folder"] for k, v in result["windows"].items()},
                             {"6000": "window_6000", "12000": "window_12000", "20000": "rcx"})
            state["violations"] = ["ss_max: gpio[3]/hold_ns"]
            code, result = run("late")
            self.assertEqual((code, result["diagnostic_status"]), (1, "violations"))
            state.update(violations=[], errors=["tt_min: stale"])
            code, result = run("partial")
            self.assertEqual((code, result["diagnostic_status"]), (3, "incomplete"))
            state.update(errors=[], stale=True)
            count = timed.call_count
            code, result = run("stale")
            self.assertEqual((code, result["diagnostic_status"], timed.call_count), (3, "incomplete", count))
            self.assertIn("stale isolated extraction", result["errors"][0])

    def test_margins_reach_the_trace_script(self):
        gds = self.root / "chip.gds"
        gds.write_text("gds")
        files = {k: {"path": str(gds)} for k in ("frame_top", "frame_io", "powered_wrapper", "chip_gds")}
        seen = {}

        class Stop(Exception):
            pass

        def tool(ctx, args, log, mounts):
            seen.update(cp.read(self.root / "trace/inputs.json"))
            raise Stop

        boundary = cp.sta.openframe_boundary
        with patch.object(boundary, "checked", return_value={"files": files, "pads": {}}), \
                patch.object(boundary, "reference"), patch.object(boundary, "find_openroad"), \
                patch.object(boundary, "run_tool", side_effect=tool), self.assertRaises(Stop):
            boundary.run(Path("manifest"), self.root / "trace", trace=True, margins=cp.MARGINS)
        self.assertEqual((seen["trace"], seen["margins"]), (True, list(cp.MARGINS)))
