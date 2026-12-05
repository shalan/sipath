"""Checks on the per-corner Liberty timing models of a hardened macro (step ``views``).

The models come from OpenSTA's ``write_timing_model``. These functions read
what it wrote: the delay arcs of each model (``delay_arcs``), the nominal
process, voltage and temperature of a Liberty header (``nominal_pvt``, set on
a model by ``set_nominal_pvt``), and ``check_models``. That check compares the
models with each other: every model must have the same arcs, and a faster
corner may not be slower than a slower one on any arc. Arcs with an entry at
or below zero in any corner are left out of the order (#57): such values are a
difference of two delays (e.g. the opposite-edge arc of a gated clock output),
not one path's delay, and need not grow from ff to ss.
"""
from __future__ import annotations

import fnmatch
import re

_PVT_KEYS = ("nom_process", "nom_voltage", "nom_temperature")
# faster to slower; corners whose process is not here are not ordered
PROCESS_RANK = {"ff": 0, "tt": 1, "ss": 2}
# interconnect corners, less to more delay; corners with other rc names are compared only with the same rc
RC_RANK = {"min": 0, "nom": 1, "max": 2}
TOLERANCE_NS = 1e-4  # the models print five decimals


def nominal_pvt(lib: str, head_lines: int = 400) -> dict[str, float]:
    """``nom_process``, ``nom_voltage`` and ``nom_temperature`` from a Liberty
    file's header (its first ``head_lines`` lines; cell libraries are large)."""
    out = {}
    with open(lib, errors="replace") as f:
        for k, line in enumerate(f):
            if k >= head_lines:
                break
            m = re.match(r"\s*(nom_process|nom_voltage|nom_temperature)\s*:\s*([-+0-9.eE]+)\s*;", line)
            if m:
                out[m.group(1)] = float(m.group(2))
    return out


def set_nominal_pvt(path: str, pvt: dict[str, float]) -> None:
    """Write ``pvt`` into a model's header. Keys the header lacks are added
    after its ``library (...) {`` line."""
    with open(path) as f:
        text = f.read()
    for key in _PVT_KEYS:
        if key not in pvt:
            continue
        line = f"  {key:<31}: {pvt[key]:g};"
        text, n = re.subn(rf"^[ \t]*{key}\s*:.*?;[ \t]*$", line, text, count=1, flags=re.M)
        if not n:
            text = re.sub(r"^(library\s*\([^)]*\)\s*\{[ \t]*)$", lambda m: m.group(1) + "\n" + line, text, count=1,
                          flags=re.M)
    with open(path, "w") as f:
        f.write(text)


def delay_arcs(text: str) -> dict[tuple, list[float]]:
    """The delay tables (``cell_rise``, ``cell_fall``) of a model, keyed by
    (pin, related pin, timing type, timing sense, table). Constraint tables
    (setup, hold) are left out. A key that repeats gets a count."""
    arcs: dict[tuple, list[float]] = {}
    pin, timing, depth, timing_depth = None, None, 0, None
    table, values = None, None
    for raw in text.splitlines():
        line = raw.strip()
        m = re.match(r'pin\s*\(\s*"?([^")]+?)"?\s*\)\s*\{', line)
        if m:
            pin = m.group(1)
        elif re.match(r"timing\s*\(\s*\)\s*\{", line):
            timing, timing_depth = {}, depth
        elif timing is not None:
            m = re.match(r'(related_pin|timing_type|timing_sense)\s*:\s*"?([^";]*)"?\s*;', line)
            if m:
                timing[m.group(1)] = m.group(2).strip()
            m = re.match(r"(cell_rise|cell_fall)\s*\(", line)
            if m:
                table, values = m.group(1), None
            if table and line.startswith("values"):
                values = ""
            if table and values is not None:
                values += line
                if ");" in line:
                    nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?",
                                                         values.split("(", 1)[1])]
                    timing.setdefault("_tables", []).append((table, nums))
                    table, values = None, None
        depth += line.count("{") - line.count("}")
        if timing is not None and depth <= timing_depth:
            for name, nums in timing.get("_tables", []):
                base = (pin, timing.get("related_pin", ""), timing.get("timing_type", ""),
                        timing.get("timing_sense", ""), name)
                key, k = base, 1
                while key in arcs:
                    k += 1
                    key = base + (k,)
                arcs[key] = nums
            timing, timing_depth = None, None
    return arcs


def _ordered(fast: dict, slow: dict) -> bool:
    """Is corner ``fast`` expected to be no slower than ``slow`` on every arc:
    a faster process, at least the voltage, an interconnect corner no slower."""
    pf, ps = PROCESS_RANK.get(fast["process"]), PROCESS_RANK.get(slow["process"])
    if pf is None or ps is None or pf >= ps:
        return False
    vf, vs = fast["pvt"].get("nom_voltage"), slow["pvt"].get("nom_voltage")
    if vf is None or vs is None or vf < vs:
        return False
    if fast["rc"] == slow["rc"]:
        return True
    rf, rs = RC_RANK.get(fast["rc"]), RC_RANK.get(slow["rc"])
    return rf is not None and rs is not None and rf <= rs


def unordered_arcs(arcs: dict[str, dict], skip=()) -> dict[tuple, str]:
    """Arcs the order check leaves out, with the reason: an entry at or below
    zero in some corner, or a pin or related pin matching a ``skip`` pattern."""
    out = {}
    for c, by in arcs.items():
        for key, vals in by.items():
            if key in out:
                continue
            pin, rel = key[0], key[1]
            pat = next((p for p in skip if fnmatch.fnmatchcase(pin, p) or (rel and fnmatch.fnmatchcase(rel, p))), None)
            if pat:
                out[key] = f"matches {pat}"
            elif any(v <= 0 for v in vals):
                out[key] = f"entry <= 0 in {c}"
    return out


def check_models(models: dict[str, str], corners: dict[str, dict], skip=(), left_out: list | None = None) -> list[str]:
    """Problems among the per-corner models: arcs present in some models and
    not in others, and arcs where a faster corner is slower than a slower
    one (``corners[name]``: process, rc and the corner Liberty's pvt). The
    order is not checked on ``unordered_arcs`` (``skip``: pin patterns);
    ``left_out`` receives them as text."""
    arcs = {}
    for c, path in models.items():
        with open(path) as f:
            arcs[c] = delay_arcs(f.read())
    unordered = unordered_arcs(arcs, skip)
    if left_out is not None:
        left_out.extend(f"{_arc_name(k)}: {why}" for k, why in sorted(unordered.items(), key=lambda kv: str(kv[0])))
    problems = []
    names = list(models)
    every = set().union(*(set(a) for a in arcs.values())) if arcs else set()
    for c in names:
        gone = sorted(every - set(arcs[c]), key=str)
        if gone:
            problems.append(f"{c}: {len(gone)} arc(s) the other corners have are missing, e.g. "
                            f"{_arc_name(gone[0])}")
    for fast in names:
        for slow in names:
            if fast == slow or not _ordered(corners[fast], corners[slow]):
                continue
            worse = []
            for key in sorted((set(arcs[fast]) & set(arcs[slow])) - set(unordered), key=str):
                a, b = arcs[fast][key], arcs[slow][key]
                if len(a) != len(b):
                    problems.append(f"{_arc_name(key)}: {fast} has {len(a)} values, {slow} {len(b)}")
                    continue
                d = max((x - y for x, y in zip(a, b)), default=0.0)
                if d > TOLERANCE_NS:
                    i = max(range(len(a)), key=lambda j: a[j] - b[j])
                    worse.append((d, key, a[i], b[i]))
            if worse:
                worse.sort(key=lambda w: -w[0])
                d, key, x, y = worse[0]
                problems.append(f"{fast} slower than {slow} on {len(worse)} arc(s); worst {_arc_name(key)}: "
                                f"{x:g} vs {y:g} ns")
    return problems


def _arc_name(key: tuple) -> str:
    pin, rel, typ, sense, table = key[:5]
    return f"{rel + ' -> ' if rel else ''}{pin} ({typ}{', ' + sense if sense else ''}, {table})"
