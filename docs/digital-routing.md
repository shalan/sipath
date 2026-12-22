# Digital routing controls

Clock and signal ranges can differ. The clock ceiling defaults to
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
configured global routing options.

Only `*` is a wildcard. `a[3]` is one literal net. `x[*]` matches internal
bus bits even if OpenDB stores them as `x\[3\]`. The recorded assignments
keep the database spelling. Selectors exclude special, power, ground and analog
nets. Avoid clock targets managed by CTS. SiPath rejects missing, ambiguous or
overlapping matches and attempts to replace an existing rule. The names
`ANALOG`, `ANALOG_SH`, `ASUPPLY` and `CTS_NDR_<number>` are reserved.
Use technology LEF `VIA` names in `vias`. The
digital route outputs the expanded `digital_rule_targets` and `digital_guide`.
Repair verifies the original net assignments. Starting from a routed `layout`
alone lacks that record. Run `route_digital` before repair when requesting
digital rules. New buffer branches have their
own names and do not automatically inherit the rule. Review the final DEF
and spacing checks after repair.
