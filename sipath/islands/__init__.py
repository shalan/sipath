"""Physical implementation of resolved, single-sink, non-inverting voltage crossings."""
from __future__ import annotations

from copy import deepcopy
import re


def insert(cells, crossings, approved):
    """Insert an approved shifter or prove that the occupied slot already implements it.

    Cells carry explicit input/output nets and input/output millivolts. A crossing has
    a source, a sink, a reserved slot and a fresh output net. No policy for assigning
    domains is inferred here. The caller supplies the resolved physical contracts.
    """
    design, added, kept = deepcopy(cells), [], []
    outputs = [c["out"] for c in design.values() if c.get("out")]
    if len(set(outputs)) != len(outputs):
        raise ValueError("multiple output drivers")
    used, destinations = set(), set()
    for edge in crossings:
        src, dst, slot, translated = (edge[k] for k in ("driver", "load", "slot", "translated"))
        if (slot in used or dst in destinations or src == dst or src not in cells or dst not in cells
                or slot in (src, dst) or not all(re.fullmatch(r"[A-Za-z_]\w*", x)
                                                for x in (slot, translated))):
            raise ValueError(f"ambiguous crossing or slot {slot}")
        used.add(slot)
        destinations.add(dst)
        a, b = design[src], design[dst]
        if any(not isinstance(name, str) or not name for name in (a.get("out"), b.get("in"))):
            raise ValueError(f"{slot}: missing signal binding")
        pair = (a["output_mv"], b["input_mv"])
        view = approved.get(pair)
        if (not view or pair[0] == pair[1] or any(type(mv) is not int or mv <= 0 for mv in pair)
                or not view.get("master") or not view.get("rails") or view.get("function") != "buffer"):
            raise ValueError(f"no qualified non-inverting interface for {pair}")
        cell = dict(master=view["master"], rails=deepcopy(view["rails"]), input_mv=pair[0], output_mv=pair[1],
                    **{"in": a["out"], "out": translated})
        if slot in design:
            if design[slot] != cell or b["in"] != translated:
                raise ValueError(f"{slot}: existing shifter has wrong master, direction, signal or supply")
            kept.append(slot)
        else:
            if (b["in"] != a["out"] or
                    any(translated in (c.get("in"), c.get("out")) for c in design.values())):
                raise ValueError(f"{slot}: missing edge or occupied output net")
            design[slot] = cell
            b["in"] = translated
            added.append(slot)
    for name, cell in design.items():
        if not cell.get("out"):
            continue
        for other, load in design.items():
            if load.get("in") == cell["out"] and load["input_mv"] != cell["output_mv"]:
                raise ValueError(f"unresolved voltage crossing {name} -> {other}")
    return design, {"inserted": added, "reused": kept, "remaining_crossings": []}
