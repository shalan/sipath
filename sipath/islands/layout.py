"""Small SKY130 HD/HVL physical adapter. All coordinates are integer nanometres."""
from __future__ import annotations

HD = "sky130_fd_sc_hd"
HV = "sky130_fd_sc_hvl"
UP = HV + "__lsbuflv2hv_1"
DOWN = HV + "__lsbufhv2lv_1"
RAILS = {"VSS": 1000, "VDD18": 2500, "VDD33": 4000}
TOP = "island"
WIDTH, HEIGHT = 40000, 40000

# (origin, approved master, width). All orientations R0. The pairs of HVL
# substrate and bias stripes are tied at the west end of each row.
SLOTS = {"tap_l": (10000, 4000, HD + "__tapvpwrvgnd_1", 460),
         "src": (10460, 4000, HD + "__buf_1", 1380),
         "sink": (11840, 4000, HD + "__buf_1", 1380),
         "tap_r": (13220, 4000, HD + "__tapvpwrvgnd_1", 460),
         "up": (16000, 16000, UP, 10560), "down": (26560, 16000, DOWN, 8160),
         "high": (19000, 32000, HV + "__buf_1", 2400)}

# Power terminal centre lines in the pinned LEFs. Offset, half-height, pin.
GROUND = [(0, 115, "VNB"), (440, 185, "VGND")]
BIAS = [(3630, 185, "VPWR"), (4070, 115, "VPB")]
ROWS = [("unithd", 10000, 4000, 460, 2720, 8,
         {"VSS": [(0, 240, "VGND")], "VDD18": [(2720, 240, "VPWR")]}),
        ("unithvdbl", 16000, 16000, 480, 8140, 39,
         {"VSS": GROUND + [(7700, 185, "VGND"), (8140, 115, "VNB")],
          "VDD18": [(3160, 140, "LVPWR")], "VDD33": BIAS + [(4510, 185, "VPWR")]}),
        ("unithv", 19000, 32000, 480, 4070, 5, {"VSS": GROUND, "VDD33": BIAS})]

# Verified local-interconnect access points relative to each macro origin.
ACCESS = {HD + "__buf_1": ((275, 1170), (1160, 2000)), HV + "__buf_1": ((1630, 2100), (245, 1450)),
          UP: ((2650, 1860), (10285, 6980)), DOWN: ((895, 5030), (3720, 1450))}
# Ordered chain and dedicated Metal3 tracks between the rows.
ORDER = ["src", "up", "high", "down", "sink"]
TRACKS = [2000, 10000, 27000, 28500, 12000, 2000]
NETS = ["a", "lo", "translated_up", "hi", "translated_down", "z"]


def access(inst, pin):
    x, y, master, _ = SLOTS[inst]
    dx, dy = ACCESS[master][pin]
    return x + dx, y + dy


def build(ref, path, cells):
    import klayout.db as db
    layout = db.Layout()
    layout.dbu = 0.001
    top = layout.create_cell(TOP)
    for lib in (HD, HV):
        src = db.Layout()
        src.read(str(ref / lib / "gds" / (lib + ".gds")))
        if src.dbu != layout.dbu:
            raise ValueError("expected 1 nm GDS database unit")
        for master in sorted({s[2] for s in SLOTS.values() if s[2].startswith(lib)}):
            cell = layout.create_cell(master)
            cell.copy_tree(src.cell(master))
    if set(cells) != set(SLOTS):
        raise ValueError("template requires every site to be bound")
    for name, (x, y, master, _) in SLOTS.items():
        if cells[name]["master"] != master:
            raise ValueError(f"wrong master for {name}")
        top.insert(db.CellInstArray(layout.cell(master).cell_index(), db.Trans(x, y)))

    def box(layer, x1, y1, x2, y2, datatype=20):
        top.shapes(layout.layer(layer, datatype)).insert(db.Box(x1, y1, x2, y2))

    def pad(layer, x, y, radius, datatype=20):
        box(layer, x-radius, y-radius, x+radius, y+radius, datatype)

    def port(layer, name, x, y):
        pad(layer, x, y, 170, 16)
        top.shapes(layout.layer(layer, 5)).insert(db.Text(name, db.Trans(x, y)))

    for net, x in RAILS.items():
        box(69, x-240, 0, x+240, HEIGHT-1500)
        port(69, net, x, 170)
    for _, x, y, pitch, _, count, rails in ROWS:
        for net, items in rails.items():
            for dy, h, pin in items:
                right = x+pitch*count - (80 if pin == "LVPWR" else 0)
                box(68, 6000, y+dy-h, right, y+dy+h)
                if pin == "VNB" or pin == "VPB":
                    link = 440 if dy == 0 else -440
                    box(68, 6000, y+dy, 6400, y+dy+link)
                else:
                    box(68, RAILS[net]-180, y+dy-h, 6300, y+dy+h)
                    pad(68, RAILS[net], y+dy, 75, 44)
    for i, track in enumerate(TRACKS):
        points = []
        if i:
            points.append(access(ORDER[i-1], 1))
        if i < len(ORDER):
            points.append(access(ORDER[i], 0))
        for x, y in points:
            pad(67, x, y, 85, 44)
            box(68, x-180, y-180, x+180, y+180)
            pad(68, x, y, 75, 44)
            box(69, x-165, min(y, track)-200, x+165, max(y, track)+200)
            pad(69, x, track, 100, 44)
        lo = min(x for x, _ in points)-200 if i else 0
        hi = max(x for x, _ in points)+200 if i != len(ORDER) else WIDTH
        box(70, lo, track-200, hi, track+200)
        if i in (0, len(ORDER)):
            port(70, NETS[i], 170 if i == 0 else WIDTH-170, track)
    box(235, 0, 0, WIDTH, HEIGHT, 4)
    top.write(str(path))
