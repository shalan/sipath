"""Record the actual inputs and limits of independent physical verification."""
from __future__ import annotations


def record_scope(ctx, summary, final_def, powered, findings):
    """Record each engine separately and optionally enforce an exact list of approved abstracts."""
    from .fingerprint import file_hash

    checks = set(summary["checks"])
    if not checks.intersection(("drc", "density", "magic_drc", "lvs", "lvs_full", "lvs_netgen", "xor")) \
            and "timing" not in summary:
        return []  # standalone plugin checks can run without a PDK
    scope, failures = {}, []
    so = getattr(ctx.pdk, "signoff", None) or {}
    full = summary.get("gds", {}).get("file")
    views = {"drc": sorted(summary.get("drc", {}).get("abstract_macros", [])),
             "lvs": sorted(summary.get("lvs", {}).get("blackboxed", {}))}
    allowed = ctx.params.get("approved_abstracts")
    if allowed is not None:
        actual = set(views["drc"]) | set(views["lvs"])
        if len(allowed) != len(set(allowed)) or actual != set(allowed):
            for name in sorted(checks & views.keys()):
                failures.append(f"{name}: approved abstracts {sorted(allowed)} differ from {sorted(actual)} "
                                "or contain duplicates")
        summary["approved_abstracts"] = sorted(allowed)

    def record(name, engine, layout, deck, **fields):
        if name not in checks:
            return
        result = summary.get(name, {})
        failed = any(msg.partition(":")[0] == name for msg in [*findings, *failures])
        if "match" in result:
            outcome = "match" if result["match"] else ("mismatch" if result.get("report") else "inconclusive")
        elif "count" in result:
            outcome = "violations" if result["count"] else "clean"
        else:
            outcome = "inconclusive"
        if fields.get("reference"):
            fields["reference_digest"] = file_hash(fields["reference"])
        scope[name] = dict(engine=engine, top=ctx.design.top, layout=layout, outcome=outcome,
                           failed=failed, reports=result.get("reports") or ([result["report"]]
                                                                         if result.get("report") else []),
                           layout_digest=file_hash(layout) if layout else None, deck=deck,
                           deck_digest=file_hash(deck) if deck else None,
                           required=name in summary["required"], **fields)

    record("drc", "KLayout", summary.get("drc", {}).get("gds"), so.get("drc_deck"),
           abstract_instances=views["drc"], format="gds")
    record("density", "KLayout", full, so.get("density_deck"), format="gds")
    use_def = ctx.params.get("magic_drc_input") == "def"
    record("magic_drc", "Magic", final_def if use_def else full, so.get("magic_rc"),
           format="def" if use_def else "gds", def_fill_excluded=use_def, style="drc(full)")
    if "lvs" in checks:
        lvs = summary.get("lvs", {})
        record("lvs", "KLayout", lvs.get("gds"), so.get("lvs_deck") or so.get("lvs_full_deck"),
               format="gds", reference=lvs.get("cdl"), blackboxes=lvs.get("blackboxed", {}),
               reference_sources=list(so.get("cell_cdl", [])) + (list(so.get("io_cdl", [])) if ctx.design.pads else [])
               + [m.cdl for m in ctx.design.macros if m.cdl and m.inst not in views["lvs"]],
               label_policy="deck", flatten_policy="deck", flattened=lvs.get("flattened", []),
               mode="standard_cell" if so.get("lvs_deck") else "full_device")
    record("lvs_full", "KLayout", full, so.get("lvs_full_deck"), format="gds",
           label_policy="deck", flatten_policy="deck", mode="full_device", reference=summary.get("lvs_full", {}).get("schematic"))
    record("lvs_netgen", "Magic + Netgen", full, so.get("netgen_setup"), format="gds",
           reference=powered, extraction=so.get("magic_rc"), extraction_digest=file_hash(so["magic_rc"]) if so.get("magic_rc") else None,
           extract_unique=True, label_policy="extract unique", flatten_policy="ext2spice lvs",
           cell_spice=so.get("lvs_full_cell_spice", []),
           reference_sources=summary.get("lvs_netgen", {}).get("reference_sources", []))
    record("xor", "KLayout + Magic", full, so.get("magic_rc"), reference=summary.get("xor", {}).get("magic_gds"),
           def_fill_excluded=True, ignored_layers=summary.get("xor", {}).get("ignored_layers", []))
    if "timing" in summary:
        row = summary["timing"]
        scope["timing"] = dict(engine="OpenSTA", corners=row.get("expected_corners"),
                               sdc=row.get("sdc"), spef_digests=row.get("spef_digests"))
    if scope:
        summary["verification_scope"] = scope
    return failures
