"""SDC read without a tool: the clock ports a constraints file defines.

``clock_ports(path)`` returns literal ports and port collections from ``create_clock``
commands, following simple ``set name value`` variables (ORFS writes
``set clk_port_name clk`` ... ``create_clock ... $clk_port``). Virtual clocks
(no port) are left out. Anything it cannot resolve gives no port, never a guess.
"""
from __future__ import annotations

import os
import re

_SET = re.compile(r"^\s*set\s+(\w+)\s+(.+?)\s*$")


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
            if re.match(r"(?:::)?(?:foreach|if)\s", line):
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


_SCALAR = re.compile(r"\$\{?(\w+)\}?")


def _subst(text: str, env: dict[str, str]) -> str:
    return _SCALAR.sub(lambda m: env.get(m.group(1), m.group(0)), text)


def _split_tcl(text: str, *, words=False) -> list[str]:
    """Split a script into commands or a single command into its top-level words."""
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
        elif not stack and not words and ch == "#" and not text[start:i].strip():
            comment = True
        elif not stack and (ch.isspace() if words else ch in ";\n"):
            if command := text[start:i].strip():
                commands.append(command)
            start = i + 1
    if stack or escaped:
        return []  # incomplete input cannot establish a unique port or period
    if not comment and (command := text[start:].strip()):
        commands.append(command)
    return commands


def clock_commands(text: str) -> list[str]:
    """Split at command boundaries without executing Tcl or its substitutions."""
    return _split_tcl(text)


def _clock_values(text, env):
    """Substitute simple bindings in one word, retaining distinct alternatives in source order."""
    if "$" not in text:
        return (text,)
    names = {key for key in _SCALAR.findall(text) if key in env}
    fixed = {key: env[key][0] for key in names if len(env[key]) == 1}
    varying = names - fixed.keys()
    if len(varying) != 1:
        # Combining two varying names could invent ports from mutually exclusive branches.
        return (_subst(text, fixed),)
    key = varying.pop()
    return tuple(_subst(text, {**fixed, key: value}) for value in env[key])


def clock_arguments(line):
    """Return the top-level period operand and source words. An empty source list is virtual."""
    words = iter(_split_tcl(line, words=True)[1:])
    period, sources = None, []
    options = ("-add", "-name", "-period", "-waveform", "-comment")
    for word in words:
        if not word.startswith("-"):
            sources.append(word)
            continue
        # OpenSTA accepts unique option prefixes, including -per and -wave.
        matches = [option for option in options if option.startswith(word)]
        if len(matches) != 1:
            return None, []  # unknown or ambiguous option arity
        option = matches[0]
        if option == "-add":
            continue
        operand = next(words, None)
        if operand is None:
            return None, []
        if option == "-period":
            if period is not None:
                return None, []
            period = operand
    return period, sources


def clock_targets(line, env, *, bare=False, last=False):
    yield from source_ports(clock_arguments(line)[1], env, bare=bare, last=last)


def _literal_ports(value, bare):
    """Read whole source words. Never treat a fragment of a Tcl command as a pin."""
    if value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    if value.startswith("[") and value.endswith("]"):
        words = _split_tcl(value[1:-1], words=True)
        if not words:
            return []
        command, args = words[0].removeprefix("::"), words[1:]
        if command == "get_ports":
            while args and args[0] in ("-quiet", "-nocase"):
                args = args[1:]
            return _literal_ports(args[0], True) if len(args) == 1 else []
        if command == "list" and bare:
            ports = [_literal_ports(arg, True) for arg in args]
            return [p for group in ports for p in group] if all(ports) else []
        return []
    if not bare:
        return []
    if value.startswith("{") and value.endswith("}"):
        value = value[1:-1]
    names = value.split()
    return names if all(re.fullmatch(r"[\w.:/][\w.:/-]*(?:\[\d+\])*", n) for n in names) else []


def source_ports(words, env, *, bare=False, last=False):
    """Expand each target separately. A single create_clock can name several possible ports; ``last`` takes the
    alternative assigned last in the file that has no unresolved variable."""
    for word in words:
        values = _clock_values(word, env)
        if last:
            values = [value for value in values if "$" not in value][-1:]
        for value in values:
            yield from _literal_ports(value, bare)


def _if_bodies(words):
    """Yield only scripts, including the unchanged path when there is no else."""
    # if expression ?then? body ?elseif expression ?then? body ...? ?else? ?body?
    i = 0
    while i < len(words) and words[i] in ("if", "elseif"):
        i += 2  # skip the condition
        if i < len(words) and words[i] == "then":
            i += 1
        if i >= len(words) or not words[i].startswith("{"):
            yield ""  # unsupported body: keep walking the enclosing script
            return
        yield words[i][1:-1]
        i += 1
    if i < len(words) and words[i] == "else":
        i += 1
    if i == len(words) - 1 and words[i].startswith("{"):
        yield words[i][1:-1]
    else:
        yield ""


def _clock_branches(branches, env, first_only, order):
    """Join the bindings of just the paths that reach the next command."""
    exits = []
    for body, local in branches:
        if not (yield from _walk_clocks(body, local, first_only, order)):
            exits.append(local)
    if not exits:
        return True
    # A missing binding contributes no literal (e.g. a guarded default).
    # An explicit dynamic assignment remains an unresolved alternative.
    for name in set().union(*exits):
        # A branch can assign other variables while inheriting this one. Keep
        # each value at its last actual assignment, including a repeated literal.
        latest = {}
        for local in exits:
            for value, index in local.get(name, {}).items():
                latest[value] = max(index, latest.get(value, -1))
        env[name] = dict(sorted(latest.items(), key=lambda pair: pair[1]))
    return False


def clock_definitions(text, env=None, *, first_only=False):
    """Visit create_clock commands with their bindings, including possible alternatives.

    For ABC, consider the first clock in each branch before choosing a period.
    For port discovery, keep all clocks. Bindings hold ordered tuples of possible
    values, so unrelated branches do not multiply the number of environments.
    Return True when every path has reached its first clock. Never execute Tcl.
    """
    from itertools import count
    order = count()
    bindings = {k: {v: next(order) for v in values} for k, values in (env or {}).items()}
    done = yield from _walk_clocks(text, bindings, first_only, order)
    if env is not None:
        env.update(_values(bindings))
    return done


def _values(bindings):
    return {name: tuple(values) for name, values in bindings.items()}


def _binding_value(word):
    """Tcl removes grouping from a scalar before subsequent word concatenation."""
    if word[:1] in ('"', '{') and word[-1:] == ('"' if word[0] == '"' else '}'):
        # Keep lists grouped for the source parser. Never reinterpret literal
        # Tcl, substitutions or escapes in a braced word as another command.
        if re.fullmatch(r"[\w.:/-]*", word[1:-1]):
            return word[1:-1]
    return word


def _walk_clocks(text, env, first_only, order):
    """Keep assignment positions private to the walk. Branches share immutable-by-convention bindings."""
    for line in clock_commands(text):
        if binding := _SET.fullmatch(line):
            raw = binding[2]
            values = _clock_values(raw, _values(env)) if "$" in raw and not raw.startswith("{") else (raw,)
            env[binding[1]] = {_binding_value(value): next(order) for value in values}
        elif re.match(r"^create_clock\s", line):
            yield line, _values(env)
            if first_only:
                return True
        elif re.match(r"^(?:if|foreach)\s", line):
            words = _split_tcl(line, words=True)
            if words[0] == "if":
                branches = ((body, env.copy()) for body in _if_bodies(words))
            else:
                if len(words) < 4 or not words[-1].startswith("{"):
                    continue
                body = words[-1][1:-1]
                if len(words) == 4 and re.fullmatch(r"\w+", words[1]) and re.fullmatch(r"\{[-.\w\s]*\}", words[2]):
                    # Literal iterations run in sequence, in the caller's scope.
                    for value in words[2][1:-1].split():
                        env[words[1]] = {value: next(order)}
                        if (yield from _walk_clocks(body, env, first_only, order)):
                            return True
                    continue
                # A computed collection might be empty. Its elements are unknown.
                local = env.copy()
                for varlist in words[1:-1:2]:
                    for var in varlist.strip("{}").split():
                        local[var] = {"$" + var: next(order)}
                branches = [(body, local), ("", env.copy())]

            if (yield from _clock_branches(branches, env, first_only, order)):
                return True
    return False


def clock_ports(path: str) -> list[str]:
    """Clock ports of the ``create_clock`` commands of an SDC file, in order, each once.

    A command whose port was chosen in a conditional makes one clock, so it gives one port: the literal assigned
    last. Returning every alternative would name ports the netlist lacks, and CTS stops on those."""
    out: list[str] = []
    with open(path, errors="replace") as f:
        definitions = clock_definitions(f.read())
    for line, env in definitions:
        for word in clock_arguments(line)[1]:
            ports = list(source_ports([word], env, bare=True, last=True))
            if not ports:
                import logging
                logging.getLogger("sipath").warning("cannot infer a clock port from %s; set clock_ports explicitly",
                                                    word)
            for name in ports:
                if name not in out:
                    out.append(name)
    return out
