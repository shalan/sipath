"""Offline contract tests for the GCD8 projection, hierarchical annotation and comparison."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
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


def wrapper_def(routes, origin=(50, 60)):
    """The parts of the wrapper DEF that the joined projection reads and changes."""
    ox, oy = origin
    pins = nets = ""
    for port in rcx.PORTS:
        x, y = routes[port]["wrapper"]
        x, y = x - ox, y - oy
        pins += (f"    - {port} + NET {port} + DIRECTION INPUT + USE SIGNAL\n      + PORT\n"
                 f"        + LAYER met3 ( -150 -175 ) ( 150 175 )\n        + PLACED ( {x} {y} ) N ;\n")
        nets += f"    - {port} ( PIN {port} ) ( u A ) + USE SIGNAL\n      + ROUTED met3 ( 5 {y-1} ) ( {x} * 0 ) ;\n"
    return (f"DESIGN {rcx.WRAPPER} ;\nUNITS DISTANCE MICRONS 1000 ;\nDIEAREA ( 0 0 ) ( 3166630 4766630 ) ;\n"
            f"VIAS 3 ;\nEND VIAS\nNONDEFAULTRULES 1 ;\nEND NONDEFAULTRULES\nPINS 15 ;\n{pins}END PINS\n"
            f"NETS 15 ;\n{nets}END NETS\nEND DESIGN\n")


def routes():
    return {port: dict(wrapper=[1000, 2000 * (i + 2)], pad=[3000, 2000 * (i + 2) - 900], bend=2000,
                       via=None if i < 10 else 2000 * (i + 2) - 500) for i, port in enumerate(rcx.PORTS)}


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
        self.assertIn("*RES\n1 padframe/area1_gpio_pad[0]/gpiov2_base:IN user_project:gpio_in[0] 3.2\n*END", body)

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
        for pin, layer in (("P0", 3), ("W0", 3), ("P10", 2), ("W10", 3)):
            self.assertRegex(body, rf" - {pin} \+ [^;]*LAYER met{layer} ")
        routes["gpio_out[10]"]["via"] = None
        with self.assertRaisesRegex(ValueError, "unsupported route"):
            rcx.frame_def(routes)
        del routes["gpio_in[0]"]
        with self.assertRaisesRegex(ValueError, "all 15"):
            rcx.frame_def(routes)

    def test_joined_projection_extends_the_routed_wires(self):
        source, paths = wrapper_def(routes()), routes()
        body = rcx.joined_def(source, paths, (50, 60))
        self.assertIn("VIAS 4 ;", body)
        self.assertIn("NONDEFAULTRULES 3 ;", body)
        self.assertEqual(body.count("\n      NEW met3 TAPERRULE "), 15)
        self.assertEqual(body.count(") FRAME23 ("), 5)
        # From the end of the routed stub, 1 nm off the port, over the bend to the pad.
        self.assertIn("NEW met3 TAPERRULE GPIOI ( 950 3939 0 ) ( * 3940 ) ( 1950 * ) ( * 3040 ) ( 2950 * 0 ) ;", body)
        self.assertRegex(body, r"- gpio_in\[0\] \+ NET [^;]*met3 \( -100 -100 \) \( 100 100 \)"
                               r" \+ PLACED \( 2950 3040 \) N ;")
        moved = routes()
        moved["gpio_in[3]"]["wrapper"][1] += 5
        for text, geometry, why in ((source.replace("3166630", "3166635"), paths, "wrong OpenFrame die"),
                                    (source, moved, r"disagree at gpio_in\[3\]"),
                                    (source.replace("( PIN gpio_out[12] )", "( PIN other )"), paths, "missing wire")):
            with self.subTest(why=why), self.assertRaisesRegex(ValueError, why):
                rcx.joined_def(text, geometry, (50, 60))

    def test_only_the_recorded_wrapper_extraction_is_used(self):
        def file(name, text="x"):
            path = self.root / name
            path.write_text(text)
            return str(path), rcx.sha(path)[:16]
        layout, spef, report = file("wrapper.def"), file("wrapper.spef"), file("signoff.json")
        named = ["sky130_fd_sc_hd__nom.tlef", "sky130_fd_sc_hd.lef", "sky130_ef_sc_hd.lef",
                 *(f"rules.openrcx.sky130A.{c}.calibre" for c in rcx.RC)]
        graph = {"attempts": [{"id": "extract.0", "step": "extract", "artifacts": dict([layout, spef]),
                               "outputs": {"def_": layout[0], "spef_corners": {"tt_nom": spef[0]}}},
                              {"id": "signoff.0", "parent": "extract.0", "outputs": {"signoff": report[0]}}],
                 "inputs": {"files": dict(file(name) for name in named)}}
        data = {"signoff_id": "signoff.0", "files": {"signoff": {"path": report[0]}},
                "wrapper_corners": {"tt_nom": {"spef": {"path": spef[0], "digest": spef[1]}}}}
        wrapper, lefs, decks = rcx.source_files(data, graph)
        self.assertEqual((str(wrapper), len(lefs), set(decks)), (layout[0], 3, set(rcx.RC)))
        for name, why in (("wrapper.def", "changed wrapper DEF"), ("sky130_fd_sc_hd.lef", "missing or changed"),
                          ("rules.openrcx.sky130A.max.calibre", "missing or changed")):
            with self.subTest(changed=name), self.assertRaisesRegex(ValueError, why):
                file(name, "y")
                try:
                    rcx.source_files(data, graph)
                finally:
                    file(name)
        data["wrapper_corners"]["tt_nom"]["spef"]["digest"] = "0"
        with self.assertRaisesRegex(ValueError, "wrong wrapper SPEF"):
            rcx.source_files(data, graph)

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
        for level in ("gpio_loopback_zero[3]", "gpio_loopback_one[4]"):  # the wrong level, the wrong pad's
            changed = wrapper.replace("gpio_dm0[3] = gpio_loopback_one[3]", f"gpio_dm0[3] = {level}")
            with self.subTest(dm0=level), self.assertRaisesRegex(ValueError, "wrong dm0"):
                sta.check_modes(changed, text, pad)
        for old, new in (("gpio_dm2[7]", "gpio_dm2[8]"), (".PAD(gpio[7])", ".PAD(gpio[8])")):
            self.assertIn(old, text)
            with self.subTest(wiring=new), self.assertRaisesRegex(ValueError, "pad wiring"):
                sta.check_modes(wrapper, text.replace(old, new), pad)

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
        with self.assertRaisesRegex(ValueError, "incomplete crossing drivers"):
            self.raw.write_text(header + "".join(sections[:-1]))
            sta.drivers(self.raw)
        with self.assertRaisesRegex(ValueError, "unknown joined net"):
            self.raw.write_text(header + "".join(sections).replace("2 gpio_holdover[10] ", "2 *999:4 ", 1))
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
        for bad in (stage(0, base, []) + frame + end, first + stage(1, base[:1], list(active.values())) + end,
                    first + frame + stage(2, [*base[:1], "padframe/a"], []),
                    first + end, first + stage(1, base, ["padframe/a"]) + end,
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

    def test_each_corner_reads_its_own_frame_then_the_wrapper(self):
        self.assertIn("set_propagated_clock [all_clocks]", sta.constraints())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "rcx").mkdir()
            names = [*(f"frame_{rc}.spef" for rc in rcx.RC), "baseline.spef", "joined.spef"]
            for name in names:
                (root / "rcx" / name).write_text(name)
            for name in ("pad.v", "diagnostic.sdc", "wrapper.spef", "std.lib", "source.v"):
                (root / name).write_text(name)
            lib = root / "io" / "lib"
            lib.mkdir(parents=True)
            for corner in sta.IO.values():
                (lib / f"{sta.BASE}_{corner}.lib").write_text(corner)
            source = {"path": str(root / "source.v")}
            data = {"files": {"model:sky130_fd_io/sky130_ef_io": {"path": str(root / "io" / "verilog" / "io.v")},
                              "powered_wrapper": source, "frame_io": source, "frame_top": source},
                    "wrapper_corners": {c: {"spef": {"path": str(root / "wrapper.spef")},
                                            "liberty": {"path": str(root / "std.lib")}} for c in sta.CORNERS}}
            extraction = {"corners": {rc: {"spef_sha256": rcx.sha(root / "rcx" / f"frame_{rc}.spef")}
                                      for rc in rcx.RC},
                          "comparison_sha256": {n: rcx.sha(root / "rcx" / n) for n in names[3:]}}
            active = {port: f"driver{i}" for i, port in enumerate(rcx.PORTS)}
            every = sorted(active.values())

            def split(source, work):
                for name in ("top.spef", "child.spef"):
                    (work / name).write_text(name)

            def analyze(corner, control=None, log=None):
                joined = control == "joined"
                text = (" time 1ns\nBEGIN_CHECKS\n" + stage(0, ["spare", "user_project/x", *every], [])
                        + stage(1, ["spare", "user_project/x"], [] if joined else every)
                        + stage(2, ["spare"], []) + (log or reports()) + "SIPATH_DONE\n")

                def run(cmd, out, **kw):
                    Path(out).write_text(text)
                    return SimpleNamespace(rc=0, timed_out=False, output=text)
                with patch.object(sta.process, "run", side_effect=run), patch.object(sta, "gpio_model"), \
                        patch.object(sta, "drivers", return_value=active), patch.object(rcx, "split_joined", split):
                    row = sta.analyze(data, root, "sta", corner, extraction, control)
                script = (root / (f"{control}_nom" if control else corner) / "sta.tcl").read_text()
                return row, [line for line in script.splitlines() if line.startswith("read_spef")]

            for corner, control, frame, wrapper in [
                    ("tt_min", None, "rcx/frame_min.spef", "wrapper.spef"),
                    ("ss_max", None, "rcx/frame_max.spef", "wrapper.spef"),
                    ("tt_nom", "reimport", "rcx/frame_nom.spef", "rcx/baseline.spef"),
                    ("tt_nom", "joined", "joined_nom/top.spef", "joined_nom/child.spef")]:
                with self.subTest(corner=corner, control=control):
                    row, reads = analyze(corner, control)
                    self.assertEqual(reads, [f"read_spef {sta.q(root / frame)}",
                                             f"read_spef -path user_project {sta.q(root / wrapper)}"])
                    self.assertEqual((row["status"], row["violations"]), ("diagnostic", []))
            late = reports().replace("0.023 slack (MET)", "-0.001 slack (VIOLATED)", 1)
            self.assertEqual(analyze("ss_nom", log=late)[0]["violations"], ["gpio[1]/hold_ns"])
            for name in ("joined_nom", "reimport_nom"):
                (root / name).rename(root / f"first_{name}")
            with self.assertRaisesRegex(ValueError, "nominal comparison only"):
                analyze("ss_min", "joined")
            (root / "rcx" / "baseline.spef").write_text("changed")
            with self.assertRaisesRegex(ValueError, "stale baseline.spef"):
                analyze("tt_nom", "reimport")

    def test_run_skips_ff_and_separates_the_two_controls(self):
        slack = {None: 1.0, "reimport": 1.002, "joined": 1.005}

        def go(**options):
            calls = []

            def analyze(data, root, binary, corner, extraction, control=None):
                calls.append((corner, control))
                (root / (f"{control}_nom" if control else corner)).mkdir()
                value = -0.1 if corner in options.get("late", ()) else slack[control]
                return {"io_model": "m", "status": "diagnostic", "slack_ns": {"gpio[1]": {"setup_ns": value}},
                        "violations": ["gpio[1]/setup_ns"] if value < 0 else []}

            def boundary(manifest, out, *, trace):
                out.mkdir()
                (out / "clusters.json").write_text('{"intact": {"routes": {}}}')
                sta.write(out / "boundary.json", {"assembly_identity": "a",
                                                  "raw_sha256": sta.sha(out / "clusters.json")})
                return 0

            def extract(data, graph, routes, root, reuse):
                root.mkdir()
                (root / "extraction.json").write_text("{}")
                return {}
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                (base / "graph.json").write_text("{}")
                (base / "f").write_text("f")
                source = {"path": str(base / "f")}
                data = {"identity": "a", "files": {k: source for k in (
                    "chip_gds", "model:sky130_fd_io/sky130_ef_io", "powered_wrapper", "frame_io")}}
                with patch.object(sta, "checked", return_value=data), patch.object(sta, "analyze", analyze), \
                        patch.object(sta.shutil, "which", return_value=str(base / "f")), \
                        patch.object(sta, "pad_wrapper", return_value=""), patch.object(sta, "check_modes"), \
                        patch.object(sta.openframe_boundary, "run", boundary), patch.object(rcx, "extract", extract), \
                        patch("builtins.print"):
                    code = sta.run(base / "integrate" / "0" / "chip_assembly.json", base / "out", "sta",
                                   ff_hold_proxy=options.get("proxy", False))
                return code, calls, json.loads((base / "out" / "summary.json").read_text())

        code, calls, summary = go()
        self.assertEqual((code, summary["errors"], summary["diagnostic_status"]), (3, [], "complete"))
        self.assertEqual(calls, [(c, None) for c in sta.CORNERS if c[:2] != "ff"]
                         + [("tt_nom", "reimport"), ("tt_nom", "joined")])
        self.assertEqual(summary["corners"]["ff_min"], {"status": "uncharacterized"})
        self.assertEqual(summary["hier_minus_joined_ps"], {"gpio[1]": {"setup_ns": -5.0}})
        self.assertEqual(summary["reimport_minus_joined_ps"], {"gpio[1]": {"setup_ns": -3.0}})
        self.assertEqual(len(go(proxy=True)[1]), 11)
        code, _, summary = go(late=("ss_max",))
        self.assertEqual((code, summary["violations"], summary["diagnostic_status"]),
                         (1, ["ss_max: gpio[1]/setup_ns"], "violations"))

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
