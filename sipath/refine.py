"""Evidence from a tuning study, and reviewed changes to its search space.

    python3 -m sipath refine <study>
    python3 -m sipath refine <study> --accept proposal.json -o next.yaml [--max-trials N] [--note text]
    python3 -m sipath refine <study> --reject proposal.json [--note text]

The first command writes what each trial measured and why trials failed, with the attempts that show it, and a
proposal from fixed rules if one applies. A person or a language model can read the same evidence and write a
proposal in the same form. SiPath calls no model. A proposal names search axes and nothing else: objectives,
constraints and the budget stay as they are. Accepting one writes a new search file and starts nothing.
Every decision is kept in ``refine/decisions.jsonl`` in the study's directory.
"""
from __future__ import annotations

import copy
import datetime
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import shlex
import sys
from types import SimpleNamespace
from urllib.parse import quote

from . import designfile, fingerprint, tradeoffs, tune, tune_space
from .scheduler import run_chain
from .tune_goals import finite

SCHEMA = "sipath.refinement/v1"
FIELDS = {"schema", "study", "author", "changes"}
CHANGE = {"axis", "values", "reason", "evidence"}
MAX_BYTES = 64 * 1024
ROUTING = ("drc", "unrouted_nets", "antenna_violations", "grt_overflow", "grt_congested_gcells", "drc_signoff",
           "density_violations")
BASIS = {"placement": "placement estimate", "global": "global route estimate", "rcx": "extracted"}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _study(workdir):
    root = Path(workdir).resolve()
    study = tradeoffs.load(root)
    record = tune.completion(study)
    _require(study.get("completion", record) == record, "the study's trials differ from its completion record")
    return root, study, record["digest"]


def _graphs(root, study):
    out = {}
    for name in dict.fromkeys(r["directory"] for r in study["trials"]):
        try:
            out[name] = json.loads((root / name / "graph.json").read_text(encoding="utf-8"))
        except FileNotFoundError:  # a trial that did not start
            out[name] = {"attempts": []}
    return out


# ------------------------------------------------------------------ evidence
def _timing(a, ref):
    m = tune._measured(SimpleNamespace(**a))
    slacks = {k: m[k] for k in ("wns", "tns", "whs") if finite(m.get(k))}
    if not slacks:
        return None
    signoff = any(k.startswith("sta_wns_") for k in a["metrics"])
    return dict(attempt=ref, basis="signoff" if signoff else BASIS.get(m.get("parasitics"), "unknown"), **slacks)


def _folders(root, name, graph):
    """Where each attempt's files are. A step shared with an earlier trial is in that trial's directory."""
    out = {}
    for a in graph["attempts"]:
        path = Path(a["dir"])
        inside = path.is_relative_to(root)  # not when the study was moved
        out[f"{name}/{a['id']}"] = (path.relative_to(root) if inside else Path(name, *a["id"].rsplit(".", 1))).as_posix()
    return out


def _evidence(root, name, graph):
    """Timing and routing along the result, and every failed attempt."""
    timing, routing, failures = [], [], []
    chain = run_chain(graph)
    for a in chain:
        ref = f"{name}/{a['id']}"
        t = _timing(a, ref)
        # Only steps that changed it. After routing an estimate says less than the extraction before it.
        if t and (not timing or {**t, "attempt": 0} != {**timing[-1], "attempt": 0}
                  and not ("estimate" in t["basis"] and "estimate" not in timing[-1]["basis"])):
            timing.append(t)
        counts = {k: a["metrics"][k] for k in ROUTING if finite(a["metrics"].get(k))}
        if counts:
            routing.append(dict(attempt=ref, **counts))
    for a in graph["attempts"]:
        if a["status"] != "failed":
            continue
        files = sorted(os.path.relpath(p, root) for p in Path(a["dir"]).glob("*.rpt")
                       if p.is_relative_to(root) and p.stat().st_size)
        failures.append(dict(attempt=f"{name}/{a['id']}", step=a["step"], files=files,
                             error=(a.get("error") or "no reason recorded").replace(f"{root}/", "")[:500],
                             **{k: a["metrics"][k] for k in ROUTING if finite(a["metrics"].get(k))}))
    last = failures[-1:] or [dict(attempt=f"{name}/{a['id']}") for a in chain[-1:]]
    return dict(timing=timing, routing=routing, failures=failures, decided_by=last[0]["attempt"] if last else None)


def _tunable(steps):
    """What a proposal may name: the parameters sipath tune accepts for this design's steps."""
    out = []
    for step, item in steps.items():
        for knob in tune_space.KNOBS.get(item.get("fn", step), "").split():
            try:
                p = tune_space.parameter(f"{step}.{knob}", steps)
            except ValueError:  # a step with its own sweep or adaptation
                break
            base = (item.get("variants") or [{}])[0].get(knob, p.default)
            entry = dict(axis=f"{step}.{knob}", type=p.type, current=base, choices=list(p.choices), min=p.min,
                         max=p.max, about=p.doc)
            out.append({k: v for k, v in entry.items() if v not in (None, [])})
    return out


def _job(root, study, spec):
    try:
        return tune.Campaign(study["campaign"]["design"], spec, root)
    except (OSError, RuntimeError, OverflowError) as exc:
        raise ValueError(str(exc)) from exc


def diagnose(workdir) -> dict:
    root, study, identity = _study(workdir)
    graphs = _graphs(root, study)
    objectives, constraints = tradeoffs.goals(study)
    spec = study["campaign"]["spec"]
    trials, seen, folders = [], {}, {}
    for r in study["trials"]:
        kind = tradeoffs.kind(study, r)
        row = dict(trial=r["id"], directory=r["directory"], params=r["params"], status=r["status"],
                   result=tradeoffs.KINDS[kind] if kind in ("chosen", "pareto") else r["status"],
                   metrics={k: r["metrics"][k] for k in [*objectives, *constraints]
                            if finite((r.get("metrics") or {}).get(k))},
                   reason=(r.get("reason") or "").replace(f"{root}/", "")[:500])
        if r.get("execution") == "budget":
            row["out_of_budget"] = True
        if r["directory"] in seen:  # a repeated point measured nothing again
            row["same_as"] = seen[r["directory"]]
        else:
            seen[r["directory"]] = r["id"]
            row.update(_evidence(root, r["directory"], graphs[r["directory"]]))
            folders.update(_folders(root, r["directory"], graphs[r["directory"]]))
        trials.append(row)
    out = dict(schema="sipath.diagnosis/v1", study=identity, design=Path(study["campaign"]["design"]).stem,
               status=study["status"], objectives=objectives, constraints=constraints,
               budget=dict(max_trials=spec["max_trials"], attempted=len(trials)), space=spec["space"],
               winner=study.get("winner"), trials=trials, folders=folders, tunable=[], proposal=None)
    try:
        job = _job(root, study, spec)
    except ValueError as exc:  # the design file moved or no longer fits. The evidence is still worth reading
        out["findings"], out["no_proposal"] = [], str(exc)
        return out
    out["tunable"] = _tunable(job.steps)
    out["findings"], changes = _rules(out, job.space)
    if changes and study["status"] == "completed":
        proposal = dict(schema=SCHEMA, study=identity, author="rules", changes=changes)
        try:
            check(root, proposal)
        except ValueError as exc:  # such as a space that only leaves points already tried
            out["no_proposal"] = str(exc)
        else:
            out["proposal"] = proposal
    return out


# --------------------------------------------------------------------- rules
def _distinct(values):
    return list(dict.fromkeys(values))


def _always_failing(rows, space):
    """(axis, value, trials) where every trial with the value failed and another value did not. The value that
    explains most failures comes first. When two axes explain the same failures equally well, neither is named."""
    out, left = [], list(rows)
    while True:
        found = []
        for axis in space:
            for v in _distinct(r["params"][axis] for r in left):
                hit = [r for r in left if r["params"][axis] == v]
                if all(r["status"] == "failed" for r in hit) and \
                        any(r["status"] != "failed" for r in rows if r["params"][axis] != v):
                    found.append((axis, v, hit))
        most = max((len(hit) for *_, hit in found), default=0)
        top = [f for f in found if len(f[2]) == most]
        clear = [f for f in top if not any(g[0] != f[0] and any(r in f[2] for r in g[2]) for g in top)]
        if not clear:
            return out
        out.append(clear[0])
        left = [r for r in left if r not in clear[0][2]]


def _no_effect(rows, axis):
    """The trials that differ only in ``axis``, if there are some and all of them measured the same."""
    groups = {}
    for r in rows:
        if r["metrics"]:
            groups.setdefault(json.dumps({k: v for k, v in r["params"].items() if k != axis}, sort_keys=True), []).append(r)
    pairs = [g for g in groups.values() if len({json.dumps(r["params"][axis]) for r in g}) > 1]
    same = pairs and all(r["metrics"] == g[0]["metrics"] for g in pairs for r in g)
    return [r for g in pairs for r in g] if same else []


def _closest(rows, constraints):
    """(trial, metric, side, violation) of the rejected trial nearest to its bound, if all break one and the same."""
    broken = []
    for r in rows:
        if r["status"] != "ineligible":
            continue
        miss = [(m, side, (bound - r["metrics"][m]) * (1 if side == "min" else -1))
                for m, b in constraints.items() for side, bound in b.items() if m in r["metrics"]]
        miss = [x for x in miss if x[2] > 0]
        if len(miss) != 1:
            return None
        broken.append((r, *miss[0]))
    if len({b[1:3] for b in broken}) != 1:
        return None
    return min(broken, key=lambda b: b[3])


def _tidy(value, reach):
    """``value`` with the digits that matter for a move of ``reach``."""
    return round(value, 2 - math.floor(math.log10(reach)))


def _around(best, tested, info):
    """Values on both sides of ``best``: halfway to a tested neighbor, or one step further where there is none."""
    i = tested.index(best)
    below, above = tested[i - 1] if i else None, tested[i + 1] if i + 1 < len(tested) else None
    out = [best]
    for near, far, sign in ((below, above, -1), (above, below, 1)):
        v = (best + near) / 2 if near is not None else best + sign * abs(far - best)
        v = round(v) if info["type"] == "int" else float(_tidy(v, abs(v - best)))
        if v not in tested and info.get("min", -math.inf) <= v <= info.get("max", math.inf):
            out.append(v)
    return sorted(out)


def _narrowed(best, axis, info):
    """Half of a sampled range, with ``best`` in the middle, inside the parameter's limits."""
    lo, hi = info.get("min", -math.inf), info.get("max", math.inf)
    if axis.step is None:
        reach = (axis.high - axis.low) / 4
        return dict(low=max(lo, _tidy(best - reach, reach)), high=min(hi, _tidy(best + reach, reach)))
    reach, step = max(1, (axis.count - 1) // 4), Fraction(str(axis.step))
    values = [v for k in range(-reach, reach + 1) if lo <= (v := Fraction(str(best)) + k * step) <= hi]
    number = int if axis.kind == "int" else float
    return dict(low=number(values[0]), high=number(values[-1]), step=axis.step)


def _rules(d, axes):
    """(findings, changes) from what the diagnosis shows. ``axes``: the study's search space, parsed."""
    findings, changes = [], []

    def note(text, rows):
        findings.append(dict(text=text, evidence=_distinct(r["decided_by"] for r in rows if r.get("decided_by"))))

    rows = [r for r in d["trials"] if "same_as" not in r and r["status"] in ("feasible", "ineligible", "failed", "pruned")]
    space, tunable = d["space"], {t["axis"]: t for t in d["tunable"]}
    names = lambda rs: ("trials " if len(rs) > 1 else "trial ") + ", ".join(str(r["trial"]) for r in rs)
    best = next((r for r in d["trials"] if r["trial"] == d["winner"]), None)
    if best and "same_as" in best:
        best = next(r for r in rows if r["trial"] == best["same_as"])
    if best is None and d["status"] == "completed":
        near = _closest(rows, d["constraints"])
        if near:
            best, metric, side, gap = near
            measured = [r for r in rows if metric in r["metrics"]]
            spread = max(r["metrics"][metric] for r in measured) - min(r["metrics"][metric] for r in measured)
            text = (f"No trial qualified. Trial {best['trial']} came closest: {metric} is "
                    f"{tradeoffs.number(best['metrics'][metric])} and the constraint asks for at "
                    f"{'least' if side == 'min' else 'most'} {tradeoffs.number(d['constraints'][metric][side])}.")
            if gap > spread:  # one more step along an axis moves it by about as much as the steps so far
                text += (f" All trials lie within {tradeoffs.number(spread)} of each other, so these axes are unlikely "
                         "to close the gap. Try another axis, or change the design.")
                best = None
            note(text, measured)
        else:
            note("No trial qualified.", [r for r in rows if r["status"] in ("failed", "ineligible")])

    spent = [r for r in rows if r.get("out_of_budget")]
    if spent:
        note(f"{names(spent).capitalize()} ran out of the run's own time or attempt budget. "
             "That does not show that the settings are bad.", spent)
    bad = {}
    judged = [r for r in rows if r not in spent and (r["status"] != "failed" or r.get("failures"))]
    for axis, v, hit in _always_failing(judged, space):
        if not axes[axis].choices:  # one sample of a range says little about the range
            continue
        bad.setdefault(axis, []).append(v)
        text = f"Every trial with {axis} {v} that ran failed ({names(hit)}). First reason: " + \
            " ".join(hit[0]["failures"][-1]["error"].split())[-200:]
        note(text, hit)
        changes = [c for c in changes if c["axis"] != axis] + [dict(
            axis=axis, values=[x for x in _distinct(r["params"][axis] for r in rows) if x not in bad[axis]],
            reason=text, evidence=findings[-1]["evidence"])]

    for axis in space:
        info, gone = tunable.get(axis, {}), bad.get(axis, [])
        values = _distinct(r["params"][axis] for r in rows)
        flat = _no_effect(rows, axis)
        numeric = info.get("type") in ("int", "float") and all(finite(v) for v in values)
        new = None
        if flat:
            text = f"{axis} changed no measured objective or constraint ({names(flat)})."
            used, new = flat, [(best or flat[0])["params"][axis]]
        elif best and numeric and len(good := sorted({r["params"][axis] for r in rows if r["status"] != "failed"})) > 1:
            tested, v = sorted(values), best["params"][axis]  # a value that only failed still limits the range
            where = "the lowest value" if v == good[0] else "the highest value" if v == good[-1] else "between the values"
            which = "chosen" if best["trial"] == d["winner"] else "closest"
            text = f"The {which} trial {best['trial']} has {axis} {v}, {where} " + \
                ("tried." if len(good) == len(tested) else "that did not fail.")
            others = {k: x for k, x in best["params"].items() if k != axis}
            used = [best] + [r for r in rows if r is not best and others == {k: x for k, x in r["params"].items() if k != axis}]
            sampled = not axes[axis].choices and len(tested) != axes[axis].count
            new = _narrowed(v, axes[axis], info) if sampled else _around(v, tested, info)
            if new == [v] or sampled and (new["low"], new["high"]) == (axes[axis].low, axes[axis].high):
                new = None
        else:
            continue
        note(text, used)
        if new and new != [x for x in values if x not in gone]:
            old = next((c for c in changes if c["axis"] == axis), None)
            changes = [c for c in changes if c is not old] + [dict(
                axis=axis, values=new, reason=" ".join([*([old["reason"]] if old else []), text]),
                evidence=_distinct([*(old["evidence"] if old else []), *findings[-1]["evidence"]]))]
    return findings, changes


# ----------------------------------------------------------------- proposals
def _text(value, limit, what):
    _require(isinstance(value, str) and value.strip() and len(value) <= limit and value.isprintable(),
             f"{what}: expected 1 to {limit} printable characters on one line")


def check(workdir, doc, *, max_trials=None) -> dict:
    """The follow-up search a proposal describes, or a ValueError. Starts no tool and writes nothing."""
    root, study, identity = _study(workdir)
    _require(study["status"] == "completed", f"the study is {study['status']}. Finish it with sipath tune --resume")
    _require(isinstance(doc, dict) and set(doc) == FIELDS and doc["schema"] == SCHEMA,
             f"expected {SCHEMA} with exactly the fields {', '.join(sorted(FIELDS))}. "
             "A proposal cannot set objectives, constraints, the budget or run settings")
    _require(doc["study"] == identity, "the proposal is for another study, or the study changed since")
    _text(doc["author"], 100, "author")
    _require(isinstance(doc["changes"], list) and doc["changes"], "expected at least one change")
    graphs, warnings = _graphs(root, study), []
    design = study["campaign"]["design"]
    if "design_digest" in study:
        _require(os.path.isfile(design) and fingerprint.digest(designfile.read_file(design)) == study["design_digest"],
                 f"changed design file {Path(design).name}: the study no longer describes this design")
    else:
        warnings.append("this study is from before SiPath recorded the design file, so it cannot tell whether "
                        f"{Path(design).name} changed since")
    for g in graphs.values():
        for path, digest in ((g.get("inputs") or {}).get("files") or {}).items():
            _require(not digest or fingerprint.file_hash(path) == digest,
                     f"changed input {Path(path).name}: the study no longer describes this design")
    attempts = {f"{name}/{a['id']}" for name, g in graphs.items() for a in g["attempts"]}
    spec = copy.deepcopy(study["campaign"]["spec"])
    old, seen = dict(spec["space"]), set()
    for i, c in enumerate(doc["changes"]):
        _require(isinstance(c, dict) and set(c) == CHANGE,
                 f"changes[{i}]: expected exactly the fields {', '.join(sorted(CHANGE))}")
        axis = c["axis"]
        _require(isinstance(axis, str) and axis not in seen, f"changes[{i}]: expected an axis named once")
        seen.add(axis)
        _text(c["reason"], 1000, f"{axis}: reason")
        known = isinstance(c["evidence"], list) and c["evidence"] and all(isinstance(e, str) for e in c["evidence"])
        _require(known, f"{axis}: name at least one attempt as evidence, such as trial-0001/place.0")
        missing = [e for e in c["evidence"] if e not in attempts]
        _require(not missing, f"{axis}: no such attempt in this study: {', '.join(missing[:3])}")
        spec["space"][axis] = copy.deepcopy(c["values"])
    spec.pop("initial_trials", None)
    if max_trials is not None:
        spec["max_trials"] = max_trials
    job = _job(root, study, spec)  # the tuner's own rules for axes, values, stages and budget
    before = _job(root, study, study["campaign"]["spec"]).space
    for axis in seen & before.keys():
        a, b = before[axis], job.space[axis]
        _require(a != b and not (a.choices and set(a.choices) == set(b.choices)), f"{axis}: the proposal does not change it")

    # An axis that is new to the search had the design's value in every earlier trial.
    base = {t["axis"]: t.get("current") for t in _tunable(job.steps)}

    def inside(row):
        point = {k: row["params"].get(k, base.get(k)) for k in job.space}
        try:
            tune_space.validate_point(job.space, point)
        except (ValueError, TypeError):
            return None
        return point

    warnings += job.warnings
    counts = [a.count for a in job.space.values()]
    points = math.prod(counts) if None not in counts else None
    known = {tune_space.point_key(p) for r in study["trials"] if (p := inside(r))}
    _require(points is None or points > len(known), "the new space holds only points that this study already tried")
    won = next((r for r in study["trials"] if r["id"] == study["winner"]), None)
    if won and job.limit > 1:
        point = inside(won)
        if point:  # measured again, so that the follow-up compares with it under equal conditions
            spec["initial_trials"] = [dict(source=f"study {identity} trial {won['id']}", params=point)]
            _job(root, study, spec)
        else:
            warnings.append(f"the chosen trial {won['id']} is outside the new space, so the follow-up will not repeat it")
    if points is not None and points > job.limit and job.backend == "grid":
        warnings.append(f"the grid has {points} points and the budget is {job.limit}. The grid visits them in order, "
                        "so the first axis may keep one value. Raise the budget or use backend: random")
    return dict(spec=spec, points=points, new_points=None if points is None else points - len(known), warnings=warnings,
                changes=[dict(axis=c["axis"], old=old.get(c["axis"]), new=c["values"]) for c in doc["changes"]])


def _log(root, **entry):
    folder = root / "refine"
    folder.mkdir(exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with open(folder / "decisions.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(dict(time=now, **entry), allow_nan=False) + "\n")


def decide(workdir, doc, decision, *, out=None, max_trials=None, note="") -> dict:
    """Validate a proposal and log it with the decision: ``proposed``, ``accepted`` or ``rejected``. An accepted one
    writes the search file ``out``. A proposal that fails validation is logged as ``invalid`` and raises."""
    root = Path(workdir).resolve()
    tradeoffs.load(root)  # a study, before anything is written there
    try:
        size = len(json.dumps(doc, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"the proposal is not plain JSON: {exc}") from exc
    entry = dict(proposal=doc if size <= MAX_BYTES else None, digest=fingerprint.digest(doc), note=note)
    if decision == "rejected":  # also a proposal that is not valid
        _log(root, decision=decision, **entry)
        return dict(decision=decision)
    try:
        _require(size <= MAX_BYTES, f"the proposal exceeds {MAX_BYTES // 1024} KiB")
        result = check(root, doc, max_trials=max_trials)
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        _log(root, decision="invalid", reason=str(exc), **entry)
        raise ValueError(str(exc)) from exc
    if decision == "accepted":
        import yaml
        out = Path(out).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "x", encoding="utf-8") as f:  # never replaces a file
            yaml.safe_dump(result["spec"], f, sort_keys=False, allow_unicode=True)
        try:
            _require(tune.read_spec(out) == result["spec"], f"{out}: the written search reads back differently")
            _log(root, decision=decision, spec=result["spec"], written=str(out), **entry)
        except BaseException:
            out.unlink()
            raise
        result["written"] = str(out)
    else:
        _log(root, decision=decision, spec=result["spec"], **entry)
        result["file"] = str(root / "refine" / f"proposal-{entry['digest'][:8]}.json")
        tune._write(Path(result["file"]), doc)
    return dict(result, decision=decision)


# -------------------------------------------------------------------- output
def _cell(text) -> str:
    return " ".join(str(text).split()).replace("|", "\\|").replace("<", "&lt;")


def markdown(d) -> str:
    """The evidence for a person. Links are relative to ``<study>/refine``."""
    num, settings = tradeoffs.number, list(d["space"])

    def link(ref):
        return f"[{ref}](../{quote(d['folders'][ref])})"

    goals = ", ".join(f"{n} ({'highest' if g == 'max' else 'lowest'})" for n, g in d["objectives"].items())
    out = [f"# {d['design']}: evidence from tuning study {d['study']}", "",
           f"{d['budget']['attempted']} of at most {d['budget']['max_trials']} trials, {d['status']}. Objectives: {goals}.", ""]
    out += ["## Findings", ""] + [f"- {_cell(f['text'])} Evidence: {', '.join(map(link, f['evidence'])) or 'none'}."
                                  for f in d["findings"]] + ([] if d["findings"] else ["None of the rules applies."])
    if "no_proposal" in d:
        out.append(f"- No follow-up search is proposed: {_cell(d['no_proposal'])}.")
    out.append("")
    metrics = _distinct([*d["objectives"], *d["constraints"]])
    out += ["## Trials", "", "| " + " | ".join(["Trial", "Result", *settings, *metrics, "Reason"]) + " |",
            "|" + " --- |" * (3 + len(settings) + len(metrics))]
    for r in d["trials"]:
        reason = f"same run as trial {r['same_as']}. " if "same_as" in r else ""
        cells = [f"[{r['trial']}](../{r['directory']})", r["result"], *(r["params"].get(s, "") for s in settings),
                 *(num(r["metrics"][m]) if m in r["metrics"] else "–" for m in metrics), reason + r["reason"]]
        out.append(f"| {cells[0]} | " + " | ".join(map(_cell, cells[1:])) + " |")
    for title, key, fields in (("Timing", "timing", ("basis", "wns", "tns", "whs")), ("Routing and checks", "routing", ROUTING)):
        rows = [x for r in d["trials"] for x in r.get(key, [])]
        used = [f for f in fields if any(f in x for x in rows)]
        if rows:
            out += ["", f"## {title}", "", "| Attempt | " + " | ".join(used) + " |", "|" + " --- |" * (len(used) + 1)]
            out += [f"| {link(x['attempt'])} | " + " | ".join(
                _cell(num(x[f]) if finite(x.get(f)) else x.get(f, "–")) for f in used) + " |" for x in rows]
    failures = [x for r in d["trials"] for x in r.get("failures", [])]
    if failures:
        out += ["", "## Failed attempts", ""]
        out += [f"- {link(x['attempt'])}: {_cell(x['error'])}" + "".join(f" [{os.path.basename(p)}](../{quote(p)})" for p in x["files"])
                for x in failures]
    return "\n".join(out) + "\n"


def describe(result) -> str:
    out = [f"{c['axis']}: {json.dumps(c['old']) if c['old'] is not None else 'not searched'} -> {json.dumps(c['new'])}"
           for c in result["changes"]]
    size = "a continuous space" if result["points"] is None else \
        f"{result['points']} points, {result['new_points']} not tried before"
    out.append(f"{size}, budget {result['spec']['max_trials']} trials")
    return "\n".join(out + [f"warning: {w}" for w in result["warnings"]])


def write(workdir) -> list[str]:
    """Write the evidence and the rules' proposal to ``<study>/refine``. Returns the paths."""
    d = diagnose(workdir)
    folder = Path(workdir) / "refine"
    folder.mkdir(exist_ok=True)
    tune._write(folder / "diagnosis.json", d)
    (folder / "diagnosis.md").write_text(markdown(d), encoding="utf-8")
    files = [folder / "diagnosis.md", folder / "diagnosis.json"]
    own = folder / "proposal-rules.json"  # any other name in this folder belongs to whoever wrote it
    own.unlink(missing_ok=True)
    if d["proposal"]:
        tune._write(own, d["proposal"])
        files.append(own)
    return [str(f) for f in files]


def command(study, *, accept=None, reject=None, out=None, max_trials=None, note="") -> int:
    from .proposals import read
    try:
        if not (accept or reject):
            print("\n".join(write(study)))
            return 0
        result = decide(study, read(accept or reject), "accepted" if accept else "rejected", out=out,
                        max_trials=max_trials, note=note)
        if accept:
            design = tradeoffs.load(study)["campaign"]["design"]
            print(describe(result))
            print(result["written"])
            print("start it with:", shlex.join(["sipath", "tune", design, result["written"]]), "<new directory>")
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"sipath refine: {exc}", file=sys.stderr)
        return 2
