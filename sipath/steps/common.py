"""Helpers the steps share: supply connections and checks, reports, design-rule counts, extraction with
wire restore, antenna loops, the timing gate, global routing and the PPA summary."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re

from ..scheduler import LayoutRejected
from ..tools.openroad.ops import db, place as place_ops, power as power_ops, report as report_ops, route as route_ops
from ..tools.openroad.ops.report import PPA_TCL  # noqa: F401 (re-exported)
from ..tools.openroad.session import TclError
from ..tools.openroad.tcl import tcl_parse

log = logging.getLogger("sipath")


def _drt_numbers(transcript: str) -> dict:
    out = {}
    v = re.findall(r"Number of violations = (\d+)", transcript)
    if v:
        out["drc"] = int(v[-1])
    w = re.findall(r"Total wire length = (\d+) um", transcript)
    if w:
        out["wirelength_um"] = int(w[-1])
    vias = re.findall(r"Total number of vias = (\d+)", transcript)
    if vias:
        out["vias"] = int(vias[-1])
    return out

def _orient_xy(o, x, y, X, Y, W, H):
    """Master coords -> design coords (DEF orientation, (X, Y) = placed bbox lower-left)."""
    return {"R0": (X + x, Y + y), "R90": (X + H - y, Y + x), "R180": (X + W - x, Y + H - y),
            "R270": (X + y, Y + W - x), "MX": (X + x, Y + H - y), "MY": (X + W - x, Y + y),
            "MXR90": (X + y, Y + x), "MYR90": (X + H - y, Y + W - x)}[o]

def macro_supply_pins(session, inst) -> dict:
    """Which supply pins of a macro touch a special (PDN) shape of their net
    on the same layer. Pin shapes are transformed from master coordinates."""
    o, bx0, by0, bx1, by1, W, H, pins, nets = db.supply_pin_data(session, inst)
    bx0, by0, bx1, by1, W, H = map(int, (bx0, by0, bx1, by1, W, H))
    nets = dict(zip(nets[0::2], nets[1::2]))
    out = {"connected": [], "unconnected": []}
    for pin, net, shapes in pins:
        hit = False
        for layer, *xy in shapes:
            x0, y0, x1, y1 = map(int, xy)
            (ax, ay), (cx, cy) = _orient_xy(o, x0, y0, bx0, by0, W, H), _orient_xy(o, x1, y1, bx0, by0, W, H)
            r = (min(ax, cx), min(ay, cy), max(ax, cx), max(ay, cy))
            if not (bx0 <= r[0] and r[2] <= bx1 and by0 <= r[1] and r[3] <= by1):
                raise RuntimeError(f"{inst}/{pin}: transformed pin shape {r} outside instance bbox")
            for bl, *bxy in nets.get(net, []):
                b = tuple(map(int, bxy))
                if bl == layer and b[0] < r[2] and b[2] > r[0] and b[1] < r[3] and b[3] > r[1]:
                    hit = True
        out["connected" if hit else "unconnected"].append(f"{pin}->{net}")
    return {k: sorted(v) for k, v in out.items()}

def grid_nets(d) -> set[str]:
    """The nets pdn() builds a grid for: the core's, and the supply of each power domain with its own rows."""
    return {d.net("VDD"), d.net("VSS"), *(d.net(x["supply"]) for x in d.power_domains if x.get("region"))}

def _via_array(ctx) -> dict:
    """Via array pitch and inset (DBU) for drawn supply straps, from the PDK."""
    dbu = db.dbu(ctx.session)
    pd = ctx.pdk.pdn_defaults
    return {"via_pitch": int(round(pd.get("via_pitch", 1.6) * dbu)),
            "via_inset": int(round(pd.get("via_inset", 0.8) * dbu))}

def connect_supplies(ctx):
    """Strap supply tabs pdngen cannot reach to the grid: the supply pads'
    core-side tabs (to the core ring) and macro supply pins left unconnected."""
    from .. import chip, padplan, powerconnect
    d, s = ctx.design, ctx.session
    die = db.die_box(s)
    layers = list(ctx.pdk.layers)
    vias = _via_array(ctx)
    done = []
    if d.mode == "die" and d.pdn.rings and d.pdn.ring_connect_to_pads:
        pads = [x for x in chip.supply_pads(ctx) if x[2] in grid_nets(d)]
        if ctx.pdk.io_supply_rails:
            done += supply_rails(ctx, pads)
            pads = []
        for inst, pin, net in pads:
            done += [dict(r, inst=inst) for r in powerconnect.connect(s, inst, f"^{re.escape(pin)}$", layers, die, **vias)]
    pads_fed = {r["net"] for r in done if r["ok"]}
    for m in d.macros:
        rep = macro_supply_pins(s, m.inst)
        for item in rep["unconnected"]:
            pin, net = item.split("->")
            if net not in grid_nets(d):
                continue
            if getattr(m, "supply_adapter", None):
                done.append(adapt_supply(ctx, m, pin, net, layers, die, vias))
            else:
                done += [dict(r, inst=m.inst) for r in powerconnect.connect(s, m.inst, f"^{re.escape(pin)}$", layers, die, **vias)]
    ctx.outputs["power_connections"] = done
    ctx.metrics["power_straps"] = sum(1 for r in done if r["ok"] and "rail_joined_at" not in r)
    if any(r.get("adapter") for r in done):
        ctx.metrics["power_straps_adapted"] = sum(1 for r in done if r["ok"] and r.get("adapter"))
    failed = [f"{r['inst']}/{r['pin']}" for r in done if not r["ok"]]
    _no_supply_shorts(ctx, layers)
    if failed:  # a required supply tab left off the grid is not a connected design
        ctx.outputs["power_connections_failed"] = failed
        ctx.metrics["power_connections_failed"] = len(failed)
        raise RuntimeError(f"{len(failed)} supply pin(s) reach no grid shape of their net: "
                           + "; ".join(f"{r['inst']}/{r['pin']} ({r['net']}): {r.get('why', [])[:3]}"
                                       for r in done if not r["ok"])[:2000])
    if padplan.feeds_core(d, ctx.pdk) and (missing := sorted({d.net("VDD"), d.net("VSS")} - pads_fed)):
        why = "; ".join(padplan.supply_problems(d, ctx.pdk)) or "no supply pad was strapped to it"
        raise RuntimeError(f"the power grid of {' and '.join(missing)} is joined to no supply pad: {why}")

def supply_rails(ctx, pads) -> list[dict]:
    """One record per core supply on a pad ring whose rails run through every pad: the pads where pdngen joined the
    core ring to the rail (a shape of the net on the pad's own pin). The supply pads feed the rail by abutment."""
    out = []
    for pin, net in dict.fromkeys((pin, net) for _, pin, net in pads):
        at = [p.inst for p in ctx.design.pads
              if f"{pin}->{net}" in macro_supply_pins(ctx.session, p.inst)["connected"]]
        out.append({"inst": at[0] if at else pads[0][0], "pin": pin, "net": net, "ok": bool(at), "rail_joined_at": at,
                    **({} if at else {"why": ["the core ring touches this rail at no pad"]})})
    return out

def adapt_supply(ctx, m, pin, net, layers, die, vias) -> dict:
    """One supply pin of macro ``m`` connected by its supply adapter, and judged: what the adapter added must stay
    in the die and off every macro's obstructions (but on the pin's own metal), and leave the pin touched by its net on the pin's layer
    (powerconnect.judge); an adapter that raises fails the pin. Shorts, the grid and DRC are checked after."""
    from .. import powerconnect, registry
    s = ctx.session
    req = powerconnect.SupplyRequest(s, m.inst, pin, net, layers, die, vias.get("via_pitch", 1600),
                                     vias.get("via_inset", 800), dict(m.supply_adapter_options or {}), m, ctx.pdk)
    before = set(powerconnect.special_shapes(s, layers))
    try:
        rec = registry.resolve_supply_adapter(m.supply_adapter)(req)
    except Exception as e:  # noqa: BLE001 - the pin fails with the adapter's error; the step reports every pin
        rec = {"ok": False, "why": [f"the adapter raised {type(e).__name__}: {e}"]}
    added = [x for x in powerconnect.special_shapes(s, layers) if x not in before]
    blocked = [(x.inst, ly, b) for x in ctx.design.macros for ly, b in powerconnect.obstructions(s, x.inst)]
    connected = f"{pin}->{net}" in macro_supply_pins(s, m.inst)["connected"]
    rec = powerconnect.judge(rec, added, blocked, die, connected, req.pin_shapes)
    return dict(rec, pin=pin, net=net, inst=m.inst, adapter=m.supply_adapter)

def apply_dont_touch(ctx):
    """Freeze the design's ``dont_touch`` cells and nets (after the supply
    hookup, which skips frozen instances). Flags live in the database, so
    every later step and attempt keeps them. A pattern matching nothing fails."""
    spec = ctx.design.dont_touch
    if not spec:
        return
    counts, insts, nets = db.dont_touch(ctx.session, spec, apply=True)
    ctx.outputs["dont_touch"] = {k: [[p, c] for p, c in v] for k, v in counts.items()}
    ctx.metrics["dont_touch_instances"], ctx.metrics["dont_touch_nets"] = len(insts), len(nets)
    empty = [f"{k} {p!r}" for k, v in counts.items() for p, c in v if not c]
    if empty:
        raise ValueError(f"dont_touch patterns match nothing (a rename would unfreeze the design): {empty}")


@contextlib.contextmanager
def antenna_release(ctx):
    """Around repair_antennas: the design's frozen nets released (a diode adds
    a few fF and changes nothing else; ODB-0373 otherwise), frozen again
    after; the frozen nets that got a diode go into ``dont_touch_diodes``."""
    spec = getattr(getattr(ctx, "design", None), "dont_touch", None)
    diode = getattr(getattr(ctx, "pdk", None), "diode_cell", None)
    nets = db.dont_touch(ctx.session, spec, apply=False)[2] if spec and diode else []
    if not nets:
        yield
        return
    before = db.nets_with_master(ctx.session, nets, diode)
    db.set_net_dont_touch(ctx.session, nets, False)
    try:
        yield
    finally:
        db.set_net_dont_touch(ctx.session, nets, True)
        after = db.nets_with_master(ctx.session, nets, diode)
        got = {n: c - before.get(n, 0) for n, c in after.items() if c > before.get(n, 0)}
        if got:
            listed = ctx.outputs.setdefault("dont_touch_diodes", {})
            for n, c in got.items():
                listed[n] = listed.get(n, 0) + c
            ctx.metrics["dont_touch_diode_nets"] = len(listed)


def _no_supply_shorts(ctx, layers):
    """Fail on special wiring of two nets that overlaps or touches (a short
    that DRC does not see and only LVS would)."""
    from .. import powerconnect
    found = powerconnect.shorts(ctx.session, layers)
    ctx.metrics["special_shorts"] = len(found)
    if found:
        raise RuntimeError(f"special wiring shorts {len(found)} net pair(s), e.g. {found[:3]}")

def power_checks(ctx) -> dict:
    """check_power_grid and IR drop for each grid net. With supply terminals
    (die) the grid must reach them; otherwise connectivity is checked without
    terminals and IR uses the top straps as sources."""
    s, out = ctx.session, {}
    from ..tools.openroad.heatmap import _power_net
    from .. import power_domains
    intent = power_domains.resolve(ctx.design, ctx.pdk)
    nets = sorted(grid_nets(ctx.design)) + list(ctx.design.analog_supplies)
    # the core power net last: the IR-drop heatmap shows its solution, and OpenROAD 26Q4 keeps only the last
    # analysis (analyzing another net clears it; WEB-0099 "not populated")
    core = _power_net(ctx)
    nets = [n for n in nets if n != core] + ([core] if core in nets else [])
    for net in nets:
        has_terms = db.net_has_bterms(s, net)
        r = power_ops.check_grid(s, net, has_terms)
        unconnected_inst = re.findall(r"Unconnected instance (\S+)", r.output)
        out[net] = {"connected": r.rc == 0, "unconnected_instances": sorted(set(i.split("/")[0] for i in unconnected_inst)),
                    "unconnected_shapes": len(re.findall(r"PSM-0038", r.output))}
        v = ctx.pdk.voltages
        volt = intent.voltage(net) if intent else None
        if volt is None:
            volt = 0.0 if ctx.design.is_ground(net) else \
                (v["analog"] if net in ctx.design.analog_supplies else v["core"])
        r = power_ops.ir_drop(s, net, volt, has_terms)
        worst = re.findall(r"Worstcase IR drop: ([0-9.eE+-]+) V", r.output)
        avg = re.findall(r"Average IR drop  : ([0-9.eE+-]+) V", r.output)
        out[net]["ir_worst_mV"] = round(float(worst[-1]) * 1000, 4) if worst else None
        out[net]["ir_avg_mV"] = round(float(avg[-1]) * 1000, 4) if avg else None
        if r.rc:
            out[net]["ir_error"] = r.value
    ctx.outputs["power_grid"] = out
    ctx.metrics["grid_connected"] = all(v["connected"] for v in out.values())
    worst = [v["ir_worst_mV"] for v in out.values() if v["ir_worst_mV"] is not None]
    ctx.metrics["ir_worst_mV"] = max(worst) if worst else None
    return out

def follow_clock_roots(nets, single_load, combinational, hops: int = 8) -> tuple[list[str], dict]:
    """Each net followed through cells that are its only load and pass the clock on: a combinational standard
    cell with one output net (a buffer, an inverter, a clock mux, an AND/OR gate). Clock tree synthesis skips a
    net with one sink, so a port that reaches its flops only through a mux would get no tree at all (#222).
    ``single_load(net)``: (instance, master, master type, output nets) or None; ``combinational(master)``.
    Returns (roots in order, without repeats; {net: [instance (master), ...]} for the nets that moved)."""
    roots, moved = [], {}
    for start in nets:
        n, seen, path = start, {start}, []
        for _ in range(hops):
            load = single_load(n)
            if not load:
                break
            inst, master, typ, outs = load
            if not typ.startswith("CORE") or len(outs) != 1 or outs[0] in seen or not combinational(master):
                break
            n = outs[0]
            seen.add(n)
            path.append(f"{inst} ({master})")
        if path:
            moved[start] = path + [n]
        if n not in roots:
            roots.append(n)
    return roots, moved


def clock_nets(ctx) -> list[str]:
    """The nets clock tree synthesis builds trees on: ``clock_nets`` as given, else each clock port's net
    followed to where its clock fans out (``follow_clock_roots``; recorded in ``cts_roots``)."""
    nets = list(ctx.design.clock_nets)
    explicit = bool(nets)
    for p in ([] if nets else ctx.design.clock_ports):
        nets.append(db.clock_port_net(ctx.session, p))
    for n in nets:
        db.require_net(ctx.session, n)
    if not explicit and nets:
        from .. import liberty
        lib = {}

        def combinational(master):
            if master not in lib:
                cells = liberty.query(ctx.session, [master])
                lib[master] = master in cells and cells[master].combinational
            return lib[master]

        nets, moved = follow_clock_roots(nets, lambda n: db.net_single_load(ctx.session, n), combinational)
        if moved:
            ctx.outputs["cts_roots"] = moved
            log.info("cts: clock tree root(s) moved past single-load cells: %s", moved)
    bad = set(nets) & set(ctx.design.analog_nets)
    if bad:
        raise ValueError(f"analog nets cannot be clock nets: {sorted(bad)}")
    return nets

def check_placement(ctx_or_session, design=None):
    """``check_placement`` with one precise exception: DPL's blocked-layer
    check may flag a hard macro that is an endpoint of a frozen analog net
    (the analog wire must land on the macro's own pin). Any standard cell
    flagged, or any other placement violation, fails."""
    s = getattr(ctx_or_session, "session", ctx_or_session)
    d = design or getattr(ctx_or_session, "design", None)
    r = place_ops.check_placement(s)
    if r.rc == 0:
        return []
    failed = re.findall(r"\[WARNING (DPL-\d+)\] (.+?) check failed \((\d+)\)", r.output)
    other = [f for f in failed if f[0] != "DPL-0010"]
    if other or not failed or d is None or not d.analog_nets:
        raise RuntimeError(f"check_placement failed: {r.value}\n" + "\n".join(r.output.strip().splitlines()[-15:]))
    after = r.output.split("Blocked layers check failed", 1)[1].splitlines()[1:]
    flagged = [ln.strip() for ln in after if ln.startswith(" ") and ln.strip()]
    allowed = db.macro_endpoints(s, d.analog_nets)
    bad = [f for f in flagged if f not in allowed]
    if bad or not flagged:
        raise RuntimeError(f"check_placement: blocked layers on {bad or 'unparsed instances'}")
    return flagged

def tie_max_fanout(ctx) -> int:
    ties = sorted({m for m, _ in ctx.pdk.tie_cells()})
    return db.tie_max_fanout(ctx.session, ties)

def reports(ctx, tag: str) -> dict:
    """Timing (setup/hold paths per corner), clock skew and power reports for
    this attempt, written to files next to its checkpoint."""
    s = ctx.session
    files, failed = {}, []
    corners = [c.name for c in ctx.pdk.analysis_corners()]
    power = ("report_power" if len(corners) == 1 else
             "; ".join(f"puts {{== corner {c}}}; report_power -scene {c}" for c in corners))
    with report_ops.loop_cuts(s, getattr(ctx, "design", None)):  # timing_loop_cuts (#44): the reports see the loops cut there
        for name, cmd in (("timing_setup", "report_checks -path_delay max -group_path_count 5 -format full_clock"),
                          ("timing_hold", "report_checks -path_delay min -group_path_count 5 -format full_clock"),
                          ("clock_skew", "report_clock_skew"),
                          ("power", power),
                          ("design_rules", "report_check_types -max_slew -max_capacitance -max_fanout -violators"),
                          ("loops", "check_setup -verbose -loops")):
            f = ctx.path(f"{tag}_{name}.rpt")
            r = report_ops.to_file(s, f, cmd)
            if not (r.rc == 0 and os.path.isfile(f)):
                with open(f, "w") as fh:
                    fh.write(f"{cmd} failed: {r.value}\n")
                failed.append(name)
            files[name] = f
    ctx.outputs.setdefault("reports", {}).update({f"{tag}_{k}": v for k, v in files.items()})
    if failed:
        ctx.outputs[f"{tag}_reports_failed"] = failed
    if "design_rules" in failed:  # no report is not a clean one
        ctx.metrics.update({"drv_slew": None, "drv_cap": None, "drv_fanout": None, "drv_excluded": None,
                            "drv_clean": None})
    else:
        drv = design_rule_counts(ctx, files["design_rules"])
        ctx.metrics.update({k: v for k, v in drv.items() if k not in ("drv_scope", "drv_excluded_by_type",
                                                                    "drv_excluded_pins")})
    ctx.metrics.update(power_metrics(files["power"]))
    if "loops" not in failed:
        from ..signoff import check_setup_loops
        with open(files["loops"]) as fh:
            loops = check_setup_loops(fh.read())
        ctx.metrics["timing_loops"] = len(loops)
        if loops:  # every arrival and slew in the loops' domains depends on where OpenSTA cut them
            ctx.outputs[f"{tag}_timing_loops"] = loops
            log.warning("%s: %d combinational timing loop(s), cut at %s: timing in their domains is unreliable",
                        tag, len(loops), [lp.get("cut") for lp in loops][:4])
    if getattr(ctx, "design", None) is not None:
        from .. import coverage
        stage = "extract" if tag == "signoff" else tag  # the signoff step records its own
        with report_ops.loop_cuts(s, ctx.design):
            coverage.live(ctx, stage, s, ctx.design.sdc, ctx.path(stage))
    return files


def power_metrics(report: str) -> dict:
    """Power from ``report_power`` (one corner, or ``== corner <name>`` sections): the typical corner's (else the
    first's) internal, switching, leakage and total in W, and every corner's total. {} when there is none."""
    import re
    try:
        with open(report, errors="replace") as fh:
            text = fh.read()
    except OSError:
        return {}
    parts = re.split(r"^== corner (\S+)\s*$", text, flags=re.M)
    sections = [("", parts[0])] + list(zip(parts[1::2], parts[2::2]))
    found = {}
    for corner, body in sections:
        m = re.search(r"^Total\s+([-\d.eE+]+)\s+([-\d.eE+]+)\s+([-\d.eE+]+)\s+([-\d.eE+]+)", body, re.M)
        if m:
            found[corner] = [float(x) for x in m.groups()]
    if not found:
        return {}
    pick = next((c for c in found if c.startswith("tt")), next(iter(found)))
    internal, switching, leakage, total = found[pick]
    out = {"power_internal_w": internal, "power_switching_w": switching, "power_leakage_w": leakage,
           "power_total_w": total}
    out.update({f"power_total_w_{c}": v[3] for c, v in found.items() if c})
    return out

def design_rule_counts(ctx, report: str, scope: str = "core") -> dict:
    """Slew / capacitance / fanout violators from ``report_check_types
    -violators``. The PDK limits are standard-cell rules, so by default
    (``scope`` "core") violators on standard-cell pins are counted
    (``drv_*``) and those on IO-ring cells, hard macros and top-level ports
    (bond pads, analog buses) apart in ``drv_excluded``, by master type in
    ``drv_excluded_by_type`` and by pin in ``drv_excluded_pins`` (the first
    50): never dropped silently. ``scope`` "all" counts every violator."""
    if scope not in ("core", "all"):
        raise ValueError(f"drv scope {scope!r}: core or all")
    kinds = {"max slew": "slew", "max capacitance": "cap", "max fanout": "fanout"}
    viol, kind = [], None
    with open(report) as fh:
        for line in fh:
            s_ = line.strip()
            if s_ in kinds:
                kind = kinds[s_]
            elif kind and s_.endswith("(VIOLATED)"):
                viol.append((kind, s_.split()[0]))
    insts = sorted({p.rsplit("/", 1)[0] for _, p in viol if "/" in p})
    types = {}
    if insts:
        types = db.inst_master_types(ctx.session, insts)
    out = {"drv_slew": 0, "drv_cap": 0, "drv_fanout": 0, "drv_excluded": 0, "drv_scope": scope}
    excluded, pins = {}, []
    for k, p in viol:
        t_ = types.get(p.rsplit("/", 1)[0], "PORT") if "/" in p else "PORT"
        if scope == "all" or t_.startswith("CORE"):
            out[f"drv_{k}"] += 1
        else:
            out["drv_excluded"] += 1
            excluded[t_] = excluded.get(t_, 0) + 1
            pins.append({"pin": p, "kind": k, "type": t_})
    out["drv_clean"] = not (out["drv_slew"] or out["drv_cap"] or out["drv_fanout"])
    if excluded:
        out["drv_excluded_by_type"] = excluded
        out["drv_excluded_pins"] = pins[:50]
        ctx.outputs["drv_excluded_by_type"] = excluded
    return out

def _global_route(ctx, script: str, report: str):
    """Run a global route; on congestion (GRT-0116) fail with the congestion
    report summarised (regions, overflow, worst box, nets) instead of a bare
    error. Records ``congested`` / ``grt_overflow`` when it succeeds."""
    from .. import congestion
    rpt = ctx.path(report)
    try:
        route_ops.run_global_route(ctx.session, script, rpt)
    except TclError as e:
        if "GRT-0116" not in str(e):
            raise
        c = congestion.parse(rpt)
        ctx.outputs.setdefault("reports", {})["congestion"] = rpt
        raise RuntimeError(f"global route left congestion: {congestion.describe(c)}; report {rpt}. "
                           "Lower the placement density, try routability-driven placement, or give the router "
                           "more layers / less layer adjustment") from e
    c = congestion.parse(rpt)  # written only when congestion is left
    if c["gcells"]:
        ctx.outputs.setdefault("reports", {})["congestion"] = rpt
    ctx.metrics["congested"] = bool(c["gcells"])
    ctx.metrics["grt_overflow"] = c["overflow"]

def routability_check(ctx, margin: float = 0.0) -> dict:
    """Global route of the placed design with ``-allow_congestion``: overflow
    as a metric (``grt_overflow``, ``grt_congested_gcells``), never a crash.
    ``margin`` reserves that share of every routing layer's capacity on top of
    the configured adjustments (head-room for the PDN, clock and ECOs). Guides
    are cleared afterwards; the checkpoint keeps only the placement."""
    from .. import congestion
    s, d = ctx.session, ctx.design
    route_ops.set_routing_layers(s, d, ctx.pdk, margin=margin)
    rpt = ctx.path("place_congestion.rpt")
    route_ops.global_route_allow_congestion(s, rpt)
    c = congestion.parse(rpt)
    ctx.metrics["grt_overflow"] = c["overflow"]
    ctx.metrics["grt_congested_gcells"] = c["gcells"]
    if c["gcells"]:
        ctx.outputs.setdefault("reports", {})["place_congestion"] = rpt
    ctx.outputs["routability"] = {"margin": margin, **{k: c[k] for k in ("gcells", "overflow", "max", "worst", "nets")}}
    return c

def clock_estimates(kv, typical, views, margin):
    """Normalize each path's setup slack by its launch-to-capture window.

    Raw WNS is still reported. With a single physical clock the sampled
    paths must also explain design WNS, including virtual-clock I/O.
    """
    import math

    def finite(x):
        if x is None or x == "unknown":
            return None
        value = float(x)
        return value if abs(value) < 1e29 else None

    design = {typical: finite(kv.get("wns")), **{c: finite(w) for c, w, _ in kv.get("corners") or []}}
    real = [i for i, c in enumerate(kv.get("clocks") or []) if str(c[3]) in ("0", "false")]
    samples = {}
    for index, view, slack, kind, cycles in kv.get("clock_setup") or []:
        samples.setdefault((int(index), view), []).append((finite(slack), kind, finite(cycles)))
    clocks = []
    for index, (name, period, generated, _) in enumerate(kv.get("clocks") or []):
        period = round(float(period), 6)
        matrix = {}
        for view in views:
            paths = samples.get((index, view), [])
            registers = min((s for s, k, _ in paths if k == "reg" and s is not None), default=None)
            slack = design.get(view) if real == [index] else registers
            achievable = cycles = limiting_slack = None
            if (paths and slack is not None and period > 0
                    and all(s is not None and n is not None and n > 0 for s, _, n in paths)
                    and math.isclose(min(s for s, _, _ in paths), slack, abs_tol=1e-5, rel_tol=1e-5)):
                correction, cycles, limiting_slack = min((s / n, n, s) for s, _, n in paths)
                achievable = round(period - correction, 6)
                if achievable <= 0:
                    achievable = cycles = limiting_slack = None
            matrix[view] = dict(setup_slack_ns=round(slack, 6) if slack is not None else None,
                                register_slack_ns=round(registers, 6) if registers is not None else None,
                                limiting_slack_ns=round(limiting_slack, 6) if limiting_slack is not None else None,
                                limiting_cycles=round(cycles, 6) if cycles is not None else None,
                                achievable_period_ns=achievable,
                                fmax_mhz=round(1000 / achievable, 1) if achievable else None)
        complete = bool(matrix) and all(row["achievable_period_ns"] for row in matrix.values())
        limiting = max(matrix, key=lambda v: matrix[v]["achievable_period_ns"]) if complete else None
        suggested = None
        if limiting and str(generated) in ("0", "false"):
            required = matrix[limiting]["achievable_period_ns"] * (1 + margin)
            suggested = math.ceil(round(required * 100, 8)) / 100
        typ = matrix[typical]
        clocks.append(dict(clock=name, period_ns=period, scope="design" if real == [index] else "registers",
                           by_corner=matrix,
                           achievable_period_ns=typ["achievable_period_ns"], fmax_mhz=typ["fmax_mhz"],
                           limiting_corner=limiting, worst_fmax_mhz=matrix[limiting]["fmax_mhz"] if limiting else None,
                           suggested_period_ns=suggested, suggested_corner=limiting if suggested else None,
                           sdc=f"create_clock -name {name} -period {suggested} ..." if suggested else None))
    return clocks


def ppa_summary(ctx, parasitics: str) -> dict:
    """A first estimate of area, power and timing with the session's parasitics.

    Period estimates are per clock and analysis view (``clock_estimates``).
    Design-wide slacks and power remain separate typical-corner measurements.
    """
    s, p = ctx.session, ctx.params
    typ, multi = ctx.pdk.typical().name, len(ctx.pdk.analysis_corners()) > 1
    v = report_ops.ppa_values(s, typ)
    kv = dict(zip(v[0::2], v[1::2]))
    num = lambda x: (round(float(x), 4) if abs(float(x)) < 1e29 else None)  # noqa: E731
    wns, tns, whs = num(kv["wns"]), num(kv["tns"]), num(kv["whs"])
    corners = {c: {"wns_ns": num(w), "whs_ns": num(h)} for c, w, h in (kv["corners"] or [])}
    clocks = clock_estimates(kv, typ, [c.name for c in ctx.pdk.analysis_corners()],
                             float(p.get("margin", 0.05)))
    pw = report_ops.power(s, typ if multi else None)
    power = {}
    m = re.search(r"^Total\s+([\deE.+-]+)\s+([\deE.+-]+)\s+([\deE.+-]+)\s+([\deE.+-]+)", pw, re.M)
    if m:
        power = dict(zip(("internal_w", "switching_w", "leakage_w", "total_w"), (float(x) for x in m.groups())))
    std, mac, core = float(kv["std_area"]), float(kv["macro_area"]), float(kv["core_area"])
    from ..tools.openroad.checkpoint import parse_metrics
    wl = ctx.metrics.get("wirelength_um")  # routed, when a detailed route ran
    wl_kind = "routed"
    if not wl:
        wl, wl_kind = parse_metrics(db.flow_metrics(s)).get("hpwl_um"), "HPWL"
    res = {"parasitics": parasitics, "corner": typ,
           "area": {"std_cell_um2": round(std, 1), "macro_um2": round(mac, 1), "cells": int(kv["cells"]),
                    "core_um2": round(core, 1), "utilization": round((std + mac) / core, 4) if core else None},
           "timing": {"wns_ns": wns, "tns_ns": tns, "whs_ns": whs, "clocks": clocks,
                      **({"corners": corners} if corners else {})},
           "power": power, "wirelength_um": wl, "wirelength_kind": wl_kind}
    with open(ctx.path("ppa.json"), "w") as f:
        json.dump(res, f, indent=1)
    lines = [f"# PPA (first cut: {parasitics} parasitics, corner {typ})", "",
             f"- area: {res['area']['std_cell_um2']} um2 in {res['area']['cells']} cells"
             + (f", macros {res['area']['macro_um2']} um2" if mac else "")
             + f"; utilization {res['area']['utilization']}",
             f"- timing: WNS {wns} ns, TNS {tns} ns, WHS {whs} ns"]
    lines += [f"- corner {c}: WNS {v['wns_ns']} ns, WHS {v['whs_ns']} ns" for c, v in corners.items()]
    if clocks:
        lines.extend(["", "Estimates assume the clock waveform scales with period. For each reported endpoint, "
                      "subtract slack divided by the launch-to-capture window in cycles from the clock period. "
                      "The longest result sets the estimate. A single clock includes I/O. Multiple clocks cover "
                      "their own registers only. Recheck paths with different exceptions to the same endpoint.", "",
                      "| Clock | Corner | Setup slack (ns) | Register paths (ns) | Limiting slack (ns) | "
                      "Limiting cycles | Estimated period (ns) | Fmax (MHz) |",
                      "|---|---|---:|---:|---:|---:|---:|---:|"])
    for c in clocks:
        for view, sample in c["by_corner"].items():
            cells = [c["clock"], view, *sample.values()]
            lines.append("| " + " | ".join(str(v) if v is not None else "n/a" for v in cells) + " |")
    lines.append("")
    for c in clocks:
        note = (f"suggested `{c['sdc']}` for corner {c['suggested_corner']}"
                + (" (register paths only, check I/O)" if c["scope"] == "registers" else "") if c["sdc"] else
                "no independent period suggestion")
        lines.append(f"- clock {c['clock']}: period {c['period_ns']} ns, {note}")
    if power:
        lines.append(f"- power: total {power['total_w']:.3e} W (internal {power['internal_w']:.3e}, "
                     f"switching {power['switching_w']:.3e}, leakage {power['leakage_w']:.3e})")
    if wl:
        lines.append(f"- wirelength ({wl_kind}): {round(wl)} um")
    with open(ctx.path("ppa.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    ctx.outputs["ppa"] = res
    ctx.outputs.setdefault("reports", {})["ppa"] = ctx.path("ppa.md")
    ctx.metrics.update(ppa_std_area_um2=res["area"]["std_cell_um2"], ppa_utilization=res["area"]["utilization"],
                       ppa_power_w=power.get("total_w"),
                       ppa_fmax_mhz=next((c["fmax_mhz"] for c in clocks if c["scope"] == "design"), None))
    return res

def antenna_loop(ctx, max_rounds: int = 3, tag: str = "antenna") -> int:
    """Repair antennas on the detailed routes and re-route, until clean or
    ``max_rounds``. Updates metrics (drc, antenna_violations, antenna_diodes).

    ``repair_antennas`` deletes the wires of the nets it changes (aes on a sparse die: 185 violating nets,
    261 diodes, 392 nets without wires) and the detailed router routes them again from their guides. Each
    round goes into outputs ``<tag>_log`` (kept when the attempt fails): the violations, the diodes,
    the nets the repair left without wires and those of them without guides, and after the re-route the
    nets still without wires, by name with their guide count (#35: 23 nets the re-route never routed).
    Nets the re-route left without wires get one recovery route (``_recover_unwired``); the round fails
    if any are still without wires after it."""
    s, p = ctx.session, ctx.params
    rounds = 0
    log_rounds = ctx.outputs.setdefault(f"{tag}_log", [])
    while ctx.pdk.diode_cell and ctx.metrics["antenna_violations"] and rounds < max_rounds:
        rounds += 1
        entry = {"round": rounds, "violations": ctx.metrics["antenna_violations"]}
        log_rounds.append(entry)
        with antenna_release(ctx):
            r = route_ops.repair_antennas(s, ctx.pdk.diode_cell, 1)
        m = re.findall(r"Inserted (\d+) diodes", r.output)
        entry["diodes"] = int(m[-1]) if m else 0
        ctx.metrics["antenna_diodes"] = ctx.metrics.get("antenna_diodes", 0) + entry["diodes"]
        cut = db.unwired_nets(s)
        entry["unwired_after_repair"] = len(cut)
        bare = [n for n, g in cut if not g]
        entry["unwired_without_guides"], entry["unwired_without_guides_count"] = bare[:200], len(bare)
        check_placement(ctx)
        from .. import wires
        wires.normalize(s, ctx.path(f"{tag}{rounds}.def"))
        # route every digital net (a previous patch route may have narrowed the
        # router's net list, which would leave the new diode pins unconnected)
        r = route_ops.detailed_route_all_digital(s, ctx.path("drc.rpt"), p.get("iters", 64))
        nums = _drt_numbers(r.output)
        if "drc" not in nums:
            raise RuntimeError("detailed_route reported no violation count")
        ctx.metrics.update(nums)
        if nums["drc"] > p.get("max_drc", 0):
            raise LayoutRejected(f"{nums['drc']} DRC violations after antenna re-route")
        left = db.unwired_nets(s)
        entry["unwired_after_route"] = [[n, g] for n, g in left][:200]
        if left:
            left = _recover_unwired(ctx, entry, left, f"{tag}{rounds}")
        ctx.metrics["unrouted_nets"] = len(left)
        if left:
            raise LayoutRejected(f"{len(left)} nets left unrouted after antenna re-route round {rounds} and its "
                               f"recovery route (net, guides): {left[:8]}; {entry['unwired_after_repair']} were "
                               f"without wires after the repair, {entry['unwired_without_guides_count']} of them "
                               f"without guides")
        ctx.metrics["antenna_violations"] = check_antennas(ctx)
    return rounds

def _recover_unwired(ctx, entry: dict, left: list[tuple[str, int]], name: str) -> list[tuple[str, int]]:
    """#35: the antenna re-route can finish with no DRC violations and still leave nets without wires: the
    detailed router routes from guides and skips a net that has none (a net the repair cut whose guides are
    gone). One recovery in the same session: global route for just those nets, then detailed route
    (``route_nets``). Recorded in the round's ``recovery``; returns the nets still without wires."""
    s, p = ctx.session, ctx.params
    names = [n for n, _ in left]
    options = getattr(getattr(ctx, "design", None), "global_routing", {})
    r = route_ops.route_nets(s, names, ctx.path(f"{name}_recovery_drc.rpt"), p.get("iters", 64),
                             options=options)
    nums = _drt_numbers(r.output)
    if "drc" not in nums:
        raise RuntimeError("detailed_route reported no violation count (antenna recovery route)")
    ctx.metrics.update(nums)
    still = db.unwired_nets(s)
    entry["recovery"] = {"nets": len(names), "drc": nums["drc"], "unwired_after": [[n, g] for n, g in still][:200]}
    ctx.metrics["antenna_recovered_nets"] = ctx.metrics.get("antenna_recovered_nets", 0) + len(names) - len(
        set(names) & {n for n, _ in still})
    if nums["drc"] > p.get("max_drc", 0):
        raise LayoutRejected(f"{nums['drc']} DRC violations after the recovery route of {len(names)} nets the "
                           f"antenna re-route left without wires")
    return still

def _check_unrouted(ctx):
    unrouted = db.unrouted_net_count(ctx.session)
    ctx.metrics["unrouted_nets"] = int(unrouted)
    if int(unrouted):
        raise LayoutRejected(f"{unrouted} nets left unrouted")

def check_antennas(ctx) -> int:
    rpt = ctx.path("antenna.rpt")
    r = route_ops.check_antennas(ctx.session, rpt)
    m = re.findall(r"Found (\d+) net violations", r.output)
    if not m:
        raise RuntimeError("check_antennas reported no violation count")
    ctx.outputs.setdefault("reports", {})["antenna"] = rpt
    return int(m[-1])


def antenna_worst(path: str) -> dict | None:
    """The worst antenna ratio in OpenROAD's ``check_antennas -verbose`` report, as a share of its limit:
    {ratio, net, pin, layer, kind, value, limit}; None when no ratio has a limit. Each "... area ratio: v" is
    followed by its "Required ratio: r (kind)"; r 0 is no limit."""
    best = None
    net = pin = layer = None
    val = None
    with open(path) as fh:
        for ln in fh:
            s = ln.strip()
            if s.startswith("Net:"):
                net = s[4:].strip()
            elif s.startswith("Pin:"):
                pin = s[4:].strip()
            elif s.startswith("Layer:"):
                layer = s[6:].strip()
            elif "area ratio:" in s:
                try:
                    val = float(s.rsplit(":", 1)[1])
                except ValueError:
                    val = None
            elif s.startswith("Required ratio:"):
                m = re.match(r"Required ratio:\s*([\d.]+)\s*\(([^)]*)\)", s)
                if m and val is not None and float(m.group(1)) > 0:
                    lim = float(m.group(1))
                    if best is None or val / lim > best["ratio"]:
                        best = {"ratio": round(val / lim, 4), "net": net, "pin": pin, "layer": layer,
                                "kind": m.group(2).strip(), "value": val, "limit": lim}
                val = None
    return best


def antenna_max_ratio(ctx) -> dict | None:
    """``antenna_worst`` of the current database: a verbose check into a scratch report (every pin on every
    layer: tens of MB on picorv32), parsed and removed."""
    tmp = ctx.path("antenna_verbose.rpt")
    try:
        route_ops.check_antennas(ctx.session, tmp, verbose=True)
        return antenna_worst(tmp) if os.path.isfile(tmp) else None
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)

def timing_met(wns, whs):
    """True/False for the constrained slacks; None when neither setup nor hold has a constrained path."""
    if wns is None and whs is None:
        return None
    return (wns is None or wns >= 0) and (whs is None or whs >= 0)


def _timing_gate(ctx):
    """Record whether setup and hold are met (with the parasitics loaded now): None when no path is constrained
    (nothing was judged, not met); fail when params ``fail_on_violation`` is set and they are not met."""
    m = db.worst_slacks(ctx.session)
    wns, whs = (float(v) if abs(float(v)) < 1e30 else None for v in m)
    met = timing_met(wns, whs)
    ctx.metrics["timing_met"] = met
    if met is False and ctx.params.get("fail_on_violation"):
        raise RuntimeError(f"timing not met after extraction: setup {wns} ns, hold {whs} ns")

def min_area_repair(ctx, tag: str = "route") -> dict:
    """Patch routed islands under their layer's minimum area (sipath.minarea)."""
    from .. import minarea
    r = minarea.repair(ctx, ctx.path(f"{tag}_minarea.def"))
    ctx.outputs[f"{tag}_min_area"] = r
    ctx.metrics["min_area_patches"] = ctx.metrics.get("min_area_patches", 0) + r["patched"]
    ctx.metrics["min_area_unfixed"] = len([b for b in r["blocked"] if "no room" in b])
    if r.get("refused"):
        ctx.outputs[f"{tag}_min_area_refused"] = r["refused"]
    return r

def insert_fillers(ctx, cells=None) -> dict:
    """Filler cells into the empty sites (``cells``, default the PDK's fill list, decaps first); then, for each
    layer the PDK caps (``cells.fill_max_density``), decaps evenly spread over the rows become fill cells until
    the cells cover at most the cap of the die. Decaps draw much more of such a layer than logic does (sky130
    hd li1: decap_12 90%, logic about 50%, fill_1 6%), so a die left mostly empty after repair and filled with
    decaps fails the density deck. A decap swapped out leaves its sites to the fill cells that draw the layer
    below the cap. The cover is the cell LEFs' (pins and obstructions); instances of masters
    the LEFs do not describe (hard macros) count as none. ``fillers`` output, ``cell_density_<layer>``."""
    from .. import lef
    s, pdk = ctx.session, ctx.pdk
    fill = list(cells or pdk.fill_cells)
    route_ops.insert_fillers(s, pdk, fill)
    out = {}
    for layer, cap in (pdk.fill_max_density or {}).items():
        cover = lef.layer_cover(tuple(pdk.cell_lefs), layer)
        x0, y0, x1, y1 = db.die_box(s)
        die = (x1 - x0) * (y1 - y0) / db.dbu(s) ** 2

        def density():
            return sum(n * cover[m][0] * cover[m][1] for m, n in route_ops.master_counts(s).items() if m in cover) / die
        before = after = density()
        low = [c for c in fill if c in cover and cover[c][1] < cap]  # what may replace a decap
        high = [c for c in fill if c in cover and c not in low]
        replaced = 0
        for _ in range(3):  # each pass removes about what the excess needs; rounding may leave a little
            if after <= cap or not low or not high:
                break
            insts = route_ops.instances_of(s, high)
            f_low = max(cover[c][1] for c in low)  # a gap refilled draws at most this
            gain = sum(cover[m][0] * (cover[m][1] - f_low) for _, m in insts)
            if gain <= 0:
                break
            share, acc, picked = min(1.0, (after - cap) * die / gain * 1.02), 0.0, []
            for name, _ in insts:  # by row, then x: every k-th, an even spread
                acc += share
                if acc >= 1.0:
                    acc -= 1.0
                    picked.append(name)
            if not picked:
                picked = [insts[0][0]]
            route_ops.replace_with_fill(s, picked, low)
            replaced += len(picked)
            after = density()
        out[layer] = {"cap": cap, "before": round(before, 4), "after": round(after, 4), "decaps_replaced": replaced,
                      "met": after <= cap}
        ctx.metrics[f"cell_density_{layer}"] = round(after, 4)
    if out:
        ctx.outputs["fillers"] = out
    return out

def run_rcx(ctx, spef: str, def_out: str | None = None, tag: str = "rcx") -> int:
    """OpenRCX (all corners) without losing routing: extraction re-orders each
    net's wire and drops its patches (the router's minimum-area RECTs among
    them), so every net is restored from a DEF written just before and the
    geometry is checked. Returns the number of nets restored."""
    from .. import wires
    s = ctx.session
    before = ctx.path(f"{tag}_before.def")
    route_ops.write_def(s, before)
    route_ops.rcx(s, ctx.pdk, spef)
    n = wires.restore(s, before, ctx.path(f"{tag}_after.def"))
    ctx.metrics["rcx_restored_nets"] = n
    if def_out:
        route_ops.write_def(s, def_out)
    return n

def reconnect_supplies(ctx):
    """Global supply connections again: cells added after the PDN (CTS buffers,
    repair buffers, tie cells, diodes, fillers) get their supply pins on the
    supply nets in the database (DEF, netlists, LVS)."""
    power_ops.global_connect(ctx.session, ctx.design, ctx.pdk)
