"""Measure OpenFrame GCD8 crossings with quiet neighboring frame conductors."""
from __future__ import annotations

import argparse
from collections import defaultdict
import math
from pathlib import Path
import re
from shutil import copyfile

from sipath.chip_signoff import read, require, sha
from sipath.tools.openroad.tclquote import q
from sipath.tools.run import run_tool

from . import openframe_hier_sta as sta, openframe_rcx as rcx
from .openframe_timing import CORNERS, ERRORS, checked, write

# Database units are nm. Use the larger window for STA, retaining the small-window control.
MARGINS = (6000, 12000, 20000)
THRESHOLD_FF = 0.0001


def project(routes, boxes):
    """Add independent rectangular conductors. Their only use is as quiet field context."""
    body = rcx.frame_def(routes)
    require(set(boxes) == set(rcx.PORTS) and all(boxes.values()), "missing frame neighborhoods")
    widths, pins, nets, mapping = {}, [], [], {}
    for port, rects in sorted(boxes.items()):
        for m, cluster, left, bottom, right, top in rects:
            i = len(nets)
            dx, dy = right-left, top-bottom
            # Even widths give exact integer centerlines. Trim at most 1 nm on the high edge.
            w = min(dx, dy) // 2 * 2
            require(m in range(1, 6) and w > 0 and cluster > 0, f"invalid conductor near {port}")
            if dx > dy:
                x, y, x1, y1 = left, bottom+w//2, right, bottom+w//2
                drawn = [left, bottom, right, bottom+w]
            else:
                x, y, x1, y1 = left+w//2, bottom, left+w//2, top
                drawn = [left, bottom, left+w, top]
            rule = widths.setdefault((m, w), f"CTX{len(widths)}")
            for pin, a, b, direction in (("A", x, y, "INPUT"), ("B", x1, y1, "OUTPUT")):
                pins.append(f" - {pin}{i} + NET C{i} + DIRECTION {direction} + USE SIGNAL"
                            f" + PORT + LAYER met{m} ( -1 -1 ) ( 1 1 ) + PLACED ( {a} {b} ) N ;\n")
            nets.append(f" - C{i} ( PIN A{i} ) ( PIN B{i} ) + USE SIGNAL + NONDEFAULTRULE {rule}\n"
                        f" + ROUTED met{m} ( {x} {y} 0 ) ( {x1} {y1} 0 ) ;\n")
            mapping[f"C{i}"] = {"port": port, "layer": f"met{m}", "cluster": cluster,
                                "gds_nm": [left, bottom, right, top], "def_nm": drawn}
    rules = []
    for (m, width), rule in widths.items():
        layers = [140, 140, 300, 300, 1600]
        layers[m-1] = width
        rules.append(f" - {rule} + LAYER li1 WIDTH 170" +
                     "".join(f" + LAYER met{j} WIDTH {v}" for j, v in enumerate(layers, 1)) + " ;\n")
    for label, count, rows in (("NONDEFAULTRULES", 2, rules), ("PINS", 30, pins), ("NETS", 15, nets)):
        header, end = f"{label} {count} ;", f"END {label}"
        require(body.count(header) == body.count(end) == 1, f"unexpected {label} section")
        body = body.replace(header, f"{label} {count+len(rows)} ;").replace(end, "".join(rows) + end)
    return body, mapping


def audit_shapes(log, mapping):
    """Check the actual decoded metal. Missing, duplicate or resized context is fatal."""
    rows = re.findall(r"^CONTEXT (C\d+) (met\d+) (\d+) (\d+) (\d+) (\d+)$", log, re.M)
    seen = {name: (layer, list(map(int, coords))) for name, layer, *coords in rows}
    expected = {k: (v["layer"], v["def_nm"]) for k, v in mapping.items()}
    require(len(rows) == len(seen) and seen == expected, "OpenDB changed frame context shapes")


SHAPES = """
set block [ord::get_db_block]
set it [odb::dbWirePathItr]
set path [odb::dbWirePath]
set item [odb::dbWirePathShape]
foreach net [$block getNets] {
    set name [$net getName]
    if {![regexp {^C[0-9]+$} $name]} {continue}
    $it begin [$net getWire]
    while {[$it getNextPath $path]} {
        while {[$it getNextShape $item]} {
            set s [$item cget -shape]
            set layer [[$s getTechLayer] getName]
            puts "CONTEXT $name $layer [$s xMin] [$s yMin] [$s xMax] [$s yMax]"
        }
    }
}
"""


def measure(ctx, root, corner, lef, deck, mapping):
    script, log = (root / f"{corner}.{ext}" for ext in ("tcl", "log"))
    script.write_text(f"read_lef {q(lef)}\nread_def frame.def\n" + SHAPES +
                      "define_process_corner -ext_model_index 0 X\n" +
                      f"extract_parasitics -coupling_threshold {THRESHOLD_FF} -ext_model_file {q(deck)}\n"
                      f"write_spef {corner}.spef\nexit\n")
    run_tool(ctx, ["openroad", "-no_init", "-no_splash", "-exit", script.name], str(log),
             mounts=(str(lef), str(deck)))
    audit_shapes(log.read_text(), mapping)


def grounded(raw, out, mapping):
    """Fold each mutual term onto its active endpoint once, retaining the raw two-sided evidence."""
    parts = rcx.spef_text(raw, rcx.TOP).split("*D_NET ")
    header = parts[0].split("*NAME_MAP")[0]
    pairs = re.findall(r"^(\*\d+) (\S+)$", parts[0].split("*NAME_MAP")[-1].split("*PORTS")[0], re.M)
    names = dict(pairs)
    active = {f"F{i}": p for i, p in enumerate(rcx.PORTS)}
    expected = set(active) | set(mapping)
    require(len(names) == len(pairs) == len(expected) and set(names.values()) == expected,
            "wrong frame or neighbor name map")
    terms = {}
    for name in expected:
        i = name[1:]
        a, b = (f"P{i}", f"W{i}") if name in active else (f"A{i}", f"B{i}")
        if name in active and int(i) >= 10:
            a, b = b, a
        terms[name] = (a, b)
    owners = {node: name for name, endpoints in terms.items() for node in endpoints}
    seen, mutual, nets = set(), defaultdict(dict), {}
    for part in parts[1:]:
        lines = [line.split() for line in part.splitlines() if line.strip()]
        require(lines and len(lines[0]) == 2, "malformed net header")
        key, total = lines[0]
        require(key in names, "unknown net in context SPEF")
        name = names[key]
        a, b = terms[name]
        require(name not in seen and len(lines) >= 10 and lines[1] == ["*CONN"]
                and sorted(lines[2:4]) == sorted([["*P", a, "I"], ["*P", b, "O"]])
                and lines[4] == ["*CAP"] and lines[-3] == ["*RES"] and lines[-1] == ["*END"]
                and len(lines[-2]) == 4 and set(lines[-2][1:3]) == {a, b},
                f"unexpected two-terminal network at {name}")
        seen.add(name)
        ground, caps = {}, []
        for row in lines[5:-3]:
            value = float(row[-1])
            require(math.isfinite(value) and value >= 0, f"invalid capacitance on {name}")
            if len(row) == 3:
                require(row[1] not in ground, "duplicate ground term")
                ground[row[1]] = value
            else:
                require(len(row) == 4, "invalid coupling term")
                u, v = row[1:3]
                require(u in owners and v in owners, "unknown coupling terminal")
                nu, nv = owners[u], owners[v]
                require(nu != nv and name in (nu, nv), "misbound coupling")
                if nu in active or nv in active:
                    require((nu in active) != (nv in active), "coupled active crossings")
                    pin, other = (u, v) if nu in active else (v, u)
                    wire = owners[other]
                    require(mapping[wire]["port"] == active[owners[pin]], "cross-window coupling")
                    copies = mutual[pin, other]
                    require(name not in copies, "duplicate mutual term")
                    copies[name] = value
                    if name in active:
                        caps.append({"pin": pin, "neighbor": wire, "node": other, "pf": value})
        require(set(ground) == {a, b} and math.isclose(float(total), sum(float(r[-1]) for r in lines[5:-3]),
                                                       rel_tol=1e-5), f"inconsistent total at {name}")
        if name in active:
            require(sum(c["pf"] for c in caps) > 0, f"no measured coupling at {name}")
            nets[name] = {"ground_pf": ground, "coupling": caps, "total_pf": float(total), "ohm": float(lines[-2][-1])}
    require(seen == expected, "incomplete frame SPEF")
    require(all(len(d) == 2 and len(set(d.values())) == 1 for d in mutual.values()), "asymmetric mutual term")

    body = header + "*NAME_MAP\n" + "".join(f"*{i} {n}\n" for i, n in enumerate(active, 1))
    for i, name in enumerate(active, 1):
        a, b = terms[name]
        row = nets[name]
        effective = {u: c + math.fsum(t["pf"] for t in row["coupling"] if t["pin"] == u)
                     for u, c in row["ground_pf"].items()}
        row["quiet_pf"] = effective
        body += (f"*D_NET *{i} {row['total_pf']}\n*CONN\n*P {a} I\n*P {b} O\n"
                 f"*CAP\n1 {a} {effective[a]}\n2 {b} {effective[b]}\n"
                 f"*RES\n1 {a} {b} {row['ohm']}\n*END\n\n")
    out.write_text(body)
    return {active[k]: v for k, v in nets.items()}


def extract(root, margin, intact, lef, decks, reference, reuse):
    """Cache only raw extractions. Rebuild geometry, recheck every hash and repeat reduction."""
    root.mkdir(parents=True)
    ctx, tools = rcx.engine(root)
    require(tools == reference["identity"]["tools"], "changed extraction tools")
    design, mapping = project(intact["routes"], intact["neighbors"][str(margin)])
    for wire in mapping.values():
        wire["pins"] = intact["cluster_pins"].get(str(wire["cluster"]), [])
    (root / "frame.def").write_text(design)
    write(root / "neighbors.json", mapping)
    inputs = [root / "frame.def", root / "neighbors.json", Path(__file__), lef, *decks.values()]
    identity = {"isolated": reference["identity"], "margin_nm": margin, "threshold_ff": THRESHOLD_FF,
                "files": {p.name: sha(p) for p in inputs}}
    if reuse:
        rcx.cached_frame(reuse, root, identity)
    corners = {}
    for c, deck in decks.items():
        if not reuse:
            measure(ctx, root, c, lef, deck, mapping)
        raw, quiet, mapped = (root / f"{key}.spef" for key in (c, f"quiet_{c}", f"frame_{c}"))
        values = grounded(raw, quiet, mapping)
        nets = rcx.frame_spef(quiet, mapped)
        for port, row in values.items():
            original = reference["corners"][c]["nets"][port]
            require(math.isclose(nets[port]["ohm"], original["ohm"], rel_tol=1e-5),
                    f"changed active wire resistance on {port}")
            row["mutual_pf"] = math.fsum(t["pf"] for t in row["coupling"])
            row["isolated_pf"] = original["pf"]
            row["change_pf"] = row["total_pf"] - original["pf"]
        corners[c] = {"raw_sha256": sha(raw), "quiet_sha256": sha(quiet), "spef_sha256": sha(mapped),
                      "nets": values}
    require(identity["files"] == {p.name: sha(p) for p in inputs}, "frame inputs changed during extraction")
    report = {"identity": identity, "assembly_identity": reference["assembly_identity"], "reused": bool(reuse),
              "rectangles": len(mapping), "clusters": len({v["cluster"] for v in mapping.values()}),
              "corners": corners, "release_qualified": False}
    write(root / "extraction.json", report)
    return report


def check_windows(windows):
    """Compare both terminal loads as well as total and mutual C at the reported precision."""
    require(set(windows) == set(MARGINS), "missing frame window")
    selected = windows[MARGINS[-1]]["corners"]
    differences = {}
    for m, report in windows.items():
        maximum = 0.0
        for c in rcx.RC:
            for p in rcx.PORTS:
                a, b = (corners[c]["nets"][p] for corners in (report["corners"], selected))
                for key in ("total_pf", "mutual_pf", "quiet_pf"):
                    left, right = a[key], b[key]
                    if key == "quiet_pf":
                        require(set(left) == set(right), "different terminal sets")
                        delta = max(abs(left[u]-right[u]) for u in left)
                    else:
                        delta = abs(left-right)
                    require(math.isfinite(delta), "invalid window capacitance")
                    maximum = max(maximum, delta)
        differences[str(m)] = maximum*1000
    # One part in 100,000 of 1 fF. This checks window stability on this fixture.
    require(differences[str(MARGINS[-2])] <= 1e-5, "frame loads still change between the two largest windows")
    return differences


def check_inputs(root, base, corner, original, coupled, measured):
    """Only the frame SPEF may change between the two timing measurements."""
    rc = corner.split("_")[1]
    frame = Path("rcx") / f"frame_{rc}.spef"
    before = original["inputs_sha256"].copy()
    after = coupled["inputs_sha256"].copy()
    require(before.pop(str(base / frame)) == sha(base / frame)
            and after.pop(str(root / frame)) == measured["corners"][rc]["spef_sha256"],
            "wrong frame timing input")
    for key in ("diagnostic.sdc", "pad.v"):
        require(before.pop(str(base / key)) == after.pop(str(root / key)), f"changed {key}")
    require(before == after, "changed non-frame timing inputs")


def timing(data, root, base, summary, measured, report):
    for src in ("diagnostic.sdc", "pad.v"):
        copyfile(base / src, root / src)
    binary = summary["sta"]["binary"]
    for name in CORNERS:
        original = summary["corners"][name]
        if name.startswith("ff_"):
            report["corners"][name] = {"status": "uncharacterized"}
            continue
        try:
            row = sta.analyze(data, root, binary, name, measured)
            previous = base / name / "timing.json"
            require(sha(previous) == original["report_sha256"], "changed isolated timing report")
            check_inputs(root, base, name, read(previous), row, measured)
            write(root / name / "timing.json", row)
            baseline = original["slack_ns"]
            delta = {p: {k.removesuffix("_ns"): round(1000*(v-baseline[p][k]), 5) for k, v in checks.items()}
                     for p, checks in row["slack_ns"].items()}
            report["corners"][name] = {"status": row["status"], "slack_ns": row["slack_ns"],
                                       "quiet_minus_isolated_ps": delta,
                                       "report_sha256": sha(root / name / "timing.json")}
            report["violations"].extend(f"{name}: {v}" for v in row["violations"])
        except ERRORS as exc:
            report["errors"].append(f"{name}: {exc}")
            report["corners"][name] = {"status": "inconclusive", "error": str(exc)}
        write(root / "summary.json", report)
    require(sha(binary) == summary["sta"]["sha256"], "changed OpenSTA")


def run(manifest, root, sta_binary, reuse=None):
    data = checked(manifest)
    graph = read(manifest.parents[2] / "graph.json")
    root.mkdir(parents=True)
    base = root / "isolated"
    report = {"assembly_identity": data["identity"], "release_qualified": False, "chip_timing": "inconclusive",
              "scope": "GCD8 GPIO 0-14 with quiet frame metal only, excluding cell interiors, board and fill",
              "diagnostic_status": "incomplete", "errors": [], "violations": [], "corners": {}, "windows": {}}
    try:
        sta.run(manifest, base, sta_binary, reuse / "isolated/rcx" if reuse else None, margins=MARGINS)
        summary = read(base / "summary.json")
        report["violations"] += ["isolated " + v for v in summary["violations"]]
        require(summary["diagnostic_status"] in ("complete", "violations") and not summary["errors"],
                "incomplete isolated benchmark, see isolated/summary.json")
        report["isolated_sha256"] = sha(base / "summary.json")
        report["gds_sha256"] = summary["gds_sha256"]
        report["sta"] = summary["sta"]
        boundary = read(base / "boundary/boundary.json")
        clusters = base / "boundary/clusters.json"
        require(sha(clusters) == boundary["raw_sha256"] and boundary["assembly_identity"] == data["identity"],
                "stale physical traces")
        intact = read(clusters)["intact"]
        ref = base / "rcx/extraction.json"
        require(sha(ref) == summary["extraction_sha256"], "stale isolated extraction")
        reference = read(ref)
        _, lefs, decks = rcx.source_files(data, graph)
        windows = {}
        for margin in MARGINS:
            folder = "rcx" if margin == MARGINS[-1] else f"window_{margin}"
            result = extract(root / folder, margin, intact, lefs[0], decks, reference, reuse / folder if reuse else None)
            windows[margin] = result
            report["windows"][str(margin)] = {"folder": folder, "rectangles": result["rectangles"],
                                              "clusters": result["clusters"], "reused": result["reused"],
                                              "extraction_sha256": sha(root / folder / "extraction.json")}
        report["max_delta_from_largest_ff"] = check_windows(windows)
        timing(data, root, base, summary, windows[MARGINS[-1]], report)
        require(checked(manifest) == data and sha(clusters) == boundary["raw_sha256"], "changed assembly or traces")
        rcx.source_files(data, graph)
        require(sha(base / "summary.json") == report["isolated_sha256"] and sha(ref) == summary["extraction_sha256"],
                "changed isolated reference")
        for meta in report["windows"].values():
            require(sha(root / meta["folder"] / "extraction.json") == meta["extraction_sha256"],
                    "changed window report")
        if not report["errors"]:
            report["diagnostic_status"] = "violations" if report["violations"] else "complete"
    except ERRORS + (RuntimeError,) as exc:
        report["errors"].append(str(exc))
    write(root / "summary.json", report)
    print("Quiet frame diagnostic", report["diagnostic_status"], report["errors"], report["violations"])
    return 1 if report["violations"] else 3


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path, help="new directory")
    parser.add_argument("--sta", default="sta")
    parser.add_argument("--reuse", type=Path, help="previous coupling run directory")
    args = parser.parse_args()
    raise SystemExit(run(args.manifest.resolve(), args.output.resolve(), args.sta,
                         args.reuse.resolve() if args.reuse else None))
