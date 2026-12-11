# FABulous milestones

| Milestone | Acceptance criterion | SKY130A evidence |
|---|---|---|
| Generate and simulate | Generate the tiles and their interconnect from the fabric CSV and BEL descriptions. Exercise configuration storage and both data paths. | FABulous 2.3.1 generated two distinct tile types. Icarus verified all 64 six-bit configurations, all four input combinations, and the previous configuration shifted back out. |
| Harden each tile | Export LEF, Liberty, GDS, CDL, SPEF and gate netlists from a passing run for each unique tile. | `Driver` and `Logic` each produced reusable views. Four instances use these two masters. |
| Route and verify the parent | Match the coordinates, orientation and master of every instance in the final database. Require physical and electrical signoff of the assembled GDS. | Four instances matched the manifest. At 32 MHz, all nine timing corners passed. Worst setup slack was +27.051 ns and worst hold slack was +0.131 ns. The parent had zero DRC, density and antenna violations. Hierarchical LVS matched with both tile interiors included. |
| Reuse and rebuild | Keep selected attempts on an unchanged build. Editing one BEL must rebuild its tile and the parent while reusing the untouched tile. | The standalone driver was reused in the first assembly. An unchanged assembly kept every selection. Changing the driver from XOR to XNOR produced fresh synthesis and signoff results for the driver and parent. The logic tile kept its original attempts and published digest. |

The physical example is a two-by-two fabric of equally sized ordinary tiles on SKY130A. It uses serial configuration and has two programmable input inverters and two one-input LUTs. The configuration test drives the chain directly. Frame-based programming, supertiles, larger fabrics and a user design compiled through nextpnr and the bitstream tool are follow-on qualification targets.
