"""Steps ``fill``, ``extract``, ``signoff``, ``views`` (hardened macro views), ``integrate`` (the
wrapper in its frame) and ``ppa`` (explore mode)."""
from __future__ import annotations

import json
import logging
import os
import re

from .. import analog, params
from ..tools.openroad import heatmap as heatmaps
from ..tools.openroad import tcl
from ..tools.openroad.ops import db, finish as finish_ops
from .common import _timing_gate, grid_nets, power_checks, ppa_summary, reports, run_rcx
from .analog_route import analog_coupling

log = logging.getLogger("sipath")


def check_fill_layers(design, pdk, layers):
    """Embedded metal fill must leave the upper routing layers to the parent."""
    if design.is_core or not layers:
        return
    stack = list(pdk.layers)
    top = design.max_route_layer
    if top not in stack:
        raise ValueError(f"embedded macro has no valid top routing layer ({top})")
    forbidden = sorted(set(layers).intersection(stack[stack.index(top) + 1:]))
    if forbidden:
        raise ValueError(f"embedded macro cannot fill {forbidden} above {top}: reserved for the parent")


def fill(ctx):
    """Metal fill: OpenROAD density_fill with the PDK's fill rules
    (signoff.fill_rules), squares on each routing layer kept apart from the
    design's shapes; the signoff density check measures the result. Fill is
    floating metal in the DEF FILLS section, streamed to the PDK's fill
    datatypes. params: layers (default: every layer in the rules for a
    top-level design, else those up to the design's top routing layer), area
    (um; default: the PDK's signoff.fill_area), feol (the PDK's
    transistor-layer fill deck, run by signoff on the GDS). fill_area "die"
    fills the die, each layer kept its rules' space_to_outline from the edge
    (OpenROAD's density_fill reads but does not apply it); "core" (the
    default) fills the core rows' area, density_fill's own default. Block pins and the tech vias
    of special wires (the analog router's) are fill obstructions while it
    runs: density_fill does not see them."""
    s, p = ctx.session, ctx.params
    so = ctx.pdk.signoff or {}
    rules = so.get("fill_rules")
    if not rules:
        raise ValueError(f"PDK {ctx.pdk.name} has no signoff.fill_rules: no metal fill")
    mode = so.get("fill_area", "core")
    if mode not in ("die", "core"):
        raise ValueError(f"PDK {ctx.pdk.name}: signoff.fill_area is {mode!r}, not die or core")
    with open(rules) as f:
        data = json.load(f)
    if p.get("layers"):
        unknown = sorted(set(p["layers"]) - set(data["layers"]))
        if unknown:
            raise ValueError(f"fill.layers {unknown} not in the fill rules ({sorted(data['layers'])})")
        keep = set(p["layers"])
        check_fill_layers(ctx.design, ctx.pdk, keep)
    elif ctx.design.is_core:  # top level: no parent fills the layers above the routing
        keep = set(data["layers"])
    else:  # up to the design's top routing layer: an embedded macro leaves the layers above to its parent
        stack = list(ctx.pdk.layers)
        top = ctx.design.max_route_layer
        keep = {ly for ly in data["layers"] if ly not in stack or top not in stack
                or stack.index(ly) <= stack.index(top)}
    layers = {k: v for k, v in data["layers"].items() if k in keep}
    if p.get("area"):
        runs = [(layers, " ".join(f"{v:g}" for v in p["area"]))]
    elif mode == "die":  # one density_fill per space_to_outline: -area is one box for every layer
        u = db.dbu(s)
        x0, y0, x1, y1 = (v / u for v in db.die_box(s))
        by: dict[float, dict] = {}
        for k, v in layers.items():
            by.setdefault(float(v.get("space_to_outline", 0)), {})[k] = v
        runs = [(group, f"{x0 + o:g} {y0 + o:g} {x1 - o:g} {y1 - o:g}") for o, group in sorted(by.items())
                if x1 - x0 > 2 * o and y1 - y0 > 2 * o]
    else:
        runs = [(layers, None)]
    for i, (group, area) in enumerate(runs):
        path = rules
        if group != data["layers"]:
            path = ctx.path("fill_rules.json" if len(runs) == 1 else f"fill_rules.{i}.json")
            with open(path, "w") as f:
                json.dump({**data, "layers": group}, f, indent=1)
        # The filler can measure clearance from a default-width trace on a wider NDR wire.
        wide = [r["name"] for r in getattr(ctx.design, "digital_ndrs", ())
                if any(layer in group for layer in r.get("width", {}))]
        finish_ops.density_fill(s, path, f" -area {{{area}}}" if area else "",
                                obstruct_unseen=True, ndr_names=wide)
    per = finish_ops.fill_counts(s)
    counts = {per[i]: int(per[i + 1]) for i in range(0, len(per), 2)}
    check_fill_layers(ctx.design, ctx.pdk, counts)
    ctx.outputs["fill"] = counts
    ctx.metrics["fill_shapes"] = sum(counts.values())
    if not counts:
        raise RuntimeError("density_fill inserted no fill")
    if p.get("feol", True) and so.get("feol_fill_deck"):
        # OpenROAD's database has no transistor layers: signoff fills them on the streamed GDS
        ctx.outputs["feol_fill"] = {"area": p.get("area")}

def views(ctx):
    """Hardened-macro views of the signed-off design, in views/ (P2.1): the
    abstract LEF (write_abstract_lef), one timing Liberty per analysis corner
    from the extracted parasitics (write_timing_model, one session per corner:
    ``corner_models``), the GDS and the LVS subcircuit from signoff, the SPEF
    per corner, the netlist with and without supply pins, and macro.yaml: the
    entry a parent design lists under ``macros`` (inst and location left to
    fill in). Each view is checked against the design's ports before the step
    passes. params: corners (default: all analysis corners),
    bloat_occupied_layers (True), check_corner_order (True)."""
    import shutil
    d, s, p = ctx.design, ctx.session, ctx.params
    from ..verdict import layout_source
    # The GDS and signoff report of this layout: from the attempt that wrote the GDS (a timing-only check
    # after it writes none, and its report is not the physical one); a step between that may have changed
    # the layout (fill, an ECO) makes that GDS another layout's (#94, #99)
    source, passed = layout_source(ctx.parent)
    if source is None:
        raise RuntimeError("views need a signed-off GDS (no signoff in the parent chain wrote one)")
    if passed:
        raise RuntimeError(f"views: the layout may have changed after its GDS ({source.id}) in {passed}: run "
                           "signoff again after them")
    so = {"gds": source.outputs["gds"], "signoff": source.outputs.get("signoff")}
    if not os.path.isfile(so["gds"]):
        raise RuntimeError(f"views: the signed-off GDS {so['gds']} ({source.id}) is missing")
    # the GDS and report signoff judged, not a file at their paths since (truncated, replaced) (#104)
    from ..scheduler import artifacts_changed
    damaged = artifacts_changed(source)
    if damaged:
        raise RuntimeError(f"views: the signed-off layout is not the one signoff judged ({damaged}): run signoff "
                           "again")
    # Views of a design that failed signoff are still made (exploration, fail_on_violation: false); the
    # verdict is recorded, in macro.yaml too, and `sipath harden` refuses to publish them. The verdict is every
    # check on this layout: a later partial check (DRC only) does not hide an earlier failure (#104)
    from ..verdict import layout_verdict
    try:
        signed = layout_verdict(ctx.parent)
    except ValueError as exc:
        raise RuntimeError(f"views: {exc}: run signoff again") from exc
    ctx.metrics["views_signoff_passed"] = signed["pass"]
    if not signed["pass"]:
        log.warning("views: made from a design without passing signoff (%s): `sipath harden` will not publish them",
                    signed["failures"] or "no signoff report")
    # Also cover imported checkpoints and custom fill producers.
    if not d.is_core:
        check_fill_layers(d, ctx.pdk, finish_ops.fill_counts(s)[::2])
    out = ctx.path("views")
    os.makedirs(out, exist_ok=True)
    top = d.top
    lef = os.path.join(out, f"{top}.lef")
    finish_ops.write_abstract_lef(s, lef, p.get("bloat_occupied_layers", True))
    if getattr(d, "pin_placement", None) and d.floorplan_def:
        from ..pincheck import interface_check
        interface_check(ctx, lef)
    v, pv = os.path.join(out, f"{top}.v"), os.path.join(out, f"{top}.pwr.v")
    finish_ops.write_netlists(s, v, pv)
    from ..signoff import _current_extraction, _spef_digests
    a = _current_extraction(ctx.parent)
    if a is None:
        raise RuntimeError("views: no extraction for this layout; rerun extraction")
    spefs = a.outputs["spef_corners"]
    damaged = artifacts_changed(a)
    if damaged:
        raise RuntimeError(f"views: the extracted parasitics are not the ones extraction wrote ({damaged}): run "
                           "extraction again")
    _spef_digests(a, spefs)
    names = [c.name for c in ctx.pdk.analysis_corners()]
    corners = list(p.get("corners") or names)
    unknown = sorted(set(corners) - set(names))
    if unknown:
        raise ValueError(f"views.corners {unknown}: not analysis corners ({names})")
    missing = [c for c in corners if not spefs.get(c)]
    if missing:
        raise RuntimeError(f"no extracted SPEF for corners {missing}: the timing views need extract's parasitics")
    libs = corner_models(ctx, corners, spefs, out, top, p.get("check_corner_order", True),
                         p.get("corner_order_skip") or [])
    gds = os.path.join(out, f"{top}.gds")
    shutil.copyfile(so["gds"], gds)
    spef_out = {}
    for c in corners:
        spef_out[c] = os.path.join(out, f"{top}__{c}.spef")
        shutil.copyfile(spefs[c], spef_out[c])
    # the LVS reference of the report whose LVS result stands on this layout, not of the nearest GDS: a DRC-only
    # check after a full signoff streams a GDS and writes no CDL (#104)
    cdl, ref = None, None
    lvs_by = signed["by_check"].get("lvs")
    if lvs_by:
        a = ctx.parent
        while a is not None and a.id != lvs_by:
            a = a.parent
        report = a and (a.outputs or {}).get("signoff")
        ref = os.path.join(os.path.dirname(report), f"{top}.cdl") if report else None
        from ..verdict import signoff_evidence, signoff_failures
        from ..fingerprint import file_hash
        lvs_failed = a is not None and "lvs" in signoff_failures(signoff_evidence(a.outputs, a.metrics) or {})
        if not ref or not os.path.isfile(ref):
            if not lvs_failed:  # a failed LVS may stop before writing it (views then go unpublished)
                raise RuntimeError(f"views: LVS passed in {lvs_by} but its reference netlist {ref} is missing: "
                                   "run signoff again")
            ref = None
        elif not (a.artifacts or {}).get(ref) or file_hash(ref) != a.artifacts[ref]:
            raise RuntimeError(f"views: LVS reference {ref} differs from the evidence recorded by {lvs_by}; "
                               "run signoff again")
    if ref:  # the top subcircuit of signoff's LVS reference (cells come from the PDK)
        with open(ref) as f:
            text = f.read()
        m = re.search(r"^\.SUBCKT\s+" + re.escape(top) + r"\b.*?^\.ENDS\b.*?$", text, re.S | re.M | re.I)
        if not m and not lvs_failed:
            raise RuntimeError(f"views: LVS reference {ref} has no complete .SUBCKT for {top}")
        if m:
            cdl = os.path.join(out, f"{top}.cdl")
            with open(cdl, "w") as f:
                f.write(m.group(0) + "\n")
    # checks: every signal port in the LEF and in each Liberty; supply pins in the LEF
    ports = finish_ops.signal_ports(s)
    with open(lef) as f:
        lef_text = f.read()
    lef_pins = set(re.findall(r"^\s*PIN\s+(\S+)", lef_text, re.M))
    # supply pins: the abstract makes them from the grid's special wires (USE POWER / GROUND)
    supplies = {m.group(1) for m in re.finditer(r"^\s*PIN\s+(\S+)\s*\n(?:(?!\s*END\b).*\n)*?\s*USE\s+(?:POWER|GROUND)\b",
                                                 lef_text, re.M)}
    bad = {"lef_missing_ports": sorted(ports - lef_pins)[:20],
           "lef_missing_supplies": sorted(grid_nets(d) - supplies)}
    for c, f in libs.items():
        with open(f) as fh:
            lib_pins = set(re.findall(r"^\s*pin\s*\(\s*\"?([^\")]+)\"?\s*\)", fh.read(), re.M))
        # a bus pin is written as a bus with its bits inside; plain names otherwise
        gone = sorted(x for x in ports - lib_pins if re.sub(r"\[\d+\]$", "", x) not in lib_pins
                      and x.replace("[", "\\[").replace("]", "\\]") not in lib_pins)
        if gone:
            bad[f"lib_{c}_missing_ports"] = gone[:20]
    bad = {k: x for k, x in bad.items() if x}
    if bad:
        raise RuntimeError(f"hardened views incomplete: {bad}")
    sup_map = {f"^{re.escape(n)}$": n for n in sorted(supplies)}
    rel = os.path.basename  # paths relative to macro.yaml: the directory can be copied as a whole
    lib_map = {c: rel(f) for c, f in libs.items()}
    # also keyed by process (the first corner of each): a parent's other corners (e.g. ss_nom
    # when the views have ss_max) find a model of their process
    for c in ctx.pdk.analysis_corners():
        if c.name in libs and getattr(c, "process", "") and c.process not in lib_map:
            lib_map[c.process] = rel(libs[c.name])
    entry = {"inst": "<instance name>", "lef": rel(lef), "gds": rel(gds), "lib": lib_map,
             "location": None, "supplies": sup_map, **({"cdl": rel(cdl)} if cdl else {"lvs": "blackbox"}),
             # the child's own verdict, for a parent that imports these views (#101)
             "signoff": {"attempt": source.id, "pass": signed["pass"], "checked_by": signed["attempts"],
                         "failures": signed["failures"] or ([] if signed["attempts"] else ["no signoff report"])}}
    import json as _json
    with open(os.path.join(out, "macro.yaml"), "w") as f:
        f.write(f"# {top} hardened by SiPath ({ctx.dir}); a parent design lists it with\n"
                f"#   macros: [{{inst: <name>, views: <this directory>, location: [x, y]}}]\n")
        f.write(_json.dumps({"macros": [entry]}, indent=1) + "\n")  # JSON is YAML
    from ..fingerprint import file_hash
    ctx.outputs["views"] = {"dir": out, "lef": lef, "gds": gds, "lib": libs, "spef": spef_out, "verilog": v,
                            "verilog_pwr": pv, "cdl": cdl, "macro_yaml": os.path.join(out, "macro.yaml"),
                            "supplies": sorted(supplies), "ports": len(ports),
                            # what was written: resume and harden check the files against it (#97)
                            "digests": {n: file_hash(os.path.join(out, n)) for n in sorted(os.listdir(out))
                                        if os.path.isfile(os.path.join(out, n))},
                            "source": source.id}
    ctx.metrics["view_corners"] = len(libs)

def corner_models(ctx, corners: list[str], spefs: dict, out: str, top: str, check_order: bool = True,
                  skip=()) -> dict:
    """One Liberty timing model per corner, each written by an OpenROAD
    session that has that corner alone: the design's checkpoint, the corner's
    Liberty, the SDC and the corner's SPEF. With several corners defined,
    this build's ``write_timing_model -scene`` takes clock-to-output and
    input-to-output delays from every corner, and the header's process,
    voltage and temperature from the first library (#54). Each header is set
    to its corner Liberty's. Then the models are compared: the same arcs in
    each, and no faster corner slower than a slower one on any arc
    (``check_order``), except on arcs with an entry at or below zero and arcs
    whose pin or related pin matches a ``skip`` pattern (#57), which are
    listed."""
    from .. import timing_views
    from ..tools.openroad.session import OpenRoadSession
    from ..tools.run import runner
    by = {c.name: c for c in ctx.pdk.analysis_corners()}
    work = ctx.path("corner_models")
    os.makedirs(work, exist_ok=True)
    odb = os.path.join(work, f"{top}.odb")
    finish_ops.write_db(ctx.session, odb)
    libs = {}
    try:
        for c in corners:
            with OpenRoadSession(os.path.join(work, c), runner(ctx),
                                 timeout=getattr(ctx.session, "timeout", 3600)) as s:
                finish_ops.load_one_corner(s, ctx.pdk, ctx.design, odb, by[c], spefs[c],
                                           getattr(ctx, "job_threads", None))
                libs[c] = os.path.join(out, f"{top}__{c}.lib")
                finish_ops.write_timing_model(s, libs[c], f"{top}__{c}", top)
    finally:  # the sessions' logs stay; the checkpoint copy goes
        if os.path.exists(odb):
            os.remove(odb)
    info = {}
    for c in corners:
        pvt = timing_views.nominal_pvt(by[c].liberty)
        if pvt:
            timing_views.set_nominal_pvt(libs[c], pvt)
        info[c] = {"process": by[c].process, "rc": by[c].rc, "pvt": pvt}
    ctx.outputs["view_corner_pvt"] = {c: v["pvt"] for c, v in info.items()}
    if check_order and len(libs) > 1:
        left_out = []
        problems = timing_views.check_models(libs, info, skip, left_out)
        ctx.metrics["view_model_problems"] = len(problems)
        ctx.metrics["view_model_unordered_arcs"] = len(left_out)
        ctx.outputs["view_model_unordered_arcs"] = left_out
        if left_out:
            log.info("views: %d arc(s) left out of the corner-order check: %s", len(left_out), left_out)
        if problems:
            raise RuntimeError("hardened timing models disagree across corners (views.check_corner_order: false "
                               f"skips this check): {problems[:6]}")
    return libs


def _wrapper_source(parent, *, powered=False):
    """Resolve one intact wrapper revision before staging anything for either tool."""
    from ..scheduler import artifacts_changed
    from ..verdict import layout_source
    source, edits = layout_source(parent)
    if source is None:
        raise RuntimeError("no signed-off wrapper GDS; run signoff first")
    if edits:
        raise RuntimeError(f"wrapper layout may have changed after {source.id} in {edits}; rerun signoff")
    damaged = artifacts_changed(source)
    if damaged:
        raise RuntimeError(f"wrapper artifacts changed ({damaged}); rerun signoff")
    for key in (("gds", "verilog_pwr") if powered else ("gds",)):
        path = source.outputs.get(key)
        if not path or not source.artifacts.get(os.path.abspath(path)):
            raise RuntimeError(f"no recorded wrapper {key} from {source.id}; rerun signoff")
    return source


def _chip_drc(ctx, chip, top):
    """An assembly geometry pass says nothing about markers in the final stream."""
    from .. import signoff
    checks = ctx.outputs.setdefault("checks", {})
    if not ctx.params.get("drc"):
        checks["chip_drc"] = dict(status="skipped", required=False, detail="integrate.drc disabled")
        return
    result = signoff.drc(ctx, chip, top=top)
    required = ctx.params.get("drc_required", True)
    deck = ctx.pdk.signoff["drc_deck"]
    result = dict(result, deck=deck, top=top)
    count = result.get("count")
    reports = result.get("reports", [result.get("report")])
    if type(count) is not int or count < 0 or not isinstance(reports, list) or not reports or not all(
            isinstance(r, str) and os.path.isfile(r) and os.path.getsize(r) for r in reports):
        ctx.outputs["chip_drc"] = result
        checks["chip_drc"] = dict(status="inconclusive", required=required, detail="invalid chip DRC count or reports")
        return
    checks["chip_drc"] = dict(status="failed" if count else "passed", required=required,
                              detail=f"{top}: {count} full-chip DRC markers", evidence=[chip, deck, *reports])
    return result


def integrate(ctx):
    """The hardened wrapper in its frame (H2): Magic puts the signed-off
    wrapper GDS (copied unchanged) into the harness's frame layout and writes
    the chip GDS, as the frame's own build does; KLayout then checks it (one
    top cell, the frame's die, the wrapper placed once at its origin and
    identical to the signed-off GDS). params: drc (full-chip KLayout DRC,
    default off), drc_required (default true when enabled), seal_ring
    (insert before checking, default off)."""
    import json as _json
    from .. import harness, signoff
    d = ctx.design
    if not d.harness:
        raise ValueError("integrate needs a harness design (harness: ...)")
    h = harness.get(d.harness, d.harness_options)
    f = h.spec.get("frame") or {}
    if not f.get("magic"):
        raise ValueError(f"harness {d.harness} gives no frame layout to integrate into (frame.magic)")
    views = bool(ctx.params.get("assembly_views"))
    source = _wrapper_source(ctx.parent, powered=views)
    if views:
        from .. import assembly
        assembly.preflight(ctx)
    wrapper_gds = source.outputs["gds"]
    work = ctx.path("frame_work")
    os.makedirs(work, exist_ok=True)
    ctx.outputs["frame_files"] = h.prepare_frame(work)
    top = f["magic"]["top"]
    chip = ctx.path(f"{top}.gds")
    rc = (ctx.pdk.signoff or {}).get("magic_rc")
    if rc:  # the rc file's cell libraries and their GDS live under the PDK root
        signoff._runner(ctx).mount(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(rc)))))
    signoff._runner(ctx).mount(os.path.dirname(wrapper_gds), work)
    seal = None
    if ctx.params.get("seal_ring"):
        seal = h.seal_ring(work)
        if not seal:
            raise ValueError(f"harness {d.harness} gives no seal ring (frame.seal_ring)")
    out = signoff._magic(ctx, h.integrate_script(work, wrapper_gds, chip), "integrate")
    if "SIPATH_DONE" not in out or not os.path.isfile(chip) or os.path.getsize(chip) == 0:
        raise RuntimeError(f"Magic wrote no chip GDS (log {ctx.path('integrate.log')})")
    missing = sorted(set(re.findall(r"Cell (\S+) is unavailable", out)))
    if missing:
        raise RuntimeError(f"frame cells without a view: {missing[:10]} (log {ctx.path('integrate.log')})")
    kdir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "klayout")
    if seal:  # centred on the die (its opening is smaller than the die: it sits on the die's outer band)
        scfg = ctx.path("sealring.cfg.json")
        with open(scfg, "w") as fh:
            _json.dump({"chip": chip, "top": top, "die": f["die"], "seal": seal, "out": ctx.path("sealring.json")}, fh)
        signoff._runner(ctx).mount(kdir)
        signoff.run_tool(ctx, ["klayout", "-b", "-rd", f"cfg_file={scfg}", "-r", os.path.join(kdir, "sealring.py")],
                         ctx.path("sealring.log"))
        with open(ctx.path("sealring.json")) as fh:
            ctx.outputs["seal_ring"] = _json.load(fh)
    script = os.path.join(kdir, "chipcheck.py")
    cfg = ctx.path("chipcheck.cfg.json")
    with open(cfg, "w") as fh:
        _json.dump({"chip": chip, "top": top, "die": f["die"], "wrapper": wrapper_gds,
                    "wrapper_cell": f["magic"]["wrapper_cell"], "origin": f["wrapper_origin"],
                    "seal_cell": h.seal_cell(seal) if seal else None,
                    "out": ctx.path("chipcheck.json")}, fh, indent=1)
    signoff._runner(ctx).mount(script)
    signoff.run_tool(ctx, ["klayout", "-b", "-rd", f"cfg_file={cfg}", "-r", script], ctx.path("chipcheck.log"))
    with open(ctx.path("chipcheck.json")) as fh:
        check = _json.load(fh)
    ctx.outputs.update(checkpoint=chip, chip_gds=chip, chipcheck=check)
    ctx.metrics["chip_check_pass"] = check["pass"]
    if not check["pass"]:
        raise RuntimeError(f"assembled chip fails its checks: {check}")
    r = _chip_drc(ctx, chip, top)
    if r is not None:
        ctx.outputs["chip_drc"] = r
        ctx.metrics["chip_drc"] = r["count"]
    if views:
        assembly.publish(ctx, h, source)


integrate.tool = True  # Magic and KLayout only: no OpenROAD process


def precheck(ctx):
    """ChipFoundry's tapeout precheck (cf-precheck, sipath.precheck) on the
    signed-off wrapper of a harness design, in the precheck image: the project
    directory exported from the run, the harness's pinned golden root, the
    run's PDK tree. Results per check in ``outputs["precheck"]``; a failed
    check fails the step (``fail_on_violation``)."""
    from .. import harness, precheck as pc, signoff, toolchain
    d, p = ctx.design, ctx.params
    if not d.harness:
        raise ValueError("precheck needs a harness design (harness: ...)")
    h = harness.get(d.harness, d.harness_options)
    golden = (h.spec.get("precheck") or {}).get("golden")
    if not golden:
        raise ValueError(f"harness {d.harness} gives no precheck golden files (precheck.golden)")
    image = getattr(ctx.config, "precheck_image", "") or toolchain.lock()["images"].get("precheck", {}).get("ref")
    if not image:
        raise RuntimeError("no precheck image: build docker/precheck and set precheck_image")
    source = _wrapper_source(ctx.parent, powered=True)
    gds, netlist = source.outputs["gds"], source.outputs["verilog_pwr"]
    wrapper = h.spec["wrapper"]
    project = ctx.path("project")
    ctx.outputs["precheck_project"] = pc.export_project(project, wrapper, gds, netlist)
    root = pc.golden_root(golden if os.path.isabs(golden) else os.path.join(h.root, golden), ctx.path("golden"))
    tree = (ctx.pdk.release or {}).get("tree")
    if not tree:
        raise RuntimeError(f"PDK {ctx.pdk.name} names no PDK tree (release.tree) for cf-precheck's -p")
    out = ctx.path("precheck_results")
    signoff._runner(ctx).mount(tree, project, root, out if os.path.isdir(out) else ctx.dir)
    # The attempt's variant omits options inherited from design or PDK step_defaults.
    options = {"skip": p.get("skip") or [], "magic_drc": bool(p.get("magic_drc"))}
    try:
        signoff.run_tool(ctx, pc.command(project, os.path.realpath(tree), root, out, **options),
                         ctx.path("precheck.log"), image=image, env={"PDK_ROOT": os.path.dirname(os.path.realpath(tree))})
    except signoff.SignoffError as e:  # keep the report even when the process failed
        ctx.outputs["precheck_returncode"] = e.returncode
        ctx.outputs["precheck_exit"] = str(e).splitlines()[0]
    res = pc.results(project, **options)
    # cf-precheck 1.3.7 reports OEB, not a separate ERC result. Keep the
    # subtool diagnostic visible even when the wrapper summary is green.
    diagnostic = os.path.join(out, "logs", "precheck.log")
    if os.path.isfile(diagnostic):
        with open(diagnostic, errors="replace") as fh:
            status = re.findall(r"ERC check failed \(stat=(-?\d+)\)", fh.read())
        if status:
            ctx.outputs.setdefault("checks", {})["wrapper_erc_diagnostic"] = dict(
                status="failed", required=False, evidence=diagnostic,
                detail=f"cf-precheck ERC reported stat={','.join(status)}. Inspect OEB_check.log.")
    res["options"] = options
    ctx.outputs["precheck"] = res
    if res.get("file"):
        ctx.outputs["checkpoint"] = res["file"]  # cf-precheck's own results: the step's result file
    ctx.metrics["precheck_pass"] = res["pass"]
    ctx.metrics["precheck_failed"] = len(res.get("failed", []))
    if "precheck_exit" in ctx.outputs:
        # Only an ordinary violation exit corroborated by a failed check
        # is governed by fail_on_violation. Tool failure is unconditional.
        violation = (ctx.outputs["precheck_returncode"] == 1 and not res["pass"]
                     and res.get("failed") and not res.get("error"))
        if not violation:
            ctx.metrics["precheck_pass"] = False
            res["pass"] = False
            res["error"] = f"cf-precheck execution failed: {ctx.outputs['precheck_exit']}" + (
                f" ({res['error']})" if res.get("error") else "")
            raise RuntimeError(res["error"])
    if not res["pass"] and p.get("fail_on_violation", True):
        raise RuntimeError(f"precheck failed: {res.get('error') or res.get('failed')} ({res.get('file') or project})")


precheck.tool = True  # cf-precheck and its tools in their image: no OpenROAD process


def check_step(name: str):
    """A step running the signoff checks ``params.CHECK_STEPS[name]`` alone
    (signoff.json and the reports as the signoff step writes them)."""
    checks = list(params.CHECK_STEPS[name])

    def run(ctx):
        from .. import signoff as so
        ctx.params = dict(ctx.params, checks=checks)
        ctx.outputs["check_only"] = name  # reads the layout, changes nothing: under any step name (#104)
        ctx.outputs["signoff_summary"] = so.run(ctx)
    run.__name__ = name
    run.__doc__ = f"Signoff check step: {', '.join(checks)} on the parent's final database (see sipath.signoff)."
    return run


def ppa(ctx):
    """PPA summary (first cut) on the best parasitics the parent left: its
    extracted SPEFs when there are any (one per analysis corner), else placement
    estimates. params: margin (suggested period = achievable x (1 + margin), at the slowest corner)."""
    from ..signoff import _current_extraction, _spef_digests
    source = _current_extraction(ctx.parent)
    spefs = source.outputs["spef_corners"] if source else {}
    corners = [c.name for c in ctx.pdk.analysis_corners()]
    if all(spefs.get(c) for c in corners):  # a corner without its SPEF would be timed without wires
        _spef_digests(source, {c: spefs[c] for c in corners})
        for c in corners:
            finish_ops.load_extracted_parasitics(ctx.session, spefs[c], c if len(corners) > 1 else None)
        ppa_summary(ctx, "extracted")
    else:
        finish_ops.timing_prep(ctx.session)
        ppa_summary(ctx, "placement-estimate")

def _require_grid(ctx, grid: dict) -> None:
    """Fail on a supply net check_power_grid finds unconnected (``power_checks``), unless the design turned
    that off (``require_grid_connected: false``) and its grid needs no such check."""
    open_ = {net: v for net, v in grid.items() if not v["connected"]}
    if not open_ or not (ctx.params.get("require_grid_connected", True) or ctx.design.pdn.requires_connectivity()):
        return
    what = "; ".join(f"{net}: {v['unconnected_shapes']} shape(s), {len(v['unconnected_instances'])} instance(s)"
                     + (f", e.g. {', '.join(v['unconnected_instances'][:3])}" if v["unconnected_instances"] else "")
                     for net, v in open_.items())
    raise RuntimeError(f"power grid not connected: {what} (outputs.power_grid lists them; "
                       "extract.require_grid_connected: false only records it)")


def extract(ctx):
    s = ctx.session
    heatmaps.schedule(ctx, ctx.params.get("heatmaps"))  # collected after the checkpoint is saved
    nets = ctx.design.analog_nets
    if nets and analog.is_frozen(s, nets):
        # special nets are skipped by OpenRCX: restore their regular wiring first
        ctx.outputs["analog_restored"] = analog.thaw_nets(s, nets, ctx.ancestor_output("analog_def"),
                                                          ctx.path("analog_restored.def"))
    spef, deff = ctx.path(f"{ctx.design.name}.spef"), ctx.path(f"{ctx.design.name}.def")
    run_rcx(ctx, spef, deff, tag="extract_rcx")
    corner_spefs = tcl.spef_paths(ctx.pdk, spef)
    for f in (deff, *corner_spefs.values()):
        if not os.path.isfile(f) or os.path.getsize(f) == 0:
            raise RuntimeError(f"{f} was not written")
    _timing_gate(ctx)
    ctx.outputs.update(spef=spef, def_=deff, spef_corners=corner_spefs)
    reports(ctx, "signoff")
    _require_grid(ctx, power_checks(ctx))
    with open(spef) as f:
        text = f.read()
    ctx.metrics["spef_nets"] = text.count("\n*D_NET")
    names = dict(re.findall(r"^\*(\d+) (\S+)$", text[text.find("*NAME_MAP"):text.find("*PORTS")], re.M))
    in_spef = {names.get(i, i).replace("\\", "") for i in re.findall(r"^\*D_NET \*(\d+) ", text, re.M)}
    absent = [n for n in nets if n not in in_spef]
    if absent:
        raise RuntimeError(f"analog nets missing from the SPEF: {absent}")
    ctx.metrics["analog_nets_in_spef"] = len(nets)
    if nets:
        analog_coupling(ctx, [spef, *corner_spefs.values()])

def signoff(ctx):
    """Physical (GDS, DRC, LVS, antennas) and timing (independent STA) signoff
    of the parent's final database (see sipath.signoff). params: checks, require,
    fail_on_violation (default True)."""
    from .. import signoff as so
    ctx.outputs["check_only"] = "signoff"  # reads the layout, changes nothing: under any step name (#104)
    if getattr(ctx.design, "pin_placement", None):
        from ..pincheck import interface_check
        interface_check(ctx)
    ctx.outputs["signoff_summary"] = so.run(ctx)
