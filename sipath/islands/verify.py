"""Independent extraction from the written GDS using KLayout polygon connectivity."""
from __future__ import annotations

import klayout.db as db

from .layout import HD, HV, NETS, ORDER, RAILS, ROWS, SLOTS, TOP, WIDTH, access


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


class Conductors:
    """Merge overlapping conductors per layer, then union through physical cuts."""

    def __init__(self, layout, top):
        self.parent, self.layers = {}, {}
        for layer in range(67, 71):
            self.layers[layer] = list(db.Region(top.begin_shapes_rec(layout.layer(layer, 20))).merged().each())
            for i in range(len(self.layers[layer])):
                self.parent[layer, i] = (layer, i)
        for layer in range(67, 70):
            cuts = db.Region(top.begin_shapes_rec(layout.layer(layer, 44)))
            for via in cuts.each():
                p = via.bbox().center()
                a, b = self.contact(layer, p), self.contact(layer+1, p)
                self.parent[a] = b

    def contact(self, layer, pt):
        found = [i for i, polygon in enumerate(self.layers[layer]) if polygon.inside(pt)]
        require(len(found) == 1, f"missing or ambiguous conductor on {layer} at {pt}")
        key = (layer, found[0])
        while self.parent[key] != key:
            key = self.parent[key]
        return key


def check(path, cells):
    layout = db.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    require(top.name == TOP and layout.dbu == 0.001, "wrong top or units")
    expected = {(x, y): inst for inst, (x, y, _, _) in SLOTS.items()}
    wells = {"low": db.Region(), "high": db.Region()}
    for obj in top.each_inst():
        x, y = obj.trans.disp.x, obj.trans.disp.y
        name = expected.pop((x, y), None)
        require(name and not obj.is_regular_array() and obj.trans == db.Trans(x, y),
                f"illegal placement at {(x, y)}")
        row, = [r for r in ROWS if r[2] == y]
        _, left, _, pitch, _, n, _ = row
        master = obj.cell.name
        require(master == SLOTS[name][2] == cells[name]["master"], f"wrong cell at {name}")
        require(x >= left and (x-left) % pitch == 0 and x+SLOTS[name][3] <= left+n*pitch, f"off site {name}")
        region = db.Region(obj.cell.begin_shapes_rec(layout.layer(64, 20))).transformed(obj.trans)
        require(not region.is_empty(), f"missing nwell at {name}")
        wells["low" if master.startswith(HD) else "high"] += region
    require(not expected, f"missing placed cells {sorted(expected)}")
    require((wells["low"].sized(3000) & wells["high"]).is_empty(), "domain well separation below 3 um")
    allowed = {(layer, dt) for layer in (68, 69, 70) for dt in (20, 5, 16)} | {
        (67, 44), (68, 44), (69, 44), (235, 4)}
    for i in layout.layer_indexes():
        rec = layout.get_info(i)
        require(top.shapes(i).is_empty() or (rec.layer, rec.datatype) in allowed, f"forbidden route layer {rec}")
    graph = Conductors(layout, top)
    expected_pins = {rail: (69, x, 170) for rail, x in RAILS.items()}
    expected_pins.update(a=(70, 170, 2000), z=(70, WIDTH-170, 2000))
    seen = {}
    for layer in (68, 69, 70):
        pins = db.Region(top.begin_shapes_rec(layout.layer(layer, 16)))
        for shape in top.shapes(layout.layer(layer, 5)).each():
            t = shape.text
            p = t.trans.disp
            require(t.string not in seen and any(g.inside(db.Point(p.x, p.y)) for g in pins.each()),
                    "duplicate wrapper pin or no physical terminal")
            seen[t.string] = (layer, p.x, p.y)
    require(seen == expected_pins, "wrapper pin map differs")
    groups = {net: [graph.contact(layer, db.Point(x, y))] for net, (layer, x, y) in seen.items()}
    for i, name in enumerate(ORDER):
        for j in (0, 1):
            groups.setdefault(NETS[i+j], []).append(graph.contact(67, db.Point(*access(name, j))))
    for name, (x, y, _, width) in SLOTS.items():
        row, = [r for r in ROWS if r[2] == y]
        for net, pins in row[-1].items():
            for offset, _, pin in pins:
                require(cells[name]["rails"][pin] == net, f"wrong supply at {name}/{pin}")
                groups[net].append(graph.contact(68, db.Point(x+width//2, y+offset)))
    owners = {}
    for net, terminals in groups.items():
        require(len(set(terminals)) == 1, f"open or miswired {net}")
        root = terminals[0]
        require(root not in owners, f"short between {net} and {owners.get(root)}")
        owners[root] = net
    return {"terminals": {k: len(v) for k, v in groups.items()}, "instances": len(cells),
            "well_gap_um": (wells["high"].bbox().bottom - wells["low"].bbox().top)/1000,
            "wrapper_sources_nm": {k: seen[k][1:] for k in RAILS}}


def damage(src, dst, case):
    layout = db.Layout()
    layout.read(str(src))
    top = layout.top_cell()
    if case == "placement":
        obj, = [o for o in top.each_inst() if o.cell.name == HV + "__buf_1"]
        obj.trans = db.Trans(19005, 32000)
    elif case == "short":
        top.shapes(layout.layer(69, 20)).insert(db.Box(2400, 1300, 4100, 1700))
    elif case == "open":
        layer = layout.layer(69, 20)
        broken = db.Region(top.shapes(layer)) - db.Region(db.Box(2100, 900, 2900, 1500))
        top.shapes(layer).clear()
        top.shapes(layer).insert(broken)
    elif case == "supply":
        layer = layout.layer(68, 44)
        via, = [s for s in top.shapes(layer).each() if s.bbox().center() == db.Point(2500, 19160)]
        via.delete()
        top.shapes(layer).insert(db.Box(3925, 19085, 4075, 19235))
    else:
        raise ValueError("unknown control")
    top.write(str(dst))
