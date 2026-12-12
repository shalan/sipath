"""Transition faults by launch-on-capture: patterns, grading and classes on the test view.

After a scan load, scan enable goes to 0 and the clock pulses twice at the functional period. The first pulse
(launch) loads the flip-flops with the next state of the loaded one, which makes nets switch; the second
(capture), one period later, catches the values those switching nets produce. A transition fault is a net or pin
too slow to switch: slow-to-rise (still 0 at capture when it should have risen) or slow-to-fall.

The model is two copies of the capture cycle (``Frames``): frame 1 from the loaded state and the primary inputs,
frame 2 from frame 1's next state and the same primary inputs (a tester cannot change inputs between two
pulses at speed). Only the flip-flops after the capture pulse are observed (the scan unload): outputs are not
strobed at speed. A slow-to-rise fault on a net is detected by a pattern when the net is 0 in frame 1, and
stuck-at 0 in frame 2 changes a captured flip-flop; slow-to-fall likewise. The sites are those of the stuck-at
faults: every pin of every cell.

``generate`` makes the patterns: random ones first (bit-parallel, faults dropped as they are found), then one
per remaining fault from a SAT solver (ABC, on a miter of both frames with the launch condition) whose
counterexample is the pattern, the inputs it leaves free filled at random. Patterns are then compacted and
every fault graded again. Classes:

* ``detected``;
* ``scan_path``: on the shift path only (scan enable is 0 in both capture cycles): shifting exercises it at
  shift speed, launch-on-capture cannot;
* ``clock``: a clock or asynchronous set/reset net: a slow edge there is not a transition fault of the data path;
* ``tied``: the net is constant by the design's logic: it never switches, or constants stop its effect;
* ``blocked``: the same because of test mode (held inputs), or its effect reaches only primary outputs;
* ``unused``: no path to any output;
* ``untestable``: SAT proves no pattern launches and captures it (launch-on-capture redundant);
* ``undetected``: testable, but no pattern found detects it;
* ``aborted``: SAT gave no answer within its limit.

Test coverage is detected / (all - scan_path - clock - tied - blocked - unused - untestable); fault coverage is
detected / all.
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import random
import re
import time

from . import faults as F

CLASSES = ("detected", "scan_path", "clock", "tied", "blocked", "unused", "untestable", "undetected", "aborted")
EXCLUDED = ("scan_path", "clock", "tied", "blocked", "unused", "untestable")
KIND = {0: "slow-to-rise", 1: "slow-to-fall"}  # the stuck value in frame 2: the value the net starts from


class Unsupported(ValueError):
    """A test view launch-on-capture patterns are not made for (yet)."""


class Frames:
    """Two capture cycles of a test view: frame 2's flip-flop inputs are frame 1's next state."""

    def __init__(self, c: F.Circuit):
        if any(n.startswith(("sift_p1.", "sift_p2.")) for n in c.nets):
            raise Unsupported("flip-flops on both clock edges (a two-phase test view): launch-on-capture is not "
                              "supported there yet")
        self.c = c
        self.next_of: dict[int, int] = {}  # ppi net -> ppo net
        for p in c.inputs:
            if p.startswith("sift_ppi_") and p in c.nets:
                o = "sift_ppo_" + p[len("sift_ppi_"):]
                if o not in c.nets:
                    raise ValueError(f"test view: {p} without {o}")
                self.next_of[c.nets[p]] = c.nets[o]
        self.obs = {c.nets[o] for o in c.outputs if o.startswith("sift_ppo_") and o in c.nets}

    def simulate(self, bits: dict[str, int], width: int) -> tuple[list[int], list[int]]:
        c = self.c
        g1 = c.simulate(bits, width)
        b2 = dict(bits)
        for i, o in self.next_of.items():
            b2[c.names[i]] = g1[o]
        return g1, c.simulate(b2, width)


def _nets(c, locs) -> list[int]:
    return [c.gates[gi].out if a is None else c.gates[gi].ins[a] for gi, a in locs]


def detect(fr: Frames, g1, g2, width: int, where, fault) -> int:
    """The patterns (bits) that launch the transition and capture its effect."""
    M = (1 << width) - 1
    locs = where[(fault[0], fault[2])]
    val = fault[4]
    launch = 0
    for n in _nets(fr.c, locs):
        launch |= (M ^ g1[n]) if val == 0 else g1[n]
    if not launch:
        return 0
    return F.detect(fr.c, g2, width, where, fault, outs=fr.obs) & launch


def masks_of(fr: Frames, ins: list[str], patterns: list[str], faults: list, where, which=None) -> dict[int, int]:
    """{fault index: detecting patterns} for the faults ``which`` (default all)."""
    width = len(patterns)
    if not width:
        return {}
    g1, g2 = fr.simulate(F._bits(ins, patterns), width)
    ks = range(len(faults)) if which is None else which
    return {k: detect(fr, g1, g2, width, where, faults[k]) for k in ks}


def responses(fr: Frames, ins: list[str], outs: list[str], patterns: list[str]) -> list[str]:
    """Each pattern's expected scan unload over ``outs``: the flip-flops after the capture pulse, X elsewhere."""
    if not patterns:
        return []
    c = fr.c
    _, g2 = fr.simulate(F._bits(ins, patterns), len(patterns))
    cols = [(g2[c.nets[o]] if o.startswith("sift_ppo_") and o in c.nets else None) for o in outs]
    return ["".join("X" if v is None else str(v >> j & 1) for v in cols) for j in range(len(patterns))]


# --------------------------------------------------------------------------- the two-frame miter
def miter_blif(fr: Frames, where, fault) -> tuple[str, list[str]]:
    """A BLIF whose output is 1 exactly for loaded states and inputs that detect ``fault``, and the input names
    it uses. Frame 1's nets are ``a<n>``, frame 2's ``b<n>`` (good) and ``f<n>`` (faulty); inputs keep their
    port names, frame 2's flip-flop inputs are frame 1's next state."""
    c = fr.c
    site, _, pin, _, val = fault
    locs = where[(site, pin)]
    stuck_out, stuck_in, seeds = set(), {}, set()
    for gi, a in locs:
        (stuck_out.add(gi) if a is None else stuck_in.setdefault(gi, set()).add(a))
        seeds.add(gi)
    cone, todo = set(), sorted(seeds)
    while todo:
        gi = todo.pop()
        if gi not in cone:
            cone.add(gi)
            todo += c.fanout[c.gates[gi].out]
    outs = sorted({c.gates[gi].out for gi in cone} & fr.obs)

    def fanin(roots, into):
        todo = [c.level[n] for n in roots if n in c.level]
        while todo:
            gi = todo.pop()
            if gi not in into:
                into.add(gi)
                todo += [c.level[n] for n in c.gates[gi].ins if n in c.level]
    need2: set[int] = set()
    fanin(outs, need2)
    fanin([n for gi in cone for n in c.gates[gi].ins], need2)
    leaves2 = {n for gi in need2 | cone for n in c.gates[gi].ins if n not in c.level}
    launch = _nets(c, locs)
    need1: set[int] = set()
    fanin([fr.next_of[n] for n in leaves2 if n in fr.next_of] + launch, need1)
    leaves1 = {n for gi in need1 for n in c.gates[gi].ins if n not in c.level}
    leaves1 |= {n for n in launch if n not in c.level}
    leaves1 |= {fr.next_of[n] for n in leaves2 if n in fr.next_of and fr.next_of[n] not in c.level}
    inputs = c.input_nets
    nm = c.names

    def A(n):
        return nm[n] if n in inputs else f"a{n}"

    def B(n):
        if n in inputs:
            return A(fr.next_of[n]) if n in fr.next_of else nm[n]
        return f"b{n}"

    def Fz(n):
        return f"f{n}" if c.level.get(n) in cone else B(n)
    used_in = sorted({nm[n] for n in leaves1 | leaves2 if n in inputs and n not in fr.next_of} |
                     {nm[n] for n in leaves1 if n in inputs})
    lines = [".model miter", ".inputs " + " ".join(used_in), ".outputs m"]
    lines += [f".names {A(n)}" for n in sorted(leaves1 - inputs)]  # undriven: 0, as in simulation
    lines += [f".names {B(n)}" for n in sorted(leaves2 - inputs)]
    for gi in sorted(need1):
        g = c.gates[gi]
        F.blif_gate(lines, [A(n) for n in g.ins], A(g.out), g)
    for gi in sorted(need2):
        g = c.gates[gi]
        F.blif_gate(lines, [B(n) for n in g.ins], B(g.out), g)
    for gi in sorted(cone):
        g = c.gates[gi]
        if gi in stuck_out:
            lines.append(f".names {Fz(g.out)}" + ("\n1" if val else ""))
            continue
        F.blif_gate(lines, [Fz(n) for n in g.ins], Fz(g.out), g, {a: val for a in stuck_in.get(gi, ())})
    diffs = []
    for k, n in enumerate(outs):
        lines.append(f".names {B(n)} {Fz(n)} d{k}\n10 1\n01 1")
        diffs.append(f"d{k}")
    # launch: the net starts at the stuck value (any copy, as in simulation)
    lines.append(".names " + " ".join(A(n) for n in launch) + " L")
    for k in range(len(launch)):
        lines.append("-" * k + str(val) + "-" * (len(launch) - k - 1) + " 1")
    if diffs:
        lines.append(".names " + " ".join(diffs) + " D")
        for k in range(len(diffs)):
            lines.append("-" * k + "1" + "-" * (len(diffs) - k - 1) + " 1")
        lines.append(".names L D m\n11 1")
    else:
        lines.append(".names m")
    lines.append(".end")
    return "\n".join(lines) + "\n", used_in


ABC_SCRIPT = """set -u
for f in "$@"; do
  r=$(yosys-abc -q "read_blif $f; strash; sat -C {conflicts}; write_cex -n ${{f%.blif}}.cex" 2>&1 | tr '\\n' ' ')
  echo "$f: $r"
done
"""


def abc_solver(ctx, d: str, conflicts: int, jobs: int, image=None):
    """``solve(list of (key, blif text)) -> {key: ("sat", {input: 0/1}) | ("unsat",) | ("aborted",)}`` with ABC,
    the miters split over ``jobs`` processes. Files go to ``d``, emptied each call."""
    from sipath.tools.run import run_tool
    os.makedirs(d, exist_ok=True)
    script = os.path.join(d, "solve.sh")
    with open(script, "w") as fh:
        fh.write(ABC_SCRIPT.format(conflicts=int(conflicts)))
    calls = {"n": 0}

    def solve(items):
        for f in os.listdir(d):
            if f.endswith((".blif", ".cex")):
                os.remove(os.path.join(d, f))
        files = []
        for key, text in items:
            p = os.path.join(d, f"t{key}.blif")
            with open(p, "w") as fh:
                fh.write(text)
            files.append(p)
        calls["n"] += 1
        n = max(1, min(jobs, len(files)))
        parts = [files[k::n] for k in range(n)]

        def one(arg):
            k, fs = arg
            return run_tool(ctx, ["sh", script, *fs], os.path.join(d, f"solve_{k}.log"), image=image)
        with cf.ThreadPoolExecutor(n) as ex:
            out = "\n".join(ex.map(one, enumerate(parts)))
        res = {}
        for line in out.splitlines():
            m = re.match(r"\S*/t(\d+)\.blif: (.*)", line.strip())
            if not m:
                continue
            key, r = int(m.group(1)), m.group(2).upper()
            if "UNSATISFIABLE" in r:
                res[key] = ("unsat",)
            elif "SATISFIABLE" in r:
                cex = os.path.join(d, f"t{key}.cex")
                vals = {}
                if os.path.isfile(cex):
                    with open(cex) as fh:
                        for ln in fh:
                            mm = re.match(r"\s*(\S+)=([01])\s*$", ln)
                            if mm:
                                vals[mm.group(1)] = int(mm.group(2))
                res[key] = ("sat", vals)
            else:
                res[key] = ("aborted",)
        for key, _ in items:
            res.setdefault(key, ("aborted",))
        return res
    solve.calls = calls
    return solve


# --------------------------------------------------------------------------- structure
def structural(fr: Frames, faults: list, where, held: dict, se: str | None, roles=None, which=()) -> dict:
    """{fault index: (class, why)} for the faults of ``which`` structure alone settles; the others are left out."""
    c = fr.c
    held_nets = {n for h in held for n in c.named(h)}
    k_all = F.constants(c)
    k_design = F.constants(c, free=held_nets)
    obs_any = F.observable(c, None)
    obs_ff = F.observable(c, k_all, outs=fr.obs)
    obs_ff_design = F.observable(c, k_design, outs=fr.obs)
    obs_out = F.observable(c, k_all)
    k_shift = obs_shift = None
    if se and c.named(se) and se in held:
        k_shift = F.constants(c, force={n: 1 - int(held[se]) for n in c.named(se)})
        obs_shift = F.observable(c, k_shift, outs=fr.obs)
    out = {}
    for k in which:
        f = faults[k]
        val = f[4]
        locs = where[(f[0], f[2])]
        nets = _nets(c, locs)
        if not F._obs(c, locs, obs_any, None):
            r = roles(c.names[nets[0]], val) if roles and nets else None
            if r and r[0] == "chain":
                out[k] = ("clock", "a clock net: a slow edge there delays the clock" if "clock" in r[1] else
                          "an asynchronous set/reset net: capture pulses do not launch it")
            else:
                out[k] = r if r else ("unused", "no path to an output")
        elif all(k_design[n] is not None for n in nets):
            out[k] = ("tied", "the net is constant: it never switches")
        elif all(k_all[n] is not None for n in nets):
            out[k] = ("blocked", "the net is constant with the held inputs: it never switches")
        elif not F._obs(c, locs, obs_ff, k_all):
            if k_shift is not None and F._obs(c, locs, obs_shift, k_shift):
                out[k] = ("scan_path", "on the shift path: scan enable is 0 in both capture cycles")
            elif F._obs(c, locs, obs_out, k_all):
                out[k] = ("blocked", "it reaches only outputs, which are not strobed at speed")
            elif not F._obs(c, locs, obs_ff_design, k_design):
                out[k] = ("tied", "constants of the design's logic block every path to a flip-flop")
            else:
                out[k] = ("blocked", "the held inputs block every path to a flip-flop")
    return out


# --------------------------------------------------------------------------- generation
def _pattern(ins: list[str], vals: dict, rnd: random.Random) -> str:
    return "".join(str(vals[p]) if p in vals else str(rnd.getrandbits(1)) for p in ins)


def generate(c: F.Circuit, ins: list[str], outs: list[str], held: dict, se: str | None, roles=None, solve=None,
             random_batches: int = 8, width: int = 1024, min_gain: float = 0.005, batch: int = 128, seed: int = 1,
             compaction: bool = True, log=None) -> dict:
    """Transition patterns for the test view ``c`` and every fault's class. ``ins``/``outs``: the pattern and
    response bit order; ``held``/``se``/``roles`` as for ``faults.classify``; ``solve``: a SAT solver of
    two-frame miters (``abc_solver``; None: random patterns only, the faults left over ``aborted``)."""
    say = log or (lambda *_: None)
    t0 = time.time()
    fr = Frames(c)
    where = c.where()
    faults = c.sites()
    rnd = random.Random(seed)
    pats: list[str] = []
    alive = set(range(len(faults)))
    stats = {"random_patterns": 0, "random_detected": 0, "sat_calls": 0, "sat_patterns": 0, "sat_batches": 0}
    # 1. random, faults dropped as found; per batch only the patterns needed for its new detections are kept
    for b in range(random_batches):
        batch_pats = ["".join(str(rnd.getrandbits(1)) for _ in ins) for _ in range(width)]
        m = masks_of(fr, ins, batch_pats, faults, where, sorted(alive))
        hit = {k: v for k, v in m.items() if v}
        keep = F.compact(list(hit.values()), width) if hit else []
        pats += [batch_pats[j] for j in keep]
        alive -= set(hit)
        stats["random_patterns"] += width
        stats["random_detected"] += len(hit)
        say(f"random batch {b + 1}: {len(hit)} new, {len(alive)} left, {len(keep)} patterns kept")
        if len(hit) < min_gain * len(faults):
            break
    # 2. structure settles some of the rest; SAT the others
    cls: dict[int, tuple] = structural(fr, faults, where, held, se, roles, sorted(alive))
    todo = [k for k in sorted(alive) if k not in cls]
    say(f"structure: {len(cls)} classified, {len(todo)} for SAT")
    bad_patterns = 0
    if solve is not None:
        pos = 0
        while pos < len(todo):
            chunk = []
            while pos < len(todo) and len(chunk) < batch:
                k = todo[pos]
                pos += 1
                if k in alive:
                    chunk.append(k)
            if not chunk:
                break
            items, used = [], {}
            for k in chunk:
                text, used[k] = miter_blif(fr, where, faults[k])
                items.append((k, text))
            res = solve(items)
            stats["sat_calls"] += len(items)
            stats["sat_batches"] += 1
            new, target = [], []
            for k in chunk:
                r = res.get(k, ("aborted",))
                if r[0] == "sat":
                    new.append(_pattern(ins, r[1], rnd))
                    target.append(k)
                elif r[0] == "unsat":
                    cls[k] = ("untestable", "no pattern launches and captures it (SAT)")
                    alive.discard(k)
                else:
                    cls[k] = ("aborted", "SAT gave no answer within its limit")
                    alive.discard(k)
            if new:
                m = masks_of(fr, ins, new, faults, where, sorted(alive))
                for j, k in enumerate(target):
                    if not m.get(k, 0) >> j & 1:
                        bad_patterns += 1
                hit = {k: v for k, v in m.items() if v}
                keep = F.compact(list(hit.values()), len(new)) if hit else []
                pats += [new[j] for j in keep]
                alive -= set(hit)
                stats["sat_patterns"] += len(keep)
            say(f"SAT batch {stats['sat_batches']}: {len(chunk)} faults, {len(new)} patterns, "
                f"{len(alive)} not yet detected")
    # 3. grade everything again (no dropping), compact, check
    final = masks_of(fr, ins, pats, faults, where)
    before = len(pats)
    if compaction and pats:
        keep = F.compact(list(final.values()), len(pats))
        kept = [pats[j] for j in keep]
        after = masks_of(fr, ins, kept, faults, where)
        lost = sum(1 for k in final if final[k] and not after[k])
        if lost:
            raise RuntimeError(f"transition pattern compaction lost {lost} detected fault(s): a SiFT bug, please "
                               "report it")
        pats, final = kept, after
    lst, counts = [], {x: 0 for x in CLASSES}
    contradictions = 0
    for k, f in enumerate(faults):
        site, cell, pin, d, val = f
        if final.get(k):
            if k in cls and cls[k][0] in EXCLUDED:
                contradictions += 1
            cl, why = "detected", ""
        elif k in cls:
            cl, why = cls[k]
        elif solve is None:
            cl, why = "aborted", "random patterns missed it; no SAT run"
        else:
            cl, why = "undetected", "testable (SAT), but no kept pattern detects it"
        counts[cl] += 1
        nets = _nets(c, where[(site, pin)])
        lst.append({"site": site, "cell": cell, "pin": pin, "dir": d, "kind": KIND[val], "class": cl, "why": why,
                    "net": re.sub(r"^sift_p[12]\.", "", c.names[nets[0]]) if nets else ""})
    total = len(lst)
    excl = sum(counts[x] for x in EXCLUDED)
    stats.update(patterns_before_compaction=before, bad_sat_patterns=bad_patterns, contradictions=contradictions,
                 seconds=round(time.time() - t0, 1))
    return {"model": "transition (launch-on-capture)", "sites": "cell pins, two capture cycles, flip-flops "
            "observed", "faults": total, "classes": counts,
            "fault_coverage_pct": round(100.0 * counts["detected"] / total, 2) if total else 100.0,
            "test_coverage_pct": round(100.0 * counts["detected"] / (total - excl), 2) if total > excl else 100.0,
            "patterns": pats, "responses": responses(fr, ins, outs, pats), "list": lst, "stats": stats}


# --------------------------------------------------------------------------- the step's part
def run(ctx, lib, g, chain_cells, cmap, se: str, ins: list[str], outs: list[str], clocks, period: float,
        settings: dict, image=None, jobs: int = 8) -> dict:
    """Transition patterns for sift_atpg: ``patterns_tdf.json`` and ``sift_faults_tdf.json`` in ctx's
    directory; returns the summary (classes, coverage, files, run statistics)."""
    import json
    import logging
    logger = logging.getLogger("sipath")
    with open(ctx.path("sift_cut.v")) as fh:
        c = F.Circuit(fh.read(), lib)
    held = dict(cmap.held)
    solve = abc_solver(ctx, ctx.path("sift_tdf_sat"), int(settings.get("transition_sat_conflicts") or 10000),
                       jobs, image)
    res = generate(c, ins, outs, held, se, roles=F.net_roles(g, chain_cells, held, clocks), solve=solve,
                   random_batches=int(settings.get("transition_random") or 0), seed=1,
                   compaction=bool(settings.get("compact", True)),
                   log=lambda m: logger.info("sift_atpg transition: %s", m))
    pats, resps = res.pop("patterns"), res.pop("responses")
    ppath = ctx.path("patterns_tdf.json")
    with open(ppath, "w") as fh:
        json.dump({"engine": "sift", "model": res["model"], "inputs": ins, "outputs": outs, "map": cmap.to_json(),
                   "patterns": pats, "responses": resps, "period_ns": period, "pulses": 2}, fh)
    fpath = ctx.path("sift_faults_tdf.json")
    with open(fpath, "w") as fh:
        json.dump(res, fh)
    lst = res.pop("list")
    res.update(file=fpath, patterns_file=ppath, patterns=len(pats), period_ns=period,
               by_cell=F.summary_by(lst, "cell", classes=CLASSES[1:]),
               by_reason=F.summary_by(lst, "why", classes=CLASSES[1:], top=12),
               missed=[f"{f['site']}/{f['pin']} {f['kind']} ({f['class']})" for f in lst
                       if f["class"] in ("undetected", "aborted")][:20])
    return res
