"""Tcl generators. Pure functions: inputs in, Tcl text out."""
from __future__ import annotations

import re

from ...design import Design, Group, pin_settings
from ...pdk import Pdk
from ...power_domains import resolve as resolve_power
from . import power_domains as domain_tcl
from .tclquote import q, qe, qlist, tcl_parse, tcl_words  # noqa: F401 (re-exported)


def require_files(files) -> str:
    return "\n".join(f"if {{![file exists {q(f)}]}} {{ error {q('missing input file: ' + f)} }}" for f in files)


# The SDC commands that constrain something, watched while an SDC is read (#738).
SDC_COMMANDS = {
    "clock": ("create_clock", "create_generated_clock", "set_clock_uncertainty", "set_clock_latency",
              "set_clock_transition", "set_propagated_clock", "set_clock_gating_check", "set_clock_sense"),
    "exception": ("set_false_path", "set_multicycle_path", "set_max_delay", "set_min_delay", "set_clock_groups",
                  "set_disable_timing", "set_case_analysis", "set_logic_zero", "set_logic_one", "set_logic_dc",
                  "group_path", "set_data_check", "set_max_time_borrow"),
    "io": ("set_input_delay", "set_output_delay", "set_input_transition", "set_drive", "set_driving_cell", "set_load"),
    "limit": ("set_max_transition", "set_max_capacitance", "set_max_fanout", "set_min_pulse_width"),
}

SDC_WATCH = r"""
# What each SDC command matched (#738). OpenSTA drops a path exception whose objects are gone and only warns.
# ::flow_sdc_log holds {command text {option count names} ...} in reading order. The markers on the output tell
# which command a warning belongs to: its objects are looked up before ENTER, its own checks come before LEAVE.
set ::flow_sdc_commands {@COMMANDS@}
set ::flow_sdc_log {}
set ::flow_sdc_depth 0
proc ::flow_sdc_watch {on} {
  if {$on} { set ::flow_sdc_log {}; set ::flow_sdc_depth 0 }
  foreach c $::flow_sdc_commands {
    if {[info commands ::$c] eq {}} continue
    trace [expr {$on ? "add" : "remove"}] execution ::$c {enter leave} ::flow_sdc_seen
  }
}
proc ::flow_sdc_seen {words args} {
  if {[lindex $args end] eq "leave"} {
    if {[incr ::flow_sdc_depth -1] == 0} { puts "SIPATH_SDC_LEAVE [llength $::flow_sdc_log]" }
    return
  }
  if {[incr ::flow_sdc_depth] > 1} return
  if {[catch {::flow_sdc_entry $words} entry]} { set entry [list [lindex $words 0] {}] }
  lappend ::flow_sdc_log $entry
  puts "SIPATH_SDC_ENTER [llength $::flow_sdc_log]"
}
proc ::flow_sdc_entry {words} {
  set name [namespace tail [lindex $words 0]]
  # the innermost command that was written, before substitution
  set text {}
  for {set i [info frame]} {$i > 0} {incr i -1} {
    set f [info frame $i]
    if {![dict exists $f cmd]} continue
    set text [dict get $f cmd]
    if {[string first $name $text] >= 0 && ![string match "*::flow_sdc_*" $text]} break
    set text {}
  }
  regsub -all {\s*\\?\n\s*} [string trim $text] { } text
  set out [list $name $text]
  set option {}
  foreach w [lrange $words 1 end] {
    if {[regexp {^-[a-z_]+$} $w]} { set option $w; continue }
    set names {}
    set objects 1
    foreach o $w {
      if {![regexp {^_[0-9a-f]+_p_\w+$} $o]} { set objects 0; break }
      if {[llength $names] < 1000} { lappend names [::flow_sdc_name $o] }
    }
    if {$objects && $option ni {-name -comment}} { lappend out [list $option [llength $w] $names] }
    set option {}
  }
  return $out
}
proc ::flow_sdc_name {object} {
  if {![catch {get_full_name $object} name] || ![catch {get_name $object} name]} { return $name }
  return $object
}
""".replace("@COMMANDS@", " ".join(c for kind in SDC_COMMANDS.values() for c in kind))


def read_sdc(sdc: str) -> str:
    """Read an SDC and note what each of its commands matches (SDC_WATCH; a script replayed outside a flow session
    has no such helper and only reads it)."""
    return ("puts SIPATH_SDC_BEGIN\ncatch {::flow_sdc_watch 1}\n"
            f"try {{\nread_sdc {q(sdc)}\n}} finally {{ catch {{::flow_sdc_watch 0}} }}\nputs SIPATH_SDC_END")


HELPERS = SDC_WATCH + r"""
# Timing-loop cuts (#44): the design's timing_loop_cuts pins (::flow_loop_cuts,
# set by the timing setup) lifted from their nets while timing runs, so OpenSTA
# sees no loop there (set_disable_timing does not move where it breaks one).
# A temporary, timing-disabled copy of the receiver keeps its actual corner-specific pin load
# on the net. The design's explicit wire loads and SPEF annotations stay untouched.
# ::flow_restore_loops connects them again; nested cuts count. Every caller
# wraps: ::flow_cut_loops; try {...} finally {::flow_restore_loops}.
if {![info exists ::flow_loop_cuts]} { set ::flow_loop_cuts {} }
if {![info exists ::flow_cut_depth]} { set ::flow_cut_depth 0; set ::flow_cut_state {} }
# a dont_touch instance or net refuses the edit (ODB-0370): lifted for it alone
proc ::flow_loop_pin_edit {cmd p name} {
  set block [ord::get_db_block]
  set held {}
  foreach o [list [$block findInst [file dirname $p]] [$block findNet $name]] {
    if {$o ne "NULL" && [$o isDoNotTouch]} { $o setDoNotTouch 0; lappend held $o }
  }
  set rc [catch {$cmd $name [get_pins $p]} msg]
  foreach o $held { $o setDoNotTouch 1 }
  if {$rc} { error $msg }
}
proc ::flow_cut_loops {} {
  if {[llength $::flow_loop_cuts] == 0 || [incr ::flow_cut_depth] > 1} { return }
  set ::flow_cut_state {}
  # a failure part way connects the pins already lifted again before it is raised
  if {[catch {
    set block [ord::get_db_block]
    set index 0
    foreach p $::flow_loop_cuts {
      set pin [get_pins -quiet $p]
      if {[llength $pin] != 1} { error "timing_loop_cuts: no pin $p" }
      set net [get_nets -quiet -of_objects $pin]
      if {[llength $net] == 0} { continue }
      set name [get_full_name $net]
      set receiver [$block findInst [file dirname $p]]
      while {1} {
        set proxy_name "__sipath_loop_load_[incr index]"
        if {[$block findInst $proxy_name] eq "NULL"} break
      }
      set proxy [odb::dbInst_create $block [$receiver getMaster] $proxy_name]
      if {$proxy eq "NULL"} { error "timing_loop_cuts: could not create load for $p" }
      lappend ::flow_cut_state [list $p $name $proxy_name]
      $proxy setOrient [$receiver getOrient]
      $proxy setLocation {*}[$receiver getLocation]
      $proxy setPlacementStatus [$receiver getPlacementStatus]
      ::flow_loop_pin_edit connect_pin "$proxy_name/[file tail $p]" $name
      set_disable_timing [get_cells $proxy_name]
      $proxy setDoNotTouch 1
      ::flow_loop_pin_edit disconnect_pin $p $name
    }
  } msg]} {
    ::flow_restore_loops
    error $msg
  }
}
proc ::flow_restore_loops {} {
  if {$::flow_cut_depth == 0 || [incr ::flow_cut_depth -1] > 0} { return }
  set lost {}
  foreach c $::flow_cut_state {
    lassign $c p name proxy_name
    set proxy [[ord::get_db_block] findInst $proxy_name]
    if {$proxy ne "NULL"} {
      $proxy setDoNotTouch 0
      set pin "$proxy_name/[file tail $p]"
      set net [[$proxy findITerm [file tail $p]] getNet]
      if {$net ne "NULL"} { ::flow_loop_pin_edit disconnect_pin $pin [$net getName] }
      odb::dbInst_destroy $proxy
    }
    if {[llength [get_nets -quiet $name]] == 0} { lappend lost "$p ($name)"; continue }
    set receiver [[ord::get_db_block] findInst [file dirname $p]]
    if {[[$receiver findITerm [file tail $p]] getNet] eq "NULL"} {
      ::flow_loop_pin_edit connect_pin $p $name
    }
  }
  set ::flow_cut_state {}
  if {[llength $lost]} { error "timing_loop_cuts: the nets of $lost were removed while cut; the pins stay unconnected" }
}
# Corners. OpenSTA 26Q4 has scenes only: Liberty files are read once and each
# scene names its files (define_scene, read_spef -scene). 26Q3 still has
# define_corners, read_liberty -corner and read_spef -corner. These procs use
# whichever the build has.
proc ::flow_sta_scenes {} { expr {[llength [info commands ::define_corners]] == 0} }
# spec: corner name, then its Liberty files, for each corner; typical: the
# corner whose first library CTS resolves dummy loads from (CTS-0118)
proc ::flow_load_corners {spec typical} {
  set ::flow_corners {}
  foreach {c libs} $spec { lappend ::flow_corners $c }
  if {[llength $::flow_corners] == 1} {
    foreach f [lindex $spec 1] { read_liberty $f }
    return
  }
  set first [lindex [dict get $spec $typical] 0]
  if {[::flow_sta_scenes]} {
    set seen {}
    foreach f [concat [dict get $spec $typical] {*}[dict values $spec]] {
      if {$f in $seen} continue
      read_liberty $f
      lappend seen $f
      if {$f eq $first} { set ::flow_cts_library [get_name [lindex [get_libs *] end]] }
    }
    foreach {c libs} $spec { define_scene $c -liberty $libs }
  } else {
    define_corners {*}$::flow_corners
    foreach {c libs} $spec {
      foreach f $libs {
        read_liberty -corner $c $f
        if {$c eq $typical && $f eq $first} { set ::flow_cts_library [get_name [lindex [get_libs *] end]] }
      }
    }
  }
}
# a SPEF into one corner (into the only one when there is one)
proc ::flow_corner_args {corner} {
  if {![info exists ::flow_corners] || [llength $::flow_corners] < 2} { return {} }
  return [list [expr {[::flow_sta_scenes] ? "-scene" : "-corner"}] $corner]
}
proc ::flow_check_type_args {corner} {
  # Multi-view report_check_types takes a list on scene-only builds.
  if {[::flow_sta_scenes]} { return [list -scenes [list $corner]] }
  return [::flow_corner_args $corner]
}
proc ::flow_read_spef {corner file} {
  read_spef {*}[::flow_corner_args $corner] $file
}
proc ::flow_report_annotation {corner path} {
  if {[::flow_sta_scenes]} {
    if {[llength $::flow_corners] > 1} { set_scene $corner }
    report_parasitic_annotation -report_unannotated > $path
  } elseif {![llength [info commands sta::cmd_corner]]} {
    # define_corners over scenes (OpenROAD 26Q3, the tutorial's, #170): each corner is a scene, its SPEF read
    # with -corner (a -name read is reported, but the corner's timing ignores it). Select the corner's scene for
    # the report, then the command scene the session had.
    set previous [sta::cmd_scene]
    if {[llength $::flow_corners] > 1} { set_scene $corner }
    try { report_parasitic_annotation -report_unannotated > $path } finally { sta::set_cmd_scene $previous }
  } else {
    set selected [sta::cmd_corner]
    if {[llength $::flow_corners] > 1} { set selected [sta::find_corner $corner] }
    sta::redirect_file_begin $path
    try { sta::report_parasitic_annotation_cmd 1 $selected } finally { sta::redirect_file_end }
  }
}
proc ::flow_metrics {} {
  set block [ord::get_db_block]
  set m [dict create]
  dict set m insts [llength [$block getInsts]]
  set logic 0  ;# without fill, decap (CORE_SPACER), well-tap and endcap cells: a fill or decap swap moves no limit
  foreach inst [$block getInsts] {
    set t [[$inst getMaster] getType]
    if {$t ni {CORE_SPACER CORE_WELLTAP} && ![string match "ENDCAP*" $t]} { incr logic }
  }
  dict set m logic_insts $logic
  foreach {k cmd} {wns {sta::worst_slack -max} tns {sta::total_negative_slack -max} whs {sta::worst_slack -min}} {
    if {[catch {set v [eval $cmd]}]} { set v nan }
    dict set m $k $v
  }
  if {[info exists ::flow_corners] && [llength $::flow_corners] > 1} {
    foreach c $::flow_corners {
      foreach {k mm} {wns -max whs -min} {
        dict set m ${k}_$c [sta::worst_slack $mm {*}[::flow_corner_args $c]]
      }
    }
  }
  set hp 0
  foreach net [$block getNets] {
    set st [$net getSigType]
    if {$st eq "POWER" || $st eq "GROUND"} continue
    set xs {}; set ys {}
    foreach it [$net getITerms] { set a [$it getAvgXY]; if {[lindex $a 0]} { lappend xs [lindex $a 1]; lappend ys [lindex $a 2] } }
    foreach bt [$net getBTerms] { set a [$bt getFirstPinLocation]; if {[lindex $a 0]} { lappend xs [lindex $a 1]; lappend ys [lindex $a 2] } }
    if {[llength $xs] > 1} {
      set xs [lsort -integer $xs]; set ys [lsort -integer $ys]
      set hp [expr {$hp + [lindex $xs end] - [lindex $xs 0] + [lindex $ys end] - [lindex $ys 0]}]
    }
  }
  dict set m hpwl_um [expr {double($hp) / [$block getDbUnitsPerMicron]}]
  set area 0
  foreach inst [$block getInsts] {
    set mst [$inst getMaster]
    if {[$mst getType] eq "CORE" || [string match "CORE_*" [$mst getType]]} {
      if {[$mst getType] in {CORE_SPACER CORE_WELLTAP CORE_ANTENNACELL}} continue
      set area [expr {$area + double([$mst getWidth]) * [$mst getHeight]}]
    }
  }
  set core [$block getCoreArea]
  set carea [expr {double([$core dx]) * [$core dy]}]
  dict set m std_util [expr {$carea > 0 ? $area / $carea : 0}]
  set dbu [$block getDbUnitsPerMicron]
  dict set m cell_area_um2 [expr {$area / (double($dbu) * $dbu)}]
  return $m
}
proc ::flow_flag {key} {
  set p [odb::dbBoolProperty_find [ord::get_db_block] $key]
  expr {$p ne "NULL" && [$p getValue]}
}
proc ::flow_set_flag {key} {
  set b [ord::get_db_block]
  set p [odb::dbBoolProperty_find $b $key]
  if {$p eq "NULL"} { odb::dbBoolProperty_create $b $key 1 } else { $p setValue 1 }
}
proc ::flow_timing_prep {} {
  # parasitics for checkpoint metrics: placement estimate unless SPEF was read
  # (or a global-only route left its own estimate)
  if {[::flow_flag flow_post_cts]} { set_propagated_clock [all_clocks] }
  if {[info exists ::flow_grt_parasitics]} { return global_routing }
  if {![info exists ::flow_spef_loaded]} {
    if {[[ord::get_db_block] getRows] ne {}} { estimate_parasitics -placement }
    return placement
  }
  return rcx
}
proc ::flow_supply_pin_data {inst_name} {
  # supply pins of a macro: {pin net {layer x0 y0 x1 y1 ...master coords}} and
  # the special shapes of each such net {net {layer x0 y0 x1 y1} ...}
  set inst [::flow_inst $inst_name]
  set pins {}; set nets {}
  foreach it [$inst getITerms] {
    set mt [$it getMTerm]
    if {[$mt getSigType] ni {POWER GROUND}} continue
    set net [$it getNet]
    set nname [expr {$net eq "NULL" ? "-" : [$net getName]}]
    set shapes {}
    foreach mp [$mt getMPins] { foreach g [$mp getGeometry] {
      set l [$g getTechLayer]; if {$l eq "NULL"} continue
      lappend shapes [list [$l getName] [$g xMin] [$g yMin] [$g xMax] [$g yMax]]
    } }
    lappend pins [list [$mt getName] $nname $shapes]
    if {$net ne "NULL" && ![dict exists $nets $nname]} {
      set boxes {}
      foreach sw [$net getSWires] { foreach b [$sw getWires] {
        if {[$b isVia]} {
          # via: its bbox on its bottom and top metal (getViaBoxes is not usable from Tcl)
          set v [$b getTechVia]; if {$v eq "NULL"} { set v [$b getBlockVia] }
          foreach l [list [$v getBottomLayer] [$v getTopLayer]] {
            lappend boxes [list [$l getName] [$b xMin] [$b yMin] [$b xMax] [$b yMax]] }
        } else { lappend boxes [list [[$b getTechLayer] getName] [$b xMin] [$b yMin] [$b xMax] [$b yMax]] }
      } }
      dict set nets $nname $boxes
    }
  }
  set m [$inst getMaster]; set bb [$inst getBBox]
  return [list [$inst getOrient] [$bb xMin] [$bb yMin] [$bb xMax] [$bb yMax] [$m getWidth] [$m getHeight] $pins $nets]
}
proc ::flow_find_inst {name} {
  # NULL when there is none. The database keeps a bus register's or an escaped
  # Verilog name (result[0]_reg, \bank[0].u_ram) with its brackets escaped;
  # STA reports print them plain
  set inst [[ord::get_db_block] findInst $name]
  if {$inst eq "NULL"} { set inst [[ord::get_db_block] findInst [string map {[ \\[ ] \\]} $name]] }
  return $inst
}
proc ::flow_inst {name} {
  set inst [::flow_find_inst $name]
  if {$inst eq "NULL"} { error "no instance $name" }
  return $inst
}
proc ::flow_inst_pattern {name} {
  # Quote the resolved database name for the global-connection regular expression.
  set escaped [regsub -all {[][\\.^$*+?(){}|]} [[::flow_inst $name] getName] {\\&}]
  return "^${escaped}\$"
}
# a net's wire as unordered: builds that still track wire order (26Q3) need it after a wire is rewritten; 26Q4's
# dbNet has no setWireOrdered, and nothing to reset
proc ::flow_wire_unordered {net} {
  if {[catch {$net setWireOrdered 0} e] && ![string match {Invalid method*} $e]} { error $e }
}
proc ::flow_net {name} {
  set net [[ord::get_db_block] findNet $name]
  if {$net eq "NULL"} { set net [[ord::get_db_block] findNet [string map {[ \\[ ] \\]} $name]] }
  if {$net eq "NULL"} { error "no net $name" }
  return $net
}
proc ::flow_swire_signature {names} {
  set sig {}
  foreach n $names {
    set net [::flow_net $n]
    set boxes {}
    foreach sw [$net getSWires] { foreach b [$sw getWires] {
      if {[$b isVia]} {
        set v [$b getTechVia]; if {$v eq "NULL"} { set v [$b getBlockVia] }
        lappend boxes [list via [$v getName] [$b xMin] [$b yMin] [$b xMax] [$b yMax]]
      } else {
        lappend boxes [list [[$b getTechLayer] getName] [$b xMin] [$b yMin] [$b xMax] [$b yMax]]
      }
    } }
    lappend sig [list $n [$net isSpecial] [$net isDoNotTouch] [expr {[$net getWire] ne "NULL"}] [lsort $boxes]]
  }
  return $sig
}
"""


def design_lefs(pdk: Pdk, d: Design) -> list[str]:
    """Load each library once, even if several instances share a macro master."""
    return list(dict.fromkeys([pdk.tech_lef, *pdk.cell_lefs, *d.extra_lefs, *(m.lef for m in d.macros)]))


def described(pdk: Pdk, d: Design) -> tuple[list[str], list[str]]:
    """(Liberty files of the typical corner, LEF files) that describe the design's cells, macros and pads."""
    return corner_libs(pdk, d, pdk.typical().name), design_lefs(pdk, d)


def corner_libs(pdk: Pdk, d: Design, corner: str) -> list[str]:
    cs = [c for c in pdk.signoff_corners() if c.name == corner]
    libs = [c.liberty for c in cs] + list(d.extra_libs)
    process = cs[0].process if cs else corner
    # the pads' own timing models (PDK io.liberty), for the pad masters the design uses
    for master in sorted({p.master for p in d.pads} & set(pdk.io_libs)):
        by = pdk.io_libs[master]
        key = corner if corner in by else process if process in by else None
        if key is None:
            raise ValueError(f"pad {master}: no Liberty for corner {corner} (process {process})")
        if by[key] not in libs:
            libs.append(by[key])
    for m in d.macros:
        if isinstance(m.lib, dict):  # keyed by corner name or by process (ss/tt/ff)
            key = corner if corner in m.lib else process
            if key not in m.lib:
                raise ValueError(f"macro {m.inst}: no Liberty for corner {corner} (process {process})")
            libs.append(m.lib[key])
        elif m.lib:
            libs.append(m.lib)
    return list(dict.fromkeys(libs))


def _read_libs(pdk: Pdk, d: Design, corners=None) -> list[str]:
    """The corners and their Liberty files (``::flow_load_corners``: scenes on
    26Q4, define_corners on 26Q3); sets ``::flow_corners``. Needs HELPERS."""
    corners = corners or pdk.analysis_corners()
    spec = " ".join(f"{q(c.name)} {qlist(corner_libs(pdk, d, c.name))}" for c in corners)
    names = [c.name for c in corners]
    typ = pdk.typical().name if pdk.typical().name in names else names[0]
    return [f"::flow_load_corners {{{spec}}} {q(typ)}"]


def _all_libs(pdk: Pdk, d: Design, corners=None) -> list[str]:
    return sorted({f for c in (corners or pdk.analysis_corners()) for f in corner_libs(pdk, d, c.name)})


def load_root(pdk: Pdk, d: Design, netlist: str | None = None) -> str:
    """The design from its netlist (``netlist``: e.g. the synth step's output)."""
    netlist = netlist or d.netlist
    lefs = design_lefs(pdk, d)
    files = lefs + _all_libs(pdk, d) + [netlist, d.sdc] + ([d.floorplan_def] if d.floorplan_def else [])
    out = [require_files(files)]
    out += [f"read_lef {q(f)}" for f in lefs]
    out += _read_libs(pdk, d)
    out += [f"read_verilog {q(netlist)}", f"link_design {d.top}"]
    out.append(_timing_setup(pdk, d))
    return "\n".join(out)


def load_checkpoint(pdk: Pdk, d: Design, odb: str, corners=None) -> str:
    """A checkpoint with the analysis corners (``corners``: these alone, e.g. one)."""
    out = [require_files([odb, *_all_libs(pdk, d, corners), d.sdc]), f"read_db {q(odb)}"]
    out += _read_libs(pdk, d, corners)
    out.append(_timing_setup(pdk, d, corners))
    out.append("if {[::flow_flag flow_post_cts]} { set_propagated_clock [all_clocks] }")
    return "\n".join(out)


def load_layout(pdk: Pdk, d: Design) -> str:
    """Another flow's routed database (``d.layout``) with the analysis corners; it is past CTS, so the
    clocks are propagated from here on (the flag later steps read)."""
    return "\n".join([load_checkpoint(pdk, d, d.layout), "::flow_set_flag flow_post_cts",
                      "set_propagated_clock [all_clocks]"])


def _clamp_wire_rc(script: str, pdk: Pdk, d: Design | None) -> str:
    """A ``set_wire_rc -layer`` above the design's top routing layer (e.g. the
    clock on the top metal while an embedded macro stops below it) uses the
    design's top layer instead."""
    if d is None or not d.max_route_layer or d.max_route_layer not in pdk.layers:
        return script
    top = pdk.layer_index(d.max_route_layer)
    out = []
    for ln in script.splitlines():
        w = ln.split()
        if w[:1] == ["set_wire_rc"] and "-layer" in w:
            i = w.index("-layer") + 1
            if i < len(w) and w[i] in pdk.layers and pdk.layer_index(w[i]) > top:
                w[i] = d.max_route_layer
                ln = " ".join(w)
        out.append(ln)
    return "\n".join(out)


def rc_setup(pdk: Pdk, d: Design | None = None, corners=None) -> str:
    """Estimation RC: each corner's own script (scaled from its tech LEF when
    the PDK gives one), the PDK's otherwise."""
    corners = corners or pdk.analysis_corners()
    if len(corners) == 1:
        return _clamp_wire_rc(corners[0].rc_script or pdk.rc_script, pdk, d)
    out = []
    for c in corners:
        lines = [ln for ln in _clamp_wire_rc(c.rc_script or pdk.rc_script, pdk, d).splitlines() if ln.strip()]
        out += [f"{ln} -corner {c.name}" for ln in lines]
    return "\n".join(out)


def constraints_setup(pdk: Pdk, d: Design, library_slew: bool = False) -> list[str]:
    """The PDK's design rules and default boundary conditions, applied before
    the design SDC so that the SDC can override any of them. The boundary
    defaults (driving cell, output load) model on-chip neighbours of an
    embedded block, so they apply in macro mode only: a die's ports are bond
    pads, driven and loaded from the board. ``library_slew``: no PDK
    max_transition, so the Liberty limits judge slew."""
    c = dict(pdk.constraints or {})
    if library_slew:
        c.pop("max_transition", None)
    if d.mode != "macro":
        c.pop("driving_cell", None)
        c.pop("output_load", None)
    out = []
    for key, cmd in (("max_transition", "set_max_transition"), ("max_fanout", "set_max_fanout"),
                     ("max_capacitance", "set_max_capacitance")):
        if c.get(key) is not None:
            out.append(f"{cmd} {c[key]} [current_design]")
    clocks = set(d.clock_ports)
    if c.get("driving_cell"):
        cell, pin = c["driving_cell"]
        out.append(f"set ::flow_in {{}}\nforeach p [all_inputs] {{ if {{[get_name $p] ni {qlist(sorted(clocks))}}} "
                   f"{{ lappend ::flow_in $p }} }}\n"
                   f"if {{[llength $::flow_in]}} {{ set_driving_cell -lib_cell {cell} -pin {pin} $::flow_in }}")
    if c.get("output_load") is not None:
        out.append(f"if {{[llength [all_outputs]]}} {{ set_load {c['output_load']} [all_outputs] }}")
    return out


def loop_cuts(script: str) -> str:
    """``script`` with the design's timing-loop cuts applied (#44), connected again after it, error or not
    (a no-op for a design without ``timing_loop_cuts``)."""
    on = "[llength [info commands ::flow_cut_loops]]"  # a script replayed outside a flow session has no helpers
    return (f"if {{{on}}} {{ ::flow_cut_loops }}\ntry {{\n{script}\n}} finally {{\n"
            f"if {{{on}}} {{ ::flow_restore_loops }}\n}}")


def _timing_setup(pdk: Pdk, d: Design, corners=None, *, sdc: str | None = None, library_slew: bool = False) -> str:
    out = [*constraints_setup(pdk, d, library_slew), read_sdc(sdc or d.sdc), rc_setup(pdk, d, corners),
           f"set ::flow_loop_cuts {qlist(list(getattr(d, 'timing_loop_cuts', None) or []))}"]
    if pdk.dont_use:
        out.append(f"set_dont_use {qlist(pdk.dont_use)}")
    # cells with known layout problems and the design's own exclusions: never chosen
    # by sizing, buffering or CTS (cells not in the loaded Liberty are skipped)
    excl = list(pdk.exclude) + list(getattr(d, "dont_use", []) or [])
    if excl:
        out.append(f"set ::flow_excluded 0\nforeach c {qlist(excl)} {{ foreach lc [get_lib_cells -quiet */$c] "
                   "{ set_dont_use $lc; incr ::flow_excluded } }")
    # Liberty cells with no LEF master (e.g. extra cells in corner libraries)
    # must never be chosen by sizing, buffering or CTS
    out.append("set ::flow_no_master 0\n"
               "foreach c [get_lib_cells */*] { if {[[ord::get_db] findMaster [get_name $c]] eq \"NULL\"} "
               "{ set_dont_use $c; incr ::flow_no_master } }")
    for n in d.analog_nets:
        out.append(f"set_dont_touch [get_nets {q(n)}]")
    # port-to-port feedthroughs (no cell pin, e.g. a harness's loopback ties)
    # stay plain wires: buffering them would place the buffers in the rows,
    # far from the boundary pins they join
    out.append("set ::flow_feedthroughs 0\n"
               "foreach __n [[ord::get_db_block] getNets] { if {![$__n isSpecial] && [llength [$__n getITerms]] == 0 "
               "&& [llength [$__n getBTerms]] >= 2} { $__n setDoNotTouch 1; incr ::flow_feedthroughs } }")
    return "\n".join(out)


def floorplan_from_def(pdk: Pdk, def_path: str) -> str:
    return f"read_def -floorplan_initialize {q(def_path)}\n{pdk.tracks_script}"


def floorplan_die(pdk: Pdk, d: Design) -> str:
    """Die and core from the die box and core margin, or (no die) from the
    target utilization and aspect ratio with the margin around the core."""
    insets, core = d.core_geometry(pdk.site)
    rules = d.row_rules or {}
    out = []
    for rect in rules.get("obstructions", []):
        dbu = " ".join(f"[ord::microns_to_dbu {v}]" for v in rect)
        out.append(f"odb::dbBlockage_create [ord::get_db_block] {dbu}")
    if core:
        bounds = f"-die_area {qlist(d.die)} -core_area {qlist(core)}"
    else:
        space = qlist(insets) if d.core_margins else f"{d.core_margin:g}"
        bounds = (f"-utilization {d.core_utilization * 100:g} -aspect_ratio {d.aspect_ratio:g} "
                  f"-core_space {space}")
    if intent := resolve_power(d, pdk):  # a region's rows are cut while the floorplan is made
        out.append(domain_tcl.region_tcl(intent))
    init = f"initialize_floorplan {bounds} -site {q(pdk.site)}"
    for key in ("additional_sites", "flip_sites"):
        if rules.get(key):
            init += f" -{key} {qlist(rules[key])}"
    return "\n".join([*out, init, pdk.tracks_script])


def place_pins(pdk: Pdk, random: bool = False, options=None) -> str:
    """Pins on the die edges (PDK pin layers): provisional at floorplan
    (``random``: cells not placed yet; this OpenROAD build dropped
    ``-random``, so the pins are spread by the placer's default), then again
    by the placed cells. Steps before placement (the macros step's
    congestion estimate) need pins with geometry."""
    if len(pdk.pin_layers) != 2:
        raise ValueError(f"PDK {pdk.name} has no route.pin_layers (horizontal, vertical) for automatic pins")
    h, v = pdk.pin_layers
    cfg = pin_settings(options)
    out = []
    for key, cmd, arg in (("length", "set_pin_length", "length"),
                          ("extension", "set_pin_length_extension", "extension"),
                          ("thickness", "set_pin_thick_multiplier", "multiplier")):
        if key in cfg:
            a, b = cfg[key]
            out.append(f"{cmd} -hor_{arg} {q(a)} -ver_{arg} {q(b)}")
    # Ordered groups and regions persist in ODB. Replaying them after GPL duplicates each group.
    for group in (cfg.get("groups", []) if random else []):
        out.append(f"set_io_pin_constraint -pin_names {qlist(group['pins'])} "
                   f"-region {q(group['region'])} -group -order")
    cmd = f"place_pins -hor_layers {h} -ver_layers {v}"
    for key in ("min_distance", "corner_avoidance"):
        if key in cfg:
            cmd += f" -{key} {q(cfg[key])}"
    if cfg.get("in_tracks"):
        cmd += " -min_distance_in_tracks"
    if cfg.get("annealing"):
        cmd += " -annealing"
    for region in cfg.get("exclude", []):
        cmd += f" -exclude {q(region)}"
    return "\n".join([*out, cmd])


def endcaps_and_taps(pdk: Pdk) -> str:
    """Endcaps left and right of every row and well taps, for the cells the PDK
    has (a library without them gets neither)."""
    out = []
    if pdk.endcap_cell:
        out.append(f"place_endcaps -left_edge {pdk.endcap_cell} -right_edge {pdk.endcap_cell}")
    if pdk.tap_cell:
        out.append(f"place_tapcells -master {pdk.tap_cell} -distance {pdk.tap_distance}")
    return "\n".join(out) or "# no endcap or tap cells in this PDK"


def global_connect(d: Design, pdk: Pdk) -> str:
    """Every supply pin on its net: the PDK's rules for all cells and each macro's own, or, with power domains, by
    the domain of each cell."""
    if intent := resolve_power(d, pdk):
        return domain_tcl.connect_tcl(intent)
    out = []
    for gp in pdk.power_pins:
        kind = {"power": " -power", "ground": " -ground"}.get(gp.get("kind", ""), "")
        out.append(f"add_global_connection -net {q(d.net(gp['net']))} -inst_pattern {{.*}} -pin_pattern {q(gp['pin'])}{kind}")
    for m in d.macros:
        for pat, net in m.supplies.items():
            net = d.net(net)
            kind = "-ground" if d.is_ground(net) else "-power"
            # a regular expression: the instance name matched literally (bank[0].u_ram)
            out.append(f"add_global_connection -net {q(net)} -inst_pattern [::flow_inst_pattern {q(m.inst)}] "
                       f"-pin_pattern {q(pat)} {kind}")
    out.append("global_connect")
    return "\n".join(out)


def pdn(d: Design, pdk: Pdk, straps: list | None = None, regions: str = "") -> str:
    """The power grid. ``straps``: the core straps to use instead of the
    design's (e.g. PDK defaults scaled to a small core); ``regions``: the
    grids of the power domains with rows of their own."""
    p = d.pdn
    p.check_grid(d, pdk)

    def pair(st):
        st.validate_pair()
        return ((f" -spacing {st.spacing}" if st.spacing is not None else "") +
                (f" -starts_with {st.starts_with}" if st.starts_with else ""))

    grid = "define_pdn_grid -name grid -voltage_domains CORE"
    if p.starts_with:
        grid += f" -starts_with {p.starts_with}"
    if p.pin_layers:
        grid += f" -pins {qlist(p.pin_layers)}"
    out = [global_connect(d, pdk),
           f"set_voltage_domain -name CORE -power {q(d.net('VDD'))} -ground {q(d.net('VSS'))}", grid]
    if p.enable_rails:
        out.append(f"add_pdn_stripe -grid grid -layer {p.rail_layer} -width {p.rail_width} -followpins")
    if p.rings:
        h, v = p.ring_layers
        pads = ""
        if p.ring_connect_to_pads:
            pads = " -connect_to_pads"
            if p.ring_pad_layers:
                pads += f" -connect_to_pad_layers {{{' '.join(p.ring_pad_layers)}}}"
        widths = qlist(p.ring_widths) if p.ring_widths else p.ring_width
        spaces = qlist(p.ring_spacings) if p.ring_spacings else p.ring_spacing
        offsets = p.ring_core_offset
        if p.ring_offsets:
            # The user specifies offsets in layer order. OpenROAD takes X then Y.
            out.append(f"set __ring_offsets {qlist(p.ring_offsets)}")
            out.append(f'if {{[[[ord::get_db_tech] findLayer {q(h)}] getDirection] eq "HORIZONTAL"}} '
                       '{ set __ring_offsets [lreverse $__ring_offsets] }')
            offsets = "$__ring_offsets"
        if p.allow_out_of_die:
            pads += " -allow_out_of_die"
        out.append(f"add_pdn_ring -grid grid -layers {{{h} {v}}} -widths {widths} -spacings {spaces} "
                   f"-core_offsets {offsets}{pads}")
    extent = p.extend_to or ("core_ring" if p.rings else "core")
    ext = "" if extent == "core" else f" -extend_to_{extent}"
    for s in (p.straps if straps is None else straps):
        out.append(f"add_pdn_stripe -grid grid -layer {s.layer} -width {s.width} -pitch {s.pitch} -offset {s.offset}{pair(s)}{ext}")
    for a, b in p.effective_connects(pdk):
        out.append(f"add_pdn_connect -grid grid -layers {{{a} {b}}}")
    for m in d.macros:
        g = q("mg_" + m.inst)
        if m.grid_starts_with not in (None, "POWER", "GROUND"):
            raise ValueError(f"invalid macro grid_starts_with: {m.grid_starts_with!r}")
        start = f" -starts_with {m.grid_starts_with}" if m.grid_starts_with else ""
        if m.grid_stripes is not None:  # explicit macro grid (straps over the macro)
            out.append(f"define_pdn_grid -name {g} -voltage_domains CORE -macro -instances [list [::flow_inst_pattern {q(m.inst)}]] "
                       f"-grid_over_pg_pins -halo {m.grid_halo}{start}")
            for st in m.grid_stripes:
                out.append(f"add_pdn_stripe -grid {g} -layer {st.layer} -width {st.width} -pitch {st.pitch} "
                           f"-offset {st.offset}{pair(st)}")
            for a, b in (m.grid_connects or []):
                out.append(f"add_pdn_connect -grid {g} -layers {{{a} {b}}}")
            continue
        connects = m.grid_connects if m.grid_connects is not None else p.macro_connects
        if not connects:
            continue  # no macro grid: supply pins stay logical (reported by physical())
        halo = qlist(p.macro_halo or [m.halo] * 4)
        out.append(f"define_pdn_grid -name {g} -voltage_domains CORE -macro "
                   f"-instances [list [::flow_inst_pattern {q(m.inst)}]] -halo {halo} -grid_over_boundary{start}")
        for a, b in connects:
            out.append(f"add_pdn_connect -grid {g} -layers {{{a} {b}}}")
    if regions:
        out.append(regions)
    generate = "pdngen" + (" -skip_trim" if p.skip_trim else "")
    if p.obstructions:
        out.extend(["set __pdn_obs {}", "try {"])
        for obs in p.obstructions:
            dbu = " ".join(f"[ord::microns_to_dbu {x}]" for x in obs["box"])
            out.append(f"lappend __pdn_obs [odb::dbObstruction_create [ord::get_db_block] "
                       f"[[ord::get_db_tech] findLayer {q(obs['layer'])}] {dbu}]")
        out.extend([generate, "} finally {", "foreach o $__pdn_obs { odb::dbObstruction_destroy $o }", "}"])
    else:
        out.append(generate)
    return "\n".join(out)


def fence(g: Group, box_dbu: tuple[int, int, int, int]) -> str:
    x0, y0, x1, y1 = box_dbu
    return f"""
set block [ord::get_db_block]
set r [odb::dbRegion_create $block {q(g.name)}]
if {{$r eq "NULL"}} {{ error {q("cannot create region " + g.name)} }}
odb::dbBox_create $r {x0} {y0} {x1} {y1}
$r setRegionType EXCLUSIVE
set grp [odb::dbGroup_create $r {q(g.name + '_grp')}]
set n 0
foreach inst [$block getInsts] {{
  if {{[string first {q(g.prefix)} [$inst getName]] == 0}} {{ $r addInst $inst; $grp addInst $inst; incr n }}
}}
if {{$n == 0}} {{ error {q(f"fence {g.name}: no instance matches prefix {g.prefix}")} }}
set n
"""


def cluster_group(g: Group) -> str:
    return f"""
set block [ord::get_db_block]
set grp [odb::dbGroup_create $block {q(g.name)}]
$grp setType PHYSICAL_CLUSTER
set n 0
foreach inst [$block getInsts] {{
  if {{[string first {q(g.prefix)} [$inst getName]] == 0}} {{ $grp addInst $inst; incr n }}
}}
if {{$n == 0}} {{ error {q(f"cluster {g.name}: no instance matches prefix {g.prefix}")} }}
set n
"""


def global_place(density: float, seed: int | None = None, timing_driven: bool = True,
                 keep_resize: bool = True, routability_driven: bool = False) -> str:
    flags = ["-timing_driven"] if timing_driven else []
    if routability_driven:
        flags.append("-routability_driven")
    if timing_driven and not keep_resize:
        flags.append("-keep_resize_below_overflow 0")
    flags += [f"-density {density}"]
    if seed is not None:
        flags.append(f"-random_seed {seed}")
    return f"global_placement {' '.join(flags)}"


def margins(pdk: Pdk | None, hold: str | None = None) -> str:
    """repair_timing slack margins from the PDK (setup, and hold for the
    given stage: ``hold_place`` or ``hold_route``)."""
    m = getattr(pdk, "repair_margins", None) or {}
    out = f" -setup_margin {m['setup']}" if m.get("setup") else ""
    if hold and m.get(hold):
        out += f" -hold_margin {m[hold]}"
    return out


def design_margins(pdk: Pdk | None) -> str:
    """repair_design slew/capacitance margins (percent) from the PDK: repair
    against estimated parasitics leaves room for the extracted ones."""
    m = getattr(pdk, "repair_margins", None) or {}
    return "".join(f" -{k}_margin {m[k]}" for k in ("slew", "cap") if m.get(k))


def fanout_headroom(pdk: Pdk | None, script: str) -> str:
    """``script`` (repair commands) with the fanout limit lowered by the PDK's ``repair_margins.fanout`` loads,
    the limit in effect (the PDK's or the design SDC's) put back after it, error or not (#190). Antenna repair
    after routing adds a diode, one more load, to a net; a net repaired to exactly the limit then failed max
    fanout at signoff (picorv32: a buf_8 repeater with 10 loads, the limit, and a diode). A no-op without the
    margin or without a finite fanout limit above it (without an SDC limit the query gives the Liberty's
    default_max_fanout: 8 on ihp-sg13g2)."""
    n = int((getattr(pdk, "repair_margins", None) or {}).get("fanout") or 0)
    if n <= 0:
        return script
    on = f"$::flow_fanout_limit > {n} && $::flow_fanout_limit < 1e6"
    return ("set ::flow_fanout_limit [sta::max_fanout_check_limit]\n"
            f"if {{{on}}} {{ set_max_fanout [expr {{$::flow_fanout_limit - {n}}}] [current_design] }}\n"
            f"try {{\n{script}\n}} finally {{\n"
            f"if {{{on}}} {{ set_max_fanout $::flow_fanout_limit [current_design] }}\n}}")


def repair_after_place(max_util: float | None = None, pdk: Pdk | None = None) -> str:
    util = f" -max_utilization {max_util}" if max_util else ""
    return loop_cuts("estimate_parasitics -placement\n" +  # before routing: a cut pin is routed once connected
                     fanout_headroom(pdk, f"repair_design{util}{design_margins(pdk)}\n"
                                          "repair_timing -setup -repair_tns 100" + margins(pdk) + util))


def detailed_place() -> str:
    return "detailed_placement\ncheck_placement -verbose"


def cts(pdk: Pdk, clk_nets: list[str], sink_clustering_size=None, sink_clustering_levels=None, distance_between_buffers=None,
        after_tree: str = "", max_slew=None, max_cap=None, dummy_loads: bool = True) -> str:
    # with several corner libraries loaded, this CTS build cannot resolve its
    # dummy-load cells (CTS-0118, even with -library), so dummy loads are off;
    # dummy_loads=False turns them off with one corner too (the cts step does, with a timing loop on the clock)
    single = "{}" if dummy_loads else "{-dont_use_dummy_load}"
    lib = ("[expr {[info exists ::flow_cts_library] ? "
           f"\"-library $::flow_cts_library -dont_use_dummy_load\" : {single}}}]")
    ndr = f" -apply_ndr {pdk.cts_apply_ndr}" if getattr(pdk, "cts_apply_ndr", "") else ""
    clustering = "".join(f" -{k} {int(v)}" for k, v in
                         (("sink_clustering_size", sink_clustering_size),
                          ("sink_clustering_levels", sink_clustering_levels)) if v is not None)
    if distance_between_buffers is not None:
        clustering += f" -distance_between_buffers {float(distance_between_buffers)}"
    # the characterization ceilings in SI units (s, F); OpenROAD reads both from the
    # Liberty unless both are given, so they go as a pair (cts step checks)
    char = (f"configure_cts_characterization -max_slew {float(max_slew) * 1e-9:.6g} "
            f"-max_cap {float(max_cap) * 1e-12:.6g}\n" if max_slew is not None and max_cap is not None else "")
    # -clk_nets is split on spaces: names go space-joined, not list-quoted ({gpio_in[0]})
    return (char + f"clock_tree_synthesis -root_buf {pdk.cts_root_buffer} -buf_list {qlist(pdk.cts_buffers)} "
            f"-clk_nets [join {qlist(clk_nets)} {{ }}] -sink_clustering_enable{clustering}{ndr} {{*}}{lib}\n"
            + (after_tree.rstrip() + "\n" if after_tree else "") +
            "set_propagated_clock [all_clocks]\n"
            "::flow_set_flag flow_post_cts\n"
            + loop_cuts("estimate_parasitics -placement\n"  # the tree itself is built connected (#42, #45)
                        "repair_timing -setup -hold -repair_tns 100" + margins(pdk, "hold_place")))


def filler(pdk: Pdk, cells: list[str] | None = None) -> str:
    """Fill the empty sites: ``cells`` (default the PDK's list, decaps first)."""
    return f"filler_placement {qlist(cells or pdk.fill_cells)}"


def routing_layers(d: Design, pdk: Pdk | None = None, margin: float = 0.0) -> str:
    """Routing layer range and global-route capacity adjustments (PDK values,
    overridden per layer by the design; ``margin`` raises every layer to at
    least that reduction)."""
    rng = f"{d.min_route_layer}-{d.max_route_layer}"
    clk = rng
    cmin = getattr(pdk, "clock_min_layer", "") if pdk else ""
    if cmin and cmin in pdk.layers and d.max_route_layer in pdk.layers:
        lo = max(pdk.layer_index(cmin), pdk.layer_index(d.min_route_layer))
        if lo <= pdk.layer_index(d.max_route_layer):  # clock nets from the PDK's clock layer up
            clk = f"{pdk.layers[lo]}-{d.max_route_layer}"
    if d.clock_min_layer is not None or d.clock_max_layer is not None:
        if pdk is None:
            raise ValueError("explicit clock bounds need a PDK")
        low, high = d.route_limits(pdk)
        clk = f"{low}-{high}"
    out = [f"set_routing_layers -signal {rng} -clock {clk}"]
    adj = dict(getattr(pdk, "layer_adjustments", {}) or {})
    adj.update(d.layer_adjustments)
    if margin:
        layers = list(pdk.layers) if pdk else []
        if d.min_route_layer in layers and d.max_route_layer in layers:
            for ly in layers[layers.index(d.min_route_layer):layers.index(d.max_route_layer) + 1]:
                adj[ly] = max(adj.get(ly, 0.0), margin)
    for ly, v in adj.items():
        out.append(f"set_global_routing_layer_adjustment {ly} {v}")
    return "\n".join(out)


def analog_ndr(d: Design) -> str:
    w = " ".join(f"{k} {v}" for k, v in d.analog_ndr["width"].items())
    s = " ".join(f"{k} {v}" for k, v in d.analog_ndr["spacing"].items())
    out = [f"create_ndr -name ANALOG -width {{{w}}} -spacing {{{s}}}"]
    for n in d.analog_nets:
        out.append(f"assign_ndr -ndr ANALOG -net {q(n)}")
        out.append(f"[::flow_net {q(n)}] setSigType ANALOG")
    return "\n".join(out)


def route_subset(nets: list[str], drc_report: str, iters: int = 20, congestion_report: str | None = None,
                 *, flags="") -> str:
    cong = f" -congestion_report_file {q(congestion_report)}" if congestion_report else ""
    return (ROUTE_NETS + f"::flow_route_nets {qlist(nets)}\n"
            f"global_route{flags}{cong}\n"
            f"detailed_route -droute_end_iter {iters} -output_drc {q(drc_report)}")


# The router's net list is given as database nets (grt::add_net_to_route):
# set_nets_to_route resolves names as STA patterns, which silently drops nets
# whose names carry escapes (Yosys bus bits like state\[0\]); a net repair
# later buffers then has no route and OpenROAD crashes.
ROUTE_NETS = """
proc ::flow_route_nets {names} {
  set block [ord::get_db_block]
  foreach n $names {
    set net [$block findNet $n]
    if {$net eq "NULL"} { error "flow_route_nets: no net named $n" }
    grt::add_net_to_route $net
  }
}
"""
# Include dangling/single-terminal nets: repair_design visits their drivers,
# and global-route buffering needs a router entry even when no wire is required.
DIGITAL_NETS = ROUTE_NETS + """
set ::flow_digital {}
foreach net [[ord::get_db_block] getNets] {
  if {[$net isSpecial] || [$net getSigType] in {POWER GROUND ANALOG}} continue
  lappend ::flow_digital [$net getName]
}
"""


def global_route_digital(congestion_report: str, flags=" -congestion_iterations 50") -> str:
    """Global route of every non-special signal net, with a congestion report."""
    return (DIGITAL_NETS + "::flow_route_nets $::flow_digital\n"
            f"global_route{flags} -congestion_report_file {q(congestion_report)}")


def detailed_route_only(drc_report: str, iters: int = 64) -> str:
    return f"detailed_route -droute_end_iter {iters} -output_drc {q(drc_report)}"


def route_digital(drc_report: str, iters: int = 64, guide: str | None = None,
                  *, flags=" -congestion_iterations 50") -> str:
    """Route every non-special signal net. Frozen (special) analog nets are
    not in the list, so the router only sees their shapes as obstacles."""
    g = f" -guide_file {q(guide)}" if guide else ""
    return (DIGITAL_NETS + "::flow_route_nets $::flow_digital\n"
            f"global_route{flags}{g}\n"
            f"detailed_route -droute_end_iter {iters} -output_drc {q(drc_report)}")


def spef_paths(pdk: Pdk, base: str) -> dict[str, str]:
    """SPEF file per corner. One extraction per distinct RCX rule file, shared
    by the corners that use it: the typical corner's goes to ``base``, the
    others to ``base`` with ``_<rc corner>`` before ``.spef``."""
    corners = pdk.signoff_corners()  # every corner's SPEF, for signoff STA
    root = base[:-5] if base.endswith(".spef") else base
    typ = pdk.typical()
    by_rule = {typ.rcx_rules: base}
    for c in corners:
        if c.rcx_rules not in by_rule:
            tag = c.rc if c.rc and c.rc != typ.rc else c.name
            by_rule[c.rcx_rules] = f"{root}_{tag}.spef"
    if len(set(by_rule.values())) != len(by_rule):
        raise ValueError("two RCX rule files would write the same SPEF; give the corners distinct rc names")
    return {c.name: by_rule[c.rcx_rules] for c in corners}


def rcx(pdk: Pdk, spef: str) -> str:
    """OpenRCX: one extraction per RCX rule file (of all corners), written
    once and read into every corner of the session that uses those rules."""
    corners = pdk.analysis_corners()
    every = pdk.signoff_corners()
    paths = spef_paths(pdk, spef)
    out = []
    for path in dict.fromkeys(paths.values()):
        users = [c for c in corners if paths[c.name] == path]
        rules = next(c for c in every if paths[c.name] == path).rcx_rules
        out += ["define_process_corner -ext_model_index 0 X",
                f"extract_parasitics -ext_model_file {q(rules)}",
                f"write_spef {q(path)}"]
        for c in users:
            out.append(f"::flow_read_spef {q(c.name)} {q(path)}")
    out.append("set ::flow_spef_loaded 1")
    return "\n".join(out)


def extract(pdk: Pdk, spef: str, def_out: str) -> str:
    return rcx(pdk, spef) + f"\nwrite_def {q(def_out)}"


def place_instance(name: str, x: int, y: int, orient: str, status: str = "FIRM") -> str:
    # FIRM/LOCKED instances cannot be moved; unfix, move, refix
    return (f"set i [::flow_inst {q(name)}]; $i setPlacementStatus PLACED; $i setOrient {orient}; "
            f"$i setLocation {x} {y}; $i setPlacementStatus {status}")
