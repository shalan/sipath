"""Queries on the open database: units, die, rows, nets, instances, slack."""
from __future__ import annotations

from ..tcl import q, qlist, tcl_parse, tcl_words


def dbu(s) -> int:
    """Database units per micron."""
    return int(s.value("[ord::get_db_block] getDbUnitsPerMicron"))


def die_box(s) -> tuple[int, int, int, int]:
    """The die area (DBU)."""
    return tuple(map(int, tcl_words(s.value("set b [[ord::get_db_block] getDieArea]; "
                                            "list [$b xMin] [$b yMin] [$b xMax] [$b yMax]"))))


def instance_names(s) -> list[str]:
    """Every instance, by its netlist name (a bus index plain)."""
    return tcl_words(s.value("lmap i [[ord::get_db_block] getInsts] { string map {{\\[} {[} {\\]} {]}} [$i getName] }"))


def row_count(s) -> int:
    return int(s.value("llength [[ord::get_db_block] getRows]"))


def layer_is_vertical(s, layer: str) -> bool:
    return s.value(f"[[ord::get_db_tech] findLayer {layer}] getDirection") == "VERTICAL"


def net_has_bterms(s, net: str) -> bool:
    return s.value(f"llength [[::flow_net {q(net)}] getBTerms]") != "0"


def clock_port_net(s, port: str) -> str:
    """The net on clock port ``port`` (a Tcl error when there is no such port)."""
    return s.value(f"set b [[ord::get_db_block] findBTerm {q(port)}]; "
                   f"if {{$b eq \"NULL\"}} {{ error {q('no clock port ' + port)} }}; [$b getNet] getName")


def require_net(s, net: str) -> None:
    """A Tcl error unless the database has net ``net`` (``::flow_net``)."""
    s.run(f"::flow_net {q(net)}")


def supply_pin_data(s, inst: str):
    """``::flow_supply_pin_data``: orientation, box, pin shapes and the PDN shapes of their nets, parsed."""
    return tcl_parse(s.value(f"::flow_supply_pin_data {q(inst)}"))


def macro_endpoints(s, nets) -> set[str]:
    """Hard-macro instances on any of ``nets``."""
    return set(tcl_words(s.value(f"""
set o {{}}
foreach n {qlist(nets)} {{
  foreach t [[::flow_net $n] getITerms] {{ if {{[[[$t getInst] getMaster] isBlock]}} {{ lappend o [[$t getInst] getName] }} }}
}}
lsort -unique $o""")))


def tie_max_fanout(s, ties) -> int:
    """The largest fanout of an output of a tie cell (masters ``ties``)."""
    return int(s.value(f"""
set worst 0
foreach inst [[ord::get_db_block] getInsts] {{
  if {{[[$inst getMaster] getName] ni {qlist(ties)}}} continue
  foreach it [$inst getITerms] {{
    if {{![$it isOutputSignal]}} continue
    set n [$it getNet]; if {{$n eq "NULL"}} continue
    set f [expr {{[llength [$n getITerms]] - 1 + [llength [$n getBTerms]]}}]
    if {{$f > $worst}} {{ set worst $f }}
  }}
}}
set worst"""))


def inst_master_types(s, insts) -> dict[str, str]:
    """{instance: master type} (UNKNOWN for a name the database lacks)."""
    flat = tcl_words(s.value(
        f"set o {{}}; foreach n {qlist(insts)} {{ set i [::flow_find_inst $n]; "
        "lappend o $n [expr {$i eq \"NULL\" ? \"UNKNOWN\" : [[$i getMaster] getType]}] }; set o"))
    return dict(zip(flat[0::2], flat[1::2]))


def clock_source_pins(s) -> list[tuple[str, str]]:
    """(clock, source pin or port) of every SDC clock (``create_clock`` sources)."""
    w = tcl_parse(s.value(
        "set o {}; foreach c [all_clocks] { foreach p [get_property $c sources] { "
        "lappend o [list [get_name $c] [get_full_name $p]] } }; set o"))
    return [(c, p) for c, p in w]


def net_single_load(s, net: str) -> tuple | None:
    """(instance, master, master type, [nets on its output pins]) when ``net``'s only load is one input pin of
    one instance (no port reads it); else None."""
    w = tcl_parse(s.value(
        f"set n [::flow_net {q(net)}]; set l {{}}; set p 0; "
        "foreach it [$n getITerms] { if {[$it getIoType] ne \"OUTPUT\"} { lappend l $it } }; "
        "foreach b [$n getBTerms] { if {[$b getIoType] ne \"INPUT\"} { incr p } }; "
        "if {[llength $l] != 1 || $p} { list } else { "
        "set i [[lindex $l 0] getInst]; set m [$i getMaster]; set o {}; "
        "foreach it [$i getITerms] { if {[$it isOutputSignal] && [$it getNet] ne \"NULL\"} "
        "{ lappend o [[$it getNet] getName] } }; list [$i getName] [$m getName] [$m getType] $o }"))
    if not w:
        return None
    outs = w[3] if isinstance(w[3], list) else ([w[3]] if w[3] else [])  # one name parses as a bare word
    return (w[0], w[1], w[2], outs)


def net_input_pins(s, net: str) -> list[tuple[str, str, str, str]]:
    """(instance, master, pin, master type) of every instance input pin on ``net``."""
    w = tcl_parse(s.value(
        f"set o {{}}; foreach it [[::flow_net {q(net)}] getITerms] {{ "
        "if {[$it getIoType] ne \"INPUT\"} continue; set i [$it getInst]; set m [$i getMaster]; "
        "lappend o [list [$i getName] [$m getName] [[$it getMTerm] getName] [$m getType]] }; set o"))
    return [tuple(x) for x in w]


DONT_TOUCH = r"""
proc ::flow_dont_touch {ipats dpats npats apply} {
  # per pattern the instances / nets it matches; with apply, set dont_touch on them.
  # Returns {instance counts} {driven-net counts} {net counts} {frozen instances} {frozen nets}
  set b [ord::get_db_block]
  set insts [dict create]; set nets [dict create]; set ic {}; set dc {}; set nc {}
  foreach p $ipats {
    set c 0
    foreach i [$b getInsts] { if {[string match $p [$i getName]]} { dict set insts [$i getName] $i; incr c } }
    lappend ic $c
  }
  foreach p $dpats {
    set c 0
    foreach i [$b getInsts] {
      if {![string match $p [$i getName]]} continue
      foreach it [$i getITerms] {
        if {[$it getIoType] ne "OUTPUT"} continue
        set n [$it getNet]
        if {$n eq "NULL" || [$n isSpecial] || [$n getSigType] in {POWER GROUND}} continue
        dict set nets [$n getName] $n; incr c
      }
    }
    lappend dc $c
  }
  foreach p $npats {
    set c 0
    foreach n [$b getNets] {
      if {[$n isSpecial] || [$n getSigType] in {POWER GROUND}} continue
      if {[string match $p [$n getName]]} { dict set nets [$n getName] $n; incr c }
    }
    lappend nc $c
  }
  if {$apply} {
    dict for {k i} $insts { $i setDoNotTouch 1 }
    dict for {k n} $nets { $n setDoNotTouch 1 }
  }
  return [list $ic $dc $nc [dict keys $insts] [dict keys $nets]]
}
proc ::flow_set_net_dont_touch {names value} {
  foreach k $names { set n [[ord::get_db_block] findNet $k]; if {$n ne "NULL"} { $n setDoNotTouch $value } }
}
proc ::flow_nets_with_master {names master} {
  # of the nets <names>, those with a pin of <master>: {net count}
  set o {}
  foreach k $names {
    set n [[ord::get_db_block] findNet $k]; if {$n eq "NULL"} continue
    set c 0
    foreach it [$n getITerms] { if {[[[$it getInst] getMaster] getName] eq $master} { incr c } }
    if {$c} { lappend o [list $k $c] }
  }
  return $o
}
"""


def dont_touch(s, spec: dict, apply: bool) -> tuple[dict, list[str], list[str]]:
    """The design's dont_touch patterns on the database: ({kind: [(pattern, matches)]},
    frozen instances, frozen nets); with ``apply``, the flags are set."""
    s.run(DONT_TOUCH)
    kinds = ("instances", "nets_driven_by", "nets")
    pats = [list(spec.get(k) or []) for k in kinds]
    ic, dc, nc, insts, nets = tcl_parse(s.value(
        f"::flow_dont_touch {qlist(pats[0])} {qlist(pats[1])} {qlist(pats[2])} {int(apply)}"))
    def items(x):  # a one-element Tcl list parses as its element
        return x if isinstance(x, list) else [x]
    counts = {k: list(zip(p, map(int, items(c)))) for k, p, c in zip(kinds, pats, (ic, dc, nc))}
    return counts, items(insts), items(nets)


def set_net_dont_touch(s, nets: list[str], value: bool) -> None:
    s.run(DONT_TOUCH)
    s.run(f"::flow_set_net_dont_touch {qlist(nets)} {int(value)}")


def nets_with_master(s, nets: list[str], master: str) -> dict[str, int]:
    s.run(DONT_TOUCH)
    w = tcl_parse(s.value(f"::flow_nets_with_master {qlist(nets)} {q(master)}"))
    if len(w) == 2 and not isinstance(w[0], list):  # one net: its pair parses flat
        w = [w]
    return {n: int(c) for n, c in w}


def dont_touch_insts(s, insts: list[str]) -> set[str]:
    """Of ``insts``, those with dont_touch set."""
    return set(tcl_words(s.value(f"set o {{}}; foreach n {qlist(insts)} {{ set i [::flow_find_inst $n]; "
                                 "if {$i ne \"NULL\" && [$i isDoNotTouch]} { lappend o $n } }; set o")))


def unwired_nets(s) -> list[tuple[str, int]]:
    """(name, global-route guides) of the signal nets with two or more terminals and no wire."""
    w = tcl_words(s.value("""
set o {}
foreach net [[ord::get_db_block] getNets] {
  if {[$net isSpecial] || [$net getSigType] in {POWER GROUND}} continue
  if {[llength [$net getITerms]] + [llength [$net getBTerms]] < 2} continue
  if {[$net getWire] eq "NULL"} { lappend o [$net getName] [llength [$net getGuides]] }
}
set o"""))
    return [(w[i], int(w[i + 1])) for i in range(0, len(w), 2)]


def unrouted_net_count(s) -> int:
    """Signal nets with two or more terminals and no wire."""
    return int(s.value("""
set n 0
foreach net [[ord::get_db_block] getNets] {
  if {[$net isSpecial] || [$net getSigType] in {POWER GROUND}} continue
  if {[llength [$net getITerms]] + [llength [$net getBTerms]] < 2} continue
  if {[$net getWire] eq "NULL"} { incr n }
}
set n"""))


def worst_slacks(s) -> list[str]:
    """[setup worst slack, hold worst slack] as STA prints them."""
    return tcl_words(s.value("list [sta::worst_slack -max] [sta::worst_slack -min]"))


def flow_metrics(s) -> str:
    """The flow helpers' metric list (``::flow_metrics``)."""
    return s.value("::flow_metrics")
