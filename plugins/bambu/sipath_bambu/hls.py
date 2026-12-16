"""Compile one C translation unit and publish the actual generated Verilog in the attempt."""
from __future__ import annotations

from copy import copy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from sipath.synth import clock_period_ps
from sipath.tools.run import run_tool

IMAGE = "sipath-bambu:2026.11"
INCLUDE = re.compile(r'^[ \t]*#[ \t]*(include_next|include)\b[ \t]*([^\n]+)', re.MULTILINE)


def source_files(options, base):
    source = Path(base, options["source"]).resolve()
    if source.suffix != ".c":
        raise ValueError("extensions.bambu.source must name a C translation unit")
    headers = [Path(base, name).resolve() for name in options.get("headers") or []]
    files = [source, *headers]
    if len(set(files)) != len(files):
        raise ValueError("duplicate Bambu source or header")
    return [str(path) for path in files]


def tool_identity(options, runner):
    if runner.kind == "docker":
        reference = options.get("image") or IMAGE
        proc = subprocess.run(["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}} {{.Id}}",
                               reference], capture_output=True, text=True, timeout=30)
        if proc.returncode:
            raise ValueError(f"Bambu image {reference} is unavailable; build plugins/bambu/docker/Dockerfile")
        platform, identifier = proc.stdout.strip().split()
        if platform != "linux/amd64":
            raise ValueError(f"Bambu image {reference} is {platform}; the pinned AppImage requires linux/amd64")
        return {"image": identifier, "platform": platform}
    if options.get("image"):
        raise ValueError("extensions.bambu.image requires the Docker runtime")
    binary = shutil.which("bambu")
    if not binary:
        raise FileNotFoundError("Bambu HLS executable is missing from PATH")
    path = Path(binary).resolve()
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"binary": str(path), "sha256": digest.hexdigest()}


def stage_sources(files, dest):
    paths = [Path(p).resolve() for p in files]
    root = Path(os.path.commonpath([p.parent for p in paths]))
    allowed = set(paths)
    for path in paths:
        content = path.read_text()
        logical = re.sub(r'/\*.*?\*/|//[^\n]*', ' ', content.replace('\\\n', ''), flags=re.S)
        for directive, include in INCLUDE.findall(logical):
            include = include.strip()
            if directive == "include_next":
                raise ValueError(f"{path.name}: #include_next is unsupported in staged project sources")
            if re.fullmatch(r'<[A-Za-z0-9_]+\.h>', include):
                continue
            quoted = re.fullmatch(r'"([^"]+)"', include)
            if not quoted or Path(quoted[1]).is_absolute() or (path.parent / quoted[1]).resolve() not in allowed:
                raise ValueError(f"{path.name}: include {include} must be a declared project header or system header")
        out = dest / path.relative_to(root)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, out)
    return dest / paths[0].relative_to(root)


def generate(ctx):
    d = ctx.design
    if len(d.clock_ports) != 1:
        raise ValueError("Bambu HLS needs one clock port for the generated module")
    period_ps = clock_period_ps(d.sdc, d.clock_ports[0])
    if period_ps is None or period_ps <= 0:
        raise ValueError("Bambu HLS needs a positive numeric create_clock period in the implementation SDC")
    if not re.fullmatch(r'[A-Za-z_]\w*', d.top):
        raise ValueError("the top must be a C function name")
    source = stage_sources(d.generator_inputs, Path(ctx.dir, "sources"))
    identity = d.generator_tool
    tool_ctx = ctx
    if "image" in identity:
        # Only the compiler uses AMD64. Keep the implementation runner on its original platform.
        runner = copy(ctx.runner)
        runner.platform, runner.mounts, runner.native_tools = identity["platform"], [], {}
        tool_ctx = replace(ctx, runner=runner)
    binary = identity.get("binary", "bambu")
    opts = {"image": identity.get("image")}
    version = run_tool(tool_ctx, [binary, "--version"], ctx.path("bambu-version.log"), **opts)
    run_tool(tool_ctx, [binary, str(source), f"--top-fname={d.top}", f"--clock-name={d.clock_ports[0]}",
                        f"--clock-period={period_ps / 1000:g}", "--reset-type=async", "--reset-level=high",
                        "--disable-reg-init-value"],
             ctx.path("bambu.log"), **opts)
    top = Path(ctx.path(f"{d.top}.v"))
    if not top.is_file() or not top.stat().st_size:
        raise RuntimeError(f"Bambu did not write the top-level Verilog {top.name}")
    # Bambu emits the ASIC RTL and, for operators that need it, an additional technology library.
    files = [str(path) for path in sorted(top.parent.glob("*.v")) if path.is_file()]
    manifest = Path(ctx.path("bambu.json"))
    manifest.write_text(json.dumps({"top": d.top, "clock": d.clock_ports[0], "period_ns": period_ps / 1000,
                                    "tool": identity, "version": version.strip(), "sources": d.generator_inputs,
                                    "rtl": files}, indent=2) + "\n")
    ctx.outputs.update(checkpoint=str(manifest), generated_rtl=files, bambu_tool=identity)
    ctx.metrics["bambu_rtl_files"] = len(files)
