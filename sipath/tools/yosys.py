"""The Yosys adapter: synthesis, lint and equivalence scripts (``sipath.synth``)."""
from __future__ import annotations

import os

from .run import ToolFailed, run_tool

VERSION = ("yosys -V", r"Yosys (\S+)")  # how the locked images are probed (sipath.tools.toolchain)


def filename(path: str) -> str:
    """One filename token in a Yosys .ys file (not shell or Tcl quoting)."""
    path = os.fspath(path)
    if any(c in path for c in '"\r\n'):
        raise ValueError(f"unsupported quote or line break in Yosys filename {path!r}")
    return f'"{path}"' if any(c.isspace() or c in "#;" for c in path) else path


def include_dir(path: str) -> str:
    """read_verilog does not unquote an attached -I argument."""
    path = os.fspath(path)
    if filename(path) == path:
        return path
    from ..fingerprint import digest
    return ".sipath-inc-" + digest(os.path.abspath(path))


def _data_links(design):
    """Yosys splits attached -D arguments at spaces even inside Verilog quotes."""
    from ..fingerprint import digest
    defines = getattr(design, "rtl_defines", {}) or {}
    values = {v for v in defines.values() if isinstance(v, str)}
    for path in (*getattr(design, "rtl_data", ()), *getattr(design, "rtl_data_dirs", ())):
        path = os.fspath(path)
        if values.intersection((path, f'"{path}"', path + "/", f'"{path}/"')) and filename(path) != path:
            yield path, ".sipath-data-" + digest(os.path.abspath(path))


def defines(design):
    aliases = {}
    for path, alias in _data_links(design):
        aliases[path] = alias
        aliases[f'"{path}"'] = f'"{alias}"'
        aliases[path + "/"] = alias + "/"
        aliases[f'"{path}/"'] = f'"{alias}/"'
    return " ".join(f"-D{k}" + (f"={aliases.get(str(v), v)}" if v not in ("", None) else "")
                    for k, v in design.rtl_defines.items())


def _needs_file_list(paths):
    return any(filename(p) != os.fspath(p) for p in paths)


def slang_sources(paths) -> str:
    # read_slang preserves literal quotes from Yosys. Its command-file
    # parser understands quoted filenames and preserves compilation order.
    if _needs_file_list(paths):
        return "-f .sipath-sources.f"
    return " ".join(map(os.fspath, paths))


def _prepare_inputs(ctx):
    design = getattr(ctx, "design", None)
    paths = getattr(design, "rtl", ())
    if paths and _needs_file_list(paths):
        with open(os.path.join(ctx.dir, ".sipath-sources.f"), "w") as stream:
            for path in paths:
                stream.write(f'"{path}"\n')

    for path, name in _data_links(design):
        link = os.path.join(ctx.dir, name)
        target = os.path.abspath(path)
        if not os.path.islink(link) or os.readlink(link) != target:
            os.symlink(target, link)

    # Keep the include root intact, including relative paths within its
    # headers. Scripts run in the attempt (or individual ABC recipe) dir.
    for path in getattr(design, "rtl_includes", ()):
        path = os.fspath(path)
        name = include_dir(path)
        if name != path:
            link = os.path.join(ctx.dir, name)
            target = os.path.abspath(path)
            if not os.path.islink(link) or os.readlink(link) != target:
                os.symlink(target, link, target_is_directory=True)


def script(ctx, path: str, log: str, out: str, timeout: float | None = None, error: type = ToolFailed) -> str:
    """Run a Yosys script quietly; Yosys's own log goes to ``log``, its output to ``out``."""
    _prepare_inputs(ctx)
    return run_tool(ctx, ["yosys", "-q", "-l", log, "-s", path], out, timeout, error=error)


def command(ctx, args: list[str], out: str, timeout: float | None = None, error: type = ToolFailed) -> str:
    """Yosys with other arguments (e.g. ``-p "help read_slang"`` to probe a front end)."""
    return run_tool(ctx, ["yosys", *args], out, timeout, error=error)
