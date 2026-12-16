# SPDX-License-Identifier: Apache-2.0
"""Measure the actual capacity and footprint of a routed DFFRAM child."""

import re
import tempfile
from pathlib import Path

from sipath import registry
from sipath.tools.openroad.tclquote import q

from .layers import embedded_routing_limit


RAM_TOP = re.compile(r"RAM([1-9]\d*)(_1RW1R)?")


@registry.score
def dffram_bit_density(metrics):
    return metrics.get("dffram_bits_per_mm2")


@registry.step(
    "dffram_density", requires={"routed"}, provides=(), score="dffram_bit_density"
)
def dffram_density(ctx):
    """Count storage cells, validate read-bus widths and measure the routed die."""
    top = RAM_TOP.fullmatch(ctx.design.top)
    if top is None:
        raise ValueError("dffram_density expects a 1RW or 1RW1R DFFRAM child")
    if ctx.pdk.name in ("sky130A", "sky130B") and not ctx.design.is_core:
        # Check the database used for extraction even when its companion DEF
        # was absent, outdated or copied from another routing pass.
        with tempfile.TemporaryDirectory(dir=ctx.dir) as td:
            snapshot = Path(td) / "routed.def"
            ctx.session.run(f"write_def {q(str(snapshot))}")
            embedded_routing_limit("met5", snapshot)
    counts = ctx.session.value(r"""
        set block [ord::get_db_block]
        if {![design_is_routed]} {error "DFFRAM has disconnected signal routing"}
        set stored 0
        foreach inst [$block getInsts] {
            if {[string match *.STORAGE [$inst getName]]} {incr stored}
        }
        set bits 0
        set q0 0
        set q1 0
        foreach term [$block getBTerms] {
            set name [$term getName]
            if {[regexp {^Di0\[[0-9]+\]$} $name]} {incr bits}
            if {[regexp {^Do0\[[0-9]+\]$} $name]} {incr q0}
            if {[regexp {^Do1\[[0-9]+\]$} $name]} {incr q1}
        }
        set box [$block getDieArea]
        list $stored $bits $q0 $q1 [ord::dbu_to_microns [$box dx]] [ord::dbu_to_microns [$box dy]]
        """)
    storage_count, width, q0, q1, die_w, die_h = counts.split()
    words, bits, stored = int(top[1]), int(width), int(storage_count)
    w, h = float(die_w), float(die_h)
    if int(q0) != bits or int(q1) != (bits if top[2] else 0):
        raise ValueError(
            f"{ctx.design.top}: read-bus widths {q0} and {q1} for {bits}-bit words"
        )
    if not bits or stored != words * bits or min(w, h) <= 0:
        raise ValueError(
            f"{ctx.design.top}: {stored} storage cells, expected {words} × {bits}, die {w} × {h} µm"
        )
    ctx.metrics.update(
        dffram_words=words,
        dffram_word_bits=bits,
        dffram_storage_bits=stored,
        dffram_die_width_um=w,
        dffram_die_height_um=h,
        dffram_bits_per_mm2=stored * 1_000_000 / (w * h),
    )
