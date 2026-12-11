"""SiFT (Silicon Fault Test): design-for-test steps and checks for sipath.

Load it from a design file (``plugins: [sipath_sift]``) or install the
package (``sipath.plugins`` entry point). It registers:

* steps ``sift_prep`` (after synth), ``sift_scan`` (after floorplan), ``sift_stitch`` (after place),
  ``sift_atpg`` and ``sift_replay`` (after signoff);
* the signoff check ``sift_chain`` (required);
* scores ``sift_shortest_chains``, ``sift_best_coverage``, ``sift_least_test_time``;
* the design-file section ``extensions.sift``;
* the template ``openframe_sift`` (``sipath new <dir> --template openframe_sift``).
"""
import importlib

# Registration. Loaded by name, not by an import statement: sipath fingerprints a step by its module and the local
# modules it imports, and counts this package's file among them, so ``from . import ...`` here would make every
# step depend on all of SiFT (a change to the report would run layout again).
for _m in ("config", "steps", "atpg", "replay", "checks", "openframe"):
    importlib.import_module(f"{__name__}.{_m}")

__version__ = "0.1.0"
