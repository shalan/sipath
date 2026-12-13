"""sift_replay: every pattern through the routed gate-level netlist, shifted in and out of the real chains.

One testbench (Verilator with two-state cell models from Liberty for every
pattern, Icarus Verilog with the PDK's functional cell models for a sample)
loads pattern p through the scan-in ports while unloading pattern
p-1's captured response, applies the primary inputs, compares the primary
outputs, and pulses the clock once with scan enable low. Patterns are split
over several simulator processes. Chains are traced again on the final
netlist, so buffers or inverters added after stitching are accounted for.
"""
from __future__ import annotations

import concurrent.futures as cf
import glob
import json
import logging
import os
import re
import time

from sipath import registry
from sipath.params import Param
from sipath.tools.run import run_tool

from sipath.report import to_html

from . import access, config, db as sdb, patterns, report, simmodels
from .atpg import final_netlist
from .netgraph import Graph
from .steps import library, liberty_files, trace_all

RESULT = re.compile(r"SIFT_RESULT patterns=(\d+) failed=(\d+) mismatches=(\d+)")
FAIL = re.compile(r"SIFT_FAIL (.*)")


def cell_models(ctx) -> list[str]:
    """The standard cells' functional Verilog: <lib>/../verilog/*.v next to the Liberty (open_pdks layout)."""
    std = liberty_files(ctx)[0]
    vdir = os.path.join(os.path.dirname(os.path.dirname(std)), "verilog")
    files = sorted(f for f in glob.glob(os.path.join(vdir, "*.v")) if "blackbox" not in os.path.basename(f))
    prim = [f for f in files if os.path.basename(f) == "primitives.v"]
    rest = [f for f in files if f not in prim]
    if not rest:
        raise RuntimeError(f"no cell models found in {vdir}")
    from sipath.tools.run import mount
    mount(ctx, vdir, error=RuntimeError)  # the PDK's models are not among the files sipath mounts itself
    return prim + rest


def _write_mem(path: str, words: list[str]):
    with open(path, "w") as fh:
        fh.write("\n".join(words) + "\n")


def _write_data(d: str, files: dict[str, str]):
    os.makedirs(d, exist_ok=True)
    for name, text in files.items():
        with open(os.path.join(d, f"{name}.mem"), "w") as fh:
            fh.write(text)


def _chunks(n: int, jobs: int) -> list[tuple[int, int]]:
    """(first pattern, count) for ``jobs`` simulator processes over the first ``n`` patterns."""
    jobs = max(1, min(jobs, n))
    return [(k * n // jobs, (k + 1) * n // jobs - k * n // jobs) for k in range(jobs)]


def _simulate(ctx, cmd: list[str], data: str, chunks: list[tuple[int, int]], tag: str) -> dict:
    """One simulator process per chunk of patterns, in parallel; the summed SIFT_RESULT lines."""
    def log_of(k):
        return ctx.path(f"{tag}_{k}.log")

    def one(arg):
        k, (start, count) = arg
        return run_tool(ctx, [*cmd, f"+dir={data}", f"+start={start}", f"+np={count}"], log_of(k))

    t = time.time()
    with cf.ThreadPoolExecutor(len(chunks)) as ex:
        logs = list(ex.map(one, enumerate(chunks)))
    out = {"replayed": 0, "failed": 0, "mismatches": 0, "jobs": len(chunks), "first_failures": []}
    for k, log in enumerate(logs):
        r = RESULT.search(log)
        if not r:
            raise RuntimeError(f"sift_replay: no result from the simulator ({log_of(k)})")
        out["replayed"] += int(r.group(1))
        out["failed"] += int(r.group(2))
        out["mismatches"] += int(r.group(3))
        out["first_failures"] += FAIL.findall(log)[:10]
    out["first_failures"] = out["first_failures"][:20]
    out["sim_s"] = round(time.time() - t, 1)
    return out


def _icarus(ctx, tb: str, net: str, tag: str = "") -> list[str]:
    vvp = ctx.path(f"sift{tag}_tb.vvp")
    run_tool(ctx, ["iverilog", "-g2012", "-DFUNCTIONAL", "-DUNIT_DELAY=#1", "-o", vvp, "-s", "sift_tb", tb, net,
                   *cell_models(ctx)], ctx.path(f"iverilog{tag}.log"))
    return ["vvp", "-n", vvp]


def _jtag_selftest(ctx, db_: dict, g: Graph, net: str, top: str, period: float) -> dict:
    """The boundary scan through the JTAG pins alone (sipath_sift.jtag.testbench) on the final netlist with the
    PDK's cell models (Icarus): IDCODE, the instruction capture, BYPASS, SAMPLE, PRELOAD, EXTEST, INTEST."""
    from sipath.netlist import Port
    from . import jtag
    j = db_["jtag"]
    ports = [Port(**p) for p in j["ports"]]
    holds = {c: 0 for c in db_["constraints"].get("clocks") or []}
    pt = db_["ports"]
    holds.update({p: 0 for p in [pt["se"], *pt["si"], *([pt["tm"]] if pt.get("tm") else [])]})
    known = set(g.drivers) | set(g.loads)
    tb = ctx.path("sift_jtag_tb.v")
    with open(tb, "w") as fh:
        fh.write(jtag.testbench(top, ports, j["cells"], j["pins"], j["idcode"], holds, period,
                                probe=lambda b: g.net("sift_c_" + b) in known))
    vvp = ctx.path("sift_jtag_tb.vvp")
    run_tool(ctx, ["iverilog", "-g2012", "-DFUNCTIONAL", "-DUNIT_DELAY=#1", "-o", vvp, "-s", "sift_jtag_tb", tb, net,
                   *cell_models(ctx)], ctx.path("sift_jtag_iverilog.log"))
    log = run_tool(ctx, ["vvp", "-n", vvp], ctx.path("sift_jtag_sim.log"))
    m = re.search(r"SIFT_JTAG_RESULT checks=(\d+) failed=(\d+)", log)
    return {"checks": int(m.group(1)) if m else 0, "failed": int(m.group(2)) if m else 0,
            "fails": re.findall(r"SIFT_JTAG_FAIL (.*)", log)[:10], "testbench": tb, "cells": len(j["cells"])}


def _jtag_scan(ctx, db_: dict, mdl, g: Graph, net: str, top: str, out_dir: str, sample: int, tag: str = "") -> dict:
    """The patterns through the TAP's SCAN instruction: the SVF (every pattern, ``patterns/<top>.svf``) and a
    replay of its first ``sample`` patterns on the final netlist with the PDK's models (Icarus). Transition
    patterns (``mdl.kind``, clock controls): SCAN_AS, the functional clocks running free, Run-Test/Idle cycles
    for the pulses, outputs not compared; files ``<top>_transition.svf`` and ``sift_jtag_scan<tag>_*``."""
    from sipath.netlist import Port
    from . import jtag
    j = db_["jtag"]
    ports = [Port(**p) for p in j["ports"]]
    cells = j["cells"]
    has = {c["bit"] for c in cells}
    # inputs no cell sees (a frame's unused pads, its loopback constants wired to pad controls) capture nothing
    loose = [b for b in mdl.pi if b not in has and any(ld.inst for ld in g.loads.get(g.net(b), []))]
    if loose:
        return {"replayed": 0, "failed": 0, "reason": f"inputs without a boundary cell take part in capture: "
                f"{loose[:5]} (the SVF cannot set them)"}
    tdf = getattr(mdl, "kind", "") == "transition"
    streams = jtag.scan_streams(mdl, cells, ports, outputs=not tdf)
    tck = float(config.settings(ctx.design)["tap"]["tck_period"])
    ir, idle, fast = jtag.SCAN_IR, 0, {}
    if tdf:
        ir = jtag.SCAN_AS_IR
        fast = {d["clock"]: mdl.fast_period for d in db_["occ"]["domains"]}
        idle = jtag.at_speed_idle(tck, mdl.fast_period, int(db_["occ"]["settle"]))
    svf_path = os.path.join(out_dir, f"{top}{'_transition' if tdf else ''}.svf")
    with open(svf_path, "w") as fh:
        fh.write(jtag.svf(top, streams, tck, ir=ir, idle=idle, clocks=fast))
    holds = {c: 0 for c in db_["constraints"].get("clocks") or []}
    pt = db_["ports"]
    holds.update({p: 0 for p in [pt["se"], *pt["si"], *([pt["tm"]] if pt.get("tm") else [])]})
    for p, v in (db_["constraints"].get("hold") or {}).items():
        if p not in holds and p not in j["pins"].values():
            holds[p] = v
    known = {p.name for p in ports} | set(j["pins"].values())
    extra = [] if access.virtual(db_) else [Port(name=x, direction="input") for x in [pt["se"], *pt["si"], *([pt["tm"]] if pt.get("tm") else [])]
             if x not in known] + [Port(name=x, direction="output") for x in pt["so"] if x not in known]
    n = min(sample, len(mdl.patterns)) if sample else len(mdl.patterns)
    tb = ctx.path(f"sift_jtag_scan{tag}_tb.v")
    with open(tb, "w") as fh:
        fh.write(jtag.scan_testbench(top, ports, j["pins"], streams, holds, tck, 0, n, extra, ir=ir, idle=idle,
                                     clocks=fast))
    vvp = ctx.path(f"sift_jtag_scan{tag}_tb.vvp")
    t0 = time.time()
    run_tool(ctx, ["iverilog", "-g2012", "-DFUNCTIONAL", "-DUNIT_DELAY=#1", "-o", vvp, "-s", "sift_jtag_scan_tb", tb,
                   net, *cell_models(ctx)], ctx.path(f"sift_jtag_scan{tag}_iverilog.log"))
    log = run_tool(ctx, ["vvp", "-n", vvp], ctx.path(f"sift_jtag_scan{tag}_sim.log"))
    m = re.search(r"SIFT_SCAN_RESULT patterns=(\d+) failed=(\d+) mismatches=(\d+)", log)
    T = streams["length"]
    cycles = (len(mdl.patterns) + 1) * (T + 5 + idle) + 20  # each SDR: Idle to Shift-DR, T shifts, back to Idle
    return {"replayed": int(m.group(1)) if m else 0, "failed": int(m.group(2)) if m else 0,
            "mismatches": int(m.group(3)) if m else 0, "of": len(mdl.patterns), "length": T, "svf": svf_path,
            "instruction": "SCAN_AS" if tdf else "SCAN", "idle": idle, **({"fast_clocks": fast} if fast else {}),
            "testbench": tb, "cycles": cycles, "time_ms": round(cycles * tck * 1e-6, 3),
            "fails": re.findall(r"SIFT_SCAN_FAIL (.*)", log)[:10], "sim_s": round(time.time() - t0, 1)}


def _occ_pulse(ctx, db_: dict, g: Graph, net: str, top: str, slow_ns: float) -> dict:
    """The clock control's pulse test (sipath_sift.occ.pulse_testbench) on the final netlist with the PDK's cell
    models (Icarus), at the at-speed period."""
    from . import occ as occ_
    from .atpg import at_speed_period
    rec = db_["occ"]
    t = (db_.get("atpg") or {}).get("transition") or {}
    fast = t.get("period_ns") or at_speed_period(ctx, config.settings(ctx.design), [d["clock"] for d in rec["domains"]])
    pt = db_["ports"]
    holds = {p: v for p, v in (db_["constraints"].get("hold") or {}).items()}
    tb = ctx.path("sift_occ_tb.v")
    with open(tb, "w") as fh:
        fh.write(occ_.pulse_testbench(top, g.mod.ports, rec, pt["tm"], pt["se"], holds, float(fast), slow_ns))
    vvp = ctx.path("sift_occ_tb.vvp")
    run_tool(ctx, ["iverilog", "-g2012", "-DFUNCTIONAL", "-DUNIT_DELAY=#1", "-o", vvp, "-s", "sift_occ_tb", tb, net,
                   *cell_models(ctx)], ctx.path("sift_occ_iverilog.log"))
    log = run_tool(ctx, ["vvp", "-n", vvp], ctx.path("sift_occ_sim.log"))
    m = re.search(r"SIFT_OCC_RESULT checks=(\d+) failed=(\d+)", log)
    return {"checks": int(m.group(1)) if m else 0, "failed": int(m.group(2)) if m else 0,
            "fails": re.findall(r"SIFT_OCC_FAIL (.*)", log)[:10], "testbench": tb, "fast_period_ns": float(fast),
            "narrowest_ns": {c: float(w) for c, w in re.findall(r"SIFT_OCC_WIDTH (\S+) ([\d.]+)", log)},
            "domains": [d["clock"] for d in rec["domains"]], "cells": rec.get("cells")}


def _verilator(ctx, tb: str, net: str, g: Graph, jobs: int, tag: str = "") -> list[str]:
    models = ctx.path("sift_models.v")
    with open(models, "w") as fh:
        fh.write(simmodels.models(g))
    mdir = ctx.path(f"verilator{tag}")
    # -fno-life*: Verilator 5.032 drops counter updates made before a delay in a timed initial block
    run_tool(ctx, ["verilator", "--binary", "--timing", "-O3", "-fno-life", "-fno-life-post", "-j", str(jobs), "-Wno-fatal", "-Wno-lint",
                   "-Wno-style", "-Wno-MULTITOP", "--top-module", "sift_tb", "--Mdir", mdir, "-o", "sift_tb", tb, net,
                   models], ctx.path(f"verilator{tag}.log"))
    return [os.path.join(mdir, "sift_tb")]


def _transition(ctx, db_: dict, g: Graph, net: str, chains, period: float, sim: str, jobs: int, sample: int,
                isample: int, out_dir: str) -> dict | None:
    """The launch-on-capture patterns (patterns_tdf.json) written as their own STIL, testbench and data under
    ``patterns/transition``, and replayed like the stuck-at ones."""
    t = (db_.get("atpg") or {}).get("transition") or {}
    path = t.get("patterns_file")
    if not path or not os.path.isfile(path):
        return None
    with open(path) as fh:
        pat = json.load(fh)
    top = ctx.design.top
    mdl = patterns.model(g, db_, pat, chains, period)
    d = os.path.join(out_dir, "transition")
    data = os.path.join(d, "data")
    _write_data(data, patterns.mem_files(mdl))
    tb = os.path.join(d, "sift_tb.v")
    with open(tb, "w") as fh:
        fh.write(patterns.testbench(mdl, g))
    stil_path = os.path.join(d, f"{top}_transition.stil")
    with open(stil_path, "w") as fh:
        fh.write(patterns.stil(mdl))
    total = len(mdl.patterns)
    res = {"of": total, "simulator": sim, "stil": stil_path, "testbench": tb, "data": data,
           "fast_period_ns": mdl.fast_period, "volume": report.volume(mdl), "model": mdl}
    if not total:
        res.update(replayed=0, failed=0, mismatches=0, first_failures=[])
        return res
    n = min(sample, total) if sample else total
    t0 = time.time()
    if sim == "verilator":
        try:
            cmd = _verilator(ctx, tb, net, g, jobs, "_tdf")
        except simmodels.Unsupported as e:
            res["fallback"] = f"icarus: {e}"
            sim = res["simulator"] = "icarus"
    if sim == "icarus":
        cmd = _icarus(ctx, tb, net, "_tdf")
    res["compile_s"] = round(time.time() - t0, 1)
    res.update(_simulate(ctx, cmd, data, _chunks(n, jobs), "replay_tdf"))
    if sim == "verilator" and isample:
        t1 = time.time()
        ic = _simulate(ctx, _icarus(ctx, tb, net, "_tdf"), data, _chunks(min(isample, n), jobs), "icarus_tdf")
        ic["compile_s"] = round(time.time() - t1 - ic["sim_s"], 1)
        res["icarus_sample"] = ic
    return res


def _report(ctx, db_: dict, res: dict, mdl, files: dict) -> dict:
    """sift_report.md / .html next to the replay, and the DFT verdict line."""
    signoff = None
    try:
        sp = ctx.ancestor_output("signoff")
    except KeyError:
        sp = None
    if sp and os.path.isfile(sp):
        with open(sp) as fh:
            signoff = json.load(fh)
    log = ""
    atpg = db_.get("atpg") or {}
    if atpg.get("file"):
        lp = os.path.join(os.path.dirname(atpg["file"]), "quaigh_atpg.log")
        if os.path.isfile(lp):
            with open(lp, errors="replace") as fh:
                log = fh.read()
    vol = report.volume(mdl)
    a = config.settings(ctx.design)["atpg"]
    v = report.verdict(db_, signoff, res, a.get("min_coverage"), log, vol, a.get("transition_min_coverage"))
    md = report.markdown(ctx.design.top, v, db_, signoff, vol, files, res)
    mpath, hpath = ctx.path("sift_report.md"), ctx.path("sift_report.html")
    with open(mpath, "w") as fh:
        fh.write(md)
    with open(hpath, "w") as fh:
        fh.write(to_html(md, f"SiFT report: {ctx.design.top}"))
    ln = report.line(v)
    logging.getLogger("sipath").log(logging.INFO if v["verdict"] == "passed" else logging.WARNING,
                                    "%s: %s (%s)", ctx.design.top, ln, mpath)
    ctx.metrics.update(sift_dft_pass=v["verdict"] == "passed", sift_test_cycles=vol["cycles"],
                       sift_test_time_ms=vol["time_ms"], sift_data_bits=vol["data_bits"])
    return {"md": mpath, "html": hpath, "line": ln, "verdict": v}


@registry.step("sift_replay", tool=True, score="sift_done", requires={"test_patterns"}, params=[
    Param("jobs", "int", None, "simulator processes (default extensions.sift.replay.jobs, else 8)", min=1),
    Param("sample", "int", None, "replay only the first N patterns (default extensions.sift.replay.sample; 0: all)",
          min=0),
    Param("simulator", "str", None, "verilator (two-state models from Liberty, every pattern) or icarus (the PDK's "
          "Verilog models); default extensions.sift.replay.simulator", choices=("verilator", "icarus")),
    Param("icarus_sample", "int", None, "with verilator: also replay the first N patterns on Icarus with the PDK's "
          "own cell models (default extensions.sift.replay.icarus_sample; 0: none)", min=0),
])
def sift_replay(ctx):
    """Replay the patterns through the routed gate-level netlist: shift in and out of the real chains, compare
    outputs and scan-outs. Every pattern on Verilator (cell models from Liberty), a sample on Icarus (the PDK's
    cell models); or every pattern on Icarus. Fails on any mismatch."""
    s = config.settings(ctx.design)
    pats_path = ctx.ancestor_output("patterns") if s["enable"] else None
    if not pats_path:
        ctx.outputs["checkpoint"] = final_netlist(ctx)
        return
    db_ = sdb.from_ctx(ctx)
    with open(pats_path) as fh:
        pat = json.load(fh)
    top = ctx.design.top
    real = final_netlist(ctx)  # the JTAG tests run on it; the direct replay on its access view (the same file
    net = access.view(real, top, library(ctx), db_, ctx.path("sift_access.v"))  # unless access: jtag)
    g = Graph.read(net, top, library(ctx))
    chains, problems = trace_all(g, db_)
    if problems["errors"]:
        raise RuntimeError("sift_replay: chains broken on the final netlist: " + "; ".join(problems["errors"][:5]))
    want = [c["cells"] for c in db_["chains"]]
    if [c["cells"] for c in chains] != want:
        raise RuntimeError("sift_replay: the final netlist's chains differ from sift.json's")
    p, r = ctx.params, s["replay"]
    sample = r["sample"] if p.get("sample") is None else p["sample"]
    total = len(pat["patterns"])
    jobs = int(p.get("jobs") or r["jobs"] or 8)
    sim = p.get("simulator") or r["simulator"]
    isample = r["icarus_sample"] if p.get("icarus_sample") is None else p["icarus_sample"]
    # the deliverables, for every pattern: STIL, the testbench and its data; then replay with exactly these
    mdl = patterns.model(g, db_, pat, chains, float(r.get("period") or 100))
    out_dir = ctx.path("patterns")
    data = os.path.join(out_dir, "data")
    _write_data(data, patterns.mem_files(mdl))
    tb = os.path.join(out_dir, "sift_tb.v")
    with open(tb, "w") as fh:
        fh.write(patterns.testbench(mdl, g))
    stil_path = os.path.join(out_dir, f"{top}.stil")
    with open(stil_path, "w") as fh:
        fh.write(patterns.stil(mdl))
    n = min(sample, total) if sample else total
    res = {"of": total, "simulator": sim}
    t0 = time.time()
    if sim == "verilator":
        try:
            cmd = _verilator(ctx, tb, net, g, jobs)
        except simmodels.Unsupported as e:  # a cell two-state models cannot describe: Icarus for everything
            res["fallback"] = f"icarus: {e}"
            sim = res["simulator"] = "icarus"
    if sim == "icarus":
        cmd = _icarus(ctx, tb, net)
    res["compile_s"] = round(time.time() - t0, 1)
    res.update(_simulate(ctx, cmd, data, _chunks(n, jobs), "replay"))
    failed, fails = res["failed"], list(res["first_failures"])
    if sim == "verilator" and isample:
        t1 = time.time()
        icmd = _icarus(ctx, tb, net)
        ic = _simulate(ctx, icmd, data, _chunks(min(isample, n), jobs), "icarus")
        ic["compile_s"] = round(time.time() - t1 - ic["sim_s"], 1)
        res["icarus_sample"] = ic
        failed += ic["failed"]
        fails += [f"icarus: {f}" for f in ic["first_failures"]]
    if db_.get("jtag"):
        res["jtag"] = _jtag_selftest(ctx, db_, g, real, top, float(r.get("period") or 100))
    if (db_.get("stitch") or {}).get("jtag_scan"):
        res["jtag_scan"] = _jtag_scan(ctx, db_, mdl, g, real, top, out_dir, int(r.get("jtag_sample") or 8))
        js = res["jtag_scan"]
        if js.get("failed") or not js.get("replayed"):
            failed += 1
            fails.insert(0, f"patterns through JTAG: {js.get('failed')} of {js.get('replayed')} failed "
                            f"{js.get('reason', '')}".strip())
        if res["jtag"]["failed"] or not res["jtag"]["checks"]:
            failed += 1
            fails.insert(0, f"JTAG self-test: {res['jtag']['failed']} of {res['jtag']['checks']} checks failed: "
                            f"{res['jtag']['fails'][:3]}")
    if db_.get("occ"):  # with access: jtag on the access view: its test ports are the TAP's nets cut to ports
        res["occ"] = _occ_pulse(ctx, db_, g, net, top, float(r.get("period") or 100))
        oc = res["occ"]
        if oc["failed"] or not oc["checks"]:
            failed += 1
            fails.insert(0, f"clock-control pulse test: {oc['failed']} of {oc['checks']} checks failed: {oc['fails'][:3]}")
    tr = _transition(ctx, db_, g, net, chains, float(r.get("period") or 100), p.get("simulator") or r["simulator"],
                     jobs, sample, isample, out_dir)
    if tr is not None:
        tmdl = tr.pop("model", None)
        res["transition"] = tr
        if (db_.get("stitch") or {}).get("jtag_scan") and db_.get("occ") and tmdl is not None and tmdl.patterns:
            tr["jtag_scan"] = js = _jtag_scan(ctx, db_, tmdl, g, real, top, os.path.dirname(tr["stil"]),
                                              int(r.get("jtag_sample") or 8), "_tdf")
            if js.get("failed") or not js.get("replayed"):
                failed += 1
                fails.insert(0, f"transition patterns through JTAG (SCAN_AS): {js.get('failed')} of "
                                f"{js.get('replayed')} failed {js.get('reason', '')}".strip())
        bad = tr["failed"] + (tr.get("icarus_sample") or {}).get("failed", 0)
        if bad:
            failed += bad
            fails.insert(0, f"transition patterns: {bad} failed: {(tr['first_failures'] + (tr.get('icarus_sample') or {}).get('first_failures', []))[:3]}")
    rpath = ctx.path("sift_replay.json")
    with open(rpath, "w") as fh:
        json.dump(res, fh, indent=1)
    files = {"STIL": stil_path, "testbench": tb, "testbench data": data, "replay": rpath}
    if res.get("occ"):
        files["clock-control pulse test"] = res["occ"]["testbench"]
    if tr is not None:
        files.update({"transition STIL": tr["stil"], "transition testbench": tr["testbench"]})
    rep = _report(ctx, db_, res, mdl, files)
    if tr is not None:
        ctx.metrics.update(sift_tdf_replayed=tr["replayed"], sift_tdf_test_time_ms=tr["volume"]["time_ms"])
    ctx.metrics.update(sift_replayed=res["replayed"], sift_replay_failed=failed,
                       sift_replay_s=round(time.time() - t0, 1),
                       sift_replay_icarus=(res.get("icarus_sample") or {}).get("replayed", 0))
    ctx.outputs.update(checkpoint=rpath, sift_replay=rpath, stil=stil_path, testbench=tb, sift_verdict=rep["line"],
                       reports={"sift": rep["md"], "sift_html": rep["html"]})
    if failed:
        raise RuntimeError(f"sift_replay: {failed} pattern replay(s) failed ({rpath}); e.g. {fails[:3]}")
