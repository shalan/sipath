"""Finishing: metal fill, the hardened-macro views, parasitics for the PPA summary."""
from __future__ import annotations

from ..tcl import q, qlist, tcl_parse, tcl_words


def _wide_wire_obstructions(names):
    """Give fill the routed edges of digital NDR segments, including propagated branches."""
    if not names:
        return ""
    return r"""
proc ::__fill_wide_wires {names} {
  set it [odb::new_dbWirePathItr]
  set path [odb::new_dbWirePath]
  set seg [odb::new_dbWirePathShape]
  try {
    foreach net [[ord::get_db_block] getNets] {
      set rule [$net getNonDefaultRule]
      if {$rule eq "NULL" || [$rule getName] ni $names} continue
      set wire [$net getWire]
      if {$wire eq "NULL"} continue
      odb::dbWirePathItr_begin $it $wire
      while {[odb::dbWirePathItr_getNextPath $it $path]} {
        while {[odb::dbWirePathItr_getNextShape $it $seg]} {
          set box [odb::dbWirePathShape_shape_get $seg]
          if {[$box isVia]} continue
          set layer [$box getTechLayer]
          set lr [$rule getLayerRule $layer]
          if {$lr ne "NULL" && [$lr getWidth] > [$layer getWidth]} {
            ::__fill_obstruct $layer [$box xMin] [$box yMin] [$box xMax] [$box yMax]
          }
        }
      }
    }
  } finally {
    odb::delete_dbWirePathShape $seg
    odb::delete_dbWirePath $path
    odb::delete_dbWirePathItr $it
  }
}
::__fill_wide_wires """ + qlist(names) + "\n"


def density_fill(s, rules: str, area: str = "", obstruct_unseen: bool = False, ndr_names=()):
    """``density_fill`` with a rules file (``area``: the -area option text, or empty). ``obstruct_unseen``:
    metal density_fill does not keep away from is a fill obstruction while it runs, removed after, whether
    or not it succeeds: the block pins' boxes, and the boxes of tech vias in special wires (it reads a
    special wire's via only as a block via; the analog router's special wires use the LEF's vias)."""
    if not obstruct_unseen:
        s.run(f"density_fill -rules {q(rules)}{area}")
        return
    s.run("set ::__fill_obs {}; set __b [ord::get_db_block]\n"
          "proc ::__fill_obstruct {l x0 y0 x1 y1} {\n"
          "  if {$l eq \"NULL\" || $l eq \"\" || [$l getType] ne \"ROUTING\"} return\n"
          "  set o [odb::dbObstruction_create [ord::get_db_block] $l $x0 $y0 $x1 $y1]\n"
          "  $o setFillObstruction; lappend ::__fill_obs $o }\n"
          "foreach __t [$__b getBTerms] { foreach __p [$__t getBPins] { foreach __x [$__p getBoxes] {\n"
          "  ::__fill_obstruct [$__x getTechLayer] [$__x xMin] [$__x yMin] [$__x xMax] [$__x yMax] } } }\n"
          "foreach __n [$__b getNets] { foreach __w [$__n getSWires] { foreach __x [$__w getWires] {\n"
          "  if {![$__x isVia]} continue; set __v [$__x getTechVia]; if {$__v eq \"NULL\"} continue\n"
          "  set __bb [$__v getBBox]\n"
          "  set __dx [expr {[$__x xMin] - [$__bb xMin]}]; set __dy [expr {[$__x yMin] - [$__bb yMin]}]\n"
          "  foreach __vb [$__v getBoxes] {\n"
          "    ::__fill_obstruct [$__vb getTechLayer] [expr {[$__vb xMin] + $__dx}] [expr {[$__vb yMin] + $__dy}] \\\n"
          "      [expr {[$__vb xMax] + $__dx}] [expr {[$__vb yMax] + $__dy}] } } } }")
    # Keep the same cleanup path for a failed wire walk and a failed fill.
    wide = _wide_wire_obstructions(ndr_names)
    s.run(f"set __rc [catch {{{wide}density_fill -rules {q(rules)}{area}}} __msg __opts]\n"
          "foreach __o $::__fill_obs { odb::dbObstruction_destroy $__o }; set ::__fill_obs {}\n"
          "if {$__rc} { return -options $__opts $__msg }")


def fill_counts(s) -> list:
    """[layer, count, ...] of the fill shapes, parsed."""
    return tcl_parse(s.value("set c [dict create]; foreach f [[ord::get_db_block] getFills] "
                             "{ dict incr c [[$f getTechLayer] getName] }; set c"))


def write_abstract_lef(s, lef: str, bloat_occupied_layers: bool):
    s.run(f"write_abstract_lef{' -bloat_occupied_layers' if bloat_occupied_layers else ''} {q(lef)}")


def write_netlists(s, netlist: str, power_netlist: str):
    s.run(f"write_verilog {q(netlist)}\nwrite_verilog -include_pwr_gnd {q(power_netlist)}")


def read_spef(s, spef: str, corner: str | None = None):
    s.run(f"::flow_read_spef {q(corner or '')} {q(spef)}")


def write_db(s, odb: str):
    s.run(f"write_db {q(odb)}")


def load_one_corner(s, pdk, design, odb: str, corner, spef: str, threads: int | None = None):
    """A fresh session's design: the checkpoint with ``corner`` the only
    corner defined, propagated clocks, and the corner's SPEF."""
    from .. import tcl
    if threads:
        s.run(f"set_thread_count {int(threads)}")
    s.run(tcl.HELPERS)
    s.run(tcl.load_checkpoint(pdk, design, odb, [corner]))
    s.run("set_propagated_clock [all_clocks]")
    if getattr(design, "timing_loop_cuts", None):
        s.run("::flow_cut_loops")  # this characterization session is discarded after writing the model
    read_spef(s, spef)


def write_timing_model(s, lib: str, library_name: str, cell: str, scene: str | None = None):
    s.run(f"write_timing_model{f' -scene {scene}' if scene else ''} -library_name {q(library_name)} "
          f"-cell_name {q(cell)} {q(lib)}")


def signal_directions(s) -> dict:
    words = tcl_words(s.value("set o {}; foreach b [[ord::get_db_block] getBTerms] "
                               "{ if {![[$b getNet] isSpecial]} { lappend o [$b getName] [$b getIoType] } }; set o"))
    return dict(zip(words[::2], words[1::2]))


def signal_ports(s) -> set[str]:
    """Top-level ports not on a special (supply) net."""
    return set(tcl_words(s.value("set o {}; foreach b [[ord::get_db_block] getBTerms] "
                                 "{ if {![[$b getNet] isSpecial]} { lappend o [$b getName] } }; set o")))


def load_extracted_parasitics(s, spef: str, corner: str | None = None):
    """An extracted SPEF as the parasitics timing uses (``::flow_spef_loaded``)."""
    s.run(f"::flow_read_spef {q(corner or '')} {q(spef)}\nset ::flow_spef_loaded 1")


def timing_prep(s):
    """The flow helpers' default parasitics (placement estimates when nothing better is loaded)."""
    s.run("::flow_timing_prep")
