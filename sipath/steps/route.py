"""Steps ``route_digital`` (global and detailed routing with repair) and ``route_repair`` (post-route
timing repair on extracted parasitics)."""
from __future__ import annotations

import re

from .. import analog
from ..power_domains import region_names
from ..scheduler import LayoutRejected
from ..tools.openroad import heatmap as heatmaps
from ..tools.openroad.ops import place as place_ops, route as route_ops
from .common import _check_unrouted, _drt_numbers, _global_route, _timing_gate, antenna_loop, antenna_release, check_antennas, check_placement, insert_fillers, min_area_repair, ppa_summary, reconnect_supplies, reports, run_rcx
from .structure import datapath_check, enforce_fences, exclusive_regions, fence_violations, reabut_all


def route_digital(ctx):
    """Global route -> timing repair on global-route parasitics -> global
    route again -> antenna repair -> detailed route -> antenna check -> RCX
    (all corners) -> reports.

    params: detailed (True; off: stop after global routing with a PPA summary),
    iters, max_drc, max_antenna (default 0), pin_access (True),
    repair_after_grt (True), fail_on_violation. Post-route repair and fillers
    are the next step (route_repair)."""
    heatmaps.schedule(ctx, ctx.params.get("heatmaps"))  # collected after the checkpoint is saved
    d, s, p = ctx.design, ctx.session, ctx.params
    frozen = list(d.analog_nets) + list(d.analog_supplies)
    before = analog.signature(s, frozen) if frozen else ""
    route_ops.set_routing_layers(s, d, ctx.pdk)
    options = getattr(d, "global_routing", {})
    if getattr(d, "routing_obstructions", None) or getattr(d, "digital_ndrs", None):
        ctx.outputs["digital_rule_targets"] = route_ops.install_constraints(s, d, ctx.pdk)
        ctx.outputs["routing_obstructions"] = d.routing_obstructions
    route_ops.set_extension(s, options)
    if p.get("pin_access", True):  # as ORFS: pin access points for the global router (and reused by DRT);
        route_ops.pin_access(s)     # the layers come from set_routing_layers (its own options are deprecated)
    _global_route(ctx, route_ops.global_route_digital(ctx.path("congestion.rpt"), options), "congestion.rpt")
    if p.get("repair_after_grt", True):
        # 1.1: repair with global-route parasitics, legalize, then let the global
        # router re-route only what changed (incremental mode)
        if p.get("crash_bundle", False):
            from ..tools.openroad.forensics import pre_repair_bundle
            pre_repair_bundle(ctx, route_ops.global_route_repair_script(ctx.pdk))
        route_ops.repair_on_global_routes(s, ctx.pdk)
        ctx.outputs["reabut_grt"] = reabut_all(ctx)
        place_ops.detailed_placement(s)
        fences = exclusive_regions(d)
        ctx.outputs["fence_evicted_grt"] = enforce_fences(s, fences, supplied=region_names(d))
        check_placement(ctx)
        bad = fence_violations(s, fences)
        if bad:
            raise RuntimeError("fence violations after post-global-route repair:\n" + "\n".join(bad[:20]))
        datapath_check(ctx, "after post-global-route repair")
        _global_route(ctx, route_ops.end_incremental_global_route(ctx.path("congestion.rpt"), options), "congestion.rpt")
    if getattr(d, "digital_ndrs", None):
        route_ops.verify_rules(s, ctx.outputs["digital_rule_targets"])
    if getattr(d, "routing_obstructions", None) or getattr(d, "digital_ndrs", None):
        guide = ctx.path("digital.guide")
        route_ops.write_guides(s, guide)
        ctx.outputs["digital_guide"] = guide
    if not p.get("detailed", True):  # explore: PPA on global-route parasitics, no detailed route
        route_ops.global_route_parasitics(s)
        ctx.metrics["routed"] = "global"
        ppa_summary(ctx, "global routing")
        reports(ctx, "route")
        return
    repair_ant = p.get("antenna_repair", True)
    if ctx.pdk.diode_cell and repair_ant:  # 1.4: antenna repair on the global routes
        with antenna_release(ctx):
            r = route_ops.repair_antennas(s, ctx.pdk.diode_cell, 3)
        m = re.findall(r"Inserted (\d+) diodes", r.output)
        ctx.metrics["antenna_diodes"] = int(m[-1]) if m else 0
        place_ops.detailed_placement(s)
        check_placement(ctx)
    r = route_ops.detailed_route(s, ctx.path("drc.rpt"), p.get("iters", 64))
    after = analog.signature(s, frozen) if frozen else ""
    if before != after:
        raise RuntimeError("digital routing modified frozen analog nets")
    nums = _drt_numbers(r.output)
    if "drc" not in nums:
        raise RuntimeError("detailed_route reported no violation count")
    ctx.metrics.update(nums)
    if p.get("feedback_bins"):
        from ..route_feedback import record
        record(ctx, p["feedback_bins"], nums["drc"])
    if nums["drc"] > p.get("max_drc", 0):
        reason = f"{nums['drc']} DRC violations after detailed routing (see drc.rpt)"
        if p.get("feedback_bins"):
            # Only a completed detailed route refused by the DRC gate may
            # contribute a diagnostic. No failed checkpoint is reusable.
            ctx.outputs["route_drc_rejection"] = nums["drc"]
            ctx.outputs["route_drc_report"] = ctx.path("drc.rpt")
            raise LayoutRejected(reason)
        raise RuntimeError(reason)
    _check_unrouted(ctx)
    ctx.metrics["antenna_violations"] = check_antennas(ctx)
    rounds = antenna_loop(ctx, p.get("antenna_rounds", 3) if repair_ant else 0)
    ctx.metrics["antenna_rounds"] = rounds
    if frozen and analog.signature(s, frozen) != before:
        raise RuntimeError("antenna repair modified frozen analog nets")
    if repair_ant and ctx.metrics["antenna_violations"] > p.get("max_antenna", 0):
        raise RuntimeError(f"{ctx.metrics['antenna_violations']} antenna violations (see antenna.rpt)")
    min_area_repair(ctx)
    if d.digital_ndrs:
        route_ops.verify_rules(s, ctx.outputs["digital_rule_targets"])
    # rank route variants on extracted parasitics, not placement estimates
    run_rcx(ctx, ctx.path("route_rcx.spef"), tag="route_rcx")
    _timing_gate(ctx)
    reports(ctx, "route")
    reconnect_supplies(ctx)  # cells added by this step on the supply nets

def route_repair(ctx):
    """Post-route timing repair on extracted parasitics (1.2), in a fresh
    process: patch routes after many incremental global routes in one process
    can hang this OpenROAD build. Then fillers. params: rounds (2),
    max_patch_nets (a quarter of the signal nets, at least 40), drv_sizing,
    setup_repair, fail_on_violation."""
    s, p = ctx.session, ctx.params
    targets = {}
    if ctx.design.digital_ndrs:
        try:
            targets = ctx.ancestor_output("digital_rule_targets")
        except KeyError:
            targets = {}
        if not targets or any(not targets.get(rule["name"]) for rule in ctx.design.digital_ndrs):
            raise ValueError("missing digital rule assignment evidence: run route_digital before route_repair")
        route_ops.verify_rules(s, targets)
    for k in ("drc", "wirelength_um", "vias"):  # unchanged unless a patch route runs
        if k in (ctx.parent.metrics if ctx.parent else {}):
            ctx.metrics[k] = ctx.parent.metrics[k]
    route_ops.set_routing_layers(s, ctx.design, ctx.pdk)
    route_ops.set_extension(s, ctx.design.global_routing)
    run_rcx(ctx, ctx.path("route_rcx.spef"), tag="repair_rcx")
    if p.get("guard_repair") and p.get("rounds", 2):
        from ..repair_guard import guarded
        guarded(ctx, lambda: _repair(ctx))
    else:
        _repair(ctx)
    _timing_gate(ctx)
    if targets:
        route_ops.verify_rules(s, targets)
        ctx.outputs["digital_rule_targets"] = targets
    reports(ctx, "repair")
    reconnect_supplies(ctx)  # cells added by this step on the supply nets


def _repair(ctx):
    from ..eco import post_route_repair
    s, p = ctx.session, ctx.params
    ctx.outputs["post_route_repair"] = post_route_repair(
        ctx, p.get("rounds", 2), p.get("max_patch_nets"), p.get("drv_sizing", True),
        p.get("setup_repair", True), guarded=p.get("guard_repair", False))
    if ctx.attempt.retry_reason and (p.get("rounds", 2) == 0 or p.get("setup_repair", True) is False):
        # a retry without (setup) repair says why
        ctx.outputs["post_route_repair"]["skipped_because"] = f"{ctx.attempt.retry_of}: {ctx.attempt.retry_reason}"
    _check_unrouted(ctx)
    ctx.metrics["antenna_violations"] = check_antennas(ctx)
    d = ctx.design
    frozen = list(d.analog_nets) + list(d.analog_supplies)
    before = analog.signature(s, frozen) if frozen else ""
    repair_ant = p.get("antenna_repair", True)
    ctx.metrics["antenna_rounds"] = antenna_loop(ctx, p.get("antenna_rounds", 3) if repair_ant else 0,
                                                 "repair_antenna")
    if frozen and analog.signature(s, frozen) != before:
        raise RuntimeError("antenna repair modified frozen analog nets")
    if repair_ant and ctx.metrics["antenna_violations"] > p.get("max_antenna", 0):
        raise LayoutRejected(f"{ctx.metrics['antenna_violations']} antenna violations after post-route repair")
    min_area_repair(ctx, "repair")
    insert_fillers(ctx, p.get("fillers"))
    check_placement(ctx)
