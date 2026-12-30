"""Build, reopen and fault-test the island in one KLayout Python runtime."""
from __future__ import annotations

import json
from pathlib import Path

from . import insert
from .layout import build
from .sky130 import EDGES, contracts, inputs, libraries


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


def generate(ref, root):
    import klayout.db as db
    from .verify import check
    cells = json.loads((root / "cells.json").read_text())
    path = root / "island.gds"
    build(ref, path, cells)
    return {"klayout_db": db.__version__, "connectivity": check(path, cells),
            "controls": controls(ref, root, path, cells)}


if __name__ == "__main__":
    import sys
    result = generate(Path(sys.argv[1]), Path.cwd())
    Path("geometry.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
