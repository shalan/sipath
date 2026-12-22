
# Power-grid geometry

A strap's `spacing` is the edge gap in a power/ground pair. It is independent of the
pitch between successive pairs. For a 1.6 µm width and 1.7 µm gap, the centers
are 3.30 µm apart. This single-layer example uses the SKY130A stack.

```yaml
pdn:
  starts_with: POWER
  pin_layers: [met4]
  straps:
    - {layer: met4, width: 1.6, spacing: 1.7, pitch: 153.6, offset: 16.32}
  connects: [[met1, met4]]
  obstructions:
    - {layer: met4, box: [28, 28, 29, 29]}
```

A stripe can override `starts_with`, including on an explicit macro grid.
An empty `pin_layers` suppresses exported PDN pins. Omitting the key keeps the
tool default. Set `extend_to` to `core`, `boundary` or `core_ring`. The last
requires enabled rings. Paired `ring_widths`, `ring_spacings` and `ring_offsets`
replace their scalar counterparts in layer order. Use `macro_halo: [x, y]` for
boundary grids. Distances are in microns.

Only automatic PDK straps are eligible for pitch scaling. Inspect `pdn_grid`,
`pdn_straps_scaled` and `pdn_straps_aligned` in the physical attempt, then check
the final DEF for actual metal and vias. Obstructions here last only during PDN
generation. `skip_trim` and `allow_out_of_die` are opt-in. Disabling rails
requires an explicit connection graph without the followpin layer and a design
with an alternate supply path. Check connectivity at signoff.

SiPath generates a single CORE domain. Rename its two distinct nets with
`supply_names` and map macro supplies with their pin patterns. Independent
voltage domains and bypassing automatic global connections remain outside
this interface. Do not collapse multiple domains into the primary supply pair.
