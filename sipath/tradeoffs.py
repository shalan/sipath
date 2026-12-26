"""Trade-off plots of a tuning study.

    python3 -m sipath tradeoffs <study> [--x metric] [--y metric] [-o out.html|out.svg]

Reads the study's ``tuning.json`` and runs nothing. The page has a plot for every pair of objectives (and of the
metrics with a bound), and a table of all trials with links to their reports. It needs no network and no other
file. An ``.svg`` output is one plot, for a document. Which trials are feasible, Pareto-optimal and chosen is what
the study decided. Only the line, the best trade-offs of the two plotted metrics, is worked out here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import html
import itertools
import json
import math
import os
from pathlib import Path
import re
from urllib.parse import quote

from .tune_goals import finite

KINDS = {"chosen": "chosen", "pareto": "Pareto-optimal", "feasible": "feasible", "rejected": "rejected"}
UNITS = {"um2": "µm²", "um": "µm", "ns": "ns", "ps": "ps", "w": "W", "mv": "mV", "mhz": "MHz", "mb": "MB",
         "seconds": "s", "pct": "%"}
CORNERS = ((re.compile(r"(?:sta_)?(?:wns|tns|whs)(?:_|$)"), "ns"), (re.compile(r"power_\w+_w(?:_|$)"), "W"))
WIDTH, HEIGHT = 760, 440
LEFT, RIGHT, TOP, BOTTOM = 84, 24, 44, 58
# Attributes, not a style sheet, so that every SVG reader draws them. The page overrides them in dark mode.
SURFACE, INK, MUTED, GRID, BLUE, ORANGE, GRAY = ("#ffffff", "#191919", "#5f5f5f", "#e4e4e4", "#257de0", "#f47230",
                                                 "#767676")


def _e(text) -> str:
    return html.escape(str(text))


def unit(name: str) -> str:
    metric = name.rpartition(".")[2]
    # a corner's name can follow the unit: power_total_w_ss_max
    return next((u for r, u in CORNERS if r.match(metric)), UNITS.get(metric.rpartition("_")[2].lower(), ""))


@dataclass
class Axis:
    name: str
    values: dict  # trial id -> finite value, in ``unit``
    goal: str | None = None  # min or max, for an objective
    bounds: dict = field(default_factory=dict)
    unit: str = ""

    @property
    def label(self) -> str:
        better = {"max": ", higher is better", "min": ", lower is better"}.get(self.goal, "")
        return self.name + (f" ({self.unit})" if self.unit else "") + better


def load(workdir) -> dict:
    path = Path(workdir) / "tuning.json"
    try:
        study = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"no tuning study in {workdir} (tuning.json is missing)") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: {exc}") from None
    if not isinstance(study, dict) or not isinstance(study.get("trials"), list) or \
            not isinstance((study.get("campaign") or {}).get("spec"), dict):
        raise ValueError(f"{path} is not a tuning study")
    return study


def goals(study) -> tuple[dict, dict]:
    """Objectives in priority order, and bounds."""
    spec = study["campaign"]["spec"]
    listed = spec["objectives"]
    listed = {o["metric"]: o["goal"] for o in listed} if isinstance(listed, list) else listed
    order = study["campaign"].get("priorities") or list(listed)  # the order survives a client that sorts keys
    return {name: listed[name] for name in order}, spec.get("constraints") or {}


def axis(study, name) -> Axis:
    objectives, bounds = goals(study)
    setting = name in study["campaign"]["spec"].get("space", {}) and name not in {**objectives, **bounds}
    values = {}
    for row in study["trials"]:
        v = (row.get("params" if setting else "metrics") or {}).get(name)
        if finite(v):
            values[row["id"]] = v
    label, scale = "" if setting else unit(name), 1
    if label == "W":
        top = max((abs(v) for v in values.values()), default=1)
        label, scale = ("W", 1) if top >= 1 else ("mW", 1e3) if top >= 1e-3 else ("µW", 1e6)
    return Axis(name, {k: v * scale for k, v in values.items()}, objectives.get(name),
                {side: v * scale for side, v in bounds.get(name, {}).items()}, label)


def choices(study) -> list[str]:
    """What the page offers as axes: objectives, bounded metrics and, for a single metric, the tuned numbers."""
    objectives, bounds = goals(study)
    names = list(dict.fromkeys([*objectives, *bounds]))
    if len(names) < 2:
        names += [n for n in study["campaign"]["spec"].get("space", {})
                  if n not in names and any(finite((r.get("params") or {}).get(n)) for r in study["trials"])]
    return names


def pairs(study, x=None, y=None) -> list[tuple[Axis, Axis]]:
    """(x, y) of every plot, the requested or first one first. The higher priority is on the y axis."""
    names = choices(study)
    recorded = {n for r in study["trials"] for n, v in (r.get("metrics") or {}).items() if finite(v)}
    for name in (x, y):
        if name is not None and name not in names and not axis(study, name).values:
            # a full flow records hundreds of metrics
            near = difflib.get_close_matches(name, sorted(recorded), 5) or names
            raise ValueError(f"no trial measured {name}. Try {', '.join(near)}, or another metric in tuning.json")
    if x is not None and x == y:
        raise ValueError("choose two different metrics")
    rest = [n for n in names if n not in (x, y)]
    y = y or next(iter(rest), None)
    x = x or next((n for n in rest if n != y), None)
    if x is None or y is None:
        raise ValueError(f"a plot needs two metrics, and this study has only {x or y}. "
                         "Name another with --x or --y")
    every = [(b, a) for a, b in itertools.combinations(names, 2) if {a, b} != {x, y}]
    axes = {n: axis(study, n) for n in {x, y, *names}}
    return [(axes[a], axes[b]) for a, b in [(x, y), *every]]


def kind(study, row) -> str:
    if row["id"] == study.get("winner"):
        return "chosen"
    if row["id"] in (study.get("pareto") or ()):
        return "pareto"
    status = row.get("status")
    return "feasible" if status == "feasible" else "rejected" if status in ("ineligible", "failed", "pruned") else \
        "unfinished"


def front(points, x: Axis, y: Axis) -> list[tuple]:
    """The (x, y) that no other point beats on both axes, from best to worst in x."""
    sx, sy = (1 if a.goal == "min" else -1 for a in (x, y))
    out = []
    for px, py in sorted(set(points), key=lambda p: (sx * p[0], sy * p[1])):
        if not out or sy * py < sy * out[-1][1]:
            out.append((px, py))
    return out


def number(v) -> str:
    if v and abs(v) < 1e-3:
        return f"{v:.3g}"
    digits = min(4, max(0, 5 - math.floor(math.log10(abs(v) or 1))))  # six figures are enough to compare trials
    text = f"{v:,.{digits}f}"
    return text.rstrip("0").rstrip(".") if digits else text


def _ticks(lo, hi):
    raw = (hi - lo) / 7
    power = 10.0 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 5, 10) if m * power >= raw * 0.999)
    digits = max(0, -math.floor(math.log10(step) + 1e-9))
    first = math.ceil(lo / step - 1e-9)
    return [(i * step, f"{i * step:,.{digits}f}") for i in range(first, math.floor(hi / step + 1e-9) + 1)]


def _range(values, bounds):
    """The points with some air. A bound counts only when it is near them: a far one would squeeze the points."""
    if not values:
        return 0.0, 1.0
    lo, hi = min(values), max(values)
    span = hi - lo
    if not span:
        span = abs(lo) * 0.1 or 1.0
    near = [b for b in bounds.values() if lo - span / 2 <= b <= hi + span / 2]
    lo, hi = min([lo, *near]), max([hi, *near])
    pad = max(hi - lo, span) * 0.09
    return lo - pad, hi + pad


def _label(study, rows) -> str:
    """The trials of one mark. Equal measurements can have different results, so the best one is named first."""
    best = min((kind(study, r) for r in rows), key=list(KINDS).index)
    named = [str(r["id"]) for r in rows if kind(study, r) == best]
    others = [str(r["id"]) for r in rows if kind(study, r) != best]

    def some(n):
        return ", ".join(n) if len(n) <= 4 else f"{len(n)} trials"
    text = some(named) if len(named) > 4 else ("trials " if len(named) > 1 else "trial ") + some(named)
    return ("chosen: " if best == "chosen" else "") + text + (f" (same point: {some(others)})" if others else "")


def _tip(study, rows, x, y) -> str:
    lines = [f"{y.name}: {number(y.values[rows[0]['id']])} {y.unit}".rstrip(),
             f"{x.name}: {number(x.values[rows[0]['id']])} {x.unit}".rstrip()]
    for r in rows:
        lines.append(f"trial {r['id']}, {KINDS.get(kind(study, r))}: "
                     + ", ".join(f"{k} {v}" for k, v in (r.get("params") or {}).items()))
        if r.get("reason"):
            lines.append(f"  {r['reason']}")
    return "\n".join(lines)


def _mark(name, x, y) -> str:
    at = f'cx="{x:.1f}" cy="{y:.1f}"'
    if name == "chosen":
        d = f"M{x:.1f} {y - 9:.1f}L{x + 9:.1f} {y:.1f}L{x:.1f} {y + 9:.1f}L{x - 9:.1f} {y:.1f}Z"
        return f'<path class="chosen" d="{d}" fill="{ORANGE}" stroke="{SURFACE}" stroke-width="2"/>'
    if name == "pareto":
        return f'<circle class="pareto" {at} r="6" fill="{BLUE}" stroke="{SURFACE}" stroke-width="2"/>'
    if name == "feasible":
        return f'<circle class="feasible" {at} r="4.5" fill="{SURFACE}" stroke="{BLUE}" stroke-width="2"/>'
    d = f"M{x - 4:.1f} {y - 4:.1f}l8 8m0 -8l-8 8"
    return f'<path class="rejected" d="{d}" fill="none" stroke="{GRAY}" stroke-width="2" stroke-linecap="round"/>'


def _text(x, y, text, cls="muted", anchor="start", size=12, extra="") -> str:
    color = INK if cls == "ink" else MUTED
    return (f'<text class="{cls}" x="{x:.1f}" y="{y:.1f}" fill="{color}" font-size="{size}" '
            f'text-anchor="{anchor}"{extra}>{_e(text)}</text>')


def svg(study, x: Axis, y: Axis, links: dict | None = None) -> str:
    """One plot. ``links``: trial id -> address of its evidence."""
    links = links or {}
    plotted = [r for r in study["trials"] if r["id"] in x.values and r["id"] in y.values
               and kind(study, r) != "unfinished"]
    groups = {}  # equal measurements share a mark
    for r in plotted:
        groups.setdefault((x.values[r["id"]], y.values[r["id"]]), []).append(r)
    xs, ys = _range([p[0] for p in groups], x.bounds), _range([p[1] for p in groups], y.bounds)
    right, bottom = WIDTH - RIGHT, HEIGHT - BOTTOM

    def px(v):
        return LEFT + (v - xs[0]) / (xs[1] - xs[0]) * (right - LEFT)

    def py(v):
        return bottom - (v - ys[0]) / (ys[1] - ys[0]) * (bottom - TOP)

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" '
           f'height="{HEIGHT}" font-family="system-ui, sans-serif" role="group" '
           f'aria-label="{_e(y.name)} against {_e(x.name)}">',
           f'<rect class="surface" width="{WIDTH}" height="{HEIGHT}" fill="{SURFACE}"/>']
    if groups:
        for v, label in _ticks(*xs):
            out.append(f'<path class="grid" d="M{px(v):.1f} {TOP}V{bottom}" stroke="{GRID}" fill="none"/>'
                       + _text(px(v), bottom + 18, label, anchor="middle"))
        for v, label in _ticks(*ys):
            out.append(f'<path class="grid" d="M{LEFT} {py(v):.1f}H{right}" stroke="{GRID}" fill="none"/>'
                       + _text(LEFT - 8, py(v) + 4, label, anchor="end"))
    else:
        out.append(f'<path class="grid" d="M{LEFT} {TOP}V{bottom}H{right}" stroke="{GRID}" fill="none"/>'
                   + _text((LEFT + right) / 2, (TOP + bottom) / 2, "No trial has both measurements.", anchor="middle",
                           size=14))
    out.append(_text((LEFT + right) / 2, HEIGHT - 14, x.label, "ink", "middle", 13))
    middle = (TOP + bottom) / 2
    out.append(_text(18, middle, y.label, "ink", "middle", 13, f' transform="rotate(-90 18 {middle:.1f})"'))

    taken = []  # boxes of marks and labels

    def free(box):
        a, b, c, d = box
        return a >= LEFT and c <= right and b >= TOP and d <= bottom and \
            not any(a < g and c > e and b < h and d > f for e, f, g, h in taken)

    for (vx, vy) in groups:
        taken.append((px(vx) - 9, py(vy) - 9, px(vx) + 9, py(vy) + 9))
    if groups:
        for a, limits, vertical in ((x, xs, True), (y, ys, False)):
            for side, v in a.bounds.items():
                if not limits[0] <= v <= limits[1]:  # an arrow at the edge it lies beyond
                    after, text = v > limits[1], f"{side} {number(v)} {a.unit}".rstrip()
                    arrow = ("→" if after else "←") if vertical else "↑" if after else "↓"
                    text = f"{text} {arrow}" if arrow == "→" else f"{arrow} {text}"
                    w = 6.8 * len(text)
                    spots = [(right - w - 4 if after else LEFT + 6, h) for h in (bottom - 6, middle, TOP + 14)] \
                        if vertical else [(h, TOP + 14 if after else bottom - 6)
                                          for h in (right - w - 4, (LEFT + right - w) / 2, LEFT + 6)]
                    at = next((s for s in spots if free((s[0], s[1] - 11, s[0] + w, s[1] + 3))), None)
                    if at:
                        taken.append((at[0], at[1] - 11, at[0] + w, at[1] + 3))
                        out.append(_text(*at, text))
                    continue
                d = f"M{px(v):.1f} {TOP}V{bottom}" if vertical else f"M{LEFT} {py(v):.1f}H{right}"
                taken.append((px(v) - 1, TOP, px(v) + 1, bottom) if vertical else (LEFT, py(v) - 1, right, py(v) + 1))
                out.append(f'<path class="bound" d="{d}" stroke="{MUTED}" stroke-width="1.5" stroke-dasharray="6 4" '
                           'fill="none"/>')
                text = f"{side} {number(v)} {a.unit}".rstrip()
                w = 6.6 * len(text)
                spots = [(px(v) + 6, TOP + 14), (px(v) - 6 - w, TOP + 14), (px(v) + 6, bottom - 6),
                         (px(v) - 6 - w, bottom - 6)] if vertical else \
                    [(right - w - 4, py(v) - 6), (right - w - 4, py(v) + 15), (LEFT + 6, py(v) - 6),
                     (LEFT + 6, py(v) + 15)]
                at = next((s for s in spots if free((s[0], s[1] - 11, s[0] + w, s[1] + 3))), None)
                if at:
                    taken.append((at[0], at[1] - 11, at[0] + w, at[1] + 3))
                    out.append(_text(*at, text))

    line = []
    if x.goal and y.goal:
        line = front([p for p, rows in groups.items() if any(r["status"] == "feasible" for r in rows)], x, y)
    if len(line) > 1:  # steps: nothing between two trials was built
        d = f"M{px(line[0][0]):.1f} {py(line[0][1]):.1f}" + "".join(f"H{px(a):.1f}V{py(b):.1f}" for a, b in line[1:])
        out.append(f'<path class="front" d="{d}" fill="none" stroke="{BLUE}" stroke-width="2" stroke-opacity="0.45" '
                   'stroke-linejoin="round"/>')
        for (a, b), (c, d) in zip(line, line[1:]):
            taken += [(min(px(a), px(c)), py(b) - 1, max(px(a), px(c)), py(b) + 1),
                      (px(c) - 1, min(py(b), py(d)), px(c) + 1, max(py(b), py(d)))]

    order = list(KINDS)
    labels = []
    crowded = sum(any(kind(study, r) == "pareto" for r in rows) for rows in groups.values()) > 8
    # The chosen point is drawn last, over its neighbours, and labelled first.
    for at, rows in sorted(groups.items(), key=lambda g: -min(order.index(kind(study, r)) for r in g[1])):
        cx, cy = px(at[0]), py(at[1])
        kinds = sorted({kind(study, r) for r in rows}, key=order.index, reverse=True)
        body = "".join(_mark(k, cx, cy) for k in kinds) + \
            f'<circle class="hit" cx="{cx:.1f}" cy="{cy:.1f}" r="13" fill="#000" fill-opacity="0"/>' + \
            f"<title>{_e(_tip(study, rows, x, y))}</title>"
        href = next((links[r["id"]] for r in rows if links.get(r["id"])), None)
        out.append(f'<a class="point" href="{_e(href)}">{body}</a>' if href else
                   f'<g class="point" tabindex="0">{body}</g>')
        best = kinds[-1]
        if best == "chosen" or (at in line if crowded else best == "pareto" or len(rows) > 1):
            labels.insert(0, (cx, cy, _label(study, rows), best))
    for cx, cy, text, best in labels:
        w = 6.8 * len(text)
        for tx, ty in ((cx + 13, cy + 4), (cx - 13 - w, cy + 4), (cx - w / 2, cy - 14), (cx - w / 2, cy + 23)):
            box = (tx, ty - 11, tx + w, ty + 3)
            if free(box):
                taken.append(box)
                out.append(_text(tx, ty, text, "ink" if best == "chosen" else "muted"))
                break  # without room the tooltip and the table still name the trials

    seen = {kind(study, r) for r in plotted}
    at = LEFT
    for name, text in KINDS.items():
        if name in seen:
            out.append(_mark(name, at + 6, 20) + _text(at + 19, 24, text))
            at += 34 + 6.8 * len(text)
    if len(line) > 1:
        out.append(f'<path class="front" d="M{at:.1f} 20h22" stroke="{BLUE}" stroke-width="2" stroke-opacity="0.45" '
                   'fill="none"/>' + _text(at + 28, 24, "best trade-offs of these two"))
    return "".join(out) + "</svg>"


def _links(study, workdir, base) -> dict:
    """The trial's report, or its graph, as an address relative to ``base``."""
    out = {}
    for r in study["trials"]:
        for name in ("report.html", "graph.json"):
            path = os.path.join(os.path.abspath(workdir), str(r.get("directory") or ""), name)
            if r.get("directory") and os.path.isfile(path):
                try:
                    out[r["id"]] = quote(Path(os.path.relpath(path, base)).as_posix())
                except ValueError:  # another drive
                    out[r["id"]] = Path(path).as_uri()
                break
    return out


def _bounds(name, limits) -> str:
    u = unit(name)
    return " and ".join(f"{name} {'≥' if side == 'min' else '≤'} {number(v)} {u}".rstrip()
                        for side, v in limits.items())


def _summary(study) -> list[str]:
    objectives, bounds = goals(study)
    rows = study["trials"]
    counts = {}
    for r in rows:
        name = {"ineligible": "outside a constraint or without a measurement"}.get(r.get("status"), r.get("status"))
        counts[name] = counts.get(name, 0) + 1
    out = [f"{len(rows)} trials: " + ", ".join(f"{n} {name}" for name, n in counts.items()) + "." if rows else
           "The study has no trials."]
    won = next((r for r in rows if r["id"] == study.get("winner")), None)
    if won:
        scope = study.get("winner_scope") or {}
        text = f"Chosen: trial {won['id']}, " + ", ".join(f"{k} {v}" for k, v in won["params"].items()) + "."
        if scope.get("verification"):
            text += f" Verification {scope['verification']}."
        if scope.get("omitted"):
            text += " Not checked: " + "; ".join(map(str, scope["omitted"])) + "."
        out.append(text)
    elif study.get("status") == "completed":
        out.append("No trial met every constraint and required check, so none was chosen.")
    if study.get("status") != "completed":
        out.append(f"The study is not complete ({study.get('status')}), so none was chosen.")
    out.append("Objectives, most important first: "
               + ", ".join(f"{n} ({'highest' if g == 'max' else 'lowest'})" for n, g in objectives.items()) + ".")
    if bounds:
        out.append("Constraints: " + ", ".join(_bounds(n, b) for n, b in bounds.items()) + ".")
    return out


def _note(study, x, y) -> str:
    missing = [r["id"] for r in study["trials"] if r["id"] not in x.values or r["id"] not in y.values
               or kind(study, r) == "unfinished"]
    out = []
    if missing:
        out.append(f"{len(missing)} of {len(study['trials'])} trials have no point here, because a measurement is "
                   "missing. The table gives the reason.")
    if x.goal and y.goal and len(goals(study)[0]) > 2:
        out.append("The line compares only these two metrics. Pareto-optimal counts every objective.")
    return " ".join(out)


def _table(study, axes, links) -> str:
    settings = list(dict.fromkeys(k for r in study["trials"] for k in (r.get("params") or {})))
    axes = [a for a in axes if a.name not in settings]
    head = ["Trial", "Result", *settings, *(a.name + (f" ({a.unit})" if a.unit else "") for a in axes), "Note"]
    out = ["<table><thead><tr>" + "".join(f"<th>{_e(h)}</th>" for h in head) + "</tr></thead><tbody>"]
    for r in study["trials"]:
        k, href = kind(study, r), links.get(r["id"])
        note = [f"same measurement as trial {r['reused_from']}"] if r.get("reused_from") else []
        note += [str(r["reason"])] if r.get("reason") else []
        cells = [f'<a href="{_e(href)}">{_e(r["id"])}</a>' if href else _e(r["id"]),
                 _e(KINDS[k] if k in ("chosen", "pareto") else r.get("status")),
                 *(_e((r.get("params") or {}).get(s, "")) for s in settings),
                 *(_e(number(a.values[r["id"]]) if r["id"] in a.values else "–") for a in axes), _e("; ".join(note))]
        out.append(f'<tr class="{k}">' + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    return "".join(out) + "</tbody></table>"


STYLE = """
:root{color-scheme:light dark;--surface:#ffffff;--ink:#191919;--muted:#5f5f5f;--grid:#e4e4e4;--blue:#257de0;--orange:#f47230;--gray:#767676}
@media (prefers-color-scheme:dark){:root{--surface:#191919;--ink:#efefef;--muted:#a6a6a6;--grid:#333333;--blue:#338ced;--orange:#e76624;--gray:#9c9c9c}}
body{font-family:system-ui,sans-serif;max-width:900px;margin:2em auto;padding:0 16px;background:var(--surface);color:var(--ink);line-height:1.45}
h1{margin-bottom:.5em}p{margin:.35em 0}a{color:var(--blue)}select{font:inherit;padding:4px 8px;max-width:100%}
figure{margin:12px 0}figure svg{display:block;max-width:100%;height:auto}figcaption,p.note{color:var(--muted)}
.scroll{overflow-x:auto}table{border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
td,th{border-bottom:1px solid var(--grid);padding:5px 12px 5px 0;text-align:left;vertical-align:top}
td:last-child{overflow-wrap:anywhere;min-width:12em}tr.chosen td{font-weight:600}
svg .surface{fill:var(--surface)}svg text.ink{fill:var(--ink)}svg text.muted{fill:var(--muted)}svg .grid{stroke:var(--grid)}
svg .bound{stroke:var(--muted)}svg .front{stroke:var(--blue)}svg .chosen{fill:var(--orange);stroke:var(--surface)}
svg .pareto{fill:var(--blue);stroke:var(--surface)}svg .feasible{fill:var(--surface);stroke:var(--blue)}svg .rejected{stroke:var(--gray)}
.point:hover .hit,.point:focus .hit{fill:var(--ink);fill-opacity:.1}.point:focus{outline:none}
#tip{position:fixed;pointer-events:none;background:var(--surface);color:var(--ink);border:1px solid var(--grid);border-radius:6px;padding:8px 10px;font-size:13px;max-width:340px;white-space:pre-wrap;box-shadow:0 2px 8px #0003}
#tip b{display:block}
"""

SCRIPT = """
const tip=document.getElementById('tip'),pick=document.getElementById('pair');
if(pick)pick.onchange=()=>document.querySelectorAll('figure').forEach((f,i)=>f.hidden=i!=pick.value);
document.querySelectorAll('.point').forEach(p=>{
 const t=p.querySelector('title'),lines=t.textContent.split('\\n');t.remove();p.setAttribute('aria-label',lines.join('. '));
 const show=()=>{tip.replaceChildren();lines.forEach((l,i)=>{const n=document.createElement(i<2?'b':'span');n.textContent=i<2?l:l+'\\n';tip.append(n)});
  tip.hidden=false;const a=p.querySelector('.hit').getBoundingClientRect(),b=tip.getBoundingClientRect();
  tip.style.left=Math.max(4,Math.min(a.right+6,innerWidth-b.width-4))+'px';tip.style.top=Math.max(4,Math.min(a.bottom+6,innerHeight-b.height-4))+'px'};
 const hide=()=>tip.hidden=true;
 p.onpointerenter=show;p.onpointerleave=hide;p.onfocus=show;p.onblur=hide});
"""


def page(study, plots, links, title) -> str:
    axes = list({a.name: a for pair in plots for a in reversed(pair)}.values())
    out = [f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
           f"content='width=device-width,initial-scale=1'><title>{_e(title)}</title><style>{STYLE}</style></head>"
           f"<body><h1>{_e(title)}</h1>", *(f"<p>{_e(s)}</p>" for s in _summary(study))]
    if len(plots) > 1:
        out.append("<p><label>Plot <select id='pair' autocomplete='off'>"
                   + "".join(f"<option value='{i}'>{_e(y.name)} against {_e(x.name)}</option>"
                             for i, (x, y) in enumerate(plots)) + "</select></label></p>")
    for i, (x, y) in enumerate(plots):
        note = _note(study, x, y)
        out.append(f"<figure{' hidden' if i else ''}>{svg(study, x, y, links)}"
                   + (f"<figcaption>{_e(note)}</figcaption>" if note else "") + "</figure>")
    out.append(f"<h2>All trials</h2><div class='scroll'>{_table(study, axes, links)}</div>"
               f"<div id='tip' hidden></div><script>{SCRIPT}</script></body></html>\n")
    return "\n".join(out)


def write(workdir, out=None, *, x=None, y=None) -> str:
    """Write the page, or one plot for an ``.svg`` name. Returns its path."""
    out = Path(out) if out else Path(workdir) / "tradeoffs.html"
    if out.suffix not in (".html", ".svg"):
        raise ValueError(f"{out}: expected an .html or .svg file")
    study = load(workdir)
    plots = pairs(study, x, y)
    links = _links(study, workdir, os.path.abspath(out.parent))
    design = Path(str(study["campaign"].get("design") or "study")).stem
    text = svg(study, *plots[0], links) if out.suffix == ".svg" else page(study, plots, links, f"{design}: tuning trade-offs")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return str(out)
