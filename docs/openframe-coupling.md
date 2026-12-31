# OpenFrame GCD8 with quiet neighboring conductors

Use this diagnostic to measure the effect of nearby frame metal on the 15
active paths between the wrapper and its GPIO cells. The clock uses GPIO 0.
The comparison keeps the powered top, cell libraries, propagated clock,
I/O budget, wrapper parasitics and pin modes fixed.

## Run on a sealed assembly

Use the pinned tools and SKY130A files described in
[the isolated timing experiment](hierarchical-timing.md). Preserve the
assembly run directory and graph. Choose a new output directory each time.

```sh
python3 -m bench.openframe_coupling runs/sealed/integrate/0/chip_assembly.json runs/quiet
python3 -m bench.openframe_coupling runs/sealed/integrate/0/chip_assembly.json runs/replay --reuse runs/quiet
```

Look for `diagnostic_status` equal to `complete` and empty `errors` and
`violations` in `summary.json`. The expected exit is 3 because full-chip
timing is still inconclusive. An incomplete measurement also returns 3.
An observed timing violation returns 1. Inspect per-corner results even
when another corner fails. No outcome qualifies a release.

## Measurement

1. Run the isolated reference and six physical fault checks. KLayout
   also clips Metal1 through Metal5 around each active path. Each window
   extends the bounding box of its two contacts by 6, 12 or 20 µm on all
   sides. Use the frame and chip wiring, including metal in interface
   pins. Remove the entire active cluster before decomposing the remaining
   polygons into nonoverlapping rectangles. Record the physical cluster and
   the wrapper and pad labels found on it.
2. Keep the original projected signal routes. Represent each nearby
   rectangle as a separate quiet conductor. These synthetic two-pin nets
   describe the metal footprint only. They do not model the neighboring
   network's connectivity or drive. Trim at most 1 nm from the high edge
   of an odd width for an integral centerline. Check the decoded OpenDB
   layer and box of every neighbor against the projection.
3. Run OpenRCX at minimum, nominal and maximum RC for each window.
   Use a 0.0001 fF coupling threshold to retain small mutual terms.
   Check units, endpoint names, directions and capacitance totals. Reconcile
   both SPEF copies of each signal-to-neighbor term. Reject missing,
   duplicated, mismatched and cross-window terms.
4. For the quiet-neighbor assumption, add each mutual capacitance once
   to the **reported active endpoint**. Preserve the resistance and the
   new ground capacitances. Never add the isolated wire capacitance to the
   result. Nearby conductors also change the ground component.
5. Compare the mutual sum, total capacitance and both endpoint loads
   against the largest window. Stop before timing if the last two
   windows disagree by more than 0.00001 fF. This checks numerical
   stability for this example. It cannot bound physical error.
6. Use the 20 µm result in OpenSTA. Read the reduced frame SPEF first
   and the matching wrapper SPEF second. Check that the scope of partial
   annotation is exactly the 15 crossings after the first read and empty
   after the second. Check the non-frame input hashes and report
   **quiet minus isolated** slack for each data pin.

## Reading the evidence

| File under the result directory | Contents |
| --- | --- |
| `isolated/summary.json` | Reference slacks and original joined and reimport controls |
| `isolated/boundary/clusters.json` | GDS traces, physical pin labels and clipped geometry |
| `window_6000/`, `window_12000/`, `rcx/` | Three extractions for each window, with 20 µm in `rcx/` |
| `rcx/neighbors.json` | Synthetic net to cluster, pin labels, metal, GDS and projected coordinates |
| `rcx/nom.spef` | Unmodified OpenRCX output including mutual terms |
| `rcx/quiet_nom.spef`, `rcx/frame_nom.spef` | Quiet endpoint loads before and after hierarchical pin mapping |
| `rcx/extraction.json` | Per-corner RC values in pF and ohms, individual mutual terms and hashes |
| `<corner>/timing.json` | Actual input hashes, coverage, slack, black boxes and violations |
| `summary.json` | Scope, window checks, status, slacks in ns and changes in ps |

Reuse checks the frame and neighbor geometry, technology and extraction
files, pinned tool identity, code and raw SPEF digests for each window.
Only raw frame extraction is reused. The boundary checks, reduction,
nominal wrapper controls and timing measurements run again.

## Measured example

On sealed assembly `50235886bb9947ed` the windows contained 419, 639
and 969 projected rectangles. All 15 terminal networks agreed across
the three windows at the reported precision for all three decks.

| Nominal frame net | Isolated total | Sum of mutual terms | Quiet total |
| --- | ---: | ---: | ---: |
| Clock, GPIO 0 | 1.48587 fF | 1.57357 fF | 2.71808 fF |
| GPIO 8 | 1.48587 fF | 1.65554 fF | 2.88556 fF |
| GPIO 12 | 1.36543 fF | 0.32443 fF | 1.61479 fF |

At nominal RC the two largest terms on GPIO 12 were 0.18492 fF to the
cluster labeled `HLD_OVR` and 0.13951 fF to `vssd1`. GPIO 8's largest
individual term was 0.73053 fF to the cluster labeled `ENABLE_VDDIO`.
Physical labels identify contacts. Quiet behavior is an assumption.

With the example 20 ns clock, 0.2 ns uncertainty and 2 ns external
delays, the minimum setup and hold slacks were +6.2204785 ns on GPIO 14
and +0.6225168 ns on GPIO 7, both at SS maximum RC. Across six TT and
SS cases the largest absolute change was +3.2749 ps on GPIO 13 hold.
This measures a different effect from comparing the isolated and
joined wrapper extractions.

## Limits

This model omits cell interiors, neighboring via bodies, fill, wrapper
internal metal as frame context, package and board loading, and coupling
outside the sampled regions. The active routes retain the reference
centerline approximations. Quiet conductors cannot predict simultaneous
switching, crosstalk or worst-case noise. OpenRCX representation effects
can affect both methods. Independent full-layout correlation, reset coverage
and compatible FF GPIO models for the 3.3 V supply range remain necessary.
