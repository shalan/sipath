"""Offline contract tests for the GCD8 projection, hierarchical annotation and comparison."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bench import openframe_hier_sta as sta, openframe_rcx as rcx


def raw_frame():
    text = (f'*SPEF "IEEE 1481-1998"\n*DESIGN "{rcx.TOP}"\n*T_UNIT 1 NS\n*C_UNIT 1 PF\n'
            '*R_UNIT 1 OHM\n*NAME_MAP\n')
    text += "".join(f"*{i+1} F{i}\n" for i in range(15))
    for i in range(15):
        a, b = (f"P{i}", f"W{i}") if i < 10 else (f"W{i}", f"P{i}")
        text += (f"*D_NET *{i+1} 0.003\n*CONN\n*P {a} I\n*P {b} O\n*CAP\n1 {a} 0.001\n2 {b} 0.002\n"
                 f"*RES\n1 {a} {b} 3.2\n*END\n")
    return text


def stage(i, missing, partial):
    def rows(names):
        return "".join(f" {name}\n" for name in names)
    return (f"BEGIN_{i}\nFound {len(missing)} unannotated drivers.\n{rows(missing)}"
            f"Found {len(partial)} partially unannotated drivers.\n{rows(partial)}END_{i}\n")


def reports():
    text = ""
    for i in range(1, 15):
        label = "Startpoint" if i < 10 else "Endpoint"
        pin = "IN" if i < 10 else "PAD"
        for kind in ("min", "max"):
            text += (f"PATH_{i}_{kind}\n{label}: gpio[{i}] (port)\nPath Type: {kind}\n"
                     f" padframe/area1_gpio_pad[{i}]/gpiov2_base/{pin} (pad)\n"
                     " padframe/area1_gpio_pad[0]/gpiov2_base/IN (pad)\n"
                     " 0.023 slack (MET)\nEND_PATH\n")
    return text


class FrameExtraction(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.raw = self.root / "raw.spef"
        self.out = self.root / "frame.spef"

    def test_pi_preserves_rc_and_reverses_port_directions(self):
        self.raw.write_text(raw_frame())
        nets = rcx.frame_spef(self.raw, self.out)
        self.assertEqual(set(nets), set(rcx.PORTS))
        self.assertEqual(nets["gpio_in[1]"], {"pf": 0.003, "ohm": 3.2})
        body = self.out.read_text()
        self.assertIn("*I padframe/area1_gpio_pad[0]/gpiov2_base:IN O\n*I user_project:gpio_in[0] I", body)
        self.assertIn("*I user_project:gpio_out[10] O\n*I padframe/area1_gpio_pad[10]/gpiov2_base:OUT I", body)
        self.assertIn("1 user_project:gpio_out[14] 0.001", body)

    def test_malformed_or_partial_extractions_are_rejected(self):
        for a, b in (("*DESIGN", "*WRONG"), ("1 PF", "1 FF"), ("F14", "F13"), ("*P W0 O", "*P W1 O"),
                     ("P2 W2 3.2", "P2 W3 3.2"), ("0.003", "0.004"), ("3.2", "nan"), ("3.2", "-1"),
                     ("*END", ""), ("*D_NET", "*ABSENT")):
            with self.subTest(change=(a, b)), self.assertRaises(ValueError):
                self.raw.write_text(raw_frame().replace(a, b, 1))
                rcx.frame_spef(self.raw, self.out)

    def test_projection_requires_correct_ports_and_vias(self):
        routes = {port: dict(wrapper=[100, 200], pad=[200, 100], bend=150, via=None if i < 10 else 130)
                  for i, port in enumerate(rcx.PORTS)}
        body = rcx.frame_def(routes)
        self.assertIn("PINS 30 ;", body)
        self.assertEqual(body.count(") FRAME23 ("), 5)
        routes["gpio_out[10]"]["via"] = None
        with self.assertRaisesRegex(ValueError, "unsupported route"):
            rcx.frame_def(routes)
        del routes["gpio_in[0]"]
        with self.assertRaisesRegex(ValueError, "all 15"):
            rcx.frame_def(routes)

    def test_attachment_must_be_unique_and_on_the_port(self):
        wire = "NEW met3 ( 5 199 ) ( 100 * 0 )"
        self.assertEqual(rcx.attachment(wire, 100, 200), 199)
        for bad in (wire + " " + wire, "NEW met3 ( 100 420 0 )", "NEW met3 ( * 200 0 )"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rcx.attachment(bad, 100, 200)

    def test_modes_are_bound_to_the_powered_reference(self):
        frame = Path(__file__).resolve().parents[1] / "sipath/harnesses/sources/openframe/chip_io_openframe.v"
        text = frame.read_text()
        pad = f"{sta.BASE} gpiov2_base ("
        lines = []
        for i in range(15):
            for pin, name in sta.MODE.items():
                high = (pin in ("OE_N", "DM[0]") if i < 10 else pin in ("DM[1]", "DM[2]", "INP_DIS"))
                lines.append(f"assign gpio_{name}[{i}] = gpio_loopback_{'one' if high else 'zero'}[{i}];")
        wrapper = "\n".join(lines)
        sta.check_modes(wrapper, text, pad)
        with self.assertRaisesRegex(ValueError, "wrong slow_sel"):
            sta.check_modes(wrapper.replace("gpio_slow_sel[11]", "different"), text, pad)
        with self.assertRaisesRegex(ValueError, "pad wiring"):
            sta.check_modes(wrapper, text.replace("gpio_dm2[7]", "gpio_dm2[8]"), pad)

    def test_reuse_checks_inputs_corner_set_and_raw_hashes(self):
        cache, dest = self.root / "cache", self.root / "out"
        cache.mkdir()
        dest.mkdir()
        identity = {"tools": {"id": "a"}, "files": {"frame.def": "b"}}
        index = {"identity": identity, "corners": {}}
        for rc in rcx.RC:
            file = cache / f"{rc}.spef"
            file.write_text(rc)
            index["corners"][rc] = {"raw_sha256": rcx.sha(file)}
        rcx.write(cache / "extraction.json", index)
        rcx.cached_frame(cache, dest, identity)
        self.assertEqual((dest / "min.spef").read_text(), "min")
        for key in identity:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "changed"):
                rcx.cached_frame(cache, dest, dict(identity, **{key: {}}))
        (cache / "max.spef").write_text("nom")
        with self.assertRaisesRegex(ValueError, "max: stale"):
            rcx.cached_frame(cache, dest, identity)
        del index["corners"]["max"]
        rcx.write(cache / "extraction.json", index)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            rcx.cached_frame(cache, dest, identity)

    def test_joined_projection_reconnects_loads_and_drivers(self):
        header = raw_frame().split("*D_NET")[0].replace(rcx.TOP, rcx.WRAPPER)
        sections = []
        for i, port in enumerate(rcx.PORTS):
            direction, cell, pin = ("I", "I", "A") if i < 10 else ("O", "O", "X")
            sections.append(f"*D_NET *{i+1} 0.001\n*CONN\n*P {port} {direction}\n*I *{101+i}:{pin} {cell}\n"
                            f"*CAP\n1 {port} 0.001\n2 gpio_holdover[10] {port} 0.0001\n*END\n")
        header += "".join(f"*{101+i} wire{i}\n" for i in range(15))
        self.raw.write_text(header + "".join(sections) + "*D_NET *300 0.02\n*END\n")
        drivers = sta.drivers(self.raw)
        self.assertEqual(drivers["gpio_out[10]"], "user_project/wire10/X")
        rcx.split_joined(self.raw, self.root)
        top = (self.root / "top.spef").read_text()
        self.assertEqual(top.count("*D_NET "), 15)
        self.assertIn("*101 user_project/wire0", top)
        self.assertIn("*I padframe/area1_gpio_pad[0]/gpiov2_base:IN O", top)
        self.assertIn("user_project:gpio_holdover[10] padframe/area1_gpio_pad[10]/gpiov2_base:OUT", top)
        self.assertNotIn("*D_NET *300", top)
        self.assertIn("*D_NET *300", (self.root / "child.spef").read_text())
        self.raw.write_text(header + "".join(sections[1:]))
        with self.assertRaisesRegex(ValueError, "missing joined net"):
            rcx.split_joined(self.raw, self.root)

    def test_nominal_comparison_separates_reimport_drift(self):
        def caps(pf):
            return {key: pf for key in rcx.PORTS}
        with patch.object(rcx, "crossing_caps", side_effect=[caps(0.020), caps(0.021), caps(0.025)]):
            results = rcx.compare(None, None, None, {key: {"pf": 0.003} for key in rcx.PORTS})
        row = results["gpio_in[8]"]
        self.assertAlmostEqual(row["increment_pf"], 0.004)
        self.assertAlmostEqual(row["residual_pf"], 0.001)
        self.assertAlmostEqual(row["hier_minus_joined_pct"], -8.0)


class HierarchicalTiming(unittest.TestCase):
    def test_parent_first_and_no_lost_annotation(self):
        active = {"a": "padframe/a", "b": "user_project/b"}
        base = ["padframe/unused", "user_project/c"]
        first = stage(0, base + list(active.values()), [])
        frame = stage(1, base, list(active.values()))
        end = stage(2, base[:1], [])
        result = sta.annotation(first + frame + end, active, False)
        self.assertEqual(result["partial_by_stage"], [0, 2, 0])
        sta.annotation(first + stage(1, base, []) + end, active, True)
        for bad in (first + end, first + stage(1, base, ["padframe/a"]) + end,
                    first + frame + stage(2, base, []), first + frame + stage(2, [], ["user_project/b"]),
                    first + frame + stage(2, ["unexpected"], []), first + frame + stage(2, ["user_project/c"], [])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sta.annotation(bad, active, False)

    def test_all_paths_must_cross_clock_and_data_pads(self):
        log = reports()
        self.assertEqual(len(sta.paths(log, False)), 14)
        self.assertEqual(sta.paths(log, True)["gpio[10]"], {"hold_ns": 0.023})
        for marker in ("Endpoint: gpio[11]", "Startpoint: gpio[3]", "gpiov2_base/IN ",
                       "gpiov2_base/PAD ", "gpio_pad[0]", "PATH_14_max", "Path Type: min"):
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                sta.paths(log.replace(marker, "unexpected", 1), False)

    def test_violations_preserved_and_invalid_slack_rejected(self):
        log = reports()
        bad = log.replace("0.023 slack (MET)", "-0.5 slack (VIOLATED)", 1)
        self.assertEqual(sta.paths(bad, False)["gpio[1]"]["hold_ns"], -0.5)
        for value in ("nan", "1e999", "-0.5"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                sta.paths(log.replace("0.023", value, 1), False)

    def test_incomplete_run_never_claims_chip_timing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            path = base / "integrate" / "0" / "chip_assembly.json"
            chip = base / "chip.gds"
            chip.write_bytes(b"fixture")
            (base / "graph.json").write_text("{}")
            data = {"identity": "example", "files": {"chip_gds": {"path": str(chip)}}}
            with patch.object(sta, "checked", return_value=data), patch.object(sta.shutil, "which", return_value=None), \
                    patch("builtins.print"):
                self.assertEqual(sta.run(path, base / "out", "missing"), 3)
            summary = json.loads((base / "out" / "summary.json").read_text())
            self.assertEqual(summary["errors"], ["need native OpenSTA"])
            self.assertFalse(summary["release_qualified"])
            self.assertEqual(summary["diagnostic_status"], "incomplete")
            self.assertEqual(summary["chip_timing"], "inconclusive")
