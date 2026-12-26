"""Successive promotion policies over prefixes of an otherwise unchanged flow."""
from __future__ import annotations

from dataclasses import dataclass

from . import tune_goals, tune_space


def prefix(items, through):
    """The resolved flow ``items`` up to and including step ``through``."""
    for i, (name, *_) in enumerate(items):
        if name == through:
            return items[:i+1]
    raise ValueError(f"stage endpoint {through!r} missing from resolved flow")


@dataclass(frozen=True)
class Stage:
    through: str
    keep: int
    goals: tune_goals.Goals

    def observation(self, row, decision):
        return dict(through=self.through, decision=decision, reason=row.get("reason"),
                    reused_from=row.get("reused_from"),
                    metrics=row.get("metrics", {}), scope=row.get("scope"),
                    execution=row.get("execution"), verification=row.get("verification"))

    def promote(self, candidates):
        # A cached observation may come from an earlier batch. Only compare
        # eligible proposals competing for places in this batch.
        first = {}
        promoted = set()
        for row in tune_goals.ranked(candidates, self.goals):
            key = tune_space.point_key(row["params"])
            if key in first:
                row.setdefault("reused_from", first[key])
                row["reason"] = f"duplicate of trial {first[key]} at {self.through}"
                continue
            first[key] = row["id"]
            if len(promoted) < self.keep:
                promoted.add(row["id"])

        for r in candidates:
            # Stage measurements cannot double as final measurements.
            if r["id"] in promoted:
                r.update(status="promoted")
            elif r["status"] != "failed":
                r.update(status="pruned", reason=r.get("reason", f"outside top {self.keep} at {self.through}"))
            r.setdefault("stages", []).append(self.observation(r, r["status"]))
            for key in ("metrics", "scope", "execution", "verification", "reused_from"):
                r.pop(key, None)


def parse(spec, steps, limit):
    stages = spec.get("stages", [])
    if not isinstance(stages, list) or ("batch_size" in spec and not stages):
        raise ValueError("expected a list of stages, required when using batch_size")
    batch = spec.get("batch_size", limit if stages else 1)
    if type(batch) is not int or not 1 <= batch <= limit:
        raise ValueError("batch_size must be between 1 and max_trials")
    names = list(steps)
    previous, bound = -1, batch
    result = []
    for stage in stages:
        if not isinstance(stage, dict) or stage.keys() - {"through", "keep", "objectives", "constraints"}:
            raise ValueError("invalid tuning stage")
        through, keep = stage.get("through"), stage.get("keep")
        if through not in names[:-1] or names.index(through) <= previous:
            raise ValueError(f"stages must advance in flow order before the final step: {through!r}")
        if type(keep) is not int or not 1 <= keep <= bound:
            raise ValueError(f"{through}: keep must be between 1 and {bound}")
        previous, bound = names.index(through), keep
        available = names[:previous + 1]
        for name in available:
            item = steps[name]
            if item.get("keep", 1) > 1 and (item.get("verify_at") or item.get("decide_at")) not in available:
                raise ValueError(f"{through}: cannot split the bounded search starting at {name}")
        result.append(Stage(through, keep, tune_goals.parse(stage, available)))
    return result, batch
