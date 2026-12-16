"""Benchmark results as records: one JSON file per measured result, everything needed to know where a number
came from and to measure it again.

A record (``bench/results/<kind>/<design>__<flow>__<id>.json``) holds the metrics under names that say what
they measure (``wns_tt_ns``: setup slack at the typical corner; ``wns_worst_ns``: the worst over every signoff
corner; ``routed_wirelength_um``: from the final DEF; ``hpwl_um``: a placement's half-perimeter estimate), the
run's verification verdict, the per-step seconds, the SiPath version and commit, the toolchain (image digest,
open_pdks release), the machine (CPU, cores, OS, whether the images ran emulated), the inputs' content hashes,
the overrides and seeds, and the run directory it came from. ``bench/tables.py`` writes the documentation's
tables from these records only.

Records written after the fact from an earlier run's files say so (``backfilled``) and carry what those files
recorded, nothing guessed: a run from before SiPath recorded its commit has ``sipath.commit`` null.
"""
from __future__ import annotations

import glob
import json
import os
import platform
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "bench", "results")
sys.path.insert(0, ROOT)


def machine(image_platform: str | None = None) -> dict:
    arch = platform.machine()
    emulated = bool(image_platform) and image_platform.endswith("amd64") and arch in ("arm64", "aarch64")
    return {"os": f"{platform.system()} {platform.release()}", "arch": arch, "cores": os.cpu_count(),
            "cpu": _cpu(), "python": platform.python_version(),
            **({"image_platform": image_platform, "emulated": emulated} if image_platform else {})}


def _cpu() -> str:
    try:
        if sys.platform == "darwin":
            import subprocess
            return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True,
                                  timeout=10).stdout.strip()
        with open("/proc/cpuinfo") as f:
            m = re.search(r"model name\s*:\s*(.+)", f.read())
            return m.group(1).strip() if m else platform.processor()
    except OSError:
        return platform.processor()


def toolchain() -> dict:
    from sipath import toolchain as tc
    lock = tc.lock()
    return {"orfs": lock["images"]["orfs"]["ref"], "pdk": {k: v["version"] for k, v in lock.get("pdks", {}).items()}}


def inputs(paths) -> dict:
    from sipath.fingerprint import file_hash
    return {os.path.relpath(os.path.abspath(p), ROOT): file_hash(p) for p in paths if p and os.path.isfile(p)}


def orfs_stages(orfs_dir: str) -> dict:
    """ORFS's own stage times (seconds): each log's ``Elapsed time``, summed by stage number (1 synth ... 6
    finish), and their total ("tools")."""
    stages: dict[str, float] = {}
    names = {"1": "synth", "2": "floorplan", "3": "place", "4": "cts", "5": "route", "6": "finish"}
    for log in glob.glob(os.path.join(orfs_dir, "logs", "*", "*", "*", "*.log")):
        with open(log, errors="replace") as f:
            m = re.search(r"Elapsed time: (?:(\d+):)?(\d+):([\d.]+)", f.read())
        if not m:
            continue
        sec = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        key = names.get(os.path.basename(log)[0], "other")
        stages[key] = round(stages.get(key, 0.0) + sec, 1)
    if stages:
        stages["tools"] = round(sum(v for k, v in stages.items()), 1)
    return stages


def from_run(run_dir: str) -> dict:
    """What a SiPath run's own files say: the verdict, each selected step's seconds, the provenance's identity."""
    from sipath import verdict
    with open(os.path.join(run_dir, "graph.json")) as f:
        g = json.load(f)
    v = g.get("verification") or verdict.verify(g)
    by_id = {a["id"]: a for a in g["attempts"]}
    steps = {}
    for name, s in (g.get("steps") or {}).items():  # every attempt of the step: a failed try costs time too
        atts = [a for a in g["attempts"] if a["step"] == name]
        steps[name] = round(sum(a.get("seconds") or 0 for a in atts), 1)
    head = by_id.get(v.get("head")) if v.get("head") else None
    prov = g.get("provenance") or {}
    return {"verification": {"execution": v["execution"], "verification": v["verification"],
                             "failed": sorted(c for c, x in v["checks"].items() if x["status"] == "failed" and x["required"]),
                             "inconclusive": sorted(c for c, x in v["checks"].items() if x["status"] == "inconclusive"),
                             "omitted": v["omitted"], "notes": v["notes"]},
            "steps": steps, "sipath": prov.get("sipath") or {"version": None, "commit": None},
            "toolchain": {"orfs": prov.get("digest") or prov.get("image"),
                          "pdk": {(prov.get("pdk_release") or {}).get("family") or "pdk":
                                  (prov.get("pdk_release") or {}).get("version")}},
            "image_platform": prov.get("platform"), "router_drc": _router_drc(g),
            "worst_setup": _worst_setup(g), "head_metrics": (head or {}).get("metrics") or {},
            **({"failure": _failure(g)} if v["execution"] != "completed" else {})}


def _repeat_inputs(run_dir: str, run: dict, export_hashes: dict) -> dict:
    """A repeat's inputs: as its run recorded them; without a graph of its own, hashed at export, said so."""
    g = os.path.join(run_dir, "graph.json")
    if run.get("verification") and os.path.isfile(g):
        with open(g) as f:
            ins, note = run_inputs(json.load(f))
        return {"inputs_": ins, **({"inputs_note": note} if note else {})}
    return {"inputs_": export_hashes, "inputs_note": "hashed at export: no graph of this run to read them from"}


def _log_failure(log: str) -> str | None:
    """A failed run's reason from its own log: the last tool error, else the exception's last line."""
    if not os.path.isfile(log):
        return None
    with open(log, errors="replace") as f:
        text = f.read()
    errs = re.findall(r"\[ERROR [A-Z]+-\d+\][^\n]*", text)
    if errs:
        return errs[-1][:200]
    tail = [ln for ln in text.strip().splitlines() if ln.strip()]
    return tail[-1][:200] if tail else None


def _failure(g) -> str | None:
    """Why the run stopped: the latest failed attempt's error, first line (the tool's own message when there)."""
    for a in reversed(g["attempts"]):
        if a.get("status") in ("failed", "interrupted", "cancelled", "budget") and a.get("error"):
            err = a["error"]
            m = re.search(r"\[ERROR [A-Z]+-\d+\][^\n]*", err)
            return f"{a['id']}: {m.group(0) if m else err.splitlines()[0][:200]}"
    return None


def _selected(g, step: str) -> dict:
    """The run's result chain's attempt of ``step`` (a branch's too): every metric comes from the winner's
    ancestry (sipath.scheduler.run_chain), never from another branch's selection."""
    from sipath.scheduler import in_chain, run_chain
    return in_chain(run_chain(g), step)


def run_metrics(run_dir: str) -> dict:
    """What a design-file run measured itself: slow-corner and worst setup slack (signoff), routed wirelength,
    instances, the synthesized netlist's area, slew violations."""
    with open(os.path.join(run_dir, "graph.json")) as f:
        g = json.load(f)
    # the latest signoff attempt's own file: a signoff that failed its checks (fail_on_violation) wrote it too
    so_path = (_selected(g, "signoff").get("outputs") or {}).get("signoff")
    if not so_path:
        tried = [a for a in g["attempts"] if a["step"] == "signoff" and a.get("dir")]
        so_path = os.path.join(tried[-1]["dir"], "signoff.json") if tried else None
    corners, tim = {}, {}
    if so_path and os.path.isfile(so_path):
        with open(so_path) as f:
            tim = json.load(f).get("timing") or {}
        corners = tim.get("corners") or {}
    routed = _selected(g, "route_repair") or _selected(g, "route_digital")
    ws = [c["wns"] for c in corners.values() if c.get("wns") is not None]
    return {"wns_ss_max_ns": (corners.get("ss_max") or {}).get("wns"), "wns_worst_ns": round(min(ws), 3) if ws else None,
            "routed_wirelength_um": (routed.get("metrics") or {}).get("wirelength_um"),
            "instances": (routed.get("metrics") or {}).get("insts"),
            "synth_area_um2": (_selected(g, "synth").get("metrics") or {}).get("synth_area_um2"),
            "synth_recipe": (_selected(g, "synth").get("metrics") or {}).get("abc_recipe"),
            "drv_slew": tim.get("drv_slew"), "final_def_sha256": final_def_digest(g)}


def final_def_digest(g) -> str | None:
    """The layout the run ended with: sha256 (16 hex) of the DEF written by the latest attempt of the result
    chain that wrote one, when nothing after it changed the design (sipath.verdict's rule: an ECO or any step
    but signoff, the check steps and the like); None when the latest DEF is stale (a later ECO) or missing.
    Two results can then be told to be the same layout, not only the same numbers."""
    import hashlib
    from sipath.scheduler import run_chain
    from sipath.verdict import _modifies
    changed_after = False
    for a in reversed(run_chain(g)):
        p = (a.get("outputs") or {}).get("def_")
        if p:
            if changed_after or not os.path.isfile(p):
                return None
            with open(p, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()[:16]
        changed_after = changed_after or _modifies(a)
    return None


def from_design_run(run_dir: str, kind: str, design: str, flow: str, backfilled: bool = False, **extra) -> dict:
    """A record of any design-file run directory: its own measurements, verdict and identity."""
    run = from_run(run_dir)
    with open(os.path.join(run_dir, "graph.json")) as f:
        g = json.load(f)
    ins, note = run_inputs(g)
    return make(kind, design, flow, run_metrics(run_dir), run=run, source=run_dir, backfilled=backfilled,
                measured=_mtime_date(os.path.join(run_dir, "graph.json")), image_platform=run["image_platform"],
                toolchain_=run["toolchain"], inputs_=ins, **({"inputs_note": note} if note else {}),
                **({"failure": run["failure"]} if run.get("failure") else {}), **extra)


def _router_drc(g) -> int | None:
    """The detailed router's violations on the result chain's last routing attempt."""
    for name in ("route_repair", "route_digital"):
        a = _selected(g, name)
        if a and isinstance((a.get("metrics") or {}).get("drc"), (int, float)):
            return int(a["metrics"]["drc"])
    return None


def _worst_setup(g) -> float | None:
    """The worst setup slack over every signoff corner of the result chain's signoff (signoff.json), or None."""
    p = (_selected(g, "signoff").get("outputs") or {}).get("signoff")
    if p and os.path.isfile(p):
        with open(p) as f:
            corners = ((json.load(f).get("timing") or {}).get("corners") or {})
        ws = [c["wns"] for c in corners.values() if c.get("wns") is not None]
        return round(min(ws), 3) if ws else None
    return None


def _mtime_date(path: str) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(path)))


def from_orfs_compare(design_dir: str, backfilled: bool = False) -> list[dict]:
    """Records of one ``bench/orfs_compare.py`` design: ORFS's result and SiPath's, as compare.json and the runs
    measured them (the same measurement code for both)."""
    with open(os.path.join(design_dir, "compare.json")) as f:
        c = json.load(f)
    cfg, out = c["config"], []
    judge = {"measured_with": c["measure_image"]} if c.get("measure_image") else {}  # the image that measured both
    design = os.path.basename(os.path.normpath(design_dir))
    ins = inputs([*(cfg.get("rtl") or []), cfg.get("sdc"), cfg.get("design_file")])
    for flow in ("orfs", "sipath"):
        r = c.get(flow)
        if not r:
            continue
        m = r.get("measured") or {}
        metrics = {"wns_tt_ns": m.get("wns_ns"), "tns_tt_ns": m.get("tns_ns"),
                   "routed_wirelength_um": m.get("wirelength_um"), "cells": m.get("cells"),
                   "cell_area_um2": m.get("cell_area_um2"), "drc_klayout": m.get("klayout_drc"),
                   "drc_router": r.get("drt_drc"), "wall_s": r.get("seconds"), "exit": r.get("exit")}
        run_dir = os.path.join(design_dir, flow, "run")
        run = from_run(run_dir) if flow != "orfs" and os.path.isfile(os.path.join(run_dir, "graph.json")) else {}
        outcome, failure = _outcome(r.get("exit"), m.get("error"), (run.get("verification") or {}).get("execution"))
        if flow == "orfs":
            stages = orfs_stages(os.path.join(design_dir, "orfs"))
            when = os.path.join(design_dir, "orfs", "time.json")
            out.append(make("orfs_compare", design, "orfs", metrics, stages=stages,
                            measured=_mtime_date(when) if os.path.isfile(when) else None,
                            source=os.path.join(design_dir, "orfs"), inputs_=ins, backfilled=backfilled,
                            inputs_note="hashed at export: ORFS's run records no input hashes (these are SiPath's "
                                        "copies of the image's design files, fetched once)",
                            toolchain_={"orfs": c.get("orfs_image")} if c.get("orfs_image") else None,
                            image_platform="linux/amd64", outcome=outcome, **({"failure": failure} if failure else {}),
                            **judge,
                            **({"orfs_unmapped": cfg["orfs_unmapped"]} if cfg.get("orfs_unmapped") else {})))
        elif run:
            metrics.update(drc_router=run["router_drc"], wns_worst_ns=run["worst_setup"])
            with open(os.path.join(run_dir, "graph.json")) as f:
                rins, rnote = run_inputs(json.load(f))
            out.append(make("orfs_compare", design, "sipath", metrics, run=run, source=run_dir, inputs_=rins,
                            **({"inputs_note": rnote} if rnote else {}),
                            measured=_mtime_date(os.path.join(run_dir, "graph.json")), backfilled=backfilled,
                            overrides={"flow": cfg.get("flow")} if cfg.get("flow") else {},
                            image_platform=run["image_platform"], toolchain_=run["toolchain"], outcome=outcome,
                            **({"failure": failure} if failure else {}), **judge))
    return out


def _outcome(exit_code, measure_error, execution: str | None = None) -> tuple[str, str | None]:
    """(outcome, failure) of a run. A SiPath run with a graph is judged by its own execution status: one that
    completed and failed verification exits 1 (`sipath run`'s exit codes), and is still measured, its verdict
    kept apart (``verification``). Without a graph (ORFS, a run that died first), by its exit status: a missing
    one is a failed run, never a completed one."""
    if execution is not None:
        if execution != "completed":
            return "execution_failed", f"the run's execution: {execution}"
        return ("measurement_failed", measure_error) if measure_error else ("completed", None)
    if exit_code != 0:
        return "execution_failed", f"exit {exit_code}" if exit_code is not None else "no exit status recorded"
    if measure_error:
        return "measurement_failed", measure_error
    return "completed", None


def from_repeat(design_dir: str, backfilled: bool = False) -> list[dict]:
    """Records of ``bench/repeat_compare.py``: every configuration's every repeat, with its run's verdict."""
    with open(os.path.join(design_dir, "results.json")) as f:
        res = json.load(f)
    design = os.path.basename(os.path.normpath(design_dir))
    out = []
    for cfg, runs in res.items():
        for i, r in enumerate(runs, 1):
            tag = f"{cfg}_r{i}"
            run_dir = os.path.join(design_dir, tag, "run")
            spec = os.path.join(design_dir, tag, f"{design}.json")
            design_file = {}
            if os.path.isfile(spec):
                with open(spec) as f:
                    design_file = json.load(f)
            ins = inputs([*(design_file.get("rtl") or []), design_file.get("sdc")])
            overrides = {s["step"]: s["variants"][0] for s in design_file.get("flow") or [] if s.get("variants")}
            metrics = {"wns_tt_ns": r.get("wns_ns"), "tns_tt_ns": r.get("tns_ns"), "wns_ss_max_ns": r.get("wns_ss_max_ns"),
                       "whs_min_ns": r.get("whs_min_ns"), "routed_wirelength_um": r.get("wirelength_um"),
                       "cells": r.get("cells"), "cell_area_um2": r.get("cell_area_um2"), "drc_klayout": r.get("drc"),
                       "lvs_match": r.get("lvs_match"), "drv_slew": r.get("drv_slew"), "wall_s": r.get("seconds"),
                       "exit": r.get("exit"), "synth_recipe": r.get("synth_recipe"), "netlist_sha": r.get("netlist_sha")}
            run = from_run(run_dir) if os.path.isfile(os.path.join(run_dir, "graph.json")) else {}
            log_failure = _log_failure(os.path.join(design_dir, tag, "run.log")) if r.get("exit") else None
            if run and r.get("exit") and run["verification"]["execution"] == "completed" and \
                    run["verification"]["verification"] in ("passed", "completed", "omitted"):
                # a graph that would have exited 0 under a run that exited non-zero: the directory was resumed
                # later and its graph is not this result's (a run that failed only verification exits 1 too)
                run = {"graph_not_this_result": True}
            if run.get("graph_not_this_result"):
                metrics["note"] = "run directory resumed after this result; its graph describes the later run"
            elif run:
                metrics.update(drc_router=run["router_drc"], wns_worst_ns=run["worst_setup"])
                rm = run_metrics(run_dir)
                metrics.update(synth_area_um2=rm["synth_area_um2"], instances=rm["instances"])
            outcome, why = _outcome(r.get("exit"), r.get("measure_error") or r.get("error"),
                                    (run.get("verification") or {}).get("execution"))
            failure = run.get("failure") or log_failure or why
            extra = {"failure": failure} if failure else {}
            src = run_dir if run and not run.get("graph_not_this_result") else os.path.join(design_dir, tag)
            when = os.path.join(design_dir, tag, "time.json")
            if r.get("source_snapshot"):
                extra["source_snapshot"] = r["source_snapshot"]
            if r.get("driver_error"):
                extra["failure"] = r["driver_error"]
            if r.get("overrides"):  # what the configuration set, from the driver (not read back from a default)
                overrides = {**overrides, **r["overrides"]}
            out.append(make("repeat", design, cfg, metrics, run=run if "verification" in run else None, repeat=i,
                            source=src, **extra, overrides=overrides, backfilled=backfilled,
                            **_repeat_inputs(run_dir, run, ins),
                            measured=_mtime_date(when) if os.path.isfile(when) else None,
                            image_platform=run.get("image_platform"), outcome=outcome,
                            toolchain_=run.get("toolchain")))
    return out


def make(kind: str, design: str, flow: str, metrics: dict, *, measured: str | None = None, source: str | None = None,
         run: dict | None = None, inputs_: dict | None = None, overrides: dict | None = None, seeds=None,
         image_platform: str | None = None, backfilled: bool = False, notes: str = "",
         toolchain_: dict | None = None, **extra) -> dict:
    """A record. What the run's own files did not say is filled from the export and listed in
    ``provenance_gaps`` (toolchain, image platform, date, machine, commit, inputs), never passed off as the run's."""
    run = run or {}
    gaps = provenance_gaps(flow, run, measured, image_platform, toolchain_, inputs_, backfilled, extra)
    return {"kind": kind, "design": design, "flow": flow, "measured": measured or time.strftime("%Y-%m-%d"),
            "metrics": metrics, "verification": run.get("verification"), "steps": run.get("steps"),
            "sipath": run.get("sipath") if flow != "orfs" else None, "toolchain": toolchain_ or toolchain(),
            "machine": machine(image_platform), "inputs": inputs_, "overrides": overrides or {},
            "seeds": seeds, "source": os.path.relpath(source, ROOT) if source else None, "backfilled": backfilled,
            "exported": {"at": time.strftime("%Y-%m-%d %H:%M"), "by": _exporter()},  # not the run's own identity
            **({"provenance_gaps": gaps} if gaps else {}), **({"notes": notes} if notes else {}), **extra}


def provenance_gaps(flow, run, measured, image_platform, toolchain_, inputs_, backfilled, extra) -> list[str]:
    """What a record's provenance does not have from the run itself."""
    gaps = []
    if not toolchain_ or not toolchain_.get("orfs"):
        gaps.append("toolchain: the lock at export, not recorded by the run")
    if not image_platform:
        gaps.append("machine.image_platform: not recorded by the run")
    if not measured:
        gaps.append("measured: the export date, not the run's")
    if backfilled:
        gaps.append("machine: the exporting machine, not necessarily the one that ran")
    if flow != "orfs" and not (run.get("sipath") or {}).get("commit"):
        gaps.append("sipath.commit: not recorded by the run (the code it ran is unknown)")
    if inputs_ is None or (inputs_ == {} and "inputs_note" not in extra):
        gaps.append("inputs: unknown")
    return gaps


def _exporter() -> dict:
    from sipath.designfile import sipath_identity
    return sipath_identity()


def run_inputs(g: dict) -> tuple[dict | None, str | None]:
    """The input hashes the run recorded when it ran (graph.json "inputs"), never hashed again at export: a file
    changed or deleted since would otherwise lend its new identity to old measurements."""
    files = (g.get("inputs") or {}).get("files")
    if files is None:
        return None, "unknown: the run predates recorded input hashes"
    return {os.path.relpath(k, ROOT) if k.startswith(ROOT) else k: v for k, v in files.items()}, None


def archive_source() -> dict:
    """The working tree's identity now (before a benchmark runs); with uncommitted changes, the diff and the
    untracked sources are archived under bench/results/sources/<key>, the key a digest of the base commit, the
    tracked diff and every untracked file's path and content: two different trees never share an archive, and an
    archive once written is never rewritten (the same key is the same content)."""
    import hashlib
    import shutil
    from sipath.designfile import sipath_identity, source_diff
    ident = sipath_identity()
    if not (ident.get("diff_sha256") or ident.get("untracked")):
        return ident
    h = hashlib.sha256()
    h.update((ident.get("commit") or "").encode())
    h.update((ident.get("diff_sha256") or "").encode())
    for rel, digest in sorted((ident.get("untracked") or {}).items()):
        h.update(f"{rel}\0{digest}\0".encode())
    key = h.hexdigest()[:16]
    d = os.path.join(RESULTS, "sources", key)
    if not os.path.isdir(d):  # immutable: written once
        tmp = d + ".tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        if ident.get("diff_sha256"):
            diff = source_diff(ROOT)  # the diff the identity hashed (checked: a tree that changed since is refused)
            if hashlib.sha256(diff).hexdigest()[:16] != ident["diff_sha256"]:
                shutil.rmtree(tmp, ignore_errors=True)
                raise RuntimeError("the working tree changed while its source was being archived; run again")
            with open(os.path.join(tmp, "diff.patch"), "wb") as f:
                f.write(diff)
        for rel in ident.get("untracked") or {}:
            dst = os.path.join(tmp, "untracked", rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(os.path.join(ROOT, rel), dst)
        with open(os.path.join(tmp, "identity.json"), "w") as f:
            json.dump(ident, f, indent=1, sort_keys=True)
        os.replace(tmp, d)
    ident["archive"] = os.path.relpath(d, ROOT)
    ident["archive_key"] = key
    return ident


def write(rec: dict, tag: str = "") -> str:
    d = os.path.join(RESULTS, rec["kind"])
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{rec['design']}__{rec['flow']}{('__' + tag) if tag else ''}.json")
    with open(path, "w") as f:
        json.dump(rec, f, indent=1, sort_keys=True)
        f.write("\n")
    return path


def load(kind: str | None = None) -> list[dict]:
    out = []
    for p in sorted(glob.glob(os.path.join(RESULTS, kind or "*", "*.json"))):
        with open(p) as f:
            out.append(dict(json.load(f), _file=os.path.relpath(p, ROOT)))
    return out
