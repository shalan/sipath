# SPDX-License-Identifier: Apache-2.0
"""Prepare a standalone SKY130A parent around one verified DFFRAM 1RW1R."""

import hashlib
import io
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from sipath.designfile import hardened_entry

REVISION = "a1ba2f245e7adefc3e78ac12f1553e585e5a658a"
BASE = f"https://raw.githubusercontent.com/AUCOHL/DFFRAM/{REVISION}/benchmarks/orram/local-read"
SHA256 = {
    "128x32": "43d9721d5c563455b65fe4fb118ea507702476d7de149a4c2f53f94de0a6dcec",
    "256x32": "9f8351f27f76e828e0effc1f1e92be33beb0336cb8ca23982188235dcf85555c",
}


def prepare_parent(size, workdir, archive=None):
    """Verify the exact archive before unpacking. Leave the child views unchanged."""
    if workdir.exists() or workdir.is_symlink():
        raise FileExistsError(f"choose a new parent directory: {workdir}")
    words = int(size.split("x")[0])
    master = f"RAM{words}_1RW1R"
    if archive is None:
        with urlopen(f"{BASE}/{master}-views.tar.xz", timeout=90) as response:
            payload = response.read()
    else:
        payload = archive.read_bytes()
    if hashlib.sha256(payload).hexdigest() != SHA256[size]:
        raise ValueError(f"SHA-256 mismatch for {master}-views.tar.xz at {REVISION}")

    workdir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=workdir.parent) as stage:
        root = Path(stage)
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:xz") as bundle:
            for item in bundle:
                path = Path(item.name)
                if not item.isfile() or ".." in path.parts or path.parts[:1] != (master,):
                    raise ValueError(f"unexpected archive member: {item.name}")
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.extractfile(item) as src, target.open("xb") as dest:
                    dest.write(src.read())
        entry = hardened_entry(str(root / master))
        status = entry.get("signoff", {})
        if status.get("pass") is not True or status.get("failures") != []:
            raise ValueError(f"{master} requires a passing child signoff")
        for name in ("parent.yaml", "parent.v"):
            template = Path(__file__).with_name(name + ".in").read_text()
            (root / name).write_text(template.format(
                master=master, msb=words.bit_length() - 2, height=540 if words == 128 else 976,
            ))
        (root / "parent.sdc").write_bytes(Path(__file__).with_name("parent.sdc").read_bytes())
        root.rename(workdir)
    return workdir / "parent.yaml"
