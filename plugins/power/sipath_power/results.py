"""Versioned power results. All values are watts unless named otherwise."""
import csv
import math
from statistics import fmean

from .activity import write_json
from .openroad import KEYS


def summarize(result, base, repeat, totals, glitches):
    warnings = result["warnings"]
    period = result["period_ns"]
    start = result["window"]["start_ns"]
    if not totals or (glitches and len(glitches) != len(totals)):
        raise ValueError("incomplete per-cycle power reports")
    if not math.isclose(base["total_w"], repeat["total_w"], rel_tol=1e-6, abs_tol=1e-16):
        warnings.append("Zero-activity base power changed during the sweep.")
    cycles = []
    for i, power in enumerate(totals):
        row = {"cycle": i, "time_ns": start + i * period, **power}
        if glitches:
            # Antmicro verilog-power-analysis-workflows, peak_power_example:
            # subtract power at empty activity from the glitch-only result.
            row["glitch_raw"] = glitches[i]
            row["glitch_w"] = glitches[i]["total_w"] - base["total_w"]
        cycles.append(row)
    highest = max(cycles, key=lambda r: r["total_w"])
    result.update(cycles=cycles, base=base, base_repeat=repeat,
                  peak={k: highest[k] for k in ("cycle", "time_ns", "total_w")})
    if glitches:
        mean = fmean(r["glitch_w"] for r in cycles)
        total = fmean(r["total_w"] for r in cycles)
        result["glitch"] = {"mean_w": mean, "ratio": mean / total if total else None}
        if any(r["glitch_w"] < 0 for r in cycles):
            warnings.append("Negative glitch power after baseline subtraction. Inspect the raw reports.")
        if not total or any(r["glitch_w"] > r["total_w"] for r in cycles):
            warnings.append("Inconsistent glitch and total power. Inspect the zero-activity baseline.")


def check(result):
    warnings = result["warnings"]
    coverage = result["coverage"]
    minimum = result["min_coverage"]
    if not coverage["annotated_pins"]:
        warnings.append("No pins annotated. Check the VCD scope and netlist mapping.")
    elif coverage["fraction"] < minimum:
        warnings.append(f"Pin coverage {coverage['fraction']:.3%} is below the minimum of {minimum:.3%}.")
    status = "inconclusive" if warnings else "passed"
    budget = result["peak_budget_w"]
    if budget is not None and not result["peak"]:
        warnings.append("Peak budget was not evaluated because the sweep was skipped.")
        status = "inconclusive"
    elif budget is not None and coverage["fraction"] >= minimum and result["peak"]["total_w"] > budget:
        warnings.append(f"Peak exceeds the configured budget of {budget:g} W.")
        status = "failed"
    result["status"] = status
    return status


def metrics(result):
    out = {"power_activity_" + k: v for k, v in result["average"].items()}
    out["power_activity_annotated_pins"] = result["coverage"]["annotated_pins"]
    out["power_activity_coverage"] = result["coverage"]["fraction"]
    if peak := result["peak"]:
        out.update(power_peak_w=peak["total_w"], power_peak_cycle=peak["cycle"],
                   power_peak_time_ns=peak["time_ns"], power_profile_cycles=len(result["cycles"]),
                   power_base_w=result["base"]["total_w"])
    if glitch := result["glitch"]:
        out["power_glitch_w"] = glitch["mean_w"]
        if glitch["ratio"] is not None:
            out["power_glitch_ratio"] = glitch["ratio"]
    return out


def save(directory, result):
    write_json(directory / "power_result.json", result)
    with (directory / "power_average.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["scope", *KEYS])
        for name, power in [(".", result["average"]), *((s["name"], s["average"]) for s in result["scopes"])]:
            w.writerow([name, *(power[k] for k in KEYS)])
    if result["cycles"]:
        with (directory / "power_cycles.csv").open("w", newline="") as f:
            w = csv.writer(f)
            header = ["cycle", "time_ns", *KEYS]
            w.writerow(header + (["glitch_raw_w", "glitch_w"] if result["glitch"] else []))
            for r in result["cycles"]:
                w.writerow([r[k] for k in header] + ([r["glitch_raw"]["total_w"], r["glitch_w"]]
                                                     if result["glitch"] else []))
