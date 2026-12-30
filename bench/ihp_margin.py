"""Reproduce the IHP GCD8 top-level margin controls and save the deck measurements."""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import subprocess
import sys

import yaml

MARGINS = (6, 7, 8, 9, 10, 12, 14, 16, 24, 40)
FAILURES = {6: {"AFil.g": 1, "M2.j": 1}, **{n: {"AFil.g": 1} for n in (7, 9, 12, 14)}}
INPUTS = ("gcd8.v", "gcd8.sdc", "ihp-sg13g2.drc", "sg13g2.lvs", "density.drc", "fill.json", "feol_fill.drc")
CORNERS = {"tt_nom", "ff_nom", "ss_nom"}


def design(margin):
    rtl = Path(__file__).resolve().parents[1] / "sipath/examples/rtl"
    return dict(name="gcd8", top="gcd8", mode="macro", pdk="ihp-sg13g2", rtl=[str(rtl / "gcd8.v")],
                sdc=str(rtl / "gcd8.sdc"), core_utilization=0.35, core_margin=float(margin), is_core=True)


def check(report, margin):
    d, timing = report["density"], report["timing"]
    expected = FAILURES.get(margin, {})
    corners = timing["corners"]
    if set(corners) != CORNERS or not all(math.isfinite(c[k]) and c[k] >= 0 for c in corners.values()
                                         for k in ("wns", "whs")):
        raise ValueError(f"{margin}: missing or failing timing corner")
    if (d["scope"] != "top level" or d["by_rule"] != expected or d["count"] != sum(expected.values())
            or report["pass"] is not (not expected) or report["failure_ids"] != (["density"] if expected else [])
            or report["drc"]["count"] or not report["lvs"]["match"] or report["antenna"]["violations"]
            or not timing["drv_clean"]):
        raise ValueError(f"{margin}: unexpected checks or density markers, inspect signoff.json")
    area = d["total_area_um2"]
    row = {"margin_um": margin, "die_um2": area, "activ_squares": report["feol_fill"]["shapes"]["1/22"]}
    for layer, rule in (("Activ", "AFil.g"), ("Metal2", "M2.j")):
        r = d["layers"][layer]
        if not (area > 0 and r["min"] == 0.35 and 0 <= r["density"] <= 1 and
                abs(r["area_um2"] - area * r["density"]) < 0.025 and
                (r["density"] < r["min"]) == (rule in expected)):
            raise ValueError(f"{margin}: inconsistent {layer} deck units or rule")
        row[layer + "_um2"] = r["area_um2"]
        row[layer + "_pct"] = f'{100*r["density"]:.4f}'
    row.update(setup_ns=f'{min(c["wns"] for c in corners.values()):.4f}',
               hold_ns=f'{min(c["whs"] for c in corners.values()):.4f}',
               verdict="+".join(sorted(expected)) or "pass")
    return row


def collect(root):
    rows, previous = [], None
    for margin in MARGINS:
        wd = root / f"m{margin}"
        g = json.loads((wd / "graph.json").read_text())
        s = json.loads((wd / "signoff/0/signoff.json").read_text())
        if yaml.safe_load((root / f"{margin}.yaml").read_text()) != design(margin):
            raise ValueError(f"wrong margin or GCD8 settings at {margin}")
        files = {Path(k).name: v for k, v in g["inputs"]["files"].items() if Path(k).name in INPUTS}
        prov = g["provenance"]
        binding = dict(platform=prov["platform"], image=prov["digest"], pdk=prov["pdk_release"]["version"],
                       threads=prov["threads"], input_fingerprints=files)
        if set(files) != set(INPUTS) or not all(files.values()) or (previous and binding != previous):
            raise ValueError("missing or changed tool, PDK, deck, fill or design inputs")
        previous = binding
        if not all(Path(s[key]["report"]).stat().st_size for key in ("density", "drc", "lvs")):
            raise ValueError(f"{margin}: missing deck reports")
        rows.append(check(s, margin))
    with (root / "measurements.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    (root / "inputs.json").write_text(json.dumps(previous, indent=2, sort_keys=True) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--collect", action="store_true", help="validate a completed sweep without rerunning it")
    args = parser.parse_args()
    root = args.output.resolve()
    if not args.collect:
        root.mkdir(parents=True)
        for margin in MARGINS:
            config = root / f"{margin}.yaml"
            config.write_text(yaml.safe_dump(design(margin)))
            with (root / f"{margin}.log").open("w") as log:
                run = subprocess.run([sys.executable, "-m", "sipath", "run", str(config), str(root / f"m{margin}")],
                                     stdout=log, stderr=subprocess.STDOUT)
            if run.returncode != int(margin in FAILURES):
                raise SystemExit(f"unexpected exit at {margin} um, see {log.name}")
    collect(root)
    print(root / "measurements.csv")


if __name__ == "__main__":
    main()
