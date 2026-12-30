"""Release gates with tiny stand-ins for the slow external checkers."""
import json
from datetime import date
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sipath import chip_signoff as cs, params, scheduler, scores, steps, verdict


class ChipSignoff(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.root.joinpath("chip.gds").write_text("assembled")
        chip = str(self.root / "chip.gds")
        self.assembly = SimpleNamespace(id="final.0", step="final", operation="integrate", dir=td.name,
                                        outputs=dict(chip_gds=chip, chipcheck=dict(tops=["chip"], **{"pass": True})),
                                        checkpoint=chip)
        self.assembly.artifacts = scheduler.artifact_digests(self.assembly)
        self.profile = dict(top="chip", database="a.odb", export="a.gds", powered_netlist="a.v", sdc="a.sdc",
                            spef={"ss": "ss.spef", "ff": "ff.spef"}, gds_sha256=cs.sha(chip),
                            connections=dict(pads={"pad1": "clk", "pad2": "rst"}, supplies={"a": "vdd", "b": "vss"}),
                            allowed_blackboxes=[], expected_io=dict(clocks=1, inputs=2, outputs=1))
        self.profile["reports"] = {n: n + ".json" for n in ("antenna", "erc", "lvs", "timing")}
        self.profile["decks"] = {n: n + ".deck" for n in [*self.profile["reports"], "extraction"]}
        self.ctx = SimpleNamespace(params={"profile": str(self.root / "profile.json")},
                                   path=lambda f: str(self.root / f), parent=self.assembly, outputs={}, metrics={},
                                   pdk=SimpleNamespace(signoff={"drc_deck": str(self.root / "drc.deck"),
                                                                 "density_deck": str(self.root / "density.deck")}))
        inputs = {k: self.profile[k] for k in ("database", "export", "powered_netlist", "sdc")}
        for name in [*inputs.values(), *self.profile["spef"].values(), *self.profile["decks"].values(),
                     "drc.deck", "density.deck"]:
            (self.root / name).write_text(name)
        ev = cs.Evidence(self.root)
        bindings = dict(ev.bind(inputs), gds=cs.sha(chip), spef=ev.bind(self.profile["spef"]),
                        decks=ev.bind(self.profile["decks"]))
        for name, f in self.profile["reports"].items():
            raw = self.root / (name + ".rpt")
            raw.write_text(name)
            row = dict(check=name, top="chip", bindings=bindings, engine="test", exit=0, complete=True, passed=True,
                       raw_report=raw.name, report_sha256=cs.sha(raw))
            if name == "lvs":
                row.update(match=True, connections=self.profile["connections"], blackboxes=[], scope="full_device")
            elif name == "timing":
                row.update(corners={n: dict(setup_ns=0, hold_ns=0.1, clocks=1, inputs=2, outputs=1,
                                            expected_nets=7, annotated_nets=7, unconstrained=0)
                                    for n in self.profile["spef"]})
            else:
                row["count"] = 0
            (self.root / f).write_text(json.dumps(row))
        self.markers = ""
        self.diff = {}
        self.approval = dict(rule="r1", cell="pad", values=["box: (0,0;1,1)"], limit=1, reviewer="layout team",
                             reason="documented IO exception", id="wa-1", expires="2099-12-31",
                             deck_sha256=cs.sha(self.root / "drc.deck"), gds_sha256=cs.sha(chip))

    def change(self, name, edit):
        path = self.root / (name + ".json")
        data = cs.read(path)
        edit(data)
        path.write_text(json.dumps(data))

    def evaluate(self):
        (self.root / "profile.json").write_text(json.dumps(self.profile))
        def check(ctx, chip, *, top):
            self.assertEqual(top, "chip")
            self.assertEqual(chip, self.assembly.checkpoint)
            report = self.root / "markers.xml"
            report.write_text(f"<report-database><top-cell>{top}</top-cell><items>{self.markers}</items></report-database>")
            return dict(count=self.markers.count("<item>"), report=str(report))
        with patch("sipath.signoff.drc", side_effect=check), patch("sipath.signoff.density", side_effect=check), \
                patch("sipath.signoff._runner"), patch("sipath.tools.klayout.batch"):
            (self.root / "chip_xor.json").write_text(json.dumps(dict(layers_compared=3, differences=self.diff)))
            cs.chip_signoff(self.ctx)
        return {k.removeprefix("release_"): v["status"] for k, v in self.ctx.outputs["checks"].items()}

    def test_exact_assembly_and_offline_evidence(self):
        params.check("chip_signoff", self.ctx.params)
        self.assertIn("chip_gds", steps.STEPS["chip_signoff"].requires)
        self.assertEqual(self.evaluate(), dict.fromkeys(["antenna", "erc", "drc", "density", "lvs", "timing", "xor"],
                                                       "passed"))
        self.assertTrue(self.ctx.metrics["chip_signoff_pass"])
        self.assertIsNotNone(scores.auto(self.ctx.metrics))
        a = SimpleNamespace(dir=str(self.root), outputs=self.ctx.outputs, checkpoint=None, id="proof.0")
        a.artifacts = scheduler.artifact_digests(a)
        self.assertIsNone(scheduler.artifacts_changed(a))
        chain = [dict(id="final.0", step="final", operation="integrate", kind="tool", outputs=self.assembly.outputs)]
        # A clean wrapper cannot be presented as chip signoff.
        self.assertIn("chip_signoff", str(verdict._verify_chain(chain, "completed", [])["omitted"]))
        chain.append(dict(id=a.id, step="proof", parent="final.0", operation="chip_signoff",
                          outputs=a.outputs, kind="tool", artifacts=a.artifacts))
        self.assertEqual(verdict._verify_chain(chain, "completed", [])["verification"], "passed")
        (self.root / "ss.spef").write_text("substituted")
        self.assertIsNotNone(scheduler.artifacts_changed(a))
        self.assertEqual(verdict._verify_chain(chain, "completed", [])["verification"], "inconclusive")
        self.assertEqual(self.evaluate()["timing"], "inconclusive")

    def test_flow_preserves_inconclusive_release(self):
        from sipath import demo
        from .common import Design, sky130hd

        def assembly(ctx):
            chip = ctx.path("chip.gds")
            Path(chip).write_text("assembled")
            ctx.outputs.update(self.assembly.outputs, checkpoint=chip, chip_gds=chip)
            ctx.metrics["chip_check_pass"] = True
        assembly.tool = True
        assembly.declared_as = "integrate"
        assembly.provides = {"chip_gds"}
        assembly.requires = set()
        flow = scheduler.Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"),
                              sky130hd("/p"), str(self.root / "flow"), demo.fake_factory(), validate_inputs=False)
        parent = flow.step("integrate", assembly).selected
        release = flow.step("proof", steps.STEPS["chip_signoff"], parent=parent, variants=[self.ctx.params])
        self.assertTrue(Path(release.selected.checkpoint).is_file())
        self.assertEqual(verdict.exit_code(flow.verification()), 3)

    def test_a_late_report_is_read_on_resume(self):
        from sipath import demo
        from .common import Design, sky130hd

        def assembly(ctx):
            chip = ctx.path("chip.gds")
            Path(chip).write_text("assembled")
            ctx.outputs.update(self.assembly.outputs, checkpoint=chip, chip_gds=chip)
            ctx.metrics["chip_check_pass"] = True
        assembly.tool, assembly.declared_as = True, "integrate"
        assembly.provides, assembly.requires = {"chip_gds"}, set()

        def clean(ctx, chip, *, top):
            report = Path(ctx.path("markers.xml"))
            report.write_text(f"<report-database><top-cell>{top}</top-cell><items/></report-database>")
            return dict(count=0, report=str(report))

        def same(ctx, *_, **__):
            Path(ctx.path("chip_xor.json")).write_text(json.dumps(dict(layers_compared=3, differences={})))
        pdk = sky130hd("/p")
        pdk.signoff = dict(pdk.signoff or {}, **self.ctx.pdk.signoff)
        (self.root / "profile.json").write_text(json.dumps(self.profile))

        def run(resume):
            flow = scheduler.Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), pdk,
                                  str(self.root / "flow"), demo.fake_factory(), validate_inputs=False, resume=resume)
            parent = flow.step("integrate", assembly).selected
            with patch("sipath.signoff.drc", side_effect=clean) as drc, patch("sipath.signoff.density", side_effect=clean), \
                    patch("sipath.signoff._runner"), patch("sipath.tools.klayout.batch", side_effect=same):
                result = flow.step("proof", steps.STEPS["chip_signoff"], parent=parent, variants=[self.ctx.params])
            return result.selected.outputs["checks"]["release_timing"]["status"], drc.call_count
        (self.root / "timing.json").rename(self.root / "late.json")
        self.assertEqual(run(False), ("inconclusive", 1))
        (self.root / "late.json").rename(self.root / "timing.json")
        self.assertEqual(run(True), ("passed", 1))
        self.assertEqual(run(True), ("passed", 0))  # a settled result is reused

    def test_coverage_and_failures(self):
        self.change("timing", lambda x: x["corners"]["ss"].update(hold_ns=-0.01))
        self.change("lvs", lambda x: x["connections"]["pads"].update(pad1="rst", pad2="clk"))
        self.change("antenna", lambda x: x.update(count=2))
        self.change("erc", lambda x: x.update(exit=4))
        self.diff = {"1/0": {"polygons": 1}}
        results = self.evaluate()
        for name in ("timing", "lvs", "antenna", "xor"):
            self.assertEqual(results[name], "failed")
        self.assertEqual(results["erc"], "inconclusive")
        self.assertFalse(self.ctx.metrics["chip_signoff_pass"])
        self.assertIsNotNone(scores.auto(self.ctx.metrics))
        self.change("timing", lambda x: x["corners"].pop("ff"))
        self.change("lvs", lambda x: x.update(blackboxes=["ram"], scope="boundary"))
        self.change("antenna", lambda x: x.update(top="wrapper"))
        (self.root / "erc.rpt").unlink()
        results = self.evaluate()
        for name in self.profile["reports"]:
            self.assertEqual(results[name], "inconclusive")

    def test_assembly_scope_and_required_inputs(self):
        self.profile["gds_sha256"] = "wrong"
        self.assertEqual(self.evaluate(), {"evidence": "inconclusive"})
        self.profile["gds_sha256"] = cs.sha(self.assembly.checkpoint)
        del self.profile["reports"]["erc"]
        self.assertEqual(self.evaluate(), {"evidence": "inconclusive"})
        self.profile["reports"]["erc"] = "erc.json"
        (self.root / "a.gds").write_bytes(Path(self.assembly.checkpoint).read_bytes())
        self.assertEqual(self.evaluate(), {"evidence": "inconclusive"})
        self.assertIn("copy of the final stream", self.ctx.outputs["checks"]["release_evidence"]["detail"])
        self.assembly.outputs["chipcheck"]["tops"] = ["other"]
        self.assertEqual(self.evaluate(), {"evidence": "inconclusive"})
        Path(self.assembly.checkpoint).write_text("changed")
        with self.assertRaisesRegex(ValueError, "intact integrate"):
            self.evaluate()

    def test_conflicting_erc_log_and_moved_io_limit(self):
        raw = self.root / "erc.rpt"
        raw.write_text("[WARNING] ERC check failed (stat=4), see OEB_check.log")
        self.change("erc", lambda x: x.update(report_sha256=cs.sha(raw)))
        self.profile["expected_io"]["inputs"] = 3
        result = self.evaluate()
        self.assertEqual(result["erc"], "inconclusive")
        self.assertEqual(result["timing"], "failed")

    def test_waivers(self):
        self.markers = ("<item><category>r1</category><cell>pad</cell><values>"
                        "<value>box: (0,0;1,1)</value></values></item>")
        self.profile["waivers"] = {"drc": [self.approval]}
        self.assertEqual(self.evaluate()["drc"], "passed")
        self.assertEqual(cs.read(self.ctx.outputs["chip_signoff"])["results"]["drc"]["trace"],
                         [{"marker": 0, "approval": "wa-1"}])
        self.markers *= 2
        self.assertEqual(self.evaluate()["drc"], "failed")
        self.markers = self.markers.replace("1,1", "3,3")
        self.assertEqual(self.evaluate()["drc"], "failed")
        for key in ("gds_sha256", "deck_sha256", "expires", "reviewer"):
            self.profile["waivers"]["drc"] = [dict(self.approval, **{key: ""})]
            self.assertEqual(self.evaluate()["drc"], "inconclusive")
        self.assertTrue(verdict.waiver_expired({"chip_signoff": "report", "waiver_expiry": "2000-01-01"}))
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            cs.waive([self.approval], [self.approval, dict(self.approval, id="second")],
                     self.approval["gds_sha256"], self.approval["deck_sha256"], date(2026, 1, 1))

    def test_timing_and_supply_controls(self):
        data = cs.read(self.root / "timing.json")["corners"]
        for key in ("annotated_nets", "inputs", "outputs", "clocks"):
            self.assertTrue(cs.check_timing(data, dict(data, ff=dict(data["ff"], **{key: 0})),
                                            self.profile["expected_io"]))
        for value in (True, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                cs.check_timing(data, dict(data, ff=dict(data["ff"], setup_ns=value)), self.profile["expected_io"])
        expected = self.profile["connections"]
        for rails in (dict(a="vss", b="vss"), dict(a="vdd")):
            self.assertTrue(cs.check_connections(expected, dict(expected, supplies=rails)))
