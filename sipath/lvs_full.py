"""Full-device LVS (P0.4): the PDK-maintained KLayout LVS deck (``signoff.lvs_full_deck``)
beside SiPath's standard-cell deck. It extracts every device class the PDK has
(low- and high-voltage MOS, MIM caps, poly and diffusion resistors, diodes,
varactors), so analog and IO layouts can be checked against their schematics,
not only standard-cell logic.

    python3 -m sipath lvs <gds> <top> <schematic.spice> [more.spice ...] --pdk <pdk> [--out dir]
                          [--lib cells.spice ...] [--si-input] [--opt switch=value ...]

checks a layout (e.g. a hard macro) against its schematic. In signoff the
``lvs_full`` check (opt-in) runs the same deck on the design's GDS against the
reference netlist of the standard-cell LVS.

The schematic is prepared first: device names the deck spells differently are
mapped (PDK ``signoff.lvs_full_aliases``, e.g. a schematic editor's MIM-cap
name -> the deck's), bare CDL device models get the PDK's ``device_prefix``,
and empty (black-box) subcircuits are replaced by the definition a ``--lib``
file gives.

In deep mode KLayout can put devices of a cell into the circuit above it (ten of
the 32 of one flip-flop, for example), and the cell then fails on its own although
the netlists hold the same devices. After such a mismatch the deck runs once more
with these cells renamed in the schematic: a cell only one side has is expanded
into its parent, so every device and net is still compared (``expanded_cells``).
"""
from __future__ import annotations

import math
import os
import re
import time

# switches as open_pdks' run_lvs.py passes them by default
DECK_DEFAULTS = {"run_mode": "deep", "spice_net_names": "true", "spice_comments": "false", "scale": "false",
                 "verbose": "false", "schematic_simplify": "false", "net_only": "false", "top_lvl_pins": "false",
                 "combine": "false", "purge": "false", "purge_nets": "false"}

SUBCKT = re.compile(r"^[ \t]*\.subckt[ \t]+(\S+)[^\n]*\n(.*?)^[ \t]*\.ends\b[^\n]*\n?", re.S | re.M | re.I)


def _joined(text: str) -> str:
    """SPICE continuation lines ('+') joined to their line."""
    return re.sub(r"[ \t]*\n[ \t]*\+[ \t]*", " ", text)


UNITS = {"": 1.0, "u": 1e-6, "n": 1e-9, "p": 1e-12, "m": 1e-3, "k": 1e3, "f": 1e-15}
MOS = re.compile(r"^([XM]\S*)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S*(?:[np]fet)\S*)((?:\s+\S+=\S+)*)\s*$", re.I)


def _num(v: str) -> float:
    """A SPICE value in the deck's convention: bare numbers are um, 'u' scales
    (1.5e+06u -> 1.5), as the PDK's cell SPICE and schematic editors write them."""
    m = re.fullmatch(r"([-+0-9.eE]+)([a-zA-Z]?)", v)
    return float(m.group(1)) * UNITS.get(m.group(2).lower(), float("nan")) if m else float("nan")


def combine_parallel(body: str, *, suffix: str = "", si_input: bool = False) -> tuple[str, int]:
    """Parallel MOS devices of one subcircuit (same model, gate, bulk, source/drain
    pair and length) merged into one whose width is the sum (``m`` counted),
    as the deck merges them in the extracted netlist. Returns (body, merged)."""
    groups, order, other = {}, [], []
    for ln in body.splitlines():
        m = MOS.match(ln)
        if not m:
            other.append(ln)
            continue
        name, d, g, s, b, model, params = m.groups()
        kv = {k.lower(): v for k, v in re.findall(r"(\w+)\s*=\s*(\S+)", params)}
        if "w" not in kv or "l" not in kv:
            other.append(ln)
            continue
        scale = 1e6 if si_input else 1.0  # compare in microns, with explicit source units
        key = (model.upper(), g, b, frozenset((d, s)), round(_num(kv["l"]) * scale, 6))
        w = _num(kv["w"]) * scale * float(kv.get("m", 1))  # W already includes all nf fingers
        if not math.isfinite(w) or w <= 0 or not math.isfinite(key[-1]) or key[-1] <= 0:
            raise ValueError(f"invalid MOS dimensions for {name}")
        if key not in groups:
            groups[key] = [name, d, g, s, b, model, key[-1], 0.0, 0]
            order.append((len(other), key))
            other.append(None)
        groups[key][7] += w
        groups[key][8] += 1
    merged = sum(v[8] - 1 for v in groups.values())
    out = list(other)
    for pos, key in order:
        name, d, g, s, b, model, l_, w, _ = groups[key]
        out[pos] = f"{name} {d} {g} {s} {b} {model} W={round(w, 6)}{suffix} L={l_}{suffix}"
    return "\n".join(out), merged


def _calls(lines):
    """Line, instance, called master, actual port count. Ignore trailing SPICE parameters."""
    for index, line in enumerate(lines):
        tokens = re.split(r"\s+(?:\$|;|//)", line.strip(), maxsplit=1)[0].split()
        if not tokens or tokens[0][:1].lower() != "x":
            continue
        end = next((i for i, t in enumerate(tokens) if i and ("=" in t or t.lower() == "params:")), len(tokens))
        if end < len(tokens) and tokens[end].startswith("="):
            end -= 1
        if end < 2:
            raise ValueError(f"missing master for {tokens[0]}")
        yield index, tokens[0], tokens[end - 1], end - 2 - ("/" in tokens[:end])


def _ports(definition):
    pins = definition[0].splitlines()[0].split()[2:]
    return [s.casefold() for s in pins[:next((i for i, p in enumerate(pins)
            if "=" in p or p.casefold() == "params:"), len(pins))]]


def _resolve(text, libraries, top, prefix, empty_cells, x_devices):
    """Resolve reachable definitions only, including transitive --lib dependencies."""
    def empty(m):
        return not any(s.strip() and not s.lstrip().startswith(("*", ".")) for s in m[2].splitlines())

    defs, libs, duplicates, ambiguous = {}, {}, set(), set()
    for m in SUBCKT.finditer(text):
        key = m[1].casefold()
        if key in defs:
            duplicates.add(key)
        defs[key] = m
    for library in libraries:
        for m in SUBCKT.finditer(_joined(library)):
            key = m[1].casefold()
            if key not in libs or empty(libs[key]):
                libs[key] = m
            elif not empty(m) and m[0].strip() != libs[key][0].strip():
                ambiguous.add(key)
    # The native deck may require a device card instead of an X instance.
    # Never substitute an actual definition or hide an empty library view.
    cards = {name.casefold(): card for name, card in (x_devices or {}).items()
             if name.casefold() not in defs and name.casefold() not in libs}
    terminals = {"M": 4, "D": 2}
    if not set(cards.values()) <= terminals.keys():
        raise ValueError("lvs_full_x_devices expects MOS (M) or diode (D) cards")
    converted = 0
    allowed = {name.casefold() for name in empty_cells}
    added, replacements, problems, seen = [], [], [], set()
    # A typed PDK device written as X is a primitive, not a missing hierarchical view.
    primitive = re.compile(re.escape(prefix) + r"(?:special_|esd_|rf_)?"
                           r"(?:[np]fet|res|cap|model__cap|diode|photodiode|fuse|npn|pnp|ind|varactor)(?:_\w+)?", re.I)
    stack = [(top, top, None, ())]
    while stack:
        name, path, count, ancestors = stack.pop()
        key = name.casefold()
        defined = defs.get(key)
        if not defined and prefix and primitive.fullmatch(name) and count is not None:
            continue
        # A library can supply a declared device-free filler. Still require
        # the definition and check its interface, even for an empty cell.
        use_lib = (not defined or empty(defined)) and key in libs and (
            not empty(libs[key]) or (not defined and key in allowed))
        body = libs[key] if use_lib else defined
        problem = None
        if key in ancestors:
            problem = "recursive"
        elif key in duplicates or (use_lib and key in ambiguous):
            problem = "duplicate"
        elif not body:
            problem = "missing"
        elif empty(body) and (key not in allowed or count is None):
            problem = "empty"
        elif count is not None and count != len(_ports(body)):
            problem = "port count differs"
        elif use_lib and defined and _ports(defined) != _ports(body):
            problem = "library pin order differs"
        if problem:
            if len(problems) < 32:
                problems.append({"instance": path, "master": name, "problem": problem})
            continue
        if key in seen:
            continue
        seen.add(key)
        lines = body[0].splitlines(keepends=True)
        changed = False
        names = {n.casefold() for n in re.findall(r"^[ \t]*([MD]\S+)", body[2], re.M | re.I)} if cards else set()
        for index, instance, master, pins in _calls(lines):
            card = cards.get(master.casefold())
            child = path + "/" + instance
            if not card:
                stack.append((master, child, pins, ancestors + (key,)))
                continue
            if pins != terminals[card]:
                if len(problems) < 32:
                    problems.append({"instance": child, "master": master, "problem": "port count differs"})
                continue
            # Prefix the whole instance name. Preserve nodes, parameters and units.
            native = (card + instance).casefold()
            if native in names:
                raise ValueError(f"duplicate device name {card + instance} at {child}")
            names.add(native)
            line = lines[index].replace(instance, card + instance, 1)
            # The CDL master separator and SPICE parameter marker belong to X calls.
            line = re.sub(rf"(?<=\s)/\s+(?={re.escape(master)}(?:\s|$))", "", line, count=1)
            lines[index] = re.sub(r"(?i)(?<=\s)params:(?:[ \t]+|(?=\n|$))", "", line, count=1)
            changed = True
            converted += 1
        if use_lib:
            added.append(body[1])
        if use_lib or changed:
            start, stop = defined.span() if defined else (len(text), len(text))
            replacements.append((start, stop, "".join(lines)))
    for start, stop, block in sorted(replacements, reverse=True):
        if start == stop:
            end = re.search(r"(?im)^[ \t]*\.end[ \t]*$", text)
            if end:
                start = stop = end.start()
        text = text[:start] + "\n" + block.rstrip() + "\n" + text[stop:]
    return text, {"from_libs": added, "unresolved": problems, "reachable": len(seen), "x_devices": converted,
                  "empty_physical_cells": sorted(seen & allowed)}


def incomplete(info):
    """Keep missing input evidence distinct from an actual electrical mismatch."""
    if not info.get("unresolved"):
        return None
    item = info["unresolved"][0]
    return dict(info, match=False, status="incomplete_reference", report=None, errors=0,
                reason=f"{item['problem']} subcircuit {item['master']} at {item['instance']}")


def prepare(texts: list[str], aliases: dict | None = None, device_prefix: str = "",
            libs: list[str] | None = None, combine: bool = True, *, top: str | None = None,
            empty_cells=(), suffix: str = "", si_input: bool = False, x_devices=None) -> tuple[str, dict]:
    """One schematic from ``texts``: aliases applied, bare MOS models prefixed,
    empty subcircuits replaced by the ``libs`` definitions of the same name
    (only those the schematic uses), parallel MOS merged (``combine``, as the
    deck merges them in the layout's netlist). The PDK may specify exact
    X model names and their native device cards in x_devices. Returns (text, info)."""
    text = "\n".join(_joined(t) for t in texts)
    info = {"aliased": 0, "prefixed": 0, "from_libs": []}
    if top:
        text, details = _resolve(text, libs or [], top, device_prefix, empty_cells, x_devices)
        info.update(details)
    elif libs:
        # Existing normalization-only callers do not select a top.
        for match in list(SUBCKT.finditer(text)):
            text, details = _resolve(text, libs, match[1], device_prefix, empty_cells, x_devices)
            info["from_libs"].extend(details["from_libs"])
    for a, b in (aliases or {}).items():
        text, n = re.subn(rf"(?<![\w]){re.escape(a)}(?![\w])", b, text)
        info["aliased"] += n
    if device_prefix:
        def pre(m):
            info["prefixed"] += 1
            return f"{m.group(1)}{device_prefix}{m.group(2)}"
        # CDL MOS: M<name> d g s b <model> ...; only models without the prefix
        text = re.sub(rf"^(M\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+)(?!{re.escape(device_prefix)})((?:special_)?[np]fet\S*)",
                      pre, text, flags=re.M | re.I)
    if info.get("unresolved"):
        return text, info
    if combine:
        info["parallel_merged"] = 0

        def comb(m):
            body, n = combine_parallel(m.group(2), suffix=suffix, si_input=si_input)
            info["parallel_merged"] += n
            head = m.group(0)[:m.start(2) - m.start(0)]
            return head + (body + "\n" if body else "") + m.group(0)[m.end(2) - m.start(0):]
        text = SUBCKT.sub(comb, text)
    return text, info


def _device_counts(path: str) -> dict[str, int]:
    """{subcircuit (lower case): its own devices} of a SPICE netlist."""
    with open(path, errors="replace") as f:
        found = {m[1].casefold(): m[2] for m in SUBCKT.finditer(_joined(f.read()))}
    out = {}
    for name, body in found.items():
        lines = [ln for ln in body.splitlines() if ln.strip() and ln.lstrip()[0].isalpha()]
        calls = sum(master.casefold() in found for _, _, master, _ in _calls(lines))
        out[name] = len(lines) - calls
    return out


def split_cells(extracted: str, schematic: str) -> list[str]:
    """Cells the extraction gave fewer devices than the schematic has, when it gave another circuit more: devices
    moved to a parent. Without the second half a device is missing, and nothing is to be said for the layout."""
    got, want = _device_counts(extracted), _device_counts(schematic)
    both = got.keys() & want.keys()
    if not any(got[c] > want[c] for c in both):
        return []
    return sorted(c for c in both if got[c] < want[c])


def expand_cells(text: str, cells) -> str:
    """``text`` with ``cells`` under names the layout does not have (definitions and calls)."""
    names = {c.casefold() for c in cells}
    lines = _joined(text).splitlines()
    for index, _, master, _ in list(_calls(lines)):
        if master.casefold() in names:
            head, _, tail = lines[index].rpartition(master)
            lines[index] = f"{head}expanded__{master}{tail}"
    out = "\n".join(lines) + "\n"
    return re.sub(r"(?im)^([ \t]*\.(?:subckt|ends)[ \t]+)(\S+)",
                  lambda m: m[1] + ("expanded__" if m[2].casefold() in names else "") + m[2], out)


def run(runner, gds: str, top: str, schematic: str, workdir: str, deck: str, threads: int = 8,
        options: dict | None = None, timeout: float | None = None, tracker=None) -> dict:
    """``_run``, and once more with the cells expanded whose devices the extraction left in a parent circuit."""
    res = _run(runner, gds, top, schematic, workdir, deck, threads, options, timeout, tracker)
    if res["status"] != "mismatch" or not os.path.isfile(res["extracted"]):
        return res
    cells = [c for c in split_cells(res["extracted"], schematic) if c != top.casefold()]
    if not cells:
        return res
    expanded = os.path.join(workdir, f"{top}.full.expanded.spice")
    with open(schematic, errors="replace") as f, open(expanded, "w") as g:
        g.write(expand_cells(f.read(), cells))
    again = _run(runner, gds, top, expanded, workdir, deck, threads, options, timeout, tracker)
    if again["status"] == "mismatch" and not again["errors"]:  # one flat circuit: the deck lists no cell to look at
        again["reason"] = f"the netlists differ, also with {', '.join(cells[:4])} expanded into the parent circuits"
    return dict(again, expanded_cells=cells, expanded_schematic=expanded,
                seconds=round(res["seconds"] + again["seconds"], 1))


def _run(runner, gds: str, top: str, schematic: str, workdir: str, deck: str, threads: int = 8,
         options: dict | None = None, timeout: float | None = None, tracker=None) -> dict:
    """The PDK deck on ``gds`` (cell ``top``) against ``schematic``. A run that
    does not end with the deck's verdict is reported as not matching. ``tracker``: the
    attempt's processes (a cancel stops the deck; sipath.tools.process)."""
    os.makedirs(workdir, exist_ok=True)
    report = os.path.join(workdir, f"{top}.full.lvsdb")
    extracted = os.path.join(workdir, f"{top}.full.extracted.cir")
    log = os.path.join(workdir, "lvs_full.log")
    # The standalone CLI can reuse an output directory. Never reuse an old verdict.
    previous = os.stat(report) if os.path.isfile(report) else None
    args = ["klayout", "-b", "-r", deck, "-rd", f"input={gds}", "-rd", f"top_cell={top}", "-rd", f"topcell={top}",
            "-rd", f"report={report}",
            "-rd", f"schematic={schematic}", "-rd", f"target_netlist={extracted}", "-rd", f"thr={threads}"]
    for k, v in {**DECK_DEFAULTS, **(options or {})}.items():
        args += ["-rd", f"{k}={v}"]
    if hasattr(runner, "mount"):
        runner.mount(workdir, os.path.dirname(os.path.abspath(gds)), os.path.dirname(os.path.abspath(deck)),
                     os.path.dirname(os.path.abspath(schematic)))
    from .tools import process
    from .tools.run import command
    t0 = time.time()
    name = process.container_name() if getattr(runner, "kind", "") == "docker" else None
    cmd = command(runner, workdir, args, name=name)
    p = process.run(cmd, log, cwd=workdir, timeout=timeout, tracker=tracker,
                    container=name if cmd[:1] == ["docker"] else None, label=args)
    out = p.output
    current = os.stat(report) if os.path.isfile(report) else None
    fresh = current is not None and current.st_size > 0 and (previous is None or
            (previous.st_ino, previous.st_mtime_ns, previous.st_ctime_ns) !=
            (current.st_ino, current.st_mtime_ns, current.st_ctime_ns))
    match = "Netlists match" in out and "don't match" not in out and p.rc == 0 and not p.timed_out and fresh
    errors = []
    if fresh:
        with open(report, errors="replace") as fh:
            errors = [m.group(1) for m in re.finditer(r"M\(E B\('([^']*)'\)\)", fh.read())]
    match = match and not errors
    res = {"match": match, "report": report if fresh else None, "extracted": extracted, "log": log, "exit": p.rc, **({"timed_out": True} if p.timed_out else {}),
           "seconds": round(time.time() - t0, 1), "errors": len(errors), "first_errors": errors[:8]}
    res["status"] = ("timeout" if p.timed_out else "match" if match else
                     "mismatch" if fresh and "don't match" in out and p.rc in (0, 1) else "tool_error")
    if res["status"] in ("timeout", "tool_error"):
        tail = [ln for ln in out.strip().splitlines() if ln.strip()][-3:]
        res["reason"] = f"no valid verdict from the deck (exit {p.rc}): {' / '.join(tail)[:400]}"
    return res


def main(argv) -> int:
    import json
    from .config import Config
    from .pdk import load
    from .tools.openroad.session import find_openroad
    args, opts, it = [], {}, iter(argv)
    for a in it:
        if a in ("--pdk", "--out"):
            opts[a] = next(it)
        elif a == "--si-input":
            opts[a] = True
        elif a == "--lib":
            opts.setdefault("--lib", []).append(next(it))
        elif a == "--opt":  # a deck switch, e.g. schematic_simplify=true
            k, _, v = next(it).partition("=")
            opts.setdefault("--opt", {})[k] = v
        else:
            args.append(a)
    if len(args) < 3:
        print(__doc__)
        return 2
    gds, top, schems = os.path.abspath(args[0]), args[1], [os.path.abspath(s) for s in args[2:]]
    runner = find_openroad(Config.load())
    if "--pdk" not in opts:
        print("--pdk <name> is required (python3 -m sipath pdks lists them)")
        return 2
    pdk = load(opts["--pdk"], runner)
    so = pdk.signoff or {}
    if not so.get("lvs_full_deck"):
        print(f"PDK {pdk.name} has no signoff.lvs_full_deck")
        return 2
    out = os.path.abspath(opts.get("--out", os.path.join("runs", "lvs_full", top)))
    os.makedirs(out, exist_ok=True)
    from pathlib import Path
    texts = [Path(s).read_text(errors="replace") for s in schems]
    libs = [Path(f).read_text(errors="replace") for f in opts.get("--lib", [])]
    text, info = prepare(texts, so.get("lvs_full_aliases"), so.get("device_prefix", ""), libs, top=top,
                         empty_cells=so.get("lvs_empty_physical_cells", ()), suffix=so.get("lvs_mos_suffix", ""),
                         si_input=bool(opts.get("--si-input")), x_devices=so.get("lvs_full_x_devices"))
    problem = incomplete(info)
    if problem:
        print(json.dumps(problem, indent=1))
        return 3
    sch = os.path.join(out, f"{top}.schematic.spice")
    with open(sch, "w") as f:
        f.write(text)
    res = run(runner, gds, top, sch, out, so["lvs_full_deck"], int(so.get("lvs_threads", 8)),
              {**(so.get("lvs_full_options") or {}), **opts.get("--opt", {})})
    res.update(schematic=sch, **info)
    print(json.dumps(res, indent=1))
    return 0 if res["match"] else 1
