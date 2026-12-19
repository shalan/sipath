"""SiPath, ORFS and LibreLane Classic on one workload, judged by the same checks (#113).

    python3 bench/flow_compare.py WORKLOAD [--flows sipath,orfs,librelane] [--config default|tuned]
        [--repeat N] [--cpus 12] [--memory 24g] [--timeout S] [--out DIR] [--judge-only [--run N,...]]

WORKLOAD is a name under bench/workloads (gcd8, aes) or a workload.yaml. Every
flow gets the same inputs and settings (RTL, SDC, core utilization, aspect,
core margin, top routing layer, chip core or embedded macro); ``--config tuned``
adds what the workload lists for each flow under ``tuned``. Each run is one
container (SiPath: its attempts' containers) on the same native platform, with
the same CPU and memory limits and wall-time budget:

* SiPath: ``sipath run`` on a generated design file (the reference flow with
  signoff) in the locked SiPath tools image;
* ORFS: ``make`` with a generated config.mk in the same image (its
  OpenROAD-flow-scripts tree and tools at the same commit), natively;
* LibreLane Classic: ``librelane`` in the locked LibreLane image
  (``images.librelane_arm64``) with a generated config, on the same PDK tree.

Each flow's final layout (its routed OpenROAD database and final netlist) is
then judged by one SiPath run starting from it (design ``layout``; steps
``extract`` and ``signoff``, not failing the run): OpenRCX extraction at every
corner, the PDK's KLayout DRC, KLayout LVS and Magic/Netgen LVS, antennas,
setup, hold and DRV on all nine corners, annotation. A run passes when the
judge's required checks pass with either LVS engine matching (the KLayout deck
cannot pair a few cells, sipath/pdks/sky130/lvs_exclude_*.cells; Netgen can);
a flow finishing is not a pass. Excluded cells a layout uses are waived in the
judge and recorded.

Each run writes ``<out>/<workload>/<config>/<flow>.<n>/record.json``, where
``n`` is the next number free for that flow: a rerun adds a run and never
replaces one, so a failed run stays in the scorecard (delete its directory to
drop it). ``--judge-only`` judges recorded runs again in place: every run of
each flow, or those ``--run`` names. The record holds the
workload, flow, configuration and budget; images, tool versions and the PDK
release; the SHA-256 of every input and of the final GDS, database and
netlist; the flow's wall time and exit status (a timeout or a missing layout
is a failed run); and the judge's verdict with DRC, both LVS results,
antennas, worst setup and hold over the corners, DRV counts, cell area,
routed wirelength and the vectorless power estimate. ``bench/flow_compare.py
--summary`` separates the layout pass count from producer exits and proof
scope. The two producer columns list all repeats in the same order.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from sipath.toolchain import image as _locked, lock  # noqa: E402

FLOWS = ("sipath", "orfs", "librelane")
WORKLOADS = os.path.join(ROOT, "bench", "workloads")
ORFS_FLOW = "/OpenROAD-flow-scripts/flow"
# Keep the common comparison independent of the general macro defaults.
# The two LVS engines are alternatives, so evaluate their disjunction here.
JUDGE_POLICY = "sky130A-layout-v2"
JUDGE_REQUIRED = ["drc", "density", "antenna", "setup", "hold", "drv", "annotation", "unconstrained"]
JUDGE_CHECKS = [*JUDGE_REQUIRED, "lvs", "lvs_netgen"]


def sha256(path: str | None) -> str | None:
    if not path or not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_workload(arg: str) -> dict:
    import yaml
    path = arg if arg.endswith((".yaml", ".yml")) else os.path.join(WORKLOADS, arg, "workload.yaml")
    with open(path) as f:
        w = yaml.safe_load(f)
    here = os.path.dirname(os.path.abspath(path))
    w["path"] = os.path.abspath(path)
    w["rtl"] = [os.path.normpath(os.path.join(here, p)) for p in w["rtl"]]
    w["sdc_source"] = w["sdc"] = os.path.normpath(os.path.join(here, w["sdc"]))
    tuned = w.setdefault("tuned", {})
    if "FASTROUTE_TCL" in tuned.get("orfs", {}):
        tuned["orfs"]["FASTROUTE_TCL"] = os.path.normpath(os.path.join(here, tuned["orfs"]["FASTROUTE_TCL"]))
    return w


def with_clock_period(text: str, period: float, source: str, variable: str | None = None) -> str:
    """Override a workload-named, numeric Tcl setting. The judge evaluates the actual clocks."""
    if variable is None:
        return text
    if not isinstance(variable, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", variable):
        raise SystemExit(f"{source}: invalid clock_period_variable {variable!r}")
    number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
    line = re.compile(rf"^([ \t]*set[ \t]+{variable}[ \t]+){number}(?=[ \t]*(?:;[ \t]*(?:#[^\n]*)?)?\r?$)", re.M)
    result, count = line.subn(lambda m: f"{m[1]}{period:g}", text)
    if count != 1:
        raise SystemExit(f"{source}: clock_period_variable {variable!r} needs exactly one standalone numeric "
                         f"set command (found {count})")
    return result


CLOCK_TOLERANCE_NS = 1e-4


def clock_check(clocks, port: str, period_ns: float) -> dict:
    """The workload's primary clock as the judge's signoff evaluated the SDC (``signoff.json`` timing.sdc.clocks):
    exactly one clock sourced on the workload's clock port, at its period. Rewriting ``set clk_period`` proves
    nothing by itself: an SDC can set the variable and declare its clock with a literal period (#125). Virtual
    clocks (the I/O clock of ORFS's aes SDC) and clocks on other pins are recorded, not judged."""
    res = {"port": port, "target_period_ns": period_ns}
    if not clocks:
        return {**res, "problem": "the signoff recorded no evaluated clocks"}
    on = [c for c in clocks if any(src.get("port") and src.get("name") == port for src in c.get("sources", []))]
    res["clocks"] = [{"name": c["name"], "period_ns": c["period_ns"]} for c in on]
    res["others"] = [{"name": c["name"], "period_ns": c["period_ns"],
                      "sources": [src["name"] for src in c.get("sources", [])]} for c in clocks if c not in on]
    if not on:
        res["problem"] = f"no clock on port {port}"
    elif len(on) > 1:
        res["problem"] = f"{len(on)} clocks on port {port}: " + ", ".join(f"{c['name']} {c['period_ns']:g} ns" for c in on)
    elif abs(on[0]["period_ns"] - period_ns) > CLOCK_TOLERANCE_NS:
        res["problem"] = (f"clock {on[0]['name']} on port {port} has a period of {on[0]['period_ns']:g} ns; "
                          f"the workload's is {period_ns:g} ns")
    else:
        res["effective"] = {"name": on[0]["name"], "period_ns": on[0]["period_ns"]}
    return res


def common_sdc(w: dict, out: str) -> str:
    """The SDC every flow and the judge read: the workload's, plus the design-rule limits of the PDK's reference
    configuration (open_pdks libs.tech/openlane/<scl>/config.tcl: MAX_TRANSITION_CONSTRAINT 0.75 ns,
    MAX_FANOUT_CONSTRAINT 10), which SiPath and LibreLane apply on their own and ORFS's platform does not; with
    them in the SDC every flow repairs toward the limits the judge checks."""
    limits = w.get("limits") or {}
    path = os.path.join(out, w["name"], "constraints.sdc")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(w["sdc_source"]) as f:
        text = f.read()
    text = with_clock_period(text, w["clock_period_ns"], w["sdc_source"], w.get("clock_period_variable"))
    if not text.endswith("\n"):
        text += "\n"
    text += "# design-rule limits of the PDK's reference configuration, added for every flow (bench/flow_compare.py)\n"
    if limits.get("max_transition_ns") is not None:
        text += f"set_max_transition {limits['max_transition_ns']} [current_design]\n"
    if limits.get("max_fanout") is not None:
        text += f"set_max_fanout {limits['max_fanout']} [current_design]\n"
    with open(path, "w") as f:
        f.write(text)
    return path


def tools_image(plat: str) -> str:
    """The locked SiPath tools image's child for ``plat`` (the one every SiPath run uses by default)."""
    from sipath.toolchain import qualified_record
    rec = qualified_record(lock()["images"]["sipath"], plat)
    if not rec:
        raise SystemExit(f"no qualified SiPath tools image for {plat} in sipath/toolchain.json")
    return rec["image"]


def pdk_root() -> str:
    """The directory holding the real sky130A tree (a ciel version directory): LibreLane's --pdk-root."""
    from sipath.pdk import load
    tree = os.path.realpath(os.path.dirname(load("sky130A").tech_lef))
    while os.path.basename(tree) != "sky130A":
        tree = os.path.dirname(tree)
    return os.path.dirname(tree)


def docker_run(image: str, plat: str, args: list[str], mounts: list[str], log: str, budget: dict,
               env: dict | None = None) -> tuple[int, float, bool]:
    """One container with the run's CPU and memory limits; (exit status, wall seconds, timed out)."""
    name = f"sipath-bench-{os.getpid()}-{int(time.time() * 1000)}"
    cmd = ["docker", "run", "--rm", "--name", name, "--pull", "never", "--platform", plat,
           "--cpus", str(budget["cpus"]), "--memory", budget["memory"], "-e", "HOME=/tmp"]
    if sys.platform.startswith("linux"):
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
    for k, v in (env or {}).items():
        cmd += ["-e", f"{k}={v}"]
    for m in sorted(set(mounts)):
        cmd += ["-v", f"{m}:{m}" + (":ro" if m.startswith(os.path.expanduser("~/.ciel")) else "")]
    cmd += [image, *args]
    t0 = time.time()
    with open(log, "w") as f:
        p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT)
        try:
            rc = p.wait(timeout=budget["timeout"])
            return rc, round(time.time() - t0, 1), False
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "kill", name], capture_output=True)
            p.wait()
            return -1, round(time.time() - t0, 1), True


# ------------------------------------------------------------------- flows
def lib_margins(margin_um: float) -> dict:
    """LibreLane's core margins are multiples of the row height (2.72 um) and the site width (0.46 um)."""
    return {"TOP_MARGIN_MULT": max(1, round(margin_um / 2.72)), "BOTTOM_MARGIN_MULT": max(1, round(margin_um / 2.72)),
            "LEFT_MARGIN_MULT": max(1, round(margin_um / 0.46)), "RIGHT_MARGIN_MULT": max(1, round(margin_um / 0.46))}


def run_sipath(w: dict, cfg: str, d: str, budget: dict, plat: str) -> dict:
    import yaml
    from sipath.scheduler import run_chain
    from sipath.verdict import _modifies
    design = {"name": w["name"], "top": w["top"], "mode": "macro", "pdk": "sky130A", "rtl": w["rtl"], "sdc": w["sdc"],
              "core_utilization": w["core_utilization"], "aspect_ratio": w.get("aspect_ratio", 1.0),
              "core_margin": w["core_margin_um"], "is_core": w["is_core"], "max_route_layer": w["max_route_layer"]}
    # the reference flow; its signoff reports without failing the run, so a failed signoff still leaves the
    # layout for the judge (SiPath's own verdict is recorded beside the judge's)
    if cfg == "tuned":
        design.update(w["tuned"].get("sipath", {}))
    defaults = dict(design.get("step_defaults") or {})
    defaults["signoff"] = {"fail_on_violation": False, **defaults.get("signoff", {})}
    if "equiv_reset" in w:
        defaults["synth"] = {**defaults.get("synth", {}), "equiv_reset": w["equiv_reset"]}
    design["step_defaults"] = defaults
    path = os.path.join(d, "design.yaml")
    with open(path, "w") as f:
        yaml.safe_dump(design, f, sort_keys=False)
    env = {k: v for k, v in os.environ.items() if not k.startswith("SIPATH_")}
    env.update(SIPATH_RUNTIME="docker", SIPATH_PLATFORM=plat, SIPATH_THREADS=str(budget["cpus"]),
               SIPATH_CPUS=str(budget["cpus"]), SIPATH_MEMORY=budget["memory"], SIPATH_BUDGET=str(budget["timeout"]))
    run = os.path.join(d, "run")
    t0 = time.time()
    with open(os.path.join(d, "flow.log"), "w") as f:
        p = subprocess.Popen([sys.executable, "-m", "sipath", "run", path, run], cwd=ROOT, env=env, stdout=f,
                             stderr=subprocess.STDOUT)
        try:
            rc, timed_out = p.wait(timeout=budget["timeout"] + 300), False  # its own budget stops it first
        except subprocess.TimeoutExpired:
            p.kill()
            rc, timed_out = -1, True
    wall = round(time.time() - t0, 1)
    gds = odb = netlist = verdict = proof = None
    try:
        with open(os.path.join(run, "graph.json")) as f:
            g = json.load(f)
        verdict = g.get("verification")
        att = g["attempts"] if isinstance(g["attempts"], list) else list(g["attempts"].values())
        chain = list(reversed(run_chain({**g, "attempts": att})))
        sy = next((a for a in chain if (a.get("outputs") or {}).get("equiv")), None)
        if sy:
            eq = sy["outputs"]["equiv"]
            method = eq.get("method") or ("bounded" if "depth" in eq else None)
            proof = {"attempt": sy["id"], "method": method, "result": eq["result"],
                     "reset": eq.get("reset", (eq.get("base") or {}).get("reset"))}
            # Keep the evidence the table needs to validate a multi-clock
            # bound. The layout judge cannot establish the producer's proof.
            proof.update({k: eq[k] for k in ("clocks", "depth", "samples") if k in eq})
            check = ((verdict or {}).get("checks") or {}).get("equivalence") or {}
            if check.get("attempt") == sy["id"] and check.get("status"):
                proof["status"] = check["status"]
        for a in chain:
            out = a.get("outputs") or {}
            if out.get("gds") and out.get("signoff"):
                gds, odb, netlist = out["gds"], a.get("checkpoint"), out.get("verilog")
                break
            if _modifies(a):
                break
    except (OSError, ValueError, KeyError):
        pass
    return {"exit": rc, "wall_s": wall, "timed_out": timed_out, "image": tools_image(plat),
            "gds": gds, "odb": odb, "netlist": netlist, "config_file": path,
            "own_verdict": verdict, "equivalence": proof}


def run_orfs(w: dict, cfg: str, d: str, budget: dict, plat: str) -> dict:
    keys = {"DESIGN_NAME": w["top"], "DESIGN_NICKNAME": w["name"], "PLATFORM": "sky130hd",
            "VERILOG_FILES": " ".join(w["rtl"]), "SDC_FILE": w["sdc"],
            "CORE_UTILIZATION": round(w["core_utilization"] * 100), "CORE_ASPECT_RATIO": w.get("aspect_ratio", 1.0),
            "CORE_MARGIN": w["core_margin_um"], "MAX_ROUTING_LAYER": w["max_route_layer"],
            "NUM_CORES": budget["cpus"]}
    if cfg == "tuned":
        keys.update(w["tuned"].get("orfs", {}))
    path = os.path.join(d, "config.mk")
    with open(path, "w") as f:
        f.write("".join(f"export {k} = {v}\n" for k, v in keys.items()))
    image = tools_image(plat)
    work = os.path.join(d, "orfs")
    mounts = [d, *{os.path.dirname(p) for p in w["rtl"] + [w["sdc"]]}]
    if keys.get("FASTROUTE_TCL"):
        mounts.append(os.path.dirname(keys["FASTROUTE_TCL"]))
    rc, wall, to = docker_run(image, plat, ["bash", "-c", f"cd {ORFS_FLOW} && make DESIGN_CONFIG={path} "
                                                           f"WORK_HOME={work}"], mounts, os.path.join(d, "flow.log"),
                              budget)
    res = os.path.join(work, "results", "sky130hd", w["name"], "base")
    return {"exit": rc, "wall_s": wall, "timed_out": to, "image": image, "gds": os.path.join(res, "6_final.gds"),
            "odb": os.path.join(res, "6_final.odb"), "netlist": os.path.join(res, "6_final.v"), "config_file": path}


def run_librelane(w: dict, cfg: str, d: str, budget: dict, plat: str) -> dict:
    root = pdk_root()
    conf = {"DESIGN_NAME": w["top"], "VERILOG_FILES": w["rtl"], "CLOCK_PORT": w["clock_port"],
            "CLOCK_PERIOD": w["clock_period_ns"], "PNR_SDC_FILE": w["sdc"], "SIGNOFF_SDC_FILE": w["sdc"],
            "FP_SIZING": "relative", "FP_CORE_UTIL": round(w["core_utilization"] * 100),
            "FP_ASPECT_RATIO": w.get("aspect_ratio", 1.0), "RT_MAX_LAYER": w["max_route_layer"],
            "FP_PDN_MULTILAYER": bool(w["is_core"]), "ROUTING_CORES": budget["cpus"], **lib_margins(w["core_margin_um"])}
    if cfg == "tuned":
        conf.update(w["tuned"].get("librelane", {}))
    path = os.path.join(d, "config.json")
    with open(path, "w") as f:
        json.dump(conf, f, indent=1)
    image = _locked("librelane_arm64") if plat == "linux/arm64" else None
    if not image:
        raise SystemExit("LibreLane: only the locked arm64 image (images.librelane_arm64) is set up here")
    mounts = [d, root, *{os.path.dirname(p) for p in w["rtl"] + [w["sdc"]]}]
    rc, wall, to = docker_run(image, plat, ["librelane", "--manual-pdk", "--pdk-root", root, "--pdk", "sky130A",
                                            "--scl", "sky130_fd_sc_hd", "--run-tag", "bench", "--overwrite", path],
                              mounts, os.path.join(d, "flow.log"), budget)
    final = os.path.join(d, "runs", "bench", "final")
    return {"exit": rc, "wall_s": wall, "timed_out": to, "image": image,
            "gds": os.path.join(final, "gds", f"{w['top']}.gds"), "odb": os.path.join(final, "odb", f"{w['top']}.odb"),
            "netlist": os.path.join(final, "nl", f"{w['top']}.nl.v"), "config_file": path,
            "supply_names": {"VDD": "VPWR", "VSS": "VGND"}}


RUNNERS = {"sipath": run_sipath, "orfs": run_orfs, "librelane": run_librelane}


# ------------------------------------------------------------------- judge
def judge_blocking(report: dict) -> list[str]:
    """Apply the comparison policy even if the producer used weaker defaults."""
    missing = set(JUDGE_REQUIRED) - (set(report.get("checks") or []) & set(report.get("required") or []))
    blocking = [f"missing required check: {name}" for name in sorted(missing)]
    blocking += [msg for msg in report["failures"] if msg.partition(":")[0] not in ("lvs", "lvs_netgen")]
    endpoints = (report.get("timing") or {}).get("unconstrained")
    if not isinstance(endpoints, list):
        blocking.append("unconstrained: missing endpoint evidence")
    elif endpoints and not any(msg.startswith("unconstrained:") for msg in blocking):
        blocking.append(f"unconstrained: {len(endpoints)} endpoints")
    if not any((report.get(key) or {}).get("match") is True for key in ("lvs", "lvs_netgen")):
        blocking.append("lvs: neither engine established a match")
    return blocking


def judge(w: dict, r: dict, d: str, budget: dict, plat: str) -> dict:
    """SiPath's extraction and signoff on the flow's routed database: the same checks for every flow."""
    import yaml
    from sipath.design import Design
    from sipath.pdk import load
    if not (r.get("odb") and os.path.isfile(r["odb"]) and r.get("netlist") and os.path.isfile(r["netlist"])):
        return {"pass": False, "reason": "no final database and netlist"}
    pdk = load("sky130A")
    probe = Design(name=w["name"], top=w["top"], netlist=r["netlist"], sdc=w["sdc"], mode="macro")
    excluded = probe.excluded_in(r["netlist"], pdk)
    design = {"name": w["name"], "top": w["top"], "mode": "macro", "pdk": "sky130A", "netlist": r["netlist"],
              "layout": r["odb"], "sdc": w["sdc"], "core_utilization": w["core_utilization"],
              "is_core": w["is_core"], "max_route_layer": w["max_route_layer"],
              "flow": [{"step": "extract"},
                       {"step": "signoff", "variants": [{"checks": JUDGE_CHECKS, "require": JUDGE_REQUIRED,
                                                          "fail_on_violation": False}]}]}
    if excluded:
        design["allow_excluded"] = excluded
    if r.get("supply_names"):
        design["supply_names"] = r["supply_names"]
    path = os.path.join(d, "judge.yaml")
    with open(path, "w") as f:
        yaml.safe_dump(design, f, sort_keys=False)
    env = {k: v for k, v in os.environ.items() if not k.startswith("SIPATH_")}
    env.update(SIPATH_RUNTIME="docker", SIPATH_PLATFORM=plat, SIPATH_THREADS=str(budget["cpus"]))
    run = os.path.join(d, "judge")
    shutil.rmtree(run, ignore_errors=True)
    t0 = time.time()
    with open(os.path.join(d, "judge.log"), "w") as f:
        rc = subprocess.run([sys.executable, "-m", "sipath", "run", path, run], cwd=ROOT, env=env, stdout=f,
                            stderr=subprocess.STDOUT).returncode
    out = {"exit": rc, "wall_s": round(time.time() - t0, 1), "excluded_cells_waived": excluded,
           "policy": JUDGE_POLICY}
    try:
        with open(os.path.join(run, "graph.json")) as f:
            g = json.load(f)
    except (OSError, ValueError):
        return {**out, "pass": False, "reason": "the judge wrote no graph"}
    att = g["attempts"] if isinstance(g["attempts"], list) else list(g["attempts"].values())
    ok = {a["step"]: a for a in att if a["status"] in ("ok", "selected")}
    if "signoff" not in ok:
        failed = [a for a in att if a["status"] == "failed"]
        return {**out, "pass": False, "reason": (failed[-1].get("error") or "judge failed")[:400] if failed else
                "the judge did not reach signoff"}
    with open(os.path.join(ok["signoff"]["dir"], "signoff.json")) as f:
        s = json.load(f)
    m = ok["extract"]["metrics"]
    corners = (s.get("timing") or {}).get("corners") or {}
    clock = clock_check(((s.get("timing") or {}).get("sdc") or {}).get("clocks"), w["clock_port"],
                        w["clock_period_ns"])
    lvs_k, lvs_n = (s.get("lvs") or {}).get("match"), (s.get("lvs_netgen") or {}).get("match")
    blocking = judge_blocking(s)
    if clock.get("problem"):  # slack against another clock than the row's says nothing about the row
        blocking.append(f"clock: {clock['problem']}")
    from orfs_compare import def_wirelength  # the same wirelength measure as the ORFS benchmark
    final_def = os.path.join(ok["signoff"]["dir"], f"{w['top']}.def")
    return {**out, "pass": not blocking, "failures": s["failures"], "blocking": blocking,
            "clock": clock, "inputs": {"sdc": w["sdc"], "sdc_sha256": sha256(w["sdc"])},
            "drc": (s.get("drc") or {}).get("count"), "density": (s.get("density") or {}).get("count"),
            "lvs_klayout": lvs_k, "lvs_netgen": lvs_n, "antenna": (s.get("antenna") or {}).get("violations"),
            "setup_wns_ns": min((c["wns"] for c in corners.values() if c.get("wns") is not None), default=None),
            "setup_tns_ns": min((c["tns"] for c in corners.values() if c.get("tns") is not None), default=None),
            "hold_whs_ns": min((c["whs"] for c in corners.values() if c.get("whs") is not None), default=None),
            "setup_wns_by_process": _by_process(corners, "wns"), "hold_whs_by_process": _by_process(corners, "whs"),
            "corners": sorted(corners), **signoff_drv(s, m), "cell_area_um2": m.get("cell_area_um2"),
            "logic_insts": m.get("logic_insts"), "std_util": m.get("std_util"),
            "wirelength_um": def_wirelength(final_def), "power_total_w": m.get("power_total_w"),
            "power_note": "vectorless default activity at the typical corner (OpenSTA), not a workload trace",
            "judge_dir": run}


def signoff_drv(s: dict, m: dict | None = None) -> dict:
    """Slew, capacitance and fanout violation counts as the signoff verdict counts them (its timing section),
    else the extraction step's metrics."""
    t, m = s.get("timing") or {}, m or {}
    return {k: t[k] if t.get(k) is not None else m.get(k) for k in ("drv_slew", "drv_cap", "drv_fanout")}


def _by_process(corners: dict, key: str) -> dict:
    """The worst value per process corner (tt, ss, ff) over its RC corners."""
    out: dict = {}
    for name, c in corners.items():
        if c.get(key) is not None:
            p = name.split("_")[0]
            out[p] = min(out.get(p, c[key]), c[key])
    return out


def own_report(flow: str, r: dict, d: str) -> dict:
    """The flow's own timing report, beside the judge's: the setup and hold slack each flow says it reached,
    for the corners it analyses (ORFS: the typical corner; LibreLane: its nine corners; SiPath: its own
    signoff, on its own database before the judge reloads it)."""
    def proc(name: str) -> str:
        m = re.search(r"_(tt|ss|ff)_", name + "_")
        return m.group(1) if m else name
    try:
        if flow == "sipath":
            path = os.path.join(os.path.dirname(r["odb"]), "signoff.json")
            with open(path) as f:
                corners = (json.load(f).get("timing") or {}).get("corners") or {}
            return {"source": path, "setup_wns_by_process": _by_process(corners, "wns"),
                    "hold_whs_by_process": _by_process(corners, "whs")}
        if flow == "orfs":
            rep = glob.glob(os.path.join(d, "orfs", "logs", "*", "*", "base", "6_report.json"))
            with open(rep[0]) as f:
                m = json.load(f)
            return {"source": rep[0], "setup_wns_by_process": {"tt": m.get("finish__timing__setup__ws")},
                    "hold_whs_by_process": {"tt": m.get("finish__timing__hold__ws")}}
        if flow == "librelane":
            path = os.path.join(d, "runs", "bench", "final", "metrics.json")
            with open(path) as f:
                m = json.load(f)
            out: dict = {"source": path, "setup_wns_by_process": {}, "hold_whs_by_process": {}}
            for k, v in m.items():
                for pre, key in (("timing__setup__ws__corner:", "setup_wns_by_process"),
                                 ("timing__hold__ws__corner:", "hold_whs_by_process")):
                    if k.startswith(pre) and isinstance(v, (int, float)):
                        p = proc(k[len(pre):])
                        out[key][p] = min(out[key].get(p, v), v)
            return out
    except (OSError, ValueError, IndexError, TypeError):
        return {"source": None}
    return {}


# ------------------------------------------------------------------- record
def tool_versions(flow: str) -> dict:
    images = lock()["images"]
    return dict((images["librelane_arm64"] if flow == "librelane" else images["sipath"]).get("tools", {}))


def run_numbers(base: str, flow: str) -> list:
    """The numbers of the run directories ``<flow>.<n>`` under ``base``, recorded or not."""
    pre = f"{flow}."
    try:
        names = os.listdir(base)
    except FileNotFoundError:
        return []
    return sorted(int(x[len(pre):]) for x in names
                  if x.startswith(pre) and x[len(pre):].isdigit() and os.path.isdir(os.path.join(base, x)))


def new_run_dir(out: str, workload: str, cfg: str, flow: str) -> tuple:
    """Create the next free ``<flow>.<n>`` directory and return (n, path). An existing
    directory, a failed or unfinished run included, is never reused: os.mkdir claims
    the number, so two benchmarks writing to the same place take different ones."""
    base = os.path.join(out, workload, cfg)
    os.makedirs(base, exist_ok=True)
    n = max(run_numbers(base, flow), default=-1) + 1
    while True:
        d = os.path.join(base, f"{flow}.{n}")
        try:
            os.mkdir(d)
            return n, d
        except FileExistsError:
            n += 1


def one(w: dict, flow: str, cfg: str, n: int, out: str, budget: dict, plat: str, judge_only: bool) -> dict:
    """Run ``flow`` and judge it; with ``judge_only``, judge run ``n``'s recorded layout again."""
    if judge_only:
        d = os.path.join(out, w["name"], cfg, f"{flow}.{n}")
        rec_path = os.path.join(d, "record.json")
        with open(rec_path) as f:
            rec = json.load(f)
        r = rec["flow_result"]
    else:
        n, d = new_run_dir(out, w["name"], cfg, flow)
        rec_path = os.path.join(d, "record.json")
        print(f"{w['name']} {cfg} {flow}.{n}: running ({budget['cpus']} CPUs, {budget['memory']}, "
              f"{budget['timeout']} s)", flush=True)
        started, load0 = time.strftime("%Y-%m-%dT%H:%M:%S%z"), [round(x, 1) for x in os.getloadavg()]
        r = RUNNERS[flow](w, cfg, d, budget, plat)
        rec = {"workload": w["name"], "workload_file": w["path"], "flow": flow, "config": cfg, "repeat": n,
               "budget": budget, "platform": plat, "host": f"{platform.system()} {platform.machine()}",
               "cpus_host": os.cpu_count(), "started": started,
               "load_avg_start": load0,
               "sipath_commit": _commit(), "tools": tool_versions(flow), "pdk": _pdk_release(),
               "inputs": {p: sha256(p) for p in w["rtl"] + [w["sdc_source"], w["sdc"]]},
               "limits": w.get("limits"), "config_sha256": sha256(r.get("config_file")),
               "flow_result": r}
    layout_ok = bool(r.get("odb") and os.path.isfile(r["odb"]) and r.get("gds") and os.path.isfile(r["gds"]))
    rec.setdefault("load_avg_end", [round(x, 1) for x in os.getloadavg()])
    outputs = {k: sha256(r.get(k)) for k in ("gds", "odb", "netlist")}
    if judge_only:
        recorded = rec.get("outputs") or {}
        changed = [k for k, h in outputs.items() if not h or recorded.get(k) != h]
        if changed:
            reason = "missing, changed or unrecorded producer artifacts: " + ", ".join(changed)
            print(f"{w['name']} {cfg} {flow}.{n}: REPLAY REFUSED ({reason}). Original record retained.", flush=True)
            return {**rec, "pass": False, "judge": {"pass": False, "reason": reason},
                    "artifact_integrity": {"pass": False, "changed": changed}}
    else:
        rec["outputs"] = outputs
    rec["artifact_integrity"] = {"pass": all(outputs.values())}
    if r.get("timed_out"):
        rec["judge"] = {"pass": False, "reason": f"timed out after {r['wall_s']} s"}
    elif not layout_ok:
        rec["judge"] = {"pass": False, "reason": "no final GDS and database (a missing file is a failed run)"}
    else:
        print(f"{w['name']} {cfg} {flow}.{n}: flow exit {r['exit']} in {r['wall_s']} s; judging", flush=True)
        where = d
        if judge_only:
            where = tempfile.mkdtemp(prefix="replay-", dir=d)
            rec.setdefault("judge_history", []).append(rec["judge"])
        rec["judge"] = judge(w, r, where, budget, plat)
        rec["judge"]["provenance"] = {"directory": os.path.relpath(where, d), "sipath_commit": _commit(),
                                      "tools": tool_versions("sipath"), "platform": plat,
                                      "sdc_sha256": sha256(w["sdc"])}
    if not judge_only:
        rec["own_report"] = own_report(flow, r, d)
    rec["pass"] = bool(rec["judge"].get("pass"))
    with tempfile.NamedTemporaryFile(mode="w", dir=d, delete=False) as f:
        json.dump(rec, f, indent=1)
    os.replace(f.name, rec_path)
    j = rec["judge"]
    print(f"{w['name']} {cfg} {flow}.{n}: {'PASS' if rec['pass'] else 'FAIL'}"
          + (f" ({'; '.join(j.get('blocking') or [])[:200] or j.get('reason', '')})" if not rec["pass"] else ""),
          flush=True)
    return rec


def _commit():
    r = subprocess.run(["git", "-C", ROOT, "describe", "--always", "--dirty", "--abbrev=12"], capture_output=True,
                       text=True)
    return r.stdout.strip() or None


def _pdk_release():
    from sipath.pdk import load
    from sipath.toolchain import pdk_status
    st = pdk_status(load("sky130A")) or {}
    return {k: st.get(k) for k in ("version", "locked", "match")}


# ------------------------------------------------------------------- scorecard
def summary(out: str, workload: str | None = None) -> str:
    import statistics
    from bench.tables import _equivalence
    recs = []
    for p in sorted(glob.glob(os.path.join(out, workload or "*", "*", "*", "record.json"))):
        with open(p) as f:
            recs.append(json.load(f))
    rows = ["| workload | config | flow | runs | layout passed | median wall (s) | wall spread (s) | core-h (median) | "
            "DRC | LVS KLayout / Netgen | antenna | setup WNS tt / ss / ff (ns) | flow's own setup WNS tt / ss / ff | "
            "worst hold (ns) | DRV slew/cap/fanout | cell area (µm²) | wirelength (µm) | power (mW, vectorless) | "
            "producer exit | producer equivalence |",
            "|" + "---|" * 20]
    groups: dict = {}
    for r in recs:
        groups.setdefault((r["workload"], r["config"], r["flow"]), []).append(r)
    for (wl, cfg, flow), rs in sorted(groups.items()):
        # Use each completed run's own CPU allocation. As for wall time,
        # a timeout counts toward runs but contributes no duration sample.
        measured = [r for r in rs if not r["flow_result"].get("timed_out")]
        walls = [r["flow_result"]["wall_s"] for r in measured]
        hours = [r["flow_result"]["wall_s"] * r["budget"]["cpus"] / 3600 for r in measured]
        passed = [r for r in rs if r["pass"]]
        med = statistics.median(walls) if walls else None
        last = (passed or rs)[-1]["judge"]

        def f(v, fmt="{:,.0f}"):
            return "–" if v is None else fmt.format(v)
        drv = "/".join(f(last.get(k), "{}") for k in ("drv_slew", "drv_cap", "drv_fanout"))
        lvs = f"{f(last.get('lvs_klayout'), '{}')} / {f(last.get('lvs_netgen'), '{}')}"
        power = last.get("power_total_w")
        producers = [r["flow_result"] for r in sorted(rs, key=lambda r: r.get("repeat", 0))]
        exits = ", ".join("timeout" if p.get("timed_out") else f(p.get("exit"), "{}") for p in producers)
        proofs = ", ".join(_equivalence(p) for p in producers)

        def tsf(by):
            return " / ".join(f((by or {}).get(p), "{:+.2f}") for p in ("tt", "ss", "ff"))
        own = (passed or rs)[-1].get("own_report") or {}
        own_setup = tsf(own.get("setup_wns_by_process"))
        rows.append(f"| {wl} | {cfg} | {flow} | {len(rs)} | {len(passed)} | {f(med)} | "
                    f"{f(max(walls) - min(walls) if walls else None)} | "
                    f"{f(statistics.median(hours) if hours else None, '{:.2f}')} | {f(last.get('drc'), '{}')} | "
                    f"{lvs} | {f(last.get('antenna'), '{}')} | {tsf(last.get('setup_wns_by_process'))} | {own_setup} | "
                    f"{f(last.get('hold_whs_ns'), '{:+.3f}')} | {drv} | {f(last.get('cell_area_um2'))} | "
                    f"{f(last.get('wirelength_um'))} | {f(power * 1e3 if power is not None else None, '{:.3f}')} | "
                    f"{exits} | {proofs} |")
    return "\n".join(rows)


def main(argv) -> int:
    args = list(argv)

    def opt(name, default=None):
        if name in args:
            i = args.index(name)
            v = args[i + 1]
            del args[i:i + 2]
            return v
        return default
    if not args or "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    out = os.path.abspath(opt("--out", os.path.join(ROOT, "runs", "bench", "flows")))
    if "--summary" in args:
        args.remove("--summary")
        print(summary(out, args[0] if args else None))
        return 0
    flows = opt("--flows", ",".join(FLOWS)).split(",")
    cfg = opt("--config", "default")
    repeat = int(opt("--repeat", "1"))
    plat = opt("--platform", "linux/arm64")
    judge_only = "--judge-only" in args
    if judge_only:
        args.remove("--judge-only")
    runs = opt("--run", None)
    if runs is not None and not judge_only:
        print("--run names recorded runs to judge again: use it with --judge-only")
        return 2
    w = load_workload(args[0])
    w["sdc"] = common_sdc(w, out)
    budget = {"cpus": int(opt("--cpus", "12")), "memory": opt("--memory", "24g"),
              "timeout": int(opt("--timeout", str(w.get("timeout_s", 7200))))}
    bad = [f for f in flows if f not in FLOWS]
    if bad or cfg not in ("default", "tuned"):
        print(f"--flows from {FLOWS}; --config default or tuned")
        return 2
    sys.path.insert(0, os.path.join(ROOT, "bench"))
    if judge_only:
        base = os.path.join(out, w["name"], cfg)
        recorded = lambda f, n: os.path.isfile(os.path.join(base, f"{f}.{n}", "record.json"))  # noqa: E731
        todo = [(f, n) for f in flows
                for n in ([int(x) for x in runs.split(",")] if runs else
                          [k for k in run_numbers(base, f) if recorded(f, k)])]
        missing = [f"{f}.{n}" for f, n in todo if not recorded(f, n)]
        if missing or not todo:
            print(f"no record to judge again under {base}: {', '.join(missing) or ', '.join(flows)}")
            return 2
        recs = [one(w, f, cfg, n, out, budget, plat, True) for f, n in todo]
    else:
        recs = [one(w, f, cfg, None, out, budget, plat, False) for _ in range(repeat) for f in flows]
    if judge_only and any(r.get("artifact_integrity", {}).get("changed") for r in recs):
        print("Historical scorecard from saved records. Refused replays retain their previous judgments.")
    print(summary(out, w["name"]))
    return 0 if all(r["pass"] for r in recs) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
