"""A checkpoint-preserving Icarus gate replay. No plugin dependency."""
from __future__ import annotations

from copy import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from .fingerprint import file_hash
from .tools.run import run_tool, ToolFailed


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def gate_source(ctx):
    """Do not walk past a layout edit to replay a stale synthesis result."""
    a = ctx.parent
    while a:
        for field in ("verilog", "netlist"):
            path = a.outputs.get(field)
            if not isinstance(path, str):
                continue
            path = os.path.abspath(path)
            expected = (a.artifacts or {}).get(path)
            if not expected or file_hash(path) != expected:
                raise ValueError(f"{a.id}: changed or unrecorded gate netlist")
            return path, a.id, field == "verilog" and a.operation == "signoff"
        if a.modifies_layout:
            raise ValueError(f"{a.id}: run signoff after layout changes to export the current netlist")
        a = a.parent
    if ctx.design.netlist and not ctx.design.rtl:
        return os.path.abspath(ctx.design.netlist), "design", False
    raise ValueError("gls needs a selected gate netlist")


def _modules(path):
    """Use the elaborated VVP module tree, including parameterized instance names."""
    scopes, modules, scale = {}, {}, {}
    current = None
    with open(path, errors="replace") as src:
        for line in src:
            if ".scope " in line:
                m = re.match(r'^(S_\w+) \.scope (\w+), "([^"]+)" "([^"]+)" .*?(?:, (S_\w+))?;\s*$', line)
                current = None
                if m:
                    key, kind, inst, cell, parent = m.groups()
                    full = (scopes[parent] + "." if parent in scopes else "") + inst
                    scopes[key] = full
                    if kind == "module":
                        modules[full] = cell
                        current = full
            elif current and line.strip().startswith(".timescale "):
                scale[current] = tuple(map(int, line.strip().rstrip(";").split()[1:]))
    return modules, scale


def _trace(path):
    first, last, unit = None, None, None
    with open(path) as f:
        for line in f:
            if line.strip().startswith("$timescale"):
                while "$end" not in line:
                    more = next(f, "")
                    if not more or len(line) > 120:
                        raise ValueError("invalid or incomplete waveform timescale")
                    line += more
                m = re.fullmatch(r"\s*\$timescale\s+(1|10|100)\s*([fpnum]?s)\s+\$end\s*", line)
                if not m:
                    raise ValueError("unsupported waveform timescale")
                unit = m[1] + m[2]
            if line.startswith("#"):
                t = int(line[1:])
                if last is not None and t < last:
                    raise ValueError("non-monotonic waveform")
                first, last = t if first is None else first, t
    if not unit or first != 0 or not last:
        raise ValueError("missing waveform timescale or observation interval")
    return dict(file=str(path), sha256=sha256(path), tick=unit, start=first, end=last)


def replay(ctx, params, out, record):
    from .gls_sdf import validate
    base = Path(ctx.design.sdc).resolve().parent
    top, dut = params["sim_top"], params["dut"]
    if not all(isinstance(v, str) and re.fullmatch(r"[a-zA-Z_][\w$]*", v) for v in (top, dut)):
        raise ValueError("gls needs a literal simulation top and a direct DUT instance")
    if not params["testbench"]:
        raise ValueError("gls.testbench is required")
    gate, attempt, routed = gate_source(ctx)
    tb = str((base / params["testbench"]).resolve(strict=True))
    models = [str((base / p).resolve(strict=True)) for p in params["models"]]
    stimulus = [str((base / p).resolve(strict=True)) for p in params["stimulus"]]
    scope = f"{top}.{dut}"
    files = [gate, tb, *models, *stimulus]
    sdf = params.get("sdf")
    if sdf:
        sdf = str((base / sdf).resolve(strict=True))
        files.append(sdf)
        if not routed or not params.get("corner") or params["netlist_sha256"] != sha256(gate) or \
                params["sdf_sha256"] != sha256(sdf):
            raise ValueError("SDF needs the selected signoff netlist, corner and exact netlist/SDF SHA-256 pair")
    elif any(params.get(k) for k in ("corner", "sdf_sha256", "netlist_sha256")):
        raise ValueError("timing bindings require an SDF")
    if len(files) != len(set(files)):
        raise ValueError("duplicate replay input")
    record.update(netlist=gate, source=attempt, top=ctx.design.top, scope=scope, seed=params["seed"],
                  simulator="iverilog", testbench=tb, models=models, stimulus=stimulus,
                  activity="sdf_iopath" if sdf else "functional", inputs={p: sha256(p) for p in files})
    timeout = params["timeout_s"]
    job = copy(ctx)
    job.dir = str(out)

    def tool(args, name):
        log = str(out / (name + ".log"))
        record["logs"][name] = log
        return run_tool(job, args, log, timeout=timeout, mounts=files)

    for exe in ("iverilog", "vvp"):
        record[exe] = tool([exe, "-V"], exe).splitlines()[0]
    for src in stimulus:
        dest = out / Path(src).name
        if dest.exists() or dest.name in {"replay.vvp", "driver.v", "activity.vcd", "sources", "annot.sdf",
                                         "compile.log", "run.log"}:
            raise ValueError(f"reserved or duplicate stimulus basename {dest.name}")
        shutil.copyfile(src, dest)
    lines = ["`timescale 1ns/1ps", "module __sipath_gls;", "initial begin"]
    if sdf:
        shutil.copyfile(sdf, out / "annot.sdf")
        lines.append(f'$sdf_annotate("annot.sdf", {scope});')
    if params["waveform"] or sdf:
        lines.append(f'$dumpfile("activity.vcd"); $dumpvars(0,{scope});')
    lines.extend(["end", "endmodule"])
    (out / "driver.v").write_text("\n".join(lines) + "\n")
    args = ["iverilog", "-g2012", "-Mall=sources", "-s", top, "-s", "__sipath_gls", "-o", "replay.vvp"]
    if sdf:
        args += ["-gspecify", "-T" + params["delay"]]
    else:
        args += ["-DFUNCTIONAL", "-DUNIT_DELAY="]
    record["compile"] = [*args, *models, gate, tb, "driver.v"]
    compile_log = tool(record["compile"], "compile")
    modules, scales = _modules(out / "replay.vvp")
    if modules.get(scope) != ctx.design.top:
        raise ValueError(f"expected {ctx.design.top} at {scope}, found {modules.get(scope)}")
    for source in (out / "sources").read_text().splitlines():
        if source != "driver.v" and source not in files:
            raise ValueError(f"undeclared compiler dependency {source}, supply expanded HDL")
    if sdf:
        leaves = {k[len(scope)+1:]: v for k, v in modules.items() if k.startswith(scope + ".")
                  and not any(child.startswith(k + ".") for child in modules)}
        record["sdf"] = validate(Path(sdf).read_text(), ctx.design.top, leaves,
                                 {name: scales[scope + "." + name] for name in leaves}, params["delay"])
        record["sdf"].update(file=sdf, corner=params["corner"])
    cmd = ["vvp", "-N", "replay.vvp", f"+SIPATH_SEED={params['seed']}"]
    if sdf:
        cmd.append("-sdf-verbose")
    record["run"] = cmd
    output = tool(cmd, "run")
    if sdf and ("SDF INFO: Loading annot.sdf" not in output or
                re.search(r"warning|unable to match|not found|unsupported|sorry:|SDF ERROR", compile_log + output, re.I)):
        raise ValueError("incomplete or unsupported SDF annotation, see compiler and simulator logs")
    record["completed"] = output.splitlines().count("SIPATH_GLS_PASS") == 1
    record["violations"] = [s for s in output.splitlines() if re.search(
        r"(?i)^\s*(?:ERROR:|FATAL:|SIPATH_GLS_(?:FAIL|TIMING_ERROR))|timing violation|assertion failed", s)]
    if record["violations"] or not record["completed"]:
        raise ValueError("assertion, timing error or missing unique SIPATH_GLS_PASS line")
    if params["waveform"] or sdf:
        record["waveform"] = _trace(out / "activity.vcd")
    if any(sha256(p) != digest for p, digest in record["inputs"].items()):
        raise ValueError("simulation inputs changed during replay")


def gls(ctx):
    """Replay the most recent selected netlist and preserve the incoming checkpoint."""
    if not ctx.parent or not ctx.parent.checkpoint:
        raise ValueError("run gls after synthesis or signoff")
    out = Path(tempfile.mkdtemp(prefix="replay-", dir=ctx.dir))
    report = Path(ctx.dir) / "gls.json"
    record = {"schema_version": 1, "logs": {}, "pass": False, "completed": False, "violations": []}
    ctx.outputs.update(checkpoint=ctx.parent.checkpoint, gls=str(report))
    try:
        replay(ctx, ctx.params, out, record)
        record["pass"] = True
    except (ValueError, OSError, ToolFailed) as exc:
        record["error"] = str(exc)
        record["timeout"] = "timed out" in str(exc)
        if (out / "run.log").is_file():
            record["violations"] += [s for s in (out / "run.log").read_text(errors="replace").splitlines()
                                     if "FATAL:" in s or "ERROR:" in s]
        # Keep the result on the selected chain. A thrown attempt would leave
        # the previous signoff head looking green even if the DUT fails.
    finally:
        if (out / "activity.vcd").exists():
            ctx.outputs["gls_vcd"] = str(out / "activity.vcd")
        report.write_text(json.dumps(record, indent=2) + "\n")
        ev = [str(report), *record.get("inputs", {}), *record["logs"].values()]
        if ctx.outputs.get("gls_vcd"):
            ev.append(ctx.outputs["gls_vcd"])
        ctx.metrics["gls_pass"] = record["pass"]
        state = "passed" if record["pass"] else ("failed" if record["violations"] else "inconclusive")
        ctx.outputs["checks"] = {"gls": {"status": state, "required": True, "evidence": ev,
                                         "detail": record.get("error", "testbench completed")}}


gls.tool = True
gls.layout_read_only = True
