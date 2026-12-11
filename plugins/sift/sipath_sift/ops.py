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


def jtag_hookup(s, chains: list[dict], tck: str, se: str, ret: str, mux: dict, latch: dict, orc: dict,
                prefix: str, internal: list[str] | None = None, si_all: list[str] | None = None,
                so_all: list[str] | None = None) -> dict:
    """The chains behind the TAP (its SCAN instruction): for chain k a latch ``<prefix>lock_<k>`` (open while TCK
    is low) on the previous segment's end (the boundary register's end, on ``ret``'s input, for chain 0; chain k-1's
    scan-out port net after that) and a mux ``<prefix>mux_<k>`` choosing the scan-in port (``a0``) or that latch
    (``a1``) by the net ``sift_scan_sel``, in front of every pin on the scan-in port's net; an OR ``<prefix>se_or``
    of the scan-enable port and the net ``sift_scan_se`` in front of every pin on the scan-enable net; ``ret``'s input
    moved to the last chain's scan-out net. ``chains``: [{si, so}] in TAP order. Returns {muxes: [{inst, a0, x}],
    latches, or}.

    ``internal`` (access: jtag): the test ports to turn into internal nets (every scan port, used or not). Then no
    mux and no OR: each latch drives its scan-in net, a buffer ``<prefix>se_buf`` (``orc``: {master, a, x}) drives
    the scan-enable net from ``sift_scan_se``, and the ports go (their nets keep the names)."""
    L = ["set __b [ord::get_db_block]; set __db [ord::get_db]",
         "proc __mk {b db m n} { set i [odb::dbInst_create $b [$db findMaster $m] $n]; return $i }",
         "proc __net {b n} { set x [$b findNet $n]; if {$x eq \"NULL\"} { error \"net $n not found\" }; return $x }",
         "proc __pnet {b p} { set t [$b findBTerm $p]; if {$t eq \"NULL\"} { error \"port $p not found\" }; "
         "return [$t getNet] }",
         "proc __place {i near} { set l [$near getLocation]; $i setLocation [lindex $l 0] [lindex $l 1]; "
         "$i setPlacementStatus PLACED }",
         f"set __ret [$__b findInst {q(ret)}]; if {{$__ret eq \"NULL\"}} {{ error \"{ret} not found\" }}",
         "set __reti [lindex [$__ret getITerms] 0]",
         "foreach __it [$__ret getITerms] { if {[$__it isInputSignal]} { set __reti $__it } }",
         "set __prev [$__reti getNet]",
         "set __sel [__net $__b sift_scan_sel]; set __tck [__pnet $__b " + q(tck) + "]",
         "set __o {}"]
    for k, ch in enumerate(chains):
        m, la = f"{prefix}mux_{k}", f"{prefix}lock_{k}"
        L.append(
            f"set __sin [__pnet $__b {q(ch['si'])}]; set __loads {{}}; "
            "foreach __it [$__sin getITerms] { lappend __loads $__it }; "
            "if {[llength $__loads] == 0} { error \"nothing on " + ch["si"] + "\" }; "
            f"set __l [__mk $__b $__db {q(latch['master'])} {q(la)}]; "
            + ("" if internal is not None else f"set __lq [odb::dbNet_create $__b {q(la + '_q')}]; ")
            + 
            f"[$__l findITerm {q(latch['d'])}] connect $__prev; [$__l findITerm {q(latch['en'])}] connect $__tck; "
            + (f"[$__l findITerm {q(latch['q'])}] connect $__sin; "
               "set __near [[lindex $__loads 0] getInst]; __place $__l $__near; "
               f"set __prev [__pnet $__b {q(ch['so'])}]; lappend __o {q(la)}" if internal is not None else
               f"[$__l findITerm {q(latch['q'])}] connect $__lq; "
               f"set __m [__mk $__b $__db {q(mux['master'])} {q(m)}]; "
               f"set __mx [odb::dbNet_create $__b {q(m + '_x')}]; "
               "foreach __it $__loads { $__it disconnect; $__it connect $__mx }; "
               f"[$__m findITerm {q(mux['a0'])}] connect $__sin; [$__m findITerm {q(mux['a1'])}] connect $__lq; "
               f"[$__m findITerm {q(mux['s'])}] connect $__sel; [$__m findITerm {q(mux['x'])}] connect $__mx; "
               "set __near [[lindex $__loads 0] getInst]; __place $__m $__near; __place $__l $__near; "
               f"set __prev [__pnet $__b {q(ch['so'])}]; lappend __o {q(m)} {q(la)}"))
    if internal is not None:
        L.append(
            f"set __sen [__pnet $__b {q(se)}]; "
            f"set __g [__mk $__b $__db {q(orc['master'])} {q(prefix + 'se_buf')}]; "
            f"[$__g findITerm {q(orc['a'])}] connect [__net $__b sift_scan_se]; "
            f"[$__g findITerm {q(orc['x'])}] connect $__sen; "
            # next to a load, not to itself: its own output is on the net now, and an unplaced cell at (0, 0)
            # legalizes to the die's corner (on a frame, millimetres from the chains)
            "foreach __ld [$__sen getITerms] { if {[$__ld getInst] ne $__g} { __place $__g [$__ld getInst]; break } }; "
            "$__reti disconnect; $__reti connect $__prev; "
            # OpenROAD's scan-chain records (DEF SCANCHAINS) name the ports: point them at the pins that replace
            # them (chain_<k> was stitched to scan_in_<k> / scan_out_<k>), or writing a DEF fails on the ports
            "proc __drv {n} { if {$n eq \"NULL\"} { return NULL }; foreach __i [$n getITerms] { "
            "if {[$__i isOutputSignal]} { return $__i } }; return NULL }; "
            f"set __sis {qlist(si_all or [])}; set __sos {qlist(so_all or [])}; "
            "set __sx [[$__b findInst " + q(prefix + "se_buf") + "] findITerm " + q(orc["x"]) + "]; "
            "foreach __c [[$__b getDft] getScanChains] { "
            "if {![regexp {(\\d+)$} [$__c getName] -> __k] || $__k >= [llength $__sis]} continue; "
            "set __a [__drv [[$__b findBTerm [lindex $__sis $__k]] getNet]]; "
            "set __z [__drv [[$__b findBTerm [lindex $__sos $__k]] getNet]]; "
            "if {$__a ne \"NULL\"} { $__c setScanIn $__a }; if {$__z ne \"NULL\"} { $__c setScanOut $__z }; "
            "if {$__sx ne \"NULL\"} { $__c setScanEnable $__sx } }; "
            f"foreach __p {qlist(internal)} {{ set __t [$__b findBTerm $__p]; "
            "if {$__t ne \"NULL\"} { set __tn [$__t getNet]; "
            # disconnected only: the timing network keeps a destroyed port (and a later repair_net reads it);
            # drop_ports removes them once the step is done with timing
            "if {$__tn ne \"NULL\"} { lappend __o \"=$__p=[$__tn getName]\"; $__t disconnect } } }; "
            "lappend __o " + q(prefix + "se_buf"))
    else:
        L.append(
            f"set __sen [__pnet $__b {q(se)}]; set __loads {{}}; "
            "foreach __it [$__sen getITerms] { lappend __loads $__it }; "
            f"set __g [__mk $__b $__db {q(orc['master'])} {q(prefix + 'se_or')}]; "
            f"set __gx [odb::dbNet_create $__b {q(prefix + 'se')}]; "
            "foreach __it $__loads { $__it disconnect; $__it connect $__gx }; "
            f"[$__g findITerm {q(orc['a'])}] connect $__sen; "
            f"[$__g findITerm {q(orc['b'])}] connect [__net $__b sift_scan_se]; "
            f"[$__g findITerm {q(orc['x'])}] connect $__gx; "
            "if {[llength $__loads]} { __place $__g [[lindex $__loads 0] getInst] }; "
            "$__reti disconnect; $__reti connect $__prev")
    L += ["global_connect", "detailed_placement", "set __o"]
    names = tcl_parse(s.value("\n".join(L)))
    if internal is not None:  # "=port=net": the net each removed port was on
        nets = dict(x[1:].split("=", 1) for x in names if x.startswith("="))
        return {"muxes": [], "latches": [f"{prefix}lock_{k}" for k in range(len(chains))], "buf": prefix + "se_buf",
                "net_se": nets.get(se, se), "nets": nets, "added": [x for x in names if not x.startswith("=")]}
    return {"muxes": [{"inst": f"{prefix}mux_{k}", "a0": mux["a0"], "x": mux["x"]} for k in range(len(chains))],
            "latches": [f"{prefix}lock_{k}" for k in range(len(chains))], "or": prefix + "se_or",
            "net_se": prefix + "se", "added": names}


def make_ports(s, ports: list[tuple[str, str]]):
    """Ports (``ports``: [(name, input|output)]) on nets of the same name (made when missing), unplaced: the ports
    execute_dft_plan connects chains to when the test ports are internal (access: jtag); the hookup removes them."""
    if not ports:
        return
    L = ["set __b [ord::get_db_block]"]
    for name, d in ports:
        L.append(f"set __n [$__b findNet {q(name)}]; if {{$__n eq \"NULL\"}} {{ set __n [odb::dbNet_create $__b "
                 f"{q(name)}] }}; if {{[$__b findBTerm {q(name)}] eq \"NULL\"}} {{ set __t [odb::dbBTerm_create "
                 f"$__n {q(name)}]; $__t setIoType {d.upper()}; $__t setSigType SIGNAL }}")
    s.run("\n".join(L))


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


def drop_ports(s, ports: list[str]) -> None:
    """Destroy the named ports (disconnected by jtag_hookup) and any net of the same name left with nothing on it.
    Only just before the checkpoint is written (ctx.before_save): OpenROAD's timing network keeps the destroyed
    ports, and the next timing query in this process reads them (ORD-2008)."""
    s.run(f"set __b [ord::get_db_block]; foreach __p {qlist(ports)} {{ "
          "set __t [$__b findBTerm $__p]; if {$__t ne \"NULL\"} { odb::dbBTerm_destroy $__t }; "
          "set __n [$__b findNet $__p]; if {$__n ne \"NULL\" && [llength [$__n getITerms]] == 0 "
          "&& [llength [$__n getBTerms]] == 0} { odb::dbNet_destroy $__n } }")


def repair_port_nets(s, ports: list[str], wire_um: float, slew_margin: float, cap_margin: float) -> int:
    """repair_design's repair of one net (``rsz::repair_net_cmd``: buffer trees for fanout, capacitance and slew,
    repeaters past ``wire_um``) on each named port's net (or net, for a name that is no port), then legalization;
    the buffers added."""
    return int(s.value(
        "set __n0 [llength [[ord::get_db_block] getInsts]]\n"
        "estimate_parasitics -placement\n"
        f"foreach __p {qlist(ports)} {{\n"
        "  set __t [[ord::get_db_block] findBTerm $__p]\n"
        "  if {$__t ne \"NULL\"} { set __n [$__t getNet] } else { set __n [[ord::get_db_block] findNet $__p] }\n"
        "  if {$__n eq \"NULL\"} continue\n"
        "  rsz::repair_net_cmd [sta::db_net_to_sta $__n] "
        f"[sta::distance_ui_sta {wire_um:g}] {slew_margin:g} {cap_margin:g}\n"
        "}\n"
        "detailed_placement\n"
        "expr {[llength [[ord::get_db_block] getInsts]] - $__n0}"))
