"""Data-only preprocessing for the supported version 3 Classic subset."""
from __future__ import annotations

from decimal import Decimal
import re
from string import Formatter


def substitute(text, symbols, budget):
    """Expand simple fields once. Never apply Python formatting to a source value."""
    pieces = []
    for literal, name, spec, conversion in Formatter().parse(text):
        item = literal
        if name is not None:
            if spec or conversion or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
                raise ValueError("only simple {VARIABLE} references are supported")
            value = symbols.get(name)
            if type(value) not in (int, float, Decimal, str) or (isinstance(value, str) and value.startswith("dir::")):
                raise ValueError(f"need a preceding scalar value for {{{name}}}")
            item += str(value)
        budget[0] -= len(item)
        if budget[0] < 0:
            raise ValueError("expanded strings exceed the 4 MiB import limit")
        pieces.append(item)
    return "".join(pieces)


def interpolate(value, symbols, budget):
    # Keys are literal. The macro placement pass interprets array names separately.
    if isinstance(value, str) and ("{" in value or "}" in value):
        if value.startswith("dir::") and "{DESIGN_DIR}" in value:
            raise ValueError("dir:: already uses the design directory")
        value = substitute(value, symbols, budget)
        if "{" in value or "}" in value:
            # Classic 3.1.0 loads its first result again: {{NAME}} becomes the value of NAME, {{other}} an error
            raise ValueError("review literal braces, Classic 3.1 expands a version 3 string twice")
        return value
    if isinstance(value, list):
        return [interpolate(v, symbols, budget) for v in value]
    if isinstance(value, dict):
        return {k: interpolate(v, symbols, budget) for k, v in value.items()}
    return value


def placements(instances, budget):
    """Expand a bounded row-major grid of existing instances in microns."""
    for name, pos in instances.items():
        if not isinstance(pos, dict) or "array" not in pos:
            yield name, pos
            continue
        array = pos["array"]
        if (set(pos) - {"array", "orientation"} or not isinstance(array, dict)
                or set(array) != {"offset", "step", "dimensions"}):
            raise ValueError(f"{name}: expected only array and optional orientation")

        def pair(key):
            vals = array[key]
            if not isinstance(vals, list) or len(vals) != 2 or any(type(v) not in (int, float) for v in vals):
                raise ValueError(f"{name}: expected a numeric pair for {key}")
            return vals

        rows, cols = pair("dimensions")
        if any(type(n) is not int or n <= 0 for n in (rows, cols)) or rows * cols > 65536:
            raise ValueError(f"{name}: require positive integer dimensions and at most 65536 entries")
        x0, y0 = map(lambda n: Decimal(str(n)), pair("offset"))
        dx, dy = map(lambda n: Decimal(str(n)), pair("step"))
        for origin, step, count in ((x0, dx, cols), (y0, dy, rows)):
            if count > 1 and step == 0:
                raise ValueError(f"{name}: repeated axes need nonzero steps")
            # A signed progression has its extrema at the first and last cells.
            if min(origin, origin + step * (count - 1)) < 0:
                raise ValueError(f"{name}: array extends to negative coordinates")
        for y in range(rows):
            for x in range(cols):
                fields = dict(X=x, Y=y, ROW=y, COL=x, SEQ=y * cols + x)
                yield substitute(name, fields, budget), {
                    "location": [float(x0 + dx * x), float(y0 + dy * y)], "orientation": pos.get("orientation")}


def load_yaml(text, limit, parse_float=float):
    """Read the version 3 YAML subset without implicit YAML 1.1 coercions."""
    import json
    import yaml

    depth = 0
    for event in yaml.parse(text, Loader=yaml.BaseLoader):
        if getattr(event, "anchor", None) or getattr(event, "tag", None):
            raise ValueError("resolve YAML anchors, aliases and tags before migration")
        if isinstance(event, yaml.events.CollectionStartEvent):
            depth += 1
            if depth > limit:
                raise ValueError(f"YAML nesting exceeds {limit} levels")
        elif isinstance(event, yaml.events.CollectionEndEvent):
            depth -= 1

    def convert(node):
        if isinstance(node, yaml.MappingNode):
            out = {}
            for k, v in node.value:
                key = convert(k)
                if not isinstance(key, str) or key == "<<" or key in out:
                    raise ValueError(f"invalid or duplicate YAML key {key}")
                out[key] = convert(v)
            return out
        if isinstance(node, yaml.SequenceNode):
            return [convert(v) for v in node.value]
        if not isinstance(node, yaml.ScalarNode):
            raise ValueError("expected a YAML value")
        s = node.value
        if node.style is not None:
            return s
        if s in ("true", "false", "null") or re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?", s):
            return json.loads(s, parse_float=parse_float)
        if (s.lower() in ("", "~", "null", "true", "false", ".inf", "-.inf", "+.inf", ".nan")
                or re.match(r"^[+-]?(?:[0-9]|\.[0-9])", s)):
            raise ValueError(f"quote ambiguous YAML scalar {s!r} or use a JSON number")
        return s

    data = convert(yaml.compose(text, Loader=yaml.BaseLoader))
    meta = data.get("meta") if isinstance(data, dict) else None
    if not isinstance(meta, dict) or meta.get("version") != 3:
        raise ValueError("YAML migration requires explicit meta.version 3")
    return data
