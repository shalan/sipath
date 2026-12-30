"""What an SDC constrains at each stage, and what it silently does not (#738).

OpenSTA drops a path exception whose objects are gone, and times a register without a clock not at all; both are
warnings in a long log. ``finish`` records the clocks, ports, endpoints and SDC commands of one stage, compares them
with the first record of the run (the synthesized netlist's) and applies the design's ``constraint_coverage``
policy. Without a policy it only records and warns.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re

from .design import COVERAGE_CATEGORIES

SCHEMA = 1  # of <stage>_coverage.json
log = logging.getLogger("sipath")
_OBJECT_OPTIONS = {f"-{edge}{end}" for edge in ("", "rise_", "fall_") for end in ("from", "to", "through")} | {
    "-group", "-source", "-master_clock", "-clock"}


class CoverageError(RuntimeError):
    """The design's constraint_coverage policy requires what this stage does not have."""


# ------------------------------------------------------------------ in the tool
_RECORD = r"""
set __cv [open @COVERAGE@ w]
if {[catch {
  foreach __c $::flow_sdc_log { puts $__cv "COMMAND $__c" }
  puts $__cv "PARASITICS [expr {[info exists ::flow_spef_loaded] ? {rcx} :
    [info exists ::flow_grt_parasitics] ? {global_routing} : {placement}}]"
  puts $__cv "SLACK [sta::worst_slack -max] [sta::worst_slack -min]"
  puts $__cv "ENDPOINTS [sta::endpoint_count]"
  puts $__cv "REGISTERS [llength [all_registers -cells]]"
  foreach __ck [all_clocks] {
    puts $__cv "CLOCKED [list [get_name $__ck] [llength [all_registers -clock_pins -clock $__ck]]]"
  }
  sta::redirect_file_begin @CHECK@
  set __rc [catch {check_setup -verbose -no_input_delay -no_output_delay -unconstrained_endpoints -no_clock \
    -multiple_clock -generated_clocks} __err]
  sta::redirect_file_end
  if {$__rc} { error $__err }
} __err]} { puts $__cv "FAILED [string map {\n { }} $__err]" }
close $__cv
"""


def _files(applied: str) -> tuple[str, str]:
    base = os.path.splitext(applied)[0]
    return base + ".coverage", base + "_check_setup.rpt"


def record_tcl(applied: str) -> str:
    """Tcl that writes what ``parse`` reads, next to ``applied``. It follows ``constraints.read_tcl``'s evaluation
    in the same session, and the SDC was read with ``tcl.read_sdc``. Its own failure is recorded."""
    from .tools.openroad.tcl import q
    coverage, check = _files(applied)
    return f"file delete {q(coverage)} {q(check)}\n" + _RECORD.replace("@COVERAGE@", q(coverage)).replace(
        "@CHECK@", q(check))


# ------------------------------------------------------------------ one stage's record
def _sections(text: str) -> dict[str, list[str]]:
    """``check_setup -verbose``: the objects under each of its warnings."""
    kinds = {"missing set_input_delay": "inputs", "missing set_output_delay": "outputs", "unclocked": "unclocked",
             "unconstrained endpoint": "endpoints", "multiple clocks": "several_clocks", "generated clock": "generated"}
    out: dict[str, list[str]] = {k: [] for k in kinds.values()}
    kind = None
    for line in text.splitlines():
        if line.startswith("Warning:"):
            kind = next((v for k, v in kinds.items() if k in line), None)
        elif kind and re.match(r"  \S", line):
            out[kind].append(line.strip().replace("\\", ""))
    return out


def _lines(sdc: str) -> tuple[str, list[int]]:
    """An SDC with its white space and continuations collapsed, and the line each character came from."""
    text, at = [], []
    try:
        with open(sdc, errors="replace") as f:
            for n, line in enumerate(f, 1):
                piece = " ".join(line.rstrip().removesuffix("\\").split()) + " "
                text.append(piece)
                at += [n] * len(piece)
    except OSError:
        pass
    return "".join(text), at


def _commands(entries: list[str], sdc: str, read: str) -> tuple[list[dict], list[str]]:
    """(every SDC command with what it matched, the missing objects that belong to none). ``read``: the tool's
    output while it read the SDC, where markers separate the commands."""
    from .tools.openroad.tcl import SDC_COMMANDS, tcl_words
    kind_of = {c: kind for kind, names in SDC_COMMANDS.items() for c in names}
    text, at = _lines(sdc)
    commands: list[dict] = []
    for entry in entries:
        name, written, *lists = tcl_words(entry)
        objects: dict = {}
        for item in lists:
            option, count, names = tcl_words(item)
            key = option if option in _OBJECT_OPTIONS else "objects"
            got = objects.setdefault(key, {"count": 0, "names": []})
            empty = got.get("empty", False) or int(count) == 0
            got.update(count=got["count"] + int(count), names=got["names"] + [
                n.replace("\\", "") for n in tcl_words(names)])
            if empty:
                got["empty"] = True
        commands.append({"command": name, "kind": kind_of.get(name, "other"), "text": " ".join(written.split()),
                         "line": None, "objects": objects, "missing": [], "status": "matched"})
    runs: dict[str, list[dict]] = {}
    for c in commands:
        runs.setdefault(c["text"], []).append(c)
    for written, same in runs.items():
        found = [at[m.start()] for m in re.finditer(re.escape(written), text)] if written else []
        for i, c in enumerate(same):  # one place run several times is a loop
            c["line"] = found[0] if len(found) == 1 else found[i] if len(found) == len(same) else None
    loose: list[str] = []
    pending: list[str] = []
    inside = None
    for line in read.splitlines():
        if m := re.match(r"SIPATH_SDC_(ENTER|LEAVE) (\d+)", line):
            inside = commands[int(m[2]) - 1] if m[1] == "ENTER" and int(m[2]) <= len(commands) else None
            if inside:
                # an object looked up earlier, into a variable, is not this command's
                mine = any(o.get("empty") for o in inside["objects"].values()) or "$" in inside["text"]
                for name in pending:
                    (inside["missing"] if mine or name in inside["text"] else loose).append(name)
                pending = []
        elif line.startswith("[WARNING STA-"):
            name = re.search(r"'([^']*)' not found", line)
            if name:
                (inside["missing"] if inside else pending).append(name[1].replace("\\", ""))
            elif inside and "no valid objects" in line:
                inside["status"] = "unmatched"
    for c in commands:
        c["missing"] = list(dict.fromkeys(c["missing"]))
        if any(o.pop("empty", False) for o in c["objects"].values()):
            c["status"] = "unmatched"
        elif c["missing"] and c["status"] == "matched":
            c["status"] = "partial"
    return commands, list(dict.fromkeys(loose + pending))


def _io_delays(applied: str) -> tuple[dict, dict]:
    """From write_sdc's text: ({"inputs"/"outputs": {port: [{clock, edge, min, max}]}}, {"inputs"/"outputs": ports
    whose every path the SDC itself excludes or bounds: an exception from or to the port alone, or a constant})."""
    from .constraints import _NUMBER, _names
    from .sdc import _split_tcl, clock_commands
    delays: dict = {"inputs": {}, "outputs": {}}
    stated: dict = {"inputs": set(), "outputs": set()}
    for line in clock_commands(applied):
        words = _split_tcl(line, words=True)
        head, args = words[0], words[1:]
        if head in ("set_input_delay", "set_output_delay"):
            value = next((float(w) for w in args if _NUMBER.fullmatch(w)), None)
            clock = next(iter(_names(args[args.index("-clock") + 1])), None) if "-clock" in args else None
            edge = "fall" if "-clock_fall" in args else "rise"
            sides = [s for s in ("min", "max") if f"-{s}" in args] or ["min", "max"]
            for port in _names(args[-1]) if value is not None else ():
                rows = delays["inputs" if head == "set_input_delay" else "outputs"].setdefault(port, [])
                row = next((r for r in rows if (r["clock"], r["edge"]) == (clock, edge)), None)
                if row is None:
                    rows.append(row := {"clock": clock, "edge": edge, "min": None, "max": None})
                for side in sides:  # -rise and -fall apart: the extremes
                    pick = min if side == "min" else max
                    row[side] = value if row[side] is None else pick(row[side], value)
        elif head in ("set_false_path", "set_max_delay") and not {"-setup", "-hold"} & set(args):
            ends = [(w, args[i + 1]) for i, w in enumerate(args[:-1]) if w in _OBJECT_OPTIONS]
            side = {"-from": "inputs", "-to": "outputs"}.get(ends[0][0]) if len(ends) == 1 else None
            if side and "get_ports" in ends[0][1]:
                stated[side].update(_names(ends[0][1]))
        elif head == "set_case_analysis" and "get_ports" in args[-1]:
            stated["inputs"].update(_names(args[-1]))
    return delays, stated


def _slack(word: str) -> float | None:
    value = float(word)
    return round(value, 4) if math.isfinite(value) and abs(value) < 1e29 else None


def parse(read: str, applied: str, sdc: str, evaluated: dict) -> dict:
    """One stage's record: ``evaluated`` (``constraints.parse``: clocks and relations) with the ports, registers,
    endpoints and commands ``record_tcl`` wrote. ``read``: the tool's output while it read the SDC."""
    from .fingerprint import file_hash
    from .tools.openroad.tcl import tcl_words
    coverage, check = _files(applied)
    rec: dict = {"schema": SCHEMA, "sdc": {"file": sdc, "digest": file_hash(sdc)}, "applied": applied,
                 "check_setup": check}
    if evaluated.get("error"):
        return {**rec, "error": evaluated["error"]}
    try:
        with open(coverage, errors="replace") as f:
            lines = f.read().splitlines()
        with open(applied, errors="replace") as f:
            delays, stated = _io_delays(f.read())
        with open(check, errors="replace") as f:
            found = _sections(f.read())
    except OSError as e:
        lines, delays, stated, found = [f"FAILED {e}"], {}, {}, {}
    value: dict[str, list[str]] = {}
    for line in lines:
        key, _, rest = line.partition(" ")
        value.setdefault(key, []).append(rest)
    if "FAILED" in value or not {"PARASITICS", "SLACK", "ENDPOINTS", "REGISTERS"} <= set(value):
        return {**rec, "error": (value.get("FAILED") or ["OpenSTA wrote no coverage"])[0]}
    clocked = dict(tcl_words(c) for c in value.get("CLOCKED", []))
    commands, loose = _commands(value.get("COMMAND", []), sdc, read)
    setup, hold = (_slack(w) for w in value["SLACK"][0].split())
    b = evaluated["boundary"]
    ports = {}
    for side in ("inputs", "outputs"):
        missing = found[side]
        ports[side] = {"total": b[side], "missing": [p for p in missing if p not in stated[side]],
                       "by_exception": [p for p in missing if p in stated[side]], "delays": delays[side]}
    rec.update(
        timing={"kind": "estimate", "parasitics": value["PARASITICS"][0], "setup_wns_ns": setup, "hold_wns_ns": hold},
        clocks=[{**c, "registers": int(clocked.get(c["name"], 0))} for c in evaluated["clocks"]],
        relations=evaluated["relations"], unresolved=evaluated["unresolved"], **ports,
        registers={"total": int(value["REGISTERS"][0]), "unclocked": found["unclocked"],
                   "several_clocks": found["several_clocks"]},
        endpoints={"total": int(value["ENDPOINTS"][0]), "unconstrained": [
            e for e in found["endpoints"] if "/" in e]},  # a port's are under outputs
        commands=commands, unmatched_objects=loose)
    rec["timing"]["kind"] = "extracted" if rec["timing"]["parasitics"] == "rcx" else "estimate"
    return rec


# ------------------------------------------------------------------ what is wrong with it
def _where(c: dict) -> str:
    return (f"line {c['line']}: " if c["line"] else "") + c["text"][:160]


def _delay_problems(rec: dict) -> list[dict]:
    period = {c["name"]: c["period_ns"] for c in rec["clocks"]}
    out = []
    for side in ("inputs", "outputs"):
        for port, rows in rec[side]["delays"].items():
            for r in rows:
                lo, hi, clock = r["min"], r["max"], r["clock"]
                what = None
                if clock is None:
                    what = "names no clock"
                elif lo is None or hi is None:
                    what = (f"has a -{'max' if lo is None else 'min'} but no -{'min' if lo is None else 'max'} delay "
                            f"for {clock}: {'hold' if lo is None else 'setup'} is not checked there")
                elif lo > hi:
                    what = f"has a -min delay of {lo:g} ns above its -max of {hi:g} ns for {clock}"
                elif period.get(clock) and hi >= period[clock]:
                    what = f"has a delay of {hi:g} ns, all of {clock}'s period of {period[clock]:g} ns"
                if what:
                    out.append({"name": port, "what": f"{port} {what}"})
    return out


def findings(rec: dict, changes: list[dict] = ()) -> dict[str, list[dict]]:
    """``{category: [{name, what}]}``: everything a policy can require or exclude."""
    unmatched = [{"name": name, "what": f"{name} not found ({_where(c)})"}
                 for c in rec["commands"] for name in c["missing"]]
    unmatched += [{"name": c["text"], "what": "matched nothing for " + ", ".join(
        k for k, o in c["objects"].items() if not o["count"] or k == "-group") + f" ({_where(c)})"}
        for c in rec["commands"] if c["status"] == "unmatched" and not c["missing"]]
    return {
        "clocks": [{"name": m[1] if (m := re.match(r"generated clock ([^:]+):", u)) else u, "what": u}
                   for u in rec["unresolved"]] +
                  [{"name": p, "what": f"{p} has no clock"} for p in rec["registers"]["unclocked"]],
        "inputs": [{"name": p, "what": f"{p} has no input delay"} for p in rec["inputs"]["missing"]],
        "outputs": [{"name": p, "what": f"{p} has no output delay"} for p in rec["outputs"]["missing"]],
        "io_delays": _delay_problems(rec),
        "endpoints": [{"name": e, "what": f"{e} is unconstrained"} for e in rec["endpoints"]["unconstrained"]],
        "unmatched": unmatched + [{"name": n, "what": f"{n} not found"} for n in rec["unmatched_objects"]],
        "changes": list(changes),
    }


def _renamed(name: str, names: dict) -> str:
    """``name`` after the renames ``{instance before: after}``; a pin follows its instance."""
    if name in names:
        return names[name]
    inst, sep, pin = name.rpartition("/")
    return names[inst] + sep + pin if sep and inst in names else name


def _same(a, b) -> bool:
    if isinstance(a, float) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-6)
    return a == b


def compare(before: dict, after: dict, names: dict | None = None) -> list[dict]:
    """What ``after`` constrains differently from ``before``, an earlier record of the same design. ``names``:
    instances renamed in between. More or fewer endpoints alone are no difference: repair and clock gating add
    cells. Commands are compared only when both read the same SDC text."""
    names = names or {}
    out: list[dict] = []

    def add(name, what):
        out.append({"name": name, "what": what})
    old, new = ({c["name"]: c for c in r["clocks"]} for r in (before, after))
    for name in sorted(old.keys() | new.keys()):
        if name not in new or name not in old:
            add(name, f"clock {name} {'is gone' if name in old else 'is new'}")
            continue
        for key, label in (("period_ns", "period"), ("waveform_ns", "waveform"), ("virtual", "virtual"),
                           ("master", "master")):
            a, b = old[name].get(key), new[name].get(key)
            if not (all(map(_same, a, b)) and len(a) == len(b) if isinstance(a, list) and isinstance(b, list)
                    else _same(a, b)):
                add(name, f"clock {name}: {label} {a} is now {b}")
    if sorted(map(json.dumps, before["relations"])) != sorted(map(json.dumps, after["relations"])):
        add("clock relations", f"{len(before['relations'])} clock relation(s) before, {len(after['relations'])} now, "
                               "or between other clocks")
    for side, word in (("inputs", "input"), ("outputs", "output")):
        a, b = before[side]["delays"], after[side]["delays"]
        rows = lambda r: sorted((str(x["clock"]), x["edge"], x["min"], x["max"]) for x in r)  # noqa: E731
        for port in sorted(a.keys() | b.keys()):
            if port not in a or port not in b:
                add(port, f"{port} {'lost its' if port in a else 'now has an'} {word} delay")
            elif len(a[port]) != len(b[port]) or not all(
                    _same(x, y) for p, q in zip(rows(a[port]), rows(b[port])) for x, y in zip(p, q)):
                add(port, f"{port} has another {word} delay")
        for port in sorted(set(after[side]["missing"]) - set(before[side]["missing"]) - a.keys()):
            add(port, f"{port} has no {word} delay now")
    for a, b, what in ((before["registers"]["unclocked"], after["registers"]["unclocked"], "lost its clock"),
                       (before["endpoints"]["unconstrained"], after["endpoints"]["unconstrained"],
                        "is no longer constrained")):
        known = {_renamed(n, names) for n in a}
        for name in b:
            if name not in known:
                add(name, f"{name} {what}")
    if before["sdc"]["digest"] == after["sdc"]["digest"]:
        seen: dict[tuple, dict] = {}
        for rec, keep in ((before, True), (after, False)):
            count: dict[str, int] = {}
            for c in rec["commands"]:
                n = count[c["text"]] = count.get(c["text"], 0) + 1
                if keep:
                    seen[c["text"], n] = c
                elif was := seen.get((c["text"], n)):
                    _command_changes(was, c, names, add)
    return out


def _command_changes(was: dict, now: dict, names: dict, add):
    for option, a in was["objects"].items():
        b = now["objects"].get(option, {"count": 0, "names": []})
        whole = len(a["names"]) == a["count"] and len(b["names"]) == b["count"]  # else only the first were kept
        gone = [n for n in sorted(a["names"]) if _renamed(n, names) not in b["names"]] if whole else []
        if gone or a["count"] != b["count"]:
            label = "" if option == "objects" else f"{option} "
            lost = [n if _renamed(n, names) == n else f"{n} (renamed {_renamed(n, names)})" for n in gone[:3]]
            add(gone[0] if gone else now["text"],
                f"{now['command']} {label}matched {a['count']} object(s), now {b['count']}"
                + (f", without {', '.join(lost)}{', ...' if len(gone) > 3 else ''}" if gone else "")
                + f" ({_where(now)})")


# ------------------------------------------------------------------ the policy
def _glob(pattern: str):
    """``*`` and ``?`` only: brackets are part of a bus bit's name."""
    return re.compile(re.escape(pattern).replace(r"\*", ".*").replace(r"\?", "."), re.S)


def judge(found: dict[str, list[dict]], policy: dict | None) -> dict:
    """``{findings (without the excluded), excluded, unused_exclusions, failures}``."""
    policy = policy or {}
    left, excluded, unused = {}, {}, []
    for kind, items in found.items():
        patterns = [(p, _glob(p)) for p in (policy.get("exclude") or {}).get(kind, [])]
        hit = {p for p, g in patterns for i in items if g.fullmatch(i["name"])}
        unused += [f"{kind}: {p}" for p, _ in patterns if p not in hit]
        excluded[kind] = [i for i in items if any(g.fullmatch(i["name"]) for _, g in patterns)]
        left[kind] = [i for i in items if i not in excluded[kind]]
    failures = [f"{kind}: {len(left[kind])} ({COVERAGE_CATEGORIES[kind]}), e.g. {'; '.join(i['what'] for i in left[kind][:3])}"
                for kind in policy.get("require") or [] if left[kind]]
    return {"findings": left, "excluded": excluded, "unused_exclusions": unused, "failures": failures}


# ------------------------------------------------------------------ in a run
def _reference(ctx) -> tuple[dict | None, dict, str | None]:
    """(the run's first record, the instances renamed since, why it cannot be read): that of the synthesized
    netlist, or of the first stage of a design that starts from a netlist. A step that renames instances says so in
    ``outputs["name_map"]``: ``{before: after}``, or a JSON file with it."""
    first, maps = None, []
    a = ctx
    while a is not None:
        out = getattr(a, "outputs", None) or {}
        found = out.get("constraint_coverage")
        if a is not ctx and found and not found.get("error"):  # a stage that recorded nothing is no reference
            first, since = found, len(maps)
        if out.get("name_map"):
            maps.append(out["name_map"])
        a = getattr(a, "parent", None)
    if first is None:
        return None, {}, None
    try:
        names: dict = {}
        for m in reversed(maps[:since]):
            if isinstance(m, str):
                with open(m) as f:
                    m = json.load(f)
            names = {k: _renamed(v, m) for k, v in names.items()} | {k: v for k, v in m.items() if k not in names}
        with open(first["file"]) as f:
            return json.load(f), names, None
    except (OSError, ValueError, KeyError) as e:
        return None, {}, f"the {first.get('stage')} record cannot be read: {e}"


def finish(ctx, stage: str, rec: dict, path: str, reference: dict | None = None, fail: bool = True) -> dict:
    """Compare ``rec`` with the run's first record (or ``reference``), judge it by the design's policy and write it to
    ``path`` (JSON) and next to it as text. Raises CoverageError when the policy requires what is missing
    (``fail``), also when there is no record to judge."""
    policy = getattr(ctx.design, "constraint_coverage", None) or {}
    problem, names, before = None, {}, reference
    if before is None:
        before, names, problem = _reference(ctx)
    rec = {"schema": rec["schema"], "stage": stage, **rec}
    if rec.get("error") or problem:
        rec["error"] = rec.get("error") or problem
        failures = [f"no coverage to judge: {rec['error']}"] if policy.get("require") else []
        result = {"findings": {}, "excluded": {}, "unused_exclusions": [], "failures": failures}
        log.warning("%s: constraint coverage not recorded: %s", stage, rec["error"])
    else:
        named = set(getattr(ctx.design, "analog_nets", None) or ())
        for side in ("inputs", "outputs"):  # without a database (synthesis) the design's own list has to do
            if "not_digital" not in rec[side]:
                rec[side]["not_digital"] = [p for p in rec[side]["missing"] if named & {p, p.split("[")[0]}]
                rec[side]["missing"] = [p for p in rec[side]["missing"] if p not in rec[side]["not_digital"]]
        same = before is not None and before["sdc"]["digest"] == rec["sdc"]["digest"]
        rec["reference"] = {"stage": before["stage"], "same_sdc": same} if before else None
        result = judge(findings(rec, compare(before, rec, names) if before else ()), policy)
    rec.update(policy=policy, **result)
    report = os.path.splitext(path)[0] + ".rpt"
    with open(path, "w") as f:
        json.dump(rec, f, indent=1)
    with open(report, "w") as f:
        f.write(render(rec))
    summary = {"schema": SCHEMA, "stage": stage, "file": path, "report": report, "timing": rec.get("timing"),
               "findings": {k: len(v) for k, v in result["findings"].items() if v}, "failures": result["failures"]}
    if rec.get("error"):
        summary["error"] = rec["error"]
    ctx.outputs["constraint_coverage"] = summary
    known = {i["what"] for v in (before or {}).get("findings", {}).values() for i in v}
    for kind in ("unmatched", "io_delays", "clocks", "changes"):  # unconstrained ports and pins are in the report
        if fresh := [i["what"] for i in result["findings"].get(kind, []) if i["what"] not in known]:
            log.warning("%s: constraint coverage, %s: %d, e.g. %s", stage, kind, len(fresh), "; ".join(fresh[:2]))
    if result["unused_exclusions"] and before is None:
        log.warning("%s: constraint_coverage excludes what does not occur: %s", stage, result["unused_exclusions"][:5])
    if result["failures"]:
        message = f"{stage}: constraint_coverage: {'; also '.join(result['failures'])} (report {report})"
        if fail:
            raise CoverageError(message)
        log.warning("%s", message)
    return rec


def live(ctx, stage: str, session, sdc: str, base: str, parasitics: str | None = None, fail: bool = True) -> dict:
    """Record the design in ``session`` (its SDC read by ``tcl.read_sdc``) in ``<base>_coverage.json``.
    ``parasitics``: those the session was given, if it does not know (rcx: extracted)."""
    from . import constraints
    from .tools.openroad.session import SessionDied
    applied = base + "_applied.sdc"
    read = getattr(session, "sdc_output", "")
    try:
        session.run(constraints.evaluate_tcl(applied) + "\n" + record_tcl(applied))
        rec = parse(read, applied, sdc, constraints.parse(read, applied, 1.0))
        if not rec.get("error"):
            if parasitics:
                rec["timing"].update(parasitics=parasitics, kind="extracted" if parasitics == "rcx" else "estimate")
            _not_digital(session, ctx.design, rec)
    except SessionDied:
        raise
    except Exception as e:  # noqa: BLE001 - a record that failed must not fail a stage without a policy
        rec = {"schema": SCHEMA, "sdc": {"file": sdc}, "error": constraints.failure(e)}
    return finish(ctx, stage, rec, base + "_coverage.json", fail=fail)


def _not_digital(session, d, rec: dict):
    """Take the analog ports, and the ports that only join pads, out of the missing ones: untimed on purpose, as
    signoff's own unconstrained check has it."""
    from .signoff import _analog_ports, _net_kinds
    analog = _analog_ports(session, d)
    ports = [p for side in ("inputs", "outputs") for p in rec[side]["missing"] if p not in analog]
    pads = {e for e, (_, io_only) in _net_kinds(session, ports, {}).items() if io_only} if ports else set()
    for side in ("inputs", "outputs"):
        rec[side]["not_digital"] = [p for p in rec[side]["missing"] if p in analog or p in pads]
        rec[side]["missing"] = [p for p in rec[side]["missing"] if p not in analog and p not in pads]


def render(rec: dict) -> str:
    """The record as text."""
    out = [f"Constraint coverage: {rec['stage']}", f"SDC: {rec['sdc']['file']}"]
    if rec.get("error"):
        return "\n".join([*out, f"Not recorded: {rec['error']}", ""])
    t = rec["timing"]
    slack = lambda v: "none" if v is None else f"{v:+.3f} ns"  # noqa: E731
    out += [f"Timing: {t['kind']} ({t['parasitics']}), worst setup {slack(t['setup_wns_ns'])}, worst hold "
            f"{slack(t['hold_wns_ns'])}", ""]
    for c in rec["clocks"]:
        period = "no period" if c["period_ns"] is None else f"{c['period_ns']:g} ns"
        out.append(f"clock {c['name']}: {period}, {c['registers']} registers"
                   + (f", generated from {c.get('master') or '?'}" if c["generated"] else "")
                   + (", virtual" if c["virtual"] else ""))
    for side in ("inputs", "outputs"):
        s = rec[side]
        out.append(f"{side}: {s['total']}, with a delay {len(s['delays'])}, without {len(s['missing'])}"
                   + (f", excepted by the SDC {len(s['by_exception'])}" if s["by_exception"] else "")
                   + (f", analog or pad {len(s['not_digital'])}" if s.get("not_digital") else ""))
    r, e = rec["registers"], rec["endpoints"]
    out.append(f"registers: {r['total']}, without a clock {len(r['unclocked'])}, with several "
               f"{len(r['several_clocks'])}")
    out.append(f"endpoints: {e['total']}, unconstrained pins {len(e['unconstrained'])}")
    states = [c["status"] for c in rec["commands"]]
    out.append(f"SDC commands: {len(states)}, matched {states.count('matched')}, in part {states.count('partial')}, "
               f"not {states.count('unmatched')}")
    ref = rec.get("reference")
    out.append("compared with: " + (f"{ref['stage']}" + ("" if ref["same_sdc"] else " (another SDC file: its commands "
                                                         "are not compared)") if ref else "nothing, the first record"))
    for kind, items in rec["findings"].items():
        if items or rec["excluded"].get(kind):
            required = " (required)" if kind in (rec["policy"].get("require") or []) else ""
            out += ["", f"{kind}: {len(items)}{required}, {COVERAGE_CATEGORIES[kind]}"
                        + (f"; {len(rec['excluded'][kind])} excluded" if rec["excluded"].get(kind) else "")]
            out += [f"  {i['what']}" for i in items]
    if rec["unused_exclusions"]:
        out += ["", "exclusions that match nothing: " + ", ".join(rec["unused_exclusions"])]
    return "\n".join([*out, ""])
