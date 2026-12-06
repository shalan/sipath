"""Qualify a SiPath tools image (``python3 -m sipath qualify``).

An image is qualified for one architecture when, run as every image SiPath
uses (OpenROAD, Magic and precheck), it

1. reports the tool versions ``toolchain.json`` locks for it (``images.sipath.tools``), and
2. passes a suite of live test classes: real designs through the flow, with
   their assertions and regression limits (wall time excepted), the same
   classes CI runs (``sipath.tests.run_live``).

The result is a record (image, digest, platform, SiPath commit, tool versions,
each class's outcome) written as JSON. A passing record goes into
``toolchain.json`` under ``images.sipath.qualified.<arch>``; ``sipath doctor``
reports whether the image a run would use is qualified for this machine.

    python3 -m sipath qualify [--image REF] [--platform linux/arm64] [--suite quick|full]
                              [-j N] [--out FILE] [--keep DIR]
"""
from __future__ import annotations

import datetime
import json
import os
import platform as _platform
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from tempfile import TemporaryDirectory

from .image_release import precheck_passed

from ..toolchain import LOCK, lock, pinned

# the classes each suite runs: quick covers RTL to signoff, ECOs, hardened views and a parent built from
# them, Magic, the second PDK and the UART macro; full adds the high-speed library, a die with pads and
# macros, the OpenFrame harness with precheck and chip assembly, and the router edge cases
SUITES = {
    "quick": ["OpenRoad", "LiveRtl", "LiveSoftMacro", "LiveHardenedParent", "LiveMagic", "LiveIhp", "LiveUart",
              "LiveClkmix"],
}
SUITES["full"] = SUITES["quick"] + ["LiveHs", "LiveMcuDie", "LiveOpenFrame", "LiveDanglingNets", "MacroPdnNames"]


def host_arch() -> str:
    m = _platform.machine().lower()
    return {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(m, m)


def _digest(ref: str) -> str | None:
    if pinned(ref):
        return ref.split("@", 1)[1]
    r = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", ref], capture_output=True, text=True)
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def _commit() -> str | None:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run(["git", "-C", here, "describe", "--always", "--dirty", "--abbrev=12"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def run(ref: str, plat: str, suite: str = "quick", jobs: int = 2, keep: str | None = None) -> dict:
    """Probe ``ref`` and run the suite against it; the qualification record."""
    from .openroad.session import ORFS_OPENROAD
    from .toolchain import probe
    from ..tests.run_live import EXPECTED, run_class
    want = lock()["images"].get("sipath", {}).get("tools", {})
    rec = {"image": ref, "digest": _digest(ref), "platform": plat, "arch": plat.split("/")[-1],
           "sipath": _commit(), "suite": suite, "date": datetime.date.today().isoformat(),
           "host": f"{_platform.system()} {_platform.machine()}"}
    got = probe(ref, plat, list(want), ORFS_OPENROAD) if want else {}
    rec["tools"] = got
    rec["tool_mismatches"] = {t: {"locked": v, "image": got.get(t)} for t, v in want.items() if got.get(t) != v}
    if not want:
        rec["tool_mismatches"] = {"lock": f"no images.sipath.tools in {LOCK}"}
    env = dict(os.environ, SIPATH_OPENROAD_IMAGE=ref, SIPATH_MAGIC_IMAGE=ref, SIPATH_PRECHECK_IMAGE=ref,
               SIPATH_PLATFORM=plat, SIPATH_RUNTIME="docker", SIPATH_LIMITS_IGNORE="max_runtime_s")
    if not pinned(ref):
        env["SIPATH_REQUIRE_DIGEST"] = "0"
    if keep:
        env["SIPATH_TEST_KEEP"] = os.path.abspath(keep)
    if not env.get("SIPATH_THREADS"):
        from ..config import Config
        env["SIPATH_THREADS"] = str(max(1, Config().threads // max(1, jobs)))
    names = sorted(SUITES[suite], key=lambda n: -EXPECTED.get(n, 60))
    rec["classes"] = {}
    source = subprocess.run(["git", "-C", os.path.dirname(__file__), "rev-parse", "HEAD"],
                            capture_output=True, text=True)
    rec["source_commit"] = source.stdout.strip() if source.returncode == 0 else None
    env.pop("SIPATH_QUALIFY_PRECHECK_REPORT", None)
    with TemporaryDirectory(prefix="sipath-qualification-") as directory, ThreadPoolExecutor(max_workers=jobs) as ex:
        report = Path(directory, "precheck.json")
        if suite == "full":
            if "LiveOpenFrame" not in names:
                raise ValueError("full qualification requires LiveOpenFrame")
            env["SIPATH_QUALIFY_PRECHECK_REPORT"] = str(report)
        for fu in as_completed([ex.submit(run_class, n, env) for n in names]):
            r = fu.result()
            ok = r["rc"] == 0 and r["tests"] > 0 and r["skipped"] < r["tests"]
            if suite == "full" and r["class"] == "LiveOpenFrame":
                rec["openframe_precheck"] = json.loads(report.read_text()) if report.is_file() else None
                if r["skipped"] or not precheck_passed(rec, env["SIPATH_PRECHECK_IMAGE"]):
                    ok = False
                    r["output"] += "\nMissing passing OpenFrame cf-precheck and LVS for the candidate image."
            rec["classes"][r["class"]] = {"ok": ok, "tests": r["tests"], "skipped": r["skipped"],
                                          "seconds": r["seconds"]}
            skips = f" ({r['skipped']} skipped)" if r["skipped"] else ""
            print(f"  {r['class']:<20} {'ok' if ok else 'FAILED'}  {r['tests']:>3} tests{skips}"
                  f"  {r['seconds']:>8.1f} s", flush=True)
            if not ok:
                tail = r["output"][-4000:]
                rec["classes"][r["class"]]["tail"] = tail
                print(tail, flush=True)
    rec["qualified"] = not rec["tool_mismatches"] and all(c["ok"] for c in rec["classes"].values())
    return rec


def status(ref: str, arch: str | None = None) -> dict | None:
    """The lock's qualification record of image ``ref`` for ``arch`` (default: this machine), or None."""
    e = lock()["images"].get("sipath") or {}
    if e.get("ref") != ref:
        return None
    return (e.get("qualified") or {}).get(arch or host_arch())


def main(argv) -> int:
    args = list(argv)

    def opt(name, default=None):
        if name in args:
            i = args.index(name)
            v = args[i + 1]
            del args[i:i + 2]
            return v
        return default
    if "--help" in args or "-h" in args:
        print(__doc__)
        return 0
    entry = lock()["images"].get("sipath") or {}
    ref = opt("--image", entry.get("ref"))
    if not ref:
        print(f"no image: give --image, or lock images.sipath in {LOCK}")
        return 2
    plat = opt("--platform", f"linux/{host_arch()}")
    suite = opt("--suite", "quick")
    if suite not in SUITES:
        print(f"--suite {suite}: one of {', '.join(SUITES)}")
        return 2
    jobs = int(opt("-j", "2"))
    out = opt("--out", f"qualification-{plat.split('/')[-1]}.json")
    keep = opt("--keep")
    print(f"qualifying {ref} ({plat}), suite {suite}: {', '.join(SUITES[suite])}", flush=True)
    rec = run(ref, plat, suite, jobs, keep)
    with open(out, "w") as f:
        json.dump(rec, f, indent=1)
        f.write("\n")
    for t, m in rec["tool_mismatches"].items():
        print(f"  tool {t}: {m}")
    print(f"{'QUALIFIED' if rec['qualified'] else 'NOT QUALIFIED'}: {ref} on {plat} (record {out})")
    return 0 if rec["qualified"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
