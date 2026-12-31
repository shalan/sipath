"""Reproduce the OpenFrame GPIO 8 / net7 sensitivity to a same-width DEF rule."""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import re
from shutil import copyfile
from types import SimpleNamespace

from sipath.chip_signoff import read, require, sha
from sipath.config import Config
from sipath.tools.openroad.session import find_openroad
from sipath.tools.openroad.tclquote import q
from sipath.tools.run import run_tool

from . import openframe_hier_sta as sta, openframe_rcx as rcx
from .openframe_timing import checked, write

RULE = (" - M3DEFAULT + LAYER li1 WIDTH 170 + LAYER met1 WIDTH 140 + LAYER met2 WIDTH 140"
        " + LAYER met3 WIDTH 300 + LAYER met4 WIDTH 300 + LAYER met5 WIDTH 1600 ;\n")
TAG = " TAPERRULE M3DEFAULT"
PAIR = ("gpio_in[8]", "net7")
# Half the difference of the Metal3 and Metal2 default widths, in nm.
CLOSER = (300 - 140) // 2


def controls(joined):
    """Declare the same 300 nm rule in BOTH files. Only the GPIO 8 selector differs."""
    header = re.findall(r"^NONDEFAULTRULES (\d+) ;$", joined, re.M)
    require(len(header) == 1 and "M3DEFAULT" not in joined, "expected one NDR section")
    common = joined.replace(f"NONDEFAULTRULES {header[0]} ;\n",
                            f"NONDEFAULTRULES {int(header[0])+1} ;\n{RULE}")
    wires = re.findall(r"^    - gpio_in\[8\] \( PIN gpio_in\[8\] \)[^;]+;", common, re.M)
    prefix = "NEW met3 TAPERRULE GPIOI "
    require(len(wires) == 1 and wires[0].count(prefix) == 1 and RULE in common, "ambiguous GPIO 8 extension")
    return {name: common.replace(wires[0], wires[0].replace(prefix, f"NEW met3{tag} "))
            for name, tag in (("implicit", ""), ("explicit", TAG))}


def reduced():
    """Two parallel M2 tracks, a via and a straight M3 continuation. No cells or pads."""
    body = f"""VERSION 5.8 ;
DESIGN {rcx.WRAPPER} ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 3588000 5188000 ) ;
NONDEFAULTRULES 1 ;
{RULE}END NONDEFAULTRULES
PINS 4 ;
"""
    for pin, net, io, m, x, y in (("P", "F8", "INPUT", 3, 3177723, 2759100),
                                ("W", "F8", "OUTPUT", 2, 3104770, 2539460),
                                ("X", "net7", "INPUT", 2, 3105230, 2538270),
                                ("Y", "net7", "OUTPUT", 2, 3105230, 2745670)):
        body += (f" - {pin} + NET {net} + DIRECTION {io} + USE SIGNAL + PORT"
                 f" + LAYER met{m} ( -30 -30 ) ( 30 30 ) + PLACED ( {x} {y} ) N ;\n")
    body += f"""END PINS
NETS 2 ;
 - F8 ( PIN P ) ( PIN W ) + USE SIGNAL
 + ROUTED met2 ( 3104770 2539460 0 ) ( * 2759100 ) M2M3_PR ( 3166480 * 0 )
 NEW met3{TAG} ( 3166480 2759100 0 ) ( 3177723 * 0 ) ;
 - net7 ( PIN X ) ( PIN Y ) + USE SIGNAL
 + ROUTED met2 ( 3105230 2538270 0 ) ( * 2745670 0 ) ;
END NETS
END DESIGN
"""
    return {"implicit": body.replace(TAG, ""), "explicit": body}


def closer():
    """No rule in use, and net7 nearer by CLOSER: the gap OpenRCX sees if it takes GPIO 8's Metal2 for 300 nm wide."""
    body = reduced()["implicit"]
    require(body.count(" 3105230 ") == 3, "unexpected net7 track")
    return body.replace(" 3105230 ", f" {3105230-CLOSER} ")


# Check the metal and via boxes decoded by OpenDB on the very run that produces each SPEF.
SHAPES = """
set block [ord::get_db_block]
foreach name $watch {
    set wire [[$block findNet $name] getWire]
    set it [odb::dbWirePathItr]
    set path [odb::dbWirePath]
    set item [odb::dbWirePathShape]
    $it begin $wire
    while {[$it getNextPath $path]} {
        while {[$it getNextShape $item]} {
            set s [$item cget -shape]
            set l [$s getTechLayer]
            if {$l == "NULL"} {set layer VIA} else {set layer [$l getName]}
            puts "BOX $name $layer [$s xMin] [$s yMin] [$s xMax] [$s yMax]"
        }
    }
}
"""


def geometry(log, watch):
    rows = sorted(re.findall(r"^BOX (\S+) (\S+) (\d+) (\d+) (\d+) (\d+)$", log, re.M))
    require({r[0] for r in rows} == set(watch), "missing OpenDB shapes")
    require(any(r[0] == watch[0] and r[1] == "met3" and int(r[5])-int(r[3]) == 300 for r in rows),
            "missing default-width Metal3")
    return rows


def pair_ff(path, pair=PAIR):
    """Match the two copies of each mutual term using the RES nodes of each net."""
    parts = rcx.spef_text(path, rcx.WRAPPER).split("*D_NET ")
    names = [(k, v) for k, v in re.findall(r"^(\*\d+) (\S+)$", parts[0], re.M) if v in pair]
    keys = dict(names)
    nets = [p for p in parts[1:] if p.partition(" ")[0] in keys]
    require(len(names) == len(keys) == len(nets) == 2 and
            {keys[n.partition(" ")[0]] for n in nets} == set(pair), "missing or duplicate coupling net")
    terminals = []
    for net in nets:
        edges = net.split("*RES\n")[1].split("*END")[0].splitlines()
        terminals.append({node for line in edges for node in line.split()[1:3]})
    require(all(terminals) and not terminals[0] & terminals[1], "ambiguous coupling nodes")
    copies = []
    for net in nets:
        terms = []
        for row in net.split("*CAP\n")[1].split("*RES")[0].splitlines():
            values = row.split()
            if len(values) == 4:
                _, a, b, c = values
                if any(a in terminals[i] and b in terminals[1-i] for i in (0, 1)):
                    require(math.isfinite(float(c)) and float(c) >= 0, "invalid mutual C")
                    terms.append((*sorted((a, b)), float(c)))
        copies.append(sorted(terms))
    require(copies[0] and copies[0] == copies[1], "missing or asymmetric mutual C")
    return sum(c for _, _, c in copies[0]) * 1000


def extract(runner, cfg, root, body, lefs, deck, small):
    root.mkdir(parents=True)
    watch = ("F8", "net7") if small else (*PAIR, "gpio_out[12]")
    script = root / "probe.tcl"
    design, spef, log = (root / k for k in ("joined.def", "joined.spef", "probe.log"))
    design.write_text(body)
    script.write_text("".join(f"read_lef {q(p)}\n" for p in lefs) +
                      "read_def joined.def\nset watch [list " + " ".join(map(q, watch)) + "]\n" +
                      SHAPES + "define_process_corner -ext_model_index 0 X\n" +
                      f"extract_parasitics -ext_model_file {q(deck)}\nwrite_spef joined.spef\nexit\n")
    ctx = SimpleNamespace(dir=str(root), runner=runner, config=cfg)
    run_tool(ctx, ["openroad", "-no_init", "-no_splash", "-exit", script.name], str(log),
             mounts=tuple(map(str, [*lefs, deck])))
    return {"boxes": geometry(log.read_text(), watch), "mutual_ff": pair_ff(spef, watch[:2]),
            "sha256": {p.name: sha(p) for p in (script, design, spef, log)}}


def compare(a, b):
    require(a["boxes"] == b["boxes"], "OpenDB shapes differ between controls")
    result = {"explicit_minus_implicit_ff": b["mutual_ff"] - a["mutual_ff"]}
    if "slack_ns" in a:
        result["explicit_minus_implicit_ps"] = {
            pin: {check.removesuffix("_ns"): round(1000*(b["slack_ns"][pin][check]-v), 5)
                  for check, v in checks.items()} for pin, checks in a["slack_ns"].items()}
    return result


def run(manifest, root, sta_binary):
    data = checked(manifest)
    graph = read(manifest.parents[2] / "graph.json")
    root.mkdir(parents=True)
    base = root / "reference"
    code = sta.run(manifest, base, sta_binary)
    summary = read(base / "summary.json")
    require(code in (1, 3) and not summary["errors"] and summary["diagnostic_status"] in ("complete", "violations"),
            "incomplete reference run")
    cfg = Config.load()
    runner = find_openroad(cfg)
    extraction = read(base / "rcx/extraction.json")
    tools = extraction["identity"]["tools"]
    require(runner and all(tools[k] == v for k, v in runner.provenance().items()), "extractor changed")
    if tools["kind"] == "native":
        require(sha(tools["binary"]) == tools["binary_sha256"], "changed OpenROAD")
    _, lefs, decks = rcx.source_files(data, graph)
    joined = base / "rcx/joined.def"
    require(sha(joined) == extraction["comparison_sha256"][joined.name], "changed reference DEF")
    report = {"assembly_identity": data["identity"], "release_qualified": False, "tools": tools,
              "reference_sha256": sha(base / "summary.json"), "reference_ff": {}, "violations": summary["violations"][:]}
    for key in ("baseline.spef", "joined.spef"):
        file = base / "rcx" / key
        require(sha(file) == extraction["comparison_sha256"][key], "changed reference SPEF")
        report["reference_ff"][key] = pair_ff(file)
    for label, cases in (("reduced", reduced()), ("gcd8", controls(joined.read_text()))):
        results = {}
        for name, body in cases.items():
            work = root / label / name
            small = label == "reduced"
            row = extract(runner, cfg, work / "rcx", body, lefs[:1] if small else lefs, decks["nom"], small)
            if not small:
                for src in ("rcx/frame_nom.spef", "diagnostic.sdc", "pad.v"):
                    copyfile(base / src, work / src)
                views = {"comparison_sha256": row["sha256"], "corners": extraction["corners"]}
                timing = sta.analyze(data, work, summary["sta"]["binary"], "tt_nom", views, "joined")
                write(work / "joined_nom/timing.json", timing)
                row["slack_ns"] = timing["slack_ns"]
                report["violations"].extend(f"{name}: {v}" for v in timing["violations"])
            results[name] = row
        results.update(compare(results["implicit"], results["explicit"]))
        if label == "reduced":
            work = root / label / "closer/rcx"
            results["closer"] = extract(runner, cfg, work, closer(), lefs[:1], decks["nom"], True)
            results["explicit_minus_closer_ff"] = results["explicit"]["mutual_ff"] - results["closer"]["mutual_ff"]
        report[label] = results
    require(checked(manifest) == data and sha(summary["sta"]["binary"]) == summary["sta"]["sha256"],
            "changed assembly or OpenSTA")
    rcx.source_files(data, graph)
    write(root / "probe.json", report)
    print("Same-box coupling differences (fF)", {k: report[k]["explicit_minus_implicit_ff"]
                                               for k in ("reduced", "gcd8")})
    return 1 if report["violations"] else 3


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sta", default="sta")
    args = parser.parse_args()
    raise SystemExit(run(args.manifest.resolve(), args.output.resolve(), args.sta))
