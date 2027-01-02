"""Run an installed plugin's physical tests. A skipped or empty job is a failed qualification."""
import argparse
import unittest
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", choices=("bambu", "dffram", "fabulous", "power"))
    plugin = parser.parse_args().plugin
    root = Path(__file__).resolve().parents[1]
    tests = unittest.defaultTestLoader.discover(str(root / "plugins" / plugin / "tests"), pattern="test_live.py")
    result = unittest.TextTestRunner(verbosity=2).run(tests)
    if not result.testsRun or result.skipped:
        print(f"{plugin} requires a nonempty physical suite with no skipped tests. Set SIPATH_PLUGIN_LIVE=1.")
        return 1
    return int(not result.wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
