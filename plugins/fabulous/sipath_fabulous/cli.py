"""Command-line entry point shared by the example and installed plugin."""
import argparse
import json
from .build import build


def main(argv=None):
    parser = argparse.ArgumentParser(description="Harden FABulous tiles and a routed SKY130 fabric")
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("tile", "fabric"):
        cmd = sub.add_parser(name)
        cmd.add_argument("manifest")
        if name == "tile":
            cmd.add_argument("tile")
        cmd.add_argument("workdir")
    args = parser.parse_args(argv)
    print(json.dumps(build(args.manifest, args.workdir, getattr(args, "tile", None)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
