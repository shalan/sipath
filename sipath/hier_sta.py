"""Qualify hierarchical OpenSTA views and detect annotation loss after each SPEF read."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re

from .fingerprint import file_hash
from .tools import process
from .tools.openroad.tclquote import q


def require(ok, message):
    if not ok:
        raise ValueError(message)


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"duplicate binding {key}")
        obj[key] = value
    return obj


def load(path):
    return json.loads(Path(path).read_text(), object_pairs_hook=_unique)


def _name(value, *, indexed=True):
    """Only decimal bit selects are literal. Never accept ranges or patterns."""
    require(isinstance(value, str) and re.match(r"[A-Za-z0-9_]", value) and ".." not in value
            and (indexed or "[" not in value)
            and all(re.fullmatch(r"[\w.$-](?:[\w.$-]|\[[0-9]+\])*", part) for part in value.split("/")),
            f"unsupported literal object name {value!r}")
    return value


def _lookup(kind, name):
    # Tcl braces prevent substitution. OpenSTA selectors can still expand
    # a bus base or interpret a name as a pattern.
    word = q(_name(name))
    return f"[sipath_one [get_{kind} -quiet {word}] {word}]"


def _spef(path, top):
    """Validate the supported SPEF header without reading a whole extraction into memory."""
    with open(path) as f:
        header = f.read(65536)
    require(re.findall(r'^\*DESIGN\s+"([^"]+)"', header, re.M) == [top], f"{path}: wrong SPEF design for {top}")
    units = {}
    for key, accepted in (("C", {"PF", "FF"}), ("R", {"OHM", "KOHM"}), ("T", {"NS", "PS"})):
        matches = re.findall(rf"^\*{key}_UNIT[ \t]+(\S+)[ \t]+(\S+)", header, re.M)
        require(len(matches) == 1, f"{path}: missing or duplicate {key} unit")
        value, unit = matches[0]
        require(math.isfinite(float(value)) and float(value) > 0 and unit.upper() in accepted,
                f"{path}: unsupported {key} unit")
        units[key] = [float(value), unit.upper()]
    return units


def bind_graph(path, plan, root):
    """If supplied, require the selected signoff netlist, constraints and extraction for every corner."""
    graph = load(path)
    heads = [a for a in graph["attempts"] if a["id"] == graph["head"]]
    require(len(heads) == 1 and heads[0]["status"] == "selected" and heads[0]["operation"] == "signoff",
            "graph head must be one selected signoff attempt")
    attempt = heads[0]
    outputs = attempt["outputs"]
    for key in ("signoff", "verilog"):
        value = outputs[key]
        require(file_hash(value) and file_hash(value) == attempt["artifacts"].get(value),
                f"{key} changed since signoff")
    timing = load(outputs["signoff"])["timing"]
    require((root / plan["netlist"]).resolve() == Path(outputs["verilog"]).resolve(), "wrong parent netlist")
    sdc = timing["sdc"]
    require((root / plan["sdc"]).resolve() == Path(sdc["file"]).resolve() and sdc["digest"]
            and file_hash(sdc["file"]) == sdc["digest"], "wrong or changed SDC")
    require(set(plan["corners"]) == set(timing["expected_corners"]), "corner set differs from signoff")
    for corner, row in plan["corners"].items():
        spef = timing["spef_corners"][corner]
        require((root / row["spef"]).resolve() == Path(spef).resolve() and file_hash(spef)
                and file_hash(spef) == timing["spef_digests"][corner], f"{corner}: wrong or changed parent SPEF")
    return {"attempt": attempt["id"], "report": outputs["signoff"], "digest": file_hash(outputs["signoff"])}


def _missing(text):
    """Partial drivers have indented load lines. Never turn a changed report format into coverage."""
    matches = re.fullmatch(r"Found (\d+) unannotated drivers\.\n(.*?)"
                           r"Found (\d+) partially unannotated drivers\.\n(.*)", text, re.S)
    require(matches, "missing or malformed annotation summary")
    result = set()
    for count, body in ((1, 2), (3, 4)):
        rows = re.findall(r"^ (\S+)$", matches[body], re.M)
        # Annotation reports escape brackets in Verilog instance names.
        # get_full_name reports the literal spelling, e.g. u[3]/d[0]/X.
        pins = {re.sub(r"\\\[([0-9]+)\\\]", r"[\1]", p) for p in rows}
        require(len(rows) == len(pins) == int(matches[count]) and not pins.intersection(result),
                "incomplete driver list")
        require(all(re.fullmatch(r" +\S+.*", line) for line in matches[body].splitlines()), "unexpected annotation row")
        result.update(pins)
    return result


def analyze(log, reads, drivers, instances):
    """Compare named pins, not aggregate counts. Keep each before/after snapshot on failure."""
    sections = re.findall(r"^SIPATH_BEGIN (\d+)\n(.*?)^SIPATH_END$", log, re.M | re.S)
    require([n for n, _ in sections] == [str(i) for i in range(len(reads) + 1)], "incomplete SPEF read sequence")
    require(log.rstrip().endswith("SIPATH_DONE") and not re.search(r"^(?:Error|Warning)[: ]", log, re.M),
            "STA did not finish cleanly, inspect the corner log")
    observed = re.findall(r"^SIPATH_PIN (\S+) (\S+)$", log, re.M)
    require(len(observed) == len(drivers) and dict(observed) == drivers, "driver-to-net bindings differ")
    cells = re.findall(r"^SIPATH_CELL (\S+) (\S+)$", log, re.M)
    require(len(cells) == len(instances) and dict(cells) == instances, "instance-to-master bindings differ")
    baseline = _missing(sections[0][1])
    require(drivers.keys() <= baseline, "missing or previously annotated required driver before parent read")
    required, previous, records, failures = set(), set(), [], []
    for (label, added), (_, body) in zip(reads, sections[1:]):
        required.update(added)
        now = set(drivers) - _missing(body)
        lost = previous - now
        if lost or required != now:
            failures.append(f"{label}: lost {sorted(lost)}, missing {sorted(required - now)}, "
                            f"premature annotation {sorted(now - required)}")
        records.append({"read": label, "before": sorted(drivers[p] for p in previous),
                        "after": sorted(drivers[p] for p in now), "lost": sorted(drivers[p] for p in lost)})
        previous = now
    paths = re.findall(r"^Path Type: (min|max)$.*?^\s*([-+\.0-9eE]+)\s+slack \((MET|VIOLATED)\)", log, re.M | re.S)
    require(len(paths) == 2 and {v[0] for v in paths} == {"min", "max"}, "missing hold or setup boundary path")
    require(re.search(r"^\s*time 1ns\s*$", log, re.M), "expected 1 ns time unit")
    slack = {kind: float(number) for kind, number, _ in paths}
    require(all(math.isfinite(x) for x in slack.values()), "non-finite slack")
    if any(status != "MET" or float(number) < 0 for _, number, status in paths):
        failures.append("boundary timing violation")
    return {"reads": records, "failures": failures, "slack_ns": slack, "drivers": drivers,
            "unmonitored_driver_count": len(baseline - drivers.keys())}


def prepare(plan, corner, root):
    """Build one isolated STA job. Bind each master exactly once and expand its views per instance."""
    files, units, drivers, reads = {}, {}, {}, []
    top = _name(plan["top"], indexed=False)
    instances = plan["instances"]
    require(isinstance(instances, dict) and instances, "no instances")
    masters = {_name(k): _name(v["master"], indexed=False) for k, v in instances.items()}
    for name, row in instances.items():
        require(row["orient"] in ("R0", "R90", "R180", "R270", "MX", "MY", "MXR90", "MYR90")
                and isinstance(row["location"], list) and len(row["location"]) == 2
                and all(type(x) in (int, float) and math.isfinite(x) for x in row["location"])
                and isinstance(row["supplies"], dict) and row["supplies"]
                and all(isinstance(x, str) and x for pair in row["supplies"].items() for x in pair),
                f"{name}: invalid placement or supply metadata")
    views = corner["views"]
    require(set(views) == set(masters.values()) and top not in views, "missing or extra master view")
    libs = corner["libraries"]
    require(isinstance(libs, list) and libs, "missing cell libraries")

    def bind(rel):
        require(isinstance(rel, str) and rel, "missing file name")
        absolute = str((root / rel).resolve(strict=True))
        digest = file_hash(absolute)
        require(digest, f"unreadable input {absolute}")
        files[absolute] = digest
        return absolute

    def layer(label, prefix, view, design):
        spef = bind(view["spef"])
        units[label] = _spef(spef, design)
        require(isinstance(view["drivers"], dict) and view["drivers"], f"{label}: no required drivers")
        group = {prefix + _name(pin): prefix + _name(net) for pin, net in view["drivers"].items()}
        require(not drivers.keys() & group.keys(), f"{label}: duplicate driver")
        drivers.update(group)
        reads.append((label, group))
        return spef

    libraries = [bind(lib) for lib in libs]
    netlists, selected = [], {}
    for master, view in views.items():
        if set(view) == {"liberty"}:
            selected[master] = "liberty"
            libraries.append(bind(view["liberty"]))
        else:
            require(set(view) == {"netlist", "spef", "drivers"}, f"{master}: mixed or incomplete view")
            selected[master] = "netlist+spef"
            netlists.append(bind(view["netlist"]))
    require(len(libraries) == len(set(libraries)), "duplicate Liberty input")
    code = [f"read_liberty {q(path)}" for path in libraries]
    for master, mode in selected.items():
        expected = int(mode == "liberty")
        code += [f"set matches [get_lib_cells -quiet {q('*/' + master)}]",
                 f'if {{[llength $matches] != {expected}}} {{error "missing or ambiguous macro timing view"}}']
    code.extend(f"read_verilog {q(path)}" for path in dict.fromkeys(netlists))
    code += [f"read_verilog {q(bind(plan['netlist']))}", f"link_design {q(top)}",
             f"read_sdc {q(bind(plan['sdc']))}", "report_units"]
    code += ["set monitored [list " + " ".join(q(m) for m in views) + "]",
             "foreach cell [get_cells -hierarchical *] {",
             "  if {[get_property $cell ref_name] in $monitored} {",
             '    puts "SIPATH_CELL [get_full_name $cell] [get_property $cell ref_name]"', "  }", "}"]
    parent = layer("parent", "", {"spef": corner["spef"], "drivers": plan["drivers"]}, top)
    commands = [f"read_spef {q(parent)}"]
    for inst, master in masters.items():
        require(inst != "parent", "reserved instance label")
        if selected[master] == "netlist+spef":
            spef = layer(inst, inst + "/", views[master], master)
            commands.append(f"read_spef -path {q(inst)} {q(spef)}")
    require(len(set(drivers.values())) == len(drivers), "duplicate monitored net")
    code += ["proc sipath_one {objects expected} {",
             "  if {[llength $objects] != 1 || [get_full_name [lindex $objects 0]] ne $expected} {",
             '    error "missing or ambiguous timing object: $expected"', "  }",
             "  return [lindex $objects 0]", "}"]
    for pin in drivers:
        code += [f"set pin {_lookup('pins', pin)}",
                 "set net [get_nets -quiet -of_objects $pin]",
                 'if {[llength $net] != 1} {error "expected one net at [get_full_name $pin]"}',
                 'puts "SIPATH_PIN [get_full_name $pin] [get_full_name $net]"']
    for index, cmd in enumerate([""] + commands):
        code += [cmd, f"puts {{SIPATH_BEGIN {index}}}", "report_parasitic_annotation -report_unannotated",
                 "puts SIPATH_END"]
    path = corner["path"]
    require(isinstance(path["through"], list) and path["through"], "missing boundary pin")
    pins = [_name(pin) for pin in path["through"]]
    require(all(any(p.startswith(i + "/") for i in instances) for p in pins), "path misses macro instance")
    through = " ".join(f"-through {_lookup('pins', p)}" for p in pins)
    code += [f"report_checks -from {_lookup('ports', path['from'])} {through} "
             f"-to {_lookup('ports', path['to'])} -path_delay min_max -digits 6",
             "puts SIPATH_DONE", "exit"]
    evidence = {"files": files, "units": units, "views": selected, "path": path}
    return "\n".join(code) + "\n", evidence, (reads, drivers, masters)


def qualify(profile, output, *, graph=None, sta="sta", timeout=300):
    profile, output = Path(profile).resolve(), Path(output).resolve()
    plan = load(profile)
    require(isinstance(plan, dict) and isinstance(plan["corners"], dict) and plan["corners"], "no corners")
    require(math.isfinite(timeout) and timeout > 0, "invalid timeout")
    report = {"top": plan["top"], "instances": plan["instances"], "corners": {}, "pass": False,
              "profile_digest": file_hash(str(profile)), "scope": "declared drivers and boundary paths"}
    if graph:
        report["signoff"] = bind_graph(graph, plan, profile.parent)
    output.mkdir(parents=True, exist_ok=False)
    for index, (name, corner) in enumerate(plan["corners"].items()):
        row = report["corners"][name] = {"pass": False}
        try:
            script, evidence, args = prepare(plan, corner, profile.parent)
            row.update(evidence)
            tcl = output / f"corner-{index}.tcl"
            tcl.write_text(script)
            row["log"] = str(tcl.with_suffix(".log"))
            result = process.run([sta, "-no_splash", "-no_init", "-exit", str(tcl)], row["log"],
                                 cwd=str(output), timeout=timeout)
            require(not result.timed_out and result.rc == 0, f"STA failed or timed out, see {row['log']}")
            row.update(analyze(result.output, *args))
            require(all(file_hash(p) == digest for p, digest in row["files"].items()), "input changed during STA")
            row["pass"] = not row["failures"]
        except (ValueError, KeyError, TypeError, OSError) as exc:
            row["failures"] = [str(exc)]
    report["pass"] = all(row["pass"] for row in report["corners"].values())
    if file_hash(str(profile)) != report["profile_digest"]:
        report.update({"pass": False, "error": "profile changed during STA"})
    (output / "hierarchy.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile")
    parser.add_argument("output")
    parser.add_argument("--graph", help="bind the run to a selected SiPath signoff attempt")
    parser.add_argument("--sta", default="sta")
    parser.add_argument("--timeout", type=float, default=300)
    try:
        result = qualify(**vars(parser.parse_args(argv)))
    except (ValueError, TypeError, KeyError, OSError) as exc:
        parser.error(str(exc))
    for name, row in result["corners"].items():
        print(name, "passed" if row["pass"] else row["failures"])
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
