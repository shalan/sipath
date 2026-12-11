"""What a KLayout rule deck reads besides itself, read without running it.

A deck's result depends on the files it pulls in: ``# %include <file>`` (KLayout's
preprocessor, relative to the including file), ``require_relative`` and ``load``.
``dependencies(*decks)`` follows the literal ones transitively and lists the decks
whose inputs cannot be established from their text (a computed path, a load-path
or working-directory dependent one, or code that reads files or the environment):
a resume cannot tell whether those changed, so it runs their checks again.

A deck that reads data files names them, one per line, relative to itself:
``# sipath-input: <file>``. Those files are fingerprinted (and mounted for a
container), and the deck's file reads count as covered by them; code that reads
the environment, runs commands or evaluates strings still cannot be established.
"""
from __future__ import annotations

import os
import re

_INCLUDE = re.compile(r"^\s*#\s*%include\s+(.+?)\s*$")
_DECLARED = re.compile(r"^\s*#\s*sipath-input:\s*(.+?)\s*$")
_RUBY_LOAD = re.compile(r"""\b(require_relative|require|load)\b\s*\(?\s*(['"])(.*?)\2""")
# reads the environment, runs commands or evaluates code: never established from the text
_DYNAMIC = re.compile(r"""\b(?:eval|instance_eval|class_eval|module_eval|ENV|system|exec|spawn|Open3|ObjectSpace)\b|"""
                      r"""`|%x[{(\[]""")
# a string's text is not code (an "open" in a marker's description reads nothing); one with interpolation is kept
_STRING = re.compile(r"'(?:[^'\\]|\\.)*'" + r'|"(?:[^"\\#]|\\.|#(?!\{))*"')
# reads files: covered by the deck's own ``# sipath-input:`` declarations, else not established. File's path
# arithmetic (join, dirname, ...) reads nothing; any other File method (read, binread, exist?, size, ...) does.
_FILE_CALL = re.compile(r"\bFile\s*(?:\.|::)\s*([A-Za-z_]\w*[?!]?)")
_FILE_PATH_ONLY = {"join", "dirname", "basename", "extname", "expand_path", "absolute_path", "split",
                   "SEPARATOR", "ALT_SEPARATOR", "PATH_SEPARATOR", "absolute_path?"}
_READS = re.compile(r"""\b(?:IO|Dir|Pathname|FileUtils|FileTest|YAML|Psych|JSON|CSV|Marshal|Kernel|ARGF|STDIN|URI|"""
                    r"""Net|Zlib|GzipReader)\s*(?:\.|::|\[)|\$stdin\b|\b(?:open|gets|readlines?|binread)\b\s*[('"\s]|"""
                    r"""\.(?:read|load|read_file)\b\s*\(""")
_DSL = re.compile(r"\b(?:source|layout|schematic|netlist)(?:\s*\(\s*|[ \t]+(?=[\w$\"']))")
_SUPPLIED = re.compile(r"\$(?:input|in_gds|cdl_file|schematic)\s*(?=[,)]|$)|source\.cell_obj\s*(?=[,)])")
# The full-device runner always supplies $schematic. Recognize only the stock straight-line branch,
# leaving other interpolated paths or conditional expressions opaque.
_SCHEMATIC_FALLBACK = re.compile(
    r'(?m)^([ \t]*)if \$schematic[ \t]*\n[ \t]*schematic\(\$schematic,[ \t]*reader\)[ \t]*\n'
    r'(?:[ \t]*logger\.info\("[^"\n]*"\)[ \t]*\n)?\1else[ \t]*\n[ \t]*begin[ \t]*\n'
    r'[ \t]*schematic\("#\{source\.cell_name\}\.cdl",[ \t]*reader\)')


def _reads_files(code: str) -> bool:
    # A reader name in an interpolated log message is just text. Its argument, if quoted, is still a path.
    arguments = re.sub(r'"(?:[^"\\]|\\.)*"', '""', code)
    # Interpolation may itself execute a reader, even inside a diagnostic string.
    for expression in re.findall(r"#\{([^}]*)\}", code):
        if "{" in expression or _DSL.search(expression):
            return True
    for call in _DSL.finditer(arguments):
        arg = arguments[call.end():]
        if arg.startswith(")") or _SUPPLIED.match(arg) or re.match(r"(?:if|unless|do|and|or)\b", arg):
            continue
        return True
    return bool(_READS.search(code)) or any(m not in _FILE_PATH_ONLY for m in _FILE_CALL.findall(code))


def _literal(word: str) -> str | None:
    word = word.strip()
    if len(word) > 1 and word[0] == word[-1] and word[0] in "'\"":
        word = word[1:-1]
    return None if not word or "$(" in word or "#{" in word or "$" in word else word


def dependencies(*decks, full_lvs=None) -> tuple[list[str], list[str]]:
    """(files the decks include, transitively; decks whose inputs cannot be established)."""
    roots = [os.path.abspath(d) for d in decks if d and os.path.isfile(d)]
    pending, seen, files, opaque = list(roots), set(), set(), set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                source = fh.read()
                if full_lvs and path == os.path.abspath(full_lvs):
                    source = _SCHEMATIC_FALLBACK.sub(
                        lambda match: match[0].replace('"#{source.cell_name}.cdl"', "$schematic"), source)
                lines = source.splitlines()
        except OSError:
            opaque.add(path)
            continue
        here = os.path.dirname(path)
        declared = [_literal(m.group(1)) for m in map(_DECLARED.match, lines) if m]
        if None in declared:
            opaque.add(path)
        files.update(os.path.normpath(os.path.join(here, f)) for f in declared if f)
        for line in lines:
            inc = _INCLUDE.match(line)
            if inc:
                child = _literal(inc.group(1))
                if child is None:
                    opaque.add(path)
                    continue
                child = os.path.normpath(os.path.join(here, child))
                files.add(child)
                pending.append(child)
                continue
            code = line.strip()
            if not code or code.startswith("#"):  # a whole-line comment (a trailing one is read as code: safe)
                continue
            bare = _STRING.sub('""', code)
            if _DYNAMIC.search(bare) or (not declared and _reads_files(bare)):
                opaque.add(path)
            for kind, _, target in _RUBY_LOAD.findall(code):
                target = _literal(target)
                if target is None:
                    opaque.add(path)
                elif kind == "require_relative":
                    child = os.path.normpath(os.path.join(here, target))
                    child += "" if child.endswith(".rb") else ".rb"
                    files.add(child)
                    pending.append(child)
                elif kind == "require" and "/" not in target and not target.endswith(".rb"):
                    continue  # a Ruby library (time, logger, ...): part of the pinned tool, not an input
                elif kind == "load" and os.path.isabs(target):
                    files.add(os.path.normpath(target))
                    pending.append(os.path.normpath(target))
                else:  # resolved against Ruby's load path or the working directory
                    opaque.add(path)
            if re.search(r"\b(?:require_relative|require|load)\b(?!\s*\(?\s*['\"])", code):
                opaque.add(path)  # a computed argument
    return sorted(files), sorted(opaque)
