"""Build a tiny two-instance hierarchical timing control. Usage in docs/hierarchical-timing.md."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path

from sipath.hier_sta import analyze, prepare, qualify
from sipath.tools import process
from sipath.tools.openroad.tclquote import q


def spef(top, driver, load, net, r):
    return f"""*SPEF "IEEE 1481-1998"
*DESIGN "{top}"
*DATE "fixture"
*VENDOR "example"
*PROGRAM "example"
*VERSION "1"
*DESIGN_FLOW "PIN_CAP NONE"
*DIVIDER /
*DELIMITER :
*BUS_DELIMITER [ ]
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*L_UNIT 1 HENRY
*D_NET {net} 0.08
*CONN
*I {driver} O
*I {load} I
*CAP
1 {driver} 0.04
2 {load} 0.04
*RES
1 {driver} {load} {r}
*END
"""


def fixture(root, libs):
    root.mkdir(parents=True)
    (root / "top.v").write_text("""module top(input a,output y);
 wire p, q, r;
 sky130_fd_sc_hd__buf_1 d (.A(a), .X(p));
 block u0 (.a(p), .y(q));
 block u1 (.a(q), .y(r));
 sky130_fd_sc_hd__buf_1 b (.A(r), .X(y));
endmodule
""")
    (root / "block.v").write_text("""module block(input a, output y);
 wire m;
 sky130_fd_sc_hd__buf_1 b0 (.A(a), .X(m));
 sky130_fd_sc_hd__buf_1 b1 (.A(m), .X(y));
endmodule
""")
    (root / "top.sdc").write_text("""create_clock -name virtual -period 10
set_input_delay -clock virtual 0.5 [get_ports a]
set_output_delay -clock virtual 0.5 [get_ports y]
""")
    # This scalar arc exercises the alternate binding.
    (root / "block.lib").write_text('''library (block_model) {
 time_unit : "1ns";
 voltage_unit : "1V";
 current_unit : "1mA";
 capacitive_load_unit(1,pf);
 delay_model : table_lookup;
 input_threshold_pct_rise : 50;
 input_threshold_pct_fall : 50;
 output_threshold_pct_rise : 50;
 output_threshold_pct_fall : 50;
 slew_lower_threshold_pct_rise : 20;
 slew_lower_threshold_pct_fall : 20;
 slew_upper_threshold_pct_rise : 80;
 slew_upper_threshold_pct_fall : 80;
 cell (block) {
  pin (a) { direction : input; capacitance : 0.003; }
  pin (y) {
   direction : output;
   function : "a";
   timing () {
    related_pin : "a";
    timing_sense : positive_unate;
    cell_rise(scalar) { values("0.1"); }
    cell_fall(scalar) { values("0.1"); }
    rise_transition(scalar) { values("0.06"); }
    fall_transition(scalar) { values("0.06"); }
   }
  }
 }
}
''')
    instances = {f"u{i}": dict(master="block", location=[10*i, 0], orient=orient,
                               supplies={"VPWR": "VDD", "VGND": "VSS"}) for i, orient in enumerate(("R0", "MY"))}
    plan = dict(top="top", netlist="top.v", sdc="top.sdc", drivers={"d/X": "p"}, instances=instances, corners={})
    for name, lib, resistance in (("slow_max", "ss_100C_1v60", 20), ("fast_min", "ff_n40C_1v95", 8)):
        top, block = f"{name}.top.spef", f"{name}.block.spef"
        (root / top).write_text(spef("top", "d:X", "u0/b0:A", "p", resistance))
        (root / block).write_text(spef("block", "b0:X", "b1:A", "m", resistance))
        view = dict(netlist="block.v", spef=block, drivers={"b0/X": "m"})
        plan["corners"][name] = dict(libraries=[str((libs / f"sky130_fd_sc_hd__{lib}.lib").resolve())],
                                     spef=top, views={"block": view},
                                     path={"from": "a", "through": ["u0/b0/X", "u1/b0/X"], "to": "y"})
    (root / "profile.json").write_text(json.dumps(plan, indent=2) + "\n")
    return plan


def lose_parent(root, plan, name, corner):
    # Fault injection only. Both child reads stay intact. Replace the parent extraction with
    # an incomplete one, so a previously covered leaf becomes partially annotated.
    script, _, args = prepare(plan, corner, root)
    bad = root / (name + ".partial.spef")
    bad.write_text((root / corner["spef"]).read_text().replace("u0/b0:A", "u0:a"))
    marker = "puts {SIPATH_BEGIN 3}"
    fault = root / (name + ".fault.tcl")
    fault.write_text(script.replace(marker, f"read_spef {q(bad.resolve())}\n{marker}"))
    result = process.run(["sta", "-no_splash", "-no_init", "-exit", str(fault)], str(fault.with_suffix(".log")),
                         timeout=60)
    if result.rc or result.timed_out:
        raise RuntimeError(f"{name}: injection did not run")
    evidence = analyze(result.output, *args)
    fault.with_suffix(".json").write_text(json.dumps(evidence, indent=2) + "\n")
    last = evidence["reads"][-1]
    return evidence["failures"] and last["lost"] == ["p"] and last["after"] == ["u0/m", "u1/m"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("libdir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    root = args.output
    plan = fixture(root, args.libdir)
    clean = qualify(root / "profile.json", root / "intact")
    if not clean["pass"]:
        print({k: v.get("failures") for k, v in clean["corners"].items()})
        return 1
    abstract = deepcopy(plan)
    for name, corner in plan["corners"].items():
        if not lose_parent(root, plan, name, corner):
            print(f"{name}: failed to detect lost parent annotation")
            return 1
        alt = abstract["corners"][name]
        alt["views"]["block"] = {"liberty": "block.lib"}
        alt["path"]["through"] = ["u0/y", "u1/y"]
        alt["spef"] = name + ".partial.spef"  # macro port is now the leaf
    (root / "liberty.json").write_text(json.dumps(abstract, indent=2) + "\n")
    result = qualify(root / "liberty.json", root / "liberty")
    if not result["pass"]:
        print("Liberty control failed")
        return 1
    plan["corners"]["slow_max"]["views"]["block"]["spef"] = "missing.spef"
    (root / "missing.json").write_text(json.dumps(plan, indent=2) + "\n")
    missing = qualify(root / "missing.json", root / "missing")
    slow = missing["corners"]["slow_max"]
    if missing["pass"] or not missing["corners"]["fast_min"]["pass"] or "missing.spef" not in str(slow["failures"]):
        print("wrong behavior with missing child data")
        return 1
    print("both view modes passed at both corners, lost parent coverage and missing child data rejected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
