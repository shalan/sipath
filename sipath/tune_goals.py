"""Tuning objectives are step-qualified measurements on the selected ancestry."""
from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Goals:
    directions: dict[str, str]
    bounds: dict[str, dict]

    def priorities(self):
        return [{"metric": metric, "goal": goal} for metric, goal in self.directions.items()]

    def key(self, row):
        """Lexicographic minimization in the user's declared priority order."""
        return tuple(row["metrics"][k] * (1 if sense == "min" else -1) for k, sense in self.directions.items())


def finite(x):
    return type(x) is int or (type(x) is float and math.isfinite(x))


def parse(spec, steps):
    obj = spec.get("objectives")
    if isinstance(obj, list):
        directions = {}
        for entry in obj:
            if (not isinstance(entry, dict) or entry.keys() != {"metric", "goal"} or
                    not isinstance(entry["metric"], str)):
                raise ValueError("each objective needs exactly a metric and a goal")
            if entry["metric"] in directions:
                raise ValueError(f"duplicate objective {entry['metric']}")
            directions[entry["metric"]] = entry["goal"]
        obj = directions
    bounds = spec.get("constraints", {})
    if not isinstance(obj, dict) or not obj or not isinstance(bounds, dict):
        raise ValueError("expected nonempty objectives and an optional constraints mapping")
    for name in [*obj, *bounds]:
        step, _, metric = name.rpartition(".") if isinstance(name, str) else ("", "", "")
        if step not in steps or not metric:
            raise ValueError(f"invalid metric {name!r}: expected step.metric on the evaluated flow")
    for name, direction in obj.items():
        if direction not in ("min", "max"):
            raise ValueError(f"{name}: expected min or max")
    for name, limits in bounds.items():
        if (not isinstance(limits, dict) or not limits or set(limits) - {"min", "max"} or
                not all(finite(v) for v in limits.values())):
            raise ValueError(f"{name}: expected finite min and/or max bounds")
        if "min" in limits and "max" in limits and limits["min"] > limits["max"]:
            raise ValueError(f"{name}: min exceeds max")
    return Goals(obj, bounds)


def check_names(measured, goals):
    """A key that no trial has recorded by the first successful evaluation is usually a bad tuning file.
    A key that only this trial lacks, or that is null or non-finite, remains a per-trial rejection."""
    missing = sorted((goals.directions.keys() | goals.bounds.keys()) - set(measured))
    if missing:
        steps = {name.rpartition(".")[0] for name in missing}
        available = sorted(k for k in measured if k.rpartition(".")[0] in steps)
        raise ValueError(f"missing tuning metrics: {', '.join(missing)}. "
                         f"Available measurements: {', '.join(available or sorted(measured)) or '(none)'}")


def assess(row, goals):
    reasons = []
    for name in dict.fromkeys([*goals.directions, *goals.bounds]):
        v = row["metrics"].get(name)
        if not finite(v):
            reasons.append(f"missing or non-finite {name}")
            continue
        for side, bound in goals.bounds.get(name, {}).items():
            if (side == "min" and v < bound) or (side == "max" and v > bound):
                reasons.append(f"{name}={v} violates {side} {bound}")
    if reasons:
        return dict(row, status="ineligible", reason=", ".join(reasons))
    return dict(row, status="feasible")


def ranked(rows, goals):
    return sorted((row for row in rows if row["status"] == "feasible"),
                  key=lambda row: (goals.key(row), row["id"]))


def select(rows, goals):
    # In this order a later point can never dominate an earlier one. Equal
    # objective vectors share a comparison but keep all their trial IDs.
    front = {}
    for row in ranked(rows, goals):
        key = goals.key(row)
        if key not in front and any(all(x <= y for x, y in zip(other, key)) for other in front):
            continue
        front.setdefault(key, []).append(row["id"])
    ids = [i for group in front.values() for i in group]
    return {"winner": ids[0] if ids else None, "pareto": ids}
