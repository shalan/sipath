# SiPath release notes

See [documentation by revision](docs/README.md) to match a saved run
with its guides, examples and toolchain. The dates below refer to merges on
`main`. This log starts on 18 December 2026 with commit `d6b2fce`. Earlier
changes are not summarized here. For those, see `git log` and the
[project history](PLAN.md).

## Unreleased

The following changes are recorded by commit until a tagged release
includes them.

- **[Power domains](docs/power-domains.md)** — A design file can declare
  several supplies and which blocks, macros and pads each one feeds. Synthesis
  keeps the blocks apart, the layout gives a block rows and straps of its own,
  and signoff compares every supply pin with the declaration. Unknown nets and
  cells, macros or pads without one clear owner are refused. Designs without
  `power_domains` run as before.
- **[Signals between power domains](docs/power-domains.md#signals-between-domains)** —
  Each one is checked against what the libraries declare, before layout and as
  the required signoff check `crossings`: missing, reversed, unpowered or
  out-of-range level shifters, missing isolation, and shorts between supplies.
  Limits that no library states count as not qualified. `direct_crossings`
  approves an interface with a reason. Buffers added in layout now stay on the
  supply that keeps the signal alive. Before, the always-on timer of
  `two_rail.yaml` got its clock through buffers on the core's supply.
- **Checks that let a fault through**, found by planting faults in finished
  runs. They can stop a design that ran before.
  [Lint](docs/synthesis.md) refuses names used without a declaration in
  SystemVerilog read by slang, as it did with Yosys's reader, and
  combinational loops through several modules.
  [Extraction](docs/pdn-geometry.md) fails on a supply net that is not
  connected, unless `extract.require_grid_connected` is false. The
  [density check](docs/signoff.md) fails on a layout without area and, for a
  top-level layout, when the deck measured no layer. A core
  [power domain](docs/power-domains.md) at another voltage than the PDK's
  library is refused, also without a region.
- **[Dies get a connected power grid](docs/examples.md#7-a-full-die-with-a-pad-ring)** —
  A `mode: die` design is now a chip core, with a core ring joined to its supply
  pads, unless the file says otherwise. Before, a die without `is_core` and `pdn`
  settings left its supply pads off the grid without a warning. A die whose
  settings leave VDD or VSS without a pad, or that sets `is_core: false`, is
  refused before the run. This can stop a die that ran before.
- **Settings refused before the run** — An unknown `score` or `decide_score`,
  `min_route_layer` above `max_route_layer`, a `pad_kinds` entry with an unknown
  kind or pad name, and `clock_gating` where no clock-gating cell may be used
  (the case on IHP). A signal pad without a kind is reported.
- **LVS of macros with a ring-shaped supply pin** — LVS on a macro's abstract
  joined only one rectangle of a pin per layer, so such a macro failed LVS. The
  [PDK's SRAM macros](docs/pdks-and-runtimes.md#the-pdks-sram-macros) are an
  example, and the docs now say how to use one.
- **`lvs_full` with the sky130 hs cells** — The check failed on filler and tap
  cells, of which it knew only the hd names, and on the flip-flop `dfrtp_1`, whose
  transistors KLayout partly moves into the circuit above. SiPath now
  [compares such a cell inside its parent](docs/signoff.md).
- **[Design files over MCP](docs/agents.md#the-tools)** — `run_step` now uses
  the settings that the file's `flow:` gives the step. Before, `open_run`
  dropped them without a word and every step ran with its defaults. Resuming
  such a run runs the steps with other settings again. `query_checkpoint`
  can no longer change a file of the run in a container, and reports a change on
  the native runtime. Queries can now loop over instances and nets.
- **Resuming a [bounded search](docs/flow.md)** — After an input edit, a second
  resume dropped the baseline branch and could choose a worse result.
- **[SiPath Power](plugins/power/README.md)** — The optional `sipath-power`
  plugin estimates average and per-cycle power on extracted SKY130A layouts
  from a gate-level simulation. It maps activity through buffers and inverters
  added during layout and reports the busiest cycle. By default, a peak budget
  requires full pin coverage. The default flow and vectorless estimates are
  unchanged.
- **Cancelling in Docker** — A cancel, timeout or budget stop now waits up to
  60 s for Docker to report the container as stopped, sending the kill again
  if needed, and warns with Docker's error if it does not stop. A tool
  cancelled just as its container started could be left running.
- **Timing with many unconnected pins** — The `timing` step checks that every
  connected net has parasitics. It asked OpenROAD about each unconnected pin
  separately, again for every corner. It now asks once per pin, in groups. On
  a structured-ASIC example with 10,414 such pins, the step took 13 s instead
  of 225 s, with the same results.
- **Runs that cannot start** — Without an OpenROAD, or with missing input files,
  a command now prints one line and exits 1. It used to end in a Python
  traceback. An unknown design name exits 2. `sipath run --plan` now applies
  the rules for design files, so it reports a macro without
  `core_utilization`, for example. Before, only the run did.
- **Installing `ciel`** — The setup instructions now pin the version that CI
  uses, `ciel==2.6.1`.
- **Verdicts of earlier runs** — `sipath report` checks a run's files again by
  the current rules, so a run that had passed could become `inconclusive`
  without a word. The report now shows the verdict the run recorded beside the
  new one, with what changed. `metrics.json` has the recorded one as
  `flow__verification__recorded__status`. See
  [the guide](docs/troubleshooting.md#after-execution).
- **Tutorial with Docker** — In Codespaces, or locally with Docker, the
  notebook downloaded another image than the runs use, so its first recipe
  found no OpenROAD. It now pulls the SiPath tools image, which also holds
  the OpenFrame precheck.
- **Several tuning trials at once** — `sipath tune ... --workers 4` measures up
  to four trials at once on one machine, over MCP with `workers`. They divide
  the cores and memory, and the study's result is the same as one at a time. A
  trial whose worker is killed starts again after its leftover tools are
  stopped. `batch_size` now also works without stages. See
  [the guide](docs/tuning.md#running-several-trials-at-once).
- **Leftover containers** — When you reopen a run directory, SiPath stops the
  containers that a killed process left working there. They could overwrite
  files of the new run.
- **Shared steps after an edit** — When you edit an input and resume a tuning
  study more than once, its new trials share steps again. The records that an
  earlier edit left in the source trial's graph no longer prevent it.
- **Follow-up searches from a tuning study** — `python3 -m sipath refine
  <study>` collects timing, routing and failure evidence with links to the
  attempts, and proposes a changed search space from fixed rules. A person or a
  language model can propose one from the same evidence, also over MCP. SiPath
  checks each proposal, keeps the constraints and budget, logs the decision and
  writes the new search file only when you accept. `tuning.json` now records a
  digest of the design file. See
  [the guide](docs/tuning.md#planning-a-follow-up-search).
- **Trade-off plots** — `python3 -m sipath tradeoffs <study>` plots a tuning
  study's trials for each pair of objectives, with its constraints, the
  chosen trial and links to the reports. It writes one offline HTML page or
  an SVG. See [the guide](docs/tuning.md#plotting-trade-offs).
- **Final timing in `metrics.json`** — `timing__setup__ws`,
  `timing__setup__tns` and `timing__hold__ws` now come from signoff, or from
  the extraction if signoff did not check timing. A view export or a check
  such as `drc` could replace them with placement estimates. The step table
  labels those estimates. To correct an existing run, use
  `python3 -m sipath report <run-directory>`.
- **`ppa` with several corners** — The step failed with `STA-0103` in a flow
  with more than one timing corner. It now reads every corner's extracted
  parasitics, reports slack and power at the typical corner and lists the
  slack at each corner. The suggested clock period is for the slowest corner.
- **Checking suggested parameters** — `python3 -m sipath.proposals` runs a
  baseline and parameter sets suggested by another program under your own
  design and policy, and ranks those that pass every check. An undecided
  equivalence check does not pass. See [the guide](docs/proposals.md).
- **Density headroom** — Signoff now gives each layer's density limits and,
  outside them, the missing or excess area (`density.layers` in
  `signoff.json`). The run report shows the headroom, also for a failed
  signoff, and a density failure names the layers that caused it. SKY130
  limits come from the PDK description's new `signoff.density_limits`.
  `metal_density` is unchanged.
- **Guarded repair** — With `guard_repair: true`, `route_repair` compares
  extracted timing and electrical limits before and after the repair. It goes
  back to the unmodified parent when a violation got worse, when none
  improved, or when the repaired layout fails a routing check.
- **IHP TopMetal fill** — TopMetal1 and TopMetal2 fill now also uses the
  5 × 10 µm rectangle turned and 5 µm squares where the first shape does not
  fit. Small dies with a core ring that missed the 25% TopMetal1 minimum
  (`TM1.c`) can now pass. Signoff GDS files on `ihp-sg13g2` change.
- **Comparing finished runs** — `python3 -m sipath.evaluate` checks finished
  runs against a policy fixed beforehand and ranks those that pass. See
  [the guide](docs/evaluation.md).
- **Implementation tuning** — [`sipath tune`](docs/tuning.md) runs bounded
  grids and seeded searches with hard measurement bounds and ordered
  objectives. The [Optuna plugin](plugins/optuna/README.md) adds TPE sampling.
  `initial_trials` starts a study [with points from earlier ones](docs/tuning.md#starting-from-previous-experiments).
  Promote candidates in stages and [manage campaigns through MCP](docs/agents.md#running-a-tuning-campaign).
  Completed studies now write version 1 of the completion record. The
  [exporter](docs/tuning.md#exporting-trusted-experiments) accepts earlier
  unversioned records and ignores additional metadata. It rejects truncated
  histories, including a missing last proposal that reused a measurement.
  The winner retains the verification scope of its design flow. Trials
  [share the steps](docs/tuning.md#sharing-work-across-different-candidates)
  before the tuned ones. This includes harness designs such as OpenFrame and,
  up to the first signoff check, IHP SG13G2. `sharing_skipped` gives the
  reason when a trial shares none.
  `signoff.wns`, `signoff.tns` and `signoff.whs` are signoff's measured
  slacks. They were placement estimates before and could pick a slower layout.
- **Searches that decide at signoff** — With `decide_at: signoff`, a slack
  score such as `setup_wns` now uses signoff's worst measured corner. It used a
  placement estimate before and could keep a slower layout. At a check or
  `views` step without its own timing, the search stops, because slack is not
  measured there. Decide at `extract` or `signoff` instead and resume. The
  verdict of such a run now says `execution failed`, not `completed`.
- **Exporting tuning studies** — `python3 -m sipath.experiments` writes a
  finished study, or the profile of one run, as versioned JSON. It rechecks
  the inputs, artifacts and measurements first. See
  [the guide](docs/tuning.md#exporting-trusted-experiments). The exported
  `technology` identity is the same for the same PDK in any folder. When several
  trials of a staged study share one layout, `proposal_trials` lists them, and
  a warm-start point keeps its source.
- **Forks of harness runs** — A fork of a run with a harness or black-box
  models can now be closed, reopened and continued. Its next step used to
  fail because the generated files are in another directory.
- **Routing comparison startup** — If a comparison stops while creating
  its first report, `route_feedback.compare(..., resume=True)` can finish
  startup in the same location with the original settings.
- **Resuming a fork from a design file** — `sipath run <design> <fork>
  --resume` now reuses the steps a fork took from its source run when the
  design file asks for the same inputs and the same single variants. Otherwise
  it stops and leaves the fork as it was.
- **Detailed-route feedback** — `feedback_bins` in `route_digital` records
  vias and DRC markers per core tile. `route_feedback.retry` then
  [repeats the placement](docs/flow.md#retrying-placement-with-detailed-route-feedback)
  in a fork, with partial blockages on the worst tiles. This is experimental
  and available only from Python. On `gcd8` it did not do better than
  blockages on random tiles. [`route_feedback.compare`](docs/flow.md#compare-placement-retries-before-continuing)
  now tries all distinct interventions by default, including the gentle
  cap. Use `max_trials=2` to retain the previous limit. A passing source
  stays selected unless a retry lowers DRC without worse antenna count
  or extracted timing. Comparisons now save each trial in `comparison.json`.
  After a budget stop, cancellation or tool outage, pass `resume=True`
  to reuse finished trials and continue from the interrupted fork's
  checkpoints. A failed OpenROAD report or routing output write now
  leaves the trial available for resume. Previously a write failure
  could permanently exclude a candidate and change the winner.
- **Full disk** — If the disk fills while OpenROAD is printing, the step
  now fails at its next write. It used to hang until `command_timeout`,
  an hour by default.
- **IHP transistor-layer fill** — The Activ and GatPoly filler no longer
  always starts its raster at (0, 0). It uses KLayout's `auto_origin` where
  that fits more squares. Small dies that missed the 35% Activ minimum
  (`AFil.g`) by a point or two can now pass. Signoff GDS files and measured
  densities on `ihp-sg13g2` change.
- **Bus-aware macro placement** — `method: bus` in the `macros` step puts
  banks of the same memory in facing rows or columns when their data inputs
  share nets. If the other macros do not fit beside them, it places every
  macro as `random` does. The default method is unchanged. Compare it with
  other variants: on `sram8.yaml`, `macro_quick` chose a `random` placement.
- **Core geometry** — SiPath now rejects a scalar `core_margin` that leaves
  zero or negative core width or height inside an explicit die, even when
  `row_rules` is absent. For a 10 µm square die the margin must be below
  5 µm. Earlier versions could plan an inverted core that failed during
  floorplanning. Unused macro row halos now appear together in the plan
  and run report.

### 2026-12-19 · [0dc60ec](https://github.com/shalan/sipath/commit/0dc60ecb7c6a85e7bdca5987e8278870c8fca1bc)

[Compare with the previous snapshot](https://github.com/shalan/sipath/compare/d6b2fce93beb1d5ac903d8142064ada66debb683...0dc60ecb7c6a85e7bdca5987e8278870c8fca1bc)

- **Resume and search.** Resume now reruns a step when its ROM initialization
  data changed, or when a plugin or script gave the step's name to another
  function. An [adaptive search](docs/flow.md#adaptive-rounds) starts new
  rounds when the function that proposes the next parameters changed.
  Changes to a scoring policy can rescore retained measurements
  and select a different branch. Keep initialization files and policy
  settings with the run. [#399](https://github.com/shalan/sipath/pull/399),
  [#401](https://github.com/shalan/sipath/pull/401),
  [#406](https://github.com/shalan/sipath/pull/406),
  [#407](https://github.com/shalan/sipath/pull/407)
- **Checkpoints and ancestry.** Active checkpoints are verified before
  use. Export audits the producers. New continuations record external
  ancestry, and invalid graphs with cycles or duplicate IDs are rejected.
  For an [older continuation](docs/design-files.md#reading-older-continuation-runs)
  with missing ancestry, begin in a new directory with the source checkpoint.
  [#400](https://github.com/shalan/sipath/pull/400),
  [#404](https://github.com/shalan/sipath/pull/404),
  [#405](https://github.com/shalan/sipath/pull/405)
- **Signoff evidence.** KLayout marker reports must be complete. Plugin
  results are captured independently and checked against recorded failures
  during replay. A supplied child macro signoff record must be valid even
  with `allow_failed_signoff`. Regenerate incomplete reports before export.
  [#402](https://github.com/shalan/sipath/pull/402),
  [#403](https://github.com/shalan/sipath/pull/403),
  [#409](https://github.com/shalan/sipath/pull/409)
- **Tool images.** Qualification now checks coverage of the mandatory
  OpenFrame precheck inventory. Keep the full check list with the
  platform-specific image evidence. [#408](https://github.com/shalan/sipath/pull/408)

### 2026-12-18 · [d6b2fce](https://github.com/shalan/sipath/commit/d6b2fce93beb1d5ac903d8142064ada66debb683)

- **Plugin checks.** A required check cannot report success while skipping
  a required measurement. Plugins that do not apply to a design should
  declare `applicable: false` and give a reason. If you installed FABulous
  separately, check that its version matches your checkout. See the
  [signoff contract](docs/signoff.md#the-runs-verdict) and
  [#381](https://github.com/shalan/sipath/pull/381).
