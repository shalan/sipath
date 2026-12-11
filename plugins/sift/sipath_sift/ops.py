"""Every OpenROAD command SiFT sends (sipath's rule: steps talk to OpenROAD only through named operations)."""
from __future__ import annotations

from sipath.tools.openroad.tcl import q, qlist, tcl_parse


def masters(s) -> dict[str, str]:
    """{instance: master} of the block."""
    out = s.value("set __o {}; foreach __i [[ord::get_db_block] getInsts] "
                  "{ lappend __o [$__i getName] [[$__i getMaster] getName] }; set __o")
    items = tcl_parse(out)
    return dict(zip(items[0::2], items[1::2]))


def set_dont_touch(s, names: list[str], on: bool) -> int:
    """Set or clear dont_touch on the named instances; returns how many changed state."""
    if not names:
        return 0
    v = 1 if on else 0
    return int(s.value(
        f"set __n 0; set __b [ord::get_db_block]; foreach __x {qlist(names)} {{ set __i [$__b findInst $__x]; "
        f"if {{$__i ne \"NULL\" && [$__i isDoNotTouch] != {v}}} {{ $__i setDoNotTouch {v}; incr __n }} }}; set __n"))


def scan_replace(s):
    s.run("scan_replace")


def dft_config(s, max_chains: int, clock_mixing: str, se: str, si: str, so: str, max_length: int | None = None,
               report: bool = True):
    args = [f"-max_chains {int(max_chains)}", f"-clock_mixing {q(clock_mixing)}",
            f"-scan_enable_name_pattern {q(se)}", f"-scan_in_name_pattern {q(si)}",
            f"-scan_out_name_pattern {q(so)}"]
    if max_length:
        args.append(f"-max_length {int(max_length)}")
    s.run("set_dft_config " + " ".join(args))
    if report:
        s.run("report_dft_config")


def planned_chains(s) -> int:
    """How many chains the current configuration plans (report_dft_plan's count)."""
    import re
    m = re.search(r"Number of chains:\s*(\d+)", s.run("report_dft_plan").output)
    if not m:
        raise RuntimeError("report_dft_plan gave no chain count")
    return int(m.group(1))


def tie_ports(s, ports: list[str], master: str, pin: str) -> list[str]:
    """Drive each named output port that has no driver from its own ``master`` tie cell (output ``pin``), placed at
    the port and legalized; the instances added."""
    if not ports:
        return []
    out = s.value(
        "set __b [ord::get_db_block]; set __m [[ord::get_db] findMaster " + q(master) + "]; set __o {}\n"
        f"foreach __p {qlist(ports)} {{\n"
        "  set __t [$__b findBTerm $__p]\n"
        "  if {$__t eq \"NULL\"} continue\n"
        "  set __n [$__t getNet]\n"
        "  if {$__n eq \"NULL\"} { set __n [odb::dbNet_create $__b $__p]; $__t connect $__n }\n"
        "  set __drv 0; foreach __it [$__n getITerms] { if {[$__it isOutputSignal]} { set __drv 1 } }\n"
        "  if {$__drv} continue\n"
        "  set __i [odb::dbInst_create $__b $__m sift_tie_$__p]\n"
        "  [$__i findITerm " + q(pin) + "] connect $__n\n"
        "  set __bb [$__t getBBox]; $__i setLocation [$__bb xMin] [$__bb yMin]; $__i setPlacementStatus PLACED\n"
        "  lappend __o [$__i getName]\n"
        "}\n"
        "if {[llength $__o]} { global_connect; detailed_placement }\n"
        "set __o")
    return tcl_parse(out)


def insert_lockups(s, items: list[dict]) -> list[str]:
    """Put a latch in front of each named scan-in pin: ``items`` [{name, master, en, d, q, from, clock_pin, to,
    si_pin}]: the latch ``name`` (``master``) takes the net on ``to``'s scan-in pin ``si_pin`` on its data pin, drives
    that pin, and has its enable on the net at ``from``'s clock pin. Placed at ``to`` and legalized; the latches."""
    if not items:
        return []
    lines = ["set __b [ord::get_db_block]; set __o {}",
             "proc __inst {b n} { set i [$b findInst $n]; if {$i eq \"NULL\"} "
             "{ set i [$b findInst [string map {\\[ \\\\\\[ \\] \\\\\\]} $n]] }; return $i }"]
    for it in items:
        lines.append(
            f"set __to [__inst $__b {q(it['to'])}]; set __fr [__inst $__b {q(it['from'])}]; "
            f"set __si [$__to findITerm {q(it['si_pin'])}]; set __x [$__si getNet]; "
            f"set __cn [[$__fr findITerm {q(it['clock_pin'])}] getNet]; "
            f"set __l [odb::dbInst_create $__b [[ord::get_db] findMaster {q(it['master'])}] {q(it['name'])}]; "
            f"set __y [odb::dbNet_create $__b {q(it['name'] + '_q')}]; "
            "$__si disconnect; $__si connect $__y; "
            f"[$__l findITerm {q(it['d'])}] connect $__x; [$__l findITerm {q(it['q'])}] connect $__y; "
            f"[$__l findITerm {q(it['en'])}] connect $__cn; "
            "set __loc [$__to getLocation]; $__l setLocation [lindex $__loc 0] [lindex $__loc 1]; "
            "$__l setPlacementStatus PLACED; lappend __o [$__l getName]")
    lines += ["global_connect", "detailed_placement", "set __o"]
    return tcl_parse(s.value("\n".join(lines)))


def dft_plan(s):
    s.run("report_dft_plan -verbose")


def execute_dft_plan(s):
    s.run("execute_dft_plan")


def scan_opt(s, rebalance: bool):
    s.run("scan_opt" + (" -rebalance_chains" if rebalance else ""))


def chain_metrics(s):
    s.run("report_chain_metrics")


def write_verilog(s, path: str):
    s.run(f"write_verilog {q(path)}")


def locations(s, names: list[str]) -> dict[str, tuple[float, float]]:
    """{instance: (x, y)} in microns: the centre of each named instance (block terminals by port name too)."""
    if not names:
        return {}
    # OpenROAD keeps x[0]_reg as x\[0\]_reg: try the name, then its escaped form
    out = s.value(
        "set __b [ord::get_db_block]; set __u [[ord::get_db_tech] getDbUnitsPerMicron]; set __o {}; "
        f"foreach __x {qlist(names)} {{ set __i [$__b findInst $__x]; "
        "if {$__i eq \"NULL\"} { set __i [$__b findInst [string map {\\[ \\\\\\[ \\] \\\\\\]} $__x]] }; "
        "if {$__i ne \"NULL\"} { set __bb [$__i getBBox]; "
        "lappend __o $__x [expr {([$__bb xMin]+[$__bb xMax])/2.0/$__u}] [expr {([$__bb yMin]+[$__bb yMax])/2.0/$__u}]; "
        "continue }; set __t [$__b findBTerm $__x]; "
        "if {$__t ne \"NULL\"} { set __bb [$__t getBBox]; "
        "lappend __o $__x [expr {([$__bb xMin]+[$__bb xMax])/2.0/$__u}] [expr {([$__bb yMin]+[$__bb yMax])/2.0/$__u}] } }; "
        "set __o")
    items = tcl_parse(out)
    return {items[k]: (float(items[k + 1]), float(items[k + 2])) for k in range(0, len(items), 3)}


def repair_port_nets(s, ports: list[str], wire_um: float, slew_margin: float, cap_margin: float) -> int:
    """repair_design's repair of one net (``rsz::repair_net_cmd``: buffer trees for fanout, capacitance and slew,
    repeaters past ``wire_um``) on each named port's net, then legalization; the buffers added."""
    return int(s.value(
        "set __n0 [llength [[ord::get_db_block] getInsts]]\n"
        "estimate_parasitics -placement\n"
        f"foreach __p {qlist(ports)} {{\n"
        "  set __t [[ord::get_db_block] findBTerm $__p]\n"
        "  if {$__t eq \"NULL\" || [$__t getNet] eq \"NULL\"} continue\n"
        "  rsz::repair_net_cmd [sta::db_net_to_sta [$__t getNet]] "
        f"[sta::distance_ui_sta {wire_um:g}] {slew_margin:g} {cap_margin:g}\n"
        "}\n"
        "detailed_placement\n"
        "expr {[llength [[ord::get_db_block] getInsts]] - $__n0}"))
