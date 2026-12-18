"""Compare the selected final layout with the fabric the user asked to assemble."""
from sipath.datapath import dbu_per_micron


def tile_grid(ctx, summary):
    spec = ctx.design.extensions.get("fabulous")
    if spec is None:
        return {"pass": True, "applicable": False, "skipped": "standalone design"}
    if not spec.get("grid"):
        return {"pass": False, "reason": "no expected FABulous tile grid"}
    grid = spec["grid"]
    # Report all block masters, including unexpected copies or a missing expected tile.
    raw = ctx.session.value("""
set fab_block [ord::get_db_block]
set fab_rows {}
foreach inst [$fab_block getInsts] {
    set master [$inst getMaster]
    if {[$master getType] ne "BLOCK"} {continue}
    lassign [$inst getLocation] x y
    lappend fab_rows "[$inst getName] [$master getName] $x $y [$inst getOrient]"
}
join $fab_rows "\\n"
""")
    dbu = dbu_per_micron(ctx.session)
    actual, errors = {}, []
    for line in str(raw).splitlines():
        fields = line.split()
        if len(fields) != 5:
            errors.append(f"invalid block record: {line!r}")
            continue
        name, master, x, y, orient = fields
        if name in actual:
            errors.append(f"duplicate block {name}")
        actual[name] = (master, int(x), int(y), orient)
    expected = {name: (cell["master"], round(cell["x"] * dbu), round(cell["y"] * dbu), "R0")
                for name, cell in grid.items()}
    differences = {name: {"expected": expected.get(name), "actual": actual.get(name)}
                   for name in sorted(actual.keys() | expected.keys()) if actual.get(name) != expected.get(name)}
    return {"pass": bool(expected) and not (differences or errors), "tiles": len(expected),
            "mismatches": differences, "errors": errors, "dbu_per_micron": dbu}
