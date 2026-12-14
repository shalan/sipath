# SPDX-License-Identifier: Apache-2.0
"""Create a siPath design for a routed SKY130 HD 1RW or 1RW1R DFFRAM run."""

import argparse
import json
import os
import re
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

import yaml

from . import RAM_TOP


def antenna_multiple(value):
    try:
        multiple = Decimal(value)
    except InvalidOperation:
        multiple = None
    if multiple is None or not multiple.is_finite() or multiple < 1:
        raise argparse.ArgumentTypeError(
            "expected a finite antenna multiple of at least 1"
        )
    return multiple


def embedded_routing_limit(limit, routed_def):
    if limit != "met5":
        return limit
    # DFFRAM can allow met5 during routing without putting a wire there.
    # Its SKY130 DEF also records pin shapes, supply routes, via definitions
    # and blockages. A met5 track grid alone has no physical geometry.
    top_metal = re.compile(r"\b(?:met5|via4|M4M5\w*)\b", re.IGNORECASE)
    has_nets = complete = False
    with routed_def.open() as stream:
        for line in stream:
            if line.startswith("NETS "):
                has_nets = True
            if line.startswith("END DESIGN"):
                complete = True
            if not line.lstrip().startswith("TRACKS ") and top_metal.search(line):
                raise ValueError(
                    "SKY130 reserves met5 for the parent. Rebuild the embedded macro with RT_MAX_LAYER=met4."
                )
    if not has_nets or not complete:
        raise ValueError(f"incomplete routed DEF {routed_def}")
    return "met4"


def child_design(run, routed_dir=None):
    run = run.resolve()
    config = json.loads((run / "resolved.json").read_text())
    top, pdk = config["DESIGN_NAME"], config["PDK"]
    if (
        config["BUILDING_BLOCKS"] != "ram"
        or not RAM_TOP.fullmatch(top)
        or pdk not in ("sky130A", "sky130B")
        or config["STD_CELL_LIBRARY"] != "sky130_fd_sc_hd"
    ):
        raise ValueError("the adapter expects a SKY130 HD 1RW or 1RW1R RAM run")

    final = run / "final"
    metrics = json.loads((final / "metrics.json").read_text())
    die = [float(x) for x in metrics["design__die__bbox"].split()]
    if routed_dir is None:
        if not any(run.glob("*-openroad-detailedrouting/state_out.json")) or (
            "route__drc_errors" not in metrics
        ):
            raise ValueError("the selected snapshot has no detailed-routing result")
        views = {
            "layout": final / "odb" / f"{top}.odb",
            "netlist": final / "nl" / f"{top}.nl.v",
            "sdc": final / "sdc" / f"{top}.sdc",
        }
        routed_def = final / "def" / f"{top}.def"
        limit = embedded_routing_limit(config["RT_MAX_LAYER"], routed_def)
    else:
        # The common-router benchmark routes the producer's placed DEF in
        # a separate OpenROAD build. Its abstract is written after closure.
        routed_dir = routed_dir.resolve()
        drc = routed_dir / "route.drc"
        if not drc.is_file() or drc.stat().st_size:
            raise ValueError("the separate route needs a zero-violation route.drc")
        lef = (routed_dir / "ram.lef").read_text()
        size = re.search(r"^\s*SIZE ([\d.]+) BY ([\d.]+) ;", lef, re.MULTILINE)
        if not size or not re.search(rf"^MACRO {re.escape(top)}\s*$", lef, re.MULTILINE):
            raise ValueError(f"routed abstract does not describe {top}")
        dimensions = (die[2] - die[0], die[3] - die[1])
        if any(abs(a - float(b)) > 0.001 for a, b in zip(dimensions, size.groups())):
            raise ValueError("routed abstract and producer die dimensions differ")
        views = {
            "layout": routed_dir / "ram.odb",
            "netlist": routed_dir / "ram.v",
            "sdc": routed_dir / "ram.sdc",
        }
        routed_def = routed_dir / "ram.def"
        limit = embedded_routing_limit("met5", routed_def)
    for path in views.values():
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"missing or empty DFFRAM view {path}")
    return {
        "name": top,
        "top": top,
        "mode": "macro",
        "pdk": pdk,
        "plugins": ["sipath_dffram"],
        **{key: str(path.resolve()) for key, path in views.items()},
        "die": die,
        "max_route_layer": limit,
        "supply_names": {"VDD": config["VDD_PIN"], "VSS": config["GND_PIN"]},
        "flow": [{"step": s} for s in ("dffram_density", "extract", "signoff")],
    }


def build_child(args):
    if not re.fullmatch(r"[1-9]\d*x[1-9]\d*", args.size):
        raise ValueError("expected a size in words x bits, such as 32x32")
    if args.word_rows and (args.pack_control_columns or args.balance_mux_rows):
        raise ValueError("--word-rows selects the placement strategy for this build")
    if args.banked_dual_read and args.variant != "1RW1R":
        raise ValueError("--banked-dual-read requires --variant 1RW1R")
    if args.propose_jumpers and args.antenna_feedback is None:
        raise ValueError("--propose-jumpers requires --antenna-feedback MULTIPLE")
    receiver_map = args.receiver_diode_map
    if receiver_map is not None:
        receiver_map = receiver_map.resolve()
        if not receiver_map.is_file():
            raise ValueError(f"missing receiver diode map {receiver_map}")
    root = args.dffram_root.resolve()
    pdk_root = args.pdk_root.resolve()
    inputs = ("models", "platforms", "librelane_plugin_dffram")
    if not (root / "dffram.py").is_file() or not all(
        (root / name).is_dir() for name in inputs
    ):
        raise ValueError(f"missing DFFRAM compiler sources under {root}")
    if not (pdk_root / args.pdk).is_dir():
        raise ValueError(f"missing {args.pdk} under {pdk_root}")

    # Each compiler job owns its build and products directories. Different
    # widths with the same word count share a master name in the compiler.
    work = args.workdir.resolve()
    work.mkdir(parents=True, exist_ok=False)
    for name in inputs:
        (work / name).symlink_to(root / name, target_is_directory=True)
    scl = "sky130_fd_sc_hd"
    command = [
        args.compiler_python,
        str(root / "dffram.py"),
        "--manual-pdk",
        "--pdk-root",
        str(pdk_root),
        "-p",
        args.pdk,
        "-s",
        scl,
        "--run-tag",
        "child",
        f"--{args.storage}",
    ]
    if args.pack_control_columns:
        command.append("--pack-control-columns")
    if args.compact_read_drivers:
        command.append("--compact-read-drivers")
    if args.balance_mux_rows:
        command.append("--balance-mux-rows")
    if args.word_rows:
        command.extend(["--word-rows", args.word_rows])
    if args.pin_placement is not None:
        command.extend(["--pin-placement", args.pin_placement])
    if args.antenna_feedback is not None:
        command.extend(["--antenna-feedback", str(args.antenna_feedback)])
    if receiver_map is not None:
        command.extend(["--receiver-diode-map", str(receiver_map)])
    if args.propose_jumpers:
        command.append("--propose-jumpers")
    if args.variant == "1RW1R":
        command.extend(["-v", "1RW1R"])
    if args.banked_dual_read:
        command.extend(["--banked-dual-read", "-c", "GRT_ADJUSTMENT=0"])
    if args.banked_dual_read or args.propose_jumpers:
        command.extend(["-c", "RT_MAX_LAYER=met4"])
    subprocess.run([*command, args.size], cwd=work, stdout=sys.stderr, check=True)
    words = args.size.split("x")[0]
    top = f"RAM{words}_1RW1R" if args.variant == "1RW1R" else f"RAM{words}"
    return (
        work
        / "build"
        / f"{args.pdk}-{scl}-{args.storage}"
        / top
        / "runs"
        / "child"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    existing = actions.add_parser("import", help="use a routed DFFRAM run")
    existing.add_argument(
        "run", type=Path, help="DFFRAM's build/.../runs/<tag> directory"
    )
    existing.add_argument(
        "--routed-dir", type=Path, help="separate DFFRAM common-router output directory"
    )
    build = actions.add_parser(
        "build", help="compile a RAM and emit its siPath child design"
    )
    build.add_argument("size", help="words x bits, such as 32x32")
    build.add_argument("workdir", type=Path, help="new directory for this compiler job")
    build.add_argument(
        "--dffram-root", type=Path, required=True, help="DFFRAM checkout"
    )
    build.add_argument(
        "--compiler-python",
        default=sys.executable,
        help="Python in the LibreLane environment",
    )
    build.add_argument(
        "--pdk-root",
        type=Path,
        default=os.environ.get("PDK_ROOT"),
        required=not os.environ.get("PDK_ROOT"),
    )
    build.add_argument("--pdk", choices=("sky130A", "sky130B"), default="sky130A")
    build.add_argument("--storage", choices=("latch", "dff"), default="latch")
    build.add_argument("--variant", choices=("1RW", "1RW1R"), default="1RW")
    build.add_argument("--banked-dual-read", action="store_true")
    build.add_argument("--pack-control-columns", action="store_true")
    build.add_argument("--compact-read-drivers", action="store_true")
    build.add_argument("--balance-mux-rows", action="store_true")
    build.add_argument("--word-rows", choices=("edge", "byte", "paired", "columns"))
    build.add_argument(
        "--pin-placement",
        choices=("ordered", "wirelength"),
        help="select macro pin placement in the DFFRAM compiler",
    )
    build.add_argument(
        "--antenna-feedback",
        type=antenna_multiple,
        metavar="MULTIPLE",
        help="audit the detailed route and write a receiver map above the given ratio",
    )
    build.add_argument(
        "--receiver-diode-map",
        type=Path,
        metavar="CSV",
        help="place receiver diodes using a net,pin CSV from a previous build",
    )
    build.add_argument(
        "--propose-jumpers",
        action="store_true",
        help="write a separate jumper candidate capped at met4 (requires --antenna-feedback)",
    )
    args = parser.parse_args()
    try:
        run = build_child(args) if args.action == "build" else args.run
        design = child_design(run, args.routed_dir if args.action == "import" else None)
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as e:
        parser.exit(1, f"{e}\n")
    yaml.safe_dump(design, sys.stdout, sort_keys=False)


if __name__ == "__main__":
    main()
