"""sift_atpg: stuck-at test patterns for the routed netlist with Quaigh.

The test view (sipath_sift.cut) is written as Verilog, turned into BLIF by
Yosys with the cells' Liberty functions, and given to ``quaigh atpg``;
``quaigh simulate`` then gives each pattern's expected response. The result,
``patterns.json``, holds the input and output order, the map back to ports
and flip-flops, and both bit strings per pattern.
"""
from __future__ import annotations

import json
import logging
import os
import time

from sipath import registry
from sipath.params import Param
from sipath.tools.run import run_tool

from . import access, config, db as sdb, faults, faults_tdf, testsdc
from .quaigh import (COVERAGE, NETWORK, TOOLS_IMAGE, YOSYS, atpg as run_atpg,  # noqa: F401
                     blif_ports, read_patterns, tools_image)
from .netgraph import Graph
from .steps import library, liberty_files

def final_netlist(ctx) -> str:
    """The routed netlist without supply pins, as signoff wrote it."""
    try:
        out = ctx.parent_outputs("signoff")
    except KeyError:
        raise RuntimeError("sift_atpg needs the routed netlist signoff writes: list it after signoff") from None
    path = out.get("verilog")
    if not path or not os.path.isfile(path):
        raise RuntimeError(f"signoff's netlist is missing ({path})")
    return path


def at_speed_period(ctx, s: dict, clocks) -> float:
    """The launch-to-capture period: extensions.sift.at_speed.period, else the clock's period in the design's
    SDC (the shortest, if several)."""
    if s["at_speed"].get("period"):
        return float(s["at_speed"]["period"])
    d = ctx.design
    path = getattr(d, "signoff_sdc", None) or getattr(d, "sdc", None)
    text = ""
    if path and os.path.isfile(path):
        with open(path) as fh:
            text = fh.read()
    found = testsdc.design_clocks(text)
    mine = [c for c in found if set(c["ports"]) & set(clocks)] or found
    if not mine:
        raise faults_tdf.Unsupported("no clock period in the design's SDC: set extensions.sift.at_speed.period")
    return min(c["period"] for c in mine)


def transition(ctx, s: dict, lib, g, order, cmap, db_: dict, ins, outs, image) -> dict:
    """sift_atpg's launch-on-capture patterns (sipath_sift.faults_tdf): the summary for sift.json, or
    {"skipped": why} for a design they are not made for yet."""
    clocks = db_["constraints"].get("clocks") or []
    occ = db_.get("occ")
    domains = [x["clock"] for x in occ["domains"]] if occ else clocks  # not the clock control's shift clock
    try:
        if len(domains) > 1:
            raise faults_tdf.Unsupported(f"{len(domains)} clocks ({', '.join(domains)}): launch-on-capture patterns "
                                         "are made for one clock domain for now")
        period = at_speed_period(ctx, s, domains)
        t0 = time.time()
        res = faults_tdf.run(ctx, lib, g, order, cmap, db_["ports"]["se"], ins, outs, clocks, period, s["atpg"],
                             image=image, jobs=int(s["atpg"].get("jobs") or 8))
        res["seconds"] = round(time.time() - t0, 1)
        return res
    except faults_tdf.Unsupported as e:
        logging.getLogger("sipath").warning("sift_atpg: no transition patterns: %s", e)
        return {"skipped": str(e)}


@registry.step("sift_atpg", tool=True, score="sift_done", requires={"scan_chains", "signoff"}, provides={"test_patterns"}, params=[
    Param("seed", "int", 1, "Quaigh's random seed"),
    Param("min_coverage", "float", None, "fail below this test coverage in % (default extensions.sift.atpg)",
          min=0, max=100),
])
def sift_atpg(ctx):
    """Stuck-at ATPG (Quaigh) on the routed netlist's capture cycle, every scan flip-flop controllable and
    observable, asynchronous resets, clocks and scan enable held; writes patterns.json and the coverage. With
    ``extensions.sift.atpg.faults`` (default on) every stuck-at fault on a cell pin of the test view is graded
    and each undetected one classified (chain test, tied, blocked, unused, redundant, missed): sift_faults.json.
    With ``atpg.compact`` (default on) the patterns are then reduced to a set that detects the same faults.
    With ``atpg.transition`` also launch-on-capture transition-fault patterns: patterns_tdf.json and
    sift_faults_tdf.json."""
    s = config.settings(ctx.design)
    if not s["enable"]:
        ctx.outputs["checkpoint"] = final_netlist(ctx)
        return
    db_ = sdb.from_ctx(ctx)
    lib = library(ctx)
    net = access.view(final_netlist(ctx), ctx.design.top, lib, db_, ctx.path("sift_access.v"))
    g = Graph.read(net, ctx.design.top, lib)
    order = [c for ch in db_["chains"] for c in ch["cells"]]
    holds = dict(db_["constraints"].get("hold") or {})
    holds[db_["ports"]["se"]] = 0
    for clk in db_["constraints"].get("clocks") or []:
        holds.setdefault(clk, 0)
    cmap, blif, tv, log, t_atpg = run_atpg(ctx, g, order, holds, db_["constraints"].get("mask_outputs") or [],
                                           db_["constraints"].get("clocks") or [], liberty_files(ctx)[0],
                                           int(ctx.params.get("seed") or 1), s["atpg"].get("timeout"))
    ins, outs = blif_ports(blif)
    resp = ctx.path("quaigh.responses")
    image = tools_image(ctx)
    run_tool(ctx, ["quaigh", "simulate", "-i", tv, "-o", resp, blif], ctx.path("quaigh_sim.log"), image=image)
    pats, resps = read_patterns(tv), read_patterns(resp)
    if len(pats) != len(resps):
        raise RuntimeError(f"Quaigh gave {len(pats)} patterns but {len(resps)} responses")
    if pats and len(pats[0]) != len(ins):
        raise RuntimeError(f"pattern width {len(pats[0])} != {len(ins)} inputs of the test view")
    cov = COVERAGE.findall(log)
    netw = NETWORK.search(log)
    if not cov:
        raise RuntimeError(f"no coverage line in Quaigh's output ({ctx.path('quaigh_atpg.log')})")
    kept, det, tot, pct = cov[-1]
    coverage = {"model": "stuck-at", "faults": int(tot), "detected": int(det), "coverage_pct": float(pct),
                "network": dict(zip(("inputs", "outputs", "gates", "faults", "unique_faults"),
                                    map(int, netw.groups()))) if netw else None}
    fr = None
    if s["atpg"].get("faults", True) and pats:
        t0 = time.time()
        fr = faults.grade(ctx, lib, g, order, cmap.held, db_["ports"]["se"], cmap.masked, ins, pats,
                          clocks=db_["constraints"].get("clocks") or [], image=image,
                          conflicts=int(s["atpg"].get("sat_conflicts") or 100000),
                          compaction=bool(s["atpg"].get("compact", True)))
        fr["seconds"] = round(time.time() - t0, 1)
        keep = fr.pop("keep", None)
        if keep is not None:
            fr["compaction"] = {"before": len(pats), "after": len(keep)}
            pats, resps = [pats[j] for j in keep], [resps[j] for j in keep]
    tdf = transition(ctx, s, lib, g, order, cmap, db_, ins, outs, image) if s["atpg"].get("transition") else None
    result = {"engine": "quaigh", "inputs": ins, "outputs": outs, "map": cmap.to_json(),
              "patterns": pats, "responses": resps}
    ppath = ctx.path("patterns.json")
    with open(ppath, "w") as fh:
        json.dump(result, fh)
    db_["atpg"] = {"engine": "quaigh", "patterns": len(pats), "quaigh_patterns": int(kept), "file": ppath,
                   "coverage": coverage, "seconds": round(t_atpg, 1),
                   "trailing": len(cmap.trailing) if len(cmap.trailing) < len(order) else 0}
    if fr:
        db_["atpg"]["faults"] = fr
        cl = fr["classes"]
        ctx.metrics.update(sift_test_coverage=fr["test_coverage_pct"], sift_fault_coverage=fr["fault_coverage_pct"],
                           sift_faults_untestable=sum(cl[x] for x in faults.UNTESTABLE),
                           sift_faults_missed=cl["undetected"] + cl["aborted"], sift_patterns_quaigh=int(kept))
    if tdf is not None:
        db_["atpg"]["transition"] = tdf
        if "skipped" not in tdf:
            cl = tdf["classes"]
            ctx.metrics.update(sift_tdf_test_coverage=tdf["test_coverage_pct"],
                               sift_tdf_fault_coverage=tdf["fault_coverage_pct"], sift_tdf_patterns=tdf["patterns"],
                               sift_tdf_untestable=sum(cl[x] for x in faults_tdf.EXCLUDED),
                               sift_tdf_missed=cl["undetected"] + cl["aborted"], sift_tdf_s=tdf["seconds"])
            ctx.outputs["patterns_tdf"] = tdf["patterns_file"]
    sdb.save(ctx, db_)
    lengths = [ch["length"] for ch in db_["chains"]]
    ctx.metrics.update(sift_coverage=float(pct), sift_patterns=len(pats), sift_faults=int(tot),
                       sift_faults_detected=int(det), sift_atpg_s=round(t_atpg, 1),
                       sift_chain_max_length=max(lengths) if lengths else 0,
                       sift_shift_cycles=(max(lengths) + 1) * len(pats) if lengths else 0)
    ctx.outputs.update(checkpoint=ppath, patterns=ppath)
    want = ctx.params.get("min_coverage")
    if want is None:
        want = s["atpg"].get("min_coverage")
    judged = fr["test_coverage_pct"] if fr else float(pct)  # SiFT's grading when there is one
    if want is not None and judged < float(want):
        raise RuntimeError(f"sift_atpg: coverage {judged}% is below the minimum {want}%")
    want_t = s["atpg"].get("transition_min_coverage")
    if want_t is not None and tdf is not None:
        if "skipped" in tdf:
            raise RuntimeError(f"sift_atpg: transition_min_coverage is set but no transition patterns were made: "
                               f"{tdf['skipped']}")
        if tdf["test_coverage_pct"] < float(want_t):
            raise RuntimeError(f"sift_atpg: transition test coverage {tdf['test_coverage_pct']}% is below the "
                               f"minimum {want_t}%")
