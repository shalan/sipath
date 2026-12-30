"""Replay identical SKY130 layout/reference pairs and a damaged control in pinned KLayout."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import platform
import re
import shutil

from sipath import toolchain
from sipath.tools import process

ROOT = Path(__file__).resolve().parents[1] / "sipath" / "pdks" / "sky130"
LIB = "sky130_fd_sc_hd"
DECK = ROOT / "sky130_stdcell.lvs"
WRAPPER = "openframe_project_wrapper"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def damage(text, top):
    """Short a transistor gate to its source, or disconnect a logic input in the wrapper."""
    active = False
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        fields = line.split()
        if not fields:
            continue
        if fields[0].lower() == ".subckt":
            active = fields[1].lower() == top.lower()
        elif fields[0].lower() == ".ends":
            active = False
        elif active:
            if top == WRAPPER:
                if not (fields[0][0].upper() == "X" and len(fields) >= 7 and
                        re.fullmatch(LIB + r"__(?:nand|nor|and|or)\d+_\d+", fields[-1])):
                    continue
                fields[1] = "LVS_PROBE_OPEN"
            elif fields[0][0].upper() == "M" and len(fields) >= 6 and fields[2] != fields[3]:
                fields[2] = fields[3]
            else:
                continue
            lines[i] = " ".join(fields) + "\n"
            return "".join(lines), fields[0]
    raise ValueError(f"{top}: no suitable device for negative control")


def classify(result, report):
    if result.timed_out:
        return "timeout"
    if result.rc or not report.is_file() or not report.stat().st_size:
        return "tool_error"
    good = "Netlists match" in result.output
    bad = "Netlists don't match" in result.output
    if good == bad:
        return "no_verdict"
    return "match" if good else "mismatch"


def invoke(directory, opts, name, command):
    container = process.container_name()
    argv = ["docker", "run", "--rm", "--network", "none", "--name", container,
            "--platform", "linux/" + opts.arch, "-v", f"{directory}:/case", "-w", "/case", opts.image,
            "klayout", "-b", *command]
    return process.run(argv, str(directory / (name + ".log")), container=container, timeout=opts.timeout)


def spice_reference(spice, cell, cdl):
    """Retain individual fingers from the PDK instead of the reduced series chains in CDL."""
    from sipath.lvs_full import SUBCKT, _num, combine_parallel
    candidates = [m for m in SUBCKT.finditer(spice) if m[1] == cell]
    if len(candidates) != 1:
        raise ValueError(f"{cell}: expected one SPICE definition")
    body = candidates[0]
    header = body[0].splitlines()[0]
    if header.lower().split() != cdl.splitlines()[0].lower().split():
        raise ValueError(f"{cell}: CDL and SPICE ports differ")
    devices = []
    for ln in body[2].splitlines():
        if not ln.strip() or ln.lstrip().startswith("*"):
            continue
        fields = ln.split()
        if (len(fields) != 8 or not fields[0].startswith("X") or
                not re.fullmatch(r"sky130_fd_pr__[np]fet_\w+", fields[5]) or
                not fields[6].startswith("w=") or not fields[7].startswith("l=")):
            raise ValueError(f"{cell}: unsupported device {ln}")
        w, length = (_num(f[2:]) for f in fields[6:])
        if not all(math.isfinite(v) and v > 0 for v in (w, length)):
            raise ValueError(f"{cell}: invalid device dimensions")
        devices.append("M" + " ".join(fields[:6]) + f" w={w:.9g} l={length:.9g}")
    if not devices:
        raise ValueError(f"{cell}: missing MOS devices")
    body, _ = combine_parallel("\n".join(devices))
    return "\n".join([header, body, ".ends", ""])


def cell_cases(opts):
    scl = opts.pdk.resolve() / "libs.ref" / LIB
    cdl = (scl / "cdl" / f"{LIB}.cdl").read_text()
    spice = (scl / "spice" / f"{LIB}.spice").read_text() if opts.fingers else None
    cells = (ROOT / f"lvs_exclude_{LIB}.cells").read_text().splitlines()
    cells = [c.split("#")[0].strip() for c in cells if c.split("#")[0].strip()]
    if not cells or any(not re.fullmatch(LIB + r"__\w+", c) for c in cells):
        raise ValueError("empty or invalid exclusion list")
    # Select by name and retain each cell's complete layout hierarchy.
    shutil.copyfile(scl / "gds" / f"{LIB}.gds", opts.out / "library.gds")
    (opts.out / "cells.json").write_text(json.dumps(cells))
    (opts.out / "split.py").write_text(
        'import json, pya\nly = pya.Layout()\nly.read("library.gds")\n'
        'for name in json.load(open("cells.json")):\n'
        '    ly.cell(name).write(name + ".gds")\n')
    result = invoke(opts.out, opts, "split", ["-r", "split.py"])
    if result.rc or result.timed_out:
        raise RuntimeError("GDS selection failed, see split.log")
    for cell in cells:
        matches = re.findall(r"(?ims)^\.subckt\s+" + re.escape(cell) + r"\s+.*?^\.ends\b[^\n]*", cdl)
        if len(matches) != 1:
            raise ValueError(f"{cell}: expected one CDL definition, found {len(matches)}")
        ref = matches[0] + "\n"
        yield cell, opts.out / (cell + ".gds"), spice_reference(spice, cell, ref) if opts.fingers else ref


def compare(opts, top, gds, text):
    dest = opts.out / top
    dest.mkdir()
    shutil.copyfile(gds, dest / "input.gds")
    shutil.copyfile(DECK, dest / DECK.name)
    input_cdl = hashlib.sha256(text.encode()).hexdigest()
    removed = 0
    if opts.compact:
        from sipath.lvs_fill import compact
        text, removed = compact(text, [LIB + "__fill_1", LIB + "__fill_2"])
    damaged, device = damage(text, top)
    row = dict(top=top, source_cdl_sha256=input_cdl, empty_fill_calls=removed, gds=digest(dest / "input.gds"), changed_instance=device)
    for tag, ref in (("intact", text), ("damaged", damaged)):
        cdl = dest / (tag + ".cdl")
        cdl.write_text(ref)
        report = dest / (tag + ".lvsdb")
        r = invoke(dest, opts, tag, ["-rd", "in_gds=input.gds", "-rd", "cdl_file=" + cdl.name,
                                     "-rd", "report_file=" + report.name, "-rd", f"threads={opts.threads}",
                                     "-rd", "target_netlist=" + tag + ".cir", "-r", DECK.name])
        row[tag] = dict(status=classify(r, report), reference=digest(cdl), exit=r.rc,
                        seconds=r.seconds, log=f"{top}/{tag}.log",
                        report_sha256=digest(report) if report.is_file() else None)
        print(top, tag, row[tag]["status"], r.seconds, flush=True)
    row["qualified"] = row["intact"]["status"] == "match" and row["damaged"]["status"] == "mismatch"
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--wrapper", type=Path, help="OpenFrame signoff attempt with wrapper .gds and .cdl")
    group.add_argument("--pdk", type=Path, help="sky130A directory for the excluded-cell matrix")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--arch", choices=("amd64", "arm64"), required=True)
    parser.add_argument("--compact", action="store_true", help="simplify proven device-free HD fill calls")
    parser.add_argument("--fingers", action="store_true", help="use the PDK cell SPICE topology")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per invocation")
    opts = parser.parse_args()
    if opts.compact and not opts.wrapper:
        parser.error("--compact requires --wrapper")
    if opts.fingers and not opts.pdk:
        parser.error("--fingers requires --pdk")
    if min(opts.threads, opts.timeout) < 1:
        parser.error("threads and timeout must be positive")
    opts.out = opts.out.resolve()
    opts.out.mkdir(parents=True, exist_ok=False)
    opts.image = toolchain.lock()["images"]["sipath"]["qualified"][opts.arch]["image"]
    results = dict(engine="KLayout", reference="spice" if opts.fingers else "cdl", image=opts.image, host_arch=platform.machine(), arch=opts.arch,
                   deck_sha256=digest(DECK), threads=opts.threads, timeout_s=opts.timeout, cases=[], complete=False)
    out = opts.out / "results.json"
    if opts.wrapper:
        cases = [(WRAPPER, opts.wrapper / (WRAPPER + ".gds"), (opts.wrapper / (WRAPPER + ".cdl")).read_text())]
    else:
        cases = cell_cases(opts)
    for case in cases:
        results["cases"].append(compare(opts, *case))
        out.write_text(json.dumps(results, indent=2) + "\n")
    results["complete"] = True
    out.write_text(json.dumps(results, indent=2) + "\n")
    return 0 if results["cases"] and all(row["qualified"] for row in results["cases"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
