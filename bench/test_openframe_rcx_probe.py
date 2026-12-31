"""Offline tests for the OpenFrame same-width control and its measurement."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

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
                      WIRE.replace("GPIOI", "GPIOD")):
            with self.assertRaises(ValueError):
                probe.controls(wrong)

    def test_shapes_are_mandatory_and_identical(self):
        log = "BOX F8 met3 50 10 450 310\nBOX net7 met2 20 10 160 980\n"
        watch = ("F8", "net7")
        boxes = probe.geometry(log, watch)
        for change in (log.replace("310", "340"), log.replace("net7", "other"), ""):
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
                          SPEF.replace("c d 10", "a d 10")):
                file.write_text(wrong)
                with self.assertRaises(ValueError):
                    probe.pair_ff(file)

    def test_delta_units_and_direction(self):
        def case(c, s):
            return {"mutual_ff": c, "boxes": ["verified"], "slack_ns": {"gpio[12]": {"hold_ns": s}}}
        result = probe.compare(case(4, 0.05), case(3.5, 0.052))
        self.assertEqual(result["explicit_minus_implicit_ff"], -0.5)
        self.assertEqual(result["explicit_minus_implicit_ps"], {"gpio[12]": {"hold": 2}})
