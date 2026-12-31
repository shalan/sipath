"""KLayout batch job for the sealed SKY130 OpenFrame boundary. See bench.openframe_boundary."""
import json
from collections import defaultdict
from pathlib import Path

import pya as db

GPIO = "sky130_ef_io__gpiov2_pad"
CLAMPS = {f"sky130_ef_io__{rail}_lvc_clamped3_pad": rail.upper() for rail in ("vccd", "vssd")}
ROUTES = {"chip_io_gpio_connects_horiz", "chip_io_gpio_connects_vert"}
SIGNALS = {"IN": "gpio_in", "OUT": "gpio_out", "OE_N": "gpio_oeb"}
RAILS = ("vccd1", "vssd1", "vccd2", "vssd2")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def contacts(layout, cell, tr):
    pins = defaultdict(list)
    for m in range(68, 73):
        for shape in cell.shapes(layout.layer(m, 5)).each():
            if shape.is_text():
                pins[shape.text.string].append((m, tr * db.Point(shape.text.trans.disp)))
    return pins


def metal(layout, cell, tr, m, purpose):
    return db.Region(cell.shapes(layout.layer(m, purpose))).transformed(tr)


def route(netlist, layers, inside, pin, role, port):
    """Recover the centerline of one supported, two-terminal east-edge route in nm."""
    m, pad = pin
    (level, wrap), = inside[port]
    require(level == 70 and m == (70 if role == "IN" else 69), f"unexpected interface layer at {port}")
    net = netlist.probe_net(layers[m, 20], pad)
    shapes = {k: netlist.shapes_of_net(net, layer, True).merged() for k, layer in layers.items()}
    expected = {(70, 20)} if role == "IN" else {(70, 20), (69, 20), (69, 44)}
    require({k for k, r in shapes.items() if not r.is_empty()} == expected, f"unsupported layers at {port}")
    m3 = shapes[70, 20]
    box = m3.bbox()
    left, y, x, end = box.left, wrap.y, pad.x, pad.y
    # The frame overlaps a 300 nm DEF port extended by 2 um in the stream.
    require(wrap.x == left + 1150 and end < y, f"unexpected wrapper contact at {port}")
    if role == "IN":
        xs = sorted({p.x for poly in m3.each() for p in poly.each_point_hull()})
        require(len(xs) == 4 and xs[2] - xs[1] == 330, f"unexpected M3 jog at {port}")
        bend = xs[1] + 165
        shape = db.Region(db.Box(left, y - 175, bend + 165, y + 175))
        shape.insert(db.Box(bend - 165, end - 165, bend + 165, y + 175))
        shape.insert(db.Box(bend - 165, end - 165, box.right, end + 165))
        require(box.right - x == 407, f"unexpected input contact at {port}")
        via = None
    else:
        cuts = shapes[69, 44]
        bend = cuts.bbox().center().x
        via = cuts.bbox().center().y
        array = db.Region()
        for dy in (-400, 0, 400):
            array.insert(db.Box(bend - 100, via + dy - 100, bend + 100, via + dy + 100))
        require((cuts ^ array).is_empty() and via == end + 380, f"unexpected via2 array at {port}")
        shape = db.Region(db.Box(left, y - 175, bend + 175, y + 175))
        shape.insert(db.Box(bend - 175, via - 575, bend + 175, y + 175))
        m2 = db.Region(db.Box(bend - 195, end - 130, x + 167, end + 130))
        m2.insert(db.Box(bend - 175, via - 575, bend + 175, via + 575))
        m2.insert(db.Box(bend - 195, via - 550, bend + 195, via + 550))
        m2.insert(db.Box(bend - 195, end + 130, bend + 200, via + 550))
        require((shapes[69, 20] ^ m2).is_empty(), f"unexpected M2 routing at {port}")
    require((m3 ^ shape).is_empty(), f"unexpected M3 routing at {port}")
    return {"wrapper": [left + 150, y], "bend": bend, "via": via, "pad": [x, end]}


def conductor_labels(netlist, layers, inside, gpio_pins):
    """Use the physical pin names on each cluster, without inferring a switching state."""
    labels = defaultdict(set)
    for prefix, pins in [("", inside), *gpio_pins]:
        for pin, points in pins.items():
            for m, pt in points:
                net = netlist.probe_net(layers[m, 20], pt)
                if net is not None:
                    labels[str(net.cluster_id)].add(prefix + pin)
    return {key: sorted(values) for key, values in labels.items()}


def neighborhood(layers, netlist, routes, margin):
    """Clip the frame conductors around each crossing. Exclude its own connected metal."""
    windows = []
    boxes = {}
    for port, path in routes.items():
        point = db.Point(*path["wrapper"])
        window = db.Box(point, db.Point(*path["pad"])).enlarged(margin)
        require(not any(window.touches(other) for other in windows), "overlapping frame windows")
        windows.append(window)
        active = netlist.probe_net(layers[70, 20], point)
        require(active is not None, f"missing crossing at {port}")
        parts = []
        for m in range(68, 73):
            layer = layers[m, 20]
            own = netlist.shapes_of_net(active, layer, True)
            others = ((layer & db.Region(window)) - own).merged()
            for poly in others.each():
                net = netlist.probe_net(layer, next(poly.each_point_hull()))
                require(net is not None and net.cluster_id != active.cluster_id, f"unknown neighbor at {port}")
                area = 0
                for rect in poly.decompose_trapezoids():
                    box = rect.bbox()
                    require(box.area() == rect.area(), f"nonrectilinear frame geometry at {port}")
                    area += box.area()
                    parts.append([m-67, net.cluster_id, box.left, box.bottom, box.right, box.top])
                require(area == poly.area(), f"incomplete frame decomposition at {port}")
        require(parts, f"no neighboring wires at {port}")
        boxes[port] = sorted(parts)
    return boxes


def extract(layout, case, trace=False, margins=()):
    top = layout.top_cell()
    require(layout.dbu == 0.001 and top.name == "caravel_openframe", "unexpected top or database unit")
    if case == "pad_swap":
        # Interchange physical pad labels on an in-memory copy of the stream.
        layout = layout.dup()
        top = layout.top_cell()
        swaps = {"gpio[0]": "gpio[1]", "gpio[1]": "gpio[0]"}
        for shape in list(top.shapes(layout.layer(72, 5)).each()):
            if shape.is_text() and shape.text.string in swaps:
                shape.text_string = swaps[shape.text.string]
    frame, = [i for i in top.each_inst() if i.cell.name == "chip_io_openframe"]
    wrapper, = [i for i in top.each_inst() if i.cell.name == "openframe_project_wrapper"]
    outside = contacts(layout, top, db.Trans())
    inside = contacts(layout, wrapper.cell, wrapper.trans)
    # Metal and cuts at the chip and frame levels, including hierarchical GPIO wiring.
    layers = {(m, dt): metal(layout, top, db.Trans(), m, dt) + metal(layout, frame.cell, frame.trans, m, dt)
              for m in range(68, 73) for dt in (20, 44)}
    pads = []
    interfaces = [(wrapper.cell, wrapper.trans)]
    for inst in frame.cell.each_inst():
        master = inst.cell.name
        tr = frame.trans * inst.trans
        if master in ROUTES:
            require(not any(inst.cell.each_inst()), "unsupported nested GPIO wiring")
            for m, dt in layers:
                layers[m, dt] += metal(layout, inst.cell, tr, m, dt)
        elif master == GPIO or master in CLAMPS:
            interfaces.append((inst.cell, tr))
            pads.append((master, contacts(layout, inst.cell, tr)))
    require(len(pads) == 48, "expected 44 GPIOs and four user digital supply pads")

    # Use actual conducting metal inside the port shapes. Pin labels never join nets.
    for cell, tr in interfaces:
        for m in range(68, 73):
            layers[m, 20] += metal(layout, cell, tr, m, 16) & metal(layout, cell, tr, m, 20)

    # Rebuild physical connectivity for every control. The input stream stays untouched.
    if case == "open":
        layers[70, 20] -= db.Region(db.Box(3376900, 504500, 3379450, 505050))
    elif case == "rail_open":
        layers[70, 20] -= db.Region(db.Box(3376900, 4549900, 3379450, 4550600))
    elif case == "domain_tie":
        points = [db.Point(x, y) for x, y in ((3378165, 4550270), (1800000, 4550270),
                                               (1800000, 4572505), (209835, 4572505))]
        layers[70, 20].insert(db.Path(points, 220).polygon())
    elif case == "rail_short":
        layers[70, 20].insert(db.Box(3378050, 4550200, 3378270, 4575450))
    elif case == "control_short":  # to a pad control, which the comparison itself does not cover
        layers[70, 20].insert(db.Box(3378095, 1631780, 3378235, 1640980))

    netlist = db.LayoutToNetlist(top.name, layout.dbu)
    for key, layer in layers.items():
        netlist.register(layer, str(key))
        netlist.connect(layer)
    for m in range(68, 72):
        netlist.connect(layers[m, 20], layers[m, 44])
        netlist.connect(layers[m, 44], layers[m + 1, 20])
    netlist.extract_netlist()

    def cluster(pins, name, count=1, boundary=False):
        points = pins.get(name, [])
        if boundary:
            # Wrapper supply straps can carry additional internal M5 labels.
            points = [(m, pt) for m, pt in points if m in (69, 70)]
        require(len(points) == count, f"expected {count} contacts for {name}")
        ids = set()
        for m, pt in points:
            net = netlist.probe_net(layers[m, 20], pt)
            require(net is not None, f"open {name} on {m} at {pt}")
            ids.add(net.cluster_id)
        require(len(ids) == 1, f"open between contacts of {name}")
        return ids.pop()

    # Keep the two sides of a pad separate. Never assume a conductor through a black box.
    owners, terminals, seen = {}, {}, set()

    def unique(key, name):
        require(key not in owners, f"short between {owners.get(key)} and {name}")
        owners[key] = name

    for i in range(44):
        pin = f"gpio[{i}]"
        unique(cluster(outside, pin), pin)
        for name in SIGNALS.values():
            port = f"{name}[{i}]"
            unique(cluster(inside, port), port)
    for rail in RAILS:
        unique(cluster(outside, rail), rail)
        unique(cluster(inside, rail, 3, boundary=True), rail + "_core")
    # A checked net must not touch any other wrapper pin either: pad controls, loopbacks and the other supplies.
    for name, points in inside.items():
        if name in RAILS or name.partition("[")[0] in SIGNALS.values():
            continue
        for m, pt in points:
            net = netlist.probe_net(layers[m, 20], pt)
            other = owners.get(net.cluster_id) if net is not None else None
            require(other is None, f"short between {other} and {name}")

    gpio_pins = []
    routes = {}
    observed = {"pads": {}, "supplies": {}}
    for master, pins in pads:
        prefix = CLAMPS.get(master)
        external = cluster(pins, prefix + "_PAD" if prefix else "PAD")
        name = owners.get(external)
        require(name and name not in seen, f"unconnected or duplicate pad {name}")
        seen.add(name)
        if prefix:
            require(name in RAILS and name.startswith(prefix.lower()), f"miswired supply pad {name}")
            node = cluster(pins, prefix + "1", 2)
            observed["supplies"][name] = owners.get(node, "open")
            terminals[name] = [external, node]
        else:
            require(name.startswith("gpio["), f"miswired GPIO pad {name}")
            gpio_pins.append((name + ".", pins))
            for role in SIGNALS:
                node = cluster(pins, role)
                key = f"{name}.{role}"
                observed["pads"][key] = owners.get(node, "open")
                terminals[key] = [external, node]
                if trace:
                    i = int(name[5:-1])
                    if i < 15 and role == ("IN" if i < 10 else "OUT"):
                        port = f"{SIGNALS[role]}[{i}]"
                        require(owners.get(node) == port, f"wrong route for {port}")
                        routes[port] = route(netlist, layers, inside, pins[role][0], role, port)
    result = {"connections": observed, "clusters": terminals}
    if trace:
        result["routes"] = routes
        if margins:
            result["cluster_pins"] = conductor_labels(netlist, layers, inside, gpio_pins)
            result["neighbors"] = {str(m): neighborhood(layers, netlist, routes, m) for m in margins}
    return result


cfg = json.loads(Path(cfg_file).read_text())  # noqa: F821  supplied by KLayout
chip = db.Layout()
chip.read(cfg["gds"])
results = {"version": db.Application.instance().version() if hasattr(db, "Application") else f"KLayout {db.__version__}"}
for case in ("intact", "open", "rail_open", "rail_short", "control_short", "domain_tie", "pad_swap"):
    try:
        results[case] = extract(chip, case, trace=case == "intact" and cfg.get("trace"),
                                margins=cfg.get("margins", ()))
    except ValueError as exc:
        results[case] = {"error": str(exc)}
Path(cfg["output"]).write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
