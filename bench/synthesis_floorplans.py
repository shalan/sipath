"""Replay a completed synthesis matrix across common, predeclared floorplans.

Run after synthesis_matrix.py. The input is its run directory, including
the original netlists. The replay itself only runs OpenROAD.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from importlib.metadata import version
from itertools import combinations
import json
import os
import re
from pathlib import Path
import subprocess
import sys

import synthesis_matrix as m


def plans(design):
    """Vary one requested parameter at a time, independently of netlist area."""
    base = m.PLACEMENT[design]
    side, density = base["core_side_um"], base["density"]
    # Smaller cores are feasible for every recipe at the higher density.
    # Use that same density for all three points in the core-size sweep.
    dense = dict(base, density=round(density + 0.10, 2))
    return {"reference": dict(base),
            "plus5": dict(base, density=round(density + 0.05, 2)),
            "plus10": dense,
            "smaller": dict(dense, core_side_um=round(side * 0.95, 2)),
            "larger": dict(dense, core_side_um=round(side * 1.05, 2))}


def validate_source(report, revision):
    if (report["pdk"] != revision or report["tools"] != m.TOOLS or report["corner"] != "ss_100C_1v60"
            or report["judge_sha256"] != hashlib.sha256(m.JUDGE.encode()).hexdigest()):
        raise ValueError("expected a two-stage matrix with the same tools, judge, library and PDK")
    rows = report["results"]
    keys = {(r["design"], r["recipe"]) for r in rows}
    designs, recipes = {d for d, _ in keys}, {k for _, k in keys}
    if not keys or len(keys) != len(rows) or len(keys) != len(designs) * len(recipes):
        raise ValueError("expected one source row per design and recipe")
    for row in rows:
        name, recipe = row["design"], row["recipe"]
        if (name not in m.DESIGNS or recipe not in m.RECIPES or row["status"] != "measured"
                or row["floorplan"] != m.PLACEMENT[name] or row["requested"] != m.RECIPES[recipe]):
            raise ValueError(f"invalid source case {name} {recipe}")


def netlist(source, row, top):
    folder = source / row["design"] / row["recipe"]
    if row["recipe"] == "sipath":
        path = folder / "run/synth/0" / (top + ".synth.v")
    else:
        path = folder / "runs/matrix/final/nl" / (top + ".nl.v")
    if not row["netlist"] or m.flows.sha256(path) != row["netlist"]:
        raise ValueError(f"missing or changed mapped netlist {path}")
    return path


def measure(folder, row, workload, lib, net, plan):
    folder.mkdir(parents=True)
    (folder/"judge.tcl").write_text(m.JUDGE)
    env = dict(os.environ, MATRIX_LIB=str(lib), MATRIX_TOP=workload["top"], MATRIX_NETLIST=str(net),
               MATRIX_SDC=workload["sdc"], MATRIX_CLOCK=workload["clock_port"],
               MATRIX_SIDE=str(plan["core_side_um"]), MATRIX_DENSITY=str(plan["density"]))
    m.run([str(Path(sys.executable).parent/"openroad"), "-no_init", "-no_splash", "-threads", "2",
           "-exit", "judge.tcl"], folder, "judge", env)
    log = (folder/"judge.log").read_text()
    # OpenROAD can silently change the target to the minimum feasible
    # density for just one netlist. Do not compare it with the other recipes.
    densities = re.findall(r"Placement target density:\s*([0-9.]+)", log)
    if len(densities) != 1 or float(densities[0]) != plan["density"]:
        raise ValueError(f"unconfirmed placement density {plan['density']} (observed {densities})")
    period = workload["clock_period_ns"]
    if any(row[k] != v for k, v in m.measurement(log, period).items()):
        raise ValueError("mapped result differs from the source")
    placed = m.measurement(log, period, "PLACED")
    if plan == m.PLACEMENT[row["design"]] and placed != row["placed"]:
        raise ValueError("reference placement differs from the source")
    return dict(placed, target_density=float(densities[0]))


def replay(net, out, row, workload, lib):
    name, recipe = row["design"], row["recipe"]
    results = {}
    for label, plan in plans(name).items():
        folder = out/name/recipe/label
        try:
            results[label] = measure(folder, row, workload, lib, net, plan)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            results[label] = {"error": str(exc)}
    return dict(design=name, recipe=recipe, netlist=row["netlist"], placements=results)


def slacks(row):
    values = [row["placements"].get(label, {}).get("setup_slack_ns") for label in plans(row["design"])]
    return values if None not in values else None


def reversals(rows):
    """Count a reversal only when each recipe wins strictly on at least one common plan."""
    changes = []
    for left, right in combinations(rows, 2):
        if left["design"] != right["design"]:
            continue
        a, b = slacks(left), slacks(right)
        if a and b:
            deltas = [x - y for x, y in zip(a, b)]
            if min(deltas) < 0 < max(deltas):
                changes.append([left["design"], left["recipe"], right["recipe"]])
    return changes


def table(rows):
    lines = ["| Design | Recipe | Reference | +5 pp | +10 pp | Smaller | Larger | Min | Max |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in rows:
        values = slacks(row)
        data = [f"{v:+.3f}" for v in (*values, min(values), max(values))] if values else ["incomplete"] + ["—"] * 6
        lines.append("| " + " | ".join([row["design"], row["recipe"], *data]) + " |")
    lines.extend(["", "Pairs that exchange the lead in setup slack", ""])
    pairs = reversals(rows)
    lines.extend(f"- {design} — {left} and {right}" for design, left, right in pairs)
    if any(slacks(row) is None for row in rows):
        lines.append("- Incomplete rows are excluded from ranges and pair comparisons.")
    elif not pairs:
        lines.append("- None")
    return "\n".join(lines)


def main():
    from sipath.toolchain import lock, pdk_release
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="completed two-stage matrix run directory")
    parser.add_argument("out", type=Path)
    parser.add_argument("--jobs", type=int, default=1, help="independent recipes, two OpenROAD threads each")
    args = parser.parse_args()
    if args.jobs < 1 or args.out.exists():
        parser.error("choose a positive job count and a new output directory")
    source, out = args.source.resolve(), args.out.resolve()
    pdk = Path(m.flows.pdk_root())
    rev = pdk_release(str(pdk/"sky130A"))
    if rev != lock()["pdks"]["sky130"]["version"] or version("lln-openroad") != m.TOOLS["lln-openroad"]:
        parser.error("use the pinned OpenROAD wheel and SKY130 release")
    try:
        report = json.loads((source/"matrix.json").read_text())
        validate_source(report, rev)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(f"invalid source matrix ({exc})")
    lib = pdk/"sky130A/libs.ref"/m.SCL
    out.mkdir(parents=True)
    workloads, nets = {}, {}
    for row in report["results"]:
        name = row["design"]
        if name not in workloads:
            workloads[name] = m.workload(name, out)
        w = workloads[name]
        inputs = {Path(f).name: m.flows.sha256(f) for f in [*w["rtl"], w["sdc"], lib/m.LIB]}
        if None in inputs.values() or inputs != row["inputs"]:
            parser.error(f"{name} inputs differ from the source matrix")
        try:
            nets[name, row["recipe"]] = netlist(source, row, w["top"])
        except ValueError as exc:
            parser.error(str(exc))

    def run_case(row):
        name = row["design"]
        return replay(nets[name, row["recipe"]], out, row, workloads[name], lib)

    rows = []
    results = dict(source_sha256=m.flows.sha256(source/"matrix.json"), judge_sha256=report["judge_sha256"],
                   pdk=rev, corner=report["corner"], openroad=m.TOOLS["lln-openroad"],
                   floorplans={name: plans(name) for name in workloads}, results=rows)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for row in pool.map(run_case, report["results"]):
            rows.append(row)
            print(row["design"], row["recipe"], slacks(row) or "incomplete", flush=True)
            (out/"floorplans.json").write_text(json.dumps(results, indent=2)+"\n")
    (out/"floorplans.md").write_text(table(rows)+"\n")
    return int(any(slacks(row) is None for row in rows))


if __name__ == "__main__":
    sys.exit(main())
