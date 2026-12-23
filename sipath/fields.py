"""Field declarations and structural checks shared by the design model and file schema."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    type: str  # str int number bool path box point dict object list[...] lib
    doc: str
    required: bool = False
    fields: dict | None = None  # for object / list[object]
    choices: tuple = ()
    allow_tuple: bool = False  # Python callers of selected list fields


def F(type_, doc, **kw):
    return Field(type_, doc, **kw)


PIN_PLACEMENT = {
    "strict": F("bool", "Fail on unmatched pins (default true)"),
    "require_all_ports": F("bool", "Require groups to cover every signal port (default false)"),
    "copy_power_pins": F("bool", "Include power and ground pins from floorplan_def (default true)"),
    "annealing": F("bool", "Use simulated annealing"),
    "groups": F("list[object]", "Ordered pin groups", allow_tuple=True, fields={
        "pins": F("list[str]", "Literal port names in order", required=True, allow_tuple=True),
        "region": F("str", "Edge and interval, for example left:5-40 or top:*", required=True)}),
    "exclude": F("list[str]", "Forbidden edge intervals (um)", allow_tuple=True),
    "min_distance": F("number", "Minimum pin spacing (um unless in_tracks)"),
    "in_tracks": F("bool", "Express minimum distance as an integer track count"),
    "corner_avoidance": F("number", "Minimum distance to a corner (um)"),
    "length": F("point", "Horizontal and vertical pin lengths (um)"),
    "extension": F("point", "Horizontal and vertical extensions (um)"),
    "thickness": F("point", "Horizontal and vertical thickness multipliers")
}


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_value(path: str, f: Field, v, errors: list):  # noqa: C901
    if v is None:
        return
    t = f.type
    ok = True
    if t in ("str", "path"):
        ok = isinstance(v, str)
    elif t == "int":
        ok = isinstance(v, int) and not isinstance(v, bool)
    elif t == "number":
        ok = _num(v)
    elif t == "bool":
        ok = isinstance(v, bool)
    elif t == "dict":
        ok = isinstance(v, dict)
    elif t == "box":
        ok = isinstance(v, (list, tuple)) and len(v) == 4 and all(_num(x) for x in v)
    elif t == "point":
        ok = isinstance(v, (list, tuple)) and len(v) == 2 and all(_num(x) for x in v)
    elif t == "lib":
        ok = isinstance(v, str) or (isinstance(v, dict) and all(isinstance(x, str) for x in v.values()))
    elif t == "object":
        if not isinstance(v, dict):
            ok = False
        else:
            check_object(path, f.fields or {}, v, errors)
    elif t.startswith("list"):
        if not isinstance(v, list) and not (f.allow_tuple and isinstance(v, tuple)):
            ok = False
        else:
            item = t[5:-1] if "[" in t else ""
            for k, x in enumerate(v):
                sub = f"{path}[{k}]"
                if item == "object":
                    if not isinstance(x, dict):
                        errors.append(f"{sub}: expected a mapping, got {type(x).__name__}")
                    else:
                        check_object(sub, f.fields or {}, x, errors)
                elif item == "pair":
                    if not (isinstance(x, (list, tuple)) and len(x) == 2 and all(isinstance(y, str) for y in x)):
                        errors.append(f"{sub}: expected a pair of layer names, got {x!r}")
                elif item:
                    _check_value(sub, Field(item, ""), x, errors)
    if not ok:
        errors.append(f"{path}: expected {t}, got {type(v).__name__} ({str(v)[:40]})")
    elif f.choices and isinstance(v, str) and v not in f.choices:
        errors.append(f"{path}: {v!r} is not one of {list(f.choices)}")


def check_object(path: str, spec: dict, data: dict, errors: list):
    for k in data:
        if k not in spec:
            errors.append(f"{path + '.' if path else ''}{k}: unknown key; known: {sorted(spec)}")
    for k, f in spec.items():
        if f.required and data.get(k) is None:
            errors.append(f"{path + '.' if path else ''}{k}: required")
        if k in data:
            _check_value(f"{path + '.' if path else ''}{k}", f, data[k], errors)
