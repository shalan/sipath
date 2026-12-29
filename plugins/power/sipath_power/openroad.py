"""OpenSTA reports on the selected extraction, in the step's own session."""
import math
import re
from pathlib import Path

from sipath.signoff import _current_extraction, _spef_digests
from sipath.tools.openroad.ops.finish import load_extracted_parasitics
from sipath.tools.openroad.tclquote import q

KEYS = ("internal_w", "switching_w", "leakage_w", "total_w")


def load_extraction(ctx, cfg):
    src = _current_extraction(ctx.parent)
    if not src:
        raise ValueError("power_profile needs extraction of the current layout, rerun extract")
    corners = ctx.pdk.analysis_corners()
    paths = {c.name: src.outputs["spef_corners"].get(c.name) for c in corners}
    if not all(paths.values()):
        raise ValueError("missing SPEF for an active corner, rerun extract")
    hashes = _spef_digests(src, paths)
    for name, path in paths.items():
        load_extracted_parasitics(ctx.session, path, name if len(corners) > 1 else None)
    ctx.session.run("::flow_timing_prep", timeout=cfg.timeout_s)
    return {"attempt": src.id, "checkpoint": src.checkpoint, "spef": paths[cfg.corner],
            "spef_digest": hashes[cfg.corner]}


def _watts(row):
    values = [float(x) for x in row]
    if len(values) != 4 or not all(math.isfinite(x) for x in values):
        raise ValueError("incomplete or non-finite OpenSTA power row")
    if values[-1] < 0 or not math.isclose(sum(values[:3]), values[-1], rel_tol=1e-5, abs_tol=1e-16):
        raise ValueError(f"inconsistent OpenSTA total power {values}")
    return dict(zip(KEYS, values))


def parse_power(text):
    rows = [line.split()[1:5] for line in text.splitlines() if line.split()[:1] == ["Total"]]
    if len(rows) != 1:
        raise ValueError("expected one OpenSTA Total power row")
    return _watts(rows[0])


def parse_coverage(text):
    fields = dict(re.findall(r"^(saif|unannotated)\s+(\d+)\s*$", text, re.MULTILINE))
    if "unannotated" not in fields:
        raise ValueError("incomplete report_activity_annotation summary")
    annotated = int(fields.get("saif", 0))
    missing = int(fields["unannotated"])
    names = [s.strip() for s in text.partition("Unannotated pins:")[2].splitlines() if s.strip()]
    if len(names) != missing:
        raise ValueError("incomplete list of unannotated pins")
    return {"annotated_pins": annotated, "unannotated_pins": missing, "unannotated": names,
            "fraction": annotated / (annotated + missing) if annotated + missing else 0.0}


def scoped(scopes, average, instances, annotated):
    """Sum physical leaf rows, excluding unrelated similar prefixes and CTS outside the scope."""
    cells = {}
    for line in instances.splitlines():
        words = line.split(maxsplit=4)
        if len(words) == 5 and re.match(r"^[-+.\d]", words[0]):
            if words[4] in cells:
                raise ValueError(f"duplicate OpenSTA instance {words[4]}")
            cells[words[4]] = _watts(words[:4])
    pins = [s.strip() for s in re.findall(r"^\s*saif\s+(.+)$", annotated, re.MULTILINE) if not s.isdigit()]
    out = []
    for item in scopes:
        inst = item["netlist_instance"]
        if inst == ".":
            out.append({**item, "average": average})
            continue
        rows = [v for name, v in cells.items() if name == inst or name.startswith(inst + "/")]
        if not rows:
            raise ValueError(f"missing netlist instance {inst!r}. Supply a hierarchical gate netlist "
                             "with the instance preserved through implementation.")
        count = sum(name.startswith(inst + "/") for name in pins)
        if not count:
            raise ValueError(f"no SAIF pins annotated under {inst!r}, check VCD and gate hierarchy")
        out.append({**item, "instances": len(rows), "annotated_pins": count,
                    "average": {k: math.fsum(r[k] for r in rows) for k in KEYS}})
    return out


def measure(ctx, cfg, saif, tag, duration, raw):
    # --limit-scope trims everything above the DUT in trace2power's SAIF.
    with saif.open() as stream:
        header = stream.read(4096)
    root = re.search(r"\(INSTANCE\s+(\S+)", header)
    ticks = re.search(r"\(DURATION\s+(\d+)\)", header)
    if not root or root[1] != cfg.vcd_scope.split(".")[-1] or not ticks or int(ticks[1]) != duration:
        raise ValueError(f"unexpected SAIF root or duration in {saif}")
    scene = f" -scene {q(cfg.corner)}" if len(ctx.pdk.analysis_corners()) > 1 else ""
    power = "report_power -digits 10" + scene
    result = ctx.session.run(f"read_saif -scope {q(root[1])} {q(saif)}\n{power}", timeout=cfg.timeout_s)
    raw.write(f"\n## {tag}\n{result.output}\n")
    match = re.search(r"Annotated (\d+) pin activities", result.output)
    if not match:
        raise ValueError(f"missing OpenSTA activity count for {tag}")
    return parse_power(result.output), int(match[1])


def annotations(ctx, cfg, average, raw):
    def run(command):
        return ctx.session.run(command, timeout=cfg.timeout_s).output
    text = run("report_activity_annotation -report_unannotated")
    Path(ctx.path("power_annotation.rpt")).write_text(text)
    coverage = parse_coverage(text)
    instances = pins = ""
    if any(s["netlist_instance"] != "." for s in cfg.scopes):
        scene = f" -scene {q(cfg.corner)}" if len(ctx.pdk.analysis_corners()) > 1 else ""
        instances = run("report_power -digits 10 -instances [get_cells -hierarchical *]" + scene)
        pins = run("report_activity_annotation -report_annotated")
        raw.write("\n## Scoped cells\n" + instances + "\n" + pins + "\n")
    return coverage, scoped(cfg.scopes, average, instances, pins)
