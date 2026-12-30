"""Gate simulation, checked trace windows and trace2power conversion."""
import hashlib
import json
import re
import shlex
import shutil
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from sipath.fingerprint import file_hash
from sipath.tools.run import run_tool, runner

from .config import resolve


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")


def netlist(ctx):
    a = ctx.parent
    while a:
        path = a.outputs.get("netlist")
        if isinstance(path, str):
            expected = (a.artifacts or {}).get(str(Path(path).absolute()))
            if not expected or file_hash(path) != expected:
                raise ValueError(f"netlist changed since {a.id}, rerun synthesis")
            return path
        a = a.parent
    if ctx.design.netlist and Path(ctx.design.netlist).is_file():
        return ctx.design.netlist
    raise ValueError("power_activity needs the synth output or a supplied gate netlist")


def write_clock_gates(directory):
    """Functional models for SKY130 HD statetable cells omitted by read_liberty.

    The enable latch is transparent while CLK is low. Scan enable is
    combined with GATE before the latch (latch_posedge_precontrol).
    Use a Verilator library directory so explicit models take precedence.
    """
    directory.mkdir(exist_ok=True)
    for scan in (False, True):
        for strength in (1, 2, 4):
            cell = f"sky130_fd_sc_hd__{'s' if scan else ''}dlclkp_{strength}"
            inputs = "SCE, GATE, CLK" if scan else "GATE, CLK"
            enable = "GATE | SCE" if scan else "GATE"
            (directory / f"{cell}.v").write_text(
                f"module {cell}(output GCLK, input {inputs});\n"
                "  reg held;\n"
                f"  always @* if (!CLK) held = {enable};\n"
                "  assign GCLK = CLK & held;\n"
                "endmodule\n")


def verilator(cfg, gate, jobs):
    return ["verilator", "--binary", "--timing", "--trace", "--trace-underscore",
            "--top-module", cfg.sim_top, "-Wno-fatal", "-j", str(jobs), "-y", "clock_gates",
            "--Mdir", "/tmp/obj", "-o", "/tmp/sim", *cfg.sources, cfg.testbench, gate, "/tmp/cells.v"]


def trace_command(cfg, vcd, output, mode):
    # trace2power floors a floating-point count. Nudge an exact integral
    # window away from the lower boundary, then verify the emitted spans.
    freq = (1e9 / cfg.period_ns) * (1 + 1e-12)
    args = ["trace2power", "--clk-freq", str(freq), "--limit-scope", cfg.vcd_scope,
            "--top", cfg.top, "--remove-virtual-pins", "--ignore-date", "-f", "saif"]
    if mode in ("peak", "glitch"):
        args += ["--per-clock-cycle"]
    if mode == "glitch":
        args += ["--only-glitches", "--clock-name", cfg.clock]
    return [*args, "--output", str(output), str(vcd)]


def convert(ctx, cfg, vcd, mode, count=1):
    out = Path(ctx.dir) / (mode + ".saif" if count == 1 else mode)
    if count > 1:
        out.mkdir()
    run_tool(ctx, trace_command(cfg, vcd, out, mode), ctx.path(mode + ".log"),
             timeout=cfg.timeout_s, image=cfg.image)
    if count == 1:
        paths = [out]
    else:
        paths = cycle_files(out, count)
    if any(not p.is_file() or not p.stat().st_size for p in paths):
        raise ValueError(f"trace2power produced incomplete {mode} activity")
    return paths


def cycle_files(directory, count):
    paths = list(Path(directory).glob("*.saif"))
    if any(not p.stem.isdecimal() for p in paths):
        raise ValueError("expected numeric trace2power cycle names")
    paths.sort(key=lambda p: int(p.stem))
    if [int(p.stem) for p in paths] != list(range(count)):
        raise ValueError(f"expected all {count} consecutive cycle files in {directory}, got {len(paths)}")
    return paths


def _rebase(vcd, target, start, end):
    """Snapshot the Verilator signal state at the first edge, then shift timestamps.

    trace2power uses the value at the start of a window as the initial
    state and counts transitions up to and including the ending edge.
    """
    initial = {}
    with vcd.open() as src, target.open("w") as dst:
        for line in src:
            dst.write(line)
            if line.lstrip().startswith("$enddefinitions"):
                break
        emitted = False
        last = start
        for line in src:
            if line.startswith("#"):
                stamp = int(line[1:])
                if stamp <= start:
                    continue
                if not emitted:
                    dst.write("#0\n")
                    dst.writelines(initial.values())
                    initial.clear()
                    emitted = True
                if stamp > end:
                    break
                dst.write(f"#{stamp - start}\n")
                last = stamp
            elif emitted:
                dst.write(line)
            elif line.strip() and not line.startswith("$"):
                # A scalar has no space before its identifier. Vectors and
                # real-valued changes have the identifier in the second field.
                key = line[1:].strip() if line[0] in "01xXzZ" else line.split()[-1]
                initial[key] = line
        if last < end:
            dst.write(f"#{end - start}\n")


def window(vcd, cfg):
    """Scan a Verilator VCD. Only trim the copy passed to trace2power."""
    if not vcd.is_file() or not vcd.stat().st_size:
        raise ValueError('missing activity.vcd, add $dumpfile("activity.vcd") and $dumpvars to the testbench')
    stack, found, examples = [], set(), []
    wanted = {cfg.vcd_scope, *(s["vcd_scope"] for s in cfg.scopes)}
    scale, clock_id, last, first = None, None, None, None
    first_edge = last_edge = spacing = None
    previous = None
    active = "0" if cfg.cycle_origin == "falling_edge" else "1"
    toggled = False
    header = True
    with vcd.open() as f:
        for line in f:
            if header:
                words = line.split()
                if not words:
                    continue
                if words[0] == "$timescale":
                    while "$end" not in line:
                        more = next(f, "")
                        if not more:
                            raise ValueError("incomplete VCD timescale")
                        line += more
                    m = re.search(r"\$timescale\s+(\d+)\s*(s|ms|us|ns|ps|fs)\s+\$end", line)
                    if not m:
                        raise ValueError("invalid VCD timescale")
                    scale = Decimal(m[1]) * Decimal(10) ** (9 - 3 * ("s", "ms", "us", "ns", "ps", "fs").index(m[2]))
                elif words[0] == "$scope":
                    stack.append(words[2])
                    name = ".".join(stack)
                    if name in wanted:
                        found.add(name)
                    if len(examples) < 5:
                        examples.append(name)
                elif words[0] == "$upscope":
                    stack.pop()
                elif words[0] == "$var" and ".".join(stack) == cfg.vcd_scope and words[4] == cfg.clock:
                    clock_id = words[3]
                elif words[0] == "$enddefinitions":
                    header = False
            elif line.startswith("#"):
                stamp = int(line[1:])
                if last is not None and stamp < last:
                    raise ValueError("VCD timestamps out of order")
                if first is None:
                    first = stamp
                last = stamp
            elif line[:1] in ("0", "1") and line[1:].strip() == clock_id:
                toggled |= previous is not None and previous != line[0]
                if line[0] == active and previous != active:
                    if first_edge is None:
                        first_edge = last
                    elif last_edge is not None:
                        gap = last - last_edge
                        spacing = min(spacing, gap) if spacing is not None else gap
                    last_edge = last
                previous = line[0]
    if header or not scale or first != 0 or not last:
        raise ValueError("need a nonempty VCD with timescale, complete header and timestamps starting at zero")
    if wanted - found:
        raise ValueError(f"missing VCD scope {sorted(wanted - found)}. Found {examples}. "
                         "Internal scopes require a preserved hierarchical netlist.")
    if not clock_id or first_edge is None or not toggled:
        raise ValueError(f"missing or inactive clock {cfg.clock!r} in {cfg.vcd_scope}")
    ticks = Decimal(str(cfg.period_ns)) / scale
    if ticks != int(ticks):
        raise ValueError("clock period cannot be represented in VCD ticks")
    if spacing is not None and spacing != ticks:
        raise ValueError(f"VCD clock {cfg.clock} has minimum spacing {spacing * scale} ns, "
                         f"expected {cfg.period_ns} ns. Check the testbench and SDC.")
    start = 0 if cfg.cycle_origin == "time_zero" else first_edge
    complete, tail = divmod(last - start, int(ticks))
    if not complete:
        raise ValueError("VCD contains no complete clock period")
    warnings = []
    if tail and complete < cfg.max_cycles:
        if not cfg.allow_partial:
            raise ValueError(f"incomplete last clock period from {cfg.cycle_origin}, finish on a matching "
                             "edge, limit max_cycles or set allow_partial")
        warnings.append(f"Discarded {tail} ticks of a partial cycle.")
    count = min(complete, cfg.max_cycles)
    end = start + count * int(ticks)
    if first_edge > end:
        raise ValueError(f"no active {cfg.clock} edge within the selected window")
    target = vcd
    if start or last > end:
        target = vcd.with_name("window.vcd")
        _rebase(vcd, target, start, end)
    return {"file": target.name, "cycles": count, "ticks_per_cycle": int(ticks),
            "origin": cfg.cycle_origin, "start_ticks": start, "start_ns": float(start * scale),
            "duration_ticks": end - start,
            "end_ticks": end, "trace_ticks": last, "warnings": warnings}


def simulation_inputs(cfg, gate):
    # Analysis modes, budget, scopes within the DUT and max_cycles do not
    # change the compiled simulation. All code affecting it is included.
    return {"top": cfg.top, "sim_top": cfg.sim_top, "vcd_scope": cfg.vcd_scope,
            "clock": cfg.clock, "period_ns": cfg.period_ns, "image": cfg.image,
            "implementation": digest(__file__), "netlist": digest(gate), "liberty": digest(cfg.liberty),
            "testbench": [cfg.testbench, digest(cfg.testbench)],
            "sources": [[p, digest(p)] for p in cfg.sources]}


def reuse_vcd(directory, inputs):
    for path in sorted(directory.parent.glob("*/power_activity.json"), reverse=True):
        if path.parent == directory:
            continue
        src = path.parent / "activity.vcd"
        try:
            old = json.loads(path.read_text())
            if (not old.get("gls") and old.get("simulation") == inputs and src.is_file()
                    and old.get("vcd_sha256") == digest(src)):
                shutil.copyfile(src, directory / "activity.vcd")
                return str(src)
        except (OSError, ValueError, AttributeError):
            continue
    return None


def simulate(ctx, cfg, gate, reuse):
    # Yosys' functional Liberty models avoid unsupported UDPs in foundry HDL.
    script = """verilator --version > verilator.version
openroad -version > openroad.version
yosys -V > yosys.version
cat /usr/local/share/trace2power.version > trace2power.version
"""
    if not reuse:
        write_clock_gates(Path(ctx.dir) / "clock_gates")
        script += """cp "$1" /tmp/cells.lib
yosys -Q -p 'read_liberty -ignore_miss_func -ignore_miss_dir /tmp/cells.lib; write_verilog -noattr /tmp/cells.v'
"""
        script += shlex.join(verilator(cfg, gate, min(4, ctx.threads or 1))) + "\n/tmp/sim\n"
    run_tool(ctx, ["sh", "-ec", script, "simulate", cfg.liberty], ctx.path("simulation.log"),
             timeout=cfg.timeout_s, mounts=[cfg.testbench, *cfg.sources, gate, cfg.liberty], image=cfg.image)
    return {tool: Path(ctx.path(tool + ".version")).read_text().strip()
            for tool in ("verilator", "openroad", "yosys", "trace2power")}


def gls_activity(ctx, cfg, dest):
    """Copy a selected replay only after rechecking its inputs, scope and waveform."""
    a = ctx.parent
    if not a or a.operation != "gls" or not a.outputs.get("gls_vcd"):
        raise ValueError("from_gls requires gls with a waveform as the immediate parent")
    manifest, wave = a.outputs["gls"], a.outputs["gls_vcd"]
    for path in (manifest, wave):
        if not a.artifacts.get(path) or file_hash(path) != a.artifacts[path]:
            raise ValueError(f"GLS evidence changed since {a.id}")
    row = json.loads(Path(manifest).read_text())
    if (row["pass"] is not True or row["scope"] != cfg.vcd_scope or row["top"] != cfg.top
            or row["scope"].split(".")[0] != cfg.sim_top or Path(row["testbench"]) != Path(cfg.testbench).resolve()
            or row["waveform"]["sha256"] != digest(wave) or row["waveform"]["file"] != wave
            or row["netlist"] not in row["inputs"] or any(digest(f) != h for f, h in row["inputs"].items())
            or any(str(Path(src).resolve()) not in row["inputs"] for src in cfg.sources)):
        raise ValueError("GLS inputs, testbench, scope or waveform differ")
    if row.get("sdf") and row["sdf"]["corner"] != cfg.corner:
        raise ValueError("SDF and power corner differ")
    shutil.copyfile(wave, dest)
    if digest(dest) != row["waveform"]["sha256"]:
        raise ValueError("waveform changed while copying")
    return row["netlist"], wave, {"attempt": a.id, "manifest": manifest, "manifest_sha256": digest(manifest),
                                  "mode": row["activity"], "sdf": row.get("sdf"), "seed": row["seed"]}


def power_activity(ctx):
    cfg = resolve(ctx.design, ctx.pdk)
    if runner(ctx).kind != "docker":
        raise ValueError("sipath-power requires SIPATH_RUNTIME=docker and the plugin image")
    if {"sh", "trace2power"} & set(getattr(runner(ctx), "native_tools", {}) or {}):
        raise ValueError("remove sh and trace2power overrides from native_tools to use the pinned image")
    if ctx.parent is None or not ctx.parent.checkpoint:
        raise ValueError("place power_activity after extract to pass through a layout checkpoint")
    directory = Path(ctx.dir)
    source = None
    if (getattr(ctx, "params", None) or {}).get("from_gls"):
        gate, reused, source = gls_activity(ctx, cfg, directory / "activity.vcd")
    else:
        gate = netlist(ctx)
    inputs = simulation_inputs(cfg, gate)
    if not source:
        reused = reuse_vcd(directory, inputs)
    versions = simulate(ctx, cfg, gate, reused)
    vcd = directory / "activity.vcd"
    info = window(vcd, cfg)
    trace = directory / info["file"]
    avg, = convert(ctx, cfg, trace, "average")
    if source and (digest(source["manifest"]) != source["manifest_sha256"] or digest(vcd) != digest(reused)):
        raise ValueError("selected replay changed during activity conversion")
    if inputs != simulation_inputs(cfg, gate) or cfg != resolve(ctx.design, ctx.pdk):
        raise ValueError("simulation inputs changed during power_activity, rerun the step")
    manifest = directory / "power_activity.json"
    implementation = {p.name: digest(p) for p in sorted(Path(__file__).parent.glob("*.py"))}
    write_json(manifest, {"schema_version": 1, "config": asdict(cfg), "simulation": inputs,
                          "gls": source, "pdk": ctx.pdk.name, "verilator_argv": None if source else verilator(cfg, gate, min(4, ctx.threads or 1)),
                          "trace2power_argv": trace_command(cfg, trace, avg, "average"),
                          "netlist": gate, "implementation": implementation,
                          "tool_versions": versions, "image_digest": cfg.image,
                          "vcd_sha256": digest(vcd), "vcd_reused_from": reused, "window": info,
                          "average_saif_sha256": digest(avg)})
    ctx.outputs.update(checkpoint=ctx.parent.checkpoint, power_activity=str(manifest),
                       power_vcd=str(vcd), power_window=str(trace), power_saif=str(avg),
                       checks={"power_stimulus": {"status": "passed", "required": True,
                               "evidence": [str(manifest), cfg.testbench, *cfg.sources, cfg.image_file,
                                            gate, cfg.liberty]}})
    ctx.metrics["power_analysis_done"] = 1
