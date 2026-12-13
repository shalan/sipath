"""SiFT's netlist and layout steps: sift_prep (tool), sift_scan and sift_stitch (OpenROAD)."""
from __future__ import annotations

import json
import os
import re

from sipath import registry
from sipath.netlist import parse_verilog
from sipath.params import Param

from . import access, config, db as sdb, drc, edit, jtag, libmodel, occ, ops
from .names import any_match
from .netgraph import CONSTS as CONST_NETS, Graph, trace_chain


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
@registry.step("sift_prep", tool=True, score="sift_done", requires={"netlist"}, provides={"netlist", "sift_prepared"}, params=[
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
    if s["boundary_scan"]["enable"]:  # TCK may be in the design's SDC (a harness's pad): it clocks no scan flop
        clocks = [c for c in clocks if c not in set(s["tap"]["pins"].values())]
    se, tm = s["pins"]["se"], s["pins"]["tm"]
    user_holds = dict(s["constraints"]["hold"] or {})
    exclude = list(s["exclude"])
    use_occ = s["at_speed"]["mode"] == "occ"
    slow, asp = s["pins"]["shift_clock"], s["pins"]["at_speed"]
    domains = []
    if use_occ:
        domains = list(s["at_speed"]["domains"] or clocks)
        bad = [c for c in domains if c not in clocks]
        if bad or not domains:
            raise RuntimeError(f"sift_prep: at_speed.domains {bad or domains} are not SDC clock ports of the design "
                               f"({clocks})")
        missing = [occ.out_net(c) for c in domains if occ.out_net(c) not in (d.clock_nets or [])]
        if missing:
            raise RuntimeError(
                f"sift_prep: with at_speed.mode occ the clock trees start at the clock control's outputs: add "
                f"clock_nets: {[occ.out_net(c) for c in domains]} to the design (missing {missing})")
    bscan = None
    if s["boundary_scan"]["enable"]:
        mod, bscan = boundary_scan(ctx, mod, s, clocks, lib, domains)
        text = edit.write(mod)
        g = Graph(parse_verilog(text, d.top, assign_constants=True), lib)
        mod = g.mod
        exclude.append(f"{jtag.PREFIX}*")
        for p, v in jtag.TEST_HOLDS.items():  # the TAP in Test-Logic-Reset, every cell transparent
            user_holds.setdefault(s["tap"]["pins"][p], v)
    virtual = s["access"] == "jtag"  # no test ports: internal nets the TAP drives (sipath_sift.access)
    findings, holds, summary, todo = drc.check(g, clocks, exclude, se, tm, user_holds)
    fix = s["fix"] if ctx.params.get("fix") is None else bool(ctx.params["fix"])
    # test ports
    have = g.mod.port_bits()
    nets = set(g.drivers) | set(g.loads) | set(have)
    n = int(s["chains"]["max"])
    want = [("input", se)]
    want += [("input", config.port_name(s["pins"]["si"], k)) for k in range(n)]
    want += [("output", config.port_name(s["pins"]["so"], k)) for k in range(n)]
    if (todo and fix) or use_occ:
        want.append(("input", tm))
    if use_occ:
        want += [("input", slow), ("input", asp)]
    port_errors, created, used = [], [], []
    for direction, name in want:
        if virtual and name != tm:
            if name in have:
                port_errors.append({"rule": "test_port", "severity": "error",
                                    "what": f"{name} is a port; with access: jtag the test ports are internal nets",
                                    "fix": "set extensions.sift.pins"})
            continue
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
        if bscan and bscan["scan"] and test_clock in clocks and test_clock not in domains:  # behind the SCAN clock
            # mux, so TCK reaches it too (a clock control's mux, inserted below, takes all of the clock's loads)
            test_clock = f"sift_c_{test_clock}"
        fixes = drc.apply(mod, lib, todo, tm, se, test_clock, dont_use(ctx.pdk, d))
        if virtual:  # test mode is the TAP's SCAN select, not a port
            fixes.append(jtag.test_mode_net(mod, lib, tm, dont_use(ctx.pdk, d)))
            created = [c for c in created if c[1] != tm]
        elif bscan and bscan["scan"]:  # under SCAN the test-mode logic is on as well
            fixes.append(jtag.test_mode_or(mod, lib, tm, dont_use(ctx.pdk, d)))
        new = edit.write(mod)
    else:
        if virtual:  # test mode is an internal net (the TAP's SCAN select, below)
            created = [c for c in created if c[1] != tm]
        new = add_ports(text, d.top, created)
    occ_rec = None
    if use_occ and not port_errors:
        from sipath.synth import dont_use as du
        m2 = parse_verilog(new, d.top, assign_constants=True)
        icg = occ.find_icg(lib, du(ctx.pdk, d))
        mux = lib.find("(a&!s)|(b&s)", ["a", "b", "s"], du(ctx.pdk, d))
        if icg is None or mux is None:
            raise RuntimeError("sift_prep: at_speed.mode occ needs a latch-based clock gate and a mux in the library")
        block = occ.synthesize(ctx, len(domains), icg, mux, liberty_files(ctx)[0], du(ctx.pdk, d), ctx.pdk.tie_hi,
                               ctx.pdk.tie_lo, occ.find_clock_buffer(lib, du(ctx.pdk, d)))
        occ_rec = occ.insert(m2, block, domains, slow, tm, se, asp)
        occ_rec["flops"] = occ.count_flops(m2, lib)
        if virtual:  # access: jtag: test mode, the slow clock and at_speed come from the TAP (SCAN, SCAN_AS)
            if not any(f["fix"] == "scan_tm" for f in fixes):
                fixes.append(jtag.test_mode_net(m2, lib, tm, du(ctx.pdk, d)))
            fixes.append(jtag.tap_net(m2, lib, "sift_scan_clk", slow, "slow_buf", f"the clock controls' slow clock "
                                      f"{slow} is the TAP's gated TCK", du(ctx.pdk, d)))
            fixes.append(jtag.tap_net(m2, lib, "sift_scan_as", asp, "as_buf", f"{asp} is the TAP's SCAN_AS select "
                                      "(at-speed capture)", du(ctx.pdk, d)))
        new = edit.write(m2)
        clocks = clocks + [slow]
        user_holds[asp] = 0  # capture on the slow clock: the test view and stuck-at patterns
    if fixes or occ_rec:
        g = Graph(parse_verilog(new, d.top, assign_constants=True), lib)
        if virtual:  # test mode and scan enable (the clock-gate fixes load it) as ports, as the checks see them
            cuts = (tm, se, slow, asp) if occ_rec else (tm, se)
            g = Graph(access.cut(g.mod, lib, [n for n in cuts if access.has_net(g.mod, n)], []), lib)
        findings, holds, summary, todo = drc.check(g, clocks, exclude, se, tm, user_holds)
        for f in fixes:
            findings.append({"rule": "fixed", "severity": "info", "what": f["what"], "fix": ", ".join(f["added"])})
        if occ_rec:
            findings.append({"rule": "fixed", "severity": "info", "what": "on-chip clock control on "
                             f"{', '.join(domains)} (shift clock {slow}, at-speed select {asp})",
                             "fix": f"{occ_rec['cells']} cells, clock trees from "
                             f"{', '.join(x['out'] for x in occ_rec['domains'])}"})
    for f in findings:
        if f["severity"] == "error" and f["fix"].startswith("fixable"):
            if not fix:
                f["fix"] += " (extensions.sift.fix is false)"
            elif port_errors:
                f["fix"] += " (not applied: test port errors)"
            else:
                f["fix"] = "still failing after the test-mode fix"
    findings += port_errors
    for p, v in holds.items():
        if p in user_holds and user_holds[p] != v:
            findings.append({"rule": "constraint", "severity": "error",
                             "what": f"constraints.hold.{p} = {user_holds[p]}, but it is a set/reset held at {v}",
                             "fix": ""})
    if bscan:
        summary["tap_flops"] = sum(1 for i in g.mod.instances if i.name.startswith(jtag.PREFIX)
                                   and (c := lib.get(i.cell)) is not None and c.is_flop)
    errors = [f for f in findings if f["severity"] == "error"]
    sdb_ = sdb.new(d)
    tm_used = bool(fixes) or bool(occ_rec)
    sdb_["ports"] = {"se": se, "si": [config.port_name(s["pins"]["si"], k) for k in range(n)],
                     "so": [config.port_name(s["pins"]["so"], k) for k in range(n)],
                     "tm": tm if tm_used else None,
                     "created": [nm for _, nm in created], "used": used, **({"virtual": True} if virtual else {}),
                     **({"shift_clock": slow, "at_speed": asp} if occ_rec else {})}
    if virtual and tm_used:  # the access view's test-mode port reconnects these (the buffer may not last)
        g_new = Graph(parse_verilog(new, d.top, assign_constants=True), lib)
        sdb_["ports"]["pins"] = {x: access.sinks(g_new, x) for x in ([tm, slow, asp] if occ_rec else [tm])}
    hold = {**holds, **user_holds}
    if tm_used:
        hold[tm] = 1
    sdb_["constraints"] = {"hold": hold, "mask_outputs": list(s["constraints"]["mask_outputs"]), "clocks": clocks}
    if bscan:
        sdb_["jtag"] = bscan
        bsdl = ctx.path(f"{d.top}.bsdl")
        with open(bsdl, "w") as fh:
            fh.write(jtag.bsdl(d.top, [edit.Port(**p) for p in bscan["ports"]], bscan["cells"], bscan["pins"],
                               bscan["idcode"], 1e9 / float(s["tap"]["tck_period"]),
                               linkage=[(nm, dr) for dr, nm in created], scan=bscan["scan"],
                               at_speed=bool(bscan.get("at_speed"))))
        ctx.outputs["sift_bsdl"] = bsdl
        ctx.metrics.update(sift_bsr_cells=len(bscan["cells"]), sift_jtag_instances=bscan["instances"])
    if occ_rec:
        sdb_["occ"] = occ_rec
        exclude.append(f"{occ.PREFIX}*")
        ctx.metrics.update(sift_occ_domains=len(occ_rec["domains"]), sift_occ_cells=occ_rec["cells"])
    sdb_["exclude"] = exclude  # extensions.sift.exclude and SiFT's own (the TAP's and the clock control's flops)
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
    if s["chains"].get("test_time_ms") or s["atpg"].get("estimate"):  # patterns hardly depend on chaining
        sdb_["estimate"] = estimate_patterns(ctx, new, d.top, lib, sdb_)
        ctx.metrics.update(sift_patterns_estimate=sdb_["estimate"]["patterns"])
    out = ctx.path(f"{d.top}.sift.v")
    parse_verilog(new, d.top, assign_constants=True)  # the result still reads
    with open(out, "w") as fh:
        fh.write(new)
    sdb.save(ctx, sdb_)
    ctx.outputs.update(checkpoint=out, netlist=out)


def check_bound(mod, lib, pins: dict, bound: set[str]) -> list[str]:
    """Problems with TAP pins on the design's own port bits: an input must be one nothing loads; tdo and tdo_oeb
    an output driven by nothing, a constant or straight by an input port (a harness's loopback), which SiFT
    then drives instead."""
    dirs = mod.port_bits()
    loads, drivers = set(), {}
    for i in mod.instances:
        c = lib.get(i.cell)
        for p, n in i.conns.items():
            if c is not None and p in c.outputs:
                drivers[n] = i
            else:
                loads.add(n)
    for lhs, rhs in mod.assigns:
        loads.add(rhs)
        drivers[lhs] = rhs
    out = []
    for k, b in pins.items():
        if b not in bound:
            if k == "tdo_oeb":
                out.append(f"tap.pins.tdo_oeb {b} is not a bit of an output port")
            continue
        want = "output" if k in ("tdo", "tdo_oeb") else "input"
        if dirs[b] != want:
            out.append(f"tap.pins.{k} {b} is an {dirs[b]}, the TAP needs an {want}")
        elif want == "input" and b in loads:
            out.append(f"tap.pins.{k} {b} is used by the design")
        elif want == "output" and b in drivers:
            d, seen = drivers[b], {b}
            while isinstance(d, str) and d in drivers and d not in seen:  # through assigns to the real driver
                seen.add(d)
                d = drivers[d]
            if isinstance(d, str):
                ok = d in CONST_NETS or dirs.get(d) == "input"
            else:
                c = lib.get(d.cell)
                ok = c is not None and not any(p for p in d.conns if p not in c.outputs)  # a tie cell
            if not ok:
                out.append(f"tap.pins.{k} {b} is driven by the design's logic")
    return out


def boundary_scan(ctx, mod, s: dict, clocks: list[str], lib, occ_domains=()):
    """The design with SiFT's TAP and a boundary cell on its pins (sipath_sift.jtag): the wrapper synthesized by
    Yosys on the design's library, the core a black box, then merged into one flat module. Returns (module,
    the record for sift.json). ``occ_domains``: clocks that get a clock control (at_speed.mode occ): with the
    chains through JTAG, no SCAN clock mux on them (the clock control's own mux takes TCK, gated, as its slow
    clock) and the TAP has SCAN_AS."""
    from sipath.synth import dont_use
    from sipath.tools import yosys
    d = ctx.design
    pins = {k: v for k, v in s["tap"]["pins"].items() if v}
    have = mod.port_bits()
    nets = {n for i in mod.instances for n in i.conns.values()} | set(mod.wires) | set(have)
    bound = jtag.bound_pins(pins, mod.ports)
    bad = check_bound(mod, lib, pins, bound)
    taken = [p for p in pins.values() if p in nets and p not in bound]
    if taken or bad:
        raise RuntimeError("sift_prep: " + "; ".join(
            bad + ([f"the TAP's ports {taken} are already nets of the design"] if taken else []))
            + " (set extensions.sift.tap.pins)")
    test = {s["pins"]["se"], s["pins"]["tm"], *pins.values()}
    test |= {config.port_name(s["pins"][k], j) for k in ("si", "so") for j in range(int(s["chains"]["max"]))}
    pats = list(s["boundary_scan"]["exclude"] or [])
    # inputs straight to asynchronous set/reset: scan test holds them at the pin; through a cell's mux the
    # design rules would no longer see them as resets (and would gate them with test mode)
    _, resets, _, _ = drc.check(Graph(mod, lib), clocks, list(s["exclude"]), s["pins"]["se"], s["pins"]["tm"], {})
    skip = {p.name for p in mod.ports if p.name in clocks or p.name in test or p.name in resets
            or any_match(p.name, pats)}
    skip |= {b for b in have if any_match(b, pats)} | bound
    ports = list(mod.ports)
    cells = jtag.plan(ports, skip, include=s["boundary_scan"].get("include"))
    scan = None
    if s["access"] in ("both", "jtag"):  # the chains through JTAG: clocks from the TAP, resets inactive under SCAN
        from sipath.synth import dont_use as du
        buf = lib.find("a", ["a"], du(ctx.pdk, d))
        if buf is None:
            raise RuntimeError("sift_prep: no buffer in the library for the TAP's scan return")
        mx = lib.find("(a&!s)|(b&s)", ["a", "b", "s"], du(ctx.pdk, d))
        if mx is None:
            raise RuntimeError("sift_prep: no mux in the library for the clocks under SCAN")
        scan = {"clocks": [c for c in clocks if c in mod.port_bits() and c not in occ_domains],
                "at_speed": bool(occ_domains),
                "resets": {p: int(v) for p, v in resets.items()},
                "buffer": (buf[0].name, buf[1]["a"], buf[2]),
                "mux": (mx[0].name, mx[1]["a"], mx[1]["b"], mx[1]["s"], mx[2])}
        missing = [f"sift_c_{c}" for c in scan["clocks"] if f"sift_c_{c}" not in (d.clock_nets or [])]
        if missing:
            raise RuntimeError(
                f"sift_prep: with the chains through JTAG the clock trees start at the SCAN clock muxes: add "
                f"clock_nets: {[f'sift_c_{c}' for c in scan['clocks']]} to the design (missing {missing})")
    if not cells:
        raise RuntimeError("sift_prep: boundary scan has no pin to put a cell on")
    core = f"{d.top}_sift_core"
    idcode = s["tap"]["idcode_int"]
    files = {k: ctx.path(f"sift_jtag_{k}.v") for k in ("stub", "wrapper", "rtl", "out")}
    with open(files["stub"], "w") as fh:
        fh.write(jtag.stub(core, ports))
    with open(files["wrapper"], "w") as fh:
        fh.write(jtag.wrapper(d.top, core, ports, cells, pins, idcode, scan))
    with open(jtag.RTL) as src, open(files["rtl"], "w") as fh:
        fh.write(src.read())
    std = liberty_files(ctx)[0]
    ys = ctx.path("sift_jtag.ys")
    with open(ys, "w") as fh:
        fh.write(jtag.synth_script(d.top, std, dont_use(ctx.pdk, d), ctx.pdk.tie_hi, ctx.pdk.tie_lo, files))
    yosys.script(ctx, ys, ctx.path("sift_jtag.yosys.log"), ctx.path("sift_jtag.yosys.out"))
    with open(files["out"]) as fh:
        wrap = parse_verilog(fh.read(), d.top)
    merged = jtag.merge(mod, wrap, pins)
    added = sum(1 for i in merged.instances if i.name.startswith(jtag.PREFIX))
    rec = {"pins": pins, "idcode": idcode, "cells": cells, "instances": added,
           "ports": [{"name": p.name, "direction": p.direction, "width": p.width, "lsb": p.lsb} for p in ports],
           "skipped": sorted(skip), "resets": sorted(resets), "scan": bool(scan),
           **({"at_speed": True} if (scan or {}).get("at_speed") else {})}
    return merged, rec


def estimate_patterns(ctx, text: str, top: str, lib, db_: dict) -> dict:
    """Quaigh on the prepared netlist's test view, every flop as if scanned: the pattern count the chains will
    need (the test view does not depend on how the flops are chained)."""
    from . import quaigh
    g = Graph(parse_verilog(text, top, assign_constants=True), lib)
    if access.virtual(db_):  # test mode (and scan enable, if a fix loads it) as ports; no scan port exists yet
        g = Graph(access.cut(g.mod, lib, [n for n in (db_["ports"].get("tm"), db_["ports"]["se"])
                                          if n and access.has_net(g.mod, n)], []), lib)
    pats = db_.get("exclude") or []  # excluded flops (the TAP's) are held constant, not scanned
    order = sorted(i.name for i in g.mod.instances if (c := lib.get(i.cell)) is not None and c.is_flop
                   and not any_match(i.name, pats))
    holds = dict(db_["constraints"]["hold"])
    if db_["ports"]["se"] in g.mod.port_bits():
        holds[db_["ports"]["se"]] = 0
    for c in db_["constraints"]["clocks"]:
        holds.setdefault(c, 0)
    names = {k: f"sift_estimate{ext}" for k, ext in (("cut", ".v"), ("blif", ".blif"), ("ys", ".ys"),
                                                    ("yosys_log", ".yosys.log"), ("yosys_out", ".yosys.out"),
                                                    ("patterns", ".patterns"), ("log", "_atpg.log"))}
    masks = list(db_["constraints"]["mask_outputs"]) + list(db_["ports"]["so"])  # not driven before stitching
    cmap, blif, tv, log, secs = quaigh.atpg(ctx, g, order, holds, masks,
                                            db_["constraints"]["clocks"], liberty_files(ctx)[0], names=names)
    m = quaigh.COVERAGE.findall(log)
    if not m:
        raise RuntimeError(f"sift_prep: no pattern count in Quaigh's output ({ctx.path(names['log'])})")
    out = {"patterns": int(m[-1][0]), "coverage_pct": float(m[-1][3]), "flops": len(order),
           "seconds": round(secs, 1)}
    s = config.settings(ctx.design)["atpg"]
    if s.get("faults", True) and s.get("compact", True) and out["patterns"]:  # as sift_atpg will compact them
        from .faults import compacted_count
        with open(ctx.path(names["cut"])) as fh:
            cut_text = fh.read()
        out["quaigh_patterns"] = out["patterns"]
        out["patterns"] = compacted_count(cut_text, lib, quaigh.blif_ports(blif)[0], quaigh.read_patterns(tv))
    return out


def test_time(patterns: int, length: int, period_ns: float) -> float:
    """Milliseconds to apply ``patterns`` through chains whose longest is ``length``: a load (overlapping the
    previous unload) and a capture per pattern, and the last unload."""
    return (patterns * (length + 1) + length) * period_ns * 1e-6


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
    pats = list(db_.get("exclude") or s["exclude"]) + list((ctx.design.dont_touch or {}).get("instances") or [])
    keep = sorted(i for i in before if any_match(i, pats))
    marked = [i for i in keep]
    changed = ops.set_dont_touch(ctx.session, marked, True)
    try:
        ops.scan_replace(ctx.session)
    finally:
        if changed:
            ops.set_dont_touch(ctx.session, marked, False)
    if (db_.get("jtag") or {}).get("scan"):  # sift_stitch moves the TAP's scan return: keep it until then
        ops.set_dont_touch(ctx.session, [jtag.SCAN_RET], True)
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
    virtual = access.virtual(db_)
    if virtual:  # ports for execute_dft_plan to stitch to; the JTAG hookup makes them internal nets again
        pt = db_["ports"]
        ops.make_ports(ctx.session, [(pt["se"], "input")] + [(x, "input") for x in pt["si"]]
                       + [(x, "output") for x in pt["so"]])
    target = s["chains"].get("test_time_ms")
    choice = None
    if target and not p.get("max_chains"):
        est = (db_.get("estimate") or {}).get("patterns")
        if not est:
            raise ValueError("sift_stitch: chains.test_time_ms needs sift_prep's pattern estimate (run sift_prep "
                             "with the target set)")
        # headroom: the routed netlist's ATPG lands a few patterns off the prepared netlist's
        choice = fewest_chains(ctx.session, ports, mixing, se, si, so, (db_.get("flops") or {}).get("scannable"),
                               -(-est * (100 + ESTIMATE_HEADROOM_PCT) // 100), float(s["replay"]["period"]),
                               float(target))
        choice["estimated_patterns"] = est
        n = choice["chains"]
    max_length = s["chains"]["max_length"]
    if not max_length and n > 1:
        max_length = chain_length(ctx.session, n, mixing, se, si, so, (db_.get("flops") or {}).get("scannable"))
    ops.dft_config(ctx.session, n, mixing, se, si, so, max_length)
    ops.dft_plan(ctx.session)
    ops.execute_dft_plan(ctx.session)
    ops.scan_opt(ctx.session, rebalance)
    ops.chain_metrics(ctx.session)
    vpath = ctx.path("stitched.v")
    lockups = []
    if mixing == "clock_mix":  # chains that cross clock domains: check edge order, latch between clocks
        from sipath.synth import dont_use
        ops.write_verilog(ctx.session, vpath)
        g = Graph.read(vpath, ctx.design.top, library(ctx))
        plan, bad = lockup_plan(g, trace_all(g, db_)[0], db_, dont_use(ctx.pdk, ctx.design))
        if bad:
            raise RuntimeError("sift_stitch: " + "; ".join(bad[:5]))
        lockups = ops.insert_lockups(ctx.session, plan)
    hook = None
    if (db_.get("jtag") or {}).get("scan"):  # the chains behind the TAP's SCAN instruction too
        hook = jtag_hookup(ctx, db_, vpath)
    buffers = 0
    if p.get("buffer_scan_nets", True):
        m = getattr(ctx.pdk, "repair_margins", None) or {}
        port_nets = [se, *db_["ports"]["si"], *db_["ports"]["so"]] + ([hook["net_se"]] if hook and not virtual
                                                                        else [])
        if virtual:  # the ports are disconnected: the nets they were on
            port_nets = list(dict.fromkeys(hook["nets"][x] for x in port_nets if x in hook["nets"]))
        buffers = ops.repair_port_nets(ctx.session, port_nets, float(p.get("scan_max_wire") or 400.0),
                                       m.get("slew", 0), m.get("cap", 0))
    ops.write_verilog(ctx.session, vpath)
    if hook:  # before reading: the access view takes the scan ports' nets from it
        db_.setdefault("stitch", {})["jtag_scan"] = hook
    g = read_view(vpath, ctx.design.top, library(ctx), db_)
    chains, problems = trace_all(g, db_)
    tied = []
    if problems["unused"] and not virtual:  # ports for chains this variant did not make: scan-outs driven low, scan-ins left open
        from sipath.synth import dont_use
        t = library(ctx).tie(0, dont_use(ctx.pdk, ctx.design))
        if t is None:
            raise RuntimeError("sift_stitch: no tie-low cell in the library for the unused scan-outs")
        k = {si_: so_ for si_, so_ in zip(db_["ports"]["si"], db_["ports"]["so"])}
        tied = ops.tie_ports(ctx.session, [k[x] for x in problems["unused"]], t[0].name, t[1])
        ops.write_verilog(ctx.session, vpath)
        g = Graph.read(vpath, ctx.design.top, library(ctx))
        chains, problems = trace_all(g, db_)
    locs = ops.locations(ctx.session, [c for ch in chains for c in ch["cells"]] + db_["ports"]["si"]
                         + db_["ports"]["so"])
    total = 0.0
    for ch in chains:
        # access: jtag: the scan ports are temporary, left wherever the pin placer put them: flop to flop only
        ends = [] if virtual else [ch["si"], ch["so"]]
        pts = [locs.get(x) for x in [*ends[:1], *ch["cells"], *ends[1:]] if locs.get(x)]
        ch["wirelength_um"] = round(sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(pts, pts[1:])), 1)
        total += ch["wirelength_um"]
    if virtual:  # the temporary ports go once the step's timing queries (sipath's metrics too) are done
        gone = [se, *db_["ports"]["si"], *db_["ports"]["so"]]
        ctx.before_save.append(lambda c: ops.drop_ports(c.session, gone))
    db_["chains"] = chains
    db_["stitch"] = {"max_chains": n, "max_length": max_length, "clock_mixing": mixing, "rebalance": rebalance,
                     "unused_ports": problems["unused"], "tied": tied, "lockups": lockups,
                     **({"jtag_scan": hook} if hook else {}),
                     **({"target": choice} if choice else {})}
    sdb.save(ctx, db_)
    lengths = [ch["length"] for ch in chains]
    ctx.metrics.update(sift_chains=len(chains), sift_chain_max_length=max(lengths) if lengths else 0,
                       sift_chain_cells=sum(lengths), sift_scan_wl_um=round(total, 1), sift_scan_buffers=buffers,
                       sift_lockups=len(lockups),
                       sift_se_max_fanout=tree_fanout(g, se))
    if (db_.get("estimate") or {}).get("patterns"):  # for sift_least_test_time among this step's variants
        ctx.metrics["sift_patterns_estimate"] = int(db_["estimate"]["patterns"])
    if problems["errors"]:
        raise RuntimeError("sift_stitch: " + "; ".join(problems["errors"][:10]))
    flops = db_.get("flops", {}).get("scannable")
    scan = sum(lengths)
    if flops is not None and scan < flops:
        ctx.outputs["sift_unchained"] = flops - scan


def read_view(path: str, top: str, lib, db_: dict) -> Graph:
    """The netlist at ``path`` as SiFT's analyses see it: with internal test ports (access: jtag) the access view
    (written next to it as ``<name>.access.v``)."""
    return Graph.read(access.view(path, top, lib, db_, path[:-2] + ".access.v"), top, lib)


def jtag_hookup(ctx, db_: dict, vpath: str) -> dict:
    """Put the stitched chains behind the TAP (ops.jtag_hookup): rising-edge scan flops only, chains in port order
    after the boundary register."""
    from sipath.synth import dont_use
    lib = library(ctx)
    ops.write_verilog(ctx.session, vpath)
    g = Graph.read(vpath, ctx.design.top, lib)
    chains, problems = trace_all(g, db_)
    if problems["errors"]:
        raise RuntimeError("sift_stitch: " + "; ".join(problems["errors"][:5]))
    clocks = set(db_["constraints"].get("clocks") or [])
    holds = {p: v for p, v in (db_["constraints"].get("hold") or {}).items() if p not in clocks}
    holds[db_["ports"]["se"]] = 1
    vals = drc.propagate(g, holds)
    falling = [x for ch in chains for x in ch["cells"] if flop_clock(g, x, vals)["trailing"]]
    if falling:
        raise RuntimeError(f"sift_stitch: the chains through JTAG (extensions.sift.access: both) need rising-edge "
                           f"scan flops; {len(falling)} capture on the falling edge, e.g. {falling[:3]} (use direct)")
    avoid = dont_use(ctx.pdk, ctx.design)
    mx = lib.find("(a&!s)|(b&s)", ["a", "b", "s"], avoid)
    orc = lib.find("a|b", ["a", "b"], avoid)
    la = lib.latch(False, avoid)
    if not (mx and orc and la):
        raise RuntimeError("sift_stitch: the library lacks a mux, an OR or an active-low latch for the JTAG hookup")
    ops.set_dont_touch(ctx.session, [jtag.SCAN_RET], False)  # sift_scan kept it for this
    internal = None
    if access.virtual(db_):  # access: jtag: a buffer, not an OR, on the scan enable; every scan port goes
        pt = db_["ports"]
        internal = [pt["se"], *pt["si"], *pt["so"]]
        b = lib.find("a", ["a"], avoid)
        orc = (b[0], {"a": b[1]["a"], "b": None}, b[2]) if b else None
    hook = ops.jtag_hookup(
        ctx.session, [{"si": ch["si"], "so": ch["so"]} for ch in chains], db_["jtag"]["pins"]["tck"],
        db_["ports"]["se"], jtag.SCAN_RET,
        {"master": mx[0].name, "a0": mx[1]["a"], "a1": mx[1]["b"], "s": mx[1]["s"], "x": mx[2]},
        {"master": la[0].name, "en": la[1], "d": la[2], "q": la[3]},
        {"master": orc[0].name, "a": orc[1]["a"], "b": orc[1]["b"], "x": orc[2]}, jtag.SCAN_PREFIX, internal,
        db_["ports"]["si"], db_["ports"]["so"])
    if internal is not None:  # what the access view reconnects: the stitched netlist's pins, before the hookup
        hook["pins"] = {**{x: access.sinks(g, x) for x in [db_["ports"]["se"], *db_["ports"]["si"]]
                           if x in g.port_dir},
                        **{x: d for x in db_["ports"]["so"] if x in g.port_dir and (d := access.driver(g, x))}}
    return hook


def flop_clock(g: Graph, inst: str, vals: dict) -> dict:
    """A scan flop's clock: its clock pin, where that clock comes from (a port name, else a description), and
    whether it captures on the falling edge of that source's pulse (``trailing``) and of its own pin (``pin_fall``)."""
    from sipath.liberty import parse_function
    c = g.cell(inst)
    tree = parse_function(c.seq.clock)
    neg = tree[0] == "not"
    leaf = tree[1] if neg else tree
    pin = leaf[1] if leaf[0] == "var" else None
    net = g.insts[inst].conns.get(pin) if pin else None
    if net is None:
        return {"pin": pin, "source": None, "trailing": False, "pin_fall": neg}
    kind, what, inv, _ = drc.clock_root(g, net, vals)
    return {"pin": pin, "source": what if kind == "port" else f"{kind}:{what}", "trailing": neg != bool(inv),
            "pin_fall": neg}


def lockup_plan(g: Graph, chains: list[dict], db_: dict, avoid=()) -> tuple[list[dict], list[str]]:
    """Lockup latches for chains that cross clock sources, and the links that cannot shift: a rising-edge flop
    feeding a falling-edge one loses a bit on every shift pulse (the falling edge sees the new value). Between two
    clocks on the same edge, launch and capture coincide and the skew between the clocks decides: a latch that
    closes on the launching flop's edge (on the net at its clock pin) and opens half a cycle later gives the next
    flop the old value whatever the skew; it adds no shift cycle. A falling-edge flop feeding a rising-edge one
    launches half a cycle before the capture already, and a latch there would race the capture as it reopens."""
    clocks = set(db_["constraints"].get("clocks") or [])
    holds = {p: v for p, v in (db_["constraints"].get("hold") or {}).items() if p not in clocks}
    holds[db_["ports"]["se"]] = 1
    vals = drc.propagate(g, holds)
    items, bad, latches = [], [], {}
    for ch in chains:
        info = [flop_clock(g, x, vals) for x in ch["cells"]]
        for k in range(1, len(ch["cells"])):
            p, n = info[k - 1], info[k]
            if not p["trailing"] and n["trailing"]:
                bad.append(f"{ch['name']}: rising-edge {ch['cells'][k - 1]} feeds falling-edge {ch['cells'][k]} "
                           "(falling-edge flops must come first in a chain)")
                continue
            if p["source"] == n["source"] or p["trailing"] != n["trailing"]:
                continue  # one clock; or falling into rising: launched half a cycle before the capture already
            high = p["pin_fall"]  # transparent while the launching flop's clock pin is in its idle phase
            if high not in latches:
                latches[high] = g.lib.latch(high, avoid)
            lt = latches[high]
            if lt is None:
                bad.append(f"no {'active-high' if high else 'active-low'} latch in the library for a lockup")
                continue
            c, en, d, q = lt
            to = ch["cells"][k]
            items.append({"name": f"sift_lockup_{len(items)}", "master": c.name, "en": en, "d": d, "q": q,
                          "from": ch["cells"][k - 1], "clock_pin": p["pin"], "to": to,
                          "si_pin": g.cell(to).scan_pins["si"]})
    return items, bad


ESTIMATE_HEADROOM_PCT = 10  # chains are chosen for 10 % more patterns than sift_prep's estimate


def fewest_chains(session, ports: int, mixing: str, se: str, si: str, so: str, flops, patterns: int,
                  period_ns: float, target_ms: float) -> dict:
    """The fewest chains (at most ``ports``) whose estimated test time meets ``target_ms``, else ``ports``:
    {chains, length, estimate_ms, target_ms, met, patterns}. The time falls as chains are added: searched."""
    def at(n):
        try:
            length = chain_length(session, n, mixing, se, si, so, flops) if n > 1 else None
        except ValueError:  # fewer chains than clock domains under no_mix
            return None
        if length is None:
            length = int(flops or 0)
            ops.dft_config(session, 1, mixing, se, si, so, None, report=False)
            if ops.planned_chains(session) > 1:
                return None
        return length, test_time(patterns, length, period_ns)
    lo, hi, best = 1, ports, None
    top = at(ports)
    if top is None:
        raise ValueError(f"sift_stitch: {ports} chains are fewer than the clock domains under {mixing}")
    best = (ports, *top)
    if top[1] <= target_ms:
        while lo < hi:
            mid = (lo + hi) // 2
            r = at(mid)
            if r is not None and r[1] <= target_ms:
                hi, best = mid, (mid, *r)
            else:
                lo = mid + 1
    n, length, ms = best
    return {"chains": n, "length": length, "estimate_ms": round(ms, 3), "target_ms": target_ms,
            "met": ms <= target_ms, "patterns": patterns}


def chain_length(session, n: int, mixing: str, se: str, si: str, so: str, flops: int | None) -> int:
    """The shortest chain length for which OpenROAD plans at most ``n`` chains (its -max_chains is only a bound:
    without -max_length it makes one chain per clock domain). Each clock domain is split on its own under no_mix,
    so this is searched with OpenROAD's own plan, not computed."""
    def count(length):
        ops.dft_config(session, n, mixing, se, si, so, length, report=False)
        return ops.planned_chains(session)
    hi = int(flops or 0) or 1 << 20
    if count(hi) > n:
        raise ValueError(f"sift_stitch: {count(hi)} clock domains need that many chains under {mixing}, more than "
                         f"max_chains {n} (raise extensions.sift.chains.max, or use clock_mix)")
    lo = max(1, -(-hi // n))
    while lo < hi:
        mid = (lo + hi) // 2
        if count(mid) <= n:
            hi = mid
        else:
            lo = mid + 1
    return lo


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
    hook = (db_.get("stitch") or {}).get("jtag_scan") or {}
    through = {m["inst"]: (m["a0"], m["x"]) for m in hook.get("muxes") or []}
    for k, si in enumerate(db_["ports"]["si"]):
        r = trace_chain(g, si, so, through=through)
        if r["error"] and not r["cells"] and not g.sinks(si):
            unused.append(si)
            continue
        if r["error"]:
            errors.append(r["error"])
            continue
        chains.append({"name": f"chain_{k}", "si": si, "so": r["so"], "length": len(r["cells"]),
                       "cells": r["cells"], "inverted": [i for i, v in enumerate(r["inverted"]) if v],
                       **({"lockups": r["lockups"]} if r.get("lockups") else {})})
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
    """Fewest shift cycles: (longest chain + 1) x patterns. On sift_atpg attempts the patterns are ATPG's; on
    sift_stitch attempts sift_prep's estimate (extensions.sift.atpg.estimate or chains.test_time_ms), without
    which they have no score."""
    pats = m.get("sift_patterns")
    if pats is None:
        pats = m.get("sift_patterns_estimate")
    if pats is None or m.get("sift_chain_max_length") is None:
        return None
    return -(m["sift_chain_max_length"] + 1) * pats



@registry.score
def sift_done(m):
    """The default score of SiFT's tool steps (sift_prep, sift_atpg, sift_replay; sipath's auto score knows
    only its own steps' metrics): fewer design-rule errors first, then fewer replay failures, then higher
    coverage. A flow item's own score still wins."""
    return (-(m.get("sift_drc_errors") or 0), -(m.get("sift_replay_failed") or 0), m.get("sift_coverage") or 0.0)
