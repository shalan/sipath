"""OpenROAD operations of the ECO and post-route repair libraries (sipath.eco): netlist snapshots, cell
replacement and buffer insertion, ripping up wires, re-routing a subset, the questions their checks ask."""
from __future__ import annotations

from .. import tcl
from ..tcl import q, qlist, tcl_parse, tcl_words
from .route import grt_options, run_detailed_route

LOCATIONS_TCL = """
set out {}
foreach inst [[ord::get_db_block] getInsts] {
  set t [[$inst getMaster] getType]
  if {$t eq "CORE_SPACER"} continue
  set l [$inst getLocation]
  lappend out [$inst getName] [lindex $l 0] [lindex $l 1] [$inst getOrient]
}
set out
"""

MASTERS_TCL = """
set out {}
foreach inst [[ord::get_db_block] getInsts] {
  if {[[$inst getMaster] getType] eq "CORE_SPACER"} continue
  lappend out [$inst getName] [[$inst getMaster] getName]
}
set out
"""

NET_NAMES_TCL = "set o {}; foreach n [[ord::get_db_block] getNets] { lappend o [$n getName] }; join $o \\n"


def locations(s) -> dict[str, tuple]:
    """Every instance but spacers: name -> (x, y, orientation)."""
    f = tcl_words(s.value(LOCATIONS_TCL))  # a Tcl list: a bus register's name is braced
    return {f[i]: (f[i + 1], f[i + 2], f[i + 3]) for i in range(0, len(f), 4)}


def masters(s) -> dict[str, str]:
    f = tcl_words(s.value(MASTERS_TCL))
    return dict(zip(f[0::2], f[1::2]))


def inst_nets(s, insts) -> set[str]:
    """The signal nets on the pins of ``insts`` (supplies and special nets left out)."""
    if not insts:
        return set()
    out = s.value(f"""
set out {{}}
foreach n {qlist(sorted(insts))} {{
  set i [::flow_find_inst $n]
  if {{$i eq "NULL"}} continue
  foreach it [$i getITerms] {{
    set net [$it getNet]
    if {{$net eq "NULL" || [$net isSpecial] || [$net getSigType] in {{POWER GROUND}}}} continue
    lappend out [$net getName]
  }}
}}
join $out \\n""")
    return {line for line in out.splitlines() if line}


def resize(s, inst: str, master: str) -> str:
    """replace_cell; returns the instance's master afterwards (replace_cell does nothing when the pins differ)."""
    s.run(f"::flow_inst {q(inst)}\nreplace_cell {q(inst)} {q(master)}")
    return s.value(f"[[::flow_inst {q(inst)}] getMaster] getName")


def net_names(s) -> set[str]:
    return set(s.value(NET_NAMES_TCL).splitlines())


def insert_buffer(s, net: str, master: str, loads=None, name: str | None = None):
    """A buffer of ``master`` on ``net`` (before ``loads``, instance/pin names, when given; named ``name``)."""
    args = [f"-buffer_cell {master}", f"-net {q(net)}"]
    if loads:
        args.append(f"-load_pins [get_pins {qlist(loads)}]")
    if name:
        args.append(f"-buffer_name {q(name)}")
    s.run(f"::flow_net {q(net)}\ninsert_buffer {' '.join(args)}")


def destroy_wires(s, nets=None) -> int:
    """Rip up the signal wiring (of ``nets``; every signal net with None); returns how many wires."""
    sel = "1" if nets is None else f"[lsearch -exact $keep [$net getName]] >= 0"
    keep = f"set keep {qlist(sorted(nets))}" if nets is not None else "set keep {}"
    return int(s.value(f"""
{keep}
set n 0
foreach net [[ord::get_db_block] getNets] {{
  if {{[$net isSpecial] || [$net getSigType] in {{POWER GROUND ANALOG}}}} continue
  if {{!({sel})}} continue
  set w [$net getWire]
  if {{$w ne "NULL"}} {{ odb::dbWire_destroy $w; incr n }}
  $net clearGuides
}}
set n"""))


def via_layers(s, query_tcl: str) -> list[str]:
    """The flat (via, bottom, top) list a via-layer query (analog.query_via_layers_tcl) answers."""
    return s.value(query_tcl).split()


def write_verilog(s, path: str):
    s.run(f"write_verilog {q(path)}")


def remove_fillers(s):
    s.run("remove_fillers")


def route_all_digital(s, drc: str, iters: int, options=None):
    """Global and detailed route of every digital net (tcl.route_digital); the result carries the transcript."""
    return run_detailed_route(s, tcl.route_digital(drc, iters, flags=grt_options(options or {})), drc)


def route_nets(s, nets, drc: str, iters: int, options=None):
    """Route only ``nets`` (tcl.route_subset); the result carries the transcript."""
    flags = grt_options(options) if options else ""
    return run_detailed_route(s, tcl.route_subset(sorted(nets), drc, iters, flags=flags), drc)


def unwired_digital(s) -> list:
    """Digital nets without wiring: [name, instance pins, ports] each."""
    return tcl_parse(s.value(tcl.DIGITAL_NETS + """
set out {}
foreach name $::flow_digital {
  set n [::flow_net $name]
  if {[$n getWire] eq "NULL"} { lappend out [list $name [llength [$n getITerms]] [llength [$n getBTerms]]] }
}
set out"""))


def digital_net_count(s) -> int:
    return int(s.value(tcl.DIGITAL_NETS + "llength $::flow_digital"))


def drv_driver_list(s, pins) -> list[str]:
    """For violating pins: [the drivers' [instance master] list, every library cell name] (Tcl words)."""
    return tcl_words(s.value(f"""set __o {{}}; set __seen {{}}
foreach __p {qlist(sorted(set(pins)))} {{
  set __pin [get_pins -quiet $__p]
  if {{![llength $__pin]}} continue
  foreach __d [get_pins -quiet -of_objects [get_nets -of_objects $__pin] -filter "direction==output"] {{
    set __i [::flow_find_inst [get_full_name [get_cells -of_objects $__d]]]
    if {{$__i eq "NULL" || ![string match CORE* [[$__i getMaster] getType]]}} continue
    if {{[lsearch -exact $__seen [$__i getName]] >= 0}} continue
    lappend __seen [$__i getName]
    lappend __o [list [$__i getName] [[$__i getMaster] getName]]
  }}
}}
list $__o [lmap __c [get_lib_cells */*] {{ get_name $__c }}]"""))


def design_limits(s, snapshot: str) -> dict[str, float]:
    """Capture effective global limits, not the unevaluated user Tcl. Unknown or
    scoped forms are deliberately ignored: they must never be overwritten.
    Keep enough precision to restore the captured values without rounding.
    """
    import re
    s.run(f"write_sdc -no_timestamp -digits 17 {q(snapshot)}")
    with open(snapshot) as fh:
        return {m[1]: float(m[2]) for line in fh
                if (m := re.fullmatch(r"\s*(set_max_transition|set_max_capacitance)\s+"
                                      r"([0-9.eE+\-]+)\s+\[current_design\]\s*", line))}


def report_slew_cap_violators(s, report: str, tighten: dict | None = None):
    """Slew and capacitance violators into ``report``. ``tighten``: {set_max_transition|set_max_capacitance:
    (limit for this report, limit restored after it)} on the current design."""
    tighten = tighten or {}
    try:
        if tighten:
            s.run("\n".join(f"{cmd} {lim} [current_design]" for cmd, (lim, _) in tighten.items()))
        s.run(f"report_check_types -max_slew -max_capacitance -violators > {q(report)}")
    finally:
        if tighten:
            s.run("\n".join(f"{cmd} {lim} [current_design]" for cmd, (_, lim) in tighten.items()))


def buffer_driver_nets(s, inst: str, cell: str, pins) -> list:
    """A ``cell`` buffer after ``inst`` on each of its output nets that holds one of ``pins`` (the buffer drives
    the net's loads, ``inst`` the buffer): [net, buffer instance] each."""
    return [tcl_words(w) for w in tcl_words(s.value(f"""set __o {{}}; set __nets {{}}
foreach __p {qlist(sorted(set(pins)))} {{
  set __pin [get_pins -quiet $__p]
  if {{[llength $__pin]}} {{ lappend __nets [get_full_name [get_nets -of_objects $__pin]] }}
}}
foreach __op [get_pins -of_objects [get_cells {q(inst)}] -filter "direction==output"] {{
  set __n [get_nets -quiet -of_objects $__op]
  if {{![llength $__n] || [lsearch -exact $__nets [get_full_name $__n]] < 0}} continue
  set __name [get_full_name $__n]
  set __b [insert_buffer -buffer_cell [lindex [get_lib_cells */{cell}] 0] -net $__n]
  lappend __o [list $__name [get_full_name [get_cells -of_objects [get_pins -of_objects [get_nets -of_objects $__op] -filter "direction==input"]]]]
}}
set __o"""))]


def replace_with_lib_cell(s, inst: str, cell: str):
    s.run(f"replace_cell {q(inst)} [lindex [get_lib_cells */{cell}] 0]")


def repair_timing_routed(s, pdk, setup: bool = True):
    """Setup repair by sizing only (post-route setup buffering crashes this build; ``setup`` false: none),
    then hold repair."""
    if setup:
        s.run("repair_timing -setup -repair_tns 100 -skip_pin_swap -skip_gate_cloning -skip_buffer_removal "
              "-skip_buffering" + tcl.margins(pdk))
    s.run("repair_timing -hold -skip_pin_swap -skip_gate_cloning -skip_buffer_removal"
          + tcl.margins(pdk, "hold_route"))
