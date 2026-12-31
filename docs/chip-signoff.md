# Verifying the assembled chip

A wrapper signoff covers the routed wrapper. The `integrate` step checks
assembly geometry, including a seal ring when requested. An integrated
design without `chip_signoff` now reports the missing release verification
under `omitted`. Exploratory assembly still exits normally. Require
`verification == "passed"` in a release job.

## Add a release check

Keep the normal wrapper checks. At the end of the design file use

```yaml
- step: integrate
  variants: [{seal_ring: true}]
- step: chip_signoff
  variants: [{profile: release/profile.json}]
```

The check must directly follow the selected assembly. When external
tools run separately, first produce the assembly, then add the release
step and use `--resume` in the same run directory. A newly generated
stream requires new evidence if its bytes differ. A check without a
verdict, for example because its report did not exist yet, runs again on
`--resume`. A profile path in a
flow variant is relative to the design file. The API takes an absolute
profile path. All paths inside the bundle are relative to the profile.

The step runs KLayout DRC and density on the final GDS and compares all
polygon layers, including fill, against a separate export of the integrated
database. A byte copy of the final GDS is refused as that export. The
comparison requires a single common top. As with the
existing stream XOR, text labels are outside its scope.

The frame compositor currently produces a GDS. A release also needs an
independently exported database, powered top-level netlist, chip SDC,
parasitics and qualified external checker results. The step **consumes**
those inputs. It cannot reconstruct a timing database or establish the
origin of a supplied report from the GDS. Use trusted exporters. The hashes
detect stale or substituted inputs, but cannot authenticate the producer.

## Profile and report formats

A two-corner example follows. Replace all example names, paths and hashes
with the corresponding files. The expected pad and supply maps come from
the design specification, independently of extraction. Include every
required terminal and the full release corner set.

```json
{
  "top": "caravel_openframe",
  "gds_sha256": "<final stream SHA-256>",
  "database": "chip.odb",
  "export": "chip-from-database.gds",
  "powered_netlist": "chip.powered.v",
  "sdc": "chip.sdc",
  "expected_io": {"clocks": 2, "inputs": 9, "outputs": 4},
  "spef": {"ss": "ss.spef", "ff": "ff.spef"},
  "connections": {
    "pads": {"pad0": "clk", "pad1": "rst"},
    "supplies": {"vddpad": "vdd", "vsspad": "vss"}
  },
  "allowed_blackboxes": [],
  "decks": {
    "antenna": "antenna.deck", "erc": "erc.deck", "lvs": "lvs.deck",
    "timing": "sta-inputs.json", "extraction": "rc-inputs.json"
  },
  "reports": {
    "antenna": "antenna.json", "erc": "erc.json",
    "lvs": "lvs.json", "timing": "timing.json"
  }
}
```

For a platform without applicable ERC, remove both ERC entries and add
`erc_not_applicable` with an explicit rationale. An unavailable required
deck is a missing input. Wrapper OEB is a separate check. A cf-precheck
log containing `ERC check failed (stat=4)` produces a visible wrapper
diagnostic even when the project summary reports an OEB pass.

The trusted adapters write JSON containing these common fields

```json
{
  "check": "antenna",
  "engine": "engine name and version",
  "top": "caravel_openframe",
  "bindings": {
    "gds": "<sha256>", "database": "<sha256>", "export": "<sha256>",
    "powered_netlist": "<sha256>", "sdc": "<sha256>",
    "spef": {"ss": "<sha256>", "ff": "<sha256>"},
    "decks": {
      "antenna": "<sha256>", "erc": "<sha256>", "lvs": "<sha256>",
      "timing": "<sha256>", "extraction": "<sha256>"
    }
  },
  "raw_report": "antenna.rpt",
  "report_sha256": "<sha256>",
  "exit": 0,
  "complete": true,
  "passed": true,
  "count": 0
}
```

Each binding is the lowercase SHA-256 of the actual file bytes at check
time. Record the complete input bundle with each result. A deck manifest
should pin the included files, models, engine options and tool versions.
The adapter must derive the following fields from the raw tool results.

| Check | Required measurements |
|---|---|
| `antenna`, `erc` | Integer `count` of violations. A positive count fails even if `passed` is true. |
| `lvs` | Boolean `match`, extracted `connections` with the same structure as the specification, `blackboxes` and `scope`. Use `full_device` with no exclusions or `boundary` with the exact approved list. Report opens, shorts and property errors as mismatches. |
| `timing` | A `corners` object keyed by every required SPEF corner. Include the complete extraction and timing reports in the evidence package. |

For each corner supply a row like

```json
{"setup_ns": 0.12, "hold_ns": 0.03, "clocks": 2, "inputs": 9, "outputs": 4,
 "expected_nets": 210, "annotated_nets": 210, "unconstrained": 0}
```

Use worst slack in ns, counts of constrained clocks and I/O, the number of
required nets and the number of those nets with annotation. The current
profile covers synchronous chips with both inputs and outputs. Negative
slack, missing coverage or unconstrained endpoints fail the check.

## Waivers and evidence

Only DRC and density markers may be waived. Add a `waivers` object to
the profile with a list per check. For example

```json
{"drc": [{"id": "io-17", "reviewer": "reviewer identity", "reason": "approved IO rule exception",
          "expires": "2027-01-31", "limit": 1, "rule": "rule-name", "cell": "pad",
          "values": ["box: (0,0;1,1)"], "gds_sha256": "<sha256>", "deck_sha256": "<sha256>"}]}
```

Use the exact cell, rule and ordered shape values from the KLayout
marker. No wildcard or global allowance is applied. The count is an upper
bound, with excess markers still failing. Expiry is inclusive in UTC.
Overlapping or stale approvals invalidate the check. Both graph review
and resume check expiry.

Inspect `chip_signoff.json` in the selected attempt for per-check outcomes,
the assembly ID, digests, raw and outstanding counts and the marker-to-waiver
trace. The attempt graph retains the manifest and input files as evidence.
Missing or inconsistent evidence results in an inconclusive or failed run.
The wrapper, assembly and release checks remain individually visible.

## Check the OpenFrame GCD8 digital boundary

The [sealed GCD8 recipe](../sipath/examples/openframe_gcd8_sealed.yaml)
requests assembly views, a seal ring and chip DRC. From a source checkout,
run it with the pinned SKY130A release and select a new evidence directory.

```sh
python3 -m sipath run sipath/examples/openframe_gcd8_sealed.yaml runs/sealed
python3 -m bench.openframe_boundary runs/sealed/integrate/0/chip_assembly.json runs/boundary
```

The benchmark reads the checked assembly before and after extraction.
It checks the named connections in the pinned structural frame Verilog,
the powered wrapper ports and the manifest pad map. Separately, KLayout
traces metal and cuts on the assembled stream, using pin text only as
probe locations. It checks both sides of each GPIO pad (IN, OUT and OE_N
for all 44 pads) and each of the four user digital supply clamps. It
checks all three wrapper boundary contacts per user rail. Pad and core
terminals remain separate across each black box. None of these nets may
touch another wrapper pin, such as a pad control or another supply.

The command requires a match and six fault detections. It cuts a signal
and a rail, bridges power to ground, two domains together and a signal to a
pad control, and exchanges two pad labels in memory. The geometry controls use this frame revision's
coordinates. Inspect `boundary.json` for identities, exclusions and differences,
`clusters.json` for raw probe results and `extract.log` for tool errors.

This is a boundary diagnostic specific to the pinned design. Cell interiors,
pad configuration, reset, analog paths and other supplies remain outside
its scope. It cannot supply a release LVS verdict to `chip_signoff`.
