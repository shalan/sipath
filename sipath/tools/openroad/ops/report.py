"""Reports and summaries: report files, power, the PPA summary query."""
from __future__ import annotations

import contextlib

from ..tcl import q, tcl_parse
from . import output

# on the corner in __corner; with several corners, also each one's slacks
PPA_TCL = r"""
set __o {}
set __b [ord::get_db_block]; set __dbu [$__b getDbUnitsPerMicron]
set __std 0.0; set __mac 0.0; set __n 0
foreach __i [$__b getInsts] {
  set __m [$__i getMaster]
  set __a [expr {double([$__m getWidth]) * [$__m getHeight] / $__dbu / $__dbu}]
  if {[$__m isBlock]} { set __mac [expr {$__mac + $__a}]; continue }
  if {[$__m getType] ne "CORE" || [regexp {fill|tap|decap} [$__m getName]]} continue
  set __std [expr {$__std + $__a}]; incr __n
}
set __c [$__b getCoreArea]
set __core [expr {double([$__c dx]) * [$__c dy] / $__dbu / $__dbu}]
lappend __o std_area $__std macro_area $__mac cells $__n core_area $__core
set __ca [::flow_corner_args $__corner]
lappend __o wns [sta::worst_slack -max {*}$__ca] tns [sta::total_negative_slack -max {*}$__ca] whs [sta::worst_slack -min {*}$__ca]
set __cs {}
if {[llength $__ca]} {
  foreach __k $::flow_corners {
    set __ca [::flow_corner_args $__k]
    lappend __cs [list $__k [sta::worst_slack -max {*}$__ca] [sta::worst_slack -min {*}$__ca]]
  }
}
lappend __o corners $__cs
# Same-clock edge-triggered setup paths only. find_clk_min_period
# has no scene selector. Do not change the session's active scene.
set __views [list $__corner]
if {[llength $__cs]} { set __views $::flow_corners }
set __cl {}
set __setup {}
foreach __clk [all_clocks] {
  set __index [llength $__cl]
  lappend __cl [list [get_name $__clk] [expr {[$__clk period] * 1e9}] [$__clk is_generated] \
                  [$__clk is_virtual]]
  if {[$__clk is_virtual]} continue
  set __launch [all_registers -clock $__clk -edge_triggered -output_pins]
  set __capture [all_registers -clock $__clk -edge_triggered -data_pins]
  if {![llength $__launch] || ![llength $__capture]} continue
  foreach __view $__views {
    set __args {}
    if {[llength $__cs]} { set __args [::flow_check_type_args $__view] }
    set __worst {}
    # Registers behind a clock mux are on several clocks, and each group's worst
    # path can then be one between clocks. Ask again from the clock itself.
    foreach __from [list $__launch $__clk] {
      foreach __end [find_timing_paths -path_delay max -from $__from -to $__capture \
                     -group_path_count 1 -sort_by_slack {*}$__args] {
        if {![$__end is_check] || [$__end check_role] ne "setup"} continue
        if {[get_property $__end startpoint_clock] ne $__clk ||
            [get_property $__end endpoint_clock] ne $__clk} continue
        if {$__from eq $__clk && [get_property $__end startpoint] ni $__launch} continue
        set __slack [expr {[$__end slack] * 1e9}]
        if {$__worst eq "" || $__slack < $__worst} { set __worst $__slack }
      }
      if {$__worst ne ""} break
    }
    if {$__worst ne ""} { lappend __setup [list $__index $__view $__worst] }
  }
}
lappend __o clocks $__cl clock_setup $__setup
set __o
"""


@contextlib.contextmanager
def loop_cuts(s, design):
    """The design's timing-loop cuts (#44) applied for the body, connected again after it, error or not (nothing
    for a design without ``timing_loop_cuts``)."""
    if not getattr(design, "timing_loop_cuts", None):
        yield
        return
    s.run("::flow_cut_loops")
    try:
        yield
    finally:
        s.run("::flow_restore_loops")


def to_file(s, path: str, cmd: str):
    """Run an STA report command with its output redirected to ``path``; the result (rc) says if it failed."""
    script = (f"sta::redirect_file_begin {q(path)}\n"
              f"set ::__rc [catch {{{cmd}}} ::__msg]\n"
              "sta::redirect_file_end\n"
              "if {$::__rc} { error $::__msg }")
    return output.run(s, script, path, check=False)


def power(s, corner: str | None = None) -> str:
    """``report_power`` output. A session with several corners needs ``corner``."""
    return s.run(f"report_power -scene {q(corner)}" if corner else "report_power").output


def ppa_values(s, corner: str):
    """Areas, cells, core, the slacks at ``corner``, every corner's and the clocks (PPA_TCL), parsed."""
    return tcl_parse(s.value(f"set __corner {q(corner)}\n{PPA_TCL}"))


def evaluated_clocks(s) -> list[dict]:
    """Every clock as the evaluated SDC left it: ``{name, period_ns, sources: [{name, port}]}`` (no sources: a
    virtual clock). The period is OpenSTA's own, in seconds, so it does not depend on the Liberty's time unit;
    a Tcl variable the SDC sets but no ``create_clock`` uses changes nothing here. (Runs at global level: its
    variables keep clear of the session's own ``::__src``.)"""
    from ..tcl import tcl_words
    w = tcl_words(s.value("""
set __ck_o {}
foreach __ck [all_clocks] {
  set __ck_pins [get_property $__ck sources]
  lappend __ck_o [get_name $__ck] [$__ck period] [llength $__ck_pins]
  foreach __ck_pin $__ck_pins { lappend __ck_o [get_full_name $__ck_pin] [get_property $__ck_pin is_port] }
}
set __ck_o
"""))
    clocks, i = [], 0
    while i + 3 <= len(w):
        name, period, n = w[i], float(w[i + 1]), int(w[i + 2])
        src = [{"name": w[i + 3 + 2 * k], "port": w[i + 4 + 2 * k] in ("1", "true")} for k in range(n)]
        clocks.append({"name": name, "period_ns": round(period * 1e9, 6), "sources": src})
        i += 3 + 2 * n
    return clocks


def clock_source_ports(s) -> list[str]:
    """Top-level source ports of the evaluated clocks, excluding virtual clocks
    and clocks sourced on internal pins. Names and periods may differ between
    implementation and signoff; the port set must remain the same.
    """
    from ..tcl import tcl_words
    return tcl_words(s.value("""
set __ports {}
foreach __clock [all_clocks] {
  foreach __pin [get_property $__clock sources] {
    if {[get_property $__pin is_port]} { lappend __ports [get_full_name $__pin] }
  }
}
lsort -unique $__ports
"""))
