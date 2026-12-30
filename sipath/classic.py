"""Conservative, data-only import of LibreLane Classic projects.

Translate the user file. A resolved snapshot is context, never a second
pile of design overrides. Analysis must not load plugins, run Tcl or
instantiate the tool runner.
"""
from __future__ import annotations

from decimal import Decimal
from fnmatch import fnmatchcase
import glob
import html
import json
import math
import os
from pathlib import Path
import re
import sys

import yaml

from . import classic_v3, params, schema
from .design import check_data_directory, rtl_directory_files
from .synth import clock_period_ps

ALIASES = {"FP_PDN_MULTILAYER": "PDN_MULTILAYER", "ROUTING_CORES": "DRT_THREADS",
           "DESIGN_IS_CORE": "PDN_MULTILAYER", "FP_PIN_ORDER_CFG": "IO_PIN_ORDER_CFG",
           "FP_PDN_CHECK_NODES": "ERROR_ON_PDN_VIOLATIONS", "QUIT_ON_PDN_VIOLATIONS": "ERROR_ON_PDN_VIOLATIONS"}
FILES = {"VERILOG_FILES": "rtl", "VERILOG_INCLUDE_DIRS": "rtl_includes", "EXTRA_LEFS": "extra_lefs",
         "EXTRA_LIBS": "extra_libs", "PNR_SDC_FILE": "sdc", "SIGNOFF_SDC_FILE": "signoff_sdc"}
PROFILE = json.loads((Path(__file__).parent / "pdks/imports/classic.json").read_text())
LAYERS = PROFILE["layers"]
MARGINS = {side.upper() + "_MARGIN_MULT": side for side in ("bottom", "top", "left", "right")}
STEPS = {"PL_TIMING_DRIVEN": ("place", "timing_driven"),
         "PL_ROUTABILITY_DRIVEN": ("place", "routability_driven"),
         "PL_TARGET_DENSITY_PCT": ("place", "density"),
         "DRT_THREADS": ("route_digital", "threads"), "DRT_OPT_ITERS": ("route_digital", "iters"),
         "RUN_ANTENNA_REPAIR": ("route_digital", "antenna_repair"),
         "RUN_DRT": ("route_digital", "detailed")}
POLICY = {"TIMING_VIOLATION_CORNERS": "setup", "SETUP_VIOLATION_CORNERS": "setup",
          "HOLD_VIOLATION_CORNERS": "hold", "MAX_SLEW_VIOLATION_CORNERS": "slew",
          "MAX_CAP_VIOLATION_CORNERS": "cap"}
NESTED = {"FP_FLIP_SITES": ("row_rules", "flip_sites"), "EXTRA_SITES": ("row_rules", "additional_sites"),
          "FP_MACRO_HORIZONTAL_HALO": ("row_rules", "halo_x"), "FP_MACRO_VERTICAL_HALO": ("row_rules", "halo_y"),
          "FP_PRUNE_THRESHOLD": ("row_rules", "min_width"), "FP_OBSTRUCTIONS": ("row_rules", "obstructions"),
          "GRT_MACRO_EXTENSION": ("global_routing", "macro_extension"),
          "GRT_ALLOW_CONGESTION": ("global_routing", "allow_congestion"),
          "GRT_OVERFLOW_ITERS": ("global_routing", "congestion_iterations"),
          "IO_PIN_MIN_DISTANCE": ("pin_placement", "min_distance"),
          "IO_PIN_MIN_DISTANCE_IN_TRACKS": ("pin_placement", "in_tracks"),
          "IO_PIN_CORNER_AVOIDANCE": ("pin_placement", "corner_avoidance"),
          "IO_EXCLUDE_PIN_REGION": ("pin_placement", "exclude"),
          "PDN_SKIPTRIM": ("pdn", "skip_trim"), "PDN_CORE_RING_ALLOW_OUT_OF_DIE": ("pdn", "allow_out_of_die")}
PIN_PAIRS = {"LENGTH": "length", "EXTENSION": "extension", "THICKNESS_MULT": "thickness"}
BOUNDS = {"RT_MIN_LAYER": "min_route_layer", "RT_MAX_LAYER": "max_route_layer",
          "RT_CLOCK_MIN_LAYER": "clock_min_layer", "RT_CLOCK_MAX_LAYER": "clock_max_layer"}


MAX_JSON_DEPTH = 32  # includes the root object and applies to snapshots too

# Classic 3.0.16 JSON types for the controls this importer consumes. Do not
# reinterpret arbitrary strings (net names, paths, HDL parameters) as numbers.
DECIMALS = {*MARGINS, "CLOCK_PERIOD", "FP_ASPECT_RATIO", "FP_CORE_UTIL", "FP_PRUNE_THRESHOLD",
            "FP_MACRO_HORIZONTAL_HALO", "FP_MACRO_VERTICAL_HALO", "PL_TARGET_DENSITY_PCT",
            "IO_PIN_CORNER_AVOIDANCE", "IO_PIN_MIN_DISTANCE", "PDN_RAIL_WIDTH",
            *(f"IO_PIN_{axis}_{field}" for axis in "HV" for field in PIN_PAIRS),
            *(f"PDN_{axis}{field}" for axis in "HV" for field in ("WIDTH", "OFFSET", "PITCH", "SPACING"))}
INTEGERS = {"OPENROAD_THREADS", "DRT_THREADS", "DRT_OPT_ITERS", "GRT_MACRO_EXTENSION", "GRT_OVERFLOW_ITERS", "GPL_CELL_PADDING"}
BOOLEANS = {"PL_TIMING_DRIVEN", "PL_ROUTABILITY_DRIVEN", "RUN_ANTENNA_REPAIR", "RUN_DRT",
            "RUN_FILL_INSERTION", "ERROR_ON_PDN_VIOLATIONS", "FP_TEMPLATE_COPY_POWER_PINS",
            "GRT_ALLOW_CONGESTION", "IO_PIN_MIN_DISTANCE_IN_TRACKS", "PDN_MULTILAYER", "PDN_ENABLE_PINS",
            "PDN_CORE_RING", "PDN_CORE_RING_CONNECT_TO_PADS", "PDN_CORE_RING_ALLOW_OUT_OF_DIE", "PDN_SKIPTRIM"}
LISTS = {*POLICY, "VERILOG_FILES", "VERILOG_INCLUDE_DIRS", "EXTRA_LEFS", "EXTRA_LIBS",
         "VERILOG_DEFINES", "SYNTH_PARAMETERS", "VDD_NETS", "GND_NETS", "CTS_CORNERS", "RSZ_CORNERS",
         "FP_FLIP_SITES", "EXTRA_SITES", "IO_EXCLUDE_PIN_REGION"}


def classic_list(value, permissive):
    if isinstance(value, list):
        return value
    if permissive and isinstance(value, str):
        # Match the Classic loader's delimiter precedence, including a trailing delimiter.
        parts = value.split("," if "," in value else ";" if ";" in value else None)
        return parts[:-1] if parts and parts[-1] == "" else parts
    raise ValueError("expected a JSON array")


def classic_number(value, permissive, *, integer=False):
    if isinstance(value, bool):  # Classic accepts booleans for Decimal and int even in v2.
        return int(value)
    if permissive and isinstance(value, str):
        value = int(value) if integer else float(value)
    if (type(value) not in (int, float) or not math.isfinite(value)
            or (integer and int(value) != value)):
        raise ValueError("expected an integer" if integer else "expected a finite number")
    return int(value) if integer else value


def classic_value(key, value, permissive):
    if value is None:
        return None
    if key in DECIMALS or key in INTEGERS:
        return classic_number(value, permissive, integer=key in INTEGERS)
    if key in BOOLEANS:
        if type(value) is bool:
            return value
        if permissive:
            if value in (1, "1", "true", "True"):
                return True
            if value in (0, "0", "false", "False"):
                return False
        raise ValueError("expected a boolean")
    if key in LISTS:
        # Classic expands dir:: to a list before type checking. Keep the path
        # intact until Importer.paths can expand it relative to the source.
        if key in FILES and isinstance(value, str) and value.startswith("dir::"):
            return [value]
        return classic_list(value, permissive)
    if key in ("DIE_AREA", "CORE_AREA"):
        return [classic_number(v, permissive) for v in classic_list(value, permissive)]
    if key in ("FP_OBSTRUCTIONS", "PDN_OBSTRUCTIONS", "ROUTING_OBSTRUCTIONS"):
        rows = []
        start = 0 if key == "FP_OBSTRUCTIONS" else 1
        for row in classic_list(value, permissive):
            parts = classic_list(row, permissive)
            rows.append(parts[:start] + [classic_number(v, permissive) for v in parts[start:]])
        return rows
    return value


def check_depth(text):
    """Bound nesting before decoding or indenting a report. JSON syntax belongs to json.loads."""
    depth = 0
    quoted = escaped = False
    for ch in text:
        if quoted:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
        elif ch == '"':
            quoted = True
        elif ch in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError(f"JSON nesting exceeds {MAX_JSON_DEPTH} levels")
        elif ch in "]}":
            depth -= 1


def read(path, parse_float=float):
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError(f"duplicate JSON key {k}")
            obj[k] = v
        return obj
    try:
        text = Path(path).read_text(encoding="utf-8")
        if Path(path).suffix.lower() in (".yaml", ".yml"):
            obj = classic_v3.load_yaml(text, MAX_JSON_DEPTH, parse_float)
        else:
            check_depth(text)
            obj = json.loads(text, object_pairs_hook=unique, parse_float=parse_float)
        json.dumps(obj, allow_nan=False, default=str)
    except RecursionError as exc:
        raise ValueError(f"{path}: JSON nesting is too deep") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: invalid YAML, {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: only JSON is supported for this extension, {exc}") from exc
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if not isinstance(obj, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return obj


def number(x, lo=0, *, zero=False):
    if type(x) not in (int, float) or not math.isfinite(x) or x < lo or (not zero and x == lo):
        raise ValueError(f"expected a finite {'nonnegative' if zero else 'positive'} number")
    return x


def strings(value):
    values = value if isinstance(value, list) else [value]
    if not values or not all(isinstance(x, str) and x for x in values):
        raise ValueError("expected a non-empty string or list of strings")
    return values


def rectangle(value):
    values = [float(x) for x in value.split()] if isinstance(value, str) else value
    if not isinstance(values, list) or len(values) != 4:
        raise ValueError("expected [x0, y0, x1, y1] in microns")
    x, y, x1, y1 = (number(v, zero=True) for v in values)
    if x >= x1 or y >= y1:
        raise ValueError("inverted or empty box")
    return values


def reject_expressions(value, *, comment=False):
    # Classic preprocesses string values before discarding comment keys.
    # Mentions in prose are harmless. Keep the stricter check for settings.
    match = re.match if comment else re.search
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and match(r"(?:refg?|expr|pdk_dir)::", item):
            raise ValueError("resolve ref::, refg::, expr:: and pdk_dir:: before importing")
        if isinstance(item, dict):
            if not comment:
                pending.extend(item)
            pending.extend(item.values())
        if isinstance(item, list):
            pending.extend(item)


def order_groups(path):
    """Accept only literal names and escaped numeric bus subscripts. Never run user regexps."""
    sides = {"#N": "top", "#E": "right", "#S": "bottom", "#W": "left"}
    groups, seen, edge = {}, set(), None
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        if line in sides:
            edge = sides[line]
            if edge in groups:
                raise ValueError(f"repeated pin-order side {line}")
            groups[edge] = []
            continue
        if not edge or not re.fullmatch(r"[A-Za-z_]\w*(?:\\\[\d+\\\])?", line):
            raise ValueError(f"review pin-order syntax {line!r}, only literal names and escaped bus bits supported")
        name = line.replace("\\", "")
        if name in seen:
            raise ValueError(f"duplicate IO pin {name}")
        seen.add(name)
        groups[edge].append(name)
    if not seen:
        raise ValueError("empty pin-order file")
    return [dict(region=edge + ":*", pins=pins) for edge, pins in groups.items() if pins]


class Importer:
    def __init__(self, source, output=None, resolved=None, pdk=None):
        self.base = Path(source).absolute().parent
        self.dest = Path(output).absolute().parent if output else self.base
        self.raw = read(source)
        meta = self.raw.get("meta", {})
        version = meta.get("version", 1) if isinstance(meta, dict) else None
        self.v3 = type(version) is int and version == 3
        # Classic substitutes a number as its source text (1.10, not 1.1)
        self.exact = read(source, Decimal) if self.v3 else {}
        self.expansion_budget = [4 * 1024 * 1024]
        self.permissive = type(version) is int and version < 2
        self.values = {}
        self.resolved = read(resolved) if resolved else {}
        self.keys = {}
        self.rows = {}
        self.errors = []
        self.notes = []
        self.defaults = []
        self.data = {"mode": "macro", "pdk": pdk or self.raw.get("PDK") or self.resolved.get("PDK") or PROFILE["pdk"]}
        self.notes.append("Embedded block on the selected profile. Review the target PDK, boundary drive/load, "
                          "placement density, clock layers, grid fitting, optimization corners and signoff checks.")
        modern_threads = self.v3 or "OPENROAD_THREADS" in self.resolved or "OPENROAD_THREADS" in self.raw
        if modern_threads or "SYNTH_ARITH_TREE" in self.resolved:
            self.notes.append("Check synthesis defaults independently of the schema version. Classic 3.1 defaults "
                              "to DELAY 4, arithmetic trees and Booth mapping. SiPath keeps its own recipe.")
        for name, value in self.raw.items():
            key = ALIASES.get(name, name)
            if name in ("ROUTING_CORES", "DRT_THREADS") and modern_threads:
                key = "OPENROAD_THREADS"
            self.rows[name] = dict(key=name, canonical=key, value=value)
            if key in self.keys:
                self.errors.append(f"{name} conflicts with {self.keys[key]}")
            self.keys[key] = name

    def get(self, key, default=None):
        return self.values.get(key, default)

    def paths(self, val, *, directory=False, single=False):
        names = strings(val)
        paths = []
        for name in names:
            name = name.removeprefix("dir::")
            if any(x in name for x in ("::", "$", "\n", "\x00")):
                raise ValueError("resolve source expressions before import")
            path = self.base / name
            found = [path] if path.exists() else [Path(p) for p in sorted(glob.glob(name, root_dir=self.base))]
            found = [self.base / p for p in found]
            if not found or any(not (p.is_dir() if directory else p.is_file()) for p in found):
                raise ValueError(f"input missing or wrong type: {name}")
            paths.extend(os.path.relpath(p, self.dest) for p in found)
        if single and len(paths) != 1:
            raise ValueError("expected exactly one input file")
        return paths[0] if single else paths

    def path_define(self, raw, literal):
        """Recognize a whole project path. Never rebase ordinary define text."""
        token = "{DESIGN_DIR}"
        if token not in raw:
            if "{" in raw and str(self.base) + "/" in literal:
                raise ValueError("use a direct {DESIGN_DIR}/path reference for a project define")
            return literal
        value = raw.partition("=")[2]
        quoted = value.startswith('"') and value.endswith('"')
        if quoted:
            value, literal = value[1:-1], literal[1:-1]
        if raw.count(token) != 1 or not value.startswith(token + "/"):
            raise ValueError("expected a complete {DESIGN_DIR}/path define, optionally double quoted")
        root = str(self.base) + "/"
        tail = literal.removeprefix(root)
        if (not literal.startswith(root) or not tail or tail.startswith("/") or
                any(c in tail for c in ('"', "'", "$", "*", "?", "\\", "\n", "\r", "\x00"))):
            raise ValueError("review ambiguous project path define")
        path = self.base / tail
        relative = os.path.relpath(path, self.dest)
        if path.is_dir():
            if ".." in Path(tail).parts or not path.resolve().is_relative_to(self.base.resolve()):
                raise ValueError(f"expected a data directory inside the project: {tail}")
            check_data_directory(path, self.base, self.dest)
            rtl_directory_files(path)  # what the first run would refuse: a symlink or a special file
            return {"directory": relative + ("/" if tail.endswith("/") else ""), "quoted": quoted}
        if not path.is_file() or tail.endswith("/"):
            raise ValueError(f"expected an existing file or data directory for define: {tail}")
        return {"file": relative, "quoted": quoted}

    def macros(self, definitions):
        if not isinstance(definitions, dict):
            raise ValueError("expected a master-to-views object")
        orient = dict(N="R0", S="R180", E="R270", W="R90", FN="MY", FS="MX", FE="MYR90", FW="MXR90")
        result, seen = [], set()
        for master, spec in definitions.items():
            if not isinstance(spec, dict) or set(spec) - {"instances", "lef", "lib", "gds", "cdl"}:
                raise ValueError(f"{master}: review extra macro views")
            views = {}
            for k in ("lef", "gds", "cdl", "lib"):
                if spec.get(k):
                    views[k] = self.paths(spec[k], single=True)
            instances = spec.get("instances")
            if not isinstance(instances, dict) or not instances or "lef" not in views:
                raise ValueError(f"{master}: provide instances and one LEF")
            for inst, pos in classic_v3.placements(instances, self.expansion_budget):
                if not inst or inst in seen or not isinstance(pos, dict) or set(pos) - {"location", "orientation"}:
                    raise ValueError(f"{master}: invalid or duplicate instance {inst}")
                seen.add(inst)
                entry = dict(views, inst=inst)
                direction = "N" if pos.get("orientation") is None else pos["orientation"]
                if direction not in orient:
                    raise ValueError(f"{inst}: unsupported orientation")
                entry["orient"] = orient[direction]
                if pos.get("location") is not None:
                    xy = classic_list(pos["location"], self.permissive)
                    if len(xy) != 2:
                        raise ValueError(f"{inst}: invalid location")
                    entry["location"] = [number(classic_number(v, self.permissive), zero=True) for v in xy]
                result.append(entry)
        self.notes.append("Check macro origins, transformed bounding boxes, supply pins and per-corner timing views.")
        return result

    def translate(self, key, value):
        d = self.data
        if key == "meta":
            if isinstance(value, dict) and type(value.get("version", 1)) is not int:
                raise ValueError("meta.version must be an integer")
            if isinstance(value, dict) and value.get("version", 1) not in (1, 2, 3):
                raise ValueError("unsupported meta.version")
            if (not isinstance(value, dict) or value.get("flow") not in (None, "Classic")
                    or value.get("substituting_steps") or value.get("step")
                    or set(value) - {"flow", "version", "librelane_version", "substituting_steps", "step"}):
                raise ValueError("review source flow, substitutions and metadata")
            return "Classic metadata"
        if value is None:
            raise ValueError("explicit null needs an effective value or confirmed omission")
        if key == "DESIGN_NAME":
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
                raise ValueError("expected a simple top module name")
            d["name"] = d["top"] = value
            return "name, top"
        if key in ("PDK", "STD_CELL_LIBRARY"):
            if value != {"PDK": PROFILE["pdk"], "STD_CELL_LIBRARY": PROFILE["scl"]}[key]:
                raise ValueError("incompatible PDK or cell library for the selected profile")
            return "pdk"
        if key in FILES:
            field = FILES[key]
            d[field] = self.paths(value, directory=field == "rtl_includes", single=field.endswith("sdc"))
            return field
        if key in ("VERILOG_DEFINES", "SYNTH_PARAMETERS"):
            field = "rtl_defines" if key == "VERILOG_DEFINES" else "rtl_parameters"
            pairs = {}
            for index, item in enumerate(strings(value)):
                name, _, literal = item.partition("=")
                if name in pairs or not re.fullmatch(r"[a-zA-Z_]\w*", name):
                    raise ValueError("duplicate or invalid identifier")
                if field == "rtl_parameters" and not re.fullmatch(r"(?:\d+'[bdhoBDHO][a-fA-F0-9_]+|[+-]?\d+)", literal):
                    raise ValueError("non-numeric parameter")
                if key == "VERILOG_DEFINES" and self.v3:
                    literal = self.path_define(self.raw[self.keys[key]][index], literal)
                pairs[name] = literal
            d[field] = pairs
            return field
        if key in ("CLOCK_PORT", "CLOCK_NET"):
            field = "clock_ports" if key == "CLOCK_PORT" else "clock_nets"
            d[field] = strings(value)
            return field
        if key == "CLOCK_PERIOD":
            number(value)
            return "implementation SDC clock, ns"
        if key == "GPL_CELL_PADDING":
            raise ValueError("padding affects the density estimate only. Review cell padding before export")
        if key in ("VDD_NETS", "GND_NETS"):
            nets = strings(value)
            if len(nets) != 1 or not re.fullmatch(r"[a-zA-Z_]\w*", nets[0]):
                raise ValueError("review multiple or complex supply nets")
            role = "VDD" if key == "VDD_NETS" else "VSS"
            d.setdefault("supply_names", {})[role] = nets[0]
            return "supply_names." + role
        if key == "MACROS":
            d["macros"] = self.macros(value)
            return "macros"
        if key in ("DIE_AREA", "CORE_AREA"):
            if self.get("FP_SIZING", "relative") != "absolute":
                raise ValueError(f"LibreLane ignores {key} with relative sizing (the default). "
                                 "Remove the ignored value or explicitly choose FP_SIZING absolute.")
            field = "die" if key == "DIE_AREA" else "core_area"
            d[field] = rectangle(value)
            return field
        if key == "FP_SIZING":
            if value not in ("absolute", "relative"):
                raise ValueError("unknown sizing mode")
            return "die" if value == "absolute" else "core_utilization"
        if key in ("FP_ASPECT_RATIO", "FP_CORE_UTIL"):
            if key == "FP_CORE_UTIL":
                if number(value) >= 100:
                    raise ValueError("expected a percentage below 100")
                d["core_utilization"] = value / 100
                return "core_utilization"
            d["aspect_ratio"] = number(value)
            return "aspect_ratio"
        if key in MARGINS:
            pitch = PROFILE["row_height" if MARGINS[key] in ("top", "bottom") else "site_width"]
            d.setdefault("core_margins", {})[MARGINS[key]] = round(pitch * number(value, zero=True), 8)
            return "core_margins." + MARGINS[key]
        if key in BOUNDS:
            if value not in LAYERS:
                raise ValueError("unknown routing layer")
            d[BOUNDS[key]] = value
            return BOUNDS[key]
        if key == "RUN_ANTENNA_REPAIR" and value is not True:
            raise ValueError("Classic retains detailed-route diode repair. Review repair stage scope.")
        if key == "ERROR_ON_PDN_VIOLATIONS":
            if value is not True:
                raise ValueError("a disconnected grid cannot be waived on import")
            return "step_defaults.extract.require_grid_connected"
        if key == "PDN_CORE_RING" and value and self.get("PDN_MULTILAYER") is False:
            raise ValueError("a core ring requires PDN_MULTILAYER")
        if key == "FP_DEF_TEMPLATE":
            path = self.dest / self.paths(value, single=True)
            text = path.read_text()
            missing = [token for token in ("DIEAREA", "PINS") if not re.search(rf"(?im)^\s*{token}\s+", text)]
            if missing:
                raise ValueError("incomplete template, missing " + ", ".join(missing))
            raise ValueError("manual migration required: Classic copies pins only. SiPath floorplan_def "
                             "would replace the die, core and rows. Verify pin geometry independently.")
        if key in ("FP_TEMPLATE_COPY_POWER_PINS", "FP_TEMPLATE_MATCH_MODE"):
            if "FP_DEF_TEMPLATE" not in self.keys:
                raise ValueError("template controls require FP_DEF_TEMPLATE")
            if key == "FP_TEMPLATE_MATCH_MODE" and value == "permissive":
                raise ValueError("Classic tolerates name differences only. Keep geometry checks required.")
            raise ValueError("review with FP_DEF_TEMPLATE during manual pin migration")
        if key == "ERRORS_ON_UNMATCHED_IO":
            if "IO_PIN_ORDER_CFG" not in self.keys:
                raise ValueError("requires a pin-order file")
            return "pin_placement.strict, pin_placement.require_all_ports"
        if key == "IO_PIN_ORDER_CFG":
            policy = self.get("ERRORS_ON_UNMATCHED_IO", "unmatched_design")
            if policy not in ("both", "none", "unmatched_cfg", "unmatched_design"):
                raise ValueError("invalid unmatched IO policy")
            cfg = d.setdefault("pin_placement", {})
            cfg["groups"] = order_groups(self.dest / self.paths(value, single=True))
            cfg["strict"] = policy in ("both", "unmatched_cfg")
            cfg["require_all_ports"] = policy in ("both", "unmatched_design")
            detail = "pin_placement.groups preserves side and order. Spacing differs because SiPath groups pins together."
            self.notes.append(detail)
            return detail
        if key in ("RUN_FILL_INSERTION", "RUN_DRT") and value is not True:
            raise ValueError("disabling fillers or detailed routing requires a reviewed custom flow")
        if key == "RUN_FILL_INSERTION":
            return "route_repair default filler insertion"
        if key in ("RSZ_CORNERS", "CTS_CORNERS") or key in POLICY:
            if key in POLICY:
                patterns = strings(value) if value != [""] else []
                matches = []
                for pat in patterns:
                    names = [name for ll, name in PROFILE["corners"].items() if fnmatchcase(ll, pat)]
                    if not names:
                        raise ValueError(f"unrecognized Classic timing pattern {pat!r}")
                    matches.extend(names)
                target = "step_defaults.signoff.timing_policy." + POLICY[key]
                if key == "TIMING_VIOLATION_CORNERS" and "SETUP_VIOLATION_CORNERS" in self.keys:
                    return target + " (overridden by explicit setup policy)"
                cfg = d.setdefault("step_defaults", {}).setdefault("signoff", {})
                cfg.setdefault("timing_policy", {})[POLICY[key]] = list(dict.fromkeys(matches))
                self.notes.append("The timing policy is advisory. Strict signoff still checks all views.")
                return target
            names = strings(value)
            if len(names) != len(set(names)) or set(names) - set(PROFILE["corners"]):
                raise ValueError("expected unique, fully qualified Classic corner names")
            stages = ["cts"] if key == "CTS_CORNERS" else ["place", "route_digital", "route_repair"]
            for stage in stages:
                cfg = d.setdefault("step_defaults", {}).setdefault(stage, {})
                cfg["analysis_corners"] = [PROFILE["corners"][k] for k in names]
            return "analysis_corners for " + ", ".join(stages)
        if key in NESTED:
            field, arg = NESTED[key]
            if key == "FP_OBSTRUCTIONS":
                value = [rectangle(r) for r in value]
            if key == "IO_PIN_MIN_DISTANCE" and self.get("IO_PIN_MIN_DISTANCE_IN_TRACKS"):
                if int(number(value)) != value:
                    raise ValueError("track counts must be integers")
                value = int(value)
            if key in ("FP_PRUNE_THRESHOLD", "FP_MACRO_HORIZONTAL_HALO", "FP_MACRO_VERTICAL_HALO"):
                number(value, zero=True)
            if key in ("GRT_OVERFLOW_ITERS", "GRT_MACRO_EXTENSION"):
                if type(value) is not int or value < int(key == "GRT_OVERFLOW_ITERS"):
                    raise ValueError("invalid routing count")
            d.setdefault(field, {})[arg] = value
            return field + "." + arg
        if key in ("PDN_OBSTRUCTIONS", "ROUTING_OBSTRUCTIONS"):
            boxes = []
            for item in value:
                if not isinstance(item, list) or len(item) != 5 or item[0] not in LAYERS:
                    raise ValueError("expected [layer, lx, ly, ux, uy]")
                boxes.append(dict(layer=item[0], box=rectangle(item[1:])))
            if key == "PDN_OBSTRUCTIONS":
                d.setdefault("pdn", {})["obstructions"] = boxes
                return "pdn.obstructions"
            d["routing_obstructions"] = boxes
            return "routing_obstructions"
        if key == "IO_PIN_PLACEMENT_MODE":
            d.setdefault("pin_placement", {})["annealing"] = value == "annealing"
            return "pin_placement.annealing"
        match = re.fullmatch("IO_PIN_[HV]_(LENGTH|EXTENSION|THICKNESS_MULT|LAYER)", key)
        if match:
            attr = match[1]
            if attr == "LAYER":
                if value != PROFILE["pin_layers"][int(key.startswith("IO_PIN_V"))]:
                    raise ValueError("pin layer differs from the target PDK")
                return "PDK pin layer"
            both = [self.get(f"IO_PIN_{axis}_{attr}") for axis in "HV"]
            if None in both:
                raise ValueError("specify both horizontal and vertical values")
            # LibreLane 3.0.16 CustomIOPlacement passes V as --hor-width-mult.
            if attr == "THICKNESS_MULT" and "IO_PIN_ORDER_CFG" in self.keys:
                both.reverse()
                if both[0] != both[1] and key == "IO_PIN_H_THICKNESS_MULT":
                    self.notes.append("Custom pin order uses V thickness on east/west pins and H on north/south pins.")
            d.setdefault("pin_placement", {})[PIN_PAIRS[attr]] = both
            return "pin_placement." + PIN_PAIRS[attr]
        if key == "PDN_ENABLE_PINS":
            if type(value) is not bool or "PDN_MULTILAYER" not in self.keys:
                raise ValueError("provide PDN_MULTILAYER and a boolean pin selection")
            return "pdn.pin_layers"
        if key == "OPENROAD_THREADS":
            # Use built-ins only. Import must work before plugin discovery.
            params.check("route_digital", {"threads": value})
            for step, declared in params.BUILTIN.items():
                if any(p.name == "threads" for p in declared):
                    d.setdefault("step_defaults", {}).setdefault(step, {})["threads"] = value
            self.notes.append("OpenROAD steps receive explicit per-attempt threads. Signoff shares this budget "
                              "with KLayout. Check the run and parallelism budgets before launching.")
            return "step_defaults (all built-in OpenROAD steps).threads"
        if key in STEPS:
            step, arg = STEPS[key]
            if arg == "density":
                value = number(value) / 100
            if arg == "threads":
                self.notes.append("The thread budget covers the entire digital route step.")
            params.check(step, {arg: value})
            d.setdefault("step_defaults", {}).setdefault(step, {})[arg] = value
            return f"step_defaults.{step}.{arg}"
        if key == "PDN_MULTILAYER":
            if type(value) is not bool:
                raise ValueError("expected a boolean")
            self.notes.append("Grid topology is independent of is_core. Check stripe dimensions, fitting and pin layers.")
            return "pdn.connects, pdn.straps"
        if key in ("PDN_RAIL_LAYER", "PDN_RAIL_WIDTH", "PDN_CORE_RING", "PDN_CORE_RING_CONNECT_TO_PADS"):
            field = {"PDN_CORE_RING": "rings", "PDN_CORE_RING_CONNECT_TO_PADS": "ring_connect_to_pads"}.get(
                key, key[4:].lower())
            d.setdefault("pdn", {})[field] = value
            return "pdn." + field
        if re.fullmatch("PDN_[VH](WIDTH|PITCH|OFFSET|SPACING)", key) or key in (
                "PDN_VERTICAL_LAYER", "PDN_HORIZONTAL_LAYER"):
            if "PDN_MULTILAYER" not in self.keys:
                raise ValueError("provide PDN_MULTILAYER for explicit stripes")
            return "pdn.straps"
        raise ValueError("no verified mapping, review this setting")

    def grid(self):
        self.data.setdefault("step_defaults", {}).setdefault("extract", {})["require_grid_connected"] = True
        if "PDN_MULTILAYER" not in self.keys and not self.get("PDN_CORE_RING"):
            return
        layers = [("V", "VERTICAL", *PROFILE["vertical"])]
        if self.get("PDN_MULTILAYER", True):
            layers.append(("H", "HORIZONTAL", *PROFILE["horizontal"]))
        elif any(k.startswith("PDN_H") for k in self.keys):
            raise ValueError("horizontal stripe settings conflict with a single-layer grid")
        pdn = self.data.setdefault("pdn", {})
        prev = pdn.get("rail_layer", PROFILE["rail_layer"])
        pdn["connects"], pdn["straps"] = [], []
        for axis, name, fallback, pitch, offset in layers:
            layer = self.get("PDN_" + name + "_LAYER", fallback)
            if layer not in LAYERS or prev not in LAYERS or LAYERS.index(prev) >= LAYERS.index(layer):
                raise ValueError("expected ascending PDN layers")
            stripe = {"layer": layer}
            for attr, default in (("width", PROFILE["width"]), ("pitch", pitch), ("offset", offset), ("spacing", PROFILE["spacing"])):
                key = "PDN_" + axis + attr.upper()
                stripe[attr] = number(self.get(key, default), zero=attr == "offset")
            if stripe["pitch"] <= 2 * stripe["width"] + stripe["spacing"]:
                raise ValueError(f"{layer}: pitch cannot accommodate stripe pair and spacing")
            pdn["connects"].append([prev, layer])
            pdn["straps"].append(stripe)
            prev = layer
        pdn["starts_with"] = "POWER"
        pdn["pin_layers"] = [s["layer"] for s in pdn["straps"]] if self.get("PDN_ENABLE_PINS", True) else []
        self.notes.append("The translated grid must pass the extraction connectivity check on every supply net.")
        self.notes.append("Profile defaults supplied for omitted stripe dimensions. Verify the realized grid in DEF.")

    def apply_defaults(self):
        d = self.data
        def record(key, source, target, changed=False):
            if key not in self.keys:
                self.defaults.append(dict(key=key, value=source, status="different default" if changed else "defaulted",
                                          detail=target))

        record("FP_SIZING", "relative", "relative sizing")
        absolute = self.get("FP_SIZING") == "absolute"
        if not absolute:
            record("FP_CORE_UTIL", 50, "core_utilization = 0.5")
        if "core_area" not in d:
            for key, side in MARGINS.items():
                if key not in self.keys:
                    mult = 4 if side in ("top", "bottom") else 12
                    self.translate(key, mult)
                    record(key, mult, f"core_margins.{side} = {d['core_margins'][side]} um")
        if "PL_TARGET_DENSITY_PCT" not in self.keys:
            target = "SiPath place.density defaults to 0.55. Verify after placement."
            if absolute:
                record("PL_TARGET_DENSITY_PCT", "measured utilization + 10 percentage points",
                       "Classic uses measured utilization, plus 5 points per padding site, capped at 100%. "
                       + target, True)
            elif self._can_estimate_density():
                padding = self.get("GPL_CELL_PADDING", 0)
                record("PL_TARGET_DENSITY_PCT", min(100, self.get("FP_CORE_UTIL", 50) + 5 * padding + 10),
                       "Classic estimate in percent, measured utilization can change it. " + target, True)
        record("RT_MAX_LAYER", LAYERS[-1], f"Embedded target limits signals to {PROFILE['signal_bounds'][1]}.", True)
        if "PL_TIMING_DRIVEN" not in self.keys:
            self.translate("PL_TIMING_DRIVEN", False)
            record("PL_TIMING_DRIVEN", False, "step_defaults.place.timing_driven = false")
        record("ERROR_ON_PDN_VIOLATIONS", True, "step_defaults.extract.require_grid_connected = true")
        record("PDN_MULTILAYER", True, "Embedded target uses the single-layer PDK grid. Verify topology.", True)
        for key in ("RSZ_CORNERS", "CTS_CORNERS"):
            record(key, list(PROFILE["corners"]), "Target optimization subset " +
                   ", ".join(PROFILE["optimize_corners"]) + ". Signoff retains all views.", True)

    def _can_estimate_density(self):
        util = self.keys.get("FP_CORE_UTIL")
        if util and self.rows[util]["status"] == "review":
            return False
        # Valid padding informs the estimate even though exporting it requires review.
        return "GPL_CELL_PADDING" not in self.keys or "GPL_CELL_PADDING" in self.values

    def check(self):
        d = self.data
        if d["pdk"] != PROFILE["pdk"] or self.resolved.get("STD_CELL_LIBRARY", PROFILE["scl"]) != PROFILE["scl"]:
            self.errors.append("unsupported PDK or standard-cell library")
        if self.resolved:
            if ("OPENROAD_THREADS" in self.keys and "OPENROAD_THREADS" in self.resolved
                    and self.get("OPENROAD_THREADS") != self.resolved["OPENROAD_THREADS"]):
                self.errors.append("resolved snapshot disagrees with the project on OPENROAD_THREADS")
            for k in ("DESIGN_NAME", "PDK", "CLOCK_PERIOD", "FP_CORE_UTIL", "CLOCK_PORT"):
                expected = d["pdk"] if k == "PDK" else self.get(k)
                if expected is not None and k in self.resolved and self.resolved[k] != expected:
                    self.errors.append(f"resolved snapshot disagrees with the project on {k}")
        if self.get("FP_SIZING", "relative") == "absolute":
            if "die" not in d:
                self.errors.append("absolute sizing requires DIE_AREA")
        else:
            d.setdefault("core_utilization", 0.5)
        if "die" in d:
            x0, y0, x1, y1 = d["die"]
            for macro in d.get("macros", []):
                if "location" in macro:
                    x, y = macro["location"]
                    if not (x0 <= x < x1 and y0 <= y < y1):
                        self.errors.append(f"{macro['inst']}: macro location is outside the explicit die")
                        break
        self.apply_defaults()
        margins = d.get("core_margins")
        if margins and len(margins) == 4 and len(set(margins.values())) == 1:
            d["core_margin"] = next(iter(d.pop("core_margins").values()))
        supplies = d.get("supply_names", {})
        if supplies.get("VDD", "VDD") == supplies.get("VSS", "VSS"):
            self.errors.append("power and ground must be distinct")
        self.grid()
        low, high = d.get("min_route_layer", PROFILE["signal_bounds"][0]), d.get("max_route_layer", PROFILE["signal_bounds"][1])
        if LAYERS.index(low) > LAYERS.index(high):
            self.errors.append("reversed signal routing range")
        d.setdefault("clock_min_layer", low)
        d.setdefault("clock_max_layer", high)
        if LAYERS.index(d.get("clock_min_layer", low)) > LAYERS.index(d.get("clock_max_layer", high)):
            self.errors.append("reversed clock routing range")
        if any(LAYERS.index(layer) > LAYERS.index(PROFILE["signal_bounds"][1])
               for layer in [high, d.get("clock_max_layer", high)] + [s["layer"] for s in d.get("pdn", {}).get("straps", [])]):
            self.errors.append("the top metal requires a reviewed core or chip profile")
        if "PNR_SDC_FILE" not in self.keys:
            self.errors.append("supply PNR_SDC_FILE with resolved constraints, the base SDC is environment-dependent")
        if "sdc" in d:
            from .sdc import clock_ports
            for role in ("sdc", "signoff_sdc"):
                if role not in d:
                    continue
                path = self.dest / d[role]
                actual = clock_ports(path)
                if not actual or set(actual) != set(d.setdefault("clock_ports", actual)):
                    self.errors.append(f"{role}: cannot reconcile create_clock ports with CLOCK_PORT")
                if "::env(" in path.read_text():
                    self.errors.append(f"{role}: materialize environment-dependent constraints")
                if role == "sdc" and self.get("CLOCK_PERIOD") is not None:
                    for port in actual:
                        ps = clock_period_ps(path, port)
                        if ps is None or not math.isclose(ps, self.get("CLOCK_PERIOD") * 1000):
                            self.errors.append(f"CLOCK_PERIOD disagrees with or cannot be verified for {port}")
        schema.validate(d)
        params.check_defaults("import", d.get("step_defaults"))

    def comparison(self):
        """Compare declared settings only. The routed design is the source of physical evidence."""
        source, d = self.resolved, self.data
        steps, grid = d.get("step_defaults", {}), d.get("pdn", {})
        rows = []

        def add(item, keys, target):
            rows.append(dict(item=item, source={k: source[k] for k in keys if k in source}, target=target))

        add("Clock constraints (ns)", ["CLOCK_PORT", "CLOCK_PERIOD", "PNR_SDC_FILE", "SIGNOFF_SDC_FILE"],
            {key: d.get(key) for key in ("clock_ports", "sdc", "signoff_sdc")})
        for stage, key in (("place", "RSZ_CORNERS"), ("cts", "CTS_CORNERS"), ("route_digital", "RSZ_CORNERS")):
            add(stage + " optimization views", [key, "STA_CORNERS"],
                steps.get(stage, {}).get("analysis_corners", PROFILE["optimize_corners"]))
        add("Signoff (strict native verdict, optional advisory comparison)", list(POLICY),
            {"strict_views": list(PROFILE["corners"].values()), "comparison": steps.get("signoff", {}).get("timing_policy")})
        add("Core geometry (um, before row snapping)", [*MARGINS, "CORE_AREA"],
            d.get("core_margins", d.get("core_area", d.get("core_margin", 0))))
        add("Routing ranges", list(BOUNDS), {k: d.get(k, "PDK default") for k in BOUNDS.values()})
        add("Power grid (um, verify realized stripes and vias)", ["PDN_MULTILAYER", "PDN_VSPACING",
            "PDN_HSPACING", "PDN_ENABLE_PINS", "PDN_VWIDTH", "PDN_HWIDTH"], grid or "PDK default")
        add("Grid connectivity", ["ERROR_ON_PDN_VIOLATIONS", "FP_PDN_CHECK_NODES"], steps.get("extract", {}).get("require_grid_connected", False))
        add("Pin geometry (verify final LEF)", [k for k in source if k.startswith("IO_PIN_")],
            d.get("pin_placement", "PDK and tool defaults"))
        return rows

    def ignored(self, key):
        if "IO_PIN_ORDER_CFG" in self.keys and key in (
                "IO_PIN_PLACEMENT_MODE", "IO_PIN_MIN_DISTANCE", "IO_PIN_MIN_DISTANCE_IN_TRACKS",
                "IO_PIN_CORNER_AVOIDANCE", "IO_EXCLUDE_PIN_REGION"):
            return "Classic skips automatic IO placement with IO_PIN_ORDER_CFG"
        if self.get("FP_SIZING") == "absolute":
            if key in ("FP_ASPECT_RATIO", "FP_CORE_UTIL"):
                return "Classic ignores this value with absolute sizing"
            if key in MARGINS and "CORE_AREA" in self.keys:
                return "Classic ignores margins with explicit CORE_AREA"

    def validate_ignored(self, key, value):
        """The source loader checks types even for controls a later step ignores."""
        if key == "IO_PIN_PLACEMENT_MODE":
            return  # already checked during normalization
        if value is None and key.startswith("IO_"):
            return  # optional IO parameters
        if key == "IO_PIN_MIN_DISTANCE_IN_TRACKS":
            if type(value) is not bool:
                raise ValueError("expected a boolean")
        elif key == "IO_EXCLUDE_PIN_REGION":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValueError("expected a list of region strings")
        elif type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("expected a finite number")

    def run(self):
        # Normalize first so aliases, pairs and dependent defaults see the same
        # typed values regardless of source order. Reports keep the raw input.
        # Version 3 seeds these fields before reading the project's first
        # setting. Never substitute a conflicting override or host variable.
        symbols = {"DESIGN_DIR": str(self.base)}
        selected = self.data["pdk"]
        if (selected == PROFILE["pdk"] and self.raw.get("PDK", selected) == selected
                and self.resolved.get("PDK", selected) == selected):
            symbols["PDK"] = selected
        for name, row in self.rows.items():
            try:
                key = row["canonical"]
                value = row["value"]
                if self.v3 and key != "meta":
                    value = classic_v3.interpolate(value, symbols, self.expansion_budget)
                    if name not in ("DESIGN_DIR", "PDK"):
                        symbols[name] = self.exact[name] if type(value) is float else value
                comment = key.startswith(("//", "#"))
                reject_expressions(value, comment=comment)
                if comment:
                    row.update(status="ignored", detail="Classic comment key")
                    continue
                value = classic_value(key, value, self.permissive)
                if key == "GPL_CELL_PADDING":
                    number(value, zero=True)
                self.values[key] = value
            except (ValueError, TypeError, OverflowError) as exc:
                row.update(status="review", detail=str(exc))
                self.errors.append(f"{name}: {exc}")
        for name, row in self.rows.items():
            if "status" in row:
                continue
            try:
                key = row["canonical"]
                value = self.values[key]
                if key == "IO_PIN_PLACEMENT_MODE":
                    if value == "random_equidistant":
                        self.notes.append("Classic treats the deprecated random_equidistant mode as matching.")
                        value = "matching"
                    if value not in ("matching", "annealing"):
                        raise ValueError("unknown pin placement mode")
                ignored = self.ignored(key)
                if ignored:
                    self.validate_ignored(key, value)
                    row.update(status="ignored", detail=ignored)
                    continue
                target = self.translate(key, value)
                row.update(status="partial" if key == "IO_PIN_ORDER_CFG" else "proposed", detail=target)
            except (ValueError, OSError, TypeError, OverflowError) as exc:
                row.update(status="review", detail=str(exc))
                self.errors.append(f"{name}: {exc}")
        try:
            self.check()
        except (ValueError, OSError, TypeError, OverflowError, KeyError) as exc:
            self.errors.append(str(exc))
        if not self.errors:
            for row in self.rows.values():
                if row["status"] == "proposed":
                    row["status"] = "mapped"
        for key, value in self.resolved.items():
            if key in self.keys:
                self.rows[self.keys[key]]["resolved"] = value
            else:
                self.rows[key] = dict(key=key, value=value, status="context",
                                      detail="Resolved snapshot only, no design override")
        return {"source": "LibreLane Classic", "settings": list(self.rows.values()),
                "design": self.data, "errors": self.errors, "notes": self.notes, "defaults": self.defaults,
                "comparison": self.comparison()}


def report_html(result):
    def escape(val):
        return html.escape(str(val))
    table = "".join("<tr>" + "".join(f"<td>{escape(v)}</td>" for v in
                    (row["key"], json.dumps(row["value"]), row["status"], row["detail"])) + "</tr>"
                    for row in result["settings"] + result["defaults"])
    return ("<!doctype html><meta charset=utf-8><title>Classic migration</title>"
            "<style>body{font:15px system-ui;margin:3%}table{border-collapse:collapse;width:100%}"
            "td,th{border:1px solid #ccd5db;padding:8px;overflow-wrap:anywhere}th{background:#daeef4}</style>"
            "<h1>LibreLane Classic → SiPath</h1><h2>Review</h2><ul>" +
            "".join(f"<li>{escape(item)}</li>" for item in result["errors"] + result["notes"]) +
            "</ul><h2>Snapshot and proposed settings</h2><table><tr><th>Check</th><th>Source snapshot</th><th>Target</th></tr>" +
            "".join("<tr>" + "".join(f"<td>{escape(row[k])}</td>" for k in ("item", "source", "target")) + "</tr>"
                    for row in result["comparison"]) +
            "</table><h2>Proposed design</h2><pre>" + escape(yaml.safe_dump(result["design"], sort_keys=False)) +
            "</pre><table><tr><th>Input</th><th>Value</th><th>Status</th><th>Mapping</th></tr>" + table + "</table>")


def command(source, opts):
    output, report = opts.get("--output"), opts.get("--report")
    try:
        if opts.get("--pdk", PROFILE["pdk"]) != PROFILE["pdk"]:
            raise ValueError(f"only the {PROFILE['pdk']} / {PROFILE['scl']} import profile is supported")
        destinations = [Path(p) for p in (report, output) if p is not None]
        if len(set(p.resolve() for p in destinations)) != len(destinations):
            raise ValueError("report and design need different output paths")
        for path in destinations:
            if not path.parent.is_dir():
                raise ValueError(f"output directory does not exist: {path.parent}")
            if os.path.lexists(path):
                raise ValueError(f"output already exists: {path}")
        result = Importer(source, output, opts.get("--resolved"), opts.get("--pdk")).run()
        text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        if output and not result["errors"]:
            with open(output, "x", encoding="utf-8") as stream:
                yaml.safe_dump(result["design"], stream, sort_keys=False)
        if report:
            with open(report, "x", encoding="utf-8") as stream:
                stream.write(report_html(result) if report.lower().endswith(".html") else text)
        print(text, end="")
        if result["errors"]:
            return 1 if output or "--strict" in opts else 0
        return 0
    except RecursionError:
        print("sipath import: JSON nesting is too deep", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"sipath import: {exc}", file=sys.stderr)
        return 2
