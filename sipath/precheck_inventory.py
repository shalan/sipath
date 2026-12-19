"""Versioned cf-precheck requirements, shared with the dependency-free release CLI."""

# The pinned OpenFrame cf-precheck suite. A tool upgrade must account for
# changes to this inventory before its reports can authorize a tapeout.
PRECHECK_INVENTORIES = {
    "1.3.7": frozenset({
        "topcell_check", "xor", "klayout_feol", "klayout_beol", "klayout_offgrid",
        "klayout_met_min_ca_density", "klayout_pin_label_purposes_overlapping_drawing",
        "klayout_zeroarea", "spike_check", "illegal_cellname_check", "lvs", "oeb", "magic_drc",
    }),
}


def precheck_inventory_error(version, checks, *, skip=(), magic_drc=False):
    """Only explicit exclusions and disabled optional checks may be absent."""
    expected = PRECHECK_INVENTORIES.get(version) if isinstance(version, str) else None
    if not expected:
        return f"unsupported cf-precheck result version {version!r}"
    optional = set(skip) | (set() if magic_drc else {"magic_drc"})
    missing = expected.difference(checks, optional)
    if missing:
        return "missing required cf-precheck results: " + ", ".join(sorted(missing))
    return None
