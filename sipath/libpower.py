"""What the libraries declare about supplies and signal levels: the supply of each pin, level shifters with their
direction and voltage ranges, isolation cells (docs/power-domains.md, #740).

Read from the Liberty and LEF text of the cells a netlist uses. Voltages are whole millivolts. What a library leaves
out stays None: ``sipath.crossings`` takes an unknown limit as not qualified."""
from __future__ import annotations

import functools
import os
import re
from dataclasses import dataclass, field

_SKIP = re.compile(r'("(?:\\.|[^"\\])*")|/\*.*?\*/', re.S)
_CELL = re.compile(r'\bcell\s*\(\s*"?([^")\s]+)"?\s*\)\s*\{')
_GROUP = re.compile(r'\b(pin|bus|bundle|pg_pin)\s*\(\s*([^)]*?)\s*\)\s*\{')
_TEST = re.compile(r"\btest_cell\s*\([^)]*\)\s*\{")
_DIRECTION = {"input": "input", "output": "output", "inout": "inout", "tristate": "output"}
POWER = {"primary_power", "backup_power", "internal_power"}
GROUND = {"primary_ground", "backup_ground", "internal_ground"}


@dataclass
class Pin:
    direction: str = ""  # input, output, inout; "" unknown
    power: str | None = None  # the cell's supply pin that sets this pin's level (related_power_pin)
    ground: str | None = None
    level: str | None = None  # the supply pin whose voltage an input expects (input_signal_level)
    range: tuple | None = None  # (lowest, highest) signal or output voltage, mV
    accepts: tuple | None = None  # (vih, vimax) of an input's declared input_voltage, mV
    shifter: str = ""  # data or enable pin of a level shifter
    isolation: str = ""  # data or enable pin of an isolation cell


@dataclass
class Cell:
    name: str
    kind: str = ""  # LEF CLASS
    pins: dict = field(default_factory=dict)  # signal pin -> Pin
    supplies: dict = field(default_factory=dict)  # supply pin -> POWER or GROUND
    main: tuple = ()  # its power pins that are not wells
    nominal: dict = field(default_factory=dict)  # supply pin -> mV the library was characterized at
    shifts: str = ""  # level_shifter_type: LH, HL, HL_LH; "" for other cells
    isolates: bool = False
    liberty: bool = False

    @property
    def crossing(self) -> bool:
        """A cell made to stand between two supplies."""
        return bool(self.shifts) or self.isolates

    def pin(self, name: str) -> Pin | None:
        """A pin, or the bus it is a bit of."""
        return self.pins.get(name) or self.pins.get(name.partition("[")[0])


def _mv(volts: str, scale: float) -> int | None:
    try:
        return round(float(volts) * scale)
    except ValueError:  # an expression such as 0.7 * VDD
        return None


def _end(text: str, start: int) -> int:
    """Index of the brace that closes the group whose content starts at ``start``."""
    depth = 1
    for m in re.compile(r"[{}]").finditer(text, start):
        depth += 1 if m[0] == "{" else -1
        if not depth:
            return m.start()
    return len(text)


def _attributes(body: str) -> dict:
    return {k: v.strip().strip('"').strip() for k, v in re.findall(r"\b(\w+)\s*:\s*([^;\n]*)", body)}


def _own(body: str) -> str:
    """A group's own statements, without its subgroups."""
    out, at = [], 0
    for m in re.finditer(r"\{", body):
        if m.start() < at:
            continue
        head = max(body.rfind(c, at, m.start()) for c in ";}\n")
        out.append(body[at:max(head + 1, at)])
        at = _end(body, m.end()) + 1
    return "\n".join([*out, body[at:]])


def _range(body: str, which: str, scale: float) -> tuple | None:
    m = re.search(rf"\b{which}_voltage_range\s*\(\s*\"?([^,)\"]+)\"?\s*,\s*\"?([^)\"]+)\"?\s*\)", body)
    got = (_mv(m[1], scale), _mv(m[2], scale)) if m else None
    return got if got and None not in got else None


def _levels(text: str, scale: float) -> dict:
    """{input_voltage group: (vih, vimax)} of a library."""
    out = {}
    for m in re.finditer(r"\binput_voltage\s*\(\s*\"?([^)\"]+?)\"?\s*\)\s*\{([^}]*)\}", text):
        a = _attributes(m[2])
        got = tuple(_mv(a.get(k, ""), scale) for k in ("vih", "vimax"))
        if None not in got:
            out[m[1].strip()] = got
    return out


def _pin(own: str, levels: dict, scale: float) -> Pin:
    a = _attributes(own)

    def role(prefix):
        return next((r for r in ("data", "enable") if a.get(f"{prefix}_{r}_pin", "").lower() == "true"), "")
    direction = _DIRECTION.get(a.get("direction", "").lower(), "")
    return Pin(direction, a.get("related_power_pin") or None, a.get("related_ground_pin") or None,
               a.get("input_signal_level") or None, _range(own, "output" if direction == "output" else "input", scale),
               levels.get(a.get("input_voltage", "")), role("level_shifter"), role("isolation_cell"))


def _cell(name: str, body: str, levels: dict, nominal: dict, scale: float) -> Cell:
    while test := _TEST.search(body):  # a scan cell's description without its scan chain repeats the pins
        body = body[:test.start()] + body[_end(body, test.end()) + 1:]
    c, names, marks = Cell(name, liberty=True), {}, []
    for m in _GROUP.finditer(body):
        end = _end(body, m.end())
        marks.append((m[1], [x.strip().strip('"') for x in m[2].split(",")], m.start(), end, _own(body[m.end():end])))
    for kind, pins, start, end, own in marks:
        if kind == "pg_pin":
            a = _attributes(own)
            role = a.get("pg_type", "").lower()
            c.supplies[pins[0]] = "GROUND" if role in GROUND or role == "pwell" else "POWER"
            c.main += (pins[0],) if role in POWER else ()
            names[a.get("voltage_name", pins[0])] = pins[0]
            if a.get("voltage_name") in nominal:
                c.nominal[pins[0]] = nominal[a["voltage_name"]]
            continue
        got = _pin(own, levels, scale)
        if _attributes(own).get("direction", "").lower() == "internal":  # no terminal of the cell
            continue
        for bus in marks:  # a bus says once what its bits share
            if bus[0] in ("bus", "bundle") and bus[2] < start and end <= bus[3]:
                shared = _pin(bus[4], levels, scale)
                got = Pin(*(getattr(got, f) or getattr(shared, f) for f in Pin.__dataclass_fields__))
        for p in pins:
            c.pins[p] = got
    head = _attributes(own := _own(body))
    if head.get("is_level_shifter", "").lower() == "true":
        c.shifts = head.get("level_shifter_type", "HL_LH").upper()
    c.isolates = head.get("is_isolation_cell", "").lower() == "true"
    for p in c.pins.values():
        p.level = names.get(p.level, p.level)  # a voltage name; its supply pin is asked for
        if p.range is None and c.shifts and (p.direction == "output" or p.shifter == "data"):
            p.range = _range(own, "output" if p.direction == "output" else "input", scale)
    return c


@functools.lru_cache(maxsize=32)
def _library(path: str, stamp: tuple) -> tuple:
    """(text without comments, {cell: (start, end)}, declared input levels, {voltage name: mV}, mV per unit)."""
    with open(path, errors="replace") as f:
        text = _SKIP.sub(lambda m: m[1] or " ", f.read())
    found = list(_CELL.finditer(text))
    spans = {m[1]: (m.end(), n.start() if n else len(text)) for m, n in zip(found, [*found[1:], None])}
    head = text[:found[0].start()] if found else text
    unit = re.search(r'voltage_unit\s*:\s*"?\s*([\d.]+)\s*(m?)V', head)
    scale = (float(unit[1]) if unit else 1.0) * (1 if unit and unit[2] else 1000)
    nominal = {n: _mv(v, scale) for n, v in re.findall(r'voltage_map\s*\(\s*"?([^",\s]+)"?\s*,\s*"?([^")\s]+)', head)}
    # groups of the library may follow its cells
    return text, spans, _levels(text, scale), nominal, scale


def _stamp(path: str) -> tuple:
    st = os.stat(path)
    return st.st_mtime_ns, st.st_size


def liberty(paths, masters=None) -> dict:
    """{master: Cell} for ``masters`` (None: the level shifters and isolation cells) of the Liberty files ``paths``;
    the first file that has a cell counts."""
    out = {}
    for path in dict.fromkeys(paths):
        text, spans, levels, nominal, scale = _library(path, _stamp(path))
        for name, (a, b) in spans.items():
            if name in out or (masters is not None and name not in masters):
                continue
            body = text[a:b]
            if masters is None and not re.search(r'\bis_(?:level_shifter|isolation_cell)\s*:\s*"?true', body):
                continue
            out[name] = _cell(name, body[:_end(body, 0)], levels, nominal, scale)
    return out


@functools.lru_cache(maxsize=64)
def _lef(path: str, stamp: tuple) -> dict:
    out = {}
    with open(path, errors="replace") as f:
        text = f.read()
    for m in re.finditer(r"^MACRO\s+(\S+)(.*?)^END\s+\1\s*$", text, re.S | re.M):
        kind = re.search(r"^\s*CLASS\s+([^;]+?)\s*;", m[2], re.M)
        pins = {}
        for p in re.finditer(r"^\s*PIN\s+(\S+)(.*?)^\s*END\s+\1\s*$", m[2], re.S | re.M):
            use = re.search(r"\bUSE\s+(\w+)", p[2])
            way = re.search(r"\bDIRECTION\s+(\w+)", p[2])
            pins[p[1]] = (way[1].lower() if way else "", use[1].upper() if use else "SIGNAL")
        out.setdefault(m[1], (kind[1].upper() if kind else "", pins))
    return out


def lef(paths) -> dict:
    """{master: (its CLASS, {pin: (direction, USE)})} of the LEF files."""
    out = {}
    for path in dict.fromkeys(paths):
        for name, got in _lef(path, _stamp(path)).items():
            out.setdefault(name, got)
    return out


def cells(masters, libs, lefs) -> dict:
    """{master: Cell} of the ``masters`` that a library or a LEF describes. The LEF decides which pins are supplies;
    a pin the Liberty leaves out keeps the LEF's direction and no declared supply."""
    masters = set(masters)
    out, shapes = liberty((p for p in libs if os.path.isfile(p)), masters), lef(p for p in lefs if os.path.isfile(p))
    for name in masters & set(shapes):
        c = out.setdefault(name, Cell(name))
        c.kind, pins = shapes[name]
        for p, (way, use) in pins.items():
            if use in ("POWER", "GROUND"):
                c.supplies[p] = use
                c.pins.pop(p, None)
            elif p not in c.supplies and c.pin(p) is None:
                c.pins[p] = Pin(_DIRECTION.get(way, ""))
    return out
