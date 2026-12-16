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


# Recognize file-independent statements. Unknown Tcl still runs in the tool,
# but its results cannot be reused. In particular, command names are not a
# reliable blacklist: Tcl can qualify, compute, or redefine them.
_CONSTRAINTS = set("""
    current_design create_clock create_generated_clock group_path set_clock_groups
    set_clock_latency set_clock_transition set_clock_uncertainty set_disable_timing
    set_driving_cell set_false_path set_ideal_network set_input_delay set_input_transition
    set_load set_max_capacitance set_max_delay set_max_fanout set_max_transition
    set_min_delay set_multicycle_path set_output_delay set_propagated_clock
    set_case_analysis set_clock_sense set_timing_derate set_units
""".split())
_VAR = r"\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*\})"
_LITERAL = r"[-+.\w/:*?]+"
# Braced bus selectors are data. Other brackets are command substitutions.
_BRACED = r"\{(?:[^{}\\$\[\]]|\[(?:\*|\d+(?::\d+)?)\])*\}"
_WORD = rf"(?:{_LITERAL}|{_VAR}|{_BRACED})"
# pure queries and OpenSTA's list operation on their results (delete_from_list: #161; PrimeTime's
# remove_from_collection is not an OpenSTA command)
_QUERY = (r"\[(?:::)?(?:get_ports|get_pins|get_cells|get_clocks|get_nets|get_name|all_inputs|"
          rf"all_outputs|all_clocks|all_registers|current_design|lsearch|list|delete_from_list)"
          rf"(?:[ \t]+{_WORD})*\]")
_VALUE = rf"(?:{_WORD}|{_QUERY})"
_ARGS = re.compile(rf"(?:[ \t]+{_VALUE})*")
_FOREACH = re.compile(rf"foreach\s+\w+\s+{_VALUE}\s+\{{")
_IF = re.compile(rf"if\s+\{{{_VALUE}(?:\s+(?:eq|ne|==|!=|<|>)\s+{_VALUE})?\}}\s+\{{(.*)")
_ARITH = re.compile(r"\[(?:::)?expr\s+([^\[\]{};\\]+)\]")
_SOURCE = re.compile(r'(?:::)?(?:source|read_sdc)\s+(?:\{([^{}\\]+)\}|"([^"\[\]\\]+)"|([^\s{}"\[\];\\]+))')
_BINDING = re.compile(rf'(?:::)?set\s+(\w+)\s+(?:\{{([^{{}}\\$]+)\}}|"([^"$\[\]\\]+)"|({_LITERAL}))')


def _independent(line, bindings):
    """Common SDC, pure queries and simple control statements, without executing Tcl."""
    def arithmetic(match):
        # Unbraced expr reparses its arguments. Only inline known numeric values.
        expr = _subst(match[1], bindings)
        return "0" if re.fullmatch(r"[\d.\s+*/%()-]+", expr) else match[0]

    line = _ARITH.sub(arithmetic, line).removeprefix("::")
    # Reduce nested, verified pure queries from the inside out.
    while True:
        line, count = re.subn(_QUERY, "0", line)
        if not count:
            break
    if line == "}" or _FOREACH.fullmatch(line):
        return True
    conditional = _IF.fullmatch(line)
    if conditional:
        body = conditional[1].strip()
        return not body or (body.endswith("}") and _independent(body[:-1].strip(), bindings))
    head = re.match(r"\w+", line)
    if not head:
        return False
    if head[0] in ("set", "lappend"):
        return bool(re.fullmatch(rf"(?:set|lappend)\s+\w+\s+{_VALUE}", line))
    return head[0] in _CONSTRAINTS and bool(_ARGS.fullmatch(line[head.end():]))


def _statements(text):
    """(first line number, statement) per line of ``text``, backslash continuations joined."""
    out, start, parts = [], None, []
    for n, raw in enumerate(text.split("\n"), 1):
        if start is None:
            start = n
        if raw.endswith("\\"):
            parts.append(raw[:-1])
            continue
        out.append((start, " ".join(parts + [raw])))
        start, parts = None, []
    if parts:
        out.append((start, " ".join(parts)))
    return out


def dependencies(*roots, allow_missing_roots=False, reasons: dict | None = None):
    """The files constraints scripts source (transitively), and the scripts whose
    inputs cannot be established from their text.

    Literal includes and simple unconditional path bindings are followed. Common
    SDC commands, pure queries and basic Tcl control statements are recognized.
    An unrecognized statement or computed input makes the script opaque.
    ``reasons``, when given, gets each opaque script's first such statement
    (``line N: text``) or why it could not be read.
    """
    def why(path, text):
        if reasons is not None:
            reasons.setdefault(path, text if len(text) <= 200 else text[:197] + "...")

    entries = {os.path.abspath(p) for p in roots if p}
    pending, visited, files, opaque = list(entries), set(), set(), set()
    while pending:
        path = pending.pop()
        if path in visited:
            continue
        visited.add(path)
        try:
            with open(path, encoding="utf-8") as stream:
                lines = _statements(stream.read())
        except (OSError, UnicodeError) as e:
            if not (allow_missing_roots and path in entries and not os.path.exists(path)):
                opaque.add(path)
                why(path, f"cannot be read: {e}")
            continue
        bindings = {}
        varied = set()
        straight_line = True
        for n, raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            source = _SOURCE.fullmatch(line)
            if source:
                literal, quoted, bare = source.groups()
                word = quoted or bare or ""
                # Tcl arrays and namespace variables are not local scalar bindings.
                dynamic = re.search(r"\$\w+(?:::|\()", word)
                child = literal if literal is not None else (word if dynamic else _subst(word, bindings))
                if "$" in child or not os.path.isabs(child) or os.path.normpath(child) != child:
                    opaque.add(path)
                    why(path, f"line {n}: {line} (a sourced path computed at run time)")
                else:
                    files.add(child)
                    pending.append(child)
                bindings.clear()  # the sourced script shares its caller's variables
                continue
            if not _independent(line, bindings) and not _BINDING.fullmatch(line):
                opaque.add(path)
                why(path, f"line {n}: {line}")
                bindings.clear()
                continue
            if line.removeprefix("::").startswith(("foreach ", "if ")):
                straight_line = False  # assignments inside a branch or loop may never run
                bindings.clear()
            assignment = re.match(r"(?:::)?(?:set|lappend)\s+(\w+)\s+", line)
            if straight_line and assignment:
                name = assignment[1]
                known = _BINDING.fullmatch(line)
                value = next((x for x in known.groups()[1:] if x is not None), None) if known else None
                if value is None or name in varied or (name in bindings and bindings[name] != value):
                    varied.add(name)
                    bindings.pop(name, None)
                else:
                    bindings[name] = value
    return sorted(files), sorted(opaque)


def _subst(text: str, env: dict[str, str]) -> str:
    return re.sub(r"\$\{?(\w+)\}?", lambda m: env.get(m.group(1), m.group(0)), text)


def clock_commands(text: str) -> list[str]:
    """Split top-level Tcl commands without evaluating SDC or substitutions.

    Clock discovery and period extraction must see identical command boundaries.
    Leave the conservative dependency scanner independent of this limited reader.
    """
    text = text.replace("\\\n", " ")
    commands, stack = [], []
    start, escaped, comment = 0, False, False
    for i, ch in enumerate(text):
        if comment:
            if ch == "\n":
                comment, start = False, i + 1
            continue
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif stack and ch == stack[-1]:
            stack.pop()
        elif stack and stack[-1] == "}":
            if ch == "{":
                stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif stack and stack[-1] == '"':
            continue
        elif ch in ('"', "{"):
            stack.append('"' if ch == '"' else "}")
        elif not stack and ch == "#" and not text[start:i].strip():
            comment = True
        elif not stack and ch in ";\n":
            if command := text[start:i].strip():
                commands.append(command)
            start = i + 1
    if stack or escaped:
        return []  # incomplete input cannot establish a unique port or period
    if not comment and (command := text[start:].strip()):
        commands.append(command)
    return commands


def clock_ports(path: str) -> list[str]:
    """Clock ports of the ``create_clock`` commands of an SDC file, in order, each once."""
    env: dict[str, str] = {}
    out: list[str] = []
    with open(path, errors="replace") as f:
        commands = clock_commands(f.read())
    for line in commands:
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
