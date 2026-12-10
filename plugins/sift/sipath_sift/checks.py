"""SiFT's signoff checks."""
from __future__ import annotations

from sipath import registry

from . import db as sdb, ops
from .netgraph import Graph
from .steps import library, trace_all


@registry.check("sift_chain", required=True)
def sift_chain(ctx, summary):
    """Every scan chain traced on the final netlist from its scan-in to its scan-out port, cell for cell as
    sift_stitch recorded it (skipped in a flow without SiFT)."""
    try:
        db_ = sdb.from_ctx(ctx)
    except RuntimeError:
        return {"pass": True, "skipped": "no SiFT steps in this flow"}
    if not db_.get("chains"):
        return {"pass": True, "skipped": "no chains stitched"}
    path = ctx.path("sift_chain.v")
    ops.write_verilog(ctx.session, path)
    g = Graph.read(path, ctx.design.top, library(ctx))
    chains, problems = trace_all(g, db_)
    if problems["errors"]:
        return {"pass": False, "reason": "; ".join(problems["errors"][:5]), "chains": len(chains)}
    want = {c["si"]: c["cells"] for c in db_["chains"]}
    got = {c["si"]: c["cells"] for c in chains}
    differ = sorted(si for si in want if got.get(si) != want[si])
    if differ:
        return {"pass": False, "reason": f"chains from {differ[:4]} differ from sift.json", "chains": len(chains)}
    return {"pass": True, "chains": len(chains), "lengths": [len(c["cells"]) for c in chains],
            "inverting_links": sum(len(c["inverted"]) for c in chains)}
