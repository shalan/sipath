"""Validate literal pin selections and DEF template ownership."""
from __future__ import annotations

import re
from pathlib import Path

from .tools.openroad.ops.finish import signal_ports, signal_directions, write_abstract_lef


def pin_options(ctx):
    cfg = ctx.design.pin_placement
    if not cfg or not cfg.get("groups"):
        return cfg
    ports = ctx.design.signal_pin_names(signal_ports(ctx.session), ctx.pdk)
    groups, missing = [], []
    for group in cfg["groups"]:
        pins = [n for n in group["pins"] if n in ports]
        missing.extend(n for n in group["pins"] if n not in ports)
        if pins:
            groups.append(dict(group, pins=pins))
    ctx.outputs["unmatched_pins"] = missing
    uncovered = ports - {n for g in groups for n in g["pins"]}
    if cfg.get("require_all_ports") and uncovered:
        raise ValueError(f"ports without a pin group: {sorted(uncovered)}")
    if missing and cfg.get("strict", True):
        raise ValueError(f"unmatched pin constraints: {missing}")
    return dict(cfg, groups=groups)


def _pins(path):
    from .harness import parse_def_pins
    try:
        die, dbu, pins = parse_def_pins(path)
    except (IndexError, AttributeError, ValueError) as exc:
        raise ValueError(f"invalid pin template {path}: {exc}") from exc
    if dbu <= 0:
        raise ValueError("invalid template DBU")
    return die, dbu, pins


def _diff(expected, actual, strict):
    report = dict(missing=sorted(expected-actual), extra=sorted(actual-expected))
    if strict and any(report.values()):
        raise ValueError(f"pin interface mismatch: {report}")
    return report


def _directions(text):
    result = {}
    for stmt in text.split(";"):
        name = re.match(r"\s*-\s+(\S+)", stmt)
        direction = re.search(r"\+\s+DIRECTION\s+(\w+)", stmt)
        if name and direction:
            result[name[1]] = direction[1]
    return result


def prepare_template(ctx):
    """Compare to linked ports before read_def, filter supplies only on an explicit request."""
    d = ctx.design
    cfg, path = d.pin_placement, d.floorplan_def
    text = Path(path).read_text()
    section = re.search(r"(?ms)^PINS\s+(\d+)\s*;(.*?)^END PINS\b", text)
    if not section:
        raise ValueError("no DEF PINS section")
    stmts = [s for s in section[2].split(";") if s.strip()]
    die, dbu, pins = _pins(path)
    orientations = re.findall(r"\+\s+(?:PLACED|FIXED)\s*\([^)]+\)\s*(\w+)", section[2])
    if any(o != "N" for o in orientations):
        raise ValueError("checked templates require N-oriented pin rectangles")
    by_name = {p["name"]: p for p in pins}
    keep, declared = [], set()
    for stmt in stmts:
        m = re.match(r"\s*-\s+(\S+)", stmt)
        if not m or m[1] not in by_name or m[1] in declared:
            raise ValueError(f"duplicate, unplaced or malformed template pin: {stmt[:70]}")
        declared.add(m[1])
        if cfg.get("copy_power_pins", True) or by_name[m[1]]["use"] not in ("POWER", "GROUND"):
            keep.append(stmt + ";")
    if len(declared) != int(section[1]) or sum(len(re.findall(r"\+\s+LAYER\b", x)) for x in stmts) != len(pins):
        raise ValueError("template pin or rectangle count mismatch")
    signals, supplies = set(), set()
    for p in pins:
        x, y, u, v = p["rect"]
        if x >= u or y >= v or p["layer"] not in ctx.pdk.layers:
            raise ValueError(f"invalid pin geometry: {p}")
        if p["use"] in ("POWER", "GROUND"):
            supplies.add(p["name"])
            expected = d.net("VDD" if p["use"] == "POWER" else "VSS")
            if cfg.get("copy_power_pins", True) and p["net"] != expected:
                raise ValueError(f"template supply {p['net']} conflicts with {expected}")
        else:
            signals.add(p["name"])
    diff = _diff(signal_ports(ctx.session), signals, cfg.get("strict", True))
    directions = _directions(section[2])
    if directions:
        linked = signal_directions(ctx.session)
        diff["direction"] = sorted(n for n in signals & linked.keys() & directions.keys()
                                   if linked[n] != directions[n])
        if cfg.get("strict", True) and diff["direction"]:
            raise ValueError(f"template direction differs from linked ports: {diff['direction']}")
    ctx.outputs["pin_template"] = dict(diff, supplies=sorted(supplies), rectangles=len(pins),
                                        die=die, dbu=dbu, copied_power=cfg.get("copy_power_pins", True))
    if len(keep) == len(stmts):
        return path
    out = ctx.path("signal_pins.def")
    Path(out).write_text(text[:section.start()] + f"PINS {len(keep)} ;" + "".join(keep)
                         + "\nEND PINS" + text[section.end():])
    return out


def compare_abstract(d, lef, *, enforce=True):
    """Compare exported pin names, use and rectangles in the template's DBU."""
    die, dbu, pins = _pins(d.floorplan_def)
    copy = d.pin_placement.get("copy_power_pins", True)
    expected, actual = {}, {}
    supplies = set()
    template = Path(d.floorplan_def).read_text()
    directions = _directions(template[template.index("\nPINS"):template.index("END PINS")])
    exported = {}
    for p in pins:
        if p["use"] in ("POWER", "GROUND") and not copy:
            continue
        if p["use"] in ("POWER", "GROUND"):
            supplies.add(p["name"])
        rect = tuple(v - die[i % 2] for i, v in enumerate(p["rect"]))
        expected.setdefault(p["name"], set()).add((p["use"], p["layer"], rect))
    text = Path(lef).read_text()
    for name, body in re.findall(r"(?ms)^\s*PIN\s+(\S+)(.*?)^\s*END\s+\1\s*$", text):
        use = (re.search(r"\bUSE\s+(\S+)", body) or [None, "SIGNAL"])[1]
        if use in ("POWER", "GROUND") and name not in expected:
            continue  # additional PDN pins are generated by physical
        exported[name] = (re.search(r"\bDIRECTION\s+(\w+)", body) or [None, None])[1]
        shapes = actual.setdefault(name, set())
        layer = None
        for ly, rect in re.findall(r"\bLAYER\s+(\S+)\s*;|\bRECT\s+([^;]+);", body):
            if ly:
                layer = ly
            else:
                shapes.add((use, layer, tuple(round(float(x) * dbu) for x in rect.split())))
    diff = _diff(set(expected), set(actual), False)
    def changed(name):
        if name in directions and directions[name] != exported[name]:
            return True
        if name in supplies:
            return not expected[name].issubset(actual[name])
        return expected[name] != actual[name]

    diff["changed"] = sorted(k for k in expected.keys() & actual.keys() if changed(k))
    if enforce and d.pin_placement.get("strict", True) and any(diff.values()):
        raise ValueError(f"exported LEF pin mismatch: {diff}")
    return diff


def interface_check(ctx, lef=None):
    """Record a standard check so required failures prevent harden publication."""
    import logging
    d = ctx.design
    strict = d.pin_placement.get("strict", True)
    issues = {}
    key = "pin_template" if d.floorplan_def else "unmatched_pins"
    if not d.floorplan_def and not d.pin_placement.get("groups"):
        return
    try:
        source = ctx.ancestor_output(key)
    except KeyError:
        issues["missing evidence"] = key
    else:
        if d.floorplan_def:
            issues.update({k: source[k] for k in ("missing", "extra", "direction") if source.get(k)})
        elif source:
            issues["unmatched"] = source
    if d.floorplan_def:
        if not lef:
            lef = ctx.path("pin_interface.lef")
            write_abstract_lef(ctx.session, lef, True)
        diff = compare_abstract(d, lef, enforce=False)
        ctx.outputs["pin_template_diff"] = diff
        issues.update({"lef_" + k: v for k, v in diff.items() if v})
    detail = str(issues) if issues else "Pin interface matches"
    result = dict(status="failed" if issues else "passed", required=strict, detail=detail)
    if lef:
        result["evidence"] = lef
    ctx.outputs.setdefault("checks", {})["pin_interface"] = result
    if issues and not strict:
        logging.getLogger("sipath").warning("Advisory pin interface discrepancy %s", detail)
