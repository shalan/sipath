"""A bounded grid of implementation parameters. Check every axis before tool startup."""
from __future__ import annotations

import itertools
import math

from . import params

# Keep verification policy, design constraints and tool resources out of the search.
KNOBS = {
    "synth": "abc abc_sweep synth_fallback synth_abc abc_target abc_wire_load abc_boundary retime "
             "clock_gating clock_gating_min_flops port_buffers",
    "macros": "method seed samples placer_seconds placer_budget channel pin_clearance analog_weight target_util",
    "place": "density seed routability_driven improve_placement timing_driven repair_tie_fanout remove_buffers "
             "max_util pin_max_wire",
    "cts": "distance_between_buffers sink_clustering_size sink_clustering_levels lift_clock_gates",
    "route_digital": "iters antenna_repair antenna_rounds pin_access repair_after_grt",
    "route_repair": "rounds max_patch_nets drv_sizing setup_repair drv_passes drv_max_util antenna_repair "
                    "antenna_rounds iters",
}


def parameter(name, steps):
    step, _, key = name.rpartition(".")
    if step not in steps:
        raise ValueError(f"{name}: unknown flow step {step!r}")
    ref = steps[step].get("fn", step)
    if key not in KNOBS.get(ref, "").split():
        raise ValueError(f"{name}: not a tunable implementation parameter")
    item = steps[step]
    if item.get("adapt") or "sweep" in item or "synth_opts_sweep" in item or len(item.get("variants") or []) > 1:
        raise ValueError(f"{step}: tune a single baseline variant, without a sweep or adaptation")
    return params.DECLARED[ref][key]


def parse(space, steps):
    if not isinstance(space, dict) or not space:
        raise ValueError("space needs at least one step.parameter")
    for name, values in space.items():
        p = parameter(name, steps)
        if not isinstance(values, list) or not values:
            raise ValueError(f"{name}: expected a nonempty list of choices")
        for value in values:
            if value is None or isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"{name}: expected a finite value")
            p.check(name.rpartition(".")[0], value)
    return space


def grid(space):
    for point in itertools.product(*space.values()):
        yield dict(zip(space, point))


def overrides(point, steps):
    """Preserve explicitly configured parameters on the tuned steps."""
    out = {}
    for name, value in point.items():
        step, _, key = name.rpartition(".")
        base = (steps[step].get("variants") or [{}])[0]
        out.setdefault(step, {"variants": [dict(base)]})["variants"][0][key] = value
    return out
