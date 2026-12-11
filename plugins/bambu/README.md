# Bambu HLS for SiPath

Compile a C function with PandA Bambu, then run the generated Verilog through SiPath's ordinary synthesis, equivalence, placement, routing and signoff. The HLS attempt stores the compiler identity, clock, generated files and log. SiPath fingerprints the C source, declared project headers, and resolved compiler identity on resume.

From the SiPath checkout, install the plugin and build the compiler image:

```sh
python3 -m pip install -e . -e plugins/bambu
docker build --platform linux/amd64 -t sipath-bambu:2026.11 plugins/bambu/docker
python3 -m sipath run plugins/bambu/examples/crc8.yaml runs/bambu-crc8
```

The official 2026.11 compiler AppImage is AMD64. On Apple Silicon only HLS needs emulation. Linux native runs can use an installed `bambu` on PATH. The example targets SKY130A at 32 MHz. Its generated block uses an active-high asynchronous reset and accepts a transaction through `start_port`. Sample `return_port` when `done_port` is asserted.

Set `extensions.bambu.source` to one C translation unit. The top-level function must match `top`. List local headers in `headers`, relative to the YAML file. The compiler sees a private copy of these files with their directory structure preserved. A simple numeric `create_clock` and one clock port set the HLS scheduling target. The C/RTL simulation test compares transactions, while SiPath's synthesis equivalence compares generated RTL with the mapped netlist.

## Reproduce the tests

From the repository root, run the unit tests. The live suite also needs a configured SKY130A PDK, the compiler image above, a host C compiler and Icarus Verilog.

```sh
python3 -m unittest discover -v -s plugins/bambu/tests -p test_unit.py
SIPATH_RUNTIME=docker SIPATH_PLUGIN_LIVE=1 python3 -m unittest discover -v -s plugins/bambu/tests
```

The live test routes two CRC polynomials, replays 65,536 C/RTL transactions for each, and verifies reuse before and after changing the header. [Milestones and measured results](STATUS.md)

[Upstream Bambu distribution](https://release.bambuhls.eu/) · [LibreLane Bambu integration](https://github.com/specs-feup/librelane-bambu)
