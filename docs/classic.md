# Import a LibreLane Classic block

Start with the original JSON design file. A resolved snapshot can supply context for the report.
It does not identify which settings the designer chose.

```sh
sipath import librelane config.json --analyze --resolved runs/bench/resolved.json --report migration.html
sipath import librelane config.json --output design.yaml --strict --report migration.json
```

The importer prints JSON and creates new files only. An HTML report escapes the input.
Analysis runs without a PDK, plugin loading or execution of Tcl. Exit codes are 0 for a
completed analysis or export, 1 for an unresolved strict check or blocked export and 2
for a bad invocation or unreadable file. Review source files before running the exported design.
After export, `sipath run design.yaml --plan` checks prerequisites. It cannot establish physical or timing equivalence.

## Supported starting point

Use a SKY130A HD embedded block with a supplied implementation SDC. Numeric clock periods
are in ns. The importer checks the stated ports and period against literal SDC clock definitions
and supports an independent signoff SDC. It does not evaluate computed Tcl, create an assumed
base SDC or load external hooks. Supply standalone inputs before migration.

Paths, `dir::` files and globs are relative to the source configuration. YAML paths are
rebased to the destination. The supported subset includes RTL, include directories, defines,
numeric top parameters, explicit macro placement and DEF orientations, supply renaming,
relative utilization in percent, absolute die coordinates, signal layers, selected step
settings and simple power stripes. The aliases `ROUTING_CORES` and `FP_PDN_MULTILAYER`
are accepted. Unknown settings, duplicate keys and incompatible schema features require review.
All four margin multipliers use the HD row height (2.72 µm) and site width (0.46 µm).
The importer supports only JSON and the SKY130A HD profile. Use the optional
`--pdk sky130A` to select that profile explicitly. Keep all output paths
distinct and choose existing directories. Existing files are preserved.
Resolve all nested `ref::`, `refg::`, `expr::` and `pdk_dir::` values first.

Missing `FP_SIZING` means relative sizing. The default utilization is 50%.
Classic ignores `DIE_AREA` in relative mode, so the importer requires review
instead of inferring an absolute die. Use absolute sizing only if intended.
Default margins are four rows vertically and twelve sites horizontally.
Classic timing-driven placement defaults to off. The separate defaults
table calls out differences in grid topology and optimization views.
On a validation failure individual proposals remain provisional.

A complete `FP_DEF_TEMPLATE` with rows maps to `floorplan_def`.
`FP_TEMPLATE_MATCH_MODE` selects strict or permissive checks and
`FP_TEMPLATE_COPY_POWER_PINS` defaults to false. Do not mix an owned
floorplan with independent sizing. `IO_PIN_ORDER_CFG` and `FP_PIN_ORDER_CFG`
accept edge headers (#N, #E, #S, #W), literal names and escaped numeric bus
indices. Review regular expressions, per-side directives and custom slots
manually. Ordered groups exclude annealing. The destination schema must
support the requested pin and timing controls. The translation is independent
of the installed schema and validation blocks unsupported exports.

## Review before accepting a migration

Read the source, snapshot, default and proposed target values together.
Review port drivers, load and timing exceptions, enabled stages, optimization corners, clock
routing bounds and required checks. Compare snapped rows and pin shapes, strap spacing and
supply connectivity in DEF. Check setup, hold and electrical counts per corner under the same
policy. Retain every warning even when the original checker treated it as advisory.

## Physical and timing controls

With the corresponding SiPath controls installed, explicit Classic resizer
corners select placement and route repair views. CTS has its own selection.
Use full Classic corner names, such as `nom_tt_025C_1v80`. Timing checker
patterns are matched against Classic names and translated to the advisory
comparison. The native signoff verdict stays strict. Use `[""]` to report
a check without selecting any fatal corners for that comparison.

The report places snapshot settings beside proposed views, checker policies,
routing limits, grid and pin geometry. An empty source column means no snapshot
evidence. A resolved null may inherit a value. The table describes requested
settings before tool execution. Measure final shapes, timing and connectivity
on both routed results before accepting a port.

All imports enable `extract.require_grid_connected`. A valid
macro-to-grid connection can still leave islands on the supply network.
A grid that fails connectivity needs its pitch or offset reviewed against
the macro channels. No automatic geometry change is made to pass this check.
The importer accepts rectangular obstructions, supported row and router settings,
paired pin dimensions and explicit track spacing. Advanced pin order files,
arbitrary NDR specifications and independent voltage domains require review.
