"""Routing: layers, pin access, global and detailed routing, repair on global routes,
antennas, extraction, fillers."""
from __future__ import annotations

from .. import tcl
from ..tcl import q, qlist, tcl_words
from . import output


def set_routing_layers(s, design, pdk, margin: float = 0.0):
    """The design's routing layer range and global-route capacity adjustments (``margin``: extra reduction)."""
    s.run(tcl.routing_layers(design, pdk, margin=margin) if margin else tcl.routing_layers(design, pdk))


def set_signal_layers(s, low: str, high: str):
    s.run(f"set_routing_layers -signal {low}-{high} -clock {low}-{high}")


def pin_access(s):
    s.run("pin_access")


def run_global_route(s, script: str, report: str | None = None):
    """A global-route script (a Tcl error, e.g. GRT-0116 congestion, propagates)."""
    output.run(s, script, optional=report)


def global_route_allow_congestion(s, report: str):
    """Global route that leaves congestion instead of failing, then clears the guides (only the placement is kept)."""
    script = (f"global_route -allow_congestion -congestion_iterations 30 -congestion_report_file {q(report)}\n"
              "foreach net [[ord::get_db_block] getNets] { $net clearGuides }")
    output.run(s, script, optional=report)


def global_route_repair_script(pdk):
    """The commands shared by execution and the pre-repair replay bundle."""
    return ("global_route -start_incremental\nestimate_parasitics -global_routing\n" +
            tcl.fanout_headroom(pdk, f"repair_design{tcl.design_margins(pdk)}\n"
                                     "repair_timing -setup -hold -repair_tns 100" + tcl.margins(pdk, "hold_route")))


def repair_on_global_routes(s, pdk):
    """Repair with global-route parasitics in incremental mode (the router later re-routes only what changed)."""
    s.run(global_route_repair_script(pdk))


def global_route_digital(report: str, options=None) -> str:
    """The script that routes the digital nets globally (run through run_global_route)."""
    return tcl.global_route_digital(report, grt_options(options or {}))


def end_incremental_global_route(report: str, options=None) -> str:
    """The script that ends the incremental global route (run through run_global_route)."""
    flags = grt_options(options) if options else ""
    return f"global_route -end_incremental{flags} -congestion_report_file {q(report)}"


def global_route_parasitics(s):
    """Estimate parasitics from the global routes and mark them as what timing uses."""
    s.run("estimate_parasitics -global_routing\nset ::flow_grt_parasitics 1")


def repair_antennas(s, diode: str, iterations: int):
    return s.run(f"repair_antennas {q(diode)} -iterations {iterations}")


def run_detailed_route(s, script, drc_report, congestion_report=None):
    # ODB-0269: the marker writer could not open the DRC report.
    return output.run(s, script, drc_report, optional=congestion_report, open_error="ODB-0269")


def detailed_route(s, drc_report: str, iters: int):
    return run_detailed_route(s, tcl.detailed_route_only(drc_report, iters), drc_report)


def detailed_route_all_digital(s, drc_report: str, iters: int):
    """Route every digital net (a patch route may have narrowed the router's net list)."""
    script = tcl.DIGITAL_NETS + "::flow_route_nets $::flow_digital\n" + tcl.detailed_route_only(drc_report, iters)
    return run_detailed_route(s, script, drc_report)


def route_nets(s, nets, drc_report: str, iters: int, congestion_report: str | None = None, *, options=None):
    if options:
        set_extension(s, options)
    flags = grt_options(options) if options else ""
    script = tcl.route_subset(nets, drc_report, iters, congestion_report, flags=flags)
    return run_detailed_route(s, script, drc_report, congestion_report)


def check_antennas(s, report: str, verbose: bool = False):
    """``verbose``: every pin's ratios on every layer, not only the violations (for the worst ratio)."""
    return output.run(s, f"check_antennas{' -verbose' if verbose else ''} -report_file {q(report)}", report)


def write_def(s, path: str):
    output.run(s, f"write_def {q(path)}", path, nonempty=True)


def rcx(s, pdk, spef: str):
    """OpenRCX for every corner's rules (tcl.rcx)."""
    paths = dict.fromkeys(tcl.spef_paths(pdk, spef).values())
    output.run(s, tcl.rcx(pdk, spef), *paths, nonempty=True, ending=b"*END")


def insert_fillers(s, pdk, fillers):
    s.run(tcl.filler(pdk, fillers))


def master_counts(s) -> dict[str, int]:
    """{master: instances of it} in the block."""
    w = tcl_words(s.value("set __c [dict create]\nforeach __i [[ord::get_db_block] getInsts] "
                          "{ dict incr __c [[$__i getMaster] getName] }\nset __c"))
    return {w[i]: int(w[i + 1]) for i in range(0, len(w), 2)}


def instances_of(s, masters) -> list[tuple[str, str]]:
    """(instance, master) of the block's instances of ``masters``, by row (y) then x."""
    w = tcl_words(s.value(f"""set __o {{}}
foreach __i [[ord::get_db_block] getInsts] {{
  set __m [[$__i getMaster] getName]
  if {{$__m ni {qlist(masters)}}} continue
  lassign [$__i getLocation] __x __y
  lappend __o [list $__y $__x [$__i getName] $__m]
}}
join [lmap __r [lsort -integer -index 0 [lsort -integer -index 1 $__o]] {{lrange $__r 2 3}}]"""))
    return [(w[i], w[i + 1]) for i in range(0, len(w), 2)]


def replace_with_fill(s, names, cells) -> int:
    """Each instance of ``names`` replaced by ``cells`` (fill cells) tiling its sites: same row, orientation
    and placement status, widest first. In the database directly: filler_placement keeps the site map of its
    first call in a process and fills no gap made after it. Returns the cells created."""
    return int(s.value(f"""set __blk [ord::get_db_block]
set __ms {{}}
foreach __c {qlist(cells)} {{
  set __m [[ord::get_db] findMaster $__c]
  if {{$__m ne "NULL"}} {{ lappend __ms [list [$__m getWidth] $__m] }}
}}
set __ms [lsort -integer -decreasing -index 0 $__ms]
if {{![info exists ::flow_fill_swap]}} {{ set ::flow_fill_swap 0 }}
set __made 0
foreach __n {qlist(names)} {{
  set __i [$__blk findInst $__n]
  set __b [$__i getBBox]
  set __x [$__b xMin]; set __y [$__b yMin]; set __end [$__b xMax]
  set __o [$__i getOrient]; set __st [$__i getPlacementStatus]
  odb::dbInst_destroy $__i
  while {{$__x < $__end}} {{
    set __fit {{}}
    foreach __mw $__ms {{ if {{$__x + [lindex $__mw 0] <= $__end}} {{ set __fit $__mw; break }} }}
    if {{$__fit eq {{}}}} {{ error "no fill cell fits the [expr {{$__end - $__x}}] DBU left of $__n" }}
    while {{[$__blk findInst "FILLER_SWAP_[incr ::flow_fill_swap]"] ne "NULL"}} {{}}
    set __f [odb::dbInst_create $__blk [lindex $__fit 1] "FILLER_SWAP_$::flow_fill_swap"]
    $__f setOrient $__o
    $__f setLocation $__x $__y
    $__f setPlacementStatus $__st
    set __x [expr {{$__x + [lindex $__fit 0]}}]
    incr __made
  }}
}}
set __made"""))


def expand_rules(rules, nets, clocks=()):
    """Only * is special. In particular a[3] is a literal bus bit."""
    from ....design import digital_name, digital_pattern
    clock_names = {digital_name(n) for n in clocks}
    canonical = {}
    for n in nets:
        name = digital_name(n)
        if name not in clock_names:
            canonical.setdefault(name, set()).add(n)
    result, used = {}, set()
    for rule in rules:
        selected = set()
        for selector in rule["nets"]:
            if "*" not in selector and digital_name(selector) in clock_names:
                raise ValueError(f"{rule['name']}: clock net {selector!r} is managed by CTS")
            pattern = digital_pattern(selector)
            hits = set()
            for name, spellings in canonical.items():
                if pattern.fullmatch(name):
                    if len(spellings) > 1:
                        raise ValueError(f"ambiguous digital net {name!r}: {sorted(spellings)}")
                    hits.update(spellings)
            if not hits:
                raise ValueError(f"no eligible digital nets match {selector!r}")
            selected.update(hits)
        if used & selected:
            raise ValueError(f"multiple non-default rules on {sorted(used & selected)[:5]}")
        used.update(selected)
        result[rule["name"]] = sorted(selected)
    return result


def rule_targets(s, design):
    if not design.digital_ndrs:
        return {}
    # Only filter the assignment candidates. The global router still needs clocks.
    candidates, clocks = tcl_words(s.value(tcl.DIGITAL_NETS + """
set candidates {}
set cts_nets {}
foreach name $::flow_digital {
  set net [::flow_net $name]
  set prior [$net getNonDefaultRule]
  if {[$net getSigType] eq "CLOCK" || ($prior ne "NULL" && [string match CTS_NDR_* [$prior getName]])} {
    lappend cts_nets $name
  } else {
    lappend candidates $name
  }
}
list $candidates $cts_nets"""))
    return expand_rules(design.digital_ndrs, tcl_words(candidates),
                        (*design.clock_ports, *design.clock_nets, *tcl_words(clocks)))


def install_constraints(s, design, pdk):
    """Install ODB objects once when entering the digital route stage."""
    design.route_limits(pdk)
    targets = rule_targets(s, design)
    commands = []
    # Check every assignment before creating obstructions or rules. CTS can
    # introduce new clock nets and rules after design validation.
    for rule in design.digital_ndrs:
        for via in rule.get("vias", []):
            error = f"{rule['name']}: unknown technology via {via} in the linked database. Check the loaded LEFs."
            commands.append(f'if {{[[ord::get_db_tech] findVia {q(via)}] eq "NULL"}} '
                            f'{{ error {q(error)} }}')
        for net in targets[rule["name"]]:
            commands.extend([f"set __n [::flow_net {q(net)}]",
                             "set __prior [$__n getNonDefaultRule]",
                             'if {$__prior ne "NULL"} { error "net [$__n getName] already has rule [$__prior getName]" }',
                             'if {[$__n getSigType] eq "CLOCK"} { error "clock net [$__n getName] is managed by CTS" }'])
    for obs in design.routing_obstructions:
        commands.append(f"create_obstruction -region {qlist(obs['box'])} -layer {q(obs['layer'])}")
    for rule in design.digital_ndrs:
        name = rule["name"]
        create = f"create_ndr -name {q(name)}"
        for k in ("width", "spacing"):
            if rule.get(k):
                create += f" -{k} " + qlist([x for pair in rule[k].items() for x in pair])
        if rule.get("vias"):
            create += " -via " + qlist(rule["vias"])
        commands.append(create)
        for net in targets[name]:
            commands.append(f"assign_ndr -ndr {q(name)} -net {q(net)}")
    if commands:
        s.run("\n".join(commands))
    verify_rules(s, targets)
    return targets


def verify_rules(s, targets):
    """Check the original expansion even if repair renamed or removed nets."""
    lines = []
    for name, nets in targets.items():
        for net in nets:
            lines.extend([f"set __r [[::flow_net {q(net)}] getNonDefaultRule]",
                          f'if {{$__r eq "NULL" || [$__r getName] ne {tcl.qe(name)}}} '
                          f'{{ error "lost {name} on digital net" }}'])
    if lines:
        s.run("\n".join(lines))


def grt_options(options):
    return (f" -congestion_iterations {options.get('congestion_iterations', 50)}"
            + (" -allow_congestion" if options.get("allow_congestion") else ""))


def write_guides(s, path):
    output.run(s, f"write_guides {q(path)}", path, open_error="ODB-0307")


def set_extension(s, options):
    if "macro_extension" in options:
        s.run(f"set_macro_extension {int(options['macro_extension'])}")
