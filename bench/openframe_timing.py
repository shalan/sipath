"""Probe the OpenFrame GCD8 top in OpenSTA and audit a chip timing evidence bundle."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re

from sipath import assembly, chip_signoff
from sipath.chip_signoff import Evidence, read, require, sha
from sipath.hier_sta import _spef
from sipath.timing_views import delay_arcs
from sipath.tools import process
from sipath.tools.openroad.tclquote import q

TOP = "caravel_openframe"
WRAPPER = "openframe_project_wrapper"
GPIO = "sky130_ef_io__gpiov2_pad"
BASE = "sky130_fd_io__top_gpiov2"  # what the PDK's GPIO contains, in its Verilog and its layout; this one is characterized
CORNERS = tuple(f"{p}_{rc}" for p in ("tt", "ss", "ff") for rc in ("nom", "min", "max"))
PORTS = {"clocks": ["gpio[0]"], "inputs": [f"gpio[{i}]" for i in range(1, 10)] + ["resetb"],
         "outputs": [f"gpio[{i}]" for i in range(10, 15)]}
EXPECTED = {k: len(v) for k, v in PORTS.items()}
ERRORS = (OSError, ValueError, KeyError, TypeError, OverflowError)


def write(path, obj):
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, allow_nan=False) + "\n")


def check_design(data, graph, manifest):
    """Keep this example's four-bit port budget tied to the matching source and selected chip."""
    head = [a for a in graph["attempts"] if a["id"] == graph["head"]]
    require(len(head) == 1 and head[0]["step"] == "integrate" and head[0]["status"] == "selected"
            and head[0]["outputs"].get("chip_assembly") == str(manifest)
            and head[0]["artifacts"].get(str(manifest)) == sha(manifest)[:16],
            "expected the selected integration manifest")
    rtl = Path(assembly.__file__).parent / "examples" / "rtl"
    inputs = graph["inputs"]["files"]
    for name in ("gcd8.v", "openframe_gcd8.v", "openframe_gcd8.sdc"):
        matches = [value for path, value in inputs.items() if Path(path).name == name]
        require(matches == [sha(rtl / name)[:16]], f"expected the reference {name}")
    check_directions(Path(data["files"]["wrapper"]["path"]).read_text())


def check_directions(wrapper):
    """Verify the active-low pad controls so a different GCD_W cannot inherit this budget."""
    for control, active in (("gpio_inp_dis", range(10)), ("gpio_oeb", range(10, 15))):
        rows = re.findall(rf"^\s*assign\s+{control}\[(\d+)\]\s*=\s*gpio_loopback_(zero|one)\[(\d+)\]\s*;",
                          wrapper, re.M)
        expected = {(str(i), "zero" if i in active else "one", str(i)) for i in range(44)}
        require(len(rows) == 44 and set(rows) == expected, f"unexpected GCD8 {control} assignment")


def checked(path):
    files = read(path)["files"]
    data = assembly.load(path, files["chip_gds"]["path"], files["wrapper_gds"]["path"])
    check_design(data, read(path.parents[2] / "graph.json"), path)
    check = read(files["chipcheck"]["path"])
    require(data["top"] == TOP and data["wrapper"] == WRAPPER and check.get("seal_centred") is True
            and len(check.get("seal_placements", [])) == 1 and check.get("seal_touches_frame") == {},
            "need a sealed OpenFrame assembly")
    require(set(data["wrapper_corners"]) == set(CORNERS), "incomplete SKY130A wrapper corner set")
    return data


def cells(path):
    """Inventory only. The filename alone does not establish the Liberty master or its arcs."""
    source = re.sub(r"/\*.*?\*/|//[^\n]*", "", path.read_text(), flags=re.S)
    return re.findall(r'\bcell\s*\(\s*"?([\w.$-]+)"?\s*\)\s*\{', source)


def pad_wrapper(source):
    """The PDK's own module for the frame's GPIO, with its supplies: only the characterized pad inside it, every
    port on the pin of the same name. No cell is renamed and no timing is assumed for the module itself."""
    found = re.findall(rf"^module\s+{GPIO}\s*\(.*?^endmodule", source, re.S | re.M)
    require(len(found) == 1, f"expected one {GPIO} module in the PDK's Verilog")
    text = re.sub(r"`ifdef\s+USE_POWER_PINS(.*?)`endif[^\n]*", r"\1", found[0], flags=re.S)
    plain = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
    require("`" not in plain and "assign" not in plain, f"unsupported {GPIO} module")
    body = re.sub(r"^module[^;]*;|\bendmodule|\b(?:input|output|inout)\b[^;]*;", "", plain, flags=re.S).strip()
    inst = re.fullmatch(rf"{BASE}\s+\w+\s*\(([^;]*)\)\s*;", body, re.S)
    require(inst is not None, f"{GPIO} is more than {BASE}")
    pins = re.findall(r"\.(\w+)\s*\(\s*(\w+)\s*\)", inst.group(1))
    ports = re.findall(r"\w+", re.search(rf"{GPIO}\s*\((.*?)\)", plain, re.S).group(1))
    require(pins and all(a == b for a, b in pins) and sorted(a for a, _ in pins) == sorted(ports),
            f"{GPIO} renames or drops a pin of {BASE}")
    return text


def probe(data, out, sta):
    """Run a diagnostic TT link of the actual powered reference, without parasitics."""
    files = data["files"]
    libdir = Path(files["model:sky130_fd_io/sky130_ef_io"]["path"]).parents[1] / "lib"
    inventory = {p.name: cells(p) for p in sorted(libdir.glob("*.lib"))}
    write(out / "io-cells.json", inventory)
    matches = [name for name, masters in inventory.items() if GPIO in masters]
    (out / "pad.v").write_text(pad_wrapper(Path(files["model:sky130_fd_io/sky130_ef_io"]["path"]).read_text()) + "\n")
    tt = libdir / f"{BASE}_tt_tt_025C_1v80_3v30.lib"
    libs = [Path(data["wrapper_corners"]["tt_nom"]["liberty"]["path"])]
    if tt.is_file():
        libs.append(tt)
    inputs = {str(p): sha(p) for p in libs}
    lines = [f"read_liberty {q(p)}" for p in libs] + ["read_verilog pad.v"]
    lines.extend("read_verilog " + q(files[k]["path"]) for k in ("powered_wrapper", "frame_io", "frame_top"))
    lines.append(f"link_design {TOP}")
    for role, names in PORTS.items():
        for name in names:
            lines.append(f"set p [get_ports -quiet {q(name)}]")
            lines.append(f'if {{[llength $p] != 1 || ![string equal [get_full_name $p] {q(name)}]}} {{error "wrong {role} port"}}')
    # Mirror the example wrapper's budget on active external ports for this link probe only.
    (out / "probe.sdc").write_text(
        "create_clock -name clk -period 20.0 [get_ports {gpio[0]}]\n"
        "set_clock_uncertainty 0.2 [get_clocks clk]\n"
        f"set_input_delay 2.0 -clock clk [get_ports {q(' '.join(PORTS['inputs']))}]\n"
        f"set_output_delay 2.0 -clock clk [get_ports {q(' '.join(PORTS['outputs']))}]\n")
    lines.extend(["read_sdc probe.sdc", 'puts "PROBE_CLOCKS [llength [all_clocks]]"',
                  f'puts "PROBE_GPIO [llength [get_lib_cells -quiet */{BASE}]]"',
                  "report_checks -from [get_ports " + q(" ".join(PORTS["inputs"])) + "] -path_delay min_max",
                  "report_checks -to [get_ports " + q(" ".join(PORTS["outputs"])) + "] -path_delay min_max",
                  "puts PROBE_DONE", "exit"])
    (out / "probe.tcl").write_text("\n".join(lines) + "\n")
    result = process.run([sta, "-no_splash", "-no_init", "-exit", "probe.tcl"],
                         str(out / "probe.log"), cwd=str(out), timeout=300)
    log = result.output
    require(result.rc == 0 and not result.timed_out and "PROBE_DONE" in log.splitlines()
            and "PROBE_CLOCKS 1" in log.splitlines() and not re.search(r"^Error[: ]", log, re.M),
            "OpenSTA probe incomplete, inspect probe.log")
    require(all(sha(p) == h for p, h in inputs.items()), "Liberty changed during probe")
    return {"scope": "TT reference link only, diagnostic constraints, no extraction",
            "ports": PORTS, "libraries_sha256": inputs, "io_libraries_scanned": len(inventory),
            "exact_gpio_libraries": matches, "tt_candidate_cells": inventory.get(tt.name, []),
            "gpio_model": {"cell": BASE, "through": f"the PDK's {GPIO} module"},
            "linked_gpio_model": "PROBE_GPIO 1" in log.splitlines(),
            "paths_through_pads": len(re.findall(rf"/(?:IN|PAD) \({BASE}\)", log)),
            "blackboxes": sorted(set(re.findall(r"module (\S+) not found\. Creating black box", log))),
            "no_path_reports": log.count("No paths found."), "log_sha256": sha(out / "probe.log")}


def gpio_model(path):
    """Require one unambiguous model and nonempty delay tables in both directions. The PDK's module for the
    frame's pad only contains BASE (pad_wrapper), so a bundle times through that module and BASE's own Liberty."""
    source = re.sub(r"/\*.*?\*/|//[^\n]*", "", path.read_text(), flags=re.S)
    require(cells(path) in ([GPIO], [BASE]), f"{path}: expected a single {GPIO} or {BASE} cell")
    arcs = {(k[0], k[1], k[4]) for k, values in delay_arcs(source).items()
            if values and all(math.isfinite(x) for x in values)}
    for pin, related in (("IN", "PAD"), ("PAD", "OUT"), ("PAD", "OE_N")):
        for table in ("cell_rise", "cell_fall"):
            require((pin, related, table) in arcs, f"{path}: missing {related} to {pin} {table}")


def templates(data):
    """Use the release contract. The timing deck pins the additional design-specific inputs."""
    gds_hash = sha(data["files"]["chip_gds"]["path"])
    profile = {"top": TOP, "gds_sha256": gds_hash, "expected_io": EXPECTED, "database": "chip.odb",
               "export": "chip-db.gds", "powered_netlist": "chip.powered.v", "sdc": "chip.sdc",
               "spef": {c: f"{c}.spef" for c in CORNERS}, "reports": {"timing": "timing.json"},
               "decks": {"timing": "timing-deck.json", "extraction": "extraction.json"}}
    deck = {"assembly_identity": data["identity"], "ports": PORTS, "corners": {}}
    for name in CORNERS:
        lib = data["wrapper_corners"][name]["liberty"]["path"]
        deck["corners"][name] = {"stdcell_sha256": sha(lib), "io_liberty": f"{name}.gpio.lib",
                                  "io_sha256": None}
    return profile, deck


def audit(data, path, evidence):
    """Recheck an independently produced timing record. No executable input from the bundle."""
    prof = read(evidence.add(str(path)))
    target, required = templates(data)
    for k in ("top", "gds_sha256", "expected_io"):
        require(prof[k] == target[k], f"unexpected {k}")
    require(set(prof["spef"]) == set(CORNERS), "wrong chip SPEF corner set")
    require({"timing", "extraction"} <= set(prof["decks"]), "missing timing or extraction deck")
    bindings = chip_signoff.bind_inputs(prof, target["gds_sha256"], evidence)
    files = data["files"]
    require(bindings["sdc"] != sha(files["wrapper_sdc"]["path"]), "wrapper SDC cannot time chip ports")
    require(bindings["powered_netlist"] != sha(files["powered_wrapper"]["path"]), "wrapper netlist supplied")
    deck = read(evidence.add(prof["decks"]["timing"]))
    require(deck["assembly_identity"] == data["identity"] and deck["ports"] == PORTS, "stale assembly or ports")
    require(set(deck["corners"]) == set(CORNERS), "wrong timing deck corner set")
    excluded = {sha(v["spef"]["path"]) for v in data["wrapper_corners"].values()}
    problems = []
    for name in CORNERS:
        try:
            require(bindings["spef"][name] not in excluded, "wrapper SPEF supplied")
            _spef(evidence.add(prof["spef"][name]), TOP)
            row = deck["corners"][name]
            require(row["stdcell_sha256"] == required["corners"][name]["stdcell_sha256"],
                    "standard-cell Liberty differs")
            lib = evidence.add(row["io_liberty"])
            require(evidence.files[lib] == row["io_sha256"], "I/O Liberty differs")
            gpio_model(Path(lib))
        except ERRORS as exc:
            problems.append(f"{name}: {exc}")
    require(not problems, "\n".join(problems))
    result = chip_signoff.external("timing", prof["reports"]["timing"], prof, bindings, evidence)
    for name, row in result["measurement"]["corners"].items():
        if row.get("timed_ports") != PORTS:
            result["failures"].append(f"{name}: timed ports differ")
            result["passed"] = False
    require(all(sha(p) == h for p, h in evidence.files.items()), "evidence changed during audit")
    return result


def run(manifest, out, sta, profile=None):
    data = checked(manifest)
    out.mkdir(parents=True)
    target, deck = templates(data)
    write(out / "profile.example.json", target)
    write(out / "timing-deck.example.json", deck)
    report = {"assembly_identity": data["identity"], "gds_sha256": target["gds_sha256"],
              "top": TOP, "release_qualified": False, "status": "inconclusive",
              "corners": {c: {"status": "unverified"} for c in CORNERS}, "problems": []}
    try:
        diagnostic = report["probe"] = probe(data, out, sta)
        if profile is None:
            report["problems"].append("missing chip profile: database, export, powered netlist, SDC, "
                                      "extraction and timing decks, chip SPEFs and external timing reports")
            if not diagnostic["paths_through_pads"]:
                report["problems"].append(f"no timing path through the GPIO pads, with {BASE} in the PDK's {GPIO}")
        else:
            evidence = Evidence(profile.parent)
            try:
                result = audit(data, profile, evidence)
            finally:
                report["evidence_sha256"] = evidence.files
            report["corners"] = result["measurement"]["corners"]
            report["problems"] = result["failures"]
            report["status"] = "evidence_consistent" if result["passed"] else "failed"
        require(checked(manifest) == data, "assembly changed during timing checks")
    except ERRORS as exc:
        report["status"] = "inconclusive"
        report["problems"].append(str(exc))
    write(out / "timing-audit.json", report)
    print(json.dumps({"status": report["status"], "problems": report["problems"]}))
    return {"evidence_consistent": 0, "failed": 1, "inconclusive": 3}[report["status"]]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path, help="new evidence directory")
    parser.add_argument("--sta", default="sta", help="native OpenSTA executable")
    parser.add_argument("--profile", type=Path, help="independent chip timing evidence profile")
    args = parser.parse_args()
    raise SystemExit(run(args.manifest.resolve(), args.output.resolve(), args.sta,
                         args.profile.resolve() if args.profile else None))
