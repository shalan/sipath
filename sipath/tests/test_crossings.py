"""Signals between power domains (#740): what the libraries declare, the check of every crossing, and the buffers of
the layout tools. The cells are small ones written here; ``Island`` repeats the ticket's cases on Sky130's own."""
from __future__ import annotations

import json
import os
import re
import tempfile
import types
import unittest
from pathlib import Path

import yaml

from sipath import crossings as cx, libpower as lp, power_domains as pd, schema
from sipath.design import MissingInput
from sipath.netlist import parse_verilog
from sipath.power_domains import Domain, Intent
from sipath.tests.test_power_domains import EXAMPLES, PowerDomainCase, two_rail

REF = Path(os.path.expanduser(os.environ.get("PDK_ROOT", "~/.ciel"))) / "sky130A" / "libs.ref"

PG = """    pg_pin (VPWR) { pg_type : primary_power; voltage_name : "VPWR"; }
    pg_pin ("VPB") { pg_type : "nwell"; voltage_name : "VPB"; }
    pg_pin (VGND) { pg_type : "primary_ground"; voltage_name : "VGND"; }
"""
SECOND = '    pg_pin (VSEC) { pg_type : "backup_power"; voltage_name : "VLOW"; }\n'


def pin(name, way, extra="", supply="VPWR"):
    rail = f'related_power_pin : "{supply}"; related_ground_pin : "VGND";' if supply else ""
    return f'    pin ("{name}") {{ direction : "{way}"; {rail} {extra} timing () {{ related_pin : "A"; }} }}\n'


def shifter(name, kind, low, high, extra=""):
    """A level shifter: A on VSEC (up) or VPWR (down), X on the other."""
    up = kind == "LH"
    a, x = ("VSEC", "VPWR") if up else ("VPWR", "VSEC")
    level = "VLOW" if up else "VPWR"
    return (f'  cell ("{name}") {{ is_level_shifter : true; level_shifter_type : "{kind}";\n'
            f'    input_voltage_range ({low}); output_voltage_range ({high});\n{PG}{SECOND}'
            + pin("A", "input", f'level_shifter_data_pin : true; input_signal_level : "{level}";', a)
            + pin("X", "output", "", x) + extra + "  }\n")


LIB = f"""/* cell ("ghost") {{ }} */
library ("small") {{
  voltage_unit : "1V";
  voltage_map ("VPWR", 1.8); voltage_map ("VLOW", 1.8);
  input_voltage (wide) {{ vil : 0.3; vih : 1.2; vimin : 0; vimax : 3.6; }}
  cell ("buf") {{ {PG}{pin("A", "input")}{pin("X", "output")}  }}
  cell ("hot") {{ {PG}{pin("A", "input", 'input_voltage : "wide";')}{pin("X", "output")}  }}
  cell ("scan") {{ {PG}{pin("D", "input")}{pin("M", "internal")}{pin("Q", "output")}
    test_cell () {{ pin ("D") {{ direction : "output"; }} pin ("Q") {{ direction : "input"; }} }} }}
  cell ("iso") {{ is_isolation_cell : true; {PG}{pin("A", "input", "isolation_cell_data_pin : true;")}"""\
    f"""{pin("EN", "input", "isolation_cell_enable_pin : true;")}{pin("X", "output")}  }}
{shifter("up", "LH", "1.2, 2.0", "1.6, 5.5")}{shifter("down", "HL", "1.6, 5.5", "1.2, 2.0")}\
{shifter("up_en", "LH", "1.2, 2.0", "1.6, 5.5", pin("EN", "input", "level_shifter_enable_pin : true;"))}\
{shifter("bare", "LH", "low, high", "1.6, 5.5")}
  cell ("ram") {{ {PG}{SECOND}
    bus ("D") {{ direction : "input"; related_power_pin : "VSEC"; pin ("D[1:0]") {{ capacitance : 1; }} }}
    bus ("Q") {{ direction : "output"; pin ("Q[0]") {{ related_power_pin : "VPWR"; }} }} }}
}}
"""
SUPPLY = {"VPWR": "POWER", "VPB": "POWER", "VGND": "GROUND"}
SHAPES = {"buf": ("CORE", "A:INPUT X:OUTPUT", ()), "hot": ("CORE", "A:INPUT X:OUTPUT", ()),
          "iso": ("CORE", "A:INPUT EN:INPUT X:OUTPUT", ()), "up": ("CORE", "A:INPUT X:OUTPUT", ("VSEC",)),
          "down": ("CORE", "A:INPUT X:OUTPUT", ("VSEC",)), "up_en": ("CORE", "A:INPUT EN:INPUT X:OUTPUT", ("VSEC",)),
          "bare": ("CORE", "A:INPUT X:OUTPUT", ("VSEC",)), "ram": ("BLOCK", "D[0]:INPUT D[1]:INPUT Q[0]:OUTPUT", ("VSEC",)),
          "diode": ("CORE ANTENNACELL", "D:INPUT", ()), "adc": ("BLOCK", "EN:INPUT CMP:OUTPUT", ("VSEC",)),
          "pad": ("PAD INOUT", "PAD:INOUT IN:OUTPUT OUT:INPUT AMUX:INOUT", ("VSEC",)),
          "corner": ("ENDCAP TOPLEFT", "AMUX:INOUT", ("VSEC",))}


def lef_text() -> str:
    out = ""
    for name, (kind, pins, more) in SHAPES.items():
        out += f"MACRO {name}\n  CLASS {kind} ;\n"
        for p, use in {**SUPPLY, **dict.fromkeys(more, "POWER")}.items():
            out += f"  PIN {p}\n    DIRECTION INOUT ;\n    USE {use} ;\n  END {p}\n"
        for p, way in (x.split(":") for x in pins.split()):
            out += f"  PIN {p}\n    DIRECTION {way} ;\n    USE SIGNAL ;\n  END {p}\n"
        out += f"END {name}\n"
    return out


class CrossingCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.dir.cleanup)
        cls.lib, cls.lef = (os.path.join(cls.dir.name, n) for n in ("small.lib", "small.lef"))
        for path, text in ((cls.lib, LIB), (cls.lef, lef_text())):
            with open(path, "w") as f:
                f.write(text)

    @staticmethod
    def intent(low=1800, high=3300, on=(), **kw):
        """Domains lv (the core, VL) and hv (block u_h, VH); ``on``: those that are always on."""
        rules = {d: [("^VPWR$|^VPB$", s), ("^VGND$", "VSS")] for d, s in (("lv", "VL"), ("hv", "VH"))}
        dom = {"lv": Domain("lv", "VL", "VSS", low, "lv" in on), "hv": Domain("hv", "VH", "VSS", high, "hv" in on, ["u_h"])}
        for k, v in kw.items():
            name, _, what = k.partition("_")
            setattr(dom[name], what, v)
        return Intent(dom, "lv", rules, {}, [])

    LV, HV = (f".VPWR({s}), .VPB({s}), .VGND(VSS)" for s in ("VL", "VH"))

    def check(self, body, intent=None, ports="input a, output z", **kw):
        m = parse_verilog(f"module t ({ports}, inout VL, VH, VSS);\n{body}\nendmodule\n", header_ports=True)
        cells = lp.cells({i.cell for i in m.instances}, [self.lib], [self.lef])
        kw.setdefault("powered", True)
        return cx.check(intent or self.intent(), m, cells, **kw)

    def problems(self, body, *args, **kw):
        return self.check(body, *args, **kw)["problems"]


class Library(CrossingCase):
    def cells(self, *names):
        got = lp.cells(names, [self.lib], [self.lef])
        return [got[n] for n in names]

    def test_supplies_directions_and_ranges(self):
        up, down, buf = self.cells("up", "down", "buf")
        self.assertEqual((up.shifts, down.shifts, buf.shifts, buf.crossing, up.crossing), ("LH", "HL", "", False, True))
        a, x = up.pins["A"], up.pins["X"]
        self.assertEqual((a.direction, a.power, a.ground, a.level, a.range, a.shifter),
                         ("input", "VSEC", "VGND", "VSEC", (1200, 2000), "data"))
        self.assertEqual((x.direction, x.power, x.level, x.range), ("output", "VPWR", None, (1600, 5500)))
        self.assertEqual(up.supplies, {**SUPPLY, "VSEC": "POWER"})
        self.assertEqual((up.main, up.nominal), (("VPWR", "VSEC"), {"VPWR": 1800, "VSEC": 1800}))
        self.assertEqual(self.cells("hot")[0].pins["A"].accepts, (1200, 3600))
        self.assertIsNone(self.cells("bare")[0].pins["A"].range)  # an expression is no limit

    def test_isolation(self):
        iso, up_en = self.cells("iso", "up_en")
        self.assertEqual((iso.isolates, iso.crossing, iso.pins["A"].isolation, iso.pins["EN"].isolation),
                         (True, True, "data", "enable"))
        self.assertEqual(up_en.pins["EN"].shifter, "enable")

    def test_a_scan_cells_test_description_and_internal_pins_do_not_count(self):
        d = lp.liberty([self.lib], {"scan"})["scan"].pins
        self.assertEqual({n: (p.direction, p.power) for n, p in d.items()}, {"D": ("input", "VPWR"), "Q": ("output", "VPWR")})

    def test_buses_and_what_only_the_lef_has(self):
        ram, diode, adc = self.cells("ram", "diode", "adc")
        self.assertEqual([(ram.pin(p).direction, ram.pin(p).power) for p in ("D[1]", "Q[0]")],
                         [("input", "VSEC"), ("output", "VPWR")])
        self.assertIsNone(ram.pin("CLK"))
        self.assertEqual((diode.liberty, diode.kind), (False, "CORE ANTENNACELL"))
        self.assertEqual((adc.pins["CMP"].direction, adc.pins["CMP"].power), ("output", None))

    def test_the_first_library_with_a_cell_counts_and_a_changed_file_is_read_again(self):
        other = os.path.join(self.dir.name, "other.lib")
        with open(other, "w") as f:
            f.write(LIB.replace("1.2, 2.0", "0.9, 1.1"))
        self.assertEqual(lp.liberty([other, self.lib], {"up"})["up"].pins["A"].range, (900, 1100))
        self.assertEqual(sorted(lp.liberty([self.lib])), ["bare", "down", "iso", "up", "up_en"])
        with open(other, "w") as f:
            f.write(LIB.replace("1.2, 2.0", "0.95, 1.1"))
        self.assertEqual(lp.liberty([other], {"up"})["up"].pins["A"].range, (950, 1100))


class Crossings(CrossingCase):
    """The ticket's cases on two cells, src (1.8 V) and dst (3.3 V), and what stands between them."""
    UP = "up s (.A(n), .X(m), .VSEC(VL), %s);\n"

    def pair(self, middle, src=None, dst=None, net="m"):
        return f"buf src (.A(a), .X(n), {src or self.LV});\n{middle}buf dst (.A({net}), .X(q), {dst or self.HV});\n"

    def test_legal_both_ways(self):
        body = self.pair(self.UP % self.HV) + (f"down d (.A(q), .X(r), .VSEC(VL), {self.HV});\nbuf back (.A(r), .X(z), {self.LV});")
        res = self.check(body)
        self.assertEqual((res["status"], res["findings"]), ("passed", []))
        self.assertEqual([(c["cell"], c["kind"], c["status"]) for c in res["crossing_cells"]],
                         [("s", "LH", "qualified"), ("d", "HL", "qualified")])
        self.assertEqual(res["same_supply"], 6)  # each net's two ends are on one supply: the shifters translate inside

    def test_missing_shifter(self):
        res = self.check(self.pair("", net="n"))
        self.assertEqual(res["problems"], {"missing_level_shifter": 1})
        f = res["findings"][0]
        self.assertEqual(f["driver"], {"pin": "src/X", "master": "buf", "domain": "lv", "supply": "VL", "millivolts": 1800})
        self.assertEqual(f["receiver"], {"pin": "dst/A", "master": "buf", "domain": "hv", "supply": "VH", "millivolts": 3300})
        self.assertEqual((f["net"], f["needs"]), ("n", "level_shifter"))
        self.assertEqual(res["interfaces"], [{"from": "lv", "to": "hv", "kind": "low_to_high", "status": "failed", "count": 1}])
        offers = lp.liberty([self.lib])
        self.assertEqual(cx.candidates(f, offers), ["up", "up_en"])
        back = self.check(self.pair("", self.HV, self.LV, "n"))
        self.assertEqual(back["interfaces"][0]["kind"], "high_to_low")
        self.assertEqual(cx.candidates(next(f for f in back["findings"] if f["net"] == "n"), offers), ["down"])
        near = {"needs": "level_shifter", "driver": {"millivolts": 1800}, "receiver": {"millivolts": 1900}}
        self.assertEqual(cx.candidates(near, offers), ["up", "up_en"])  # down's ranges fit too, its direction does not

    def test_reversed_direction(self):
        down = f"down s (.A(n), .X(m), .VSEC(VL), {self.HV});\n"
        self.assertEqual(self.problems(self.pair(down)), {"reversed_level_shifter": 1})
        f = self.check(self.pair(down))["findings"][0]
        self.assertEqual((f["cell"], f["cell_master"], f["driver"]["pin"], f["receiver"]["pin"]), ("s", "down", "src/X", "dst/A"))
        # supplies exchanged: it shifts up from 3.3 V to 1.8 V
        self.assertIn("reversed_level_shifter", self.problems(self.pair(f"up s (.A(n), .X(m), .VSEC(VH), {self.LV});\n")))

    def test_unpowered_shifter(self):
        for conn, word in ((".VPWR(VH), .VPB(VH), .VGND(VSS)", "VSEC is on no supply"),
                           (".VSEC(), .VPWR(VH), .VPB(VH), .VGND(VSS)", "VSEC is on no supply"),
                           (".VSEC(VL), .VPWR(VSS), .VPB(VH), .VGND(VSS)", "VPWR is on VSS"),
                           (".VSEC(VL), .VPWR(VH), .VPB(VH), .VGND(gnd2)", "VGND is on gnd2"),
                           (".VSEC(VL), .VPWR(VH), .VPB(VH), .VGND(VL)", "VGND is on VL")):
            with self.subTest(conn):
                res = self.check(self.pair(f"up s (.A(n), .X(m), {conn});\n"))
                self.assertEqual(res["problems"], {"unpowered_crossing_cell": 1})
                self.assertIn(word, res["findings"][0]["detail"])

    def test_shorts(self):
        legal = self.pair(self.UP % self.HV)
        for name, body, word in (("two outputs", legal.replace(".X(q)", ".X(n)"), "both drive"),
                                 ("supplies", legal + "assign VH = VL;", "are one net"),
                                 ("output on a supply", legal.replace(".X(q)", ".X(VH)"), "dst/X drives supply VH"),
                                 ("output on a ground", legal.replace(".X(q)", ".X(VSS)"), "dst/X drives supply VSS")):
            with self.subTest(name):
                res = self.check(body)
                self.assertEqual((res["status"], res["problems"]), ("failed", {"domain_short": 1}))
                self.assertIn(word, res["findings"][0]["detail"])
        same = f"buf p (.A(a), .X(n), {self.LV});\nbuf q (.A(a), .X(n), {self.LV});\nbuf r (.A(n), .X(z), {self.LV});"
        self.assertEqual(self.problems(same), {})  # one supply: not this check's

    def test_range(self):
        res = self.check(self.pair(self.UP % self.HV), self.intent(low=1100))
        self.assertEqual(res["problems"], {"level_shifter_out_of_range": 1})
        self.assertIn("A at 1100 mV, qualified from 1200 to 2000 mV", res["findings"][0]["detail"])
        self.assertEqual(self.problems(self.pair(self.UP % self.HV), self.intent(high=5600)), {"level_shifter_out_of_range": 1})
        self.assertEqual(self.problems(self.pair(self.UP % self.HV), self.intent(low=1200, high=5500)), {})
        # no stated range: only the voltage it was characterized at
        bare = f"bare s (.A(n), .X(m), .VSEC(VL), {self.HV});\n"
        self.assertEqual(self.problems(self.pair(bare)), {})
        res = self.check(self.pair(bare), self.intent(low=1700))
        self.assertEqual((res["status"], res["problems"]), ("inconclusive", {"unknown_limits": 1}))

    def test_shifter_on_the_wrong_supply(self):
        res = self.check(self.pair(self.UP % self.LV))
        self.assertEqual(res["problems"], {"wrong_supply_on_crossing_cell": 1})
        self.assertEqual((res["findings"][0]["cell"], res["findings"][0]["receiver"]["pin"]), ("s", "dst/A"))
        res = self.check(self.pair(self.UP % self.HV, src=self.HV))  # its 1.8 V input driven at 3.3 V
        self.assertEqual([(f["problem"], f["driver"]["pin"], f["receiver"]["pin"]) for f in res["findings"] if f["net"] == "n"],
                         [("wrong_supply_on_crossing_cell", "src/X", "s/A")])

    def test_declared_input_levels(self):
        body = f"buf src (.A(a), .X(n), {self.LV});\nhot dst (.A(n), .X(q), {self.HV});"
        res = self.check(body)
        self.assertEqual((res["status"], res["crossings"][0]["by"]), ("passed", {"level": "declared input levels"}))
        for low in (1100, 3700):
            self.assertEqual(self.problems(body, self.intent(low=low)), {"missing_level_shifter": 1})

    def test_every_driver_and_receiver_counts(self):
        body = self.pair("", net="n") + f"buf other (.A(n), .X(z), {self.LV});\nbuf third (.A(n), .X(y), {self.HV});"
        self.assertEqual(self.problems(body), {"missing_level_shifter": 2})
        self.assertEqual(self.problems(self.pair("assign k = n;\n", net="k")), {"missing_level_shifter": 1})

    def test_constants_and_tied_inputs(self):
        self.assertEqual(self.problems(f"buf t (.A(1'b1), .X(q), {self.HV});"), {})
        self.assertEqual(self.problems(f"buf t (.A(VSS), .X(q), {self.HV});"), {})
        self.assertEqual(self.problems(f"buf t (.A(VH), .X(q), {self.HV});"), {})
        res = self.check(f"buf t (.A(VL), .X(q), {self.HV});")
        self.assertEqual((res["problems"], res["findings"][0]["driver"]["master"]), ({"missing_level_shifter": 1}, "supply"))

    def test_ports(self):
        body = f"buf t (.A(a), .X(z), {self.HV});"
        self.assertEqual(self.problems(body), {"missing_level_shifter": 2})  # a port is at the core's level
        self.assertEqual(self.problems(body, self.intent(hv_signals=["a", "z"])), {})
        self.assertEqual(self.problems(body, self.intent(hv_signals=["a", "z", "b*"])), {"unused_signals": 1})
        res = self.check(body, self.intent(hv_signals=["a", "z"], lv_signals=["?"]))
        self.assertEqual(res["problems"]["signal_supply_conflict"], 2)
        self.assertIn("a: in the signals of lv (?) and hv (a)", [f["detail"] for f in res["findings"]])
        bus = "buf t0 (.A(a[0]), .X(z), %s);\nbuf t1 (.A(a[1]), .X(y), %s);" % (self.HV, self.HV)
        ports = "input [1:0] a, output z, output y"
        self.assertEqual(self.problems(bus, self.intent(hv_signals=["a[*]", "y", "z"]), ports), {})
        self.assertEqual(self.problems(bus, self.intent(hv_signals=["a[1]", "y", "z"]), ports), {"missing_level_shifter": 1})


class Isolation(CrossingCase):
    def body(self, middle, net):
        """A block that can be off (u_h, on VH) drives the core."""
        return f"buf \\u_h.src (.A(b), .X(n), {self.HV});\n{middle}buf dst (.A({net}), .X(z), {self.LV});\n"

    def test_off_while_the_receiver_is_on(self):
        it = self.intent(high=1800, on=["lv"])
        res = self.check(self.body("", "n"), it)
        self.assertEqual(res["problems"], {"missing_isolation": 1})
        self.assertEqual(cx.candidates(res["findings"][0], lp.liberty([self.lib])), ["iso"])
        iso = f"iso i (.A(n), .EN(a), .X(m), {self.LV});\n"
        res = self.check(self.body(iso, "m"), it)
        self.assertEqual((res["status"], res["crossings"][0]["by"]), ("passed", {"level": "same voltage", "isolation": "i"}))
        self.assertEqual(self.problems(self.body(iso.replace(self.LV, self.HV), "m"), it), {"wrong_supply_on_crossing_cell": 1})
        # the enable must be alive too: it is no isolated pin
        res = self.check(self.body(iso.replace(".EN(a)", ".EN(n)"), "m"), it)
        self.assertEqual((res["problems"], res["findings"][0]["receiver"]["pin"]), ({"missing_isolation": 1}, "i/EN"))
        self.assertIn("the enable must work while VH is off", res["findings"][0]["detail"])

    def test_no_need(self):
        for name, it in (("both switched together", self.intent(high=1800)), ("driver on", self.intent(high=1800, on=["hv"])),
                         ("both on", self.intent(high=1800, on=["lv", "hv"]))):
            with self.subTest(name):
                self.assertEqual(self.problems(self.body("", "n"), it), {})

    def test_shifter_from_a_supply_that_can_be_off(self):
        body = f"buf src (.A(a), .X(n), {self.LV});\n%s s (.A(n), .X(m), .VSEC(VL)%s, {self.HV});\nbuf dst (.A(m), .X(q), {self.HV});"
        it = self.intent(on=["hv"], hv_signals=["en"])
        ports = "input a, input en, output z"
        res = self.check(body % ("up", ""), it, ports.replace("input en, ", ""))
        self.assertEqual({f["problem"] for f in res["findings"]}, {"missing_isolation", "unused_signals"})
        self.assertEqual(self.problems(body % ("up_en", ", .EN(en)"), it, ports), {})
        # both of its supplies on: the enable is what isolates its data pin
        same, body2 = self.intent(high=1800, on=["hv"], hv_signals=["en"]), body.replace("VSEC(VL)", "VSEC(VH)")
        self.assertEqual(self.problems(body2 % ("up_en", ", .EN(en)"), same, ports), {})
        self.assertEqual(self.problems(body2 % ("up", ""), self.intent(high=1800, on=["hv"])), {"missing_isolation": 1})
        self.assertEqual(self.problems(body % ("up", ""), self.intent(on=["hv"]), direct=[
            {"from": "lv", "to": "hv", "without": ["isolation"], "nets": ["n"], "reason": "r"}]), {})


class Unknown(CrossingCase):
    ADC = "adc u_adc (.EN(n), .CMP(c), .VPWR(VL), .VPB(VL), .VSEC(VH), .VGND(VSS));\n"

    def body(self):
        return f"buf src (.A(a), .X(n), {self.LV});\n{self.ADC}buf dst (.A(c), .X(z), {self.LV});"

    def test_a_pin_the_library_does_not_place(self):
        res = self.check(self.body())
        self.assertEqual((res["status"], res["problems"]), ("inconclusive", {"unknown_supply": 1}))
        f = res["findings"][0]
        self.assertEqual((f["master"], f["pins"], f["instances"]), ("adc", ["CMP", "EN"], ["u_adc"]))
        self.assertEqual(self.problems(self.body(), self.intent(lv_signals=["u_adc/*"])), {})
        self.assertEqual(self.problems(self.body(), self.intent(lv_signals=["u_adc/EN"], hv_signals=["u_adc/CMP"])),
                         {"missing_level_shifter": 1})
        # an unknown limit is found first and still comes last
        res = self.check(self.body().replace(self.ADC, f"bare s (.A(n), .X(m), .VSEC(VL), {self.HV});\n").replace(
            ".A(c)", ".A(m)"), self.intent(low=1700))
        self.assertEqual([f["problem"] for f in res["findings"]], ["wrong_supply_on_crossing_cell", "unknown_limits"])
        # all its supply pins on one supply: no choice left
        self.assertEqual(self.problems(self.body().replace(".VSEC(VH)", ".VSEC(VL)")), {})

    def test_what_is_wrong_comes_before_what_is_unknown(self):
        res = self.check(self.body() + f"\nbuf bad (.A(n), .X(q), {self.HV});")
        self.assertEqual((res["status"], [f["problem"] for f in res["findings"]]),
                         ("failed", ["missing_level_shifter", "unknown_supply"]))

    def test_a_supply_pin_on_no_declared_supply(self):
        res = self.check(f"buf src (.A(a), .X(z), .VPWR(VX), .VPB(VX), .VGND(VSS));")
        self.assertEqual(res["problems"], {"unknown_supply": 1})
        self.assertIn("its supply pin VPWR is on VX", res["findings"][0]["detail"])

    def test_a_declaration_against_the_library(self):
        body = f"ram u_ram (.D({{a, a}}), .Q({{q}}), .VSEC(VL), {self.HV});"
        self.assertEqual(self.problems(body, self.intent(lv_signals=["u_ram/D[*]"])), {})
        self.assertEqual(self.problems(body, self.intent(hv_signals=["u_ram/D[*]"])), {"signal_supply_conflict": 2})

    def test_an_input_level_that_names_no_supply_pin(self):
        """A macro's library may give a voltage name its supply pins do not use: its supply decides."""
        m = parse_verilog(f"module t (input a, output z, inout VL, VH, VSS);\nbuf u (.A(a), .X(z), {self.LV});\nendmodule\n",
                          header_ports=True)
        cells = lp.cells({"buf"}, [self.lib], [self.lef])
        cells["buf"].pins["A"].level = "VCORE"
        self.assertEqual(cx.check(self.intent(), m, cells, powered=True)["problems"], {})

    def test_unknown_cells_and_pins(self):
        self.assertEqual(self.problems("what u (.A(a), .X(z));"), {"unknown_cell": 1})
        self.assertEqual(self.problems(f"buf u (.A(a), .Y(z), {self.LV});"), {"unknown_supply": 1})

    def test_diodes_and_the_pad_ring(self):
        diode = f"buf src (.A(a), .X(z), {self.LV});\ndiode d (.D(z), {self.HV});"
        self.assertEqual(self.problems(diode), {})
        ring = ("pad p (.PAD(a), .IN(n), .AMUX(x), .VPWR(VL), .VPB(VL), .VSEC(VH), .VGND(VSS));\n"
                "corner c (.AMUX(x), .VPWR(VL), .VPB(VL), .VSEC(VH), .VGND(VSS));\n"
                f"buf src (.A(n), .X(q), {self.LV});")
        res = self.check(ring)
        self.assertEqual((res["problems"], res["findings"][0]["pins"]), ({"unknown_supply": 1}, ["IN"]))  # neither PAD nor AMUX
        self.assertEqual(self.problems(ring, self.intent(lv_signals=["p/IN"])), {})

    def test_analog_nets(self):
        body = f"buf src (.A(a), .X(n), {self.LV});\nbuf dst (.A(n), .X(q), {self.HV});"
        res = self.check(body, analog=["n"])
        self.assertEqual((res["problems"], res["analog_nets"]), ({}, 1))


class HeaderPorts(unittest.TestCase):
    TEXT = "module t (input [1:0] a, b, output reg [0:2] z, inout w, c);\nbuf u (.A(a), .B(b[0]), .X(z[2]));\nendmodule\n"

    def test_only_when_asked(self):
        m = parse_verilog(self.TEXT, header_ports=True)
        self.assertEqual({p.name: (p.direction, p.width, p.lsb) for p in m.ports},
                         {"a": ("input", 2, 0), "b": ("input", 2, 0), "z": ("output", 3, 0), "w": ("inout", 0, 0),
                          "c": ("inout", 0, 0)})
        self.assertEqual(m.instances[0].conns, {"A[0]": "a[0]", "A[1]": "a[1]", "B": "b[0]", "X": "z[2]"})
        self.assertEqual(parse_verilog(self.TEXT).ports, [])
        old = "module t (a, z);\n input [1:0] a;\n output z;\nendmodule\n"
        self.assertEqual(parse_verilog(old, header_ports=True), parse_verilog(old))


class Direct(CrossingCase):
    def rule(self, **kw):
        return {"from": "lv", "to": "hv", "without": ["level_shifter"], "reason": "r", **kw}

    def body(self):
        return f"buf src (.A(a), .X(n), {self.LV});\nbuf dst (.A(n), .X(q), {self.HV});"

    def test_approved(self):
        res = self.check(self.body(), direct=[self.rule()])
        self.assertEqual((res["status"], res["crossings"][0]["by"]), ("passed", {"level_shifter": "direct_crossings[0]"}))
        self.assertEqual(res["direct_crossings"][0]["count"], 1)

    def test_only_what_it_names(self):
        for name, rule in (("other net", self.rule(nets=["m*"])), ("other direction", self.rule(**{"from": "hv", "to": "lv"})),
                           ("other need", self.rule(without=["isolation"]))):
            with self.subTest(name):
                res = self.check(self.body(), direct=[rule])
                self.assertEqual((res["problems"], res["direct_crossings"][0]["count"]), ({"missing_level_shifter": 1}, 0))
        both = self.intent(on=["hv"])
        self.assertEqual(self.problems(self.body(), both, direct=[self.rule()]), {"missing_isolation": 1})
        self.assertEqual(self.problems(self.body(), both, direct=[self.rule(without=["level_shifter", "isolation"])]), {})

    def test_it_follows_the_tools_buffers(self):
        body = f"buf src (.A(a), .X(n), {self.LV});\nbuf added (.A(n), .X(net7), {self.LV});\nbuf dst (.A(net7), .X(q), {self.HV});"
        own = {"src", "dst"}
        self.assertEqual(self.problems(body, direct=[self.rule(nets=["n"])], original=own), {})
        self.assertEqual(self.problems(body, direct=[self.rule(nets=["n"])], original=own | {"added"}),
                         {"missing_level_shifter": 1})  # a cell of the design makes another signal


class Buffers(CrossingCase):
    """Buffers added in layout: which domain they belong in (before any supply is connected)."""

    def run_(self, body, it, homes=(), own=("src", "u_h.dst", "u_h.src", "dst", "i", "u_h.i"), ports="input a, output z", **kw):
        it.domains["hv"].region = (0, 0, 9, 9)
        m = parse_verilog(f"module t ({ports});\n{body}\nendmodule\n", header_ports=True)
        cells = lp.cells({i.cell for i in m.instances}, [self.lib], [self.lef])
        return cx.rehome(it, m, cells, dict(homes), set(own), **kw)

    def test_toward_an_always_on_block(self):
        body = "buf b1 (.A(a), .X(n));\nbuf b2 (.A(n), .X(m));\nbuf \\u_h.dst (.A(m), .X(q));"
        it = self.intent(high=1800, on=["hv"], hv_signals=["a"])
        self.assertEqual(self.run_(body, it), ({"b1": "hv", "b2": "hv"}, []))  # back to the port
        self.assertEqual(self.run_(body, it, {"b1": "hv", "b2": "hv"}), ({}, []))

    def test_in_front_of_the_isolation_cell(self):
        body = "buf src (.A(a), .X(n));\nbuf b (.A(n), .X(m));\niso \\u_h.i (.A(m), .EN(e), .X(q));"
        it = self.intent(high=1800, on=["hv"], hv_signals=["e"])
        self.assertEqual(self.run_(body, it, ports="input a, input e, output z"), ({}, ["b"]))  # u_h must not take it in

    def test_out_of_a_block_that_can_be_off(self):
        body = "buf \\u_h.src (.A(a), .X(n));\nbuf b (.A(n), .X(m));\niso i (.A(m), .EN(a), .X(q));"
        self.assertEqual(self.run_(body, self.intent(high=1800, on=["lv"])), ({"b": "hv"}, []))
        # a buffer that also feeds the core stays in the core, whatever region it stands in
        body = "buf src (.A(a), .X(n));\nbuf b (.A(n), .X(m));\nbuf \\u_h.dst (.A(m), .X(q));\nbuf dst (.A(m), .X(z));"
        self.assertEqual(self.run_(body, self.intent(high=1800, on=["lv"])), ({}, ["b"]))

    def test_voltages(self):
        body = "up \\u_h.i (.A(n), .X(m));\nbuf b (.A(m), .X(k));\nbuf \\u_h.dst (.A(k), .X(q));\nbuf src (.A(a), .X(n));"
        it = self.intent()
        for rules in it.cell_rules.values():
            rules.append(("^VSEC$", "VL"))
        self.assertEqual(self.run_(body, it)[0], {"b": "hv"})
        body = "buf src (.A(a), .X(n));\nbuf b (.A(n), .X(k));\nup \\u_h.i (.A(k), .X(m));\nbuf \\u_h.dst (.A(m), .X(q));"
        self.assertEqual(self.run_(body, it), ({}, ["b"]))  # in front of the shifter

    def test_the_designs_own_cells_stay(self):
        body = "buf src (.A(a), .X(n));\nbuf \\u_h.dst (.A(n), .X(q));"
        self.assertEqual(self.run_(body, self.intent(high=1800, on=["hv"])), ({}, []))

    def test_sided(self):
        self.assertFalse(cx.sided(self.intent(high=1800)))
        self.assertTrue(cx.sided(self.intent(high=1800, on=["lv"])))
        self.assertTrue(cx.sided(self.intent()))


class DesignFile(PowerDomainCase):
    def direct(self, **kw):
        d = two_rail(self.pdk)
        d.direct_crossings = [{"from": "main", "to": "aon", "without": ["isolation"], "reason": "r", **kw}]
        return d

    def test_example_and_schema(self):
        d = two_rail(self.pdk)
        it = pd.resolve(d, self.pdk)
        self.assertEqual({p: [x for x, _ in it.signal_domains(p)] for p in ("clk", "now[3]", "period[0]", "wake", "sum[1]")},
                         {"clk": ["aon"], "now[3]": ["aon"], "period[0]": ["aon"], "wake": [], "sum[1]": []})
        digest = it.record()["digest"]
        d.power_domains[1].pop("signals")
        self.assertEqual(pd.resolve(d, self.pdk).record()["digest"], digest)  # no other layout
        pd.resolve(self.direct(), self.pdk)
        with open(os.path.join(EXAMPLES, "two_rail.yaml")) as f:
            data = yaml.safe_load(f)
        entry = self.direct().direct_crossings[0]
        schema.validate({**data, "direct_crossings": [{**entry, "nets": ["wake"]}]})
        for change, word in ((dict(net="wake"), "net"), (dict(without="isolation"), "without"), (dict(nets="wake"), "nets")):
            with self.subTest(word), self.assertRaisesRegex(ValueError, word):
                schema.validate({**data, "direct_crossings": [{**entry, **change}]})

    def test_refusals(self):
        def signals(aon, main=()):
            d = two_rail(self.pdk)
            d.power_domains[1]["signals"], d.power_domains[0]["signals"] = aon, list(main)
            return d
        self.refused(signals(["clk"], ["clk"]), "signals clk", "in both main and aon")
        self.refused(signals(["u_adc/D[*]"]), "'u_adc/D[*]' is a pin of no macro or pad")
        self.refused(signals([""]), "is not a port or a macro or pad pin")
        self.refused(self.direct(to="x"), "direct_crossings[0]", "no domain 'x'")
        self.refused(self.direct(to="main"), "from and to are both main")
        self.refused(self.direct(without=[]), "without must name")
        self.refused(self.direct(without=["shifter"]), "level_shifter or isolation")
        self.refused(self.direct(reason=" "), "needs a reason")
        d = self.direct()
        d.power_domains = []
        self.assertEqual(pd.problems(d, self.pdk), ["power_domains: direct_crossings needs power_domains"])
        with self.assertRaisesRegex(MissingInput, "direct_crossings needs power_domains"):
            d.validate(self.pdk, check_pdk_files=False)


class Stages(CrossingCase, PowerDomainCase):
    @classmethod
    def setUpClass(cls):
        CrossingCase.setUpClass.__func__(cls)
        PowerDomainCase.setUpClass.__func__(cls)

    OWN = "module two_rail (clk, a, wake);\n  input clk, a;\n  output wake;\n  wire n, q;\n%sendmodule\n"

    def ctx(self, netlist, d=None):
        path = os.path.join(self.dir.name, "own.v")
        with open(path, "w") as f:
            f.write(netlist)
        d = d or two_rail(self.pdk)
        d.power_domains[1]["signals"] = ["clk"]
        return types.SimpleNamespace(design=d, pdk=self.pdk, outputs={}, metrics={}, path=lambda n: os.path.join(self.dir.name, n),
                                     ancestor_output={"netlist": path}.__getitem__), path

    def test_before_layout(self):
        files = [self.lib], [self.lef]
        good = self.OWN % "  buf \\u_aon.r (.A(clk), .X(n));\n  buf c (.A(n), .X(wake));\n"
        ctx, path = self.ctx(good)
        cx.before_layout(ctx, "synth", path, files)
        self.assertEqual((ctx.outputs["crossings"]["status"], ctx.metrics["crossing_findings"]), ("passed", 0))
        bad = self.OWN % "  buf c (.A(a), .X(n));\n  buf \\u_aon.r (.A(n), .X(wake));\n  buf \\u_aon.s (.A(clk), .X(q));\n"
        ctx, path = self.ctx(bad)
        with self.assertRaises(cx.CrossingError) as e:
            cx.before_layout(ctx, "synth", path, files)
        for word in ("synth: 1 crossing(s)", "c/X (main, VDD, 1800 mV) drives u_aon.r/A (aon, VDD_AON, 1800 mV) on n",
                     "synth_crossings.json", "(e.g. iso)"):
            self.assertIn(word, str(e.exception))
        with open(ctx.outputs["crossings"]["file"]) as f:
            rec = json.load(f)
        self.assertEqual((rec["schema"], rec["status"], rec["finding_count"], rec["findings"][0]["candidates"]),
                         (1, "failed", 1, ["iso"]))
        self.assertEqual(rec["intent"], pd.resolve(ctx.design, self.pdk).record()["digest"])
        # no domains: no check, no record
        d = two_rail(self.pdk)
        ctx, path = self.ctx(bad, d)
        d.power_domains = []
        cx.before_layout(ctx, "synth", path, files)
        self.assertEqual((ctx.outputs, cx.verify(ctx, path, files), ctx.outputs), ({}, None, {}))

    def test_signoff(self):
        files = [self.lib], [self.lef]
        own = self.OWN % "  buf \\u_aon.r (.A(clk), .X(n));\n  buf c (.A(n), .X(wake));\n"
        aon, core = (f".VPWR({s}), .VPB({s}), .VGND(VSS)" for s in ("VDD_AON", "VDD"))
        ctx, _ = self.ctx(own)
        powered = os.path.join(self.dir.name, "own.pwr.v")
        for supply, status in ((aon, "passed"), (core, "failed")):  # the clock's buffer on either supply
            with open(powered, "w") as f:
                f.write(self.OWN % (f"  buf k (.A(clk), .X(q), {supply});\n  buf \\u_aon.r (.A(q), .X(n), {aon});\n"
                                    f"  buf c (.A(n), .X(wake), {core});\n"))
            failure = cx.verify(ctx, powered, files)
            check = ctx.outputs["checks"]["crossings"]
            self.assertEqual((check["status"], check["required"], failure is None), (status, True, status == "passed"))
            self.assertTrue(all(map(os.path.isfile, check["evidence"])))
        self.assertIn("k/X (main, VDD, 1800 mV) drives u_aon.r/A", failure)

    def test_buffers_need_the_designs_netlist(self):
        ctx, path = self.ctx(self.OWN % "  buf k (.A(clk), .X(n));\n  buf \\u_aon.r (.A(n), .X(q));\n")
        ctx.ancestor_output = {}.__getitem__
        ctx.design.netlist = None
        self.assertEqual(cx.buffers(ctx, path, {}, ([self.lib], [self.lef])), ({}, []))


class RegionScripts(unittest.TestCase):
    def test_membership(self):
        from sipath.tools.openroad.ops import structure as ops
        scripts = []
        s = types.SimpleNamespace(value=lambda t: scripts.append(t) or "buf1 aon {b[2]} aon")
        self.assertEqual(ops.added_members(s, ["aon"]), {"buf1": "aon", "b[2]": "aon"})
        self.assertIn('getSourceType] ne "NONE"', scripts[0])
        s.value = lambda t: scripts.append(t) or "2"
        self.assertEqual(ops.join_regions(s, {"buf1": "aon", "b[2]": "aon"}), 2)
        self.assertIn("$r addInst $inst", scripts[1])
        s.value = lambda t: scripts.append(t) or "0 0"
        ops.enforce_fences_round(s, 0, ["aon"], ["aon"], ["b1"])
        self.assertIn("set keep_out {b1}", scripts[2])
        self.assertIn("[lsearch -exact $keep_out [string map", scripts[2])


@unittest.skipUnless(REF.is_dir(), "no open_pdks sky130A tree")
class Island(unittest.TestCase):
    """The ticket's cases on the 1.8/3.3 V circuit of ``sipath.islands`` and Sky130's own libraries."""

    @classmethod
    def setUpClass(cls):
        from sipath.islands import insert, sky130 as k
        cls.k = k
        cls.libs = [str(p) for p in reversed(k.libraries(REF))]
        cls.lefs = [str(REF / n / "lef" / f"{n}.lef") for n in (k.HD, k.HV)]
        cells, _ = insert(k.inputs(), k.EDGES, k.contracts(k.libraries(REF)[-1]))
        cls.good = k.netlist(cells, True)

    def problems(self, text, on=()):
        it = Intent({"lv": Domain("lv", "VDD18", "VSS", 1800, "lv" in on), "hv": Domain("hv", "VDD33", "VSS", 3300, "hv" in on)},
                    "lv", {"lv": [], "hv": []}, {}, [])
        m = parse_verilog(text, header_ports=True)
        return cx.check(it, m, lp.cells({i.cell for i in m.instances}, self.libs, self.lefs), powered=True)["problems"]

    def test_cases(self):
        up, down, good = self.k.UP, self.k.DOWN, self.good
        bare = re.sub(rf"(?:{up}|{down}) \w+ \([^;]*;\n", "", good)
        bare = bare.replace(".A(translated_up)", ".A(lo)").replace(".A(translated_down)", ".A(hi)")
        for name, text, want in (
                ("legal", good, {}),
                ("missing", bare, {"missing_level_shifter": 2}),
                ("reversed", good.replace(up, "@").replace(down, up).replace("@", down), {"reversed_level_shifter": 2}),
                ("unpowered", good.replace(", .LVPWR(VDD18)", "", 1), {"unpowered_crossing_cell": 1}),
                ("short", good.replace(".X(hi)", ".X(lo)"), {"domain_short": 1}),
                ("wrong range", good.replace(".LVPWR(VDD18)", ".LVPWR(VDD33)", 1), {"level_shifter_out_of_range": 1})):
            with self.subTest(name):
                self.assertNotEqual(text == good, name != "legal")
                self.assertEqual(self.problems(text), want)
        self.assertEqual(self.problems(good, ["lv"]), {"missing_isolation": 1})

    def test_every_standard_cell_pin_has_a_supply(self):
        known = lp.liberty(self.libs, set(lp.lef(self.lefs)))
        self.assertGreater(len(known), 480)
        self.assertEqual([(n, p) for n, c in known.items() for p, q in c.pins.items() if not q.power or not q.direction], [])


if __name__ == "__main__":
    unittest.main()
