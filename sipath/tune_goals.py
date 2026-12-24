"""Tuning objectives are step-qualified measurements on the selected ancestry."""
import math


def parse(spec, steps):
    obj = spec.get("objectives")
    if not isinstance(obj, dict) or len(obj) != 1:
        raise ValueError("expected one objective, e.g. objectives: {extract.wns: max}")
    for name, direction in obj.items():
        step, _, metric = name.rpartition(".")
        if step not in steps or not metric or direction not in ("min", "max"):
            raise ValueError(f"invalid objective {name!r}: expected step.metric and min or max")
    return obj


def assess(row, goals):
    for name in goals:
        v = row["metrics"].get(name)
        if type(v) not in (int, float) or not math.isfinite(v):
            return dict(row, status="ineligible", reason=f"missing or non-finite {name}")
    return dict(row, status="feasible")


def select(rows, goals):
    name, direction = next(iter(goals.items()))
    best = min((r for r in rows if r["status"] == "feasible"),
               key=lambda r: r["metrics"][name] * (1 if direction == "min" else -1), default=None)
    return {"winner": best["id"] if best else None}
