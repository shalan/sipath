# Place GCD8 with Python wheels

Use a new Python 3.12 environment on a system with matching Pyosys and
OpenROAD wheels. The tested hosts are macOS 26 on Apple silicon and
Ubuntu 24.04 on x86-64 and Arm64.
Wheel availability varies by platform. If pip cannot resolve the pinned
versions, use the [standard setup](pdks-and-runtimes.md#setup).

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install '.[quickstart]'
sipath quickstart runs/first --install-pdk
```

The optional flag lets Ciel download the locked SKY130 release if SKY130A
is absent. Set `PDK_ROOT` to choose a different installation directory.
Use an empty root for the first download. Ciel enables both family variants.
The exercise leaves existing links in place and refuses a conflicting
release. It requires the exact locked revision and nonempty technology LEF,
cell LEF and timing library before starting synthesis. A second run reuses
the enabled release, even with the flag. Omit the flag for offline use.

To test installation from a checkout, run the following in the environment
above. This opt-in test downloads several GB into a temporary directory,
checks the placed result and verifies reuse with the installer disabled.
The temporary tree is removed at the end of the test.

```bash
SIPATH_QUICKSTART_INSTALL_LIVE=1 python -m unittest sipath.tests.test_quickstart.Quickstart.test_fresh_install_and_reuse
```

The exercise runs the packaged GCD8 RTL and 10 ns SDC through Pyosys 0.72
and the OpenROAD 26.4.post5 wheel. It places the pins and cells, checks
placement legality and estimates wire delays from placement at the typical
corner. Inspect `gcd8.mapped.v`, `gcd8.placed.def`, `place.log` and
`summary.json`. Exit zero means the exercise produced a placement and
finite setup and hold estimates. Check the signs of both slacks.

There is no CTS, routing, extraction, equivalence, DRC, LVS or signoff.
The standard runtime, lock and run graph are independent. To try again
choose a fresh directory. A failed step keeps its script and log.

Maintainers can run the live regression from a checkout with
`SIPATH_QUICKSTART_LIVE=1 python -m unittest sipath.tests.test_quickstart`.

### Native Linux checks

The [Linux wheel workflow](../.github/workflows/quickstart-linux.yml)
builds a wheel on Ubuntu 24.04 for x86-64 and Arm64 with Python 3.12.
Each job installs the quickstart extra and enables the HD library from
the locked SKY130 release. It runs the installed CLI outside the checkout.
The check compares mapped and placed cell counts by master, enforces the
PDK exclusions and requires finite timing. A successful run qualifies the
placement exercise on that runner. Download the per-architecture artifacts
for package versions, logs and the placement summary.
