"""MCP server (stdio) exposing the flow to an agent.

    python3 -m sipath mcp

Transport: newline-delimited JSON-RPC 2.0 on stdin/stdout (MCP stdio).
Implements ``initialize``, ``ping``, ``tools/list``, ``tools/call``,
``resources/list``, ``resources/read`` and the ``notifications/cancelled``
notification. Tool calls run on worker threads, so a cancellation is read
while a step runs.

Long calls: ``run_step`` / ``run_eco`` are jobs. In the foreground they send
``notifications/progress`` (when the request carries ``_meta.progressToken``)
as attempts start and end; with ``background: true`` they return a job id at
once, to poll with ``job_status``. ``cancel_job`` (or ``notifications/cancelled``
for the request) kills the job's OpenROAD and tool processes; its attempts end
``cancelled`` and write no checkpoint.

Resources: every run's graph and each attempt's DEF, SPEF (per corner),
reports and pictures, as ``flow://<run>/<attempt>/<name>``.
Every tool drives the same scheduler as the Python API: each attempt is
its own OpenROAD process and writes its own checkpoint; a sweep's attempts
run concurrently up to ``parallel``. Nothing is simulated: if OpenROAD is
not available, tools that need it return an error.

Runs live in this server process (``open_run`` returns a run id); their
attempt graph is also written to ``<workdir>/graph.json``.
"""
from __future__ import annotations

import base64
import copy
import json
import os
from pathlib import Path
import re
import shlex
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress

from . import heatmap, scores, steps
from .tools.openroad import tcl
from .scheduler import EcoRefused, StepCancelled, StepFailed
from .tools.openroad.session import OpenRoadSession, SessionDied, TclError, find_openroad

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
STEPS = steps.STEPS
MAX_RESOURCE_BYTES = 64 * 1024 * 1024


def _examples() -> dict:
    """Example design files (sipath/examples/*.yaml): name -> first comment line."""
    ex = os.path.join(os.path.dirname(os.path.abspath(__file__)), "examples")
    out = {}
    for f in sorted(os.listdir(ex)):
        if f.endswith(".yaml") and not f.startswith("."):  # not editors' or macOS's hidden copies
            with open(os.path.join(ex, f), encoding="utf-8") as fh:
                first = fh.readline().lstrip("# ").strip()
            out[f[:-5]] = first
    return out


EXAMPLES = _examples()


def _obj(props: dict, required=()) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


_OBJECTIVES = {"oneOf": [
    {"type": "object", "minProperties": 1, "additionalProperties": {"enum": ["min", "max"]}},
    {"type": "array", "minItems": 1, "items": _obj({"metric": {"type": "string"},
                                                  "goal": {"enum": ["min", "max"]}}, ["metric", "goal"])}
], "description": "Prefer an array of {metric, goal} objects in priority order. Mappings use received order."}


TOOLS = [
    {"name": "list_designs", "description": "List the example designs and the step names each uses.",
     "inputSchema": _obj({}), "annotations": {"readOnlyHint": True}},
    {"name": "list_scores", "description": "List the named scores used to pick the best attempt (higher is better).",
     "inputSchema": _obj({}), "annotations": {"readOnlyHint": True}},
    {"name": "describe_step", "description": "Parameters a step accepts in run_step variants: JSON Schema with "
     "type, default, allowed values or range, unit and description of each (omit step for every step).",
     "inputSchema": _obj({"step": {"type": "string", "enum": sorted(STEPS)}}), "annotations": {"readOnlyHint": True}},
    {"name": "open_run", "description": "Create a run for an example design (name) or a design file (path to "
     "YAML/JSON). Writes generated inputs, checks every input file exists, and returns a run id. No OpenROAD "
     "process is started yet. resume: pick up the attempt graph already in workdir (recorded steps are not run "
     "again); a workdir that holds a run needs resume or fresh (start over). The design file's config: applies "
     "as in `sipath run`, and so do its flow: settings: the reply lists the steps in order under flow, with the "
     "variants, score, parallel and adapt that run_step uses unless you pass others. not_applied names what is "
     "left to you (a bounded search: keep, decide_at, ...). explore: optimize at the typical corner only, for a fast first cut at PPA (then run route_digital "
     "with detailed: false, or the ppa step after place/cts; its outputs.ppa has area, timing, power and a "
     "suggested clock period).",
     "inputSchema": _obj({"design": {"type": "string", "description": f"one of {sorted(EXAMPLES)} or a file path"},
                          "workdir": {"type": "string", "description": "directory for checkpoints/logs (a relative path is taken from the server's working directory; default: runs/mcp/<run id>)"},
                          "resume": {"type": "boolean"}, "fresh": {"type": "boolean"},
                          "explore": {"type": "boolean"}},
                         ["design"])},
    {"name": "fork_run", "description": "Start a new run from any finished attempt of a run, a rejected one "
     "included: the new run's graph holds that attempt and its ancestors (selected there, reading the original "
     "run's checkpoints, never writing them) and continues with run_step(parent=<that attempt>). The original run "
     "is not changed. Returns the new run id.",
     "inputSchema": _obj({"run_id": {"type": "string"}, "attempt": {"type": "string", "description": "e.g. place.1"},
                          "workdir": {"type": "string", "description": "directory for the new run (a relative path is taken from the server's working directory; default: runs/mcp/<new run id>)"}},
                         ["run_id", "attempt"])},
    {"name": "run_step", "description": "Run one step as one or more attempts, as the design file's flow: sets it up "
     "(see open_run): variants, score and parallel each replace the file's when given, and `variants: [{}]` runs the "
     "step's defaults. The file's adaptive rounds and route_repair's further passes run too. Each variant is a params dict "
     "(describe_step lists each step's parameters with types and defaults; values are checked before anything "
     "runs). Attempts run concurrently up to "
     "`parallel`. Omit `parent` when the design inputs supply every prerequisite, for example synthesis "
     "from RTL, floorplanning from a netlist or extraction from a routed layout. The best by `score` is selected.",
     "inputSchema": _obj({"run_id": {"type": "string"}, "step": {"type": "string", "description": ""},  # tools()
                          "parent": {"type": "string", "description": "selected attempt id, e.g. 'place.1'"},
                          "variants": {"type": "array", "items": {"type": "object"}},
                          "score": {"type": "string", "enum": sorted(scores.SCORES)},
                          "parallel": {"type": "integer", "minimum": 1, "maximum": 16},
                          "background": {"type": "boolean", "description": "return a job id at once; poll "
                                         "job_status"}},
                         ["run_id", "step"])},
    {"name": "adapt_step", "description": "Adaptive rounds on a step that already ran (place): each round turns "
     "what its selected attempt measured (the heatmaps' hotspots) into new attempts of the same step (partial "
     "placement blockages over the hotspots; a lower density while above the cells' utilization), runs them from "
     "the same parent and selects again over all (by the step's score; hotspots_then_wns ranks by hot bins). Stops "
     "after `rounds`, when nothing is hot, when nothing new is proposed, or when no proposal scores better; the "
     "rounds and the reason are recorded in the step (list_attempts shows adapted_from and adapt_reason). "
     "options: the adapter's (place: maps, max_density, density_step, min_density, max_blockages); default: those "
     "of the design file's adapt.",
     "inputSchema": _obj({"run_id": {"type": "string"}, "step": {"type": "string"},
                          "rounds": {"type": "integer", "minimum": 1}, "options": {"type": "object"},
                          "parallel": {"type": "integer", "minimum": 1, "maximum": 16},
                          "background": {"type": "boolean"}}, ["run_id", "step"])},
    {"name": "run_eco", "description": "ECO from the head of the selected chain. ops: "
     "{op:'resize', inst, master} or {op:'buffer', net, master, loads?, name?}. Refused for a sibling or stale "
     "parent; an equivalence failure writes no checkpoint; more than max_patch_nets touched nets triggers a full "
     "digital route.",
     "inputSchema": _obj({"run_id": {"type": "string"}, "parent": {"type": "string"}, "name": {"type": "string"},
                          "ops": {"type": "array", "items": {"type": "object"}},
                          "max_patch_nets": {"type": "integer", "minimum": 0},
                          "background": {"type": "boolean"}},
                         ["run_id", "parent", "ops"])},
    {"name": "close_run", "description": "Release an idle run and its workspace without deleting artifacts. "
     "Wait for jobs and checkpoint inspections to finish before closing a trial and resuming its campaign.",
     "inputSchema": _obj({"run_id": {"type": "string"}}, ["run_id"])},
    {"name": "start_tuning",
     "description": "Tune a design file or example using the sipath tune specification. Background by default. "
                    "Use job_status, tuning_results and cancel_job with the returned job_id. Supply the same "
                    "design, spec and workdir with resume=true to revalidate and continue a study.",
     "inputSchema": _obj({"design": {"type": "string"}, "workdir": {"type": "string"},
                          "spec": _obj({"space": {"type": "object"}, "objectives": _OBJECTIVES,
                                        "constraints": {"type": "object"}, "backend": {"type": "string"},
                                        "seed": {"type": "integer", "minimum": 0},
                                        "stages": {"type": "array", "items": {"type": "object"}},
                                        "batch_size": {"type": "integer", "minimum": 1},
                                        "max_trials": {"type": "integer", "minimum": 1}},
                                       ["max_trials", "space", "objectives"]),
                          "workers": {"type": "integer", "minimum": 1,
                                      "description": "Trials to run at once (default 1). They share the machine's "
                                                     "cores and give the same result."},
                          "resume": {"type": "boolean"}, "background": {"type": "boolean"}},
                         ["design", "spec", "workdir"])},
    {"name": "tuning_results", "description": "Page through trial parameters, measurements and decisions for a "
     "tuning job. The final Pareto set and winner appear only after completion.",
     "inputSchema": _obj({"job_id": {"type": "string"}, "offset": {"type": "integer", "minimum": 0},
                          "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, ["job_id"]),
     "annotations": {"readOnlyHint": True}},
    {"name": "diagnose_tuning", "description": "Evidence of a finished or stopped tuning study in a work directory: "
     "measurements, timing and routing by attempt, failure reasons, findings of fixed rules, the parameters a "
     "follow-up may search, and an example proposal if a rule applies. Runs no tool.",
     "inputSchema": _obj({"workdir": {"type": "string"}}, ["workdir"]), "annotations": {"readOnlyHint": True}},
    {"name": "propose_refinement", "description": "Submit a changed search space for a completed tuning study. Each "
     "change names an axis (step.parameter), its new values (a list, or low, high and step), a reason, and the attempts "
     "that support it as directory/attempt, such as trial-0003/place.0. Objectives, constraints and the budget cannot "
     "change. The proposal is validated and logged, and starts nothing: a person accepts or rejects it with sipath refine.",
     "inputSchema": _obj({"workdir": {"type": "string"},
                          "proposal": _obj({"schema": {"const": "sipath.refinement/v1"}, "study": {"type": "string"},
                                            "author": {"type": "string"},
                                            "changes": {"type": "array", "minItems": 1, "items": _obj(
                                                {"axis": {"type": "string"}, "values": {"type": ["array", "object"]},
                                                 "reason": {"type": "string"},
                                                 "evidence": {"type": "array", "minItems": 1, "items": {"type": "string"}}},
                                                ["axis", "values", "reason", "evidence"])}},
                                           ["schema", "study", "author", "changes"])}, ["workdir", "proposal"])},
    {"name": "job_status", "description": "State of a step, ECO or tuning job: running, done, failed or cancelled; "
     "the attempt start/end events so far; the result when done.",
     "inputSchema": _obj({"job_id": {"type": "string"}}, ["job_id"]), "annotations": {"readOnlyHint": True}},
    {"name": "cancel_job", "description": "Cancel a running job: its OpenROAD and tool processes (Yosys, KLayout, Magic, ...) are killed, its attempts "
     "end 'cancelled' with no checkpoint, attempts not started yet do not start.",
     "inputSchema": _obj({"job_id": {"type": "string"}}, ["job_id"])},
    {"name": "list_jobs", "description": "Jobs of a run (or of every run).",
     "inputSchema": _obj({"run_id": {"type": "string"}}), "annotations": {"readOnlyHint": True}},
    {"name": "list_attempts", "description": "Attempt graph of a run: status, params, score, metrics, error, "
     "process name and start/finish times (to see which attempts ran at the same time).",
     "inputSchema": _obj({"run_id": {"type": "string"}, "step": {"type": "string"}}, ["run_id"]),
     "annotations": {"readOnlyHint": True}},
    {"name": "get_outputs", "description": "Files an attempt produced (checkpoint, DEF, SPEF, reports) with sizes.",
     "inputSchema": _obj({"run_id": {"type": "string"}, "attempt": {"type": "string"}}, ["run_id", "attempt"]),
     "annotations": {"readOnlyHint": True}},
    {"name": "query_heatmap", "description": "A heatmap an attempt collected after its checkpoint was saved "
     "(place, cts, route_digital, extract; maps: placement density, RUDY, routing congestion, pin density, power, "
     "IR drop): unit, peak, p95, hot threshold and share of hot bins, and the hotspot boxes with the instances or "
     "nets inside them. The bins themselves (microns, values) only when asked: box [x0, y0, x1, y1] returns those "
     "overlapping it, bins: true returns all (at most 2500; give a box for a region of a larger map).",
     "inputSchema": _obj({"run_id": {"type": "string"}, "attempt": {"type": "string"},
                          "map": {"type": "string", "enum": list(heatmap.MAPS)},
                          "box": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                          "bins": {"type": "boolean", "description": "return the bins (default: only with a box)"}},
                         ["run_id", "attempt", "map"]),
     "annotations": {"readOnlyHint": True}},
    {"name": "draw_checkpoint", "description": "Schematic SVG of an attempt's checkpoint: IO pads, corners, "
     "IO fillers, hard macros, core (ring_only: IO ring only, with a ring-continuity note). Returns the file path.",
     "inputSchema": _obj({"run_id": {"type": "string"}, "attempt": {"type": "string"},
                          "ring_only": {"type": "boolean"}}, ["run_id", "attempt"]),
     "annotations": {"readOnlyHint": True}},
    {"name": "render_checkpoint", "description": "OpenROAD's own layout picture (save_image, PNG) of an attempt's "
     "checkpoint. area: [x0,y0,x1,y1] microns (default die); resolution: microns per pixel.",
     "inputSchema": _obj({"run_id": {"type": "string"}, "attempt": {"type": "string"},
                          "area": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                          "resolution": {"type": "number"}}, ["run_id", "attempt"]),
     "annotations": {"readOnlyHint": True}},
    {"name": "query_checkpoint", "description": "Open an attempt's checkpoint in a fresh OpenROAD process, run Tcl, "
     "and return its result and transcript. In a container every host directory is mounted read-only but the query's "
     "own, so no file of the run can change. On the native runtime the Tcl has your access to the host, and a query "
     "that changed a finished attempt's file ends in an error that names it. It is arbitrary code: approve it like a "
     "shell command. Commands that write files or reach the host (write_*, save_*, redirection to a file, exec, file, "
     "source, socket, interp, pipe opens) are removed first, against accidents. Times out after 300 s.",
     "inputSchema": _obj({"run_id": {"type": "string"}, "attempt": {"type": "string"}, "tcl": {"type": "string"}},
                         ["run_id", "attempt", "tcl"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}},
]


# Removed before a query runs, by the last part of their name in any namespace: ord::write_db_cmd writes a checkpoint
# as well as write_db does. Names cannot cover everything (`[ord::get_db] write f` is a method of an object), so the
# protection is the read-only mounts, or the check afterwards where there are none (Server.query_checkpoint).
QUERY_BLOCKED = ["exec", "socket", "file", "source", "cd", "load", "interp"]
QUERY_WRITERS = (r"(?i)write|^save_|_save_|dump|^tee$|(redirect|tee)_?file|^log_begin|open_metrics|bench_verilog|"
                 r"gen_rcx_model|gen_solver_patterns|report_file_name|_report_file|metric_output|web_save")
QUERY_REMOVE = r"""
apply {{names writers} {
  set spaces [list ::]
  while {[llength $spaces]} {
    set spaces [lassign $spaces ns]
    lappend spaces {*}[namespace children $ns]
    foreach c [info commands [string trimright $ns :]::*] {
      set tail [namespace tail $c]
      if {$ns eq "::tcl::file" || [regexp $writers $tail] || ($ns eq "::" && $tail in $names)} {
        catch {rename $c {}}
      }
    }
  }
}} {%s} {%s}
""" % (" ".join(QUERY_BLOCKED), QUERY_WRITERS)
# `open` stays usable only for the session's own result files (the session
# protocol returns results through them); any other path is refused.
QUERY_OPEN_GUARD = r"""
# no command-name abbreviation or auto-exec: OpenSTA's namespace unknown
# handler (sta_unknown) would expand a removed `exec` to `execute_dft_plan`,
# so an unknown name must simply fail, but for the two that are no command
proc ::__flow_unknown {args} {
  set name [lindex $args 0]
  # a database object out of a list ([$block getInsts]): odb's own handler makes it callable (and comes back here
  # for a name that is none)
  if {[regexp {^_[0-9a-f]+_p_\w+$} $name] && [llength [info commands ::odb_unknown]] && ![info exists ::__flow_object]} {
    set ::__flow_object $name
    set code [catch {uplevel 1 [list ::odb_unknown {*}$args]} result options]
    unset -nocomplain ::__flow_object
    if {$code} { return -options $options $result }
    return $result
  }
  # a bus subscript (get_ports req_msg[3]), as OpenSTA reads it
  if {[llength $args] == 1 && [regexp {^(\d+(:\d+)?|\*)$} $name]} { return "\[$name\]" }
  error "invalid command name \"$name\" (read-only query)"
}
namespace eval :: { namespace unknown ::__flow_unknown }
proc ::unknown {args} { ::__flow_unknown {*}$args }
rename open ::__flow_open
proc ::open {path args} {
  set dir [pwd]
  if {[string first "$dir/.flow_" $path] != 0 || [string match "|*" $path]} { error "open is disabled in read-only queries: $path" }
  return [uplevel 1 [list ::__flow_open $path {*}$args]]
}
"""


def tools() -> list:
    """TOOLS with the step and score names as registered now (plugins included)."""
    import copy
    from . import registry
    registry.load_entry_points()
    out = copy.deepcopy(TOOLS)
    for t in out:
        props = t["inputSchema"].get("properties", {})
        if "step" in props and "enum" in props["step"]:
            props["step"]["enum"] = sorted(STEPS)
        if t["name"] == "run_step":  # not an enum: a design file may give a step a name of its own
            props["step"]["description"] = ("a step of the design file's flow, by its name there (see open_run), or "
                                            "one of " + ", ".join(sorted(STEPS)))
        if "score" in props and "enum" in props["score"]:
            props["score"]["enum"] = sorted(scores.SCORES)
    return out


class ToolError(Exception):
    pass


class Server:
    def __init__(self, emit=None):
        self.runs: dict[str, dict] = {}
        self.closing = False
        self.jobs: dict[str, dict] = {}
        self.emit = emit or (lambda msg: None)  # sends a notification to the client
        self._lock = threading.RLock()
        self._req = threading.local()  # request id / progress token of the call on this thread

    # ------------------------------------------------------------- helpers
    @staticmethod
    def _bool(v, name: str) -> bool:
        """A boolean argument: true/false (JSON), never a string's truthiness ("false" is not true)."""
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and v.lower() in ("true", "false"):
            return v.lower() == "true"
        raise ToolError(f"{name} must be true or false, not {v!r}")

    def _run(self, run_id):
        if run_id not in self.runs:
            raise ToolError(f"unknown run_id {run_id!r}; call open_run first")
        return self.runs[run_id]

    @staticmethod
    def _step(run, step):
        """(registered name, function, settings) of ``step``: as the run's design file has it, else a registered step
        with no settings of its own."""
        items = run.get("items") or {}
        if step in items:
            ref, fn, item = items[step]
            return ref, STEPS.get(ref, fn), item
        if step not in STEPS:
            raise ToolError(f"unknown step {step!r}; known: {sorted({*STEPS, *items})}")
        return step, STEPS[step], {}

    @staticmethod
    def _finished_files(flow) -> dict:
        """Size, time and inode of every file of the attempts that ended (a running one still writes its own)."""
        out = {}
        for a in list(flow.attempts):
            if a.status in ("pending", "running"):
                continue
            for root, _, names in os.walk(a.dir):  # a fork's attempts name the original run's directories
                for n in names:
                    path = os.path.join(root, n)
                    with suppress(OSError):
                        st = os.stat(path)
                        out[path] = (st.st_size, st.st_mtime_ns, st.st_ino)
        return out

    @staticmethod
    def _attempt(flow, attempt_id):
        for a in flow.attempts:
            if a.id == attempt_id:
                return a
        raise ToolError(f"unknown attempt {attempt_id!r}")

    @staticmethod
    def _summary(a):
        j = a.to_json()
        j.pop("outputs", None)
        if j.get("error"):
            j["error"] = j["error"][:1500]
        return j

    # --------------------------------------------------------------- tools
    def list_designs(self):
        return {"designs": EXAMPLES}

    def describe_step(self, step=None):
        from . import params
        names = [step] if step else [s for s in STEPS if s in params.DECLARED]
        for n in names:
            if n not in params.DECLARED:
                raise ToolError(f"unknown step {n!r}; known: {sorted(STEPS)}")
        return {n: params.step_schema(n) for n in names}

    def list_scores(self):
        return {"scores": {k: (f.__doc__ or "").strip() or k for k, f in scores.SCORES.items()}}

    def open_run(self, design, workdir=None, resume=False, explore=False, fresh=False):
        """``design``: an example name or a design file (YAML/JSON)."""
        from . import designfile
        from .config import Config
        resume, explore, fresh = self._bool(resume, "resume"), self._bool(explore, "explore"), self._bool(fresh, "fresh")
        path = design if os.path.isfile(design) else os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                  "examples", f"{design}.yaml")
        if not os.path.isfile(path):
            raise ToolError(f"unknown design {design!r}: not a file and not one of {sorted(EXAMPLES)}")
        try:
            d, spec = designfile.load(path)
            if not designfile.read_file(path).get("flow"):
                spec = None  # the reference flow, once the run's PDK is known
            else:  # a wrong step or parameter is refused as `sipath run` does, before a workdir is taken
                designfile.check_search(designfile.resolve_steps(spec))
        except (ValueError, OSError) as e:
            raise ToolError(f"cannot load {path}: {e}") from e
        name = d.name
        run_id = f"{name}-{uuid.uuid4().hex[:6]}"
        workdir = os.path.abspath(workdir or os.path.join(os.getcwd(), "runs", "mcp", run_id))
        self._check_campaign_path(workdir)
        if os.path.isfile(os.path.join(workdir, "graph.json")) and not (resume or fresh):
            raise ToolError(f"{workdir} holds a run: resume: true continues it, fresh: true starts over")
        if resume and fresh:
            raise ToolError("resume and fresh exclude each other")
        try:
            cfg = Config.load(**designfile.file_config(path))  # as `sipath run` does
        except (ValueError, TypeError) as e:
            raise ToolError(f"{path}: config: {e}") from e
        runner = find_openroad(cfg)
        if runner is None:
            raise ToolError("OpenROAD is not available for the configured runtime")
        try:
            flow = designfile.build(d, workdir, runner, cfg, resume=resume, explore=explore)
        except ValueError as e:
            raise ToolError(str(e)) from e
        try:
            items, order, left, notes = designfile.single_steps(d, spec, flow, explore)
        except ValueError as e:
            flow.close()
            raise ToolError(f"{path}: flow: {e}") from e
        self.runs[run_id] = {"flow": flow, "design": name, "job": None, "items": items}
        from .tools.openroad.session import VersionError
        try:
            version = f"{runner.kind} {runner.version()}"
        except VersionError as e:
            raise ToolError(f"OpenROAD ({runner.kind}) does not start: {e}") from e
        return {"run_id": run_id, "workdir": workdir, "openroad": version,
                "pdk": flow.pdk.name, "steps": [s for s in STEPS if d.macros or s != "macros"],
                "flow": [{"step": s, **({"fn": items[s][0]} if items[s][0] != s else {}),
                          **{k: items[s][2][k] for k in ("variants", "score", "parallel", "adapt")
                             if k in items[s][2]}} for s in order],
                **({"not_applied": [dict(x, why="a bounded search spans steps: run the branches yourself (fork_run) "
                                                "and compare them, or use `sipath run`") for x in left]}
                   if left else {}), **({"notes": notes} if notes else {}),
                "recorded_steps": {k: v.selected.id for k, v in flow.steps.items() if v.selected}}

    def fork_run(self, run_id, attempt, workdir=None):
        r = self._run(run_id)
        flow = r["flow"]
        new_id = f"{r['design']}-{uuid.uuid4().hex[:6]}"
        workdir = os.path.abspath(workdir or os.path.join(os.getcwd(), "runs", "mcp", new_id))
        try:
            self._check_campaign_path(workdir)
            f = flow.fork(attempt, workdir)
        except ValueError as e:
            raise ToolError(str(e)) from e
        self.runs[new_id] = {"flow": f, "design": r["design"], "job": None, "items": r.get("items")}
        return {"run_id": new_id, "workdir": workdir, "forked_from": {"run_id": run_id, "attempt": attempt},
                "head": attempt, "recorded_steps": {k: v.selected.id for k, v in f.steps.items() if v.selected}}

    def run_step(self, run_id, step, parent=None, variants=None, score=None, parallel=None, background=False):
        """One step of the design file's flow with its settings there (designfile.single_steps); an argument given
        replaces that setting alone, as ``sipath run``'s overrides do."""
        run = self._run(run_id)
        flow = run["flow"]
        ref, fn, item = self._step(run, step)
        if parallel is not None and (not isinstance(parallel, int) or isinstance(parallel, bool)
                                     or not 1 <= parallel <= 16):
            raise ToolError(f"parallel must be an integer 1..16, not {parallel!r}")
        item = {**item, **{k: v for k, v in (("variants", variants), ("score", score), ("parallel", parallel))
                           if v is not None}}
        variants, score = item.get("variants"), item.get("score")
        if score is not None and score not in scores.SCORES:
            raise ToolError(f"unknown score {score!r}; known: {sorted(scores.SCORES)}")
        try:
            steps.check_params(ref, variants)
        except ValueError as e:
            raise ToolError(str(e)) from e
        p = self._attempt(flow, parent) if parent else None
        if p is not None and p.status != "selected":
            raise ToolError(f"parent {p.id} is {p.status}; continue only from a selected attempt")
        from . import designfile
        try:  # before the job starts: nothing runs for a step its parent cannot feed
            flow.check_prerequisites(step, fn, p, variants)
            override = designfile.overrides_views(flow.pdk, flow._resolve, fn, step, variants)
        except ValueError as e:
            raise ToolError(str(e)) from e
        warnings = [designfile.EXPLORE_VIEWS] if override else []
        items = run.get("items") or {}
        named = [n for n, (r, _, _) in items.items() if r == step] if step not in items else []
        if named:  # its settings are the file's other step's, and this call has none of them
            warnings.append(f"the design file runs {step} as {', '.join(named)}: this call uses none of its settings")
        notice = {"warnings": warnings} if warnings else {}

        def body():
            if override:
                designfile.log.warning("explore: %s: %s", step, designfile.EXPLORE_VIEWS)
            try:
                r = designfile.run_item(flow, step, ref, fn, item, p, keep_rounds=True)
            except StepCancelled:
                raise
            except StepFailed as e:
                raise ToolError(str(e)[:4000]) from e
            except ValueError as e:
                raise ToolError(str(e)) from e
            v = flow.verification()
            passes, a = [], r.selected
            while ref == "route_repair" and a.step != step:  # designfile.drv_passes went on: <step>_2, ...
                passes.insert(0, a.step)
                a = a.parent
            attempts = [a for n in (step, *passes) for a in flow.steps[n].attempts] if passes else r.attempts
            return {**notice, "step": step, "selected": r.selected.id, "score": r.score_name,
                    "recorded": bool(getattr(r, "resumed", False)),
                    **({"passes": [step, *passes]} if passes else {}),
                    **({"rounds": r.rounds} if getattr(r, "rounds", None) else {}),
                    "attempts": [self._summary(a) for a in attempts],
                    # the run so far: what its checks established (not just that the step finished)
                    "verification": {k: v[k] for k in ("execution", "verification", "omitted", "notes")}
                    | {"checks": {c: x["status"] for c, x in v["checks"].items()}}}
        rounds = item["adapt"].get("rounds", 1) if item.get("adapt") else 0  # its type is checked with the step
        total = len(variants or [{}]) + (2 * rounds if isinstance(rounds, int) else 0)
        reply = self._job(run_id, f"run_step {step}", body, total, background)
        return {**reply, **notice} if notice else reply  # also warn before a background caller polls

    def adapt_step(self, run_id, step, rounds=1, options=None, parallel=1, background=False):
        from . import designfile, registry
        run = self._run(run_id)
        flow = run["flow"]
        if step not in flow.steps:
            raise ToolError(f"step {step!r} has not run in {run_id}; run it first (run_step)")
        ref, fn, item = self._step(run, step)
        if registry.adapter(ref) is None:
            raise ToolError(f"step {step!r} has no adapter; adaptive rounds exist for {sorted(registry.ADAPTERS)}")
        if not isinstance(rounds, int) or isinstance(rounds, bool) or not 1 <= rounds <= 10:
            raise ToolError(f"rounds must be an integer 1..10, not {rounds!r}")
        if not isinstance(parallel, int) or isinstance(parallel, bool) or not 1 <= parallel <= 16:
            raise ToolError(f"parallel must be an integer 1..16, not {parallel!r}")
        opts = dict(item.get("adapt") or {} if options is None else options)
        if options is None:
            opts.pop("rounds", None)
        known = set(getattr(registry.adapter(ref), "options", {}))
        if set(opts) - known:
            raise ToolError(f"unknown option(s) {sorted(set(opts) - known)}; known: {sorted(known)}")

        def body():
            done = len(flow.steps[step].rounds)
            try:
                r = designfile.adapt(flow, step, ref, fn, {"rounds": done + rounds, **opts}, parallel,
                                     start=done)
            except StepCancelled:
                raise
            except (StepFailed, ValueError) as e:
                raise ToolError(str(e)[:4000]) from e
            return {"step": step, "selected": r.selected.id, "score": r.score_name, "rounds": r.rounds[done:],
                    "attempts": [self._summary(a) for a in r.attempts]}
        return self._job(run_id, f"adapt_step {step}", body, 2 * rounds, background)

    def run_eco(self, run_id, parent, ops, name=None, max_patch_nets=25, background=False):
        flow = self._run(run_id)["flow"]
        p = self._attempt(flow, parent)
        if not isinstance(ops, list) or not ops:
            raise ToolError("ops must be a non-empty list")
        need = {"resize": {"inst", "master"}, "buffer": {"net", "master"}}
        for k, op in enumerate(ops):
            if not isinstance(op, dict) or op.get("op") not in need:
                raise ToolError(f"op {k}: needs op 'resize' or 'buffer': {op!r}")
            missing = need[op["op"]] - set(op)
            if missing:
                raise ToolError(f"op {k} ({op['op']}): missing {sorted(missing)}")
        name = name or f"eco_{sum(a.kind == 'eco' for a in flow.attempts) + 1}"
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name):
            raise ToolError(f"name must be an identifier (letters, digits, _): it names the attempt and its "
                            f"directory; not {name!r}")
        if not isinstance(max_patch_nets, int) or isinstance(max_patch_nets, bool) or not 1 <= max_patch_nets <= 10000:
            raise ToolError(f"max_patch_nets must be an integer 1..10000, not {max_patch_nets!r}")

        def body():
            try:
                r = flow.eco(name, p, ops, max_patch_nets=max_patch_nets)
            except EcoRefused as e:
                raise ToolError(f"refused: {e}") from e
            except StepCancelled:
                raise
            except StepFailed as e:
                raise ToolError(str(e)[:4000]) from e
            a = r.selected
            return {"attempt": self._summary(a), "outputs": a.outputs}
        return self._job(run_id, f"run_eco {name}", body, 1, background)

    def close_run(self, run_id):
        with self._lock:
            run = self._run(run_id)
            job = self.jobs.get(run.get("job"))
            if job and job["status"] == "running":
                raise ToolError(f"run {run_id} is busy with job {job['id']}")
            if run.get("inspections"):
                raise ToolError(f"run {run_id} is busy with a checkpoint inspection")
            run["flow"].close()
            del self.runs[run_id]
        return {"run_id": run_id, "closed": True}

    def _check_campaign_path(self, directory, include_runs=False):
        path = Path(directory).resolve()
        with self._lock:
            occupied = [j["_campaign"].path for j in self.jobs.values()
                        if "_campaign" in j and j["status"] == "running"]
            if include_runs:
                occupied.extend(Path(r["flow"].workdir).resolve() for r in self.runs.values())
            if any(p.is_relative_to(path) or path.is_relative_to(p) for p in occupied):
                raise ToolError(f"{path} overlaps an active campaign or open run")

    def start_tuning(self, design, spec, workdir, resume=False, background=True, workers=1):
        from .tune import Campaign
        resume = self._bool(resume, "resume")
        if not all(isinstance(x, str) and x.strip() for x in (design, workdir)):
            raise ToolError("design and workdir must be nonempty strings")
        path = design
        if not os.path.isfile(path) and design in EXAMPLES:
            path = Path(__file__).parent / "examples" / (design + ".yaml")
        try:
            campaign = Campaign(path, spec, workdir, workers=workers)
        except (OSError, TypeError, ValueError, RuntimeError) as exc:
            raise ToolError(str(exc)) from exc
        result = self._job(None, "tune", lambda: campaign.run(resume), campaign.limit, background, campaign)
        return dict(result, priorities=campaign.priorities(), warnings=campaign.warnings)

    def tuning_results(self, job_id, offset=0, limit=20):
        job = self.jobs.get(job_id)
        if not job or "_campaign" not in job:
            raise ToolError("expected a tuning job_id")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ToolError("expected offset >= 0 and 1 <= limit <= 100")
        # Retain each job's own observations. A later resume may reuse the
        # directory, so an old job must not read the new job's report.
        rows = job["_rows"]
        out = dict(job_id=job_id, status=job["status"], workdir=str(job["_campaign"].path),
                   count=len(rows), offset=offset, trials=rows[offset:offset+limit], error=job["error"])
        if job["status"] == "done":
            out.update(winner=job["result"]["winner"], pareto=job["result"]["pareto"],
                       winner_scope=job["result"]["winner_scope"])
        return out

    def diagnose_tuning(self, workdir):
        from . import refine
        try:
            return refine.diagnose(workdir)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise ToolError(str(exc)) from exc

    def propose_refinement(self, workdir, proposal):
        from . import refine
        try:
            result = refine.decide(workdir, proposal, "proposed")
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise ToolError(str(exc)) from exc
        study, file = shlex.quote(str(workdir)), shlex.quote(result["file"])
        return dict(result, next=f"A person decides: sipath refine {study} --accept {file} -o next.yaml, "
                                 f"or sipath refine {study} --reject {file}")

    # ----------------------------------------------------------------- jobs
    def _job(self, run_id, kind, body, total, background, campaign=None):
        background = self._bool(background, "background")
        with self._lock:
            # Admission and close_run are mutually exclusive.
            run = None if campaign else self._run(run_id)
            flow = campaign or run["flow"]
            if self.closing:
                raise ToolError("server is shutting down")
            if campaign:
                self._check_campaign_path(campaign.path, include_runs=True)
            busy = run and run.get("job") and self.jobs[run["job"]]["status"] == "running"
            if busy:
                raise ToolError(f"run {run_id} is busy with job {run['job']}; wait, or cancel_job it")
            job = {"id": f"job-{uuid.uuid4().hex[:8]}", "run_id": run_id, "kind": kind, "status": "running",
                   "events": [], "result": None, "error": None, "started": time.time(), "finished": None,
                   "request_id": getattr(self._req, "id", None), "total": total}
            if campaign:
                job.update(_campaign=campaign, _rows=[], workdir=str(campaign.path))
            else:
                run["job"] = job["id"]
            self.jobs[job["id"]] = job
        token = getattr(self._req, "progress_token", None)

        def progress(event, a):
            job["events"].append({"t": round(time.time(), 3), "event": event, "attempt": a.id, "status": a.status,
                                  "process": a.process})
            if token is not None:
                done = sum(e["event"] == "end" for e in job["events"])
                self.emit({"jsonrpc": "2.0", "method": "notifications/progress",
                           "params": {"progressToken": token, "progress": done, "total": max(total, done),
                                      "message": f"{a.id} {event}: {a.status}"}})

        def snapshot(rows):
            # Publish one consistent page source. Never hand out a live
            # object that promotion or a later replay can mutate.
            previous = job["_rows"]
            current = copy.deepcopy(rows)
            job["_rows"] = current
            for row in current:
                i = row["id"] - 1
                old = previous[i] if i < len(previous) else {}
                if row["status"] == old.get("status"):
                    continue
                if row["status"] == "running":
                    job["events"].append(dict(event="start", trial=row["id"], status="running",
                                              through=row["through"], t=time.time()))
                elif row.get("stages") and row["status"] in ("awaiting promotion", "promoted", "pruned", "failed"):
                    stage = row["stages"][-1]
                    if stage["decision"] == row["status"]:
                        job["events"].append(dict(event="stage", trial=row["id"], status=row["status"],
                                                  through=stage["through"], t=time.time()))

        completed = 0

        def trial_done(row):
            nonlocal completed
            completed += 1
            job["events"].append({"event": "end", "trial": row["id"], "status": row["status"], "t": time.time()})
            if token is not None:
                self.emit({"jsonrpc": "2.0", "method": "notifications/progress",
                           "params": {"progressToken": token, "progress": completed, "total": total,
                                      "message": f"Trial {row['id']} {row['status']}"}})

        def run_job():
            if campaign:
                campaign.on_trial = trial_done
                campaign.on_update = snapshot
            else:
                flow.progress = progress
            try:
                result = body()
                if campaign:
                    job["_rows"] = result["trials"]
                    if result["status"] == "cancelled":
                        raise StepCancelled(result["reason"])
                    if result["status"] != "completed":
                        raise ToolError(result.get("reason", result["status"]))
                    result = dict(winner=result["winner"], pareto=result["pareto"], count=len(result["trials"]),
                                  workdir=str(campaign.path), winner_scope=result["winner_scope"])
                job["result"] = result
                job["status"] = "done"
            except StepCancelled as e:
                job["status"], job["error"] = "cancelled", str(e)
            except ToolError as e:
                job["status"], job["error"] = "failed", str(e)
            except Exception as e:  # reported in the job, never lost
                job["status"], job["error"] = "failed", f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}"
            finally:
                if campaign:
                    campaign.on_trial = campaign.on_update = None
                else:
                    flow.progress = None
                    flow.reset_cancel()
                job["finished"] = time.time()

        th = threading.Thread(target=run_job, daemon=True, name=job["id"])
        job["thread"] = th
        th.start()
        if background:
            return {"job_id": job["id"], "status": "running", "kind": kind}
        th.join()
        if job["status"] == "done":
            return dict(job["result"], job_id=job["id"])
        raise ToolError(f"{job['status']}: {job['error']}")

    def _job_view(self, job):
        return {k: v for k, v in job.items() if k != "thread" and not k.startswith("_")}

    def job_status(self, job_id):
        if job_id not in self.jobs:
            raise ToolError(f"unknown job {job_id!r}")
        return self._job_view(self.jobs[job_id])

    def list_jobs(self, run_id=None):
        return {"jobs": [{k: v for k, v in self._job_view(j).items() if k not in ("events", "result")}
                         for j in self.jobs.values() if run_id is None or j["run_id"] == run_id]}

    def cancel_job(self, job_id):
        if job_id not in self.jobs:
            raise ToolError(f"unknown job {job_id!r}")
        job = self.jobs[job_id]
        if job["status"] != "running":
            return {"job_id": job_id, "status": job["status"], "note": "not running"}
        self._cancel(job)
        thread = job.get("thread")
        if thread and thread.ident is not None:
            thread.join(timeout=300)
        return self._job_view(job)

    def _cancel(self, job):
        (job.get("_campaign") or self.runs[job["run_id"]]["flow"]).cancel()

    def cancel_request(self, request_id):
        """``notifications/cancelled`` for an in-flight request."""
        for j in list(self.jobs.values()):
            if j["request_id"] == request_id and j["status"] == "running":
                self._cancel(j)

    # ------------------------------------------------------------ resources
    def _resources(self) -> dict:
        out = {}
        for run_id, run in self.runs.items():
            flow = run["flow"]
            g = os.path.join(flow.workdir, "graph.json")
            if os.path.isfile(g):
                out[f"flow://{run_id}/graph.json"] = (g, "application/json", "attempt graph")
            for a in flow.attempts:
                files = {}
                for k in ("def_", "spef"):
                    if isinstance(a.outputs.get(k), str):
                        files[k.rstrip("_")] = a.outputs[k]
                for c, f in (a.outputs.get("spef_corners") or {}).items():
                    files[f"spef/{c}"] = f
                for k, f in (a.outputs.get("reports") or {}).items():
                    if isinstance(f, str):
                        files[f"report/{k}"] = f
                if a.debug_checkpoint:
                    files["debug_checkpoint"] = a.debug_checkpoint
                for k, f in files.items():
                    if os.path.isfile(f):
                        out[f"flow://{run_id}/{a.id}/{k}"] = (f, _mime(f), f"{a.id} {k}")
            pics = os.path.join(flow.workdir, "_pictures")
            for n in sorted(os.listdir(pics)) if os.path.isdir(pics) else []:
                out[f"flow://{run_id}/pictures/{n}"] = (os.path.join(pics, n), _mime(n), f"picture {n}")
        return out

    def resources_list(self):
        return {"resources": [{"uri": u, "name": desc, "mimeType": m, "size": os.path.getsize(p)}
                              for u, (p, m, desc) in sorted(self._resources().items())]}

    def resources_read(self, uri):
        res = self._resources()
        if uri not in res:
            raise ToolError(f"unknown resource {uri!r}")
        path, mime, _ = res[uri]
        size = os.path.getsize(path)
        if size > MAX_RESOURCE_BYTES:
            raise ToolError(f"{uri} is {size} bytes (limit {MAX_RESOURCE_BYTES}); read {path} directly")
        if mime.startswith("text/") or mime == "application/json":
            with open(path, errors="replace") as f:
                return {"contents": [{"uri": uri, "mimeType": mime, "text": f.read()}]}
        with open(path, "rb") as f:
            return {"contents": [{"uri": uri, "mimeType": mime, "blob": base64.b64encode(f.read()).decode()}]}

    def list_attempts(self, run_id, step=None):
        flow = self._run(run_id)["flow"]
        return {"attempts": [self._summary(a) for a in flow.attempts if step is None or a.step == step],
                "steps": {k: v.selected.id if v.selected else None for k, v in flow.steps.items()}}

    def get_outputs(self, run_id, attempt):
        a = self._attempt(self._run(run_id)["flow"], attempt)
        files = {}
        for k, v in {"checkpoint": a.checkpoint, **a.outputs}.items():
            if isinstance(v, str) and os.path.isfile(v):
                files[k] = {"path": v, "bytes": os.path.getsize(v)}
        for n in sorted(os.listdir(a.dir)) if os.path.isdir(a.dir) else []:
            if n.endswith((".rpt", ".log", ".txt")):
                files.setdefault(n, {"path": os.path.join(a.dir, n), "bytes": os.path.getsize(os.path.join(a.dir, n))})
        return {"attempt": a.id, "status": a.status, "files": files,
                "outputs": {k: v for k, v in a.outputs.items() if not isinstance(v, str)}}

    def query_heatmap(self, run_id, attempt, map, box=None, bins=None):
        a = self._attempt(self._run(run_id)["flow"], attempt)
        maps = (a.outputs or {}).get("heatmaps") or {}
        if map not in heatmap.MAPS:
            raise ToolError(f"unknown map {map!r}; maps: {list(heatmap.MAPS)}")
        if map not in maps:
            raise ToolError(f"attempt {a.id} has no {map} heatmap (heatmaps are collected by place, cts, "
                            f"route_digital and extract; this attempt has {sorted(maps) or 'none'})")
        e = maps[map]
        if "unavailable" in e:
            raise ToolError(f"attempt {a.id}: the {map} heatmap was unavailable: {e['unavailable']}")
        if box is not None:
            if (not isinstance(box, list) or len(box) != 4 or not all(isinstance(v, (int, float)) for v in box)
                    or box[0] >= box[2] or box[1] >= box[3]):
                raise ToolError(f"box must be [x0, y0, x1, y1] microns with x0 < x1 and y0 < y1, not {box!r}")
        if not os.path.isfile(e.get("csv", "")):
            raise ToolError(f"attempt {a.id}: {map} heatmap file missing: {e.get('csv')}")
        unit, all_bins = heatmap.read(e["csv"])
        found = heatmap.query(all_bins, box)
        out = {"attempt": a.id, "map": map, **{k: v for k, v in e.items()}, "box": box, "bins_in_box": len(found)}
        if bins if bins is not None else box is not None:  # the summary alone unless the bins are asked for
            out.update(bins_returned=min(len(found), 2500), bin_values=found[:2500])
        return out

    @contextmanager
    def _ckpt(self, run_id, attempt):
        # Serialize admission with close_run, but never hold the server lock
        # while a renderer or OpenROAD is running.
        with self._lock:
            run = self._run(run_id)
            flow = run["flow"]
            a = self._attempt(flow, attempt)
            if not a.checkpoint:
                raise ToolError(f"attempt {attempt} has no checkpoint (status {a.status})")
            run["inspections"] = run.get("inspections", 0) + 1
        try:
            yield flow, a
        finally:
            with self._lock:
                run["inspections"] -= 1

    def draw_checkpoint(self, run_id, attempt, ring_only=False):
        from .viz import draw
        with self._ckpt(run_id, attempt) as (flow, a):
            out = os.path.join(flow.workdir, "_pictures", f"{a.id}{'_ring' if ring_only else ''}.svg")
            os.makedirs(os.path.dirname(out), exist_ok=True)
            return draw(a.checkpoint, out, flow.runner, ring_only=ring_only)

    def render_checkpoint(self, run_id, attempt, area=None, resolution=None):
        from .viz import render
        with self._ckpt(run_id, attempt) as (flow, a):
            out = os.path.join(flow.workdir, "_pictures", f"{a.id}.png")
            os.makedirs(os.path.dirname(out), exist_ok=True)
            try:
                return render(a.checkpoint, out, flow.runner, tuple(area) if area else None, resolution)
            except RuntimeError as e:
                raise ToolError(str(e)) from e

    def query_checkpoint(self, run_id, attempt, tcl_text):
        with self._ckpt(run_id, attempt) as (flow, a):
            qdir = os.path.join(flow.workdir, "_queries", uuid.uuid4().hex[:8])
            before = None if getattr(flow.runner, "isolates", False) else self._finished_files(flow)
            try:
                with OpenRoadSession(qdir, flow.runner, timeout=300, read_only=True) as s:
                    s.run(tcl.HELPERS)
                    s.run(tcl.load_checkpoint(flow.pdk, flow.design, a.checkpoint))
                    s.run(QUERY_REMOVE)
                    s.run(QUERY_OPEN_GUARD)
                    try:
                        r = s.run(tcl_text)
                    except TclError as e:
                        raise ToolError(f"Tcl error: {e.result}\n{e.transcript[-2000:]}") from e
                    except SessionDied as e:
                        raise ToolError(f"OpenROAD process ended: {e}") from e
            finally:  # also after an error: the Tcl before it ran
                if before is not None:
                    now = self._finished_files(flow)
                    changed = sorted(p for p, stamp in before.items() if now.get(p) != stamp)
                    if changed:
                        raise ToolError("the query changed files of the run: " + ", ".join(changed[:10])
                                        + (f" and {len(changed) - 10} more" if len(changed) > 10 else "")
                                        + ". Do not continue from them: close_run, then open_run with resume: true "
                                          "checks every file and runs the steps with changed ones again")
            return {"result": r.value[:20000], "transcript_tail": r.output[-4000:]}

    # ------------------------------------------------------------ dispatch
    def call(self, name, args, request_id=None, progress_token=None):
        self._req.id, self._req.progress_token = request_id, progress_token
        args = dict(args or {})
        if name == "query_checkpoint":
            args["tcl_text"] = args.pop("tcl", "")
        fn = getattr(self, name, None) if name in {t["name"] for t in TOOLS} else None
        if fn is None:
            raise ToolError(f"unknown tool {name!r}")
        import inspect
        try:  # arguments the tool does not take: the caller's mistake; a TypeError inside the tool is a bug
            inspect.signature(fn).bind(**args)
        except TypeError as e:
            raise ToolError(f"bad arguments for {name}: {e}") from e
        return fn(**args)

    def handle(self, msg: dict):
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # notification
            if method == "notifications/cancelled":
                self.cancel_request((msg.get("params") or {}).get("requestId"))
            return None
        try:
            if method == "initialize":
                want = (msg.get("params") or {}).get("protocolVersion")
                return self._ok(mid, {
                    "protocolVersion": want if want in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                    "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
                    "serverInfo": {"name": "sipath", "version": "0.1"},
                    "instructions": "Physical design on a live OpenROAD. open_run -> run_step (floorplan, then "
                                    "each step with parent=<selected attempt>) -> list_attempts / get_outputs; "
                                    "run_eco from the selected head."})
            if method == "ping":
                return self._ok(mid, {})
            if method == "tools/list":
                return self._ok(mid, {"tools": tools()})
            if method in ("resources/list", "resources/read"):
                p = msg.get("params") or {}
                try:
                    out = self.resources_list() if method == "resources/list" else self.resources_read(p.get("uri"))
                except ToolError as e:
                    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32002, "message": str(e)}}
                return self._ok(mid, out)
            if method == "tools/call":
                p = msg.get("params") or {}
                try:
                    out = self.call(p.get("name"), p.get("arguments"), request_id=mid,
                                    progress_token=(p.get("_meta") or {}).get("progressToken"))
                    text = json.dumps(out, indent=1, default=str)
                    return self._ok(mid, {"content": [{"type": "text", "text": text}], "structuredContent": out,
                                          "isError": False})
                except ToolError as e:
                    return self._ok(mid, {"content": [{"type": "text", "text": str(e)}], "isError": True})
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        except Exception as e:  # internal error: report, keep serving
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"{type(e).__name__}: {e}",
                                                          "data": traceback.format_exc()[-2000:]}}

    @staticmethod
    def _ok(mid, result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}


def _mime(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return {".def": "text/plain", ".spef": "text/plain", ".rpt": "text/plain", ".txt": "text/plain",
            ".log": "text/plain", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png",
            ".odb": "application/octet-stream"}.get(ext, "application/octet-stream")


def serve(stdin=None, stdout=None):
    stdin = stdin or sys.stdin
    out = stdout or sys.stdout
    sys.stdout = sys.stderr  # stray prints must never corrupt the protocol stream
    wlock = threading.Lock()

    def send(msg):
        with wlock:
            out.write(json.dumps(msg, default=str) + "\n")
            out.flush()

    server = Server(emit=send)
    pool = ThreadPoolExecutor(max_workers=8)  # tool calls run here; this loop keeps reading

    def work(msg):
        reply = server.handle(msg)
        if reply is not None:
            send(reply)

    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse error: {e}"}})
            continue
        name = (msg.get("params") or {}).get("name")
        if msg.get("method") == "tools/call" and msg.get("id") is not None and name not in QUICK:
            pool.submit(work, msg)
        else:  # answered at once, never queued behind long calls (cancel_job must reach a busy server)
            work(msg)
    # the client is gone: its runs' work stops (tool processes and containers too) before the server exits
    with server._lock:
        server.closing = True
        running = [j for j in server.jobs.values() if j["status"] == "running" and "_campaign" in j]
    for j in running:
        server._cancel(j)
    for r in list(server.runs.values()):
        r["flow"].cancel()
    pool.shutdown(wait=True)
    for j in running:
        j["thread"].join()


# tools that answer from memory or the run's files at once
QUICK = {"tuning_results", "cancel_job", "job_status", "list_jobs", "list_attempts", "list_designs", "list_scores", "describe_step",
         "get_outputs"}


if __name__ == "__main__":
    serve()
