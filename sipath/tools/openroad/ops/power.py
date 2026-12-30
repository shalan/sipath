"""Power grid: connectivity and IR checks, global supply connections."""
from __future__ import annotations

from .. import tcl


def check_grid(s, net: str, has_terminals: bool):
    return s.run(f"check_power_grid -net {net}" + ("" if has_terminals else " -dont_require_terminals"), check=False)


def ir_drop(s, net: str, voltage: float, has_terminals: bool):
    src = "" if has_terminals else " -source_type STRAPS"
    return s.run(f"set_pdnsim_net_voltage -net {net} -voltage {voltage}\nanalyze_power_grid -net {net}{src}",
                 check=False)


def global_connect(s, design, pdk) -> dict[str, int]:
    """Every supply pin on its net. With power domains: {domain: standard cells}, else nothing."""
    script = tcl.global_connect(design, pdk)
    if not design.power_domains:
        s.run(script)
        return {}
    v = tcl.tcl_words(s.value(script))
    return {name: int(n) for name, n in zip(v[::2], v[1::2])}
