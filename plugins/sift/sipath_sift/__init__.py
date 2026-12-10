"""SiFT (Silicon Fault Test): design-for-test steps and checks for sipath.

Load it from a design file (``plugins: [sipath_sift]``) or install the
package (``sipath.plugins`` entry point). It registers:

* steps ``sift_prep`` (after synth), ``sift_scan`` (after floorplan), ``sift_stitch`` (after place),
  ``sift_atpg`` and ``sift_replay`` (after signoff);
* the signoff check ``sift_chain`` (required);
* scores ``sift_shortest_chains``, ``sift_best_coverage``, ``sift_least_test_time``;
* the design-file section ``extensions.sift``.
"""
from . import config, steps, atpg, replay, checks  # noqa: F401  (registration)

__version__ = "0.1.0"
