"""The live test classes in parallel processes (P1.3).

    python3 -m sipath.tests.run_live [-j N] [Class ...] [--keep DIR]

Each class of ``sipath.tests.test_live`` runs in its own ``python3 -m unittest``
process, longest first (mcu8, dominated by its LVS, starts at once), at most
``N`` at a time (default 4). The run's OpenROAD threads are shared among them:
each process gets ``threads // N`` unless ``SIPATH_THREADS`` is set. ``--keep``
keeps every run's outputs under DIR (``SIPATH_TEST_KEEP``). Prints each class's
result and wall time and the slowest tests; exits 1 when any class fails, and
when a class executes no tests or skips every test unless ``--allow-skips``.
A missing unittest summary or a failing subprocess always fails the run.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed

# rough wall times (s) on the reference machine, for the order only (longest first)
EXPECTED = {"LiveCrashBundle": 30, "LiveDanglingNets": 30, "MacroPdnNames": 10, "LiveMcuDie": 2900, "LiveOpenFrame": 2400, "LiveSoftMacro": 300, "LiveMacroPlacers": 120, "LiveHs": 220, "LiveRtl": 90, "LiveAdaptive": 60, "LiveResume": 40,
            "LiveCancel": 200, "LiveBudget": 90, "LiveFork": 60, "LiveDocs": 200, "LiveBoundedSearch": 150,
            "LiveMcp": 30, "LiveIhp": 30, "LiveScale": 10, "LiveIhpRing": 10, "LiveSkyDies": 90, "OpenRoad": 5, "LiveMagic": 15,
            "LiveHardenedParent": 400, "LiveClkmix": 400,
            "LiveUart": 300, "LiveTwoRail": 240, "LiveOpenFrameUart": 3600, "LiveRouteSearchMacro": 900, "LiveRouteSearchOpenFrame": 3600}  # initial scheduling estimates


def live_classes() -> list[str]:
    from . import test_live
    return sorted(n for n, c in vars(test_live).items()
                  if isinstance(c, type) and issubclass(c, unittest.TestCase) and c.__module__ == test_live.__name__)


def select_group(request: str, group: str, matrix: list[dict], available: list[str]) -> list[str]:
    """Resolve every explicit dispatch name exactly once before any group can skip."""
    names = list(dict.fromkeys(request.split()))
    if not names:
        raise ValueError("classes contains only whitespace")
    if sum(row["group"] == group for row in matrix) != 1:
        raise ValueError(f"unknown or duplicate live group {group!r}")
    owners = {}
    for row in matrix:
        for name in row["classes"].split():
            owners.setdefault(name, []).append(row["group"])
    invalid = [n for n in names if n not in available or len(owners.get(n, [])) != 1]
    if invalid:
        raise ValueError(f"unknown or ambiguously assigned live classes: {', '.join(invalid)}")
    return [n for n in names if owners[n][0] == group]


def run_class(name: str, env: dict) -> dict:
    t0 = time.time()
    timing = ["--durations", "0"] if sys.version_info >= (3, 12) else []
    p = subprocess.run([sys.executable, "-m", "unittest", "-v", *timing, f"sipath.tests.test_live.{name}"],
                       env=env, capture_output=True, text=True)
    out = p.stdout + p.stderr
    # unittest writes its summary to stderr. A class skipped in setUpClass
    # reports zero tests and one skip. Ignore incidental output from tests.
    ran = re.findall(r"^Ran (\d+) tests? in ", p.stderr, re.M)
    skipped = re.findall(r"^(?:OK|FAILED) \([^\n]*?skipped=(\d+)", p.stderr, re.M)
    rc = p.returncode
    if not rc and not ran:
        rc, out = 1, out + "\nmissing unittest summary: cannot establish that any tests ran"
    durations = [(float(s), t) for s, t in re.findall(r"^([\d.]+)s\s+(test_\w+)", out, re.M)]
    return {"class": name, "rc": rc, "seconds": round(time.time() - t0, 1),
            "tests": int(ran[-1]) if ran else 0, "skipped": int(skipped[-1]) if skipped else 0,
            "durations": durations, "output": out}


def main(argv) -> int:
    if argv[:1] == ["--select-group"]:
        from pathlib import Path
        import yaml
        workflow = yaml.safe_load(Path(".github/workflows/live.yml").read_text())
        matrix = workflow["jobs"]["live"]["strategy"]["matrix"]["include"]
        try:
            print(" ".join(select_group(os.environ.get("CLASSES", ""), argv[1], matrix, live_classes())))
        except (ValueError, IndexError) as exc:
            print(f"invalid live dispatch: {exc}", file=sys.stderr)
            return 1
        return 0
    jobs, keep, names, allow_skips, it = 4, None, [], False, iter(argv)
    for a in it:
        if a == "-j":
            jobs = int(next(it))
        elif a == "--keep":
            keep = next(it)
        elif a == "--allow-skips":
            allow_skips = True
        else:
            names.append(a)
    names = names or live_classes()
    names.sort(key=lambda n: -EXPECTED.get(n, 60))
    from sipath.config import Config
    env = dict(os.environ)
    if not env.get("SIPATH_THREADS"):
        env["SIPATH_THREADS"] = str(max(1, Config().threads // max(1, min(jobs, len(names)))))
    if keep:
        env["SIPATH_TEST_KEEP"] = os.path.abspath(keep)
    print(f"{len(names)} live classes, {jobs} at a time, {env['SIPATH_THREADS']} OpenROAD threads each", flush=True)
    t0 = time.time()
    results = []
    with ThreadPoolExecutor(max_workers=jobs) as ex:  # reported as each class finishes
        for fu in as_completed([ex.submit(run_class, n, env) for n in names]):
            r = fu.result()
            if r["rc"] == 0 and r["skipped"] >= r["tests"] and not allow_skips:
                r["rc"], r["output"] = 1, r["output"] + "\nno tests ran or every test skipped: nothing was tested"
            status = "ok" if r["rc"] == 0 else "FAILED"
            skips = f" ({r['skipped']} skipped)" if r["skipped"] else ""
            print(f"  {r['class']:<16} {status}  {r['tests']:>3} tests{skips}  {r['seconds']:>8.1f} s", flush=True)
            results.append(r)
    wall = time.time() - t0
    failed = [r for r in results if r["rc"] != 0]
    print(f"\n{sum(r['tests'] for r in results)} tests in {wall:.0f} s wall "
          f"({sum(r['seconds'] for r in results):.0f} s of class time); {len(failed)} classes failed")
    slow = sorted(((d, f"{r['class']}.{t}") for r in results for d, t in r["durations"]), reverse=True)[:10]
    if slow:
        print("slowest tests (setUpClass not included):")
        for d, t in slow:
            print(f"  {d:8.1f} s  {t}")
    for r in failed:
        print(f"\n===== {r['class']} =====\n" + r["output"][-6000:])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
