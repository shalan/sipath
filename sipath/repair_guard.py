"""An optional acceptance rule for automatic repair on extracted parasitics."""
from __future__ import annotations

import json
import math
from pathlib import Path

from .eco import SLACK_TOLERANCE_NS, _slacks
from .scheduler import LayoutRejected, RetryWith
from .tools.openroad.ops import report as report_ops

KINDS = {"max slew": "slew", "max capacitance": "cap", "max fanout": "fanout"}
MARGIN_TOLERANCE = 0.001  # ns of slew, pF of load: a smaller change decides nothing, as with the slacks


def electrical(text):
    """All pins, raw limits. A clean -violators report can be empty."""
    data = {k: {"count": 0, "worst": 0.0} for k in KINDS.values()}
    kind = None
    for line in text.splitlines():
        line = line.strip()
        if line in KINDS:
            kind = KINDS[line]
        elif "(VIOLATED)" in line:
            fields = line.split()
            if not kind or len(fields) < 5 or fields[-1] != "(VIOLATED)":
                raise ValueError("unrecognized electrical violation")
            slack = float(fields[-2])
            if not math.isfinite(slack) or slack > 0:
                raise ValueError("invalid electrical slack")
            data[kind]["count"] += 1
            data[kind]["worst"] = min(data[kind]["worst"], slack)
    if text.strip() and not kind:
        raise ValueError("unrecognized electrical report")
    return data


def snapshot(ctx, stage):
    path = ctx.path(f"guard_{stage}.rpt")
    with report_ops.loop_cuts(ctx.session, ctx.design):
        setup, hold = _slacks(ctx.session)
        if any(v is None or not math.isfinite(v) for v in (setup, hold)):
            raise ValueError(f"missing {stage} setup or hold slack")
        result = report_ops.to_file(ctx.session, path, "report_check_types -max_slew -max_capacitance "
                                    "-max_fanout -violators -digits 6")
    if result.rc:
        raise ValueError(f"failed {stage} electrical report")
    return dict(setup_ns=setup, hold_ns=hold, **electrical(Path(path).read_text()))


def decide(before, after):
    """Keep positive headroom available to repair other paths. Never spend it past zero."""
    gains, loss = [], []

    def margin(name, a, b, tolerance):
        a, b = min(a, 0), min(b, 0)
        if (a == 0 and b < 0) or b < a - tolerance:
            loss.append(name)
        elif a < 0 and (b == 0 or b > a + tolerance):
            gains.append(name)
    for key in ("setup_ns", "hold_ns"):
        margin(key, before[key], after[key], SLACK_TOLERANCE_NS)
    for kind in KINDS.values():
        a, b = before[kind], after[kind]
        if a["count"] != b["count"]:
            (gains if b["count"] < a["count"] else loss).append(f"{kind}.count")
        margin(f"{kind}.worst", a["worst"], b["worst"], MARGIN_TOLERANCE)
    if loss:
        return False, "regressed " + ", ".join(loss)
    if not gains:
        return False, "no measured violation improved"
    return True, "improved " + ", ".join(gains)


def guarded(ctx, repair):
    """Reserve the scheduler's single retry for the unmodified parent, including a repair whose layout is refused."""
    from .steps.common import run_rcx
    evidence = {"parent": ctx.parent.id}
    path = Path(ctx.path("repair_guard.json"))

    def finish(decision, reason):
        evidence.update(decision=decision, reason=reason)
        path.write_text(json.dumps(evidence, sort_keys=True, allow_nan=False, indent=2) + "\n")
        ctx.outputs["repair_guard"] = dict(evidence, report=str(path))
        if decision == "rollback":
            raise RetryWith({"rounds": 0}, f"repair guard: {reason} (see {path.name})")

    def measure(stage):
        try:
            evidence[stage] = snapshot(ctx, stage)
        except (OSError, ValueError) as exc:
            finish("rollback", str(exc))

    measure("before")
    try:
        repair()
    except RetryWith as exc:
        finish("rollback", exc.reason)
    except LayoutRejected as exc:  # the repaired layout failed a routing check that the parent passed
        finish("rollback", str(exc).splitlines()[0])
    history = ctx.outputs["post_route_repair"]["rounds"]
    if not any(r.get("resized_or_added") or r.get("moved") for r in history):
        finish("unchanged", "no cell changed")
        return
    # The repair's earlier extraction precedes antenna and minimum-area repair.
    # Re-measure the actual geometry going into this checkpoint.
    run_rcx(ctx, ctx.path("route_rcx.spef"), tag="guard_final")
    measure("after")
    accept, reason = decide(evidence["before"], evidence["after"])
    finish("accept" if accept else "rollback", reason)
