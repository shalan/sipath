"""Extension points: steps, scores, signoff checks, harnesses, design templates
and design-file extensions, registered into the same tables the built-ins use.

A plugin is a Python module that registers what it adds when imported::

    from sipath import registry
    from sipath.params import Param

    @registry.step("fill", params=[Param("density", "float", 0.3, "target density", min=0, max=1)])
    def fill(ctx): ...

    @registry.step("my_atpg", tool=True, score="my_done")    # selected by its own score (else auto)
    def my_atpg(ctx):
        from sipath.tools.run import run_tool
        run_tool(ctx, ["atpg", "-o", ctx.path("out")], ctx.path("atpg.log"),
                 mounts=[models_dir])                       # host paths the tool reads besides the run's

    @registry.score
    def area_then_wns(m): ...

    @registry.check("local_xor")
    def xor(ctx, summary):
        return {"pass": True}

    registry.register_extension("mypkg", {"layers": schema.Field("list[str]", "fill layers")})

    @registry.supply_adapter("my_ram_supplies")
    def my_ram_supplies(req): ...          # a macro's own supply-pin geometry (sipath.powerconnect)

    @registry.report_section("Coverage")
    def coverage(run): ...                 # Markdown for the run report, or None to leave it out

It is loaded by a design file (``plugins: [mypkg.sipath_ext]``, imported
before the file is validated) or, for an installed package, through the
``sipath.plugins`` entry-point group. Registered steps get what built-in steps
have: typed parameters, ``describe_step``, the generated reference, variants,
scores and resume. A step's attempts are selected by the flow item's ``score``,
else the step's own (``score=``), else ``auto``, which knows only sipath's own
metrics: a tool step of a plugin declares one. Its tools run in the run's
image or natively; in a container they see the run's inputs, its work
directory and the PDK files sipath reads, and anything else is mounted first
(``sipath.tools.run.mount(ctx, path)`` or ``run_tool(..., mounts=[...])``). A registered signoff check runs after the built-in checks;
it returns a dict with ``pass`` (and anything else to report) and fails
signoff when it is required (``require``) and does not pass. A supply adapter
connects the supply pins of the macros that name it (``supply_adapter``) which
pdngen left off the grid, in place of the generic strap; what it draws is
checked as the generic straps are (sipath.powerconnect.SupplyRequest). A
report section adds a part to the run report after its Steps table; a step
puts a result in the run's verdict with ``ctx.outputs["checks"]``
(sipath.verdict).
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Callable

from . import params as _params
from . import scores as _scores

STEPS: dict[str, Callable] = {}  # step name -> fn(ctx); the built-ins fill it (sipath.steps), plugins add
CHECKS: dict[str, Callable] = {}  # signoff check name -> fn(ctx, summary) -> {"pass": bool, ...}
# step name -> fn(flow, attempt, cfg) -> [(params, reason)]: the next attempts an adaptive round tries, from what
# the attempt measured (e.g. its heatmaps' hotspots); [] when there is nothing to answer. The built-ins fill it.
ADAPTERS: dict[str, Callable] = {}
TUNERS: dict[str, Callable] = {}
HARNESSES: dict[str, type] = {}  # harness name -> Harness subclass
EXTENSIONS: dict[str, dict] = {}  # design-file extensions namespace -> {key: schema.Field}


@dataclass(frozen=True)
class RtlGenerator:
    step: str
    inputs: Callable
    tool_identity: Callable


RTL_GENERATORS: dict[str, RtlGenerator] = {}
TEMPLATES: dict[str, str] = {}  # design template name -> its directory (sipath.templates)
# supply adapter name -> fn(req: sipath.powerconnect.SupplyRequest) -> {"ok": bool, "why": [...], ...}: a macro's own
# hookup of a supply pin pdngen left off the grid (``supply_adapter`` on the macro)
SUPPLY_ADAPTERS: dict[str, Callable] = {}
# run report section title -> fn(run) -> Markdown or None (sipath.report: after the Steps table, in registration order)
REPORT_SECTIONS: dict[str, Callable] = {}
_LOADED: set[str] = set()
_ENTRY_POINTS_DONE = False
# What the core runs by default, named like plugins (module or module:attribute) and imported on first
# use: the core knows these names, not the code (no tool knowledge in scheduler, params, scores, registry).
BUILTIN = {"steps": "sipath.steps",  # fills STEPS
           "checkpoints": "sipath.tools.openroad.checkpoint:OpenRoadCheckpoints",  # the checkpoint store
           "eco": "sipath.eco:run_eco"}  # the ECO step Flow.eco runs
_DEFAULTS: dict[str, object] = {}


class RegistryError(ValueError):
    pass


def _builtin(key: str):
    mod, _, attr = BUILTIN[key].partition(":")
    m = importlib.import_module(mod)
    return getattr(m, attr) if attr else m


def builtin_steps() -> dict[str, Callable]:
    """The step table with the built-in steps loaded."""
    if "steps" not in _DEFAULTS:
        _DEFAULTS["steps"] = _builtin("steps")
    return STEPS


def checkpoint_store():
    """How attempts load, measure and save checkpoints (default: OpenROAD databases)."""
    if "checkpoints" not in _DEFAULTS:
        _DEFAULTS["checkpoints"] = _builtin("checkpoints")()
    return _DEFAULTS["checkpoints"]


def set_checkpoint_store(store):
    """Another checkpoint store: prepare(session, threads, started), load(session, pdk, design, parent),
    metrics(session) -> dict, save(session, path[, timeout]), path(dir, step, index)."""
    _DEFAULTS["checkpoints"] = store


def eco_runner() -> Callable:
    """The step Flow.eco runs when no fn is given (default: sipath.eco.run_eco)."""
    if "eco" not in _DEFAULTS:
        _DEFAULTS["eco"] = _builtin("eco")
    return _DEFAULTS["eco"]


def set_eco_runner(fn: Callable):
    _DEFAULTS["eco"] = fn


def register_tuner(name: str, factory: Callable):
    """factory(axes, goals, seed) returns a backend with ask(id) and tell(row)."""
    if name in ("grid", "random") or name in TUNERS:
        raise RegistryError(f"tuner {name!r} is already registered")
    TUNERS[name] = factory


def register_adapter(step: str, fn: Callable, replace: bool = False):
    """How a step proposes the next attempts of an adaptive round (``adapt`` in a design file)."""
    builtin_steps()
    if step in ADAPTERS and not replace:
        raise RegistryError(f"adapter for step {step!r} is already registered")
    ADAPTERS[step] = fn
    return fn


def adapter(step: str) -> Callable | None:
    builtin_steps()
    return ADAPTERS.get(step)


# ----------------------------------------------------------------------- steps
def register_step(name: str, fn: Callable, params=(), tool: bool | None = None, replace: bool = False,
                  requires=None, provides=None, score: str | None = None):
    """Make ``fn(ctx)`` a step called ``name`` (design files, MCP, the CLI).
    ``params``: its sipath.params.Param declarations; ``tool``: run without
    OpenROAD (the step writes outputs["checkpoint"]). ``requires``: the
    capabilities its parent chain must have (sipath.scheduler.CAPABILITIES;
    a set, or fn(params) -> set), ``provides``: those it adds. A step that
    declares neither runs unchecked, with a warning. ``score``: the score its
    attempts are selected by when the flow names none (else ``auto``, which
    knows only sipath's own metrics); a name in sipath.scores, checked when
    the step runs, so it may be registered after the step (#158)."""
    steps = builtin_steps()
    if name in steps and not replace:
        raise RegistryError(f"step {name!r} is already registered")
    if score is not None:
        if not isinstance(score, str) or not score:
            raise RegistryError(f"step {name!r}: score must be a score's name")
        fn.default_score = score
    if tool is not None:
        fn.tool = bool(tool)
    if requires is not None:
        fn.requires = requires if callable(requires) else frozenset(requires)
    if provides is not None:
        fn.provides = frozenset(provides)
    steps[name] = fn
    if not hasattr(fn, "declared_as"):  # its declarations are found by this name (registered as another, or "mod:fn")
        fn.declared_as = name
    params = list(params)
    if not getattr(fn, "tool", False):  # an OpenROAD step: threads like the built-in ones
        params += [p for p in _params.COMMON if p.name not in {q.name for q in params}]
    _params.STEP_PARAMS[name] = params
    _params.DECLARED[name] = {p.name: p for p in params}
    return fn


def step(name: str | None = None, params=(), tool: bool | None = None, requires=None, provides=None,
         score: str | None = None):
    """Decorator form of register_step (the step name defaults to the function's)."""
    def wrap(fn):
        return register_step(name or fn.__name__, fn, params, tool, requires=requires, provides=provides,
                             score=score)
    return wrap


# ---------------------------------------------------------------------- scores
def register_score(fn: Callable, name: str | None = None, replace: bool = False):
    """A named score: fn(metrics) -> comparable (higher is better) or None."""
    key = name or fn.__name__
    if key in _scores.SCORES and not replace:
        raise RegistryError(f"score {key!r} is already registered")
    _scores.SCORES[key] = fn
    return fn


def score(fn: Callable):
    return register_score(fn)


# ---------------------------------------------------------------------- checks
@dataclass(frozen=True)
class SignoffCheck:
    """A callable may serve several names, each with its own default policy."""
    fn: Callable
    required: bool

    def __call__(self, ctx, summary):
        return self.fn(ctx, summary)


def _refresh_signoff_params():
    """The signoff ``checks`` / ``require`` parameters accept the registered checks."""
    allowed = tuple(_params.SIGNOFF_CHECKS) + tuple(_params.SIGNOFF_OPTIONAL) + tuple(CHECKS)
    new = []
    for p in _params.STEP_PARAMS["signoff"]:
        if p.name == "checks":
            p = _params.Param("checks", "list[str]", tuple(_params.SIGNOFF_CHECKS) + tuple(CHECKS), p.doc,
                              choices=allowed)
        elif p.name == "require":
            req = (tuple(_params.SIGNOFF_REQUIRED) + tuple(_params.SIGNOFF_OPTIONAL)
                   + tuple(k for k, f in CHECKS.items() if getattr(f, "required", False)))
            p = _params.Param("require", "list[str]", req, p.doc, choices=allowed)
        new.append(p)
    _params.STEP_PARAMS["signoff"] = new
    _params.DECLARED["signoff"] = {p.name: p for p in new}


def register_check(name: str, fn: Callable, required: bool = False, replace: bool = False):
    """A signoff check run after the built-in ones (by default with them all;
    ``required``: its failure fails signoff unless ``require`` says otherwise)."""
    if not isinstance(name, str) or not name.strip() or _params.reserved_signoff_name(name):
        raise RegistryError(f"invalid or reserved signoff check name {name!r}")
    if (name in CHECKS or name in _params.SIGNOFF_CHECKS + _params.SIGNOFF_OPTIONAL) and not replace:
        raise RegistryError(f"signoff check {name!r} is already registered")
    CHECKS[name] = SignoffCheck(fn, bool(required))
    _refresh_signoff_params()
    return fn


def check(name: str, required: bool = False):
    def wrap(fn):
        return register_check(name, fn, required)
    return wrap


# -------------------------------------------------------------- report sections
def register_report_section(title: str, fn: Callable, replace: bool = False):
    """A part of the run report (report.md, report.html) after its Steps table, under ``## <title>``.
    ``fn(run)`` gets what the report is made from (sipath.report.collect: "workdir", "chain" = the result's
    attempts first step first, "steps", "verification", ...) and returns Markdown (tables, lists, links,
    images, bold, code) or None to leave the section out. A section that raises shows its error instead; it
    never stops the report."""
    if not isinstance(title, str) or not title.strip():
        raise RegistryError("a report section needs a title")
    if title in REPORT_SECTIONS and not replace:
        raise RegistryError(f"report section {title!r} is already registered")
    REPORT_SECTIONS[title] = fn
    return fn


def report_section(title: str):
    def wrap(fn):
        return register_report_section(title, fn)
    return wrap


# ------------------------------------------------------------------- harnesses
def register_harness(name: str, cls: type, replace: bool = False):
    """A harness (frame) a design can target with ``harness: {name: ...}``."""
    if name in HARNESSES and not replace:
        raise RegistryError(f"harness {name!r} is already registered")
    cls.name = name
    HARNESSES[name] = cls
    return cls


def harness(name: str):
    def wrap(cls):
        return register_harness(name, cls)
    return wrap


# ------------------------------------------------------------- supply adapters
def register_supply_adapter(name: str, fn: Callable, replace: bool = False):
    """A macro-specific supply hookup: ``fn(req)`` connects one supply pin (req: sipath.powerconnect.SupplyRequest)
    and returns a record with ``ok`` (and ``why`` when it fails)."""
    if name in SUPPLY_ADAPTERS and not replace:
        raise RegistryError(f"supply adapter {name!r} is already registered")
    if not callable(fn):
        raise RegistryError(f"supply adapter {name!r} is not a function")
    SUPPLY_ADAPTERS[name] = fn
    return fn


def supply_adapter(name: str):
    def wrap(fn):
        return register_supply_adapter(name, fn)
    return wrap


def resolve_supply_adapter(ref: str) -> Callable:
    """The adapter a macro names: a registered name, or ``module:function`` (imported and registered under it)."""
    if ref in SUPPLY_ADAPTERS:
        return SUPPLY_ADAPTERS[ref]
    mod, _, attr = (ref or "").partition(":")
    if not mod or not attr:
        raise RegistryError(f"supply adapter {ref!r}: not registered (known: {sorted(SUPPLY_ADAPTERS)}) "
                            "and not module:function")
    try:
        fn = getattr(importlib.import_module(mod), attr)
    except (ImportError, AttributeError) as e:
        raise RegistryError(f"supply adapter {ref!r} could not be imported: {e}") from e
    return register_supply_adapter(ref, fn)


# ------------------------------------------------------------------- templates
def register_template(name: str, directory: str, replace: bool = False):
    """A design template (a directory with template.yaml, see sipath.templates)."""
    import os
    if name in TEMPLATES and not replace:
        raise RegistryError(f"template {name!r} is already registered")
    if not os.path.isfile(os.path.join(directory, "template.yaml")):
        raise RegistryError(f"template {name!r}: no template.yaml in {directory}")
    TEMPLATES[name] = directory


# ------------------------------------------------------------------ extensions
def register_rtl_generator(namespace: str, step: str, inputs: Callable, tool_identity: Callable):
    """An extension which supplies RTL. inputs(settings, design_dir) returns material source paths.
    The step returns generated_rtl (an ordered list of Verilog paths inside its attempt)."""
    if namespace not in EXTENSIONS or namespace in RTL_GENERATORS:
        raise RegistryError(f"RTL generator requires a registered, unused extension: {namespace}")
    if step not in STEPS or "generated_rtl" not in getattr(STEPS[step], "provides", ()):
        raise RegistryError(f"{step}: RTL generator step must provide generated_rtl")
    RTL_GENERATORS[namespace] = RtlGenerator(step, inputs, tool_identity)


def rtl_generator(extensions):
    names = [name for name in (extensions or {}) if name in RTL_GENERATORS]
    if len(names) > 1:
        raise RegistryError(f"multiple RTL generators selected: {', '.join(names)}")
    return names[0] if names else None


def register_extension(namespace: str, fields: dict, replace: bool = False):
    """Keys a plugin reads from the design file's ``extensions: {namespace: {...}}``,
    as sipath.schema.Field declarations (checked like the design file's own keys)."""
    if namespace in EXTENSIONS and not replace:
        raise RegistryError(f"extension namespace {namespace!r} is already registered")
    EXTENSIONS[namespace] = dict(fields)


# --------------------------------------------------------------------- loading
def import_step(ref: str) -> str:
    """Register the step function ``module:function`` (a design file's
    ``step`` or ``fn``) under that name and return it. The function may carry
    ``params`` (sipath.params.Param list), ``tool``, ``requires`` and ``provides`` attributes."""
    if ref in builtin_steps():
        return ref
    mod, _, attr = ref.partition(":")
    if not mod or not attr:
        raise RegistryError(f"step {ref!r}: expected module:function")
    try:
        fn = getattr(importlib.import_module(mod), attr)
    except (ImportError, AttributeError) as e:
        raise RegistryError(f"step {ref!r} could not be imported: {e}") from e
    if not callable(fn):
        raise RegistryError(f"step {ref!r} is not a function")
    register_step(ref, fn, params=getattr(fn, "params", ()), tool=getattr(fn, "tool", None))
    return ref


def load_plugins(names) -> list[str]:
    """Import plugin modules (each once); entry points are loaded first."""
    load_entry_points()
    done = []
    for n in names or []:
        if n in _LOADED:
            continue
        try:
            importlib.import_module(n)
        except ImportError as e:
            raise RegistryError(f"plugin {n!r} could not be imported: {e}") from e
        _LOADED.add(n)
        done.append(n)
    return done


def load_entry_points() -> list[str]:
    """Plugins installed as packages: the ``sipath.plugins`` entry-point group
    (a module, or a callable called with no arguments). Loaded once."""
    global _ENTRY_POINTS_DONE
    if _ENTRY_POINTS_DONE:
        return []
    _ENTRY_POINTS_DONE = True
    from importlib.metadata import entry_points
    names = []
    for ep in entry_points(group="sipath.plugins"):
        obj = ep.load()
        if callable(obj) and not isinstance(obj, type):
            obj()
        names.append(ep.name)
    return names


def loaded() -> dict:
    """What plugins added (for provenance and the MCP server)."""
    steps = builtin_steps()
    builtin = {"synth", "floorplan", "macros", "physical", "place", "cts", "route_analog", "route_digital",
               "route_repair", "fill", "extract", "signoff", "views", "integrate", "ppa"}
    return {**({"tuners": sorted(TUNERS)} if TUNERS else {}), "plugins": sorted(_LOADED), "steps": sorted(set(steps) - builtin),
            "checks": sorted(CHECKS), "harnesses": sorted(HARNESSES), "extensions": sorted(EXTENSIONS),
            "templates": sorted(TEMPLATES), "supply_adapters": sorted(SUPPLY_ADAPTERS)}
