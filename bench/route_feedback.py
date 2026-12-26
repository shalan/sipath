"""Paired route-feedback experiment on a dense public SKY130 UART block."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import random
import statistics

from sipath import designfile, route_feedback, steps, tune, verdict
from sipath.scheduler import StepFailed

ARMS = ("baseline", "feedback", "random")
STARTS = (0.72, 0.77, 0.82)
UTILIZATION = 0.60
BINS = 8
SEED = 621


def controls(report, interventions, seed):
    """Uniform sampling without replacement from the entire equal-area grid, including empty tiles."""
    x, y, u, v = report["core_um"]
    n = report["bins"]
    dx, dy = (u - x) / n, (v - y) / n
    chosen = random.Random(seed).sample(range(n * n), len(interventions))
    result = []
    for cell, intervention in zip(chosen, interventions):
        i, j = divmod(cell, n)
        box = [x + i * dx, y + j * dy, min(u, x + (i + 1) * dx), min(v, y + (j + 1) * dy)]
        result.append(dict(box=box, max_density=intervention["max_density"]))
    return result


def probe(flow, path):
    # Identical diagnostic budget in each arm, isolated from the scored graph.
    diagnostic = flow.fork(flow.head, str(path))
    try:
        try:
            diagnostic.step("route_digital", steps.route_digital, parent=diagnostic.head,
                            variants=[dict(iters=1, feedback_bins=BINS, max_drc=0)])
        except StepFailed as exc:
            if "DRC violations after detailed routing" not in str(exc):
                raise
        route = diagnostic.steps["route_digital"].attempts[-1]
        report = json.loads(Path(route.outputs["route_feedback"]).read_text())
        if report["fingerprint"] != route.fingerprint or report["attempt"] != route.id:
            raise ValueError("unexpected probe identity")
        return report
    finally:
        diagnostic.close()


def arm(source, spec, root, name, density, boxes, result):
    flow = source.fork(source.head, str(root / name))
    try:
        overrides = {"place": {"variants": [dict(density=density, blockages=boxes)]}}
        for step, ref, fn, item in designfile.resolve_steps(spec, overrides):
            if ref == "route_digital":
                result["stage"] = "diagnostic"
                report = probe(flow, root / (name + "-probe"))
                result["markers"] = sum(t["drc"] for t in report["tiles"])
                if name == "baseline":
                    result["proposal"] = route_feedback.propose(report, flow.result("place"), limit=2, density=55)
                    result["random"] = controls(report, result["proposal"], result["seed"])
            result["stage"] = step
            run = flow.step(step, fn, parent=flow.head, variants=item.get("variants"), score=item.get("score"))
            if ref == "route_repair":
                designfile.drv_passes(flow, step, fn, run)
            if ref == "route_digital":
                result["routed_drc"] = run.selected.metrics["drc"]
        check = verdict.verify(flow.graph(), require_digests=True)
        result.update(execution=check["execution"], verification=check["verification"])
        if check["execution"] == "completed" and check["verification"] == "passed":
            metrics = tune._measured(flow.result("signoff"))
            result.update(setup_ns=metrics["wns"], hold_ns=metrics["whs"],
                          area_um2=flow.result("extract").metrics["cell_area_um2"])
    except StepFailed as exc:
        result.update(execution="failed", reason=str(exc))
    finally:
        flow.close()


def measure(args):
    root, index = args
    root = root / f"start-{index}"
    root.mkdir()
    design, spec = designfile.load(str(Path(__file__).resolve().parents[1] / "sipath/examples/uart_fifo.yaml"))
    design.core_utilization = UTILIZATION
    split = next(i for i, item in enumerate(spec) if item["step"] == "place")
    source = designfile.run(design, str(root / "common"), flow_steps=spec[:split])
    row = dict(density=STARTS[index], inputs=source.inputs["digest"], tool_image=source.provenance.get("image"),
               platform=source.provenance.get("platform"), threads=source.provenance.get("threads"),
               pdk_release=(source.provenance.get("pdk_release") or {}).get("version"))
    try:
        for name in ARMS:
            boxes = [] if name == "baseline" else row["baseline"].get("proposal" if name == "feedback" else "random")
            result = row[name] = dict(seed=SEED + index, boxes=boxes)
            if name != "baseline" and not boxes:
                result.update(execution="skipped", reason="no baseline intervention")
            else:
                arm(source, spec[split:], root, name, row["density"], boxes, result)
            (root / "results.json").write_text(json.dumps(row, indent=2, allow_nan=False) + "\n")
            print(index, name, result.get("markers"), result["execution"], result.get("verification"), flush=True)
    finally:
        source.close()
    return row


def summarize(rows):
    result = {}
    for name in ARMS:
        cases = [r[name] for r in rows]
        summary = dict(starts=len(cases), verified=sum(a.get("verification") == "passed" for a in cases),
                       failed=sum(a["execution"] == "failed" or
                                  a["execution"] != "skipped" and a.get("verification") != "passed" for a in cases),
                       skipped=sum(a["execution"] == "skipped" for a in cases))
        for metric in ("markers", "setup_ns", "hold_ns", "area_um2"):
            deltas = [r[name][metric] - r["baseline"][metric] for r in rows
                      if metric in r[name] and metric in r["baseline"]]
            summary[metric] = dict(pairs=len(deltas), mean_delta=statistics.mean(deltas) if deltas else None,
                                   median_delta=statistics.median(deltas) if deltas else None)
        result[name] = summary
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workdir", type=Path)
    parser.add_argument("--jobs", type=int, choices=range(1, len(STARTS) + 1), default=1)
    args = parser.parse_args()
    root = args.workdir.resolve()
    root.mkdir(parents=True)
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(measure, [(root, i) for i in range(len(STARTS))]))
    result = dict(design="uart_fifo", utilization=UTILIZATION, rows=rows, summary=summarize(rows))
    (root / "comparison.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps(result["summary"], indent=2))
    if any(s["verified"] != s["starts"] for s in result["summary"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
