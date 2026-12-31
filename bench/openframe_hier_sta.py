"""Measure the active GCD8 GPIO crossings with frame and wrapper SPEF. Diagnostic only."""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import re
import shutil
import sys

from sipath.chip_signoff import read, require, sha
from sipath.hier_sta import _missing
from sipath.tools import process
from sipath.tools.openroad.tclquote import q

from . import openframe_boundary, openframe_rcx as rcx
from .openframe_timing import BASE, CORNERS, ERRORS, PORTS, TOP, checked, gpio_model, pad_wrapper, write

IO = {"tt": "tt_tt_025C_1v80_3v30", "ss": "ss_ss_100C_1v60_3v00", "ff": "ff_ff_n40C_1v95_5v50"}
MODE = {"SLOW": "slow_sel", "DM[0]": "dm0", "DM[1]": "dm1", "DM[2]": "dm2", "OE_N": "oeb", "INP_DIS": "inp_dis"}


def pad_cases(i):
    return {"SLOW": 0, "DM[0]": int(i < 10), "DM[1]": int(i >= 10), "DM[2]": int(i >= 10),
            "OE_N": int(i < 10), "INP_DIS": int(i >= 10)}


def constraints():
    lines = ["create_clock -name clk -period 20.0 [get_ports {gpio[0]}]",
             "set_clock_uncertainty 0.2 [get_clocks clk]",
             "set_propagated_clock [all_clocks]",
             f"set_input_delay 2.0 -clock clk [get_ports {q(' '.join(PORTS['inputs'][:-1]))}]",
             f"set_output_delay 2.0 -clock clk [get_ports {q(' '.join(PORTS['outputs']))}]"]
    for i in range(15):
        for control, value in pad_cases(i).items():
            pin = rcx.pad_pin(i).split(":")[0] + "/" + control
            lines += [f"set pin [get_pins -quiet {q(pin)}]",
                      f'if {{[llength $pin] != 1 || ![string equal [get_full_name $pin] {q(pin)}]}} '
                      f'{{error "wrong pad mode pin"}}', f"set_case_analysis {value} $pin"]
    return "\n".join(lines) + "\n"


def check_modes(powered, io, pad):
    """Only apply the budget if the checked pad hierarchy and mode wiring match the example."""
    require(re.search(rf"\b{BASE}\s+gpiov2_base\s*\(", pad), "wrong inner pad instance")
    assignments = re.findall(r"\bassign\s+gpio_(\w+)\[(\d+)\]\s*=\s*gpio_loopback_(zero|one)\[(\d+)\]\s*;", powered)
    for i in range(15):
        ref = re.findall(rf"^\s*\S+_gpiov2_pad\s+\\area1_gpio_pad\[{i}\]\s*\((.*?)\);", io, re.M | re.S)
        require(len(ref) == 1, f"missing GPIO instance {i}")
        pins = {k: re.sub(r"\s", "", v) for k, v in re.findall(r"\.(\w+)\s*\(([^()]*)\)", ref[0])}
        require(pins.get("PAD") == f"gpio[{i}]" and pins.get("DM") ==
                "{" + ",".join(f"gpio_dm{bit}[{i}]" for bit in (2, 1, 0)) + "}", f"wrong pad wiring {i}")
        for pin, value in pad_cases(i).items():
            net = MODE[pin]
            if not pin.startswith("DM"):
                require(pins.get(pin) == f"gpio_{net}[{i}]", f"wrong {pin} at pad {i}")
            matches = [(b, j) for n, bit, b, j in assignments if n == net and bit == str(i)]
            require(matches == [("one" if value else "zero", str(i))], f"wrong {net} assignment at pad {i}")


def drivers(spef):
    """Resolve the five output drivers from the actual child SPEF name map."""
    text = rcx.spef_text(spef, rcx.WRAPPER)
    active = {rcx.PORTS[i]: rcx.pad_pin(i).replace(":", "/") for i in range(10)}
    pins = re.findall(r"^\*P (gpio_out\[\d+\]) O\n\*I (\*\d+):(\w+) O\b", text, re.M)
    wanted = {key for port, key, _ in pins if port in rcx.PORTS}
    names = {m[1]: m[2] for m in re.finditer(r"^(\*\d+) (\S+)$", text, re.M) if m[1] in wanted}
    for port, key, pin in pins:
        if port in rcx.PORTS:
            require(port not in active, f"ambiguous output driver for {port}")
            active[port] = f"user_project/{names[key]}/{pin}"
    require(set(active) == set(rcx.PORTS) and len(set(active.values())) == 15, "incomplete crossing drivers")
    return active


def annotation(log, active, joined):
    stages = re.findall(r"^BEGIN_(\d)\n(.*?)^END_\1$", log, re.M | re.S)
    require([k for k, _ in stages] == ["0", "1", "2"], "incomplete SPEF read sequence")
    missing, partial = [], []
    for _, body in stages:
        missing.append(_missing(body))
        section = body.split(" partially unannotated drivers.\n")[1]
        partial.append({re.sub(r"\\([\[\]])", r"\1", pin) for pin in re.findall(r"^ (\S+)$", section, re.M)})
    monitored = set(active.values())
    require(monitored <= missing[0] and not partial[0], "expected unannotated crossing drivers at link")
    expected = set() if joined else monitored
    require(partial[1] == expected and missing[1] == (missing[0] - monitored) | expected,
            "frame read did not cover exactly the active crossings")
    require(not partial[2] and not (missing[2] & monitored) and missing[2] < missing[1]
            and not any(n.startswith("user_project/") for n in missing[2]),
            "lost or incomplete annotation after wrapper read")
    return {"active_drivers": active, "partial_by_stage": [len(p) for p in partial],
            "uncovered_by_stage": [len(m) for m in missing], "remaining_out_of_scope": sorted(missing[2])}


def paths(log, hold_only):
    results = {}
    checks = ("min",) if hold_only else ("min", "max")
    for i in range(1, 15):
        port = f"gpio[{i}]"
        endpoint = "Startpoint" if i < 10 else "Endpoint"
        marker = rcx.pad_pin(i).split(":")[0] + ("/IN " if i < 10 else "/PAD ")
        results[port] = {}
        for kind in checks:
            parts = re.findall(rf"^PATH_{i}_{kind}\n(.*?)^END_PATH$", log, re.M | re.S)
            require(len(parts) == 1, f"missing {kind} report at {port}")
            body = parts[0]
            require(f"{endpoint}: {port} " in body and f"Path Type: {kind}\n" in body
                    and marker in body and rcx.pad_pin(0).replace(":", "/") + " " in body,
                    f"no {kind} path through data and clock pads at {port}")
            values = re.findall(r"^\s*([-\d.eE+]+)\s+slack \((MET|VIOLATED)\)", body, re.M)
            require(len(values) == 1 and math.isfinite(float(values[0][0])), f"invalid {kind} slack at {port}")
            slack, status = values[0]
            require(status == ("VIOLATED" if float(slack) < 0 else "MET"), f"contradictory slack at {port}")
            results[port]["hold_ns" if kind == "min" else "setup_ns"] = float(slack)
    return results


def analyze(data, root, sta, corner, extraction, control=None):
    """Time one corner. ``control`` replaces the wrapper SPEF of the nominal corner: "reimport" by the wrapper extracted
    again from its DEF, "joined" by the extraction that continues its wires to the pads."""
    joined = control == "joined"
    files = data["files"]
    proc, rc = corner.split("_")
    hold_only = proc == "ff"
    views = data["wrapper_corners"][corner]
    wrapper = Path(views["spef"]["path"])
    frame = root / "rcx" / f"frame_{rc}.spef"
    require(sha(frame) == extraction["corners"][rc]["spef_sha256"], f"{rc}: stale frame SPEF")
    work = root / (f"{control}_nom" if control else corner)
    work.mkdir()
    active = drivers(wrapper)
    if control:
        require(corner == "tt_nom", "nominal comparison only")
        name = "joined.spef" if joined else "baseline.spef"
        wrapper = root / "rcx" / name
        require(sha(wrapper) == extraction["comparison_sha256"][name], f"stale {name}")
    if joined:
        rcx.split_joined(wrapper, work)
        frame, wrapper = work / "top.spef", work / "child.spef"
    model = Path(files["model:sky130_fd_io/sky130_ef_io"]["path"])
    io = model.parents[1] / "lib" / f"{BASE}_{IO[proc]}.lib"
    gpio_model(io)
    std = Path(views["liberty"]["path"])
    sdc = root / "diagnostic.sdc"
    sources = [root / "pad.v", *(Path(files[k]["path"]) for k in ("powered_wrapper", "frame_io", "frame_top"))]
    inputs = {str(p): sha(p) for p in (std, io, sdc, frame, wrapper, *sources)}
    lines = [f"read_liberty {q(p)}" for p in (std, io)]
    lines.extend(f"read_verilog {q(p)}" for p in sources)
    lines.extend([f"link_design {TOP}", "report_units",
                  f'if {{[llength [get_lib_cells -quiet */{BASE}]] != 1}} {{error "missing pad"}}',
                  "puts BEGIN_CHECKS", f"read_sdc {q(sdc)}",
                  'if {[llength [all_clocks]] != 1} {error "expected one clock"}'])
    for k, cmd in enumerate(("", f"read_spef {q(frame)}", f"read_spef -path user_project {q(wrapper)}")):
        lines.extend([cmd, f"puts BEGIN_{k}", "report_parasitic_annotation -report_unannotated", f"puts END_{k}"])
    for i in range(1, 15):
        side = "from" if i < 10 else "to"
        for kind in (("min",) if hold_only else ("min", "max")):
            lines.extend([f"puts PATH_{i}_{kind}", f"report_checks -{side} [get_ports {{gpio[{i}]}}] "
                          f"-path_delay {kind} -format full_clock_expanded -digits 7", "puts END_PATH"])
    script, log = work / "sta.tcl", work / "sta.log"
    script.write_text("\n".join(lines) + "\nputs SIPATH_DONE\nexit\n")
    result = process.run([sta, "-no_init", "-no_splash", "-exit", script.name], str(log), cwd=str(work), timeout=300)
    text = result.output
    require(result.rc == 0 and not result.timed_out and text.rstrip().endswith("SIPATH_DONE")
            and "BEGIN_CHECKS\n" in text and not re.search(r"^Error[: ]", text, re.M)
            and not re.search(r"^Warning[: ]", text.split("BEGIN_CHECKS\n")[-1], re.M)
            and re.search(r"^\s*time 1ns\s*$", text, re.M), f"incomplete or noisy STA, inspect {work.name}/sta.log")
    require(all(sha(p) == h for p, h in inputs.items()), "inputs changed during timing")
    coverage = annotation(text, active, joined)
    timing = paths(text, hold_only)
    return {"status": "hold_sensitivity_only" if hold_only else "diagnostic", "io_model": io.name,
            "coverage": coverage, "slack_ns": timing, "inputs_sha256": inputs, "log_sha256": sha(log),
            "script_sha256": sha(script), "blackboxes": sorted(set(re.findall(r"module (\S+) not found\.", text))),
            "violations": [f"{port}/{key}" for port, row in timing.items() for key, v in row.items() if v < 0]}


def run(manifest, root, sta, reuse=None, ff_hold_proxy=False, *, margins=()):
    data = checked(manifest)
    graph = read(manifest.parents[2] / "graph.json")
    files = data["files"]
    root.mkdir(parents=True)
    summary = {"top": TOP, "scope": "GCD8 GPIO 0-14 only", "assembly_identity": data["identity"],
               "gds_sha256": sha(files["chip_gds"]["path"]), "release_qualified": False,
               "chip_timing": "inconclusive", "diagnostic_status": "incomplete",
               "corners": {}, "errors": [], "violations": [],
               "limits": ["active route centerlines only, no complete frame coupling",
                          "diagnostic external delays, no board loads, reset and inactive pads excluded",
                          "no characterized FF 3.3 V GPIO model"]}
    try:
        binary = shutil.which(sta)
        require(binary, "need native OpenSTA")
        summary["sta"] = {"binary": binary, "sha256": sha(binary)}
        pad = pad_wrapper(Path(files["model:sky130_fd_io/sky130_ef_io"]["path"]).read_text())
        check_modes(Path(files["powered_wrapper"]["path"]).read_text(), Path(files["frame_io"]["path"]).read_text(), pad)
        (root / "pad.v").write_text(pad + "\n")
        (root / "diagnostic.sdc").write_text(constraints())
        boundary = root / "boundary"
        options = {"margins": margins} if margins else {}
        require(openframe_boundary.run(manifest, boundary, trace=True, **options) == 0,
                "boundary or control failure")
        result = read(boundary / "boundary.json")
        require(result["assembly_identity"] == data["identity"]
                and result["raw_sha256"] == sha(boundary / "clusters.json"), "wrong or stale boundary evidence")
        routes = read(boundary / "clusters.json")["intact"]["routes"]
        extraction = rcx.extract(data, graph, routes, root / "rcx", reuse)
        summary["extraction_sha256"] = sha(root / "rcx" / "extraction.json")
        for name in (*CORNERS, "reimport_nom", "joined_nom"):
            if name.startswith("ff_") and not ff_hold_proxy:
                summary["corners"][name] = {"status": "uncharacterized"}
                continue
            try:
                control = name[:-4] if name in ("reimport_nom", "joined_nom") else None
                row = analyze(data, root, binary, "tt_nom" if control else name, extraction, control)
                write(root / name / "timing.json", row)
                summary["corners"][name] = {k: row[k] for k in ("io_model", "status", "slack_ns", "violations")}
                summary["corners"][name]["report_sha256"] = sha(root / name / "timing.json")
                summary["violations"].extend(f"{name}: {item}" for item in row["violations"])
                print(name, row["status"], len(row["slack_ns"]), "timed ports", flush=True)
            except ERRORS as exc:
                summary["corners"][name] = {"status": "inconclusive", "error": str(exc)}
                summary["errors"].append(f"{name}: {exc}")
            write(root / "summary.json", summary)
        corners = summary["corners"]
        for label, name in (("hier", "tt_nom"), ("reimport", "reimport_nom")):
            if all("slack_ns" in corners.get(k, {}) for k in (name, "joined_nom")):
                other = corners["joined_nom"]["slack_ns"]
                summary[f"{label}_minus_joined_ps"] = {
                    port: {key: round((v - other[port][key]) * 1000, 5) for key, v in slack.items()}
                    for port, slack in corners[name]["slack_ns"].items()}
        require(checked(manifest) == data, "changed assembly during timing")
        require(sha(binary) == summary["sta"]["sha256"], "changed STA executable")
        require(sha(root / "rcx" / "extraction.json") == summary["extraction_sha256"], "changed extraction")
        if not summary["errors"]:
            summary["diagnostic_status"] = "violations" if summary["violations"] else "complete"
    except ERRORS + (RuntimeError,) as exc:
        summary["errors"].append(str(exc))
    write(root / "summary.json", summary)
    for message in summary["errors"] + summary["violations"]:
        print(message, file=sys.stderr)
    print("Diagnostics", summary["diagnostic_status"], "– chip timing inconclusive. See", root / "summary.json")
    return 1 if summary["violations"] else 3


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path, help="new directory")
    parser.add_argument("--sta", default="sta")
    parser.add_argument("--reuse-frame", type=Path, help="verified rcx directory from a previous run")
    parser.add_argument("--ff-hold-proxy", action="store_true",
                        help="measure hold sensitivity with the 5.50 V GPIO model, outside the 3.3 V corners")
    args = parser.parse_args()
    raise SystemExit(run(args.manifest.resolve(), args.output.resolve(), args.sta,
                         args.reuse_frame.resolve() if args.reuse_frame else None, args.ff_hold_proxy))
