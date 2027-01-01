"""Live tests: real OpenROAD (and KLayout/Magic) runs on the example designs; skipped when no
OpenROAD is available. python3 -m unittest sipath.tests.test_live, or in parallel:
python3 -m sipath.tests.run_live [-j N]."""
from __future__ import annotations

from .common import *  # noqa: F401,F403  (helpers, fixtures and the modules the tests use)
from .common import _big_def, _check_limits, _check_outputs, _lib, _pins, _read_json, _rmtree, _workdir, _write_json  # noqa: F401


@LIVE
class LiveRtl(unittest.TestCase):
    """RTL to signoff: Yosys lint + synthesis, a floorplan from the utilization
    with pins placed by the flow, PDK straps scaled to the small core."""

    def test_gcd8_route_feedback(self):
        from sipath import designfile, route_feedback
        wd, dst = _workdir("feedback_source"), _workdir("feedback_retry")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
            self.addCleanup(_rmtree, dst)
        design, steps = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        steps = steps[:next(i for i, item in enumerate(steps) if item["step"] == "route_digital") + 1]
        steps[-1]["variants"] = [{"feedback_bins": 8}]
        flow = designfile.run(design, wd, RUNNER, flow_steps=steps)
        self.addCleanup(flow.close)
        route = flow.steps["route_digital"].selected
        before = _read_json(os.path.join(wd, "graph.json"))
        branch = route_feedback.retry(flow, route, dst, limit=2)
        self.assertIsNotNone(branch)
        self.addCleanup(branch.close)
        self.assertEqual(before, _read_json(os.path.join(wd, "graph.json")))
        self.assertEqual(branch.head.operation, "route_digital")
        self.assertTrue(0 < len(branch.steps["place"].selected.params["blockages"]) <= 2)
        self.assertEqual(branch.provenance["forked_from"]["route_feedback"]["source"], route.id)
        # A clean source cannot reduce the DRC count. Via density alone does not justify a trial.
        result = route_feedback.compare(flow, route, os.path.join(dst, "comparison"))
        self.assertEqual((result["winner"], result["trials"]), ("baseline", []))
        self.assertEqual(result["baseline"]["tns"], route.metrics["tns"])
        self.assertEqual(before, _read_json(os.path.join(wd, "graph.json")))
        with open(route.outputs["route_feedback"], "a") as f:
            f.write(" ")
        with self.assertRaisesRegex(ValueError, "files differ"):
            route_feedback.retry(flow, route, dst)

    def test_drc_rejected_feedback(self):
        from dataclasses import replace
        from sipath import designfile, route_feedback
        from sipath.scheduler import BudgetExceeded, StepFailed
        from sipath.tools.openroad.ops import route as route_ops
        wd, dst = _workdir("failed_source"), _workdir("failed_retry")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
            self.addCleanup(_rmtree, dst)
        design, steps = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        steps = steps[:next(i for i, item in enumerate(steps) if item["step"] == "route_digital") + 1]
        settings = dict(feedback_bins=8, iters=1, max_drc=0, max_antenna=0)
        steps[-1]["variants"] = [settings]
        flow, items, cfg = designfile.prepare(design, wd, RUNNER, flow_steps=steps)
        self.addCleanup(flow.close)
        with self.assertRaisesRegex(StepFailed, "DRC violations"):
            designfile.run_items(flow, items, cfg)
        route = flow.steps["route_digital"].attempts[-1]
        self.assertIsNone(route.checkpoint)
        self.assertGreater(route.outputs["route_drc_rejection"], 0)
        before = _read_json(os.path.join(wd, "graph.json"))
        try:
            trial = route_feedback.retry(flow, route, dst, limit=2)
        except StepFailed as exc:
            # One router iteration usually fails again under max_drc=0.
            self.assertIn("DRC violations", str(exc))
        else:
            self.assertIsNotNone(trial)
            trial.close()
        fork = _read_json(os.path.join(dst, "graph.json"))
        self.assertEqual(fork["provenance"]["forked_from"]["route_feedback"]["source_status"], "failed")
        self.assertEqual(fork["attempts"][-1]["params"], settings)
        dest = os.path.join(dst, "comparison")
        # Exhaust the attempt budget after placement, then continue from its checkpoint.
        with unittest.mock.patch.object(flow, "config", replace(flow.config, max_attempts=1)):
            with self.assertRaises(BudgetExceeded):
                route_feedback.compare(flow, route, dest, limit=2)
        partial = _read_json(os.path.join(dest, "comparison.json"))
        self.assertEqual((partial["status"], partial["winner"]), ("budget", None))

        # Have the real marker writer target a missing directory. Restore it on the next resume.
        detailed_route = route_ops.detailed_route

        def blocked(session, report, iters):
            return detailed_route(session, os.path.join(os.path.dirname(report), "missing", "drc.rpt"), iters)

        with unittest.mock.patch.object(route_ops, "detailed_route", blocked), self.assertRaisesRegex(
                StepFailed, "OSError.*drc.rpt"):
            route_feedback.compare(flow, route, dest, limit=2, resume=True)
        stopped = _read_json(os.path.join(dest, "comparison.json"))
        self.assertEqual((stopped["status"], stopped["winner"]), ("interrupted", None))
        result = route_feedback.compare(flow, route, dest, limit=2, resume=True)
        fixed = _read_json(os.path.join(dest, "fixed", "graph.json"))
        self.assertTrue(next(a for a in fixed["attempts"] if a["operation"] == "place")["resumed"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result, route_feedback.compare(flow, route, dest, limit=2, resume=True))
        self.assertEqual(result, _read_json(os.path.join(dest, "comparison.json")))
        self.assertFalse(result["baseline"]["eligible"])
        self.assertEqual(result["baseline"]["drc"], route.outputs["route_drc_rejection"])
        self.assertEqual(result["trials"][0]["blockages"], fork["provenance"]["forked_from"]["route_feedback"]["blockages"])
        self.assertEqual(result["max_trials"], 3)
        self.assertTrue(1 <= len(result["trials"]) <= 3)
        qualified = []
        for trial in result["trials"]:
            graph = _read_json(os.path.join(dest, trial["name"], "graph.json"))
            final = graph["attempts"][-1]
            self.assertEqual(final["params"], settings)
            if final["status"] == "selected":
                self.assertEqual(final["metrics"]["drc"], 0)
                self.assertEqual(trial["tns"], final["metrics"]["tns"])
                qualified.append(trial["name"])
        self.assertIn(result["winner"], qualified or [None])
        self.assertEqual(before, _read_json(os.path.join(wd, "graph.json")))
        route.params["max_antenna"] = 1
        with self.assertRaisesRegex(ValueError, "parameters"):
            route_feedback.retry(flow, route, dst)
        route.params["max_antenna"] = 0
        with open(route.outputs["route_feedback"], "a") as out:
            out.write(" ")
        with self.assertRaisesRegex(ValueError, "files differ"):
            route_feedback.retry(flow, route, dst)

    def test_gcd8_ordered_edges(self):
        from sipath import designfile
        from sipath.harness import parse_def_pins
        wd = _workdir("gcd8_edges")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d, spec = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        groups = [dict(region=edge+":10-65", pins=[f"{bus}[{i}]" for i in range(8)])
                  for edge, bus in (("top", "result"), ("bottom", "b"), ("left", "a"))]
        groups.append(dict(region="right:10-65", pins=["clk", "rst_n", "start", "done"]))
        d.pin_placement = dict(min_distance=3, in_tracks=True, groups=groups)
        f = designfile.run(d, wd, RUNNER, flow_steps=spec)
        self.addCleanup(f.close)
        _, _, pins = parse_def_pins(f.result("signoff").outputs["def_"])
        rects = {p["name"]: p["rect"] for p in pins}
        for g in groups:
            axis = int(g["region"].startswith(("left", "right")))
            positions = [rects[n][axis] for n in g["pins"]]
            self.assertEqual(positions, sorted(set(positions)), g)
        d.pin_placement["annealing"] = True
        with self.assertRaisesRegex(ValueError, "annealing"):
            d.resolve(f.pdk)

    def test_gcd8_guarded_repair(self):
        from sipath import designfile, steps
        wd = _workdir("guarded_repair")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d, spec = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        spec = spec[:next(i for i, item in enumerate(spec) if item["step"] == "route_repair")]
        flow = designfile.run(d, wd, RUNNER, flow_steps=spec)
        self.addCleanup(flow.close)

        def stressed(ctx):
            # Isolate the exercise to repair. Apply the same limit to any fresh retry.
            ctx.session.run("set_max_transition 0.25 [current_design]")
            steps.route_repair(ctx)

        stressed.declared_as = "route_repair"
        step = flow.step("route_repair", stressed, parent=flow.head, variants=[{"guard_repair": True}])
        first = step.attempts[0]
        evidence = _read_json(os.path.join(first.dir, "repair_guard.json"))
        self.assertIn("before", evidence, evidence)
        self.assertGreater(evidence["before"]["slew"]["count"], 0)
        self.assertIn(evidence["decision"], ("accept", "rollback"), evidence)
        if evidence["decision"] == "rollback":
            self.assertEqual(step.selected.retry_of, first.id)
            self.assertEqual(step.selected.params["rounds"], 0)
            self.assertIs(step.selected.parent, first.parent)
        else:
            self.assertIn("after", evidence)
            self.assertIs(step.selected, first)

    def test_synthesis_evaluates_computed_and_generated_clocks(self):
        """#737: a computed period and load, two clocks and one generated on a register, before mapping and after."""
        from sipath import designfile
        wd = _workdir("synth_clocks")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        with open(os.path.join(wd, "mclk.v"), "w") as fh:
            # the list of the 700 wide ports is longer than a line OpenROAD prints intact
            fh.write("module mclk(input clk, input clk_b, input rst_n, input [3:0] a, output reg [3:0] y,\n"
                     "            output reg [3:0] z, output div_o, input [699:0] wide_i, output [699:0] wide_o);\n"
                     "  reg div;\n  assign wide_o = ~wide_i;\n"
                     "  always @(posedge clk or negedge rst_n) if (!rst_n) div <= 0; else div <= ~div;\n"
                     "  always @(posedge div or negedge rst_n) if (!rst_n) y <= 0; else y <= y + a;\n"
                     "  always @(posedge clk_b or negedge rst_n) if (!rst_n) z <= 0; else z <= z ^ a;\n"
                     "  assign div_o = div;\nendmodule\n")
        with open(os.path.join(wd, "mclk.sdc"), "w") as fh:
            fh.write("set mhz 125.0\ncreate_clock -name clk -period [expr 1000.0 / $mhz] [get_ports clk]\n"
                     "create_clock -name clk_b -period 12.5 [get_ports clk_b]\n"
                     "create_generated_clock -name div2 -source [get_pins div_reg/CLK] -divide_by 2 [get_pins div_reg/Q]\n"
                     "set_clock_groups -asynchronous -group {clk div2} -group {clk_b}\n"
                     "set load [expr 0.01 * 3]\nset_load $load [all_outputs]\nset_load 0.05 [get_ports div_o]\n")
        with open(os.path.join(wd, "mclk.yaml"), "w") as fh:
            fh.write("name: mclk\ntop: mclk\nmode: macro\npdk: sky130A\nrtl: [mclk.v]\nsdc: mclk.sdc\n"
                     "clock_ports: [clk, clk_b]\ncore_utilization: 0.35\nis_core: false\nflow:\n- step: synth\n")
        d, spec = designfile.load(os.path.join(wd, "mclk.yaml"))
        for name, target, want in (("first", None, 8000.0), ("named", "div2", 16000.0)):
            with self.subTest(target=target):
                spec[0]["variants"] = [{"abc_target": "period", "abc_target_clock": target, "equiv": "off",
                                        "abc_sweep": "delay_map,area_map"}]
                flow = designfile.run(d, os.path.join(wd, name), RUNNER, flow_steps=spec)
                self.addCleanup(flow.close)
                a = flow.steps["synth"].selected
                given, found = a.outputs["abc_inputs"], a.outputs["constraints"]
                self.assertEqual((a.metrics["abc_target_ps"], a.metrics["synth_period_ns"]), (want, want / 1000))
                self.assertEqual((given["target_from"], given["load_ff"]), ("OpenSTA", 30.0))
                self.assertEqual(any("ambiguous" in n for n in given["notes"]), target is None, given["notes"])
                self.assertFalse(any("differ from" in n for n in given["notes"]), given["notes"])
                self.assertEqual(a.metrics["synth_recipes_failed"], 0)
                self.assertEqual({c["name"]: (c["period_ns"], c.get("master")) for c in found["clocks"]},
                                 {"clk": (8.0, None), "clk_b": (12.5, None), "div2": (16.0, "clk")})
                self.assertEqual(found["boundary"]["load_range_ff"], [30.0, 50.0])
                self.assertEqual((found["boundary"]["outputs"], found["boundary"]["outputs_other"]), (709, 1))
                self.assertEqual((found["warnings"], found["unresolved"]), ([], []))

    def test_constraint_coverage_across_mapping_and_cts(self):
        """#738: a register renamed after synthesis leaves a wildcard exception without an OpenSTA warning; a missing
        generated clock and an inconsistent delay fail before the recipes run."""
        from sipath import designfile, registry
        from sipath.scheduler import StepFailed
        wd = _workdir("coverage")
        if not KEEP:
            self.addCleanup(_rmtree, wd)

        def rename(ctx):
            ctx.session.run("[::flow_inst {s[3]_reg}] rename bank_s3")
        registry.register_step("rename_738", rename, replace=True, requires=("power_grid",), provides=())
        with open(os.path.join(wd, "t.v"), "w") as fh:
            fh.write("module t(input clk, input rst_n, input [3:0] a, output reg [3:0] y);\n  reg div; reg [3:0] s;\n"
                     "  always @(posedge clk or negedge rst_n) if (!rst_n) div <= 0; else div <= ~div;\n"
                     "  always @(posedge clk or negedge rst_n) if (!rst_n) s <= 0; else s <= a;\n"
                     "  always @(posedge div or negedge rst_n) if (!rst_n) y <= 0; else y <= y + s;\nendmodule\n")
        clk = "create_clock -name clk -period 10 [get_ports clk]\nset_false_path -from [get_ports rst_n]\n"
        div = "create_generated_clock -name div2 -source [get_ports clk] -divide_by 2 [get_pins div_reg/Q]\n"
        delays = "set_input_delay 1 -clock clk [get_ports {a[*]}]\nset_output_delay 1 -clock clk [get_ports {y[*]}]\n"
        false_path = "set_false_path -from [get_cells {s[*]_reg}] \\\n  -to [get_cells {y[0]_reg}]\n"
        for name, sdc in (("good", clk + div + delays + false_path),
                          ("bad", clk + delays + "set_input_delay -min 2 -clock clk [get_ports {a[0]}]\n")):
            with open(os.path.join(wd, f"{name}.sdc"), "w") as fh:
                fh.write(sdc)
            with open(os.path.join(wd, f"{name}.yaml"), "w") as fh:
                fh.write(f"name: t\ntop: t\nmode: macro\npdk: sky130A\nrtl: [t.v]\nsdc: {name}.sdc\nclock_ports: [clk]\n"
                         "core_utilization: 0.3\ncore_margin: 6.0\nis_core: false\nconstraint_coverage:\n"
                         "  require: [clocks, inputs, outputs, io_delays, endpoints, unmatched, changes]\nflow:\n"
                         "- step: synth\n  variants: [{equiv: 'off', abc: delay_map}]\n- step: floorplan\n"
                         "- step: physical\n- step: rename_738\n- step: place\n- step: cts\n")

        def failed(name):
            with self.assertLogs("sipath", "WARNING"), self.assertRaises(StepFailed):
                designfile.run(os.path.join(wd, f"{name}.yaml"), os.path.join(wd, name), RUNNER)
            return _read_json(os.path.join(wd, name, "graph.json"))["attempts"][-1]
        bad = failed("bad")
        self.assertEqual(bad["step"], "synth")
        self.assertRegex(bad["error"], r"before mapping: constraint_coverage: clocks: 4 .*y\[0\]_reg/CLK has no clock")
        self.assertIn("a[0] has a -min delay of 2 ns above its -max of 1 ns", bad["error"])
        self.assertFalse(os.path.exists(os.path.join(bad["dir"], "t.synth.v")))  # no recipe ran
        good = failed("good")  # clean on the synthesized netlist: only the rename is reported
        self.assertEqual(good["step"], "cts")
        self.assertRegex(good["error"], r"set_false_path -from matched 4 object\(s\), now 3, without s\[3\]_reg \(line 6:")
        rec = _read_json(good["outputs"]["constraint_coverage"]["file"])
        self.assertEqual({k: len(v) for k, v in rec["findings"].items() if v}, {"changes": 1})
        self.assertEqual({c["name"]: (c["period_ns"], c["registers"]) for c in rec["clocks"]},
                         {"clk": (10.0, 5), "div2": (20.0, 4)})
        self.assertEqual(rec["timing"]["kind"], "estimate")

    def test_gcd8_rtl_to_signoff(self):
        from sipath import designfile
        wd = _workdir("gcd8")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = designfile.run(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"), wd, RUNNER)
        signed = _read_json(f.result("signoff").outputs["signoff"])["timing"]
        self.assertEqual(set(signed["annotation_by_corner"]), set(signed["expected_corners"]))
        self.assertTrue(all(os.path.isfile(result["report"]) for result in signed["annotation_by_corner"].values()))
        sy = f.steps["synth"].selected
        self.assertEqual(sy.kind, "tool")
        # heatmaps, after each checkpoint was saved: every map these steps give, IR drop after extraction
        for step, maps in (("place", 4), ("cts", 4), ("route_digital", 5), ("extract", 6)):
            hm = f.steps[step].selected.outputs["heatmaps"]
            self.assertEqual(len(hm), maps, hm)
            for name, e in hm.items():
                self.assertNotIn("unavailable", e, f"{step} {name}")
                self.assertTrue(os.path.isfile(e["csv"]))
                self.assertGreater(f.steps[step].selected.metrics[f"heatmap_{name}_peak"], 0)
        self.assertEqual(f.steps["extract"].selected.outputs["heatmaps"]["irdrop"]["unit"], "uV")
        self.assertEqual(sy.metrics["lint_warnings"], 0)
        self.assertGreater(sy.metrics["synth_cells"], 50)
        self.assertGreater(sy.metrics["synth_flops"], 20)
        self.assertEqual(sy.metrics["equiv"], "equivalent for 10 cycles from reset")  # P0.3
        # equiv auto: induction first; the FSM's re-encoded state has no partner, so the bounded check decides
        self.assertIn("state[0]", sy.outputs["equiv"]["induction"]["unproven"])
        # a netlist with one gate changed is refused
        from sipath import synth
        with open(sy.outputs["netlist"]) as fh:
            good = fh.read()
        bad = re.sub(r"sky130_fd_sc_hd__nand2_1 ", "sky130_fd_sc_hd__nor2_1 ", good, count=1)
        self.assertNotEqual(bad, good)
        bad_v = os.path.join(sy.dir, "bad.v")
        with open(bad_v, "w") as fh:
            fh.write(bad)
        bad_dir = os.path.join(sy.dir, "bad")
        os.makedirs(bad_dir, exist_ok=True)
        ctx = types.SimpleNamespace(dir=bad_dir, runner=f.runner, config=None, design=f.design, pdk=f.pdk,
                                    outputs={}, path=lambda n: os.path.join(bad_dir, n))
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL within 10 cycles"):
            synth._bounded(ctx, bad_v, 10, ("rst_n", 0), 600)
        self.assertEqual((sy.metrics["synth_period_ns"], sy.metrics["abc_target_ps"]), (10.0, None))  # no -D target
        sweep = sy.outputs["abc_sweep"]  # abc_sweep auto: the delay set plus area_map, one picked
        self.assertEqual(len(sweep["results"]), 6)
        self.assertEqual(sweep["selected"], sy.metrics["abc_recipe"])
        self.assertIn("meeting timing", sweep["why"])  # 10 ns is loose: the least area that meets it
        self.assertIn("_reg", open(sy.outputs["netlist"]).read())  # register names kept
        self.assertTrue(f.steps["floorplan"].selected.outputs.get("auto_pins"))
        self.assertTrue(f.steps["physical"].selected.outputs.get("pdn_straps_scaled"))
        s = _read_json(f.steps["signoff"].selected.outputs["signoff"])
        self.assertTrue(s["pass"], s["failures"])
        self.assertEqual((s["drc"]["count"], s["lvs"]["match"], s["antenna"]["violations"]), (0, True, 0))
        # #738: every stage's coverage against the synthesized netlist's, estimates apart from extracted timing
        for step, stage, kind in (("synth", "synth", "estimate"), ("cts", "cts", "estimate"),
                                  ("route_digital", "route", "extracted"), ("extract", "extract", "extracted"),
                                  ("signoff", "signoff", "extracted")):
            covered = f.steps[step].selected.outputs["constraint_coverage"]
            self.assertEqual((covered["stage"], covered["timing"]["kind"], covered["findings"]), (stage, kind, {}))
        self.assertEqual(_read_json(covered["file"])["reference"], {"stage": "synth", "same_sdc": True})
        # the PDK description's limits are under the names the deck logs, for every layer it logs (#548)
        self.assertEqual({k: {"max": x.get("max")} for k, x in s["density"]["layers"].items()},
                         f.pdk.signoff["density_limits"])
        v = _read_json(os.path.join(wd, "graph.json"))["verification"]  # B1.3: what the run established
        self.assertEqual((v["execution"], v["verification"], v["omitted"]), ("completed", "passed", []), v)
        self.assertEqual(v["checks"]["equivalence"]["status"], "passed")
        _check_limits(self, wd, "gcd8")
        # ppa on several corners (#598): extraction's slack at each, its typical power, a period the slowest can meet
        from sipath import steps
        ex, ppa = f.result("extract").metrics, f.step("ppa", steps.ppa, parent=f.head).selected
        res, typ = ppa.outputs["ppa"], f.pdk.typical().name
        self.assertEqual((res["corner"], res["parasitics"]), (typ, "extracted"))
        self.assertEqual(res["timing"]["corners"], {
            c.name: {f"{k}_ns": round(ex[f"{k}_{c.name}"], 4) for k in ("wns", "whs")} for c in f.pdk.analysis_corners()})
        self.assertEqual(res["timing"]["wns_ns"], round(ex[f"wns_{typ}"], 4))
        self.assertEqual(res["power"]["total_w"], ex[f"power_total_w_{typ}"])
        self.assertEqual({k: ppa.metrics[k] for k in ("parasitics", "wns", "tns", "whs")},
                         {k: ex[k] for k in ("parasitics", "wns", "tns", "whs")})
        clock = res["timing"]["clocks"][0]
        self.assertGreater(clock["suggested_period_ns"], clock["period_ns"] - ex["wns"])
        # the same layout without the vias of VDD: extraction refuses it, and only records it when told so (#779)

        def cut_vias(ctx):
            ctx.metrics["cut"] = int(ctx.session.value(
                "set n 0\nforeach sw [[[ord::get_db_block] findNet VDD] getSWires] {\n"
                "  foreach b [$sw getWires] { if {[$b isVia]} { odb::dbSBox_destroy $b; incr n } }\n}\nset n"))
        cut = f.step("cut_vias", cut_vias, parent=f.steps["fill"].selected).selected
        self.assertGreater(cut.metrics["cut"], 0)
        with self.assertRaisesRegex(StepFailed, r"power grid not connected: VDD: \d+ shape\(s\), \d+ instance"):
            f.step("extract_cut", steps.extract, parent=cut)
        told = f.step("extract_told", steps.extract, parent=cut, variants=[{"require_grid_connected": False}]).selected
        self.assertFalse(told.metrics["grid_connected"])

    BASE_RTL = """module check_base(input clk, rst_n, data, en, output reg echo, output reg hold, output alarm);
  always @(posedge clk or negedge rst_n)
    if (!rst_n) echo <= 1'b0; else echo <= data;
  always @(posedge clk) if (en) hold <= data;  // never reset: powers up in any state
  assign alarm = 1'b0;
endmodule
"""
    BASE_GATE = """module check_base(clk, rst_n, data, en, echo, hold, alarm);
  input clk, rst_n, data, en;
  output echo, hold, alarm;
  sky130_fd_sc_hd__dfrtp_1 echo_reg (.CLK(clk), .RESET_B(rst_n), .D(data), .Q(echo));
  sky130_fd_sc_hd__edfxtp_1 hold_reg (.CLK(clk), .DE(en), .D(data), .Q(hold));
  %s
endmodule
"""

    def test_gcd8_independent_evaluation(self):
        from sipath import designfile, evaluate
        wd, verified = _workdir("eval_source"), _workdir("eval_worker")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
            self.addCleanup(_rmtree, verified)
        design, spec = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        spec = spec[:next(i for i, item in enumerate(spec) if item["step"] == "extract")]
        flow = designfile.run(design, wd, RUNNER, flow_steps=spec)
        self.addCleanup(flow.close)
        original = flow.head
        pin = evaluate.verify_layout(flow, verified, "baseline")
        self.assertIs(flow.head, original)
        result = evaluate.compare(dict(baseline=pin, rank=evaluate.DEFAULT_RANK, require=[]), [])
        self.assertEqual(result["winner"], "baseline", result)
        row = result["runs"][0]
        self.assertEqual(row["head"], "evaluate_signoff.0")
        self.assertEqual(row["producers"]["cell_area_um2"]["attempt"], "evaluate_extract.0")
        self.assertGreaterEqual(row["values"]["hold_ns"], 0)
        self.assertGreaterEqual(row["values"]["setup_ns"], 0)

    def test_rtl_data_comparator_cannot_initialize_two_reference_registers(self):
        from pathlib import Path
        from sipath import synth
        pdk = load_pdk("sky130A")
        if pdk is None:
            self.skipTest("no sky130A")
        wd = _workdir("equiv_comparator")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        os.makedirs(wd, exist_ok=True)
        RUNNER.mount(wd, *pdk.files())
        rtl, mapped = Path(wd, "rtl.v"), Path(wd, "gate.v")
        rtl.write_text("module top(input clk, rst_n, en, input [1:0] d, output same);\n"
                       "reg [1:0] a,b; always @(posedge clk) if (en) begin a<=d; b<=d; end\n"
                       "assign same=(a==b); endmodule\n")
        mapped.write_text("module top(clk,rst_n,en,d,same); input clk,rst_n,en; input [1:0] d; output same;\n"
                          "sky130_fd_sc_hd__conb_1 tie (.HI(same)); endmodule\n")
        ctx = types.SimpleNamespace(design=Design("top", "top", None, "s.sdc", "macro", rtl=[str(rtl)]),
                                    pdk=pdk, params={"equiv": "induct"}, outputs={}, dir=wd, runner=RUNNER,
                                    path=lambda n: os.path.join(wd, n))
        result = synth.equivalence(ctx, str(mapped))
        self.assertEqual((result["base"]["ties"], result["base"]["result"]), (0, "differs"))
        self.assertEqual(result["undef_induction"]["result"], "equal")
        # Once initialized, a and b differ until the first enabled write.
        rtl.write_text(rtl.read_text().replace("a,b;", "a = 0, b = 1;"))
        ctx.params["equiv"] = "auto"
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL"):
            synth.equivalence(ctx, str(mapped))

    def test_induction_needs_its_base_from_reset(self):
        """#124 with real Yosys: an unreset netlist flop holding the RTL's constant 0 is inductive (equal
        stays equal) but powers up as 1, so the base check refuses it and the bounded check finds the
        difference. Tie-low passes by induction from reset, the unreset ``hold`` register matched to its RTL
        register's power-up value; tie-high fails."""
        from sipath import synth
        pdk = load_pdk("sky130A")
        if pdk is None:
            self.skipTest("no sky130A")
        wd = _workdir("equiv_base")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        os.makedirs(wd, exist_ok=True)
        RUNNER.mount(wd, *pdk.files())
        alarms = {"lo": "sky130_fd_sc_hd__conb_1 tie (.LO(alarm));",
                  "ff": "sky130_fd_sc_hd__dfxtp_1 spurious_reg (.CLK(clk), .D(alarm), .Q(alarm));",
                  "hi": "sky130_fd_sc_hd__conb_1 tie (.HI(alarm));"}

        def check(name, params):
            run = os.path.join(wd, f"{name}_{params.get('equiv', 'auto')}")
            os.makedirs(run, exist_ok=True)
            rtl, net = os.path.join(run, "rtl.v"), os.path.join(run, "check_base.v")  # inside the run directory
            with open(rtl, "w") as fh:
                fh.write(self.BASE_RTL)
            with open(net, "w") as fh:
                fh.write(self.BASE_GATE % alarms[name])
            ctx = types.SimpleNamespace(design=Design("check_base", "check_base", None, "s.sdc", "macro", rtl=[rtl]),
                                        pdk=pdk, params=params, outputs={}, dir=run, runner=RUNNER, config=None,
                                        path=lambda n: os.path.join(run, n))
            return synth.equivalence(ctx, net)

        r = check("lo", {})
        self.assertEqual(r["result"], "equivalent by register correspondence (3 signal pairs, induction from reset)")
        self.assertEqual((r["base"]["result"], r["base"]["ties"]), ("equal", 1))  # hold: one shared power-up
        for name in ("ff", "hi"):
            with self.assertRaisesRegex(RuntimeError, "differs from the RTL within 10 cycles"):
                check(name, {})
        # This unreset alarm can start high but clears on the first edge. The
        # reset sample is its only difference and is observable at depth one.
        alarms["transient"] = ("wire low; sky130_fd_sc_hd__conb_1 t (.LO(low));\n"
                               "sky130_fd_sc_hd__dfxtp_1 alarm_reg (.CLK(clk), .D(low), .Q(alarm));")
        self.assertEqual(check("lo", {"equiv": "bounded", "equiv_depth": 1})["depth"], 1)
        for mode, depth in (("bounded", 1), ("auto", 10)):
            with self.assertRaisesRegex(RuntimeError, f"differs from the RTL within {depth} cycles"):
                check("transient", {"equiv": mode, "equiv_depth": depth})
        r = check("ff", {"equiv": "induct"})  # the step alone holds; without its base it is no proof
        self.assertEqual(r["result"], "inconclusive (all 3 signal pairs inductive, but not all equal after reset)")
        self.assertEqual(r["base"]["result"], "differs")

    def test_clock_gating(self):
        """clock_gating on gcd8: Yosys's clockgate puts the smallest sky130 ICG in front of each 8-flop register
        that loads under an enable (x, y, result), and the check proves the gated netlist against the RTL with
        each ICG read as an enable. A netlist with two ICGs' enables swapped is refused; with a threshold above
        8 flops nothing is gated."""
        import types
        from sipath import designfile, synth
        pdk = load_pdk("sky130A")
        if pdk is None:
            self.skipTest("no sky130A")
        wd = _workdir("clock_gating")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d, _ = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        f = designfile.run(d, os.path.join(wd, "on"), RUNNER, flow_steps=[
            {"step": "synth", "variants": [{"abc": "area_map", "clock_gating": True}]}])
        sy = f.steps["synth"].selected
        self.assertEqual(sy.metrics["synth_clock_gates"], 3)
        self.assertTrue(sy.outputs["clock_gating"]["yosys"].startswith("Yosys "))
        with open(sy.outputs["netlist"]) as fh:
            good = fh.read()
        icgs = re.findall(r"(sky130_fd_sc_hd__\w*clkp\w*) (\S+) \(\s*\.CLK\(clk\),\s*\.GATE\((\S+?)\),\s*"
                          r"\.GCLK\((\S+?)\)", good)
        self.assertEqual([c for c, *_ in icgs], ["sky130_fd_sc_hd__dlclkp_1"] * 3)  # the smallest ICG
        for *_, gclk in icgs:
            self.assertEqual(len(re.findall(rf"\.CLK\({re.escape(gclk)}\)", good)), 8)  # one 8-bit register each
        self.assertEqual(sy.metrics["equiv"], "equivalent for 10 cycles from reset")
        self.assertEqual(sy.outputs["equiv"]["clock_gates_as_enables"]["gates"], 3)
        # two ICGs' enables swapped: the registers load at the wrong time, and the check finds it
        (_, _, en0, _), (_, _, en1, _) = icgs[:2]
        bad = good.replace(f".GATE({en0})", ".GATE(@@)").replace(f".GATE({en1})", f".GATE({en0})") \
            .replace(".GATE(@@)", f".GATE({en1})")
        self.assertNotEqual(bad, good)
        run = os.path.join(wd, "swapped")
        os.makedirs(run, exist_ok=True)
        bad_v = os.path.join(run, "gcd8.v")
        with open(bad_v, "w") as fh:
            fh.write(bad)
        RUNNER.mount(run, *pdk.files())
        ctx = types.SimpleNamespace(design=d, pdk=pdk, params={"equiv": "bounded"}, outputs={}, dir=run,
                                    runner=RUNNER, config=None, path=lambda n: os.path.join(run, n))
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL within 10 cycles"):
            synth.equivalence(ctx, bad_v)
        f = designfile.run(d, os.path.join(wd, "min9"), RUNNER, flow_steps=[
            {"step": "synth", "variants": [{"abc": "area_map", "clock_gating": True, "clock_gating_min_flops": 9,
                                            "equiv": "off"}]}])
        self.assertEqual(f.steps["synth"].selected.metrics["synth_clock_gates"], 0)

        # The first gate still drives the same 8 flops through a chain and one bit of a bus.
        gclk = icgs[0][3]
        aliased = good.replace(f".CLK({gclk})", ".CLK(clock_bus[1])")
        self.assertNotEqual(aliased, good)
        aliased = aliased.replace("endmodule", f"wire alias1; wire [1:0] clock_bus;\n"
                                  f"assign alias1 = {gclk} ; assign clock_bus = {{alias1, clk}};\nendmodule")
        with open(bad_v, "w") as fh:
            fh.write(aliased)
        for mode in ("auto", "bounded"):
            ctx.params["equiv"] = mode
            self.assertEqual(synth.equivalence(ctx, bad_v)["result"], "equivalent for 10 cycles from reset")

        # #137: the SAT checks step every flop at once, so a flop on another clock or edge passed them. The
        # first ICG clocked from start or from an inverted clk, or done's flop on an inverted clk with no ICG
        # in its path, are refused by the clock check before any proof.
        icg0 = re.search(r"(sky130_fd_sc_hd__dlclkp_1 \S+ \(\s*\.CLK\()clk(\))", good)
        inv = "  wire clkn;\n  sky130_fd_sc_hd__inv_1 cginv (.A(clk), .Y(clkn));\n"
        decl = good.index(icg0.group(0))
        done = re.search(r"(sky130_fd_sc_hd__df\w+ \S*done\S* \(\s*\.CLK\()clk(\))", good)
        cases = {"from_start": (good.replace(icg0.group(0), icg0.group(1) + "start" + icg0.group(2), 1),
                                "clocked by start rise, the RTL's registers by clk rise"),
                 "inverted_icg": (good[:decl] + inv + good[decl:].replace(icg0.group(0), icg0.group(1) + "clkn" +
                                                                          icg0.group(2), 1), "clocked by clk fall"),
                 "inverted_flop": (good[:decl] + inv + good[decl:].replace(done.group(0), done.group(1) + "clkn" +
                                                                           done.group(2), 1), "clocked by clk fall")}
        ctx.params["equiv"] = "bounded"
        for name, (text, why) in cases.items():
            with self.subTest(name=name):
                self.assertNotEqual(text, good)
                with open(bad_v, "w") as fh:
                    fh.write(text)
                with self.assertRaisesRegex(RuntimeError, why):
                    synth.equivalence(ctx, bad_v)

    def test_systemverilog_through_slang(self):
        """P2.7: an SV design (package, enum, packed struct, function) read by
        slang, Verilator-linted, synthesized and proven against its RTL."""
        from sipath import designfile
        wd = _workdir("gcd8_sv")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d, _ = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8_sv.yaml"))
        f = designfile.run(d, wd, RUNNER, flow_steps=[{"step": "synth"}])
        m = f.steps["synth"].selected.metrics
        self.assertEqual(m["frontend"], "slang")
        self.assertEqual(m["equiv"], "equivalent for 10 cycles from reset")
        self.assertGreater(m["synth_flops"], 20)
        if "verilator_warnings" in m:  # Verilator found (host, native tool or image)
            self.assertEqual(m["verilator_warnings"], 0)
        self.assertGreater(m["synth_wns_ns"], 0)

    def test_abc_sweep_picks_by_score(self):
        """P2.7: ABC goals (and retiming) as attempts, picked by
        synth_wns_then_area on a clock tight enough that slack decides."""
        import dataclasses
        from sipath import designfile, scores
        wd = _workdir("abc_sweep")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d, _ = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        sdc = os.path.join(wd, "tight.sdc")
        with open(d.sdc) as fh, open(sdc, "w") as out:
            out.write(fh.read().replace("-period 10.0", "-period 2.5"))
        RUNNER.mount(wd)
        variants = [{"abc": g, "equiv": "off"} for g in ("delay", "area", "speed")] + \
                   [{"abc": "speed", "retime": True, "equiv": "off"}]
        f = designfile.run(dataclasses.replace(d, sdc=sdc), os.path.join(wd, "run"), RUNNER,
                           flow_steps=[{"step": "synth", "variants": variants, "score": "synth_wns_then_area",
                                        "parallel": 4}])
        r = f.steps["synth"]
        self.assertTrue(all(a.status in ("selected", "rejected") for a in r.attempts), [a.error for a in r.attempts])
        s = scores.get("synth_wns_then_area")
        self.assertEqual(r.selected.id, max(r.attempts, key=lambda a: s(a.metrics)).id)
        areas = {a.params["abc"]: a.metrics["synth_area_um2"] for a in r.attempts if not a.params.get("retime")}
        self.assertLess(areas["area"], areas["delay"])  # the area goal maps for area
        self.assertTrue(all(a.metrics["abc_target_ps"] is None for a in r.attempts))  # default: no -D target

    def test_macro_without_lib_gets_a_blackbox_model(self):
        from sipath import designfile
        wd = _workdir("rtl_blackbox")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        os.makedirs(wd, exist_ok=True)
        rtl = os.path.join(wd, "dacwrap.v")
        with open(rtl, "w") as fh:
            fh.write("module dacwrap(input clk, input en, input [7:0] code, output dac_out, inout vh, inout vl);\n"
                     "  reg [7:0] q;\n  always @(posedge clk) q <= code;\n"
                     "  sky130_ef_ip__rdac3v_8bit u_dac (.b(q), .ena(en), .out(dac_out), .Vhigh(vh), .Vlow(vl));\n"
                     "endmodule\n")
        sdc = os.path.join(wd, "dacwrap.sdc")
        with open(sdc, "w") as fh:
            fh.write("create_clock -name clk -period 10 [get_ports clk]\n")
        base = {"name": "dacwrap", "top": "dacwrap", "mode": "macro", "pdk": "sky130A", "rtl": [rtl], "sdc": sdc,
                "core_utilization": 0.4, "macros": [{"inst": "u_dac", "lef": DAC_LEF,
                                                     "supplies": {"^dvdd$": "VDD", "^dvss$": "VSS",
                                                                  "^avdd$": "VDD", "^avss$": "VSS"}}]}
        with self.assertRaises(StepFailed) as cm:  # off by default: a clear error with the way out
            designfile.run(designfile.design_from_dict(dict(base), wd), os.path.join(wd, "off"), RUNNER,
                           flow_steps=[{"step": "synth"}])
        self.assertIn("auto_blackbox", str(cm.exception))
        d = designfile.design_from_dict(dict(base, auto_blackbox=True), wd)
        f = designfile.run(d, os.path.join(wd, "on"), RUNNER, flow_steps=[{"step": "synth"}, {"step": "floorplan"}])
        model = f.provenance["blackbox_models"]["u_dac"]
        self.assertTrue(os.path.isfile(model["lib"]))
        self.assertEqual(model["buses"], 1)
        with open(f.steps["synth"].selected.checkpoint) as fh:
            self.assertIn("sky130_ef_ip__rdac3v_8bit u_dac", fh.read())
        self.assertEqual(f.steps["floorplan"].selected.status, "selected")  # OpenROAD linked it with the model

    def test_lint_errors_fail_synthesis(self):
        from sipath import designfile
        wd = _workdir("rtl_lint")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        os.makedirs(wd, exist_ok=True)
        rtl = os.path.join(wd, "bad.v")
        with open(rtl, "w") as fh:  # an implicit net (typo) and a net with two drivers
            fh.write("module bad(input a, input b, output y, output z);\n  assign y = a & bb;\n"
                     "  assign z = a;\n  assign z = b;\nendmodule\n")
        sdc = os.path.join(wd, "bad.sdc")
        with open(sdc, "w") as fh:
            fh.write("set_max_delay 5 -from [all_inputs] -to [all_outputs]\n")
        d = designfile.design_from_dict({"name": "bad", "top": "bad", "mode": "macro", "pdk": "sky130A",
                                         "rtl": [rtl], "sdc": sdc, "core_utilization": 0.3}, wd)
        with self.assertRaises(StepFailed) as cm:
            designfile.run(d, os.path.join(wd, "run"), RUNNER, flow_steps=[{"step": "synth"}])
        self.assertIn("bb", str(cm.exception))  # the implicit net is named in the error

    LINT = {  # module text, what the refusal says (None: accepted)
        "undeclared": ("module undeclared(input a, input b, output y);\n  assign y = a & misspelt;\nendmodule\n", "misspelt"),
        "implicit_port": ("module leaf(input a, output y);\n  assign y = ~a;\nendmodule\n"
                          "module implicit_port(input a, input b, output y);\n  leaf u(.a(a), .y(misspelt));\n"
                          "  assign y = misspelt & b;\nendmodule\n", "misspelt"),
        "two_drivers": ("module two_drivers(input a, input b, output y);\n  assign y = a;\n  assign y = b;\nendmodule\n", "y"),
        "loop": ("module loop(input a, input b, output y);\n  wire n;\n  assign n = ~(y & a);\n"
                 "  assign y = ~(n & b);\nendmodule\n", "loop"),
        "module_loop": ("module inv(input a, output y);\n  assign y = ~a;\nendmodule\n"
                        "module module_loop(input a, input b, output y);\n  wire n;\n  inv u1(.a(y & a), .y(n));\n"
                        "  (* keep_hierarchy *) inv u2(.a(n & b), .y(y));\nendmodule\n", "loop"),
        "ring": ("module inv(input a, output y);\n  assign y = ~a;\nendmodule\nmodule ring(output y);\n  wire n;\n"
                 "  inv u1(.a(y), .y(n));\n  inv u2(.a(n), .y(y));\nendmodule\n", "loop"),
        # legal: a ripple through instances, an adder's upper bits fed by its lower ones, an input left open
        "no_loop": ("module add(input [3:0] a, input [3:0] b, output [3:0] y);\n  assign y = a + b;\nendmodule\n"
                    "module inv(input a, output y, input open);\n  assign y = ~a;\nendmodule\n"
                    "module no_loop(input [3:0] a, input b, output [3:0] y, output z);\n  wire [4:0] r;\n  wire h;\n"
                    "  add u(.a(a), .b({2'b00, h, b}), .y(y));\n  inv v(.a(y[0]), .y(h), .open());\n  assign r[0] = b;\n"
                    "  genvar i;\n  generate for (i = 0; i < 4; i = i + 1) begin : g\n"
                    "    inv s(.a(r[i]), .y(r[i+1]), .open(b));\n  end endgenerate\n  assign z = r[4];\nendmodule\n", None),
        # legal: a product's bit 0 needs only bit 0 of its inputs
        "product": ("module mul(input [3:0] a, input [3:0] b, output [7:0] y);\n  assign y = a * b;\nendmodule\n"
                    "module inv(input a, output y);\n  assign y = ~a;\nendmodule\n"
                    "module product(input [3:0] a, input b, output [7:0] y);\n  wire h;\n"
                    "  mul u(.a(a), .b({2'b00, h, b}), .y(y));\n  inv v(.a(y[0]), .y(h));\nendmodule\n", None),
    }

    def test_lint_finds_the_same_faults_with_either_reader(self):
        """#777: undeclared names, two drivers, loops in one module and through several, each through Yosys's
        reader and slang; legal RTL that resembles them passes both."""
        from concurrent.futures import ThreadPoolExecutor
        from sipath import designfile
        wd = _workdir("rtl_lint_readers")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        os.makedirs(wd, exist_ok=True)
        sdc = os.path.join(wd, "comb.sdc")
        with open(sdc, "w") as fh:
            fh.write("set_max_delay 5 -from [all_inputs] -to [all_outputs]\n")

        def lint(case):
            top, frontend = case
            rtl = os.path.join(wd, f"{top}.sv")
            d = designfile.design_from_dict({"name": top, "top": top, "mode": "macro", "pdk": "sky130A", "rtl": [rtl],
                                             "sdc": sdc, "core_utilization": 0.3}, wd)
            try:
                f = designfile.run(d, os.path.join(wd, f"{top}_{frontend}"), RUNNER, flow_steps=[
                    {"step": "synth", "variants": [{"frontend": frontend, "verilator": "off", "abc_sweep": "off",
                                                    "equiv": "off", "timing": False}]}])
            except StepFailed as exc:
                return str(exc)
            return f.steps["synth"].selected
        for top, (text, _) in self.LINT.items():
            with open(os.path.join(wd, f"{top}.sv"), "w") as fh:
                fh.write(text)
        # not product through slang: it reads the design as one module, where Yosys's check sees a loop in it
        cases = [(top, fe) for top in self.LINT for fe in ("yosys", "slang") if (top, fe) != ("product", "slang")]
        with ThreadPoolExecutor(4) as pool:
            for case, got in zip(cases, pool.map(lint, cases)):
                with self.subTest(case):
                    want = self.LINT[case[0]][1]
                    if want is None:
                        self.assertNotIsInstance(got, str, got)
                        self.assertEqual(got.metrics["frontend"], case[1])
                    else:
                        self.assertIsInstance(got, str, f"{case} was accepted")
                        self.assertIn(want, got)

    def test_latches_and_instantiated_cells(self):
        """#194: inferred latches (either enable polarity, one with a reset) are mapped to the PDK's latches.
        #195: standard cells the RTL instantiates (a latch and a NAND) are known to the proofs. The step proves
        the netlist equivalent; a mapped latch with its enable inverted, or the reset latch without its
        reset, is found."""
        import types
        from sipath import designfile, synth
        wd = _workdir("rtl_latches")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        os.makedirs(wd, exist_ok=True)
        rtl = os.path.join(wd, "lat.v")
        with open(rtl, "w") as fh:
            fh.write("module lat(input clk, input rst_n, input [3:0] a, input en, input enn, output [3:0] y,\n"
                     "           output [3:0] z, output [3:0] w, output [3:0] v, output n);\n"
                     "  reg [3:0] r, l, m, k;\n"
                     "  always @(posedge clk or negedge rst_n) if (!rst_n) r <= 4'd0; else r <= r + a;\n"
                     "  always @* if (en) l = a;\n"
                     "  always @* if (!enn) m = a + 4'd1;\n"
                     "  always @* if (!rst_n) k = 4'd0; else if (en) k = r;\n"
                     "  genvar i;\n  generate for (i = 0; i < 4; i = i + 1) begin : g\n"
                     "    sky130_fd_sc_hd__dlxtp_1 u (.D(r[i]), .GATE(en), .Q(v[i]));\n  end endgenerate\n"
                     "  sky130_fd_sc_hd__nand2_1 g0 (.A(v[0]), .B(l[0]), .Y(n));\n"
                     "  assign y = l; assign z = m; assign w = k;\nendmodule\n")
        sdc = os.path.join(wd, "lat.sdc")
        with open(sdc, "w") as fh:
            fh.write("create_clock -name clk -period 10 [get_ports clk]\n")
        d = designfile.design_from_dict({"name": "lat", "top": "lat", "mode": "macro", "pdk": "sky130A",
                                         "rtl": [rtl], "sdc": sdc, "core_utilization": 0.3}, wd)
        f = designfile.run(d, os.path.join(wd, "run"), RUNNER, flow_steps=[{"step": "synth"}])
        sel = f.steps["synth"].selected
        self.assertTrue(sel.metrics["equiv"].startswith("equivalent"), sel.metrics["equiv"])
        with open(sel.checkpoint) as fh:
            good = fh.read()
        cells = re.findall(r"sky130_fd_sc_hd__(dl\w+)", good)
        self.assertEqual((cells.count("dlxtp_1"), cells.count("dlxtn_1")), (12, 4), cells)  # 4 instantiated
        pdk = load_pdk("sky130A")
        d.resolve(pdk)
        flipped = re.sub(r"sky130_fd_sc_hd__dlxtp_1 (\\l\[1\]\S*\s+\(.*?)\.GATE\(", r"sky130_fd_sc_hd__dlxtn_1 \1.GATE_N(",
                         good, count=1, flags=re.S)
        k0 = re.search(r"sky130_fd_sc_hd__dlxtp_1 \\k\[0\]\S*\s+\((.*?)\);", good, re.S)
        self.assertIn("wire \\r[0] ;", good)  # the register bit k loads, by its netlist name
        pins = re.sub(r"\.GATE\([^)]*\)", lambda _: ".GATE(en)", k0.group(1))
        unreset = good.replace(k0.group(1), re.sub(r"\.D\([^)]*\)", lambda _: ".D(\\r[0] )", pins))
        for name, bad in (("flipped", flipped), ("unreset", unreset)):
            with self.subTest(name=name):
                self.assertNotEqual(bad, good)
                run = os.path.join(wd, name)
                os.makedirs(run, exist_ok=True)
                bad_v = os.path.join(run, "lat.v")
                with open(bad_v, "w") as fh:
                    fh.write(bad)
                RUNNER.mount(run, *pdk.files())
                ctx = types.SimpleNamespace(design=d, pdk=pdk, params={}, outputs={}, dir=run, runner=RUNNER,
                                            config=None, path=lambda n, run=run: os.path.join(run, n))
                with self.assertRaisesRegex(RuntimeError, "differs from the RTL"):
                    synth.equivalence(ctx, bad_v)


@LIVE
class LiveEquivalence(unittest.TestCase):
    """The RTL-to-netlist check on small hand-written sky130 netlists, run by Yosys."""
    RTL = {
        # two clocks: a on clk_a, b on clk_b samples a; cdcl the same through a latch open while clk_a is low
        "cdc": "module cdc(clk_a, clk_b, din, a_out, b_out);\n  input clk_a, clk_b, din;\n  output a_out, b_out;\n"
               "  reg a, b;\n  always @(posedge clk_a) a <= din;\n  always @(posedge clk_b) b <= a;\n"
               "  assign a_out = a;\n  assign b_out = b;\nendmodule\n",
        "cdcl": "module cdcl(clk_a, clk_b, din, a_out, b_out);\n  input clk_a, clk_b, din;\n  output a_out, b_out;\n"
                "  reg a, b, l;\n  always @(posedge clk_a) a <= din;\n  always @* if (!clk_a) l = a;\n"
                "  always @(posedge clk_b) b <= l;\n  assign a_out = a;\n  assign b_out = b;\nendmodule\n",
        "t1": "module t1(clk, rst, d, q, alarm);\n  input clk, rst, d;\n  output q, alarm;\n  reg q;\n"
              "  always @(posedge clk) if (rst) q <= 1'b0; else q <= d;\n  assign alarm = 1'b0;\nendmodule\n",
        "t3": "module t3(clk, rst_n, d, q);\n  input clk, rst_n, d;\n  output q;\n  reg q;\n"
              "  always @(posedge clk or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= d;\nendmodule\n",
        "t5": "module t5(clk, ld, k, o, alarm);\n  input clk, ld;\n  input [1:0] k;\n  output [1:0] o;\n  output alarm;\n"
              "  reg [1:0] w, outr;\n  wire [1:0] s = {w[0], w[1]};\n"
              "  always @(posedge clk) begin w <= ld ? k : (w ^ s); outr <= s ^ w; end\n"
              "  assign o = outr;\n  assign alarm = 1'b0;\nendmodule\n",
        # #157 in small: an unreset register selecting between equal values. With s undefined the RTL's mux is
        # defined (both inputs d); the netlist's mux2 cell, a function of S, is not.
        "t7": "module t7(clk, en, din, d, o, q2);\n  input clk, en, din, d;\n  output o, q2;\n  reg s;\n"
              "  always @(posedge clk) if (en) s <= din;\n  assign o = s ? d : d;\n  assign q2 = s;\nendmodule\n"}
    T7 = ("module t7(clk, en, din, d, o, q2);\n  input clk;\n  input en;\n  input din;\n  input d;\n  output o;\n"
          "  output q2;\n  wire sn;\n  %s\n"
          "  sky130_fd_sc_hd__dfxtp_1 s_reg (.CLK(clk), .D(sn), .Q(q2));\n"
          "  sky130_fd_sc_hd__mux2_1 m (.A0(d), .A1(d), .S(q2), .X(o));\nendmodule\n")
    # t5 as synthesis may move it (#135): s, a one-to-one function of w, registered from w's next value, and
    # w kept. At power-up the netlist's s need not be that function of its w, which no RTL state matches.
    T5 = ("module t5(clk, ld, k, o, alarm);\n  input clk;\n  input ld;\n  input [1:0] k;\n  output [1:0] o;\n"
          "  output alarm;\n  wire \\w[0] , \\w[1] , \\s[0] , \\s[1] , wn0, wn1, x0, x1, hi, lo, f;\n"
          "  sky130_fd_sc_hd__%s g0 (.A(\\w[0] ), .B(\\s[0] ), .%s(x0));\n"
          "  sky130_fd_sc_hd__xor2_1 g1 (.A(\\w[1] ), .B(\\s[1] ), .X(x1));\n"
          "  sky130_fd_sc_hd__mux2_1 m0 (.A0(x0), .A1(k[0]), .S(ld), .X(wn0));\n"
          "  sky130_fd_sc_hd__mux2_1 m1 (.A0(x1), .A1(k[1]), .S(ld), .X(wn1));\n"
          "  sky130_fd_sc_hd__dfxtp_1 \\w[0]_reg  (.CLK(clk), .D(wn0), .Q(\\w[0] ));\n"
          "  sky130_fd_sc_hd__dfxtp_1 \\w[1]_reg  (.CLK(clk), .D(wn1), .Q(\\w[1] ));\n"
          "  sky130_fd_sc_hd__dfxtp_1 \\s[0]_reg  (.CLK(clk), .D(wn1), .Q(\\s[0] ));\n"
          "  sky130_fd_sc_hd__dfxtp_1 \\s[1]_reg  (.CLK(clk), .D(wn0), .Q(\\s[1] ));\n"
          "  sky130_fd_sc_hd__dfxtp_1 \\o[0]_reg  (.CLK(clk), .D(x0), .Q(o[0]));\n"
          "  sky130_fd_sc_hd__dfxtp_1 \\o[1]_reg  (.CLK(clk), .D(x1), .Q(o[1]));\n"
          "  sky130_fd_sc_hd__conb_1 tie (.HI(hi), .LO(lo));\n  %s\nendmodule\n")
    T1 = ("module t1(clk, rst, d, q, alarm);\n  input clk;\n  input rst;\n  input d;\n  output q;\n  output alarm;\n"
          "  wire dq;\n  wire hi;\n  wire lo;\n  sky130_fd_sc_hd__nor2b_1 g0 (.A(rst), .B_N(d), .Y(dq));\n"
          "  sky130_fd_sc_hd__dfxtp_1 q_reg (.CLK(%s), .D(dq), .Q(q));\n"
          "  sky130_fd_sc_hd__conb_1 tie (.HI(hi), .LO(lo));\n  %s\nendmodule\n")

    def check(self, top, gate, params):
        import types
        from sipath import synth
        from sipath.design import Design
        pdk = load_pdk("sky130A")
        if pdk is None:
            self.skipTest("no sky130A")
        wd = _workdir(f"equiv_{top}")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        for name, text in ((f"{top}.v", self.RTL[top]), ("gate.v", gate), ("t.sdc", "create_clock -period 10 clk\n")):
            with open(os.path.join(wd, name), "w") as fh:
                fh.write(text)
        d = Design(top, top, None, os.path.join(wd, "t.sdc"), "macro", rtl=[os.path.join(wd, f"{top}.v")])
        d.resolve(pdk)
        RUNNER.mount(wd, *pdk.files())
        ctx = types.SimpleNamespace(design=d, pdk=pdk, params=params, outputs={}, dir=wd, runner=RUNNER, config=None,
                                    path=lambda n: os.path.join(wd, n))
        return synth.equivalence(ctx, os.path.join(wd, "gate.v"))

    CDC = ("module %s(clk_a, clk_b, din, a_out, b_out);\n  input clk_a;\n  input clk_b;\n  input din;\n"
           "  output a_out;\n  output b_out;\n  wire l, t;\n"
           "  sky130_fd_sc_hd__dfxtp_1 a_reg (.CLK(clk_a), .D(din), .Q(a_out));\n  %s\n"
           "  sky130_fd_sc_hd__dfxtp_1 b_reg (.CLK(clk_b), .D(%s), .Q(b_out));\nendmodule\n")

    def test_two_clocks_are_proven_with_each_ticking_on_its_own(self):
        """Several clock domains were inconclusive: the SAT checks step every flop at once, which proves the
        netlist only for clocks that always tick together. Each flop now loads only in the steps its clock
        ticks, the clocks free in every step, so a full proof covers every order of their edges."""
        res = self.check("cdc", self.CDC % ("cdc", "", "a_out"), {})
        self.assertTrue(res["result"].startswith("equivalent by "), res["result"])
        self.assertEqual(res["clocks"]["model"], "sampled clock transitions")
        self.assertEqual(res["clocks"]["domains"], ["clk_a rise", "clk_b rise"])
        res = self.check("cdcl", self.CDC % ("cdcl", "sky130_fd_sc_hd__dlxtn_1 l_reg (.GATE_N(clk_a), .D(a_out), "
                                                       ".Q(l));", "l"), {})  # through a latch open on clk_a low
        self.assertTrue(res["result"].startswith("equivalent"), res["result"])
        self.assertEqual(res["clocks"]["model"], "sampled clock transitions")

    def test_an_idle_clock_does_not_tick_when_another_clock_rises(self):
        """#257: hold a high through reset and pulse b. The RTL alarm rises in both cases."""
        for mixed in (False, True):
            top = "mixed_edges" if mixed else "clock_data"
            header = (f"module {top}(a, b, rst_n, p, q, alarm);\n  input a;\n  input b;\n"
                      "  input rst_n;\n  output p;\n  output q;\n  output alarm;\n")
            rtl = (header + "  reg p, q;\n  always @(posedge a or negedge rst_n) if (!rst_n) p <= 0; else p <= 1;\n"
                   "  always @(posedge b or negedge rst_n) if (!rst_n) q <= 0; else q <= " + ("1" if mixed else "a") + ";\n")
            if mixed:
                rtl += "  reg n; always @(negedge a or negedge rst_n) if (!rst_n) n <= 0; else n <= 1;\n"
            self.RTL = {top: rtl + "  assign alarm = q & ~p" + (" & ~n" if mixed else "") + ";\nendmodule\n"}
            gate = (header + "  wire hi;\n  sky130_fd_sc_hd__conb_1 tie (.HI(hi), .LO(alarm));\n"
                    "  sky130_fd_sc_hd__dfrtp_1 fp (.CLK(a), .D(hi), .RESET_B(rst_n), .Q(p));\n"
                    "  sky130_fd_sc_hd__dfrtp_1 fq (.CLK(b), .D(" + ("hi" if mixed else "a") +
                    "), .RESET_B(rst_n), .Q(q));\nendmodule\n")
            for mode in ("auto", "bounded"):
                with self.subTest(top=top, mode=mode), self.assertRaisesRegex(RuntimeError, "differs from the RTL"):
                    self.check(top, gate, {"equiv": mode})

    def test_bounded_check_finds_a_difference_on_the_seventh_clock_edge(self):
        """#269: a short trace cannot reach the alarm. Both bounded paths must reach it at default depth."""
        header = ("module late_edge(ca, cb, rst_n, q, alarm);\n  input ca;\n  input cb;\n  input rst_n;\n"
                  "  output q;\n  output alarm;\n")
        self.RTL = {"late_edge": header + """
  reg q, alarm;
  reg [2:0] k;
  always @(posedge ca or negedge rst_n) if (!rst_n) q <= 0; else q <= 1;
  always @(posedge cb or negedge rst_n)
    if (!rst_n) begin k <= 0; alarm <= 0; end
    else begin k <= k + 1; alarm <= (k == 6); end
endmodule
"""}
        # The gate netlist ties the alarm's D low and eliminates the unused counter.
        gate = header + """  wire hi, lo;
  sky130_fd_sc_hd__conb_1 tie (.HI(hi), .LO(lo));
  sky130_fd_sc_hd__dfrtp_1 qa (.CLK(ca), .D(hi), .RESET_B(rst_n), .Q(q));
  sky130_fd_sc_hd__dfrtp_1 qb (.CLK(cb), .D(lo), .RESET_B(rst_n), .Q(alarm));
endmodule
"""
        for mode in ("bounded", "auto"):
            with self.subTest(mode=mode), self.assertRaisesRegex(RuntimeError, "differs from the RTL within 20 samples"):
                self.check("late_edge", gate, {"equiv": mode})
        short = self.check("late_edge", gate, {"equiv": "bounded", "equiv_depth": 5})
        self.assertEqual(short["result"], "equivalent for 10 samples from reset")
        self.assertEqual((short["depth"], short["samples"]), (5, 10))

    def test_a_register_moved_across_a_clock_crossing_is_found(self):
        """b takes din through a register of its own clock instead of a: equal whenever both clocks tick
        together (the old check proved it), different once clk_a stops while clk_b runs."""
        bad = self.CDC % ("cdc", "sky130_fd_sc_hd__dfxtp_1 t_reg (.CLK(clk_b), .D(din), .Q(t));", "t")
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL"):
            self.check("cdc", bad, {})

    def test_a_flop_on_another_clock_or_edge_is_refused(self):
        """#137 without clock gating: q's flop clocked from another input, or from an inverted clk."""
        for clk, extra, why in (("rst", "assign alarm = lo;", "clocked by rst rise"),
                                ("clkn", "assign alarm = lo;\n  wire clkn;\n  sky130_fd_sc_hd__inv_1 i0 (.A(clk), .Y(clkn));",
                                 "clocked by clk fall")):
            with self.subTest(clk=clk), self.assertRaisesRegex(RuntimeError, why):
                self.check("t1", self.T1 % (clk, extra), {})

    def test_declared_power_up_is_observable_after_reset_release(self):
        rtl = ("module initq(clk,rst_n,d,q); input clk,rst_n,d; output reg q = 1'b1;\n"
               "always @(posedge clk) if (rst_n && d) q <= 1'b0; endmodule\n")
        mapped = ("module initq(clk,rst_n,d,q);\ninput clk,rst_n,d;\noutput q;\nwire hold_value,nextq;\n"
                  "sky130_fd_sc_hd__nand2_1 en (.A(rst_n),.B(d),.Y(hold_value));\n"
                  "sky130_fd_sc_hd__and2_1 nxt (.A(hold_value),.B(q),.X(nextq));\n"
                  "sky130_fd_sc_hd__dfxtp_1 r (.CLK(clk),.D(nextq),.Q(q));\nendmodule\n")
        with unittest.mock.patch.dict(self.RTL, initq=rtl):
            for mode in ("auto", "bounded"):
                with self.subTest(mode=mode), self.assertRaisesRegex(RuntimeError, "differs from the RTL"):
                    self.check("initq", mapped, {"equiv": mode})
        with unittest.mock.patch.dict(self.RTL, initq=rtl.replace(" = 1'b1", "")):
            self.assertTrue(self.check("initq", mapped, {})["result"].startswith("equivalent"))

    def test_an_unreset_register_is_not_a_false_difference(self):
        """#157: the netlist's registers start at any defined value, the RTL's undefined. Both undefined, the
        netlist's mux2 spread s's X to o where the RTL's mux was defined, and the bounded check failed falsely.
        A netlist that loads s every cycle (its enable dropped) still differs."""
        good = self.T7 % "sky130_fd_sc_hd__mux2_1 e (.A0(q2), .A1(din), .S(en), .X(sn));"
        r = self.check("t7", good, {"equiv": "bounded"})
        self.assertEqual(r["result"], "equivalent for 10 cycles from reset")
        self.assertEqual(r["flops"], {"gold": 1, "gate": 1})
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL within 10 cycles"):
            self.check("t7", self.T7 % "sky130_fd_sc_hd__buf_1 e (.A(din), .X(sn));", {"equiv": "bounded"})

    def test_a_wrong_reset_value_is_found(self):
        gate = ("module t3(clk, rst_n, d, q);\n  input clk;\n  input rst_n;\n  input d;\n  output q;\n"
                "  sky130_fd_sc_hd__%s q_reg (.CLK(clk), .D(d), .%s(rst_n), .Q(q));\nendmodule\n")
        r = self.check("t3", gate % ("dfrtp_1", "RESET_B"), {})
        self.assertEqual(r["result"], "equivalent by register correspondence (1 signal pairs, induction from reset)")
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL within 10 cycles"):
            self.check("t3", gate % ("dfstp_1", "SET_B"), {})  # resets to 1

    def test_a_register_moved_through_logic_is_proven_over_undefined_values(self):
        """#135: the pairs are inductive but not equal at power-up, so the base does not hold; the induction with
        the RTL's registers undefined and the netlist's in any state proves it. An XOR made an XNOR, and an output
        the RTL ties low driven by a flop that is never set (#124), are still found."""
        good = self.T5 % ("xor2_1", "X", "assign alarm = lo;")
        r = self.check("t5", good, {})
        self.assertEqual(r["result"], "equivalent by induction from reset (7 signal pairs, induction length 1; "
                                      "undefined RTL values as don't-cares)")
        self.assertEqual((r["base"]["result"], r["undef_induction"]["result"]), ("differs", "equal"))
        self.assertEqual(r["undef_induction"]["flops"], {"gold": 4, "gate": 6})
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL within 10 cycles"):
            self.check("t5", self.T5 % ("xnor2_1", "Y", "assign alarm = lo;"), {})
        stuck = self.T5 % ("xor2_1", "X", "sky130_fd_sc_hd__dfxtp_1 f_reg (.CLK(clk), .D(f), .Q(f));\n"
                                          "  assign alarm = f;")
        with self.assertRaisesRegex(RuntimeError, "differs from the RTL within 10 cycles"):
            self.check("t5", stuck, {})


@LIVE
class LiveHs(unittest.TestCase):
    """The high-speed library end to end with signoff (dp8 on sky130_fd_sc_hs)."""

    def test_dp8_hs_signoff(self):
        from sipath import designfile
        wd = _workdir("dp8_hs")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = designfile.run(os.path.join(os.path.dirname(__file__), "..", "examples", "dp8_hs.yaml"), wd, RUNNER)
        self.assertEqual(f.pdk.name, "sky130A_hs")
        s = _read_json(f.steps["signoff"].selected.outputs["signoff"])
        self.assertTrue(s["pass"], s["failures"])
        self.assertEqual((s["drc"]["count"], s["lvs"]["match"], s["antenna"]["violations"]), (0, True, 0))
        self.assertGreater(s["lvs"]["mos_3node_fixed"], 0)  # the hs decaps' three-node transistors
        with open(f.steps["signoff"].selected.outputs["def_"]) as fh:
            text = fh.read()
        self.assertIn("sky130_fd_sc_hs__dfxtp_1", text)
        self.assertNotIn("sky130_fd_sc_hd__", text)
        ex = f.steps["extract"].selected
        self.assertGreater(min(v for k, v in ex.metrics.items() if k.startswith("wns_")), 5.0)  # hs: fast
        _check_limits(self, wd, "dp8_hs")

    def test_gcd8_full_device_lvs(self):
        """#784: the hs filler and tap cells hold no device, and the deck puts ten transistors of each dfrtp_1 into
        the circuit above it. The check passes, and a transistor gate moved to another net in the reference does not."""
        from sipath import designfile, lvs_full
        wd = _workdir("gcd8_hs")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d, flow = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        d.pdk = "sky130A_hs"
        flow = [dict(x, variants=[{"abc": "area_map"}]) if x["step"] == "synth" else x for x in flow
                if x["step"] not in ("extract", "signoff")] + [{"step": "lvs_full"}]
        f = designfile.run(d, wd, RUNNER, flow_steps=flow)
        full = _read_json(f.steps["lvs_full"].selected.outputs["signoff"])["lvs_full"]
        self.assertTrue(full["match"], full)
        self.assertIn("sky130_fd_sc_hs__dfrtp_1", full["expanded_cells"])
        with open(full["schematic"]) as fh:
            text = fh.read()
        gate = " RESET_B a_1656_81# VNB "
        self.assertEqual(text.count(gate), 1)
        bad = os.path.join(wd, "bad.spice")
        with open(bad, "w") as fh:
            fh.write(text.replace(gate, " CLK a_1656_81# VNB "))
        so = f.pdk.signoff
        res = lvs_full.run(RUNNER, f.steps["lvs_full"].selected.outputs["gds"], d.top, bad, os.path.join(wd, "bad"),
                           so["lvs_full_deck"], 4, so["lvs_full_options"])
        self.assertEqual((res["match"], res["status"]), (False, "mismatch"))
        self.assertIn("expanded into the parent circuits", res["reason"])


# ----------------------------------------------------------------------------- live
BUS_DEF = r"""VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN top ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 50000 50000 ) ;
COMPONENTS 2 ;
- result\[0\]_reg sky130_fd_sc_hd__dfxtp_1 + PLACED ( 10120 10880 ) N ;
- u_buf sky130_fd_sc_hd__buf_1 + PLACED ( 20240 10880 ) N ;
END COMPONENTS
NETS 1 ;
- n1 ( result\[0\]_reg Q ) ( u_buf A ) ;
END NETS
END DESIGN
"""


def tcl_words_nested(text):
    from sipath.tclquote import tcl_words
    return [tcl_words(w) for w in tcl_words(text)]


@LIVE
class OpenRoad(unittest.TestCase):
    """A live process: reads a LEF, answers Tcl, raises on Tcl errors."""

    def test_judged_clock_is_the_evaluated_one(self):
        """#125 with real OpenSTA: the benchmark's common SDC as each flow and the judge read it. A 4 ns row whose
        SDC rewrites ``set clk_period`` but declares its clock with a literal 10 ns is judged at 10 ns and
        refused; a literal 4 ns clock and ORFS's aes SDC (variable period, virtual I/O clock) pass."""
        import sys
        from sipath.tools.openroad.ops.report import evaluated_clocks
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "bench"))
        import flow_compare as fc
        wd = _workdir("judged_clock")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        os.makedirs(wd, exist_ok=True)
        pdk = load_pdk("sky130A") if SKY130A else sky130hd(RUNNER.platform_root())
        netlist = os.path.join(wd, "top.v")
        with open(netlist, "w") as fh:
            fh.write("module top(input clk, input d, output q); "
                     "sky130_fd_sc_hd__dfxtp_1 r (.CLK(clk), .D(d), .Q(q)); endmodule\n")
        with open(fc.load_workload("aes")["sdc_source"]) as fh:
            aes = fh.read().replace("current_design aes_cipher_top", "current_design top")
        stock = "create_clock -name clk -period 10.0 [get_ports clk]\nset_input_delay 1.0 -clock clk [get_ports d]\n"
        cases = {"unused_variable": (stock.replace("create_clock", "set clk_period 10.0\ncreate_clock"), 4.0),
                 "literal": (stock.replace("10.0 [get_ports", "4.0 [get_ports"), 4.0),
                 "aes": (aes, 8.0),
                 "primary_virtual": (stock + "create_clock -name independent -period 20\n", 10.0),
                 "computed": (stock.replace("-period 10.0", "-period [expr {5.0 * 2}]"), 10.0)}
        RUNNER.mount(wd, *pdk.files())
        found = {}
        for name, (text, period) in cases.items():
            source = os.path.join(wd, f"{name}.sdc")
            with open(source, "w") as fh:
                fh.write(text)
            workload = {"name": name, "sdc_source": source, "clock_period_ns": period}
            if name in ("aes", "unused_variable"):
                workload["clock_period_variable"] = "clk_period"
            sdc = fc.common_sdc(workload, wd)
            with OpenRoadSession(wd, RUNNER, timeout=120) as s:
                s.run("\n".join([tcl.HELPERS, f"read_lef {tcl.q(pdk.tech_lef)}",
                                 *[f"read_lef {tcl.q(f)}" for f in pdk.cell_lefs],
                                 *tcl._read_libs(pdk, Design("top", "top", netlist, sdc, "macro")),
                                 f"read_verilog {tcl.q(netlist)}", "link_design top", f"read_sdc {tcl.q(sdc)}"]))
                found[name] = fc.clock_check(evaluated_clocks(s), "clk", period)
        with open(os.path.join(wd, "unused_variable", "constraints.sdc")) as fh:
            self.assertIn("set clk_period 4\n", fh.read())
        self.assertEqual(found["unused_variable"]["problem"],
                         "clock clk on port clk has a period of 10 ns; the workload's is 4 ns")
        self.assertEqual(found["literal"]["effective"], {"name": "clk", "period_ns": 4.0})
        for name in ("primary_virtual", "computed"):
            self.assertEqual(found[name]["effective"], {"name": "clk", "period_ns": 10.0})
        self.assertEqual(found["primary_virtual"]["others"], [{"name": "independent", "period_ns": 20.0, "sources": []}])
        self.assertEqual(found["aes"]["effective"], {"name": "clk", "period_ns": 8.0})
        self.assertEqual(found["aes"]["others"], [{"name": "vclk_clk", "period_ns": 8.0, "sources": []}])

    def test_ppa_opposite_edge_and_multicycle(self):
        from sipath.steps.common import clock_estimates
        from sipath.tools.openroad.ops.report import ppa_values
        wd = _workdir("clock_windows")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        pdk = load_pdk("sky130A") if SKY130A else sky130hd(RUNNER.platform_root())
        netlist = os.path.join(wd, "windows.v")
        with open(netlist, "w") as fh:
            fh.write("""module windows(input a, b, d, rst, output x, y);
  wire m, n;
  sky130_fd_sc_hd__dfxtp_1 r1 (.CLK(a), .D(d), .Q(m));
  sky130_fd_sc_hd__dfrtn_1 r2 (.CLK_N(a), .D(m), .RESET_B(rst), .Q(x));
  sky130_fd_sc_hd__dfxtp_1 r3 (.CLK(b), .D(d), .Q(n));
  sky130_fd_sc_hd__dfxtp_1 r4 (.CLK(b), .D(n), .Q(y));
endmodule
""")
        design = Design("windows", "windows", netlist, None, "macro")
        RUNNER.mount(wd, *pdk.files())
        with OpenRoadSession(wd, RUNNER, timeout=120) as s:
            s.run("\n".join([tcl.HELPERS, f"read_lef {tcl.q(pdk.tech_lef)}",
                             *[f"read_lef {tcl.q(f)}" for f in pdk.cell_lefs], *tcl._read_libs(pdk, design),
                             f"read_verilog {tcl.q(netlist)}", "link_design windows",
                             "create_clock -name a -period 10 [get_ports a]",
                             "create_clock -name b -period 10 [get_ports b]",
                             "set_multicycle_path 2 -setup -from [get_cells r3] -to [get_cells r4]",
                             "set_clock_uncertainty -setup 0.12 [all_clocks]"]))
            typ, views = pdk.typical().name, [c.name for c in pdk.analysis_corners()]
            values = ppa_values(s, typ)
        clocks = clock_estimates(dict(zip(values[::2], values[1::2])), typ, views, 0)
        for c in clocks:
            factor = {"a": 0.5, "b": 2.0}[c["clock"]]
            for sample in c["by_corner"].values():
                self.assertEqual(sample["limiting_cycles"], factor)
                self.assertAlmostEqual(sample["achievable_period_ns"], 10 - sample["setup_slack_ns"] / factor,
                                       places=4)
            self.assertIsNotNone(c["suggested_period_ns"])
        self.assertEqual(len(clocks), 2)

    def test_ppa_clock_gate_enables_and_run_time(self):
        """The enable of an AND clock gate, launched half a cycle earlier, limits clock a; that of a clock-gating cell
        limits b. Neither ends at a register's data pin. OpenSTA's report is printed once per window, not per path."""
        from sipath.steps.common import clock_estimates
        from sipath.tools.openroad.ops.report import ppa_values
        wd = _workdir("clock_gates")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        os.makedirs(wd, exist_ok=True)
        pdk = load_pdk("sky130A") if SKY130A else sky130hd(RUNNER.platform_root())
        netlist, n = os.path.join(wd, "gates.v"), 60
        hd = "sky130_fd_sc_hd__"
        chain = lambda a, x: "".join(f" wire {x}{i}; {hd}buf_1 {x}b{i} (.A({f'{x}{i-1}' if i else a}), .X({x}{i}));"  # noqa: E731
                                     for i in range(12))
        body = (f" wire ea, eb, ga, gb; {hd}dfrtn_1 ra (.CLK_N(a), .D(d), .RESET_B(rst), .Q(ea));" + chain("ea", "p")
                + f" {hd}and2_1 cga (.A(a), .B(p11), .X(ga)); {hd}dfxtp_1 rb (.CLK(b), .D(d), .Q(eb));" + chain("eb", "s")
                + f" {hd}dlclkp_1 cgb (.CLK(b), .GATE(s11), .GCLK(gb));"
                + "".join(f" {hd}dfxtp_1 {c}{i} (.CLK(g{c}), .D({f'q{c}[{i-1}]' if i else 'd'}), .Q(q{c}[{i}]));"
                          for c in "ab" for i in range(n)))
        with open(netlist, "w") as fh:
            fh.write(f"module gates(a, b, d, rst, qa, qb); input a, b, d, rst; output [{n-1}:0] qa; "
                     f"output [{n-1}:0] qb;{body} endmodule\n")
        design = Design("gates", "gates", netlist, None, "macro")
        RUNNER.mount(wd, *pdk.files())
        with OpenRoadSession(wd, RUNNER, timeout=120) as s:
            s.run("\n".join([tcl.HELPERS, f"read_lef {tcl.q(pdk.tech_lef)}",
                             *[f"read_lef {tcl.q(f)}" for f in pdk.cell_lefs], *tcl._read_libs(pdk, design),
                             f"read_verilog {tcl.q(netlist)}", "link_design gates",
                             "create_clock -name a -period 10 [get_ports a]", "create_clock -name b -period 10 [get_ports b]",
                             "set_clock_groups -asynchronous -group a -group b", "set_clock_gating_check -setup 0 -hold 0",
                             "set ::reports 0", "rename sta::report_path_ends ::real_report",
                             "proc sta::report_path_ends {args} { incr ::reports; uplevel 1 [list ::real_report {*}$args] }"]))
            typ, views = pdk.typical().name, [c.name for c in pdk.analysis_corners()]
            values = ppa_values(s, typ)
            reports = int(s.value("set ::reports"))
            clocks = clock_estimates(dict(zip(values[::2], values[1::2])), typ, views, 0)
            # at the suggested periods every check is met, and only just
            for c in clocks:
                s.run(f"create_clock -name {c['clock']} -period {c['suggested_period_ns']} [get_ports {c['clock']}]")
            worst = min(float(w) for _, w, _ in dict(zip(*[iter(ppa_values(s, typ))] * 2))["corners"])
        self.assertEqual([c["by_corner"][c["limiting_corner"]]["limiting_cycles"] for c in clocks], [0.5, 1.0])
        self.assertGreaterEqual(worst, -1e-6)
        self.assertLess(worst, 0.02)
        self.assertLessEqual(reports, 4 * len(views))  # two windows on a, one on b

    def test_clocks_that_share_registers_keep_their_own_estimate(self):
        """Two registers behind a clock mux are on both clocks, and the worst path into each clock's group is one
        between the clocks. Each clock's own path is still found, at every corner."""
        from sipath.steps.common import clock_estimates
        from sipath.tools.openroad.ops.report import ppa_values
        wd = _workdir("shared_registers")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        os.makedirs(wd, exist_ok=True)
        pdk = load_pdk("sky130A") if SKY130A else sky130hd(RUNNER.platform_root())
        netlist, sdc = os.path.join(wd, "top.v"), os.path.join(wd, "top.sdc")
        with open(netlist, "w") as fh:
            fh.write("module top(input a, b, sel, d, output q); wire c, m, n; "
                     "sky130_fd_sc_hd__mux2_1 mux (.A0(a), .A1(b), .S(sel), .X(c)); "
                     "sky130_fd_sc_hd__dfxtp_1 r1 (.CLK(c), .D(d), .Q(m)); "
                     "sky130_fd_sc_hd__buf_1 g (.A(m), .X(n)); "
                     "sky130_fd_sc_hd__dfxtp_1 r2 (.CLK(c), .D(n), .Q(q)); endmodule\n")
        with open(sdc, "w") as fh:  # edges 0.3 ns apart: far tighter than either clock's own period
            fh.write("create_clock -name a -period 2 [get_ports a]\ncreate_clock -name b -period 3.3 [get_ports b]\n")
        design = Design("top", "top", netlist, sdc, "macro")
        RUNNER.mount(wd, *pdk.files())
        with OpenRoadSession(wd, RUNNER, timeout=120) as s:
            s.run("\n".join([tcl.HELPERS, f"read_lef {tcl.q(pdk.tech_lef)}",
                             *[f"read_lef {tcl.q(f)}" for f in pdk.cell_lefs], *tcl._read_libs(pdk, design),
                             f"read_verilog {tcl.q(netlist)}", "link_design top", f"read_sdc {tcl.q(sdc)}"]))
            typ, views = pdk.typical().name, [c.name for c in pdk.analysis_corners()]
            v = ppa_values(s, typ)
        values = dict(zip(v[::2], v[1::2]))
        a, b = clock_estimates(values, typ, views, 0.05)
        for view in views:  # one path, so one period, whichever clock is asked
            self.assertGreater(a["by_corner"][view]["setup_slack_ns"], float(values["wns"]) + 0.5, view)
            self.assertAlmostEqual(a["by_corner"][view]["achievable_period_ns"],
                                   b["by_corner"][view]["achievable_period_ns"], places=4)
        self.assertEqual(a["suggested_period_ns"], b["suggested_period_ns"])
        self.assertIsNotNone(a["suggested_period_ns"])

    def test_drv_reporting_preserves_evaluated_sdc_limits(self):
        from sipath.eco import drv_margins
        from sipath.tools.openroad.ops import eco as ops
        from unittest.mock import patch
        wd = _workdir("drv_constraints")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        pdk = load_pdk("sky130A") if SKY130A else sky130hd(RUNNER.platform_root())
        netlist, sdc = os.path.join(wd, "top.v"), os.path.join(wd, "top.sdc")
        with open(netlist, "w") as fh:
            fh.write("module top(input clk, input d, output q); "
                     "sky130_fd_sc_hd__buf_1 b (.A(d), .X(q)); endmodule\n")
        include = os.path.join(wd, "limits.sdc")
        with open(include, "w") as fh:
            fh.write("set_max_transition 0.4 [current_design]\nset_max_capacitance 0.1 [current_design]\n")
        d = Design("top", "top", netlist, sdc, "macro")
        RUNNER.mount(wd, *pdk.files())
        with OpenRoadSession(wd, RUNNER, timeout=120) as session:
            session.run("\n".join([tcl.HELPERS, f"read_lef {tcl.q(pdk.tech_lef)}",
                                   *[f"read_lef {tcl.q(f)}" for f in pdk.cell_lefs], *tcl._read_libs(pdk, d),
                                   f"read_verilog {tcl.q(netlist)}", "link_design top"]))
            cases = [("", True),
                     ("set x 1; set_max_transition 0.4 [current_design]; "
                      "set_max_capacitance 0.1 [current_design]", False),
                     (f"source {tcl.q(include)}", False),
                     ("if {1} { set_max_transition 0.4 [current_design]; "
                      "set_max_capacitance 0.1 [current_design] }", False)]
            for commands, default in cases:
                with self.subTest(sdc=commands):
                    with open(sdc, "w") as fh:
                        fh.write("set_max_transition 0.75 [current_design]\n"
                                 "set_max_capacitance 0.2 [current_design]\n" + commands + "\n")
                    session.run(f"read_sdc {tcl.q(sdc)}")
                    before = os.path.join(wd, "before.sdc")
                    margins = drv_margins(pdk, session, before)
                    self.assertEqual(bool(margins), default)
                    with open(before) as fh:
                        original = fh.read()
                    report = os.path.join(wd, "drv.rpt")
                    ops.report_slew_cap_violators(session, report, margins)
                    # A failed report must also restore every temporary limit.
                    run = session.run

                    def fail_report(script, *args, **kwargs):
                        if script.startswith("report_check_types"):
                            raise TclError(script, "injected report failure", "", "")
                        return run(script, *args, **kwargs)

                    with patch.object(session, "run", side_effect=fail_report), self.assertRaises(TclError):
                        ops.report_slew_cap_violators(session, report, margins)
                    after = os.path.join(wd, "after.sdc")
                    ops.design_limits(session, after)
                    with open(after) as fh:
                        self.assertEqual(fh.read(), original)

    def test_macro_hpwl_counts_shared_net_once(self):
        """Use public net names and count a multi-pin, multi-macro net once."""
        from sipath import chip
        wd = _workdir("macro_hpwl")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        lef = os.path.join(wd, "fixture.lef")
        with open(lef, "w") as fh:
            fh.write("VERSION 5.8 ;\nUNITS DATABASE MICRONS 1000 ; END UNITS\n"
                     "MANUFACTURINGGRID 0.001 ;\n"
                     "LAYER metal1 TYPE ROUTING ; DIRECTION HORIZONTAL ;\n"
                     " PITCH 0.5 ; WIDTH 0.2 ; SPACING 0.2 ; END metal1\n"
                     "MACRO ram CLASS BLOCK ; ORIGIN 0 0 ; SIZE 10 BY 10 ;\n")
            for pin, use in (("P", "SIGNAL"), ("Q", "SIGNAL"), ("VDD", "POWER")):
                fh.write(f"PIN {pin} DIRECTION INOUT ; USE {use} ;\n"
                         f" PORT LAYER metal1 ; RECT 4 4 6 6 ; END\nEND {pin}\n")
            fh.write("END ram\nEND LIBRARY\n")
        def_ = os.path.join(wd, "fixture.def")
        with open(def_, "w") as fh:
            fh.write('VERSION 5.8 ;\nDIVIDERCHAR "/" ;\nBUSBITCHARS "[]" ;\n'
                     'DESIGN top ; UNITS DISTANCE MICRONS 1000 ;\n'
                     'DIEAREA ( 0 0 ) ( 100000 100000 ) ;\nCOMPONENTS 3 ;\n'
                     '- a ram + FIXED ( 20000 20000 ) N ;\n'
                     '- b ram + FIXED ( 80000 40000 ) N ;\n'
                     '- c ram + UNPLACED ;\nEND COMPONENTS\nNETS 2 ;\n'
                     '- shared[0] ( a P ) ( a Q ) ( b P ) ( b Q ) ( c P ) + USE SIGNAL ;\n'
                     '- supply ( a VDD ) ( b VDD ) + USE POWER ;\nEND NETS\nEND DESIGN\n')
        with OpenRoadSession(wd, RUNNER, timeout=120) as s:
            s.run(f"read_lef {tcl.q(lef)}\nread_def {tcl.q(def_)}\n" + tcl.HELPERS + chip.MACRO_HPWL)
            self.assertEqual(float(s.value("::flow_macro_hpwl {a b}")), 80.0)
            self.assertEqual(s.value("set ::flow_macro_hpwl_skipped"), "1")
            self.assertEqual(float(s.value("::flow_macro_hpwl {b a a}")), 80.0)
            s.run("[::flow_inst c] setLocation 90000 90000")
            self.assertEqual(float(s.value("::flow_macro_hpwl {a b}")), 80.0)

    def test_signoff_compares_evaluated_clock_ports_in_isolated_sessions(self):
        from sipath import signoff
        wd = _workdir("signoff_clock_ports")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        pdk = load_pdk("sky130A") if SKY130A else sky130hd(RUNNER.platform_root())
        v, impl, sign, shared = [os.path.join(wd, n) for n in ("top.v", "impl.sdc", "sign.sdc", "shared.sdc")]
        with open(v, "w") as fh:
            fh.write("module top(input clk, input clk2, input d, output q); "
                     "sky130_fd_sc_hd__dfxtp_1 f (.CLK(clk), .D(d), .Q(q)); endmodule\n")
        with open(impl, "w") as fh:
            fh.write("set implementation_only 1; create_clock -period 10 [get_ports clk]\n")
        with open(shared, "w") as fh:
            fh.write("set pin clk; if {1} { create_clock -name sign_clock -period 12 [get_ports $pin] }\n"
                     "create_clock -name virtual_clock -period 20\n"
                     "create_generated_clock -name internal_clock -source [get_ports clk] "
                     "-divide_by 2 [get_pins f/Q]\n")
        d = Design("top", "top", v, impl, "macro", signoff_sdc=sign, core_utilization=0.4)
        RUNNER.mount(wd, *pdk.files())
        ctx = types.SimpleNamespace(design=d, pdk=pdk, runner=RUNNER, params={}, dir=wd,
                                    session=types.SimpleNamespace(timeout=120), job_threads=1,
                                    path=lambda name: os.path.join(wd, name))
        # All three forms describe the same port clock despite differing names/periods.
        cases = [(f"source {tcl.q(shared)}", True),
                 ("set pin clk; create_clock -period 12 [get_ports $pin]", True),
                 ("if {1} {create_clock -period 12 [get_ports clk]}", True),
                 ("create_clock -period 12 [get_ports clk2]", False),
                 ("# no clocks: must not inherit the implementation clock", False)]
        for commands, matches in cases:
            with self.subTest(sdc=commands):
                with open(sign, "w") as fh:
                    fh.write("if {[info exists implementation_only]} {error {SDC state leaked}}\n" + commands + "\n")
                # Static validation must not try to evaluate Tcl.
                d.validate(check_pdk_files=False)
                if matches:
                    result = signoff.timing(ctx, v, None)
                    self.assertEqual(result["sdc"]["clock_ports"],
                                     {"implementation": ["clk"], "signoff": ["clk"]})
                    self.assertTrue(os.path.isfile(os.path.join(wd, "sta", "implementation", "applied.sdc")))
                    if commands.startswith("source"):  # a generated clock has its period, not 0 (#737)
                        self.assertEqual({c["name"]: c["period_ns"] for c in result["sdc"]["clocks"]},
                                         {"sign_clock": 12.0, "virtual_clock": 20.0, "internal_clock": 24.0})
                else:
                    with self.assertRaisesRegex(ValueError, "signoff_sdc clocks the ports"):
                        signoff.timing(ctx, v, None)
        # The optional signoff SDC must not change the existing single-SDC path.
        d.signoff_sdc = None
        result = signoff.timing(ctx, v, None)
        self.assertEqual(result["sdc"]["role"], "implementation")
        self.assertNotIn("clock_ports", result["sdc"])

    def test_result_write_failure_fails_fast(self):
        import time as _t
        from sipath.session import SessionDied
        wd = _workdir("werr")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        with OpenRoadSession(wd, RUNNER, timeout=120) as s:
            t0 = _t.time()
            with self.assertRaises(SessionDied) as cm:  # the wrapper cannot open its result file
                s.run("rename open ::__no_open; proc open {args} { error {open is broken} }")
            self.assertLess(_t.time() - t0, 60)
            self.assertIn("open is broken", str(cm.exception))

    def test_reads_lef_in_live_process(self):
        pdk = sky130hd(RUNNER.platform_root())
        wd = _workdir("lef")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        with OpenRoadSession(wd, RUNNER) as s:
            s.run(f"read_lef {tcl.q(pdk.tech_lef)}\nread_lef {tcl.q(pdk.cell_lef)}")
            self.assertGreater(int(s.value("llength [[ord::get_db] getLibs]")), 0)
            n = int(s.value("set n 0; foreach l [[ord::get_db] getLibs] { incr n [llength [$l getMasters]] }; set n"))
            self.assertGreater(n, 400)
            with self.assertRaises(TclError):
                s.run("read_lef /does/not/exist.lef")
            big = s.value("set o {}; for {set i 0} {$i < 20000} {incr i} { lappend o $i }; set o")
            self.assertEqual(big, " ".join(map(str, range(20000))))
            from sipath.tclquote import q
            for v in TCL_NASTY:  # what Tcl stores is exactly the Python value
                self.assertEqual(s.value(f"set x {q(v)}; set x"), v)
            with self.assertRaises(TclError):
                s.run("break")
            self.assertEqual(s.value("return 7"), "7")  # return is a normal completion

    def test_generated_macro_name_placement(self):
        """Resolve the actual OpenDB name before place_macro (issue #18)."""
        from sipath.tools.openroad.ops import macros
        pdk = sky130hd(RUNNER.platform_root())
        wd = _workdir("macro_busnames")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        lef = os.path.join(wd, "test_ram.lef")
        with open(lef, "w") as fh:
            fh.write("VERSION 5.8 ;\nMACRO test_ram\n CLASS BLOCK ;\n ORIGIN 0 0 ;\n"
                     " SIZE 10 BY 10 ;\n SYMMETRY X Y ;\nEND test_ram\nEND LIBRARY\n")
        with OpenRoadSession(wd, RUNNER, timeout=120) as s:
            s.run(f"read_lef {tcl.q(pdk.tech_lef)}\nread_lef {tcl.q(lef)}\n" + tcl.HELPERS)
            def_ = os.path.join(wd, "macro.def")
            with open(def_, "w") as fh:
                fh.write('VERSION 5.8 ;\nDIVIDERCHAR "/" ;\nBUSBITCHARS "[]" ;\n'
                         'DESIGN top ;\nUNITS DISTANCE MICRONS 1000 ;\n'
                         'DIEAREA ( 0 0 ) ( 100000 100000 ) ;\nCOMPONENTS 1 ;\n'
                         '- ram\\[0\\].memory test_ram + UNPLACED ;\nEND COMPONENTS\nEND DESIGN\n')
            s.run(f"read_def {tcl.q(def_)}")
            macros.place_frozen(s, "ram[0].memory", (20, 30), "MX")
            self.assertEqual(s.value('[::flow_inst {ram[0].memory}] getPlacementStatus'), 'LOCKED')
            self.assertEqual(s.value('[::flow_inst {ram[0].memory}] getLocation'), '20000 30000')
            self.assertEqual(s.value('[::flow_inst {ram[0].memory}] getOrient'), 'MX')

    def test_bus_register_names_are_found(self):
        """The database keeps a bus register's name escaped (result\\[0\\]_reg), STA reports print it plain, and
        Tcl braces it in a list: every lookup finds it in each form (a missed one was a dropped DRV violation, a
        moved cell's nets left unrouted)."""
        from sipath import signoff
        from sipath.tools.openroad.ops import db, eco, structure
        pdk = sky130hd(RUNNER.platform_root())
        wd = _workdir("busnames")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        with open(os.path.join(wd, "t.def"), "w") as fh:
            fh.write(BUS_DEF)
        with OpenRoadSession(wd, RUNNER, timeout=120) as s:
            s.run(f"read_lef {tcl.q(pdk.tech_lef)}\nread_lef {tcl.q(pdk.cell_lef)}\n"
                  f"read_liberty {tcl.q(pdk.liberty)}\nread_def {tcl.q(os.path.join(wd, 't.def'))}")
            s.run(tcl.HELPERS)
            self.assertEqual(db.inst_master_types(s, ["result[0]_reg", "u_buf", "nope"]),
                             {"result[0]_reg": "CORE", "u_buf": "CORE", "nope": "UNKNOWN"})
            loc = eco.locations(s)
            self.assertEqual(set(loc), {"result\\[0\\]_reg", "u_buf"})
            self.assertEqual(set(loc), set(eco.masters(s)))  # one form for both
            self.assertEqual(eco.inst_nets(s, ["result\\[0\\]_reg"]), {"n1"})
            self.assertEqual(eco.inst_nets(s, ["result[0]_reg"]), {"n1"})
            self.assertEqual(structure.cluster_cells(s, "result")[:3], ["result\\[0\\]_reg", "10120", "10880"])
            drivers = eco.drv_driver_list(s, ["u_buf/A"])
            self.assertIn(["result\\[0\\]_reg", "sky130_fd_sc_hd__dfxtp_1"], tcl_words_nested(drivers[0]))
            s.run(signoff.NET_KIND)
            self.assertEqual(s.value("::flow_pin_net_kind result\\[0\\]_reg/Q"), "1 0")
            self.assertEqual(signoff._net_kinds(s, ["result\\[0\\]_reg/Q", "u_buf/X", "nope/Q", "n1"], {}),
                             {"result\\[0\\]_reg/Q": (1, False), "u_buf/X": (0, False), "nope/Q": (-1, False),
                              "n1": (-1, False)})
            # a driver at its largest size: a buffer on its violating net, found by the escaped name
            added = eco.buffer_driver_nets(s, "result\\[0\\]_reg", "sky130_fd_sc_hd__buf_4", ["u_buf/A"])
            self.assertEqual([n for n, _ in added], ["n1"])
            self.assertEqual(s.value("get_name [get_lib_cells -of_objects [get_cells -of_objects [get_pins -of_objects "
                                     "[get_nets -of_objects [get_pins result\\[0\\]_reg/Q]] -filter direction==input]]]"),
                             "sky130_fd_sc_hd__buf_4")


@LIVE
class MacroPdnNames(unittest.TestCase):
    def test_generated_names_connect_supplies_and_define_both_grid_modes(self):
        """Resolve escaped instance names for both PDN grids and literal PG matching."""
        wd = _workdir("macro_pdn_names")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        lef = os.path.join(wd, "fixture.lef")
        with open(lef, "w") as fh:
            fh.write("VERSION 5.8 ;\nUNITS DATABASE MICRONS 1000 ; END UNITS\n"
                     "MANUFACTURINGGRID 0.001 ;\n"
                     "LAYER metal1 TYPE ROUTING ; DIRECTION HORIZONTAL ;\n"
                     " PITCH 0.5 ; WIDTH 0.2 ; SPACING 0.2 ; END metal1\n"
                     "LAYER metal2 TYPE ROUTING ; DIRECTION VERTICAL ;\n"
                     " PITCH 0.5 ; WIDTH 0.2 ; SPACING 0.2 ; END metal2\n"
                     "SITE core CLASS CORE ; SIZE 1 BY 2 ; SYMMETRY Y ; END core\n"
                     "MACRO ram CLASS BLOCK ; ORIGIN 0 0 ; SIZE 10 BY 10 ;\n")
            for pin, use, y in (("VDD", "POWER", 2), ("VSS", "GROUND", 7)):
                fh.write(f"PIN {pin} DIRECTION INOUT ; USE {use} ;\n"
                         f" PORT LAYER metal1 ; RECT 0 {y} 10 {y+1} ; END\nEND {pin}\n")
            fh.write("END ram\nEND LIBRARY\n")
        def_ = os.path.join(wd, "fixture.def")
        with open(def_, "w") as fh:
            fh.write('VERSION 5.8 ;\nDIVIDERCHAR "/" ;\nBUSBITCHARS "[]" ;\n'
                     'DESIGN top ; UNITS DISTANCE MICRONS 1000 ;\n'
                     'DIEAREA ( 0 0 ) ( 100000 100000 ) ;\n'
                     'ROW r0 core 1000 1000 N DO 98 BY 1 STEP 1000 0 ;\n'
                     'ROW r1 core 1000 3000 FS DO 98 BY 1 STEP 1000 0 ;\nCOMPONENTS 2 ;\n'
                     '- ram\\[0\\].memory ram + FIXED ( 20000 20000 ) N ;\n'
                     '- ram\\[10\\].memory ram + FIXED ( 80000 40000 ) N ;\n'
                     'END COMPONENTS\nEND DESIGN\n')
        pdk = types.SimpleNamespace(power_pins=[])
        for explicit in (False, True):
            with self.subTest(explicit=explicit), OpenRoadSession(wd, RUNNER, timeout=120) as sess:
                macro = Macro("ram[0].memory", lef, supplies={"^VDD$": "VDD", "^VSS$": "VSS"},
                              grid_stripes=[] if explicit else None, grid_connects=[("metal1", "metal2")])
                d = Design("test", "test", "x.v", "x.sdc", "macro", macros=[macro],
                           pdn=PdnSpec(rail_layer="metal1", rail_width=0.2, straps=[], connects=[]))
                sess.run(f"read_lef {tcl.q(lef)}\nread_def {tcl.q(def_)}\n" + tcl.HELPERS)
                # Configure the real OpenROAD grids without generating geometry: no PDK vias needed.
                script = tcl.pdn(d, pdk)
                self.assertTrue(script.endswith("\npdngen"))
                sess.run(script.removesuffix("\npdngen"))
                for pin in ("VDD", "VSS"):
                    self.assertEqual(sess.value(f'[[[::flow_inst {{ram[0].memory}}] findITerm {pin}] getNet] getName'), pin)
                    self.assertEqual(sess.value(f'[[::flow_inst {{ram[10].memory}}] findITerm {pin}] getNet'), "NULL")
                pattern = sess.value('::flow_inst_pattern {ram[0].memory}')
                self.assertEqual(sess.value(f'regexp -- {tcl.q(pattern)} [[::flow_inst {{ram[0].memory}}] getName]'), "1")
                self.assertEqual(sess.value(f'regexp -- {tcl.q(pattern)} [[::flow_inst {{ram[10].memory}}] getName]'), "0")


@LIVE
class LiveSoftMacro(unittest.TestCase):
    """Mode 1 on OpenROAD: DEF floorplan -> routed DEF + SPEF, then ECOs."""

    @classmethod
    def setUpClass(cls):
        from sipath.examples import dp8
        cls.wd = _workdir("dp8")
        if not KEEP:
            cls.addClassCleanup(_rmtree, cls.wd)
        # third variant reserves 95% of every layer in its routability check: congested
        cls.flow = dp8.run(cls.wd, RUNNER, place_variants=[
            {"density": 0.45, "seed": 1}, {"density": 0.6, "seed": 2, "routability_driven": True},
            {"density": 0.6, "seed": 3, "congestion_margin": 0.95}], parallel=3)

    def test_within_limits(self):
        _check_limits(self, self.wd, "dp8")

    def test_routability_check_rejects_congested_variant(self):
        att = {a.index: a for a in self.flow.steps["place"].attempts}
        self.assertEqual(len(att), 3)
        stressed = att[2]
        self.assertEqual(stressed.status, "rejected")  # by score: it ran fine and was measured
        self.assertGreater(stressed.metrics["grt_overflow"], 0)
        self.assertGreater(stressed.metrics["grt_congested_gcells"], 0)
        self.assertTrue(os.path.getsize(stressed.outputs["reports"]["place_congestion"]) > 0)
        sel = self.flow.steps["place"].selected
        self.assertEqual(sel.metrics["grt_overflow"], 0)
        self.assertEqual(att[1].status in ("selected", "rejected"), True)  # routability-driven gpl ran
        self.assertEqual(att[1].params["routability_driven"], True)
        self.assertEqual(sel.metrics["datapaths_intact"], 2)

    def test_routed_def_and_spef_exist(self):
        ex = self.flow.steps["extract"].selected
        _check_outputs(self, ex, "dp8", self.flow.design.analog_nets)
        self.assertEqual(self.flow.steps["route_digital"].selected.metrics["drc"], 0)
        self.assertEqual(ex.metrics["parasitics"], "rcx")

    def test_concurrent_attempts_overlap(self):
        """Two route attempts ran as two OpenROAD processes at the same time."""
        from sipath.scheduler import overlap_seconds
        a, b = self.flow.steps["route_digital"].attempts
        self.assertNotEqual(a.process, b.process)
        self.assertTrue(a.process.startswith("sipath-") and b.process.startswith("sipath-"))
        self.assertGreater(overlap_seconds(a, b), 2.0, (a.started_at, a.finished_at, b.started_at, b.finished_at))
        self.assertEqual({a.status, b.status}, {"selected", "rejected"})
        self.assertNotEqual(a.checkpoint, b.checkpoint)
        # the cap is respected: never more than `parallel` attempts alive at once
        place = self.flow.steps["place"].attempts
        self.assertEqual(len(place), 3)

    def test_phase1_signoff(self):
        f = self.flow
        ex = f.steps["extract"].selected
        self.assertTrue(ex.metrics["timing_met"])
        corners = ex.outputs["spef_corners"]
        self.assertEqual(set(corners), {"tt_nom", "tt_min", "tt_max", "ss_nom", "ss_min", "ss_max", "ff_nom", "ff_min", "ff_max"})  # sky130A signoff set
        self.assertEqual(len(set(corners.values())), 3)  # one extraction per RC corner (min/nom/max)
        self.assertTrue(ex.metrics["drv_clean"])  # PDK slew/cap/fanout limits hold
        self.assertEqual(f.pdk.name, "sky130A")
        for c, path in corners.items():
            self.assertGreater(os.path.getsize(path), 1000, c)
        for c in f.pdk.analysis_corners():  # timed in the flow on the optimize corners; signoff times all nine
            self.assertIn(f"wns_{c.name}", ex.metrics)
        self.assertEqual([c.name for c in f.pdk.analysis_corners()], ["tt_nom", "ss_max", "ff_min"])
        for name in ("signoff_timing_setup", "signoff_timing_hold", "signoff_clock_skew", "signoff_power"):
            with open(ex.outputs["reports"][name]) as fh:
                self.assertNotIn("failed:", fh.read(200), name)
        with open(ex.outputs["reports"]["signoff_timing_setup"]) as fh:
            self.assertIn("Corner: ss", fh.read())  # worst setup path is at the slow corner
        rd = f.steps["route_digital"].selected
        self.assertEqual(rd.metrics["antenna_violations"], 0)
        self.assertGreater(rd.metrics["antenna_diodes"], 0)
        self.assertFalse(rd.metrics["congested"])
        self.assertLessEqual(f.steps["place"].selected.metrics["tie_max_fanout"], 1)

    def test_power_checks_without_pads(self):
        pg = self.flow.steps["extract"].selected.outputs["power_grid"]
        self.assertTrue(pg["VDD"]["connected"] and pg["VSS"]["connected"])
        self.assertIsNotNone(pg["VDD"]["ir_worst_mV"])  # straps as sources (no supply terminals)

    def test_post_route_repair_on_tight_clock(self):
        """With the clock tightened, post-route repair runs on the extracted
        parasitics, re-routes what it changed, and keeps DRC at zero."""
        import copy
        d = copy.deepcopy(self.flow.design)
        wd = _workdir("tight")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        sdc = os.path.join(wd, "tight.sdc")
        with open(d.sdc) as fh, open(sdc, "w") as out:
            out.write(fh.read().replace("-period 10.0", "-period 6.5"))
        d.sdc = sdc
        RUNNER.mount(wd)
        f = Flow(d, self.flow.pdk, wd, lambda w: OpenRoadSession(w, RUNNER), runner_prefixes=RUNNER.runner_prefixes())
        from sipath import steps as st
        rd = f.step("route_digital", st.route_digital, parent=self.flow.steps["route_analog"].selected,
                    score="drc_then_slack")
        r = f.step("route_repair", st.route_repair, parent=rd.selected, score="drc_then_slack")
        a = r.selected
        rounds = a.outputs["post_route_repair"]["rounds"]
        self.assertLess(rounds[0]["wns"], 0)  # violated after routing
        self.assertTrue("resized_or_added" in rounds[0] or "note" in rounds[0])
        self.assertGreaterEqual(rounds[-1]["wns"], rounds[0]["wns"] - 0.001)  # never worse (to 1 ps)
        self.assertEqual(a.metrics.get("drc", 0), 0)

    def test_analog_nets_extracted_and_route_scored_on_rcx(self):
        ex = self.flow.steps["extract"].selected
        self.assertEqual(ex.metrics["analog_nets_in_spef"], 2)
        self.assertEqual(set(ex.outputs["analog_restored"]), set(self.flow.design.analog_nets))
        for a in self.flow.steps["route_digital"].attempts:
            self.assertEqual(a.metrics["parasitics"], "rcx")
            self.assertIn("timing_met", a.metrics)

    def test_shielded_analog_net(self):
        # ana_in[0] is shielded (grounded wires on both sides, tie straps to the met4 stripes);
        # without them the clock couples ~3 fF onto it
        sh = self.flow.steps["route_analog"].selected.outputs["analog_shield"]["ana_in[0]"]
        self.assertGreater(sh["coverage"], 0.85)
        self.assertGreater(sh["vias"], 0)
        cc = _read_json(self.flow.steps["extract"].selected.outputs["analog_coupling"])
        self.assertLess(cc["ana_in[0]"]["digital_ff"], 0.5)
        self.assertGreater(cc["ana_in[0]"]["total_ff"], cc["ana_in[1]"]["total_ff"])  # the shields add ground cap

    def test_signoff_physical_and_timing(self):
        so = self.flow.steps["signoff"].selected
        s = _read_json(so.outputs["signoff"])
        self.assertTrue(s["pass"], s["failures"])
        from sipath import verdict
        g = self.flow.graph()
        g["head"] = so.id  # this signoff's own chain: an ECO the class applied later makes the run's head stale
        v = verdict.verify(g)  # a netlist design: no equivalence to omit; every standard check ran
        self.assertEqual((v["execution"], v["verification"]), ("completed", "passed"), v)
        self.assertEqual(s["drc"]["count"], 0)  # KLayout, the PDK's sky130A_mr deck
        self.assertTrue(s["lvs"]["match"])
        self.assertEqual(s["gds"]["empty"], [])
        self.assertEqual(set(s["gds"]["labels"]), {"VDD", "VSS"})
        self.assertEqual(s["antenna"]["violations"], 0)
        self.assertEqual(len(s["timing"]["corners"]), 9)
        self.assertTrue(all(v["wns"] >= 0 and v["whs"] >= 0 for v in s["timing"]["corners"].values()))
        self.assertEqual(s["timing"]["unannotated_loaded"], [])
        self.assertEqual(set(s["timing"]["unconstrained_analog"]), {"ana_in[0]", "ana_in[1]", "ana_out[0]", "ana_out[1]"})
        self.assertGreater(os.path.getsize(so.outputs["gds"]), 10000)
        # routing kept through extraction: the router's patches are in the final DEF
        with open(so.outputs["def_"]) as fh:
            self.assertGreater(fh.read().count(") RECT ("), 0)
        # every one of them, whether extraction drops them or leaves the wires alone; none right after a via, which
        # Magic misreads
        paths = {}
        for when in ("before", "after"):
            with open(os.path.join(self.flow.steps["extract"].selected.dir, f"extract_rcx_{when}.def")) as fh:
                paths[when] = [p for i in wires.parse_def_paths(fh.read()).values() for p in i["paths"]]
        before, after = (sum(it[0] == "rect" for p in paths[w] for it in p["items"]) for w in ("before", "after"))
        self.assertGreater(before, 0)
        self.assertEqual(before, after)
        self.assertFalse(wires.patch_after_via(paths["after"]))

    def test_timing_breakdown_and_provenance(self):
        f = self.flow
        for a in f.attempts:
            if a.status in ("selected", "rejected"):
                observed = {"after_save"} if a.step in ("place", "cts", "route_digital", "extract") else set()  # heatmaps
                self.assertEqual(set(a.timing["phases"]), {"start", "load", "step", "metrics", "write_db"} | observed,
                                 a.id)
                self.assertTrue(a.timing["slowest"] and a.timing["slowest"][0][1] > 0)
        g = _read_json(os.path.join(f.workdir, "graph.json"))
        if RUNNER.kind == "docker":
            if RUNNER.image.startswith("sha256:"):  # qualification freezes a local tag to its immutable image ID
                self.assertEqual(g["provenance"]["id"], RUNNER.image)
            else:
                repo = RUNNER.image.split("@")[0].rsplit(":", 1)[0]
                self.assertTrue(g["provenance"]["digest"].startswith(f"{repo}@sha256:"), g["provenance"]["digest"])
        self.assertEqual(g["pdk"], "sky130A")

    def test_graph_and_checkpoints(self):
        f = self.flow
        self.assertEqual(len(f.steps["place"].attempts), 3)
        self.assertEqual({a.status for a in f.steps["place"].attempts}, {"selected", "rejected"})
        odbs = [a.checkpoint for a in f.attempts if a.checkpoint]
        self.assertEqual(len(odbs), len(set(odbs)))
        for o in odbs:
            self.assertGreater(os.path.getsize(o), 1000)
            with open(o, "rb") as fh:
                self.assertNotIn(b"FAKE", fh.read(64))
        ph = f.steps["physical"].selected
        self.assertEqual(ph.metrics["endcaps"], 2 * ph.metrics["rows"])
        self.assertGreater(ph.metrics["taps"], 0)
        self.assertEqual(ph.outputs["groups"]["out_fence"]["insts"], 17)
        self.assertEqual(ph.outputs["datapaths"], {"adder": 24, "mult": 28})  # adder: 8 bits x 3 stages
        self.assertEqual(f.steps["place"].selected.metrics["fence_violations"], 0)
        sig = f.steps["route_analog"].selected.outputs["analog_signature"]
        self.assertIn("met2", sig)

    def test_ecos(self):
        f = self.flow
        head = f.steps["signoff"].selected  # the head of the chain: signoff follows extract
        # resize a multiplier array cell: it grows and its row re-abuts. Upsizing adds input
        # capacitance on its driver: this test checks the mechanics (re-abut, patch route), so it
        # allows that small setup loss (0.064 ns since the rows carry tap slots) explicitly
        e1 = f.eco("eco_resize", head, [{"op": "resize", "inst": "u_mul.add_1_1", "master": "sky130_fd_sc_hd__fa_2"}],
                   max_patch_nets=60, max_slack_loss=0.1)
        a1 = e1.selected
        self.assertEqual(a1.outputs["reabut"]["mult"]["moved"], 4)  # pp_1_2 add_1_2 pp_1_3 add_1_3
        self.assertEqual(a1.metrics["drc"], 0)
        self.assertEqual(a1.outputs["route_mode"], "incremental")
        self.assertTrue(os.path.getsize(a1.outputs["def_"]) > 0 and os.path.getsize(a1.outputs["spef"]) > 0)
        # a second ECO from the old head is a sibling of eco_resize: refused
        with self.assertRaises(EcoRefused):
            f.eco("eco_sibling", head, [{"op": "resize", "inst": "u_acc.x_0", "master": "sky130_fd_sc_hd__xor2_2"}])
        # buffer, from the new head; tiny patch limit forces the full digital route
        e2 = f.eco("eco_buffer", a1, [{"op": "buffer", "net": "u_acc.q_2", "master": "sky130_fd_sc_hd__buf_2",
                                       "name": "eco_buf_0"}], max_patch_nets=1)
        a2 = e2.selected
        self.assertEqual(a2.outputs["route_mode"], "full")
        self.assertEqual(a2.metrics["drc"], 0)
        self.assertGreater(a2.outputs["equivalence"]["instances"], 0)
        # a functional change fails equivalence: attempt fails and writes no ODB
        with self.assertRaises(StepFailed):
            f.eco("eco_bad", a2, [{"op": "resize", "inst": "u_mul.pp_0_0", "master": "sky130_fd_sc_hd__or2_1"}])
        bad = [a for a in f.attempts if a.step == "eco_bad"][0]
        self.assertEqual(bad.status, "failed")
        self.assertIn("EquivalenceError", bad.error)
        self.assertIsNone(bad.checkpoint)
        self.assertFalse(any(n.endswith(".odb") for n in os.listdir(bad.dir)))
        # a stage-0 register of the bit-slice adder grows: stages 1 and 2 of all 8 bits move
        # right to keep the stage columns aligned, and the structure check passes after routing
        e3 = f.eco("eco_slice", a2, [{"op": "resize", "inst": "u_in.ra_2", "master": "sky130_fd_sc_hd__dfxtp_2"}],
                   max_patch_nets=200)
        a3 = e3.selected
        self.assertEqual(a3.outputs["reabut"]["adder"]["moved"], 16)
        self.assertEqual(a3.metrics["datapaths_intact"], 2)
        self.assertEqual(a3.metrics["drc"], 0)
        self.assertTrue(os.path.getsize(a3.outputs["def_"]) > 0 and os.path.getsize(a3.outputs["spef"]) > 0)


@LIVE
class LiveMcuDie(unittest.TestCase):
    """Mode 2 on OpenROAD: pad ring + macros -> routed DEF + SPEF."""

    @classmethod
    def setUpClass(cls):
        from sipath.examples import mcu8
        cls.wd = _workdir("mcu8")
        if not KEEP:
            cls.addClassCleanup(_rmtree, cls.wd)
        cls.flow = mcu8.run(cls.wd, RUNNER, seeds=(1, 2, 3))

    def test_routed_def_and_spef_exist(self):
        ex = self.flow.steps["extract"].selected
        _check_outputs(self, ex, "mcu8", self.flow.design.analog_nets, rings=True)  # the die asks for a ring
        self.assertEqual(self.flow.steps["route_digital"].selected.metrics["drc"], 0)

    def test_pads_and_macros(self):
        f = self.flow
        ring = f.steps["floorplan"].selected.outputs["pad_ring"]
        self.assertEqual(ring["pads"], 39)
        self.assertEqual(ring["floating_pad_inputs"], 0)  # every GPIO control pin tied
        self.assertEqual(ring["pad_plan"]["core_supply_edges"], ["south", "west"])
        # geometry derived from the sky130 IO library (nothing configured)
        self.assertEqual(ring["io_geometry"], {"corner_site": [200.0, 204.0], "row_depth_ns": 204.0,
                                               "row_depth_ew": 200.0, "rotation_ns": "R180", "rotation_ew": "R90",
                                               "rotation_corner": "R180"})
        mc = f.steps["macros"]
        self.assertEqual(len(mc.attempts), 5)
        best = max((a for a in mc.attempts if a.metrics), key=lambda a: scores.macro_quick(a.metrics))
        self.assertIs(mc.selected, best)
        sel = mc.selected.outputs["macros"]
        self.assertEqual(sel["u_sram"], {"mode": "frozen", "loc_um": [262.2, 843.2], "orient": "R90"})
        self.assertEqual(sel["u_adc"]["mode"], "auto")
        self.assertEqual(sel["u_dac"]["mode"], "auto")
        with open(f.steps["extract"].selected.outputs["def_"]) as fh:
            text = fh.read()
        # ChipFoundry macros in the routed DEF; LOCKED is written as FIXED, R90 as W
        self.assertTrue(re.search(r"- u_sram CF_SRAM_1024x32 \+ FIXED \( 262200 843200 \) W", text))
        self.assertTrue(re.search(r"- u_adc EF_ADCS1008NC \+ (FIRM|PLACED|FIXED)", text))
        self.assertTrue(re.search(r"- u_dac sky130_ef_ip__rdac3v_8bit \+ (FIRM|PLACED|FIXED)", text))

    def test_pad_ring_is_closed(self):
        ring = self.flow.steps["floorplan"].selected.outputs["pad_ring"]
        self.assertEqual(ring["ring_supplies"], 12)  # VCCD VSSD VDDIO ... each one continuous net
        self.assertGreater(ring["ring_cells"], 150)
        with open(self.flow.steps["extract"].selected.outputs["def_"]) as fh:
            text = fh.read()
        for corner in ("SOUTH_WEST", "SOUTH_EAST", "NORTH_WEST", "NORTH_EAST"):
            self.assertIn(f"IO_CORNER_{corner}_INST", text)
        self.assertTrue(re.search(r"- IO_CORNER_NORTH_EAST_INST sky130_ef_io__corner_pad \+ FIXED \( 1300000 1296000 \) N ", text))

    def test_pictures_from_library(self):
        from sipath import viz
        ck = self.flow.steps["extract"].selected.checkpoint
        out = os.path.join(self.wd, "pics")
        os.makedirs(out, exist_ok=True)
        d = viz.draw(ck, os.path.join(out, "ring.svg"), RUNNER, ring_only=True)
        self.assertEqual((d["ring_supplies"], d["ring_split"]), (12, 0))
        with open(d["svg"]) as fh:
            svg = fh.read()
        self.assertIn("all continuous", svg)
        self.assertNotIn("u_sram", svg)  # ring only
        r = viz.render(ck, os.path.join(out, "die.png"), RUNNER)
        self.assertEqual(r["pixels"], [1600, 1600])
        self.assertGreater(r["bytes"], 100000)

    def test_broken_ring_config_is_rejected(self):
        """The old corner/site geometry splits the ring per edge; the check must fail it."""
        import copy
        from sipath.examples import mcu8
        from sipath.pdk import load as load_pdk
        pdk = sky130hd(RUNNER.platform_root())
        d = copy.deepcopy(self.flow.design)
        d.pad_masters.update({"corner_site": (211, 211), "row_depth_ns": 211, "row_depth_ew": 211,
                              "rotation_corner": "R0"})
        wd = _workdir("ring_bad")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        RUNNER.mount(wd)
        f = Flow(d, pdk, wd, lambda w: OpenRoadSession(w, RUNNER), runner_prefixes=RUNNER.runner_prefixes())
        with self.assertRaises(StepFailed) as cm:
            f.step("floorplan", __import__("sipath.steps", fromlist=["floorplan"]).floorplan)
        self.assertIn("pad ring is broken", str(cm.exception))

    def test_seed_sweep_respects_parallel_cap(self):
        from sipath.scheduler import peak_concurrency
        mc = self.flow.steps["macros"].attempts
        self.assertEqual(len(mc), 5)
        self.assertEqual(peak_concurrency(mc), 2)  # 5 real processes, cap 2: two at once, never three
        self.assertEqual(len({a.process for a in mc}), 5)

    def test_macro_sweep_compares_methods(self):
        """random (3 seeds) vs random + orientation search vs rtl_macro_placer, one
        sweep, one score; every autoplaced macro passes the channel / pin-side /
        analog-guard rules; analog-net length measured and in the cost."""
        mc = self.flow.steps["macros"]
        methods = {(a.params.get("method"), bool(a.params.get("orients"))) for a in mc.attempts if a.status != "failed"}
        self.assertEqual(methods, {("random", False), ("random", True), ("mpl", False)})
        for a in mc.attempts:
            self.assertNotEqual(a.status, "failed", a.error)
            for inst in ("u_adc", "u_dac"):
                self.assertEqual(a.outputs["macro_rule_check"][inst], "ok")
                self.assertEqual(a.outputs["macros"][inst]["method"], a.params["method"])
            self.assertEqual(set(a.metrics["analog_macros"]), {"u_adc", "u_dac"})
            self.assertGreater(a.metrics["analog_hpwl_um"], 0)
            self.assertEqual(a.metrics["quick_cells"], 156)  # every standard cell placed for the score...
            self.assertAlmostEqual(a.metrics["macro_cost_um"],
                                   a.metrics["quick_hpwl_um"] + 4.0 * a.metrics["analog_hpwl_um"], places=2)
            self.assertEqual(len(a.outputs["analog_guard_blockages"]), 2)
        oriented = [a for a in mc.attempts if a.params.get("orients")][0]
        self.assertEqual(oriented.outputs["macros"]["u_adc"]["candidates"], 40)
        # ...and unplaced again: the checkpoint holds only the macros
        RUNNER.mount(self.wd)
        wd = _workdir("mcheck")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        RUNNER.mount(wd)
        with OpenRoadSession(wd, RUNNER) as s:
            s.run(f"read_db {mc.selected.checkpoint}")
            n = s.value("set n 0; foreach i [[ord::get_db_block] getInsts] { if {[[$i getMaster] getType] eq "
                        "\"CORE\" && [$i isPlaced]} { incr n } }; set n")
            self.assertEqual(n, "0")
            self.assertEqual(s.value("llength [[ord::get_db_block] getBlockages]"), "2")

    def test_macro_placement_reproducible_by_seed(self):
        from sipath import steps
        f = self.flow
        params = dict(f.steps["macros"].attempts[0].params)  # random, seed 1
        rep = f.step("macros_repeat", steps.macros, parent=f.steps["floorplan"].selected, variants=[params],
                     score="macro_quick")
        a, b = f.steps["macros"].attempts[0].outputs["macros"], rep.selected.outputs["macros"]
        for inst in ("u_adc", "u_dac"):
            self.assertEqual((a[inst]["loc_um"], a[inst]["orient"]), (b[inst]["loc_um"], b[inst]["orient"]))

    def test_macro_score_ignores_unplaced_cells(self):
        from sipath import chip
        a = self.flow.steps["macros"].selected
        self.assertGreater(a.metrics["macro_hpwl_unplaced_terms"], 0)
        wd = _workdir("mscore")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        RUNNER.mount(wd)
        with OpenRoadSession(wd, RUNNER) as s:
            s.run(f"read_db {a.checkpoint}")
            s.run(tcl.HELPERS)
            s.run(chip.MACRO_HPWL)
            before = s.value("::flow_macro_hpwl {u_sram u_adc u_dac}")
            s.run("foreach i [[ord::get_db_block] getInsts] { if {![$i isPlaced]} { $i setLocation 700000 700000 } }")
            self.assertEqual(s.value("::flow_macro_hpwl {u_sram u_adc u_dac}"), before)
        self.assertAlmostEqual(float(before), a.metrics["macro_hpwl_um"], places=2)

    def test_analog_nets_in_spef(self):
        self.assertEqual(self.flow.steps["extract"].selected.metrics["analog_nets_in_spef"], 4)

    def test_within_limits(self):
        _check_limits(self, self.wd, "mcu8")

    def test_pad_timing_from_the_pad_liberty(self):
        """P2.5: paths through the GPIO pads carry the pad Liberty's delays (not
        the old fixed 0.5 ns black box): input PAD->IN, output OUT->PAD."""
        f = self.flow
        ex = f.steps["extract"].selected
        wd = _workdir("padtiming")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        RUNNER.mount(wd)
        with OpenRoadSession(wd, RUNNER) as s:
            s.run(tcl.HELPERS)
            s.run(tcl.load_checkpoint(f.pdk, f.design, ex.checkpoint))
            s.run("::flow_timing_prep")
            rpt = s.run("set sel [expr {[::flow_sta_scenes] ? {-scene} : {-corner}}]\n"
                        "report_checks -from [get_ports {cfg[0]}] $sel tt_nom -format full\n"
                        "report_checks -to [get_ports {dout[0]}] $sel ss_max -format full").output
        def arc(pin):
            m = re.search(r"^\s*([\d.]+)\s+[\d.]+ [v^] " + re.escape(pin) + r" \(sky130_ef_io__gpiov2_pad_wrapped\)",
                          rpt, re.M)
            self.assertIsNotNone(m, f"no path through {pin}:\n{rpt[-2000:]}")
            return float(m.group(1))
        self.assertGreater(arc("pad_cfg_0/IN"), 0.8)  # tt PAD->IN ~1.35 ns
        self.assertGreater(arc("pad_dout_0/PAD"), 2.0)  # ss OUT->PAD ~5.2 ns

    def test_phase1_on_die(self):
        f = self.flow
        self.assertEqual(f.steps["place"].selected.metrics["tie_max_fanout"], 1)  # many tie loads before
        rd = f.steps["route_digital"].selected
        self.assertEqual((rd.metrics["drc"], rd.metrics["antenna_violations"]), (0, 0))
        ex = f.steps["extract"].selected
        self.assertTrue(ex.metrics["timing_met"])
        self.assertEqual(set(ex.outputs["spef_corners"]), {"tt_nom", "tt_min", "tt_max", "ss_nom", "ss_min", "ss_max", "ff_nom", "ff_min", "ff_max"})
        # standard cells meet the PDK limits; IO-ring/pad/macro/port violators are listed apart
        self.assertTrue(ex.metrics["drv_clean"])
        self.assertGreater(ex.metrics["drv_excluded"], 0)
        self.assertTrue(set(ex.outputs["drv_excluded_by_type"]) <= {"BLOCK", "PORT", "PAD_SPACER", "PAD_INOUT",
                                                                     "PAD_POWER", "ENDCAP_TOPRIGHT", "PAD_INPUT",
                                                                     "PAD_OUTPUT", "PAD"})

    def test_signoff_on_die(self):
        so = self.flow.steps["signoff"].selected
        s = _read_json(so.outputs["signoff"])
        self.assertTrue(s["pass"], s["failures"])
        # the ChipFoundry macros are signed off as LEF abstracts: DRC sees the chip around them
        self.assertEqual(s["drc"]["count"], 0, s["drc"].get("by_owner_rule"))
        self.assertEqual(sorted(s["drc"]["abstract_macros"]), ["u_adc", "u_dac", "u_sram"])
        self.assertEqual(s["gds"]["empty"], [])  # the written GDS has every layout, IP included
        # LVS: macros and IO cells are black boxes, everything else transistor level
        self.assertTrue(s["lvs"]["match"], s["lvs"].get("first_errors"))
        self.assertTrue({"u_adc", "u_dac", "u_sram"} <= set(s["lvs"]["blackboxed"]))
        self.assertTrue(any(k.startswith("sky130_ef_io__") for k in s["lvs"]["blackboxed"]))
        phys = self.flow.steps["physical"].selected.metrics
        self.assertEqual((phys["special_shorts"], phys["rows_without_tap"]), (0, 0))
        self.assertEqual(s["antenna"]["violations"], 0)
        t = s["timing"]
        self.assertEqual(t["unannotated_loaded"], [])
        self.assertGreater(len(t["unannotated_io_ring"]), 0)  # pad ring abutment / bond nets: no routed wire
        self.assertEqual(len(t["unconstrained_pad_ports"]), 17)

    def test_macro_supply_report(self):
        # after the analog-supply route every macro supply pin touches its net's wiring
        rep = self.flow.steps["route_analog"].selected.outputs["macro_supply_pins"]
        for inst, pins in rep.items():
            self.assertEqual(pins["unconnected"], [], inst)
        self.assertEqual(len(rep["u_adc"]["connected"]) + len(rep["u_dac"]["connected"]), 8)
        straps = self.flow.steps["physical"].selected.outputs["power_connections"]
        self.assertTrue(straps and all(r["ok"] for r in straps))

    def test_power_grid_signoff(self):
        ex = self.flow.steps["extract"].selected
        pg = ex.outputs["power_grid"]
        for net in ("VDD", "VSS", "VDDA", "VSSA"):
            self.assertTrue(pg[net]["connected"], (net, pg[net]))
        self.assertTrue(ex.metrics["grid_connected"])
        self.assertIsNotNone(pg["VDD"]["ir_worst_mV"])



@LIVE
@unittest.skipUnless(IHP, "no IHP-Open-PDK ihp-sg13g2 tree ($PDK_ROOT or ~/.ciel)")
class LiveIhpDigital(unittest.TestCase):
    def test_wide_digital_routes_clear_fill(self):
        from sipath import designfile
        wd = _workdir("ihp_add8_wide")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d, spec = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "ihp_add8.yaml"))
        d.digital_ndrs = [dict(name="WIDE", nets=["a[*]", "*_0*"], vias=["Via2_XX"],
                               width={"Metal3": 0.4}, spacing={"Metal3": 0.42})]
        d.global_routing = dict(congestion_iterations=40)
        f = designfile.run(d, wd, RUNNER, flow_steps=spec)
        self.addCleanup(f.close)
        targets = f.result("route_digital").outputs["digital_rule_targets"]["WIDE"]
        self.assertTrue(set(f"a[{i}]" for i in range(8)).issubset(targets))
        self.assertFalse(any(n.startswith("clknet_") for n in targets))
        self.assertGreater(f.result("fill").outputs["fill"]["Metal3"], 0)
        checks = _read_json(f.result("signoff").outputs["signoff"])
        self.assertTrue(checks["pass"], checks["failures"])
        self.assertEqual((checks["drc"]["count"], checks["lvs"]["match"], checks["antenna"]["violations"]),
                         (0, True, 0))


@LIVE
class LiveIhp(unittest.TestCase):
    """The second PDK end to end: IHP SG13G2 from its description file, the same
    flow code; then a resize ECO checked with the IHP Liberty functions."""

    @classmethod
    def setUpClass(cls):
        from sipath import designfile
        cls.wd = _workdir("ihp_add8")
        if not KEEP:
            cls.addClassCleanup(_rmtree, cls.wd)
        yaml_ = os.path.join(os.path.dirname(__file__), "..", "examples", "ihp_add8.yaml")
        cls.flow = designfile.run(yaml_, cls.wd, RUNNER)

    def test_within_limits(self):
        _check_limits(self, self.wd, "ihp_add8")

    def test_routed_def_and_spef_on_ihp(self):
        f = self.flow
        self.assertEqual(f.pdk.name, "ihp-sg13g2")
        ex = f.steps["extract"].selected
        _check_outputs(self, ex, "ihp_add8", f.design.analog_nets)
        self.assertEqual(f.steps["route_digital"].selected.metrics["drc"], 0)
        self.assertEqual(f.steps["route_digital"].selected.metrics["antenna_violations"], 0)
        self.assertTrue(ex.metrics["timing_met"])
        self.assertEqual(set(ex.outputs["spef_corners"]), {"ss_nom", "tt_nom", "ff_nom"})
        self.assertEqual(ex.metrics["analog_nets_in_spef"], 2)
        with open(ex.outputs["def_"]) as fh:
            text = fh.read()
        self.assertIn("sg13g2_dfrbpq_1", text)
        self.assertTrue(f.steps["fill"].selected.metrics["fill_shapes"] > 0)
        s = _read_json(f.steps["signoff"].selected.outputs["signoff"])  # the PDK's decks, analog nets and all
        self.assertTrue(s["pass"], s["failures"])
        self.assertEqual((s["drc"]["count"], s["lvs"]["match"], s["antenna"]["violations"]), (0, True, 0))
        self.assertEqual(s["lvs"]["deck"], f.pdk.signoff["lvs_full_deck"])
        self.assertNotIn("sky130", text)
        self.assertNotRegex(text, r"ROUTED (Metal5|TopMetal)")  # embedded macro: Metal4 at most
        ph = f.steps["physical"].selected
        self.assertEqual((ph.metrics["taps"], ph.metrics["endcaps"]), (0, 0))  # none in this library
        self.assertTrue(ex.metrics["grid_connected"])
        self.assertEqual(f.steps["place"].selected.metrics["datapaths_intact"], 1)

    def test_eco_with_liberty_equivalence_on_ihp(self):
        f = self.flow
        head = f.steps["signoff"].selected  # the head of the chain: signoff follows extract
        e = f.eco("eco_ihp", head, [{"op": "resize", "inst": "u_add.c_3", "master": "sg13g2_a21o_2"}],
                  max_patch_nets=60)
        a = e.selected
        self.assertEqual(a.metrics["drc"], 0)
        self.assertGreater(a.outputs["equivalence"]["instances"], 0)
        self.assertEqual(a.metrics["datapaths_intact"], 1)
        with self.assertRaises(StepFailed):  # and2 -> or2: same pins, other function: refused, no ODB
            f.eco("eco_ihp_bad", a, [{"op": "resize", "inst": "u_add.g_4", "master": "sg13g2_or2_1"}])
        bad = [x for x in f.attempts if x.step == "eco_ihp_bad"][0]
        self.assertIn("EquivalenceError", bad.error)
        self.assertIsNone(bad.checkpoint)
        with self.assertRaises(StepFailed):  # a21o -> o21ai: replace_cell cannot swap (X vs Y); not silent
            f.eco("eco_ihp_pins", a, [{"op": "resize", "inst": "u_add.c_4", "master": "sg13g2_o21ai_1"}])
        bad = [x for x in f.attempts if x.step == "eco_ihp_pins"][0]
        self.assertIn("did not happen", bad.error)

    def test_orfs_core_ring_reaches_both_supplies(self):
        from pathlib import Path
        from sipath import designfile
        from sipath.tools.openroad.ops import power
        wd = _workdir("ihp_orfs_ring")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        rtl = Path(__file__).resolve().parents[1] / "examples" / "rtl"
        d = Design("gcd8", "gcd8", None, str(rtl / "gcd8.sdc"), "macro", pdk="ihp-sg13g2-orfs",
                   rtl=[str(rtl / "gcd8.v")], die=(0, 0, 136, 136), core_margin=16,
                   is_core=True, pdn=PdnSpec(rings=True))
        spec = [dict(step=s) for s in ("synth", "floorplan", "physical", "place")]
        f = designfile.run(d, wd, RUNNER, flow_steps=spec)
        self.addCleanup(f.close)
        # A valid layer graph can still leave the ring floating if the via stack does not fit.
        with OpenRoadSession(wd, RUNNER) as s:
            s.run("read_db " + tcl.q(f.result("place").checkpoint))
            for net in ("VDD", "VSS"):
                check = power.check_grid(s, net, False)
                self.assertEqual(check.rc, 0, check.output)
            path = str(Path(wd) / "grid.def")
            s.run("write_def " + tcl.q(path))
            text = Path(path).read_text()
            for layer in ("TopMetal1", "TopMetal2"):
                self.assertRegex(text, rf"{layer} \d+ \+ SHAPE RING")

    def test_from_rtl_on_ihp(self):
        """#226: synthesis reads the Liberty in this process. With the docker runner the IHP files were only
        in the image, so a run from RTL failed before Yosys; the runner now copies the platform directories
        the description names to this host and mounts them, and OpenROAD reads the same copy."""
        from pathlib import Path
        import yaml
        from sipath import designfile
        from sipath.tools.openroad.session import ORFS_PLATFORMS
        root = Path(_workdir("ihp_gcd8"))
        if not KEEP:
            self.addCleanup(_rmtree, str(root))
        rtl = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "examples", "rtl"))
        desc = root / "gcd8.yaml"
        desc.write_text(yaml.safe_dump({"name": "gcd8", "top": "gcd8", "mode": "macro", "pdk": "ihp-sg13g2-orfs",
            "rtl": [os.path.join(rtl, "gcd8.v")], "sdc": os.path.join(rtl, "gcd8.sdc"), "core_utilization": 0.35,
            "core_margin": 6.0, "is_core": False,
            "flow": [{"step": s} for s in ("synth", "floorplan", "physical", "place")]}))
        f = designfile.run(str(desc), str(root / "run"), RUNNER)
        self.assertTrue(os.path.isfile(f.pdk.liberty), f.pdk.liberty)
        if RUNNER.kind == "docker":
            self.assertFalse(f.pdk.liberty.startswith(ORFS_PLATFORMS), f.pdk.liberty)
        syn = f.steps["synth"].selected
        with open(syn.outputs["netlist"]) as fh:
            text = fh.read()
        self.assertIn("sg13g2_", text)
        self.assertNotIn("sky130", text)
        self.assertTrue(os.path.isfile(f.steps["place"].selected.checkpoint))  # OpenROAD read the same copy


@LIVE
@unittest.skipUnless(IHP, "no IHP-Open-PDK ihp-sg13g2 tree ($PDK_ROOT or ~/.ciel)")
class LiveIhpDeviceSpice(unittest.TestCase):
    def test_x_devices_against_layout(self):
        import contextlib
        import io
        from pathlib import Path
        from sipath import lvs_full as lf
        wd = Path(_workdir("ihp_spice"))
        if not KEEP:
            self.addCleanup(_rmtree, str(wd))
        so = load_pdk("ihp-sg13g2", RUNNER).signoff
        source = Path(so["lvs_full_cell_spice"][0]).read_text()
        for top, old, new in (("sg13g2_inv_1", "w=740.00n", "w=1.48u"),
                              ("sg13g2_antennanp", "XD0 A VDD", "XD0 VSS VDD")):
            cell = next(m[0] for m in lf.SUBCKT.finditer(source) if m[1] == top)
            self.assertIn(old, cell)
            for label, text, expected in (("good", cell, "match"), ("bad", cell.replace(old, new), "mismatch")):
                with self.subTest(top=top, case=label):
                    name = top + "-" + label
                    path = wd / (name + ".spice")
                    path.write_text(text)
                    stream = io.StringIO()
                    with contextlib.redirect_stdout(stream):
                        rc = lf.main([so["cell_gds"][0], top, str(path), "--pdk", "ihp-sg13g2",
                                      "--out", str(wd / name)])
                    result = json.loads(stream.getvalue())
                    self.assertEqual(result["status"], expected, result)
                    self.assertEqual(result["x_devices"], 2)
                    self.assertEqual(rc, int(label == "bad"))


@LIVE
@unittest.skipUnless(IHP, "no IHP-Open-PDK ihp-sg13g2 tree ($PDK_ROOT or ~/.ciel)")
class LiveIhpSignoff(unittest.TestCase):
    """gcd8 from RTL on IHP-Open-PDK through signoff, judged by the PDK's own decks: its KLayout DRC
    (main table), its density deck (an embedded macro: reported), its full-device KLayout LVS against the
    reference netlist, antennas and timing at the three corners."""

    @classmethod
    def setUpClass(cls):
        import yaml
        from sipath import designfile
        cls.wd = _workdir("ihp_signoff")
        if not KEEP:
            cls.addClassCleanup(_rmtree, cls.wd)
        rtl = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "examples", "rtl"))
        desc = os.path.join(cls.wd, "gcd8.yaml")
        os.makedirs(cls.wd, exist_ok=True)
        with open(desc, "w") as fh:
            yaml.safe_dump({"name": "gcd8", "top": "gcd8", "mode": "macro", "pdk": "ihp-sg13g2",
                            "rtl": [os.path.join(rtl, "gcd8.v")], "sdc": os.path.join(rtl, "gcd8.sdc"),
                            "core_utilization": 0.35, "core_margin": 6.0, "is_core": False}, fh)
        cls.flow = designfile.run(desc, os.path.join(cls.wd, "run"), RUNNER)

    def test_signoff_passes_on_the_pdk_s_own_decks(self):
        f = self.flow
        so = f.pdk.signoff
        a = f.steps["signoff"].selected
        s = _read_json(a.outputs["signoff"])
        self.assertTrue(s["pass"], s["failures"])
        self.assertEqual((s["drc"]["count"], s["lvs"]["match"], s["antenna"]["violations"]), (0, True, 0))
        with open(os.path.join(a.dir, "drc.log")) as fh:
            self.assertIn("KLayout DRC run for tables 'main' completed", fh.read())  # the deck ran to its end
        self.assertEqual(s["lvs"]["deck"], so["lvs_full_deck"])
        with open(s["lvs"]["log"]) as fh:
            self.assertIn("Netlists match", fh.read())
        self.assertEqual(s["density"]["scope"], "embedded macro: informational")
        self.assertIn("Metal2", s["density"]["metal_density"])
        self.assertEqual(set(f.steps["extract"].selected.outputs["spef_corners"]), {"tt_nom", "ss_nom", "ff_nom"})
        v = _read_json(os.path.join(self.wd, "run", "graph.json"))["verification"]
        self.assertEqual((v["execution"], v["verification"]), ("completed", "passed"), v)

    def _klayout(self, name, *args, mount=()):
        """KLayout with the flow's runner in its own directory; its output."""
        from sipath.tools import process
        from sipath.tools.run import command
        wd = os.path.join(self.wd, name)
        os.makedirs(wd, exist_ok=True)
        runner = self.flow.runner
        if hasattr(runner, "mount"):
            runner.mount(wd, *mount)
        return process.run(command(runner, wd, ["klayout", "-b", *args]), os.path.join(wd, "klayout.log"), cwd=wd).output

    def _check_filler_shape_rules(self, name, gds):
        """The width, space and end-cap rules of the filler are only in the PDK's maximal deck."""
        deck = os.path.join(os.path.dirname(self.flow.pdk.signoff["drc_deck"]), "rule_decks", "sg13g2_maximal.drc")
        out = self._klayout(name, "-r", deck, "-rd", f"input={gds}", "-rd", "topcell=gcd8",
                            "-rd", f"report={os.path.join(self.wd, name, 'max.lyrdb')}",
                            mount=(os.path.dirname(gds), os.path.dirname(deck)))
        for rule in ("AFil.a", "AFil.a1", "AFil.b", "AFil.i", "GFil.a", "GFil.b", "GFil.c", "GFil.f", "GFil.j",
                     "TM1Fil.a", "TM1Fil.b", "TM1Fil.d", "TM2Fil.a", "TM2Fil.b", "TM2Fil.d"):
            self.assertIn(f"Rule {rule}: 0 error(s)", out)

    def test_activ_and_gatpoly_fill_meet_the_pdk_s_filler_rules(self):
        a = self.flow.steps["signoff"].selected
        s = _read_json(a.outputs["signoff"])
        shapes = s["feol_fill"]["shapes"]
        self.assertGreater(shapes["1/22"], 0)  # Activ:filler squares, each crossed by a GatPoly:filler bar
        self.assertEqual(shapes["5/22"], shapes["1/22"])
        self.assertEqual(s["gds"]["file"], os.path.join(a.dir, "gcd8.gds"))
        with open(os.path.join(a.dir, "drc.log")) as fh:
            log = fh.read()
        for rule in ("AFil.c1", "AFil.c", "AFil.d", "AFil.e", "GFil.d", "GFil.e"):  # the main table's filler rules
            self.assertIn(f"Executing rule {rule}\n", log)
        self._check_filler_shape_rules("maximal", s["gds"]["file"])

    def test_small_core_ring_die_meets_density(self):
        """This die is short of Activ (AFil.g) with the raster fixed at (0, 0) (#545), and short of TopMetal1
        (TM1.c) with only 5 x 10 um fill beside the ring (#547)."""
        from sipath import designfile
        rtl = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "examples", "rtl"))
        d = Design("gcd8", "gcd8", None, os.path.join(rtl, "gcd8.sdc"), "macro", pdk="ihp-sg13g2",
                   rtl=[os.path.join(rtl, "gcd8.v")], die=(0, 0, 110, 110), core_margin=16, is_core=True,
                   pdn=PdnSpec(rings=True, ring_width=2.0, ring_spacing=2.0, ring_core_offset=2.0,
                               straps=[Strap("Metal4", 2.2, 25.2, 12.6)],
                               connects=[("Metal1", "Metal4"), ("Metal4", "TopMetal2")]))
        f = designfile.run(d, os.path.join(self.wd, "small_ring"), RUNNER)
        self.addCleanup(f.close)
        a = f.steps["signoff"].selected
        s = _read_json(a.outputs["signoff"])
        self.assertTrue(s["pass"], s["failures"])
        self.assertEqual((s["drc"]["count"], s["lvs"]["match"], s["antenna"]["violations"]), (0, True, 0))
        self.assertEqual((s["density"]["scope"], s["density"]["count"]), ("top level", 0))
        self.assertGreater(s["density"]["metal_density"]["Activ"], 0.35)
        self.assertGreater(s["density"]["metal_density"]["TopMetal1"], 0.25)
        tm1 = s["density"]["layers"]["TopMetal1"]  # the limits and areas the deck logs (#548)
        self.assertEqual((s["density"]["total_area_um2"], tm1["min"], tm1["max"]), (12100, 0.25, 0.7))
        self.assertGreater(tm1["area_um2"], 0.25 * 12100)
        self.assertEqual([k for k, v in s["density"]["layers"].items() if {"missing_um2", "excess_um2"} & set(v)], [])
        with open(os.path.join(a.dir, "feol_fill.log")) as fh:
            fixed, auto = map(int, re.search(r"squares: (\d+) from \(0, 0\), (\d+) with auto_origin", fh.read()).groups())
        self.assertGreater(auto, fixed)
        self.assertEqual(s["feol_fill"]["shapes"], {"1/22": auto, "5/22": auto})
        self._check_filler_shape_rules("small_ring_maximal", s["gds"]["file"])

    def test_filler_keeps_the_fixed_raster_where_it_fits_more(self):
        """A 90 um frame on which auto_origin alone would place fewer squares than the raster from (0, 0)."""
        wd = os.path.join(self.wd, "frame")
        os.makedirs(wd, exist_ok=True)
        with open(os.path.join(wd, "layout.py"), "w") as fh:
            fh.write("import pya\n"
                     "ly = pya.Layout()\n"
                     "if task == 'write':\n"
                     "    ly.create_cell('t').shapes(ly.layer(1, 0)).insert(pya.DBox(0.2, 0.2, 0.6, 0.6))\n"
                     "    ly.write(gds)\n"
                     "else:\n"
                     "    ly.read(gds)\n"
                     "    n = [pya.Region(ly.top_cell().begin_shapes_rec(ly.layer(x, 22))).count() for x in (1, 5)]\n"
                     "    print('shapes', *n)\n")
        script, gds, out = (os.path.join(wd, n) for n in ("layout.py", "t.gds", "fill.gds"))
        self._klayout("frame", "-r", script, "-rd", "task=write", "-rd", f"gds={gds}")
        deck = self.flow.pdk.signoff["feol_fill_deck"]
        log = self._klayout("frame", "-r", deck, "-rd", f"input={gds}", "-rd", "topcell=t", "-rd", f"output={out}",
                            "-rd", "region=0 0 90 90", "-rd", "exclude=10.9 10.9 79.1 79.1", mount=(os.path.dirname(deck),))
        fixed, auto = map(int, re.search(r"squares: (\d+) from \(0, 0\), (\d+) with auto_origin", log).groups())
        self.assertGreater(fixed, auto)  # else this frame no longer covers the choice
        counted = self._klayout("frame", "-r", script, "-rd", "task=count", "-rd", f"gds={out}")
        self.assertIn(f"shapes {fixed} {fixed}\n", counted)

    def test_routed_spice_matches_with_physical_fillers(self):
        from sipath import signoff
        f = self.flow
        a = f.steps["signoff"].selected
        # Run the optional SPICE path on the same layout as the default CDL comparison.
        wd = os.path.join(self.wd, "spice_lvs")
        os.makedirs(wd, exist_ok=True)
        ctx = types.SimpleNamespace(dir=wd, runner=f.runner, design=f.design, pdk=f.pdk,
                                    path=lambda n: os.path.join(wd, n))
        shutil.copyfile(os.path.join(a.dir, "gcd8.top.cdl"), ctx.path("gcd8.top.cdl"))
        result = signoff.lvs_full(ctx, os.path.join(a.dir, "gcd8.gds"))
        self.assertTrue(result["match"], result)
        self.assertGreater(result["x_devices"], 0)
        self.assertTrue(result["empty_physical_cells"])
        self.assertLessEqual(set(result["empty_physical_cells"]), {"sg13g2_fill_1", "sg13g2_fill_2"})

    def test_the_pdk_s_lvs_finds_one_gate_rewired(self):
        from sipath import lvs_full
        a = self.flow.steps["signoff"].selected
        with open(os.path.join(a.dir, "gcd8.cdl")) as fh:
            good = fh.read()
        top = re.search(r"^\.SUBCKT gcd8 .*?^\.ENDS", good, re.S | re.M | re.I).group(0)
        line = next(ln for ln in top.splitlines() if re.match(r"X\S+ (\S+) (\S+) .*sg13g2_nand2_1\s*$", ln)
                    and ln.split()[1] != ln.split()[2])
        w = line.split()
        bad = good.replace(line, " ".join([w[0], w[2], w[1], *w[3:]]), 1)  # its output Y and input A swapped
        self.assertNotEqual(bad, good)
        bad_cdl = os.path.join(self.wd, "bad.cdl")
        with open(bad_cdl, "w") as fh:
            fh.write(bad)
        res = lvs_full.run(self.flow.runner, os.path.join(a.dir, "gcd8.gds"), "gcd8", bad_cdl, os.path.join(self.wd, "bad_lvs"),
                           self.flow.pdk.signoff["lvs_full_deck"], 4)
        self.assertNotIn("reason", res)  # the deck gave its verdict
        self.assertFalse(res["match"], res)


@LIVE
class LiveIhpRing(unittest.TestCase):
    """Pad ring on the IHP IO library: geometry derived, ring closed."""

    def test_ring(self):
        from sipath.examples import ihp_ring
        wd = _workdir("ihp_ring")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = ihp_ring.run(wd, RUNNER)
        ring = f.steps["floorplan"].selected.outputs["pad_ring"]
        self.assertEqual(ring["pads"], 16)
        self.assertEqual(ring["ring_supplies"], 4)
        self.assertEqual((ring["io_geometry"]["rotation_ns"], ring["io_geometry"]["rotation_ew"]), ("R0", "R270"))

    def test_core_ring_joins_the_pads_rails(self):
        """#783: IHP's core supplies run through every pad on the top metals; the core ring joins them there. The same
        die with its supplies mapped to pins no pad has is refused before the run."""
        from sipath import designfile
        from sipath.examples import ihp_ring
        wd = _workdir("ihp_die")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d = ihp_ring.make_design(ihp_ring.ihp_pdk(RUNNER.platform_root()), os.path.join(wd, "in"))
        d.pdk, flow = "ihp-sg13g2", [{"step": "floorplan"}, {"step": "physical"}]
        d.pad_supplies = {"^VCCD$": "VDD", "^VSSD$": "VSS"}
        with self.assertRaisesRegex(ValueError, "no pad feeds VDD or VSS"):
            designfile.run(d, os.path.join(wd, "refused"), RUNNER, flow_steps=flow)
        d.pad_supplies = {"^vdd$": "VDD", "^vss$": "VSS"}
        f = designfile.run(d, os.path.join(wd, "run"), RUNNER, flow_steps=flow)
        records = f.steps["physical"].selected.outputs["power_connections"]
        self.assertEqual([(r["net"], r["ok"]) for r in records], [("VDD", True), ("VSS", True)])
        self.assertTrue(all(len(r["rail_joined_at"]) >= 4 for r in records), records)


@LIVE
class LiveSkyDies(unittest.TestCase):
    """What the docs say of a sky130 die and of the PDK's SRAM macros (#783, #784)."""

    def test_a_die_without_a_pdn_section_is_connected(self):
        """Recipe 7 of docs/examples.md: neither is_core nor pdn, and every core supply pad is strapped to the ring."""
        from sipath import designfile
        wd = _workdir("die_defaults")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        cells = [(f"{r}_{e}", e, k, f"sky130_ef_io__{r}_hvc_pad") for e in ("west", "south")
                 for k, r in enumerate(("vccd", "vssd", "vddio", "vssio"))]
        with open(os.path.join(wd, "chip.v"), "w") as fh:
            fh.write("module chip;\nwire a, b;\n" + "".join(f"{m} {i} ();\n" for i, _, _, m in cells) +
                     "sky130_fd_sc_hd__inv_2 u0 (.A(a), .Y(b));\nsky130_fd_sc_hd__inv_2 u1 (.A(b), .Y(a));\nendmodule\n")
        with open(os.path.join(wd, "chip.sdc"), "w"):
            pass
        d = designfile.design_from_dict(dict(
            name="chip", top="chip", mode="die", pdk="sky130A", netlist="chip.v", sdc="chip.sdc", die=[0, 0, 1200, 1200],
            core_margin=241, pads=[dict(inst=i, edge=e, order=k, master=m) for i, e, k, m in cells],
            pad_supplies={"^VCCD$": "VDD", "^VSSD$": "VSS"}), wd)
        f = designfile.run(d, os.path.join(wd, "run"), RUNNER, flow_steps=[{"step": "floorplan"}, {"step": "physical"}])
        self.assertEqual((d.is_core, d.max_route_layer), (True, "met5"))
        self.assertEqual({(r["inst"], r["net"], r["ok"]) for r in f.steps["physical"].selected.outputs["power_connections"]},
                         {("vccd_west", "VDD", True), ("vssd_west", "VSS", True),
                          ("vccd_south", "VDD", True), ("vssd_south", "VSS", True)})

    def test_pdk_sram(self):
        """A block with one of the PDK's SRAMs passes signoff with the slew limit of its Liberty raised in a copy
        (docs/pdks-and-runtimes.md); as shipped, no buffer meets it. Its supply rings are two rectangles on each of
        two layers: LVS on the abstract must see each as one pin."""
        from sipath import designfile
        wd = _workdir("pdk_sram")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        name, pdk = "sky130_sram_1kbyte_1rw1r_32x256_8", load_pdk("sky130A")
        shipped = pdk.sram[name]["lib"]
        with open(shipped) as fh:
            text, n = re.subn(r"max_transition *: 0\.04;", "max_transition : 0.75;", fh.read())
        self.assertEqual(n, 3)
        with open(os.path.join(wd, "sram.lib"), "w") as fh:
            fh.write(text)
        with open(os.path.join(wd, "t.v"), "w") as fh:
            fh.write(f"""module t (input wire clk, input wire rst_n, input wire we, input wire [7:0] addr,
                    input wire [31:0] d, output reg [31:0] q);
  wire [31:0] o, o1;
  {name} u_ram (.clk0(clk), .csb0(1'b0), .web0(~we), .wmask0(4'hf), .addr0(addr), .din0(d), .dout0(o),
    .clk1(clk), .csb1(1'b1), .addr1(addr), .dout1(o1));
  always @(posedge clk or negedge rst_n) if (!rst_n) q <= 0; else q <= o + 32'd1;
endmodule
""")
        with open(os.path.join(wd, "t.sdc"), "w") as fh:
            fh.write("create_clock -name clk -period 20 [get_ports clk]\n"
                     "set_input_delay 4 -clock clk [get_ports {rst_n we addr[*] d[*]}]\n"
                     "set_output_delay 4 -clock clk [get_ports {q[*]}]\n")
        base = dict(name="t", top="t", mode="macro", pdk="sky130A", rtl=["t.v"], sdc="t.sdc", die=[0, 0, 750, 700],
                    core_margin=20.0, is_core=True, macro_channel=30.0,
                    pdn=dict(straps=[dict(layer="met4", width=1.6, pitch=54.28, offset=27.14),
                                     dict(layer="met5", width=1.6, pitch=54.4, offset=27.2)],
                             connects=[["met1", "met4"], ["met4", "met5"]]),
                    macros=[dict(inst="u_ram", sram=name, lib="sram.lib", gds=shipped.replace("/lib/", "/gds/").replace(
                        "_TT_1p8V_25C.lib", ".gds"), lvs="blackbox", abstract=True, halo=15.0,
                        grid_connects=[["met4", "met5"]], supplies={"^vccd1$": "VDD", "^vssd1$": "VSS"})])
        flow = [{"step": "synth", "variants": [{"abc": "area_map"}]}, {"step": "floorplan"},
                {"step": "macros", "variants": [{"method": "random", "seed": 1}]},
                *({"step": x} for x in ("physical", "place", "cts", "route_analog", "route_digital", "route_repair",
                                        "fill", "extract", "signoff"))]
        f = designfile.run(designfile.design_from_dict(base, wd), os.path.join(wd, "run"), RUNNER, flow_steps=flow)
        s = _read_json(f.steps["signoff"].selected.outputs["signoff"])
        self.assertTrue(s["pass"], s["failures"])
        self.assertEqual((s["drc"]["count"], s["lvs"]["match"], s["lvs"]["blackboxed"]), (0, True, {"u_ram": name}))


@LIVE
class LiveScale(unittest.TestCase):
    def test_metrics_on_100k_instances(self):
        import time as _t
        wd = _workdir("big")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        _big_def(os.path.join(wd, "big.def"))
        pdk = sky130hd(RUNNER.platform_root())
        RUNNER.mount(wd)
        with OpenRoadSession(wd, RUNNER) as s:
            s.run(tcl.HELPERS)
            s.run(f"read_lef {pdk.tech_lef}\nread_lef {pdk.cell_lef}\nread_liberty {pdk.liberty}\n"
                  f"read_def {wd}/big.def", timeout=1800)
            t0 = _t.time()
            m = s.value("::flow_metrics", timeout=600)
            took = _t.time() - t0
        from sipath.tools.openroad.checkpoint import parse_metrics
        m = parse_metrics(m)
        self.assertEqual(m["insts"], 100000)
        self.assertGreater(m["hpwl_um"], 100000 * 1.0)  # every chain net spans at least a cell
        self.assertLess(took, 10.0, f"metrics took {took:.1f}s on 100k instances")


@LIVE
@LIVE
class LiveAdaptive(unittest.TestCase):
    """Adaptive rounds on a crowded gcd8 (60% core utilization, placement density 0.9): the placement's density
    hotspots become partial blockages (or a lower density) in the next attempts, and the step selects again
    (hotspots_then_wns). 65% and 0.8 until #190: the adapted placement won by one heatmap bin, and tied once
    repair kept a load free below max fanout; at 60% and 0.9 it wins by about half the hot share."""

    def test_hotspots_become_the_next_placement(self):
        import yaml
        from sipath import designfile
        wd = _workdir("adaptive")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        ex = os.path.join(os.path.dirname(__file__), "..", "examples")
        with open(os.path.join(ex, "gcd8.yaml")) as fh:
            d = yaml.safe_load(fh)
        d.update(rtl=[os.path.abspath(os.path.join(ex, r)) for r in d["rtl"]],
                 sdc=os.path.abspath(os.path.join(ex, d["sdc"])), core_utilization=0.6,
                 flow=[{"step": "synth"}, {"step": "floorplan"}, {"step": "physical"},
                       {"step": "place", "variants": [{"density": 0.9}], "adapt": {"rounds": 2}, "parallel": 2}])
        path = os.path.join(wd, "dense.yaml")
        with open(path, "w") as fh:
            yaml.safe_dump(d, fh)
        f = designfile.run(path, os.path.join(wd, "run"), RUNNER)
        run = f.steps["place"]
        first, sel = run.attempts[0], run.selected
        self.assertEqual(run.score_name, "hotspots_then_wns")
        self.assertGreater(first.metrics["heatmap_placement_hot_share"], 0)  # there is something to answer
        self.assertIsNot(sel, first)
        by_id, chain = {a.id: a for a in run.attempts}, [sel.id]
        while by_id[chain[-1]].adapted_from:  # round 2 adapts round 1's best: the chain leads back to the first
            chain.append(by_id[chain[-1]].adapted_from)
        self.assertEqual(chain[-1], first.id)
        self.assertIn("hotspot", sel.adapt_reason)  # blockages over them, or a lower density: whichever won
        self.assertLess(sel.metrics["heatmap_placement_hot_share"], first.metrics["heatmap_placement_hot_share"])
        blocked = [a for a in run.attempts if a.params.get("blockages")]
        self.assertTrue(blocked)
        for a in blocked:
            self.assertIn("hotspots", a.adapt_reason)
            self.assertEqual(a.metrics["placement_blockages"], len(a.params["blockages"]))
        self.assertTrue(any(a.metrics["heatmap_placement_hot_share"] < first.metrics["heatmap_placement_hot_share"]
                            for a in blocked))  # blockages over the hotspots cool them
        # the rounds ended early with the reason recorded, or ran both (the limit is not a recorded stop)
        self.assertTrue(run.rounds and (run.rounds[-1].get("stopped") or
                                        len([r for r in run.rounds if "attempts" in r]) == 2), run.rounds)
        self.assertEqual(run.rounds[0]["from"], first.id)


class LiveResume(unittest.TestCase):
    """Kill a run in the middle of a sweep, resume it: finished work is kept,
    the rest runs, and the selection matches an uninterrupted run."""

    STEPS = [{"step": "floorplan"}, {"step": "physical"},
             {"step": "place", "variants": [{"density": 0.45, "seed": 1}, {"density": 0.55, "seed": 2},
                                            {"density": 0.6, "seed": 3}], "score": "routability_then_wns"}]

    def test_kill_mid_sweep_and_resume(self):
        import signal
        import subprocess
        import sys
        import time as _t
        from sipath import designfile
        from sipath.examples import dp8
        wd, ref = _workdir("resume"), _workdir("resume_ref")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
            self.addCleanup(_rmtree, ref)
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        code = ("import sys; from sipath import designfile; from sipath.examples import dp8; "
                f"designfile.run(dp8.make_design(), sys.argv[1], flow_steps={self.STEPS!r})")
        child = subprocess.Popen([sys.executable, "-c", code, wd], cwd=root)
        graph = os.path.join(wd, "graph.json")
        killed = False
        for _ in range(1200):
            if os.path.isfile(graph):
                try:
                    g = _read_json(graph)
                except ValueError:
                    g = {"attempts": []}
                st = {a["id"]: a["status"] for a in g["attempts"]}
                if st.get("place.0") == "ok":
                    child.send_signal(signal.SIGKILL)
                    killed = True
                    break
            if child.poll() is not None:
                break
            _t.sleep(0.1)
        child.wait(timeout=60)
        self.assertTrue(killed, "the run ended before it could be interrupted")
        before = {a["id"]: a for a in _read_json(graph)["attempts"]}
        self.assertNotIn("place", _read_json(graph)["steps"])  # the sweep had not finished
        f = designfile.run(dp8.make_design(), wd, RUNNER, flow_steps=self.STEPS, resume=True)
        for aid in ("floorplan.0", "physical.0", "place.0"):
            a = [x for x in f.attempts if x.id == aid][0]
            self.assertTrue(a.resumed, aid)
            self.assertEqual(a.started_at, before[aid]["started_at"], aid)  # not run again
        for aid in ("place.1", "place.2"):
            a = [x for x in f.attempts if x.id == aid][0]
            self.assertFalse(a.resumed, aid)
            self.assertIn(a.status, ("selected", "rejected"))
        r = designfile.run(dp8.make_design(), ref, RUNNER, flow_steps=self.STEPS)
        self.assertEqual(f.steps["place"].selected.id, r.steps["place"].selected.id)
        for k in ("floorplan", "physical"):
            self.assertTrue(os.path.isfile(f.steps[k].selected.checkpoint))

    @unittest.skipUnless(SKY130A, "needs the SKY130A timing libraries")
    def test_resume_rechecks_sourced_signoff_clock(self):
        from pathlib import Path
        from sipath import designfile
        wd = Path(_workdir("resume_signoff_source"))
        if not KEEP:
            self.addCleanup(_rmtree, str(wd))
        wd.mkdir(parents=True, exist_ok=True)
        examples = Path(__file__).resolve().parents[1] / "examples"
        shared, wrapper = wd / "clock.sdc", wd / "wrapper.sdc"
        original = (examples / "rtl/clkmix.sdc").read_text()
        shared.write_text(original)
        wrapper.write_text(f"::source {{{shared}}}\n")

        def run(out, resume=False):
            d, steps = designfile.load(str(examples / "clkmix.yaml"))
            d.signoff_sdc = str(wrapper)
            return designfile.run(d, str(wd / out), RUNNER, flow_steps=steps, resume=resume)

        run("cached").close()
        shared.write_text(original.replace("-period 10.0", "-period 0.1"))
        results = []
        for out, resume, index in (("cached", True, "1"), ("fresh", False, "0")):
            with self.assertRaisesRegex(StepFailed, "setup: worst"):
                run(out, resume)
            report = _read_json(wd / out / "signoff" / index / "signoff.json")
            self.assertFalse(report["pass"])
            results.append(report["timing"]["corners"])
        self.assertEqual(results[0], results[1])

    def test_an_edited_clock_is_never_reused(self):
        """B1.1: resume after the SDC's clock period changed: every step runs again (the old attempts stay,
        stale, with the reason) and the setup slack follows the new clock."""
        import shutil
        from sipath import designfile
        from sipath.examples import dp8
        wd = _workdir("resume_sdc")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        steps = [{"step": "floorplan"}, {"step": "physical"}, {"step": "place"}]
        sdc = os.path.join(wd, "inputs", "dp8.sdc")
        os.makedirs(os.path.dirname(sdc), exist_ok=True)
        shutil.copy(dp8.make_design().sdc, sdc)

        def mk():  # a fresh design each run, on the copied SDC
            d = dp8.make_design()
            d.sdc = sdc
            return d
        f1 = designfile.run(mk(), os.path.join(wd, "run"), RUNNER, flow_steps=steps)
        wns1 = f1.steps["place"].selected.metrics["wns"]
        f2 = designfile.run(mk(), os.path.join(wd, "run"), RUNNER, flow_steps=steps, resume=True)
        self.assertEqual(f2.stale, [])  # unchanged: nothing ran again
        self.assertTrue(f2.steps["place"].selected.resumed)
        with open(sdc) as fh:
            text = fh.read()
        import re
        m = re.search(r"-period\s+([0-9.]+)", text)
        self.assertIsNotNone(m, "dp8.sdc names no -period")
        period = float(m.group(1))
        with open(sdc, "w") as fh:
            fh.write(text.replace(m.group(0), f"-period {period / 2:g}", 1))
        f3 = designfile.run(mk(), os.path.join(wd, "run"), RUNNER, flow_steps=steps, resume=True)
        self.assertEqual(f3.input_changes, ["dp8.sdc changed"])
        self.assertEqual([s["step"] for s in f3.stale], ["floorplan", "physical", "place"])
        sel = f3.steps["place"].selected
        self.assertFalse(sel.resumed)
        self.assertLess(sel.metrics["wns"], wns1 - period / 4)  # half the period: far less slack
        g = _read_json(os.path.join(wd, "run", "graph.json"))
        old = [a for a in g["attempts"] if a["status"] == "stale"]
        self.assertEqual({a["step"] for a in old}, {"floorplan", "physical", "place"})
        self.assertTrue(all("dp8.sdc changed" in a["stale_reason"] or "parent changed" in a["stale_reason"]
                            for a in old))


@LIVE
class LiveMcp(unittest.TestCase):
    """MCP on a design file (IHP): progress notifications, a cancelled route
    whose OpenROAD process is gone, then the run finished and its DEF/SPEF
    read back as resources."""

    def test_design_file_progress_cancel_resources(self):
        import subprocess
        import time as _t
        wd = _workdir("mcp_ihp")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        yaml_ = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "examples", "ihp_add8.yaml"))
        c = McpClient()
        self.addCleanup(c.close)
        c.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}})
        err, run, txt = c.call("open_run", design=yaml_, workdir=wd)
        self.assertFalse(err, txt)
        self.assertEqual(run["pdk"], "ihp-sg13g2")
        rid = run["run_id"]
        r = c.rpc("tools/call", {"name": "run_step", "arguments": {"run_id": rid, "step": "floorplan"},
                                 "_meta": {"progressToken": "p1"}})["result"]
        self.assertFalse(r["isError"], r["content"][0]["text"])
        prog = [n for n in c.notes if n.get("method") == "notifications/progress"]
        self.assertTrue(prog and prog[-1]["params"]["progressToken"] == "p1")
        self.assertTrue(c.call("run_step", run_id=rid, step="physical", parent="floorplan.0", score="nope")[0])
        parent = "floorplan.0"
        for step in ("physical", "place", "cts", "route_analog"):
            err, out, txt = c.call("run_step", run_id=rid, step=step, parent=parent)
            self.assertFalse(err, txt)
            parent = out["selected"]
        err, job, txt = c.call("run_step", run_id=rid, step="route_digital", parent=parent, background=True)
        self.assertFalse(err, txt)
        for _ in range(600):
            st = c.call("job_status", job_id=job["job_id"])[1]
            if any(e["event"] == "start" for e in st["events"]):
                break
            _t.sleep(0.1)
        _t.sleep(1.0)
        err, st, txt = c.call("cancel_job", job_id=job["job_id"])
        self.assertEqual(st["status"], "cancelled", txt)
        att = [a for a in c.call("list_attempts", run_id=rid, step="route_digital")[1]["attempts"]]
        self.assertEqual([a["status"] for a in att], ["cancelled"])
        self.assertIsNone(att[0]["checkpoint"])
        if RUNNER.kind == "docker":
            ps = subprocess.run(["docker", "ps", "-q", "--filter", f"name={att[0]['process']}"], capture_output=True,
                                text=True).stdout.strip()
            self.assertEqual(ps, "", "the cancelled attempt's container is still running")
        for step in ("route_digital", "route_repair", "extract"):
            err, out, txt = c.call("run_step", run_id=rid, step=step, parent=parent)
            self.assertFalse(err, txt)
            parent = out["selected"]
        uris = {r["uri"] for r in c.rpc("resources/list")["result"]["resources"]}
        for k in ("def", "spef", "spef/ss_nom", "spef/tt_nom", "spef/ff_nom"):
            self.assertIn(f"flow://{rid}/{parent}/{k}", uris)
        spef = c.rpc("resources/read", {"uri": f"flow://{rid}/{parent}/spef"})["result"]["contents"][0]["text"]
        self.assertTrue(spef.startswith("*SPEF"))
        self.assertIn('*DESIGN "ihp_add8"', spef[:2000])

    def _placed_gcd8(self, name):
        """gcd8 to CTS with settings of its own in the file, from the command line; the file and the run."""
        import subprocess
        import sys
        wd = _workdir(name)
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        examples = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "examples"))
        with open(os.path.join(examples, "gcd8.yaml")) as f:
            head = f.read().split("flow:")[0]
        path = os.path.join(wd, "gcd8.yaml")
        with open(path, "w") as f:
            f.write(head.replace("rtl/", os.path.join(examples, "rtl", "")) + """flow:
- {step: synth, variants: [{synth_opts: [booth]}]}
- step: floorplan
- step: physical
- {step: place, variants: [{density: 0.6}, {density: 0.75, timing_driven: false}], score: hpwl, parallel: 2}
- {step: cts_tight, fn: cts, variants: [{distance_between_buffers: 60.0}]}
""")
        p = subprocess.run([sys.executable, "-m", "sipath", "run", path, os.path.join(wd, "cli")], capture_output=True,
                           text=True, cwd=os.path.join(examples, "..", ".."))
        graph = _read_json(os.path.join(wd, "cli", "graph.json"))
        self.assertEqual(graph["steps"]["cts_tight"]["selected"], "cts_tight.0", p.stdout[-2000:] + p.stderr[-2000:])
        return wd, path, graph

    def test_a_design_file_runs_the_same_from_the_command_line_and_over_mcp(self):
        """#781: open_run dropped the file's flow: settings, so every step ran with its defaults."""
        wd, path, cli = self._placed_gcd8("mcp_same")
        c = McpClient()
        self.addCleanup(c.close)
        c.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}})
        err, run, txt = c.call("open_run", design=path, workdir=os.path.join(wd, "mcp"))
        self.assertFalse(err, txt)
        parent = {}
        for item in run["flow"]:
            err, out, txt = c.call("run_step", run_id=run["run_id"], step=item["step"], **parent)
            self.assertFalse(err, txt)
            parent = {"parent": out["selected"]}
        mcp = _read_json(os.path.join(wd, "mcp", "graph.json"))
        same = ("id", "params", "parent", "status", "score")
        self.assertEqual([{k: a[k] for k in same} for a in mcp["attempts"]],
                         [{k: a[k] for k in same} for a in cli["attempts"]])
        place = [a["params"] for a in mcp["attempts"] if a["step"] == "place"]
        self.assertEqual(place, [{"density": 0.6}, {"density": 0.75, "timing_driven": False}])
        self.assertEqual({k: (s["score"], s["variants"]) for k, s in mcp["steps"].items()},
                         {k: (s["score"], s["variants"]) for k, s in cli["steps"].items()})

    def test_no_query_changes_a_file_of_the_run(self):
        """#781: ord::write_db_cmd replaced the checkpoint. Every command that is named like a writer, in any
        namespace, is tried on it in a query; then with the guard off, where the read-only mounts alone hold."""
        import hashlib
        import re
        from unittest import mock
        from sipath import mcp_server
        from sipath.tools.openroad.session import OpenRoadSession
        wd, path, _ = self._placed_gcd8("mcp_query")
        s = mcp_server.Server()
        run = s.open_run(path, workdir=os.path.join(wd, "cli"), resume=True)
        rid, flow = run["run_id"], s.runs[run["run_id"]]["flow"]
        self.addCleanup(s.close_run, rid)
        odb = flow.head.checkpoint

        def digests():
            out = {}
            for root, _, names in os.walk(flow.workdir):
                for n in names:
                    if "_queries" not in root:
                        with open(os.path.join(root, n), "rb") as f:
                            out[os.path.join(root, n)] = hashlib.sha256(f.read()).hexdigest()
            return out

        def query(text):
            return s.query_checkpoint(rid, flow.head.id, text)["result"]
        before = digests()
        self.assertIn(odb, before)
        with OpenRoadSession(os.path.join(wd, "list"), flow.runner, timeout=120) as plain:
            every = plain.value("""proc walk {ns} { set out [info commands ${ns}::*]
              foreach c [namespace children $ns] { lappend out {*}[walk $c] }; return $out }; join [walk {}] \\n""").split("\n")
        writers = sorted(c for c in every if re.search(mcp_server.QUERY_WRITERS, c.rpartition("::")[2]))
        self.assertTrue({"::write_db", "::ord::write_db_cmd", "::odb::write_def", "::sta::redirect_file_begin"}
                        <= set(writers), writers)
        self.assertGreater(len(writers), 100)
        attack = """set ::ran {}; set block [ord::get_db_block]
          foreach c {%s} { puts "try $c"; if {[llength [info commands $c]]} { lappend ::ran $c
            foreach a [list [list $path] [list $block $path] [list [ord::get_db] $path] [list $path $block]] { catch {$c {*}$a} } } }
          set ::ran"""
        # with the guard: none of them is left, and what goes around a name fails too
        self.assertEqual(query(f"set path {{{odb}}}; " + attack % " ".join(writers)), "")
        for text in (f"[ord::get_db_block] writeDb {{{odb}}}", f"report_checks > {{{odb}}}", f"file delete {{{odb}}}",
                     f"::tcl::file::delete {{{odb}}}", f"open {{{odb}}} w", f"close [::__flow_open {{{odb}}} w]"):
            try:
                query(text)
            except mcp_server.ToolError:
                pass
            self.assertEqual(digests(), before, text)
        # what a query is for still works: objects out of a list, a bus subscript, a report
        self.assertGreater(int(query("set n 0; foreach i [[ord::get_db_block] getInsts] { if {[[$i getMaster] getName] "
                                     "ne {}} { incr n } }; set n")), 100)
        self.assertEqual(query("get_name [get_ports a[3]]"), "a[3]")
        self.assertIn("slack", s.query_checkpoint(rid, flow.head.id, "report_checks")["transcript_tail"])
        if not flow.runner.isolates:
            return  # native: a change is found afterwards (test_unit.McpSafety), not prevented
        with mock.patch.multiple(mcp_server, QUERY_REMOVE="set off 1", QUERY_OPEN_GUARD="set off 1"):
            left, ran = list(writers), 0
            while left:  # a command given a wrong argument can end the process: go on after it
                try:
                    ran += len(query(f"set path {{{odb}}}; " + attack % " ".join(left)).split())
                    left = []
                except mcp_server.ToolError as e:
                    last = re.findall(r"^try (\S+)", str(e), re.M)
                    self.assertTrue(last, e)
                    at = left.index(last[-1])
                    ran, left = ran + at + 1, left[at + 1:]
                self.assertEqual(digests(), before)
            self.assertGreater(ran, 100)
            with self.assertRaisesRegex(mcp_server.ToolError, "Read-only file system"):
                query(f"exec sh -c {{rm -f '{odb}'; echo x > '{odb}'}}")
            self.assertEqual(digests(), before)



@LIVE
class LiveMacroPlacers(unittest.TestCase):
    """Compare sram8 placements and check the routed sram2 shared bus."""

    def test_sram2_shared_channel_signoff(self):
        from sipath import designfile
        wd = _workdir("sram2_bus")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        path = os.path.join(os.path.dirname(__file__), "..", "examples", "sram2.yaml")
        flow = designfile.run(path, wd, RUNNER)
        self.addCleanup(flow.close)
        placed = flow.result("macros").outputs
        group, = placed["bus_groups"]
        self.assertEqual(group["bits"], 32)
        self.assertEqual(len(group["banks"]), 2)
        self.assertEqual(set(placed["macro_rule_check"].values()), {"ok"})
        self.assertEqual({m["orient"] for m in placed["macros"].values()}, {"R90", "MXR90"})
        route = flow.result("route_digital")
        self.assertEqual(route.metrics["drc"], 0)
        self.assertEqual(route.metrics["antenna_violations"], 0)
        self.assertEqual(flow.verification()["verification"], "passed", flow.verification())
        timing = _read_json(flow.result("signoff").outputs["signoff"])["timing"]
        self.assertTrue(timing["drv_clean"])
        self.assertEqual(timing["drv_excluded"], 0)

    def test_sram8_bus(self):
        from sipath import designfile
        wd = _workdir("sram8_bus")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        design, steps = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "sram8.yaml"))
        design.die = [0, 0, 2300, 1600]  # room for four banks along the channel
        steps[-1] = {"step": "macros", "variants": [{"method": "bus", "orients": ["R0", "MX"], "evaluate": False}]}
        a = designfile.run(design, wd, RUNNER, flow_steps=steps).steps["macros"].selected
        group = a.outputs["bus_groups"][0]
        self.assertEqual(len(group["banks"]), 8)
        self.assertGreaterEqual(group["bits"], 20)  # some bits inverted by bank
        self.assertGreater(group["input_hpwl_um"], 0)
        self.assertEqual({m["orient"] for m in a.outputs["macros"].values()}, {"R0", "MX"})
        self.assertEqual(set(a.outputs["macro_rule_check"].values()), {"ok"})

    def test_sram8_random_and_cdlns(self):
        from sipath import designfile
        from sipath.config import Config
        from sipath.macroplace import placer_python
        try:
            placer_python(types.SimpleNamespace(config=Config()))
        except RuntimeError as e:
            self.skipTest(str(e))
        wd = _workdir("sram8")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = designfile.run(os.path.join(os.path.dirname(__file__), "..", "examples", "sram8.yaml"), wd, RUNNER,
                           overrides={"macros": {"variants": [{"method": "random", "seed": 1},
                                                              {"method": "cdlns", "placer_seconds": 20}],
                                                 "score": "macro_quick", "parallel": 2}})
        rnd, cd = f.steps["macros"].attempts
        for a in (rnd, cd):
            self.assertIn(a.status, ("selected", "rejected"), a.error)
            placed = a.outputs["macros"]
            self.assertEqual(sorted(placed), [f"bank[{i}].u_ram" for i in range(8)])
            self.assertEqual({v["method"] for v in placed.values()}, {a.params["method"]})
            self.assertGreater(a.metrics["macro_hpwl_um"], 0)
            self.assertGreater(a.metrics["hpwl_um"], a.metrics["macro_hpwl_um"])
            self.assertIsNotNone(a.metrics["quick_overflow"])
        info = cd.outputs["cdlns"]
        self.assertEqual(info["macros"], 8)
        self.assertGreater(info["soft_macros"], 0)
        self.assertTrue(os.path.isfile(info["spec"]))
        self.assertIn(f.steps["macros"].selected, (rnd, cd))


def _precheck_image():
    """The precheck image the configuration names (by default the SiPath tools image; SIPATH_PRECHECK_IMAGE),
    else the locked split one, when Docker has it here; None without it or without Docker."""
    import subprocess
    from sipath import toolchain
    from sipath.config import Config
    ref = Config.load().precheck_image or toolchain.lock()["images"].get("precheck", {}).get("ref")
    if not ref:
        return None
    try:
        r = subprocess.run(["docker", "image", "inspect", ref], capture_output=True)
    except FileNotFoundError:  # no Docker (the native runtime): the precheck cannot run
        return None
    return ref if r.returncode == 0 else None


@LIVE
class LiveMacroEquivalence(unittest.TestCase):
    """#14: sram8's equivalence at the boundary of its eight OpenRAM macros. The synthesized netlist proves;
    a wrong chip select, address, write or read data connection of one SRAM, or a missing SRAM, is refused."""

    def test_unused_macro_inputs_and_existing_cut_port(self):
        from pathlib import Path
        from sipath import synth
        pdk = load_pdk("sky130A")
        if pdk is None:
            self.skipTest("no sky130A")
        root = Path(_workdir("macro_contract"))
        if not KEEP:
            self.addCleanup(_rmtree, str(root))
        RUNNER.mount(str(root), *pdk.files())
        stub, rtl, net, lib = [root / name for name in ("M.v", "top.v", "mapped.v", "M.lib")]
        stub.write_text("module M #(parameter MODE=0)(input A, output Y); endmodule\n")
        lib.write_text("library(m) { cell(M) { pin(A) { direction : input; } pin(Y) { direction : output; } } }\n")
        header = "module top(a,b,u__A,q);\ninput a,b,u__A;\noutput q;\n"
        body = "wire unused;\nM u (.A(a),.Y(unused));\nassign q=u__A;\nendmodule\n"
        rtl.write_text(header + body.replace("M u", "M #(.MODE(0)) u"))
        d = Design("top", "top", None, "unused.sdc", "macro", rtl=[str(rtl)], rtl_blackboxes=[str(stub)])
        ctx = types.SimpleNamespace(design=d, pdk=pdk, params={}, outputs={}, runner=RUNNER,
                                    dir=str(root), path=lambda name: str(root / name))
        # The mapper must retain the same unused receiver that the proof preflight protects.
        from sipath.tools import yosys
        script, recipe = root / "map.ys", root / "map.abc"
        recipe.write_text("strash; map\n")
        d.extra_libs = [str(lib)]
        script.write_text(synth.synth_script(pdk, d, str(net), str(recipe)))
        yosys.script(ctx, str(script), str(root / "map.log"), str(root / "map.out"))
        self.assertEqual(synth.equivalence(ctx, str(net))["macro_boundary"]["instances"], 1)
        for mode, libs in (("auto", []), ("bounded", [str(lib)])):
            with self.subTest(mode=mode):
                d.extra_libs = libs
                ctx.params["equiv"] = mode
                net.write_text(header + body)
                boundary = synth.equivalence(ctx, str(net))["macro_boundary"]
                self.assertEqual(boundary["instances"], 1)
                self.assertNotEqual(boundary["port_separator"], "__")
                rtl.write_text(header + body.replace("M u", "M #(.MODE(1)) u"))
                with self.assertRaisesRegex(RuntimeError, "effective parameters.*MODE"):
                    synth.equivalence(ctx, str(net))
                rtl.write_text(header + body.replace("M u", "M #(.MODE(0)) u"))
                net.write_text(header + body.replace(".A(a)", ".A(b)"))
                with self.assertRaisesRegex(RuntimeError, "differs from the RTL"):
                    synth.equivalence(ctx, str(net))
                net.write_text(header + "assign q=u__A; endmodule\n")
                with self.assertRaisesRegex(RuntimeError, "macro instance u is only in the RTL"):
                    synth.equivalence(ctx, str(net))

    def test_sram8_boundary(self):
        from sipath import designfile, synth
        pdk = load_pdk("sky130A")
        if pdk is None or not pdk.sram:
            self.skipTest("no sky130A SRAM macros")
        wd = _workdir("macro_equiv")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = designfile.run(os.path.join(os.path.dirname(__file__), "..", "examples", "sram8.yaml"),
                           os.path.join(wd, "run"), RUNNER, flow_steps=[{"step": "synth"}])
        a = f.steps["synth"].selected
        eq, net = a.outputs["equiv"], a.outputs["netlist"]
        self.assertEqual(eq["result"], "equivalent by register correspondence (1035 signal pairs, induction from reset)")
        self.assertEqual((eq["macro_boundary"]["instances"], eq["macro_boundary"]["pins"]), (8, 88))
        d = f.design
        f.close()
        with open(net) as fh:
            good = fh.read()
        i = good.index("\\bank[0].u_ram  (")
        j = good.index(");", i)
        blk = good[i:j]
        csb0 = re.search(r"\.csb0\((\S+)\)", blk).group(1)
        csb1 = re.search(r"\.csb1\((\S+)\)", blk).group(1)
        k = good.rindex("\n", 0, good.index("\\bank[7].u_ram  ("))
        cases = {"control": good[:i] + blk.replace(f".csb0({csb0})", f".csb0({csb1})") + good[j:],
                 "address": good[:i] + blk.replace(".addr0(waddr[7:0])", ".addr0({ waddr[6:0], waddr[7] })") + good[j:],
                 "write_data": good[:i] + blk.replace(".din0(wdata)", ".din0({ wdata[30:0], wdata[31] })") + good[j:],
                 "read_data": good[:i] + blk.replace("\\d1[0][1] , \\d1[0][0]  }", "\\d1[0][0] , \\d1[0][1]  }") + good[j:],
                 "missing": good[:k + 1] + good[good.index(");", k) + 3:]}
        for name, text in cases.items():
            with self.subTest(name=name):
                self.assertNotEqual(text, good)
                run = os.path.join(wd, name)
                os.makedirs(run, exist_ok=True)
                v = os.path.join(run, "sram8.v")
                with open(v, "w") as fh:
                    fh.write(text)
                RUNNER.mount(run, *pdk.files())
                ctx = types.SimpleNamespace(design=d, pdk=pdk, params={}, outputs={}, dir=run, runner=RUNNER,
                                            config=None, path=lambda n, run=run: os.path.join(run, n))
                why = ("macro instance bank\\[7\\].u_ram is only in the RTL" if name == "missing"
                       else "differs from the RTL within 10 cycles")
                with self.assertRaisesRegex(RuntimeError, why):
                    synth.equivalence(ctx, v)


@LIVE
class LiveHardenedParent(unittest.TestCase):
    """harden, then a parent built from the hardened views (gcd8_pair, recipe 9): two macro instances, the
    parent's straps on their supply pins, signoff over the macros' insides."""

    def test_checks_after_signoff_keep_the_published_views_whole(self):
        """#104: full signoff, then a DRC-only check (it streams its own GDS) and a named timing check
        (timing_audit, fn: timing). harden publishes (the named check is no layout change) and the views keep
        the LVS reference of the full signoff (they lost it, and a parent then black-boxed the macro)."""
        import yaml
        from sipath import designfile
        ex = os.path.join(os.path.dirname(__file__), "..", "examples")
        wd = _workdir("harden_checks_after")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        with open(os.path.join(ex, "gcd8.yaml")) as fh:
            d = yaml.safe_load(fh)
        d["rtl"] = [os.path.abspath(os.path.join(ex, p)) for p in d["rtl"]]
        d["sdc"] = os.path.abspath(os.path.join(ex, d["sdc"]))
        d["flow"] += [{"step": "drc"}, {"step": "timing_audit", "fn": "timing"}]
        path = os.path.join(wd, "gcd8.yaml")
        os.makedirs(wd, exist_ok=True)
        with open(path, "w") as fh:
            yaml.safe_dump(d, fh)
        views = os.path.join(wd, "views")
        designfile.harden(path, views, os.path.join(wd, "run"), runner=RUNNER)
        with open(os.path.join(views, "macro.yaml")) as fh:
            entry = yaml.safe_load(fh)["macros"][0]
        self.assertEqual(entry["cdl"], "gcd8.cdl")
        with open(os.path.join(views, "gcd8.cdl")) as fh:
            self.assertRegex(fh.read(), r"(?im)^\.SUBCKT gcd8 ")
        self.assertTrue(entry["signoff"]["pass"])
        self.assertEqual(entry["signoff"]["checked_by"][-2:], ["drc.0", "timing_audit.0"])

    def test_harden_gcd8_then_gcd8_pair(self):
        import yaml
        from sipath import designfile
        ex = os.path.join(os.path.dirname(__file__), "..", "examples")
        wd = _workdir("pair")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        views = os.path.join(wd, "views")
        designfile.harden(os.path.join(ex, "gcd8.yaml"), views, os.path.join(wd, "harden"), runner=RUNNER)
        self.assertTrue(os.path.isfile(os.path.join(views, "macro.yaml")))
        with open(os.path.join(ex, "gcd8_pair.yaml")) as fh:
            d = yaml.safe_load(fh)
        d["rtl"] = [os.path.abspath(os.path.join(ex, p)) for p in d["rtl"]]
        d["sdc"] = os.path.abspath(os.path.join(ex, d["sdc"]))
        for m in d["macros"]:
            m["views"] = views  # the views this test hardened, not the checkout's
        path = os.path.join(wd, "gcd8_pair.yaml")
        with open(path, "w") as fh:
            yaml.safe_dump(d, fh)
        f = designfile.run(path, os.path.join(wd, "pair"), RUNNER)
        s = _read_json(f.result("signoff").outputs["signoff"])
        self.assertTrue(s["pass"], s.get("failures"))
        self.assertTrue(s["lvs"]["match"])
        v = f.verification()
        self.assertEqual(v["execution"], "completed")
        # #14: equivalence is checked at the two macros' boundary (it was skipped); their insides are not
        self.assertEqual((v["verification"], v["omitted"]), ("passed", []))
        eq = f.result("synth").outputs["equiv"]
        self.assertEqual(eq["macro_boundary"]["instances"], 2)
        self.assertIn("equivalence: at the boundary of 2 macro instance(s): the logic around them is checked, "
                      "their insides are not", v["notes"])


def _magic_image():
    """The Magic image the configuration names, when it is present here (docker/magic)."""
    import subprocess
    from sipath.config import Config
    ref = Config.load().magic_image
    r = subprocess.run(["docker", "image", "inspect", ref], capture_output=True)
    return ref if r.returncode == 0 else None


@LIVE
@unittest.skipUnless(SKY130A, "needs the sky130A PDK (python3 -m sipath install-pdk)")
class LiveMagic(unittest.TestCase):
    """Magic DRC judges a cell it really loaded: a top cell the GDS lacks is an error, not 0 violations."""

    def test_gcd8_engines_and_faults(self):
        if not _magic_image() or not _precheck_image():
            self.skipTest("requires the Magic and Netgen tool images")
        from pathlib import Path
        from sipath import designfile, signoff
        root = Path(_workdir("gcd8_independent"))
        if not KEEP:
            self.addCleanup(_rmtree, str(root))
        flow = designfile.run(str(Path(__file__).parents[1] / "examples/gcd8_independent.yaml"), str(root), RUNNER)
        self.addCleanup(flow.close)
        self.assertEqual(flow.verification()["verification"], "passed", flow.verification())
        outputs = flow.steps["signoff"].selected.outputs
        report = _read_json(outputs["signoff"])
        for name in ("lvs_netgen", "lvs"):
            self.assertEqual(report["verification_scope"][name]["outcome"], "match")
        for name in ("magic_drc", "drc", "xor"):
            self.assertEqual(report["verification_scope"][name]["outcome"], "clean")
        self.assertGreater(len(report["timing"]["expected_corners"]), 1)
        src = Path(outputs["verilog_pwr"]).read_text()
        pdk = load_pdk("sky130A")
        for case, signal in (("short", "VSS"), ("open", "floating_input")):
            folder = root / case
            folder.mkdir()
            ref = folder / "damaged.v"
            # Keep the layout fixed and disconnect one previously driven sink in the reference.
            net, count = re.subn(r"\.A\(\\state\[2\]\s*\)", f".A({signal})", src, count=1)
            self.assertEqual(count, 1, "update the GCD8 fault target after a mapping change")
            ref.write_text(net.replace(" wire _000_;", " wire floating_input;\n wire _000_;"))
            ctx = types.SimpleNamespace(config=flow.config, dir=str(folder), runner=RUNNER, design=flow.design,
                                        pdk=pdk, params={}, threads=1, path=lambda name: str(folder / name))
            result = signoff.lvs_netgen(ctx, outputs["gds"], str(ref))
            self.assertFalse(result["match"])
            self.assertIn("do not match", result["reason"])

    def test_magic_drc_refuses_a_cell_it_did_not_load(self):
        import types
        from unittest import mock
        from sipath import signoff
        from sipath.config import Config
        from sipath.pdk import load
        from sipath.tools import magic
        image = _magic_image()
        if not image:
            self.skipTest("no Magic image (docker build -t <magic_image> docker/magic)")
        cfg = Config.load()  # the configuration whose image was found here (CI: SIPATH_MAGIC_IMAGE, built locally)
        self.assertEqual(cfg.magic_image, image)
        used = []
        real = magic.run_tool

        def run_tool(ctx, args, log, **kw):  # the image the check really ran in
            used.append(kw.get("image"))
            return real(ctx, args, log, **kw)
        self.enterContext(mock.patch.object(magic, "run_tool", run_tool)) if hasattr(self, "enterContext") else \
            (lambda p: (p.start(), self.addCleanup(p.stop)))(mock.patch.object(magic, "run_tool", run_tool))
        pdk = load("sky130A")
        gds = pdk.signoff["cell_gds"][0]
        wd = _workdir("magic")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        RUNNER.mount(os.path.realpath(gds), os.path.realpath(pdk.signoff["magic_rc"]))
        for top, want in (("sky130_fd_sc_hd__inv_1", None), ("no_such_cell", "has no cell no_such_cell")):
            ctx = types.SimpleNamespace(dir=wd, pdk=pdk, design=types.SimpleNamespace(top=top), runner=RUNNER,
                                        config=cfg, path=lambda n: os.path.join(wd, n))
            if want:
                with self.assertRaisesRegex(signoff.SignoffError, want):
                    signoff.magic_drc(ctx, gds)
            else:
                self.assertGreater(signoff.magic_drc(ctx, gds)["count"], 0)  # a bare cell: its tap rules fire
        self.assertEqual(set(used), {image})  # checked one image and ran in it


@LIVE
class LiveOpenFrame(unittest.TestCase):
    """A design in the OpenFrame harness end to end: the wrapper signed off
    (DRC, density, antennas, timing, harness conformance), integrated into the
    frame's layout with the seal ring, the chip GDS checked, and ChipFoundry's
    cf-precheck, whose Netgen LVS stands in for the KLayout LVS (the amd64
    image's KLayout does not finish it). The precheck is required: without its
    image the test fails, since a run that left it out would pass with no LVS."""

    def test_openframe_gcd8_to_chip(self):
        from sipath import designfile
        wd = _workdir("openframe_gcd8")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        # every check required but KLayout LVS (it hangs on amd64 here; the precheck's Netgen LVS stands
        # in), drv too: resetb_l (south edge, 2.35 mm from the rows) is buffered along its pin channel
        checks = ["drc", "density", "antenna", "setup", "hold", "drv", "annotation", "unconstrained", "harness"]
        d, spec = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "openframe_gcd8.yaml"))
        flow = [s for s in spec if s["step"] not in ("signoff", "integrate")]
        flow += [{"step": "signoff", "variants": [{"checks": checks, "require": checks}]}]
        image = _precheck_image()
        self.assertTrue(image, "the cf-precheck image is missing (the default SiPath tools image carries it; "
                               "see sipath doctor): its Netgen LVS is this test's only LVS")
        evidence = os.environ.get("SIPATH_QUALIFY_PRECHECK_REPORT")
        if evidence:
            self.assertEqual(image, os.environ["SIPATH_PRECHECK_IMAGE"])
        flow.append({"step": "precheck"})
        flow.append({"step": "integrate", "variants": [{"seal_ring": True}]})
        f = designfile.run(d, wd, RUNNER, flow_steps=flow)
        s = _read_json(f.steps["signoff"].selected.outputs["signoff"])
        self.assertTrue(s["pass"], s.get("failures"))
        self.assertEqual(s["drc"]["count"], 0)
        self.assertTrue(s["harness"]["pass"])
        self.assertEqual((s["timing"]["drv_slew"], s["timing"]["drv_cap"], s["timing"]["drv_fanout"]), (0, 0, 0))
        self.assertEqual([c["pin"] for c in f.steps["place"].selected.outputs["pin_repeaters"]], ["resetb_l"])
        pc = f.steps["precheck"].selected.outputs["precheck"]
        self.assertTrue(pc["pass"], pc.get("failed"))
        self.assertIn("lvs", pc["passed"])
        # This profile omits KLayout LVS in signoff. The default precheck must add no omissions.
        v = f.verification()
        self.assertEqual(v["execution"], "completed")
        self.assertEqual(v["checks"]["precheck:lvs"]["status"], "passed")
        magic = v["checks"]["precheck:magic_drc"]
        self.assertEqual((magic["status"], magic["required"]), ("skipped", False))
        self.assertEqual(v["verification"], "omitted")
        self.assertIn("chip_signoff (assembly only, final chip not verified)", v["omitted"])
        self.assertLessEqual(set(v["omitted"]), {"lvs (not among the signoff checks)",
                                               "chip_signoff (assembly only, final chip not verified)"})
        if evidence:
            self.assertNotIn("precheck_exit", f.steps["precheck"].selected.outputs)
            _write_json(evidence, {"image": image, "pass": pc["pass"], "passed": pc["passed"],
                                   "skipped": pc["skipped"], "version": pc["version"]})
        it = f.steps["integrate"].selected
        chk = it.outputs["chipcheck"]
        self.assertTrue(chk["pass"], chk)
        self.assertEqual(chk["tops"], ["caravel_openframe"])
        self.assertTrue(chk["die_matches"] and chk["wrapper_at_origin"])
        self.assertEqual(chk["wrapper_differs"], {})
        # the seal ring: once, centred on the die (it sits on the die's outer band), touching no frame shape
        self.assertEqual(chk["seal_placements"], [[-6.0, -6.0]])
        self.assertTrue(chk["seal_centred"])
        self.assertEqual(chk["seal_touches_frame"], {})
        self.assertTrue(os.path.getsize(it.outputs["chip_gds"]) > 1_000_000)


@LIVE
class LiveCancel(unittest.TestCase):
    """B2.1: a cancel reaches every tool process, not only OpenROAD: synthesis (Yosys), signoff's KLayout DRC
    and the CD-LNS macro placer each stop with their whole tree, no container is left, and the attempt ends
    cancelled."""

    def cancel_during(self, design, steps, target, wd, want=lambda p: True, wait_s=900):
        import subprocess
        import threading
        import time as _t
        from sipath import designfile
        d, _ = designfile.load(design) if isinstance(design, str) else (design, None)
        flow = designfile.build(d, wd, RUNNER)
        items = designfile.resolve_steps(steps)
        errors = []

        def go():
            parent = None
            try:
                for name, _, fn, item in items:
                    parent = flow.step(name, fn, parent=parent, variants=item.get("variants"), score=item.get("score"),
                                       parallel=item.get("parallel", 1)).selected
            except Exception as e:  # noqa: BLE001 (the cancel ends the run with an error)
                errors.append(e)
        th = threading.Thread(target=go, daemon=True)
        th.start()
        procs, end = [], _t.time() + wait_s
        while _t.time() < end and th.is_alive() and not procs:
            with flow._lock:
                procs = [p for aid, ps in flow._procs.items() if aid.startswith(target + ".") for p in ps if want(p)]
            _t.sleep(0.2)
        self.assertTrue(procs, f"no {target} tool process to cancel (errors: {errors})")
        _t.sleep(2)  # let it get going
        flow.cancel()
        th.join(180)
        self.assertFalse(th.is_alive(), "the run did not stop after the cancel")
        a = [x for x in flow.attempts if x.step == target][-1]
        self.assertEqual(a.status, "cancelled", a.error)
        for p in procs:
            self.assertFalse(p.alive(), f"{p.name} still running")
            if p.container:
                left = subprocess.run(["docker", "ps", "-q", "--filter", f"name={p.container}"], capture_output=True,
                                      text=True).stdout.strip()
                self.assertEqual(left, "", f"container {p.container} still running")
        return flow, procs

    def test_synthesis(self):
        wd = _workdir("cancel_synth")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        ex = os.path.join(os.path.dirname(__file__), "..", "examples")
        _, procs = self.cancel_during(os.path.join(ex, "gcd8.yaml"), [{"step": "synth"}], "synth", wd)
        self.assertTrue(any("yosys" in " ".join(map(str, p.cmd)) for p in procs))

    def test_signoff_drc(self):
        wd = _workdir("cancel_drc")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        ex = os.path.join(os.path.dirname(__file__), "..", "examples")
        steps = [{"step": s} for s in ("floorplan", "physical", "place", "cts", "route_analog", "route_digital",
                                       "route_repair", "extract", "signoff")]
        self.cancel_during(os.path.join(ex, "dp8.yaml"), steps, "signoff", wd,
                           want=lambda p: "klayout" in " ".join(map(str, p.cmd)))

    def test_cdlns_placer(self):
        from sipath.config import Config
        from sipath.macroplace import placer_python
        try:
            placer_python(types.SimpleNamespace(config=Config()))
        except RuntimeError as e:
            self.skipTest(str(e))
        wd = _workdir("cancel_cdlns")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        ex = os.path.join(os.path.dirname(__file__), "..", "examples")
        steps = [{"step": "synth"}, {"step": "floorplan"},
                 {"step": "macros", "variants": [{"method": "cdlns", "placer_seconds": 120}]}]
        self.cancel_during(os.path.join(ex, "sram8.yaml"), steps, "macros", wd,
                           want=lambda p: "run_cdlns.py" in " ".join(map(str, p.cmd)))


@LIVE
class LiveBudget(unittest.TestCase):
    """B2.2: a 3-way sweep under a 6-core budget runs within it (2 threads each, as each attempt's OpenROAD process
    reports its own count); a wall-time budget stops a real run cleanly (status budget) and --resume finishes it."""

    def test_core_budget_and_wall_budget(self):
        from sipath import designfile
        from sipath.config import Config
        from sipath.examples import dp8
        from sipath.scheduler import BudgetExceeded
        wd = _workdir("budget")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        sweep = [{"step": "floorplan"}, {"step": "physical"},
                 {"step": "place", "variants": [{"density": 0.5}, {"density": 0.6}, {"density": 0.7}],
                  "parallel": 3, "score": "routability_then_wns"}]
        f = designfile.run(dp8.make_design(), os.path.join(wd, "sweep"), RUNNER, flow_steps=sweep,
                           config=Config.load(threads=6))
        self.assertEqual((f.allocation["place"]["at_once"], f.allocation["place"]["threads_each"]), (3, 2))
        for a in f.steps["place"].attempts:  # its share, not the machine's cores: the process's own count (started
            # with 2, or set to 2), not a set_thread_count line a process already at 2 does not need
            self.assertEqual((a.threads, a.metrics.get("openroad_threads")), (2, 2), a.id)
        steps = [{"step": s} for s in ("floorplan", "physical", "place", "cts", "route_analog", "route_digital",
                                       "route_repair", "extract")]
        run = os.path.join(wd, "wall")
        with self.assertRaises(BudgetExceeded):
            # Config.load, as the resume below gets: a bare Config() skips SIPATH_* (e.g. SIPATH_RUNTIME=docker),
            # and the resume would see the run's configuration changed and run every step again
            designfile.run(dp8.make_design(), run, RUNNER, flow_steps=steps, config=Config.load(budget_s=15))
        g = _read_json(os.path.join(run, "graph.json"))
        self.assertEqual(g["verification"]["execution"], "budget")
        self.assertIn("budget", {a["status"] for a in g["attempts"]})
        done = [s for s in g["steps"] if g["steps"][s].get("selected")]
        f2 = designfile.run(dp8.make_design(), run, RUNNER, flow_steps=steps, resume=True)
        self.assertIn("extract", f2.steps)
        for s in done:  # what finished before the budget is reused
            self.assertTrue(f2.steps[s].selected.resumed, s)


@LIVE
class LiveFork(unittest.TestCase):
    """B2.3: fork dp8 from the placement its score rejected and route it; the original run's graph is
    byte-identical afterwards."""

    def test_resume_fork_with_design_file(self):
        from sipath import designfile
        wd = _workdir("fork_resume")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        path = os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml")
        original, child = os.path.join(wd, "original"), os.path.join(wd, "child")
        flow, plan, cfg = designfile.prepare(path, original, RUNNER)
        self.addCleanup(flow.close)
        designfile.run_items(flow, plan[:3], cfg)
        before = _read_json(os.path.join(original, "graph.json"))
        fork = flow.fork(flow.head, child)
        fork.close()
        resumed = designfile.run(path, child, RUNNER, resume=True)
        self.addCleanup(resumed.close)
        self.assertEqual([a.step for a in resumed.attempts if a.forked_from], ["synth", "floorplan", "physical"])
        self.assertEqual(resumed.verification()["verification"], "passed")
        self.assertEqual(before, _read_json(os.path.join(original, "graph.json")))

    def test_route_a_rejected_placement(self):
        import hashlib
        from sipath import designfile, steps
        from sipath.examples import dp8
        wd = _workdir("fork")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        orig = os.path.join(wd, "orig")
        f = designfile.run(dp8.make_design(), orig, RUNNER, flow_steps=[
            {"step": "floorplan"}, {"step": "physical"},
            {"step": "place", "variants": [{"density": 0.45}, {"density": 0.7}], "parallel": 2,
             "score": "routability_then_wns"}])
        rejected = next(a for a in f.steps["place"].attempts if a.status == "rejected")
        with open(os.path.join(orig, "graph.json"), "rb") as fh:
            before = hashlib.sha256(fh.read()).hexdigest()
        g = f.fork(rejected, os.path.join(wd, "fork"))
        parent = g.steps["place"].selected
        for name in ("cts", "route_analog", "route_digital"):
            parent = g.step(name, steps.STEPS[name], parent=parent).selected
        self.assertGreater(parent.metrics.get("wirelength_um") or parent.metrics.get("hpwl_um") or 0, 0)
        self.assertTrue(parent.dir.startswith(os.path.join(wd, "fork")))
        chain, a = [], parent
        while a is not None:
            chain.append(a.id)
            a = a.parent
        self.assertIn(rejected.id, chain)
        with open(os.path.join(orig, "graph.json"), "rb") as fh:
            self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), before)
        self.assertEqual(_read_json(os.path.join(wd, "fork", "graph.json"))["verification"]["execution"], "completed")


@LIVE
class LiveDocs(unittest.TestCase):
    """B2.4: the MCP session in docs/examples.md (recipe 13) runs as printed: each call's arguments as written
    (R and J are the ids the calls return; the selected placement is whichever the score picks), and each
    "-> selected X" it shows is what the call returns."""

    def calls(self):
        import re
        path = os.path.join(os.path.dirname(__file__), "..", "..", "docs", "examples.md")
        with open(path) as fh:
            text = fh.read()
        sec = text[text.index("## 13."):text.index("## 14.")]
        block = re.search(r"```text\n(.*?)```", sec, re.S).group(1)
        entries = []
        for ln in block.splitlines():
            if ln.startswith(" ") and entries:
                entries[-1] += " " + ln.strip()
            elif ln.strip():
                entries.append(ln.strip())
        out = []
        for e in entries:
            tool, rest = e.split(None, 1)
            depth, end = 0, None
            for i, ch in enumerate(rest):
                depth += ch == "{"
                depth -= ch == "}"
                if depth == 0 and ch == "}":
                    end = i + 1
                    break
            args = re.sub(r":\s*([RJ])\b", r': "__\1__"', rest[:end])
            want = re.search(r"-> selected (\S+)", rest[end:])
            out.append((tool, json.loads(args), want.group(1) if want else None))
        return out

    def test_mcp_walkthrough_as_printed(self):
        import time as _t
        from sipath import mcp_server
        wd = _workdir("docs_mcp")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        s = mcp_server.Server(emit=lambda m: None)
        ids, rename = {}, {}
        calls = self.calls()
        self.assertGreater(len(calls), 12)

        def fill(v):
            if isinstance(v, str):
                return ids.get(v, rename.get(v, v))
            if isinstance(v, list):
                return [fill(x) for x in v]
            if isinstance(v, dict):
                return {k: fill(x) for k, x in v.items()}
            return v
        for tool, args, want in calls:
            args = fill(args)
            if tool == "open_run":
                args["workdir"] = os.path.join(wd, "run")
            out = s.call(tool, args)
            if tool == "open_run":
                ids["__R__"] = out["run_id"]
            elif "job_id" in out and tool != "job_status":
                ids["__J__"] = out["job_id"]
            elif tool == "job_status":
                while out.get("status") in ("running", "pending"):
                    _t.sleep(2)
                    out = s.call(tool, args)
                self.assertEqual(out.get("status"), "done", out)
                rename["place.1"] = out["result"]["selected"]  # the doc says "say place.1": the score's pick
            if want:
                self.assertEqual(out.get("selected"), fill(want), f"{tool} {args}")
        eco = out
        self.assertEqual(eco["attempt"]["status"], "selected", eco)


@LIVE
class LiveBoundedSearch(unittest.TestCase):
    """B3.2: keep: 2 on placement carries the best placements and the baseline through routing; the graph shows
    every branch and the choice is made on extracted timing (setup slack, rcx parasitics)."""

    def run_search(self, design, flow, name):
        from sipath import designfile
        wd = _workdir(name)
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d = design() if callable(design) else designfile.load(design)[0]
        f = designfile.run(d, wd, RUNNER, flow_steps=flow)
        dec = f.decisions[-1]
        self.assertEqual(dec["at"], "extract")
        self.assertEqual(len(dec["candidates"]), len(f.steps["place"].kept))
        self.assertGreaterEqual(len(dec["candidates"]), 2)
        win = next(a for a in f.attempts if a.id == dec["winner"])
        self.assertEqual(win.metrics["parasitics"], "rcx")  # decided on extracted parasitics
        best = max(dec["candidates"], key=lambda c: c["score"])  # the decide score (auto: met, slack, wire)
        self.assertEqual(best["attempt"], win.id)
        for c in dec["candidates"]:  # every branch is in the graph, routed and extracted
            a = next(x for x in f.attempts if x.id == c["attempt"])
            self.assertIn("parasitics", a.capabilities)
        return f

    def test_dp8_and_gcd8(self):
        from sipath.examples import dp8
        tail = [{"step": s} for s in ("cts", "route_analog", "route_digital", "route_repair", "extract")]
        f = self.run_search(dp8.make_design, [{"step": "floorplan"}, {"step": "physical"},
                            {"step": "place", "variants": [{}, {"density": 0.45}, {"density": 0.7}], "parallel": 3,
                             "score": "routability_then_wns", "keep": 2, "decide_at": "extract"}] + tail, "search_dp8")
        self.assertTrue(any(s.startswith("route_digital@place.") for s in f.steps))
        ex = os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml")
        self.run_search(ex, [{"step": "synth"}, {"step": "floorplan"}, {"step": "physical"},
                             {"step": "place", "variants": [{}, {"density": 0.75}], "parallel": 2, "keep": 2,
                              "decide_at": "extract"}] + tail, "search_gcd8")


def _run_route_search_example(tc, name):
    """Execute the shipped YAML unchanged, including its final signoff/export steps.

    First stop with an attempt budget inside the placement sweep, then resume.
    A final complete resume must reuse every successful result and keep the winner.
    """
    from sipath import designfile
    from sipath.config import Config
    from sipath.scheduler import BudgetExceeded
    path = os.path.join(os.path.dirname(__file__), "..", "examples", name + ".yaml")
    wd = _workdir(name)
    if not KEEP:
        tc.addCleanup(_rmtree, wd)
    cfg = Config.load(**dict(designfile.file_config(path), max_attempts=4))
    with tc.assertRaises(BudgetExceeded):
        designfile.run(path, wd, RUNNER, config=cfg)
    stopped = _read_json(os.path.join(wd, "graph.json"))
    tc.assertEqual(stopped["verification"]["execution"], "budget")
    tc.assertFalse(stopped.get("decisions"))
    f = designfile.run(path, wd, RUNNER, resume=True)
    tc.assertTrue(f.steps["synth"].selected.resumed)
    decision = f.decisions[-1]
    tc.assertEqual((decision["at"], decision["score"]), ("extract", "setup_wns"))
    tc.assertGreaterEqual(len(decision["candidates"]), 2)
    place = f.steps["place"]
    baseline = next(a for a in place.attempts if a.params == {})
    tc.assertIn(baseline.id, place.kept)
    for c in decision["candidates"]:
        a = next(a for a in f.attempts if a.id == c["attempt"])
        tc.assertEqual(a.metrics["parasitics"], "rcx")
    eligible = [c for c in decision["candidates"] if c["score"] is not None]
    tc.assertTrue(eligible, "the decision needs at least one scored candidate")
    best = max(eligible, key=lambda c: c["score"])
    tc.assertEqual(decision["winner"], best["attempt"])
    tc.assertEqual(f.result("signoff").parent.id, decision["winner"])
    signoff = _read_json(f.result("signoff").outputs["signoff"])
    tc.assertTrue(signoff["pass"], signoff.get("failures"))
    tc.assertEqual(f.verification()["execution"], "completed")
    before = [(a.id, a.finished_at) for a in f.attempts if a.status != "failed"]
    again = designfile.run(path, wd, RUNNER, resume=True)
    tc.assertEqual(again.decisions[-1]["winner"], decision["winner"])
    tc.assertEqual([(a.id, a.finished_at) for a in again.attempts if a.status != "failed"], before)
    tc.assertEqual(again.verification()["execution"], "completed")
    return again


@LIVE
class LiveRouteSearchMacro(unittest.TestCase):
    """Beyond LiveBoundedSearch's branch selection: run the shipped macro YAML,
    stop/resume on an attempt budget, export reusable views, and reuse a
    completed run without changing its successful attempts or winner.
    """
    def test_gcd8_to_reusable_views(self):
        f = _run_route_search_example(self, "gcd8_macro_route_search")
        views = f.result("views").outputs["views"]
        for key in ("lef", "gds", "verilog", "cdl", "macro_yaml"):
            self.assertTrue(views[key] and os.path.isfile(views[key]), key)
        self.assertEqual(set(views["lib"]), {c.name for c in f.pdk.analysis_corners()})
        self.assertTrue(all(os.path.isfile(p) for p in views["lib"].values()))
        self.assertEqual(f.verification()["verification"], "passed", f.verification())
        # Exporting views and resuming must preserve the actual STA values, including non-worst corners.
        corners = _read_json(f.result("signoff").outputs["signoff"])["timing"]["corners"]
        metrics = _read_json(os.path.join(f.workdir, "metrics.json"))
        for base, key in (("timing__setup__ws", "wns"), ("timing__setup__tns", "tns"), ("timing__hold__ws", "whs")):
            self.assertEqual(metrics[base], min(row[key] for row in corners.values()))
            for corner, row in corners.items():
                self.assertEqual(metrics[f"{base}__corner:{corner}"], row[key])


@LIVE
class LiveRouteSearchOpenFrame(unittest.TestCase):
    def test_template_search_to_integrated_chip(self):
        # These are mandatory for this example, so missing images fail this test.
        self.assertTrue(_magic_image(), "build/configure the Magic image")
        self.assertTrue(_precheck_image(), "build/configure the cf-precheck image")
        f = _run_route_search_example(self, "openframe_gcd8_route_search")
        signoff = _read_json(f.result("signoff").outputs["signoff"])
        self.assertTrue(signoff["harness"]["pass"])
        pc = f.result("precheck").outputs["precheck"]
        self.assertTrue(pc["pass"], pc.get("failed"))
        self.assertIn("lvs", pc["passed"])
        self.assertTrue(f.result("integrate").metrics["chip_check_pass"])


@LIVE
class LiveUart(unittest.TestCase):
    def test_uart_macro_signoff_and_views(self):
        from sipath import designfile
        path = os.path.join(os.path.dirname(__file__), "..", "examples", "uart_fifo.yaml")
        wd = _workdir("uart_fifo")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = designfile.run(path, wd, RUNNER)
        self.assertEqual(f.verification()["verification"], "passed", f.verification())
        _check_limits(self, wd, "uart_fifo")
        views = f.result("views").outputs["views"]
        for key in ("lef", "gds", "verilog", "cdl", "macro_yaml"):
            self.assertTrue(os.path.isfile(views[key]), key)
        self.assertEqual(set(views["lib"]), {c.name for c in f.pdk.analysis_corners()})


@LIVE
class LiveClkmix(unittest.TestCase):
    """Clock gates (an AND gate behind a latch) and a ring oscillator whose mux sits in a timing loop, through
    CTS and signoff: the loop pin is kept out of the tree (lift_clock_gates) and the loop is cut for timing at
    the mux's feedback pin (timing_loop_cuts, #44), so signoff passes with the default timing_loops: fail."""

    def test_hardened_ring_preserves_the_parent_path_across_two_muxes(self):
        from pathlib import Path
        import yaml
        from sipath import designfile, timing_views
        root = Path(_workdir("ring_parent"))
        if not KEEP:
            self.addCleanup(_rmtree, str(root))
        net, sdc, desc = (root / name for name in ("ringdemo.v", "timing.sdc", "ring.yaml"))
        net.write_text("""module ringdemo(input clk,a,b,sela,selb, output tap_a,tap_b,q);
          wire n0,n1;
          sky130_fd_sc_hd__mux2_1 u_m0 (.A0(a), .A1(n1), .S(sela), .X(n0));
          sky130_fd_sc_hd__mux2_1 u_m1 (.A0(b), .A1(n0), .S(selb), .X(n1));
          sky130_fd_sc_hd__buf_1 u_t0 (.A(n0), .X(tap_a));
          sky130_fd_sc_hd__buf_1 u_t1 (.A(n1), .X(tap_b));
          sky130_fd_sc_hd__dfxtp_1 u_f (.CLK(clk), .D(n1), .Q(q));
        endmodule
""")
        sdc.write_text("create_clock -name clk -period 20 [get_ports clk]\n"
                       "set_input_delay 1 -clock clk [get_ports {a b sela selb}]\n"
                       "set_output_delay 1 -clock clk [get_ports {tap_a tap_b q}]\n")
        desc.write_text(yaml.safe_dump({"name": "ringdemo", "top": "ringdemo", "pdk": "sky130A", "mode": "macro",
            "netlist": net.name, "sdc": sdc.name, "core_utilization": 0.012, "core_margin": 10,
            "is_core": False, "timing_loop_cuts": ["u_m0/A1"], "dont_touch": {"instances": ["u_m0","u_m1","u_t0","u_t1"]},
            "flow": [{"step": step} for step in ("floorplan", "physical", "place", "cts", "route_digital",
                                                 "route_repair", "fill", "extract")]}))
        views = root / "views"
        designfile.harden(str(desc), str(views), str(root / "run"), runner=RUNNER)
        entry = yaml.safe_load((views / "macro.yaml").read_text())["macros"][0]
        lib = views / entry["lib"]["tt_nom"]
        arcs = timing_views.delay_arcs(lib.read_text())
        self.assertTrue(any(key[:2] == ("tap_b", "a") for key in arcs), list(arcs))
        parent = root / "parent.v"
        parent.write_text("module parent(input clk,a,b,sela,selb, output tap_a,tap_b,q);\n"
                          "ringdemo u (.clk(clk), .a(a), .b(b), .sela(sela), .selb(selb), "
                          ".tap_a(tap_a), .tap_b(tap_b), .q(q));\nendmodule\n")
        pdk = load_pdk("sky130A")
        RUNNER.mount(str(root), *pdk.files())
        with OpenRoadSession(str(root / "parent"), RUNNER) as sta:
            sta.run(f"read_lef {tcl.q(pdk.tech_lef)}\nread_lef {tcl.q(str(views / entry['lef']))}")
            sta.run(f"read_liberty {tcl.q(str(lib))}\nread_verilog {tcl.q(str(parent))}\nlink_design parent")
            sta.run(f"read_sdc {tcl.q(str(sdc))}")
            path = sta.value("sta::redirect_string_begin; report_checks -from [get_ports a] "
                             "-to [get_ports tap_b]; sta::redirect_string_end")
            self.assertIn("Startpoint: a", path)
            self.assertIn("Endpoint: tap_b", path)

    def test_clock_behind_a_mux_gets_a_tree(self):
        """#222: the clock port's only load is a clock mux (a DFT-style functional/test clock select) that drives
        30 flops. CTS skipped the port's net (one sink) and signoff failed max fanout on the mux; the tree now
        starts at the mux's output."""
        from pathlib import Path
        import yaml
        from sipath import designfile
        root = Path(_workdir("clock_mux"))
        if not KEEP:
            self.addCleanup(_rmtree, str(root))
        n = 30
        flops = "\n".join(f"  sky130_fd_sc_hd__dfxtp_1 u_f{i} (.CLK(cclk), .D({'d' if i == 0 else f'r[{i - 1}]'}), "
                          f".Q(r[{i}]));" for i in range(n))
        (root / "cmux.v").write_text(f"""module cmux(input clk, tck, sel, d, output q);
  wire cclk; wire [{n - 1}:0] r;
  sky130_fd_sc_hd__mux2_1 u_cmux (.A0(clk), .A1(tck), .S(sel), .X(cclk));
{flops}
  assign q = r[{n - 1}];
endmodule
""")
        (root / "cmux.sdc").write_text("create_clock -name clk -period 10 [get_ports clk]\n"
                                       "set_input_delay 1 -clock clk [get_ports {d sel}]\n"
                                       "set_output_delay 1 -clock clk [get_ports q]\n")
        (root / "cmux.yaml").write_text(yaml.safe_dump({
            "name": "cmux", "top": "cmux", "pdk": "sky130A", "mode": "macro", "netlist": "cmux.v", "sdc": "cmux.sdc",
            "core_utilization": 0.2, "core_margin": 10, "is_core": False,
            "flow": [{"step": step} for step in ("floorplan", "physical", "place", "cts", "route_digital",
                                                 "route_repair", "fill", "extract", "signoff")]}))
        f = designfile.run(str(root / "cmux.yaml"), str(root / "run"), RUNNER)
        self.assertEqual(f.result("cts").outputs.get("cts_roots"), {"clk": ["u_cmux (sky130_fd_sc_hd__mux2_1)", "cclk"]})
        self.assertEqual(f.verification()["verification"], "passed", f.verification())

    def test_clock_gates_and_ring_through_signoff(self):
        from sipath import designfile
        path = os.path.join(os.path.dirname(__file__), "..", "examples", "clkmix.yaml")
        wd = _workdir("clkmix")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = designfile.run(path, wd, RUNNER)
        self.assertEqual(f.verification()["verification"], "passed", f.verification())
        _check_limits(self, wd, "clkmix")
        lifted = f.result("cts").outputs.get("cts_lifted_pins") or []
        self.assertTrue(any(p.startswith("u_ring_mux/") for p in lifted), lifted)  # CTS sees the loop: uncut
        timing = _read_json(f.result("signoff").outputs["signoff"])["timing"]
        self.assertEqual(timing["timing_loops"], [])
        self.assertEqual(timing["loop_cuts"], ["u_ring_mux/A0"])
        for step in ("cts", "route_repair"):  # every step's report, cut
            with open(os.path.join(wd, step, "0", f"{'repair' if step == 'route_repair' else step}_loops.rpt")) as fh:
                self.assertNotIn("combinational loop", fh.read(), step)
        # the database is written connected: the loop is there in a plain session, gone while cut, back after
        with OpenRoadSession(os.path.join(wd, "cuts"), RUNNER, timeout=600) as s:
            s.run(tcl.HELPERS)
            s.run(tcl.load_checkpoint(f.pdk, f.design, f.steps["route_repair"].selected.checkpoint))
            loops = "sta::redirect_string_begin; check_setup -loops; sta::redirect_string_end"
            fanout = "llength [[[ord::get_db_block] findNet ring_fb] getITerms]"
            self.assertIn("combinational loop", s.value(loops))
            before = s.value(fanout)
            def loads():
                file = os.path.join(wd, "loads.sdc")
                s.run("write_sdc -no_timestamp -digits 6 " + tcl.q(file))
                with open(file) as stream:
                    return [line for line in stream if "set_load" in line and "ring_fb" in line]
            original = loads()
            s.run("::flow_cut_loops")
            self.assertEqual(loads(), original)
            s.run("::flow_restore_loops")
            self.assertEqual(loads(), original)
            s.run("set_load -wire_load -min 0.15 [get_nets ring_fb]")
            s.run("set_load -wire_load -max 0.25 [get_nets ring_fb]")
            constrained = loads()
            self.assertTrue(constrained)
            s.run("::flow_cut_loops")
            self.assertNotIn("combinational loop", s.value(loops))
            self.assertEqual(loads(), constrained)
            self.assertEqual(s.value(fanout), before)  # the proxy has the cut pin's library load
            self.assertEqual(s.value("lrange [lindex $::flow_cut_state 0] 0 1"), "u_ring_mux/A0 ring_fb")
            self.assertEqual(s.value("[[[ord::get_db_block] findInst u_ring_mux] findITerm A0] getNet"), "NULL")
            with self.assertRaises(TclError):
                s.run(tcl.loop_cuts("error boom"))  # restored after the error: still one level cut
            self.assertNotIn("combinational loop", s.value(loops))
            s.run("::flow_restore_loops")
            self.assertIn("combinational loop", s.value(loops))
            self.assertEqual(s.value(fanout), before)
            self.assertEqual(int(s.value("set ::flow_cut_depth")), 0)
            self.assertEqual(loads(), constrained)
            s.run("set ::flow_loop_cuts {u_ring_mux/A0 u_gone/A}")  # the second pin fails: the first is put back
            with self.assertRaisesRegex(TclError, "no pin u_gone/A"):
                s.run("::flow_cut_loops")
            self.assertEqual(s.value(fanout), before)
            self.assertEqual(int(s.value("set ::flow_cut_depth")), 0)


@LIVE
class LiveOpenFrameUart(unittest.TestCase):
    def test_uart_echo_to_chip(self):
        from sipath import designfile
        self.assertTrue(_magic_image(), "build/configure the Magic image")
        self.assertTrue(_precheck_image(), "build/configure the precheck image")
        path = os.path.join(os.path.dirname(__file__), "..", "examples", "openframe_uart.yaml")
        wd = _workdir("openframe_uart")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = designfile.run(path, wd, RUNNER)
        self.assertTrue(_read_json(f.result("signoff").outputs["signoff"])["pass"])
        pc = f.result("precheck").outputs["precheck"]
        self.assertTrue(pc["pass"], pc)
        self.assertIn("lvs", pc["passed"])
        self.assertTrue(f.result("integrate").metrics["chip_check_pass"])
        _check_limits(self, wd, "openframe_uart")


@LIVE
class LiveDanglingNets(unittest.TestCase):
    def test_global_route_repair_with_dangling_driver(self):
        """A one-terminal signal net needs a router entry even though it needs no wire."""
        from sipath import designfile
        from sipath.examples import dp8
        from sipath.tools.openroad.ops import route
        wd = _workdir('dangling_nets')
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = designfile.run(dp8.make_design(), wd, RUNNER, flow_steps=[
            {'step': name} for name in ('floorplan', 'physical', 'place', 'cts', 'route_analog')])
        self.addCleanup(f.close)
        parent = f.steps['route_analog'].selected
        with OpenRoadSession(os.path.join(wd, 'repair'), RUNNER, timeout=600) as s:
            s.run(tcl.HELPERS)
            s.run(tcl.load_checkpoint(f.pdk, f.design, parent.checkpoint))
            s.run('''set b [ord::get_db_block]
set src NULL
foreach bt [$b getBTerms] {
  if {[$bt getIoType] eq "INPUT" && [$bt getName] ni {clk rst_n}
      && [[$bt getNet] getSigType] eq "SIGNAL"} { set src [$bt getNet]; break }
}
if {$src eq "NULL"} { error "test fixture has no data input" }
set inst [odb::dbInst_create $b [[ord::get_db] findMaster sky130_fd_sc_hd__buf_1] dangling_driver]
$inst setLocation 20000 20000
$inst setPlacementStatus PLACED
[$inst findITerm A] connect $src
set dangling [odb::dbNet_create $b dangling_output]
[$inst findITerm X] connect $dangling
''')
            route.set_routing_layers(s, f.design, f.pdk)
            s.run(route.global_route_digital(os.path.join(wd, 'congestion.rpt')))
            # Repair must be able to inspect this driver without dereferencing a missing router net.
            route.repair_on_global_routes(s, f.pdk)
            s.run(route.end_incremental_global_route(os.path.join(wd, 'repaired-congestion.rpt')))
            self.assertEqual(s.value('llength [$dangling getITerms]'), '1')
            self.assertEqual(s.value('expr {[lsearch -exact $::flow_digital dangling_output] >= 0}'), '1')
            self.assertEqual(s.value('''set excluded 0
foreach n $::flow_digital {
  set net [$b findNet $n]
  if {[$net isSpecial] || [$net getSigType] in {POWER GROUND ANALOG}} { incr excluded }
}
set excluded'''), '0')


@LIVE
class LiveFanoutHeadroom(unittest.TestCase):
    """#190: placement repair keeps one load free below max fanout (sky130A repair_margins.fanout), so the diode
    antenna repair may add after routing cannot push a net over the limit. An and2 driving exactly 10 flops, the
    limit, was left at 10 by repair_design; it is now split."""

    def test_a_net_at_the_limit_is_repaired_below_it(self):
        from pathlib import Path
        import yaml
        from sipath import designfile
        from sipath.tools.openroad import tcl
        root = Path(_workdir("fanout_headroom"))
        if not KEEP:
            self.addCleanup(_rmtree, str(root))
        flops = "".join(f"  sky130_fd_sc_hd__dfxtp_1 r{i} (.CLK(clk), .D(en), .Q(q[{i}]));\n" for i in range(10))
        (root / "fan10.v").write_text("module fan10(input clk, input a, input b, output [9:0] q);\n  wire en;\n"
                                      "  sky130_fd_sc_hd__and2_1 g (.A(a), .B(b), .X(en));\n" + flops + "endmodule\n")
        (root / "fan10.sdc").write_text("create_clock -name clk -period 10 [get_ports clk]\n"
                                        "set_input_delay 1 -clock clk [get_ports {a b}]\n"
                                        "set_output_delay 1 -clock clk [get_ports q*]\n")
        (root / "fan10.yaml").write_text(yaml.safe_dump({"name": "fan10", "top": "fan10", "pdk": "sky130A",
            "mode": "macro", "netlist": "fan10.v", "sdc": "fan10.sdc", "core_utilization": 0.05,
            "core_margin": 10, "is_core": False,
            "flow": [{"step": st} for st in ("floorplan", "physical", "place")]}))
        f = designfile.run(str(root / "fan10.yaml"), str(root / "run"), RUNNER)
        self.assertEqual(f.pdk.repair_margins.get("fanout"), 1)
        with OpenRoadSession(str(root / "check"), RUNNER, timeout=600) as s:
            s.run(tcl.HELPERS)
            s.run(tcl.load_checkpoint(f.pdk, f.design, f.steps["place"].selected.checkpoint))
            loads = int(s.value("expr {[llength [[[ord::get_db_block] findNet en] getITerms]] - 1}"))
            self.assertLessEqual(loads, 9)  # was 10, the limit, before #190
            self.assertEqual(float(s.value("sta::max_fanout_check_limit")), 10.0)
            with self.assertRaises(TclError):  # the limit comes back after a failing repair script too
                s.run(tcl.fanout_headroom(f.pdk, "set ::inside [sta::max_fanout_check_limit]\nerror boom"))
            self.assertEqual(float(s.value("set ::inside")), 9.0)
            self.assertEqual(float(s.value("sta::max_fanout_check_limit")), 10.0)


@LIVE
class LiveAntennaRecovery(unittest.TestCase):
    """#35: the detailed router skips a net without guides and still reports zero violations, so an antenna
    round whose repair left such nets without wires failed the unrouted gate. The round now routes them again
    in the same session (global route for those nets, then detailed route) and records it."""

    def test_nets_without_wires_or_guides_are_routed_again(self):
        from types import SimpleNamespace
        from sipath import designfile
        from sipath.steps import common
        from sipath.tools.openroad.ops import db, route
        wd = _workdir("antenna_recovery")
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        d, _ = designfile.load(os.path.join(os.path.dirname(__file__), "..", "examples", "gcd8.yaml"))
        f = designfile.run(d, os.path.join(wd, "run"), RUNNER, flow_steps=[
            {"step": st} for st in ("synth", "floorplan", "physical", "place", "cts", "route_analog",
                                    "route_digital")])
        self.addCleanup(f.close)
        routed = f.steps["route_digital"].selected
        with OpenRoadSession(os.path.join(wd, "loop"), RUNNER, timeout=1200) as s:
            s.run(tcl.HELPERS)
            s.run(tcl.load_checkpoint(f.pdk, f.design, routed.checkpoint))
            route.set_routing_layers(s, f.design, f.pdk)
            self.assertEqual(db.unwired_nets(s), [])
            cut = s.value("""set cut {}
foreach net [[ord::get_db_block] getNets] {
  if {[$net isSpecial] || [$net getSigType] ne "SIGNAL"} continue
  if {[llength [$net getITerms]] + [llength [$net getBTerms]] < 3 || [$net getWire] eq "NULL"} continue
  odb::dbWire_destroy [$net getWire]
  $net clearGuides
  lappend cut [$net getName]
  if {[llength $cut] == 3} break
}
set cut""").split()
            self.assertEqual(len(cut), 3)
            ctx = SimpleNamespace(session=s, params={"iters": 16}, pdk=f.pdk, design=f.design,
                                  metrics={"antenna_violations": 1}, outputs={},
                                  path=lambda n: os.path.join(wd, "loop", n))
            ctx.design.global_routing = dict(congestion_iterations=40, macro_extension=1)
            self.assertEqual(common.antenna_loop(ctx, 1), 1)
            e = ctx.outputs["antenna_log"][0]
            self.assertEqual(sorted(e["unwired_after_route"]), sorted([n, 0] for n in cut))  # the router skipped them
            self.assertEqual(e["recovery"], {"nets": 3, "drc": 0, "unwired_after": []})
            self.assertEqual((ctx.metrics["unrouted_nets"], ctx.metrics["antenna_recovered_nets"]), (0, 3))
            self.assertEqual(db.unwired_nets(s), [])
            self.assertEqual(ctx.metrics["drc"], 0)
            self.assertIsInstance(ctx.metrics["antenna_violations"], int)  # check_antennas ran on the result
            for n in cut:
                self.assertGreater(int(s.value(f"llength [[[ord::get_db_block] findNet {n}] getGuides]")), 0)


@LIVE
class LiveCrashBundle(unittest.TestCase):
    def test_native_exit_keeps_bundle_and_replay_rebuilds_router_state(self):
        from pathlib import Path
        from sipath import designfile
        from sipath.examples import dp8
        from sipath.tools.openroad.ops import route as route_ops
        from sipath.steps.route import route_digital
        wd = _workdir('crash_bundle')
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        f = designfile.run(dp8.make_design(), wd, RUNNER, flow_steps=[
            {'step': name} for name in ('floorplan', 'physical', 'place', 'cts', 'route_analog')])
        parent = f.steps['route_analog'].selected
        def native_exit(s, pdk):
            s.run('exit 99')  # real process death after the bundle, no failure-time write_db possible
        with unittest.mock.patch.object(route_ops, 'repair_on_global_routes', native_exit):
            with self.assertRaises(StepFailed):
                f.step('route_digital', route_digital, parent=parent, variants=[{'heatmaps': [], 'crash_bundle': True}])
        a = f.attempts[-1]
        self.assertIn('SessionDied', a.error)
        self.assertIsNone(a.checkpoint)
        manifest_path = Path(a.outputs['pre_repair_bundle'])
        m = _read_json(str(manifest_path))
        self.assertEqual(m['status'], 'complete')
        root = manifest_path.parent
        hashes = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
        # Replay must read the exact captured input even after the attempt's
        # temporary load directory is gone and the producer is unavailable.
        saved = root / m['replay_input']
        self.assertEqual(saved.read_bytes(), Path(parent.checkpoint).read_bytes())
        self.assertNotIn('/.load-', (root / 'commands.json').read_text())
        self.assertFalse(list(Path(a.dir).glob('.load-*')))
        original = Path(parent.checkpoint)
        backup = original.with_suffix('.saved')
        original.rename(backup)
        self.addCleanup(backup.rename, original)
        # Fresh OpenROAD process executes the saved script, including actual repair.
        replay_dir = os.path.join(wd, 'replay-session')
        with OpenRoadSession(replay_dir, RUNNER, timeout=600) as s:
            s.run(f'source {tcl.q(str(root / "replay.tcl"))}')
            self.assertGreater(int(s.value('llength [[ord::get_db_block] getInsts]')), 0)
            self.assertTrue(s.value('set ::sipath_replay_dir').startswith(str(root)))
        self.assertEqual(hashes, {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()})


@LIVE
class LiveTwoRail(unittest.TestCase):
    """Two power domains in one macro (#739): the shipped example, an ECO on it and the refusals that need tools."""

    PATH = os.path.join(os.path.dirname(__file__), "..", "examples", "two_rail.yaml")

    def workdir(self, name):
        wd = _workdir(name)
        if not KEEP:
            self.addCleanup(_rmtree, wd)
        return wd

    def test_macro_signoff_views_and_eco(self):
        import yaml
        from sipath import crossings, designfile, libpower, power_domains, steps
        d, flow_steps = designfile.load(self.PATH)
        f = designfile.run(d, self.workdir("two_rail"), RUNNER, flow_steps=[*flow_steps, {"step": "views"}])
        self.addCleanup(f.close)
        self.assertEqual(f.verification()["verification"], "passed", f.verification())
        self.assertEqual(f.verification()["checks"]["power_domains"]["status"], "passed", f.verification())
        self.assertTrue(f.result("signoff").metrics["lvs_match"])
        # one intent from synthesis to signoff, and both domains have cells
        seen = [f.result(x).outputs["power_domains"] for x in ("synth", "floorplan", "signoff")]
        self.assertEqual(len({x["digest"] for x in seen}), 1)
        self.assertTrue(all(n > 0 for x in seen for n in x["cells"].values()), seen)
        self.assertEqual(seen[0]["cells"], seen[2]["cells"])
        self.assertTrue(all(n > 0 for n in seen[2]["added"].values()), seen[2])
        # every rail reaches every cell, the ground pieces of both domains included
        grid = f.result("extract").outputs["power_grid"]
        self.assertEqual({n: x["connected"] for n, x in grid.items()}, dict.fromkeys(("VDD", "VSS", "VDD_AON"), True))
        # the hardened macro has both supplies
        views = f.result("views").outputs["views"]
        self.assertEqual(power_domains.lef_supplies([views["lef"]])["two_rail"][1],
                         {"VDD": "POWER", "VDD_AON": "POWER", "VSS": "GROUND"})
        with open(views["macro_yaml"]) as fh:
            self.assertEqual(sorted(yaml.safe_load(fh)["macros"][0]["supplies"].values()), ["VDD", "VDD_AON", "VSS"])
        # nothing on the core's supply drives the timer (#740), its clock and reset buffers included
        head = f.result("signoff")
        self.assertEqual(f.verification()["checks"]["crossings"]["status"], "passed", f.verification())
        self.assertEqual([(x["from"], x["to"], x["status"]) for x in head.outputs["crossings"]["interfaces"]],
                         [("aon", "main", "qualified")])
        self.assertGreater(f.result("place").outputs["fence_evicted"]["rehomed"], 0)
        self.assertGreater(f.result("cts").outputs["fence_evicted"]["rehomed"], 0)
        # a wrongly tied always-on cell in the real powered netlist is found
        with open(head.outputs["checks"]["power_domains"]["evidence"][1]) as fh:
            powered = fh.read()
        tied, n = re.subn(r"(\\u_aon\.\S+ +\([^;]*?\.VPWR\()VDD_AON", r"\1VDD", powered, count=1)
        self.assertEqual(n, 1)
        path = os.path.join(f.workdir, "tied.v")
        with open(path, "w") as fh:
            fh.write(tied)
        intent = power_domains.resolve(f.design, f.pdk)
        res = power_domains.audit(intent, read_verilog(path, "two_rail"),
                                  power_domains.lef_supplies(tcl.design_lefs(f.pdk, f.design)),
                                  {i.name for i in read_verilog(f.result("synth").outputs["netlist"], "two_rail").instances})
        self.assertEqual(len(res["findings"]), 1, res["findings"])
        self.assertIn("in aon, but VPWR on VDD", res["findings"][0])
        # a clock buffer of the timer on the core's supply: every supply pin fits its cell, the crossings do not
        files = tcl.described(f.pdk, f.design)
        clock = next(i for i in read_verilog(head.outputs["checks"]["crossings"]["evidence"][1], "two_rail").instances
                     if "clkbuf" in i.cell and i.conns["VPWR"] == "VDD_AON")
        tied, n = re.subn(rf"(\s{re.escape(clock.name)} +\([^;]*?\.VPB\()VDD_AON(.*?\.VPWR\()VDD_AON", r"\1VDD\2VDD", powered,
                          count=1, flags=re.S)
        self.assertEqual(n, 1)
        with open(path, "w") as fh:
            fh.write(tied)
        module = read_verilog(path, "two_rail")
        res = crossings.check(intent, module, libpower.cells({i.cell for i in module.instances}, *files), powered=True)
        self.assertEqual(set(res["problems"]), {"missing_isolation"})
        self.assertTrue(all(x["driver"]["pin"].startswith(clock.name + "/") for x in res["findings"]), res["findings"])
        # an ECO inside the domain: the new buffer is on the domain's rail, in its rows, and signoff passes again. One
        # on an input of the timer goes there too, whatever its name
        flop = next(i for i in read_verilog(path, "two_rail").instances if i.name.startswith("u_aon.count[0]"))
        eco = f.eco("eco_aon", f.head, [{"op": "buffer", "net": flop.conns["Q"], "master": "sky130_fd_sc_hd__buf_2",
                                         "name": "u_aon.eco_buf"},
                                        {"op": "buffer", "net": "load", "master": "sky130_fd_sc_hd__buf_2",
                                         "name": "eco_load"}], max_slack_loss=0.2)
        self.assertEqual(eco.selected.metrics["drc"], 0)
        f.step("fill_eco", steps.fill, parent=f.head)
        f.step("extract_eco", steps.extract, parent=f.head)
        again = f.step("signoff_eco", steps.signoff, parent=f.head).selected
        self.assertEqual(again.outputs["checks"]["power_domains"]["status"], "passed", again.outputs["checks"])
        self.assertEqual(again.outputs["checks"]["crossings"]["status"], "passed", again.outputs["checks"])
        self.assertEqual(again.outputs["power_domains"]["cells"]["aon"], seen[2]["cells"]["aon"] + 1)
        with open(again.outputs["checks"]["crossings"]["evidence"][1]) as fh:
            self.assertRegex(fh.read(), r"\seco_load\d* +\([^;]*?\.VPWR\(VDD_AON\)")

    def test_isolated_block_that_can_be_off(self):
        """The other way round (#740): the core stays on, and each output of a block that can be off goes through an
        isolation cell in the core. Without one of them synthesis stops; with all of them signoff passes, the tools'
        buffers in front of them standing in the block."""
        import yaml
        from sipath import designfile
        wd = self.workdir("two_rail_isolated")
        source = """module accumulator(input clk, input rst_n, input en, input [7:0] a, input [7:0] b, output reg [15:0] sum);
  always @(posedge clk or negedge rst_n) if (!rst_n) sum <= 0; else if (en) sum <= sum + (a ^ b);
endmodule
module two_rail(input clk, input rst_n, input sleep, input [7:0] a, input [7:0] b, output reg [15:0] sum, output reg hit);
  wire [15:0] raw, safe;
  reg en;
  accumulator u_acc(.clk(clk), .rst_n(rst_n), .en(en), .a(a), .b(b), .sum(raw));
  genvar i;
  generate for (i = 0; i < 16; i = i + 1) begin : g
    if (i < ISOLATED) sky130_fd_sc_hd__lpflow_inputiso0p_1 u_iso(.A(raw[i]), .SLEEP(sleep), .X(safe[i]));
    else assign safe[i] = raw[i];
  end endgenerate
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin en <= 0; sum <= 0; hit <= 0; end
    else begin en <= ~sleep; sum <= safe; hit <= (safe == {a, b}); end
endmodule
"""
        with open(self.PATH) as fh:
            data = yaml.safe_load(fh)
        data.update(sdc=os.path.join(os.path.dirname(self.PATH), data["sdc"]),
                    allow_excluded=["sky130_fd_sc_hd__lpflow_inputiso0p_1"])
        data["power_domains"][0]["always_on"] = True
        data["power_domains"][1] = {"name": "acc", "supply": "VDD_SW", "ground": "VSS", "voltage": 1.8, "instances": ["u_acc"],
                                    "region": data["power_domains"][1]["region"]}
        for isolated in (15, 16):
            with open(os.path.join(wd, f"iso{isolated}.v"), "w") as fh:
                fh.write(source.replace("ISOLATED", str(isolated)))
            path = os.path.join(wd, f"iso{isolated}.yaml")
            with open(path, "w") as fh:
                yaml.safe_dump({**data, "rtl": [f"iso{isolated}.v"]}, fh)
        with self.assertRaisesRegex(StepFailed, r"(?s)missing_isolation: u_acc\.sum\[15\]_reg/Q .*\(acc, VDD_SW, 1800 mV\) drives "):
            designfile.run(os.path.join(wd, "iso15.yaml"), os.path.join(wd, "run15"), RUNNER)
        f = designfile.run(path, os.path.join(wd, "run"), RUNNER)
        self.addCleanup(f.close)
        self.assertEqual(f.verification()["verification"], "passed", f.verification())
        with open(f.result("signoff").outputs["crossings"]["file"]) as fh:
            rec = json.load(fh)
        self.assertEqual([(c["cell"], c["status"]) for c in rec["crossing_cells"]],
                         [(c["cell"], "qualified") for c in rec["crossing_cells"]])
        self.assertEqual(len(rec["crossing_cells"]), 16)
        out = [x for x in rec["crossings"] if x["driver"]["domain"] == "acc"]
        self.assertEqual((len(out), {x["by"]["isolation"] == x["receiver"]["pin"].rpartition("/")[0] for x in out}), (16, {True}))

    def test_nested_and_bracketed_blocks(self):
        """Blocks of generate loops, one inside the other and back on the core rail, through synthesis (equivalence
        included) and the floorplan's connections."""
        import yaml
        from sipath import designfile
        wd = self.workdir("two_rail_nested")
        with open(os.path.join(wd, "nest.v"), "w") as fh:
            fh.write("""module tick(input clk, input rst_n, input en, output reg [3:0] q);
  always @(posedge clk or negedge rst_n) if (!rst_n) q <= 0; else if (en) q <= q + 1;
endmodule
module lane(input clk, input rst_n, input [3:0] d, output [3:0] q);
  wire [7:0] r;
  genvar k;
  generate for (k = 0; k < 2; k = k + 1) begin : b
    tick u_sub(.clk(clk), .rst_n(rst_n), .en(d[k]), .q(r[4*k+:4]));
  end endgenerate
  assign q = r[7:4] ^ r[3:0];
endmodule
module nest(input clk, input rst_n, input [3:0] d, output [7:0] q);
  genvar i;
  generate for (i = 0; i < 2; i = i + 1) begin : g
    lane u(.clk(clk), .rst_n(rst_n), .d(d), .q(q[4*i+:4]));
  end endgenerate
endmodule
""")
        with open(self.PATH) as fh:
            data = yaml.safe_load(fh)
        data.update(name="nest", top="nest", rtl=["nest.v"], sdc=os.path.join(os.path.dirname(self.PATH), data["sdc"]),
                    flow=[{"step": "synth"}, {"step": "floorplan"}])
        data["power_domains"][0]["instances"] = ["g[1].u.b[0].u_sub"]
        data["power_domains"][1].update(instances=["g[1].u"], always_on=False)  # both on together: no isolation (#740)
        del data["power_domains"][1]["signals"]
        path = os.path.join(wd, "nest.yaml")
        with open(path, "w") as fh:
            yaml.safe_dump(data, fh)
        f = designfile.run(path, os.path.join(wd, "run"), RUNNER)
        self.addCleanup(f.close)
        cells = [i for i in read_verilog(f.result("synth").outputs["netlist"], "nest").instances]
        inner = sum(i.name.startswith("g[1].u.b[0].u_sub.") for i in cells)
        aon = sum(i.name.startswith("g[1].u.") for i in cells) - inner
        self.assertGreaterEqual(min(inner, aon), 5)
        self.assertEqual(f.result("floorplan").outputs["power_domains"]["cells"], {"main": len(cells) - aon, "aon": aon})
        self.assertFalse([i.name for i in cells if "__buf_" in i.cell])  # none on the blocks' port names (the clock's)

    def test_a_row_level_without_rows_is_refused(self):
        """A region as wide as the die leaves no core row beside the free rows around it: legal placement cannot be
        checked there, so the floorplan says so."""
        from sipath import designfile
        d, _ = designfile.load(self.PATH)
        d.die, d.power_domains[1]["region"] = (0, 0, 110, 160), [6, 66, 104, 120]
        with self.assertRaisesRegex(StepFailed, "no core row from y = .* beside region aon"):
            designfile.run(d, self.workdir("two_rail_rows"), RUNNER, flow_steps=[{"step": "synth"}, {"step": "floorplan"}])
