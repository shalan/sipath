"""Rerun untrusted parameter suggestions under a separate, trusted target policy."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from . import designfile, tune, tune_goals, tune_space, tune_trial, verdict
from .config import Config
from .scheduler import StepFailed, run_chain

GATES = ("setup", "hold", "drc", "lvs", "antenna", "density", "drv", "annotation", "unconstrained")
SLACK_DIGITS = 3
MEASUREMENTS = {"signoff.wns", "signoff.whs", "signoff.tns", "extract.cell_area_um2"}


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _unique(pairs):
    result = dict(pairs)
    _require(len(pairs) == len(result), "duplicate proposal key")
    return result


def read(path):
    with open(path, "rb") as f:
        raw = f.read(1024 * 1024 + 1)
    _require(len(raw) <= 1024 * 1024, "proposal file exceeds 1 MiB")
    data = json.loads(raw, object_pairs_hook=_unique)
    json.dumps(data, allow_nan=False)
    return data


def points(job, baseline, doc):
    """Validate the whole packet before allowing the first EDA invocation."""
    _require(not job.stages and job.backend in ("grid", "random"), "use an unstaged grid or random policy")
    _require((job.goals.directions.keys() | job.goals.bounds.keys()) <= MEASUREMENTS,
             "only signoff.wns/whs/tns and extract.cell_area_um2 are supported")
    for name in ("extract", "signoff"):
        _require(name in job.steps and job.steps[name].get("fn", name) == name,
                 f"expected the reference {name} step")
    _require(isinstance(doc, dict) and set(doc) == {"schema", "target", "candidates"}
             and doc["schema"] == "sipath.proposals/v1", "expected sipath.proposals/v1")
    _require(isinstance(doc["target"], str) and re.fullmatch("[0-9a-f]{16}", doc["target"]), "invalid target")
    candidates = doc["candidates"]
    _require(isinstance(candidates, list) and candidates and len(candidates) < job.limit,
             "need at least one suggestion and space for the baseline within max_trials")
    rows = []
    seen = set()
    for i, candidate in enumerate([{"params": baseline, "source": "baseline"}, *candidates]):
        _require(isinstance(candidate, dict) and set(candidate) == {"params", "source"}, "invalid candidate fields")
        source = candidate["source"]
        _require(not i or isinstance(source, str) and re.fullmatch("[0-9a-f]{64}", source), "invalid source")
        params = candidate["params"]
        tune_space.validate_point(job.space, params)
        key = tuple(params[k] for k in job.space)
        _require(key not in seen, "duplicate parameter set")
        seen.add(key)
        rows.append(dict(id=i, source=source, params=params, directory=f"trial-{i:04d}"))
    return rows


def assess(row, graph, target, goals):
    """Use only this worker's selected chain, including its extracted STA."""
    checks = verdict.verify(graph, require_digests=True)
    row = dict(row, scope=tune_trial.scope(checks), metrics={}, producers={})
    failed = [g for g in GATES if checks["checks"].get(g, {}).get("status") != "passed"]
    if checks["execution"] != "completed" or checks["verification"] != "passed" or failed:
        return dict(row, status="failed", reason="verification failed or incomplete" +
                    (": " + ", ".join(failed) if failed else ""))
    chain = run_chain(graph)
    by_step = {}
    for a in chain:
        _require(a["input_digest"] == target and a["status"] in ("selected", "kept"),
                 "mixed input identity or unselected evidence")
        _require(a["checkpoint"] in a["artifacts"], "missing checkpoint evidence")
        equiv = (a.get("outputs") or {}).get("equiv")
        if equiv and not str(equiv.get("result")).startswith("equivalent"):
            # equiv_on_timeout: pass counts an undecided check as passed. sipath.evaluate does not accept it either.
            return dict(row, status="failed", reason=f"equivalence was not established: {equiv.get('result')}")
        by_step[a["step"].partition("@")[0]] = a
    for key, value in row["params"].items():
        step, _, knob = key.rpartition(".")
        actual = by_step[step]["params"].get(knob)
        if type(actual) is not type(value) or actual != value:  # a step's own retry (RetryWith) replaced it
            return dict(row, status="failed", reason=f"the worker did not apply {key}={value}, it ran with {actual}")
    final = by_step["signoff"]
    _require(final["outputs"]["signoff"] in final["artifacts"], "missing signoff evidence")
    for name in dict.fromkeys([*goals.directions, *goals.bounds]):
        step, _, metric = name.partition(".")
        a = by_step[step]
        _require(a["operation"] == step, "unexpected metric producer")
        value = tune._measured(SimpleNamespace(**a)).get(metric)
        if tune_goals.finite(value):
            row["metrics"][name] = value
            row["producers"][name] = a["id"]
    return tune_goals.assess(row, goals)


def select(rows, goals):
    """The winner, with slacks ranked to 1 ps as in sipath.evaluate. The report keeps their full precision."""
    return tune_goals.select([dict(row, metrics={k: round(v, SLACK_DIGITS) if k.startswith("signoff.") else v
                                                 for k, v in row["metrics"].items()})
                              for row in rows if row["status"] == "feasible"], goals)


def _execute(job, row, target):
    wd = job.path / row["directory"]
    changes = tune_space.overrides(row["params"], job.steps)
    flow, items, cfg = designfile.prepare(job.design, str(wd), overrides=changes, config=job.config)
    try:
        _require(flow.inputs["digest"] == target, "proposal target differs from trusted worker inputs")
        _require(not any(v for k, v in flow.inputs.items() if k.startswith("unverified_")),
                 "incomplete worker input provenance")
        designfile.run_items(flow, items, cfg)
        _require(flow._measured_input_digest() == target, "worker inputs changed during evaluation")
        raw = (wd / "graph.json").read_bytes()
        row["graph_sha256"] = hashlib.sha256(raw).hexdigest()
        return assess(row, json.loads(raw), target, job.goals)
    except KeyboardInterrupt:
        flow.cancel()
        raise
    except StepFailed as exc:
        return dict(row, status="failed", reason=str(exc))
    finally:
        flow.close()


def evaluate(design, spec, baseline, doc, workdir):
    job = tune.Campaign(design, spec, workdir, config=Config.load(**designfile.file_config(design)))
    job.path.mkdir(parents=True, exist_ok=False)
    path = job.path / "evaluation.json"
    report = dict(schema="sipath.evaluation/v1", policy=job.identity, baseline=baseline,
                  status="running", trials=[], winner=None)
    try:
        rows = points(job, baseline, doc)
        report["target"] = doc["target"]
        for row in rows:
            tune._write(path, report)
            result = _execute(job, row, doc["target"])
            report["trials"].append(result)
            if not row["id"] and result["status"] != "feasible":
                report.update(status="rejected", reason="baseline did not qualify")
                break
        else:
            report.update(select(report["trials"], job.goals), status="completed")
    except KeyboardInterrupt:
        report.update(status="cancelled", reason="interrupted")
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, OverflowError) as exc:
        report.update(status="rejected", reason=str(exc))
        raise
    finally:
        tune._write(path, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("design", "policy", "baseline", "proposals", "workdir"):
        parser.add_argument(name)
    args = parser.parse_args(argv)
    try:
        result = evaluate(args.design, tune.read_spec(args.policy), read(args.baseline),
                          read(args.proposals), args.workdir)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, OverflowError) as exc:
        print(f"sipath.proposals: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return {"completed": 0, "cancelled": 3}.get(result["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
