"""Pin a functional OpenFrame assembly to a checked integration and wrapper revision.

The frame topology is the pinned harness netlist. Geometry checks establish
wrapper identity, not extracted full-chip connectivity or timing.
"""
from __future__ import annotations

import json
from pathlib import Path

from .fingerprint import digest, file_hash

SCHEMA = "sipath.openframe.v2"


def _record(path):
    if not path or not Path(path).is_file() or not Path(path).stat().st_size:
        raise ValueError(f"missing or empty assembly input: {path}")
    path = str(Path(path).resolve())
    return {"path": path, "digest": file_hash(path)}


def _identity(data):
    return digest({k: v for k, v in data.items() if k != "identity"})


def _qualification(path):
    """Limit the claim to standard wrapper checks evidenced by the pinned signoff report."""
    from .params import SIGNOFF_REQUIRED
    from .verdict import TIMING, signoff_evidence, signoff_failures

    report = signoff_evidence({"signoff": path}, {})
    if not report["pass"]:
        raise ValueError("wrapper signoff failed")
    omitted, informational = [], []
    for name in SIGNOFF_REQUIRED:
        result = report.get("timing" if name in TIMING else name)
        if (name not in report["checks"] or not isinstance(result, dict) or not result
                or result.get("skipped") or result.get("applicable") is False):
            omitted.append(name)
        elif name not in report["required"]:
            informational.append(name)
    failed = sorted(set(signoff_failures(report)) & set(SIGNOFF_REQUIRED))
    return {"status": "functional_only" if omitted or informational or failed else "qualified",
            "omitted_checks": omitted, "informational_checks": informational, "failed_checks": failed}


def write(path, *, signoff_id, top, wrapper, files, corners, pads):
    """Write the source inventory. Per-corner views in this inventory describe the wrapper only."""
    if not corners or not pads:
        raise ValueError("assembly needs wrapper corners and a pad map")
    data = {"schema": SCHEMA, "top": top, "wrapper": wrapper, "signoff_id": signoff_id,
            "scope": "functional assembly of frame reference netlist and powered wrapper",
            "wrapper_qualification": _qualification(files["signoff"]),
            "assumptions": ["digital power-on reset", "no extracted frame delays"],
            "files": {key: _record(value) for key, value in files.items()},
            "wrapper_corners": {name: {k: _record(v) for k, v in views.items()}
                                for name, views in corners.items()}, "pads": pads}
    data["identity"] = _identity(data)
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    return load(path, files["chip_gds"], files["wrapper_gds"])


def load(path, chip_gds, wrapper_gds):
    """Validate both layout identities and every artifact before a consumer reads a view."""
    data = json.loads(Path(path).read_text())
    if data.get("schema") != SCHEMA or data.get("identity") != _identity(data):
        raise ValueError("invalid or changed assembly manifest")
    files = data["files"]
    required = {"chip_gds", "wrapper_gds", "wrapper", "powered_wrapper", "frame_top", "frame_io",
                "chipcheck", "signoff", "wrapper_sdc"}
    if (not required.issubset(files) or not any(k.startswith("model:") for k in files)
            or not data.get("pads") or not data.get("wrapper_corners")):
        raise ValueError("incomplete assembly manifest")
    for key, target in (("chip_gds", chip_gds), ("wrapper_gds", wrapper_gds)):
        if files[key] != _record(target):
            raise ValueError(f"assembly is for another {key}")
    for name, views in [("assembly", files), *data["wrapper_corners"].items()]:
        if name != "assembly" and not {"liberty", "spef"}.issubset(views):
            raise ValueError(f"missing wrapper timing information at {name}")
        for key, item in views.items():
            if _record(item["path"]) != item:
                raise ValueError(f"changed assembly input: {name}/{key}")
    if data.get("wrapper_qualification") != _qualification(files["signoff"]["path"]):
        raise ValueError("assembly wrapper qualification differs from signoff")
    check = json.loads(Path(files["chipcheck"]["path"]).read_text())
    if check.get("pass") is not True or check.get("tops") != [data["top"]]:
        raise ValueError("assembly chipcheck does not match the integrated top")
    return data


def current(ctx):
    """Resolve the nearest integration, never a handoff from an older chip."""
    from .scheduler import artifacts_changed
    from .verdict import _modifies
    node = ctx.parent
    while node is not None and not node.outputs.get("chip_gds"):
        if _modifies(vars(node)):
            raise ValueError(f"layout changed after integration at {node.id}")
        node = node.parent
    if node is None or not node.outputs.get("chip_assembly"):
        raise ValueError("run integrate with assembly_views enabled for this chip")
    path = node.outputs["chip_assembly"]
    if (not node.artifacts or node.artifacts.get(str(Path(path).absolute())) != file_hash(path) or
            not file_hash(path) or artifacts_changed(node)):
        raise ValueError("assembly artifacts have changed since integration")
    from .steps.finish import _wrapper_source
    source = _wrapper_source(node.parent, powered=True)
    data = load(path, node.outputs["chip_gds"], source.outputs["gds"])
    if (data["signoff_id"] != source.id or data["files"]["powered_wrapper"] != _record(source.outputs["verilog_pwr"])
            or data["files"]["wrapper"] != _record(source.outputs["verilog"])
            or data["files"]["signoff"] != _record(source.outputs["signoff"])):
        raise ValueError("assembly wrapper revision differs from signoff")
    return data


def preflight(ctx):
    """Check the wrapper and extraction before integration and again at publication."""
    if ctx.design.harness != "openframe" or ctx.design.top != "openframe_project_wrapper":
        raise ValueError("assembly_views supports the OpenFrame wrapper only")
    from .scheduler import artifacts_changed
    from .signoff import _current_extraction, _spef_digests
    from .verdict import layout_verdict
    if not layout_verdict(ctx.parent)["pass"]:
        raise ValueError("assembly_views requires passing wrapper verification")
    extract = _current_extraction(ctx.parent)
    if extract is None or artifacts_changed(extract):
        raise ValueError("assembly needs a current extraction")
    spefs = extract.outputs["spef_corners"]
    corners = list(ctx.pdk.signoff_corners())
    if not corners or not spefs or any(not spefs.get(c.name) for c in corners):
        raise ValueError("assembly needs wrapper SPEF for every signoff corner")
    _spef_digests(extract, spefs)
    return {c.name: {"liberty": c.liberty, "spef": spefs[c.name]} for c in corners}


def publish(ctx, harness, source):
    """Bind the checked, integrated OpenFrame geometry and its simulation sources."""
    corners = preflight(ctx)
    root = Path(harness.root)
    frame = harness.spec["frame"]
    models = frame["simulation"]
    top = frame["magic"]["top"]
    golden = root / harness.spec["precheck"]["golden"]
    files = {"chip_gds": ctx.outputs["chip_gds"], "chipcheck": ctx.path("chipcheck.json"),
             "wrapper_gds": source.outputs["gds"], "wrapper": source.outputs["verilog"],
             "powered_wrapper": source.outputs["verilog_pwr"], "signoff": source.outputs["signoff"],
             "wrapper_sdc": ctx.design.signoff_sdc or ctx.design.sdc,
             "frame_top": golden / "verilog/gl" / f"{top}.v", "frame_io": root / frame["netlist"],
             "frame_layout": root / frame["magic"]["file"],
             "model:por": root / models["por"]}
    for name in models["frame_cells"]:
        files["model:" + name] = root / frame["cells"] / "verilog/gl" / (name + ".v")
    ref = Path(ctx.pdk.release["tree"]) / "libs.ref"
    for family, names in models["verilog"].items():
        for name in names:
            files[f"model:{family}/{name}"] = ref / family / "verilog" / (name + ".v")
    pads = {f"gpio[{i}]": {"input": f"gpio_in[{i}]", "output": f"gpio_out[{i}]",
                            "enable_low": f"gpio_oeb[{i}]"} for i in range(harness.spec["defines"]["OPENFRAME_IO_PADS"])}
    path = ctx.path("chip_assembly.json")
    data = write(path, signoff_id=source.id, top=top, wrapper=ctx.design.top, files=files, corners=corners, pads=pads)
    evidence = [path] + [f["path"] for f in data["files"].values()]
    evidence.extend(f["path"] for views in data["wrapper_corners"].values() for f in views.values())
    qualification = data["wrapper_qualification"]
    detail = f"Functional assembly views, wrapper {qualification['status']}"
    if qualification["omitted_checks"]:
        detail += ", omitted " + ", ".join(qualification["omitted_checks"])
    ctx.outputs.setdefault("checks", {})["assembly_views"] = {
        "status": "passed", "required": True, "detail": detail,
        "evidence": sorted(set(evidence))}
    ctx.outputs["chip_assembly"] = path
