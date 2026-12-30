"""Read-only activity annotation, average power and optional cycle sweeps."""
import json
import re
from dataclasses import asdict
from pathlib import Path

from sipath.fingerprint import file_hash

from .activity import convert
from .annotation import bus_ranges, project, projection
from .config import enabled_modes, resolve
from .openroad import annotations, load_extraction, measure
from .report import publish
from .results import check, metrics, save, summarize


def stimulus(parent, cfg):
    while parent is not None and "power_activity" not in parent.outputs:
        parent = parent.parent
    if not parent:
        raise ValueError("run power_activity before power_profile")
    files = parent.outputs
    for key in ("power_activity", "power_window", "power_saif", "power_vcd"):
        path = files[key]
        expected = parent.artifacts.get(path)
        if not expected or file_hash(path) != expected:
            raise ValueError(f"{key} changed, rerun power_activity")
    data = json.loads(Path(files["power_activity"]).read_text())
    if data["config"] != json.loads(json.dumps(asdict(cfg))):
        raise ValueError("configuration or tool image changed, rerun power_activity")
    return files, data


def zero_activity(source, dest):
    """Match Antmicro's empty Tcl activity (duty 0, TC 0) on the same SAIF pins.

    trace2power 0.4.4 implements --export-empty only in its Tcl exporter.
    Keep the SAIF duration, set each pin low for the entire interval.
    """
    with source.open() as src, dest.open("w") as dst:
        ticks, pins = None, 0
        for line in src:
            if m := re.search(r"\(DURATION (\d+)\)", line):
                ticks = m[1]
            if "(T0 " in line:
                pins += 1
                line = re.sub(r"\((T0|T1|TX|TZ|TC|IG) \d+\)",
                              lambda m, ticks=ticks: f"({m[1]} {ticks if m[1] == 'T0' else 0})", line)
            dst.write(line)
    if not ticks or not pins:
        raise ValueError("cannot derive zero activity from an empty SAIF")


def sweep(ctx, cfg, mode, vcd, info, mapping, sample, ranges=None):
    """Only keep one series of scratch SAIFs at a time. Also clean failed sweeps."""
    directory = Path(ctx.dir)
    readings = []
    try:
        paths = convert(ctx, cfg, vcd, mode, info["cycles"])
        for i, path in enumerate(paths):
            project(path, path, mapping, ranges, glitches_only=mode == "glitch")
            readings.append(sample(path, f"{mode} cycle {i}", info["ticks_per_cycle"]))
            if not cfg.keep_cycle_saif:
                path.unlink()
        if cfg.keep_cycle_saif:
            ctx.outputs.setdefault("power_cycle_saif", {})[mode] = [str(p) for p in paths]
        return readings
    finally:
        if not cfg.keep_cycle_saif:
            # trace2power emits a single file for a one-period trace.
            (directory / f"{mode}.saif").unlink(missing_ok=True)
            for path in (directory / mode).glob("*.saif"):
                path.unlink()


def power_profile(ctx):
    cfg = resolve(ctx.design, ctx.pdk)
    files, manifest = stimulus(ctx.parent, cfg)
    mode = ctx.params.get("mode")
    modes = enabled_modes([mode]) if mode else cfg.modes
    if cfg.peak_budget_w is not None and "peak" not in modes:
        raise ValueError("cannot evaluate peak_budget_w with an average-only profile")
    extraction = load_extraction(ctx, cfg)
    directory = Path(ctx.dir)
    saif = directory / "power_layout.saif"
    ranges = bus_ranges(files["power_window"], cfg.vcd_scope)
    mapping = projection(ctx, files["power_saif"], ranges)
    project(files["power_saif"], saif, mapping, ranges)
    info = manifest["window"]
    warnings = list(info["warnings"])
    versions = dict(manifest["tool_versions"])
    versions["openroad"] = ctx.session.value("ord::openroad_version", timeout=cfg.timeout_s).strip()
    result = {"schema_version": 1, "design": cfg.top, "corner": cfg.corner, "clock": cfg.clock,
              "pdk": ctx.pdk.name, "modes": list(modes), "min_coverage": cfg.min_coverage,
              "sim_top": cfg.sim_top, "vcd_scope": cfg.vcd_scope, "period_ns": cfg.period_ns,
              "tool_versions": versions, "image_digest": cfg.image,
              "extraction": extraction, "window": info, "peak_budget_w": cfg.peak_budget_w,
              "activity_source": manifest.get("gls") or {"mode": "functional"},
              "peak": {}, "cycles": [], "glitch": {}, "warnings": warnings}
    with (directory / "power_raw.rpt").open("w") as raw:
        average, count = measure(ctx, cfg, saif, "average", info["duration_ticks"], raw)
        coverage, scopes = annotations(ctx, cfg, average, raw)
        result.update(average=average, coverage=coverage, scopes=scopes)
        coverage["mapped_pins"] = len(mapping)
        if coverage["annotated_pins"] != count or count != len(mapping):
            warnings.append("Mapped and OpenSTA annotated pin counts differ.")

        def sample(path, tag, duration):
            watts, n = measure(ctx, cfg, path, tag, duration, raw)
            if n != count:
                raise ValueError(f"{tag} annotates {n} pins, expected {count}. Check the SAIF mapping.")
            return watts

        if "peak" in modes and coverage["fraction"] >= cfg.min_coverage and mapping:
            empty = directory / "base.saif"
            zero_activity(saif, empty)
            ctx.outputs["power_base_saif"] = str(empty)
            base = sample(empty, "base", info["duration_ticks"])

            totals = sweep(ctx, cfg, "peak", files["power_window"], info, mapping, sample, ranges)
            glitches = (sweep(ctx, cfg, "glitch", files["power_window"], info, mapping, sample, ranges)
                        if "glitch" in modes else [])
            repeat = sample(empty, "base after sweep", info["duration_ticks"])
            summarize(result, base, repeat, totals, glitches)

    status = check(result)
    save(directory, result)
    reports = publish(directory, result, files)
    ctx.metrics.update(metrics(result), power_analysis_done=1)
    ctx.outputs.update(power_files=reports, power_result=reports["JSON"], check_only=True,
                       checks={"power_profile": {"status": status, "required": True,
                               "detail": " ".join(warnings) or f"{count} pins annotated on {cfg.corner}",
                               "evidence": [*reports.values(), extraction["spef"]]}})
