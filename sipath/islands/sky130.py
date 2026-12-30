"""SKY130 HD and HVL reference island. Explicit one-input topology, TT only."""
from __future__ import annotations

import re

from . import insert
from .layout import HD, HV, UP, DOWN, ORDER, NETS, ROWS, SLOTS, TOP, WIDTH, HEIGHT

EDGES = [dict(driver="src", load="high", slot="up", translated="translated_up"),
         dict(driver="high", load="sink", slot="down", translated="translated_down")]


def pins(supply):
    return {"VPWR": supply, "VPB": supply, "VGND": "VSS", "VNB": "VSS"}


def inputs():
    def buffer(master, voltage, supply, a, z):
        return {"master": master + "__buf_1", "rails": pins(supply), "in": a, "out": z,
                "input_mv": voltage, "output_mv": voltage}
    cells = {"src": buffer(HD, 1800, "VDD18", "a", "lo"), "high": buffer(HV, 3300, "VDD33", "lo", "hi"),
             "sink": buffer(HD, 1800, "VDD18", "hi", "z")}
    for name in ["tap_l", "tap_r"]:
        cells[name] = dict(master=HD + "__tapvpwrvgnd_1", rails={"VPWR": "VDD18", "VGND": "VSS"})
    return cells


def libraries(ref):
    return [ref / HD / "lib" / (HD + "__tt_025C_1v80.lib"),
            ref / HV / "lib" / (HV + "__tt_025C_3v30.lib"),
            ref / HV / "lib" / (HV + "__tt_025C_3v30_lv1v80.lib")]


def contracts(lib):
    """Require the dual-rail characterization and both direction tags."""
    text = lib.read_text()
    for name, volts in (("LVPWR", 1.8), ("VPWR", 3.3), ("VGND", 0)):
        m = re.search(r'voltage_map\("' + name + r'",\s*([0-9.]+)\)', text)
        if not m or float(m[1]) != volts:
            raise ValueError(f"unqualified voltage for {name}")
    result = {}
    for pair, master, tag in [((1800, 3300), UP, "LH"), ((3300, 1800), DOWN, "HL")]:
        key = f'cell ("{master}")'
        body = text.partition(key)[2].split('\n    cell (', 1)[0]
        if ('is_level_shifter : "true";' not in body or f'level_shifter_type : "{tag}";' not in body
                or not all(f'pg_pin ("{pin}")' in body for pin in ("LVPWR", "VPWR", "VGND", "VPB", "VNB"))):
            raise ValueError(f"missing or incompatible shifter {master}")
        result[pair] = dict(master=master, function="buffer", rails=dict(pins("VDD33"), LVPWR="VDD18"))
    return result


def netlist(cells, power):
    wires = ["wire lo, translated_up, hi, translated_down;"]
    ports = ",inout VSS,VDD18,VDD33" if power else ""
    lines = [f"module {TOP}(input a, output z{ports});", *wires]
    for i, inst in enumerate(ORDER):
        c = cells[inst]
        if (c["in"], c["out"]) != (NETS[i], NETS[i+1]):
            raise ValueError(f"signal path differs at {inst}")
        connections = {"A": c["in"], "X": c["out"]}
        if power:
            connections.update(c["rails"])
        pins = ", ".join(f".{p}({v})" for p, v in connections.items())
        lines.append(f'{c["master"]} {inst} ({pins});')
    return "\n".join(lines + ["endmodule", ""])


def implement(ref, root, resolved=None):
    """Allow an earlier logical pass to supply either or both qualified interfaces."""
    approved = contracts(libraries(ref)[-1])
    baseline = inputs()
    selected = baseline if resolved is None else resolved
    if not isinstance(selected, dict) or not baseline.keys() <= selected.keys() <= SLOTS.keys():
        raise ValueError("unexpected or missing instances for this physical template")
    cells, changes = insert(selected, EDGES, approved)
    canonical, _ = insert(baseline, EDGES, approved)
    if cells != canonical:
        raise ValueError("unsupported physical cell, signal, voltage or rail binding")
    same, repeat = insert(cells, EDGES, approved)
    if same != cells or repeat["inserted"]:
        raise ValueError("non-idempotent insertion")
    changes["second_pass"] = repeat
    for power in (True, False):
        (root / ("powered.v" if power else "island.v")).write_text(netlist(cells, power))
    # This DEF describes physical rows and cell occupancy. The routed stream is GDS.
    lines = ["VERSION 5.8 ;", f"DESIGN {TOP} ;", "UNITS DISTANCE MICRONS 1000 ;",
             f"DIEAREA ( 0 0 ) ( {WIDTH} {HEIGHT} ) ;"]
    for site, x, y, pitch, _, n, _ in ROWS:
        lines.append(f"ROW R_{site} {site} {x} {y} N DO {n} BY 1 STEP {pitch} 0 ;")
    lines.append(f"COMPONENTS {len(cells)} ;")
    for inst, (x, y, master, _) in SLOTS.items():
        lines.append(f"- {inst} {master} + FIXED ( {x} {y} ) N ;")
    (root / "placement.def").write_text("\n".join(lines + ["END COMPONENTS", "END DESIGN", ""]))
    return cells, changes


def check_lefs(ref, root):
    """Compare the row and routing template against the actual installed LEF views."""
    from .layout import ACCESS
    for lib in (HD, HV):
        tech = (ref / lib / "techlef" / (lib + "__nom.tlef")).read_text()
        lef = (ref / lib / "lef" / (lib + ".lef")).read_text()
        if lib == HV:
            sites = re.findall(r"(?ms)^SITE (unithv(?:dbl)?)$(.*?)^END \1$", tech)
            (root / "hvl_sites.lef").write_text("VERSION 5.8 ;\n" + "".join(
                f"SITE {name}{body}END {name}\n" for name, body in sites) + "END LIBRARY\n")
        for name, (x, y, master, width) in SLOTS.items():
            if not master.startswith(lib):
                continue
            row, = [r for r in ROWS if r[2] == y]
            site, _, _, pitch, height, _, rails = row
            macro = lef.split(f"MACRO {master}\n", 1)[1].split(f"END {master}", 1)[0]
            site_lef = tech.split(f"SITE {site}\n", 1)[1].split(f"END {site}", 1)[0]
            for data, expected in ((site_lef, pitch), (macro, width)):
                size = re.search(r"SIZE ([.0-9]+) BY ([.0-9]+)", data)
                if not size or [round(float(v)*1000) for v in size.groups()] != [expected, height]:
                    raise ValueError(f"wrong library dimensions at {name}")
            if f"SITE {site} ;" not in macro:
                raise ValueError(f"wrong row family at {name}")

            def accessible(pin, layer, xy):
                block = macro.split(f"  PIN {pin}\n", 1)[1].split(f"  END {pin}", 1)[0]
                current = None
                for line in block.splitlines():
                    parts = line.split()
                    if parts[:1] == ["LAYER"]:
                        current = parts[1]
                    if current == layer and parts[:1] == ["RECT"]:
                        a, b, c, d = [round(float(v)*1000) for v in parts[1:5]]
                        if a <= xy[0] <= c and b <= xy[1] <= d:
                            return
                raise ValueError(f"no {layer} access at {name}/{pin} {xy}")

            for stripes in rails.values():
                for dy, _, pin in stripes:
                    accessible(pin, "met1", (width//2, dy))
            if master in ACCESS:
                for pin, point in zip(("A", "X"), ACCESS[master]):
                    accessible(pin, "li1", point)
