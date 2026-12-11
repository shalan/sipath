# FABulous for SiPath

Generate a Verilog fabric with the pinned FABulous generator, harden each distinct tile once with SiPath, then assemble and harden the parent on SKY130A. The parent uses explicit published tile views. A required signoff check reads the final OpenROAD database and compares each tile's instance, master, orientation and location with the FABulous grid.

Install in a Python 3.12+ environment with a configured SiPath SKY130 runtime. FABulous also calls a host `yosys` to read the BEL ports.

```sh
python3 -m pip install -e . -e plugins/fabulous
sipath-fabulous tile plugins/fabulous/examples/tiny.yaml Driver runs/fab-demo
sipath-fabulous fabric plugins/fabulous/examples/tiny.yaml runs/fab-demo
```

The bundled fabric has two rows. Each row connects a programmable input inverter to a one-input lookup table. The six configuration bits are loaded through FABulous's serial configuration chain. The input directory contains tile CSVs, switch matrices, BELs and the configuration flip-flop model.

The manifest gives the project root, the fabric CSV, additional synthesizable Verilog models, the implementation SDCs and physical dimensions in micrometres. Tile CSVs and their referenced HDL belong inside the project. The build creates a private generator copy, native SiPath design files, a run graph and published views for each tile type and the parent. Rerunning in the same build directory resumes valid attempts. The parent records the content identities of its tiles. The initial physical profile uses rectangular, equally sized ordinary tiles on SKY130A.

The example leaves 44 µm channels and 48 µm outer margins for rows, tap/endcap cells, and the power grid. The single-track interfaces use scalar hard-macro pins. Wider buses retain their bit numbering. Empty sites use standard filler cells to leave room in the local-interconnect density budget.

## Reproduce the tests

From the repository root, run the simulator and physical suites. The functional test needs Icarus Verilog. The live test hardens the tiles, routes the fabric, verifies the placed grid, resumes an unchanged run and changes one BEL.

```sh
python3 -m unittest discover -v -s plugins/fabulous/tests -p test_unit.py
SIPATH_RUNTIME=docker SIPATH_PLUGIN_LIVE=1 python3 -m unittest discover -v -s plugins/fabulous/tests
```

The optional frontend image contains FABulous, Yosys and Icarus. It can generate and simulate the example independently of the PDK.

```sh
docker build -t sipath-fabulous:2.3.1 plugins/fabulous/docker
docker run --rm --network none -v "$PWD:/src:ro" -w /src -e PYTHONPATH=/src:/src/plugins/fabulous \
  sipath-fabulous:2.3.1 python -m unittest discover -v -s plugins/fabulous/tests -p test_unit.py
```

See the [milestones and measured results](STATUS.md) for the qualification scope.

[Upstream FABulous](https://github.com/FPGA-Research/FABulous/tree/v2.3.1) · [Upstream tile and fabric flows](https://fabulous.readthedocs.io/en/latest/user_guide/building_doc/librelane_plugin.html)
