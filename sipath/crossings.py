"""Signals between power domains: level shifters, isolation and the supplies of both (docs/power-domains.md, #740).

``check`` looks at every driver and receiver of a netlist whose pins are on two supplies of the design's
``power_domains`` and asks what the libraries declare (``sipath.libpower``) about that pair:

* another voltage needs a level shifter between them, or a receiver whose declared input levels take the driver's;
* a driver that can be off while its receiver is on (``always_on``) needs an isolation cell;
* a shifter must suit the direction and both voltages, and every supply pin of a crossing cell needs its supply.

What no library or design file states is not qualified, and neither is a net that ties two supplies together. The
design approves an interface without such a cell in ``direct_crossings``. The same check runs before layout
(``before_layout``: supplies from the design file) and at signoff (``verify``: supplies from the powered netlist)."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass

from . import libpower
from .netlist import read_verilog
from .power_domains import match_name, netlist_names, resolve

SCHEMA = 1
LISTED = 500  # crossings and findings listed in a record; its counts are complete
UNQUALIFIED = ("unknown_supply", "unknown_cell", "unknown_limits")  # not known to be wrong, not known to be right
MISPLACED = ("unpowered_crossing_cell", "reversed_level_shifter", "level_shifter_out_of_range")  # wrong on its nets too
CONSTANT = re.compile(r"\d+'")


class CrossingError(ValueError):
    """The netlist has signals between power domains that nothing qualifies; the message lists them."""


@dataclass
class End:
    """One end of a net: a cell's pin or a port of the design."""
    name: str
    inst: str
    cell: object  # libpower.Cell; None for a port or a supply
    pin: object  # libpower.Pin
    supply: str | None
    ground: str | None
    why: str = ""  # why the supply is unknown

    @property
    def drives(self) -> bool:
        return self.pin.direction != "input"

    @property
    def loads(self) -> bool:
        return self.pin.direction != "output"

    @property
    def io(self) -> bool:
        """On an IO cell: a pad, or a corner or filler of the ring."""
        return self.cell is not None and self.cell.kind.startswith(("PAD", "ENDCAP "))


class _Sets:
    """Union-find over net names."""

    def __init__(self):
        self.up = {}

    def find(self, x):
        while self.up.get(x, x) != x:
            self.up[x] = self.up.get(self.up[x], self.up[x])
            x = self.up[x]
        return x

    def join(self, a, b):
        self.up.setdefault(a, a)
        self.up.setdefault(b, b)
        self.up[self.find(a)] = self.find(b)


class Checker:
    """The crossings of one netlist. ``powered``: supplies as the netlist connects them, else as the intent gives
    them. ``homes``: instance -> domain, before either. ``original``: names of the design's own cells; the others
    are the tools' buffers, which carry a signal on under other net names."""

    def __init__(self, intent, module, cells, *, direct=(), analog=(), powered=False, homes=None, original=None):
        self.intent, self.module, self.cells = intent, module, cells
        self.direct, self.powered, self.homes, self.original = list(direct), powered, homes or {}, original
        self.owner = {d.supply: d.name for d in intent.domains.values()}
        self.volts = {d.supply: d.millivolts for d in intent.domains.values()}
        self.managed = any(d.always_on for d in intent.domains.values())
        self.findings, self.crossings, self.shifters = [], [], []
        self.unknown, self.used = {}, Counter()
        self.counts = Counter()
        self.nets = _Sets()
        for a, b in module.assigns:
            if not (CONSTANT.match(a) or CONSTANT.match(b)):
                self.nets.join(a, b)
        self.analog = {self.nets.find(n) for n in analog}
        self.faults = {}  # crossing cell -> its problem
        self._ends()

    # ------------------------------------------------------------ the netlist
    def rail(self, inst, cell, pin: str) -> str | None:
        """The net of supply pin ``pin``."""
        if self.powered and inst.name not in self.homes:
            return inst.conns.get(pin)
        it = self.intent
        if cell.kind.startswith("PAD") or (cell.kind.startswith("ENDCAP ") and it.pad_rules):
            rules = it.pad_rules
        elif inst.name in it.macro_rules:
            rules = it.macro_rules[inst.name]
        else:
            rules = it.cell_rules[self.homes.get(inst.name) or it.domain_of(inst.name)]
        nets = {n for p, n in rules if re.search(p, pin)}
        return nets.pop() if len(nets) == 1 else None

    def _said(self, name: str) -> list[tuple[str, str]]:
        """The ``signals`` entries for a port or pin; two domains that both name it are a finding."""
        said = self.intent.signal_domains(name)
        self.used.update(p for _, p in said)
        if len({d for d, _ in said}) > 1:
            self.findings.append({"problem": "signal_supply_conflict", "detail": f"{name}: in the signals of "
                                  + " and ".join(f"{d} ({p})" for d, p in said)})
        return said

    def _supply(self, inst, cell, pin_name: str, pin) -> tuple:
        """(supply, ground, why not) of one signal pin."""
        name = f"{inst.name}/{pin_name}"
        said = self._said(name)
        ground = self.rail(inst, cell, pin.ground) if pin.ground else None
        if pin.power:
            net = self.rail(inst, cell, pin.power)
            if net not in self.volts and not said:
                return None, ground, f"its supply pin {pin.power} is on {net or 'no declared supply'}"
            if said and net in self.volts and self.owner[net] != said[0][0]:
                self.findings.append({"problem": "signal_supply_conflict", "cell": inst.name, "master": inst.cell,
                                      "detail": f"{name}: signals puts it in {said[0][0]}, the library on "
                                                f"{pin.power}, which is on {net}"})
            if net in self.volts:
                return net, ground, ""
        if said:
            d = self.intent.domains[said[0][0]]
            return d.supply, d.ground, ""
        on = {self.rail(inst, cell, p) for p in cell.main or [p for p, use in cell.supplies.items() if use == "POWER"]}
        if len(on) == 1 and next(iter(on)) in self.volts:  # all its supply pins are on one supply: no choice
            return on.pop(), ground, ""
        return None, ground, "the library does not say which of its supplies it is on"

    def _ends(self) -> None:
        self.ends: dict[str, list[End]] = {}
        rails = set(self.intent.rails)
        core = self.intent.domains[self.intent.core]
        for inst in self.module.instances:
            cell = self.cells.get(inst.cell)
            if cell is None:
                self.unknown.setdefault((inst.cell, "no library or LEF describes it"), []).append((inst.name, ""))
                continue
            if "ANTENNACELL" in cell.kind:  # a diode to the substrate: no level
                continue
            for name, net in inst.conns.items():
                if name in cell.supplies or not net or CONSTANT.match(net):
                    continue
                pin = cell.pin(name)
                if pin is None:
                    self.unknown.setdefault((inst.cell, "no library or LEF has this pin"), []).append((inst.name, name))
                    continue
                supply, ground, why = self._supply(inst, cell, name, pin)
                self.ends.setdefault(self.nets.find(net), []).append(
                    End(f"{inst.name}/{name}", inst.name, cell, pin, supply, ground, why))
        for bit, way in self.module.port_bits().items():
            said = self._said(bit)
            net = self.nets.find(bit)
            if bit in rails:
                continue
            if any(e.io for e in self.ends.get(net, ())):
                continue  # a bond pad: what is outside the chip is no domain of it
            d = self.intent.domains[said[0][0]] if said else core
            way = {"input": "output", "output": "input"}.get(way, way)  # seen from inside
            self.ends.setdefault(net, []).append(End(bit, "", None, libpower.Pin(way), d.supply, d.ground))
        self.rails = {}
        for net in rails:
            self.rails.setdefault(self.nets.find(net), []).append(net)
        self.signal = _Sets()  # nets joined by the tools' own buffers: one signal of the design
        for a, b in self.module.assigns:
            self.signal.join(a, b)
        for inst in self.module.instances if self.original is not None else ():
            cell = self.cells.get(inst.cell)
            if inst.name in self.original or cell is None:
                continue
            pins = [(n, cell.pin(p).direction) for p, n in inst.conns.items()
                    if n and p not in cell.supplies and cell.pin(p) and not CONSTANT.match(n)]
            if [w for _, w in pins].count("input") == 1:
                for (n, _), (m, _) in zip(pins, pins[1:]):
                    self.signal.join(n, m)
        self.names = {}
        for n in {*self.signal.up, *self.ends}:
            self.names.setdefault(self.signal.find(n), set()).add(n)

    # -------------------------------------------------------------- the rules
    def can_be_off(self, supply: str, other: str) -> bool:
        """Whether ``supply`` can be off while ``other`` is on. With no ``always_on`` domain they switch together."""
        a = self.intent.domains[self.owner[supply]]
        return self.managed and supply != other and not a.always_on

    def approval(self, a: str, b: str, net: str, need: str) -> int | None:
        """The entry of ``direct_crossings`` that lets domain ``a`` drive ``b`` on ``net`` without ``need``."""
        names = self.names.get(self.signal.find(net), {net}) | {net}
        for k, x in enumerate(self.direct):
            if (x["from"], x["to"]) == (a, b) and need in x["without"] and (
                    not x.get("nets") or any(match_name(n, p) for n in names for p in x["nets"])):
                return k
        return None

    def takes(self, driver: End, receiver: End) -> str | None:
        """What qualifies the receiver for the driver's voltage; None: nothing does."""
        have, p = self.volts[driver.supply], receiver.pin
        want = self.volts.get(self._level_rail(receiver)) if p.level and receiver.cell else None
        if want is not None:  # the input takes the level of that supply, nothing else
            return "same voltage" if want == have else None
        if have == self.volts[receiver.supply]:
            return "same voltage"
        if p.accepts and p.accepts[0] <= have <= p.accepts[1]:
            return "declared input levels"
        if p.range and p.range[0] <= have <= p.range[1]:
            return "declared input range"
        return None

    def _level_rail(self, end: End) -> str | None:
        if end.pin.level == end.pin.power:
            return end.supply
        return self.rail(self.by_name[end.inst], end.cell, end.pin.level)

    def side(self, end: End) -> dict:
        d = self.owner.get(end.supply)
        return {"pin": end.name, "master": end.cell.name if end.cell else "supply" if not end.inst and end.name in self.volts
                else "port", "domain": d, "supply": end.supply, "millivolts": self.volts.get(end.supply)}

    def _find(self, problem: str, detail: str, driver=None, receiver=None, **more) -> None:
        self.findings.append({"problem": problem, **({"driver": self.side(driver)} if driver else {}),
                              **({"receiver": self.side(receiver)} if receiver else {}), **more, "detail": detail})

    def _shifter(self, inst, cell) -> None:
        """One level shifter or isolation cell: its supplies, direction, range, and whether it isolates."""
        off = [p for p, use in cell.supplies.items()
               if self.rail(inst, cell, p) not in (self.volts if use == "POWER" else self.intent.grounds)]
        ends = [(p, cell.pin(p), n) for p, n in inst.conns.items() if p not in cell.supplies and n and cell.pin(p)]
        data = [(p, q, n) for p, q, n in ends if q.direction == "input" and "enable" not in (q.shifter, q.isolation)]
        outs = [(p, q, n) for p, q, n in ends if q.direction == "output"]
        ins = [e for *_, n in data for e in self.ends.get(self.nets.find(n), ()) if e.drives and e.inst != inst.name]
        tos = [e for *_, n in outs for e in self.ends.get(self.nets.find(n), ()) if e.loads and e.inst != inst.name]
        rec = {"cell": inst.name, "master": inst.cell, "kind": cell.shifts or "isolation"}

        def fault(problem, detail):
            self.faults[inst.name] = problem
            a, b = next(iter(ins), None), next(iter(tos), None)
            path = "".join(f" {w} {e.name} ({e.supply or 'no supply'})" for w, e in (("from", a), ("to", b)) if e)
            self._find(problem, f"{inst.name} ({inst.cell}){path}: {detail}", a, b, cell=inst.name, cell_master=inst.cell)
        if off:
            fault("unpowered_crossing_cell", ", ".join(f"{p} is on {self.rail(inst, cell, p) or 'no supply'}" for p in off))
        elif cell.shifts:
            for p, q, _ in data:
                for o, r, _ in outs:
                    a, b = self.rail(inst, cell, q.power or ""), self.rail(inst, cell, r.power or "")
                    if a not in self.volts or b not in self.volts:
                        fault("unknown_limits", f"the library does not say which supplies {p} and {o} are on")
                        continue
                    va, vb = self.volts[a], self.volts[b]
                    rec.update(input={"supply": a, "millivolts": va}, output={"supply": b, "millivolts": vb})
                    flows = [(va, vb), *((self.volts[x.supply], self.volts[y.supply]) for x in ins for y in tos
                                         if x.supply and y.supply)]
                    if wrong := [f for f in flows if (cell.shifts == "LH" and f[0] > f[1])
                                 or (cell.shifts == "HL" and f[0] < f[1])]:
                        fault("reversed_level_shifter", f"it shifts {'up' if cell.shifts == 'LH' else 'down'}, the signal "
                                                        f"goes from {wrong[0][0]} to {wrong[0][1]} mV")
                        continue
                    for name, pin, power, v in ((p, q, q.power, va), (o, r, r.power, vb)):
                        if pin.range is None and cell.nominal.get(power) != v:
                            fault("unknown_limits", f"the library states no voltage range for {name} at {v} mV")
                        elif pin.range and not pin.range[0] <= v <= pin.range[1]:
                            fault("level_shifter_out_of_range",
                                  f"{name} at {v} mV, qualified from {pin.range[0]} to {pin.range[1]} mV")
                    enable = cell.isolates or any(x.shifter == "enable" for x in cell.pins.values())
                    if self.can_be_off(a, b) and not enable:
                        k = self.approval(self.owner[a], self.owner[b], self.nets.find(inst.conns[p]), "isolation")
                        if k is None:
                            fault("missing_isolation", f"{a} can be off while {b} is on, and it has no enable pin")
                        else:
                            self.used[k] += 1
        self.shifters.append({**rec, "status": self.faults.get(inst.name, "qualified")})

    def _pair(self, net: str, a: End, b: End) -> None:
        """One driver ``a`` and one receiver ``b`` on two supplies."""
        da, db, va, vb = self.owner[a.supply], self.owner[b.supply], self.volts[a.supply], self.volts[b.supply]
        kind = "low_to_high" if va < vb else "high_to_low" if va > vb else "same_voltage"
        by, needs = {}, []
        if not (how := self.takes(a, b)):
            needs.append("level_shifter")
        else:
            by["level"] = how
        if self.can_be_off(a.supply, b.supply):
            iso = b.cell is not None and (b.pin.isolation == "data" or (b.pin.shifter == "data" and any(
                p.shifter == "enable" for p in b.cell.pins.values())))
            if iso:
                by["isolation"] = b.inst
            else:
                needs.append("isolation")
        for need in list(needs):
            if (k := self.approval(da, db, net, need)) is not None:
                self.used[k] += 1
                by[need] = f"direct_crossings[{k}]"
                needs.remove(need)
        status = "qualified" if not needs else "failed"
        self.counts[da, db, kind, status] += 1
        self.crossings.append({"net": net, "kind": kind, "status": status, "driver": self.side(a), "receiver": self.side(b),
                               **({"by": by} if by else {}), **({"needs": needs} if needs else {})})
        if not needs:
            return
        ends = [e for e in (b, a) if e.cell is not None and e.cell.crossing]
        if net in self.shorted or any(self.faults.get(e.inst) in MISPLACED for e in ends):
            return  # it follows from a fault already reported
        for need in needs:
            # a crossing cell at one end: there is one, but not where it helps
            at = next((e for e in ends if (e.cell.shifts if need == "level_shifter" else e.cell.isolates)
                       and "enable" not in (e.pin.shifter, e.pin.isolation)), None)
            where = f"{a.name} ({da}, {a.supply}, {va} mV) drives {b.name} ({db}, {b.supply}, {vb} mV) on {net}"
            why = f"{kind.replace('_', ' ')} without a level shifter" if need == "level_shifter" else \
                f"{a.supply} can be off while {b.supply} is on, without isolation"
            self._find("wrong_supply_on_crossing_cell" if at else f"missing_{need}", f"{where}: {why}" + (
                f"; {at.inst} ({at.cell.name}) is on the wrong side or supply" if at else "; the enable must work while "
                f"{a.supply} is off" if need == "isolation" and "enable" in (b.pin.shifter, b.pin.isolation) else ""),
                a, b, net=net, needs=need,
                **({"cell": at.inst, "cell_master": at.cell.name} if at else {}))

    def _shorts(self) -> None:
        """Nets that tie two supplies together."""
        self.shorted = set()
        for root, rails in self.rails.items():
            if len(rails) > 1:
                self.shorted.add(root)
                self._find("domain_short", f"supplies {sorted(rails)} are one net", net=root)
            for e in self.ends.get(root, ()):
                if e.drives and e.inst and e.pin.direction == "output":
                    self._find("domain_short", f"{e.name} drives supply {rails[0]}", e, net=rails[0])
        for net, ends in self.ends.items():
            outs = [e for e in ends if e.pin.direction == "output" and e.supply]
            for e in outs[1:]:
                if e.supply != outs[0].supply:
                    self.shorted.add(net)
                    self._find("domain_short", f"{outs[0].name} ({outs[0].supply}) and {e.name} ({e.supply}) both drive "
                                               f"{net}", outs[0], e, net=net)

    def run(self) -> dict:
        self.by_name = {i.name: i for i in self.module.instances}
        self._shorts()
        for inst in self.module.instances:
            cell = self.cells.get(inst.cell)
            if cell is not None and cell.crossing:
                self._shifter(inst, cell)
        same = analog = undriven = 0
        for net, ends in self.ends.items():
            tied = [r for r in self.rails.get(net, ()) if r in self.volts]  # an input tied to a supply: its domain drives it
            ends = [*ends, *(End(r, "", None, libpower.Pin("output"), r, None) for r in tied[:1])]
            if net in self.rails and not tied:  # a ground: 0 V in every domain
                continue
            drivers, loads = [e for e in ends if e.drives], [e for e in ends if e.loads]
            undriven += bool(loads) and not drivers and not all(e.io for e in loads)
            if not drivers or not loads or len(ends) == 1:
                continue
            if net in self.analog:
                analog += 1
                continue
            ring = all(e.io for e in ends)  # the pad ring's own wiring, by abutment or inside one pad
            for e in ends:
                if e.supply is None and e.inst not in self.faults and not ring:
                    self.unknown.setdefault((e.cell.name, e.why), []).append((e.inst, e.name.rpartition("/")[2]))
            for a in drivers:
                for b in loads:
                    if a is b or a.supply is None or b.supply is None or (ring and a.inst == b.inst):
                        continue
                    if a.supply == b.supply and (not b.pin.level or not b.cell or self.takes(a, b)):
                        same += 1
                    else:
                        self._pair(net, a, b)
        for (master, why), where in self.unknown.items():
            insts, pins = sorted({i for i, _ in where}), sorted({p.partition("[")[0] for _, p in where if p})
            self._find("unknown_supply" if pins else "unknown_cell",
                       f"{master}: " + (f"{', '.join(pins[:8])}{' ...' if len(pins) > 8 else ''}: " if pins else "") + why
                       + f" ({len(insts)} instance(s), e.g. {insts[0]})"
                       + ("; name the pins in a domain's signals" if pins else ""),
                       master=master, pins=pins, instances=insts[:20])
        for name, p in self.intent.signal_patterns():
            if not self.used[p]:
                self._find("unused_signals", f"signals of {name}: {p!r} matches no port and no macro or pad pin")
        order = {p: k for k, p in enumerate(UNQUALIFIED)}
        self.findings.sort(key=lambda f: order.get(f["problem"], -1))  # what is wrong before what is unknown
        bad = [f for f in self.findings if f["problem"] not in UNQUALIFIED]
        return {"status": "failed" if bad else "inconclusive" if self.findings else "passed",
                "same_supply": same, "analog_nets": analog, "undriven_nets": undriven,
                "interfaces": [{"from": a, "to": b, "kind": k, "status": s, "count": n}
                               for (a, b, k, s), n in sorted(self.counts.items())],
                "crossing_cells": self.shifters, "crossings": self.crossings, "findings": self.findings,
                "problems": dict(Counter(f["problem"] for f in self.findings)),
                "direct_crossings": [{**x, "count": self.used[k]} for k, x in enumerate(self.direct)]}


def check(intent, module, cells, **kw) -> dict:
    """Every signal of ``module`` between two of the intent's supplies (see ``Checker``)."""
    return Checker(intent, module, cells, **kw).run()


def candidates(finding: dict, offers: dict) -> list[str]:
    """Crossing cells of ``offers`` ({master: libpower.Cell}) that could qualify a finding's driver and receiver."""
    a, b = (finding.get(k, {}).get("millivolts") for k in ("driver", "receiver"))
    if finding.get("needs") == "isolation":
        return sorted(n for n, c in offers.items() if c.isolates)
    if finding.get("needs") != "level_shifter" or not a or not b:
        return []

    def fits(c):
        ways = [(p, o) for p in c.pins.values() if p.shifter == "data" for o in c.pins.values() if o.direction == "output"]
        return c.shifts in ("HL_LH", "LH" if a < b else "HL") and any(
            p.range and o.range and p.range[0] <= a <= p.range[1] and o.range[0] <= b <= o.range[1] for p, o in ways)
    return sorted(n for n, c in offers.items() if fits(c))


def sided(intent) -> bool:
    """Whether it matters which of two domains a buffer between them is in."""
    return len({d.millivolts for d in intent.domains.values()}) > 1 or any(d.always_on for d in intent.domains.values())


def rehome(intent, module, cells, homes: dict, original, direct=()) -> tuple[dict, list]:
    """Which domain the tools' buffers belong in, so that a crossing stays where the design has its crossing cell or
    its approval: ({buffer: region} to move, [buffer] that no region may take in for standing in it). A buffer of the
    core moves to the region at its other end when only that makes the crossing legal; the design's own cells and the
    buffers of a region stay. ``homes``: {added cell: region} so far."""
    regions = {d.name: d.supply for d in intent.regions}
    moves: dict = {}
    while True:
        c = Checker(intent, module, cells, direct=direct, homes={**homes, **moves}, original=original)
        new = {}
        for f in c.run()["findings"]:
            if "needs" not in f:
                continue
            for end, other in (("driver", "receiver"), ("receiver", "driver")):
                inst, to = f[end]["pin"].rpartition("/")[0], f[other]["domain"]
                if inst in c.by_name and inst not in original and inst not in moves and inst not in homes and to in regions:
                    new.setdefault(inst, to)
        if not new:
            break
        moves.update(new)

    def illegal(a, b, net):
        """Whether a plain buffer's pin on supply ``b`` may not be driven from supply ``a``."""
        pair = owner[a], owner[b]
        return (c.volts[a] != c.volts[b] and c.approval(*pair, net, "level_shifter") is None) or (
            c.can_be_off(a, b) and c.approval(*pair, net, "isolation") is None)
    owner, stay = c.owner, set()
    for net, ends in c.ends.items():
        for e in ends:
            if not e.inst or e.inst in original or e.inst in moves or e.inst in homes or e.inst in stay:
                continue
            for x in ends:
                if x is e or not x.supply or not (x.drives and e.loads or x.loads and e.drives):
                    continue
                if any(r != x.supply and (illegal(x.supply, r, net) if x.drives and e.loads else illegal(r, x.supply, net))
                       for r in regions.values()):
                    stay.add(e.inst)
    return moves, sorted(stay)


# ------------------------------------------------------------------- stages
# ``files``: the (Liberty, LEF) files of the design's cells, sipath.tools.openroad.tcl.described
def _design(ctx, netlist: str, files: tuple):
    module = read_verilog(netlist, ctx.design.top, header_ports=True)
    return module, libpower.cells({i.cell for i in module.instances}, *files)


def _record(ctx, intent, stage: str, res: dict, libs) -> tuple[dict, str]:
    """``<stage>_crossings.json`` and the step's summary of it."""
    offers = None
    for f in res["findings"][:LISTED]:
        if f.get("needs") and "cell" not in f:
            offers = libpower.liberty(libs) if offers is None else offers
            f["candidates"] = candidates(f, offers)[:4]
    n = {k: len(res[k]) for k in ("crossings", "findings", "crossing_cells")}
    order = sorted(res["crossings"], key=lambda x: x["status"] == "qualified")
    rec = {"stage": stage, "schema": SCHEMA, "intent": intent.record()["digest"], **res,
           "crossings": order[:LISTED], "findings": res["findings"][:LISTED], "crossing_cells": res["crossing_cells"][:LISTED],
           "crossing_count": n["crossings"], "finding_count": n["findings"], "crossing_cell_count": n["crossing_cells"]}
    path = ctx.path(f"{stage}_crossings.json")
    with open(path, "w") as f:
        json.dump(rec, f, indent=1)
    ctx.outputs["crossings"] = {"file": path, **{k: rec[k] for k in ("status", "crossing_count", "finding_count",
                                                                   "problems", "interfaces")}}
    ctx.metrics["crossing_findings"] = n["findings"]
    return rec, path


def _summary(rec: dict) -> str:
    if not rec["finding_count"]:
        return f"{rec['crossing_count']} signals between domains qualified"
    return (f"{rec['finding_count']} finding(s) ({', '.join(f'{v} {k}' for k, v in rec['problems'].items())}), "
            f"e.g. {rec['findings'][0]['detail']}")


def before_layout(ctx, stage: str, netlist: str, files: tuple) -> None:
    """Synthesis' and floorplan's check, with the supplies the design file gives: raises on any finding."""
    intent = resolve(ctx.design, ctx.pdk)
    if intent is None:
        return
    d = ctx.design
    module, cells = _design(ctx, netlist, files)
    res = check(intent, module, cells, direct=d.direct_crossings, analog=d.analog_nets)
    rec, path = _record(ctx, intent, stage, res, files[0])
    if rec["finding_count"]:
        lines = "\n  ".join(f"{f['problem']}: {f['detail']}" + (f" (e.g. {', '.join(f['candidates'])})" if f.get("candidates") else "")
                            for f in rec["findings"][:12])
        raise CrossingError(f"{stage}: {rec['finding_count']} crossing(s) between power domains are not qualified "
                            f"({path}):\n  {lines}")


def buffers(ctx, netlist: str, homes: dict, files: tuple) -> tuple[dict, list]:
    """``rehome`` for the netlist a layout step just wrote."""
    original = netlist_names(ctx)
    if original is None:  # nothing tells the tools' cells from the design's
        return {}, []
    return rehome(resolve(ctx.design, ctx.pdk), *_design(ctx, netlist, files), homes, original, ctx.design.direct_crossings)


def verify(ctx, powered: str, files: tuple) -> str | None:
    """Signoff's check, with the supplies of the powered netlist: the required check ``crossings``. Returns the
    failure, None when it passes or the design has no domains."""
    d = ctx.design
    intent = resolve(d, ctx.pdk)
    if intent is None:
        return None
    module, cells = _design(ctx, powered, files)
    res = check(intent, module, cells, direct=d.direct_crossings, analog=d.analog_nets, powered=True,
                original=netlist_names(ctx))
    rec, path = _record(ctx, intent, "signoff", res, files[0])
    ctx.outputs.setdefault("checks", {})["crossings"] = {
        "status": rec["status"], "required": True, "detail": _summary(rec), "evidence": [path, powered]}
    return f"crossings: {_summary(rec)}" if rec["finding_count"] else None
