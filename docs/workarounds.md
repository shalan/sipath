# Workarounds for this OpenROAD build

Part of the [SiPath documentation](README.md).

For setup errors, failed checks or an interrupted run, start with
[troubleshooting](troubleshooting.md). If OpenROAD stopped during repair,
see [how to capture a replay](troubleshooting.md#capture-a-failure-during-global-route-repair).

## Known tool behavior

- `place_pins -random` is a no-op: automatic pins are placed provisionally at
  floorplan without it, and again after global placement.
- `write_timing_model -scene <c>`, with several corners defined, takes
  clock-to-output and input-to-output delays from every corner, not from
  `<c>` alone. It also writes the first library's process, voltage and
  temperature in every model's header. The ff model came out about equal to ss
  (#54, found on 26Q3; OpenSTA fixed it upstream later. The workaround stays:
it is correct on every build). The `views` step
  writes each corner's model in a fresh session with that corner alone, sets
  the header from the corner's Liberty, and fails when a faster corner is
  slower than a slower one on any arc (`check_corner_order`).
- After `pin_access`, a `repair_antennas` following a second detailed route
  segfaults (`grt::GlobalRouter::findNets`): `pin_access` is off by default.
- A second `global_route` in one process fails or inherits stale state
  (GRT-0229, an "infinite usage" gcell): repair between global routes uses
  `-start_incremental`/`-end_incremental`, and post-route repair is its own
  step (a fresh process). Patch routes time out after 30 min.
- `clock_tree_synthesis -clk_nets` splits its value on spaces: names are
  passed space-joined, not list-quoted.
- TritonCTS segfaults in latency balancing when a clock net drives a
  combinational cell that sits in a timing loop (clkmix: the ring mux's A1);
  an AND clock gate alone does not. Such pins are kept out of the tree and
  reconnected after it (`lift_clock_gates`). 26Q3-1867 and 26Q4-2853 crash
  the same way. Reported as The-OpenROAD-Project/OpenROAD#12631 and fixed
  upstream by The-OpenROAD-Project/OpenROAD#12867 (24 December 2026), which
  the locked 26Q4-2853 predates. A `dont_touch` cell needs the lift with or
  without the crash: 26Q4-2853 refuses a clock net that drives one (CTS-0137).
  The lift stays on by default after the move to a fixed OpenROAD. On a trial
  build with the fix, clkmix with its ring mux not `dont_touch` passed signoff
  without the lift. With it, the clock tree was better balanced (0.01 ns
  against 0.34 ns between launch and capture on the worst setup path) and
  power was lower (0.267 against 0.300 mW) (#45).
- CTS also runs without dummy loads when a pin is lifted, or when a clock is
  defined on a pin inside a timing loop (`cts_dummy_loads_off`). This is a
  precaution with no known crash behind it. It was added in December 2026 for
  a second crash, which was a test mistake: the loop pin had stayed on the
  clock net. With the pin really off, clkmix completes with a dummy load on
  26Q3-1867 and 26Q4-2853.
- `configure_cts_characterization` takes SI units (s, F) and ignores
  `-max_slew` or `-max_cap` given alone: both come from the Liberty unless
  both are set (`max_slew` and `max_cap` go as a pair).
- With several corner libraries loaded, CTS cannot resolve its dummy-load
  cells (CTS-0118): multi-corner runs pass `-dont_use_dummy_load`. Liberty
  cells without a LEF master are set dont_use.
- The detailed router can end a segment with extension 0 at a same-layer
  corner (a diagonal pinch under the minimum width); signoff squares such
  corners (`corners_squared`).
- The detailed router (26Q4) can end a path on a pin's access point with a
  jog a few nm long and extension 0, perpendicular to the segment before.
  OpenROAD counts that segment's half-width extension as covering the corner,
  but KLayout draws the path as one mitred polyline and leaves a slot a few nm
  high beside the pin (m1.1 and m1.2 at signoff on the OpenFrame UART). Signoff
  drops such a jog when the segment before covers it, so the path ends square
  at the corner (`end_jogs_dropped`); OpenROAD's metal is unchanged.
- The global router places pins outside the die off its grid (harness pins
  are clipped for routing); the detailed router takes one pin per signal port
  (duplicate template pins keep one copy).
- `dbSBox_create` silently returns NULL for a box whose width and length are
  both odd (DBU): boxes are made even, and every create is checked.
- DPL's blocked-layer check flags a macro an analog wire lands on;
  `check_placement` tolerates exactly that.
- `make_fake_io_site` segfaults when a site already exists: sites are created
  once per session.
- Post-route setup repair with buffering segfaults inside `repair_timing`:
  it is sizing only; hold repair (buffers) runs separately.
- `add_pdn_ring -connect_to_pads` silently connects nothing to the sky130
  power-pad tabs, so the power connector does it.
- The detailed router refuses POWER nets (DRT-0305) and SIGNAL nets on POWER
  pins (DRT-0307): analog supplies are routed with their pins retyped SIGNAL
  for that route only.
- DRT re-reads its own L-shaped wires from a checkpoint as non-orthogonal
  (DRT-1010): before an ECO re-route, wires are re-encoded one path per
  segment.
- Timing-driven placement diverges inside a fence after its first timing
  iteration: with fences, `-keep_resize_below_overflow 0`.
- `dbWireDecoder` segfaults from Tcl, so analog routing is read back from a
  DEF written by the same process.
- KLayout 0.30.7 (where it was found; not rechecked on the tools image's
  0.30.13) crashes on `connect_implicit` for the gpiov2 pad: LVS joins
  pin pieces through private per-pin layers; its SPICE reader upcases names,
  so black boxes are blanked under both spellings.
- The sky130 pads need `-rotation_vertical R180 -rotation_horizontal R90`; a
  check fails the attempt if a pad's core-side pin does not face the core.
- The router keeps only the minimum spacing from special wiring, whatever the
  analog net's NDR: hence the analog guard.
- The router writes `( * * 0 )` (a zero-extension point at the via's
  location) right after a via; it draws no metal and must not be squared as a
  corner (that drew a zero-length path cf-precheck rejects).
- In an incremental patch route, the detailed router rips up neighbouring nets
  that have no global-route guides and cannot route them back (four nets lost
  on gcd), and a second global route in the process fails: post-route repair
  ends that attempt with `RetryWith` and a fresh attempt routes fully.
- On a routed design `repair_timing` re-estimates the nets it changes with the
  incremental global router, whatever the parasitics source
  (`::est::set_parasitics_src placement` or `detailed_routing`, or the
  database guides cleared); when a resized cell's pin leaves its net's
  guides, that router fails (aes with the typical-corner netlist: GRT-0304,
  then GRT-0229 with usage 65534). `route_repair` ends that attempt with
  `RetryWith` and a fresh attempt runs without post-route timing repair
  (`rounds: 0`); its outputs say why (`skipped_because`, the attempt's
  `retry_reason`) and signoff judges the timing.

- `check_placement` miscounts rows when some height of the core has no row at
  all and the design has a region with cells. Legal cells above that height are
  reported outside their region (DPL-0008, DPL-0033), or the command stops
  with "vector". The legalizer itself places them correctly. A region with
  rows of its own keeps six row heights free around it, so one that spans the
  core leaves such a gap. The floorplan refuses it and says how much room to
  leave (`check_row_levels`, [power domains](power-domains.md#limits)). Seen
  on 26Q4-2853.
- On a net with a non-default rule, OpenRCX can extract the wire after a via
  with the width of the layer before it. The flow does not work around this:
  on the clock nets of the routed GCD8 and MCU8, which have such a rule, the
  total capacitance changes by at most 1.3%. Seen on 26Q4-2853; fixed by
  [OpenROAD#12941](https://github.com/The-OpenROAD-Project/OpenROAD/pull/12941),
  merged on 2026-12-29. Evidence: [the OpenRCX probe](openframe-rcx-probe.md).

### Dangling signal nets during global-route repair

The digital routing selection includes single-terminal signal nets. They do
not need routed wires, but OpenROAD's `repair_design` still visits their
drivers. Excluding them from `grt::add_net_to_route` leaves no corresponding
router entry; the pinned LibreLane OpenROAD build can then segfault in
`GlobalRouter::getPinGridPositions` during global-route-based buffering.
Supply, special and analog nets remain excluded. `LiveDanglingNets` adds a
public dangling buffer output to dp8 and exercises global routing followed
by electrical/timing repair and incremental rerouting.

## OpenROAD 26Q4

The SiPath tools image ([PDKs and runtimes](pdks-and-runtimes.md#the-sipath-tools-image))
carries 26Q4-2853, the default on both platforms; the locked ORFS image
(`install-tools` and the fallback runtime) carries 26Q3-1867. The flow
runs on both: each difference below is handled by asking the build, not by its
version.
- **Scenes replace corners in OpenSTA.** 26Q4 has no `define_corners` or
  `read_liberty -corner`; a corner is `define_scene <name> -liberty <files>`
  after the files are read, and `read_spef`, `report_checks`, `sta::worst_slack`
  take `-scene`. `::flow_load_corners`, `::flow_read_spef` and
  `::flow_corner_args` (`tcl.HELPERS`) select the appropriate form. Implementation
  and signoff slack queries use the same selector. Single-corner sessions omit it.
- **`dbNet setWireOrdered` is gone**: wire order is no longer tracked.
  `::flow_wire_unordered` calls it only where it exists.
- **One IR-drop solution at a time.** Analyzing a second supply net clears the
  first one's solution, and the IR-drop heatmap then has no data (WEB-0099
  "not populated"). The power checks analyze the core power net, the one the
  heatmap shows, last.
- **Obstructions count as shorts in the power-grid check** (PSM-0043, then
  PSM-0069 "check connectivity failed"): the VSS shields under the analog guard
  obstructions failed it. The guard and keep-away obstructions are marked
  `EXCEPTPGNET`, which the check skips and the routers do not read, so they
  still block every routed net.
- **`set_macro_halo` became odb's `set_halo -instance <name> -halo {x y}`**
  (the same halo on each side); the `mpl` method uses whichever exists.

Building the image for aarch64 needed (all in `docker/sipath/Dockerfile`):
- `-fsigned-char`: the LEF/DEF readers compare a `char` with EOF, and `char`
  is unsigned on aarch64 (x86's signed default on both).
- `<stdlib.h>` for Qt 6.9.1's `qsimd.cpp`, which calls `getenv` on aarch64
  without it.
- `--allow-shlib-undefined` at the link: Qt links the system X11, xcb and
  xkbcommon libraries there (its link stubs are x86_64 only), which need newer
  glibc symbols than the hermetic toolchain's sysroot; they resolve at run time
  from the image's glibc.
- Magic and Netgen compiled as gnu17: their K&R declarations are errors under
  GCC 15's default C23.
- cf-precheck in its own virtual environment: it pins the KLayout Python
  module 0.29.12 (built from source, there being no wheel for Python 3.14 on
  aarch64), which would replace ORFS's 0.30.13.
