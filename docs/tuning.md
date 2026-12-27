# Tuning an implementation

A campaign runs the design's own flow for each parameter set. Run from the
repository root with the same EDA tools and PDK as for `sipath run`.
For a fixed baseline and externally suggested points, see
[Evaluate parameter suggestions](proposals.md).

```sh
sipath tune sipath/examples/gcd8.yaml bench/tuning/gcd8.yaml runs/gcd-tune
```

You can use an example name instead of the path. For example,
`sipath tune gcd8 bench/tuning/gcd8.yaml runs/gcd-tune --config runner.yaml`
reads runtime settings from your `runner.yaml`. The same precedence as
`sipath run` applies. Environment variables override file settings and
the design's `config` section has final precedence.

Progress goes to stderr as each trial or stage finishes. The final
stdout summary includes winning parameters, verification status, checks
and omissions. Inspect `tuning.json` for all measurements.

[This search](../bench/tuning/gcd8.yaml) varies placement density and
maximizes setup slack after extraction. Keys use the step name in the design
file and a parameter or metric name. Inspect `metrics.json` and the selected
attempts in `graph.json` of an ordinary run to choose metrics.

```yaml
max_trials: 3
space:
  place.density: [0.55, 0.65, 0.75]
objectives:
  extract.wns: max
```

Slack depends on the step you name:

| Metric | Timing |
|---|---|
| `place.wns`, `cts.wns`, `fill.wns` | Estimated from the placement |
| `extract.wns` | Extracted wires, worst optimization corner |
| `signoff.wns` | Signoff's own timing check, worst of all signoff corners |

The same holds for `tns` and `whs`. `signoff.sta_wns_<corner>` gives one
corner. Steps that only read the layout and do not check timing, such as
`views` and `drc`, offer no slack.

Grid search visits the Cartesian product in file order (last axis fastest)
up to `max_trials`. Trials run one at a time unless you ask for
[more](#running-several-trials-at-once). Each retains the design's normal
parallelism and per-run budgets. A tuned step needs one baseline variant
without its own sweep or adaptation. Its other parameters survive unchanged.
[Allowed knobs](../sipath/tune_space.py) cover synthesis, macros, placement,
CTS, digital routing and repair. Constraints, verification policies and
resource settings stay outside the search. Set `antenna_repair` in the
design because disabling it also relaxes the routing antenna limit.
`macros.placer_seconds` and `macros.placer_budget` also belong in the design.
You can still vary `antenna_rounds` or the macro placement method.

## Results and restart

Use an empty directory. Each `trial-NNNN/` holds its own graph and reports.
`tuning.json` records the specification, trial parameters, measurements on
the selected chain, verification state, failures and winning trial ID.
Use `min` or `max`. The first trial wins a tie. If a successful evaluation
lacks an objective or constraint key that no earlier trial recorded, the
campaign stops and lists the available measurements for that step. Some steps
record a metric only when it applies. Once one trial has it, a later trial
without it is disqualified on its own, as is one with a null or non-finite
value. Failed and inconclusive required checks cannot win. The
winner inherits the design's verification scope. A flow ending at placement
does not confer signoff. When driver repair takes several passes, the
`route_repair` metrics are those of the last pass.

Add `--resume` with the same design path and search specification to recover
from interruption. SiPath replays proposals and validates the trial graphs
through normal scheduler resume, so changed inputs can invalidate checkpoints.
The campaign uses a POSIX advisory lock and atomic report replacement.
A fresh run refuses an existing campaign. Exit codes are 0 for a winner,
1 for no eligible trial, 2 for an input or execution error and 3 for
interruption.

A scheduler `budget_s` or `max_attempts` stop fails the affected candidate.
The campaign still considers earlier and later feasible trials. Set
`step_budget_s` to limit one step and allow the scheduler to choose among
attempts that finished in time. Explicit cancellation stops the campaign.

During resume, `tuning.replay.json` records current progress. Only a
completed replay atomically replaces `tuning.json`. After cancellation
or a replay error, the published report still describes the previous
run. Use the replay file for diagnostics and resume again to revalidate
the trial graphs. Those graphs may already reflect work from the replay.

## Running several trials at once

```sh
sipath tune gcd8 bench/tuning/gcd8.yaml runs/gcd-tune --workers 4
```

This measures up to four trials at once on this machine. The number of
workers changes how long a study takes, not its result:

- SiPath judges the trials in order, whichever finishes first. A tie or a
  sampler's next proposal does not depend on timing.
- A trial starts once the earlier ones have finished the steps they can
  share, and takes those steps from the same trial as it would one at a time.
  The gain is therefore largest when the tuned step comes early.
- A repeated parameter set waits for its first trial and reuses the
  measurements.

The workers divide the cores in `threads` and the memory in `memory_gb`.
With 12 cores and four workers, each trial gets 3. A large design's result can
depend on its thread count, so a study keeps the number it started with. You
can resume with another number of workers. If they do not fit, SiPath uses
fewer and prints a warning. To compare two studies, give their trials the same
number of threads. A `budget_s` or `step_budget_s` still counts seconds, and
a trial with fewer cores gets less done in them.

`grid` and `random` ignore results, so SiPath hands out all their points at
once. A plugin sampler such as Optuna learns from each result and proposes one
point at a time. Set `batch_size` in the tuning file to let it propose a group.
This also works without stages. Larger groups run faster but learn less. In a
staged study each group finishes a stage before any of its trials is promoted.

If a worker is killed, for example when memory runs out, SiPath stops the
containers it left, waits up to a minute for its other tools to end and starts
the trial again from its last finished step. After three losses of one trial the study stops
with an error, and `--resume` tries again. Ctrl-C or a cancelled MCP job stops
all workers and their tools. If the study itself is killed, its workers stop
their tools and end. Until then a new study in the same directory is refused.

`resources` in `tuning.json` records the number of workers, the cores and the
threads per trial. With several workers it also lists when each trial ran and
which workers were lost.

## Ranges and sampling

```yaml
backend: random
seed: 23
max_trials: 12
space:
  place.seed: {low: 1, high: 8}
  place.density: {low: 0.45, high: 0.75, step: 0.05}
  place.timing_driven: [true, false]
objectives: {extract.wns: max}
```

Each axis is a list of distinct values or a range. The step parameter
determines its type. Integer ranges default to stride 1. A real range with
no stride is continuous and needs a sampling backend. Discrete endpoints
are inclusive and the stride must divide the interval exactly. The default
`grid` enumerates lazily, even for very large integer ranges. `random`
samples independently with replacement using a local seed (default 0).
Every proposal counts toward `max_trials`. For repeated parameter sets
the campaign reuses successful measurements at the same stage, links the
row to the original `directory` and records `reused_from`. Each proposal
still receives sampler feedback. Failures are retried. A replay starts
with an empty observation cache and validates checkpoints normally.

A fixed seed and axis order reproduce the parameter sequence. A fixed
parameter sequence does not guarantee identical EDA measurements.

## Starting from previous experiments

Add an ordered list of complete points to the target study. The CLI and
MCP `start_tuning` read the same specification.

```yaml
max_trials: 3
space:
  place.density: [0.55, 0.65, 0.75]
objectives: {signoff.wns: max}
initial_trials:
  - source: "study-14/trial-2"
    params: {place.density: 0.65}
```

Each point counts toward the existing budget and goes through normal
evaluation, promotion and verification. Historical scores and checkpoints
cannot be supplied. The campaign rejects duplicate initial points, extra
fields, missing axes and values outside the search space. It records
`initial_source` in the trial and binds the complete list to resume.
Use a short non-sensitive source identifier. The grid skips queued points
when enumerating the remaining grid. Random sampling and Optuna can
propose repeats under the usual observation reuse rules. The Optuna
plugin uses its waiting queue and receives only current measurements.
Other backends must implement `enqueue(params)` to accept initial trials.

[SiPath Lab](https://github.com/shalan/sipath-lab) keeps a searchable local
history of [exported studies](#exporting-trusted-experiments). It suggests
initial trials from compatible ones and explains why it rejects others.

## Hard constraints and multiple objectives

```yaml
max_trials: 4
space:
  place.density: [0.55, 0.65]
  place.timing_driven: [true, false]
objectives:
  extract.wns: max
  place.hpwl_um: min
constraints:
  extract.wns: {min: 0}
```

Only trials satisfying every inclusive bound and the design's required
checks can qualify. A key that no trial has recorded stops the study after a
successful evaluation. Otherwise a missing or non-finite value disqualifies that trial. The report explains each exclusion. `pareto` lists all feasible
trial IDs for which no other feasible trial is at least as good on every
objective and strictly better on one. Tied points stay visible. The winner
is selected lexicographically in objective order, then by lowest
trial ID. No feasible trial yields `pareto: []` and `winner: null`.
For clients that sort keys, write an explicit priority list, for example
`objectives: [{metric: extract.wns, goal: max}, {metric: place.hpwl_um, goal: min}]`.
This form also works inside stages. Each metric appears once.
`winner_scope` records the checks and omissions for the winning chain and
is null if no trial qualifies.

The tuning bounds filter measured results. They never edit the design SDC.

## Plotting trade-offs

```sh
python3 -m sipath tradeoffs runs/gcd-tune
python3 -m sipath tradeoffs runs/gcd-tune -o timing-area.svg --x extract.cell_area_um2 --y signoff.wns
```

The first command writes `tradeoffs.html` in the study's directory. Choose a
pair of objectives or constrained metrics to compare. The table below the
plot lists every trial with its settings, measurements, reason for rejection
and a link to its report. The page works offline. The links work while the
trial directories stay in the same place relative to the page. An `.svg` name
writes one plot for a document. `--x` and `--y` accept any metric that a
trial recorded, and tuned settings that are numbers.

![Setup slack against cell area for eight GCD trials. Trial 3 is chosen, with the highest slack and the largest area.](diagrams/tuning-tradeoffs.svg)

This study tuned `place.density` and `synth.abc` on the `gcd8` example with
setup slack, cell area and power as objectives.

| Mark | Meaning |
|---|---|
| orange diamond | the trial that the study chose |
| filled circle | Pareto-optimal over all objectives |
| open circle | feasible |
| cross | rejected, with its measurements |
| dashed line | a constraint. An arrow at the edge shows a limit outside the plot |
| stepped line | the best trade-offs of the two plotted metrics alone |

Trials with equal measurements share one mark, and its label names them.
Trials that were pruned or failed before a measurement appear only in the
table. A study without a feasible trial shows its rejected trials and says
that none was chosen. The command only reads `tuning.json` and never
changes the choice.

## Planning a follow-up search

```sh
python3 -m sipath refine runs/gcd-tune
```

This collects the study's evidence in `runs/gcd-tune/refine/`. It works for
finished and interrupted studies and runs no tool.

| File | Contents |
|---|---|
| `diagnosis.md` | findings, trials, timing and routing by attempt, and failure reasons, with links to the attempts and their reports |
| `diagnosis.json` | the same evidence for a program or a language model, with the parameters that a follow-up may search |
| `proposal-rules.json` | a proposed search space, if one of the fixed rules below applies to a completed study |

SiPath calls no language model. A person, a script or a model can read the
evidence and write a proposal in the same form. Every proposal passes the
same checks.

```json
{
  "schema": "sipath.refinement/v1",
  "study": "49c6ad62fd0f3d2e",
  "author": "your name, or the model's",
  "changes": [
    {
      "axis": "route_digital.iters",
      "values": [64],
      "reason": "Every trial with 2 iterations stopped with DRC violations.",
      "evidence": ["trial-0001/route_digital.0", "trial-0003/route_digital.0"]
    }
  ]
}
```

`study` is the digest from `diagnosis.json`. `values` takes a list, or a
range with `low`, `high` and `step`, as in the search file. One value fixes a
parameter. An axis that the study did not search widens the space. Axes that
the proposal does not name stay as they were.

Decide on a proposal with one of these commands.

```sh
python3 -m sipath refine runs/gcd-tune --accept proposal.json -o next.yaml --note "narrow the density"
python3 -m sipath refine runs/gcd-tune --reject proposal.json --note "too narrow"
```

`--accept` writes a new search file and starts nothing. Run it with
`sipath tune` in a new directory. The file keeps the objectives, constraints,
stages, backend, seed and budget. Only you can change the budget, with
`--max-trials`. If the chosen trial lies in the new space, it becomes the
first trial and is measured again for comparison. It counts toward the
budget.

A proposal is refused when any of these applies.

- It has other fields, such as `constraints`, `objectives` or `max_trials`.
- The study is unfinished, is a different one, or its trials changed.
- The design file or an input that the trials read has changed. For a study
  made before SiPath recorded the design file, a warning asks you to check
  that file yourself.
- An axis is not a [tunable parameter](#tuning-an-implementation), a value is
  outside its limits, or the change leaves the axis as it was.
- A change has no reason, or names an attempt that the study does not have.
- The new space holds only points that the study already tried.

SiPath checks that the named attempts exist. It cannot judge whether they
support the reason, so read them before you accept. `refine/decisions.jsonl`
keeps each proposal that was submitted, accepted, rejected or found invalid,
with the time, your note and the resulting search.

### What the rules look for

| Finding | Proposed change |
|---|---|
| every trial with a value failed, and no other axis explains it equally well | remove the value |
| the best trial has a number from a list, or from a range tried in full | try values halfway to its neighbors, or one step further at an end |
| the best trial has a number from a sampled range | keep the half of the range around it |
| an axis changed no objective or constraint | keep one value |
| no trial qualified, and all miss the same single bound | search around the closest trial, unless the gap is larger than the spread of all trials |

A trial that ran out of its own time or attempts does not count against its
settings. The rules look at one axis at a time and do not see interactions.

### Example with the rules and with a model

This study varied `place.density` and `route_digital.iters` on `gcd8`. It
maximizes setup slack, then minimizes cell area. All three trials with 2 router
iterations failed with 34 to 43 DRC violations. The best trial had density 0.65
and 64 iterations. Both proposals come from the same diagnosis and were
accepted with the original budget of 6 trials.

| | Rules | Language model |
|---|---|---|
| `route_digital.iters` | 64 | 64 |
| `place.density` | 0.6, 0.65, 0.7 | 0.65, 0.7, 0.75 |
| `place.timing_driven` | not searched | on, off |
| Reason | values around the best trial | the evidence shows the largest loss of slack at placement, where only density had been searched |
| Trials run | 3 | 6 |
| Chosen density | 0.7 | 0.7, timing-driven |
| Setup slack at signoff (4.3233 ns before) | 4.3374 ns | 4.3374 ns |
| Cell area (1,662.84 µm² before) | 1,657.84 µm² | 1,657.84 µm² |

Both follow-ups measured the old best trial again with the same result and
then chose the same point. The model's extra axis did not improve the slack.
Placement without timing lost 0.28 to 0.57 ns at each density. With density
0.65 it gave the smallest area, 1,637.82 µm², which is a second Pareto-optimal
trial. The gain of 0.014 ns is small. This is one small design and does not
show which approach is better in general.

## Optional samplers

[Install the Optuna plugin](../plugins/optuna/README.md) for `backend: optuna`.
Its seeded TPE sampler learns from measured objectives and constraints.
A single staged Optuna batch draws every proposal before feedback. The CLI, MCP and report warn when this happens. Set `batch_size` below `max_trials` to let later groups learn from earlier ones.
The core package needs only PyYAML for grid and random search.
A plugin can call `registry.register_tuner(name, factory)` through a
`sipath.plugins` entry point. The factory receives `(axes, goals, seed)`.
Its `ask(trial_id)` supplies a complete parameter mapping or `None` to
stop. Its `tell(row)` receives the evaluated trial with status, metrics
when available and any failure reason. SiPath validates proposals before
running tools. A resumed run uses a fresh sampler and replays the sequence.

## Stage promotion and early pruning

```sh
sipath tune sipath/examples/gcd8.yaml bench/tuning/staged.yaml runs/shortlist
```

The [staged example](../bench/tuning/staged.yaml) starts with three densities.
It promotes at most two placements to routing, then at most one extracted
result to signoff. Add the following stages to the first example.

```yaml
stages:
  - through: place
    keep: 2
    objectives: {place.wns: max}
  - through: extract
    keep: 1
    objectives: {extract.wns: max}
```

Each stage uses a prefix of the real design flow and its own objectives
and optional constraints. It ranks eligible trials in objective order and
writes each measurement under `stages` before starting the next candidate.
A provisional `awaiting promotion` record becomes a promotion or prune decision.
On interruption only the active trial gets the stop reason. Waiting trials
keep their evidence and untouched proposals stay pending. A boundary must precede the last
step, advance beyond the prior boundary and leave any existing bounded
search intact. The engine applies the same scheduler resume checks to
promoted trials as on an interrupted run. A stale checkpoint can force
recomputation. Scheduler budgets apply to each invocation.

Only candidates completing the remaining flow compete on the campaign
objectives. A poor early estimate can prune the eventual best design.
If every finalist fails required checks, there is no winner.

By default a staged campaign shortlists across `max_trials`. Set
`batch_size` to run several smaller groups. Each group, including a short
final group, promotes up to `keep` **distinct parameter sets**. For example,
with `keep: 2` and eligible densities 0.8, 0.8 and 0.7, the first 0.8 and the
0.7 advance. The repeated 0.8 is pruned. Its stage record retains the
measurements and `reused_from` trial ID. The same point can compete again
in a later group. Samplers receive outcomes after each group. Use multiple
groups for feedback-driven sampling. Without stages the default group is one
trial, so the sampler gets feedback after each.

## Exporting trusted experiments

```sh
python -m sipath.experiments runs/gcd-tune > study.json
python -m sipath.experiments --profile runs/gcd-tune/trial-0001 > profile.json
```

The offline exporter accepts completed studies from a trusted worker.
Completed studies set `completion_version` to 1 alongside `completion` in
`tuning.json`. Keeping the version outside the record lets earlier
exporters read the same three fields. The record requires the proposal
count (`attempted`), the reason sampling ended (`reason`, either
`max_trials` or `exhausted`) and a `digest` of the campaign, sampler
and ordered trials. Export checks these fields before combining repeated
measurements. Dropping the last row invalidates the record even if that
row reused a graph.

An existing completion record without a version uses the same three
fields and digest as version 1. Export ignores additional metadata in
the record and rejects unknown or malformed versions. A successful
replay writes the current version. This version applies only to the
local completion record. Lab still receives `sipath.experiments/v1`.

For both current and older reports, a random search must reach its budget.
A grid may end sooner when it visits every point. Initial points move to
the front of that same grid and count once. An older plugin report below
budget needs a completion record to establish sampler exhaustion.
If that entire record is missing, run `sipath tune` with
the original arguments and `--resume` to replay the study and publish
the completion record. The replay can rerun steps if inputs changed.

`sipath.experiments/v1` records study and graph identities, trial parameters,
declared objectives and bounds, selected metric producers, verification
status and a design profile. Each point that reused an earlier measurement
is counted in the attempted budget without creating another observation.
Failed and pruned trials carry no reusable metrics. A completed placement
with no signoff is unverified. Signoff slack uses measured STA as in tuning.
In a staged study, a repeated point continues in the directory of the trial
that measured it first. Each directory is exported once, with the final
measurement if there is one. In that record, `trial` identifies the measured
row. When multiple proposals share the graph, `proposal_trials` lists all
their trial numbers in order. The first one owns any `initial_source`, even
when it was pruned and a later proposal reached signoff. Count this as
one observation and charge every proposal. For an ordinary single proposal,
the field is omitted and its list is implicitly `[trial]`.
If a step's own retry replaced a tuned
parameter, the trial is unverified and has no metrics. `replaced` gives the
value that was used.

The exporter checks recorded inputs and selected-chain artifacts against
the files on disk. Keep the original files and directories available.
Missing graphs, changed measurements or incompatible input identities
stop export. A digest identifies a local record and cannot authenticate a
third party. Use only trusted runs.

`--profile` reads one completed graph, including a prefix ending after
floorplanning. Its `sipath.profile/v1` document includes the input, process,
tool and constraint identities and available synthesis and floorplan
features. The `technology` identity covers the PDK's release, settings and
file contents. Two checkouts or computers with the same PDK get the same one,
wherever it is installed. `inputs` includes file paths and holds only for one
checkout. Use matching profiles to suggest parameters for a new trial.
Verify those parameters again on the target. These local exports include
design identifiers and measurements. Review them before sharing externally.

## Agent control

[Run the same experiment over MCP](agents.md#running-a-tuning-campaign)
with `start_tuning`, `job_status`, `tuning_results` and `cancel_job`.
`diagnose_tuning` and `propose_refinement` let an agent
[suggest the next search](agents.md#suggesting-the-next-search).

## Sharing work across different candidates

When only placement settings vary, a new trial can read an earlier trial's
synthesis, floorplan and physical checkpoints. If that trial failed or ran
out of time, its completed steps can still be reused after validation. Its
failure stays in the report. If it produced no usable checkpoints, a later
trial can supply them. If it stopped partway, the next trial runs the missing
steps and later trials reuse those too. Each trial keeps its own selection
state and writes the changed steps in its own directory. See
`shared_steps` in the trial report and `forked_from` on each reused attempt
in `graph.json`. Keep the campaign directory together because the other
graphs may still reference an earlier trial's artifacts.

Sharing stops before the earliest tuned step and at a sweep, retry,
adaptive round or bounded branch. The scheduler checks input identities
and artifact contents, then applies normal step fingerprint validation
to the prefix. Existing trials resume from their own recorded graphs.
When a trial reuses no steps, `sharing_skipped` explains why. If you edit an
input and resume, it says which input changed.

SiPath compares generated harness DEFs and black-box Liberty models by
content and path relative to the work directory. Two OpenFrame trials can
therefore share checkpoints when their prepared files match. User-supplied
inputs keep their absolute paths. Changes to a prepared file invalidate reuse.

Strict reproducibility or unresolved RTL or SDC dependencies disable
sharing. When rule deck dependencies cannot be fully determined, as on
IHP SG13G2, sharing stops before the first signoff check. Each trial runs
that check and every subsequent step itself.
