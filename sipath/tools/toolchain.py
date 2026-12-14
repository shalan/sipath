"""The locked images' tools, probed (``python3 -m sipath toolchain [--check]``).

Runs each locked image (Docker, never pulled) and compares the versions its
tools report with the lock (``sipath.toolchain``, ``toolchain.json``).
"""
from __future__ import annotations

import re
import subprocess

from ..toolchain import LOCK, lock, pdk_status, qualified_record
from . import klayout, magic, netgen, yosys

# how each tool reports its version, per image layout: (command, regex); the adapters hold their own
PROBES = {
    "openroad": ("{openroad} -version", r"(\S+)"),
    "yosys": yosys.VERSION,
    "iverilog": ("iverilog -V", r"Icarus Verilog version (\S+)"),
    "verilator": ("verilator --version", r"Verilator (\S+)"),
    "klayout": klayout.VERSION,
    "magic": magic.VERSION,
    "cf-precheck": ("cf-precheck --version", r"cf-precheck (\S+)"),
    "netgen": netgen.VERSION,
    "cvc": ("cvc_rv --version", r"Version (\S+)"),
    "quaigh": ("quaigh --version", r"quaigh (\S+)"),
}


def probe(ref: str, platform: str, tools, openroad: str = "openroad") -> dict:
    """{tool: version} reported inside image ``ref`` (never pulled: a missing image is an error)."""
    out = {}
    for t in tools:
        cmd, rx = PROBES[t]
        r = subprocess.run(["docker", "run", "--rm", "--pull", "never", "--platform", platform, ref, "bash", "-c",
                            cmd.format(openroad=openroad)], capture_output=True, text=True, timeout=300)
        m = re.search(rx, (r.stdout or "") + (r.stderr or "")) if r.returncode == 0 else None
        out[t] = m.group(1) if m else f"error: {(r.stderr or r.stdout).strip().splitlines()[-1:] or r.returncode}"
    return out


def check(config) -> list[str]:
    """Differences between the configured images and the lock: an image that is
    not a locked one, or a tool whose version differs. Empty: matches."""
    from .openroad.session import ORFS_OPENROAD
    problems = []
    images = lock()["images"]
    locked = {v["ref"]: (k, v) for k, v in images.items() if v.get("ref")}
    unified = images.get("sipath", {})
    record = qualified_record(unified, config.platform)
    if record:
        locked[record["image"]] = ("sipath", unified)
    pre = getattr(config, "precheck_image", "") or images.get("precheck", {}).get("ref", "")
    by_ref = {}
    for role, ref in (("orfs", config.image), ("magic", config.magic_image), ("precheck", pre)):
        if ref:
            by_ref.setdefault(ref, []).append(role)
    for ref, roles in by_ref.items():
        field = "/".join(roles)
        if ref not in locked:
            problems.append(f"{field} {ref} is not a locked image ({LOCK})")
            continue
        name, entry = locked[ref]
        binary = config.openroad_binary or (ORFS_OPENROAD if name != "librelane_arm64" else "openroad")
        if name == "sipath" and not record:
            problems.append(f"{ref} has no release qualification for {config.platform}")
            continue
        if name != "sipath" and entry["platform"] != config.platform:
            problems.append(f"{ref} is locked for {entry['platform']}, configured {config.platform}")
            continue
        # A shared image must supply every assigned role. A tool's version in
        # the chosen image takes precedence over the legacy split-role version.
        required = {tool: version for role in roles for tool, version in images[role]["tools"].items()}
        required.update(entry["tools"])
        got = probe(ref, config.platform, required, binary)
        for tool, want in required.items():
            if got.get(tool) != want:
                problems.append(f"{name}: {tool} {got.get(tool)} (locked {want})")
    return problems


def main(argv) -> int:
    data = lock()
    for name, e in data["images"].items():
        platforms = ", ".join(e["platforms"]) if "platforms" in e else e["platform"]
        print(f"{name}: {e['ref'] or '(not published yet)'}\n  {e['tag']}, {platforms}; "
              + ", ".join(f"{t} {v}" for t, v in e["tools"].items()))
    for fam, e in data.get("pdks", {}).items():
        print(f"pdk {fam}: open_pdks {e['version']} ({', '.join(e['variants'])}); {e['source']}")
    if "--check" in argv:
        from ..config import Config
        from ..pdk import load as load_pdk
        problems = check(Config.load())
        for fam, e in data.get("pdks", {}).items():
            for v in e["variants"]:
                try:
                    st = pdk_status(load_pdk(v))
                except Exception as ex:  # a PDK that does not load is a problem, not a crash
                    problems.append(f"pdk {v}: {ex}")
                    continue
                if st and not st["match"]:
                    problems.append(f"pdk {v}: {st['tree']} is {st['version'] or 'of an unknown release'} "
                                    f"(locked {st['locked']})")
                if st and st["missing_libraries"]:
                    problems.append(f"pdk {v}: {st['tree']} lacks {', '.join(st['missing_libraries'])} "
                                    f"(python3 -m sipath install-pdk {fam})")
        print("\n".join(problems) if problems else "configured images and PDK trees match the lock")
        return 1 if problems else 0
    return 0
