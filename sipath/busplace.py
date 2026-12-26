"""Joint, deterministic channel candidates for banks on a common write bus."""
from __future__ import annotations

import math
import re
from collections import defaultdict

from .chip import _master_pins
from .macroplace import ALL_ORIENTS, orient_side, oriented_size, violation
from .powerconnect import _xf
from .tools.openroad.ops import macros as ops


def shared(inputs, ports=None, minimum=4):
    """Match (input pin, net) fanout signatures, within a single master.
    Each net counts once. A tied bus must not become a 32-bit group."""
    fanout = defaultdict(list)
    for inst, pins in sorted(inputs.items()):
        for pin, net in pins.items():
            bit = re.fullmatch(r"(.+)\[\d+\]", pin)
            if not bit:
                continue
            port = bit[1]
            if ports is not None:
                if port not in ports:
                    continue
            elif not re.fullmatch(r"(?:d|di|din|data|wdata|data_in|d_in)\d*", port, re.I):
                continue
            fanout[port, pin, net].append(inst)
    groups = defaultdict(dict)
    for (port, pin, net), banks in sorted(fanout.items()):
        if len(banks) >= 2:
            groups[tuple(banks), port].setdefault(net, pin)
    return [(banks, port, nets) for (banks, port), nets in groups.items() if len(nets) >= minimum]


def _anchors(low, high, start, step, center=True):
    # Five evenly spaced grid points including both legal extremes. A group that leaves other macros to place
    # starts at the edges: in the middle it can leave less than a macro of room on every side.
    lo, hi = -((start - low) // step), (high - start) // step
    if hi >= lo:
        for k in (2, 0, 4, 1, 3) if center else (0, 4, 1, 3, 2):
            yield start + (lo + (hi - lo) * k // 4) * step


def _center(shapes):
    return tuple(sum(int(r[i]) + int(r[i + 2]) for r in shapes) / (2 * len(shapes)) for i in (0, 1))


def _hpwl(points):
    return sum(max(axis) - min(axis) for axis in zip(*points))


def channel(banks, size, points, allowed, core, grid, keepouts, placed, rules, mbox, center=True):
    """Try two rows or two columns. A trial has no effect on the database."""
    w, h = size
    x, y = (sum(axis) / len(points) for axis in zip(*points))
    side = min(((x, "left"), (w - x, "right"), (y, "bottom"), (h - y, "top")))[1]
    rx, ry, sw, rh = grid
    boxes = [mbox(m, m.orient, 0, 0) for m in banks]
    halo = max(b.halo for b in boxes)
    guard = rules.analog_guard if any(b.analog for b in boxes) else 0
    gap = math.ceil(max(2 * halo + guard, rules.channel, rules.pin_clearance))
    best = None
    n = (len(banks) + 1) // 2
    for first, second in (("top", "bottom"), ("right", "left")):
        across = first == "top"
        choices = []
        for row, facing in enumerate((first, second)):
            choices.append([o for o in ALL_ORIENTS if orient_side(side, o, w, h) == facing
                            and all(o in allowed[m.inst] for m in banks[row::2])])
        for a in choices[0]:
            for b in choices[1]:
                W, H = oriented_size(w, h, a)
                dx = -(-(W + gap) // sw) * sw
                dy = -(-(H + gap) // rh) * rh
                width = W + dx * (n - 1 if across else 1)
                height = H + dy * (1 if across else n - 1)
                for X in _anchors(core[0] + halo, core[2] - width - halo, rx, sw, center):
                    for Y in _anchors(core[1] + halo, core[3] - height - halo, ry, rh, center):
                        trial = []
                        for i, m in enumerate(banks):
                            lane, row = divmod(i, 2)
                            o = (a, b)[row]
                            x = X + dx * (lane if across else row)
                            y = Y + dy * (row if across else lane)
                            box = mbox(m, o, x, y)
                            if violation(box, placed + [p[0] for p in trial], core, keepouts, rules):
                                break
                            trial.append((box, o, x, y))
                        else:
                            cost = sum(_hpwl([_xf(o, px, py, x, y, w, h) for _, o, x, y in trial])
                                       for px, py in points)
                            if best is None or cost < best[0]:
                                best = cost, trial
                            # The input-pin spans are translation invariant for this pair.
                            break
                    else:
                        continue
                    break
    return best


def place_groups(ctx, autos, core, grid, keepouts, placed, rules, mbox, dbu):
    s, p = ctx.session, ctx.params
    instances = {m.inst: m for m in autos}
    allowed = {m.inst: p.get("orients") or m.orients or [m.orient] for m in autos}
    for name, choices in allowed.items():
        if set(choices) - set(ALL_ORIENTS):
            raise ValueError(f"unknown orientation in {choices} for {name}")
    by_master = defaultdict(dict)
    for name in instances:
        by_master[ops.master_name(s, name)][name] = ops.signal_inputs(s, name)
    out, records = {}, []
    for master, inputs in sorted(by_master.items()):
        groups = shared(inputs, p.get("bus_ports"), p.get("bus_min_bits", 4))
        if not groups:
            continue
        w, h, pins = _master_pins(s, master)
        centers = {pin: _center(rects) for pin, _, _, rects in pins if rects}
        # Prefer the largest number of shared sink connections, with stable ties.
        for names, port, nets in sorted(groups, key=lambda g: (-len(g[0]) * len(g[2]), g[0], g[1])):
            if out.keys() & set(names):
                continue
            record = dict(banks=list(names), port=port, bits=len(nets), pins=sorted(nets.values()))
            records.append(record)
            if set(nets.values()) - centers.keys():
                record["fallback"] = "missing data pin geometry"
                continue
            result = channel([instances[name] for name in names], (w, h), [centers[n] for n in nets.values()],
                             allowed, core, grid, keepouts, placed, rules, mbox, len(names) == len(autos))
            if result is None:
                record["fallback"] = "no legal facing candidate"
                continue
            cost, trial = result
            record["input_hpwl_um"] = round(cost / dbu, 3)
            for box, orient, x, y in trial:
                ops.set_position(s, box.inst, orient, x, y)
                placed.append(box)
                out[box.inst] = dict(mode="auto", method="bus", orient=orient, loc_um=[x / dbu, y / dbu])
    ctx.outputs["bus_groups"] = records
    return out
