"""ECO step: resize and buffer from a selected routed checkpoint.

Ops: ``{"op": "resize", "inst": name, "master": cell}``
     ``{"op": "buffer", "net": name, "master": cell, "loads": [inst/pin...]}``

Sequence: snapshot netlist + locations -> apply ops -> legalize (re-abut
datapaths, keep fences) -> structural equivalence (failure raises, so no
ODB is written) -> collect touched nets (op nets + nets of every moved
instance) -> if touched <= ``max_patch_nets``: rip up and re-route only
those nets; else rip up every digital net and run a full digital route ->
fillers -> RCX -> DEF + SPEF.
"""
from __future__ import annotations

import os

from . import analog, equiv, liberty, steps, wires
from .netlist import read_verilog
from .power_domains import region_names, resolve
from .tools.openroad.ops import db as db_ops
from .tools.openroad.ops import eco as eco_ops
from .tools.openroad.ops import floorplan as fp_ops
from .tools.openroad.ops import place as place_ops
from .tools.openroad.ops import route as route_ops
from .tools.openroad.session import TclError

def _locations(session) -> dict[str, tuple]:
    return eco_ops.locations(session)


def _inst_nets(session, insts) -> set[str]:
    return eco_ops.inst_nets(session, insts)


def check_ops(ops, pdk, design):
    """Refuse an ECO whose op uses a cell the PDK or the design excludes, or one the PDK's dont_use patterns
    keep sizing and CTS from choosing."""
    for op in ops:
        m = op.get("master")
        if m and pdk.excluded(m, [*pdk.dont_use, *design.dont_use]) and m not in design.allow_excluded:
            raise ValueError(f"ECO op {op}: {m} is excluded (known layout problems, PDK or design dont_use)")


def apply_op(session, op: dict) -> set[str]:
    """Apply one op, return the nets it touched."""
    kind = op["op"]
    if kind == "resize":
        nets = _inst_nets(session, [op["inst"]])
        now = eco_ops.resize(session, op["inst"], op["master"])  # replace_cell does nothing when the pins differ
        if now != op["master"]:
            raise RuntimeError(f"resize of {op['inst']} to {op['master']} did not happen (still {now}): "
                               "replace_cell needs a master with the same pins")
        return nets
    if kind == "buffer":
        before = eco_ops.net_names(session)
        eco_ops.insert_buffer(session, op["net"], op["master"], op.get("loads"), op.get("name"))
        after = eco_ops.net_names(session)
        return {op["net"], *(after - before)}
    raise ValueError(f"unknown ECO op {kind!r}")


def _destroy_wires(session, nets=None) -> int:
    return eco_ops.destroy_wires(session, nets)


def _wire_signature(session, path) -> dict[str, tuple]:
    """Per-net routed geometry from a DEF written now."""
    route_ops.write_def(session, path)
    with open(path) as f:
        nets = wires.parse_def_paths(f.read())
    names = sorted({it[1] for i in nets.values() for p in i["paths"] for it in p["items"] if it[0] == "via"})
    flat = eco_ops.via_layers(session, analog.query_via_layers_tcl(names)) if names else []
    vias = {flat[k]: (flat[k + 1], flat[k + 2]) for k in range(0, len(flat), 3)}
    return {n: wires.geometry(i, vias) for n, i in nets.items()}


def _equivalent(session, pre_v, post_v) -> dict:
    """Structural equivalence of two netlists, cells described by the Liberty
    loaded in the session (functions, directions)."""
    before, after = read_verilog(pre_v), read_verilog(post_v)
    lib = liberty.query(session, {i.cell for m in (before, after) for i in m.instances})
    return equiv.check(before, after, lib)


def run_eco(ctx):
    s, d, p = ctx.session, ctx.design, ctx.params
    ops, max_patch = p["ops"], p["max_patch_nets"]
    check_ops(ops, ctx.pdk, d)
    pre_v, post_v = ctx.path("pre_eco.v"), ctx.path("post_eco.v")
    eco_ops.write_verilog(s, pre_v)
    loc0 = _locations(s)
    if d.analog_nets and not analog.is_frozen(s, d.analog_nets):
        # the parent was extracted (analog wiring restored): freeze again so the
        # ECO route cannot rip them up; extract() restores them at the end
        ctx.outputs["analog_shapes"] = analog.freeze_nets(s, d.analog_nets, ctx.path("analog_routed.def"))
        ctx.outputs["analog_def"] = ctx.path("analog_routed.def")
    frozen = list(d.analog_nets) + list(d.analog_supplies)
    analog_before = analog.signature(s, frozen) if frozen else ""
    ctx.outputs["wires_normalized"] = wires.normalize(s, ctx.path("checkpoint.def"))
    sig0 = _wire_signature(s, ctx.path("pre_eco.def"))
    eco_ops.remove_fillers(s)
    touched: set[str] = set()
    for op in ops:
        touched |= apply_op(s, op)
    ctx.outputs["reabut"] = steps.reabut_all(ctx)  # a resized datapath cell re-abuts its row
    if intent := resolve(d, ctx.pdk):  # a new cell named in a power domain's block goes into its rows
        fp_ops.region_members(s, intent)
    place_ops.detailed_placement(s)
    fences = steps.exclusive_regions(d)
    ctx.outputs["fence_evicted"] = steps.enforce_fences(s, fences, supplied=region_names(d))
    steps.check_placement(ctx)
    bad = steps.fence_violations(s, fences)
    if bad:
        raise RuntimeError("fence violations after ECO:\n" + "\n".join(bad[:20]))
    steps.datapath_check(ctx, "after the ECO")
    steps.reconnect_supplies(ctx)

    # equivalence before anything is routed or written
    eco_ops.write_verilog(s, post_v)
    ctx.outputs["equivalence"] = _equivalent(s, pre_v, post_v)

    loc1 = _locations(s)
    moved = {n for n, v in loc1.items() if n in loc0 and loc0[n] != v} | (set(loc1) - set(loc0))
    touched |= _inst_nets(s, moved)
    touched -= set(d.analog_nets)
    ctx.outputs["moved_insts"] = len(moved)
    ctx.outputs["touched_nets"] = len(touched)

    ctx.outputs.update(patch_route(ctx, touched, sig0, analog_before, max_patch, p.get("iters", 64),
                                   p.get("max_drc", 0)))
    steps.insert_fillers(ctx)
    steps.check_placement(ctx)
    steps.extract(ctx)
    for f in (pre_v, post_v):
        if not os.path.getsize(f):
            raise RuntimeError(f"{f} empty")


def patch_route(ctx, touched: set[str], sig0: dict, analog_before: str, max_patch: int, iters: int = 64,
                max_drc: int = 0, tag: str = "", retry_full: bool = False) -> dict:
    """Re-route after a netlist/placement change. ``touched`` nets are ripped
    up and routed alone when there are at most ``max_patch`` of them, else all
    digital wiring is ripped up for a full route. Fails on DRC violations,
    unrouted nets or a changed analog net. ``sig0`` is the routed geometry
    before the change (taken after ``wires.normalize``)."""
    from .scheduler import LayoutRejected
    s, d = ctx.session, ctx.design
    out = {}
    route_ops.set_routing_layers(s, d, ctx.pdk)
    route_ops.set_extension(s, d.global_routing)
    drc = ctx.path(f"drc{tag}.rpt")
    if len(touched) > max_patch:
        out["route_mode"] = "full"
        out["ripped"] = _destroy_wires(s)
        r = eco_ops.route_all_digital(s, drc, iters, d.global_routing)
    else:
        out["route_mode"] = "incremental"
        out["ripped"] = _destroy_wires(s, touched)
        r = eco_ops.route_nets(s, touched, drc, iters, d.global_routing)
    nums = steps._drt_numbers(r.output)
    if "drc" not in nums:
        raise RuntimeError("detailed_route reported no violation count")
    ctx.metrics.update(nums)
    if nums["drc"] > max_drc:
        raise LayoutRejected(f"{nums['drc']} DRC violations after patch route{tag}")
    frozen = list(d.analog_nets) + list(d.analog_supplies)
    if frozen and analog.signature(s, frozen) != analog_before:
        raise RuntimeError("patch route modified frozen analog nets")
    sig1 = _wire_signature(s, ctx.path(f"post_route{tag}.def"))
    # re-routed = wires or vias differ; patch-only differences (the router
    # regenerating its minimum-area RECTs on a net it did not re-route) are not
    def routing(sig):
        return sig[:2] if sig else sig
    changed = {n for n in set(sig0) | set(sig1) if routing(sig0.get(n)) != routing(sig1.get(n))}
    out_patch_only = sorted(n for n in set(sig0) | set(sig1)
                            if n not in changed and sig0.get(n) != sig1.get(n))
    out["nets_rerouted"] = len(changed)
    out["nets_patch_only"] = len(out_patch_only)
    collateral = sorted(changed - touched)
    out["collateral_nets"] = collateral  # neighbours the router ripped up and re-routed
    if out["route_mode"] == "incremental" and len(collateral) > max_patch:
        raise LayoutRejected(f"incremental route re-routed {len(collateral)} nets outside the patch")
    # nets without wiring, with their terminal counts: one terminal needs no wire
    unrouted = eco_ops.unwired_digital(s)
    out["unwired_single_terminal"] = [n for n, i, b in unrouted if int(i) + int(b) < 2]
    unrouted = [(n, int(i), int(b)) for n, i, b in unrouted if int(i) + int(b) >= 2]
    if unrouted:
        msg = (f"{len(unrouted)} nets unrouted after patch route{tag} (net, instance pins, ports): {unrouted[:8]}")
        if out["route_mode"] == "incremental" and retry_full:
            # the detailed router ripped up neighbours that had no global-route guides and could not route
            # them back; a second global route in this process fails (GRT-0229): a fresh attempt routes fully
            from .scheduler import RetryWith
            raise RetryWith({"max_patch_nets": 0}, msg)
        raise LayoutRejected(msg)
    from .minarea import repair as _min_area
    out["min_area"] = _min_area(ctx, ctx.path(f"minarea{tag}.def"))
    return out


def _masters(session) -> dict[str, str]:
    return eco_ops.masters(session)


def _slacks(session):
    v = db_ops.worst_slacks(session)
    return tuple(float(x) if abs(float(x)) < 1e30 else None for x in v)


def patch_limit(session, max_patch: int | None) -> int:
    """Nets a repair may change and still be patched: ``max_patch``, or by
    default a quarter of the digital nets (at least 40). A fixed 40 sent every
    larger repair to a full re-route (aes: ~2,300 s of the post-route step)."""
    if max_patch is not None:
        return int(max_patch)
    n = eco_ops.digital_net_count(session)
    return max(40, n // 4)


def violating_pins(report: str) -> list[str]:
    """The standard-cell pins in ``report_check_types -violators`` output (slew and capacitance sections)."""
    pins, kind = [], None
    with open(report) as f:
        for line in f:
            s_ = line.strip()
            if s_ in ("max slew", "max capacitance", "max fanout"):
                kind = s_
            elif kind in ("max slew", "max capacitance") and s_.endswith("(VIOLATED)") and "/" in s_.split()[0]:
                pins.append(s_.split()[0])
    return pins


def drv_drivers(session, report: str) -> list[tuple[str, str, list[str]]]:
    """(instance, master, liberty cell names) of the drivers of the
    standard-cell pins in ``report_check_types -violators`` output (slew and
    capacitance sections); each driver once."""
    pins = violating_pins(report)
    if not pins:
        return []
    drivers, cells = eco_ops.drv_driver_list(session, pins)
    from .tools.openroad.tcl import tcl_words
    names = sorted(set(tcl_words(cells)))
    return [(*tcl_words(w), names) for w in tcl_words(drivers)]


def upsize(master: str, cells: list[str], excluded=lambda c: False) -> str | None:
    """The next drive strength of ``master`` (same name, larger ``_<n>``
    suffix: ``buf_1`` -> ``buf_2``) among ``cells``, not
    ``excluded``; None at the largest."""
    import re
    m = re.fullmatch(r"(.*_)(\d+)", master)
    if not m:
        return None
    base, n = m.group(1), int(m.group(2))
    up = sorted((int(c[len(base):]), c) for c in cells
                if c.startswith(base) and c[len(base):].isdigit() and int(c[len(base):]) > n and not excluded(c))
    return up[0][1] if up else None


def drv_margins(pdk, s, snapshot: str) -> dict:
    """Temporary report limits and their actual restore values. Only effective global
    PDK-default limits receive margins; custom or absent limits stay untouched.
    Read the evaluated constraints, including Tcl source/conditionals/semicolons.
    """
    import math
    limits = eco_ops.design_limits(s, snapshot)
    m, c, out = pdk.repair_margins or {}, pdk.constraints or {}, {}
    for key, cmd, pct in (("max_transition", "set_max_transition", "slew"),
                          ("max_capacitance", "set_max_capacitance", "cap")):
        actual = limits.get(cmd)
        # OpenSTA stores some limits in single precision and converts library units.
        if (actual is not None and c.get(key) and m.get(pct)
                and math.isclose(actual, c[key], rel_tol=1e-7, abs_tol=0)):
            out[cmd] = (round(actual * (1 - m[pct] / 100), 6), actual)
    return out


def drv_upsize(ctx, report: str) -> list[list[str]]:
    """When any standard-cell pin is over a slew or capacitance limit on
    extracted parasitics: the drivers of nets within the PDK's repair margins
    of the limits (``repair_margins`` slew/cap, as repair_design keeps) one
    drive strength up (``replace_cell``; PDK and design exclusions honoured).
    A pin just under the limit before the patch route is often over it after
    (aes at 10 ns: 17 pins at 0.75-0.78 ns at signoff, none in the report
    sized from). A driver whose cell and its next size differ in function
    class (or whose function is unknown) is left as it is and listed in
    ``drv_unsized``: the equivalence check would reject that resize. A
    driver the design keeps (``dont_touch``) is listed in ``drv_frozen``.
    A driver already at its largest size (a library with one size of enable
    flip-flop: aes at 8 ns kept one violating net through three passes)
    gets a buffer on its violating output nets instead (``insert_buffer``, the
    next size up from the PDK's ``synth_buffer``), listed in ``drv_buffered``
    as [instance, master, net, buffer cell]; a clock buffer of the PDK's CTS
    list, or a PDK without that buffer, is listed in ``drv_unsized`` with no
    target.
    Returns [instance, from, to] per change (to: the buffer cell for a buffer)."""
    import fnmatch
    from .tools.openroad.ops.report import loop_cuts
    s, pdk, d = ctx.session, ctx.pdk, ctx.design
    with loop_cuts(s, d):  # timing_loop_cuts (#44): violators in a loop's domain are found; sizing runs connected
        eco_ops.report_slew_cap_violators(s, report)
        if not drv_drivers(s, report):  # nothing over the limits: no sizing, no patch to disturb the routes
            return []
        tighten = drv_margins(pdk, s, report + ".sdc")
        ctx.outputs["drv_report_limits"] = {cmd: lim for cmd, (lim, _) in tighten.items()}
        eco_ops.report_slew_cap_violators(s, report, tighten)
    pats = list(pdk.dont_use) + list(getattr(d, "dont_use", []) or [])

    def excluded(c):
        return pdk.excluded(c, pats) or any(fnmatch.fnmatchcase(c, p) for p in pats)
    drivers = drv_drivers(s, report)
    picks = [(inst, master, upsize(master, cells, excluded)) for inst, master, cells in drivers]
    largest = [(i, m, cells) for (i, m, n), (_, _, cells) in zip(picks, drivers) if not n]
    picks = [p for p in picks if p[2]]
    frozen = db_ops.dont_touch_insts(s, [i for i, _, _ in picks]) if picks and getattr(d, "dont_touch", None) else set()
    if frozen:  # the design's dont_touch cells keep their size
        listed = ctx.outputs.setdefault("drv_frozen", [])
        listed += [[i, m] for i, m, _ in picks if i in frozen and [i, m] not in listed]
        picks = [p for p in picks if p[0] not in frozen]
    lib = liberty.query(s, {c for _, m, n in picks for c in (m, n)}) if picks else None
    out, unsized = [], []
    for inst, master, new in picks:
        # only a resize the equivalence check can accept: the same function class
        if lib[master].opaque or lib[master].function_class() != lib[new].function_class():
            unsized.append([inst, master, new])
            continue
        eco_ops.replace_with_lib_cell(s, inst, new)
        out.append([inst, master, new])
    if largest:
        frozen_l = (db_ops.dont_touch_insts(s, [i for i, _, _ in largest])
                    if getattr(d, "dont_touch", None) else set())
        buf = _drv_buffer(pdk, largest[0][2], excluded)
        clock = set(getattr(pdk, "cts_buffers", None) or []) | {getattr(pdk, "cts_root_buffer", None)}
        pins = violating_pins(report)
        for inst, master, _ in largest:
            if inst in frozen_l:
                listed = ctx.outputs.setdefault("drv_frozen", [])
                if [inst, master] not in listed:
                    listed.append([inst, master])
                continue
            if not buf or master in clock:
                unsized.append([inst, master, None])
                continue
            for net, _added in eco_ops.buffer_driver_nets(s, inst, buf, pins):
                ctx.outputs.setdefault("drv_buffered", []).append([inst, master, net, buf])
                out.append([inst, master, buf])
    listed = ctx.outputs.setdefault("drv_unsized", []) if unsized else []
    listed += [u for u in unsized if u not in listed]
    return out


def _drv_buffer(pdk, cells: list[str], excluded) -> str | None:
    """The buffer for a driver at its largest size: the next size up from the PDK's synthesis buffer
    (``buf_2`` -> ``buf_4``), else that buffer; None without one."""
    sb = getattr(pdk, "synth_buffer", None)
    base = sb[0] if isinstance(sb, (list, tuple)) and sb else None
    if not base or base not in cells or excluded(base):
        return None
    return upsize(base, cells, excluded) or base


def post_route_repair(ctx, max_iter: int = 2, max_patch: int | None = None, drv_sizing: bool = False,
                      setup_repair: bool = True, *, guarded: bool = False) -> dict:
    """Timing repair on extracted parasitics after detailed routing.

    While setup or hold fails (all corners): repair_timing (resize/buffer only:
    no pin swap, gate cloning or buffer removal, so the structural equivalence
    check applies), legalize, check equivalence, re-route the changed and moved
    instances' nets (``patch_route``), extract again. With ``drv_sizing``,
    also while standard cells see slew or capacitance violations: their nets'
    drivers one drive strength up (``drv_upsize``) in the same round. Stops
    when timing is met (and no driver was sized), nothing changes, after
    ``max_iter`` rounds, or after one re-route (this OpenROAD build's global
    router cannot route twice in one process).

    On a routed design repair_timing re-estimates the nets it changes with
    the incremental global router, rebuilt from the routes; this build can fail
    there when a resized cell's pin leaves its net's guides (aes with the
    typical-corner netlist: GRT-0304, then GRT-0229 with usage 65534), and no
    parasitics source (placement, detailed_routing, guides cleared) keeps the
    resizer from it. The attempt then ends with RetryWith and a fresh one runs
    without post-route timing repair (``rounds: 0``): the step completes and
    signoff judges the timing.

    A setup repair that leaves the worst slack (setup or hold) worse after the
    re-route and extraction than it found it (by more than 1 ps) also ends
    with RetryWith: a fresh attempt runs without setup repair
    (``setup_repair: false``; hold repair and driver sizing still run). The
    sizing's gain on the old routes can be smaller than what re-routing the
    changed nets costs (aes at 3.6 ns: 3,280 cells sized, 10,669 nets
    re-routed, cell area +15%, worst slack -2.32 to -2.67 ns)."""
    from .scheduler import LayoutRejected
    s, d, pdk = ctx.session, ctx.design, ctx.pdk
    history = []
    if max_iter < 1:
        wns, whs = _slacks(s)
        return {"rounds": [{"wns": wns, "whs": whs, "note": "post-route timing repair off (rounds 0)"}]}
    rerouted = setup_ran = False
    max_patch = patch_limit(s, max_patch)
    for it in range(1, max_iter + 1):
        wns, whs = _slacks(s)
        history.append({"wns": wns, "whs": whs})
        timing_met = (wns is None or wns >= 0) and (whs is None or whs >= 0)
        if timing_met and not drv_sizing:
            break
        if rerouted:
            # this global router keeps the previous global_route's edge usage:
            # a second one in the same process fails (GRT-0229, usage 65535)
            history[-1]["note"] = "stopped: one re-route per process (run route_repair again for more)"
            break
        pre_v, post_v = ctx.path(f"pre_repair{it}.v"), ctx.path(f"post_repair{it}.v")
        eco_ops.write_verilog(s, pre_v)
        loc0, m0 = _locations(s), _masters(s)
        frozen = list(d.analog_nets) + list(d.analog_supplies)
        analog_before = analog.signature(s, frozen) if frozen else ""
        upsized = drv_upsize(ctx, ctx.path(f"repair{it}_drv.rpt")) if drv_sizing else []
        if upsized:
            history[-1]["drv_upsized"] = upsized
        elif timing_met:
            history[-1]["note"] = "timing met, no driver to size"
            break
        wires.normalize(s, ctx.path(f"repair{it}_checkpoint.def"))
        sig0 = _wire_signature(s, ctx.path(f"repair{it}_pre.def"))
        # as the ECO path: a parent that went through route_repair is filled (DPL-0038 at 100% utilization
        # when a second pass legalized, aes); route_repair fills again after the repair
        eco_ops.remove_fillers(s)
        if not timing_met:
            # setup: sizing only (post-route setup buffering crashes this OpenROAD build,
            # and perturbs routes most); hold: buffering allowed (hold needs delay cells)
            try:
                eco_ops.repair_timing_routed(s, pdk, setup=setup_repair)
                setup_ran = setup_ran or (setup_repair and wns is not None and wns < 0)
            except TclError as e:
                if "GRT-" in str(e):  # the resizer's incremental global router failed
                    from .scheduler import RetryWith
                    raise RetryWith({"rounds": 0}, "post-route timing repair failed in the incremental global "
                                    f"router: {str(e).splitlines()[0]}") from e
                raise
        steps.reabut_all(ctx)
        place_ops.detailed_placement(s)
        fences = steps.exclusive_regions(d)
        steps.enforce_fences(s, fences, supplied=region_names(d))
        steps.check_placement(ctx)
        bad = steps.fence_violations(s, fences)
        if bad:
            raise LayoutRejected("fence violations after post-route repair:\n" + "\n".join(bad[:20]))
        steps.datapath_check(ctx, "after post-route repair")
        loc1, m1 = _locations(s), _masters(s)
        changed = {n for n in m1 if m0.get(n) != m1[n]}
        moved = {n for n, v in loc1.items() if loc0.get(n) != v}
        if not changed and not moved:
            history[-1]["note"] = "repair_timing changed nothing"
            break
        eco_ops.write_verilog(s, post_v)
        _equivalent(s, pre_v, post_v)
        touched = (_inst_nets(s, changed | moved)) - set(d.analog_nets)
        try:
            r = patch_route(ctx, touched, sig0, analog_before, max_patch, tag=f"_repair{it}", retry_full=True)
        except TclError as e:  # the router itself failed in the patch (e.g. DRT-0206 checkConnectivity)
            if len(touched) <= max_patch:
                from .scheduler import RetryWith
                raise RetryWith({"max_patch_nets": 0}, f"patch route failed: {str(e).splitlines()[0]}") from e
            raise
        rerouted = True
        history[-1].update({"resized_or_added": len(changed), "moved": len(moved), "touched_nets": len(touched),
                            "route_mode": r["route_mode"]})
        steps.run_rcx(ctx, ctx.path("route_rcx.spef"), tag=f"repair{it}_rcx")
    else:
        wns, whs = _slacks(s)
        history.append({"wns": wns, "whs": whs})
    if setup_ran and rerouted and not guarded:
        # The opt-in guard judges both slacks separately after the final route edits.
        before, after = worst_slack(history[0]), worst_slack(history[-1])
        if before is not None and after is not None and after < before - SLACK_TOLERANCE_NS:
            from .scheduler import RetryWith
            raise RetryWith({"setup_repair": False}, f"post-route setup repair left the worst slack worse: "
                            f"{before:.3f} ns before, {after:.3f} ns after the re-route "
                            f"({history[0].get('resized_or_added', 0)} cells sized or added, "
                            f"{history[0].get('touched_nets', 0)} nets re-routed)")
    return {"rounds": history}


SLACK_TOLERANCE_NS = 0.001  # a post-route repair round may not leave the worst slack worse than this


def worst_slack(r: dict) -> float | None:
    """The worse of a repair round's setup and hold slack (None when neither is known)."""
    v = [x for x in (r.get("wns"), r.get("whs")) if x is not None]
    return min(v) if v else None
