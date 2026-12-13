"""Example SiPath plugin: one of each extension point.

Load it from a design file::

    plugins: [sipath.examples.plugin_example]
    extensions:
      example: {max_cells: 5000}
    flow:
    - ...
    - step: cell_census
      variants: [{prefix: ""}]
    - step: signoff            # cell_budget runs with the built-in checks

or list it with ``python3 -m sipath plugins sipath.examples.plugin_example``.
The run report gets a "Cell census" section when the result's chain has a
cell_census attempt.

``listed_shapes`` is a supply adapter: a macro names it to have the supply pins
pdngen leaves off the grid wired with the shapes its options list::

    macros:
    - inst: u_adc
      location: [400, 300]            # the shapes are in die coordinates
      supply_adapter: listed_shapes
      supply_adapter_options:
        pins:
          vccd1: [{layer: met2, box: [398.2, 310.0, 400.6, 310.3]},
                  {layer: met2, box: [396.0, 309.4, 398.4, 311.0], to: met4}]
"""
from sipath import registry, schema
from sipath.params import Param

registry.register_extension("example", {
    "max_cells": schema.Field("int", "cell_budget: fail signoff above this many instances"),
})


@registry.step("cell_census", params=[Param("prefix", "str", "", "count only instances whose name starts with this")],
               requires={"netlist"}, provides=())  # counts the linked netlist's instances; adds nothing
def cell_census(ctx):
    """Count the design's instances (optionally under a hierarchy prefix)."""
    prefix = ctx.params.get("prefix") or ""
    n = int(ctx.session.value(
        "set n 0; foreach i [[ord::get_db_block] getInsts] { "
        f"if {{[string first {{{prefix}}} [$i getName]] == 0}} {{ incr n }} }}; set n"))
    ctx.metrics["census_cells"] = n


@registry.report_section("Cell census")
def census_section(run):
    """The instance counts of the result's cell_census attempts (None: the section is left out)."""
    rows = [(a["id"], (a.get("params") or {}).get("prefix") or "(all)", a["metrics"]["census_cells"])
            for a in run["chain"] if a.get("step") == "cell_census" and "census_cells" in (a.get("metrics") or {})]
    if not rows:
        return None
    return "\n".join(["| attempt | prefix | instances |", "|---|---|---|"]
                     + [f"| {aid} | {prefix} | {n} |" for aid, prefix, n in rows])


@registry.score
def fewest_cells(m):
    """Fewest instances counted by cell_census."""
    return None if m.get("census_cells") is None else -m["census_cells"]


@registry.check("cell_budget")
def cell_budget(ctx, summary):
    """At most extensions.example.max_cells instances (skipped without a limit)."""
    limit = (ctx.design.extensions.get("example") or {}).get("max_cells")
    if limit is None:
        return {"pass": True, "skipped": "no extensions.example.max_cells"}
    n = int(ctx.session.value("llength [[ord::get_db_block] getInsts]"))
    return {"pass": n <= limit, "cells": n, "limit": limit, "reason": f"{n} instances, budget {limit}"}


@registry.supply_adapter("listed_shapes")
def listed_shapes(req):
    """Draw the shapes ``supply_adapter_options.pins.<pin>`` lists (microns, die coordinates): each a box on
    ``layer`` and, with ``to``, via arrays up to that layer in ``vias`` (default: the box). A pin with nothing
    listed gets the generic strap. The flow then checks the result as it checks a strap."""
    listed = (req.options.get("pins") or {}).get(req.pin)
    if not listed:
        return req.connect()

    def um(box):
        return [int(round(v * req.dbu)) for v in box]
    for sh in listed:
        req.draw(sh["layer"], um(sh["box"]), sh.get("to"), um(sh["vias"]) if sh.get("vias") else None)
    return {"ok": True, "shapes_listed": len(listed)}
