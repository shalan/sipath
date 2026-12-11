"""Bambu HLS source and step registration."""
from sipath import registry, schema
from .hls import generate, source_files, tool_identity

registry.register_extension("bambu", {
    "source": schema.Field("path", "C translation unit defining the design's top function", required=True),
    "headers": schema.Field("list[path]", "project headers used by this translation unit, relative to the design file"),
    "image": schema.Field("str", "AMD64 Bambu tool image, resolved to its immutable local ID before resume"),
})
registry.register_step("bambu_hls", generate, tool=True, requires=(), provides=("generated_rtl",),
                       score="bambu_rtl_ready")


@registry.score
def bambu_rtl_ready(metrics):
    return metrics.get("bambu_rtl_files")


registry.register_rtl_generator("bambu", "bambu_hls", source_files, tool_identity)
