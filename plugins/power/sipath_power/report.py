"""Produce a dependency-free plot and a section for SiPath's Markdown and HTML."""
import json
import os
from pathlib import Path
from urllib.parse import quote

from sipath.verdict import _modifies


def plot(rows):
    series = [("total_w", "Total", "#2945a5")]
    if "glitch_w" in rows[0]:
        series.append(("glitch_w", "Repeated transitions", "#c54513"))
    values = [r[key] * 1e6 for key, _, _ in series for r in rows]
    low, high = min(0, min(values)), max(0, max(values)) or 1
    count = len(rows)

    def x(i):
        return 92 + 592 * (i + 0.5) / count

    def y(v):
        return 332 - 252 * (v - low) / (high - low)

    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 400" width="720" height="400">',
           '<title>Cycle-average power in microwatts</title>',
           '<rect width="720" height="400" fill="white"/>',
           '<g fill="#17223b" font-family="sans-serif" font-size="14">',
           '<text x="25" y="38" font-size="18" font-weight="bold">Power (µW)</text>']
    for i in range(6):
        v = low + (high - low) * i / 5
        out.append(f'<text x="82" y="{y(v)+5:.2f}" text-anchor="end">{v:.4g}</text>'
                   f'<path d="M92 {y(v):.2f}h592" stroke="#d6ddea"/>')
    for i in sorted({round(i * (count - 1) / 8) for i in range(9)}):
        out.append(f'<text x="{x(i):.2f}" y="354" text-anchor="middle">{i}</text>')
    for index, (key, label, color) in enumerate(series):
        points = " ".join(f'{x(i):.2f},{y(row[key]*1e6):.2f}' for i, row in enumerate(rows))
        out.append(f'<text x="{360 + 110*index}" y="38" fill="{color}">● {label}</text>'
                   f'<polyline fill="none" stroke="{color}" stroke-width="2.5" points="{points}"/>')
        if count <= 80:
            out.extend(f'<circle cx="{x(i):.2f}" cy="{y(row[key]*1e6):.2f}" r="3" fill="{color}"/>'
                       for i, row in enumerate(rows))
    out.append('<text x="388" y="386" text-anchor="middle">Cycle (zero-based)</text></g></svg>')
    return "\n".join(out)


def markdown(r, files, root):
    def link(key):
        return quote(os.path.relpath(files[key], root), safe="/._-")
    cov = r["coverage"]
    coverage = (f"SAIF covers {cov['annotated_pins']} pins ({cov['fraction']:.2%}). "
                f"{cov['unannotated_pins']} pins are unannotated.")
    if "min_coverage" in r:
        coverage += f" Minimum required coverage is {r['min_coverage']:.2%}."
    lines = [(f"**{r['design']}** at {r['corner']} with clock {r['clock']} ({r['period_ns']:g} ns). "
             f"Simulation {r['sim_top']}, DUT {r['vcd_scope']}. Check **{r['status']}**."),
             ("These estimates describe the supplied stimulus on the extracted layout. "
             "Unannotated pins can use propagated or default activity."),
             coverage,
             "", "| Average (µW) | Internal | Switching | Leakage | Total |", "|---|---|---|---|---|"]
    for name, power in [("DUT", r["average"]), *((s["name"], s["average"]) for s in r["scopes"])]:
        lines.append("| " + name + " | " + " | ".join(f"{power[k]*1e6:.5g}"
                      for k in ("internal_w", "switching_w", "leakage_w", "total_w")) + " |")
    if peak := r["peak"]:
        lines += ["", (f"**Peak {peak['total_w']*1e6:.5g} µW** in cycle {peak['cycle']} "
                  f"starting at {peak['time_ns']:g} ns. Base {r['base']['total_w']*1e6:.5g} µW. "
                  f"Analyzed {len(r['cycles'])} complete cycles from "
                  f"{r['window'].get('start_ns', 0):g} ns ({r['window'].get('origin', 'time_zero')})."),
                  f"![Power per cycle]({link('Plot')})"]
        if r["peak_budget_w"] is not None:
            lines.append(f"Peak budget {r['peak_budget_w']*1e6:.5g} µW.")
    delayed = r.get("activity_source", {}).get("mode") == "sdf_iopath"
    if delayed:
        lines.append("Activity comes from Icarus replay with SDF module path delays. "
                     "Interconnect delays and simulator timing checks are outside this profile.")
    if g := r["glitch"]:
        ratio = "undefined" if g["ratio"] is None else f"{g['ratio']:.2%}"
        lines.append(f"Mean glitch estimate {g['mean_w']*1e6:.5g} µW ({ratio} of mean cycle power). "
                     + ("Repeated transitions use the delayed waveform. Power remains an estimate." if delayed else
                        "Repeated transitions in a zero-delay simulation are a proxy for glitch activity."))
    lines += [f"- **Warning** {msg}" for msg in r["warnings"]]
    lines += ["", " · ".join(f"[{k}]({link(k)})" for k in files if k != "Plot")]
    return "\n".join(lines)


def publish(directory, result, stimulus):
    files = {"JSON": "power_result.json", "Average CSV": "power_average.csv", "OpenSTA": "power_raw.rpt",
             "Annotation": "power_annotation.rpt", "Layout SAIF": "power_layout.saif"}
    if result["cycles"]:
        files.update({"Cycles CSV": "power_cycles.csv", "Plot": "power_cycles.svg"})
        (directory / files["Plot"]).write_text(plot(result["cycles"]))
    files = {name: str(directory / path) for name, path in files.items()}
    files.update({"Activity": stimulus["power_activity"], "VCD": stimulus["power_vcd"],
                  "Simulation SAIF": stimulus["power_saif"]})
    path = directory / "power_report.md"
    path.write_text("# Simulation-based power\n\n" + markdown(result, files, directory) + "\n")
    return {**files, "Markdown": str(path)}


def section(run):
    for a in reversed(run["chain"]):
        outputs = a.get("outputs") or {}
        if files := outputs.get("power_files"):
            return markdown(json.loads(Path(files["JSON"]).read_text()), files, run["workdir"])
        if _modifies(a):
            break
    return ""
