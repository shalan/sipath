"""Run report: one page per run, from its attempt graph (P2.4).

``write(workdir)`` writes ``report.md`` and ``report.html`` (self-contained,
relative links) next to ``graph.json``: the design and provenance, every
step with its attempts (status, parameters, seconds, the selected one's key
metrics), failures with their errors, the signoff summary (each check and
its result), links to every report and output file the attempts list, and
layout pictures found in the run (``*.png``). The scheduler rewrites it after
every step, so a run that stops early still has its page.

A report checks the run's files again, by the rules of the SiPath that writes
it. When that gives another verdict than the run recorded in ``graph.json``,
the page shows both and what changed.

    python3 -m sipath report <workdir> [--render]

``--render`` first draws the selected final checkpoint (OpenROAD
``save_image``) into ``<workdir>/layout.png``.
"""
from __future__ import annotations

import glob
import html
import json
import math
import os
from pathlib import Path
import tempfile

from . import heatmap, convergence, verdict
from .density import density_headroom

KEY_METRICS = ("synth_cells", "synth_area_um2", "equiv", "insts", "utilization", "hpwl_um", "wns", "tns", "whs",
               "drc", "wirelength_um", "vias", "antenna_violations", "fill_shapes", "drc_signoff",
               "density_violations", "lvs_match", "signoff_pass", "magic_drc_violations", "xor_violations",
               "chip_check_pass", "view_corners", "ppa_fmax_mhz", "ppa_power_w")


def _rel(path: str, base: str) -> str:
    try:
        return os.path.relpath(path, base)
    except ValueError:
        return path


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:.4g}"
    return str(v)


def _sta_slacks(metrics: dict) -> dict:
    """Signoff's setup and hold per corner. An empty group means STA ran but found no finite slack."""
    result = {}
    for k, v in metrics.items():
        if k.startswith(("sta_wns_", "sta_tns_", "sta_whs_")):
            _, key, corner = k.split("_", 2)
            corners = result.setdefault(key, {})
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                corners[corner] = v
    return result


def measured(attempt):
    """An attempt's metrics with ``wns``, ``tns`` and ``whs`` (and ``wns_<corner>``...) as its step measured them.
    Every attempt records the slack of its own session, and a step that only reads the layout loads no extracted
    wires: its slack is a placement estimate. Signoff's STA replaces it. Without STA it is left out, except after
    ``ppa``, which reports the best parasitics there are."""
    metrics = attempt.metrics
    sta = _sta_slacks(metrics)
    if not sta and (metrics.get("parasitics") != "placement" or verdict._modifies(vars(attempt))
                    or "ppa" in (attempt.outputs or {})):
        return metrics
    out = {k: v for k, v in metrics.items() if k.split("_", 1)[0] not in ("wns", "whs", "tns")}
    for name, corners in sta.items():
        out[name] = min(corners.values(), default=None)
        out.update({f"{name}_{corner}": value for corner, value in corners.items()
                    if f"{name}_{corner}" in metrics})
    return out


def _step_metrics(metrics: dict) -> str:
    sta = _sta_slacks(metrics)
    fields = []
    for k in KEY_METRICS:
        if k in sta:
            fields.append(f"{k} {_fmt(min(sta[k].values())) if sta[k] else 'unavailable'}")
        elif k in metrics:
            estimate = k in ("wns", "whs", "tns") and metrics.get("parasitics") == "placement"
            fields.append(f"{k} {_fmt(metrics[k])}" + (" (placement estimate)" if estimate else ""))
    return ", ".join(fields)


def collect(workdir: str, g: dict | None = None) -> dict:
    if g is None:
        with open(os.path.join(workdir, "graph.json")) as f:
            g = json.load(f)
    attempts = g.get("attempts", [])
    by_step: dict[str, list] = {}
    for a in attempts:
        by_step.setdefault(a["step"], []).append(a)
    from .scheduler import run_chain
    chain = run_chain(g)  # the run's result: its head and ancestry (a branch's selection is not the result)
    on_chain = {a["id"] for a in chain}
    steps = []
    for name, info in (g.get("steps") or {}).items():
        atts = [a for a in by_step.get(name, []) if a.get("status") != "stale"]  # stale: listed apart
        sel = next((a for a in atts if a["id"] == info.get("selected")), None)
        steps.append({"name": name, "selected": info.get("selected"), "attempts": atts, "sel": sel,
                      "on_chain": bool(sel and sel["id"] in on_chain)})
    signoff = None
    for a in reversed(chain):
        outputs, metrics = a.get("outputs") or {}, a.get("metrics") or {}
        try:
            summary = verdict.signoff_evidence(outputs, metrics)
        except ValueError as exc:
            signoff = {"path": outputs.get("signoff"), "error": str(exc)}
            break
        if summary is not None:
            signoff = {"path": outputs.get("signoff"), "summary": summary}
            break
    failed_density = None  # no signoff stands: the latest failed one's layers, which say how far off it was
    for a in reversed(attempts) if signoff is None else ():
        if a.get("status") != "failed":
            continue
        try:
            summary = verdict.signoff_evidence(a.get("outputs") or {}, a.get("metrics") or {})
        except ValueError:  # its error is listed with the failures
            continue
        if summary and (summary.get("density") or {}).get("layers"):
            failed_density = {"attempt": a["id"], "density": summary["density"]}
            break
    files = []
    for s in steps:
        for a in s["attempts"]:
            out = a.get("outputs") or {}
            for k, v in (out.get("reports") or {}).items():
                if isinstance(v, str):
                    files.append((a["id"], k, v))
            for k in ("def_", "spef", "gds", "verilog", "chip_gds", "netlist", "signoff"):
                if isinstance(out.get(k), str):
                    files.append((a["id"], k, out[k]))
    heatmaps = []  # the selected attempts' heatmaps, drawn next to their CSVs
    for s in steps:
        for name, e in ((s["sel"] or {}).get("outputs", {}).get("heatmaps") or {}).items():
            if "csv" not in e or not os.path.isfile(e["csv"]):
                continue
            svg = os.path.splitext(e["csv"])[0] + ".svg"
            if not os.path.isfile(svg) or os.path.getmtime(svg) < os.path.getmtime(e["csv"]):
                unit, bins = heatmap.read(e["csv"])
                with open(svg, "w") as f:
                    f.write(heatmap.svg(name, unit, bins))
            heatmaps.append({"step": s["name"], "attempt": s["selected"], "map": name, "svg": svg, **e})
    ppa = None  # the result's latest PPA first cut (explore mode, or a ppa step)
    for a in reversed(chain):
        if isinstance((a.get("outputs") or {}).get("ppa"), dict):
            ppa = {"step": a["step"], **a["outputs"]["ppa"]}
            break
    pictures = sorted(glob.glob(os.path.join(workdir, "*.png")) + glob.glob(os.path.join(workdir, "*", "*", "*.png")))
    order = [a["id"] for a in g.get("attempts", [])]  # sipath render: _pictures/<attempt>.png, in flow order
    pictures += sorted(glob.glob(os.path.join(workdir, "_pictures", "*.png")), key=lambda p: (
        order.index(os.path.basename(p)[:-4]) if os.path.basename(p)[:-4] in order else len(order), p))
    return {"design": g.get("design", {}), "pdk": g.get("pdk"), "provenance": g.get("provenance", {}),
            "steps": steps, "signoff": signoff, "ppa": ppa, "files": files, "pictures": pictures,
            "heatmaps": heatmaps, "stale": g.get("stale") or [], "verification": verdict.verify(g, require_digests=True),
            "recorded": verdict.recorded(g),
            "head": chain[-1]["id"] if chain else None, "decisions": g.get("decisions") or [],
            "workdir": workdir, "chain": chain, "failed_density": failed_density,
            "convergence": convergence.analyze(g)}


def _verdict_note(r: dict) -> str | None:
    """What the run recorded and what its files get now, when the two differ."""
    was, now = r.get("recorded"), r["verification"]
    if not was or not verdict.differs(was, now):
        return None
    by = r["provenance"].get("sipath") or {}
    by = by.get("commit") or by.get("version")
    before, after = (f"{str(v['verification']).upper()} (execution {v.get('execution', 'unknown')})" for v in (was, now))
    return (f"This run recorded {before}" + (f" with SiPath {by}" if by else "")
            + f". Checked again for this report, it is {after}.")


def markdown(workdir: str, r: dict) -> str:
    d = r["design"]
    name = d.get("name") if isinstance(d, dict) else d
    out = [f"# Run report: {name}", ""]
    prov = r["provenance"]
    out.append(f"PDK `{r['pdk']}`; runner {prov.get('kind', '?')} {prov.get('image', '')}; workdir `{workdir}`")
    out.append("")
    if prov.get("floorplan_notes"):
        out += [f"- {note}" for note in prov["floorplan_notes"]] + [""]
    v = r.get("verification")
    if v:  # first: what the run established, apart from whether its steps finished
        out += [f"## Verification: {v['verification'].upper()} (execution {v['execution']})", ""]
        note = _verdict_note(r)
        if note:
            changed = verdict.changes(r["recorded"], v)
            out += [note, ""] + (["What changed:", "", *(f"- {c}" for c in changed), ""] if changed else [])
        elif not r.get("recorded"):
            out += ["No verdict was recorded when this run ran. This one is from its files as they are now.", ""]
        if v["checks"]:
            out += ["| check | status | required | attempt | detail |", "|---|---|---|---|---|"]
            out += [f"| {c} | {x['status']} | {'yes' if x['required'] else 'no'} | {x['attempt']} | "
                    f"{(x['detail'] or '').replace('|', '/')[:160]} |" for c, x in v["checks"].items()]
            out.append("")
        if v["omitted"]:
            out += ["Not checked: " + "; ".join(v["omitted"]) + ".", ""]
        if v["notes"]:
            out += ["Limits of what was checked:", ""] + [f"- {n}" for n in v["notes"]] + [""]
    if r.get("head"):
        out += [f"Result: `{r['head']}` and its ancestry"
                + "".join(f"; bounded search decided at {d['at']} by {d['score']}: {d['winner']} of "
                          f"{len(d['candidates'])}" for d in r.get("decisions") or []) + ".", ""]
    if r.get("convergence"):
        out += ["## Search artifact convergence", "",
                "Matching bytes are diagnostic evidence, not semantic equivalence or permission to reuse work.",
                "Extra time sums attempt durations after the first listed attempt; it is not wall time saved.",
                "Checkpoint and DEF rows can overlap: do not sum them together. Shared ancestry is excluded.", "",
                "| decision | stage | matching artifact | attempts | extra attempt seconds |",
                "|---|---|---|---|---|"]
        for decision in r["convergence"]:
            for group in decision["groups"]:
                out.append(f"| {decision['decision_at']} | {group['stage']} | {group['artifact']} | "
                           f"{', '.join(group['attempts'])} | {_fmt(group['extra_attempt_seconds'])} |")
            if not decision["groups"]:
                out.append(f"| {decision['decision_at']} | — | no matching available artifacts | — | — |")
        missing = sum(len(x["unavailable"]) for x in r["convergence"])
        out += ["", f"Unavailable artifacts: {missing}; missing files are not evidence of equality. "
                "See convergence.json for digests and missing-artifact details.", ""]
    out += ["## Steps", "", "| step | attempts | selected | seconds | key metrics |", "|---|---|---|---|---|"]
    for s in r["steps"]:
        sel = s["sel"]
        ok = sum(1 for a in s["attempts"] if a.get("status") in ("selected", "ok", "rejected"))
        key = _step_metrics(sel.get("metrics") or {}) if sel else ""
        mark = "" if not s["selected"] or s["on_chain"] else " (branch)"
        out.append(f"| {s['name']} | {ok}/{len(s['attempts'])} | {s['selected'] or 'none'}{mark} | "
                   f"{_fmt(sel.get('seconds')) if sel else '-'} | {key or '-'} |")
    out += _sections(r)
    if r.get("stale"):
        out += ["", "## Ran again on resume", "", "Recorded results not reused; their attempts are kept as `stale`.", ""]
        out += [f"- {s['step']}: {s['reason']}" for s in r["stale"]]
    fails = [a for s in r["steps"] for a in s["attempts"] if a.get("error")]
    if fails:
        out += ["", "## Failures", ""]
        for a in fails:
            err = (a["error"] or "").strip().splitlines()
            out.append(f"- **{a['id']}** ({a.get('status')}), params {a.get('params') or {}}: "
                       f"{' / '.join(err[:3])[:500]}")
    if r.get("failed_density"):
        out += _density_section(r["failed_density"]["density"], r["failed_density"]["attempt"])
    pp = r.get("ppa")
    if pp:
        ar, tm, pw = pp["area"], pp["timing"], pp.get("power") or {}
        out += ["", f"## PPA (first cut from {pp['step']}: {pp['parasitics']} parasitics, corner {pp['corner']})", "",
                "| quantity | value |", "|---|---|",
                f"| cell area | {ar['std_cell_um2']} um2 ({ar['cells']} cells), utilization {ar['utilization']} |",
                f"| WNS / TNS / WHS | {_fmt(tm['wns_ns'])} / {_fmt(tm['tns_ns'])} / {_fmt(tm['whs_ns'])} ns |"]
        for c in tm.get("clocks", []):
            if "by_corner" in c:
                for view, point in c["by_corner"].items():
                    out.append(f"| {c['clock']} at {view} | setup {_fmt(point['setup_slack_ns'])} ns "
                               f"({'I/O and register' if c['scope'] == 'design' else 'register'} paths), "
                               f"estimated fmax {_fmt(point['fmax_mhz'])} MHz |")
                if c.get("suggested_corner"):
                    out.append(f"| {c['clock']} | suggested period {c['suggested_period_ns']} ns "
                               f"for corner {c['suggested_corner']} |")
                continue
            out.append(f"| clock {c['clock']} | period {c['period_ns']} ns, achievable {c['achievable_period_ns']} ns "
                       f"(fmax {c['fmax_mhz']} MHz), suggested period {c['suggested_period_ns']} ns"
                       + (f" for corner {c['suggested_corner']} |" if c.get("suggested_corner") else " |"))
        if pw:
            out.append(f"| power | {pw['total_w']:.3e} W (leakage {pw['leakage_w']:.3e}) |")
        if pp.get("wirelength_um"):
            out.append(f"| wirelength ({pp['wirelength_kind']}) | {round(pp['wirelength_um'])} um |")
    so = r["signoff"]
    if so and "error" in so:
        out += ["", "## Signoff: INCONCLUSIVE", "", so["error"]]
    elif so:
        s = so["summary"]
        heading = "Recorded signoff" if v and v.get("artifact_errors") else "Signoff"
        out += ["", f"## {heading}: {'PASS' if s.get('pass') else 'FAIL'}", "",
                "| check | result |", "|---|---|"]
        for c in s.get("checks", []):
            v = s.get(c, {}) if isinstance(s.get(c), dict) else {}
            if c in ("setup", "hold", "drv", "annotation", "unconstrained"):
                v = s.get("timing", {})
                res = {"setup": lambda: min((x["wns"] for x in v.get("corners", {}).values() if x["wns"] is not None),
                                            default=None),
                       "hold": lambda: min((x["whs"] for x in v.get("corners", {}).values() if x["whs"] is not None),
                                           default=None),
                       "drv": lambda: "clean" if v.get("drv_clean") else f"slew {v.get('drv_slew')} cap {v.get('drv_cap')}",
                       "annotation": lambda: len(v.get("unannotated_loaded", [])),
                       "unconstrained": lambda: len(v.get("unconstrained", []))}[c]()
                res = f"worst {res:.3f} ns" if isinstance(res, float) else res
            elif "match" in v:
                res = "match" if v["match"] else f"no match ({v.get('reason') or v.get('errors')})"
            elif "count" in v:
                res = f"{v['count']} {v.get('by_rule') or ''}".strip()
            elif "violations" in v:
                res = v["violations"]
            elif v.get("skipped"):
                res = f"skipped: {v['skipped']}"
            elif "pass" in v:
                res = "pass" if v["pass"] else v.get("reason", "fail")
            else:
                res = "-"
            mark = "required" if c in s.get("required", []) else "reported"
            if v.get("applicable") is False:
                mark = "not applicable"
            out.append(f"| {c} ({mark}) | {res} |")
        for f in s.get("failures", []):
            out.append(f"\n- {f[:400]}")
        out += _density_section(s.get("density"))
    if r.get("heatmaps"):
        out += ["", "## Heatmaps", "", "Selected attempts; each map scaled to its own peak (blue low, red high).",
                "", "| attempt | map | unit | peak | p95 | hot share (threshold) | top hotspot |", "|---|---|---|---|---|---|---|"]
        for h in r["heatmaps"]:
            top = h["hotspots"][0] if h.get("hotspots") else None
            where = ""
            if top:
                objs = top.get("instances") or top.get("nets") or {}
                where = f"[{', '.join(f'{v:g}' for v in top['box'])}] {_fmt(top['peak'])}"
                if objs:
                    where += f": {objs['count']} {'nets' if 'nets' in top else 'instances'}, e.g. {', '.join(objs['top'][:3])}"
            th = "" if h.get("hot_threshold") is None else f" (>= {_fmt(h['hot_threshold'])})"
            out.append(f"| {h['attempt']} | {h['map']} | {h['unit']} | {_fmt(h['peak'])} | {_fmt(h['p95'])} | "
                       f"{h['hot_share']:.1%}{th} | {where} |")
        out.append("")
        for h in r["heatmaps"]:
            out.append(f"![{h['attempt']} {h['map']}]({_rel(h['svg'], workdir)})")
    if r["pictures"]:
        out += ["", "## Pictures", ""] + [f"![{os.path.basename(p)}]({_rel(p, workdir)})" for p in r["pictures"]]
    if r["files"]:
        out += ["", "## Files", ""] + [f"- {aid} {k}: [{os.path.basename(p)}]({_rel(p, workdir)})"
                                       for aid, k, p in r["files"]]
    return "\n".join(out) + "\n"


def _density_section(d, attempt: str = "") -> list[str]:
    """Each layer's density over the die, its limits and how far it is from the nearer one (``attempt``: the
    failed one it was measured on)."""
    if not isinstance(d, dict) or not d.get("layers"):  # an older report, or a deck that logs no densities
        return []
    note = "Over the whole die, from the PDK's density deck. Rules on smaller windows of the die are not in this table."
    if str(d.get("scope", "")).startswith("embedded"):
        note += " An embedded macro's density is reported only: its parent's counts."
    out = ["", "## Layer density" + (f" ({attempt}, failed)" if attempt else ""), "", note,
           "", "| layer | density | allowed | headroom |", "|---|---|---|---|"]
    for layer, v in d["layers"].items():
        lo, hi = (f"{v[k] * 100:g}%" if k in v else None for k in ("min", "max"))
        allowed = f"{lo} to {hi}" if lo and hi else f"at least {lo}" if lo else f"at most {hi}" if hi else "-"
        room = density_headroom(v, d.get("total_area_um2"))
        text = "-" if room is None else room[1] if room[0] else f"**{room[1]}**"
        out.append(f"| {layer} | {v['density']:.2%} | {allowed} | {text} |")
    return out


def _sections(r: dict) -> list[str]:
    """The registered report sections (sipath.registry.report_section, #219): each one's Markdown under its
    title; a section that raises shows its error, and one that returns nothing is left out."""
    from . import registry
    out = []
    for title, fn in list(registry.REPORT_SECTIONS.items()):
        try:
            body = fn(r)
        except Exception as e:  # noqa: BLE001 - a plugin's section never stops the report
            body = f"Section not written: {type(e).__name__}: {e}"
        if body:
            out += ["", f"## {title}", "", str(body).strip()]
    return out


def to_html(md: str, title: str) -> str:
    """Small Markdown subset (headings, tables, lists, links, images, bold,
    code) to a standalone page."""
    import re
    body, in_table = [], False
    def inline(s):
        s = html.escape(s)
        s = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", r'<img alt="\1" src="\2" style="max-width:100%">', s)
        s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
        return re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    for ln in md.splitlines():
        if ln.startswith("|"):
            cells = [c.strip() for c in ln.strip("|").split("|")]
            if all(set(c) <= {"-"} for c in cells):
                continue
            if not in_table:
                body.append("<table>")
                in_table = True
                body.append("<tr>" + "".join(f"<th>{inline(c)}</th>" for c in cells) + "</tr>")
            else:
                body.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in cells) + "</tr>")
            continue
        if in_table:
            body.append("</table>")
            in_table = False
        if ln.startswith("## "):
            body.append(f"<h2>{inline(ln[3:])}</h2>")
        elif ln.startswith("# "):
            body.append(f"<h1>{inline(ln[2:])}</h1>")
        elif ln.startswith("- "):
            body.append(f"<li>{inline(ln[2:])}</li>")
        elif ln.strip():
            body.append(f"<p>{inline(ln)}</p>")
    if in_table:
        body.append("</table>")
    style = ("body{font-family:system-ui,sans-serif;max-width:1100px;margin:2em auto;padding:0 16px}"
             "table{border-collapse:collapse;margin:1em 0}td,th{border:1px solid #ccc;padding:4px 8px;"
             "text-align:left;vertical-align:top}code{background:#f3f3f3;padding:0 3px}")
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<style>{style}</style></head><body>\n" + "\n".join(body) + "\n</body></html>\n")


# METRICS2.1 names (as ORFS and LibreLane write them): SiPath step -> stage, SiPath metric -> category__metric
STAGES = {"synth": "synth", "floorplan": "floorplan", "macros": "floorplan", "physical": "floorplan",
          "place": "detailedplace", "cts": "cts", "route_analog": "globalroute", "route_digital": "detailedroute",
          "route_repair": "detailedroute", "fill": "finish", "extract": "finish", "signoff": "finish"}
NAMES = {"insts": "design__instance__count", "std_util": "design__instance__utilization",
         "synth_cells": "design__instance__count", "synth_area_um2": "design__instance__area",
         "wns": "timing__setup__ws", "tns": "timing__setup__tns", "whs": "timing__hold__ws",
         "synth_wns_ns": "timing__setup__ws", "synth_tns_ns": "timing__setup__tns",
         "wirelength_um": "route__wirelength", "hpwl_um": "route__wirelength__estimated",
         "drc": "route__drc_errors", "antenna_violations": "antenna__violating__nets",
         "grt_overflow": "global_route__overflow",
         "drv_slew": "design__max_slew_violation__count", "drv_cap": "design__max_cap_violation__count",
         "drv_fanout": "design__max_fanout_violation__count",
         "power_total_w": "power__total", "power_internal_w": "power__internal__total",
         "power_switching_w": "power__switching__total", "power_leakage_w": "power__leakage__total",
         "ir_worst_mV": "ir__drop__worst", "mem_peak_mb": "mem__peak",
         "drc_signoff": "klayout__drc_error__count", "antenna_signoff": "antenna__violating__nets__signoff",
         "antenna_max_ratio": "antenna__max_ratio"}


def _group(values: dict, name: str) -> dict:
    """A timing quantity with its entire corner set."""
    return {k: v for k, v in values.items() if k == name or k.startswith(name + "__corner:")}


def _replace_slack(target: dict, name: str, values: dict) -> None:
    """Replace a slack and its entire corner set together, including when a layout edit invalidates it."""
    for key in _group(target, name):
        del target[key]
    target.update(values)


def _extracted(metrics: dict, named: dict) -> dict:
    """The timing quantities in ``named`` (METRICS2.1 names) if the attempt measured them on extracted parasitics.
    An empty group: measured, without a finite value."""
    if metrics.get("parasitics") != "rcx":
        return {}
    return {NAMES[k]: _group(named, NAMES[k]) for k in ("wns", "tns", "whs") if k in metrics}


def _signed_off(metrics: dict) -> dict:
    """Signoff's timing quantities in METRICS2.1 names: the worst corner and each corner."""
    sta, result = _sta_slacks(metrics), {}
    if "wns" in sta and "tns" not in sta:  # recorded before signoff kept it: known only when setup is met
        sta["tns"] = {c: 0.0 for c in sta["wns"]} if min(sta["wns"].values(), default=-1) >= 0 else {}
    for k, corners in sta.items():
        result[NAMES[k]] = {f"{NAMES[k]}__corner:{c}": v for c, v in corners.items()}
        if corners:
            result[NAMES[k]][NAMES[k]] = min(corners.values())
    return result


def metrics2(g: dict, verification: dict | None = None) -> dict:
    """The selected chain's metrics in METRICS2.1 names: ``<stage>__<category>__<metric>`` for every step
    (ORFS's stages; a later step of the same stage wins), then the last value of each without the stage prefix
    (LibreLane's final metrics; synthesis's estimates only with their prefix). Timing measured on the current
    layout takes precedence over the placement estimates that read-only steps record: signoff's, else the
    extraction's. Per-corner setup slack as ``timing__setup__ws__corner:<corner>``, runtime as
    ``runtime__total`` (seconds), LVS as ``design__lvs_error__count``, heatmaps as ``heatmap__<map>__<stat>``."""
    from .scheduler import run_chain
    out, final = {"flow__name": "sipath", "design__name": g.get("design")}, {}
    measured = {}  # timing quantity -> (stage, values) on this layout, even through read-only steps
    for a in run_chain(g):  # the result's chain: a branch's selections are not the run's metrics
        if measured and verdict._modifies(a):
            for base in measured:
                _replace_slack(final, base, {})
            measured.clear()
        name = a["step"].split("@")[0]
        stage = STAGES.get(name, name)
        vals = {}
        metrics = a.get("metrics") or {}
        for k, v in metrics.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                if k == "lvs_match" and isinstance(v, bool):
                    vals["design__lvs_error__count"] = 0 if v else 1
                continue
            if k in NAMES:
                vals[NAMES[k]] = v
            elif k.startswith(("wns_", "whs_")):
                key, corner = k.split("_", 1)
                vals[f"{NAMES[key]}__corner:{corner}"] = v
            elif k.startswith("power_total_w_"):
                vals[f"power__total__corner:{k[len('power_total_w_'):]}"] = v
            elif k.startswith("heatmap_"):
                mp, _, stat = k[len("heatmap_"):].rpartition("_")
                if mp.endswith("_hot"):
                    mp, stat = mp[:-4], "hot_share"
                vals[f"heatmap__{mp}__{stat}"] = v
        if a.get("seconds") is not None:
            vals["runtime__total"] = a["seconds"]
        out.update({f"{stage}__{k}": v for k, v in vals.items()})
        for base, values in _extracted(metrics, vals).items():
            measured.setdefault(base, (stage, values))  # a later one (ppa) may cover fewer corners than signoff
        for base, values in _signed_off(metrics).items():
            measured[base] = (stage, values)
        for base, (source, values) in measured.items():
            if source == stage:
                _replace_slack(out, f"{stage}__{base}", {f"{stage}__{k}": v for k, v in values.items()})
        if stage != "synth":  # final values describe the layout, not synthesis's estimates
            final.update(vals)
    for base, (_, values) in measured.items():
        _replace_slack(final, base, values)
    out.update(final)
    v = verdict.verify(g, require_digests=True) if verification is None else verification
    if v:  # SiPath's own: METRICS2.1 has no verdict
        out["flow__execution__status"] = v["execution"]
        out["flow__verification__status"] = v["verification"]
        was = verdict.recorded(g)
        if was:  # by the rules of the SiPath that ran it
            out["flow__verification__recorded__status"] = was["verification"]
        for st in ("failed", "inconclusive", "skipped"):
            out[f"flow__verification__{st}__count"] = sum(1 for x in v["checks"].values() if x["status"] == st)
        out["flow__verification__omitted__count"] = len(v["omitted"])
        for aid, detail in v.get("artifact_errors", {}).items():
            out[f"flow__artifact_error__{aid}"] = detail
    return out


SNAPSHOT_TEMP_PREFIX = ".sipath-snapshot-"


def write_snapshot(path: Path, report: dict):
    """Publish a complete JSON snapshot atomically, including for concurrent MCP readers."""
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=SNAPSHOT_TEMP_PREFIX, delete=False) as f:
        try:
            json.dump(report, f, indent=2, allow_nan=False)
            f.write("\n")
            f.close()
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def write_metrics(workdir: str, g: dict, verification: dict | None = None) -> tuple[str, str]:
    """``metrics.json`` and ``metrics.csv`` (metric,value) beside graph.json."""
    import csv
    m = metrics2(g, verification)
    jp, cp = os.path.join(workdir, "metrics.json"), os.path.join(workdir, "metrics.csv")
    with open(jp, "w") as f:
        json.dump(m, f, indent=1, sort_keys=True)
    with open(cp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["metric", "value"])
        w.writerows(sorted(m.items()))
    return jp, cp


def write(workdir: str, notice=None) -> tuple[str, str]:
    """``notice`` is called with one sentence when the run recorded another verdict than the report gives."""
    with open(os.path.join(workdir, "graph.json")) as f:
        g = json.load(f)
    r = collect(workdir, g)
    with open(os.path.join(workdir, "convergence.json"), "w") as f:
        json.dump({"schema_version": 1, "decisions": r["convergence"]}, f, indent=2)
    md = markdown(workdir, r)
    d = r["design"]
    title = f"Run report: {d.get('name') if isinstance(d, dict) else d}"
    mp, hp = os.path.join(workdir, "report.md"), os.path.join(workdir, "report.html")
    with open(mp, "w") as f:
        f.write(md)
    with open(hp, "w") as f:
        f.write(to_html(md, title))
    write_metrics(workdir, g, r["verification"])
    note = _verdict_note(r) if notice else None
    if note:
        notice(note)
    return mp, hp
