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


def qualified_record(entry: dict, target: str) -> dict | None:
    """Published child manifest and full qualification evidence for this platform."""
    index = entry.get("ref") or ""
    record = (entry.get("qualified") or {}).get(target.removeprefix("linux/")) or {}
    child = record.get("image") or ""
    digest = record.get("digest") or ""
    precheck = record.get("openframe_precheck") or {}
    if (target in entry.get("platforms", []) and re.fullmatch(r".+@sha256:[0-9a-f]{64}", index)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", digest) and child == index.split("@")[0] + "@" + digest
            and record.get("platform") == target and record.get("qualified") is True and record.get("suite") == "full"
            and precheck.get("pass") is True and precheck.get("image") == child and "lvs" in precheck.get("passed", [])):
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
