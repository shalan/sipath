# Import a LibreLane Classic block

Start with the original JSON design file or version 3 YAML. A resolved snapshot can supply context for the report.
It does not identify which settings the designer chose.

```sh
sipath import librelane config.json --analyze --resolved runs/bench/resolved.json --report migration.html
sipath import librelane config.json --output design.yaml --strict --report migration.json
```

The importer prints JSON and creates new files only. An HTML report escapes the input.
Source and snapshot JSON accept at most 32 nested objects and arrays,
including the root. Deeper inputs stop before decoding and report generation.
The error identifies the file. Classic preprocesses values even under keys
beginning with `#` or `//`. The importer flags unresolved expressions there
and ignores ordinary annotations. Analysis runs without a PDK, plugin loading
or execution of Tcl. Exit codes are 0 for a
completed analysis or export, 1 for an unresolved strict check or blocked export and 2
for a bad invocation or unreadable file. Review source files before running the exported design.
After export, `sipath run design.yaml --plan` checks prerequisites. It cannot establish physical or timing equivalence.

## Supported starting point

JSON without `meta.version` uses Classic's legacy typing (version 1).
For supported settings, numeric strings such as `"45"` become numbers,
`"true"` and `"0"` can supply booleans, and list settings accept strings
separated by commas, semicolons or whitespace. Version 2 and later require
typed inputs. Use JSON arrays for lists and coordinates. In every version,
`VERILOG_FILES`, `VERILOG_INCLUDE_DIRS`, `EXTRA_LEFS` and `EXTRA_LIBS`
also accept a single `dir::` string such as `"dir::my sources/*.v"`.
Classic expands the path to a list before checking types, preserving spaces.
Classic accepts booleans as numeric 0 or 1 even in version 2. Prefer actual numbers.
These conversions also apply to settings ignored by a later step.
The migration report keeps the original JSON values.

SiPath checks ranges after conversion. Invalid `GPL_CELL_PADDING` suppresses
the relative density estimate only. Valid padding informs that estimate
but still needs review because the importer cannot apply cell padding.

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
The importer targets the SKY130A HD profile. Use the optional
`--pdk sky130A` to select that profile explicitly. Keep all output paths
distinct and choose existing directories. Existing files are preserved.
Resolve all nested `ref::`, `refg::`, `expr::` and `pdk_dir::` values first.
Comments (keys beginning with `#` or `//`) may mention those prefixes in
prose. A comment value that starts with a prefix, even inside a list or
object, still requires resolution because Classic preprocesses it.

Missing `FP_SIZING` means relative sizing. The default utilization is 50%.
Classic ignores `DIE_AREA` in relative mode, so the importer requires review
instead of inferring an absolute die. Use absolute sizing only if intended.
Specify fractional or partial margin multipliers as needed. Each omitted
side defaults to four rows vertically or twelve sites horizontally. Absolute
sizing ignores `FP_ASPECT_RATIO` and `FP_CORE_UTIL` and uses explicit core
bounds in preference to margins. Classic uses measured utilization for an
absolute floorplan. The report gives the formula until a measurement exists.

Classic timing-driven placement defaults to off. The defaults table compares
grid topology, optimization views, the met5 versus met4 signal ceiling and
placement density. For relative sizing the importer uses configured utilization
as an estimate until placement. Classic adds five points per padding site and ten
additional points, capped at 100%. SiPath defaults to 55%. Review the estimate
before choosing an explicit target. A core ring uses the multilayer default
even if `PDN_MULTILAYER` is omitted and requires review on this embedded profile.

### Pin-order files and templates

Classic uses `FP_DEF_TEMPLATE` to relocate pins on a separately sized design.
SiPath's `floorplan_def` also owns the die, core and rows. Template migration
therefore requires manual review and blocks export. Compare the intended die,
core, rows, pin geometry and supply policy. Classic's permissive match mode
allows unmatched names while retaining exact geometry checks.

`IO_PIN_ORDER_CFG` and `FP_PIN_ORDER_CFG` accept each edge header (#N, #E,
#S, #W) once, literal names and escaped numeric bus indices. Repeated headers,
`//` lines, regular expressions and custom slots need manual translation.
The report marks side and order as a partial mapping. Classic spreads pins
along each edge and SiPath keeps ordered groups together. Check spacing in
the final DEF. With an order file, Classic 3.0.16 uses the vertical thickness
multiplier on east/west pins and the horizontal one on north/south pins.
The importer swaps the pair for this case. Standard placement keeps H/V order.
The legacy `random_equidistant` mode selects `matching` and adds a note.
With an order file, Classic skips automatic IO placement.
The report marks its mode, minimum distance, track units, corner avoidance
and exclusion regions as ignored and omits them from the target. These
settings still undergo source type checks.

The destination schema must support the proposed pin and timing controls.
Validation errors block export and leave proposals provisional.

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

## Migrating 3.1 projects

The [setting inventory](classic-3.1.md) separates support in the flow from
automatic translation. A release number and a configuration schema version
have different meanings. A 3.1 project can still use version 1 JSON.

For example, with a matching RTL file and standalone SDC, save this as
`config.yaml` and run `sipath import librelane config.yaml --analyze`.

```yaml
meta: {version: 3}
DESIGN_NAME: gcd8
CLOCK_PORT: clk
CLOCK_PERIOD: 10
VERILOG_FILES: dir::{DESIGN_NAME}.v
PNR_SDC_FILE: dir::constraints.sdc
VERILOG_DEFINES:
  - TOP={DESIGN_NAME}
OPENROAD_THREADS: 4
```

The YAML subset accepts explicit version 3, string keys, lists, mappings
and JSON-style scalar values. Quote strings that look numeric. Resolve
anchors, aliases, tags and merge keys first. Use JSON for older schemas.
Both formats reject duplicate keys and excessive nesting.

Version 3 strings can reference earlier scalar values by simple name.
`{PDK}` comes from the matching process profile. `{DESIGN_DIR}` is the
directory containing the source configuration. For example,
`VERILOG_FILES: ["{DESIGN_DIR}/rtl/{PDK}/top.v"]` names a source file
that the importer rebases relative to the exported design. Use either
`dir::` or `{DESIGN_DIR}` for the project root. Host environment variables
are never used as substitutes.
Numbers keep their source text, so `1.10` stays `1.10`. Classic 3.1.0 expands
each string twice, which turns `{{NAME}}` into the value of `NAME`. Strings that
keep a literal brace therefore require review. The report preserves source values.
Attribute access, indexing, format conversions, unknown references and
references to unresolved file lists require manual review. The importer
limits total expanded text to 4 MiB and each grid to 65,536 placements.

A version 3 Verilog define can name an existing file or a dedicated
data directory in the project. This example defines both.

```yaml
VERILOG_DEFINES: ['ROM="{DESIGN_DIR}/rom/boot.hex"', 'ROOT="{DESIGN_DIR}/rom"']
```

Exporting to the same directory produces the following YAML.

```yaml
rtl_defines:
  ROM: {file: rom/boot.hex, quoted: true}
  ROOT: {directory: rom, quoted: true}
```

Use `ROOT` when the RTL builds a filename, as in
``$readmemh({`ROOT, "/boot.hex"}, mem)``. The importer rebases each path
relative to the output YAML and preserves the original quoting and any
trailing directory slash. An unquoted path sets `quoted: false`. Move the
data files with the design, preserving the relative layout. The
[design loader](design-files.md#rtl-data-files) resolves the paths on the
new machine. Missing paths, the whole project directory, indirect paths,
globs and embedded expressions need review. Ordinary literal defines,
including hand-written absolute paths, keep their original values.

Under a macro's `instances`, a key such as `bank_{X}_{Y}` can have
`array: {offset: [10, 10], step: [60, 80], dimensions: [2, 3]}` and
`orientation: N`. This places two rows and three columns of existing
instances in microns. X/COL varies fastest, Y/ROW selects the row and
SEQ starts at zero. Negative steps preserve that order. With offset
`[130, 90]` and step `[-60, -80]`, the last instance is at `[10, 10]`.
A repeated axis needs a nonzero step. A negative coordinate, a location
outside an explicit die, an array with a separate location or a repeated
name stops export. Check physical extents and halos after import.

`OPENROAD_THREADS` sets each built-in OpenROAD step's attempt budget.
Check the effect on parallel branches and signoff check sharing. The older
`DRT_THREADS` and `ROUTING_CORES` keys use this scope with schema 3 or
a resolved snapshot containing `OPENROAD_THREADS`. Without that evidence
legacy aliases retain the digital routing scope. Supply the resolved
snapshot for older schemas produced by 3.1.

The source defaults for ABC, arithmetic trees and Booth recoding can change
the mapped netlist. Recheck synthesis. Explicit unsupported controls such
as `SYNTH_ABC_NEW` and `DRT_DISABLE_AUTO_TAPER` block strict export.
