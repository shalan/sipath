"""Power domains (#739): the intent, its refusals, and what synthesis, implementation and signoff make of it."""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import types
import unittest

from sipath import design, designfile, pdk as pdks, power_domains as pd, schema
from sipath.design import Design, Group, Macro, Pad, Strap
from sipath.netlist import Instance, Module
from sipath.steps.common import grid_nets
from sipath.tools.openroad import power_domains as domain_tcl, tcl

EXAMPLES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")
STD = {"VPWR": "POWER", "VPB": "POWER", "VGND": "GROUND", "VNB": "GROUND"}
MASTERS = {"inv": ("CORE", STD), "diode": ("CORE ANTENNACELL", {"VGND": "GROUND", "VNB": "GROUND"}),
           "adc": ("BLOCK", {"DVDD": "POWER", "VDD": "POWER", "VSS": "GROUND"}),
           "gpio": ("PAD INOUT", {"VCCD": "POWER", "VDDIO": "POWER", "VSSIO": "GROUND", "VSWITCH": "POWER"}),
           "corner": ("ENDCAP BOTTOMLEFT", {"VCCD": "POWER", "VDDIO": "POWER", "VSSIO": "GROUND"})}
CORE_PINS = dict(VPWR="VDD", VPB="VDD", VGND="VSS", VNB="VSS")
AON_PINS = dict(CORE_PINS, VPWR="VDD_AON", VPB="VDD_AON")


def description():
    """sky130A from its description alone, so these tests need no installed PDK."""
    path = pdks.resolve_spec("sky130A")
    data = pdks._with_base(pdks.read_file(path), path)
    for key in ("rc_tech_lefs", "tracks_file"):  # loading reads the PDK's files for these and the excluded cells
        data.pop(key)
    data["tracks"] = ""
    data["cells"] = {k: v for k, v in data["cells"].items() if k != "exclude_files"}
    env = {k: v["default"] for k, v in data["vars"].items()}
    return pdks.from_dict(data, {**env, "here": os.path.dirname(path), "pdk_root": "/pdk", "platforms": "/p"}, source=path)


def two_rail(pdk) -> Design:
    return designfile.load(os.path.join(EXAMPLES, "two_rail.yaml"))[0].resolve(pdk)


def mixed() -> Design:
    """A die: core, I/O and analog supplies; an SRAM, an ADC and four pads."""
    pads = [Pad(n, "west", k, m) for k, (n, m) in enumerate(
        [("pad_clk", "gpio"), ("pad_d[0]", "gpio"), ("pad_vccd", "vccd"), ("pad_vdda", "vdda")])]
    macros = [Macro("u_ram", "ram.lef", supplies={"^vpwr$": "VDD", "^vgnd$": "VSS"}),
              Macro("u_adc", "adc.lef", supplies={"^DVDD$": "VDD", "^VDD$": "VDDA", "^VSS$": "VSSA"})]
    return Design("chip", "chip", "chip.v", "chip.sdc", "die", die=(0, 0, 900, 900), is_core=True, macros=macros, pads=pads,
                  pad_supplies={"^VCCD$": "VDD", "^VSSD$": "VSS", "^VDDIO$": "VDDIO", "^VSSIO$": "VSSIO",
                                "^VDDA$": "VDDA", "^VSSA$": "VSSA"}, analog_supplies=["VDDA", "VSSA"],
                  power_domains=[
                      {"name": "core", "supply": "VDD", "ground": "VSS", "voltage": 1.8, "macros": ["u_ram"],
                       "pads": ["pad_vccd"]},
                      {"name": "io", "supply": "VDDIO", "ground": "VSSIO", "voltage": 3.3, "pads": ["pad_clk", "pad_d[?]"]},
                      {"name": "analog", "supply": "VDDA", "ground": "VSSA", "voltage": 3.3, "macros": ["u_a*"],
                       "pads": ["pad_vdda"]}])


class PowerDomainCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pdk = description()

    def refused(self, d, *words, pdk=None):
        with self.assertRaises(pd.PowerIntentError) as e:
            pd.resolve(d, pdk or self.pdk)
        for w in words:
            self.assertIn(w, str(e.exception))


class Intent(PowerDomainCase):
    def test_the_core_runs_at_the_library_s_voltage(self):
        """#778: with or without a region, the design's own cells are the PDK's, made for one voltage."""
        d = mixed()
        self.assertEqual(pd.resolve(d, self.pdk).core, "core")
        for volts in (3.3, 1.2, 1.801):
            d.power_domains[0]["voltage"] = volts
            self.refused(d, f"core: the design's own standard cells would run at {volts:g} V", "library is for 1.8 V")
        d.power_domains[0]["voltage"] = 1.2  # the same description is right where the library is a 1.2 V one
        other = types.SimpleNamespace(voltages={"core": 1.2}, macro_ground="")
        self.assertEqual(pd.resolve(d, other).voltage("VDD"), 1.2)
        d.power_domains[0]["voltage"] = 1.8
        self.refused(d, "core: ", "1.8 V", "1.2 V", pdk=other)
        two = two_rail(self.pdk)
        for x in two.power_domains:
            x["voltage"] = 3.3
        self.refused(two, "main: the design's own standard cells would run at 3.3 V", "aon: its standard cells")

    def test_example(self):
        d = two_rail(self.pdk)
        it = pd.resolve(d, self.pdk)
        self.assertEqual((it.core, it.supplies, it.grounds), ("main", ["VDD", "VDD_AON"], ["VSS"]))
        self.assertEqual({n: it.domain_of(n) for n in ("u_aon._1_", "u_aon.a.b", "u_aonx._1_", "_2_", "u_core._1_")},
                         {"u_aon._1_": "aon", "u_aon.a.b": "aon", "u_aonx._1_": "main", "_2_": "main",
                          "u_core._1_": "main"})
        self.assertEqual((it.voltage("VDD_AON"), it.voltage("VSS"), it.voltage("clk")), (1.8, 0.0, None))
        rec = it.record()
        self.assertEqual(rec["domains"]["aon"], {"supply": "VDD_AON", "ground": "VSS", "millivolts": 1800, "always_on": True,
                                                 "instances": ["u_aon"], "macros": [], "pads": [],
                                                 "region": [6, 50, 60, 104]})
        self.assertIn(["^VPWR$", "VDD_AON"], rec["cell_pins"]["aon"])
        self.assertEqual(rec["digest"], pd.resolve(two_rail(self.pdk), self.pdk).record()["digest"])
        d.power_domains[1]["always_on"] = False
        self.assertNotEqual(rec["digest"], pd.resolve(d, self.pdk).record()["digest"])
        self.assertEqual(json.loads(json.dumps(rec))["schema"], 1)

    def test_macros_and_pads(self):
        it = pd.resolve(mixed(), self.pdk)
        self.assertEqual(it.owners, {"u_ram": "core", "pad_vccd": "core", "pad_clk": "io", "pad_d[0]": "io",
                                     "u_adc": "analog", "pad_vdda": "analog"})
        self.assertEqual(it.macro_rules["u_adc"], [("^DVDD$", "VDD"), ("^VDD$", "VDDA"), ("^VSS$", "VSSA")])
        self.assertEqual(it.record()["domains"]["io"]["millivolts"], 3300)

    def test_deepest_block_wins_and_names_follow_supply_names(self):
        d = two_rail(self.pdk)
        d.power_domains[0]["instances"] = ["u_aon.u_fast"]
        d.supply_names = {"VDD": "vccd1", "VSS": "vssd1"}
        it = pd.resolve(d, self.pdk)
        self.assertEqual((it.domain_of("u_aon.u_fast._1_"), it.domain_of("u_aon.u_slow._1_")), ("main", "aon"))
        self.assertEqual((it.supplies, it.grounds), (["vccd1", "VDD_AON"], ["vssd1"]))
        self.assertEqual(dict(it.cell_rules["aon"])["^VGND$"], "vssd1")
        self.assertEqual(grid_nets(d), {"vccd1", "vssd1", "VDD_AON"})
        self.assertTrue(d.is_ground("vssd1") and not d.is_ground("VDD_AON"))

    def test_more_cell_pins(self):
        d = two_rail(self.pdk)
        d.power_domains[0]["pins"] = {"^KAPWR$": "VDD_AON"}
        self.assertIn(("^KAPWR$", "VDD_AON"), pd.resolve(d, self.pdk).cell_rules["main"])
        d.power_domains[0]["pins"] = {"^KAPWR$": "VDDX"}
        self.refused(d, "main.pins: pin ^KAPWR$ is on VDDX, which no domain declares")

    def test_refusals_of_the_two_rail_design(self):
        def region(**kw):
            return lambda d: d.power_domains[1].update(kw)
        third = {"name": "c", "supply": "VDDC", "ground": "VSS", "voltage": 1.8, "instances": ["u_core"], "region": [70, 60, 120, 104]}
        cases = [
            (lambda d: d.power_domains.pop(0), "one domain must be on the standard cells' own pair"),
            (lambda d: d.power_domains.append(dict(d.power_domains[0], name="two")), "supply VDD already belongs to main"),
            (region(name="main"), "main: declared twice"),
            (region(supply="VDD"), "supply VDD already belongs to main"),
            (region(ground="VDD"), "ground VDD is the supply of main"),
            (region(ground="VSS_AON"), "stand in the die's substrate"),
            (region(voltage=1.2), "would run at 1.2 V, the PDK's library is for 1.8 V"),
            (region(voltage=0), "positive number of volts"), (region(voltage=1.80005), "whole millivolts"),
            (region(voltage=True), "positive number of volts"),
            (region(instances=[]), "instances and region go together"), (region(region=None), "instances and region go together"),
            (region(instances=["u_*"]), "not a hierarchical path"), (region(instances=["a..b"]), "not a hierarchical path"),
            (region(region=[6, 50, 60, 200]), "ordered box inside the die"),
            (region(region=[60, 50, 6, 104]), "ordered box inside the die"),
            (region(name="Core"), "the power grid keeps this name"),
            (region(name="a b"), "name must be an identifier"),
            (lambda d: d.power_domains[0].update(instances=["u_aon"]), "u_aon: owned by both main and aon"),
            (lambda d: d.power_domains[0].update(region=[70, 10, 100, 40]), "the core domain has the die's rows"),
            (lambda d: d.power_domains.append(dict(third, region=[50, 60, 120, 104])), "regions of aon and c overlap"),
            (lambda d: d.power_domains.append({"name": "x", "supply": "VDDX", "ground": "VSS", "voltage": 1.8}),
             "nothing is on the supply of ['x']"),
            (lambda d: setattr(d, "is_core", True), "embedded macro"),
            (lambda d: setattr(d, "analog_supplies", ["VDDA"]), "analog_supplies ['VDDA']: no domain declares them"),
            (lambda d: setattr(d, "supply_names", {"VDD": "vdd", "VDD_AON": "vdd"}), "gives two rails one net"),
            (lambda d: setattr(d, "layout", "x.odb"), "keeps its own supply connections"),
            (lambda d: d.groups.append(Group("f", "u_core.", "fence", (50, 60, 80, 90))), "overlaps fence f"),
        ]
        for change, words in cases:
            with self.subTest(words):
                d = two_rail(self.pdk)
                change(d)
                self.refused(d, words)
                self.assertTrue(any(words in p for p in d.problems(self.pdk)))
        d = two_rail(self.pdk)
        d.pdn.enable_rails = False
        self.refused(d, "needs standard-cell rails")
        d = two_rail(self.pdk)
        d.power_domains.append(third)  # beside the other region: fine
        self.assertEqual(len(pd.resolve(d, self.pdk).regions), 2)

    def test_refusals_of_macros_and_pads(self):
        cases = [
            (lambda d: d.macros[1].supplies.update({"^AUX$": "VDDX"}), "macro u_adc: pin ^AUX$ is on VDDX, which no domain"),
            (lambda d: d.pad_supplies.update({"^VCCHIB$": "VCCHIB"}), "pad_supplies: pin ^VCCHIB$ is on VCCHIB"),
            (lambda d: d.power_domains[0].update(macros=[]), "macros without a domain: ['u_ram']"),
            (lambda d: d.power_domains[1].update(pads=["pad_clk"]), "pads without a domain: ['pad_d[0]']"),
            (lambda d: d.power_domains[0].update(macros=["u_*"]), "macros u_adc: owned by both core and analog"),
            (lambda d: d.power_domains[1].update(pads=["pad_clk", "pad_d[?]", "pad_q*"]), "'pad_q*' matches nothing"),
            (lambda d: d.power_domains[0].update(macros=["u_ram", "u_adc"]) or d.power_domains[2].update(macros=[]),
             "core: macros ['u_adc'] have no pin on both VDD and VSS"),
            (lambda d: setattr(d, "analog_supplies", []), "macro u_adc: nothing connects it to ['VDDA', 'VSSA']"),
            (lambda d: d.power_domains.pop(), "macro u_adc: pin ^VDD$ is on VDDA, which no domain declares"),
        ]
        for change, words in cases:
            with self.subTest(words):
                d = mixed()
                change(d)
                self.refused(d, words)
        d = mixed()
        d.power_domains[0]["macros"], d.power_domains[1]["voltage"] = [], -1
        self.refused(d, "macros without a domain", "io: voltage must be")  # every problem at once

    def test_design_file(self):
        with open(os.path.join(EXAMPLES, "two_rail.yaml")) as f:
            import yaml
            data = yaml.safe_load(f)
        schema.validate(data)
        for change, words in ((dict(rail="X"), "rail"), (dict(region=[1, 2]), "region"), (dict(always_on="yes"), "always_on")):
            bad = copy.deepcopy(data)
            bad["power_domains"][1].update(change)
            with self.subTest(words), self.assertRaisesRegex(ValueError, words):
                schema.validate(bad)
        bad = copy.deepcopy(data)
        del bad["power_domains"][1]["ground"]
        with self.assertRaisesRegex(ValueError, "ground"):
            schema.validate(bad)


class Unchanged(PowerDomainCase):
    """A design without power_domains gets what it always got."""

    def test_single_domain(self):
        from sipath import signoff, synth
        d = two_rail(self.pdk)
        split = synth.synth_script(self.pdk, d, "/w/out.v", None)
        extra = [pd.boundary_lines(d), pd.flatten_lines(d)]
        d.power_domains = []
        self.assertIsNone(pd.resolve(d, self.pdk))
        self.assertEqual((grid_nets(d), pd.region_names(d), d.problems(self.pdk)), ({"VDD", "VSS"}, [], []))
        self.assertEqual(tcl.global_connect(d, self.pdk).splitlines(),
                         [f"add_global_connection -net {n} -inst_pattern {{.*}} -pin_pattern {{{p}}}{k}"
                          for p, n, k in (("^VPWR$", "VDD", " -power"), ("^VPB$", "VDD", ""),
                                          ("^VGND$", "VSS", " -ground"), ("^VNB$", "VSS", ""))] + ["global_connect"])
        self.assertNotIn("voltage_domain", tcl.floorplan_die(self.pdk, d))
        self.assertNotIn("pd_", tcl.pdn(d, self.pdk))
        plain = synth.synth_script(self.pdk, d, "/w/out.v", None)
        self.assertNotIn("uniquify", plain)
        for lines in extra:  # the domains' own lines are all that differs
            self.assertEqual(split.count("\n".join(lines) + "\n"), 1)
            split = split.replace("\n".join(lines) + "\n", "")
        self.assertEqual(split, plain)
        ctx = types.SimpleNamespace(design=d, pdk=self.pdk, outputs={})
        self.assertIsNone(pd.verify(ctx, "/nonexistent.pwr.v", []))
        self.assertEqual((ctx.outputs, signoff.supplies(ctx)), ({}, ["VDD", "VSS"]))


class Synthesis(PowerDomainCase):
    def test_blocks_stay_apart_until_they_are_mapped(self):
        from sipath import synth
        d = two_rail(self.pdk)
        lines = synth.synth_script(self.pdk, d, "/w/out.v", None).splitlines()
        def at(text):
            return next(k for k, ln in enumerate(lines) if ln.startswith(text))
        order = ["hierarchy -check", "uniquify", "select -assert-mod-count 1 two_rail.u_aon",
                 "setattr -mod -set keep_hierarchy 1 two_rail.u_aon", "synth -top", "dfflibmap", "abc ", "hilomap",
                 "rename -enumerate two_rail.u_aon/c:*", "setattr -mod -unset keep_hierarchy two_rail.u_aon", "flatten",
                 "insbuf", "write_verilog"]
        self.assertEqual(sorted(map(at, order)), list(map(at, order)))
        self.assertEqual(lines[at("flatten") + 1], "opt_clean -purge")  # or insbuf buffers the blocks' port names
        self.assertIn("--keep-hierarchy", " ".join(synth._read_rtl(d, True, "slang")))
        d.power_domains[1]["instances"] = ["g[1].u"]
        self.assertIn(r"select -assert-mod-count 1 two_rail.g\[1\].u", pd.boundary_lines(d))

    def test_members(self):
        it = pd.resolve(two_rail(self.pdk), self.pdk)
        self.assertEqual(pd.check_members(it, ["u_aon._1_", "u_aon._2_", "_3_"]), {"main": 1, "aon": 2})
        with self.assertRaisesRegex(pd.PowerIntentError, r"\['u_aon'\] name no cell"):
            pd.check_members(it, ["u_aon2._1_", "_3_"])


class Grid(PowerDomainCase):
    def test_region_straps(self):
        even = Strap("met4", 1.6, 27.14, 13.57)
        # core grounds at 20.01, 47.15, ... and supplies at 33.58, 60.72, ...: the region's grounds in line with them
        got = pd.region_strap(even, 6.44, 30, 80)
        self.assertEqual(got, {"offset": 17.15, "spacing": 5.185, "pitch": 27.14, "starts_with": "GROUND"})
        self.assertAlmostEqual(30 + got["offset"], 47.15)
        # a close pair (ground, supply 3 um on): the wide gap is before the ground, so the supply goes first
        pair = Strap("met4", 1.6, 30, 10, spacing=1.4, starts_with="GROUND")
        got = pd.region_strap(pair, 0, 20, 80)
        self.assertEqual((got["starts_with"], got["spacing"]), ("POWER", 11.9))
        supply = 20 + got["offset"]
        self.assertEqual((supply, supply + 1.6 + got["spacing"]), (26.5, 40.0))  # 40: a core ground
        self.assertLessEqual(2 * (1.6 + got["spacing"]), 30)  # what pdngen asks of a pair
        self.assertIsNone(pd.region_strap(Strap("met4", 1.6, 153.6, 16.32), 6.44, 30, 80))
        d = two_rail(self.pdk)
        d.pdn.straps = [Strap("met4", 1.6, 153.6, 60)]
        with self.assertRaisesRegex(pd.PowerIntentError, "region aon is too narrow for a VSS and a VDD_AON strap on met4"):
            domain_tcl.grid_tcl(pd.resolve(d, self.pdk), d, self.pdk, d.pdn.straps, (6.44, 8.16), lambda ly: True)

    def test_regions_in_line_with_the_straps(self):
        d = two_rail(self.pdk)
        d.die = (0, 0, 300, 300)
        d.power_domains.append({"name": "c", "supply": "VDDC", "ground": "VSS", "voltage": 1.8, "instances": ["u_core"],
                                "region": [10, 150, 60, 200]})
        it = pd.resolve(d, self.pdk)
        with self.assertRaisesRegex(pd.PowerIntentError, "place them side by side"):
            domain_tcl.grid_tcl(it, d, self.pdk, d.pdn.straps, (6.44, 8.16), lambda ly: True)
        self.assertEqual(domain_tcl.grid_tcl(it, d, self.pdk, d.pdn.straps, (6.44, 8.16), lambda ly: False)
                         .count("define_pdn_grid"), 2)

    def test_ground_bridges(self):
        core = [("VSS", "met4", (46, 8, 48, 46)), ("VSS", "met4", (46, 120, 48, 140)), ("VSS", "met4", (73, 8, 75, 46)),
                ("VSS", "met4", (10, 8, 12, 140))]  # the last beside the region: in line with none of its straps
        own = [("VSS", "met4", (46, 62, 48, 90)), ("VSS", "met4", (73, 62, 75, 160)), ("VDD_AON", "met4", (60, 0, 62, 150)),
               ("VSS", "met1", (30, 62, 79, 63))]
        want = [(46, 46, 48, 62), (46, 90, 48, 120), (73, 46, 75, 62)]
        self.assertEqual(sorted(pd.ground_bridges(core + own, (30, 60, 80, 95), "VSS", "met4", True)), want)
        def flip(b):
            return (b[1], b[0], b[3], b[2])
        turned = [(n, ly, flip(b)) for n, ly, b in core + own]
        self.assertEqual(sorted(map(flip, pd.ground_bridges(turned, (60, 30, 95, 80), "VSS", "met4", False))), want)

    def test_generated_tcl(self):
        d = two_rail(self.pdk)
        it = pd.resolve(d, self.pdk)
        fp = tcl.floorplan_die(self.pdk, d).splitlines()
        self.assertEqual([ln.split()[0] for ln in fp[:2]], ["create_voltage_domain", "initialize_floorplan"])
        script = tcl.pdn(d, self.pdk, d.pdn.straps, domain_tcl.grid_tcl(it, d, self.pdk, d.pdn.straps, (6.44, 8.16),
                                                                        lambda ly: True))
        self.assertNotIn("add_global_connection", script)
        self.assertIn("set_voltage_domain -name aon -region aon -power VDD_AON -ground VSS", script)
        self.assertLess(script.index("define_pdn_grid -name pd_aon"), script.rindex("pdngen"))

    def test_extraction_needs_every_rail_connected(self):
        from sipath.params import resolve
        d = two_rail(self.pdk)
        off = {"require_grid_connected": False}
        self.assertTrue(resolve("extract", off, self.pdk, d)["require_grid_connected"])
        d.power_domains = []
        self.assertFalse(resolve("extract", off, self.pdk, d)["require_grid_connected"])
        self.assertTrue(resolve("extract", {}, self.pdk, d)["require_grid_connected"])  # what every design gets (#779)


# a database of dicts for the connection Tcl: objects are commands, "o method args"
FAKE = r"""
proc obj {name fields} { set ::F($name) $fields; proc ::$name {m args} [format {return [method %s $m $args]} $name] }
proc method {o m a} {
  switch -- $m {
    findNet { return [expr {[info exists ::F(net_[lindex $a 0])] ? "net_[lindex $a 0]" : "NULL"}] }
    findRegion { return [expr {[info exists ::F(reg_[lindex $a 0])] ? "reg_[lindex $a 0]" : "NULL"}] }
    connect { dict set ::F($o) getNet [lindex $a 0]; incr ::changes; return }
    disconnect { dict set ::F($o) getNet NULL; return }
    setSpecial { return }
    setSigType { dict set ::F($o) getSigType [lindex $a 0]; return }
    setDoNotTouch { return }
  }
  return [dict get $::F($o) $m]
}
namespace eval ord { proc get_db_block {} { return blk } }
namespace eval odb { proc dbNet_create {b n} { obj net_$n [dict create getName $n getSigType SIGNAL]; return net_$n } }
set ::changes 0
proc cell {name master type at pins {region NULL}} {
  # pins: {pin role net ...}; at: {x0 y0 x1 y1} or {} (not placed)
  set k [llength $::insts]; set its {}
  foreach {p role net} $pins {
    obj mt_${k}_$p [dict create getName $p getSigType $role]
    obj it_${k}_$p [dict create getMTerm mt_${k}_$p getNet [expr {$net eq "-" ? "NULL" : "net_$net"}]]
    lappend its it_${k}_$p
  }
  obj ma_$k [dict create getName $master getType $type isBlock [string match BLOCK* $type]]
  lassign $at x0 y0 x1 y1
  obj bb_$k [dict create xMin $x0 yMin $y0 xMax $x1 yMax $y1]
  obj in_$k [dict create getName $name getMaster ma_$k getITerms $its getRegion $region isPlaced [llength $at] getBBox bb_$k isDoNotTouch 1]
  lappend ::insts in_$k
}
set ::insts {}
obj rb [dict create xMin 30 yMin 60 xMax 80 yMax 95]
obj reg_aon [dict create getName aon getBoundaries rb]
foreach n {VDD clk} { obj net_$n [dict create getName $n getSigType [expr {$n eq "clk" ? "SIGNAL" : "POWER"}]] }
"""


@unittest.skipUnless(shutil.which("tclsh"), "no tclsh")
class Connections(PowerDomainCase):
    STD = "{VPWR POWER %s VPB POWER - VGND GROUND - VNB GROUND - A SIGNAL clk}"

    def connect(self, d, cells):
        script = FAKE + "\n".join(cells) + "\nobj blk [dict create getInsts $::insts]\n" + \
            f"set __n [{{*}}[list apply [list {{}} {{{domain_tcl.connect_tcl(pd.resolve(d, self.pdk))}}}]]]\nputs \"COUNT $__n\"\n" + \
            r"""foreach i $::insts { foreach t [$i getITerms] { set n [$t getNet]
  puts "PIN [$i getName] [[$t getMTerm] getName] [expr {$n eq {NULL} ? {-} : [$n getName]}]" } }
puts "CHANGES $::changes" """
        r = subprocess.run(["tclsh"], input=script, capture_output=True, text=True)
        if r.returncode or r.stderr:
            return r.stderr
        pins = {}
        for name, pin, net in re.findall(r"^PIN (\S+) (\S+) (\S+)$", r.stdout, re.M):
            pins.setdefault(name, {})[pin] = net
        return pins, re.search(r"^COUNT (.*)$", r.stdout, re.M)[1], int(re.search(r"^CHANGES (\d+)", r.stdout, re.M)[1])

    def test_by_name_then_by_place(self):
        std = self.STD % "-"
        cells = [f"cell u_aon._1_ inv CORE {{}} {std}",  # its block's name, before placement
                 f"cell {{u_aon.count\\[3\\]_reg}} dff CORE {{0 0 1 1}} {std}",  # and wherever it stands
                 f"cell _7_ inv CORE {{40 70 41 72}} {self.STD % 'VDD'}",  # the core's, by name... of no block
                 f"cell tap_in tap {{CORE WELLTAP}} {{31 62 32 65}} {self.STD % 'VDD'}",
                 f"cell tap_out tap {{CORE WELLTAP}} {{31 40 32 43}} {std}",
                 f"cell buf_edge buf CORE {{79 62 81 65}} {std}",  # across the edge: not in the region
                 f"cell buf_member buf CORE {{}} {std} reg_aon"]
        pins, count, _ = self.connect(two_rail(self.pdk), cells)
        aon, core = {**AON_PINS, "A": "clk"}, {**CORE_PINS, "A": "clk"}
        self.assertEqual(pins, {"u_aon._1_": aon, r"u_aon.count\[3\]_reg": aon, "_7_": aon, "tap_in": aon, "tap_out": core,
                                "buf_edge": core, "buf_member": aon})
        self.assertEqual(dict(zip(count.split()[::2], count.split()[1::2])), {"aon": "5", "main": "2"})
        again = [f"cell u_aon._1_ inv CORE {{}} {{VPWR POWER VDD}}", "cell u_x b CORE {} {VPWR POWER VDD}"]
        self.assertEqual(self.connect(two_rail(self.pdk), again)[2], 1)  # only the wrong one is moved

    def test_macros_and_pads(self):
        d = mixed()
        cells = ["cell u_ram ram BLOCK {1 1 2 2} {vpwr POWER - vgnd GROUND -}",
                 "cell u_adc adc BLOCK {1 1 2 2} {DVDD POWER - VDD POWER VDD VSS GROUND -}",
                 "cell pad_clk gpio {PAD INOUT} {0 0 1 1} {VCCD POWER - VDDIO POWER - VSSIO GROUND - VSWITCH POWER -}",
                 "cell corner corner ENDCAP_BOTTOMLEFT {0 0 1 1} {VCCD POWER - VSSA GROUND -}",
                 f"cell _1_ inv CORE {{}} {self.STD % '-'}"]
        pins, _, _ = self.connect(d, [c.replace("{PAD INOUT}", "PAD_INOUT") for c in cells])
        self.assertEqual(pins["u_adc"], {"DVDD": "VDD", "VDD": "VDDA", "VSS": "VSSA"})  # VDD of the ADC is not the core's
        self.assertEqual(pins["u_ram"], {"vpwr": "VDD", "vgnd": "VSS"})
        self.assertEqual(pins["pad_clk"], {"VCCD": "VDD", "VDDIO": "VDDIO", "VSSIO": "VSSIO", "VSWITCH": "-"})
        self.assertEqual(pins["corner"], {"VCCD": "VDD", "VSSA": "VSSA"})

    def test_what_has_no_net_is_an_error(self):
        d = two_rail(self.pdk)
        for cell, words in ((f"cell u_new sram BLOCK {{}} {self.STD % '-'}", "u_new: a macro no domain owns"),
                            ("cell iso_1 iso CORE {} {KAPWR POWER -}", "iso_1/KAPWR: no domain gives this supply pin a net"),
                            ("cell odd odd CORE {} {VPWR GROUND -}", "odd/VPWR: a GROUND pin on VDD")):
            with self.subTest(words):
                self.assertIn(words, self.connect(d, [cell]))
        m = mixed()
        m.macros[1].supplies["^DV"] = "VDDA"
        self.assertIn("u_adc/DVDD: several nets, VDD VDDA",
                      self.connect(m, ["cell u_adc adc BLOCK {} {DVDD POWER -}"]))


class Audit(PowerDomainCase):
    def module(self, **changes):
        cells = {"u_aon._1_": ("inv", AON_PINS), "_2_": ("inv", CORE_PINS), "buf1": ("inv", AON_PINS),
                 "diode1": ("diode", dict(VGND="VSS", VNB="VSS"))}
        for name, (cell, pins) in changes.items():
            cells[name] = (cell, pins)
        return Module("two_rail", instances=[Instance(n, c, dict(p, A="clk")) for n, (c, p) in cells.items()])

    def test_two_rail(self):
        it = pd.resolve(two_rail(self.pdk), self.pdk)
        own = {"u_aon._1_", "_2_"}
        res = pd.audit(it, self.module(), MASTERS, own)
        self.assertEqual(res, {"cells": {"main": 1, "aon": 1}, "added": {"aon": 1, "main": 1}, "checked_pins": 14,
                               "findings": []})
        for change, words in (
                ({"u_aon._1_": ("inv", CORE_PINS)}, "u_aon._1_: in aon, but VPWR on VDD, VPB on VDD"),
                ({"_2_": ("inv", AON_PINS)}, "_2_: in main, but VPWR on VDD_AON"),
                ({"_2_": ("inv", dict(CORE_PINS, VPB="VDD_AON"))}, "_2_: in main, but VPB on VDD_AON"),
                ({"_2_": ("inv", dict(CORE_PINS, VNB=None))}, "_2_: in main, but VNB on None"),
                ({"buf1": ("inv", dict(CORE_PINS, VPB="VDD_AON"))}, "buf1 (added by the tools): its pins are in no single"),
                ({"buf1": ("nor9", CORE_PINS)}, "buf1: nor9 has no LEF"),
                ({"u_x": ("adc", {})}, "u_x: a macro no domain owns")):
            with self.subTest(words):
                found = pd.audit(it, self.module(**change), MASTERS, own)["findings"]
                self.assertEqual(len(found), 1, found)
                self.assertIn(words, found[0])

    def test_macros_and_pads(self):
        it = pd.resolve(mixed(), self.pdk)
        ring = dict(VCCD="VDD", VDDIO="VDDIO", VSSIO="VSSIO")
        cells = {"u_adc": ("adc", dict(DVDD="VDD", VDD="VDDA", VSS="VSSA")), "pad_clk": ("gpio", dict(ring, VSWITCH="ring1")),
                 "IO_CORNER": ("corner", ring)}
        def findings(**changes):
            m = Module("chip", instances=[Instance(n, c, dict(p, **changes.get(n, {}))) for n, (c, p) in cells.items()])
            return pd.audit(it, m, MASTERS, {"_1_"})["findings"]
        self.assertEqual(findings(), [])
        self.assertEqual(findings(u_adc={"VDD": "VDD"}), ["u_adc/VDD: on VDD, expected ['VDDA']"])
        self.assertEqual(findings(pad_clk={"VDDIO": "VDDA"}), ["pad_clk/VDDIO: on VDDA, expected ['VDDIO']"])
        self.assertEqual(findings(IO_CORNER={"VSSIO": "VSS"}), ["IO_CORNER/VSSIO: on VSS, expected ['VSSIO']"])
        self.assertEqual(findings(pad_clk={"VSWITCH": "VSS"}), ["pad_clk/VSWITCH: a POWER pin on VSS"])

    def test_lef(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "c.lef")
            with open(path, "w") as f:
                f.write("""MACRO inv
  CLASS CORE ;
  PIN A
    USE SIGNAL ;
  END A
  PIN VPWR
    USE POWER ;
    PORT
    END
  END VPWR
  PIN VNB
    USE GROUND ;
  END VNB
END inv
MACRO inv_2
  CLASS core SPACER ;
END inv_2
END LIBRARY
""")
            self.assertEqual(pd.lef_supplies([path]), {"inv": ("CORE", {"VPWR": "POWER", "VNB": "GROUND"}),
                                                       "inv_2": ("CORE SPACER", {})})

    def test_signoff_check(self):
        lef = "MACRO inv\n  CLASS CORE ;\n" + "".join(f"  PIN {p}\n    USE {u} ;\n  END {p}\n" for p, u in STD.items()) + "END inv\n"
        d = two_rail(self.pdk)
        digest = pd.resolve(d, self.pdk).record()["digest"]
        with tempfile.TemporaryDirectory() as td:
            def path(n):
                return os.path.join(td, n)
            with open(path("c.lef"), "w") as f:
                f.write(lef)
            with open(path("own.v"), "w") as f:
                f.write("module two_rail (clk);\n  input clk;\n  inv \\u_aon._1_ (.A(clk));\n  inv _2_ (.A(clk));\nendmodule\n")

            def run(aon="VDD_AON", built=digest):
                with open(path("t.pwr.v"), "w") as f:
                    f.write(f"module two_rail (clk);\n  input clk;\n  inv \\u_aon._1_ (.VPWR({aon}), .VPB({aon}), "
                            ".VGND(VSS), .VNB(VSS), .A(clk));\n  inv _2_ (.VPWR(VDD), .VPB(VDD), .VGND(VSS), .VNB(VSS), "
                            ".A(clk));\nendmodule\n")
                known = {"netlist": path("own.v"), "power_domains": {"digest": built}}
                ctx = types.SimpleNamespace(design=d, pdk=self.pdk, outputs={}, metrics={}, path=path,
                                            ancestor_output=known.__getitem__)
                return pd.verify(ctx, path("t.pwr.v"), [path("c.lef")]), ctx
            failure, ctx = run()
            self.assertIsNone(failure)
            check = ctx.outputs["checks"]["power_domains"]
            self.assertEqual((check["status"], check["required"], ctx.metrics["power_domain_findings"]), ("passed", True, 0))
            self.assertTrue(all(map(os.path.isfile, check["evidence"])))
            failure, ctx = run(aon="VDD")
            self.assertIn("u_aon._1_: in aon, but VPWR on VDD", failure)
            self.assertEqual(ctx.outputs["checks"]["power_domains"]["status"], "failed")
            failure, _ = run(built="0" * 16)
            self.assertIn("built with another power intent", failure)


class Regions(unittest.TestCase):
    def test_a_domain_takes_in_added_cells_only(self):
        from sipath.steps import structure
        from sipath.tools.openroad.ops import structure as ops
        scripts = []
        s = types.SimpleNamespace(value=lambda t: scripts.append(t) or "0 0")
        self.assertEqual(ops.enforce_fences_round(s, 0, ["f", "aon"], ["aon"]), ["0", "0"])
        self.assertIn("set supplied {aon}", scripts[0])
        self.assertIn('[$inst getSourceType] eq "NONE"', scripts[0])
        d = types.SimpleNamespace(groups=[Group("f", "u.", "fence"), Group("c", "v.", "cluster")],
                                  power_domains=[{"name": "main"}, {"name": "aon", "region": [0, 0, 1, 1]}])
        self.assertEqual(structure.exclusive_regions(d), ["f", "aon"])


if __name__ == "__main__":
    unittest.main()
