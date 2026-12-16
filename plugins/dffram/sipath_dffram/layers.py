# SPDX-License-Identifier: Apache-2.0
"""SKY130 embedded macros must leave the parent routing layer free."""

import re


def embedded_routing_limit(limit, routed_def):
    if limit != "met5" and not routed_def.exists():
        return limit
    # DFFRAM can allow met5 during routing without putting a wire there.
    # Its SKY130 DEF also records pin shapes, supply routes, via definitions
    # and blockages. A met5 track grid alone has no physical geometry.
    top_metal = re.compile(r"\b(?:met5|via4|M4M5\w*)\b", re.IGNORECASE)
    has_nets = complete = in_ndr = False
    with routed_def.open() as stream:
        for line in stream:
            line = line.partition("#")[0].strip()
            # OpenROAD writes a full-stack CTS width table even on a met4
            # design. Rule declarations and track grids draw no shapes.
            if line.startswith("NONDEFAULTRULES "):
                in_ndr = True
            if in_ndr:
                if line == "END NONDEFAULTRULES":
                    in_ndr = False
                continue
            if line.startswith("NETS "):
                has_nets = True
            if line.startswith("END DESIGN"):
                complete = True
            if not line.startswith("TRACKS ") and top_metal.search(line):
                raise ValueError(
                    "SKY130 reserves met5 for the parent. Rebuild the embedded macro with RT_MAX_LAYER=met4."
                )
    if in_ndr or not has_nets or not complete:
        raise ValueError(f"incomplete routed DEF {routed_def}")
    return "met4" if limit == "met5" else limit
