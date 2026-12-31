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
An empty or omitted `pin_layers` leaves `-pins` unset. In either case pdngen
creates no new grid pins. Set `extend_to` to `core`, `boundary` or `core_ring`. The last
requires enabled rings. Paired `ring_widths`, `ring_spacings` and `ring_offsets`
replace their scalar counterparts in layer order. For example, `ring_layers: [met3, met4]`
with `ring_offsets: [2, 3.5]` on SKY130A gives 2 µm above and below the core
and 3.5 µm at left and right. SiPath uses the loaded routing direction to
convert to OpenROAD's axis order. Use `macro_halo: [x, y]` for boundary grids.
Distances are in microns.

Only automatic PDK straps are eligible for pitch scaling. Inspect `pdn_grid`,
`pdn_straps_scaled` and `pdn_straps_aligned` in the physical attempt, then check
the final DEF for actual metal and vias. Obstructions here last only during PDN
generation. `skip_trim` and `allow_out_of_die` are opt-in. Every grid layer
must reach the cell supply layer. With `enable_rails: false`, provide alternate
metal there and explicit connections. A met4–met5 pair alone cannot feed met1
cells.

Extraction fails when a supply net is not connected, and its message names the
net. `extract.require_grid_connected: false` only records the result
(`grid_connected`, `outputs.power_grid`), for example to study an unfinished
grid. It has no effect when rails are disabled, obstructions are present,
`skip_trim` is true or a power domain has a region: these always need the check.

SiPath adds a connection between the two ring layers if the grid does
not already specify that pair. Inspect `pdn_grid.connects` for the full list
sent to OpenROAD. A ring still needs a path to the cell supply layer.

For an embedded macro (`is_core: false`), both ring layers must be at or
below the PDK's `max_layer_macro`, including when the PDK supplies the pair.
For example, the default SKY130A ring uses met5, which the parent needs.
Specify `pdn.ring_layers: [met3, met4]` with a path to met1. On IHP use
`[Metal3, Metal4]` with a path to Metal1. SiPath rejects an out-of-range
ring before generating metal or exporting blockages in the macro abstract.

On `ihp-sg13g2-orfs`, a core with the default `[TopMetal1, TopMetal2]`
ring uses 2.0 µm ring spacing and 2.2 µm vertical Metal4 straps. The
`pdn.ring_grid` section of the PDK supplies a connection from Metal4 to
the horizontal TopMetal2 sides. The wider straps fit the via stack.
Ring-free designs keep their 1.8 µm straps. Explicit strap and connection
lists replace their respective defaults. For custom grids inspect pdngen
warnings and check both supplies with `check_power_grid`. A path between
layer names alone cannot confirm that the vias fit.

When the technology LEF is available locally, validation checks minimum widths
and basic spacing, including the gap to the next stripe pair. Width-dependent,
end-of-line and other detailed geometry rules still require signoff DRC.
A warning identifies unavailable local LEF geometry and skipped minimum checks.

By default SiPath generates a single CORE domain. Rename its two distinct nets
with `supply_names` and map macro supplies with their pin patterns. Do not
collapse several supplies into the primary pair. Declare them as
[power domains](power-domains.md) instead: a domain with a region gets rails
and straps of its own, with the widths, layers and pitch given here.
