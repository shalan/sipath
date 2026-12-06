"""SDC read without a tool: the clock ports a constraints file defines.

``clock_ports(path)`` returns the ports of its ``create_clock ... [get_ports X]``
commands, following simple ``set name value`` variables (ORFS writes
``set clk_port_name clk`` ... ``create_clock ... $clk_port``). Virtual clocks
(no port) are left out. Anything it cannot resolve gives no port, never a guess.
"""
from __future__ import annotations

import os
import re

_SET = re.compile(r"^\s*set\s+(\w+)\s+(.+?)\s*$")
_PORTS = re.compile(r"get_ports\s+(?:-\w+\s+)*(\{[^}]*\}|\"[^\"]*\"|[^\]\s]+)")  # options (-quiet) first


# What makes a constraints script depend on more than its own text. The script's
# Tcl (variables, expr, foreach, if, procs, design queries) is deterministic given
# its text and the design; these commands, in command position, reach outside it.
_EXTERNAL = re.compile(r"(?:^|[\[;{]|\bthen\b|\belse\b)\s*(?:open|glob|exec|file|load|package|pwd|cd|eval|uplevel|"
                       r"subst|interp|socket|chan|gets|read|info\s+script|source|read_sdc)\b")
_ENV = re.compile(r"(?:::|\$)env\b|\$\{?::env")  # the process environment, read or written
_SOURCE = re.compile(r'(?:source|read_sdc)\s+(?:\{([^{}\\]+)\}|"([^"\[\]\\]+)"|([^\s{}"\[\];]+))')


def _source_path(word: str, env: dict[str, str]) -> str | None:
    """A sourced file's absolute path, from a literal or from variables this
    script set to literals; None when it is computed or relative."""
    path = _subst(word, env)
    if "$" in path or "[" in path or not os.path.isabs(path) or os.path.normpath(path) != path:
        return None
    return path


def dependencies(*roots, allow_missing_roots=False):
    """The files constraints scripts source (transitively), and the scripts whose
    inputs cannot be established from their text.

    ``source`` / ``read_sdc`` of a literal absolute path, or of one built from
    variables the script set to literals (``set dir /x``, ``source $dir/c.sdc``),
    is followed. Variables, ``expr``, ``foreach``, ``if`` and design queries are
    deterministic and do not count. A script is opaque when it reads the
    environment (``$::env``), files or processes (``open``, ``glob``, ``exec``,
    ``file``, ...), evaluates built strings (``eval``, ``subst``, ``uplevel``), or
    sources a path that is relative (the tool's working directory varies by
    attempt), computed, or inside a loop or condition.
    """
    entries = {os.path.abspath(p) for p in roots if p}
    pending, visited, files, opaque = list(entries), set(), set(), set()
    while pending:
        path = pending.pop()
        if path in visited:
            continue
        visited.add(path)
        try:
            with open(path, encoding="utf-8") as stream:
                lines = stream.read().replace("\\\n", " ").split("\n")
        except (OSError, UnicodeError):
            if not (allow_missing_roots and path in entries and not os.path.exists(path)):
                opaque.add(path)
            continue
        env: dict[str, str] = {}
        varied: set[str] = set()
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if _ENV.search(line):
                opaque.add(path)
                continue
            m = _SET.match(line)
            if m:
                value = m.group(2).strip()
                if len(value) > 1 and value[0] + value[-1] in ("{}", '""'):
                    value = value[1:-1]
                value, name = _subst(value, env), m.group(1)
                if "[" in value or "$" in value or name in varied or env.get(name, value) != value:
                    env.pop(name, None)  # computed, or set twice (branches, loops): a path built from it
                    varied.add(name)     # is not followed
                else:
                    env[name] = value
            source = _SOURCE.fullmatch(line)
            if source:
                child = _source_path(next(w for w in source.groups() if w is not None), env)
                if child:
                    files.add(child)
                    pending.append(child)
                else:
                    opaque.add(path)
                continue
            if _EXTERNAL.search(line):
                opaque.add(path)
    return sorted(files), sorted(opaque)


def _subst(text: str, env: dict[str, str]) -> str:
    return re.sub(r"\$\{?(\w+)\}?", lambda m: env.get(m.group(1), m.group(0)), text)


def clock_ports(path: str) -> list[str]:
    """Clock ports of the ``create_clock`` commands of an SDC file, in order, each once."""
    env: dict[str, str] = {}
    out: list[str] = []
    with open(path, errors="replace") as f:
        text = f.read().replace("\\\n", " ")  # continued lines
    for line in text.splitlines():
        line = line.split("#", 1)[0] if not line.lstrip().startswith("#") else ""
        m = _SET.match(line)
        if m:
            env[m.group(1)] = _subst(m.group(2), env).strip()
            continue
        if not re.match(r"^\s*create_clock\b", line):
            continue
        for p in _PORTS.findall(_subst(line, env)):
            for name in p.strip("{}\"").split():
                if not name.startswith("$") and name not in out:
                    out.append(name)
    return out
