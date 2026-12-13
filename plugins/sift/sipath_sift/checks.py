"""SiFT's signoff checks: sift_chain and sift_equiv (required; both skip in a flow without SiFT)."""
from __future__ import annotations

import os

from sipath import registry

from . import access, config, db as sdb, equiv, ops, testsdc
from .netgraph import Graph
from .steps import library, liberty_files, trace_all


def _sift_db(ctx):
    try:
        db_ = sdb.from_ctx(ctx)
    except RuntimeError:
        return None
    return db_


def final_netlist(ctx) -> str:
    """The signoff session's netlist, written once for every SiFT check."""
    path = ctx.path("sift_final.v")
    if not os.path.isfile(path):
        ops.write_verilog(ctx.session, path)
    return path


def view_netlist(ctx, db_: dict, path: str | None = None) -> str:
    """The final netlist as SiFT's analyses read it (sipath_sift.access): itself, or its access view."""
    return access.view(path or final_netlist(ctx), ctx.design.top, library(ctx), db_, ctx.path("sift_access.v"))


@registry.check("sift_chain", required=True)
def sift_chain(ctx, summary):
    """Every scan chain traced on the final netlist from its scan-in to its scan-out port, cell for cell as
    sift_stitch recorded it (skipped in a flow without SiFT)."""
    db_ = _sift_db(ctx)
    if db_ is None:
        return {"pass": True, "skipped": "no SiFT steps in this flow"}
    if not db_.get("chains"):
        return {"pass": True, "skipped": "no chains stitched"}
    g = Graph.read(view_netlist(ctx, db_), ctx.design.top, library(ctx))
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


@registry.check("sift_equiv", required=True)
def sift_equiv(ctx, summary):
    """With scan enable, scan-in and test mode at 0, the final netlist computes what the netlist before DFT
    computed: flip-flops and latches matched by name, every next state, clear, preset, output and macro input
    proven equal (Yosys), every clock traced to the same port through the same clock gates (skipped in a flow
    without SiFT)."""
    db_ = _sift_db(ctx)
    if db_ is None:
        return {"pass": True, "skipped": "no SiFT steps in this flow"}
    before = db_.get("netlist_before")
    if not before or not os.path.isfile(before):
        return {"pass": False, "reason": f"the netlist before DFT is missing ({before})"}
    ports = db_["ports"]
    created = set(ports.get("created") or [])
    if access.virtual(db_):  # internal test ports: ports of the access view, held as created ones
        created |= {ports["se"], *ports["si"], *ports["so"]} | {ports[k] for k in ("shift_clock", "at_speed")
                                                               if ports.get(k)}
    holds = {p: 0 for p in [ports["se"], *ports["si"]] if p in created}
    if ports.get("tm"):
        holds[ports["tm"]] = 0  # test-mode logic transparent
    holds.update({ports[k]: 0 for k in ("shift_clock", "at_speed") if ports.get(k) in created})  # clock control
    masks = [p for p in ports["so"] if p in created]
    if db_.get("jtag"):  # functional mode: the TAP in reset, every boundary cell passes its pin through
        from .jtag import TEST_HOLDS
        pins = db_["jtag"]["pins"]
        holds.update({pins[k]: v for k, v in TEST_HOLDS.items()})
        masks += [pins["tdo"]] + ([pins["tdo_oeb"]] if pins.get("tdo_oeb") else [])
    return equiv.run(ctx, before, view_netlist(ctx, db_), ctx.design.top, library(ctx), liberty_files(ctx)[0], holds,
                     masks)


class _ModeCtx:
    """The signoff context with another SDC and its own directory: sipath's signoff timing runs unchanged."""

    def __init__(self, ctx, sdc: str, sub: str):
        import dataclasses
        self._ctx = ctx
        self.design = dataclasses.replace(ctx.design, sdc=sdc, signoff_sdc=None)
        self.dir = ctx.path(sub)
        os.makedirs(self.dir, exist_ok=True)

    def path(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def __getattr__(self, name):
        return getattr(self._ctx, name)


def _worst(st: dict, key: str):
    vals = [c[key] for c in st["corners"].values() if c.get(key) is not None]
    return round(min(vals), 3) if vals else None


@registry.check("sift_timing", required=True)
def sift_timing(ctx, summary):
    """Test-mode timing at every signoff corner, by sipath's own signoff STA (final netlist, signoff's SPEF):
    shift (scan enable 1, shift clock, scan ports constrained, other ports false paths) and capture (the
    design SDC with scan enable 0); setup and hold, and slew/capacitance/fanout limits when signoff requires drv
    (skipped without SiFT)."""
    from sipath import signoff
    db_ = _sift_db(ctx)
    if db_ is None:
        return {"pass": True, "skipped": "no SiFT steps in this flow"}
    if not db_.get("chains"):
        return {"pass": True, "skipped": "no chains stitched"}
    s = config.settings(ctx.design)["timing"]
    d = ctx.design
    with open(d.signoff_sdc or d.sdc) as fh:
        design_sdc = fh.read()
    verilog = ctx.path(f"{d.top}.v")
    if not os.path.isfile(verilog):
        verilog = final_netlist(ctx)
    verilog = view_netlist(ctx, db_, verilog)
    g = Graph.read(verilog, d.top, library(ctx))
    inputs = [p.name for p in g.mod.ports if p.direction == "input"]
    outputs = [p.name for p in g.mod.ports if p.direction == "output"]
    spefs = ctx.ancestor_output("spef_corners") or {}
    io = float(s.get("io_delay") if s.get("io_delay") is not None else 0.2)
    # judge what signoff judges: setup and hold always; slew/capacitance/fanout limits when the design's signoff
    # requires drv (they are the same nets and loads in every mode; reported either way)
    required = summary.get("required") if isinstance(summary, dict) else None
    judged = ["setup", "hold"] + (["drv"] if required is None or "drv" in required else [])
    out, failures = {"pass": True, "judged": judged}, []
    for mode in s.get("modes") or ["shift", "capture"]:
        if mode == "shift":
            cells = [c for ch in db_["chains"] for c in ch["cells"]]
            text, period = testsdc.shift(db_, inputs, outputs, design_sdc, s.get("shift_period"), io,
                                         testsdc.data_pins(g, cells))
        else:
            text, period = testsdc.capture(db_, design_sdc, io), None
        sdc = ctx.path(f"sift_{mode}.sdc")
        with open(sdc, "w") as fh:
            fh.write(text)
        st = signoff.timing(_ModeCtx(ctx, sdc, f"sift_{mode}"), verilog, spefs)
        fails = signoff.sta_failures(st, judged)
        out[mode] = {"sdc": sdc, "wns": _worst(st, "wns"), "whs": _worst(st, "whs"),
                     "drv": {k: st.get(f"drv_{k}") for k in ("slew", "cap", "fanout")},
                     "corners": len(st["corners"]), "reports": st.get("reports", {}).get("hold"),
                     **({"period": period} if period else {}), **({"failures": fails} if fails else {})}
        failures += [f"{mode}: {f}" for f in fails]
    if failures:
        out.update({"pass": False, "reason": "; ".join(failures[:6])})
    return out
