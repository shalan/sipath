"""``sift.json``: the design's test architecture, written by every SiFT step.

Each step writes its own copy into its attempt directory (so a resumed or
forked run keeps the right one) and records it as the output ``sift_db``; the
next step reads the nearest one up its chain (``from_ctx``).

Layout (version 1)::

    version, design, top
    ports        {se, tm, si: [...], so: [...], created: [...]}
    constraints  {hold: {port: 0|1}, mask_outputs: [...], clocks: [...]}
    drc          [{rule, severity, what, fix}]
    scan_cells   {replaced: n, skipped: [{instance, reason}], excluded: [...]}
    chains       [{name, si, so, clock, length, cells: [instance, ...]}]   # cells from scan-in to scan-out
    atpg         {engine, patterns, inputs: [...], outputs: [...], coverage: {...}}
"""
from __future__ import annotations

import json
import os

VERSION = 1


def new(design) -> dict:
    return {"version": VERSION, "design": design.name, "top": design.top,
            "ports": {}, "constraints": {}, "drc": [], "scan_cells": {}, "chains": [], "atpg": {}}


def load(path: str) -> dict:
    with open(path) as fh:
        db = json.load(fh)
    if db.get("version") != VERSION:
        raise ValueError(f"{path}: sift.json version {db.get('version')}, this SiFT reads {VERSION}")
    return db


def save(ctx, db: dict) -> str:
    path = ctx.path("sift.json")
    with open(path, "w") as fh:
        json.dump(db, fh, indent=1, sort_keys=False)
    ctx.outputs["sift_db"] = path
    return path


def from_ctx(ctx) -> dict:
    """The nearest ``sift.json`` up the attempt's chain."""
    try:
        path = ctx.ancestor_output("sift_db")
    except KeyError:
        raise RuntimeError("no sift_prep in this step's chain: list sift_prep after synth in the flow") from None
    if not os.path.isfile(path):
        raise RuntimeError(f"sift.json of an earlier step is missing: {path}")
    return load(path)
