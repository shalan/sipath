"""OpenRCX diagnostic for the 15 active OpenFrame GCD8 signal crossings.

Project the checked GDS centerlines into DEF. Keep the isolated frame reusable.
A second nominal experiment adds exactly these routes to the routed wrapper.
"""
from __future__ import annotations

import math
from pathlib import Path
import re
from shutil import copyfile
from types import SimpleNamespace

from sipath.chip_signoff import read, require, sha
from sipath.config import Config
from sipath.hier_sta import _spef
from sipath.tools.openroad.session import find_openroad
from sipath.tools.openroad.tclquote import q
from sipath.tools.run import run_tool

from .openframe_timing import TOP, WRAPPER, write

RC = ("min", "nom", "max")
PORTS = tuple(f"gpio_in[{i}]" if i < 10 else f"gpio_out[{i}]" for i in range(15))
VIA = (" - FRAME23 + VIARULE M2M3_PR + CUTSIZE 200 200 + LAYERS met2 via2 met3"
       " + CUTSPACING 200 200 + ENCLOSURE 95 50 75 75 + ROWCOL 3 1 ;\n")
RULES = "".join(f" - {rule} + LAYER li1 WIDTH 170 + LAYER met1 WIDTH 140 + LAYER met2 WIDTH {m2}"
                f" + LAYER met3 WIDTH {m3} + LAYER met4 WIDTH 300 + LAYER met5 WIDTH 1600 ;\n"
                for rule, m2, m3 in (("GPIOI", 140, 330), ("GPIOO", 260, 350)))


def segment(i, route, origin=(0, 0), attach=None):
    """A single centerline through the two interface contacts, in DEF nanometres."""
    ox, oy = origin
    x, y = route["wrapper"]
    px, py = route["pad"]
    bend, via = route["bend"], route["via"]
    require(x < bend < px and py < y and (via is None) == (i < 10), f"unsupported route for {PORTS[i]}")
    start = f"( {x-ox} {y-oy} 0 )"
    if attach is not None and attach != y - oy:
        start = f"( {x-ox} {attach} 0 ) ( * {y-oy} )"
    turn = "" if via is None else f"( * {via-oy} ) FRAME23 "
    return f"{start} ( {bend-ox} * ) {turn}( * {py-oy} ) ( {px-ox} * 0 )"


def frame_def(routes):
    require(set(routes) == set(PORTS), "expected all 15 active GPIO crossings")
    pins, nets = [], []
    for i, name in enumerate(PORTS):
        route = routes[name]
        for side, contact, layer, inp in (("W", "wrapper", 3, i >= 10), ("P", "pad", 3 if i < 10 else 2, i < 10)):
            x, y = route[contact]
            pins.append(f" - {side}{i} + NET F{i} + DIRECTION {'INPUT' if inp else 'OUTPUT'} + USE SIGNAL"
                        f" + PORT + LAYER met{layer} ( -100 -100 ) ( 100 100 ) + PLACED ( {x} {y} ) N ;\n")
        rule = "GPIOI" if i < 10 else "GPIOO"
        nets.append(f" - F{i} ( PIN P{i} ) ( PIN W{i} ) + USE SIGNAL + NONDEFAULTRULE {rule}\n"
                    f" + ROUTED met3 {segment(i, route)} ;\n")
    return ('VERSION 5.8 ;\nDIVIDERCHAR "/" ;\nBUSBITCHARS "[]" ;\n'
            f'DESIGN {TOP} ;\nUNITS DISTANCE MICRONS 1000 ;\nDIEAREA ( 0 0 ) ( 3588000 5188000 ) ;\n'
            f'VIAS 1 ;\n{VIA}END VIAS\nNONDEFAULTRULES 2 ;\n{RULES}END NONDEFAULTRULES\n'
            f'PINS 30 ;\n{"".join(pins)}END PINS\nNETS 15 ;\n{"".join(nets)}END NETS\nEND DESIGN\n')


def attachment(wire, x, y):
    """Find the routed stub terminating in the 300 x 350 nm wrapper pin."""
    found = []
    for path in re.split(r"\b(?:ROUTED|NEW)\b", wire):
        last = None
        for a, b, end in re.findall(r"\( (\d+|\*) (\d+|\*)( 0)? \)", path):
            require(last or "*" not in (a, b), "invalid first routing point")
            last = (last[0] if a == "*" else int(a), last[1] if b == "*" else int(b))
            if end and last[0] == x and abs(last[1] - y) <= 175:
                found.append(last[1])
    require(len(found) == 1, f"missing or ambiguous stub at {x},{y}")
    return found[0]


def joined_def(source, routes, origin):
    """Move the active wrapper ports to the pads in a copy. Keep the original routed net names."""
    require(f"DESIGN {WRAPPER} ;" in source and "UNITS DISTANCE MICRONS 1000 ;" in source,
            "unexpected wrapper DEF")
    for section, count, added in (("VIAS", 1, VIA), ("NONDEFAULTRULES", 2, RULES)):
        pattern = rf"^{section} (\d+) ;\n"
        require(len(re.findall(pattern, source, re.M)) == 1, f"missing or duplicate {section}")
        source = re.sub(pattern, lambda m: f"{section} {int(m[1])+count} ;\n" + added, source, flags=re.M)
    die = "DIEAREA ( 0 0 ) ( 3166630 4766630 ) ;"
    require(source.count(die) == 1, "wrong OpenFrame die")
    source = source.replace(die, "DIEAREA ( 0 0 ) ( 3377315 4766630 ) ;")
    head, pins = source.split("\nPINS ")
    pins, body = pins.split("\nEND PINS")
    body, nets = body.split("\nNETS ")
    ox, oy = origin
    for i, name in enumerate(PORTS):
        route = routes[name]
        pin = re.search(rf"^    - {re.escape(name)} \+ NET (\S+) [^;]*?\+ PLACED \( (\d+) (\d+) \) N ;",
                        pins, re.M)
        require(pin and "+ LAYER met3 ( -150 -175 ) ( 150 175 )" in pin[0], f"unexpected pin {name}")
        x, y = int(pin[2]), int(pin[3])
        require([x + ox, y + oy] == route["wrapper"], f"GDS and DEF disagree at {name}")
        wire = re.search(rf"^    - {re.escape(pin[1])} \([^;]+;", nets, re.M)
        require(wire and f"( PIN {name} )" in wire[0], f"missing wire at {name}")
        extension = segment(i, route, origin, attachment(wire[0], x, y))
        layer, rule = (3, "GPIOI") if i < 10 else (2, "GPIOO")
        px, py = route["pad"]
        pad = (pin[0].split("+ PORT")[0] + f"+ PORT + LAYER met{layer} ( -100 -100 ) ( 100 100 )"
               f" + PLACED ( {px-ox} {py-oy} ) N ;")
        pins = pins.replace(pin[0], pad)
        nets = nets.replace(wire[0], wire[0][:-1] + f"\n      NEW met3 TAPERRULE {rule} {extension} ;")
    return head + "\nPINS " + pins + "\nEND PINS" + body + "\nNETS " + nets


def spef_text(file, top):
    units = _spef(file, top)
    require(units == {"C": [1.0, "PF"], "R": [1.0, "OHM"], "T": [1.0, "NS"]},
            f"{file}: unexpected SPEF units")
    return file.read_text()


def pad_pin(i):
    return f"padframe/area1_gpio_pad[{i}]/gpiov2_base:" + ("IN" if i < 10 else "OUT")


def frame_spef(raw, path):
    """Map the two OpenRCX terminals onto hierarchical pins. Preserve measured R and C."""
    body = spef_text(raw, TOP)
    parts = body.split("*D_NET ")
    names = re.findall(r"^(\*\d+) (F\d+)$", parts[0], re.M)
    require(len(parts) == 16 and len(names) == len(dict(names)) == 15, "incomplete frame extraction")
    records = {}
    text = parts[0].split("*NAME_MAP")[0]
    for part in parts[1:]:
        key, total = part.splitlines()[0].split()
        i = int(dict(names)[key][1:])
        require(i in range(15) and PORTS[i] not in records, "unexpected frame net")
        port = PORTS[i]
        pad, wrapper = pad_pin(i), f"user_project:{port}"
        # These short segments reduce to a two-terminal pi. Reject other topologies.
        lines = [line.split() for line in part.splitlines()[1:] if line.strip()]
        require(len(lines) == 9 and [lines[j] for j in (0, 3, 6, 8)] ==
                [["*CONN"], ["*CAP"], ["*RES"], ["*END"]], f"{port}: unexpected RC topology")
        a, b = (f"P{i}", f"W{i}") if i < 10 else (f"W{i}", f"P{i}")
        require(sorted(lines[1:3]) == sorted([["*P", a, "I"], ["*P", b, "O"]])
                and all(len(v) == 3 for v in lines[4:6]) and len(lines[7]) == 4
                and set(lines[7][1:3]) == {a, b}, f"{port}: wrong terminals")
        caps = {v[1]: float(v[2]) for v in lines[4:6]}
        resistance = float(lines[7][3])
        require(set(caps) == {a, b} and all(math.isfinite(v) and v > 0 for v in (*caps.values(), resistance))
                and math.isclose(sum(caps.values()), float(total), rel_tol=1e-5), f"{port}: invalid RC")
        records[port] = {"pf": float(total), "ohm": resistance}
        nodes = {f"P{i}": pad, f"W{i}": wrapper}
        text += (f"*D_NET {port} {total}\n*CONN\n*I {nodes[a]} O\n*I {nodes[b]} I\n"
                 f"*CAP\n1 {nodes[a]} {caps[a]}\n2 {nodes[b]} {caps[b]}\n"
                 f"*RES\n1 {nodes[a]} {nodes[b]} {resistance}\n*END\n\n")
    path.write_text(text)
    return records


def crossing_caps(path):
    caps = {}
    for part in spef_text(path, WRAPPER).split("*D_NET ")[1:]:
        for pin in re.findall(r"^\*P (\S+) ", part, re.M):
            if pin in PORTS:
                value = float(part.splitlines()[0].split()[1])
                require(pin not in caps and math.isfinite(value) and value > 0, f"invalid {pin} capacitance")
                caps[pin] = value
    require(set(caps) == set(PORTS), f"{path}: missing GPIO parasitics")
    return caps


def compare(wrapper, baseline, joined, frame):
    """Show reimport drift separately from the incremental capacitance of the frame routes."""
    original, base, combined = map(crossing_caps, (wrapper, baseline, joined))
    rows = {}
    for port in PORTS:
        added = combined[port] - base[port]
        rows[port] = {"wrapper_pf": original[port], "reimport_pf": base[port], "joined_pf": combined[port],
                      "frame_pf": frame[port]["pf"], "increment_pf": added,
                      "residual_pf": added - frame[port]["pf"],
                      "hier_minus_joined_pct": 100 * ((original[port] + frame[port]["pf"]) / combined[port] - 1)}
    return rows


def source_files(data, graph):
    """Only use the wrapper extraction and PDK files recorded for this signoff."""
    attempts = {a["id"]: a for a in graph["attempts"]}
    signoff = attempts[data["signoff_id"]]
    extract = attempts[signoff["parent"]]
    require(extract["step"] == "extract" and signoff["outputs"]["signoff"] == data["files"]["signoff"]["path"],
            "need the GCD8 extraction immediately before signoff")
    wrapper = Path(extract["outputs"]["def_"])
    require(extract["artifacts"].get(str(wrapper)) == sha(wrapper)[:16], "changed wrapper DEF")
    for c, views in data["wrapper_corners"].items():
        require(extract["outputs"]["spef_corners"][c] == views["spef"]["path"]
                and extract["artifacts"].get(views["spef"]["path"]) == views["spef"]["digest"],
                f"{c}: wrong wrapper SPEF")
    recorded = graph["inputs"]["files"]

    def find(name):
        paths = [Path(path) for path in recorded if Path(path).name == name]
        require(len(paths) == 1 and sha(paths[0])[:16] == recorded[str(paths[0])], f"missing or changed {name}")
        return paths[0]

    lefs = [find(s) for s in ("sky130_fd_sc_hd__nom.tlef", "sky130_fd_sc_hd.lef", "sky130_ef_sc_hd.lef")]
    decks = {c: find(f"rules.openrcx.sky130A.{c}.calibre") for c in RC}
    return wrapper, lefs, decks


def rcx(ctx, root, name, design, lefs, deck):
    script = root / f"{name}.tcl"
    script.write_text("".join(f"read_lef {q(path)}\n" for path in lefs) +
                      f"read_def {design}.def\ndefine_process_corner -ext_model_index 0 X\n"
                      f"extract_parasitics -ext_model_file {q(deck)}\nwrite_spef {name}.spef\nexit\n")
    run_tool(ctx, ["openroad", "-no_init", "-no_splash", "-exit", script.name],
             str(root / f"{name}.log"), mounts=tuple(map(str, [*lefs, deck])))
    return root / f"{name}.spef"


def cached_frame(source, root, identity):
    cached = read(source / "extraction.json")
    require(cached["identity"] == identity, "frame geometry, reference, tools or decks changed")
    require(set(cached["corners"]) == set(RC), "incomplete frame RC cache")
    for c in RC:
        raw = root / f"{c}.spef"
        copyfile(source / raw.name, raw)
        require(sha(raw) == cached["corners"][c]["raw_sha256"], f"{c}: stale frame SPEF")


def engine(root):
    cfg = Config.load()
    runner = find_openroad(cfg)
    require(runner is not None, "OpenROAD runner required for OpenRCX")
    ctx = SimpleNamespace(dir=str(root), runner=runner, config=cfg)
    tools = runner.provenance()
    if tools["kind"] == "native":
        tools["binary_sha256"] = sha(tools["binary"])
    else:
        require(tools.get("id") and "openroad" not in tools.get("native_tools", {}),
                "frame extraction needs a resolved tools image")
    return ctx, tools


def extract(data, graph, routes, root, reuse=None):
    """Run each physical RC deck once. An explicit cache hit still requires identical geometry and setup."""
    root.mkdir()
    ctx, tools = engine(root)
    wrapper, lefs, decks = source_files(data, graph)
    stream = root / "frame.def"
    stream.write_text(frame_def(routes))
    trace = Path(__file__).resolve().parents[1] / "sipath" / "klayout" / "openframe_boundary.py"
    inputs = [stream, lefs[0], *decks.values(), Path(__file__), trace]
    inputs.extend(Path(data["files"][k]["path"]) for k in ("frame_layout", "frame_io", "frame_top"))
    identity = {"files": {f.name: sha(f) for f in inputs}, "tools": tools}
    if reuse:
        cached_frame(reuse, root, identity)
    corners = {}
    for c, deck in decks.items():
        raw = root / f"{c}.spef" if reuse else rcx(ctx, root, c, "frame", lefs[:1], deck)
        target = root / f"frame_{c}.spef"
        nets = frame_spef(raw, target)
        corners[c] = {"raw_sha256": sha(raw), "spef_sha256": sha(target), "nets": nets}
    # Check the nominal projection against a single RCX pass on the extended wrapper.
    check = read(data["files"]["chipcheck"]["path"])
    (x, y, angle, flipped), = check["wrapper_placements"]
    require(not angle and not flipped, "unsupported wrapper transform")
    origin = round(x * 1000), round(y * 1000)
    copyfile(wrapper, root / "baseline.def")
    (root / "joined.def").write_text(joined_def(wrapper.read_text(), routes, origin))
    baseline, joined = [rcx(ctx, root, s, s, lefs, decks["nom"]) for s in ("baseline", "joined")]
    rows = compare(Path(data["wrapper_corners"]["tt_nom"]["spef"]["path"]), baseline, joined, corners["nom"]["nets"])
    require(identity["files"] == {f.name: sha(f) for f in inputs}, "inputs changed during extraction")
    source_files(data, graph)
    require(sha(root / "baseline.def") == sha(wrapper), "wrapper changed during nominal comparison")
    report = {"assembly_identity": data["identity"], "identity": identity, "reused": bool(reuse),
              "corners": corners, "nominal_comparison": rows, "release_qualified": False,
              "comparison_sha256": {f.name: sha(f) for f in (
                  root / "baseline.def", root / "joined.def", baseline, joined, *lefs)}}
    write(root / "extraction.json", report)
    return report


def split_joined(source, root):
    """Partition one RCX pass for OpenSTA. The moved BTerms now terminate at pad pins."""
    sections = spef_text(source, WRAPPER).split("*D_NET ")
    child, top, active = [], [], {}
    for part in sections[1:]:
        pins = [n for n in re.findall(r"^\*P (\S+) ", part, re.M) if n in PORTS]
        if not pins:
            child.append(part)
            continue
        port, = pins
        i = PORTS.index(port)
        key = part.split()[0]
        require(port not in active.values() and key not in active, f"duplicate net {port}")
        active[key] = port
        term = pad_pin(i)
        mapped = part.replace(f"*P {port} " + ("I" if i < 10 else "O"),
                              f"*I {term} " + ("O" if i < 10 else "I"))
        require(mapped != part, f"unexpected direction at {port}")
        # Coupling entries can also name another wrapper port.
        mapped = re.sub(r"(?<= )gpio_\w+\[\d+\](?= )",
                        lambda m: pad_pin(PORTS.index(m[0])) if m[0] in PORTS else "user_project:" + m[0], mapped)
        top.append(mapped)
    require(set(active.values()) == set(PORTS), "missing joined net")
    header = sections[0].split("*NAME_MAP")[0].replace(f'"{WRAPPER}"', f'"{TOP}"')
    used = set(re.findall(r"\*\d+", "".join(top)))
    names = {key: active.get(key, "user_project/" + value)
             for key, value in re.findall(r"^(\*\d+) (\S+)$", sections[0], re.M) if key in used}
    require(names.keys() == used, "unknown joined net reference")
    (root / "top.spef").write_text(header + "*NAME_MAP\n" + "".join(f"{k} {v}\n" for k, v in names.items())
                                   + "\n" + "".join("*D_NET " + s for s in top))
    (root / "child.spef").write_text(sections[0] + "".join("*D_NET " + s for s in child))
