# Tests, regression limits and CI

Part of the [SiPath documentation](README.md).

## Tests

- **Unit tests** (`python3 -m unittest sipath.tests.test_unit`; seconds,
  no tools): parsers and generators, the scheduler, scores, schemas
  and parameters, geometry (shields, macro rules), undefined names, the step
  parameters of every example, and that the library code names no PDK. Tests
  that need an open_pdks tree skip, with the reason, when there is none.
- **Live tests** (`python3 -m sipath.tests.run_live -j 4`): real
  runs of the examples through OpenROAD, Yosys, KLayout and Magic, one process
  per test class, in parallel, with each class's time.
  `python3 -m unittest sipath.tests.test_sipath` runs everything in one process.
- **Executable docs.** `ExecutableDocs` scans the README and Markdown
  guides under `docs/`, including the blog. It checks YAML design and flow
  snippets, compiles Python blocks, and checks SiPath commands in `bash`
  and `sh` blocks. It plans shipped designs and recreates
  [recipe 1](examples.md#1-rtl-to-a-signed-off-layout) in a temporary
  checkout layout, checks the input paths and runs the printed plan.
  The run examples keep their printed flags in a temporary checkout
  layout. An unknown example or flag fails the test. Planning does not run the EDA
  tools or verify the final layout. The MCP session of
  [recipe 13](examples.md#13-driving-a-run-from-an-agent-mcp) runs as printed
  on gcd8, through signoff and its ECO (live, `LiveDocs`); and the tutorial
  notebook's first part runs with and without Docker in the nightly CI
  (`notebooks/smoke.py`, which runs the notebook's own cells).
- **Benchmarks** (`bench/`): against OpenROAD-flow-scripts both ways, the
  synthesis bench, amd64 against arm64, and configurations × repeats
  (`bench/repeat_compare.py`), and SiPath, ORFS and LibreLane under one
  judge (`bench/flow_compare.py`, its records in `bench/results/flows/`);
  results in [benchmarks](benchmarks.md).
  `orfs_compare.py` and `repeat_compare.py` write one record per result into
  `bench/results/` (`bench/records.py`: metrics named for what they measure,
  the run's verdict, step times, SiPath commit, image digest and open_pdks
  release, machine, input hashes, overrides, the run directory, and why a
  failed run failed); `bench/tables.py` writes the documentation's tables
  from those records only, and a unit test fails when a table is stale. A
  record takes its input hashes from the run's own graph (as hashed when it
  ran), its SiPath identity from the run's provenance (commit, code digest,
  the digest of an uncommitted diff, which the driver archives under
  `bench/results/sources/<key>` before it runs, the key a digest of the base
  commit, the diff and every untracked file: written once, never
  overwritten), and keeps the exporter's identity
  apart; each run has an outcome (completed, execution or measurement
  failed), a run that fails before it has a graph still gets a record, and
  `strategy_compare.py` exits 1 when a run did not complete. Tables count a
  run's results only when it completed and was measured (older records: exit
  code 0 and a measured result); measurement failures show in the runs
  column.

## Regression limits

`sipath/tests/limits.yaml` holds per-design limits: setup and hold slack, DRC,
LVS, signoff pass, wirelength, instances, wall time and analog coupling.
`python3 -m sipath limits <workdir> <design>` checks a run against them (exit
1 on a violation); `--suggest` prints an entry from a good run, to paste into
the file. The live tests
check their runs against the file. `SIPATH_LIMITS_IGNORE=max_runtime_s`
(comma-separated keys) skips limits that belong to another machine, such as
wall time in CI.

Both checking and suggesting limits from signoff require the original
report and its recorded digest. A missing or replaced report fails the
command. Regenerate older runs that lack this evidence. A limit ending
before signoff uses the selected metrics up to that earlier step.

## CI on this machine

`scripts/ci_local.sh` runs the same checks locally, so a change can be
checked before it is pushed:

- `scripts/ci_local.sh` (unit): the unit tests on the host Python (`PYTHON`,
  default `python3`) and on Python 3.10 in the locked ORFS image (the oldest
  supported version, with no download: the image is already pulled), the
  example RTL simulations (Icarus on the host), the reference-docs check, and
  the wheel check (`scripts/check_wheel.sh`, built in the ORFS image, which
  has setuptools). The wheel builds from a temporary copy of the package inputs inside the container. The unit workflow calls the same wheel check.
- `scripts/ci_local.sh live [classes...]`: `sipath doctor`, `sipath validate`
  and the live classes (default: the workflow's blocks group), regression
  limits except wall time, `LIVE_JOBS` at a time (default 2).
- `scripts/ci_local.sh all`: both.

A step whose tool is missing is reported `SKIPPED` with the reason, never as
passed; the script exits 1 when any step failed. Python 3.12 is not run
locally unless `PYTHON` names one with PyYAML.

## Qualifying a tools image

`python3 -m sipath qualify --image <ref> [--platform linux/<arch>] [--suite quick|full] [-j N] [--out FILE] [--keep DIR]`
judges an image for one architecture. It probes the tool versions inside the
image against `images.sipath.tools` in `sipath/toolchain.json`, then runs live
test classes with the image as the OpenROAD, Magic and precheck image, their
assertions and regression limits applied (wall time excepted). `quick` runs
RTL to signoff, the soft macro with its ECOs, hardened views and a parent
built from them, Magic, IHP, the UART macro and clkmix; `full` adds the
high-speed library, the MCU die with pads and macros, OpenFrame with precheck
and chip assembly, and the router edge cases. The record (image, digest,
platform, SiPath commit, versions, each class's outcome and, for a failure,
its output tail) is written as JSON; a class with no test run, or with every
test skipped, is a failure. The exit status is 0 only when everything passed.
The qualification subprocesses take their OpenROAD, Magic, precheck, and lint
executables from the candidate. They ignore host tool overrides and freeze local
tags to their image ID before testing. The JSON records the executable paths and
installed PDK revisions alongside the version checks.

The producer, release job and runtime validate the same suite membership,
class results, executable paths, locked versions, PDK evidence and runtime
image. Full records also require native platform evidence and a successful
OpenFrame precheck with every mandatory result in the passing list, including
LVS. The versioned inventory allows optional Magic DRC to be absent or skipped.
Unknown, duplicated, conflicting or failed checks invalidate the record.
Promotion checks the source commit against
the build. A later checkout can consume a previously qualified release.
Version 2 records include every locked PDK variant. Only the original
qualification revision may use the earlier schema with both SKY130 variants.

A passing record goes into `images.sipath.qualified.<arch>`.

## CI (GitHub Actions)

The images workflow keeps quick-suite results as staging feedback. Release promotion
requires full qualification and the native OpenFrame cf-precheck result, including
Netgen LVS, for the same source commit and child digest on each platform.

- **`unit`** runs on pushes to `main` and on pull requests, on Python 3.10,
  3.12 and 3.14: the unit tests, a check that the generated reference is
  current, and a check of the wheel's contents (what it must carry and what it
  must not). Tests that need an open_pdks tree skip there, with the reason.
  The `fabulous-plugin`, `bambu-plugin`, `dffram-plugin`, `optuna-plugin` and
  `power-plugin` jobs test the five in-tree plugins. SiFT, the design-for-test
  plugin, is tested in its own repository
  ([shalan/sift-dft](https://github.com/shalan/sift-dft)), against sipath's main.
  So is SASIC, the structured-ASIC plugin
  ([shalan/SASIC](https://github.com/shalan/SASIC)), on its pull requests and
  every night.
- **`plugin-live`** runs nightly and on manual dispatch. Use
  `gh workflow run plugin-live.yml -f plugin=dffram` to qualify just the RAMs.
  Separate jobs install
  Bambu, [DFFRAM](../plugins/dffram/README.md), FABulous and [SiPath Power](../plugins/power/README.md) from
  distributions and run their physical suites outside the checkout with
  SKY130A and the locked AMD64 tools. The DFFRAM job downloads the two
  pinned 1RW1R archives, routes their 128 × 32 and 256 × 32 example parents
  and requires signoff with both LVS engines, nine timing corners and a
  clean resume. The power job also builds the image
  with trace2power and checks clock gates, activity coverage, cycle alignment,
  hierarchy and resume on extracted designs. Skipped or empty suites fail
  qualification. A failed job retains its run logs for seven days.
  To repeat locally, install the plugin and its prerequisites, then run
  `SIPATH_PLUGIN_LIVE=1 python -I scripts/plugin_live.py bambu` (or replace
  `bambu` with `dffram`, `fabulous` or `power`).
  Set `SIPATH_PLUGIN_KEEP` to an existing directory to preserve the work.
  Its `nightly-alert` job (scheduled runs only) keeps one open issue, "Nightly
  plugin run failing", in the same way as `live`'s below.
- **`live`** runs nightly and on demand (a dispatch may name classes; each runs
  in its own group's job): the configured image (the qualified SiPath tools
  image, which carries Magic and cf-precheck) and the locked open_pdks
  release (fetched by `sipath install-pdk`), in three parallel design jobs, with the
  regression limits except wall time, keeping the logs of any run that does
  not pass (failed, timed out or cancelled):
  - **chip**: mcu8 (`LiveMcuDie`);
  - **openframe**: `LiveOpenFrame` (signoff, cf-precheck, chip integration
    with the seal ring) and `LiveMagic`. On a platform without a qualified
    image it first builds the legacy split Magic and precheck images. Dispatch input
    `openframe_extra` selects `none` (default), `uart` (`LiveOpenFrameUart`)
    or `search` (`LiveRouteSearchOpenFrame`).
    Explicit `classes` overrides this choice. Use exact, space-separated
    test class names. Duplicate requests run once. Whitespace-only requests,
    unknown names and ambiguous group assignments fail dispatch. Select
    `LiveOpenFrameUart` to run that class alone. OpenFrame classes always run
    serially (`-j 1`) to avoid concurrent full wrappers on the 4-core runner.
    Other groups retain `-j 2`; the job timeout remains 240 minutes;
  - **blocks**: `sipath validate`, the unit tests with the PDK (those that skip
    in `unit`), then every other live class.

  A class whose every test skipped fails (`run_live`), so a missing tool,
  PDK or image cannot pass as tested; a live run with no regression limits
  fails too. What may skip, with the reason in the log: a test of a tool the
  job does not have (cdlns without PyTorch, `LiveMagic` without the Magic
  image). The OpenFrame classes need the precheck image and fail without it:
  cf-precheck's Netgen LVS is their only LVS.
- **`tutorial`** (with `live`) runs the tutorial notebook's first part (the
  tools, `install-pdk`, gcd8 to signoff, explore mode) through
  `notebooks/smoke.py`: a cell fails when it raises or when any of its `!`
  commands exits non-zero. It runs twice. **docker** starts with no image, as
  a new Codespace does, so it fails if the notebook pulls another image than
  the runs use. **native** uses `install-tools` as Colab does. It is the only
  nightly job on the locked ORFS image's OpenROAD (26Q3-1867, natively), where
  the others use the SiPath tools image's 26Q4.
- **`nightly-alert`** (scheduled runs only) keeps one open issue, "Nightly live
  run failing": opened when a scheduled `live` or `tutorial` does not pass,
  commented on while it keeps failing, and closed by the next scheduled run
  that passes.
- `test_unit.RouteSearchPlans` checks both example plans and caller-provided
  thread budgets in every Python matrix entry, without a simulator. Only the
  Python 3.12 entry installs Icarus and runs `test_route_search.RouteSearchRtl`:
  GCD8 and UART functional tests, plus the OpenFrame wrappers' serial/GCD and pad-control tests.
  `LiveUart` signs off and exports the UART macro in the blocks group. Both
  UART live classes enforce the measured entries in `limits.yaml`; the
  OpenFrame entry bounds wrapper signoff, while precheck and chip checks
  remain separate required assertions.
  `LiveTwoRail` takes the two-supply example through signoff, its views and an
  ECO, checks that a wrongly tied cell and a clock buffer on the wrong supply
  are found, and covers nested blocks, a refused region, and a block that can
  be off behind isolation cells.
  The live classes
  `LiveRouteSearchMacro` and `LiveRouteSearchOpenFrame` exercise the shipped
  YAMLs, stop/resume inside placement, check the extracted decision and final
  artifacts, then verify a completed resume reuses its results. They have no
  measured PPA regression limits yet.
- On Linux the containers run as the calling user (`--user`), so the files
  they write stay the user's; `SIPATH_DOCKER_AS_ROOT=1` keeps the image's user.
