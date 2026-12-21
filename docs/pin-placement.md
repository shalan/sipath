
# Pin placement and template checks

For a soft macro with generated pins, give literal port names in placement order.
Intervals and distances use microns. With `in_tracks: true` the minimum distance
is a positive integer count of tracks. A bus bit is one name, including brackets.

```yaml
pin_placement:
  groups:
    - region: left:12-60
      pins: ["a[7]", "a[6]", "a[5]", "a[4]", "a[3]", "a[2]", "a[1]", "a[0]"]
  exclude: ["left:0-10"]
  min_distance: 3
  in_tracks: true
  corner_avoidance: 2
  length: [1, 1.2]
  thickness: [1, 1]
  extension: [0, 0]
```

Lengths, extensions and integer thickness multipliers use horizontal, vertical
order. Use `annealing: true` to select the alternate placer. Groups persist in
the OpenROAD checkpoint. The flow sets them once, then applies dimensions
and pitch at both placements. For the example above the left edge runs
bottom to top. Check the DEF in the actual PDK for snapped locations.

## Fixed pin interfaces

With `floorplan_def` use only `pin_placement: {strict: true, copy_power_pins: true}`
or a subset of those controls. The flow checks the linked signal names and supply
nets and validates the template's placed rectangular pin shapes before loading it.
Use N-oriented rectangular ports and a rectangular die. For a signal-only copy,
`copy_power_pins: false` removes supply pin entries from a working copy. The
original DEF stays intact. Use a floorplan template without routed supply nets.

The views step compares exported LEF pin names, use, layers and rectangles in
template DBU, allowing additional generated PDN pins. Missing or changed pins fail
by default. `strict: false` records discrepancies for review. Invalid geometry
and conflicting supply nets still fail. For automatically placed groups,
`strict: false` reports unknown ports and excludes them from the groups.
Harness templates keep their dedicated checks. Omitting `pin_placement` preserves
the existing flow.
