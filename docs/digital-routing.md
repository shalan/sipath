
# Digital routing controls

The clock limits are independent of the signal limits within the PDK and the
design's routing ceiling. The example sets both to the same range for an
embedded SKY130A block. Omitting the clock keys keeps the PDK policy.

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
detailed routing checks.

Only `*` is a wildcard. `a[3]` is one literal net. Selectors match eligible
database nets, excluding special, power, ground and analog nets. Missing or
overlapping matches and replacing an existing rule fail the attempt. The
digital route outputs the expanded `digital_rule_targets` and `digital_guide`.
Repair verifies the original net assignments. New buffer branches have their
own names and do not automatically inherit the rule. Review the final DEF
and spacing checks after repair.
