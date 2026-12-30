"""Conservative Icarus SDF subset. Never promote a skipped arc to a timing pass."""
from __future__ import annotations

import re


def _tree(text):
    root = []
    stack = [root]
    for word in re.findall(r'"[^"]*"|[()]|[^()"\s]+', text):
        if word == "(":
            branch = []
            stack[-1].append(branch)
            stack.append(branch)
        elif word == ")":
            if len(stack) == 1:
                raise ValueError("unbalanced SDF")
            stack.pop()
        else:
            stack[-1].append(word.strip('"'))
    if len(stack) != 1 or len(root) != 1 or not isinstance(root[0], list) or root[0][:1] != ["DELAYFILE"]:
        raise ValueError("expected one SDF DELAYFILE")
    return root[0][1:]


def _form(row, key):
    if not isinstance(row, list) or not row or not isinstance(row[0], str) or (key and row[0] != key):
        raise ValueError(f"expected SDF {key or 'form'}")
    return row[1:]


def validate(text, design, leaves, scales, corner):
    """Require one explicit cell per leaf and scalar, unconditional module paths."""
    header, cells = {}, {}
    number = r"(?:\d+(?:\.\d*)?|\.\d+)"
    for row in _tree(text):
        values = _form(row, None)
        key = row[0]
        if key != "CELL":
            if key not in ("SDFVERSION", "DESIGN", "DATE", "VENDOR", "PROGRAM", "VERSION", "DIVIDER",
                           "VOLTAGE", "PROCESS", "TEMPERATURE", "TIMESCALE") or key in header or \
                    not values or not all(isinstance(v, str) for v in values):
                raise ValueError(f"unknown or duplicate SDF header {key}")
            header[key] = "".join(values)
            continue
        if any(isinstance(d, list) and d[:1] == ["ABSOLUTE"] and ["INTERCONNECT"] in [x[:1] for x in d[1:]]
               for v in values if isinstance(v, list) and v[:1] == ["DELAY"] for d in v[1:]):
            raise ValueError("SDF INTERCONNECT delays are unsupported. Use a delay-only SDF with module IOPATH")
        if any(isinstance(v, list) and v[:1] == ["TIMINGCHECK"] for v in values):
            raise ValueError("Icarus lacks SDF TIMINGCHECK support. Use a delay-only SDF for IOPATH replay")
        if len(values) != 3:
            raise ValueError("SDF needs CELLTYPE, INSTANCE and DELAY only")
        cell, = _form(values[0], "CELLTYPE")
        instance = _form(values[1], "INSTANCE")
        if len(instance) != 1 or not isinstance(instance[0], str):
            raise ValueError(f"SDF cell {cell} needs one literal instance name")
        name = instance[0].replace("/", ".")
        if name in cells or name not in leaves or cell != leaves[name]:
            raise ValueError(f"duplicate or unbound SDF cell {cell} at {name}")
        absolute, = _form(values[2], "DELAY")
        paths = set()
        for item in _form(absolute, "ABSOLUTE"):
            arc = _form(item, "IOPATH")
            if len(arc) not in (3, 4) or any(not isinstance(x, str) or not re.fullmatch(r"[a-zA-Z_]\w*", x)
                                             for x in arc[:2]) or tuple(arc[:2]) in paths:
                raise ValueError(f"unsupported or duplicate IOPATH at {name}")
            for delay in arc[2:]:
                if (not isinstance(delay, list) or len(delay) != 1 or not isinstance(delay[0], str)
                        or not re.fullmatch(number + "(?::" + number + ":" + number + ")?", delay[0])):
                    raise ValueError("IOPATH needs a nonnegative delay or complete min:typ:max triplet")
            paths.add(tuple(arc[:2]))
        if not paths:
            raise ValueError(f"no absolute delays for {name}")
        cells[name] = sorted(paths)
    if header.get("DESIGN") != design or header.get("SDFVERSION") not in ("2.1", "3.0", "4.0"):
        raise ValueError("wrong SDF design or version")
    if not leaves or cells.keys() != leaves.keys():
        raise ValueError(f"missing SDF instances {sorted(leaves.keys() - cells.keys())}")
    units = {"1ns": -9, "1ps": -12, "1us": -6}
    tick = header.get("TIMESCALE", "").lower()
    if tick not in units or any(scale[0] != units[tick] for scale in scales.values()):
        raise ValueError("SDF and elaborated model timescales must agree")
    return {"delay": corner, "timescale": tick, "instance_count": len(cells), "leaf_count": len(leaves),
            "iopath_count": sum(map(len, cells.values())), "iopaths": cells, "timing_checks": "unsupported"}
