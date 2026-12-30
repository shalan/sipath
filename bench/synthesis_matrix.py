"""Compare mapped and globally placed netlists with one independent SKY130 slow-corner judge.

See bench/synth/README.md for the pinned environment. The legacy row replays
the older *settings* in the same driver. It is not an older toolchain run.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import subprocess
import sys

import flow_compare as flows
import synth_bench

ROOT = Path(flows.ROOT)
DESIGNS = ("gcd8", "aes", "zx16_core_ahb", "mul32_mac")
LEGACY = dict(SYNTH_STRATEGY="AREA 0", SYNTH_ARITH_TREE=False, SYNTH_MUL_BOOTH=False)
CURRENT = dict(SYNTH_STRATEGY="DELAY 4", SYNTH_ARITH_TREE=True, SYNTH_MUL_BOOTH=True)
RECIPES = {"classic-baseline": LEGACY, "classic-current": CURRENT,
           "classic-slow": {**CURRENT, "SYNTH_CORNER": "nom_ss_100C_1v60"},
           # the best slack of the nine strategies on every design here, mapped at the slow corner as SiPath is
           "classic-best": {**CURRENT, "SYNTH_STRATEGY": "AREA 3", "SYNTH_CORNER": "nom_ss_100C_1v60"},
           "classic-no-tree": {**CURRENT, "SYNTH_ARITH_TREE": False},
           "classic-no-booth": {**CURRENT, "SYNTH_MUL_BOOTH": False}, "sipath": {}}
TOOLS = {"librelane": "3.1.0", "pyosys": "0.72", "lln-openroad": "26.4.post5"}
SCL = "sky130_fd_sc_hd"
LIB = f"lib/{SCL}__ss_100C_1v60.lib"
# Fixed before the run. Never resize the floorplan to suit a recipe's netlist.
PLACEMENT = {
    "gcd8": {"core_side_um": 68, "density": 0.60},
    "aes": {"core_side_um": 452, "density": 0.70},
    "zx16_core_ahb": {"core_side_um": 215, "density": 0.70},
    "mul32_mac": {"core_side_um": 372, "density": 0.70},
}
JUDGE = """
set root $::env(MATRIX_LIB)
read_lef $root/techlef/sky130_fd_sc_hd__nom.tlef
read_lef $root/lef/sky130_fd_sc_hd.lef
read_liberty $root/lib/sky130_fd_sc_hd__ss_100C_1v60.lib
read_verilog $::env(MATRIX_NETLIST)
link_design $::env(MATRIX_TOP)
read_sdc $::env(MATRIX_SDC)
if {[llength [get_clocks $::env(MATRIX_CLOCK)]] != 1} { error "missing benchmark clock" }
proc measure {stage} {
    puts "$stage [get_property [get_clocks $::env(MATRIX_CLOCK)] period] [llength [[ord::get_db_block] getInsts]] [expr {1e12*[rsz::design_area]}] [sta::worst_slack -max] [sta::total_negative_slack -max]"
}
measure MATRIX
set side $::env(MATRIX_SIDE)
initialize_floorplan -die_area "0 0 [expr {$side+12}] [expr {$side+12}]" -core_area "6 6 [expr {$side+6}] [expr {$side+6}]" -site unithd
make_tracks
place_pins -hor_layers met3 -ver_layers met2
global_placement -density $::env(MATRIX_DENSITY)
set_wire_rc -signal -layer met2
set_wire_rc -clock -layer met3
estimate_parasitics -placement
measure PLACED
"""
# Append only after the second observation. The original judge and its
# digest remain identical for the default two-stage experiment.
REPAIR = """
# The same resizing and buffering exclusions apply to every producer.
foreach pattern $::env(MATRIX_DONT_USE) {
    foreach cell [get_lib_cells -quiet */$pattern] { set_dont_use $cell }
}
foreach cell [get_lib_cells */*] {
    if {[[ord::get_db] findMaster [get_name $cell]] eq "NULL"} { set_dont_use $cell }
}
repair_design
estimate_parasitics -placement
repair_timing -setup -repair_tns 100
detailed_placement
check_placement -verbose
estimate_parasitics -placement
measure REPAIRED
# Count at the final placement, after setup repair can introduce new violations.
puts "REPAIRED_DRV [sta::max_slew_violation_count] [sta::max_capacitance_violation_count] [sta::max_fanout_violation_count]"
report_check_types -max_slew -max_capacitance -max_fanout -violators -no_line_splits -digits 6 > repaired.rpt
"""
DRV_KEYS = ("drv_slew", "drv_cap", "drv_fanout")


def workload(name, out):
    if name in ("gcd8", "aes"):
        w = flows.load_workload(name)
        w["sdc"] = flows.common_sdc(w, str(out))
        return w
    e = next(e for e in synth_bench.manifest() if e["name"] == name)
    root = Path(synth_bench.BENCH)
    if name == "zx16_core_ahb":
        rev = subprocess.check_output(["git", "-C", root/"external/zx16", "rev-parse", "HEAD"], text=True)
        if (rev.strip() != "64839e48ade02ac83e86b4ccadbfbd16e6900785" or
                subprocess.check_output(["git", "-C", root/"external/zx16", "status", "--porcelain", "--", "rtl"])):
            raise ValueError("fetch the pinned ZX16 revision")
    return dict(name=name, top=e["top"], rtl=[str(root/f) for f in e["files"]], sdc=str(root/e["sdc"]),
                clock_port=e["clock"], clock_period_ns=e["period_ps"]/1000)


def run(cmd, folder, label, env=None):
    with (folder/f"{label}.log").open("w") as log:
        subprocess.run(cmd, cwd=folder, env=env, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=900)


def classic(w, recipe, folder, pdk, row):
    conf = dict(DESIGN_NAME=w["top"], VERILOG_FILES=w["rtl"], CLOCK_PORT=w["clock_port"],
                CLOCK_PERIOD=w["clock_period_ns"], PNR_SDC_FILE=w["sdc"], SIGNOFF_SDC_FILE=w["sdc"],
                **RECIPES[recipe])
    (folder/"config.json").write_text(json.dumps(conf, indent=2))
    run([sys.executable, "-m", "librelane", "--manual-pdk", "--pdk-root", str(pdk), "--pdk", "sky130A",
         "--scl", SCL, "--only", "Yosys.Synthesis", "--run-tag", "matrix", "config.json"], folder, "map")
    result = folder/"runs/matrix"
    resolved = json.loads((result/"resolved.json").read_text())
    row["settings"] = {k: resolved[k] for k in (*CURRENT, "SYNTH_ABC_NEW", "SYNTH_ABC_USE_MFS")}
    if any(resolved[k] != v for k, v in RECIPES[recipe].items()):
        raise ValueError("effective synthesis options differ from requested options")
    row["settings"]["map_corner"] = resolved["SYNTH_CORNER"] or resolved["DEFAULT_CORNER"]
    row["scripts"] = {p.name: flows.sha256(p) for p in result.glob("*-yosys-synthesis/*.abc")}
    return result/"final/nl"/(w["top"]+".nl.v")


def sipath(w, folder, row):
    from sipath import designfile
    from sipath.config import Config
    cfg = Config.load()
    if cfg.runtime != "docker" or cfg.image != flows.tools_image(cfg.platform):
        raise ValueError("use the qualified SiPath Docker image")
    row["image"] = cfg.image
    row["producer_tools"] = flows.tool_versions("sipath")
    data = dict(name=w["name"], top=w["top"], sdc=w["sdc"], rtl=w["rtl"], mode="macro", pdk="sky130A", core_utilization=0.35)
    d = designfile.design_from_dict(data, str(folder))
    f = designfile.run(d, str(folder/"run"), flow_steps=[{"step": "synth", "variants": [{"equiv": "off"}]}])
    a = f.steps["synth"].selected
    from sipath.synth import map_corner
    row["scripts"] = {p.name: flows.sha256(p) for p in (folder/"run/synth/0/abc").glob("*/*.abc")}
    row["settings"] = dict(equiv=a.params.get("equiv"), abc_recipe=a.metrics.get("abc_recipe"), synth_opts=a.params.get("synth_opts", []),
                           abc_sweep=a.params.get("abc_sweep") or "auto",
                           map_corner=map_corner(f.pdk, a.params.get("map_corner")).name)
    return Path(a.outputs["netlist"])


def measurement(log, expected, stage="MATRIX"):
    records = [line.split()[1:] for line in log.splitlines() if line.startswith(stage + " ")]
    if len(records) != 1:
        raise ValueError(f"expected exactly one {stage} STA measurement")
    period, cells, area, wns, tns = map(float, records[0])
    if (not 0 < period < math.inf or not math.isclose(period, expected, abs_tol=1e-5)
            or not cells.is_integer() or cells <= 0
            or not 0 < area < 1e15 or not abs(wns) < 1e9 or not -1e15 < tns <= 0):
        raise ValueError("invalid or unconstrained STA measurement")
    return dict(period_ns=period, cells=int(cells), area_um2=round(area, 3),
                setup_slack_ns=round(wns, 5), tns_ns=round(tns, 5))


def electrical_counts(log):
    """Require all three OpenSTA counters, including explicit zeros."""
    records = [fields[1:] for fields in map(str.split, log.splitlines()) if fields[:1] == ["REPAIRED_DRV"]]
    if len(records) != 1 or len(records[0]) != len(DRV_KEYS) or not all(
            value.isascii() and value.isdecimal() for value in records[0]):
        raise ValueError("expected one REPAIRED_DRV measurement with three nonnegative integers")
    return dict(zip(DRV_KEYS, map(int, records[0])))


def comparison_table(rows):
    """Use the same ordering and precision in the run directory and in the README."""
    lines = ["| Design | Recipe | Period (ns) | Setup (ns) | TNS (ns) | Cell area (µm²) |",
             "|---|---|---:|---:|---:|---:|"]
    for row in rows:
        label = f"| {row['design']} | {row['recipe']} |"
        if row["status"] != "measured":
            lines.append(f"{label} — | failed | — | — |")
            continue
        values = [f"{row[k]:{fmt}} → {row['placed'][k]:{fmt}}" for k, fmt in
                  (("setup_slack_ns", "+.3f"), ("tns_ns", ".2f"), ("area_um2", ",.0f"))]
        lines.append(f"{label} {row['period_ns']:g} | " + " | ".join(values) + " |")
    return "\n".join(lines)


def repair_table(rows):
    """Show the cost as well as the timing effect of repair."""
    lines = ["| Design | Recipe | Setup (ns) | TNS (ns) | Cells | Cell area (µm²) | Final slew/cap/fanout |",
             "|---|---|---:|---:|---:|---:|---:|"]
    for row in rows:
        label = f"| {row['design']} | {row['recipe']} |"
        if row["status"] != "measured":
            lines.append(f"{label} failed | — | — | — | — |")
            continue
        values = [f"{row['placed'][k]:{fmt}} → {row['repaired'][k]:{fmt}}" for k, fmt in
                  (("setup_slack_ns", "+.3f"), ("tns_ns", ".2f"), ("cells", ",d"), ("area_um2", ",.0f"))]
        values.append("/".join(str(row["repaired"][key]) for key in DRV_KEYS))
        lines.append(f"{label} " + " | ".join(values) + " |")
    return "\n".join(lines)


def judge(row, folder, env, period, repair):
    """Record completed stages in order, including on a later OpenROAD failure."""
    (folder/"judge.tcl").write_text(JUDGE + (REPAIR if repair else ""))
    failure = None
    try:
        run([str(Path(sys.executable).parent/"openroad"), "-no_init", "-no_splash", "-threads", "2",
             "-exit", "judge.tcl"], folder, "judge", env)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        failure = exc
    log = (folder/"judge.log").read_text(errors="replace")
    try:
        row.update(measurement(log, period))
        row["placed"] = measurement(log, period, "PLACED")
        if repair:
            row["repaired"] = measurement(log, period, "REPAIRED")
            row["repaired"].update(electrical_counts(log))
    except ValueError:
        if failure is None:
            raise
    if failure is not None:
        raise failure


def main():
    from sipath.toolchain import lock, pdk_release
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--designs", nargs="+", choices=DESIGNS, default=DESIGNS)
    parser.add_argument("--recipes", nargs="+", choices=RECIPES, default=list(RECIPES))
    parser.add_argument("--repair", action="store_true",
                        help="also measure timing, area and residual electrical violations after repair and legalization")
    args = parser.parse_args()
    tools = {name: version(name) for name in TOOLS}
    if tools != TOOLS:
        parser.error(f"expected {TOOLS}, found {tools}")
    if len(set(args.recipes)) != len(args.recipes) or len(set(args.designs)) != len(args.designs):
        parser.error("duplicate design or recipe")
    pdk = Path(flows.pdk_root())
    rev = pdk_release(str(pdk/"sky130A"))
    if rev != lock()["pdks"]["sky130"]["version"]:
        parser.error("install the locked SKY130 release")
    lib = pdk/"sky130A/libs.ref"/SCL
    policy = {}
    script = JUDGE
    if args.repair:
        from sipath.pdk import load
        profile = load("sky130A", pdk_root=str(pdk))
        policy["repair_dont_use"] = sorted(set(profile.dont_use) | set(profile.exclude))
        script += REPAIR
    out = args.out.resolve()
    if out.exists():
        parser.error("choose a new results directory")
    out.mkdir(parents=True)
    rows = []
    for name in args.designs:
        for recipe in args.recipes:
            folder = out/name/recipe
            folder.mkdir(parents=True)
            row = dict(design=name, recipe=recipe, requested=RECIPES[recipe], status="failed")
            rows.append(row)
            row["floorplan"] = PLACEMENT[name]
            try:
                w = workload(name, out)
                inputs = [*w["rtl"], w["sdc"], lib/LIB]
                row["inputs"] = {Path(p).name: flows.sha256(p) for p in inputs}
                if None in row["inputs"].values():
                    raise ValueError("missing input")
                net = sipath(w, folder, row) if recipe == "sipath" else classic(w, recipe, folder, pdk, row)
                row["netlist"] = flows.sha256(net)
                if not row["netlist"]:
                    raise ValueError("missing mapped netlist")
                env = dict(os.environ, MATRIX_LIB=str(lib), MATRIX_TOP=w["top"], MATRIX_NETLIST=str(net),
                           MATRIX_SDC=w["sdc"], MATRIX_CLOCK=w["clock_port"],
                           MATRIX_SIDE=str(row["floorplan"]["core_side_um"]),
                           MATRIX_DENSITY=str(row["floorplan"]["density"]))
                if args.repair:
                    env["MATRIX_DONT_USE"] = " ".join(policy["repair_dont_use"])
                judge(row, folder, env, w["clock_period_ns"], args.repair)
                row["status"] = "measured"
            except Exception as exc:
                row["error"] = str(exc)
            print(name, recipe, row["status"], row.get("error", row.get("setup_slack_ns")), flush=True)
            report = dict(tools=tools, pdk=rev, corner="ss_100C_1v60", judge_sha256=hashlib.sha256(script.encode()).hexdigest(),
                          results=rows, **policy)
            (out/"matrix.json").write_text(json.dumps(report, indent=2)+"\n")
    (out/"matrix.md").write_text(comparison_table(rows)+"\n")
    if args.repair:
        (out/"repair.md").write_text(repair_table(rows)+"\n")
    return int(any(row["status"] != "measured" for row in rows))


if __name__ == "__main__":
    sys.exit(main())
