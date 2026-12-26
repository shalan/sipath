"""A bounded grid of implementation parameters. Check every axis before tool startup."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import random
import math

from . import params

# Keep verification policy, design constraints and tool resources out of the search.
KNOBS = {
    "synth": "abc abc_sweep synth_fallback synth_abc abc_target abc_wire_load abc_boundary retime "
             "clock_gating clock_gating_min_flops port_buffers",
    "macros": "method seed samples channel pin_clearance analog_weight target_util",
    "place": "density seed routability_driven improve_placement timing_driven repair_tie_fanout remove_buffers "
             "max_util pin_max_wire",
    "cts": "distance_between_buffers sink_clustering_size sink_clustering_levels lift_clock_gates",
    "route_digital": "iters antenna_rounds pin_access repair_after_grt",
    "route_repair": "rounds max_patch_nets drv_sizing setup_repair drv_passes drv_max_util "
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


def _range_size(low, high, step):
    if step <= 0 or high < low:
        raise ValueError("invalid grid range")
    return 1 + (Fraction(str(high)) - Fraction(str(low))) // Fraction(str(step))


def grid_size(space):
    """Size of a saved grid, without the original design file or an enumeration.

    Seeds move existing points to the front. Only integer ranges can omit
    the stride on a grid.
    """
    if not isinstance(space, dict) or not space:
        raise ValueError("missing grid axes")
    return math.prod(len(a) if isinstance(a, list) else _range_size(a["low"], a["high"], a.get("step", 1))
                     for a in space.values())


@dataclass(frozen=True)
class Axis:
    kind: str
    choices: tuple = ()
    low: int | float | None = None
    high: int | float | None = None
    step: int | float | None = None

    @property
    def count(self):
        if self.choices:
            return len(self.choices)
        if self.step is not None:
            return _range_size(self.low, self.high, self.step)
        return None

    def at(self, index):
        if self.choices:
            return self.choices[index]
        if self.kind == "int":
            return self.low + index * self.step
        return float(Fraction(str(self.low)) + index * Fraction(str(self.step)))


def _axis(name, spec, steps):
    p = parameter(name, steps)
    step = name.rpartition(".")[0]
    if isinstance(spec, list):
        if not spec:
            raise ValueError(f"{name}: empty set of choices")
        for value in spec:
            if value is None or isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"{name}: expected a finite value")
            p.check(step, value)
        if len(set(spec)) != len(spec):
            raise ValueError(f"{name}: duplicate choices")
        return Axis("categorical", tuple(spec))
    if (not isinstance(spec, dict) or set(spec) - {"low", "high", "step"} or
            not {"low", "high"} <= spec.keys() or p.type not in ("float", "int")):
        raise ValueError(f"{name}: expected a list or numeric range with low, high and optional step")
    lo, hi = spec["low"], spec["high"]
    stride = spec.get("step", 1 if p.type == "int" else None)
    for key, x in spec.items():
        if type(x) not in (int, float) or not math.isfinite(x) or (p.type == "int" and type(x) != int):
            raise ValueError(f"{name}.{key}: expected a finite {p.type}")
    for x in (lo, hi):
        p.check(step, x)
    if lo >= hi or (stride is not None and stride <= 0):
        raise ValueError(f"{name}: require low < high and positive step")
    axis = Axis(p.type, low=lo, high=hi, step=stride)
    if stride is not None and (axis.at(axis.count - 1) != hi or axis.at(1) == lo):
        raise ValueError(f"{name}: step must divide the range into distinct values")
    return axis


def parse(space, steps, backend="grid"):
    if not isinstance(space, dict) or not space or not all(isinstance(n, str) for n in space):
        raise ValueError("space needs at least one step.parameter")
    axes = {name: _axis(name, spec, steps) for name, spec in space.items()}
    for name, axis in axes.items():
        if backend == "grid" and axis.count is None:
            raise ValueError(f"{name}: continuous range needs a step for grid search")
        step, _, key = name.rpartition(".")
        if key == "abc_sweep" and (f"{step}.abc" in axes or
                                   (steps[step].get("variants") or [{}])[0].get("abc")):
            raise ValueError(f"{name}: explicit abc overrides abc_sweep")
    return axes


def grid(axes):
    """Mixed-radix enumeration, without materializing even a single large axis."""
    counts = [axis.count for axis in axes.values()]
    for index in range(math.prod(counts)):
        indices = []
        for count in reversed(counts):
            index, digit = divmod(index, count)
            indices.append(digit)
        yield {name: axis.at(i) for (name, axis), i in zip(axes.items(), reversed(indices))}


def sampled(axes, seed):
    rng = random.Random(seed)
    while True:
        yield {name: axis.at(rng.randrange(axis.count)) if axis.count is not None
               else rng.uniform(axis.low, axis.high) for name, axis in axes.items()}


def point_key(point):
    """The same validated parameters identify a measurement and a promotion slot."""
    return tuple(sorted(point.items()))


def overrides(point, steps):
    """Preserve explicitly configured parameters on the tuned steps."""
    out = {}
    for name, value in point.items():
        step, _, key = name.rpartition(".")
        base = (steps[step].get("variants") or [{}])[0]
        out.setdefault(step, {"variants": [dict(base)]})["variants"][0][key] = value
    return out


def validate_point(axes, point):
    """Plugins can propose only values from the user's validated space."""
    if not isinstance(point, dict) or point.keys() != axes.keys():
        raise ValueError(f"expected exactly the parameters {', '.join(axes)}")
    for name, axis in axes.items():
        v = point[name]
        if axis.choices:
            ok = any(type(v) is type(c) and v == c for c in axis.choices)
        elif axis.kind == "int":
            ok = type(v) is int and axis.low <= v <= axis.high and (v - axis.low) % axis.step == 0
        else:
            ok = type(v) in (int, float) and math.isfinite(v) and axis.low <= v <= axis.high
            if ok and axis.step is not None:
                i = round((v - axis.low) / axis.step)
                ok = math.isclose(axis.at(i), v, rel_tol=1e-12, abs_tol=1e-15)
                if ok:
                    point[name] = axis.at(i)
        if not ok:
            raise ValueError(f"{name}: {v!r} is outside the search space")
