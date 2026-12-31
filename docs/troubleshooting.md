# Troubleshooting a SiPath run

Start in the same checkout and Python environment you used for the run.
Keep the original work directory until you understand the failure.

## Before implementation

Run these checks from the repository root. Replace `gcd8` with the
path to your design file to check your own inputs.

```bash
python3 -m sipath doctor
python3 -m sipath run gcd8 runs/check-gcd8 --plan
```

`doctor` identifies the runtime, tool image or executable, and PDK views.
The plan checks the design file by the same rules as a run, finds missing
input files and lists the scheduled steps without running them. For a harness
design, or without the PDK, the rules about layers are checked only when the
run starts. A valid plan cannot establish timing or physical correctness.

| Symptom | What to check | Next step |
|---|---|---|
| `OpenROAD not available`, or the wrong binary appears | Read the runtime line in `doctor`. Automatic discovery can find a binary on `PATH` before Docker. | For the [Docker setup](pdks-and-runtimes.md#setup), start the engine, set `SIPATH_RUNTIME=docker`, pull the configured image and repeat `doctor`. |
| Missing views or a different PDK release | Compare the design’s `pdk:` with `PDK_ROOT` (default `~/.ciel`) and the release reported by `doctor`. | Use `python3 -m sipath install-pdk` for SKY130 or add `ihp-sg13g2` for IHP. Check that the chosen variant has all required views. |
| Missing RTL, SDC or macro files | Resolve each relative path from the directory containing the design YAML. | Fix the paths and repeat the plan. [Recipe 1](examples.md#1-rtl-to-a-signed-off-layout) shows where to save the file. |
| A step lacks a prerequisite | Inspect the first missing input and the steps before it. A custom `flow:` replaces the default sequence. | Restore the step that produces it or supply the corresponding input. See [step prerequisites](flow.md#what-each-step-needs). |
| A plugin check fails on an unrelated design | Run `python3 -m sipath plugins` in the same environment. An older installed plugin can register a check even on a standalone block. | Check its version against the checkout. For example, a current FABulous check identifies standalone designs as inapplicable. See [plugin check results](signoff.md#the-runs-verdict). |

## During a run or after a restart

- **The directory already holds a run.** If you intend to continue the
  same design, use `python3 -m sipath run gcd8 runs/gcd8 --resume` with the
  original arguments and directory. Choose a new directory for an independent
  run. `--fresh` starts over and can overwrite previous results.
- **A step ran again.** Read the CLI’s `ran again` reason. If you updated
  SiPath since, every step runs again, because results depend on its code. Use
  the [recorded revision](README.md#returning-to-an-old-run) to continue
  the run without that. Otherwise check changes to RTL, constraints,
  initialization files, tool versions and step settings.
  Preserve the run graph and both input revisions if reuse looks wrong.
- **Unknown parent or a digest mismatch.** An older continuation may be
  missing its source attempt. Start a new work directory using the original
  source checkpoint. For a changed artifact, restore the exact recorded
  input from a trusted copy or regenerate it from the design. Keep the
  original graph and digests intact for diagnosis.
- **OpenROAD exited unexpectedly.** Find the failed attempt in `report.html`
  or `graph.json`. Check its `error`, `transcript_tail` and `openroad.log`.
  If the process died, it may have been unable to save its final state.
  Check the [known tool workarounds](workarounds.md) against the reported build.

### Capture a failure during global-route repair

If the failure occurs during repair **after global routing**, enable
`crash_bundle` in the relevant [route_digital variant](reference.md#route_digital)
on a new run. For a single variant, replace only the existing `route_digital`
entry with the following, keeping the rest of the flow and any other settings.

```yaml
- step: route_digital
  variants: [{repair_after_grt: true, crash_bundle: true}]
```

This captures the state just before repair. Allow tens of MB per attempt.
Open `debug/pre-grt-repair/manifest.json` under the attempt directory.
Check that `status` is `complete` before following the local `README.txt`.
Replay reconstructs router state from the parent and recorded commands.
It needs the original runtime, thread count and input paths. The inspection
snapshot cannot serve as a resume checkpoint.

## After execution

Refresh a report from its recorded evidence using
`python3 -m sipath report runs/gcd8` with the actual run directory.
Read both statuses at the top and the detail for every required check.

The report checks the run's files again, by the rules of the SiPath you
have installed, and replaces the earlier `report.html` and `metrics.json`.
An old run can therefore get another verdict than it had. It becomes
`inconclusive` if it recorded no file digests, or if its directory has moved
since. The command then prints a note. The report shows both verdicts and
what changed, and `metrics.json` keeps the recorded one as
`flow__verification__recorded__status`. `graph.json` isn't changed. To get
a full verdict by the current rules, move the directory back, or run the
design again in a new one.

| Symptom | Interpretation and next step |
|---|---|
| Exit 0, no GDS | Look for `--explore`, a flow ending before signoff or a platform without decks. Check the selected ancestry in `graph.json` and the [PDK limits](limits.md). |
| Exit 1 and one line such as `OpenROAD not available` or `missing input files` | The run did not start. Fix what the line names, then repeat `doctor` and the plan. |
| Exit 1 after steps ran | A step or required check failed. Start with the failing attempt’s error or the exact rule, net or corner in its report. |
| `power grid not connected` at `extract` | A supply is in several pieces. LVS can match all the same: on SKY130 the substrate joins the pieces of a ground net. Look for `PDN-0110` in the `physical` step's `openroad.log`, often where a strap ends at a macro's halo, and move the macro by a row or change its `halo` or the strap `offset`. See [Power-grid geometry](pdn-geometry.md). |
| Exit 2 with usage text | Check the name of the design and the command’s arguments with `python3 -m sipath run --help`. A previous run in the directory can also trigger this guard. |
| Exit 3 | Check execution first for cancellation or an exhausted budget. Otherwise inspect the inconclusive check, such as a timeout or unreadable signoff evidence. |
| A GDS exists but verification is incomplete | Look for omitted or stale checks and any later design change. Rerun the required checks on the selected design before relying on the layout. |

For OpenFrame, check the selected image and architecture in `doctor`,
then check the project’s `flow:`. Image qualification and the
[project’s own precheck](signoff.md#tapeout-precheck) are separate.
A successful wrapper signoff alone does not establish that precheck ran.

## What to include in an issue

Include the SiPath revision (`git rev-parse HEAD`), platform, tool versions,
PDK release, command, last successful step, failing attempt ID and the
smallest reproducing input you can share. Add the relevant error and log
excerpt, expected result and whether a fresh directory reproduces it.
Inspect files before sharing. Logs, graphs and replay bundles can contain
private paths, RTL, netlists and layout data.
