"""Unit tests: no tools, no PDK (python -m unittest discover tests)."""
import os
import tempfile
import types
import unittest

from sipath.netlist import parse_verilog

from sipath_sift import config, cut, drc, libmodel, replay, steps
from sipath_sift.netgraph import Graph, Pin, trace_chain

LIB = r'''
library (tiny) {
  cell ("BUF") { area : 1; pin ("A") { direction : "input"; } pin ("X") { direction : "output"; function : "A"; } }
  cell ("INV") { pin ("A") { direction : "input"; } pin ("Y") { direction : "output"; function : "!A"; }
    timing () { related_pin : "A"; cell_rise ("t") { values ("1, 2", \
      "3, 4"); } } }
  cell ("AND2") { pin ("A") { direction : "input"; } pin ("B") { direction : "input"; }
    pin ("X") { direction : "output"; function : "(A&B)"; } }
  cell ("FILL") { area : 1; }
  cell ("TIE") { pin ("LO") { direction : "output"; function : "0"; } }
  cell ("DFR") { ff ("IQ","IQ_N") { clocked_on : "CLK"; next_state : "D"; clear : "!RESET_B"; }
    pin ("CLK") { direction : "input"; clock : "true"; } pin ("D") { direction : "input"; }
    pin ("RESET_B") { direction : "input"; } pin ("Q") { direction : "output"; function : "IQ"; } }
  cell ("SDFR") { ff ("IQ","IQ_N") { clocked_on : "CLK"; next_state : "(D&!SCE) | (SCD&SCE)"; clear : "!RESET_B"; }
    pin ("CLK") { direction : "input"; } pin ("D") { direction : "input"; } pin ("SCD") { direction : "input"; }
    pin ("SCE") { direction : "input"; } pin ("RESET_B") { direction : "input"; }
    pin ("Q") { direction : "output"; function : "IQ"; }
    test_cell () { ff ("IQ","IQ_N") { clocked_on : "CLK"; next_state : "D"; clear : "!RESET_B"; }
      pin ("CLK") { direction : "input"; } pin ("D") { direction : "input"; }
      pin ("SCD") { direction : "input"; signal_type : "test_scan_in"; }
      pin ("SCE") { direction : "input"; signal_type : "test_scan_enable"; }
      pin ("RESET_B") { direction : "input"; }
      pin ("Q") { direction : "output"; function : "IQ"; signal_type : "test_scan_out"; } } }
  cell ("SEDF") { ff ("IQ","IQ_N") { clocked_on : "CLK"; next_state : "(D&DE&!SCE) | (IQ&!DE&!SCE) | (SCD&SCE)"; }
    pin ("CLK") { direction : "input"; } pin ("D") { direction : "input"; } pin ("DE") { direction : "input"; }
    pin ("SCD") { direction : "input"; } pin ("SCE") { direction : "input"; }
    pin ("Q") { direction : "output"; function : "IQ"; } }
  cell ("LAT") { latch ("IQ","IQ_N") { enable : "G"; data_in : "D"; }
    pin ("G") { direction : "input"; } pin ("D") { direction : "input"; }
    pin ("Q") { direction : "output"; function : "IQ"; } }
}
'''


def lib():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "tiny.lib")
    with open(p, "w") as fh:
        fh.write(LIB)
    return libmodel.load(p)


# two scan flops, a buffer and an inverter on the chain; rst_n through an inverter pair
SCANNED = """
module top (clk, rst_n, a, y, scan_en, scan_in_0, scan_out_0);
  input clk; input rst_n; input a; output y; input scan_en; input scan_in_0; output scan_out_0;
  wire n1, q1, q2, q1b, r1, r2, d1, tlo;
  INV ir1 (.A(rst_n), .Y(r1));
  INV ir2 (.A(r1), .Y(r2));
  AND2 g1 (.A(a), .B(q2), .X(d1));
  SDFR f1 (.CLK(clk), .D(d1), .SCD(scan_in_0), .SCE(scan_en), .RESET_B(r2), .Q(q1));
  INV ichain (.A(q1), .Y(q1b));
  SDFR f2 (.CLK(clk), .D(q1), .SCD(q1b), .SCE(scan_en), .RESET_B(rst_n), .Q(q2));
  BUF bo (.A(q2), .X(scan_out_0));
  BUF by (.A(q2), .X(y));
  FILL fill_1 ();
  TIE t1 (.LO(tlo));
endmodule
"""


class LibertyModel(unittest.TestCase):
    def test_kinds(self):
        L = lib()
        self.assertTrue(L["BUF"].is_buffer and L["INV"].is_inverter and not L["AND2"].is_buffer)
        self.assertTrue(L["FILL"].physical and not L["BUF"].physical)
        self.assertEqual(L["TIE"].tie_value, 0)
        self.assertTrue(L["DFR"].is_flop and L["DFR"].scan_pins is None)
        self.assertEqual(L["SDFR"].scan_pins, {"si": "SCD", "se": "SCE", "so": "Q"})
        self.assertEqual(L.scan_equivalent("DFR"), "SDFR")
        self.assertTrue(L["LAT"].is_latch and not L["LAT"].is_flop)
        self.assertEqual(L["SDFR"].output_kind("Q"), "q")

    def test_skipped_groups_do_not_leak(self):
        self.assertEqual(lib()["INV"].pins["Y"]["function"], "!A")


class Ports(unittest.TestCase):
    def test_add_ports(self):
        text = "module top (a,\n y);\n  input a;\n  output y;\n  assign y = a;\nendmodule\n"
        new = steps.add_ports(text, "top", [("input", "scan_en"), ("output", "scan_out_0")])
        m = parse_verilog(new, "top")
        self.assertEqual(m.port_bits(), {"a": "input", "y": "output", "scan_en": "input", "scan_out_0": "output"})

    def test_add_ports_empty_list(self):
        text = "module top ();\nendmodule\n"
        m = parse_verilog(steps.add_ports(text, "top", [("input", "s")]), "top")
        self.assertEqual(m.port_bits(), {"s": "input"})


class Tracing(unittest.TestCase):
    def setUp(self):
        self.g = Graph(parse_verilog(SCANNED, "top"), lib())

    def test_chain(self):
        r = trace_chain(self.g, "scan_in_0", {"scan_out_0"})
        self.assertIsNone(r["error"])
        self.assertEqual(r["cells"], ["f1", "f2"])
        self.assertEqual(r["inverted"], [False, True, False])

    def test_source_through_inverters(self):
        self.assertEqual(self.g.source("r2"), (Pin("", "rst_n"), False))
        self.assertEqual(self.g.source("r1"), (Pin("", "rst_n"), True))
        self.assertEqual(self.g.source("tlo")[0], 0)

    def test_tree_fanout(self):
        self.assertEqual(steps.tree_fanout(self.g, "scan_en"), 2)
        self.assertEqual(steps.tree_fanout(self.g, "rst_n"), 2)  # rst_n: ir1, f2; then one load per net

    def test_broken_chain(self):
        g = Graph(parse_verilog(SCANNED.replace(".SCD(q1b)", ".SCD(a)"), "top"), lib())
        r = trace_chain(g, "scan_in_0", {"scan_out_0"})
        self.assertIn("broken after f1", r["error"])

    def test_drc_holds_reset(self):
        found, holds, summ = drc.check(self.g, ["clk"], [])
        self.assertEqual(holds, {"rst_n": 1})
        self.assertFalse([f for f in found if f["severity"] == "error"])
        self.assertEqual(summ["flops"], 2)

    def test_drc_internal_reset_and_latch(self):
        bad = SCANNED.replace(".RESET_B(rst_n)", ".RESET_B(d1)").replace(
            "TIE t1", "LAT l1 (.G(a), .D(a), .Q());\n  TIE t1")
        found, _, _ = drc.check(Graph(parse_verilog(bad, "top"), lib()), ["clk"], [])
        rules = {f["rule"] for f in found if f["severity"] == "error"}
        self.assertEqual(rules, {"async_internal", "latch"})


class TestView(unittest.TestCase):
    def test_cut(self):
        g = Graph(parse_verilog(SCANNED, "top"), lib())
        text, m = cut.build(g, ["f1", "f2"], {"rst_n": 1, "clk": 0, "scan_en": 0}, [])
        self.assertEqual(m.pi, ["a", "scan_in_0"])
        self.assertEqual(m.po, ["y", "scan_out_0"])
        self.assertEqual(m.held, {"clk": 0, "rst_n": 1, "scan_en": 0})
        self.assertIn("assign q1 = sift_ppi_0;", text)
        self.assertIn("assign sift_ppo_1 = ((q1 & ~(scan_en)) | (q1b & scan_en));", text)
        self.assertNotIn("FILL", text)
        self.assertNotIn("SDFR", text)
        parse_verilog(text.replace("~(scan_en)", "scan_en").replace("assign sift_ppo_0 = ", "// ")
                      .replace("assign sift_ppo_1 = ", "// "), "sift_cut", assign_constants=True)

    def test_enable_flop_keeps_own_state(self):
        text = """
module top (clk, d, en, scan_en, scan_in_0, scan_out_0);
  input clk; input d; input en; input scan_en; input scan_in_0; output scan_out_0;
  SEDF f1 (.CLK(clk), .D(d), .DE(en), .SCD(scan_in_0), .SCE(scan_en), .Q(scan_out_0));
endmodule
"""
        g = Graph(parse_verilog(text, "top"), lib())
        out, _ = cut.build(g, ["f1"], {"clk": 0, "scan_en": 0}, [])
        self.assertIn("(sift_ppi_0 & ~(en))", out)

    def test_unchained_flop_refused(self):
        g = Graph(parse_verilog(SCANNED, "top"), lib())
        with self.assertRaises(ValueError):
            cut.build(g, ["f1"], {}, [])


class ShiftOrder(unittest.TestCase):
    def test_plan_with_inversion(self):
        chains = [{"si": "scan_in_0", "so": "scan_out_0", "length": 2, "cells": ["f1", "f2"], "inverted": [1]}]
        pat = {"inputs": ["sift_pi_0", "sift_ppi_0", "sift_ppi_1"], "outputs": ["sift_po_0", "sift_ppo_0", "sift_ppo_1"],
               "map": {"pi": ["a"], "po": ["y"], "ff": ["f1", "f2"], "held": {}, "masked": []},
               "patterns": ["101"], "responses": ["011"]}
        p = replay.plan(chains, pat)
        # load word bit j = value for cell j, xor the inversion before it: f1=0, f2=1^1=0
        self.assertEqual(p["load"], ["00"])
        # unload: t=0 sees f2 (1, no inversion after it), t=1 sees f1 (1 ^ inversion into f2 = 0)
        self.assertEqual(p["unload"], ["01"])
        self.assertEqual(p["ucare"], ["11"])
        self.assertEqual(p["pi"], ["1"])
        self.assertEqual(p["po"], ["0"])


class Settings(unittest.TestCase):
    def test_defaults_and_refusals(self):
        d = types.SimpleNamespace(extensions={"sift": {"chains": {"max": 2}}})
        s = config.settings(d)
        self.assertEqual(s["chains"]["max"], 2)
        self.assertEqual(s["chains"]["clock_mixing"], "no_mix")
        with self.assertRaises(ValueError):
            config.settings(types.SimpleNamespace(extensions={"sift": {"access": "jtag"}}))
        with self.assertRaises(ValueError):
            config.settings(types.SimpleNamespace(extensions={"sift": {"constraints": {"hold": {"x": 2}}}}))


if __name__ == "__main__":
    unittest.main()
