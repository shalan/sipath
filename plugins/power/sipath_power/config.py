"""Resolve the power extension without evaluating design Tcl."""
import math
import re
from dataclasses import dataclass
from pathlib import Path

from sipath import sdc
from sipath.fields import F, check_object

MODES = ("average", "peak", "glitch")


def enabled_modes(modes):
    if not modes or set(modes) - set(MODES):
        raise ValueError(f"choose one or more power modes from {MODES}")
    return MODES[:1 + max(MODES.index(m) for m in modes)]


FIELDS = {
    "testbench": F("path", "SystemVerilog testbench relative to the SDC", required=True),
    "sources": F("list[path]", "Additional simulation sources, compiled in order"),
    "sim_top": F("str", "Verilator top module", required=True),
    "vcd_scope": F("str", "Exact dot-separated DUT scope in the VCD", required=True),
    "image_file": F("path", "Docker image ID file relative to the SDC, default power-image.id"),
    "clock": F("str", "Clock port used for cycle windows"),
    "cycle_origin": F("str", "Start of cycle zero, default rising_edge",
                      choices=("rising_edge", "falling_edge", "time_zero")),
    "period_ns": F("number", "Clock period if the SDC cannot be resolved statically"),
    "modes": F("list[str]", "average, peak, glitch (each includes the preceding modes)"),
    "max_cycles": F("int", "Maximum number of complete cycles to analyze"),
    "timeout_s": F("int", "Timeout per external tool or OpenROAD call"),
    "corner": F("str", "Active SiPath timing corner, default typical"),
    "allow_partial": F("bool", "Allow a trailing incomplete cycle to be discarded"),
    "peak_budget_w": F("number", "Optional upper bound on cycle power in watts"),
    "min_coverage": F("number", "Minimum fraction of annotated layout pins, default 1.0"),
    "keep_cycle_saif": F("bool", "Retain per-cycle layout SAIF files for debugging, default false"),
    "scopes": F("list[object]", "Named average-power scopes", fields={
        "name": F("str", "Report name", required=True),
        "vcd_scope": F("str", "Exact VCD scope", required=True),
        "netlist_instance": F("str", "Instance path with / separators, or . for the DUT", required=True),
    }),
}


def _positive(v, field):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        raise ValueError(f"extensions.power.{field} must be finite and positive")
    return v


def _clock(design, options):
    ports = design.clock_ports or sdc.clock_ports(design.sdc)
    clock = options.get("clock") or (ports[0] if len(ports) == 1 else None)
    if not clock or clock not in ports:
        raise ValueError(f"set extensions.power.clock to one of the clock ports {ports}")
    values = set()
    for line, env in sdc.clock_definitions(Path(design.sdc).read_text()):
        if clock in sdc.clock_targets(line, env, bare=True):
            word = sdc.clock_arguments(line)[0] or ""
            operands = env.get(word[1:].strip("{}"), (word,)) if word.startswith("$") else (word,)
            for operand in operands:
                try:
                    values.add(float(operand.strip('{}"')))
                except ValueError:
                    values.add(None)
    period = options.get("period_ns")
    if len(values) == 1 and None not in values:
        inferred = values.pop()
        if period is not None and period != inferred:
            raise ValueError(f"period_ns disagrees with {clock} SDC period {inferred}")
        period = inferred
    if period is None:
        raise ValueError(f"cannot infer the SDC period of {clock}, set extensions.power.period_ns")
    return clock, float(_positive(period, "period_ns"))


@dataclass(frozen=True)
class Config:
    top: str
    sim_top: str
    vcd_scope: str
    testbench: str
    sources: tuple[str, ...]
    image_file: str
    image: str
    clock: str
    period_ns: float
    cycle_origin: str
    modes: tuple[str, ...]
    max_cycles: int
    timeout_s: int
    corner: str
    liberty: str
    allow_partial: bool
    peak_budget_w: float | None
    min_coverage: float
    keep_cycle_saif: bool
    scopes: tuple[dict, ...]


def resolve(design, pdk):
    o = design.extensions.get("power") or {}
    errors = []
    check_object("extensions.power", FIELDS, o, errors)
    for key, value in o.items():
        if value is None and key not in {"peak_budget_w", "clock", "period_ns"}:
            errors.append(f"extensions.power.{key} cannot be null")
    if errors:
        raise ValueError("\n".join(errors))
    if not design.sdc:
        raise ValueError("power analysis requires a design SDC")
    root = Path(design.sdc).absolute().parent

    def source(name, label):
        if not name or not (root / name).is_file():
            raise ValueError(f"missing {label} {name!r} (relative to {root})")
        return str((root / name).absolute())

    testbench = source(o.get("testbench"), "testbench")
    sources = tuple(source(p, "simulation source") for p in o.get("sources", []))
    for path in (testbench, *sources):
        if Path(path).suffix.lower() not in {".v", ".sv"}:
            raise ValueError(f"expected Verilog or SystemVerilog source, got {path}")
        text = re.sub(r"//[^\n]*|/\*.*?\*/", "", Path(path).read_text(), flags=re.DOTALL)
        if re.search(r"\x60include\b|\$(?:readmem[hb]|fopen)\b", text):
            raise ValueError(f"use self-contained sources without includes or file inputs in {path}")
    image_file = source(o.get("image_file", "power-image.id"), "image ID file, build the power image first")
    image = Path(image_file).read_text().strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError(f"{image_file} must contain an immutable Docker image ID (sha256:...)")
    if not re.fullmatch(r"[a-zA-Z_][\w$]*", o.get("sim_top") or ""):
        raise ValueError("sim_top must be a Verilog identifier")
    scope = o.get("vcd_scope")
    if not scope or any(not x or re.search(r"\s", x) for x in scope.split(".")):
        raise ValueError("vcd_scope must name the DUT in the VCD")
    clock, period = _clock(design, o)
    corners = {c.name: c.liberty for c in pdk.analysis_corners()}
    corner = o.get("corner", pdk.typical().name)
    if corner not in corners:
        raise ValueError(f"select an active power corner from {list(corners)}")
    modes = enabled_modes(o.get("modes", ["average"]))
    minimum = _positive(o.get("min_coverage", 1.0), "min_coverage")
    if minimum > 1:
        raise ValueError("extensions.power.min_coverage must be a fraction in (0, 1]")
    budget = o.get("peak_budget_w")
    if budget is not None:
        _positive(budget, "peak_budget_w")
        if "peak" not in modes:
            raise ValueError("peak_budget_w requires peak or glitch mode")
    names = set()
    scopes = o.get("scopes", [])
    for item in scopes:
        name, inst = item["name"], item["netlist_instance"]
        if not re.fullmatch(r"[a-zA-Z_][\w-]*", name or "") or name in names:
            raise ValueError("scope names must be unique identifiers")
        names.add(name)
        if not inst or (inst != "." and any(p in ("", ".", "..") for p in inst.split("/"))):
            raise ValueError(f"invalid netlist_instance for {name}")
        expected = scope if inst == "." else scope + "." + inst.replace("/", ".")
        if item["vcd_scope"] != expected:
            raise ValueError(f"{name} scope must match the DUT and instance path {expected!r}")
    return Config(design.top, o["sim_top"], scope, testbench, sources, image_file, image, clock, period,
                  o.get("cycle_origin", "rising_edge"), modes, _positive(o.get("max_cycles", 1000), "max_cycles"),
                  _positive(o.get("timeout_s", 300), "timeout_s"), corner, corners[corner],
                  o.get("allow_partial", False), budget, minimum, o.get("keep_cycle_saif", False), tuple(scopes))
