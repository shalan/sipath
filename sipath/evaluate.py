"""Offline comparison of evaluator-owned, independently verified physical runs.

The evaluator controls the policy and receipts. Never issue a receipt for a
graph supplied by an untrusted optimizer. See docs/evaluation.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from . import verdict
from .scheduler import run_chain

GATES = ("equivalence", "drc", "density", "lvs", "antenna", "setup", "hold", "drv", "annotation", "unconstrained")
# Multipliers for a lexicographic minimum. Only fixed producers are eligible.
DIRECTION = {"setup_ns": -1, "hold_ns": -1, "cell_area_um2": 1, "power_total_w": 1}
DEFAULT_RANK = ["setup_ns", "hold_ns", "cell_area_um2"]
SLACK_DIGITS = 3  # slacks rank to 1 ps, as in the flow's own scores: less leaves it to the next objective
INVALID = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError)


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def receipt(name, workdir):
    """Pin exact graph bytes after the trusted verification worker finishes."""
    path = (Path(workdir) / "graph.json").resolve()
    return dict(name=name, graph=str(path), sha256=_digest(path.read_bytes()))


def verify_layout(flow, workdir, name):
    """Re-extract and run reference signoff in a fresh fork of a trusted, routed SiPath flow.

    Pass the flow at the checkpoint before extraction. No optimization step
    or optimizer-provided signoff script is replayed.
    """
    from .steps import extract, signoff
    source = flow.head
    _require(source and source.status == "selected" and "routed" in (source.capabilities or ()),
             "need a selected routed checkpoint")
    _require(not flow.inputs.get("plugin_code"), "use a trusted, plugin-free verification worker")
    worker = flow.fork(source, workdir)
    try:
        parent = worker.step("evaluate_extract", extract, parent=worker.head).selected
        _require(parent is not None, "extraction did not select a checkpoint")
        signed = worker.step("evaluate_signoff", signoff, parent=parent).selected
        _require(signed is not None, "signoff did not select a result")
    finally:
        worker.close()
    return receipt(name, workdir)


def _number(value, label):
    _require(type(value) in (float, int) and math.isfinite(value), f"missing or nonfinite {label}")
    return value


def _artifact(attempt, path):
    _require(path and attempt["artifacts"].get(path), f"{attempt['id']}: unrecorded artifact {path}")
    return attempt["artifacts"][path]


def _read_chain(pin):
    raw = Path(pin["graph"]).read_bytes()
    _require(_digest(raw) == pin["sha256"], "graph changed after the evaluator recorded it")
    graph = json.loads(raw)
    chain = run_chain(graph)
    _require(len(chain) >= 2 and chain[-1]["id"] == graph["head"] and
             [a["operation"] for a in chain[-2:]] == ["extract", "signoff"],
             "require final extract followed by signoff")
    inputs = graph["inputs"]
    _require(isinstance(inputs["digest"], str) and inputs["digest"] and
             not any(v for k, v in inputs.items() if k.startswith("unverified_")),
             "unverified run inputs")
    for a in chain:
        _require(a["status"] in ("selected", "kept") and a["input_digest"] == inputs["digest"],
                 f"{a['id']}: not an intact selected chain")
        _artifact(a, a["checkpoint"])
    # Compute the current verdict, including hashes. Ignore the stored verdict and metrics.json.
    result = verdict.verify(graph, require_digests=True)
    _require(not result.get("artifact_errors"), f"artifact integrity: {result.get('artifact_errors')}")
    _require(result["execution"] == "completed" and result["verification"] == "passed",
             f"execution {result['execution']}, verification {result['verification']}")
    return graph, chain, result


def measure(pin, rank, require):
    graph, chain, result = _read_chain(pin)
    extract, signoff = chain[-2:]
    checks = result["checks"]
    gates = sorted(set(GATES).union(require))
    # A required skipped check is not positive evidence. The built-in
    # harness check explicitly records when this design has no harness.
    for name, check in checks.items():
        if check.get("required") and check["status"] != "passed":
            _require(name == "harness" and check["status"] == "skipped" and check.get("detail") == "no harness",
                     f"{name} did not pass")
    for gate in gates:
        _require(checks.get(gate, {}).get("status") == "passed", f"{gate} did not pass")
        if gate in GATES and gate != "equivalence":
            _require(checks[gate]["attempt"] == signoff["id"], f"{gate} from another attempt")
    synth = next((a for a in chain if a["id"] == checks["equivalence"]["attempt"]), None)
    _require(synth and synth["operation"] == "synth", "missing synthesis equivalence evidence")
    eq = synth["outputs"]["equiv"]
    _require(eq["result"].startswith("equivalent "), "equivalence was not established")
    if eq["result"].startswith("equivalent for "):
        _require(type(eq.get("depth")) is int and eq["depth"] > 0, "missing equivalence bound")
    for key in ("signoff", "def_", "verilog", "gds"):
        _artifact(signoff, signoff["outputs"].get(key))
    report = json.loads(Path(signoff["outputs"]["signoff"]).read_bytes())
    _require(report["pass"] is True and report["gds"]["file"] == signoff["outputs"]["gds"],
             "final layout identity mismatch")
    for check, key in (("drc", "count"), ("density", "count"), ("antenna", "violations")):
        count = report[check][key]
        _require(type(count) is int and count == 0, f"invalid or nonzero {check}")
    _require(report["lvs"]["match"] is True, "LVS mismatch")
    timing = report["timing"]
    _require(timing["drv_clean"] is True and timing["unannotated_loaded"] == [] and
             timing["unconstrained"] == [] and all(type(timing[k]) is int and timing[k] == 0
             for k in ("drv_cap", "drv_slew", "drv_fanout")), "incomplete or failing timing evidence")
    corners = sorted(timing["corners"])
    spefs = extract["outputs"]["spef_corners"]
    _require(corners and sorted(timing["expected_corners"]) == sorted(spefs) == corners and
             timing["spef_corners"] == spefs and extract["metrics"]["parasitics"] == "rcx",
             "incomplete or mismatched extraction corners")
    for corner, path in spefs.items():
        _require(_artifact(extract, path) == timing["spef_digests"][corner], f"{corner}: wrong SPEF")
    values, producers = {}, {}
    for name, key in (("setup_ns", "wns"), ("hold_ns", "whs")):
        value, corner = min((_number(timing["corners"][c].get(key), f"{c}.{key}"), c) for c in corners)
        _require(value >= 0, f"negative {name} in {corner}")
        values[name] = value
        producers[name] = dict(attempt=signoff["id"], corner=corner, field=f"timing.corners.{corner}.{key}")
    for name in ("cell_area_um2", "power_total_w"):
        if name in rank:
            values[name] = _number(extract["metrics"].get(name), name)
            _require(values[name] > 0, f"nonpositive {name}")
            producers[name] = dict(attempt=extract["id"], field=f"metrics.{name}")
    sdc = timing["sdc"]
    _require(sdc["digest"], "missing SDC digest")
    scope = dict(design=graph["design"], pdk=graph["pdk"], inputs=graph["inputs"]["digest"],
                 corners=corners, sdc={k: sdc[k] for k in ("digest", "role", "library_slew", "clocks")},
                 drv_scope=timing["drv_scope"], blackboxes=report["lvs"].get("blackboxed", {}),
                 equivalence={k: eq.get(k) for k in ("result", "depth", "samples", "reset", "macro_boundary")},
                 clock_model=(eq.get("clocks") or {}).get("model"),
                 clock_domains=(eq.get("clocks") or {}).get("domains"),
                 required=sorted(report["required"]), checks=sorted(report["checks"]),
                 verification_params=[a["params"] for a in (extract, signoff)])
    return dict(values=values, producers=producers, scope=scope, head=graph["head"], notes=result["notes"],
                gates={key: checks[key] for key in gates})


def compare(policy, candidates):
    """Rank only comparable runs. The baseline must qualify and wins ties."""
    _require(set(policy) == {"baseline", "rank", "require"}, "policy needs baseline, rank and require")
    rank, required = policy["rank"], policy["require"]
    _require(isinstance(rank, list) and rank and all(isinstance(n, str) and n in DIRECTION for n in rank)
             and len(set(rank)) == len(rank), "invalid ranking objectives")
    _require(isinstance(required, list) and all(isinstance(n, str) and n for n in required),
             "invalid additional checks")
    pins = [policy["baseline"], *candidates]
    names = [p["name"] for p in pins]
    _require(all(isinstance(n, str) and n.strip() for n in names) and len(set(names)) == len(names),
             "unique run names required")
    rows, eligible = [], []
    for index, pin in enumerate(pins):
        row = {"name": pin["name"], "sha256": pin.get("sha256"), "eligible": False}
        rows.append(row)
        try:
            if index:
                _require(rows[0]["eligible"], "baseline did not qualify")
            measured = measure(pin, rank, required)
            if index:
                different = [k for k, v in measured["scope"].items() if rows[0]["scope"][k] != v]
                _require(not different, "different " + ", ".join(different))
            row.update(measured)
            values = measured["values"]
            row["delta"] = {n: values[n] - rows[0]["values"][n] for n in rank}
            score = tuple(DIRECTION[n] * (round(values[n], SLACK_DIGITS) if n.endswith("_ns") else values[n])
                          for n in rank)
            eligible.append((score, index != 0, pin["name"]))
            row["eligible"] = True
        except INVALID as exc:
            row["reason"] = str(exc)
    order = [name for _, _, name in sorted(eligible)]
    return dict(policy_sha256=_digest(json.dumps(policy, sort_keys=True).encode()), rank=rank, runs=rows,
                order=order, winner=order[0] if order else None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    base = commands.add_parser("policy", help="pin a trusted baseline and fix scoring before trials")
    base.add_argument("workdir")
    base.add_argument("--rank", choices=DIRECTION, nargs="+", default=DEFAULT_RANK)
    base.add_argument("--require", nargs="+", default=[])
    candidate = commands.add_parser("record", help="pin a trusted verification run")
    candidate.add_argument("name")
    candidate.add_argument("workdir")
    evaluate = commands.add_parser("compare", help="recheck evidence and report an ordered comparison")
    evaluate.add_argument("policy", type=Path)
    evaluate.add_argument("receipts", type=Path, nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "policy":
            obj = dict(baseline=receipt("baseline", args.workdir), rank=args.rank, require=args.require)
            baseline = compare(obj, [])["runs"][0]
            _require(baseline["eligible"], baseline.get("reason"))
        elif args.command == "record":
            obj = receipt(args.name, args.workdir)
        else:
            obj = compare(json.loads(args.policy.read_bytes()), [json.loads(p.read_bytes()) for p in args.receipts])
        print(json.dumps(obj, indent=2, allow_nan=False))
        return int(args.command == "compare" and obj["winner"] is None)
    except INVALID as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
