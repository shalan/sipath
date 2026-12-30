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
# STA exposes the evaluated multicycle exception in its JSON path report.
# Only retain the clock edges and multiplier, never return the full paths
# over the session wire. Keep full precision for the slack itself.
proc ::flow_ppa_cycles {end clk} {
  set src [get_property $end startpoint_clock]
  set dst [get_property $end endpoint_clock]
  set period [$clk period]
  foreach c [list $src $dst] {
    if {$period <= 0 || [$c period] != $period ||
        ($c ne $clk && ![$c is_virtual]) || [llength [$c waveform]] != 2} {return unknown}
  }
  sta::redirect_string_begin
  set failed [catch {sta::report_path_ends [list $end]}]
  set report [sta::redirect_string_end]
  if {$failed || ![regexp {"source_clock_edge"\s*:\s*"(rise|fall)"} $report -> launch] ||
                 ![regexp {"target_clock_edge"\s*:\s*"(rise|fall)"} $report -> capture]} {return unknown}
  set n 1
  if {[string first {"multi_cycle_path"} $report] >= 0 &&
      ![regexp {"multi_cycle_path"\s*:\s*([0-9]+)\s*,} $report -> n]} {return unknown}
  # First strictly later capture edge, then n-1 additional periods.
  set fraction [expr {([$dst time $capture] - [$src time $launch]) / $period}]
  return [expr {$n + $fraction - ceil($fraction)}]
}

# The same window from the required time, for a path launched by one edge of
# src. Uncertainty and CRPR move it by far less than the whole cycles rounded.
proc ::flow_ppa_window {end src edge} {
  if {!([$end is_output_delay] || [$end is_gated_clock] ||
        ([$end is_check] && ![$end is_latch_check] && [$end check_role] in {setup recovery}))} {return unknown}
  set period [$src period]
  if {$period <= 0} {return unknown}
  set launch [$src time $edge]
  set fraction [expr {([[$end target_clk_edge] time] - $launch) / $period}]
  set first [expr {1 + $fraction - ceil($fraction)}]
  set capture [expr {[$end data_required_time] + [$end margin] - [$end target_clk_delay]}]
  return [expr {$first + round(($capture - $launch) / $period - $first)}]
}

proc ::flow_ppa_samples {clk single args} {
  set sources {}
  foreach pin [all_registers -clock $clk -edge_triggered -output_pins] {dict set sources $pin 1}
  set worst {}
  # From the clock's own edges, so that enables of clock gates and resets count
  # and a cross-clock path cannot win where registers sit behind a mux. Separate
  # edges, so a full-cycle path cannot hide a half-cycle one to the same pin.
  foreach src [expr {$single ? [all_clocks] : [list $clk]}] {
    foreach edge {rise fall} {
      set found {}
      foreach end [find_timing_paths -path_delay max -${edge}_from $src -group_path_count 10000000 {*}$args] {
        set reg [expr {([$end is_check] || [$end is_gated_clock]) && ![$end is_latch_check] &&
                       [dict exists $sources [get_property $end startpoint]] &&
                       [get_property $end startpoint_clock] eq $clk && [get_property $end endpoint_clock] eq $clk}]
        if {!$single && !$reg} continue
        if {[catch {::flow_ppa_window $end $src $edge} window]} {set window unknown}
        set key [list [expr {$reg ? "reg" : "io"}] $window]
        set slack [$end slack]
        if {![dict exists $found $key] || $slack < [lindex [dict get $found $key] 0]} {
          dict set found $key [list $slack $end]
        }
      }
      # One report per window: its run time grows with the design.
      dict for {key sample} $found {
        lassign $key kind window
        lassign $sample slack end
        if {$window ne "unknown" && ([catch {::flow_ppa_cycles $end $clk} cycles] || $cycles eq "unknown" ||
                                     abs($cycles - $window) > 1e-4)} {set window unknown}
        set slack [expr {$slack * 1e9}]
        set key [list $kind $window]
        if {![dict exists $worst $key] || $slack < [dict get $worst $key]} {dict set worst $key $slack}
      }
    }
  }
  return $worst
}

set __views [list $__corner]
if {[llength $__cs]} { set __views $::flow_corners }
set __cl {}
set __setup {}
set __real 0
foreach __clk [all_clocks] {if {![$__clk is_virtual]} {incr __real}}
try {
  sta::set_report_path_format json
  foreach __clk [all_clocks] {
    set __index [llength $__cl]
    lappend __cl [list [get_name $__clk] [expr {[$__clk period] * 1e9}] [$__clk is_generated] [$__clk is_virtual]]
    if {[$__clk is_virtual]} continue
    foreach __view $__views {
      set __args {}
      if {[llength $__cs]} { set __args [::flow_check_type_args $__view] }
      dict for {__key __slack} [::flow_ppa_samples $__clk [expr {$__real == 1}] {*}$__args] {
        lappend __setup [list $__index $__view $__slack {*}$__key]
      }
    }
  }
} finally {
  sta::set_report_path_format full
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


# Every clock as the evaluated SDC left it, as a flat Tcl list in ``__ck_o``. A generated clock has no period or
# waveform until its master is resolved, which reading the SDC does not do (its period read 0, #737).
CLOCKS_TCL = """
catch {sta::update_generated_clks}
set __ck_o {}
foreach __ck [all_clocks] {
  set __ck_pins [get_property $__ck sources]
  set __ck_wave [$__ck waveform]
  lappend __ck_o [get_name $__ck] [$__ck period] [$__ck is_generated] [$__ck is_virtual] \\
    [llength $__ck_wave] {*}$__ck_wave [llength $__ck_pins]
  foreach __ck_pin $__ck_pins { lappend __ck_o [get_full_name $__ck_pin] [get_property $__ck_pin is_port] }
}
"""


def parse_clocks(text: str) -> list[dict]:
    """CLOCKS_TCL's list: ``{name, period_ns, waveform_ns, sources: [{name, port}], virtual, generated}``."""
    from ..tcl import tcl_words
    words = iter(tcl_words(text))
    true = ("1", "true")
    ns = lambda s: float(f"{float(s) * 1e9:.6g}")  # noqa: E731 - a 32-bit float: 12.5 ns reads 12.499999
    clocks = []
    for name in words:
        period, generated, virtual = ns(next(words)), next(words) in true, next(words) in true
        wave = [ns(next(words)) for _ in range(int(next(words)))]
        sources = [{"name": next(words), "port": next(words) in true} for _ in range(int(next(words)))]
        clocks.append({"name": name, "period_ns": period, "waveform_ns": wave, "sources": sources,
                       "virtual": virtual, "generated": generated})
    return clocks


def evaluated_clocks(s) -> list[dict]:
    """Every clock as the evaluated SDC left it: ``{name, period_ns, sources: [{name, port}]}`` (no sources: a
    virtual clock). The period is OpenSTA's own, in seconds, so it does not depend on the Liberty's time unit;
    a Tcl variable the SDC sets but no ``create_clock`` uses changes nothing here. (Runs at global level: its
    variables keep clear of the session's own ``::__src``.)"""
    return [{k: c[k] for k in ("name", "period_ns", "sources")} for c in parse_clocks(s.value(CLOCKS_TCL + "set __ck_o"))]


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
