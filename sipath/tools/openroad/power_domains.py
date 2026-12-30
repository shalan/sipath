"""Tcl for the power domains (sipath.power_domains, #739): their rows, members, grids and supply connections."""
from __future__ import annotations

from dataclasses import replace

from ...power_domains import PowerIntentError, region_strap, strap_columns
from .tclquote import q, qlist

CONNECT = r"""
proc ::flow_power_connect {rails cells core blocks regions macros pads} {
  # Every supply pin on the net its domain gives it. A cell belongs to the deepest listed block in its name; one
  # the tools added (no such name) to the region it is a member of or stands in, else to the core.
  set block [ord::get_db_block]
  foreach {name type} $rails {
    set net [$block findNet $name]
    if {$net eq "NULL"} { set net [odb::dbNet_create $block $name] }
    $net setSpecial
    $net setSigType $type
    set nets($name) $net
  }
  set boxes {}
  foreach rn $regions {
    set r [$block findRegion $rn]
    if {$r eq "NULL"} continue
    foreach b [$r getBoundaries] { lappend boxes $rn [$b xMin] [$b yMin] [$b xMax] [$b yMax] }
  }
  set bad {}
  dict set count {} 0
  foreach inst [$block getInsts] {
    set name [string map {{\[} {[} {\]} {]}} [$inst getName]]
    set master [$inst getMaster]
    set strict 1
    if {[dict exists $macros $name]} {
      set rules [dict get $macros $name]
    } elseif {[string match PAD* [$master getType]] || ([string match ENDCAP_* [$master getType]] && [llength $pads])} {
      set rules $pads; set strict 0
    } elseif {[$master isBlock]} {
      lappend bad "$name: a macro no domain owns"; continue
    } else {
      set dom {}; set at $name
      while {$at ne ""} {
        if {[dict exists $blocks $at]} { set dom [dict get $blocks $at]; break }
        set k [string last . $at]
        set at [expr {$k < 0 ? "" : [string range $at 0 [expr {$k - 1}]]}]
      }
      if {$dom eq ""} {
        set r [$inst getRegion]
        if {$r ne "NULL" && [lsearch -exact $regions [$r getName]] >= 0} { set dom [$r getName] }
      }
      if {$dom eq "" && [$inst isPlaced]} {
        set b [$inst getBBox]
        foreach {rn x0 y0 x1 y1} $boxes {
          if {[$b xMin] >= $x0 && [$b xMax] <= $x1 && [$b yMin] >= $y0 && [$b yMax] <= $y1} { set dom $rn; break }
        }
      }
      if {$dom eq ""} { set dom $core }
      dict incr count $dom
      set rules [dict get $cells $dom]
    }
    foreach it [$inst getITerms] {
      set mt [$it getMTerm]; set role [$mt getSigType]
      if {$role ne "POWER" && $role ne "GROUND"} continue
      set hit {}
      foreach {pattern net} $rules { if {[regexp -- $pattern [$mt getName]]} { lappend hit $net } }
      set hit [lsort -unique $hit]
      if {[llength $hit] == 0} {
        if {$strict} { lappend bad "$name/[$mt getName]: no domain gives this supply pin a net" }
        continue
      }
      if {[llength $hit] > 1} { lappend bad "$name/[$mt getName]: several nets, $hit"; continue }
      if {[$nets($hit) getSigType] ne $role} { lappend bad "$name/[$mt getName]: a $role pin on $hit"; continue }
      set now [$it getNet]
      if {$now ne "NULL" && [$now getName] eq $hit} continue
      set frozen [$inst isDoNotTouch]
      if {$frozen} { $inst setDoNotTouch 0 }
      if {$now ne "NULL"} { $it disconnect }
      $it connect $nets($hit)
      if {$frozen} { $inst setDoNotTouch 1 }
    }
  }
  if {[llength $bad]} { error "power_domains: [llength $bad] supply pin(s) without one net: [join [lrange $bad 0 7] {; }]" }
  dict unset count {}
  return $count
}
"""


def _dict(items) -> str:
    return "[dict create " + " ".join(f"{q(k)} {v}" for k, v in items) + "]"


def _flat(rules) -> str:
    return "[list " + " ".join(f"{q(p)} {q(n)}" for p, n in rules) + "]"


def connect_tcl(intent) -> str:
    """Tcl that puts every supply pin on its domain's net; its value is {domain: standard cells}."""
    rails = _flat([*((n, "POWER") for n in intent.supplies), *((n, "GROUND") for n in intent.grounds)])
    return (f"{CONNECT}\n::flow_power_connect {rails} {_dict((k, _flat(v)) for k, v in intent.cell_rules.items())} "
            f"{q(intent.core)} {_dict((p, q(o)) for p, o in intent.blocks.items())} "
            f"{qlist(x.name for x in intent.regions)} "
            f"{_dict((k, _flat(v)) for k, v in intent.macro_rules.items())} {_flat(intent.pad_rules)}")


def region_tcl(intent) -> str:
    """Tcl before ``initialize_floorplan``: one voltage region per box, which gets rows of its own."""
    return "\n".join(f"create_voltage_domain {q(x.name)} -area {qlist(x.region)}" for x in intent.regions)


def members_tcl(intent) -> str:
    """Tcl after the rows exist: each block's cells into its region. Its value is {domain: members}."""
    lines = ["set __blk [ord::get_db_block]", "set __out {}"]
    for x in intent.regions:
        inner = [p for p, o in intent.blocks.items() if o != x.name]
        lines.append(f"""set __r [$__blk findRegion {q(x.name)}]; set __g [$__blk findGroup {q(x.name)}]; set __n 0
$__r setRegionType EXCLUSIVE
foreach __i [$__blk getInsts] {{
  set __name [string map {{{{\\[}} {{[}} {{\\]}} {{]}}}} [$__i getName]]
  set __at $__name; set __own 0
  while {{$__at ne ""}} {{
    if {{[lsearch -exact [list {' '.join(map(q, x.instances))}] $__at] >= 0}} {{ set __own 1; break }}
    if {{[lsearch -exact [list {' '.join(map(q, inner))}] $__at] >= 0}} break
    set __k [string last . $__at]
    set __at [expr {{$__k < 0 ? "" : [string range $__at 0 [expr {{$__k - 1}}]]}}]
  }}
  if {{$__own && ![[$__i getMaster] isBlock]}} {{ $__r addInst $__i; $__g addInst $__i; incr __n }}
}}
if {{!$__n}} {{ error {q(f"power_domains: no cell of {x.instances} in the netlist, for region {x.name}")} }}
lappend __out {q(x.name)} $__n""")
    return "\n".join([*lines, "set __out"])


def grid_tcl(intent, d, pdk, straps, core_box, vertical) -> str:
    """Tcl between the core grid and ``pdngen``: rails and straps of each region on its own supply. ``core_box`` in
    um, ``vertical(layer)``: whether its straps run up and down."""
    out = []
    # pdngen's own default is GROUND first
    straps = [replace(st, starts_with=st.starts_with or d.pdn.starts_with or "GROUND") for st in straps]
    for st in straps:
        axis = 0 if vertical(st.layer) else 1
        for k, x in enumerate(intent.regions):
            for y in intent.regions[:k]:
                if x.region[axis] < y.region[axis + 2] and y.region[axis] < x.region[axis + 2]:
                    raise PowerIntentError(f"power_domains: regions {y.name} and {x.name} are in line along the "
                                           f"{st.layer} straps, which each would take across the other; place them "
                                           + ("side by side" if axis == 0 else "one above the other"))
    for x in intent.regions:
        g = q("pd_" + x.name)
        out += [f"set_voltage_domain -name {q(x.name)} -region {q(x.name)} -power {q(x.supply)} -ground {q(x.ground)}",
                f"define_pdn_grid -name {g} -voltage_domains {q(x.name)}",
                f"add_pdn_stripe -grid {g} -layer {d.pdn.rail_layer} -width {d.pdn.rail_width} -followpins"]
        for st in straps:
            axis = 0 if vertical(st.layer) else 1
            got = region_strap(st, core_box[axis], x.region[axis], x.region[axis + 2])
            if got is None:
                ground, _ = strap_columns(st, core_box[axis])
                raise PowerIntentError(f"power_domains: region {x.name} is too narrow for a {x.ground} and a "
                                       f"{x.supply} strap on {st.layer}: the core's {x.ground} straps are at "
                                       f"{ground:g} um and every {st.pitch:g} um; widen the region or give pdn.straps "
                                       "a smaller pitch")
            out.append(f"add_pdn_stripe -grid {g} -layer {st.layer} -width {st.width} -pitch {got['pitch']} "
                       f"-offset {got['offset']} -spacing {got['spacing']} -starts_with {got['starts_with']} "
                       "-extend_to_boundary")
        out += [f"add_pdn_connect -grid {g} -layers {{{a} {b}}}" for a, b in d.pdn.effective_connects(pdk)]
    return "\n".join(out)
