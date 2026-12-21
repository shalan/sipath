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
An older target without separate margins or stripe spacing refuses lossy conversion.

## Review before accepting a migration

An exported project starts with SiPath defaults for everything the design file omits.
Review port drivers, load and timing exceptions, enabled stages, optimization corners, clock
routing bounds and required checks. Compare snapped rows and pin shapes, strap spacing and
supply connectivity in DEF. Check setup, hold and electrical counts per corner under the same
policy. Retain every warning even when the original checker treated it as advisory.
