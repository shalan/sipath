"""A wheel-only GCD8 exercise. This leaves the normal runtime and signoff alone."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
from importlib.metadata import PackageNotFoundError, distribution

from .toolchain import install_command, lock, pdk_release

VERSIONS = {"pyosys": "0.72", "lln-openroad": "26.4.post5"}
EXAMPLE = Path(__file__).parent / "examples" / "rtl"
SYNTH = """
import os
from pyosys import libyosys as ys
skip = os.environ["QS_DONT_USE"]
design = ys.Design()
for command in (
    "read_liberty -lib cells.lib", "read_verilog gcd8.v", "synth -top gcd8 -flatten -noabc",
    "dfflibmap -liberty cells.lib " + skip, "abc -liberty cells.lib " + skip,
    "clean", "check -assert", "stat -liberty cells.lib",
    "write_verilog -noattr -noexpr gcd8.mapped.v",
):
    ys.run_pass(command, design)
"""
PLACE = """
read_lef $::env(QS_TECH)
read_lef $::env(QS_CELLS)
read_liberty cells.lib
read_verilog gcd8.mapped.v
link_design gcd8
read_sdc gcd8.sdc
initialize_floorplan -utilization 35 -aspect_ratio 1.0 -core_space 6 -site $::env(QS_SITE)
make_tracks
place_pins -hor_layers $::env(QS_HORIZONTAL) -ver_layers $::env(QS_VERTICAL)
global_placement -density 0.60
detailed_placement
check_placement -verbose
set_wire_rc -signal -layer $::env(QS_VERTICAL)
set_wire_rc -clock -layer $::env(QS_HORIZONTAL)
estimate_parasitics -placement
report_checks -path_delay max -format full_clock_expanded
write_def gcd8.placed.def
set fh [open placement.txt w]
puts $fh "[llength [[ord::get_db_block] getInsts]] [sta::worst_slack -max] [sta::worst_slack -min]"
close $fh
"""


def tools():
    for package, expected in VERSIONS.items():
        if distribution(package).version != expected:
            raise ValueError(f"expected {package}=={expected}")
    exe = Path(sysconfig.get_path("scripts")) / "openroad"
    if not exe.is_file():
        raise ValueError("no OpenROAD entry point in this environment")
    return exe


def technology(install):
    from .pdk import load, read_file
    variant = read_file(str(EXAMPLE.parent/"gcd8.yaml"))["pdk"]
    family, entry = next((k, v) for k, v in lock()["pdks"].items() if variant in v["variants"])
    root = Path(os.environ.get("PDK_ROOT") or "~/.ciel").expanduser().absolute()
    tree = root / variant
    if not tree.exists():
        if not install:
            raise ValueError(f"{variant} is missing. Use --install-pdk to download the pinned release")
        # Ciel enables *all* variants together, replacing existing symlinks.
        for sibling in entry["variants"]:
            if os.path.lexists(root / sibling):
                raise ValueError(f"Refusing to replace {root / sibling}. Use a fresh PDK_ROOT")
        cmd = install_command(family, str(root))
        subprocess.run([sys.executable, "-m", "ciel", *cmd[1:]], check=True)
    if not tree.is_dir():
        raise ValueError(f"Missing enabled {variant} tree in {root} after installation")
    revision = pdk_release(str(tree), entry["variants"])
    if revision != entry["version"]:
        raise ValueError(f"{variant} differs from the lock. Use a fresh PDK_ROOT or run sipath install-pdk")
    pdk = load(variant, pdk_root=str(root))
    for view in (pdk.tech_lef, pdk.cell_lef[0], pdk.typical().liberty):
        if not Path(view).is_file() or not Path(view).stat().st_size:
            raise ValueError(f"Missing or empty {variant} view {view}. Check PDK_ROOT")
    return pdk, revision


def exercise(out, exe, pdk, release):
    # All tool scripts and inputs have fixed names inside a new directory.
    out.mkdir(parents=True)
    for ext in ("v", "sdc"):
        shutil.copyfile(EXAMPLE/f"gcd8.{ext}", out/f"gcd8.{ext}")
    shutil.copyfile(pdk.typical().liberty, out/"cells.lib")
    (out/"synth.py").write_text(SYNTH)
    (out/"place.tcl").write_text(PLACE)
    env = dict(os.environ, QS_TECH=pdk.tech_lef, QS_CELLS=pdk.cell_lef[0], QS_SITE=pdk.site,
               QS_HORIZONTAL=pdk.pin_layers[0], QS_VERTICAL=pdk.pin_layers[1],
               QS_DONT_USE=" ".join(f"-dont_use {c}" for c in [*pdk.dont_use, *sorted(pdk.exclude)]))
    for name, command in [("synth", [sys.executable, "-I", "synth.py"]),
                          ("place", [str(exe), "-no_init", "-no_splash", "-threads", "2", "-exit", "place.tcl"])]:
        with (out/f"{name}.log").open("w") as log:
            subprocess.run(command, cwd=out, stdout=log, stderr=subprocess.STDOUT, env=env, check=True, timeout=300)
    cells, setup, hold = (out/"placement.txt").read_text().split()
    if (int(cells) <= 0 or not all(math.isfinite(float(v)) and abs(float(v)) < 1e12 for v in (setup, hold))
            or not all((out/f).stat().st_size for f in ("gcd8.mapped.v", "gcd8.placed.def"))):
        raise ValueError("missing placed design or constrained timing")
    result = dict(design="gcd8", tools=VERSIONS, pdk_revision=release, corner=pdk.typical().name,
                  stage="placement", signoff=False, cells=int(cells), worst_setup_ns=float(setup),
                  worst_hold_ns=float(hold))
    (out/"summary.json").write_text(json.dumps(result, indent=2)+"\n")
    print(f"GCD8 placement estimate at {pdk.typical().name}, {cells} cells. Worst setup {float(setup):.3f} ns, "
          f"hold {float(hold):.3f} ns. Signoff was not run. See {out}/summary.json")


def main(argv):
    parser = argparse.ArgumentParser(prog="sipath quickstart", description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=Path("runs/quickstart"))
    parser.add_argument("--install-pdk", action="store_true", help="install the locked PDK if absent")
    args = parser.parse_args(argv)
    if args.directory.exists():
        print(f"Choose a new directory. {args.directory} already exists.", file=sys.stderr)
        return 2
    try:
        exe = tools()
    except (PackageNotFoundError, ValueError) as exc:
        print(f"{exc}. Install the quickstart extra with pip install '.[quickstart]' in a venv.", file=sys.stderr)
        return 2
    try:
        exercise(args.directory, exe, *technology(args.install_pdk))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Quickstart failed. {exc}. See any logs in {args.directory}", file=sys.stderr)
        return 1
    return 0
