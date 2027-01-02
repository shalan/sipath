"""Design description files (YAML or JSON) and running them.

    python3 -m sipath run path/to/design.yaml [workdir]

A design file holds the ``Design`` fields (netlist, SDC, mode, floorplan DEF or
die + pads, macros, groups, datapaths, analog nets, PDN, ...), the PDK to use
(``pdk``: a name from ``sipath/pdks`` or a file) and, optionally, the steps to
run (``flow``: a list of ``{step, fn, variants, score, parallel, ...}``, with ``adapt``, ``sweep``,
``synth_opts_sweep``, ``keep``, ``decide_at`` and ``decide_score`` where they apply; each step continues from
the previous step's selected attempt). Relative paths are
relative to the file. ``inputs.generate: module:function`` names a function
that (re)writes generated inputs before they are checked (the examples
generate their netlists); every input must exist afterwards.

Fields the file leaves out take the Design defaults, and PDK-dependent ones
(routing layers, PDN, analog rules, IO views) the PDK's.
"""
from __future__ import annotations

import importlib
import logging
import os

from . import steps as steps_mod
from .design import Datapath, Design, Group, Macro, Pad, PdnSpec, Strap, check_data_directory
from .padplan import PadRules
from .pdk import load as load_pdk, read_file
from .scheduler import BudgetExceeded, StepCancelled, StepFailed, _same, chain_problems

log = logging.getLogger("sipath")

PATH_FIELDS = ("netlist", "sdc", "signoff_sdc", "floorplan_def", "layout")
SIMPLE = ("name", "top", "mode", "pin_placement", "die", "core_margin", "analog_nets", "analog_ndr", "analog_row_blocked_layers",
          "is_core", "min_route_layer", "max_route_layer", "clock_ports", "clock_nets", "keepouts", "pad_supplies",
          "pad_kinds", "analog_supplies", "analog_supply_layers", "analog_supply_ndr", "macro_channel",
          "analog_shield", "analog_shield_net", "analog_keepaway",
          "clock_min_layer", "clock_max_layer", "routing_obstructions", "digital_ndrs", "global_routing",
          "macro_pin_clearance", "analog_guard", "layer_adjustments", "pad_masters", "pdk", "dont_use",
          "allow_excluded", "step_defaults", "rtl_defines", "rtl_parameters", "rtl_keep_hierarchy",
          "core_utilization", "aspect_ratio", "auto_blackbox",
          "plugins", "extensions", "supply_names", "harness", "harness_options", "timing_loops", "timing_loop_cuts",
          "dont_touch", "core_margins", "core_area", "row_rules", "constraint_coverage", "power_domains",
          "direct_crossings")


def default_flow(d: Design, pdk=None) -> list[dict]:
    """The reference flow, for a design file without ``flow:``: synthesis (RTL) or the netlist, floorplan,
    macros (if any), power, placement, CTS, routing, repair, then metal fill, extraction and signoff when the
    PDK has fill rules and a signoff section (a PDK without signoff decks ends at extraction). ``pdk``: the
    loaded PDK; without it, the design's PDK is loaded when that needs no
    platform tree, else fill and signoff are left out (``run`` gives the run's PDK)."""
    if pdk is None:
        from .pdk import load as load_pdk
        try:
            pdk = load_pdk(d.pdk) if isinstance(d.pdk, str) else d.pdk
        except (ValueError, OSError):  # e.g. a PDK read from the ORFS platform tree, not known yet
            pdk = None
    so = (getattr(pdk, "signoff", None) or {}) if pdk is not None else {}
    if d.layout:  # another flow's routed database: extraction and signoff judge it
        return [{"step": s} for s in ["extract"] + (["signoff"] if so else [])]
    frontend = [d.rtl_generator, "synth"] if d.rtl_generator else (["synth"] if d.rtl else [])
    chain = frontend + ["floorplan"] + (["macros"] if d.macros else []) + [
        "physical", "place", "cts", "route_analog", "route_digital", "route_repair"]
    chain += (["fill"] if so.get("fill_rules") else []) + ["extract"] + (["signoff"] if so else [])
    return [{"step": s} for s in chain]


def _path(base, p):
    """Absolute and normalized: OpenROAD may run in a container that mounts
    only the normalized directories, where an "a/../b" path cannot resolve."""
    if p is None:
        return p
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(base, p))


def _strap(s):
    return s if isinstance(s, Strap) else Strap(**s)


def _published_views(vdir, entry, overrides):
    """Bind just the fields inherited from a SiPath publication to its manifest (#315)."""
    from .fingerprint import file_hash
    manifest = os.path.join(vdir, "sipath-export.json")
    if not os.path.lexists(manifest):
        return {}  # intermediate views and external macro directories
    record = read_file(manifest)
    hashes = record.get("digests") if isinstance(record, dict) else None
    if not isinstance(hashes, dict):
        raise ValueError(f"{manifest}: missing export digests")
    files = {"macro.yaml"}
    for key in ("lef", "gds", "cdl", "verilog_pwr", "lib"):
        value = entry.get(key)
        if overrides.get(key) is None and value is not None:
            files.update(value.values() if isinstance(value, dict) else [value])
    expected = {manifest: file_hash(manifest)}
    for name in sorted(files):
        # publish() stores flat, relative names, including process aliases.
        if not name or os.path.basename(name) != name or name in (".", ".."):
            raise ValueError(f"{manifest}: invalid published view name {name!r}")
        expected[os.path.join(vdir, name)] = hashes.get(name)
    return expected


def hardened_entry(vdir: str) -> dict:
    """The macro entry of a views directory (its macro.yaml, paths relative to it)."""
    path = os.path.join(vdir, "macro.yaml")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"{vdir}: no macro.yaml (harden the macro first: python3 -m sipath harden ...)")
    macros = read_file(path).get("macros") or []
    if not isinstance(macros, list) or len(macros) != 1 or not isinstance(macros[0], dict):
        raise ValueError(f"{path}: expected one macro entry")
    entry = macros[0]
    if "signoff" in entry:
        status = entry["signoff"]
        if not isinstance(status, dict) or type(status.get("pass")) is not bool:
            raise ValueError(f"{path}: signoff must be a mapping with a Boolean pass")
        if "attempt" in status and (not isinstance(status["attempt"], str) or not status["attempt"].strip()):
            raise ValueError(f"{path}: signoff.attempt must be a nonempty string")
        for field in ("checked_by", "failures"):
            values = status.get(field, [])
            if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                raise ValueError(f"{path}: signoff.{field} must be a list of strings")
        if status["pass"] and status.get("failures"):
            raise ValueError(f"{path}: signoff.pass contradicts the recorded failures")
    return entry


def design_from_dict(data: dict, base: str) -> Design:
    from . import registry, schema
    registry.load_plugins(data.get("plugins") or [])  # they may add steps, checks, extension keys
    schema.validate(data)  # unknown keys, wrong types, missing required keys (all listed)
    from . import params
    params.check_defaults("design file", data.get("step_defaults"))
    kw = {k: data[k] for k in SIMPLE if k in data}
    generator = registry.rtl_generator(data.get("extensions"))
    if generator:
        source = registry.RTL_GENERATORS[generator]
        kw["rtl_generator"] = source.step
        kw["generator_inputs"] = [_path(base, p) for p in source.inputs(data["extensions"][generator], base)]
        if not kw["generator_inputs"]:
            raise ValueError(f"extensions.{generator}: the RTL generator declared no source files")
    if isinstance(kw.get("pdk"), str) and kw["pdk"].endswith((".yaml", ".yml", ".json")):
        kw["pdk"] = _path(base, kw["pdk"])
    for k in PATH_FIELDS:
        if k in data:
            kw[k] = _path(base, data[k])
    if "die" in kw and kw["die"] is not None:
        kw["die"] = tuple(kw["die"])
    kw["keepouts"] = [tuple(b) for b in kw.get("keepouts", [])]
    kw["extra_lefs"] = [_path(base, p) for p in data.get("extra_lefs", [])]
    kw["extra_libs"] = [_path(base, p) for p in data.get("extra_libs", [])]
    kw["rtl"] = [_path(base, p) for p in data.get("rtl", [])]
    kw["rtl_verilog"] = [_path(base, p) for p in data.get("rtl_verilog", [])]
    kw["rtl_blackboxes"] = [_path(base, p) for p in data.get("rtl_blackboxes", [])]
    kw["rtl_data"] = [_path(base, p) for p in data.get("rtl_data", [])]
    kw["rtl_data_dirs"] = []
    if data.get("rtl_defines"):
        # Keep the source dictionary portable. Only the runtime Design holds
        # absolute values. A data directory never changes the include path.
        kw["rtl_defines"] = dict(data["rtl_defines"])
        for name, spec in data["rtl_defines"].items():
            if not isinstance(spec, dict):
                continue
            kind, inputs = ("directory", kw["rtl_data_dirs"]) if "directory" in spec else ("file", kw["rtl_data"])
            path = _path(os.path.abspath(base), spec[kind])
            if kind == "directory":
                check_data_directory(path, base)
            if path not in inputs:
                inputs.append(path)
            if kind == "directory" and spec[kind].endswith("/"):
                path += "/"
            kw["rtl_defines"][name] = f'"{path}"' if spec["quoted"] else path
    kw["rtl_includes"] = [_path(base, p) for p in data.get("rtl_includes", [])]
    kw.setdefault("netlist", None)
    kw["pads"] = [Pad(**p) for p in data.get("pads", [])]
    macros = []
    for m in data.get("macros", []):
        m = dict(m)
        roots = {k: base for k in ("lef", "gds", "cdl", "verilog_pwr", "lib")}
        allow_failed = m.pop("allow_failed_signoff", False)
        if m.get("views"):  # a hardened macro: what the entry leaves out comes from its macro.yaml
            vdir = _path(base, m.pop("views"))
            got = hardened_entry(vdir)
            m["view_digests"] = _published_views(vdir, got, m)
            child = got.get("signoff")  # the child's own verdict, in views SiPath made (#101)
            if child is not None and not child["pass"]:
                what = (f"macro {m.get('inst')}: its views ({vdir}) come from a signoff that failed "
                        f"({child.get('attempt')}: {'; '.join(child.get('failures') or [])[:300]})")
                if not allow_failed:
                    raise ValueError(f"{what}; set allow_failed_signoff: true on the macro to use them anyway")
                import logging
                logging.getLogger("sipath").warning("%s: used (allow_failed_signoff)", what)
            for k in ("lef", "gds", "cdl", "verilog_pwr", "lib", "lvs", "supplies"):
                if m.get(k) is None and got.get(k) is not None:
                    m[k] = got[k]
                    roots[k] = vdir
        m["lef"] = _path(roots["lef"], m["lef"]) if m.get("lef") else ""  # sram: from the PDK (build)
        for k in ("gds", "cdl", "verilog_pwr"):
            if m.get(k):
                m[k] = _path(roots[k], m[k])
        lib, lb = m.get("lib"), roots["lib"]
        m["lib"] = {c: _path(lb, v) for c, v in lib.items()} if isinstance(lib, dict) else _path(lb, lib)
        if m.get("location") is not None:
            m["location"] = tuple(m["location"])
        if m.get("grid_stripes") is not None:
            m["grid_stripes"] = [_strap(s) for s in m["grid_stripes"]]
        if m.get("grid_connects") is not None:
            m["grid_connects"] = [tuple(c) for c in m["grid_connects"]]
        if m.get("supply_adapter"):  # after the plugins: a name they register, or module:function
            try:
                registry.resolve_supply_adapter(m["supply_adapter"])
            except registry.RegistryError as e:
                raise ValueError(f"macro {m.get('inst')}: {e}") from e
        elif m.get("supply_adapter_options"):
            raise ValueError(f"macro {m.get('inst')}: supply_adapter_options without a supply_adapter")
        macro = Macro(**m)
        macro.verify_views()
        macros.append(macro)
    kw["macros"] = macros
    kw["groups"] = [Group(**{**g, "box": tuple(g["box"]) if g.get("box") else None}) for g in data.get("groups", [])]
    kw["datapaths"] = [Datapath(**{**dp, "origin": tuple(dp["origin"])}) for dp in data.get("datapaths", [])]
    if "pdn" in data:
        p = dict(data["pdn"])
        for pair, scalar in (("ring_widths", "ring_width"), ("ring_spacings", "ring_spacing"),
                             ("ring_offsets", "ring_core_offset")):
            if pair in p and scalar in p:
                raise ValueError(f"choose pdn.{pair} or pdn.{scalar}")
        if p.get("straps") is not None:
            p["straps"] = [_strap(s) for s in p["straps"]]
        for k in ("connects", "macro_connects"):
            if p.get(k) is not None:
                p[k] = [tuple(c) for c in p[k]]
        for k in ("ring_layers", "ring_pad_layers"):
            if p.get(k) is not None:
                p[k] = tuple(p[k])
        kw["pdn"] = PdnSpec(**p)
    if data.get("pad_rules"):
        kw["pad_rules"] = PadRules(**data["pad_rules"])
    if kw.get("pad_masters", {}).get("fill"):
        kw["pad_masters"] = dict(kw["pad_masters"])
    if "clock_ports" not in data and kw.get("sdc") and os.path.isfile(kw["sdc"]):
        from .sdc import clock_ports  # the SDC's create_clock ports, when the file does not name them
        found = clock_ports(kw["sdc"])
        if found:
            kw["clock_ports"] = found
    return Design(**kw)


# explore mode drops these (signoff-grade work: the check steps too, which would judge a layout routed only
# globally, without the parasitics they read), and keeps the rest of the design's flow
EXPLORE_DROP = {"fill", "route_repair", "extract", "signoff", "views", "integrate", "precheck"}


def expand_sweep(item: dict) -> dict:
    """A synth step's ``sweep`` (an objective of sipath.recipes.SETS or a list of
    recipes) and ``synth_opts_sweep`` (front-end option sets) as variants: every
    given variant x recipe x option set, picked by ``synth_select`` unless a
    score is given; ``parallel`` defaults to 4."""
    if "sweep" not in item and "synth_opts_sweep" not in item:
        return item
    from . import recipes
    item = dict(item)
    sweep, opts = item.pop("sweep", None), item.pop("synth_opts_sweep", None)
    if isinstance(sweep, str):
        if sweep not in recipes.SETS:
            raise ValueError(f"{item['step']}: sweep {sweep!r} is not one of {sorted(recipes.SETS)} (or give a list)")
        sweep = recipes.SETS[sweep]
    base = item.get("variants") or [{}]
    recs = list(sweep) if sweep else [None]
    sets = [list(o) for o in opts] if opts else [None]
    item["variants"] = [{**b, **({"abc": r} if r else {}), **({"synth_opts": o} if o is not None else {})}
                        for b in base for r in recs for o in sets]
    item.setdefault("score", "synth_select")
    item.setdefault("parallel", 4)
    return item


EXPLORE_VIEWS = "Optimization uses only the typical corner. Stage analysis_corners selections are ignored."


def overrides_views(pdk, resolve, fn, name, variants):
    """Whether exploration overrides a corner selection for this step, including defaults."""
    return getattr(pdk, "explore_only", False) and any(
        resolve(fn, name, variant).get("analysis_corners") is not None
        for variant in variants or [{}])


def _overrides_views(pdk, items, resolve):
    return any(overrides_views(pdk, resolve, fn, name, item.get("variants")) for name, _, fn, item in items)


def explore_flow(spec: list[dict], *, root=(), notes=None) -> list[dict]:
    """A design's flow as a fast first cut at PPA (explore mode): no
    equivalence check, global routing only (PPA from its parasitics), no fill,
    post-route repair, extraction, signoff, check steps, precheck, views or integration; a ``ppa``
    step closes placed flows that stop before routing; a routing score that needs
    the detailed router's DRC count becomes ``setup_wns``. With the typical
    corner only (``build(..., explore=True)``)."""
    from .params import CHECK_STEPS
    out = []
    for item in spec:
        fn = item.get("fn", item["step"])
        if fn in EXPLORE_DROP or fn in CHECK_STEPS:
            continue
        item = dict(item)
        if fn == "synth":
            item["variants"] = [{**v, "equiv": "off"} for v in (item.get("variants") or [{}])]
        if fn == "route_digital":
            item["variants"] = [{**v, "detailed": False} for v in (item.get("variants") or [{}])]
            if item.get("score") in ("drc_then_slack", "drc_then_wns"):
                item["score"] = "setup_wns"  # global routing only: no detailed-router DRC to rank by
        out.append(item)
    def note(text):
        if notes is None:
            log.warning("explore: %s", text)
        else:
            notes.append(text)

    # A retained branch must still reach a decision. Only move a setup
    # comparison to global routing when that step is inside its interval.
    from .steps import STEPS
    ops = {i["step"]: i.get("fn", i["step"]) for i in spec}
    names = list(ops)
    kept = {i["step"] for i in out}
    for item in out:
        at = item.get("decide_at")
        if at in ops and at not in kept and item.get("decide_score") == "setup_wns":
            interval = names[names.index(item["step"]) + 1:names.index(at)]
            routes = [n for n in interval if ops[n] == "route_digital"]
            if routes:
                item["decide_at"] = routes[-1]
                note(f"{item['step']}: compare setup slack at {routes[-1]} using global routing instead of {at}")
        verify = item.get("verify_at")
        if verify in ops and verify not in kept:
            item.pop("verify_at")
            item.pop("finalists", None)
            note(f"{item['step']}: exploration skips finalist verification at {verify}")

    if not any(ops[n] in ("route_digital", "ppa") for n in kept):
        if "placed" in root or any("placed" in getattr(STEPS.get(ops[n]), "provides", ()) for n in kept):
            out.append({"step": "ppa"})
        else:
            note("Flow stops before standard-cell placement. No placement PPA estimate is available.")
    return out


def file_config(path: str) -> dict:
    """The ``config:`` section of a design file (see sipath.config)."""
    return dict(read_file(os.path.abspath(path)).get("config") or {})


def load(path: str, generate: bool = True) -> tuple[Design, list[dict]]:
    """(Design, flow steps) from a design file."""
    path = os.path.abspath(path)
    data = read_file(path)
    base = os.path.dirname(path)
    gen = (data.get("inputs") or {}).get("generate")
    if gen and generate:
        mod, fn = gen.split(":")
        getattr(importlib.import_module(mod), fn)()
    d = design_from_dict(data, base)
    if not d.pdk:
        raise ValueError(f"{path}: no 'pdk' given")
    flow = list(data.get("flow") or default_flow(d))
    for item in flow:
        if isinstance(item, dict) and item.get("step") == "chip_signoff":
            for variant in item.get("variants") or []:
                if isinstance(variant, dict) and isinstance(variant.get("profile"), str) and variant["profile"]:
                    variant["profile"] = _path(base, variant["profile"])
    return d, flow


def build(d: Design, workdir: str, runner, config=None, resume: bool = False, explore: bool = False):
    """A Flow for ``d`` on its PDK, with the runner's mounts in place. With
    ``resume`` the attempt graph in ``workdir`` is picked up (see Flow); with
    ``explore`` the sessions use the typical corner only."""
    from .config import Config
    from .scheduler import Flow
    from .tools.openroad.session import OpenRoadSession
    for root in d.rtl_data_dirs:
        check_data_directory(root, workdir)
    cfg = config or Config.load()
    pdk = load_pdk(d.pdk, runner)
    if explore and pdk.corners:
        pdk = pdk.for_exploration()
    harness_info = None
    if d.harness:  # before resolve: the harness sets supplies, PDN and floorplan
        from . import harness
        harness_info = harness.get(d.harness, d.harness_options).apply(d, pdk, os.path.abspath(workdir))
    resolve_srams(d, pdk)
    d.resolve(pdk)
    from . import blackbox
    models = blackbox.generate(d, pdk, os.path.join(os.path.abspath(workdir), "models"))  # opt-in only
    os.makedirs(workdir, exist_ok=True)  # a runner mounts only what exists: a new runs/x/y would be left out
    runner.mount(workdir, *d.rtl_data_dirs, *d.input_files(), *d.rtl_includes, *pdk.trees(), *pdk.files())
    prov = runner.provenance() if hasattr(runner, "provenance") else {}
    prov = dict(prov, sipath=sipath_identity())  # recorded; not part of the input fingerprint
    if notes := d.floorplan_notes() + d.pad_notes(pdk):
        prov["floorplan_notes"] = notes
        for note in notes:
            log.warning("%s", note)
    from . import toolchain
    release = toolchain.require_pdk(pdk, cfg)
    if release:
        prov = dict(prov, pdk_release=release)
    if models:
        prov = dict(prov, blackbox_models=models)
    if harness_info:
        prov = dict(prov, harness=harness_info)
    from . import registry
    if d.rtl_generator:
        ns = registry.rtl_generator(d.extensions)
        d.generator_tool = registry.RTL_GENERATORS[ns].tool_identity(d.extensions[ns], runner)
        prov["rtl_generator"] = d.generator_tool
    ext = registry.loaded()
    if any(ext.values()):
        prov = dict(prov, plugins=ext)
    return Flow(d, pdk, workdir, lambda w: OpenRoadSession(w, runner, timeout=cfg.command_timeout),
                runner_prefixes=runner.runner_prefixes(), config=cfg, resume=resume, provenance=prov, runner=runner)


# what a run's identity leaves out of "uncommitted changes": data and prose, not code (benchmark records are
# written while a batch of runs goes on; they would mark every later run of the batch dirty)
NOT_SOURCE = (":(exclude)bench/results", ":(exclude)*.md")


def source_diff(root: str) -> bytes:
    """The uncommitted diff of the checkout's source (NOT_SOURCE left out), as bytes: the one sipath_identity
    hashes and bench/records.py archives."""
    import subprocess
    return subprocess.run(["git", "-C", root, "diff", "HEAD", "--binary", "--", ".", *NOT_SOURCE],
                          capture_output=True, timeout=30).stdout


def sipath_identity() -> dict:
    """SiPath as it runs: its version, its code digest (fingerprint.code_identity) and, from a checkout, the git
    commit; when the source has changes, ``-dirty`` with the digest of the uncommitted diff (source_diff) and of
    each untracked file under sipath/ and bench/ (bench/records.py archives both under that digest), so the
    run's source is known."""
    import hashlib
    import subprocess
    from . import fingerprint
    code = fingerprint.code_identity()
    out = {"version": code["version"], "code_digest": code["digest"]}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def git(*args):
        return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=30)
    try:
        head = git("rev-parse", "--short=12", "HEAD")
        if head.returncode == 0:
            diff = source_diff(root)
            untracked = [p for p in git("ls-files", "--others", "--exclude-standard", "-z", "sipath", "bench").stdout
                         .split("\0") if p and not p.startswith("bench/results/")  # results are data, not source
                         and "__pycache__/" not in p and not p.endswith(".pyc")]
            out["commit"] = head.stdout.strip() + ("-dirty" if diff or untracked else "")
            if diff:
                out["diff_sha256"] = hashlib.sha256(diff).hexdigest()[:16]
            if untracked:
                out["untracked"] = {p: fingerprint.file_hash(os.path.join(root, p)) for p in sorted(untracked)}
    except (OSError, subprocess.TimeoutExpired):
        pass
    return out


def resolve_srams(d, pdk) -> None:
    """A macro that names one of the PDK's SRAMs (``sram:``) gets that SRAM's
    LEF and Liberty unless the macro gives its own."""
    for m in d.macros:
        if m.sram:
            entry = pdk.sram.get(m.sram)
            if entry is None:
                raise ValueError(f"macro {m.inst}: sram {m.sram!r} is not one of {d.pdk}'s: {sorted(pdk.sram)}")
            m.lef = m.lef or entry.get("lef", "")
            if m.lib is None:
                m.lib = entry.get("lib")


def run(path_or_design, workdir: str, runner=None, overrides: dict | None = None, flow_steps=None,
        config=None, resume: bool = False, progress=None, explore: bool = False):
    """Run every step of a design file (or a Design with ``flow_steps``); each
    step continues from the previous step's selected attempt. ``overrides``:
    step -> dict of {variants, score, parallel} replacing the file's. With
    ``resume`` steps already recorded in ``workdir`` are not run again. With
    ``explore`` the flow is a fast first cut at PPA (``explore_flow``)."""
    flow, items, cfg = prepare(path_or_design, workdir, runner, overrides, flow_steps, config, resume, progress, explore)
    return run_items(flow, items, cfg)


def prepare(path_or_design, workdir: str, runner=None, overrides: dict | None = None, flow_steps=None,
            config=None, resume: bool = False, progress=None, explore: bool = False):
    """Build and preflight the same flow as run(), before starting the scheduler.
    Callers own the live Flow and can attach cancellation before the first step."""
    from .config import Config
    from .tools.openroad.session import OpenROADNotFound, find_openroad
    if isinstance(path_or_design, Design):
        d, spec, fcfg = path_or_design, list(flow_steps or []), {}
        defaulted = not flow_steps
    else:
        d, spec = load(path_or_design)
        fcfg = file_config(path_or_design)
        defaulted = not read_file(os.path.abspath(path_or_design)).get("flow")
    cfg = config or Config.load(**fcfg)
    runner = runner or find_openroad(cfg)
    if runner is None:
        raise OpenROADNotFound(cfg)
    flow = build(d, workdir, runner, cfg, resume, explore=explore)
    if defaulted:  # the reference flow, now that the run's PDK is known (fill and signoff need its decks)
        spec = default_flow(d, flow.pdk)
    if explore:  # a first cut at PPA: see explore_flow
        spec = explore_flow(spec, root=flow.root_capabilities)
    flow.progress = progress
    items = resolve_steps(spec, overrides)
    if explore and _overrides_views(flow.pdk, items, flow._resolve):
        log.warning("explore: %s", EXPLORE_VIEWS)
    problems = chain_problems(flow.root_capabilities, [(name, fn, item.get("variants")) for name, _, fn, item in items],
                              resolve=flow._resolve, design=d, pdk=flow.pdk)  # the parameters each step will run with
    if problems:  # before any step runs
        from .scheduler import MissingPrerequisite
        raise MissingPrerequisite("the flow cannot run as listed:\n  " + "\n  ".join(problems))
    _check_fill(d, flow.pdk, items, flow._resolve)
    return flow, items, cfg


def _check_fill(d, pdk, items, resolve):
    """Apply the embedded routing ceiling to each effective variant, including aliases."""
    from .steps.finish import check_fill_layers, fill
    notes = []
    for name, _, fn, item in items:
        if fn is fill and not d.is_core:
            if pdk is None:
                notes.append(f"{name}: embedded fill layer limit unchecked (PDK unavailable)")
                continue
            for variant in item.get("variants") or [{}]:
                check_fill_layers(d, pdk, resolve(fn, name, variant).get("layers"))
    return notes


def repair_changed_nothing(outputs: dict) -> bool:
    """True when a route_repair attempt's ``post_route_repair`` record shows it sized, added or moved no cell
    (repair off with ``rounds: 0``, nothing to size, or repair_timing changing nothing): another pass from it
    would run the same repair on the same layout. False when it changed cells, or keeps no such record."""
    rec = (outputs or {}).get("post_route_repair")
    if not isinstance(rec, dict):
        return False
    return not any(r.get("resized_or_added") or r.get("moved") for r in rec.get("rounds") or [])


def drv_room(attempt, ceiling: float) -> str | None:
    """Why another driver-repair pass from ``attempt`` would not fit, or None: the cells grown again by as much as
    this pass added (cell area against its parent's) over ``ceiling`` of the core (cell area / std_util). Each
    pass sizes up about as many drivers as the last, and legalization fails above 100% (DPL-0038; gcd8 with a
    0.15 ns transition limit: 1,667, 2,300, 3,084 um2 of cells in a 3,799 um2 core, then 110.7%, #134). None
    when the areas are not recorded."""
    m = attempt.metrics or {}
    area, util = m.get("cell_area_um2"), m.get("std_util")
    before = ((getattr(attempt, "parent", None) and attempt.parent.metrics) or {}).get("cell_area_um2")
    if not area or not util or before is None:
        return None
    core = area / util
    grown = max(0.0, area - before)
    nxt = (area + grown) / core
    if nxt <= ceiling:
        return None
    left = ", ".join(f"{m[k]} {w}" for k, w in (("drv_slew", "slew"), ("drv_cap", "capacitance")) if m.get(k))
    return (f"{left} violations left; another driver-sizing pass would take the cells from {util:.0%} to about "
            f"{nxt:.0%} of the core (it added {grown:,.0f} um2; drv_max_util {ceiling:g}): the limit is not met by "
            "sizing in this core (a larger core, a looser limit, or buffering)")


def drv_passes(flow, name, fn, r, attempted_steps=None):
    """More route_repair passes (``<name>_2``, ``<name>_3``, ...; each a fresh process, the scheduler runs a step
    once) from the selection while it has slew or capacitance violations, up to ``drv_passes`` in all, when
    ``drv_sizing`` is on: legalizing sized drivers moves neighbours and their re-routed nets can cross the limit
    (aes at 10 ns: 2, then 8 on one net, then 0). Each pass runs with the first one's parameters. None follows
    a selection that ran with ``rounds: 0`` (repair off, also when a retry chose it) or whose repair changed no
    cell (#126): its violations are what a repeat would leave too. Nor one that would not fit in the core
    (``drv_room``, ``drv_max_util``, #134): the reason is recorded as the selection's ``drv_passes_stopped``."""
    p = flow._resolve(fn, name, r.selected.params)
    passes = 1
    while p.get("drv_sizing") and passes < int(p.get("drv_passes") or 1):
        m = r.selected.metrics or {}
        if not (m.get("drv_slew") or m.get("drv_cap")):
            break
        if int(p.get("rounds", 2) or 0) < 1:
            log.info("%s: post-route repair off (rounds 0): no further driver-repair pass", name)
            break
        if repair_changed_nothing(getattr(r.selected, "outputs", None)):
            log.info("%s: the repair changed no cell: no further driver-repair pass", name)
            break
        why = drv_room(r.selected, float(p.get("drv_max_util") or 0.9))
        if why:  # recorded on the attempt the flow continues from (#134)
            log.warning("%s: no further driver-repair pass: %s", name, why)
            r.selected.outputs["drv_passes_stopped"] = why
            if hasattr(flow, "save_graph"):
                flow.save_graph()
            break
        passes += 1
        log.info("%s: %s slew / %s capacitance violations left: pass %d", name, m.get("drv_slew"),
                 m.get("drv_cap"), passes)
        next_name = f"{name}_{passes}"
        if attempted_steps is not None:
            attempted_steps.add(next_name)
        r = flow.step(next_name, fn, parent=r.selected, variants=[dict(r.selected.params)])
        p = flow._resolve(fn, next_name, r.selected.params)  # a retry inside the pass may have chosen rounds 0
    return r


def _flow_step(flow, name, ref, fn, item, parent, score, keep_rounds=False):
    """A declarative step has a proposal policy independent of its baseline sweep. ``keep_rounds``: recorded rounds
    beyond the item's were asked for (MCP's adapt_step), so a resume keeps them."""
    from . import fingerprint, registry
    options = dict(item.get("adapt") or {})
    limit = options.pop("rounds", 1)
    policy = None
    if item.get("adapt"):
        propose = registry.adapter(ref)
        policy = fingerprint.digest({"step": ref, "adapter": fingerprint.step_code(propose, checker=True),
                                     "options": {**getattr(propose, "options", {}), **options}})
        score = score or "hotspots_then_wns"
    previous = flow.steps.get(name)
    if previous and previous.resumed and not previous.reused and previous.rounds:
        done = sum("attempts" in r for r in previous.rounds)
        if policy is None:
            changed = not keep_rounds
        else:
            changed = (policy != previous.rounds[0].get("policy")
                       or (isinstance(limit, int) and done > limit and not keep_rounds))
        if changed:
            flow.reset_adaptation(name)
    parallel = item.get("parallel", 1)
    run = flow.step(name, fn, parent=parent, variants=item.get("variants"), score=score, parallel=parallel)
    if policy:
        run = adapt(flow, name, ref, fn, item["adapt"], parallel)
        if run.rounds and run.rounds[0].get("policy") != policy:
            run.rounds[0]["policy"] = policy
            flow.save_graph()
    return run


def run_item(flow, name, ref, fn, item, parent, keep_rounds=False):
    """One resolved flow item from ``parent``, with all its settings but a bounded search's (SEARCH_KEYS): its
    variants, score and parallel, its adaptive rounds, and a route_repair's further driver-repair passes. Returns
    the StepRun the flow continues from: the last pass's."""
    r = _flow_step(flow, name, ref, fn, item, parent, item.get("score"), keep_rounds)
    return drv_passes(flow, name, fn, r) if ref == "route_repair" else r


def _branch_step(flow, name, ref, fn, item, suffix, parent, score, failed):
    """Step ``name`` on one bounded-search branch (``<name>@<suffix>``; the selected branch keeps the plain name).
    Its selection, or None when it failed there (recorded in ``failed``); a cancel or a budget stops the run."""
    bname = f"{name}@{suffix}" if suffix else name
    attempted_steps = {bname}
    try:
        br = _flow_step(flow, bname, ref, fn, item, parent, score)
        if ref == "route_repair":
            br = drv_passes(flow, bname, fn, br, attempted_steps)
    except (StepCancelled, BudgetExceeded):
        raise  # the run stops (resumable): not a branch that lost, and no comparison is recorded
    except StepFailed as e:
        lines = str(e).splitlines() or [type(e).__name__]
        log.warning("bounded search: branch %s ended at %s: %s", suffix or "selected", name, lines[0])
        # the step's line, and the first attempt's error under it (what failed, not only that it did)
        reason = lines[0] + (f": {lines[1].strip()}" if len(lines) > 1 else "")
        failed.append({"branch": suffix or "selected", "at": name, "reason": reason[:300],
                       # the exact executions this decision handled (a later run of the step is not them)
                       "attempts": [{"id": a.id, "finished_at": a.finished_at} for a in flow.attempts
                                    if a.step in attempted_steps and a.status == "failed"]})
        return None
    return br.selected


def _scheduled_reruns(flow, items, end):
    """Which stale obligations can wait for steps after verify_at (#316).

    A signoff profile promises only the checks required in every variant.
    A plugin step names its checks at runtime, so only count an explicit
    repeat of the same producer with the same effective parameters.
    """
    from . import params
    required, repeats = set(), []
    producers = {name: fn for name, _, fn, _ in items[:end]}
    for name, ref, fn, item in items[end:]:
        variants = item.get("variants") or [{}]
        if ref == "signoff" or ref in params.CHECK_STEPS:
            profiles = []
            for variant in variants:
                resolved = params.resolve(ref, variant, flow.pdk, flow.design)
                checks = params.CHECK_STEPS.get(ref, resolved.get("checks", ()))
                profiles.append(set(checks) & set(resolved["require"]))
            required.update(set.intersection(*profiles))
        else:
            repeats.append((fn, [flow._resolve(fn, name, v) for v in variants]))

    def scheduled(check, source, step_check):
        if not step_check:
            return check in required and "signoff" in source.outputs
        name = source.step.split("@", 1)[0]
        producer = producers.get(name)
        return any(fn is producer and all(v == flow._resolve(fn, name, source.params) for v in variants)
                   for fn, variants in repeats)
    return scheduled


def verify_branches(flow, tail, branches, ranked_at, score, verify_at, finalists, failed, checked_seconds=0.0,
                    scheduled=None):
    """#107: the branches, ranked at ``ranked_at`` by ``score``, run the ``tail`` steps (after ``ranked_at``, through
    the check step ``verify_at``) one at a time, best first; the first whose checks on its layout all pass wins
    (verdict.layout_verdict). At most ``finalists`` are verified; each is recorded passed, failed or unverified,
    with the attempt seconds spent. None passing: recorded, and the run fails.

    With ``verify_at`` at ``ranked_at`` (no tail) every branch has already run its checks: each is recorded by
    its own verdict (none is unverified) and ``checked_seconds``, what those checks took, is counted. A value
    score that no branch has at ``ranked_at`` is an objective not measured there: the search fails before a
    winner is declared, rather than ranking on nothing."""
    from . import scores as score_mod, verdict
    import time
    declined = {}
    ranked = flow.rank([a for _, a in branches], score, declined=declined)
    selector = getattr(score_mod.get(score), "selector", False)
    if not selector and all(v is None for v, _ in ranked):
        why = (f"no branch has a {score} score at {ranked_at}: the objective is not measured there; rank at a "
               "step that measures it (decide_at) or choose another decide_score")
        return flow.record_verified(verify_at, ranked_at, score, ranked,
                                    {a.id: {"outcome": "unverified", "detail": f"ineligible: no finite {score} score"}
                                     for _, a in ranked},
                                    None, failed, {"attempt_seconds": 0.0, "wall_seconds": 0.0}, reason=why)
    suffix = {id(a): s for s, a in branches}
    outcomes, winner, spent, t0 = {}, None, float(checked_seconds or 0.0), time.time()
    for n, (value, cand) in enumerate(ranked):
        ineligible = None
        if cand.id in declined:
            ineligible = f"ineligible: {score} declined at {ranked_at} ({declined[cand.id]})"
        elif not selector and value is None:
            ineligible = f"ineligible: no {score} score at {ranked_at}"
        if ineligible and tail:
            outcomes[cand.id] = {"outcome": "unverified", "detail": ineligible}
            continue
        if tail and (winner is not None or (finalists and n >= finalists)):
            outcomes[cand.id] = {"outcome": "unverified",
                                 "detail": "a better-ranked branch passed" if winner is not None else
                                           f"beyond finalists: {finalists}"}
            continue
        before = {a.id for a in flow.attempts}
        p = cand
        for name, ref, fn, item in tail:
            p = _branch_step(flow, name, ref, fn, item, suffix[id(cand)], p,
                             item.get("score"), failed)
            if p is None:
                break
        spent += sum(a.seconds or 0 for a in flow.attempts if a.id not in before and not a.resumed)
        if p is None:
            outcomes[cand.id] = {"outcome": "failed", "detail": failed[-1]["reason"]}
            continue
        try:
            v = verdict.layout_verdict(p, scheduled=scheduled)
        except ValueError as exc:
            outcomes[cand.id] = {"outcome": "failed", "checked_by": p.id, "detail": str(exc)[:200]}
            continue
        if v["pass"] and ineligible:
            # At verify_at the check already ran. Preserve its outcome without promoting the branch.
            outcomes[cand.id] = {"outcome": "passed", "checked_by": p.id, "detail": ineligible}
        elif v["pass"] and winner is None:
            outcomes[cand.id] = {"outcome": "passed", "checked_by": p.id}
            winner = p
        elif v["pass"]:  # checked before the ranking (no tail): passed, and not chosen
            outcomes[cand.id] = {"outcome": "passed", "checked_by": p.id, "detail": "a better-ranked branch passed"}
        else:
            outcomes[cand.id] = {"outcome": "failed", "checked_by": p.id,
                                 "detail": "; ".join(v["failures"])[:200] or "no signoff report"}
    reason = None
    if winner is None and declined:
        reason = f"no branch accepted by {score} at {ranked_at} passed its checks"
    if winner is None and not selector and any(v is None for v, _ in ranked):
        reason = f"no finalist with a measured {score} score at {ranked_at} passed its checks"
    return flow.record_verified(verify_at, ranked_at, score, ranked, outcomes, winner, failed,
                                {"attempt_seconds": round(spent, 1), "wall_seconds": round(time.time() - t0, 1)},
                                reason=reason)


def run_items(flow, items, cfg=None, done=None):
    """Run resolved flow items ([(name, ref, fn, item)]) on ``flow``, each from the previous selection; a step
    with ``keep`` carries its best attempts as branches (steps named <step>@<attempt>) to its ``decide_at``,
    where the winner continues (Flow.keep, Flow.decide), or, with ``verify_at``, where the branches are ranked
    and verified in that order (verify_branches). ``done`` is called with the name of each step that ended with one
    selection."""
    snapshots = getattr(cfg, "snapshots", "off") if cfg is not None else "off"
    check_search(items)
    names = [n for n, _, _, _ in items]
    # A search without a winner is replaced when it is decided again. One whose decide_at or verify_at has moved
    # since then would not be, and would keep the finished run from verifying.
    ends = {item.get(k) for *_, item in items for k in ("decide_at", "verify_at")}
    flow.decisions = [d for d in flow.decisions if d.get("complete") is not False or d["at"] in ends]
    parent, branches, decide = None, None, None  # branches: [(suffix, attempt)] while a bounded search runs
    skip_through = None  # the steps verify_branches ran on the winner's branch
    for i, (name, ref, fn, item) in enumerate(items):
        if skip_through is not None:
            if name == skip_through:
                skip_through = None
            continue
        score = item.get("score") or ("hotspots_then_wns" if item.get("adapt") else None)
        if branches is None:
            r = run_item(flow, name, ref, fn, item, parent)
            if snapshots != "off":
                snapshot(flow, r, snapshots)
            parent = r.selected
            if done:
                done(name)
            if int(item.get("keep") or 1) > 1:  # a bounded search starts here
                variants = item.get("variants") or [{}]
                base = variants.index({}) if {} in variants else 0
                # the baseline by its parameters, not its index (a resume after stale attempts renumbers)
                baseline = next((a for a in r.attempts if _same(a.params, variants[base])), None)
                kept = flow.keep(name, int(item["keep"]), baseline)
                branches, failed = [("" if a is r.selected else a.id, a) for a in kept], []
                decide = (item["decide_at"], item.get("decide_score"), item.get("verify_at"), item.get("finalists"))
            continue
        alive = []
        before = {a.id for a in flow.attempts}
        for suffix, p in branches:  # the same step on every branch; a branch that fails ends there
            sel = _branch_step(flow, name, ref, fn, item, suffix, p, score, failed)
            if sel is not None:
                alive.append((suffix, sel))
        if not alive:
            raise StepFailed(f"bounded search: every branch failed at {name}")
        branches = alive
        if name == decide[0]:
            how = decide[1] or score or getattr(fn, "default_score", None) or "auto"
            if decide[2]:
                end = names.index(decide[2]) + 1
                tail = items[i + 1:end]
                # verify_at at decide_at: the checks just ran on every branch, and their cost is the verification's
                checked = 0.0 if tail else sum(a.seconds or 0 for a in flow.attempts
                                               if a.id not in before and not a.resumed)
                parent = verify_branches(flow, tail, branches, name, how, decide[2], decide[3], failed, checked,
                                         scheduled=_scheduled_reruns(flow, items, end))
                skip_through = decide[2] if tail else None
            else:
                parent = flow.decide(name, [a for _, a in branches], how, failed=failed)
            branches, decide = None, None
    return flow


def check_search(items) -> None:
    """keep needs a decide_at that names a later step of the same flow (and no other search open); verify_at a
    check step at or after it."""
    from .params import CHECK_STEPS
    names = [n for n, _, _, _ in items]
    for i, (name, _, _, item) in enumerate(items):
        k = int(item.get("keep") or 1)
        if k < 1:
            raise ValueError(f"step {name}: keep must be >= 1")
        if k > 1:
            at = item.get("decide_at")
            if not at or at not in names[i + 1:]:
                raise ValueError(f"step {name}: keep {k} needs decide_at naming a later step of the flow "
                                 f"({', '.join(names[i + 1:]) or 'none after it'})")
            v = item.get("verify_at")
            if v is not None and (v not in names[names.index(at):] or
                                  not (items[names.index(v)][1] == "signoff" or items[names.index(v)][1] in CHECK_STEPS)):
                raise ValueError(f"step {name}: verify_at {v!r} needs a check step (signoff or a check) at or after "
                                 f"decide_at {at}")
            # The branch executor consumes the decision step and the entire
            # verification tail. It cannot open another search inside either.
            end = v or at
            for other, _, _, options in items[i + 1:names.index(end) + 1]:
                if int(options.get("keep") or 1) > 1:
                    raise ValueError(f"step {name}: another keep at {other} overlaps its search through {end}")
            if item.get("finalists") is not None and (v is None or int(item["finalists"]) < 1):
                raise ValueError(f"step {name}: finalists needs verify_at and must be >= 1")
            if item.get("finalists") is not None and v == at:  # #107
                raise ValueError(f"step {name}: finalists caps the branches checked after decide_at; with verify_at "
                                 f"at decide_at ({at}) every branch runs its checks before the ranking: decide at "
                                 "an earlier step, or drop finalists")
        elif item.get("decide_at") or item.get("decide_score") or item.get("verify_at") or item.get("finalists"):
            raise ValueError(f"step {name}: decide_at/decide_score/verify_at/finalists need keep > 1")


def resolve_steps(spec, overrides: dict | None = None) -> list[tuple]:
    """A flow list as [(name, ref, fn, item)]: each step's function found (registered, or imported by
    ``module:function``), overrides and sweeps applied, parameters checked."""
    out = []
    for item in spec:
        item = expand_sweep(dict(item, **(overrides or {}).get(item["step"], {})))
        name = item["step"]
        ref = item.get("fn", name)
        if ":" in ref:  # a step function by import path
            from . import registry
            registry.import_step(ref)
            if "fn" not in item:
                name = ref.rpartition(":")[2]  # the attempt directories take the function's name
        fn = steps_mod.STEPS.get(ref)
        if fn is None:
            raise ValueError(f"unknown step {name!r}; known: {sorted(steps_mod.STEPS)}")
        steps_mod.check_params(ref, item.get("variants"))
        out.append((name, ref, fn, item))
    from .scores import SCORES
    for name, _, fn, item in out:  # once every step's module is imported: it may register the score another one names
        for key, score in (*((k, item.get(k)) for k in ("score", "decide_score")),
                           ("default score", getattr(fn, "default_score", None))):
            if score is not None and score not in SCORES:
                raise ValueError(f"step {name}: unknown {key} {score!r}; known: {sorted(SCORES)}")
    return out


# a bounded search spans steps: whoever runs them one at a time makes the comparison
SEARCH_KEYS = ("keep", "decide_at", "decide_score", "verify_at", "finalists")


def single_steps(d, spec, flow, explore: bool = False) -> tuple[dict, list[str], list[dict], list[str]]:
    """The flow ``spec`` (None: the default one) for a caller that runs its steps one at a time, as MCP's
    ``run_step`` does: ({step: (ref, fn, item)}, the steps in order, the settings left to the caller, notes). With
    ``explore`` the items are ``explore_flow``'s; a step it leaves out keeps the file's settings, not in the order."""
    spec = spec or default_flow(d, flow.pdk)
    listed = resolve_steps(spec)
    check_search(listed)
    left = [{"step": name, "settings": {k: item[k] for k in SEARCH_KEYS if k in item}}
            for name, _, _, item in listed if any(k in item for k in SEARCH_KEYS)]
    alone = [{k: v for k, v in item.items() if k not in SEARCH_KEYS} for item in spec]
    items = {name: (ref, fn, item) for name, ref, fn, item in resolve_steps(alone)}
    order, notes = list(items), []
    if explore:
        first_cut = resolve_steps(explore_flow(alone, root=flow.root_capabilities, notes=notes))
        items.update({name: (ref, fn, item) for name, ref, fn, item in first_cut})
        order = [name for name, *_ in first_cut]
    return items, order, left, notes


def plan(path_or_design, workdir: str | None = None, config=None, flow_steps=None, explore: bool = False) -> dict:
    """What a run would do, before it runs: per step its attempts, how many run at once (parallel, parallel_cap,
    explicit threads, the memory budget with peaks recorded in ``workdir``'s graph), threads each, a signoff's
    concurrent checks and their share, recorded seconds; the budgets and the prerequisite check."""
    import json
    from .config import Config
    from .params import CHECK_STEPS, SIGNOFF_CHECKS, signoff_jobs
    if isinstance(path_or_design, Design):
        d, spec, fcfg = path_or_design, list(flow_steps or []), {}
    else:
        d, spec = load(path_or_design)
        fcfg = file_config(path_or_design)
    for root in d.rtl_data_dirs:  # as build() does
        check_data_directory(root, *([workdir] if workdir else []))
    cfg = config or Config.load(**fcfg)
    pdk = None
    try:
        pdk = load_pdk(d.pdk) if isinstance(d.pdk, str) else d.pdk
    except (ValueError, OSError):  # a PDK read from the image's platform tree: no default-flow decks here
        pass
    if not spec:
        spec = default_flow(d, pdk)
    notes = d.floorplan_notes() + d.pad_notes(pdk)
    if explore:
        if pdk is not None and pdk.corners:
            pdk = pdk.for_exploration()
        spec = explore_flow(spec, root=d.root_capabilities(), notes=notes)
    recorded = {}
    gpath = os.path.join(workdir, "graph.json") if workdir else None
    if gpath and os.path.isfile(gpath):
        with open(gpath) as f:
            for a in json.load(f).get("attempts", []):
                r = recorded.setdefault(a["step"], {"mem": [], "sec": []})
                if isinstance((a.get("metrics") or {}).get("mem_peak_mb"), (int, float)):
                    r["mem"].append(a["metrics"]["mem_peak_mb"])
                if a.get("seconds"):
                    r["sec"].append(a["seconds"])
    from .scheduler import resolve_step_params
    if pdk is not None:
        d.resolve(pdk)  # the design's unset fields and step defaults as the run will have them
        from .params import resolve_defaults
        resolve_defaults(pdk, d)

    def resolve(fn, name, v):  # the resolution execution uses (Flow._resolve), on this PDK and design
        return resolve_step_params(fn, name, v, pdk, d)
    cores = max(1, int(cfg.threads))
    rows, total = [], 0
    groups = len(((getattr(pdk, "signoff", None) or {}).get("drc_groups")) or [])
    branches, until = 1, None  # a bounded search: the steps up to its decide_at run once per branch
    verify, verify_until = None, None  # and with verify_at, those after it up to verify_at once per finalist (at most)
    # what the run would refuse at its start: a parameter it does not take, an input file that is not there
    missing = [f for f in dict.fromkeys(d.input_files()) if f and not os.path.isfile(f)]
    try:  # a harness sets layers and supplies when the run starts: only the rules that do not depend on them
        refused = d.problems(None if d.harness else pdk)
    except ValueError as e:
        refused = [str(e)]
    refused += [f"input file missing: {f}" for f in missing]
    try:
        items = resolve_steps(spec)
        check_search(items)
        if explore and _overrides_views(pdk, items, resolve):
            notes.append(EXPLORE_VIEWS)
        notes.extend(_check_fill(d, pdk, items, resolve))
    except ValueError as e:
        return {"design": d.name, "steps": [], "attempts": 0, "notes": notes,
                "budget": {k: getattr(cfg, k) for k in ("threads", "parallel_cap", "budget_s", "step_budget_s",
                                                        "max_attempts", "memory_gb")},
                "problems": [str(e), *refused]}
    for name, ref, fn, item in items:
        variants = item.get("variants") or [{}]
        total += len(variants) * branches
        at_once, why = max(1, min(len(variants), cfg.cap(item.get("parallel", 1)))), []
        explicit = [int(x) for x in (resolve(fn, name, v).get("threads") for v in variants) if x]  # as admitted
        if explicit and at_once * max(explicit) > cores:
            at_once, _ = max(1, cores // max(explicit)), why.append(f"{max(explicit)} threads each")
        mem = max(recorded.get(name, {}).get("mem") or [0]) or None
        if cfg.memory_gb and mem and at_once > max(1, int(cfg.memory_gb * 1024 // mem)):
            at_once, _ = max(1, int(cfg.memory_gb * 1024 // mem)), why.append(f"{mem:.0f} MB each")
        each = max(explicit) if explicit else max(1, cores // at_once)
        row = {"step": name, "attempts": len(variants) * branches, "at_once": at_once, "threads_each": each,
               "cores": at_once * each, **({"limited_by": why} if why else {}),
               **({"branches": branches} if branches > 1 else {})}
        if name == verify_until:
            row["verifies"] = True
            branches, verify_until = 1, None
        if name == until:
            row["decides"] = True
            if verify and verify[0] != name:  # the finalists, one at a time, may each run to verify_at
                branches, verify_until = min(branches, int(verify[1] or branches)), verify[0]
                row["finalists"] = branches
            else:
                if verify:
                    row["verifies"] = True
                branches = 1
            until, verify = None, None
        if int(item.get("keep") or 1) > 1:  # the baseline may join the best keep: up to keep + 1 branches
            branches, until = min(len(variants), int(item["keep"]) + 1), item.get("decide_at")
            verify = (item["verify_at"], item.get("finalists")) if item.get("verify_at") else None
        if ref == "signoff" or ref in CHECK_STEPS:  # concurrent checks share the attempt's threads
            profiles = []
            for variant in variants:
                resolved = resolve(fn, name, variant or {})
                jobs = signoff_jobs(CHECK_STEPS.get(ref, resolved.get("checks", SIGNOFF_CHECKS)))
                threads = int(resolved.get("threads") or each)
                profiles.append({"concurrent_checks": jobs, "threads_per_check": max(1, threads // max(1, len(jobs)))})
            row["concurrent_checks"] = list(dict.fromkeys(j for p in profiles for j in p["concurrent_checks"]))
            row["threads_per_check"] = min(p["threads_per_check"] for p in profiles)
            if any(p != profiles[0] for p in profiles):
                row["check_variants"] = profiles
            if "drc" in row["concurrent_checks"] and groups > 1:
                row["drc_groups"] = groups
        if name in recorded and recorded[name]["sec"]:
            row["recorded_seconds"] = round(max(recorded[name]["sec"]), 1)
        if mem:
            row["recorded_peak_mb"] = mem
        rows.append(row)
    root = d.root_capabilities()
    problems = chain_problems(root, [(n, f, i.get("variants")) for n, _, f, i in items],
                              resolve=resolve, design=d, pdk=pdk)
    problems += refused
    budget = {k: getattr(cfg, k) for k in ("threads", "parallel_cap", "budget_s", "step_budget_s", "max_attempts",
                                           "memory_gb")}
    if cfg.max_attempts and total > cfg.max_attempts:
        notes.append(f"{total} attempts planned, max_attempts {cfg.max_attempts}: the last ones will not start")
    secs = sum(r.get("recorded_seconds", 0) for r in rows)
    if cfg.budget_s and secs > cfg.budget_s:
        notes.append(f"the recorded steps took {secs:.0f} s, more than budget_s {cfg.budget_s:g}")
    return {"design": d.name, "steps": rows, "attempts": total, "budget": budget, "problems": problems, "notes": notes}


def plan_text(p: dict) -> str:
    out = [f"plan for {p['design']}: {p['attempts']} attempts; cores {p['budget']['threads']}"
           + "".join(f", {k} {v:g}" for k, v in p["budget"].items() if k != "threads" and v)]
    out.append(f"{'step':<16}{'attempts':>9}{'at once':>9}{'threads':>9}{'cores':>7}  notes")
    for r in p["steps"]:
        extra = []
        if r.get("check_variants"):
            for i, profile in enumerate(r["check_variants"]):
                jobs = ", ".join(profile["concurrent_checks"]) or "no parallel checks"
                extra.append(f"variant {i} ({jobs}), {profile['threads_per_check']} threads each")
        elif r.get("concurrent_checks"):
            extra.append(f"{len(r['concurrent_checks'])} checks at once ({', '.join(r['concurrent_checks'])}), "
                         f"{r['threads_per_check']} threads each" + (f", DRC in {r['drc_groups']} groups"
                                                                    if r.get("drc_groups") else ""))
        if r.get("branches"):
            extra.append(f"on up to {r['branches']} branches" + ("; decides here" if r.get("decides") else ""))
        if r.get("limited_by"):
            extra.append("limited by " + ", ".join(r["limited_by"]))
        if r.get("recorded_seconds"):
            extra.append(f"took {r['recorded_seconds']} s before")
        if r.get("recorded_peak_mb"):
            extra.append(f"peak {r['recorded_peak_mb']:.0f} MB")
        out.append(f"{r['step']:<16}{r['attempts']:>9}{r['at_once']:>9}{r['threads_each']:>9}{r['cores']:>7}  "
                   + "; ".join(extra))
    out += [f"problem: {x}" for x in p["problems"]] + [f"note: {x}" for x in p["notes"]]
    return "\n".join(out)


def flow_problems(d: Design, spec, pdk=None) -> list[str]:
    """Admission checks for the resolved flow, including search and fill constraints."""
    from .scheduler import resolve_step_params
    if pdk is None:
        try:
            pdk = load_pdk(d.pdk) if isinstance(d.pdk, str) else d.pdk
        except (ValueError, OSError):
            pass  # a runner-only PDK may not be available for offline validation
    if pdk is not None:
        d.resolve(pdk)

    def resolve(fn, name, variant):
        return resolve_step_params(fn, name, variant, pdk, d)
    try:
        from .params import resolve_defaults
        resolve_defaults(pdk, d)
        items = resolve_steps(spec)
        check_search(items)
        _check_fill(d, pdk, items, resolve)
        return chain_problems(d.root_capabilities(), [(n, f, i.get("variants")) for n, _, f, i in items],
                              resolve=resolve, design=d, pdk=pdk)
    except ValueError as exc:
        return [str(exc)]


def snapshot(flow, run, which: str = "selected") -> list[str]:
    """Layout pictures of a step just run (config ``snapshots``): its selected attempt, or every finished one
    (``all``), as ``<workdir>/_pictures/<attempt>.png`` (the run report shows them in flow order). A step whose
    checkpoint is not a layout (synthesis) has none; a render that fails is logged, never fatal."""
    import logging
    from .viz import render
    out = []
    atts = [run.selected] if which == "selected" else [a for a in run.attempts if a.status in ("selected", "rejected")]
    for a in atts:
        if a is None or not str(a.checkpoint or "").endswith(".odb"):
            continue
        png = os.path.join(flow.workdir, "_pictures", f"{a.id}.png")
        if os.path.isfile(png) and os.path.getmtime(png) >= os.path.getmtime(a.checkpoint):
            out.append(png)  # resumed: already drawn
            continue
        try:
            os.makedirs(os.path.dirname(png), exist_ok=True)
            render(a.checkpoint, png, flow.runner)
            out.append(png)
        except Exception as e:  # a picture never fails the run
            logging.getLogger("sipath").warning("snapshot of %s not written: %s", a.id, e)
    if out:
        flow.save_graph()  # the report picks up the new pictures
    return out


def adapt(flow, name: str, ref: str, fn, cfg: dict, parallel: int = 1, start: int = 0):
    """Adaptive rounds of step ``name`` (function ``ref``): ``cfg`` = {rounds: N, ...adapter options}. Each round
    asks the step's adapter (registry.adapter) for new attempts from the selected one, runs those not tried yet
    (Flow.extend) and selects again over all. Stops after N rounds, when the adapter proposes nothing (nothing
    hot) or nothing new, or when no proposal beat the selection; the reason is recorded (resume replays it).
    ``start``: the step's rounds before this call (an agent's further rounds count, and stop, from there)."""
    from . import registry
    cfg = dict(cfg or {})
    rounds = cfg.pop("rounds", 1)
    if not isinstance(rounds, int) or isinstance(rounds, bool) or rounds < 1:
        raise ValueError(f"{name}.adapt.rounds must be an integer >= 1, not {rounds!r}")
    propose = registry.adapter(ref)
    if propose is None:
        raise ValueError(f"step {ref!r} has no adapter: adapt is available for {sorted(registry.ADAPTERS)}")
    unknown = set(cfg) - set(getattr(propose, "options", cfg))
    if unknown:
        raise ValueError(f"{name}.adapt: unknown option(s) {sorted(unknown)}; "
                         f"known: rounds, {', '.join(sorted(getattr(propose, 'options', {})))}")
    run = flow.steps[name]
    while not any("stopped" in x for x in run.rounds[start:]) and len(run.rounds) < rounds:
        props = propose(flow, run.selected, cfg)
        fresh = [(p, why) for p, why in props if not any(a.status != "stale" and _same(p, a.params)
                                                        for a in run.attempts)]
        if not fresh:
            run = flow.stop_rounds(name, "nothing hot to answer" if not props else "no new parameters to try")
            break
        steps_mod.check_params(ref, [p for p, _ in fresh])
        run = flow.extend(name, fn, [p for p, _ in fresh], [{"from": run.selected.id, "reason": w} for _, w in fresh],
                          parallel)
        if run.rounds[-1]["selected"] == run.rounds[-1]["from"]:
            run = flow.stop_rounds(name, "no proposal scored better than the selection")
            break
    return run


def harden(path: str, outdir: str, workdir: str | None = None, runner=None, config=None,
           resume: bool = False) -> str:
    """Run a design file through signoff and the views step and copy its
    hardened views (LEF, Liberty per corner, GDS, CDL, SPEF, netlists,
    macro.yaml) to ``outdir``; a parent lists the macro with ``views: outdir``."""
    from .config import Config
    from . import macro_export, verdict
    from .scheduler import StepFailed
    d, spec = load(path)
    names = [s["step"] for s in spec]
    if "signoff" not in names:
        spec.append({"step": "signoff"})
        names.append("signoff")
    # the views published are made last, from the final layout: a flow that goes on after its views step
    # (fill, another signoff) has that step moved to its end (views change nothing, so nothing else moves) (#94)
    at = [i for i, x in enumerate(spec) if x["step"] == "views" or x.get("fn") == "views"]
    spec.append(spec.pop(at[-1]) if at else {"step": "views"})
    views_step = spec[-1]["step"]
    wd = workdir or os.path.join(os.getcwd(), "runs", d.name + "_harden")
    cfg = config or Config.load(**file_config(path))
    flow = run(d, wd, runner=runner, flow_steps=spec, config=cfg, resume=resume)
    try:
        status = flow.verification()
        if verdict.exit_code(status) or any(c["required"] and c["status"] == "stale" for c in status["checks"].values()):
            raise StepFailed("cannot export macro: " + verdict.line(status))
        views = flow.result(views_step)
        if views is None:
            raise StepFailed("the selected run has no hardened views")
        if flow.head is not None and flow.head.id != views.id:
            raise StepFailed(f"the views ({views.id}) are not the selected head ({flow.head.id})")
        # the GDS and signoff report the views were made from: the attempt that wrote the GDS (#94, #99)
        signed, passed = verdict.layout_source(views.parent)
        if signed is None or not signed.outputs.get("signoff"):
            raise StepFailed("cannot export macro without its child signoff evidence")
        if passed:
            raise StepFailed(f"the layout may have changed after its signoff ({signed.id}) in {passed}")
        report = signed.outputs["signoff"]
        try:
            evidence = verdict.signoff_evidence(signed.outputs, signed.metrics)
            verdict.views_evidence(views.outputs)
            from .scheduler import artifacts_changed
            whole = verdict.layout_verdict(views.parent)
            producers = {signed.id, views.id, *whole["by_check"].values()}
            a = views
            while a is not None and producers:
                if a.id in producers:
                    damaged = artifacts_changed(a)
                    if damaged:
                        raise ValueError(damaged)
                    producers.remove(a.id)
                a = a.parent
        except ValueError as e:
            raise StepFailed(f"cannot export macro: {e}") from e
        if not evidence or evidence.get("pass") is not True:
            raise StepFailed(f"cannot export macro with failed signoff in {report}")
        if not whole["pass"]:
            raise StepFailed(f"cannot export macro: signoff of this layout failed: {whole['failures']}")
        flow.verify_active_inputs(views, publishing=True)
        macro_export.publish(views.outputs["views"], outdir, report, signed.id)
    finally:
        flow.close()
    return outdir
