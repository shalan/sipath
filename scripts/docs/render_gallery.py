"""Render the selected public design attempts with KLayout and OpenROAD.

Run from the checkout as shown in docs/gallery.md. GDS layer numbers follow
the corresponding SiPath stream maps. No geometry is added to a design.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

from klayout import db, lay

# Local interconnect, M1 through M5. IHP uses a different stream map.
SKY = {(67, 20): 0x253562, (68, 20): 0x4655A8, (69, 20): 0x6E9CFF,
       (70, 20): 0x34D6C5, (71, 20): 0xFF893B, (72, 20): 0xFFD69A}
IHP = {(8, 0): 0x515BBD, (10, 0): 0x6E9CFF, (30, 0): 0x34D6C5,
       (50, 0): 0xFF893B, (67, 0): 0xFFD69A}
BG = "#0e1231"


def stream(source, target, layers, width, window=None):
    """Draw the actual top cell at full hierarchy depth, with the routing layers isolated."""
    view = lay.LayoutView()
    view.set_config("background-color", BG)
    view.set_config("grid-visible", "false")
    view.set_config("text-visible", "false")
    view.load_layout(str(source), False)
    view.max_hier()
    top = view.active_cellview().cell
    box = db.DBox(*window) if window else top.dbbox()
    view.clear_layers()
    for (layer, datatype), color in layers.items():
        item = lay.LayerProperties()
        item.source = f"{layer}/{datatype}@1"
        item.fill_color = item.frame_color = color
        item.dither_pattern = 0
        view.insert_layer(view.end_layers(), item)
    box = box.enlarged(box.width() * 0.018)
    height = round(width * box.height() / box.width())
    view.save_image_with_options(str(target), width, height, 1, 3, 0, box, False)
    return top.name


# Gallery slug -> directory under runs/. The step and output come from the
# recorded parent chain, even if a later attempt was rejected.
GDS = {
    "mcu8": "mcu8", "unguarded": "unguarded", "sram2": "sram2", "gcd8": "gcd8_macro_route_search",
    "openframe": "frame", "fabric": "fab/runs/tiny_fabric", "logic": "fab/runs/Logic",
    "ihp": "ihp_add8", "uart": "uart_fifo", "crc8": "bambu", "imported": "classic/imported",
}
PLACED = {"aes": "gallery-aes/run", "sram8": "gallery-sram8"}
# Window in microns along ana.vref_lo between the pad and the split.
REFERENCE = (1050, 1092, 1090, 1126)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def chain(graph):
    attempts = {a["id"]: a for a in graph["attempts"]}
    key = graph["head"]
    while key:
        a = attempts.pop(key)
        yield a
        key = a["parent"]


def verified_digest(attempt, filename):
    checksum = digest(Path(filename))
    expected = attempt.get("artifacts", {}).get(filename)
    if not expected or not checksum.startswith(expected):
        raise ValueError(f"source changed after the run: {filename}")
    return checksum


def record(graph, attempt, filename):
    provenance = graph["provenance"]
    checksum = verified_digest(attempt, filename)
    return dict(design=graph["design"], pdk=graph["pdk"], release=provenance["pdk_release"]["version"],
                commit=provenance["sipath"]["commit"], tools=provenance["image"],
                platform=provenance["platform"], threads=provenance["threads"],
                verdict=graph["verification"]["verification"], attempt=attempt["id"],
                file=Path(filename).name, sha256=checksum)


def render(runs, dest, frame):
    from sipath import heatmap
    from sipath.viz import render as openroad

    dest.mkdir(parents=True, exist_ok=True)
    previews = dest / "previews"
    previews.mkdir(exist_ok=True)
    records = {}
    for slug, folder in GDS.items():
        root = frame if slug == "openframe" and frame else runs / folder
        g = json.loads((root / "graph.json").read_text())
        key = "chip_gds" if slug == "openframe" else "gds"
        a = next(a for a in chain(g) if key in a["outputs"])
        source = a["outputs"][key]
        info = records[slug] = record(g, a, source)
        palette = IHP if g["pdk"] == "ihp-sg13g2" else SKY
        print(slug, a["id"], info["verdict"], flush=True)
        if slug in ("mcu8", "unguarded"):
            extract = next(t for t in chain(g) if t["step"] == "extract")
            analog = next(t for t in chain(g) if t["step"] == "route_analog")
            report = extract["outputs"]["analog_coupling"]
            info["coupling_sha256"] = verified_digest(extract, report)
            coupling = json.loads(Path(report).read_text())
            shields = analog["outputs"].get("analog_shield", {})
            info["references"] = {
                net: dict(digital_ff=coupling[net]["digital_ff"], total_ff=coupling[net]["total_ff"],
                          shield_coverage=shields.get(net, {}).get("coverage", 0))
                for net in ("ana.vref_lo", "ana.vref_hi")
            }
            info["reference_window_um"] = REFERENCE
            stream(source, dest / (slug + "-reference.png"), palette, 720, REFERENCE)
            if slug == "unguarded":
                continue
            info["core_window_um"] = (238, 238, 1262, 1262)
            stream(source, dest / "mcu8-core.png", palette, 1050, info["core_window_um"])
        info["top"] = stream(source, dest / (slug + ".png"), palette, 2048)
        stream(source, previews / (slug + ".png"), palette, 640 if slug == "mcu8" else 440)
        if slug == "openframe":
            wrapper = next(a for a in chain(g) if a["step"] == "signoff")
            die = wrapper["outputs"]["gds"]
            records["wrapper"] = record(g, wrapper, die)
            precheck = next(t for t in chain(g) if t["step"] == "precheck")
            foundry = precheck["outputs"]["precheck"]
            info["precheck"] = {k: v["status"] for k, v in foundry["checks"].items()}
            info["oeb_details"] = foundry["checks"]["oeb"]["details"]
            info["chip_check_pass"] = a["metrics"]["chip_check_pass"]
            info["chip_drc_run"] = "chip_drc" in a["metrics"]
            stream(die, dest / "wrapper.png", SKY, 960)
        if slug == "uart":
            route = next(t for t in chain(g) if t["step"] == "route_digital")
            info["heatmaps"] = {}
            for kind in ("routing", "placement"):
                data = route["outputs"]["heatmaps"][kind]["csv"]
                checksum = verified_digest(route, data)
                unit, bins = heatmap.read(data)
                stats = heatmap.summary(kind, unit, bins)
                info["heatmaps"][kind] = dict(attempt=route["id"], csv_sha256=checksum, unit=unit,
                                              bins=len(bins), peak=stats["peak"], p95=stats["p95"],
                                              hot_threshold=stats["hot_threshold"], hot_share=stats["hot_share"])
                (dest / f"{kind}.svg").write_text(heatmap.svg(kind, unit, bins))

    # Docker Desktop can keep its mount busy after OpenROAD exits. Keep
    # the diagnostic Tcl and log with the runs, outside the published tree.
    work = runs / "gallery-renders"
    work.mkdir(exist_ok=True)

    def draw(name, graph, attempt, resolution=None):
        source = attempt["checkpoint"]
        records[name] = record(graph, attempt, source)
        output = work / (name + ".png")
        openroad(source, str(output), resolution=resolution)
        shutil.copyfile(output, dest / output.name)

    for slug, folder in PLACED.items():
        g = json.loads((runs / folder / "graph.json").read_text())
        draw(slug, g, next(chain(g)), 0.55 if slug == "aes" else None)

    g = json.loads((runs / GDS["gcd8"] / "graph.json").read_text())
    decision = next(d for d in g["decisions"] if d["at"] == "extract" and d["complete"])
    for point in decision["candidates"]:
        branch = list(chain({**g, "head": point["attempt"]}))
        place = next(a for a in branch if a["step"] == "place")
        density = place["outputs"]["density"]["used"]
        name = f"placement-{density * 100:.0f}"
        draw(name, g, place, 76.035 / 430)
        records[name].update(density=density, extracted=point["attempt"],
                             setup_ns=point["score"], hold_ns=branch[0]["metrics"]["whs"],
                             winner=decision["winner"] == point["attempt"])

    (dest / "sources.json").write_text(json.dumps(records, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=Path("runs"))
    parser.add_argument("--frame", type=Path, help="Use a separate completed OpenFrame run")
    parser.add_argument("--dest", type=Path, default=Path("docs/images/layouts"))
    args = parser.parse_args()
    render(args.runs, args.dest, args.frame)
