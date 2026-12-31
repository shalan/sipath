"""Offline tests for the OpenFrame same-width control and its measurement."""
import contextlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from bench import openframe_rcx_probe as probe

WIRE = """NONDEFAULTRULES 2 ;
END NONDEFAULTRULES
    - gpio_in[7] ( PIN gpio_in[7] ) + USE SIGNAL
      NEW met3 TAPERRULE GPIOI ( 15 20 ) ( 30 * ) ;
    - gpio_in[8] ( PIN gpio_in[8] ) + USE SIGNAL
      NEW met3 TAPERRULE GPIOI ( 15 20 ) ( 30 * ) ;
"""
SPEF = f"""*DESIGN "{probe.rcx.WRAPPER}"
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*NAME_MAP
*1 gpio_in[8]
*4 net7
*5 other
*D_NET *1 0.007
*CONN
*CAP
1 a 0.001
2 b c 0.002
3 *1:3 *4:6 0.001
4 a *5:9 0.003
*RES
1 a b 12
2 b *1:3 1
*END
*D_NET *4 0.004
*CONN
*CAP
1 d 0.001
2 c b 0.002
3 *4:6 *1:3 0.001
*RES
1 c d 10
2 c *4:6 1
*END
"""


class ProbeTest(unittest.TestCase):
    def test_controls_change_only_one_rule_use(self):
        for pair in (probe.reduced(), probe.controls(WIRE)):
            self.assertIn(probe.RULE, pair["implicit"])
            self.assertEqual(pair["explicit"].count(probe.TAG), 1)
            self.assertEqual(pair["explicit"].replace(probe.TAG, ""), pair["implicit"])
        self.assertEqual(probe.controls(WIRE)["implicit"].count("TAPERRULE GPIOI"), 1)
        for wrong in (WIRE.replace("[8]", "[9]"), WIRE + WIRE.split("END NONDEFAULTRULES")[1],
                      WIRE.replace("GPIOI", "GPIOD"), WIRE.replace("GPIOI", "M3DEFAULT", 1)):
            with self.assertRaises(ValueError):
                probe.controls(wrong)

    def test_the_closer_case_moves_only_net7_and_uses_no_rule(self):
        body, base = probe.closer(), probe.reduced()["implicit"]
        self.assertNotIn(probe.TAG, body)
        self.assertEqual(body.replace(" 3105150 ", " 3105230 "), base)
        self.assertEqual([a for a, b in zip(body.splitlines(), base.splitlines()) if a != b],
                         [line for line in body.splitlines() if "3105150" in line])
        self.assertEqual(body.count(" 3105150 "), 3)

    def test_shapes_are_mandatory_and_identical(self):
        log = "BOX F8 met3 50 10 450 310\nBOX net7 met2 20 10 160 980\n"
        watch = ("F8", "net7")
        boxes = probe.geometry(log, watch)
        for change in (log.replace("310", "340"), log.replace("net7", "other"), log.partition("BOX net7")[0], ""):
            with self.assertRaises(ValueError):
                probe.geometry(change, watch)
        with self.assertRaisesRegex(ValueError, "shapes differ"):
            probe.compare({"boxes": boxes}, {"boxes": probe.geometry(log.replace("980", "990"), watch)})

    def test_mutual_terms_are_reconciled_once(self):
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "test.spef"
            file.write_text(SPEF)
            self.assertAlmostEqual(probe.pair_ff(file), 3.0)
            for wrong in (SPEF.replace("1 PF", "1 FF"), SPEF.replace("c b 0.002", "c b 0.003"),
                          SPEF.replace("net7", "net8"), SPEF.replace("0.002", "nan"),
                          SPEF.replace("c d 10", "a d 10"), SPEF.replace("b 0.002", "b -0.002").replace(
                              "b c 0.002", "b c -0.002")):
                file.write_text(wrong)
                with self.assertRaises(ValueError):
                    probe.pair_ff(file)

    def test_delta_units_and_direction(self):
        def case(c, s):
            return {"mutual_ff": c, "boxes": ["verified"], "slack_ns": {"gpio[12]": {"hold_ns": s}}}
        result = probe.compare(case(4, 0.05), case(3.5, 0.052))
        self.assertEqual(result["explicit_minus_implicit_ff"], -0.5)
        self.assertEqual(result["explicit_minus_implicit_ps"], {"gpio[12]": {"hold": 2}})

    def test_run_reports_every_case_and_never_a_release(self):
        """The two controls, the closer case and STA on the GCD8 pair; exit 3, or 1 with a violation."""
        with TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            manifest = tmp / "integrate/0/chip_assembly.json"
            probe.write(tmp / "graph.json", {})
            tools = {"kind": "docker", "id": "image"}
            runner = mock.Mock(provenance=lambda: tools)
            state = {"code": 3, "errors": [], "violations": [], "stale": None}
            mutual = {"implicit": 15.0, "explicit": 18.0, "closer": 18.0}

            def reference(_, base, binary):
                (base / "rcx").mkdir(parents=True)
                digests = {}
                for name in ("joined.def", "baseline.spef", "joined.spef"):
                    file = base / "rcx" / name
                    file.write_text(WIRE if name.endswith("def") else SPEF)
                    digests[name] = "old" if name == state["stale"] else probe.sha(file)
                for name in ("rcx/frame_nom.spef", "diagnostic.sdc", "pad.v"):
                    (base / name).write_text(name)
                probe.write(base / "rcx/extraction.json", {"identity": {"tools": tools}, "corners": {},
                                                           "comparison_sha256": digests})
                probe.write(base / "summary.json", {
                    "errors": state["errors"], "violations": [], "diagnostic_status": "complete",
                    "sta": {"binary": str(manifest), "sha256": probe.sha(manifest)}})
                return state["code"]

            def extract(_, cfg, work, body, lefs, deck, small):
                work.mkdir(parents=True)
                self.assertEqual((lefs, deck), (["tech"] if small else ["tech", "cells"], "deck"))
                self.assertEqual("DESIGN" in body, small)
                name = work.parent.name
                self.assertEqual((probe.TAG in body, " 3105150 " in body), (name == "explicit", name == "closer"))
                return {"boxes": [], "mutual_ff": mutual[name], "sha256": {}}

            def analyze(data, work, binary, corner, views, label):
                (work / "joined_nom").mkdir()
                self.assertEqual((corner, label), ("tt_nom", "joined"))
                return {"slack_ns": {"gpio[8]": {"setup_ns": 1.0}}, "violations": state["violations"]}

            manifest.parent.mkdir(parents=True)
            manifest.write_text("{}")
            with mock.patch.object(probe, "checked", return_value={"identity": "sealed"}), \
                    mock.patch.object(probe.sta, "run", side_effect=reference), \
                    mock.patch.object(probe.sta, "analyze", side_effect=analyze), \
                    mock.patch.object(probe, "find_openroad", return_value=runner), \
                    mock.patch.object(probe.rcx, "source_files",
                                      return_value=(None, ["tech", "cells"], {"nom": "deck"})), \
                    mock.patch.object(probe, "extract", side_effect=extract), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.run(manifest, tmp / "good", "sta"), 3)
                report = probe.read(tmp / "good/probe.json")
                self.assertIs(report["release_qualified"], False)
                self.assertEqual((report["reduced"]["explicit_minus_implicit_ff"],
                                  report["reduced"]["explicit_minus_closer_ff"]), (3.0, 0.0))
                self.assertNotIn("closer", report["gcd8"])
                self.assertEqual(report["gcd8"]["explicit_minus_implicit_ps"], {"gpio[8]": {"setup": 0.0}})
                state["violations"] = ["gpio[8]/setup_ns"]
                self.assertEqual(probe.run(manifest, tmp / "late", "sta"), 1)
                for k, (change, why) in enumerate((({"stale": "joined.def"}, "changed reference DEF"),
                                                   ({"stale": "joined.spef"}, "changed reference SPEF"),
                                                   ({"errors": ["no library"]}, "incomplete reference"),
                                                   ({"code": 0}, "incomplete reference"))):
                    before = dict(state)
                    state.update(change)
                    with self.assertRaisesRegex(ValueError, why):
                        probe.run(manifest, tmp / f"bad{k}", "sta")
                    self.assertFalse((tmp / f"bad{k}/probe.json").exists())
                    state.update(before)
