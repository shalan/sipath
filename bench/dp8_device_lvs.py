"""Reduce DP8 full-device LVS to single masters from the installed PDK."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from sipath import lvs_full, pdk
from sipath.config import Config
from sipath.tools import klayout
from sipath.tools.openroad.session import find_openroad


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="new directory for inputs, extracted devices and comparisons")
    out = parser.parse_args().out.resolve()
    out.mkdir(parents=True)
    cfg = Config.load()
    runner = find_openroad(cfg)
    so = pdk.load("sky130A", runner).signoff
    names = ["sky130_fd_sc_hd__" + n for n in ("buf_2", "and2_1", "conb_1", "diode_2")]
    gds, = so["cell_gds"]
    lib, = so["lvs_full_cell_spice"]
    refs = {m[1]: m[0] for m in lvs_full.SUBCKT.finditer(Path(lib).read_text())}
    extract = out / "extract.py"
    extract.write_text("import pya\nly = pya.Layout()\nly.read(source)\n"
                       "for name in names.split(','):\n    ly.cell(name).write(name + '.gds')\n")
    runner.mount(str(out), gds)
    ctx = SimpleNamespace(runner=runner, config=cfg, dir=str(out))
    klayout.batch(ctx, str(extract), str(out / "extract.log"), {"source": gds, "names": ",".join(names)})
    results = {}
    for name in names:
        ref, info = lvs_full.prepare([refs[name]], device_prefix=so["device_prefix"], top=name,
                                     suffix=so["lvs_mos_suffix"])
        if problem := lvs_full.incomplete(info):
            raise ValueError(problem["reason"])
        variants = {"intact": ref}
        if "W=" in ref:
            variants["width_change"] = ref.replace("W=", "W=9", 1)
        results[name] = {}
        for tag, text in variants.items():
            case = out / (name + "-" + tag)
            case.mkdir()
            schematic = case / "reference.spice"
            schematic.write_text(text)
            row = lvs_full.run(runner, str(out / (name + ".gds")), name, str(schematic),
                               str(case), so["lvs_full_deck"], 2, so["lvs_full_options"], timeout=120)
            results[name][tag] = row
            print(name, tag, row["status"], flush=True)
            (out / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    return int(any(row["status"] != ("match" if tag == "intact" else "mismatch")
                   for pairs in results.values() for tag, row in pairs.items()))


if __name__ == "__main__":
    raise SystemExit(main())
