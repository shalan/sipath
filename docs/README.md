# SiPath documentation by revision

For the code you are browsing, start with the [quick start](../README.md#quick-start)
or the [illustrated introduction](blog/introducing-sipath.md). For an existing
run, match the documentation to its recorded revision before comparing
defaults or deciding whether to resume it.

| Task | Guide in this checkout |
|---|---|
| Set up a toolchain and PDK | [PDKs and runtimes](pdks-and-runtimes.md#setup) · [Toolchain lock](../sipath/toolchain.json) |
| Place or verify macro pins | [Pin placement and template checks](pin-placement.md) |
| Prepare a design | [Design files](design-files.md) · [Examples](examples.md) · [Parameter reference](reference.md) |
| Set layer ranges, blockages and net rules | [Digital routing controls](digital-routing.md) |
| Check suggested parameters | [Evaluate parameter suggestions](proposals.md) |
| Tune implementation parameters | [Tuning guide](tuning.md) · [Optuna plugin](../plugins/optuna/README.md) · [MCP campaigns](agents.md#running-a-tuning-campaign) |
| Interpret a result | [Flow](flow.md) · [Signoff](signoff.md) · [Limits](limits.md) · [Workarounds](workarounds.md) |
| Compare physical variants | [Independent evaluation](evaluation.md) |
| Compare revisions | [Change and migration notes](../CHANGELOG.md) · [Benchmarks](benchmarks.md) · [Tests](testing.md) |
| Configure supply rails, stripes and rings | [Power-grid geometry](pdn-geometry.md) |

## Match a checkout or saved run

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

A package version can span many commits. If the commit is missing, retain
the recorded version, code digest, installation source and toolchain
details. A code digest alone cannot identify the Git revision.

When the commit is available locally, use it to read the matching guide
without changing your checkout. Replace the example hash with yours.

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
