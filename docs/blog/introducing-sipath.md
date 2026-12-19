# Introducing SiPath — which layout would you keep?

Three open-source flows routed the same eight-bit circuit. All three met
its 10 ns clock. The fastest run produced the most setup margin and
**38 slew violations**.

SiPath is an [open-source RTL-to-GDS flow](../../README.md#the-reference-flow)
built around decisions like this one. You can try several placements
from the same floorplan, route the promising ones and compare timing
after extraction. SiPath keeps the alternatives and records how it
chose the winner.

## One block, three flows

The circuit is [GCD8](../../sipath/examples/rtl/gcd8.v). It finds the
greatest common divisor of two eight-bit numbers by subtracting and
swapping. We gave SiPath, OpenROAD-flow-scripts (ORFS) and LibreLane
Classic the [same SKY130A workload](../../bench/workloads/gcd8/workload.yaml),
including a 10 ns clock, 35% target core utilization and a 0.75 ns
transition limit. We ran each default configuration once and checked
all three routed databases with the same extraction and signoff tools.

| Flow | Worst setup slack | Slew violations | Cell area | Layout checks |
|---|---:|---:|---:|---|
| SiPath | +3.85 ns | **0** | 1,690 µm² | **Passed** |
| ORFS | **+4.59 ns** | 38 | 1,897 µm² | Failed |
| LibreLane Classic | +3.37 ns | 33 | 2,308 µm² | Failed |

ORFS finished in 24 seconds, LibreLane in 45 and SiPath in 47, excluding
the common checks. All three processes returned success. **Only SiPath's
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

## How would you try a different placement?

Would a denser placement give GCD8 more timing margin after routing?
Here is how you could explore that question in each flow.

- **ORFS** exposes [Make variables](https://openroad-flow-scripts.readthedocs.io/en/latest/user/FlowVariables.html)
  such as `PLACE_DENSITY`. Its [AutoTuner](https://openroad-flow-scripts.readthedocs.io/en/latest/user/InstructionsForAutoTuner.html)
  is a good fit when you want to sweep many combinations or optimize a
  power, performance and area objective across trials.
- **LibreLane** passes design file paths and metrics between steps in
  a [State object](https://librelane.readthedocs.io/en/latest/reference/architecture.html).
  You can replace steps in Classic through configuration or use a
  [custom Python flow](https://librelane.readthedocs.io/en/latest/usage/writing_custom_flows.html)
  to launch alternatives in parallel and implement your own selection rule.
- **SiPath** lets you declare a specific experiment in YAML. For example,
  share one floorplan, try three densities, keep two finalists plus the
  baseline and choose after extraction. One graph records the scores and
  checkpoints, so a reviewer can follow the choice back to the floorplan.

## Route GCD8 yourself

Follow the [quick start](../../README.md#quick-start) to install the tools
and PDK. From the repository root, preview the [design](../../sipath/examples/gcd8.yaml),
run the flow and render the layout. SiPath uses Yosys for synthesis,
OpenROAD for physical design and KLayout for design rule checks.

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

The three-flow comparison used the default placement. Now we’ll spend
two extra routing runs to test alternatives. This is the placement step
from the [route-aware GCD8 example](../../sipath/examples/gcd8_macro_route_search.yaml).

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
`{}` uses the default density. The placement score keeps the best two
candidates, **plus the default if it fell outside the top two**. Each
survivor gets its own clock tree, routing and parasitic extraction.

```sh
export SIPATH_THREADS=2
python3 -m sipath run gcd8_macro_route_search runs/intro-search
```

With the pinned ARM64 tools and a two-thread setting, all three placements
reached extraction. The ranking held up, even though every placement lost
some of its estimated margin.

| Placement density | Setup slack at placement | Setup slack after extraction |
|---|---:|---:|
| Default (0.55) | +4.155 ns | +3.854 ns |
| 0.50 | +4.338 ns | +4.069 ns |
| 0.70 | +4.581 ns | **+4.337 ns** |

The default ranked third, so keeping it gave us a direct comparison.
At density 0.70, the design gained **484 ps of extracted setup margin**
over the baseline, calculated from the [unrounded scores](gcd8-results.json).
Only that branch went on to signoff. It passed and exported
[reusable macro views](../examples.md#17-route-aware-search-an-openframe-wrapper-and-a-reusable-macro).

Open `runs/intro-search/graph.json` and find `decisions`. Each candidate's
`score` is the extracted slack used for this choice. Use those scores
for the comparison. In this revision, exporting views can overwrite the
summary slack in `metrics.json` with a placement estimate.

Follow the winning extraction attempt's `parent` links back to `place`
to see the density that produced it. You can also
[fork a rejected candidate](../flow.md#sweeps-and-ecos)
and try a different repair strategy without changing the original run.

If you want signoff to decide which candidate survives, add
[`verify_at: signoff`](../flow.md#sweeps-and-ecos) to the placement step.
SiPath then checks candidates in rank order until one passes or it runs
out of candidates.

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

The best reason to try SiPath is the next design review. When someone
asks, “Would the original placement have worked just as well?”, you can
open the same run, compare the extracted results and
[trace the selected layout](../flow.md#inspect-a-selected-branch-with-python)
back to the setting that changed.

[Interactive tutorial](../../notebooks/sipath_tutorial.ipynb) ·
[Driving SiPath from an agent](../agents.md)
