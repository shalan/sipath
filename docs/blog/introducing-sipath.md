# Introducing SiPath

A placement run has improved the wirelength estimate. Is it the placement you should route? On a crowded block, a shorter estimate can still leave the router struggling to reach a pin. You want to route the candidate, compare it with the baseline, and be able to find both layouts tomorrow.

SiPath is an open-source framework for running experiments like this throughout physical design. It ships a reference flow that takes RTL through synthesis, floorplanning, placement, clock-tree synthesis, routing, extraction, and signoff. Yosys, OpenROAD, and KLayout do the implementation and checking. SiPath records what each tool ran, which inputs it used, and which result went into the next step. [Reference flow](../../README.md#the-reference-flow)

## Follow one small chip through the tools

The repository includes an eight-bit greatest-common-divisor circuit. Give it two operands and a start pulse, and it subtracts and swaps until it has their greatest common divisor. The design file names the Verilog, a 10 ns clock constraint, and the SKY130A process. Its floorplan grows from a target utilization, so you can start with RTL and an SDC. [Design file](../../sipath/examples/gcd8.yaml) · [RTL](../../sipath/examples/rtl/gcd8.v)

After setting up SiPath and the SKY130 PDK, run these commands from the repository root. The first prints the plan before any implementation tool starts. The second executes it. The third generates a report and a picture from the selected layout. [Runtime setup](../pdks-and-runtimes.md#setup)

```sh
python3 -m sipath run sipath/examples/gcd8.yaml runs/intro-gcd8 --plan
python3 -m sipath run sipath/examples/gcd8.yaml runs/intro-gcd8
python3 -m sipath report runs/intro-gcd8 --render
```

![Routed SKY130A layout of the eight-bit GCD block](gcd8-routed.png)

Open `runs/intro-gcd8/report.html`. In the run pictured here, synthesis mapped 177 cells. After routing and extraction, worst setup slack was +4.017 ns and worst hold slack was +0.176 ns across the checked corners. Signoff recorded zero DRC markers, zero antenna violations, and an LVS match. The equivalence row records a bounded result of ten cycles from reset. Density on this embedded macro is informational and is judged again in its parent. [Revision used for this run](https://github.com/shalan/sipath/tree/bbe790caa7f38092afb2a5b92fe1aa69eb4d7e03) · [Signoff checks](../signoff.md)

## What happens when you try a second placement?

Each run stores a graph of attempts. An attempt has a parent checkpoint, parameters, metrics, and outputs. A flow can try several placements from the same floorplan and carry more than one into routing. That lets you compare wirelength and congestion early, then choose using timing and checks on the routed result. The other attempts stay available. Open `graph.json` and you can trace a reported result back through its selected placement and synthesis.

The repository includes a second GCD example that does exactly this kind of search and publishes reusable macro views after signoff. It is a useful next read after the single-path run because you already know the circuit. [Routed search example](../../sipath/examples/gcd8_macro_route_search.yaml) · [How attempts are selected](../flow.md)

You can drive those same steps from the command line, Python, or an AI client through SiPath’s MCP server. A client can request another experiment and inspect its evidence. The design’s required checks still determine the verdict. For a first experiment, start with the GCD block, open the report, and follow one timing number back to the checkpoint that produced it. [Interactive tutorial](../../notebooks/sipath_tutorial.ipynb) · [Agent interface](../agents.md)
