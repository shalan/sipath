# Example flows

Part of the [SiPath documentation](README.md).

Recipes, one feature each: a design-file snippet, the command, and what to look
at afterwards. A snippet with `flow:` replaces the `flow:` of a design file (the
rest of the file stays as it is); every snippet here is checked against the
design-file schema and the declared step parameters by the unit tests, so the
names are the ones SiPath accepts. Full designs for most recipes are in
`sipath/examples/` ([design files and examples](design-files.md)). The
[tutorial notebook](../notebooks/sipath_tutorial.ipynb) runs most recipes, in
Colab or Codespaces (the hour-long mcu8 and OpenFrame runs are left commented
out there).

- [1. RTL to a signed-off layout](#1-rtl-to-a-signed-off-layout)
- [2. A first cut at PPA, then the clock](#2-a-first-cut-at-ppa-then-the-clock)
- [3. Synthesis: recipes, front ends, the fallback](#3-synthesis-recipes-front-ends-the-fallback)
- [4. Placement variants chosen by a score](#4-placement-variants-chosen-by-a-score)
- [5. Hard macros: comparing placers](#5-hard-macros-comparing-placers)
- [6. Analog nets: guard, shields, coupling limits](#6-analog-nets-guard-shields-coupling-limits)
- [7. A full die with a pad ring](#7-a-full-die-with-a-pad-ring)
- [8. An OpenFrame chip, prechecked, with its seal ring](#8-an-openframe-chip-prechecked-with-its-seal-ring)
- [9. Hardened macros in a parent design](#9-hardened-macros-in-a-parent-design)
- [10. Signoff checks one by one, and your own step](#10-signoff-checks-one-by-one-and-your-own-step)
- [11. Resume, and a step under another name](#11-resume-and-a-step-under-another-name)
- [12. An ECO from Python](#12-an-eco-from-python)
- [13. Driving a run from an agent (MCP)](#13-driving-a-run-from-an-agent-mcp)
- [14. Regression limits and repeated runs](#14-regression-limits-and-repeated-runs)
- [15. Design-space exploration: sweeps at several steps, in parallel](#15-design-space-exploration-sweeps-at-several-steps-in-parallel)
- [16. Heatmaps and adaptive rounds: hotspots into the next placement](#16-heatmaps-and-adaptive-rounds-hotspots-into-the-next-placement)
- [17. Route-aware search: an OpenFrame wrapper and a reusable macro](#17-route-aware-search-an-openframe-wrapper-and-a-reusable-macro)

## 1. RTL to a signed-off layout

Run these commands from the repository root. Save this YAML as
`my_gcd8.yaml` there. SiPath resolves the RTL and SDC relative to that
file and uses its default flow when the `flow:` list is absent.

```yaml
name: gcd8
top: gcd8
mode: macro
pdk: sky130A
rtl: [sipath/examples/rtl/gcd8.v]
sdc: sipath/examples/rtl/gcd8.sdc
core_utilization: 0.4
```

```bash
python3 -m sipath run my_gcd8.yaml runs/my-gcd8 --plan
python3 -m sipath run my_gcd8.yaml runs/my-gcd8 --snapshots
python3 -m sipath report runs/my-gcd8
```

Open `runs/my-gcd8/report.html` for each step's attempts, metrics and
pictures. `sipath render runs/my-gcd8 place` draws the selected placement
again. In a fresh run, `runs/my-gcd8/signoff/0/signoff.json` records DRC,
LVS, antennas and nine-corner timing. After resume, find the selected
attempt in `graph.json`.

The [shipped GCD8 design](../sipath/examples/gcd8.yaml) spells out its flow,
uses 0.35 utilization and includes a 6 µm core margin.

## 2. A first cut at PPA, then the clock

Use `--explore` to estimate PPA and choose a clock from global routing.
This mode uses the typical corner and skips equivalence, detailed routing,
extraction and signoff. Its runtime depends on the design and host.

```bash
python3 -m sipath run sipath/examples/gcd8.yaml runs/gcd8_explore --explore
```

`ppa.md` gives cell area, utilization, WNS/TNS/WHS, power, wirelength, and per
clock the achievable period and a suggested `create_clock`. Put that period in
the SDC, then run the full flow (recipe 1).

## 3. Synthesis: recipes, front ends, the fallback

The synth step maps with several ABC recipes in one attempt and keeps the
smallest netlist that meets timing. Choose the recipe set, the corner and what
to do when nothing meets timing:

```yaml
flow:
- step: synth
  variants: [{abc_sweep: balanced, synth_fallback: least_area}]
- step: floorplan
- step: physical
- step: place
- step: cts
- step: route_analog
- step: route_digital
- step: route_repair
- step: extract
- step: signoff
```

Or make every recipe × front end a separate attempt (Booth multipliers,
prefix adders), picked by `synth_select`:

```yaml
flow:
- step: synth
  sweep: delay
  synth_opts_sweep: [[], [booth], [adder=kogge-stone], [adder=han-carlson]]
```

The selected attempt's `abc_sweep.why` says which recipe won and why; the
[synthesis bench](benchmarks.md#synthesis-bench) has measured numbers.

## 4. Placement variants chosen by a score

Any step takes `variants` (one attempt each, run `parallel` at a time) and a
named `score` that picks the one the next step continues from; the others stay
in `graph.json`.

```yaml
flow:
- step: synth
- step: floorplan
- step: physical
- step: place
  variants: [{density: 0.5}, {density: 0.6}, {density: 0.7, routability_driven: false}]
  score: routability_then_wns
  parallel: 3
- step: cts
- step: route_analog
- step: route_digital
- step: route_repair
- step: extract
- step: signoff
```

`routability_then_wns` ranks by global-route overflow first, so a congested
variant loses on score rather than failing later. Other scores: `auto` (setup
slack when constrained, else wirelength), `setup_wns`, `wns_then_hpwl`,
`drc_then_slack`, `macro_quick`, `synth_select`; plugins register more, and
MCP's `list_scores` lists them all.

## 5. Hard macros: comparing placers

Macros without a `location` are placed by the `macros` step. Four methods,
each checked against the same rules (halo, channel, pin clearance, analog
guard) and scored by a quick place and route:

```yaml
macros:
- {inst: "bank[0].u_ram", sram: sky130_sram_1kbyte_1rw1r_32x256_8, halo: 15,
   supplies: {"^vccd1$": VDD, "^vssd1$": VSS}}
keepouts: [[0, 0, 100, 100]]
macro_channel: 30
flow:
- step: synth
- step: floorplan
- step: macros
  variants: [{method: random, seed: 1}, {method: random, seed: 2}, {method: mpl},
             {method: bus, seed: 3, orients: [R0, MX]}, {method: cdlns, placer_seconds: 120}]
  score: macro_quick
  parallel: 4
```

`bus` needs at least two movable banks with shared data inputs and space
for facing rows or columns. Without them, or without room for the other
macros beside the groups, it falls back to `random`. On the die in
`sram8.yaml` it gives slightly shorter macro nets than `random` but not a
shorter estimated wirelength in total, so keep `random` among the variants.
`cdlns` needs the placer's Python once: `python3 -m sipath setup-placer`.
`sipath/examples/sram8.yaml` is eight SRAMs placed this way; the
[macro placement benchmark](benchmarks.md#macro-placement) compares the
methods.

### Compare two banks after detailed routing

Run `python3 -m sipath run sipath/examples/sram2.yaml runs/sram2` from
the repository root. The [8 KiB example](../sipath/examples/sram2.yaml)
connects two ChipFoundry 1024 × 32 SRAMs to 32 shared, registered write
data lines. Word address bit 10 selects the bank. The 25 ns clock drives
both banks. Check `macros` for a single 32-bit bus group. The R90 and
MXR90 orientations line up the data pins across a 65 µm channel. Each
bank connects its met2 supply pins through met3 and met4 to the met5 grid.

To check back-to-back reads across the bank boundary with Icarus Verilog,
run `python3 -m unittest sipath.tests.test_route_search.RouteSearchRtl.test_sram2_shared_bus`.
The testbench supplies a simple synchronous memory model for the wrapper.

For a random placement with the same allowed orientations, seed, die,
routing budget and signoff checks, run this from the same directory.

```python
from sipath import designfile

variant = {"method": "random", "seed": 3, "orients": ["R90", "MXR90"]}
flow = designfile.run("sipath/examples/sram2.yaml", "runs/sram2-random",
                      overrides={"macros": {"variants": [variant]}})
print(flow.verification()["verification"])
flow.close()
```

| Method | Routed wire (µm) | Worst setup slack (ns) | Worst hold slack (ns) |
| --- | ---: | ---: | ---: |
| Bus | 34,501 | +16.989 | +0.157 |
| Random | 34,054 | +16.721 | +0.145 |

Both SKY130 runs passed with zero DRC and antenna violations. Wirelength
comes from `route_digital`. Slack is the worst across the three extracted
signoff corners. On this seed, bus placement had more timing margin and
random used less wire. These runs use abstract SRAM views, so DRC and
LVS check the integration around each bank. SRAM internals are outside
the scope of these checks.

## 6. Analog nets: guard, shields, coupling limits

Analog nets are routed first with a wide rule and frozen; later digital wiring
keeps that spacing. Shield the sensitive ones and bound their coupling:

```yaml
analog_nets: [ana_in, vref]
analog_shield: [ana_in]          # grounded wires on both sides
analog_keepaway: true            # no digital wiring on the layers above and below
flow:
- step: synth
- step: floorplan
- step: physical
- step: place
- step: cts
- step: route_analog
  variants: [{shield_tie_um: 30}]
- step: route_digital
- step: route_repair
- step: extract
  variants: [{max_analog_coupling_ff: 1.5, max_analog_aggressor_ff: 0.5}]
- step: signoff
```

`route_analog`'s outputs give each shielded net's coverage; `extract` writes
`analog_coupling.md` (each analog net's coupling to digital nets and its worst
aggressors) and fails above the limits. `sipath/examples/dp8.yaml` and
`mcu8.yaml` shield their analog nets ([analog coupling](benchmarks.md#analog-coupling)).

## 7. A full die with a pad ring

`mode: die` generates the pad ring from rules (supply pairs on every edge,
analog pads next to their supplies, every IO control pin tied) and routes 3.3 V
analog supplies from their pads:

```yaml
name: chip
top: chip
mode: die
pdk: sky130A
netlist: rtl/chip_flat.v
sdc: rtl/chip.sdc
die: [0, 0, 1500, 1500]
core_margin: 241
pads:
- {inst: pad_clk, edge: west, order: 0, master: sky130_ef_io__gpiov2_pad_wrapped}
- {inst: vccd_w, edge: west, order: 1, master: sky130_ef_io__vccd_hvc_pad}
- {inst: vssd_w, edge: west, order: 2, master: sky130_ef_io__vssd_hvc_pad}
- {inst: vddio_w, edge: west, order: 3, master: sky130_ef_io__vddio_hvc_pad}
- {inst: vssio_w, edge: west, order: 4, master: sky130_ef_io__vssio_hvc_pad}
- {inst: vdda_w, edge: west, order: 5, master: sky130_ef_io__vdda_hvc_pad}
- {inst: vssa_w, edge: west, order: 6, master: sky130_ef_io__vssa_hvc_pad}
- {inst: vccd_s, edge: south, order: 0, master: sky130_ef_io__vccd_hvc_pad}
- {inst: vssd_s, edge: south, order: 1, master: sky130_ef_io__vssd_hvc_pad}
# ... the other pads: a VDDIO/VSSIO pair on every edge with signal pads
pad_kinds: {pad_clk: input}
pad_supplies: {"^VCCD$": VDD, "^VSSD$": VSS, "^VDDA$": VDDA, "^VSSA$": VSSA}
analog_supplies: [VDDA, VSSA]
```

A die is a chip core, and it gets a core ring joined to the supply pads
without a `pdn` section. The run is refused when `pad_supplies` leaves VDD or
VSS without a pad, or when `pdn` turns the ring off.

`sipath/examples/mcu8.yaml` is a complete die: 39 pads, an SRAM, an ADC and a
DAC, analog nets shielded; `python3 -m sipath run mcu8`.

## 8. An OpenFrame chip, prechecked, with its seal ring

A harness makes the design the frame's wrapper (template die and pins, frame
supplies, power grid). After signoff, ChipFoundry's own precheck runs on the
exported project, and `integrate` puts the wrapper into the frame's layout
with the seal ring:

```bash
python3 -m sipath new myproj --template openframe --set inputs=8 --set outputs=6
python3 -m sipath doctor   # the image, Magic and cf-precheck are ready
```

The default image, the qualified SiPath tools image locked in
`sipath/toolchain.json` (`images.sipath`), carries Magic, Netgen and
cf-precheck, so integration and precheck need nothing more. Only on a
platform with no qualified record does SiPath fall back to separate Magic and
precheck images (`images.magic`, `images.precheck`). Build those once, the
Magic image first (the precheck image builds on it):

```bash
docker build --platform linux/amd64 -t sipath/orfs-magic:8.3.685 docker/magic
docker build --platform linux/amd64 -t sipath/precheck:1.3.7 docker/precheck
```

An image built on another machine gets another digest, so point the
configuration at yours.
Where Docker gives a local build a repository digest (Docker Desktop's
containerd store: `docker image inspect --format '{{json .RepoDigests}}'
sipath/orfs-magic:8.3.685` lists one), pin it:

```bash
export SIPATH_MAGIC_IMAGE="$(docker image inspect --format '{{index .RepoDigests 0}}' sipath/orfs-magic:8.3.685)"
export SIPATH_PRECHECK_IMAGE="$(docker image inspect --format '{{index .RepoDigests 0}}' sipath/precheck:1.3.7)"
```

Otherwise (the classic engine keeps none for a local build) name the tags and
allow unpinned images, which the run's provenance then records:

```bash
export SIPATH_MAGIC_IMAGE=sipath/orfs-magic:8.3.685 SIPATH_PRECHECK_IMAGE=sipath/precheck:1.3.7 SIPATH_REQUIRE_DIGEST=0
```

`python3 -m sipath toolchain --check` shows which images are configured and
whether they are the locked ones.

```yaml
flow:
- step: synth
- step: floorplan
- step: physical
- step: place
- step: cts
- step: route_analog
- step: route_digital
- step: route_repair
- step: extract              # no fill: the example wrapper passes the precheck's density check without it;
- step: signoff              #   add - step: fill before extract for a design that needs it
- step: precheck
- step: integrate
  variants: [{seal_ring: true}]
```

`precheck`'s outputs list every cf-precheck check (LVS with Netgen, OEB with
CVC, XOR, KLayout DRC, ...); `integrate`'s `chipcheck` confirms the die, the
wrapper at its origin and unchanged, and the seal ring centred and touching
nothing. `sipath/examples/openframe_gcd8.yaml` is a gcd on the east-edge pads;
its own flow integrates without the seal ring and has no `precheck`: add
those as above (its live test does).

### Optional assembly views for OpenFrame

For a downstream pad simulation, end the flow with

```yaml
flow:
# ... earlier steps through signoff and precheck ...
- step: integrate
  variants: [{seal_ring: true, assembly_views: true}]
```

This requires passing the configured wrapper checks, extraction and the SKY130
OpenFrame harness. SiPath checks the wrapper verdict and the extracted SPEF
for every signoff corner before staging the frame or running Magic. It
checks them again before publication. The step adds a required `assembly_views` check and
publishes `chip_assembly.json`. A plugin after integration can call
`sipath.assembly.current(ctx)` to verify and load the manifest. It binds
the checked chip and wrapper GDS, chipcheck report, signoff, powered and
logical wrapper netlists, pinned frame top and IO, GPIO bus mapping,
digital models, wrapper SDC and each corner's wrapper Liberty and SPEF.
Each record contains an absolute local path and content digest. Keep the
run and its dependencies together. A later edit, missing evidence or
different integration invalidates the handoff.

A passing `assembly_views` check establishes that the functional views
are available. Read `wrapper_qualification` in the v2 manifest for the
scope of wrapper signoff. Its `status` is `qualified` only when the pinned
report includes passing, required results for every standard wrapper
check. Otherwise the handoff is `functional_only` and lists
`omitted_checks`, `informational_checks` and `failed_checks`. For example,
a wrapper run that omitted DRC and LVS can support functional replay
with `omitted_checks: [drc, lvs]`. A failed required check blocks publication.
Regenerate older manifests with `integrate`.

The chip netlist consists of the frame reference and the powered
wrapper. The GDS check verifies geometry and placement. Frame connectivity
still depends on the reference netlist. The digital POR assumes good
supplies for 100 ns. Full-chip LVS, analog reset behavior and pad timing
remain separate checks. Chip timing needs matching IO libraries, external
constraints and parasitics for the entire assembly.

## 9. Hardened macros in a parent design

Harden a signed-off design into views (abstract LEF, Liberty per corner, GDS,
SPEF, netlists), then place it in a parent:

```bash
python3 -m sipath harden gcd8 sipath/examples/hardened/gcd8
```

```yaml
macros:  # views: relative to the design file (here one in sipath/examples/)
- {inst: u0, views: hardened/gcd8, location: [20, 20]}
- {inst: u1, views: hardened/gcd8, location: [160, 20]}
```

The parent signs off with the macros' insides checked (DRC sees their layout,
LVS their netlist); `sipath/examples/gcd8_pair.yaml` does this with two gcd8.

## 10. Signoff checks one by one, and your own step

Each signoff check is also a step (its own process, resumable, its own
variants), and a step function can be named by import path:

```yaml
flow:
- step: synth
- step: floorplan
- step: physical
- step: place
- step: cts
- step: route_analog
- step: route_digital
- step: route_repair
- step: extract
- step: drc
- step: lvs
- step: timing
  variants: [{require: [setup, hold]}]
- step: mypkg.checks:inst_count
  variants: [{at_least: 100}]
```

```python
# mypkg/checks.py
from sipath.params import Param


def inst_count(ctx):
    """A step: counts instances (OpenROAD session in ctx.session) and checks a floor."""
    n = int(ctx.session.value("llength [[ord::get_db_block] getInsts]"))
    ctx.metrics["user_insts"] = n
    if n < ctx.params["at_least"]:
        raise RuntimeError(f"only {n} instances")


inst_count.params = [Param("at_least", "int", 1, "fewest instances accepted", min=0)]
inst_count.requires, inst_count.provides = {"netlist"}, set()  # what it reads, what it adds
```

A step declares what it needs from the steps before it and what it adds (see
[what each step needs](flow.md#what-each-step-needs)); one that declares
nothing runs unchecked, with a warning.

A whole package of steps, scores, checks and harnesses registers through
`plugins: [mypkg.sipath_ext]` (`sipath/examples/plugin_example.py`).

## 11. Resume, and a step under another name

An interrupted run continues where it stopped; finished attempts are kept. A
step whose inputs changed since (an edited SDC, RTL or macro view, another PDK
release or image) runs again with every step after it, never reused silently;
its old attempts stay in `graph.json` as `stale`, with the reason:

```bash
python3 -m sipath run mcu8 runs/mcu8 --resume
```

A step can run again under another name with `fn:`, for example a quick
signoff of a few checks before the full one:

```yaml
flow:
- step: synth
- step: floorplan
- step: physical
- step: place
- step: cts
- step: route_analog
- step: route_digital
- step: route_repair
- step: extract
- step: signoff_quick
  fn: signoff
  variants: [{checks: [drc, setup, hold], require: [drc, setup, hold]}]
- step: signoff
```

## 12. An ECO from Python

ECOs (resize, buffer) continue from the head of a run, are checked for
structural equivalence before routing, re-route only the touched nets and are
rejected if setup or hold slack drops by more than `max_slack_loss`:

```python
from sipath import designfile

flow = designfile.run("sipath/examples/dp8.yaml", "runs/dp8")
head = flow.steps["signoff"].selected
eco = flow.eco("eco1", head, [
    {"op": "resize", "inst": "u_acc.x_0", "master": "sky130_fd_sc_hd__xor2_2"},
    {"op": "buffer", "net": "u_acc.n_3", "master": "sky130_fd_sc_hd__buf_2"},
])
print(eco.selected.metrics["wns"], eco.selected.outputs.get("equivalence"))
```

## 13. Driving a run from an agent (MCP)

`python3 -m sipath mcp` serves the tools on stdio; register it with an MCP
client as a command. A session, as tool calls. Every step but the first names
its `parent`: the attempt the previous call's result reports as `selected`
(only a selected attempt may be continued):

```text
open_run      {"design": "gcd8", "workdir": "runs/agent_gcd8"}                     -> run_id R
run_step      {"run_id": R, "step": "synth"}                                        -> selected synth.0
run_step      {"run_id": R, "step": "floorplan", "parent": "synth.0"}               -> floorplan.0
run_step      {"run_id": R, "step": "physical", "parent": "floorplan.0"}            -> physical.0
run_step      {"run_id": R, "step": "place", "parent": "physical.0",
               "variants": [{"density": 0.5}, {"density": 0.7}],
               "score": "routability_then_wns", "parallel": 2, "background": true}  -> job_id J
job_status    {"job_id": J}                       (progress, then the result: place.0 and place.1, one selected, say place.1)
list_attempts {"run_id": R, "step": "place"}
get_outputs   {"run_id": R, "attempt": "place.1"}                                   (metrics, reports, files)
render_checkpoint {"run_id": R, "attempt": "place.1"}                               (a layout picture)
query_heatmap {"run_id": R, "attempt": "place.1", "map": "rudy"}                    (congestion: peak, hotspots)
run_step      {"run_id": R, "step": "cts", "parent": "place.1"}                     -> cts.0
run_step      {"run_id": R, "step": "route_analog", "parent": "cts.0"}              -> route_analog.0
run_step      {"run_id": R, "step": "route_digital", "parent": "route_analog.0"}    -> route_digital.0
run_step      {"run_id": R, "step": "route_repair", "parent": "route_digital.0"}    -> route_repair.0
run_step      {"run_id": R, "step": "fill", "parent": "route_repair.0"}             -> fill.0
run_step      {"run_id": R, "step": "extract", "parent": "fill.0"}                  -> extract.0
run_step      {"run_id": R, "step": "signoff", "parent": "extract.0"}               -> signoff.0
run_eco       {"run_id": R, "parent": "signoff.0",
               "ops": [{"op": "resize", "inst": "_152_", "master": "sky130_fd_sc_hd__nand2_4"}]}   (a NAND2 of gcd8's netlist)
```

An ECO continues from the head of the run: a selected attempt nothing has
continued from yet (here `signoff.0`). The live tests run this session as
printed (`LiveDocs`), so it stays true. The attempt numbers are what this run
gives; a retried attempt is numbered after the others, so read each one from
the result rather than assuming `.0`.

`describe_step` gives any step's parameters as a JSON Schema; arguments are
checked before anything runs ([agents](agents.md)).

## 14. Regression limits and repeated runs

Freeze a good run's results as limits, then check later runs against them:

```bash
python3 -m sipath limits runs/gcd8 gcd8 --suggest      # an entry for sipath/tests/limits.yaml
python3 -m sipath limits runs/gcd8 gcd8                # exit 1 on a violation
```

Compare configurations over repeated runs (median, min and max of each
metric, and where identical inputs diverge step by step):

```bash
python3 bench/repeat_compare.py aes --repeats 2 \
    --config knee:synth.synth_fallback=knee --config least_area:synth.synth_fallback=least_area
```

The live tests check their runs against `limits.yaml`, nightly in CI
([tests, limits and CI](testing.md)).

## 15. Design-space exploration: sweeps at several steps, in parallel

`sipath/examples/gcd8_explore.yaml` sweeps three steps of gcd8 at a 4 ns clock.
Each step runs its variants side by side, its `score` selects one, and the next
step continues from that one only, so the run follows the best path found so
far rather than every combination (2 + 3 + 2 attempts, not 2 × 3 × 2):

```yaml
config: {parallel_cap: 4}    # most attempts alive at once, across the run
flow:
- step: synth                # two recipe sets, each swept inside its attempt
  variants: [{abc_sweep: delay}, {abc_sweep: area}]
  score: synth_select
  parallel: 2
- step: floorplan
- step: physical
- step: place                # three densities, three at a time
  variants: [{density: 0.45}, {density: 0.6}, {density: 0.75}]
  score: routability_then_wns
  parallel: 3
- step: cts
- step: route_analog
- step: route_digital        # with and without repair on global-route parasitics
  variants: [{repair_after_grt: true}, {repair_after_grt: false}]
  score: drc_then_slack
  parallel: 2
- step: route_repair
- step: fill
- step: extract
- step: signoff
```

First the quick sweep, then the full one:

```bash
python3 -m sipath run sipath/examples/gcd8_explore.yaml runs/gcd8_x --explore   # global routing only
python3 -m sipath run sipath/examples/gcd8_explore.yaml runs/gcd8_full          # to signoff
python3 -m sipath report runs/gcd8_full                                         # every attempt, why it lost
```

Measured 2026-10-20 to 23 (Apple-silicon Mac, the amd64 ORFS image under
Rosetta, 12 threads; the step table and the explore run while another long
run shared the machine):

| step | variant | full flow: result | selected |
|---|---|---|---|
| synth | `abc_sweep: delay` | `delay_map_resyn`, +0.519 ns at ss_max, 1,768 µm² | ✓ |
| synth | `abc_sweep: area` | `yosys_default`, −0.825 ns, 1,710 µm² | |
| place | `density: 0.45` | WNS +0.250 ns, HPWL 3,437 µm, no overflow | |
| place | `density: 0.6` | WNS +0.225 ns, HPWL 3,341 µm | |
| place | `density: 0.75` | WNS +0.300 ns, HPWL 3,209 µm | ✓ |
| route_digital | `repair_after_grt: true` | WNS +0.126 ns, DRC 0, 4,289 µm | ✓ |
| route_digital | `repair_after_grt: false` | WNS +0.056 ns, DRC 0, 4,124 µm | |

| run | attempts | wall time | result |
|---|---|---|---|
| `--explore` | 7 | 29 s | WNS +0.907 ns at tt (global-route parasitics); achievable 3.09 ns, suggested `create_clock -period 3.25` |
| full, in parallel (`parallel_cap: 4`, the file's) | 7 + the single steps | 76 s | signoff passes: DRC 0, LVS match, WNS +1.975 ns at tt, +0.126 ns at ss_max |
| full, one attempt at a time (the file with `parallel_cap: 1`) | the same | 105 s | identical: the same selections and numbers at every step |

The two full runs were measured on 2026-10-23 one after the other on an
otherwise idle machine. The design file's `config:` wins over `SIPATH_*`
variables, so `SIPATH_PARALLEL_CAP=1` does not make this file run one attempt
at a time: change the file's `parallel_cap`.

What this shows:
- **Parallelism changes the wall time, not the result.** Both full runs select
  the same attempts with the same metrics: the flow is deterministic, and
  attempts running at once share the run's OpenROAD threads (each gets
  `threads` / the attempts alive at once; a step's `threads` parameter
  overrides it). On a design this small the gain is 28% of the wall time; it
  grows with the attempts' length, e.g. mcu8's macro sweep.
- **Explore mode is a first look, judged at the typical corner.** There it
  picks the area recipe set (it meets 4 ns at tt); the full flow, judging at
  the slow corner, picks the delay set. In explore mode a routing score that
  needs the detailed router's DRC count (`drc_then_slack`) becomes
  `setup_wns`.
- **Every attempt stays.** `graph.json` holds each attempt's parameters,
  metrics, score and status (`selected` or `rejected`); `report.html` shows
  them; over MCP, `list_attempts` and `get_outputs` read them. To try another
  path, re-run the step with that variant alone (or a different `score`): a run
  continues only from a selected attempt.
- **An interrupted sweep resumes.** `--resume` keeps the attempts that
  finished (a sweep of three that stopped after two runs only the third) and
  re-runs nothing that is recorded.

## 16. Heatmaps and adaptive rounds: hotspots into the next placement

`place`, `cts`, `route_digital` and `extract` collect OpenROAD's heatmaps
after each checkpoint is saved ([heatmaps](flow.md#heatmaps)). `adapt` turns
the placement's hotspots into the next attempts:

```yaml
core_utilization: 0.65
flow:
- step: synth
- step: floorplan
- step: physical
- step: place
  variants: [{density: 0.8}]
  adapt: {rounds: 2}          # score: hotspots_then_wns unless one is given
  parallel: 2
- step: cts
- step: route_analog
- step: route_digital
- step: route_repair
  variants: [{drv_sizing: true}]
- step: fill
- step: extract
- step: signoff
```

On gcd8 (measured 2026-10-21, the amd64 ORFS image under Rosetta):

| attempt | from | parameters | hot share (placement) | setup WNS |
|---|---|---|---|---|
| place.0 | | density 0.8 | 20% | 4.614 ns |
| place.1 (selected) | place.0 | + blockages at 70% over 3 hotspots | 8% | 4.572 ns |
| place.2 | place.1 | + 2 more blockages | 16% | 4.592 ns |

The rounds stopped after the second ("no proposal scored better than the
selection"); a lower density was not proposed because the cells already fill
75% of the rows. The run signs off (DRC 0, LVS match) with `drv_sizing`, which
fixes one net the spread placement leaves 0.03 ns over the slew limit; slack
at the slow corner is 3.81 ns against 4.21 ns without the rounds. This design
has no routing congestion to relieve, so here the rounds cost slack for
nothing measurable downstream.

Look at the maps and the rounds afterwards:

```bash
python3 -m sipath report runs/dense
```

```text
query_heatmap {"run_id": R, "attempt": "place.0", "map": "placement"}     (peak, hotspots, bins)
adapt_step    {"run_id": R, "step": "place", "rounds": 1, "options": {"max_density": 60}}
```

## 17. Route-aware search: an OpenFrame wrapper and a reusable macro

**Before running OpenFrame:** precheck and chip integration need Magic and
cf-precheck, which the default SiPath tools image carries (a platform without
a qualified image uses the separate images in
[PDKs and runtimes](pdks-and-runtimes.md)). `--plan` does not check image
availability; run `python3 -m sipath doctor` and confirm the images are ready
before starting the physical flow.

The **route-aware search** recipe keeps multiple placements until their
routed parasitics are extracted. It uses the existing bounded-search
mechanism (`keep` / `decide_at`); both examples are ordinary design YAMLs.

```mermaid
flowchart TD
    A[Synthesis, floorplan, physical preparation] --> B[Three placement candidates]
    B --> C[Keep best two plus baseline]
    C --> D[Each branch: CTS, routing, repair, extraction]
    D --> E[Choose highest extracted setup slack]
    E --> F[Signoff on the winner]
    F --> G[OpenFrame: cf-precheck, integrate with seal ring]
    F --> H[Macro: export reusable views]
```

The first placement variant is `{}`: the design's baseline parameters. The
other two use density 0.50 and 0.70. Placement ranks by global-route overflow,
then setup slack and wirelength (`routability_then_wns`); the best two and
the baseline, if otherwise excluded, continue through routing. This is at
most three routed branches. They run sequentially after the placement sweep;
the YAMLs allow at most three placements concurrently within the caller's
thread budget (`SIPATH_THREADS` or the runtime default).
The decision at `extract` uses `setup_wns`, so it measures extracted timing
rather than the placement estimate. Missing slack is ineligible.

The final signoff remains a separate requirement. The extraction score is
not all-corner signoff, and a winner can still fail hold, DRC or another
required check. Such a run fails honestly; it does not automatically try
the second-best branch. A failed branch is recorded with the decision;
cancellation or budget exhaustion stops the whole run for resume.

**Example 1: OpenFrame.**
[`openframe_gcd8_route_search.yaml`](../sipath/examples/openframe_gcd8_route_search.yaml)
reuses the existing 4-bit GCD wrapper RTL, 20 ns SDC, east-edge placement
strip, reset pin channel and power grid. The [template DEF](../sipath/harnesses/sources/openframe/openframe_project_wrapper.def)
lists 917 pin entries for 887 distinct terminals. Four shapes repeat.
The harness check compares the 913 unique shapes with the [routed wrapper](gallery.md#openframe).
The design keeps `port_buffers: false`, reset-aware equivalence and
`timing_driven: false`. Its baseline density is 0.40. The search changes only placement density.
As in the original wrapper example, metal fill is omitted; density remains
a required check. A layout needing fill must add it before extraction and
be revalidated.

The tail follows the existing OpenFrame live-test policy: wrapper signoff
checks DRC, density, antennas, setup/hold, design rules, annotation,
unconstrained endpoints and template conformance. KLayout LVS is omitted
because of its runtime on this large wrapper; **mandatory cf-precheck
provides Netgen LVS** before `integrate` adds the seal ring. Missing Magic
or precheck images are errors, not skipped checks. Build/configure those
images as in [recipe 8](#8-an-openframe-chip-prechecked-with-its-seal-ring).
The aggregate verdict still reports `omitted` for the absent signoff LVS
check even when `precheck:lvs` passes; the two engines are recorded
separately. Inspect the precheck results as well as the summary. Integration
checks the assembled chip and seal ring; full-chip DRC is not enabled by
this recipe (the frame's IO cells have their own waivers).

To check the final stream, set `variants: [{seal_ring: true, drc: true}]`
on `integrate`. A marker fails verification even if assembly geometry and
wrapper signoff passed. Use `drc_required: false` with `drc: true` only for
an informational run. The `chip_drc` result retains the raw count and all
split reports. With DRC disabled the check is listed as skipped.

```bash
python3 -m sipath run sipath/examples/openframe_gcd8_route_search.yaml runs/openframe-search --plan
python3 -m sipath run sipath/examples/openframe_gcd8_route_search.yaml runs/openframe-search
python3 -m sipath run sipath/examples/openframe_gcd8_route_search.yaml runs/openframe-search --resume
python3 -m sipath report runs/openframe-search
```

**Example 2: standalone GCD8 macro.**
[`gcd8_macro_route_search.yaml`](../sipath/examples/gcd8_macro_route_search.yaml)
reuses the existing unsigned 8-bit GCD RTL and SDC. `start` samples the two
operands while idle; `done` marks the result after the subtraction/swap loop
finishes. Latency depends on the operands. The active-low asynchronous reset
can abort an operation. Start pulses during computation are not queued;
wait for completion before starting the next transaction.

The macro uses utilization 0.35, a 6 µm margin, and embedded-macro routing
limits. Its 10 ns clock and 1 ns I/O delays match `gcd8.yaml`; they are not a
maximum-frequency claim. Every branch includes metal fill
before extraction. After full configured signoff, `views` writes LEF, GDS,
timing Liberty, SPEF, netlists and `macro.yaml` for reuse by a parent design.
Find the export directory through the final `views` attempt's outputs in
`graph.json`; do not assume an attempt index after resume.

```bash
python3 -m sipath run sipath/examples/gcd8_macro_route_search.yaml runs/gcd8-macro-search --plan
python3 -m sipath run sipath/examples/gcd8_macro_route_search.yaml runs/gcd8-macro-search
python3 -m sipath run sipath/examples/gcd8_macro_route_search.yaml runs/gcd8-macro-search --resume
python3 -m sipath report runs/gcd8-macro-search
```

**Reading the experiment.** In `graph.json`, `decisions` names the winning
extraction attempt and records each candidate's score and handled failures.
Follow each candidate's `parent` chain to its placement parameters; compare
the baseline with the winner using extracted setup/hold slack, routing DRC,
wirelength, area and branch runtime where those metrics are recorded. Keep
the winner's all-corner signoff and final execution/verification verdict
alongside those numbers. A retained baseline can win, and two densities can
produce the same layout. Neither an improvement nor a signoff pass is
assumed. To measure search overhead, run a copy with only the `{}` placement
variant and remove `keep`, `decide_at` and `decide_score`; keep all other
inputs, parameters and final checks identical.

**Reading one run.** On 2026-12-19, the GCD8 macro example at
[`0dc60ec`](https://github.com/shalan/sipath/commit/0dc60ecb7c6a85e7bdca5987e8278870c8fca1bc)
used the pinned ARM64 SiPath tools image and three threads. Extracted setup
slack was +3.854 ns for the baseline, +4.069 ns at density 0.50 and
+4.337 ns at density 0.70. The 0.70 branch won, passed the configured
signoff checks and exported views. These are the selection scores from
extraction. The signoff step evaluates the winner separately.

**Validation history.** Functional simulation and plan tests accompany these
examples. Both live classes passed locally on 2026-10-24 with the then-locked
AMD64 ORFS image, including budget/resume and completed-run reuse checks. The macro
passed configured signoff and exported its views; it passed again on
2026-10-26 with a caller-provided two-thread budget. OpenFrame passed required
wrapper signoff, cf-precheck (including Netgen LVS and OEB), and chip/seal-ring
geometry checks; its aggregate verification remains `omitted` as described
above. This is a local validation result, not a PPA regression guarantee or
full-chip DRC claim. `LiveRouteSearchMacro` and `LiveRouteSearchOpenFrame`
run the complete YAMLs with real tools. The macro runs in the nightly blocks
job; the OpenFrame search runs only on dispatch within the existing OpenFrame
job. Plan tests run in every unit matrix entry;
Icarus simulations run only in the Python 3.12 entry. Local fast checks:

```bash
python3 -m unittest -v sipath.tests.test_unit.RouteSearchPlans
python3 -m unittest -v sipath.tests.test_route_search.RouteSearchRtl  # requires Icarus
python3 -m sipath.tests.run_live -j 1 LiveRouteSearchMacro --keep runs/live-search
python3 -m sipath.tests.run_live -j 1 LiveRouteSearchOpenFrame --keep runs/live-search
```
