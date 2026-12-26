"""Versioned, local export of SiPath design profiles and completed studies."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace

from . import fingerprint, tune, tune_goals, tune_space, verdict
from .scheduler import run_chain


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _load(path):
    raw = Path(path).read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def profile(graph):
    """Features available before placement. Path and dependency identities stay opaque."""
    inputs = graph["inputs"]
    chain = run_chain(graph)
    _require(inputs["digest"] and not any(v for k, v in inputs.items() if k.startswith("unverified_")),
             "incomplete input provenance")
    for path, expected in inputs["files"].items():
        if expected:
            _require(fingerprint.file_hash(path) == expected, f"changed input {Path(path).name}")
    features = {}
    for a in chain:
        _require(a.get("input_digest") == inputs["digest"], "mixed input identities")
        metrics = a["metrics"]
        if a["operation"] == "synth":
            for key in ("synth_cells", "synth_flops", "synth_period_ns", "synth_area_um2"):
                if _finite(metrics.get(key)):
                    features[key] = metrics[key]
        if a["operation"] == "floorplan" and _finite(metrics.get("std_util")):
            features["std_util"] = metrics["std_util"]
        if a["operation"] == "macros" and isinstance(a["outputs"].get("macros"), dict):
            features["macros"] = len(a["outputs"]["macros"])
    sdc = sorted(d for p, d in inputs["files"].items() if d and p.lower().endswith(".sdc"))
    return dict(design=graph["design"], inputs=inputs["digest"], pdk=graph["pdk"],
                # An older graph has only the PDK's description with its paths. Its exports stay as they were.
                technology=inputs["pdk"].get("technology") or fingerprint.digest(inputs["pdk"]),
                tools=fingerprint.digest([inputs[k] for k in ("tools", "code", "config", "plugin_code")]),
                constraints=fingerprint.digest([sdc, features.get("synth_period_ns")]), features=features)


def checked(graph):
    chain = run_chain(graph)
    for a in chain:
        artifacts = a.get("artifacts") or {}
        _require(a["status"] in ("selected", "kept") and a.get("checkpoint") in artifacts,
                 f"{a['id']}: missing selected checkpoint evidence")
        if "signoff" in a["outputs"]:
            _require(a["outputs"]["signoff"] in artifacts, f"{a['id']}: unrecorded signoff report")
    result = verdict.verify(graph, require_digests=True)
    _require(not result.get("artifact_errors"), "changed or missing trial artifacts")
    return chain, result


def _producer(chain, name):
    return next((a for a in reversed(chain) if a["step"].split("@")[0] == name), None)


def _trial(row, graph, identity, goals):
    chain, result = checked(graph)
    state = row["status"]
    _require(state in ("feasible", "ineligible", "failed", "pruned"), "unfinished trial")
    item = dict(id=identity, trial=row["id"], params=row["params"], status=state,
                execution=result["execution"], verification=result["verification"], metrics={}, producers={})
    if state in ("failed", "pruned"):
        _require(state == "pruned" or (result["execution"], result["verification"]) != ("completed", "passed"),
                 f"trial {row['id']} is failed but its run passed")
        return item
    replaced = {}
    for key, value in row["params"].items():
        step, _, knob = key.rpartition(".")
        producer = _producer(chain, step)
        _require(producer and knob in producer["params"], f"trial parameter mismatch: {key}")
        used = producer["params"][knob]
        if type(used) is not type(value) or used != value:
            _require(producer.get("retry_of"), f"trial parameter mismatch: {key}")
            replaced[key] = used
    if replaced:  # a step's own retry (RetryWith) measured another point than the trial asked for
        return dict(item, status="unverified", replaced=replaced)
    for key in dict.fromkeys([*goals.directions, *goals.bounds]):
        step, _, metric = key.rpartition(".")
        a = _producer(chain, step)
        if a and a["operation"] == "route_repair":
            # Multi-pass driver repair can have later numbered operations.
            for later in chain[chain.index(a) + 1:]:
                if later["operation"] != "route_repair" or not later["step"].startswith(step + "_"):
                    break
                a = later
        value = tune._measured(SimpleNamespace(**a)).get(metric) if a else None
        if state == "ineligible" and not _finite(value):
            continue
        _require(_finite(value) and _finite(row["metrics"].get(key)) and row["metrics"][key] == value,
                 f"missing or inconsistent measurement: {key}")
        item["metrics"][key] = value
        item["producers"][key] = a["id"]
    _require(tune_goals.assess(item, goals)["status"] == state, "trial feasibility disagrees with bounds")
    if result["execution"] != "completed" or result["verification"] != "passed":
        item["status"] = "unverified"
    else:
        item["checks"] = {name: check["status"] for name, check in result["checks"].items()}
    return item


def _check_completion(study):
    """Check proposal accounting before collapsing rows that share a graph."""
    spec = study["campaign"]["spec"]
    limit, count = spec["max_trials"], len(study["trials"])
    _require(type(limit) is int and 0 < count <= limit, "invalid trial count or budget")
    if "completion" in study or "completion_version" in study:
        saved = study.get("completion")
        _require(isinstance(saved, dict), "invalid tuning completion record")
        # Check only the evidence required by the saved format. Absent version means
        # the original three-field record. Extra metadata can vary between releases.
        expected = tune.completion(study, version=study.get("completion_version", 1))
        _require(type(saved.get("attempted")) is int and all(
            saved.get(key) == expected[key] for key in ("attempted", "reason", "digest")),
            "trial history differs from the completion record")
    backend = spec.get("backend", "grid")
    _require(study.get("backend", {}).get("name", backend) == backend, "inconsistent study backend")
    if backend == "grid":
        _require(count == min(limit, tune_space.grid_size(spec["space"])), "incomplete grid trial history")
    elif backend == "random":
        _require(count == limit, "incomplete random trial history")
    elif count < limit and "completion" not in study:
        raise ValueError("unknown final trial count for this plugin study. Run sipath tune --resume before export")


def _originals(study):
    """The row that describes each trial graph, by the number of its directory. In a staged study a repeated point
    goes on in the directory of the trial that measured it first, and may be the one promoted there."""
    spec = study["campaign"]["spec"]
    initial = spec.get("initial_trials", [])
    _require(len(initial) <= len(study["trials"]), "missing initial trials")
    rows, origins, directories = {}, {}, {}
    for n, row in enumerate(study["trials"], 1):
        _require(type(row["id"]) is int and row["id"] == n, "unexpected trial order")
        seed = initial[n - 1] if n <= len(initial) else None
        if seed is None:
            _require("initial_source" not in row, "unexpected initial source")
        else:
            _require(row.get("initial_source") == seed["source"] and row["params"] == seed["params"],
                     "initial point or source differs from the campaign")
        reused = row.get("reused_from")
        if reused is not None:
            _require(type(reused) is int and reused in origins, "invalid reused trial")
            first = study["trials"][reused - 1]
            _require(all(row.get(k) == first.get(k) for k in ("status", "metrics")),
                     "reused trial differs from the trial that measured it")
            source = origins[reused]
        else:
            source = directories.get(row["directory"], n) if spec.get("stages") else n
        _require(row["directory"] == f"trial-{source:04d}", "unexpected trial directory")
        origins[n] = source
        if source == n:
            directories[row["directory"]] = n
            rows[n] = (row, [n])
            continue
        prior, proposals = rows[source]
        _require(row["params"] == prior["params"], "trial directory reused for different parameters")
        _require(seed is None, "initial trials must be distinct")
        proposals.append(n)
        if reused is None and row["status"] != "pruned":
            rows[source] = (row, proposals)
    return rows


def export(workdir, *, target=False):
    root = Path(workdir)
    if target:
        graph, _ = _load(root / "graph.json")
        chain, result = checked(graph)
        _require(chain and result["execution"] == "completed", "profile requires a completed checkpoint")
        return dict(schema="sipath.profile/v1", profile=profile(graph))
    study, study_id = _load(root / "tuning.json")
    _require(study["status"] == "completed", "study is incomplete")
    _check_completion(study)
    spec = study["campaign"]["spec"]
    names = {k.rpartition(".")[0] for k in study["campaign"]["priorities"]}
    names.update(k.rpartition(".")[0] for k in spec.get("constraints", {}))
    goals = tune_goals.parse(spec, names)
    _require(list(goals.directions) == study["campaign"]["priorities"], "changed objective order")
    records, reference, seen = [], None, set()
    for row, proposals in _originals(study).values():
        graph, identity = _load(root / row["directory"] / "graph.json")
        _require(identity not in seen, "duplicate trial graph")
        seen.add(identity)
        p = profile(graph)
        if reference is not None:
            _require(p["inputs"] == reference["inputs"], "incompatible trial inputs")
        if reference is None or len(p["features"]) > len(reference["features"]):
            reference = p
        item = _trial(row, graph, identity, goals)
        if len(proposals) > 1:
            item["proposal_trials"] = proposals
        first = study["trials"][proposals[0] - 1]
        if "initial_source" in first:
            item["initial_source"] = first["initial_source"]
        records.append(item)
    _require(records, "study contains no original trials")
    return dict(schema="sipath.experiments/v1", study=study_id, profile=reference,
                objectives=goals.priorities(), constraints=goals.bounds, trials=records,
                attempted=len(study["trials"]), budget=spec["max_trials"],
                search=fingerprint.digest({k: v for k, v in spec.items() if k != "initial_trials"}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workdir", type=Path)
    parser.add_argument("--profile", action="store_true", help="describe a target graph instead of a study")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(export(args.workdir, target=args.profile), indent=2, allow_nan=False))
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
