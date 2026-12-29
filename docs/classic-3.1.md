# Classic 3.1 migration inventory

[Filter all 429 entries](classic-3.1.csv) · [Import a project](classic.md)

This is a capability review of the embedded SKY130A HD profile and a
separate test of individual settings. The 3.1.0 release declares 428
variables for Classic. Including metadata gives 429 entries. The previous
inventory covered 410 variables and metadata in 3.0.16.

## What changed

| Classification | Previous | Current | Meaning |
|---|---:|---:|---|
| Native | 47 | 56 | A design, step or PDK field serves the same role. Check defaults. |
| Translate | 73 | 116 | Convert units, names, representations or scope under stated conditions. |
| Alternative | 47 | 47 | The intended outcome has a different implementation. Compare the behavior. |
| Partial | 102 | 83 | Some permitted uses or controls still need manual work. |
| Missing | 100 | 85 | No comparable built-in control was identified. |
| External | 42 | 42 | Metadata, external tooling or settings outside this block flow. |
| Total | 411 | 429 | 406 retained keys, 23 added keys and 5 removed keys. |

The first comparison used SiPath `f396b6e`. This review uses
[`cd23951`](https://github.com/shalan/sipath/tree/cd239511df06f6cc423fbd6ab39ac45d52ee64f2)
plus the accompanying importer changes. The new baseline includes the
timing policy, row, PDN, routing and pin controls implemented since the
earlier review. Of the retained keys, 54 changed classification.
The 23 additions comprise 11 missing, 9 partial, 2 translatable and
1 native control. Row counts change with both the design flow and the
source schema. They do not measure implementation quality.

Every partial or missing row points to a SiPath issue. The priority
column refers to engineering work. A required unsupported setting blocks
an exact migration at any priority. One issue can cover several settings,
and some issues such as installation have no corresponding setting.

### Retired keys

| 3.0.16 | 3.1.0 handling |
|---|---|
| `LIB` | `CELL_LIBS` for standard cells. Keep `PAD_LIBS` separate. |
| `LINTER_VLT` | `LINTER_VLTS` is an ordered list. |
| `DRT_THREADS` | `OPENROAD_THREADS` has wider scope. `ROUTING_CORES` is also a legacy alias. |
| `DRT_ANTENNA_REPAIR_DIODE_ONLY` | Review detailed-route repair policy. No direct new key in the resolved inventory. |
| `DRT_ANTENNA_REPAIR_JUMPER_ONLY` | Review detailed-route repair policy independently of global routing. |

The saved baseline selected `AREA 0` and disabled Booth recoding. The new
resolution selects `DELAY 4`, enables Booth and enables the new arithmetic
tree option. This is a change in effective settings for the test case.
A schema version alone cannot identify the synthesis recipe.

## What the importer accepted

The original project had **16 explicit inputs**. All 16 mapped together
with a matching 3.1 snapshot. The `probe` field answers a different
question. It adds one resolved value to the source project, replacing
a corresponding alias if present, and checks the whole proposal.

| Probe | Entries | Interpretation |
|---|---:|---|
| Mapped | 51 | This particular value mapped and the resulting proposal passed validation. |
| Review | 254 | The source needs review, a companion setting, a profile change or a manual conversion. |
| Unset | 124 | The resolved value was null. No non-null test case was inferred. |

PDK settings and metadata are included. Many should stay in the profile.
A failed probe does not prove a capability is missing. A successful probe
only covers the given value. For example, a reference to an existing SDC
can map while a computed Tcl constraint needs manual review. The example
column abbreviates long values and replaces machine-specific roots.

## Reproduce the inventory

Use a separate Python 3.12 environment and the locked SKY130A release
`8afc8346a57fe1ab7934ba5a6056ea8b43078e71`. From the checkout run

```sh
python -m pip install -e . librelane==3.1.0
python bench/classic_inventory.py
```

The [checker](../bench/classic_inventory.py) calls
[Classic.get_all_config_variables](https://github.com/librelane/librelane/blob/0bd32f686e5b46dbf5b80d3be45d05bbf2d0a4f4/librelane/flows/flow.py#L461),
resolves [GCD8](../bench/workloads/gcd8/workload.yaml) at 10 ns and
35% utilization, checks the key sets and replays the probes. It needs
neither routing nor external plugins. Capability judgments and issue
associations require human review. See the
[release changes](https://github.com/librelane/librelane/blob/3.1.0/Changelog.md)
and [configuration preprocessing](https://github.com/librelane/librelane/blob/3.1.0/librelane/config/preprocessor.py)
for the source behavior.
