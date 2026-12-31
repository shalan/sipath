"""Check a defined subset of the sealed OpenFrame GCD8 boundary against powered Verilog."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from types import SimpleNamespace

from sipath import assembly
from sipath.chip_signoff import check_connections, read, require, sha
from sipath.config import Config
from sipath.tools.openroad.session import find_openroad
from sipath.tools.run import run_tool

TOP = "caravel_openframe"
WRAPPER = "openframe_project_wrapper"
GPIO = "sky130_ef_io__gpiov2_pad"
CLAMPS = {rail: f"sky130_ef_io__{rail}_lvc_clamped3_pad" for rail in ("vccd", "vssd")}
ROLES = {"IN": ("input", "gpio_in"), "OUT": ("output", "gpio_out"), "OE_N": ("enable_low", "gpio_oeb")}


def instances(source, master, count):
    """Only the named instances in the fixed, structural OpenFrame reference are supported."""
    blocks = re.findall(rf"^\s*{master}\s+\S+\s*\((.*?)\);", source, re.M | re.S)
    require(len(blocks) == count, f"expected {count} instances of {master}")
    result = []
    for block in blocks:
        pairs = re.findall(r"\.(\w+)\s*\(([^()]*)\)", block)
        pins = {pin: re.sub(r"[\s\\]", "", value) for pin, value in pairs}
        require(pins and len(pins) == len(pairs), f"invalid or duplicate pins on {master}")
        result.append(pins)
    return result


def reference(top, io, powered, pads):
    top, io, powered = (re.sub(r"/\*.*?\*/|//[^\n]*", "", s, flags=re.S) for s in (top, io, powered))
    require(re.search(rf"\bmodule\s+{TOP}\s*\(", top) and re.search(r"\bmodule\s+chip_io_openframe\s*\(", io)
            and re.search(rf"\bmodule\s+{WRAPPER}\s*\(", powered), "wrong reference modules")
    frame, = instances(top, "chip_io_openframe", 1)
    wrapper, = instances(top, WRAPPER, 1)
    require(frame.get("gpio") == "gpio" and set(pads) == {f"gpio[{i}]" for i in range(44)}, "wrong GPIO bus")
    for direction, name in ROLES.values():
        bus = "{" + ",".join(f"{name}[{i}]" for i in reversed(range(44))) + "}"
        require(wrapper.get(name) == frame.get(name) == bus, f"wrong top-level routing of {name}")
        port = "input" if direction == "input" else "output"
        require(re.search(rf"^\s*{port}\s+\[43:0\]\s+{name}\s*;", powered, re.M), f"wrong wrapper port {name}")
    expected = {"pads": {}, "supplies": {}}
    seen = set()
    for cell in instances(io, GPIO, 44):
        pad = cell.get("PAD")
        require(pad in pads and pad not in seen, f"bad or repeated reference pad {pad}")
        seen.add(pad)
        for role, (key, name) in ROLES.items():
            net = cell.get(role)
            require(net == pads[pad].get(key) == name + pad[4:],
                    f"reference disagrees with manifest at {pad}.{role}")
            expected["pads"][f"{pad}.{role}"] = net
    for rail, master in CLAMPS.items():
        for cell in instances(io, master, 2):
            pin = cell.get(rail.upper() + "1")
            require(pin in (rail + "1", rail + "2") and pin not in expected["supplies"], f"wrong {rail} domain")
            require(cell.get(rail.upper() + "_PAD") == pin + "_pad" and frame.get(pin + "_pad") == pin
                    and frame.get(pin) == wrapper.get(pin) == pin + "_core"
                    and re.search(rf"^\s*inout\s+{pin}\s*;", powered, re.M), f"wrong {pin} supply path")
            expected["supplies"][pin] = wrapper[pin]
    return expected


def compare(expected, raw):
    intact = raw["intact"]
    failures = ([intact["error"]] if "error" in intact else check_connections(expected, intact["connections"]))
    controls = {"open": raw["open"].get("error", "").startswith("open gpio_in[0] on 70 "),
                "rail_open": raw["rail_open"].get("error", "").startswith("open vccd1 on 70 "),
                "domain_tie": raw["domain_tie"].get("error") == "short between vccd1_core and vccd2_core",
                "rail_short": raw["rail_short"].get("error") == "short between vccd1_core and vssd1_core",
                "control_short": raw["control_short"].get("error") == "short between gpio_in[5] and gpio_slow_sel[5]"}
    swapped = raw["pad_swap"].get("connections")
    want = dict(expected["pads"])
    for role in ROLES:
        a, b = f"gpio[0].{role}", f"gpio[1].{role}"
        want[a], want[b] = want[b], want[a]
    controls["pad_swap"] = (swapped == {"pads": want, "supplies": expected["supplies"]}
                            and len(check_connections(expected, swapped)) == 6)
    failures.extend(f"control did not detect the expected fault: {k}" for k, ok in controls.items() if not ok)
    return controls, failures


def checked(path):
    files = read(path)["files"]
    data = assembly.load(path, files["chip_gds"]["path"], files["wrapper_gds"]["path"])
    seal = read(files["chipcheck"]["path"])
    require(data["top"] == TOP and data["wrapper"] == WRAPPER and seal.get("seal_centred") is True
            and len(seal.get("seal_placements", [])) == 1 and seal.get("seal_touches_frame") == {},
            "need the checked, sealed OpenFrame assembly")
    return data


def run(path, out, *, trace=False, margins=()):
    data = checked(path)
    files = data["files"]
    keys = ("frame_top", "frame_io", "powered_wrapper")
    expected = reference(*(Path(files[k]["path"]).read_text() for k in keys), data["pads"])
    cfg = Config.load()
    ctx = SimpleNamespace(dir=str(out), runner=find_openroad(cfg), config=cfg)
    script = Path(assembly.__file__).parent / "klayout" / "openframe_boundary.py"
    gds = files["chip_gds"]["path"]
    out.mkdir(parents=True)
    inputs, result = out / "inputs.json", out / "clusters.json"
    inputs.write_text(json.dumps({"gds": gds, "output": str(result), "trace": trace, "margins": margins}))
    run_tool(ctx, ["klayout", "-b", "-rd", f"cfg_file={inputs}", "-r", str(script)],
             str(out / "extract.log"), mounts=(gds, str(script)))
    require(checked(path) == data, "assembly changed during extraction")
    raw = read(result)
    controls, failures = compare(expected, raw)
    report = {"scope": "OpenFrame digital GPIO and user digital rail boundary", "release_qualified": False,
              "engine": f"{raw['version']} LayoutToNetlist", "script_sha256": sha(script),
              "top": TOP, "assembly_identity": data["identity"], "wrapper_qualification": data["wrapper_qualification"],
              "sources": {k: {"path": files[k]["path"], "sha256": sha(files[k]["path"])}
                          for k in (*keys, "chip_gds", "wrapper_gds", "chipcheck")},
              "blackboxes": [WRAPPER, GPIO, *CLAMPS.values()],
              "excluded": ["devices and cell interiors", "other pads, controls and supplies", "seal and fill"],
              "expected": expected, "observed": raw["intact"].get("connections"), "raw_sha256": sha(result),
              "controls": controls, "boundary_match": not failures, "failures": failures}
    (out / "boundary.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"boundary_match": not failures, "controls": controls, "failures": failures}))
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path, help="new evidence directory")
    args = parser.parse_args()
    raise SystemExit(run(args.manifest.resolve(), args.output.resolve()))
