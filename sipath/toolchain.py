"""Locked toolchain (P1.6): the images SiPath is tested with, pinned by digest,
the tool versions inside them and the open_pdks release (``toolchain.json``).
This module reads the lock (core: no tool runs here); probing the images'
tools is ``sipath.tools.toolchain``.

The run configuration's default images come from here, and a run refuses an
image that is not pinned by digest unless ``require_digest`` is turned off
(``SIPATH_REQUIRE_DIGEST=0``).

    python3 -m sipath toolchain            the locked images and versions
    python3 -m sipath toolchain --check    the configured images' tool versions against the lock
"""
from __future__ import annotations

import json
import os
import platform
import re

if __package__:
    from .precheck_inventory import PRECHECK_INVENTORIES, precheck_inventory_error
else:  # tools/image_release.py runs directly on the publish runner.
    from precheck_inventory import PRECHECK_INVENTORIES, precheck_inventory_error

LOCK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "toolchain.json")

def lock() -> dict:
    with open(LOCK) as f:
        return json.load(f)


def image(name: str) -> str:
    """The locked reference (name@sha256:...) of image ``name`` (orfs, magic, librelane_arm64)."""
    return lock()["images"][name]["ref"]


def pinned(ref: str) -> bool:
    return "@sha256:" in ref


def host_platform() -> str:
    arch = platform.machine().lower()
    return "linux/" + {"aarch64": "arm64", "x86_64": "amd64"}.get(arch, arch)


# the classes each suite runs: quick covers RTL to signoff, ECOs, hardened views and a parent built from
# them, Magic, the second PDK and the UART macro; full adds the high-speed library, a die with pads and
# macros, the OpenFrame harness with precheck and chip assembly, and the router edge cases
SUITES = {
    "quick": ["OpenRoad", "LiveRtl", "LiveSoftMacro", "LiveHardenedParent", "LiveMagic", "LiveIhp", "LiveUart",
              "LiveClkmix"],
}
SUITES["full"] = SUITES["quick"] + ["LiveHs", "LiveMcuDie", "LiveOpenFrame", "LiveDanglingNets", "MacroPdnNames"]


def precheck_passed(record, image):
    result = record.get("openframe_precheck")
    if not isinstance(result, dict):
        return False
    if result.get("image") != image or result.get("pass") is not True or result.get("failed", []) != []:
        return False
    passed, skipped = result.get("passed"), result.get("skipped")
    if not all(isinstance(group, list) and all(isinstance(name, str) for name in group)
               for group in (passed, skipped)):
        return False
    names = passed + skipped
    version = result.get("version")
    # Full qualification never opts out of a required check. Only Magic DRC
    # is optional in the default OpenFrame profile.
    if precheck_inventory_error(version, passed) or len(names) != len(set(names)):
        return False
    return set(names) <= PRECHECK_INVENTORIES[version]


def qualification_evidence(record, runtime, tools):
    """Check the component results independently of the producer's qualified flag."""
    version = record.get("record_version", 1)
    suite = record.get("suite")
    classes, pdks, paths = (record.get(k) for k in ("classes", "pdks", "executables"))
    if (type(version) is not int or version not in (1, 2) or not isinstance(suite, str) or suite not in SUITES
            or not all(isinstance(x, dict) and x for x in (classes, pdks, paths, tools))
            or record.get("runtime_image") != runtime or record.get("tools") != tools
            or record.get("tool_mismatches") != {} or not set(SUITES[suite]).issubset(classes)
            or not all(isinstance(paths.get(k), str) and paths[k] for k in [*tools, "iverilog", "verilator"])):
        return False
    for name, result in classes.items():
        if not isinstance(result, dict) or result.get("ok") is not True:
            return False
        tests, skips = result.get("tests"), result.get("skipped")
        if type(tests) is not int or type(skips) is not int or not 0 <= skips < tests:
            return False
        if name == "LiveOpenFrame" and skips:
            return False
    if suite == "full" and (not precheck_passed(record, runtime)
                            or record["openframe_precheck"].get("version") != tools.get("cf-precheck")):
        return False
    # The original records predate IHP provenance. New producers record every locked variant.
    data = lock()
    versions = {v: family["version"] for family in data["pdks"].values() for v in family["variants"]}
    required = set(versions)
    if version == 1:
        legacy = data.get("qualification_v1", {})
        if not legacy or record.get("source_commit") != legacy.get("source_commit"):
            return False
        required = set(legacy["variants"])
    if not required or not required.issubset(pdks):
        return False
    for name, info in pdks.items():
        if not isinstance(info, dict) or info.get("match") is not True or info.get("missing_libraries") != []:
            return False
        got, wanted = info.get("version"), versions.get(name)
        if (not wanted or info.get("locked") != wanted or not isinstance(got, str)
                or not re.fullmatch(r"[0-9a-f]{7,40}", got) or not wanted.startswith(got)):
            return False
    return True


def full_qualification(record, image, platform_name, tools, revision=None):
    """Promotion also pins the source revision. The runtime can consume an earlier release."""
    if not isinstance(record, dict) or not isinstance(image, str) or not re.fullmatch(r".+@sha256:[0-9a-f]{64}", image):
        return False
    arch = platform_name.removeprefix("linux/")
    host = str(record.get("host", "")).split()
    native = {"amd64": ("x86_64", "amd64"), "arm64": ("aarch64", "arm64")}
    source = record.get("source_commit")
    return bool(record.get("qualified") is True and record.get("suite") == "full"
                and record.get("image") == image and record.get("digest") == image.split("@")[-1]
                and record.get("platform") == platform_name and record.get("arch") == arch
                and host and host[-1].lower() in native.get(arch, ())
                and isinstance(source, str) and re.fullmatch(r"[0-9a-f]{40}", source)
                and source != "0" * 40 and (revision is None or source == revision)
                and qualification_evidence(record, image, tools))


def distinct_children(refs) -> bool:
    """One platform-specific manifest per architecture, independent of repository spelling."""
    seen = set()
    for ref in refs:
        if not isinstance(ref, str) or not re.fullmatch(r".+@sha256:[0-9a-f]{64}", ref):
            return False
        digest = ref.rsplit("@", 1)[1]
        if digest in seen:
            return False
        seen.add(digest)
    return True


def qualified_record(entry: dict, target: str) -> dict | None:
    """Published child manifest and full qualification evidence for this platform."""
    index = entry.get("ref") or ""
    records = entry.get("qualified")
    if not isinstance(records, dict):
        return None
    record = records.get(target.removeprefix("linux/"))
    child = record.get("image") if isinstance(record, dict) else None
    if (target in entry.get("platforms", []) and isinstance(index, str)
            and re.fullmatch(r".+@sha256:[0-9a-f]{64}", index) and isinstance(child, str)
            and child.split("@")[0] == index.split("@")[0]
            and full_qualification(record, child, target, entry.get("tools"))
            and all(isinstance(r, dict) and r.get("source_commit") == record["source_commit"]
                    for r in records.values())
            and distinct_children(r.get("image") for r in records.values())):
        return record
    return None


def runtime_defaults(target=None):
    images = lock()["images"]
    target = target or host_platform()
    record = qualified_record(images.get("sipath", {}), target)
    if record:
        return dict(platform=target, image=record["image"], magic_image=record["image"], precheck_image=record["image"])
    return dict(platform=images["orfs"]["platform"], image=images["orfs"]["ref"],
                magic_image=images["magic"]["ref"], precheck_image=images["precheck"]["ref"])


def pdk_release(tree: str, variants=()) -> str | None:
    """The release of an installed tree or a variant in a foundry Git checkout."""
    src = os.path.join(tree, "SOURCES")
    if os.path.isfile(src):
        with open(src, errors="replace") as f:
            m = re.search(r"^(?:open_pdks|IHP-Open-PDK)\s+([0-9a-f]{7,40})\b", f.read(), re.M)
        if m:
            return m.group(1)
    m = re.search(r"/versions/([0-9a-f]{7,40})/", os.path.realpath(tree) + "/")
    if m:
        return m.group(1)
    # LibreLane uses a Git checkout of the foundry PDK directly. Only probe
    # the expected repository root, never an unrelated enclosing workspace.
    root, variant = os.path.split(os.path.realpath(tree))
    if variant in variants and os.path.isdir(os.path.join(tree, "libs.ref")) and os.path.exists(os.path.join(root, ".git")):
        import subprocess
        try:
            head = subprocess.check_output(["git", "-C", root, "rev-parse", "--verify", "HEAD"],
                                           stderr=subprocess.DEVNULL, text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            return None
        if re.fullmatch(r"[0-9a-f]{40}", head):
            return head
    return None


def pdk_status(pdk) -> dict | None:
    """The PDK's release against the lock: {family, tree, version, locked,
    match}; None for a PDK without a pinned release (e.g. ORFS platform files,
    pinned with their image)."""
    rel = getattr(pdk, "release", None) or {}
    family = rel.get("family")
    entry = lock().get("pdks", {}).get(family) if family else None
    if not entry:
        return None
    tree = rel.get("tree", "")
    got = pdk_release(tree, entry.get("variants", ())) if tree and os.path.isdir(tree) else None
    profile = rel.get("profile")
    want = entry["profiles"][profile] if profile else entry["version"]
    missing = [lib for lib in entry.get("libraries", [])
               if tree and os.path.isdir(tree) and not os.path.isdir(os.path.join(tree, "libs.ref", lib))]
    return {"family": family, "tree": tree, "version": got, "locked": want,
            "match": bool(got) and (want.startswith(got) or got.startswith(want)), "missing_libraries": missing}


def require_pdk(pdk, config) -> dict | None:
    """``pdk_status``, raising when the tree is of another release (or of an
    unknown one) and ``config.require_pdk_release`` is on."""
    st = pdk_status(pdk)
    if st and not st["match"] and getattr(config, "require_pdk_release", True):
        if (pdk.release or {}).get("profile"):
            raise RuntimeError(f"PDK {pdk.name} requires {st['family']} at {st['locked']}; "
                               f"point PDK_ROOT to that checkout (found {st['version']} in {st['tree']})")
        found = f"release {st['version']}" if st["version"] else "no release (no SOURCES file, not a ciel version)"
        raise RuntimeError(f"PDK {pdk.name}: {st['tree']} has {found}; SiPath is locked to open_pdks "
                           f"{st['locked']} ({LOCK}). Run `python3 -m sipath install-pdk {st['family']}`, or set "
                           "SIPATH_REQUIRE_PDK=0 to run anyway (the run records the release it used)")
    return st


def install_command(family: str, pdk_root: str | None = None) -> list[str]:
    """The ciel command that installs and enables the locked release of ``family``."""
    entry = lock().get("pdks", {}).get(family)
    if not entry:
        raise ValueError(f"no locked PDK family {family!r}; locked: {sorted(lock().get('pdks', {}))}")
    root = os.path.expanduser(pdk_root or os.environ.get("PDK_ROOT") or "~/.ciel")
    libs = [a for lib in entry.get("libraries", []) for a in ("-l", lib)]  # ciel's default set lacks some
    return ["ciel", "enable", "--pdk-root", root, "--pdk-family", family, *libs, entry["version"]]
