"""``python3 -m sipath_sift docs [out.md]``: write SiFT's reference page (default: docs/reference.md next to the
package in a checkout, else stdout)."""
import os
import sys


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "docs":
        print(__doc__.strip(), file=sys.stderr)
        return 2
    from .reference import text, write
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if len(argv) > 1:
        print(write(argv[1]))
    elif os.path.isfile(os.path.join(root, "pyproject.toml")) and os.path.isdir(os.path.join(root, "tests")):
        print(write(os.path.join(root, "docs", "reference.md")))
    else:  # an installed package: never into site-packages
        print(text())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
