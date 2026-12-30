"""Generate and qualify the constrained, dual-voltage SKY130 reference island."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from .. import signoff
from ..config import Config
from ..fingerprint import file_hash
from ..pdk import load
from ..toolchain import pdk_status
from ..tools.openroad.session import find_openroad
from ..tools.openroad.tclquote import q
from ..tools.run import run_tool
from . import insert
from .layout import HD, HV, ROWS, SLOTS, TOP, build
from .sky130 import EDGES, check_lefs, contracts, implement, inputs, libraries
from .timing import analyze


def placement(ctx, root, ref):
    paths = [ref / HD / "techlef" / (HD + "__nom.tlef"), root / "hvl_sites.lef",
             *(ref / lib / "lef" / (lib + ".lef") for lib in (HD, HV))]
    preamble = "".join(f"read_lef {q(path)}\n" for path in paths)
    original = (root / "placement.def").read_text().splitlines()
    # DPL-0051 rejects a combined check when sites have different widths. Verify
    # each row in its own database and check the assembled stream independently.
    for site, _, y, _, _, _, _ in ROWS:
        cells = [line for line in original if line.startswith("- ") and f" {y} ) N" in line]
        if len(cells) != sum(1 for slot in SLOTS.values() if slot[1] == y):
            raise ValueError(f"incomplete row projection for {site}")
        lines = [line for line in original if not line.startswith(("COMPONENTS", "- ", "ROW", "END "))
                 or line.startswith("ROW R_" + site + " ")]
        lines += [f"COMPONENTS {len(cells)} ;", *cells, "END COMPONENTS", "END DESIGN"]
        (root / f"{site}.def").write_text("\n".join(lines) + "\n")
        (root / f"{site}.tcl").write_text(preamble + f"read_def {site}.def\n"
                                           "check_placement -verbose -fixed\nputs ROW_OK\nexit\n")
        text = run_tool(ctx, ["openroad", "-no_init", "-no_splash", "-exit", f"{site}.tcl"],
                        ctx.path(f"{site}.log"))
        if "ROW_OK" not in text:
            raise ValueError(f"placement not checked at {site}")


def simulate(ctx, root, ref):
    (root / "tb.v").write_text("""`timescale 1ns/1ps
module tb;
  reg a; wire z;
  supply1 VDD18, VDD33;
  supply0 VSS;
  island dut(a,z,VSS,VDD18,VDD33);
  initial begin
    a=0; #10; if(z!==0) $fatal(1,"incorrect low");
    a=1; #10; if(z!==1) $fatal(1,"incorrect high");
    a=0; #10; if(z!==0) $fatal(1,"incorrect return");
    $display("ISLAND_PASS"); $finish;
  end
endmodule
""")
    models = [str(ref / lib / "verilog" / f) for lib in (HD, HV) for f in ("primitives.v", lib + ".v")]
    run_tool(ctx, ["iverilog", "-g2012", "-DFUNCTIONAL", "-DUSE_POWER_PINS", "-DUNIT_DELAY=", "-s", "tb",
                   "-o", "sim", *models, "powered.v", "tb.v"], ctx.path("compile.log"), timeout=60)
    output = run_tool(ctx, ["vvp", "-N", "sim"], ctx.path("simulate.log"), timeout=60)
    if "ISLAND_PASS" not in output:
        raise ValueError("no functional completion marker")


def controls(ref, root, path, cells):
    from .verify import check, damage
    detected = {}
    for case, expected in (("placement", "illegal placement"), ("short", "short between"),
                           ("open", "open or miswired"), ("supply", "open or miswired")):
        broken = root / f"{case}.gds"
        damage(path, broken, case)
        try:
            check(broken, cells)
        except ValueError as exc:
            if expected not in str(exc):
                raise
            detected[case] = str(exc)
        else:
            raise ValueError(f"{case} escaped connectivity or placement checks")
    approved = contracts(libraries(ref)[-1])
    del approved[1800, 3300]
    try:
        insert(inputs(), EDGES, approved)
    except ValueError as exc:
        if "no qualified" not in str(exc):
            raise
        detected["unavailable"] = str(exc)
    else:
        raise ValueError("unsupported interface was accepted")
    return detected


def run(root, resolved=None):
    from .verify import check
    cfg = Config.load()
    runner = find_openroad(cfg)
    if not runner:
        raise ValueError("need the SiPath OpenROAD runner")
    pdk = load("sky130A", runner)
    release = pdk_status(pdk)
    if not release or not release.get("version") or release["version"] != release.get("locked"):
        raise ValueError("qualification requires the pinned SKY130A installation")
    tree = Path(release["tree"])
    ref = tree / "libs.ref"
    root.mkdir(parents=True)
    runner.mount(str(root), str(tree), *pdk.trees(), *pdk.files())  # the decks sit behind ciel's link to the version
    ctx = SimpleNamespace(dir=str(root), path=lambda name: str(root / name), pdk=pdk, runner=runner, config=cfg,
                          params={}, design=SimpleNamespace(top=TOP), threads=4)
    record = {"pass": False, "pdk": release["version"], "runtime": cfg.image, "top": TOP,
              "scope": "fixed HD/HVL reference island, shared ground, nominal RC",
              "sources": {"VDD18": 1.8, "VDD33": 3.3, "VSS": 0.0},
              "source_model": "one ideal voltage source at each Metal2 wrapper terminal, no IR drop claim"}
    try:
        check_lefs(ref, root)
        cells, changes = implement(ref, root, resolved)
        (root / "cells.json").write_text(json.dumps(cells, indent=2) + "\n")
        record.update(cells=cells, changes=changes, placement_nm=SLOTS)
        placement(ctx, root, ref)
        record["checked_sites"] = [r[0] for r in ROWS]
        path = root / "island.gds"
        build(ref, path, cells)
        record["connectivity"] = check(path, cells)
        record["drc"] = signoff.drc(ctx, str(path), top=TOP)
        if record["drc"]["count"] != 0:
            raise ValueError("assembled island failed DRC")
        simulate(ctx, root, ref)
        record["function"] = "low-high-low passed"
        record["timing"] = analyze(ref, root)
        record["controls"] = controls(ref, root, path, cells)
        record["files"] = {p.name: file_hash(str(p)) for p in sorted(root.iterdir()) if p.is_file()}
        record["pass"] = True
    except Exception as exc:
        record["error"] = str(exc)
        raise
    finally:
        (root / "island.json").write_text(json.dumps(record, indent=2, allow_nan=False) + "\n")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="a new directory")
    parser.add_argument("--cells", type=Path, help="existing bindings for the same template (cells.json)")
    args = parser.parse_args()
    try:
        resolved = None
        if args.cells:
            resolved = json.loads(args.cells.read_text())
            if not isinstance(resolved, dict):
                raise ValueError("expected a map of cell bindings")
        result = run(args.output.resolve(), resolved)
    except (ValueError, OSError, RuntimeError, ImportError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(f"{result['top']}: {result['drc']['count']} DRC markers, {len(result['controls'])} controls caught")
    print(args.output / "island.json")


if __name__ == "__main__":
    main()
