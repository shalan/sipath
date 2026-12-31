"""Layer densities: a PDK density deck's log read into each layer's density, limits and area, and how far
a layer is from its limits. Signoff records them, the run report shows them."""

from __future__ import annotations

import re


def density_layers(text: str, limits: dict | None = None) -> tuple[float | None, dict]:
    """(the area the densities are shares of, {layer: {density, min, max, area_um2, missing_um2 or excess_um2}})
    from a density deck's log, over the whole die. A key is there only when it is known: some decks log
    each layer's area and limits, others only the clear area's share. ``limits`` (the PDK's
    signoff.density_limits) gives the limits a deck does not log; one that it logs wins."""
    m = re.search(r"\bTotal Area\s*=\s*([\d.]+)", text)
    total = float(m.group(1)) if m else None
    areas = {m.group(1): float(m.group(2)) for m in re.finditer(r"(\w+)[ \t]+Area[ \t]*=[ \t]*([\d.]+)", text)}
    out = {m.group(1): {"density": round(1 - float(m.group(2)), 9)}
           for m in re.finditer(r"(\w+?)_ca_density is (-?[\d.eE+-]+)", text)}
    for m in re.finditer(r"(\w+)[ \t]+Density % =[ \t]*(-?[\d.]+)%[ \t]*(?:\[([^\]\n]*)\])?", text):
        out[m.group(1)] = {"density": round(float(m.group(2)) / 100, 6),
                           **{k.lower(): round(float(v) / 100, 6)
                              for k, v in re.findall(r"(Min|Max) =\s*([\d.]+)%", m.group(3) or "")}}
    for layer, v in out.items():
        for k, x in ((limits or {}).get(layer) or {}).items():
            v.setdefault(k, x)
        if total and layer in areas:  # from the areas: the logged percentage has two decimals
            v["area_um2"], v["density"] = areas[layer], round(areas[layer] / total, 6)
            if "min" in v and areas[layer] < v["min"] * total:
                v["missing_um2"] = round(v["min"] * total - areas[layer], 2)
            elif "max" in v and areas[layer] > v["max"] * total:
                v["excess_um2"] = round(areas[layer] - v["max"] * total, 2)
    return total, out


def no_area(text: str) -> tuple[str, str] | None:
    """(layer, value) of the first layer whose density the deck could not measure: a share of a die with no
    area is NaN or an infinity in its log."""
    m = re.search(r"(\w+?)(?:_ca_density is|[ \t]+Density % =)[ \t]*(-?(?:NaN|Inf(?:inity)?))\b", text, re.I)
    return (m.group(1), m.group(2)) if m else None


def density_headroom(v: dict, total: float | None = None) -> tuple[bool, str] | None:
    """(inside its limits, how far from the nearer one) for a layer of density_layers; None without a limit."""
    known = bool(total) and "area_um2" in v  # then not from the rounded density: on a large die that hides some um2
    density = v["area_um2"] / total if known else v["density"]
    gaps = [(sign * (density - v[k]), k) for k, sign in (("min", 1), ("max", -1)) if k in v]
    if not gaps:
        return None
    gap, k = min(gaps)
    size = f"{abs(gap) * 100:.2f} points"
    if known:
        area = abs(gap) * total
        size = f"{area:.{1 if area >= 1 else 2}f} um2 ({size})"
    if gap < 0:
        return False, f"{size} {'short' if k == 'min' else 'over'}"
    return True, f"{size} {'above the minimum' if k == 'min' else 'below the maximum'}"


def density_outside(d: dict) -> list[str]:
    """The layers of a density result outside their limits, each with its limit and how far off it is."""
    out = []
    for layer, v in (d.get("layers") or {}).items():
        room = density_headroom(v, d.get("total_area_um2"))
        if room and not room[0]:
            k = "min" if room[1].endswith("short") else "max"
            out.append(f"{layer} {v['density']:.2%}, {k}imum {v[k] * 100:g}%, {room[1]}")
    return out
