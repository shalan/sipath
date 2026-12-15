# KLayout batch script (klayout -b -rd cfg_file=<json> -r add_gds.py): adds the
# top cell of "add" (fill computed on the layout: instances of its fill cells)
# to the top cell of "base", rewriting "base". The fill cells must not share a
# name with a cell of the base. Writes the shapes added per layer ("L/D") to
# "out_json".
import json

import pya

cfg = json.load(open(cfg_file))  # noqa: F821  (cfg_file: KLayout -rd variable)
add = pya.Layout()
add.read(cfg["add"])
atop = add.cell(cfg["top"])
if atop is None:
    raise RuntimeError(f"top cell {cfg['top']} not in {cfg['add']}")
ly = pya.Layout()
ly.read(cfg["base"])
if ly.cell(cfg["top"]) is None:
    raise RuntimeError(f"top cell {cfg['top']} not in {cfg['base']}")
clash = sorted({c.name for c in add.each_cell() if c.cell_index() != atop.cell_index()}
               & {c.name for c in ly.each_cell()})
if clash:
    raise RuntimeError(f"cells {clash} of {cfg['add']} already in {cfg['base']}")
# shapes per layer: each fill cell's shapes times its placements in the top cell
placed = {}
for inst in atop.each_inst():
    placed[inst.cell_index] = placed.get(inst.cell_index, 0) + inst.cell_inst.size()
counts = {}
for li in add.layer_indexes():
    n = atop.shapes(li).size() + sum(add.cell(ci).shapes(li).size() * k for ci, k in placed.items())
    counts[f"{add.get_info(li).layer}/{add.get_info(li).datatype}"] = n
if add.dbu != ly.dbu:
    raise RuntimeError(f"{cfg['add']} has dbu {add.dbu}, {cfg['base']} {ly.dbu}")
ly.read(cfg["add"])  # cells of the same name (the top) take the added content
ly.write(cfg["base"])
json.dump(counts, open(cfg["out_json"], "w"))
print(f"added {cfg['add']} to {cfg['base']}: {counts}")
