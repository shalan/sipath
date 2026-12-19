"""Validate native qualification artifacts before publishing a multi-architecture tag."""
import argparse
import json
from pathlib import Path

if __package__:
    from ..toolchain import distinct_children, full_qualification, lock
else:  # The publish job runs this file directly, without installing SiPath or its dependencies.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from toolchain import distinct_children, full_qualification, lock


def release_refs(directory, repository, revision):
    """Return the two tested child manifests, or refuse the entire release."""
    refs = []
    for arch in ("amd64", "arm64"):
        ref = (directory / f"ref-{arch}.txt").read_text().strip()
        record = json.loads((directory / f"qualification-{arch}.json").read_text())
        if (ref.split("@")[0] != repository
                or not full_qualification(record, ref, "linux/" + arch, lock()["images"]["sipath"]["tools"], revision)):
            raise ValueError(f"{arch}: incomplete or inconsistent native qualification for {ref!r}")
        refs.append(ref)
    if not distinct_children(refs):
        raise ValueError("both platforms identify the same child manifest")
    return refs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    parser.add_argument("revision")
    parser.add_argument("--directory", type=Path, default=Path("."))
    args = parser.parse_args()
    for child in release_refs(args.directory, args.repository, args.revision):
        print(child)
