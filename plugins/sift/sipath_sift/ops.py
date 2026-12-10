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


def dft_config(s, max_chains: int, clock_mixing: str, se: str, si: str, so: str, max_length: int | None = None):
    args = [f"-max_chains {int(max_chains)}", f"-clock_mixing {q(clock_mixing)}",
            f"-scan_enable_name_pattern {q(se)}", f"-scan_in_name_pattern {q(si)}",
            f"-scan_out_name_pattern {q(so)}"]
    if max_length:
        args.append(f"-max_length {int(max_length)}")
    s.run("set_dft_config " + " ".join(args))
    s.run("report_dft_config")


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
    out = s.value(
        "set __b [ord::get_db_block]; set __u [[ord::get_db_tech] getDbUnitsPerMicron]; set __o {}; "
        f"foreach __x {qlist(names)} {{ set __i [$__b findInst $__x]; "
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
