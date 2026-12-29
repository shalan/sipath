"""Qualify an installed GCD8 quickstart run outside the checkout."""
from __future__ import annotations

import argparse
from collections import Counter
from fnmatch import fnmatchcase
from importlib.metadata import version
import json
import math
from pathlib import Path
import platform
import re
import sys

import sipath
from sipath.quickstart import VERSIONS, technology


def verify(folder):
    result = json.loads((folder / "summary.json").read_text())
    profile, release = technology(False)
    if (result["design"] != "gcd8" or result["stage"] != "placement" or result["signoff"] is not False
            or result["pdk_revision"] != release or result["corner"] != profile.typical().name
            or result["tools"] != VERSIONS or any(version(pkg) != pin for pkg, pin in VERSIONS.items())):
        raise ValueError("unexpected quickstart provenance")
    if result["cells"] <= 0 or not all(math.isfinite(result[key]) and abs(result[key]) < 1e12
                                       for key in ("worst_setup_ns", "worst_hold_ns")):
        raise ValueError("missing constrained timing or cells")

    mapped = (folder / "gcd8.mapped.v").read_text()
    masters = re.findall(r"^\s*(sky130_\w+)\s+\S+\s*\(", mapped, re.M)
    placed = (folder / "gcd8.placed.def").read_text()
    components = re.search(r"^COMPONENTS\s+(\d+)\s*;(.*?)^END COMPONENTS", placed, re.S | re.M)
    if not components or "DESIGN gcd8 ;" not in placed or int(components[1]) != result["cells"]:
        raise ValueError("missing GCD8 components")
    locations = re.findall(r"^\s*-\s+\S+\s+(\S+)\s+\+ PLACED\s+\(", components[2], re.M)
    if len(masters) != result["cells"] or Counter(masters) != Counter(locations):
        raise ValueError("mapped and placed cells disagree")
    excluded = [*profile.dont_use, *profile.exclude]
    bad = sorted(m for m in set(masters) if any(fnmatchcase(m, pat) for pat in excluded))
    if bad:
        raise ValueError(f"excluded cells in the mapped design {bad}")
    print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("machine", choices=("aarch64", "x86_64"))
    args = parser.parse_args()
    host = dict(system=platform.system(), machine=platform.machine(), python=platform.python_version(),
                distribution=version("sipath"), ciel=version("ciel"), module=sipath.__file__)
    print(json.dumps(host, indent=2))
    if host["system"] != "Linux" or host["machine"] != args.machine or sys.version_info[:2] != (3, 12):
        raise ValueError("unexpected runner or Python version")
    if Path(sipath.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("running from the source tree")
    verify(args.directory)


if __name__ == "__main__":
    main()
