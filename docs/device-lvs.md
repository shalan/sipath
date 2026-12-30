# Full-device reference qualification

## Incomplete schematic hierarchy

The full-device driver walks the selected top and resolves reachable
subcircuits before it starts KLayout. A missing or empty view, a port
count mismatch, a conflicting library definition or a recursive reference
produces `status: incomplete_reference` with the instance path. The
standalone command returns 3. A required signoff check cannot pass with
an incomplete reference. The PDK explicitly names device-free physical
masters that can have empty definitions.

For the ChipFoundry ADC, supply the real `decoder3to8` circuit and any
dependencies, for example with `--lib decoder.spice`. The driver can read
additional library files with repeated `--lib`. A replacement for an empty
declaration must keep its pin order. Use expanded SPICE subcircuits with
`X` instance calls. Expand simulator-specific includes and conditionals
beforehand. The public tests use a reduced hierarchy. An intact vendor
schematic is still required to qualify the ADC.

## IHP SG13G2 device SPICE

The SG13G2 standard-cell SPICE library uses X calls for transistors and
antenna diodes. Both the standalone command and the full-device signoff
step use the PDK's `signoff.lvs_full_x_devices` map to convert these calls
to native MOS (`M`, four terminals) or diode (`D`, two terminals) cards
for KLayout. The conversion preserves pin order, models and parameters.
The report counts converted calls in `x_devices`.

The map matches complete model names, ignoring case. An explicit
`.subckt` in the reference or a `--lib` file takes precedence. Unknown
models and incorrect terminal counts still fail reference checks.
Existing CDL device cards need no conversion.

Only `sg13g2_fill_1` and `sg13g2_fill_2` may have empty definitions on
this platform. They still require matching port counts and a definition
in the schematic or a supplied library. Decoupling cells contain
transistors and undergo device comparison.

With the locked IHP PDK and live tools available, run
`python3 -m unittest sipath.tests.test_live.LiveIhpDeviceSpice` to compare
the inverter and antenna cell against their layouts and check that a
changed transistor width and a rewired diode both cause mismatches.
`LiveIhpSignoff` also checks the routed GCD8 layout against the SPICE
views of the cells used in the design.

To repeat the comparison from a GCD8 signoff directory, point `PDK_ROOT`
at the directory containing `ihp-sg13g2` and run

```sh
python3 -m sipath lvs gcd8.gds gcd8 gcd8.top.cdl --pdk ihp-sg13g2 \
  --lib "$PDK_ROOT/ihp-sg13g2/libs.ref/sg13g2_stdcell/spice/sg13g2_stdcell.spice" \
  --out runs/gcd8-device-lvs
```

## DP8

Run the public design with `lvs_full` as its last step in place of
`signoff`. It runs the standard-cell comparison and the full-device deck.
The following command isolates four of the masters from the installed PDK.

```sh
python3 -m bench.dp8_device_lvs runs/dp8-device-controls
```

Use a new output directory. The command writes separate GDS, schematic,
extracted netlist, log and comparison database files. It returns nonzero
until all intact references match and all changed widths are rejected.

The SKY130A cell SPICE expresses transistor lengths and widths in microns
with engineering multipliers. For example, `150000u` represents 0.15 µm.
The full-device deck needs an SI dimension (`0.15u`). The driver now writes
the explicit suffix for this deck, enables its PDK subcircuit conversion
and simplifies the schematic alongside the layout. The production
standard-cell deck keeps its existing units. For an already SI-scaled
schematic, use `sipath lvs ... --si-input`. All supplied SPICE views in
one invocation must use the same convention.

Measured with SKY130A `8afc8346a57fe1ab7934ba5a6056ea8b43078e71` and
SiPath tools 26q4.2 on ARM64, the DP8 full-device comparison went from
247 reported errors to one blocked comparison naming two master types.
An error count measures deck diagnostics, not the number of physical faults.

| Isolated master | Intact | Deliberately changed MOS width |
|---|---|---|
| `buf_2` | Match | Mismatch |
| `and2_1` | Match | Mismatch |
| `conb_1` | Mismatch | No MOS control |
| `diode_2` | Mismatch | No MOS control |

The remaining tie resistor and antenna diode references have no paired
circuits in this extraction. DP8 full-device LVS still fails. An independent
Magic/Netgen comparison of the same routed design reported a top-level pin
mismatch on its analog feed-throughs. Neither engine substitutes for the
other. No blanket cell exclusion or device suppression is applied to obtain
a passing result.
