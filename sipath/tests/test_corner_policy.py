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
