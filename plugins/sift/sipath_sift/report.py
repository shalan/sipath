"""SiFT's report: what scan test of this run established, in the shape of sipath's verdict.

``verdict`` judges each DFT item (design rules, the three signoff checks,
coverage, replay) as passed, failed, inconclusive, omitted or reported, and
the run's DFT result from them the way sipath judges its own (any failure
fails it; otherwise anything undecided makes it inconclusive; otherwise
anything not run makes it omitted). ``notes`` says what limits the result.
``markdown`` writes the section: verdict lines, notes, design rules and fixes,
chains, test-mode timing, coverage, test time and data volume, files.

sipath has no hook for a plugin's report section yet, so sift_replay writes
``sift_report.md`` / ``.html`` and lists them in its outputs (sipath's report
links them under Files).
"""
from __future__ import annotations

import os
import re

UNOBSERVABLE = re.compile(r"unobservable=(\d+)")
UNTESTABLE = ("tied", "blocked", "unused", "redundant")
MEANING = {
    "detected": "a capture pattern shows it on an output or scan flop",
    "chain": "the chain test (shifting) shows it: clock and set/reset trees, scan enable, scan-in paths",
    "tied": "untestable: the net is constant, or constants block it, by the design's own logic",
    "blocked": "untestable in test mode: a held input or a masked output blocks it, or test mode bypasses it",
    "unused": "untestable: no path to any output, or only to what the test view does not model",
    "redundant": "untestable: SAT (ABC) proves no input shows it",
    "undetected": "testable (SAT finds an input), but no pattern shows it",
    "aborted": "SAT gave no answer within its conflict limit",
}


def faults_section(fr: dict) -> list[str]:
    """The Faults section: classes, the commonest reasons and cells, the missed faults."""
    n = max(fr["faults"], 1)
    out = ["", "## Faults", "",
           f"Every stuck-at fault on a pin of a cell of the test view ({fr['faults']}: both values on each input and "
           f"output pin), simulated against the patterns; the undetected ones classified. Test coverage "
           f"**{fr['test_coverage_pct']} %** (found / testable), fault coverage {fr['fault_coverage_pct']} % "
           f"(found / all). {fr.get('seconds', '?')} s." +
           (f" Compaction kept {fr['compaction']['after']} of Quaigh's {fr['compaction']['before']} patterns, "
            "detecting the same faults." if fr.get("compaction") else ""), "",
           "| class | faults | share | meaning |", "|---|---|---|---|"]
    out += [f"| {k} | {v} | {v / n:.2%} | {MEANING.get(k, '')} |" for k, v in fr["classes"].items() if v]
    if fr.get("by_reason"):
        out += ["", "Why faults are not detected by the capture patterns:", "", "| reason | faults |", "|---|---|"]
        out += [f"| {r} | {k} |" for r, k in fr["by_reason"]]
    if fr.get("by_cell"):
        out += ["", "Cells with the most untestable or missed faults: " +
                ", ".join(f"{c} ({k})" for c, k in fr["by_cell"][:8]) + "."]
    if fr.get("missed"):
        out += ["", "Testable faults no pattern detects (first 20): " + "; ".join(f"`{m}`" for m in fr["missed"]) + "."]
    out += ["", f"All faults with their class and reason: `{fr.get('file', 'sift_faults.json')}`."]
    return out


TDF_MEANING = {
    "detected": "a pattern launches the transition and the capture pulse catches its effect in a flip-flop",
    "scan_path": "excluded: on the shift path only; shifting exercises it at shift speed, not at speed",
    "clock": "excluded: a clock or asynchronous set/reset net, not a data-path transition",
    "tied": "untestable: the net never switches, or constants block it, by the design's own logic",
    "blocked": "untestable in test mode: held inputs keep it constant or block it, or only outputs (not strobed at "
               "speed) see it",
    "unused": "untestable: no path to any output, or only to what the test view does not model",
    "untestable": "untestable: SAT (ABC) proves no loaded state launches and captures it",
    "undetected": "testable, but no pattern detects it",
    "aborted": "SAT gave no answer within its conflict limit",
}
TDF_EXCLUDED = ("scan_path", "clock", "tied", "blocked", "unused", "untestable")


def transition_section(t: dict, rep: dict | None = None) -> list[str]:
    """The Transition faults section."""
    if "skipped" in t:
        return ["", "## Transition faults", "", f"No transition patterns: {t['skipped']}."]
    n = max(t["faults"], 1)
    st = t.get("stats") or {}
    out = ["", "## Transition faults", "",
           f"Launch-on-capture: after each load, scan enable 0, then two clock pulses {_f(t['period_ns'])} ns apart; "
           f"the flip-flops are compared at the unload, outputs are not strobed and inputs do not change. Slow-to-rise "
           f"and slow-to-fall on every pin of every cell ({t['faults']}). Test coverage "
           f"**{t['test_coverage_pct']} %**, fault coverage {t['fault_coverage_pct']} %, {t['patterns']} patterns "
           f"(compacted from {st.get('patterns_before_compaction', '?')}: {st.get('random_patterns', 0)} random tried, "
           f"{st.get('sat_calls', 0)} SAT runs), {_f(t.get('seconds', '?'))} s.", "",
           "| class | faults | share | meaning |", "|---|---|---|---|"]
    out += [f"| {k} | {v} | {v / n:.2%} | {TDF_MEANING.get(k, '')} |" for k, v in t["classes"].items() if v]
    if t.get("by_reason"):
        out += ["", "Why faults are not detected:", "", "| reason | faults |", "|---|---|"]
        out += [f"| {r} | {k} |" for r, k in t["by_reason"]]
    if t.get("by_cell"):
        out += ["", "Cells with the most faults not detected: " +
                ", ".join(f"{c} ({k})" for c, k in t["by_cell"][:8]) + "."]
    if t.get("missed"):
        out += ["", "Testable faults no pattern detects (first 20): " + "; ".join(f"`{m}`" for m in t["missed"]) + "."]
    vol = (rep or {}).get("volume")
    if vol:
        out += ["", f"Test time {vol['time_ms']} ms: {vol['patterns']} patterns, {vol['cycles']} tester cycles "
                f"({vol['period_ns']:g} ns while shifting, two at {_f(t['period_ns'])} ns per capture)."]
    out += ["", f"All faults with their class and reason: `{t.get('file', 'sift_faults_tdf.json')}`."]
    return out


def _check(signoff: dict | None, name: str) -> tuple[str, str, dict]:
    """(status, detail, result) of a SiFT signoff check in signoff.json."""
    if signoff is None:
        return "omitted", "no signoff in the run", {}
    r = signoff.get(name)
    if not isinstance(r, dict) or name not in (signoff.get("checks") or []):
        return "omitted", "not among the signoff checks", {}
    if r.get("skipped"):
        return "omitted", f"skipped: {r['skipped']}", r
    if r.get("inconclusive"):
        return "inconclusive", r.get("reason", ""), r
    if not r.get("pass"):
        req = name in (signoff.get("required") or [])
        return ("failed" if req else "reported"), r.get("reason", "failed") + ("" if req else " (not required)"), r
    return "passed", "", r


def verdict(db_: dict, signoff: dict | None, replay: dict | None, min_coverage, atpg_log: str = "",
            vol: dict | None = None, min_transition=None) -> dict:
    items, notes = [], []
    # design rules
    drc = db_.get("drc") or []
    errs = [f for f in drc if f["severity"] == "error"]
    warns = [f for f in drc if f["severity"] == "warning"]
    fixes = db_.get("fixes") or []
    items.append(("design rules", "failed" if errs else "passed",
                  f"{len(errs)} errors, {len(warns)} warnings, {len(fixes)} test-mode fixes"
                  + (f" (test mode {db_['ports']['tm']} = 1 in test)" if fixes else "")))
    # signoff checks
    st, det, r = _check(signoff, "sift_chain")
    if r.get("pass"):
        det = f"{r['chains']} chain(s), lengths {r['lengths']}"
    items.append(("scan chains (sift_chain)", st, det))
    st, det, r = _check(signoff, "sift_equiv")
    if r.get("pass"):
        det = f"{r.get('flops')} state elements, {r.get('method')}; clocks {', '.join(r.get('clocks') or [])}"
    items.append(("equivalence (sift_equiv)", st, det))
    st, det, r = _check(signoff, "sift_timing")
    if r.get("pass") or r.get("shift"):
        modes = [m for m in ("shift", "capture") if isinstance(r.get(m), dict)]
        det = (det + "; " if det else "") + "; ".join(
            f"{m} setup {r[m]['wns']} ns, hold {r[m]['whs']} ns" for m in modes) + (
            f" ({r[modes[0]]['corners']} corners)" if modes else "")
        if r.get("judged") and "drv" not in r["judged"]:
            notes.append("sift_timing: slew, capacitance and fanout reported, not judged (signoff does not require "
                         "drv)")
    items.append(("test-mode timing (sift_timing)", st, det))
    # coverage
    atpg = db_.get("atpg")
    if not atpg:
        items.append(("stuck-at coverage", "omitted", "no ATPG in the run"))
    else:
        cov = atpg["coverage"]
        und = cov["faults"] - cov["detected"]
        m = UNOBSERVABLE.findall(atpg_log)
        k = int(m[-1]) if m else None
        q = atpg.get("quaigh_patterns", atpg["patterns"])
        det = f"{cov['coverage_pct']} % ({cov['detected']} of {cov['faults']} faults), {q} patterns"
        if und and k == und:
            det += f"; {und} undetected, proven untestable in the test view"
        elif und and k is not None and k < und:
            det += (f"; {und} undetected: {k} proven untestable (Quaigh's last progress line), {und - k} not shown "
                    "as proven")
        elif und:
            det += f"; {und} undetected"
        fr = atpg.get("faults")
        if fr:
            cl = fr["classes"]
            det = (f"test coverage {fr['test_coverage_pct']} % of {fr['faults']} faults on cell pins, "
                   f"{sum(cl[x] for x in UNTESTABLE)} untestable, {cl['undetected'] + cl['aborted']} missed, "
                   f"{atpg['patterns']} patterns" +
                   (f" (compacted from {fr['compaction']['before']})" if fr.get("compaction") else "") +
                   f"; Quaigh: {det}")
        judged = fr["test_coverage_pct"] if fr else cov["coverage_pct"]
        if min_coverage is None:
            items.append(("stuck-at coverage", "reported", det + "; no minimum set (extensions.sift.atpg)"))
        else:
            ok = judged >= float(min_coverage)
            items.append(("stuck-at coverage", "passed" if ok else "failed", det + f"; minimum {min_coverage} %"))
    # transition faults
    t = (atpg or {}).get("transition")
    if t is not None:
        if "skipped" in t:
            items.append(("transition coverage", "omitted", f"no transition patterns: {t['skipped']}"))
        else:
            cl = t["classes"]
            det = (f"test coverage {t['test_coverage_pct']} % of {t['faults']} faults on cell pins, launch-on-capture "
                   f"at {_f(t['period_ns'])} ns, {sum(cl[x] for x in TDF_EXCLUDED)} untestable or excluded, "
                   f"{cl['undetected'] + cl['aborted']} missed, {t['patterns']} patterns")
            if min_transition is None:
                items.append(("transition coverage", "reported", det + "; no minimum set "
                              "(extensions.sift.atpg.transition_min_coverage)"))
            else:
                ok = t["test_coverage_pct"] >= float(min_transition)
                items.append(("transition coverage", "passed" if ok else "failed", det + f"; minimum {min_transition} %"))
            tr = (replay or {}).get("transition")
            if replay and not tr:
                items.append(("transition replay", "omitted", "not replayed"))
            elif tr:
                ic = tr.get("icarus_sample") or {}
                bad = tr["failed"] + ic.get("failed", 0)
                items.append(("transition replay", "failed" if bad else "passed",
                              f"{tr['replayed']} of {tr['of']} patterns on {tr['simulator'].capitalize()}"
                              + (f", {ic['replayed']} on Icarus with the PDK's models" if ic else "")
                              + (f"; {bad} failed" if bad else "")))
            how = ("the on-chip clock control makes them from the functional clock" if db_.get("occ")
                   else "extensions.sift.at_speed: the tester pulses the clock port")
            notes.append(f"transition faults: the patterns assume launch and capture pulses {_f(t['period_ns'])} ns "
                         f"apart ({how}); sift_timing's capture mode times the flip-flop-to-flip-flop paths they "
                         "test at the design's clock period; replay checks the logic of every pattern, not its "
                         "timing")
    # on-chip clock control
    oc_rec = db_.get("occ")
    virt = bool((db_.get("ports") or {}).get("virtual"))
    if oc_rec:
        oc = (replay or {}).get("occ")
        doms = ", ".join(f"{d['clock']} -> {d['out']}" for d in oc_rec["domains"])
        if not oc:
            items.append(("clock control", "omitted", "the pulse test did not run"))
        else:
            ok = oc["checks"] > 0 and not oc["failed"]
            items.append(("clock control", "passed" if ok else "failed",
                          f"{oc['checks'] - oc['failed']} of {oc['checks']} pulse-test checks ({doms}; functional "
                          f"clock at {_f(oc['fast_period_ns'])} ns): {oc_rec['pulses']} pulses per at-speed capture "
                          "at four phases, none on scan enable's rise, the slow clock alone in shift and stuck-at "
                          "capture, the functional clock with test mode 0; on the final netlist"
                          + (" (its access view: the TAP's nets as ports)" if virt else "") + " with the PDK's models"
                          + (f"; narrowest phase {min(oc['narrowest_ns'].values()):g} ns" if oc.get("narrowest_ns")
                             else "")
                          + (f"; first: {oc['fails'][0]}" if oc["fails"] else "")))
        slow_ = (f"{oc_rec['slow']} (the TAP's gated TCK)" if virt else oc_rec["slow"])
        when = ("under the TAP's SCAN_AS instruction" if virt else f"when {oc_rec['at_speed']} = 1")
        notes.append(f"clock control: {oc_rec['cells']} cells ({oc_rec['flops']} flip-flops) at {doms}; shift and "
                     f"stuck-at capture on {slow_}, at-speed capture {when}; its cells are kept out of the chains "
                     "and the test view (the pulse test checks them)")
    # boundary scan
    if db_.get("jtag"):
        jt = (replay or {}).get("jtag")
        if not jt:
            items.append(("boundary scan", "omitted", "the JTAG self-test did not run"))
        else:
            ok = jt["checks"] > 0 and not jt["failed"]
            items.append(("boundary scan", "passed" if ok else "failed",
                          f"{jt['checks'] - jt['failed']} of {jt['checks']} JTAG self-test checks through the TAP pins "
                          f"({jt['cells']} cells; IDCODE, BYPASS, SAMPLE, PRELOAD, EXTEST, INTEST) on the final "
                          "netlist with the PDK's models" + (f"; first: {jt['fails'][0]}" if jt["fails"] else "")))
    # the chains through JTAG
    if (db_.get("stitch") or {}).get("jtag_scan"):
        js = (replay or {}).get("jtag_scan")
        if not js:
            items.append(("patterns through JTAG", "omitted", "not replayed"))
        elif not js.get("replayed"):
            items.append(("patterns through JTAG", "failed", js.get("reason") or "nothing replayed"))
        else:
            ok = not js["failed"]
            items.append(("patterns through JTAG", "passed" if ok else "failed",
                          f"{js['replayed'] - js['failed']} of {js['replayed']} patterns (of {js['of']}) through "
                          f"the TAP's SCAN instruction on the final netlist with the PDK's models; {js['length']}-bit "
                          f"data register; the SVF takes {js['time_ms']} ms at tap.tck_period"
                          + (f"; first: {js['fails'][0]}" if js["fails"] else "")))
        jt_ = ((replay or {}).get("transition") or {}).get("jtag_scan")
        if oc_rec and ((db_.get("atpg") or {}).get("transition") or {}).get("patterns"):
            if not jt_:
                items.append(("transition patterns through JTAG", "omitted", "not replayed"))
            elif not jt_.get("replayed"):
                items.append(("transition patterns through JTAG", "failed", jt_.get("reason") or "nothing replayed"))
            else:
                fc = ", ".join(f"{c} at {_f(p)} ns" for c, p in (jt_.get("fast_clocks") or {}).items())
                items.append(("transition patterns through JTAG", "failed" if jt_["failed"] else "passed",
                              f"{jt_['replayed'] - jt_['failed']} of {jt_['replayed']} patterns (of {jt_['of']}) "
                              f"through the TAP's SCAN_AS instruction, {fc} running free, {jt_['idle']} Run-Test/Idle "
                              f"cycles after each load; on the final netlist with the PDK's models; the SVF takes "
                              f"{jt_['time_ms']} ms" + (f"; first: {jt_['fails'][0]}" if jt_["fails"] else "")))
    # test-time target
    tgt = (db_.get("stitch") or {}).get("target")
    if tgt and vol:
        ok = vol["cycles"] * vol["period_ns"] * 1e-6 <= tgt["target_ms"]  # unrounded
        items.append(("test time", "passed" if ok else "failed",
                      f"{vol['time_ms']} ms with {vol['chains']} chain(s) of up to {vol['shift_length']} "
                      f"(target {tgt['target_ms']:g} ms; chosen for {tgt['patterns']} patterns, the estimate plus 10 %, "
                      f"{tgt['estimate_ms']} ms" + ("" if tgt["met"] else "; no chain count up to chains.max met it")
                      + ")"))
    # replay
    if not replay:
        items.append(("pattern replay", "omitted", "no replay in the run"))
    else:
        n, of = replay["replayed"], replay["of"]
        ic = replay.get("icarus_sample") or {}
        bad = replay["failed"] + ic.get("failed", 0)
        det = (f"{n} of {of} patterns on {replay['simulator'].capitalize()}" + (f", {ic['replayed']} on Icarus with the PDK's models"
                                                                   if ic else "")
               + (f"; {bad} failed" if bad else ""))
        items.append(("pattern replay", "failed" if bad else "passed", det))
        if n < of:
            notes.append(f"replay: {n} of {of} patterns simulated (extensions.sift.replay.sample)")
        if replay.get("simulator") == "verilator":
            notes.append("replay: Verilator runs cell models made from the Liberty functions ATPG also used; "
                         + (f"the {ic['replayed']} patterns on Icarus use the PDK's own models"
                            if ic else "no Icarus sample checked them against the PDK's models"))
        if replay.get("fallback"):
            notes.append(f"replay: {replay['fallback']}")
    # limits from the design
    fl = db_.get("flops") or {}
    tap = int(fl.get("tap_flops") or 0)
    if fl.get("excluded", 0) - tap:
        notes.append(f"{fl['excluded'] - tap} flip-flop(s) excluded from scan (extensions.sift.exclude)")
    if db_.get("jtag"):
        j = db_["jtag"]
        notes.append(f"boundary scan: {len(j['cells'])} cells and the TAP ({tap} flip-flops, kept out of the chains "
                     f"and held in reset by {j['pins']['trst_n']} = 0 during scan test, so ATPG does not test them)")
    blocked = [f for f in fixes if f.get("fix") == "xblk"]
    if blocked:
        notes.append(f"{len(blocked)} macro output net(s) blocked in test mode: the macros' own logic is not tested")
    lat = [f for f in drc if f["rule"] == "latch" and f["severity"] == "info"]
    if lat:
        notes.append(f"{len(lat)} latch(es) transparent in test mode: tested as wires, not as storage")
    if atpg and atpg.get("trailing"):
        notes.append(f"coverage: {atpg['trailing']} falling-edge flip-flop(s) capture after the rising-edge ones in "
                     "the same clock pulse; the test view repeats the logic between them for that second phase, and "
                     "faults on the repeated gates count as faults of their own (coverage is approximate; the "
                     "patterns and expected values are exact)")
    if atpg and not atpg.get("faults"):
        notes.append("coverage: stuck-at faults of the test view (one capture cycle, scan enable 0, held inputs at "
                     "their values); Quaigh lists no undetected faults, so no breakdown by class "
                     "(extensions.sift.atpg.faults)")
    elif atpg:
        notes.append("coverage: SiFT's test coverage counts both stuck-at values on every pin of every cell of the "
                     "test view, and judges the minimum (extensions.sift.atpg.min_coverage); Quaigh's figure counts "
                     "the faults of its own network for its own patterns, before compaction")
    sts = [s for _, s, _ in items]
    overall = ("failed" if "failed" in sts else "inconclusive" if "inconclusive" in sts
               else "omitted" if "omitted" in sts else "passed")
    return {"verdict": overall, "items": items, "notes": notes}


def line(v: dict) -> str:
    """One line: the DFT verdict and what it rests on."""
    bad = [n for n, s, _ in v["items"] if s in ("failed", "inconclusive", "omitted")]
    return f"DFT {v['verdict'].upper()}" + (f" ({', '.join(bad)})" if bad else "") + (
        f"; {len(v['notes'])} notes" if v["notes"] else "")


def volume(model) -> dict:
    """Test time and data volume of the pattern model."""
    n, nc, L = len(model.patterns), len(model.chains), model.L
    cycles = n * (L + 1) + L  # each pattern a load (overlapped with the last unload) and a capture; a final unload
    fast = n * 2 if getattr(model, "pulses", 1) == 2 else 0  # launch and capture at speed after the capture cycle
    if getattr(model, "settle", 0):  # on-chip clock control: the tester waits while the block pulses
        fast = n * model.settle
    bits = care = 0
    for pt in model.patterns:
        for s in pt["load"] + pt["unload"] + [pt["pi"], pt["po"]]:
            bits += len(s)
            care += sum(ch != "X" for ch in s)
    ns = cycles * model.period + fast * (getattr(model, "fast_period", None) or 0)
    return {"patterns": n, "chains": nc, "shift_length": L, "cycles": cycles + fast, "period_ns": model.period,
            "time_ms": round(ns * 1e-6, 3), "data_bits": bits, "care_bits": care}


def _f(x):
    return f"{x:g}" if isinstance(x, float) else str(x)


def markdown(top: str, v: dict, db_: dict, signoff: dict | None, vol: dict | None, files: dict,
             replay: dict | None = None) -> str:
    out = [f"# SiFT report: {top}", "", f"## DFT verification: {v['verdict'].upper()}", "",
           "| item | status | detail |", "|---|---|---|"]
    out += [f"| {n} | {s} | {d.replace('|', '/')} |" for n, s, d in v["items"]]
    if v["notes"]:
        out += ["", "Limits of what was checked:", ""] + [f"- {x}" for x in v["notes"]]
    fixes = db_.get("fixes") or []
    drc = [f for f in db_.get("drc") or [] if f["severity"] in ("error", "warning")]
    out += ["", "## Design rules and test-mode fixes", ""]
    if fixes:
        out += ["| fix | what | cells added |", "|---|---|---|"]
        out += [f"| {f['fix']} | {f['what']} | {', '.join(f['added']) or '-'} |" for f in fixes]
    elif not db_.get("occ"):
        out.append("No test-mode logic was needed.")
    if db_.get("occ"):
        o = db_["occ"]
        out += ["", f"On-chip clock control ({o['cells']} cells, {o['flops']} of them flip-flops): "
                + "; ".join(f"`{d['clock']}` through `{d['icg']}` and `{d['mux']}` to `{d['out']}`"
                            for d in o["domains"])
                + f". Slow clock `{o['slow']}`, at-speed select `{o['at_speed']}`; {o['pulses']} pulses after "
                f"scan enable falls, within {o['settle']} functional periods."]
    if drc:
        out += ["", "| rule | severity | finding |", "|---|---|---|"]
        out += [f"| {f['rule']} | {f['severity']} | {f['what'].replace('|', '/')} |" for f in drc[:30]]
        if len(drc) > 30:
            out.append(f"| ... | | {len(drc) - 30} more in sift.json |")
    hold = (db_.get("constraints") or {}).get("hold") or {}
    if hold:
        out += ["", "Held during test: " + ", ".join(f"`{p}` = {v_}" for p, v_ in sorted(hold.items())) + "."]
    chains = db_.get("chains") or []
    if chains:
        out += ["", "## Scan chains", "", "| chain | scan in | scan out | length | inverting links | wirelength |",
                "|---|---|---|---|---|---|"]
        out += [f"| {k} | {c['si']} | {c['so']} | {c['length']} | {len(c['inverted'])} | "
                f"{_f(c.get('wirelength_um', '-'))} um |" for k, c in enumerate(chains)]
        sc = db_.get("scan_cells") or {}
        if sc.get("skipped"):
            out.append(f"\nNot scanned: {len(sc['skipped'])} flip-flop(s), e.g. "
                       + ", ".join(f"{x['instance']} ({x['reason']})" for x in sc["skipped"][:4]) + ".")
    t = (signoff or {}).get("sift_timing") or {}
    modes = [m for m in ("shift", "capture") if isinstance(t.get(m), dict)]
    if modes:
        out += ["", "## Test-mode timing", "", "| mode | worst setup | worst hold | slew / cap / fanout violations | corners | SDC |",
                "|---|---|---|---|---|---|"]
        for m in modes:
            x = t[m]
            drv = x.get("drv") or {}
            out.append(f"| {m}{' (' + _f(x['period']) + ' ns)' if x.get('period') else ''} | {x['wns']} ns | "
                       f"{x['whs']} ns | {drv.get('slew')} / {drv.get('cap')} / {drv.get('fanout')} | {x['corners']} | "
                       f"{os.path.basename(x['sdc'])} |")
    atpg = db_.get("atpg")
    if atpg:
        cov = atpg["coverage"]
        net = cov.get("network") or {}
        und = cov["faults"] - cov["detected"]
        out += ["", "## Coverage", "", "| fault class | faults | share |", "|---|---|---|",
                f"| detected | {cov['detected']} | {cov['detected'] / max(cov['faults'], 1):.2%} |",
                f"| undetected (see the verdict: proven untestable when Quaigh's count agrees) | {und} | "
                f"{und / max(cov['faults'], 1):.2%} |",
                f"| all (collapsed stuck-at faults of the test view) | {cov['faults']} | |", "",
                f"Test view: {net.get('inputs', '?')} inputs, {net.get('outputs', '?')} outputs, {net.get('gates', '?')} "
                f"gates, {net.get('faults', '?')} faults before collapsing. ATPG {_f(atpg.get('seconds'))} s."]
        if atpg.get("faults"):
            out += faults_section(atpg["faults"])
        if atpg.get("transition") is not None:
            out += transition_section(atpg["transition"], (replay or {}).get("transition"))
    if vol:
        out += ["", "## Test time and data volume", "", "| quantity | value |", "|---|---|",
                f"| patterns | {vol['patterns']} |",
                f"| chains, longest | {vol['chains']}, {vol['shift_length']} |",
                f"| tester cycles | {vol['cycles']} ({vol['period_ns']:g} ns each) |",
                f"| test time | {vol['time_ms']} ms |",
                f"| data | {vol['data_bits']} bits, {vol['care_bits']} compared or applied (rest X) |"]
    if files:
        out += ["", "## Files", ""] + [f"- {k}: `{p}`" for k, p in files.items()]
    return "\n".join(out) + "\n"
