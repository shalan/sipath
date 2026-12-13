"""Unit tests: no tools, no PDK (python -m unittest discover tests)."""
import os
import tempfile
import types
import unittest

from sipath.netlist import Port, parse_verilog

from sipath_sift import config, cut, drc, edit, equiv, faults, faults_tdf, libmodel, occ, patterns, replay, report, simmodels, steps, testsdc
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
  cell ("LATN") { area : 4; latch ("IQ","IQ_N") { enable : "!GN"; data_in : "D"; }
    pin ("GN") { direction : "input"; } pin ("D") { direction : "input"; }
    pin ("Q") { direction : "output"; function : "IQ"; } }
  cell ("LAT") { latch ("IQ","IQ_N") { enable : "G"; data_in : "D"; }
    pin ("G") { direction : "input"; } pin ("D") { direction : "input"; }
    pin ("Q") { direction : "output"; function : "IQ"; } }
  cell ("OR2") { area : 2; pin ("A") { direction : "input"; } pin ("B") { direction : "input"; }
    pin ("X") { direction : "output"; function : "(A|B)"; } }
  cell ("NOR2B") { area : 2; pin ("A") { direction : "input"; } pin ("B_N") { direction : "input"; }
    pin ("Y") { direction : "output"; function : "!(A|!B_N)"; } }
  cell ("MUX2") { area : 3; pin ("A0") { direction : "input"; } pin ("A1") { direction : "input"; }
    pin ("S") { direction : "input"; } pin ("X") { direction : "output"; function : "(A0&!S)|(A1&S)"; } }
  cell ("ICG") { area : 5; clock_gating_integrated_cell : "latch_posedge";
    statetable ("CLK GATE", "M0") { table : "L L : - : L"; }
    pin ("CLK") { direction : "input"; clock_gate_clock_pin : "true"; }
    pin ("GATE") { direction : "input"; clock_gate_enable_pin : "true"; }
    pin ("GCLK") { direction : "output"; clock_gate_out_pin : "true"; state_function : "(CLK*M0)"; } }
  cell ("SICG") { area : 6; clock_gating_integrated_cell : "latch_posedge_precontrol";
    pin ("CLK") { direction : "input"; clock_gate_clock_pin : "true"; }
    pin ("GATE") { direction : "input"; clock_gate_enable_pin : "true"; }
    pin ("SCE") { direction : "input"; clock_gate_test_pin : "true"; }
    pin ("GCLK") { direction : "output"; clock_gate_out_pin : "true"; } }
  cell ("MACRO") { area : 100; pin ("A") { direction : "input"; } pin ("Z") { direction : "output"; } }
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

    def test_chain_through_jtag_mux(self):
        g = Graph(parse_verilog(SCANNED.replace(".SCD(scan_in_0)", ".SCD(si0)").replace(
            "  INV ir1", "  wire si0, lq, sel;\n  MUX2 sift_jtag_scan_mux_0 (.A0(scan_in_0), .A1(lq), .S(sel), "
            ".X(si0));\n  INV ir1"), "top"), lib())
        self.assertIsNotNone(trace_chain(g, "scan_in_0", {"scan_out_0"})["error"])
        r = trace_chain(g, "scan_in_0", {"scan_out_0"}, through={"sift_jtag_scan_mux_0": ("A0", "X")})
        self.assertIsNone(r["error"])
        self.assertEqual(r["cells"], ["f1", "f2"])

    def test_broken_chain(self):
        g = Graph(parse_verilog(SCANNED.replace(".SCD(q1b)", ".SCD(a)"), "top"), lib())
        r = trace_chain(g, "scan_in_0", {"scan_out_0"})
        self.assertIn("broken after f1", r["error"])

    def test_drc_holds_reset(self):
        found, holds, summ, todo = drc.check(self.g, ["clk"], [])
        self.assertEqual(todo, [])
        self.assertEqual(holds, {"rst_n": 1})
        self.assertFalse([f for f in found if f["severity"] == "error"])
        self.assertEqual(summ["flops"], 2)

    def test_drc_internal_reset_and_latch(self):
        bad = SCANNED.replace(".RESET_B(rst_n)", ".RESET_B(d1)").replace(
            "TIE t1", "LAT l1 (.G(a), .D(a), .Q());\n  TIE t1")
        found, _, _, _ = drc.check(Graph(parse_verilog(bad, "top"), lib()), ["clk"], [])
        rules = {f["rule"] for f in found if f["severity"] == "error"}
        self.assertEqual(rules, {"async_internal", "latch"})


# every rule sift_prep can fix, once: an internal reset (f2), a clock gate (cg), a divided clock (f4), a latch
# (l1), a macro output reaching logic (m1 -> gy)
FAULTY = """
module top (clk, rst_n, a, b, y, z);
  input clk, rst_n, a, b; output y, z;
  wire q1, q2, q3, q4, ql, gclk, dclk, dclk_n, mz, r_int;
  DFR f1 (.CLK(clk), .D(a), .RESET_B(rst_n), .Q(q1));
  AND2 gr (.A(rst_n), .B(q1), .X(r_int));
  DFR f2 (.CLK(clk), .D(b), .RESET_B(r_int), .Q(q2));
  ICG cg (.CLK(clk), .GATE(a), .GCLK(gclk));
  DFR f3 (.CLK(gclk), .D(q2), .RESET_B(rst_n), .Q(q3));
  DFR fdiv (.CLK(clk), .D(dclk_n), .RESET_B(rst_n), .Q(dclk));
  INV idiv (.A(dclk), .Y(dclk_n));
  DFR f4 (.CLK(dclk), .D(q3), .RESET_B(rst_n), .Q(q4));
  LAT l1 (.G(b), .D(q4), .Q(ql));
  MACRO m1 (.A(ql), .Z(mz));
  AND2 gy (.A(mz), .B(q1), .X(y));
  BUF bz (.A(q4), .X(z));
endmodule
"""


class TestModeRules(unittest.TestCase):
    def setUp(self):
        self.lib = lib()

    def check(self, text):
        return drc.check(Graph(parse_verilog(text, "top"), self.lib), ["clk"], [], "scan_en", "test_mode")

    def fixed(self):
        """FAULTY with scan enable added (as sift_prep does) and every fix applied: (module, fixes)."""
        mod = parse_verilog(FAULTY, "top")
        _, _, _, todo = drc.check(Graph(mod, self.lib), ["clk"], [], "scan_en", "test_mode")
        edit.Editor(mod).input("scan_en")
        return mod, drc.apply(mod, self.lib, todo, "test_mode", "scan_en", "clk")

    def test_findings_and_actions(self):
        found, holds, _, todo = self.check(FAULTY)
        errors = sorted({f["rule"] for f in found if f["severity"] == "error"})
        self.assertEqual(errors, ["async_internal", "clock_gate", "clock_internal", "latch", "x_source"])
        self.assertEqual(holds, {"rst_n": 1})
        kinds = sorted((a[0], a[-1][0][0] if a[-1] else a[1]) for a in todo)
        self.assertEqual(kinds, [("bypass", "f4"), ("force", "f2"), ("force", "gy"), ("force", "l1"),
                                 ("icg", "cg")])

    def test_fixes_clear_every_error(self):
        mod, fixes = self.fixed()
        self.assertEqual(len(fixes), 5)
        text = edit.write(mod)
        self.assertIn("SICG cg (.CLK(clk), .GATE(a), .GCLK(gclk), .SCE(scan_en));", text)
        self.assertIn("MUX2 sift_tclk_dclk (.A0(dclk), .A1(clk), .S(test_mode), .X(sift_tclk_dclk_t));", text)
        found, _, _, todo = self.check(text)
        self.assertEqual([f for f in found if f["severity"] == "error"], [])
        self.assertEqual(todo, [])
        self.assertIn("latch l1 is transparent in test mode", [f["what"] for f in found])

    def test_test_view_of_fixed_netlist(self):
        mod, _ = self.fixed()
        g = Graph(parse_verilog(edit.write(mod), "top"), self.lib)
        holds = {"rst_n": 1, "test_mode": 1, "scan_en": 0, "clk": 0}
        text, cmap = cut.build(g, ["f1", "f2", "f3", "fdiv", "f4"], holds, [])
        self.assertEqual(cmap.gated, 1)
        self.assertIn("assign sift_ppo_2 = (((a | scan_en)) ? (q2) : sift_ppi_2);", text)
        self.assertIn("assign ql = q4;", text)  # latch transparent
        self.assertIn("assign mz = 1'b0;", text)  # macro output blocked
        with self.assertRaises(ValueError):  # without test mode the latch is not transparent
            cut.build(g, ["f1", "f2", "f3", "fdiv", "f4"], {**holds, "test_mode": 0}, [])

    def test_equivalence_lines_up_after_fixes(self):
        gold = Graph(parse_verilog(FAULTY, "top"), self.lib)
        mod, _ = self.fixed()
        gate = Graph(parse_verilog(edit.write(mod), "top"), self.lib)
        res = equiv.prepare(gold, gate, {"test_mode": 0, "scan_en": 0}, [])
        self.assertEqual(res["problems"], [])
        self.assertEqual(res["flops"], 6)  # five flip-flops and the latch
        self.assertIn("clk@cg", res["clocks"])
        self.assertIn("fdiv.Q", res["clocks"])
        self.assertEqual(res["map"]["mi"], ["m1.Z"])
        # test mode 1 makes the divided clock the test clock: caught
        res = equiv.prepare(gold, gate, {"test_mode": 1, "scan_en": 0}, [])
        self.assertTrue(any("clock" in p for p in res["problems"]))

    def test_comb_loop(self):
        loop = SCANNED.replace("AND2 g1 (.A(a), .B(q2), .X(d1));", "AND2 g1 (.A(a), .B(d1), .X(d1));")
        found, _, _, _ = self.check(loop)
        self.assertIn("comb_loop", {f["rule"] for f in found if f["severity"] == "error"})

    def test_propagate(self):
        g = Graph(parse_verilog(SCANNED, "top"), self.lib)
        v = drc.propagate(g, {"rst_n": 1, "a": 0})
        self.assertEqual((v.get("r2"), v.get("d1"), v.get("tlo")), (1, 0, 0))

    def test_finder(self):
        c, pins, o = self.lib.find("a&!t", ["a", "t"])
        self.assertEqual((c.name, pins, o), ("NOR2B", {"a": "B_N", "t": "A"}, "Y"))
        self.assertEqual(self.lib.find("a|t", ["a", "t"], avoid=["OR*"]), None)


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

    def test_bus_bit_mask(self):  # "y[0]" as a pattern is a character class: it must still mask the bit y[0]
        from sipath_sift.names import matches
        self.assertTrue(matches("gpio_oeb[13]", "gpio_oeb[13]"))
        self.assertTrue(matches("gpio_oeb[13]", "gpio_oeb*"))
        text = SCANNED.replace("output y;", "output [1:0] y;").replace("(y)", "(y[0])").replace(
            "endmodule", "assign y[1] = q1;\nendmodule")
        g = Graph(parse_verilog(text, "top"), lib())
        _, m = cut.build(g, ["f1", "f2"], {"rst_n": 1, "clk": 0, "scan_en": 0}, ["y[1]"])
        self.assertEqual(m.masked, ["y[1]"])
        self.assertNotIn("y[1]", m.po)

    def test_inout_pads(self):  # an inout nothing uses is left out of the view; one the logic uses is an error
        text = SCANNED.replace("module top (", "module top (pad, ", 1).replace("input ", "inout [1:0] pad;\n  input ", 1)
        g = Graph(parse_verilog(text, "top"), lib())
        self.assertTrue(g.floating("pad[0]"))
        _, m = cut.build(g, ["f1", "f2"], {"rst_n": 1, "clk": 0, "scan_en": 0}, [])
        self.assertEqual(m.pi, ["a", "scan_in_0"])
        used = text.replace("endmodule", "INV ip (.A(pad[1]), .Y(n9));\nendmodule")
        g = Graph(parse_verilog(used, "top"), lib())
        self.assertFalse(g.floating("pad[1]"))
        with self.assertRaisesRegex(ValueError, r"inout port pad\[1\]"):
            cut.build(g, ["f1", "f2"], {"rst_n": 1, "clk": 0, "scan_en": 0}, [])

    def test_falling_edge_flops_capture_second(self):
        text = SCANNED.replace("SDFR f2 (.CLK(clk),", "INV ic (.A(clk), .Y(clkn));\n  SDFR f2 (.CLK(clkn),")
        g = Graph(parse_verilog(text, "top"), lib())
        holds = {"rst_n": 1, "clk": 0, "scan_en": 0}
        out, m = cut.build(g, ["f1", "f2"], holds, [], edges=True, clocks=["clk"])
        self.assertEqual(m.trailing, [1])
        self.assertIn("module sift_cut_phase (", out)
        self.assertIn(".sift_ppi_0(sift_p1_ppo_0)", out.split("sift_p2 (")[1])  # f2 sees f1's new state
        self.assertIn(".sift_ppi_1(sift_ppi_1)", out.split("sift_p2 (")[1])
        self.assertIn("assign sift_ppo_0 = sift_p1_ppo_0;", out)
        self.assertIn("assign sift_ppo_1 = sift_p2_ppo_1;", out)
        same, m = cut.build(g, ["f1", "f2"], holds, [], edges=False)
        self.assertEqual(m.trailing, [])
        self.assertNotIn("_phase", same)
        _, m = cut.build(Graph(parse_verilog(SCANNED, "top"), lib()), ["f1", "f2"], holds, [], edges=True,
                         clocks=["clk"])
        self.assertEqual(m.trailing, [])

    def test_tie_cell(self):
        c, pin = lib().tie(0)
        self.assertEqual((c.name, pin), ("TIE", "LO"))
        self.assertIsNone(lib().tie(1))

    def test_lockup_plan(self):
        from sipath_sift.steps import lockup_plan, trace_all
        two = """
module top (ca, cb, a, scan_en, scan_in_0, scan_out_0);
  input ca; input cb; input a; input scan_en; input scan_in_0; output scan_out_0;
  wire q1, q2, q3, can;
  INV ic (.A(ca), .Y(can));
  SDFR f0 (.CLK(can), .D(a), .SCD(scan_in_0), .SCE(scan_en), .RESET_B(1'b1), .Q(q3));
  SDFR f1 (.CLK(ca), .D(a), .SCD(q3), .SCE(scan_en), .RESET_B(1'b1), .Q(q1));
  SDFR f2 (.CLK(cb), .D(q1), .SCD(q1), .SCE(scan_en), .RESET_B(1'b1), .Q(q2));
  BUF bo (.A(q2), .X(scan_out_0));
endmodule
"""
        db_ = {"ports": {"se": "scan_en", "si": ["scan_in_0"], "so": ["scan_out_0"]},
               "constraints": {"clocks": ["ca", "cb"], "hold": {}}}
        g = Graph(parse_verilog(two, "top"), lib())
        chains, _ = trace_all(g, db_)
        self.assertEqual(chains[0]["cells"], ["f0", "f1", "f2"])
        items, bad = lockup_plan(g, chains, db_)
        self.assertEqual(bad, [])
        # f0 (falling ca) -> f1 (rising ca): one clock; f1 (rising ca) -> f2 (rising cb): a latch closed while ca is high
        self.assertEqual([(i["from"], i["to"], i["master"], i["en"]) for i in items], [("f1", "f2", "LATN", "GN")])
        rev = two.replace("SDFR f0 (.CLK(can)", "SDFR f0 (.CLK(ca)").replace("SDFR f1 (.CLK(ca)", "SDFR f1 (.CLK(can)")
        g = Graph(parse_verilog(rev, "top"), lib())
        _, bad = lockup_plan(g, trace_all(g, db_)[0], db_)
        self.assertIn("rising-edge f0 feeds falling-edge f1", bad[0])
        # through a lockup latch, the chain is the same
        locked = two.replace(".SCD(q1), .SCE(scan_en), .RESET_B(1'b1), .Q(q2)",
                             ".SCD(lq), .SCE(scan_en), .RESET_B(1'b1), .Q(q2)").replace(
            "  BUF bo", "  LATN sift_lockup_0 (.GN(ca), .D(q1), .Q(lq));\n  BUF bo").replace("wire q1,", "wire lq, q1,")
        g = Graph(parse_verilog(locked, "top"), lib())
        ch, probs = trace_all(g, db_)
        self.assertEqual((ch[0]["cells"], ch[0]["lockups"], probs["errors"]),
                         (["f0", "f1", "f2"], [{"before": 2, "inst": "sift_lockup_0"}], []))
        text, _ = cut.build(g, ["f0", "f1", "f2"], {"ca": 0, "cb": 0, "scan_en": 0}, [])
        self.assertIn("assign lq = q1;", text)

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


BEFORE = """
module top (clk, rst_n, a, y);
  input clk; input rst_n; input a; output y;
  wire q1, q2, r1, r2, d1;
  INV ir1 (.A(rst_n), .Y(r1));
  INV ir2 (.A(r1), .Y(r2));
  AND2 g1 (.A(a), .B(q2), .X(d1));
  DFR f1 (.CLK(clk), .D(d1), .RESET_B(r2), .Q(q1));
  DFR f2 (.CLK(clk), .D(q1), .RESET_B(rst_n), .Q(q2));
  BUF by (.A(q2), .X(y));
endmodule
"""


class Equivalence(unittest.TestCase):
    HOLDS, MASKS = {"scan_en": 0, "scan_in_0": 0}, ["scan_out_0"]

    def prep(self, before=BEFORE, after=SCANNED):
        L = lib()
        return equiv.prepare(Graph(parse_verilog(before, "top"), L), Graph(parse_verilog(after, "top"), L),
                             self.HOLDS, self.MASKS)

    def test_scan_insertion_lines_up(self):
        r = self.prep()
        self.assertEqual(r["problems"], [])
        gold, gate = r["texts"]
        self.assertIn("assign sift_ppo_0 = d1;", gold)
        self.assertIn("assign sift_clr_0 = ~(r2);", gold)
        self.assertIn("assign scan_en = 1'b0;", gate)
        self.assertEqual(r["map"]["pi"], ["a", "clk", "rst_n"])
        self.assertEqual(r["clocks"], ["clk"])

    def test_tap_on_existing_pads(self):  # an unused input pad becomes TCK, a constant output pad TDO
        before = BEFORE.replace("module top (", "module top (pad, tdo, ", 1).replace(
            "input ", "input pad; output tdo;\n  assign tdo = 1'b0;\n  input ", 1)
        after = SCANNED.replace("module top (", "module top (pad, tdo, ", 1).replace(
            "input ", "input pad; output tdo;\n  BUF bt (.A(pad), .X(tdo));\n  input ", 1)
        L = lib()
        r = equiv.prepare(Graph(parse_verilog(before, "top", assign_constants=True), L),
                          Graph(parse_verilog(after, "top"), L), {**self.HOLDS, "pad": 0}, self.MASKS + ["tdo"])
        self.assertEqual(r["problems"], [])
        self.assertNotIn("pad", r["map"]["pi"])

    def test_removed_flop(self):
        r = self.prep(after=SCANNED.replace("SDFR f2", "SDFR f3"))
        self.assertIn("flip-flops differ", r["problems"][0])

    def test_clock_from_another_port(self):
        r = self.prep(after=SCANNED.replace("SDFR f2 (.CLK(clk)", "SDFR f2 (.CLK(a)"))
        self.assertIn("clock(s) differ", " ".join(r["problems"]))

    def test_counterexample_table(self):
        log = "  Signal Name   Dec  Hex  Bin\n  \\gold_sift_ppo_1   0  0  0\n  \\gate_sift_ppo_1   1  1  1\n" \
              "  \\gold_sift_po_0   1  1  1\n  \\gate_sift_po_0   1  1  1\n"
        self.assertEqual(equiv.differing(log), ["sift_ppo_1"])
        self.assertEqual(equiv.name_of("sift_ppo_1", {"ff": ["f1", "f2"]}), "f2 next state")


class TestModeSdc(unittest.TestCase):
    SDC = ("create_clock -name core -period 10.0 [get_ports clk]\nset_clock_uncertainty 0.1 [get_clocks core]\n"
           "create_clock -period 25 [get_ports {slow}]\n")
    DB = {"ports": {"se": "scan_en", "si": ["scan_in_0"], "so": ["scan_out_0"]},
          "constraints": {"hold": {"rst_n": 1}, "clocks": ["clk"]}}

    def test_design_clocks(self):
        self.assertEqual(testsdc.design_clocks(self.SDC), [{"name": "core", "period": 10.0, "ports": ["clk"]},
                                                           {"name": "slow", "period": 25.0, "ports": ["slow"]}])

    def test_shift(self):
        text, period = testsdc.shift(self.DB, ["clk", "rst_n", "a", "scan_en", "scan_in_0"], ["y", "scan_out_0"],
                                     self.SDC, None, 0.2)
        self.assertEqual(period, 25.0)  # the longest design clock
        self.assertIn("create_clock -name sift_shift_clk -period 25 [get_ports clk]", text)
        self.assertIn("set_case_analysis 1 [get_ports scan_en]", text)
        self.assertIn("set_case_analysis 1 [get_ports rst_n]", text)
        self.assertIn("set_input_delay 5 -clock sift_shift_clk [get_ports {scan_in_0}]", text)
        self.assertIn("set_false_path -from [get_ports {a}]", text)
        self.assertIn("set_false_path -to [get_ports {y}]", text)
        self.assertIn("set_clock_uncertainty 0.1", text)

    def test_functional_pins_cut_in_shift(self):
        g = Graph(parse_verilog(SCANNED, "top"), lib())
        self.assertEqual(testsdc.data_pins(g, ["f1", "f2"]), ["f1/D", "f2/D"])
        text, _ = testsdc.shift(self.DB, [], [], self.SDC, None, 0.2, ["r[0]_reg/D"])
        self.assertIn("set_false_path -to [get_pins {r\\[0\\]_reg/D}]", text)

    def test_capture(self):
        text = testsdc.capture(self.DB, self.SDC, 0.2)
        self.assertTrue(text.startswith(self.SDC.rstrip()))
        self.assertIn("set_case_analysis 0 [get_ports scan_en]", text)
        self.assertIn("set_output_delay 2 -clock core [get_ports {scan_out_0}]", text)

    def test_shift_keeps_the_port_environment(self):
        sdc = self.SDC + "set_load 0.02 [all_outputs]\n  set_driving_cell -lib_cell buf_2 [all_inputs]\nset_max_fanout 8 [current_design]\nset_input_delay 2 -clock core [get_ports a]\n"
        text, _ = testsdc.shift(self.DB, [], [], sdc, None, 0.2)
        for line in ("set_load 0.02 [all_outputs]", "set_driving_cell -lib_cell buf_2 [all_inputs]",
                     "set_max_fanout 8 [current_design]"):
            self.assertIn(line, text)
        self.assertNotIn("set_input_delay 2 -clock core", text)

    def test_shift_needs_a_period(self):
        with self.assertRaises(ValueError):
            testsdc.shift(self.DB, [], [], "# no clocks\n", None, 0.2)


class SimModels(unittest.TestCase):
    def test_flop_with_clear(self):
        m = simmodels.cell_module(lib()["SDFR"])
        self.assertIn("always @(posedge CLK or negedge RESET_B)", m)
        self.assertIn("if (!RESET_B) IQ <= 1'b0;", m)
        self.assertIn("else IQ <= ((D & ~(SCE)) | (SCD & SCE));", m)
        self.assertIn("assign Q = IQ;", m)

    def test_enable_flop_and_gates(self):
        self.assertIn("IQ <= ((((D & DE) & ~(SCE)) | ((IQ & ~(DE)) & ~(SCE))) | (SCD & SCE));",
                      simmodels.cell_module(lib()["SEDF"]))
        self.assertIn("assign Y = ~(A);", simmodels.cell_module(lib()["INV"]))
        self.assertIn("assign LO = 1'b0;", simmodels.cell_module(lib()["TIE"]))

    def test_latch_gate_macro(self):
        L = lib()
        self.assertIn("always @*\n    if (G) IQ = D;", simmodels.cell_module(L["LAT"]))
        icg = simmodels.cell_module(L["SICG"])
        self.assertIn("always @* if (!CLK) en = GATE | SCE;", icg)
        self.assertIn("assign GCLK = CLK & en;", icg)
        self.assertIn("assign Z = 1'b0;", simmodels.cell_module(L["MACRO"]))

    def test_refused_and_physical(self):
        g = Graph(parse_verilog(SCANNED, "top"), lib())
        text = simmodels.models(g)
        self.assertIn("module FILL ();", text)
        self.assertEqual(text.count("module SDFR "), 1)


class ShiftOrder(unittest.TestCase):
    def model(self):
        # chain f1 -> f2 with an inversion into f2 (link 1), and a second, shorter chain of one cell
        g = Graph(parse_verilog(SCANNED.replace("input scan_in_0;", "input scan_in_0; input scan_in_1;").replace(
            "output scan_out_0;", "output scan_out_0; output scan_out_1;").replace(
            "scan_in_0, scan_out_0", "scan_in_0, scan_out_0, scan_in_1, scan_out_1"), "top"), lib())
        chains = [{"si": "scan_in_0", "so": "scan_out_0", "length": 2, "cells": ["f1", "f2"], "inverted": [1]},
                  {"si": "scan_in_1", "so": "scan_out_1", "length": 1, "cells": ["f3"], "inverted": []}]
        pat = {"inputs": ["sift_pi_0", "sift_ppi_0", "sift_ppi_1", "sift_ppi_2"],
               "outputs": ["sift_po_0", "sift_ppo_0", "sift_ppo_1", "sift_ppo_2"],
               "map": {"pi": ["a"], "po": ["y"], "ff": ["f1", "f2", "f3"], "held": {"rst_n": 1}, "masked": []},
               "patterns": ["1011"], "responses": ["0110"]}
        db_ = {"ports": {"se": "scan_en"}, "constraints": {"clocks": ["clk"]}}
        return g, patterns.model(g, db_, pat, chains, 50)

    def test_model_with_inversion_and_padding(self):
        _, m = self.model()
        pt = m.patterns[0]
        # chain 0: f1 gets 0, f2 gets 1 through an inversion -> pin bit 0; f2's value is shifted first
        self.assertEqual(pt["load"], ["00", "X1"])  # chain 1 is one shorter: padded with X first
        # unload: f2 (1) comes out first, then f1 (1, inverted on the way through f2) -> 1, 0
        self.assertEqual(pt["unload"], ["10", "0X"])
        self.assertEqual((pt["pi"], pt["po"]), ("1", "0"))
        self.assertEqual([r for _, r, _ in m.inputs], ["clock", "held", "pi", "se", "si", "si"])
        self.assertEqual(m.po, ["y"])

    def test_stil(self):
        _, m = self.model()
        text = patterns.stil(m, date="2026-12-10")
        self.assertIn('"scan_in_1" In { ScanIn; }', text)
        self.assertIn("ScanCells \"f1\" ! \"f2\";", text)
        self.assertIn("ScanInversion 1;", text)
        self.assertIn("\"_clk\" { 0P { '0ns' D; '25ns' D/U; '45ns' D; } }", text)
        self.assertIn('"pattern 0": Call "load_unload" { "scan_in_0" = 00; "scan_in_1" = 01; }', text)
        self.assertIn('Call "capture" { "_pi" = 1; "_po" = L; }', text)
        self.assertIn('"unload": Call "load_unload" { "scan_out_0" = HL; "scan_out_1" = LX; }', text)
        self.assertIn('"rst_n" = 1;', text)
        self.assertEqual(text.count("{"), text.count("}"))

    def test_testbench_and_data(self):
        g, m = self.model()
        f = patterns.mem_files(m)
        self.assertEqual(f["load"], "00\n01\n")
        self.assertEqual((f["unload"], f["ucare"]), ("10\n00\n", "11\n10\n"))
        tb = patterns.testbench(m, g)
        self.assertIn("assign rst_n = sift_setup_r ? 1'b0 : 1'b1;", tb)  # opposite during test_setup
        self.assertIn("assign a = sift_piv[0];", tb)
        self.assertIn("wire [1:0] sift_sov = {scan_out_1, scan_out_0};", tb)
        self.assertIn("task sift_cycle_clock; begin #(5); sift_clk_r = 1; #(20); sift_clk_r = 0; #(5); end endtask", tb)
        # every name the testbench declares is its own (a design port called start, np or dir cannot clash)
        import re
        code = "\n".join(x for x in tb.splitlines() if not x.lstrip().startswith("//"))
        own = set(re.findall(r"\b(?:reg|wire|integer|task)\b[^;]*?\b([A-Za-z_]\w*)\s*(?:=|;|\[|,)", code))
        ports = {p.name for p in g.mod.ports}
        self.assertFalse({x for x in own if not x.startswith("sift_")} - ports)


class TestTime(unittest.TestCase):
    def test_test_time(self):
        from sipath_sift.steps import test_time
        self.assertAlmostEqual(test_time(45, 28, 100), (45 * 29 + 28) * 100e-6)

    def test_fewest_chains(self):
        from sipath_sift import steps

        class Plan:  # one clock domain of 100 flops: OpenROAD's count is ceil(100 / max_length)
            def __init__(self):
                self.length = None

            def run(self, cmd):
                import re as _re
                m = _re.search(r"-max_length (\d+)", cmd)
                if cmd.startswith("set_dft_config"):
                    self.length = int(m.group(1)) if m else None
                n = 1 if self.length is None else -(-100 // self.length)
                return type("R", (), {"output": f"Number of chains: {n}\n"})()
        # 10 patterns at 100 ns: one chain of 100 takes (10 * 101 + 100) * 1e-4 = 0.111 ms
        r = steps.fewest_chains(Plan(), 8, "no_mix", "se", "si_{}", "so_{}", 100, 10, 100.0, 0.03)
        self.assertEqual((r["chains"], r["length"], r["met"]), (4, 25, True))  # 0.0285 ms; 3 chains: 0.0374
        r = steps.fewest_chains(Plan(), 8, "no_mix", "se", "si_{}", "so_{}", 100, 10, 100.0, 0.001)
        self.assertEqual((r["chains"], r["met"]), (8, False))


class Report(unittest.TestCase):
    DB = {"drc": [{"rule": "async_input", "severity": "info", "what": "rst_n held", "fix": ""},
                  {"rule": "undriven", "severity": "warning", "what": "net n", "fix": ""}],
          "fixes": [{"fix": "xblk", "what": "macro output blocked: mz (1 pin(s))", "added": ["sift_xblk_mz"]}],
          "ports": {"tm": "test_mode"}, "flops": {"flops": 2, "scannable": 2, "excluded": 0},
          "chains": [{"si": "scan_in_0", "so": "scan_out_0", "length": 2, "cells": ["f1", "f2"], "inverted": [1]}],
          "constraints": {"hold": {"rst_n": 1, "test_mode": 1}},
          "atpg": {"patterns": 3, "seconds": 0.1, "coverage": {"faults": 100, "detected": 98, "coverage_pct": 98.0}}}
    SIGNOFF = {"checks": ["drc", "sift_chain", "sift_equiv", "sift_timing"], "required": ["sift_chain", "sift_equiv"],
               "sift_chain": {"pass": True, "chains": 1, "lengths": [2]},
               "sift_equiv": {"pass": True, "flops": 2, "method": "paired nets", "clocks": ["clk"]},
               "sift_timing": {"pass": False, "reason": "shift: setup", "judged": ["setup", "hold"],
                               "shift": {"wns": -0.1, "whs": 0.1, "corners": 9, "sdc": "s.sdc", "drv": {}},
                               "capture": {"wns": 1.0, "whs": 0.1, "corners": 9, "sdc": "c.sdc", "drv": {}}}}
    REPLAY = {"replayed": 3, "of": 3, "failed": 0, "simulator": "verilator",
              "icarus_sample": {"replayed": 3, "failed": 0}}

    def test_verdict(self):
        v = report.verdict(self.DB, self.SIGNOFF, self.REPLAY, 95, "patterns=3 unobservable=2]")
        st = {n: s for n, s, _ in v["items"]}
        self.assertEqual(st, {"design rules": "passed", "scan chains (sift_chain)": "passed",
                              "equivalence (sift_equiv)": "passed", "test-mode timing (sift_timing)": "reported",
                              "stuck-at coverage": "passed", "pattern replay": "passed"})
        self.assertEqual(v["verdict"], "passed")
        d = dict((n, x) for n, _, x in v["items"])
        self.assertIn("2 undetected, proven untestable", d["stuck-at coverage"])
        v = report.verdict(self.DB, self.SIGNOFF, self.REPLAY, 95, "unobservable=1]")
        self.assertIn("2 undetected: 1 proven untestable (Quaigh's last progress line), 1 not shown as proven",
                      dict((n, x) for n, _, x in v["items"])["stuck-at coverage"])
        self.assertTrue(any("macros' own logic is not tested" in n for n in v["notes"]))
        self.assertTrue(any("not judged" in n for n in v["notes"]))
        db2 = {**self.DB, "atpg": {**self.DB["atpg"], "trailing": 3}}
        self.assertTrue(any("3 falling-edge" in n for n in report.verdict(db2, self.SIGNOFF, self.REPLAY, 95)["notes"]))

    def test_failures_and_omissions(self):
        sign = {**self.SIGNOFF, "required": [*self.SIGNOFF["required"], "sift_timing"]}
        v = report.verdict(self.DB, sign, {**self.REPLAY, "replayed": 2, "of": 3}, None)
        st = {n: s for n, s, _ in v["items"]}
        self.assertEqual((st["test-mode timing (sift_timing)"], st["stuck-at coverage"]), ("failed", "reported"))
        self.assertEqual(v["verdict"], "failed")
        self.assertTrue(any("2 of 3 patterns" in n for n in v["notes"]))
        v = report.verdict(self.DB, None, None, None)
        self.assertEqual(v["verdict"], "omitted")
        self.assertEqual(report.line(v)[:12], "DFT OMITTED ")

    def test_test_time_target(self):
        db2 = {**self.DB, "stitch": {"target": {"target_ms": 0.05, "estimate_ms": 0.04, "patterns": 3, "met": True}}}
        vol = {"time_ms": 0.06, "cycles": 600, "period_ns": 100.0, "chains": 1, "shift_length": 2}
        v = report.verdict(db2, self.SIGNOFF, self.REPLAY, 95, "", vol)
        self.assertEqual([s for n, s, _ in v["items"] if n == "test time"], ["failed"])
        self.assertEqual(v["verdict"], "failed")

    def test_markdown_and_volume(self):
        g, m = ShiftOrder().model()
        vol = report.volume(m)
        self.assertEqual((vol["cycles"], vol["data_bits"], vol["care_bits"]), (1 * 3 + 2, 10, 8))
        v = report.verdict(self.DB, self.SIGNOFF, self.REPLAY, 95)
        md = report.markdown("top", v, self.DB, self.SIGNOFF, vol, {"STIL": "p/top.stil"})
        for s in ("## DFT verification: PASSED", "| xblk | macro output blocked", "| 0 | scan_in_0 | scan_out_0 | 2 | 1 |",
                  "| shift | -0.1 ns |", "| detected | 98 | 98.00% |", "| tester cycles | 5 (50 ns each) |",
                  "Held during test: `rst_n` = 1, `test_mode` = 1."):
            self.assertIn(s, md)

    def test_fault_classes(self):
        fr = {"faults": 10, "classes": {c: 0 for c in faults.CLASSES}, "test_coverage_pct": 87.5,
              "fault_coverage_pct": 70.0, "by_reason": [("proven untestable (SAT)", 2)], "by_cell": [("AND2", 2)],
              "missed": ["g/A stuck-at-1 (undetected)"], "file": "sift_faults.json"}
        fr["classes"].update(detected=6, chain=1, redundant=2, undetected=1)
        db2 = {**self.DB, "atpg": {**self.DB["atpg"], "faults": fr}}
        v = report.verdict(db2, self.SIGNOFF, self.REPLAY, 95, "unobservable=2]")
        self.assertIn("test coverage 87.5 % of 10 faults on cell pins, 2 untestable, 1 missed",
                      dict((n, x) for n, _, x in v["items"])["stuck-at coverage"])
        self.assertFalse(any("no breakdown" in n for n in v["notes"]))
        md = report.markdown("top", v, db2, self.SIGNOFF, None, {})
        for s in ("## Faults", "| redundant | 2 | 20.00% |", "| chain | 1 |", "`g/A stuck-at-1 (undetected)`"):
            self.assertIn(s, md)
        self.assertNotIn("| tied |", md)


class BoundaryScan(unittest.TestCase):
    PORTS = [Port("clk", "input"), Port("d", "input", 2), Port("q", "output")]
    PINS = {k: k for k in ("tck", "tms", "tdi", "tdo", "trst_n")}

    def test_plan_wrapper_bsdl(self):
        from sipath_sift import jtag
        cells = jtag.plan(self.PORTS, {"clk"})
        self.assertEqual([(c["cell"], c["bit"], c["dir"]) for c in cells],
                         [(0, "d[0]", "input"), (1, "d[1]", "input"), (2, "q", "output")])
        with self.assertRaises(ValueError):
            jtag.plan([Port("io", "inout")], set())
        w = jtag.wrapper("top", "top_core", self.PORTS, cells, self.PINS, 0x1234567F)
        self.assertIn("sift_tap #(.IDCODE(32'h1234567f), .HAS_SCAN(0), .HAS_AT_SPEED(0)) sift_jtag_tap", w)
        ws = jtag.wrapper("top", "top_core", self.PORTS, cells, self.PINS, 1,
                          scan={"clocks": ["clk"], "resets": {}, "buffer": ("BUF", "A", "X"),
                                "mux": ("MUX", "A0", "A1", "S", "X")})
        self.assertIn(f"MUX {jtag.SCAN_PREFIX}clkmux_0 (.A0(clk), .A1(sift_scan_clk), .S(sift_scan_sel), "
                      ".X(sift_c_clk));", ws)
        self.assertIn(f"BUF {jtag.SCAN_RET} (.A(sift_bs_chain[3]), .X(sift_scan_ret));", ws)
        self.assertIn(".scan(sift_scan_sel), .si(sift_bs_chain[0])", ws)
        self.assertIn("assign sift_c_clk = clk;", w)  # no cell: straight through
        self.assertIn(".si(sift_bs_chain[2]), .pi(sift_c_q), .so(sift_bs_chain[3]), .po(q)", w)
        self.assertIn(".mode(sift_bs_mode_in), .scan(sift_scan_sel), .si(sift_bs_chain[0]), .pi(d[0])", w)
        b = jtag.bsdl("top", self.PORTS, cells, self.PINS, 0x1234567F, linkage=[("scan_en", "input")])
        self.assertIn("BOUNDARY_LENGTH of top : entity is 3;", b)
        self.assertIn('"0 (BC_1, q, output2, X),"', b)  # cell 0 is next to TDO: the last one from TDI
        self.assertIn('"2 (BC_1, d(0), input, X)";', b)
        self.assertIn(f'IDCODE_REGISTER of top : entity is "{0x1234567F:032b}";', b)
        self.assertIn("scan_en : in bit", b)

    def test_testbench_probes(self):
        from sipath_sift import jtag
        cells = jtag.plan(self.PORTS, {"clk"})
        tb = jtag.testbench("top", self.PORTS, cells, self.PINS, 1, {"clk": 0})
        self.assertIn("SIFT_JTAG_RESULT", tb)
        self.assertIn("sift_dut.sift_c_d[1]", tb)
        tb = jtag.testbench("top", self.PORTS, cells, self.PINS, 1, {"clk": 0}, probe=lambda b: b != "d[1]")
        self.assertNotIn("sift_dut.sift_c_d[1]", tb)

    def test_merge(self):
        from sipath_sift import jtag
        core = parse_verilog("""module top (d, q); input d; output q; wire n;
          INV i1 (.A(d), .Y(n)); BUF b1 (.A(n), .X(q)); endmodule""", "top")
        wrap = parse_verilog("""module top (d, q, tck); input d; output q; input tck; wire sift_c_d, sift_c_q;
          top_core sift_core (.d(sift_c_d), .q(sift_c_q));
          MUX2 sift_jtag_1 (.A0(d), .A1(tck), .S(tck), .X(sift_c_d));
          BUF sift_jtag_2 (.A(sift_c_q), .X(q)); endmodule""", "top")
        m = jtag.merge(core, wrap, self.PINS)
        conns = {i.name: i.conns for i in m.instances}
        self.assertEqual(conns["i1"]["A"], "sift_c_d")
        self.assertEqual(conns["b1"]["X"], "sift_c_q")
        self.assertNotIn("sift_core", conns)
        self.assertEqual([p.name for p in m.ports], ["d", "q", "tck"])
        bad = parse_verilog("""module top (d, q); input d; output q; wire sift_jtag_n1;
          INV i1 (.A(d), .Y(sift_jtag_n1)); BUF b1 (.A(sift_jtag_n1), .X(q)); endmodule""", "top")
        with self.assertRaises(RuntimeError):
            jtag.merge(bad, wrap, self.PINS)

    def test_flop_held_in_reset_is_constant(self):
        text = SCANNED.replace("FILL fill_1 ();", "DFR tap (.CLK(tck), .D(a), .RESET_B(trst_n), .Q(tq));\n"
                               "  AND2 g2 (.A(tq), .B(a), .X(y2));")
        text = text.replace("input clk;", "input clk; input tck; input trst_n; output y2;")
        text = text.replace("module top (clk,", "module top (tck, trst_n, y2, clk,")
        g = Graph(parse_verilog(text, "top"), lib())
        holds = {"rst_n": 1, "clk": 0, "scan_en": 0, "trst_n": 0, "tck": 0}
        self.assertEqual(drc.propagate(g, holds).get("tq"), 0)
        out, _ = cut.build(g, ["f1", "f2"], holds, [])
        self.assertIn("assign tq = 1'b0;", out)
        with self.assertRaises(ValueError):  # not held: the test view cannot model it
            cut.build(g, ["f1", "f2"], {**holds, "trst_n": 1}, [])
        findings, h, _, _ = drc.check(g, ["clk"], ["tap"], "scan_en", "test_mode", {"trst_n": 0})
        self.assertNotIn("trst_n", h)  # an excluded flop's reset is not held inactive
        self.assertFalse([f for f in findings if f["severity"] != "info" and "tap" in f["what"]])

    def test_verdict_item(self):
        db2 = {**Report.DB, "jtag": {"cells": [1, 2], "pins": self.PINS}}
        rp = {**Report.REPLAY, "jtag": {"checks": 10, "failed": 1, "fails": ["IDCODE after reset"], "cells": 2}}
        v = report.verdict(db2, Report.SIGNOFF, rp, 95, "")
        self.assertEqual([st for n, st, _ in v["items"] if n == "boundary scan"], ["failed"])


class JtagScan(unittest.TestCase):
    CELLS = [{"cell": 0, "bit": "d[0]", "dir": "input"}, {"cell": 1, "bit": "d[1]", "dir": "input"},
             {"cell": 2, "bit": "q", "dir": "output"}]

    def model(self):
        from types import SimpleNamespace
        return SimpleNamespace(pi=["d[0]", "d[1]"], po=["q"], inputs=[], chains=[{"length": 2}, {"length": 1}],
                               patterns=[{"load": ["10", "X1"], "pi": "01", "unload": ["11", "0X"], "po": "1"},
                                         {"load": ["01", "X0"], "pi": "10", "unload": ["00", "1X"], "po": "0"}])

    def test_streams(self):
        from sipath_sift import jtag
        st = jtag.scan_streams(self.model(), self.CELLS, [])
        # shifted first: chain 1 (nearest TDO), chain 0, then the boundary cells from the far end (cell 2 first)
        self.assertEqual(st["length"], 6)
        self.assertEqual(st["tdi"], ["110010", "001001", "000000"])
        self.assertEqual(st["tdo"], ["XXXXXX", "0111XX", "1000XX"])

    def test_svf(self):
        from sipath_sift import jtag
        self.assertEqual(jtag._hex("110010"), "13")
        self.assertEqual(jtag._hex("0111XX", True), "0f")
        v = jtag.svf("top", jtag.scan_streams(self.model(), self.CELLS, []))
        self.assertIn("SIR 4 TDI (4);", v)  # SCAN = 0100
        self.assertIn("SDR 6 TDI (13);\n", v)
        self.assertIn("SDR 6 TDI (24) TDO (0e) MASK (0f);", v)
        self.assertIn("SDR 6 TDI (00) TDO (01) MASK (0f);", v)
        self.assertEqual(v.count("SDR "), 3)

    def test_bsdl_private_scan(self):
        from sipath_sift import jtag
        b = jtag.bsdl("top", BoundaryScan.PORTS, self.CELLS, BoundaryScan.PINS, 1, scan=True)
        self.assertIn("SCAN (0100)", b)
        self.assertIn('INSTRUCTION_PRIVATE of top : entity is "SCAN";', b)
        self.assertNotIn("SCAN (0100)", jtag.bsdl("top", BoundaryScan.PORTS, self.CELLS, BoundaryScan.PINS, 1))

    def test_testbench(self):
        from sipath_sift import jtag
        st = jtag.scan_streams(self.model(), self.CELLS, [])
        tb = jtag.scan_testbench("top", BoundaryScan.PORTS, BoundaryScan.PINS, st, {}, 100, 0, None,
                                 [Port("scan_en", "input")])
        self.assertIn("reg scan_en;", tb)
        self.assertIn(".scan_en(scan_en)", tb)
        self.assertIn("sift_sir(4'b0100);", tb)
        self.assertEqual(tb.count("; sift_sdr;"), 3)
        self.assertIn("SIFT_SCAN_RESULT patterns=%0d", tb)

    def test_test_mode_or(self):
        from sipath_sift import jtag
        m = parse_verilog("module top (tm, a, y);\n input tm; input a; output y;\n"
                          "  AND2 g (.A(a), .B(tm), .X(y));\nendmodule\n", "top")
        f = jtag.test_mode_or(m, lib(), "tm", ())
        g = {i.name: i for i in m.instances}
        orc = g[f["added"][0]]
        self.assertEqual(orc.cell, "OR2")
        self.assertEqual(sorted(orc.conns.values())[1:], sorted(["sift_scan_sel", "tm"]))
        self.assertNotEqual(g["g"].conns["B"], "tm")
        self.assertIn(g["g"].conns["B"], orc.conns.values())


class JtagOnly(unittest.TestCase):
    """access: jtag: the access view, TAP pins on a harness's pads, the pad-level BSDL, the OpenFrame template."""
    HOOKED = """
module top (clk, a, y, tck);
  input clk; input a; output y; input tck;
  wire se, si0, q1, q2, sel, tlo;
  BUF hse (.A(sel), .X(se));
  LAT lock (.G(tck), .D(tlo), .Q(si0));
  SDFR f1 (.CLK(clk), .D(a), .SCD(si0), .SCE(se), .RESET_B(clk), .Q(q1));
  SDFR f2 (.CLK(clk), .D(q1), .SCD(q1), .SCE(se), .RESET_B(clk), .Q(q2));
  BUF by (.A(q2), .X(y));
  TIE t1 (.LO(tlo));
  assign sel = tlo;
endmodule
"""
    PORTS = [Port("gpio_in", "input", 14), Port("gpio_out", "output", 14), Port("gpio_oeb", "output", 14),
             Port("analog_io", "inout", 14)]
    PINS = {"tck": "gpio_in[9]", "tms": "gpio_in[10]", "tdi": "gpio_in[11]", "trst_n": "gpio_in[12]",
            "tdo": "gpio_out[13]", "tdo_oeb": "gpio_oeb[13]"}

    def test_access_cut(self):
        from sipath_sift import access
        mod = parse_verilog(self.HOOKED, "top", assign_constants=True)
        self.assertTrue(access.has_net(mod, "se") and not access.has_net(mod, "nothing"))
        v = access.cut(mod, lib(), ["se", "scan_in_0"], ["scan_out_0"], {"scan_in_0": "si0", "scan_out_0": "q2"})
        names = {p.name: p.direction for p in v.ports}
        self.assertEqual((names["se"], names["scan_in_0"], names["scan_out_0"]), ("input", "input", "output"))
        insts = {i.name: i for i in v.instances}
        self.assertEqual(insts["hse"].conns["X"], f"{access.CUT}se_hse")  # cut from the TAP's buffer
        self.assertEqual(insts["lock"].conns["Q"], f"{access.CUT}si0_lock")
        self.assertEqual(insts["f1"].conns["SCE"], "se")  # the loads stay on the net, now a port
        self.assertIn(("si0", "scan_in_0"), v.assigns)
        self.assertIn(("scan_out_0", "q2"), v.assigns)
        db_ = {"ports": {"se": "se", "si": ["scan_in_0"], "so": ["scan_out_0"], "tm": None, "virtual": True},
               "stitch": {"jtag_scan": {"nets": {"scan_in_0": "si0", "scan_out_0": "q2", "se": "se"}}}}
        self.assertEqual(access.port_nets(db_), (["se", "scan_in_0"], ["scan_out_0"],
                                                 {"scan_in_0": "si0", "scan_out_0": "q2"}, {}))
        # recorded pins: what the hookup's buffers drove, wherever repair moved them
        g = Graph(parse_verilog(self.HOOKED, "top", assign_constants=True), lib())
        self.assertEqual(access.sinks(g, "sel"), [["f1", "SCE"], ["f2", "SCE"], ["lock", "D"]])  # through hse
        self.assertEqual(access.driver(g, "y"), ["f2", "Q"])  # back through the buffer
        mod = parse_verilog(self.HOOKED, "top", assign_constants=True)
        v = access.cut(mod, lib(), ["scan_en"], ["scan_out_0"], {},
                       {"scan_en": [["f1", "SCE"], ["f2", "SCE"]], "scan_out_0": ["f2", "Q"]})
        insts = {i.name: i for i in v.instances}
        # the cut is above hse's tree: sel feeds the latch too, so hse's output is cut and joined to the port
        g0 = Graph(parse_verilog(self.HOOKED, "top", assign_constants=True), lib())
        self.assertEqual(access.roots(g0, [["f1", "SCE"], ["f2", "SCE"]]), ({"se"}, []))
        self.assertEqual(access.roots(g0, [["lock", "D"]]), (set(), [["lock", "D"]]))  # sel feeds more: no cut
        self.assertEqual((insts["f1"].conns["SCE"], insts["hse"].conns["X"]), ("se", f"{access.CUT}se_hse"))
        self.assertIn(("se", "scan_en"), v.assigns)
        self.assertIn(("scan_out_0", "q2"), v.assigns)
        mod = parse_verilog(self.HOOKED, "top", assign_constants=True)  # a driver on the port's own name is cut
        v = access.cut(mod, lib(), ["se"], [], {}, {"se": [["f1", "SCE"]]})
        self.assertEqual({i.name: i for i in v.instances}["hse"].conns["X"], f"{access.CUT}se_hse")
        with self.assertRaises(RuntimeError):
            access.cut(parse_verilog(self.HOOKED, "top", assign_constants=True), lib(), ["scan_en"], [], {},
                       {"scan_en": [["gone", "SCE"]]})
        d = tempfile.mkdtemp()
        src = os.path.join(d, "n.v")
        with open(src, "w") as fh:
            fh.write(self.HOOKED)
        self.assertEqual(access.view(src, "top", lib(), {"ports": {}}, os.path.join(d, "a.v")), src)
        out = access.view(src, "top", lib(), db_, os.path.join(d, "a.v"))
        self.assertIn("scan_out_0", open(out).read())

    def test_bound_pins_plan_bsdl(self):
        from sipath_sift import jtag
        self.assertEqual(jtag.bound_pins(self.PINS, self.PORTS), set(self.PINS.values()))
        self.assertEqual(jtag.bound_pins({"tck": "tck"}, self.PORTS), set())
        skip = {"gpio_in[0]"} | jtag.bound_pins(self.PINS, self.PORTS)
        cells = jtag.plan(self.PORTS, skip, include=["gpio_in[1]", "gpio_in[2]", "gpio_out[5]"])
        self.assertEqual([c["bit"] for c in cells], ["gpio_in[1]", "gpio_in[2]", "gpio_out[5]"])  # no inout error
        w = jtag.wrapper("top", "core", self.PORTS, cells, self.PINS, 1)
        self.assertIn("module top (gpio_in, gpio_out, gpio_oeb, analog_io);", w)  # no new port
        self.assertIn(".tck(gpio_in[9]), .tms(gpio_in[10]), .tdi(gpio_in[11]), .trst_n(gpio_in[12]), "
                      ".tdo(gpio_out[13]), .tdo_en(sift_tdo_en)", w)
        self.assertIn("assign gpio_oeb[13] = ~sift_tdo_en;", w)
        self.assertNotIn("assign gpio_out[13] =", w)  # the TAP drives it, not the core
        self.assertIn(".analog_io(analog_io)", w)
        b = jtag.bsdl("top", self.PORTS, cells, self.PINS, 1)
        self.assertIn("attribute TAP_SCAN_CLOCK of gpio_in_9", b)
        self.assertIn("gpio_out_13 : out bit", b)
        self.assertIn('"0 (BC_1, gpio_out_5, output2, X),"', b)
        self.assertNotIn("gpio_in : in bit_vector", b)
        tb = jtag.testbench("top", self.PORTS, cells, self.PINS, 1, {"gpio_in[0]": 0})
        self.assertIn("sift_dut (.gpio_in(gpio_in), .gpio_out(gpio_out), .gpio_oeb(gpio_oeb), "
                      ".analog_io(analog_io));", tb)
        self.assertIn("gpio_in[10] = 1'b1;", tb)  # TMS high from the start
        self.assertIn("sift_tdo = gpio_out[13];", tb)

    def test_check_bound(self):
        text = """
module top (gpio_in, gpio_out, gpio_oeb, lo);
  input [3:0] gpio_in; output [3:0] gpio_out; output [3:0] gpio_oeb; input [3:0] lo;
  wire n;
  BUF b0 (.A(gpio_in[0]), .X(gpio_out[0]));
  TIE t (.LO(n));
  assign gpio_out[1] = lo[1];
  assign gpio_oeb[1] = n;
endmodule
"""
        mod = parse_verilog(text, "top", assign_constants=True)
        ok = {"tck": "gpio_in[1]", "tms": "gpio_in[2]", "tdi": "gpio_in[3]", "trst_n": "trst_n",
              "tdo": "gpio_out[1]", "tdo_oeb": "gpio_oeb[1]"}
        from sipath_sift import jtag
        self.assertEqual(steps.check_bound(mod, lib(), ok, jtag.bound_pins(ok, mod.ports)), [])
        bad = {**ok, "tck": "gpio_in[0]", "tdo": "gpio_out[0]", "tms": "gpio_out[2]", "tdo_oeb": "nowhere"}
        errs = steps.check_bound(mod, lib(), bad, jtag.bound_pins(bad, mod.ports))
        self.assertEqual(len(errs), 4, errs)
        self.assertTrue(any("gpio_in[0] is used by the design" in e for e in errs))
        self.assertTrue(any("gpio_out[0] is driven by the design's logic" in e for e in errs))

    def test_openframe_template(self):
        from sipath import templates
        from sipath_sift import openframe  # noqa: F401  (registers the template)
        t = templates.get("openframe_sift")
        v = t.values({"inputs": "4", "outputs": "4"})
        self.assertEqual((v["tck"], v["tms"], v["tdi"], v["trst"], v["tdo"]), (9, 10, 11, 12, 13))
        with self.assertRaises(ValueError):
            t.values({"inputs": "5", "outputs": "5"})  # 1 + 10 + 5 JTAG pads > 15
        with self.assertRaises(ValueError):
            t.values({"idcode": "0x2"})
        d = tempfile.mkdtemp()
        t.render(d, {"name": "of", "inputs": "2", "outputs": "3"})
        import yaml
        y = yaml.safe_load(open(os.path.join(d, "design.yaml")))
        s = config.settings(types.SimpleNamespace(extensions=y["extensions"]))
        self.assertEqual(s["access"], "jtag")
        self.assertEqual(s["tap"]["pins"]["tdo_oeb"], "gpio_oeb[10]")  # 1 + 2 + 3 + 4 JTAG inputs
        self.assertEqual(s["boundary_scan"]["include"], ["gpio_in[1]", "gpio_in[2]", "gpio_out[3]", "gpio_out[4]",
                                                         "gpio_out[5]"])
        self.assertIn("sift_c_gpio_in[0]", y["clock_nets"])
        self.assertIn(s["tap"]["pins"]["tck"], y["clock_nets"])  # TCK gets a clock tree


class SplitGate(unittest.TestCase):
    def test_clone_named_as_original(self):
        self.assertEqual(equiv._gate_name("splitgate__144__242"), "_144_")
        self.assertEqual(equiv._gate_name("cg_3"), "cg_3")


class Settings(unittest.TestCase):
    def test_tap_idcode(self):
        s = config.settings(types.SimpleNamespace(extensions={"sift": {"tap": {"idcode": "0x1234567f"}}}))
        self.assertEqual(s["tap"]["idcode_int"], 0x1234567F)
        for bad in ("0x2", "zz", "0x123456789"):
            with self.assertRaises(ValueError):
                config.settings(types.SimpleNamespace(extensions={"sift": {"tap": {"idcode": bad}}}))

    def test_defaults_and_refusals(self):
        d = types.SimpleNamespace(extensions={"sift": {"chains": {"max": 2}}})
        s = config.settings(d)
        self.assertEqual(s["chains"]["max"], 2)
        self.assertEqual(s["chains"]["clock_mixing"], "no_mix")
        with self.assertRaises(ValueError):
            config.settings(types.SimpleNamespace(extensions={"sift": {"access": "jtag"}}))
        j = config.settings(types.SimpleNamespace(extensions={"sift": {"access": "jtag", "boundary_scan":
                                                                        {"enable": True}}}))
        self.assertEqual((j["access"], j["tap"]["pins"]["tdo_oeb"], j["boundary_scan"]["include"]),
                         ("jtag", None, None))
        with self.assertRaises(ValueError):
            config.settings(types.SimpleNamespace(extensions={"sift": {"constraints": {"hold": {"x": 2}}}}))



class Faults(unittest.TestCase):
    REDUNDANT = """module sift_cut (sift_pi_0, sift_pi_1, sift_po_0);
  input sift_pi_0; input sift_pi_1; output sift_po_0;
  wire n1;
  AND2 g (.A(sift_pi_0), .B(sift_pi_1), .X(n1));
  OR2 o (.A(sift_pi_0), .B(n1), .X(sift_po_0));
endmodule
"""

    @staticmethod
    def exhaustive(inputs):
        return ["".join(str((k >> j) & 1) for j in range(len(inputs))) for k in range(2 ** len(inputs))]

    def test_view_expressions(self):  # the operators cut.build writes, ?: included, and escaped names
        mods = faults.parse_view("module m (a, b, y);\n  input a; input b; output y;\n  wire [1:0] \\w[0] ;\n"
                                 "  assign \\w[0] [1] = a ? ~b : (a ^ b) | 1'b0;\n  assign y = \\w[0] [1];\nendmodule\n")
        (lhs, tree), _ = mods["m"].assigns
        self.assertEqual(lhs, "w[0][1]")
        from sipath.liberty import evaluate
        for a in (False, True):
            for b in (False, True):
                self.assertEqual(evaluate(tree, {"a": a, "b": b}), (not b) if a else (a != b))

    def test_scanned_design(self):  # every fault of SCANNED's view, with every pattern
        L = lib()
        g = Graph(parse_verilog(SCANNED, "top"), L)
        held = {"rst_n": 1, "clk": 0, "scan_en": 0}
        text, m = cut.build(g, ["f1", "f2"], held, [])
        c = faults.Circuit(text, L)
        ins = c.inputs
        res = faults.classify(c, ins, self.exhaustive(ins), held, se="scan_en",
                              roles=faults.net_roles(g, ["f1", "f2"], held, ["clk"]))
        cls = {(f["site"], f["pin"], f["stuck"]): f["class"] for f in res["list"]}
        for site in ("g1", "bo", "by"):  # functional logic: detected
            self.assertEqual({v for (s, _, _), v in cls.items() if s == site}, {"detected"}, site)
        self.assertEqual({v for (s, _, _), v in cls.items() if s == "ichain"}, {"chain"})  # the scan path
        # the reset tree: active (r2 = 0) only the chain test finds; inactive is what test mode holds anyway
        self.assertEqual(cls[("ir1", "A", 0)], "chain")
        self.assertEqual(cls[("ir2", "Y", 0)], "chain")
        self.assertEqual(cls[("ir1", "A", 1)], "blocked")
        self.assertEqual(cls[("ir2", "Y", 1)], "blocked")
        self.assertEqual(cls[("t1", "LO", 1)], "unused")
        self.assertEqual(res["faults"], len(cls))
        self.assertEqual(res["test_coverage_pct"], 100.0)
        self.assertLess(res["fault_coverage_pct"], 100.0)

    def test_redundant_and_missed(self):  # a | (a & b): the AND is redundant but for A stuck at 1
        L = lib()
        c = faults.Circuit(self.REDUNDANT, L)
        asked = []

        def prover(todo):
            asked.extend((f[0], f[2], f[4]) for _, f in todo)
            return {k: "redundant" for k, _ in todo}
        res = faults.classify(c, c.inputs, ["00", "10"], {}, prover=prover)
        cls = {(f["site"], f["pin"], f["stuck"]): f["class"] for f in res["list"]}
        self.assertEqual(cls[("o", "A", 0)], "detected")
        self.assertIn(("g", "B", 0), asked)
        self.assertIn(("g", "A", 1), asked)  # testable (a=0, b=1) but not by these patterns: SAT decides

    def test_miter(self):  # the miter's output is 1 exactly for the inputs that show the fault
        L = lib()
        c = faults.Circuit(self.REDUNDANT, L)
        where = c.where()
        pats = self.exhaustive(c.inputs)
        for f in c.sites():
            blif = faults.miter_blif(c, where, f)
            want = any(faults.detect(c, c.simulate({p: int(b) for p, b in zip(c.inputs, pat)}, 1), 1, where, f)
                       for pat in pats)
            got = any(_blif_eval(blif, {f"n{c.nets[p]}": int(b) for p, b in zip(c.inputs, pat)})
                      for pat in pats)
            self.assertEqual(got, want, f)

    def test_compact(self):
        # patterns 0..4; fault masks: pattern 3 alone detects the first, 1 covers what 0 and 2 do
        masks = [0b01000, 0b00011, 0b00110, 0b00010, 0b10001, 0]
        keep = faults.compact(masks, 5)
        self.assertEqual(keep, [0, 1, 3])  # 3 essential; 1 covers three faults; 0 or 4 for the last
        kept = sum(1 << j for j in keep)
        self.assertTrue(all(m & kept for m in masks if m))
        import random
        rnd = random.Random(7)
        for _ in range(50):  # random sets: nothing detected is lost, and no kept pattern is unnecessary
            w = rnd.randint(1, 40)
            masks = [rnd.getrandbits(w) & rnd.getrandbits(w) for _ in range(rnd.randint(0, 60))]
            keep = faults.compact(masks, w)
            kept = sum(1 << j for j in keep)
            self.assertTrue(all(m & kept for m in masks if m))
            for j in keep:
                rest = kept & ~(1 << j)
                self.assertFalse(all(m & rest for m in masks if m), (masks, keep, j))

    def test_compacted_patterns_detect_the_same_faults(self):
        L = lib()
        g = Graph(parse_verilog(SCANNED, "top"), L)
        held = {"rst_n": 1, "clk": 0, "scan_en": 0}
        text, _ = cut.build(g, ["f1", "f2"], held, [])
        c = faults.Circuit(text, L)
        pats = self.exhaustive(c.inputs)
        masks = faults.detected_masks(c, c.inputs, pats)
        keep = faults.compact(masks, len(pats))
        self.assertLess(len(keep), len(pats))
        after = faults.detected_masks(c, c.inputs, [pats[j] for j in keep])
        self.assertEqual([bool(m) for m in masks], [bool(m) for m in after])


class Transition(unittest.TestCase):
    """Launch-on-capture transition faults on SCANNED's view: f1 takes a & q2, f2 takes q1 (f1's state)."""
    HELD = {"rst_n": 1, "clk": 0, "scan_en": 0}

    def view(self):
        L = lib()
        g = Graph(parse_verilog(SCANNED, "top"), L)
        text, _ = cut.build(g, ["f1", "f2"], self.HELD, [])
        return g, faults.Circuit(text, L)

    @staticmethod
    def brute(items):  # a SAT solver for small miters: every input assignment
        out = {}
        for k, text in items:
            ins = next(ln.split()[1:] for ln in text.splitlines() if ln.startswith(".inputs"))
            for bits in range(2 ** len(ins)):
                env = {n: bits >> j & 1 for j, n in enumerate(ins)}
                if _blif_eval(text, env):
                    out[k] = ("sat", env)
                    break
            else:
                out[k] = ("unsat",)
        return out

    def test_miter_matches_simulation(self):  # some loaded state detects the fault iff the miter can be 1
        _, c = self.view()
        fr = faults_tdf.Frames(c)
        where = c.where()
        pats = Faults.exhaustive(c.inputs)
        g1, g2 = fr.simulate(faults._bits(c.inputs, pats), len(pats))
        for f in c.sites():
            want = bool(faults_tdf.detect(fr, g1, g2, len(pats), where, f))
            text, _ = faults_tdf.miter_blif(fr, where, f)
            got = bool(self.brute([(0, text)])[0][0] == "sat")
            self.assertEqual(got, want, f)

    def test_classes_and_patterns(self):
        g, c = self.view()
        res = faults_tdf.generate(c, c.inputs, c.outputs, self.HELD, "scan_en", solve=self.brute,
                                  roles=faults.net_roles(g, ["f1", "f2"], self.HELD, ["clk"]), random_batches=0)
        cls = {(f["site"], f["pin"], f["kind"]): f["class"] for f in res["list"]}
        both = ("slow-to-rise", "slow-to-fall")
        for pin in ("X", "B"):  # g1's output and its state input switch between the pulses
            self.assertEqual({cls[("g1", pin, k)] for k in both}, {"detected"})
        # a primary input does not change between the two pulses: no transition to launch
        self.assertEqual({cls[("g1", "A", k)] for k in both}, {"untestable"})
        self.assertEqual({cls[("ichain", "A", k)] for k in both}, {"scan_path"})  # only the shift path sees it
        self.assertEqual({cls[("by", "X", k)] for k in both}, {"blocked"})  # only a primary output
        self.assertEqual(cls[("t1", "LO", "slow-to-rise")], "unused")
        self.assertEqual(res["test_coverage_pct"], 100.0)
        self.assertEqual(res["stats"]["bad_sat_patterns"], 0)
        # every fault some loaded state detects is detected, and the responses are frame 2's flip-flops
        fr = faults_tdf.Frames(c)
        pats = Faults.exhaustive(c.inputs)
        every = faults_tdf.masks_of(fr, c.inputs, pats, c.sites(), c.where())
        got = faults_tdf.masks_of(fr, c.inputs, res["patterns"], c.sites(), c.where())
        self.assertEqual([bool(m) for m in every.values()], [bool(m) for m in got.values()])
        for pat, resp in zip(res["patterns"], res["responses"]):
            v = dict(zip(c.inputs, pat))
            q1, q2 = int(v["sift_ppi_0"]), int(v["sift_ppi_1"])
            a = int(v["sift_pi_0"])
            f1, f2 = a & q2, q1  # after the launch pulse
            want = {"sift_ppo_0": a & f2, "sift_ppo_1": f1}  # after the capture pulse
            self.assertEqual({o: r for o, r in zip(c.outputs, resp) if r != "X"},
                             {o: str(x) for o, x in want.items()})
            self.assertEqual([r for o, r in zip(c.outputs, resp) if o.startswith("sift_po_")], ["X", "X"])

    def test_two_phase_refused(self):
        text = SCANNED.replace("SDFR f2 (.CLK(clk),", "INV ic (.A(clk), .Y(clkn));\n  SDFR f2 (.CLK(clkn),")
        L = lib()
        out, _ = cut.build(Graph(parse_verilog(text, "top"), L), ["f1", "f2"], self.HELD, [], edges=True,
                           clocks=["clk"])
        with self.assertRaisesRegex(faults_tdf.Unsupported, "both clock edges"):
            faults_tdf.Frames(faults.Circuit(out, L))

    def test_writers(self):
        g, m = ShiftOrder().model()
        m.pulses, m.fast_period, m.kind = 2, 10.0, "transition"
        st = patterns.stil(m, date="2026-12-12")
        self.assertIn('WaveformTable "_wft_fast"', st)
        self.assertIn("\"_clk\" { 0P { '0ns' D; '2.5ns' D/U; '7.5ns' D; } }", st)
        cap = st.split('"capture" {')[1].split("}\n}")[0]
        self.assertEqual(cap.count('"_clk" = P;'), 2)
        self.assertIn('"_clk" = 0;', cap)
        self.assertEqual(st.count("{"), st.count("}"))
        tb = patterns.testbench(m, g)
        self.assertIn("sift_fast_pulse; sift_fast_pulse;", tb)
        self.assertIn("task sift_fast_pulse; begin #(2.5); sift_clk_r = 1; #(5); sift_clk_r = 0; #(2.5);", tb)
        vol = report.volume(m)
        self.assertEqual(vol["cycles"], 1 * (2 + 1) + 2 + 2)
        self.assertEqual(vol["time_ms"], round((5 * 50 + 2 * 10) * 1e-6, 3))

    def test_report(self):
        t = {"faults": 20, "classes": {c: 0 for c in faults_tdf.CLASSES}, "test_coverage_pct": 90.0,
             "fault_coverage_pct": 45.0, "patterns": 4, "period_ns": 10.0, "by_reason": [("on the shift path", 2)],
             "missed": ["g/A slow-to-rise (undetected)"], "stats": {"patterns_before_compaction": 6}}
        t["classes"].update(detected=9, scan_path=2, untestable=8, undetected=1)
        db2 = {**Report.DB, "atpg": {**Report.DB["atpg"], "transition": t}}
        rep = {**Report.REPLAY, "transition": {"replayed": 4, "of": 4, "failed": 0, "simulator": "verilator"}}
        v = report.verdict(db2, Report.SIGNOFF, rep, None, "", None, 95)
        items = {n: (s, x) for n, s, x in v["items"]}
        self.assertEqual(items["transition coverage"][0], "failed")
        self.assertIn("launch-on-capture at 10 ns, 10 untestable or excluded, 1 missed", items["transition coverage"][1])
        self.assertEqual(items["transition replay"][0], "passed")
        md = report.markdown("top", v, db2, Report.SIGNOFF, None, {}, rep)
        for x in ("## Transition faults", "| scan_path | 2 |", "`g/A slow-to-rise (undetected)`"):
            self.assertIn(x, md)
        db3 = {**Report.DB, "atpg": {**Report.DB["atpg"], "transition": {"skipped": "2 clocks"}}}
        v = report.verdict(db3, Report.SIGNOFF, Report.REPLAY, None)
        self.assertEqual(dict((n, s) for n, s, _ in v["items"])["transition coverage"], "omitted")


def _blif_eval(text: str, env: dict) -> int:
    """The output ``m`` of a single-output BLIF of .names nodes in topological order."""
    v, node = dict(env), None
    rows: list = []

    def close():
        if node is not None:
            *ins, out = node
            v[out] = int(any(all(ch == "-" or int(ch) == v[i] for ch, i in zip(r, ins)) for r in rows)) if ins \
                else int(bool(rows))
    for line in text.splitlines():
        if line.startswith(".names"):
            close()
            node, rows = line.split()[1:], []
        elif line.startswith("."):
            continue
        elif node is not None and line.strip():
            rows.append(line.split()[0] if len(node) > 1 else "1")
    close()
    return v["m"]


# the clock control for one domain as Yosys would map it on the tiny library (a one-flop controller)
OCC_BLOCK = """
module sift_occ (slow, tm, se, at_speed, fast_0, out_0);
  input slow, tm, se, at_speed, fast_0; output out_0;
  wire seb, q, tmb, en, asb, x, sel, g;
  INV i0 (.A(se), .Y(seb));
  DFR f0 (.CLK(fast_0), .D(tm), .RESET_B(seb), .Q(q));
  INV i1 (.A(tm), .Y(tmb));
  OR2 o0 (.A(q), .B(tmb), .X(en));
  INV i2 (.A(at_speed), .Y(asb));
  OR2 o1 (.A(se), .B(asb), .X(x));
  AND2 a0 (.A(tm), .B(x), .X(sel));
  ICG sift_occ_icg_0 (.CLK(fast_0), .GATE(en), .GCLK(g));
  MUX2 sift_occ_mux_0 (.A0(g), .A1(slow), .S(sel), .X(out_0));
endmodule
"""


class ClockControl(unittest.TestCase):
    """at_speed.mode occ: the block at the clock port, and what the rules, test view, equivalence, SDC and
    pattern writers make of it."""
    PORTS = [("input", "test_mode"), ("input", "sift_shift_clk"), ("input", "sift_at_speed")]

    def inserted(self):
        L = lib()
        mod = parse_verilog(steps.add_ports(SCANNED, "top", self.PORTS), "top")
        rec = occ.insert(mod, parse_verilog(OCC_BLOCK, "sift_occ"), ["clk"], "sift_shift_clk", "test_mode",
                         "scan_en", "sift_at_speed")
        text = edit.write(mod)
        return L, Graph(parse_verilog(text, "top"), L), rec, text

    def test_cells_and_rtl(self):
        L = lib()
        c, pins = occ.find_icg(L)
        self.assertEqual(c.name, "ICG")  # no test-enable pin first
        v = occ.rtl(1, (c, pins), L.find("(a&!s)|(b&s)", ["a", "b", "s"]))
        self.assertIn("ICG sift_occ_icg_0 (.CLK(fast_0), .GATE(en_0), .GCLK(gclk_0));", v)
        self.assertIn("MUX2 sift_occ_mux_0 (.A0(gclk_0), .A1(slow), .S(sel), .X(out_0));", v)
        self.assertIn("wire sel = tm & (se | ~at_speed);", v)
        self.assertIn("cnt_0 != 2'd2", v)
        v2 = occ.rtl(1, (L["SICG"], L["SICG"].cg_pins), L.find("(a&!s)|(b&s)", ["a", "b", "s"]))
        self.assertIn(".SCE(1'b0)", v2)  # a gate with a test pin: tied off
        b = occ.find_clock_buffer(L)
        self.assertTrue(b[0].is_buffer)
        v3 = occ.rtl(1, (c, pins), L.find("(a&!s)|(b&s)", ["a", "b", "s"]), b)
        self.assertIn(f"{b[0].name} sift_occ_ckbuf_0 (.{b[1]['a']}(fast_0), .{b[2]}(fck_0));", v3)
        self.assertIn("ICG sift_occ_icg_0 (.CLK(fck_0)", v3)
        self.assertIn("always @(posedge fck_0 or posedge se)", v3)

    def test_insert(self):
        L, g, rec, text = self.inserted()
        self.assertEqual(rec["domains"], [{"clock": "clk", "out": "sift_occ_clk", "icg": "sift_occ_icg_0",
                                           "mux": "sift_occ_mux_0"}])
        self.assertEqual(rec["cells"], 9)
        self.assertEqual(occ.count_flops(g.mod, L), 1)
        self.assertEqual(g.insts["f1"].conns["CLK"], "sift_occ_clk")  # the flops moved to the block's output
        self.assertEqual(g.insts["sift_occ_icg_0"].conns["CLK"], "clk")
        self.assertIn("sift_occ_0", g.insts)  # Yosys's names under the prefix
        with self.assertRaises(RuntimeError):  # names already taken
            occ.insert(parse_verilog(text, "top"), parse_verilog(OCC_BLOCK, "sift_occ"), ["clk"], "sift_shift_clk",
                       "test_mode", "scan_en", "sift_at_speed")

    def test_rules_and_view(self):
        L, g, _, _ = self.inserted()
        found, holds, summary, todo = drc.check(g, ["clk", "sift_shift_clk"], ["sift_occ_*"], "scan_en", "test_mode",
                                                {"sift_at_speed": 0})
        self.assertEqual(todo, [])  # the block's gate and flop are not the design's
        self.assertEqual([f for f in found if f["severity"] != "info"], [])
        self.assertEqual(summary["flops"], 2)
        vals = drc.propagate(g, {"test_mode": 1, "scan_en": 1, "sift_at_speed": 0, "rst_n": 1})
        self.assertEqual(steps.flop_clock(g, "f1", vals)["source"], "sift_shift_clk")
        text, cm = cut.build(g, ["f1", "f2"], {"rst_n": 1, "clk": 0, "sift_shift_clk": 0, "scan_en": 0,
                                               "test_mode": 1, "sift_at_speed": 0}, [])
        self.assertIn("assign sift_occ_clk = 1'b0;", text)  # the block is out of the view
        self.assertNotIn("ICG", text)
        self.assertEqual(cm.gated, 0)

    def test_equivalence(self):
        L, g, _, _ = self.inserted()
        r = equiv.prepare(Graph(parse_verilog(BEFORE, "top"), L), g,
                          {"scan_en": 0, "scan_in_0": 0, "test_mode": 0, "sift_shift_clk": 0, "sift_at_speed": 0},
                          ["scan_out_0"])
        self.assertEqual(r["problems"], [])
        self.assertEqual(r["clocks"], ["clk"])  # the open gate is a buffer in function
        r = equiv.prepare(Graph(parse_verilog(BEFORE, "top"), L), g,  # test mode not held: the gate may close
                          {"scan_en": 0, "scan_in_0": 0, "sift_shift_clk": 0, "sift_at_speed": 0}, ["scan_out_0"])
        self.assertIn("clock(s) differ", " ".join(r["problems"]))

    REC = {"domains": [{"clock": "clk", "out": "sift_occ_clk", "icg": "sift_occ_icg_0", "mux": "sift_occ_mux_0"}],
           "slow": "sift_shift_clk", "at_speed": "sift_at_speed", "pulses": 2, "sync": 2, "settle": 8, "cells": 9,
           "flops": 1}

    def test_sdc(self):
        db_ = {"ports": {"se": "scan_en", "si": ["scan_in_0"], "so": ["scan_out_0"]}, "occ": self.REC,
               "constraints": {"hold": {"rst_n": 1, "test_mode": 1, "sift_at_speed": 0},
                               "clocks": ["clk", "sift_shift_clk"]}}
        text, _ = testsdc.shift(db_, [], [], TestModeSdc.SDC, 50, 0.2)
        self.assertIn("create_clock -name sift_shift_sift_shift_clk -period 50 [get_ports sift_shift_clk]", text)
        self.assertNotIn("[get_ports clk]", text)
        self.assertIn("set_case_analysis 0 [get_ports sift_at_speed]", text)
        cap = testsdc.capture(db_, TestModeSdc.SDC, 0.2)
        self.assertIn("set_case_analysis 1 [get_ports sift_at_speed]", cap)
        self.assertIn("sift_at_speed = 1 (at speed, through the clock control)", cap)

    def test_writers(self):
        L, g, _, _ = self.inserted()
        chains = [{"si": "scan_in_0", "so": "scan_out_0", "length": 2, "cells": ["f1", "f2"], "inverted": [1]}]
        pat = {"inputs": ["sift_pi_0", "sift_ppi_0", "sift_ppi_1"], "outputs": ["sift_ppo_0", "sift_ppo_1"],
               "map": {"pi": ["a"], "po": [], "ff": ["f1", "f2"], "held": {"rst_n": 1, "test_mode": 1,
                                                                         "sift_at_speed": 0}, "masked": []},
               "patterns": ["101"], "responses": ["01"]}
        db_ = {"ports": {"se": "scan_en"}, "constraints": {"clocks": ["clk", "sift_shift_clk"]}, "occ": self.REC}
        m = patterns.model(g, db_, pat, chains, 50)  # stuck-at: the functional clock stays 0
        roles = {n: (r, v) for n, r, v in m.inputs}
        self.assertEqual(roles["clk"], ("tie", 0))
        self.assertEqual(roles["sift_shift_clk"], ("clock", None))
        self.assertEqual(roles["sift_at_speed"], ("held", 0))
        tdf = patterns.model(g, db_, {**pat, "pulses": 2, "period_ns": 10}, chains, 50)
        roles = {n: (r, v) for n, r, v in tdf.inputs}
        self.assertEqual((roles["clk"], roles["sift_at_speed"], tdf.settle), (("fast", None), ("held", 1), 8))
        tb = patterns.testbench(tdf, g)
        self.assertIn("assign clk = sift_fast_r;", tb)
        self.assertIn("always #(5) sift_fast_r = ~sift_fast_r;", tb)
        self.assertIn("#(30); #(80);  // the clock control's launch and capture", tb)
        self.assertNotIn("sift_fast_pulse; sift_fast_pulse;", tb)
        st = patterns.stil(tdf, date="2026-12-12")
        self.assertIn('Loop 8 { V { "_fast" = P; } }', st)
        self.assertIn('"_fast" = \'"clk"\';', st)
        self.assertEqual(st.count("{"), st.count("}"))
        self.assertEqual(report.volume(tdf)["cycles"], 1 * (2 + 1) + 2 + 8)

    def test_pulse_testbench(self):
        L, g, rec, _ = self.inserted()
        tb = occ.pulse_testbench("top", g.mod.ports, {**rec, "settle": 8}, "test_mode", "scan_en",
                                 {"rst_n": 1, "test_mode": 1}, 10.0)
        for x in ("assign clk = sift_fast;", "assign sift_shift_clk = sift_slow;", "assign rst_n = 1'b1;",
                  "always @(posedge sift_dut.sift_occ_mux_0.X)", "always #(5) sift_fast = ~sift_fast;",
                  "at-speed capture: %0d pulse(s) (want 2)", "functional clock (test mode 0)",
                  "SIFT_OCC_RESULT checks=%0d failed=%0d"):
            self.assertIn(x, tb)
        self.assertEqual(tb.count("sift_checks = sift_checks + 1"), 6)

    def test_report(self):
        db2 = {**Report.DB, "occ": self.REC}
        rep = {**Report.REPLAY, "occ": {"checks": 12, "failed": 0, "fails": [], "fast_period_ns": 10.0,
                                         "domains": ["clk"], "cells": 9}}
        v = report.verdict(db2, Report.SIGNOFF, rep, None)
        items = {n: (s, x) for n, s, x in v["items"]}
        self.assertEqual(items["clock control"][0], "passed")
        self.assertIn("12 of 12 pulse-test checks (clk -> sift_occ_clk", items["clock control"][1])
        self.assertTrue(any(n.startswith("clock control: 9 cells") for n in v["notes"]))
        v = report.verdict(db2, Report.SIGNOFF, Report.REPLAY, None)
        self.assertEqual({n: s for n, s, _ in v["items"]}["clock control"], "omitted")
        md = report.markdown("top", v, db2, Report.SIGNOFF, None, {}, rep)
        self.assertIn("On-chip clock control (9 cells, 1 of them flip-flops): `clk` through `sift_occ_icg_0`", md)
        self.assertNotIn("No test-mode logic was needed.", md)

    def test_settings(self):
        d = types.SimpleNamespace(extensions={"sift": {"at_speed": {"mode": "occ"}}})
        s = config.settings(d)
        self.assertEqual((s["pins"]["shift_clock"], s["pins"]["at_speed"]), ("sift_shift_clk", "sift_at_speed"))
        d = types.SimpleNamespace(extensions={"sift": {"at_speed": {"mode": "occ"}, "access": "jtag",
                                                       "boundary_scan": {"enable": True}}})
        self.assertEqual(config.settings(d)["access"], "jtag")
        d = types.SimpleNamespace(extensions={"sift": {"at_speed": {"mode": "occ"}, "access": "both",
                                                       "boundary_scan": {"enable": True}}})
        with self.assertRaises(ValueError):
            config.settings(d)


class JtagAtSpeed(unittest.TestCase):
    """at_speed.mode occ with access: jtag: the TAP's SCAN_AS, its nets for the clock control, the SVF and testbench
    for transition patterns, the access view."""

    def test_wrapper_bsdl(self):
        from sipath_sift import jtag
        scan = {"clocks": [], "resets": {}, "buffer": ("BUF", "A", "X"), "mux": ("MUX2", "A0", "A1", "S", "X"),
                "at_speed": True}
        w = jtag.wrapper("top", "top_core", BoundaryScan.PORTS, JtagScan.CELLS, BoundaryScan.PINS, 1, scan)
        self.assertIn(".HAS_SCAN(1), .HAS_AT_SPEED(1))", w)
        self.assertIn(".scan_as(sift_scan_as)", w)
        self.assertIn("(* keep *) wire sift_scan_as;", w)
        self.assertIn("(* keep *) wire sift_scan_clk;", w)  # the clock control's slow clock: no SCAN clock mux uses it
        self.assertNotIn("clkmux", w)
        self.assertIn("assign sift_c_clk = clk;", w)
        b = jtag.bsdl("top", BoundaryScan.PORTS, JtagScan.CELLS, BoundaryScan.PINS, 1, scan=True, at_speed=True)
        self.assertIn("SCAN (0100), SCAN_AS (0101)", b)
        self.assertIn('INSTRUCTION_PRIVATE of top : entity is "SCAN, SCAN_AS";', b)

    def test_rtl(self):
        from sipath_sift import jtag
        with open(jtag.RTL) as fh:
            v = fh.read()
        self.assertIn("assign scan_as  = HAS_SCAN && HAS_AT_SPEED && (ir == I_SCAN_AS);", v)
        self.assertIn("assign scan_sel = (HAS_SCAN && (ir == I_SCAN)) || scan_as;", v)

    def test_idle(self):
        from sipath_sift import jtag
        self.assertEqual(jtag.at_speed_idle(100, 10, 8), 0)  # 5 TCK of 100 ns hold 8 x 10 ns and a TCK
        self.assertEqual(jtag.at_speed_idle(10, 10, 8), 4)  # 9 x 10 ns
        self.assertEqual(jtag.at_speed_idle(20, 25, 8), 6)  # 220 / 20 = 11

    def test_svf_testbench(self):
        from sipath_sift import jtag
        st = jtag.scan_streams(JtagScan().model(), JtagScan.CELLS, [], outputs=False)
        self.assertEqual(st["tdo"], ["XXXXXX", "011XXX", "100XXX"])  # q.s output cell not compared
        st2 = jtag.scan_streams(JtagScan().model(), JtagScan.CELLS, [])
        self.assertTrue(all(a == b for a, b in zip(st["tdi"], st2["tdi"])))
        v = jtag.svf("top", st, 100, ir=jtag.SCAN_AS_IR, idle=3, clocks={"clk": 10})
        self.assertIn("SIR 4 TDI (5);", v)
        self.assertIn("! clk must run free at 10 ns", v)
        self.assertEqual(v.count("RUNTEST 3 TCK;"), 2)  # after the loads, not after the last unload
        self.assertIn("transition (launch-on-capture, SCAN_AS)", v)
        tb = jtag.scan_testbench("top", BoundaryScan.PORTS, BoundaryScan.PINS, st, {}, 100, 0, None, ir="0101",
                                 idle=3, clocks={"clk": 10})
        self.assertIn("sift_sir(4'b0101);", tb)
        self.assertIn("repeat (3) sift_clock(0, 0);", tb)
        self.assertIn("always #(5) clk = ~clk;", tb)

    def test_streams_mask_outputs(self):
        from sipath_sift import jtag
        from types import SimpleNamespace
        m = SimpleNamespace(pi=["d[0]", "d[1]"], po=["q"], inputs=[], chains=[{"length": 1}],
                            patterns=[{"load": ["1"], "pi": "01", "unload": ["0"], "po": "1"}])
        cells = [{"cell": 0, "bit": "q", "dir": "output"}]
        self.assertEqual(jtag.scan_streams(m, cells, [])["tdo"][1], "01")
        self.assertEqual(jtag.scan_streams(m, cells, [], outputs=False)["tdo"][1], "0X")

    def test_tap_net_and_access(self):
        from sipath_sift import access, jtag
        m = parse_verilog("module top (sift_shift_clk, a, y);\n input sift_shift_clk; input a; output y;\n"
                          "  MUX2 sift_occ_mux_0 (.A0(a), .A1(sift_shift_clk), .S(a), .X(y));\nendmodule\n", "top")
        f = jtag.tap_net(m, lib(), "sift_scan_clk", "sift_shift_clk", "slow_buf", "slow", ())
        self.assertEqual(f["fix"], "scan_slow_buf")
        self.assertNotIn("sift_shift_clk", [p.name for p in m.ports])
        b = {i.name: i for i in m.instances}[f["added"][0]]
        self.assertEqual(sorted(b.conns.values()), ["sift_scan_clk", "sift_shift_clk"])
        db_ = {"ports": {"se": "se", "si": ["si0"], "so": ["so0"], "tm": "tm", "virtual": True,
                         "shift_clock": "sift_shift_clk", "at_speed": "sift_at_speed"}}
        ins, outs, _, _ = access.port_nets(db_)
        self.assertEqual(ins, ["se", "si0", "tm", "sift_shift_clk", "sift_at_speed"])
        g = Graph(m, lib())
        self.assertEqual(access.sinks(g, "sift_shift_clk"), [["sift_occ_mux_0", "A1"]])
        v = access.cut(m, lib(), ["sift_shift_clk"], [], {}, {"sift_shift_clk": [["sift_occ_mux_0", "A1"]]})
        self.assertIn("sift_shift_clk", [p.name for p in v.ports])

    def test_equiv_holds_and_report(self):
        from sipath_sift import faults_tdf
        db2 = {**Report.DB, "ports": {**Report.DB["ports"], "virtual": True}, "jtag": {"cells": [], "pins": BoundaryScan.PINS},
               "stitch": {**(Report.DB.get("stitch") or {}), "jtag_scan": {"nets": {}}},
               "occ": {"domains": [{"clock": "clk", "out": "sift_occ_clk", "icg": "i", "mux": "m"}], "slow": "sift_shift_clk",
                       "at_speed": "sift_at_speed", "pulses": 2, "sync": 2, "settle": 8, "cells": 9, "flops": 1}}
        db2["atpg"] = {**Report.DB["atpg"], "transition": {"period_ns": 10, "faults": 10, "test_coverage_pct": 100,
                                                          "fault_coverage_pct": 90, "patterns": 3, "classes": dict.fromkeys(
                                                              faults_tdf.CLASSES, 0)}}
        rp = {**Report.REPLAY, "jtag": {"checks": 1, "failed": 0, "fails": [], "cells": 0},
              "jtag_scan": {"replayed": 2, "failed": 0, "of": 2, "length": 6, "time_ms": 0.1, "fails": []},
              "transition": {"replayed": 3, "of": 3, "failed": 0, "simulator": "verilator",
                             "jtag_scan": {"replayed": 3, "failed": 0, "of": 3, "length": 6, "time_ms": 0.2, "fails": [],
                                           "idle": 0, "fast_clocks": {"clk": 10.0}}}}
        v = report.verdict(db2, Report.SIGNOFF, rp, None, "")
        items = {n: (st, dt) for n, st, dt in v["items"]}
        self.assertEqual(items["transition patterns through JTAG"][0], "passed")
        self.assertIn("SCAN_AS instruction, clk at 10 ns running free", items["transition patterns through JTAG"][1])
        self.assertTrue(any("the TAP's gated TCK" in x and "under the TAP's SCAN_AS instruction" in x
                            for x in v["notes"]))


class Scores(unittest.TestCase):
    def test_tool_steps_declare_sift_done(self):
        from sipath import registry
        for step in ("sift_prep", "sift_atpg", "sift_replay"):
            self.assertEqual(getattr(registry.STEPS[step], "default_score", None), "sift_done", step)

    def test_least_test_time_uses_the_estimate_on_stitch_attempts(self):
        from sipath_sift.steps import sift_least_test_time as f
        self.assertIsNone(f({"sift_chain_max_length": 100}))  # a stitch attempt without an estimate
        four, sixteen = {"sift_chain_max_length": 399}, {"sift_chain_max_length": 100}
        for m in (four, sixteen):
            m["sift_patterns_estimate"] = 3000
        self.assertGreater(f(sixteen), f(four))  # more chains, fewer shift cycles
        self.assertEqual(f({"sift_chain_max_length": 9, "sift_patterns": 5, "sift_patterns_estimate": 50}), -50)


class Reference(unittest.TestCase):
    def test_reference_is_current(self):
        from sipath_sift import reference
        doc = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "reference.md")
        with open(doc) as f:
            self.assertEqual(f.read(), reference.text(), "docs/reference.md is stale: run python3 -m sipath_sift docs")


if __name__ == "__main__":
    unittest.main()
