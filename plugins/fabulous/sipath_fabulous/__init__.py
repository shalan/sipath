"""Register the fabric placement check. The generator is loaded only when building a fabric."""
from sipath import registry, schema
from .check import tile_grid

registry.register_extension("fabulous", {
    "grid": schema.Field("dict", "expected tile instances, masters and physical origins in micrometres"),
    "tile_digests": schema.Field("dict", "identity of each tile's sources and published views"),
})
registry.register_check("fabulous_grid", tile_grid, required=True)
