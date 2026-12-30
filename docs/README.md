# SiPath documentation

For the code you are browsing, start with the [quick start](../README.md#quick-start)
or the [illustrated introduction](blog/introducing-sipath.md).

| Task | Guide |
|---|---|
| **Start** | |
| Learn from small runs | [Tutorial notebook](../notebooks/sipath_tutorial.ipynb) · [17 example flows](examples.md) · [Layout gallery](gallery.md) · [UART with FIFOs](uart-fifo.md) |
| Set up a toolchain and PDK | [PDKs and runtimes](pdks-and-runtimes.md#setup) · [Toolchain lock](../sipath/toolchain.json) |
| Move a block from another flow | [Coming from ORFS or LibreLane](#coming-from-orfs-or-librelane) · [Import LibreLane Classic JSON](classic.md) |
| Fix a run that fails or won't start | [Troubleshooting](troubleshooting.md) · [OpenROAD workarounds](workarounds.md) |
| **Describe the design** | |
| Write a design file | [Design files](design-files.md) · [Parameter reference](reference.md) |
| Choose a synthesis strategy | [Synthesis and equivalence](synthesis.md) |
| Check what an SDC really constrains | [Constraint coverage](constraint-coverage.md) |
| Place or verify macro pins | [Pin placement and template checks](pin-placement.md) |
| Set layer ranges, blockages and net rules | [Digital routing controls](digital-routing.md) |
| Configure supply rails, stripes and rings | [Power-grid geometry](pdn-geometry.md) |
| Split a design over several supplies | [Power domains](power-domains.md) |
| **Judge the result** | |
| Understand the steps and metrics | [Flow](flow.md) |
| Interpret the verdict | [Signoff](signoff.md) · [Known limits](limits.md) |
| Compare physical variants | [Independent evaluation](evaluation.md) |
| **Improve it** | |
| Tune implementation parameters | [Tuning guide](tuning.md) · [Optuna plugin](../plugins/optuna/README.md) |
| Check suggested parameters | [Evaluate parameter suggestions](proposals.md) |
| Let an AI agent run the flow | [Agents over MCP](agents.md) · [MCP campaigns](agents.md#running-a-tuning-campaign) |
| **Work on SiPath** | |
| Find your way in the code | [Modules](modules.md) · [Tests and CI](testing.md) |
| Compare flows and revisions | [Benchmarks](benchmarks.md) · [Release notes](../CHANGELOG.md) |
| Continue or read an earlier run | [Returning to an old run](#returning-to-an-old-run) · [Development snapshots](#development-snapshots) |

## Coming from ORFS or LibreLane

You can keep your flow and only have its layout judged, start from your
netlist, or move the whole block. [Moving a design over](blog/introducing-sipath.md#moving-a-design-over)
shows all three and lists which settings correspond.

| ORFS | LibreLane | SiPath |
|---|---|---|
| `config.mk` | `config.json` | A [design file](design-files.md) in YAML |
| `make DESIGN_CONFIG=config.mk` | `librelane config.json` | `python3 -m sipath run design.yaml runs/name` |
| Stages | Steps | [Steps](flow.md). A `flow:` list replaces the default ones. |
| `results/`, `logs/`, `reports/` | `runs/<tag>/` | One run directory. Each attempt has a folder, `<step>/<n>/`. |
| `6_final.gds`, `6_final.odb` | `runs/<tag>/final/` | Follow `head` in `graph.json` to the selected attempt and its `outputs`. |
| `6_report.json` | `final/metrics.json` | `metrics.json`, after `python3 -m sipath report` |

A SiPath run is a graph, not a list. A step can have several attempts with
different parameters, and each attempt records its parent. So the result is
the chain from `head` back to synthesis, not the newest folder.

SiPath's steps are grouped like the stages of ORFS:

| ORFS stage | SiPath steps |
|---|---|
| `synth` | `synth` |
| `floorplan` | `floorplan`, `macros`, `physical` |
| `place` | `place` |
| `cts` | `cts` |
| `route` | `route_analog`, `route_digital`, `route_repair` |
| `finish` | `fill`, `extract`, `signoff` |

DRC and LVS are part of `signoff`. In ORFS they are the separate targets
`make drc` and `make lvs`.

`metrics.json` uses METRICS2.1 names. `timing__setup__ws` is the final value,
and `cts__timing__setup__ws` the one after a stage. The prefix for `place` is
`detailedplace`, for `route_digital` and `route_repair` `detailedroute`.

## Returning to an old run

- **To read it,** open its `report.html`. `sipath report` replaces that file and
  `metrics.json`, and judges the run by the rules of the SiPath you have now.
  Copy both files first if you need them as they were. The new report shows
  the old verdict too. See [After execution](troubleshooting.md#after-execution).
- **To continue it,** use the SiPath revision that made it. After an update,
  `--resume` runs every step again, because results depend on SiPath's code.
  Other tools or another PDK release have the same effect. The command prints
  the reason as `ran again: ...`.
- **To compare it** with the current SiPath, run the design in a new directory.
- **Leave it where it is.** The recorded file digests belong to full paths. In
  a moved or renamed directory the verification becomes `inconclusive`. Move
  the directory back to correct that.

### Match a checkout or saved run

In a source checkout, `git rev-parse HEAD` gives the full commit. Use
`git status --short` to check for local changes. For a saved run, look in
`graph.json` under `provenance.sipath`. For example, from the checkout root
after running GCD8, use the following to print the recorded identity.

```python
import json
from pathlib import Path

graph = json.loads(Path("runs/gcd8/graph.json").read_text())
source = graph.get("provenance", {}).get("sipath", {})
print(source.get("commit"), source.get("version"), source.get("code_digest"))
```

A commit that ends in `-dirty` had uncommitted changes in the source. Leave
that ending out of Git commands. `diff_sha256`, beside the commit, identifies
the changes, but Git cannot recover them.

A package version can span many commits. If the commit is missing, retain
the recorded version, code digest, installation source and toolchain
details. A code digest alone cannot identify the Git revision.

When the commit is available locally, use it to read the matching guide
without changing your checkout. Replace the example hash with yours,
without `-dirty`.

```bash
rev=0dc60ecb7c6a
git show "$rev:docs/examples.md"
git show "$rev:sipath/toolchain.json"
```

In a shallow checkout, the requested commit may be absent. On GitHub,
open the commit, choose **Browse files**, then follow the README links at
that revision. Keep the pinned PDK release, image digest, plugin versions
and any local edits with the run when reproducing it.

## Development snapshots

These links point to exact commits on `main`. Dates identify snapshots.
See the [release notes](../CHANGELOG.md) for changes affecting existing runs.

| Date | Commit and instructions | Guides | Inputs |
|---|---|---|---|
| 2026-12-19 | [`0dc60ec`](https://github.com/shalan/sipath/blob/0dc60ecb7c6a85e7bdca5987e8278870c8fca1bc/README.md) | [Documentation](https://github.com/shalan/sipath/tree/0dc60ecb7c6a85e7bdca5987e8278870c8fca1bc/docs) | [Examples](https://github.com/shalan/sipath/tree/0dc60ecb7c6a85e7bdca5987e8278870c8fca1bc/sipath/examples) · [Toolchain](https://github.com/shalan/sipath/blob/0dc60ecb7c6a85e7bdca5987e8278870c8fca1bc/sipath/toolchain.json) |
| 2026-12-18 | [`d6b2fce`](https://github.com/shalan/sipath/blob/d6b2fce93beb1d5ac903d8142064ada66debb683/README.md) | [Documentation](https://github.com/shalan/sipath/tree/d6b2fce93beb1d5ac903d8142064ada66debb683/docs) | [Examples](https://github.com/shalan/sipath/tree/d6b2fce93beb1d5ac903d8142064ada66debb683/sipath/examples) · [Toolchain](https://github.com/shalan/sipath/blob/d6b2fce93beb1d5ac903d8142064ada66debb683/sipath/toolchain.json) |

For a tagged release, add a row with its tag, date and links pinned to
the tagged commit. Move the corresponding unreleased notes into a dated
version section and link the release to those notes. Keep older rows
pinned so historical runs remain traceable.
