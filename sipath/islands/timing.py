"""Timing for the routed reference strip. Nominal wire RC, no coupling extraction."""
from __future__ import annotations

import re

from ..tools import process
from ..tools.openroad.tclquote import q
from .layout import NETS, ORDER, TOP, TRACKS, WIDTH, access
from .sky130 import libraries


def parasitics():
    """Wire centre lines, with series contact and via resistance. One pi section per signal.

    RC coefficients in kOhm/um and pF/um from the nominal SiPath SKY130A layer setup.
    """
    rows = ['*SPEF "IEEE 1481-1998"', f'*DESIGN "{TOP}"', '*DATE "fixture"', '*VENDOR "SiPath"',
            '*PROGRAM "islands"', '*VERSION "1"', '*DESIGN_FLOW "PIN_CAP NONE"',
            '*DIVIDER /', '*DELIMITER :', '*BUS_DELIMITER [ ]',
            '*T_UNIT 1 NS', '*C_UNIT 1 PF', '*R_UNIT 1 OHM', '*L_UNIT 1 HENRY']
    lengths = {}
    for i, (net, track) in enumerate(zip(NETS, TRACKS)):
        left = access(ORDER[i-1], 1) if i else (170, track)
        right = access(ORDER[i], 0) if i < len(ORDER) else (WIDTH-170, track)
        h = abs(left[0]-right[0])/1000
        v = (abs(left[1]-track) + abs(right[1]-track))/1000
        contacts = 2 if i and i < len(ORDER) else 1
        cap = v*1.36233e-4 + h*2.14962e-4
        resistance = 1000*(v*1.22132e-3 + h*1.66281e-4 + contacts*(9.249146e-3+4.5e-3+3.368786e-3))
        lengths[net] = dict(m2_um=v, m3_um=h, ohm=resistance, pf=cap)
        a = ORDER[i-1] + ":X" if i else "a"
        b = ORDER[i] + ":A" if i < len(ORDER) else "z"
        rows += [f"*D_NET {net} {cap:.12f}", "*CONN", f"*I {a} O" if i else "*P a I",
                 f"*I {b} I" if i < len(ORDER) else "*P z O", "*CAP",
                 f"1 {a} {cap/2:.12f}", f"2 {b} {cap/2:.12f}", "*RES", f"1 {a} {b} {resistance:.9f}", "*END"]
    return "\n".join(rows) + "\n", lengths


def analyze(ref, root):
    spef, lengths = parasitics()
    (root / "island.spef").write_text(spef)
    (root / "island.sdc").write_text("""create_clock -name external -period 10
set_input_delay -clock external 0.5 [get_ports a]
set_output_delay -clock external 0.5 [get_ports z]
set_input_transition 0.1 [get_ports a]
set_load 0.005 [get_ports z]
""")
    lines = [f"read_liberty {q(p)}" for p in libraries(ref)]
    lines += ["read_verilog island.v", f"link_design {TOP}", "read_sdc island.sdc",
              "read_spef island.spef", "report_parasitic_annotation -report_unannotated",
              "report_checks -from [get_ports a] -to [get_ports z] -path_delay min_max -digits 6",
              "report_check_types -max_slew -max_capacitance -violators", "puts ISLAND_STA_DONE", "exit"]
    (root / "timing.tcl").write_text("\n".join(lines) + "\n")
    result = process.run(["sta", "-no_splash", "-no_init", "-exit", "timing.tcl"],
                         str(root / "timing.log"), cwd=str(root), timeout=90)
    log = result.output
    slacks = re.findall(r"^Path Type: (min|max)$.*?^\s*([0-9.-]+)\s+slack \(MET\)", log, re.M | re.S)
    if (result.rc or result.timed_out or not log.rstrip().endswith("ISLAND_STA_DONE")
            or re.search("Warning|Error|VIOLATED", log) or "Found 0 unannotated drivers." not in log
            or "Found 0 partially unannotated drivers." not in log or any(log.count(f"{name}/X (") != 2 for name in ORDER)
            or len(slacks) != 2 or set(dict(slacks)) != {"min", "max"}):
        raise ValueError("incomplete or failing nominal path, inspect timing.log")
    slack = {name: float(value) for name, value in slacks}
    if min(slack.values()) < 0:
        raise ValueError("negative path slack")
    return dict(model="nominal layer RC from routed lengths", corner="TT 25C 1.80/3.30 V", segments=lengths,
                hold_ns=slack["min"], setup_ns=slack["max"])
