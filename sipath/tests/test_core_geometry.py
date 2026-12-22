import unittest

from sipath import designfile, schema
from sipath.tests.common import sky130hd
from sipath.tools.openroad import tcl
from sipath.tools.openroad.ops.macros import cut_rows


class CoreGeometry(unittest.TestCase):
    def setUp(self):
        self.pdk = sky130hd("/p")
        self.base = dict(name="d", pdk="sky130A", top="top", mode="macro", netlist="n.v", sdc="c.sdc")
        self.m = dict(bottom=5.44, top=5.44, left=5.98, right=5.98)

    def emit(self, **kw):
        return tcl.floorplan_die(self.pdk, designfile.design_from_dict(dict(self.base, **kw), "."))

    def test_four_sides(self):
        cmd = self.emit(core_margins=self.m, core_utilization=0.35,
                        row_rules=dict(additional_sites=["second"], flip_sites=[self.pdk.site],
                                       obstructions=[[12, 18, 15, 20]]))
        self.assertIn("-core_space {5.44 5.44 5.98 5.98}", cmd)
        self.assertIn("-additional_sites {second} -flip_sites", cmd)
        self.assertLess(cmd.index("dbBlockage_create"), cmd.index("initialize_floorplan"))
        self.assertIn("-core_space 4 ", self.emit(core_margin=4, core_utilization=0.3))

    def test_off_center(self):
        die = [10, 20, 130, 80]
        rect = [12, 24, 127, 75]
        self.assertEqual(self.emit(die=die, core_area=rect),
                         self.emit(die=die, core_margins=dict(bottom=4, top=5, left=2, right=3)))
        self.assertIn("-core_area {12 24 127 75}", self.emit(die=die, core_area=rect))
        from unittest.mock import Mock
        s = Mock()
        cut_rows(s, 3, 6, 5)
        s.run.assert_called_once_with("cut_rows -halo_width_x 3 -halo_width_y 5 -row_min_width 6")

    def test_conflicts(self):
        for bad in [dict(core_margin=0, core_margins=self.m), dict(core_area=[0, 0, 1, 1]),
                    dict(core_margins=self.m, floorplan_def="t.def"), dict(core_margins={"top": 2}),
                    dict(core_margins=dict(self.m, right=float("nan"))), dict(row_rules={"halo_y": -1}),
                    dict(core_margins=self.m, die=[0, 0, 10, 10]),
                    dict(core_area=[0, 0, 5, 5], die=[2, 2, 9, 9])]:
            with self.assertRaises(ValueError, msg=str(bad)):
                schema.validate(dict(self.base, **bad))
        with self.assertRaises(ValueError):
            self.emit(row_rules=dict(flip_sites=["unknown"]), core_utilization=0.3)

    def test_site_definitions_and_loaded_sites(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from sipath.tools.openroad.ops import floorplan as fp

        with tempfile.TemporaryDirectory() as tmp:
            lef = Path(tmp) / "sites.lef"
            lef.write_text("SITE known\n  CLASS CORE ;\nEND known\n  SITE referenced ;\n")
            self.pdk.tech_lef = self.pdk.cell_lef = str(lef)
            d = designfile.design_from_dict(dict(self.base, core_utilization=0.35,
                                                 row_rules=dict(additional_sites=["referenced"])), ".")
            with self.assertRaisesRegex(ValueError, "unknown LEF sites.*referenced"):
                d.resolve(self.pdk)
            d.row_rules = dict(additional_sites=["known"], flip_sites=["known"])
            d.resolve(self.pdk)
            s = Mock()
            s.value.return_value = self.pdk.site
            with self.assertRaisesRegex(ValueError, "missing from loaded LEFs.*known"):
                fp.floorplan_die(s, self.pdk, d)
            s.run.assert_not_called()
            s.value.return_value += " known"
            fp.floorplan_die(s, self.pdk, d)
            s.run.assert_called_once()

    def test_relative_blockages_and_unused_settings(self):
        from unittest.mock import Mock
        from sipath.tools.openroad.ops import floorplan as fp

        for message, kw in [
            ("core_margins", dict(die=[0, 0, 10, 10], core_margins=self.m)),
            ("core_margin: no positive", dict(core_margin=6, die=[0, 0, 10, 10])),
            ("core_margin: no positive", dict(core_margin=6, die=[0, 0, 10, 10], row_rules={"min_width": 1})),
            ("obstructions", dict(core_utilization=0.35, row_rules=dict(obstructions=[[5, 8, 3, 4]]))),
        ]:
            with self.assertRaisesRegex(ValueError, message):
                schema.validate(dict(self.base, **kw))
        d = designfile.design_from_dict(dict(self.base, core_utilization=0.35,
                                             row_rules=dict(obstructions=[[5, 8, 102, 20]])), ".")
        s = Mock()
        s.value.side_effect = ["1000", "0 0 100000 80000"]
        with self.assertRaisesRegex(ValueError, "realized die"):
            fp.floorplan_die(s, self.pdk, d)

    def test_row_pruning_in_floorplan(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from sipath.steps.floorplan import floorplan
        from sipath.tools.openroad.ops import db, floorplan as fp

        d = designfile.design_from_dict(dict(self.base, die=[0, 0, 100, 90],
                                             row_rules=dict(min_width=20)), ".")
        ctx = SimpleNamespace(design=d, pdk=self.pdk, session=Mock(), outputs={}, metrics={})
        ctx.session.value.return_value = "4"
        with (patch.object(fp, "floorplan_die"), patch.object(fp, "place_pins"),
              patch("sipath.macroplace.row_min_width", return_value=29.22),
              patch.object(db, "dbu", return_value=1000),
              patch.object(db, "row_count", return_value=26) as rows,
              patch.object(fp, "core_box", return_value=["0", "0", "99000", "87000"])):
            floorplan(ctx)
            self.assertIn("< 29220", ctx.session.value.call_args.args[0])
            self.assertEqual(ctx.metrics, dict(rows=26, rows_pruned=4))
            self.assertEqual(ctx.outputs["row_prune_min_um"], 29.22)
            self.assertEqual(ctx.outputs["core_geometry"]["core_dbu"], [0, 0, 99000, 87000])
            rows.return_value = 0
            d.row_rules["min_width"] = 35
            with self.assertRaisesRegex(ValueError, "removed all rows"):
                floorplan(ctx)
            self.assertIn("< 35000", ctx.session.value.call_args.args[0])

    def test_legacy_halos_report_once_without_changing_floorplan(self):
        import tempfile
        import warnings
        from unittest.mock import Mock, patch
        from sipath import report

        data = dict(self.base, core_utilization=0.35, row_rules=dict(halo_x=4, halo_y=5))
        schema.validate(data)
        d = designfile.design_from_dict(data, ".")
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            d.resolve(self.pdk)
            d.resolve(self.pdk)
        self.assertFalse(any("halo_" in str(w.message) for w in seen))
        note, = d.floorplan_notes()
        self.assertRegex(note, "halo_x.*halo_y.*no macros")
        runner = Mock()
        runner.provenance.return_value = {}
        with (tempfile.TemporaryDirectory() as root, patch.object(designfile, "load_pdk", return_value=self.pdk),
              patch("sipath.scheduler.Flow") as flow, patch("sipath.toolchain.require_pdk", return_value=None)):
            plan = designfile.plan(d, flow_steps=[dict(step="floorplan")])
            self.assertEqual(designfile.plan_text(plan).count(note), 1)
            with self.assertLogs("sipath", "WARNING") as log:
                designfile.build(d, root, runner)
            self.assertEqual(sum(note in line for line in log.output), 1)
            graph = dict(design=d.name, pdk=self.pdk.name, provenance=flow.call_args.kwargs["provenance"])
            md = report.markdown(root, report.collect(root, graph))
            self.assertEqual(md.count(note), 1)
            self.assertEqual(report.to_html(md, d.name).count(note), 1)
        self.assertEqual(tcl.floorplan_die(self.pdk, d), self.emit(core_utilization=0.35))
        d.row_rules = {"halo_y": 0}
        self.assertNotIn("halo_x", d.floorplan_notes()[0])
        d.macros = [object()]
        self.assertEqual(d.floorplan_notes(), [])
        with self.assertRaisesRegex(ValueError, "halo_y"):
            schema.validate(dict(data, row_rules=dict(halo_y=-1)))

    def test_failed_step_validation_retains_plan_notes(self):
        d = designfile.design_from_dict(dict(self.base, core_utilization=0.35,
                                             row_rules=dict(halo_x=4, halo_y=5)), ".")
        d.pdk = self.pdk
        halo, = d.floorplan_notes()
        for explore in (False, True):
            with self.subTest(explore=explore):
                plan = designfile.plan(d, flow_steps=[dict(step="unknown_stage")], explore=explore)
                text = designfile.plan_text(plan)
                self.assertEqual((plan["steps"], plan["attempts"]), ([], 0))
                self.assertIn("unknown_stage", plan["problems"][0])
                self.assertIn("problem: unknown step", text)
                self.assertEqual(plan["notes"].count(halo), 1)
                self.assertEqual(text.count(halo), 1)
                self.assertEqual(text.count("No placement PPA estimate"), int(explore))

    def test_scalar_margin_without_row_rules_must_leave_positive_core(self):
        for margin in (5, 6):
            with self.assertRaisesRegex(ValueError, "core_margin: no positive core"):
                schema.validate(dict(self.base, die=[0, 0, 10, 20], core_margin=margin))
        schema.validate(dict(self.base, die=[0, 0, 10, 20], core_margin=4))

    def test_mixed_case_site_declarations(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from sipath.lef import site_names
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cells.lef"
            path.write_text("Site CoreSite   # declaration\n  CLASS CORE ;\nEND CoreSite\n"
                            "site OtherSite\nEND OtherSite\nSite reference ;\n")
            self.assertEqual(site_names((path,)), {"CoreSite", "OtherSite"})
            self.pdk.cell_lef = self.pdk.tech_lef = str(path)
            d = designfile.design_from_dict(dict(self.base, core_utilization=0.35,
                                                 row_rules=dict(additional_sites=["coresite"])), ".")
            with self.assertRaisesRegex(ValueError, "unknown LEF sites.*coresite"):
                d.resolve(self.pdk)
