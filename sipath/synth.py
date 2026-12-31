"""Synthesis: RTL -> flat gate-level netlist with Yosys (a tool step: no
OpenROAD process; its result is the netlist the next step loads).

1. Lint (param ``lint``): read with implicit nets as errors, check the
   hierarchy, then ``check -assert`` (undriven nets, several drivers,
   combinational loops are errors). Warnings are counted; with
   ``lint_strict`` any warning fails.
2. Synthesis on the PDK's typical Liberty: generic synthesis flattened, flops
   mapped (dfflibmap), latches mapped (``latch_lines``), logic mapped by ABC (with the SDC clock period as the
   delay target unless ``abc: area``), constants on tie cells, port assigns
   buffered. Every cell the PDK or the design excludes is dont_use for both
   mappers.
3. Checks on the written netlist: every instance is a Liberty cell or a macro
   (an unmapped cell fails), no excluded cell.

Front ends (param ``frontend``): Yosys's own Verilog reader, or slang
(``read_slang``: full SystemVerilog) when the image's Yosys has it, built in
or as the ``slang`` plugin; ``auto`` takes slang for ``.sv`` sources. Lint,
synthesis and the equivalence check read the RTL the same way.

Verilator lint (param ``verilator``, P2.7): ``--lint-only -Wall`` on the RTL
(host binary, a native tool, or the image's); warnings counted by code, errors
fail. Liberty cells and macros the RTL instantiates get empty stub modules.

Timing estimate (param ``timing``): OpenSTA on the netlist at the slow corner
(``timing_corner``) with the SDC and the Liberty's wire-load model:
``synth_wns_ns`` / ``synth_tns_ns``, so a sweep over synthesis variants
(``abc`` goal, ``retime``) can be scored (``synth_wns_then_area``).

Metrics: synth_area_um2, synth_cells, synth_flops, lint_warnings, verilator_warnings, synth_wns_ns, synth_tns_ns.
"""
from __future__ import annotations

import fnmatch
import logging
import os
import re
import shutil
import subprocess

from . import crossings, power_domains
from .lef import lef_macro
from .tools import yosys
from .tools.yosys import filename as ys_path
from .tools.openroad.tcl import described
from .tools.openroad.tclquote import q
from .tools.run import run_tool
from .tools.run import runner as _runner

log = logging.getLogger("sipath")

SV_SUFFIXES = (".sv", ".svh")
_SLANG = {}  # runner identity -> "builtin" | "plugin" | None


def _libs(pdk, d) -> tuple[str, list[str]]:
    """(typical standard-cell Liberty, other Liberty files read as black boxes)."""
    std = pdk.typical().liberty if pdk.corners else pdk.liberty
    others = list(d.extra_libs)
    for m in d.macros:
        if isinstance(m.lib, dict):
            proc = pdk.typical().process if pdk.corners else ""
            lib = m.lib.get(pdk.typical().name) or m.lib.get(proc) or next(iter(m.lib.values()))
            others.append(lib)
        elif m.lib:
            others.append(m.lib)
    return std, list(dict.fromkeys(others))


_QUOTED = r'"(?:\\.|[^"\\])*"'
_COMMENTS = re.compile(_QUOTED + r'|//[^\n]*|/\*.*?\*/', re.S)
_LIB_CELL = re.compile(_QUOTED + r'|\bcell\s*\(\s*"?([^")\s]+)"?\s*\)\s*\{')
_STUB_MODULE = re.compile(_QUOTED + r'|\bmodule\s+\\?([\w$]+)')


def _source_text(path):
    with open(path, errors="replace") as stream:
        return _COMMENTS.sub(lambda m: " " if m[0].startswith("/") else m[0], stream.read())


def _liberty_groups(paths):
    """Cell name and group contents, independent of whitespace, comments and quoted descriptions."""
    for path in dict.fromkeys(paths):
        source = _source_text(path)
        cells = [match for match in _LIB_CELL.finditer(source) if match[1]]
        for i, cell in enumerate(cells):
            end = cells[i + 1].start() if i + 1 < len(cells) else len(source)
            yield cell[1], source[cell.end():end]


def macro_cells(d, others) -> list[str]:
    """Opaque types declared by the macro Liberty files and explicit HDL stubs."""
    names = {name for name, _ in _liberty_groups(others)}
    for path in d.rtl_blackboxes:
        names.update(match[1] for match in _STUB_MODULE.finditer(_source_text(path)) if match[1])
    return sorted(names)


def _macro_libs(others) -> list[str]:
    """Yosys lines reading the macros' Liberty files as black boxes (each once)."""
    return [f"read_liberty -lib {ys_path(p)}" for p in dict.fromkeys(others)]


def _keep_macros(cells) -> list[str]:
    return ["setattr -set keep 1 " + " ".join("t:" + cell for cell in cells)] if cells else []


def _cut_macros(cells, sep="__") -> list[str]:
    """Yosys line cutting the design at its macro instances: each instance is removed, its input pins become
    outputs of the module (``<instance>__<pin>``, compared) and its outputs inputs (shared by both sides)."""
    return [f"expose -evert -sep {sep} {' '.join('t:' + c for c in cells)}"] if cells else []


def _parameters(d) -> list[tuple[str, str]]:
    """``rtl_parameters`` as (name, value): numeric literals only (they reach Yosys and Verilator command lines)."""
    out = []
    for name, value in d.rtl_parameters.items():
        value = str(value)
        if not re.fullmatch(r"[A-Za-z_]\w*", name) or not re.fullmatch(
                r"[-+]?(?:\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|\d+'[sS]?[bBoOdDhH][0-9a-fA-F_xXzZ?]+)", value):
            raise ValueError(f"rtl_parameters: expected a numeric literal for {name!r}, got {value!r}")
        out.append((name, value))
    return out


def _read_rtl(d, autowire: bool, frontend: str = "yosys") -> list[str]:
    """Yosys commands reading the RTL: ``yosys`` (read_verilog -sv), ``slang``
    (read_slang, built in) or ``slang-plugin`` (the slang plugin, loaded first).
    Interface-only ``rtl_blackboxes`` and native-reader ``rtl_verilog`` files are
    read first (slang then takes them as extern modules); ``rtl_parameters`` set
    the top's parameters (``-G`` for slang, ``chparam`` for Yosys)."""
    defs = yosys.defines(d)
    incs = " ".join(f"-I{yosys.include_dir(i)}" for i in d.rtl_includes)
    params = _parameters(d)
    first = [f"read_verilog -lib -overwrite {ys_path(f)}" for f in d.rtl_blackboxes]
    if d.rtl_verilog:
        first.append(" ".join(x for x in ("read_verilog -sv", "" if autowire else "-noautowire", defs, incs,
                                          *map(ys_path, d.rtl_verilog)) if x))
    if frontend.startswith("slang"):
        flags = " ".join(x for x in (f"--top {d.top}", "--empty-blackboxes",
                                     "--keep-hierarchy" if d.rtl_keep_hierarchy or power_domains.paths(d) else "",
                                     "--extern-modules" if first else "", defs, incs,
                                     *(f"-G{k}={v}" for k, v in params)) if x)
        return first + (["plugin -i slang"] if frontend == "slang-plugin" else []) + [f"read_slang {flags} {yosys.slang_sources(d.rtl)}"]
    flags = " ".join(x for x in ("-sv", "" if autowire else "-noautowire", defs, incs) if x)
    return first + [f"read_verilog {flags} {' '.join(map(ys_path, d.rtl))}"] + [f"chparam -set {k} {v} {d.top}" for k, v in params]


def slang_support(ctx) -> str | None:
    """How the installation's Yosys reads SystemVerilog with slang: "slang"
    (read_slang built in), "slang-plugin" (the plugin) or None."""
    r = _runner(ctx)
    key = getattr(r, "image", None) or getattr(r, "binary", None) or id(r)
    if key not in _SLANG:
        found = None
        for mode, pre in (("slang", ""), ("slang-plugin", "plugin -i slang; ")):
            try:
                out = yosys.command(ctx, ["-p", f"{pre}help"], ctx.path(f"probe_{mode}.log"), timeout=300)
            except Exception:
                continue
            if re.search(r"^\s*read_slang\s+", out, re.M):  # the command list: plugin help prose changes between releases
                found = mode
                break
        _SLANG[key] = found
    return _SLANG[key]


def frontend(ctx) -> str:
    """The RTL reader for this attempt (param ``frontend``: auto|yosys|slang)."""
    want = (ctx.params or {}).get("frontend", "auto")
    if want == "yosys":
        return "yosys"
    sv = any(f.endswith(SV_SUFFIXES) for f in ctx.design.rtl)
    if want == "auto" and not sv:
        return "yosys"
    have = slang_support(ctx)
    if have:
        return have
    if want == "slang":
        raise RuntimeError("synth: frontend slang asked for, but this Yosys has no read_slang (built in or plugin)")
    return "yosys"  # auto with .sv sources and no slang: Yosys's own SystemVerilog subset


def dont_use(pdk, d) -> list[str]:
    """Cell patterns neither mapper may choose."""
    pats = list(pdk.dont_use) + list(d.dont_use) + sorted(c for c in pdk.exclude if c not in d.allow_excluded)
    return list(dict.fromkeys(pats))


def clock_period_ps(sdc: str, port: str | None = None) -> float | None:
    """Read a whole numeric create_clock period in ns, with simple Tcl bindings.
    Without a port use the first clock if possible branches agree on its period.
    A requested port must have exactly one definition.
    Leave full Tcl evaluation to STA.
    """
    import math
    from .sdc import clock_arguments, clock_definitions, source_ports
    period = None
    with open(sdc) as f:
        definitions = clock_definitions(f.read(), first_only=port is None)
    for line, env in definitions:
        token, sources = clock_arguments(line)
        if port is not None:
            if port not in source_ports(sources, env, bare=True):
                continue
            if period is not None:
                return None  # a second definition of the same port
        if token is None:
            return None
        # Quotes permit scalar substitution. Braces protect the literal contents,
        # so {$p} must not be interpreted as a reference to p.
        operand = token[1:-1] if token.startswith('"') and token.endswith('"') else token
        values = (token,)
        if re.fullmatch(r"\$(?:\w+|\{\w+\})", operand):
            values = env.get(operand[1:].strip("{}"), values)
        for value in values:
            if (value[:1], value[-1:]) in (("{", "}"), ('"', '"')):
                value = value[1:-1]
            if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", value):
                return None
            ps = float(value) * 1000
            if not math.isfinite(ps) or ps <= 0 or (period is not None and ps != period):
                return None
            period = ps
    return period


LINT_LOOPS = "lint_loops.log"


def _slang_errors(path: str) -> list[str]:
    """slang's error lines ("file:line:column: error: ...") in a Yosys log."""
    if not os.path.isfile(path):
        return []
    with open(path, errors="replace") as f:
        return [ln.strip() for ln in f if re.match(r"\S.*:\d+:\d+: error: ", ln)]


def _strict_nets(ctx, d, fe: str):
    """The design as lint reads it. slang has no option for an undeclared name (it becomes a 1-bit net, as the
    language says), so each source goes in through a file of its own that sets `default_nettype none first: what
    -noautowire does for Yosys's reader. A source's own `default_nettype still counts, in both."""
    if not fe.startswith("slang"):
        return d
    from dataclasses import replace
    names = []
    for k, src in enumerate(d.rtl):
        names.append(f"lint_source_{k}.sv")
        with open(ctx.path(names[-1]), "w") as f:
            f.write(f'`default_nettype none\n`include "{os.path.abspath(src)}"\n')
    return replace(d, rtl=names)


def _loops(path: str) -> list[str]:
    """The combinational loops ``check`` found in the flattened design, each with its cells and wires."""
    with open(path, errors="replace") as f:
        return re.findall(r"^Warning: found logic loop in module [^\n]*\n(?:[ \t]+[^\n]*\n)*", f.read(), re.M)


# cells whose every input-to-output path in ``check`` is a real one (a bit of a sum or product is not: check may
# count one from each input bit to each output bit)
_EXACT = re.compile(r"\$(?:not|and|or|xor|xnor|mux|pmux|eqx?|nex?|lt|le|gt|ge|logic_\w+|reduce_\w+|_\w+_)")


def _module_loops(ctx, pdk, d, fe: str) -> list[str]:
    """The combinational loops through several modules, from the lint run. One through arithmetic may only look
    like a loop (_EXACT), so those are looked for again on gates, constants folded (a product's adders have some)."""
    path = ctx.path(LINT_LOOPS)
    loops = _loops(path)
    if sure := [x for x in loops if all(map(_EXACT.fullmatch, re.findall(r"^\s+cell .*?\((\S+)\)(?: source:.*)?$", x, re.M)))]:
        return sure
    if loops:
        script = ctx.path("lint_loops.ys")
        with open(script, "w") as f:
            f.write(lint_script(pdk, d, fe, gates=True))
        yosys.script(ctx, script, ctx.path("lint_gates.log"), ctx.path("lint_loops.out"))
    return _loops(path)


def lint_script(pdk, d, fe: str = "yosys", gates: bool = False) -> str:
    std, others = _libs(pdk, d)
    lines = [f"read_liberty -lib -overwrite {ys_path(f)}" for f in [std, *others]]
    lines += _read_rtl(d, autowire=False, frontend=fe)
    lines += [f"hierarchy -check -top {d.top}", "proc", "opt_clean", "check -assert"]
    # A loop through several modules shows only once they are one. Loops alone count there: an input an instance
    # leaves open is a port in the check above and an undriven wire in this one.
    lines += ["setattr -mod -unset keep_hierarchy *", "setattr -unset keep_hierarchy */*", "flatten", "opt_clean",
              *(["opt_expr -full", "techmap", "opt_expr -full", "opt_clean"] if gates else []), f"tee -q -o {LINT_LOOPS} check"]
    return "\n".join(lines) + "\n"


# Yosys flop and latch cell types after `synth`, before dfflibmap (keep_names)
FF_TYPES = ("$_DFF*", "$_DFFE*", "$_SDFF*", "$_SDFFE*", "$_DFFSR*", "$_DFFSRE*", "$_ALDFF*", "$_ALDFFE*",
            "$_DLATCH*", "$_DLATCHSR*")
# every flop type but $_SDFFE_ (reset over enable), each legal with any polarity: dfflegalize turns those into
# enable-over-reset flops ($_SDFFCE_), which clockgate can take
CLOCK_GATE_LEGAL = ("$_DFF_?_", "$_DFFE_??_", "$_DFF_???_", "$_DFFE_????_", "$_SDFF_???_", "$_SDFFCE_????_",
                    "$_DFFSR_???_", "$_DFFSRE_????_", "$_ALDFF_??_", "$_ALDFFE_???_", "$_DLATCH_?_", "$_DLATCH_???_",
                    "$_DLATCHSR_???_", "$_SR_??_")
YOSYS_CLOCKGATE = (0, 46)  # the first Yosys with the clockgate pass
ADDERS = ("kogge-stone", "han-carlson", "sklansky")
POST_SYNTH = {"opt_dff_sat": "opt_dff -sat", "opt_full": "opt -full"}


def front_end_options(tokens) -> tuple[list[str], list[str]]:
    """(``synth`` flags, commands after it) for ``synth_opts`` tokens: booth
    (Booth-encoded multipliers), adder=kogge-stone|han-carlson|sklansky (parallel
    prefix adders), noshare, nofsm, noalumacc, opt_dff_sat, opt_full (from
    shalan/synth_flow, where their effect was measured and found design-specific)."""
    flags, post = [], []
    for tok in tokens or []:
        t = str(tok).strip().lower()
        if t == "booth":
            flags.append("-booth")
        elif t.startswith("adder="):
            arch = t.split("=", 1)[1]
            if arch not in ADDERS:
                raise ValueError(f"synth_opts: unknown adder {arch!r} (one of {ADDERS})")
            flags.append(f"-extra-map +/choices/{arch}.v")
        elif t in ("noshare", "nofsm", "noalumacc"):
            flags.append(f"-{t}")
        elif t in POST_SYNTH:
            post.append(POST_SYNTH[t])
        elif t:
            raise ValueError(f"synth_opts: unknown option {tok!r} (booth, adder=<{'|'.join(ADDERS)}>, noshare, "
                             f"nofsm, noalumacc, {', '.join(POST_SYNTH)})")
    if post:  # post-synth optimisation can bring coarse cells back: lower them again
        post += ["techmap", "opt -fast"]
    return flags, post


def abc_target_ps(target, period_ps: float | None) -> float | None:
    """The ABC delay target: none (default; synth_flow measured -D to hurt
    timing at the slow corner on most designs), period (the SDC clock), or ps."""
    if target in (None, "", "none"):
        return None
    if target == "period":
        if period_ps is None:
            raise ValueError("synth: abc_target=period needs an unambiguous SDC clock period; set abc_period_ps")
        return period_ps
    try:
        v = float(target)
    except (TypeError, ValueError):
        raise ValueError(f"synth: abc_target must be none, period or a number of ps, not {target!r}") from None
    if v <= 0:
        raise ValueError("synth: abc_target must be > 0 ps")
    return v


def _liberty_load_unit_ff(liberty: str) -> float:
    """fF per Liberty capacitance unit (capacitive_load_unit (1, pf) -> 1000)."""
    with open(liberty, errors="replace") as f:
        head = f.read(200000)
    m = re.search(r"capacitive_load_unit\s*\(\s*([0-9.eE+-]+)\s*,\s*\"?(\w+)", head)
    if not m:
        return 1000.0
    return float(m.group(1)) * {"ff": 1.0, "pf": 1000.0, "nf": 1e6}.get(m.group(2).lower(), 1000.0)


def clock_gating_lines(liberty: str, min_flops: int, dont_use_patterns=()) -> list[str]:
    """Yosys lines that put an integrated clock-gating cell in front of each set of at least ``min_flops`` flops
    sharing a clock and an enable (``clockgate``, the smallest ICG of ``liberty`` not on the dont-use list).
    ``dfflegalize`` first makes reset-over-enable flops enable-over-reset ones, and ``opt_merge`` /
    ``opt_clean`` merge the enables it duplicates, so those flops do not end up in sets of one."""
    legal = " ".join(f"-cell {c} 01" for c in CLOCK_GATE_LEGAL)
    du = "".join(f" -dont_use {p}" for p in dont_use_patterns)
    return [f"dfflegalize {legal}", "opt_merge", "opt_clean",
            f"clockgate -liberty {ys_path(liberty)} -min_net_size {int(min_flops)}{du}", "opt_clean"]


def latch_cells(liberty: str, dont_use_patterns=()) -> dict:
    """{"P" | "N": (cell, enable pin, data pin, output pin)}: for each enable polarity, the smallest plain latch of
    the Liberty (a ``latch`` group with ``data_in`` and ``enable``, no ``clear`` or ``preset``, an output pin whose
    function is its state) not on the dont-use list (#194)."""
    from fnmatch import fnmatchcase
    best = {}
    if not os.path.isfile(liberty):  # a script written without the PDK installed (Yosys then reports the file)
        return best
    for name, body in _liberty_groups([liberty]):
        if any(fnmatchcase(name, p) for p in dont_use_patterns):
            continue
        group = re.search(r'\blatch\s*\(\s*"?(\w+)"?[^)]*\)\s*\{([^}]*)\}', body)
        if not group:
            continue
        attrs = {k: v.strip() for k, v in re.findall(r'(\w+)\s*:\s*"?([^";]+?)"?\s*;', group[2])}
        enable, data = attrs.get("enable", ""), attrs.get("data_in", "")
        if "clear" in attrs or "preset" in attrs or not re.fullmatch(r"!?\s*\w+", enable) \
                or not re.fullmatch(r"\w+", data):
            continue
        pins = list(re.finditer(r'\bpin\s*\(\s*"?(\w+)"?\s*\)\s*\{', body))
        out = None
        for k, pm in enumerate(pins):
            seg = body[pm.end():pins[k + 1].start() if k + 1 < len(pins) else len(body)]
            if re.search(r"direction\s*:\s*\"?output", seg) and \
                    re.search(r'function\s*:\s*"\s*' + re.escape(group[1]) + r'\s*"', seg):
                out = pm[1]
                break
        area = re.search(r"\barea\s*:\s*([0-9.eE+-]+)", body)
        if out is None or area is None:
            continue
        pol = "N" if enable.startswith("!") else "P"
        cand = (float(area[1]), name, enable.lstrip("!").strip(), data, out)
        if pol not in best or cand < best[pol]:
            best[pol] = cand
    return {pol: c[1:] for pol, c in best.items()}


def latch_lines(liberty: str, dont_use_patterns=()) -> list[str]:
    """Yosys lines mapping latches to the Liberty's plain latches (``latch_cells``), which dfflibmap does not do
    (#194): other latch types are first made plain ones (a reset by logic on the data and enable, an enable of
    the other polarity by an inverter, ``dfflegalize``), then each is the cell (``techmap`` with a map defined in
    the script). None when the Liberty has no plain latch: one is then left unmapped and synthesis says so."""
    cells = latch_cells(liberty, dont_use_patterns)
    if not cells:
        return []
    mods = "".join(f"module \\$_DLATCH_{pol}_ (input E, input D, output Q);\n"
                   f"  {cell} _TECHMAP_REPLACE_ (.{en}(E), .{data}(D), .{q}(Q));\nendmodule\n"
                   for pol, (cell, en, data, q) in sorted(cells.items()))
    legal = " ".join(f"-cell $_DLATCH_{pol}_ x" for pol in sorted(cells))
    return [f"dfflegalize {legal} t:$_DLATCH*", "design -push", f"read_verilog <<EOT\n{mods}EOT",
            "design -save sipath_latches", "design -pop",
            "techmap -map %sipath_latches " + " ".join(f"t:$_DLATCH_{pol}_" for pol in sorted(cells))]


def yosys_version(text: str) -> tuple[int, int] | None:
    """(major, minor) of a ``yosys -V`` line, e.g. ``Yosys 0.68+ (git sha1 ...)``."""
    m = re.search(r"Yosys\s+(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def synth_script(pdk, d, out: str, abc_script: str | None, port_buffers: bool = True, fe: str = "yosys",
                 retime: bool = False, opts=(), keep_names: bool = True, constr: str | None = None,
                 synth_abc: bool = False, corner=None, clock_gating: int | None = None) -> str:
    """Generic synthesis (``synth -noabc``, front-end options), register names
    kept, flops mapped (dfflibmap), logic mapped by ABC with ``abc_script`` (a
    file with the recipe, {D} resolved; None: a plain ``map``, the quickest)
    and the boundary model ``constr``, on the Liberty of ``corner`` (None: the
    typical one). ``clock_gating``: the fewest flops that get a clock gate
    (``clock_gating_lines``, after generic synthesis and before the flops are
    mapped); None: none. The blocks of a power domain (``power_domains``) are
    optimized and mapped apart, each with its own tie cells, and flattened
    at the end under the block's name."""
    std, others = _corner_libs(pdk, d, corner) if corner is not None else _libs(pdk, d)
    du = " ".join(f"-dont_use {p}" for p in dont_use(pdk, d))
    flags, post = front_end_options(opts)
    lines = [f"read_liberty -lib -overwrite -setattr liberty_cell {ys_path(f)}" for f in [std, *others]]
    lines += _read_rtl(d, autowire=True, frontend=fe)
    lines += [f"hierarchy -check -top {d.top}", *power_domains.boundary_lines(d),
              *_keep_macros(macro_cells(d, others)),
              " ".join([f"synth -top {d.top} -flatten" + ("" if synth_abc else " -noabc"), *flags]),
              *post,
              *(["abc -dff -D 1"] if retime else []),  # retiming (what synth -retime ran); async-reset flops stay
              *(clock_gating_lines(std, clock_gating, dont_use(pdk, d)) if clock_gating else []),
              *([f"rename -wire -suffix _reg {' '.join('t:' + x for x in FF_TYPES)}"] if keep_names else []),
              "opt -purge",
              f"dfflibmap -liberty {ys_path(std)} {du}",
              *latch_lines(std, dont_use(pdk, d)),
              "opt",
              f"abc -liberty {ys_path(std)} {du}" + (f" -constr {ys_path(constr)}" if constr else "")
              + f" -script {abc_script or '+strash;,map'}",
              "setundef -zero",
              "splitnets",
              "opt_clean -purge"]
    ties = []
    if pdk.tie_hi:
        ties.append(f"-hicell {pdk.tie_hi[0]} {pdk.tie_hi[1]}")
    if pdk.tie_lo:
        ties.append(f"-locell {pdk.tie_lo[0]} {pdk.tie_lo[1]}")
    if ties:
        lines.append(f"hilomap -singleton {' '.join(ties)}")
    lines += power_domains.flatten_lines(d)
    if pdk.synth_buffer and port_buffers:
        lines.append(f"insbuf -buf {' '.join(pdk.synth_buffer)}")
    stat_libs = " ".join(f"-liberty {ys_path(path)}" for path in dict.fromkeys([std, *others]))
    lines += ["opt_clean -purge", "check", f"tee -o {ys_path(out + '.stat')} stat {stat_libs}",
              f"write_verilog -noattr -noexpr -nohex -nodec {ys_path(out)}"]
    return "\n".join(lines) + "\n"


# reset port names (any case) and their active level, tried in order when equiv_reset is not given: common
# names, AMBA's (PRESETn, HRESETn, ARESETn) and lowRISC's rst_ni
RESET_NAMES = (("rst_n", 0), ("resetn", 0), ("reset_n", 0), ("rstn", 0), ("nrst", 0), ("rst_ni", 0), ("presetn", 0),
               ("hresetn", 0), ("aresetn", 0), ("arst_n", 0), ("rst", 1), ("reset", 1), ("arst", 1))


def find_reset(ports) -> tuple[str, int] | None:
    """(port, active level) of the first RESET_NAMES entry among ``ports``, matched without case."""
    by_lower = {p.lower(): p for p in ports}
    return next(((by_lower[n], lvl) for n, lvl in RESET_NAMES if n in by_lower), None)


def reset_level_in_rtl(paths, port: str) -> tuple[int, str] | None:
    """(active level, evidence) of ``port`` from how the RTL uses it, or None when it does not say or says
    both: active low from ``negedge port``, ``if (!port)``, ``if (~port)``, ``port == 0``; active high from
    ``posedge port``, ``if (port)``, ``port == 1``. A name is a guess: the AES of #113 names its active-low
    reset ``rst`` (``if(!rst) dcnt <= 4'h0``), which RESET_NAMES takes as active high."""
    p = re.escape(port)
    low = (rf"\bnegedge\s+{p}\b", rf"\bif\s*\(\s*[!~]\s*{p}\s*\)", rf"\b{p}\s*==\s*(?:1'b0|1'h0|0)(?![\w'])")
    high = (rf"\bposedge\s+{p}\b", rf"\bif\s*\(\s*{p}\s*\)", rf"\b{p}\s*==\s*(?:1'b1|1'h1|1)(?![\w'])")
    seen = {0: [], 1: []}
    for path in paths:
        try:
            with open(path, errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        text = re.sub(r"/\*.*?\*/", " ", re.sub(r"//[^\n]*", "", text), flags=re.S)
        for lvl, pats in ((0, low), (1, high)):
            for pat in pats:
                seen[lvl] += [f"{os.path.basename(path)}: {m.group(0)}" for m in re.finditer(pat, text)]
    if bool(seen[0]) == bool(seen[1]):
        return None
    lvl = 0 if seen[0] else 1
    uses = seen[lvl]
    return lvl, f"{len(uses)} use(s) in the RTL, e.g. {uses[0]!r}"


def _proof_sides(pdk, d, netlist, fe, interface_json=None):
    """Elaborate both sides, retaining opaque instances even when their outputs are unused."""
    std, others = _libs(pdk, d)
    cells = macro_cells(d, others)
    libs = _macro_libs(others)
    stubs = [f"read_verilog -lib -overwrite {ys_path(path)}" for path in d.rtl_blackboxes]
    top = [f"hierarchy -check -top {d.top}", *_keep_macros(cells), "proc"]
    # A standard cell the RTL instantiates is its Liberty function on both sides (#195), as synthesis keeps it.
    # read_verilog: read after the RTL, so the RTL's own module of that name (a behavioural model) wins, as it does
    # in synthesis; slang resolves an instance only to a module already read, so the Liberty comes first.
    cell_fns = f"read_liberty -ignore_miss_func -ignore_redef {ys_path(std)}"
    rtl = [cell_fns, *_read_rtl(d, True, fe)] if fe.startswith("slang") else [*_read_rtl(d, True, fe), cell_fns]
    gold = [*libs, *rtl, *top, "memory", "flatten", "opt_clean"]
    # Only HDL can declare parameters. Preserve the independent Liberty interface for preflight
    # before loading HDL declarations, which the mapped Verilog needs to elaborate explicit overrides.
    inventory = [f"write_json {ys_path(interface_json)}"] if interface_json and stubs and others else []
    gate = [*libs, *inventory, *stubs, f"read_liberty -ignore_miss_func {ys_path(std)}", f"read_verilog -icells {ys_path(netlist)}",
            *top, "flatten", "opt_clean"]
    return gold, gate, cells


# A latch as the SAT check models it: a register holding its value between steps (async2sync), made on each side
# before the miter joins them, so its state is named the RTL's or the netlist's (``flop_bits``) and starts as their
# flops do, the RTL's undefined, the netlist's at any value (#194, #195). A latch with a reset or set is first a
# plain one with logic (dfflegalize): async2sync keeps a reset latch's data, not its reset value, as the value it
# holds once the reset is released. The clock check (``clocks_script``) keeps latches: they have no clock edge.
LATCHES_TO_STATE = ("simplemap t:$dlatch t:$adlatch t:$dlatchsr",
                    "dfflegalize -cell $_DLATCH_P_ 01 -cell $_DLATCH_N_ 01 t:$_DLATCH*",
                    "async2sync t:$_DLATCH_P_ t:$_DLATCH_N_")


# Lower both sides before constructing any miter. A sampled high clock is not
# an edge: it can remain high across arbitrarily many edges of another clock.
# clk2fflogic stores the previous level and handles asynchronous controls and
# latches in the same sampled model. The single-domain proof is unchanged.
def clock_tick_lines(ticks: bool) -> list[str]:
    return ["clk2fflogic"] if ticks else []


def equiv_script(pdk, d, netlist: str, rtlil: str, json_path: str, fe: str = "yosys", macro_sep: str = "__",
                 ticks: bool = False) -> str:
    """Yosys script: the RTL (as synthesis reads it) against the gate-level netlist (cell functions from the
    Liberty file) as a miter of their outputs, the RTL's undefined bits as don't-cares (``-ignore_gold_x``),
    written as RTLIL, and its flops with the wires on their outputs as JSON (``flop_bits``), for
    ``bounded_sat_script``."""
    gold, gate, cells = _proof_sides(pdk, d, netlist, fe)
    cut, tick = _cut_macros(cells, macro_sep), clock_tick_lines(ticks)
    return "\n".join([
        *gold, *cut, *tick, *LATCHES_TO_STATE, f"rename {d.top} gold", "design -stash gold",
        *gate, *cut, *tick, *LATCHES_TO_STATE, f"rename {d.top} gate",
        "design -stash gate",
        "design -copy-from gold -as gold gold", "design -copy-from gate -as gate gate",
        "miter -equiv -flatten -make_assert -ignore_gold_x gold gate miter", "hierarchy -top miter",
        "async2sync", "opt_clean",
        "select -set ff miter/t:*dff* miter/t:*DFF* %u miter/t:$ff %u miter/t:$_FF_ %u", "select -set ffw @ff %co:+[Q] w:* %i",
        "select @ff @ffw %u", f"write_json -selected {ys_path(json_path)}", "select -clear", f"write_rtlil {ys_path(rtlil)}", ""])


def bounded_sat_script(rtlil: str, flops: dict, depth: int, reset: tuple[str, int] | None, timeout: int) -> str:
    """Yosys script: the miter of ``equiv_script`` checked from power-up for ``depth`` SAT steps, reset held
    in the first: equal outputs in every step of every input sequence, wherever the RTL's are defined. The
    RTL's flops start undefined (``-set-all-undef-at 1``: a register it never set is a don't-care); the
    netlist's start at any defined value (``-set-def-at 1``), as hardware powers up: every power-up state is
    covered, without the netlist's gates spreading an undefined value further than the RTL's muxes do (#157:
    picorv32's unreset registers failed falsely when both sides started undefined). A netlist register that
    should have been reset still differs: some power-up value shows it. An RTL register bit with an initial
    value is left out of ``flops`` (#163) and starts at it. The first command finds a power-up state the
    assumptions admit: without one the proof holds of nothing (``_bounded`` refuses it)."""
    rst = f" -set-at 1 in_{reset[0]} {reset[1]}" if reset else ""
    und = "".join(f" -set-all-undef-at 1 {b}" for b in flops["gold"])
    dfn = "".join(f" -set-def-at 1 {b}" for b in flops["gate"])
    assume = f"-enable_undef -set-def-inputs{rst}{und}{dfn}"
    return (f"read_rtlil {ys_path(rtlil)}\nhierarchy -top miter\n"
            f"sat -seq 1 {assume} -timeout {timeout} miter\n"
            f"sat -verify -prove-asserts {assume} -seq {depth} -timeout {timeout} miter\n")


# equiv_induct and equiv_simple look back this many cycles; the base check from reset covers as many
INDUCT_SEQ = 2


def _paired_designs(pdk, d, netlist: str, fe: str, macro_sep: str = "__", ticks: bool = False) -> list[str]:
    """Script lines that leave the RTL (``gold``, split to single-bit wires, as the netlist names a register
    bit's output ``name[i]``) and the netlist (``gate``) side by side, for ``equiv_make``."""
    gold, gate, cells = _proof_sides(pdk, d, netlist, fe)
    cut, tick = _cut_macros(cells, macro_sep), clock_tick_lines(ticks)
    return [
        *gold, *cut, *tick, *LATCHES_TO_STATE, "splitnets", f"rename {d.top} gold", "design -stash gold",
        *gate, *cut, *tick, *LATCHES_TO_STATE, f"rename {d.top} gate",
        "design -stash gate",
        "design -copy-from gold -as gold gold", "design -copy-from gate -as gate gate"]


def induct_script(pdk, d, netlist: str, fe: str = "yosys", macro_sep: str = "__", ticks: bool = False) -> str:
    """Yosys script: the RTL against the gate-level netlist by register correspondence. Signals of the same
    name are paired (``equiv_make``) and proven by induction, every pair assumed equal in the previous
    cycles (``equiv_induct``); pairs it leaves get each one's cone proven up to the paired signals
    (``equiv_simple``) and induction again. Induction first: aes, 562 pairs, 60 s, where ``equiv_simple``
    first took 256 s in all on the same netlist and load. Proven, this is the induction step only: once
    every pair is equal for ``INDUCT_SEQ`` cycles, they stay equal for every input sequence. That they
    start out equal after reset is ``base_script``'s check. A pair left unproven (a register synthesis
    merged, duplicated or retimed has no partner) is not a counterexample: ``equiv_status -assert`` lists
    it."""
    return "\n".join([
        *_paired_designs(pdk, d, netlist, fe, macro_sep, ticks), "equiv_make gold gate equiv", "hierarchy -top equiv", "async2sync",
        f"equiv_induct -seq {INDUCT_SEQ}", f"equiv_simple -seq {INDUCT_SEQ}", f"equiv_induct -seq {INDUCT_SEQ}",
        "equiv_status -assert", ""])


def base_script(pdk, d, netlist: str, rtlil: str, json_path: str, fe: str = "yosys", macro_sep: str = "__",
                ticks: bool = False) -> str:
    """Yosys script: the induction's pairs as assertions (``equiv_make -make_assert``: one per paired signal),
    written as RTLIL for the base check (``base_sat_script``) and as JSON for ``register_ties``. Names are
    made plain (``rename -unescape``) so the SAT command can name each bit."""
    return "\n".join([
        *_paired_designs(pdk, d, netlist, fe, macro_sep, ticks),
        'setattr -set sipath_equiv_side "gold" gold/c:*', 'setattr -set sipath_equiv_side "gate" gate/c:*',
        "equiv_make -make_assert gold gate base", "hierarchy -top base",
        "async2sync", "rename -unescape", f"write_rtlil {ys_path(rtlil)}", f"write_json {ys_path(json_path)}", ""])


def _is_flop(cell_type: str) -> bool:
    t = cell_type.lower()
    return "dff" in t and "latch" not in t


def register_ties(module: dict) -> list[tuple[str, str]]:
    """(netlist bit, RTL bit) of each pair whose two signals are both register outputs, from the base
    module's JSON. The base check starts such a pair with one shared power-up value: an RTL register may
    power up in any state, so for every power-up state of the netlist the RTL is given the matching one.
    Every other register on either side stays free. An RTL register is matched to one netlist register at
    most (a second match would restrict the netlist's own power-up states), and a register with an ``init``
    value is never matched (the netlist cannot promise it)."""
    cells = module.get("cells", {}).values()
    # equiv_make copies the tagged original cells and adds its own untagged
    # comparisons/assertions. Only those can designate a correspondence.
    q = {"gold": set(), "gate": set()}
    asserted, init = set(), set()
    for c in cells:
        side = c.get("attributes", {}).get("sipath_equiv_side")
        pins = c.get("connections", {})
        if side in q and _is_flop(c["type"]):
            q[side].update(b for b in pins.get("Q", []) if isinstance(b, int))
        elif side is None and c["type"] == "$assert" and pins.get("EN") == ["1"]:
            asserted.update(pins["A"])
    name = {}
    for n, w in module.get("netnames", {}).items():
        bits = w.get("bits", [])
        if "init" in (w.get("attributes") or {}):
            init.update(b for b in bits if isinstance(b, int))
        if n.startswith("$"):
            continue
        for i, b in enumerate(bits):  # the SAT command counts a wire's bits from 0, whatever its offset
            if isinstance(b, int):
                name.setdefault(b, f"{n}[{i}]" if len(bits) > 1 else n)
    ties, used = [], set()
    for c in cells:
        pins = c["connections"]
        if (c["type"] != "$eqx" or "sipath_equiv_side" in c.get("attributes", {})
                or len(pins["Y"]) != 1 or pins["Y"][0] not in asserted):
            continue
        for gold, gate in zip(pins["A"], pins["B"]):
            if (gold in q["gold"] and gate in q["gate"] and gold != gate and gold not in used and gold not in init
                    and gate not in init and gold in name and gate in name):
                used.add(gold)
                ties.append((name[gate], name[gold]))
    return ties


def base_sat_script(rtlil: str, ties, reset: tuple[str, int] | None, timeout: int) -> str:
    """Yosys script: every pair equal in each of the first ``INDUCT_SEQ`` cycles, reset held in the first, for
    every input sequence and every power-up state (paired registers tied by ``register_ties``). Checked from
    the first cycle: ``equiv_make`` feeds the netlist's logic the RTL's value of each paired signal, which
    stands for the netlist's own only while every pair is equal."""
    rst = f" -set-at 1 {reset[0]} {reset[1]}" if reset else ""
    tie = "".join(f" -set-at 1 {gate} {gold}" for gate, gold in ties)
    return (f"read_rtlil {ys_path(rtlil)}\nhierarchy -top base\n"
            f"sat -verify -prove-asserts{rst}{tie} -seq {INDUCT_SEQ} -timeout {timeout} base\n")


def undef_induct_script(pdk, d, netlist: str, rtlil: str, json_path: str, fe: str = "yosys", macro_sep: str = "__",
                        ticks: bool = False) -> str:
    """Yosys script: the miter for ``undef_induct_sat_script`` (#135). Every signal of the same name in the RTL
    and the netlist (the induction's pairs) is made an output (``expose -shared``), so the miter compares
    them every cycle, the RTL's undefined bits as don't-cares (``-ignore_gold_x``). Written as RTLIL, and the
    flops with the wires on their outputs as JSON for ``flop_bits``."""
    return "\n".join([
        *_paired_designs(pdk, d, netlist, fe, macro_sep, ticks), "expose -shared gold gate",
        "miter -equiv -flatten -make_assert -ignore_gold_x gold gate miter", "hierarchy -top miter",
        "async2sync", "opt_clean",
        "select -set ff miter/t:*dff* miter/t:*DFF* %u miter/t:$ff %u miter/t:$_FF_ %u", "select -set ffw @ff %co:+[Q] w:* %i",
        "select @ff @ffw %u", f"write_json -selected {ys_path(json_path)}", "select -clear", f"write_rtlil {ys_path(rtlil)}", ""])


def flop_bits(module: dict) -> dict:
    """{"gold": [bit], "gate": [bit]}: a name the SAT command takes (``wire[i]``, or ``wire`` for one bit) for
    each uninitialized RTL flop bit and each netlist flop bit in the miter's JSON (``undef_induct_script``). A bit
    with no such name is left out: an RTL flop left out starts free instead of undefined (any defined value
    too, so a stronger check), a netlist flop left out may also be undefined (more pessimistic). Neither
    can make a difference pass."""
    q = {"gold": set(), "gate": set()}
    for n, c in module.get("cells", {}).items():
        side = re.match(r"^(?:\$flatten\\)?\\?(gold|gate)\.", n)
        if side and "Q" in c.get("connections", {}):
            q[side.group(1)].update(b for b in c["connections"]["Q"] if isinstance(b, int))
    # Yosys records init MSB first. Any alias can carry the attribute for a Q bit.
    initialized = {bit for wire in module.get("netnames", {}).values()
                   for bit, value in zip(wire["bits"], reversed(wire.get("attributes", {}).get("init", "")))
                   if value in "01"}
    q["gold"].difference_update(initialized)
    name = {}
    for n, w in module.get("netnames", {}).items():
        bits = w.get("bits", [])
        if len(bits) > 1 and (w.get("offset", 0) or w.get("upto")):
            continue  # the SAT command counts a wire's bits from 0: keep to the plain ones
        public = not w.get("hide_name")
        for i, b in enumerate(bits):
            if isinstance(b, int):
                ref = n if len(bits) == 1 else f"{n}[{i}]"
                old = name.get(b)
                if old is None or (public, -len(ref)) > (old[0], -len(old[1])):
                    name[b] = (public, ref)
    return {s: [name[b][1] for b in sorted(q[s]) if b in name] for s in q}


def gate_x_constants(rtlil: str) -> int:
    """Netlist-side connections to a constant with undefined bits in the miter's RTLIL. The SAT check holds
    every netlist flop defined, which such a constant would contradict, leaving runs out of the proof."""
    n, cell = 0, None
    with open(rtlil, errors="replace") as fh:
        for line in fh:
            s = line.strip()
            if s.startswith("cell "):
                cell = s.split()[2]
            elif s == "end":
                cell = None
            elif s.startswith("connect ") and re.search(r"\b\d+'[01xzm-]*[xz]", s):
                where = cell if cell is not None else s.split()[1]
                n += bool(re.match(r"^(?:\$flatten\\)?\\?gate\.", where))
    return n


def undef_induct_sat_script(rtlil: str, flops: dict, reset: tuple[str, int] | None, steps: int,
                            timeout: int) -> str:
    """Yosys script: temporal induction on the miter over undefined values (#135). The RTL's flops start
    undefined (``-set-all-undef-at 1``), as the bounded check has them; the netlist's flops are defined in
    every cycle (``-set-def``), so every netlist power-up state is covered exactly. Base: from power-up, reset
    held in the first cycle, every compared signal equal wherever the RTL's is defined, for ``k`` cycles.
    Step: from any state where that held for ``k`` cycles (the RTL's state may be partly undefined), it holds
    in the next. ``k`` grows from 1 to ``steps``. Proven, the netlist matches the RTL in every cycle of every
    input sequence, wherever the RTL's value does not depend on a register it never set."""
    rst = f" -set-at 1 in_{reset[0]} {reset[1]}" if reset else ""
    und = "".join(f" -set-all-undef-at 1 {b}" for b in flops["gold"])
    dfn = "".join(f" -set-def {b}" for b in flops["gate"])
    assumptions = f"-enable_undef -set-def-inputs{rst}{und}{dfn}"
    return (f"read_rtlil {ys_path(rtlil)}\nhierarchy -top miter\n"
            f"sat -seq 1 {assumptions} -timeout {timeout} miter\n"
            f"sat -verify -tempinduct -prove-asserts {assumptions} "
            f"-maxsteps {steps} -timeout {timeout} miter\n")


def undef_induct_result(text: str) -> dict:
    """{result: equal | differs | open | timeout, length} from an undef_induct_sat_script log (None: no result).
    ``differs``: a compared signal differs within ``length`` cycles of power-up, maybe an internal one, so no
    counterexample at the outputs; ``open``: no difference up to ``steps`` cycles, but the step did not hold."""
    lengths = re.findall(r"Trying induction with length (\d+)", text)
    length = int(lengths[-1]) if lengths else 0
    if "Induction step proven: SUCCESS" in text:
        if "SAT solving finished - model found:" not in text:
            return {"result": "open", "reason": "no satisfiable initial state established", "length": length}
        return {"result": "equal", "length": length}
    if "model found for base case: FAIL" in text:
        return {"result": "differs", "length": length}
    if "Reached maximum number of time steps" in text:
        return {"result": "open", "length": length}
    if "timeout" in text.lower() or "Interrupted" in text:
        return {"result": "timeout", "length": length}
    return {}


def induct_result(text: str) -> dict:
    """{proven, total, unproven: [gold signal]} from an induct_script log (None when it has no final status)."""
    totals = re.findall(r"Found (\d+) \$equiv cells in equiv:", text)
    if not totals:
        return {}
    last = text[text.rfind("Found " + totals[-1] + " $equiv cells in equiv:"):]
    # "Unproven $equiv <cell>: \sa00_sr[2]_gold \sa00_sr[2]_gate" or "...: \text_out_gold [27] \text_out_gate [27]"
    unproven = re.findall(r"Unproven \$equiv \S+: \\?(\S+?)_gold(?: (\[\d+\]))?", last)
    names = [n + (b or "") for n, b in unproven]
    return {"total": int(totals[-1]), "proven": int(totals[-1]) - len(names), "unproven": names}


def _induct(ctx, netlist: str, timeout: int, reset: tuple[str, int] | None = None, macro_sep: str = "__",
            ticks: bool = False) -> dict:
    d, pdk = ctx.design, ctx.pdk
    script, log = ctx.path("equiv_induct.ys"), ctx.path("equiv_induct.log")
    with open(script, "w") as f:
        f.write(induct_script(pdk, d, netlist, ctx.outputs.get("frontend", "yosys"), macro_sep, ticks))
    ok, timed_out = True, False
    try:
        yosys.script(ctx, script, log, ctx.path("equiv_induct.out"), timeout=timeout)
    except Exception as e:  # unproven pairs fail equiv_status -assert; the log tells which
        ok, timed_out = False, "timed out" in str(e)
    text = ""
    if os.path.isfile(log):
        with open(log, errors="replace") as fh:
            text = fh.read()
    r = induct_result(text)
    res = {"method": "induction", "log": log, **{k: r[k] for k in ("total", "proven") if k in r}}
    if ok and r and not r["unproven"]:
        base = _base(ctx, netlist, reset, timeout, macro_sep, ticks)
        res["base"] = base
        undef = None
        if base["result"] != "equal":  # #135: the same pairs, the RTL's never-set registers undefined
            undef = res["undef_induction"] = _undef_induct(ctx, netlist, reset, timeout, macro_sep, ticks)
        if base["result"] == "equal":
            res["result"] = f"equivalent by register correspondence ({r['total']} signal pairs, induction from reset)"
        elif undef["result"] == "equal":
            res["result"] = (f"equivalent by induction from reset ({r['total']} signal pairs, induction length "
                             f"{undef['length']}; undefined RTL values as don't-cares)")
        elif base["result"] == "timeout":
            res["result"] = (f"inconclusive (all {r['total']} signal pairs inductive; the check that they start "
                             f"equal after reset timed out)")
        else:
            res["result"] = f"inconclusive (all {r['total']} signal pairs inductive, but not all equal after reset)"
    elif timed_out:
        res["result"] = "inconclusive (timeout)"
    elif r and r["unproven"]:
        res["result"] = f"inconclusive ({len(r['unproven'])} of {r['total']} signal pairs unproven)"
        res["unproven"] = r["unproven"][:50]
    else:
        raise RuntimeError(f"synth: the induction equivalence check did not run to a result (log {log})")
    return res


def _base(ctx, netlist: str, reset: tuple[str, int] | None, timeout: int, macro_sep: str = "__",
          ticks: bool = False) -> dict:
    """The induction's base: every pair equal in the first ``INDUCT_SEQ`` cycles from reset, for every input
    sequence and power-up state. {result: equal | differs | timeout, ties, log}."""
    import json
    d, pdk = ctx.design, ctx.pdk
    rtlil, js = ctx.path("equiv_base.il"), ctx.path("equiv_base.json")
    script, log = ctx.path("equiv_base.ys"), ctx.path("equiv_base.log")
    with open(script, "w") as f:
        f.write(base_script(pdk, d, netlist, rtlil, js, ctx.outputs.get("frontend", "yosys"), macro_sep, ticks))
    try:
        yosys.script(ctx, script, log, ctx.path("equiv_base.out"), timeout=timeout)
        with open(js) as fh:
            module = json.load(fh)["modules"]["base"]
    except Exception as e:
        if "timed out" in str(e):
            return {"result": "timeout", "log": log}
        raise RuntimeError(f"synth: the equivalence base check did not run (log {log}): {e}") from e
    ties = register_ties(module)
    del module
    sat, sat_log = ctx.path("equiv_base_sat.ys"), ctx.path("equiv_base_sat.log")
    with open(sat, "w") as f:
        f.write(base_sat_script(rtlil, ties, reset, timeout))
    try:
        yosys.script(ctx, sat, sat_log, ctx.path("equiv_base_sat.out"))
    except Exception:
        pass  # the log tells: a model (FAIL) or a timeout
    text = ""
    if os.path.isfile(sat_log):
        with open(sat_log, errors="replace") as fh:
            text = fh.read()
    res = {"ties": len(ties), "depth": INDUCT_SEQ, "reset": f"{reset[0]}={reset[1]}" if reset else None,
           "log": sat_log}
    if "SAT proof finished - no model found: SUCCESS" in text:
        res["result"] = "equal"
    elif "FAIL" in text and "model found" in text:
        res["result"] = "differs"
    elif "timeout" in text.lower() or "Interrupted" in text:
        res["result"] = "timeout"
    else:
        raise RuntimeError(f"synth: the equivalence base check did not run to a result (log {sat_log})")
    for f in (rtlil, js):  # large for a big design; the scripts and logs stay
        try:
            os.remove(f)
        except OSError:
            pass
    return res


def _undef_induct(ctx, netlist: str, reset: tuple[str, int] | None, timeout: int, macro_sep: str = "__",
                  ticks: bool = False) -> dict:
    """Temporal induction over undefined values (#135), when the base from reset does not hold:
    {result: equal | differs | open | timeout | skipped | error, length, log}. Not proven, the bounded check
    decides: ``error`` (the miter could not be built, ``reason``) included."""
    import json
    d, pdk, p = ctx.design, ctx.pdk, ctx.params
    steps = int(p.get("equiv_undef_steps", 3))
    rtlil, js = ctx.path("equiv_undef.il"), ctx.path("equiv_undef.json")
    script, log = ctx.path("equiv_undef.ys"), ctx.path("equiv_undef.log")
    with open(script, "w") as f:
        f.write(undef_induct_script(pdk, d, netlist, rtlil, js, ctx.outputs.get("frontend", "yosys"), macro_sep,
                                    ticks))
    try:
        yosys.script(ctx, script, log, ctx.path("equiv_undef.out"), timeout=timeout)
        with open(js) as fh:
            flops = flop_bits(json.load(fh)["modules"]["miter"])
        xs = gate_x_constants(rtlil)
    except Exception as e:  # not a verdict either way: the bounded check decides, the output says why
        if "timed out" in str(e):
            return {"result": "timeout", "log": log}
        return {"result": "error", "reason": str(e).splitlines()[0][:300] if str(e) else type(e).__name__,
                "log": log}
    res = {"steps": steps, "flops": {s: len(v) for s, v in flops.items()}, "log": log}
    if xs:
        res.update(result="skipped", reason=f"{xs} netlist connection(s) to an undefined constant")
    else:
        sat, sat_log = ctx.path("equiv_undef_sat.ys"), ctx.path("equiv_undef_sat.log")
        with open(sat, "w") as f:
            f.write(undef_induct_sat_script(rtlil, flops, reset, steps, timeout))
        killed = False
        try:  # -timeout bounds each SAT call; the whole check gets the same time
            yosys.script(ctx, sat, sat_log, ctx.path("equiv_undef_sat.out"), timeout=timeout)
        except Exception as e:  # the log tells: proven, a difference, no induction within the steps, or a timeout
            killed = "timed out" in str(e)
        text = ""
        if os.path.isfile(sat_log):
            with open(sat_log, errors="replace") as fh:
                text = fh.read()
        u = undef_induct_result(text) or ({"result": "timeout"} if killed else
                                          {"result": "error", "reason": "no result in the log"})
        res.update(u, log=sat_log)
        if u["result"] == "equal":
            res["initial_state_satisfiable"] = True
    for f in (rtlil, js):
        try:
            os.remove(f)
        except OSError:
            pass
    return res


def equivalence(ctx, netlist: str) -> dict:
    """The synthesized netlist against the RTL (``_equivalence``). Integrated clock-gating cells
    (``clock_gating``) are checked as what they do each cycle, an enable on the flops they gate
    (``ungate_for_equivalence``): Yosys has no function for them. The result then records
    ``clock_gates_as_enables`` (the ICG count and the netlist checked). First, every flop's clock source and
    edge against the RTL's (``check_clocks``, #137): the SAT checks step every flop at once, whatever its
    clock, so a flop on another clock or edge would otherwise pass. With more than one clock domain, each flop
    loads on a transition between samples of its clock. Every clock is free in every step. The result's
    ``clocks`` records ``model``. A clock it cannot trace to a port (one
    made by logic) gives an inconclusive result, not a proof. A design with macros is checked at their boundary
    (#14): both sides are cut at the same macro instances (``compare_macros``), each instance's outputs become
    inputs shared by both and its inputs outputs compared every cycle, so a wrong address, data or control
    connection is found; what the macro does inside is not checked. The result records ``macro_boundary``."""
    d, pdk = ctx.design, ctx.pdk
    std, others = _libs(pdk, d)
    checked, gates = ungate_for_equivalence(netlist, [std, *others], ctx.path(f"{d.top}.equiv.v"))
    clocks = _check_clocks(ctx, checked)
    if clocks.get("result"):  # a clock the check cannot follow: no proof claimed
        p = ctx.params
        res = _on_inconclusive({"result": clocks.pop("result"), "clocks": clocks}, p,
                               int(p.get("equiv_timeout", 600)))
    else:
        ticks = len(clocks.get("domains") or []) > 1
        if ticks:
            from .verdict import CLOCK_MODEL
            clocks["model"] = CLOCK_MODEL
        res = _equivalence(ctx, checked, clocks.get("macro_boundary", {}).get("port_separator", "__"), ticks)
        res["clocks"] = clocks
    if gates:
        res["clock_gates_as_enables"] = {"gates": gates, "netlist": checked}
    if clocks.get("macro_boundary"):
        res["macro_boundary"] = {**clocks["macro_boundary"],
                                 "limits": "the logic around the macros only: their insides are not checked, their "
                                           "outputs are free inputs shared by both sides, their inputs are compared"}
    return res


FLOP_CLOCK = {"$dff": "CLK", "$adff": "CLK", "$sdff": "CLK", "$dffe": "CLK", "$adffe": "CLK", "$sdffe": "CLK",
              "$sdffce": "CLK", "$dffsr": "CLK", "$dffsre": "CLK", "$aldff": "CLK", "$aldffe": "CLK"}


def clocks_script(pdk, d, netlist: str, gold_json: str, gate_json: str, fe: str = "yosys") -> str:
    """Yosys script: the RTL and the netlist each flattened and written as JSON, for ``clock_domains``."""
    gold, gate, _ = _proof_sides(pdk, d, netlist, fe, gate_json + ".lib.json")
    return "\n".join([*gold, f"write_json {ys_path(gold_json)}", "design -reset", *gate, f"write_json {ys_path(gate_json)}", ""])



def clock_domains(module: dict) -> tuple[dict, list]:
    """({(register name, bit): (clock port, port bit, edge)}, [(register, why) untraced]) of a flattened
    module's flops (Yosys JSON). Each clock is followed back through buffers and inverters to an input port;
    an inverter flips the edge. A clock made by other logic, or a constant, is untraced."""
    ports = {}
    for name, pt in module.get("ports", {}).items():
        if pt.get("direction") == "input":
            bits = pt.get("bits", [])
            for i, b in enumerate(bits):  # a bus bit by its index, bit 0 included
                ports[b] = (f"{name}[{i}]" if len(bits) > 1 else name, i)
    names, rank = {}, {}  # a bit's most telling name: a plain wire over a flattened pin (a.B) over $auto
    for n, w in module.get("netnames", {}).items():
        r = (n.startswith("$"), "." in n, (w.get("hide_name") or 0), len(n))
        for i, b in enumerate(w.get("bits", [])):
            if isinstance(b, int) and (b not in rank or r < rank[b]):
                names[b], rank[b] = (n, i), r
    drivers = {}  # bit -> (input bit, inverts) for buffers and inverters; bit -> cell type for any other driver
    for c in module.get("cells", {}).values():
        t, conn = c.get("type", ""), c.get("connections", {})
        if t in ("$_NOT_", "$_BUF_", "$not", "$buf", "$pos"):
            for a, y in zip(conn.get("A", []), conn.get("Y", [])):
                drivers[y] = (a, t in ("$_NOT_", "$not"))
        else:
            for pin, d in (c.get("port_directions") or {}).items():
                if d == "output":
                    for y in conn.get(pin, []):
                        drivers.setdefault(y, t)
    domains, untraced = {}, []
    for cname, c in module.get("cells", {}).items():
        t, conn = c.get("type", ""), c.get("connections", {})
        if t in FLOP_CLOCK:
            pol = c.get("parameters", {}).get("CLK_POLARITY", 1)
            rising = (int(pol, 2) if isinstance(pol, str) else int(pol)) == 1
            clk = conn.get("CLK", [None])[0]
        elif t.startswith("$_") and "DFF" in t:
            rising, clk = t.split("_")[2][:1] == "P", conn.get("C", [None])[0]
        else:
            continue
        q = conn.get("Q", [])
        reg = names.get(q[0], (cname, 0)) if q and isinstance(q[0], int) else (cname, 0)
        bit, hops = clk, 0
        while isinstance(bit, int) and bit not in ports and isinstance(drivers.get(bit), tuple) and hops < 64:
            bit, inv = drivers[bit]
            rising ^= inv
            hops += 1
        for k, qb in enumerate(q):
            key = names.get(qb, (cname, k)) if isinstance(qb, int) else (cname, k)
            if isinstance(bit, int) and bit in ports:
                domains[key] = (*ports[bit], "rise" if rising else "fall")
            else:
                src = drivers.get(bit) if isinstance(bit, int) else f"constant {bit}"
                untraced.append((f"{key[0]}[{key[1]}]", f"clocked by {src or 'an undriven net'}"))
        del reg
    return domains, untraced


def compare_clocks(gold: tuple[dict, list], gate: tuple[dict, list]) -> dict:
    """The netlist's flop clocks against the RTL's (``clock_domains`` of each). Raises when a netlist flop is
    clocked from another port or edge than every RTL flop, or than the RTL register of its name. Returns
    {domains, flops, by_name} or, when either side has a clock made by logic, also ``result``: inconclusive."""
    (gd, gu), (nd, nu) = gold, gate
    domains = sorted(set(gd.values()))
    res = {"domains": [f"{p} {e}" for p, _, e in domains], "flops": len(nd),
           "by_name": sum(1 for k in nd if k in gd)}
    if gu or nu:
        side = "the RTL" if gu else "the netlist"
        who, why = (gu or nu)[0]
        res["untraced"] = [f"{w}: {y}" for w, y in (gu + nu)[:10]]
        res["result"] = (f"inconclusive (clocks: {len(gu) + len(nu)} flop bit(s) clocked by logic, not a port, "
                         f"e.g. {side}'s {who} {why})")
        return res
    allowed = set(gd.values())
    bad = [(k, v, gd.get(k)) for k, v in nd.items() if v not in allowed or (k in gd and gd[k] != v)]
    if bad:
        (k, v, want), more = bad[0], len(bad) - 1
        fmt = lambda x: f"{x[0]} {x[2]}"
        expected = fmt(want) if want else " or ".join(fmt(x) for x in domains) or "no clocked register"
        reg = k[0] if k[0].endswith("]") and not k[1] else f"{k[0]}[{k[1]}]"
        raise RuntimeError(f"synth: equivalence: the netlist's {reg} is clocked by {fmt(v)}, the RTL's "
                           f"{'register of that name' if want else 'registers'} by {expected}"
                           f"{f' ({more} more)' if more else ''}: a different clock or edge, which the SAT "
                           "check cannot see")
    return res


def macro_instances(module: dict, cells, definitions: dict) -> dict:
    """Instance contracts from the elaborated side, before removing any opaque cells."""
    result = {}
    for name, cell in module.get("cells", {}).items():
        kind = cell["type"]
        if kind not in cells:
            continue
        decl = definitions.get(kind, {})
        conn = cell.get("connections", {})
        dirs = cell.get("port_directions", {})
        ports = decl.get("ports", {})
        pins = {pin: (ports.get(pin, {}).get("direction", dirs.get(pin)),
                      len(ports.get(pin, {}).get("bits", conn.get(pin, []))), len(conn.get(pin, [])))
                for pin in set(ports) | set(conn) | set(dirs)}
        result[name] = {"type": kind, "pins": pins, "parameters": cell.get("parameters", {}),
                        "defaults": decl.get("parameter_default_values", {})}
    return result


def compare_macros(gold: dict, gate: dict) -> dict:
    if not (gold or gate):
        return {}
    for name in sorted(set(gold) ^ set(gate)):
        side = "RTL" if name in gold else "netlist"
        raise RuntimeError(f"synth: equivalence: macro instance {name} is only in the {side}")
    unsupported = {}
    unresolved = []
    for name, left in sorted(gold.items()):
        right = gate[name]
        if left["type"] != right["type"]:
            raise RuntimeError(f"synth: equivalence: macro instance {name} is a {left['type']} in the RTL and a "
                               f"{right['type']} in the netlist")
        # Liberty has no HDL parameter defaults. Use the companion declaration when only one side has them.
        defaults = {**right["defaults"], **left["defaults"]}
        rtl_params = {**defaults, **left["defaults"], **left["parameters"]}
        mapped_params = {**defaults, **right["defaults"], **right["parameters"]}
        for key in sorted(rtl_params.keys() | mapped_params.keys()):
            if key not in rtl_params or key not in mapped_params:
                unresolved.append(f"{name}.{key}")
            elif rtl_params[key] != mapped_params[key]:
                raise RuntimeError(f"synth: equivalence: macro instance {name} has different effective parameters: "
                                   f"{key} is {rtl_params[key]} in RTL and {mapped_params[key]} in the netlist")
        for pin in sorted(set(left["pins"]) | set(right["pins"])):
            signatures = [side["pins"].get(pin) for side in (left, right)]
            if any(sig and sig[0] not in ("input", "output") for sig in signatures):
                unsupported[f"{name}.{pin}"] = tuple(sig[0] if sig else "missing" for sig in signatures)
            elif signatures[0] != signatures[1]:
                raise RuntimeError(f"synth: equivalence: macro pin {name}.{pin} differs in direction, width "
                                   f"or connection: RTL {signatures[0]}, netlist {signatures[1]}")
    res = {"instances": len(gold), "pins": sum(len(x["pins"]) for x in gold.values())}
    if unsupported:
        pin = min(unsupported)
        rtl_dir, mapped_dir = unsupported[pin]
        res["result"] = (f"inconclusive (macro boundary: unsupported pin {pin}, RTL {rtl_dir}, "
                         f"netlist {mapped_dir})")
    elif unresolved:
        res["result"] = f"inconclusive (macro boundary: no effective value on both sides for {unresolved[0]})"
    return res


def _macro_separator(macros, occupied):
    """Choose one naming convention for both sides, including collisions between generated names."""
    from itertools import count
    for index in count():
        sep = f"__sipath{index}__" if index else "__"
        generated = [name + sep + pin for name, instance in macros.items() for pin in instance["pins"]]
        if len(set(generated)) == len(generated) and occupied.isdisjoint(generated):
            return sep


def _check_clocks(ctx, netlist: str) -> dict:
    """``compare_clocks`` of the RTL and ``netlist`` (one Yosys run writing both as JSON)."""
    import json
    d, pdk = ctx.design, ctx.pdk
    gj, nj = ctx.path("equiv_clocks_gold.json"), ctx.path("equiv_clocks_gate.json")
    script, log = ctx.path("equiv_clocks.ys"), ctx.path("equiv_clocks.log")
    with open(script, "w") as f:
        f.write(clocks_script(pdk, d, netlist, gj, nj, ctx.outputs.get("frontend", "yosys")))
    try:
        yosys.script(ctx, script, log, ctx.path("equiv_clocks.out"))
        _, others = _libs(pdk, d)
        cells = macro_cells(d, others)
        occupied = set()
        def inventory(path):
            with open(path) as fh:
                modules = json.load(fh)["modules"]
            top = modules[d.top]
            if cells:
                for table in ("ports", "netnames", "cells"):
                    occupied.update(top.get(table, {}))
            return clock_domains(top), macro_instances(top, cells, modules)
        gold, gold_macros = inventory(gj)
        gate, gate_macros = inventory(nj)
        physical = dict(gate_macros)
        if d.rtl_blackboxes and others:
            with open(nj + ".lib.json") as fh:
                lib_modules = json.load(fh)["modules"]
            for name, instance in gate_macros.items():
                model = lib_modules.get(instance["type"])
                if model is not None:
                    pins = {pin: (port["direction"], len(port["bits"]), instance["pins"].get(pin, (None, 0, 0))[2])
                            for pin, port in model["ports"].items()}
                    physical[name] = {**instance, "pins": pins}
    except Exception as e:
        raise RuntimeError(f"synth: the equivalence clock check did not run (log {log}): {e}") from e
    finally:
        for f in (gj, nj, nj + ".lib.json"):
            try:
                os.remove(f)
            except OSError:
                pass
    macros = compare_macros(gold_macros, physical)  # including the separately read Liberty pins
    if physical != gate_macros:
        hdl = compare_macros(gold_macros, gate_macros)
        if hdl.get("result") and not macros.get("result"):
            macros = hdl
    res = compare_clocks(gold, gate)
    if macros:
        macros["port_separator"] = _macro_separator(gold_macros, occupied)
        res["macro_boundary"] = {k: v for k, v in macros.items() if k != "result"}
        if macros.get("result") and not res.get("result"):
            res["result"] = macros["result"]
    return res


def _equivalence(ctx, netlist: str, macro_sep: str = "__", ticks: bool = False) -> dict:
    """The synthesized netlist against the RTL. ``equiv: auto`` (default): register correspondence by
    induction first, and a full proof only with its base: the induction step (``induct_script``: once every
    pair is equal for ``INDUCT_SEQ`` cycles, they stay equal for every input sequence) and the base from reset
    (``_base``: every pair equal in those first cycles, for every input sequence and power-up state). When
    pairs stay unproven, the base does not hold or either times out, the bounded miter from reset for
    ``equiv_depth`` cycles (twice as many samples for multiple domains) decides. A counterexample fails
    the step. A netlist register that powers up in
    a state the RTL cannot be in (#124: an unreset flop where the RTL has a constant) passes the step but
    fails the base, and the bounded check finds the difference. A register synthesis moved through
    logic (aes: the S-box output registered instead of its input) has no RTL register to share its power-up
    value, so the base does not hold there either; induction over undefined values (``_undef_induct``, #135)
    then proves it where the RTL's never-set registers are don't-cares, or else the bounded check decides. ``equiv: bounded``: the
    miter first, induction on its timeout. ``equiv: induct``: induction only. Inconclusive (timeout,
    unproven pairs, no base): reported, ``equiv_on_timeout`` decides."""
    d, pdk, p = ctx.design, ctx.pdk, ctx.params
    from .netlist import read_verilog
    ports = {pt.name for pt in read_verilog(netlist, d.top).ports}
    given = p.get("equiv_reset")
    if given:
        name, _, level = given.partition(":")
        if name not in ports:
            raise ValueError(f"synth: equiv_reset port {name!r} is not a port of {d.top}")
        reset = (name, int(level or 0))
    else:
        reset = find_reset(ports)
        rtl = reset and reset_level_in_rtl([*d.rtl, *d.rtl_verilog], reset[0])
        if rtl and rtl[0] != reset[1]:  # the RTL over the name's guess
            log.info("synth: equivalence reset %s is active %s in the RTL (%s), not as its name suggests",
                     reset[0], "low" if rtl[0] == 0 else "high", rtl[1])
            ctx.outputs["equiv_reset"] = {"port": reset[0], "level": rtl[0],
                                          "from": f"the RTL, not the name: {rtl[1]}"}
            reset = (reset[0], rtl[0])
    depth, timeout = int(p.get("equiv_depth", 10)), int(p.get("equiv_timeout", 600))
    mode = p.get("equiv") or "auto"
    if mode == "induct":
        return _on_inconclusive(_induct(ctx, netlist, timeout, reset, macro_sep, ticks), p, timeout)
    if mode == "auto":
        ind = _induct(ctx, netlist, timeout, reset, macro_sep, ticks)
        if not ind["result"].startswith("inconclusive"):
            return ind
        res = _bounded(ctx, netlist, depth, reset, timeout, macro_sep, ticks)  # a counterexample raises
        res["induction"] = {k: ind[k] for k in ("result", "total", "proven", "unproven", "base", "undef_induction",
                                                "log") if k in ind}
        if res["result"].startswith("inconclusive"):
            res["result"] = f"inconclusive (induction: {ind['result'][len('inconclusive ('):-1]}; bounded: timeout)"
        return _on_inconclusive(res, p, timeout)
    res = _bounded(ctx, netlist, depth, reset, timeout, macro_sep, ticks)
    if res["result"].startswith("inconclusive"):  # no counterexample within the time: prove it another way
        ind = _induct(ctx, netlist, timeout, reset, macro_sep, ticks)
        bounded = {k: res[k] for k in ("result", "depth", "samples", "log") if k in res}
        res = {**ind, "bounded": bounded, "depth": depth, "reset": res["reset"]}
        return _on_inconclusive(res, p, timeout)
    return res


def _bounded(ctx, netlist: str, depth: int, reset: tuple[str, int] | None, timeout: int, macro_sep: str = "__",
             ticks: bool = False) -> dict:
    """The bounded miter from reset: equivalent, or inconclusive (timeout); a counterexample raises.
    The miter is built first (equiv_miter.*: its RTLIL and flop names), then checked (equiv.*)."""
    import json
    d, pdk = ctx.design, ctx.pdk
    rtlil, js = ctx.path("equiv_miter.il"), ctx.path("equiv_miter.json")
    build = ctx.path("equiv_miter.ys")
    with open(build, "w") as f:
        f.write(equiv_script(pdk, d, netlist, rtlil, js, ctx.outputs.get("frontend", "yosys"), macro_sep, ticks))
    try:
        yosys.script(ctx, build, ctx.path("equiv_miter.log"), ctx.path("equiv_miter.out"))
        with open(js) as fh:
            miter = json.load(fh)["modules"].get("miter")
        if miter is None and not os.path.getsize(rtlil):
            raise ValueError("no miter in its RTLIL or JSON")
        # a miter with no flops writes no module (an empty selection): its difference, if any, is combinational
        flops = flop_bits(miter) if miter is not None else {"gold": [], "gate": []}
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"synth: equivalence check did not run to a result: the miter was not built "
                           f"(log {ctx.path('equiv_miter.log')}): {str(e)[:300]}") from e
    # With clk2fflogic, a clock must return to the opposite level between active edges.
    # Budget two samples per depth unit. Reset and idle clocks can reduce the actual edge count.
    steps = 2 * depth if ticks else depth
    bound = f"{steps} samples" if ticks else f"{depth} cycles"
    script = ctx.path("equiv.ys")
    with open(script, "w") as f:
        f.write(bounded_sat_script(rtlil, flops, steps, reset, timeout))
    log = ctx.path("equiv.log")
    try:
        yosys.script(ctx, script, log, ctx.path("equiv.out"))
    except Exception:
        pass  # the log tells: a counterexample (FAIL) or a timeout
    finally:
        for f in (rtlil, js):  # large (picorv32: 18 MB of RTLIL), and the scripts rebuild them
            if os.path.isfile(f):
                os.remove(f)
    text = ""
    if os.path.isfile(log):
        with open(log, errors="replace") as fh:
            text = fh.read()
    res = {"depth": depth, "reset": f"{reset[0]}={reset[1]}" if reset else None, "log": log,
           "flops": {k: len(v) for k, v in flops.items()}}
    if ticks:
        res["samples"] = steps
    if "SAT proof finished - no model found: SUCCESS" in text:
        if "SAT solving finished - model found:" not in text:  # the assumptions contradict: a proof of nothing
            raise RuntimeError(f"synth: equivalence check did not run to a result: no power-up state satisfies "
                               f"its assumptions (log {log})")
        res["result"] = f"equivalent for {bound} from reset"
    elif "FAIL" in text and "model found" in text:
        tail = text[text.rfind("Time Signal Name"):][:3000] if "Time Signal Name" in text else text[-3000:]
        hint = "" if reset else (" (no reset port recognised, so the RTL's registers start undefined and the "
                                 "netlist's at any value; name it with equiv_reset, e.g. PRESETn:0)")
        raise RuntimeError(f"synth: the netlist differs from the RTL within {bound} from reset{hint} "
                           f"(log {log}):\n{tail}")
    elif "timeout" in text.lower() or "Interrupted" in text:
        res["result"] = "inconclusive (timeout)"
    else:
        raise RuntimeError(f"synth: equivalence check did not run to a result (log {log})")
    return res


def _on_inconclusive(res: dict, p: dict, timeout: int) -> dict:
    if not res["result"].startswith("inconclusive"):
        return res
    policy = p.get("equiv_on_timeout", "warn")
    if policy == "fail":
        raise RuntimeError(f"synth: the equivalence check is {res['result']} (timeout {timeout} s; "
                           f"equiv_on_timeout: fail; log {res.get('log')})")
    res["on_timeout"] = policy
    return res


def liberty_stubs(paths, names) -> str:
    """Empty Verilog modules (ports and directions, buses with their widths)
    for the Liberty cells ``names``: Verilator needs a module for every
    instance, Yosys's black boxes are not visible to it."""
    out, want = [], set(names)
    for p in paths:
        with open(p, errors="replace") as f:
            text = f.read()
        widths = {m.group(1): int(m.group(2)) for m in
                  re.finditer(r'type\s*\(\s*"?(\w+)"?\s*\)\s*\{[^}]*?bit_width\s*:\s*(\d+)', text)}
        marks = list(re.finditer(r'^\s*cell\s*\(\s*"?([^")\s]+)"?\s*\)', text, re.M))
        for k, m in enumerate(marks):
            if m.group(1) not in want:
                continue
            want.discard(m.group(1))
            body = text[m.end():marks[k + 1].start() if k + 1 < len(marks) else len(text)]
            ports = []
            for pm in re.finditer(r'^\s*(pin|bus)\s*\(\s*"?([^")\s]+)"?\s*\)\s*\{', body, re.M):
                rest = body[pm.end():pm.end() + 600]
                dm = re.search(r'direction\s*:\s*"?(\w+)', rest)
                direction = {"input": "input", "output": "output"}.get(dm.group(1) if dm else "", "inout")
                width = 1
                if pm.group(1) == "bus":
                    bt = re.search(r'bus_type\s*:\s*"?(\w+)', rest)
                    width = widths.get(bt.group(1), 1) if bt else 1
                name = pm.group(2)
                if pm.group(1) == "pin" and "[" in name:
                    continue  # a bit of a bus already declared
                ports.append((direction, width, name))
            decl = ", ".join(f"{dr} {'[%d:0] ' % (w - 1) if w > 1 else ''}{n}" for dr, w, n in ports)
            out.append(f"module {m.group(1)}({decl});\nendmodule")
    return "\n".join(out) + ("\n" if out else "")


def verilator_binary(ctx) -> list[str] | None:
    """How to run Verilator here: a native tool, the host's, or the image's
    (checked with --version); None when there is none."""
    r = _runner(ctx)
    candidate = os.environ.get("SIPATH_QUALIFY_IMAGE")
    if candidate:
        if r.kind != "docker" or r.image != candidate or r.native_tools:
            raise RuntimeError("qualification requires the candidate Docker runner without native tool overrides")
        return ["verilator"]  # missing or broken lint must fail, including in auto mode
    if "verilator" in (getattr(r, "native_tools", None) or {}):
        return ["verilator"]
    host = shutil.which("verilator")
    if host:
        return [host]
    try:
        run_tool(ctx, ["verilator", "--version"], ctx.path("probe_verilator.log"), timeout=300)
        return ["verilator"]
    except Exception:
        return None


def verilator_lint(ctx) -> dict:
    """Verilator --lint-only -Wall on the RTL; Liberty cells and macros the RTL
    instantiates get stub modules. {"warnings": n, "by_code": {...}, "log": ...};
    errors fail the step."""
    d, pdk = ctx.design, ctx.pdk
    binary = verilator_binary(ctx)
    if binary is None:
        return {"skipped": "no verilator (host, native tool or image)"}
    host = binary[0] != "verilator"
    defs = [f"-D{k}" + (f"={v}" if v not in ("", None) else "") for k, v in d.rtl_defines.items()]
    # Resolve siblings at each include site. Promoting source directories
    # to global search roots can shadow a nested header's own siblings.
    incs = ["--relative-includes", *(f"-I{i}" for i in d.rtl_includes)]
    log, stubs = ctx.path("verilator.log"), ctx.path("verilator_stubs.v")
    std, others = _libs(pdk, d)
    known = _liberty_cells([std, *others])
    extra, out, stubbed = [], "", set()
    # again with stubs while each run names library modules it could not find: some Verilator
    # releases (5.032, the tools image's) report one missing module per run, others all of them
    while True:
        # an unknown /*verilator ...*/ comment (another tool version's pragma, e.g. ORFS's
        # "-xinit: zeros") is a counted warning, not a design error
        # -Wfuture allows older Verilator releases that do not define this diagnostic.
        # --no-timing: delays (`q <= #1 d`) are ignored, as synthesis ignores them; without it
        # Verilator 5.032 (the tools image's) stops on them with NEEDTIMINGOPT, where 5.050 does not
        args = [*binary, "--lint-only", "-Wall", "-Wno-fatal", "--no-timing", "-Wfuture-BADVLTPRAGMA",
                "-Wwarn-BADVLTPRAGMA", "--top-module", d.top,
                *defs, *incs, *(f"-G{k}={v}" for k, v in _parameters(d)), *extra, *d.rtl, *d.rtl_blackboxes, *d.rtl_verilog]
        if host:
            from .tools import process
            r = process.run(args, log, cwd=ctx.dir, timeout=600, tracker=getattr(ctx, "processes", None))
            out, rc = r.output, (r.rc if not r.timed_out else 1)
        else:
            try:
                out, rc = run_tool(ctx, args, log), 0
            except Exception as e:
                out, rc = str(e), 1
                if os.path.isfile(log):
                    with open(log, errors="replace") as fh:
                        out = fh.read()
        # Verilator can canonicalize a file symlink found via relative
        # lookup, losing its sibling directory. Looking it up via -I
        # retains the spelling. Only retry roots with actual symlink includes.
        if rc and "Cannot find include file" in out:
            from .fingerprint import _rtl_include_files
            roots = set()
            _rtl_include_files(d, link_roots=roots)
            extra_dirs = [f"-I{i}" for i in sorted(roots) if f"-I{i}" not in incs]
            if extra_dirs:
                incs.extend(extra_dirs)
                continue
        # Verilator writes some characters as __0<hex> (a double underscore: ___05F)
        missing = sorted({re.sub(r"__0([0-9A-Fa-f]{2})", lambda h: chr(int(h.group(1), 16)), n)
                          for n in re.findall(r"(?:Cannot find file containing module|Can't resolve module reference): '([^']+)'", out)})
        if missing and set(missing) <= set(known) and not set(missing) <= stubbed:
            stubbed |= set(missing)  # grows every pass and is bounded by the Liberty's cells
            with open(stubs, "w") as f:
                f.write(liberty_stubs([std, *others], sorted(stubbed)))
            extra = [stubs]
            continue
        break
    errors = [ln for ln in out.splitlines() if ln.startswith("%Error")]
    by_code = {}
    for code in re.findall(r"^%Warning-(\w+):", out, re.M):
        by_code[code] = by_code.get(code, 0) + 1
    if errors or rc != 0:
        raise RuntimeError(f"synth: Verilator lint errors (log {log}):\n" + "\n".join(errors[:10] or out.splitlines()[-10:]))
    return {"warnings": sum(by_code.values()), "by_code": by_code, "log": log, "stubs": sorted(stubbed)}


STA_TCL = """{lefs}
read_liberty {std}
{others}
read_verilog {netlist}
link_design {top}
{constraints}
{sdc}
{wire_load}
puts "SYNTHSTA [sta::worst_slack -max] [sta::total_negative_slack -max]"
{evaluate}"""


def timing_corner(pdk, name: str | None = None):
    """The corner synthesis is judged at: ``name``, else the worst-setup corner
    of the PDK's optimization set (the slow process), else the typical one."""
    if not pdk.corners:
        return None
    cs = pdk.signoff_corners()
    if name:
        by = {c.name: c for c in cs}
        if name not in by:
            raise ValueError(f"synth: timing_corner {name!r} is not a corner of {pdk.name}: {sorted(by)}")
        return by[name]
    slow = [c for c in pdk.analysis_corners() if c.process.lower().startswith("ss")]
    return slow[0] if slow else pdk.typical()


def map_corner(pdk, name: str | None = None):
    """The corner whose Liberty synthesis maps with: ``name``, ``typical`` for
    the typical one, else (default) the corner it is judged at, the slow one:
    on the 16-design bench that met timing on 12 designs against 10 when
    mapping at the typical corner, slack better on 14."""
    if not pdk.corners:
        return None
    if name == "typical":
        return pdk.typical()
    return timing_corner(pdk, name)


def _corner_libs(pdk, d, corner) -> tuple[str, list[str]]:
    """(standard-cell Liberty, other Liberty files) at ``corner`` (None: the PDK's single Liberty)."""
    if corner is None:
        return _libs(pdk, d)
    others = list(d.extra_libs)
    for m in d.macros:
        if isinstance(m.lib, dict):
            others.append(m.lib.get(corner.name) or m.lib.get(corner.process) or next(iter(m.lib.values())))
        elif m.lib:
            others.append(m.lib)
    return corner.liberty, list(dict.fromkeys(others))


def default_wire_load(liberty: str) -> str | None:
    """The Liberty's ``default_wire_load`` model name, if it has one."""
    with open(liberty, errors="replace") as f:
        head = f.read(200000)
    m = re.search(r'default_wire_load\s*:\s*"?([^";\s]+)', head)
    return m.group(1) if m else None


def synth_timing(ctx, netlist: str) -> dict:
    """Setup WNS/TNS of the synthesized netlist: OpenSTA at the slow corner
    (``timing_corner``) with the SDC and the Liberty's wire-load model (a
    pre-placement estimate, comparable across synthesis variants, judged the
    way synth_flow found reliable). Unconstrained designs give None.
    ``constraints``: the SDC as OpenSTA evaluated it (sipath.constraints). ``coverage``: what it constrains
    (sipath.coverage)."""
    from . import constraints, coverage
    from .tools.openroad.tcl import constraints_setup, design_lefs
    d, pdk = ctx.design, ctx.pdk
    corner = timing_corner(pdk, (ctx.params or {}).get("timing_corner"))
    std, others = _corner_libs(pdk, d, corner)
    wl = default_wire_load(std)
    script, applied = ctx.path("synth_sta.tcl"), ctx.path("applied.sdc")
    evaluate = constraints.evaluate_tcl(applied) + "\n" + coverage.record_tcl(applied)
    with open(script, "w") as f:
        lefs = design_lefs(pdk, d)
        f.write(STA_TCL.format(lefs="\n".join(f"read_lef {q(x)}" for x in lefs), std=q(std),
                               others="\n".join(f"read_liberty {q(o)}" for o in others), netlist=q(netlist),
                               top=d.top, sdc=constraints.read_tcl(d.sdc), evaluate=evaluate, constraints="\n".join(constraints_setup(pdk, d)),
                               wire_load=f"set_wire_load_mode top\nset_wire_load_model -name {wl}" if wl else ""))
    binary = getattr(_runner(ctx), "binary", None) or "openroad"
    out = run_tool(ctx, [binary, "-no_init", "-no_splash", "-exit", script], ctx.path("synth_sta.log"), timeout=1800)
    m = re.search(r"SYNTHSTA (\S+) (\S+)", out)
    if not m:
        raise RuntimeError(f"synth: no timing estimate (log {ctx.path('synth_sta.log')})")
    num = lambda x: round(float(x), 4) if abs(float(x)) < 1e29 else None  # noqa: E731
    evaluated = constraints.parse(out, applied, _liberty_load_unit_ff(std))
    covered = coverage.parse(out, applied, d.sdc, evaluated)
    if "timing" in covered:
        covered["timing"].update(kind="estimate", parasitics=f"wire load {wl}" if wl else "no wires")
    return {"wns_ns": num(m.group(1)), "tns_ns": num(m.group(2)), "corner": corner.name if corner else None,
            "wire_load": wl, "constraints": evaluated, "coverage": covered}


def _liberty_cells(paths) -> dict[str, bool]:
    """{cell: sequential} of the Liberty files (sequential: has an ff or latch group)."""
    return {name: bool(re.search(r"\b(?:ff|latch|ff_bank|latch_bank)\s*\(", body))
            for name, body in _liberty_groups(paths)}


def clock_gate_cells(paths) -> dict[str, str]:
    """{cell: clock_gating_integrated_cell kind} of the Liberty files' integrated clock-gating cells."""
    cells = {}
    for name, body in _liberty_groups(paths):
        kind = re.search(r'clock_gating_integrated_cell\s*:\s*"?([^";\s]+)', body)
        if kind:
            cells[name] = kind[1]
    return cells


def clock_gate_problems(d, pdk, p) -> list[str]:
    """Why clock_gating could insert nothing: the mapping Liberty has no clock-gating cell synthesis may use.
    Yosys would only warn, and the netlist would have no clock gate."""
    if not p.get("clock_gating"):
        return []
    lib, _ = _corner_libs(pdk, d, map_corner(pdk, p.get("map_corner")))
    if not lib or not os.path.isfile(lib):
        return []  # a PDK only the runner sees: synthesis checks the netlist
    found, banned = sorted(clock_gate_cells([lib])), dont_use(pdk, d)
    if any(not any(fnmatch.fnmatchcase(c, pat) for pat in banned) for c in found):
        return []
    if not found:
        return [f"clock_gating: {os.path.basename(lib)} has no integrated clock-gating cell"]
    listed = [c for c in found if c in pdk.exclude and c not in d.allow_excluded]
    how = (f"the PDK excludes {', '.join(listed)} from place and route (allow_excluded in the design file lifts that)"
           if listed else "dont_use names them")
    return [f"clock_gating: none of the library's clock-gating cells may be used ({', '.join(found)}): {how}"]


def _cell_bodies(paths, names) -> dict[str, str]:
    """The first Liberty definition of each requested cell."""
    out = {}
    for name, body in _liberty_groups(paths):
        if name in names and name not in out:
            out[name] = body
    return out


def _flop_pins(body: str) -> dict | None:
    """{clock, edge, d, q, inverted} of a single-bit flop's Liberty text (its ff group: clock pin and edge, the
    data pin when next_state is one pin, the output that is the state or its inverse); None for anything else."""
    ff = re.search(r'\bff\s*\(\s*"?(\w+)"?\s*,\s*"?(\w+)"?\s*\)\s*\{(.*?)\}', body, re.S)
    if not ff:
        return None
    state, nstate, group = ff.groups()
    clk = re.search(r'clocked_on\s*:\s*"\s*(!?)\s*\(?\s*(\w+)\s*\)?\s*"', group)
    nxt = re.search(r'next_state\s*:\s*"\s*\(?\s*(\w+)\s*\)?\s*"', group)
    if not clk or not nxt:
        return None
    outs = dict(re.findall(r'pin\s*\(\s*"?(\w+)"?\s*\)\s*\{[^{}]*?direction\s*:\s*"?output"?;[^{}]*?'
                           r'function\s*:\s*"\s*\(?\s*(\w+)\s*\)?\s*"', body, re.S))
    q = next((pin for pin, fn in outs.items() if fn == state), None)
    qn = next((pin for pin, fn in outs.items() if fn == nstate), None)
    if not (q or qn):
        return None
    return {"clock": clk.group(2), "edge": "fall" if clk.group(1) else "rise", "d": nxt.group(1),
            "q": q or qn, "inverted": q is None}


ICG_EDGE = {"latch_posedge": "rise", "latch_negedge": "fall"}  # the latch-based ICG kinds the model covers
_NOT_INSTANCES = ("module", "input", "output", "inout", "wire", "assign", "reg", "endmodule")


def _icg_pins(body: str) -> dict:
    """{clock, enable, out}: the pins of a Liberty ICG marked clock_gate_clock_pin / _enable_pin / _out_pin."""
    pins = {}
    for role in ("clock", "enable", "out"):
        m = re.search(rf'pin\s*\(\s*"?(\w+)"?\s*\)\s*\{{[^{{}}]*?clock_gate_{role}_pin\s*:\s*"?true', body, re.S)
        if m:
            pins[role] = m.group(1)
    return pins


def ungate_for_equivalence(netlist: str, liberty_paths, out: str) -> tuple[str, int]:
    """A copy of ``netlist`` for the equivalence check with each integrated clock-gating cell written as what it
    does each cycle: an enable on the flops it gates. Each such flop is clocked by the ICG's own clock and loads
    ``GATE ? D : Q`` (Yosys's ``$_MUX_``, so the copy stays structural; read it with ``read_verilog -icells``).
    That is the cycle behaviour of a latch-based ICG whose clock-gating setup and hold (checked by static timing)
    are met: an edge passes when GATE was high before it. Yosys has no function for the ICG (a state table), so
    the check could not read it otherwise. Returns (path, ICGs rewritten); the netlist itself when it has none.
    Raises for anything the model does not cover: an ICG kind other than latch_posedge/negedge, an ICG clocked
    by another one's output, or a gated clock reaching anything but the clock pin of a single-bit flop of the
    ICG's edge whose next state is one pin."""
    with open(netlist) as f:
        text = f.read()
    icgs = clock_gate_cells(liberty_paths)
    if not any(cell in text for cell in icgs):
        return netlist, 0
    # Use bit-level connectivity for validation; keep the original spelling of pin
    # expressions for editing. Multiple instances can share a line in structural Verilog.
    from .netlist import parse_verilog, without_comments
    text = without_comments(text)
    if len(re.findall(r"\bmodule\s+", text)) != 1:
        raise RuntimeError("synth: gated-clock rewriting needs a single flat module")
    mod = parse_verilog(text, keep_escapes=True, assign_constants=True)
    if not any(i.cell in icgs for i in mod.instances):
        return netlist, 0
    if not mod.ports:
        raise RuntimeError("synth: gated-clock rewriting needs a flat module with explicit port declarations")
    inst_re = re.compile(r"(?:^|(?<=;))(\s*)([^\s;()]+)\s+([^\s;()]+)\s*\(([^;]*)\)\s*;", re.M)
    pin_re = re.compile(r"\.(\w+)\s*\(([^()]*)\)")
    # Preserve parameterized macros verbatim while locating cell names and pins. Blanking bindings keeps
    # offsets into the original text valid, including when a parameter contains nested parentheses.
    structural = text
    for binding in {inst.parameters for inst in mod.instances if inst.parameters}:
        structural = structural.replace(binding, " " * len(binding))
    insts = [(m, m.group(2), {k: v.strip() for k, v in pin_re.findall(m.group(4))})
             for m in inst_re.finditer(structural) if m.group(2) not in _NOT_INSTANCES]
    gates = [(m, cell, pins) for m, cell, pins in insts if cell in icgs]

    def identifier(name):
        return name.lstrip("\\") if re.fullmatch(r"\\?[A-Za-z_][\w$]*", name) else name.rstrip()

    instances = {identifier(i.name): i for i in mod.instances}
    if (len(instances) != len(insts)
            or {(identifier(m.group(3)), cell) for m, cell, _ in insts} != {(n, i.cell) for n, i in instances.items()}):
        raise RuntimeError("synth: cannot identify every instance in the gated netlist")

    def connections(m):
        return instances[identifier(m.group(3))].conns

    bodies = _cell_bodies(liberty_paths, {cell for _, cell, _ in insts})
    gated = {}  # gated clock net -> (ICG clock net, enable net, edge, ICG instance)
    # Skip suffixes used by existing wires, ports or instances, including escaped
    # spellings of simple identifiers. All four generated names share a suffix.
    occupied = set(re.findall(r"\bcg_(?:d|mux|q|not)_([0-9]+)\b", text))
    next_suffix = 0
    for m, cell, pins in gates:
        roles, edge = _icg_pins(bodies.get(cell, "")), ICG_EDGE.get(icgs[cell])
        if edge is None or len(roles) != 3:
            raise RuntimeError(f"synth: equivalence: clock gate {m.group(3)} ({cell}, {icgs[cell]}) is not a "
                               "latch-based ICG with clock, enable and output pins")
        clk, en, gclk = (pins.get(roles[r]) for r in ("clock", "enable", "out"))
        if not (clk and en and gclk):
            raise RuntimeError(f"synth: equivalence: clock gate {m.group(3)} ({cell}) has an open pin")
        bit = connections(m).get(roles["out"])
        if bit is None or bit in gated:
            raise RuntimeError(f"synth: ambiguous output of clock gate {m.group(3)}")
        gated[bit] = (clk, en, edge, m.group(3))
    # A continuous assignment propagates its RHS to its LHS. Follow all fanout,
    # including chained aliases, concatenations, and part selects decoded by the parser.
    aliases, driven = {}, set()
    for lhs, rhs in mod.assigns:
        aliases.setdefault(rhs, []).append(lhs)
        driven.add(lhs)
    if gated.keys() & driven:
        raise RuntimeError("synth: clock gate output has another driver")
    todo = list(gated)
    while todo:
        bit = todo.pop()
        for lhs in aliases.get(bit, ()):
            if lhs in gated:
                raise RuntimeError(f"synth: multiple drivers of gated clock {lhs}")
            gated[lhs] = gated[bit]
            todo.append(lhs)
    # An alias of an unrelated signal must not also drive a gated-clock alias.
    if any(lhs in gated and rhs not in gated for lhs, rhs in mod.assigns):
        raise RuntimeError("synth: multiple drivers of gated clock alias")
    exposed = gated.keys() & mod.port_bits().keys()
    if exposed:
        raise RuntimeError(f"synth: gated clock reaches module port {sorted(exposed)[0]}")
    for m, cell, pins in gates:
        roles = _icg_pins(bodies[cell])
        nets = connections(m)
        if nets.get(roles["clock"]) in gated:
            raise RuntimeError(f"synth: equivalence: clock gate {m.group(3)} is clocked by another clock gate")
        if any(net in gated for pin, net in nets.items() if pin != roles["out"]):
            raise RuntimeError(f"synth: gated clock reaches a control pin on clock gate {m.group(3)}")
    edits, decls = [], []
    for m, cell, pins in insts:
        hits = [(pin, net) for pin, net in connections(m).items() if net in gated]
        if cell in icgs or not hits:
            continue
        fp = _flop_pins(bodies.get(cell, ""))
        pin, gclk = hits[0]
        clk, en, edge, icg = gated[gclk]
        if len(hits) > 1 or fp is None or pin != fp["clock"] or fp["edge"] != edge or \
                fp["d"] not in pins or fp["q"] not in pins:
            raise RuntimeError(f"synth: equivalence: the gated clock of {icg} reaches {m.group(3)} ({cell}) "
                               f"pin {', '.join(h[0] for h in hits)}: not the clock pin of a single-bit {edge}-edge "
                               "flop the enable model covers")
        while str(next_suffix) in occupied:
            next_suffix += 1
        k = next_suffix
        next_suffix += 1
        d, q = pins[fp["d"]], pins[fp["q"]]
        hold = q
        if fp["inverted"]:  # the flop's only output is the inverted state: hold its inverse
            hold = f"cg_q_{k}"
            decls.append(f"  wire {hold};\n  \\$_NOT_ cg_not_{k} (.A({q} ), .Y({hold}));\n")
        decls.append(f"  wire cg_d_{k};\n  \\$_MUX_ cg_mux_{k} (.A({hold} ), .B({d} ), .S({en} ), .Y(cg_d_{k}));\n")
        block = re.sub(rf"\.{pin}\s*\(\s*{re.escape(pins[pin])}\s*\)", lambda _: f".{pin}({clk} )", text[m.start():m.end()],
                       count=1)  # (a function: an escaped net name keeps its backslash)
        block = re.sub(rf"\.{fp['d']}\s*\(\s*{re.escape(d)}\s*\)", lambda _: f".{fp['d']}(cg_d_{k})", block,
                       count=1)
        edits.append((m.start(), m.end(), block))
    for m, cell, _ in gates:
        edits.append((m.start(), m.end(), f"{m.group(1)}/* {cell} {m.group(3)}: an enable on the flops it gates */"))
    first = insts[0][0].start()  # the new nets are declared before the first instance
    edits.append((first, first, "".join(decls)))
    for start, end, repl in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        text = text[:start] + repl + text[end:]
    with open(out, "w") as f:
        f.write(text)
    return out, len(gates)


def _evaluate_before_mapping(ctx, fe: str) -> dict:
    """The SDC evaluated on a netlist mapped quickly by the same front end (sipath.constraints): its registers
    and ports have the names the recipes' netlists will have, so constraints on them resolve."""
    d, pdk, p = ctx.design, ctx.pdk, ctx.params
    view = _view(ctx, ctx.path("constraints"))
    out, script = view.path(f"{d.top}.v"), view.path("synth.ys")
    with open(script, "w") as f:
        f.write(synth_script(pdk, d, out, None, p.get("port_buffers", True), fe, bool(p.get("retime", False)),
                             p.get("synth_opts") or (), bool(p.get("keep_names", True)), None,
                             bool(p.get("synth_abc", False)), map_corner(pdk, p.get("map_corner")),
                             int(p.get("clock_gating_min_flops", 3)) if p.get("clock_gating") else None))
    yosys.script(view, script, view.path("synth.log"), view.path("synth.out"))
    strip_signed(out)
    return synth_timing(view, out)


def _view(ctx, wdir: str):
    """The context of one mapping, working in ``wdir``."""
    import types
    os.makedirs(wdir, exist_ok=True)
    return types.SimpleNamespace(dir=wdir, path=lambda n: os.path.join(wdir, n), design=ctx.design, pdk=ctx.pdk,
                                 params=ctx.params, runner=getattr(ctx, "runner", None),
                                 config=getattr(ctx, "config", None), session=getattr(ctx, "session", None))


def _recipe_sweep(ctx, names, run):
    """Keep internal recipe parallelism within this attempt's allocation."""
    from concurrent.futures import ThreadPoolExecutor
    # the attempt's share (Ctx.threads, set by the scheduler), else the configured count
    budget = (getattr(ctx, "threads", None) or getattr(ctx, "job_threads", None)
              or getattr(getattr(ctx, "config", None), "threads", 1) or 1)
    workers = min(len(names), 6, max(1, int(budget)))
    ctx.metrics["synth_recipe_workers"] = workers
    with ThreadPoolExecutor(max_workers=workers) as executor:
        return list(executor.map(run, names))


def synth(ctx):
    """RTL to a flat gate-level netlist (Yosys), then the netlist checked
    against the RTL (equivalence from reset, bounded). ABC maps with each
    recipe of ``abc_sweep`` (or ``abc`` alone) and ``synth_select`` keeps one.
    params: see sipath.params (synth)."""
    from .netlist import read_verilog
    if getattr(ctx.design, "rtl_generator", None):
        from dataclasses import replace
        try:
            generated = ctx.ancestor_output("generated_rtl")
        except KeyError as exc:
            raise ValueError(f"synth needs the output of {ctx.design.rtl_generator} in its ancestry") from exc
        if not isinstance(generated, list) or not generated or not all(isinstance(p, str) for p in generated):
            raise ValueError("generated_rtl must be a nonempty list of Verilog paths")
        ctx = replace(ctx, design=replace(ctx.design, rtl=generated))
    d, pdk, p = ctx.design, ctx.pdk, ctx.params
    if not d.rtl:
        raise ValueError("synth: the design has no rtl files")
    for f in [*d.rtl, *d.rtl_blackboxes, *d.rtl_verilog]:
        if not os.path.isfile(f):
            raise FileNotFoundError(f"synth: RTL file {f} not found")
    fe = frontend(ctx)
    ctx.outputs["frontend"] = fe
    ctx.metrics["frontend"] = fe.split("-")[0]
    if p.get("clock_gating"):
        if problems := clock_gate_problems(d, pdk, p):
            raise ValueError(f"synth: {problems[0]}")
        _require_clockgate(ctx)
    if p.get("lint", True):
        script, lint_d = ctx.path("lint.ys"), _strict_nets(ctx, d, fe)
        with open(script, "w") as f:
            f.write(lint_script(pdk, lint_d, fe))
        log = ctx.path("lint.log")
        try:
            yosys.script(ctx, script, log, ctx.path("lint.out"))
        except Exception as e:
            nolib = [m.inst for m in d.macros if not m.lib]
            if nolib and "is not part of the design" in str(e):
                raise RuntimeError(f"{e}\nmacros without a Liberty model: {nolib}; give each a lib, define it in "
                                   "the RTL, or set auto_blackbox: true (design or macro) for a black-box model "
                                   "written from its LEF") from e
            if named := _slang_errors(log):  # with -q Yosys's output only says that slang failed
                raise RuntimeError(f"{e}\n" + "\n".join(named[:5])) from e
            raise
        if loops := _module_loops(ctx, pdk, lint_d, fe):
            raise RuntimeError(f"lint: {len(loops)} combinational loop(s) through several modules "
                               f"({ctx.path(LINT_LOOPS)}):\n{loops[0].rstrip()}")
        with open(log, errors="replace") as f:
            warnings = [ln.strip() for ln in f if ln.startswith("Warning:")]
        ctx.metrics["lint_warnings"] = len(warnings)
        ctx.outputs["lint_warnings"] = warnings[:50]
        if warnings and p.get("lint_strict", False):
            raise RuntimeError(f"lint: {len(warnings)} warning(s) (lint_strict), e.g. {warnings[:3]}")
    if p.get("verilator", "auto") != "off":
        v = verilator_lint(ctx)
        if "skipped" in v and p.get("verilator") == "on":
            raise RuntimeError(f"synth: verilator: on, but {v['skipped']}")
        ctx.outputs["verilator"] = v
        if "warnings" in v:
            ctx.metrics["verilator_warnings"] = v["warnings"]
            if v["warnings"] and p.get("lint_strict", False):
                raise RuntimeError(f"lint: {v['warnings']} Verilator warning(s) (lint_strict): {v['by_code']}")
    from . import constraints, coverage, scores
    std, _ = _libs(pdk, d)
    early: dict = {}  # the evaluation before mapping, if anything needs it

    def evaluate():
        early.update(early or _evaluate_before_mapping(ctx, fe))
        return early["constraints"]
    if (getattr(d, "constraint_coverage", None) or {}).get("require"):  # what it requires fails here, not after routing
        try:
            evaluate()
        except Exception as e:  # noqa: BLE001 - the tool's own reason, without its stack trace
            raise coverage.CoverageError(f"synth: constraint_coverage: the SDC cannot be evaluated: "
                                         f"{constraints.failure(e)}") from e
    given = constraints.abc_inputs(d, pdk, p, _liberty_load_unit_ff(std), evaluate)
    first = coverage.finish(ctx, "before mapping", early["coverage"], ctx.path("constraints/coverage.json")) \
        if early else None
    ctx.outputs["abc_inputs"] = given
    period, target = given["period_ps"], given["target_ps"]
    constr = None  # written into each recipe's own directory (its container's working mount)
    if given["driving_cell"]:
        constr = f"set_driving_cell {given['driving_cell']}\nset_load {given['load_ff']}\n"
        ctx.outputs["abc_boundary"] = {"driving_cell": given["driving_cell"], "load_ff": given["load_ff"]}
    names = sweep_recipes(p)
    if len(names) == 1:
        ctx.metrics["synth_recipe_workers"] = 1
        results = [_synth_one(ctx, names[0], ctx.dir, fe, target, constr, period)]
    else:  # one mapping per recipe, side by side; synth_select picks, the winner alone is proven equivalent
        results = _recipe_sweep(ctx, names, lambda n: _synth_one(
            ctx, n, ctx.path(os.path.join("abc", n)), fe, target, constr, period))
    ok = [r for r in results if not r.error]
    if not ok:
        raise RuntimeError("synth: no recipe produced a netlist:\n" + "\n".join(f"  {r.params['abc']}: {r.error}"
                                                                             for r in results))
    win, why = (ok[0], "the only recipe") if len(results) == 1 else \
        scores.synth_select(ok, p.get("synth_fallback", "best_slack"))
    if win is None:
        raise RuntimeError(f"synth: no recipe selected ({why})")
    if lost := [r for r in results if r.error]:  # the others were never compared
        why += f"; {len(lost)} of {len(results)} recipes failed"
        given["notes"].append(f"{len(lost)} of {len(results)} recipes failed and were not compared, e.g. "
                              f"{lost[0].params['abc']}: {lost[0].error}")
    ctx.metrics["synth_recipes_failed"] = len(lost)
    out = ctx.path(f"{d.top}.synth.v")
    if win.out != out:
        import shutil as _sh
        _sh.copyfile(win.out, out)
        _sh.copyfile(win.out + ".stat", out + ".stat")
    ctx.metrics.update(win.metrics)
    ctx.outputs.update(checkpoint=out, netlist=out, synth_log=win.log, synth_script=win.script)
    if intent := power_domains.resolve(d, pdk):
        cells = power_domains.check_members(intent, [i.name for i in read_verilog(out, d.top).instances])
        power_domains.write_record(ctx, intent, "synth", cells=cells)
        crossings.before_layout(ctx, "synth", out, described(ctx.pdk, d))
    if getattr(ctx.design, "pin_placement", None):
        ctx.design.check_pin_names(out, ctx.pdk)
    if win.timing:
        evaluated, covered = win.timing.pop("constraints"), win.timing.pop("coverage")
        ctx.outputs.update(synth_timing=win.timing, constraints={"stage": "synth", "sdc": d.sdc, **evaluated})
        if evaluated.get("error"):
            given["notes"].append(f"the SDC's evaluation on the netlist was not recorded: {evaluated['error']}")
        else:
            given["notes"] += [f"ABC's inputs differ from the evaluated SDC: {x}"
                               for x in constraints.differences(given, evaluated)]
            given["notes"] += [x for x in evaluated["unresolved"] if x not in given["notes"]]
        covered = coverage.finish(ctx, "synth", covered, ctx.path("synth_coverage.json"),
                                  first if first and not first.get("error") else None)
        if evaluated["warnings"] and not any(covered[k].get("unmatched") for k in ("findings", "excluded")):
            given["notes"].append(f"OpenSTA warned {evaluated['warning_count']} time(s) reading the SDC, e.g. "
                                  f"{evaluated['warnings'][0]}")
    for note in given["notes"]:
        logging.getLogger("sipath").warning("synth: %s", note)
    if len(results) > 1:
        ctx.outputs["abc_sweep"] = {"selected": win.params["abc"], "why": why,
                                    "results": [{"recipe": r.params["abc"], "error": r.error,
                                                 **{k: r.metrics.get(k) for k in ("synth_wns_ns", "synth_tns_ns",
                                                                                  "synth_area_um2", "synth_cells")}}
                                                for r in results]}
    if p.get("equiv", "auto") != "off":
        eq = equivalence(ctx, out)
        ctx.outputs["equiv"] = eq
        ctx.metrics["equiv"] = eq["result"]
    else:
        # Resolved step defaults need not appear in the original variant.
        ctx.outputs["equiv_disabled"] = True


synth.tool = True  # the scheduler runs it without an OpenROAD process
synth.refuses = clock_gate_problems
synth.design_requires = lambda design: {"generated_rtl"} if getattr(design, "rtl_generator", None) else set()


def _require_clockgate(ctx) -> None:
    """clock_gating needs Yosys's clockgate pass (Yosys 0.46 or later): stop before synthesis on an older one."""
    text = yosys.command(ctx, ["-V"], ctx.path("yosys_version.out"))
    v = yosys_version(text)
    ctx.outputs["clock_gating"] = {"yosys": (text or "").strip().splitlines()[-1][:120] if text else None}
    if v is None or v < YOSYS_CLOCKGATE:
        raise RuntimeError(f"synth: clock_gating needs Yosys {YOSYS_CLOCKGATE[0]}.{YOSYS_CLOCKGATE[1]} or later "
                           f"(the clockgate pass); this one reports {text.strip()[:80] if text else 'no version'}")


def sweep_recipes(p) -> list[str]:
    """The ABC recipes one synth attempt maps with: ``abc`` alone when given,
    else ``abc_sweep``: auto (synth_flow's five delay recipes plus area_map, so a
    loose design lands on a lean netlist and a tight one on a fast one), delay,
    area, balanced, off (delay_map_resyn alone), or recipe names separated by
    commas."""
    from . import recipes
    if p.get("abc"):
        return [recipes.resolve(p["abc"])]
    sw = str(p.get("abc_sweep") or "auto")
    if sw == "off":
        return ["delay_map_resyn"]
    if sw == "auto":
        return recipes.SETS["delay"] + ["area_map"]
    if sw in recipes.SETS:
        return list(recipes.SETS[sw])
    return [recipes.resolve(n.strip()) for n in sw.split(",") if n.strip()]


_SIGNED = re.compile(r"^(\s*(?:input|output|inout|wire|reg)\s+)signed\s+", re.M)


def strip_signed(netlist: str) -> int:
    """Drop ``signed`` from the gate-level netlist's declarations: Yosys keeps
    the RTL's signedness on ports (``input signed [15:0] a;``), which a gate
    netlist does not need and OpenSTA's (and SiPath's) Verilog reader rejects.
    Returns the declarations changed."""
    with open(netlist) as f:
        text = f.read()
    new, n = _SIGNED.subn(r"\1", text)
    if n:
        with open(netlist, "w") as f:
            f.write(new)
    return n


def _synth_one(ctx, recipe: str, wdir: str, fe: str, target, constr, period):
    """Map with one recipe in ``wdir`` (``constr``: ABC's constraint text or
    None): netlist, checks, area, timing estimate. Returns a candidate
    (metrics, params, out, log, script, timing, error)."""
    import types
    from . import constraints, recipes
    from .netlist import read_verilog
    d, pdk, p = ctx.design, ctx.pdk, ctx.params
    view = _view(ctx, wdir)
    cand = types.SimpleNamespace(params={"abc": recipe}, metrics={}, out=None, log=None, script=None, timing=None,
                                 error=None)
    try:
        abc_file = view.path(f"{recipe}.abc")
        commands = recipes.materialize(recipe, target, bool(p.get("abc_wire_load", False)))
        with open(abc_file, "w") as f:
            f.write(commands + "\n")
        # ABC expands script paths to absolute paths and splits them again
        # at spaces. Its inline syntax represents spaces with commas.
        abc_arg = "+" + commands.replace(" ", ",") if any(c.isspace() for c in abc_file) else abc_file
        out, script, log = view.path(f"{d.top}.synth.v"), view.path("synth.ys"), view.path("synth.log")
        constr_file = None
        if constr:  # a file next to the recipe: Docker Desktop did not always show one written a level up
            constr_file = view.path("abc.constr")
            with open(constr_file, "w") as f:
                f.write(constr)
        with open(script, "w") as f:
            f.write(synth_script(pdk, d, out, abc_arg, p.get("port_buffers", True), fe, bool(p.get("retime", False)),
                                 p.get("synth_opts") or (), bool(p.get("keep_names", True)), constr_file,
                                 bool(p.get("synth_abc", False)), map_corner(pdk, p.get("map_corner")),
                                 int(p.get("clock_gating_min_flops", 3)) if p.get("clock_gating") else None))
        yosys.script(view, script, log, view.path("synth.out"))
        if not os.path.isfile(out) or os.path.getsize(out) == 0:
            raise RuntimeError(f"Yosys wrote no netlist at {out}")
        strip_signed(out)
        std, others = _libs(pdk, d)  # every instance a Liberty cell or a macro; nothing excluded
        lib_cells = _liberty_cells([std, *others])
        known = set(lib_cells) | {lef_macro(m.lef)[0] for m in d.macros}
        insts = read_verilog(out, d.top).instances
        unmapped = sorted({i.cell for i in insts if i.cell not in known})
        if unmapped:
            why = ("the Liberty has no plain latch to map them to" if any("DLATCH" in c for c in unmapped) else
                   "no Liberty cell for them")
            raise RuntimeError(f"cells left unmapped ({why}): {unmapped[:10]}")
        bad = d.excluded_in(out, pdk)
        if bad:
            raise RuntimeError(f"netlist uses excluded cells {bad}")
        with open(out + ".stat") as f:
            area = re.findall(r"Chip area for (?:top )?module\s+'?\\?\S+?'?:\s*([0-9.]+)", f.read())
        cand.metrics.update(synth_cells=len(insts), synth_area_um2=float(area[-1]) if area else None,
                            synth_flops=sum(1 for i in insts if lib_cells.get(i.cell)), abc_recipe=recipe,
                            abc_target_ps=target, synth_period_ns=(period / 1000) if period else None)
        if p.get("clock_gating"):
            icgs = clock_gate_cells([std, *others])
            cand.metrics["synth_clock_gates"] = sum(1 for i in insts if i.cell in icgs)
        if p.get("timing", True):
            cand.timing = synth_timing(view, out)
            cand.metrics.update(synth_wns_ns=cand.timing["wns_ns"], synth_tns_ns=cand.timing["tns_ns"],
                                synth_timing_corner=cand.timing["corner"])
            evaluated = cand.timing["constraints"]
            if not p.get("abc_period_ps") and not evaluated.get("error"):
                try:
                    clock = constraints.target_clock(evaluated["clocks"], p.get("abc_target_clock"))
                    cand.metrics["synth_period_ns"] = clock["period_ps"] / 1000
                except ValueError:  # no clock with a period: nothing to report
                    cand.metrics["synth_period_ns"] = None
        cand.out, cand.log, cand.script = out, log, script
    except Exception as e:  # one recipe failing does not fail the sweep
        cand.error = f"{type(e).__name__}: {str(e).strip().splitlines()[-1][:300] if str(e).strip() else ''}"
    return cand
