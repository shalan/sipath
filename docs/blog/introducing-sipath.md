# Introducing SiPath — why another RTL-to-GDS flow?

You change one placement setting and gain 215 ps of setup margin.
Would you merge the change? On our eight-bit GCD block, the same change
cost 52 ps of hold margin. A third placement improved both. We know
because we routed all three from the same floorplan and kept the results.

## Why we built SiPath

Open-source tools already take RTL to a layout. The hard part of timing
closure is deciding what to try next. A change that helps setup can hurt
hold. A better placement estimate can disappear after routing. And if
the clock constraints changed between runs, how much of the gain came
from the placement?

A team can write scripts to copy checkpoints, launch jobs, parse reports
and track which results still apply. As the design changes, those scripts
have to understand the same dependencies as the flow itself.

**We built SiPath so engineers can describe a design experiment as
directly as they describe the design itself.** The
[reference flow](../../README.md#the-reference-flow) runs Yosys, OpenROAD
and KLayout. The Python library underneath it lets you describe where to
branch, what to measure and when to choose. You can review those choices
in the same YAML file as the design and its constraints.

- **You decide where to spend compute.** In the experiment below, SiPath
  ran synthesis and floorplanning once, routed three candidates and ran
  signoff once. That gave us three sets of extracted timing numbers
  while sharing the work before placement.
- **You can revisit a decision.** SiPath keeps the alternatives, their
  inputs and their checkpoints in one graph. Change only the scoring
  rule and you can [rescore intact results](../flow.md#sweeps-and-ecos).
  Change a design input and SiPath [checks what it can reuse](../design-files.md#input-changes-during-execution).
- **You can delegate an experiment and check the answer.** An engineer
  using Python and an [AI agent using MCP](../agents.md#the-tools) can
  inspect the same attempts. Ask the agent which placement gained setup
  at the expense of hold. You can check its answer against the extracted
  numbers. The design’s required checks still decide whether the
  selected branch passes.

## When would you choose SiPath?

SiPath, ORFS and LibreLane all support experimentation. The best fit
depends on what you want to control.

- **OpenROAD-flow-scripts (ORFS)** exposes [Make variables](https://openroad-flow-scripts.readthedocs.io/en/latest/user/FlowVariables.html)
  such as `PLACE_DENSITY`. Its [AutoTuner](https://openroad-flow-scripts.readthedocs.io/en/latest/user/InstructionsForAutoTuner.html)
  is a good fit when you want to sweep many combinations or optimize a
  power, performance and area objective across trials.
- **LibreLane** passes design file paths and metrics between steps in
  a [State object](https://librelane.readthedocs.io/en/latest/reference/architecture.html).
  You can replace steps in Classic through configuration or use a
  [custom Python flow](https://librelane.readthedocs.io/en/latest/usage/writing_custom_flows.html)
  to launch alternatives in parallel and implement your own selection rule.
- **SiPath** is a better fit when you want a specific decision built into
  a repeatable flow. For example, keep the baseline, rank the routed
  alternatives by setup slack and try the next candidate if signoff
  fails. SiPath already implements that policy through a few YAML fields,
  including the fallback and the record of failed attempts.

## Route GCD8 yourself

[GCD8](../../sipath/examples/rtl/gcd8.v) finds the greatest common divisor
of two eight-bit numbers by subtracting and swapping. It is small enough
to route several times while you work through the example.

Follow the [quick start](../../README.md#quick-start) to install the tools
and PDK. From the repository root, preview the [design](../../sipath/examples/gcd8.yaml),
run the flow and render the layout.

```sh
python3 -m sipath run gcd8 runs/intro-gcd8 --plan
python3 -m sipath run gcd8 runs/intro-gcd8
python3 -m sipath report runs/intro-gcd8 --render
```

![Routed SKY130A layout of the eight-bit GCD block](gcd8-routed.png)

*GCD8 on SKY130A, rendered from [an earlier run](https://github.com/shalan/sipath/tree/bbe790caa7f38092afb2a5b92fe1aa69eb4d7e03).*

Open `runs/intro-gcd8/report.html`. Check the setup and hold margins,
then read the equivalence row. In our run the checker established that
the mapped circuit matched the RTL for **ten cycles from reset**. That
leaves later cycles unproven. The parent design also needs to check
metal density after integrating the macro. [What signoff covers](../signoff.md)

If you automate the run, read `flow__execution__status` and
`flow__verification__status` in `metrics.json`. The first tells you
whether the tools finished. The second tells you what the checks
established. The difference matters on the larger design below.

## Give the baseline a chance to win

Would a denser placement improve timing after routing? Here is the
placement step from the [route-aware GCD8 example](../../sipath/examples/gcd8_macro_route_search.yaml).

```yaml
- step: place
  variants: [{}, {density: 0.50}, {density: 0.70}]
  parallel: 3
  score: routability_then_wns
  keep: 2
  decide_at: extract
  decide_score: setup_wns
```

SiPath synthesizes and floorplans the circuit once. The empty variant
`{}` uses the default density. SiPath keeps the two highest-ranked
candidates, **plus the default if it fell outside the top two**. Each
survivor gets its own clock tree, routing and parasitic extraction.

```sh
export SIPATH_THREADS=2
python3 -m sipath run gcd8_macro_route_search runs/intro-search
```

With the pinned ARM64 tools and a two-thread setting, all three placements
reached extraction. Each lost some of its estimated setup margin.

| Density | Setup at placement | Setup after extraction | Hold after extraction |
|---|---:|---:|---:|
| Default (0.55) | +4.155 ns | +3.854 ns | +0.175 ns |
| 0.50 | +4.338 ns | +4.069 ns | +0.122 ns |
| 0.70 | +4.581 ns | **+4.337 ns** | +0.177 ns |

At 0.50, the setup gain came with the hold penalty we saw at the start.
The default ranked third at placement. Keeping it gave us a baseline
for both comparisons. At 0.70 we gained **484 ps of extracted setup
margin** and kept slightly more hold margin than the default, using
the [unrounded measurements](gcd8-results.json). Only that branch went
on to signoff. It passed and exported
[reusable macro views](../examples.md#17-route-aware-search-an-openframe-wrapper-and-a-reusable-macro).

Open `runs/intro-search/graph.json` and find `decisions`. Each candidate's
`score` is the extracted slack used for this choice. Use those scores
for the comparison. At the measured revision (`f396b6e`), a
[reporting bug](https://github.com/shalan/sipath/issues/473) let the view
export replace the summary slack with a placement estimate.

Follow the winning extraction attempt's `parent` links back to `place`
to see the density that produced it. You can also
[fork a rejected candidate](../flow.md#sweeps-and-ecos)
and try a different repair strategy without changing the original run.

If you want signoff to decide which candidate survives, add
[`verify_at: signoff`](../flow.md#sweeps-and-ecos) to the placement step.
SiPath then checks candidates in rank order until one passes or it runs
out of candidates.

## How do the default flows compare?

The placement search above gave SiPath two extra routes. For a separate
comparison we used the default settings of each flow, with no placement
sweep. SiPath, ORFS and LibreLane Classic received the
[same SKY130A workload](../../bench/workloads/gcd8/workload.yaml), including
a 10 ns clock, 35% target core utilization and a 0.75 ns transition limit.
We ran each flow once and checked all three routed databases with the
same extraction and signoff tools.

| Flow | Worst setup slack | Slew violations | Cell area | Layout checks |
|---|---:|---:|---:|---|
| SiPath | +3.85 ns | **0** | 1,690 µm² | **Passed** |
| ORFS | **+4.59 ns** | 38 | 1,897 µm² | Failed |
| LibreLane Classic | +3.37 ns | 33 | 2,308 µm² | Failed |

ORFS finished in 24 seconds, LibreLane in 45 and SiPath in 47, excluding
the common checks. All three flows exited successfully. **Only SiPath's
layout passed the common checks.** It also used the least cell area.

How can a signal arrive early and still switch too slowly? Setup slack
measures how far ahead of its deadline the data arrives. Slew measures
how long the transition itself takes. Both limits matter.

SiPath's [post-route repair](../flow.md#routing-and-repair) uses resistance
and capacitance extracted from the detailed routes to find slow transitions.
It can strengthen a driver or insert a buffer, reroute the affected nets
and measure again. On an earlier AES run, the global routing estimate
showed zero slew violations. Detailed routing revealed 499 at the slow
corner. Two rounds of sizing and buffering cleared them.

[GCD8 measurements, tool versions and input hashes](gcd8-results.json)

<details>
<summary>How we compared the layouts and how to repeat the experiment</summary>

We ran the benchmark on 19 December 2026 at
[revision `f396b6e`](https://github.com/shalan/sipath/commit/f396b6ee3f0a999f9d639ad99ad4a1ed2a20119b).
Each flow had a budget of 12 CPUs, 24 GB and 30 minutes. SiPath and ORFS
shared a tools image. LibreLane used its own pinned versions. These
times include different amounts of verification and vary with host load.

The [benchmark harness](../../bench/flow_compare.py) re-extracted each
routed database and generated a fresh GDS. SiPath's `sky130A-layout-v2`
checks covered physical rules, connectivity, electrical limits, constrained
endpoints and timing across nine corners. A match from either KLayout or
Netgen counted for LVS. Each verdict applies to the reconstructed layout.
The original GDS and RTL equivalence need their own checks.

On an ARM64 Docker host, follow the [quick start](../../README.md#quick-start)
to install the PDK and SiPath tools image. Pull the locked LibreLane image
as well, then run the comparison from the repository root.

```sh
docker pull "$(python3 -c 'from sipath.toolchain import image; print(image("librelane_arm64"))')"
python3 bench/flow_compare.py gcd8 --out runs/intro-compare
python3 bench/flow_compare.py --summary --out runs/intro-compare
```

The comparison returns a nonzero status if any layout fails. Inspect
each flow's `record.json` under `runs/intro-compare/gcd8/default/`.
The [benchmark guide](../benchmarks.md#three-flows-one-judge) explains
the checks and the limits of a single run.

</details>

## What happens on a larger design?

In the [archived SKY130A comparison](../benchmarks.md#three-flows-one-judge),
the same three flows tackled the ORFS AES design. At 8 ns, SiPath had
just **32 ps** of setup margin at the worst corner. ORFS missed by
1.67 ns and LibreLane by 1.81 ns. SiPath also used the least cell area,
about 4% less than ORFS and 19% less than LibreLane.

On that 8 ns run, SiPath took 105 minutes, LibreLane 83 and ORFS 14.
Each flow ran a different set of checks, and machine load varied.
SiPath passed the common layout checks but exited with inconclusive
verification because RTL equivalence timed out. At the original 3.6 ns
clock, **all three missed setup**.

The [archived AES results](../../bench/results/flows/) cover one recorded
run per configuration and predate the stricter check for unconstrained
endpoints. The GCD8 comparison above uses the newer check.

Try it on a block your team knows. Pick a placement decision you still
debate, keep today’s layout as the baseline and agree on the checks a
replacement must pass. At the next review you can
[trace the selected layout](../flow.md#inspect-a-selected-branch-with-python)
and show what you gained, what it cost and which alternatives you ruled out.

[Interactive tutorial](../../notebooks/sipath_tutorial.ipynb) ·
[Driving SiPath from an agent](../agents.md)
