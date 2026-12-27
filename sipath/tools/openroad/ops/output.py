"""Output checks for OpenROAD commands that can also fail for design reasons."""
from __future__ import annotations

import os
import re
import stat

from ..session import TclError


def _identity(path):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        raise OSError(f"cannot write output {path}: not a regular file")
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


def _write_error(value, transcript, paths):
    # Inspect only the actual diagnostic, never the Tcl script or unrelated router messages.
    # write_spef can log RCX-0137 and let the subsequent read_spef throw.
    # A full filesystem or a C++ stream exception can omit the filename entirely.
    if paths and re.search(r"no space left on device|disk quota exceeded|read-only file system|"
                           r"ios_base::\w+.*iostream_category", value, re.IGNORECASE):
        return ", ".join(paths)
    diagnostics = [value]
    diagnostics.extend(line for line in transcript.splitlines()
                       if line.startswith(f"[ERROR {value}]") or "[INFO RCX-0137]" in line)
    for line in diagnostics:
        if not re.search(r"(?i)\b(?:(?:unable to|failed to|cannot|can't|could not|couldn't) "
                         r"(?:open|write|close|rename)|error (?:opening|writing|closing)|"
                         r"no space left on device|permission denied)\b", line):
            continue
        for path in paths:
            # write_def writes a numbered sibling before renaming it into place.
            if re.search(rf"""(?:^|[\s'"{{]){re.escape(path)}(?:\.\d+)?(?:$|[\s'":}}])""", line):
                return path
    return None


def _cut_short(path, ending):
    """A full disk leaves only the start of a file. The writer may not notice, and a later read of it fails instead."""
    with open(path, "rb") as f:
        f.seek(-min(os.path.getsize(path), 64), os.SEEK_END)
        return not f.read().rstrip().endswith(ending)


def run(s, script, *required, optional=None, open_error=None, nonempty=False, ending=b"", check=True):
    """Raise OSError on a failed output. A router error alone is not evidence of a failed write.

    ``ending``: how each complete required file ends."""
    paths = tuple(map(os.fspath, required))
    outputs = paths + ((os.fspath(optional),) if optional else ())
    before = {p: _identity(p) for p in paths}
    try:
        result = s.run(script) if check else s.run(script, check=False)
    except TclError as exc:
        if open_error and exc.result == open_error:
            failed = paths[0]
        else:
            failed = _write_error(exc.result, exc.transcript, outputs) or next(
                (p for p in paths if ending and _identity(p) not in (None, before[p]) and _cut_short(p, ending)), None)
        if failed:
            raise OSError(f"cannot write output {failed}: {exc}") from exc
        raise
    if not check and result.rc:
        if failed := _write_error(result.value, result.output, outputs):
            raise OSError(f"cannot write output {failed}: {result.value}")
        return result  # Keep the caller's policy for an unavailable analysis.
    # Some writers return success even if opening or closing the output failed.
    # Re-routing can reuse a filename, so the previous round's report is insufficient.
    for path, previous in before.items():
        current = _identity(path)
        if current is None or current == previous:
            raise OSError(f"OpenROAD did not write output {path}")
        if nonempty and current[-1] == 0:
            raise OSError(f"OpenROAD wrote an empty output {path}")
        if ending and _cut_short(path, ending):
            raise OSError(f"OpenROAD wrote an incomplete output {path}")
    return result
