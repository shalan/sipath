"""Contract tests only. Synthetic files here never serve as benchmark evidence."""
from pathlib import Path
import tempfile
import unittest

from bench import openframe_timing as timing
from sipath.chip_signoff import Evidence, bind_inputs, sha


def liberty(master):
    lines = [f'cell ("{master}") {{']
    for pin, source in (("IN", "PAD"), ("PAD", "OUT"), ("PAD", "OE_N")):
        lines += [f"pin ({pin}) {{", " timing () {", f'  related_pin : "{source}";']
        for table in ("cell_rise", "cell_fall"):
            lines += [f"  {table} (scalar) {{", '   values ("0.1");', "  }"]
        lines.extend([" }", "}"])
    return "\n".join(lines + ["}"])


class GcdTiming(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

        def record(name):
            p = self.root / name
            p.write_text(name)
            return {"path": str(p)}

        views = {"liberty": record("std.lib"), "spef": record("wrapper.spef")}
        self.data = {"identity": "assembly", "wrapper_corners": {c: views for c in timing.CORNERS},
                     "files": {k: record(k) for k in ("chip_gds", "wrapper_sdc", "powered_wrapper")}}
        self.profile, self.deck = timing.templates(self.data)
        for key in ("database", "export", "powered_netlist", "sdc"):
            record(self.profile[key])
        record("extraction.json")
        for name, spec in self.deck["corners"].items():
            p = self.root / spec["io_liberty"]
            p.write_text(liberty(timing.GPIO))
            spec["io_sha256"] = sha(p)
            (self.root / self.profile["spef"][name]).write_text(
                f'*DESIGN "{timing.TOP}"\n*T_UNIT 1 NS\n*R_UNIT 1 OHM\n*C_UNIT 1 PF\n*D_NET {name} 1\n*END\n')
        self.path = self.root / "profile.json"
        timing.write(self.path, self.profile)
        timing.write(self.root / "timing-deck.json", self.deck)
        record("sta.log")
        self.report = {"check": "timing", "top": timing.TOP, "exit": 0, "engine": "fixture", "passed": True,
                       "raw_report": "sta.log", "report_sha256": sha(self.root / "sta.log"), "complete": True,
                       "bindings": bind_inputs(self.profile, self.profile["gds_sha256"], Evidence(self.root)),
                       "corners": {c: dict(timing.EXPECTED, setup_ns=1, hold_ns=0.1, unconstrained=0,
                                           expected_nets=20, annotated_nets=20, timed_ports=timing.PORTS)
                                   for c in timing.CORNERS}}

    def audit(self):
        timing.write(self.root / "timing.json", self.report)
        return timing.audit(self.data, self.path, Evidence(self.root))

    def test_active_low_pad_controls(self):
        outputs = set(range(10, 15))
        inputs = set(range(10))
        lines = [f"assign {name}[{i}] = gpio_loopback_{'zero' if i in active else 'one'}[{i}];"
                 for name, active in (("gpio_oeb", outputs), ("gpio_inp_dis", inputs)) for i in range(44)]
        timing.check_directions("\n".join(lines))
        for change in (lines[:-1], lines + lines[:1], [line.replace("zero[10]", "one[10]") for line in lines]):
            with self.assertRaises(ValueError):
                timing.check_directions("\n".join(change))

    PAD = f"""// `include "other.v"
module {timing.GPIO} (IN, PAD, OUT, OE_N, VDDIO
    );
input OUT, OE_N;  // from the core
inout PAD, VDDIO;
output IN;
/* sky130_other wrong (.IN(OUT)); */
{timing.BASE} gpiov2_base (
\t`ifdef USE_POWER_PINS
\t\t.VDDIO(VDDIO),
\t`endif // USE_POWER_PINS
\t.IN(IN), .PAD(PAD),
\t.OUT(OUT), .OE_N(OE_N)
);

endmodule
module {timing.GPIO}_wrapped (IN);
endmodule
"""

    def test_the_pdk_pad_module_is_only_the_characterized_pad(self):
        text = timing.pad_wrapper(self.PAD)
        self.assertNotIn("`", text)
        self.assertIn(".VDDIO(VDDIO)", text)
        self.assertNotIn("_wrapped", text)
        for before, after, why in ((".IN(IN)", ".IN(OUT)", "renames"), ("\t.OUT(OUT), ", "\t", "renames or drops"),
                                   ("gpiov2_base (", "gpiov2_base (\n.X(Y),", "renames"),
                                   (f"{timing.BASE} gpiov2_base", "sky130_fd_io__other gpiov2_base", "is more than"),
                                   ("\nendmodule\nmodule", "\nbuf b(IN, PAD);\nendmodule\nmodule", "is more than"),
                                   ("output IN;", "output IN;\nassign IN = PAD;", "unsupported"),
                                   ("`ifdef USE_POWER_PINS", "`ifdef OTHER", "unsupported"),
                                   (f"module {timing.GPIO} ", "module other ", "expected one")):
            with self.subTest(after), self.assertRaisesRegex(ValueError, why):
                self.assertIn(before, self.PAD)
                timing.pad_wrapper(self.PAD.replace(before, after, 1))

    def test_contract_and_one_failing_corner(self):
        self.assertTrue(self.audit()["passed"])
        self.report["corners"]["ss_max"]["setup_ns"] = -0.2
        result = self.audit()
        self.assertFalse(result["passed"])
        self.assertEqual(result["failures"], ["ss_max: setup_ns -0.2"])
        self.assertEqual(len(result["measurement"]["corners"]), 9)

    def test_uncovered_or_substituted_ports(self):
        for key, value in (("unconstrained", 1), ("annotated_nets", 19), ("clocks", 0), ("outputs", 4),
                           ("timed_ports", dict(timing.PORTS, clocks=["gpio[1]"]))):
            with self.subTest(key=key):
                row = self.report["corners"]["ff_min"]
                old, row[key] = row[key], value
                self.assertFalse(self.audit()["passed"])
                row[key] = old

    def test_wrong_set_and_nonfinite_slack(self):
        self.report["corners"]["tt_nom"]["hold_ns"] = "nan"
        with self.assertRaisesRegex(ValueError, "invalid hold_ns"):
            self.audit()
        del self.report["corners"]["tt_nom"]
        with self.assertRaisesRegex(ValueError, "corner set"):
            self.audit()
        del self.profile["spef"]["tt_nom"]
        timing.write(self.path, self.profile)
        with self.assertRaisesRegex(ValueError, "SPEF corner set"):
            self.audit()

    def test_stale_extraction_or_layout(self):
        p = self.root / "ff_max.spef"
        with p.open("a") as f:
            f.write("\n")
        with self.assertRaisesRegex(ValueError, "hashes"):
            self.audit()
        self.profile["gds_sha256"] = "stale"
        timing.write(self.path, self.profile)
        with self.assertRaisesRegex(ValueError, "gds_sha256"):
            self.audit()

    def test_renamed_wrapper_or_wrong_top(self):
        p = self.root / "ff_max.spef"
        original = p.read_text()
        p.write_bytes((self.root / "wrapper.spef").read_bytes())
        with self.assertRaisesRegex(ValueError, "ff_max: wrapper SPEF"):
            self.audit()
        p.write_text(original.replace(timing.TOP, timing.WRAPPER))
        with self.assertRaisesRegex(ValueError, "wrong SPEF design"):
            self.audit()
        (self.root / "chip.sdc").write_bytes((self.root / "wrapper_sdc").read_bytes())
        with self.assertRaisesRegex(ValueError, "wrapper SDC"):
            self.audit()

    def test_gpio_master_and_arcs(self):
        p = self.root / "tt_min.gpio.lib"
        p.write_text(f"/* cell ({timing.GPIO}) {{ }} */\n" + liberty(timing.GPIO + "_wrapped"))
        with self.assertRaisesRegex(ValueError, "I/O Liberty differs"):
            self.audit()
        with self.assertRaisesRegex(ValueError, "single sky130"):
            timing.gpio_model(p)
        p.write_text(liberty(timing.BASE))  # the characterized pad inside the PDK's module for GPIO
        timing.gpio_model(p)
        p.write_text(liberty(timing.GPIO).replace("OE_N", "WRONG"))
        with self.assertRaisesRegex(ValueError, "missing OE_N"):
            timing.gpio_model(p)
