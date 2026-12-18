"""ChipFoundry's tapeout precheck (cf-precheck) on a signed-off harness design.

SiPath does not re-implement the precheck: it runs ChipFoundry's own tool,
pinned (version, image, golden files), on a project directory exported from
the run, and reads its results.

- The project directory has the layout cf-precheck expects for the harness:
  ``gds/<wrapper>.gds`` (the signed-off wrapper GDS) and
  ``verilog/gl/<wrapper>.v`` (the routed wrapper's netlist with supply pins,
  for its Netgen LVS).
- The golden root is built from the harness's pinned files
  (``precheck.golden``: the Makefile whose ``uncompress`` target cf-precheck
  runs, the frame's top netlist, the empty wrapper GDS for the XOR check).
- cf-precheck runs in the precheck image (``config.precheck_image``,
  ``docker/precheck``: KLayout, Magic, Netgen, CVC and cf-precheck), with the
  PDK tree of the run (``-p``), and writes ``<project>/.cf/project.json``:
  pass, fail or skip per check, with details.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil

from .params import precheck_inventory_error


def export_project(project: str, wrapper: str, gds: str, netlist: str) -> dict:
    """The project directory cf-precheck reads, from the run's files: returns
    {gds, netlist, lvs_config} as written. The LVS configuration includes
    cf-precheck's own one for the wrapper (``$LVS_ROOT/tech/$PDK/
    lvs_config.<wrapper>.json``), which names the wrapper's netlist and GDS:
    the wrapper is flat (standard cells only)."""
    os.makedirs(os.path.join(project, "gds"), exist_ok=True)
    os.makedirs(os.path.join(project, "verilog", "gl"), exist_ok=True)
    out = {"gds": os.path.join(project, "gds", f"{wrapper}.gds"),
           "netlist": os.path.join(project, "verilog", "gl", f"{wrapper}.v")}
    shutil.copyfile(gds, out["gds"])
    shutil.copyfile(netlist, out["netlist"])
    cfg = os.path.join(project, "lvs", wrapper, "lvs_config.json")
    os.makedirs(os.path.dirname(cfg), exist_ok=True)
    with open(cfg, "w") as f:
        json.dump({"INCLUDE_CONFIGS": [f"$LVS_ROOT/tech/$PDK/lvs_config.{wrapper}.json"]}, f, indent=1)
    out["lvs_config"] = cfg
    return out


def golden_root(src: str, dst: str) -> str:
    """The golden root cf-precheck compares against (``-c``), copied from the
    harness's pinned files with ``.gz`` files also decompressed (the XOR check
    reads the uncompressed GDS)."""
    shutil.copytree(src, dst, dirs_exist_ok=True)
    for dp, _, fs in os.walk(dst):
        for f in fs:
            if f.endswith(".gz"):
                with gzip.open(os.path.join(dp, f)) as fi, open(os.path.join(dp, f[:-3]), "wb") as fo:
                    shutil.copyfileobj(fi, fo)
    return dst


def command(project: str, pdk_tree: str, golden: str, out: str, skip: list[str] = (), magic_drc: bool = False) -> list:
    """The cf-precheck command line."""
    cmd = ["cf-precheck", "-i", project, "-p", pdk_tree, "-c", golden, "-o", out]
    if magic_drc:
        cmd.append("--magic-drc")
    if skip:
        cmd += ["--skip-checks", *skip]
    return cmd


def results(project: str, *, skip=(), magic_drc=False) -> dict:
    """Validate the project result, including the suite expected for this invocation."""
    path = os.path.join(project, ".cf", "project.json")

    def invalid(message):
        return {"pass": False, "error": message, "checks": {}}

    if not os.path.isfile(path):
        return invalid(f"cf-precheck wrote no results ({path})")
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        return invalid(f"unreadable cf-precheck results in {path}: {exc}")
    blob = data.get("precheck") if isinstance(data, dict) else None
    if not isinstance(blob, dict) or type(blob.get("passed")) is not bool:
        return invalid(f"missing or non-Boolean cf-precheck passed field in {path}")
    checks = blob.get("checks")
    if not isinstance(checks, dict) or not checks:
        return invalid(f"no check results in {path}")
    by = {"pass": [], "fail": [], "skip": []}
    for name, check in sorted(checks.items()):
        status = check.get("status") if isinstance(check, dict) else None
        if not isinstance(status, str) or status not in by:
            return invalid(f"invalid cf-precheck status for {name}: {status!r}")
        by[status].append(name)
    error = precheck_inventory_error(blob.get("version"), checks, skip=skip, magic_drc=magic_drc)
    if blob["passed"] != (not by["fail"]):
        error = "cf-precheck's overall result disagrees with its checks"
    out = {"version": blob.get("version"), "pdk": blob.get("pdk"), "checks": checks, "failed": by["fail"],
           "passed": by["pass"], "skipped": by["skip"], "pass": blob["passed"] and not error, "file": path}
    if error:
        out["error"] = error
    return out
