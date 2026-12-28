# SiPath figures

Run `python3 docs/diagrams/flow_diagram.py` to regenerate all nine SVGs from
the checkout root. Use `--check` to detect a stale file. Edit the generator
to change the layout or text. It uses only the Python standard library.

The figures use a 760-unit canvas and a height between one and one and a
half times the width. Each has a title, a description and a light background
for legibility in both GitHub themes. The [wordmarks](../logo/) have
separate light and dark versions and use paths for the lettering.

| Figure | Source and scope |
|---|---|
| [Architecture](ecosystem.svg) | [Agent tools](../agents.md) and [experiment exports](../tuning.md#exporting-trusted-experiments) |
| [Placement search](route-aware-search.svg) | [GCD8 recipe](../../sipath/examples/gcd8_macro_route_search.yaml) and [measurements](../blog/introducing-sipath.md#give-the-baseline-a-chance-to-win). Setup and hold in the three columns are extraction results before signoff. |
| [MCP example](ai-workflow.svg) | [UART FIFO](../../sipath/examples/uart_fifo.yaml) on SiPath `2744d1d`, locked arm64 image, SKY130A and six threads. Query the `placement` and `routing` maps at `route_digital.0` with [query_heatmap](../agents.md#the-tools). The two peaks can be in different bins. |
| [Reference flow](flow.svg) | [Step prerequisites](../flow.md#what-each-step-needs) and [signoff policy](../signoff.md) |
| [Lab](lab-transfer.svg) | [Held-out SKY130 experiment](https://github.com/shalan/sipath-lab/blob/adc4c272a0582c49afc9b28df17d3aaef139d8bf/docs/transfer.md) |
| [Trade-offs](tuning-tradeoffs.svg) | [Original eight trials](https://github.com/shalan/sipath/blob/2744d1d7eb3b54e5f34960e98c61d92ca9dacfbc/docs/diagrams/tuning-tradeoffs.svg) and [how to read the chart](../tuning.md#plotting-trade-offs). Pairs 2 and 7, and 4 and 8, coincide. The labels give trial number, placement density and ABC recipe. |
| [Migration](librelane.svg) | [LibreLane Classic importer](../classic.md) |
| [Design for test](dft.svg) | [SiFT plugin](https://github.com/shalan/sift-dft/tree/95e75530c4b1284fabc3a3cef114ce323b21614c) |
| [Shielding](analog.svg) | [Analog routing](../flow.md#analog-nets-route_analog). The cross section illustrates the spacing rule. Grounding, available tracks and nearby pins determine actual coverage. |
