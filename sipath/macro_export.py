"""Publish a complete, verified hard-macro directory in one filesystem operation."""
import ctypes
import errno
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


def _publish_directory(staged, output):
    try:
        os.replace(staged, output)
        return
    except OSError as exc:
        if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
            raise
    # POSIX rename cannot replace a nonempty directory. Linux and macOS have
    # an atomic exchange operation; on unsupported filesystems leave the old
    # directory intact. The caller owns staged and removes the superseded copy.
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(staged), os.fsencode(output)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        rc = libc.renamex_np(src, dst, 0x2)  # RENAME_SWAP
    elif hasattr(libc, "renameat2"):
        rc = libc.renameat2(-100, src, -100, dst, 0x2)  # AT_FDCWD, RENAME_EXCHANGE
    else:
        raise OSError(errno.ENOTSUP, "atomic replacement of a nonempty macro directory unavailable", str(output))
    if rc != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(output))


def publish(views, outdir, report, attempt):
    output = Path(outdir).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    source = Path(views["dir"])
    files = {p.name for p in source.iterdir()}
    # The selected attempt records every expected view, including optional CDL
    # and each corner model. A lost file must fail even when resuming old runs.
    paths = [views[k] for k in ("macro_yaml", "lef", "gds", "verilog", "verilog_pwr")]
    paths.extend([*views["lib"].values(), *views["spef"].values()])
    if views.get("cdl"):
        paths.append(views["cdl"])
    files.update(Path(path).name for path in paths)
    names = files | {"signoff.json", "sipath-export.json"}
    # Serialize publishers across the exchange, so an earlier directory cannot
    # be mistaken for the current one while preserving user-supplied files.
    parent = os.open(output.parent, os.O_RDONLY)
    try:
        fcntl.flock(parent, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix=".sipath-export-", dir=output.parent) as tmp:
            stage = Path(tmp, "bundle")
            stage.mkdir()
            if output.exists():
                old_names = set(names)
                manifest = output / "sipath-export.json"
                if manifest.is_file():
                    old_names.update(json.loads(manifest.read_text())["files"])
                shutil.copytree(output, stage, dirs_exist_ok=True, symlinks=True,
                                ignore=lambda path, entries: old_names if Path(path) == output else ())
            for name in sorted(files):
                shutil.copy2(source / name, stage / name)
            # what is published is what the views step wrote: a truncated, replaced or extra file stops the
            # export before the previous one is touched (#97)
            from .fingerprint import file_hash
            digests = views.get("digests") or {}
            bad = sorted(n for n in files if not digests.get(n) or file_hash(str(stage / n)) != digests[n])
            if bad:
                raise ValueError(f"views in {source} differ from what the views step wrote ({bad[:8]}): run it "
                                 "again (without --resume, or remove that attempt)")
            shutil.copy2(report, stage / "signoff.json")
            (stage / "sipath-export.json").write_text(json.dumps(
                {"attempt": attempt, "report": "signoff.json", "files": sorted(names),
                 "digests": {n: digests[n] for n in sorted(files)}}, indent=2) + "\n")
            _publish_directory(stage, output)
    finally:
        os.close(parent)
