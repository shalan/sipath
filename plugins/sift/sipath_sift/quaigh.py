"""Quaigh, shared by sift_atpg and sift_prep's pattern estimate: the test view written as Verilog, made BLIF by
Yosys with the cells' Liberty functions, and ``quaigh atpg`` on it."""
from __future__ import annotations

import os
import re
import time

from sipath.tools import yosys
from sipath.tools.run import run_tool

from .cut import build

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
{merge}opt_clean -purge
select -assert-none t:* t:$_*_ %d
write_blif {blif}
"""



def atpg(ctx, g, order: list[str], holds: dict, masks: list[str], clocks: list[str], std: str, seed: int = 1,
         timeout=None, names: dict | None = None):
    """The test view of ``g`` (scan flops ``order``), its BLIF and Quaigh's patterns:
    (cmap, blif, patterns file, Quaigh's log text, ATPG seconds). ``names``: file names under ctx.path (cut, blif,
    ys, yosys_log, yosys_out, patterns, log)."""
    n = {"cut": "sift_cut.v", "blif": "sift_cut.blif", "ys": "sift_cut.ys", "yosys_log": "sift_cut.yosys.log",
         "yosys_out": "sift_cut.yosys.out", "patterns": "quaigh.patterns", "log": "quaigh_atpg.log", **(names or {})}
    text, cmap = build(g, order, holds, masks, edges=True, clocks=clocks)
    cut_v, blif, ys = ctx.path(n["cut"]), ctx.path(n["blif"]), ctx.path(n["ys"])
    with open(cut_v, "w") as fh:
        fh.write(text)
    with open(ys, "w") as fh:
        # two phases: the second copy's gates that see the same inputs as the first are one gate again
        fh.write(YOSYS.format(libs=std, cut=cut_v, blif=blif, merge="opt_merge\n" if cmap.trailing else ""))
    yosys.script(ctx, ys, ctx.path(n["yosys_log"]), ctx.path(n["yosys_out"]))
    tv = ctx.path(n["patterns"])
    t0 = time.time()
    log = run_tool(ctx, ["quaigh", "atpg", "--seed", str(int(seed)), "-o", tv, blif], ctx.path(n["log"]),
                   timeout=timeout, image=tools_image(ctx))
    return cmap, blif, tv, log, time.time() - t0
