"""SiFT's netlist and layout steps: sift_prep (tool), sift_scan and sift_stitch (OpenROAD)."""
from __future__ import annotations

import fnmatch
import json
import os
import re

from sipath import registry
from sipath.netlist import parse_verilog
from sipath.params import Param

from . import config, db as sdb, drc, edit, libmodel, ops
from .netgraph import Graph, trace_chain


# ------------------------------------------------------------------ helpers
def liberty_files(ctx) -> list[str]:
    """The typical-corner standard-cell Liberty and the macros' (as sipath's synthesis reads them)."""
    from sipath.synth import _libs
    std, others = _libs(ctx.pdk, ctx.design)
    return [std, *others]


def library(ctx) -> libmodel.Library:
    return libmodel.load(*liberty_files(ctx))


def clock_ports(design) -> list[str]:
    from sipath.sdc import clock_ports as cp
    try:
        return list(cp(design.sdc)) if design.sdc else []
    except Exception:  # noqa: BLE001  (an SDC sipath cannot read: no clocks known)
        return []


def input_netlist(ctx) -> str:
    try:
        return ctx.ancestor_output("netlist")
    except KeyError:
        if ctx.design.netlist:
            return ctx.design.netlist
        raise RuntimeError("sift_prep needs a netlist: put it after synth, or give the design a netlist") from None


def add_ports(text: str, top: str, ports: list[tuple[str, str]]) -> str:
    """The netlist ``text`` with scalar ports [(direction, name)] added to module ``top``."""
    if not ports:
        return text
    m = re.search(r"\bmodule\s+\\?" + re.escape(top) + r"\s*(#\s*\(.*?\)\s*)?\(", text, re.S)
    if not m:
        raise RuntimeError(f"module {top} not found in the netlist")
    depth, i = 1, m.end()
    while depth:
        c = text[i]
        depth += c == "("
        depth -= c == ")"
        i += 1
    close = i - 1  # the ')' of the port list
    semi = text.index(";", close) + 1
    sep = ",\n    " if text[m.end():close].strip() else "\n    "
    names = sep + ",\n    ".join(n for _, n in ports) + "\n"
    decls = "".join(f"\n  {d} {n};" for d, n in ports)
    return text[:close].rstrip() + names + text[close:semi] + decls + text[semi:]


def _metric_findings(ctx, findings):
    ctx.metrics["sift_drc_errors"] = sum(f["severity"] == "error" for f in findings)
    ctx.metrics["sift_drc_warnings"] = sum(f["severity"] == "warning" for f in findings)


# ------------------------------------------------------------------ sift_prep
@registry.step("sift_prep", tool=True, requires={"netlist"}, provides={"netlist", "sift_prepared"}, params=[
    Param("strict", "bool", True, "stop on design-rule errors (false: report them and go on)"),
    Param("fix", "bool", None, "add test-mode logic for what the design rules find (default extensions.sift.fix)"),
])
def sift_prep(ctx):
    """DFT design rules on the synthesized netlist, judged with test mode's constants; test-mode logic for what
    can be fixed (set/reset gating, clock-gate test enable, test clock mux, latch opening, macro output blocking);
    test ports (scan enable, scan in/out per chain, test mode when a fix needs it) and the test constraints; the
    rules again on the result. Writes the netlist and sift.json. Settings: extensions.sift."""
    from sipath.synth import dont_use
    d = ctx.design
    src = input_netlist(ctx)
    s = config.settings(d)
    if not s["enable"]:
        ctx.outputs.update(checkpoint=src, netlist=src, sift_disabled=True)
        return
    lib = library(ctx)
    with open(src) as fh:
        text = fh.read()
    mod = parse_verilog(text, d.top, assign_constants=True)
    g = Graph(mod, lib)
    clocks = clock_ports(d)
    se, tm = s["pins"]["se"], s["pins"]["tm"]
    user_holds = dict(s["constraints"]["hold"] or {})
    exclude = list(s["exclude"])
    findings, holds, summary, todo = drc.check(g, clocks, exclude, se, tm, user_holds)
    fix = s["fix"] if ctx.params.get("fix") is None else bool(ctx.params["fix"])
    # test ports
    have = g.mod.port_bits()
    nets = set(g.drivers) | set(g.loads) | set(have)
    n = int(s["chains"]["max"])
    want = [("input", se)]
    want += [("input", config.port_name(s["pins"]["si"], k)) for k in range(n)]
    want += [("output", config.port_name(s["pins"]["so"], k)) for k in range(n)]
    if todo and fix:
        want.append(("input", tm))
    port_errors, created, used = [], [], []
    for direction, name in want:
        if name in have:
            if have[name] != direction:
                port_errors.append({"rule": "test_port", "severity": "error",
                                    "what": f"port {name} exists as {have[name]}, SiFT needs an {direction}",
                                    "fix": ""})
            used.append(name)
        elif name in nets:
            port_errors.append({"rule": "test_port", "severity": "error",
                                "what": f"{name} is already a net of the design", "fix": "set extensions.sift.pins"})
        else:
            created.append((direction, name))
    fixes = []
    if todo and fix and not port_errors:
        for direction, name in created:
            mod.ports.append(edit.Port(name, direction))
        test_clock = s["pins"].get("test_clock") or (clocks[0] if clocks else None)
        fixes = drc.apply(mod, lib, todo, tm, se, test_clock, dont_use(ctx.pdk, d))
        new = edit.write(mod)
        g = Graph(parse_verilog(new, d.top, assign_constants=True), lib)
        findings, holds, summary, todo = drc.check(g, clocks, exclude, se, tm, user_holds)
        for f in fixes:
            findings.append({"rule": "fixed", "severity": "info", "what": f["what"], "fix": ", ".join(f["added"])})
        for f in findings:
            if f["severity"] == "error" and f["fix"].startswith("fixable"):
                f["fix"] = "still failing after the test-mode fix"
    else:
        new = add_ports(text, d.top, created)
        if todo:
            for f in findings:
                if f["fix"].startswith("fixable"):
                    f["fix"] += " (extensions.sift.fix is false)" if not fix else " (not applied: test port errors)"
    findings += port_errors
    for p, v in holds.items():
        if p in user_holds and user_holds[p] != v:
            findings.append({"rule": "constraint", "severity": "error",
                             "what": f"constraints.hold.{p} = {user_holds[p]}, but it is a set/reset held at {v}",
                             "fix": ""})
    errors = [f for f in findings if f["severity"] == "error"]
    sdb_ = sdb.new(d)
    tm_used = bool(fixes)
    sdb_["ports"] = {"se": se, "si": [config.port_name(s["pins"]["si"], k) for k in range(n)],
                     "so": [config.port_name(s["pins"]["so"], k) for k in range(n)],
                     "tm": tm if tm_used else None,
                     "created": [nm for _, nm in created], "used": used}
    hold = {**holds, **user_holds}
    if tm_used:
        hold[tm] = 1
    sdb_["constraints"] = {"hold": hold, "mask_outputs": list(s["constraints"]["mask_outputs"]), "clocks": clocks}
    sdb_["drc"] = findings
    sdb_["fixes"] = fixes
    sdb_["flops"] = summary
    sdb_["netlist_before"] = os.path.abspath(src)  # sift_equiv's reference
    with open(ctx.path("sift_drc.json"), "w") as fh:
        json.dump(findings, fh, indent=1)
    _metric_findings(ctx, findings)
    ctx.metrics.update(sift_flops=summary["flops"], sift_scannable=summary["scannable"],
                       sift_excluded=summary["excluded"], sift_ports_created=len(created),
                       sift_fixes=len(fixes), sift_fix_cells=sum(len(f["added"]) for f in fixes))
    ctx.outputs["sift_drc"] = ctx.path("sift_drc.json")
    if errors and p_strict(ctx):
        sdb.save(ctx, sdb_)
        lines = "\n  ".join(f"[{f['rule']}] {f['what']}" + (f" ({f['fix']})" if f["fix"] else "") for f in errors[:20])
        raise RuntimeError(f"sift_prep: {len(errors)} DFT design-rule error(s):\n  {lines}")
    out = ctx.path(f"{d.top}.sift.v")
    parse_verilog(new, d.top, assign_constants=True)  # the result still reads
    with open(out, "w") as fh:
        fh.write(new)
    sdb.save(ctx, sdb_)
    ctx.outputs.update(checkpoint=out, netlist=out)


def p_strict(ctx) -> bool:
    return bool(ctx.params.get("strict", True))


# ------------------------------------------------------------------ sift_scan
@registry.step("sift_scan", requires={"floorplan", "sift_prepared"}, provides={"scan_cells"})
def sift_scan(ctx):
    """Replace flip-flops by scan flip-flops (OpenROAD scan_replace). Instances in extensions.sift.exclude and the
    design's dont_touch instances keep their flip-flops: they are marked dont_touch around the call."""
    s = config.settings(ctx.design)
    if not s["enable"]:
        return
    db_ = sdb.from_ctx(ctx)
    lib = library(ctx)
    before = ops.masters(ctx.session)
    pats = list(s["exclude"]) + list((ctx.design.dont_touch or {}).get("instances") or [])
    keep = sorted(i for i in before if any(fnmatch.fnmatchcase(i, p) for p in pats))
    marked = [i for i in keep]
    changed = ops.set_dont_touch(ctx.session, marked, True)
    try:
        ops.scan_replace(ctx.session)
    finally:
        if changed:
            ops.set_dont_touch(ctx.session, marked, False)
    after = ops.masters(ctx.session)
    replaced, skipped = [], []
    for i, m in after.items():
        c = lib.get(m)
        if c is None or not c.is_flop:
            continue
        if before.get(i) != m and c.scan_pins:
            replaced.append(i)
        elif not c.scan_pins:
            skipped.append({"instance": i, "cell": m,
                            "reason": "excluded" if i in keep else "no scan equivalent chosen by scan_replace"})
    already = [i for i, m in after.items() if lib.get(m) and lib[m].scan_pins and before.get(i) == m]
    db_["scan_cells"] = {"replaced": len(replaced), "already_scan": len(already), "skipped": skipped,
                         "excluded": keep}
    ctx.metrics.update(sift_scan_cells=len(replaced) + len(already), sift_scan_skipped=len(skipped))
    sdb.save(ctx, db_)


# ------------------------------------------------------------------ sift_stitch
@registry.step("sift_stitch", requires={"placed", "scan_cells"}, provides={"scan_chains"}, params=[
    Param("max_chains", "int", None, "most scan chains (default extensions.sift.chains.max; never more)", min=1),
    Param("clock_mixing", "str", None, "no_mix or clock_mix (default extensions.sift.chains.clock_mixing)",
          choices=("no_mix", "clock_mix")),
    Param("rebalance", "bool", None, "scan_opt -rebalance_chains (default extensions.sift.chains.rebalance)"),
    Param("buffer_scan_nets", "bool", True, "buffer the scan-enable, scan-in and scan-out port nets after stitching "
          "(repair_design's one-net repair; off: they wait for a later repair, and timing until then sees the "
          "scan enable driving every scan flop)"),
    Param("scan_max_wire", "float", 400.0, "longest wire left on a buffered scan port net", unit="um", min=1),
])
def sift_stitch(ctx):
    """Stitch the scan flip-flops into chains on the placed design (execute_dft_plan), shorten them (scan_opt), and
    record each chain's order, traced on the netlist, in sift.json."""
    s = config.settings(ctx.design)
    if not s["enable"]:
        return
    db_ = sdb.from_ctx(ctx)
    p = ctx.params
    ports = int(s["chains"]["max"])
    n = int(p.get("max_chains") or ports)
    if n > ports:
        raise ValueError(f"sift_stitch: max_chains {n} but sift_prep made scan ports for {ports} "
                         "(raise extensions.sift.chains.max)")
    mixing = p.get("clock_mixing") or s["chains"]["clock_mixing"]
    rebalance = s["chains"]["rebalance"] if p.get("rebalance") is None else bool(p["rebalance"])
    se, si, so = s["pins"]["se"], s["pins"]["si"], s["pins"]["so"]
    ops.dft_config(ctx.session, n, mixing, se, si, so, s["chains"]["max_length"])
    ops.dft_plan(ctx.session)
    ops.execute_dft_plan(ctx.session)
    ops.scan_opt(ctx.session, rebalance)
    ops.chain_metrics(ctx.session)
    buffers = 0
    if p.get("buffer_scan_nets", True):
        m = getattr(ctx.pdk, "repair_margins", None) or {}
        port_nets = [se, *db_["ports"]["si"], *db_["ports"]["so"]]
        buffers = ops.repair_port_nets(ctx.session, port_nets, float(p.get("scan_max_wire") or 400.0),
                                       m.get("slew", 0), m.get("cap", 0))
    vpath = ctx.path("stitched.v")
    ops.write_verilog(ctx.session, vpath)
    g = Graph.read(vpath, ctx.design.top, library(ctx))
    chains, problems = trace_all(g, db_)
    locs = ops.locations(ctx.session, [c for ch in chains for c in ch["cells"]] + db_["ports"]["si"]
                         + db_["ports"]["so"])
    total = 0.0
    for ch in chains:
        pts = [locs.get(x) for x in [ch["si"], *ch["cells"], ch["so"]] if locs.get(x)]
        ch["wirelength_um"] = round(sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(pts, pts[1:])), 1)
        total += ch["wirelength_um"]
    db_["chains"] = chains
    db_["stitch"] = {"max_chains": n, "clock_mixing": mixing, "rebalance": rebalance, "unused_ports": problems["unused"]}
    sdb.save(ctx, db_)
    lengths = [ch["length"] for ch in chains]
    ctx.metrics.update(sift_chains=len(chains), sift_chain_max_length=max(lengths) if lengths else 0,
                       sift_chain_cells=sum(lengths), sift_scan_wl_um=round(total, 1), sift_scan_buffers=buffers,
                       sift_se_max_fanout=tree_fanout(g, se))
    if problems["errors"]:
        raise RuntimeError("sift_stitch: " + "; ".join(problems["errors"][:10]))
    flops = db_.get("flops", {}).get("scannable")
    scan = sum(lengths)
    if flops is not None and scan < flops:
        ctx.outputs["sift_unchained"] = flops - scan


def tree_fanout(g: Graph, port: str) -> int:
    """The most loads on one net of the buffer/inverter tree a port drives."""
    worst, todo, seen = 0, [g.net(port)], set()
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        loads = g.loads.get(n, [])
        worst = max(worst, len(loads))
        for ld in loads:
            c = g.cell(ld.inst) if ld.inst else None
            if c is not None and (c.is_buffer or c.is_inverter):
                out = [pin for pin in c.outputs]
                for pin in out:
                    nn = g.pin_net(ld.inst, pin)
                    if nn:
                        todo.append(nn)
    return worst


def trace_all(g: Graph, db_: dict) -> tuple[list[dict], dict]:
    """Every chain traced from its scan-in port; ports with nothing attached are reported as unused."""
    so = set(db_["ports"]["so"])
    chains, errors, unused = [], [], []
    for k, si in enumerate(db_["ports"]["si"]):
        r = trace_chain(g, si, so)
        if r["error"] and not r["cells"] and not g.sinks(si):
            unused.append(si)
            continue
        if r["error"]:
            errors.append(r["error"])
            continue
        chains.append({"name": f"chain_{k}", "si": si, "so": r["so"], "length": len(r["cells"]),
                       "cells": r["cells"], "inverted": [i for i, v in enumerate(r["inverted"]) if v]})
    return chains, {"errors": errors, "unused": unused}


# ------------------------------------------------------------------ scores
@registry.score
def sift_shortest_chains(m):
    """Shortest longest chain (shift cycles per pattern), then least scan wiring."""
    if m.get("sift_chain_max_length") is None:
        return None
    return (-m["sift_chain_max_length"], -(m.get("sift_scan_wl_um") or 0))


@registry.score
def sift_best_coverage(m):
    """Highest stuck-at test coverage, then fewest patterns."""
    if m.get("sift_coverage") is None:
        return None
    return (m["sift_coverage"], -(m.get("sift_patterns") or 0))


@registry.score
def sift_least_test_time(m):
    """Fewest shift cycles: (longest chain + 1) x patterns."""
    if m.get("sift_patterns") is None or m.get("sift_chain_max_length") is None:
        return None
    return -(m["sift_chain_max_length"] + 1) * m["sift_patterns"]



@registry.score
def sift_done(m):
    """A SiFT tool step that finished (sipath's auto score knows only its own tool steps): fewer design-rule
    errors first, then fewer replay failures, then higher coverage."""
    return (-(m.get("sift_drc_errors") or 0), -(m.get("sift_replay_failed") or 0), m.get("sift_coverage") or 0.0)
