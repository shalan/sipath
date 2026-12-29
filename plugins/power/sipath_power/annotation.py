"""Project simulated drivers onto the connectivity of the extracted layout."""
import re
from collections import defaultdict
from pathlib import Path

from sipath import liberty, netlist
from sipath.liberty import parse_function
from sipath.tools.openroad.ops.eco import write_verilog

# The pinned trace2power SAIF exporter writes one scalar per line, including
# vector bits. Only this producer's format is accepted. Never evaluate SAIF as Tcl.
_STATS = re.compile(r"\((\S+) \(T0 (\d+)\) \(T1 (\d+)\) \(TX (\d+)\) \(TZ (\d+)\) \(TC (\d+)\) \(IG (\d+)\)\)")
_ESCAPE = re.compile(r"\\([\[\]\\])")
_BIT = re.compile(r"(.+)\[(\d+)\]")
_RANGE = re.compile(r"\$var\s+\S+\s+\d+\s+\S+\s+(\S+)\s+\[(\d+):(\d+)\]\s+\$end")
CONSTANT = {"0": False, "1": True}


def bus_ranges(vcd, scope):
    """{signal: (left, right)} of the buses declared in the DUT scope itself: its ports and nets."""
    path, out = [], {}
    with Path(vcd).open() as src:
        for line in src:
            words = line.split()
            if words[:1] == ["$scope"]:
                path.append(words[2])
            elif words[:1] == ["$upscope"]:
                path.pop()
            elif words[:1] == ["$enddefinitions"]:
                break
            elif ".".join(path) == scope and (m := _RANGE.fullmatch(line.strip())):
                out[m[1]] = int(m[2]), int(m[3])
    return out


def _declared(pin, ranges):
    """The declared index: trace2power numbers the bits of a bus from its rightmost one, 0 up.
    Only a one-bit bus keeps its own index."""
    if (m := _BIT.fullmatch(pin)) and m[1] in ranges:
        left, right = ranges[m[1]]
        if left != right:
            return f"{m[1]}[{right + int(m[2]) * (1 if left > right else -1)}]"
    return pin


def read_activity(path, ranges=None):
    """Return the original header, DUT and {(instance path, pin): counts}.

    With the DUT's bus ``ranges``, its ports keep the bit numbers of their declaration."""
    header, stack, data = [], [], {}
    root, closed = None, False
    with Path(path).open() as src:
        for line in src:
            word = line.strip()
            if closed and word:
                raise ValueError(f"unexpected data after SAIF end in {path}")
            if word.startswith("(INSTANCE "):
                name = word.split(maxsplit=1)[1]
                if root is None:
                    root = name
                stack.append(_ESCAPE.sub(r"\1", name))
            elif root is None:
                header.append(line)
            elif word == "(NET":
                stack.append(None)
            elif word == ")":
                if stack:
                    stack.pop()
                else:
                    closed = True
            elif match := _STATS.fullmatch(word):
                if len(stack) < 2 or stack[-1] is not None:
                    raise ValueError(f"invalid SAIF hierarchy in {path}")
                key = ("/".join(stack[1:-1]), _ESCAPE.sub(r"\1", match[1]))
                if ranges and not key[0]:
                    key = "", _declared(key[1], ranges)
                if key in data:
                    raise ValueError(f"ambiguous SAIF signal {key} in {path}")
                data[key] = match.groups()[1:]
            elif word:
                raise ValueError(f"unsupported trace2power SAIF row in {path}: {word[:80]}")
    if not data or stack or not closed:
        raise ValueError(f"incomplete trace2power SAIF in {path}")
    return "".join(header), root, data


def _constant(cell, pin):
    function = cell.pins[pin].get("function") or ""
    tree = parse_function(function) if function else None
    return ("1" if tree[1] else "0") if tree and tree[0] == "const" else None


def routes(module, library, measured):
    """Resolve each physical pin via its net, never via a pre-repair sink name.

    A pin swap changes which driver reaches a sink. Single-input buffer and
    inverter functions come from the active Liberty, independent of cell names.
    Tie cells have a constant output: their source is "0" or "1". An output
    with no net, and a port with no single driver, keep their own measurement.
    Other unknown, multiply driven and cyclic nets stay unannotated.
    """
    drivers = defaultdict(list)
    pins, through, mapped, constant = {}, {}, {}, {}
    for port, direction in module.port_bits().items():
        pins["", port] = port
        if direction in ("input", "inout"):
            drivers[port].append(("", port))
    for lhs, rhs in module.assigns:
        drivers[lhs].append(None)
        through[lhs] = (rhs, False)
    for inst in module.instances:
        cell = library[inst.cell]
        if not cell.liberty:
            continue
        # OpenSTA counts output pins even when write_verilog emits spare ().
        for pin in cell.outputs:
            key = (inst.name, pin)
            if (value := _constant(cell, pin)) is not None:
                constant[key] = value
            if pin not in inst.conns:
                if key in constant:
                    mapped[key] = (constant[key], False)
                elif key in measured:
                    mapped[key] = (key, False)
        if not inst.conns:
            continue
        for pin, wire in inst.conns.items():
            key = (inst.name, pin)
            pins[key] = wire
            if pin in cell.outputs:
                drivers[wire].append(key)
        if cell.is_buffer or cell.is_inverter:
            ip, op = cell.buffer_pins
            if ip in inst.conns and op in inst.conns:
                through[inst.conns[op]] = (inst.conns[ip], cell.is_inverter)

    for target, wire in pins.items():
        seen, invert = set(), False
        while wire not in seen and len(drivers[wire]) == 1:
            seen.add(wire)
            source = constant.get(drivers[wire][0], drivers[wire][0])
            if source in measured or source in CONSTANT:
                mapped[target] = (source, invert)
                break
            if wire not in through:
                break
            wire, negated = through[wire]
            invert ^= negated
        if target not in mapped and not target[0] and target in measured:
            mapped[target] = (target, False)
    return mapped


def projection(ctx, average, ranges):
    # The OpenROAD step already loaded the private, verified parent ODB.
    # Exporting its signal netlist leaves that checkpoint untouched.
    layout = Path(ctx.path("power_layout.v"))
    write_verilog(ctx.session, str(layout))
    module = netlist.read_verilog(layout, ctx.design.top)
    library = liberty.query(ctx.session, {i.cell for i in module.instances})
    _, _, data = read_activity(average, ranges)
    return routes(module, library, data)


def project(source, target, mapping, ranges=None, *, glitches_only=False):
    """Write only physical ports and instance pins. Discard stale sink data."""
    header, root, data = read_activity(source, ranges)
    durations = [int(value) for value in re.findall(r"\(DURATION (\d+)\)", header)]
    if len(durations) != 1 or not durations[0]:
        raise ValueError(f"expected one positive SAIF DURATION in {source}")
    # trace2power clears every field of excluded signals in glitch-only
    # reports. Constants never glitch, including behind an inverter.
    ticks = 0 if glitches_only else durations[0]
    data.update({"0": (ticks, 0, 0, 0, 0, 0), "1": (0, ticks, 0, 0, 0, 0)})
    groups = defaultdict(list)
    for (inst, pin), (driver, invert) in mapping.items():
        if driver not in data:
            raise ValueError(f"missing driver {driver} in {source}")
        low, high, x, z, tc, ig = data[driver]
        if invert:
            low, high = high, low
        groups[inst].append(f"({pin} (T0 {low}) (T1 {high}) (TX {x}) (TZ {z}) (TC {tc}) (IG {ig}))")
    with Path(target).open("w") as out:
        out.write(header + f"  (INSTANCE {root}\n")
        previous = []
        for inst, rows in sorted(groups.items()):
            # OpenSTA's hierarchy separator is the SAIF divider (/). Bus
            # indices in instance names use the exporter's bracket escaping.
            parts = inst.split("/") if inst else []
            common = 0
            while common < min(len(previous), len(parts)) and previous[common] == parts[common]:
                common += 1
            out.write("    )\n" * (len(previous) - common))
            for part in parts[common:]:
                escaped = re.sub(r"([\[\]\\])", r"\\\1", part)
                out.write(f"    (INSTANCE {escaped}\n")
            out.write("    (NET\n      " + "\n      ".join(rows) + "\n    )\n")
            previous = parts
        out.write("    )\n" * len(previous))
        out.write("  )\n)\n")
