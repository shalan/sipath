"""Validate native qualification artifacts before publishing a multi-architecture tag."""
import argparse
import json
import re
from pathlib import Path


def precheck_passed(record, image):
    result = record.get("openframe_precheck") or {}
    return result.get("image") == image and result.get("pass") is True and "lvs" in result.get("passed", [])


def release_refs(directory, repository, revision):
    """Return the two tested child manifests, or refuse the entire release."""
    refs = []
    for arch in ("amd64", "arm64"):
        ref = (directory / f"ref-{arch}.txt").read_text().strip()
        record = json.loads((directory / f"qualification-{arch}.json").read_text())
        prefix = repository + "@"
        if not ref.startswith(prefix) or not re.fullmatch(r"sha256:[0-9a-f]{64}", ref[len(prefix):]):
            raise ValueError(f"{arch}: invalid candidate manifest {ref!r}")
        if (record.get("image") != ref or record.get("digest") != ref[len(prefix):]
                or record.get("platform") != "linux/" + arch or record.get("arch") != arch
                or record.get("source_commit") != revision):
            raise ValueError(f"{arch}: qualification belongs to another image, platform or source commit")
        frame = (record.get("classes") or {}).get("LiveOpenFrame") or {}
        if (record.get("suite") != "full" or record.get("qualified") is not True or frame.get("ok") is not True
                or frame.get("tests", 0) < 1 or frame.get("skipped") != 0 or not precheck_passed(record, ref)):
            raise ValueError(f"{arch}: full qualification with a passing OpenFrame cf-precheck and LVS is required")
        refs.append(ref)
    if refs[0] == refs[1]:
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
