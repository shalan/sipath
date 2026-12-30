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


def indexed_fixture(root, original):
    """Parallel lanes with adjacent bits and a scalar lookalike."""
    plan = deepcopy(original)
    plan.update(netlist="indexed.v", drivers={"d[3]/X": "count[3]"})
    plan["instances"] = dict(zip(("u[3]", "u[4]"), plan["instances"].values()))
    (root / "indexed.v").write_text(r"""module top(input [4:3] a, input a3, output [4:3] y, output y3);
 wire [4:3] count;
 sky130_fd_sc_hd__buf_1 \d[3] (.A(a[3]), .X(count[3]));
 sky130_fd_sc_hd__buf_1 \d[4] (.A(a[4]), .X(count[4]));
 sky130_fd_sc_hd__buf_1 d3 (.A(a3), .X(y3));
 block \u[3] (.a(count[3]), .y(y[3]));
 block \u[4] (.a(count[4]), .y(y[4]));
endmodule
""")
    (root / "lane.v").write_text(r"""module block(input a, output y);
 wire [3:3] m;
 sky130_fd_sc_hd__buf_1 \b[3] (.A(a), .X(m[3]));
 sky130_fd_sc_hd__buf_1 sink (.A(m[3]), .X(y));
endmodule
""")
    for name, corner in plan["corners"].items():
        r = 20 if name == "slow_max" else 8
        corner["path"] = {"from": "a[3]", "through": ["u[3]/b[3]/X"], "to": "y[3]"}
        corner["spef"] = f"{name}.indexed.spef"
        view = corner["views"]["block"]
        view.update(netlist="lane.v", spef=f"{name}.lane.spef", drivers={"b[3]/X": "m[3]"})
        (root / corner["spef"]).write_text(spef("top", "d[3]:X", "u[3]/b[3]:A", "count[3]", r))
        (root / view["spef"]).write_text(spef("block", "b[3]:X", "sink:A", "m[3]", r))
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
    indexed = indexed_fixture(root, plan)
    (root / "indexed.json").write_text(json.dumps(indexed, indent=2) + "\n")
    result = qualify(root / "indexed.json", root / "indexed")
    for name, row in result["corners"].items():
        if not row["pass"] or row["reads"][-1]["after"] != ["count[3]", "u[3]/m[3]", "u[4]/m[3]"]:
            print(f"{name}: indexed coverage failed", row["failures"])
            return 1
    # Each bad selector must fail at lookup, before a generic missing-path error.
    for case, field, targets in (
            ("bad-ports", "from", {"slow_max": "a[7]", "fast_min": "a"}),
            ("bad-through", "through", dict.fromkeys(indexed["corners"], "u[3]/b[7]/X"))):
        invalid = deepcopy(indexed)
        for name, corner in invalid["corners"].items():
            target = targets[name]
            corner["path"][field] = [target] if field == "through" else target
        profile = root / f"{case}.json"
        profile.write_text(json.dumps(invalid, indent=2) + "\n")
        rejected = qualify(profile, root / case)
        for name, row in rejected["corners"].items():
            expected = f"missing or ambiguous timing object: {targets[name]}"
            log = Path(row["log"]).read_text() if row.get("log") else ""
            if row["pass"] or not any(line.endswith(expected) for line in log.splitlines()):
                print(f"{name}: expected {expected}", row["failures"])
                return 1
    indexed["drivers"]["d[3]/X"] = "count[4]"
    (root / "wrong-bit.json").write_text(json.dumps(indexed, indent=2) + "\n")
    wrong = qualify(root / "wrong-bit.json", root / "wrong-bit")
    if any("driver-to-net bindings differ" not in row["failures"] for row in wrong["corners"].values()):
        print("failed to detect wrong monitored bit")
        return 1
    plan["corners"]["slow_max"]["views"]["block"]["spef"] = "missing.spef"
    (root / "missing.json").write_text(json.dumps(plan, indent=2) + "\n")
    missing = qualify(root / "missing.json", root / "missing")
    slow = missing["corners"]["slow_max"]
    if missing["pass"] or not missing["corners"]["fast_min"]["pass"] or "missing.spef" not in str(slow["failures"]):
        print("wrong behavior with missing child data")
        return 1
    print("both view modes and indexed paths passed at both corners, "
          "wrong bit, invalid ports and through pins, lost coverage and missing data rejected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
