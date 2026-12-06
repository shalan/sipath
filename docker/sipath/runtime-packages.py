"""List distribution packages supplying ELF dependencies for the shipped EDA tools."""
import os
import re
import subprocess
from pathlib import Path

roots = [
    "/OpenROAD-flow-scripts/tools/install/OpenROAD",
    "/OpenROAD-flow-scripts/tools/install/yosys",
    "/usr/lib/klayout",
    "/usr/local/lib/magic",
    "/usr/local/lib/netgen",
    "/usr/local/bin/cvc_rv",
    "/opt/orfs-python",
    "/opt/precheck",
]

libraries = set()
for root in map(Path, roots):
    if not root.exists():
        raise SystemExit(f"missing runtime payload: {root}")
    for path in ([root] if root.is_file() else root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as file:
            if file.read(4) != b"\x7fELF":
                continue
        proc = subprocess.run(["ldd", path], capture_output=True, text=True)
        if "=> not found" in proc.stdout:
            raise SystemExit(f"{path}: {proc.stdout}")
        for lib in re.findall(r"(?:=>\s+|^\s*)(/\S+)\s+\(", proc.stdout, re.MULTILINE):
            lib = os.path.realpath(lib)
            if lib.startswith("/usr/lib/") and not lib.startswith("/usr/lib/klayout/"):
                libraries.add(lib)

# Query canonical paths to handle usrmerge. This fails the build for an unowned system library.
owners = subprocess.check_output(["dpkg-query", "-S", *sorted(libraries)], text=True)
for package in sorted({line.split(": ", 1)[0] for line in owners.splitlines()}):
    print(package)
