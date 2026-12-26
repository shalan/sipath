"""What a run's results depend on, as hashes, so a resume can tell a recorded
step from an obsolete one.

``inputs(design, pdk, config, provenance)`` describes the run: the resolved
design description, the content of every input file (RTL and its include
directories, netlist, SDC, floorplan DEF, macro views, extra LEF/Liberty), the
PDK description and release, the tools (image digests, binaries, native tools,
plugins and their code) and the configuration keys that change results.
By default threads and resource limits are excluded for flexible resume; this
is not a claim that physical tools are thread-invariant. Strict mode includes
execution resources and serializes attempts for stable thread allocation. ``changes(old, new)`` names what differs between two
such descriptions. ``attempt(...)`` and ``step(...)`` chain the run's digest
with a step's name, parameters, declared defaults and its parent's
fingerprint, so a change anywhere upstream reaches every step after it.
"""
from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import re
import time

# configuration keys whose value changes what a run produces (the rest: how fast, how verbose)
RESULT_CONFIG = ("image", "openroad_binary", "platform", "magic_image", "precheck_image", "native_tools",
                 "runtime", "tools_root", "placer_python")
# provenance keys that do not change results: how fast it ran, and SiPath's own version (recorded, not compared)
VOLATILE = ("threads", "cpus", "memory", "sipath", "forked_from", "floorplan_notes")
# the PDK's KLayout rule decks: what they include is an input too (sipath.decks)
DECKS = ("drc_deck", "lvs_deck", "lvs_full_deck", "density_deck")
_PREPARED = "@workdir/"  # names a file SiPath generated in the run's own directory (_prepared_identity)
_FILES: dict[tuple, str] = {}  # path and stat identity -> content hash
# A file changed within this long of being hashed can change again without its stat changing: a filesystem
# (or a bind mount into a container) with coarse timestamps gives two quick same-size writes the same size,
# mtime and ctime. Such a file is hashed again each time instead of cached (git's "racy" files, likewise).
_RACY_NS = 2_000_000_000


def _json(x) -> str:
    def conv(o):
        if dataclasses.is_dataclass(o) and not isinstance(o, type):
            return dataclasses.asdict(o)
        if isinstance(o, (set, frozenset)):
            return sorted(o, key=str)
        if isinstance(o, tuple):
            return list(o)
        return str(o)
    return json.dumps(x, sort_keys=True, default=conv)


def digest(x) -> str:
    return hashlib.sha256((x if isinstance(x, str) else _json(x)).encode()).hexdigest()[:16]


def file_hash(path: str) -> str | None:
    """sha256 of a file's content (16 hex digits), None when it is not a host file."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not os.path.isfile(path):
        return None
    key = (os.path.abspath(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    if key in _FILES:
        return _FILES[key]
    started = time.time_ns()
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    digest = h.hexdigest()[:16]
    if started - max(st.st_mtime_ns, st.st_ctime_ns) >= _RACY_NS:  # settled: its stat identifies this content
        _FILES[key] = digest
    return digest


def _include_files(dirs) -> list[str]:
    out = []
    for d in dirs or []:
        if os.path.isdir(d):
            for root, _, names in os.walk(d):
                out += [os.path.join(root, n) for n in names if n.endswith((".v", ".vh", ".sv", ".svh", ".h"))]
    return sorted(out)


# Recognize directives outside strings and comments. Read the filename as
# one token, independent of any trailing comment or other source on that line.
_RTL_TOKEN = re.compile(r'//[^\r\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|`include\b', re.S)


def _include_names(text):
    """Literal filenames, or None when the preprocessor must expand the operand."""
    text = re.sub(r"\\\r?\n", "", text)
    pending = False
    end = 0
    for tok in _RTL_TOKEN.finditer(text):
        word = tok.group()
        if pending and text[end:tok.start()].strip():
            yield None
            pending = False
        end = tok.end()
        if word.startswith("/"):
            continue
        if pending:
            yield word[1:-1] if word.startswith('"') and "\\" not in word and len(word) > 2 else None
        pending = word == "`include"
    if pending:
        yield None


_MEMORY_TOKEN = re.compile(_RTL_TOKEN.pattern + r"|\$readmem[hb]\b", re.S)
_MEMORY_ARG = re.compile(r'\s*\(\s*"([^"\\]+)"\s*,')


def _memory_names(text):
    """A literal first argument or None for an expression requiring the frontend."""
    text = re.sub(r"\\\r?\n", "", text)
    if "$readmem" not in text:
        return
    text = _RTL_TOKEN.sub(lambda m: " " if m[0].startswith("/") else m[0], text)
    for token in _MEMORY_TOKEN.finditer(text):
        if token.group().startswith("$"):
            match = _MEMORY_ARG.match(text, token.end())
            yield match[1] if match else None


def _rtl_include_files(design, *, unresolved=None, link_roots=None) -> list[str]:
    """Trace literal includes; conservatively scan roots for dynamic includes.

    Hash every matching candidate rather than assume a frontend's search order.
    Missing candidates are retained so creation of a shadowing header invalidates
    the run too. Unrelated files in an include directory are not dependencies.
    Optionally collect the directories from which file symlinks were included.
    """
    roots = list(getattr(design, "rtl_includes", ()) or ())
    sources = [*getattr(design, "rtl", ()), *getattr(design, "rtl_verilog", ()),
               *getattr(design, "rtl_blackboxes", ())]
    if not sources:
        return _include_files(roots)  # retain the gate-level compatibility behavior
    pending, seen, dependencies, source_dirs = list(sources), set(), set(), set()
    fallback = False
    while pending:
        source = os.path.abspath(pending.pop())
        # A file symlink can give the same header a different sibling
        # directory for nested includes. Resolve the directory separately
        # so a directory symlink back to an ancestor still closes a cycle.
        local = os.path.dirname(source)
        context = (os.path.realpath(source), os.path.realpath(local))
        if context in seen:
            continue
        seen.add(context)
        source_dirs.add(local)
        try:
            with open(source, errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue  # explicit input validation reports missing source files
        for memory in _memory_names(text):
            # Data is terminal, even when a ROM image contains Verilog-looking text.
            # Relative names can resolve from a tool's private working directory.
            if memory:
                dependencies.update(os.path.abspath(os.path.join(root, memory)) for root in [local, *roots])
            if unresolved is not None and (not memory or not os.path.isabs(memory) or not os.path.isfile(memory)):
                unresolved.add(source)
        for name in _include_names(text):
            if name is None:
                fallback = True
                if unresolved is not None:
                    unresolved.add(source)
                continue
            if link_roots is not None and not os.path.isabs(name) and os.path.islink(os.path.join(local, name)):
                link_roots.add(local)
            candidates = {os.path.abspath(os.path.join(root, name)) for root in [local, *roots]}
            dependencies.update(candidates)
            pending.extend(path for path in candidates if os.path.isfile(path))
    if fallback:
        # A macro can choose any filename, including a nonstandard suffix.
        # Scan all regular files rather than guess which preprocessor branch won.
        for root in set(roots) | source_dirs:
            for directory, _, names in os.walk(root):
                dependencies.update(os.path.join(directory, name) for name in names
                                    if os.path.isfile(os.path.join(directory, name)))
    return sorted(dependencies)


_CODE: dict = {}


def code_identity() -> dict:
    """SiPath's own implementation: its version and the content digest of every file the package ships but its
    tests and examples (Python and Tcl, and the data the code reads: ABC recipes, PDK descriptions, harness
    views, templates), so a resume after any of them changed does not reuse what the old ones produced."""
    if not _CODE:
        from . import __version__
        import hashlib
        root = os.path.dirname(os.path.abspath(__file__))
        h = hashlib.sha256()
        files = []
        for d, dirs, names in os.walk(root):  # not sorted(os.walk(...)): that walks it all before dirs is pruned
            dirs[:] = [x for x in dirs if x not in ("tests", "__pycache__") and
                       not (d == root and x == "examples")]  # examples are a design's inputs, hashed as such
            files += [os.path.join(d, n) for n in names if not n.endswith((".pyc", ".pyo")) and not n.startswith(".")]
        for p in sorted(files, key=lambda f: os.path.relpath(f, root)):
            h.update(os.path.relpath(p, root).encode())
            h.update((file_hash(p) or "").encode())
        _CODE.update(version=__version__, digest=h.hexdigest()[:16])
    return dict(_CODE)


def changed_prepared(recorded: dict, root: str | None) -> list[str]:
    """The files SiPath prepared in the run at ``root`` that are no longer as ``recorded`` (its ``inputs``) says."""
    return sorted(os.path.basename(name) for name, h in (recorded.get("files") or {}).items()
                  if root and name.startswith(_PREPARED) and file_hash(os.path.join(root, name[len(_PREPARED):])) != h)


def _prepared_identity(design, files, prov):
    """Give only SiPath-generated inputs a stable name across trial directories.

    Keep the live design and provenance absolute for tools. The caller passes
    private copies of the file hashes and top-level provenance for hashing.
    """
    root = prov.pop("prepared_root", None)
    if not root:
        return design
    names = {}

    def local(path):
        if (not isinstance(path, str) or not files.get(path)
                or not path.startswith(root + os.sep)
                or not os.path.realpath(path).startswith(os.path.realpath(root) + os.sep)):
            return path
        names[path] = _PREPARED + os.path.relpath(path, root)
        return names[path]

    identity = dataclasses.asdict(design)
    harness = prov.get("harness") or {}
    if harness.get("floorplan_def") == design.floorplan_def and design.floorplan_def:
        name = local(design.floorplan_def)
        identity["floorplan_def"] = name
        prov["harness"] = dict(harness, floorplan_def=name)
    models = prov.get("blackbox_models")
    if models:
        prov["blackbox_models"] = dict(models)
        for macro in identity["macros"]:
            inst, lib = macro["inst"], macro["lib"]
            if inst in models and models[inst].get("lib") == lib:
                macro["lib"] = local(lib)
                prov["blackbox_models"][inst] = dict(models[inst], lib=macro["lib"])
    for path, name in names.items():
        files[name] = files.pop(path)
    return identity


def technology(pdk, release=None, decks=()) -> str:
    """The PDK without its location, so studies from two folders or computers can be compared (#625): each file its
    description names counts by content, and a file missing here by its place in the PDK or the package.
    ``decks``: the files its rule decks include."""
    tree = (getattr(pdk, "release", None) or {}).get("tree")
    roots = {os.path.dirname(os.path.abspath(__file__)): "@sipath"}
    if tree:
        roots.update({os.path.abspath(tree): "@pdk", os.path.realpath(tree): "@pdk"})

    def portable(x):
        if isinstance(x, dict):
            return {k: portable(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [portable(v) for v in x]
        if not isinstance(x, str) or not os.path.isabs(x):
            return x
        content = file_hash(x)
        if content:
            return "@file/" + content
        for root, name in roots.items():
            if x == root or x.startswith(root + os.sep):
                return name + x[len(root):]
        return x  # only the tools see it: their image is in the run's tools

    return digest([getattr(pdk, "name", None), {k: (release or {}).get(k) for k in ("family", "version")},
                   portable(dataclasses.asdict(pdk) if dataclasses.is_dataclass(pdk) else pdk),
                   sorted(file_hash(f) or "" for f in decks)])


def inputs(design, pdk, config=None, provenance: dict | None = None, *, allow_missing_sdc=False) -> dict:
    """The run's description: {design, files, pdk, tools, config, digest}."""
    from .sdc import dependencies
    from . import decks
    sourced, opaque = dependencies(design.sdc, design.signoff_sdc, allow_missing_roots=allow_missing_sdc)
    # Host PDK files may be project overrides at stable paths. Container-only
    # views are pinned by the runner image; file_hash returns None for those.
    so = getattr(pdk, "signoff", None) or {}
    included, opaque_decks = decks.dependencies(*(so.get(k) for k in DECKS), full_lvs=so.get("lvs_full_deck"))
    unresolved = set()
    headers = _rtl_include_files(design, unresolved=unresolved)
    files = [f for f in (*design.input_files(), *headers, *sourced, *pdk.files(), *included)
             if f]
    file_hashes = {os.path.abspath(f): file_hash(f) for f in dict.fromkeys(files)}
    prov = {k: v for k, v in (provenance or {}).items() if k not in VOLATILE}
    import sys
    plugins = {}
    loaded = prov.get("plugins") if isinstance(prov.get("plugins"), dict) else {}
    for name in sorted(loaded.get("plugins") or []):  # registry.loaded(): the plugin modules by name
        f = getattr(sys.modules.get(name), "__file__", None)
        plugins[name] = file_hash(f) if f else None
    adapters = supply_adapter_code(design)
    cfg = config.to_dict() if hasattr(config, "to_dict") else dict(config or {})
    design_identity = _prepared_identity(design, file_hashes, prov)
    out = {
        "design": digest(design_identity),
        "files": file_hashes,
        "pdk": {"name": getattr(pdk, "name", None), "description": digest(pdk),
                "release": prov.get("pdk_release")},
        "tools": digest({k: v for k, v in prov.items() if k != "pdk_release"}),
        "plugin_code": plugins,
        "config": {k: cfg.get(k) for k in RESULT_CONFIG if k in cfg},
        "code": code_identity(),
    }
    if adapters:
        out["supply_adapters"] = adapters
    if unresolved:
        out["unverified_rtl"] = sorted(unresolved)
    if sourced:
        out["sourced_sdc"] = sourced
    if opaque:
        out["unverified_sdc"] = opaque
    if included:
        out["deck_includes"] = included
    if opaque_decks:
        out["unverified_decks"] = opaque_decks
    if cfg.get("strict_reproducibility"):
        out["config"].update({k: cfg.get(k) for k in
                              ("strict_reproducibility", "threads", "container_cpus", "container_memory")})
        out["execution_resources"] = {k: (provenance or {}).get(k) for k in ("threads", "cpus", "memory")}
    out["digest"] = digest({k: v for k, v in out.items() if k != "digest"})
    # For comparing runs, not for resuming one: the digest above holds the same files with their paths.
    out["pdk"]["technology"] = technology(pdk, prov.get("pdk_release"), included)
    return out


def changes(old: dict | None, new: dict) -> list[str]:
    """What differs between two run descriptions, in words (empty: nothing)."""
    if not old:
        return []
    out = []
    of, nf = old.get("files") or {}, new.get("files") or {}
    for f in sorted(set(of) | set(nf)):
        if f not in of:
            out.append(f"new input {os.path.basename(f)}")
        elif f not in nf:
            out.append(f"input no longer used: {os.path.basename(f)}")
        elif of[f] != nf[f]:
            out.append(f"{os.path.basename(f)} changed")
    if old.get("design") != new.get("design"):
        out.append("the design description changed (a design-file key or a PDK default it takes)")
    op, np_ = old.get("pdk") or {}, new.get("pdk") or {}
    if op.get("release") != np_.get("release"):
        out.append(f"PDK release {op.get('release')} -> {np_.get('release')}")
    elif op.get("description") != np_.get("description"):
        out.append("the PDK description changed")
    if old.get("tools") != new.get("tools"):
        out.append("the tools changed (image, binary or native tool versions)")
    if old.get("code") != new.get("code"):
        oc, nc = old.get("code") or {}, new.get("code") or {}
        out.append(f"SiPath's code changed ({oc.get('version')} {oc.get('digest')} -> "
                   f"{nc.get('version')} {nc.get('digest')})")
    if old.get("plugin_code") != new.get("plugin_code"):
        out.append("plugin code changed")
    if old.get("supply_adapters") != new.get("supply_adapters"):
        out.append("a macro's supply adapter changed")
    if old.get("config") != new.get("config"):
        keys = [k for k in set(old.get("config") or {}) | set(new.get("config") or {})
                if (old.get("config") or {}).get(k) != (new.get("config") or {}).get(k)]
        out.append("configuration changed: " + ", ".join(sorted(keys)))
    if not out and old.get("digest") != new.get("digest"):
        out.append("the run's inputs changed")
    return out


def attempt(run_digest: str, step: str, params: dict, parent_fp: str | None, defaults=None,
            code: str | None = None) -> str:
    """One attempt: the run, the step, its parameters and declared defaults, its parent's fingerprint, and the
    code of a step function from outside sipath (``step_code``)."""
    return digest({"run": run_digest, "step": step, "params": params, "parent": parent_fp, "defaults": defaults,
                   **({"code": code} if code else {})})


def eco_runner_code(fn) -> str:
    """Bind ECO reuse to the implementation and the policy captured by its underlying function."""
    import inspect
    code = step_code(fn)
    try:
        target = fn
        while isinstance(target, functools.partial) or hasattr(target, "__wrapped__"):
            target = target.func if isinstance(target, functools.partial) else inspect.unwrap(target)
        if not inspect.isfunction(target):
            raise TypeError("opaque ECO runner")
        return digest({"runner": code, "line": target.__code__.co_firstlineno,
                       "closure": [_bound(c.cell_contents) for c in target.__closure__ or ()],
                       "defaults": _bound(target.__defaults__), "kwdefaults": _bound(target.__kwdefaults__)})
    except (TypeError, ValueError, RecursionError):
        return "unverifiable:" + os.urandom(16).hex()


def supply_adapter_code(design) -> dict:
    """{macro inst: the code of its supply adapter} (step_code: a plugin's or module:function's file hash), for the
    macros that name one: an edited adapter draws other wiring."""
    named = {m.inst: m.supply_adapter for m in getattr(design, "macros", None) or []
             if getattr(m, "supply_adapter", None)}
    if not named:
        return {}
    from . import registry
    return {inst: step_code(registry.resolve_supply_adapter(ref)) for inst, ref in sorted(named.items())}


def step(run_digest: str, step_name: str, variants, score, parent_fp: str | None, defaults=None,
         code: str | None = None) -> str:
    """A step: the same over all its variants and the score that selects among them."""
    return digest({"run": run_digest, "step": step_name, "variants": variants, "score": score,
                   "parent": parent_fp, "defaults": defaults, **({"code": code} if code else {})})


def _bound(value):
    """Type-aware identity for plain partial arguments. Avoid opaque reprs."""
    if value is None or type(value) in (str, bool, int, float):
        return value
    if type(value) in (list, tuple):
        return [type(value).__name__, [_bound(v) for v in value]]
    if type(value) is dict:
        # Iteration order is observable, including through **kwargs.
        return ["dict", [[_bound(k), _bound(v)] for k, v in value.items()]]
    raise TypeError("opaque partial argument")


def step_code(fn, *, checker=False) -> str | None:
    """Follow wrappers and partials. Include effective bindings for registered callbacks when requested."""
    try:
        return _callable_code(fn, checker)
    except (TypeError, ValueError, RecursionError):
        # Opaque bindings or circular wrappers cannot safely match a saved result.
        return "unverifiable:" + os.urandom(16).hex()


def _callable_code(fn, checker) -> str | None:
    if isinstance(fn, functools.partial):
        return digest({"partial": _callable_code(fn.func, checker), "args": _bound(fn.args),
                       "kwargs": _bound(fn.keywords)})
    if checker:
        import inspect
        if not inspect.isfunction(fn):
            # A bound method or callable object may depend on arbitrary instance state.
            raise TypeError("opaque checker instance")
    if hasattr(fn, "__wrapped__"):
        # functools.wraps copies the target module and name onto the wrapper.
        code = getattr(fn, "__code__", None)
        if code is None:
            raise TypeError("opaque wrapper")
        module = getattr(fn, "__globals__", {}).get("__name__")
        if not module or not os.path.isfile(code.co_filename):
            raise TypeError("unknown wrapper origin")
        files = local_module_files(code.co_filename, module)
        sources = [(path, file_hash(path)) for path in files]
        if not sources or any(not h for _, h in sources):
            raise TypeError("unreadable wrapper source")

        def binding(value):
            # The decorated function has its own recursive identity below.
            return ["target"] if value is fn.__wrapped__ else ["value", _bound(value)]

        return digest({"wrapped": _callable_code(fn.__wrapped__, checker), "module": module,
                       "sources": sources, "line": code.co_firstlineno,
                       "closure": [binding(c.cell_contents) for c in fn.__closure__ or ()],
                       "defaults": [binding(v) for v in fn.__defaults__ or ()],
                       "kwdefaults": [(k, binding(v)) for k, v in (fn.__kwdefaults__ or {}).items()]})
    identity = _function_code(fn)
    if not checker:
        return identity
    # A registration module can supply policy from a different module than
    # the factory that defines this function. Source identity alone misses it.
    return digest({"function": identity, "line": fn.__code__.co_firstlineno,
                   "closure": [_bound(cell.cell_contents) for cell in fn.__closure__ or ()],
                   "defaults": _bound(fn.__defaults__), "kwdefaults": _bound(fn.__kwdefaults__)})


def _function_code(fn) -> str | None:
    """Which function a step runs, and its source: ``module:qualified_name`` (two functions of one module are two
    steps), and for a function from outside sipath (a plugin's, a design file's ``module:function``) the hash of
    its module's file, which holds the function and what it calls there. sipath's own steps: the name alone (the
    run's code identity covers their source; not its examples' and tests', which are hashed like a plugin's). None without a function."""
    import inspect
    import sys
    if fn is None:
        return None
    mod = getattr(fn, "__module__", None) or ""
    ident = f"{mod}:{getattr(fn, '__qualname__', None) or getattr(fn, '__name__', None) or type(fn).__qualname__}"
    # sipath's own code is in code_identity, but for its examples and tests (sipath.examples.plugin_example)
    if not mod or mod == "sipath" or (mod.startswith("sipath.") and mod.split(".")[1] not in ("examples", "tests")):
        return ident
    try:
        f = inspect.getsourcefile(sys.modules[mod]) or inspect.getfile(fn)
    except (KeyError, TypeError, OSError):
        f = None
    if not f:
        return ident
    files = [f] if mod.startswith("sipath.") else local_module_files(f, mod)  # sipath's examples, tests: the file
    if len(files) == 1:
        return f"{ident}@{file_hash(f)}"
    joined = hashlib.sha256("\n".join(f"{p}={file_hash(p)}" for p in files).encode()).hexdigest()[:16]
    return f"{ident}@{joined}"  # its module and the local modules it imports (#104)


def local_module_files(path: str, module: str = "") -> list[str]:
    """``path`` and the source files of the modules it imports, transitively, that are the user's own: not the
    standard library, unrelated installed packages or sipath (its code identity covers sipath, but for its examples and
    tests). Resolve ordinary imports statically, including imports inside a function (whether or not they ran
    yet); never execute a helper. Sorted, ``path`` included.

    A package's ``__init__.py`` that is only on the way to the module imported (``from . import x``, ``import
    pkg.x``) is hashed as a file without following its imports (#221): a plugin whose ``__init__`` imports every
    step module would otherwise make each step depend on all of them. A name taken from the package itself
    (``from pkg import f``, ``import pkg``) follows the ``__init__`` and what it imports."""
    import sys
    import sysconfig
    skip = {os.path.realpath(sysconfig.get_paths()[k]) + os.sep for k in ("stdlib", "platstdlib", "purelib", "platlib")}
    here = os.path.dirname(os.path.realpath(__file__))
    own = [os.path.join(here, d) + os.sep for d in ("examples", "tests")]

    # An installed plugin owns its package helpers too. Restrict this exception to
    # its package tree, never the entire site-packages directory of a single-file module.
    package = sys.modules.get(module.partition(".")[0])
    if module and not module.startswith("sipath."):
        own.extend(os.path.realpath(p) + os.sep for p in getattr(package, "__path__", ()))

    def local(f):
        r = os.path.realpath(f)
        if any(r.startswith(x) for x in own):
            return True
        return not (r.startswith(here + os.sep) or any(r.startswith(x) for x in skip))

    from importlib.machinery import PathFinder
    from functools import lru_cache

    @lru_cache(None)
    def sources(name):
        """The local source files importing ``name`` executes: (file, module name), its packages first."""
        locations, found, parts = None, [], []
        for part in name.split("."):
            parts.append(part)
            fullname = ".".join(parts)
            loaded = sys.modules.get(fullname)
            spec = getattr(loaded, "__spec__", None) or PathFinder.find_spec(fullname, locations)
            if spec is None:
                break
            origin = spec.origin
            if origin and origin.endswith(".py") and local(origin):
                found.append((os.path.realpath(origin), fullname))
            locations = spec.submodule_search_locations
            if locations is None:
                break
        return tuple(found)

    def modules(name):  # (file, module, follow its imports): only the module named itself is followed
        return [(f, m, m == name) for f, m in sources(name)]

    def resolve(entry):
        if isinstance(entry, str):  # import a.b.c
            return modules(entry)
        base, alias = entry  # from base import alias: a submodule, else a name the package itself defines
        sub = f"{base}.{alias}"
        found = modules(sub) if alias != "*" else []
        return found if found and found[-1][1] == sub else modules(base)

    hashed, followed = set(), set()
    todo = [(os.path.realpath(path), module, True)] + ([(f, m, False) for f, m, _ in modules(module)]
                                                       if module else [])
    while todo:
        f, mod, follow = todo.pop()
        hashed.add(f)
        if not follow or f in followed:
            continue
        followed.add(f)
        for entry in _imports(f, mod):
            todo.extend(resolve(entry))
    return sorted(hashed)


_IMPORTS: dict = {}  # (file, module, mtime, size): what it imports


def _imports(path: str, module: str) -> list:
    """What ``path`` (the module ``module``) imports, relative imports resolved, anywhere in the file (function
    bodies included): a module name for ``import a.b``, (base, name) for ``from base import name``."""
    import ast
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (path, module, st.st_mtime_ns, st.st_size)
    if key in _IMPORTS:
        return _IMPORTS[key]
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            tree = ast.parse(fh.read())
    except (OSError, SyntaxError, ValueError):
        return []
    pkg = module if path.endswith("__init__.py") else module.rpartition(".")[0]
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = pkg.split(".") if pkg else []
                parts = parts[:len(parts) - node.level + 1] if node.level > 1 else parts
                base = ".".join([*parts, *([base] if base else [])])
            if base:
                names += [(base, a.name) for a in node.names]
            else:  # from . import x outside a known package: x as a top-level module
                names += [a.name for a in node.names]
    _IMPORTS[key] = names
    return names
