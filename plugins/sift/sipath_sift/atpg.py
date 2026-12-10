"""sift_atpg: stuck-at test patterns for the routed netlist with Quaigh.

The test view (sipath_sift.cut) is written as Verilog, turned into BLIF by
Yosys with the cells' Liberty functions, and given to ``quaigh atpg``;
``quaigh simulate`` then gives each pattern's expected response. The result,
``patterns.json``, holds the input and output order, the map back to ports
and flip-flops, and both bit strings per pattern.
"""
from __future__ import annotations

import json
import os
import re
import time

from sipath import registry
from sipath.params import Param
from sipath.tools import yosys
from sipath.tools.run import run_tool

from . import config, db as sdb
from .cut import build
from .netgraph import Graph
from .steps import library, liberty_files

COVERAGE = re.compile(r"Kept (\d+) patterns, detecting (\d+)/(\d+) faults \(([\d.]+)% coverage\)")
NETWORK = re.compile(r"Analyzing network with (\d+) inputs, (\d+) outputs, (\d+) gates, (\d+) possible faults, "
                     r"(\d+) unique faults")


TOOLS_IMAGE = "sipath-sift-tools:0.1.0"  # docker/Dockerfile: sipath's locked image plus Quaigh


def tools_image(ctx) -> str | None:
    """The image Quaigh runs in: $SIFT_TOOLS_IMAGE, else SiFT's tools image under Docker; None (Quaigh on PATH)
    when sipath runs its tools natively."""
    if os.environ.get("SIFT_TOOLS_IMAGE"):
        return os.environ["SIFT_TOOLS_IMAGE"]
    from sipath.tools.run import runner
    try:
        kind = getattr(runner(ctx, RuntimeError), "kind", "")
    except Exception:  # noqa: BLE001
        kind = ""
    return TOOLS_IMAGE if kind == "docker" else None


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


def read_patterns(path: str) -> list[str]:
    out = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("*"):
                continue
            _, _, bits = line.partition(":")
            out.append(bits.strip())
    return out


def blif_ports(path: str) -> tuple[list[str], list[str]]:
    ins, outs, cur = [], [], None
    with open(path) as fh:
        text = fh.read().replace("\\\n", " ")
    for line in text.splitlines():
        t = line.split()
        if not t:
            continue
        if t[0] == ".inputs":
            ins += t[1:]
        elif t[0] == ".outputs":
            outs += t[1:]
        elif t[0] in (".names", ".gate", ".latch", ".subckt"):
            cur = t[0]
            if cur in (".latch", ".subckt", ".gate"):
                raise RuntimeError(f"the test view still has {cur} entries; it must be combinational")
    return ins, outs


YOSYS = """read_liberty -ignore_miss_func {libs}
read_verilog -noblackbox {cut}
hierarchy -check -top sift_cut
flatten
proc
techmap
opt_clean -purge
select -assert-none t:* t:$_*_ %d
write_blif {blif}
"""


@registry.step("sift_atpg", tool=True, requires={"scan_chains", "signoff"}, provides={"test_patterns"}, params=[
    Param("seed", "int", 1, "Quaigh's random seed"),
    Param("min_coverage", "float", None, "fail below this test coverage in % (default extensions.sift.atpg)",
          min=0, max=100),
])
def sift_atpg(ctx):
    """Stuck-at ATPG (Quaigh) on the routed netlist's capture cycle, every scan flip-flop controllable and
    observable, asynchronous resets, clocks and scan enable held; writes patterns.json and the coverage."""
    s = config.settings(ctx.design)
    if not s["enable"]:
        ctx.outputs["checkpoint"] = final_netlist(ctx)
        return
    db_ = sdb.from_ctx(ctx)
    lib = library(ctx)
    net = final_netlist(ctx)
    g = Graph.read(net, ctx.design.top, lib)
    order = [c for ch in db_["chains"] for c in ch["cells"]]
    holds = dict(db_["constraints"].get("hold") or {})
    holds[db_["ports"]["se"]] = 0
    for clk in db_["constraints"].get("clocks") or []:
        holds.setdefault(clk, 0)
    text, cmap = build(g, order, holds, db_["constraints"].get("mask_outputs") or [])
    cut_v, blif = ctx.path("sift_cut.v"), ctx.path("sift_cut.blif")
    with open(cut_v, "w") as fh:
        fh.write(text)
    ys = ctx.path("sift_cut.ys")
    std = liberty_files(ctx)[0]
    with open(ys, "w") as fh:
        fh.write(YOSYS.format(libs=std, cut=cut_v, blif=blif))
    yosys.script(ctx, ys, ctx.path("sift_cut.yosys.log"), ctx.path("sift_cut.yosys.out"))
    ins, outs = blif_ports(blif)
    tv, resp = ctx.path("quaigh.patterns"), ctx.path("quaigh.responses")
    image = tools_image(ctx)
    t0 = time.time()
    timeout = s["atpg"].get("timeout")
    log = run_tool(ctx, ["quaigh", "atpg", "--seed", str(int(ctx.params.get("seed") or 1)), "-o", tv, blif],
                   ctx.path("quaigh_atpg.log"), timeout=timeout, image=image)
    t_atpg = time.time() - t0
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
    result = {"engine": "quaigh", "inputs": ins, "outputs": outs, "map": cmap.to_json(),
              "patterns": pats, "responses": resps}
    ppath = ctx.path("patterns.json")
    with open(ppath, "w") as fh:
        json.dump(result, fh)
    coverage = {"model": "stuck-at", "faults": int(tot), "detected": int(det), "coverage_pct": float(pct),
                "network": dict(zip(("inputs", "outputs", "gates", "faults", "unique_faults"),
                                    map(int, netw.groups()))) if netw else None}
    db_["atpg"] = {"engine": "quaigh", "patterns": int(kept), "file": ppath, "coverage": coverage,
                   "seconds": round(t_atpg, 1)}
    sdb.save(ctx, db_)
    lengths = [ch["length"] for ch in db_["chains"]]
    ctx.metrics.update(sift_coverage=float(pct), sift_patterns=int(kept), sift_faults=int(tot),
                       sift_faults_detected=int(det), sift_atpg_s=round(t_atpg, 1),
                       sift_chain_max_length=max(lengths) if lengths else 0,
                       sift_shift_cycles=(max(lengths) + 1) * int(kept) if lengths else 0)
    ctx.outputs.update(checkpoint=ppath, patterns=ppath)
    want = ctx.params.get("min_coverage")
    if want is None:
        want = s["atpg"].get("min_coverage")
    if want is not None and float(pct) < float(want):
        raise RuntimeError(f"sift_atpg: coverage {pct}% is below the minimum {want}%")
