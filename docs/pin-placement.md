# Pin placement and template checks

For a soft macro with generated pins, give literal port names in placement order.
Intervals and distances use microns. With `in_tracks: true` the minimum distance
is a positive integer count of tracks. A bus bit is one name, including brackets.
An empty optional YAML value, such as `exclude:` above a commented-out list,
uses the same default as an omitted field. An enabled `require_all_ports`
still needs groups, and each group needs both `pins` and `region`.
The Python `Design` constructor and `check_pin_placement` use the same
field checks as design files. In Python, `groups`, each group's `pins`
and `exclude` accept lists or tuples in the supplied order. Each group
must be a mapping. Use arrays in JSON and sequences in YAML.
Malformed entries raise `ValueError` with the field path, such as
`pin_placement.groups[0].pins`.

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
order. Ordered groups run left to right on top and bottom, and bottom to top on
left and right. The pinned annealing placer can reverse a group on the top
edge. Use `annealing: true` only without groups. Check intervals against
the die and exclusions. Exclusions on one edge may touch but cannot
overlap. When the PDK provides a track pitch, the planner uses at least
one pitch of separation, including when `min_distance` is omitted. With
`require_all_ports`, groups must cover every signal port. The design's
supply names and PDK supply patterns are excluded from this check, both
in gate-level netlists and after linking. Groups persist in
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

Signoff and views compare exported LEF pin names, directions, use, layers and rectangles in
template DBU, allowing additional generated PDN rectangles on supply pins. Every template supply rectangle must still appear. Signal shapes must match exactly. Missing or changed pins fail
by default. `strict: false` records a failing advisory `pin_interface` check and names the failure in the CLI summary without blocking publication. Invalid geometry
and conflicting supply nets still fail. For automatically placed groups,
`strict: false` reports unknown ports and excludes them from the groups.
Harness templates keep their dedicated checks. Omitting `pin_placement` preserves
the existing flow.
