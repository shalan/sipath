# Digital routing controls

Clock and signal ranges can differ. Both accept explicit floors down to
the first routing layer. IHP defaults to Metal2 to leave Metal1 for rails
and cell access. Lower either floor only if your design can share Metal1. The clock ceiling defaults to
`max_route_layer` and can be raised independently within the routing stack.
The PDK's embedded-macro ceiling applies to both ranges. A core can use higher
layers than the PDK's default signal range. For example, on IHP a core can use
Metal5 for signals and TopMetal1 for clocks. The following SKY130A block uses
the same range for both.

```yaml
min_route_layer: met1
max_route_layer: met4
clock_min_layer: met1
clock_max_layer: met4
routing_obstructions:
  - {layer: met4, box: [40, 40, 43, 43]}
digital_ndrs:
  - name: WIDE
    nets: ["a[*]"]
    width: {met3: 0.4}
    spacing: {met3: 0.4}
global_routing:
  macro_extension: 1
  congestion_iterations: 40
  allow_congestion: false
```

Widths, spacings and box coordinates are microns. Macro extension is in
GCells. Digital routing installs keepouts before pin access and retains them
in the database for detailed routing and repair. Use separate PDN obstructions
for grid generation. Allowing overflow in global routing does not relax the
detailed routing checks. Both full and incremental patch routes reuse the
configured global routing options. Antenna recovery uses the same options.

Only `*` is a wildcard. `a[3]` is one literal net. `x[*]` matches internal
bus bits even if OpenDB stores them as `x\[3\]`. The recorded assignments
keep the database spelling. Selectors exclude special, power, ground and analog
nets. Wildcards skip declared and CTS-managed clocks. An explicit clock
target or a selector with no eligible matches fails validation or assignment. SiPath rejects missing, ambiguous or
overlapping matches and attempts to replace an existing rule. The names
`ANALOG`, `ANALOG_SH`, `ASUPPLY` and `CTS_NDR_<number>` are reserved.
Generated clocks may become visible only after CTS. A literal selector for
one of these clocks fails at `route_digital` and names the rule and clock.

Use `VIA` names from the technology LEF, `extra_lefs` or `macros[].lef` in
`vias`. Keywords are case-insensitive and via names retain their exact spelling.
If any of those LEFs is available only on the runner, validation defers
unknown names to OpenROAD. Before installing rules, SiPath checks each name
with `findVia` against the linked database.

Via choices also affect access to cell pins. In an IHP `ihp_add8` run,
`vias: [Via1_XX, Via2_XX]` caused 11 Metal1 spacing violations at cell pins
on WIDE nets. The 0.29 µm Metal1 pad of `Via1_XX` did not fit. Using
`vias: [Via2_XX]` alone passed in that design, leaving the first via choice
to the router. Check pin access and detailed DRC for your own floorplan.

The digital route outputs the expanded `digital_rule_targets` and `digital_guide`.
Repair verifies the original net assignments. Starting from a routed `layout`
alone lacks that record. Run `route_digital` before repair when requesting
digital rules. OpenROAD can propagate a rule to new buffer branches.
The recorded targets only list the original matches. Inspect the final DEF
for inherited assignments and check spacing after repair.

On wide digital routes, metal fill must clear the actual wire edges. For
example, measuring from a nominal 0.20 µm Metal3 wire leaves 0.10 µm too
little clearance on each side of a 0.40 µm wire. During `fill`, SiPath
temporarily blocks the routed rectangles of widened digital rules, including
branches that inherited the rule. The signoff deck checks the final spacing.
