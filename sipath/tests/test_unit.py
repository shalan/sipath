"""Unit tests: no OpenROAD binary, no PDK runs (python3 -m unittest sipath.tests.test_unit;
under a minute)."""
from __future__ import annotations

import contextlib

from .common import *  # noqa: F401,F403  (helpers, fixtures and the modules the tests use)
from .common import _big_def, _check_limits, _check_outputs, _lib, _pins, _read_json, _rmtree, _workdir, _write_json  # noqa: F401


from .test_chip_signoff import ChipSignoff  # noqa: F401


class QualificationIsolation(unittest.TestCase):
    def test_candidate_owns_lint_even_if_host_has_verilator(self):
        from sipath import synth
        r = types.SimpleNamespace(kind="docker", image="candidate", native_tools={})
        with unittest.mock.patch.dict(os.environ, {"SIPATH_QUALIFY_IMAGE": "candidate"}), \
                unittest.mock.patch.object(synth, "_runner", return_value=r), \
                unittest.mock.patch.object(shutil, "which", side_effect=AssertionError("looked on the host")):
            self.assertEqual(synth.verilator_binary(None), ["verilator"])
            r.native_tools["yosys"] = "/host/yosys"
            with self.assertRaisesRegex(RuntimeError, "native tool"):
                synth.verilator_binary(None)

    def test_live_workdirs_use_the_writable_test_root(self):
        from pathlib import Path
        from sipath.tests import common
        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.object(common, "KEEP", None), \
                unittest.mock.patch.dict(os.environ, {"SIPATH_TEST_TMPDIR": td}):
            first, second = [Path(common._workdir("simulate")) for _ in range(2)]
            self.assertNotEqual(first, second)
            self.assertEqual(first.parent, Path(td).resolve())
            self.assertTrue(second.is_dir())
        repo_runs = Path(common.__file__).resolve().parents[2] / "runs"
        with unittest.mock.patch.object(common, "KEEP", None), unittest.mock.patch.dict(os.environ):
            os.environ.pop("SIPATH_TEST_TMPDIR", None)
            here = Path(common._workdir("simulate"))
            self.addCleanup(shutil.rmtree, here, True)
            if os.access(repo_runs, os.W_OK):  # a checkout: under runs/, which Docker hosts share
                self.assertEqual(here.parent, repo_runs.resolve())
            # a read-only installed package cannot hold it: the system temp directory
            with unittest.mock.patch.object(common.os, "access", return_value=False):
                elsewhere = Path(common._workdir("simulate"))
            self.addCleanup(shutil.rmtree, elsewhere, True)
            self.assertEqual(elsewhere.parent, Path(tempfile.gettempdir()).resolve())

    def test_qualification_drops_native_and_config_overrides(self):
        from sipath.tools.qualify import _test_env
        with unittest.mock.patch.dict(os.environ, {"SIPATH_NATIVE_TOOLS": "verilator,yosys",
                "SIPATH_CONFIG": "/host/config", "SIPATH_OPENROAD": "/host/openroad",
                "SIPATH_REQUIRE_PDK": "0", "PDK_ROOT": "/pdk"}):
            env = _test_env("candidate", "linux/arm64", 2, None)
        self.assertFalse({"SIPATH_NATIVE_TOOLS", "SIPATH_CONFIG", "SIPATH_OPENROAD"} & env.keys())
        self.assertEqual(env["SIPATH_REQUIRE_PDK"], "1")
        self.assertEqual(env["PDK_ROOT"], "/pdk")
        for key in ("SIPATH_QUALIFY_IMAGE", "SIPATH_OPENROAD_IMAGE", "SIPATH_MAGIC_IMAGE", "SIPATH_PRECHECK_IMAGE"):
            self.assertEqual(env[key], "candidate")


class VoltageIsland(unittest.TestCase):
    def setUp(self):
        from sipath.islands import sky130
        self.edges = sky130.EDGES
        self.cells = sky130.inputs()
        self.views = {pair: dict(master=master, function="buffer", rails=dict(sky130.pins("VDD33"), LVPWR="VDD18"))
                      for pair, master in (((1800, 3300), sky130.UP), ((3300, 1800), sky130.DOWN))}

    def test_both_directions_and_existing_insertions(self):
        from sipath.islands import insert
        cells, changes = insert(self.cells, self.edges, self.views)
        self.assertEqual(changes["inserted"], ["up", "down"])
        self.assertEqual(self.cells["high"]["in"], "lo")
        self.assertEqual(cells["high"]["in"], "translated_up")
        self.assertEqual(cells["sink"]["in"], "translated_down")
        again, changes = insert(cells, self.edges, self.views)
        self.assertEqual(again, cells)
        self.assertEqual(changes["inserted"], [])
        self.assertEqual(changes["reused"], ["up", "down"])
        cells["down"]["rails"]["LVPWR"] = "VDD33"
        with self.assertRaisesRegex(ValueError, "wrong master, direction, signal or supply"):
            insert(cells, self.edges, self.views)

    def test_uncovered_wrong_direction_duplicate_missing_cell_and_bad_supply(self):
        from sipath.islands import insert
        with self.assertRaisesRegex(ValueError, "unresolved"):
            insert(self.cells, self.edges[:1], self.views)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            insert(self.cells, self.edges * 2, self.views)
        with self.assertRaisesRegex(ValueError, "no qualified"):
            insert(self.cells, self.edges, {})
        cells, _ = insert(self.cells, self.edges, self.views)
        cells["down"]["master"] = cells["up"]["master"]
        with self.assertRaisesRegex(ValueError, "wrong master"):
            insert(cells, self.edges, self.views)
        self.views[1800, 3300]["rails"] = {}
        with self.assertRaisesRegex(ValueError, "no qualified"):
            insert(self.cells, self.edges, self.views)

    def test_the_container_sees_the_decks_behind_a_linked_pdk(self):
        from pathlib import Path
        from sipath.islands import __main__ as island
        runner = unittest.mock.Mock()
        pdk = types.SimpleNamespace(trees=lambda: ["/store/versions/v1/sky130A"], files=lambda: ["/decks/drc/main.drc"])
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.multiple(
                    island, find_openroad=lambda cfg: runner, load=lambda *a: pdk,
                    pdk_status=lambda p: {"version": "v1", "locked": "v1", "tree": "/link/sky130A"},
                    check_lefs=unittest.mock.Mock(side_effect=ValueError("stop here"))):
            with self.assertRaisesRegex(ValueError, "stop here"):
                island.run(Path(tmp) / "out")
        mounted = runner.mount.call_args[0]
        self.assertIn("/store/versions/v1/sky130A", mounted)
        self.assertIn("/decks/drc/main.drc", mounted)

    def test_island_geometry_uses_the_selected_runtime(self):
        from pathlib import Path
        from sipath.islands import __main__ as island
        from sipath.islands import geometry
        result = {"klayout_db": "test", "controls": {"open": "caught"}, "connectivity": {"pass": True}}
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(island, "run_tool") as tool, \
                unittest.mock.patch.object(geometry, "generate", return_value=result) as native:
            root, ref = Path(tmp), Path(tmp) / "libs.ref"
            ctx = types.SimpleNamespace(runner=types.SimpleNamespace(kind="docker"),
                                        path=lambda name: str(root / name))
            tool.side_effect = RuntimeError("missing bindings in image")
            with self.assertRaisesRegex(RuntimeError, "missing bindings"):
                island.geometry(ctx, root, ref)
            tool.side_effect = None
            (root / "geometry.json").write_text(json.dumps(result))
            self.assertEqual(island.geometry(ctx, root, ref), dict(result, geometry_runtime="docker"))
            native.assert_not_called()
            package = Path(island.__file__).resolve().parent
            args, kw = tool.call_args
            self.assertEqual(args[1], ["python3", "-B", "-m", "islands.geometry", str(ref)])
            self.assertIn(str(package), kw["mounts"])
            self.assertEqual(kw["env"]["PYTHONPATH"], str(package.parent))
            ctx.runner.kind = "native"
            self.assertEqual(island.geometry(ctx, root, ref), dict(result, geometry_runtime="native"))
            native.assert_called_once_with(ref, root)
            self.assertEqual(tool.call_count, 2)

    def test_published_island_preserves_all_fault_diagnostics(self):
        import json
        from pathlib import Path
        from unittest.mock import Mock, patch
        from sipath.islands import __main__ as island, geometry

        controls = {"placement": "illegal placement", "short": "short between VDD33 and VDD18",
                    "open": "open or miswired VDD18", "supply": "open or miswired VSS",
                    "unavailable": "no qualified non-inverting interface"}
        result = {"klayout_db": "test", "controls": controls, "connectivity": {"instances": 7}}
        pdk = types.SimpleNamespace(trees=lambda: [], files=lambda: [])
        for kind in ("docker", "native"):
            runner = Mock(kind=kind)
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp, \
                    patch.multiple(island, find_openroad=lambda cfg: runner, load=lambda *a: pdk,
                                   pdk_status=lambda p: {"version": "v1", "locked": "v1", "tree": tmp},
                                   check_lefs=Mock(), implement=Mock(return_value=(self.cells, {})),
                                   placement=Mock(), simulate=Mock(), analyze=Mock(return_value={}),
                                   run_tool=Mock()), \
                    patch.object(geometry, "generate", return_value=dict(result, controls=controls.copy())), \
                    patch.object(island.signoff, "drc", return_value={"count": 0}):
                root = Path(tmp) / "out"
                if kind == "docker":
                    island.run_tool.side_effect = lambda *a, **kw: (root / "geometry.json").write_text(
                        json.dumps(result))
                island.run(root)
                saved = json.loads((root / "island.json").read_text())
                self.assertTrue(saved["pass"])
                self.assertEqual(saved["geometry_runtime"], kind)
                self.assertEqual(saved.get("controls"), controls)

    def test_materialized_rows_and_voltage_contract(self):
        from sipath.islands import sky130, timing
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with unittest.mock.patch.object(sky130, "contracts", return_value=self.views):
                cells, _ = sky130.implement(root, root)
                self.assertEqual((root / "placement.def").read_text().count("ROW R_"), 3)
                self.assertEqual((root / "powered.v").read_text().count(".LVPWR(VDD18)"), 2)
                self.assertEqual(sky130.implement(root, root, cells)[1]["inserted"], [])
                cells["src"]["rails"]["VPB"] = "VDD33"
                with self.assertRaisesRegex(ValueError, "rail binding"):
                    sky130.implement(root, root, cells)
            bad = root / "wrong.lib"
            bad.write_text('voltage_map("LVPWR", 3.3);')
            with self.assertRaisesRegex(ValueError, "unqualified voltage"):
                sky130.contracts(bad)
            text, lengths = timing.parasitics()
            self.assertEqual(text.count("*D_NET"), 6)
            self.assertTrue(all(r["ohm"] > 0 and r["pf"] > 0 for r in lengths.values()))


class RtlIncludeDependencies(unittest.TestCase):
    def test_literal_transitive_headers_ignore_unrelated_outputs(self):
        from pathlib import Path
        from sipath.fingerprint import _rtl_include_files, file_hash
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "inc/sub").mkdir(parents=True)
            source = root / "top.sv"
            source.write_text('`include "config.vh"\nmodule top; endmodule\n')
            (root / "inc/config.vh").write_text('`include "sub/mode.inc"\n')
            header = root / "inc/sub/mode.inc"
            header.write_text('`define MODE 1\n')
            design = types.SimpleNamespace(rtl=[str(source)], rtl_includes=[str(root / "inc")])
            snapshot = lambda: {p: file_hash(p) for p in _rtl_include_files(design)}
            first = snapshot()
            (root / "inc/output.sv").write_text('module unrelated; endmodule\n')
            self.assertEqual(snapshot(), first)
            header.write_text('`define MODE 23\n')
            self.assertNotEqual(snapshot(), first)
            self.assertIn(str(header), first)
            # A new higher-priority local header must invalidate even if absent initially.
            before = snapshot()
            (root / "config.vh").write_text('`define MODE 9\n')
            self.assertNotEqual(snapshot(), before)

    def test_sibling_header_with_comments_and_continuations(self):
        from pathlib import Path
        from sipath.fingerprint import _rtl_include_files, file_hash
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "rtl").mkdir()
            (root / "config").mkdir()
            source = root / "rtl/dut.v"
            header = root / "config/mode.vh"
            nested = root / "config/mask.inc"
            header.write_text('`include "mask.inc" /* comment */\n')
            design = types.SimpleNamespace(rtl=[str(source)], rtl_includes=[str(source.parent)])
            source.write_text('/* `include "unused" */\nstring msg = "`include ignored";\n'
                              '`include /* mode */ \\\n "../config/mode.vh" /* result format */\n')
            opaque = set()
            paths = _rtl_include_files(design, unresolved=opaque)
            self.assertFalse(opaque)
            self.assertEqual(set(paths), {str(header), str(nested), str(source.parent / "mask.inc")})
            nested.write_text("`define MASK 0\n")
            before = {p: file_hash(p) for p in paths}
            nested.write_text("`define MASK 255\n")
            self.assertNotEqual(before, {p: file_hash(p) for p in _rtl_include_files(design)})

    def test_shared_header_uses_each_local_context_on_resume(self):
        from pathlib import Path
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "top.v").write_text('`include "left/shared.vh"\n`include "right/shared.vh"\n')
            (root / "shared.vh").write_text('`include "choice.vh"\n')
            for side in ("left", "right"):
                folder = root / side
                folder.mkdir()
                (folder / "shared.vh").symlink_to("../shared.vh")
                (folder / "choice.vh").write_text("// initial\n")
            d = designfile.design_from_dict(dict(name="top", top="top", mode="macro", pdk="sky130A",
                                                  sdc="top.sdc", rtl=["top.v"]), td)
            d.netlist, d.floorplan_def = "x.v", "x.def"

            def build(resume):
                f = Flow(d, sky130hd("/p"), str(root / "run"), demo.fake_factory(),
                         validate_inputs=False, resume=resume)
                try:
                    for side in ("left", "right"):
                        self.assertIn(str(root / side / "choice.vh"), f.inputs["files"])
                    return f.step("build", demo.fake_step(delay=0)).selected.resumed
                finally:
                    f.close()

            self.assertFalse(build(False))
            for side in ("left", "right"):
                self.assertTrue(build(True))
                (root / side / "choice.vh").write_text("// changed\n")
                self.assertFalse(build(True))

    def test_include_through_directory_symlink_still_closes_cycle(self):
        from pathlib import Path
        from sipath.fingerprint import _rtl_include_files
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "again").symlink_to(".", target_is_directory=True)
            (root / "top.v").write_text('`include "again/top.v"\n')
            d = types.SimpleNamespace(rtl=[str(root / "top.v")])
            self.assertEqual(_rtl_include_files(d), [str(root / "again/top.v")])

    def test_memory_initialization_tracks_data_through_headers_and_resume(self):
        from pathlib import Path
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            v, hdr, rom, aux = [Path(td, name) for name in ("top.v", "mem.vh", "rom.hex", "other.bin")]
            v.write_text('`include "mem.vh"\n// $readmemh(bogus)\nstring s = "$readmemb(unused)";\n')
            hdr.write_text(f'initial $readmemh /* init */ ("{rom}", buf, 0, 7);\n')
            rom.write_text("00\n")
            aux.write_text("01\n")
            d = designfile.design_from_dict(dict(name="top", top="top", mode="macro", pdk="sky130A",
                                                  sdc="top.sdc", rtl=["top.v"], rtl_data=["other.bin"]), td)
            d.netlist, d.floorplan_def = "x.v", "x.def"  # fake checkpoint loader
            self.assertIn(str(aux), d.input_files())

            def start(resume):
                f = Flow(d, sky130hd("/p"), str(Path(td, "run")), demo.fake_factory(),
                         validate_inputs=False, resume=resume)
                self.addCleanup(f.close)
                return f

            f = start(False)
            self.assertNotIn("unverified_rtl", f.inputs)
            self.assertIn(str(rom), f.inputs["files"])
            a = f.step("build", demo.fake_step(delay=0)).selected
            f.close()
            same = start(True)
            self.assertTrue(same.step("build", demo.fake_step(delay=0)).selected.resumed)
            rom.write_text("ff\n")
            with self.assertRaisesRegex(ValueError, "rom.hex changed"):
                same.fork(a.id, str(Path(td, "fork")))
            same.close()
            changed = start(True)
            self.assertFalse(changed.step("build", demo.fake_step(delay=0)).selected.resumed)
            self.assertNotEqual(f.inputs["digest"], changed.inputs["digest"])

    def test_binary_memory_and_unresolved_first_argument(self):
        from pathlib import Path
        from sipath.fingerprint import _rtl_include_files
        with tempfile.TemporaryDirectory() as td:
            top, data = Path(td, "top.v"), Path(td, "data.bin")
            data.write_text("01")
            d = types.SimpleNamespace(rtl=[str(top)])
            for arg, opaque in [(f'"{data}"', False), ('"data.bin"', True), ('"missing"', True),
                                ('FILE', True), ('{"prefix", x}', True), (f'"{data}" + suffix', True)]:
                top.write_text(f'initial $readmemb({arg}, ram);')
                unknown = set()
                files = _rtl_include_files(d, unresolved=unknown)
                self.assertEqual(bool(unknown), opaque, arg)
                if not opaque:
                    self.assertIn(str(data), files)
            data.unlink()
            unknown.clear()
            top.write_text(f'initial $readmemb("{data}", ram);')
            _rtl_include_files(d, unresolved=unknown)
            self.assertIn(str(top), unknown)

    def test_opaque_header_disables_resume_and_fork(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            v = Path(td, "src", "top.v")
            v.parent.mkdir()
            v.write_text("`include `MY_FILE\n")
            d = Design("top", "top", "x.v", "x.sdc", "macro", rtl=[str(v)], floorplan_def="x.def")
            def flow(resume):
                return Flow(d, sky130hd("/p"), str(Path(td, "run")), demo.fake_factory(),
                            validate_inputs=False, resume=resume)
            f = flow(False)
            self.addCleanup(f.close)
            self.assertEqual(f.inputs["unverified_rtl"], [str(v)])
            a = f.step("build", demo.fake_step()).selected
            with self.assertRaisesRegex(ValueError, "unverified"):
                f.fork(a.id, str(Path(td, "other")))
            f.close()
            g = flow(True)
            self.addCleanup(g.close)
            self.assertEqual(g.attempts[0].status, "stale")

    def test_dynamic_include_retains_conservative_fallback(self):
        from pathlib import Path
        from sipath.fingerprint import _rtl_include_files
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "top.sv"
            source.write_text('`include HEADER_NAME\n')
            header = root / "chosen.inc"
            header.write_text('`define VALUE 1\n')
            design = types.SimpleNamespace(rtl=[str(source)], rtl_includes=[str(root)])
            self.assertIn(str(header), _rtl_include_files(design))

    def test_include_cycle_and_frontend_specific_sources(self):
        from pathlib import Path
        from sipath.fingerprint import _rtl_include_files
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "top.sv"
            source.write_text('module top; endmodule\n')
            other = root / "registers.v"
            other.write_text('`include "local.vh"\n')
            header = root / "local.vh"
            header.write_text('`include "registers.v"\n')
            for field in ['rtl_verilog', 'rtl_blackboxes']:
                design = types.SimpleNamespace(rtl=[str(source)], rtl_includes=[], **{field: [str(other)]})
                self.assertEqual(set(_rtl_include_files(design)), {str(header), str(other)})


# ----------------------------------------------------------------------------- units

class RouteSearchPlans(unittest.TestCase):
    def test_both_examples_have_valid_bounded_plans(self):
        from pathlib import Path
        from sipath import designfile
        examples = Path(__file__).resolve().parents[1] / "examples"
        for name, tail in (("openframe_gcd8_route_search", ["signoff", "precheck", "integrate"]),
                           ("gcd8_macro_route_search", ["signoff", "views"])):
            with self.subTest(name=name):
                path = examples / (name + ".yaml")
                d, spec = designfile.load(str(path))
                plan = designfile.plan(str(path))
                self.assertEqual(plan["problems"], [])
                self.assertTrue(all(os.path.isfile(p) for p in d.input_files()))
                place = next(s for s in spec if s["step"] == "place")
                self.assertEqual(place["variants"][0], {})
                self.assertEqual((place["keep"], place["decide_at"], place["decide_score"]),
                                 (2, "extract", "setup_wns"))
                self.assertEqual([s["step"] for s in spec][-len(tail):], tail)
                if d.harness:
                    original, _ = designfile.load(str(examples / "openframe_gcd8.yaml"))
                    self.assertEqual(d.rtl, original.rtl)
                    self.assertEqual(d.sdc, original.sdc)
                    self.assertEqual(d.harness_options, original.harness_options)
                else:
                    original, _ = designfile.load(str(examples / "gcd8.yaml"))
                    self.assertEqual(d.rtl, original.rtl)
                    self.assertEqual(d.sdc, original.sdc)
                    self.assertEqual(d.core_utilization, original.core_utilization)

    def test_examples_respect_the_callers_thread_budget(self):
        from pathlib import Path
        from sipath import designfile
        examples = Path(__file__).resolve().parents[1] / "examples"
        for name in ("openframe_gcd8_route_search", "gcd8_macro_route_search"):
            for threads in (2, 12):
                with self.subTest(name=name, threads=threads), unittest.mock.patch.dict(
                        os.environ, {"SIPATH_THREADS": str(threads)}):
                    plan = designfile.plan(str(examples / (name + ".yaml")))
                    self.assertEqual(plan["budget"]["threads"], threads)


class LiveTestLauncher(unittest.TestCase):
    def test_nightly_catalog_includes_every_discovered_class(self):
        from pathlib import Path
        import yaml
        from sipath.tests.run_live import live_classes
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/live.yml"
        groups = yaml.safe_load(workflow.read_text())["jobs"]["live"]["strategy"]["matrix"]["include"]
        self.assertCountEqual([name for group in groups for name in group["classes"].split()], live_classes())

    def test_manual_live_class_selection_uses_only_exact_catalog_entries(self):
        from sipath.tests.run_live import select_group
        groups = [{"group": "openframe", "classes": "LiveOpenFrame LiveOpenFrameUart"},
                  {"group": "blocks", "classes": "LiveRtl"}]
        available = ["LiveOpenFrame", "LiveOpenFrameUart", "LiveRtl", "NoOwner"]
        request = "  LiveRtl  LiveOpenFrameUart LiveRtl "
        self.assertEqual(select_group(request, "blocks", groups, available), ["LiveRtl"])
        self.assertEqual(select_group(request, "openframe", groups, available), ["LiveOpenFrameUart"])
        self.assertEqual(select_group("LiveRtl", "openframe", groups, available), [])
        for bad in (" ", "openframe", "uart", "search", "LiveRtl uart", "*", "NoOwner", "Missing"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                select_group(bad, "openframe", groups, available)
        groups[0]["classes"] += " LiveRtl"
        with self.assertRaises(ValueError):
            select_group("LiveRtl", "blocks", groups, available)

    def test_subprocess_discovers_tests_on_this_python_and_counts_skips(self):
        from sipath.tests.run_live import run_class
        # An empty PATH keeps this real discovery/skip check independent of installed EDA tools.
        env = {k: v for k, v in os.environ.items() if not k.startswith("SIPATH_")}
        env.update(PATH="", SIPATH_RUNTIME="docker")
        result = run_class("OpenRoad.test_signoff_compares_evaluated_clock_ports_in_isolated_sessions", env)
        self.assertEqual((result["rc"], result["tests"], result["skipped"]), (0, 1, 1), result["output"])


class UnitWorkflow(unittest.TestCase):
    def test_every_offline_test_class_runs(self):
        """A new test file runs on GitHub only if the workflow names it, or a file it names imports its classes."""
        import ast
        from pathlib import Path
        import yaml
        here = Path(__file__).resolve()
        steps = yaml.safe_load((here.parents[2] / ".github/workflows/unit.yml").read_text())["jobs"]["unit"]["steps"]
        names = [w for step in steps for w in step.get("run", "").split() if w.startswith("sipath.tests.")]
        ran, suites = set(), [unittest.defaultTestLoader.loadTestsFromNames(names)]
        while suites:
            test = suites.pop()
            if isinstance(test, unittest.TestSuite):
                suites += test
            else:
                ran.add((type(test).__module__, type(test).__name__))
        left_out = [f"{path.stem}.{c.name}" for path in sorted(here.parent.glob("test_*.py")) if path.stem != "test_live"
                    for c in ast.parse(path.read_text()).body if isinstance(c, ast.ClassDef)
                    and any(isinstance(f, ast.FunctionDef) and f.name.startswith("test") for f in c.body)
                    and (f"sipath.tests.{path.stem}", c.name) not in ran]
        self.assertEqual(left_out, [])


class Netlist(unittest.TestCase):
    def test_instance_parameters_survive_a_structural_roundtrip(self):
        from sipath.netlist import parse_verilog
        binding = '#(.MODE(2), .TAG("a ) // b"), .VALUE((3 + 1)))'
        source = f"module t(a,y); input a; output y; M {binding} u(.A(a),.Y(y)); endmodule"
        module = parse_verilog(source)
        self.assertEqual(module.instances[0].parameters, binding)
        self.assertEqual(parse_verilog(module.to_verilog()).instances, module.instances)

    def test_roundtrip_and_function(self):
        m, meta = designs.dp8_netlist()
        m2 = parse_verilog(m.to_verilog())
        self.assertEqual(len(m2.instances), len(m.instances))
        self.assertEqual({i.name for i in m2.instances}, {i.name for i in m.instances})
        self.assertEqual(m2.assigns, m.assigns)
        # simulate the adder and multiplier
        fn = {"fa_1": lambda A, B, CIN: {"SUM": A ^ B ^ CIN, "COUT": (A & B) | (A & CIN) | (B & CIN)},
              "ha_1": lambda A, B: {"SUM": A ^ B, "COUT": A & B}, "and2_1": lambda A, B: {"X": A & B},
              "conb_1": lambda: {"LO": 0, "HI": 1}}
        comb = [i for i in m.instances if i.cell.split("__")[1] in fn]
        rng = random.Random(1)
        for _ in range(100):
            a, b, x, y = rng.randrange(256), rng.randrange(256), rng.randrange(16), rng.randrange(16)
            v = {f"u_in.a_q_{i}": a >> i & 1 for i in range(8)}
            v.update({f"u_in.b_q_{i}": b >> i & 1 for i in range(8)})
            v.update({f"u_in.x_q_{i}": x >> i & 1 for i in range(4)})
            v.update({f"u_in.y_q_{i}": y >> i & 1 for i in range(4)})
            changed = True
            while changed:
                changed = False
                for i in comb:
                    f = fn[i.cell.split("__")[1]]
                    ins = {p: n for p, n in i.conns.items() if p in f.__code__.co_varnames}
                    if all(n in v for n in ins.values()):
                        for p, val in f(**{p: v[n] for p, n in ins.items()}).items():
                            if p in i.conns and i.conns[p] not in v:
                                v[i.conns[p]] = val
                                changed = True
            d = {i.conns["Q"]: v.get(i.conns["D"]) for i in m.instances if "dfxtp" in i.cell}
            self.assertEqual(sum(d[f"sum[{i}]"] << i for i in range(9)), a + b)
            self.assertEqual(sum(d[f"prod[{i}]"] << i for i in range(8)), x * y)


class EmptyFillCdl(unittest.TestCase):
    def test_keep_physical_or_unrecognized_content(self):
        from sipath.lvs_fill import compact
        cell = "sky130_fd_sc_hd__fill_2"
        definition = f".SUBCKT {cell} VGND VNB VPB VPWR\n* no devices\n.ENDS {cell}\n"
        call = f"XFILLER_1 gnd gnd vdd vdd {cell}\n"
        self.assertEqual(compact(definition + call + ".ENDS\n", [cell]), (definition + ".ENDS\n", 1))
        for data in (definition.replace("* no devices", "C1 VGND VPWR 1p") + call,
                     definition + definition + call, definition.replace("VNB", "SIGNAL") + call,
                     definition + call.replace("gnd gnd", "gnd sub"), definition + call + "+ params",
                     definition + call.replace("XFILLER_", "Xother"), call):
            self.assertEqual(compact(data, [cell])[1], 0)


class BusNetlist(unittest.TestCase):
    def test_bus_pins_written_as_concatenation_and_parsed_back(self):
        from sipath.netlist import Module
        m = Module("t")
        m.inst("u", "MACRO", **{f"D[{i}]": f"n{i}" for i in range(3)}, CLK="clk")
        v = m.to_verilog()
        self.assertIn(".D({n2, n1, n0})", v)
        back = parse_verilog(v)
        self.assertEqual(back.instances[0].conns, {"D[0]": "n0", "D[1]": "n1", "D[2]": "n2", "CLK": "clk"})
        m.inst("w", "MACRO", **{"D[0]": "a", "D[2]": "b"})
        with self.assertRaises(ValueError):
            m.to_verilog()

    def test_part_selects_vectors_and_constants_in_connections(self):
        back = parse_verilog("module t(a, b);\n input [7:0] a;\n input [3:0] b;\n wire [1:0] w;\n"
                             " RAM u (.A(a[5:3]), .B(b), .C({w, 2'b10, a[0]}), .D(a[7]), .E());\nendmodule\n")
        c = back.instances[0].conns
        self.assertEqual([c[f"A[{k}]"] for k in range(3)], ["a[3]", "a[4]", "a[5]"])
        self.assertEqual([c[f"B[{k}]"] for k in range(4)], ["b[0]", "b[1]", "b[2]", "b[3]"])
        self.assertEqual([c[f"C[{k}]"] for k in range(5)], ["a[0]", "1'b0", "1'b1", "w[0]", "w[1]"])
        self.assertEqual(c["D"], "a[7]")
        self.assertNotIn("E", c)

    def test_mcu8_sar_controller(self):
        m, _ = designs.mcu8_netlist()
        sar = [i for i in m.instances if i.name.startswith("u_sar.")]
        comb = {"or2_1": lambda A, B: {"X": A | B}, "and2b_1": lambda A_N, B: {"X": (1 - A_N) & B},
                "mux2_1": lambda A0, A1, S: {"X": A1 if S else A0}, "inv_2": lambda A: {"Y": 1 - A}}
        for vin in (0.1234, 0.75, 0.999):
            st = {i.conns["Q"]: (1 if "dfstp" in i.cell else 0) for i in sar if "df" in i.cell}
            held, res = None, []
            for _ in range(25):
                v = dict(st)
                v["core.pad_rst_n_i"] = 1
                data = sum(v[f"u_sar.d_{j}"] << j for j in range(10))
                if v["u_sar.p_10"]:
                    held = vin
                v["u_adc.cmp"] = int(held is not None and held > data / 1024.0)  # EF_ADCS1008NC model
                changed = True
                while changed:
                    changed = False
                    for i in sar:
                        k = i.cell.split("__")[1]
                        if k in comb:
                            ins = {p: n for p, n in i.conns.items() if p in comb[k].__code__.co_varnames}
                            if all(n in v for n in ins.values()):
                                for p, val in comb[k](**{p: v[n] for p, n in ins.items()}).items():
                                    if i.conns[p] not in v:
                                        v[i.conns[p]] = val
                                        changed = True
                nst = {i.conns["Q"]: v[i.conns["D"]] for i in sar if "df" in i.cell}
                if v["u_sar.p_0"]:
                    res.append(sum(nst[f"u_sar.res_{j}"] << j for j in range(10)))
                st = nst
            self.assertIn(res[0], (int(vin * 1024), int(vin * 1024) - 1))


class Packing(unittest.TestCase):
    def rows(self):
        left = [datapath.Row(f"a{i}", 0, i * 2720, "N" if i % 2 == 0 else "FS", 460, 100, 2720) for i in range(30)]
        right = [datapath.Row(f"b{i}", 60000, i * 2720, "N" if i % 2 == 0 else "FS", 460, 100, 2720)
                 for i in range(30)]
        return left + right

    def test_column_is_abutted_vertically(self):
        sizes = {f"fa{i}": (7360, 2720) for i in range(8)}
        pl = datapath.pack_column(list(sizes), (920, 5440), self.rows(), sizes)
        self.assertEqual([p.y for p in pl], [5440 + 2720 * k for k in range(8)])
        self.assertEqual({p.x for p in pl}, {920})
        self.assertEqual([p.orient for p in pl], ["N", "FS"] * 4)

    def test_array_rows_abut_and_reabut_after_growth(self):
        cells = [["pp0", "add0", "pp1", "add1"], ["pp2", "add2"]]
        sizes = {"pp0": (2300, 2720), "add0": (7360, 2720), "pp1": (2300, 2720), "add1": (7360, 2720),
                 "pp2": (2300, 2720), "add2": (7360, 2720)}
        pl = datapath.pack_array(cells, (0, 0), self.rows(), sizes)
        row0 = [p for p in pl if p.y == 0]
        for a, b in zip(row0, row0[1:]):
            self.assertEqual(a.x + a.w, b.x)
        sizes["add0"] = (8280, 2720)  # fa_1 -> fa_2 during sizing
        pl2 = datapath.pack_array(cells, (0, 0), self.rows(), sizes)
        datapath.check_internal(pl2)
        moved = {p.inst for p, q in zip(pl, pl2) if p.x != q.x}
        self.assertEqual(moved, {"pp1", "add1"})

    def test_tap_slots_keep_every_cell_within_the_tap_distance(self):
        self.assertEqual(datapath._with_slots([4, 4, 4, 4], (1, 9)), ([1, 5, 10, 14], [0, 9], 18))
        self.assertEqual(datapath._with_slots([4, 4], None), ([0, 4], [], 8))
        pitch, tap_w = 13000, 460
        cells = [[f"c{r}_{k}" for k in range(9)] for r in range(3)]
        sizes = {c: (2760, 2720) for row in cells for c in row}  # 9 x 2.76 um = 24.8 um per row
        pl = datapath.pack_array(cells, (0, 0), self.rows(), sizes, (tap_w, pitch))
        datapath.check_internal(pl)
        for y in {p.y for p in pl}:
            slots = sorted(p.x for p in pl if p.y == y and p.tap)
            self.assertEqual(len(slots), 3)  # left end, then whenever 13 um would be exceeded
            for p in (p for p in pl if p.y == y and not p.tap):
                left = max(s for s in slots if s < p.x)
                self.assertLessEqual(p.x + p.w - (left + tap_w), pitch)  # the cell's far edge to its tap
        slices = [[f"s{b}_{k}" for k in range(6)] for b in range(4)]
        sizes = {c: (3680, 2720) for row in slices for c in row}
        pl = datapath.pack_slices(slices, (0, 0), self.rows(), sizes, slot=(tap_w, pitch))
        datapath.check_internal(pl)
        by_row = {}
        for p in pl:
            by_row.setdefault(p.y, []).append((p.x, p.tap))
        self.assertEqual(len({tuple(sorted(v)) for v in by_row.values()}), 1)  # slot columns and stages aligned

    def test_block_respects_cut_rows_and_avoid_boxes(self):
        sizes = {f"c{i}": (7360, 2720) for i in range(8)}
        pl = datapath.pack_block(list(sizes), (70000, 20000), self.rows(), sizes, 0.8)
        datapath.check_internal(pl)
        self.assertTrue(all(p.x >= 60000 for p in pl))
        pl = datapath.pack_block(list(sizes), (20000, 20000), self.rows(), sizes, 0.8,
                                 avoid=[(10000, 0, 40000, 80000)])
        self.assertTrue(all(p.x + p.w <= 10000 or p.x >= 40000 for p in pl))

    def test_slices_align_stage_columns_and_regrow(self):
        # 3 bits x 3 stages; bit 1 has no stage-1 cell; stage columns as wide as their widest cell
        cells = [["ra0", "rb0", "fa0"], ["ra1", None, "fa1"], ["ra2", "rb2", "fa2"]]
        sizes = {c: (4140, 2720) for r in cells for c in r if c}
        sizes["rb2"] = (5060, 2720)  # widest stage-1 cell
        pl = {p.inst: p for p in datapath.pack_slices(cells, (920, 0), self.rows(), sizes, stage_gap=1)}
        self.assertEqual({pl[c].x for c in ("fa0", "fa1", "fa2")}, {920 + 4140 + 460 + 5060 + 460})
        self.assertEqual({pl[c].x for c in ("rb0", "rb2")}, {920 + 4140 + 460})
        self.assertEqual([pl[f"ra{b}"].y for b in range(3)], [0, 2720, 5440])
        self.assertNotIn("rb1", pl)
        sizes["ra1"] = (5060, 2720)  # a stage-0 cell grows: stages 1 and 2 of every bit move right
        pl2 = {p.inst: p for p in datapath.pack_slices(cells, (920, 0), self.rows(), sizes, stage_gap=1)}
        moved = {c for c in pl if pl[c].x != pl2[c].x}
        self.assertEqual(moved, {"rb0", "rb2", "fa0", "fa1", "fa2"})
        sp = datapath.pack_slices(cells, (920, 0), self.rows(), sizes, rows_per_slice=2)
        self.assertEqual(sorted({p.y for p in sp}), [0, 5440, 10880])

    def test_internal_overlap_detected(self):
        a = datapath.Placement("a", 0, 0, "N", 1000, 2720)
        b = datapath.Placement("b", 500, 0, "N", 1000, 2720)
        with self.assertRaises(ValueError):
            datapath.check_internal([a, b])


from .test_core_geometry import CoreGeometry


from .test_busplace import BusPlacement


class MacroRules(unittest.TestCase):
    """sipath.macroplace geometry: orientation of pin sides and placement rules."""

    def test_orient_side(self):
        from sipath.macroplace import orient_side
        w, h = 1000, 2000
        self.assertEqual(orient_side("bottom", "R0", w, h), "bottom")
        self.assertEqual(orient_side("bottom", "MX", w, h), "top")
        self.assertEqual(orient_side("left", "MY", w, h), "right")
        self.assertEqual(orient_side("left", "R180", w, h), "right")
        self.assertEqual(orient_side("bottom", "R180", w, h), "top")
        self.assertEqual(orient_side("left", "R90", w, h), "bottom")
        self.assertEqual(orient_side("bottom", "R90", w, h), "right")

    def test_pin_sides_from_shapes(self):
        from sipath.macroplace import pin_sides
        pins = [(f"d{i}", "SIGNAL", "INPUT", [[100 * i, 0, 100 * i + 50, 50]]) for i in range(1, 9)]
        pins += [("vdd", "POWER", "INOUT", [[0, 0, 50, 2000]]), ("x", "SIGNAL", "OUTPUT", [[950, 1000, 1000, 1050]])]
        self.assertEqual(pin_sides(pins, 1000, 2000), frozenset({"bottom", "right"}))
        self.assertEqual(pin_sides(pins, 1000, 2000, frac=0.5), frozenset({"bottom"}))

    def test_rules(self):
        from sipath.macroplace import MacroBox, Rules, violation
        core = (0, 0, 100000, 100000)
        r = Rules(channel=20000, pin_clearance=15000, analog_guard=5000, hug=2720)
        a = MacroBox("a", (10000, 10000, 30000, 30000), 2000)
        r0 = Rules(channel=8000, hug=2720)
        self.assertIsNone(violation(a, [], core, [], r0))
        self.assertIn("sliver", violation(a, [], core, [], r))  # 10 um < 20 um channel, > halo + hug
        hug = MacroBox("h", (2000, 40000, 20000, 60000), 2000)
        self.assertIsNone(violation(hug, [], core, [], r))  # against the left edge: allowed
        out = MacroBox("o", (1000, 40000, 20000, 60000), 2000)
        self.assertIn("halo leaves", violation(out, [], core, [], r))
        pins_left = MacroBox("p", (2000, 40000, 20000, 60000), 2000, frozenset({"left"}))
        self.assertIn("pins on the left", violation(pins_left, [], core, [], r))
        b = MacroBox("b", (40000, 40000, 60000, 60000), 2000)
        c = MacroBox("c", (75000, 42000, 98000, 58000), 2000)  # faces b at 15 um < channel 20
        self.assertIn("from b", violation(c, [b], core, [], Rules(channel=20000)))
        self.assertIsNone(violation(c, [b], core, [], Rules(channel=10000)))
        cp = MacroBox("c", (75000, 42000, 98000, 58000), 2000, frozenset({"left"}))  # pins toward b
        self.assertIn("from b", violation(cp, [b], core, [], Rules(channel=10000, pin_clearance=16000)))
        ca = MacroBox("c", (66000, 42000, 98000, 58000), 2000, analog=True)  # 6 um: halos 4 + guard 5 = 9
        self.assertIn("from b", violation(ca, [b], core, [], Rules(analog_guard=5000)))
        self.assertIsNone(violation(ca, [b], core, [], Rules()))
        diag = MacroBox("d", (61000, 61000, 70000, 70000), 2000)  # diagonal: only the halos matter
        self.assertIn("halo overlaps", violation(diag, [b], core, [], Rules()))
        self.assertIn("keepout", violation(b, [], core, [(55000, 0, 70000, 100000)], Rules()))


class Congestion(unittest.TestCase):
    REPORT = """violation type: Horizontal congestion
\tsrcs: net:a net:b net:c
\tcomment: capacity:2 usage:3 congestion:1
\tbbox = (96.6000, 13.8000) - (103.5000, 20.7000) on Layer -
violation type: Vertical congestion
\tsrcs: net:a net:d net:e net:f net:g
\tcomment: capacity:2 usage:6 congestion:4
\tbbox = (10.0000, 20.0000) - (16.9000, 26.9000) on Layer -
"""

    def test_parse_and_missing(self):
        from sipath import congestion
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "c.rpt")
        with open(p, "w") as f:
            f.write(self.REPORT)
        c = congestion.parse(p)
        self.assertEqual((c["gcells"], c["overflow"], c["max"]), (2, 5, 4))
        self.assertEqual(c["worst"], [10.0, 20.0, 16.9, 26.9])
        self.assertEqual(c["nets"][0], "a")
        self.assertEqual(c["by_kind"], {"Horizontal congestion": 1, "Vertical congestion": 1})
        self.assertEqual(congestion.parse(os.path.join(d, "none.rpt"))["gcells"], 0)  # no file: no congestion
        with open(p, "w") as f:  # older OpenROAD (LibreLane's 2026-02 build) says overflow:
            f.write(self.REPORT.replace("congestion:", "overflow:"))
        self.assertEqual(congestion.parse(p)["overflow"], 5)
        with open(p, "w") as f:
            f.write("violation type: something new\n")
        with self.assertRaises(ValueError):
            congestion.parse(p)

    def test_scores(self):
        a = {"grt_overflow": 0, "wns": 0.1, "hpwl_um": 900.0}
        b = {"grt_overflow": 12, "wns": 0.5, "hpwl_um": 800.0}
        self.assertGreater(scores.routability_then_wns(a), scores.routability_then_wns(b))
        self.assertIsNone(scores.routability_then_wns({"wns": 1.0, "hpwl_um": 1.0}))
        q1 = {"quick_overflow": 0, "macro_cost_um": 5000.0}
        q2 = {"quick_overflow": 0, "macro_cost_um": 4000.0}
        q3 = {"quick_overflow": 3, "macro_cost_um": 1000.0}
        self.assertEqual(max([q1, q2, q3], key=scores.macro_quick), q2)

    def test_layer_adjustments(self):
        pdk = sky130hd("/p")
        pdk.layer_adjustments = {"met1": 0.3}
        d = Design("x", "x", "n.v", "s.sdc", "macro", floorplan_def="f.def", layer_adjustments={"met2": 0.2}).resolve(pdk)
        t = tcl.routing_layers(d, pdk)
        self.assertIn("set_global_routing_layer_adjustment met1 0.3", t)
        self.assertIn("set_global_routing_layer_adjustment met2 0.2", t)
        t = tcl.routing_layers(d, pdk, margin=0.5)
        for ly in ("met1", "met2", "met3", "met4"):
            self.assertIn(f"set_global_routing_layer_adjustment {ly} 0.5", t)
        self.assertNotIn("met5", t)


class Equivalence(unittest.TestCase):
    BASE = """module t (a, b, y); input a; input b; output y; wire n1;
      sky130_fd_sc_hd__nand2_1 u1 (.A(a), .B(b), .Y(n1));
      sky130_fd_sc_hd__inv_1 u2 (.A(n1), .Y(y));
      sky130_fd_sc_hd__tapvpwrvgnd_1 TAP_1 ();
    endmodule"""
    LIB = _lib(SKY130_CELLS)

    def test_resize_and_buffer_are_equivalent(self):
        before = parse_verilog(self.BASE)
        resized = parse_verilog(self.BASE.replace("nand2_1 u1", "nand2_4 u1"))
        equiv.check(before, resized, self.LIB)
        buffered = parse_verilog(self.BASE.replace(".A(n1), .Y(y)", ".A(n2), .Y(y)").replace(
            "wire n1;", "wire n1; wire n2; sky130_fd_sc_hd__buf_2 b1 (.A(n1), .X(n2));"))
        equiv.check(before, buffered, self.LIB)

    def test_function_change_fails(self):
        with self.assertRaises(equiv.EquivalenceError):
            equiv.check(parse_verilog(self.BASE), parse_verilog(self.BASE.replace("nand2_1 u1", "nor2_1 u1")),
                        self.LIB)
        with self.assertRaises(equiv.EquivalenceError):
            equiv.check(parse_verilog(self.BASE), parse_verilog(self.BASE.replace(".A(a), .B(b)", ".A(b), .B(b)")),
                        self.LIB)

    def test_second_library(self):
        lib = _lib(IHP_CELLS)
        base = """module t (a, b, c, clk, rn, q); input a; input b; input c; input clk; input rn; output q;
          wire n1; wire n2;
          sg13g2_a21o_1 u1 (.A1(a), .A2(b), .B1(c), .X(n1));
          sg13g2_inv_1 u2 (.A(n1), .Y(n2));
          sg13g2_dfrbp_1 r0 (.CLK(clk), .D(n2), .RESET_B(rn), .Q(q), .Q_N());
          sg13g2_fill_1 FILLER_0 ();
          sg13g2_antennanp ANT_0 (.A(n1));
        endmodule"""
        before = parse_verilog(base)
        equiv.check(before, parse_verilog(base.replace("a21o_1 u1", "a21o_2 u1").replace("dfrbp_1", "dfrbp_2")), lib)
        delayed = base.replace(".D(n2)", ".D(n3)").replace("wire n2;", "wire n2; wire n3;\n"
                                                           "sg13g2_dlygate4sd3_1 h0 (.A(n2), .X(n3));")
        equiv.check(before, parse_verilog(delayed), lib)  # hold buffer, recognised from its function
        self.assertTrue(lib["sg13g2_dlygate4sd3_1"].is_buffer and lib["sg13g2_inv_1"].is_inverter)
        self.assertTrue(lib["sg13g2_fill_1"].physical and lib["sg13g2_antennanp"].physical)
        with self.assertRaises(equiv.EquivalenceError):  # a21o -> o21ai: different truth table
            equiv.check(before, parse_verilog(base.replace("sg13g2_a21o_1 u1", "sg13g2_o21ai_1 u1")
                                              .replace(".X(n1)", ".Y(n1)")), lib)
        with self.assertRaises(equiv.EquivalenceError):  # dfrbp -> dfrbpq: different pins
            equiv.check(before, parse_verilog(base.replace("sg13g2_dfrbp_1 r0", "sg13g2_dfrbpq_1 r0")
                                              .replace(", .Q_N()", "")), lib)
        with self.assertRaises(equiv.EquivalenceError):  # a cell nobody described
            equiv.check(before, parse_verilog(base.replace("sg13g2_inv_1", "sg13g2_mystery_1")), lib)

    def test_liberty_function_syntax(self):
        from sipath.liberty import truth_table as tt
        ins = ["A1", "A2", "B1"]
        self.assertEqual(tt("(A1*A2)+B1", ins), tt("A1&A2 | B1", ins))
        self.assertEqual(tt("(A1 A2)+B1", ins), tt("A1 & A2 + B1", ins))  # juxtaposition is AND
        self.assertEqual(tt("!(A&B)", ["A", "B"]), tt("(A B)'", ["A", "B"]))
        self.assertEqual(tt("A^B", ["A", "B"]), (False, True, True, False))
        with self.assertRaises(ValueError):
            tt("A + (B", ["A", "B"])


class Precheck(unittest.TestCase):
    """ChipFoundry's cf-precheck: project export, golden root, command, results."""

    def test_precheck_exit_requires_a_matching_check_failure(self):
        from sipath import precheck as pc, signoff, verdict
        from sipath.steps.finish import precheck
        from unittest.mock import patch
        ns = types.SimpleNamespace
        source = ns(outputs={"gds": "x", "verilog_pwr": "y"})
        for rc, passed in [(1, False), (1, True), (137, True), (137, False), (None, True)]:
            with self.subTest(rc=rc, passed=passed):
                error = signoff.SignoffError("interrupted")
                error.returncode = rc
                result = {"pass": passed, "failed": [] if passed else ["lvs"]}
                ctx = ns(design=ns(harness="openframe", harness_options={}), params={"fail_on_violation": False},
                         parent=source, config=ns(precheck_image="candidate"), pdk=ns(release={"tree": "/pdk"}),
                         path=lambda n: n, dir=".", outputs={}, metrics={})
                with patch("sipath.steps.finish._wrapper_source", return_value=source), \
                        patch.object(pc, "export_project"), patch.object(pc, "golden_root", return_value="golden"), \
                        patch.object(pc, "results", return_value=result), patch.object(signoff, "_runner"), \
                        patch.object(signoff, "run_tool", side_effect=error):
                    if rc == 1 and not passed:
                        precheck(ctx)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "execution failed"):
                            precheck(ctx)
                self.assertFalse(ctx.metrics["precheck_pass"])
                self.assertFalse(ctx.outputs["precheck"]["pass"])
                self.assertIn("precheck_exit", ctx.outputs)
        checks = {}
        verdict._precheck({"id": "pc.0", "outputs": {"precheck_exit": "killed", "precheck": {"pass": True}}},
                          checks, [])
        self.assertEqual(checks["precheck"]["status"], "failed")

    def test_tool_error_preserves_exit_code(self):
        from sipath import signoff
        from unittest.mock import patch
        ns = types.SimpleNamespace
        ctx = ns(runner=ns(tool_command=lambda cwd, args: args), dir=".")
        with patch("sipath.tools.process.run", return_value=ns(rc=137, timed_out=False, output="killed")):
            with self.assertRaises(signoff.SignoffError) as caught:
                signoff.run_tool(ctx, ["cf-precheck"], "tool.log")
        self.assertEqual(caught.exception.returncode, 137)

    def test_export_golden_and_command(self):
        from sipath import harness, precheck as pc
        d = tempfile.mkdtemp()
        gds, net = os.path.join(d, "w.gds"), os.path.join(d, "w.v")
        for f in (gds, net):
            _write_text(f, "x")
        out = pc.export_project(os.path.join(d, "proj"), "openframe_project_wrapper", gds, net)
        self.assertTrue(out["gds"].endswith("proj/gds/openframe_project_wrapper.gds"))
        self.assertTrue(out["netlist"].endswith("proj/verilog/gl/openframe_project_wrapper.v"))
        cfg = _read_json(out["lvs_config"])  # cf-precheck's own config for the flat wrapper
        self.assertEqual(cfg, {"INCLUDE_CONFIGS": ["$LVS_ROOT/tech/$PDK/lvs_config.openframe_project_wrapper.json"]})
        from sipath import scores
        self.assertGreater(scores.auto({"precheck_pass": True, "precheck_failed": 0}),
                           scores.auto({"precheck_pass": False, "precheck_failed": 1}))
        h = harness.get("openframe", {})
        root = pc.golden_root(os.path.join(h.root, h.spec["precheck"]["golden"]), os.path.join(d, "golden"))
        for f in ("Makefile", "verilog/gl/caravel_openframe.v", "gds/openframe_project_wrapper_empty.gds"):
            self.assertTrue(os.path.getsize(os.path.join(root, f)) > 0, f)  # the .gds.gz is decompressed
        cmd = pc.command("/p", "/pdk/sky130A", "/g", "/o", ["lvs"], True)
        self.assertEqual(cmd, ["cf-precheck", "-i", "/p", "-p", "/pdk/sky130A", "-c", "/g", "-o", "/o",
                               "--magic-drc", "--skip-checks", "lvs"])

    def test_inventory_types_and_effective_exclusions(self):
        from sipath import params, precheck as pc
        with tempfile.TemporaryDirectory() as td:
            os.mkdir(os.path.join(td, ".cf"))
            path = os.path.join(td, ".cf", "project.json")
            checks = {n: {"status": "pass"} for n in params.PRECHECK_INVENTORIES["1.3.7"] - {"magic_drc"}}

            def write(passed=True, version="1.3.7"):
                _write_json(path, {"precheck": {"version": version, "passed": passed, "checks": checks}})

            write()
            self.assertTrue(pc.results(td)["pass"])
            self.assertIn("magic_drc", pc.results(td, magic_drc=True)["error"])
            for value in ("false", 1, None):
                write(value)
                self.assertFalse(pc.results(td)["pass"])
            write(version="unknown")
            self.assertFalse(pc.results(td)["pass"])
            checks["lvs"] = {"status": "unknown"}
            write()
            self.assertFalse(pc.results(td)["pass"])
            del checks["lvs"]
            write()
            self.assertIn("lvs", pc.results(td)["error"])
            self.assertTrue(pc.results(td, skip=["lvs"])["pass"])

    def test_results_never_an_empty_pass(self):
        from sipath import params, precheck as pc
        d = tempfile.mkdtemp()
        self.assertFalse(pc.results(d)["pass"])  # no file
        os.makedirs(os.path.join(d, ".cf"))
        path = os.path.join(d, ".cf", "project.json")

        def write(blob):
            with open(path, "w") as f:
                json.dump({"other": 1, "precheck": blob}, f)
        write({"version": "1.3.7", "passed": True, "checks": {}})
        self.assertFalse(pc.results(d)["pass"])  # no checks
        checks = {n: {"status": "pass"} for n in params.PRECHECK_INVENTORIES["1.3.7"]}
        checks["magic_drc"] = {"status": "skip"}
        write({"version": "1.3.7", "passed": True, "checks": checks})
        r = pc.results(d)
        self.assertTrue(r["pass"])
        self.assertEqual(r["passed"], sorted(set(checks) - {"magic_drc"}))
        self.assertEqual((r["skipped"], r["version"]), (["magic_drc"], "1.3.7"))
        write({"version": "1.3.7", "passed": False, "checks": {"xor": {"status": "pass"},
                                                               "lvs": {"status": "fail", "details": "mismatch"}}})
        r = pc.results(d)
        self.assertEqual((r["pass"], r["failed"]), (False, ["lvs"]))
        write({"version": "1.3.7", "passed": True, "checks": {"lvs": {"status": "fail"}}})  # tool and checks disagree
        self.assertFalse(pc.results(d)["pass"])

    def test_step_registered_as_a_tool(self):
        from sipath import params, steps
        self.assertTrue(steps.STEPS["precheck"].tool)
        self.assertNotIn("threads", params.DECLARED["precheck"])


class TutorialNotebook(unittest.TestCase):
    """notebooks/sipath_tutorial.ipynb: generated by build_tutorial.py, every recipe, real commands."""
    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("build_tutorial",
                                                      os.path.join(self.ROOT, "notebooks", "build_tutorial.py"))
        self.nb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.nb)

    def test_committed_notebook_is_the_generated_one(self):
        with open(self.nb.OUT) as f:
            self.assertEqual(f.read(), self.nb.text(), "run python3 notebooks/build_tutorial.py")

    def test_every_recipe_and_real_commands(self):
        from sipath import __main__ as cli
        heads = [s for k, s in self.nb.CELLS if k == "markdown"]
        with open(os.path.join(self.ROOT, "docs", "examples.md")) as f:
            anchors = re.findall(r"\(#(\d+-[^)]+)\)", f.read())
        for a in anchors:  # each recipe of docs/examples.md has a section linking to it
            self.assertTrue(any(f"examples.md#{a}" in h for h in heads), a)
        for kind, src in self.nb.CELLS:
            for m in re.finditer(r"python3 -m sipath ([\w-]+)", src):
                self.assertIn(f"python3 -m sipath {m.group(1)}", cli.__doc__, m.group(0))
            for m in re.finditer(r'"-m", "sipath", "([\w-]+)"', src):
                self.assertIn(f"python3 -m sipath {m.group(1)}", cli.__doc__, m.group(0))
            for m in re.finditer(r'derive\("(\w+)"', src):
                self.assertTrue(os.path.isfile(os.path.join(self.ROOT, "sipath", "examples", m.group(1) + ".yaml")), m.group(0))

    def run_tools_cell(self, arch, pull=0, **environ):
        """The notebook's tools cell on a machine of ``arch`` whose Docker holds only what the cell pulls (``pull``:
        the exit code of docker pull). Returns the docker pull commands and what the cell printed."""
        import contextlib
        import io
        import subprocess
        from unittest import mock
        src = next(s for k, s in self.nb.CELLS if k == "code" and s.startswith("# Tools."))
        src = re.sub(r"^( *)!(.*)$", r'\1run(f"""\2""".split())', src, flags=re.M)  # as IPython runs a `!` line
        pulls, held, unpacked, out = [], set(), [], io.StringIO()

        def run(cmd, **kw):
            code = 0
            if cmd[:2] == ["docker", "pull"]:
                pulls.append(cmd)
                code = pull
                held.update(cmd[-1:] if not pull else [])
            elif cmd[:3] == ["docker", "image", "inspect"]:
                code = int(cmd[-1] not in held)
            elif cmd == "python3 -m sipath install-tools".split():
                unpacked.append(True)
            elif cmd != ["docker", "info"]:
                self.fail(f"unexpected command {cmd}")
            return subprocess.CompletedProcess(cmd, code, "", "")

        def which(name, *a, **k):
            tools = os.environ["PATH"].split(os.pathsep)[0]
            return {"docker": "/bin/docker", "openroad": f"{tools}/openroad" if unpacked else None}.get(name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("SIPATH_")}
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(out), \
                mock.patch.dict(os.environ, {**env, "SIPATH_TOOLS_ROOT": td, **environ}, clear=True), \
                mock.patch("platform.machine", return_value=arch), mock.patch.object(subprocess, "run", run), \
                mock.patch.object(shutil, "which", which):
            exec(compile(src, "tools cell", "exec"), {"os": os, "shutil": shutil, "subprocess": subprocess, "run": run})
        return pulls, out.getvalue()

    def test_docker_setup_pulls_the_image_the_runs_use(self):
        """A run takes only an image that is already there, so pulling another one leaves it without OpenROAD (#465)."""
        from sipath import toolchain
        qualified = toolchain.lock()["images"]["sipath"]["qualified"]
        for arch, name in (("x86_64", "amd64"), ("aarch64", "arm64")):
            with self.subTest(arch=arch):
                pulls, out = self.run_tools_cell(arch)
                self.assertEqual([c[-1] for c in pulls], [qualified[name]["image"]])
                self.assertIn(f"linux/{name}", pulls[0])
                self.assertIn("runtime: docker", out)

    def test_setup_without_docker_unpacks_the_tools(self):
        pulls, out = self.run_tools_cell("x86_64", SIPATH_TUTORIAL_NATIVE="1")
        self.assertEqual(pulls, [])
        self.assertRegex(out, "runtime: native .*/sipath-bin/openroad")

    def test_setup_without_openroad_stops_at_its_own_cell(self):
        with self.assertRaisesRegex(RuntimeError, "OpenROAD"):
            self.run_tools_cell("x86_64", pull=1)

    def test_nightly_runs_the_tutorial_on_both_runtimes(self):
        import yaml
        with open(os.path.join(self.ROOT, ".github", "workflows", "live.yml")) as f:
            job = yaml.safe_load(f)["jobs"]["tutorial"]
        self.assertCountEqual(job["strategy"]["matrix"]["runtime"], ["native", "docker"])


class TutorialSmoke(unittest.TestCase):
    """notebooks/smoke.py: any `!` command that fails fails its cell; a retry the notebook means (a subprocess
    loop, only its last try counting) is not a failure."""
    ROOT = TutorialNotebook.ROOT

    def test_no_cell_retries_through_shell_commands(self):
        nb = TutorialNotebook.setUp.__get__(self)  # build_tutorial's cells
        nb()
        for kind, src in self.nb.CELLS:
            if kind == "code" and "_exit_code" in src:  # a `!` retry: smoke.py counts its failed tries
                self.fail("a cell retries through `!` and _exit_code: use a subprocess loop\n" + src)

    def smoke(self, cells):
        import subprocess
        try:
            import IPython  # noqa: F401
        except ImportError:
            self.skipTest("IPython is not installed (the tutorial job installs it)")
        with tempfile.TemporaryDirectory() as td:
            nb = os.path.join(td, "nb.ipynb")
            _write_json(nb, {"cells": [{"cell_type": "code", "source": c} for c in cells], "metadata": {},
                             "nbformat": 4, "nbformat_minor": 5})
            return subprocess.run([sys.executable, os.path.join(self.ROOT, "notebooks", "smoke.py"), nb],
                                  capture_output=True, text=True).returncode

    def test_a_meant_retry_passes_and_a_failed_command_fails(self):
        retry = ("import subprocess, sys, os, tempfile\nf = os.path.join(tempfile.gettempdir(), 'smoke_retry_try')\n"
                 "open(f, 'w').close() if not os.path.exists(f) else None\n"
                 "for k in range(3):\n"
                 "    r = subprocess.run(['sh', '-c', f'test -s {f} || {{ echo x > {f}; exit 1; }}'])\n"
                 "    if r.returncode == 0:\n        break\nos.remove(f)\n")
        self.assertEqual(self.smoke([retry]), 0)
        self.assertEqual(self.smoke(["!false\n!true\n"]), 1)


class NativeTools(unittest.TestCase):
    """install-tools: the locked image unpacked without Docker (no network here)."""

    def test_wrappers_leave_the_images_glibc_to_the_hosts_loader(self):
        """A newer host's loader dies on the image's glibc (SIGSEGV with no output, Ubuntu 24.04): the library
        path keeps every other library of the image and none of glibc's."""
        from sipath.tools import native
        with tempfile.TemporaryDirectory() as td:
            libdir = os.path.join(td, "usr", "lib", "x86_64-linux-gnu")
            os.makedirs(os.path.join(td, "opt", "or-tools", "lib"))
            os.makedirs(libdir)
            os.symlink("usr/lib", os.path.join(td, "lib"))  # the image's /lib is /usr/lib
            for n in ("libc.so.6", "libm.so.6", "libpthread.so.0", "ld-linux-x86-64.so.2", "libnss_files.so.2",
                      "libstdc++.so.6", "libtcl8.6.so", "libmagic.so.1", "libcrypt.so.1"):
                open(os.path.join(libdir, n), "w").close()
            open(os.path.join(td, "opt", "or-tools", "lib", "libortools.so"), "w").close()
            dirs = native.without_glibc(td, ["opt/or-tools/lib", "lib/x86_64-linux-gnu", "usr/lib/x86_64-linux-gnu"])
            self.assertEqual(dirs, ["opt/or-tools/lib", "sipath-lib/lib__x86_64-linux-gnu"])  # /lib listed once
            farm = os.path.join(td, dirs[1])
            self.assertEqual(sorted(os.listdir(farm)), ["libcrypt.so.1", "libmagic.so.1", "libstdc++.so.6",
                                                        "libtcl8.6.so"])
            self.assertTrue(os.path.samefile(os.path.join(farm, "libtcl8.6.so"), os.path.join(libdir, "libtcl8.6.so")))
            path = re.search(r'LD_LIBRARY_PATH="([^"]*)"', native._wrapper(td, "openroad", "x", dirs)).group(1)
            self.assertEqual([p for p in path.split(":") if p.endswith(("/lib/x86_64-linux-gnu", "-linux-gnu}"))], [])


    def _layer(self, entries):
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, kind, data in entries:
                ti = tarfile.TarInfo(name)
                if kind == "dir":
                    ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                    tar.addfile(ti)
                elif kind == "sym":
                    ti.type, ti.linkname = tarfile.SYMTYPE, data
                    tar.addfile(ti)
                else:
                    ti.size = len(data)
                    tar.addfile(ti, io.BytesIO(data))
        buf.seek(0)
        return buf

    def test_layers_whiteouts_links_and_skipped_parts(self):
        from sipath import nativetools as nt
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        nt._unpack(self._layer([("usr", "dir", None), ("usr/bin", "dir", None), ("usr/bin/a", "file", b"1"),
                                ("usr/bin/gone", "file", b"x"), ("opt/d", "dir", None), ("opt/d/old", "file", b"o"),
                                ("usr/include/h.h", "file", b"h"), ("bin", "sym", "usr/bin"),
                                ("usr/bin/abs", "sym", "/usr/bin/a")]), root)
        nt._unpack(self._layer([("usr/bin/.wh.gone", "file", b""), ("opt/d/.wh..wh..opq", "file", b""),
                                ("opt/d/new", "file", b"n"), ("usr/bin/a", "file", b"2")]), root)
        self.assertEqual(_read_text(os.path.join(root, "usr/bin/a")), "2")  # a later layer wins
        self.assertFalse(os.path.lexists(os.path.join(root, "usr/bin/gone")))  # whiteout
        self.assertEqual(os.listdir(os.path.join(root, "opt/d")), ["new"])  # opaque directory
        self.assertFalse(os.path.exists(os.path.join(root, "usr/include")))  # skipped part
        link = os.path.join(root, "usr/bin/abs")
        self.assertFalse(os.readlink(link).startswith("/"))  # absolute link kept inside root
        self.assertEqual(_read_text(link), "2")

    def test_exhausted_layer_retries_report_transport_and_keep_partial_bytes(self):
        import io
        from pathlib import Path
        from urllib.error import HTTPError
        from unittest.mock import patch
        from sipath import nativetools as nt
        layer = {"digest": "sha256:abcd", "size": 100}
        error = HTTPError("mock", 400, "Bad Request", {}, None)
        for received in (0, 3):
            with tempfile.TemporaryDirectory() as td, patch.object(nt, "_token", return_value=None), \
                    patch.object(nt, "_get", side_effect=[error, error] if not received else [io.BytesIO(b"abc"), error]), \
                    patch.object(nt, "_sha256") as digest, patch("time.sleep") as sleep:
                path = str(Path(td, "layer"))
                with self.assertRaisesRegex(RuntimeError, f"abcd.*2 attempts.*{received} bytes.*400") as caught:
                    nt._download("host", "repo", layer, path, lambda s: None, tries=2)
                self.assertIs(caught.exception.__cause__, error)
                digest.assert_not_called()
                sleep.assert_called_once()
                self.assertFalse(os.path.exists(path))
                self.assertEqual(os.path.exists(path + ".part"), bool(received))
                if received:
                    self.assertEqual(Path(path + ".part").read_bytes(), b"abc")
        with tempfile.TemporaryDirectory() as td, patch.object(nt, "_token", return_value=None), \
                patch.object(nt, "_get", return_value=io.BytesIO(b"a")), patch("time.sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "short response"):
                nt._download("host", "repo", layer, str(Path(td, "layer")), lambda s: None, tries=1)
            sleep.assert_not_called()

    def test_complete_partial_layer_is_checked_without_contacting_the_registry(self):
        import hashlib
        from pathlib import Path
        from unittest.mock import patch
        from sipath import nativetools as nt
        blob = b"x" * 1000
        layer = {"digest": "sha256:" + hashlib.sha256(blob).hexdigest(), "size": len(blob)}
        for data in (blob, b"y" * len(blob), blob + b"extra"):
            with self.subTest(size=len(data), valid=data == blob), tempfile.TemporaryDirectory() as td, \
                    patch.object(nt, "_token") as token, patch.object(nt, "_get") as get, patch("time.sleep") as sleep:
                path, part = Path(td, "layer"), Path(td, "layer.part")
                part.write_bytes(data)
                get.side_effect = AssertionError("unexpected request past the end of the layer")
                if data == blob:
                    self.assertEqual(nt._download("h", "r", layer, str(path), self.fail), str(path))
                    self.assertEqual(path.read_bytes(), blob)
                else:
                    with self.assertRaisesRegex(RuntimeError, "does not match its digest"):
                        nt._download("h", "r", layer, str(path), self.fail)
                    self.assertFalse(path.exists())
                self.assertFalse(part.exists())
                token.assert_not_called()
                get.assert_not_called()
                sleep.assert_not_called()

    def test_a_cut_download_resumes_and_is_checked(self):
        import hashlib
        import http.client
        import io
        from sipath import nativetools as nt
        blob = bytes(range(256)) * 4000
        layer = {"digest": "sha256:" + hashlib.sha256(blob).hexdigest(), "size": len(blob)}
        starts = []

        class Resp(io.BytesIO):
            def __init__(self, data, status, cut=False):
                super().__init__(data)
                self.status, self.cut = status, cut

            def read(self, n=-1):
                if self.cut and self.tell() >= 100_000:  # the connection drops after 100 kB
                    raise http.client.IncompleteRead(b"")
                return super().read(min(n, 100_000) if n > 0 else 100_000)

        def get(url, token, accept=None, start=0):
            starts.append(start)
            return Resp(blob[start:], 206 if start else 200, cut=not start)
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        with unittest.mock.patch.object(nt, "_get", get), unittest.mock.patch.object(nt, "_token", lambda h, r: None), \
                unittest.mock.patch("time.sleep"):
            path = nt._download("h", "r", layer, os.path.join(root, "l"), log=lambda s: None)
            self.assertEqual(_read_bytes(path), blob)
            self.assertEqual(starts[0], 0)
            self.assertGreater(starts[1], 0)  # the second try asked for the rest only
            bad = {"digest": "sha256:" + "0" * 64, "size": len(blob)}
            with self.assertRaisesRegex(RuntimeError, "does not match its digest"):
                nt._download("h", "r", bad, os.path.join(root, "m"), log=lambda s: None)

    def test_registry_refs_wrappers_and_host_check(self):
        from sipath import nativetools as nt
        self.assertEqual(nt._registry("openroad/orfs@sha256:ab"), ("registry-1.docker.io", "openroad/orfs", "sha256:ab"))
        self.assertEqual(nt._registry("ghcr.io/x/y@sha256:cd"), ("ghcr.io", "x/y", "sha256:cd"))
        with self.assertRaisesRegex(ValueError, "not pinned"):
            nt._registry("openroad/orfs:latest")
        w = nt._wrapper("/r", "klayout", nt.TOOLS["klayout"])
        self.assertIn('exec "$R/usr/bin/klayout" "$@"', w)
        self.assertIn("$R/opt/or-tools/lib", w)
        self.assertIn("PYTHONHOME", w)
        if sys.platform != "linux":
            with self.assertRaisesRegex(RuntimeError, "Linux x86_64"):
                nt.install(tempfile.mkdtemp())


class PictureTargets(unittest.TestCase):
    """render/draw name a run's checkpoint by work directory and step (viz.checkpoints)."""

    def setUp(self):
        self.wd = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.wd)
        at = lambda st, k, s, ck, par: {"id": f"{st}.{k}", "step": st, "status": s, "checkpoint": ck,  # noqa: E731
                                        "parent": par}
        _write_json(os.path.join(self.wd, "graph.json"), {"attempts": [
            at("synth", 0, "selected", "s/0/top.synth.v", None), at("place", 0, "rejected", "p/0/place.odb", "synth.0"),
            at("place", 1, "selected", "p/1/place.odb", "synth.0"), at("cts", 0, "selected", "c/0/cts.odb", "place.1")],
            "steps": {"synth": {"selected": "synth.0"}, "place": {"selected": "place.1", "parent": "synth.0"},
                      "cts": {"selected": "cts.0", "parent": "place.1"}}, "head": "cts.0"})

    def test_step_attempt_all_and_default(self):
        from sipath import viz
        self.assertEqual(viz.checkpoints(self.wd, "place"), [("place.1", "p/1/place.odb")])
        self.assertEqual(viz.checkpoints(self.wd, "place.0"), [("place.0", "p/0/place.odb")])  # a rejected one too
        self.assertEqual(viz.checkpoints(self.wd, "all"), [("place.1", "p/1/place.odb"), ("cts.0", "c/0/cts.odb")])
        self.assertEqual(viz.checkpoints(self.wd), [("cts.0", "c/0/cts.odb")])

    def test_errors_name_what_the_run_has(self):
        from sipath import viz
        with self.assertRaisesRegex(ValueError, "steps with one: place, cts"):
            viz.checkpoints(self.wd, "route_digital")
        with self.assertRaisesRegex(ValueError, "no layout database"):
            viz.checkpoints(self.wd, "synth.0")
        with self.assertRaises(FileNotFoundError):
            viz.checkpoints(os.path.join(self.wd, "nope"))

    def test_command_line_outputs(self):
        from sipath import viz
        pics = os.path.join(self.wd, "_pictures")
        self.assertEqual(viz.picture_args([self.wd, "all"], "png"),
                         [("p/1/place.odb", os.path.join(pics, "place.1.png")), ("c/0/cts.odb", os.path.join(pics, "cts.0.png"))])
        self.assertEqual(viz.picture_args([self.wd, "place", "-o", "x.svg", "--ring"], "svg"), [("p/1/place.odb", "x.svg")])
        self.assertEqual(viz.picture_args(["a/b.odb", "o.png"], "png"), [("a/b.odb", "o.png")])  # the old form
        with self.assertRaisesRegex(ValueError, "one file"):
            viz.picture_args([self.wd, "all", "-o", "x.png"], "png")


class ExploreFlow(unittest.TestCase):
    def test_routing_scores_need_no_drc_in_explore_mode(self):
        from sipath.designfile import explore_flow
        out = explore_flow([{"step": "synth"}, {"step": "place", "score": "routability_then_wns"},
                            {"step": "route_digital", "variants": [{"repair_after_grt": True}],
                             "score": "drc_then_slack"}, {"step": "signoff"}])
        steps = {i["step"]: i for i in out}
        self.assertNotIn("signoff", steps)
        self.assertEqual(steps["route_digital"]["score"], "setup_wns")  # no DRC count at global routing
        self.assertEqual(steps["route_digital"]["variants"], [{"repair_after_grt": True, "detailed": False}])
        self.assertEqual(steps["place"]["score"], "routability_then_wns")


class DocExamples(unittest.TestCase):
    """docs/examples.md: every snippet uses keys, steps, parameters, scores and
    commands SiPath accepts."""

    DOC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "docs", "examples.md")

    def blocks(self, lang):
        with open(self.DOC) as f:
            text = f.read()
        return re.findall(r"```" + lang + r"\n(.*?)```", text, re.S)

    def test_yaml_snippets_are_valid(self):
        import yaml
        from sipath import schema, scores, steps
        blocks = self.blocks("yaml")
        self.assertGreaterEqual(len(blocks), 10)
        for b in blocks:
            data = yaml.safe_load(b)
            schema.validate(data, required=False)  # every key and type, nested
            for item in data.get("flow") or []:
                ref = item.get("fn", item["step"])
                if ":" in ref:  # a step by import path (the doc's own example package)
                    continue
                steps.check_params(ref, item.get("variants"))
                if "score" in item:
                    self.assertIn(item["score"], scores.SCORES, item)

    def test_commands_exist(self):
        from sipath import __main__ as cli
        usage = cli.__doc__ or ""
        for b in self.blocks("bash"):
            for line in b.splitlines():
                m = re.match(r"python3 -m sipath (\S+)", line.strip())
                if m:
                    self.assertIn(f"python3 -m sipath {m.group(1)}", usage, line)
                m = re.match(r"python3 (bench/\S+\.py)", line.strip())
                if m:
                    root = os.path.dirname(os.path.dirname(self.DOC))
                    self.assertTrue(os.path.isfile(os.path.join(root, m.group(1))), line)

    def test_examples_named_exist(self):
        root = os.path.dirname(os.path.dirname(self.DOC))
        with open(self.DOC) as f:
            text = f.read()
        for path in set(re.findall(r"`(sipath/examples/[\w./]+)`", text)):
            self.assertTrue(os.path.exists(os.path.join(root, path)), path)


class GateSimulation(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from sipath import gls, params
        from sipath.tools.openroad.session import NativeRunner
        from sipath.fingerprint import file_hash
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        gate = str(root / "block.v")
        self.gls = gls
        (root / "block.v").write_text("module block(input a,output z); buf_x1 u0(a,z); endmodule\n")
        (root / "cells.v").write_text(self.cells())
        self.tb = root / "tb.v"
        self.tb.write_text(self.bench())
        self.sdf = root / "delays.sdf"
        self.sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "block") (TIMESCALE 1ns)\n'
                            '(CELL (CELLTYPE "buf_x1") (INSTANCE u0)\n'
                            '(DELAY (ABSOLUTE (IOPATH A Y (1:2:3) (1:2:3))))))\n')
        p = {k: v.default for k, v in params.DECLARED["gls"].items()}
        p.update(models=["cells.v"], testbench="tb.v")
        parent = types.SimpleNamespace(id="signoff.0", operation="signoff", artifacts={gate: file_hash(gate)},
                                       outputs={"verilog": gate}, checkpoint=gate)
        self.ctx = types.SimpleNamespace(parent=parent, params=p, outputs={}, metrics={}, dir=str(root),
                                         design=types.SimpleNamespace(top="block", sdc=str(root / "top.sdc")),
                                         runner=NativeRunner("openroad"))

    def cells(self):
        return ("`timescale 1ns/1ps\nmodule buf_x1(input A, output Y);\n"
                "buf(Y,A); specify (A => Y) = (0,0); endspecify\nendmodule\n")

    def bench(self, check=""):
        return ("`timescale 1ns/1ps\nmodule tb; reg a; wire z; block dut(a,z); integer seed;\n"
                "initial begin if (!$value$plusargs(\"SIPATH_SEED=%d\", seed)) $fatal;\n"
                "a=0; #5 a=1; #1 " + check + "\n#2 if(z!==1) $fatal(1,\"corrupt\");"
                "#1 $display(\"SIPATH_GLS_PASS\"); $finish; end endmodule\n")

    def test_stale_binding_and_unsupported_annotations(self):
        from sipath.gls_sdf import validate
        text = self.sdf.read_text()
        for bad in (text.replace("u0", "u1"), text.replace("1ns", "1ps"),
                    text.replace("(DELAY ", "(TIMINGCHECK) (DELAY "), text.replace("IOPATH", "INTERCONNECT"),
                    text.replace("1:2:3", "1::3"), text.replace("ABSOLUTE", "INCREMENT")):
            with self.assertRaises(ValueError):
                validate(bad, "block", {"u0": "buf_x1"}, {"u0": (-9, -12)}, "typ")
        wires = '(CELL (CELLTYPE "block") (INSTANCE) (DELAY (ABSOLUTE (INTERCONNECT a u0/A (0.1::0.1)))))\n(CELL '
        with self.assertRaisesRegex(ValueError, "INTERCONNECT delays are unsupported"):  # what an STA tool writes
            validate(text.replace("(CELL ", wires, 1), "block", {"u0": "buf_x1"}, {"u0": (-9, -12)}, "typ")
        with self.assertRaisesRegex(ValueError, "one literal instance name"):
            validate(text.replace("(INSTANCE u0)", "(INSTANCE)"), "block", {"u0": "buf_x1"}, {"u0": (-9, -12)}, "typ")
        self.ctx.params.update(sdf="delays.sdf", corner="slow")
        self.gls.gls(self.ctx)
        self.assertFalse(_read_json(self.ctx.outputs["gls"])["pass"])
        (self.root / "block.v").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.gls.gate_source(self.ctx)

    def test_a_replay_without_a_verdict_runs_again_on_resume(self):
        from sipath.verdict import release_unsettled
        self.ctx.params["models"] = ["late.v"]  # not there yet
        self.gls.gls(self.ctx)
        self.assertEqual(self.ctx.outputs["checks"]["gls"]["status"], "inconclusive")
        self.assertEqual(release_unsettled(self.ctx.outputs), ["gls"])
        for settled in ("passed", "failed"):
            self.ctx.outputs["checks"]["gls"]["status"] = settled
            self.assertEqual(release_unsettled(self.ctx.outputs), [])

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "requires Icarus")
    def test_gate_and_known_delay(self):
        self.gls.gls(self.ctx)
        self.assertEqual(_read_json(self.ctx.outputs["gls"])["activity"], "functional")
        self.tb.write_text(self.bench('if(z!==0) $fatal(1, "too early");'))
        self.ctx.params.update(sdf="delays.sdf", corner="slow", sdf_sha256=self.gls.sha256(self.sdf),
                               netlist_sha256=self.gls.sha256(self.root / "block.v"))
        self.gls.gls(self.ctx)
        row = _read_json(self.ctx.outputs["gls"])
        self.assertTrue(row["pass"])
        self.assertEqual(row["sdf"]["iopath_count"], 1)
        self.assertEqual(row["waveform"]["tick"], "1ps")
        self.assertIn("#7000\n", (self.root / self.ctx.outputs["gls_vcd"]).read_text())
        self.tb.write_text(self.bench('if(z!==1) $display("SIPATH_GLS_TIMING_ERROR deadline");'))
        self.gls.gls(self.ctx)
        self.assertFalse(_read_json(self.ctx.outputs["gls"])["pass"])
        self.assertTrue(_read_json(self.ctx.outputs["gls"])["violations"])

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "requires Icarus")
    def test_missing_model_fault_timeout(self):
        self.ctx.params["models"] = []
        self.gls.gls(self.ctx)
        self.assertFalse(_read_json(self.ctx.outputs["gls"])["pass"])
        self.ctx.params.update(models=["cells.v"], timeout_s=1, waveform=False)
        self.tb.write_text(self.bench().replace("dut(a,z)", "dut(1'b0,z)"))
        self.gls.gls(self.ctx)
        self.assertFalse(_read_json(self.ctx.outputs["gls"])["pass"])
        self.assertTrue(_read_json(self.ctx.outputs["gls"])["violations"])
        self.tb.write_text(self.bench("forever #1 a=~a;"))
        self.gls.gls(self.ctx)
        self.assertFalse(_read_json(self.ctx.outputs["gls"])["pass"])
        self.assertTrue(_read_json(self.ctx.outputs["gls"])["timeout"])
        from sipath.scores import auto
        self.assertLess(auto(self.ctx.metrics), auto({"gls_pass": True}))


class StepsPackage(unittest.TestCase):
    """P2.3: steps split by stage, signoff checks as steps, steps by import path."""

    def test_every_name_still_importable(self):
        from sipath import steps
        for n in ("floorplan", "macros", "physical", "place", "cts", "route_analog", "route_digital",
                  "route_repair", "fill", "extract", "signoff", "views", "integrate", "ppa", "synth",
                  "check_placement", "run_rcx", "reabut_all", "fence_violations", "enforce_fences",
                  "datapath_check", "reconnect_supplies", "grid_nets", "fit_straps", "_drt_numbers",
                  "_via_array", "_no_supply_shorts", "design_rule_counts", "check_antennas", "shield_nets",
                  "analog_coupling", "STEPS", "STEP_PARAMS", "check_params"):
            self.assertTrue(hasattr(steps, n), n)
        self.assertTrue(steps.STEPS["integrate"].tool)
        self.assertEqual(steps.STEPS["route_analog"].__module__, "sipath.steps.analog_route")

    def test_signoff_checks_as_steps(self):
        from sipath import params, steps
        for name, checks in params.CHECK_STEPS.items():
            self.assertIn(name, steps.STEPS)
            self.assertIn(", ".join(checks), steps.STEPS[name].__doc__)
        self.assertEqual(params.DECLARED["lvs_full"]["require"].default, ("lvs", "lvs_full"))
        self.assertIn("drc_split", params.DECLARED["drc"])
        steps.check_params("timing", [{"require": ["setup", "hold"]}])
        with self.assertRaises(ValueError):
            steps.check_params("timing", [{"require": ["drc"]}])  # not one of its checks

    def test_step_by_import_path(self):
        from sipath import registry, steps
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "p23_user_steps.py"), "w") as f:
            f.write("from sipath.params import Param\n"
                    "def count_cells(ctx):\n    ctx.metrics['n'] = ctx.params['k']\n"
                    "count_cells.params = [Param('k', 'int', 1, 'a number', min=0)]\n")
        sys.path.insert(0, d)
        self.addCleanup(sys.path.remove, d)
        ref = registry.import_step("p23_user_steps:count_cells")
        self.assertIs(steps.STEPS[ref].__name__, "count_cells")
        steps.check_params(ref, [{"k": 3}])
        with self.assertRaises(ValueError):
            steps.check_params(ref, [{"k": -1}])
        self.assertEqual(registry.import_step(ref), ref)  # once
        for bad in ("p23_user_steps:nope", "no_such_module_p23:f", "p23_user_steps"):
            with self.assertRaises(registry.RegistryError):
                registry.import_step(bad)


class PdkRelease(unittest.TestCase):
    """The open_pdks release of a PDK tree, pinned in toolchain.json."""

    def setUp(self):
        from sipath import toolchain
        self.tc = toolchain
        self.root = tempfile.mkdtemp()
        self.locked = toolchain.lock()["pdks"]["sky130"]["version"]

    def _tree(self, name, sources=None, version_dir=None):
        base = os.path.join(self.root, "ciel", "sky130", "versions", version_dir) if version_dir else self.root
        tree = os.path.join(base, name)
        os.makedirs(tree)
        if sources is not None:
            with open(os.path.join(tree, "SOURCES"), "w") as f:
                f.write(sources)
        return tree

    def _pdk(self, tree):
        return types.SimpleNamespace(name="sky130A", release={"family": "sky130", "tree": tree})

    def test_release_from_sources_or_ciel_path(self):
        self.assertEqual(self.tc.pdk_release(self._tree("a", "open_pdks abc1234def\nmagic 8.3\n")), "abc1234def")
        v = self._tree("sky130A", version_dir="0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(self.tc.pdk_release(v), "0123456789abcdef0123456789abcdef01234567")
        self.assertIsNone(self.tc.pdk_release(self._tree("b")))

    def test_other_release_refused_unless_allowed(self):
        tree = self._tree("c", "open_pdks 0000000\n")
        st = self.tc.pdk_status(self._pdk(tree))
        self.assertEqual((st["version"], st["locked"], st["match"]), ("0000000", self.locked, False))
        with self.assertRaisesRegex(RuntimeError, "install-pdk sky130"):
            self.tc.require_pdk(self._pdk(tree), types.SimpleNamespace(require_pdk_release=True))
        allowed = self.tc.require_pdk(self._pdk(tree), types.SimpleNamespace(require_pdk_release=False))
        self.assertFalse(allowed["match"])  # recorded in provenance, not refused
        good = self._tree("d", f"open_pdks {self.locked}\n")
        self.assertTrue(self.tc.require_pdk(self._pdk(good), types.SimpleNamespace(require_pdk_release=True))["match"])

    def test_missing_libraries_reported(self):
        tree = self._tree("e", f"open_pdks {self.locked}\n")
        os.makedirs(os.path.join(tree, "libs.ref", "sky130_fd_sc_hd"))
        st = self.tc.pdk_status(self._pdk(tree))
        self.assertTrue(st["match"])
        self.assertIn("sky130_fd_sc_hs", st["missing_libraries"])
        self.assertNotIn("sky130_fd_sc_hd", st["missing_libraries"])

    def test_unpinned_pdk_and_install_command(self):
        self.assertIsNone(self.tc.pdk_status(types.SimpleNamespace(name="sky130hd", release={})))
        cmd = self.tc.install_command("sky130", "/x/pdks")
        self.assertEqual(cmd[:6], ["ciel", "enable", "--pdk-root", "/x/pdks", "--pdk-family", "sky130"])
        self.assertEqual(cmd[-1], self.locked)
        libs = cmd[7:-1:2]  # one -l per library: ciel's default set lacks the hs cells
        self.assertEqual(cmd[6:-1:2], ["-l"] * len(libs))
        self.assertIn("sky130_fd_sc_hs", libs)
        self.assertIn("sky130_fd_sc_hd", libs)
        with self.assertRaises(ValueError):
            self.tc.install_command("gf180mcu")


class SpefCoupling(unittest.TestCase):
    SPEF = """*SPEF "ieee 1481-1999"
*C_UNIT 1 PF

*NAME_MAP
*1 ana\\.in
*2 clk
*3 vref
*4 d0

*D_NET *1 0.050
*CONN
*I *10:A I
*CAP
1 *1:1 0.040
2 *1:2 *2:5 0.003
3 *1:2 *3:1 0.002
4 *1:3 *20:Y 0.001
*RES
1 *1:1 *1:2 1.0
*END

*D_NET *2 0.020
*CONN
*I *30:Y O
*CAP
1 *2:5 0.010
2 *2:6 *1:3 0.004
*END

*D_NET *4 0.010
*CONN
*I *20:Y O
*CAP
1 *4:1 0.009
*END
"""

    def test_pairs_from_either_section_and_instance_pins(self):
        pairs, total = analog.spef_coupling(self.SPEF)
        self.assertAlmostEqual(pairs[("ana.in", "clk")], 7.0)  # 3 fF in ana's section + 4 fF in clk's
        self.assertAlmostEqual(pairs[("ana.in", "vref")], 2.0)
        self.assertAlmostEqual(pairs[("ana.in", "d0")], 1.0)  # far node *20:Y is d0's driver pin
        self.assertAlmostEqual(total["ana.in"], 50.0)

    def test_report_splits_digital_and_analog(self):
        path = os.path.join(tempfile.mkdtemp(), "x.spef")
        with open(path, "w") as f:
            f.write(self.SPEF)
        r = analog.coupling_report([path], ["ana.in", "vref"])["ana.in"]
        self.assertAlmostEqual(r["digital_ff"], 8.0)
        self.assertEqual([o for o, _ in r["aggressors"]], ["clk", "d0"])
        self.assertEqual(list(r["analog_ff"]), ["vref"])


class Shielding(unittest.TestCase):
    """Shield wires beside an analog net: offset, clipping, grounding, keep-away."""

    def setUp(self):
        from sipath import shield
        self.sh = shield
        lay = {"dir": "HORIZONTAL", "width": 300, "space": 300, "area": 0}
        self.rules = shield.Rules({"met3": lay, "met4": dict(lay, dir="VERTICAL")},
                                  {"met3": [(10 ** 12, 300)], "met4": [(10 ** 12, 300)]}, 5)
        self.vias = {"met3": {"name": "M3M4", "pads": {"met3": (-190, -190, 190, 190), "met4": (-200, -200, 200, 200)}}}
        self.special = [("ana", "met3", "wire", (0, 1000, 20000, 1600)),     # the analog wire, 0.6 um wide
                        ("VSS", "met4", "wire", (10000, 0, 11600, 5000)),    # a ground stripe crossing it
                        ("d0", "met3", "wire", (4000, 2000, 5000, 3000))]    # another net near its top side

    def test_pieces_clipped_grounded_and_floating_ones_dropped(self):
        r = self.sh.plan(["ana"], "VSS", self.special, [], [], self.rules, ["met3", "met4"], {"met3", "met4"},
                         self.vias)["ana"]
        self.assertEqual(sorted(r["pieces"]), [("met3", (0, 400, 20000, 700)), ("met3", (5300, 1900, 20000, 2200))])
        self.assertEqual(r["dropped"], 1)  # the top piece left of d0 crosses no ground
        # a via per piece on the stripe, its met3 pad flush with the shield's inner edge
        self.assertEqual(sorted(r["vias"]), [("M3M4", 10800, 510), ("M3M4", 10800, 2090)])
        self.assertEqual((r["covered"], r["sides"]), (34700, 40000))

    def test_no_via_on_or_beside_another_ground_via(self):
        # a grid via already sits where the top shield's via would go (the stripe crossing): that piece is
        # dropped rather than stacking cuts; the bottom one still gets its via
        special = self.special + [("VSS", "met4", "via", (10650, 1950, 10950, 2250))]
        r = self.sh.plan(["ana"], "VSS", special, [], [], self.rules, ["met3", "met4"], {"met3", "met4"},
                         self.vias)["ana"]
        self.assertEqual(r["vias"], [("M3M4", 10800, 510)])
        self.assertEqual(r["dropped"], 2)

    def test_no_sliver_touch_with_another_ground_shape(self):
        from sipath.shield import _sliver
        self.assertTrue(_sliver((0, 0, 1000, 300), (960, 250, 2000, 600), 300))  # 40 x 50 overlap: a neck
        self.assertFalse(_sliver((0, 0, 1000, 300), (500, 0, 2000, 300), 300))   # a full-width join
        self.assertFalse(_sliver((0, 0, 1000, 300), (1000, 0, 2000, 300), 300))  # abutting: not an overlap

    def test_shield_keeps_the_spacing_from_the_wire(self):
        (top, _, _), (bot, _, _) = self.sh.candidates((0, 1000, 20000, 1600), "met3", self.rules, 300)
        self.assertEqual(top[1] - 1600, 300)
        self.assertEqual(1000 - bot[3], 300)
        self.assertEqual(self.sh.candidates((0, 0, 500, 600), "met3", self.rules, 300), [])  # a via landing

    def test_layers_not_allowed_are_reported(self):
        r = self.sh.plan(["ana"], "VSS", self.special, [], [], self.rules, ["met3", "met4"], {"met4"}, self.vias)
        self.assertEqual((r["ana"]["pieces"], r["ana"]["skipped_layers"]), ([], ["met3"]))

    def test_tie_strap_to_a_parallel_stripe(self):
        # a met4 analog wire beside a parallel met4 ground stripe: nothing crosses its shields, so the
        # right one gets a met3 strap with a via on the shield and one inside the stripe; the left one
        # reaches no ground and is dropped
        special = [("ana", "met4", "wire", (10000, 0, 10600, 30000)), ("VSS", "met4", "wire", (20000, 0, 21600, 30000))]
        r = self.sh.plan(["ana"], "VSS", special, [], [], self.rules, ["met3", "met4"], {"met3", "met4"}, self.vias,
                         strap_layers={"met3"}, reach=15000)["ana"]
        self.assertEqual(r["pieces"], [("met4", (10900, 0, 11200, 30000))])
        self.assertEqual(r["ties"], [("met3", (10910, 14810, 20990, 15190))])
        self.assertEqual(sorted(r["vias"]), [("M3M4", 11100, 15000), ("M3M4", 20800, 15000)])
        self.assertEqual(r["dropped"], 1)
        none = self.sh.plan(["ana"], "VSS", special, [], [], self.rules, ["met3", "met4"], {"met3", "met4"},
                            self.vias, strap_layers={"met3"}, reach=5000)["ana"]  # the stripe is out of reach
        self.assertEqual((none["pieces"], none["dropped"]), ([], 2))

    def test_tie_strap_to_a_stripe_one_layer_beyond(self):
        # a met2 shield (outside the rows: nothing crosses it), a met3 strap outward, a via up into a met4 stripe
        lay = lambda w: {"dir": "VERTICAL", "width": w, "space": w, "area": 0}  # noqa: E731
        rules = self.sh.Rules({"met2": lay(140), "met3": lay(300), "met4": lay(300)},
                              {"met2": [(10 ** 12, 140)], "met3": [(10 ** 12, 300)], "met4": [(10 ** 12, 300)]}, 5)
        vias = {"met2": {"name": "M2M3", "pads": {"met2": (-140, -185, 140, 185), "met3": (-165, -165, 165, 165)}},
                "met3": self.vias["met3"]}
        special = [("ana", "met2", "wire", (10000, 0, 10280, 30000)), ("VSS", "met4", "wire", (15000, 0, 16600, 30000))]
        r = self.sh.plan(["ana"], "VSS", special, [], [], rules, ["met2", "met3", "met4"], {"met2", "met3", "met4"},
                         vias, strap_layers={"met3"}, reach=10000)["ana"]
        self.assertEqual(r["pieces"], [("met2", (10420, 0, 10560, 30000))])
        self.assertEqual(r["ties"], [("met3", (10395, 14810, 15990, 15190))])
        self.assertEqual(sorted(r["vias"]), [("M2M3", 10560, 15000), ("M3M4", 15800, 15000)])

    def test_guard_keeps_the_ndr_spacing_and_clears_pins(self):
        boxes = self.sh.guard({"ana": {"met3": 600}}, self.special, [("met3", (5000, 2000, 5500, 2500))], [],
                              self.rules)
        self.assertEqual(boxes, [("met3", (-300, 700, 4700, 1900)), ("met3", (5800, 700, 20300, 1900))])
        self.assertEqual(self.sh.guard({"ana": {"met3": 300}}, self.special, [], [], self.rules), [])  # NDR = minimum

    def test_keepaway_cut_around_pins(self):
        boxes = self.sh.keepaway({"ana"}, self.special, [("met4", (15000, 1000, 15500, 1500))], [], self.rules,
                                 ["met3", "met4"], set())
        self.assertEqual(boxes, [("met4", (0, 400, 14700, 2200)), ("met4", (15800, 400, 20000, 2200))])
        self.assertEqual(self.sh.keepaway({"ana"}, self.special, [], [], self.rules, ["met3", "met4"], {"met4"}), [])


class DefParsing(unittest.TestCase):
    DEF = """
NETS 2 ;
    - n1 ( u1 Y ) ( u2 A ) + USE SIGNAL
      + ROUTED li1 ( 100 200 ) L1M1_PR_MR ( 900 * ) ( * 1500 0 )
      NEW met2 ( 900 1500 ) RECT ( -10 -10 10 10 ) ;
    - ana ( PIN a ) ( PIN b ) + USE SIGNAL + NONDEFAULTRULE ANALOG
      + ROUTED met2 ( 1000 0 0 ) ( * 5000 140 ) M2M3_PR ( 3000 * ) ;
END NETS
"""

    def test_wire_split_keeps_geometry(self):
        nets = wires.parse_def_paths(self.DEF)
        self.assertTrue(wires.needs_split(nets["n1"]["paths"]))
        split = """
NETS 1 ;
    - n1 ( u1 Y ) ( u2 A ) + USE SIGNAL
      + ROUTED li1 ( 100 200 ) L1M1_PR_MR
      NEW met1 ( 100 200 ) ( 900 * )
      NEW met1 ( 900 200 ) ( * 1500 0 )
      NEW met2 ( 900 1500 ) RECT ( -10 -10 10 10 ) ;
END NETS
"""
        vl = {"L1M1_PR_MR": ("li1", "met1")}
        g1 = wires.geometry(nets["n1"], vl)
        g2 = wires.geometry(wires.parse_def_paths(split)["n1"], vl)
        self.assertEqual(g1[0], g2[0])
        self.assertEqual(g1[1], g2[1])
        tcl_ = wires.encoder_tcl("n1", nets["n1"], {"L1M1_PR_MR": ("li1", "met1")})
        self.assertEqual(tcl_.count("newPath"), 4)

    def test_analog_ops_to_special_boxes(self):
        vias = {"M2M3_PR": ("met2", "met3")}
        ops = analog.def_net_routing(self.DEF, "ana", vias)
        segs = [o for o in ops if o[0] == "seg"]
        self.assertEqual([o[1] for o in segs], ["met2", "met3"])  # layer switches after the via
        t = analog.swire_tcl("ana", ops, {"met2": 280, "met3": 600}, vias)
        self.assertIn("dbSBox_create $sw [$tech findLayer met2] 860 0 1140 5140 NONE", t)
        self.assertIn("setSpecial", t)
        self.assertIn("set_dont_touch", t)
        self.assertIn("clearGuides", t)


from .test_digital_rules import DigitalRules
from .test_route_feedback import RouteFeedback


class TclGen(unittest.TestCase):
    def test_repeated_macro_instances_load_and_count_one_library_view(self):
        from sipath import synth
        with tempfile.TemporaryDirectory() as wd:
            lib = os.path.join(wd, "tile.lib")
            with open(lib, "w") as stream:
                stream.write("library(tile) { cell(Tile) { area : 10; } }")
            pdk = sky130hd("/p")
            design = Design("fabric", "fabric", None, "fabric.sdc", "macro", rtl=["fabric.v"],
                            macros=[Macro(name, "tile.lef", lib=lib) for name in ("u0", "u1")]).resolve(pdk)
            self.assertEqual(tcl.design_lefs(pdk, design).count("tile.lef"), 1)
            self.assertEqual(tcl.corner_libs(pdk, design, pdk.typical().name).count(lib), 1)
            self.assertEqual(synth._corner_libs(pdk, design, pdk.typical())[1], [lib])
            script = synth.synth_script(pdk, design, "/o/fabric.v", "/o/map.abc")
            stat = next(line for line in script.splitlines() if " stat -liberty " in line)
            self.assertEqual(stat.count(f"-liberty {lib}"), 1)

    def test_macro_grid_start_polarity(self):
        # New optional field must not shift the existing positional constructor.
        positional = Macro("ram", "ram.lef", None, None, "R0", 10, {}, None, None, 7)
        self.assertEqual(positional.grid_halo, 7)
        self.assertIsNone(positional.grid_starts_with)
        from sipath import schema
        pdk = sky130hd("/p")
        for explicit in (False, True):
            m = Macro("ram", "ram.lef", grid_stripes=[] if explicit else None,
                      grid_connects=[("met2", "met4")])
            d = Design("x", "x", "a.v", "a.sdc", "macro", floorplan_def="a.def", macros=[m]).resolve(pdk)
            self.assertNotIn("-starts_with", tcl.pdn(d, pdk))
            for value in ("POWER", "GROUND"):
                m.grid_starts_with = value
                line = next(x for x in tcl.pdn(d, pdk).splitlines() if "-name mg_ram " in x)
                self.assertIn("-starts_with " + value, line)
            m.grid_starts_with = "invalid"
            with self.assertRaisesRegex(ValueError, "grid_starts_with"):
                tcl.pdn(d, pdk)
        self.assertEqual(schema.MACRO["grid_starts_with"].choices, ("POWER", "GROUND"))

    def test_pdn_rings_off_unless_asked(self):
        pdk = sky130hd("/p")
        d = Design("x", "x", "a.v", "a.sdc", "macro", floorplan_def="a.def").resolve(pdk)
        self.assertNotIn("add_pdn_ring", tcl.pdn(d, pdk))
        self.assertIn("-followpins", tcl.pdn(d, pdk))
        self.assertIn("add_pdn_stripe -grid grid -layer met4", tcl.pdn(d, pdk))  # PDK default strap
        self.assertIn("-pin_pattern {^VPWR$} -power", tcl.pdn(d, pdk))  # supply pins from the PDK
        d.is_core = True
        d.pdn = PdnSpec(rings=True)
        d.resolve(pdk)
        self.assertIn("add_pdn_ring -grid grid -layers {met4 met5}", tcl.pdn(d, pdk))

    def test_endcaps_left_and_right_and_taps(self):
        t = tcl.endcaps_and_taps(sky130hd("/p"))
        self.assertIn("-left_edge sky130_fd_sc_hd__decap_3", t)
        self.assertIn("-right_edge sky130_fd_sc_hd__decap_3", t)
        self.assertIn("place_tapcells -master sky130_fd_sc_hd__tapvpwrvgnd_1", t)

    def test_placement_sequence(self):
        self.assertIn("global_placement -timing_driven", tcl.global_place(0.5))
        r = tcl.repair_after_place()
        self.assertLess(r.index("estimate_parasitics -placement"), r.index("repair_design"))
        self.assertLess(r.index("repair_design"), r.index("repair_timing"))
        self.assertIn("detailed_placement", tcl.detailed_place())

    def test_digital_route_excludes_special_nets(self):
        t = tcl.route_digital("d.rpt")
        self.assertIn("[$net isSpecial]", t)
        # database nets, not names: set_nets_to_route drops nets with escaped names
        self.assertIn("::flow_route_nets $::flow_digital", t)
        self.assertIn("grt::add_net_to_route $net", t)
        self.assertNotIn("set_nets_to_route", t)


class Validation(unittest.TestCase):
    def test_missing_file_is_failure(self):
        d = Design("x", "x", "/nope/a.v", "/nope/a.sdc", "macro", floorplan_def="/nope/a.def")
        with self.assertRaises(MissingInput):
            d.validate()

    def test_embedded_macro_is_not_core(self):
        pdk = sky130hd("/p")
        d = Design("x", "x", __file__, __file__, "macro", floorplan_def=__file__).resolve(pdk)
        self.assertFalse(d.is_core)
        self.assertEqual(d.max_route_layer, "met4")  # the PDK's embedded-macro top layer
        d.pdn = PdnSpec(straps=[Strap("met5", 1.6, 30)], connects=[("met1", "met5")])
        with self.assertRaises(MissingInput) as cm:
            d.validate(pdk, check_pdk_files=False)
        self.assertIn("cannot use met5 straps", str(cm.exception))
        ihp = load_pdk("ihp-sg13g2-orfs", platforms="/p")
        d2 = Design("x", "x", __file__, __file__, "macro", floorplan_def=__file__).resolve(ihp)
        self.assertEqual((d2.min_route_layer, d2.max_route_layer, d2.pdn.rail_layer), ("Metal2", "Metal4", "Metal1"))


class StaCornerSelector(unittest.TestCase):
    @unittest.skipUnless(shutil.which("tclsh"), "needs tclsh")
    def test_check_type_args_legacy_and_scenes(self):
        import subprocess
        from sipath.tools.openroad.tcl import HELPERS
        script = HELPERS + """
proc define_corners args {}
set ::flow_corners {tt}
puts [llength [::flow_check_type_args tt]]
set ::flow_corners {tt ss}
puts [::flow_check_type_args {slow corner}]
rename define_corners {}
set args [::flow_check_type_args {slow corner}]
puts [lindex $args 0]
puts [llength [lindex $args 1]]
puts [lindex $args 1 0]
"""
        out = subprocess.run(["tclsh"], input=script, capture_output=True, text=True, check=True)
        self.assertEqual(out.stderr, "")
        self.assertEqual(out.stdout.splitlines(), ["0", "-corner {slow corner}", "-scenes", "1", "slow corner"])

    @unittest.skipUnless(shutil.which("tclsh"), "needs tclsh")
    def test_legacy_scene_and_single_corner_arguments(self):
        import subprocess
        from sipath.tools.openroad.tcl import HELPERS
        script = HELPERS + """
set ::flow_corners {tt ss}
proc define_corners args {}
puts [::flow_corner_args {slow corner}]
rename define_corners {}
puts [::flow_corner_args {slow corner}]
set ::flow_corners {tt}
puts [llength [::flow_corner_args tt]]
"""
        out = subprocess.run(["tclsh"], input=script, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.splitlines(), ["-corner {slow corner}", "-scene {slow corner}", "0"])

    @unittest.skipUnless(shutil.which("tclsh"), "needs tclsh")
    def test_corners_over_scenes_report_the_corner_and_time_with_its_spef(self):
        """#170: OpenROAD 26Q3 has define_corners but no sta::cmd_corner; its corners are scenes. The SPEF is read
        with -corner only (a -name read is what the report sees, while timing at that corner ignores it), and the
        report selects the corner's scene, then gives the session its command scene back, error or not."""
        import subprocess
        from sipath.tools.openroad.tcl import HELPERS
        script = HELPERS + """
proc define_corners args {}
proc read_spef args {puts "read $args"}
proc set_scene c {puts "scene $c"}
namespace eval sta {}
proc sta::cmd_scene {} {return SCENE_tt}
proc sta::set_cmd_scene s {puts "restore $s"}
proc report_parasitic_annotation args {puts "report $args"; if {$::fail} {error broken}}
set ::fail 0
set ::flow_corners {tt ss}
::flow_read_spef ss slow.spef
::flow_report_annotation ss slow.rpt
set ::fail 1
catch {::flow_report_annotation ss bad.rpt}
set ::fail 0
set ::flow_corners {tt}
::flow_report_annotation tt only.rpt
"""
        out = subprocess.run(["tclsh"], input=script, capture_output=True, text=True, check=True)
        self.assertEqual(out.stderr, "")  # tclsh exits 0 on a script error read from stdin
        self.assertEqual(out.stdout.splitlines(), [
            "read -corner ss slow.spef", "scene ss", "report -report_unannotated > slow.rpt", "restore SCENE_tt",
            "scene ss", "report -report_unannotated > bad.rpt", "restore SCENE_tt",
            "report -report_unannotated > only.rpt", "restore SCENE_tt"])

    def test_annotation_asks_about_each_pin_once_and_many_in_one_call(self):
        """#662: a structured-ASIC fabric has ten thousand unannotated drivers, the same in every corner. One call
        to OpenROAD per pin and corner took 52 minutes; a pin's answer does not depend on the corner."""
        from sipath import signoff
        from sipath.tools.openroad.tcl import tcl_words
        kinds = {"u1/Y": "0 0", "u2/Y": "3 0", "pad/PAD": "1 1", "bus\\[0\\]_reg/Q": "0 0", "late/Y": "2 0"}
        kinds.update({f"spare{i}/Y": "0 0" for i in range(2 * signoff.NET_KIND_PINS)})
        asked = []

        class Session:
            def run(self, script):
                pass

            def value(self, script):
                command, pins = tcl_words(script)
                assert command == "::flow_pin_net_kinds", command
                asked.append(tcl_words(pins))
                return " ".join(kinds[p] for p in asked[-1])

        def report(pins):
            return "Found 9 unannotated drivers.\n" + "".join(f" {p}\n" for p in pins) \
                + "Found 1 partially unannotated drivers.\n half/Y\n"
        first = [p for p in kinds if p != "late/Y"]
        known = {}
        got = signoff._annotation(Session(), report(first), known)
        self.assertEqual(got["unannotated_loaded"], ["u2/Y"])
        self.assertEqual(got["unannotated_io_ring"], ["pad/PAD"])
        self.assertEqual(got["unannotated_dangling"], [p for p in first if p not in ("u2/Y", "pad/PAD")])
        self.assertEqual(got["partially_annotated"], ["half/Y"])
        self.assertEqual([len(a) for a in asked], [signoff.NET_KIND_PINS, signoff.NET_KIND_PINS, 4])
        self.assertEqual(sum(asked, []), first)
        # the next corner lists the same pins and one more: only that one is asked about
        again = signoff._annotation(Session(), report(first + ["late/Y"]), known)
        self.assertEqual(asked[3:], [["late/Y"]])
        self.assertEqual(again["unannotated_loaded"], ["u2/Y", "late/Y"])
        self.assertEqual(again["unannotated_dangling"], got["unannotated_dangling"])

    def test_an_answer_of_the_wrong_length_is_an_error(self):
        from sipath import signoff

        class Session:
            def run(self, script):
                pass

            def value(self, script):
                return "0 0 1"
        with self.assertRaisesRegex(ValueError, "3 values for 2 pins"):
            signoff._net_kinds(Session(), ["a/Y", "b/Y"], {})


class Layers(unittest.TestCase):
    """The layers (docs/modules.md): core knows no tool, tools know no step, nothing below flows imports a
    flow, and library code imports the moved modules from sipath.tools (not their compatibility aliases)."""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    CORE = {"corner_policy", "scheduler", "params", "scores", "registry", "config", "report", "recipes", "toolchain", "fingerprint",
            "verdict", "convergence", "precheck_inventory"}
    MODEL = {"design", "fields", "pdk", "netlist", "lef", "heatmap", "sdc", "decks", "density", "power_domains",
             "libpower", "crossings"}
    FLOWS = {"designfile", "tune", "tune_space", "tune_goals", "tune_stages", "tune_trial", "tune_workers", "mcp_server", "__main__", "",
             "experiments", "tradeoffs", "refine"}  # "": the package's __init__ (its public API)
    ALIASES = {"session", "tcl", "tclquote", "nativetools"}  # = sipath.tools.openroad.*, sipath.tools.native
    FORBIDDEN = {("synth", "signoff")}  # synthesis reaches its tools through sipath.tools

    def graph(self):
        import ast
        mods = {}
        for dp, dn, fn in os.walk(self.ROOT):
            dn[:] = [x for x in dn if x not in ("tests", "third_party", "examples", "templates", "__pycache__")]
            for f in fn:
                if f.endswith(".py"):
                    rel = os.path.relpath(os.path.join(dp, f), self.ROOT)[:-3].replace(os.sep, ".")
                    mods[rel.removesuffix("__init__").rstrip(".")] = os.path.join(dp, f)
        out = {}
        for name, path in mods.items():
            if name in self.ALIASES:
                continue
            pkg = name if path.endswith("__init__.py") else name.rpartition(".")[0]
            deps = set()
            with open(path) as fh:
                tree = ast.parse(fh.read())
            for n in ast.walk(tree):
                if isinstance(n, ast.ImportFrom) and n.level:
                    base = [x for x in pkg.split(".") if x]
                    base = base[:len(base) - (n.level - 1)] if n.level > 1 else base
                    m = ".".join(base + ([n.module] if n.module else []))
                    # from . import x: the module x (not the package's __init__)
                    cands = ([m] if n.module else []) + [f"{m}.{a.name}".lstrip(".") for a in n.names]
                elif isinstance(n, ast.ImportFrom) and (n.module or "").startswith("sipath"):
                    cands = [n.module[len("sipath."):] if n.module != "sipath" else ""]
                elif isinstance(n, ast.Import):
                    cands = [a.name[len("sipath."):] for a in n.names if a.name.startswith("sipath.")]
                else:
                    continue
                deps |= {c for c in cands if c in mods and c != name}
            out[name] = deps
        return out

    def layer(self, m):
        if m in self.CORE:
            return "core"
        if m in self.MODEL:
            return "model"
        if m == "tools" or m.startswith("tools."):
            return "tools"
        if m in self.FLOWS or m == "proposals":
            return "flows"
        if m in self.ALIASES:
            return "alias"
        return "steps"

    def test_import_rules(self):
        allowed = {"core": {"core", "model"}, "model": {"core", "model"}, "tools": {"core", "model", "tools"},
                   "steps": {"core", "model", "tools", "steps"}, "flows": {"core", "model", "tools", "steps", "flows"}}
        g = self.graph()
        self.assertIn("scheduler", g)
        self.assertIn("tools.openroad.checkpoint", g)
        bad = sorted(f"{m} ({self.layer(m)}) imports {d} ({self.layer(d)})" for m, deps in g.items() for d in deps
                     if self.layer(d) not in allowed[self.layer(m)] or (m, d) in self.FORBIDDEN)
        self.assertEqual(bad, [])

    def test_steps_talk_to_openroad_only_through_its_operations(self):
        """Phase 2: the step modules keep the stage logic; every Tcl command is in sipath.tools.openroad.ops. B3.4: so
        do the libraries eco, macroplace, congestion and minarea."""
        import ast
        bad = []
        sdir = os.path.join(self.ROOT, "steps")
        files = [os.path.join(sdir, f) for f in sorted(os.listdir(sdir)) if f.endswith(".py")]
        files += [os.path.join(self.ROOT, f"{m}.py") for m in ("eco", "macroplace", "congestion", "minarea")]
        for path in files:
            f = os.path.relpath(path, self.ROOT)
            with open(path) as fh:
                tree = ast.parse(fh.read())
            for n in ast.walk(tree):
                if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("run", "value")):
                    continue
                recv = n.func.value  # a session: s, session, or <anything>.session
                if (isinstance(recv, ast.Name) and recv.id in ("s", "session")) or \
                        (isinstance(recv, ast.Attribute) and recv.attr == "session"):
                    bad.append(f"{f}:{n.lineno}: .{n.func.attr}(...)")
        self.assertEqual(bad, [])

    def test_the_rules_catch_a_violation(self):
        g = self.graph()
        self.assertNotIn("eco", g["scheduler"])  # what this phase removed
        self.assertNotIn("designfile", g["harness"])
        self.assertEqual(self.layer("eco"), "steps")
        self.assertEqual(self.layer("tools.openroad.tcl"), "tools")
        self.assertEqual(self.layer("tcl"), "alias")


class IhpMarginControls(unittest.TestCase):
    def test_missing_geometry_missing_corner_and_changed_deck_result(self):
        from bench.ihp_margin import check, CORNERS
        d = {"scope": "top level", "by_rule": {"AFil.g": 1, "M2.j": 1}, "count": 2, "total_area_um2": 9805.95,
             "layers": {"Activ": dict(area_um2=3296.89, density=0.336213, min=0.35),
                        "Metal2": dict(area_um2=3420.69, density=0.348838, min=0.35)}}
        t = dict(drv_clean=True, corners={k: dict(wns=0.1, whs=0.05) for k in CORNERS})
        report = dict(density=d, timing=t, drc=dict(count=0), lvs=dict(match=True), antenna=dict(violations=0),
                      failure_ids=["density"], feol_fill={"shapes": {"1/22": 29}})
        report["pass"] = False
        self.assertEqual(check(report, 6)["Activ_pct"], "33.6213")
        with self.assertRaises(ValueError):
            check(report, 8)
        d["total_area_um2"] *= 100
        with self.assertRaisesRegex(ValueError, "units"):
            check(report, 6)
        t["corners"].pop("ss_nom")
        with self.assertRaisesRegex(ValueError, "corner"):
            check(report, 6)


class PdkFiles(unittest.TestCase):
    """PDK descriptions are data (sipath/pdks); the library code names no PDK layer or cell."""

    def test_inherited_resources_remember_the_defining_directory(self):
        from pathlib import Path
        from sipath.pdk import _with_base, read_file
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "base").mkdir()
            (root / "child").mkdir()
            base = root / "base/base.yml"
            base.write_text('signoff: {lvs_deck: "${here}/${scl}.lvs", fill_rules: "${here}/base.json"}')
            child = root / "child/child.yaml"
            child.write_text('extends: ../base/base.yml\nsignoff: {fill_rules: "${here}/child.json"}')
            data = _with_base(read_file(str(child)), str(child))
            self.assertEqual(data["signoff"], {"lvs_deck": str(base.parent / "${scl}.lvs"),
                                               "fill_rules": str(child.parent / "child.json")})

    def test_both_pdks_load(self):
        for name, site, tap, ties in (("sky130hd", "unithd", "sky130_fd_sc_hd__tapvpwrvgnd_1",
                                       [("sky130_fd_sc_hd__conb_1", "HI"), ("sky130_fd_sc_hd__conb_1", "LO")]),
                                      ("ihp-sg13g2-orfs", "CoreSite", "", [("sg13g2_tiehi", "L_HI"),
                                                                       ("sg13g2_tielo", "L_LO")])):
            p = load_pdk(name, platforms="/p")
            self.assertEqual((p.site, p.tap_cell, p.tie_cells()), (site, tap, ties))
            self.assertTrue(p.tech_lef.startswith("/p/"))
            self.assertIn(p.min_layer, p.layers)
            self.assertTrue(p.power_pins and p.pdn_defaults["straps"] and p.analog_defaults["ndr"])
            self.assertTrue(p.io_corner in p.io_lefs and all(f in p.io_lefs for f in p.io_fill))
        ihp = load_pdk("ihp-sg13g2-orfs", platforms="/p")
        self.assertEqual([c.name for c in ihp.corners], ["ss", "tt", "ff"])
        self.assertIn("place_tapcells", tcl.endcaps_and_taps(sky130hd("/p")))
        self.assertNotIn("place_", tcl.endcaps_and_taps(ihp))  # no endcap/tap cells in that library

    def test_optional_corner_variables(self):
        saved = os.environ.get("SIPATH_SKY130A")
        os.environ["SIPATH_SKY130A"] = "/nonexistent/sky130A"
        try:
            p = load_pdk("sky130hd", platforms="/p", sky130a=None)
        finally:
            if saved is None:
                os.environ.pop("SIPATH_SKY130A")
            else:
                os.environ["SIPATH_SKY130A"] = saved
        self.assertEqual(p.corners, [])  # only tt is left: single typical corner
        self.assertIn("left out: ss", p.corner_source)
        p = load_pdk("sky130hd", platforms="/p", sky130a="/x/sky130A")
        self.assertEqual([c.name for c in p.corners], ["ss", "tt", "ff"])
        self.assertTrue(p.corners[0].liberty.startswith("/x/sky130A/libs.ref/"))

    def test_library_code_names_no_pdk(self):
        here = os.path.join(os.path.dirname(__file__), "..")
        bad = []
        for f in sorted(os.listdir(here)):
            if f.endswith(".py"):
                with open(os.path.join(here, f)) as fh:
                    for k, line in enumerate(fh, 1):
                        if re.search(r"sky130|sg13g2|\bmet[1-5]\b|\bli1\b|\bMetal[1-5]\b", line, re.I):
                            bad.append(f"{f}:{k}: {line.strip()}")
        self.assertEqual(bad, [])


class VerificationScope(unittest.TestCase):
    def test_plugin_only_needs_no_physical_context(self):
        from sipath.verification_scope import record_scope
        summary = {"checks": ["custom_grid"], "required": ["custom_grid"]}
        self.assertEqual(record_scope(types.SimpleNamespace(pdk=None), summary, None, None, []), [])
        self.assertNotIn("verification_scope", summary)

    def test_independent_engines_disagree(self):
        from sipath.verification_scope import record_scope
        ctx = types.SimpleNamespace(params={"magic_drc_input": "def", "approved_abstracts": []},
                                    design=types.SimpleNamespace(top="top", pads=[], macros=[]),
                                    pdk=types.SimpleNamespace(signoff={"magic_rc": __file__}))
        summary = dict(checks=["drc", "magic_drc", "lvs", "lvs_netgen", "xor"],
                       required=["drc", "lvs_netgen"], gds={"file": __file__},
                       drc={"gds": __file__, "abstract_macros": ["u_mem"], "count": 0},
                       magic_drc={"count": 1}, lvs={"match": True, "blackboxed": {"u_mem": "ram"}},
                       lvs_netgen={"match": False, "report": "short.rpt"}, xor={"ignored_layers": ["1/4"]})
        self.assertEqual([f.split(":")[0] for f in record_scope(ctx, summary, "top.def", "top.v",
                         ["magic_drc: spacing", "lvs_netgen: short"])], ["drc", "lvs"])
        rows = summary["verification_scope"]
        self.assertEqual(rows["magic_drc"]["layout"], "top.def")
        self.assertTrue(rows["magic_drc"]["def_fill_excluded"])
        self.assertTrue(rows["drc"]["layout_digest"])
        self.assertTrue(rows["drc"]["failed"])
        self.assertEqual(rows["lvs"]["outcome"], "match")
        self.assertEqual(rows["lvs_netgen"]["outcome"], "mismatch")
        self.assertTrue(rows["lvs_netgen"]["required"])
        self.assertEqual(rows["xor"]["ignored_layers"], ["1/4"])
        ctx.params = {"approved_abstracts": ["u_mem"]}
        self.assertFalse(record_scope(ctx, summary, "top.def", "top.v", []))
        self.assertEqual(summary["verification_scope"]["magic_drc"]["format"], "gds")
        ctx.params["approved_abstracts"].append("u_mem")
        self.assertTrue(record_scope(ctx, summary, "top.def", "top.v", []))

    def test_independent_profile_and_missing_reference(self):
        from sipath import designfile, params
        from sipath.verification_scope import record_scope
        _, flow = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8_independent.yaml"))
        row = flow[-1]["variants"][0]
        self.assertTrue({"magic_drc", "lvs", "lvs_netgen", "xor", "setup", "hold", "annotation"} <= set(row["require"]))
        self.assertEqual(row["approved_abstracts"], [])
        self.assertTrue(params.reserved_signoff_name("verification_scope"))
        ctx = types.SimpleNamespace(params={}, design=types.SimpleNamespace(top="top", pads=[], macros=[]),
                                    pdk=types.SimpleNamespace(signoff={}))
        summary = dict(checks=["lvs"], required=["lvs"], lvs={"match": False, "reason": "missing subckt"})
        record_scope(ctx, summary, "chip.def", None, ["lvs: missing subckt"])
        self.assertEqual(summary["verification_scope"]["lvs"]["outcome"], "inconclusive")


class SignoffPdkDecks(unittest.TestCase):
    """Signoff runs each PDK's own decks as they are written: the DRC deck's thread variable, the PDK's
    LVS deck when there is no standard-cell one, the density deck's log in either PDK's format."""

    def ctx(self, signoff, d):
        return types.SimpleNamespace(pdk=types.SimpleNamespace(name="p", signoff=signoff), params={},
                                     drc_threads=6, job_threads=4, config=None, processes=None,
                                     design=types.SimpleNamespace(top="t", mode="macro"),
                                     path=lambda n: os.path.join(d, n))

    def test_the_drc_deck_gets_its_threads_under_its_own_variable(self):
        from unittest import mock
        from sipath import signoff
        seen = []
        with mock.patch.object(signoff, "_drc_run", lambda ctx, gds, opts, tag, top=None: seen.append(opts) or "r"), \
                mock.patch.object(signoff, "parse_lyrdb", return_value={"count": 0, "by_rule": {}}):
            signoff.drc(self.ctx({"drc_deck": "d", "drc_options": {"run_mode": "deep"}}, "/w"), "g.gds")
            signoff.drc(self.ctx({"drc_deck": "d", "drc_threads_var": "threads"}, "/w"), "g.gds")
            signoff.drc(self.ctx({"drc_deck": "d", "drc_threads_var": "threads",
                                  "drc_groups": [{"no_beol": True}, {"no_feol": True}]}, "/w"), "g.gds")
        self.assertEqual(seen[:2], [{"run_mode": "deep", "thr": 6}, {"threads": 6}])  # thr: open_pdks' decks
        self.assertEqual(seen[2:], [{"threads": 3, "no_beol": True}, {"threads": 3, "no_feol": True}])

    def test_without_a_standard_cell_deck_lvs_runs_the_pdk_deck_on_the_same_netlists(self):
        from unittest import mock
        from sipath import lvs_full, signoff
        prep = dict(gds="/w/t.gds", cdl="/w/t.cdl", bb={}, joins=(0, ""), abstract_shorts={}, info={"ties": 0})
        got = {"match": False, "report": "/w/lvs/t.full.lvsdb", "log": "/w/lvs/lvs_full.log", "errors": 2,
               "first_errors": ["net a"], "exit": 0, "seconds": 1.0}
        with mock.patch.object(signoff, "_runner", return_value="R"), \
                mock.patch.object(lvs_full, "run", return_value=got) as run:
            res = signoff.lvs_compare(self.ctx({"lvs_full_deck": "/pdk/deck.lvs", "lvs_threads": 8}, "/w"), prep)
            self.assertEqual(run.call_args.args, ("R", "/w/t.gds", "t", "/w/t.cdl", "/w/lvs", "/pdk/deck.lvs", 4,
                                                  None))
            self.assertEqual((res["match"], res["errors"], res["deck"], res["cdl"], res["ties"]),
                             (False, 2, "/pdk/deck.lvs", "/w/t.cdl", 0))
            with self.assertRaisesRegex(signoff.SignoffError, "no signoff.lvs_deck or signoff.lvs_full_deck"):
                signoff.lvs_compare(self.ctx({"lvs_threads": 8}, "/w"), prep)

    def test_the_density_log_gives_each_layer_s_density_in_either_format(self):
        from unittest import mock
        from sipath import signoff
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        open(os.path.join(d, "density.lyrdb"), "w").close()
        ihp = ("2026 : Metal2     Density % =  5.68%  [Min = 35.00%,  Max = 60.00%]\n"
               "2026 : TopMetal1  Density % =  0.00%  [Min = 25.00%,  Max = 70.00%]\n")
        for log, want in ((ihp, {"Metal2": 0.0568, "TopMetal1": 0.0}), ("met1_ca_density is 0.62\n", {"met1": 0.38})):
            with mock.patch.object(signoff, "run_tool", return_value=log), \
                    mock.patch.object(signoff, "parse_lyrdb", return_value={"count": 0, "by_rule": {}}):
                res = signoff.density(self.ctx({"density_deck": "dens.drc"}, d), "g.gds")
            self.assertEqual(res["metal_density"], want)

    def test_a_layout_without_area_has_no_density(self):
        """#779: both decks' logs of an empty layout, and sky130's of one with metal and no die boundary: no
        marker, and no density either."""
        from unittest import mock
        from sipath import signoff
        from sipath.density import no_area
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for log, layer, value in (
                ("li1_ca_density is NaN\nm1_ca_density is NaN\n", "li1", "NaN"),
                ("li1_ca_density is 1.0\nm1_ca_density is -Infinity\n", "m1", "-Infinity"),
                ("x : Total Area     = 0.00 um^2\nx : Activ      Density % =   NaN%  [Min = 35.00%,  Max = 55.00%]\n",
                 "Activ", "NaN")):
            self.assertEqual(no_area(log), (layer, value))
            with open(os.path.join(d, "density.lyrdb"), "w") as f:
                f.write("<report-database><items/></report-database>")
            with mock.patch.object(signoff, "run_tool", return_value=log), \
                    self.assertRaisesRegex(signoff.SignoffError, f"no area to measure.*{value} for {layer}.*g.gds is empty"):
                signoff.density(self.ctx({"density_deck": "dens.drc"}, d), "g.gds")
        for log in (self.IHP_DENSITY, self.SKY_DENSITY, "m1_ca_density is 1.0\n", ""):
            self.assertIsNone(no_area(log))

    # the density report of a gcd8 die on ihp-sg13g2, as the PDK's deck logged it (four of its ten layers)
    IHP_DENSITY = "".join(f"2026-12-22 08:54:26 +0000: Memory Usage (133064K) : {x}\n" for x in (
        "Total area of the design is 9805.952 um^2.", "Total Area     = 9805.95 um^2", "",
        "Activ      Area      = 3169.73 µm²", "Activ      Density % = 32.32%  [Min = 35.00%,  Max = 55.00%]", "",
        "GatPoly    Area      = 2176.04 µm²", "GatPoly    Density % = 22.19%  [Min = 15.00%]", "",
        "Metal3     Area      = 3528.65 µm²", "Metal3     Density % = 35.98%  [Min = 35.00%,  Max = 60.00%]", "",
        "LBE        Area      =  0.00 µm²", "LBE        Density % =  0.00%  [Max = 20.00%]"))
    # an OpenFrame wrapper on sky130A, as open_pdks' deck logged it (two of its six layers)
    SKY_DENSITY = ('"area" in: met_min_ca_density.lydrc:59\n    Elapsed: 0.010s\n'
                   "li1_ca_density is 0.9946934724694526\nm5_ca_density is 0.9698122853804078\n")

    def test_density_layers_from_the_ihp_log(self):
        from sipath.density import density_headroom, density_layers, density_outside
        total, layers = density_layers(self.IHP_DENSITY)
        self.assertEqual(total, 9805.95)
        self.assertEqual(layers, {
            "Activ": {"density": 0.323246, "min": 0.35, "max": 0.55, "area_um2": 3169.73, "missing_um2": 262.35},
            "GatPoly": {"density": 0.22191, "min": 0.15, "area_um2": 2176.04},
            "Metal3": {"density": 0.359848, "min": 0.35, "max": 0.6, "area_um2": 3528.65},
            "LBE": {"density": 0.0, "max": 0.2, "area_um2": 0.0}})
        self.assertEqual({k: density_headroom(v, total) for k, v in layers.items()}, {
            "Activ": (False, "262.4 um2 (2.68 points) short"),
            "GatPoly": (True, "705.1 um2 (7.19 points) above the minimum"),
            "Metal3": (True, "96.6 um2 (0.98 points) above the minimum"),
            "LBE": (True, "1961.2 um2 (20.00 points) below the maximum")})
        self.assertEqual(density_outside({"layers": layers, "total_area_um2": total}),
                         ["Activ 32.32%, minimum 35%, 262.4 um2 (2.68 points) short"])
        # a limit the deck logs wins over the PDK description's; one it leaves out is filled in
        _, both = density_layers(self.IHP_DENSITY, {"GatPoly": {"min": 0.5, "max": 0.9}})
        self.assertEqual((both["GatPoly"]["min"], both["GatPoly"]["max"]), (0.15, 0.9))

    def test_a_near_miss_is_measured_on_the_areas(self):
        from sipath.density import density_layers, density_outside
        log = ("Total Area     = {} um^2\nTopMetal1  Area      = {} µm²\n"
               "TopMetal1  Density % = {}%  [Min = 25.00%,  Max = 70.00%]\n")
        for args, key, want in (  # the die of #547; 5 um2 on a 100 mm2 die, 25.00% in the log; and too full
                ((12100, 3018.44, 24.95), ("missing_um2", 6.56), "24.95%, minimum 25%, 6.6 um2 (0.05 points) short"),
                ((1e8, 24999995, 25.0), ("missing_um2", 5.0), "25.00%, minimum 25%, 5.0 um2 (0.00 points) short"),
                ((12100, 8482.5, 70.1), ("excess_um2", 12.5), "70.10%, maximum 70%, 12.5 um2 (0.10 points) over")):
            total, layers = density_layers(log.format(*(f"{x:.2f}" for x in args)))
            self.assertEqual(layers["TopMetal1"][key[0]], key[1])
            self.assertEqual(density_outside({"layers": layers, "total_area_um2": total}), ["TopMetal1 " + want])

    def test_density_layers_from_the_sky130_log(self):
        from sipath.density import density_headroom, density_layers, density_outside
        total, layers = density_layers(self.SKY_DENSITY)  # no limits given: none invented, and no areas
        self.assertEqual((total, layers), (None, {"li1": {"density": 0.005306528}, "m5": {"density": 0.030187715}}))
        self.assertEqual([density_headroom(v) for v in layers.values()], [None, None])
        self.assertEqual(density_outside({"layers": layers}), [])
        limits = {"li1": {"max": 0.6}, "m5": {"max": 0.76}, "m1": {"max": 0.6}}
        _, layers = density_layers(self.SKY_DENSITY, limits)
        self.assertEqual([density_headroom(v) for v in layers.values()],
                         [(True, "59.47 points below the maximum"), (True, "72.98 points below the maximum")])
        self.assertNotIn("m1", layers)  # a limit without a measured density is not a result
        _, layers = density_layers("li1_ca_density is 0.382\n", limits)
        self.assertEqual(density_outside({"layers": layers}), ["li1 61.80%, maximum 60%, 1.80 points over"])

    def test_the_report_shows_each_layer_s_headroom(self):
        from sipath import report
        from sipath.density import density_layers
        total, layers = density_layers(self.IHP_DENSITY)
        top = {"scope": "top level", "total_area_um2": total, "layers": {**layers, "X": {"density": 0.5}}}
        md = "\n".join(report._density_section(top))
        for row in ("| Activ | 32.32% | 35% to 55% | **262.4 um2 (2.68 points) short** |",
                    "| GatPoly | 22.19% | at least 15% | 705.1 um2 (7.19 points) above the minimum |",
                    "| LBE | 0.00% | at most 20% | 1961.2 um2 (20.00 points) below the maximum |",
                    "| X | 50.00% | - | - |"):
            self.assertIn(row, md)
        self.assertNotIn("embedded", md)
        self.assertIn("reported only", "\n".join(report._density_section(
            {**top, "scope": "embedded macro: informational"})))
        for old in (None, {}, {"count": 0, "metal_density": {"Metal1": 0.4}}, {"pass": False, "reason": "no deck"}):
            self.assertEqual(report._density_section(old), [])  # reports from before the layers were kept

    def test_the_report_of_a_failed_signoff_shows_its_layers(self):
        """A failed signoff is not on the result's chain, and it is the one whose headroom matters."""
        from sipath import report
        from sipath.density import density_layers
        total, layers = density_layers(self.IHP_DENSITY)
        with tempfile.TemporaryDirectory() as d:
            def attempt(n, status, layers):
                path = os.path.join(d, f"signoff{n}.json")
                ok = status != "failed"
                _write_json(path, {"pass": ok, "checks": ["density"], "required": ["density"],
                                   "failures": [] if ok else ["density: 1 violations {'AFil.g': 1}"],
                                   "density": {"scope": "top level", "total_area_um2": total, "layers": layers}})
                return {"id": f"signoff.{n}", "step": "signoff", "index": n, "parent": None, "status": status,
                        "error": None if ok else "SignoffError: signoff failed", "metrics": {},
                        "params": {}, "outputs": {"signoff": path}}
            def md(selected, *attempts):
                g = {"design": {"name": "t"}, "pdk": "p", "attempts": list(attempts),
                     "steps": {"signoff": {"selected": selected}}}
                return report.markdown(d, report.collect(d, g))
            first = attempt(0, "failed", {"Old": {"density": 0.1}})
            text = md(None, first, attempt(1, "failed", layers))
            self.assertIn("## Layer density (signoff.1, failed)", text)
            self.assertIn("| Activ | 32.32% | 35% to 55% | **262.4 um2 (2.68 points) short** |", text)
            self.assertEqual(text.count("## Layer density"), 1)  # the latest failed one only
            text = md("signoff.1", first, attempt(1, "selected", layers))  # a signoff that stands is the one shown
            self.assertIn("## Layer density\n", text)
            self.assertNotIn("| Old |", text)
            os.unlink(first["outputs"]["signoff"])
            self.assertNotIn("Layer density", md(None, first))

    def test_density_limits_of_a_pdk_description_are_checked(self):
        from sipath.pdk import _density_limits
        _density_limits("p", None)
        _density_limits("p", {"m1": {"max": 0.6}, "m2": {"min": 0.3, "max": 0.6}})
        for bad in (0.6, {}, {"maximum": 0.6}, {"max": 60}, {"max": True}, {"max": "0.6"}, {"min": 0.7, "max": 0.6}):
            with self.assertRaisesRegex(ValueError, "PDK p: signoff.density_limits.m1"):
                _density_limits("p", {"m1": bad})


class FeolFill(unittest.TestCase):
    """Transistor-layer fill (IHP Activ, GatPoly): asked for by the fill step, run by signoff with the PDK's
    deck on the streamed GDS (OpenROAD's database has no transistor layers), around macros and pads."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.rules = os.path.join(self.d, "fill.json")
        with open(self.rules, "w") as f:
            json.dump({"layers": {"Metal1": {}}}, f)

    def fill_ctx(self, signoff, params):
        return types.SimpleNamespace(pdk=types.SimpleNamespace(name="p", signoff=signoff, layers=["Metal1"]),
                                     design=types.SimpleNamespace(max_route_layer="Metal1", is_core=False), params=params,
                                     session=None, outputs={}, metrics={}, path=lambda n: os.path.join(self.d, n))

    def test_the_fill_step_asks_for_it_when_the_pdk_has_the_deck(self):
        from unittest import mock
        from sipath.steps import finish
        with mock.patch.object(finish.finish_ops, "density_fill"), \
                mock.patch.object(finish.finish_ops, "fill_counts", return_value=["Metal1", "4"]):
            asked = self.fill_ctx({"fill_rules": self.rules, "feol_fill_deck": "feol.drc"}, {"area": [0, 0, 9, 9]})
            finish.fill(asked)
            off = self.fill_ctx({"fill_rules": self.rules, "feol_fill_deck": "feol.drc"}, {"feol": False})
            finish.fill(off)
            none = self.fill_ctx({"fill_rules": self.rules}, {})
            finish.fill(none)
        self.assertEqual(asked.outputs["feol_fill"], {"area": [0, 0, 9, 9]})  # the same area as the metal fill
        self.assertEqual(asked.outputs["fill"], {"Metal1": 4})
        self.assertNotIn("feol_fill", off.outputs)
        self.assertNotIn("feol_fill", none.outputs)
        from sipath import params
        self.assertTrue(params.resolve("fill", {})["feol"])

    def signoff_ctx(self, keepout=""):
        return types.SimpleNamespace(pdk=types.SimpleNamespace(name="p", signoff={"feol_fill_deck": "/pdk/feol.drc"}),
                                     design=types.SimpleNamespace(top="t"),
                                     session=types.SimpleNamespace(value=lambda tcl: keepout),
                                     path=lambda n: os.path.join(self.d, n))

    def test_signoff_runs_the_deck_on_the_gds_around_macros_and_pads(self):
        from unittest import mock
        from sipath import signoff
        from sipath.tools.openroad.ops import db as db_ops
        runs = []

        def deck(ctx, args, log):
            runs.append(args)
            with open(os.path.join(self.d, "feol_fill.gds"), "wb") as f:
                f.write(b"gds")
        ctx = self.signoff_ctx("10.0000 10.0000 40.0000 30.0000;0.0000 0.0000 5.0000 5.0000")
        runner = mock.Mock()
        with mock.patch.object(signoff, "run_tool", deck), mock.patch.object(signoff, "_runner", return_value=runner), \
                mock.patch.object(signoff, "add_gds", return_value={"1/22": 6, "5/22": 6}) as add, \
                mock.patch.object(db_ops, "dbu", return_value=1000), \
                mock.patch.object(db_ops, "die_box", return_value=(0, 0, 100000, 50000)):
            res = signoff.feol_fill(ctx, "/w/t.gds", {"area": None})
            area = signoff.feol_fill(self.signoff_ctx(), "/w/t.gds", {"area": [1, 2, 3, 4]})
        args = runs[0]
        self.assertEqual(args[:4], ["klayout", "-b", "-r", "/pdk/feol.drc"])
        self.assertIn("input=/w/t.gds", args)
        self.assertIn("topcell=t", args)
        self.assertIn("region=0.0000 0.0000 100.0000 50.0000", args)  # the die
        self.assertIn("exclude=10.0000 10.0000 40.0000 30.0000;0.0000 0.0000 5.0000 5.0000", args)
        self.assertIn("region=1.0000 2.0000 3.0000 4.0000", runs[1])  # the fill step's area
        self.assertIn("exclude=", runs[1])
        runner.mount.assert_called_with("/pdk/feol.drc")
        add.assert_called_with(mock.ANY, "/w/t.gds", os.path.join(self.d, "feol_fill.gds"))
        self.assertEqual((res["shapes"], res["excluded"], area["excluded"]), ({"1/22": 6, "5/22": 6}, 2, 0))
        # every GDS streamed after it gets the same fill; xor leaves its layers out
        self.assertEqual((ctx.feol_fill_gds, ctx.feol_fill_shapes), (res["gds"], {"1/22": 6, "5/22": 6}))

    def test_a_deck_that_writes_nothing_fails_signoff(self):
        from unittest import mock
        from sipath import signoff
        with mock.patch.object(signoff, "run_tool"), mock.patch.object(signoff, "_runner"):
            with self.assertRaisesRegex(signoff.SignoffError, "wrote no GDS"):
                signoff.feol_fill(self.signoff_ctx(), "/w/t.gds", {"area": [0, 0, 1, 1]})

    def test_only_a_fill_step_in_the_chain_asks_for_it(self):
        from sipath import signoff

        def chain(outputs):
            def ancestor_output(k):
                if k not in outputs:
                    raise KeyError(k)
                return outputs[k]
            return types.SimpleNamespace(ancestor_output=ancestor_output)
        self.assertEqual(signoff.feol_fill_request(chain({"feol_fill": {"area": None}})), {"area": None})
        self.assertIsNone(signoff.feol_fill_request(chain({"fill": {"Metal1": 3}})))

    def test_the_keepout_query_lists_blocks_and_pads_in_microns(self):
        from sipath import signoff
        tcl = signoff.FEOL_KEEPOUT_TCL
        self.assertIn("isBlock", tcl)
        self.assertIn("PAD*", tcl)
        self.assertTrue(tcl.rstrip().endswith("join $__o {;}"))


@unittest.skipUnless(IHP, "no IHP-Open-PDK ihp-sg13g2 tree ($PDK_ROOT or ~/.ciel)")
class IhpFidelity(unittest.TestCase):
    """ihp-sg13g2 from IHP-Open-PDK: its views, its three corners, the PDK's own signoff decks, the
    release pinned in toolchain.json; the ORFS platform copy stays as ihp-sg13g2-orfs."""

    def test_views_corners_and_signoff_decks_come_from_the_pinned_tree(self):
        from sipath.toolchain import pdk_status
        p = load_pdk("ihp-sg13g2")
        tree = os.path.realpath(p.release["tree"])
        self.assertEqual(p.trees(), [tree])
        own = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "pdks"))  # SiPath's fill rules
        self.assertTrue(all(os.path.isfile(f) and os.path.realpath(f).startswith((tree + os.sep, own + os.sep))
                            for f in p.files()))
        self.assertTrue(all(os.path.realpath(f).startswith(tree + os.sep) for f in (p.tech_lef, p.liberty)))
        self.assertEqual([c.name for c in p.corners], ["tt_nom", "ss_nom", "ff_nom"])
        self.assertEqual(p.typical().name, "tt_nom")
        c = {x.name: x for x in p.corners}
        self.assertTrue(c["ss_nom"].liberty.endswith("slow_1p08V_125C.lib") and c["ff_nom"].liberty.endswith(
            "fast_1p32V_m40C.lib"))
        so = p.signoff
        for k in ("drc_deck", "density_deck", "lvs_full_deck", "magic_rc", "netgen_setup", "klayout_tech",
                  "feol_fill_deck"):
            self.assertTrue(os.path.isfile(so[k]), k)
        self.assertIn(so["feol_fill_deck"], p.files())  # mounted for KLayout
        self.assertNotIn("lvs_deck", so)  # the lvs check runs the PDK's deck (lvs_full_deck)
        self.assertEqual(so["drc_threads_var"], "threads")
        st = pdk_status(p)
        self.assertTrue(st["match"], st)
        self.assertEqual(st["missing_libraries"], [])
        self.assertTrue(p.excluded("sg13g2_sighold") and not p.excluded("sg13g2_buf_4"))  # pnr_exclude.cells
        self.assertEqual(p.constraints["max_fanout"], 10)
        orfs = load_pdk("ihp-sg13g2-orfs", platforms="/p")
        self.assertEqual((orfs.name, orfs.signoff), ("ihp-sg13g2-orfs", {}))


@unittest.skipUnless(SKY130A, "no open_pdks sky130A tree ($PDK_ROOT or ~/.ciel)")
class Sky130Fidelity(unittest.TestCase):
    """sky130A from open_pdks: 9 corners, per-corner RC from the tech LEFs,
    tracks.info, the PDK's design rules and reference settings."""

    @classmethod
    def setUpClass(cls):
        cls.p = load_pdk("sky130A", platforms="/p")

    def test_density_limits_are_the_density_deck_s(self):
        """The deck logs no limits, so the description repeats them: a PDK whose deck changes them fails here."""
        import html
        with open(self.p.signoff["density_deck"]) as f:
            rules = re.findall(r"if (\w+)_ca_density < ([\d.]+)", html.unescape(f.read()))
        self.assertEqual({k: {"max": round(1 - float(v), 6)} for k, v in rules}, self.p.signoff["density_limits"])
        self.assertEqual(load_pdk("sky130B", platforms="/p").signoff["density_limits"],
                         self.p.signoff["density_limits"])

    def test_views_and_corners(self):
        p = self.p
        self.assertTrue(p.tech_lef.endswith("sky130_fd_sc_hd__nom.tlef") and os.path.isfile(p.tech_lef))
        self.assertEqual([os.path.basename(f) for f in p.cell_lefs], ["sky130_fd_sc_hd.lef", "sky130_ef_sc_hd.lef"])
        self.assertEqual([c.name for c in p.corners],
                         ["tt_nom", "tt_min", "tt_max", "ss_nom", "ss_min", "ss_max", "ff_nom", "ff_min", "ff_max"])
        self.assertEqual(p.typical().name, "tt_nom")
        c = {x.name: x for x in p.corners}
        self.assertTrue(c["ss_max"].liberty.endswith("ss_100C_1v60.lib"))
        self.assertTrue(c["ff_min"].rcx_rules.endswith("min.calibre"))
        self.assertEqual((c["ss_max"].process, c["ss_max"].rc), ("ss", "max"))
        self.assertTrue(all(os.path.isfile(f) for f in p.files()))
        self.assertIn("make_tracks met5 -x_offset 1.70 -x_pitch 3.40", p.tracks_script)
        self.assertEqual(p.clock_min_layer, "met3")
        self.assertEqual(p.tap_distance, 13.0)
        self.assertEqual(p.constraints["max_transition"], 0.75)
        b = load_pdk("sky130B", platforms="/p")
        self.assertIn("/sky130B/", b.tech_lef)
        self.assertEqual(len(b.corners), 9)
        # the release ships no Calibre RCX rules for sky130B: the PDK config's spef_extractor set
        self.assertTrue(b.rcx_rules.endswith("rules.openrcx.sky130B.nom.spef_extractor"))
        self.assertTrue({x.name: x for x in b.corners}["ff_min"].rcx_rules.endswith("sky130B.min.spef_extractor"))
        self.assertTrue(all(os.path.isfile(f) for f in b.files()))
        self.assertTrue(self.p.rcx_rules.endswith("rules.openrcx.sky130A.nom.calibre"))

    def test_rc_scaled_per_corner_from_tech_lefs(self):
        import re as _re
        c = {x.name: x for x in self.p.corners}

        def val(script, kind, name, flag):
            m = _re.search(rf"set_layer_rc {kind} {name} .*{flag} (\S+)", script)
            return float(m.group(1))
        nom = self.p.rc_script
        self.assertIsNone(c["tt_nom"].rc_script)  # the nominal table itself
        # met2 sheet resistance 0.125 (nom), 0.145 (max), 0.105 (min) ohm/sq in the tech LEFs
        self.assertAlmostEqual(val(c["ss_max"].rc_script, "-layer", "met2", "-resistance") /
                               val(nom, "-layer", "met2", "-resistance"), 0.145 / 0.125, places=4)
        self.assertAlmostEqual(val(c["ff_min"].rc_script, "-layer", "met2", "-resistance") /
                               val(nom, "-layer", "met2", "-resistance"), 0.105 / 0.125, places=4)
        # via2 cut resistance 3.41 (nom) -> 8.0 (max)
        self.assertAlmostEqual(val(c["tt_max"].rc_script, "-via", "via2", "-resistance") /
                               val(nom, "-via", "via2", "-resistance"), 8.0 / 3.41, places=3)
        self.assertEqual(val(c["ss_max"].rc_script, "-layer", "met2", "-capacitance"),
                         val(nom, "-layer", "met2", "-capacitance"))  # same capacitance in all three
        t = tcl.rc_setup(self.p)  # in-flow sessions: the corners the flow repairs against
        self.assertEqual(t.count("set_layer_rc -layer met2"), 3)
        self.assertIn("-corner ss_max", t)
        self.assertEqual(tcl.rc_setup(self.p, None, self.p.signoff_corners()).count("set_layer_rc -layer met2"), 9)

    def test_pad_liberty_per_process(self):
        from sipath import designfile
        d, _ = designfile.load(os.path.join(os.path.dirname(designs.__file__), "mcu8.yaml"))
        p = self.p
        names = {c: [os.path.basename(f) for f in tcl.corner_libs(p, d, c) if "gpiov2" in f]
                 for c in ("tt_nom", "ss_max", "ff_min")}
        self.assertEqual(names, {"tt_nom": ["sky130_ef_io__gpiov2_pad_wrapped_tt_tt_025C_1v80_3v30.lib"],
                                 "ss_max": ["sky130_ef_io__gpiov2_pad_wrapped_ss_ss_100C_1v60_3v00.lib"],
                                 "ff_min": ["sky130_ef_io__gpiov2_pad_wrapped_ff_ff_n40C_1v95_5v50.lib"]})
        self.assertTrue(all(os.path.isfile(f) for by in p.io_libs.values() for f in by.values()))
        self.assertTrue(set(p.io_libs["sky130_ef_io__gpiov2_pad_wrapped"].values()) <= set(p.files()))  # mounted
        with open(d.extra_libs[0]) as fh:  # the black-box Liberty no longer models the pad
            self.assertNotIn("gpiov2", fh.read())

    def test_flow_repairs_on_three_corners_signoff_checks_nine(self):
        self.assertEqual([c.name for c in self.p.analysis_corners()], ["tt_nom", "ss_max", "ff_min"])
        self.assertEqual(len(self.p.signoff_corners()), 9)
        self.assertEqual(len(tcl.spef_paths(self.p, "/x/d.spef")), 9)  # extraction serves every corner
        r = tcl.rcx(self.p, "/x/d.spef")
        self.assertEqual(r.count("extract_parasitics"), 3)  # one per RCX rule file (min, nom, max)
        self.assertEqual(r.count("::flow_read_spef"), 3)  # into the session's three corners
        load = "\n".join(tcl._read_libs(self.p, Design("x", "x", "a.v", "a.sdc", "macro", floorplan_def="f.def")
                                         .resolve(self.p)))
        self.assertTrue(load.startswith("::flow_load_corners {tt_nom {"), load[:80])
        self.assertTrue(load.endswith("} tt_nom"))
        self.assertIn("ss_max {", load)
        self.assertNotIn("define_corners", load)  # the helper picks scenes (26Q4) or corners (26Q3)

    def test_constraints_extraction_and_layers(self):
        d = Design("x", "x", "a.v", "a.sdc", "macro", floorplan_def="f.def").resolve(self.p)
        t = "\n".join(tcl.constraints_setup(self.p, d))
        for s in ("set_max_transition 0.75", "set_max_fanout 10", "set_max_capacitance 0.2",
                  "-lib_cell sky130_fd_sc_hd__inv_2 -pin Y", "set_load 0.033442"):
            self.assertIn(s, t)
        die = Design("x", "x", "a.v", "a.sdc", "die", die=(0, 0, 10, 10)).resolve(self.p)
        t = "\n".join(tcl.constraints_setup(self.p, die))
        self.assertIn("set_max_transition 0.75", t)
        self.assertNotIn("set_driving_cell", t)  # bond pads are driven from the board
        self.assertNotIn("set_load", t)
        paths = tcl.spef_paths(self.p, "/w/x.spef")
        self.assertEqual(paths["tt_nom"], "/w/x.spef")
        self.assertEqual({paths["ss_max"], paths["ff_max"], paths["tt_max"]}, {"/w/x_max.spef"})
        self.assertEqual(len(set(paths.values())), 3)
        r = tcl.rcx(self.p, "/w/x.spef")
        self.assertEqual(r.count("extract_parasitics"), 3)
        self.assertEqual(r.count("::flow_read_spef "), 3)  # the session's corners; SPEFs written for all nine
        self.assertIn("set_routing_layers -signal met1-met4 -clock met3-met4", tcl.routing_layers(d, self.p))
        self.assertIn("set_wire_rc -clock -layer met4", tcl.rc_setup(self.p, d))  # met5 clamped for a macro
        self.assertEqual(tcl.margins(self.p, "hold_place"), " -setup_margin 0.025 -hold_margin 0.1")
        self.assertEqual([s.layer for s in d.pdn.straps], ["met4"])  # embedded: reference met4 straps only
        core = Design("y", "y", "a.v", "a.sdc", "die", die=(0, 0, 10, 10), is_core=True).resolve(self.p)
        self.assertEqual([(s.layer, s.pitch) for s in core.pdn.straps], [("met4", 153.6), ("met5", 153.18)])


class Exclusions(unittest.TestCase):
    """Cells with known layout problems (the PDK's drc_exclude lists) are never used."""

    @unittest.skipUnless(SKY130A, "no open_pdks sky130A tree")
    def test_lists_loaded_and_enforced(self):
        from sipath.eco import check_ops
        hd, hs = load_pdk("sky130A", platforms="/p"), load_pdk("sky130A_hs", platforms="/p")
        self.assertEqual((len(hd.exclude), len(hs.exclude)), (60, 51))  # hd: + 7 cells the LVS deck cannot pair
        self.assertIn("sky130_fd_sc_hd__buf_16", hd.exclude)
        self.assertIn("sky130_fd_sc_hs__mux4_4", hs.exclude)
        self.assertTrue(hd.exclude_sources[0].endswith("sky130_fd_sc_hd/drc_exclude.cells"))
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        v = os.path.join(d, "t.v")
        with open(v, "w") as fh:
            fh.write("module t (a, y); input a; output y; sky130_fd_sc_hd__buf_16 u1 (.A(a), .X(y)); endmodule\n")
        des = Design("t", "t", v, v, "macro", floorplan_def=v)
        with self.assertRaises(MissingInput) as cm:
            des.validate(hd, check_pdk_files=False)
        self.assertIn("buf_16", str(cm.exception))
        des.allow_excluded = ["sky130_fd_sc_hd__buf_16"]  # an explicit waiver
        des.validate(hd, check_pdk_files=False)
        with self.assertRaises(ValueError):
            check_ops([{"op": "resize", "inst": "u1", "master": "sky130_fd_sc_hd__xor3_1"}], hd, Design("x", "x", v, v,
                                                                                                         "macro"))
        des2 = Design("x", "x", v, v, "macro", dont_use=["*__buf_8"])
        with self.assertRaises(ValueError):
            check_ops([{"op": "resize", "inst": "u1", "master": "sky130_fd_sc_hd__buf_8"}], hd, des2)
        self.assertIn("set_dont_use $lc", tcl._timing_setup(hd, des2))

    def test_special_cells_cannot_be_excluded(self):
        from sipath.pdk import from_dict, read_file, resolve_spec
        data = read_file(resolve_spec("sky130hd"))
        data["cells"]["exclude"] = list(data["cells"]["exclude"]) + [data["cells"]["tap"]]
        with self.assertRaises(ValueError):
            from_dict(data, {"platforms": "/p", "here": "/x"})


class TypedConfig(unittest.TestCase):
    """Declared step parameters and design-file keys (no OpenROAD)."""

    def test_param_checks(self):
        from sipath import params
        params.check("place", {"density": 0.6, "seed": 3})
        params.check("extract", {"fail_on_violation": True})  # read by extract; was undeclared before
        for step, v, msg in [("place", {"density": "0.6"}, "expected float"),
                             ("place", {"density": 2.0}, "above the maximum"),
                             ("place", {"seed": True}, "got a bool"),
                             ("place", {"desnity": 0.6}, "unknown parameter"),
                             ("macros", {"method": "annealing"}, "not one of"),
                             ("signoff", {"checks": ["drc", "nosuch"]}, "'nosuch' is not one of"),
                             ("signoff", {"checks": "drc"}, r"expected list\[str\]"),
                             ("nosuch", {}, "unknown step")]:
            with self.assertRaisesRegex(ValueError, msg):
                params.check(step, v)

    def test_resolution_order(self):
        from sipath import params
        pdk = types.SimpleNamespace(step_defaults={"place": {"density": 0.5, "seed": 1}})
        design = types.SimpleNamespace(step_defaults={"place": {"density": 0.45}})
        r = params.resolve("place", {"seed": 7}, pdk, design)
        self.assertEqual((r["seed"], r["density"], r["congestion_check"]), (7, 0.45, True))
        self.assertEqual(params.resolve("place", {}, pdk, None)["density"], 0.5)
        self.assertEqual(params.resolve("place", {})["density"], 0.55)
        # the built-in checks, then every registered one (an installed plugin's too: #160)
        from sipath import registry
        builtin = list(params.SIGNOFF_CHECKS)
        self.assertEqual(params.resolve("signoff", {})["checks"], builtin + list(registry.CHECKS))
        self.assertEqual(params.resolve("custom_fn", {"x": 1}), {"x": 1})  # undeclared: passed through
        with self.assertRaisesRegex(ValueError, "design file step_defaults: place.density"):
            params.check_defaults("design file", {"place": {"density": "dense"}})

    def test_a_registered_check_joins_the_signoff_defaults(self):
        """#160: a plugin's signoff check runs by default after the built-in ones."""
        from sipath import params, registry
        before = dict(registry.CHECKS)
        self.addCleanup(lambda: (registry.CHECKS.clear(), registry.CHECKS.update(before),
                                 registry._refresh_signoff_params()))
        registry.register_check("t160_check", lambda ctx, summary: {"pass": True}, required=True)
        r = params.resolve("signoff", {})
        self.assertEqual(r["checks"], list(params.SIGNOFF_CHECKS) + list(before) + ["t160_check"])
        self.assertIn("t160_check", r["require"])

    def test_check_policy_belongs_to_the_registered_name(self):
        from sipath import params, registry
        def shared(ctx, summary):
            return {"pass": False}
        before = dict(registry.CHECKS)
        self.addCleanup(lambda: (registry.CHECKS.clear(), registry.CHECKS.update(before),
                                 registry._refresh_signoff_params()))
        for order in (("mandatory", "diagnostic"), ("diagnostic", "mandatory")):
            for name in order:
                self.assertIs(registry.register_check(name, shared, required=name == "mandatory", replace=True), shared)
            self.assertFalse(hasattr(shared, "required"))
            default = params.resolve("signoff", {})["require"]
            self.assertIn("mandatory", default)
            self.assertNotIn("diagnostic", default)
            self.assertEqual(params.resolve("signoff", {"require": ["diagnostic"]})["require"], ["diagnostic"])
            self.assertEqual(registry.CHECKS["mandatory"](None, {}), {"pass": False})
        registry.register_check("diagnostic", shared, required=True, replace=True)
        self.assertTrue({"mandatory", "diagnostic"} <= set(params.resolve("signoff", {})["require"]))

    def test_declarations_cover_steps_and_dataclasses(self):
        import dataclasses
        from sipath import params, schema, steps
        from sipath.config import Config
        from sipath.design import Datapath, Group, Pad, PdnSpec, Strap
        from sipath.padplan import PadRules
        self.assertEqual(set(steps.STEPS), set(params.DECLARED) - {"eco"})
        pairs = [(Design, schema.DESIGN), (Macro, schema.MACRO), (Pad, schema.PAD), (Group, schema.GROUP),
                 (Datapath, schema.DATAPATH), (PdnSpec, schema.PDN), (Strap, schema.STRAP),
                 (PadRules, schema.PAD_RULES), (Config, schema.CONFIG)]
        for cls, spec in pairs:
            fields = {f.name for f in dataclasses.fields(cls)}
            self.assertEqual(fields - set(spec) - schema.INTERNAL, set(), f"{cls.__name__} fields without a declaration")
            self.assertEqual(set(spec) - fields - schema.FILE_ONLY, set(), f"{cls.__name__}: declared, no field")

    def test_design_file_errors_name_the_key(self):
        from sipath import schema
        ok = {"name": "t", "top": "t", "mode": "die", "pdk": "sky130A", "netlist": "n.v", "sdc": "s.sdc"}
        schema.validate(ok)
        bad = dict(ok, mode="chip", core_margin="10", macros=[{"inst": "u", "lef": "u.lef", "halo": "5",
                                                                "colour": "red"}],
                   pdn={"straps": [{"layer": "met4", "width": 1.6}]}, keepouts=[[0, 0, 1]])
        bad.pop("sdc")
        with self.assertRaises(ValueError) as cm:
            schema.validate(bad)
        msg = str(cm.exception)
        for part in ("mode: 'chip' is not one of", "core_margin: expected number", "macros[0].halo: expected number",
                     "macros[0].colour: unknown key", "pdn.straps[0].pitch: required", "keepouts[0]: expected box",
                     "sdc: required"):
            self.assertIn(part, msg)

    def test_json_schema_and_reference_are_current(self):
        from sipath import reference, schema
        js = schema.json_schema()
        self.assertEqual(set(js["properties"]), set(schema.DESIGN))
        self.assertIn("inst", js["properties"]["macros"]["items"]["required"])
        doc = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                           "docs", "reference.md")
        with open(doc) as f:
            self.assertEqual(f.read(), reference.text(), "docs/reference.md is stale: run python3 -m sipath docs")

    def test_mcp_describe_step(self):
        from sipath.mcp_server import Server
        r = Server().call("describe_step", {"step": "route_digital"})
        props = r["route_digital"]["properties"]
        self.assertEqual((props["iters"]["type"], props["iters"]["default"], props["iters"]["minimum"]),
                         ("integer", 64, 1))
        self.assertFalse(r["route_digital"]["additionalProperties"])


class SynthUnits(unittest.TestCase):
    """Synthesis scripts, RTL design rules and the tool-step plumbing (no tools run)."""

    def gcd8(self):
        from sipath import designfile
        d, steps = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        return d, steps

    def test_scripts(self):
        from sipath import synth
        d, _ = self.gcd8()
        pdk = sky130hd("/p")
        d.resolve(pdk)
        self.assertEqual(synth.clock_period_ps(d.sdc), 10000.0)
        lint = synth.lint_script(pdk, d)
        self.assertIn("read_verilog -sv -noautowire", lint)
        self.assertIn("check -assert", lint)
        self.assertLess(lint.index("check -assert"), lint.index("flatten"))  # loops through modules: after it (#777)
        sc = synth.synth_script(pdk, d, "/o/gcd8.synth.v", "/o/r.abc", constr="/o/abc.constr")
        self.assertIn("synth -top gcd8 -flatten -noabc", sc)
        self.assertIn("-constr /o/abc.constr -script /o/r.abc", sc)  # recipe file, boundary model
        self.assertIn("rename -wire -suffix _reg t:$_DFF*", sc)  # register names kept
        self.assertNotIn(" -D ", sc)  # the delay target lives in the recipe file
        for cell in ("sky130_fd_sc_hd__lpflow_*", "sky130_fd_sc_hd__mux4_4"):  # dont_use, PDK exclusion
            self.assertIn(f"-dont_use {cell}", sc)
        self.assertIn("hilomap -singleton -hicell sky130_fd_sc_hd__conb_1 HI -locell sky130_fd_sc_hd__conb_1 LO", sc)
        self.assertIn("insbuf -buf sky130_fd_sc_hd__buf_2 A X", sc)

    def test_rtl_design_rules(self):
        from sipath import designfile, schema
        d, steps = self.gcd8()
        self.assertEqual([x["step"] for x in steps][:2], ["synth", "floorplan"])
        self.assertIsNone(d.netlist)
        self.assertEqual(designfile.default_flow(d)[0], {"step": "synth"})
        # the reference flow ends in signoff on a PDK with signoff decks (sky130A), as gcd8.yaml spells it out;
        # the PDK is given, so the chain does not depend on a PDK tree being installed here
        from types import SimpleNamespace
        decks = SimpleNamespace(signoff={"fill_rules": "fill.drc", "drc": "drc.lydrc"})
        self.assertEqual([s["step"] for s in designfile.default_flow(d, decks)], [s["step"] for s in steps])
        self.assertEqual([s["step"] for s in designfile.default_flow(d, decks)][-3:], ["fill", "extract", "signoff"])
        self.assertEqual([s["step"] for s in designfile.default_flow(d, SimpleNamespace(signoff={}))][-2:],
                         ["route_repair", "extract"])  # without signoff decks it ends at extraction
        with self.assertRaisesRegex(ValueError, "netlist or rtl: one is required"):
            schema.validate({"name": "t", "top": "t", "mode": "macro", "pdk": "sky130A", "sdc": "s.sdc"})
        bad = Design(name="t", top="t", netlist=None, sdc=d.sdc, mode="macro")
        with self.assertRaisesRegex(MissingInput, "needs netlist .* or rtl"):
            bad.validate(check_pdk_files=False)
        with self.assertRaisesRegex(MissingInput, "macro mode needs floorplan_def, die or core_utilization"):
            bad.validate(check_pdk_files=False)

    def test_tool_step_feeds_the_next_step(self):
        with tempfile.TemporaryDirectory() as td:
            d = Design("fake", "fake", None, "x.sdc", "macro", rtl=["x.v"], core_utilization=0.5)

            def tool(ctx):
                out = ctx.path("fake.synth.v")
                with open(out, "w") as f:
                    f.write("module fake(); endmodule\n")
                ctx.metrics["synth_area_um2"] = 12.5
                ctx.outputs["checkpoint"] = out
            tool.tool = True
            made = []

            def fac(w):
                s = demo.fake_factory()(w)
                made.append(s)
                return s
            f = Flow(d, sky130hd("/p"), td, fac, validate_inputs=False)
            a = f.step("synth", tool)
            self.assertEqual((a.selected.kind, made), ("tool", []))  # no OpenROAD process for a tool step
            self.assertTrue(a.selected.checkpoint.endswith("fake.synth.v"))
            b = f.step("floorplan", demo.fake_step(), parent=a.selected, score="setup_wns")
            scripts = "\n".join(made[0].scripts)
            self.assertRegex(scripts, r"read_verilog [^\n]*/\.load-[^/\n]+/fake\.synth\.v")
            self.assertNotIn(f"read_verilog {a.selected.checkpoint}", scripts)
            self.assertIs(b.selected.parent, a.selected)

            def broken(ctx):  # writes nothing: a failed attempt, not an empty netlist
                ctx.outputs["checkpoint"] = ctx.path("missing.v")
            broken.tool = True
            with self.assertRaises(StepFailed):
                f.step("synth2", broken)


CLOCKS_OK = {"domains": ["clk rise"], "flops": 1, "by_name": 1}


class RtlEquivalence(unittest.TestCase):
    """The synth step's RTL-vs-netlist check (script and reset choice; the SAT
    run itself is in the live RTL test)."""

    def test_macros_are_cut_at_the_same_boundary(self):
        """#14: a design with macros is checked at their boundary instead of skipped. Both sides read the
        macros' Liberty as black boxes and cut at their instances (expose -evert); the instances must be the
        same, by name and type; a pin the cut cannot take (an inout) gives an inconclusive result."""
        from sipath import synth
        td = tempfile.mkdtemp()
        self.addCleanup(_rmtree, td)
        lib, bb = os.path.join(td, "m.lib"), os.path.join(td, "bb.v")
        with open(lib, "w") as fh:
            fh.write('library (m) {\n  cell ("sram_a") {\n  }\n  /* cell(fake) { */ cell /* crossing tokens */ (sram_b) {} }\n')
        with open(bb, "w") as fh:
            fh.write("module dac (input [7:0] d, inout out);\nendmodule\n")
        d = Design("t", "t", None, "s.sdc", "macro", rtl=["/r/t.v"], rtl_blackboxes=[bb])
        self.assertEqual(synth.macro_cells(d, [lib, lib]), ["dac", "sram_a", "sram_b"])
        self.assertEqual(synth._cut_macros(["sram_a", "dac"]), ["expose -evert -sep __ t:sram_a t:dac"])
        self.assertEqual(synth._cut_macros([]), [])
        self.assertEqual(synth._macro_libs([lib, lib]), [f"read_liberty -lib {lib}"])
        pdk = load_pdk("sky130A") if SKY130A else None
        if pdk is not None:
            from unittest import mock
            with mock.patch.object(synth, "_libs", lambda *a: ("/s.lib", [lib])):
                for script in (synth.equiv_script(pdk, d, "/n/t.v", "/w/m.il", "/w/m.json"),
                               synth.induct_script(pdk, d, "/n/t.v")):
                    lines = script.splitlines()
                    cut = [i for i, ln in enumerate(lines) if ln.startswith("expose -evert")]
                    self.assertEqual(len(cut), 2)  # the RTL and the netlist, each after flattening
                    self.assertEqual(lines.count(f"read_liberty -lib {lib}"), 2)
                    self.assertLess(lines.index("rename t gold"), lines.index("rename t gate"))
                    self.assertLess(cut[0], lines.index("rename t gold"))
                    self.assertLess(lines.index("rename t gold"), cut[1])
                    self.assertLess(cut[1], lines.index("rename t gate"))
        def interface(cell, pins):
            return {"type": cell, "pins": {p: (d, 1, 1) for p, d in pins.items()}, "parameters": {}, "defaults": {}}
        directions = {"clk": "input", "addr": "input", "dout": "output"}
        ram = interface("sram_a", directions)
        self.assertEqual(synth.compare_macros({}, {}), {})
        self.assertEqual(synth.compare_macros({"u0": ram, "u1": ram}, {"u0": ram, "u1": ram}), {"instances": 2, "pins": 6})
        with self.assertRaisesRegex(RuntimeError, "macro instance u1 is only in the RTL"):
            synth.compare_macros({"u0": ram, "u1": ram}, {"u0": ram})
        with self.assertRaisesRegex(RuntimeError, "u0 is a sram_a in the RTL and a sram_b in the netlist"):
            synth.compare_macros({"u0": ram}, {"u0": dict(ram, type="sram_b")})
        dac = interface("dac", {"d": "input", "out": "inout"})
        r = synth.compare_macros({"x": dac}, {"x": interface("dac", {"d": "input", "out": "output"})})
        self.assertIn("x.out, RTL inout, netlist output", r["result"])
        module = {"cells": {"u0": {"type": "sram_a", "port_directions": directions,
                                   "connections": {p: [i] for i, p in enumerate(directions)}}, "g": {"type": "$and"}}}
        self.assertEqual(synth.macro_instances(module, {"sram_a"}, {}), {"u0": ram})
        self.assertEqual(synth._macro_separator({"u0": ram}, {"u0__addr"}), "__sipath1__")
        with self.assertRaisesRegex(RuntimeError, "effective parameters"):
            synth.compare_macros({"u0": dict(ram, parameters={"MODE": "1"})},
                                 {"u0": dict(ram, defaults={"MODE": "0"})})

    def test_flop_clocks_are_compared_with_the_rtls(self):
        """#137: the SAT checks step every flop at once, so a netlist flop on another clock or edge passed them.
        The flops' clocks are traced to input ports through buffers and inverters and compared first."""
        from sipath import synth

        def module(flops, extra=(), inputs=("clk", "start", "clk2")):
            ports = {n: {"direction": "input", "bits": [10 + k]} for k, n in enumerate(inputs)}
            cells, nets = {}, {n: {"bits": p["bits"]} for n, p in ports.items()}
            for k, (reg, typ, clk) in enumerate(flops):
                q = 100 + k
                conn = {"Q": [q], ("CLK" if typ.startswith("$d") else "C"): [clk]}
                cells[f"f{k}"] = {"type": typ, "parameters": {"CLK_POLARITY": "1"}, "connections": conn,
                                  "port_directions": {"Q": "output"}}
                nets[reg] = {"bits": [q]}
            for k, (typ, a, y) in enumerate(extra):
                cells[f"x{k}"] = {"type": typ, "connections": {"A": [a], "B": [a], "Y": [y]},
                                  "port_directions": {"A": "input", "Y": "output"}}
            return {"ports": ports, "cells": cells, "netnames": nets}
        gold = synth.clock_domains(module([("a", "$dff", 10), ("b", "$dff", 10)]))
        self.assertEqual(gold, ({("a", 0): ("clk", 0, "rise"), ("b", 0): ("clk", 0, "rise")}, []))
        ok = synth.compare_clocks(gold, synth.clock_domains(module(
            [("a", "$_DFF_P_", 10), ("b_sr", "$_DFF_N_", 50)], [("$_NOT_", 10, 50)])))  # an inverter, a falling edge
        self.assertEqual(ok, {"domains": ["clk rise"], "flops": 2, "by_name": 1})
        with self.assertRaisesRegex(RuntimeError, r"netlist's b\[0\] is clocked by start rise, the RTL's register "
                                                  r"of that name by clk rise"):
            synth.compare_clocks(gold, synth.clock_domains(module([("a", "$_DFF_P_", 10), ("b", "$_DFF_P_", 11)])))
        with self.assertRaisesRegex(RuntimeError, "clocked by clk fall"):  # the inverted source
            synth.compare_clocks(gold, synth.clock_domains(module([("a", "$_DFF_P_", 50)], [("$_NOT_", 10, 50)])))
        with self.assertRaisesRegex(RuntimeError, "netlist's c_sr\\[0\\] is clocked by start rise, the RTL's "
                                                  "registers by clk rise"):  # no RTL register of its name
            synth.compare_clocks(gold, synth.clock_domains(module([("c_sr", "$_DFF_P_", 11)])))
        gated = synth.clock_domains(module([("a", "$dff", 60)], [("$and", 10, 60)]))
        self.assertEqual(gated[1], [("a[0]", "clocked by $and")])
        r = synth.compare_clocks(gated, synth.clock_domains(module([("a", "$_DFF_P_", 10)])))
        self.assertTrue(r["result"].startswith("inconclusive (clocks: 1 flop bit(s) clocked by logic"), r)
        undriven = synth.clock_domains(module([("a", "$_DFF_P_", 99)]))  # an alias left on a removed gate
        self.assertEqual(undriven[1], [("a[0]", "clocked by an undriven net")])
        bus = {"ports": {"gpio_in": {"direction": "input", "bits": [5, 6]}}, "netnames": {"q": {"bits": [7]}},
               "cells": {"f": {"type": "$dff", "parameters": {"CLK_POLARITY": "1"}, "connections": {"CLK": [5], "Q": [7]}}}}
        self.assertEqual(synth.clock_domains(bus)[0], {("q", 0): ("gpio_in[0]", 0, "rise")})  # bit 0 keeps its index
        self.assertEqual(synth.compare_clocks(synth.clock_domains(bus), synth.clock_domains(bus))["domains"],
                         ["gpio_in[0] rise"])
        two = synth.clock_domains(module([("a", "$dff", 10), ("b", "$dff", 12)]))  # two RTL clocks
        both = synth.compare_clocks(two, two)  # two clocks: proven with each ticking on its own (CLOCK_MODEL)
        self.assertNotIn("result", both)
        self.assertEqual(both["domains"], ["clk rise", "clk2 rise"])
        with self.assertRaisesRegex(RuntimeError, "netlist's a\\[0\\] is clocked by clk2 rise"):
            synth.compare_clocks(two, synth.clock_domains(module([("a", "$_DFF_P_", 12), ("b", "$_DFF_P_", 12)])))

    def test_script_and_reset(self):
        from sipath import synth
        pdk = load_pdk("sky130A") if SKY130A else None
        if pdk is None:
            self.skipTest("no sky130A")
        d = Design("t", "t", None, "s.sdc", "macro", rtl=["/r/t.v"])
        s = synth.equiv_script(pdk, d, "/n/t.v", "/w/m.il", "/w/m.json")
        self.assertLess(s.index("rename t gold"), s.index("read_verilog -icells /n/t.v"))  # ICG enable cells
        self.assertIn("miter -equiv -flatten -make_assert -ignore_gold_x gold gate miter", s)
        self.assertIn("write_json -selected /w/m.json", s)
        self.assertTrue(s.rstrip().endswith("write_rtlil /w/m.il"))
        self.assertNotIn("expose -shared", s)  # the outputs alone are compared, as before
        flops = {"gold": ["gold.q[0]", "gold.q[1]"], "gate": ["gate.q_reg.IQ"]}
        sat = synth.bounded_sat_script("/w/m.il", flops, 7, ("rst_n", 0), 99)
        # #157: the RTL's flops start undefined, the netlist's at any defined value; reset held in the first cycle
        self.assertIn("sat -verify -prove-asserts -enable_undef -set-def-inputs -set-at 1 in_rst_n 0 "
                      "-set-all-undef-at 1 gold.q[0] -set-all-undef-at 1 gold.q[1] -set-def-at 1 gate.q_reg.IQ "
                      "-seq 7 -timeout 99 miter", sat)
        # first, a power-up state under the same assumptions (#163): without one the proof holds of nothing
        self.assertIn("\nsat -seq 1 -enable_undef -set-def-inputs -set-at 1 in_rst_n 0 -set-all-undef-at 1 gold.q[0]",
                      sat)
        self.assertLess(sat.index("sat -seq 1 "), sat.index("sat -verify"))
        self.assertNotIn("-set-init-undef", sat)
        self.assertNotIn(" -set-def gate", sat)  # in the first cycle only: a netlist x constant may spread later
        self.assertNotIn("-prove-skip", sat)
        self.assertNotIn("-set-at", synth.bounded_sat_script("/w/m.il", flops, 7, None, 99))
        self.assertEqual([n for n, _ in synth.RESET_NAMES][:2], ["rst_n", "resetn"])
        self.assertEqual(synth.find_reset(["PCLK", "PRESETn", "PSEL"]), ("PRESETn", 0))  # AMBA names, any case
        self.assertEqual(synth.find_reset(["clk", "rst_ni"]), ("rst_ni", 0))
        self.assertEqual(synth.find_reset(["clk", "RST"]), ("RST", 1))
        self.assertIsNone(synth.find_reset(["clk", "en"]))

    def test_latches_and_instantiated_cells(self):
        """#194: synthesis maps latches to the Liberty's smallest plain latch of each enable polarity (dfflibmap
        does not). #195: the RTL side of every proof reads the standard cells' functions, after the RTL for
        read_verilog (the RTL's own module of a cell's name wins) and before it for slang (which resolves an
        instance only to a module already read). Latches on both sides become registers before the miter, so
        their state starts as the flops' does."""
        from unittest import mock
        from sipath import synth
        td = tempfile.mkdtemp()
        self.addCleanup(_rmtree, td)
        lib = os.path.join(td, "s.lib")

        def latch(name, area, group, en_pin="GATE"):
            return (f'cell ("{name}") {{ area : {area};\n  pin ("D") {{ direction : "input"; }}\n'
                    f'  pin ("{en_pin}") {{ direction : "input"; }}\n'
                    f'  pin ("Q") {{ direction : "output"; function : "IQ"; }}\n'
                    f'  latch ("IQ","IQ_N") {{ {group} }}\n}}\n')
        with open(lib, "w") as fh:
            fh.write("library (s) {\n"
                     + latch("lat_big", 20, 'data_in : "D"; enable : "GATE";')
                     + latch("lat_small", 15, 'data_in : "D"; enable : "GATE";')
                     + latch("lat_tiny_dont_use", 9, 'data_in : "D"; enable : "GATE";')
                     + latch("lat_rst", 12, 'clear : "!RESET_B"; data_in : "D"; enable : "GATE";')
                     + latch("lat_n", 16, 'data_in : "D"; enable : "!GATE_N";', "GATE_N")
                     + 'cell ("ff") { area : 5; ff ("IQ","IQ_N") { clocked_on : "CLK"; next_state : "D"; } }\n}\n')
        self.assertEqual(synth.latch_cells(lib, ["*_dont_use"]),
                         {"P": ("lat_small", "GATE", "D", "Q"), "N": ("lat_n", "GATE_N", "D", "Q")})
        lines = synth.latch_lines(lib, ["*_dont_use"])
        self.assertEqual(lines[0], "dfflegalize -cell $_DLATCH_N_ x -cell $_DLATCH_P_ x t:$_DLATCH*")
        self.assertIn("module \\$_DLATCH_P_ (input E, input D, output Q);\n"
                      "  lat_small _TECHMAP_REPLACE_ (.GATE(E), .D(D), .Q(Q));\nendmodule", lines[2])
        self.assertIn("lat_n _TECHMAP_REPLACE_ (.GATE_N(E), .D(D), .Q(Q))", lines[2])
        self.assertEqual(lines[-1], "techmap -map %sipath_latches t:$_DLATCH_N_ t:$_DLATCH_P_")
        self.assertEqual(synth.latch_lines(lib, ["lat_*"]), [])  # none to map to: left for the unmapped check
        self.assertEqual(synth.latch_lines(os.path.join(td, "missing.lib")), [])
        pdk = load_pdk("sky130A") if SKY130A else None
        if pdk is None:
            self.skipTest("no sky130A")
        d = Design("t", "t", None, "s.sdc", "macro", rtl=["/r/t.v"])
        with mock.patch.object(synth, "_libs", lambda *a: (lib, [])):
            sc = synth.synth_script(pdk, d, "/o/t.v", "/o/r.abc").splitlines()
            self.assertLess(sc.index(next(x for x in sc if x.startswith("dfflibmap"))),
                            sc.index(next(x for x in sc if x.startswith("dfflegalize -cell $_DLATCH"))))
            self.assertLess(sc.index("design -save sipath_latches"), sc.index(next(x for x in sc if x.startswith("abc "))))
            cell_fns = f"read_liberty -ignore_miss_func -ignore_redef {lib}"
            for fe, before in (("yosys", False), ("slang", True)):
                gold, gate, _ = synth._proof_sides(pdk, d, "/n/t.v", fe)
                rtl = next(i for i, x in enumerate(gold) if x.startswith(("read_verilog", "read_slang")))
                self.assertEqual(gold.index(cell_fns) < rtl, before, fe)
                self.assertIn(f"read_liberty -ignore_miss_func {lib}", gate)
            for script in (synth.equiv_script(pdk, d, "/n/t.v", "/w/m.il", "/w/m.json"),
                           synth.induct_script(pdk, d, "/n/t.v"), synth.base_script(pdk, d, "/n/t.v", "/w/b.il", "/w/b.json"),
                           synth.undef_induct_script(pdk, d, "/n/t.v", "/w/u.il", "/w/u.json")):
                lines = script.splitlines()
                conv = [i for i, x in enumerate(lines) if x == synth.LATCHES_TO_STATE[-1]]
                self.assertEqual(len(conv), 2)  # each side, before the two are joined
                self.assertLess(conv[0], lines.index("rename t gold"))
                self.assertLess(lines.index("rename t gold"), conv[1])
                self.assertLess(conv[1], lines.index("rename t gate"))
                for x in synth.LATCHES_TO_STATE:
                    self.assertEqual(lines.count(x), 2)
                if "select -set ff" in script:  # a latch's state starts as a flop's (flop_bits)
                    self.assertIn("miter/t:$_FF_", script)

    def test_reset_level_comes_from_the_rtl_over_the_name(self):
        """The AES of #113 names its active-low reset rst (if(!rst) dcnt <= 4'h0): RESET_NAMES takes rst as
        active high, so the check held the design out of reset. How the RTL uses the port decides; a name the
        RTL does not contradict keeps its level; equiv_reset still overrides both."""
        from types import SimpleNamespace
        from unittest import mock
        from sipath import synth
        td = tempfile.mkdtemp()

        def rtl(name, text):
            path = os.path.join(td, name)
            with open(path, "w") as fh:
                fh.write(text)
            return path
        aes = rtl("aes.v", "module t(clk, rst, y);\ninput clk, rst; output y;\nalways @(posedge clk)\n"
                           "\tif(!rst)\tdcnt <= #1 4'h0; // if (rst) in a comment does not count\nendmodule\n")
        self.assertEqual(synth.reset_level_in_rtl([aes], "rst"), (0, "1 use(s) in the RTL, e.g. 'aes.v: if(!rst)'"))
        self.assertEqual(synth.reset_level_in_rtl([rtl("a.v", "always @(posedge clk or negedge rst_n)")], "rst_n")[0], 0)
        self.assertEqual(synth.reset_level_in_rtl([rtl("b.v", "always @(posedge clk) if (reset) q <= 0;")], "reset")[0], 1)
        self.assertEqual(synth.reset_level_in_rtl([rtl("c.v", "assign go = rst == 1'b0;")], "rst")[0], 0)
        self.assertEqual(synth.reset_level_in_rtl([rtl("e.v", "if (~rst) a <= 0;")], "rst")[0], 0)
        self.assertIsNone(synth.reset_level_in_rtl([rtl("m.v", "if (!rst) a <= 0; if (rst) b <= 0;")], "rst"))  # both
        self.assertIsNone(synth.reset_level_in_rtl([rtl("n.v", "assign y = rst & en;")], "rst"))  # says nothing
        self.assertIsNone(synth.reset_level_in_rtl([rtl("w.v", "if (!rst2) a <= 0;")], "rst"))  # another signal
        self.assertIsNone(synth.reset_level_in_rtl(["/nonexistent.v"], "rst"))

        net = rtl("net.v", "module t(clk, rst, y);\ninput clk;\ninput rst;\noutput y;\nendmodule\n")
        used = []

        def run(params, rtl_files):
            ctx = SimpleNamespace(design=Design("t", "t", None, "s.sdc", "macro", rtl=rtl_files), pdk=None,
                                  params=params, outputs={}, path=lambda n: os.path.join(td, n))

            def induct(ctx, netlist, timeout, reset, macro_sep, ticks=None):
                used.append(reset)
                return {"result": "equivalent by register correspondence", "reset": reset}
            with mock.patch.object(synth, "_induct", induct), \
                    mock.patch.object(synth, "_libs", lambda *a: ("", [])), \
                    mock.patch.object(synth, "ungate_for_equivalence", lambda n, libs, out: (n, 0)), \
                    mock.patch.object(synth, "_check_clocks", lambda ctx, n: dict(CLOCKS_OK)):
                synth.equivalence(ctx, net)
            return ctx.outputs
        out = run({}, [aes])
        self.assertEqual(used[-1], ("rst", 0))
        self.assertEqual(out["equiv_reset"], {"port": "rst", "level": 0, "from": "the RTL, not the name: "
                                              "1 use(s) in the RTL, e.g. 'aes.v: if(!rst)'"})
        out = run({}, [rtl("h.v", "if (rst) a <= 0;")])  # agrees with the name: nothing to record
        self.assertEqual((used[-1], out.get("equiv_reset")), (("rst", 1), None))
        run({"equiv_reset": "rst:1"}, [aes])  # given: as given
        self.assertEqual(used[-1], ("rst", 1))


    INDUCT_PROVEN = ("Found 3 $equiv cells in equiv:\n  Of those cells 3 are proven and 0 are unproven.\n"
                     "Equivalence successfully proven!\n")
    INDUCT_UNPROVEN = ("Found 3 $equiv cells in equiv:\n  Of those cells 1 are proven and 2 are unproven.\n"
                       "  Unproven $equiv $auto$equiv_make.cc:295:find_same_wires$9: \\q[2]_gold \\q[2]_gate\n"
                       "  Unproven $equiv $auto$equiv_make.cc:258:find_same_wires$7: \\y_gold [1] \\y_gate [1]\n"
                       "ERROR: Found 2 unproven $equiv cells in 'equiv_status -assert'.\n")

    BOUNDED_TIMEOUT = "Solving problem with 1234 variables...\nSAT solving timeout reached.\n"
    BOUNDED_PASS = "SAT solving finished - model found:\nSAT proof finished - no model found: SUCCESS!\n"
    BOUNDED_FAIL = "SAT proof finished - model found: FAIL!\n Time Signal Name  Dec Hex Bin\n"

    BASE_MODULE = {"modules": {"base": {"cells": {}, "netnames": {}}}}
    UNDEF_OPEN = ("Induction step failed. Incrementing induction length.\n"
                  "Reached maximum number of time steps -> proof failed.\n")
    UNDEF_PROVEN = ("SAT solving finished - model found:\n"
                    "** Trying induction with length 1 **\nInduction step failed. Incrementing induction length.\n"
                    "** Trying induction with length 2 **\nInduction step proven: SUCCESS!\n")
    UNDEF_MITER = {"modules": {"miter": {
        "cells": {"$flatten\\gold.$procdff$1": {"type": "$dff", "connections": {"CLK": [2], "D": [3], "Q": [10, 11]}},
                  "$flatten\\gate.\\q_reg.$auto$liberty.cc:242:create_ff$5": {"type": "$_DFF_P_",
                                                                            "connections": {"C": [2], "Q": [20]}}},
        "netnames": {"gold.q": {"bits": [10, 11]}, "gate.q_reg.IQ": {"bits": [20]}}}}}

    def _equivalence(self, params, induct_log, induct_fails, bounded_log=BOUNDED_TIMEOUT, base_log=BOUNDED_PASS,
                     undef_log=UNDEF_OPEN, undef_il="module \\miter\nend\n"):
        """synth.equivalence with Yosys faked: the bounded SAT run writes ``bounded_log`` (default: it hits its
        limit), the induction writes ``induct_log`` (and exits non-zero when ``induct_fails``), the base check
        from reset ``base_log`` (default: every pair equal), the induction over undefined values ``undef_log``
        (default: not within its steps) on a miter written as ``undef_il``. Returns (result, scripts run)."""
        from types import SimpleNamespace
        from unittest import mock
        from sipath import synth
        td = tempfile.mkdtemp()
        net = os.path.join(td, "t.v")
        with open(net, "w") as fh:
            fh.write("module t(input clk, input rst_n, output y); endmodule\n")
        ran = []

        def fake_yosys(ctx, script, log, out, timeout=None):
            name = os.path.basename(script)
            ran.append(name)
            with open(log, "w") as fh:
                fh.write({"equiv_induct.ys": induct_log, "equiv_base.ys": "", "equiv_base_sat.ys": base_log,
                          "equiv_undef.ys": "", "equiv_undef_sat.ys": undef_log,
                          "equiv_miter.ys": ""}.get(name, bounded_log))
            if name == "equiv_miter.ys":  # the bounded check's miter (#157)
                with open(os.path.join(td, "equiv_miter.json"), "w") as fh:
                    json.dump(self.UNDEF_MITER, fh)
            if name == "equiv_base.ys":
                with open(os.path.join(td, "equiv_base.json"), "w") as fh:
                    json.dump(self.BASE_MODULE, fh)
            if name == "equiv_undef.ys":
                with open(os.path.join(td, "equiv_undef.json"), "w") as fh:
                    json.dump(self.UNDEF_MITER, fh)
                with open(os.path.join(td, "equiv_undef.il"), "w") as fh:
                    fh.write(undef_il)
            if name == "equiv_induct.ys" and induct_fails:
                raise RuntimeError(induct_fails if isinstance(induct_fails, str) else "yosys exited 1")
        ctx = SimpleNamespace(design=Design("t", "t", None, "s.sdc", "macro", rtl=["/r/t.v"]), pdk=None,
                              params=params, outputs={}, path=lambda n: os.path.join(td, n))
        with mock.patch.object(synth.yosys, "script", fake_yosys), \
                mock.patch.object(synth, "equiv_script", lambda *a, **k: ""), \
                mock.patch.object(synth, "base_script", lambda *a, **k: ""), \
                mock.patch.object(synth, "undef_induct_script", lambda *a, **k: ""), \
                mock.patch.object(synth, "induct_script", lambda *a, **k: ""), \
                mock.patch.object(synth, "_libs", lambda *a: ("", [])), \
                mock.patch.object(synth, "ungate_for_equivalence", lambda n, libs, out: (n, 0)), \
                mock.patch.object(synth, "_check_clocks", lambda ctx, n: dict(CLOCKS_OK)):  # no ICGs
            return synth.equivalence(ctx, net), ran

    PROVEN = "equivalent by register correspondence (3 signal pairs, induction from reset)"
    BASE = ["equiv_induct.ys", "equiv_base.ys", "equiv_base_sat.ys"]
    UNDEF = ["equiv_undef.ys", "equiv_undef_sat.ys"]
    BOUNDED = ["equiv_miter.ys", "equiv.ys"]

    def test_a_bounded_check_without_its_miter_is_no_result(self):
        """#157: the bounded check builds its miter first; one that was not built is an error, never a pass."""
        from types import SimpleNamespace
        from unittest import mock
        from sipath import synth
        with tempfile.TemporaryDirectory() as td:
            ran = []

            def fake_yosys(ctx, script, log, out, timeout=None):
                ran.append(os.path.basename(script))
                with open(log, "w") as fh:
                    fh.write("SAT proof finished - no model found: SUCCESS!\n")  # never read: no miter

            ctx = SimpleNamespace(design=Design("t", "t", None, "s.sdc", "macro", rtl=["/r/t.v"]), pdk=None,
                                  outputs={}, path=lambda n: os.path.join(td, n))
            with mock.patch.object(synth.yosys, "script", fake_yosys), \
                    mock.patch.object(synth, "equiv_script", lambda *a, **k: ""):
                with self.assertRaisesRegex(RuntimeError, "did not run to a result: the miter was not built"):
                    synth._bounded(ctx, "/n/t.v", 10, ("rst_n", 0), 60)
            self.assertEqual(ran, ["equiv_miter.ys"])

    def test_a_miter_without_flops_is_checked(self):
        """A miter whose difference is combinational keeps no flop (picorv32-free case: a tie-high output against
        the RTL's 0 folds the miter to a constant): its JSON has no module, which is no flops, not no miter."""
        import json
        from types import SimpleNamespace
        from unittest import mock
        from sipath import synth
        for rtlil, ok in (("module \\miter\nend\n", True), ("", False)):
            with self.subTest(rtlil=bool(rtlil)), tempfile.TemporaryDirectory() as td:
                def fake_yosys(ctx, script, log, out, timeout=None):
                    if script.endswith("equiv_miter.ys"):
                        with open(os.path.join(td, "equiv_miter.json"), "w") as fh:
                            json.dump({"modules": {}}, fh)
                        with open(os.path.join(td, "equiv_miter.il"), "w") as fh:
                            fh.write(rtlil)
                    with open(log, "w") as fh:
                        fh.write("SAT solving finished - model found:\nSAT proof finished - model found: FAIL!\n")

                ctx = SimpleNamespace(design=Design("t", "t", None, "s.sdc", "macro", rtl=["/r/t.v"]), pdk=None,
                                      outputs={}, path=lambda n: os.path.join(td, n))
                with mock.patch.object(synth.yosys, "script", fake_yosys), \
                        mock.patch.object(synth, "equiv_script", lambda *a, **k: ""):
                    why = "differs from the RTL within 10 cycles" if ok else "the miter was not built"
                    with self.assertRaisesRegex(RuntimeError, why):
                        synth._bounded(ctx, "/n/t.v", 10, ("rst_n", 0), 60)

    def test_a_bounded_proof_with_no_power_up_state_is_no_result(self):
        """#163 in the bounded check: assumptions no power-up state satisfies make every proof succeed; the
        check refuses it unless the first command found a state."""
        import json
        from types import SimpleNamespace
        from unittest import mock
        from sipath import synth
        for witness, passes in (("SAT solving finished - model found:\n", True),
                                ("SAT solving finished - no model found.\n", False)):
            with self.subTest(witness=witness), tempfile.TemporaryDirectory() as td:
                def fake_yosys(ctx, script, log, out, timeout=None):
                    if script.endswith("equiv_miter.ys"):
                        with open(os.path.join(td, "equiv_miter.json"), "w") as fh:
                            json.dump(self.UNDEF_MITER, fh)
                        open(os.path.join(td, "equiv_miter.il"), "w").close()
                    with open(log, "w") as fh:
                        fh.write(witness + "SAT proof finished - no model found: SUCCESS!\n")

                ctx = SimpleNamespace(design=Design("t", "t", None, "s.sdc", "macro", rtl=["/r/t.v"]), pdk=None,
                                      outputs={}, path=lambda n: os.path.join(td, n))
                with mock.patch.object(synth.yosys, "script", fake_yosys), \
                        mock.patch.object(synth, "equiv_script", lambda *a, **k: ""):
                    if passes:
                        self.assertEqual(synth._bounded(ctx, "/n/t.v", 10, ("rst_n", 0), 60)["result"],
                                         "equivalent for 10 cycles from reset")
                    else:
                        with self.assertRaisesRegex(RuntimeError, "no power-up state satisfies its assumptions"):
                            synth._bounded(ctx, "/n/t.v", 10, ("rst_n", 0), 60)

    def test_auto_proves_by_induction_first(self):
        r, ran = self._equivalence({}, self.INDUCT_PROVEN, False)  # the default
        self.assertEqual(ran, self.BASE)
        self.assertEqual(r["result"], self.PROVEN)
        self.assertEqual((r["base"]["result"], r["base"]["depth"]), ("equal", 2))
        self.assertNotIn("bounded", r)

    def test_induction_without_its_base_is_no_proof(self):
        """#124: every pair inductive but not equal after reset (an unreset netlist flop where the RTL has a
        constant). auto hands over to the bounded check, induct alone is inconclusive."""
        from sipath import verdict
        r, ran = self._equivalence({}, self.INDUCT_PROVEN, False, self.BOUNDED_PASS, base_log=self.BOUNDED_FAIL)
        self.assertEqual(ran, [*self.BASE, *self.UNDEF, *self.BOUNDED])
        self.assertEqual(r["induction"]["undef_induction"]["result"], "open")
        self.assertEqual(r["result"], "equivalent for 10 cycles from reset")
        self.assertEqual(r["induction"]["base"]["result"], "differs")
        checks = {}
        verdict._equivalence({"id": "synth.0", "outputs": {"equiv": r}}, checks, [], [])
        self.assertEqual(checks["equivalence"]["detail"], "equivalent for 10 cycles from reset after induction: "
                         "inconclusive (all 3 signal pairs inductive, but not all equal after reset) "
                         "(bounded, not a full proof)")
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL within 10 cycles"):
            self._equivalence({}, self.INDUCT_PROVEN, False, self.BOUNDED_FAIL, base_log=self.BOUNDED_FAIL)
        r, _ = self._equivalence({"equiv_timeout": 5}, self.INDUCT_PROVEN, False, base_log=self.BOUNDED_FAIL)
        self.assertEqual(r["result"], "inconclusive (induction: all 3 signal pairs inductive, but not all equal "
                                      "after reset; bounded: timeout)")
        r, _ = self._equivalence({"equiv": "induct"}, self.INDUCT_PROVEN, False, base_log=self.BOUNDED_TIMEOUT)
        self.assertEqual((r["result"], r["on_timeout"]),
                         ("inconclusive (all 3 signal pairs inductive; the check that they start equal after "
                          "reset timed out)", "warn"))

    def test_induction_over_undefined_values_proves_without_the_base(self):
        """#135: the base from reset does not hold (a register synthesis moved through logic), but induction with
        the RTL's registers starting undefined and the netlist's in any defined state proves it: no bounded
        check. A difference it finds may be internal, so the bounded check decides; a netlist with an
        undefined constant skips it (the netlist's flops are held defined)."""
        from sipath import verdict
        r, ran = self._equivalence({}, self.INDUCT_PROVEN, False, base_log=self.BOUNDED_FAIL,
                                   undef_log=self.UNDEF_PROVEN)
        self.assertEqual(ran, [*self.BASE, *self.UNDEF])
        self.assertEqual(r["result"], "equivalent by induction from reset (3 signal pairs, induction length 2; "
                                      "undefined RTL values as don't-cares)")
        self.assertEqual((r["base"]["result"], r["undef_induction"]["result"], r["undef_induction"]["flops"]),
                         ("differs", "equal", {"gold": 2, "gate": 1}))
        with open(os.path.join(os.path.dirname(r["undef_induction"]["log"]), "equiv_undef_sat.ys")) as fh:
            sat = fh.read()
        self.assertIn("sat -verify -tempinduct -prove-asserts -enable_undef -set-def-inputs "
                      "-set-all-undef-at 1 gold.q[0] -set-all-undef-at 1 gold.q[1] -set-def gate.q_reg.IQ "
                      "-maxsteps 3 -timeout 600 miter", sat)
        checks = {}
        verdict._equivalence({"id": "synth.0", "outputs": {"equiv": r}}, checks, [], [])
        self.assertEqual(checks["equivalence"]["status"], "passed")
        self.assertIn("RTL outputs that depend on a register it never set are not compared",
                      checks["equivalence"]["detail"])
        # the same text without the proof behind it is not a pass
        checks = {}
        verdict._equivalence({"id": "synth.0", "outputs": {"equiv": {"result": r["result"]}}}, checks, [], [])
        self.assertEqual(checks["equivalence"]["status"], "inconclusive")
        legacy = {**r, "undef_induction": {"result": "equal", "length": 2}}
        verdict._equivalence({"id": "synth.0", "outputs": {"equiv": legacy}}, checks, [], [])
        self.assertEqual(checks["equivalence"]["status"], "inconclusive")
        fail = "[base case 2] Solving...\nSAT temporal induction proof finished - model found for base case: FAIL!\n"
        r, ran = self._equivalence({}, self.INDUCT_PROVEN, False, self.BOUNDED_PASS, base_log=self.BOUNDED_FAIL,
                                   undef_log=fail)
        self.assertEqual(ran, [*self.BASE, *self.UNDEF, *self.BOUNDED])
        self.assertEqual((r["result"], r["induction"]["undef_induction"]["result"]),
                         ("equivalent for 10 cycles from reset", "differs"))
        x_il = "module \\miter\n  cell $_AND_ $flatten\\gate.$and$3\n    connect \\A 1'x\n  end\nend\n"
        r, ran = self._equivalence({}, self.INDUCT_PROVEN, False, self.BOUNDED_PASS, base_log=self.BOUNDED_FAIL,
                                   undef_log=self.UNDEF_PROVEN, undef_il=x_il)
        self.assertEqual(ran, [*self.BASE, "equiv_undef.ys", *self.BOUNDED])
        self.assertEqual(r["induction"]["undef_induction"]["result"], "skipped")
        r, ran = self._equivalence({}, self.INDUCT_PROVEN, False, self.BOUNDED_PASS, base_log=self.BOUNDED_FAIL,
                                   undef_log="ERROR: something Yosys could not do\n")
        self.assertEqual((r["result"], r["induction"]["undef_induction"]["result"]),
                         ("equivalent for 10 cycles from reset", "error"))  # no verdict: the bounded check decides
        gold_x = x_il.replace("gate.", "gold.")
        r, ran = self._equivalence({}, self.INDUCT_PROVEN, False, base_log=self.BOUNDED_FAIL,
                                   undef_log=self.UNDEF_PROVEN, undef_il=gold_x)
        self.assertEqual(ran, [*self.BASE, *self.UNDEF])  # the RTL may have undefined constants

    def test_flop_bits_and_undef_results(self):
        from sipath import synth
        module = {"cells": {
            "$flatten\\gold.$procdff$1": {"type": "$dff", "connections": {"Q": [10, 11]}},
            "$flatten\\gold.\\u0.$procdff$2": {"type": "$dff", "connections": {"Q": [12]}},
            "$flatten\\gate.\\a_reg.$auto$x": {"type": "$_DFF_P_", "connections": {"Q": [20]}},
            "$flatten\\gate.\\b_reg.$auto$y": {"type": "$_DFF_P_", "connections": {"Q": [21]}},
            "$flatten\\gate.$and$3": {"type": "$_AND_", "connections": {"A": [20], "Y": [22]}}},
            "netnames": {"gold.q": {"bits": [10, 11]}, "$flatten\\gold.$0\\q": {"bits": [10, 11], "hide_name": 1},
                         "gold.u0.r": {"bits": [12], "offset": 3},
                         "gold.v": {"bits": [99, 12], "offset": 1},  # counted from 1: not a name the SAT takes
                         "gate.a_reg.IQ": {"bits": [20]}, "gate.a": {"bits": [20]},
                         "$flatten\\gate.$q$9": {"bits": [21], "hide_name": 1}}}
        self.assertEqual(synth.flop_bits(module), {"gold": ["gold.q[0]", "gold.q[1]", "gold.u0.r"],
                                                   "gate": ["gate.a", "$flatten\\gate.$q$9"]})
        module["netnames"]["hidden_init"] = {"bits": [10, 11], "attributes": {"init": "1x"}, "hide_name": 1}
        self.assertEqual(synth.flop_bits(module)["gold"], ["gold.q[0]", "gold.u0.r"])
        self.assertEqual(synth.undef_induct_result(self.UNDEF_PROVEN.split("\n", 1)[1])["result"], "open")
        self.assertEqual(synth.undef_induct_result(self.UNDEF_PROVEN), {"result": "equal", "length": 2})
        self.assertEqual(synth.undef_induct_result(self.UNDEF_OPEN)["result"], "open")
        self.assertEqual(synth.undef_induct_result("Trying induction with length 3\nSAT solving timeout reached.\n"),
                         {"result": "timeout", "length": 3})
        self.assertEqual(synth.undef_induct_result("nothing"), {})
        self.assertNotIn("-set-at", synth.undef_induct_sat_script("/m.il", {"gold": [], "gate": []}, None, 3, 9))
        self.assertIn("-set-def-inputs -set-at 1 in_rst_n 0 -set-all-undef-at 1 g -set-def n -maxsteps 3 -timeout 9",
                      synth.undef_induct_sat_script("/m.il", {"gold": ["g"], "gate": ["n"]}, ("rst_n", 0), 3, 9))

    def test_a_recorded_induction_without_a_base_is_inconclusive(self):
        """A result written before the base check existed is not reported as a proof."""
        from sipath import verdict
        checks = {}
        old = {"method": "induction", "result": "equivalent by register correspondence (3 signal pairs, induction)"}
        verdict._equivalence({"id": "synth.0", "outputs": {"equiv": old}}, checks, [], [])
        self.assertEqual(checks["equivalence"]["status"], "inconclusive")
        checks = {}
        verdict._equivalence({"id": "synth.0", "outputs": {"equiv": {**old, "result": self.PROVEN,
                                                                     "base": {"result": "equal"}}}}, checks, [], [])
        self.assertEqual(checks["equivalence"]["status"], "passed")

    def test_clock_ticks_only_with_several_domains(self):
        from sipath import synth
        self.assertEqual(synth.clock_tick_lines(False), [])
        self.assertEqual(synth.clock_tick_lines(True), ["clk2fflogic"])

    def test_bounded_multi_clock_depth_counts_two_samples_per_unit(self):
        from sipath import synth, verdict
        with unittest.mock.patch.dict(CLOCKS_OK, domains=["a rise", "b rise"]), \
                unittest.mock.patch.object(synth, "bounded_sat_script", wraps=synth.bounded_sat_script) as sat:
            for mode in ("bounded", "auto"):
                with self.subTest(mode=mode):
                    r, _ = self._equivalence({"equiv": mode, "equiv_depth": 7}, self.INDUCT_UNPROVEN, True,
                                             self.BOUNDED_PASS)
                    self.assertEqual(sat.call_args.args[2], 14)
                    self.assertEqual((r["depth"], r["samples"], r["result"]),
                                     (7, 14, "equivalent for 14 samples from reset"))
                    for samples, status in ((14, "passed"), (7, "inconclusive")):
                        checks = {}
                        verdict._equivalence({"id": "synth.0", "outputs": {"equiv": dict(r, samples=samples)}},
                                             checks, [], [])
                        self.assertEqual(checks["equivalence"]["status"], status)
            r, _ = self._equivalence({"equiv": "bounded"}, self.INDUCT_PROVEN, False)
            self.assertEqual((r["bounded"]["depth"], r["bounded"]["samples"]), (10, 20))
            self.assertEqual(r["result"], self.PROVEN)
            checks = {}
            verdict._equivalence({"id": "synth.0", "outputs": {"equiv": r}}, checks, [], [])
            self.assertEqual(checks["equivalence"]["status"], "passed")

    def test_recorded_clock_assumptions(self):
        from sipath import verdict
        result = {"result": "equivalent for 10 cycles from reset", "clock_gates_as_enables": {"gates": 1}}
        for evidence, status in (({}, "inconclusive"), ({"domains": ["a rise", "b rise"]}, "inconclusive"),
                                 ({"domains": ["clk rise"]}, "passed"),
                                 ({"domains": ["a rise", "b rise"], "model": "clocks tick independently"}, "inconclusive"),
                                 ({"domains": ["a rise", "b rise"], "model": verdict.CLOCK_MODEL}, "inconclusive"),
                                 ({"domains": ["a rise", "b rise"], "model": "something else"}, "inconclusive")):
            checks = {}
            verdict._equivalence({"id": "synth.0", "outputs": {"equiv": dict(result, clocks=evidence)}},
                                 checks, [], [])
            self.assertEqual(checks["equivalence"]["status"], status)

    def test_historical_clock_proof_in_report_and_metrics(self):
        from pathlib import Path
        from sipath import report
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            eq = {"result": "equivalent for 10 cycles from reset", "clock_gates_as_enables": {"gates": 1}}
            attempt = {"id": "synth.0", "step": "synth", "kind": "tool", "status": "selected", "parent": None,
                       "outputs": {"equiv": eq}, "params": {}, "metrics": {}, "seconds": 1}
            graph = {"head": "synth.0", "attempts": [attempt], "steps": {"synth": {"selected": "synth.0"}}}
            for clocks, status in ((None, "inconclusive"), ({"domains": ["clk rise"]}, "passed")):
                if clocks:
                    eq["clocks"] = clocks
                _write_json(root / "graph.json", graph)
                report.write(td)
                self.assertIn("Verification: " + status.upper(), (root / "report.md").read_text())
                self.assertEqual(_read_json(root / "metrics.json")["flow__verification__status"], status)

    def test_base_script_and_register_ties(self):
        """Paired register outputs share a power-up value; logic, init values and second matches do not."""
        from sipath import synth
        s = synth.base_sat_script("/w/b.il", [("q_gate", "q_gold"), ("v_gate[3]", "v_3__gold")], ("rst_n", 0), 9)
        self.assertIn("sat -verify -prove-asserts -set-at 1 rst_n 0 -set-at 1 q_gate q_gold "
                      "-set-at 1 v_gate[3] v_3__gold -seq 2 -timeout 9 base", s)
        self.assertNotIn("-prove-skip", s)  # checked from the first cycle, the reset cycle included
        self.assertNotIn("-set-at", synth.base_sat_script("/w/b.il", [], None, 9))
        flop = lambda q: {"type": "$_DFF_P_", "connections": {"C": [2], "D": [3], "Q": q}}
        module = {"cells": {
            "g1": {"type": "$dff", "connections": {"CLK": [2], "D": [3], "Q": [10]}},  # RTL register q
            "n1": flop([11]),                                                          # netlist register q
            "n2": flop([12]),                                                          # netlist register q2
            "g2": {"type": "$sdff", "connections": {"CLK": [2], "D": [3], "Q": [20]}},  # RTL v[3], init value
            "n3": flop([21]),
            "n4": flop([31]),                                                          # netlist register c
            "n5": flop([40, 41]),                                                      # netlist bus w[5:4]
            "g3": {"type": "$dff", "connections": {"CLK": [2], "D": [3], "Q": [42]}},
            "e1": {"type": "$eqx", "connections": {"A": [10], "B": [11]}},
            "e2": {"type": "$eqx", "connections": {"A": [10], "B": [12]}},  # same RTL register again
            "e3": {"type": "$eqx", "connections": {"A": [20], "B": [21]}},
            "e4": {"type": "$eqx", "connections": {"A": [30], "B": [31]}},  # RTL logic, netlist register
            "e5": {"type": "$eqx", "connections": {"A": [42], "B": [41]}}},
            "netnames": {"q_gold": {"bits": [10]}, "q_gate": {"bits": [11]}, "q2_gate": {"bits": [12]},
                         "v_3__gold": {"bits": [20], "attributes": {"init": "0"}}, "v_gate": {"bits": [21]},
                         "c_gold": {"bits": [30]}, "c_gate": {"bits": [31]}, "w_gate": {"bits": [40, 41], "offset": 4},
                         "w_5__gold": {"bits": [42], "offset": 5}, "$auto$x": {"bits": [11]}}}
        cells = module["cells"]
        for cell_name, cell in list(cells.items()):
            if cell_name.startswith(("g", "n")):
                cell["attributes"] = {"sipath_equiv_side": "gold" if cell_name.startswith("g") else "gate"}
            else:
                bit = 100 + int(cell_name[1:])
                cell["connections"]["Y"] = [bit]
                cells[f"assert_{bit}"] = {"type": "$assert", "connections": {"A": [bit], "EN": ["1"]}}
        # A reference-to-reference comparison, a design-authored comparison, and an
        # unasserted comparator must never imply a shared initial state.
        for label, a, b, side, active in (("same_side", 42, 10, None, True),
                                         ("original", 42, 12, "gold", True),
                                         ("unasserted", 42, 12, None, False)):
            y = len(cells) + 200
            c = {"type": "$eqx", "connections": {"A": [a], "B": [b], "Y": [y]}}
            if side:
                c["attributes"] = {"sipath_equiv_side": side}
            cells = {label: c, **cells}  # test before genuine matches have consumed the RTL bits
            cells[f"check_{label}"] = {"type": "$assert", "connections": {"A": [y], "EN": [str(int(active))]}}
        module["cells"] = cells
        self.assertEqual(synth.register_ties(module), [("q_gate", "q_gold"), ("w_gate[1]", "w_5__gold")])

    def test_auto_unproven_pairs_go_to_the_bounded_check(self):
        """Unproven pairs are not a counterexample: the bounded check decides (pass, mismatch or timeout)."""
        from sipath import verdict
        r, ran = self._equivalence({}, self.INDUCT_UNPROVEN, True, self.BOUNDED_PASS)
        self.assertEqual(ran, ["equiv_induct.ys", *self.BOUNDED])
        self.assertEqual(r["result"], "equivalent for 10 cycles from reset")
        self.assertEqual(r["induction"]["unproven"], ["q[2]", "y[1]"])
        checks = {}
        verdict._equivalence({"id": "synth.0", "outputs": {"equiv": r}}, checks, [], [])
        self.assertEqual(checks["equivalence"]["detail"], "equivalent for 10 cycles from reset after induction: "
                         "inconclusive (2 of 3 signal pairs unproven) (bounded, not a full proof)")
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL within 10 cycles"):
            self._equivalence({}, self.INDUCT_UNPROVEN, True, self.BOUNDED_FAIL)
        r, _ = self._equivalence({"equiv_timeout": 5}, self.INDUCT_UNPROVEN, True)
        self.assertEqual((r["result"], r["on_timeout"]),
                         ("inconclusive (induction: 2 of 3 signal pairs unproven; bounded: timeout)", "warn"))
        checks = {}
        verdict._equivalence({"id": "synth.0", "outputs": {"equiv": r}}, checks, [], [])
        self.assertEqual((checks["equivalence"]["status"], checks["equivalence"]["detail"]),
                         ("inconclusive", r["result"]))

    def test_bounded_timeout_falls_back_to_induction(self):
        r, ran = self._equivalence({"equiv": "bounded", "equiv_timeout": 5}, self.INDUCT_PROVEN, False)
        self.assertEqual(ran, [*self.BOUNDED, *self.BASE])
        self.assertEqual(r["result"], self.PROVEN)
        self.assertEqual(r["bounded"]["result"], "inconclusive (timeout)")
        self.assertNotIn("on_timeout", r)

    def test_induct_alone(self):
        r, ran = self._equivalence({"equiv": "induct"}, self.INDUCT_PROVEN, False)
        self.assertEqual(ran, self.BASE)
        self.assertNotIn("bounded", r)

    def test_unproven_pairs_follow_the_policy(self):
        """Unproven pairs are inconclusive, never a mismatch: warn reports, pass accepts, fail fails the step."""
        for policy in ("warn", "pass"):
            r, _ = self._equivalence({"equiv": "bounded", "equiv_on_timeout": policy, "equiv_timeout": 5},
                                     self.INDUCT_UNPROVEN, True)
            self.assertEqual((r["result"], r["on_timeout"], r["unproven"]),
                             ("inconclusive (2 of 3 signal pairs unproven)", policy, ["q[2]", "y[1]"]))
        with self.assertRaisesRegex(RuntimeError, r"inconclusive \(2 of 3 signal pairs unproven\).*fail"):
            self._equivalence({"equiv": "bounded", "equiv_on_timeout": "fail", "equiv_timeout": 5},
                              self.INDUCT_UNPROVEN, True)

    def test_induction_timeout_is_inconclusive(self):
        r, _ = self._equivalence({"equiv": "induct"}, "", "yosys timed out after 5 s and was stopped")
        self.assertEqual((r["result"], r["on_timeout"]), ("inconclusive (timeout)", "warn"))
        with self.assertRaisesRegex(RuntimeError, "did not run to a result"):  # no status, no timeout
            self._equivalence({"equiv": "induct"}, "", "yosys exited 1")


class ClockGating(unittest.TestCase):
    """clock_gating: the Yosys lines, the version it needs and the ICG-as-enable model the equivalence check
    reads (no tools run; Yosys's clockgate and the check on a gated netlist are in the live RTL test)."""

    LIB = """library (t) {
  cell ("icg") {
    clock_gating_integrated_cell : "%s";
    area : 17.5;
    pin ("CLK") { direction : "input"; clock_gate_clock_pin : "true"; clock : "true"; }
    pin ("GATE") { direction : "input"; clock_gate_enable_pin : "true"; }
    pin ("GCLK") { direction : "output"; clock_gate_out_pin : "true"; state_function : "(CLK*M0)"; }
    statetable ("CLK GATE", "M0") { table : "L L : - : L"; }
  }
  cell ("dff") {
    ff ("IQ", "IQ_N") { clocked_on : "CLK"; next_state : "D"; clear : "(!RESET_B)"; }
    pin ("CLK") { direction : "input"; clock : "true"; }
    pin ("D") { direction : "input"; }
    pin ("RESET_B") { direction : "input"; }
    pin ("Q") { direction : "output"; function : "IQ"; }
  }
  cell ("dffn") {
    ff ("IQ", "IQ_N") { clocked_on : "CLK"; next_state : "D"; }
    pin ("CLK") { direction : "input"; clock : "true"; }
    pin ("D") { direction : "input"; }
    pin ("Q_N") { direction : "output"; function : "IQ_N"; }
  }
  cell ("buf") {
    pin ("A") { direction : "input"; }
    pin ("X") { direction : "output"; function : "A"; }
  }
}
"""
    NET = """module t(clk, rst_n, en, d, q, qn, r);
  input clk, rst_n, en;
  input [1:0] d;
  output q, qn, r;
  wire gclk;
  icg g (.CLK(clk), .GATE(en), .GCLK(gclk));
  dff \\q_reg[0]  (.CLK(gclk), .D(d[0]), .RESET_B(rst_n), .Q(q));
  dffn qn_reg (.CLK(gclk), .D(\\d[1] ), .Q_N(qn));
  dff r_reg (.CLK(clk), .D(en), .RESET_B(rst_n), .Q(r));
  %s
endmodule
"""

    def _files(self, kind="latch_posedge", extra=""):
        td = tempfile.mkdtemp()
        self.addCleanup(_rmtree, td)
        lib, net = os.path.join(td, "t.lib"), os.path.join(td, "t.v")
        with open(lib, "w") as fh:
            fh.write(self.LIB % kind)
        with open(net, "w") as fh:
            fh.write(self.NET % extra)
        return td, lib, net

    def test_existing_clock_gate_helper_names(self):
        from pathlib import Path
        from sipath import synth
        td, lib, net = self._files()
        original = Path(net).read_text()
        original = original.replace("qn_reg (", "cg_mux_0 (").replace("wire gclk;", "wire gclk, cg_d_1, \\cg_q_2 ;")
        original = original.replace("r_reg (", "\\cg_not_3  (")
        Path(net).write_text(original)
        out = os.path.join(td, "e.v")
        self.assertEqual(synth.ungate_for_equivalence(net, [lib], out), (out, 1))
        rewritten = Path(out).read_text()
        self.assertIn("dffn cg_mux_0 (", rewritten)
        self.assertIn("dff \\cg_not_3  (.CLK(clk)", rewritten)
        self.assertIn("\\$_MUX_ cg_mux_4 ", rewritten)
        self.assertIn("\\$_MUX_ cg_mux_5 ", rewritten)
        self.assertIn("\\$_NOT_ cg_not_5 ", rewritten)
        self.assertIn(".Q_N(qn)", rewritten)

    def test_script_lines(self):
        from sipath import synth
        d, _ = SynthUnits().gcd8()
        pdk = sky130hd("/p")
        d.resolve(pdk)
        off = synth.synth_script(pdk, d, "/o/gcd8.synth.v", "/o/r.abc")
        self.assertNotIn("clockgate", off)  # off by default
        self.assertNotIn("dfflegalize", off)
        on = synth.synth_script(pdk, d, "/o/gcd8.synth.v", "/o/r.abc", clock_gating=3).splitlines()
        at = {k: next(i for i, ln in enumerate(on) if ln.startswith(k)) for k in
              ("synth ", "dfflegalize ", "clockgate ", "dfflibmap ")}
        self.assertLess(at["synth "], at["dfflegalize "])  # after generic synthesis, before the flops are mapped
        self.assertEqual(on[at["dfflegalize "] + 1:at["clockgate "] + 2], [
            "opt_merge", "opt_clean", on[at["clockgate "]], "opt_clean"])
        self.assertLess(at["clockgate "], at["dfflibmap "])
        legal = on[at["dfflegalize "]]
        for cell in synth.CLOCK_GATE_LEGAL:
            self.assertIn(f"-cell {cell} 01", legal)
        self.assertNotIn("$_SDFFE_", legal)  # every flop type but reset-over-enable
        self.assertEqual(len(synth.CLOCK_GATE_LEGAL), 14)
        std, _ = synth._libs(pdk, d)
        gate = on[at["clockgate "]]
        self.assertTrue(gate.startswith(f"clockgate -liberty {std} -min_net_size 3"))  # the mapping Liberty
        for pat in synth.dont_use(pdk, d):  # the flow's dont-use list applies to the ICG choice too
            self.assertIn(f"-dont_use {pat}", gate)
        self.assertIn("-min_net_size 5", synth.clock_gating_lines("/l.lib", 5)[3])

    def test_yosys_version_gate(self):
        from types import SimpleNamespace
        from unittest import mock
        from sipath import synth
        self.assertEqual(synth.yosys_version("Yosys 0.68+ (git sha1 a5af9d690, Release)"), (0, 68))
        self.assertEqual(synth.yosys_version("Yosys 0.9 (git sha1 1979e0b)"), (0, 9))
        self.assertIsNone(synth.yosys_version("command not found"))
        td = tempfile.mkdtemp()
        self.addCleanup(_rmtree, td)
        ctx = SimpleNamespace(outputs={}, path=lambda n: os.path.join(td, n))
        for text, ok in (("Yosys 0.45 (git sha1 9ed031d)", False), ("Yosys 0.46 (git sha1 e97731b)", True),
                         ("Yosys 0.68+ (git sha1 a5af9d690)", True), ("", False)):
            with self.subTest(text=text), mock.patch.object(synth.yosys, "command", lambda *a, **k: text):
                if ok:
                    synth._require_clockgate(ctx)
                    self.assertEqual(ctx.outputs["clock_gating"]["yosys"], text)
                else:
                    with self.assertRaisesRegex(RuntimeError, "clock_gating needs Yosys 0.46 or later"):
                        synth._require_clockgate(ctx)

    def test_icg_is_checked_as_an_enable(self):
        from sipath import synth
        td, lib, net = self._files()
        self.assertEqual(synth.clock_gate_cells([lib]), {"icg": "latch_posedge"})
        out, n = synth.ungate_for_equivalence(net, [lib], os.path.join(td, "e.v"))
        self.assertEqual(n, 1)
        with open(out) as fh:
            text = fh.read()
        self.assertNotIn("icg g (", text)  # the ICG goes; its flops load GATE ? D : Q on the ICG's clock
        self.assertNotIn(".CLK(gclk", text)
        self.assertIn("\\q_reg[0]  (.CLK(clk ), .D(cg_d_0), .RESET_B(rst_n), .Q(q));", text)
        self.assertIn("\\$_MUX_ cg_mux_0 (.A(q ), .B(d[0] ), .S(en ), .Y(cg_d_0));", text)
        # only the inverted state comes out: the mux holds its inverse
        self.assertIn("\\$_NOT_ cg_not_1 (.A(qn ), .Y(cg_q_1));", text)
        self.assertIn("\\$_MUX_ cg_mux_1 (.A(cg_q_1 ), .B(\\d[1] ), .S(en ), .Y(cg_d_1));", text)
        self.assertIn("qn_reg (.CLK(clk ), .D(cg_d_1), .Q_N(qn));", text)
        self.assertIn("r_reg (.CLK(clk), .D(en)", text)  # an ungated flop is untouched
        self.assertLess(text.index("wire cg_d_0;"), text.index("icg g:"))  # declared before the instances
        from sipath.netlist import read_verilog
        self.assertEqual({i.cell for i in read_verilog(out, "t").instances},
                         {"dff", "dffn", "$_MUX_", "$_NOT_"})

    def test_bit_aliases_preserve_enable_and_validate_all_sinks(self):
        from pathlib import Path
        from sipath import synth
        td, lib, net = self._files()
        src = self.NET.replace("wire gclk;", "wire gclk, alias1; wire [1:0] bus; wire \\bus[1] ; "
                               "assign alias1 = gclk; assign bus = {alias1, clk};")
        src = src.replace(".CLK(gclk), .D(d[0])", ".CLK(bus[1]), .D(d[0])")
        for extra, why in (("", None), ("icg g2 (.CLK(bus[1]), .GATE(en), .GCLK(second));", "clocked by another"),
                           ("icg g2 (.CLK(clk), .GATE(alias1), .GCLK(second));", "control pin"),
                           ("assign r = bus[1];", "module port"), ("assign alias1 = en;", "multiple drivers"),
                           ("buf observe (.A(bus[1]), .X(other));", "reaches observe")):
            with self.subTest(extra=extra):
                Path(net).write_text(src % (extra + " buf \\trace//independent  (.A(\\bus[1] ), .X(separate));"))
                out = os.path.join(td, "checked.v")
                if why:
                    with self.assertRaisesRegex(RuntimeError, why):
                        synth.ungate_for_equivalence(net, [lib], out)
                else:
                    self.assertEqual(synth.ungate_for_equivalence(net, [lib], out), (out, 1))
                    text = Path(out).read_text()
                    self.assertIn(".CLK(clk ), .D(cg_d_0)", text)
                    self.assertIn(".B(d[0] ), .S(en )", text)
                    self.assertIn("buf \\trace//independent  (.A(\\bus[1] )", text)

    def test_what_the_enable_model_does_not_cover_is_refused(self):
        from sipath import synth
        td, lib, net = self._files(extra="")
        with open(net) as fh:
            plain = fh.read().replace("icg g (.CLK(clk), .GATE(en), .GCLK(gclk));", "")
        with open(net, "w") as fh:
            fh.write(plain)
        self.assertEqual(synth.ungate_for_equivalence(net, [lib], os.path.join(td, "e.v")), (net, 0))  # none
        for kind, extra, why in (
                ("latch_posedge_precontrol", "", "not a latch-based ICG"),  # a scan-enable ICG
                ("latch_posedge", "buf b (.A(gclk), .X(r2));", "reaches b \\(buf\\) pin A"),
                ("latch_posedge", "icg g2 (.CLK(gclk), .GATE(en), .GCLK(g2clk));", "clocked by another")):
            with self.subTest(kind=kind, extra=extra):
                td, lib, net = self._files(kind, extra)
                with self.assertRaisesRegex(RuntimeError, why):
                    synth.ungate_for_equivalence(net, [lib], os.path.join(td, "e.v"))


class BlackboxModels(unittest.TestCase):
    """Black-box Liberty models written from a macro's LEF (opt-in)."""
    DAC = DAC_LEF

    def test_model_from_lef(self):
        from sipath import blackbox
        from sipath.synth import _liberty_cells
        text, rep = blackbox.liberty("sky130_ef_ip__rdac3v_8bit", self.DAC, {"^dvdd$": "VDD", "^dvss$": "VSS"})
        self.assertIn('bus ("b") { bus_type : bus_7_0; direction : input;', text)
        self.assertIn('pin ("out") { direction : output;', text)
        self.assertNotIn('"dvdd"', text)  # supplies (and LEF USE POWER/GROUND) are left out
        self.assertNotIn("timing ()", text)  # no timing arcs
        self.assertEqual(sorted(rep["power_pins_left_out"]), ["avdd", "avss", "dvdd", "dvss"])
        self.assertEqual(rep["direction_assumed_inout"], [])
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(os.path.join(d, "m.lib"), "w") as fh:
            fh.write(text)
        self.assertEqual(_liberty_cells([os.path.join(d, "m.lib")]), {"sky130_ef_ip__rdac3v_8bit": False})

    def test_missing_direction_is_reported(self):
        from sipath import blackbox
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        lef = os.path.join(d, "x.lef")
        with open(lef, "w") as fh:
            fh.write("MACRO X\n  SIZE 10 BY 20 ;\n  PIN A\n  END A\n  PIN D[1]\n    DIRECTION OUTPUT ;\n  END D[1]\n"
                     "  PIN D[3]\n    DIRECTION OUTPUT ;\n  END D[3]\n  PIN VPWR\n  END VPWR\nEND X\n")
        text, rep = blackbox.liberty("X", lef, {"^VPWR$": "VDD"})
        self.assertEqual(rep["direction_assumed_inout"], ["A"])
        self.assertIn("area : 200.000;", text)
        self.assertIn('pin ("D[1]")', text)  # D[1], D[3]: not a contiguous bus, kept as single pins
        self.assertNotIn("bus (", text)

    def test_opt_in_rules(self):
        from sipath import blackbox
        d = Design("t", "t", "n.v", "s.sdc", "die", macros=[Macro(inst="u_a", lef=self.DAC),
                                                          Macro(inst="u_b", lef=self.DAC, lib="b.lib"),
                                                          Macro(inst="u_c", lef=self.DAC, auto_blackbox=False),
                                                          Macro(inst="u_d", lef=self.DAC, auto_blackbox=True)])
        self.assertEqual([blackbox.wanted(d, m) for m in d.macros], [False, False, False, True])  # off by default
        d.auto_blackbox = True
        self.assertEqual([blackbox.wanted(d, m) for m in d.macros], [True, False, False, True])
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        made = blackbox.generate(d, types.SimpleNamespace(voltages={"VDD": 1.8}), out)
        self.assertEqual(sorted(made), ["u_a", "u_d"])
        self.assertTrue(d.macros[0].lib.endswith("sky130_ef_ip__rdac3v_8bit.blackbox.lib"))
        self.assertEqual(d.macros[1].lib, "b.lib")  # a given lib is never replaced


class Plugins(unittest.TestCase):
    """Extension points (sipath.registry) with the example plugin, on stand-in sessions."""

    @classmethod
    def setUpClass(cls):
        from sipath import registry
        registry.load_plugins(["sipath.examples.plugin_example"])

    @classmethod
    def tearDownClass(cls):  # the registry is global: later tests see the built-ins only
        from sipath import params, registry, scores, steps
        steps.STEPS.pop("cell_census", None)
        params.STEP_PARAMS.pop("cell_census", None)
        params.DECLARED.pop("cell_census", None)
        scores.SCORES.pop("fewest_cells", None)
        registry.CHECKS.pop("cell_budget", None)
        registry.EXTENSIONS.pop("example", None)
        registry.REPORT_SECTIONS.pop("Cell census", None)
        for k in [k for k in registry.SUPPLY_ADAPTERS if "listed_shapes" in k or k.startswith("sipath.tests")]:
            registry.SUPPLY_ADAPTERS.pop(k)
        registry._LOADED.discard("sipath.examples.plugin_example")
        sys.modules.pop("sipath.examples.plugin_example", None)  # a later load registers again
        registry._refresh_signoff_params()

    def test_registered_things_join_the_builtins(self):
        from sipath import params, registry, scores, steps
        from sipath.mcp_server import Server, tools
        self.assertIn("cell_census", steps.STEPS)
        steps.check_params("cell_census", [{"prefix": "u_core."}])
        with self.assertRaisesRegex(ValueError, "cell_census.prefix: expected str"):
            steps.check_params("cell_census", [{"prefix": 3}])
        self.assertIn("fewest_cells", scores.SCORES)
        self.assertIn("cell_budget", params.DECLARED["signoff"]["checks"].choices)  # signoff accepts it
        self.assertIn("cell_census", next(t for t in tools() if t["name"] == "describe_step")["inputSchema"]
                      ["properties"]["step"]["enum"])
        step = next(t for t in tools() if t["name"] == "run_step")["inputSchema"]["properties"]["step"]
        self.assertIn("cell_census", step["description"])
        self.assertNotIn("enum", step)  # a design file may name a step itself (#781)
        self.assertIn("prefix", Server().call("describe_step", {"step": "cell_census"})["cell_census"]["properties"])
        self.assertEqual(registry.loaded()["plugins"], ["sipath.examples.plugin_example"])
        with self.assertRaises(registry.RegistryError):  # no silent override
            registry.register_step("place", lambda ctx: None)

    def test_a_plugin_step_is_selected_by_its_own_score(self):
        """#158: auto knows only sipath's metrics; a step registered with score= is selected by it when the flow
        names none (the flow's own score still wins), and one without it ends with "no score"."""
        from sipath import params, registry, scores, steps
        from sipath.scheduler import StepFailed

        def done(m):
            return m.get("t158_done")

        def mine(ctx):
            ctx.metrics["t158_done"] = 1

        def unscored(ctx):
            ctx.metrics["t158_done"] = 1

        registry.register_score(done, "t158_done")
        registry.register_step("t158_step", mine, score="t158_done")
        registry.register_step("t158_plain", unscored)
        for k in ("t158_step", "t158_plain"):
            self.addCleanup(steps.STEPS.pop, k, None)
            self.addCleanup(params.STEP_PARAMS.pop, k, None)
            self.addCleanup(params.DECLARED.pop, k, None)
        self.addCleanup(scores.SCORES.pop, "t158_done", None)
        with self.assertRaisesRegex(registry.RegistryError, "score must be a score's name"):
            registry.register_step("t158_bad", lambda ctx: None, score=3)
        with tempfile.TemporaryDirectory() as td:
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                     demo.fake_factory(), validate_inputs=False)
            r = f.step("t158_step", steps.STEPS["t158_step"])
            self.assertEqual((r.selected.id, r.selected.metrics["t158_done"]), ("t158_step.0", 1))
            with self.assertRaisesRegex(StepFailed, "no score"):
                f.step("t158_plain", steps.STEPS["t158_plain"], parent=r.selected)
        with tempfile.TemporaryDirectory() as td:
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                     demo.fake_factory(), validate_inputs=False)
            with self.assertRaisesRegex(StepFailed, "no score"):  # the flow's score wins over the step's
                f.step("t158_step", steps.STEPS["t158_step"], score="setup_wns")

    def test_a_tool_step_mounts_what_it_reads(self):
        """#159: sipath.tools.run.mount and run_tool(mounts=) make extra host paths visible to the step's tools."""
        from sipath.tools import run as tr
        seen = []

        class R:
            kind = "docker"
            mounts = []

            def mount(self, *paths):
                self.mounts += list(paths)
                return self

            def tool_command(self, workdir, args, **kw):
                seen.append(list(self.mounts))
                return ["/bin/sh", "-c", "exit 0"]

        with tempfile.TemporaryDirectory() as td:
            models = os.path.join(td, "models")
            os.makedirs(models)
            ctx = types.SimpleNamespace(runner=R(), session=None, dir=td, config=None, processes=None)
            tr.run_tool(ctx, ["atpg"], os.path.join(td, "a.log"), mounts=[models])
            self.assertEqual(seen, [[models]])  # mounted before the command was built
            self.assertIs(tr.mount(ctx, "rel/dir"), ctx.runner)
            self.assertEqual(ctx.runner.mounts[-1], os.path.abspath("rel/dir"))
            with self.assertRaisesRegex(tr.ToolFailed, "needs a real runner"):
                tr.mount(types.SimpleNamespace(runner=None, session=None), td)

    def test_design_file_loads_plugins_and_checks_extensions(self):
        from sipath import designfile, schema
        base = {"name": "t", "top": "t", "mode": "macro", "pdk": "sky130A", "netlist": "n.v", "sdc": "s.sdc",
                "floorplan_def": "f.def", "plugins": ["sipath.examples.plugin_example"]}
        d = designfile.design_from_dict(dict(base, extensions={"example": {"max_cells": 10}}), "/x")
        self.assertEqual(d.extensions["example"]["max_cells"], 10)
        with self.assertRaisesRegex(ValueError, "extensions.example.max_cells: expected int"):
            schema.validate(dict(base, extensions={"example": {"max_cells": "ten"}}))
        with self.assertRaisesRegex(ValueError, "extensions.nosuch: no plugin registered"):
            schema.validate(dict(base, extensions={"nosuch": {}}))
        with self.assertRaisesRegex(ValueError, "plugin 'no.such.module' could not be imported"):
            designfile.design_from_dict(dict(base, plugins=["no.such.module"]), "/x")

    def test_a_macro_names_a_supply_adapter_that_resolves(self):
        from sipath import designfile, fingerprint, registry
        base = {"name": "t", "top": "t", "mode": "macro", "pdk": "sky130A", "netlist": "n.v", "sdc": "s.sdc",
                "floorplan_def": "f.def", "plugins": ["sipath.examples.plugin_example"]}
        mac = {"inst": "u_adc", "lef": "a.lef", "supply_adapter": "listed_shapes",
               "supply_adapter_options": {"pins": {"vccd1": []}}}
        d = designfile.design_from_dict(dict(base, macros=[mac]), "/x")
        self.assertEqual((d.macros[0].supply_adapter, d.macros[0].supply_adapter_options),
                         ("listed_shapes", {"pins": {"vccd1": []}}))
        self.assertIn("listed_shapes", registry.loaded()["supply_adapters"])
        # module:function also resolves (and registers under that name)
        ref = "sipath.examples.plugin_example:listed_shapes"
        d2 = designfile.design_from_dict(dict(base, macros=[dict(mac, supply_adapter=ref)]), "/x")
        self.assertIs(registry.resolve_supply_adapter(d2.macros[0].supply_adapter), registry.SUPPLY_ADAPTERS["listed_shapes"])
        for bad, msg in (({"supply_adapter": "nosuch"}, r"macro u_adc: supply adapter 'nosuch': not registered"),
                         ({"supply_adapter": "no.such:fn"}, r"macro u_adc: supply adapter 'no.such:fn' could not be imported"),
                         ({"supply_adapter": None}, r"macro u_adc: supply_adapter_options without a supply_adapter")):
            with self.assertRaisesRegex(ValueError, msg):
                designfile.design_from_dict(dict(base, macros=[dict(mac, **bad)]), "/x")
        with self.assertRaisesRegex(registry.RegistryError, "already registered"):  # no silent override
            registry.register_supply_adapter("listed_shapes", lambda req: None)
        # the adapter's code is in the run's identity: an edit to it draws other wiring
        code = fingerprint.supply_adapter_code(d)
        self.assertRegex(code["u_adc"], r"^sipath\.examples\.plugin_example:listed_shapes@[0-9a-f]{16}$")
        self.assertEqual(fingerprint.supply_adapter_code(Design("t", "t", "n.v", "s.sdc", "macro")), {})
        self.assertIn("a macro's supply adapter changed",
                      fingerprint.changes({"supply_adapters": code}, {"supply_adapters": {"u_adc": "x@0"}}))

    def test_signoff_identity_includes_only_active_checker_implementations(self):
        """#258: a registration module can stay unchanged as the installed checker evolves."""
        import importlib
        import sysconfig
        from pathlib import Path
        from unittest.mock import patch
        from sipath import registry, steps
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td, "check258")
            pkg.mkdir()
            (pkg / "__init__.py").write_text("from .rules import check\n")
            rules, helper = pkg / "rules.py", pkg / "helper.py"
            rules.write_text("from .helper import ok\ndef check(ctx, summary): return {'pass': ok}\n")
            helper.write_text("ok = True\n")
            sys.path.insert(0, td)
            self.addCleanup(sys.path.remove, td)
            self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if m.startswith("check258")])
            plugin = importlib.import_module("check258")
            fn = steps.STEPS["signoff"]
            def identities():
                return [Flow._step_code(fn, "audit", [{"checks": [c]}]) for c in ("custom258", "drc")]
            with patch.dict(registry.CHECKS, custom258=registry.SignoffCheck(plugin.check, True)), patch.object(
                    sysconfig, "get_paths", return_value={**sysconfig.get_paths(), "purelib": td}):
                before, other = identities()
                helper.write_text("ok = False\n")
                after, same = identities()
                self.assertNotEqual(before, after)
                self.assertEqual(other, same)
                rules.write_text("def check(ctx, summary): return {'pass': False}\n")
                self.assertNotEqual(after, identities()[0])

    def test_wraps_tracks_decorator_module_and_captured_policy(self):
        import importlib
        from pathlib import Path
        from sipath.fingerprint import step_code
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td, "check338")
            pkg.mkdir()
            (pkg / "__init__.py").write_text("")
            (pkg / "measure.py").write_text("def margin(): return 12\n")
            (pkg / "gate.py").write_text(
                "from functools import wraps\nfrom .policy import LIMIT\n"
                "def gate(fn, offset, extra):\n"
                "    @wraps(fn)\n"
                "    def wrapped(*, add=extra): return fn() >= LIMIT + offset + add\n"
                "    return wrapped\n")
            policy = pkg / "policy.py"
            policy.write_text("LIMIT = 10\n")
            sys.path.insert(0, td)
            self.addCleanup(sys.path.remove, td)
            self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if m.startswith("check338")])
            gate = importlib.import_module("check338.gate").gate
            target = importlib.import_module("check338.measure").margin

            def identity(offset=0, extra=0):
                return step_code(gate(target, offset, extra))

            original = identity()
            self.assertEqual(original, identity())
            self.assertNotEqual(original, identity(2))
            self.assertNotEqual(original, identity(extra=2))
            opaque = object()
            self.assertNotEqual(identity(opaque), identity(opaque))
            policy.write_text("LIMIT = 15\n")
            self.assertNotEqual(original, identity())

    def test_registered_tool_step_rechecks_bound_policy_on_resume(self):
        from sipath import registry, steps, params
        def threshold(limit, default=0, extra=0):
            def gate(ctx, offset=default, *, margin=extra):
                evidence = ctx.path("measurement.txt")
                with open(evidence, "w") as stream:
                    stream.write("12")
                status = "passed" if 12 >= limit + offset + margin else "failed"
                ctx.metrics["wns"] = 0.0
                ctx.outputs.update(checkpoint=evidence, checks={"release_margin": {
                    "status": status, "required": True, "evidence": [evidence]}})
            return gate

        def run(fn, resume=True):
            registry.register_step("gate390", fn, tool=True, requires=(), provides=(), replace=True)
            f = ResumeIntegrity().flow(td, resume=resume)
            try:
                a = f.step("release", fn, score="setup_wns").selected
                return a.resumed, f.verification()["checks"]["release_margin"]["status"]
            finally:
                f.close()

        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.dict(steps.STEPS), \
                unittest.mock.patch.dict(params.STEP_PARAMS), unittest.mock.patch.dict(params.DECLARED):
            self.assertEqual(run(threshold(10), False), (False, "passed"))
            self.assertEqual(run(threshold(10)), (True, "passed"))
            self.assertEqual(run(threshold(15)), (False, "failed"))
            self.assertEqual(run(threshold(15, -4)), (False, "passed"))
            self.assertEqual(run(threshold(15, -4, 2)), (False, "failed"))
            opaque = threshold(object())
            registry.register_step("gate390", opaque, tool=True, replace=True)
            self.assertNotEqual(Flow._step_code(opaque, "release", [{}]), Flow._step_code(opaque, "release", [{}]))

    def test_plain_checker_identity_includes_captured_policy_and_defaults(self):
        import functools
        from sipath import registry, steps

        def gate(limit, default=0, extra=0):
            def check(ctx, summary, offset=default, *, margin=extra):
                return {"pass": 12 >= limit + offset + margin}
            return check

        def identity(fn, enabled=True):
            with unittest.mock.patch.dict(registry.CHECKS, margin=registry.SignoffCheck(fn, True)):
                return Flow._step_code(steps.signoff, "audit", [{"checks": ["margin" if enabled else "drc"]}])

        self.assertEqual(identity(gate(10)), identity(gate(10)))
        for fn in [gate(15), gate(10, 1), gate(10, extra=1)]:
            self.assertNotEqual(identity(gate(10)), identity(fn))
            self.assertEqual(identity(gate(10), False), identity(fn, False))
        self.assertNotEqual(identity(functools.partial(gate(10))), identity(functools.partial(gate(15))))

        class Policy:
            def check(self, ctx, summary):
                return {"pass": True}

        for opaque in [gate(object()), Policy().check]:
            self.assertNotEqual(identity(opaque), identity(opaque))

    def test_partial_checker_tracks_target_and_bound_values(self):
        import functools
        import importlib
        from pathlib import Path
        from sipath import fingerprint, registry, steps
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td, "check313")
            pkg.mkdir()
            (pkg / "__init__.py").write_text("from .rules import margin\n")
            rules = pkg / "rules.py"
            rules.write_text("def margin(ctx, summary, threshold): return {'pass': 15 >= threshold}\n")
            sys.path.insert(0, td)
            self.addCleanup(sys.path.remove, td)
            self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if m.startswith("check313")])
            check = importlib.import_module("check313").margin
            def identity(limit):
                fn = functools.partial(check, threshold=limit)
                with unittest.mock.patch.dict(registry.CHECKS, margin=registry.SignoffCheck(fn, True)):
                    return Flow._step_code(steps.signoff, "audit", [{"checks": ["margin"]}])
            before = identity(10)
            self.assertEqual(before, identity(10))
            self.assertNotEqual(before, identity(20))
            self.assertNotEqual(identity(object()), identity(object()))
            wrapped = functools.wraps(check)(lambda *args: check(*args))
            old_wrapper = fingerprint.step_code(wrapped)
            rules.write_text("def margin(ctx, summary, threshold): return {'pass': 5 >= threshold}\n")
            self.assertNotEqual(before, identity(10))
            self.assertNotEqual(old_wrapper, fingerprint.step_code(wrapped))

    def test_an_edited_helper_module_changes_the_code_identity(self):
        """#104: a supply adapter (or plugin step) importing a helper module of its own: an edit to the helper
        changes the code identity (it drew other wiring and resume reused the old connections). Only the user's
        modules are followed, not the standard library's."""
        import importlib
        import sys
        from pathlib import Path
        from sipath import fingerprint
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td, "adapters104")
            (pkg / "sub").mkdir(parents=True)
            for f in ("__init__.py", "sub/__init__.py"):
                (pkg / f).write_text("")
            (pkg / "ad.py").write_text("import json\nfrom . import helper\nfrom .sub import deep\n"
                                       "def adapter(req):\n    from .lazy import width\n    return width\n")
            (pkg / "lazy.py").write_text("raise RuntimeError('fingerprinting executed a helper')\nwidth = 1\n")
            (pkg / "helper.py").write_text("def width():\n    return 0.3\n")
            (pkg / "sub" / "deep.py").write_text("X = 1\n")
            sys.path.insert(0, td)
            self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if m.startswith("adapters104")])
            self.addCleanup(sys.path.remove, td)
            mod = importlib.import_module("adapters104.ad")
            files = fingerprint.local_module_files(mod.__file__, "adapters104.ad")
            self.assertEqual([os.path.relpath(f, os.path.realpath(td)) for f in files],
                             ["adapters104/__init__.py", "adapters104/ad.py", "adapters104/helper.py",
                              "adapters104/lazy.py", "adapters104/sub/__init__.py", "adapters104/sub/deep.py"])
            self.assertNotIn("adapters104.lazy", sys.modules)
            before = fingerprint.step_code(mod.adapter)
            for f in ("helper.py", "sub/deep.py", "lazy.py"):
                with self.subTest(f=f):
                    text = (pkg / f).read_text()
                    (pkg / f).write_text(text + "# min width 0.5\n")
                    self.assertNotEqual(fingerprint.step_code(mod.adapter), before)
                    (pkg / f).write_text(text)
            self.assertEqual(fingerprint.step_code(mod.adapter), before)

    def test_a_step_depends_on_what_it_imports_not_its_whole_package(self):
        """#221: a package whose __init__ imports every step module (``from . import a, b``): a step's code identity
        covers its own module, what it imports (lazily too, before it ran) and the package's __init__ as a file, not
        the other steps' modules; a name taken from the package itself (``from pkg import f``, ``import pkg``, ``*``)
        still follows the __init__ and what it imports."""
        import importlib
        import sys
        from pathlib import Path
        from sipath import fingerprint
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td, "plug221")
            (pkg / "sub").mkdir(parents=True)
            files = {"__init__.py": "def shared():\n    return 1\n\n"
                                    "from . import step_a, step_b, step_c, step_d  # noqa: E402 - registration\n",
                     "step_a.py": "from . import helper\ndef a(ctx):\n    from .lazy import g\n    return g()\n",
                     "step_b.py": "import plug221.sub.deep\ndef b(ctx):\n    return 2\n",
                     "step_c.py": "from plug221 import shared\ndef c(ctx):\n    return shared()\n",
                     "step_d.py": "from plug221.sub import *\ndef d(ctx):\n    return 4\n",
                     "helper.py": "X = 1\n", "lazy.py": "def g():\n    return 3\n",
                     "sub/__init__.py": "from . import other\n", "sub/deep.py": "Y = 1\n", "sub/other.py": "Z = 1\n"}
            for f, text in files.items():
                (pkg / f).write_text(text)
            sys.path.insert(0, td)
            self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if m.startswith("plug221")])
            self.addCleanup(sys.path.remove, td)

            def deps(name):
                mod = importlib.import_module(f"plug221.{name}")
                return [os.path.relpath(f, os.path.realpath(str(pkg)))
                        for f in fingerprint.local_module_files(mod.__file__, mod.__name__)]
            self.assertEqual(deps("step_a"), ["__init__.py", "helper.py", "lazy.py", "step_a.py"])
            self.assertNotIn("plug221.lazy", sys.modules)  # read, not run
            self.assertEqual(deps("step_b"), ["__init__.py", "step_b.py", "sub/__init__.py", "sub/deep.py"])
            everything = sorted(files)
            self.assertEqual(deps("step_c"), everything)  # shared lives in __init__, which imports every step
            self.assertEqual(deps("step_d"), ["__init__.py", "step_d.py", "sub/__init__.py", "sub/other.py"])
            b = importlib.import_module("plug221.step_b").b
            before = fingerprint.step_code(b)
            for f, changes in (("step_a.py", False), ("helper.py", False), ("sub/deep.py", True),
                               ("__init__.py", True)):
                with self.subTest(f=f):
                    (pkg / f).write_text(files[f] + "# edited\n")
                    self.assertEqual(fingerprint.step_code(b) != before, changes)
                    (pkg / f).write_text(files[f])
            self.assertEqual(fingerprint.step_code(b), before)

    def test_the_example_adapter_draws_its_listed_shapes(self):
        from sipath import powerconnect, registry

        class Ses:
            def __init__(self):
                self.ran = []

            def run(self, tcl):
                self.ran.append(tcl)

            def value(self, tcl):
                if "getDbUnitsPerMicron" in tcl:
                    return "1000"
                if "getManufacturingGrid" in tcl:
                    return "5"
                if "getVias" in tcl:
                    return "{M1M2_PR met1 met2} {M2M3_PR met2 met3} {M3M4_PR met3 met4}"
                return ""  # no vias placed yet
        ses = Ses()
        req = powerconnect.SupplyRequest(ses, "u_adc", "vccd1", "VDD", ["met1", "met2", "met3", "met4"],
                                         (0, 0, 10 ** 6, 10 ** 6), options={"pins": {"vccd1": [
                                             {"layer": "met2", "box": [398.2, 310.0, 400.6, 310.3]},
                                             {"layer": "met2", "box": [396.0, 309.4, 398.4, 311.0], "to": "met4"}]}})
        self.assertEqual(registry.SUPPLY_ADAPTERS["listed_shapes"](req), {"ok": True, "shapes_listed": 2})
        drawn = "\n".join(ses.ran)
        self.assertIn("findLayer met2] 398200 310000 400600 310300 STRIPE", drawn)
        self.assertIn("findLayer met3] 396000 309400 398400 311000 STRIPE", drawn)  # the landing between
        self.assertIn("findVia M2M3_PR", drawn)
        self.assertIn("findVia M3M4_PR", drawn)
        self.assertNotIn("M1M2_PR", drawn)
        with self.assertRaisesRegex(ValueError, "vias go up"):
            req.draw("met3", (0, 0, 1000, 1000), "met2")
        with self.assertRaisesRegex(ValueError, "empty box"):
            req.draw("met2", (0, 0, 3, 3))

    def test_plugin_step_runs_with_variants_and_score(self):
        from sipath import steps
        with tempfile.TemporaryDirectory() as td:
            d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
            counts = iter(["120", "80"])

            def fac(w):  # each attempt's stand-in session answers the census with its own count
                return FakeSession(w, responses={"::flow_timing_prep": "placement", "set n 0": next(counts)})
            f = Flow(d, sky130hd("/p"), td, fac, validate_inputs=False)
            r = f.step("cell_census", steps.STEPS["cell_census"], variants=[{"prefix": ""}, {"prefix": "u_"}],
                       score="fewest_cells")
            self.assertEqual(sorted(a.metrics["census_cells"] for a in r.attempts), [80, 120])
            self.assertEqual(r.selected.metrics["census_cells"], 80)

    def test_signoff_check_contract(self):
        from sipath import registry
        fn = registry.CHECKS["cell_budget"]
        ctx = types.SimpleNamespace(design=types.SimpleNamespace(extensions={"example": {"max_cells": 100}}),
                                    session=FakeSession(".", responses={"llength": "150"}))
        res = fn(ctx, {})
        self.assertEqual((res["pass"], res["cells"]), (False, 150))
        ctx.design.extensions = {}
        self.assertTrue(fn(ctx, {})["pass"])


class Harnesses(unittest.TestCase):
    """Frames (sipath.harness) on the shipped OpenFrame template, without OpenROAD."""

    def setUp(self):
        from sipath import harness
        self.h = harness.get("openframe")
        self.tpl = self.h.path("template_def")
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_template_pins(self):
        from sipath.harness import parse_def_pins
        die, dbu, pins = parse_def_pins(self.tpl)
        self.assertEqual((die, dbu), ((0, 0, 3166630, 4766630), 1000))
        self.assertEqual(len(pins), 917)
        self.assertEqual(len({p["name"] for p in pins}), 887)
        vccd = [p for p in self.h.power_pins() if p["net"] == "vccd1"]
        self.assertTrue(vccd and all(p["layer"] == "met3" for p in vccd))
        self.assertTrue(any(p["rect"][2] > die[2] for p in pins))  # pins overhang the boundary

    def test_rows_only_in_the_core_region(self):
        from sipath.harness import floorplan_def
        out = floorplan_def(self.tpl, os.path.join(self.tmp, "fp.def"), "unithd", 0.46, 2.72, 40,
                            region=(1400, 1950, 1800, 2350))
        with open(out) as f:
            rows = re.findall(r"ROW ROW_(\d+) unithd (\d+) (\d+) (N|FS) DO (\d+)", f.read())
        first = -(-1950000 // 2720) * 2720  # the first row on the row grid (on the horizontal tracks)
        self.assertEqual(int(rows[0][2]), first)
        self.assertEqual(len(rows), (2350000 - first) // 2720)
        self.assertEqual([r[3] for r in rows[:3]], ["N", "FS", "N"])
        self.assertTrue(all(int(r[1]) % 460 == 0 and int(r[1]) >= 1400000 for r in rows))
        with self.assertRaisesRegex(ValueError, "empty or outside"):
            floorplan_def(self.tpl, os.path.join(self.tmp, "x.def"), "unithd", 0.46, 2.72, 40,
                          region=(0, 0, 30, 30))

    def test_pin_channels(self):
        from sipath import harness
        pdk = types.SimpleNamespace(name="sky130A", site="unithd")
        h = harness.get("openframe", {"core_region": [2900.0, 300.0, 3120.0, 4650.0]})
        out = os.path.join(self.tmp, "fp.def")
        # gpio_in[0] (east edge) is next to the region; resetb_l (south edge, x 551 um) is 2.35 mm from it
        self.assertEqual(h.floorplan(pdk, out, ["gpio_in[0]"])[1], [])
        _, ch = h.floorplan(pdk, out, ["gpio_in[0]", "resetb_l"])
        # two rows on the region's row grid at the core's bottom, from the pin under the whole region
        self.assertEqual(ch, [(-96, 540960, 3119720), (-95, 540960, 3119720)])
        with open(out) as f:
            rows = re.findall(r"ROW (ROW|PINCH)_(\d+) unithd (\d+) (\d+) (N|FS) DO (\d+)", f.read())
        self.assertEqual(rows[0][2:5], ("2900300", "301920", "N"))  # 300 um snapped up to the row grid
        self.assertTrue(all(int(r[3]) % 340 == 0 for r in rows))  # every row on met1's track grid
        self.assertEqual(rows[-2:], [("PINCH", str(len(rows) - 2), "540960", "40800", "N", "5606"),
                                     ("PINCH", str(len(rows) - 1), "540960", "43520", "FS", "5606")])
        self.assertEqual(harness.get("openframe", {"core_region": [2900.0, 300.0, 3120.0, 4650.0],
                                                   "pin_channels": False}).floorplan(pdk, out, ["resetb_l"])[1], [])
        # beside the region (west, at its heights): up to it, never over its rows, a strap pitch long
        die, dbu, _ = harness.parse_def_pins(self.tpl)
        ch = harness.pin_channels([(0, 1000000)], die, dbu, 0.46, 2.72, 40, (2900, 300, 3120, 4650), 300,
                                  min_len=213.1)
        self.assertEqual([k for k, _, _ in ch], [256, 257])
        self.assertTrue(all(a == 40020 and b <= 2895300 for _, a, b in ch))

    def test_pin_repeater_path(self):
        from sipath.steps.place import _along
        path = [(551, 0), (551, 44), (3000, 44), (3000, 2300), (3100, 2300)]  # pin, channel, region, loads
        self.assertEqual(_along(path, 0), (551, 0))
        self.assertEqual(_along(path, 44 + 1000), (1551, 44))
        self.assertEqual(_along(path, 44 + 2449 + 256), (3000, 300))
        self.assertEqual(_along(path, 10 ** 6), (3100, 2300))

    def test_drv_upsize_next_drive_strength(self):
        from sipath.eco import upsize
        cells = ["lib__clkbuf_1", "lib__clkbuf_2", "lib__clkbuf_4", "lib__clkbuf_16", "lib__clkinv_2", "lib__o211ai_4"]
        self.assertEqual(upsize("lib__clkbuf_1", cells), "lib__clkbuf_2")
        self.assertEqual(upsize("lib__clkbuf_2", cells, lambda c: c.endswith("_4")), "lib__clkbuf_16")
        self.assertIsNone(upsize("lib__clkbuf_16", cells))
        self.assertIsNone(upsize("lib__o211ai_2", cells, lambda c: c == "lib__o211ai_4"))  # excluded: none

    # an integrated clock gate as sky130 describes it: GCLK has a state_function over a statetable, no function
    ICG = '''cell ("lib__dlclkp_%d") {
        clock_gating_integrated_cell : "latch_posedge";
        pg_pin ("VPWR") { pg_type : "primary_power"; }
        pin ("CLK") { clock_gate_clock_pin : "true"; direction : "input"; }
        pin ("GATE") { clock_gate_enable_pin : "true"; direction : "input"; }
        pin ("GCLK") { clock_gate_out_pin : "true"; direction : "output";
            power_down_function : "(!VPWR + VGND)"; state_function : "(CLK*M0)"; }
        pin ("M0") { direction : "internal"; internal_node : "M0"; }
        statetable ("CLK GATE","M0") { table : "L L : - : L,L H : - : H,H - : - : N"; }
    }'''

    def _icg_lib(self, variants):
        """{name: (statetable table, clock gating kind)} -> a CellLibrary, as liberty.query() builds it."""
        from sipath.liberty import CellLibrary, state_attributes
        data = {}
        for name, (table, kind) in variants.items():
            text = self.ICG.replace("lib__dlclkp_%d", name).replace("L L : - : L,L H : - : H,H - : - : N", table)
            text = text.replace("latch_posedge", kind)
            pins = {p: {"direction": "input", "function": ""} for p in ("CLK", "GATE")}
            pins["GCLK"] = {"direction": "output", "function": ""}
            for pin, attrs in state_attributes(text).items():
                pins[pin].update(attrs)
            data[name] = {"pins": pins}
        return CellLibrary.from_dict(data)

    def test_clock_gate_sizes_compare_equal_by_their_statetable(self):
        """#36: dlclkp_1 -> dlclkp_2 is a resize the equivalence check accepts; a different table is not."""
        from sipath.equiv import EquivalenceError, check
        from sipath.netlist import parse_verilog
        table = "L L : - : L,L H : - : H,H - : - : N"
        lib = self._icg_lib({"lib__dlclkp_1": (table, "latch_posedge"), "lib__dlclkp_2": (table, "latch_posedge"),
                             "lib__dlclkn_1": ("L L : - : H,L H : - : L,H - : - : N", "latch_posedge"),
                             "lib__dlclkq_1": (table, "latch_negedge")})

        def net(cell):
            return parse_verilog(f"module t (clk, en, gclk); input clk, en; output gclk;\n"
                                 f"  {cell} u_cg (.CLK(clk), .GATE(en), .GCLK(gclk));\nendmodule")
        self.assertEqual(lib["lib__dlclkp_1"].pins["GCLK"]["state_function"], "(CLK*M0)")
        self.assertEqual(lib["lib__dlclkp_1"].pins["GCLK"]["clock_gate"], "latch_posedge")
        self.assertFalse(lib["lib__dlclkp_1"].opaque)
        check(net("lib__dlclkp_1"), net("lib__dlclkp_2"), lib)  # accepted
        for other in ("lib__dlclkn_1", "lib__dlclkq_1"):  # another table, another gating kind: rejected
            with self.assertRaisesRegex(EquivalenceError, "function lib__dlclkp_1 -> " + other):
                check(net("lib__dlclkp_1"), net(other), lib)
        # the issue's reproduction: with no state attributes the output stays opaque and the resize is refused
        from sipath.liberty import CellLibrary
        pins = {"CLK": {"direction": "input", "function": ""}, "GATE": {"direction": "input", "function": ""},
                "GCLK": {"direction": "output", "function": ""}}
        bare = CellLibrary.from_dict({f"lib__dlclkp_{k}": {"pins": pins} for k in (1, 2)})
        self.assertTrue(bare["lib__dlclkp_1"].opaque)
        with self.assertRaises(EquivalenceError):
            check(net("lib__dlclkp_1"), net("lib__dlclkp_2"), bare)

    def test_drv_upsize_leaves_a_resize_the_check_would_reject(self):
        from unittest import mock
        from sipath import eco
        from sipath.liberty import CellLibrary
        table = "L L : - : L,L H : - : H,H - : - : N"
        lib = self._icg_lib({"lib__dlclkp_1": (table, "latch_posedge"), "lib__dlclkp_2": (table, "latch_posedge")})
        opaque = {"CLK": {"direction": "input", "function": ""}, "GCLK": {"direction": "output", "function": ""}}
        lib.cells.update(CellLibrary.from_dict({f"lib__odd_{k}": {"pins": opaque} for k in (1, 2)}).cells)
        drivers = [("u_cg", "lib__dlclkp_1", sorted(lib.cells)), ("u_odd", "lib__odd_1", sorted(lib.cells))]
        ctx = types.SimpleNamespace(session=None, outputs={}, pdk=types.SimpleNamespace(
            dont_use=[], excluded=lambda c, pats: False), design=types.SimpleNamespace(dont_use=[]))
        with mock.patch.object(eco.eco_ops, "report_slew_cap_violators"), \
                mock.patch.object(eco, "drv_drivers", return_value=drivers), \
                mock.patch.object(eco, "drv_margins", return_value={}), \
                mock.patch.object(eco.liberty, "query", return_value=lib), \
                mock.patch.object(eco.eco_ops, "replace_with_lib_cell") as rep:
            self.assertEqual(eco.drv_upsize(ctx, "r.rpt"), [["u_cg", "lib__dlclkp_1", "lib__dlclkp_2"]])
        rep.assert_called_once_with(None, "u_cg", "lib__dlclkp_2")
        self.assertEqual(ctx.outputs["drv_unsized"], [["u_odd", "lib__odd_1", "lib__odd_2"]])

    def test_drv_passes_run_while_violations_remain(self):
        """route_repair again (fresh process, <step>_2 ...) from the selection while slew/cap violations remain,
        up to drv_passes in all, only with drv_sizing (aes at 10 ns: 2, then 8 on one net, then 0)."""
        from sipath import designfile

        def run(first, later, **params):
            calls, later = [], list(later)

            class Flow:
                def _resolve(self, fn, name, p):
                    return {"drv_passes": 3, **params, **p}

                def step(self, name, fn, parent, variants):
                    calls.append((name, parent.metrics, variants))
                    return types.SimpleNamespace(selected=types.SimpleNamespace(metrics=later.pop(0),
                                                                                params=variants[0]))
            r = types.SimpleNamespace(selected=types.SimpleNamespace(metrics=first, params={"drv_sizing": True}))
            return designfile.drv_passes(Flow(), "route_repair", None, r), calls
        r, calls = run({"drv_slew": 2}, [{"drv_slew": 8}, {"drv_slew": 0, "drv_cap": 0}])
        self.assertEqual([(n, v) for n, _, v in calls], [("route_repair_2", [{"drv_sizing": True}]),
                                                         ("route_repair_3", [{"drv_sizing": True}])])
        self.assertEqual(r.selected.metrics, {"drv_slew": 0, "drv_cap": 0})
        r, calls = run({"drv_cap": 1}, [{"drv_slew": 3}, {"drv_slew": 1}], drv_passes=2)
        self.assertEqual(len(calls), 1)  # two passes in all: the first and route_repair_2
        self.assertEqual(run({"drv_slew": 0, "drv_cap": 0}, [])[1], [])  # clean: no pass
        r = types.SimpleNamespace(selected=types.SimpleNamespace(metrics={"drv_slew": 5}, params={}))
        flow = types.SimpleNamespace(_resolve=lambda fn, name, p: {"drv_sizing": False, "drv_passes": 3})
        self.assertIs(designfile.drv_passes(flow, "route_repair", None, r), r)  # drv_sizing off: one pass

    def test_no_drv_pass_after_repair_that_did_nothing(self):
        """#126: violations left by a selection that ran with rounds 0 (repair off, also when a retry chose it),
        or whose repair changed no cell, schedule no route_repair_2: a repeat would leave the same ones. A pass
        that changed cells still gets the next one."""
        from sipath import designfile

        def run(params, outputs, later_outputs=None):
            calls = []

            class Flow:
                def _resolve(self, fn, name, p):
                    return {"drv_passes": 3, "rounds": 2, **p}

                def step(self, name, fn, parent, variants):
                    calls.append(name)
                    return types.SimpleNamespace(selected=types.SimpleNamespace(
                        metrics={"drv_slew": 507}, params=variants[0], outputs=later_outputs or outputs))
            r = types.SimpleNamespace(selected=types.SimpleNamespace(metrics={"drv_slew": 507},
                                                                     params={"drv_sizing": True, **params},
                                                                     outputs=outputs))
            designfile.drv_passes(Flow(), "route_repair", None, r)
            return calls
        off = {"post_route_repair": {"rounds": [{"wns": 4.0, "whs": 0.1,
                                                 "note": "post-route timing repair off (rounds 0)"}]}}
        self.assertEqual(run({"rounds": 0}, off), [])
        # a retry merged {"rounds": 0} into the selection's params (GRT failure in the resizer)
        self.assertEqual(run({"rounds": 0, "max_patch_nets": 40}, {**off, "post_route_repair": {
            **off["post_route_repair"], "skipped_because": "route_repair.0: GRT-0229"}}), [])
        nothing = {"post_route_repair": {"rounds": [{"wns": 4.0, "whs": 0.1,
                                                     "note": "repair_timing changed nothing"}]}}
        self.assertEqual(run({}, nothing), [])
        sized = {"post_route_repair": {"rounds": [{"wns": 4.0, "whs": 0.1, "drv_upsized": ["u1"],
                                                   "resized_or_added": 3, "moved": 5}, {"wns": 4.0, "whs": 0.1}]}}
        self.assertEqual(run({}, sized), ["route_repair_2", "route_repair_3"])  # changed cells: passes go on
        self.assertEqual(run({}, sized, nothing), ["route_repair_2"])  # until a pass changes nothing
        self.assertTrue(designfile.repair_changed_nothing(off))
        self.assertFalse(designfile.repair_changed_nothing(sized))
        self.assertFalse(designfile.repair_changed_nothing({}))  # no record: not judged here

    def test_drv_passes_stop_before_the_cells_outgrow_the_core(self):
        """#134 with the reproduction's numbers (gcd8, 0.15 ns transition limit, a 3,799 um2 core): after the
        first pass (1,667 -> 2,300 um2) another fits (77%); after the second (2,300 -> 3,084, 81%) another would
        take about 102%, over drv_max_util 0.9, where legalization failed at 110.7%: no third pass, and the
        reason is recorded on the selection. A pass that adds little area does not stop the passes."""
        from sipath import designfile
        core = 3798.64

        def att(area, parent_area, slew):
            parent = types.SimpleNamespace(metrics={"cell_area_um2": parent_area})
            return types.SimpleNamespace(metrics={"cell_area_um2": area, "std_util": area / core, "drv_slew": slew,
                                                  "drv_cap": 0}, parent=parent, outputs={})
        self.assertIsNone(designfile.drv_room(att(2299.7, 1666.6, 504), 0.9))
        why = designfile.drv_room(att(3084.2, 2299.7, 437), 0.9)
        self.assertIn("437 slew violations left", why)
        self.assertIn("from 81% to about 102% of the core", why)
        self.assertIn("not met by sizing in this core", why)
        self.assertIsNone(designfile.drv_room(att(1700.0, 1690.0, 8), 0.9))  # aes-like: little area, passes go on
        bare = types.SimpleNamespace(metrics={"drv_slew": 5}, parent=None, outputs={})
        self.assertIsNone(designfile.drv_room(bare, 0.9))  # areas not recorded: not judged

        calls = []
        areas = iter([3084.2, 3868.0])

        class Flow:
            def _resolve(self, fn, name, p):
                return {"drv_passes": 3, "rounds": 2, "drv_max_util": 0.9, **p}

            def step(self, name, fn, parent, variants):
                calls.append(name)
                a = att(next(areas), parent.metrics["cell_area_um2"], 437)
                a.parent = parent
                a.params = variants[0]
                a.outputs = {"post_route_repair": {"rounds": [{"resized_or_added": 150, "moved": 171}]}}
                return types.SimpleNamespace(selected=a)
        first = att(2299.7, 1666.6, 504)
        first.params = {"drv_sizing": True}
        first.outputs = {"post_route_repair": {"rounds": [{"resized_or_added": 151, "moved": 103}]}}
        r = designfile.drv_passes(Flow(), "route_repair", None, types.SimpleNamespace(selected=first))
        self.assertEqual(calls, ["route_repair_2"])  # no route_repair_3
        self.assertIn("not met by sizing in this core", r.selected.outputs["drv_passes_stopped"])

    def test_fanout_headroom_wraps_repair_only_with_a_margin(self):
        """#190: repair keeps repair_margins.fanout loads free below the limit in effect, restored after."""
        from types import SimpleNamespace
        from sipath.tools.openroad import tcl as T
        from sipath.tools.openroad.ops import route as route_ops
        self.assertEqual(T.fanout_headroom(None, "repair_design"), "repair_design")
        self.assertEqual(T.fanout_headroom(SimpleNamespace(repair_margins={"slew": 15}), "x"), "x")
        pdk = SimpleNamespace(repair_margins={"fanout": 1.0})
        w = T.fanout_headroom(pdk, "repair_design")
        self.assertIn("set ::flow_fanout_limit [sta::max_fanout_check_limit]", w)
        self.assertIn("set_max_fanout [expr {$::flow_fanout_limit - 1}] [current_design]", w)
        self.assertIn("try {\nrepair_design\n} finally {", w)
        self.assertTrue(w.rstrip().endswith("set_max_fanout $::flow_fanout_limit [current_design] }\n}"))
        for script in (T.repair_after_place(None, pdk), route_ops.global_route_repair_script(pdk)):
            body = script[script.index("try {"):]
            self.assertIn("repair_design", body)
            self.assertIn("repair_timing", body)
        import yaml  # the YAML itself: loading the PDK needs its files, absent on the unit runners
        with open(os.path.join(os.path.dirname(T.__file__), "..", "..", "pdks", "sky130A.yaml")) as fh:
            self.assertEqual(yaml.safe_load(fh)["repair_margins"]["fanout"], 1)

    def test_drv_sizing_reports_within_the_repair_margins(self):
        """A pin just under the limit before the patch route is often over it after: size from the PDK's limits
        less its repair margins, restored after the report, and never in place of a custom effective limit."""
        from sipath.eco import drv_margins
        from sipath.session import TclError
        from sipath.tools.openroad.ops import eco as eco_ops
        pdk = types.SimpleNamespace(repair_margins={"slew": 15, "cap": 10},
                                    constraints={"max_transition": 0.75, "max_capacitance": 0.2})
        from unittest.mock import patch
        with patch.object(eco_ops, "design_limits") as loaded:
            loaded.return_value = {"set_max_transition": 0.75, "set_max_capacitance": 0.2}
            self.assertEqual(drv_margins(pdk, None, "effective.sdc"),
                             {"set_max_transition": (0.6375, 0.75), "set_max_capacitance": (0.18, 0.2)})
            loaded.return_value["set_max_transition"] = 0.4
            self.assertEqual(drv_margins(pdk, None, "effective.sdc"),
                             {"set_max_capacitance": (0.18, 0.2)})
            loaded.return_value["set_max_capacitance"] = 0.1
            self.assertEqual(drv_margins(pdk, None, "effective.sdc"), {})
            loaded.return_value = {}  # an absent/unrecognized limit is never installed
            self.assertEqual(drv_margins(pdk, None, "effective.sdc"), {})
            loaded.return_value = {"set_max_transition": 0.75000001}
            self.assertEqual(drv_margins(pdk, None, "effective.sdc"),
                             {"set_max_transition": (0.6375, 0.75000001)})
            pdk.repair_margins = {}
            self.assertEqual(drv_margins(pdk, None, "effective.sdc"), {})
        s = FakeSession(".", fail_on=("report_check_types",))
        with self.assertRaises(TclError):  # the limits are restored even when the report fails
            eco_ops.report_slew_cap_violators(s, "r.rpt", {"set_max_transition": (0.6375, 0.75)})
        self.assertEqual([c.split()[0:2] for c in s.scripts], [["set_max_transition", "0.6375"],
                                                                ["report_check_types", "-max_slew"],
                                                                ["set_max_transition", "0.75"]])

    def test_apply_makes_the_design_the_wrapper(self):
        pdk = types.SimpleNamespace(name="sky130A", site="unithd")
        d = Design("t", "openframe_project_wrapper", None, "s.sdc", "macro")
        info = self.h.apply(d, pdk, self.tmp)
        self.assertTrue(os.path.exists(d.floorplan_def) and d.die is None and d.is_core)
        self.assertEqual((d.max_route_layer, d.net("VDD"), d.net("VSS"), d.net("clk")),
                         ("met4", "vccd1", "vssd1", "clk"))
        self.assertEqual(d.pdn.ring_layers, ("met4", "met5"))
        self.assertEqual(info["supplies"], {"VDD": "vccd1", "VSS": "vssd1"})
        from sipath import steps
        self.assertEqual(steps.grid_nets(d), {"vccd1", "vssd1"})
        with self.assertRaisesRegex(ValueError, "top must be openframe_project_wrapper"):
            self.h.apply(Design("t", "other", None, "s.sdc", "macro"), pdk, self.tmp)

    def test_conformance(self):
        with open(self.tpl) as f:
            text = f.read()
        same = os.path.join(self.tmp, "same.def")
        with open(same, "w") as f:
            f.write(text)
        self.assertTrue(self.h.conformance(same)["pass"])
        moved = os.path.join(self.tmp, "moved.def")  # gpio_in[15] shifted by 1 nm
        with open(moved, "w") as f:
            f.write(re.sub(r"(- gpio_in\[15\] .*?PLACED \( )(\d+)", lambda m: m.group(1) + str(int(m.group(2)) + 1),
                           text, count=1, flags=re.S))
        r = self.h.conformance(moved)
        self.assertFalse(r["pass"])
        self.assertEqual((r["missing_count"], r["extra_count"]), (1, 1))
        self.assertIn("gpio_in[15]", r["missing"][0])

    def test_pin_clip_and_restore_scripts(self):
        tcl_restore = self.h.restore_pins_tcl()
        from sipath.harness import parse_def_pins
        p = next(p for p in parse_def_pins(self.tpl)[2] if p["name"] == "gpio_in[15]")
        self.assertIn("findBTerm {gpio_in[15]}", tcl_restore)
        self.assertIn(f"findLayer {p['layer']}] {' '.join(map(str, p['rect']))}", tcl_restore)
        self.assertNotIn("findBTerm {vccd1}", tcl_restore)  # supply pins keep their own shapes
        self.assertIn("isSpecial", self.h.clip_pins_tcl())

    def test_every_frame_supply_is_one_pin_with_all_its_shapes(self):
        tcl_pins = self.h.create_power_pins_tcl()
        self.assertEqual(tcl_pins.count("odb::dbBTerm_create"), 14)  # vccd ... vssio, used or not
        self.assertEqual(tcl_pins.count("odb::dbBPin_create"), len(self.h.power_pins()))
        self.assertNotIn("vccd1.1", tcl_pins)
        self.assertIn("setSigType GROUND", tcl_pins.split("findNet vssio]")[1].split("findNet")[0])

    def test_zero_extension_corners_get_squared(self):
        from sipath.signoff import fix_zero_ext_corners
        path = os.path.join(self.tmp, "w.def")
        nets = ("NETS 3 ;\n"
                "    - a ( PIN a ) ( u1 X ) + USE SIGNAL\n"
                "      + ROUTED li1 ( 100 200 ) L1M1_PR ( 300 * ) M1M2_PR ( * 900 0 ) ( 500 * ) ( * 1200 )\n"
                "      NEW met2 ( 700 100 0 ) ( * 400 ) ( 900 * 0 ) ;\n"  # path ends: kept
                "    - b ( u1 A ) ( u2 Y ) + USE SIGNAL\n"
                "      + ROUTED met2 ( 10 10 ) ( * 50 0 ) ( * 90 ) ( 20 * 0 ) M2M3_PR ( * 120 ) ;\n"  # straight / via: kept
                "    - c ( u3 A ) ( u4 Y ) + USE SIGNAL\n"  # the router's zero-length start on the new layer: kept
                "      + ROUTED met2 ( 40 10 ) ( * 30 ) M1M2_PR ( * * 0 ) ( 60 * ) ;\n"
                "END NETS\n")
        with open(path, "w") as f:
            f.write("VERSION 5.8 ;\n" + nets + "END DESIGN\n")
        self.assertEqual(fix_zero_ext_corners(path), [{"net": "a", "at": (300, 900)}])
        with open(path) as f:
            text = f.read()
        self.assertIn("M1M2_PR ( * 900 ) ( 500 * )", text)
        self.assertIn("( 700 100 0 ) ( * 400 ) ( 900 * 0 )", text)
        self.assertIn("( * 50 0 ) ( * 90 ) ( 20 * 0 ) M2M3_PR", text)
        self.assertIn("M1M2_PR ( * * 0 ) ( 60 * )", text)  # squaring it would draw a zero-length path
        self.assertEqual(fix_zero_ext_corners(path), [])  # idempotent

    def test_short_end_jogs_are_dropped(self):
        from sipath.signoff import fix_short_end_jogs
        path = os.path.join(self.tmp, "j.def")
        nets = ("NETS 6 ;\n"  # the OpenFrame UART's RESET_B jog (5 nm, extension 0): dropped
                "    - a ( u1 RESET_B ) ( u2 X ) + USE SIGNAL\n"
                "      + ROUTED li1 ( 3075330 521050 ) L1M1_PR_MR ( 3078090 * ) M1M2_PR ( * 535670 ) M1M2_PR ( 3078555 * )\n"
                "     ( * 535330 ) ( * 534820 ) ( 3078550 * 0 )\n"
                "      NEW met1 ( 3088215 538220 0 ) ( 3088210 * ) ( * 538050 ) ( 3087750 * ) M1M2_PR ;\n"  # start jog
                "    - b ( u3 A ) ( u4 Y ) + USE SIGNAL\n"
                "      + ROUTED met1 ( 100 100 ) ( * 500 ) ( 105 * ) M1M2_PR\n"  # a via on the jog: kept
                "      NEW met1 ( 100 900 ) ( * 1300 0 ) ( 105 * 0 )\n"  # the corner's extension is 0: kept
                "      NEW met1 ( 200 100 ) ( * 500 ) ( * 505 0 )\n"  # straight on: kept
                "      NEW met1 ( 300 100 ) ( * 500 ) ( 380 * 0 ) ;\n"  # longer than half the width: kept
                "    - c ( u5 A ) ( u6 Y ) + USE SIGNAL\n"
                "      + ROUTED met1 ( 400 100 ) ( * 500 ) ( 405 * ) ;\n"  # default extension (70): kept
                "    - d ( u7 A ) ( u8 Y ) + USE SIGNAL\n"
                "      + ROUTED met1 ( 500 100 0 ) ( 505 * ) ( * 105 0 ) ;\n"  # the segment before is too short: kept
                "    - e ( u9 A ) ( u10 Y ) + USE SIGNAL\n"  # met3 (0.3 um): 80 nm before the corner with extension
                "      + ROUTED met3 ( 600 0 0 ) ( * 80 ) ( 630 * 0 ) ;\n"  # 0 does not cover its square: kept
                "    - f ( u11 A ) ( u12 Y ) + USE SIGNAL\n"
                "      + ROUTED met1 ( 700 100 ) ( * 500 ) ( 705 * 0 )\n"  # wider by its rule: kept
                "      NEW met1 TAPER ( 800 100 ) ( * 500 ) ( 805 * 0 ) + NONDEFAULTRULE wide2x ;\n"  # TAPER: dropped
                "END NETS\n")
        with open(path, "w") as f:
            f.write("VERSION 5.8 ;\nUNITS DISTANCE MICRONS 1000 ;\n" + nets + "END DESIGN\n")
        widths = {"li1": 0.17, "met1": 0.14, "met2": 0.14, "met3": 0.3}
        self.assertEqual(fix_short_end_jogs(path, widths), [{"net": "a", "at": (3078550, 534820)},
                                                            {"net": "a", "at": (3088215, 538220)},
                                                            {"net": "f", "at": (805, 500)}])
        with open(path) as f:
            text = f.read()
        self.assertIn("     ( * 535330 ) ( * 534820 )\n      NEW met1 ( 3088210 538220 ) ( * 538050 )", text)
        for kept in ("( 105 * ) M1M2_PR", "( * 1300 0 ) ( 105 * 0 )", "( * 505 0 )", "( 380 * 0 )", "( 405 * )",
                     "( 500 100 0 ) ( 505 * ) ( * 105 0 )", "( 600 0 0 ) ( * 80 ) ( 630 * 0 )", "( 705 * 0 )"):
            self.assertIn(kept, text)
        self.assertIn("TAPER ( 800 100 ) ( * 500 ) + NONDEFAULTRULE", text)
        self.assertEqual(fix_short_end_jogs(path, widths), [])  # idempotent

    def test_frame_integration_inputs(self):
        copied = self.h.prepare_frame(self.tmp)
        self.assertEqual(copied, ["caravel_openframe.mag", "chip_io_openframe.mag", "frame/"])
        # the views name their GDS uncompressed (simple_por: ../gds/simple_por.gds)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "frame", "gds", "simple_por.gds")))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "frame", "mag", "primitives",
                                                    "sky130_fd_pr__res_xhigh_po_0p69_S5N9F3.mag")))
        script = self.h.integrate_script(self.tmp, "/w/wrapper.gds", "/o/chip.gds")
        self.assertLess(script.index("gds read {/w/wrapper.gds}"), script.index("load caravel_openframe -dereference"))
        self.assertIn("cif *hier write disable", script)
        self.assertIn("gds write {/o/chip.gds}", script)
        seal = self.h.seal_ring(self.tmp)  # decompressed next to the frame views
        self.assertEqual(os.path.basename(seal), "advSeal_6um_gen.gds")
        self.assertTrue(os.path.getsize(seal) > 0)
        self.assertEqual(self.h.seal_cell(seal), "advSeal_6um_gen")
        kdir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "klayout")
        self.assertTrue(os.path.isfile(os.path.join(kdir, "sealring.py")))  # placed by KLayout after Magic
        from sipath import steps
        self.assertTrue(steps.STEPS["integrate"].tool)

    def test_harness_excludes_a_floorplan(self):
        from sipath import schema
        with self.assertRaisesRegex(ValueError, "die: not allowed with harness"):
            schema.validate({"name": "t", "top": "openframe_project_wrapper", "mode": "macro", "pdk": "sky130A",
                             "rtl": ["a.v"], "sdc": "s.sdc", "harness": "openframe", "die": [0, 0, 1, 1]})

    def test_bus_assigns_with_slices_and_concatenations(self):
        m = parse_verilog("""module t (a, b, y);
  input [3:0] a; input b; output [5:0] y;
  wire [1:0] w;
  assign w = a[3:2];
  assign y = {w, b, a[1:0], b};
endmodule""")
        self.assertEqual(m.assigns, [("w[1]", "a[3]"), ("w[0]", "a[2]"), ("y[5]", "w[1]"), ("y[4]", "w[0]"),
                                     ("y[3]", "b"), ("y[2]", "a[1]"), ("y[1]", "a[0]"), ("y[0]", "b")])
        with self.assertRaisesRegex(ValueError, "constant"):
            parse_verilog("module t (y); output y; assign y = 1'b0; endmodule")


class MacroPublication(unittest.TestCase):
    def test_parent_verifies_published_models_and_descriptor(self):
        from pathlib import Path
        from sipath import designfile, fingerprint
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            entry = dict(lef="b.lef", gds="b.gds", cdl="b.cdl",
                         lib={"ss_max": "slow.lib", "ff_min": "fast.lib", "ss": "slow.lib"})
            for name in ("b.lef", "b.gds", "b.cdl", "slow.lib", "fast.lib"):
                (root / name).write_text(name)
            _write_json(root / "macro.yaml", {"macros": [entry]})
            hashes = {p.name: fingerprint.file_hash(str(p)) for p in root.iterdir()}
            manifest = root / "sipath-export.json"
            _write_json(manifest, {"digests": hashes})
            def load(**overrides):
                return designfile.design_from_dict(dict(name="p", top="p", mode="macro", sdc="s.sdc",
                    pdk="sky130A", netlist="n.v", macros=[dict(inst=n, views=td, **overrides) for n in ("u0", "u1")]), td)
            d = load()
            self.assertIn(str(manifest), d.input_files())
            self.assertEqual(len(d.macros), 2)
            for name in ("slow.lib", "b.gds", "b.cdl", "macro.yaml"):
                path = root / name
                original = path.read_bytes()
                if name == "b.cdl":
                    path.unlink()
                else:
                    path.write_bytes(original + b" " if name == "macro.yaml" else b"fast.lib")
                with self.assertRaisesRegex(ValueError, "macro u0: export digest mismatch.*" + name):
                    load()
                with self.assertRaisesRegex(ValueError, "digest mismatch"):
                    d.validate()
                if name == "slow.lib":
                    self.assertEqual(load(lib="own.lib").macros[0].lib, str(root / "own.lib"))
                path.write_bytes(original)
            _write_json(manifest, {"digests": {}})
            with self.assertRaisesRegex(ValueError, "unrecorded"):
                load()

    def test_replacing_an_export_preserves_the_last_complete_bundle_on_error(self):
        from pathlib import Path
        from sipath import macro_export
        with tempfile.TemporaryDirectory() as td:
            source, output = Path(td, "views"), Path(td, "published")
            source.mkdir()
            report = Path(td, "signoff.json")
            _write_json(report, {"pass": True})
            views = dict(dir=source, lef=source / "block.lef", gds=source / "block.gds",
                         verilog=source / "block.v", verilog_pwr=source / "block.pwr.v",
                         macro_yaml=source / "macro.yaml", lib={"tt": source / "tt.lib"},
                         spef={"tt": source / "tt.spef"})
            from sipath.fingerprint import file_hash

            def written():  # what the views step records
                views["digests"] = {p.name: file_hash(str(p)) for p in source.iterdir()}
            for entry in ("block.lef", "block.gds", "block.v", "block.pwr.v", "tt.lib", "tt.spef", "macro.yaml"):
                (source / entry).write_text("first")
            written()
            macro_export.publish(views, output, report, "signoff.0")
            (output / "user.txt").write_text("preserve")
            (source / "macro.yaml").write_text("second")
            written()
            with unittest.mock.patch.object(macro_export.shutil, "copy2", side_effect=OSError("copy failed")):
                with self.assertRaisesRegex(OSError, "copy failed"):
                    macro_export.publish(views, output, report, "signoff.1")
            views["lib"]["tt"].unlink()
            with self.assertRaises(FileNotFoundError):
                macro_export.publish(views, output, report, "signoff.1")
            self.assertEqual((output / "tt.lib").read_text(), "first")
            self.assertEqual((output / "macro.yaml").read_text(), "first")
            views["lib"]["tt"].write_text("second")
            # #97: a damaged view (truncated, or replaced by other content) is not published over a good one
            for damage in ("", "other!"):
                with self.subTest(damage=damage):
                    written()
                    good = views["gds"].read_text()
                    views["gds"].write_text(damage)
                    with self.assertRaisesRegex(ValueError, "differ from what the views step wrote"):
                        macro_export.publish(views, output, report, "signoff.1")
                    self.assertEqual((output / "block.gds").read_text(), "first")
                    views["gds"].write_text(good)
            written()
            macro_export.publish(views, output, report, "signoff.1")
            self.assertEqual((output / "macro.yaml").read_text(), "second")
            self.assertEqual((output / "user.txt").read_text(), "preserve")
            self.assertEqual(_read_json(output / "sipath-export.json")["attempt"], "signoff.1")


    def test_harden_publishes_only_views_of_a_passing_signoff(self):
        from pathlib import Path
        from sipath import designfile, macro_export
        from sipath.fingerprint import file_hash
        from sipath.scheduler import StepFailed
        with tempfile.TemporaryDirectory() as td:
            report, vdir = Path(td, "signoff.json"), Path(td, "views")
            vdir.mkdir()
            (vdir / "blk.gds").write_text("gds")

            def attempt(id_, step, parent, **outputs):
                return types.SimpleNamespace(id=id_, step=step, kind="step", parent=parent, outputs=outputs,
                                             metrics={}, artifacts={})
            passed = {"execution": "completed", "verification": "passed", "checks": {}, "notes": [], "omitted": []}
            failed = dict(passed, verification="failed", checks={"setup": {"status": "failed", "required": True}})
            cases = (("failed verdict", failed, False, None), ("failed report", passed, False, None),
                     ("passing", passed, True, None), ("timing check between (#99)", passed, True, "timing"),
                     ("fill between (#94)", passed, True, "fill"),
                     ("signoff's GDS changed since it judged it (#104)", passed, True, "damaged"))
            for name, verdict_, signed, between in cases:
                with self.subTest(name):
                    _write_json(report, {"pass": signed, "checks": ["setup"], "required": ["setup"],
                                         "failures": [] if signed else ["setup: negative slack"]})
                    signoff = attempt("signoff.0", "signoff", None, gds=str(vdir / "blk.gds"), signoff=str(report))
                    signoff.metrics = {"signoff_pass": signed}
                    signoff.artifacts = {str(vdir / "blk.gds"): "0" * 16 if between == "damaged"
                                         else file_hash(str(vdir / "blk.gds"))}
                    parent = attempt(f"{between}.0", between, signoff, gds=None) if between not in (None, "damaged") \
                        else signoff
                    views = attempt("views.0", "views", parent,
                                    views={"dir": str(vdir), "digests": {"blk.gds": file_hash(str(vdir / "blk.gds"))}})
                    flow = unittest.mock.MagicMock(head=views)
                    flow.verification.return_value = verdict_
                    flow.result.return_value = views
                    publishes = signed and verdict_ is passed and between not in ("fill", "damaged")
                    with unittest.mock.patch.object(designfile, "load", return_value=(
                            types.SimpleNamespace(name="blk"), [{"step": "signoff"}, {"step": "views"}])), \
                            unittest.mock.patch.object(designfile, "run", return_value=flow), \
                            unittest.mock.patch.object(macro_export, "publish") as publish:
                        if publishes:
                            designfile.harden("blk.yaml", td, workdir=td, config=object())
                            self.assertEqual(publish.call_args.args[2:], (str(report), "signoff.0"))
                        else:
                            with self.assertRaises(StepFailed):
                                designfile.harden("blk.yaml", td, workdir=td, config=object())
                    self.assertEqual(publish.called, publishes)
                    flow.close.assert_called_once()
            # #104: the GDS's own report (a DRC-only check) passes, an earlier full signoff of the same layout
            # failed setup: harden refuses, whatever the flow's summary says
            full_report, drc_report = Path(td, "full.json"), Path(td, "drc.json")
            _write_json(full_report, {"pass": False, "checks": ["drc", "setup"], "required": ["drc", "setup"],
                                      "failures": ["setup: -5.883 ns"]})
            _write_json(drc_report, {"pass": True, "checks": ["drc"], "required": ["drc"], "failures": []})
            full = attempt("signoff.0", "signoff", None, gds=str(vdir / "blk.gds"), signoff=str(full_report))
            full.metrics = {"signoff_pass": False}
            drc = attempt("drc.0", "drc", full, gds=str(vdir / "blk.gds"), signoff=str(drc_report), check_only="drc")
            drc.metrics = {"signoff_pass": True}
            views = attempt("views.0", "views", drc,
                            views={"dir": str(vdir), "digests": {"blk.gds": file_hash(str(vdir / "blk.gds"))}})
            flow = unittest.mock.MagicMock(head=views)
            flow.verification.return_value = passed
            flow.result.return_value = views
            with unittest.mock.patch.object(designfile, "load", return_value=(
                    types.SimpleNamespace(name="blk"), [{"step": "signoff"}, {"step": "views"}])), \
                    unittest.mock.patch.object(designfile, "run", return_value=flow), \
                    unittest.mock.patch.object(macro_export, "publish") as publish, \
                    self.assertRaisesRegex(StepFailed, r"signoff of this layout failed: \['setup: -5.883 ns'\]"):
                designfile.harden("blk.yaml", td, workdir=td, config=object())
            publish.assert_not_called()
            # LVS comes from the earlier report even though DRC wrote the selected GDS.
            _write_json(full_report, {"pass": True, "checks": ["lvs"], "required": ["lvs"], "failures": []})
            full.metrics["signoff_pass"] = True
            cdl = Path(td, "blk.cdl")
            cdl.write_text(".SUBCKT blk A B\n.ENDS\n")
            full.artifacts[str(cdl)] = file_hash(str(cdl))
            cdl.write_text(".SUBCKT blk A\n.ENDS\n")
            with unittest.mock.patch.object(designfile, "load", return_value=(
                    types.SimpleNamespace(name="blk"), [{"step": "signoff"}, {"step": "views"}])), \
                    unittest.mock.patch.object(designfile, "run", return_value=flow), \
                    unittest.mock.patch.object(macro_export, "publish") as publish, \
                    self.assertRaisesRegex(StepFailed, r"signoff.0.*blk.cdl"):
                designfile.harden("blk.yaml", td, workdir=td, config=object())
            publish.assert_not_called()

    def test_harden_makes_views_last_when_the_flow_goes_on_after_them(self):
        """#94: a flow that goes on after its views step (fill, another signoff) has it moved to its end, so
        the views are of the final layout; one that ends with views is unchanged."""
        from sipath import designfile
        for spec, want in (([{"step": "signoff"}, {"step": "views"}], ["signoff", "views"]),
                           ([{"step": "signoff"}, {"step": "views"}, {"step": "fill"},
                             {"step": "signoff_after_fill", "fn": "signoff"}],
                            ["signoff", "fill", "signoff_after_fill", "views"]),
                           ([{"step": "route"}], ["route", "signoff", "views"])):
            with self.subTest(want=want), unittest.mock.patch.object(designfile, "load", return_value=(
                    types.SimpleNamespace(name="blk"), [dict(x) for x in spec])), \
                    unittest.mock.patch.object(designfile, "run", side_effect=RuntimeError("stop")) as run:
                with self.assertRaisesRegex(RuntimeError, "stop"):
                    designfile.harden("blk.yaml", "out", workdir="wd", config=object())
                steps = run.call_args.kwargs["flow_steps"]
                self.assertEqual([x["step"] for x in steps], want)
                self.assertEqual(steps[-1].get("fn", steps[-1]["step"]), "views")

    def test_invalid_signoff_evidence_regenerates_both_reports_and_metrics(self):
        from pathlib import Path
        from sipath import report
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "signoff.json"
            a = {"id": "audit.0", "step": "audit", "status": "selected", "params": {}, "seconds": 1,
                 "parent": None, "outputs": {"check_only": "signoff", "signoff": str(path)},
                 "metrics": {"signoff_pass": True}}
            _write_json(root / "graph.json", {"head": a["id"], "attempts": [a],
                        "steps": {"audit": {"selected": a["id"]}}})
            from sipath.verdict import SIGNOFF_REQUIRED
            good = {"pass": True, "checks": list(SIGNOFF_REQUIRED), "required": list(SIGNOFF_REQUIRED), "failures": []}
            for data, status in [(json.dumps(good), "PASS"), ("{", "INCONCLUSIVE"),
                                 (json.dumps(dict(good, failures=["drc: marker"])), "INCONCLUSIVE"),
                                 (None, "INCONCLUSIVE")]:
                if data is None:
                    path.unlink()
                else:
                    path.write_text(data)
                report.write(td)
                for file in ("report.md", "report.html"):
                    self.assertIn("Signoff: " + status, (root / file).read_text())
                self.assertEqual(_read_json(root / "metrics.json")["flow__verification__status"],
                                 "passed" if status == "PASS" else "inconclusive")

    def test_the_views_verdict_is_every_check_on_the_layout(self):
        """#104: a DRC-only pass after a full signoff that failed setup keeps the setup failure; a later full
        result for a check replaces an earlier one; a step that changed the layout ends what counts."""
        from pathlib import Path
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            def attempt(id_, step, parent, checks=None, failures=(), required=None):
                outputs, metrics = {}, {}
                if checks is not None:
                    path = str(Path(td, f"{id_}.json"))
                    req = list(required if required is not None else checks)
                    bad = sorted({f.split(":")[0] for f in failures} & set(req))
                    _write_json(path, {"pass": not bad, "checks": list(checks), "required": req,
                                       "failures": list(failures)})
                    outputs["signoff"], metrics["signoff_pass"] = path, not bad
                return types.SimpleNamespace(id=id_, step=step, kind="step", parent=parent, outputs=outputs,
                                             metrics=metrics)
            route = attempt("route.0", "route", attempt("old.0", "signoff", None, ["setup"], ["setup: old"]))
            full = attempt("signoff.0", "signoff", route, ["drc", "setup"], ["setup: -0.2 ns"])
            drc = attempt("drc.0", "drc", full, ["drc"])
            v = verdict.layout_verdict(drc)
            self.assertEqual((v["pass"], v["failures"], v["attempts"]),
                             (False, ["setup: -0.2 ns"], ["signoff.0", "drc.0"]))  # "old.0" checked another layout
            # a later check that runs setup as informational does not make the required failure advisory
            info = attempt("timing.9", "timing", drc, ["setup", "hold"], ["setup: -5.883 ns"], required=["hold"])
            v = verdict.layout_verdict(info)
            self.assertEqual((v["pass"], v["failures"], v["by_check"]["setup"]),
                             (False, ["setup: -0.2 ns"], "signoff.0"))
            passed_info = attempt("timing.8", "timing", drc, ["setup"], required=[])
            self.assertEqual(verdict.layout_verdict(passed_info)["failures"], ["setup: -0.2 ns"])
            # a named check step (timing_audit, fn: timing) records check_only: the layout did not change
            full.outputs["gds"] = str(Path(td, "full.gds"))
            audit = attempt("timing_audit.0", "timing_audit", full, ["setup"])
            self.assertEqual(verdict.layout_verdict(audit)["attempts"], ["signoff.0", "timing_audit.0"])
            self.assertEqual(verdict.layout_source(audit), (full, ["timing_audit.0"]))  # unmarked: maybe a change
            audit.outputs["check_only"] = "timing"
            self.assertEqual(verdict.layout_source(audit), (full, []))
            self.assertEqual(verdict.layout_verdict(drc)["by_check"], {"drc": "drc.0", "setup": "signoff.0"})
            del full.outputs["gds"]
            fixed = attempt("timing.0", "timing", drc, ["setup"])
            self.assertEqual(verdict.layout_verdict(fixed)["pass"], True)
            self.assertEqual(verdict.layout_verdict(route)["pass"], False)  # no report on this layout
            Path(drc.outputs["signoff"]).write_text("{")
            with self.assertRaisesRegex(ValueError, "signoff evidence"):
                verdict.layout_verdict(fixed)

    def test_supplied_child_status_must_be_well_formed_before_any_override(self):
        from pathlib import Path
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            views = Path(td, "views")
            views.mkdir()
            for name in ("blk.lef", "blk.gds"):
                (views / name).touch()
            for record in (None, "failed", {}, {"pass": "false"}, {"pass": 0}, {"pass": None},
                           {"pass": True, "attempt": []}, {"pass": True, "checked_by": "a"},
                           {"pass": False, "failures": [None]}, {"pass": True, "failures": ["setup"]}):
                child = dict(lef="blk.lef", gds="blk.gds", signoff=record)
                _write_json(views / "macro.yaml", {"macros": [child]})
                for allow in (True, False):
                    macro = dict(inst="u0", views="views", location=[1, 2], allow_failed_signoff=allow)
                    parent = dict(name="top", top="top", mode="macro", pdk="sky130A", netlist="n.v",
                                  sdc="s.sdc", macros=[macro])
                    with self.subTest(record=record, allow=allow), self.assertRaisesRegex(ValueError, "signoff"):
                        designfile.design_from_dict(parent, td)

    def test_a_parent_refuses_child_views_of_a_failed_signoff_unless_allowed(self):
        """#101: views SiPath made record the child's verdict in macro.yaml; a parent refuses failed ones
        unless the macro says allow_failed_signoff; views without the record (older, or not SiPath's) load."""
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            vdir = os.path.join(td, "blk")
            os.makedirs(vdir)
            for f in ("blk.lef", "blk.gds"):
                open(os.path.join(vdir, f), "w").close()
            base = {"name": "top", "top": "top", "mode": "macro", "pdk": "sky130A", "netlist": "n.v",
                    "sdc": "s.sdc"}
            for record, allow, ok in ((None, False, True), ({"attempt": "signoff.0", "pass": True}, False, True),
                                      ({"attempt": "signoff.0", "pass": False, "failures": ["setup: -5.9"]},
                                       False, False),
                                      ({"attempt": "signoff.0", "pass": False, "failures": ["setup: -5.9"]},
                                       True, True)):
                with self.subTest(record=record, allow=allow):
                    entry = {"inst": "<instance name>", "lef": "blk.lef", "gds": "blk.gds", "lib": None,
                             "location": None, "lvs": "blackbox"}
                    if record:
                        entry["signoff"] = record
                    _write_json(os.path.join(vdir, "macro.yaml"), {"macros": [entry]})
                    m = {"inst": "u0", "views": "blk", "location": [1, 2]}
                    if allow:
                        m["allow_failed_signoff"] = True
                    data = dict(base, macros=[m])
                    if ok:
                        d = designfile.design_from_dict(data, td)
                        self.assertEqual(d.macros[0].gds, os.path.join(vdir, "blk.gds"))
                    else:
                        with self.assertRaisesRegex(ValueError, "failed.*allow_failed_signoff"):
                            designfile.design_from_dict(data, td)


class HardenedViewsAndFill(unittest.TestCase):
    """P2.1 views directories, P0.2 fill/density and P1.5 opt-in checks, without OpenROAD."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_macro_from_a_views_directory(self):
        from sipath import designfile
        v = os.path.join(self.tmp, "views", "blk")
        os.makedirs(v)
        with open(os.path.join(v, "macro.yaml"), "w") as f:
            f.write("# hardened\n" + json.dumps({"macros": [{"inst": "<instance name>", "lef": "blk.lef",
                    "gds": "blk.gds", "lib": {"tt_nom": "blk__tt_nom.lib"}, "location": None,
                    "supplies": {"^VDD$": "VDD", "^VSS$": "VSS"}, "cdl": "blk.cdl"}]}))
        base = {"name": "t", "top": "t", "mode": "macro", "pdk": "sky130A", "netlist": "n.v", "sdc": "s.sdc",
                "floorplan_def": "f.def"}
        d = designfile.design_from_dict(dict(base, macros=[{"inst": "u0", "views": "views/blk", "location": [1, 2]},
                                                          {"inst": "u1", "views": "views/blk", "gds": "mine.gds"}]),
                                        self.tmp)
        m0, m1 = d.macros
        self.assertEqual((m0.lef, m0.cdl, m0.lib), (os.path.join(v, "blk.lef"), os.path.join(v, "blk.cdl"),
                                                     {"tt_nom": os.path.join(v, "blk__tt_nom.lib")}))
        self.assertEqual((m0.location, m0.supplies), ((1, 2), {"^VDD$": "VDD", "^VSS$": "VSS"}))
        self.assertEqual(m1.gds, os.path.join(self.tmp, "mine.gds"))  # given in the entry: relative to the design file
        with self.assertRaisesRegex(ValueError, r"macros\[0\]: lef, views or sram is required"):
            designfile.design_from_dict(dict(base, macros=[{"inst": "u0"}]), self.tmp)
        with self.assertRaisesRegex(FileNotFoundError, "harden the macro first"):
            designfile.design_from_dict(dict(base, macros=[{"inst": "u0", "views": "nowhere"}]), self.tmp)

    def test_signoff_checks_magic_ones_opt_in(self):
        from sipath import params
        r = params.resolve("signoff", {})
        self.assertIn("density", r["checks"])
        self.assertNotIn("magic_drc", r["checks"])  # needs the Magic image: asked for, not default
        params.check("signoff", {"checks": ["drc", "magic_drc", "xor"]})
        self.assertIn("xor", r["require"])  # when run, they gate signoff

    @unittest.skipUnless(SKY130A, "no open_pdks sky130A tree")
    def test_pdk_fill_rules_and_signoff_keys(self):
        from sipath.pdk import load
        p = load("sky130A")
        with open(p.signoff["fill_rules"]) as f:
            rules = json.load(f)
        self.assertEqual(set(rules["layers"]), set(p.signoff["fill_gds"]))
        for name, layer in rules["layers"].items():  # fill on the PDK's fill datatype
            self.assertEqual([layer["layer"], layer["datatype"]], p.signoff["fill_gds"][name])
        for k in ("density_deck", "fill_rules", "magic_rc"):
            self.assertIn(p.signoff[k], p.files())  # mounted for the tools

    def _fill(self, fill_area, is_core, params=None):
        from sipath.steps import finish
        rules = os.path.join(self.tmp, "rules.json")
        lay = lambda o: {"space_to_outline": o, "non-opc": {"width": [4.0], "height": [4.0]}}  # noqa: E731
        with open(rules, "w") as f:
            json.dump({"layers": {"M1": lay(0.45), "M2": lay(0.45), "TM1": lay(3.05)}}, f)
        so = {"fill_rules": rules, **({"fill_area": fill_area} if fill_area else {})}
        s = FakeSession(self.tmp, responses={"getDbUnitsPerMicron": "1000", "getDieArea": "0 0 100000 80000",
                                             "getFills": "M1 5 TM1 2" if is_core else "M1 5"})
        ctx = types.SimpleNamespace(session=s, params=params or {}, outputs={}, metrics={},
                                    pdk=types.SimpleNamespace(name="p", signoff=so, layers=["M1", "M2", "TM1"]),
                                    design=types.SimpleNamespace(is_core=is_core, max_route_layer="M2"),
                                    path=lambda n: os.path.join(self.tmp, n))
        finish.fill(ctx)
        calls = [c for c in s.scripts if "density_fill" in c]
        used = []
        for c in calls:
            path = re.search(r"-rules (\S+)", c).group(1).strip("{}")
            with open(path) as f:
                used.append(sorted(json.load(f)["layers"]))
        return calls, used, s, ctx

    def test_embedded_fill_respects_the_parent_stack(self):
        from sipath.steps import finish
        with unittest.mock.patch.object(finish.finish_ops, "density_fill") as fill:
            with self.assertRaisesRegex(ValueError, "TM1.*above M2"):
                self._fill(None, False, {"layers": ["M1", "TM1"]})
            fill.assert_not_called()
        self.assertEqual(self._fill(None, False, {"layers": ["M2"]})[1], [["M2"]])
        self.assertEqual(self._fill(None, True, {"layers": ["TM1"]})[1], [["TM1"]])
        with unittest.mock.patch.object(finish.finish_ops, "fill_counts", return_value=["TM1", "1"]):
            with self.assertRaisesRegex(ValueError, "reserved for the parent"):
                self._fill(None, False)

    def test_fill_area_die_per_outline_and_core_default(self):
        # die: one density_fill per space_to_outline, each inset from the die; a top level fills every layer
        calls, used, s, ctx = self._fill("die", is_core=True)
        self.assertEqual(used, [["M1", "M2"], ["TM1"]])
        self.assertIn("-area {0.45 0.45 99.55 79.55}", calls[0])
        self.assertIn("-area {3.05 3.05 96.95 76.95}", calls[1])
        self.assertEqual((ctx.outputs["fill"], ctx.metrics["fill_shapes"]), ({"M1": 5, "TM1": 2}, 7))
        # block pins and special wires' tech vias are fill obstructions while it runs, removed after
        made = [x for x in s.scripts if "dbObstruction_create" in x]
        self.assertEqual(len(made), 2)
        self.assertTrue(all("getBPins" in x and "getTechVia" in x and "setFillObstruction" in x for x in made))
        self.assertTrue(all("dbObstruction_destroy" in c for c in calls))
        # an embedded macro: up to its top routing layer; core (the default): density_fill's own area
        calls, used, _, _ = self._fill(None, is_core=False)
        self.assertEqual(used, [["M1", "M2"]])
        self.assertNotIn("-area", calls[0])
        calls, used, _, _ = self._fill("die", is_core=False, params={"area": [1, 2, 3, 4]})
        self.assertEqual((used, len(calls)), ([["M1", "M2"]], 1))
        self.assertIn("-area {1 2 3 4}", calls[0])
        with self.assertRaisesRegex(ValueError, "not die or core"):
            self._fill("chip", is_core=True)

    def test_ihp_fill_rules_keep_the_pdk_pattern_in_open_area(self):
        from sipath import pdk
        with open(os.path.join(os.path.dirname(pdk.__file__), "pdks", "ihp", "fill.json")) as f:
            rules = json.load(f)["layers"]
        for n in ("Metal1", "Metal2", "Metal3", "Metal4", "Metal5"):
            big, gap = rules[n]["non-opc"], rules[n]["opc"]
            d = big["space_to_fill"]
            self.assertEqual(big["width"], [1 + d + 1])  # sg13g2_filler_Metal.lym: 1 + d + 1 um, d apart
            self.assertGreaterEqual(min(gap["space_to_fill"], gap["space_to_non_fill"], big["space_to_non_fill"]),
                                    0.42)  # MnFil.b, MnFil.c
            self.assertGreaterEqual(min(gap["width"] + gap["height"]), 1.0)  # MnFil.a1
        for n, first in (("TopMetal1", (5, 10)), ("TopMetal2", (10, 5))):
            big = rules[n]["non-opc"]
            self.assertEqual((big["width"][0], big["height"][0]), first)  # sg13g2_filler_TopMetal.lym: 5 x 10 um
            self.assertEqual(len(big["width"]), len(big["height"]))  # density_fill reads them as pairs
            self.assertTrue(all(5 <= v <= 10 for v in big["width"] + big["height"]))  # TMnFil.a, TMnFil.a1
            self.assertGreaterEqual(min(big["space_to_fill"], big["space_to_non_fill"]), 3)  # TMnFil.b, TMnFil.c


class ExploreMode(unittest.TestCase):
    def test_explore_flow_is_a_fast_first_cut(self):
        from sipath import designfile
        spec = [{"step": "synth", "variants": [{"abc": "speed"}, {"abc": "area"}]}, {"step": "floorplan"},
                {"step": "place"}, {"step": "cts"}, {"step": "route_digital"}, {"step": "route_repair"},
                {"step": "fill"}, {"step": "extract"}, {"step": "signoff"}, {"step": "views"},
                {"step": "chip", "fn": "integrate"}]
        out = designfile.explore_flow(spec)
        self.assertEqual([s["step"] for s in out], ["synth", "floorplan", "place", "cts", "route_digital"])
        self.assertEqual(out[0]["variants"], [{"abc": "speed", "equiv": "off"}, {"abc": "area", "equiv": "off"}])
        self.assertEqual(out[-1]["variants"], [{"detailed": False}])
        self.assertEqual(spec[0]["variants"], [{"abc": "speed"}, {"abc": "area"}])  # the file's flow is untouched
        # a flow that stops before routing closes with a ppa step
        self.assertEqual([s["step"] for s in designfile.explore_flow([{"step": "synth"}, {"step": "place"}])],
                         ["synth", "place", "ppa"])

    def test_explore_search_and_macro_only_examples(self):
        from pathlib import Path
        from sipath import designfile
        root = Path(__file__).resolve().parents[1] / "examples"
        for design in ("openframe_gcd8_route_search", "gcd8_macro_route_search"):
            p = designfile.plan(str(root / (design + ".yaml")), explore=True)
            self.assertEqual(p["problems"], [])
            self.assertEqual(p["steps"][-1]["step"], "route_digital")
            self.assertTrue(p["steps"][-1]["decides"])
            self.assertTrue(any("global routing" in n for n in p["notes"]))
        p = designfile.plan(str(root / "sram8.yaml"), explore=True)
        self.assertEqual(p["steps"][-1]["step"], "macros")
        self.assertTrue(any("before standard-cell placement" in n for n in p["notes"]))

    def test_explore_aliases_and_dropped_finalist_verification(self):
        from sipath import designfile
        spec = [dict(step="place", keep=2, decide_at="rc", decide_score="setup_wns",
                     verify_at="check", finalists=1), dict(step="grt", fn="route_digital"),
                dict(step="rc", fn="extract"), dict(step="check", fn="signoff")]
        notes = []
        steps = designfile.explore_flow(spec, notes=notes)
        self.assertEqual(steps[0], dict(step="place", keep=2, decide_at="grt", decide_score="setup_wns"))
        self.assertEqual(len(notes), 2)
        self.assertEqual(spec[0]["verify_at"], "check")
        self.assertEqual(spec[0]["decide_at"], "rc")
        self.assertEqual(designfile.explore_flow([{"step": "ppa"}]), [{"step": "ppa"}])

    def test_explore_params_are_declared(self):
        from sipath.params import check
        check("route_digital", {"detailed": False})
        check("synth", {"equiv": "off"})
        check("ppa", {"margin": 0.1})

    @unittest.skipUnless(SKY130A, "no open_pdks sky130A tree")
    def test_explore_build_optimizes_on_the_typical_corner(self):
        from sipath import designfile
        d, _ = designfile.load(os.path.join(os.path.dirname(designs.__file__), "gcd8.yaml"))
        with tempfile.TemporaryDirectory() as td:
            runner = NativeRunner("openroad")
            runner.platform_root = lambda: "/p"
            full = designfile.build(d, os.path.join(td, "a"), runner)
            fast = designfile.build(d, os.path.join(td, "b"), runner, explore=True)
            self.assertEqual([c.name for c in full.pdk.analysis_corners()], ["tt_nom", "ss_max", "ff_min"])
            self.assertEqual([c.name for c in fast.pdk.analysis_corners()], ["tt_nom"])
            self.assertEqual(len(fast.pdk.signoff_corners()), 9)


class Templates(unittest.TestCase):
    """Design templates (sipath.templates), rendered without running a flow."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_openframe_template_renders_a_loadable_project(self):
        from sipath import designfile, templates
        self.assertIn("openframe", [x["name"] for x in templates.listing()])
        files = templates.get("openframe").render(self.tmp, {"name": "demo", "inputs": "6", "outputs": "4"})
        self.assertEqual([os.path.relpath(f, self.tmp) for f in files],
                         ["design.yaml", "rtl/demo.sdc", "rtl/demo_wrapper.v", "rtl/user_core.v"])
        d, flow = designfile.load(os.path.join(self.tmp, "design.yaml"))
        self.assertEqual((d.name, d.top, d.harness), ("demo", "openframe_project_wrapper", "openframe"))
        self.assertEqual(flow[-1]["step"], "integrate")
        with open(os.path.join(self.tmp, "rtl", "demo_wrapper.v")) as f:
            v = f.read()
        self.assertIn("localparam IN_LO = 0, IN_HI = 6, OUT_LO = 7, OUT_HI = 10;", v)
        self.assertIn(".in(gpio_in[6:1])", v)
        self.assertNotIn("{{", v)
        with self.assertRaises(FileExistsError):
            templates.get("openframe").render(self.tmp, {"name": "demo"})

    def test_example_and_template_flows_use_declared_parameters(self):
        import glob
        from sipath import designfile, steps, templates
        templates.get("openframe").render(self.tmp, {})
        files = sorted(glob.glob(os.path.join(os.path.dirname(__file__), "..", "examples", "*.yaml")))
        for path in files + [os.path.join(self.tmp, "design.yaml")]:
            try:
                _, flow = designfile.load(path, generate=False)
            except FileNotFoundError:
                continue  # a parent of a macro not hardened here
            for item in flow:
                steps.check_params(item.get("fn", item["step"]), item.get("variants"))

    def test_template_parameters_are_checked(self):
        from sipath import templates
        t = templates.get("openframe")
        with self.assertRaisesRegex(ValueError, "17 pads: the east edge has 15"):
            t.values({"inputs": 10, "outputs": 6})
        with self.assertRaisesRegex(ValueError, "unknown parameter"):
            t.values({"pads": 3})
        with self.assertRaisesRegex(ValueError, "is not a int"):
            t.values({"inputs": "many"})
        with self.assertRaisesRegex(ValueError, "below 1"):
            t.values({"outputs": 0})


class UndefinedNames(unittest.TestCase):
    """Every global name a function of the package uses exists (a deleted or
    renamed helper is found here, not in a two-hour live run)."""

    def test_globals_referenced_by_functions_exist(self):
        import builtins
        import importlib
        import symtable
        here = os.path.join(os.path.dirname(__file__), "..")
        bad = []
        for f in sorted(os.listdir(here)):
            if not f.endswith(".py") or f == "__main__.py":
                continue
            mod = importlib.import_module(f"sipath.{f[:-3]}")
            with open(os.path.join(here, f)) as fh:
                table = symtable.symtable(fh.read(), f, "exec")
            stack = list(table.get_children())
            while stack:
                scope = stack.pop()
                stack.extend(scope.get_children())
                for s in scope.get_symbols():
                    if s.is_global() and s.is_referenced() and not hasattr(mod, s.get_name()) \
                            and not hasattr(builtins, s.get_name()):
                        bad.append(f"{f}: {scope.get_name()} uses {s.get_name()}")
        self.assertEqual(bad, [])


class SignoffUnits(unittest.TestCase):
    LIB = """.SUBCKT X__inv_1 A VGND VNB VPB VPWR Y
MI1 Y A VGND VNB nfet_01v8 m=1 w=0.65 l=0.15
MI2 Y A VPWR VPB pfet_01v8_hvt m=1 w=1.0 l=0.15
.ENDS X__inv_1
.SUBCKT X__conb_1 VGND VNB VPB VPWR HI LO
rI12 VGND LO sky130_fd_pr__res_generic_po
rI11 HI VPWR sky130_fd_pr__res_generic_po
.ENDS X__conb_1
.SUBCKT X__decap_4 VGND VNB VPB VPWR
MI2 VPWR VGND VPB pfet_01v8 m=1 w=1.0 l=1.0
.ENDS X__decap_4
.SUBCKT X__spare A
XI1 A A A A A X__nothere
.ENDS X__spare
"""
    TOP = """.SUBCKT t a y
Xu1 a VSS VSS VDD VDD y
+ X__inv_1
Xtie VSS VSS VDD VDD tie_hi tie_lo X__conb_1
Xu2 tie_hi VSS VSS VDD VDD n2 X__inv_1
Xd VSS VSS VDD VDD X__decap_4
.ENDS t
"""

    def test_reference_cdl(self):
        from sipath.signoff import reference_cdl
        text, info = reference_cdl(self.TOP, [self.LIB], {"*__conb_*": {"HI": "VPWR", "LO": "VGND"}}, ["VDD", "VSS"],
                                   "sky130_fd_pr__")
        self.assertEqual(info["missing"], [])
        self.assertEqual((info["subckts"], info["tie_cells"], info["mos_3node_fixed"]), (3, 1, 1))
        self.assertNotIn("X__spare", text)  # only what the design uses (the PDK's spare cell is broken)
        self.assertIn(".SUBCKT X__conb_1 VGND VNB VPB VPWR\n.ENDS X__conb_1", text)  # tie outputs are shorts
        self.assertIn("Xu2 VDD VSS VSS VDD VDD n2 X__inv_1", text)  # tie_hi merged into VDD
        self.assertIn("Xtie VSS VSS VDD VDD X__conb_1", text)
        self.assertIn(".SUBCKT t a y VDD VSS", text)  # supplies are ports
        self.assertIn("MI2 VPWR VGND VPWR VPB pfet_01v8", text)  # 3-node MOS: S = D
        _, info = reference_cdl(self.TOP.replace("X__decap_4", "X__gone"), [self.LIB], {}, [])
        self.assertEqual(info["missing"], ["X__gone"])

    def test_lyrdb_requires_a_marker_collection_for_each_split_and_the_expected_top(self):
        from pathlib import Path
        from sipath import signoff
        with tempfile.TemporaryDirectory() as td:
            clean, bad = Path(td, "clean.lyrdb"), Path(td, "other.lyrdb")
            template = "<report-database><top-cell>chip</top-cell>{}</report-database>"
            clean.write_text(template.format("<items/>"))
            self.assertEqual(signoff.parse_lyrdb(clean, top="chip")["count"], 0)
            for xml in ("<invalid>", "<other><items/></other>", template.format(""),
                        template.format("<items/><items/>"), template.format("<items><bad/></items>"),
                        template.format("<items>missing</items>"), "<report-database><items/></report-database>",
                        template.format("<items/>").replace("chip", "other")):
                with self.subTest(xml=xml), self.assertRaises(signoff.SignoffError):
                    bad.write_text(xml)
                    signoff.parse_lyrdb(bad, top="chip")
            bad.write_text(template.format(""))
            ctx = types.SimpleNamespace(params={}, threads=2, design=types.SimpleNamespace(top="chip"))
            def split(ctx, gds, opts, tag, top):
                return clean if tag == "_0" else bad
            with unittest.mock.patch.object(signoff, "_cfg", return_value={"drc_groups": [{}, {}]}), \
                    unittest.mock.patch.object(signoff, "_drc_run", side_effect=split), \
                    self.assertRaisesRegex(signoff.SignoffError, "other.lyrdb"):
                signoff.drc(ctx, "chip.gds")

    def test_lyrdb_parse(self):
        from sipath.signoff import parse_lyrdb
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "r.lyrdb")
        with open(p, "w") as fh:
            fh.write("<report-database><categories/><cells/><items>"
                     "<item><category>'m3.6'</category><cell>t</cell><values/></item>"
                     "<item><category>'m3.6'</category><cell>t</cell><values/></item>"
                     "<item><category>'li.1'</category><cell>t</cell><values/></item></items></report-database>")
        self.assertEqual(parse_lyrdb(p), {"count": 3, "by_rule": {"m3.6": 2, "li.1": 1}})

    def test_lyrdb_owner_attribution(self):
        from sipath.signoff import cell_owners, parse_lyrdb
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "r.lyrdb")
        item = "<item><category>'{}'</category><cell>{}</cell><values/></item>"
        with open(p, "w") as fh:
            fh.write("<report-database><top-cell>chip</top-cell><items>" + item.format("capm.2b_a", "cap_cell") + item.format("capm.2b_a", "cap_cell")
                     + item.format("nwell.6", "follower_amp$1") + item.format("m3.2", "chip")
                     + item.format("li.1", "pad_cell") + "</items></report-database>")
        ctx = types.SimpleNamespace(design=types.SimpleNamespace(macros=[
            Macro(inst="u_adc", lef="a.lef", gds="/x/adc.gds"), Macro(inst="u_dac", lef="d.lef", gds="/y/dac.gds.gz")]))
        owners = cell_owners(ctx, {"owners": {"cap_cell": "adc.gds", "follower_amp$1": "dac.gds.gz",
                                              "pad_cell": "io.gds", "VIA_M1M2": "def"}})
        r = parse_lyrdb(p, owners, "chip")
        self.assertEqual(r["by_owner"], {"macro u_adc": 2, "macro u_dac": 1, "top": 1, "library io.gds": 1})
        self.assertEqual(r["by_owner_rule"]["macro u_adc"], {"capm.2b_a": 2})

    def test_lef_pin_shorts_and_unique_pins(self):
        from sipath.signoff import lef_macros, lef_pin_shorts
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        lef = os.path.join(d, "p.lef")
        with open(lef, "w") as fh:
            fh.write("MACRO PAD\n  PIN A\n    PORT\n      LAYER met3 ;\n        RECT 0 0 10 10 ;\n    END\n  END A\n"
                     "  PIN B\n    PORT\n      LAYER met3 ;\n        RECT 10 2 20 8 ;\n    END\n  END B\n"
                     "  PIN C\n    PORT\n      LAYER met4 ;\n        RECT 0 0 10 10 ;\n    END\n  END C\n"
                     "  PIN A\n    PORT\n      LAYER met2 ;\n        RECT 50 0 60 10 ;\n    END\n  END A\n"
                     "END PAD\n")
        self.assertEqual(lef_macros(lef), {"PAD": ["A", "B", "C"]})  # A declared twice, listed once
        self.assertEqual(lef_pin_shorts(lef, "PAD"), {"B": "A"})  # touching on met3; C is on met4

    def test_lef_layer_cover(self):
        from sipath.lef import layer_cover
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        lef = os.path.join(d, "c.lef")
        with open(lef, "w") as fh:
            fh.write("MACRO DECAP\n  ORIGIN 1 0 ;\n  SIZE 4 BY 2 ;\n"
                     "  PIN A\n    PORT\n      LAYER li1 ;\n        RECT -1 0 1 2 ;\n      LAYER met1 ;\n"
                     "        RECT 1 0 9 2 ;\n    END\n  END A\n"  # x moved by ORIGIN: li1 0..2, met1 2..10
                     "  OBS\n    LAYER li1 ;\n      RECT MASK 1 0 0 2 1 ;\n      RECT 2 0 9 1 ;\n  END\n"  # 1..3, 3..5 cut at 4
                     "END DECAP\n"
                     "MACRO POLY\n  SIZE 1 BY 1 ;\n  OBS\n    LAYER li1 ;\n      POLYGON 0 0 1 0 0 1 ;\n  END\nEND POLY\n"
                     "MACRO EMPTY\n  SIZE 2 BY 1 ;\nEND EMPTY\n")
        cover = layer_cover((lef,), "li1")
        # li1: 0..2 x 0..2 (pin) + 1..4 x 0..1 (obstructions, the overlap once) = 4 + 2 of 8
        self.assertEqual(cover["DECAP"], (8.0, 0.75))
        self.assertEqual(cover["EMPTY"], (2.0, 0.0))
        self.assertNotIn("POLY", cover)  # a polygon: not guessed
        self.assertEqual(layer_cover((lef,), "met1")["DECAP"], (8.0, 0.5))  # clipped to the box

    def test_lef_macro_and_blackbox_policy(self):
        from sipath.signoff import lef_macro, lvs
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        lef = os.path.join(d, "m.lef")
        with open(lef, "w") as fh:
            fh.write("VERSION 5.7 ;\nMACRO IP_X\n  CLASS BLOCK ;\n  PIN DO[0]\n    DIRECTION OUTPUT ;\n  END DO[0]\n"
                     "  PIN VPWR\n    USE POWER ;\n  END VPWR\n  OBS\n  END\nEND IP_X\nEND LIBRARY\n")
        self.assertEqual(lef_macro(lef), ("IP_X", ["DO[0]", "VPWR"]))

        class Ctx:  # a macro with no cdl and no black-box opt-in: LVS refuses before any tool runs
            pdk = types.SimpleNamespace(name="p", signoff={"cell_cdl": []})
            design = types.SimpleNamespace(pads=[], macros=[Macro(inst="u_x", lef=lef)])
            session = None
        r = lvs(Ctx(), "unused.gds")
        self.assertFalse(r["match"])
        self.assertIn("macros without cdl ['u_x']", r["reason"])
        from sipath.signoff import blackboxes
        Ctx.design = types.SimpleNamespace(pads=[], macros=[Macro(inst="u_x", lef=lef, abstract=True)])
        self.assertEqual(blackboxes(Ctx(), masters=[]), {"u_x": "IP_X"})  # abstract implies an LVS black box
        bad = Design(name="t", top="t", netlist="n.v", sdc="s.sdc", mode="die", die=(0, 0, 10, 10),
                     macros=[Macro(inst="u_x", lef=lef, lvs="shallow")])
        with self.assertRaisesRegex(MissingInput, "macro u_x: lvs must be 'blackbox' or absent"):
            bad.validate(check_pdk_files=False)

    @unittest.skipUnless(SKY130A, "no open_pdks sky130A tree")
    def test_min_area_planner(self):
        from sipath import minarea
        tl = load_pdk("sky130A", platforms="/p").tech_lef
        r = minarea.tech_rules(tl)
        self.assertEqual((r["layers"]["met3"]["area"], r["layers"]["met3"]["spacing"], r["layers"]["met3"]["dir"]),
                         (0.24, 0.3, "H"))
        self.assertEqual(r["vias"]["M2M3_PR"]["met3"], (-0.165, -0.165, 0.165, 0.165))
        isl = [(48150, 61390, 48680, 61690), (48365, 61375, 48695, 61705), (48110, 61380, 48490, 61700)]
        self.assertEqual(minarea.union_area(isl), 190500)  # the jog found by signoff DRC: 0.19 um2
        box, _ = minarea.plan_patch(isl, r["layers"]["met3"], 1000, [])
        self.assertGreaterEqual((box[2] - box[0]) * (box[3] - box[1]), 240000)
        box, _ = minarea.plan_patch(isl, r["layers"]["met3"], 1000, [(49000, 61300, 50000, 61800)])  # neighbour east
        self.assertEqual(box[2], 48695)  # grows west only: the east side keeps its spacing
        self.assertEqual(minarea.plan_patch(isl, r["layers"]["met3"], 1000,
                                            [(47000, 61300, 47750, 61800), (49000, 61300, 50000, 61800)])[0], "blocked")


class UartExamples(unittest.TestCase):
    def test_uart_flows_plan_without_tools(self):
        from pathlib import Path
        from sipath import designfile
        root = Path(__file__).resolve().parents[1] / "examples"
        for name in ("uart_fifo", "openframe_uart"):
            with self.subTest(name=name):
                self.assertEqual(designfile.plan(str(root / (name + ".yaml")))["problems"], [])

    def test_clock_clustering_options_are_opt_in_and_validated(self):
        from sipath import params
        from sipath.tools.openroad import tcl
        pdk = sky130hd("/p")
        self.assertNotIn("-distance_between_buffers", tcl.cts(pdk, ["clk"]))
        cmd = tcl.cts(pdk, ["clk"], 8, 2, 20.0)
        for flag in ("-sink_clustering_size 8", "-sink_clustering_levels 2", "-distance_between_buffers 20.0"):
            self.assertIn(flag, cmd)
        with self.assertRaises(ValueError):
            params.check("cts", {"sink_clustering_size": 0})


from .pin_constraints_cases import PinConstraints


class DesignFiles(unittest.TestCase):
    def test_examples_load_and_match_their_netlists(self):
        ex = os.path.join(os.path.dirname(__file__), "..", "examples")
        from sipath import designfile
        for name in ("dp8", "mcu8", "ihp_add8"):
            d, steps_ = designfile.load(os.path.join(ex, name + ".yaml"))
            self.assertEqual(d.name, name)
            self.assertTrue(all(os.path.isfile(f) for f in d.input_files()), name)
            insts = {i.name for i in read_verilog(d.netlist).instances}
            for dp in d.datapaths:
                cells = dp.cells if dp.kind == "column" else [c for r in dp.cells for c in r if c]
                self.assertLessEqual(set(cells), insts, (name, dp.name))
            for p in d.pads:
                self.assertIn(p.inst, insts)
            self.assertEqual(steps_[0]["step"], "floorplan")
            self.assertIn(steps_[-1]["step"], ("extract", "signoff"))

    def test_unknown_field_and_defaults(self):
        from sipath import designfile
        with self.assertRaises(ValueError):
            designfile.design_from_dict({"name": "x", "top": "x", "mode": "macro", "netlist": "a.v", "sdc": "a.sdc",
                                         "bogus": 1}, "/b")
        d = designfile.design_from_dict({"name": "x", "top": "x", "mode": "macro", "netlist": "a.v", "sdc": "s.sdc",
                                         "floorplan_def": "f.def", "pdk": "ihp-sg13g2-orfs"}, "/b")
        self.assertEqual((d.netlist, d.floorplan_def), ("/b/a.v", "/b/f.def"))
        self.assertEqual([s["step"] for s in designfile.default_flow(d)],
                         ["floorplan", "physical", "place", "cts", "route_analog", "route_digital", "route_repair",
                          "extract"])


class TclQuoting(unittest.TestCase):
    NASTY = TCL_NASTY

    def test_parse_inverts_quote(self):
        from sipath.tclquote import q, qlist, tcl_parse, tcl_words
        for v in self.NASTY:
            self.assertEqual(tcl_words(q(v)), [v] if v else [""], v)
        self.assertEqual(tcl_words(qlist(self.NASTY)[1:-1]), self.NASTY)
        self.assertEqual(tcl_parse('a {b c} {d {e f}} "x y" w\\ z {} {a[0]}'),
                         ["a", ["b", "c"], ["d", ["e", "f"]], "x y", "w z", [], "a[0]"])

    def test_no_substitution_possible(self):
        from sipath.tclquote import q
        for v in ("a}b", "x]y[exec rm]", "$env(HOME)"):
            out = q(v)
            self.assertTrue(out.startswith("{") or "\\" in out, out)


class CdlnsWorkClock(unittest.TestCase):
    """The cdlns placer's work clock (third_party/work_clock.py): its schedule follows work, not the machine."""

    def load(self):
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "third_party", "work_clock.py")
        spec = importlib.util.spec_from_file_location("work_clock", path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_reads_are_charged_by_line_and_only_for_the_pinned_file(self):
        import hashlib
        wc = self.load()
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "placer.py")
            with open(src, "w") as f:
                f.write("def run(clock):\n    a = clock.time()\n    b = clock.time()\n    return a, b\n")
            sha = hashlib.sha256(_read_bytes(src)).hexdigest()
            ns = {}
            exec(compile(_read_text(src), src, "exec"), ns)
            clock = wc.WorkClock(src, {3: 0.5}, tick=0.01)
            self.assertEqual(ns["run"](clock), (0.01, 0.51))  # line 2: the tick; line 3: its charge
            self.assertEqual(ns["run"](wc.WorkClock(src, {3: 0.5}, tick=0.01)), (0.01, 0.51))  # same work, same times
            self.assertEqual(wc.work_clock(src, sha).charges, wc.CHARGES)
            self.assertEqual(wc.work_clock(src, "0" * 64).charges, {})  # another version: the uniform tick
        self.assertAlmostEqual(wc.TICK * 2 * 282, 1.0)  # two reads per annealing iteration, 282 iterations/s


class Snapshots(unittest.TestCase):
    """Layout pictures after every step (config snapshots): which attempts, never fatal."""

    def test_selected_all_and_failures(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            def att(i, status, ck):
                a = Attempt(f"place.{i}", "place", i, {}, None, td, status=status)
                a.checkpoint = os.path.join(td, ck)
                open(a.checkpoint, "w").close()
                return a
            atts = [att(0, "selected", "p0.odb"), att(1, "rejected", "p1.odb"), att(2, "failed", "p2.odb")]
            run = types.SimpleNamespace(selected=atts[0], attempts=atts)
            flow = types.SimpleNamespace(workdir=td, runner=None, save_graph=lambda: None)
            drawn = []

            def fake_render(odb, png, runner=None):
                if odb.endswith("p1.odb"):
                    raise RuntimeError("no display")
                drawn.append(os.path.basename(png))
                open(png, "w").close()
            with unittest.mock.patch("sipath.viz.render", fake_render):
                self.assertEqual([os.path.basename(x) for x in designfile.snapshot(flow, run)], ["place.0.png"])
                with self.assertLogs("sipath", "WARNING"):
                    designfile.snapshot(flow, run, "all")  # place.1 fails: logged; place.2 failed: not drawn
            self.assertEqual(drawn, ["place.0.png"])  # drawn once: the second call found it up to date
            tool = types.SimpleNamespace(selected=att(3, "selected", "x.synth.v"), attempts=[])
            self.assertEqual(designfile.snapshot(flow, tool), [])  # not a layout


class Metrics2(unittest.TestCase):
    """Power per stage, peak memory, and metrics.json in METRICS2.1 names."""

    def test_power_report_parsing(self):
        from sipath.steps.common import power_metrics
        rpt = ("== corner tt_nom\nGroup Internal Switching Leakage Total\n"
               "Total                  4.04e-04   3.48e-04   1.44e-09   7.52e-04 100.0%\n"
               "== corner ss_max\nTotal                  3.23e-04   2.79e-04   1.02e-06   6.03e-04 100.0%\n")
        with tempfile.TemporaryDirectory() as td:
            f = os.path.join(td, "p.rpt")
            _write_text(f, rpt)
            m = power_metrics(f)
            self.assertEqual((m["power_total_w"], m["power_leakage_w"], m["power_total_w_ss_max"]),
                             (7.52e-04, 1.44e-09, 6.03e-04))  # the typical corner first
            _write_text(f, "report_power failed: no libraries\n")
            self.assertEqual(power_metrics(f), {})
        self.assertEqual(power_metrics("/nonexistent.rpt"), {})

    def test_peak_memory_through_the_checkpoint_store(self):
        from sipath.tools.openroad.checkpoint import PEAK_MEMORY_TCL, OpenRoadCheckpoints
        s = FakeSession(".", responses={"::flow_metrics": "wns 1.0", "::flow_timing_prep": "placement",
                                        PEAK_MEMORY_TCL: "204800"})
        m = OpenRoadCheckpoints().metrics(s)
        self.assertEqual((m["wns"], m["mem_peak_mb"]), (1.0, 200.0))
        s2 = FakeSession(".", responses={"::flow_metrics": "wns 1.0"})
        self.assertNotIn("mem_peak_mb", OpenRoadCheckpoints().metrics(s2))  # no /proc: no number, not a guess

    def test_metrics2_names_stages_and_finals(self):
        from sipath import report
        g = {"design": "d", "steps": {"synth": {"selected": "synth.0"}, "cts": {"selected": "cts.0"},
                                      "signoff": {"selected": "signoff.0"}},
             "attempts": [{"id": "synth.0", "step": "synth", "parent": None, "seconds": 3.0,
                           "metrics": {"synth_area_um2": 100.0, "synth_wns_ns": -1.0}},
                          {"id": "cts.0", "step": "cts", "parent": "synth.0", "seconds": 5.0,
                           "metrics": {"wns": 0.5, "wns_ss_max": 0.2, "mem_peak_mb": 250.0,
                                       "heatmap_rudy_hot_share": 0.1, "parasitics": "placement"}},
                          {"id": "signoff.0", "step": "signoff", "parent": "cts.0", "seconds": 9.0,
                           "metrics": {"wns": 0.4, "lvs_match": True, "power_total_w": 1e-3, "drc_signoff": 0}}]}
        m = report.metrics2(g)
        self.assertEqual((m["synth__design__instance__area"], m["cts__timing__setup__ws"],
                          m["cts__timing__setup__ws__corner:ss_max"], m["cts__mem__peak"]), (100.0, 0.5, 0.2, 250.0))
        self.assertEqual((m["timing__setup__ws"], m["design__lvs_error__count"], m["power__total"],
                          m["klayout__drc_error__count"], m["heatmap__rudy__hot_share"]), (0.4, 0, 1e-3, 0, 0.1))
        self.assertNotIn("design__instance__area", m)  # synthesis's estimate keeps its prefix
        self.assertEqual(m["finish__runtime__total"], 9.0)

    def test_view_export_preserves_signed_off_slacks_in_regenerated_reports(self):
        import csv
        from pathlib import Path
        from sipath import report
        # Put the estimates last to catch reliance on JSON key order. The losing branch has better timing.
        g = {"design": "d", "head": "views.0", "steps": {"signoff": {"selected": "signoff.0"},
                                                           "views": {"selected": "views.0"}}, "attempts": [
            {"id": "signoff.0", "step": "signoff", "status": "selected", "parent": None,
             "metrics": {"sta_wns_ss": -0.12, "sta_wns_tt": 0.6, "sta_whs_ff": -0.04, "sta_whs_tt": 0.5,
                         "wns_ss": 0.3, "whs_ff": 0.1, "wns": 0.3, "whs": 0.1}},
            {"id": "views.0", "step": "views", "status": "selected", "parent": "signoff.0",
             "metrics": {"wns": 0.4, "whs": 0.2, "wns_ss": 0.4, "whs_ff": 0.2, "parasitics": "placement"}},
            {"id": "signoff.1", "step": "signoff", "status": "rejected", "parent": None,
             "metrics": {"sta_wns_ss": 3, "sta_whs_ff": 2}}]}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_json(root / "graph.json", g)
            report.write(td)
            self.assertEqual(_read_json(root / "graph.json"), g)
            with (root / "metrics.csv").open(newline="") as f:
                csv_metrics = dict(csv.reader(f))
            for m in (_read_json(root / "metrics.json"), csv_metrics):
                for prefix in ("", "finish__"):
                    self.assertEqual(float(m[prefix + "timing__setup__ws"]), -0.12)
                    self.assertEqual(float(m[prefix + "timing__hold__ws"]), -0.04)
                    self.assertEqual(float(m[prefix + "timing__setup__ws__corner:ss"]), -0.12)
                    self.assertEqual(float(m[prefix + "timing__hold__ws__corner:ff"]), -0.04)
                self.assertEqual(float(m["views__timing__setup__ws"]), 0.4)
            for name in ("report.md", "report.html"):
                page = (root / name).read_text()
                self.assertIn("wns -0.12", page)
                self.assertIn("wns 0.4 (placement estimate)", page)

    def test_current_layout_and_latest_timing_control_final_slack(self):
        from sipath import report
        attempts = [{"id": "a", "step": "timing", "metrics": {"sta_wns_old": -1, "sta_whs_ff": 0.2}},
                    {"id": "b", "step": "recheck", "parent": "a", "outputs": {"check_only": "timing"},
                     "metrics": {"sta_wns_ss": 0.1, "sta_wns_tt": None, "sta_wns_bad": False}},
                    {"id": "c", "step": "export@place.2", "parent": "b", "modifies_layout": False,
                     "metrics": {"wns": 0.9, "whs": 0.8, "wns_tt": 0.7}},
                    {"id": "d", "step": "views", "parent": "c", "kind": "eco", "metrics": {"wns": -0.3}},
                    {"id": "e", "step": "signoff", "parent": "d", "metrics": {"sta_wns_ss": -0.4}}]

        def at(head):
            return report.metrics2({"attempts": attempts, "head": head})

        m = at("c")
        self.assertEqual((m["timing__setup__ws"], m["timing__hold__ws"]), (0.1, 0.2))
        self.assertEqual([k for k in m if k.startswith("timing__setup__ws__")], ["timing__setup__ws__corner:ss"])
        m = at("d")
        self.assertEqual(m["timing__setup__ws"], -0.3)
        self.assertNotIn("timing__hold__ws", m)
        self.assertNotIn("timing__setup__ws__corner:ss", m)
        self.assertEqual(at("e")["timing__setup__ws"], -0.4)

    def test_missing_signoff_slack_does_not_publish_estimated_slack(self):
        from sipath import report
        g = {"head": "v", "attempts": [
            {"id": "s", "step": "signoff", "metrics": {"wns": 1, "sta_wns_ss": None, "sta_wns_tt": float("nan")}},
            {"id": "v", "step": "views", "parent": "s", "metrics": {"wns": 2, "wns_ss": 3, "whs": 0.1}}]}
        m = report.metrics2(g)
        self.assertNotIn("finish__timing__setup__ws", m)
        self.assertNotIn("timing__setup__ws", m)
        self.assertNotIn("timing__setup__ws__corner:ss", m)
        self.assertEqual(m["timing__hold__ws"], 0.1)  # no hold STA was recorded

    def test_extracted_timing_survives_checks_without_sta(self):
        from sipath import report
        extract = {"id": "x", "step": "extract", "metrics": {
            "parasitics": "rcx", "wns": -0.2, "tns": -0.5, "whs": 0.1, "wns_ss": -0.2, "wns_tt": 0.4, "whs_ss": 0.1}}
        estimate = {"parasitics": "placement", "wns": 0.3, "tns": 0.0, "whs": 0.2, "wns_ss": 0.3, "wns_ff": 0.9}
        drc = {"id": "d", "step": "drc", "parent": "x", "outputs": {"check_only": "drc"}, "metrics": estimate}
        fill = {"id": "f", "step": "fill", "parent": "d", "metrics": estimate}
        m = report.metrics2({"head": "d", "attempts": [extract, drc]})
        self.assertEqual({k: v for k, v in m.items() if k.startswith("timing__")},
                         {"timing__setup__ws": -0.2, "timing__setup__tns": -0.5, "timing__hold__ws": 0.1,
                          "timing__setup__ws__corner:ss": -0.2, "timing__setup__ws__corner:tt": 0.4,
                          "timing__hold__ws__corner:ss": 0.1})
        self.assertEqual(m["drc__timing__setup__ws"], 0.3)  # the estimate keeps its prefix
        m = report.metrics2({"head": "f", "attempts": [extract, drc, fill]})  # an edit: only the estimate is left
        self.assertEqual((m["timing__setup__ws"], m["timing__setup__tns"]), (0.3, 0.0))

    def test_signoff_total_slack_and_corners_outlast_later_analyses(self):
        from sipath import report
        extract = {"id": "x", "step": "extract", "metrics": {"parasitics": "rcx", "wns": 0.1, "tns": 0.0, "whs": 0.1}}
        ppa = {"id": "p", "step": "ppa", "parent": "s", "metrics": {
            "parasitics": "rcx", "wns": 0.8, "tns": 0.0, "whs": 0.3, "wns_tt": 0.8}}
        for sta, tns in (({"sta_wns_ss": -0.2, "sta_wns_tt": 0.4, "sta_tns_ss": -0.7, "sta_tns_tt": 0.0}, -0.7),
                         ({"sta_wns_ss": -0.2, "sta_wns_tt": 0.4}, None),  # recorded before signoff kept it
                         ({"sta_wns_ss": 0.2, "sta_wns_tt": 0.4}, 0.0)):
            with self.subTest(sta=sta):
                signoff = {"id": "s", "step": "signoff", "parent": "x", "outputs": {"check_only": "signoff"},
                           "metrics": dict(sta, sta_whs_ss=0.05, parasitics="placement", wns=0.5, tns=0.0, whs=0.6)}
                m = report.metrics2({"head": "p", "attempts": [extract, signoff, ppa]})
                for prefix in ("", "finish__"):
                    self.assertEqual(m[prefix + "timing__setup__ws"], sta["sta_wns_ss"])
                    self.assertEqual(m[prefix + "timing__hold__ws"], 0.05)
                    self.assertEqual(m.get(prefix + "timing__setup__tns"), tns)
                    self.assertEqual(m.get(prefix + "timing__setup__tns__corner:ss"), tns)


class SdcDependencies(unittest.TestCase):
    """What a resume must hash for a constraints script, and when it cannot tell (sipath.sdc.dependencies)."""

    def test_deterministic_tcl_is_followed_and_external_inputs_are_opaque(self):
        from sipath.sdc import dependencies
        with tempfile.TemporaryDirectory() as td:
            clock = os.path.join(td, "clock.sdc")
            with open(clock, "w") as fh:
                fh.write("create_clock -period 10 [get_ports clk]\n")
            cases = {  # script -> (files it sources, opaque)
                # ORFS style: variables, a port query in a variable, expr, current_design, a list filter
                "current_design top\nset clk_period 10\nset clk_port [get_ports clk]\n"
                "create_clock -name core -period $clk_period $clk_port\n"
                "set ins [lsearch -inline -all -not -exact [all_inputs] $clk_port]\n"
                "set_input_delay [expr $clk_period * 0.2] -clock core $ins\n": ([], False),
                "set data {}\nforeach p [get_ports {in[*]}] {\n  if {[get_name $p] ne {in[0]}} { lappend data $p }\n}\n"
                "set_input_delay 2 -clock core $data\n": ([], False),
                "create_clock -name file -period 1 [get_ports clk]\n": ([], False),  # an argument, not a command
                f"source {{{clock}}}\n": ([clock], False),
                f"::source {{{clock}}}\n": ([clock], False),
                f"::read_sdc {{{clock}}}\n": ([clock], False),
                f"set dir {td}\nappend dir /sub\n::source $dir/clock.sdc\n": ([], True),
                "set cmd ::source\n$cmd /elsewhere.sdc\n": ([], True),
                "set t [::clock seconds]\n": ([], True),
                f"read_sdc \\\n  {clock}\n": ([clock], False),
                f"set dir {{{td}}}\nsource $dir/clock.sdc\n": ([clock], False),
                f"set dir {td}\nset dir /elsewhere\nsource $dir/clock.sdc\n": ([], True),  # set twice
                "set p $::env(CLOCK_PERIOD)\ncreate_clock -period $p [get_ports clk]\n": ([], True),
                "source clock.sdc\n": ([], True),  # relative: the tool's working directory
                "set d [pwd]\nsource $d/clock.sdc\n": ([], True),
                "foreach f {a.sdc b.sdc} { source $f }\n": ([], True),
                "foreach f [glob /x/*.sdc] {\n  puts $f\n}\n": ([], True),
                "set when [exec date]\n": ([], True),
                "eval [list create_clock -period 1 [get_ports clk]]\n": ([], True),
                # #161: OpenSTA's list operation on queries reads no file (picorv32's SDC)
                "create_clock -period 10 [get_ports clk]\n"
                "set_input_delay 2 -clock clk [delete_from_list [all_inputs] [get_ports clk]]\n": ([], False),
                "set ins [delete_from_list [all_inputs] [get_ports {clk rst}]]\n"
                "set_input_delay 2 -clock clk $ins\n": ([], False),
            }
            for i, (text, (want, want_opaque)) in enumerate(cases.items()):
                with self.subTest(text=text):
                    p = os.path.join(td, f"top{i}.sdc")
                    with open(p, "w") as fh:
                        fh.write(text)
                    got, opaque = dependencies(p)
                    self.assertEqual((got, bool(opaque)), (want, want_opaque))

    def test_conditional_sources_never_reuse_an_obsolete_binding(self):
        from pathlib import Path
        from sipath.sdc import dependencies
        with tempfile.TemporaryDirectory() as td:
            top = Path(td, "root.sdc")
            for sep in (" ", "\t", "\\\n  "):
                for prefix in ("", "::"):
                    for body in ("if%s{1} {set policy /active.sdc}",
                                 "foreach%spolicy {/active.sdc} {\n}"):
                        with self.subTest(sep=sep, prefix=prefix, body=body):
                            top.write_text(f"set policy /default.sdc\n{prefix}{body % sep}\nsource $policy\n")
                            reasons = {}
                            self.assertEqual(dependencies(str(top), reasons=reasons), ([], [str(top)]))
                            self.assertIn("source $policy", reasons[str(top)])

    def test_an_opaque_script_names_its_statement(self):
        """#161: the first statement whose inputs cannot be read from its text, with its line number (continuation
        lines counted); a resume says it once."""
        from sipath.sdc import dependencies
        from sipath.scheduler import _unverified_sdc
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "top.sdc")
            with open(p, "w") as fh:
                fh.write("# clocks\ncreate_clock -period 10 \\\n  [get_ports clk]\nset t [clock seconds]\n"
                         "set u [exec date]\n")
            reasons = {}
            self.assertEqual(dependencies(p, reasons=reasons), ([], [p]))
            self.assertEqual(reasons, {p: "line 4: set t [clock seconds]"})
            gone = os.path.join(td, "gone.sdc")
            dependencies(gone, reasons=reasons)
            self.assertTrue(reasons[gone].startswith("cannot be read"))
            d = types.SimpleNamespace(sdc=p, signoff_sdc=None)
            self.assertEqual(_unverified_sdc(d, [p]), f"{p} (line 4: set t [clock seconds])")

    def test_a_resume_says_once_why_it_reuses_nothing(self):
        """#161: an opaque SDC makes every step run again; one warning names the statement, not one per step."""
        from sipath import demo
        with tempfile.TemporaryDirectory() as td:
            sdc = os.path.join(td, "top.sdc")
            with open(sdc, "w") as fh:
                fh.write("create_clock -period 10 [get_ports clk]\nset t [clock seconds]\n")

            def flow(resume):
                return Flow(Design("fake", "fake", "x.v", sdc, "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                            demo.fake_factory(), validate_inputs=False, resume=resume)
            f = flow(False)
            r = f.step("a", demo.fake_step())
            f.step("b", demo.fake_step(), parent=r.selected)
            with self.assertLogs("sipath", "INFO") as logs:
                f2 = flow(True)
            warnings = [m for m in logs.output if m.startswith("WARNING")]
            self.assertEqual(len(warnings), 1, logs.output)
            self.assertIn("resume reuses nothing (2 steps run again)", warnings[0])
            self.assertIn(f"{sdc} (line 2: set t [clock seconds])", warnings[0])
            self.assertEqual(len([m for m in logs.output if "recorded result not reused" in m]), 2)
            self.assertEqual(f2.steps, {})

    def test_every_example_sdc_can_be_fingerprinted(self):
        import glob
        from sipath.sdc import dependencies
        examples = glob.glob(os.path.join(os.path.dirname(__file__), "..", "examples", "**", "*.sdc"), recursive=True)
        self.assertTrue(examples)
        self.assertEqual([p for p in examples if dependencies(p)[1]], [])


class SdcClocks(unittest.TestCase):
    """Clock ports from the SDC when a design file does not name them (sipath.sdc)."""

    def test_clocks_in_if_and_foreach_bodies_reach_the_design_and_synthesis(self):
        from pathlib import Path
        from sipath import designfile, sdc, synth
        base = {"name": "t", "top": "t", "mode": "macro", "netlist": "t.v", "sdc": "t.sdc", "pdk": "sky130A"}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "t.sdc")
            for block in ("if {1} {\n  create_clock -name c -period 5 [get_ports wb_clk_i]\n}",
                          "foreach x {1} {\n  create_clock -period 5 [get_ports wb_clk_i]\n}",
                          "foreach pin [get_ports {a b}] {create_clock -period 5 [get_ports wb_clk_i]}",
                          "foreach port {wb_clk_i} {if {1} {set t 5; create_clock -period $t [get_ports $port]}}"):
                with self.subTest(block=block):
                    path.write_text(block)
                    self.assertEqual(sdc.clock_ports(path), ["wb_clk_i"])
                    self.assertEqual(designfile.design_from_dict(base, td).clock_ports, ["wb_clk_i"])
                    self.assertEqual(synth.clock_period_ps(path), 5000)
                    self.assertEqual(synth.clock_period_ps(path, "wb_clk_i"), 5000)
                    path.write_text("create_clock -period 12 [get_ports sys]; " + block)
                    self.assertEqual(sdc.clock_ports(path), ["sys", "wb_clk_i"])
                    self.assertEqual(synth.clock_period_ps(path), 12000)
                    self.assertEqual(synth.clock_period_ps(path, "wb_clk_i"), 5000)

    def test_clock_branches_do_not_execute_data_or_share_local_assignments(self):
        from pathlib import Path
        from sipath import sdc, synth
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "branches.sdc")
            path.write_text("set p 5; set data {create_clock -period 1 [get_ports ignored]}\n"
                            "if {[info exists fast]} then {set p 3; create_clock -period $p [get_ports core]} "
                            "elseif {$other} {create_clock -period $p [get_ports aux]} "
                            "else {create_clock -period $p [get_ports core]}\n"
                            "foreach pin {a b} {create_clock -period 7 [get_ports $pin]}\n")
            self.assertEqual(sdc.clock_ports(path), ["core", "aux", "a", "b"])
            self.assertIsNone(synth.clock_period_ps(path))  # ABC must not take an arbitrary branch's period
            self.assertIsNone(synth.clock_period_ps(path, "core"))
            self.assertEqual(synth.clock_period_ps(path, "aux"), 5000)
            self.assertEqual(synth.clock_period_ps(path, "b"), 7000)
            path.write_text("set p 5; if {$fast} {set p 3}; create_clock -period $p [get_ports sys]")
            self.assertEqual(sdc.clock_ports(path), ["sys"])
            self.assertIsNone(synth.clock_period_ps(path, "sys"))

    def test_grouped_scalar_bindings_are_values_when_building_clock_names(self):
        from pathlib import Path
        from sipath import designfile, sdc, synth
        base = dict(name="c", top="c", mode="macro", netlist="c.v", sdc="c.sdc", pdk="sky130A")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "c.sdc")
            for prefix in ("core", "{core}", '"core"', '"$root"'):
                with self.subTest(prefix=prefix):
                    path.write_text("set root {core}\nset p " + prefix +
                                    '\nset suffix "_clk"\ncreate_clock -period 10 [get_ports ${p}$suffix]\n')
                    self.assertEqual(sdc.clock_ports(path), ["core_clk"])
                    self.assertEqual(designfile.design_from_dict(base, td).clock_ports, ["core_clk"])
                    self.assertEqual(synth.clock_period_ps(path, "core_clk"), 10000)
            path.write_text('set root core; set p {$root}; create_clock -period 10 [get_ports ${p}_clk]\n')
            self.assertNotIn("core_clk", sdc.clock_ports(path))
            path.write_text('set ports {core_clk aux_clk}; create_clock -period 10 [get_ports $ports]\n')
            self.assertEqual(sdc.clock_ports(path), ["core_clk", "aux_clk"])

    def test_clock_port_set_in_a_branch_reaches_the_design(self):
        from pathlib import Path
        from sipath import designfile, sdc, synth
        base = {"name": "t", "top": "t", "mode": "macro", "netlist": "t.v", "sdc": "t.sdc", "pdk": "sky130A"}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "t.sdc")
            for block, port in (
                ("if {[info exists ::env(CLOCK_PORT)]} {\n  set pin $::env(CLOCK_PORT)\n"
                 "} else {\n  set pin wb_clk_i\n}", "wb_clk_i"),
                ("if {![info exists pin]} {\n  set pin wb_clk_i\n}", "wb_clk_i"),
                ("if {$mode} {set pin ck} else {set pin ck}", "ck"),
                ("foreach name {sys wb_clk_i} {set pin $name}", "wb_clk_i"),
            ):
                with self.subTest(block=block):
                    path.write_text(block + "\ncreate_clock -period 25 [get_ports $pin]\n")
                    self.assertEqual(sdc.clock_ports(path), [port])
                    self.assertEqual(designfile.design_from_dict(base, td).clock_ports, [port])
                    self.assertEqual(synth.clock_period_ps(path, port), 25000)

    def test_clock_port_alternatives_survive_until_reassigned(self):
        from pathlib import Path
        from sipath import sdc, synth
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "branches.sdc")
            # DFFRAM selects a port collection, then creates just one clock.
            path.write_text("set pins [get_ports stale]\n"
                            "if {$a} {set pins [get_ports CLK]} "
                            "elseif {$b} {set pins [get_ports {clk0 clk1}]} "
                            "else {set pins [get_ports clk]}\n"
                            "set targets $pins; create_clock -period 5 $targets\n")
            self.assertEqual(sdc.clock_ports(path), ["clk"])  # one clock: CTS stops on a port the netlist lacks
            for port in ("CLK", "clk0", "clk1", "clk"):
                self.assertEqual(synth.clock_period_ps(path, port), 5000)
            path.write_text("set pin a; if {$mode} {set pin b}; set pins [get_ports $pin]\n"
                            "set pin c; create_clock -period 5 $pins; create_clock -period 7 [get_ports $pin]")
            self.assertEqual(sdc.clock_ports(path), ["b", "c"])
            self.assertEqual(synth.clock_period_ps(path, "c"), 7000)
            path.write_text("if {$mode} {set bank A; set bit 0} else {set bank B; set bit 1}\n"
                            "create_clock -period 5 [get_ports ${bank}${bit}]")
            self.assertTrue(set(sdc.clock_ports(path)) <= {"A0", "B1"})  # never invent A1 or B0
            for block, port in (
                    ("set pin clk; if {$gl} {set pin clk_gl}", "clk_gl"),
                    ("set pin clk; if {$gl} {set pin clk_gl} else {}", "clk_gl"),
                    ("set pin absent; if {1} {set pin clk} else {set mode unused}", "clk"),
                    ("set pin absent; if {$x} {set pin clk} else {if {$y} {set mode 1}}", "clk"),
                    ("set pin a; if {$x} {set pin b} else {if {$y} {set pin c} else {set mode 1}}", "c"),
                    ("set pin a; if {$x} {set pin b} else {if {$y} {set pin a}}", "a"),
                    ("set pin a; if {$x} {set pin b} else {set pin a}", "a"),
                    ("if {$x} {set pin wb} else {set pin $::env(PIN)}", "wb"),  # resolved when Tcl runs: not a name
                    ("set pin clk; if {$x} {if {$y} {set pin deep}}", "deep"),
                    ("set pin clk; foreach p $list {set pin last}", "last")):
                with self.subTest(block=block):
                    path.write_text(block + "\ncreate_clock -period 5 [get_ports $pin]\n")
                    self.assertEqual(sdc.clock_ports(path), [port])

    def test_clock_period_after_a_block_requires_agreement(self):
        from pathlib import Path
        from sipath import synth
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "period.sdc")
            for block, expected in (
                ("if {![info exists p]} { set p 25 }", 25000),
                ("if {$a} {set p 25} else {set p 25.0}", 25000),
                ("if {$a} {set p 25} else {set p 15}", None),
                ("set p 25; if {$a} {set p $::env(PERIOD_NS)}", None),
                ("set p 25; if {$a} {set p 15}; set p 10", 10000),
            ):
                with self.subTest(block=block):
                    path.write_text(block + "\ncreate_clock -period $p [get_ports clk]\n")
                    self.assertEqual(synth.clock_period_ps(path), expected)
                    self.assertEqual(synth.clock_period_ps(path, "clk"), expected)
            # The first clock depends on whether the conditional ran.
            path.write_text("set p 10; if {$mode} {create_clock -period 5 [get_ports a]}\n"
                            "create_clock -period $p [get_ports b]")
            self.assertIsNone(synth.clock_period_ps(path))
            self.assertEqual(synth.clock_period_ps(path, "b"), 10000)

    def test_create_clock_accepts_only_unambiguous_option_prefixes(self):
        from pathlib import Path
        from sipath import sdc, synth
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "abbreviated.sdc")
            for opts in ("-name c -per 5 -wave {0 2.5}", "-a -n c -p 5 -w {0 2.5} -com {port -period 9}"):
                with self.subTest(opts=opts):
                    path.write_text(f"create_clock {opts} [get_ports core_clk]")
                    self.assertEqual(sdc.clock_ports(path), ["core_clk"])
                    self.assertEqual(synth.clock_period_ps(path, "core_clk"), 5000)
                    self.assertEqual(synth.clock_period_ps(path), 5000)
            path.write_text("create_clock -per 40 -na core_clk")
            self.assertIsNone(synth.clock_period_ps(path, "core_clk"))
            for option in ("-domain", "-", "-periodic"):
                path.write_text(f"create_clock -per 5 {option} c [get_ports core_clk]")
                self.assertEqual(sdc.clock_ports(path), [])
                self.assertIsNone(synth.clock_period_ps(path))

    def test_bare_and_list_clock_targets_are_shared_with_synthesis(self):
        from pathlib import Path
        from sipath import designfile, sdc, synth
        base = dict(name="t", top="t", mode="macro", netlist="t.v", sdc="t.sdc", pdk="sky130A")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "t.sdc")
            for source in ("core_clk", "$pin", "[get_ports -quiet core_clk]", "[get_ports [list $pin]]",
                           "[get_ports [list {core_clk}]]", "[list core_clk]"):
                with self.subTest(source=source):
                    path.write_text("set pin core_clk; create_clock -name c -period 5 " + source)
                    self.assertEqual(designfile.design_from_dict(base, td).clock_ports, ["core_clk"])
                    self.assertEqual(synth.clock_period_ps(path, "core_clk"), 5000)
            path.write_text("create_clock -period 5 [get_ports [list a b]]")
            self.assertEqual(sdc.clock_ports(path), ["a", "b"])
            for source in ("[get_ports [compute_name]]", "[get_pins u/CLK]", "$unknown"):
                path.write_text("create_clock -period 5 " + source)
                with self.assertLogs("sipath", "WARNING") as log:
                    self.assertEqual(sdc.clock_ports(path), [])
                self.assertIn("clock_ports", str(log.output))
                self.assertIsNone(synth.clock_period_ps(path, "[compute_name"))

    def test_forms_variables_and_virtual_clocks(self):
        from sipath import sdc
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "c.sdc")
            with open(p, "w") as f:
                f.write("set clk_port_name PCLK\nset clk_port [get_ports $clk_port_name]\n"
                        "create_clock -name core -period 10 $clk_port\n"
                        "create_clock -name io -period 5\n"  # virtual: no port
                        "create_clock -name h -period 11 [get_ports {HCLK}]\n"
                        "# create_clock -name x -period 1 [get_ports nope]\n"
                        "create_clock -name g -period 20 [get_ports {gpio_in[0]}]\n")
            self.assertEqual(sdc.clock_ports(p), ["PCLK", "HCLK", "gpio_in[0]"])

    def test_design_files_take_the_sdc_ports_unless_given(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "t.sdc"), "w") as f:
                f.write("create_clock -name pclk -period 10 [get_ports PCLK]\n")
            base = {"name": "t", "top": "t", "mode": "macro", "netlist": "t.v", "sdc": "t.sdc", "pdk": "sky130A"}
            self.assertEqual(designfile.design_from_dict(base, td).clock_ports, ["PCLK"])
            self.assertEqual(designfile.design_from_dict({**base, "clock_ports": ["clk"]}, td).clock_ports, ["clk"])
            with open(os.path.join(td, "t.sdc"), "w") as f:
                f.write("create_clock -name v -period 10\n")  # nothing to take: the default stays
            self.assertEqual(designfile.design_from_dict(base, td).clock_ports, ["clk"])


class Heatmaps(unittest.TestCase):
    """Heatmaps (sipath.heatmap; collected after the checkpoint is saved, sipath.tools.openroad.heatmap)."""
    CSV = "x0,y0,x1,y1,value (%)\n" + "".join(
        f"{x},{y},{x + 10},{y + 10},{v}\n" for (x, y), v in {(0, 0): 20, (10, 0): 95, (20, 0): 92, (0, 10): 30,
                                                            (10, 10): 40, (20, 10): 99, (0, 20): 91, (10, 20): 10,
                                                            (20, 20): 15}.items())

    def write(self, td, text=None):
        path = os.path.join(td, "placement.csv")
        with open(path, "w") as f:
            f.write(self.CSV if text is None else text)
        return path

    def test_read_summary_regions_query_svg(self):
        from sipath import heatmap
        with tempfile.TemporaryDirectory() as td:
            unit, bins = heatmap.read(self.write(td))
        self.assertEqual((unit, len(bins)), ("%", 9))
        s = heatmap.summary("placement", unit, bins)
        self.assertEqual((s["peak"], s["hot_threshold"], s["hot_share"]), (99.0, 90.0, 4 / 9))
        # (10,0) (20,0) (20,10) touch: one region; (0,20) is apart
        self.assertEqual([(h["box"], h["peak"], h["bins"]) for h in s["hotspots"]],
                         [([10.0, 0.0, 30.0, 20.0], 99.0, 3), ([0.0, 20.0, 10.0, 30.0], 91.0, 1)])
        self.assertAlmostEqual(s["p95"], 97.4)
        self.assertEqual(len(heatmap.query(bins, [12, 12, 18, 18])), 1)  # one bin overlaps; touching ones do not
        self.assertEqual(len(heatmap.query(bins)), 9)
        self.assertEqual(heatmap.summary("power", "W", bins)["hot_threshold"], 0.8 * 99)  # relative elsewhere
        objs = {"big": (0, 0, 30, 30), "in": (11, 1, 12, 2), "out": (40, 40, 41, 41)}
        self.assertEqual(heatmap.inside([10, 0, 30, 20], objs), {"count": 2, "top": ["big", "in"]})
        self.assertIn("<svg", heatmap.svg("placement", unit, bins))
        self.assertEqual(heatmap.coarsen(bins, 3), bins)  # fits: unchanged
        coarse = heatmap.coarsen(bins, 2)  # 3 x 3 -> 2 x 2, each the largest it covers
        self.assertEqual(len(coarse), 4)
        self.assertEqual(max(b[4] for b in coarse), 99.0)
        self.assertEqual(coarse[0], (0.0, 0.0, 20.0, 20.0, 95.0))
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "c.csv")
            heatmap.write(out, unit, coarse)
            self.assertEqual(heatmap.read(out), (unit, coarse))
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                heatmap.read(self.write(td, "not,a,map\n"))

    def test_collected_after_the_checkpoint_never_failing_it(self):
        seen = []

        def step(ctx):
            ctx.metrics["wns"] = 1.0
            ctx.after_save.append(lambda c: seen.append(os.path.isfile(os.path.join(c.dir, "s.0.odb"))))
            ctx.after_save.append(lambda c: c.metrics.update({"heatmap_placement_peak": 7.0, "wns": -5.0}))
            ctx.after_save.append(lambda c: 1 / 0)
        with tempfile.TemporaryDirectory() as td:
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                     demo.fake_factory(), validate_inputs=False)
            a = f.step("s", step).selected
        self.assertEqual(seen, [True])  # the checkpoint existed before any observation ran
        self.assertEqual(a.status, "selected")
        self.assertEqual((a.metrics["heatmap_placement_peak"], a.metrics["wns"]), (7.0, 1.0))  # added, not changed
        self.assertIn("ZeroDivisionError", a.outputs["after_save_errors"][0])
        self.assertIn("after_save", a.timing["phases"])

    def test_steps_schedule_only_known_maps(self):
        from sipath import params
        from sipath.tools.openroad import heatmap as collector
        ctx = types.SimpleNamespace(after_save=[])
        collector.schedule(ctx, [])
        self.assertEqual(ctx.after_save, [])
        collector.schedule(ctx, ["placement", "irdrop"])
        self.assertEqual(len(ctx.after_save), 1)
        with self.assertRaisesRegex(ValueError, "unknown map"):
            collector.schedule(ctx, ["heat"])
        with self.assertRaisesRegex(ValueError, "not one of"):
            params.check("place", {"heatmaps": ["heat"]})
        self.assertEqual(params.DECLARED["extract"]["heatmaps"].default[-1], "irdrop")

    def test_query_heatmap_over_mcp(self):
        from sipath import mcp_server
        from sipath.mcp_server import ToolError
        with tempfile.TemporaryDirectory() as td:
            d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
            f = Flow(d, sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False)
            csv = self.write(td)
            a = Attempt("place.0", "place", 0, {}, None, td, status="selected")
            a.outputs = {"heatmaps": {"placement": {"csv": csv, "unit": "%", "peak": 99.0, "hotspots": []},
                                      "irdrop": {"unavailable": "GUI-0072"}}}
            f.attempts.append(a)
            s = mcp_server.Server(emit=lambda m: None)
            s.runs["r1"] = {"flow": f, "design": "fake", "job": None}
            out = s.query_heatmap("r1", "place.0", "placement", [12, 12, 18, 18])
            self.assertEqual((out["peak"], out["bins_in_box"], out["bin_values"][0]["value"]), (99.0, 1, 40.0))
            summary = s.query_heatmap("r1", "place.0", "placement")
            self.assertEqual((summary["bins_in_box"], summary["peak"]), (9, 99.0))
            self.assertNotIn("bin_values", summary)  # the summary alone unless the bins are asked for
            self.assertEqual(len(s.query_heatmap("r1", "place.0", "placement", bins=True)["bin_values"]), 9)
            for args, msg in (((["r1", "place.0", "rudy"]), "has no rudy"), ((["r1", "place.0", "irdrop"]), "GUI-0072"),
                              ((["r1", "place.0", "placement", [5, 5, 1, 1]]), "x0 < x1"),
                              ((["r1", "place.0", "nope"]), "unknown map")):
                with self.assertRaisesRegex(ToolError, msg):
                    s.query_heatmap(*args)


class Prerequisites(unittest.TestCase):
    """B1.2: steps declare what they need and give; a step whose parent chain lacks something is refused
    before any tool starts, naming what is missing and the step that gives it."""

    def flow(self, td, rtl=False):
        d = Design("fake", "fake", None if rtl else "x.v", "x.sdc", "macro", floorplan_def="x.def",
                   rtl=["x.v"] if rtl else [])
        return Flow(d, sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False)

    def parent(self, f, caps, step="physical"):
        from pathlib import Path
        from sipath.scheduler import artifact_digests
        path = Path(f.workdir, f"{step}.odb")
        path.write_bytes(b"test checkpoint")
        a = Attempt(f"{step}.0", step, 0, {}, None, f.workdir, status="selected", capabilities=sorted(caps),
                    input_digest=f.inputs["digest"], checkpoint=str(path))
        a.artifacts = artifact_digests(a)
        f.attempts.append(a)
        return a

    def test_refusals_name_what_is_missing(self):
        from sipath import steps
        from sipath.scheduler import MissingPrerequisite
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            fp = self.parent(f, {"netlist", "floorplan"}, "floorplan")
            with self.assertRaisesRegex(MissingPrerequisite, r"place needs power_grid .*given by physical"):
                f.step("place", steps.STEPS["place"], parent=fp)
            routed = self.parent(f, {"netlist", "floorplan", "power_grid", "placed", "routed"}, "route_repair")
            with self.assertRaisesRegex(MissingPrerequisite, r"precheck needs gds .*powered_netlist"):
                f.step("precheck", steps.STEPS["precheck"], parent=routed)
            with self.assertRaisesRegex(MissingPrerequisite, r"signoff needs parasitics"):  # timing reads SPEFs
                f.step("signoff", steps.STEPS["signoff"], parent=routed)
            f.check_prerequisites("signoff", steps.STEPS["signoff"], routed, [{"checks": ["drc", "lvs"]}])  # none
            with self.assertRaisesRegex(MissingPrerequisite, "timing needs parasitics"):
                f.check_prerequisites("timing", steps.STEPS["timing"], routed)
            self.assertEqual(f.attempts, [fp, routed])  # nothing started
            with self.assertRaisesRegex(MissingPrerequisite, "ECO e: needs a routed parent"):
                f.eco("e", fp, [{"op": "resize", "inst": "u", "master": "m"}])
        with tempfile.TemporaryDirectory() as td:  # an RTL design: the first step must make the netlist
            f = self.flow(td, rtl=True)
            with self.assertRaisesRegex(MissingPrerequisite, r"floorplan needs netlist .*given by synth"):
                f.step("floorplan", steps.STEPS["floorplan"])

    def test_capabilities_follow_the_chain_and_are_recorded(self):
        from sipath import registry
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)

            def mk(ctx):
                ctx.metrics["wns"] = 1.0
            mk.requires, mk.provides = frozenset({"netlist"}), frozenset({"floorplan"})
            a = f.step("fp", mk, score="setup_wns").selected
            self.assertEqual(a.capabilities, ["floorplan", "netlist"])
            g = _read_json(os.path.join(td, "graph.json"))
            self.assertEqual(g["attempts"][0]["capabilities"], ["floorplan", "netlist"])
            with self.assertLogs("sipath", "WARNING") as logs:  # undeclared: runs, unchecked, warned once
                b = f.step("custom", demo.fake_step(), parent=a, score="setup_wns").selected
            self.assertIn("declares no prerequisites", " ".join(logs.output))
            self.assertIsNone(b.capabilities)  # unknown after it: later steps are not checked
            f.check_prerequisites("place", registry.builtin_steps()["place"], b)

    def test_only_current_extraction_satisfies_timing(self):
        from sipath import steps
        from sipath.scheduler import chain_problems
        root = {"parasitics", "routed"}
        sta = ("sta", steps.signoff, [{"checks": ["setup"]}])
        edit = ("looks_read_only", steps.fill, [{}])
        read = ("observe", steps.signoff, [{"checks": ["drc"]}])
        self.assertEqual(chain_problems(root, [read, sta]), [])
        self.assertIn("parasitics", chain_problems(root, [edit, sta])[0])
        self.assertEqual(chain_problems(root, [edit, ("again", steps.extract, [{}]), sta]), [])

    def test_netlist_tool_invalidates_routing_but_observer_preserves_it(self):
        from pathlib import Path
        from sipath import steps
        from sipath.scheduler import chain_problems
        from sipath.signoff import _current_extraction
        caps = {"netlist", "routed", "parasitics", "gds"}
        problems = chain_problems(caps, [("again", steps.synth, [{}]), ("rc", steps.extract, [{}])])
        self.assertIn("routed", problems[0])

        def tool(ctx):
            checkpoint = ctx.path("result")
            Path(checkpoint).write_text("result")
            ctx.outputs["checkpoint"] = checkpoint
            ctx.metrics["wns"] = 1

        tool.tool, tool.requires = True, ()
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            self.addCleanup(f.close)
            parent = self.parent(f, caps, "extract")
            parent.outputs["spef_corners"] = {"ss": "ss.spef"}
            tool.provides = ()
            read = f.step("observe", tool, parent=parent, score="setup_wns").selected
            self.assertIs(_current_extraction(read), parent)
            self.assertIn("parasitics", read.capabilities)
            tool.provides = ("netlist",)
            edit = f.step("replace", tool, parent=read, score="setup_wns").selected
            self.assertTrue(edit.modifies_layout)
            self.assertIsNone(_current_extraction(edit))
            self.assertEqual(edit.capabilities, ["netlist"])

    def test_whole_flows_are_checked_before_they_run(self):
        import glob
        from sipath import designfile
        for path in sorted(glob.glob(os.path.join(os.path.dirname(__file__), "..", "examples", "*.yaml"))):
            try:
                d, spec = designfile.load(path)
            except FileNotFoundError:  # a parent of a macro not hardened here
                continue
            self.assertEqual(designfile.flow_problems(d, spec), [], os.path.basename(path))
            self.assertEqual(designfile.flow_problems(d, designfile.default_flow(d)), [], os.path.basename(path))
        d, _ = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        problems = designfile.flow_problems(d, [{"step": "synth"}, {"step": "place"}])  # the old broken doc example
        self.assertEqual(len(problems), 1)
        self.assertIn("place needs floorplan", problems[0])
        self.assertIn("power_grid", problems[0])

    def test_mcp_first_step_uses_design_capabilities(self):
        from sipath import mcp_server
        for mode, step in (("layout", "extract"), ("netlist", "floorplan"), ("rtl", "synth")):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as td:
                d = Design("fake", "fake", None if mode == "rtl" else "x.v", "x.sdc", "macro",
                           rtl=["x.v"] if mode == "rtl" else [], layout="x.odb" if mode == "layout" else None)
                f = Flow(d, sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False)
                s = mcp_server.Server()
                s.runs["r1"] = {"flow": f, "job": None}
                with unittest.mock.patch.object(s, "_job") as job:
                    if mode != "layout":
                        with self.assertRaisesRegex(mcp_server.ToolError, "extract needs"):
                            s.run_step("r1", "extract")
                        job.assert_not_called()
                    s.run_step("r1", step)
                    job.assert_called_once()
                f.close()

    def test_mcp_refuses_before_the_job_starts(self):
        from sipath import mcp_server
        from sipath.mcp_server import ToolError
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            self.parent(f, {"netlist", "floorplan"}, "floorplan")
            s = mcp_server.Server(emit=lambda m: None)
            s.runs["r1"] = {"flow": f, "design": "fake", "job": None}
            with self.assertRaisesRegex(ToolError, "place needs power_grid"):
                s.run_step("r1", "place", parent="floorplan.0")
            self.assertEqual(len(f.attempts), 1)


class Verdict(unittest.TestCase):
    """B1.3: what a run established, apart from whether it finished."""

    def graph(self, td, attempts, steps):
        return {"design": "d", "attempts": attempts, "steps": steps}

    def signoff(self, td, name, failures=(), checks=None, required=None, **extra):
        checks = list(checks or ["drc", "density", "lvs", "antenna", "setup", "hold", "drv", "annotation",
                                 "unconstrained", "harness"])
        s = {"checks": checks, "required": list(required or [c for c in checks if c != "unconstrained"]),
             "failures": list(failures), "pass": not failures, "timing": {"unconstrained": []}, **extra}
        p = os.path.join(td, f"{name}.json")
        _write_json(p, s)
        return p

    def chain(self, td, synth_eq=None, so=None, so_params=None, last_selected=True):
        a = [{"id": "synth.0", "step": "synth", "kind": "tool", "parent": None, "params": {},
              "outputs": {"equiv": synth_eq} if synth_eq else {}},
             {"id": "floorplan.0", "step": "floorplan", "kind": "step", "parent": "synth.0", "params": {}, "outputs": {}},
             {"id": "signoff.0", "step": "signoff", "kind": "step", "parent": "floorplan.0",
              "params": so_params or {}, "outputs": {"signoff": so} if so else {}}]
        steps = {"synth": {"selected": "synth.0"}, "floorplan": {"selected": "floorplan.0", "parent": "synth.0"},
                 "signoff": {"selected": "signoff.0" if last_selected else None, "parent": "floorplan.0"}}
        return self.graph(td, a, steps)

    def test_chip_drc_uses_the_final_stream_and_all_reports(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from sipath import verdict
        from sipath.steps.finish import _chip_drc
        with tempfile.TemporaryDirectory() as td:
            chip, deck, a, b = [os.path.join(td, n) for n in ("chip.gds", "deck", "a", "b")]
            for path in (chip, deck, a, b):
                _write_json(path, {})
            for count, mode, status, code in [
                (0, {}, "passed", 0), (1, {}, "failed", 1), (25, {}, "failed", 1),
                (1, {"drc_required": False}, "failed", 0), (0, {"drc": False}, "skipped", 0),
                (None, {}, "inconclusive", 3), (False, {}, "inconclusive", 3), (-1, {}, "inconclusive", 3),
            ]:
                ctx = SimpleNamespace(outputs={}, params={"drc": True, **mode}, metrics={"chip_check_pass": True},
                                      pdk=SimpleNamespace(signoff={"drc_deck": deck}))
                with patch("sipath.signoff.drc", return_value=dict(count=count, reports=[a, b])) as run:
                    _chip_drc(ctx, chip, "assembled")
                    if ctx.params["drc"]:
                        run.assert_called_once_with(ctx, chip, top="assembled")
                    else:
                        run.assert_not_called()
                g = self.chain(td, {"result": "equivalent for 10 cycles from reset"}, self.signoff(td, "ok"))
                for step, parent, outputs in [("integrate", "signoff.0", ctx.outputs), ("views", "integrate.0", {})]:
                    g["attempts"].append(dict(id=step+".0", step=step, parent=parent, kind="tool", outputs=outputs))
                    g["steps"][step] = dict(selected=step+".0", parent=parent)
                v = verdict.verify(g)
                self.assertEqual(v["checks"]["chip_drc"]["status"], status)
                self.assertEqual(verdict.exit_code(v), code, v)
                if status == "passed":
                    os.unlink(b)
                    self.assertEqual(verdict.exit_code(verdict.verify(g)), 3)
                    _write_json(b, {})

    def test_synthesis_alias_cannot_hide_equivalence(self):
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            g = self.chain(td, so=self.signoff(td, "full"))
            a = g["attempts"][0]
            g["head"] = "signoff.0"
            a.update(step="map_gates", operation="synth", id="map_gates.0")
            g["steps"]["map_gates"] = g["steps"].pop("synth")
            g["steps"]["map_gates"]["selected"] = a["id"]
            g["steps"]["floorplan"]["parent"] = g["attempts"][1]["parent"] = a["id"]
            for result, expected in (("equivalent for 10 cycles from reset", "passed"), ("mismatch", "failed"),
                                     ("inconclusive", "inconclusive")):
                a["outputs"] = {"equiv": {"result": result}}
                self.assertEqual(verdict.verify(g)["verification"], expected)
            for params, outputs in (({"equiv": "off"}, {}), ({}, {"equiv_disabled": True})):
                a.update(params=params, outputs=outputs)
                v = verdict.verify(g)
                self.assertEqual((v["verification"], v["omitted"]), ("omitted", ["equivalence (equiv: off)"]))
            a.pop("operation")
            a.update(params={"equiv": "off"}, outputs={"synth_script": "map.ys", "synth_log": "map.log"})
            self.assertEqual(verdict.verify(g)["verification"], "omitted")

    def test_openframe_precheck_distinguishes_optional_and_missing_checks(self):
        from sipath import precheck, verdict
        # OpenFrame cf-precheck 1.3.7 project.json, reduced to the check names, statuses and skip reason.
        passed = ("topcell_check", "xor", "klayout_feol", "klayout_beol", "klayout_offgrid",
                  "klayout_met_min_ca_density", "klayout_pin_label_purposes_overlapping_drawing",
                  "klayout_zeroarea", "spike_check", "illegal_cellname_check", "lvs", "oeb")
        checks = {name: {"status": "pass"} for name in passed}
        checks["magic_drc"] = {"status": "skip", "reason": "optional (use --magic-drc to include)"}
        with tempfile.TemporaryDirectory() as td:
            os.mkdir(os.path.join(td, ".cf"))
            _write_json(os.path.join(td, ".cf", "project.json"),
                        {"precheck": {"version": "1.3.7", "passed": True, "checks": checks}})
            report = precheck.results(td)
            g = self.chain(td, {"result": "equivalent for 10 cycles from reset", "depth": 10},
                           self.signoff(td, "full"))
            a = dict(id="tapeout.0", step="tapeout", kind="tool", parent="signoff.0", params={},
                     outputs={"precheck": report})
            g["attempts"].append(a)
            g["steps"]["tapeout"] = {"selected": a["id"], "parent": a["parent"]}
            g["head"] = a["id"]
            v = verdict.verify(g)
            self.assertEqual((v["verification"], v["omitted"]), ("passed", []))
            magic = v["checks"]["precheck:magic_drc"]
            self.assertEqual((magic["status"], magic["required"]), ("skipped", False))
            self.assertTrue(v["checks"]["precheck:lvs"]["required"])

            lvs = report["checks"].pop("lvs")
            self.assertEqual(verdict.verify(g)["verification"], "failed")
            report["checks"]["lvs"] = lvs

            # The reason string is identical even when the run explicitly requested Magic DRC.
            a["params"] = {"magic_drc": True}
            v = verdict.verify(g)
            self.assertEqual(v["verification"], "omitted")
            self.assertIn("precheck:magic_drc", v["omitted"][0])

            # A design or PDK step default can enable Magic DRC without a variant parameter.
            a["params"] = {}
            report["options"] = {"magic_drc": True, "skip": []}
            self.assertEqual(verdict.verify(g)["verification"], "omitted")

    def test_skipped_precheck_keeps_last_substantive_result(self):
        from sipath import verdict
        # Only the last attempt asks for the listed skips.
        cases = [(("fail", "skip"), [], "failed", 0, True),
                 (("fail", "skip"), ["lvs"], "failed", 0, True),
                 (("skip",), [], "omitted", 0, True),
                 (("skip",), ["lvs"], "passed", 0, False),
                 (("skip", "skip"), ["lvs"], "omitted", 0, True),
                 (("pass", "skip"), ["lvs"], "passed", 0, True),
                 (("fail", "pass"), [], "passed", 1, True)]
        for seq, skip, expected, producer, required in cases:
            with self.subTest(seq=seq, skip=skip), tempfile.TemporaryDirectory() as td:
                g = self.chain(td, {"result": "equivalent for 10 cycles from reset", "depth": 10},
                               self.signoff(td, "full"))
                parent = "signoff.0"
                for i, status in enumerate(seq):
                    name = f"tapeout{i}"
                    output = {"precheck": {"checks": {"lvs": {"status": status}}}}
                    params = {"skip": skip} if i == len(seq) - 1 else {}
                    g["attempts"].append(dict(id=name + ".0", step=name, kind="tool", parent=parent,
                                              params=params, outputs=output))
                    g["steps"][name] = {"selected": name + ".0", "parent": parent}
                    parent = name + ".0"
                g["head"] = parent
                v = verdict.verify(g)
                self.assertEqual(v["verification"], expected)
                self.assertEqual(v["checks"]["precheck:lvs"]["attempt"], f"tapeout{producer}.0")
                self.assertEqual(v["checks"]["precheck:lvs"]["required"], required)
                if seq[-1] == "skip" and len(seq) > 1:
                    self.assertIn("tapeout1.0", " ".join(v["notes"]))
                if expected == "omitted":
                    self.assertIn("precheck:lvs", " ".join(v["omitted"]))

    def test_an_informational_rerun_does_not_hide_a_required_failure(self):
        """#104: full signoff fails setup (required); a later timing check on the same layout runs setup as
        informational. The required failure stands (it became advisory, and harden published); after a step that
        changed the layout it is stale, and the informational result is listed beside it (#310). A named check step
        (fn: timing) records check_only and is no layout change."""
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            g = self.chain(td, {"result": "equivalent for 10 cycles from reset", "depth": 10},
                           self.signoff(td, "full", failures=["setup: -5.883 ns"]))
            info = os.path.join(td, "info.json")
            _write_json(info, {"checks": ["setup", "hold"], "required": ["hold"], "failures": ["setup: -5.883 ns"],
                               "pass": True, "timing": {"unconstrained": []}})
            g["attempts"].append({"id": "timing_audit.0", "step": "timing_audit", "kind": "step",
                                  "parent": "signoff.0", "params": {},
                                  "outputs": {"signoff": info, "check_only": "timing"}})
            g["steps"]["timing_audit"] = {"selected": "timing_audit.0", "parent": "signoff.0"}
            v = verdict.verify(g)
            self.assertEqual(v["verification"], "failed")
            self.assertEqual((v["checks"]["setup"]["status"], v["checks"]["setup"]["attempt"]), ("failed", "signoff.0"))
            self.assertEqual(v["checks"]["hold"]["attempt"], "timing_audit.0")
            self.assertIn("setup: timing_audit.0 ran it as informational (failed); signoff.0's required result on "
                          "the same layout stands", v["notes"])
            self.assertFalse(any(c["status"] == "stale" for c in v["checks"].values()))  # check_only: no change
            g["attempts"][-1]["outputs"].pop("check_only")
            g["attempts"].insert(3, {"id": "eco.0", "step": "eco", "kind": "eco", "parent": "signoff.0",
                                     "params": {}, "outputs": {}})
            g["attempts"][-1]["parent"] = "eco.0"
            v = verdict.verify(g)  # the layout changed: setup must run again as required
            self.assertEqual((v["checks"]["setup"]["status"], v["checks"]["setup"]["attempt"]), ("stale", "signoff.0"))
            self.assertEqual(v["checks"]["timing_audit:setup"]["attempt"], "timing_audit.0")

    def test_required_plugin_skip_is_invalid_live_and_on_replay(self):
        from sipath import verdict
        skipped = {"pass": True, "skipped": "no measurement"}
        with self.assertRaisesRegex(ValueError, "required signoff check probe"):
            verdict.validate_check_result("probe", skipped, required=True)
        verdict.validate_check_result("probe", skipped)
        with tempfile.TemporaryDirectory() as td:
            checks = [*verdict.SIGNOFF_REQUIRED, "probe"]
            path = self.signoff(td, "audit", checks=checks, required=checks, probe=skipped)
            graph = self.chain(td, {"result": "equivalent for 10 cycles from reset", "depth": 10}, path)
            self.assertEqual(verdict.verify(graph)["verification"], "inconclusive")
            with self.assertRaisesRegex(ValueError, "cannot pass when skipped"):
                verdict.signoff_evidence({"signoff": path}, {"signoff_pass": True})
            # Optional plugins and the built-in harness applicability rule are distinct.
            self.signoff(td, "audit", checks=checks, required=verdict.SIGNOFF_REQUIRED,
                         probe=skipped, harness={"pass": True, "skipped": "no harness"})
            result = verdict.verify(graph)
            self.assertEqual(result["verification"], "passed")
            self.assertEqual(result["checks"]["probe"]["status"], "skipped")

    def test_non_applicable_plugin_is_skipped_and_cannot_clear_required_evidence(self):
        from sipath import verdict
        names = [*verdict.SIGNOFF_REQUIRED, "grid"]
        absent = {"pass": True, "applicable": False, "skipped": "standalone design"}
        with tempfile.TemporaryDirectory() as td:
            path = self.signoff(td, "absent", checks=names, required=names, grid=absent)
            g = self.chain(td, {"result": "equivalent for 10 cycles from reset"}, path)
            result = verdict.verify(g)
            self.assertEqual(result["verification"], "passed")
            self.assertEqual(result["checks"]["grid"], dict(status="skipped", required=False,
                                                            attempt="signoff.0", detail="standalone design"))
            # A later non-applicable callback is not a measured rerun.
            bad = self.signoff(td, "bad", checks=names, required=names, grid={"pass": False},
                               failures=["grid: wrong origin"])
            g["attempts"][-1]["outputs"]["signoff"] = bad
            g["attempts"].append(dict(id="again.0", step="again", parent="signoff.0", kind="step",
                                      outputs={"check_only": "signoff", "signoff": path}))
            g["steps"]["again"] = {"selected": "again.0", "parent": "signoff.0"}
            self.assertEqual(verdict.verify(g)["verification"], "failed")
            first = types.SimpleNamespace(id="signoff.0", outputs={"signoff": bad}, parent=None, metrics={})
            last = types.SimpleNamespace(id="again.0", outputs={"signoff": path}, parent=first, metrics={})
            layout = verdict.layout_verdict(last)
            self.assertFalse(layout["pass"])
            self.assertEqual(layout["by_check"]["grid"], "signoff.0")
            g["attempts"].insert(-1, dict(id="eco.0", step="eco", parent="signoff.0", kind="eco", outputs={}))
            g["steps"]["eco"] = {"selected": "eco.0", "parent": "signoff.0"}
            g["steps"]["again"]["parent"] = g["attempts"][-1]["parent"] = "eco.0"
            g["head"] = "again.0"
            after = verdict.verify(g)["checks"]
            self.assertEqual(after["grid"]["status"], "stale")
            self.assertEqual(after["again:grid"]["status"], "skipped")

    def test_plugin_results_survive_shared_buffers_and_later_mutation(self):
        from sipath.signoff import _plugin_result
        for first in (True, False):
            summary = {}
            buffer = {"data": {}}

            def check(passed):
                def callback(ctx, prior):
                    if "first" in prior:
                        prior["first"]["data"].clear()
                    buffer.update({"pass": passed})
                    buffer["data"]["limit"] = 10 if passed else 15
                    return buffer
                return callback

            summary["first"] = _plugin_result(check(first), None, summary, "first", True)
            summary["second"] = _plugin_result(check(not first), None, summary, "second", False)
            self.assertIs(summary["first"]["pass"], first)
            self.assertIs(summary["second"]["pass"], not first)
            self.assertEqual(summary["first"]["data"]["limit"], 10 if first else 15)

    def test_plugin_pass_must_agree_with_failure_ids_on_replay(self):
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            for payload_pass in (False, True):
                failures = ["grid: limit"] if payload_pass else []
                path = self.signoff(td, "bad", checks=["grid"], required=["grid"], failures=failures,
                                    failure_ids=["grid"] if failures else [], grid={"pass": payload_pass})
                with self.assertRaisesRegex(ValueError, "contradicts its failure record"):
                    verdict.signoff_evidence({"signoff": path}, {})
            legacy = self.signoff(td, "old", checks=["grid"], required=["grid"])
            self.assertTrue(verdict.signoff_evidence({"signoff": legacy}, {})["pass"])

    def test_plugin_applicability_is_strict_live_and_on_replay(self):
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            for change in ({"applicable": "false"}, {"applicable": 0}, {"applicable": None},
                           {"applicable": True}, {"skipped": ""}, {"skipped": "   "}, {"skipped": True},
                           {"pass": False}):
                result = {"pass": True, "skipped": "standalone design", "applicable": False, **change}
                with self.subTest(change=change):
                    with self.assertRaises(ValueError):
                        verdict.validate_check_result("grid", result, required=True)
                    path = self.signoff(td, "bad", checks=["grid"], required=["grid"], grid=result)
                    with self.assertRaises(ValueError):
                        verdict.signoff_evidence({"signoff": path}, {})
            path = self.signoff(td, "conflict", checks=["grid"], required=["grid"], failures=["grid: bad"],
                                grid={"pass": True, "skipped": "standalone design", "applicable": False})
            with self.assertRaisesRegex(ValueError, "listed as failed"):
                verdict.signoff_evidence({"signoff": path}, {})

    def test_informational_signoff_after_eco_cannot_replace_a_required_result(self):
        """#310: the required result stays stale until the check runs again as required, for sipath's signoff checks
        and a plugin's; informational results beside it never outlive a newer result."""
        from sipath import verdict
        std = list(verdict.SIGNOFF_REQUIRED)
        with tempfile.TemporaryDirectory() as td:
            def case(check, before, *later):
                """Signoff requiring ``check``, then each of ``later``: "eco" or (required, passes)."""
                names = std + [c for c in [check] if c not in std]

                def report(n, required, ok):
                    return self.signoff(td, f"r{n}", checks=names, failures=[] if ok else [f"{check}: bad"],
                                        required=[c for c in names if required or c != check],
                                        **{"pass": ok or not required, **({} if check in std else
                                                                          {check: {"pass": ok}})})
                g = self.chain(td, {"result": "equivalent for 10 cycles from reset"}, report(0, True, before))
                for n, x in enumerate(later, 1):
                    step, prev = f"s{n}", g["attempts"][-1]["id"]
                    g["attempts"].append({"id": f"{step}.0", "step": step, "kind": "eco" if x == "eco" else "step",
                                          "parent": prev, "params": {}, "outputs": {} if x == "eco" else
                                          {"signoff": report(n, *x), "check_only": "signoff"}})
                    g["steps"][step] = {"selected": f"{step}.0", "parent": prev}
                return verdict.verify(g)

            for check in ("setup", "grid"):
                for before in (True, False):
                    for ok in (True, False):
                        with self.subTest(check=check, before=before, ok=ok):
                            v = case(check, before, "eco", (False, ok))
                            self.assertEqual(v["verification"], "omitted")
                            self.assertEqual((v["checks"][check]["status"], v["checks"][check]["required"]),
                                             ("stale", True))
                            beside = v["checks"][f"s2:{check}"]
                            self.assertEqual((beside["status"], beside["required"]),
                                             ("passed" if ok else "failed", False))
                            self.assertEqual(f"{check}: failed but not required" in v["notes"], not ok)
                for later, want, attempt in (
                        (["eco", (False, False), (True, True)], "passed", "s3.0"),
                        (["eco", (False, True), (True, False)], "failed", "s3.0"),
                        (["eco", (True, False), (False, True)], "failed", "s2.0"),
                        (["eco", (False, True), "eco", (True, True)], "passed", "s4.0")):
                    with self.subTest(check=check, later=later):
                        v = case(check, True, *later)
                        self.assertEqual((v["verification"], v["checks"][check]["attempt"]), (want, attempt))
                        self.assertFalse([c for c in v["checks"] if c.endswith(f":{check}")])
                        self.assertEqual(v["omitted"], [])
                v = case(check, True, "eco", (False, True), "eco", (False, False))
                self.assertEqual([c for c in v["checks"] if c.endswith(f":{check}")], [f"s4:{check}"])

    def test_signoff_cannot_replace_core_verdict_or_metadata(self):
        from sipath import registry, verdict
        for name in ("equivalence", "precheck", "precheck:area", "signoff evidence (audit.0)",
                     "timing", "checks", "required", "gds", "seconds", "pass", "failures", ""):
            with self.subTest(name=name), self.assertRaisesRegex(registry.RegistryError, "reserved"):
                registry.register_check(name, lambda ctx, summary: {"pass": True}, replace=True)
        with tempfile.TemporaryDirectory() as td:
            for order in (["equivalence", "drc"], ["drc", "equivalence"]):
                path = self.signoff(td, "collision", checks=order, equivalence={"pass": True})
                graph = self.chain(td, {"result": "inconclusive (3 of 27 signal pairs unproven)"}, path)
                result = verdict.verify(graph)
                self.assertEqual(verdict.exit_code(result), 3)
                self.assertEqual(result["checks"]["equivalence"]["attempt"], "synth.0")
                self.assertIn("reserved", result["checks"]["signoff evidence (signoff.0)"]["detail"])
                with self.assertRaisesRegex(ValueError, "reserved"):
                    verdict.signoff_evidence({"signoff": path}, {})

    def test_driver_repair_stop_is_a_note(self):
        """#134: the reason driver-repair passes stopped short of the core is in the verdict's notes."""
        from sipath import verdict
        why = "437 slew violations left; ... the limit is not met by sizing in this core"
        with tempfile.TemporaryDirectory() as td:
            g = self.chain(td, {"result": "equivalent for 10 cycles from reset", "depth": 10},
                           self.signoff(td, "bad", failures=["drv: slew 437"]), {"fail_on_violation": False})
            g["attempts"][1]["outputs"]["drv_passes_stopped"] = why
            v = verdict.verify(g)
            self.assertIn(f"floorplan: no further driver-repair pass: {why}", v["notes"])
            self.assertEqual(v["verification"], "failed")  # the violations still fail signoff

    def step_check(self, g, checks, step="dft_replay"):
        """A tool step after signoff that records its own checks (outputs["checks"], #219)."""
        g["attempts"].append({"id": f"{step}.0", "step": step, "kind": "tool", "parent": "signoff.0", "params": {},
                              "outputs": {"checks": checks}})
        g["steps"][step] = {"selected": f"{step}.0", "parent": "signoff.0"}
        return g

    def test_plugin_pass_flag_must_be_boolean(self):
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            for result in (None, {}, {"pass": "false"}, {"pass": "true"}, {"pass": 0},
                           {"pass": 1}, {"pass": None}, {"pass": []}):
                with self.subTest(result=result), self.assertRaisesRegex(ValueError, "Boolean"):
                    verdict.validate_check_result("custom", result)
                path = self.signoff(td, "report", checks=["custom"], custom=result)
                with self.assertRaisesRegex(ValueError, "Boolean"):
                    verdict.signoff_evidence({"signoff": path}, {})
                self.assertEqual(verdict.exit_code(verdict.verify(self.chain(td, None, path))), 3)
            for flag in (True, False):
                verdict.validate_check_result("custom", {"pass": flag})
                path = self.signoff(td, "report", checks=["custom"], custom={"pass": flag},
                                    failures=[] if flag else ["custom: failed"])
                self.assertIs(verdict.signoff_evidence({"signoff": path}, {})["pass"], flag)

    def test_duplicate_step_checks_preserve_each_producer(self):
        from sipath import verdict
        failure = {"status": "failed", "required": True}
        advisory = {"status": "passed", "required": False}
        with tempfile.TemporaryDirectory() as td:
            for first, last in ((failure, advisory), (advisory, failure), (failure, {"status": "passed"})):
                g = self.chain(td, {"result": "equivalent for 10 cycles from reset"}, self.signoff(td, "ok"))
                g["attempts"][-1]["outputs"]["checks"] = {"scan": first}
                v = verdict.verify(self.step_check(g, {"scan": last}))
                self.assertEqual(verdict.exit_code(v), 1)
                self.assertEqual(v["checks"]["scan"]["attempt"], "signoff.0")
                self.assertEqual(v["checks"]["dft_replay:scan"]["attempt"], "dft_replay.0")
            # A signoff extension need not be registered in the reporting process.
            report = self.signoff(td, "bad", ["scan: failed"], checks=["scan"])
            g = self.chain(td, None, report)
            v = verdict.verify(self.step_check(g, {"scan": advisory, "dft_replay:scan": advisory}))
            self.assertEqual(verdict.exit_code(v), 1)
            self.assertEqual(v["checks"]["scan"]["status"], "failed")
            self.assertEqual(len(v["checks"]), 3)

    def test_step_checks_can_be_repeated_after_an_eco(self):
        """#272: recheck only the named results on the new layout, keeping same-layout producers apart."""
        from sipath import verdict
        passed = {"status": "passed"}
        with tempfile.TemporaryDirectory() as td:
            g = self.chain(td, {"result": "equivalent for 10 cycles from reset"}, self.signoff(td, "ok"))

            def append(step, kind="step", **outputs):
                parent = g["attempts"][-1]["id"]
                g["attempts"].append({"id": step + ".0", "step": step, "kind": kind, "parent": parent,
                                      "params": {}, "outputs": outputs})
                g["steps"][step] = {"selected": step + ".0", "parent": parent}

            append("scan_check", check_only="scan", checks={"scan": passed})
            self.assertEqual(verdict.verify(g)["verification"], "passed")
            append("repair", kind="eco")
            append("signoff_eco", check_only="signoff", signoff=self.signoff(td, "updated"))
            self.assertEqual(verdict.verify(g)["checks"]["scan"]["status"], "stale")
            append("scan_eco", check_only="scan", checks={"scan": passed})
            v = verdict.verify(g)
            self.assertEqual((v["verification"], v["omitted"]), ("passed", []))
            self.assertEqual(v["checks"]["scan"]["attempt"], "scan_eco.0")
            # A second producer on this layout must still count. A later layout refreshes
            # both old scan results, but leaves an unrelated check stale until it too reruns.
            append("audit", check_only="scan", checks={"scan": {"status": "failed"}, "other": passed})
            self.assertEqual(verdict.verify(g)["verification"], "failed")
            append("repair_again", kind="eco", checks={"scan": passed})
            append("final_signoff", check_only="signoff", signoff=self.signoff(td, "final"))
            v = verdict.verify(g)
            self.assertEqual(v["checks"]["scan"]["attempt"], "repair_again.0")
            self.assertEqual([n for n, c in v["checks"].items() if c["status"] == "stale"], ["other"])
            self.assertEqual(v["verification"], "omitted")

    def test_advisory_after_eco_cannot_refresh_a_required_check(self):
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            for old, new in (("passed", "passed"), ("failed", "passed"), ("passed", "failed")):
                g = self.chain(td, {"result": "equivalent for 10 cycles from reset"}, self.signoff(td, "full"))
                def add(step, kind="step", **out):
                    prev = g["attempts"][-1]["id"]
                    g["attempts"].append(dict(id=step+".0", step=step, kind=kind, parent=prev, outputs=out, params={}))
                    g["steps"][step] = dict(selected=step+".0", parent=prev)
                add("before", check_only="scan", checks={"scan": {"status": old}})
                add("edit", "eco")
                add("again", check_only="signoff", signoff=self.signoff(td, "updated"))
                add("audit", check_only="scan", checks={"scan": {"status": new, "required": False}})
                result = verdict.verify(g)
                self.assertEqual(result["verification"], "omitted")
                self.assertEqual(result["checks"]["scan"]["status"], "stale")
                self.assertTrue(result["checks"]["scan"]["required"])
                self.assertEqual(result["checks"]["audit:scan"]["status"], new)
                add("rerun", check_only="scan", checks={"scan": {"status": "passed"}})
                result = verdict.verify(g)
                self.assertEqual((result["verification"], result["omitted"]), ("passed", []))
                self.assertEqual(result["checks"]["rerun:scan"]["attempt"], "rerun.0")

    def test_a_step_records_its_own_checks(self):
        """#219: a step's outputs["checks"] join the verdict: a required failure fails it (and the exit status),
        a passed result without its evidence file is inconclusive, a skipped required one is omitted, an optional
        failure does not fail it, a malformed one is inconclusive, sipath's own names are kept apart, and a check
        followed by a change to the design is stale."""
        from sipath import verdict
        eq_ok = {"result": "equivalent for 10 cycles from reset", "depth": 10}
        with tempfile.TemporaryDirectory() as td:
            ev = os.path.join(td, "dft_report.md")
            with open(ev, "w") as fh:
                fh.write("ok")

            def run(checks):
                return verdict.verify(self.step_check(self.chain(td, eq_ok, self.signoff(td, "ok")), checks))
            v = run({"dft": {"status": "passed", "detail": "coverage 99 %", "evidence": [ev]}})
            self.assertEqual(v["verification"], "passed")
            self.assertEqual(v["checks"]["dft"], {"status": "passed", "required": True, "attempt": "dft_replay.0",
                                                  "detail": "coverage 99 %"})
            v = run({"dft": {"status": "failed", "detail": "3 of 8 patterns failed"}})
            self.assertEqual((v["verification"], verdict.exit_code(v)), ("failed", 1))
            self.assertIn("failed: dft", verdict.line(v))
            v = run({"dft": {"status": "failed", "required": False}})
            self.assertEqual(v["verification"], "passed")
            v = run({"dft": {"status": "passed", "evidence": os.path.join(td, "gone.md")}})
            self.assertEqual((v["verification"], v["checks"]["dft"]["status"]), ("inconclusive", "inconclusive"))
            self.assertIn("evidence missing", v["checks"]["dft"]["detail"])
            v = run({"dft": {"status": "skipped", "detail": "no patterns"}})
            self.assertEqual((v["verification"], v["omitted"]), ("omitted", ["dft (skipped: no patterns)"]))
            for bad in ({"status": "ok"}, {"status": "passed", "required": "yes"}, "passed"):
                v = run({"dft": bad})
                self.assertEqual((v["verification"], v["checks"]["dft"]["status"]), ("inconclusive", "inconclusive"))
            v = run(["dft"])
            self.assertEqual(v["checks"]["checks (dft_replay.0)"]["status"], "inconclusive")
            v = run({"drc": {"status": "failed", "detail": "the plugin's own rule deck"}})
            self.assertEqual((v["checks"]["drc"]["status"], v["checks"]["dft_replay:drc"]["status"]),
                             ("passed", "failed"))
            self.assertEqual(v["verification"], "failed")
            g = self.chain(td, eq_ok, self.signoff(td, "ok"))
            g["attempts"][0]["outputs"]["checks"] = {"netlist_rules": {"status": "passed"}}  # floorplan follows
            v = verdict.verify(g)
            self.assertEqual(v["checks"]["netlist_rules"]["status"], "stale")

    def test_a_flow_step_check_reaches_graph_and_verdict(self):
        """#219 on a real Flow: a step's outputs["checks"] are kept in graph.json and its saved verdict; the run's
        verification fails on a required failure."""
        from sipath import demo, verdict
        from sipath.scheduler import Flow
        inner = demo.fake_step()

        def checking(ctx):
            inner(ctx)
            ev = ctx.path("rules.txt")
            with open(ev, "w") as fh:
                fh.write("2 violations")
            ctx.outputs["checks"] = {"house_rules": {"status": "failed", "detail": "2 violations",
                                                     "evidence": [ev]}}
        with tempfile.TemporaryDirectory() as td:
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                     demo.fake_factory(), validate_inputs=False)
            f.step("a", checking, score="setup_wns")
            g = _read_json(os.path.join(td, "graph.json"))
            c = g["verification"]["checks"]["house_rules"]
            self.assertEqual((c["status"], c["attempt"], g["verification"]["verification"]), ("failed", "a.0", "failed"))
            self.assertEqual(verdict.exit_code(f.verification()), 1)

    def test_a_plugin_report_section_and_check_reach_the_report(self):
        """#219: `sipath report` loads the run's plugins again: the example plugin's "Cell census" section follows
        the Steps table, and a step's check is in the verification table; a section that raises shows its error and
        the report is still written."""
        import subprocess
        from pathlib import Path
        from sipath import registry, report
        eq_ok = {"result": "equivalent for 10 cycles from reset", "depth": 10}
        with tempfile.TemporaryDirectory() as td:
            g = self.step_check(self.chain(td, eq_ok, self.signoff(td, "ok")),
                                {"cell_limit": {"status": "failed", "detail": "1203 cells, limit 1000"}})
            g["attempts"].insert(2, {"id": "cell_census.0", "step": "cell_census", "kind": "step",
                                     "parent": "floorplan.0", "params": {"prefix": ""},
                                     "outputs": {"check_only": "census"}, "metrics": {"census_cells": 1203}})
            g["attempts"][3]["parent"] = "cell_census.0"
            g["steps"] = {k: g["steps"][k] for k in ("synth", "floorplan")} | {
                "cell_census": {"selected": "cell_census.0", "parent": "floorplan.0"},
                "signoff": {"selected": "signoff.0", "parent": "cell_census.0"},
                "dft_replay": g["steps"]["dft_replay"]}
            g["provenance"] = {"plugins": {"plugins": ["sipath.examples.plugin_example"]}}
            Path(td, "graph.json").write_text(json.dumps(g))
            subprocess.run([sys.executable, "-m", "sipath", "report", td], check=True, capture_output=True)
            md = Path(td, "report.md").read_text()
            self.assertIn("## Verification: FAILED", md)
            self.assertIn("| cell_limit | failed | yes | dft_replay.0 | 1203 cells, limit 1000 |", md)
            self.assertLess(md.index("## Steps"), md.index("## Cell census"))
            self.assertIn("| cell_census.0 | (all) | 1203 |", md)
            self.assertIn("<h2>Cell census</h2>", Path(td, "report.html").read_text())

            def broken(run):
                raise KeyError("no such attempt")
            registry.register_report_section("Broken", broken)
            try:
                with self.assertRaises(registry.RegistryError):
                    registry.register_report_section("Broken", broken)
                report.write(td)
            finally:
                registry.REPORT_SECTIONS.pop("Broken")
            self.assertIn("## Broken\n\nSection not written: KeyError: 'no such attempt'",
                          Path(td, "report.md").read_text())

    def test_statuses(self):
        from sipath import verdict
        eq_ok = {"result": "equivalent for 10 cycles from reset", "depth": 10}
        with tempfile.TemporaryDirectory() as td:
            v = verdict.verify(self.chain(td, eq_ok, self.signoff(td, "ok")))
            self.assertEqual((v["execution"], v["verification"], v["omitted"]), ("completed", "passed", []))
            self.assertIn("bounded", v["checks"]["equivalence"]["detail"])
            bad = self.signoff(td, "bad", failures=["setup: worst -2.383 ns", "drv: slew 34"])
            v = verdict.verify(self.chain(td, eq_ok, bad, {"fail_on_violation": False}))
            self.assertEqual(v["verification"], "failed")  # even though the step passed
            self.assertEqual(v["checks"]["setup"]["status"], "failed")
            self.assertTrue(any("fail_on_violation: false" in n for n in v["notes"]))
            self.assertIn("failed: setup, drv", verdict.line(v))
            timeout = {"result": "inconclusive (timeout)", "depth": 10, "on_timeout": "warn"}
            v = verdict.verify(self.chain(td, timeout, self.signoff(td, "ok2")))
            self.assertEqual(v["verification"], "inconclusive")
            v = verdict.verify(self.chain(td, dict(timeout, on_timeout="pass"), self.signoff(td, "ok3")))
            self.assertEqual(v["verification"], "passed")
            self.assertTrue(any("accepted" in n for n in v["notes"]))
            v = verdict.verify(self.chain(td, eq_ok, None))  # no signoff in the chain
            self.assertEqual(v["verification"], "omitted")
            self.assertIn("signoff (no signoff", v["omitted"][0])
            mb = dict(eq_ok, macro_boundary={"instances": 8, "pins": 88})  # #14: a pass at the macros' boundary
            v = verdict.verify(self.chain(td, mb, self.signoff(td, "mb")))
            self.assertEqual(v["checks"]["equivalence"]["status"], "passed")
            self.assertIn("equivalence: at the boundary of 8 macro instance(s): the logic around them is checked, "
                          "their insides are not", v["notes"])
            self.assertFalse(any("macro instance" in n for n in verdict.verify(self.chain(td, eq_ok, self.signoff(
                td, "nomb")))["notes"]))
            sub = self.signoff(td, "sub", checks=["drc", "lvs"])
            v = verdict.verify(self.chain(td, eq_ok, sub))
            self.assertEqual(v["verification"], "omitted")
            self.assertIn("setup (not among the signoff checks)", v["omitted"])
            g = self.chain(td, None, self.signoff(td, "ok4"), last_selected=False)
            g["attempts"][-1]["status"] = "failed"
            v = verdict.verify(g)
            self.assertEqual((v["execution"], v["head"]), ("failed", "floorplan.0"))  # verified as far as it got
            g["attempts"][-1].update(status="rejected", error="ECO regressed timing")
            v = verdict.verify(g)
            self.assertEqual(v["execution"], "completed")  # ran, refused by a rule: a note
            self.assertTrue(any("rejected" in n for n in v["notes"]))
            v = verdict.verify(self.graph(td, [{"id": "p.0", "step": "p", "kind": "step", "parent": None,
                                                 "params": {}, "outputs": {}}], {"p": {"selected": "p.0"}}))
            self.assertEqual(v["verification"], "completed")  # a layout and no check at all: nothing established
            self.assertIn("signoff (no signoff", v["omitted"][0])
            self.assertEqual(verdict.verify({"attempts": [], "steps": {}})["execution"], "empty")
            g = self.chain(td, eq_ok, self.signoff(td, "ok5"))  # a later step stopped before it selected
            for st, want in (("cancelled", "cancelled"), ("budget", "budget"), ("failed", "failed")):
                g2 = dict(g, attempts=g["attempts"] + [{"id": "x.0", "step": "x", "kind": "step", "parent": "signoff.0",
                                                        "params": {}, "outputs": {}, "status": st}])
                self.assertEqual(verdict.verify(g2)["execution"], want)

    def test_layout_preserves_required_obligations_across_edits(self):
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            def attempt(name, parent=None, **outputs):
                return types.SimpleNamespace(id=name + ".0", step=name, kind="step",
                                             outputs=outputs, metrics={}, parent=parent)
            for plugin in (False, True):
                def check(tag, required, parent):
                    if plugin:
                        return attempt(tag, parent, check_only=tag, signoff=self.signoff(
                            td, tag, checks=["scan", "drc"], required=["scan"] if required else ["drc"]))
                    return attempt(tag, parent, check_only=tag,
                                   checks={"scan": {"status": "passed", "required": required}})
                first = check("first", True, None)
                edit = attempt("fill", first)
                report = attempt("signoff", edit, signoff=self.signoff(td, "layout"))
                for candidate in (report, check("advisory", False, report)):
                    result = verdict.layout_verdict(candidate)
                    self.assertFalse(result["pass"])
                    self.assertIn("scan", str(result["failures"]))
                self.assertTrue(verdict.layout_verdict(check("required", True, report))["pass"])
                edit.parent = None
                self.assertTrue(verdict.layout_verdict(report)["pass"])

    def test_signoff_failure_uses_the_full_check_id(self):
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            for extra in ({}, {"failure_ids": ["soc:scan"]}):
                path = self.signoff(td, "scan", checks=["soc", "soc:scan"], required=["soc:scan"],
                                    failures=["soc:scan: reason: detail"], **extra)
                graph = self.chain(td, {"result": "equivalent for 10 cycles from reset"}, path)
                result = verdict.verify(graph)
                self.assertEqual(verdict.exit_code(result), 1)
                self.assertEqual(result["checks"]["soc:scan"]["status"], "failed")
                self.assertEqual(result["checks"]["soc"]["status"], "passed")
                attempt = types.SimpleNamespace(id="test", outputs={"signoff": path}, metrics={}, parent=None)
                self.assertFalse(verdict.layout_verdict(attempt)["pass"])
                _write_json(path, dict(_read_json(path), **{"pass": True}))
                self.assertEqual(verdict.exit_code(verdict.verify(graph)), 3)
            for extra in ({}, {"failure_ids": []}, {"failure_ids": ["missing"]}):
                path = self.signoff(td, "bad", checks=["soc", "soc: scan"], failures=["soc: scan: bad"], **extra)
                with self.assertRaises(ValueError):
                    verdict.signoff_evidence({"signoff": path}, {})

    def test_a_change_after_a_check_makes_it_stale(self):
        """An ECO after signoff: the signoff described the design before it; the run does not inherit its pass."""
        from sipath import verdict
        eq_ok = {"result": "equivalent for 10 cycles from reset", "depth": 10}
        with tempfile.TemporaryDirectory() as td:
            g = self.chain(td, eq_ok, self.signoff(td, "ok"))
            g["attempts"].append({"id": "eco1.0", "step": "eco1", "kind": "eco", "parent": "signoff.0", "params": {},
                                  "outputs": {}, "status": "selected"})
            g["steps"]["eco1"] = {"selected": "eco1.0", "parent": "signoff.0"}
            g["head"] = "eco1.0"
            v = verdict.verify(g)
            self.assertEqual(v["verification"], "omitted")
            self.assertEqual(v["checks"]["drc"]["status"], "stale")
            self.assertIn("eco1.0", v["checks"]["drc"]["detail"])
            self.assertEqual(v["checks"]["equivalence"]["status"], "passed")  # RTL against the synthesized netlist
            so2 = self.signoff(td, "ok2")  # signoff again on the changed design: current again
            g["attempts"].append({"id": "signoff2.0", "step": "signoff", "kind": "step", "parent": "eco1.0",
                                  "params": {}, "outputs": {"signoff": so2}, "status": "selected"})
            g["head"] = "signoff2.0"
            self.assertEqual(verdict.verify(g)["verification"], "passed")

    def test_coverage_notes(self):
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            so = self.signoff(td, "n", lvs={"match": True, "blackboxed": {"u_adc": "EF_ADC"}},
                              drc={"count": 0, "abstract_macros": ["u_sram"]},
                              timing={"unconstrained": ["u_core.ro_0/D", "u_core.ro_1/D"]},
                              density={"count": 0, "scope": "embedded macro: informational"})
            v = verdict.verify(self.chain(td, {"result": "skipped", "reason": "macros are black boxes to the check"},
                                          so))
            text = " ".join(v["notes"])
            for want in ("black boxes checked at their pins only", "abstract macros", "2 unconstrained endpoints",
                         "density: informational"):
                self.assertIn(want, text)
            self.assertEqual(v["checks"]["equivalence"]["status"], "skipped")
            self.assertEqual(v["verification"], "omitted")  # equivalence skipped: not everything was checked

    def test_a_regenerated_report_rechecks_selected_artifacts(self):
        from pathlib import Path
        from sipath import report, fingerprint
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gds = root / "top.gds"
            gds.write_bytes(b"original")
            g = self.chain(td, {"result": "equivalent for 10 cycles from reset"}, self.signoff(td, "physical"))
            g["verification"] = {"verification": "passed"}
            a = g["attempts"][-1]
            a["outputs"]["gds"] = str(gds)
            a["artifacts"] = {str(gds): fingerprint.file_hash(str(gds))}
            graph = root / "graph.json"
            _write_json(graph, g)
            saved = graph.read_bytes()
            self.assertEqual(report.collect(td)["verification"]["verification"], "passed")
            for data in (b"replaced", None):
                if data:
                    gds.write_bytes(data)
                else:
                    gds.unlink()
                report.write(td)
                self.assertEqual(report.metrics2(g)["flow__verification__status"], "inconclusive")
                for file in ("report.md", "report.html", "metrics.json", "metrics.csv"):
                    text = (root / file).read_text()
                    self.assertIn("signoff.0", text)
                    self.assertIn("top.gds", text)
                self.assertIn("Recorded signoff", (root / "report.md").read_text())
                self.assertIn("Recorded verification was passed", (root / "report.md").read_text())
                self.assertEqual(graph.read_bytes(), saved)

    def test_report_command_rechecks_saved_equivalence_and_preserves_graph(self):
        import csv
        import subprocess
        from pathlib import Path
        from sipath import report
        for base, expected in (({}, "inconclusive"), ({"base": {"result": "equal"}}, "passed")):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as td:
                eq = {"method": "induction", "result": "equivalent by register correspondence (2 signal pairs)",
                      **base}
                g = self.chain(td, eq, self.signoff(td, "physical"))
                g["verification"] = {"verification": "passed" if not base else "inconclusive"}
                graph = Path(td, "graph.json")
                graph.write_text(json.dumps(g))
                saved = graph.read_bytes()
                subprocess.run([sys.executable, "-m", "sipath", "report", td], check=True, capture_output=True)
                for name in ("report.md", "report.html"):
                    self.assertIn(f"Verification: {expected.upper()}", Path(td, name).read_text())
                self.assertEqual(_read_json(os.path.join(td, "metrics.json"))["flow__verification__status"], expected)
                with open(os.path.join(td, "metrics.csv"), newline="") as stream:
                    self.assertEqual(dict(csv.reader(stream))["flow__verification__status"], expected)
                checks = report.collect(td)["verification"]["checks"]
                self.assertEqual((checks["equivalence"]["status"], checks["drc"]["status"]), (expected, "passed"))
                self.assertEqual(graph.read_bytes(), saved)

    def test_report_command_shows_the_recorded_verdict_beside_another_one(self):
        """A run from before a rule keeps the verdict it recorded, next to the one its files get now (#465)."""
        import subprocess
        from pathlib import Path
        from sipath import verdict
        with tempfile.TemporaryDirectory() as td:
            def refresh(recorded):
                g = self.chain(td, {"result": "equivalent for 10 cycles from reset"}, self.signoff(td, "full"))
                g["provenance"] = {"sipath": {"version": "0.1.0", "commit": "0123456789ab"}}
                g["attempts"][-1]["outputs"]["gds"] = os.path.join(td, "top.gds")  # no digest was recorded for it
                g["verification"] = verdict.verify(g) if recorded == "own" else recorded
                graph = Path(td, "graph.json")
                _write_json(graph, g)
                saved = graph.read_bytes()
                p = subprocess.run([sys.executable, "-m", "sipath", "report", td], check=True, capture_output=True,
                                   text=True)
                self.assertEqual(graph.read_bytes(), saved)
                self.assertEqual(p.stdout.splitlines(), [os.path.join(td, n) for n in ("report.md", "report.html")])
                return Path(td, "report.md").read_text(), _read_json(os.path.join(td, "metrics.json")), p.stderr

            md, metrics, note = refresh("own")
            self.assertIn("## Verification: INCONCLUSIVE (execution completed)", md)
            told = "recorded PASSED (execution completed) with SiPath 0123456789ab"
            self.assertIn(told, md)
            self.assertIn(told, note)
            self.assertIn(told, Path(td, "report.html").read_text())
            self.assertIn("- artifact integrity (signoff.0): not checked, now inconclusive (no recorded artifact "
                          "digests)", md)
            self.assertNotIn("- drc:", md)  # the same in both
            self.assertEqual((metrics["flow__verification__status"], metrics["flow__verification__recorded__status"]),
                             ("inconclusive", "passed"))

            same = {"execution": "completed", "verification": "inconclusive", "checks": {}}
            md, metrics, note = refresh(same)  # nothing to tell apart
            self.assertNotIn("recorded INCONCLUSIVE", md)
            self.assertEqual((metrics["flow__verification__recorded__status"], note), ("inconclusive", ""))

            for missing in (None, "passed", {}):  # a run from before verdicts, or a damaged record
                md, metrics, note = refresh(missing)
                self.assertIn("No verdict was recorded", md)
                self.assertNotIn("flow__verification__recorded__status", metrics)
                self.assertEqual(note, "")

    def test_what_changed_groups_checks_and_names_the_ones_that_went(self):
        from sipath import verdict
        def check(status, detail=""):
            return {"status": status, "required": True, "attempt": "a.0", "detail": detail}
        was = {"execution": "completed", "verification": "passed", "omitted": ["lvs (skipped)"],
               "checks": {"drc": check("passed"), "setup": check("passed"), "hold": check("passed"), "old": check("passed")}}
        now = {"execution": "failed", "verification": "failed", "omitted": ["lvs (skipped)", "drv (skipped)"],
               "checks": {"drc": check("passed", "other words"), "setup": check("failed", "slow"),
                          "hold": check("failed", "slow")}}
        self.assertEqual(verdict.changes(was, now),
                         ["execution: completed, now failed", "setup, hold: passed, now failed (slow)",
                          "old: passed, now not checked", "not checked now: drv (skipped)"])
        self.assertEqual(verdict.changes(was, was), [])
        self.assertFalse(verdict.differs(was, was))
        self.assertTrue(verdict.differs({**was, "execution": "failed"}, was))  # the same checks, but it stopped
        many = {"checks": {f"integrity ({i})": check("inconclusive") for i in range(11)}, "execution": "completed",
                "omitted": ["lvs (skipped)"]}
        self.assertEqual(verdict.changes({**was, "checks": {}}, many),
                         ["integrity (0) and 10 more: not checked, now inconclusive"])
        self.assertEqual(verdict.changes({"verification": "passed"}, now), [])  # a record without its checks: unknown

    def test_graph_report_and_metrics_carry_it(self):
        from sipath import report
        with tempfile.TemporaryDirectory() as td:
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                     demo.fake_factory(), validate_inputs=False)
            f.step("a", demo.fake_step(), score="setup_wns")
            g = _read_json(os.path.join(td, "graph.json"))
            self.assertEqual(g["verification"]["verification"], "completed")  # no check ran
            with open(os.path.join(td, "report.md")) as fh:
                self.assertIn("## Verification: COMPLETED (execution completed)", fh.read())
            m = report.metrics2(g)
            self.assertEqual((m["flow__verification__status"], m["flow__execution__status"]), ("completed", "completed"))
            with open(os.path.join(td, "report.md")) as fh:  # a run's own report has nothing to compare
                self.assertNotIn("recorded", fh.read())


class Doctor(unittest.TestCase):
    """B1.4: sipath doctor, in stand-in environments (no Docker, no OpenROAD, a PDK of another release)."""

    def run_doctor(self, runner=None, pdks=None, status=None, missing=None):
        import io
        from contextlib import redirect_stdout
        from unittest import mock
        from sipath import toolchain
        from sipath.tools import doctor
        from sipath.tools.openroad import session
        lock = toolchain.lock()
        if pdks is not None:
            lock["pdks"] = pdks
        buf = io.StringIO()
        from types import SimpleNamespace
        from sipath import pdk as pdk_mod
        fake = SimpleNamespace(name="sky130A", files=lambda: [])  # no PDK tree needed here

        def load(name, *a, **k):
            if name == missing:  # a PDK whose tree is not installed
                raise ValueError(f"PDK {name}: exclude list /pdk/{name}/x.cells not found")
            return fake
        with mock.patch.object(doctor, "_docker", lambda rep: False), \
                mock.patch.object(pdk_mod, "load", load), \
                mock.patch.object(session, "find_openroad", lambda cfg=None: runner), \
                mock.patch.object(toolchain, "lock", lambda: lock), \
                mock.patch.object(toolchain, "pdk_status", lambda pdk: status), redirect_stdout(buf):
            rc = doctor.main([])
        return rc, buf.getvalue()

    def test_toolchain_probes_every_role_assigned_to_a_shared_base(self):
        from sipath.config import Config
        from sipath.tools import toolchain as checker
        base = checker.lock()["images"]["orfs"]
        cfg = Config(platform=base["platform"], image=base["ref"], magic_image=base["ref"], precheck_image=base["ref"])
        with unittest.mock.patch.object(checker, "probe", return_value=base["tools"]) as probe:
            problems = checker.check(cfg)
        probe.assert_called_once()
        self.assertIn("cf-precheck", probe.call_args.args[2])
        self.assertTrue(any("cf-precheck" in p for p in problems))
        self.assertTrue(any("magic " in p for p in problems))

    def test_unified_defaults_and_checker_use_one_qualified_child(self):
        from unittest import mock
        from sipath import toolchain
        from sipath.config import Config
        from sipath.tools import toolchain as checker
        data = toolchain.lock()
        entry = data["images"]["sipath"]
        entry["ref"] = "example/tools@sha256:" + "a" * 64
        for arch, digit in (("amd64", "b"), ("arm64", "c")):
            target = "linux/" + arch
            digest = "sha256:" + digit * 64
            child = "example/tools@" + digest
            entry["qualified"][arch].update(platform=target, digest=digest, image=child, runtime_image=child)
            entry["qualified"][arch]["openframe_precheck"]["image"] = child
        with mock.patch.object(toolchain, "lock", return_value=data), mock.patch.object(checker, "lock", return_value=data):
            for arch in entry["qualified"]:
                target = "linux/" + arch
                child = entry["qualified"][arch]["image"]
                with self.subTest(arch=arch), mock.patch.object(toolchain, "host_platform", return_value=target), \
                        mock.patch.object(checker, "probe", return_value=entry["tools"]) as probe:
                    cfg = Config()
                    if arch == "amd64":
                        self.assertEqual(cfg.native_install_ref, data["images"]["orfs"]["ref"])
                        self.assertEqual(cfg.replace(image=child).native_install_ref, child)
                    self.assertEqual((cfg.platform, cfg.image, cfg.magic_image, cfg.precheck_image), (target, child, child, child))
                    self.assertEqual(checker.check(cfg), [])
                    self.assertEqual(probe.call_count, 1)
                    self.assertEqual(probe.call_args.args[:2], (child, target))
            alternate = "other/tools@sha256:" + "d" * 64
            cfg = Config(platform="linux/amd64", magic_image=alternate).replace(platform="linux/arm64")
            self.assertEqual((cfg.image, cfg.magic_image), (entry["qualified"]["arm64"]["image"], alternate))
            entry["qualified"]["arm64"]["openframe_precheck"]["pass"] = False
            with mock.patch.object(toolchain, "host_platform", return_value="linux/arm64"):
                cfg = Config()
            self.assertEqual((cfg.platform, cfg.image), ("linux/amd64", data["images"]["orfs"]["ref"]))

    def test_no_openroad_fails_with_the_fix(self):
        rc, out = self.run_doctor(runner=None)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL  runtime: no OpenROAD found", out)
        from sipath.toolchain import runtime_defaults
        self.assertIn("docker pull " + runtime_defaults()["image"], out)
        self.assertTrue(out.rstrip().endswith("not ready: fix the FAIL lines"))

    def test_a_native_runner_is_named_and_a_pdk_of_another_release_fails(self):
        from sipath.session import NativeRunner
        tree = NativeRunner("/t/sipath-bin/openroad", bindir="/t/sipath-bin", platforms="/t/p")
        rc, out = self.run_doctor(runner=tree)
        self.assertEqual(rc, 0)
        self.assertIn("native: /t/sipath-bin/openroad (the locked tools unpacked by install-tools)", out)
        pdks = {"sky130": {"variants": ["sky130A"], "version": "8afc"}}
        rc, out = self.run_doctor(runner=tree, pdks=pdks, status={"tree": "/pdk/sky130A", "version": "0123",
                                                                  "locked": "8afc8346", "match": False})
        self.assertEqual(rc, 1)
        self.assertIn("FAIL  pdk sky130A: /pdk/sky130A is 0123, locked 8afc8346", out)
        self.assertIn("install-pdk sky130", out)

    def test_validate_skips_only_the_optional_pdk_families(self):
        from unittest import mock
        from sipath import __main__ as cli, toolchain
        lock = dict(toolchain.lock(), pdks={"sky130": {"variants": ["sky130A", "sky130B"]},
                                           "ihp-sg13g2": {"variants": ["ihp-sg13g2"]}})
        with mock.patch.object(toolchain, "lock", lambda: lock):
            self.assertEqual([cli.optional_pdk_family(v) for v in ("sky130A", "sky130B", "ihp-sg13g2", "sky130hd")],
                             [None, None, "ihp-sg13g2", None])

    def test_a_pdk_family_after_the_default_is_optional(self):
        from sipath.session import NativeRunner
        tree = NativeRunner("/t/sipath-bin/openroad", bindir="/t/sipath-bin", platforms="/t/p")
        pdks = {"sky130": {"variants": ["sky130A"], "version": "8afc"},
                "ihp-sg13g2": {"variants": ["ihp-sg13g2"], "version": "e73a"}}
        rc, out = self.run_doctor(runner=tree, pdks=pdks, status={"tree": "/pdk/sky130A", "version": "8afc",
                                                                  "locked": "8afc", "match": True,
                                                                  "missing_libraries": []}, missing="ihp-sg13g2")
        self.assertEqual(rc, 0, out)
        self.assertIn("warn  pdk ihp-sg13g2:", out)
        self.assertIn("(optional: designs on ihp-sg13g2)", out)
        self.assertIn("install-pdk ihp-sg13g2", out)


class Processes(unittest.TestCase):
    """B2.1: every tool process under one manager: the whole tree dies on a timeout or a cancel, one log format."""

    def alive(self, pid) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def test_timeout_kills_the_whole_tree_and_logs_it(self):
        import time
        from sipath.tools import process
        with tempfile.TemporaryDirectory() as td:
            pidfile, log = os.path.join(td, "child.pid"), os.path.join(td, "t.log")
            # a shell that starts a grandchild and waits: killing the shell alone would leave the sleep running
            r = process.run(["sh", "-c", f"sleep 60 & echo $! > {pidfile}; echo started; wait"], log, timeout=1.5)
            self.assertTrue(r.timed_out)
            with open(pidfile) as fh:
                grandchild = int(fh.read())
            time.sleep(0.2)
            self.assertFalse(self.alive(grandchild), "the grandchild survived the timeout")
            with open(log) as fh:
                head = fh.read().splitlines()
            self.assertTrue(head[0].startswith("# sh -c sleep 60"))
            self.assertIn("timed out after 1.5s", head[1])
            self.assertIn("started", head)

    def test_exit_code_output_and_peak_memory(self):
        from sipath.tools import process
        with tempfile.TemporaryDirectory() as td:
            log = os.path.join(td, "ok.log")
            r = process.run([sys.executable, "-c", "x = bytearray(60 * 2**20); print('done'); raise SystemExit(3)"],
                            log, label=["mytool", "--flag"])
            self.assertEqual((r.rc, r.timed_out, r.cancelled), (3, False, False))
            self.assertIn("done", r.output)
            self.assertGreater(r.peak_mb, 50)  # the 60 MB it held
            with open(log) as fh:
                head = fh.read().splitlines()
            self.assertEqual(head[0], "# mytool --flag")
            self.assertRegex(head[1], r"# exit 3 after [0-9.]+s, peak memory [0-9.]+ MB")

    def test_a_cancel_reaches_a_running_tool(self):
        import threading
        import time
        from sipath.tools import process
        from sipath.scheduler import _Processes
        with tempfile.TemporaryDirectory() as td:
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                     demo.fake_factory(), validate_inputs=False)
            tracker = _Processes(f, "a.0")
            threading.Timer(0.5, f.cancel).start()
            t0 = time.time()
            with self.assertRaises(process.ProcessCancelled):
                process.run(["sleep", "30"], os.path.join(td, "c.log"), tracker=tracker)
            self.assertLess(time.time() - t0, 10)
            self.assertEqual(f._procs.get("a.0"), set())
            with self.assertRaisesRegex(process.ProcessCancelled, "before it started"):  # still cancelled
                process.run(["true"], None, tracker=tracker)

    def test_children_a_tool_leaves_behind_end_with_it(self):
        import time
        from sipath.tools import process
        with tempfile.TemporaryDirectory() as td:
            pf = os.path.join(td, "pid")
            t0 = time.time()
            r = process.run(["sh", "-c", f"sleep 60 & echo $! > {pf}; exit 0"], None, timeout=30)
            self.assertLess(time.time() - t0, 5)  # no wait on the pipe the child held (it waited 10 s)
            time.sleep(0.2)
            with open(pf) as fh:
                pid = int(fh.read())
            self.assertEqual((r.rc, r.cancelled), (0, False))  # finished normally ...
            self.assertFalse(self.alive(pid))  # ... and its background child did not outlive it
            p = process.Process(["sh", "-c", f"sleep 60 & echo $! > {pf}; exit 0"])
            p.wait()
            time.sleep(0.2)
            with open(pf) as fh:
                pid = int(fh.read())
            self.assertTrue(self.alive(pid))  # the leader is gone, its child is not
            p.kill()  # a cancel now still reaches the group
            p.close()
            time.sleep(0.2)
            self.assertFalse(self.alive(pid))

    def test_an_interrupted_caller_takes_its_tool_with_it(self):
        import time
        from unittest import mock
        from sipath.tools import process
        with tempfile.TemporaryDirectory() as td:
            pf = os.path.join(td, "pid")
            real_wait = process.Process.wait

            def interrupted(self, timeout=None):
                for _ in range(100):  # the tool has started
                    if os.path.isfile(pf) and os.path.getsize(pf):
                        break
                    time.sleep(0.05)
                raise KeyboardInterrupt
            with mock.patch.object(process.Process, "wait", interrupted), self.assertRaises(KeyboardInterrupt):
                process.run(["sh", "-c", f"echo $$ > {pf}; sleep 60"], None, timeout=30)
            self.assertIs(process.Process.wait, real_wait)
            time.sleep(0.2)
            with open(pf) as fh:
                self.assertFalse(self.alive(int(fh.read())))

    def test_a_container_is_stopped_by_name(self):
        from unittest import mock
        from sipath.tools import process
        calls = []

        def docker(cmd, **options):
            calls.append(cmd)
            return process.subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.object(process.subprocess, "run", docker):
            r = process.run(["sleep", "30"], None, timeout=0.5, container="sipath-tool-abc")
        self.assertTrue(r.timed_out)
        look = [["docker", "kill", "sipath-tool-abc"], ["docker", "ps", "-q", "--filter", "name=^sipath-tool-abc$"]]
        self.assertEqual(calls, look * 2)  # again once the client is gone: it may have started it in between
        self.assertIsNone(r.peak_mb)  # a container's memory is not the docker client's
        from sipath.session import DockerRunner
        cmd = DockerRunner("img@sha256:" + "0" * 64).tool_command("/tmp", ["klayout", "-v"], name="sipath-tool-x")
        self.assertEqual(cmd[cmd.index("--name") + 1], "sipath-tool-x")

    def test_a_stop_returns_when_docker_no_longer_lists_the_container(self):
        """#672: a cancel returned while Docker still listed the container, and Docker's answer was dropped."""
        from unittest import mock
        from sipath.session import DockerRunner
        from sipath.tools import process
        done = process.subprocess.CompletedProcess

        def docker(kills, lists):
            """A docker whose ``kill`` and ``ps`` give these answers in turn (the last one again and again)."""
            calls = []

            def run(cmd, **options):
                self.assertGreater(options["timeout"], 0)  # a daemon that hangs cannot hold a cancel for ever
                answers = kills if cmd[1] == "kill" else lists
                answer = answers[min(sum(c[1] == cmd[1] for c in calls), len(answers) - 1)]
                calls.append(cmd)
                if isinstance(answer, Exception):
                    raise answer
                return answer
            return calls, mock.patch.object(process.subprocess, "run", run)
        killed, refused = done([], 0, "c\n", ""), done([], 1, "", "Error: tried to kill container: no answer\n")
        ended = done([], 1, "", "Error: No such container: c\n")
        gone, listed, down = done([], 0, "", ""), done([], 0, "0123abcd\n", ""), done([], 1, "", "daemon is down\n")
        hangs = process.subprocess.TimeoutExpired("docker", 1)
        for kills, lists, sent in (([killed], [gone], 1), ([ended], [gone], 1), ([killed], [listed, listed, gone], 3),
                                   ([refused, killed], [listed, gone], 2), ([killed], [down, gone], 2),
                                   ([hangs, killed], [gone], 2)):
            with self.subTest(kills=kills, lists=lists):
                calls, patched = docker(kills, lists)
                with patched, self.assertNoLogs("sipath", "WARNING"):
                    self.assertTrue(process.stop_container("c"))
                self.assertEqual(sum(c[1] == "kill" for c in calls), sent)
        for kills, lists, why in (([refused], [listed], "tried to kill container: no answer"),
                                  ([killed], [listed], "docker still lists it"), ([killed], [down], "daemon is down"),
                                  ([hangs], [gone], "timed out")):
            with self.subTest(why=why):
                _, patched = docker(kills, lists)
                with patched, self.assertLogs("sipath", "WARNING") as logs:
                    self.assertFalse(process.stop_container("c", timeout=0.2))
                self.assertIn(why, logs.output[0])
        calls, patched = docker([FileNotFoundError("docker")], [gone])
        with patched, self.assertNoLogs("sipath", "WARNING"):
            self.assertTrue(process.stop_container("c"))  # no client here: nothing it could have started
        calls, patched = docker([killed], [listed, gone])
        with patched:
            DockerRunner("img@sha256:" + "0" * 64).kill("sipath-1")  # OpenROAD's session stops the same way
        self.assertEqual([c[1] for c in calls], ["kill", "ps", "kill", "ps"])


class Budgets(unittest.TestCase):
    """B2.2: compute budgets: a step's time box, the run's wall time and attempt count, admission by threads and
    memory, and the plan shown before a run."""

    def make(self, td, resume=False, **cfg):
        from sipath.config import Config
        d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
        made = []

        def fac(w):
            s = KillableSession(w)
            made.append(s)
            return s
        return Flow(d, sky130hd("/p"), td, fac, validate_inputs=False, config=Config(**cfg), resume=resume), made

    @staticmethod
    def step(ctx):
        if ctx.params.get("slow"):
            ctx.session.run("block")  # until killed
        ctx.metrics["wns"] = float(ctx.params.get("k", 0))

    def test_a_step_time_box_selects_among_what_finished(self):
        import time
        with tempfile.TemporaryDirectory() as td:
            f, _ = self.make(td, step_budget_s=1.0)
            t0 = time.time()
            r = f.step("s", self.step, variants=[{"k": 1}, {"k": 2, "slow": True}, {"k": 3}], score="setup_wns",
                       parallel=3)
            self.assertLess(time.time() - t0, 15)
            st = {a.id: a.status for a in r.attempts}
            self.assertEqual(st["s.1"], "budget")
            self.assertIn("step budget of 1 s reached", r.attempts[1].error)
            self.assertEqual(r.selected.id, "s.2")  # the best of those that finished

    def test_the_run_budget_stops_and_resume_continues(self):
        from sipath.scheduler import BudgetExceeded
        with tempfile.TemporaryDirectory() as td:
            f, _ = self.make(td, budget_s=1.0)
            f.step("a", self.step, variants=[{"k": 1}], score="setup_wns")
            with self.assertRaisesRegex(BudgetExceeded, r"run budget of 1 s reached.*--resume continues"):
                f.step("b", self.step, parent=f.steps["a"].selected, variants=[{"slow": True}], score="setup_wns")
            self.assertEqual(f.verification()["execution"], "budget")
            f2, made = self.make(td, resume=True)
            r = f2.step("a", self.step, variants=[{"k": 1}], score="setup_wns")
            self.assertEqual(made, [])  # recorded
            b = f2.step("b", self.step, parent=r.selected, variants=[{"k": 5}], score="setup_wns")
            self.assertEqual(b.selected.status, "selected")

    def test_attempt_budget_and_admission(self):
        from sipath.scheduler import BudgetExceeded
        with tempfile.TemporaryDirectory() as td:
            f, made = self.make(td, max_attempts=2)
            with self.assertRaisesRegex(BudgetExceeded, "attempt budget of 2"):
                f.step("a", self.step, variants=[{"k": 1}, {"k": 2}, {"k": 3}], score="setup_wns")
            self.assertEqual([a.status for a in f.attempts].count("budget"), 1)
            self.assertEqual(len(made), 2)
        with tempfile.TemporaryDirectory() as td:  # explicit threads larger than the cores: fewer at once
            f, _ = self.make(td, threads=8)
            f.step("a", self.step, variants=[{"k": i, "threads": 4} for i in range(3)], score="setup_wns", parallel=3)
            self.assertEqual(f.allocation["a"]["at_once"], 2)
            self.assertIn("4 threads each in 8 cores", f.allocation["a"]["limited_by"])
            f.attempts[0].metrics["mem_peak_mb"] = 3000  # a recorded peak: two would not fit in 4 GB
            f.config = f.config.replace(memory_gb=4)
            f.step("b", self.step, parent=f.steps["a"].selected, variants=[{"k": 1}, {"k": 2}], score="setup_wns",
                   parallel=2)
            self.assertEqual(f.allocation["b"]["at_once"], 1)
            self.assertIn("3000 MB each in 4 GB", f.allocation["b"]["limited_by"][0])

    def test_signoff_profiles_guarantee_gds_and_plan_jobs_per_variant(self):
        from pathlib import Path
        from sipath import designfile, steps
        from sipath.scheduler import chain_problems
        import yaml
        with tempfile.TemporaryDirectory() as td:
            src = Path(__file__).resolve().parents[1] / "examples"
            data = yaml.safe_load((src / "gcd8.yaml").read_text())
            data.update(rtl=[str(src / "rtl/gcd8.v")], sdc=str(src / "rtl/gcd8.sdc"))
            data["flow"].append({"step": "views"})
            path = Path(td, "plan.yaml")
            timing, physical = {"checks": ["setup"]}, {"checks": ["lvs_netgen", "setup"]}
            for variants, valid in (([timing], False), ([physical, timing], False),
                                    ([timing, physical], False), ([physical], True), ([{}], True)):
                data["flow"][-2] = {"step": "audit", "fn": "signoff", "variants": variants}
                path.write_text(yaml.safe_dump(data))
                plan = designfile.plan(str(path))
                self.assertEqual(any("gds" in p for p in plan["problems"]), not valid, plan["problems"])
                row = plan["steps"][-2]
                if physical in variants:
                    self.assertIn("lvs_netgen", row["concurrent_checks"])
                if len(variants) > 1:
                    self.assertIn("variant 1", designfile.plan_text(plan))
                    self.assertEqual(row["check_variants"][variants.index(timing)]["concurrent_checks"], ["sta"])
            root = {"routed", "parasitics", "gds"}
            chain = [("audit", steps.signoff, [timing]), ("views", steps.views, [{}])]
            self.assertEqual(chain_problems(root, chain), [])
            self.assertIn("gds", chain_problems(root, [("edit", steps.fill, [{}])] + chain)[-1])
            f, _ = self.make(td, threads=4)
            parent = types.SimpleNamespace(capabilities=["routed", "parasitics"])
            self.assertNotIn("gds", f._capabilities(steps.signoff, parent, timing))
            self.assertIn("gds", f._capabilities(steps.signoff, parent, physical))
            f.close()

    def test_the_plan_shows_the_allocation(self):
        from sipath import designfile
        from sipath.config import Config
        path = os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8_explore.yaml")
        p = designfile.plan(path, config=Config(threads=12, parallel_cap=2, max_attempts=10))
        rows = {r["step"]: r for r in p["steps"]}
        self.assertEqual((rows["place"]["attempts"], rows["place"]["at_once"], rows["place"]["threads_each"]),
                         (3, 2, 6))
        self.assertEqual(p["problems"], [])
        self.assertTrue(any("max_attempts 10" in n for n in p["notes"]))
        if "signoff" in rows:  # the reference flow ends in signoff where the PDK has its decks
            self.assertIn("sta", rows["signoff"]["concurrent_checks"])
        self.assertIn("at once", designfile.plan_text(p))


class Fork(unittest.TestCase):
    """B2.3: a new run from any finished attempt, rejected ones included; the original run is never written."""

    def test_resume_plan_reuses_intact_pinned_steps_only(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            design = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
            def run(name, **options):
                return Flow(design, sky130hd("/p"), str(Path(td, name)), demo.fake_factory(),
                            validate_inputs=False, **options)
            source = run("source")
            self.addCleanup(source.close)
            first, second = demo.fake_step(), demo.fake_step()
            a = source.step("first", first, variants=[{"value": 2}], score="setup_wns").selected
            b = source.step("second", second, parent=a).selected
            child = source.fork(b, str(Path(td, "child")))
            child.close()
            before = Path(td, "source", "graph.json").read_bytes()
            reopened = run("child", resume=True)
            self.addCleanup(reopened.close)
            with self.assertRaisesRegex(ValueError, "forked step first"):
                reopened.step("first", first, variants=[{"value": 3}], score="setup_wns")
            with self.assertRaisesRegex(ValueError, "single variant"):
                reopened.step("first", first, variants=[{"value": 2}, {"value": 3}], score="setup_wns")
            with self.assertRaisesRegex(ValueError, "forked step first"):
                reopened.step("first", first, variants=[{"value": 2}], score="auto")
            saved = reopened.step("first", first, variants=[{"value": 2}], score="setup_wns").selected
            self.assertEqual(saved.dir, a.dir)
            # A plan refused at a later step leaves the fork where it was.
            with self.assertRaisesRegex(ValueError, "forked step second"):
                reopened.step("second", second, parent=saved, variants=[{"value": 9}])
            self.assertEqual(json.loads(Path(td, "child", "graph.json").read_text())["head"], b.id)
            self.assertEqual(reopened.head.id, b.id)
            self.assertTrue(saved.resumed)
            self.assertIs(reopened.step("second", second, parent=saved).selected, reopened.head)
            self.assertEqual([x.id for x in reopened.attempts], [a.id, b.id])
            self.assertEqual(Path(td, "source", "graph.json").read_bytes(), before)

    def test_fork_compares_measured_inputs_even_after_reopening_source(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            sdc = Path(td, "top.sdc")
            sdc.write_text("create_clock -period 10 clk\n")
            design = Design("fake", "fake", "x.v", str(sdc), "macro", floorplan_def="x.def")
            def open_run(**kwargs):
                return Flow(design, sky130hd("/p"), str(Path(td, "orig")), demo.fake_factory(),
                            validate_inputs=False, **kwargs)
            flow = open_run()
            selected = flow.step("p", demo.fake_step(), score="setup_wns").selected
            child = flow.fork(selected.id, str(Path(td, "child")))
            self.assertEqual(child.head.input_digest, child.inputs["digest"])
            child.close()
            sdc.write_text("create_clock -period 1 clk\n")
            with self.assertRaisesRegex(ValueError, "top.sdc changed"):
                flow.fork(selected.id, str(Path(td, "changed")))
            flow.close()
            resumed = open_run(resume=True)
            with self.assertRaisesRegex(ValueError, "rerun the producing steps"):
                resumed.fork(selected.id, str(Path(td, "reopened")))
            resumed.close()

    def test_active_run_pins_imported_files_and_manifest(self):
        from pathlib import Path
        from sipath.design import Macro
        from sipath.fingerprint import file_hash
        from sipath.scheduler import StepFailed
        for changed in ("ss.lib", "manifest.json"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as td:
                model, manifest = Path(td, "ss.lib"), Path(td, "manifest.json")
                model.write_text("slow")
                manifest.write_text("original")
                child = Macro("child", "child.lef", view_digests={str(p): file_hash(p) for p in (model, manifest)})
                d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def", macros=[child])
                f = Flow(d, sky130hd("/p"), str(Path(td, "run")), demo.fake_factory(), validate_inputs=False)
                self.addCleanup(f.close)
                fn = demo.fake_step()
                parent = f.step("first", fn, score="setup_wns").selected
                def change(event, attempt):
                    if event == "end":
                        Path(td, changed).write_text("replaced")
                f.progress = change
                with self.assertRaisesRegex(StepFailed, "export digest mismatch"):
                    f.step("second", fn, parent=parent, score="setup_wns")
                self.assertEqual(f.attempts[-1].status, "failed")
                with self.assertRaisesRegex(StepFailed, "export digest mismatch"):
                    f.step("third", fn, parent=parent, score="setup_wns")
                self.assertEqual(len(f.attempts), 2)

    def test_changed_checkpoint_blocks_consumption_and_ancestor_export(self):
        from pathlib import Path
        from sipath.scheduler import StepFailed
        with tempfile.TemporaryDirectory() as td:
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"),
                     sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False)
            self.addCleanup(f.close)
            first = f.step("first", demo.fake_step(delay=0)).selected
            second = f.step("second", demo.fake_step(delay=0), parent=first).selected
            f.verify_active_inputs(second, publishing=True)
            Path(first.checkpoint).write_bytes(b"different database")
            self.assertEqual(f.verification()["verification"], "inconclusive")
            self.assertIn(first.id, f.verification()["artifact_errors"])
            with self.assertRaisesRegex(StepFailed, "first.0: checkpoint changed"):
                f.step("third", demo.fake_step(delay=0), parent=second)
            with self.assertRaisesRegex(StepFailed, "first.0: files differ"):
                f.verify_active_inputs(second, publishing=True)

    def test_loader_reads_verified_snapshot_even_through_a_tool_check(self):
        from pathlib import Path
        from sipath.fingerprint import file_hash
        from sipath.tools.openroad.checkpoint import OpenRoadCheckpoints
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "synth.v")
            path.write_bytes(b"original")
            source = types.SimpleNamespace(id="synth.0", kind="tool", checkpoint=str(path), parent=None,
                                           artifacts={str(path): file_hash(path)})
            check = types.SimpleNamespace(kind="tool", checkpoint=str(path), parent=source)
            store = OpenRoadCheckpoints()
            def consume(session, pdk, design, parent):
                path.write_bytes(b"replacement")
                self.assertNotEqual(parent.checkpoint, str(path))
                self.assertEqual(Path(parent.checkpoint).read_bytes(), b"original")
            with unittest.mock.patch.object(store, "load", side_effect=consume) as load:
                with store.load_verified(None, None, None, check, td) as (snapshot, digest):
                    self.assertEqual(Path(snapshot).read_bytes(), b"original")
                    self.assertEqual(file_hash(snapshot), digest)
                self.assertFalse(Path(snapshot).exists())
                with self.assertRaisesRegex(RuntimeError, "checkpoint changed"), \
                        store.load_verified(None, None, None, check, td):
                    self.fail("a changed producer must never be loaded")
                self.assertEqual(load.call_count, 1)
            self.assertEqual(list(Path(td).iterdir()), [path])
            self.assertEqual(source.checkpoint, str(path))

    def test_active_inputs_at_admission_execution_and_publication(self):
        from pathlib import Path
        from sipath.scheduler import StepFailed
        for when in ("between", "start", "during", "end"):
            with self.subTest(when=when), tempfile.TemporaryDirectory() as td:
                sdc = Path(td, "top.sdc")
                original = "create_clock -period 10 clk\n"
                changed = "create_clock -period 1 clk\n"
                sdc.write_text(original)
                flow = Flow(Design("fake", "fake", "x.v", str(sdc), "macro", floorplan_def="x.def"),
                            sky130hd("/p"), str(Path(td, "run")), demo.fake_factory(), validate_inputs=False)
                self.addCleanup(flow.close)
                first = flow.step("first", demo.fake_step(), score="setup_wns").selected
                if when == "between":
                    sdc.write_text(changed)

                def progress(event, attempt):
                    if when == event:
                        sdc.write_text(changed)
                    if when == "during" and event == "end":
                        sdc.write_text(original)

                def work(ctx):
                    if when == "during":
                        sdc.write_text(changed)

                flow.progress = progress
                with self.assertRaisesRegex(StepFailed, "inputs changed"):
                    flow.step("second", work, parent=first, score="setup_wns")
                self.assertEqual(flow.attempts[-1].status, "failed")
                sdc.write_text(original)
                flow.verify_active_inputs(first)
                # The files on disk alone cannot certify an earlier producer.
                with self.assertRaisesRegex(StepFailed, "inputs changed"):
                    flow.verify_active_inputs(flow.attempts[-1])
                flow.close()

    def test_external_parent_round_trip_and_changed_source(self):
        from pathlib import Path
        from sipath.scheduler import run_chain
        with tempfile.TemporaryDirectory() as td:
            def start(folder, resume=False):
                f = ResumeIntegrity().flow(Path(td, folder), resume=resume)
                self.addCleanup(f.close)
                return f

            original = start("source")
            fn = demo.fake_step(delay=0)
            first = original.step("place", fn).selected
            src = original.step("route", fn, parent=first).selected
            child = start("child")
            local = child.step("route", fn, parent=src).selected
            self.assertEqual(local.id, src.id)
            self.assertNotEqual(local.parent.id, src.id)
            graph = child.graph()
            self.assertEqual([a["step"] for a in run_chain(graph)], ["place", "route", "route"])
            self.assertEqual(len(set(a["id"] for a in graph["attempts"])), 3)
            self.assertEqual(len(child.attempts), 1)
            child.close()
            reopened = start("child", True)
            kept = reopened.step("route", fn, parent=src).selected
            self.assertTrue(kept.resumed)
            self.assertEqual(kept.parent.checkpoint, src.checkpoint)
            self.assertEqual(kept.parent.input_digest, src.input_digest)
            repaired = reopened.step("repair", fn, parent=kept).selected
            self.assertEqual(repaired.parent, kept)
            self.assertEqual(len(run_chain(reopened.graph())), 4)
            reopened.close()
            Path(first.checkpoint).unlink()
            with self.assertRaisesRegex(ValueError, "invalid external parent.*missing"):
                start("child", True)

    def test_external_checkpoint_can_be_explored_but_mixed_inputs_cannot_be_published(self):
        from pathlib import Path
        from sipath.scheduler import StepFailed
        with tempfile.TemporaryDirectory() as td:
            def run(name, period):
                sdc = Path(td, name + ".sdc")
                sdc.write_text(f"create_clock -period {period} clk\n")
                design = Design("fake", "fake", "x.v", str(sdc), "macro", floorplan_def="x.def")
                flow = Flow(design, sky130hd("/p"), str(Path(td, name)), demo.fake_factory(), validate_inputs=False)
                self.addCleanup(flow.close)
                return flow

            original, tight = run("original", 10), run("tight", 6.5)
            source = original.step("analog", demo.fake_step()).selected
            self.assertNotEqual(original.inputs["digest"], tight.inputs["digest"])
            routed = tight.step("digital", demo.fake_step(), parent=source).selected
            repaired = tight.step("repair", demo.fake_step(), parent=routed).selected
            tight.verify_active_inputs(repaired)
            original.verify_active_inputs(source, publishing=True)
            with self.assertRaisesRegex(StepFailed, "analog.0: inputs changed"):
                tight.verify_active_inputs(repaired, publishing=True)
            # An external parent must not excuse a changed local producer or SDC.
            routed.input_digest = None
            with self.assertRaisesRegex(StepFailed, "digital.0: inputs changed"):
                tight.verify_active_inputs(repaired)
            routed.input_digest = tight.inputs["digest"]
            Path(tight.design.sdc).write_text("create_clock -period 2 clk\n")
            with self.assertRaisesRegex(StepFailed, "active run inputs changed"):
                tight.verify_active_inputs(repaired)

    def test_verified_head_also_requires_an_intact_ancestry(self):
        from sipath.scheduler import StepFailed
        with tempfile.TemporaryDirectory() as td:
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"),
                     sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False)
            self.addCleanup(f.close)
            first = f.step("first", demo.fake_step()).selected
            last = f.step("last", demo.fake_step(), parent=first).selected
            f.verify_active_inputs(last)
            first.input_digest = "different"
            with self.assertRaisesRegex(StepFailed, "first.0: inputs changed"):
                f.verify_active_inputs(last)

    def test_unmeasurable_attempt_cannot_be_selected(self):
        from sipath.scheduler import StepFailed
        with tempfile.TemporaryDirectory() as td:
            flow = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"),
                        sky130hd("/p"), os.path.join(td, "run"), demo.fake_factory(), validate_inputs=False)
            self.addCleanup(flow.close)
            with unittest.mock.patch.object(flow, "_measured_input_digest", return_value=None):
                with self.assertRaisesRegex(StepFailed, "could not be verified"):
                    flow.step("place", demo.fake_step(), score="setup_wns")
            self.assertIsNone(flow.head)
            self.assertEqual(flow.attempts[-1].status, "failed")

    def test_fork_refuses_files_changed_since_they_were_written(self):
        """#104: an attempt in the chain whose files differ from what it wrote (an edited SPEF, a truncated GDS)
        is refused: the fork would reuse them as they are, where a resume runs that attempt again."""
        with tempfile.TemporaryDirectory() as td:
            orig = os.path.join(td, "orig")
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), orig,
                     demo.fake_factory(), validate_inputs=False)
            a = f.step("a", demo.fake_step(), score="setup_wns")
            p = f.step("p", demo.fake_step(), parent=a.selected, score="setup_wns")
            spef = os.path.join(a.selected.dir, "fake.spef")
            with open(spef, "w") as fh:
                fh.write("*C_UNIT 1 PF\n")
            a.selected.outputs["spef"] = spef
            from sipath.scheduler import artifact_digests
            a.selected.artifacts = artifact_digests(a.selected)
            with open(spef, "w") as fh:
                fh.write("*C_UNIT 1 FF\n")
            with self.assertRaisesRegex(ValueError, rf"fork: {a.selected.id}: files differ from what it wrote: "
                                                    r"\['fake.spef'\]"):
                f.fork(p.selected.id, os.path.join(td, "fork"))
            self.assertFalse(os.path.exists(os.path.join(td, "fork")))
            with open(spef, "w") as fh:
                fh.write("*C_UNIT 1 PF\n")
            self.assertEqual(f.fork(p.selected.id, os.path.join(td, "fork")).head.id, p.selected.id)

    def test_fork_from_a_rejected_attempt(self):
        import hashlib
        from sipath import mcp_server
        with tempfile.TemporaryDirectory() as td:
            orig = os.path.join(td, "orig")
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), orig,
                     demo.fake_factory(), validate_inputs=False)
            a = f.step("a", demo.fake_step(), score="setup_wns")
            p = f.step("p", demo.fake_step(), parent=a.selected, variants=[{"k": 0}, {"k": 1}], score="setup_wns")
            rejected = next(x for x in p.attempts if x.status == "rejected")

            def digest():
                with open(os.path.join(orig, "graph.json"), "rb") as fh:
                    return hashlib.sha256(fh.read()).hexdigest()
            before = digest()
            g = f.fork(rejected.id, os.path.join(td, "fork"))
            head = g.steps["p"].selected
            self.assertEqual((head.id, head.status, head.forked_from), (rejected.id, "selected", f"{orig}:{rejected.id}"))
            self.assertEqual(head.checkpoint, rejected.checkpoint)  # read from the original, not copied
            r = g.step("c", demo.fake_step(), parent=head, score="setup_wns")
            self.assertTrue(r.selected.dir.startswith(os.path.join(td, "fork")))
            self.assertEqual(digest(), before)  # the original graph is byte-identical
            self.assertEqual(rejected.status, "rejected")
            fg = _read_json(os.path.join(td, "fork", "graph.json"))
            self.assertEqual(fg["provenance"]["forked_from"], {"run": orig, "attempt": rejected.id})
            g2 = Flow(f.design, f.pdk, os.path.join(td, "fork"), demo.fake_factory(), validate_inputs=False,
                      resume=True)  # the fork resumes like any run
            self.assertEqual(g2.steps["c"].selected.parent.id, rejected.id)
            for bad, msg in (("nope.0", "no attempt"), (rejected.id, "already holds a run")):
                with self.assertRaisesRegex(ValueError, msg):
                    f.fork(bad, os.path.join(td, "fork"))
            with self.assertRaisesRegex(ValueError, "its own directory"):
                f.fork(rejected.id, os.path.join(orig, "inside"))
            s = mcp_server.Server(emit=lambda m: None)
            s.runs["r1"] = {"flow": f, "design": "fake", "job": None}
            out = s.fork_run("r1", rejected.id, os.path.join(td, "fork2"))
            self.assertEqual(out["recorded_steps"]["p"], rejected.id)
            self.assertIn(out["run_id"], s.runs)


class RunThatCannotStart(unittest.TestCase):
    """A run that cannot start says why in one line, and the plan says it before (#465)."""

    def cli(self, *argv):
        import contextlib
        import io
        from sipath import __main__
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            return __main__.main(list(argv)), err.getvalue()

    def test_no_openroad(self):
        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.dict(
                os.environ, {"SIPATH_RUNTIME": "native", "SIPATH_TOOLS_ROOT": td, "SIPATH_OPENROAD": ""}), \
                unittest.mock.patch.object(shutil, "which", return_value=None):
            odb = os.path.join(td, "a.odb")
            open(odb, "w").close()
            for argv in (("run", "gcd8", f"{td}/run"), ("harden", "gcd8", f"{td}/out", f"{td}/wd"), ("render", odb),
                         ("draw", odb)):
                with self.subTest(command=argv[0]):
                    code, said = self.cli(*argv)
                    self.assertEqual((code, said.count("\n")), (1, 1), said)
                    self.assertIn("OpenROAD not available (runtime native)", said)
                    self.assertIn("sipath doctor", said)

    def test_missing_inputs_are_named_and_other_missing_files_still_raise(self):
        from sipath.design import MissingInput
        with tempfile.TemporaryDirectory() as td:
            with unittest.mock.patch("sipath.designfile.run", side_effect=MissingInput("missing input files:\n  a.v")):
                self.assertEqual(self.cli("run", "gcd8", td), (1, "sipath run: missing input files:\n  a.v\n"))
            with unittest.mock.patch("sipath.designfile.run", side_effect=FileNotFoundError("a bug")), \
                    self.assertRaisesRegex(FileNotFoundError, "a bug"):
                self.cli("run", "gcd8", td)

    def test_unknown_design(self):
        for argv in (("run", "gcd9"), ("run", "gcd9", "--plan"), ("harden", "gcd9", "out")):
            with self.subTest(argv=argv):
                code, said = self.cli(*argv)
                self.assertEqual(code, 2)
                self.assertIn("no design file or example named 'gcd9'", said)

    def test_the_plan_applies_the_rules_of_the_run(self):
        import yaml
        from sipath import designfile
        examples = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")
        with open(os.path.join(examples, "gcd8.yaml")) as f:
            good = yaml.safe_load(f)
        good.update(rtl=[f"{examples}/rtl/gcd8.v"], sdc=f"{examples}/rtl/gcd8.sdc")
        for change, words in (({}, None), ({"core_utilization": None}, "macro mode needs"),
                              ({"core_utilization": 35}, "core_utilization must be in (0, 1)"),
                              ({"analog_shield": ["a"]}, "analog_shield names nets"),
                              ({"core_utilization": None, "flow": [{"step": "nosuch"}]}, "macro mode needs")):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as td:
                path = os.path.join(td, "d.yaml")
                with open(path, "w") as f:
                    yaml.safe_dump({k: v for k, v in {**good, **change}.items() if v is not None}, f)
                problems = designfile.plan(path)["problems"]
                if words is None:
                    self.assertEqual(problems, [])
                    continue
                self.assertEqual(sum(words in x for x in problems), 1, problems)
                with self.assertRaisesRegex(FileNotFoundError, re.escape(words)):
                    designfile.load(path)[0].validate()


class ExecutableDocs(unittest.TestCase):
    """Check YAML, Python syntax and CLI examples. Plan shipped designs and the reader's first recipe."""

    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def blocks(self, lang):
        import glob
        import re
        out = []
        guides = sorted(glob.glob(os.path.join(self.ROOT, "docs", "**", "*.md"), recursive=True))
        for path in [os.path.join(self.ROOT, "README.md"), *guides]:
            with open(path) as fh:
                text = fh.read()
            for m in re.finditer(r"```" + lang + r"\n(.*?)```", text, re.S):
                out.append((os.path.relpath(path, self.ROOT), text[:m.start()].count("\n") + 1, m.group(1)))
        return out

    def test_yaml_blocks_are_valid_designs_or_flows(self):
        import yaml
        from sipath import designfile, schema, steps
        from sipath.scheduler import chain_problems
        checked = 0
        for f, line, body in self.blocks("yaml"):
            where = f"{f}:{line}"
            data = yaml.safe_load(body)
            if isinstance(data, dict) and {"name", "top"} <= set(data):
                schema.validate(data, required=True)  # raises on a wrong key, type or missing field
            flow = data if isinstance(data, list) else (data or {}).get("flow") if isinstance(data, dict) else None
            if not flow:
                continue
            chain = []
            for item in flow:
                ref = item.get("fn", item["step"])
                if ":" in ref or ref not in steps.STEPS:  # a user's step by import path: names a function
                    self.assertIn(":", ref, f"{where}: unknown step {ref!r}")
                    continue
                steps.check_params(ref, item.get("variants"))
                chain.append((item["step"], steps.STEPS[ref], item.get("variants")))
            if chain and chain[0][0] in ("synth", "floorplan"):  # a whole flow: its prerequisites hold
                root = set() if chain[0][0] == "synth" else {"netlist"}
                self.assertEqual(chain_problems(root, chain), [], where)
            checked += 1
        self.assertGreater(checked, 10)

    def test_python_blocks_compile(self):
        found = self.blocks("python")
        self.assertTrue(found)
        for f, line, body in found:
            compile(body, f"{f}:{line}", "exec")

    def test_first_recipe_plans_from_checkout_root(self):
        import shlex
        import subprocess
        from pathlib import Path
        import yaml

        guide = os.path.join("docs", "examples.md")
        design = next(body for f, _, body in self.blocks("yaml") if f == guide)
        commands = next(body for f, _, body in self.blocks("bash") if f == guide)
        plan = shlex.split(commands.splitlines()[0])
        self.assertEqual(plan, ["python3", "-m", "sipath", "run", "my_gcd8.yaml", "runs/my-gcd8", "--plan"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rtl = Path("sipath/examples/rtl")
            (root / rtl).mkdir(parents=True)
            for name in ("gcd8.v", "gcd8.sdc"):
                shutil.copyfile(Path(self.ROOT) / rtl / name, root / rtl / name)
            (root / "my_gcd8.yaml").write_text(design)
            # Check the reader's input paths even on CI runners without a PDK.
            data = yaml.safe_load(design)
            for path in [*data["rtl"], data["sdc"]]:
                self.assertFalse(Path(path).is_absolute(), path)
                self.assertTrue((root / path).is_file(), path)
            r = subprocess.run([sys.executable, *plan[1:]], cwd=root,
                               env=dict(os.environ, PYTHONPATH=self.ROOT),
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("plan for gcd8", r.stdout)

    def run_documented_plan(self, args, cwd):
        import subprocess
        plan = [] if "--plan" in args else ["--plan"]
        return subprocess.run([sys.executable, "-m", "sipath", "run", *plan, *args],
                              env=dict(os.environ, PYTHONPATH=self.ROOT), cwd=cwd,
                              capture_output=True, text=True, timeout=120)

    def test_ciel_is_pinned_to_the_version_ci_uses(self):
        import subprocess
        if not shutil.which("git"):
            self.skipTest("no git")
        found = subprocess.run(["git", "-C", self.ROOT, "grep", "-lE", "pip.*install.*[^a-z]ciel", "--",
                                ":!sipath/tests", ":!sipath/harnesses/sources"], capture_output=True, text=True)
        if found.returncode > 1:  # 1: no match
            self.skipTest("not a git checkout")
        files = found.stdout.split()
        self.assertIn(".github/workflows/live.yml", files)
        for f in files:
            with open(os.path.join(self.ROOT, f)) as fh:
                for line in fh:
                    if re.search("pip.*install.*[^a-z]ciel", line):
                        self.assertRegex(line, r"ciel==2\.6\.1\b", f)

    def test_documented_plan_rejects_unknown_example_and_options(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(self.run_documented_plan(["gcd8"], td).returncode, 0)
            for args in (["gcd8_macro_route_search__typo"], ["gcd8", "runs/demo", "--no-such-flag"]):
                with self.subTest(args=args):
                    self.assertNotEqual(self.run_documented_plan(args, td).returncode, 0)

    def test_documented_commands_exist_and_run_commands_plan(self):
        import re
        import shlex
        from pathlib import Path
        with open(os.path.join(self.ROOT, "sipath", "__main__.py")) as fh:
            main = fh.read()
        known = set(re.findall(r'cmd == "([a-z-]+)"', main)) | {"draw", "render"}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        # Run the printed paths and switches in isolation. Only the reader's
        # first recipe needs a fixture. Unknown names go to the real CLI.
        (root / "sipath").mkdir()
        (root / "sipath/examples").symlink_to(Path(self.ROOT) / "sipath/examples", target_is_directory=True)
        guide = os.path.join("docs", "examples.md")
        (root / "my_gcd8.yaml").write_text(next(body for f, _, body in self.blocks("yaml") if f == guide))
        planned = 0
        for f, line, body in self.blocks("bash") + self.blocks("sh"):
            for ln in body.replace("\\\n", " ").splitlines():
                ln = ln.split("  #")[0].strip()
                m = re.search(r"(?:python3 -m sipath|^sipath) ([a-z-]+)(.*)", ln)
                if not m or ln.startswith("#"):
                    continue
                self.assertIn(m.group(1), known, f"{f}:{line}: `sipath {m.group(1)}` is not a command")
                if m.group(1) != "run":
                    continue
                r = self.run_documented_plan(shlex.split(m.group(2)), root)
                self.assertEqual(r.returncode, 0, f"{f}:{line}: {ln}\\n{r.stdout[-800:]}{r.stderr[-800:]}")
                self.assertIn("plan for", r.stdout)
                planned += 1
        self.assertGreater(planned, 3)
        for f in ("README.md", "docs/README.md", "docs/troubleshooting.md"):  # the commands in the text
            with open(os.path.join(self.ROOT, f)) as fh:
                inline = re.findall(r"`(?:python3 -m )?sipath ([a-z][a-z-]*)", re.sub(r"```.*?```", "", fh.read(), flags=re.S))
            self.assertTrue(inline, f)
            self.assertLessEqual(set(inline), known, f)


class BenchmarkRecords(unittest.TestCase):
    """B3.1: the documentation's benchmark tables are written from records, and each record says where its numbers
    came from (metrics under names that say what they measure, verdict, toolchain, machine, inputs)."""

    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def setUp(self):
        sys.path.insert(0, os.path.join(self.ROOT, "bench"))

    def test_tables_match_their_records(self):
        import tables
        for doc in sorted(set(tables.DOCS.values())):
            with open(os.path.join(self.ROOT, doc)) as fh:
                text = fh.read()
            self.assertEqual(text, tables.render(text), f"{doc}: a generated table is stale (python3 bench/tables.py)")
        for name, doc in tables.DOCS.items():  # every table is in its document
            with open(os.path.join(self.ROOT, doc)) as fh:
                self.assertIn(f"<!-- table:{name} -->", fh.read(), name)

    def test_every_record_is_complete(self):
        import records
        recs = records.load()
        self.assertGreater(len(recs), 20)
        for r in recs:
            for k in ("kind", "design", "flow", "measured", "metrics", "toolchain", "machine", "inputs", "backfilled"):
                self.assertIn(k, r, r["_file"])
            self.assertTrue(r["toolchain"].get("orfs", "").count("@sha256:"), r["_file"])  # pinned
            self.assertTrue(r["machine"].get("cores"), r["_file"])
            self.assertFalse({"wns_ns", "wirelength_um", "hpwl"} & set(r["metrics"]), r["_file"])  # say what it is
            if r["flow"] != "orfs" and (r.get("source") or "").endswith(("/run",)) or r["kind"] == "fallback":
                self.assertIn(r["verification"]["execution"], ("completed", "failed", "cancelled", "budget"),
                              r["_file"])  # a run graph backs it: its verdict is recorded
                self.assertIn("commit", r["sipath"], r["_file"])
            elif r["flow"] != "orfs":  # no graph of its own (a directory resumed later): said so
                self.assertTrue(r["metrics"].get("note"), r["_file"])
            if r["metrics"].get("exit"):  # a run that failed says why
                if r.get("outcome") == "completed":  # completed, verification failed (exit 1): the checks say why
                    self.assertTrue((r.get("verification") or {}).get("failed"), r["_file"])
                else:
                    self.assertTrue(r.get("failure"), r["_file"])
            gaps = r.get("provenance_gaps") or []
            if r["flow"] != "orfs" and not (r.get("sipath") or {}).get("commit"):  # an unknown commit is said
                self.assertTrue(any(g.startswith("sipath.commit") for g in gaps), r["_file"])
            if r.get("inputs") == {} and "inputs_note" not in r:
                self.assertIn("inputs: unknown", gaps, r["_file"])
            if r["kind"] == "repeat":  # what the configuration set is recorded, not read from a later default
                eff = {**(r.get("overrides") or {}).get("synth", {}),
                       **{k.split(".", 1)[1]: v for k, v in (r.get("effective") or {}).items() if k.startswith("synth.")}}
                self.assertIn("synth_fallback", eff, r["_file"])


class BoundedSearch(unittest.TestCase):
    """B3.2: keep the best k attempts (and the baseline) through later steps and decide on the later result."""

    @staticmethod
    def place(ctx):
        ctx.metrics["wns"] = float(ctx.params.get("d", 0))  # by its own score, more is better here

    @staticmethod
    def route(ctx):
        a = ctx.parent
        while a is not None and not a.step.startswith("place"):
            a = a.parent
        d = a.params.get("d", 0)
        if d == 2 and ctx.params.get("fail_d2"):
            raise RuntimeError("router gave up")
        ctx.metrics["wns"] = -float(d)  # ... but the best placement routes worst: the baseline wins

    def items(self, route_variants=None, **place_opts):
        from sipath import demo
        return [("place", "place", self.place, {"step": "place", "variants": [{}, {"d": 1}, {"d": 2}, {"d": 3}],
                                                 "score": "setup_wns", **place_opts}),
                ("route", "route", self.route, {"step": "route", "score": "setup_wns",
                                                **({"variants": route_variants} if route_variants else {})}),
                ("sign", "sign", demo.fake_step(), {"step": "sign", "score": "setup_wns"})]

    def flow(self, td):
        return Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                    demo.fake_factory(), validate_inputs=False)

    def test_adaptive_rounds_on_retained_branches_and_verification_tail_resume(self):
        from sipath import designfile, registry
        seen = []

        def propose(flow, selected, options):
            flow.proposals_seen.append(selected.id)
            return [({"density": 0.60}, "alternate placement")]

        def refine(ctx):
            ctx.metrics.update(wns=1.0, grt_overflow=0,
                               heatmap_placement_hot_share=0.1 if ctx.params.get("density") else 0.5)

        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.dict(registry.ADAPTERS, place=propose):
            items = self.verified_items(verify_at="signoff", failing=())
            for name, pos in (("refine", 1), ("finalize", 3)):
                items.insert(pos, (name, "place", refine, {"step": name, "adapt": {"rounds": 1}}))
            for resume in (False, True):
                f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"),
                         sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False, resume=resume)
                try:
                    f.proposals_seen = seen  # instrumentation is outside the policy closure
                    designfile.run_items(f, items)
                    self.assertEqual(len(seen), 4)  # three retained placements and the first finalist
                    for step in ("refine", "refine@place.0", "refine@place.2", "finalize@place.0"):
                        run = f.steps[step]
                        self.assertEqual(len(run.rounds), 1)
                        self.assertEqual(run.selected.params, {"density": 0.60})
                        self.assertEqual(run.selected.adapted_from, step + ".0")
                    self.assertEqual(f.decisions[-1]["winner"], "signoff@place.0.0")
                finally:
                    f.close()

    def test_the_baseline_can_win_downstream(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            designfile.run_items(f, self.items(keep=2, decide_at="route"))
            self.assertEqual(f.steps["place"].selected.id, "place.3")
            self.assertEqual(f.steps["place"].kept, ["place.3", "place.2", "place.0"])  # best 2, then the baseline
            self.assertEqual({a.id: a.status for a in f.steps["place"].attempts},
                             {"place.0": "kept", "place.1": "rejected", "place.2": "kept", "place.3": "selected"})
            self.assertTrue({"route", "route@place.2", "route@place.0"} <= set(f.steps))
            d = f.decisions[-1]
            self.assertEqual((d["at"], d["winner"]), ("route", "route@place.0.0"))
            self.assertEqual(f.steps["sign"].selected.parent.id, "route@place.0.0")  # continues from the winner
            g = _read_json(os.path.join(td, "graph.json"))
            self.assertEqual(g["decisions"][-1]["winner"], "route@place.0.0")
            self.assertEqual(g["steps"]["place"]["kept"], ["place.3", "place.2", "place.0"])

    def test_resuming_again_after_an_edit_keeps_the_baseline_and_the_decision(self):
        """#780: a graph that holds stale attempts lists two baselines, and only one of them ran on these inputs."""
        import copy
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            sdc = os.path.join(td, "x.sdc")
            design = Design("fake", "fake", os.path.join(td, "x.v"), sdc, "macro", floorplan_def=os.path.join(td, "x.def"))
            for p in (design.netlist, design.floorplan_def):
                open(p, "w").close()

            def clock(period):
                with open(sdc, "w") as out:
                    out.write(f"create_clock -period {period} [get_ports clk]\n")

            def run(resume=True):
                f = Flow(copy.deepcopy(design), sky130hd("/p"), os.path.join(td, "run"), demo.fake_factory(),
                         validate_inputs=False, resume=resume)
                try:
                    before = {a.id for a in f.attempts}
                    items = self.items(keep=2, decide_at="route", decide_score="setup_wns")
                    designfile.run_items(f, items)
                    place, d = f.steps["place"], f.decisions[-1]
                    self.assertEqual({a.status for a in place.attempts}, {"selected", "kept", "rejected"})
                    return ({"kept": place.kept, "decision": d, "head": f.head.id, "wns": f.head.metrics["wns"]},
                            {a.id for a in f.attempts} - before)
                finally:
                    f.close()
            clock(10)
            first, _ = run(resume=False)
            self.assertEqual((first["kept"], first["decision"]["winner"]),
                             (["place.3", "place.2", "place.0"], "route@place.0.0"))
            for period in (9, 8):  # a second edit leaves two stale baselines
                clock(period)
                edited, new = run()
                base = {9: 4, 8: 8}[period]
                self.assertIn(f"place.{base}", new)
                self.assertEqual(edited["kept"], [f"place.{base + 3}", f"place.{base + 2}", f"place.{base}"])
                self.assertEqual(edited["decision"]["winner"], f"route@place.{base}.0")
                for _ in range(3):
                    self.assertEqual(run(), (edited, set()))  # nothing ran, and nothing was decided again

    def test_the_baseline_is_found_again_when_its_parameters_hold_a_tuple(self):
        """graph.json gives a tuple back as a list: the resumed search has to know its baseline all the same."""
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            got = []
            for resume in (False, True):
                f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                         demo.fake_factory(), validate_inputs=False, resume=resume)
                try:
                    items = self.items(keep=2, decide_at="route")
                    items[0][3]["variants"] = [{"d": 0, "box": (1, 2)}, {"d": 1}, {"d": 2}, {"d": 3}]
                    designfile.run_items(f, items)
                    got.append((f.steps["place"].kept, f.decisions[-1]["winner"], len(f.attempts)))
                finally:
                    f.close()
            self.assertEqual(got[0][:2], (["place.3", "place.2", "place.0"], "route@place.0.0"))
            self.assertEqual(got[1], got[0])

    signoff_sleep = 0.0

    def verified_items(self, failing=(0,), raise_on_fail=True, **opts):
        """place -> route (ranked there: the baseline first, then d=2, then d=3) -> signoff, which fails for the
        placements in ``failing`` (raising, as fail_on_violation does, or with a failed report) -> views."""
        def signoff(ctx):
            a = ctx.parent
            while not a.step.startswith("place"):
                a = a.parent
            bad = a.params.get("d", 0) in failing
            rpt = ctx.path("signoff.json")
            _write_json(rpt, {"pass": not bad, "checks": ["drc", "setup"], "required": ["drc", "setup"],
                              "failures": ["setup: -0.3 ns"] if bad else []})
            if bad and raise_on_fail:
                raise RuntimeError("signoff failed: setup")
            ctx.outputs.update(signoff=rpt, check_only="signoff")
            ctx.metrics.update(wns=0.0, signoff_pass=not bad, cell_area_um2=100.0 + a.params.get("d", 0))
            if self.signoff_sleep:
                import time
                time.sleep(self.signoff_sleep)
        from sipath import demo
        place, route, _ = self.items(keep=2, decide_at="route", **opts)
        views = demo.fake_step()
        views.layout_read_only = True
        return [place, route, ("signoff", "signoff", signoff, {"step": "signoff"}),
                ("views", "views", views, {"step": "views"})]

    def test_verified_search_never_promotes_a_declined_selector_candidate(self):
        from sipath import designfile
        from sipath.scheduler import StepFailed
        for rank_at in ("route", "signoff"):
            for eligible in (False, True):
                with self.subTest(rank_at=rank_at, eligible=eligible), tempfile.TemporaryDirectory() as td:
                    f = self.flow(td)
                    self.addCleanup(f.close)
                    items = self.verified_items(failing=(0,) if eligible else (), raise_on_fail=False,
                                                verify_at="signoff")
                    items[0][3].update(decide_score="synth_select", decide_at=rank_at)
                    idx = 1 if rank_at == "route" else 2
                    name, ref, original, opts = items[idx]

                    def measure(ctx):
                        original(ctx)
                        placed = ctx.parent if idx == 1 else ctx.parent.parent
                        if eligible and not placed.params.get("d"):
                            ctx.metrics["synth_area_um2"] = 10

                    items[idx] = name, ref, measure, opts
                    with self.assertRaisesRegex(StepFailed, "no branch accepted by synth_select"):
                        designfile.run_items(f, items)
                    decision = f.decisions[-1]
                    self.assertIsNone(decision["winner"])
                    self.assertFalse(decision["complete"])
                    declined = [c for c in decision["candidates"] if "declined" in c.get("detail", "")]
                    self.assertEqual(len(declined), 3 - int(eligible))
                    for candidate in declined:
                        self.assertEqual(candidate["outcome"], "unverified" if idx == 1 else "passed")

    def test_a_verified_search_takes_the_best_finalist_that_passes(self):
        """#107: the branch with the best routed score fails signoff; the next one passes and the run continues
        from it. Each branch is recorded passed, failed or unverified, with what verifying cost; the failure
        of the first is handled (the run's execution completed)."""
        from sipath import designfile, verdict
        for raise_on_fail in (True, False):
            with self.subTest(raise_on_fail=raise_on_fail), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                designfile.run_items(f, self.verified_items(raise_on_fail=raise_on_fail, verify_at="signoff"))
                d = f.decisions[-1]
                self.assertEqual((d["at"], d["ranked_at"], d["verified"], d["complete"]),
                                 ("signoff", "route", True, True))
                self.assertEqual([(c["attempt"], c["outcome"]) for c in d["candidates"]],
                                 [("route@place.0.0", "failed"), ("route@place.2.0", "passed"),
                                  ("route.0", "unverified")])
                self.assertEqual(d["winner"], "signoff@place.2.0")
                self.assertIn("setup", d["candidates"][0]["detail"])
                self.assertIn("attempt_seconds", d["spent"])
                self.assertEqual(f.steps["views"].selected.parent.id, "signoff@place.2.0")
                self.assertNotIn("signoff@place.3", f.steps)  # the third was never verified
                v = verdict.verify(_read_json(os.path.join(td, "graph.json")))
                self.assertEqual(v["execution"], "completed")
                self.assertNotIn("setup", [c for c, x in v["checks"].items() if x["status"] == "failed"])

    def test_verified_search_honors_required_plugin_results(self):
        from sipath import designfile
        from sipath.scheduler import StepFailed
        for limit in (1, 2):
            with self.subTest(finalists=limit), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                items = self.verified_items(failing=(), verify_at="signoff", finalists=limit)
                name, ref, original, options = items[2]

                def audit(ctx):
                    original(ctx)
                    best = ctx.parent.parent.params.get("d", 0) == 0
                    ctx.outputs["checks"] = {"scan": {"status": "failed" if best else "passed"},
                                              "info": {"status": "failed", "required": False}}

                items[2] = name, ref, audit, options
                if limit == 1:
                    with self.assertRaisesRegex(StepFailed, "no finalist passed"):
                        designfile.run_items(f, items)
                    self.assertFalse(f.decisions[-1]["complete"])
                else:
                    designfile.run_items(f, items)
                    self.assertEqual(f.decisions[-1]["winner"], "signoff@place.2.0")
                candidate = f.decisions[-1]["candidates"][0]
                self.assertEqual(candidate["outcome"], "failed")
                self.assertIn("scan", candidate["detail"])

    def test_verified_search_checks_foundry_results_before_promotion(self):
        from sipath import designfile, verdict
        from sipath.scheduler import StepFailed

        def foundry(ctx):
            a = ctx.parent
            while not a.step.startswith("place"):
                a = a.parent
            status = "pass" if a.params.get("d") else ctx.params["status"]
            ctx.outputs["precheck"] = {"pass": status != "fail", "checks": {"lvs": {"status": status}},
                                       "options": {"skip": ctx.params.get("skip", [])}}
            ctx.metrics.update(wns=0.0, precheck_pass=status != "fail")
        foundry.layout_read_only = True

        for mode, limit, winner in (("fail", 2, 2), ("skip", 2, 2), ("optional", 2, 0),
                                    ("fail", 1, None), ("rerun", 2, 0), ("later_skip", 2, 2)):
            with self.subTest(mode=mode, limit=limit), tempfile.TemporaryDirectory() as td:
                items = self.verified_items(failing=(), verify_at="proof", finalists=limit)[:3]

                def check(name, state, skip=False):
                    params = {"status": state, "skip": ["lvs"] if skip else [], "fail_on_violation": False}
                    return name, "precheck", foundry, {"step": name, "score": "setup_wns", "variants": [params]}

                items.append(check("pc", "skip" if mode in ("optional", "skip") else "fail", mode == "optional"))
                if mode in ("rerun", "later_skip"):
                    items.append(check("again", "pass" if mode == "rerun" else "skip", True))
                items.append(("proof", "timing", items[2][2], {"step": "proof"}))
                for resume in (False, True):
                    flow = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"),
                                sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False, resume=resume)
                    self.addCleanup(flow.close)
                    if winner is None:
                        with self.assertRaisesRegex(StepFailed, "no finalist passed"):
                            designfile.run_items(flow, items)
                    else:
                        designfile.run_items(flow, items)
                        self.assertEqual(flow.head.id, f"proof@place.{winner}.0")
                        self.assertIn("precheck:lvs", verdict.layout_verdict(flow.head)["by_check"])
                    if winner != 0:
                        self.assertIn("precheck:lvs", flow.decisions[-1]["candidates"][0]["detail"])
                    flow.close()

    def test_scoped_search_can_finish_required_checks_after_verify_at(self):
        """An early check can be renewed by full signoff or the same check step under another alias."""
        from sipath import designfile, verdict
        from sipath.scheduler import StepFailed

        def report(ctx):
            checks = ctx.params.get("checks", ["setup", "drc", "lvs"])
            required = [c for c in checks if c in ctx.params.get("require", checks)]
            path = Verdict().signoff(ctx.dir, "profile", checks=checks, required=required)
            ctx.outputs.update(check_only="signoff", signoff=path)
            ctx.metrics.update(wns=0.0, signoff_pass=True)

        def scan(ctx):
            ctx.outputs.update(check_only="scan", checks={"scan": {"status": "passed",
                                                                    "required": ctx.params.get("required", True)}})
            ctx.metrics["wns"] = 0.0

        def step(name, ref, fn, **params):
            return name, ref, fn, {"step": name, "variants": [params], "score": "setup_wns"}

        timing = step("early", "timing", report, checks=["setup"])
        edit = step("fill", "fill", demo.fake_step(delay=0))
        profile = step("audit", "signoff", report, checks=["drc", "lvs"])
        full = step("full", "signoff", report)
        before = step("before", "scan", scan)
        after = step("after", "scan", scan)
        mixed = step("mixed", "signoff", report)
        mixed[3]["variants"].append({"checks": ["drc", "lvs"]})
        for case, first, at, rest, ok in (
                ("profile then full", timing, profile, [full], True),
                ("scan rerun", before, full, [after], True),
                ("already current", timing, full, [], True),
                ("missing setup", timing, profile, [], False),
                ("one variant omits setup", timing, profile, [mixed], False),
                ("advisory setup", timing, profile, [step("later", "signoff", report, require=["drc"])], False),
                ("missing scan", before, full, [], False),
                ("advisory scan", before, full, [step("after", "scan", scan, required=False)], False)):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                self.addCleanup(f.close)
                items = self.items(keep=2, decide_at="route", verify_at=at[0])[:2] + [first, edit, at, *rest]
                if not ok:
                    with self.assertRaisesRegex(StepFailed, "no finalist passed"):
                        designfile.run_items(f, items)
                    self.assertIsNone(f.decisions[-1]["winner"])
                    continue
                designfile.run_items(f, items)
                self.assertEqual(f.decisions[-1]["winner"], at[0] + "@place.0.0")
                self.assertTrue(verdict.layout_verdict(f.head)["pass"])
                self.assertFalse(any(c["status"] == "stale" and c["required"]
                                     for c in f.verification()["checks"].values()))
                if rest:
                    self.assertFalse(verdict.layout_verdict(f.head.parent)["pass"])

    def test_deferred_step_check_must_really_run_as_required(self):
        from sipath import designfile, verdict

        def scan(ctx):
            required = ctx.parent.step.startswith("route")
            ctx.outputs.update(check_only="scan", checks={"scan": {"status": "passed", "required": required}})
            ctx.metrics["wns"] = 0.0

        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            self.addCleanup(f.close)
            items = self.verified_items(failing=(), verify_at="signoff")
            def audit(ctx):
                ctx.outputs.update(check_only="signoff", signoff=Verdict().signoff(ctx.dir, "full"))
                ctx.metrics.update(wns=0.0, signoff_pass=True)
            steps = [("before", "scan", scan, {}), ("fill", "fill", demo.fake_step(delay=0), {}),
                     ("signoff", "signoff", audit, {}), ("after", "scan", scan, {})]
            designfile.run_items(f, items[:2] + steps)
            self.assertTrue(f.decisions[-1]["complete"])
            self.assertEqual(f.verification()["checks"]["scan"]["status"], "stale")
            self.assertFalse(verdict.layout_verdict(f.head)["pass"])

    def test_verified_search_continues_after_damaged_step_evidence(self):
        from pathlib import Path
        from sipath import designfile, verdict
        for damage in ("changed", "missing", None):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                items = self.verified_items(failing=(), verify_at="signoff")
                name, ref, route, options = items[1]

                def with_evidence(ctx):
                    route(ctx)
                    path = ctx.path("scan.log")
                    Path(path).write_text("PASS")
                    ctx.outputs["checks"] = {"scan": {"status": "passed", "evidence": path}}

                items[1] = name, ref, with_evidence, options
                name, ref, signoff, options = items[2]

                def audit(ctx):
                    signoff(ctx)
                    if damage and ctx.parent.parent.params.get("d", 0) == 0:
                        path = Path(ctx.parent.outputs["checks"]["scan"]["evidence"])
                        if damage == "missing":
                            path.unlink()
                        else:
                            path.write_text("FAIL")

                items[2] = name, ref, audit, options
                designfile.run_items(f, items)
                decision = f.decisions[-1]
                first = decision["candidates"][0]
                self.assertEqual(first["outcome"], "failed" if damage else "passed")
                if damage:
                    self.assertIn("evidence " + damage, first["detail"])
                self.assertEqual(decision["winner"], "signoff@place.2.0" if damage else "signoff@place.0.0")
                self.assertEqual(f.verification()["checks"]["scan"]["status"], "passed")
                self.assertTrue(verdict.layout_verdict(f.head)["pass"])
                f.close()

    def test_a_verified_search_with_no_passing_finalist_fails_and_says_so(self):
        from sipath import designfile, verdict
        from sipath.scheduler import StepFailed
        for opts, outcomes in (({}, ["failed", "failed", "failed"]),
                               ({"finalists": 1}, ["failed", "unverified", "unverified"])):
            with self.subTest(**opts), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                with self.assertRaisesRegex(StepFailed, "no finalist passed"):
                    designfile.run_items(f, self.verified_items(failing=(0, 2, 3), verify_at="signoff", **opts))
                d = f.decisions[-1]
                self.assertEqual(([c["outcome"] for c in d["candidates"]], d["complete"], d["winner"]),
                                 (outcomes, False, None))
                self.assertEqual(verdict.verify(_read_json(os.path.join(td, "graph.json")))["execution"], "failed")

    def test_a_verified_search_resumes_without_running_again(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            designfile.run_items(self.flow(td), self.verified_items(verify_at="signoff"))
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                     demo.fake_factory(), validate_inputs=False, resume=True)
            designfile.run_items(f, self.verified_items(verify_at="signoff"))
            # only the finalist whose signoff failed runs again (a failed attempt is never reused)
            self.assertEqual([a.id for a in f.attempts if not a.resumed], ["signoff@place.0.0"])
            self.assertEqual(f.decisions[-1]["winner"], "signoff@place.2.0")
            self.assertEqual(f.head.parent.id, "signoff@place.2.0")

    def test_ranked_at_its_checks_every_branch_counts(self):
        """#107 review: decide_at and verify_at both signoff. Every branch ran its checks before the ranking: each
        is recorded by its own verdict (none unverified), their seconds are the verification's, and a finalist
        cap, which could not hold, is refused."""
        from sipath import designfile
        self.signoff_sleep = 0.06
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            items = self.verified_items(raise_on_fail=False, verify_at="signoff")
            items[0][3].update(decide_at="signoff", decide_score="min_area")
            designfile.run_items(f, items)
            d = f.decisions[-1]
            self.assertEqual((d["at"], d["ranked_at"], d["complete"], d["winner"]),
                             ("signoff", "signoff", True, "signoff@place.2.0"))
            self.assertEqual([(c["attempt"], c["outcome"]) for c in d["candidates"]],  # by area: d=0, 2, 3
                             [("signoff@place.0.0", "failed"), ("signoff@place.2.0", "passed"),
                              ("signoff.0", "passed")])
            self.assertEqual(d["candidates"][2]["detail"], "a better-ranked branch passed")
            self.assertGreaterEqual(d["spent"]["attempt_seconds"], 0.15)  # three signoffs of 0.06 s
            self.assertEqual(f.steps["views"].selected.parent.id, "signoff@place.2.0")
        with tempfile.TemporaryDirectory() as td:
            items = self.verified_items(verify_at="signoff", finalists=1)
            items[0][3].update(decide_at="signoff")
            with self.assertRaisesRegex(ValueError, "finalists caps the branches checked after decide_at"):
                designfile.run_items(self.flow(td), items)

    def test_unmeasured_verified_candidates_cannot_win(self):
        from sipath import designfile
        from sipath.scheduler import StepFailed
        for rank_at in ("route", "signoff"):
            for fails in (True, False):
                with self.subTest(rank_at=rank_at, fails=fails), tempfile.TemporaryDirectory() as td:
                    f = self.flow(td)
                    self.addCleanup(f.close)
                    items = self.verified_items(failing=(0,) if fails else (), raise_on_fail=False,
                                                verify_at="signoff")
                    items[0][3].update(decide_score="min_power", decide_at=rank_at)
                    idx = 1 if rank_at == "route" else 2
                    name, ref, original, opts = items[idx]
                    def measure(ctx):
                        original(ctx)
                        placed = ctx.parent if rank_at == "route" else ctx.parent.parent
                        if not placed.params.get("d"):
                            ctx.metrics["power_total_w"] = 0.001
                    items[idx] = name, ref, measure, opts
                    if fails:
                        with self.assertRaisesRegex(StepFailed, "no finalist with a measured min_power"):
                            designfile.run_items(f, items)
                    else:
                        designfile.run_items(f, items)
                    decision = f.decisions[-1]
                    self.assertEqual(decision["complete"], not fails)
                    self.assertEqual(decision["winner"], None if fails else "signoff@place.0.0")
                    for c in decision["candidates"][1:]:
                        self.assertIsNone(c["score"])
                        self.assertIn("ineligible", c["detail"])
                        self.assertEqual(c["outcome"], "unverified" if idx == 1 else "passed")

    def test_decide_and_rescore_with_signoff_sta(self):
        with tempfile.TemporaryDirectory() as td:
            flow = self.flow(td)
            a, b = flow.step("place", self.place, variants=[{}, {"d": 1}], score="setup_wns").attempts
            for branch, estimate, slack in ((a, 4.458, 4.323), (b, 4.467, 4.288)):
                branch.outputs["check_only"] = "signoff"
                branch.metrics.update(parasitics="placement", wns=estimate, sta_wns_ss=slack, sta_wns_tt=5.0)
            self.assertEqual(flow.rank([a, b], "setup_wns"), [(4.323, a), (4.288, b)])
            self.assertIs(flow.decide("signoff", [a, b], "setup_wns"), a)
            old = flow.decisions[-1]
            old.update(score_code="prior-policy", winner=b.id)
            self.assertIs(flow.decide("signoff", [a, b], "setup_wns"), a)
            self.assertEqual(a.metrics["wns"], 4.458)
            self.assertEqual(flow.decisions[-1]["candidates"][0]["score"], 4.323)
            for branch in (a, b):
                branch.metrics = {"parasitics": "placement", "wns": 5, "whs": 1}
            self.assertEqual(flow.rank([a, b], "setup_wns"), [(None, a), (None, b)])
            with self.assertRaisesRegex(StepFailed, "not measured there"):
                flow.decide("views", [a, b], "setup_wns")

    def test_search_without_a_winner_is_unfinished_until_it_is_decided(self):
        from sipath import designfile, verdict

        def check(ctx):
            ctx.metrics.pop("wns", None)
            ctx.outputs["check_only"] = "views"

        with tempfile.TemporaryDirectory() as td:
            def items(at):
                return [*self.items(keep=2, decide_at=at, decide_score="setup_wns")[:2],
                        ("views", "views", check, {"step": "views", "score": "constant"})]

            with unittest.mock.patch.dict("sipath.scores.SCORES", constant=lambda m: 1):
                flow = self.flow(td)
                with self.assertRaisesRegex(StepFailed, "decide at views: no branch has a setup_wns score"):
                    designfile.run_items(flow, items("views"))
                graph = flow.graph()
                self.assertEqual([(d["at"], d["winner"], d["complete"]) for d in graph["decisions"]],
                                 [("views", None, False)])
                result = verdict.verify(graph)
                self.assertEqual(result["execution"], "failed")
                self.assertTrue(any("search at views: no winner" in n for n in result["notes"]))
                flow.close()
                # Resume the same work, decided where the slack is measured.
                flow = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"),
                            td, demo.fake_factory(), validate_inputs=False, resume=True)
                designfile.run_items(flow, items("route"))
                self.assertEqual([(d["at"], d["complete"]) for d in flow.decisions], [("route", True)])
                self.assertEqual(verdict.verify(flow.graph())["execution"], "completed")
                flow.close()

    def test_nonfinite_value_scores_are_missing_in_search_and_json(self):
        import json
        from sipath import designfile, scores
        from sipath.scheduler import StepFailed
        for bad in (float("nan"), float("inf"), float("-inf")):
            self.assertIsNone(scores.finite_score((1, bad)))
            self.assertIsNone(scores.finite_score([bad, 2]))
            for mixed in (False, True):
                with self.subTest(value=bad, mixed=mixed), tempfile.TemporaryDirectory() as td:
                    flow = self.flow(td)
                    self.addCleanup(flow.close)
                    items = self.verified_items(failing=(0, 2) if mixed else (), raise_on_fail=False,
                                                verify_at="signoff")
                    items[0][3]["decide_score"] = "min_power"

                    def measure(ctx):
                        self.route(ctx)
                        valid = mixed and ctx.parent.params.get("d") != 3
                        ctx.metrics.update(power_total_w=0.0 if valid else bad, samples=[bad])

                    items[1] = "route", "route", measure, items[1][3]
                    with self.assertRaises(StepFailed):
                        designfile.run_items(flow, items)
                    decision = flow.decisions[-1]
                    self.assertIsNone(decision["winner"])
                    invalid = [c for c in decision["candidates"] if c["score"] is None]
                    self.assertEqual(len(invalid), 1 if mixed else 3)
                    self.assertTrue(all("ineligible" in c["detail"] for c in invalid))
                    if mixed:
                        self.assertEqual(decision["candidates"][0]["score"], 0)
                    json.dumps(flow.graph(), allow_nan=False)

    def test_an_objective_not_measured_where_it_ranks_declares_no_winner(self):
        """#107 review: min_power at route, where nothing measures power: no winner is declared on null scores, and
        the run's execution is failed (the decision is recorded incomplete, with why)."""
        from sipath import designfile, verdict
        from sipath.scheduler import StepFailed
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            items = self.verified_items(verify_at="signoff")
            items[0][3].update(decide_score="min_power")
            with self.assertRaisesRegex(StepFailed, "no branch has a min_power score at route.*not measured there"):
                designfile.run_items(f, items)
            d = f.decisions[-1]
            self.assertEqual((d["complete"], d["winner"], d["ranked_at"]), (False, None, "route"))
            self.assertIn("not measured there", d["reason"])
            self.assertEqual({c["outcome"] for c in d["candidates"]}, {"unverified"})
            self.assertFalse([a for a in f.attempts if a.step.startswith("signoff")])  # nothing verified on nothing
            self.assertEqual(verdict.verify(_read_json(os.path.join(td, "graph.json")))["execution"], "failed")

    def test_verify_at_needs_a_check_step_after_decide_at(self):
        from sipath import designfile
        for opts, msg in (({"verify_at": "views"}, "needs a check step"), ({"verify_at": "place"}, "needs a check"),
                          ({"finalists": 2}, "finalists needs verify_at"),
                          ({"verify_at": "signoff", "finalists": 0}, "finalists needs verify_at")):
            with self.subTest(**opts), tempfile.TemporaryDirectory() as td:
                with self.assertRaisesRegex(ValueError, msg):
                    designfile.run_items(self.flow(td), self.verified_items(**opts))

    def test_keep_intervals_include_the_decision_and_verification_steps(self):
        from sipath import designfile
        def items(inner, verify):
            names = ("place", "early", "rank", "refine", "audit", "next", "end")
            opts = {name: {} for name in names}
            opts["place"].update(keep=2, decide_at="rank", verify_at=verify)
            opts[inner].update(keep=2, decide_at="end")
            return [(n, "signoff" if n == "audit" else n, None, opts[n]) for n in names]
        for verify, occupied, free in ((None, ("early", "rank"), "refine"),
                                       ("audit", ("early", "rank", "refine", "audit"), "next")):
            for inner in occupied:
                with self.subTest(inner=inner, verify=verify), self.assertRaisesRegex(
                        ValueError, "another keep at " + inner + " overlaps"):
                    designfile.check_search(items(inner, verify))
            designfile.check_search(items(free, verify))

    def test_a_failed_branch_drops_out_and_bad_settings_are_refused(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            designfile.run_items(f, self.items(route_variants=[{"fail_d2": True}], keep=2, decide_at="route"))
            self.assertEqual([c["attempt"] for c in f.decisions[-1]["candidates"]],
                             ["route.0", "route@place.0.0"])  # place.2's branch failed at route
        for opts, msg in (({"keep": 2}, "needs decide_at"), ({"keep": 2, "decide_at": "place"}, "needs decide_at"),
                          ({"decide_at": "route"}, "need keep > 1")):
            with tempfile.TemporaryDirectory() as td:
                with self.assertRaisesRegex(ValueError, msg):
                    designfile.run_items(self.flow(td), self.items(**opts))

    @staticmethod
    def repair(ctx):
        a, passes = ctx.parent, 1
        while not a.step.startswith("place"):
            passes += 1
            a = a.parent
        branch = a.params.get("d", 0)
        if passes == 2 and branch == 2 and ctx.params.get("fail_second"):
            raise RuntimeError("second repair failed")
        ctx.metrics.update(wns=-float(branch), drv_slew=max(0, branch - passes), drv_cap=0)

    def repair_items(self, **params):
        items = self.items(keep=2, decide_at="repair")
        items[1] = ("repair", "route_repair", self.repair,
                    {"step": "repair", "score": "setup_wns",
                     "variants": [{"drv_sizing": True, "drv_passes": 3, **params}]})
        return items

    def test_each_search_branch_finishes_its_own_drv_passes(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            self.addCleanup(f.close)
            designfile.run_items(f, self.repair_items())
            self.assertEqual({n for n in f.steps if n.startswith("repair")},
                             {"repair", "repair_2", "repair_3", "repair@place.2",
                              "repair@place.2_2", "repair@place.0"})
            for name, previous in (("repair_2", "repair"), ("repair_3", "repair_2"),
                                   ("repair@place.2_2", "repair@place.2")):
                a, p = f.steps[name].selected, f.steps[previous].selected
                self.assertIs(a.parent, p)
                self.assertEqual(a.params, p.params)
            self.assertEqual({a["attempt"] for a in f.decisions[-1]["candidates"]},
                             {"repair_3.0", "repair@place.2_2.0", "repair@place.0.0"})
            self.assertEqual(f.steps["sign"].selected.parent.id, f.decisions[-1]["winner"])

    def test_rounds_zero_runs_one_repair_attempt_with_violations_left(self):
        """#126 through the scheduler: rounds 0 with slew violations left selects one repair attempt, no
        repair_2 or repair_3, and keeps its metrics."""
        from sipath import designfile

        def repair_off(ctx):
            ctx.metrics.update(wns=1.0, drv_slew=507, drv_cap=0)
            ctx.outputs["post_route_repair"] = {"rounds": [{"wns": 1.0, "whs": 0.1,
                                                            "note": "post-route timing repair off (rounds 0)"}]}
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            self.addCleanup(f.close)
            items = self.items()
            items[1] = ("repair", "route_repair", repair_off,
                        {"step": "repair", "variants": [{"drv_sizing": True, "drv_passes": 3, "rounds": 0}]})
            designfile.run_items(f, items)
            self.assertEqual([n for n in f.steps if n == "repair" or n.startswith("repair_")], ["repair"])
            self.assertEqual(len(f.steps["repair"].attempts), 1)
            self.assertEqual(f.steps["repair"].selected.metrics["drv_slew"], 507)

    def test_search_honours_drv_pass_limit_and_disabled_sizing(self):
        from sipath import designfile
        for sizing, count in ((True, 2), (False, 1)):
            with self.subTest(sizing=sizing), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                self.addCleanup(f.close)
                designfile.run_items(f, self.repair_items(drv_sizing=sizing, drv_passes=2))
                self.assertEqual(len([n for n in f.steps if n == "repair" or n.startswith("repair_")]), count)
                self.assertNotIn("repair_3", f.steps)
                last = f.steps["repair_2" if sizing else "repair"].selected
                self.assertGreater(last.metrics["drv_slew"], 0)  # bounded even with violations left
                self.assertIn(last.id, [a["attempt"] for a in f.decisions[-1]["candidates"]])

    def test_a_later_repair_failure_is_attributed_to_its_branch(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            self.addCleanup(f.close)
            designfile.run_items(f, self.repair_items(fail_second=True))
            decision = f.decisions[-1]
            self.assertEqual({a["attempt"] for a in decision["candidates"]},
                             {"repair_3.0", "repair@place.0.0"})
            # The failed extra pass is handled by the comparison, not a run-wide failure.
            failed = decision["failed_branches"]
            self.assertEqual(len(failed), 1)
            self.assertEqual((failed[0]["branch"], failed[0]["at"]), ("place.2", "repair"))
            self.assertEqual(failed[0]["attempts"], [{"id": "repair@place.2_2.0",
                             "finished_at": f.steps["repair@place.2_2"].attempts[0].finished_at}])
            self.assertNotIn("repair@place.2_3", f.steps)

    def test_later_repair_cancellation_and_budget_stop_the_search(self):
        from sipath import designfile
        from sipath.scheduler import BudgetExceeded
        from unittest.mock import patch
        for error in (StepCancelled("stopped"), BudgetExceeded("budget")):
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                self.addCleanup(f.close)
                step = f.step

                def stop(name, *args, **kwargs):
                    if name == "repair_2":
                        raise error
                    return step(name, *args, **kwargs)

                with patch.object(f, "step", side_effect=stop), self.assertRaises(type(error)):
                    designfile.run_items(f, self.repair_items())
                self.assertEqual(f.decisions, [])
                self.assertNotIn("sign", f.steps)


class GraphAncestry(unittest.TestCase):
    def test_invalid_graphs_stop_before_traversal(self):
        from sipath.scheduler import run_chain
        def node(name, parent=None):
            return dict(id=name, parent=parent)
        for why, rows in [("cycle", [node("a", "a")]),
                          ("cycle", [node("a", "b"), node("b", "a")]),
                          ("cycle", [node("a"), node("b", "b")]),
                          ("duplicate", [node("a"), node("a")]),
                          ("unknown parent", [node("a", "@external:missing")]),
                          ("unknown parent", [node("a", "b"), dict(node("e"), external=True)]),
                          ("cycle", [node("a", "missing"), node("c", "d"), node("d", "c")]),
                          ("unknown run head", [node("b")])]:
            with self.subTest(why=why, rows=rows), self.assertRaisesRegex(ValueError, why):
                run_chain(dict(head="a", attempts=rows))
        rows = [node(str(i), str(i - 1) if i else None) for i in range(1500)]
        self.assertEqual(run_chain(dict(head="1499", attempts=rows[::-1])), rows)

    def test_legacy_continuation_is_readable_but_cannot_resume(self):
        from pathlib import Path
        from sipath import report, verdict
        from sipath.scheduler import MissingPrerequisite, run_chain

        with tempfile.TemporaryDirectory() as td:
            flow = ResumeIntegrity().flow(td)
            self.addCleanup(flow.close)
            fn = demo.fake_step(delay=0)
            first = flow.step("route_digital", fn).selected
            last = flow.step("route_repair", fn, parent=first).selected
            flow.close()
            path = Path(td, "graph.json")
            g = _read_json(path)
            # Legacy graph: only the local steps and a reference to the source run.
            g["attempts"][0]["parent"] = g["steps"]["route_digital"]["parent"] = "route_analog.0"
            path.write_text(json.dumps(g))
            before = path.read_bytes()
            self.assertEqual([a["id"] for a in run_chain(g)], [first.id, last.id])
            v = verdict.verify(g)
            self.assertEqual((v["execution"], v["verification"], verdict.exit_code(v)),
                             ("completed", "inconclusive", 3))
            self.assertIn("route_analog.0", verdict.line(v))
            self.assertIn("route_analog.0", " ".join(v["notes"]))
            report.write(td)
            for ext in ("md", "html"):
                text = Path(td, "report." + ext).read_text()
                self.assertIn("INCONCLUSIVE", text)
                self.assertIn("route_analog.0", text)
            metrics = _read_json(Path(td, "metrics.json"))
            self.assertEqual(metrics["flow__verification__status"], "inconclusive")
            self.assertEqual(metrics["flow__verification__inconclusive__count"], 1)
            with self.assertRaisesRegex(MissingPrerequisite, "route_analog.0.*new workdir"):
                ResumeIntegrity().flow(td, resume=True)
            self.assertEqual(path.read_bytes(), before)
            # An ancestry gap must never hide a known failure on the surviving chain.
            g["attempts"][-1]["outputs"]["checks"] = {"required_gate": {"status": "failed"}}
            self.assertEqual(verdict.verify(g)["verification"], "failed")

    def test_refuse_self_parent_before_allocating_a_directory(self):
        with tempfile.TemporaryDirectory() as td:
            f = ResumeIntegrity().flow(td)
            self.addCleanup(f.close)
            with self.assertRaisesRegex(ValueError, "own parent"):
                f._new_attempt("route", 0, {}, types.SimpleNamespace(id="route.0"))
            self.assertEqual(f.attempts, [])


class RunHead(unittest.TestCase):
    """Review of 04ee8af, 1 and 2: one authoritative result (the run's head) that every consumer reads through its
    ancestry; global termination is not a lost branch; search state survives a resume."""

    @staticmethod
    def place(ctx):
        ctx.metrics["wns"] = float(ctx.params.get("d", 0))

    @staticmethod
    def route(ctx):
        a = ctx.parent
        while not a.step.startswith("place"):
            a = a.parent
        d = a.params.get("d", 0)
        if d in ctx.params.get("fail", []):
            raise RuntimeError("router gave up")
        ctx.metrics["wns"] = float(ctx.params.get("sign", -1)) * d  # sign -1: the baseline wins; +1: the best

    def items(self, route_variant=None, then_sign=False):
        from sipath import demo
        it = [("place", "place", self.place, {"step": "place", "variants": [{}, {"d": 1}, {"d": 2}, {"d": 3}],
                                               "score": "setup_wns", "keep": 2, "decide_at": "route"}),
              ("route", "route", self.route, {"step": "route", "score": "setup_wns",
                                              **({"variants": [route_variant]} if route_variant else {})})]
        if then_sign:
            it.append(("sign", "sign", demo.fake_step(), {"step": "sign", "score": "setup_wns"}))
        return it

    def flow(self, td, resume=False, **cfg):
        from sipath.config import Config
        return Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                    demo.fake_factory(), validate_inputs=False, config=Config(**cfg), resume=resume)

    def consumers(self, f, td):
        """What every consumer says the result is."""
        from sipath import report, verdict
        g = _read_json(os.path.join(td, "graph.json"))
        r = report.collect(td)
        return {"flow": f.head.id, "result()": f.result().id, "graph": g["head"],
                "verdict": verdict.verify(g)["head"], "report": r["head"],
                "metrics2_wns": report.metrics2(g).get("route__timing__setup__ws")}

    def test_every_consumer_agrees_where_the_run_ends(self):
        from sipath import designfile
        for variant, then_sign, want in ((None, False, "route@place.0.0"),  # ends at decide_at; a kept branch wins
                                         ({"sign": 1}, False, "route.0"),  # the selected branch wins
                                         ({"fail": [0]}, False, "route@place.2.0"),  # the baseline's branch failed
                                         (None, True, "sign.0")):  # a step after the decision: on the winner
            with tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                designfile.run_items(f, self.items(variant, then_sign))
                c = self.consumers(f, td)
                ids = {k: v for k, v in c.items() if k != "metrics2_wns"}
                self.assertEqual(set(ids.values()), {want}, c)
                win = f.decisions[-1]["winner"]
                self.assertEqual(c["metrics2_wns"], next(a for a in f.attempts if a.id == win).metrics["wns"])
                if variant and variant.get("fail"):
                    self.assertEqual(f.decisions[-1]["failed_branches"][0]["branch"], "place.0")
                if then_sign:
                    self.assertEqual(f.result("route").id, win)

    def test_budget_and_cancel_stop_the_search_and_resume_finishes_it(self):
        from sipath import designfile
        from sipath.scheduler import BudgetExceeded, StepCancelled
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td, max_attempts=5)  # four placements, one route: the other branches never run
            with self.assertRaises(BudgetExceeded):
                designfile.run_items(f, self.items())
            self.assertEqual(f.decisions, [])  # no comparison was made, so none is recorded
            self.assertEqual(f.verification()["execution"], "budget")
            f2 = self.flow(td, resume=True)
            designfile.run_items(f2, self.items())
            self.assertEqual(f2.decisions[-1]["winner"], "route@place.0.0")
            self.assertTrue(f2.decisions[-1]["complete"])
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            calls = []

            def route_then_cancel(ctx):
                calls.append(ctx.attempt.id)
                if len(calls) == 2:
                    f.cancel()
                    raise RuntimeError("killed")
                self.route(ctx)
            it = self.items()
            it[1] = ("route", "route", route_then_cancel, it[1][3])
            with self.assertRaises(StepCancelled):
                designfile.run_items(f, it)
            self.assertEqual(f.decisions, [])

    def test_resume_reuses_the_decision_and_finds_the_baseline_by_its_parameters(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            designfile.run_items(f, self.items(then_sign=True))
            n, head = len(f.attempts), f.head.id
            f2 = self.flow(td, resume=True)
            self.assertEqual((len(f2.decisions), f2.head.id), (1, head))  # restored from graph.json
            designfile.run_items(f2, self.items(then_sign=True))
            self.assertEqual((len(f2.attempts), len(f2.decisions), f2.head.id), (n, 1, head))  # nothing new
            f3 = self.flow(td, resume=True)
            f3._make_stale("place", "test: inputs changed")  # the placements renumber after the stale ones
            designfile.run_items(f3, self.items(then_sign=True))
            kept = f3.steps["place"].kept
            base = next(a for a in f3.attempts if a.step == "place" and a.status != "stale" and a.params == {})
            self.assertIn(base.id, kept)  # the baseline, found by its parameters
            self.assertNotEqual(base.id, "place.0")

    def test_selector_scores_rank_by_applying_the_rule_again(self):
        from sipath import scores as score_mod

        def pick_lowest_d(atts):
            best = min(atts, key=lambda a: a.params.get("d", 0))
            return best, "lowest d"
        pick_lowest_d.selector = True
        score_mod.SCORES["_lowest_d"] = pick_lowest_d
        self.addCleanup(score_mod.SCORES.pop, "_lowest_d")
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            f.step("place", self.place, variants=[{"d": 3}, {"d": 1}, {"d": 2}], score="_lowest_d")
            kept = f.keep("place", 2)
            self.assertEqual([a.params["d"] for a in kept], [1, 2])  # the rule's choice, then its next choice


class ResolvedParameters(unittest.TestCase):
    """Review of 04ee8af, 3 and the earlier items: each attempt records the threads it ran with; admission,
    prerequisites and fingerprints use the parameters execution resolves (step_defaults too); retries stay inside the
    step's time box; a resume after SiPath's code changed does not reuse."""

    def flow(self, td, step_defaults=None, factory=None, resume=False, **cfg):
        from sipath.config import Config
        d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
        d.step_defaults = dict(step_defaults or {})
        return Flow(d, sky130hd("/p"), td, factory or demo.fake_factory(), validate_inputs=False,
                    config=Config(**cfg), resume=resume)

    def test_each_attempt_records_its_threads_and_retries_get_their_own(self):
        from sipath.scheduler import RetryWith
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td, threads=12)

            def step(ctx):
                if ctx.params.get("k") == 1 and not ctx.params.get("again"):
                    raise RetryWith({"again": True}, "try again")
                ctx.metrics["wns"] = 1.0
            r = f.step("s", step, variants=[{"k": 0}, {"k": 1}], parallel=2, score="setup_wns")
            got = {a.id: a.threads for a in r.attempts}
            self.assertEqual(got, {"s.0": 6, "s.1": 6, "s.2": 12})  # two at once, then the retry alone
            g = _read_json(os.path.join(td, "graph.json"))
            self.assertEqual({a["id"]: a["threads"] for a in g["attempts"]}, got)
            sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "bench"))
            import strategy_compare
            for a in g["attempts"]:
                a["seconds"] = 10.0
            p = os.path.join(td, "graph.json")
            _write_json(p, g)
            self.assertEqual(strategy_compare.core_seconds(td), 240.0)  # 6*10 + 6*10 + 12*10, not 180

    def test_admission_and_prerequisites_see_step_defaults(self):
        from sipath import steps
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td, step_defaults={"place": {"threads": 8}}, threads=8)

            def place(ctx):
                ctx.metrics["wns"] = 1.0
            place.__name__ = "place"  # declared as the place step: its step_defaults apply
            f.step("p", place, variants=[{}, {"density": 0.6}, {"density": 0.7}], parallel=3, score="setup_wns")
            self.assertEqual(f.allocation["p"]["at_once"], 1)  # 8 threads each (inherited) in 8 cores
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td, step_defaults={"signoff": {"checks": ["drc", "lvs"]}})
            routed = Attempt("route_repair.0", "route_repair", 0, {}, None, td, status="selected",
                             capabilities=["netlist", "floorplan", "power_grid", "placed", "routed"])
            f.attempts.append(routed)
            f.check_prerequisites("signoff", steps.STEPS["signoff"], routed)  # no timing check: no SPEF needed

    def test_a_retry_stays_inside_the_step_time_box(self):
        import time
        from sipath.scheduler import RetryWith
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td, factory=KillableSession, step_budget_s=1.0)

            def step(ctx):
                if not ctx.params.get("again"):
                    raise RetryWith({"again": True}, "try again")
                ctx.session.run("block")  # the retry would run until killed
            t0 = time.time()
            with self.assertRaises(StepFailed):
                f.step("s", step, score="setup_wns")
            self.assertLess(time.time() - t0, 15)
            self.assertEqual([a.status for a in f.attempts], ["failed", "budget"])

    def test_a_code_change_is_not_reused(self):
        from sipath import fingerprint
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            f.step("a", demo.fake_step(), score="setup_wns")
            saved = dict(fingerprint._CODE)
            fingerprint._CODE.update(digest="0" * 16)  # as if SiPath's sources changed
            self.addCleanup(lambda: (fingerprint._CODE.clear(), fingerprint._CODE.update(saved)))
            f2 = self.flow(td, resume=True)
            self.assertTrue(any("SiPath's code changed" in c for c in f2.input_changes))
            f2.step("a", demo.fake_step(), score="setup_wns")
            self.assertEqual(f2.stale[0]["step"], "a")


class BenchmarkRobustness(unittest.TestCase):
    """Review of 04ee8af, 4 and 5: every benchmark run leaves a record, the driver's exit says whether all completed,
    and a record keeps what the run was (its inputs as hashed when it ran, its source)."""

    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def setUp(self):
        sys.path.insert(0, os.path.join(self.ROOT, "bench"))

    def graph(self, run_dir, signoff_fails=False, inputs=None, failed_step=None):
        os.makedirs(run_dir, exist_ok=True)
        so = os.path.join(run_dir, "signoff.json")
        _write_json(so, {"checks": ["setup"], "required": ["setup"], "pass": not signoff_fails,
                         "failures": ["setup: worst -1.0 ns"] if signoff_fails else [],
                         "timing": {"corners": {"ss_max": {"wns": -1.0 if signoff_fails else 0.5}}}})
        g = {"design": "x", "head": "signoff.0", "provenance": {"sipath": {"version": "0.1.0", "commit": "abc"}},
             "steps": {"signoff": {"selected": "signoff.0"}},
             "attempts": [{"id": "signoff.0", "step": "signoff", "parent": None, "status": "selected",
                           "kind": "step", "seconds": 1.0, "threads": 4, "dir": run_dir,
                           "outputs": {"signoff": so}, "metrics": {}}]}
        if inputs is not None:
            g["inputs"] = {"files": inputs}
        if failed_step:  # the run stopped at a later step, whose every attempt failed
            g["attempts"].append({"id": f"{failed_step}.0", "step": failed_step, "parent": "signoff.0",
                                  "status": "failed", "kind": "step", "seconds": 1.0,
                                  "error": "RuntimeError: [ERROR DRT-0206] checkConnectivity error."})
        _write_json(os.path.join(run_dir, "graph.json"), g)

    def drive(self, td, behaviour):
        """strategy_compare.run with the sipath run and the measurement stubbed: behaviour(out_dir) -> exit code."""
        from unittest import mock
        import strategy_compare as sc

        real = sc.subprocess.run

        def fake_run(cmd, **kw):
            if "-m" in cmd and "sipath" in cmd and "run" in cmd:  # the run itself: the behaviour under test
                out = os.path.dirname(cmd[cmd.index("run") + 2])
                return mock.Mock(returncode=behaviour(out))
            return real(cmd, **kw)  # rm, git: as they are
        with mock.patch.object(sc, "OUT", td), mock.patch.object(sc.subprocess, "run", fake_run), \
                mock.patch.dict(sc.DENSITIES, {"x": [0.6]}), \
                mock.patch.object(sc, "design", lambda n: ({"name": n, "sdc": "/x.sdc", "top": "t"}, ["place"])), \
                mock.patch.object(sc.records, "RESULTS", os.path.join(td, "results")), \
                mock.patch.object(sc.oc, "sipath_result", lambda w, tag: {}), \
                mock.patch.object(sc.oc, "measure", self.measure), \
                mock.patch("sipath.pdk.load", lambda *a, **k: types.SimpleNamespace(analysis_corners=lambda: [
                    types.SimpleNamespace(name="tt_nom", liberty="/tt.lib")])):
            return sc.run("x", "defaults", 1)

    measure = staticmethod(lambda r, cfg, lib, tag, w: {"wns_ns": 1.0, "cells": 10, "cell_area_um2": 5.0,
                                                         "wirelength_um": 100})

    def test_every_failure_kind_leaves_a_record(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.drive(td, lambda out: 1)  # failed before graph.json existed
            self.assertEqual((r["outcome"], r["metrics"]["exit"]), ("execution_failed", 1))
            self.assertTrue(r["failure"])
            self.assertTrue(os.path.isfile(os.path.join(td, "results", "strategy", "x__defaults__r1.json")))
        with tempfile.TemporaryDirectory() as td:
            def fails_late(out):
                self.graph(os.path.join(out, "run"), failed_step="route_repair")
                with open(os.path.join(out, "run.log"), "w") as fh:
                    fh.write("[ERROR DRT-0206] checkConnectivity error.\n")
                return 1
            r = self.drive(td, fails_late)
            self.assertEqual((r["outcome"], r["failure"]),
                             ("execution_failed", "route_repair.0: [ERROR DRT-0206] checkConnectivity error."))
        with tempfile.TemporaryDirectory() as td:
            self.measure = staticmethod(lambda *a: {"error": "measurement failed (log)"})
            r = self.drive(td, lambda out: (self.graph(os.path.join(out, "run")), 0)[1])
            self.assertEqual(r["outcome"], "measurement_failed")
        with tempfile.TemporaryDirectory() as td:
            self.measure = BenchmarkRobustness.measure
            r = self.drive(td, lambda out: (self.graph(os.path.join(out, "run"), signoff_fails=True), 1)[1])
            self.assertEqual(r["outcome"], "completed")  # a signoff that fails its checks is a result (exit 1) ...
            self.assertEqual(r["verification"]["verification"], "failed")  # ... and its verdict says so
            self.assertEqual(r["metrics"]["wns_tt_ns"], 1.0)  # measured

    def test_records_name_placements_at_the_same_density(self):
        import strategy_compare as sc
        with tempfile.TemporaryDirectory() as td:
            place = lambda i, step, used: {"id": i, "step": step, "outputs": {"density": {"used": used}}}  # noqa: E731
            _write_json(os.path.join(td, "graph.json"), {"attempts": [
                place("place.0", "place", 0.87), place("place.1", "place", 0.87), place("place.2", "place", 0.9),
                place("place@cts.0", "place@cts", 0.87), {"id": "place.3", "step": "place", "outputs": {}},
                {"id": "cts.0", "step": "cts", "outputs": {"density": {"used": 0.5}}}]})
            r = sc.place_densities(td)
            self.assertEqual(r["used"], {"place.0": 0.87, "place.1": 0.87, "place.2": 0.9, "place@cts.0": 0.87,
                                         "place.3": None})
            self.assertEqual(r["alike"], [["place.0", "place.1", "place@cts.0"]])
        self.assertTrue(all(x > 0.87 for x in sc.DENSITIES["gcd8_crowded"]))  # above what gpl raises them to

    def test_the_driver_exits_nonzero_when_a_run_did_not_complete(self):
        from unittest import mock
        import strategy_compare as sc
        outcomes = iter(["completed", "execution_failed"])
        with mock.patch.object(sc, "run", lambda n, s, i: {"outcome": next(outcomes), "metrics": {}, "failure": "x"}), \
                mock.patch.object(sc.records, "archive_source", lambda: {}):
            self.assertEqual(sc.main(["d", "--strategies", "defaults,sweep"]), 1)
        with mock.patch.object(sc, "run", lambda n, s, i: {"outcome": "completed", "metrics": {}}), \
                mock.patch.object(sc.records, "archive_source", lambda: {}):
            self.assertEqual(sc.main(["d", "--strategies", "defaults"]), 0)

    def test_a_record_keeps_the_inputs_as_they_were_when_the_run_ran(self):
        import records
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "x.sdc")
            with open(src, "w") as fh:
                fh.write("create_clock -period 10\n")
            from sipath.fingerprint import file_hash
            h0 = file_hash(src)
            self.graph(os.path.join(td, "run"), inputs={src: h0})
            with open(src, "w") as fh:
                fh.write("create_clock -period 5\n")  # changed after the run
            r = records.from_design_run(os.path.join(td, "run"), "t", "x", "f")
            self.assertEqual(list(r["inputs"].values()), [h0])
            os.remove(src)  # deleted: still the run's hash
            self.assertEqual(list(records.from_design_run(os.path.join(td, "run"), "t", "x", "f")["inputs"].values()), [h0])
            self.graph(os.path.join(td, "old"))  # a run from before input hashes were recorded
            r = records.from_design_run(os.path.join(td, "old"), "t", "x", "f")
            self.assertIsNone(r["inputs"])
            self.assertIn("unknown", r["inputs_note"])
            self.assertIn("by", r["exported"])  # the exporter's identity, apart from the run's
            self.assertEqual(r["sipath"]["commit"], "abc")  # the run's, from its provenance


class RunHeadFollowUp(unittest.TestCase):
    """Second review of the run head (6fdd7bc): persistence on resume, every consumer, the scoring policy of a
    reused decision, forks, handled branch failures, archives, table eligibility, plan/execution parity."""

    items = RunHead.items
    place, route = staticmethod(RunHead.place), staticmethod(RunHead.route)

    def flow(self, td, resume=False, **cfg):
        return RunHead.flow(self, td, resume=resume, **cfg)

    def go(self, td, items):
        from sipath import designfile
        f = self.flow(td)
        designfile.run_items(f, items)
        return f

    def test_resume_persists_the_head_it_ends_with(self):
        from sipath import designfile, report, verdict
        with tempfile.TemporaryDirectory() as td:
            self.go(td, self.items(then_sign=True))
            f2 = self.flow(td, resume=True)
            designfile.run_items(f2, self.items(then_sign=True))
            g = _read_json(os.path.join(td, "graph.json"))  # what a later reader sees
            self.assertEqual((g["head"], verdict.verify(g)["head"], report.collect(td)["head"]),
                             (f2.head.id,) * 3)
            self.assertEqual(f2.head.id, "sign.0")

    def test_pictures_and_limits_read_the_winner(self):
        from sipath import limits, viz
        with tempfile.TemporaryDirectory() as td:  # the selected branch wins: neither the last branch nor the baseline
            f = self.go(td, self.items({"sign": 1}))
            win = f.decisions[-1]["winner"]
            self.assertEqual(win, "route.0")
            self.assertNotEqual(f.attempts[-1].id, win)
            self.assertEqual(viz.checkpoints(td)[0][0], win)
            self.assertEqual(limits.run_metrics(td, until="route")["wns_ns"], 3.0)
            self.assertEqual(viz.checkpoints(td, "route@place.0.0")[0][0], "route@place.0.0")  # alternatives by name

    def test_changed_scoring_helper_reranks_retained_candidates(self):
        import importlib
        import sys
        from pathlib import Path
        from sipath import scores
        calls = []

        def measure(ctx):
            calls.append(ctx.params["x"])
            ctx.metrics["quality"] = ctx.params["x"]

        def consume(ctx):
            ctx.outputs["winner"] = ctx.parent.params["x"]
            ctx.metrics["wns"] = 1.0

        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.dict(scores.SCORES):
            pkg = Path(td, "ranking290")
            pkg.mkdir()
            (pkg / "__init__.py").write_text("from .ranking import rank\n")
            (pkg / "ranking.py").write_text("from . import helper\ndef rank(m): return helper.value(m)\n")
            helper = pkg / "helper.py"
            helper.write_text("def value(m): return m['quality']\n")
            sys.path.insert(0, td)
            self.addCleanup(sys.path.remove, td)
            self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if m.startswith("ranking290")])
            policy = importlib.import_module("ranking290")
            scores.SCORES["policy290"] = policy.rank

            def run(folder, resume):
                f = self.flow(os.path.join(td, folder), resume=resume)
                self.addCleanup(f.close)
                r = f.step("measure", measure, variants=[{"x": 1}, {"x": 2}], score="policy290")
                decision = f.decide("compare", r.attempts, "policy290")
                child = f.step("consume", consume, score="setup_wns", parent=r.selected)
                return r.selected.id, decision.id, child.selected.outputs["winner"], child.resumed

            self.assertEqual(run("cached", False), ("measure.1", "measure.1", 2, False))
            helper.write_text("def value(m): return -m['quality']\n")
            importlib.reload(policy.helper)
            changed = run("cached", True)
            self.assertEqual(changed, ("measure.0", "measure.0", 1, False))
            self.assertEqual(run("cached", True)[-1], True)
            self.assertEqual(calls, [1, 2])
            self.assertEqual(changed, run("fresh", False))

    def test_bound_decision_policy_changes_without_rebuilding_branches(self):
        from sipath import designfile, registry, scores

        def rank(weight):
            def scorer(metrics):
                return weight * metrics["wns"]
            return scorer

        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.dict(scores.SCORES):
            for index, (weight, winner) in enumerate([(1, "route@place.0.0"), (1, "route@place.0.0"), (-1, "route.0")]):
                registry.register_score(rank(weight), "policy396", replace=True)
                items = self.items()
                items[0][3]["decide_score"] = "policy396"
                f = self.flow(td, resume=bool(index))
                try:
                    designfile.run_items(f, items)
                    self.assertEqual(f.decisions[-1]["winner"], winner)
                    if index:
                        self.assertTrue(all(a.resumed for a in f.attempts if a.step.startswith("route")))
                finally:
                    f.close()

    def test_a_changed_decide_score_decides_again(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            self.go(td, self.items())  # setup_wns: the baseline's branch wins
            f2 = self.flow(td, resume=True)
            designfile.run_items(f2, self.items())  # unchanged policy: the recorded decision
            self.assertEqual((f2.decisions[-1]["winner"], f2.decisions[-1]["score"]), ("route@place.0.0", "setup_wns"))
            it = self.items()
            it[0][3]["decide_score"] = "hpwl"
            for a in f2.attempts:
                if a.step.startswith("route"):
                    a.metrics["hpwl_um"] = 100.0 - 10 * float(a.metrics["wns"] * -1)  # the best placement: least wire
            f2.save_graph()
            f3 = self.flow(td, resume=True)
            n = len(f3.attempts)
            designfile.run_items(f3, it)
            self.assertEqual(len(f3.attempts), n)  # the candidates are reused ...
            self.assertEqual((f3.decisions[-1]["score"], f3.decisions[-1]["winner"]), ("hpwl", "route.0"))  # ... decided again
            self.assertEqual(len([d for d in f3.decisions if d["at"] == "route"]), 1)

    def test_a_fork_starts_with_its_head(self):
        from sipath.scheduler import Flow
        with tempfile.TemporaryDirectory() as td:
            f = self.go(os.path.join(td, "orig"), self.items())
            kept = next(a for a in f.attempts if a.status == "kept")  # a branch the search carried: forkable
            g = f.fork(kept.id, os.path.join(td, "fork"))
            self.assertEqual((g.head.id, g.result().id), (kept.id, kept.id))
            self.assertEqual(g.head.threads, kept.threads)
            self.assertEqual(_read_json(os.path.join(td, "fork", "graph.json"))["head"], kept.id)
            g2 = Flow(f.design, f.pdk, os.path.join(td, "fork"), demo.fake_factory(), validate_inputs=False, resume=True)
            self.assertEqual((g2.head.id, g2.verification()["head"]), (kept.id, kept.id))

    def test_a_handled_branch_failure_is_not_the_runs(self):
        from sipath import designfile
        from sipath.scheduler import StepFailed
        with tempfile.TemporaryDirectory() as td:
            f = self.go(td, self.items({"fail": [0]}))  # the baseline's branch fails; the search decides
            v = f.verification()
            self.assertEqual(v["execution"], "completed")
            self.assertTrue(any("search branch that failed" in n for n in v["notes"]))
        with tempfile.TemporaryDirectory() as td:  # every branch failing is the run's failure
            f = self.flow(td)
            with self.assertRaises(StepFailed):
                designfile.run_items(f, self.items({"fail": [0, 2, 3]}))
            self.assertEqual(f.verification()["execution"], "failed")


class SearchConvergence(unittest.TestCase):
    def test_shared_ancestry_missing_files_and_later_divergence(self):
        from sipath.convergence import analyze
        from sipath import report
        with tempfile.TemporaryDirectory() as td:
            def attempt(name, step, parent, content, seconds):
                path = os.path.join(td, name)
                if content is not None:
                    with open(path, "w") as f:
                        f.write(content)
                return {"id": name, "step": step, "parent": parent, "status": "selected",
                        "checkpoint": path, "seconds": seconds, "outputs": {"def_": path}}
            root = attempt("root.0", "root", None, "shared", 30)
            a = attempt("place.0", "place", root["id"], "same", 2)
            b = attempt("place.1", "place", root["id"], "same", 3)
            x = attempt("route.0", "route", a["id"], "different-a", 4)
            y = attempt("route@place.1.0", "route@place.1", b["id"], "different-b", 5)
            g = {"attempts": [root, a, b, x, y], "decisions": [{"at": "route", "winner": x["id"], "complete": True,
                 "candidates": [{"attempt": x["id"]}, {"attempt": y["id"]}]}]}
            result = analyze(g)[0]
            self.assertEqual({r["stage"] for r in result["groups"]}, {"place"})
            self.assertEqual({r["extra_attempt_seconds"] for r in result["groups"]}, {3})
            os.remove(b["checkpoint"])
            self.assertEqual(analyze(g)[0]["groups"], [])
            self.assertIn({"attempt": b["id"], "artifact": "checkpoint"}, analyze(g)[0]["unavailable"])
            # Matching metrics alone do not create convergence; incomplete decisions are ignored.
            x["metrics"] = y["metrics"] = {"wns": 1.0}
            self.assertEqual(analyze(g)[0]["groups"], [])
            g["decisions"][0]["complete"] = False
            self.assertEqual(analyze(g), [])

    def test_legacy_decisions_and_only_missing_recorded_outputs(self):
        from sipath.convergence import analyze
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "same.odb")
            with open(path, "w") as f:
                f.write("same")
            a = {"id": "place.0", "step": "place", "status": "selected", "checkpoint": path}
            b = dict(a, id="place.1")
            decision = {"at": "place", "winner": a["id"],
                        "candidates": [{"attempt": a["id"]}, {"attempt": b["id"]}]}
            graph = {"attempts": [a, b], "decisions": [decision]}
            result = analyze(graph)[0]
            self.assertEqual(len(result["groups"]), 1)
            self.assertEqual(result["unavailable"], [])  # no DEF output is normal
            b["outputs"] = {"def_": os.path.join(td, "missing.def")}
            b.pop("checkpoint")
            self.assertEqual(analyze(graph)[0]["unavailable"],
                             [{"attempt": "place.1", "artifact": "checkpoint"},
                              {"attempt": "place.1", "artifact": "def"}])
            decision["complete"] = False  # even a recorded winner cannot override this
            self.assertEqual(analyze(graph), [])
            decision.pop("complete")
            decision.pop("winner")
            self.assertEqual(analyze(graph), [])

    def test_reports_export_convergence_without_changing_graph(self):
        from sipath import report
        with tempfile.TemporaryDirectory() as td:
            g = {"design": "x", "attempts": [], "steps": {}, "decisions": []}
            _write_json(os.path.join(td, "graph.json"), g)
            report.write(td)
            self.assertEqual(_read_json(os.path.join(td, "graph.json")), g)
            self.assertEqual(_read_json(os.path.join(td, "convergence.json"))["decisions"], [])


class RunHeadThirdReview(unittest.TestCase):
    """Third review: a reused decision needs the same candidate results; old handled failures do not hide a new
    cancellation; a named picture is the result's step; a single failed run is labeled; layouts carry digests."""

    RESULT: dict = {}
    items = RunHead.items
    place = staticmethod(RunHead.place)

    @staticmethod
    def route(ctx):
        a = ctx.parent
        while not a.step.startswith("place"):
            a = a.parent
        d = a.params.get("d", 0)
        if d in ctx.params.get("fail", []):
            raise RuntimeError("router gave up")
        ctx.metrics["wns"] = RunHeadThirdReview.RESULT.get(d, -float(d))

    def flow(self, td, resume=False, **cfg):
        return RunHead.flow(self, td, resume=resume, **cfg)

    def setUp(self):
        RunHeadThirdReview.RESULT = {}

    def test_a_rebuilt_candidate_is_decided_again(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            designfile.run_items(f, self.items())
            win = f.decisions[-1]["winner"]
            self.assertEqual(win, "route@place.0.0")
            os.remove(next(a for a in f.attempts if a.id == win).checkpoint)  # lost: rebuilt on resume ...
            RunHeadThirdReview.RESULT[0] = -100.0  # ... with a far worse result
            f2 = self.flow(td, resume=True)
            designfile.run_items(f2, self.items())
            self.assertEqual(f2.decisions[-1]["winner"], "route@place.2.0")
            self.assertEqual(f2.head.id, "route@place.2.0")

    def test_an_old_handled_failure_does_not_hide_a_new_cancellation(self):
        from sipath import designfile
        from sipath.scheduler import StepCancelled
        with tempfile.TemporaryDirectory() as td:
            designfile.run_items(self.flow(td), self.items({"fail": [0]}))  # handled: the search decided
            f2 = self.flow(td, resume=True)

            def cancelled(ctx):
                f2.cancel()
                raise RuntimeError("killed")
            it = self.items({"fail": [0]})
            it[1] = ("route", "route", cancelled, it[1][3])
            with self.assertRaises(StepCancelled):
                designfile.run_items(f2, it)
            self.assertEqual(f2.verification()["execution"], "cancelled")

    def test_a_losing_branch_that_fails_again_on_resume_stays_handled(self):
        from sipath import designfile
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            designfile.run_items(f, self.items({"fail": [0]}, then_sign=True))
            self.assertEqual(f.verification()["execution"], "completed")
            winner = f.decisions[-1]["winner"]
            failed = f.decisions[-1]["failed_branches"]
            for _ in range(2):  # retry the failed branch while reusing the winner and signoff
                f = self.flow(td, resume=True)
                designfile.run_items(f, self.items({"fail": [0]}, then_sign=True))
                self.assertEqual(f.decisions[-1]["winner"], winner)
                self.assertNotEqual(f.decisions[-1]["failed_branches"], failed)
                failed = f.decisions[-1]["failed_branches"]
                self.assertEqual(f.verification()["execution"], "completed")
                g = _read_json(os.path.join(td, "graph.json"))
                self.assertEqual(g["verification"]["execution"], "completed")

    def test_a_selector_decides_among_the_branches_as_asked(self):
        from sipath import designfile, registry, scores

        def lowest(attempts):  # a rule over attempts: the branch with the least slack (not what auto would pick)
            a = min((a for a in attempts if a.metrics.get("wns") is not None), key=lambda a: a.metrics["wns"])
            return a, "least slack"
        lowest.selector = True
        registry.register_score(lowest, "review_lowest")
        self.addCleanup(scores.SCORES.pop, "review_lowest", None)
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            it = self.items()
            it[0][3]["decide_score"] = "review_lowest"
            designfile.run_items(f, it)
            d = f.decisions[-1]
            routed = [a for a in f.attempts if a.step.startswith("route") and a.status != "failed"]
            self.assertEqual(d["score"], "review_lowest")  # the policy asked for, not auto
            self.assertEqual(d["winner"], min(routed, key=lambda a: a.metrics["wns"]).id)
            self.assertEqual(d["why"], "least slack")
        self.assertIsNot(scores.get("review_lowest"), scores.get("auto"))

    def test_a_named_picture_is_the_results_step(self):
        from sipath import designfile, viz
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            designfile.run_items(f, self.items())  # route.0 (the selected placement's) loses to a kept branch
            self.assertEqual(f.head.id, "route@place.0.0")
            self.assertEqual(viz.checkpoints(td, "route")[0][0], "route@place.0.0")

    def test_a_single_failed_run_is_labeled(self):
        from unittest import mock
        sys.path.insert(0, os.path.join(ArchivesAndEligibility.ROOT, "bench"))
        import tables
        recs = [{"kind": "strategy", "design": "dp8", "flow": "defaults", "outcome": "measurement_failed",
                 "metrics": {"exit": 0, "wall_s": 9}}]
        with mock.patch.object(tables, "_by", lambda kind: recs if kind == "strategy" else []):
            row = next(ln for ln in tables.table_strategies().splitlines() if "| dp8 | defaults |" in ln)
        self.assertIn("0 of 1 (measurement failed)", row)

    def test_the_cost_column_is_against_the_defaults(self):
        from unittest import mock
        sys.path.insert(0, os.path.join(ArchivesAndEligibility.ROOT, "bench"))
        import tables
        base = {"kind": "strategy", "design": "dp8", "outcome": "completed", "verification": {"verification": "passed"}}
        recs = [dict(base, flow="defaults", metrics={"exit": 0, "wns_tt_ns": 1.0, "core_seconds": 100.0}),
                dict(base, flow="search", metrics={"exit": 0, "wns_tt_ns": 1.0, "core_seconds": 265.0})]
        with mock.patch.object(tables, "_by", lambda kind: recs if kind == "strategy" else []):
            row = next(ln for ln in tables.table_strategies().splitlines() if "| dp8 | search |" in ln)
        self.assertIn("| 2.65 |", row)

    def test_records_carry_the_final_layouts_digest(self):
        import hashlib
        sys.path.insert(0, os.path.join(ArchivesAndEligibility.ROOT, "bench"))
        import records
        with tempfile.TemporaryDirectory() as td:
            d = os.path.join(td, "final.def")
            with open(d, "w") as fh:
                fh.write("DESIGN x ;\n")
            g = {"head": "signoff.0", "attempts": [
                {"id": "extract.0", "step": "extract", "parent": None, "outputs": {"def_": "/missing.def"}},
                {"id": "signoff.0", "step": "signoff", "parent": "extract.0", "outputs": {"def_": d}}]}
            self.assertEqual(records.final_def_digest(g), hashlib.sha256(b"DESIGN x ;\n").hexdigest()[:16])
            g["attempts"].append({"id": "eco_1.0", "step": "eco_1", "kind": "eco", "parent": "signoff.0", "outputs": {}})
            g["head"] = "eco_1.0"
            self.assertIsNone(records.final_def_digest(g))  # signoff's DEF predates the ECO: stale, not final
            g["attempts"].pop()
            g["head"] = "signoff.0"
            g["attempts"][1]["outputs"] = {}
            self.assertIsNone(records.final_def_digest(g))  # extraction's is missing: no digest, not a guess


class ResumeIntegrity(unittest.TestCase):
    """Project review, batch 1: the run's result and its record stay right across resumes, re-selections,
    lost checkpoints, aliased and imported steps, and budgets."""

    def flow(self, td, resume=False, **cfg):
        from sipath.config import Config
        return Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                    demo.fake_factory(), validate_inputs=False, config=Config(**cfg), resume=resume)

    def test_explicit_log_evidence_and_log_checkpoints_are_digested(self):
        from pathlib import Path
        from sipath.scheduler import artifacts_changed

        def check(ctx):
            ev, ck, log = (ctx.path(n) for n in ("scan.log", "result.log", "console.log"))
            for path in ev, ck, log:
                Path(path).write_text("PASS")
            ctx.metrics["wns"] = 0.0
            ctx.outputs.update(checkpoint=ck, log=log, checks={"scan": {"status": "passed", "evidence": [ev]}})
        check.tool = True

        with tempfile.TemporaryDirectory() as td:
            def execute(resume):
                f = self.flow(td, resume=resume)
                return f, f.step("audit", check, score="setup_wns")
            _, first = execute(False)
            a = first.selected
            ev = a.outputs["checks"]["scan"]["evidence"][0]
            self.assertEqual(set(a.artifacts), {ev, a.checkpoint})
            Path(a.outputs["log"]).write_text("FAIL")
            f, intact = execute(True)
            self.assertTrue(intact.resumed)
            Path(ev).write_text("FAIL")
            self.assertIn("scan.log", artifacts_changed(intact.selected))
            self.assertEqual(f.verification()["verification"], "inconclusive")
            _, rerun = execute(True)
            self.assertFalse(rerun.resumed)
            Path(rerun.selected.checkpoint).write_text("FAIL")
            self.assertFalse(execute(True)[1].resumed)

    def test_eco_identity_includes_explicit_and_registered_runner(self):
        from sipath import registry

        def runner(limit):
            def apply(ctx):
                ctx.metrics["wns"] = limit
            return apply

        def replacement(ctx):
            ctx.metrics["wns"] = -0.9

        for explicit in (True, False):
            with self.subTest(explicit=explicit), tempfile.TemporaryDirectory() as td, \
                    unittest.mock.patch.dict(registry._DEFAULTS):
                for i, (fn, reused, wns) in enumerate([(runner(0.4), False, 0.4), (runner(0.4), True, 0.4),
                                                     (runner(0.1), False, 0.1), (replacement, False, -0.9),
                                                     (replacement, True, -0.9)]):
                    f = self.flow(td, resume=bool(i))
                    try:
                        parent = f.step("route", demo.fake_step(delay=0)).selected
                        registry.set_eco_runner(fn)
                        r = f.eco("patch", parent, [], fn=fn if explicit else None,
                                  score="setup_wns", max_slack_loss=None)
                        self.assertEqual((r.resumed, r.selected.metrics["wns"]), (reused, wns))
                        self.assertEqual(parent.id, "route.0")
                    finally:
                        f.close()

    def test_a_reused_eco_is_the_result(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            p = f.step("place", demo.fake_step(), variants=[{"k": 1}])
            f.eco("e1", p.selected, [], fn=demo.fake_step(), score="setup_wns", max_slack_loss=None)
            f2 = self.flow(td, resume=True)
            p2 = f2.step("place", demo.fake_step(), variants=[{"k": 1}])
            e2 = f2.eco("e1", p2.selected, [], fn=demo.fake_step(), score="setup_wns", max_slack_loss=None)
            self.assertEqual((f2.head.id, _read_json(os.path.join(td, "graph.json"))["head"]), ("e1.0", "e1.0"))
            f2.step("sign", demo.fake_step(), parent=e2.selected)
            self.assertEqual((f2.head.id, f2.verification()["head"]), ("sign.0", "sign.0"))

    def test_changed_scorer_rescores_without_rerunning_the_sweep(self):
        from sipath import scores, registry

        def factory(weight, bias=0):
            def score(metrics, offset=bias):
                return weight * metrics["wns"] + offset
            return score

        def measure(ctx):
            calls.append(ctx.params["i"])
            ctx.metrics["wns"] = ctx.params["i"]

        calls = []
        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.dict(scores.SCORES):
            for n, (weight, offset, winner) in enumerate([(1, 0, 2), (1, 0, 2), (1, 4, 2), (-1, 0, 1)]):
                registry.register_score(factory(weight, offset), "weighted", replace=True)
                f = self.flow(td, resume=bool(n))
                try:
                    r = f.step("sweep", measure, variants=[{"i": 1}, {"i": 2}], score="weighted")
                    self.assertEqual(r.selected.params["i"], winner)
                    self.assertEqual(r.selected.score, weight * winner + offset)
                    self.assertEqual(sorted(calls), [1, 2])
                    child = f.step("child", demo.fake_step(delay=0), parent=r.selected)
                    self.assertEqual(child.selected.resumed, n in (1, 2))
                    self.assertIs(f.head.parent, r.selected)
                finally:
                    f.close()

    def test_a_reselected_step_moves_the_result_and_retires_what_followed(self):
        from sipath.scheduler import run_chain

        def place(ctx):
            ctx.metrics["wns"] = float(ctx.params.get("d", 0))
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            a = f.step("floorplan", demo.fake_step())
            b = f.step("place", place, parent=a.selected, variants=[{"d": 0}], score="setup_wns")
            c = f.step("cts", demo.fake_step(), parent=b.selected)
            r = f.extend("place", place, [{"d": 5}])  # an adaptive round after cts ran
            self.assertEqual((r.selected.id, f.head.id), ("place.1", "place.1"))
            self.assertEqual([x["id"] for x in run_chain(f.graph())], ["floorplan.0", "place.1"])
            with self.assertRaisesRegex(ValueError, "continues from place.0, which is rejected"):
                f.step("route", demo.fake_step(), parent=c.selected)

    def test_a_lost_selected_checkpoint_keeps_ids_unique_and_the_graph_readable(self):
        def chain(f):
            a = f.step("floorplan", demo.fake_step())
            b = f.step("place", demo.fake_step(), parent=a.selected, variants=[{"k": 1}, {"k": 2}])
            return b, f.step("cts", demo.fake_step(), parent=b.selected)
        with tempfile.TemporaryDirectory() as td:
            b, c = chain(self.flow(td))
            os.remove(b.selected.checkpoint)
            f2 = self.flow(td, resume=True)
            self.assertEqual(f2.head.id, "floorplan.0")  # what continued from the lost one is not the result
            b2, c2 = chain(f2)
            self.assertFalse(c2.resumed)  # cts ran again: its parent is a new attempt
            ids = [a["id"] for a in _read_json(os.path.join(td, "graph.json"))["attempts"]]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertNotIn(b2.selected.id, (b.selected.id,))
            g3 = self.flow(td, resume=True)  # the graph it wrote loads
            self.assertEqual(g3.head.id, c2.selected.id)

    def test_steps_after_a_rerun_with_identical_outputs_are_reused(self):
        """#220: a step that runs again on resume and writes the same files, outputs and metrics keeps the steps
        after it; they move to its new attempt, the run says so, and the next resume reuses them as usual."""
        def same(ctx):  # an implementation change can preserve the entire result
            ctx.session.responses["::flow_metrics"] = "insts 100 wns 0.1 tns 0 whs 0.1 hpwl_um 1000 std_util 0.5"

        def equivalent(ctx):
            same(ctx)

        def chain(f, k, fp=same, place_k=1):
            a = f.step("floorplan", fp, variants=[{"k": k}])
            b = f.step("place", demo.fake_step(), parent=a.selected, variants=[{"p": place_k}])
            return a, b, f.step("cts", demo.fake_step(), parent=b.selected)
        with tempfile.TemporaryDirectory() as td:
            a, b, c = chain(self.flow(td), 1)
            f2 = self.flow(td, resume=True)
            a2, b2, c2 = chain(f2, 1, fp=equivalent)  # identical parameters, new implementation
            self.assertEqual(a2.selected.id, "floorplan.1")
            self.assertEqual((b2.selected.id, c2.selected.id), (b.selected.id, c.selected.id))
            self.assertTrue(b2.resumed and c2.resumed)
            self.assertIs(b2.selected.parent, a2.selected)
            self.assertEqual(f2.head.id, c.selected.id)
            self.assertEqual([s["step"] for s in f2.stale], ["floorplan"])
            self.assertEqual(f2.reused, [{"step": "place", "reason": "its parent re-ran (floorplan.0 -> floorplan.1) "
                                                                      "with identical outputs"}])
            g = _read_json(os.path.join(td, "graph.json"))
            self.assertEqual(g["reused"][0]["step"], "place")
            self.assertEqual(g["steps"]["place"]["parent"], "floorplan.1")
            self.assertEqual(next(x for x in g["attempts"] if x["id"] == "place.0")["parent"], "floorplan.1")
            self.assertEqual(f2.verification()["head"], c.selected.id)
            f3 = self.flow(td, resume=True)  # the next resume: nothing runs again
            a3, b3, c3 = chain(f3, 1, fp=equivalent)
            self.assertEqual((a3.selected.id, b3.selected.id, c3.selected.id), ("floorplan.1", "place.0", "cts.0"))
            self.assertEqual((f3.stale, f3.reused), ([], []))

    def test_steps_after_a_rerun_with_other_outputs_run_again(self):
        """#220: other metrics (or files, outputs) from the re-run step, or other parameters of the later step
        itself: the later steps run again as before."""
        def chain(f, k, place_k=1, fp=None):
            a = f.step("floorplan", fp or demo.fake_step(), variants=[{"k": k}])
            b = f.step("place", demo.fake_step(), parent=a.selected, variants=[{"p": place_k}])
            return a, b, f.step("cts", demo.fake_step(), parent=b.selected)
        with tempfile.TemporaryDirectory() as td:
            chain(self.flow(td), 1)
            f2 = self.flow(td, resume=True)
            a2, b2, c2 = chain(f2, 2)  # fake metrics follow the parameters: another result
            self.assertEqual((b2.selected.id, c2.selected.id), ("place.1", "cts.1"))
            self.assertEqual([s["step"] for s in f2.stale], ["floorplan", "place", "cts"])
            self.assertEqual(f2.reused, [])

        def same(ctx):
            ctx.session.responses["::flow_metrics"] = "insts 100 wns 0.1 tns 0 whs 0.1 hpwl_um 1000 std_util 0.5"
        with tempfile.TemporaryDirectory() as td:
            chain(self.flow(td), 1, fp=same)
            f2 = self.flow(td, resume=True)
            a2, b2, c2 = chain(f2, 2, place_k=2, fp=same)  # the same floorplan, but place itself changed
            self.assertEqual((b2.selected.id, c2.selected.id), ("place.1", "cts.1"))
            self.assertEqual(f2.reused, [])

    def test_resume_respects_parent_and_ancestor_policy(self):
        from sipath import verdict

        def fixed(ctx):
            ctx.metrics.update(wns=0.0, margin_ns=1.5)

        def check(ctx):
            parent = ctx.parent
            if parent.step == "middle":
                parent = parent.parent
            bound = parent.params["bound"]
            ctx.metrics["wns"] = 0.0
            status = "passed" if parent.metrics["margin_ns"] >= bound else "failed"
            ctx.outputs.update(bound=bound, checks={"margin": {"status": status}})

        def run(td, bound, resume, extra):
            f = self.flow(td, resume=resume)
            self.addCleanup(f.close)
            parent = f.step("policy", fixed, variants=[{"bound": bound}], score="setup_wns").selected
            if extra:
                parent = f.step("middle", fixed, parent=parent, score="setup_wns").selected
            result = f.step("check", check, parent=parent, score="setup_wns")
            return result.resumed, result.selected.outputs["bound"], verdict.exit_code(f.verification())

        for extra in (False, True):
            with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as clean:
                self.assertEqual(run(td, 1, False, extra), (False, 1, 0))
                self.assertEqual(run(td, 2, True, extra), run(clean, 2, False, extra))
                self.assertEqual(run(td, 2, True, extra), (True, 2, 1))

    def test_resume_preserves_semantic_seconds(self):
        """#259: a changed producer clock must invalidate its consumer even with identical checkpoint bytes."""
        def emit(ctx):
            ctx.outputs["clock"] = {"period_s": ctx.params["ns"] * 1e-9}
            ctx.metrics["wns"] = 0.0

        def consume(ctx):
            ctx.outputs["period_ns"] = round(ctx.parent.outputs["clock"]["period_s"] * 1e9)
            ctx.metrics["wns"] = 0.0

        def chain(f, ns):
            p = f.step("emit", emit, variants=[{"ns": ns}], score="setup_wns").selected
            return f.step("consume", consume, parent=p, score="setup_wns")

        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(chain(self.flow(td), 10).selected.outputs["period_ns"], 10)
            current = chain(self.flow(td, resume=True), 20)
            self.assertFalse(current.resumed)
            self.assertEqual(current.selected.outputs["period_ns"], 20)
            self.assertTrue(chain(self.flow(td, resume=True), 20).resumed)

    def test_same_result_compares_what_later_steps_read(self):
        """#220: files by content and their path in the attempt's directory (its id as <id>), outputs and metrics
        without run measures, up the chain."""
        from sipath.fingerprint import file_hash
        from sipath.scheduler import same_result
        with tempfile.TemporaryDirectory() as td:
            def att(i, text, metrics, parent=None):
                d = os.path.join(td, "s", str(i))
                os.makedirs(d, exist_ok=True)
                ck = os.path.join(d, f"s.{i}.odb")
                with open(ck, "w") as fh:
                    fh.write(text)
                a = Attempt(id=f"s.{i}", step="s", index=i, params={}, parent=parent, dir=d, checkpoint=ck,
                            metrics=metrics, outputs={"report": ck, "n": 3})
                a.artifacts = {ck: file_hash(ck)}
                return a
            a0, a1 = att(0, "x", {"wns": 1, "mem_peak_mb": 10}), att(1, "x", {"wns": 1, "mem_peak_mb": 99})
            self.assertTrue(same_result(a0, a1))
            for record in (a1.metrics, a1.outputs):
                for key in ("period_s", "nested"):
                    record[key] = 1e-9 if key == "period_s" else {"seconds": 1}
                    self.assertFalse(same_result(a0, a1))
                    del record[key]
            self.assertFalse(same_result(a0, att(2, "y", {"wns": 1})))  # other bytes
            self.assertFalse(same_result(a0, att(3, "x", {"wns": 2})))  # another metric
            self.assertFalse(same_result(att(4, "x", {}, parent=a0), att(5, "x", {}, parent=att(6, "z", {}))))
            self.assertTrue(same_result(att(7, "x", {}, parent=a0), att(8, "x", {}, parent=a1)))
            with open(a0.checkpoint, "w") as fh:  # the old attempt's files changed since: not the same
                fh.write("x2")
            self.assertFalse(same_result(a0, a1))

    def test_damaged_views_are_made_again_on_resume(self):
        """#97: a views attempt whose files differ from the digests it recorded (truncated, replaced, gone) is
        not reused: a resume makes them again; intact views are reused."""
        from pathlib import Path
        from sipath.fingerprint import file_hash

        def views(ctx):
            out = Path(ctx.path("views"))
            out.mkdir()
            (out / "blk.gds").write_text("layout")
            ctx.outputs["views"] = {"dir": str(out), "digests": {"blk.gds": file_hash(str(out / "blk.gds"))}}
            ctx.metrics["wns"] = 0.0
        for damage in (None, "", "other", "gone"):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                first = f.step("views", views).selected
                gds = Path(first.outputs["views"]["dir"], "blk.gds")
                if damage == "gone":
                    gds.unlink()
                elif damage is not None:
                    gds.write_text(damage)
                f = self.flow(td, resume=True)
                again = f.step("views", views)
                self.assertEqual(again.selected.id == first.id, damage is None)
                self.assertEqual(Path(again.selected.outputs["views"]["dir"], "blk.gds").read_text(), "layout")

    def test_a_producer_whose_files_changed_is_not_reused(self):
        """#104: an attempt records the files it wrote (its outputs in its directory, its checkpoint); a resume
        reuses it only while they are unchanged. A truncated signoff GDS runs signoff again, and the views made
        from it after; an attempt recorded without that record (an older graph) runs again too."""
        from pathlib import Path

        def signoff(ctx):
            gds, rpt = ctx.path("blk.gds"), ctx.path("signoff.json")
            Path(gds).write_text("layout")
            _write_json(rpt, {"pass": True, "checks": ["drc"], "required": ["drc"], "failures": []})
            ctx.outputs.update(gds=gds, signoff=rpt, log=ctx.path("drc.log"))
            Path(ctx.path("drc.log")).write_text("log")
            ctx.metrics.update(wns=0.0, signoff_pass=True)

        def views(ctx):
            gds = ctx.path("copy.gds")
            Path(gds).write_text(Path(ctx.parent.outputs["gds"]).read_text())
            ctx.outputs["copy"] = gds
            ctx.metrics["wns"] = 0.0
        for damage in (None, "truncate", "log", "legacy"):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                so = f.step("signoff", signoff).selected
                v = f.step("views", views, parent=so).selected
                self.assertIn(so.outputs["gds"], so.artifacts)
                self.assertIn(so.checkpoint, so.artifacts)
                self.assertNotIn(so.outputs["log"], so.artifacts)  # a log is not a result
                if damage == "truncate":
                    Path(so.outputs["gds"]).write_text("")
                elif damage == "log":
                    Path(so.outputs["log"]).write_text("")
                elif damage == "legacy":
                    g = _read_json(os.path.join(td, "graph.json"))
                    for a in g["attempts"]:
                        a.pop("artifacts", None)
                    _write_json(os.path.join(td, "graph.json"), g)
                f = self.flow(td, resume=True)
                so2 = f.step("signoff", signoff).selected
                v2 = f.step("views", views, parent=so2).selected
                reused = damage in (None, "log")
                self.assertEqual((so2.id == so.id, v2.id == v.id), (reused, reused))
                self.assertEqual(Path(v2.outputs["copy"]).read_text(), "layout")
                if not reused:
                    self.assertIn("signoff", [s["step"] for s in f.stale])
        with tempfile.TemporaryDirectory() as td:  # a fork carries the record: its resume checks the files too
            f = self.flow(os.path.join(td, "a"))
            so = f.step("signoff", signoff).selected
            fork = f.fork(so, os.path.join(td, "b"))
            self.assertEqual(fork.head.artifacts, so.artifacts)
            fork.close()
            Path(so.outputs["gds"]).write_text("")
            f2 = self.flow(os.path.join(td, "b"), resume=True)
            self.assertNotEqual(f2.step("signoff", signoff).selected.id, so.id)

    def test_views_refuse_a_signed_off_gds_changed_since_signoff(self):
        """#104: views copy the GDS signoff judged, not a file at its path since."""
        from pathlib import Path
        from sipath.fingerprint import file_hash
        from sipath.steps import finish
        with tempfile.TemporaryDirectory() as td:
            gds = Path(td, "blk.gds")
            gds.write_text("layout")
            source = types.SimpleNamespace(id="signoff.0", outputs={"gds": str(gds), "signoff": None},
                                           artifacts={str(gds): file_hash(str(gds))})
            ctx = types.SimpleNamespace(design=None, session=None, params={}, parent=source)
            gds.write_text("")
            with unittest.mock.patch("sipath.verdict.layout_source", return_value=(source, [])), \
                    self.assertRaisesRegex(RuntimeError, "not the one signoff judged"):
                finish.views(ctx)

    def test_views_take_the_lvs_reference_and_parasitics_signoff_used(self):
        """#104: full signoff, then a DRC-only check that streams its own GDS: the views' CDL comes from the
        report whose LVS stands on this layout (it was lost, and a parent then black-boxed both instances); a
        passing LVS without its reference fails the step. The SPEFs the timing views come from must be the ones
        extraction wrote (an edited *C_UNIT passed in a fork)."""
        from pathlib import Path
        from sipath.fingerprint import file_hash
        from sipath.steps import finish
        with tempfile.TemporaryDirectory() as td:
            def attempt(id_, step, parent, files=(), **outputs):
                d = Path(td, id_)
                d.mkdir()
                a = types.SimpleNamespace(id=id_, step=step, kind="step", parent=parent, outputs=dict(outputs),
                                          metrics={}, dir=str(d))
                for name, text in files:
                    Path(d, name).write_text(text)
                return a

            def report(a, checks, failures=()):
                path = Path(a.dir, "signoff.json")
                _write_json(path, {"pass": not failures, "checks": checks, "required": checks,
                                   "failures": list(failures)})
                a.outputs["signoff"], a.metrics["signoff_pass"] = str(path), not failures

            def seal(a):
                a.artifacts = {str(p): file_hash(str(p)) for p in Path(a.dir).iterdir()}
            ext = attempt("extract.0", "extract", None, [("blk.spef", "*C_UNIT 1 PF\n")])
            ext.outputs["spef_corners"] = {"tt": str(Path(ext.dir, "blk.spef"))}
            full = attempt("signoff.0", "signoff", ext, [("blk.gds", "gds"), ("blk.cdl", ".SUBCKT blk a\n.ENDS\n")],
                           check_only="signoff")
            full.outputs["gds"] = str(Path(full.dir, "blk.gds"))
            report(full, ["drc", "lvs", "setup"])
            drc = attempt("drc.0", "drc", full, [("blk.gds", "gds")], check_only="drc")
            drc.outputs["gds"] = str(Path(drc.dir, "blk.gds"))
            report(drc, ["drc"])
            for a in (ext, full, drc):
                seal(a)
            out = Path(td, "views.0")

            def ancestor_output(key):
                a = drc
                while a is not None and key not in a.outputs:
                    a = a.parent
                return a.outputs[key]
            ctx = types.SimpleNamespace(design=types.SimpleNamespace(top="blk", is_core=True), session=None, params={},
                                        parent=drc, path=lambda n: str(out / n), dir=str(out), metrics={},
                                        outputs={}, ancestor_output=ancestor_output,
                                        pdk=types.SimpleNamespace(analysis_corners=lambda: [
                                            types.SimpleNamespace(name="tt", process="")]))

            def lef(s, path, bloat):
                Path(path).write_text("MACRO blk\nEND blk\n")
            with unittest.mock.patch.object(finish.finish_ops, "write_abstract_lef", lef), \
                    unittest.mock.patch.object(finish.finish_ops, "write_netlists", lambda *a: None), \
                    unittest.mock.patch.object(finish.finish_ops, "signal_ports", lambda s: set()), \
                    unittest.mock.patch.object(finish, "grid_nets", lambda d: set()), \
                    unittest.mock.patch.object(finish, "corner_models", lambda *a: {}):
                finish.views(ctx)
                self.assertEqual(Path(out, "views", "blk.cdl").read_text(), ".SUBCKT blk a\n.ENDS\n")
                self.assertEqual(ctx.outputs["views"]["source"], "drc.0")  # the GDS: the nearest one written
                self.assertTrue(ctx.metrics["views_signoff_passed"])
                os.remove(Path(full.dir, "blk.cdl"))
                with self.assertRaisesRegex(RuntimeError, "LVS passed in signoff.0 but its reference netlist"):
                    finish.views(ctx)
                Path(full.dir, "blk.cdl").write_text(".SUBCKT blk a\n.ENDS\n")
                Path(ext.dir, "blk.spef").write_text("*C_UNIT 1 FF\n")
                with self.assertRaisesRegex(RuntimeError, r"extracted parasitics are not the ones extraction wrote "
                                                          r"\(extract.0: files differ"):
                    finish.views(ctx)

    def test_lost_signoff_evidence_invalidates_the_producer_and_descendants(self):
        from pathlib import Path
        from sipath import verdict
        def check(ctx):
            path = ctx.path("signoff.json")
            _write_json(path, {"pass": False, "required": ["setup"], "checks": ["setup"],
                               "failures": ["setup: negative slack"]})
            ctx.outputs["signoff"] = path
            ctx.metrics.update(wns=0.0, signoff_pass=False)
        inconsistent = '{"pass":true,"checks":["setup"],"required":["setup"],"failures":[]}'
        # #98: the verdict and the attempt agree (failed), but the failures were emptied
        contradictory = '{"pass":false,"checks":["setup"],"required":["setup"],"failures":[]}'
        for damaged in (None, "{", '{"pass":false}', inconsistent, contradictory):
            with self.subTest(damaged=damaged), tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                producer = f.step("timing_review", check).selected
                views = demo.fake_step()
                views.layout_read_only = True
                f.step("views", views, parent=producer)
                path = Path(producer.outputs["signoff"])
                if damaged is None:
                    path.unlink()
                else:
                    path.write_text(damaged)
                self.assertNotEqual(verdict.exit_code(f.verification()), 0)
                f = self.flow(td, resume=True)
                self.assertIsNone(f.head)
                fresh = f.step("timing_review", check).selected
                self.assertNotEqual(fresh.id, producer.id)
                self.assertFalse(f.step("views", views, parent=fresh).resumed)
                self.assertEqual(verdict.exit_code(f.verification()), 1)

    def test_an_imported_steps_code_is_in_its_fingerprint(self):
        from sipath import designfile, params, steps
        with tempfile.TemporaryDirectory() as td:
            mod = os.path.join(td, "mods")
            os.makedirs(mod)
            src = os.path.join(mod, "review_step_mod.py")
            with open(src, "w") as fh:
                fh.write("def mystep(ctx):\n    ctx.metrics['wns'] = 1.0\n")
            sys.path.insert(0, mod)
            self.addCleanup(sys.path.remove, mod)
            self.addCleanup(lambda: (steps.STEPS.pop("review_step_mod:mystep", None),
                                     params.STEP_PARAMS.pop("review_step_mod:mystep", None),
                                     params.DECLARED.pop("review_step_mod:mystep", None),
                                     sys.modules.pop("review_step_mod", None)))
            run = os.path.join(td, "run")
            items = lambda: designfile.resolve_steps([{"step": "review_step_mod:mystep"}])  # noqa: E731
            designfile.run_items(self.flow(run), items())
            f2 = self.flow(run, resume=True)
            designfile.run_items(f2, items())
            self.assertEqual(f2.stale, [])  # unchanged: reused
            with open(src, "a") as fh:
                fh.write("    ctx.metrics['wns'] = 2.0\n")
            f3 = self.flow(run, resume=True)
            designfile.run_items(f3, items())
            self.assertEqual([s["step"] for s in f3.stale], ["mystep"])

    def test_two_functions_of_one_module_are_two_steps(self):
        from sipath import designfile, params, steps
        with tempfile.TemporaryDirectory() as td:
            mod = os.path.join(td, "mods")
            os.makedirs(mod)
            with open(os.path.join(mod, "review_two_mod.py"), "w") as fh:
                fh.write("def one(ctx):\n    ctx.metrics['wns'] = 1.0\n\n\ndef two(ctx):\n    ctx.metrics['wns'] = 2.0\n")
            sys.path.insert(0, mod)
            self.addCleanup(sys.path.remove, mod)
            for ref in ("review_two_mod:one", "review_two_mod:two"):
                self.addCleanup(lambda r=ref: (steps.STEPS.pop(r, None), params.STEP_PARAMS.pop(r, None),
                                               params.DECLARED.pop(r, None)))
            self.addCleanup(sys.modules.pop, "review_two_mod", None)
            run = os.path.join(td, "run")
            designfile.run_items(self.flow(run), designfile.resolve_steps([{"step": "x", "fn": "review_two_mod:one"}]))
            f2 = self.flow(run, resume=True)  # the same name and parameters, the module unchanged: another function
            designfile.run_items(f2, designfile.resolve_steps([{"step": "x", "fn": "review_two_mod:two"}]))
            self.assertEqual([s["step"] for s in f2.stale], ["x"])
            self.assertEqual(f2.steps["x"].selected.metrics["wns"], 2.0)

    def test_a_step_registered_under_another_name_gets_its_declared_defaults(self):
        from sipath import params, registry, steps
        seen = {}

        def my_fill_impl(ctx):
            seen.update(ctx.params)
            ctx.metrics["wns"] = 0.0
        registry.register_step("review_myfill", my_fill_impl, params=[params.Param("density", "float", 0.42, "target")])
        self.addCleanup(lambda: (steps.STEPS.pop("review_myfill"), params.STEP_PARAMS.pop("review_myfill"),
                                 params.DECLARED.pop("review_myfill")))
        with tempfile.TemporaryDirectory() as td:
            self.flow(td).step("review_myfill", registry.STEPS["review_myfill"])
        self.assertEqual(seen.get("density"), 0.42)

    def test_a_budget_stops_the_attempts_later_processes_too(self):
        import time as _t
        from sipath.tools import process
        log = []

        def step(ctx):  # several tool processes one after another, each failure caught (a signoff job does)
            for _ in range(3):
                try:
                    process.run(["sleep", "1.5"], tracker=ctx.processes)
                    log.append("ran")
                except process.ProcessCancelled:
                    log.append("cancelled")
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td, step_budget_s=0.5)
            t0 = _t.time()
            with self.assertRaises(StepFailed):  # no attempt finished inside the time box
                f.step("s", step)
            self.assertLess(_t.time() - t0, 1.4)
        self.assertEqual(log, ["cancelled"] * 3)
        self.assertEqual(f.attempts[0].status, "budget")


from .test_classic import ClassicImport, ClassicVersionThree


class CliExitCodes(unittest.TestCase):
    """Project review, batch 1: a run's exit status says what it established, not only that it ended."""

    place, route = staticmethod(RunHead.place), staticmethod(RunHead.route)

    def test_exit_code_of_a_verdict(self):
        from sipath.verdict import exit_code
        for execution, verification, want in (("completed", "passed", 0), ("completed", "omitted", 0),
                                              ("completed", "completed", 0), ("completed", "failed", 1),
                                              ("completed", "inconclusive", 3), ("failed", "passed", 1),
                                              ("budget", "passed", 3), ("cancelled", "omitted", 3),
                                              ("empty", "completed", 1)):
            self.assertEqual(exit_code({"execution": execution, "verification": verification}), want,
                             (execution, verification))

    def test_run_exits_nonzero_on_a_failed_verdict_and_on_a_stop(self):
        import contextlib
        import io
        from unittest import mock
        from sipath import __main__ as cli, designfile
        from sipath.scheduler import StepFailed
        with tempfile.TemporaryDirectory() as td:
            f = RunHead.flow(self, td)
            designfile.run_items(f, RunHead.items(self))
            v = dict(f.verification(), verification="failed", checks={"setup": {"status": "failed", "required": True}})
            f.verification = lambda: v
            out = io.StringIO()
            with mock.patch.object(designfile, "run", lambda *a, **k: f), contextlib.redirect_stdout(out):
                rc = cli.main(["run", "gcd8", td, "--resume"])
            self.assertEqual(rc, 1)
            self.assertIn("verification FAILED", out.getvalue())

            def stops(*a, **k):
                raise StepFailed("step route: no successful attempt")
            out = io.StringIO()
            with mock.patch.object(designfile, "run", stops), contextlib.redirect_stdout(out):
                rc = cli.main(["run", "gcd8", td, "--resume"])
            self.assertEqual(rc, 1)
            self.assertIn("StepFailed: step route", out.getvalue())


class SourceCorrectness(unittest.TestCase):
    """Project review, batch 1: smaller correctness defects in parsing, units and checks."""

    def test_sdc_options_and_commented_clocks(self):
        from sipath import sdc, synth
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "a.sdc")
            with open(p, "w") as fh:
                fh.write("# create_clock -period 2 [get_ports old]\n"
                         "create_clock -name c -period 10 [get_ports -quiet clk]\n")
            self.assertEqual(sdc.clock_ports(p), ["clk"])
            self.assertEqual(synth.clock_period_ps(p), 10000.0)

    def test_offset_buses_keep_their_indices(self):
        from sipath.netlist import parse_verilog
        src = ("module t(a, y);\ninput [8:1] a;\noutput [3:0] y;\nwire [2:1] w;\nassign y = a[4:1];\n"
               "sky130_fd_sc_hd__buf_1 b (.A(a), .X(w));\nendmodule\n")
        mods = parse_verilog(src)
        m = mods[0] if isinstance(mods, list) else next(iter(mods.values())) if isinstance(mods, dict) else mods
        self.assertEqual(m.ports[0].bits(), [f"a[{i}]" for i in range(1, 9)])
        self.assertEqual(m.wires, ["w[1]", "w[2]"])
        self.assertIn("input [8:1] a;", m.to_verilog() if hasattr(m, "to_verilog") else str(m))

    def test_eco_ops_refuse_the_pdks_dont_use_cells(self):
        from sipath import eco
        pdk = sky130hd("/p")
        d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
        with self.assertRaisesRegex(ValueError, "dont_use"):
            eco.check_ops([{"op": "resize", "inst": "u1", "master": "sky130_fd_sc_hd__lpflow_inputiso0p_1"}], pdk, d)
        eco.check_ops([{"op": "resize", "inst": "u1", "master": "sky130_fd_sc_hd__buf_4"}], pdk, d)

    def test_micron_boxes_round_to_the_grid(self):
        from sipath.steps import structure
        self.assertEqual(int(round(1.005 * 1000)), 1005)
        with open(structure.__file__) as fh:
            src = fh.read()
        self.assertNotRegex(src, r"\bint\([^()]*\* dbu\)")  # truncation lost a site at exact boundaries

    def test_macro_supplies_connect_literally_and_by_ground_kind(self):
        from sipath import tcl
        d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def",
                   macros=[Macro("bank[0].u_ram", "ram", "ram.lef", supplies={"vccd1": "VDD", "vssd1": "VSS"})],
                   supply_names={"VDD": "VPWR", "VSS": "VGND"})
        out = tcl.global_connect(d, sky130hd("/p"))
        from sipath.tclquote import tcl_words
        line = next(ln for ln in out.splitlines() if "vccd1" in ln)
        self.assertIn("-inst_pattern [::flow_inst_pattern {bank[0].u_ram}]", line)
        self.assertRegex(out, r"-net VGND .*-pin_pattern vssd1 -ground")
        self.assertRegex(out, r"-net VPWR .*-pin_pattern vccd1 -power")
        self.assertTrue(d.is_ground("VGND") and not d.is_ground("VPWR"))

    def test_limits_do_not_fall_back_to_the_routers_drc(self):
        from sipath import limits, fingerprint
        with tempfile.TemporaryDirectory() as td:
            so = os.path.join(td, "signoff.json")
            _write_json(so, {"drc": {"run": False}, "timing": {"corners": {}}, "pass": False})
            _write_json(os.path.join(td, "graph.json"), {"head": "signoff.0", "attempts": [
                {"id": "signoff.0", "step": "signoff", "parent": None, "status": "selected", "started_at": 1,
                 "finished_at": 2, "metrics": {"drc": 0}, "outputs": {"signoff": so},
                 "artifacts": {so: fingerprint.file_hash(so)}}],
                "steps": {"signoff": {"selected": "signoff.0"}}})
            self.assertIsNone(limits.run_metrics(td, "signoff")["drc"])

    def test_lvs_full_reports_why_without_a_verdict(self):
        with open(os.path.join(os.path.dirname(eco_module_path()), "lvs_full.py")) as fh:
            src = fh.read()
        self.assertNotIn("p.returncode", src)  # process.Result has rc: the old name raised AttributeError


def _write_text(path, text):
    with open(path, "w") as fh:
        fh.write(text)


def _read_text(path):
    with open(path) as fh:
        return fh.read()


def _read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def eco_module_path():
    from sipath import eco
    return eco.__file__


class WorkdirSafety(unittest.TestCase):
    """Project review, batch 3: one run writes a workdir at a time; a mistyped option never overwrites a run."""

    def flow(self, td, resume=False):
        return Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                    demo.fake_factory(), validate_inputs=False, resume=resume)

    def test_another_process_holding_the_workdir_is_refused(self):
        import subprocess
        import time as _t
        with tempfile.TemporaryDirectory() as td:
            code = ("import sys, time; from sipath.tests.test_unit import WorkdirSafety as W; "
                    "f = W.flow(None, sys.argv[1]); print('held', flush=True); time.sleep(30)")
            p = subprocess.Popen([sys.executable, "-c", code, td], stdout=subprocess.PIPE, text=True,
                                 cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
            try:
                self.assertEqual(p.stdout.readline().strip(), "held")
                with self.assertRaisesRegex(RuntimeError, "in use by another process"):
                    self.flow(td)
            finally:
                p.kill()
                p.wait()
                p.stdout.close()
            _t.sleep(0.1)
            self.flow(td)  # free again once it exited

    def test_a_newer_flow_in_this_process_takes_over_and_the_older_stops_writing(self):
        with tempfile.TemporaryDirectory() as td:
            old = self.flow(td)
            old.step("a", demo.fake_step())
            new = self.flow(td, resume=True)
            ran = []
            for call in (lambda: old.step("b", lambda ctx: ran.append(1), parent=old.steps["a"].selected),
                         lambda: old.extend("a", lambda ctx: ran.append(1), [{"k": 9}]),
                         lambda: old.keep("a", 2),
                         lambda: old.fork(old.steps["a"].selected.id, os.path.join(td, "fork"))):
                with self.assertRaisesRegex(RuntimeError, "opened again"):
                    call()
            self.assertEqual(ran, [])  # refused before any step function ran
            new.step("b", demo.fake_step(), parent=new.steps["a"].selected)
            self.assertIn("b", _read_json(os.path.join(td, "graph.json"))["steps"])

    def test_a_closed_flow_gives_the_workdir_up_and_refuses_work(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            f.step("a", demo.fake_step())
            f.close()
            with self.assertRaisesRegex(RuntimeError, "closed"):
                f.step("b", demo.fake_step(), parent=f.steps["a"].selected)
            self.flow(td, resume=True).step("b", demo.fake_step())  # the workdir is free

    def test_the_cli_never_overwrites_a_recorded_run(self):
        import contextlib
        import io
        from sipath import __main__ as cli
        with tempfile.TemporaryDirectory() as td:
            _write_json(os.path.join(td, "graph.json"), {"attempts": []})
            err = io.StringIO()
            for argv in (["run", "gcd8", td], ["run", "gcd8", td, "--resum"], ["run", "gcd8", td, "--resume", "--fresh"]):
                with contextlib.redirect_stderr(err):
                    self.assertEqual(cli.main(argv), 2, argv)
            self.assertIn("--resume continues it, --fresh starts over", err.getvalue())
            self.assertIn("unknown option --resum", err.getvalue())

    def test_help_runs_nothing(self):
        import contextlib
        import io
        from unittest import mock
        from sipath import __main__ as cli
        out = io.StringIO()
        with mock.patch.object(cli, "install_pdk", side_effect=AssertionError("ran")), \
                mock.patch.object(cli, "setup_placer", side_effect=AssertionError("ran")), contextlib.redirect_stdout(out):
            for c in ("install-pdk", "setup-placer", "install-tools", "run"):
                self.assertEqual(cli.main([c, "--help"]), 0)
        self.assertIn("python3 -m sipath install-pdk", out.getvalue())
        self.assertNotIn("python3 -m sipath validate", out.getvalue().split("install-pdk", 1)[1][:300])


class McpSafety(unittest.TestCase):
    """Project review, batch 3: the MCP tools validate what they are given and say what they can do."""

    def test_close_waits_for_all_checkpoint_inspections(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from sipath import mcp_server, viz

        server = mcp_server.Server()
        started, finish = [Event(), Event()], [Event(), Event()]

        def hold(i):
            def inspect(*args, **kwargs):
                started[i].set()
                self.assertTrue(finish[i].wait(10))
            return inspect

        with tempfile.TemporaryDirectory() as td, ThreadPoolExecutor(max_workers=2) as pool, \
                unittest.mock.patch.object(viz, "draw", side_effect=hold(0)), \
                unittest.mock.patch.object(viz, "render", side_effect=hold(1)):
            a = types.SimpleNamespace(id="place.0", checkpoint="place.odb")
            flow = unittest.mock.Mock(workdir=td, attempts=[a])
            server.runs["trial"] = {"flow": flow}
            server.runs["other"] = {"flow": unittest.mock.Mock()}
            try:
                drawing = pool.submit(server.draw_checkpoint, "trial", a.id)
                rendering = pool.submit(server.render_checkpoint, "trial", a.id)
                self.assertTrue(all(e.wait(5) for e in started))
                self.assertTrue(server.close_run("other")["closed"])
                with self.assertRaisesRegex(mcp_server.ToolError, "busy"):
                    server.close_run("trial")
                finish[0].set()
                drawing.result(timeout=5)
                with self.assertRaisesRegex(mcp_server.ToolError, "busy"):
                    server.close_run("trial")
                flow.close.assert_not_called()
            finally:
                for event in finish:
                    event.set()
            rendering.result(timeout=5)
            self.assertTrue(server.close_run("trial")["closed"])
            flow.close.assert_called_once()
            with self.assertRaisesRegex(mcp_server.ToolError, "unknown run"):
                server.draw_checkpoint("trial", a.id)

    def test_failed_checkpoint_query_releases_run(self):
        from sipath import mcp_server
        server = mcp_server.Server()
        a = types.SimpleNamespace(id="place.0", checkpoint="place.odb")
        flow = unittest.mock.Mock(workdir="run", attempts=[a])
        server.runs["trial"] = {"flow": flow}

        def fail(*args, **kwargs):
            with self.assertRaisesRegex(mcp_server.ToolError, "busy"):
                server.close_run("trial")
            raise RuntimeError("cannot start session")

        with unittest.mock.patch.object(mcp_server, "OpenRoadSession", side_effect=fail), \
                self.assertRaisesRegex(RuntimeError, "cannot start session"):
            server.query_checkpoint("trial", a.id, "expr 1")
        self.assertTrue(server.close_run("trial")["closed"])

    def test_checkpoint_tools_use_each_runs_configured_runner(self):
        from sipath import mcp_server, viz
        s = mcp_server.Server()
        with tempfile.TemporaryDirectory() as td, \
                unittest.mock.patch.object(mcp_server, "OpenRoadSession") as session, \
                unittest.mock.patch.object(mcp_server.tcl, "load_checkpoint", return_value="load"), \
                unittest.mock.patch.object(viz, "draw") as draw, unittest.mock.patch.object(viz, "render") as render:
            for name in ("one", "two"):
                a = types.SimpleNamespace(id="place.0", checkpoint=os.path.join(td, name + ".odb"), status="selected",
                                          dir=os.path.join(td, name))
                flow = types.SimpleNamespace(workdir=td, runner=object(), pdk=None, design=None, attempts=[a])
                s.runs[name] = {"flow": flow}
            for name in ("one", "two", "one"):
                runner = s.runs[name]["flow"].runner
                s.query_checkpoint(name, "place.0", "expr 1")
                s.draw_checkpoint(name, "place.0")
                s.render_checkpoint(name, "place.0")
                self.assertIs(session.call_args.args[1], runner)
                self.assertIs(draw.call_args.args[2], runner)
                self.assertIs(render.call_args.args[2], runner)

    def test_a_query_that_changes_a_finished_attempt_is_an_error_where_nothing_isolates_it(self):
        """#781: the native runtime has no read-only mounts, so the files are compared."""
        from sipath import mcp_server
        with tempfile.TemporaryDirectory() as td:
            done, busy = os.path.join(td, "place", "0"), os.path.join(td, "cts", "0")
            for d in (done, busy):
                os.makedirs(d)
                for n in ("a.odb", "a.def"):
                    with open(os.path.join(d, n), "w") as f:
                        f.write("before")
            odb = os.path.join(done, "a.odb")
            flow = types.SimpleNamespace(workdir=td, pdk=None, design=None, runner=types.SimpleNamespace(isolates=False),
                                         attempts=[types.SimpleNamespace(id="place.0", checkpoint=odb, status="selected",
                                                                         dir=done),
                                                   types.SimpleNamespace(id="cts.0", checkpoint=None, status="running",
                                                                         dir=busy)])
            s, seen = mcp_server.Server(), []
            s.runs["r"] = {"flow": flow}

            def write(path, text="after"):
                with open(path, "w") as f:
                    f.write(text)

            class Session:
                def __init__(self, workdir, runner, timeout, read_only=False):
                    seen.append(read_only)

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def run(self, script):
                    if callable(script):
                        script()
                    return types.SimpleNamespace(value="1", output="")

            def refuse():
                write(odb, "changed, then an error")
                raise mcp_server.TclError("x", "boom", "", "")

            with unittest.mock.patch.object(mcp_server, "OpenRoadSession", Session), \
                    unittest.mock.patch.object(mcp_server.tcl, "load_checkpoint", return_value="load"):
                self.assertEqual(s.query_checkpoint("r", "place.0", "expr 1")["result"], "1")
                # another attempt that is still running writes its own files meanwhile
                s.query_checkpoint("r", "place.0", lambda: write(os.path.join(busy, "a.def")))
                for change in (lambda: write(odb), lambda: os.remove(os.path.join(done, "a.def")), refuse):
                    with self.assertRaisesRegex(mcp_server.ToolError, "changed files of the run: .*place/0/a.*resume: true"):
                        s.query_checkpoint("r", "place.0", change)
                flow.runner.isolates = True  # nothing to compare: the mounts are read-only
                s.query_checkpoint("r", "place.0", lambda: write(odb, "x"))
            self.assertTrue(all(seen))

    def test_a_read_only_session_mounts_only_its_own_directory_writable(self):
        from sipath.tools.openroad.session import DockerRunner, NativeRunner, OpenRoadSession
        with tempfile.TemporaryDirectory() as td:
            run, pdk = os.path.join(td, "run"), os.path.join(td, "pdk")
            q = os.path.join(run, "_queries", "1")
            for d in (q, pdk):
                os.makedirs(d)
            r = DockerRunner("img", mounts=[run, pdk, os.path.join(td, "gone")], platform="linux/amd64")

            def mounts(**options):
                c = r.command(q, "n", **options)
                return {c[i + 1] for i, x in enumerate(c) if x == "-v"}
            self.assertEqual(mounts(), {f"{m}:{m}" for m in (run, pdk, q)})
            self.assertEqual(mounts(read_only=True), {f"{run}:{run}:ro", f"{pdk}:{pdk}:ro", f"{q}:{q}"})
            self.assertTrue(r.isolates)
            asked = []
            stand_in = types.SimpleNamespace(command=lambda w, name, **options: asked.append(options) or ["true"],
                                             kill=lambda name: None)
            for options in ({}, {"read_only": True}):
                OpenRoadSession(q, stand_in, **options).close()
            self.assertEqual(asked, [{}, {"read_only": True}])
            n = NativeRunner("openroad")
            self.assertEqual(n.command(q, "n", read_only=True), n.command(q, "n"))
            self.assertFalse(n.isolates)

    def test_a_query_loses_every_command_named_like_a_writer(self):
        import re
        from sipath import mcp_server
        writer = re.compile(mcp_server.QUERY_WRITERS)
        for c in ("write_db", "write_db_cmd", "write_verilog_cmd", "dbBlock_writeDb", "dbDatabase_write", "write_def",
                  "save_image", "save_image_cmd", "web_save_report", "dump_heatmap", "blif_dump", "tee",
                  "teeFileBegin", "redirect_file_begin", "redirect_file_append_begin", "redirectFileBegin", "log_begin",
                  "open_metrics", "bench_verilog", "gen_rcx_model", "create_wl_report_file"):
            self.assertRegex(c, writer)
        for c in ("report_checks", "report_design_area_metrics", "redirect_string_begin", "with_output_to_variable",
                  "getInsts", "get_cells", "puts", "report_wire_length", "estimate_parasitics", "log_end", "read_db"):
            self.assertNotRegex(c, writer)

    def test_query_checkpoint_is_not_advertised_as_read_only(self):
        from sipath import mcp_server
        q = next(t for t in mcp_server.TOOLS if t["name"] == "query_checkpoint")
        self.assertFalse(q["annotations"]["readOnlyHint"])
        self.assertIn("interp", mcp_server.QUERY_BLOCKED)

    def test_query_guard_refuses_pipes_and_child_interpreters(self):
        import shutil
        import subprocess
        from sipath import mcp_server
        if not shutil.which("tclsh"):
            self.skipTest("no tclsh")
        guard = "".join(f"catch {{rename {c} {{}}}}\n" for c in mcp_server.QUERY_BLOCKED) + mcp_server.QUERY_OPEN_GUARD
        for probe in ('open "|echo PIPE"', "interp create x"):
            r = subprocess.run(["tclsh"], input=guard + f"puts [catch {{{probe}}} m]\n", capture_output=True, text=True)
            self.assertEqual(r.stdout.strip().splitlines()[-1], "1", (probe, r.stdout, r.stderr))

    def test_the_agent_example_leaves_arbitrary_tcl_out(self):
        from sipath import mcp_server
        from sipath.examples import agent_sdk
        names = {f"mcp__sipath__{t['name']}" for t in mcp_server.TOOLS}
        default = agent_sdk.allowed_tools()
        self.assertNotIn("mcp__sipath__query_checkpoint", default)
        self.assertEqual(set(default), names - {"mcp__sipath__query_checkpoint"})  # by name, no wildcard
        self.assertFalse(any("*" in n for n in default))
        self.assertIn("mcp__sipath__query_checkpoint", agent_sdk.allowed_tools(allow_tcl=True))
        with open(agent_sdk.__file__) as fh:
            self.assertNotIn('"mcp__sipath__*"', fh.read())

    def test_tool_arguments_are_checked(self):
        from sipath.mcp_server import Server, ToolError
        s = Server()
        for bad in ("false", "yes", 1):
            with self.assertRaises(ToolError):
                s._bool(bad if bad != "false" else "maybe", "resume")
        self.assertFalse(s._bool("false", "resume"))
        with self.assertRaisesRegex(ToolError, "bad arguments"):
            s.call("list_designs", {"nope": 1})
        with tempfile.TemporaryDirectory() as td:
            _write_json(os.path.join(td, "graph.json"), {"attempts": []})
            with self.assertRaisesRegex(ToolError, "holds a run"):
                s.open_run("gcd8", td)


class UserSurface(unittest.TestCase):
    """Project review, batch 4: explore mode, plans and parameters say before a run what the run would refuse."""

    def test_explore_drops_the_check_steps(self):
        from sipath import designfile
        spec = [{"step": s} for s in ("synth", "floorplan", "place", "cts", "route_digital", "extract", "timing",
                                      "drc", "lvs", "precheck", "signoff")]
        self.assertEqual([i["step"] for i in designfile.explore_flow(spec)],
                         ["synth", "floorplan", "place", "cts", "route_digital"])

    def test_abc_sweep_names_are_checked(self):
        from sipath import params
        for ok in ("auto", "off", "delay", "delay_map, area_map", "speed"):
            params.check("synth", {"abc_sweep": ok})
        for bad in ("dealy", "delay_map,nope", ","):
            with self.assertRaises(ValueError):
                params.check("synth", {"abc_sweep": bad})

    def test_a_plan_names_missing_inputs_and_bad_parameters(self):
        import yaml
        from sipath import designfile
        ex = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")
        with open(os.path.join(ex, "gcd8.yaml")) as fh:
            d = yaml.safe_load(fh)
        d["sdc"] = os.path.join(ex, d["sdc"])
        with tempfile.TemporaryDirectory() as td:
            d["rtl"] = [os.path.join(td, "nonexist.v")]
            d["flow"] = [{"step": "synth", "variants": [{"abc_sweep": "dealy"}]}, {"step": "floorplan"}]
            path = os.path.join(td, "d.yaml")
            with open(path, "w") as fh:
                yaml.safe_dump(d, fh)
            p = designfile.plan(path, td)
        self.assertTrue(any("abc_sweep" in x for x in p["problems"]), p["problems"])
        self.assertTrue(any("nonexist.v" in x for x in p["problems"]), p["problems"])
        self.assertIn("problem:", designfile.plan_text(p))

    def test_live_setup_skip_and_missing_unittest_summary(self):
        import io
        import subprocess
        from pathlib import Path
        from unittest import mock
        from sipath.tests import run_live
        with tempfile.TemporaryDirectory() as td, mock.patch("sys.stdout", new_callable=io.StringIO):
            pkg = Path(td, "sipath", "tests")
            pkg.mkdir(parents=True)
            (pkg.parent / "__init__.py").touch()
            (pkg / "__init__.py").touch()
            (pkg / "test_live.py").write_text(
                "import unittest\n"
                "class Fixture(unittest.TestCase):\n"
                "    @classmethod\n"
                "    def setUpClass(cls): raise unittest.SkipTest('no PDK')\n"
                "    def test_one(self): self.fail()\n"
                "class Control(unittest.TestCase):\n"
                "    def test_one(self): pass\n")
            run = subprocess.run
            with mock.patch.object(run_live.subprocess, "run", side_effect=lambda *a, **kw: run(*a, cwd=td, **kw)):
                self.assertEqual(run_live.main(["Fixture"]), 1)
                self.assertEqual(run_live.main(["--allow-skips", "Fixture"]), 0)
                self.assertEqual(run_live.main(["Control"]), 0)
            broken = subprocess.CompletedProcess([], 0, "Ran 1 test in 0.001s", "")
            with mock.patch.object(run_live.subprocess, "run", return_value=broken):
                self.assertEqual(run_live.main(["--allow-skips", "Fixture"]), 1)

    def test_a_live_class_that_only_skipped_is_not_a_pass(self):
        from unittest import mock
        from sipath.tests import run_live
        fake = {"class": "LiveX", "rc": 0, "seconds": 1.0, "tests": 2, "skipped": 2, "durations": [], "output": ""}
        with mock.patch.object(run_live, "run_class", lambda n, env: dict(fake, **{"class": n})), \
                mock.patch("sys.stdout", new_callable=__import__("io").StringIO):
            self.assertEqual(run_live.main(["-j", "1", "LiveX"]), 1)
            self.assertEqual(run_live.main(["-j", "1", "--allow-skips", "LiveX"]), 0)


class ToolStartup(unittest.TestCase):
    """Review: a tool that does not say its version is reported with its own diagnostic, not an IndexError."""

    def test_a_version_probe_reports_what_the_tool_said(self):
        import subprocess
        from unittest import mock
        from sipath.tools.openroad import session
        r = session.NativeRunner("/x/openroad")
        for proc, want in ((subprocess.CompletedProcess([], 0, "26Q3-1867\n", ""), "26Q3-1867"),):
            with mock.patch.object(session.subprocess, "run", return_value=proc):
                self.assertEqual(r.version(), want)
        for proc, said in ((subprocess.CompletedProcess([], 0, "", ""), "no output at all"),
                           (subprocess.CompletedProcess([], 127, "", "error while loading shared libraries: libX.so"),
                            "libX.so"),
                           (subprocess.CompletedProcess([], 1, "\n\n", "Segmentation fault"), "Segmentation fault")):
            with mock.patch.object(session.subprocess, "run", return_value=proc):
                with self.assertRaisesRegex(session.VersionError, said):
                    r.version()

    def test_validate_says_when_openroad_does_not_start(self):
        import contextlib
        import io
        from unittest import mock
        from sipath import __main__ as cli
        from sipath.tools.openroad import session
        runner = mock.Mock(kind="native", version=mock.Mock(side_effect=session.VersionError("openroad -version exited 127: libX.so")))
        err = io.StringIO()
        with mock.patch.object(session, "find_openroad", return_value=runner), contextlib.redirect_stderr(err), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.validate(), 1)
        self.assertIn("does not start", err.getvalue())


from .test_repair_guard import RepairGuard


class DrvScope(unittest.TestCase):
    """#9: the electrical gate counts standard cells by default and every pin with drv_scope all."""
    REPORT = ("max slew\n\nPin   Limit   Slew   Slack\n----\n"
              "u_sram/clk0   0.75   1.20   -0.45 (VIOLATED)\n"
              "_12_/A   0.75   0.90   -0.15 (VIOLATED)\n\n"
              "max capacitance\n\nPin   Limit   Cap   Slack\n----\n"
              "dout[3]   0.20   0.31   -0.11 (VIOLATED)\n"
              "u_sram/dout0[1]   0.20   0.25   -0.05 (VIOLATED)\n\n"
              "max fanout\n\nPin   Limit   Fanout   Slack\n----\n")

    def _counts(self, scope):
        from unittest import mock
        from sipath.steps import common
        ctx = types.SimpleNamespace(session=None, outputs={})
        with tempfile.TemporaryDirectory() as t:
            f = os.path.join(t, "drv.rpt")
            with open(f, "w") as fh:
                fh.write(self.REPORT)
            with mock.patch.object(common.db, "inst_master_types",
                                   return_value={"u_sram": "BLOCK", "_12_": "CORE"}):
                return common.design_rule_counts(ctx, f, scope), ctx

    def test_core_scope_reports_macro_and_port_violators_apart(self):
        out, ctx = self._counts("core")
        self.assertEqual((out["drv_slew"], out["drv_cap"], out["drv_excluded"]), (1, 0, 3))
        self.assertFalse(out["drv_clean"])
        self.assertEqual(out["drv_excluded_by_type"], {"BLOCK": 2, "PORT": 1})
        self.assertEqual(ctx.outputs["drv_excluded_by_type"], {"BLOCK": 2, "PORT": 1})
        self.assertIn({"pin": "dout[3]", "kind": "cap", "type": "PORT"}, out["drv_excluded_pins"])

    def test_all_scope_fails_on_macro_and_port_pins(self):
        out, _ = self._counts("all")
        self.assertEqual((out["drv_slew"], out["drv_cap"], out["drv_excluded"], out["drv_scope"]),
                         (2, 2, 0, "all"))
        from sipath.signoff import sta_failures
        st = {"corners": {}, "expected_corners": [], **out}
        self.assertEqual(sta_failures(st, ["drv"]), ["drv: slew 2, cap 2, fanout 0 on every pin"])
        # a standard-cell-clean design with only macro/port violators: clean in core scope, failing in all
        self.REPORT = self.REPORT.replace("_12_/A   0.75   0.90   -0.15 (VIOLATED)\n", "")
        self.assertTrue(self._counts("core")[0]["drv_clean"])
        self.assertFalse(self._counts("all")[0]["drv_clean"])

    def test_scope_is_validated(self):
        from sipath import params
        with self.assertRaises(ValueError):
            self._counts("macros")
        for step in ("signoff", "timing"):
            params.check(step, {"drv_scope": "all"})
            with self.assertRaises(ValueError):
                params.check(step, {"drv_scope": "every"})


class LayoutSource(unittest.TestCase):
    def test_registered_tool_after_signoff_preserves_layout(self):
        """A SiFT-style ATPG tool passes the signed-off checkpoint through."""
        from unittest.mock import patch
        from sipath import params, registry, verdict

        def signoff(ctx):
            ctx.outputs.update(check_only="signoff", gds=ctx.path("chip.gds"),
                               signoff=Verdict().signoff(ctx.dir, "full"))
            ctx.metrics.update(wns=0.0, signoff_pass=True)

        with tempfile.TemporaryDirectory() as td, patch.dict(registry.STEPS), \
                patch.dict(params.STEP_PARAMS), patch.dict(params.DECLARED):
            @registry.step("post_atpg", tool=True, score="setup_wns")
            def atpg(ctx):
                ctx.outputs["checkpoint"] = ctx.parent.checkpoint
                ctx.metrics["wns"] = 0.0

            flow = BoundedSearch().flow(td)
            self.addCleanup(flow.close)
            signed = flow.step("signoff", signoff).selected
            audit = flow.step("post_atpg", registry.STEPS["post_atpg"], parent=signed).selected
            self.assertEqual(audit.kind, "tool")
            self.assertEqual(flow.verification()["verification"], "passed")
            self.assertFalse(audit.to_json()["modifies_layout"])
            self.assertEqual(verdict.layout_source(audit), (signed, []))
            # A later OpenROAD step (e.g. views) must still load the signed database.
            scripts = []
            flow.checkpoints.load(types.SimpleNamespace(run=scripts.append), flow.pdk, flow.design, audit)
            self.assertIn(f"read_db {signed.checkpoint}", "\n".join(scripts))
            self.assertNotIn("read_verilog", "\n".join(scripts))

    def test_alias_uses_operation_for_layout_freshness(self):
        from sipath import steps, verdict
        with tempfile.TemporaryDirectory() as td:
            flow = BoundedSearch().flow(td)
            source = flow._new_attempt("signoff", 0, {}, None, fn=steps.signoff)
            source.outputs["gds"] = "before.gds"
            for alias in ("ppa", "views", "timing", "signoff", "late_fill", "fill"):
                a = flow._new_attempt(alias, 1, {}, source, fn=steps.fill)
                self.assertTrue(verdict._modifies(a.to_json()))
                self.assertEqual(verdict.layout_source(a), (source, [a.id]))
            audit = flow._new_attempt("summary", 0, {}, source, fn=steps.ppa)
            self.assertFalse(verdict._modifies(audit.to_json()))
            self.assertEqual(verdict.layout_source(audit), (source, []))
            flow.close()

    def test_openframe_consumers_require_one_intact_wrapper_revision(self):
        from pathlib import Path
        from sipath.fingerprint import file_hash
        from sipath.steps.finish import _wrapper_source, integrate, precheck
        from types import SimpleNamespace as NS
        with tempfile.TemporaryDirectory() as td:
            gds, netlist = Path(td, "signed.gds"), Path(td, "powered.v")
            for path in (gds, netlist):
                path.write_text("original")
            signed = NS(id="physical.0", parent=None, outputs=dict(gds=str(gds), verilog_pwr=str(netlist)),
                        artifacts={str(p): file_hash(str(p)) for p in (gds, netlist)})
            timing = NS(id="timing.0", parent=signed, modifies_layout=False,
                        outputs=dict(gds=None, verilog_pwr="later.v"))
            self.assertIs(_wrapper_source(timing, powered=True), signed)
            ctx = NS(parent=timing, design=NS(harness="openframe", harness_options={}),
                     params={}, config=NS(precheck_image="fixture"))
            patch = NS(id="patch.0", parent=signed, outputs={}, modifies_layout=True)
            timing.parent = patch
            for fn in (integrate, precheck):
                with self.assertRaisesRegex(RuntimeError, "patch.0"):
                    fn(ctx)
            timing.parent = signed
            for path in (gds, netlist):
                path.write_text("replacement")
                for fn in (integrate, precheck):
                    with self.assertRaisesRegex(RuntimeError, "artifacts changed"):
                        fn(ctx)
                path.write_text("original")
            del signed.artifacts[str(netlist)]
            with self.assertRaisesRegex(RuntimeError, "verilog_pwr"):
                precheck(ctx)

    def test_the_gds_of_this_layout_skips_checks_and_reports_layout_changes(self):
        """#94/#99: the attempt that wrote this layout's GDS, past checks that write none (gds: null), and the
        steps on the way that may have changed the layout."""
        from sipath.verdict import layout_source

        def a(id_, step, parent, kind="step", **outputs):
            return types.SimpleNamespace(id=id_, step=step, kind=kind, parent=parent, outputs=outputs)
        signoff = a("signoff.0", "signoff", a("extract.0", "extract", None), gds="x.gds")
        timing = a("timing.0", "timing", signoff, gds=None)
        self.assertEqual(layout_source(timing), (signoff, []))
        fill = a("fill.0", "fill", a("views.0", "views", signoff))
        self.assertEqual(layout_source(a("extract.1", "extract", fill)), (signoff, ["extract.1", "fill.0"]))
        self.assertEqual(layout_source(a("eco.0", "eco", signoff, kind="eco")), (signoff, ["eco.0"]))
        self.assertEqual(layout_source(a("extract.0", "extract", None)), (None, ["extract.0"]))


class DensityWithoutDeck(unittest.TestCase):
    def test_a_top_level_density_that_logs_no_layer_fails(self):
        """#779: no marker and no measured layer is not a pass; an embedded macro's is informational."""
        from sipath.signoff import density_failures
        nothing = {"count": 0, "by_rule": {}, "metal_density": {}, "layers": {}, "report": "/r/density.lyrdb"}
        got, = density_failures(nothing, True)
        self.assertIn("logged no layer's density", got)
        self.assertEqual(nothing["scope"], "top level")
        self.assertEqual(density_failures(nothing, False), [])
        self.assertEqual(nothing["scope"], "embedded macro: informational")
        self.assertEqual(density_failures(dict(nothing, metal_density={"m1": 0.0}), True), [])
        # markers fail a top-level layout only, with the layer that is off and what to try
        short = dict(nothing, count=1, by_rule={"M1.j": 1}, metal_density={"Metal1": 0.3}, total_area_um2=1000.0,
                     layers={"Metal1": {"density": 0.3, "min": 0.35, "area_um2": 300.0, "missing_um2": 50.0}})
        got, = density_failures(short, True)
        self.assertRegex(got, r"density: 1 violations \{'M1.j': 1\}: Metal1 30.00%, minimum 35%, 50.0 um2 .*Sweep core_margin")
        self.assertIn("core_margin", short["recommendation"])
        self.assertEqual(density_failures(short, False), [])

    def test_a_required_top_level_density_without_a_deck_fails_the_verdict(self):
        """#96: no density deck fails a top-level layout's density (and so a run requiring it); an embedded
        macro's, informational anyway, is skipped."""
        from sipath import verdict
        from sipath.signoff import density_without_deck
        for top_level, passes in ((True, False), (False, True)):
            with self.subTest(top_level=top_level), tempfile.TemporaryDirectory() as td:
                entry, failure = density_without_deck(top_level)
                self.assertEqual((entry["pass"], failure is None), (passes, passes))
                report = os.path.join(td, "signoff.json")
                _write_json(report, {"pass": passes, "checks": ["density"], "required": ["density"],
                                     "failures": [failure] if failure else [], "density": entry})
                a = {"id": "signoff.0", "step": "signoff", "kind": "step", "status": "selected", "parent": None,
                     "outputs": {"signoff": report}, "metrics": {"signoff_pass": passes}, "params": {}}
                checks, notes = {}, []
                verdict._signoff(a, checks, notes)
                self.assertEqual(checks["density"]["status"], "skipped" if passes else "failed")
                self.assertTrue(checks["density"]["required"])
                if not passes:
                    self.assertIn("signoff.density_deck", checks["density"]["detail"])


class HierarchicalTimingViews(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from bench.qualify_hier_sta import fixture
        from sipath import hier_sta
        self.sta = hier_sta
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "example"
        self.plan = fixture(self.root, self.root)
        self.corner = self.plan["corners"]["slow_max"]
        for corner in self.plan["corners"].values():
            Path(corner["libraries"][0]).write_text("library")
        self.view = self.corner["views"]["block"]

    def test_expand_once_per_master_and_reject_ambiguous_views(self):
        script, meta, (reads, drivers, instances) = self.sta.prepare(self.plan, self.corner, self.root)
        self.assertEqual(script.count("block.v"), 1)
        self.assertEqual(script.count("read_spef -path"), 2)
        self.assertEqual(drivers, {"d/X": "p", "u0/b0/X": "u0/m", "u1/b0/X": "u1/m"})
        self.assertEqual(meta["views"], {"block": "netlist+spef"})
        self.assertEqual([r[0] for r in reads], ["parent", "u0", "u1"])
        self.assertEqual(instances, {"u0": "block", "u1": "block"})
        self.view["liberty"] = "block.lib"
        with self.assertRaisesRegex(ValueError, "mixed"):
            self.sta.prepare(self.plan, self.corner, self.root)
        self.corner["views"]["block"] = {"liberty": "block.lib"}
        script, evidence, _ = self.sta.prepare(self.plan, self.corner, self.root)
        self.assertNotIn("read_spef -path", script)
        self.assertEqual(evidence["views"], {"block": "liberty"})
        self.corner["views"] = {}
        with self.assertRaisesRegex(ValueError, "master view"):
            self.sta.prepare(self.plan, self.corner, self.root)

    def test_literal_bits_in_driver_net_instance_and_path(self):
        from bench.qualify_hier_sta import indexed_fixture
        plan = indexed_fixture(self.root, self.plan)
        corner = plan["corners"]["slow_max"]
        script, meta, (reads, drivers, instances) = self.sta.prepare(plan, corner, self.root)
        self.assertEqual(drivers, {"d[3]/X": "count[3]", "u[3]/b[3]/X": "u[3]/m[3]", "u[4]/b[3]/X": "u[4]/m[3]"})
        self.assertEqual([r[0] for r in reads], ["parent", "u[3]", "u[4]"])
        self.assertEqual(instances, {"u[3]": "block", "u[4]": "block"})
        self.assertEqual(meta["path"], {"from": "a[3]", "through": ["u[3]/b[3]/X"], "to": "y[3]"})
        self.assertIn("read_spef -path {u[3]}", script)
        self.assertIn("get_pins -quiet {u[3]/b[3]/X}", script)
        self.assertIn("get_ports -quiet {a[3]}", script)
        self.assertIn("get_ports -quiet {y[3]}", script)
        for bad in ("a[3:0]", "a[3", "a3]", "a[]", "a[*]", "a[?]", "a[1+2]", "a[$n]", r"a\[3\]",
                    "a[3];exit", "a[3]\n", "a[-1]", "a/[0]", "a[puts x]", "a[３]"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "literal object name"):
                corner["path"]["from"] = bad
                self.sta.prepare(plan, corner, self.root)
        with self.assertRaisesRegex(ValueError, "literal object name"):
            self.sta.prepare(dict(self.plan, top="top[0]"), self.corner, self.root)

    @unittest.skipUnless(shutil.which("tclsh"), "needs tclsh")
    def test_generated_tcl_rejects_lookalikes_missing_pins_and_ambiguous_nets(self):
        import subprocess
        from bench.qualify_hier_sta import indexed_fixture
        plan = indexed_fixture(self.root, self.plan)
        corner = plan["corners"]["slow_max"]
        # Run the generated Tcl unchanged. Stub only the STA commands, so we can
        # return a single wrong object or an impossible net collection on demand.
        stub = """
foreach cmd {read_liberty get_lib_cells read_verilog link_design read_sdc report_units
             get_cells read_spef report_parasitic_annotation report_checks} {
    proc $cmd args {}
}
lassign $argv driver nets
proc get_full_name {obj} {return $obj}
proc get_ports {args} {return [lindex $args end]}
proc get_pins {args} {
    set pin [lindex $args end]
    if {$pin eq {d[3]/X}} {return $::driver}
    if {$pin eq {u[3]/b[7]/X}} {return {}}
    return $pin
}
proc get_nets {args} {return $::nets}
"""
        tcl = self.root / "check.tcl"
        pin, net, through = "d[3]/X", "count[3]", "u[3]/b[3]/X"
        missing = "u[3]/b[7]/X"
        for actual, nets, via, error in (
                (pin, net, through, None),
                ("d3/X", net, through, f"missing or ambiguous timing object: {pin}"),
                (f"{pin} d[4]/X", net, through, f"missing or ambiguous timing object: {pin}"),
                (pin, "", through, f"expected one net at {pin}"),
                (pin, "count[3] count[4]", through, f"expected one net at {pin}"),
                (pin, net, missing, f"missing or ambiguous timing object: {missing}")):
            with self.subTest(actual=actual, nets=nets, via=via):
                corner["path"]["through"] = [via]
                script, _, _ = self.sta.prepare(plan, corner, self.root)
                tcl.write_text(stub + script)
                run = subprocess.run(["tclsh", str(tcl), actual, nets], text=True, capture_output=True, timeout=10)
                if error:
                    self.assertNotEqual(run.returncode, 0, run.stdout)
                    self.assertIn(error, run.stderr)
                    self.assertNotIn("SIPATH_DONE", run.stdout)
                else:
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertIn(f"SIPATH_PIN {pin} {net}", run.stdout)
                    self.assertIn("SIPATH_DONE", run.stdout)

    def test_duplicate_annotation_rows_despite_a_matching_count(self):
        # The declared count matches the set of names after adding the duplicate, or the rows with it.
        full = "Found 1 unannotated drivers.\n d[3]/X\n"
        partial = "Found 1 partially unannotated drivers.\n u[3]/b/X\n  load/A\n"
        self.assertEqual(self.sta._missing(full + partial), {"d[3]/X", "u[3]/b/X"})
        for report in (full + " d[3]/X\n" + partial, full + partial + " u\\[3\\]/b/X\n",
                       full.replace("1", "2") + " d[3]/X\n" + partial):
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "incomplete driver list"):
                self.sta._missing(report)

    def test_escaped_report_bits_preserve_partial_and_lost_coverage(self):
        trace = r""" time 1ns
SIPATH_CELL u[3] block
SIPATH_PIN d[3]/X count[3]
SIPATH_PIN u[3]/b[3]/X u[3]/m[3]
SIPATH_BEGIN 0
Found 3 unannotated drivers.
 d\[3\]/X
 d[4]/X
 u\[3\]/b\[3\]/X
Found 0 partially unannotated drivers.
SIPATH_END
SIPATH_BEGIN 1
Found 2 unannotated drivers.
 d[4]/X
 u[3]/b[3]/X
Found 0 partially unannotated drivers.
SIPATH_END
SIPATH_BEGIN 2
Found 1 unannotated drivers.
 d[4]/X
Found 1 partially unannotated drivers.
 d\[3\]/X
  u\[3\]/b\[3\]/A
SIPATH_END
Path Type: min
0.2 slack (MET)
Path Type: max
1.03 slack (MET)
SIPATH_DONE
"""
        args = ([("parent", ["d[3]/X"]), ("u[3]", ["u[3]/b[3]/X"])],
                {"d[3]/X": "count[3]", "u[3]/b[3]/X": "u[3]/m[3]"}, {"u[3]": "block"})
        loss = self.sta.analyze(trace, *args)
        self.assertTrue(loss["failures"])
        self.assertEqual(loss["reads"][-1]["lost"], ["count[3]"])
        self.assertEqual(loss["reads"][-1]["after"], ["u[3]/m[3]"])
        with self.assertRaisesRegex(ValueError, "driver-to-net"):
            self.sta.analyze(trace.replace("count[3]", "count[4]"), *args)
        with self.assertRaisesRegex(ValueError, "incomplete driver list"):
            self.sta.analyze(trace.replace("d[4]/X", "d[3]/X"), *args)

    def test_required_coverage_cannot_move_from_parent_to_child(self):
        header = " time 1ns\nSIPATH_CELL u block\nSIPATH_PIN d/X p\nSIPATH_PIN u/b/X u/m\n"
        def snapshot(i, missing, partial=""):
            return (f"SIPATH_BEGIN {i}\nFound {len(missing)} unannotated drivers.\n"
                    + "".join(f" {p}\n" for p in missing)
                    + f"Found {int(bool(partial))} partially unannotated drivers.\n{partial}SIPATH_END\n")
        trace = header + snapshot(0, ["d/X", "u/b/X"]) + snapshot(1, ["u/b/X"])
        tail = "Path Type: min\n0.2 slack (MET)\nPath Type: max\n1.03 slack (MET)\nSIPATH_DONE\n"
        args = ([("parent", ["d/X"]), ("u", ["u/b/X"])], {"d/X": "p", "u/b/X": "u/m"}, {"u": "block"})
        intact = trace + snapshot(2, []) + tail
        self.assertFalse(self.sta.analyze(intact, *args)["failures"])
        loss = self.sta.analyze(trace + snapshot(2, [], " d/X\n  u/a\n") + tail, *args)
        self.assertTrue(loss["failures"])
        self.assertEqual(loss["reads"][-1], {"read": "u", "before": ["p"], "after": ["u/m"], "lost": ["p"]})
        for bad in (trace + tail, intact.replace(" 2 unannotated", " 1 unannotated"),
                    intact.replace("u/m", "u/other"), intact.replace("SIPATH_DONE", ""), intact.replace("min", "max")):
            with self.assertRaises(ValueError):
                self.sta.analyze(bad, *args)

    def test_duplicate_wrong_master_missing_and_invalid_units(self):
        tmp = self.root / "duplicate.json"
        tmp.write_text('{"views":{"block":1,"block":2}}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.sta.load(tmp)
        spef = self.root / self.view["spef"]
        original = spef.read_text()
        for bad in (original.replace('"block"', '"another"'), original.replace("1 OHM", "0 OHM"),
                    original.replace("1 PF", "1 NS")):
            spef.write_text(bad)
            with self.assertRaises(ValueError):
                self.sta.prepare(self.plan, self.corner, self.root)
        spef.unlink()
        with self.assertRaises(FileNotFoundError):
            self.sta.prepare(self.plan, self.corner, self.root)

    def test_changed_parent_extraction_or_renamed_corner(self):
        from sipath.fingerprint import file_hash
        path = lambda name: str(self.root / name)
        sdc = path("top.sdc")
        spefs = {k: path(v["spef"]) for k, v in self.plan["corners"].items()}
        timing = dict(expected_corners=list(spefs), sdc=dict(file=sdc, digest=file_hash(sdc)), spef_corners=spefs,
                      spef_digests={k: file_hash(v) for k, v in spefs.items()})
        outputs = dict(signoff=path("signoff.json"), verilog=path("top.v"))
        _write_json(outputs["signoff"], dict(timing=timing))
        attempt = dict(operation="signoff", status="selected", id="signoff.0", outputs=outputs,
                       artifacts={v: file_hash(v) for v in outputs.values()})
        graph = path("graph.json")
        _write_json(graph, dict(head=attempt["id"], attempts=[attempt]))
        self.assertEqual(self.sta.bind_graph(graph, self.plan, self.root)["attempt"], "signoff.0")
        (self.root / self.corner["spef"]).write_text("changed")
        with self.assertRaisesRegex(ValueError, "parent SPEF"):
            self.sta.bind_graph(graph, self.plan, self.root)
        self.plan["corners"].pop("fast_min")
        with self.assertRaisesRegex(ValueError, "corner set"):
            self.sta.bind_graph(graph, self.plan, self.root)


class SignoffSpefCoverage(unittest.TestCase):
    def test_sta_checks_the_nearest_extraction_before_reading(self):
        from pathlib import Path
        from sipath.scheduler import artifact_digests
        from sipath.signoff import _spef_digests, SignoffError
        from sipath.fingerprint import file_hash
        with tempfile.TemporaryDirectory() as td:
            shared = Path(td, "shared.spef")
            shared.write_text("max")
            mapping = dict.fromkeys(("tt_max", "ss_max"), str(shared))
            extract = types.SimpleNamespace(id="extract.0", parent=None, checkpoint=None,
                dir=str(Path(td, "attempt")), outputs={"spef_corners": mapping})
            extract.artifacts = artifact_digests(extract)
            intermediate = types.SimpleNamespace(outputs={}, parent=extract, modifies_layout=False)
            with unittest.mock.patch("sipath.fingerprint.file_hash", wraps=file_hash) as digest:
                hashes = _spef_digests(intermediate, mapping)
                self.assertEqual(digest.call_count, 1)
                self.assertEqual(hashes["tt_max"], hashes["ss_max"])
            intermediate.modifies_layout = True
            with self.assertRaisesRegex(SignoffError, "rerun extraction"):
                _spef_digests(intermediate, mapping)
            intermediate.modifies_layout = False
            shared.write_text("min")
            with self.assertRaisesRegex(SignoffError, "changed.*extract.0"):
                _spef_digests(intermediate, mapping)
            extract.artifacts = artifact_digests(extract)
            self.assertNotEqual(hashes, _spef_digests(intermediate, mapping))
            extract.artifacts = {}
            with self.assertRaisesRegex(SignoffError, "rerun extraction"):
                _spef_digests(intermediate, mapping)

    def test_shared_view_and_missing_corner(self):
        from sipath.signoff import _signoff_spefs, SignoffError
        with tempfile.NamedTemporaryFile() as view:
            corners = ["typ", "slow"]
            good = dict.fromkeys(corners, view.name)
            self.assertEqual(_signoff_spefs(corners, good), good)
            for bad in ({}, {"typ": view.name}, dict(good, slow=view.name + ".missing")):
                with self.subTest(bad=bad), self.assertRaisesRegex(SignoffError, "slow"):
                    _signoff_spefs(corners, bad)


from .test_corner_policy import CornerPolicy
from .test_evaluate import Evaluation


class SignoffConstraints(unittest.TestCase):
    """#6: signoff can read its own SDC, and judge slew by the Liberty limits."""

    def _files(self, td, impl="create_clock -period 10 [get_ports clk]\n",
               sign="create_clock -period 12 [get_ports clk]\n"):
        paths = []
        for name, text in (("a.v", "module x; endmodule\n"), ("impl.sdc", impl), ("sign.sdc", sign)):
            paths.append(os.path.join(td, name))
            with open(paths[-1], "w") as fh:
                fh.write(text)
        return paths

    def test_signoff_sdc_is_an_input_and_clock_validation_is_deferred(self):
        with tempfile.TemporaryDirectory() as td:
            v, impl, sign = self._files(td)
            d = Design("x", "x", v, impl, "macro", floorplan_def=v, signoff_sdc=sign)
            self.assertIn(sign, d.input_files())  # mounted and fingerprinted with the other inputs
            d.validate(check_pdk_files=False)
            with open(sign, "w") as fh:
                fh.write("create_clock -period 12 [get_ports clk2]\n")
            # Clock consistency needs evaluated Tcl and is checked by independent STA.
            d.validate(check_pdk_files=False)
            with open(sign, "w") as fh:
                fh.write(f"source {{{impl}}}\n")
            d.validate(check_pdk_files=False)
            os.remove(sign)
            with self.assertRaisesRegex(MissingInput, "missing input files"):
                d.validate(check_pdk_files=False)

    def test_design_file_resolves_it_relative_to_the_file(self):
        with tempfile.TemporaryDirectory() as td:
            v, impl, sign = self._files(td)
            yml = os.path.join(td, "x.yaml")
            with open(yml, "w") as fh:
                fh.write("name: x\ntop: x\nmode: macro\npdk: sky130A\nnetlist: a.v\nsdc: impl.sdc\n"
                         "signoff_sdc: sign.sdc\nfloorplan_def: a.v\n")
            from sipath import designfile
            d, _ = designfile.load(yml)
            self.assertEqual(os.path.realpath(d.signoff_sdc), os.path.realpath(sign))

    def test_timing_setup_reads_the_given_sdc_and_library_slew_drops_the_pdk_limit(self):
        from sipath.tools.openroad import tcl
        pdk = sky130hd("/p")  # needs no PDK tree; sky130A's limits
        pdk.constraints = {"max_transition": 0.75, "max_fanout": 10, "max_capacitance": 0.2}
        d = Design("x", "x", "/d/a.v", "/d/impl.sdc", "macro", floorplan_def="/d/a.def", signoff_sdc="/d/s.sdc")
        default = tcl._timing_setup(pdk, d)
        self.assertIn("read_sdc /d/impl.sdc", default)
        self.assertIn("set_max_transition 0.75 [current_design]", default)
        lib = tcl._timing_setup(pdk, d, sdc="/d/s.sdc", library_slew=True)
        self.assertIn("read_sdc /d/s.sdc", lib)
        self.assertNotIn("set_max_transition", lib)
        self.assertIn("set_max_capacitance 0.2 [current_design]", lib)  # capacitance and fanout stay
        self.assertIn("set_max_fanout 10 [current_design]", lib)
        from sipath import params
        for step in ("signoff", "timing"):
            params.check(step, {"library_slew": True})


class TimingLoops(unittest.TestCase):
    """#37 (part A): a combinational timing loop makes setup, hold and drv unreliable unless it is accepted."""
    REPORT = ("Warning: There is 1 combinational loop in the design.\n"
              "  u_ring_mux/X\n  u_dl_0/A\n  u_dl_0/Y\n  u_ring_mux/A0\n  | loop cut point\n  u_ring_mux/X\n"
              "  --------------------------------\n"
              "Warning: There are 2 unconstrained endpoints.\n  a\n  b\n")

    def test_loops_are_read_with_their_cut_point(self):
        from sipath.signoff import check_setup_loops, check_setup_sections
        self.assertEqual(check_setup_loops(self.REPORT),
                         [{"pins": ["u_ring_mux/X", "u_dl_0/A", "u_dl_0/Y", "u_ring_mux/A0"], "cut": "u_ring_mux/X"}])
        self.assertEqual(check_setup_sections(self.REPORT)[0], ["a", "b"])  # the other sections unchanged
        self.assertEqual(check_setup_loops("Warning: There are 2 unconstrained endpoints.\n  a\n"), [])

    def test_an_unaccepted_loop_fails_the_timing_checks(self):
        from sipath.signoff import check_setup_loops, sta_failures
        st = {"corners": {"tt": {"wns": 1.0, "whs": 0.1}}, "expected_corners": ["tt"], "drv_clean": True,
              "unannotated_loaded": [], "unconstrained": [], "timing_loops": check_setup_loops(self.REPORT)}
        f = sta_failures(st, ["setup", "hold", "drv"])
        self.assertEqual([x.split(":")[0] for x in f], ["setup", "hold", "drv"])
        self.assertIn("1 combinational timing loop(s), cut by OpenSTA at ['u_ring_mux/X']", f[0])
        self.assertEqual(sta_failures(st, ["setup"])[0].split(":")[0], "setup")
        st["timing_loops_policy"] = "accept"
        self.assertEqual(sta_failures(st, ["setup", "hold", "drv"]), [])

    def test_the_policy_is_a_validated_design_key(self):
        from sipath import schema
        with self.assertRaisesRegex(ValueError, "timing_loops"):
            schema.validate({"name": "t", "top": "t", "mode": "macro", "pdk": "sky130A", "sdc": "s.sdc",
                             "netlist": "n.v", "timing_loops": "ignore"})
        schema.validate({"name": "t", "top": "t", "mode": "macro", "pdk": "sky130A", "sdc": "s.sdc",
                         "netlist": "n.v", "timing_loops": "accept"})


class ClockRoots(unittest.TestCase):
    """#222: a clock port whose only load is a clock mux (or a buffer, an inverter, a gate) gets its tree on
    the cell's output net, where the clock fans out; CTS skips a net with one sink."""

    COMB = {"mux2_1", "buf_1", "inv_1", "and2_1"}

    def follow(self, nets, graph):
        from sipath.steps.common import follow_clock_roots
        return follow_clock_roots(nets, graph.get, lambda m: m in self.COMB)

    def test_through_a_mux_and_a_buffer(self):
        graph = {"clk": ("u_mux", "mux2_1", "CORE", ["c_mux"]), "c_mux": ("u_buf", "buf_1", "CORE", ["c_core"])}
        self.assertEqual(self.follow(["clk"], graph),
                         (["c_core"], {"clk": ["u_mux (mux2_1)", "u_buf (buf_1)", "c_core"]}))

    def test_stops_at_fanout_a_flop_a_macro_or_two_outputs(self):
        self.assertEqual(self.follow(["clk"], {}), (["clk"], {}))  # several loads: no single load
        for load in (("u_f", "dfxtp_1", "CORE", ["q"]),  # sequential: a sink of the tree
                     ("u_m", "mux2_1", "BLOCK", ["x"]),  # a hard macro
                     ("u_h", "mux2_1", "CORE", ["x", "y"]),  # two output nets
                     ("u_o", "mux2_1", "CORE", [])):  # output unconnected
            self.assertEqual(self.follow(["clk"], {"clk": load}), (["clk"], {}), load)

    def test_two_ports_into_one_mux_give_one_root(self):
        graph = {"clk": ("u_mux", "mux2_1", "CORE", ["c"]), "tck": ("u_mux", "mux2_1", "CORE", ["c"])}
        roots, moved = self.follow(["clk", "tck"], graph)
        self.assertEqual(roots, ["c"])
        self.assertEqual(set(moved), {"clk", "tck"})

    def test_a_loop_or_a_long_chain_ends(self):
        loop = {"a": ("u1", "inv_1", "CORE", ["b"]), "b": ("u2", "inv_1", "CORE", ["a"])}
        self.assertEqual(self.follow(["a"], loop)[0], ["b"])
        chain = {f"n{i}": (f"u{i}", "buf_1", "CORE", [f"n{i + 1}"]) for i in range(20)}
        self.assertEqual(self.follow(["n0"], chain)[0], ["n8"])  # at most 8 cells


class LoopClockGates(unittest.TestCase):
    """#38: a combinational cell in a timing loop on a clock net is lifted off it for CTS, then joined to the root."""

    def test_a_frozen_instance_is_released_for_the_pin_edit_alone(self):
        from sipath.tools.openroad.ops import place as place_ops
        tcl_text = place_ops.reconnect_tcl([("u_ring_mux", "A1", "clk")])
        self.assertIn("set dt [$i isDoNotTouch]; $i setDoNotTouch 0;", tcl_text)
        self.assertIn("[$i findITerm $p] connect [[ord::get_db_block] findNet clk]", tcl_text)
        # restored before an error is re-raised
        self.assertLess(tcl_text.index("$i setDoNotTouch $dt"), tcl_text.index("error $err"))
        self.assertTrue(tcl_text.endswith("[::flow_find_inst u_ring_mux] A1"))

    def test_only_combinational_cells_in_a_loop_are_lifted(self):
        from unittest import mock
        import importlib
        from sipath.liberty import CellLibrary
        place = __import__("importlib").import_module("sipath.steps.place")  # the module (sipath.steps exports a step named place)
        lib = CellLibrary.from_dict({
            "mux2_1": {"pins": {"A0": {"direction": "input", "function": ""}, "A1": {"direction": "input", "function": ""},
                                "S": {"direction": "input", "function": ""},
                                "X": {"direction": "output", "function": "(A0&!S)|(A1&S)"}}},
            "and2_2": {"pins": {"A": {"direction": "input", "function": ""}, "B": {"direction": "input", "function": ""},
                                "X": {"direction": "output", "function": "A&B"}}},
            "dfxtp_1": {"pins": {"CLK": {"direction": "input", "function": ""}, "D": {"direction": "input", "function": ""},
                                 "Q": {"direction": "output", "function": "IQ"}}}})
        self.assertTrue(lib["and2_2"].combinational)
        self.assertFalse(lib["dfxtp_1"].combinational)  # IQ is state
        pins = [("u_ring_mux", "mux2_1", "A1", "CORE"), ("u_cgand", "and2_2", "A", "CORE"),
                ("u_r1_0", "dfxtp_1", "CLK", "CORE"), ("u_ram", "sram", "clk0", "BLOCK")]
        ctx = types.SimpleNamespace(session=None)
        loops = [{"pins": ["u_ring_mux/X", "u_dl_0/A", "u_dl_0/Y", "u_ring_mux/A0"], "cut": "u_ring_mux/X"}]
        with mock.patch.object(place.db, "net_input_pins", return_value=pins), \
                mock.patch("sipath.liberty.query", return_value=lib), \
                mock.patch.object(place, "timing_loops", return_value=loops) as tl:
            self.assertEqual(place.combinational_clock_sinks(ctx, ["clk"]),
                             [("clk", "u_ring_mux", "A1", "mux2_1"), ("clk", "u_cgand", "A", "and2_2")])
            self.assertEqual(place.loop_clock_gates(ctx, ["clk"]), [("clk", "u_ring_mux", "A1", "mux2_1")])
            tl.return_value = []  # no loop: CTS builds the AND gate's tree as before
            self.assertEqual(place.loop_clock_gates(ctx, ["clk"]), [])

    def test_the_pins_rejoin_the_root_before_propagation(self):
        from sipath.tools.openroad import tcl
        from sipath.tools.openroad.ops import place as place_ops
        back = place_ops.reconnect_tcl([("u_ring_mux", "A1", "clk")])
        cmd = tcl.cts(sky130hd("/p"), ["clk"], after_tree=back)
        self.assertLess(cmd.index("clock_tree_synthesis"), cmd.index(back))
        self.assertLess(cmd.index(back), cmd.index("set_propagated_clock"))
        self.assertNotIn("findITerm", tcl.cts(sky130hd("/p"), ["clk"]))

    GATES = [("clk", "u_ring_mux", "A1", "mux2_1"), ("clk", "u_cgand", "A", "and2_2")]

    def test_lift_clock_gates_picks_loops_all_or_none(self):
        from unittest import mock
        place = __import__("importlib").import_module("sipath.steps.place")
        ctx = types.SimpleNamespace(session=None)
        with mock.patch.object(place, "combinational_clock_sinks", return_value=list(self.GATES)), \
                mock.patch.object(place, "timing_loops",
                                  return_value=[{"pins": ["u_ring_mux/X", "u_ring_mux/A0"], "cut": "u_ring_mux/X"}]):
            self.assertEqual(place.gates_to_lift(ctx, ["clk"], "loops"), (self.GATES[:1], self.GATES[1:]))
            self.assertEqual(place.gates_to_lift(ctx, ["clk"], "all"), (self.GATES, []))
            self.assertEqual(place.gates_to_lift(ctx, ["clk"], "none"), ([], self.GATES))
        from sipath import params
        params.check("cts", {"lift_clock_gates": "all"})
        with self.assertRaises(ValueError):
            params.check("cts", {"lift_clock_gates": "some"})

    def _cts_ctx(self, **p):
        return types.SimpleNamespace(session=None, params=p, outputs={}, pdk=None, path=lambda f: f,
                                     design=types.SimpleNamespace(groups=[]))

    def test_a_dead_cts_session_names_the_gates_left_on_the_clock_net(self):
        from unittest import mock
        from sipath.tools.openroad.session import SessionDied
        place = __import__("importlib").import_module("sipath.steps.place")
        with mock.patch.object(place.heatmaps, "schedule"), \
                mock.patch.object(place, "clock_nets", return_value=["clk"]), \
                mock.patch.object(place, "_analog_terms", return_value={}), \
                mock.patch.object(place, "gates_to_lift", return_value=([], self.GATES[1:])), \
                mock.patch.object(place, "loop_clock_sources", return_value=[]), \
                mock.patch.object(place.place_ops, "clock_tree", side_effect=SessionDied("openroad exited")):
            with self.assertRaisesRegex(RuntimeError, r"u_cgand/A \(and2_2\) on clk.*lift_clock_gates: all"):
                place.cts(self._cts_ctx(lift_clock_gates="none"))
            place.gates_to_lift.return_value = ([], [])  # nothing to name: the session's own error
            with self.assertRaises(SessionDied):
                place.cts(self._cts_ctx())

    def test_no_dummy_loads_with_a_timing_loop_in_reach_of_the_clock(self):
        from unittest import mock
        from sipath.tools.openroad import tcl
        from sipath.tools.openroad.session import SessionDied
        place = __import__("importlib").import_module("sipath.steps.place")
        # the switch: one corner keeps OpenROAD's default unless told; several corners never use them
        on, off = tcl.cts(sky130hd("/p"), ["clk"]), tcl.cts(sky130hd("/p"), ["clk"], dummy_loads=False)
        self.assertIn('-dont_use_dummy_load" : {}}]', on)
        self.assertIn('-dont_use_dummy_load" : {-dont_use_dummy_load}}]', off)
        # a clock on an instance pin in a loop (ring on the mux output); a port clock or a pin outside it is not
        loops = [{"pins": ["u_ring_mux/X", "u_dl_0/A", "u_dl_0/Y", "u_ring_mux/A0"], "cut": "u_ring_mux/X"}]
        with mock.patch.object(place.db, "clock_source_pins",
                               return_value=[("clk", "clk"), ("ring", "u_ring_mux/X"), ("div", "u_div/Q")]), \
                mock.patch.object(place, "timing_loops", return_value=loops) as tl:
            self.assertEqual(place.loop_clock_sources(self._cts_ctx()), ["ring on u_ring_mux/X"])
            tl.return_value = []
            self.assertEqual(place.loop_clock_sources(self._cts_ctx()), [])
        with mock.patch.object(place.db, "clock_source_pins", return_value=[("clk", "clk")]), \
                mock.patch.object(place, "timing_loops") as tl:
            self.assertEqual(place.loop_clock_sources(self._cts_ctx()), [])
            self.assertFalse(tl.called)  # port clocks only: no loop report

        def run(lifted, sources):
            ctx = self._cts_ctx()
            with mock.patch.object(place.heatmaps, "schedule"), \
                    mock.patch.object(place, "clock_nets", return_value=["clk"]), \
                    mock.patch.object(place, "_analog_terms", return_value={}), \
                    mock.patch.object(place, "gates_to_lift", return_value=(lifted, [])), \
                    mock.patch.object(place.place_ops, "lift_pins"), \
                    mock.patch.object(place, "loop_clock_sources", return_value=sources), \
                    mock.patch.object(place.place_ops, "clock_tree", side_effect=SessionDied("stop here")) as ct:
                with self.assertRaises(SessionDied):
                    place.cts(ctx)
            return ct.call_args.kwargs["dummy_loads"], ctx.outputs.get("cts_dummy_loads_off")
        self.assertEqual(run([], []), (True, None))
        self.assertEqual(run(self.GATES[:1], []), (False, ["clock-net pins lifted out of a timing loop (1)"]))
        self.assertEqual(run([], ["ring on u_ring_mux/X"]), (False, ["clock ring on u_ring_mux/X in a timing loop"]))

    def test_cts_characterization_ceilings_go_as_a_pair_in_si_units(self):
        from unittest import mock
        from sipath.tools.openroad import tcl
        place = __import__("importlib").import_module("sipath.steps.place")
        cmd = tcl.cts(sky130hd("/p"), ["clk"], max_slew=0.8, max_cap=0.25)
        self.assertIn("configure_cts_characterization -max_slew 8e-10 -max_cap 2.5e-13\n", cmd)
        self.assertLess(cmd.index("configure_cts_characterization"), cmd.index("clock_tree_synthesis"))
        self.assertNotIn("configure_cts_characterization", tcl.cts(sky130hd("/p"), ["clk"]))
        with mock.patch.object(place.heatmaps, "schedule"), mock.patch.object(place, "clock_nets") as cn:
            for one in ({"max_slew": 0.8}, {"max_cap": 0.25}):
                with self.assertRaisesRegex(ValueError, "max_slew and max_cap go together"):
                    place.cts(self._cts_ctx(**one))
        cn.assert_not_called()  # refused before the session is touched


class TimingLoopCuts(unittest.TestCase):
    """#44: instance pins lifted from their nets while timing runs, connected again after it."""

    def test_the_list_is_validated(self):
        with tempfile.TemporaryDirectory() as td:
            v = os.path.join(td, "a.v")
            with open(v, "w") as fh:
                fh.write("module x; endmodule\n")
            Design("x", "x", v, v, "macro", floorplan_def=v,
                   timing_loop_cuts=["u_ring_mux/A0", "u_a.u_b/S"]).validate(check_pdk_files=False)
            for bad in ("u_ring_mux/A0", ["u_ring_mux"], ["u ring/A0"], ["/A0"], ["u_x/"], [""]):
                with self.assertRaisesRegex(MissingInput, "timing_loop_cuts takes instance pins"):
                    Design("x", "x", v, v, "macro", floorplan_def=v,
                           timing_loop_cuts=bad).validate(check_pdk_files=False)

    def test_the_design_file_takes_it_and_the_session_gets_it(self):
        from sipath import designfile
        from sipath.tools.openroad import tcl
        d = designfile.design_from_dict({"name": "x", "top": "x", "mode": "macro", "netlist": "/n.v", "sdc": "/s.sdc", "pdk": "sky130A",
                                         "timing_loop_cuts": ["u_ring_mux/A0"]}, "/")
        self.assertEqual(d.timing_loop_cuts, ["u_ring_mux/A0"])
        try:
            pdk = load_pdk("sky130A")
        except Exception as e:
            self.skipTest(f"no sky130A: {e}")
        self.assertIn("set ::flow_loop_cuts {u_ring_mux/A0}", tcl._timing_setup(pdk, d))
        d.timing_loop_cuts = []
        self.assertIn("set ::flow_loop_cuts {}", tcl._timing_setup(pdk, d))

    def test_scripts_and_sessions_restore_after_an_error(self):
        from sipath.tools.openroad import tcl
        from sipath.tools.openroad.ops import report
        w = tcl.loop_cuts("repair_timing")
        self.assertTrue(w.startswith("if {[llength [info commands ::flow_cut_loops]]} { ::flow_cut_loops }\ntry {"))
        self.assertIn("repair_timing\n} finally {\nif {[llength [info commands ::flow_cut_loops]]} "
                      "{ ::flow_restore_loops }\n}", w)
        self.assertEqual(tcl.repair_after_place(None, None), tcl.loop_cuts(
            "estimate_parasitics -placement\nrepair_design\nrepair_timing -setup -repair_tns 100"))
        for proc in ("proc ::flow_cut_loops", "proc ::flow_restore_loops", "proc ::flow_loop_pin_edit"):
            self.assertIn(proc, tcl.HELPERS)
        ran = []
        s = types.SimpleNamespace(run=lambda script, **k: ran.append(script))
        with report.loop_cuts(s, types.SimpleNamespace(timing_loop_cuts=[])):
            pass
        with report.loop_cuts(s, None):
            pass
        self.assertEqual(ran, [])  # no cuts: no round trips
        with self.assertRaises(ValueError), report.loop_cuts(s, types.SimpleNamespace(timing_loop_cuts=["u/A"])):
            ran.append("body")
            raise ValueError("repair failed")
        self.assertEqual(ran, ["::flow_cut_loops", "body", "::flow_restore_loops"])


class DontTouch(unittest.TestCase):
    """#39: a design-file dont_touch list, applied after the supply hookup, released only for antenna diodes."""

    def _ctx(self, spec, diode="sky130_fd_sc_hd__diode_2"):
        return types.SimpleNamespace(session=None, outputs={}, metrics={},
                                     design=types.SimpleNamespace(dont_touch=spec),
                                     pdk=types.SimpleNamespace(diode_cell=diode))

    def test_the_spec_is_validated(self):
        with tempfile.TemporaryDirectory() as td:
            v = os.path.join(td, "a.v")
            with open(v, "w") as fh:
                fh.write("module x; endmodule\n")
            ok = Design("x", "x", v, v, "macro", floorplan_def=v, dont_touch={"instances": ["u_dl_*"]})
            ok.validate(check_pdk_files=False)
            for bad in ({"cells": ["u_*"]}, {"instances": "u_*"}, {"nets": [""]}):
                with self.assertRaisesRegex(MissingInput, "dont_touch takes instances, nets_driven_by and nets"):
                    Design("x", "x", v, v, "macro", floorplan_def=v, dont_touch=bad).validate(check_pdk_files=False)

    def test_applied_with_counts_and_a_pattern_matching_nothing_fails(self):
        from unittest import mock
        from sipath.steps import common
        spec = {"instances": ["u_dl_*", "u_gone_*"], "nets_driven_by": ["u_dl_*"]}
        counts = ({"instances": [("u_dl_*", 7), ("u_gone_*", 0)], "nets_driven_by": [("u_dl_*", 7)], "nets": []},
                  [f"u_dl_{k}" for k in range(7)], ["dl1", "dl2"])
        ctx = self._ctx(spec)
        with mock.patch.object(common.db, "dont_touch", return_value=counts) as dt:
            with self.assertRaisesRegex(ValueError, r"match nothing.*instances 'u_gone_\*'"):
                common.apply_dont_touch(ctx)
        dt.assert_called_once_with(None, spec, apply=True)
        self.assertEqual((ctx.metrics["dont_touch_instances"], ctx.metrics["dont_touch_nets"]), (7, 2))
        ctx = self._ctx({})
        with mock.patch.object(common.db, "dont_touch") as dt:
            common.apply_dont_touch(ctx)  # nothing asked: nothing queried
        dt.assert_not_called()

    def test_antenna_repair_releases_only_the_frozen_nets_and_lists_the_diodes(self):
        from unittest import mock
        from sipath.steps import common
        ctx, calls = self._ctx({"nets_driven_by": ["u_dl_*"]}), []
        with mock.patch.object(common.db, "dont_touch", return_value=({}, ["u_dl_0"], ["dl1", "dl2"])), \
                mock.patch.object(common.db, "nets_with_master", side_effect=[{}, {"dl2": 1}]), \
                mock.patch.object(common.db, "set_net_dont_touch",
                                  side_effect=lambda s, nets, v: calls.append((nets, v))):
            with common.antenna_release(ctx):
                calls.append("repair")
        self.assertEqual(calls, [(["dl1", "dl2"], False), "repair", (["dl1", "dl2"], True)])
        self.assertEqual((ctx.outputs["dont_touch_diodes"], ctx.metrics["dont_touch_diode_nets"]), ({"dl2": 1}, 1))
        # frozen again even when the repair fails
        calls.clear()
        with mock.patch.object(common.db, "dont_touch", return_value=({}, [], ["dl1"])), \
                mock.patch.object(common.db, "nets_with_master", return_value={}), \
                mock.patch.object(common.db, "set_net_dont_touch",
                                  side_effect=lambda s, nets, v: calls.append((nets, v))):
            with self.assertRaises(RuntimeError):
                with common.antenna_release(ctx):
                    raise RuntimeError("repair failed")
        self.assertEqual(calls, [(["dl1"], False), (["dl1"], True)])

    def test_drv_upsize_keeps_frozen_drivers(self):
        from unittest import mock
        from sipath import eco
        from sipath.liberty import CellLibrary
        buf = {"A": {"direction": "input", "function": ""}, "X": {"direction": "output", "function": "A"}}
        lib = CellLibrary.from_dict({f"buf_{k}": {"pins": buf} for k in (1, 2)})
        drivers = [("u_dl_0", "buf_1", ["buf_1", "buf_2"]), ("u_x", "buf_1", ["buf_1", "buf_2"])]
        ctx = types.SimpleNamespace(session=None, outputs={}, pdk=types.SimpleNamespace(
            dont_use=[], excluded=lambda c, pats: False), design=types.SimpleNamespace(dont_use=[],
                                                                                       dont_touch={"instances": ["u_dl_*"]}))
        with mock.patch.object(eco.eco_ops, "report_slew_cap_violators"), \
                mock.patch.object(eco, "drv_drivers", return_value=drivers), \
                mock.patch.object(eco, "drv_margins", return_value={}), \
                mock.patch.object(eco.db_ops, "dont_touch_insts", return_value={"u_dl_0"}), \
                mock.patch.object(eco.liberty, "query", return_value=lib), \
                mock.patch.object(eco.eco_ops, "replace_with_lib_cell"):
            self.assertEqual(eco.drv_upsize(ctx, "r.rpt"), [["u_x", "buf_1", "buf_2"]])
        self.assertEqual(ctx.outputs["drv_frozen"], [["u_dl_0", "buf_1"]])

    def test_drv_upsize_buffers_a_driver_at_its_largest_size(self):
        """A driver with no larger size (one size of enable flip-flop: aes at 8 ns kept one violating net
        through three passes) gets a buffer on its violating net; a CTS clock buffer is listed, not buffered."""
        from unittest import mock
        from sipath import eco
        from sipath.liberty import CellLibrary
        buf = {"A": {"direction": "input", "function": ""}, "X": {"direction": "output", "function": "A"}}
        lib = CellLibrary.from_dict({f"buf_{k}": {"pins": buf} for k in (1, 2, 4)})
        cells = ["buf_1", "buf_2", "buf_4", "edff_1", "clkbuf_16"]
        drivers = [("u_ff", "edff_1", cells), ("u_clk", "clkbuf_16", cells), ("u_b", "buf_1", cells)]
        ctx = types.SimpleNamespace(session=None, outputs={}, design=types.SimpleNamespace(dont_use=[]),
                                    pdk=types.SimpleNamespace(dont_use=[], excluded=lambda c, pats: False,
                                                              synth_buffer=["buf_2", "A", "X"],
                                                              cts_buffers=["clkbuf_4"], cts_root_buffer="clkbuf_16"))
        with mock.patch.object(eco.eco_ops, "report_slew_cap_violators"), \
                mock.patch.object(eco, "drv_drivers", return_value=drivers), \
                mock.patch.object(eco, "drv_margins", return_value={}), \
                mock.patch.object(eco, "violating_pins", return_value=["u_x/A"]), \
                mock.patch.object(eco.liberty, "query", return_value=lib), \
                mock.patch.object(eco.eco_ops, "replace_with_lib_cell"), \
                mock.patch.object(eco.eco_ops, "buffer_driver_nets", return_value=[["q92", "buf9"]]) as bufd:
            self.assertEqual(eco.drv_upsize(ctx, "r.rpt"), [["u_b", "buf_1", "buf_2"], ["u_ff", "edff_1", "buf_4"]])
        bufd.assert_called_once_with(None, "u_ff", "buf_4", ["u_x/A"])
        self.assertEqual(ctx.outputs["drv_buffered"], [["u_ff", "edff_1", "q92", "buf_4"]])
        self.assertEqual(ctx.outputs["drv_unsized"], [["u_clk", "clkbuf_16", None]])
        self.assertIsNone(eco._drv_buffer(types.SimpleNamespace(synth_buffer=None), cells, lambda c: False))


class SignoffJudgment(unittest.TestCase):
    """Project review, batch 1: a check with nothing to judge is not a pass."""

    def test_one_unconstrained_endpoint_is_read(self):
        from sipath.signoff import check_setup_sections
        one = "Warning: There is 1 unconstrained endpoint.\n  out_q\nWarning: There are 2 combinational loops.\n"
        many = "Warning: There are 2 unconstrained endpoints.\n  a\n  b\n"
        self.assertEqual(check_setup_sections(one), (["out_q"], ["Warning: There are 2 combinational loops."]))
        self.assertEqual(check_setup_sections(many)[0], ["a", "b"])

    def test_no_constrained_path_fails_setup_and_hold(self):
        from sipath.signoff import sta_failures
        st = {"corners": {"tt": {"wns": None, "whs": None}, "ss": {"wns": None, "whs": None}}, "drv_clean": True,
              "unannotated_loaded": [], "unconstrained": ["out_q"]}
        f = sta_failures(st, ["setup", "hold", "drv", "annotation"])
        self.assertEqual([x.split(":")[0] for x in f], ["setup", "hold"])
        self.assertIn("no clock reaches an endpoint", f[0])
        self.assertEqual(sta_failures(st, ["drv"]), [])  # left out of the checks: not judged
        st["corners"]["ss"].update(wns=-0.2, whs=0.1)
        st["corners"]["tt"].update(wns=0.3, whs=0.1)
        self.assertEqual(sta_failures(st, ["setup", "hold"]), ["setup: worst -0.200 ns (['ss'])"])

    def test_offline_judgment_uses_the_reports_expected_corners_in_order(self):
        from sipath.signoff import sta_failures
        st = {"expected_corners": ["ss", "tt", "ff"],
              "corners": {"tt": {"wns": 1.0, "whs": 0.1},
                          "unexpected": {"wns": None, "whs": None}}}
        # Missing whole corners fail without an explicit expected argument;
        # an unrelated recorded corner is not required and PDK order survives.
        self.assertEqual(sta_failures(st, ["setup", "hold"]),
                         ["setup: no result at 2 of 3 corners (['ss', 'ff'])",
                          "hold: no result at 2 of 3 corners (['ss', 'ff'])"])
        self.assertEqual(sta_failures(st, ["setup", "hold"], expected=["tt"]), [])
        for corner in ("ss", "ff"):
            st["corners"][corner] = {"wns": 0.5, "whs": 0.2}
        self.assertEqual(sta_failures(st, ["setup", "hold"]), [])
        del st["expected_corners"]  # legacy reports fall back to recorded corners
        self.assertEqual(sta_failures(st, ["setup"]),
                         ["setup: no result at 1 of 4 corners (['unexpected'])"])

    def test_each_expected_corner_needs_finite_setup_and_hold(self):
        from sipath.signoff import sta_failures
        st = {"expected_corners": ["tt", "ss"], "corners": {"tt": {"wns": 1.0, "whs": 0.1}}}
        self.assertEqual(len(sta_failures(st, ["setup", "hold"])), 2)
        for missing in (None, float("nan"), float("inf"), -float("inf")):
            st["corners"]["ss"] = {"wns": missing, "whs": 0.2}
            self.assertEqual(sta_failures(st, ["setup", "hold"]),
                             ["setup: no result at 1 of 2 corners (['ss'])"])
            self.assertEqual(sta_failures(st, ["hold"]), [])
            self.assertEqual(sta_failures(st, ["setup"], expected=["tt", "ss"]),
                             ["setup: no result at 1 of 2 corners (['ss'])"])
        st["corners"]["ss"]["wns"] = 0.5
        self.assertEqual(sta_failures(st, ["setup", "hold"]), [])

    def test_a_corner_without_a_result_fails_its_check(self):
        from sipath.signoff import sta_failures
        st = {"corners": {"tt": {"wns": 0.4, "whs": 0.1}, "ss": {"wns": None, "whs": 0.2}}, "drv_clean": True,
              "unannotated_loaded": [], "unconstrained": []}
        self.assertEqual(sta_failures(st, ["setup", "hold"]), ["setup: no result at 1 of 2 corners (['ss'])"])
        # a corner the PDK signs off at but the STA never reported is missing too
        self.assertEqual(sta_failures(st, ["hold"], expected=["tt", "ss", "ff"]),
                         ["hold: no result at 1 of 3 corners (['ff'])"])

    def test_timing_met_is_unknown_without_constrained_paths(self):
        from sipath.steps.common import timing_met
        self.assertIsNone(timing_met(None, None))
        self.assertTrue(timing_met(0.1, None))
        self.assertFalse(timing_met(0.1, -0.01))

    def test_a_failed_design_rule_report_is_not_clean(self):
        from unittest import mock
        from sipath.steps import common
        with tempfile.TemporaryDirectory() as td:
            ctx = types.SimpleNamespace(session=object(), pdk=types.SimpleNamespace(analysis_corners=lambda: []),
                                        outputs={}, metrics={}, path=lambda n: os.path.join(td, n))

            def to_file(s, f, cmd):
                ok = "check_types" not in cmd
                if ok:
                    open(f, "w").close()
                return types.SimpleNamespace(rc=0 if ok else 1, value="STA-1234 crashed")
            with mock.patch.object(common.report_ops, "to_file", to_file):
                common.reports(ctx, "cts")
        self.assertIsNone(ctx.metrics["drv_clean"])
        self.assertEqual(ctx.outputs["cts_reports_failed"], ["design_rules"])

    def test_the_final_slack_is_signoffs_not_the_heads_estimate(self):
        from sipath import report
        g = {"design": "x", "head": "signoff.0", "attempts": [
            {"id": "extract.0", "step": "extract", "parent": None, "metrics": {"wns": 4.3}},
            {"id": "signoff.0", "step": "signoff", "parent": "extract.0",
             "metrics": {"wns": 4.416, "whs": 0.3, "parasitics": "placement", "sta_wns_tt": 4.3, "sta_wns_ss": 4.249,
                         "sta_whs_tt": 0.2, "sta_whs_ff": 0.171}}]}
        m = report.metrics2(g)
        self.assertEqual((m["timing__setup__ws"], m["timing__hold__ws"]), (4.249, 0.171))

    def test_magic_must_have_loaded_the_cell_and_the_tech(self):
        from sipath.signoff import SignoffError, magic_cell_problem
        magic_cell_problem("SIPATH_MAGIC_CELL sky130A 1\n", "top", "log")
        for out, why in (("SIPATH_MAGIC_CELL minimum 1", "no PDK technology"), ("SIPATH_MAGIC_CELL sky130A 0", "no cell top"),
                         ("Magic crashed", "did not report")):
            with self.assertRaisesRegex(SignoffError, why):
                magic_cell_problem(out, "top", "log")


class ArchivesAndEligibility(unittest.TestCase):
    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def setUp(self):
        sys.path.insert(0, os.path.join(self.ROOT, "bench"))

    def test_archives_are_addressed_by_their_content_and_never_rewritten(self):
        from unittest import mock
        import records
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "bench"))
            src = os.path.join(td, "bench", "new.py")
            idents = []

            def ident():
                from sipath.fingerprint import file_hash
                return {"commit": "abc-dirty", "untracked": {"bench/new.py": file_hash(src)}}
            with mock.patch.object(records, "ROOT", td), mock.patch.object(records, "RESULTS", os.path.join(td, "res")), \
                    mock.patch("sipath.designfile.sipath_identity", ident):
                for text in ("one\n", "two\n"):
                    with open(src, "w") as fh:
                        fh.write(text)
                    idents.append(records.archive_source())
            a, b = idents
            self.assertNotEqual(a["archive_key"], b["archive_key"])  # untracked content is in the key
            with open(os.path.join(td, a["archive"], "untracked", "bench", "new.py")) as fh:
                self.assertEqual(fh.read(), "one\n")  # the first archive is intact

    def test_only_completed_and_measured_runs_count(self):
        from unittest import mock
        import tables
        base = {"kind": "strategy", "design": "dp8", "flow": "defaults", "verification": {"verification": "passed"}}
        recs = [dict(base, outcome="completed", metrics={"exit": 0, "wns_tt_ns": 1.0, "wall_s": 10}),
                dict(base, outcome="measurement_failed", metrics={"exit": 0, "wall_s": 999}),
                dict(base, metrics={"exit": 0, "wns_tt_ns": 1.0, "wall_s": 20})]  # an older record: no outcome
        with mock.patch.object(tables, "_by", lambda kind: recs if kind == "strategy" else []):
            row = next(ln for ln in tables.table_strategies().splitlines() if "| dp8 | defaults |" in ln)
        self.assertIn("2 of 3 (measurement failed)", row)
        self.assertIn("passed 2/2", row)
        self.assertIn("| 15 |", row)  # the median wall time of the two that count, not 999


class BenchmarkIntegrity(unittest.TestCase):
    """Project review, batch 2: a table shows only what a run completed and measured, says which code ran it,
    and a record says what it could not take from the run."""
    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def setUp(self):
        sys.path.insert(0, os.path.join(self.ROOT, "bench"))

    def rec(self, **kw):
        base = {"kind": "repeat", "design": "aes", "flow": "best_slack", "measured": "2026-10-20",
                "verification": {"execution": "completed", "verification": "passed", "failed": []},
                "sipath": {"commit": "abc1234def56"}, "metrics": {"exit": 0, "wns_tt_ns": 0.5, "wall_s": 100}}
        return {**base, **kw}

    def test_completed_needs_an_exit_status_a_verdict_and_a_measurement(self):
        import tables
        self.assertTrue(tables.completed(self.rec()))
        for bad in (self.rec(metrics={"wall_s": 7000}),  # no exit status recorded
                    self.rec(metrics={"exit": 0, "wall_s": 5000}),  # nothing measured
                    self.rec(verification={"execution": "failed"}),  # the run's own verdict: it failed
                    self.rec(kind="orfs_compare", flow="orfs", verification=None, metrics={"exit": 2, "wns_tt_ns": -9})):
            self.assertFalse(tables.completed(bad), bad)

    def test_a_failed_orfs_run_shows_why_not_numbers(self):
        from unittest import mock
        import tables
        orfs = self.rec(kind="orfs_compare", flow="orfs", design="gcd", verification=None, sipath=None,
                        metrics={"exit": 2, "wns_tt_ns": -9.0}, failure="exit 2")
        with mock.patch.object(tables, "_by", lambda kind: [orfs] if kind == "orfs_compare" else []):
            row = next(ln for ln in tables.table_orfs(False).splitlines() if "| ORFS |" in ln)
        self.assertNotIn("9.000", row)
        self.assertIn("0 of 1", row)

    def test_layout_pass_and_producer_proof_are_independent(self):
        from unittest.mock import patch
        import tables
        rec = {"pass": True, "flow_result": {"exit": 3, "equivalence": {"result": "inconclusive (timeout)"}}}
        with patch.object(tables, "_flow_records", return_value=[rec]):
            self.assertIn("| **passes** | 3 | inconclusive (timeout) |", tables.table_flows())
        self.assertEqual(tables._equivalence({}), "unreported")
        def proof(result):
            return tables._equivalence({"equivalence": {"result": result}})
        self.assertEqual(proof("equivalent for 10 cycles from reset"), "bounded (10 cycles)")
        self.assertEqual(proof("equivalent by induction from reset"), "proved by induction")

    def test_bounded_proof_labels_preserve_clock_units(self):
        import tables

        def label(result, **fields):
            return tables._equivalence({"equivalence": {"result": result, **fields}})

        clocks = {"domains": ["a", "b"]}
        self.assertEqual(label("equivalent for 1 cycle from reset"), "bounded (1 cycle)")
        self.assertEqual(label("equivalent for 20 samples from reset"), "bounded (20 samples)")
        self.assertEqual(label("equivalent for 14 samples from reset", clocks=clocks, depth=7, samples=14),
                         "bounded (14 samples)")
        for text in ("equivalent for 10 cycles from reset", "equivalent for 20 samples from reset"):
            self.assertIn("inconclusive", label(text, clocks=clocks, depth=10))
        self.assertIn("inconclusive", label("equivalent for 14 samples from reset", clocks=clocks, depth=10,
                                            samples=14))

    def test_three_flow_rows_give_the_judges_verdict_and_their_code(self):
        from unittest import mock
        import tables

        def flow_rec(flow, ok, commit, started, blocking=()):
            return {"flow": flow, "pass": ok, "sipath_commit": commit, "started": started,
                    "flow_result": {"wall_s": 70.0}, "judge": {
                        "blocking": list(blocking), "setup_wns_by_process": {"tt": 1.0, "ss": -0.5, "ff": 2.0},
                        "drv_slew": 38, "drv_cap": 0, "drv_fanout": 0, "cell_area_um2": 1667.2,
                        "wirelength_um": 3390, "power_total_w": 0.000418}}
        recs = {("gcd8", "sipath"): [flow_rec("sipath", False, "aaaaaaa11111", "2026-12-01", ["setup: worst"]),
                                     flow_rec("sipath", True, "bbbbbbb22222-dirty", "2026-12-02")],
                ("gcd8", "orfs"): [flow_rec("orfs", False, "ccccccc33333", "2026-12-02",
                                            ["drv: slew 38, cap 0, fanout 0", "setup: worst -0.5 ns"])]}
        with mock.patch.object(tables, "_flow_records", lambda wl, flow, config="default": recs.get((wl, flow), [])):
            rows = [ln for ln in tables.table_flows().splitlines() if ln.startswith("| gcd8")]
        self.assertEqual(len(rows), 2, rows)  # no LibreLane record, no row
        sipath, orfs = rows
        self.assertIn("| **passes** (1 of 2 runs pass) |", sipath)  # the latest run's verdict, over every run
        self.assertTrue(sipath.endswith("| 0.418 | 70 | bbbbbbb22222* |"), sipath)
        self.assertIn("| fails: slew/cap/fanout, setup |", orfs)
        self.assertIn("| +1.00 / −0.50 / +2.00 | 38 / 0 / 0 |", orfs)

    def test_fallback_rows_say_when_their_runs_failed(self):
        from unittest import mock
        import tables
        fb = [self.rec(kind="fallback", design="alu32", flow=f, metrics={"wns_ss_max_ns": v}, failure="signoff.0: "
                       "SignoffError: signoff failed", verification={"execution": "failed"}) for f, v in
              (("knee", -1.99), ("best_slack", -1.21))]
        with mock.patch.object(tables, "_by", lambda kind: fb if kind == "fallback" else []):
            row = next(ln for ln in tables.table_fallback().splitlines() if ln.startswith("| alu32"))
        self.assertTrue(row.endswith("| failed: signoff / failed: signoff |"), row)

    def test_paired_route_feedback_controls(self):
        from bench.route_feedback import controls, summarize
        report = {"core_um": [10, 20, 90, 60], "bins": 4}
        arms = [{"max_density": 55}, {"max_density": 60}]
        boxes = controls(report, arms, 621)
        self.assertEqual(boxes, controls(report, arms, 621))
        self.assertEqual([b["max_density"] for b in boxes], [55, 60])
        self.assertNotEqual(boxes[0]["box"], boxes[1]["box"])
        for b in boxes:
            x, y, u, v = b["box"]
            self.assertTrue(10 <= x < u <= 90 and 20 <= y < v <= 60)
            self.assertEqual((u - x, v - y), (20, 10))
        good = dict(execution="completed", verification="passed", markers=5, setup_ns=1.2)
        result = summarize([dict(baseline=good, feedback=dict(execution="failed", markers=9),
                                 random=dict(execution="skipped"))])
        self.assertEqual(result["feedback"]["failed"], 1)
        self.assertEqual(result["feedback"]["markers"]["mean_delta"], 4)
        self.assertEqual(result["feedback"]["setup_ns"]["pairs"], 0)
        self.assertIsNone(result["feedback"]["setup_ns"]["mean_delta"])
        self.assertEqual(result["random"]["skipped"], 1)

    def test_strategy_rows_name_their_code_and_partial_medians(self):
        from unittest import mock
        import tables
        base = {"kind": "strategy", "design": "dp8", "outcome": "completed", "verification": {"verification": "passed"}}
        recs = [dict(base, flow="defaults", sipath={"commit": "aaaaaaa11111"},
                     metrics={"exit": 0, "wns_tt_ns": 1.0, "core_seconds": 100.0, "drc_klayout": 0}),
                dict(base, flow="search", repeat=1, sipath={"commit": "bbbbbbb22222-dirty"},
                     metrics={"exit": 0, "wns_tt_ns": 1.0, "core_seconds": 150.0, "drc_klayout": 0}),
                dict(base, flow="search", repeat=2, sipath={"commit": "bbbbbbb22222-dirty"},
                     metrics={"exit": 0, "wns_tt_ns": 1.0, "core_seconds": 150.0})]
        with mock.patch.object(tables, "_by", lambda kind: recs if kind == "strategy" else []):
            row = next(ln for ln in tables.table_strategies().splitlines() if "| dp8 | search |" in ln)
        self.assertIn("| 1.50† |", row)  # against defaults that ran other code
        self.assertTrue(row.endswith("| bbbbbbb* |"), row)
        self.assertIn("| 0 (1 of 2) |", row)  # DRC from one of the row's two runs

    def test_orfs_compare_records_carry_their_outcome(self):
        import records
        with tempfile.TemporaryDirectory() as td:
            d = os.path.join(td, "gcd")
            os.makedirs(os.path.join(d, "orfs"))
            _write_json(os.path.join(d, "compare.json"), {
                "config": {"rtl": [], "sdc": None, "orfs_unmapped": {"TNS_END_PERCENT": "100"}},
                "orfs_image": "openroad/orfs@sha256:" + "0" * 64,
                "orfs": {"exit": 0, "seconds": 9, "measured": {"error": "measurement failed (log)"}}})
            r, = records.from_orfs_compare(d)
        self.assertEqual((r["outcome"], r["failure"]), ("measurement_failed", "measurement failed (log)"))
        self.assertEqual(r["orfs_unmapped"], {"TNS_END_PERCENT": "100"})
        self.assertEqual(r["toolchain"]["orfs"], "openroad/orfs@sha256:" + "0" * 64)
        self.assertNotIn("toolchain: the lock at export, not recorded by the run", r.get("provenance_gaps", []))
        self.assertEqual(records._outcome(None, None), ("execution_failed", "no exit status recorded"))

    def test_a_run_that_failed_only_verification_is_measured(self):
        """`sipath run` exits 1 when a required check fails; the benchmarks judge the run by its own execution
        status, keep measuring it and keep its verdict apart."""
        import records
        self.assertEqual(records._outcome(1, None, "completed"), ("completed", None))
        self.assertEqual(records._outcome(1, "no SPEF", "completed"), ("measurement_failed", "no SPEF"))
        self.assertEqual(records._outcome(1, None, "failed")[0], "execution_failed")
        self.assertEqual(records._outcome(0, None, "budget")[0], "execution_failed")
        with open(os.path.join(self.ROOT, "bench", "strategy_compare.py")) as fh:
            src = fh.read()
        self.assertNotIn('"completed" if not rc', src)  # the exit code no longer decides
        self.assertIn('if execution == "completed":', src)

    def test_records_list_what_the_run_did_not_record(self):
        import records
        r = records.make("repeat", "aes", "knee", {"exit": 0}, run={"sipath": {"commit": None}}, inputs_={})
        gaps = r["provenance_gaps"]
        for want in ("toolchain:", "machine.image_platform:", "measured:", "sipath.commit:", "inputs: unknown"):
            self.assertTrue(any(g.startswith(want) for g in gaps), (want, gaps))
        self.assertNotIn("image_platform", r["machine"])  # not defaulted to linux/amd64

    def test_a_measurement_never_reads_an_earlier_ones_files(self):
        from unittest import mock
        import orfs_compare as oc
        with tempfile.TemporaryDirectory() as td:
            for n in ("x.odb", "x.spef", "x.gds"):
                open(os.path.join(td, n), "w").close()
            with open(os.path.join(td, "drc_t.lyrdb"), "w") as fh:  # an earlier measurement's report
                fh.write("<report-database/>")
            with open(os.path.join(td, "final_t.def"), "w") as fh:
                fh.write("stale")

            images = []

            def docker(args, mounts, log=None, image=oc.IMAGE, platform="linux/amd64"):
                images.append(image)
                if log:
                    open(log, "w").close()  # the tools ran but wrote nothing
                return 0
            r = {"odb": os.path.join(td, "x.odb"), "spef": os.path.join(td, "x.spef"), "gds": os.path.join(td, "x.gds")}
            with mock.patch.object(oc, "docker", docker):
                out = oc.measure(r, {"sdc": os.path.join(td, "x.sdc"), "top": "t", "drc_deck": "deck.drc"}, "lib", "t", td)
        self.assertIn("error", out)
        self.assertNotIn("klayout_drc", out)
        # both tools ran in the SiPath tools image, whose OpenROAD reads SiPath's databases (the ORFS image's refuses)
        self.assertEqual(images, [oc.measure_image()[0]] * 2)

    def test_a_drc_deck_that_stops_early_is_not_a_clean_layout(self):
        """IHP's deck writes an empty report, then stops when it cannot read its tech JSON: an error, not 0."""
        from unittest import mock
        import orfs_compare as oc
        with tempfile.TemporaryDirectory() as td:
            pdk = os.path.join(td, "pdk", "v")
            deck = os.path.join(pdk, "libs.tech", "klayout", "tech", "drc", "deck.drc")
            os.makedirs(os.path.dirname(deck))
            for n in ("x.odb", "x.spef", "x.gds"):
                open(os.path.join(td, n), "w").close()
            mounted = []

            def docker(args, mounts, log=None, image=oc.IMAGE, platform="linux/amd64"):
                if "klayout" in args:
                    mounted.extend(mounts)
                    rpt = next(a.split("=", 1)[1] for a in args if a.startswith("report="))
                    with open(rpt, "w") as fh:
                        fh.write("<report-database><items></items></report-database>")
                    return 1
                with open(log, "w") as fh:
                    fh.write("BENCH 1.0 0.0 10 20.0\n")
                return 0
            r = {"odb": os.path.join(td, "x.odb"), "spef": os.path.join(td, "x.spef"), "gds": os.path.join(td, "x.gds")}
            with mock.patch.object(oc, "docker", docker):
                out = oc.measure(r, {"sdc": os.path.join(td, "x.sdc"), "top": "t", "drc_deck": deck}, "lib", "t", td)
        self.assertNotIn("klayout_drc", out)
        self.assertIn("error", out)
        self.assertIn(pdk, mounted)  # the PDK tree, not only the deck's directory
        self.assertIsNone(out["wirelength_um"])

    def test_an_orfs_run_starts_from_an_empty_work_directory(self):
        from unittest import mock
        import orfs_compare as oc
        with tempfile.TemporaryDirectory() as td:
            old = os.path.join(td, "orfs", "results", "sky130hd", "gcd", "base", "6_final.odb")
            os.makedirs(os.path.dirname(old))
            open(old, "w").close()
            with mock.patch.object(oc, "docker", lambda *a, **k: 2):
                r = oc.run_orfs(td, "gcd")
            self.assertFalse(os.path.exists(old))
            self.assertEqual(r["exit"], 2)

    def test_the_source_identity_leaves_out_results_and_prose(self):
        import subprocess
        from sipath.designfile import source_diff
        with tempfile.TemporaryDirectory() as td:
            def git(*a):
                subprocess.run(["git", "-C", td, *a], check=True, capture_output=True)
            git("init", "-q")
            for rel in ("bench/results/r.json", "README.md", "sipath/x.py"):
                os.makedirs(os.path.dirname(os.path.join(td, rel)) or td, exist_ok=True)
                with open(os.path.join(td, rel), "w") as fh:
                    fh.write("a\n")
            git("add", "-A")
            git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
            for rel in ("bench/results/r.json", "README.md"):
                with open(os.path.join(td, rel), "w") as fh:
                    fh.write("b\n")
            self.assertEqual(source_diff(td), b"")
            with open(os.path.join(td, "sipath", "x.py"), "w") as fh:
                fh.write("b\n")
            self.assertIn(b"sipath/x.py", source_diff(td))


class PlanParity(unittest.TestCase):
    """The plan resolves parameters as execution does: inherited threads and step aliases."""

    def test_plan_rejects_invalid_search_and_embedded_fill(self):
        from pathlib import Path
        from sipath import designfile
        example = Path(__file__).resolve().parents[1] / "examples" / "gcd8.yaml"
        for case in ("layers", "defaults", "verify"):
            d, spec = designfile.load(str(example))
            d.is_core, d.max_route_layer = False, "met4"
            by_name = {item["step"]: item for item in spec}
            if case == "verify":
                by_name["place"].update(keep=2, decide_at="route_digital", verify_at="extract")
                expected = "needs a check step"
            else:
                by_name["fill"].update(step="metal", fn="fill")
                if case == "layers":
                    by_name["fill"]["variants"] = [{}, {"layers": ["met5"]}]
                else:
                    d.step_defaults = {"fill": {"layers": ["met5"]}}
                expected = "above met4"
            pdk = sky130hd("/p")
            with self.subTest(case=case), unittest.mock.patch.object(designfile, "load_pdk", return_value=pdk):
                problems = designfile.plan(d, flow_steps=spec)["problems"]
                self.assertIn(expected, str(problems))
                self.assertEqual(problems, designfile.flow_problems(d, spec, pdk))
            if case == "layers":
                with unittest.mock.patch.object(designfile, "load_pdk", side_effect=OSError("offline")):
                    p = designfile.plan(d, flow_steps=spec)
                    self.assertIn("unchecked", str(p["notes"]))

    def test_plan_and_execution_agree(self):
        import yaml
        from sipath import designfile
        from sipath.config import Config
        with tempfile.TemporaryDirectory() as td:
            ex = os.path.join(os.path.dirname(__file__), "..", "examples")
            with open(os.path.join(ex, "gcd8.yaml")) as fh:
                d = yaml.safe_load(fh)
            for k in ("sdc",):
                d[k] = os.path.abspath(os.path.join(ex, d[k]))
            d["rtl"] = [os.path.abspath(os.path.join(ex, r)) for r in d["rtl"]]
            d["step_defaults"] = {"place": {"threads": 4}}
            d["flow"] = [{"step": "synth"}, {"step": "floorplan"}, {"step": "physical"},
                         {"step": "spread", "fn": "place", "variants": [{}, {"density": 0.6}, {"density": 0.7}],
                          "parallel": 3}]
            path = os.path.join(td, "d.yaml")
            with open(path, "w") as fh:
                yaml.safe_dump(d, fh)
            p = designfile.plan(path, config=Config(threads=6))
            row = next(r for r in p["steps"] if r["step"] == "spread")
            self.assertEqual((row["at_once"], row["threads_each"]), (1, 4))  # as admission will: 4 inherited of 6
            design = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def",
                            step_defaults={"place": {"threads": 4}})
            f = Flow(design, sky130hd("/p"), os.path.join(td, "run"), demo.fake_factory(),
                     config=Config(threads=6), validate_inputs=False)
            self.addCleanup(f.close)

            def place(ctx):
                ctx.metrics["wns"] = 1.0
            place.__name__ = "place"
            f.step("spread", place, variants=[{}, {"density": 0.6}, {"density": 0.7}], parallel=3, score="setup_wns")
            self.assertEqual((f.allocation["spread"]["at_once"], f.allocation["spread"]["threads_each"]), (1, 4))


class Adaptive(unittest.TestCase):
    """Adaptive rounds: Flow.extend, designfile.adapt, the place adapter and its blockages."""

    def flow(self, td):
        d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
        return Flow(d, sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False)

    CALLS: list = []

    @staticmethod
    def step(ctx):  # density lower is better here; blockages better still
        Adaptive.CALLS.append(ctx.params.get("density"))
        ctx.metrics["wns"] = 1.0 - ctx.params.get("density", 0.8) + 0.5 * len(ctx.params.get("blockages") or [])

    def test_extend_reselects_records_and_resumes(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            run = f.step("place", self.step, variants=[{"density": 0.8}], score="setup_wns")
            self.assertEqual(run.selected.id, "place.0")
            run = f.extend("place", self.step, [{"density": 0.7}, {"density": 0.8, "blockages": [{"box": [0, 0, 1, 1]}]}],
                           [{"from": "place.0", "reason": "hot"}, {"from": "place.0", "reason": "hotter"}])
            self.assertEqual(run.selected.id, "place.2")
            self.assertEqual([a.status for a in run.attempts], ["rejected", "rejected", "selected"])
            self.assertEqual((run.selected.adapted_from, run.selected.adapt_reason), ("place.0", "hotter"))
            self.assertEqual(run.rounds, [{"from": "place.0", "attempts": ["place.1", "place.2"], "selected": "place.2"}])
            f.stop_rounds("place", "nothing hot")
            g = _read_json(os.path.join(td, "graph.json"))
            self.assertEqual(g["steps"]["place"]["rounds"][-1]["stopped"], "nothing hot")
            self.assertEqual(g["steps"]["place"]["variants"], [{"density": 0.8}])  # the base variants
            Adaptive.CALLS.clear()  # the same step function on resume (another function would run again)
            f2 = Flow(f.design, f.pdk, td, demo.fake_factory(), validate_inputs=False, resume=True)
            r2 = f2.step("place", self.step, variants=[{"density": 0.8}], score="setup_wns")
            self.assertEqual((r2.selected.id, len(r2.rounds), Adaptive.CALLS), ("place.2", 2, []))  # recorded
            r3 = f2.extend("place", self.step, [{"density": 0.7}])
            self.assertEqual((Adaptive.CALLS, r3.rounds[-1]["attempts"]), ([], []))  # tried before: not run again
            with self.assertRaisesRegex(ValueError, "nothing to extend"):
                f2.extend("cts", self.step, [{}])

    def test_proposal_bindings_invalidate_rounds_without_repeating_baseline(self):
        from sipath import designfile, registry

        def factory(target, offset=0):
            def propose(flow, selected, options, *, adjust=offset):
                return [({"density": round(target + adjust, 2)}, "requested")]
            return propose

        cases = [(0.6, 0, [None, 0.6]), (0.6, 0, []), (0.65, 0, [0.65]), (0.65, 0.05, [0.7])]
        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.dict(registry.ADAPTERS):
            for i, (target, offset, calls) in enumerate(cases):
                registry.register_adapter("place", factory(target, offset), replace=True)
                f = ResumeIntegrity().flow(td, resume=bool(i))
                try:
                    Adaptive.CALLS.clear()
                    item = {"step": "place", "score": "setup_wns", "adapt": {"rounds": 1}}
                    designfile.run_items(f, [("place", "place", self.step, item)])
                    self.assertEqual(Adaptive.CALLS, calls)
                    self.assertEqual(f.head.params["density"], round(target + offset, 2))
                    self.assertEqual(len(f.steps["place"].rounds), 1)
                finally:
                    f.close()

    def test_changed_adaptation_reuses_only_the_baseline(self):
        from sipath import designfile, registry
        def propose(flow, selected, opts):
            return [({"density": opts["target"]}, "requested")]
        def replacement(flow, selected, opts):
            return [({"density": 0.5}, "revised")]

        with tempfile.TemporaryDirectory() as td:
            cases = [(propose, 0.6, 0.6, [None, 0.6]), (propose, 0.6, 0.6, []),
                     (propose, 0.65, 0.65, [0.65]), (replacement, 0.65, 0.5, [0.5]),
                     (replacement, None, None, []), (propose, 0.6, 0.6, [0.6])]
            for i, (adapter, target, expected, calls) in enumerate(cases):
                with self.subTest(i=i), unittest.mock.patch.dict(registry.ADAPTERS, place=adapter):
                    f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"),
                             sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False, resume=bool(i))
                    try:
                        item = {"step": "place", "score": "setup_wns"}
                        if target:
                            item["adapt"] = {"rounds": 1, "target": target}
                        Adaptive.CALLS.clear()
                        designfile.run_items(f, [("place", "place", self.step, item)])
                        self.assertEqual(Adaptive.CALLS, calls)
                        self.assertEqual(f.head.params.get("density"), expected)
                        self.assertEqual(len(f.steps["place"].rounds), int(bool(target)))
                    finally:
                        f.close()

    def test_adaptive_round_budget_can_grow_and_shrink(self):
        from sipath import designfile, registry

        def propose(flow, selected, opts):
            density = round(selected.params.get("density", 0.8) - 0.1, 1)
            return [({"density": density}, "lower")]

        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.dict(registry.ADAPTERS, place=propose):
            for i, (limit, calls) in enumerate([(1, [None, 0.7]), (2, [0.6]), (1, [0.7])]):
                f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"),
                         sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False, resume=bool(i))
                try:
                    Adaptive.CALLS.clear()
                    item = {"step": "place", "score": "setup_wns", "adapt": {"rounds": limit}}
                    designfile.run_items(f, [("place", "place", self.step, item)])
                    self.assertEqual(Adaptive.CALLS, calls)
                    self.assertEqual(len(f.steps["place"].rounds), limit)
                finally:
                    f.close()

    def test_design_file_rounds_stop_with_a_reason(self):
        from sipath import designfile, registry
        calls = []

        def propose(flow, a, cfg):
            calls.append(a.id)
            d = a.params.get("density", 0.8)
            return [({**a.params, "density": round(d - 0.1, 2)}, f"lower than {d}")] if d > 0.55 else []
        propose.options = {"step": 0.1}
        old = registry.adapter("place")
        registry.ADAPTERS["place"] = propose
        try:
            with tempfile.TemporaryDirectory() as td:
                f = self.flow(td)
                f.step("place", self.step, variants=[{"density": 0.8}], score="setup_wns")
                run = designfile.adapt(f, "place", "place", self.step, {"rounds": 5})
                self.assertEqual([a.params["density"] for a in run.attempts], [0.8, 0.7, 0.6, 0.5])
                self.assertEqual(run.selected.params["density"], 0.5)
                self.assertEqual(run.rounds[-1]["stopped"], "nothing hot to answer")
                self.assertEqual(len(calls), 4)
                again = designfile.adapt(f, "place", "place", self.step, {"rounds": 6}, start=len(run.rounds))
                self.assertEqual(again.rounds[-1]["stopped"], "nothing hot to answer")  # a later call: rounds again
                self.assertEqual(len(calls), 5)
                with self.assertRaisesRegex(ValueError, "unknown option"):
                    designfile.adapt(f, "place", "place", self.step, {"rounds": 1, "bogus": 1})
                with self.assertRaisesRegex(ValueError, "no adapter"):
                    designfile.adapt(f, "place", "nope", self.step, {"rounds": 1})
                with self.assertRaisesRegex(ValueError, "rounds must be"):
                    designfile.adapt(f, "place", "place", self.step, {"rounds": 0})
        finally:
            registry.ADAPTERS["place"] = old

    def test_place_adapter_turns_hotspots_into_blockages(self):
        from sipath.steps.adapt import adapt_place
        hot = {"placement": {"hotspots": [{"box": [10, 0, 30, 20], "peak": 97.5}, {"box": [0, 20, 10, 30], "peak": 91}]},
               "rudy": {"hotspots": [{"box": [12, 2, 28, 18], "peak": 120}]}}  # inside the first: not repeated
        a = Attempt("place.0", "place", 0, {"density": 0.8}, None, "/x", status="selected")
        a.outputs, a.metrics = {"heatmaps": hot}, {"std_util": 0.5}
        f = types.SimpleNamespace(pdk=sky130hd("/p"), design=Design("fake", "fake", "x.v", "x.sdc", "macro"))
        props = adapt_place(f, a, {})
        local, glob_ = props
        self.assertEqual([b["box"] for b in local[0]["blockages"]], [[12, 2, 28, 18], [0, 20, 10, 30]])
        self.assertEqual(local[0]["blockages"][0]["max_density"], 70)
        self.assertIn("rudy 120", local[1])
        self.assertEqual(glob_[0], {"density": 0.75})
        a.metrics = {"std_util": 0.754}  # global placement cannot go below the cells' utilization
        self.assertEqual(len(adapt_place(f, a, {})), 1)
        # 600 um2 of cells in an 800 um2 core: the first blockage (256 um2 at 70%) leaves them 0.83 of the rest,
        # the second (100 um2 more) would leave 0.87, over max_fill 0.85: skipped, as GPL-0301 would refuse it
        a.metrics = {"std_util": 0.75, "cell_area_um2": 600.0}
        (blk, why), = adapt_place(f, a, {})
        self.assertEqual([b["box"] for b in blk["blockages"]], [[12, 2, 28, 18]])
        self.assertNotIn("placement 91", why)
        self.assertEqual(len(adapt_place(f, a, {"max_fill": 0.9})[0][0]["blockages"]), 2)
        a.metrics = {"std_util": 0.84, "cell_area_um2": 672.0}  # no room for any: no blockage proposal
        self.assertEqual(adapt_place(f, a, {}), [])
        a.outputs = {"heatmaps": {"placement": {"hotspots": []}}}
        self.assertEqual(adapt_place(f, a, {}), [])

    def test_existing_blockage_density_is_what_placement_gets(self):
        """#127: a 100 x 100 um core with 6,100 um2 of cells and an existing blockage [0, 0, 50, 100] without a
        density. Placement gives it 50%, so a 70% blockage over the disjoint hotspot [60, 0, 80, 100] would
        leave the cells 6100 / (10000 - 2500 - 600) = 88.4% of the rest, over max_fill 0.85: refused, as with
        an explicit 50% (the planner had counted it at 70%: 77.2%, accepted). The proposal's own density stays
        configurable. The planner's decision and the Tcl placement emits agree."""
        from sipath.steps.adapt import adapt_place
        from sipath.steps.place import placement_blockages
        f = types.SimpleNamespace(pdk=sky130hd("/p"), design=Design("fake", "fake", "x.v", "x.sdc", "macro"))

        def plan(existing, cfg=None):
            a = Attempt("place.0", "place", 0, {"density": 0.65, "blockages": [existing]}, None, "/x",
                        status="selected")
            a.outputs = {"heatmaps": {"placement": {"hotspots": [{"box": [60, 0, 80, 100], "peak": 95}]}}}
            a.metrics = {"std_util": 0.61, "cell_area_um2": 6100.0}
            return [p for p, _ in adapt_place(f, a, cfg or {}) if p.get("blockages") != [existing]]

        def tcl(blockages):
            s = FakeSession(".")
            placement_blockages(s, blockages)
            return [x for x in s.scripts if x.startswith("create_blockage")]
        omitted, explicit = {"box": [0, 0, 50, 100]}, {"box": [0, 0, 50, 100], "max_density": 50}
        self.assertEqual(plan(omitted), [])  # refused, as with the density placement gives it
        self.assertEqual(plan(explicit), [])
        self.assertEqual(tcl([omitted]), tcl([explicit]))
        self.assertEqual(tcl([omitted]), ["create_blockage -region {0 0 50 100} -max_density 50"])
        # the proposal's own density is its own setting: at 90% it takes 200 um2 (83.6% fill) and fits
        (blk,), = [[p for p in plan(omitted, {"max_density": 90})]]
        self.assertEqual(blk["blockages"], [omitted, {"box": [60, 0, 80, 100], "max_density": 90}])
        self.assertEqual(tcl(blk["blockages"]), ["create_blockage -region {0 0 50 100} -max_density 50",
                                                 "create_blockage -region {60 0 80 100} -max_density 90"])
        # an existing blockage that names its density keeps it
        self.assertEqual(len(plan({"box": [0, 0, 50, 100], "max_density": 70})), 1)  # 77.2%: fits

    def test_place_records_the_density_global_placement_used(self):
        import types
        from sipath.steps.place import record_density
        raised = ("[WARNING GPL-0302] Target density 0.6500 is too low for the available free area.\n"
                  "Automatically adjusting to uniform density 0.8700.\n"
                  "[INFO GPL-0023] Placement target density:       0.8700\n")
        ctx = types.SimpleNamespace(metrics={}, outputs={})
        with self.assertLogs("sipath", "WARNING") as logs:
            self.assertEqual(record_density(ctx, raised, 0.65), 0.87)
        self.assertIn("used 0.87", logs.output[0])
        self.assertEqual(ctx.metrics["placement_density"], 0.87)
        self.assertEqual(ctx.outputs["density"], {"requested": 0.65, "used": 0.87, "adjusted": True})
        ctx = types.SimpleNamespace(metrics={}, outputs={})
        with self.assertNoLogs("sipath", "WARNING"):
            record_density(ctx, "[INFO GPL-0023] Placement target density:       0.5500\n", 0.55)
        self.assertFalse(ctx.outputs["density"]["adjusted"])
        ctx = types.SimpleNamespace(metrics={}, outputs={})
        self.assertIsNone(record_density(ctx, "", 0.55))  # nothing reported: nothing recorded, not a guess
        self.assertEqual((ctx.metrics, ctx.outputs), ({}, {}))

    def test_fillers_swap_decaps_until_the_layer_cap_holds(self):
        import types
        from unittest import mock
        from sipath.steps import common
        cover = {"DECAP": (2.0, 0.9), "FILL": (1.0, 0.06), "LOGIC": (1.0, 0.5)}
        state = {}

        def run(cap, logic, decaps, fill=None):
            # a die of 100 um2: logic cells, the rest decaps; a removed decap leaves two fill sites
            state.update(counts={"LOGIC": logic, "DECAP": decaps, "FILL": 0, "MACRO": 1}, calls=[])
            ctx = types.SimpleNamespace(session=None, metrics={}, outputs={}, pdk=types.SimpleNamespace(
                fill_cells=["DECAP", "FILL"], cell_lefs=["x.lef"], fill_max_density={"li1": cap} if cap else {}))

            def insert(s, pdk, cells):
                state["calls"].append(list(cells))

            def swap(s, names, cells):
                state["calls"].append(list(cells))
                state["removed"] = state.get("removed", []) + list(names)
                state["counts"]["DECAP"] -= len(names)
                state["counts"]["FILL"] += 2 * len(names)
                return 2 * len(names)
            insts = lambda s, masters: [(f"d{i}", "DECAP") for i in range(state["counts"]["DECAP"])]  # noqa: E731
            with mock.patch.object(common.route_ops, "insert_fillers", insert), \
                    mock.patch.object(common.route_ops, "master_counts", lambda s: dict(state["counts"])), \
                    mock.patch.object(common.route_ops, "instances_of", insts), \
                    mock.patch.object(common.route_ops, "replace_with_fill", swap), \
                    mock.patch.object(common.db, "die_box", lambda s: (0, 0, 10000, 10000)), \
                    mock.patch.object(common.db, "dbu", lambda s: 1000), \
                    mock.patch("sipath.lef.layer_cover", lambda paths, layer: cover):
                return common.insert_fillers(ctx, fill), ctx
        # 40 um2 of logic (li1 20) and 30 decaps (60 um2, li1 54): 0.74 of the die
        r, ctx = run(0.58, 40, 30)
        self.assertEqual((r["li1"]["before"], r["li1"]["met"]), (0.74, True))
        self.assertLessEqual(r["li1"]["after"], 0.58)
        self.assertEqual(ctx.metrics["cell_density_li1"], r["li1"]["after"])
        self.assertEqual(r["li1"]["decaps_replaced"], 30 - state["counts"]["DECAP"])
        self.assertGreater(state["counts"]["DECAP"], 0)  # only what the cap needs, not every decap
        self.assertEqual(state["calls"][0], ["DECAP", "FILL"])  # decaps first, then only the fill cells
        self.assertTrue(all(c == ["FILL"] for c in state["calls"][1:]))
        picked = [int(n[1:]) for n in state["removed"]]  # spread over the rows, not the first ones
        self.assertGreater(max(picked) - min(picked), 15)
        r, ctx = run(0.58, 70, 10)  # li1 35 + 18 of 100: under the cap already, nothing changes
        self.assertEqual((r["li1"]["decaps_replaced"], len(state["calls"])), (0, 1))
        r, ctx = run(None, 40, 30)  # a PDK without a cap: fillers only
        self.assertEqual((r, ctx.outputs, len(state["calls"])), ({}, {}, 1))
        r, ctx = run(0.3, 40, 30, fill=["DECAP"])  # no fill cell to swap in: reported, not met
        self.assertEqual((r["li1"]["decaps_replaced"], r["li1"]["met"]), (0, False))
        from sipath.pdk import _fill_max_density
        self.assertEqual(_fill_max_density("p", {"li1": 0.58}), {"li1": 0.58})
        for bad in (0, 1.5, True, "0.5"):
            with self.assertRaises(ValueError):
                _fill_max_density("p", {"li1": bad})

    def test_blockages_are_checked_and_scores_rank_hotspots(self):
        from sipath import scores
        from sipath.steps.place import placement_blockages
        s = FakeSession(".")
        self.assertEqual(placement_blockages(s, [{"box": [1, 2, 3, 4], "max_density": 60}]), 1)
        self.assertTrue(any("create_blockage -region {1 2 3 4} -max_density 60" in x for x in s.scripts))
        self.assertTrue(any("flow_place_blockages" in x for x in s.scripts[-1:]))  # remembered, to remove them
        for bad in ([{"box": [3, 2, 1, 4]}], [{"box": [1, 2, 3]}], [{"box": [1, 2, 3, 4], "max_density": 100}]):
            with self.assertRaises(ValueError):
                placement_blockages(s, bad)
        sc = scores.get("hotspots_then_wns")
        cool = sc({"wns": 0.5, "grt_overflow": 0, "heatmap_placement_hot_share": 0.08, "heatmap_rudy_hot_share": 0.0})
        hot = sc({"wns": 0.9, "grt_overflow": 0, "heatmap_placement_hot_share": 0.2, "heatmap_rudy_hot_share": 0.0})
        self.assertGreater(cool, hot)  # fewer hot bins wins over slack
        self.assertIsNone(sc({"wns": 0.5}))  # no heatmaps: no score
        self.assertIsNone(sc({"wns": 0.5, "heatmap_placement_hot_share": 0.08}))  # no overflow: not the best, no score


class Phase0Rules(unittest.TestCase):
    def flow(self, td, d=None):
        d = d or Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
        return Flow(d, sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False)

    @staticmethod
    def metrics_step(text):
        def fn(ctx):
            ctx.session.responses["::flow_metrics"] = text
        return fn

    def test_eco_name_collision_keeps_parent(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            r = f.step("place", demo.fake_step())
            ck = r.selected.checkpoint
            with self.assertRaises(EcoRefused):
                f.eco("place", r.selected, [], fn=demo.fake_step(), score="auto")
            self.assertTrue(os.path.isfile(ck))
            self.assertIs(f.steps["place"], r)

    def test_eco_regression_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            r = f.step("route", self.metrics_step("drc 0 wns 1.0 whs 0.2 hpwl_um 100"), score="auto")
            with self.assertRaises(StepFailed) as cm:
                f.eco("eco_bad", r.selected, [], fn=self.metrics_step("drc 0 wns 0.5 whs 0.2 hpwl_um 100"))
            self.assertIn("regressed", str(cm.exception))
            bad = [a for a in f.attempts if a.step == "eco_bad"][0]
            self.assertEqual(bad.status, "rejected")
            self.assertTrue(os.path.isfile(bad.checkpoint))  # kept for inspection
            ok = f.eco("eco_ok", r.selected, [], fn=self.metrics_step("drc 0 wns 0.98 whs 0.2 hpwl_um 100"))
            self.assertEqual(ok.selected.status, "selected")

    def test_eco_compared_with_like_parasitics(self):
        """A signoff head records the placement estimate; the ECO measures extracted parasitics: it is judged
        against the nearest attempt measured the same way (extract), not against the estimate."""
        def step(text, par):
            def fn(ctx):
                ctx.session.responses["::flow_metrics"] = text
                ctx.metrics["parasitics"] = par
            return fn
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            ex = f.step("extract", step("drc 0 wns 4.34 whs 0.11 hpwl_um 100", "rcx"), score="auto")
            so = f.step("signoff", step("drc 0 wns 4.47 whs 0.12 hpwl_um 100", "placement"), parent=ex.selected,
                        score="auto")
            r = f.eco("eco1", so.selected, [], fn=step("drc 0 wns 4.339 whs 0.11 hpwl_um 100", "rcx"))
            self.assertEqual(r.selected.status, "selected")  # 0.001 ns from extract, not 0.13 from the estimate
            self.assertEqual(r.selected.outputs["eco_baseline"], {"attempt": "extract.0", "parasitics": "rcx",
                                                                  "same_parasitics": True})
            with self.assertRaisesRegex(StepFailed, "vs eco1.0 4.339 ns .*rcx parasitics on both sides"):
                f.eco("eco2", r.selected, [], fn=step("drc 0 wns 4.2 whs 0.11 hpwl_um 100", "rcx"))

    def test_unconstrained_design_selects_by_wirelength(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            run = f.step("place", lambda ctx: self.metrics_step(
                f"wns nan tns nan whs inf hpwl_um {ctx.params['h']}")(ctx), variants=[{"h": 300}, {"h": 200}])
            self.assertEqual(run.selected.params, {"h": 200})
            self.assertIsNone(run.selected.metrics["wns"])

    def test_setup_failure_is_recorded(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            with open(os.path.join(td, "blocked"), "w") as fh:
                fh.write("a file where the step directory should be")
            with self.assertRaises(StepFailed):
                f.step("blocked", demo.fake_step())
            with open(os.path.join(td, "graph.json")) as fh:
                g = json.load(fh)
            self.assertEqual(g["attempts"][0]["status"], "failed")

    def test_scores(self):
        self.assertEqual(scores.drc_then_slack({"drc": 0, "wns": 1.0, "whs": -0.1}), (0, -0.1))
        self.assertGreater(scores.auto({"wns": 0.1, "hpwl_um": 5}), scores.auto({"wns": 0.0, "hpwl_um": 1}))

    def test_native_runner_without_platforms(self):
        saved = os.environ.pop("SIPATH_PLATFORMS", None)
        try:
            with self.assertRaises(ValueError) as cm:
                load_pdk("sky130hd")  # no runner, no $SIPATH_PLATFORMS: ${platforms} unknown
        finally:
            if saved is not None:
                os.environ["SIPATH_PLATFORMS"] = saved
        self.assertIn("SIPATH_PLATFORMS", str(cm.exception))


class PadPlan(unittest.TestCase):
    ROLES = sky130hd("/p").io_roles

    def pads(self, spec):
        from sipath.design import Pad
        out, kinds = [], {}
        for edge, lst in spec.items():
            for k, (name, master, kind) in enumerate(lst):
                out.append(Pad(name, edge, k, master))
                if kind:
                    kinds[name] = kind
        return out, kinds

    def test_bond_pin_is_told_by_its_area_not_its_direction(self):
        """IHP's newer sg13g2_io.lef declares IOPadIn's bond pin `pad` INPUT (it was INOUT): counted as a
        core-side pin, it turned the IHP pad rows around (R180/R90, the bond pads facing the core)."""
        from sipath.chip import _bond_pin
        pad = [[5000, 0, 75000, 3000]] * 6  # 70 x 3 um on six layers, on the die edge
        p2c = [[39830, 157810, 40120, 180000], [39725, 179710, 40225, 180000]]
        for io in ("INOUT", "INPUT"):
            pins = [("iovdd", "POWER", "INOUT", [[0, 93500, 80000, 119000]]), ("p2c", "SIGNAL", "OUTPUT", p2c),
                    ("pad", "SIGNAL", io, pad)]
            self.assertEqual(_bond_pin(pins), "pad", io)
        self.assertIsNone(_bond_pin([("vdd", "POWER", "INOUT", [[0, 0, 10, 10]])]))  # a supply pad: none

    def test_mcu8_pad_list_passes(self):
        from sipath import padplan
        m, meta = designs.mcu8_netlist()
        from sipath.design import Pad
        pads = [Pad(p["inst"], p["edge"], p["order"], p["master"]) for p in meta["pads"]]
        r = padplan.check(pads, self.ROLES, meta["pad_kinds"])
        self.assertEqual(r["core_supply_edges"], ["south", "west"])
        self.assertTrue(all(r[e]["io_pairs"] >= 1 for e in ("north", "south", "east", "west")))

    def test_violations_are_reported(self):
        from sipath import padplan
        g, vc, vs, io, so, va, sa = ("gpiov2", "vccd_hvc", "vssd_hvc", "vddio_hvc", "vssio_hvc", "vdda_hvc",
                                     "vssa_hvc")
        pads, kinds = self.pads({
            "north": [("o0", g, "output"), ("a0", g, "analog"), ("p1", vc, None), ("o1", g, "output"),
                      ("p2", vs, None)],
            "south": [("i0", g, "input"), ("p3", io, None), ("p4", so, None)],
        })
        with self.assertRaises(padplan.PadPlanError) as cm:
            padplan.check(pads, self.ROLES, kinds)
        msg = str(cm.exception)
        for expected in ("p1 (vccd) has no adjacent vssd", "north: signal pads but no VDDIO/VSSIO pair",
                         "analog pad a0 next to output o0", "north: analog pads but no VDDA/VSSA pair",
                         "core supply (VCCD/VSSD) pairs on 1 edge(s)"):
            self.assertIn(expected, msg)


from .test_pdn_geometry import PdnGeometry


class PowerStrap(unittest.TestCase):
    """Strap geometry (no OpenROAD): nearest same-net target above, reach
    limited to the strap width, other nets and obstructions respected."""

    def strap(self, special, obs=(), d="W"):
        from sipath.powerconnect import _strap
        pin = (100000, 50000, 104000, 52000)  # met3 tab, 2 um tall
        why = []
        return _strap(pin, d, "met3", ["met4", "met5"], "VDD", special, list(obs), pin, (0, 0, 10**7, 10**7),
                      60000, 400, 1000, why), why

    def test_nearest_target_and_limited_reach(self):
        special = [("VDD", "met4", (80000, 0, 81600, 200000)),         # vertical strap 18.4 um away
                   ("VDD", "met5", (10000, 50500, 99000, 51500))]      # long parallel met5, 1 um away
        r, _ = self.strap(special)
        self.assertEqual(r["to_layer"], "met5")
        self.assertEqual(r["box"][0], 99000 - 1000)  # enters the long target by its own width, not to its far end
        self.assertEqual((r["box"][1], r["box"][3]), (50500, 51500))  # strap = overlap of tab and target

    def test_blocked_by_other_net_or_obstruction(self):
        special = [("VDD", "met4", (80000, 0, 81600, 200000)), ("VSS", "met3", (90000, 49000, 91000, 53000))]
        r, why = self.strap(special)
        self.assertIsNone(r)
        self.assertIn("crosses VSS on met3", why[0])
        r, why = self.strap([("VDD", "met4", (80000, 0, 81600, 200000))], obs=[("met3", (85000, 0, 86000, 99999))])
        self.assertIsNone(r)
        self.assertIn("obstruction", why[0])

    def test_narrow_pin_is_named_not_out_of_reach(self):
        # #30's reproducer: a 900x300 met2 tab beside a same-net higher target overlapping it by 300 DBU
        from sipath.powerconnect import _strap
        pin, why = (0, 0, 900, 300), []
        self.assertIsNone(_strap(pin, "W", "met2", ["met3", "met4"], "VDD", [("VDD", "met3", (-3000, -1000, -1000, 1000))],
                                 [], pin, (-10**6, -10**6, 10**6, 10**6), 60000, 400, 1000, why))
        self.assertEqual(why, ["narrow: the VDD target on met3 1000 DBU away overlaps the pin across the strap by "
                               "300 DBU, under the strap minimum of 1000"])
        why = []  # beyond reach it stays out of reach
        self.assertIsNone(_strap(pin, "W", "met2", ["met3"], "VDD", [("VDD", "met3", (-90000, -1000, -80000, 1000))],
                                 [], pin, (-10**6, -10**6, 10**6, 10**6), 60000, 400, 1000, why))
        self.assertEqual(why, ["no same-net target on a higher layer within reach"])

    def test_unconnected_supply_pin_fails_the_step(self):
        from unittest import mock
        from sipath.steps import common
        d = types.SimpleNamespace(mode="macro", macros=[types.SimpleNamespace(inst="u_ram")], pdn=None)
        ctx = types.SimpleNamespace(design=d, session=None, outputs={}, metrics={},
                                    pdk=types.SimpleNamespace(layers=["met1", "met2", "met3"]))
        rec = {"pin": "vccd1", "net": "VDD", "ok": False, "why": ["met2 W: narrow: ..."]}
        with mock.patch.object(common.db, "die_box", return_value=(0, 0, 1, 1)), \
                mock.patch.object(common, "_via_array", return_value={}), \
                mock.patch.object(common, "macro_supply_pins", return_value={"unconnected": ["vccd1->VDD"]}), \
                mock.patch.object(common, "grid_nets", return_value={"VDD", "VSS"}), \
                mock.patch.object(common, "_no_supply_shorts"), \
                mock.patch("sipath.powerconnect.connect", return_value=[rec]):
            with self.assertRaisesRegex(RuntimeError, r"1 supply pin\(s\) reach no grid shape.*u_ram/vccd1 \(VDD\).*narrow"):
                common.connect_supplies(ctx)
        self.assertEqual(ctx.outputs["power_connections_failed"], ["u_ram/vccd1"])
        self.assertEqual((ctx.metrics["power_straps"], ctx.metrics["power_connections_failed"]), (0, 1))

    def test_an_adapter_claim_is_judged_by_what_it_drew(self):
        from sipath.powerconnect import judge
        die = (0, 0, 100000, 100000)
        blocked = [("u_adc", "met2", (50000, 50000, 60000, 60000)), ("u_ram", "met3", (0, 0, 20000, 20000))]
        strap = ("VDD", "met2", (40000, 52000, 50000, 52300))  # up to the macro's obstruction, not into it
        ok = judge({"ok": True}, [strap], blocked, die, True)
        self.assertEqual((ok["ok"], ok["shapes"]), (True, 1))
        r = judge({"ok": True}, [strap], blocked, die, False)  # the pin is still untouched by its net
        self.assertFalse(r["ok"])
        self.assertIn("no special shape of its net touches the pin", r["why"][0])
        r = judge({"ok": True}, [("VDD", "met2", (49000, 52000, 51000, 52300))], blocked, die, True)
        self.assertFalse(r["ok"])
        self.assertIn("crosses the obstruction of u_adc on met2", r["why"][0])
        r = judge({"ok": True}, [("VDD", "met3", (10000, 10000, 30000, 10300))], blocked, die, True)
        self.assertIn("obstruction of u_ram", r["why"][0])  # any macro's, not only its own
        # an abstract's obstruction over its own pin: a shape on the pin's metal is not a crossing ...
        pin = [("met2", (50000, 51000, 51000, 53000))]
        self.assertTrue(judge({"ok": True}, [("VDD", "met2", (50000, 52000, 51000, 52300))], blocked, die, True,
                              pin)["ok"])
        self.assertTrue(judge({"ok": True}, [("VDD", "met2", (45000, 52000, 51000, 52300))], blocked, die, True,
                              pin)["ok"])  # out of the macro from the pin
        # ... but a shape that leaves the pin inside the obstruction is
        r = judge({"ok": True}, [("VDD", "met2", (50000, 52000, 52000, 52300))], blocked, die, True, pin)
        self.assertIn("crosses the obstruction of u_adc", r["why"][0])
        from sipath.powerconnect import _covered
        self.assertTrue(_covered((0, 0, 10, 10), [(0, 0, 6, 10), (5, 0, 10, 4), (5, 3, 10, 10)]))
        self.assertFalse(_covered((0, 0, 10, 10), [(0, 0, 6, 10), (5, 0, 10, 4), (5, 5, 10, 10)]))
        self.assertIn("outside the die", judge({"ok": True}, [("VDD", "met2", (-10, 0, 10, 10))], [], die,
                                               True)["why"][0])
        for bad in (None, {"ok": "yes"}, ["ok"]):
            self.assertIn("not a record with ok: true or false", judge(bad, [], [], die, True)["why"][0])
        self.assertEqual(judge({"ok": False}, [], [], die, False)["why"], ["the adapter gave no reason"])
        self.assertEqual(judge({"ok": False, "why": "too narrow"}, [], [], die, False)["why"], ["too narrow"])

    def test_a_macro_with_an_adapter_is_connected_by_it_and_checked(self):
        from unittest import mock
        from sipath import registry
        from sipath.steps import common
        grid = ("VDD", "met4", (0, 0, 100000, 1600))
        calls = []

        def adapter(req):
            calls.append((req.inst, req.pin, req.net, req.options, req.via_pitch))
            return outcome.pop(0)
        registry.register_supply_adapter("sipath.tests.adapter", adapter)
        m = types.SimpleNamespace(inst="u_adc", supply_adapter="sipath.tests.adapter",
                                  supply_adapter_options={"w": 1})
        d = types.SimpleNamespace(mode="macro", macros=[m], pdn=None)

        def run(result, after, connected):
            outcome[:] = [result]
            ctx = types.SimpleNamespace(design=d, session=None, outputs={}, metrics={},
                                        pdk=types.SimpleNamespace(layers=["met1", "met2", "met3", "met4"]))
            pins = iter([{"unconnected": ["vccd1->VDD"], "connected": []},
                         {"unconnected": [] if connected else ["vccd1->VDD"],
                          "connected": ["vccd1->VDD"] if connected else []}])
            with mock.patch.object(common.db, "die_box", return_value=(0, 0, 100000, 100000)), \
                    mock.patch.object(common, "_via_array", return_value={"via_pitch": 1600, "via_inset": 800}), \
                    mock.patch.object(common, "macro_supply_pins", side_effect=lambda s, i: next(pins)), \
                    mock.patch.object(common, "grid_nets", return_value={"VDD", "VSS"}), \
                    mock.patch.object(common, "_no_supply_shorts"), \
                    mock.patch("sipath.powerconnect.special_shapes", side_effect=[[grid], [grid, *after]]), \
                    mock.patch("sipath.powerconnect.obstructions",
                               return_value=[("met2", (50000, 50000, 60000, 60000))]), \
                    mock.patch("sipath.powerconnect.SupplyRequest.pin_shapes", new_callable=mock.PropertyMock,
                               return_value=[("met2", (50000, 52000, 50500, 52300))]), \
                    mock.patch("sipath.powerconnect.connect") as generic:
                try:
                    common.connect_supplies(ctx)
                    err = None
                except RuntimeError as e:
                    err = str(e)
            self.assertFalse(generic.called)  # the macro's adapter, not the generic strap
            return ctx, err
        outcome = []
        strap = ("VDD", "met2", (40000, 52000, 50000, 52300))
        try:
            ctx, err = run({"ok": True}, [strap], True)
            self.assertIsNone(err)
            self.assertEqual(calls[-1], ("u_adc", "vccd1", "VDD", {"w": 1}, 1600))
            self.assertEqual(ctx.outputs["power_connections"], [
                {"ok": True, "shapes": 1, "pin": "vccd1", "net": "VDD", "inst": "u_adc",
                 "adapter": "sipath.tests.adapter"}])
            self.assertEqual((ctx.metrics["power_straps"], ctx.metrics["power_straps_adapted"]), (1, 1))
            # a success claim with the pin still off its net is a failed connection, not a connected design
            ctx, err = run({"ok": True}, [strap], False)
            self.assertRegex(err, r"1 supply pin\(s\).*u_adc/vccd1 \(VDD\).*no special shape of its net touches")
            self.assertEqual(ctx.outputs["power_connections_failed"], ["u_adc/vccd1"])
            ctx, err = run({"ok": True}, [("VDD", "met2", (49000, 52000, 51000, 52300))], True)
            self.assertIn("crosses the obstruction of u_adc", err)
            outcome_err = ValueError("no landing")

            def raising(req):
                raise outcome_err
            registry.SUPPLY_ADAPTERS["sipath.tests.adapter"] = raising
            ctx, err = run(None, [], False)
            self.assertIn("the adapter raised ValueError: no landing", err)
        finally:
            registry.SUPPLY_ADAPTERS.pop("sipath.tests.adapter", None)

    def test_odd_box_made_even(self):
        from sipath.powerconnect import _even
        x0, y0, x1, y1 = _even((0, 0, 1725, 17385))
        self.assertEqual(((x1 - x0) % 2, (y1 - y0) % 2), (0, 0))



    def test_landing_kept_clear_of_other_nets(self):
        from sipath.powerconnect import _clear_part, _strap
        # the mcu8 case: a VDD met4 landing across a VSS met4 stripe is cut back
        self.assertEqual(_clear_part((709605, 232580, 733505, 237580), [(728760, 225580, 730360, 460480)], 400, 1000),
                         (709605, 232580, 728360, 237580))
        self.assertIsNone(_clear_part((0, 0, 1000, 1000), [(0, 0, 1000, 1000)], 400, 1000))
        # met3 strap to a met5 target: the met4 landing must avoid a VSS met4 shape
        pin = (100000, 50000, 104000, 52000)
        special = [("VDD", "met5", (80000, 40000, 90000, 60000)), ("VSS", "met4", (80000, 40000, 90000, 60000))]
        why = []
        self.assertIsNone(_strap(pin, "W", "met3", ["met4", "met5"], "VDD", special, [], pin, (0, 0, 10**7, 10**7),
                                 60000, 400, 1000, why))
        self.assertIn("via landing", why[0])

    def test_special_shorts_sweep(self):
        from sipath.powerconnect import touching_pairs
        shapes = [("VDD", "met4", 0, 0, 10, 10), ("VSS", "met4", 10, 5, 20, 8),  # touching edge: a short
                  ("VSS", "met4", 30, 0, 40, 10), ("VDD", "met3", 35, 0, 45, 10),  # other layer: fine
                  ("VDD", "met4", 0, 20, 10, 30), ("VDD", "met4", 5, 25, 15, 35)]  # same net: fine
        r = touching_pairs(shapes)
        self.assertEqual([(x["layer"], x["nets"]) for x in r], [("met4", ["VDD", "VSS"])])

class Scheduler(unittest.TestCase):
    def flow(self, td):
        d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
        return Flow(d, sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False)

    def test_variants_parallel_cap_selection(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            conc = demo.Concurrency()
            run = f.step("place", demo.fake_step(conc, delay=0.1), variants=[{"d": i} for i in range(6)],
                         parallel=2, score="setup_wns")
            self.assertLessEqual(conc.peak, 2)
            self.assertEqual(conc.peak, 2)
            best = max(run.attempts, key=lambda a: a.metrics["wns"])
            self.assertIs(run.selected, best)
            self.assertEqual(sum(a.status == "rejected" for a in run.attempts), 5)
            with open(os.path.join(td, "graph.json")) as fh:
                g = json.load(fh)
            self.assertEqual(len(g["attempts"]), 6)  # rejected attempts stay
            self.assertEqual(len({a.session_id for a in run.attempts}), 6)  # one session each
            for a in run.attempts:
                self.assertTrue(os.path.isfile(a.checkpoint))

    def test_retry_with_runs_one_fresh_attempt(self):
        from sipath.scheduler import RetryWith, StepFailed
        calls = []

        def fragile(ctx):  # an incremental attempt that asks for a full one
            calls.append(dict(ctx.params))
            if not ctx.params.get("full"):
                raise RetryWith({"full": True}, "patch lost nets")
            ctx.metrics["wns"] = 0.5
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            run = f.step("patch", fragile, variants=[{"k": 1}], score="setup_wns")
            self.assertEqual([a.status for a in run.attempts], ["failed", "selected"])
            first, retry = run.attempts
            self.assertIn("patch lost nets", first.error)
            self.assertEqual((retry.params, retry.retry_of, retry.index), ({"k": 1, "full": True}, first.id, 1))
            self.assertEqual(len(calls), 2)
            g = _read_json(os.path.join(td, "graph.json"))
            self.assertEqual([a.get("retry_of") for a in g["attempts"] if a["step"] == "patch"], [None, first.id])
            self.assertEqual([a.get("retry_reason") for a in g["attempts"] if a["step"] == "patch"],
                             [None, "patch lost nets"])  # the retry says why it ran

        def always(ctx):  # a retry that asks again is not retried
            raise RetryWith({"full": True}, "still lost")
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            with self.assertRaises(StepFailed):
                f.step("patch", always, score="setup_wns")
            self.assertEqual(len([a for a in f.attempts if a.step == "patch"]), 2)

    def test_repair_on_a_failing_global_router_retries_without_repair(self):
        from sipath import eco
        from sipath.scheduler import RetryWith
        from sipath.session import TclError

        class Session:
            def __init__(self):
                self.scripts = []

            def run(self, script, check=True, timeout=None):
                self.scripts.append(script)
                if script.startswith("repair_timing"):  # aes: a resized pin leaves its net's guides
                    raise TclError(script, "GRT-0229", "", "[ERROR GRT-0229] Vertical edge usage exceeds ...")
        with tempfile.TemporaryDirectory() as td:
            ctx = types.SimpleNamespace(design=types.SimpleNamespace(analog_nets=[], analog_supplies=[], groups=[]),
                                        pdk=None, path=lambda n: os.path.join(td, n))
            with unittest.mock.patch.object(eco, "_slacks", lambda s: (-1.0, 0.1)), \
                    unittest.mock.patch.object(eco, "_locations", lambda s: {}), \
                    unittest.mock.patch.object(eco, "_masters", lambda s: {}), \
                    unittest.mock.patch.object(eco, "_wire_signature", lambda s, p: ""), \
                    unittest.mock.patch.object(eco, "patch_limit", lambda s, m: 40), \
                    unittest.mock.patch.object(eco.wires, "normalize", lambda s, p: None), \
                    unittest.mock.patch.object(eco.eco_ops.tcl, "margins", lambda *a: ""):
                ctx.session = Session()
                with self.assertRaises(RetryWith) as r:
                    eco.post_route_repair(ctx)
                self.assertEqual(r.exception.params, {"rounds": 0})
                ctx.session = Session()  # the retry: no repair_timing at all, and it says so
                out = eco.post_route_repair(ctx, max_iter=0)
                self.assertFalse(any(x.startswith("repair_timing") for x in ctx.session.scripts))
                self.assertEqual(out["rounds"][0]["note"], "post-route timing repair off (rounds 0)")

    def test_setup_repair_that_leaves_slack_worse_retries_without_it(self):
        import contextlib
        from sipath import eco
        from sipath.scheduler import RetryWith

        class Session:
            def __init__(self):
                self.scripts = []

            def run(self, script, check=True, timeout=None):
                self.scripts.append(script)

        def run(after, setup_repair=True):
            slacks = iter([(-2.32, 0.10), after])
            moved = iter([{"a": (0, 0)}, {"a": (1, 0)}])
            ctx = types.SimpleNamespace(design=types.SimpleNamespace(analog_nets=[], analog_supplies=[], groups=[]),
                                        pdk=None, path=lambda n: os.path.join(td, n), session=Session())
            patches = {"_slacks": lambda s: next(slacks), "_locations": lambda s: next(moved),
                       "_masters": lambda s: {"a": "x"}, "_wire_signature": lambda s, p: "",
                       "patch_limit": lambda s, m: 40, "_equivalent": lambda s, a, b: None,
                       "_inst_nets": lambda s, i: {"n1"},
                       "patch_route": lambda *a, **k: {"route_mode": "patch"}}
            with contextlib.ExitStack() as st:
                for k, v in patches.items():
                    st.enter_context(unittest.mock.patch.object(eco, k, v))
                for k in ("reabut_all", "enforce_fences", "check_placement", "datapath_check", "run_rcx"):
                    st.enter_context(unittest.mock.patch.object(eco.steps, k, lambda *a, **kw: None))
                st.enter_context(unittest.mock.patch.object(eco.steps, "fence_violations", lambda *a: []))
                st.enter_context(unittest.mock.patch.object(eco.wires, "normalize", lambda s, p: None))
                st.enter_context(unittest.mock.patch.object(eco.place_ops, "detailed_placement", lambda s: None))
                st.enter_context(unittest.mock.patch.object(eco.eco_ops, "write_verilog", lambda s, p: None))
                st.enter_context(unittest.mock.patch.object(eco.eco_ops, "remove_fillers", lambda s: None))
                st.enter_context(unittest.mock.patch.object(eco.eco_ops.tcl, "margins", lambda *a: ""))
                return ctx.session, eco.post_route_repair(ctx, max_iter=2, setup_repair=setup_repair)
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(RetryWith) as r:  # aes at 3.6 ns: -2.32 before, -2.67 after the re-route
                run((-2.67, 0.07))
            self.assertEqual(r.exception.params, {"setup_repair": False})
            self.assertIn("-2.320 ns before, -2.670 ns after", r.exception.reason)
            s, out = run((-2.32 - 0.0005, 0.07))  # within 1 ps: kept
            self.assertEqual(out["rounds"][-1]["wns"], -2.3205)
            s, out = run((-2.10, 0.07))  # better: kept
            self.assertTrue(any(x.startswith("repair_timing -setup") for x in s.scripts))
            s, out = run((-2.67, 0.07), setup_repair=False)  # the retry: hold repair only, never retried again
            self.assertFalse(any(x.startswith("repair_timing -setup") for x in s.scripts))
            self.assertTrue(any(x.startswith("repair_timing -hold") for x in s.scripts))
        self.assertEqual(eco.worst_slack({"wns": -1.0, "whs": -2.0}), -2.0)
        self.assertEqual(eco.worst_slack({"wns": None, "whs": 0.1}), 0.1)
        self.assertIsNone(eco.worst_slack({"wns": None, "whs": None}))

    def test_every_step_leaves_a_run_report(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            a = f.step("place", demo.fake_step(), variants=[{"d": 1}, {"d": 2}], score="setup_wns")
            try:
                f.step("cts", demo.fake_step(fail_if=lambda p: True), parent=a.selected)
            except StepFailed:
                pass
            with open(os.path.join(td, "report.md")) as fh:
                md = fh.read()
            self.assertIn("| place | 2/2 | place.", md)
            self.assertIn("| cts | 0/1 | none |", md)
            self.assertIn("## Failures", md)
            self.assertIn("**cts.0**", md)
            with open(os.path.join(td, "report.html")) as fh:
                self.assertIn("<table>", fh.read())

    def test_threads_per_step_and_shared_among_parallel_attempts(self):
        from sipath.config import Config
        with tempfile.TemporaryDirectory() as td:
            sessions = []
            def factory(d):
                s = FakeSession(d, responses={"::flow_timing_prep": "placement"})
                sessions.append(s)
                return s
            f = Flow(Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def"), sky130hd("/p"), td,
                     factory, validate_inputs=False, config=Config(threads=12))
            seen = {}
            def place(ctx):
                demo.fake_step(delay=0)(ctx)
                seen[ctx.attempt.id] = ctx.threads
            set_count = lambda s: [x for x in s.scripts if x.startswith("set_thread_count")]  # noqa: E731
            f.step("place", place, score="setup_wns")  # one attempt: the run's threads, nothing to change
            self.assertEqual(seen["place.0"], 12)
            self.assertEqual(set_count(sessions[0]), [])
            r = f.step("cts", place, parent=f.steps["place"].selected, variants=[{"threads": 4}], score="setup_wns")
            self.assertEqual(seen[r.attempts[0].id], 4)
            self.assertEqual(set_count(sessions[1]), ["set_thread_count 4"])
            # three attempts at once share the run's 12
            r = f.step("route_digital", place, parent=r.selected, variants=[{"iters": i} for i in (1, 2, 3)],
                       parallel=3, score="setup_wns")
            self.assertEqual({seen[a.id] for a in r.attempts}, {4})
            self.assertEqual([set_count(s) for s in sessions[2:]], [["set_thread_count 4"]] * 3)

    def test_threads_param_on_openroad_steps_only(self):
        from sipath import params, registry, steps
        params.check("place", {"threads": 8})
        params.check("signoff", {"threads": 8})
        with self.assertRaises(ValueError):
            params.check("place", {"threads": 0})
        with self.assertRaises(ValueError):  # Yosys: no OpenROAD threads
            params.check("synth", {"threads": 8})
        def mine(ctx):
            pass
        registry.register_step("my_threads_step", mine)
        self.addCleanup(lambda: (steps.STEPS.pop("my_threads_step"), params.STEP_PARAMS.pop("my_threads_step"),
                                 params.DECLARED.pop("my_threads_step")))
        params.check("my_threads_step", {"threads": 2})

    def test_ppa_clock_evidence_is_local(self):
        from sipath.steps.common import clock_estimates
        data = dict(wns=-99, clocks=[["fast", "5", "0", "0"], ["bus", "20", "0", "0"], ["virt", "10", "0", "1"],
                                     ["gen", "10", "1", "0"]],
                    clock_setup=[["0", "tt", "-1"], ["0", "ss", "-2"], ["1", "tt", "4"], ["1", "ss", "6"],
                                 ["3", "tt", "3"], ["3", "ss", "2"]])
        for sample in data["clock_setup"]:
            sample.extend(["reg", "1"])
        a, b, v, g = clock_estimates(data, "tt", ["tt", "ss"], 0.05)
        self.assertEqual((a["limiting_corner"], a["suggested_period_ns"], a["fmax_mhz"]), ("ss", 7.35, 166.7))
        self.assertEqual((b["limiting_corner"], b["suggested_period_ns"], b["worst_fmax_mhz"]), ("tt", 16.8, 62.5))
        self.assertIsNone(v["fmax_mhz"])
        self.assertIsNone(g["sdc"])
        data["clock_setup"][1][2] = "Inf"
        a = clock_estimates(data, "tt", ["tt", "ss"], 0)[0]
        self.assertIsNone(a["by_corner"]["ss"]["fmax_mhz"])
        self.assertIsNone(a["suggested_period_ns"])

    def test_ppa_only_clock_counts_io_paths(self):
        """One real clock and its virtual I/O twin: the period must also fit the I/O paths (a multiplier with
        9.39 ns of register slack but 0.73 ns from an input cannot run at 9.04 ns)."""
        from sipath.steps.common import clock_estimates
        data = dict(wns="4.6", corners=[["tt", "4.6", "0.5"], ["ss", "0.73", "1.3"]],
                    clocks=[["io", "18", "0", "1"], ["clk", "18", "0", "0"]],
                    clock_setup=[["1", "tt", "13", "reg", 1], ["1", "ss", "9.39", "reg", 1],
                                 ["1", "tt", "4.6", "io", 1], ["1", "ss", "0.73", "io", 1]])
        io, clk = clock_estimates(data, "tt", ["tt", "ss"], 0.05)
        self.assertEqual((clk["scope"], clk["fmax_mhz"], clk["limiting_corner"], clk["suggested_period_ns"]),
                         ("design", 74.6, "ss", 18.14))
        self.assertEqual(clk["by_corner"]["ss"]["register_slack_ns"], 9.39)
        self.assertIsNone(io["suggested_period_ns"])
        data["clock_setup"] = data["clock_setup"][2:]  # I/O only
        self.assertEqual(clock_estimates(data, "tt", ["tt", "ss"], 0.05)[1]["suggested_period_ns"], 18.14)
        # one corner: the design's slacks are only in wns
        one = dict(wns="0.73", corners=[], clocks=data["clocks"], clock_setup=[["1", "tt", "0.73", "io", 1]])
        self.assertEqual(clock_estimates(one, "tt", ["tt"], 0.05)[1]["achievable_period_ns"], 17.27)

    def test_ppa_clock_windows(self):
        from sipath.steps.common import clock_estimates
        data = dict(wns="1", corners=[["ss", "-2", "0"]],
                    clocks=[["clk", "10", "0", "0"]],
                    clock_setup=[[0, "tt", 1, "reg", 1], [0, "tt", 1.5, "reg", 2],
                                 [0, "ss", -2, "io", 1], [0, "ss", -1.5, "reg", 0.5]])
        clk = clock_estimates(data, "tt", ["tt", "ss"], 0)[0]
        tt, ss = (clk["by_corner"][v] for v in ("tt", "ss"))
        # Neither limiting path is the raw WNS path.
        self.assertEqual((tt["setup_slack_ns"], tt["limiting_cycles"], tt["achievable_period_ns"]), (1, 2, 9.25))
        self.assertEqual((ss["setup_slack_ns"], ss["limiting_cycles"], ss["achievable_period_ns"]), (-2, 0.5, 13))
        self.assertEqual((tt["limiting_slack_ns"], ss["limiting_slack_ns"]), (1.5, -1.5))
        self.assertEqual((clk["limiting_corner"], clk["suggested_period_ns"]), ("ss", 13))
        for invalid in ("unknown", 0, -1, "NaN", "Inf"):
            data["clock_setup"][-1][-1] = invalid
            clk = clock_estimates(data, "tt", ["tt", "ss"], 0)[0]
            self.assertIsNone(clk["suggested_period_ns"])
            self.assertIsNone(clk["by_corner"]["ss"]["fmax_mhz"])
        data["clock_setup"] = [[0, "tt", 1.5, "reg", 2]]
        self.assertIsNone(clock_estimates(data, "tt", ["tt"], 0)[0]["fmax_mhz"])  # unexplained WNS

    def test_ppa_uses_one_corner_and_every_corners_parasitics(self):
        from types import SimpleNamespace as NS
        from sipath import steps
        from sipath.fingerprint import file_hash
        with tempfile.TemporaryDirectory() as td:
            spefs = {c: os.path.join(td, c + ".spef") for c in ("ss", "tt", "ff", "ss_max")}
            for c, path in spefs.items():
                _write_text(path, c)
            slack = {"ss": 3.9, "tt": 6.0, "ff": 7.0}
            def run(corners, spefs):
                ran = []
                values = ("std_area 80.0 macro_area 0.0 cells 9 core_area 200.0 wns 6.0 tns 0.0 whs 0.3 corners {%s} "
                          "clocks {{clk 10.0 0 0}} clock_setup {%s}" % (
                              " ".join("{%s %s 0.5}" % (c, slack[c]) for c in corners if len(corners) > 1),
                              " ".join("{0 %s %s reg 1}" % (c, slack[c]) for c in corners)))
                def tcl(script, **kw):
                    ran.append(script)
                    return NS(output="Total 1.0e-05 2.0e-05 3.0e-10 3.0e-05 100.0%\n", value=values, rc=0)
                source = NS(id="extract.0", parent=None, outputs={"spef_corners": spefs},
                            artifacts={p: file_hash(p) for p in spefs.values()})
                pdk = NS(analysis_corners=lambda: [NS(name=c) for c in corners], typical=lambda: NS(name="tt"))
                ctx = NS(parent=source, pdk=pdk, params={}, metrics={"wirelength_um": 9.0}, outputs={},
                         path=lambda name: os.path.join(td, name),
                         session=NS(run=tcl, value=lambda script: tcl(script).value))
                steps.ppa(ctx)
                with open(os.path.join(td, "ppa.md")) as fh:
                    return ctx.outputs["ppa"], "\n".join(ran), fh.read()
            res, ran, md = run(["ss", "tt", "ff"], spefs)
            for c in ("ss", "tt", "ff"):
                self.assertRegex(ran, r"flow_read_spef \S*%s\S* \S*%s\.spef" % (c, c))
            self.assertNotIn("ss_max", ran)  # not an analysis corner
            self.assertRegex(ran, r"report_power -scene \S*tt")
            self.assertRegex(ran, r"set __corner \S*tt")
            self.assertEqual((res["corner"], res["parasitics"]), ("tt", "extracted"))
            clock = res["timing"]["clocks"][0]  # achievable at tt; the suggestion is one that ss can meet
            self.assertEqual((clock["achievable_period_ns"], clock["suggested_period_ns"], clock["suggested_corner"]),
                             (4.0, 6.41, "ss"))
            self.assertEqual(res["timing"]["corners"]["ss"], {"wns_ns": 3.9, "whs_ns": 0.5})
            self.assertEqual(res["power"]["total_w"], 3e-05)
            self.assertIn("corner ss: WNS 3.9 ns, WHS 0.5 ns", md)
            self.assertIn("suggested `create_clock -name clk -period 6.41 ...` for corner ss", md)
            # one corner: no corner options, no list of corners
            res, ran, md = run(["tt"], spefs)
            self.assertNotIn("-scene", ran.replace(steps.PPA_TCL, ""))
            self.assertNotIn("corners", res["timing"])
            self.assertEqual(res["timing"]["clocks"][0]["suggested_period_ns"], 4.2)
            # a corner without its SPEF is not timed without wires
            res, ran, _ = run(["ss", "tt"], {"tt": spefs["tt"]})
            self.assertEqual(res["parasitics"], "placement-estimate")
            self.assertNotIn("flow_read_spef", ran)

    def test_report_shows_the_ppa_first_cut(self):
        ppa = {"parasitics": "global routing", "corner": "tt_nom",
               "area": {"std_cell_um2": 812.5, "macro_um2": 0.0, "cells": 140, "core_um2": 2000.0, "utilization": 0.41},
               "timing": {"wns_ns": -0.4, "tns_ns": -3.1, "whs_ns": 0.05,
                          "clocks": [{"clock": "clk", "period_ns": 5.0, "achievable_period_ns": 5.4, "fmax_mhz": 185.2,
                                      "suggested_period_ns": 5.67, "sdc": "create_clock -name clk -period 5.67 ..."}]},
               "power": {"internal_w": 1e-4, "switching_w": 5e-5, "leakage_w": 1e-9, "total_w": 1.5e-4},
               "wirelength_um": 9000.0, "wirelength_kind": "HPWL"}
        def step(ctx):
            demo.fake_step(delay=0)(ctx)
            ctx.outputs["ppa"] = ppa
        with tempfile.TemporaryDirectory() as td:
            self.flow(td).step("route", step, score="setup_wns")
            with open(os.path.join(td, "report.md")) as fh:
                md = fh.read()
            self.assertIn("## PPA (first cut from route: global routing parasitics, corner tt_nom)", md)
            self.assertIn("achievable 5.4 ns (fmax 185.2 MHz), suggested period 5.67 ns |", md)
            self.assertIn("| wirelength (HPWL) | 9000 um |", md)

    def test_failure_writes_no_checkpoint_and_parent_rules(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            run = f.step("a", demo.fake_step(fail_if=lambda p: p["k"] == 1), variants=[{"k": 0}, {"k": 1}],
                         score="setup_wns")
            failed = run.attempts[1]
            self.assertEqual(failed.status, "failed")
            self.assertIsNone(failed.checkpoint)
            self.assertFalse(any(n.endswith(".odb") for n in os.listdir(failed.dir)))
            with self.assertRaises(ValueError):
                f.step("b", demo.fake_step(), parent=failed)
            with self.assertRaises(StepFailed):
                f.step("c", demo.fake_step(fail_if=lambda p: True), parent=run.selected)

    def test_eco_refusals(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.flow(td)
            r = f.step("route", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], score="setup_wns")
            rejected = [a for a in r.attempts if a.status == "rejected"][0]
            with self.assertRaises(EcoRefused):
                f.eco("e0", rejected, [], fn=demo.fake_step(), score="setup_wns")
            e1 = f.eco("e1", r.selected, [], fn=demo.fake_step(), score="setup_wns")
            with self.assertRaises(EcoRefused):  # parent is a sibling of the head
                f.eco("e2", r.selected, [], fn=demo.fake_step(), score="setup_wns")
            f.eco("e3", e1.selected, [], fn=demo.fake_step(), score="setup_wns")

    def test_tcl_error_fails_attempt(self):
        with tempfile.TemporaryDirectory() as td:
            d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
            f = Flow(d, sky130hd("/p"), td, lambda w: FakeSession(w, fail_on=("global_placement",)),
                     validate_inputs=False)
            with self.assertRaises(StepFailed) as cm:
                f.step("place", lambda ctx: ctx.session.run("global_placement -timing_driven"))
            self.assertIn("TclError", str(cm.exception))
            self.assertEqual(f.attempts[0].metrics, {})

    def test_named_scores(self):
        self.assertGreater(scores.drc_then_wns({"drc": 0, "wns": -1}), scores.drc_then_wns({"drc": 1, "wns": 2}))
        self.assertIsNone(scores.setup_wns({}))
        with self.assertRaises(KeyError):
            scores.get("nope")


class ResumeAndCancel(unittest.TestCase):
    """5.1 resume, 5.2 forensics, 6.2 cancellation, on stand-in sessions."""

    def make(self, td, factory=None, **kw):
        d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
        made = []

        def fac(w):
            s = (factory or demo.fake_factory())(w)
            made.append(s)
            return s
        f = Flow(d, sky130hd("/p"), td, fac, validate_inputs=False, **kw)
        return f, made

    def test_repeat_after_resume_checks_step_and_score_identity(self):
        def replacement(ctx):
            raise AssertionError("must reject before execution")

        def new_score(metrics):
            return 1

        with tempfile.TemporaryDirectory() as td:
            original = demo.fake_step(delay=0)
            f, _ = self.make(td)
            f.step("a", original, score="setup_wns")
            f.close()
            resumed, made = self.make(td, resume=True)
            self.addCleanup(resumed.close)
            selected = resumed.step("a", original, score="setup_wns")
            self.assertIs(selected, resumed.step("a", original, score="setup_wns"))
            with self.assertRaisesRegex(ValueError, "different implementation"):
                resumed.step("a", replacement, score="setup_wns")
            with unittest.mock.patch.dict(scores.SCORES, {"setup_wns": new_score}):
                with self.assertRaisesRegex(ValueError, "scoring policy"):
                    resumed.step("a", original, score="setup_wns")
            self.assertIs(resumed.head, selected.selected)
            self.assertEqual(made, [])

    def test_resume_reuses_recorded_steps(self):
        with tempfile.TemporaryDirectory() as td:
            f, _ = self.make(td)
            a = f.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], score="setup_wns")
            b = f.step("b", demo.fake_step(), parent=a.selected, variants=[{"k": 2}], score="setup_wns")
            f2, made = self.make(td, resume=True)
            a2 = f2.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], score="setup_wns")
            b2 = f2.step("b", demo.fake_step(), parent=a2.selected, variants=[{"k": 2}], score="setup_wns")
            self.assertEqual(made, [])  # nothing ran again
            self.assertEqual((a2.selected.id, b2.selected.id), (a.selected.id, b.selected.id))
            self.assertTrue(a2.resumed and a2.selected.resumed)
            self.assertTrue(os.path.isfile(b2.selected.checkpoint))
            with self.assertRaises(ValueError):  # same name, other variants
                f2.step("a", demo.fake_step(), variants=[{"k": 9}], score="setup_wns")
            c = f2.step("c", demo.fake_step(), parent=b2.selected, score="setup_wns")  # continues from it
            self.assertEqual(len(made), 1)
            self.assertIs(c.selected.parent, b2.selected)

    def inputs(self, td):
        """A fake design over real files, so a test can edit them between runs."""
        files = {}
        for n, text in (("x.v", "module fake; endmodule\n"), ("x.sdc", "create_clock -period 10 [get_ports clk]\n"),
                        ("x.def", "VERSION 5.8 ;\n")):
            files[n] = os.path.join(td, "in", n)
            os.makedirs(os.path.dirname(files[n]), exist_ok=True)
            with open(files[n], "w") as fh:
                fh.write(text)
        return files

    def make_real(self, td, files, **kw):
        d = Design("fake", "fake", files["x.v"], files["x.sdc"], "macro", floorplan_def=files["x.def"])
        made = []

        def fac(w):
            s = demo.fake_factory()(w)
            made.append(s)
            return s
        return Flow(d, sky130hd("/p"), os.path.join(td, "run"), fac, validate_inputs=False, **kw), made

    def chain(self, f):
        a = f.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], score="setup_wns")
        b = f.step("b", demo.fake_step(), parent=a.selected, score="setup_wns")
        return a, b

    def test_resume_reruns_after_an_input_changes(self):
        """An edited SDC is never silently reused: every step after it runs again, the old attempts stay
        as stale with the reason; an unchanged resume runs nothing."""
        with tempfile.TemporaryDirectory() as td:
            files = self.inputs(td)
            f, _ = self.make_real(td, files)
            a, b = self.chain(f)
            f2, made = self.make_real(td, files, resume=True)
            self.chain(f2)
            self.assertEqual((made, f2.stale, f2.input_changes), ([], [], []))  # nothing changed: nothing ran
            with open(files["x.sdc"], "w") as fh:
                fh.write("create_clock -period 5 [get_ports clk]\n")
            f3, made = self.make_real(td, files, resume=True)
            self.assertEqual(f3.input_changes, ["x.sdc changed"])
            a3, b3 = self.chain(f3)
            self.assertEqual(len(made), 3)  # a's two variants and b
            self.assertEqual([s["step"] for s in f3.stale], ["a", "b"])
            self.assertIn("x.sdc changed", f3.stale[0]["reason"])
            self.assertIn("parent changed", f3.stale[1]["reason"])
            self.assertEqual(sorted(x.id for x in a3.attempts), ["a.2", "a.3"])  # new ids after the stale ones
            g = _read_json(os.path.join(td, "run", "graph.json"))
            st = {x["id"]: (x["status"], x.get("stale_reason")) for x in g["attempts"]}
            self.assertEqual(st["a.0"][0], "stale")
            self.assertEqual(st[a.selected.id][0], "stale")
            self.assertTrue(os.path.isfile(a.selected.checkpoint))  # kept, never reused
            self.assertNotEqual(g["steps"]["a"]["fingerprint"], None)
            f4, made = self.make_real(td, files, resume=True)  # and the re-run is itself resumable
            self.chain(f4)
            self.assertEqual(made, [])

    def test_resume_reruns_after_an_included_rule_changes_and_reuses_otherwise(self):
        """#95 through a resume: an unchanged included rule reuses, an edited one runs again, and a deck whose
        inputs cannot be read from its text runs its checks again every time (#104: the layout is reused)."""
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            files = self.inputs(td)
            deck, rule = Path(td, "audit.drc"), Path(td, "metal1.drc")
            deck.write_text("source($input, $topcell)\n# %include metal1.drc\n")
            rule.write_text("(m1 - m1).output('REVIEW_MET1')\n")

            def run(resume):
                p = sky130hd("/p")
                p.signoff["drc_deck"] = str(deck)
                d = Design("fake", "fake", files["x.v"], files["x.sdc"], "macro", floorplan_def=files["x.def"])
                f = Flow(d, p, os.path.join(td, "run"), demo.fake_factory(), validate_inputs=False, resume=resume)
                layout = f.step("a", demo.fake_step())
                return layout.selected.id, f.step("check", self.check_step(), parent=layout.selected).selected.id
            original = run(False)
            self.assertEqual(run(True), original)
            rule.write_text("m1.output('REVIEW_MET1')\n")
            edited = run(True)
            self.assertNotEqual(edited[1], original[1])
            self.assertEqual(run(True), edited)
            for opaque in ("load ENV['RULES']", "mode = File.binread('/x/mode.txt')"):
                deck.write_text(f"source($input, $topcell)\n{opaque}\n")
                first, second = run(True), run(True)
                self.assertEqual(first[0], second[0])  # the layout is reused
                self.assertNotEqual(first[1], second[1])  # its check runs again
            # a deck that names the file it reads is fingerprinted with it: reused until the file changes
            mode = Path(td, "mode.txt")
            mode.write_text("off")
            deck.write_text("# sipath-input: mode.txt\nsource($input, $topcell)\n"
                            "mode = File.binread(File.join(File.dirname(__FILE__), 'mode.txt'))\n")
            declared = run(True)
            self.assertEqual(run(True), declared)
            mode.write_text("on")
            self.assertNotEqual(run(True)[1], declared[1])

    @staticmethod
    def check_step():
        """A stand-in check: a passing signoff report."""
        def fn(ctx):
            ctx.session.responses["::flow_metrics"] = demo.fake_metrics(ctx.params)
            rpt = ctx.path("signoff.json")
            _write_json(rpt, {"pass": True, "checks": ["drc"], "required": ["drc"], "failures": []})
            ctx.outputs["signoff"] = rpt
            ctx.metrics["signoff_pass"] = True
        return fn

    def test_resume_hashes_nested_sdc_and_reruns_opaque_tcl(self):
        from pathlib import Path
        for entry in ("sdc", "signoff_sdc"):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory() as td:
                files = self.inputs(td)
                shared, nested, wrapper = [Path(td, name) for name in ("clock.sdc", "nested.sdc", "wrapper.sdc")]
                shared.write_text("create_clock -period 10 [get_ports {clk}]\n")
                nested.write_text(f"::source {{{shared}}}\n")
                wrapper.write_text(f"read_sdc {{{nested}}}\n")
                if entry == "sdc":
                    files["x.sdc"] = str(wrapper)
                def run(resume):
                    d = Design("fake", "fake", files["x.v"], files["x.sdc"], "macro", floorplan_def=files["x.def"],
                               signoff_sdc=str(wrapper) if entry == "signoff_sdc" else None)
                    f = Flow(d, sky130hd("/p"), os.path.join(td, "run"), demo.fake_factory(),
                             validate_inputs=False, resume=resume)
                    return self.chain(f)[1].selected.id
                original = run(False)
                self.assertEqual(run(True), original)
                shared.write_text("create_clock -period 20 [get_ports {clk}]\n")
                updated = run(True)
                self.assertNotEqual(updated, original)
                self.assertEqual(run(True), updated)
                # variables, expr and current_design are deterministic: a resume still reuses
                nested.write_text(f"current_design fake\nset dir {{{td}}}\nset half [expr 10 / 2]\n"
                                  f"source $dir/clock.sdc\n")
                kept = run(True)
                self.assertEqual(run(True), kept)
                shared.write_text("create_clock -period 30 [get_ports {clk}]\n")  # through the variable path
                self.assertNotEqual(run(True), kept)
                nested.write_text("set path $::env(SHARED_SDC); source $path\n")
                self.assertNotEqual(run(True), run(True))

    def test_resume_ignores_what_only_changes_speed(self):
        from sipath.config import Config
        with tempfile.TemporaryDirectory() as td:
            files = self.inputs(td)
            f, _ = self.make_real(td, files, config=Config(threads=2, command_timeout=100))
            self.chain(f)
            f2, made = self.make_real(td, files, resume=True, config=Config(threads=7, command_timeout=900))
            self.chain(f2)
            self.assertEqual((made, f2.stale), ([], []))
            f3, made = self.make_real(td, files, resume=True,
                                      config=Config(image="other/orfs@sha256:" + "1" * 64))  # a result-changing key
            self.assertEqual(f3.input_changes, ["configuration changed: image"])
            self.chain(f3)
            self.assertEqual(len(made), 3)

    def test_strict_resume_tracks_threads_and_keeps_attempt_allocation(self):
        from sipath.config import Config
        with tempfile.TemporaryDirectory() as td:
            files = self.inputs(td)
            cfg = Config(threads=2, strict_reproducibility=True)
            f, _ = self.make_real(td, files, config=cfg)
            f.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], parallel=2, score="setup_wns")
            self.assertEqual(f.allocation["a"]["at_once"], 1)
            self.assertEqual({a.threads for a in f.attempts}, {2})
            f2, made = self.make_real(td, files, resume=True, config=cfg)
            f2.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], parallel=4, score="setup_wns")
            self.assertEqual(made, [])  # parallel hints do not alter strict allocation
            f3, made = self.make_real(td, files, resume=True, config=cfg.replace(threads=4))
            f3.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], parallel=2, score="setup_wns")
            self.assertEqual(len(made), 2)
            self.assertEqual({a.threads for a in f3.attempts if a.status != "stale"}, {4})
            self.assertTrue(any("threads" in x for x in f3.input_changes))

    def test_strict_mode_refuses_unfingerprinted_graphs(self):
        from sipath.config import Config
        with tempfile.TemporaryDirectory() as td:
            files = self.inputs(td)
            f, _ = self.make_real(td, files)
            self.chain(f)
            path = os.path.join(td, "run", "graph.json")
            g = _read_json(path); g.pop("inputs")
            _write_json(path, g)
            with self.assertRaisesRegex(ValueError, "fresh workdir"):
                self.make_real(td, files, resume=True, config=Config(strict_reproducibility=True))

    def test_strict_resume_refuses_forks_with_an_actionable_error(self):
        from sipath.config import Config
        with tempfile.TemporaryDirectory() as td:
            files = self.inputs(td)
            cfg = Config(threads=2, strict_reproducibility=True)
            flow, _ = self.make_real(td, files, config=cfg)
            _, tip = self.chain(flow)
            forkdir = os.path.join(td, "fork")
            fork = flow.fork(tip.selected, forkdir)
            fork.close()
            with self.assertRaisesRegex(ValueError, "cannot resume forked graphs.*fresh workdir"):
                Flow(flow.design, flow.pdk, forkdir, demo.fake_factory(), validate_inputs=False,
                     config=cfg, resume=True)

    def test_resume_reruns_a_step_whose_variants_changed(self):
        with tempfile.TemporaryDirectory() as td:
            files = self.inputs(td)
            f, _ = self.make_real(td, files)
            self.chain(f)
            f2, made = self.make_real(td, files, resume=True)
            a2 = f2.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], score="setup_wns")  # reused
            b2 = f2.step("b", demo.fake_step(), parent=a2.selected, variants=[{"k": 5}], score="setup_wns")
            self.assertEqual(len(made), 1)
            self.assertEqual(f2.stale, [{"step": "b", "reason": "its variants or score changed"}])
            self.assertEqual(b2.selected.id, "b.1")
            with self.assertRaises(ValueError):  # asked again in the same session: an error, as before
                f2.step("a", demo.fake_step(), variants=[{"k": 9}], score="setup_wns")

    def test_resume_of_an_interrupted_sweep_checks_the_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            files = self.inputs(td)
            f, _ = self.make_real(td, files)
            f.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], score="setup_wns")
            path = os.path.join(td, "run", "graph.json")
            g = _read_json(path)
            g["steps"] = {}
            g["attempts"][0]["status"] = "ok"
            g["attempts"][1].update(status="running", checkpoint=None)
            _write_json(path, g)
            with open(files["x.v"], "a") as fh:
                fh.write("// edited\n")
            f2, made = self.make_real(td, files, resume=True)
            r = f2.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}], score="setup_wns")
            self.assertEqual(len(made), 2)  # the finished a.0 is not reused either
            self.assertEqual(sorted(x.id for x in r.attempts), ["a.1", "a.2"])
            self.assertEqual([s["step"] for s in f2.stale], ["a"])

    def test_resume_of_a_graph_without_fingerprints_reuses_with_a_warning(self):
        with tempfile.TemporaryDirectory() as td:
            files = self.inputs(td)
            f, _ = self.make_real(td, files)
            self.chain(f)
            path = os.path.join(td, "run", "graph.json")
            g = _read_json(path)
            g.pop("inputs")
            for s in g["steps"].values():
                s.pop("fingerprint")
            _write_json(path, g)
            with self.assertLogs("sipath", "WARNING") as logs:
                f2, made = self.make_real(td, files, resume=True)
            self.assertIn("without input fingerprints", " ".join(logs.output))
            self.chain(f2)
            self.assertEqual(made, [])

    def test_pdk_file_edits_change_the_run_identity(self):
        from pathlib import Path
        from sipath import fingerprint
        with tempfile.TemporaryDirectory() as td:
            d = Design("block", "block", "x.v", None, "macro")
            p = sky130hd("/container/platforms")
            paths = [Path(td, name) for name in ("audit.drc", "cells.lib", "rules.rcx")]
            p.signoff["drc_deck"], p.liberty, p.rcx_rules = map(str, paths)
            for path in paths:
                path.write_text("initial")
            original = fingerprint.inputs(d, p, allow_missing_sdc=True)
            for path in paths:
                with self.subTest(path=path.name):
                    path.write_text("updated")
                    changed = fingerprint.inputs(d, p, allow_missing_sdc=True)
                    self.assertNotEqual(original["digest"], changed["digest"])
                    self.assertIn(path.name + " changed", fingerprint.changes(original, changed))
                    path.write_text("initial")
                    self.assertEqual(original["digest"], fingerprint.inputs(d, p, allow_missing_sdc=True)["digest"])

    def test_technology_identity_ignores_folders_but_not_contents(self):
        """#625: the same PDK in another folder is the same technology. The run's digest still names the folder."""
        from pathlib import Path
        from sipath import fingerprint
        with tempfile.TemporaryDirectory() as td:
            def install(name, deck="rules"):
                root = Path(td, name)
                root.mkdir()
                p = sky130hd("/container/platforms")
                p.release = {"family": "sky130", "tree": str(root)}
                (root / "audit.drc").write_text(deck)
                (root / "cells.lib").write_text("cells")
                p.signoff["drc_deck"], p.liberty = str(root / "audit.drc"), str(root / "cells.lib")
                p.sram = {"ram": {"lef": str(root / "not_installed.lef")}}
                return p

            def run(p, version="1", **release):
                return fingerprint.inputs(Design("block", "block", "x.v", None, "macro"), p, None, {
                    "pdk_release": dict(p.release, version=version, **release)}, allow_missing_sdc=True)

            def technology(p, *args, **kw):
                return run(p, *args, **kw)["pdk"]["technology"]
            here, there = install("here"), install("there")
            self.assertEqual(technology(here), technology(there))
            self.assertEqual(technology(here), technology(here, locked="2", match=False))
            self.assertNotEqual(run(here)["digest"], run(there)["digest"])
            self.assertNotEqual(technology(here), technology(there, "2"))
            self.assertNotEqual(technology(here), technology(install("edited", deck="other rules")))
            there.tap_distance += 1
            self.assertNotEqual(technology(here), technology(there))
            included = Path(td, "layer.drc")
            included.write_text("m1")
            one = fingerprint.technology(here, decks=[str(included)])
            included.write_text("m2")
            self.assertNotEqual(one, fingerprint.technology(here, decks=[str(included)]))
            recorded = run(here)
            technology_id = recorded["pdk"].pop("technology")
            self.assertEqual(len(technology_id), 16)
            self.assertEqual(recorded.pop("digest"), fingerprint.digest(recorded))  # resume compares what it did

    def test_a_file_rewritten_without_a_stat_change_is_hashed_again(self):
        """Two quick same-size writes on a filesystem with coarse timestamps leave the stat unchanged: a file
        that changed within the racy window is not cached, so the second content is seen; a settled one is."""
        from sipath import fingerprint
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "new.py")
            real = os.stat
            for age_ns, cached in ((0, False), (10 * fingerprint._RACY_NS, True)):
                with self.subTest(age_ns=age_ns):
                    with open(path, "w") as fh:
                        fh.write("one\n")
                    st = real(path)
                    now = st.st_mtime_ns + age_ns
                    fake = types.SimpleNamespace(st_mode=st.st_mode, st_ino=st.st_ino, st_dev=st.st_dev,
                                                 st_size=st.st_size, st_mtime_ns=st.st_mtime_ns,
                                                 st_ctime_ns=st.st_mtime_ns)
                    with unittest.mock.patch.object(fingerprint.os, "stat", return_value=fake), \
                            unittest.mock.patch.object(fingerprint.time, "time_ns", return_value=now):
                        first = fingerprint.file_hash(path)
                        with open(path, "w") as fh:
                            fh.write("two\n")  # same size, and (patched) the same stat
                        second = fingerprint.file_hash(path)
                    self.assertEqual(first == second, cached)
                    fingerprint._FILES.clear()

    def test_code_identity_covers_shipped_data_but_not_tests_or_examples(self):
        """#100: an ABC recipe (or any data file the package ships) edited in place changes the code identity;
        the package's tests and examples do not."""
        from pathlib import Path
        from sipath import fingerprint
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for rel in ("fingerprint.py", "synth_recipes/area_map.abc", "harnesses/frame.gds", "tests/t.py",
                        "examples/rtl/top.v"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("one\n")

            def digest():
                fingerprint._CODE.clear()
                with unittest.mock.patch.object(fingerprint, "__file__", str(root / "fingerprint.py")):
                    return fingerprint.code_identity()["digest"]
            self.addCleanup(fingerprint._CODE.clear)
            first = digest()
            for rel, changes in (("tests/t.py", False), ("examples/rtl/top.v", False),
                                 ("synth_recipes/area_map.abc", True), ("harnesses/frame.gds", True)):
                with self.subTest(rel=rel):
                    before = digest()
                    (root / rel).write_text("two, longer\n")
                    self.assertEqual(digest() != before, changes)
            self.assertNotEqual(digest(), first)

    def test_an_edited_rule_a_deck_includes_changes_the_run_identity(self):
        """#95: what a KLayout deck pulls in (``# %include``, relative to the including file, transitively;
        ``require_relative``) is fingerprinted; a computed or environment-dependent input makes the deck
        opaque, and a resume then runs everything again."""
        from pathlib import Path
        from sipath import decks, fingerprint
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "rules" / "more").mkdir(parents=True)
            deck, metal1, nested, helper = (root / "audit.drc", root / "rules/metal1.drc",
                                            root / "rules/more/via.drc", root / "rules/helper.rb")
            deck.write_text('require "time"\nsource($input, $topcell)\n# %include rules/metal1.drc\n')
            metal1.write_text('require_relative "helper"\n# %include more/via.drc\nm1 = input(68, 20)\n')
            nested.write_text("v1 = input(68, 44)\n")
            helper.write_text("def rule; end\n")
            self.assertEqual(decks.dependencies(str(deck)),
                             (sorted(map(str, (metal1, nested, helper))), []))
            d = Design("block", "block", "x.v", None, "macro")
            p = sky130hd("/container/platforms")
            p.signoff["drc_deck"] = str(deck)
            original = fingerprint.inputs(d, p, allow_missing_sdc=True)
            self.assertEqual(original["deck_includes"], sorted(map(str, (metal1, nested, helper))))
            for path in (metal1, nested, helper):
                with self.subTest(path=path.name):
                    text = path.read_text()
                    path.write_text(text + "# edited\n")
                    changed = fingerprint.inputs(d, p, allow_missing_sdc=True)
                    self.assertNotEqual(original["digest"], changed["digest"])
                    self.assertIn(path.name + " changed", fingerprint.changes(original, changed))
                    path.write_text(text)
            self.assertEqual(fingerprint.inputs(d, p, allow_missing_sdc=True)["digest"], original["digest"])
            # #104: a DSL reader given a variable or expression reads a file the text does not name
            for text in ("ref = layout(golden_path)\n", 'ref = layout(File.join(dir, "g.gds"))\n',
                         'ref = layout("#{folder}/gold.gds")\n', "ref = layout golden_path\n",
                         "ref = layout($custom)\n", 'ref = layout($input + ".extra")\n'):
                with self.subTest(text=text):
                    deck.write_text(text)
                    self.assertEqual(decks.dependencies(str(deck))[1], [str(deck)])
                    deck.write_text("# sipath-input: golden.gds\n" + text)  # declared: fingerprinted instead
                    self.assertEqual(decks.dependencies(str(deck)), ([str(root / "golden.gds")], []))
            for text in ("src = source($input, $topcell)\n", 'x = layout(source.cell_obj).select("-a")\n'):
                deck.write_text(text)  # SiPath's own variables, and the checked layout's objects
                self.assertEqual(decks.dependencies(str(deck)), ([], []))
            for text in ("# %include $(rules)/metal1.drc\n", 'load "rules/x.rb"\n', 'require "./rules/x"\n',
                         'm = ENV["RULES"]\n', 'eval(File.read("x.rb"))\n', "name = 'x'\nrequire name\n"):
                with self.subTest(text=text):
                    deck.write_text(text)
                    self.assertEqual(decks.dependencies(str(deck))[1], [str(deck)])
                    self.assertEqual(fingerprint.inputs(d, p, allow_missing_sdc=True)["unverified_decks"], [str(deck)])

    def test_input_fingerprint_is_stable_across_processes(self):
        import subprocess
        import sys
        code = ("from sipath.examples import dp8; from sipath import fingerprint; from sipath.pdk import load; "
                "from sipath.config import Config; d = dp8.make_design(); p = load('sky130hd', platforms='/p'); "
                "d.resolve(p); print(fingerprint.inputs(d, p, Config(), {'kind': 'x'})['digest'])")
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        out = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=root).stdout.strip()
               for _ in range(2)}
        self.assertEqual(len(out), 1, out)
        self.assertEqual(len(out.pop()), 16)

    def test_resume_after_interruption_runs_only_unfinished(self):
        with tempfile.TemporaryDirectory() as td:
            f, _ = self.make(td)
            f.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}, {"k": 2}], score="setup_wns")
            # what a kill in the middle of the sweep leaves: a.0 finished, a.1 running, a.2 pending, no step entry
            g = _read_json(os.path.join(td, "graph.json"))
            g["steps"] = {}
            g["attempts"][0]["status"] = "ok"
            g["attempts"][1].update(status="running", checkpoint=None)
            g["attempts"][2].update(status="pending", checkpoint=None)
            _write_json(os.path.join(td, "graph.json"), g)
            first = g["attempts"][0]["started_at"]
            f2, made = self.make(td, resume=True)
            self.assertEqual([x.status for x in f2.attempts], ["ok", "interrupted", "interrupted"])
            r = f2.step("a", demo.fake_step(), variants=[{"k": 0}, {"k": 1}, {"k": 2}], score="setup_wns")
            self.assertEqual(len(made), 2)  # a.1 and a.2 only
            self.assertEqual(r.attempts[0].started_at, first)
            self.assertIs(r.selected, max(r.attempts, key=lambda x: x.metrics["wns"]))  # kept + new compete
            self.assertEqual(len(f2.attempts), 3)

    def test_selected_dir_is_never_reused(self):
        with tempfile.TemporaryDirectory() as td:
            f, _ = self.make(td)
            r = f.step("a", demo.fake_step(), score="setup_wns")
            sel = r.selected
            stray = Attempt(id="x.0", step="x", index=0, params={}, parent=None, dir=sel.dir)
            f.attempts.append(stray)
            f._run_attempt(stray, demo.fake_step())
            self.assertEqual(stray.status, "failed")
            self.assertIn("refusing to reuse", stray.error)
            self.assertTrue(os.path.isfile(sel.checkpoint))

    def test_cancel_kills_running_and_skips_pending(self):
        import threading
        with tempfile.TemporaryDirectory() as td:
            f, made = self.make(td, factory=KillableSession)
            threading.Timer(0.5, f.cancel).start()
            with self.assertRaises(StepCancelled):
                f.step("r", lambda ctx: ctx.session.run("block"), variants=[{"k": i} for i in range(4)], parallel=2)
            st = [a.status for a in f.attempts]
            self.assertEqual(st, ["cancelled"] * 4)
            self.assertEqual(len(made), 2)  # the two pending attempts never started a process
            self.assertTrue(all(s.dead.is_set() for s in made))
            self.assertTrue(all(a.checkpoint is None for a in f.attempts))
            f.reset_cancel()
            r = f.step("r", demo.fake_step(), score="setup_wns")  # a cancelled step can run again
            self.assertEqual(r.selected.status, "selected")

    def test_failed_attempt_forensics(self):
        from sipath.config import Config
        with tempfile.TemporaryDirectory() as td:
            f, _ = self.make(td, config=Config(debug_failed=True))
            with self.assertRaises(StepFailed):
                f.step("a", demo.fake_step(fail_if=lambda p: True))
            a = f.attempts[0]
            self.assertIsNone(a.checkpoint)
            self.assertTrue(a.debug_checkpoint and a.debug_checkpoint.endswith(".failed.odb"))
            self.assertIn(os.sep + "debug" + os.sep, a.debug_checkpoint)
            with self.assertRaises(ValueError):  # a failed attempt is never a parent
                f.step("b", demo.fake_step(), parent=a)
            g = _read_json(os.path.join(td, "graph.json"))
            self.assertEqual(g["attempts"][0]["debug_checkpoint"], a.debug_checkpoint)
            self.assertIn("phases", g["attempts"][0]["timing"])


class ConfigTests(unittest.TestCase):
    def test_sources_and_rules(self):
        from sipath.config import Config, ConfigError
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, "c.yaml")
        with open(p, "w") as fh:
            fh.write("threads: 4\nparallel_cap: 3\ncontainer_memory: 6g\n")
        old = {k: os.environ.pop(k, None) for k in ("SIPATH_THREADS", "SIPATH_CPUS", "SIPATH_CONFIG")}
        try:
            os.environ["SIPATH_CPUS"] = "2.5"
            c = Config.load(p, command_timeout=99)
        finally:
            os.environ.pop("SIPATH_CPUS", None)
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v
        self.assertEqual((c.threads, c.parallel_cap, c.container_memory, c.container_cpus, c.command_timeout),
                         (4, 3, "6g", 2.5, 99))
        self.assertEqual((c.cap(8), c.cap(2)), (3, 2))
        self.assertEqual(Config().cap(8), 8)
        with self.assertRaises(ConfigError):
            Config(image="openroad/orfs:latest", require_digest=True)
        Config(image="openroad/orfs@sha256:" + "0" * 64, require_digest=True)
        with self.assertRaises(ConfigError):
            Config().replace(bogus=1)
        from sipath.session import DockerRunner, NativeRunner
        cmd = DockerRunner("img@sha256:abc", threads=3, cpus=2, memory="4g").command("/tmp", "n")
        self.assertEqual(cmd[cmd.index("--cpus") + 1], "2")
        self.assertEqual(cmd[cmd.index("--memory") + 1], "4g")
        self.assertEqual(cmd[cmd.index("-threads") + 1], "3")
        self.assertIn("img@sha256:abc", cmd)
        self.assertEqual(NativeRunner("/bin/or", threads=5).command("/tmp", "n")[-1], "5")

    def test_runtime_choice(self):
        """auto takes the locked tools install-tools unpacked (no PATH needed), only when they are the configured
        image's; docker skips them; native never falls back to the image."""
        from sipath.config import Config, ConfigError
        from sipath.tools.openroad import session as sess
        with self.assertRaises(ConfigError):
            Config(runtime="podman")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        os.makedirs(os.path.join(d, "sipath-bin"))
        for name in ("openroad", "klayout"):
            with open(os.path.join(d, "sipath-bin", name), "w") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(os.path.join(d, "sipath-bin", name), 0o755)
        cfg = Config(tools_root=d)
        with open(os.path.join(d, ".sipath-image"), "w") as fh:  # install-tools' image: ORFS on Linux amd64
            fh.write(cfg.native_install_ref + "\n")
        saved = {k: os.environ.pop(k, None) for k in ("SIPATH_OPENROAD", "SIPATH_PLATFORMS")}
        path = os.environ["PATH"]
        os.environ["PATH"] = "/nonexistent"  # no openroad, no docker
        try:
            r = sess.find_openroad(cfg)
            self.assertEqual((r.kind, r.binary), ("native", os.path.join(d, "sipath-bin", "openroad")))
            self.assertEqual(r.platform_root(), os.path.join(d, "OpenROAD-flow-scripts", "flow", "platforms"))
            self.assertEqual(r.tool_command("/tmp", ["klayout", "-v"])[0], os.path.join(d, "sipath-bin", "klayout"))
            self.assertEqual(r.tool_command("/tmp", ["magic", "-v"])[0], "magic")  # not in the tree: PATH
            self.assertIsNone(sess.find_openroad(cfg.replace(runtime="docker")))
            with open(os.path.join(d, ".sipath-image"), "w") as fh:  # another image's tools are left alone
                fh.write("openroad/orfs@sha256:" + "1" * 64 + "\n")
            with self.assertLogs("sipath", "WARNING"):
                self.assertIsNone(sess.find_openroad(cfg.replace(runtime="native")))
        finally:
            os.environ["PATH"] = path
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_a_new_nested_workdir_is_mounted(self):
        """designfile.build creates the workdir before mounting it: Docker mounts only host paths that exist,
        so runs/mcp/<id> on a fresh checkout (no runs/mcp yet) was left out and the first OpenROAD step
        could not read the synthesized netlist."""
        from sipath import designfile
        from sipath.examples import dp8
        from sipath.session import DockerRunner
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        wd = os.path.join(d, "runs", "mcp", "x")
        r = DockerRunner("img@sha256:" + "0" * 64)
        r.mount(wd)
        self.assertEqual(r.mounts, [])  # what the runner alone does with a path whose parent is missing
        r.platform_root = lambda: None
        try:
            designfile.build(dp8.make_design(), wd, r)
        except Exception as e:  # build reads the PDK before it mounts
            self.skipTest(f"needs the sky130A PDK tree: {e}")
        self.assertTrue(any(wd == m or wd.startswith(m + os.sep) for m in r.mounts), r.mounts)

    def test_images_pinned_by_default(self):
        from unittest import mock
        from sipath import toolchain
        from sipath.config import Config, ConfigError
        env = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("SIPATH_")},
                              clear=True)  # the defaults, not this machine's or this CI job's settings
        env.start()
        self.addCleanup(env.stop)
        c = Config()
        self.assertTrue(c.require_digest)
        defaults = toolchain.runtime_defaults()
        self.assertEqual((c.image, c.magic_image), (defaults["image"], defaults["magic_image"]))
        self.assertTrue(toolchain.pinned(c.image) and toolchain.pinned(c.magic_image))
        with self.assertRaises(ConfigError):  # an unpinned image is refused by default
            Config(image="openroad/orfs:latest")
        with self.assertRaises(ConfigError):
            Config(magic_image="sipath/orfs-magic:8.3.685")
        old = os.environ.get("SIPATH_REQUIRE_DIGEST")
        os.environ["SIPATH_REQUIRE_DIGEST"] = "0"
        try:  # unless asked
            self.assertEqual(Config.load(image="openroad/orfs:latest").image, "openroad/orfs:latest")
        finally:
            os.environ.pop("SIPATH_REQUIRE_DIGEST")
            if old is not None:
                os.environ["SIPATH_REQUIRE_DIGEST"] = old
        for name, e in toolchain.lock()["images"].items():  # every locked image names its tools
            if name == "sipath" and not e["ref"]:  # recipe and tools locked, not published yet
                continue
            self.assertTrue(toolchain.pinned(e["ref"]), name)
            self.assertTrue(e["tools"], name)

    def test_generators_leave_current_inputs_alone(self):
        import time
        from sipath.examples import designs, ihp_add8
        files = [os.path.join(designs.INPUTS, f) for f in ("dp8_flat.v", "dp8_floorplan.def", "ihp_add8.v")]
        before = [os.path.getmtime(f) for f in files]
        time.sleep(0.05)
        designs.write_dp8()
        ihp_add8.write_inputs()
        self.assertEqual([os.path.getmtime(f) for f in files], before)
        with tempfile.TemporaryDirectory() as td:  # a new place still gets every file
            out = designs.write_dp8(td)
            self.assertTrue(all(os.path.isfile(out[k]) for k in ("netlist", "floorplan_def", "sdc")))

    def test_package_metadata(self):
        try:
            import tomllib
        except ImportError:  # Python 3.10 (tomllib is 3.11+); the newer CI jobs check this
            self.skipTest("tomllib needs Python 3.11")
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        with open(os.path.join(root, "pyproject.toml"), "rb") as fh:
            meta = tomllib.load(fh)
        import sipath
        self.assertEqual(meta["project"]["version"], sipath.__version__)
        self.assertEqual(meta["project"]["scripts"]["sipath"], "sipath.__main__:cli")
        data = meta["tool"]["setuptools"]["package-data"]["sipath"]
        for needed in ("toolchain.json", "synth_recipes/*", "pdks/**/*", "examples/**/*", "templates/**/*",
                       "harnesses/**/*"):
            self.assertIn(needed, data)

    def test_flow_caps_parallel(self):
        from sipath.config import Config
        with tempfile.TemporaryDirectory() as td:
            d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
            f = Flow(d, sky130hd("/p"), td, demo.fake_factory(), validate_inputs=False,
                     config=Config(parallel_cap=2))
            conc = demo.Concurrency()
            f.step("a", demo.fake_step(conc, delay=0.1), variants=[{"k": i} for i in range(5)], parallel=5,
                   score="setup_wns")
            self.assertEqual(conc.peak, 2)
            g = _read_json(os.path.join(td, "graph.json"))
            self.assertEqual(g["config"]["parallel_cap"], 2)


class PlatformCopy(unittest.TestCase):
    """#226: with the docker runner, the files of a PDK description on the image's platform tree exist only in
    the image, so sipath's own reads (synthesis, lint, a plugin's cell model) failed on the host. The runner
    copies the directories the description names out of the image once and mounts the copy."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _fake_docker(self):
        """A ``docker`` that answers ``run ... tar -C <root> -chf - <name>`` from a local tree."""
        from unittest import mock
        tree = os.path.join(self.tmp, "image-platforms")
        os.makedirs(os.path.join(tree, "sky130hd", "lib"))
        os.makedirs(os.path.join(tree, "sky130hs"))
        with open(os.path.join(tree, "sky130hd", "lib", "a.lib"), "w") as f:
            f.write("library (a) {}\n")
        with open(os.path.join(tree, "sky130hs", "rcx.rules"), "w") as f:
            f.write("rules\n")
        os.symlink("../sky130hs/rcx.rules", os.path.join(tree, "sky130hd", "rcx.rules"))  # as in the image
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        calls = os.path.join(self.tmp, "calls")
        with open(os.path.join(bindir, "docker"), "w") as f:
            f.write(f'#!/bin/sh\necho "$@" >> {calls}\nfor a; do last=$a; done\n'
                    f'exec tar -C {tree} -chf - "$last"\n')
        os.chmod(os.path.join(bindir, "docker"), 0o755)
        cache = os.path.join(self.tmp, "cache")
        for p in (mock.patch.dict(os.environ, {"PATH": bindir + os.pathsep + os.environ["PATH"],
                                               "SIPATH_PLATFORM_CACHE": cache}),
                  mock.patch("sipath.tools.openroad.session.DockerRunner.image_id",
                             return_value={"id": "sha256:0123456789abcdef0123", "digest": None})):
            p.start()
            self.addCleanup(p.stop)
        return cache, calls

    def test_docker_runner_copies_each_directory_once_and_mounts_it(self):
        from sipath.tools.openroad.session import DockerRunner
        cache, calls = self._fake_docker()
        r = DockerRunner("img@sha256:" + "0" * 64)
        root = r.host_platforms(["sky130hd"])
        self.assertEqual(root, os.path.join(cache, "0123456789abcdef"))
        with open(os.path.join(root, "sky130hd", "lib", "a.lib")) as f:
            self.assertIn("library", f.read())
        link = os.path.join(root, "sky130hd", "rcx.rules")  # a link out of the directory: copied as its target
        self.assertFalse(os.path.islink(link))
        with open(link) as f:
            self.assertEqual(f.read(), "rules\n")
        self.assertIn(root, r.mounts)
        self.assertEqual(sorted(os.listdir(root)), ["sky130hd"])  # no temporary directory left
        self.assertEqual(r.host_platforms(["sky130hd"]), root)
        with open(calls) as f:
            self.assertEqual(len(f.read().splitlines()), 1)  # the second call found the copy

    def test_a_directory_the_image_lacks_is_an_error(self):
        from sipath.tools.openroad.session import DockerRunner
        cache, _ = self._fake_docker()
        r = DockerRunner("img@sha256:" + "0" * 64)
        with self.assertRaisesRegex(RuntimeError, "could not copy .*/nothere"):
            r.host_platforms(["nothere"])
        self.assertEqual(os.listdir(os.path.join(cache, "0123456789abcdef")), [])
        with self.assertRaisesRegex(ValueError, "not platform directory names"):
            r.host_platforms(["../etc"])

    def test_pdk_load_takes_the_host_copy_of_the_directories_it_names(self):
        seen = []

        class Runner:
            def platform_root(self):
                return "/OpenROAD-flow-scripts/flow/platforms"

            def host_platforms(self, names):
                seen.append(names)
                return "/host/copy"
        pdk = load_pdk("ihp-sg13g2-orfs", Runner())
        self.assertEqual(seen, [["ihp-sg13g2"]])
        self.assertEqual(pdk.liberty, "/host/copy/ihp-sg13g2/lib/sg13g2_stdcell_typ_1p20V_25C.lib")
        self.assertTrue(all(c.liberty.startswith("/host/copy/") for c in pdk.corners))
        pdk = load_pdk("ihp-sg13g2-orfs", Runner(), platforms="/mine")  # an explicit tree: no copy
        self.assertEqual((len(seen), pdk.liberty.split("/ihp-sg13g2/")[0]), (1, "/mine"))

        class Native:
            def platform_root(self):
                return "/native/platforms"
        self.assertTrue(load_pdk("ihp-sg13g2-orfs", Native()).liberty.startswith("/native/platforms/"))


class McpDesignFlow(unittest.TestCase):
    """#781: a run opened over MCP uses the flow: settings of its design file, on stand-in steps."""

    FLOW = """name: fake
top: fake
mode: macro
pdk: sky130A
netlist: x.v
sdc: x.sdc
die: [0, 0, 100, 100]
flow:
- step: floorplan
- {step: physical, variants: [{threads: 3}]}
- {step: place, variants: [{density: 0.5}, {density: 0.75, timing_driven: false}], score: setup_wns, parallel: 2,
   adapt: {rounds: 1, max_blockages: 3}}
- {step: cts_tight, fn: cts, variants: [{distance_between_buffers: 50.0}]}
- {step: route_repair, variants: [{drv_passes: 2}]}
"""

    @contextlib.contextmanager
    def design_file(self, text=None):
        """A design file whose steps are stand-ins that measure their own parameters, runnable by both front ends."""
        from unittest import mock
        from sipath import designfile, mcp_server, registry, steps

        def step(name, needs):
            def fn(ctx):
                ctx.session.responses["::flow_metrics"] = demo.fake_metrics(ctx.params)
                ctx.metrics.update(wns=float(ctx.params.get("density") or 0), drv_slew=0,
                                   heatmap_placement_hot_share=0.5, grt_overflow=0)
                if name == "route_repair" and ctx.parent.step != "route_repair":
                    ctx.metrics.update(drv_slew=4)  # the first pass leaves violations, so another one follows
                    ctx.outputs["post_route_repair"] = {"rounds": [{"resized_or_added": 1}]}
            fn.requires, fn.provides, fn.declared_as = needs, {name}, name
            return fn

        def propose(flow, selected, options):
            denser = round((selected.params.get("density") or 0.5) + 0.05, 2)
            return [({"density": denser, "timing_driven": False}, f"at most {options.get('max_blockages')}")]
        propose.options = {"max_blockages": 9}
        names = ["floorplan", "physical", "place", "cts", "route_repair"]
        fakes = {n: step(n, set(names[:i][-1:])) for i, n in enumerate(names)}
        runner = types.SimpleNamespace(kind="fake", version=lambda: "0", isolates=True)

        def build(d, workdir, runner, config=None, resume=False, explore=False):
            return Flow(d, sky130hd("/p"), workdir, demo.fake_factory(), validate_inputs=False, resume=resume,
                        config=config, runner=None)
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(steps.STEPS, fakes), \
                mock.patch.dict(registry.ADAPTERS, place=propose), mock.patch.object(designfile, "build", build), \
                mock.patch.object(mcp_server, "find_openroad", return_value=runner):
            for n, body in (("x.v", ""), ("x.sdc", ""), ("fake.yaml", text or self.FLOW)):
                with open(os.path.join(td, n), "w") as f:
                    f.write(body)
            self.notes = []
            s = mcp_server.Server(emit=self.notes.append)
            try:
                yield s, os.path.join(td, "fake.yaml"), td, runner
            finally:
                for r in s.runs.values():
                    r["flow"].close()

    @staticmethod
    def walk(s, run, **given):
        """The steps the server listed, each from the one before with nothing but its name (and ``given``)."""
        parent, replies = None, {}
        for item in run["flow"]:
            n = item["step"]
            replies[n] = s.run_step(run["run_id"], n, parent=parent, **given.get(n, {}))
            parent = replies[n]["selected"]
        return replies

    @staticmethod
    def attempts(flow):
        return [(a.id, a.params, a.parent.id if a.parent else None, a.status, a.score, a.adapt_reason) for a in flow.attempts]

    def test_a_design_file_runs_the_same_from_the_command_line_and_over_mcp(self):
        """#781: open_run dropped the file's flow: every step ran with its defaults."""
        from sipath import designfile
        with self.design_file() as (s, path, td, runner):
            cli = designfile.run(path, os.path.join(td, "cli"), runner)
            self.addCleanup(cli.close)
            run = s.open_run(path, workdir=os.path.join(td, "mcp"))
            self.assertEqual([x["step"] for x in run["flow"]], ["floorplan", "physical", "place", "cts_tight", "route_repair"])
            self.assertEqual(run["flow"][2], {"step": "place", "score": "setup_wns", "parallel": 2,
                                              "variants": [{"density": 0.5}, {"density": 0.75, "timing_driven": False}],
                                              "adapt": {"rounds": 1, "max_blockages": 3}})
            self.assertEqual((run["flow"][3]["fn"], "not_applied" in run), ("cts", False))
            s._req.id, s._req.progress_token = 1, "t"
            replies = self.walk(s, run)
            sent = [n["params"] for n in self.notes if n["method"] == "notifications/progress"]
            self.assertTrue(sent and all(p["progress"] <= p["total"] for p in sent), sent)  # also in a further pass
            mcp = s.runs[run["run_id"]]["flow"]
            self.assertEqual(self.attempts(mcp), self.attempts(cli))
            self.assertEqual({k: (v.score_name, v.variants, v.selected.id) for k, v in mcp.steps.items()},
                             {k: (v.score_name, v.variants, v.selected.id) for k, v in cli.steps.items()})
            self.assertEqual(mcp.head.id, cli.head.id)
            # the file's settings are really in there, not the same defaults twice
            self.assertEqual([a.params for a in mcp.attempts if a.step == "place"],
                             [{"density": 0.5}, {"density": 0.75, "timing_driven": False}, {"density": 0.8, "timing_driven": False}])
            self.assertEqual(replies["place"]["attempts"][-1]["adapt_reason"], "at most 3")
            self.assertEqual((replies["route_repair"]["selected"], replies["route_repair"]["passes"]),
                             ("route_repair_2.0", ["route_repair", "route_repair_2"]))
            self.assertEqual([a["id"] for a in replies["route_repair"]["attempts"]], ["route_repair.0", "route_repair_2.0"])

    def test_what_the_caller_gives_replaces_that_setting_alone(self):
        with self.design_file() as (s, path, td, _):
            def place(n, **given):
                run = s.open_run(path, workdir=os.path.join(td, n))
                self.walk(s, {**run, "flow": run["flow"][:3]}, place=given)
                step = s.runs[run["run_id"]]["flow"].steps["place"]
                return step.score_name, [a.params for a in step.attempts][:-1]  # the last is the adaptive round's
            both = [{"density": 0.5}, {"density": 0.75, "timing_driven": False}]
            self.assertEqual(place("a", score="auto"), ("auto", both))
            self.assertEqual(place("b", variants=[{"density": 0.6}]), ("setup_wns", [{"density": 0.6}]))
            self.assertEqual(place("c", variants=[{}]), ("setup_wns", [{}]))  # the step's defaults

    def test_a_step_the_file_names_itself_is_found_and_its_function_warns(self):
        from sipath.mcp_server import ToolError
        with self.design_file() as (s, path, td, _):
            run = s.open_run(path, workdir=os.path.join(td, "r"))
            self.walk(s, {**run, "flow": run["flow"][:3]})
            reply = s.run_step(run["run_id"], "cts", parent=s.runs[run["run_id"]]["flow"].head.id)
            self.assertIn("runs cts as cts_tight", reply["warnings"][0])
            self.assertEqual(reply["attempts"][0]["params"], {})
            with self.assertRaisesRegex(ToolError, "unknown step 'nope'; known: .*'cts_tight'"):
                s.run_step(run["run_id"], "nope")

    def test_a_resume_keeps_the_rounds_an_agent_asked_for(self):
        """Beyond the file's own round, and where the file has none."""
        scored, plain = self.FLOW.replace("score: setup_wns, ", ""), self.FLOW.replace(
            "\n   adapt: {rounds: 1, max_blockages: 3}}", "}")
        for text, own, score, most in ((scored, 1, "hotspots_then_wns", 3), (plain, 0, "setup_wns", 9)):
            with self.subTest(own=own), self.design_file(text) as (s, path, td, _):
                run = s.open_run(path, workdir=os.path.join(td, "r"))
                rid, first = run["run_id"], {**run, "flow": run["flow"][:3]}
                self.walk(s, first)
                place = s.runs[rid]["flow"].steps["place"]
                self.assertEqual((place.score_name, len(place.rounds)), (score, own))
                s.adapt_step(rid, "place", rounds=1, **({} if own else {"options": {"max_blockages": 9}}))
                flow = s.runs[rid]["flow"]
                self.assertEqual([len(r.get("attempts", [])) for r in flow.steps["place"].rounds], [1] * (own + 1))
                self.assertEqual(flow.attempts[-1].adapt_reason, f"at most {most}")  # the file's options, or the call's
                before, rounds = self.attempts(flow), flow.steps["place"].rounds
                s.close_run(rid)
                again = s.open_run(path, workdir=os.path.join(td, "r"), resume=True)
                replies = self.walk(s, {**again, "flow": again["flow"][:3]})
                flow = s.runs[again["run_id"]]["flow"]
                self.assertTrue(replies["place"]["recorded"])
                self.assertEqual((self.attempts(flow), flow.steps["place"].rounds), (before, rounds))

    def test_a_fork_keeps_the_files_settings(self):
        with self.design_file() as (s, path, td, _):
            run = s.open_run(path, workdir=os.path.join(td, "r"))
            self.walk(s, {**run, "flow": run["flow"][:3]})
            rid = run["run_id"]
            fork = s.fork_run(rid, "place.0", workdir=os.path.join(td, "fork"))
            reply = s.run_step(fork["run_id"], "cts_tight", parent="place.0")
            self.assertEqual(reply["attempts"][0]["params"], {"distance_between_buffers": 50.0})

    def test_open_run_names_the_search_it_leaves_to_the_caller_and_refuses_a_wrong_flow(self):
        from sipath.mcp_server import ToolError
        search = self.FLOW.replace("adapt: {rounds: 1, max_blockages: 3}}",
                                   "keep: 2, decide_at: route_repair, decide_score: setup_wns}")
        with self.design_file(search) as (s, path, td, _):
            run = s.open_run(path, workdir=os.path.join(td, "r"))
            left, = run["not_applied"]
            self.assertEqual((left["step"], left["settings"]),
                             ("place", {"keep": 2, "decide_at": "route_repair", "decide_score": "setup_wns"}))
            self.assertNotIn("keep", run["flow"][2])
            self.assertEqual(run["flow"][2]["score"], "setup_wns")
        for wrong, said in (("{density: 0.5}", "{densty: 0.5}"), ("fn: cts", "fn: ctss")):
            with self.design_file(self.FLOW.replace(wrong, said)) as (s, path, td, _):
                with self.assertRaisesRegex(ToolError, "unknown parameter.*densty|unknown step 'cts_tight'"):
                    s.open_run(path, workdir=os.path.join(td, "r"))
                self.assertFalse(os.path.exists(os.path.join(td, "r")))  # refused before a workdir is made
                self.assertEqual(s.runs, {})

    def test_an_exploring_run_takes_the_first_cut_of_the_file(self):
        text = self.FLOW.replace("- {step: route_repair",
                                 "- {step: route_digital, variants: [{antenna_repair: true}]}\n- {step: route_repair")
        with self.design_file(text) as (s, path, td, _):
            run = s.open_run(path, workdir=os.path.join(td, "r"), explore=True)
            names = [x["step"] for x in run["flow"]]
            self.assertNotIn("route_repair", names)
            route = next(x for x in run["flow"] if x["step"] == "route_digital")
            self.assertEqual(route["variants"], [{"antenna_repair": True, "detailed": False}])
            items = s.runs[run["run_id"]]["items"]
            self.assertEqual(items["route_repair"][2]["variants"], [{"drv_passes": 2}])  # still the file's, if asked for


class McpJobs(unittest.TestCase):
    """6.2/6.3 job machinery and argument errors, on stand-in sessions (no OpenROAD)."""

    def server(self, td, factory=None):
        from sipath import mcp_server
        d = Design("fake", "fake", "x.v", "x.sdc", "macro", floorplan_def="x.def")
        f = Flow(d, sky130hd("/p"), td, factory or demo.fake_factory(), validate_inputs=False)
        notes = []
        s = mcp_server.Server(emit=notes.append)
        s.runs["r1"] = {"flow": f, "design": "fake", "job": None}
        return s, f, notes

    def test_argument_errors_are_tool_errors(self):
        from sipath.mcp_server import ToolError
        with tempfile.TemporaryDirectory() as td:
            s, f, _ = self.server(td)
            for args in ({"step": "floorplan", "score": "nope"}, {"step": "place", "variants": [{"densty": 1}]},
                         {"step": "floorplan", "parallel": 0}, {"step": "bogus"}, {"step": "place"},
                         {"step": "place", "parent": "x.9"}):
                with self.assertRaises(ToolError, msg=args):
                    s.run_step("r1", **args)
            with self.assertRaisesRegex(ToolError, "cts needs"):
                s.run_step("r1", step="cts")
            for ops in ([], [{"op": "resize", "inst": "u1"}], [{"op": "delete"}]):
                f.attempts.append(Attempt("p.0", "p", 0, {}, None, td, status="selected"))
                with self.assertRaises(ToolError):
                    s.run_eco("r1", "p.0", ops)
            with self.assertRaises(ToolError):
                s.job_status("job-none")

    def test_explore_override_is_visible_on_foreground_and_background_steps(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from sipath import designfile, mcp_server
        from sipath.pdk import Corner
        with tempfile.TemporaryDirectory() as td:
            server, flow, _ = self.server(td)
            self.addCleanup(flow.close)
            flow.root_capabilities.update({"floorplan", "power_grid", "macros_placed"})
            flow.pdk.corners = [Corner(n, n+".lib", n+".rules") for n in ("tt", "ss")]
            normal = flow.pdk
            flow.pdk = normal.for_exploration()
            choice = dict(analysis_corners=["ss"])
            result = SimpleNamespace(selected=SimpleNamespace(id="place.0"), attempts=[], score_name="ok")
            with patch.object(flow, "step", return_value=result):
                self.assertNotIn("warnings", server.run_step("r1", "place"))
                with self.assertLogs("sipath", "WARNING") as log:
                    reply = server.run_step("r1", "place", variants=[choice, choice])
                    self.assertEqual(reply["warnings"], [designfile.EXPLORE_VIEWS])
                    flow.design.step_defaults = {"place": choice}
                    job = server.run_step("r1", "place", background=True)
                    self.assertEqual(job["warnings"], reply["warnings"])
                    server.jobs[job["job_id"]]["thread"].join(5)
                    self.assertEqual(server.job_status(job["job_id"])["result"]["warnings"], reply["warnings"])
                self.assertEqual(sum(designfile.EXPLORE_VIEWS in m for m in log.output), 2)
                with self.assertRaisesRegex(mcp_server.ToolError, "analysis_corners"):
                    server.run_step("r1", "place", variants=[dict(analysis_corners=["typo"])])
                flow.pdk = normal
                self.assertNotIn("warnings", server.run_step("r1", "place"))

    def test_background_job_progress_and_cancel(self):
        import time as _t
        from unittest import mock
        from sipath import mcp_server
        with tempfile.TemporaryDirectory() as td:
            s, f, notes = self.server(td, factory=KillableSession)
            with mock.patch.dict(mcp_server.STEPS, {"floorplan": lambda ctx: ctx.session.run("block")}):
                s._req.id, s._req.progress_token = 7, "tok"
                j = s.run_step("r1", "floorplan", variants=[{}, {}], parallel=2, background=True)
                for _ in range(100):
                    if sum(e["event"] == "start" for e in s.jobs[j["job_id"]]["events"]) == 2:
                        break
                    _t.sleep(0.05)
                with self.assertRaises(mcp_server.ToolError):  # one job per run at a time
                    s.run_step("r1", "floorplan")
                out = s.cancel_job(j["job_id"])
            self.assertEqual(out["status"], "cancelled")
            self.assertEqual([a.status for a in f.attempts], ["cancelled", "cancelled"])
            prog = [n for n in notes if n["method"] == "notifications/progress"]
            self.assertTrue(prog and all(n["params"]["progressToken"] == "tok" for n in prog))
            self.assertEqual(prog[-1]["params"]["progress"], 2)
            self.assertFalse(f.cancelled)  # reset after the job
            s._req.progress_token = None
            with mock.patch.dict(mcp_server.STEPS, {"floorplan": demo.fake_step()}):
                r = s.run_step("r1", "floorplan")  # and the step can run again
            self.assertEqual(r["selected"], "floorplan.0")

    def test_resources(self):
        with tempfile.TemporaryDirectory() as td:
            s, f, _ = self.server(td)

            def step(ctx):
                for k, body in (("x.def", "DESIGN x ;"), ("x.spef", "*SPEF"), ("t.rpt", "slack")):
                    with open(ctx.path(k), "w") as fh:
                        fh.write(body)
                ctx.outputs.update(def_=ctx.path("x.def"), spef=ctx.path("x.spef"),
                                   reports={"timing": ctx.path("t.rpt")})
                ctx.session.responses["::flow_metrics"] = demo.fake_metrics({})
            f.step("extract", step)
            uris = {r["uri"] for r in s.resources_list()["resources"]}
            self.assertEqual(uris, {"flow://r1/graph.json", "flow://r1/extract.0/def", "flow://r1/extract.0/spef",
                                    "flow://r1/extract.0/report/timing"})
            self.assertEqual(s.resources_read("flow://r1/extract.0/def")["contents"][0]["text"], "DESIGN x ;")
            from sipath.mcp_server import ToolError
            with self.assertRaises(ToolError):
                s.resources_read("flow://r1/nope")


class McpProtocol(unittest.TestCase):
    def test_handshake_tools_and_errors(self):
        c = McpClient()
        self.addCleanup(c.close)
        init = c.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "0"}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", init["result"]["capabilities"])
        c.rpc("notifications/initialized", notify=True)
        names = {t["name"] for t in c.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(names, {"list_designs", "list_scores", "describe_step", "open_run", "run_step", "run_eco", "list_attempts",
                                 "get_outputs", "query_checkpoint", "query_heatmap", "adapt_step", "draw_checkpoint", "render_checkpoint",
                                 "job_status", "cancel_job", "list_jobs", "fork_run", "start_tuning", "tuning_results", "close_run",
                                 "diagnose_tuning", "propose_refinement"})
        self.assertIn("resources", init["result"]["capabilities"])
        self.assertEqual(c.rpc("resources/list")["result"], {"resources": []})
        err, out, _ = c.call("list_designs")
        self.assertFalse(err)
        self.assertEqual(set(out["designs"]), {"dp8", "dp8_hs", "mcu8", "ihp_add8", "gcd8", "gcd8_sv",
                                             "openframe_gcd8", "gcd8_pair", "sram2", "sram8", "gcd8_explore",
                                         "gcd8_independent",
                                             "openframe_gcd8_route_search", "openframe_gcd8_sealed",
                                             "gcd8_macro_route_search",
                                             "uart_fifo", "openframe_uart", "clkmix", "two_rail"})
        self.assertTrue(c.call("run_step", run_id="nope", step="floorplan")[0])
        self.assertTrue(c.call("no_such_tool")[0])
        self.assertEqual(c.rpc("no/such/method")["error"]["code"], -32601)
        self.assertEqual(c.rpc(None, raw="{not json")["error"]["code"], -32700)
        self.assertEqual(c.rpc("ping")["result"], {})



class Limits(unittest.TestCase):
    """P1.3: a run's results against its regression limits."""

    def run_dir(self, td, signoff=True, wns=1.0):
        from sipath.fingerprint import file_hash
        so = os.path.join(td, "signoff.json")
        _write_json(so, {"pass": True, "drc": {"count": 0}, "lvs": {"match": True},
                         "timing": {"corners": {"tt": {"wns": wns, "whs": 0.2}, "ss": {"wns": wns - 0.5, "whs": 0.3}}}})
        atts = [{"id": "place.0", "step": "place", "status": "selected", "started_at": 100.0, "finished_at": 110.0,
                 "parent": None, "metrics": {"wns": 3.0, "insts": 500, "wirelength_um": None}},
                {"id": "route.0", "step": "route", "status": "selected", "started_at": 110.0, "finished_at": 140.0,
                 "parent": "place.0", "metrics": {"wns": 2.0, "drc": 0, "wirelength_um": 3000, "insts": 520, "logic_insts": 300}},
                {"id": "eco.0", "step": "eco", "status": "failed", "started_at": 200.0, "finished_at": 300.0,
                 "parent": "signoff.0" if signoff else "route.0"}]
        steps = {"place": {"selected": "place.0"}, "route": {"selected": "route.0"}}
        if signoff:
            atts.append({"id": "signoff.0", "step": "signoff", "status": "selected", "started_at": 140.0,
                         "finished_at": 160.0, "parent": "route.0", "metrics": {}, "outputs": {"signoff": so},
                         "artifacts": {so: file_hash(so)}})
            steps["signoff"] = {"selected": "signoff.0"}
        steps["eco"] = {"selected": None}
        _write_json(os.path.join(td, "graph.json"), {"attempts": atts, "steps": steps})
        return td

    def test_signoff_limits_and_suggestions_require_original_report(self):
        from sipath import limits
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as other:
            self.run_dir(td, wns=3.5)
            self.run_dir(other, wns=6.0)
            so = os.path.join(td, "signoff.json")
            entry = {"min_wns_ns": 4, "signoff_pass": True}
            self.assertIn("below", limits.check(td, entry)[0])
            self.assertFalse(limits.check(other, entry))
            shutil.copyfile(os.path.join(other, "signoff.json"), so)
            self.assertIn("changed", limits.check(td, entry)[0])
            with self.assertRaisesRegex(ValueError, "changed"):
                limits.suggest(td)
            self.assertEqual(limits.check(td, {"until": "route", "max_drc": 0}), [])
            os.unlink(so)
            self.assertIn("cannot read", limits.check(td, entry)[0])
            graph = os.path.join(td, "graph.json")
            g = _read_json(graph)
            g["attempts"][-1].pop("artifacts")
            _write_json(graph, g)
            self.assertIn("no recorded digest", limits.check(td, entry)[0])

    def test_metrics_and_check(self):
        from sipath import limits
        with tempfile.TemporaryDirectory() as td:
            self.run_dir(td)
            m = limits.run_metrics(td)  # up to signoff: later (failed) steps are not counted
            self.assertEqual((m["wns_ns"], m["whs_ns"], m["drc"], m["lvs_match"], m["signoff_pass"]),
                             (0.5, 0.2, 0, True, True))
            self.assertEqual((m["wirelength_um"], m["insts"], m["logic_insts"], m["runtime_s"]), (3000, 520, 300, 60.0))
            ok = {"min_wns_ns": 0.25, "max_drc": 0, "max_wirelength_um": 3300, "max_runtime_s": 120,
                  "signoff_pass": True}
            self.assertEqual(limits.check(td, ok), [])
            bad = limits.check(td, {"min_wns_ns": 1.0, "max_wirelength_um": 2000, "lvs_match": False,
                                    "max_antenna": 0})
            self.assertEqual(len(bad), 4, bad)
            self.assertTrue(any("antenna: no value" in b for b in bad))  # a missing result is a violation
            self.assertEqual(limits.check(td, {"until": "nothing", "max_drc": 0}), ["step nothing did not run"])
            with unittest.mock.patch.dict(os.environ, {"SIPATH_LIMITS_IGNORE": "max_runtime_s, lvs_match"}):
                self.assertEqual(limits.check(td, {"max_runtime_s": 1, "lvs_match": False, "max_drc": 0}), [])
                self.assertEqual(len(limits.check(td, {"max_runtime_s": 1, "max_drc": -1})), 1)  # others still count

    def test_docker_runs_as_the_user_on_linux(self):
        from sipath.session import DockerRunner
        r = DockerRunner.__new__(DockerRunner)
        with unittest.mock.patch("sys.platform", "linux"), unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SIPATH_DOCKER_AS_ROOT", None)
            self.assertEqual(r.identity()[:2], ["--user", f"{os.getuid()}:{os.getgid()}"])
            os.environ["SIPATH_DOCKER_AS_ROOT"] = "1"
            self.assertEqual(r.identity(), [])
        with unittest.mock.patch("sys.platform", "darwin"):
            self.assertEqual(r.identity(), [])  # Docker Desktop maps ownership itself

    def test_without_signoff_and_suggest(self):
        from sipath import limits
        with tempfile.TemporaryDirectory() as td:
            self.run_dir(td, signoff=False)
            m = limits.run_metrics(td, "route")
            self.assertEqual((m["wns_ns"], m["drc"], m["runtime_s"]), (2.0, 0, 40.0))
            self.assertNotIn("lvs_match", m)
            e = limits.suggest(td, "route")
            self.assertEqual(e, {"until": "route", "min_wns_ns": 1.5, "max_drc": 0, "max_wirelength_um": 3300,
                                 "max_logic_insts": 330, "max_runtime_s": 110})  # fill and decap cells left out
            self.assertEqual(limits.check(td, e), [])

    def test_limits_file_names_the_live_designs(self):
        from sipath import limits
        lim = limits.load()
        self.assertEqual(sorted(lim), ["clkmix", "dp8", "dp8_hs", "gcd8", "ihp_add8", "mcu8",
                                       "openframe_uart", "uart_fifo"])
        for d, e in lim.items():
            self.assertIn("max_drc", e, d)
            self.assertIn("max_runtime_s", e, d)


class FullDeviceLvs(unittest.TestCase):
    """P0.4: schematics prepared for the PDK's full-device LVS deck."""

    def test_required_schematic_hierarchy(self):
        from sipath import lvs_full as lf
        adc = (".subckt ADC a b\n Xlogic a b control\n.ends\n"
               ".subckt control a b\n Xdecode a b / decoder3to8\n+ gain=2\n.ends\n.end\n")
        decoder = ".subckt DECODER3TO8 a b\nXstage a b buffer\n.ends\n"
        buffer = ".subckt buffer a b\nM1 b a 0 0 nfet_01v8 W=0.5 L=0.15\n.ends\n"
        _, info = lf.prepare([adc], top="ADC")
        self.assertEqual(lf.incomplete(info)["status"], "incomplete_reference")
        self.assertIn("missing subcircuit decoder3to8 at ADC/Xlogic/Xdecode", lf.incomplete(info)["reason"])
        _, info = lf.prepare([adc, ".subckt decoder3to8 a b\n* stub\n.ends\n"], top="ADC")
        self.assertEqual(info["unresolved"][0]["problem"], "empty")
        text, info = lf.prepare([adc], top="ADC", libs=[decoder, buffer], device_prefix="sky130_fd_pr__")
        self.assertIsNone(lf.incomplete(info))
        self.assertEqual(info["from_libs"], ["DECODER3TO8", "buffer"])
        self.assertIn("sky130_fd_pr__nfet_01v8", text)
        self.assertTrue(text.strip().endswith(".end"))
        for bad, why in ((decoder.replace("Xstage a b buffer", "Xstage a b ADC"), "recursive"),
                         (decoder.replace("a b buffer", "a buffer"), "port count differs")):
            _, info = lf.prepare([adc], top="ADC", libs=[bad, buffer])
            self.assertEqual(info["unresolved"][0]["problem"], why)
        _, info = lf.prepare([buffer, adc], top="buffer")
        self.assertFalse(info["unresolved"])

    def test_devices_of_the_deck_are_not_missing_subcircuits(self):
        from sipath import lvs_full as lf
        for device in ("photodiode", "fuse_m2", "rf_ind_03_90", "esd_nfet_g5v0d10v5", "special_nfet_01v8",
                       "rf_nfet_01v8_aM02W1p65L0p15", "res_high_po_0p35", "cap_mim_m3_1", "pnp_05v5_W3p40L3p40"):
            text = f".subckt cell a b\nX1 a b sky130_fd_pr__{device} m=1\n.ends\n"
            _, info = lf.prepare([text], top="cell", device_prefix="sky130_fd_pr__")
            self.assertEqual(info["unresolved"], [], device)

    def test_x_device_cards_are_exact_and_pdk_specific(self):
        from sipath import lvs_full as lf
        cards = {"sg13_lv_nmos": "M", "dantenna": "D"}
        top = ".subckt top a b\nXu a b leaf\n.ends\n.end\n"
        leaf = (".subckt leaf a b\n  xN0 a b 0 0 SG13_LV_NMOS\n+ w=740n l=130n ng=1\n"
                "XD1 0 a dantenna l=780n w=780n\n.ends\n")
        text, info = lf.prepare([top], top="top", x_devices=cards, libs=[leaf])
        self.assertFalse(info["unresolved"])
        self.assertEqual(info["x_devices"], 2)
        self.assertIn("  MxN0 a b 0 0 SG13_LV_NMOS w=740n l=130n ng=1", text)
        self.assertIn("DXD1 0 a dantenna l=780n w=780n", text)
        self.assertIn("Xu a b leaf", text)
        self.assertEqual(lf.prepare([text], top="top", x_devices=cards)[0], text)
        marked = leaf.replace("dantenna", "/ dantenna params:")
        self.assertEqual(lf.prepare([top], top="top", x_devices=cards, libs=[marked])[0], text)
        with self.assertRaisesRegex(ValueError, "duplicate device name"):
            lf.prepare([leaf.replace("XD1", "DXD1 0 a dantenna\nXD1")], top="leaf", x_devices=cards)
        for device, names, reason in ((leaf, {}, "missing"),
                                      (leaf.replace("NMOS", "NMOS_extra"), cards, "missing"),
                                      (leaf.replace("a b 0 0", "a b 0"), cards, "port count differs")):
            _, info = lf.prepare([top], top="top", x_devices=names, libs=[device])
            self.assertEqual(info["unresolved"][0]["problem"], reason)
            self.assertIn("top/Xu/xN0", {r["instance"] for r in info["unresolved"]})
        with self.assertRaisesRegex(ValueError, "duplicate device"):
            lf.prepare([leaf.replace(".ends", "MXN0 a b 0 0 other\n.ends")], top="leaf", x_devices=cards)

    def test_converted_device_names_are_case_insensitive_and_local(self):
        from sipath import lvs_full as lf
        cards = {"dantenna": "D"}
        top = ".subckt top a b\nXa a b dantenna\nXu a b leaf\n.ends\n"
        leaf = ".subckt leaf a b\nXa a b dantenna\nXb b a dantenna\n.ends\n"
        # Both scopes can use Xa. Within leaf, the second device needs a distinct name.
        text, info = lf.prepare([top, leaf], top="top", x_devices=cards)
        self.assertFalse(info["unresolved"])
        self.assertEqual(info["x_devices"], 3)
        self.assertEqual(text.count("\nDXa a b dantenna"), 2)
        self.assertIn("\nDXb b a dantenna", text)
        with self.assertRaisesRegex(ValueError, "duplicate device name DXA at top/Xu/XA"):
            lf.prepare([top, leaf.replace("Xb ", "XA ")], top="top", x_devices=cards)

    def test_physical_filler_still_requires_its_library_interface(self):
        from sipath import lvs_full as lf
        top = ".subckt top p g\nXf p g sg13g2_fill_1\n.ends\n"
        fill = ".subckt sg13g2_fill_1 VDD VSS\n.ends\n"
        allowed = ["sg13g2_fill_1"]
        text, info = lf.prepare([top], top="top", libs=[fill], empty_cells=allowed)
        self.assertFalse(info["unresolved"])
        self.assertIn(fill, text)
        self.assertEqual(info["empty_physical_cells"], allowed)
        for libs, cells in (([], allowed), ([fill.replace(" VSS", "")], allowed), ([fill], [])):
            _, info = lf.prepare([top], top="top", libs=libs, empty_cells=cells)
            self.assertEqual(info["unresolved"][0]["instance"], "top/Xf")
        _, info = lf.prepare([fill], top=allowed[0], empty_cells=allowed)
        self.assertEqual(info["unresolved"][0]["problem"], "empty")

    def test_x_device_does_not_shadow_a_real_subcircuit(self):
        from sipath import lvs_full as lf
        top = ".subckt top a b\nXgate a b dantenna\n.ends\n"
        cards = {"dantenna": "D"}
        sub = ".subckt dantenna a b\nR0 a b 42\n.ends\n"
        for texts, libs in (([top, sub], []), ([top], [sub])):
            text, info = lf.prepare(texts, top="top", x_devices=cards, libs=libs)
            self.assertEqual(info["x_devices"], 0)
            self.assertIn("\nXgate a b dantenna", text)
            self.assertIn("R0 a b 42", text)
        for body, reason in (("", "empty"), ("Xloop a b top", "recursive")):
            _, info = lf.prepare([top, sub.replace("R0 a b 42", body)], top="top", x_devices=cards)
            self.assertEqual(info["unresolved"][0]["problem"], reason)
        _, info = lf.prepare([top], top="dantenna", x_devices=cards)
        self.assertEqual(info["unresolved"][0]["problem"], "missing")

    def test_full_deck_dimensions_preserve_changed_device(self):
        from sipath import lvs_full as lf
        buf = (".subckt buf a b\nX0 b a 0 0 sky130_fd_pr__nfet_01v8 w=650000u l=150000u\n"
               "X1 0 a b 0 sky130_fd_pr__nfet_01v8 w=650000u l=150000u\n.ends\n")
        for width, expected in (("650000", "1.3u"), ("750000", "1.4u")):
            ref, info = lf.prepare([buf.replace("650000", width, 1)], top="buf",
                                   device_prefix="sky130_fd_pr__", suffix="u")
            self.assertIsNone(lf.incomplete(info))
            self.assertIn(f"W={expected} L=0.15u", ref)
            self.assertEqual(info["parallel_merged"], 1)
            again, _ = lf.prepare([ref], top="buf", device_prefix="sky130_fd_pr__", suffix="u", si_input=True)
            self.assertEqual(again, ref)
        _, info = lf.prepare([buf.replace("sky130_fd_pr__nfet_01v8", "decoder3to8")], top="buf",
                             device_prefix="sky130_fd_pr__")
        self.assertTrue(lf.incomplete(info))


    def test_prepare_aliases_prefix_and_library_cells(self):
        from sipath import lvs_full
        sch = (".subckt top a b vss vdd\n"
               "XC1 a vss sky130_fd_pr__cap_mim_m3_1 W=5 L=5 m=2\n"
               "XC2 b vss sky130_fd_pr__cap_mim_m3_2 W=5\n+ L=5 m=1\n"
               "Xu1 a vss vss vdd vdd b sky130_fd_sc_hd__inv_1\n"
               ".ends\n"
               "* Black-box entry subcircuit for sky130_fd_sc_hd__inv_1 abstract view\n"
               ".subckt sky130_fd_sc_hd__inv_1 A VGND VNB VPB VPWR Y\n.ends\n")
        cdl = ".SUBCKT inv A Y VGND VPWR\nMMN Y A VGND VGND nfet_01v8 m=1 w=0.65 l=0.15\n" \
              "MMP Y A VPWR VPWR sky130_fd_pr__pfet_01v8_hvt m=1 w=1 l=0.15\n.ENDS\n"
        lib = (".subckt sky130_fd_sc_hd__inv_1 A VGND VNB VPB VPWR Y\n"
               "X0 Y A VGND VNB sky130_fd_pr__nfet_01v8 w=650000u l=150000u\n.ends\n"
               ".subckt sky130_fd_sc_hd__buf_1 A VGND VNB VPB VPWR X\nX0 X A VGND VNB sky130_fd_pr__nfet_01v8\n.ends\n")
        aliases = load_pdk("sky130A", platforms="/p").signoff["lvs_full_aliases"] if SKY130A else {
            "sky130_fd_pr__cap_mim_m3_1": "sky130_fd_pr__model__cap_mim",
            "sky130_fd_pr__cap_mim_m3_2": "sky130_fd_pr__model__cap_mim_m4"}
        text, info = lvs_full.prepare([sch, cdl], aliases, "sky130_fd_pr__", [lib], combine=False)
        self.assertIn("XC1 a vss sky130_fd_pr__model__cap_mim W=5", text)
        self.assertIn("XC2 b vss sky130_fd_pr__model__cap_mim_m4 W=5 L=5 m=1", text)  # continuation joined
        self.assertEqual(info["aliased"], 2)
        self.assertIn("MMN Y A VGND VGND sky130_fd_pr__nfet_01v8 m=1", text)  # bare CDL model prefixed
        self.assertIn("MMP Y A VPWR VPWR sky130_fd_pr__pfet_01v8_hvt", text)  # already prefixed: unchanged
        self.assertEqual(info["prefixed"], 1)
        self.assertIn("X0 Y A VGND VNB sky130_fd_pr__nfet_01v8 w=650000u", text)  # black box filled from the lib
        self.assertEqual(info["from_libs"], ["sky130_fd_sc_hd__inv_1"])
        self.assertNotIn("buf_1", text)  # unused library cells stay out

    def test_parallel_devices_merged_like_the_layout(self):
        from sipath import lvs_full
        cell = (".subckt inv_2 A VGND VNB VPB VPWR Y\n"
                "X0 VPWR A Y VPB sky130_fd_pr__pfet_g5v0d10v5 w=1.5e+06u l=500000u\n"
                "X1 Y A VPWR VPB sky130_fd_pr__pfet_g5v0d10v5 w=1.5e+06u l=500000u\n"  # source/drain swapped
                "X2 VGND A Y VNB sky130_fd_pr__nfet_g5v0d10v5 w=750000u l=500000u\n"
                "X3 Y A VGND VNB sky130_fd_pr__nfet_g5v0d10v5 w=750000u l=1e+06u\n"  # other length: kept
                "XM9 Y A VGND VNB sky130_fd_pr__nfet_g5v0d10v5 L=0.5 W=2 nf=2 m=3\n"
                "XC1 Y VGND sky130_fd_pr__cap_mim_m3_1 W=5 L=5 m=2\n.ends\n")
        text, info = lvs_full.prepare([cell])
        self.assertIn("X0 VPWR A Y VPB sky130_fd_pr__pfet_g5v0d10v5 W=3.0 L=0.5", text)
        self.assertNotIn("X1 ", text)
        self.assertIn("X2 VGND A Y VNB sky130_fd_pr__nfet_g5v0d10v5 W=6.75 L=0.5", text)  # 0.75 + 2 x 3
        self.assertIn("X3 Y A VGND VNB sky130_fd_pr__nfet_g5v0d10v5 W=0.75 L=1.0", text)
        self.assertIn("XC1 Y VGND sky130_fd_pr__cap_mim_m3_1 W=5 L=5 m=2", text)  # not a MOS: untouched
        self.assertEqual(info["parallel_merged"], 2)

    def test_signoff_option(self):
        from sipath import params
        self.assertIn("lvs_full", params.SIGNOFF_OPTIONAL)
        params.check("signoff", {"checks": ["drc", "lvs", "lvs_full"]})
        if SKY130A:
            p = load_pdk("sky130A", platforms="/p")
            self.assertTrue(os.path.isfile(p.signoff["lvs_full_deck"]))
            self.assertIn(p.signoff["lvs_full_deck"], p.files())  # mounted with the PDK


class FrontEnd(unittest.TestCase):
    """P2.7: RTL readers, ABC goals, Verilator stubs, synthesis scores."""

    def design(self, rtl=("x.v",), **kw):
        return Design("t", "top", None, "t.sdc", "macro", rtl=list(rtl), rtl_defines={"W": 8}, rtl_includes=["/inc"], **kw)

    def test_readers(self):
        from sipath import synth
        d = self.design(("/a/pkg.sv", "/a/top.sv"))
        self.assertEqual(synth._read_rtl(d, True, "yosys"), ["read_verilog -sv -DW=8 -I/inc /a/pkg.sv /a/top.sv"])
        self.assertEqual(synth._read_rtl(d, True, "slang"),
                         ["read_slang --top top --empty-blackboxes -DW=8 -I/inc /a/pkg.sv /a/top.sv"])
        self.assertEqual(synth._read_rtl(d, True, "slang-plugin")[0], "plugin -i slang")

    def test_lint_reads_slang_sources_without_implicit_nets(self):
        """#777: read_slang has no -noautowire, so lint gives it each source behind `default_nettype none. The
        sources synthesis reads stay as they are."""
        from sipath import synth
        with tempfile.TemporaryDirectory() as td:
            ctx = types.SimpleNamespace(path=lambda n: os.path.join(td, n))
            d = self.design(("/a/my pkg.sv", "/a/top.sv"))
            self.assertIs(synth._strict_nets(ctx, d, "yosys"), d)
            for fe in ("slang", "slang-plugin"):
                got = synth._strict_nets(ctx, d, fe)
                self.assertEqual((got.rtl, d.rtl), (["lint_source_0.sv", "lint_source_1.sv"], ["/a/my pkg.sv", "/a/top.sv"]))
                with open(os.path.join(td, "lint_source_0.sv")) as f:
                    self.assertEqual(f.read(), '`default_nettype none\n`include "/a/my pkg.sv"\n')
                self.assertIn("lint_source_0.sv lint_source_1.sv", synth._read_rtl(got, False, fe)[-1])

    def test_slang_errors_are_found_in_the_output(self):
        from sipath import synth
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "lint.log")
            self.assertEqual(synth._slang_errors(path), [])
            with open(path, "w") as f:
                f.write("../bad one.sv:2:10: error: use of undeclared identifier 'sum'\n  assign sum = a;\n         ^~~\n"
                        "../bad.sv:3:1: warning: something\nBuild failed: 1 error, 1 warning\nERROR: Design elaboration failed\n")
            self.assertEqual(synth._slang_errors(path), ["../bad one.sv:2:10: error: use of undeclared identifier 'sum'"])

    def test_a_loop_is_confirmed_on_gates(self):
        """#777: only loops count after flattening (an open input is an undriven wire there), and one through a
        product that is gone on gates (it went through other bits) is no loop. One of gates needs no second look."""
        from unittest import mock
        from sipath import synth
        loop = ("Warning: found logic loop in module top:\n    cell $and$t.v:4$2 ($and) source: t.v:4\n"
                "      A[0] --> Y[0]\n    wire \\n2 source: t.v:3\n")
        other = "Warning: Wire top.\\u.x is used but has no driver.\nFound and reported 1 problems.\n"
        product = loop.replace("$and", "$mul")
        for first, second, runs, found in ((other, None, 0, []), (other + loop, None, 0, [loop]), (product + loop, None, 0, [loop]),
                                           (product + other, other, 1, []), (product, loop, 1, [loop])):
            with tempfile.TemporaryDirectory() as td:
                ctx, seen = types.SimpleNamespace(path=lambda n: os.path.join(td, n)), []

                def script(ctx, path, log, out):
                    with open(path) as f:
                        seen.append(f.read())
                    with open(os.path.join(td, synth.LINT_LOOPS), "w") as f:
                        f.write(second)
                with open(os.path.join(td, synth.LINT_LOOPS), "w") as f:
                    f.write(first)
                pdk = types.SimpleNamespace()
                with mock.patch.object(synth.yosys, "script", script), \
                        mock.patch.object(synth, "_libs", return_value=("/l/std.lib", [])):
                    self.assertEqual(synth._module_loops(ctx, pdk, self.design(), "yosys"), found)
                    self.assertNotIn("techmap", synth.lint_script(pdk, self.design()))
                self.assertEqual(len(seen), runs)
                self.assertTrue(all("techmap" in s for s in seen))

    def test_yosys_filenames_with_spaces(self):
        from pathlib import Path
        from sipath import synth
        from sipath.tools import yosys
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inc = root / "include files"
            inc.mkdir()
            (inc / "defs.vh").write_text("assign y = 1'b1;\n")
            src = root / "source file.v"
            src.write_text('module top(output y);\n`include "defs.vh"\nendmodule\n')
            d = self.design([str(src)])
            d.rtl_includes = [str(inc)]
            ctx = types.SimpleNamespace(design=d, dir=td)
            commands = synth._read_rtl(d, True)
            self.assertIn(f'"{src}"', commands[0])
            self.assertIn("-I" + yosys.include_dir(str(inc)), commands[0])
            with unittest.mock.patch.object(yosys, "run_tool"):
                for _ in range(2):
                    yosys.script(ctx, "check.ys", "check.log", "check.out")
            self.assertTrue((root / yosys.include_dir(str(inc))).samefile(inc))
            self.assertIn("-f .sipath-sources.f", synth._read_rtl(d, True, "slang")[-1])
            self.assertEqual((root / ".sipath-sources.f").read_text().splitlines(), [f'"{src}"'])
            if shutil.which("yosys"):
                import subprocess
                out = root / "output file.json"
                (root / "check.ys").write_text("\n".join(commands + ["write_json " + yosys.filename(out)]))
                subprocess.run(["yosys", "-q", "-s", "check.ys"], cwd=td, check=True)
                self.assertIn("top", _read_json(out)["modules"])

    def test_parameters_blackboxes_and_native_verilog(self):
        """#19 (front end): top-level parameters for both readers, interface files and native-reader files first."""
        from sipath import designfile, synth
        d = self.design(("/a/top.sv",), rtl_parameters={"EXTENSION_M": 1, "RESET_VECTOR": "32'h2000_0000"})
        self.assertEqual(synth._read_rtl(d, True, "yosys")[-2:],
                         ["chparam -set EXTENSION_M 1 top", "chparam -set RESET_VECTOR 32'h2000_0000 top"])
        slang = synth._read_rtl(d, True, "slang")[-1]
        self.assertIn("-GEXTENSION_M=1 -GRESET_VECTOR=32'h2000_0000", slang)
        self.assertNotIn("--keep-hierarchy", slang)
        self.assertNotIn("--extern-modules", slang)
        d.rtl_keep_hierarchy = True
        self.assertIn("--keep-hierarchy", synth._read_rtl(d, True, "slang")[-1])
        d.rtl_parameters = {"W": "1; shell echo bad"}  # reaches a command line: numeric literals only
        with self.assertRaisesRegex(ValueError, "rtl_parameters"):
            synth._read_rtl(d, True, "slang")
        d = designfile.design_from_dict(dict(name="x", top="top", mode="macro", pdk="sky130A", sdc="t.sdc",
                                             rtl=["top.sv"], rtl_blackboxes=["ram.v"], rtl_verilog=["regs.v"],
                                             rtl_parameters={"N": 2}, rtl_keep_hierarchy=True), "/b")
        self.assertTrue({"/b/ram.v", "/b/regs.v"} <= set(d.input_files()))  # checked, mounted, fingerprinted
        cmds = synth._read_rtl(d, False, "slang-plugin")
        self.assertEqual(cmds[:3], ["read_verilog -lib -overwrite /b/ram.v", "read_verilog -sv -noautowire /b/regs.v",
                                    "plugin -i slang"])
        self.assertIn("--extern-modules", cmds[-1])

    def test_slang_probe_reads_the_command_list(self):
        from unittest import mock
        from sipath import synth
        ctx = types.SimpleNamespace(path=lambda name: name)
        runner = types.SimpleNamespace(image="probe-test")
        with mock.patch.dict(synth._SLANG, {}, clear=True), mock.patch.object(synth, "_runner", return_value=runner), \
                mock.patch.object(synth.yosys, "command", side_effect=["  read_verilog  read RTL\n",
                                                                       "  read_slang    slang frontend\n"]) as cmd:
            self.assertEqual(synth.slang_support(ctx), "slang-plugin")
            self.assertEqual(cmd.call_args_list[1].args[1], ["-p", "plugin -i slang; help"])

    def test_frontend_choice(self):
        from sipath import synth
        ctx = types.SimpleNamespace(params={"frontend": "auto"}, design=self.design(("t.v",)))
        self.assertEqual(synth.frontend(ctx), "yosys")  # plain Verilog: no probe
        ctx = types.SimpleNamespace(params={"frontend": "yosys"}, design=self.design(("t.sv",)))
        self.assertEqual(synth.frontend(ctx), "yosys")
        saved = synth.slang_support
        try:
            synth.slang_support = lambda c: None
            ctx = types.SimpleNamespace(params={"frontend": "auto"}, design=self.design(("t.sv",)))
            self.assertEqual(synth.frontend(ctx), "yosys")  # no slang: Yosys's own SV subset
            ctx.params = {"frontend": "slang"}
            with self.assertRaises(RuntimeError):
                synth.frontend(ctx)
            synth.slang_support = lambda c: "slang-plugin"
            ctx.params = {"frontend": "auto"}
            self.assertEqual(synth.frontend(ctx), "slang-plugin")
        finally:
            synth.slang_support = saved

    def test_recipes_targets_and_options(self):
        from sipath import recipes, synth
        self.assertEqual(len(recipes.names()), 20)
        self.assertEqual(recipes.resolve("speed"), "speed_sizing")  # earlier goal names stay
        with self.assertRaises(ValueError):
            recipes.resolve("nope")
        for objective, rs in recipes.SETS.items():
            self.assertEqual(len(rs), 5, objective)
            self.assertTrue(all(recipes.resolve(r) for r in rs))
        self.assertEqual(recipes.materialize("delay_map", None),
                         "strash; dch -f; map; buffer -c; topo; upsize -c ; dnsize -c ; stime -c")
        self.assertIn("upsize -c -D 3600", recipes.materialize("delay_map", 3600))
        self.assertIn("buffer -c", recipes.materialize("orfs_speed", None, wire_load=True))
        self.assertEqual(synth.abc_target_ps("none", 5000.0), None)  # the default: no target
        self.assertEqual(synth.abc_target_ps("period", 5000.0), 5000.0)
        self.assertEqual(synth.abc_target_ps("2500", 5000.0), 2500.0)
        with self.assertRaises(ValueError):
            synth.abc_target_ps("soon", 5000.0)
        flags, post = synth.front_end_options(["booth", "adder=kogge-stone", "noshare", "opt_full"])
        self.assertEqual(flags, ["-booth", "-extra-map +/choices/kogge-stone.v", "-noshare"])
        self.assertEqual(post, ["opt -full", "techmap", "opt -fast"])
        with self.assertRaises(ValueError):
            synth.front_end_options(["adder=ripple"])
        sc = synth.synth_script(load_pdk("sky130hd", platforms="/p"),
                                Design("t", "top", None, "t.sdc", "macro", rtl=["t.v"]), "/o/t.v", "/o/r.abc",
                                retime=True, opts=["booth"], keep_names=False)
        self.assertIn("synth -top top -flatten -noabc -booth", sc)
        self.assertIn("abc -dff -D 1", sc)
        self.assertNotIn("rename -wire", sc)

    def test_grouped_clock_period_reaches_abc_recipes(self):
        from pathlib import Path
        from sipath import recipes, synth
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "clock.sdc")
            for literal in ("10.0", '"10.0"', "{10.0}"):
                for operand in (literal, "$p", '"$p"'):
                    path.write_text(f"set p {literal}; create_clock -period {operand} [get_ports clk]")
                    self.assertEqual(synth.clock_period_ps(path, "clk"), 10000)
                    target = synth.abc_target_ps("period", synth.clock_period_ps(path))
                    for name in recipes.names():
                        if "{D}" in recipes.text(name):
                            self.assertIn("-D 10000", recipes.materialize(name, target))
            for operand in ("{$p}", '"10ns"', "{1+2}", "$unknown"):
                path.write_text(f"set p 10; create_clock -period {operand} clk")
                with self.assertRaisesRegex(ValueError, "abc_period_ps"):
                    synth.abc_target_ps("period", synth.clock_period_ps(path))
            self.assertIsNone(synth.abc_target_ps("none", None))

    def test_clock_period_uses_the_whole_numeric_token(self):
        from pathlib import Path
        from sipath.synth import clock_period_ps
        with tempfile.TemporaryDirectory() as td:
            sdc = Path(td, "clk.sdc")
            for literal, expected in (("1.25e1", 12500), ("+.5E+1", 5000), ("10e-1", 1000),
                                      ("1.25ns", None), ("2*3", None), ("1e", None),
                                      ("1.0.0", None), ("1e999", None), ("-1", None)):
                for arg in (literal, "$p"):
                    sdc.write_text(f"set p {literal} ;# ns\ncreate_clock -period {arg} [get_ports clk]\n")
                    self.assertEqual(clock_period_ps(sdc), expected, (literal, arg))
            sdc.write_text("create_clock -name virtual -period 2\ncreate_clock -period 1.25e1 [get_ports clk]\n")
            self.assertEqual(clock_period_ps(sdc, "clk"), 12500)
            sdc.write_text(sdc.read_text() + "create_clock -period 3 [get_ports clk]\n")
            self.assertIsNone(clock_period_ps(sdc, "clk"))

    def test_clock_commands_keep_ports_and_periods_together(self):
        from pathlib import Path
        from sipath.sdc import clock_commands, clock_ports
        from sipath.synth import clock_period_ps
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "multiple.sdc")
            for sep in ("; ", "\n", ";\\\n  "):
                path.write_text(sep.join(["set p 5", "create_clock -name io_virtual -period 40",
                                          "create_clock -name core -period $p [get_ports clk]"])
                                + "; # ignore ; create_clock -period 2 [get_ports other]\n")
                self.assertEqual(clock_ports(path), ["clk"])
                self.assertEqual(clock_period_ps(path, "clk"), 5000)
                self.assertEqual(clock_period_ps(path), 40000)
            for atom in ('"a;b"', "{a;b}", "[list {a;b}]", r"a\;b", '"[list "a;b"]"'):
                line = "set label " + atom
                self.assertEqual(clock_commands(line + "; set p 5"), [line, "set p 5"])
            path.write_text("create_clock -period 5 [get_ports clk]; create_clock -period 4 [get_ports clk]")
            self.assertIsNone(clock_period_ps(path, "clk"))
            path.write_text("create_clock -period 5 [get_ports clk]; set label {unterminated")
            self.assertIsNone(clock_period_ps(path, "clk"))

    def test_virtual_names_and_option_values_are_not_sources(self):
        from pathlib import Path
        from sipath import sdc, synth
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "clocks.sdc")
            real = "create_clock -name actual -period 5 [get_ports clk]"
            for virtual in ("-period 40 -name clk", "-name clk -period 40",
                            "-period 40 -waveform {0 20} -comment {[get_ports clk]}"):
                line = "create_clock " + virtual
                path.write_text(line)
                self.assertEqual(sdc.clock_ports(path), [])
                self.assertIsNone(synth.clock_period_ps(path, "clk"))
                path.write_text(line + "; " + real)
                self.assertEqual(synth.clock_period_ps(path), 40000)
                self.assertEqual(synth.clock_period_ps(path, "clk"), 5000)
            for name in ("{bus -period 1 example}", '"bus -period 1 example"'):
                path.write_text(f"create_clock -add -name {name} -period 5 clk")
                self.assertEqual(synth.clock_period_ps(path, "clk"), 5000)
                self.assertEqual(synth.clock_period_ps(path), 5000)

    def test_clock_period_from_tcl_variables(self):
        from sipath import synth
        with tempfile.TemporaryDirectory() as td:
            f = os.path.join(td, "c.sdc")
            with open(f, "w") as fh:
                fh.write("set clk_name clk\nset clk_period 3.6\ncreate_clock -name $clk_name -period $clk_period [get_ports clk]\n")
            self.assertEqual(synth.clock_period_ps(f), 3600.0)
            with open(f, "w") as fh:
                fh.write("create_clock -period 10.0 [get_ports clk]\n")
            self.assertEqual(synth.clock_period_ps(f), 10000.0)
            with open(f, "w") as fh:  # ORFS's style: trailing comments after `;`
                fh.write("set clk_period 6.5 ;# ns\nset clk_name clk;\n"
                         "create_clock -name $clk_name -period $clk_period [get_ports clk] ; # the clock\n")
            self.assertEqual(synth.clock_period_ps(f), 6500.0)
            with open(f, "w") as fh:
                fh.write("create_clock -period 4.0 [get_ports clk];# literal\n")
            self.assertEqual(synth.clock_period_ps(f), 4000.0)

    def test_liberty_stubs(self):
        from sipath import synth
        lib = ('library (l) {\n  type (bus3) { base_type : array; bit_width : 3; bit_from : 2; bit_to : 0; }\n'
               '  cell ("mac") {\n    pin ("CLK") { direction : input; }\n'
               '    bus (D) { bus_type : bus3; direction : input; }\n    pin ("Q") { direction : output; }\n'
               '    pin ("VPWR") { direction : inout; }\n  }\n  cell ("other") { pin ("A") { direction : input; } }\n}\n')
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "l.lib")
            with open(p, "w") as fh:
                fh.write(lib)
            v = synth.liberty_stubs([p], ["mac"])
        self.assertEqual(v, "module mac(input CLK, input [2:0] D, output Q, inout VPWR);\nendmodule\n")

    @unittest.skipUnless(shutil.which("verilator"), "requires Verilator")
    def test_verilator_resolves_siblings_at_the_nested_include(self):
        from pathlib import Path
        from sipath import synth
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "cfg").mkdir()
            (root / "work").mkdir()
            (root / "cfg/params.vh").write_text('`include "bits.vh"\n')
            (root / "cfg/bits.vh").write_text("localparam WIDTH = 2;\n")
            (root / "bits.vh").write_text('`error "wrong header"\n')
            (root / "top.v").write_text('module top;\n`include "cfg/params.vh"\nendmodule\n')
            (root / "cells.lib").write_text("library (l) {}\n")
            d = types.SimpleNamespace(rtl_defines={}, rtl_includes=[], rtl=[str(root / "top.v")],
                                      rtl_blackboxes=[], rtl_verilog=[], top="top", rtl_parameters={},
                                      extra_libs=[], macros=[])
            ctx = types.SimpleNamespace(design=d, pdk=types.SimpleNamespace(corners=[], liberty=str(root / "cells.lib")),
                                        dir=str(root / "work"), path=lambda name: str(root / "work" / name))
            with unittest.mock.patch.object(synth, "verilator_binary", return_value=[shutil.which("verilator")]):
                self.assertIn("warnings", synth.verilator_lint(ctx))

    @unittest.skipUnless(shutil.which("verilator"), "requires Verilator")
    def test_verilator_keeps_distinct_siblings_of_a_shared_symlink(self):
        from pathlib import Path
        from sipath import synth
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "work").mkdir()
            (root / "shared.vh").write_text('`include "choice.vh"\n')
            for side in ("left", "right"):
                (root / side).mkdir()
                (root / side / "shared.vh").symlink_to("../shared.vh")
                (root / side / "choice.vh").write_text(f"localparam {side.upper()} = 1;\n")
            (root / "top.v").write_text('module top(output y);\n`include "left/shared.vh"\n'
                                        '`include "right/shared.vh"\nassign y = LEFT & RIGHT;\nendmodule\n')
            (root / "cells.lib").write_text("library (l) {}\n")
            d = types.SimpleNamespace(rtl_defines={}, rtl_includes=[], rtl=[str(root / "top.v")],
                                      rtl_blackboxes=[], rtl_verilog=[], top="top", rtl_parameters={},
                                      extra_libs=[], macros=[])
            ctx = types.SimpleNamespace(design=d, pdk=types.SimpleNamespace(corners=[], liberty=str(root / "cells.lib")),
                                        dir=str(root / "work"), path=lambda name: str(root / "work" / name))
            with unittest.mock.patch.object(synth, "verilator_binary", return_value=[shutil.which("verilator")]):
                self.assertIn("warnings", synth.verilator_lint(ctx))

    def test_verilator_lint_stubs_one_missing_cell_per_run(self):
        """Verilator 5.032 (the tools image's) names one unresolved module per run: lint adds a stub
        for each until none is missing (RTL with two instantiated cell types failed on the second)."""
        from types import SimpleNamespace
        from unittest import mock
        from sipath import synth
        lib = "library (l) {\n" + "".join(f'  cell ("c{i}") {{ pin ("A") {{ direction : input; }} }}\n'
                                          for i in (1, 2, 3)) + "}\n"
        with tempfile.TemporaryDirectory() as td:
            p, rtl = os.path.join(td, "l.lib"), os.path.join(td, "t.v")
            with open(p, "w") as fh:
                fh.write(lib)
            d = SimpleNamespace(rtl_defines={}, rtl_includes=[], rtl=[rtl], rtl_blackboxes=[], rtl_verilog=[],
                                top="t", rtl_parameters={}, extra_libs=[], macros=[])
            ctx = SimpleNamespace(design=d, pdk=SimpleNamespace(corners=[], liberty=p), dir=td,
                                  path=lambda n: os.path.join(td, n))
            calls = []

            def one_at_a_time(need):
                def run(_ctx, args, log, **_kw):
                    calls.append(args)
                    have = set()
                    for a in args:
                        if a.endswith("verilator_stubs.v"):
                            with open(a) as fh:
                                have |= set(re.findall(r"^module (\w+)", fh.read(), re.M))
                    gone = [m for m in need if m not in have][:1]
                    with open(log, "w") as fh:
                        fh.write("".join(f"%Error: t.v:1:1: Can't resolve module reference: '{m}'\n" for m in gone))
                    if gone:
                        raise RuntimeError("exit 1")
                    return ""
                return run

            with mock.patch.object(synth, "verilator_binary", return_value=["verilator"]), \
                    mock.patch.object(synth, "run_tool", one_at_a_time(["c1", "c2", "c3"])):
                r = synth.verilator_lint(ctx)
            self.assertEqual(r["stubs"], ["c1", "c2", "c3"])
            self.assertEqual(len(calls), 4)
            # delays (aes's `out <= #1 ...`) are ignored, not an error: Verilator 5.032 stops on them otherwise
            self.assertTrue(all("--no-timing" in a for a in calls))
            self.assertTrue(all("--relative-includes" in a and f"-I{td}" not in a for a in calls))
            calls.clear()
            with mock.patch.object(synth, "verilator_binary", return_value=["verilator"]), \
                    mock.patch.object(synth, "run_tool", one_at_a_time(["c1", "nowhere"])), \
                    self.assertRaisesRegex(RuntimeError, "nowhere"):  # not a Liberty cell: an error
                synth.verilator_lint(ctx)
            self.assertEqual(len(calls), 2)

    def test_synth_scores(self):
        s = scores.get("synth_wns_then_area")
        met_small = {"synth_area_um2": 100.0, "synth_wns_ns": 0.1}
        met_big = {"synth_area_um2": 120.0, "synth_wns_ns": 2.0}
        late = {"synth_area_um2": 90.0, "synth_wns_ns": -0.2}
        later = {"synth_area_um2": 80.0, "synth_wns_ns": -0.5}
        self.assertGreater(s(met_small), s(met_big))  # both met: smaller area
        self.assertGreater(s(met_big), s(late))  # met beats late
        self.assertGreater(s(late), s(later))  # both late: better slack
        self.assertEqual(scores.get("auto")(late), s(late))
        self.assertIsNone(s({}))

    @unittest.skipUnless(SKY130A, "no open_pdks sky130A tree")
    def test_timing_judged_at_the_slow_corner_with_wire_load(self):
        from sipath import synth
        p = load_pdk("sky130A", platforms="/p")
        c = synth.timing_corner(p)
        self.assertEqual(c.name, "ss_max")  # worst setup corner of optimize_corners
        self.assertEqual(synth.timing_corner(p, "tt_nom").name, "tt_nom")
        with self.assertRaises(ValueError):
            synth.timing_corner(p, "nope")
        self.assertEqual(synth.default_wire_load(c.liberty), "Small")
        std, _ = synth._corner_libs(p, self.design(), c)
        self.assertIn("ss_100C_1v60", std)
        import dataclasses
        self.assertIsNone(synth.timing_corner(dataclasses.replace(p, corners=[])))  # single-corner PDK: its Liberty
        self.assertEqual(synth.map_corner(p).name, "ss_max")  # mapped where it is judged
        self.assertEqual(synth.map_corner(p, "typical").name, "tt_nom")
        self.assertEqual(synth.map_corner(p, "ff_min").name, "ff_min")

    def test_params(self):
        from sipath import params
        params.check("synth", {"frontend": "slang", "abc": "speed", "retime": True, "verilator": "on", "timing": False,
                               "timing_corner": "ss_max"})
        with self.assertRaises(ValueError):
            params.check("synth", {"abc": "fast"})


class SynthSelection(unittest.TestCase):
    """synth_flow's selection rule, the in-step recipe sweep, design-file sweeps."""

    @staticmethod
    def cand(abc, wns, area, period=5.0):
        return types.SimpleNamespace(params={"abc": abc}, metrics={"synth_wns_ns": wns, "synth_area_um2": area,
                                                                    "synth_period_ns": period}, outputs={})

    def test_least_area_meeting_timing(self):
        s = scores.get("synth_select")
        self.assertTrue(getattr(s, "selector", False))
        cs = [self.cand("delay_map", 1.0, 120.0), self.cand("area_map", 0.1, 100.0), self.cand("yosys_default", -0.2, 80.0)]
        best, why = s(cs)
        self.assertEqual(best.params["abc"], "area_map")
        self.assertIn("2/3 meeting timing", why)

    def test_knee_when_nothing_meets(self):
        s = scores.get("synth_select")
        cs = [self.cand("delay_map", -0.1, 200.0), self.cand("balanced_resyn", -0.3, 110.0),
              self.cand("area_map", -2.0, 100.0), self.cand("orfs_area", -0.35, 150.0)]  # orfs_area: dominated
        best, why = s(cs, "knee")
        self.assertEqual(best.params["abc"], "balanced_resyn")  # the knee, not the fastest
        self.assertIn("knee", why)
        self.assertEqual(s(cs)[0].params["abc"], "delay_map")  # the default: best_slack, the fastest
        best, why = s(cs[:2], "knee")  # under three front points: the best slack
        self.assertEqual(best.params["abc"], "delay_map")
        self.assertIn("best slack", why)
        tie = [self.cand("yosys_default", 0.5, 100.0), self.cand("delay_map", 0.5, 100.0)]
        self.assertEqual(s(tie)[0].params["abc"], "delay_map")  # ties by recipe rank

    def test_fallbacks_when_nothing_meets(self):
        s = scores.get("synth_select")
        cs = [self.cand("delay_map", -0.1, 200.0), self.cand("balanced_resyn", -0.3, 110.0),
              self.cand("area_map", -2.0, 100.0), self.cand("orfs_area", -0.35, 150.0)]
        self.assertEqual(s(cs, "best_slack")[0].params["abc"], "delay_map")
        best, why = s(cs, "least_area")
        self.assertEqual(best.params["abc"], "area_map")
        self.assertIn("least area", why)
        meeting = [self.cand("delay_map", 0.2, 200.0), self.cand("area_map", 0.1, 100.0)]
        self.assertEqual(s(meeting, "best_slack")[0].params["abc"], "area_map")  # only when nothing meets

    def test_signed_declarations_stripped(self):
        from sipath import synth
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "n.v")
            with open(p, "w") as fh:
                fh.write("module m(a, y);\n  input signed [15:0] a;\n  wire signed [15:0] a;\n  output y;\n"
                         "  sky130_fd_sc_hd__inv_1 u (.A(a[0]), .Y(y));\nendmodule\n")
            self.assertEqual(synth.strip_signed(p), 2)
            text = _read_text(p)
            self.assertIn("  input [15:0] a;", text)
            self.assertEqual(len(parse_verilog(text, "m").instances), 1)  # SiPath's reader takes it now

    def test_in_step_sweep_lists(self):
        from sipath import recipes, synth
        self.assertEqual(synth.sweep_recipes({"abc_sweep": "auto"}), recipes.SETS["delay"] + ["area_map"])
        self.assertEqual(synth.sweep_recipes({"abc_sweep": "area"}), recipes.SETS["area"])
        self.assertEqual(synth.sweep_recipes({"abc_sweep": "off"}), ["delay_map_resyn"])
        self.assertEqual(synth.sweep_recipes({"abc_sweep": "delay_map, area_map"}), ["delay_map", "area_map"])
        self.assertEqual(synth.sweep_recipes({"abc": "speed", "abc_sweep": "auto"}), ["speed_sizing"])  # abc wins

    def test_design_file_sweep_expansion(self):
        from sipath import designfile, recipes, schema
        item = designfile.expand_sweep({"step": "synth", "sweep": "delay", "variants": [{"equiv": "off"}],
                                        "synth_opts_sweep": [[], ["booth"]]})
        self.assertEqual(len(item["variants"]), 10)
        self.assertEqual(item["variants"][1], {"equiv": "off", "abc": recipes.SETS["delay"][0], "synth_opts": ["booth"]})
        self.assertEqual((item["score"], item["parallel"]), ("synth_select", 4))
        self.assertEqual(designfile.expand_sweep({"step": "place"}), {"step": "place"})
        with self.assertRaises(ValueError):
            designfile.expand_sweep({"step": "synth", "sweep": "fastest"})
        errors = []
        schema.check_object("flow[0]", schema.FLOW_STEP, {"step": "synth", "sweep": ["delay_map"],
                                                        "synth_opts_sweep": [["booth"]]}, errors)
        self.assertEqual(errors, [])


class MacroPlacerCdlns(unittest.TestCase):
    """The cdlns macro placement method: SiPath's export to the challenge's Benchmark."""

    def test_legal_start_separates_overlapping_macros(self):
        from sipath.macroplace import legal_start
        box = lambda n, x, y, fixed=False: {"name": n, "x": x, "y": y, "w": 40.0, "h": 30.0, "fixed": fixed}  # noqa: E731
        boxes = [box("a", 50, 50), box("b", 55, 52), box("c", 60, 48), box("k", 50, 50, fixed=True)]
        self.assertEqual(legal_start(boxes, 200, 120, 5.0), 3)
        self.assertEqual((boxes[3]["x"], boxes[3]["y"]), (50, 50))  # fixed boxes stay
        for i, p in enumerate(boxes):
            self.assertTrue(p["w"] / 2 <= p["x"] <= 200 - p["w"] / 2 and p["h"] / 2 <= p["y"] <= 120 - p["h"] / 2)
            for q in boxes[i + 1:]:
                self.assertTrue(abs(p["x"] - q["x"]) >= 45 or abs(p["y"] - q["y"]) >= 35, (p, q))
        with self.assertRaisesRegex(ValueError, "no legal start"):
            legal_start([box(c, 50, 50) for c in "abcdefg"], 130, 70, 5.0)

    DUMP = "\n".join([
        "M u_a 100000 100000 140000 130000", "M u_b 300000 300000 340000 330000", "M u_fixed 10000 10000 40000 40000",
        "C c1 60000 60000 2000000", "C c2 61000 62000 2000000", "C c3 380000 380000 4000000",
        "P in 0 200000", "P out 400000 200000",
        "N", "I u_a 140000 115000 Q", "I c1", "I c2",
        "N", "I u_a 100000 115000 D", "B in",
        "N", "I u_b 340000 315000 Q", "B out", "I c3",
        "N", "I c1",  # one owner: dropped
        ""])

    def test_spec_from_a_floorplan_dump(self):
        from sipath import macroplace
        core = (0, 0, 400000, 400000)
        spec, hard = macroplace.cdlns_spec(self.DUMP, 1000, core, 10000, {"u_a": True, "u_b": True},
                                           [(200000, 0, 220000, 20000)], 7, 30.0, 4.0, "t")
        self.assertEqual(hard, ["u_a", "u_b", "u_fixed", "__keepout0"])  # movable first, then fixed, keepouts
        self.assertEqual(spec["num_hard"], 4)
        self.assertEqual(spec["canvas"], [380.0, 380.0])  # the core less the edge on each side
        a = spec["macros"][0]
        self.assertEqual((a["x"], a["y"], a["w"], a["h"], a["fixed"]), (110.0, 105.0, 40.0, 30.0, False))
        self.assertTrue(spec["macros"][2]["fixed"] and spec["macros"][3]["fixed"])
        self.assertEqual(spec["pin_offsets"][0], [[20.0, 0.0], [-20.0, 0.0]])  # Q and D from u_a's centre
        self.assertEqual(spec["ports"], [[-10.0, 190.0], [390.0, 190.0]])
        self.assertEqual(len(spec["nets"]), 3)
        n0 = spec["nets"][0]
        self.assertEqual(n0[0], [0, 0])
        self.assertEqual(len(n0), 2)  # c1 and c2 share a cluster: one soft owner
        nm = len(spec["macros"])
        self.assertIn([nm, 0], spec["nets"][1])  # the port 'in'
        self.assertEqual((spec["seed"], spec["seconds"], spec["gap"]), (7, 30.0, 4.0))

    def test_params_and_placer_python(self):
        from sipath import macroplace, params
        params.check("macros", {"method": "cdlns", "placer_seconds": 60})
        ctx = types.SimpleNamespace(config=types.SimpleNamespace(placer_python="/nonexistent/python"))
        with self.assertRaisesRegex(RuntimeError, "setup-placer"):
            macroplace.placer_python(ctx)


class ThreadReproComparison(unittest.TestCase):
    def test_missing_artifacts_are_unknown_and_metrics_are_compared(self):
        from bench import thread_repro
        a = {"stages": {"place": {"checkpoint_sha256": None, "def_sha256": "abc", "metrics": {"wns": 1}}}}
        b = {"stages": {"place": {"checkpoint_sha256": None, "def_sha256": "abc", "metrics": {"wns": 2}},
                        "extract": {"metrics": {}}}}
        r = thread_repro.compare(a, b)
        self.assertIsNone(r["place"]["checkpoint_sha256"])
        self.assertTrue(r["place"]["def_sha256"])
        self.assertEqual(r["place"]["metric_differences"], {"wns": [1, 2]})
        self.assertTrue(r["extract"]["missing_stage"])

    def test_driver_keeps_failures_and_refuses_existing_output(self):
        from bench import thread_repro, records
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "experiment")
            with mock.patch.object(records, "archive_source", return_value={"commit": "test"}), \
                 mock.patch.object(records, "machine", return_value={}), \
                 mock.patch.object(thread_repro.subprocess, "run", return_value=types.SimpleNamespace(returncode=1)):
                self.assertEqual(thread_repro.main(["missing.yaml", "--threads", "1", "--repeats", "2", "--out", out]), 1)
            record = _read_json(os.path.join(out, "comparison.json"))
            self.assertEqual([r["exit"] for r in record["runs"]], [1, 1])
            self.assertEqual(record["source"]["commit"], "test")
            with self.assertRaises(FileExistsError):
                thread_repro.main(["missing.yaml", "--out", out])

    def test_child_uses_cli_verdict_policy_and_closes_flow(self):
        from bench import thread_repro
        from sipath import designfile, verdict
        from unittest import mock
        for execution, verification in (("completed", "passed"), ("completed", "omitted"),
                                        ("completed", "completed"), ("completed", "failed"),
                                        ("failed", "passed")):
            with self.subTest(execution=execution, verification=verification):
                v = {"execution": execution, "verification": verification}
                flow = mock.Mock()
                flow.verification.return_value = v
                with mock.patch.object(designfile, "file_config", return_value={}), \
                     mock.patch.object(designfile, "run", return_value=flow):
                    self.assertEqual(thread_repro.run_one("design.yaml", "run", 2), verdict.exit_code(v))
                flow.close.assert_called_once()


class SynthesisConstraints(unittest.TestCase):
    """#737: ABC gets the clock and the I/O conditions the SDC evaluates to, never a guess at its Tcl."""

    CLK = "create_clock -name clk -period 10 [get_ports clk]\n"
    # OpenSTA on a two-clock design with a virtual and a generated clock, and one output with its own load
    OUTPUT = """SIPATH_SDC_BEGIN
[WARNING STA-0363] pin 'gone/Q' not found.
SIPATH_SDC_END
SYNTHSTA 4.78 0.0
[WARNING STA-9999] not about the SDC
"""
    EVALUATED = """CLOCKS clk 7.999999773744548e-9 0 0 2 0.0 3.999999886872274e-9 1 clk 1 clk_b 1.2499999257897798e-8 0 0 2 \
2.4999999848063226e-9 7.499999732374363e-9 1 clk_b 1 v_io 4.999999703159119e-8 0 1 2 0.0 2.4999998515795596e-8 0 \
div2 1.5999999547489097e-8 1 0 2 0.0 7.999999773744548e-9 1 div_reg/Q 0 lost 0.0 1 0 0 1 x_reg/Q 0
INPUTS {a[0]} {a[1]} rst_n
OUTPUTS div_o {y[0]} {y[1]}
MASTER div2 clk
MASTER lost {}
""".replace("\\\n", "")
    APPLIED = """create_clock -name clk -period 8.000000 [get_ports {clk}]
create_clock -name v_io -period 50.000000
create_generated_clock -name div2 -source [get_pins {div_reg/CLK}] -divide_by 2 [get_pins {div_reg/Q}]
create_generated_clock -name lost -source [get_pins {x_reg/CLK}] -divide_by 4 [get_pins {x_reg/Q}]
set_clock_groups -name group1 -asynchronous \\
 -group [get_clocks {clk_b}]\\
 -group [list [get_clocks {clk}]\\
           [get_clocks {div2}]]
set_false_path -from [get_clocks {clk}] -to [get_clocks {v_io}]
set_false_path -from [get_ports {rst_n}]
set_load -pin_load 0.050000 [get_ports {div_o}]
set_load -pin_load 0.030000 [get_ports {y[1]}]
set_load -pin_load 0.030000 [get_ports {y[0]}]
set_driving_cell -lib_cell inv_2 -pin {Y} -input_transition_rise 0.0 -input_transition_fall 0.0 [get_ports {a[1]}]
set_driving_cell -lib_cell inv_2 -pin {Y} -input_transition_rise 0.0 -input_transition_fall 0.0 [get_ports {a[0]}]
"""

    def evaluated(self):
        from sipath import constraints
        with tempfile.TemporaryDirectory() as td:
            applied = os.path.join(td, "applied.sdc")
            with open(applied, "w") as fh:
                fh.write(self.APPLIED)
            with open(os.path.join(td, "applied.evaluated"), "w") as fh:
                fh.write(self.EVALUATED)
            return constraints.parse(self.OUTPUT, applied, 1000.0)

    def inputs(self, sdc, evaluate=None, mode="macro", **params):
        from sipath import constraints

        def never():
            self.fail("OpenSTA evaluated an SDC that is literal")
        pdk = types.SimpleNamespace(constraints={"driving_cell": ["inv_2", "Y"], "output_load": 0.033442})
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "t.sdc")
            with open(path, "w") as fh:
                fh.write(sdc)
            return constraints.abc_inputs(types.SimpleNamespace(sdc=path, mode=mode), pdk, params, 1000.0,
                                          evaluate or never)

    def test_literal_constraints_need_no_evaluation(self):
        got = self.inputs(self.CLK, abc_target="period")
        self.assertEqual((got["target_ps"], got["driving_cell"], got["load_ff"]), (10000.0, "inv_2", 33.442))
        self.assertEqual((got["target_from"], got["boundary_from"], got["notes"]), ("SDC text", "PDK", []))
        got = self.inputs("set L 0.02\n" + self.CLK + "set_driving_cell -lib_cell lib/buf_4 -pin X [all_inputs -no_clocks]\n"
                          "set_load -pin_load $L [all_outputs]\n")
        self.assertEqual((got["driving_cell"], got["load_ff"], got["boundary_from"]), ("buf_4", 20.0, "SDC text"))
        self.assertIsNone(got["target_ps"])  # the default: no target
        die = self.inputs(self.CLK, mode="die")  # a die's ports are pads: the PDK's defaults are not for them
        self.assertEqual((die["driving_cell"], die["load_ff"], die["boundary_from"]), (None, None, "none"))

    def test_the_text_is_read_only_when_it_is_literal(self):
        from sipath.constraints import Computed, literal_boundary, literal_period_ps
        drive = "set_driving_cell -lib_cell inv_2 [all_inputs]\n"
        for sdc, why in (("set_load [expr 0.03 * 2] [all_outputs]", "load is computed"),  # was read as 0.03
                         ("set c [expr 0.03 * 2]\nset_load $c [all_outputs]", "load is computed"),  # was nan
                         ("set_load 0.01 [all_outputs]\nset_load 0.05 [all_outputs]", "several set_load"),
                         ("set c 0.03\nif {$x} {set c 0.05}\nset_load $c [all_outputs]", "load is computed"),
                         ("set c 0.03\nset c 0.05\nset_load $c [all_outputs]", "load is computed"),
                         ("set_load 0.01 [get_ports a]", "not for all ports"),
                         ("set_load -min 0.01 [all_outputs]", "uses -min"),
                         ("foreach p [all_outputs] { set_load 0.05 $p }", "inside foreach"),
                         ("source loads.tcl", "uses source"), ("proc f {} {}", "uses proc"),
                         ("if {$q} {return}\nset_load 0.03 [all_outputs]", "can stop inside if"),
                         ("set_load 0.03 [get_ports {a]", "incomplete")):
            with self.subTest(sdc=sdc), self.assertRaisesRegex(Computed, why):
                literal_boundary(self.CLK + drive + sdc + "\n")
        self.assertEqual(literal_boundary("# set_load 9 [all_outputs]\n::set_load 0.07 [all_outputs]\n"), (None, 0.07))
        for sdc, why in ((self.CLK + "create_clock -name clk -period 4 [get_ports clk]", "2 clock commands"),
                         (self.CLK + "create_generated_clock -name g -source [get_ports clk] -divide_by 2 [get_pins r/Q]",
                          "2 clock commands"),
                         ("create_clock -name v -period 50", "virtual"), ("set_units -time ns", "no clock"),
                         ("set f 125.0\ncreate_clock -period [expr 1000/$f] [get_ports clk]", "period is computed")):
            with self.subTest(sdc=sdc), self.assertRaisesRegex(Computed, why):
                literal_period_ps(sdc)
        self.assertEqual(literal_period_ps("set p 10\ncreate_clock -period $p [get_ports clk]\n"
                                           "set_input_delay [expr $p * 0.2] -clock clk [all_inputs]"), 10000.0)

    def test_evaluated_clocks_masters_and_relations(self):
        got = self.evaluated()
        clocks = {c["name"]: c for c in got["clocks"]}
        self.assertEqual({n: c["period_ns"] for n, c in clocks.items()},
                         {"clk": 8.0, "clk_b": 12.5, "v_io": 50.0, "div2": 16.0, "lost": None})
        self.assertEqual(clocks["clk_b"]["waveform_ns"], [2.5, 7.5])
        self.assertEqual((clocks["v_io"]["virtual"], clocks["v_io"]["sources"]), (True, []))
        self.assertEqual({k: clocks["div2"][k] for k in ("master", "source_pin", "by", "sources")},
                         {"master": "clk", "source_pin": "div_reg/CLK", "by": {"divide_by": 2.0},
                          "sources": [{"name": "div_reg/Q", "port": False}]})
        self.assertEqual(got["relations"], [{"type": "asynchronous", "groups": [["clk_b"], ["clk", "div2"]]},
                                            {"type": "false_path", "from": ["clk"], "to": ["v_io"]}])
        self.assertEqual(got["boundary"], {"driving_cell": "inv_2", "inputs": 3, "inputs_other": 1, "load_ff": 30.0,
                                           "outputs": 3, "outputs_other": 1, "load_range_ff": [30.0, 50.0]})
        self.assertEqual(got["warnings"], ["[STA-0363] pin 'gone/Q' not found."])  # only those of the SDC
        self.assertEqual(got["unresolved"], ["generated clock lost: no master clock reaches its source x_reg/CLK"])

    def test_an_evaluation_that_did_not_finish_is_an_error(self):
        from sipath import constraints
        with tempfile.TemporaryDirectory() as td:
            gone = os.path.join(td, "applied.sdc")
            self.assertIn("no evaluation", constraints.parse(self.OUTPUT, gone, 1000.0)["error"])
            open(gone, "w").close()
            with open(os.path.join(td, "applied.evaluated"), "w") as fh:
                fh.write("FAILED no such command\n")
            self.assertEqual(constraints.parse(self.OUTPUT, gone, 1000.0)["error"], "no such command")

    def test_the_evaluation_does_not_go_through_the_tools_output(self):
        # a list of 700 port names is one line of 15 KiB, which OpenROAD garbles on stdout
        from sipath import constraints
        evaluate = constraints.evaluate_tcl("/w/applied.sdc")
        self.assertNotIn("puts \"", evaluate)
        self.assertIn("open /w/applied.evaluated w", evaluate)
        self.assertIn("file delete /w/applied.sdc /w/applied.evaluated", evaluate)  # never an earlier run's

    def test_one_target_for_several_clocks(self):
        sdc = self.CLK + "create_clock -name clk_b -period 12.5 [get_ports clk_b]\nset_load [expr 0.03] [all_outputs]\n"
        got = self.inputs(sdc, self.evaluated, abc_target="period")
        self.assertEqual((got["target_ps"], got["clock"], got["target_from"], got["load_ff"]),
                         (8000.0, "clk", "OpenSTA", 30.0))
        self.assertTrue(any("ambiguous" in n and "abc_target_clock" in n for n in got["notes"]), got["notes"])
        self.assertTrue(any("clk_b 12.5 ns, div2 16 ns, lost unresolved" in x for x in got["limits"]), got["limits"])
        self.assertTrue(any("1 of 3 outputs have another (30 to 50 fF)" in x for x in got["limits"]), got["limits"])
        got = self.inputs(sdc, self.evaluated, abc_target="period", abc_target_clock="div2")
        self.assertEqual((got["target_ps"], got["clock"]), (16000.0, "div2"))
        self.assertFalse(any("ambiguous" in n for n in got["notes"]))
        for name, why in (("nope", r"not a clock with a source in the SDC: \['clk', 'clk_b', 'div2', 'lost'\]"),
                          ("v_io", "not a clock with a source"), ("lost", "no period for the clock lost")):
            with self.subTest(clock=name), self.assertRaisesRegex(ValueError, why):
                self.inputs(sdc, self.evaluated, abc_target="period", abc_target_clock=name)
        for params in ({}, {"abc_target": "2500"}, {"abc_target": "period", "abc_period_ps": 4000}):
            with self.subTest(params=params), self.assertRaisesRegex(ValueError, "abc_target_clock"):
                self.inputs(self.CLK, abc_target_clock="clk", **params)
        got = self.inputs(sdc.split("set_load")[0], abc_target="period", abc_period_ps=4000)  # the user's own number
        self.assertEqual((got["target_ps"], got["target_from"]), (4000, "abc_period_ps"))

    def test_an_sdc_that_does_not_evaluate(self):
        with tempfile.TemporaryDirectory() as td:
            log = os.path.join(td, "sta.log")
            with open(log, "w") as fh:
                fh.write("[WARNING STA-0363] pin 'gone_reg/Q' not found.\n[ERROR STA-0374] empty ports/pins/nets "
                         "argument.\nSTA-0374\n    while executing\n(file \"x.tcl\" line 16)\n")

            def broken():
                raise RuntimeError(f"openroad exited 1 (log {log}):\n(file \"x.tcl\" line 16)")
            sdc = self.CLK * 2 + "set_load [expr 0.03] [all_outputs]\n"
            with self.assertRaisesRegex(ValueError, "STA-0374.*gone_reg/Q.*set abc_period_ps"):
                self.inputs(sdc, broken, abc_target="period")
            got = self.inputs(sdc, broken)  # no target: only the boundary is missing, and ABC never gets a nan
            self.assertEqual((got["driving_cell"], got["load_ff"], got["boundary_from"]), ("inv_2", 33.442, "PDK"))
            self.assertIn("could not be evaluated", got["notes"][0])

    def test_the_netlists_evaluation_has_to_agree(self):
        from sipath.constraints import differences
        used = {"target_from": "SDC text", "clock": None, "period_ps": 8000.0, "boundary_from": "SDC text",
                "driving_cell": "inv_2", "load_ff": 30.0}
        ev = self.evaluated()
        self.assertEqual(differences(used, ev), [])
        got = differences({**used, "period_ps": 10000.0, "driving_cell": "buf_4", "load_ff": 60.0}, ev)
        self.assertEqual(len(got), 3)
        self.assertIn("used 60 fF, evaluated 30 fF", got[2])

    def test_failed_recipes_are_reported(self):
        """Five of six recipes failed on a load ABC could not take, and the sweep said "least area among 1/1"."""
        from unittest import mock
        from sipath import synth
        with tempfile.TemporaryDirectory() as td:
            for name in ("t.v", "t.sdc"):
                with open(os.path.join(td, name), "w") as fh:
                    fh.write(self.CLK)
            ctx = types.SimpleNamespace(
                design=Design("t", "t", None, os.path.join(td, "t.sdc"), "macro", rtl=[os.path.join(td, "t.v")]),
                pdk=types.SimpleNamespace(constraints={}), outputs={}, metrics={}, dir=td, threads=1,
                params={"abc_sweep": "delay_map,area_map", "lint": False, "verilator": "off", "equiv": "off"},
                path=lambda n: os.path.join(td, n))

            def one(ctx, recipe, *a):
                out = os.path.join(td, recipe + ".v")
                for f in (out, out + ".stat"):
                    open(f, "w").close()
                return types.SimpleNamespace(params={"abc": recipe}, out=out, log=None, script=None, timing=None,
                                             metrics={"synth_area_um2": 1.0, "synth_wns_ns": 1.0},
                                             error="ToolFailed: ABC failed" if recipe == "delay_map" else None)
            with mock.patch.object(synth, "_synth_one", one), mock.patch.object(synth, "frontend", lambda c: "yosys"), \
                    mock.patch.object(synth, "_libs", lambda *a: ("", [])), \
                    mock.patch.object(synth, "_liberty_load_unit_ff", lambda lib: 1000.0), \
                    self.assertLogs("sipath", "WARNING") as logs:
                synth.synth(ctx)
            self.assertEqual(ctx.outputs["abc_sweep"]["why"], "least area among 1/1 meeting timing; 1 of 2 recipes failed")
            self.assertEqual(ctx.metrics["synth_recipes_failed"], 1)
            self.assertIn("delay_map: ToolFailed: ABC failed", logs.output[0])


class ConstraintCoverage(unittest.TestCase):
    """#738: what an SDC constrains at each stage, and what it drops without an error."""

    SDC = """create_clock -name clk -period 10 [get_ports clk]
set old [get_cells {u_old*}]
set_input_delay 1 -clock clk [get_ports {a[*]}]
set_multicycle_path 2 -setup -from [get_cells {s[*]_reg}] \\
  -to [get_cells {y_reg}]
set_false_path -from [get_pins {gone/Q}]
foreach p {b0 nob} { set_output_delay 1 -clock clk [get_ports $p] }
set_false_path -from [get_cells {y_reg lost_reg}]
"""
    # what the watched SDC leaves (tcl.SDC_WATCH) and prints
    ENTRIES = [
        "create_clock {create_clock -name clk -period 10 [get_ports clk]} {{} 1 clk}",
        "set_input_delay {set_input_delay 1 -clock clk [get_ports {a[*]}]} {-add_delay 2 {{a[0]} {a[1]}}}",
        "set_multicycle_path {set_multicycle_path 2 -setup -from [get_cells {s[*]_reg}] -to [get_cells {y_reg}]} "
        "{-from 2 {{s[0]_reg} {s[1]_reg}}} {-to 1 y_reg}",
        "set_false_path {set_false_path -from [get_pins {gone/Q}]} {-from 0 {}}",
        "set_output_delay {set_output_delay 1 -clock clk [get_ports $p]} {{} 1 b0}",
        "set_output_delay {set_output_delay 1 -clock clk [get_ports $p]} {{} 0 {}}",
        "set_false_path {set_false_path -from [get_cells {y_reg lost_reg}]} {-from 1 y_reg}"]
    READ = """SIPATH_SDC_ENTER 1
SIPATH_SDC_LEAVE 1
[WARNING STA-0349] instance 'u_old*' not found.
SIPATH_SDC_ENTER 2
SIPATH_SDC_LEAVE 2
SIPATH_SDC_ENTER 3
SIPATH_SDC_LEAVE 3
[WARNING STA-0363] pin 'gone/Q' not found.
SIPATH_SDC_ENTER 4
[WARNING STA-0471] no valid objects specified for -from.
SIPATH_SDC_LEAVE 4
SIPATH_SDC_ENTER 5
SIPATH_SDC_LEAVE 5
[WARNING STA-0366] port 'nob' not found.
SIPATH_SDC_ENTER 6
SIPATH_SDC_LEAVE 6
[WARNING STA-0349] instance 'lost_reg' not found.
SIPATH_SDC_ENTER 7
SIPATH_SDC_LEAVE 7
"""
    APPLIED = """create_clock -name clk -period 10.000000 [get_ports {clk}]
set_input_delay 1.000000 -clock [get_clocks {clk}] -add_delay [get_ports {a[0]}]
set_input_delay 2.000000 -clock [get_clocks {clk}] -min -add_delay [get_ports {a[1]}]
set_input_delay 1.000000 -clock [get_clocks {clk}] -max -add_delay [get_ports {a[1]}]
set_input_delay 1.000000 -clock [get_clocks {clk}] -max -add_delay [get_ports {a[2]}]
set_output_delay 10.000000 -clock [get_clocks {clk}] -add_delay [get_ports {b0}]
set_output_delay 1.000000 [get_ports {b1}]
set_false_path\\
    -from [get_ports {rst_n}]
set_false_path\\
    -from [get_ports {scan}]\\
    -to [get_cells {y_reg}]
set_case_analysis 0 [get_ports {mode}]
"""
    CHECK = """Warning: There are 4 input ports missing set_input_delay.
  mode
  rst_n
  scan
  spare
Warning: There is 1 output port missing set_output_delay.
  q
Warning: There is 1 unclocked register/latch pin.
  z\\[0\\]_reg/CLK
Warning: There are 2 unconstrained endpoints.
  q
  z\\[0\\]_reg/D
"""

    def record(self, td, stage="synth", parasitics="placement", entries=None, read=None, applied=None, check=None,
               sdc=None, clocks=None):
        from sipath import coverage
        base = os.path.join(td, stage)
        files = {base + ".sdc": self.SDC if sdc is None else sdc, base + "_applied.sdc": applied or self.APPLIED,
                 base + "_applied_check_setup.rpt": self.CHECK if check is None else check,
                 base + "_applied.coverage": "".join(f"COMMAND {e}\n" for e in entries or self.ENTRIES) +
                 f"PARASITICS {parasitics}\nSLACK 1.25 1e+30\nENDPOINTS 12\nREGISTERS 4\nCLOCKED clk 3\n"}
        for path, text in files.items():
            with open(path, "w") as fh:
                fh.write(text)
        evaluated = {"clocks": clocks or [{"name": "clk", "period_ns": 10.0, "waveform_ns": [0.0, 5.0], "virtual": False,
                                           "generated": False, "sources": [{"name": "clk", "port": True}]}],
                     "relations": [], "unresolved": [], "boundary": {"inputs": 7, "outputs": 3}}
        return coverage.parse(self.READ if read is None else read, base + "_applied.sdc", base + ".sdc", evaluated)

    def ctx(self, td, parent=None, **policy):
        return types.SimpleNamespace(design=types.SimpleNamespace(constraint_coverage=policy), parent=parent, outputs={})

    def test_every_command_says_what_it_matched(self):
        with tempfile.TemporaryDirectory() as td:
            rec = self.record(td)
        got = [(c["command"], c["line"], c["status"], c["missing"]) for c in rec["commands"]]
        self.assertEqual(got, [("create_clock", 1, "matched", []), ("set_input_delay", 3, "matched", []),
                               ("set_multicycle_path", 4, "matched", []),
                               ("set_false_path", 6, "unmatched", ["gone/Q"]),  # OpenSTA drops it
                               ("set_output_delay", 7, "matched", []), ("set_output_delay", 7, "unmatched", ["nob"]),
                               ("set_false_path", 8, "partial", ["lost_reg"])])
        self.assertEqual(rec["commands"][1]["objects"], {"objects": {"count": 2, "names": ["a[0]", "a[1]"]}})
        self.assertEqual(rec["commands"][2]["objects"]["-from"]["count"], 2)
        self.assertEqual(rec["unmatched_objects"], ["u_old*"])  # looked up into a variable: no command's own

    def test_ports_registers_and_endpoints(self):
        from sipath import coverage
        with tempfile.TemporaryDirectory() as td:
            rec = self.record(td)
        # a false path from the port alone, or a constant, is the SDC's own word on it; one to a cell is not
        self.assertEqual((rec["inputs"]["missing"], rec["inputs"]["by_exception"]), (["scan", "spare"], ["mode", "rst_n"]))
        self.assertEqual(rec["outputs"]["missing"], ["q"])
        self.assertEqual((rec["registers"]["total"], rec["registers"]["unclocked"]), (4, ["z[0]_reg/CLK"]))
        self.assertEqual(rec["endpoints"], {"total": 12, "unconstrained": ["z[0]_reg/D"]})  # q is under outputs
        self.assertEqual(rec["clocks"][0]["registers"], 3)
        self.assertEqual((rec["timing"]["setup_wns_ns"], rec["timing"]["hold_wns_ns"]), (1.25, None))
        found = coverage.findings(rec)
        self.assertEqual([i["name"] for i in found["clocks"]], ["z[0]_reg/CLK"])
        text = {i["name"]: i["what"] for i in found["io_delays"]}
        self.assertEqual(set(text), {"a[1]", "a[2]", "b0", "b1"})
        self.assertIn("-min delay of 2 ns above its -max of 1 ns", text["a[1]"])
        self.assertIn("hold is not checked", text["a[2]"])
        self.assertIn("all of clk's period", text["b0"])
        self.assertIn("names no clock", text["b1"])

    def test_estimated_and_extracted_timing_are_told_apart(self):
        with tempfile.TemporaryDirectory() as td:
            for parasitics, kind in (("placement", "estimate"), ("global_routing", "estimate"), ("rcx", "extracted")):
                self.assertEqual(self.record(td, parasitics=parasitics)["timing"]["kind"], kind)

    def test_a_wildcard_that_lost_a_register_is_a_change(self):
        # no OpenSTA warning: s[*]_reg still matches the other one
        from sipath import coverage
        after = [e.replace("-from 2 {{s[0]_reg} {s[1]_reg}}", "-from 1 {{s[0]_reg}}") for e in self.ENTRIES]
        same = [e.replace("{s[1]_reg}", "bank_s1") for e in self.ENTRIES]
        with tempfile.TemporaryDirectory() as td:
            before, now = self.record(td), self.record(td, "cts", entries=after)
            kept = self.record(td, "route", entries=same)
            other = self.record(td, "signoff", entries=after, sdc=self.SDC + "# another file\n")
        changes = coverage.compare(before, now)
        self.assertEqual([c["name"] for c in changes], ["s[1]_reg"])
        self.assertIn("matched 2 object(s), now 1, without s[1]_reg (line 4:", changes[0]["what"])
        self.assertIn("s[1]_reg (renamed bank_s1)", coverage.compare(before, now, {"s[1]_reg": "bank_s1"})[0]["what"])
        self.assertEqual(coverage.compare(before, kept, {"s[1]_reg": "bank_s1"}), [])  # renamed, and still covered
        self.assertEqual([c["name"] for c in coverage.compare(before, kept)], ["s[1]_reg"])
        self.assertEqual(coverage.compare(before, other), [])  # another SDC: its commands are its own

    def test_changes_of_clocks_ports_and_endpoints(self):
        from sipath import coverage
        clock = {"name": "clk", "period_ns": 10.0, "waveform_ns": [0.0, 5.0], "virtual": False, "generated": False}
        div = {"name": "div2", "period_ns": 20.0, "waveform_ns": [0.0, 10.0], "virtual": False, "generated": True,
               "master": "clk"}
        with tempfile.TemporaryDirectory() as td:
            before = self.record(td, clocks=[clock, div])
            self.assertEqual(coverage.compare(before, self.record(td, "same", clocks=[clock, div])), [])
            now = self.record(td, "cts", clocks=[{**clock, "period_ns": 8.0}],
                              applied=self.APPLIED.replace("set_input_delay 1.000000 -clock [get_clocks {clk}] -add_delay [get_ports {a[0]}]\n", "")
                              .replace("set_output_delay 10.0", "set_output_delay 9.0"),
                              check=self.CHECK.replace("  z\\[0\\]_reg/D\n", "  z\\[0\\]_reg/D\n  y_reg/D\n"))
        what = " | ".join(c["what"] for c in coverage.compare(before, now))
        for part in ("clock div2 is gone", "clock clk: period 10.0 is now 8.0", "a[0] lost its input delay",
                     "b0 has another output delay", "y_reg/D is no longer constrained"):
            self.assertIn(part, what)
        self.assertNotIn("z[0]_reg", what)  # it never was
        with tempfile.TemporaryDirectory() as td:  # a pin follows its renamed instance
            before = self.record(td)
            now = self.record(td, "cts", check=self.CHECK.replace("z\\[0\\]_reg", "bank"))
        self.assertEqual(coverage.compare(before, now, {"z[0]_reg": "bank"}), [])
        self.assertEqual([c["name"] for c in coverage.compare(before, now)], ["bank/CLK", "bank/D"])

    def test_analog_ports_are_untimed_on_purpose(self):
        from sipath import coverage
        with tempfile.TemporaryDirectory() as td:
            ctx = self.ctx(td, require=["inputs"])
            ctx.design.analog_nets = ["spare", "scan[1]"]
            with self.assertLogs("sipath", "WARNING"), self.assertRaisesRegex(coverage.CoverageError, "inputs: 1 .*scan has"):
                rec = self.record(td)
                coverage.finish(ctx, "synth", rec, os.path.join(td, "s.json"))
        self.assertEqual(rec["inputs"]["not_digital"], ["spare"])

    def test_the_policy_requires_and_excludes(self):
        from sipath import coverage
        from sipath.design import coverage_policy_problems
        with tempfile.TemporaryDirectory() as td:
            found = coverage.findings(self.record(td))
        self.assertEqual(coverage.judge(found, {})["failures"], [])  # the default: recorded, never fatal
        got = coverage.judge(found, {"require": ["clocks", "inputs"],
                                     "exclude": {"clocks": ["z[0]_reg/*"], "inputs": ["s*", "nothing"]}})
        self.assertEqual((got["failures"], got["unused_exclusions"]), ([], ["inputs: nothing"]))
        self.assertEqual([i["name"] for i in got["excluded"]["clocks"]], ["z[0]_reg/CLK"])  # brackets are literal
        got = coverage.judge(found, {"require": ["unmatched"], "exclude": {"unmatched": ["gone/*", "u_old[*]"]}})
        self.assertRegex(got["failures"][0], r"unmatched: 3 .*nob not found \(line 7")
        self.assertEqual(coverage_policy_problems({"require": ["clocks"], "exclude": {"inputs": ["a"]}}), [])
        for bad, why in (({"require": ["clock"]}, "unknown categories"), ({"requires": []}, "unknown key"),
                         ({"require": "clocks"}, "list of categories"), ({"exclude": {"inputs": "a"}}, "list of name")):
            self.assertIn(why, " ".join(coverage_policy_problems(bad)))

    def test_a_stage_is_compared_with_the_synthesized_netlist(self):
        from sipath import coverage
        after = [e.replace("-from 2 {{s[0]_reg} {s[1]_reg}}", "-from 1 {{s[0]_reg}}") for e in self.ENTRIES]
        with tempfile.TemporaryDirectory() as td, self.assertLogs("sipath", "WARNING") as logs:
            synth = self.ctx(td)
            coverage.finish(synth, "synth", self.record(td), os.path.join(td, "s.json"))
            place = types.SimpleNamespace(outputs={"name_map": {"s[1]_reg": "tmp"}}, parent=synth)
            cts = self.ctx(td, types.SimpleNamespace(outputs={"name_map": {"tmp": "bank"}}, parent=place),
                           require=["changes"])
            with self.assertRaisesRegex(coverage.CoverageError, r"cts: constraint_coverage: changes: 1 .*renamed bank"):
                coverage.finish(cts, "cts", self.record(td, "cts", entries=after), os.path.join(td, "c.json"))
            out = cts.outputs["constraint_coverage"]  # the evidence stays
            self.assertEqual((out["findings"]["changes"], len(out["failures"])), (1, 1))
            with open(out["file"]) as fh, open(out["report"]) as text:
                self.assertEqual(json.load(fh)["reference"], {"stage": "synth", "same_sdc": True})
                self.assertIn("Timing: estimate (placement), worst setup +1.250 ns, worst hold none", text.read())
        said = "\n".join(logs.output)
        self.assertEqual(said.count("gone/Q not found"), 1)  # not again at every stage

    def test_no_record_never_passes_a_policy(self):
        from sipath import coverage
        with tempfile.TemporaryDirectory() as td, self.assertLogs("sipath", "WARNING"):
            path = os.path.join(td, "c.json")
            broken = {"schema": 1, "sdc": {"file": "t.sdc"}, "error": "no such command"}
            quiet = self.ctx(td)
            coverage.finish(quiet, "cts", dict(broken), path)
            self.assertEqual(quiet.outputs["constraint_coverage"]["error"], "no such command")
            later = self.ctx(td, quiet)  # such a stage is no reference for the next one
            self.assertIsNone(coverage.finish(later, "route", self.record(td), os.path.join(td, "r.json"))["reference"])
            with self.assertRaisesRegex(coverage.CoverageError, "no coverage to judge: no such command"):
                coverage.finish(self.ctx(td, require=["clocks"]), "cts", dict(broken), path)
            with self.assertLogs("sipath", "WARNING") as logs:  # signoff with fail_on_violation: false
                coverage.finish(self.ctx(td, require=["clocks"]), "signoff", dict(broken), path, fail=False)
            self.assertIn("no coverage to judge", "\n".join(logs.output))
            gone = types.SimpleNamespace(parent=None, outputs={"constraint_coverage": {
                "stage": "synth", "file": os.path.join(td, "gone.json")}})
            with self.assertRaisesRegex(coverage.CoverageError, "synth record cannot be read"):
                coverage.finish(self.ctx(td, gone, require=["changes"]), "cts", self.record(td), path)
            os.remove(os.path.join(td, "synth_applied.coverage"))
            self.assertIn("error", coverage.parse("", os.path.join(td, "synth_applied.sdc"), os.path.join(td, "synth.sdc"),
                                                  {"clocks": [], "boundary": {}}))

    def test_an_sdc_is_read_the_same_without_the_helpers(self):
        from sipath.tools.openroad import tcl
        script = tcl.read_sdc("/d/t.sdc")
        self.assertIn("read_sdc /d/t.sdc", script)
        self.assertIn("catch {::flow_sdc_watch 1}", script)  # a script replayed outside a flow session
        self.assertIn("proc ::flow_sdc_watch", tcl.HELPERS)


class SynthesisWorkerBudget(unittest.TestCase):
    def test_internal_recipes_share_attempt_allocation(self):
        import threading
        import time
        from sipath.synth import _recipe_sweep
        for allocation, configured, maximum in [(1, 8, 1), (2, 8, 2), (8, 8, 6), (None, 2, 2)]:
            with self.subTest(allocation=allocation, configured=configured):
                ctx = types.SimpleNamespace(threads=allocation, job_threads=None,  # Ctx.threads: the scheduler's share
                    config=types.SimpleNamespace(threads=configured), metrics={})
                lock = threading.Lock()
                active, peak = 0, 0
                def recipe(number):
                    nonlocal active, peak
                    with lock:
                        active += 1
                        peak = max(peak, active)
                    time.sleep(0.01)
                    with lock:
                        active -= 1
                    return number * 2
                self.assertEqual(_recipe_sweep(ctx, list(range(8)), recipe), list(range(0, 16, 2)))
                self.assertLessEqual(peak, maximum)
                self.assertEqual(ctx.metrics["synth_recipe_workers"], maximum)


class ReleaseQualification(unittest.TestCase):
    def test_release_and_runtime_reject_partial_or_conflicting_precheck_inventory(self):
        from copy import deepcopy
        from pathlib import Path
        from sipath import toolchain as tc
        from sipath.tools.image_release import release_refs

        lock = tc.lock()
        for version in (1, 2):
            base = deepcopy(lock["images"]["sipath"])
            if version == 2:
                ihp = lock["pdks"]["ihp-sg13g2"]["version"]
                for record in base["qualified"].values():
                    record["record_version"] = 2
                    record["pdks"]["ihp-sg13g2"] = dict(version=ihp, locked=ihp, match=True, missing_libraries=[])
            rev = base["qualified"]["amd64"]["source_commit"]
            repo = base["ref"].split("@")[0]
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                for arch, record in base["qualified"].items():
                    (root / f"ref-{arch}.txt").write_text(record["image"])
                    _write_json(root / f"qualification-{arch}.json", record)
                self.assertEqual(len(release_refs(root, repo, rev)), 2)
                for arch, record in base["qualified"].items():
                    path = root / f"qualification-{arch}.json"
                    for edit in (lambda r: r.update(passed=["lvs"]),
                                 lambda r: r["passed"].remove("klayout_feol"),
                                 lambda r: r["skipped"].append("klayout_feol"),
                                 lambda r: r["passed"].append("lvs"),
                                 lambda r: r["passed"].append("unknown"),
                                 lambda r: r["passed"].append([]),
                                 lambda r: r.update(version=[]),
                                 lambda r: r.update(failed=["xor"])):
                        entry = deepcopy(base)
                        bad = entry["qualified"][arch]
                        edit(bad["openframe_precheck"])
                        self.assertFalse(tc.qualification_evidence(bad, bad["image"], entry["tools"]))
                        self.assertIsNone(tc.qualified_record(entry, "linux/" + arch))
                        _write_json(path, bad)
                        with self.assertRaises(ValueError):
                            release_refs(root, repo, rev)
                    _write_json(path, record)

    def test_duplicate_child_manifest_rejected_by_runtime_and_promotion(self):
        from pathlib import Path
        from sipath import toolchain as tc
        from sipath.tools.image_release import release_refs
        entry = tc.lock()["images"]["sipath"]
        amd, arm = (entry["qualified"][arch] for arch in ("amd64", "arm64"))
        for key in ("image", "digest", "runtime_image"):
            arm[key] = amd[key]
        arm["openframe_precheck"]["image"] = amd["image"]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for arch, r in entry["qualified"].items():
                self.assertTrue(tc.full_qualification(r, r["image"], "linux/" + arch, entry["tools"]))
                self.assertIsNone(tc.qualified_record(entry, "linux/" + arch))
                (root / f"ref-{arch}.txt").write_text(r["image"])
                _write_json(root / f"qualification-{arch}.json", r)
            with self.assertRaisesRegex(ValueError, "same child manifest"):
                release_refs(root, entry["ref"].split("@")[0], amd["source_commit"])

    def test_producer_release_and_runtime_agree_on_qualification(self):
        from copy import deepcopy
        from sipath import toolchain as tc
        entry = tc.lock()["images"]["sipath"]
        for arch, original in entry["qualified"].items():
            target = "linux/" + arch
            self.assertIs(tc.qualified_record(entry, target), original)
            self.assertTrue(tc.qualification_evidence(original, original["image"], entry["tools"]))
            for mutate in (lambda r: r["classes"].pop("LiveMcuDie"),
                           lambda r: r["classes"]["LiveRtl"].update(ok=False),
                           lambda r: r["classes"]["LiveOpenFrame"].update(skipped=1),
                           lambda r: r["classes"]["LiveSoftMacro"].update(tests=0),
                           lambda r: r["tool_mismatches"].update(yosys="wrong"),
                           lambda r: r.update(runtime_image="another"),
                           lambda r: r["tools"].update(yosys="wrong"),
                           lambda r: r["pdks"]["sky130A"].update(match=False),
                           lambda r: r["pdks"].pop("sky130A"),
                           lambda r: r["executables"].pop("openroad"),
                           lambda r: r["openframe_precheck"].update(passed="lvs")):
                changed = deepcopy(entry)
                record = changed["qualified"][arch]
                mutate(record)
                self.assertFalse(tc.qualification_evidence(record, original["image"], entry["tools"]))
                self.assertIsNone(tc.qualified_record(changed, target))
                self.assertFalse(tc.full_qualification(record, original["image"], target, entry["tools"],
                                                       original["source_commit"]))
            new = deepcopy(original)
            new["record_version"] = 2
            new["pdks"].pop("ihp-sg13g2", None)
            self.assertFalse(tc.qualification_evidence(new, new["image"], entry["tools"]))
            ihp = tc.lock()["pdks"]["ihp-sg13g2"]["version"]
            new["pdks"]["ihp-sg13g2"] = dict(version=ihp, locked=ihp, match=True, missing_libraries=[])
            self.assertTrue(tc.qualification_evidence(new, new["image"], entry["tools"]))
            new["source_commit"] = "f" * 40
            self.assertTrue(tc.full_qualification(new, new["image"], target, entry["tools"], "f" * 40))
            other = deepcopy(entry)
            other["qualified"][arch] = new
            self.assertIsNone(tc.qualified_record(other, target))  # mixed source revisions
            new.pop("record_version")
            self.assertFalse(tc.qualification_evidence(new, new["image"], entry["tools"]))

    def test_promotion_requires_matching_full_native_evidence(self):
        from pathlib import Path
        from sipath.tools.image_release import release_refs
        from sipath.toolchain import lock
        repo, rev = "ghcr.io/example/tools", lock()["images"]["sipath"]["qualified"]["amd64"]["source_commit"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            refs = []
            for arch, char in (("amd64", "a"), ("arm64", "b")):
                digest = "sha256:" + char * 64
                ref = repo + "@" + digest
                refs.append(ref)
                (root / f"ref-{arch}.txt").write_text(ref + "\n")
                record = lock()["images"]["sipath"]["qualified"][arch]
                record.update(image=ref, digest=digest, source_commit=rev, runtime_image=ref)
                record["openframe_precheck"]["image"] = ref
                report = root / f"qualification-{arch}.json"
                report.write_text(json.dumps(record))
            self.assertEqual(release_refs(root, repo, rev), refs)
            for changes in ({"suite": "quick"}, {"qualified": False}, {"image": refs[0]}, {"source_commit": "old"},
                            {"platform": "linux/amd64"}, {"digest": "sha256:" + "a" * 64}, {"openframe_precheck": None},
                            {"openframe_precheck": {"image": refs[0], "pass": True, "passed": ["lvs"]}},
                            {"openframe_precheck": {"image": ref, "pass": True, "passed": ["drc"]}},
                            {"classes": {"LiveOpenFrame": {"tests": 1, "skipped": 1, "ok": True}}}):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    report.write_text(json.dumps(dict(record, **changes)))
                    release_refs(root, repo, rev)
            report.unlink()
            with self.assertRaises(FileNotFoundError):
                release_refs(root, repo, rev)


class CrashBundles(unittest.TestCase):
    def test_replay_preserves_error_policy_and_redirects_outputs(self):
        """Execute generated replay Tcl, including names that need Tcl quoting."""
        from pathlib import Path
        from sipath.tools.openroad.forensics import replay_script
        import subprocess
        if not shutil.which('tclsh'):
            self.skipTest('tclsh unavailable')
        for prefix in ('replay [test] ', 'replay [test] } '):
            with tempfile.TemporaryDirectory(prefix=prefix) as td:
                old = str(Path(td) / 'attempt')
                Path(old).mkdir()
                original = Path(old) / 'output.txt'
                original.write_text('original')
                saved = Path(old, 'debug', 'input-parent.odb')
                saved.parent.mkdir()
                saved.write_text('checkpoint')
                history = [{'script': f'set f [open {tcl.q(str(saved))} r]; set db [read $f]; close $f', 'check': True},
                           {'script': 'if {$db ne "checkpoint"} { error WRONG_INPUT }', 'check': True},
                           {'script': 'error expected', 'check': False},
                           {'script': f'set f [open {tcl.q(str(original))} w]; puts $f replay; close $f', 'check': True},
                           {'script': 'error STOP_HERE', 'check': True},
                           {'script': f'file delete {tcl.q(str(original))}', 'check': True}]
                script = Path(td) / 'replay.tcl'
                script.write_text('proc set_thread_count {n} {}\n' + replay_script(history, old, 2, input_path=str(saved)))
                p = subprocess.run(['tclsh', str(script)], capture_output=True, text=True)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn('STOP_HERE', p.stderr)
                self.assertEqual(original.read_text(), 'original')
                outputs = list(Path(td).glob('replay-*/output.txt'))
                self.assertEqual(len(outputs), 1)
                self.assertEqual(outputs[0].read_text(), 'replay\n')

    def test_bundle_survives_session_death_and_is_not_selectable(self):
        from pathlib import Path
        from sipath.tools.openroad.forensics import pre_repair_bundle
        from sipath.session import SessionDied

        class Exports(FakeSession):
            def run(self, script, **kw):
                r = super().run(script, **kw)
                if script.startswith(('write_sdc ', 'write_guides ')):
                    Path(tcl.tcl_words(script)[1]).write_text('FAKE inspection artifact\n')
                return r

        for missing in (False, True):
            with self.subTest(missing_export=missing), tempfile.TemporaryDirectory() as td:
                factory = (lambda w: FakeSession(w)) if missing else (lambda w: Exports(w))
                d = Design('fake', 'fake', 'x.v', 'x.sdc', 'macro', floorplan_def='x.def')
                f = Flow(d, sky130hd('/p'), td, factory, validate_inputs=False)
                parent = f.step('parent', demo.fake_step()).selected
                def fail(ctx):
                    pre_repair_bundle(ctx, 'repair_design')
                    raise SessionDied('simulated native crash')
                with self.assertRaises(StepFailed):
                    f.step('crash', fail, parent=parent)
                a = f.attempts[-1]
                manifest = _read_json(a.outputs['pre_repair_bundle'])
                self.assertEqual(manifest['status'], 'incomplete' if missing else 'complete')
                self.assertIsNone(a.checkpoint)
                self.assertEqual(manifest['parent_checkpoint'], parent.checkpoint)
                if not missing:
                    self.assertIn('before.odb', manifest['files'])
                    self.assertIn('before.guide', manifest['files'])
                    root = Path(a.outputs['pre_repair_bundle']).parent
                    saved = root / manifest['replay_input']
                    self.assertEqual(saved.read_bytes(), Path(parent.checkpoint).read_bytes())
                    self.assertIn(saved.name, manifest['files'])
                    journal = (root / 'commands.json').read_text()
                    self.assertIn(str(saved), journal)
                    self.assertNotIn('/.load-', journal)
                    self.assertFalse(list(Path(a.dir).glob('.load-*')))
                    self.assertIn('simulated native crash', a.error)
                else:
                    self.assertIn('write_sdc produced no nonempty artifact', a.error)
                g = _read_json(os.path.join(td, 'graph.json'))
                self.assertEqual(g['attempts'][-1]['outputs']['pre_repair_bundle'], a.outputs['pre_repair_bundle'])
                with self.assertRaises(ValueError):
                    f.step('next', demo.fake_step(), parent=a)

    def test_bundle_refuses_a_changed_snapshot(self):
        from pathlib import Path
        from sipath.tools.openroad.forensics import pre_repair_bundle

        def corrupt(ctx):
            snapshot = Path(ctx.loaded_checkpoint[0])
            snapshot.chmod(0o600)
            snapshot.write_bytes(b"changed")
            pre_repair_bundle(ctx, "repair_design")

        with tempfile.TemporaryDirectory() as td:
            f = ResumeIntegrity().flow(td)
            self.addCleanup(f.close)
            parent = f.step("parent", demo.fake_step(delay=0)).selected
            with self.assertRaisesRegex(StepFailed, "replay input differs"):
                f.step("crash", corrupt, parent=parent)
            a = f.attempts[-1]
            self.assertEqual(_read_json(a.outputs["pre_repair_bundle"])["status"], "incomplete")
            self.assertFalse(list(Path(a.dir).glob(".load-*")))
            self.assertIsNone(a.checkpoint)

    def test_route_bundle_can_be_disabled(self):
        from sipath.steps.route import route_digital
        from sipath.tools.openroad import forensics
        ctx = types.SimpleNamespace(params={'crash_bundle': False, 'pin_access': False},
                                    design=types.SimpleNamespace(analog_nets=[], analog_supplies=[]),
                                    session=object(), pdk=object(), path=lambda x: x)
        with unittest.mock.patch('sipath.steps.route.heatmaps.schedule'), \
             unittest.mock.patch('sipath.steps.route.route_ops.set_routing_layers'), \
             unittest.mock.patch('sipath.steps.route.route_ops.global_route_digital'), \
             unittest.mock.patch('sipath.steps.route._global_route'), \
             unittest.mock.patch.object(forensics, 'pre_repair_bundle') as bundle, \
             unittest.mock.patch('sipath.steps.route.route_ops.repair_on_global_routes', side_effect=RuntimeError('stop')):
            with self.assertRaisesRegex(RuntimeError, 'stop'):
                route_digital(ctx)
            bundle.assert_not_called()


class AntennaRerouteLog(unittest.TestCase):
    """#35: each post-route antenna round records the nets the repair left without wires (and those of them
    without guides) and, when the re-route leaves any, names them in the failure and in the kept outputs."""

    def _ctx(self, wd):
        from types import SimpleNamespace
        return SimpleNamespace(session=FakeSession(wd), params={"iters": 4}, pdk=SimpleNamespace(diode_cell="d"),
                               metrics={"antenna_violations": 5}, outputs={},
                               path=lambda n: os.path.join(wd, n))

    def _run(self, wd, unwired, recovery_drc=0):
        from unittest import mock
        from sipath.steps import common
        from sipath.tools.openroad.session import Result
        ctx = self._ctx(wd)
        clean = Result(0, "", "[INFO DRT-0199]   Number of violations = 0.")
        self.recovery = mock.MagicMock(
            return_value=Result(0, "", f"[INFO DRT-0199]   Number of violations = {recovery_drc}."))
        with mock.patch.object(common.db, "unwired_nets", side_effect=unwired), \
             mock.patch.object(common.route_ops, "detailed_route_all_digital", return_value=clean), \
             mock.patch.object(common.route_ops, "route_nets", self.recovery), \
             mock.patch.object(common, "check_antennas", return_value=0), \
             mock.patch("sipath.wires.normalize"):
            try:
                return ctx, common.antenna_loop(ctx, 3), None
            except RuntimeError as e:
                return ctx, None, e

    def test_clean_round_is_recorded(self):
        wd = tempfile.mkdtemp()
        ctx, rounds, err = self._run(wd, [[("a", 3), ("b", 0)], []])
        self.assertIsNone(err)
        self.assertEqual(rounds, 1)
        e = ctx.outputs["antenna_log"][0]
        self.assertEqual((e["violations"], e["unwired_after_repair"], e["unwired_without_guides"],
                          e["unwired_after_route"]), (5, 2, ["b"], []))
        self.assertEqual(ctx.metrics["unrouted_nets"], 0)
        self.recovery.assert_not_called()
        self.assertNotIn("recovery", e)

    def test_nets_the_re_route_skipped_are_routed_again(self):
        wd = tempfile.mkdtemp()
        ctx, rounds, err = self._run(wd, [[("a", 3), ("b", 0)], [("b", 0)], []])
        self.assertIsNone(err)
        self.assertEqual(rounds, 1)
        self.assertEqual(self.recovery.call_args.args[1], ["b"])  # only the nets left without wires
        e = ctx.outputs["antenna_log"][0]
        self.assertEqual(e["unwired_after_route"], [["b", 0]])
        self.assertEqual(e["recovery"], {"nets": 1, "drc": 0, "unwired_after": []})
        self.assertEqual((ctx.metrics["unrouted_nets"], ctx.metrics["antenna_recovered_nets"]), (0, 1))

    def test_nets_left_unrouted_are_named(self):
        wd = tempfile.mkdtemp()
        ctx, _, err = self._run(wd, [[("a", 3), ("b", 0)], [("b", 0)], [("b", 2)]])
        self.assertIn("1 nets left unrouted after antenna re-route round 1 and its recovery route", str(err))
        self.assertIn("('b', 2)", str(err))
        self.assertIn("1 of them without guides", str(err))
        e = ctx.outputs["antenna_log"][0]
        self.assertEqual((e["unwired_after_route"], e["recovery"]["unwired_after"]), ([["b", 0]], [["b", 2]]))
        self.assertEqual((ctx.metrics["unrouted_nets"], ctx.metrics["antenna_recovered_nets"]), (1, 0))

    def test_a_recovery_route_with_violations_fails(self):
        wd = tempfile.mkdtemp()
        ctx, _, err = self._run(wd, [[("a", 3), ("b", 0)], [("b", 0)], []], recovery_drc=3)
        self.assertIn("3 DRC violations after the recovery route of 1 nets", str(err))
        self.assertEqual(ctx.outputs["antenna_log"][0]["recovery"]["drc"], 3)
        self.assertEqual(ctx.metrics["drc"], 3)


class TimingViews(unittest.TestCase):
    """#54: the per-corner Liberty models of a hardened macro: header PVT, arcs, and the order of corners."""

    @staticmethod
    def _model(d, name, clk_q, setup=0.1, extra=True):
        f = os.path.join(d, f"m__{name}.lib")
        arcs = (f'    pin("q") {{\n      direction : output;\n      timing() {{\n        related_pin : "clk";\n'
                f'        timing_type : rising_edge;\n        cell_rise(template_1) {{\n'
                f'          values("{clk_q:.5f},{clk_q + 0.1:.5f}");\n        }}\n'
                f'        cell_fall(template_1) {{\n          values("{clk_q:.5f},{clk_q + 0.2:.5f}");\n        }}\n'
                f'      }}\n    }}\n')
        if extra:
            arcs += ('    pin("d") {\n      timing() {\n        related_pin : "clk";\n        timing_type : setup_rising;\n'
                     f'        rise_constraint(scalar) {{\n          values("{setup:.5f}");\n        }}\n      }}\n'
                     '      timing() {\n        related_pin : "a";\n        timing_type : combinational;\n'
                     f'        cell_rise(scalar) {{\n          values("{clk_q / 2:.5f}");\n        }}\n      }}\n    }}\n')
        with open(f, "w") as fh:
            fh.write(f"library (m__{name}) {{\n  nom_process                    : 1.0;\n"
                     f"  nom_temperature                : 25.0;\n  nom_voltage                    : 1.80;\n"
                     f"  cell (m) {{\n{arcs}  }}\n}}\n")
        return f

    def _corners(self):
        return {"ff_min": {"process": "ff", "rc": "min", "pvt": {"nom_voltage": 1.95}},
                "tt_nom": {"process": "tt", "rc": "nom", "pvt": {"nom_voltage": 1.80}},
                "ss_max": {"process": "ss", "rc": "max", "pvt": {"nom_voltage": 1.60}}}

    def test_arcs_read_delay_tables_only(self):
        from sipath import timing_views
        with tempfile.TemporaryDirectory() as d:
            with open(self._model(d, "tt_nom", 1.0)) as fh:
                arcs = timing_views.delay_arcs(fh.read())
        self.assertEqual(arcs[("q", "clk", "rising_edge", "", "cell_rise")], [1.0, 1.1])
        self.assertEqual(arcs[("d", "a", "combinational", "", "cell_rise")], [0.5])
        self.assertEqual(len(arcs), 3)  # the setup constraint is not a delay

    def test_ordered_models_pass(self):
        from sipath import timing_views
        with tempfile.TemporaryDirectory() as d:
            m = {c: self._model(d, c, t) for c, t in (("ff_min", 0.75), ("tt_nom", 1.13), ("ss_max", 2.16))}
            self.assertEqual(timing_views.check_models(m, self._corners()), [])

    def test_issue_54_pattern_fails(self):
        """ff about equal to ss, tt between tt and ss: the models #54 reported."""
        from sipath import timing_views
        with tempfile.TemporaryDirectory() as d:
            m = {c: self._model(d, c, t) for c, t in (("ff_min", 2.102), ("tt_nom", 1.533), ("ss_max", 2.157))}
            problems = timing_views.check_models(m, self._corners())
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("ff_min slower than tt_nom on 3 arc(s)", problems[0])
        self.assertIn("clk -> q (rising_edge, cell_fall): 2.102 vs 1.533 ns", problems[0])

    def test_missing_arcs_and_unordered_corners(self):
        from sipath import timing_views
        cs = dict(self._corners(), ff_max={"process": "ff", "rc": "max", "pvt": {"nom_voltage": 1.95}})
        with tempfile.TemporaryDirectory() as d:
            m = {"ff_min": self._model(d, "ff_min", 0.75), "tt_nom": self._model(d, "tt_nom", 1.13, extra=False),
                 "ss_max": self._model(d, "ss_max", 2.16), "ff_max": self._model(d, "ff_max", 1.5)}
            problems = timing_views.check_models(m, cs)
        self.assertTrue(any(p.startswith("tt_nom: 1 arc(s) the other corners have are missing") for p in problems))
        # ff_max (max interconnect) is not ordered against tt_nom (nom); it is against ss_max
        self.assertFalse(any("ff_max slower" in p for p in problems), problems)

    @staticmethod
    def _clock_model(d, name, gated, ordinary):
        """#57's macro: two clock outputs whose opposite-edge (rising_edge) arc crosses zero, plus ordinary arcs."""
        def table(vals):
            return '"' + ",".join(f"{v:.5f}" for v in vals) + '"'
        body = ""
        for pin, vals in gated.items():
            body += (f'    pin("{pin}") {{\n      timing() {{\n        related_pin : "clk_x";\n'
                     f'        timing_type : rising_edge;\n        cell_fall(template_1) {{\n'
                     f'          values({table(vals)});\n        }}\n      }}\n'
                     f'      timing() {{\n        related_pin : "clk_x";\n        timing_type : falling_edge;\n'
                     f'        cell_fall(template_1) {{\n          values({table([v + 1 for v in ordinary])});\n'
                     f'        }}\n      }}\n    }}\n')
        body += (f'    pin("q") {{\n      timing() {{\n        related_pin : "clk_x";\n        timing_type : rising_edge;\n'
                 f'        cell_rise(template_1) {{\n          values({table(ordinary)});\n        }}\n      }}\n    }}\n')
        f = os.path.join(d, f"c__{name}.lib")
        with open(f, "w") as fh:
            fh.write(f"library (c__{name}) {{\n  cell (c) {{\n{body}  }}\n}}\n")
        return f

    def test_issue_57_zero_crossing_arcs_left_out_of_the_order(self):
        from sipath import timing_views
        gated = {"ff_min": {"clk_12m": [-0.07249, -0.06874, -0.05956, -0.03916, 0.00272, 0.10685, 0.41208],
                            "clk_sys": [-0.00311, 0.00167, 0.01343, 0.03920, 0.09125, 0.20562, 0.51388]},
                 "tt_nom": {"clk_12m": [-0.10560, -0.10019, -0.08786, -0.06281, -0.01273, 0.10285, 0.41987],
                            "clk_sys": [-0.00636, 0.00144, 0.01894, 0.05384, 0.11898, 0.25282, 0.58140]},
                 "ss_max": {"clk_12m": [-0.19816, -0.18597, -0.15598, -0.09109, 0.05321, 0.45488, 1.76139],
                            "clk_sys": [-0.01510, 0.00473, 0.05081, 0.14475, 0.33305, 0.77891, 2.13245]}}
        ordinary = {"ff_min": [0.4, 0.5], "tt_nom": [0.6, 0.7], "ss_max": [1.1, 1.3]}
        with tempfile.TemporaryDirectory() as d:
            m = {c: self._clock_model(d, c, gated[c], ordinary[c]) for c in gated}
            left = []
            self.assertEqual(timing_views.check_models(m, self._corners(), left_out=left), [])
            self.assertEqual(len(left), 2, left)
            self.assertTrue(all("(rising_edge, cell_fall)" in x and "entry <= 0" in x for x in left), left)
            # ordinary arcs whose ff value exceeds tt still fail (q, and the two falling_edge arcs built from it)
            m["ff_min"] = self._clock_model(d, "ff_min", gated["ff_min"], [0.65, 0.5])
            problems = timing_views.check_models(m, self._corners())
            self.assertTrue(any(p.startswith("ff_min slower than tt_nom on 3 arc(s)") for p in problems), problems)

    def test_corner_order_skip_patterns(self):
        from sipath import timing_views
        with tempfile.TemporaryDirectory() as d:
            m = {c: self._model(d, c, t) for c, t in (("ff_min", 2.102), ("tt_nom", 1.533), ("ss_max", 2.157))}
            left = []
            self.assertEqual(timing_views.check_models(m, self._corners(), skip=["q", "a"], left_out=left), [])
            self.assertEqual(len(left), 3)
            self.assertTrue(all("matches" in x for x in left), left)

    def test_header_pvt_set_from_the_corner_liberty(self):
        from sipath import timing_views
        with tempfile.TemporaryDirectory() as d:
            lib = os.path.join(d, "cells__ss_100C_1v60.lib")
            with open(lib, "w") as fh:
                fh.write("library (cells) {\n  nom_process : 1.0;\n  nom_temperature : 100.0;\n  nom_voltage : 1.60;\n}\n")
            m = self._model(d, "ss_max", 2.0)
            pvt = timing_views.nominal_pvt(lib)
            self.assertEqual(pvt, {"nom_process": 1.0, "nom_temperature": 100.0, "nom_voltage": 1.6})
            timing_views.set_nominal_pvt(m, pvt)
            self.assertEqual(timing_views.nominal_pvt(m), pvt)
            with open(m) as fh:
                self.assertEqual(fh.read().count("nom_voltage"), 1)

    def test_characterization_opens_feedback_before_reading_the_spef(self):
        from sipath.tools.openroad import tcl
        from sipath.tools.openroad.ops.finish import load_one_corner
        for cuts in ([], ["u_mux/A"]):
            commands = []
            session = types.SimpleNamespace(run=commands.append)
            with unittest.mock.patch.object(tcl, "load_checkpoint", return_value="load checkpoint"):
                load_one_corner(session, None, types.SimpleNamespace(timing_loop_cuts=cuts),
                                "design.odb", None, "corner.spef")
            self.assertEqual("::flow_cut_loops" in commands, bool(cuts))
            if cuts:
                self.assertLess(commands.index("load checkpoint"), commands.index("::flow_cut_loops"))
                self.assertTrue(commands[-1].startswith("::flow_read_spef"))

    def test_views_write_each_corner_in_its_own_session(self):
        """No -scene: a session per corner, loaded with that corner alone."""
        import inspect
        from sipath.steps import finish
        from sipath.tools.openroad import tcl
        src = inspect.getsource(finish.corner_models)
        self.assertIn("OpenRoadSession(", src)
        self.assertNotIn("-scene", inspect.getsource(finish.views))
        self.assertIn("corners", inspect.signature(tcl.load_checkpoint).parameters)


class ForeignLayouts(unittest.TestCase):
    """#113: a design may start from another flow's routed database (``layout``), judged by extract and signoff,
    and signoff has a second LVS engine (Magic extraction, Netgen comparison)."""

    def design(self, **kw):
        base = dict(name="t", top="t", netlist="t.v", sdc="t.sdc", mode="macro", core_utilization=0.4)
        return Design(**{**base, **kw})

    def test_a_layout_starts_at_routing_and_defaults_to_extract_and_signoff(self):
        from types import SimpleNamespace
        from sipath import designfile
        d = self.design(layout="final.odb")
        self.assertEqual(d.root_capabilities(), {"netlist", "floorplan", "power_grid", "placed", "clock_tree", "routed"})
        self.assertEqual(self.design().root_capabilities(), {"netlist"})
        self.assertEqual(self.design(netlist=None, rtl=["x.v"]).root_capabilities(), set())
        decks = SimpleNamespace(signoff={"drc_deck": "d"})
        self.assertEqual([s["step"] for s in designfile.default_flow(d, decks)], ["extract", "signoff"])
        self.assertEqual([s["step"] for s in designfile.default_flow(d, SimpleNamespace(signoff={}))], ["extract"])
        self.assertIn("final.odb", d.input_files())  # fingerprinted: another layout is another run
        # extract and signoff find what they need in the layout; placement does not (it is routed already)
        self.assertEqual(designfile.flow_problems(d, [{"step": "extract"}, {"step": "signoff"}]), [])
        self.assertEqual(designfile.flow_problems(self.design(), [{"step": "extract"}]) != [], True)
        problems = []
        try:
            self.design(layout="final.odb", netlist=None, rtl=["x.v"]).validate()
        except Exception as e:  # MissingInput lists every problem
            problems = str(e)
        self.assertIn("layout starts from a routed database", problems)

    def test_the_root_load_reads_the_layout_past_cts(self):
        from types import SimpleNamespace
        from unittest import mock
        from sipath.tools.openroad import tcl
        from sipath.tools.openroad.checkpoint import OpenRoadCheckpoints
        ran = []
        session = SimpleNamespace(run=ran.append)
        d = self.design(layout="/x/final.odb")
        with mock.patch.object(tcl, "load_checkpoint", return_value="read_db {/x/final.odb}") as lc, \
                mock.patch.object(tcl, "load_root") as lr:
            OpenRoadCheckpoints().load(session, SimpleNamespace(), d, None)
        lr.assert_not_called()
        self.assertEqual(lc.call_args.args[2], "/x/final.odb")
        self.assertIn("::flow_set_flag flow_post_cts", ran[0])
        self.assertIn("set_propagated_clock [all_clocks]", ran[0])
        with mock.patch.object(tcl, "load_root", return_value="link") as lr:
            OpenRoadCheckpoints().load(session, SimpleNamespace(), self.design(), None)
        lr.assert_called_once()

    def test_netgen_verdict(self):
        from sipath.tools import netgen
        ok = "Cell pin lists are equivalent.\nFinal result: \nCircuits match uniquely.\n"
        self.assertEqual(netgen.result(ok), {"match": True, "reason": None})
        bad = "Final result: \nNetlists do not match.\nPort matching may fail to disambiguate symmetries.\n"
        self.assertEqual(netgen.result(bad), {"match": False, "reason": "Netlists do not match."})
        props = "Final result: \nCircuits match uniquely.\nProperty errors were found.\n"
        self.assertEqual(netgen.result(props), {"match": False, "reason": "device properties differ"})
        self.assertEqual(netgen.result("Netgen 1.5 ...\n")["reason"], "Netgen gave no final result")
        # an earlier subcircuit's result is not the verdict: the last "Final result" is
        self.assertFalse(netgen.result("Final result: \nCircuits match uniquely.\n" + bad)["match"])
        script = netgen.compare_script("/w/l.spice", ["/p/cells.spice"], "/w/t.pwr.v", "t", "/p/setup.tcl", "/w/r")
        self.assertIn("readnet spice {/p/cells.spice} $source", script)
        self.assertIn('lvs "$layout t" "$source t" {/p/setup.tcl} {/w/r} -json', script)
        ext = netgen.extract_script("/w/t.gds", "t", "/w/x", "/w/x/t.spice")
        for line in ("gds read {/w/t.gds}", "extract no capacitance", "ext2spice lvs", "ext2spice -o {/w/x/t.spice} t.ext"):
            self.assertIn(line, ext)

    def test_lvs_netgen_is_an_opt_in_check_and_a_check_step(self):
        from sipath import params, signoff
        self.assertIn("lvs_netgen", params.SIGNOFF_OPTIONAL)
        self.assertNotIn("lvs_netgen", params.SIGNOFF_CHECKS)  # not run unless asked
        self.assertIn("lvs_netgen", signoff.ALL_CHECKS)
        self.assertEqual(params.CHECK_STEPS["lvs_netgen"], ("lvs_netgen",))
        from sipath.steps import STEPS
        self.assertIn("gds", STEPS["lvs_netgen"].provides)  # it streams the GDS it extracts
        pdk = load_pdk("sky130A") if os.path.isdir(os.path.expanduser("~/.ciel/sky130A")) else None
        if pdk is not None:
            self.assertTrue(pdk.signoff["netgen_setup"].endswith("libs.tech/netgen/sky130A_setup.tcl"))
            self.assertIn(pdk.signoff["netgen_setup"], pdk.files())


class FlowComparison(unittest.TestCase):
    """#113: bench/flow_compare.py gives every flow the same settings and judges each layout the same way."""

    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    def setUp(self):
        sys.path.insert(0, os.path.join(self.ROOT, "bench"))

    def test_workloads_load_with_their_inputs(self):
        import flow_compare as fc
        for name in ("gcd8", "aes"):
            w = fc.load_workload(name)
            for p in w["rtl"] + [w["sdc"]]:
                self.assertTrue(os.path.isfile(p), p)
            for k in ("top", "clock_port", "clock_period_ns", "core_utilization", "core_margin_um", "max_route_layer",
                      "is_core", "timeout_s"):
                self.assertIn(k, w, (name, k))
        aes = fc.load_workload("aes")
        self.assertTrue(os.path.isfile(aes["tuned"]["orfs"]["FASTROUTE_TCL"]))
        self.assertEqual(aes["top"], "aes_cipher_top")
        self.assertTrue(os.path.isfile(os.path.join(self.ROOT, "bench", "workloads", "aes", "rtl", "LICENSE")))

    def test_librelane_margins_round_to_rows_and_sites(self):
        import flow_compare as fc
        self.assertEqual(fc.lib_margins(6.0), {"TOP_MARGIN_MULT": 2, "BOTTOM_MARGIN_MULT": 2, "LEFT_MARGIN_MULT": 13,
                                               "RIGHT_MARGIN_MULT": 13})
        self.assertEqual(fc.lib_margins(0.1)["TOP_MARGIN_MULT"], 1)

    def test_sipath_bench_uses_and_records_the_workload_reset(self):
        from pathlib import Path
        from unittest.mock import patch
        import yaml
        import flow_compare as fc
        for workload in ("aes", "aes_8ns", "gcd8"):
            w = fc.load_workload(workload)
            w["tuned"].setdefault("sipath", {})["step_defaults"] = {"synth": {"abc": "area_map"}}
            for cfg in ("default", "tuned"):
                with self.subTest(workload=workload, cfg=cfg), tempfile.TemporaryDirectory() as td:
                    graph_dir = Path(td, "run")
                    graph_dir.mkdir()
                    eq = {"result": "equivalent", "method": "induction", "base": {"reset": "rst=0"}}
                    if cfg == "tuned":
                        eq = {"result": "inconclusive (timeout)", "depth": 10, "reset": "rst=0"}
                    if workload == "gcd8":
                        eq = {"result": "skipped"}
                    graph = {"head": "synth.0", "attempts": [
                        {"id": "synth.0", "step": "synth", "outputs": {"equiv": eq}},
                        {"id": "synth.1", "step": "synth", "outputs": {"equiv": {"result": "other"}}}]}
                    graph["attempts"][0].update(id="map.0", step="map")
                    selected = {"id": "audit.0", "step": "audit", "parent": "map.0", "checkpoint": "best.odb",
                                "outputs": {"check_only": "signoff", "gds": "best.gds", "verilog": "best.v",
                                            "signoff": "best.json"}}
                    graph["attempts"].extend([selected, dict(selected, id="signoff.2", step="signoff",
                                                           parent="synth.1", checkpoint="discarded.odb")])
                    graph["head"] = selected["id"]
                    (graph_dir / "graph.json").write_text(json.dumps(graph))
                    with patch.object(fc.subprocess, "Popen") as run, patch.object(fc, "tools_image", return_value="img"):
                        run.return_value.wait.return_value = 0
                        result = fc.run_sipath(w, cfg, td, {"cpus": 1, "memory": "2g", "timeout": 10}, "linux/arm64")
                    defaults = yaml.safe_load(Path(result["config_file"]).read_text())["step_defaults"]
                    params = defaults.get("synth", {})
                    self.assertEqual(params.get("equiv_reset"), None if workload == "gcd8" else "rst:0")
                    self.assertEqual(params.get("abc"), "area_map" if cfg == "tuned" else None)
                    self.assertFalse(defaults["signoff"]["fail_on_violation"])
                    proof = result["equivalence"]
                    self.assertEqual((proof["attempt"], proof["result"]), ("map.0", eq["result"]))
                    self.assertEqual((result["gds"], result["odb"], result["netlist"]), ("best.gds", "best.odb", "best.v"))
                    self.assertEqual(proof["reset"], None if workload == "gcd8" else "rst=0")
                    self.assertEqual(proof["method"], None if workload == "gcd8" else
                                     ("bounded" if cfg == "tuned" else "induction"))

    def test_benchmark_preserves_proof_scope_from_graph_to_table(self):
        from pathlib import Path
        from unittest.mock import patch
        import flow_compare as fc
        from bench.tables import _equivalence
        from sipath import verdict
        for unit, count, samples, wanted in (("cycles", 10, 10, "inconclusive"),
                                             ("samples", 20, None, "inconclusive"),
                                             ("samples", 20, 20, "bounded (20 samples)")):
            with self.subTest(unit=unit, samples=samples), tempfile.TemporaryDirectory() as td:
                eq = dict(result=f"equivalent for {count} {unit} from reset", method="bounded", depth=10,
                          clocks={"model": verdict.CLOCK_MODEL, "domains": ["core", "bus"]})
                if samples is not None:
                    eq["samples"] = samples
                fixture = Verdict()
                graph = fixture.chain(td, eq, fixture.signoff(td, "physical"))
                graph["verification"] = verdict.verify(graph)
                root = Path(td, "run")
                root.mkdir()
                _write_json(root / "graph.json", graph)
                with patch.object(fc.subprocess, "Popen") as proc, patch.object(fc, "tools_image", return_value="img"):
                    proc.return_value.wait.return_value = verdict.exit_code(graph["verification"])
                    out = fc.run_sipath(fc.load_workload("gcd8"), "default", td,
                                        {"cpus": 1, "memory": "2g", "timeout": 10}, "linux/amd64")
                self.assertEqual(out["exit"], 0 if samples == 20 else 3)
                proof = out["equivalence"]
                self.assertEqual(proof["clocks"], eq["clocks"])
                self.assertEqual(proof["depth"], 10)
                self.assertEqual(proof.get("samples"), samples)
                self.assertEqual(_equivalence(out), wanted)
                # A legacy record with no structured verdict still has the bound.
                proof.pop("status")
                self.assertEqual(_equivalence(out), _equivalence({"equivalence": eq}))

    def test_median_core_hours_uses_each_runs_budget(self):
        from pathlib import Path
        import flow_compare as fc
        runs = [(100, 2, False), (300, 8, False), (9999, 32, True)]
        for samples, expected in ((runs, "0.36"), (runs[::-1], "0.36"), (runs[-1:], "–"),
                                  ([(0, 2, False)], "0.00")):
            with tempfile.TemporaryDirectory() as td:
                for i, (wall, cpus, timeout) in enumerate(samples):
                    folder = Path(td, "test", "default", f"sipath.{i}")
                    folder.mkdir(parents=True)
                    record = {"workload": "test", "config": "default", "flow": "sipath", "budget": {"cpus": cpus},
                              "flow_result": {"wall_s": wall, "timed_out": timeout}, "pass": False, "judge": {}}
                    (folder / "record.json").write_text(json.dumps(record))
                self.assertEqual(fc.summary(td).splitlines()[-1].split("|")[8].strip(), expected)

    def test_the_scorecard_counts_passes_and_timeouts(self):
        import flow_compare as fc
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)

        def rec(flow, n, wall, ok, timed_out=False):
            p = os.path.join(d, "w", "default", f"{flow}.{n}")
            os.makedirs(p)
            j = {"pass": ok, "drc": 0, "lvs_klayout": True, "lvs_netgen": True, "antenna": 0, "setup_wns_ns": 0.1,
                 "hold_whs_ns": 0.05, "drv_slew": 0, "drv_cap": 0, "drv_fanout": 0, "cell_area_um2": 100.0,
                 "wirelength_um": 1000, "power_total_w": 1e-3}
            with open(os.path.join(p, "record.json"), "w") as f:
                json.dump({"workload": "w", "config": "default", "flow": flow, "budget": {"cpus": 12}, "pass": ok,
                           "flow_result": {"wall_s": wall, "timed_out": timed_out}, "judge": j}, f)
        rec("orfs", 0, 100, True)
        rec("orfs", 1, 140, False)
        rec("orfs", 2, 9999, False, timed_out=True)
        row = [r for r in fc.summary(d).splitlines() if "| orfs |" in r][0].split("|")
        self.assertEqual([c.strip() for c in row[4:9]], ["3", "1", "120", "40", "0.40"])  # timeout: no wall

    def test_a_rerun_adds_a_run_and_keeps_the_ones_recorded(self):
        import contextlib
        import io
        from unittest import mock
        import flow_compare as fc
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        walls = iter([111.0, 222.0, 333.0])

        def no_layout(w, cfg, run_dir, budget, plat):  # a failed run: the judge is not started
            return {"exit": 1, "wall_s": next(walls), "timed_out": False, "gds": None, "odb": None, "netlist": None}
        base = os.path.join(d, "gcd8", "default")
        os.makedirs(os.path.join(base, "sipath.1"))  # unfinished (no record): never reused, numbers go on after it
        rtl = os.path.join(d, "gcd8.v")
        with open(rtl, "w") as f:
            f.write("module gcd8; endmodule\n")
        w = {"name": "gcd8", "path": rtl, "rtl": [rtl], "sdc_source": rtl}  # no PDK needed: numbering only
        with mock.patch.dict(fc.RUNNERS, {"sipath": no_layout}), mock.patch.object(fc, "judge") as judge, \
                mock.patch.object(fc, "load_workload", lambda name: dict(w)), \
                mock.patch.object(fc, "common_sdc", lambda w, out: rtl), \
                mock.patch.object(fc, "_pdk_release", lambda: None), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fc.main(["gcd8", "--flows", "sipath", "--out", d]), 1)
            self.assertEqual(fc.main(["gcd8", "--flows", "sipath", "--out", d, "--repeat", "2"]), 1)
            judge.assert_not_called()
            self.assertEqual(sorted(os.listdir(base)), ["sipath.1", "sipath.2", "sipath.3", "sipath.4"])
            self.assertFalse(os.listdir(os.path.join(base, "sipath.1")))
            rec = {n: json.load(open(os.path.join(base, f"sipath.{n}", "record.json"))) for n in (2, 3, 4)}
            self.assertEqual({n: (r["repeat"], r["flow_result"]["wall_s"]) for n, r in rec.items()},
                             {2: (2, 111.0), 3: (3, 222.0), 4: (4, 333.0)})
            # --judge-only judges recorded runs again, in place: each one named, and only recorded ones
            self.assertEqual(fc.main(["gcd8", "--flows", "sipath", "--out", d, "--judge-only", "--run", "1"]), 2)
            self.assertEqual(fc.main(["gcd8", "--flows", "sipath", "--out", d, "--run", "2"]), 2)
            self.assertEqual(fc.main(["gcd8", "--flows", "sipath", "--out", d, "--judge-only", "--run", "2,4"]), 1)
            with mock.patch.object(fc, "one", wraps=fc.one) as rejudge:  # all recorded runs: not the unfinished one
                self.assertEqual(fc.main(["gcd8", "--flows", "sipath", "--out", d, "--judge-only"]), 1)
            self.assertEqual([c.args[3] for c in rejudge.call_args_list], [2, 3, 4])
            self.assertEqual(fc.run_numbers(base, "sipath"), [1, 2, 3, 4])
            self.assertEqual(json.load(open(os.path.join(base, "sipath.4", "record.json")))["flow_result"]["wall_s"],
                             333.0)

    def test_scorecard_separates_layout_pass_and_producer_status(self):
        from pathlib import Path
        import contextlib
        import io
        import flow_compare as fc
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td, "gcd8", "default", "sipath.0")
            folder.mkdir(parents=True)
            record = {"workload": "gcd8", "config": "default", "flow": "sipath", "budget": {"cpus": 2},
                      "pass": True, "judge": {}, "flow_result": {"wall_s": 1, "exit": 3,
                      "equivalence": {"result": "inconclusive (timeout)"}}}
            (folder / "record.json").write_text(json.dumps(record))
            text = fc.summary(td)
            self.assertIn("layout passed", text)
            self.assertIn("producer exit | producer equivalence", text)
            self.assertIn("| 3 | inconclusive (timeout) |", text)
            output = io.StringIO()
            with contextlib.redirect_stdout(output), unittest.mock.patch.object(fc, "common_sdc", return_value="x"):
                rc = fc.main(["gcd8", "--out", td, "--judge-only", "--flows", "sipath"])
            self.assertEqual(rc, 1)
            self.assertIn("Historical scorecard", output.getvalue())

    def test_the_scorecard_counts_violations_as_the_verdict_does(self):
        import flow_compare as fc
        m = {"drv_slew": 491, "drv_cap": 0, "drv_fanout": 0}  # the extraction step's count
        self.assertEqual(fc.signoff_drv({"timing": {"drv_slew": 494, "drv_cap": 0, "drv_fanout": 0}}, m),
                         {"drv_slew": 494, "drv_cap": 0, "drv_fanout": 0})
        self.assertEqual(fc.signoff_drv({}, m), m)

    def test_replay_preserves_producer_digests_and_prior_judgment(self):
        import flow_compare as fc
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            run = Path(td, "gcd8", "default", "sipath.0")
            run.mkdir(parents=True)
            files = {key: str(run / key) for key in ("gds", "odb", "netlist")}
            for path in files.values():
                Path(path).write_bytes(b"original")
            digests = {k: fc.sha256(p) for k, p in files.items()}
            record = run / "record.json"
            old = {"pass": True, "inputs": {"sdc_sha256": "before"}}
            _write_json(record, {"flow_result": {**files, "exit": 0, "wall_s": 1},
                                 "outputs": digests, "pass": True, "judge": old})
            saved = record.read_bytes()
            sdc = Path(td, "new.sdc")
            sdc.write_text("create_clock -period 5 clk")
            def replay():
                return fc.one({"name": "gcd8", "sdc": str(sdc)}, "sipath", "default", 0, td, {}, "linux/amd64", True)
            with patch.object(fc, "judge", return_value={"pass": True}) as judge:
                for key, path in files.items():
                    Path(path).write_bytes(b"tampered")
                    result = replay()
                    self.assertFalse(result["pass"])
                    self.assertIn(key, result["judge"]["reason"])
                    self.assertEqual(record.read_bytes(), saved)
                    Path(path).write_bytes(b"original")
                judge.assert_not_called()
                new = replay()
                judge.assert_called_once()
                self.assertTrue(new["pass"])
                self.assertEqual(new["outputs"], digests)
                self.assertEqual(new["judge_history"], [old])
                self.assertEqual(new["judge"]["provenance"]["sdc_sha256"], fc.sha256(sdc))
                self.assertNotEqual(Path(judge.call_args.args[2]), run)

    def test_a_workload_sets_the_clock_period_of_the_sdc_it_reuses(self):
        import flow_compare as fc
        source = "set clk_period 3.6 ;# ns\ncreate_clock -period $clk_period"
        self.assertEqual(fc.with_clock_period(source, 8.0, "x"), source)
        self.assertEqual(fc.with_clock_period(source, 8.0, "x", "clk_period"), source.replace("3.6", "8"))
        for invalid in ("create_clock -period 10.0 [get_ports clk]", "set clk_period [expr {4 * 2}]", source + "\n" + source):
            with self.assertRaisesRegex(SystemExit, "exactly one standalone numeric"):
                fc.with_clock_period(invalid, 8.0, "x", "clk_period")
        w = fc.load_workload("aes_8ns")
        self.assertEqual(w["clock_period_variable"], "clk_period")
        self.assertEqual((w["clock_period_ns"], os.path.basename(w["sdc_source"])), (8.0, "constraint.sdc"))
        self.assertTrue(all(os.path.isfile(p) for p in w["rtl"] + [w["tuned"]["orfs"]["FASTROUTE_TCL"]]))

    def test_judge_requires_endpoint_evidence_and_either_lvs_match(self):
        import flow_compare as fc
        self.assertIn("unconstrained", fc.JUDGE_REQUIRED)
        good = dict(checks=fc.JUDGE_CHECKS, required=fc.JUDGE_REQUIRED, failures=["lvs: mismatch"],
                    timing={"unconstrained": []}, lvs={"match": False}, lvs_netgen={"match": True})
        self.assertEqual(fc.judge_blocking(good), [])
        self.assertEqual(fc.judge_blocking(dict(good, lvs={"match": True}, lvs_netgen={"match": False},
                                                failures=["lvs_netgen: mismatch"])), [])
        for change in ({"timing": {"unconstrained": ["result[0]"]}}, {"timing": {}},
                       {"failures": ["unconstrained: 8 endpoints"]},
                       {"required": [c for c in fc.JUDGE_REQUIRED if c != "unconstrained"]},
                       {"checks": []}, {"lvs_netgen": {"match": False}}, {"lvs_netgen": {"match": "false"}}):
            with self.subTest(change=change):
                self.assertTrue(fc.judge_blocking({**good, **change}))

    def test_the_judge_checks_the_clock_the_sdc_actually_declares(self):
        """#125: the period a row advertises must be the period of the clock on its clock port, after the SDC is
        evaluated. A rewritten but unused ``set clk_period`` with a literal 10 ns clock fails a 4 ns row."""
        import flow_compare as fc
        port = lambda n: [{"name": n, "port": True}]
        unused_variable = [{"name": "clk", "period_ns": 10.0, "sources": port("clk")}]
        r = fc.clock_check(unused_variable, "clk", 4.0)
        self.assertEqual(r["problem"], "clock clk on port clk has a period of 10 ns; the workload's is 4 ns")
        self.assertNotIn("effective", r)
        literal = [{"name": "clk", "period_ns": 4.0, "sources": port("clk")}]
        self.assertEqual(fc.clock_check(literal, "clk", 4.0)["effective"], {"name": "clk", "period_ns": 4.0})
        aes = [{"name": "clk", "period_ns": 8.0, "sources": port("clk")},
               {"name": "vclk_clk", "period_ns": 8.0, "sources": []}]  # ORFS's virtual I/O clock
        r = fc.clock_check(aes, "clk", 8.0)
        self.assertEqual((r["effective"]["name"], r["others"]),
                         ("clk", [{"name": "vclk_clk", "period_ns": 8.0, "sources": []}]))
        self.assertIn("problem", fc.clock_check(aes, "clk", 3.6))
        self.assertEqual(fc.clock_check([], "clk", 4.0)["problem"], "the signoff recorded no evaluated clocks")
        self.assertEqual(fc.clock_check(None, "clk", 4.0)["problem"], "the signoff recorded no evaluated clocks")
        other = [{"name": "c2", "period_ns": 4.0, "sources": port("clk2")},
                 {"name": "cpin", "period_ns": 4.0, "sources": [{"name": "u1/Q", "port": False}]}]
        self.assertEqual(fc.clock_check(other, "clk", 4.0)["problem"], "no clock on port clk")
        two = literal + [{"name": "clk_fast", "period_ns": 2.0, "sources": port("clk")}]
        self.assertEqual(fc.clock_check(two, "clk", 4.0)["problem"], "2 clocks on port clk: clk 4 ns, clk_fast 2 ns")

    def test_each_flow_s_own_timing_is_read_beside_the_judge_s(self):
        import flow_compare as fc
        self.assertEqual(fc._by_process({"tt_nom": {"wns": 0.2}, "tt_max": {"wns": 0.1}, "ss_max": {"wns": -2.0},
                                         "ff_min": {"wns": None}}, "wns"), {"tt": 0.1, "ss": -2.0})
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        os.makedirs(os.path.join(d, "runs", "bench", "final"))
        with open(os.path.join(d, "runs", "bench", "final", "metrics.json"), "w") as f:
            json.dump({"timing__setup__ws__corner:nom_tt_025C_1v80": -1.8,
                       "timing__setup__ws__corner:max_tt_025C_1v80": -2.0,
                       "timing__setup__ws__corner:max_ss_100C_1v60": -6.3, "timing__setup__ws": -6.3,
                       "timing__hold__ws__corner:min_ff_n40C_1v95": 0.28}, f)
        own = fc.own_report("librelane", {}, d)
        self.assertEqual(own["setup_wns_by_process"], {"tt": -2.0, "ss": -6.3})
        self.assertEqual(own["hold_whs_by_process"], {"ff": 0.28})
        rep = os.path.join(d, "orfs", "logs", "sky130hd", "w", "base")
        os.makedirs(rep)
        with open(os.path.join(rep, "6_report.json"), "w") as f:
            json.dump({"finish__timing__setup__ws": -0.167, "finish__timing__hold__ws": 0.44}, f)
        self.assertEqual(fc.own_report("orfs", {}, d)["setup_wns_by_process"], {"tt": -0.167})
        self.assertEqual(fc.own_report("sipath", {"odb": os.path.join(d, "none", "x.odb")}, d), {"source": None})


class AntennaRatio(unittest.TestCase):
    """antenna_repair: false leaves the violations; signoff reports the worst ratio against its limit."""
    REPORT = """Net: n1
  Pin:   u1/A (sky130_fd_sc_hd__buf_1)
    Layer: met1
      Partial area ratio:    2.90
      Required ratio:    0.00 (Gate area)
      Partial area ratio:   14.02
      Required ratio:  400.00 (Side area)

Net: n2
  Pin:   u2/A (sky130_fd_sc_hd__xor2_1)
    Layer: met3
      Partial area ratio:  396.27
      Required ratio:  400.00 (Side area)
    Layer: via2
      Cumulative area ratio:    7.50
      Required ratio:    6.00 (Gate area) (VIOLATED)
"""

    def test_worst_ratio(self):
        from sipath.steps.common import antenna_worst
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.rpt")
            with open(p, "w") as f:
                f.write(self.REPORT)
            w = antenna_worst(p)
            self.assertEqual((w["ratio"], w["net"], w["layer"], w["kind"], w["limit"]), (1.25, "n2", "via2", "Gate area", 6.0))
            with open(p, "w") as f:
                f.write(self.REPORT.split("Layer: via2")[0])
            self.assertEqual((antenna_worst(p)["ratio"], antenna_worst(p)["pin"]), (0.9907, "u2/A (sky130_fd_sc_hd__xor2_1)"))
            with open(p, "w") as f:
                f.write("Net: n\n  Pin: u/A\n    Layer: li1\n      Partial area ratio: 1.0\n      Required ratio: 0.00 (Gate area)\n")
            self.assertIsNone(antenna_worst(p))

    def test_param_and_verdict(self):
        from sipath.params import STEP_PARAMS
        for step in ("route_digital", "route_repair"):
            self.assertIn("antenna_repair", [p.name for p in STEP_PARAMS[step]])
        from sipath import verdict
        w = {"ratio": 1.25, "net": "n2", "pin": "u2/A", "layer": "via2", "kind": "Gate area", "value": 7.5, "limit": 6.0}
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "signoff.json")
            for fails, req, want in (([], ["antenna"], ("passed", "0 violations; worst ratio 1.25 of its limit")),
                                     (["antenna: 3 violations; worst ratio 1.25 of its limit (7.5 / 6, Gate area, via2, net n2)"],
                                      [], ("failed", "antenna: 3 violations; worst ratio 1.25"))):
                with open(p, "w") as f:
                    json.dump({"pass": not (set(req) & {"antenna"} and fails), "checks": ["antenna"], "required": req,
                               "failures": fails, "antenna": {"violations": 3 if fails else 0, "worst": w}}, f)
                checks = {}
                verdict._signoff({"id": "signoff.0", "outputs": {"signoff": p}}, checks, [])
                c = checks["antenna"]
                self.assertEqual((c["status"], c["required"]), (want[0], bool(req)))
                self.assertTrue(c["detail"].startswith(want[1]), c["detail"])
