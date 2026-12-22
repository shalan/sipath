"""Expand comparison policies against measured corner names, without weakening signoff."""
from __future__ import annotations

from fnmatch import fnmatchcase
import math

CHECKS = ("setup", "hold", "slew", "cap", "fanout")


def policy_error(policy):
    for check, patterns in policy.items():
        if check not in CHECKS or not isinstance(patterns, list) or not all(
                isinstance(p, str) and p for p in patterns):
            return f"expected {{check: [corner globs]}} for {CHECKS}, got {check!r}: {patterns!r}"
    return None


def resolve_policy(policy, names):
    error = policy_error(policy)
    if error:
        raise ValueError(error)
    if not names or len(set(names)) != len(names):
        raise ValueError("timing comparison requires unique corner names")
    result = {}
    for kind in CHECKS:
        selected = set()
        for pat in policy.get(kind, ["*"]):
            matches = [n for n in names if fnmatchcase(n, pat)]
            if not matches:
                raise ValueError(f"timing_policy.{kind}: {pat!r} matches no corner in {names}")
            selected.update(matches)
        result[kind] = [n for n in names if n in selected]
    return result


def compare(policy, timing):
    """Advisory classification only. Never reduce the native failure set."""
    names = timing["expected_corners"]
    sets = resolve_policy(policy, names)
    measured, warnings, failures, missing = {}, [], [], []
    for name in names:
        values = timing["corners"].get(name, {})
        drv = timing["drv_by_corner"].get(name, {})
        observed = {"setup": values.get("wns"), "hold": values.get("whs"),
                    **{k: drv.get("drv_" + k) for k in CHECKS[2:]}}
        measured[name] = observed
        if name not in timing.get("spef_corners", {}):
            missing.append({"corner": name, "check": "spef"})
        for kind, value in observed.items():
            slack = kind in ("setup", "hold")
            if (type(value) not in (int, float) or not math.isfinite(value) or
                    (not slack and (type(value) is not int or value < 0))):
                missing.append({"corner": name, "check": kind})
            elif (value < 0 if slack else value > 0):
                dest = failures if name in sets[kind] else warnings
                dest.append({"corner": name, "check": kind, "value": value})
    return {"failure_corners": sets, "measured": measured, "warnings": warnings, "failures": failures,
            "missing": missing, "scope": timing["drv_scope"], "policy_clean": not (failures or missing)}
