"""Power domains: which rails supply every cell, macro and pad (docs/power-domains.md, #739).

A design file without ``power_domains`` keeps the single VDD/VSS domain and none of this runs. With it, every stage
asks the same ``Intent`` (``resolve``):

* synthesis keeps the blocks a domain owns apart (``boundary_lines``), so their cells keep the block's name;
* implementation gives such a block its own rows and grid, and connects each supply pin by the domain of its cell
  (``connect_tcl``) instead of one rule for the whole chip;
* signoff reads the powered netlist back and compares each supply pin with the intent (``audit``).

Net names in the design file are the ones macros and pads use too: before ``supply_names``.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field

from . import libpower

SCHEMA = 1
CORE = ("VDD", "VSS")  # the pair the PDK's standard-cell rules name
REGION_MARGIN_ROWS = 6  # row heights OpenROAD keeps free around a region with rows of its own
SEP = "."  # hierarchy in a flat netlist's instance names
CROSSING_CELLS = ("level_shifter", "isolation")  # what direct_crossings can do without


class PowerIntentError(ValueError):
    """The power domains do not describe one supply for everything; the message lists every problem."""


@dataclass
class Domain:
    name: str
    supply: str  # the net, supply_names applied
    ground: str
    millivolts: int
    always_on: bool = False
    instances: list = field(default_factory=list)
    macros: list = field(default_factory=list)  # instance names, patterns expanded
    pads: list = field(default_factory=list)
    region: tuple | None = None
    pins: dict = field(default_factory=dict)  # more supply pins of its standard cells: regex -> net
    signals: list = field(default_factory=list)  # ports and macro or pad pins at this domain's level: patterns


@dataclass
class Intent:
    """The design's power domains, resolved: patterns expanded, nets renamed, every macro and pad owned."""
    domains: dict  # name -> Domain
    core: str
    cell_rules: dict  # domain -> [(pin regex, net)] of its standard cells
    macro_rules: dict  # macro -> [(pin regex, net)]
    pad_rules: list  # [(pin regex, net)] of every IO cell

    @property
    def supplies(self) -> list[str]:
        return [d.supply for d in self.domains.values()]

    @property
    def grounds(self) -> list[str]:
        return list(dict.fromkeys(d.ground for d in self.domains.values()))

    @property
    def rails(self) -> list[str]:
        return [*self.supplies, *self.grounds]

    @property
    def regions(self) -> list[Domain]:
        return [d for d in self.domains.values() if d.region]

    @property
    def blocks(self) -> dict[str, str]:
        """Hierarchical path -> the domain that owns it and everything below."""
        return {path: d.name for d in self.domains.values() for path in d.instances}

    @property
    def owners(self) -> dict[str, str]:
        """Macro or pad -> its domain."""
        return {i: d.name for d in self.domains.values() for i in (*d.macros, *d.pads)}

    def block_of(self, name: str) -> str | None:
        """The domain of the deepest listed block that holds instance ``name``; None outside all of them."""
        blocks = self.blocks
        while name:
            if name in blocks:
                return blocks[name]
            name = name.rpartition(SEP)[0]
        return None

    def domain_of(self, name: str) -> str:
        """The domain of an instance of the design's netlist."""
        return self.owners.get(name) or self.block_of(name) or self.core

    def voltage(self, net: str) -> float | None:
        """Volts on a declared rail (0 on a ground), None on any other net."""
        if net in self.grounds:
            return 0.0
        return next((d.millivolts / 1000 for d in self.domains.values() if d.supply == net), None)

    def signal_patterns(self) -> list[tuple[str, str]]:
        """(domain, pattern) of every ``signals`` entry."""
        return [(d.name, p) for d in self.domains.values() for p in d.signals]

    def signal_domains(self, name: str) -> list[tuple[str, str]]:
        """The ``signals`` entries that name port or pin ``name``."""
        return [(d, p) for d, p in self.signal_patterns() if match_name(name, p)]

    def record(self) -> dict:
        """The resolved intent, as every stage writes it (schema 1). ``signals`` is not in it: it is for the crossing
        checks and changes nothing a layout is built from."""
        rec = {"schema": SCHEMA, "core": self.core,
               "domains": {d.name: {"supply": d.supply, "ground": d.ground, "millivolts": d.millivolts,
                                    "always_on": d.always_on, "instances": sorted(d.instances),
                                    "macros": sorted(d.macros), "pads": sorted(d.pads),
                                    "region": list(d.region) if d.region else None}
                           for d in self.domains.values()},
               "cell_pins": {k: [list(r) for r in v] for k, v in self.cell_rules.items()},
               "macro_pins": {k: [list(r) for r in v] for k, v in self.macro_rules.items()},
               "pad_pins": [list(r) for r in self.pad_rules]}
        rec["digest"] = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()[:16]
        return rec


# ------------------------------------------------------------------- resolve
def match_name(name: str, pattern: str) -> bool:
    """``*`` and ``?`` only: the brackets of a bus index are literal."""
    return fnmatch.fnmatchcase(name, pattern.replace("[", "[[]"))


def _millivolts(v) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        return None
    mv = round(v * 1000)
    return mv if mv > 0 and abs(v * 1000 - mv) < 1e-6 else None


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _domains(d, errors: list) -> dict:
    """The declared domains with their nets renamed; what is wrong with one alone goes to ``errors``."""
    out = {}
    for k, spec in enumerate(d.power_domains):
        name = spec.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_]\w*", name):
            errors.append(f"domain {k}: name must be an identifier, not {name!r}")
            continue
        if name in out:
            errors.append(f"{name}: declared twice")
            continue
        nets = [spec.get("supply"), spec.get("ground")]
        if not all(isinstance(n, str) and re.fullmatch(r"[A-Za-z_]\w*", n) for n in nets):
            errors.append(f"{name}: supply and ground must be net names, not {nets}")
            continue
        mv = _millivolts(spec.get("voltage"))
        if mv is None:
            errors.append(f"{name}: voltage must be a positive number of volts in whole millivolts, "
                          f"not {spec.get('voltage')!r}")
            continue
        region = spec.get("region")
        out[name] = Domain(name, d.net(nets[0]), d.net(nets[1]), mv, bool(spec.get("always_on")),
                           list(spec.get("instances") or []), list(spec.get("macros") or []),
                           list(spec.get("pads") or []), tuple(region) if region else None,
                           {p: d.net(n) for p, n in (spec.get("pins") or {}).items()},
                           list(spec.get("signals") or []))
    return out


def _signal_problems(d, domains: dict, errors: list) -> None:
    """``signals`` and ``direct_crossings``: what the description alone shows to be wrong with them."""
    owner, insts = {}, [m.inst for m in d.macros] + [p.inst for p in d.pads]
    for x in domains.values():
        for p in x.signals:
            if not isinstance(p, str) or not p:
                errors.append(f"{x.name}: signals {p!r} is not a port or a macro or pad pin (u_adc/D[*])")
            elif p in owner:
                errors.append(f"signals {p}: in both {owner[p]} and {x.name}")
            elif "/" in p and not any(match_name(i, p.rpartition("/")[0]) for i in insts):
                errors.append(f"{x.name}: signals {p!r} is a pin of no macro or pad")
            owner.setdefault(p, x.name)
    for k, x in enumerate(d.direct_crossings):
        at = f"direct_crossings[{k}]"
        if bad := [x.get(e) for e in ("from", "to") if x.get(e) not in domains]:
            errors.append(f"{at}: no domain {bad[0]!r}")
        elif x["from"] == x["to"]:
            errors.append(f"{at}: from and to are both {x['to']}")
        if not x.get("without") or set(x["without"]) - set(CROSSING_CELLS):
            errors.append(f"{at}: without must name what the crossing does without: {' or '.join(CROSSING_CELLS)}")
        if not str(x.get("reason") or "").strip():
            errors.append(f"{at}: needs a reason")


def _rail_problems(d, domains: dict, errors: list) -> str | None:
    """Rails: one owner per supply, no net both supply and ground, one core domain. Returns the core's name."""
    owner = {}
    for x in domains.values():
        if x.supply in owner:
            errors.append(f"{x.name}: supply {x.supply} already belongs to {owner[x.supply]}")
        owner.setdefault(x.supply, x.name)
    for x in domains.values():
        if x.ground in owner:
            errors.append(f"{x.name}: ground {x.ground} is the supply of {owner[x.ground]}")
    core = [x.name for x in domains.values() if (x.supply, x.ground) == (d.net(CORE[0]), d.net(CORE[1]))]
    if len(core) != 1:
        errors.append(f"one domain must be on the standard cells' own pair, supply {CORE[0]} and ground {CORE[1]} "
                      f"(it owns every cell no other domain names); found {core or 'none'}")
        return None
    return core[0]


def _expand(kind: str, names: list, domains: dict, errors: list) -> None:
    """The macros or pads each domain owns, by name; each instance needs exactly one owner."""
    owner = {}
    for x in domains.values():
        got = []
        for pattern in getattr(x, kind):
            hit = [n for n in names if isinstance(pattern, str) and match_name(n, pattern)]
            if not hit:
                errors.append(f"{x.name}: {kind} {pattern!r} matches nothing")
            got += hit
        for n in dict.fromkeys(got):
            if n in owner:
                errors.append(f"{kind} {n}: owned by both {owner[n]} and {x.name}")
            owner.setdefault(n, x.name)
        setattr(x, kind, list(dict.fromkeys(got)))
    if missing := [n for n in names if n not in owner]:
        errors.append(f"{kind} without a domain: {missing[:8]}" + (f" and {len(missing) - 8} more"
                                                                    if len(missing) > 8 else ""))


def _block_problems(d, pdk, domains: dict, core: str | None, errors: list) -> None:
    """Blocks of standard cells on another rail: one owner per path, and a region this flow can build."""
    owner = {}
    for x in domains.values():
        for path in x.instances:
            if not isinstance(path, str) or not all(path.split(SEP)) or re.search(r"[\s*?/\\]", path):
                errors.append(f"{x.name}: instances {path!r} is not a hierarchical path (a.b, no patterns)")
            elif path in owner:
                errors.append(f"instances {path}: owned by both {owner[path]} and {x.name}")
            owner.setdefault(path, x.name)
        if x.name == core:
            if x.region:
                errors.append(f"{x.name}: the core domain has the die's rows, not a region")
            continue
        if bool(x.instances) != bool(x.region):
            errors.append(f"{x.name}: instances and region go together (the box, in um, for the block's own rows)")
    volts = (getattr(pdk, "voltages", None) or {}).get("core") if pdk is not None else None
    if volts and core and domains[core].millivolts != round(volts * 1000):
        errors.append(f"{core}: the design's own standard cells would run at {domains[core].millivolts / 1000:g} V, "
                      f"the PDK's library is for {volts:g} V")
    regions = [x for x in domains.values() if x.region and x.name != core]
    if not regions:
        return
    if d.mode != "macro" or d.is_core or d.floorplan_def or d.harness or not d.die:
        errors.append(f"region {regions[0].name}: standard cells on a second rail need an embedded macro with a die "
                      "box (mode: macro, die, no is_core, floorplan_def or harness)")
        return
    if not d.pdn.enable_rails or d.pdn.rings:
        errors.append(f"region {regions[0].name}: needs standard-cell rails and no core ring (pdn)")
    for k, x in enumerate(regions):
        r = x.region
        if len(r) != 4 or not (d.die[0] <= r[0] < r[2] <= d.die[2] and d.die[1] <= r[1] < r[3] <= d.die[3]):
            errors.append(f"{x.name}: region {list(r)} must be an ordered box inside the die")
            continue
        for y in regions[:k]:
            if len(y.region) == 4 and _overlap(r, y.region):
                errors.append(f"regions of {y.name} and {x.name} overlap")
        if volts and x.millivolts != round(volts * 1000):
            errors.append(f"{x.name}: its standard cells would run at {x.millivolts / 1000:g} V, the PDK's library is "
                          f"for {volts:g} V")
        if core and x.ground != domains[core].ground:
            errors.append(f"{x.name}: ground {x.ground}: its standard cells stand in the die's substrate, on the core's "
                          f"{domains[core].ground}")
        if x.name.lower() == "core":
            errors.append(f"{x.name}: the power grid keeps this name for the die's own rows")
        if hit := [g.name for g in d.groups if g.kind == "fence" and g.box and _overlap(r, g.box)]:
            errors.append(f"{x.name}: its region overlaps fence {hit[0]}")
        if x.name in {g.name for g in d.groups}:
            errors.append(f"{x.name}: a group has the same name")


def _rules(mapping: dict, rename, rails: set, what: str, errors: list) -> list:
    """[(pin pattern, net)] of a supply map, its nets through ``rename``; each must be a declared rail."""
    out = []
    for pattern, net in mapping.items():
        try:
            re.compile(pattern)
        except re.error as e:
            errors.append(f"{what}: pin pattern {pattern!r}: {e}")
            continue
        net = rename(net)
        if net not in rails:
            errors.append(f"{what}: pin {pattern} is on {net}, which no domain declares")
        out.append((pattern, net))
    return out


def _pdk_rules(d, pdk, x: Domain, rails: set, errors: list) -> list:
    """Supply pins of domain ``x``'s standard cells: the PDK's pins on this domain's pair, and its own ``pins``."""
    pair = {d.net(CORE[0]): x.supply, d.net(CORE[1]): x.ground}
    out = []
    for p in getattr(pdk, "power_pins", None) or []:
        net = pair.get(d.net(p["net"]))
        if net is None:
            errors.append(f"the PDK puts standard-cell pin {p['pin']} on {p['net']}, neither {CORE[0]} nor {CORE[1]}")
            continue
        out.append((p["pin"], net))
    return out + _rules(x.pins, str, rails, f"{x.name}.pins", errors)


def analyze(d, pdk=None) -> tuple[Intent | None, list[str]]:
    """(the resolved intent or None, everything wrong with it). Reads the description only, no netlist."""
    if not d.power_domains:
        return None, ["direct_crossings needs power_domains"] if getattr(d, "direct_crossings", None) else []
    errors: list[str] = []
    if d.layout:
        errors.append("a layout from another flow keeps its own supply connections")
    domains = _domains(d, errors)
    core = _rail_problems(d, domains, errors)
    _expand("macros", [m.inst for m in d.macros], domains, errors)
    _expand("pads", [p.inst for p in d.pads], domains, errors)
    _block_problems(d, pdk, domains, core, errors)
    _signal_problems(d, domains, errors)
    rails = {n for x in domains.values() for n in (x.supply, x.ground)}
    named = {d.net(n) for n in CORE}
    logical = {n for spec in d.power_domains for n in (spec.get("supply"), spec.get("ground")) if isinstance(n, str)}
    if len({d.net(n) for n in logical}) < len(logical):
        errors.append(f"supply_names gives two rails one net: {({n: d.net(n) for n in sorted(logical)})}")
    macros = {m.inst: _rules(m.supplies, d.net, rails, f"macro {m.inst}", errors) for m in d.macros}
    pads = _rules(d.pad_supplies, d.net, rails, "pad_supplies", errors)
    cells = {x.name: _pdk_rules(d, pdk, x, rails, errors) for x in domains.values()} if pdk is not None else {}
    for x in domains.values():
        for kind, rules in (("macros", lambda i: macros[i]), ("pads", lambda i: pads)):
            bad = [i for i in getattr(x, kind) if not {x.supply, x.ground} <= {n for _, n in rules(i)}]
            if bad:
                errors.append(f"{x.name}: {kind} {bad[:4]} have no pin on both {x.supply} and {x.ground}")
    built = named | {x.supply for x in domains.values() if x.region} | set(d.analog_supplies)
    for i, rules in macros.items():
        if loose := sorted({n for _, n in rules if n in rails} - built):
            errors.append(f"macro {i}: nothing connects it to {loose}, which has no grid of its own (list it in "
                          "analog_supplies to have it routed)")
    if stray := sorted(set(d.analog_supplies) - rails):
        errors.append(f"analog_supplies {stray}: no domain declares them")
    used = named | {n for rules in (*macros.values(), pads) for _, n in rules} | \
        {n for x in domains.values() for n in ([x.supply, x.ground] if x.instances else [])} | \
        {n for x in domains.values() for n in x.pins.values()}
    if idle := [x.name for x in domains.values() if x.supply not in used]:
        errors.append(f"nothing is on the supply of {idle}")
    if errors or core is None:
        return None, errors
    return Intent(domains, core, cells, macros, pads), []


def problems(d, pdk=None) -> list[str]:
    """What is wrong with the design's ``power_domains``, one line each."""
    return [f"power_domains: {e}" for e in analyze(d, pdk)[1]]


def resolve(d, pdk) -> Intent | None:
    """The design's intent, None without ``power_domains``. Raises PowerIntentError listing every problem."""
    intent, errors = analyze(d, pdk) if getattr(d, "power_domains", None) else (None, [])
    if errors:
        raise PowerIntentError("power_domains:\n  " + "\n  ".join(errors))
    return intent


def region_names(d) -> list[str]:
    """The voltage regions of the design: kept exclusive like fences."""
    return [x["name"] for x in getattr(d, "power_domains", None) or [] if x.get("region")]


# ----------------------------------------------------------------- synthesis
def paths(d) -> list[str]:
    """The hierarchical paths the design's domains name."""
    return sorted({p for x in getattr(d, "power_domains", None) or [] for p in x.get("instances") or []})


def _modules(d) -> list[str]:
    """The module ``uniquify`` makes of each block (its path under the top), brackets literal in a selection."""
    return [re.sub(r"([\[\]])", r"\\\1", f"{d.top}.{p}") for p in paths(d)]


def boundary_lines(d) -> list[str]:
    """Yosys lines after ``hierarchy``: each block a domain owns becomes a module of its own that flattening skips.
    Optimization and mapping then stay on their side of the boundary. An unknown block stops here."""
    blocks = _modules(d)
    return ["uniquify", *(f"select -assert-mod-count 1 {b}" for b in blocks),
            *(f"setattr -mod -set keep_hierarchy 1 {b}" for b in blocks)] if blocks else []


def flatten_lines(d) -> list[str]:
    """Yosys lines after mapping: the blocks' cells named, then flattened under the block's name. The names flattening
    leaves for the blocks' ports go before ``insbuf`` would put a buffer on each, the clock's too."""
    blocks = _modules(d)
    return [*(f"rename -enumerate {b}/c:*" for b in blocks), *(f"setattr -mod -unset keep_hierarchy {b}" for b in blocks),
            "flatten", "opt_clean -purge"] if blocks else []


def check_members(intent: Intent, names) -> dict:
    """{domain: standard cells} of a netlist's instance ``names``; a block with no cell is an error."""
    counts, seen = dict.fromkeys(intent.domains, 0), set()
    owners, blocks = intent.owners, intent.blocks
    for name in names:
        if name in owners:
            continue
        counts[intent.block_of(name) or intent.core] += 1
        parts = name.split(SEP)
        seen.update(SEP.join(parts[:k]) for k in range(1, len(parts) + 1))
    if empty := sorted(set(blocks) - seen):
        raise PowerIntentError(f"power_domains: instances {empty} name no cell of the netlist "
                               "(a block's cells are named <block>.<cell>)")
    return counts


def write_record(ctx, intent: Intent, stage: str, **more) -> dict:
    """The stage's record: the resolved intent and what the stage adds, in ``<stage>_power.json``."""
    rec = {"stage": stage, **intent.record(), **more}
    path = ctx.path(f"{stage}_power.json")
    with open(path, "w") as f:
        json.dump(rec, f, indent=1)
    ctx.outputs["power_domains"] = {"file": path, "digest": rec["digest"], **more}
    return rec


# ---------------------------------------------------------------- power grid
def strap_columns(st, low: float) -> tuple[float, float]:
    """(centre of a ground strap, centre of a supply strap) of the core straps ``st`` that start at ``low``."""
    first = low + st.offset
    apart = st.pitch / 2 if st.spacing is None else st.width + st.spacing
    return (first + apart, first) if st.starts_with == "POWER" else (first, first + apart)


def region_strap(st, low: float, lo: float, hi: float) -> dict | None:
    """The straps of a region from ``lo`` to ``hi`` (um) under core straps ``st`` that start at the core's ``low``
    edge: grounds in line with the core's, so that they can be joined, and the supply in the middle of the wider gap
    beside them, clear of the core's supply. None when the region holds no such pair."""
    ground, power = strap_columns(st, low)
    after = (power - ground) % st.pitch  # from a ground to the core supply after it
    before = st.pitch - after
    right = after > before - 1e-6
    apart = (after if right else before) / 2
    half = st.width / 2
    # the first ground in the region that has its supply in the region too
    room = lo + half + (0 if right else apart)
    first = ground + math.ceil((room - ground) / st.pitch - 1e-9) * st.pitch
    if first + half + (apart if right else 0) > hi:
        return None
    return {"offset": round((first if right else first - apart) - lo, 3), "spacing": round(apart - st.width, 3),
            "pitch": st.pitch, "starts_with": "GROUND" if right else "POWER"}


def ground_bridges(shapes, region, net: str, layer: str, vertical: bool) -> list[tuple]:
    """Boxes that join the straps of ``net`` inside ``region`` to the core's in line with them. ``shapes``: [(net,
    layer, box)], all in DBU."""
    a, b = (0, 1) if vertical else (1, 0)  # across the strap, along it
    boxes = [r for n, ly, r in shapes if n == net and ly == layer]
    boxes = [r for r in boxes if r[b + 2] - r[b] > r[a + 2] - r[a]]
    # the region's own may run on to the die's edge; the core's stop at the free rows around it
    inside = [r for r in boxes if _overlap(r, region)]
    out = []
    for r in inside:
        line = [o for o in boxes if o not in inside and o[a] == r[a] and o[a + 2] == r[a + 2]]
        for below in (True, False):
            near = [o for o in line if (o[b + 2] <= r[b] if below else o[b] >= r[b + 2])]
            if not near:
                continue
            o = max(near, key=lambda v: v[b + 2]) if below else min(near, key=lambda v: v[b])
            box = [0, 0, 0, 0]
            box[a], box[a + 2] = r[a], r[a + 2]
            box[b], box[b + 2] = (o[b + 2], r[b]) if below else (r[b + 2], o[b])
            out.append(tuple(box))
    return out


# -------------------------------------------------------------- verification
def audit(intent: Intent, module, masters: dict, original=None) -> dict:
    """Every supply pin of the powered netlist ``module`` against the intent. ``masters``: ``lef_supplies``.
    ``original``: the names of the design's own cells; others were added by the tools and may be in any domain, but
    wholly in one. Returns {cells, added, checked_pins, findings}."""
    owners, cells, added, pins, findings = intent.owners, dict.fromkeys(intent.domains, 0), {}, 0, []
    rails = {**{n: "POWER" for n in intent.supplies}, **{n: "GROUND" for n in intent.grounds}}

    def nets(rules, pin):
        return {n for p, n in rules if re.search(p, pin)}
    for inst in module.instances:
        if inst.cell not in masters:
            findings.append(f"{inst.name}: {inst.cell} has no LEF to take supply pins from")
            continue
        kind, want = masters[inst.cell]
        got = {p: inst.conns.get(p) for p in want}
        pins += len(got)
        # an IO cell: a pad, or a corner or filler of the ring (its bus pins with no rule are the ring's own)
        io = kind.startswith("PAD") or (kind.startswith("ENDCAP ") and bool(intent.pad_rules))
        if io or inst.name in owners:
            rules = intent.pad_rules if io else intent.macro_rules[inst.name]
            for p, n in got.items():
                expected = nets(rules, p)
                if expected != {n} and (expected or not io):
                    findings.append(f"{inst.name}/{p}: on {n}, expected {sorted(expected) or 'a declared rail'}")
                elif rails.get(n, want[p]) != want[p]:
                    findings.append(f"{inst.name}/{p}: a {want[p]} pin on {n}")
            continue
        if kind.startswith("BLOCK"):
            findings.append(f"{inst.name}: a macro no domain owns")
            continue
        block = intent.block_of(inst.name)
        fits = [k for k, rules in intent.cell_rules.items() if all(nets(rules, p) == {n} for p, n in got.items())]
        if block or original is None or inst.name in original:
            home = block or intent.core
            cells[home] += 1
            if home not in fits:
                bad = [f"{p} on {n}" for p, n in got.items() if nets(intent.cell_rules[home], p) != {n}]
                findings.append(f"{inst.name}: in {home}, but {', '.join(bad)}")
        elif not got:
            continue  # no supply pins: nothing to belong to
        elif not fits:
            findings.append(f"{inst.name} (added by the tools): its pins are in no single domain: {got}")
        else:
            home = intent.core if intent.core in fits else fits[0]  # one that names the same nets, e.g. for an antenna
            added[home] = added.get(home, 0) + 1                    # diode, which has the shared ground alone
    return {"cells": cells, "added": added, "checked_pins": pins, "findings": findings}


def lef_supplies(paths) -> dict:
    """{master: (its CLASS, {supply pin: POWER|GROUND})} of the LEF files."""
    return {name: (kind, {p: use for p, (_, use) in pins.items() if use in ("POWER", "GROUND")})
            for name, (kind, pins) in libpower.lef(paths).items()}


def source_netlist(ctx) -> str | None:
    """The netlist the layout is built from: synthesis' or the design's own."""
    try:
        return ctx.ancestor_output("netlist") or ctx.design.netlist
    except KeyError:
        return ctx.design.netlist


def netlist_names(ctx) -> set | None:
    """The instance names of the netlist the layout was built from; None when there is no such file."""
    from .netlist import read_verilog
    source = source_netlist(ctx)
    return {i.name for i in read_verilog(source, ctx.design.top).instances} if source and os.path.isfile(source) else None


def verify(ctx, powered: str, lefs) -> str | None:
    """Signoff's check: the powered netlist read back against the intent. Recorded as the ``power_domains`` check;
    returns the failure, None when it passes or the design has no domains. ``lefs``: the design's LEF files."""
    d = ctx.design
    intent = resolve(d, ctx.pdk)
    if intent is None:
        return None
    from .netlist import read_verilog
    res = audit(intent, read_verilog(powered, d.top), lef_supplies(f for f in lefs if os.path.isfile(f)),
                netlist_names(ctx))
    try:
        before = (ctx.ancestor_output("power_domains") or {}).get("digest")
    except KeyError:
        before = None
    if before != intent.record()["digest"]:
        res["findings"].insert(0, f"the layout was built with another power intent ({before or 'none recorded'})")
    n = len(res["findings"])
    res.update(findings=res["findings"][:200], finding_count=n)
    rec = write_record(ctx, intent, "signoff", **res)
    detail = f"{n} finding(s), e.g. {res['findings'][0]}" if n else \
        f"{res['checked_pins']} supply pins on their domains' nets"
    ctx.outputs.setdefault("checks", {})["power_domains"] = {
        "status": "failed" if n else "passed", "required": True, "detail": detail,
        "evidence": [ctx.path("signoff_power.json"), powered]}
    ctx.metrics["power_domain_findings"] = rec["finding_count"]
    return f"power_domains: {detail}" if n else None
