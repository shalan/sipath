"""Use initial detailed-route evidence to retry placement in a separate run."""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from pathlib import Path
from statistics import median

from . import params as params_mod, wires
from .scheduler import BudgetExceeded, StepCancelled, StepFailed, artifacts_changed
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


def _prepare(flow, route, limit, density, *, compare=False):
    """Validate the source and collect the chain from detailed routing back to placement."""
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
    if compare or (rejected and additions):
        from . import steps
        for original in chain:
            if original.fingerprint != flow._attempt_fp(original.step, original.params, original.parent,
                                                        getattr(steps, original.operation)):
                raise ValueError("feedback replay parameters or implementation changed")
        if rejected and not any(tile["drc"] for tile in report["tiles"]):
            raise ValueError("no in-core DRC markers on the rejected route")
    return chain, existing, additions, settings


def _replay(branch, chain, existing, additions, *, compare=False):
    from . import steps
    route = chain[0]
    # This describes the fork. The actual intervention is fingerprinted in place.params.
    branch.provenance["forked_from"]["route_feedback"] = dict(
        source=route.id, fingerprint=route.fingerprint, report=route.outputs["route_feedback"], blockages=additions,
        source_status=route.status, rejected_drc=route.outputs.get("route_drc_rejection"))
    parent = branch.head
    for original in reversed(chain):
        params = dict(original.params)
        if original is chain[-1]:
            params["blockages"] = list(existing) + additions
        run = branch.step(original.step, getattr(steps, original.operation), parent, variants=[params])
        if run.selected is None:
            raise StepFailed(f"no selection for {original.step}")
        parent = run.selected
        if compare and parent.params != params:
            raise StepFailed(f"{original.step} changed the replay parameters")


def retry(flow, route, workdir, *, limit=6, density=70):
    """Fork before placement and replay through detailed route. Return the new open Flow, or None."""
    chain, existing, additions, _ = _prepare(flow, route, limit, density)
    if not additions:
        return None
    branch = flow.fork(chain[-1].parent, workdir)
    try:
        _replay(branch, chain, existing, additions)
        return branch
    except BaseException:
        branch.close()
        raise


def _alternatives(additions):
    """Start with retry's proposal, then reduce its footprint and its strength independently."""
    if not additions:
        return
    yield "fixed", additions
    if len(additions) > 1:
        yield "focused", additions[:1]
    gentle = [dict(b, max_density=(100 + b["max_density"]) // 2) for b in additions]
    if gentle != additions:
        yield "gentle", gentle


def _measure(route, settings):
    """Only comparable, finished routes supply an alternative to the baseline."""
    if route.operation != "route_digital" or route.status not in ("selected", "kept"):
        raise ValueError("no selected detailed route")
    metrics = route.metrics
    for key, cap in (("drc", settings["max_drc"]), ("antenna_violations", settings["max_antenna"]),
                     ("unrouted_nets", 0)):
        if type(metrics.get(key)) is not int or not 0 <= metrics[key] <= cap:
            raise ValueError(f"missing or out-of-policy {key}")
    if metrics.get("parasitics") != "rcx" or not all(
            type(metrics.get(k)) in (int, float) and math.isfinite(metrics[k]) for k in ("wns", "whs")):
        raise ValueError("missing extracted setup or hold slack")
    tns = metrics.get("tns")
    if type(tns) not in (int, float) or not math.isfinite(tns) or tns > 0:
        raise ValueError("missing or invalid extracted setup TNS")
    return {k: metrics[k] for k in ("drc", "antenna_violations", "wns", "whs", "tns")}


def _choice(baseline, trials):
    """A rejected baseline supplies a DRC target only. Never rank a failed route."""
    for trial in trials:
        if "error" in trial:
            trial["reason"] = "ineligible"
        elif trial["drc"] >= baseline["drc"]:
            trial["reason"] = "no DRC improvement"
        elif baseline["eligible"] and trial["antenna_violations"] > baseline["antenna_violations"]:
            trial["reason"] = "more antenna violations"
        elif baseline["eligible"] and trial["wns"] < baseline["wns"]:
            trial["reason"] = "setup slack regression"
        elif baseline["eligible"] and trial["whs"] < baseline["whs"]:
            trial["reason"] = "hold slack regression"
        elif baseline["eligible"] and trial["tns"] < baseline["tns"]:
            trial["reason"] = "setup TNS regression"
        else:
            trial["reason"] = "eligible"
    # Under max_drc=0 every qualified retry of a rejected route has zero DRC. Timing then separates them.
    best = min((t for t in trials if t["reason"] == "eligible"), default=None,
               key=lambda t: (t["drc"], t["antenna_violations"], max(0, -t["wns"], -t["whs"]), -t["tns"]))
    if best is None:
        return "baseline" if baseline["eligible"] else None
    best["reason"] = "selected"
    return best["name"]


def compare(flow, route, workdir, *, limit=6, density=70, max_trials=3):
    """Compare a bounded set of placement interventions at route_digital, before signoff.

    Try all distinct proposals by default. Set max_trials to 1 or 2 to cap the work.
    Return and write comparison.json. All new runs are closed. The winner names a
    child directory, 'baseline' for the original, or None if no route qualified.
    """
    if type(max_trials) is not int or not 1 <= max_trials <= 3:
        raise ValueError("max_trials must be an integer from 1 to 3")
    chain, existing, additions, settings = _prepare(flow, route, limit, density, compare=True)
    rejected = route.status == "failed"
    flow.verify_active_inputs(route.parent if rejected else route, publishing=True)
    if rejected:
        baseline = dict(eligible=False, drc=route.outputs["route_drc_rejection"])
    else:
        baseline = dict(eligible=True, **_measure(route, settings))
    root = Path(workdir).resolve()
    if root.is_relative_to(Path(flow.workdir).resolve()):
        raise ValueError("comparison needs a fresh directory outside the source run")
    root.mkdir(parents=True)
    trials = []
    if baseline["drc"]:
        for name, boxes in _alternatives(additions):
            if len(trials) >= max_trials:
                break
            trial = dict(name=name, blockages=boxes)
            trials.append(trial)
            branch = flow.fork(chain[-1].parent, str(root / name))
            try:
                _replay(branch, chain, existing, boxes, compare=True)
                branch.verify_active_inputs(branch.head, publishing=True)
                trial.update(_measure(branch.head, settings))
            except (BudgetExceeded, StepCancelled):
                raise
            except StepFailed as exc:
                trial["error"] = str(exc)
                failed = branch.attempts[-1]
                if failed.outputs.get("route_drc_rejection") is not None:
                    trial["drc"] = failed.outputs["route_drc_rejection"]
            except ValueError as exc:
                trial["error"] = str(exc)
            finally:
                branch.close()
    if trials:
        flow.verify_active_inputs(route.parent if rejected else route, publishing=True)
        if rejected and (problem := artifacts_changed(route)):
            raise ValueError(problem)
    winner = _choice(baseline, trials)
    result = dict(source=route.id, fingerprint=route.fingerprint, stage="route_digital",
                  baseline=baseline, trials=trials, winner=winner, max_trials=max_trials,
                  limits={key: settings[key] for key in ("max_drc", "max_antenna", "iters")})
    (root / "comparison.json").write_text(json.dumps(result, allow_nan=False, indent=2) + "\n")
    return result
