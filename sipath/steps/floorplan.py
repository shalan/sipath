"""Steps ``floorplan`` (die, rows, pins, pad ring), ``macros`` (hard macro placement) and ``physical``
(power grid, taps, endcaps, supply straps)."""
from __future__ import annotations

from .. import crossings, datapath, power_domains
from ..tools.openroad.ops import db, floorplan as fp_ops, place as place_ops
from ..tools.openroad.power_domains import grid_tcl
from ..tools.openroad.tcl import described
from .common import _via_array, apply_dont_touch, connect_supplies, grid_nets, macro_supply_pins
from .structure import _dp_tap, _snap_box, datapath_check, reabut_all


# ----------------------------------------------------------------------- steps
def floorplan(ctx):
    """Soft macro: floorplan from the given DEF. Die: die box + pad ring."""
    d, s = ctx.design, ctx.session
    if intent := power_domains.resolve(d, ctx.pdk):  # the netlist about to be laid out against the intent
        power_domains.write_record(ctx, intent, "floorplan",
                                   cells=power_domains.check_members(intent, db.instance_names(s)))
        crossings.before_layout(ctx, "floorplan", power_domains.source_netlist(ctx), described(ctx.pdk, d))
    if d.mode == "macro" and d.floorplan_def:
        fp = d.floorplan_def
        if d.harness:  # rows to the used pins far from the core region (netlist linked, no DEF read yet)
            from .. import harness
            h = harness.get(d.harness, d.harness_options)
            used = fp_ops.used_port_names(s)
            path, channels = h.floorplan(ctx.pdk, ctx.path(f"{d.top}.fp.def"), used)
            if channels:
                fp = path
                ctx.outputs["harness_pin_channels"] = [[k, a, b] for k, a, b in channels]
            ctx.metrics["harness_pin_channels"] = len(channels)
        if d.pin_placement:
            from ..pincheck import prepare_template
            fp = prepare_template(ctx)
        fp_ops.floorplan_from_def(s, ctx.pdk, fp)
        if d.harness:  # the frame's user-supply pins (the netlist has no power ports)
            fp_ops.harness_power_pins(s, h.create_power_pins_tcl())
            ctx.metrics["harness_pins_clipped"] = fp_ops.harness_clip_pins(s, h.clip_pins_tcl())  # restored at signoff
            ctx.outputs["harness"] = d.harness
    elif d.mode == "macro":  # die box or utilization; pins at random until placement places them
        fp_ops.floorplan_die(s, ctx.pdk, d)
        from ..pincheck import pin_options
        fp_ops.place_pins(s, ctx.pdk, random=True, options=pin_options(ctx))
        ctx.outputs["auto_pins"] = True
    else:
        from .. import chip
        fp_ops.floorplan_die(s, ctx.pdk, d)
        ctx.outputs["pad_ring"] = chip.pad_ring(ctx)
    rules = d.row_rules or {}
    if rules.get("obstructions") or rules.get("min_width") or (intent and intent.regions):  # rows cut by a box
        from ..macroplace import row_min_width
        width = max(row_min_width(s, ctx.pdk), rules.get("min_width", 0))
        ctx.outputs["row_prune_min_um"] = width
        ctx.metrics["rows_pruned"] = fp_ops.prune_rows(s, round(width * db.dbu(s)))
        if not db.row_count(s):
            raise ValueError("row_rules removed all rows")
    if intent and intent.regions:
        check_row_levels(ctx, intent)
    if d.core_margins or d.core_area or d.row_rules:
        ctx.outputs["core_geometry"] = dict(core_dbu=list(map(int, fp_ops.core_box(s))),
                                            dbu_per_um=db.dbu(s), row_rules=d.row_rules)
    ctx.metrics["rows"] = db.row_count(s)

def macros(ctx):
    """Hard macros: frozen at a location or autoplaced (params: seed, samples)."""
    from .. import chip
    ctx.outputs["macros"] = chip.place_macros(ctx)

def fit_straps(ctx) -> list:
    """The design's core straps; PDK-default straps that do not fit the core
    (a VDD/VSS pair needs offset + pitch/2 + width) are scaled to it: offset
    10 % and pitch 80 % of the core across the straps, recorded in outputs.
    A design's own straps are used as given (pdngen reports a misfit), but
    with pin channels (rows outside the core region, which widen the core)
    their offsets keep them where they are without channels, over the
    region (recorded in outputs)."""
    from dataclasses import replace
    d, s = ctx.design, ctx.session
    if not d.pdn.straps_from_pdk:
        return align_straps(ctx, list(d.pdn.straps))
    dbu = db.dbu(s)
    x0, y0, x1, y1 = (int(v) / dbu for v in fp_ops.core_box(s))
    out, scaled = [], []
    for st in d.pdn.straps:
        vertical = db.layer_is_vertical(s, st.layer)
        span = (x1 - x0) if vertical else (y1 - y0)
        separation = st.pitch / 2 if st.spacing is None else st.width + st.spacing
        if span >= st.offset + separation + 2 * st.width:
            out.append(st)
            continue
        pitch = max(round(span * 0.8, 2), 4 * st.width)
        new = replace(st, pitch=pitch, offset=round(max(span * 0.1, st.width), 2))
        new.validate_pair()
        out.append(new)
        scaled.append({"layer": st.layer, "core_um": round(span, 2), "pitch": [st.pitch, new.pitch],
                       "offset": [st.offset, new.offset]})
    if scaled:
        ctx.outputs["pdn_straps_scaled"] = scaled
    return out

def align_straps(ctx, straps: list) -> list:
    """``straps`` with their offsets from the core origin moved by the
    distance from it to the core region's rows (modulo the pitch), when pin
    channel rows widen the core: the region's grid is then the one it has
    without channels."""
    from dataclasses import replace
    from ..harness import CHANNEL_ROW
    s = ctx.session
    v = fp_ops.channel_rows_and_origins(s, CHANNEL_ROW)
    nchan, cx0, cy0, rx0, ry0, dbu = map(int, v)
    if not nchan or (cx0, cy0) == (rx0, ry0):
        return straps
    out = []
    for st in straps:
        vertical = db.layer_is_vertical(s, st.layer)
        shift = ((rx0 - cx0) if vertical else (ry0 - cy0)) % round(st.pitch * dbu) / dbu
        out.append(replace(st, offset=round((st.offset + shift) % st.pitch, 3)))
    ctx.outputs["pdn_straps_aligned"] = [{"layer": a.layer, "offset": [a.offset, b.offset]}
                                         for a, b in zip(straps, out)]
    return out

def rows_without_tap(ctx) -> list[str]:
    """Rows with no well-tap instance on them (empty without tap cells)."""
    tap = ctx.pdk.tap_cell
    if not tap:
        return []
    return fp_ops.rows_without_tap(ctx.session, tap)

def check_row_levels(ctx, intent) -> None:
    """A region with no row beside it at some level leaves that level empty, and OpenROAD's check_placement then
    miscounts the rows above it: legal cells fail as outside their region, or it dies with "vector"."""
    s = ctx.session
    dbu = db.dbu(s)
    ys = sorted({(r[2], r[4]) for r in place_ops.row_boxes(s)})
    empty = [(top, y) for (_, top), (y, _) in zip(ys, ys[1:]) if y > top]
    if empty:
        from ..macroplace import row_min_width
        height = min(t - y for y, t in ys) / dbu
        need = power_domains.REGION_MARGIN_ROWS * height + row_min_width(s, ctx.pdk)
        raise power_domains.PowerIntentError(
            f"power_domains: no core row from y = {empty[0][0] / dbu:g} to {empty[0][1] / dbu:g} um, beside region "
            f"{intent.regions[0].name}; leave about {need:.0f} um between the region and the core's edge on one side "
            "(OpenROAD keeps six rows free around a region, and a shorter row holds no well tap)")

def region_grids(ctx, intent, straps) -> str:
    """The grids of the power domains with rows of their own (Tcl)."""
    s = ctx.session
    dbu = db.dbu(s)
    core = [int(v) / dbu for v in fp_ops.core_box(s)]
    return grid_tcl(intent, ctx.design, ctx.pdk, straps, core, lambda ly: db.layer_is_vertical(s, ly))

def join_region_grounds(ctx, intent, straps) -> None:
    """The ground straps of each region joined to the core's in line with them. pdngen draws each domain's grid
    alone, with the free rows between them, so a shared return would be in pieces."""
    from .. import powerconnect
    s = ctx.session
    dbu, drawn = db.dbu(s), []
    for x in intent.regions:
        box = [round(v * dbu) for v in x.region]
        for layer in dict.fromkeys(st.layer for st in straps):
            boxes = power_domains.ground_bridges(powerconnect.special_shapes(s, [layer]), box, x.ground, layer,
                                                 db.layer_is_vertical(s, layer))
            if boxes:
                fp_ops.draw_straps(s, x.ground, layer, boxes)
                drawn += [{"domain": x.name, "net": x.ground, "layer": layer, "box_dbu": b} for b in boxes]
    ctx.outputs["power_domain_bridges"] = drawn

def physical(ctx):
    """Datapath structures, hierarchy groups, endcaps + taps, PDN."""
    d, s = ctx.design, ctx.session
    for dp in d.datapaths:
        pl = datapath.place_datapath(s, dp, _dp_tap(ctx))
        ctx.outputs.setdefault("datapaths", {})[dp.name] = len([p for p in pl if not p.tap])
    for g in d.groups:
        if g.kind == "fence":
            box = _snap_box(s, g.box)
            hit = fp_ops.macros_in_box(s, max((m.halo for m in d.macros), default=0), box)
            if hit.strip():
                raise ValueError(f"fence {g.name} overlaps macro(s) {hit} (with halo)")
            n = fp_ops.create_fence(s, g, box)
            ctx.outputs.setdefault("groups", {})[g.name] = {"kind": "fence", "insts": int(n), "box_dbu": box}
        elif g.kind == "cluster":
            n = fp_ops.create_cluster(s, g)
            ctx.outputs.setdefault("groups", {})[g.name] = {"kind": "cluster", "insts": int(n)}
        else:
            raise ValueError(f"unknown group kind {g.kind}")
    intent = power_domains.resolve(d, ctx.pdk)
    if intent and intent.regions:
        check_row_levels(ctx, intent)  # macros have cut rows since the floorplan
        dbu = db.dbu(s)
        for name, n in fp_ops.region_members(s, intent).items():
            box = [round(v * dbu) for v in intent.domains[name].region]
            if hit := fp_ops.macros_in_box(s, max((m.halo for m in d.macros), default=0), box).strip():
                raise ValueError(f"power domain {name}: its region overlaps macro(s) {hit} (with halo); place them "
                                 "elsewhere (location, or keepouts for the autoplacer)")
            ctx.outputs.setdefault("groups", {})[name] = {"kind": "power_domain", "insts": n, "box_dbu": box}
    fp_ops.endcaps_and_taps(s, ctx.pdk)
    if d.datapaths:  # a tap in each structure's tap slots; grid taps under a structure moved past it
        ctx.outputs["datapath_taps"] = reabut_all(ctx)
        datapath_check(ctx, "after tap insertion")
    untapped = rows_without_tap(ctx)
    ctx.metrics["rows_without_tap"] = len(untapped)
    if untapped:
        raise RuntimeError(f"{len(untapped)} row(s) have no well tap (their n-well would float), e.g. "
                           f"{untapped[:5]}; cut rows that short (macroplace.row_min_width)")
    straps = fit_straps(ctx)
    ctx.outputs["pdn_grid"] = dict(straps=[vars(st).copy() for st in straps],
                                   connects=d.pdn.effective_connects(ctx.pdk),
                                   starts_with=d.pdn.starts_with, pin_layers=d.pdn.pin_layers,
                                   from_pdk=d.pdn.straps_from_pdk)
    fp_ops.pdn(s, d, ctx.pdk, straps, region_grids(ctx, intent, straps) if intent else "")
    if intent and intent.regions:
        join_region_grounds(ctx, intent, straps)
    connect_supplies(ctx)
    apply_dont_touch(ctx)  # after the supply hookup, which skips frozen instances
    if d.harness:  # the frame's user-supply pins to the grid
        from .. import powerconnect
        die = db.die_box(s)
        recs = powerconnect.connect_bterms(s, sorted(grid_nets(d)), list(ctx.pdk.layers), die, **_via_array(ctx))
        ctx.outputs["harness_supply_straps"] = recs
        # the frame feeds every supply pin; the grid needs each supply reached once
        reached = {r["net"] for r in recs if r["ok"]}
        missing = sorted(grid_nets(d) - reached)
        ctx.outputs["harness_supply_pins_unreached"] = [r["pin"] for r in recs if not r["ok"]]
        ctx.metrics["harness_supply_straps"] = sum(1 for r in recs if r["ok"])
        if missing:
            raise RuntimeError(f"harness supplies {missing} reach the grid through none of their pins: "
                               f"{[(r['pin'], r.get('why')) for r in recs if r['net'] in missing][:4]}")
    ctx.metrics["taps"] = fp_ops.master_count(s, ctx.pdk.tap_cell)
    ctx.metrics["endcaps"] = fp_ops.endcap_count(s)
    ctx.metrics["rows"] = db.row_count(s)
    supply = {m.inst: macro_supply_pins(s, m.inst) for m in d.macros}
    if supply:
        ctx.outputs["macro_supply_pins"] = supply
        ctx.metrics["macro_supply_pins_unconnected"] = sum(len(v["unconnected"]) for v in supply.values())
    if ctx.pdk.endcap_cell and ctx.metrics["endcaps"] != 2 * ctx.metrics["rows"]:
        raise RuntimeError(f"{ctx.metrics['endcaps']} endcaps for {ctx.metrics['rows']} rows; "
                           "expected one on the left and one on the right of each row")
