"""Unit tests: no tools, no PDK (python -m unittest discover tests)."""
import os
import tempfile
import types
import unittest

from sipath.netlist import Port, parse_verilog

from sipath_sift import config, cut, drc, edit, equiv, libmodel, patterns, replay, report, simmodels, steps, testsdc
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
        self.assertIn("sift_tap #(.IDCODE(32'h1234567f), .HAS_SCAN(0)) sift_jtag_tap", w)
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
        with self.assertRaises(ValueError):
            config.settings(types.SimpleNamespace(extensions={"sift": {"constraints": {"hold": {"x": 2}}}}))


if __name__ == "__main__":
    unittest.main()
