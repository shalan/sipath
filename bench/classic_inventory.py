"""Check the reviewed 3.1 setting inventory against a fresh GCD8 resolution."""
from __future__ import annotations

import csv
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

import flow_compare as flows
from sipath.classic import Importer


def probe(project, raw, key, value):
    if value is None:
        return "Unset"
    cfg = dict(raw)
    for name, alias in [("OPENROAD_THREADS", "ROUTING_CORES"), ("PDN_MULTILAYER", "FP_PDN_MULTILAYER")]:
        if key == name:
            cfg.pop(alias)
    cfg[key] = value
    path = project/"probe.json"
    path.write_text(json.dumps(cfg))
    result = Importer(path, project/"target.yaml").run()
    row = next(r for r in result["settings"] if r["key"] == key)
    return "Review" if result["errors"] else row["status"].capitalize()


def main():
    from librelane.flows.classic import Classic
    from sipath.toolchain import lock, pdk_release
    if version("librelane") != "3.1.0":
        raise ValueError("use the pinned Classic 3.1.0 release")
    root = Path(flows.pdk_root())
    if pdk_release(str(root/"sky130A")) != lock()["pdks"]["sky130"]["version"]:
        raise ValueError("install the locked SKY130 release")
    source = Path(flows.ROOT)/"docs/classic-3.1.csv"
    with source.open(newline="") as f:
        rows = list(csv.DictReader(f))
    w = flows.load_workload("gcd8")
    raw = dict(DESIGN_NAME=w["top"], VERILOG_FILES=["gcd8.v"], CLOCK_PORT=w["clock_port"],
               CLOCK_PERIOD=w["clock_period_ns"], PNR_SDC_FILE="constraints.sdc", SIGNOFF_SDC_FILE="constraints.sdc",
               FP_SIZING="relative", FP_CORE_UTIL=35, FP_ASPECT_RATIO=1.0, RT_MAX_LAYER="met4",
               FP_PDN_MULTILAYER=False, ROUTING_CORES=12, TOP_MARGIN_MULT=2, BOTTOM_MARGIN_MULT=2,
               LEFT_MARGIN_MULT=13, RIGHT_MARGIN_MULT=13)
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp)/"gcd8"
        flows.common_sdc(w, tmp)
        shutil.copyfile(w["rtl"][0], project/"gcd8.v")
        path = project/"config.json"
        path.write_text(json.dumps(raw))
        here = Path.cwd()
        try:
            os.chdir(project)
            flow = Classic(str(path), pdk="sky130A", scl="sky130_fd_sc_hd", pdk_root=str(root))
            resolved = json.loads(flow.config.dumps())
        finally:
            os.chdir(here)
        variables = {var.name for var in flow.get_all_config_variables()} | {"meta"}
        known = {r["key"] for r in rows}
        if variables != known or known != set(resolved) or len(known) != len(rows):
            raise ValueError(f"inventory drift, added {variables-known}, retired {known-variables}, "
                             f"resolution differs on {known.symmetric_difference(resolved)}")
        snapshot = project/"resolved.json"
        snapshot.write_text(json.dumps(resolved))
        result = Importer(path, project/"target.yaml", snapshot).run()
        if result["errors"] or sum(r["status"] == "mapped" for r in result["settings"]) != len(raw):
            raise ValueError(f"failed project migration {result['errors']}")
        drift = [r["key"] for r in rows if probe(project, raw, r["key"], resolved[r["key"]]) != r["probe"]]
        if drift:
            raise ValueError(f"review changed migration outcomes for {drift}")
        print(f"{len(known)} inventory entries checked, {len(raw)} explicit project settings mapped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
