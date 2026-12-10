"""Adaptive rounds: what a step tries next from what its selected attempt measured.

``adapt_place`` reads the selected placement's heatmaps (placement density and
RUDY by default) and proposes two attempts: the same parameters with partial
placement blockages over the hotspot boxes (a local answer, ``max_density``;
only the hotspots whose blockages still leave the cells room, ``max_fill``),
and the same parameters with a lower global ``density`` (a global answer; only
while it stays above the cells' utilization, which global placement cannot
spread below).
Each proposal says which hotspots it answers. Registered in ``registry.ADAPTERS``.
"""
from __future__ import annotations

from .. import heatmap, params as params_mod

DEFAULTS = {"maps": ["placement", "rudy"], "max_density": 70, "density_step": 0.05, "min_density": 0.3,
            "max_blockages": 6, "max_fill": 0.85}
# max_fill: the most of the core's unblocked area the cells may take once the blockages are in. Global placement
# needs room beyond the cells' own area: OpenROAD 26Q4 adds a pin-density allowance to it (about 12% on gcd8)
# and stops (GPL-0301) when that exceeds the free area, where older releases placed the same blockages.


def _options(fn, opts):
    fn.options = opts
    return fn


def _covered(box, boxes, share: float = 0.5) -> bool:
    """``box`` mostly inside one of ``boxes`` (overlap above ``share`` of its area)."""
    area = (box[2] - box[0]) * (box[3] - box[1]) or 1.0
    return any(heatmap.overlap(box, b) / area > share for b in boxes)


def _blocked(box, max_density) -> float:
    """Area a partial blockage takes from placement (um2)."""
    return (box[2] - box[0]) * (box[3] - box[1]) * (1 - max_density / 100)


def _fitting(new, have, cfg, metrics):
    """The proposed hotspot boxes, highest peak first, whose blockages (with those already there) leave the cells
    at most ``max_fill`` of the unblocked core; the rest are skipped. All of them when the placement did not
    report its cell area and utilization (the core area follows from the two)."""
    cells, util = metrics.get("cell_area_um2"), metrics.get("std_util")
    if not cells or not util:
        return new
    core = cells / util
    # the blockages already there count as placement will get them (their own density, else the default),
    # not at the proposal's max_density (#127)
    blocked = sum(_blocked(b["box"], params_mod.blockage_density(b)) for b in have)
    out = []
    for box, why in new:
        more = _blocked(box, cfg["max_density"])
        if core - blocked - more > 0 and cells / (core - blocked - more) <= cfg["max_fill"]:
            out.append((box, why))
            blocked += more
    return out


def adapt_place(flow, attempt, cfg: dict) -> list[tuple[dict, str]]:
    cfg = {**DEFAULTS, **(cfg or {})}
    maps = (attempt.outputs or {}).get("heatmaps") or {}
    spots = [(m, h) for m in cfg["maps"] for h in (maps.get(m) or {}).get("hotspots") or []]
    if not spots:
        return []
    p = dict(attempt.params)
    out = []
    have = [b["box"] for b in p.get("blockages") or []]
    new = []
    for m, h in sorted(spots, key=lambda s: -s[1]["peak"]):
        if not _covered(h["box"], have + [b for b, _ in new]):
            new.append((h["box"], f"{m} {h['peak']:.3g} at {h['box']}"))
    room = max(0, cfg["max_blockages"] - len(have))
    new = _fitting(new, p.get("blockages") or [], cfg, attempt.metrics or {})
    if new and room:
        new = new[:room]
        blk = list(p.get("blockages") or []) + [{"box": b, "max_density": cfg["max_density"]} for b, _ in new]
        out.append(({**p, "blockages": blk},
                    f"blockages at {cfg['max_density']}% over hotspots: " + "; ".join(why for _, why in new)))
    density = params_mod.resolve("place", p, flow.pdk, flow.design).get("density")
    lower = round(density - cfg["density_step"], 3) if density is not None else None
    util = (attempt.metrics or {}).get("std_util")  # global placement cannot spread below the cells' utilization
    if lower is not None and lower >= cfg["min_density"] and (util is None or lower > util + 0.01):
        worst = max(spots, key=lambda s: s[1]["peak"])
        out.append(({**p, "density": lower},
                    f"density {density:g} -> {lower:g} for {len(spots)} hotspot(s), worst {worst[0]} "
                    f"{worst[1]['peak']:.3g}"))
    return out


_options(adapt_place, DEFAULTS)
