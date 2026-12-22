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
