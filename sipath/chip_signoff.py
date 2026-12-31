"""Release checks on one immutable integrated chip. See docs/chip-signoff.md."""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET


def require(ok, why):
    if not ok:
        raise ValueError(why)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def strings(values):
    return isinstance(values, list) and all(map(text, values)) and len(set(values)) == len(values)


def read(path):
    def unique(items):
        obj = dict(items)
        require(len(obj) == len(items), f"duplicate key in {path}")
        return obj
    def invalid(constant):
        raise ValueError(f"nonfinite {constant} in {path}")
    obj = json.loads(Path(path).read_text(), object_pairs_hook=unique, parse_constant=invalid)
    require(isinstance(obj, dict), f"expected object in {path}")
    return obj


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Evidence:
    """Every consumed file, including external reports, participates in resume and offline verification."""

    def __init__(self, root):
        self.root = root
        self.files = {}

    def add(self, path):
        require(text(path), "missing file name")
        p = (self.root / path).absolute()
        require(p.is_file() and p.stat().st_size, f"missing or empty evidence: {p}")
        key = str(p)
        if key not in self.files:
            self.files[key] = sha(p)
        return key

    def bind(self, mapping):
        return {k: self.files[self.add(v)] for k, v in mapping.items()}


def marker_inventory(paths, top):
    """Exact KLayout locations. Never apply a rule-wide or count-only exception."""
    from .signoff import parse_lyrdb
    for path in paths:
        parse_lyrdb(path, None, top)
        for item in ET.parse(path).findall("./items/item"):
            require(item.findtext("multiplicity", "1").strip() in ("0", "1"),
                    "resolve grouped marker multiplicity before chip signoff")
            values = [v.text or "" for v in item.findall("./values/value")]
            yield {"rule": (item.findtext("category") or "").strip("'"),
                   "cell": item.findtext("cell") or "", "values": values}


def waive(markers, approvals, layout, deck, today):
    ids, usage, trace = set(), {}, []
    require(isinstance(approvals, list), "waivers must be a list")
    for w in approvals:
        require(isinstance(w, dict) and all(text(w.get(k)) for k in
                ("id", "reviewer", "reason", "expires", "rule", "cell")), "incomplete waiver")
        require(w["id"] not in ids and w.get("gds_sha256") == layout and w.get("deck_sha256") == deck,
                f"duplicate or stale waiver {w['id']}")
        ids.add(w["id"])
        require(type(w.get("limit")) is int and w["limit"] > 0 and date.fromisoformat(w["expires"]) >= today,
                f"expired or invalid limit for {w['id']}")
        require(isinstance(w.get("values"), list) and any(text(v) and v.startswith(
            ("polygon:", "box:", "edge:", "edge-pair:", "path:", "point:")) for v in w["values"]),
            f"waiver {w['id']} needs an exact shape")
    for i, marker in enumerate(markers):
        matches = [w for w in approvals if all(w[k] == marker[k] for k in ("rule", "cell", "values"))]
        require(len(matches) <= 1, f"ambiguous waiver for marker {i}")
        if matches:
            w = matches[0]
            count = usage.get(w["id"], 0)
            if count < w["limit"]:
                usage[w["id"]] = count + 1
                trace.append({"marker": i, "approval": w["id"]})
    return {"raw": len(markers), "waived": len(trace), "outstanding": len(markers) - len(trace), "trace": trace}


def physical(ctx, name, top, chip, approvals, evidence):
    from . import signoff
    deck = evidence.add(ctx.pdk.signoff[name + "_deck"])
    result = (signoff.drc(ctx, chip, top=top) if name == "drc" else signoff.density(ctx, chip, top=top))
    reports = [evidence.add(r) for r in result.get("reports") or [result["report"]]]
    markers = list(marker_inventory(reports, top))
    require(type(result["count"]) is int and result["count"] == len(markers), f"{name} count disagreement")
    counts = waive(markers, approvals, evidence.files[chip], evidence.files[deck], datetime.now(timezone.utc).date())
    return dict(counts, reports=reports, deck=deck, passed=counts["outstanding"] == 0)


def compare_stream(ctx, top, chip, export, evidence):
    from . import signoff
    from .tools import klayout
    require(not Path(chip).samefile(export), "expected an independent database export")
    output = ctx.path("chip_xor.json")
    cfg = ctx.path("chip_xor.cfg.json")
    Path(cfg).write_text(json.dumps(dict(a=chip, b=export, top=top, out=output, single_top=True)))
    signoff._runner(ctx).mount(signoff.XOR, chip, export)
    klayout.batch(ctx, signoff.XOR, ctx.path("chip_xor.log"), {"cfg_file": cfg}, error=signoff.SignoffError)
    result = read(evidence.add(output))
    require(type(result.get("layers_compared")) is int and result["layers_compared"] > 0 and
            isinstance(result.get("differences"), dict), "invalid or empty XOR comparison")
    return dict(result, passed=not result["differences"])


def check_connections(expected, observed):
    """Compare independent terminal -> net maps. Domain continuity uses distinct named rails."""
    for table in (expected, observed):
        require(isinstance(table, dict) and set(table) == {"pads", "supplies"}, "need pads and supplies")
        for group, nets in table.items():
            require(isinstance(nets, dict) and nets and all(text(k) and text(v) for k, v in nets.items()),
                    f"empty or invalid {group} map")
    return [f"{group}.{pin}: expected {expected[group].get(pin)}, saw {observed[group].get(pin)}"
            for group in expected for pin in sorted(expected[group].keys() | observed[group].keys())
            if expected[group].get(pin) != observed[group].get(pin)]


def check_timing(corners, results, expected_io):
    require(isinstance(results, dict) and corners and set(results) == set(corners), "timing corner set differs")
    roles = {"clocks", "inputs", "outputs"}
    require(isinstance(expected_io, dict) and set(expected_io) == roles and
            all(type(n) is int and n > 0 for n in expected_io.values()), "invalid expected I/O coverage")
    failures = []
    for corner, row in results.items():
        require(isinstance(row, dict), f"{corner}: missing timing record")
        for name in ("setup_ns", "hold_ns"):
            value = row.get(name)
            require(type(value) in (float, int) and math.isfinite(value), f"{corner}: invalid {name}")
            if value < 0:
                failures.append(f"{corner}: {name} {value}")
        for name in ("clocks", "inputs", "outputs", "annotated_nets", "expected_nets", "unconstrained"):
            require(type(row.get(name)) is int and row[name] >= 0, f"{corner}: invalid {name}")
        if (row["unconstrained"] or row["annotated_nets"] != row["expected_nets"] or
                not row["expected_nets"] or any(row[k] != expected_io[k] for k in roles)):
            failures.append(f"{corner}: incomplete I/O, clock, endpoint or parasitic coverage")
    return failures


def external(name, path, profile, bindings, evidence):
    """Read a trusted adapter's normalized result. Never infer chip coverage from a wrapper result."""
    record = read(evidence.add(path))
    require(record["check"] == name and record["top"] == profile["top"] and record["bindings"] == bindings,
            f"{name}: wrong check, top or input hashes")
    raw = evidence.add(record["raw_report"])
    require(not Path(raw).samefile(evidence.add(path)), f"{name}: need a separate raw report")
    require(evidence.files[raw] == record["report_sha256"] and text(record["engine"]),
            f"{name}: missing engine or changed raw report")
    require(type(record["exit"]) is int and record["exit"] == 0 and record["complete"] is True,
            f"{name}: engine did not complete successfully")
    require(type(record["passed"]) is bool, f"{name}: invalid verdict")
    errors = []
    if name in ("antenna", "erc"):
        if name == "erc":
            with open(raw, errors="replace") as log:
                require(not any("ERC check failed (stat=" in line for line in log),
                        "erc: raw failure contradicts the summary")
        require(type(record.get("count")) is int and record["count"] >= 0, f"{name}: invalid marker count")
        if record["count"]:
            errors.append(f"{record['count']} markers")
    elif name == "lvs":
        require(strings(record["blackboxes"]) and strings(profile["allowed_blackboxes"]) and
                sorted(record["blackboxes"]) == sorted(profile["allowed_blackboxes"]), "LVS scope differs")
        require(record["scope"] == ("boundary" if record["blackboxes"] else "full_device"),
                "LVS scope contradicts black boxes")
        if record["match"] is not True:
            errors.append("LVS mismatch")
        errors.extend(check_connections(profile["connections"], record["connections"]))
    else:
        errors.extend(check_timing(profile["spef"], record["corners"], profile["expected_io"]))
    if not record["passed"]:
        errors.append("engine reported failure")
    return dict(measurement=record, passed=not errors, failures=errors)


def bind_inputs(prof, gds_hash, ev):
    """Bind a release report or an independent timing audit to the same physical inputs."""
    inputs = {k: prof[k] for k in ("database", "export", "powered_netlist", "sdc")}
    bindings = dict(ev.bind(inputs), gds=gds_hash, spef=ev.bind(prof["spef"]), decks=ev.bind(prof["decks"]))
    require(len(set(bindings[k] for k in ("database", "powered_netlist", "sdc", "gds"))) == 4,
            "expected distinct database, netlist, SDC and layout")
    require(bindings["export"] != bindings["gds"], "the database export is a copy of the final stream")
    return bindings


def evaluate(ctx, source, profile_file, ev):
    prof = read(ev.add(profile_file))
    chip = ev.add(source.outputs["chip_gds"])
    require(chip in source.artifacts and source.artifacts[chip] == ev.files[chip][:16],
            "final stream is not the one recorded by integrate")
    geom = source.outputs["chipcheck"]
    top = prof["top"]
    require(geom["pass"] is True and text(top) and geom["tops"] == [top] and
            prof["gds_sha256"] == ev.files[chip], "assembly, top or final GDS changed")
    reports, spef = prof["reports"], prof["spef"]
    require(isinstance(reports, dict) and isinstance(spef, dict) and spef and all(map(text, spef)),
            "missing report or extraction mapping")
    scheduled = {"antenna", "lvs", "timing", "erc"}
    if "erc_not_applicable" in prof:
        require(text(prof["erc_not_applicable"]), "missing ERC applicability rationale")
        scheduled.remove("erc")
    require(set(reports) == scheduled, "missing or unexpected release reports")
    require(isinstance(prof["decks"], dict) and set(prof["decks"]) == scheduled | {"extraction"},
            "deck set differs from requested checks")
    bindings = bind_inputs(prof, ev.files[chip], ev)
    approvals = prof.get("waivers", {})
    require(isinstance(approvals, dict) and set(approvals) <= {"drc", "density"}, "unsupported waiver scope")
    results = {}
    for name in sorted(scheduled):
        try:
            results[name] = external(name, reports[name], prof, bindings, ev)
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
            results[name] = {"error": f"{name}: {exc}"}
    if "erc" not in scheduled:
        results["erc"] = {"skipped": prof["erc_not_applicable"]}
    results["xor"] = compare_stream(ctx, top, chip, ev.add(prof["export"]), ev)
    expiries = []
    for name in ("drc", "density"):
        try:
            results[name] = physical(ctx, name, top, chip, approvals.get(name, []), ev)
            expiries.extend(date.fromisoformat(w["expires"]).isoformat() for w in approvals.get(name, []))
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
            results[name] = {"error": f"{name}: {exc}"}
    return results, min(expiries, default=None)


def chip_signoff(ctx):
    """Qualify the immediately preceding integrate attempt and emit one release manifest."""
    from .scheduler import artifacts_changed
    source = ctx.parent
    profile = ctx.params.get("profile")
    require(text(profile) and Path(profile).is_absolute(), "chip_signoff needs an absolute profile path")
    require(source is not None and (source.operation or source.step) == "integrate" and
            not artifacts_changed(source), "chip_signoff requires an intact integrate parent")
    ev = Evidence(Path(profile).parent)
    try:
        results, expiry = evaluate(ctx, source, profile, ev)
        require(all(sha(f) == h for f, h in ev.files.items()), "evidence changed during chip signoff")
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        results, expiry = {"evidence": {"error": str(exc)}}, None
    checks = {}
    for name, result in results.items():
        status = ("skipped" if name == "erc" and set(result) == {"skipped"} else "inconclusive" if "error" in result
                  else "passed" if result["passed"] else "failed")
        detail = result.get("error") or result.get("skipped") or result.get("failures") or status
        if "raw" in result:
            detail = (f"{result['raw']} raw, {result['waived']} waived, "
                      f"{result['outstanding']} outstanding")
        checks["release_" + name] = dict(status=status, required=status != "skipped", detail=str(detail))
    passed = all(c["status"] == "passed" for c in checks.values() if c["required"])
    manifest = ctx.path("chip_signoff.json")
    Path(manifest).write_text(json.dumps(dict(assembly=source.id, files=ev.files, results=results,
                                             expires=expiry, passed=passed), indent=2, allow_nan=False) + "\n")
    for check in checks.values():
        check["evidence"] = [manifest, *ev.files]
    ctx.outputs.update(checkpoint=manifest, chip_signoff=manifest, assembly=source.id, checks=checks,
                       waiver_expiry=expiry)
    ctx.metrics["chip_signoff_pass"] = passed


chip_signoff.tool = True
