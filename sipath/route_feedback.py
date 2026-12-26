"""Use initial detailed-route evidence to retry placement in a separate run."""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from statistics import median

from . import params as params_mod, wires
from .scheduler import artifacts_changed
from .steps.adapt import _covered, _fitting
from .tools.openroad.ops import db, route as route_ops


def _vias(lines, dbu):
    """Stream ordinary NETS one statement at a time. Skip special wiring and supply nets."""
    ordinary, statement = False, []
    for line in lines:
        line = line.strip()
        if line.startswith("NETS "):
            ordinary = True
        elif line == "END NETS":
            if statement:
                raise ValueError("incomplete feedback NETS statement")
            return
        elif ordinary and line:
            statement.append(line)
            if line.endswith(";"):
                text = " ".join(statement)
                statement = []
                if re.search(r"\+\s+USE\s+(POWER|GROUND)\b", text):
                    continue
                paths = wires.parse_def_paths("\nNETS 1 ;\n" + text + "\nEND NETS")
                for net in paths.values():
                    for path in net["paths"]:
                        point = None
                        for item in path["items"]:
                            if item[0] == "pt":
                                point = item[1:3]
                            elif item[0] == "via":
                                if point is None:
                                    raise ValueError("via without a location in feedback DEF")
                                yield point[0] / dbu, point[1] / dbu, item[1]
    raise ValueError("no complete NETS section in feedback DEF")


def _markers(text, expected):
    pairs = re.findall(r"bbox\s*=\s*\(\s*([-\d.]+),\s*([-\d.]+)\s*\)\s*-\s*"
                       r"\(\s*([-\d.]+),\s*([-\d.]+)\s*\)", text)
    if len(pairs) != expected:
        raise ValueError(f"feedback DRC report has {len(pairs)} boxes for {expected} violations")
    for pair in pairs:
        x, y, u, v = map(float, pair)
        if x > u or y > v:
            raise ValueError("inverted feedback DRC box")
        yield (x + u) / 2, (y + v) / 2


def tiles(core, bins, vias, markers):
    """Count via instances (by via name) and marker centers in equal-area core tiles."""
    x, y, u, v = core
    if not (0 < bins <= 128 and x < u and y < v and all(map(math.isfinite, core))):
        raise ValueError("invalid feedback grid")
    dx, dy = (u - x) / bins, (v - y) / bins
    counts = {}

    def add(a, b, via=None):
        if not math.isfinite(a) or not math.isfinite(b):
            raise ValueError("nonfinite feedback coordinate")
        if x <= a <= u and y <= b <= v:
            i, j = min(bins - 1, int((a - x) / dx)), min(bins - 1, int((b - y) / dy))
            cell = counts.setdefault((i, j), dict(box=[x + i * dx, y + j * dy, min(u, x + (i + 1) * dx),
                                                       min(v, y + (j + 1) * dy)], vias=0, by_via=Counter(), drc=0))
            if via is None:
                cell["drc"] += 1
            else:
                cell["vias"] += 1
                cell["by_via"][via] += 1
    for a, b, via in vias:
        add(a, b, via)
    for a, b in markers:
        add(a, b)
    return sorted(counts.values(), key=lambda t: (-t["drc"], -t["vias"], t["box"]))


def record(ctx, bins, violations):
    """Capture the DEF and DRT report at the same point, before any subsequent repair."""
    from .chip import _core
    dbu = db.dbu(ctx.session)
    core = [v / dbu for v in _core(ctx.session)]
    path = ctx.path("feedback.def")
    route_ops.write_def(ctx.session, path)
    with open(path) as stream, open(ctx.path("drc.rpt")) as drc:
        cells = tiles(core, bins, _vias(stream, dbu), _markers(drc.read(), violations))
    report = dict(attempt=ctx.attempt.id, fingerprint=ctx.attempt.fingerprint, core_um=core, bins=bins,
                  stage="initial_detailed_route", tiles=cells)
    out = ctx.path("route_feedback.json")
    with open(out, "w") as f:
        json.dump(report, f, sort_keys=True, allow_nan=False)
    ctx.outputs["route_feedback"] = out


def propose(report, placement, limit=6, density=70, *, existing=None):
    """Cap the number and area of partial placement blockages. Require a measured utilization."""
    if type(limit) is not int or not 1 <= limit <= 64 or type(density) is not int or not 1 <= density < 100:
        raise ValueError("feedback needs a limit of 1..64 tiles and a density of 1..99 percent")
    core = report["core_um"]
    x, y, u, v = core
    metrics = placement.metrics
    area, util = metrics.get("cell_area_um2"), metrics.get("std_util")
    if not area or not util or not 0 < util <= 1 or not math.isclose(
            area / util, (u - x) * (v - y), rel_tol=0.01):
        raise ValueError("feedback needs placement utilization from the same core")
    cells, bins = report["tiles"], report["bins"]
    have = (placement.params.get("blockages") or []) if existing is None else existing
    typical = median([t["vias"] for t in cells] + [0] * (bins * bins - len(cells)))
    new = []
    for t in cells:
        a, b, c, d = t["box"]
        if not (x <= a < c <= u and y <= b < d <= v):
            raise ValueError("feedback tile outside core")
        if not t["drc"] and t["vias"] < max(2, typical * 1.5):
            continue
        if not _covered(t["box"], [r["box"] for r in have]):
            new.append((t["box"], t))
    fitting = _fitting(new, have, {"max_density": density, "max_fill": 0.85}, metrics)
    return [{"box": box, "max_density": density} for box, _ in fitting[:limit]]


def retry(flow, route, workdir, *, limit=6, density=70):
    """Fork before placement and replay through detailed route. Return the new open Flow, or None."""
    settings = params_mod.resolve("route_digital", route.params, flow.pdk, flow.design)
    if route.operation != "route_digital" or not settings["detailed"]:
        raise ValueError("feedback requires a detailed route")
    rejected = route.status == "failed"
    if rejected:
        count = route.outputs.get("route_drc_rejection")
        drc = route.outputs.get("route_drc_report")
        if (type(count) is not int or count <= settings["max_drc"] or route.checkpoint
                or not drc or os.path.abspath(drc) not in (route.artifacts or {})
                or not (route.error or "").startswith("LayoutRejected:")):
            raise ValueError("feedback needs a completed detailed route rejected by the DRC gate")
    chain = []
    a = route
    while a is not None:
        allowed = ("failed",) if a is route and rejected else ("selected", "kept")
        if (not any(a is t for t in flow.attempts) or a.status not in allowed
                or not a.input_digest or a.input_digest != flow.inputs["digest"]):
            raise ValueError("feedback needs a selected route from this run")
        if problem := artifacts_changed(a):
            raise ValueError(problem)
        chain.append(a)
        if a.operation == "place":
            break
        a = a.parent
    if not a or not a.parent or any(t.operation not in ("cts", "route_analog") for t in chain[1:-1]):
        raise ValueError("feedback requires a reference placement through route_digital")
    path = route.outputs.get("route_feedback")
    if not path or os.path.abspath(path) not in route.artifacts:
        raise ValueError("no recorded route feedback, set route_digital.feedback_bins")
    with open(path) as f:
        report = json.load(f)
    if (report["attempt"] != route.id or not route.fingerprint or report["fingerprint"] != route.fingerprint
            or report["bins"] != settings["feedback_bins"]):
        raise ValueError("route feedback does not match this attempt")
    existing = params_mod.resolve("place", a.params, flow.pdk, flow.design).get("blockages") or []
    additions = propose(report, a, limit, density, existing=existing)
    if not additions:
        return None
    from . import steps
    operations = {"place": steps.place, "cts": steps.cts, "route_analog": steps.route_analog,
                  "route_digital": steps.route_digital}
    if rejected:
        for original in chain:
            if original.fingerprint != flow._attempt_fp(original.step, original.params, original.parent,
                                                        operations[original.operation]):
                raise ValueError("feedback replay parameters or implementation changed")
        if not any(tile["drc"] for tile in report["tiles"]):
            raise ValueError("no in-core DRC markers on the rejected route")
    branch = flow.fork(a.parent, workdir)
    try:
        # This describes the fork. The actual intervention is fingerprinted in place.params.
        branch.provenance["forked_from"]["route_feedback"] = dict(
            source=route.id, fingerprint=route.fingerprint, report=path, blockages=additions,
            source_status=route.status, rejected_drc=route.outputs.get("route_drc_rejection"))
        parent = branch.head
        for original in reversed(chain):
            params = dict(original.params)
            if original is a:
                params["blockages"] = list(existing) + additions
            run = branch.step(original.step, operations[original.operation], parent, variants=[params])
            if run.selected is None:
                raise RuntimeError(f"no selection for {original.step}")
            parent = run.selected
        return branch
    except BaseException:
        branch.close()
        raise
