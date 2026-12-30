"""What a run established, apart from whether its processes finished.

``verify(graph)`` reads a run's attempt graph (and the signoff results its
attempts wrote) along the selected chain, from the first step to the last,
and returns:

- ``execution``: ``completed``, ``failed`` (the latest step's attempts failed
  or were interrupted), ``cancelled``, ``budget`` (a budget stopped it;
  ``--resume`` continues), or ``empty``; a step whose attempts all
  ran and were rejected (an ECO that lost slack) is a note, not a failure;
- ``verification``: ``passed`` (every check that ran passed and the standard
  ones all ran), ``failed`` (a required check failed, even with
  ``fail_on_violation: false``), ``inconclusive`` (nothing failed, something
  could not be decided, e.g. an equivalence timeout), ``omitted`` (nothing
  failed or undecided, but standard checks did not run: no signoff, a subset,
  equivalence off or skipped) or ``completed`` (no check ran at all);
- ``checks``: each check with its status (passed, failed, inconclusive,
  skipped), whether it was required, the attempt that ran it and a detail;
- ``omitted``: the standard checks that did not run; ``notes``: what limits
  the checks that did run (black-box and abstract macros, unconstrained
  endpoints, density judged at the parent level, a timeout accepted, a
  failure that did not fail its step).

A later signoff can recheck the same rule. Step checks with the same name
keep all results from the most recent layout on which that check ran.
A required result, signoff's or a step's, stays stale until a required rerun
on a newer layout. An informational rerun is listed as ``<step>:<name>``.

Any step, a plugin's included, adds checks of its own by recording
``ctx.outputs["checks"] = {name: {"status", "required", "detail", "evidence"}}``
(status passed, failed, inconclusive or skipped; required defaults to true;
evidence, optional, is the file or files the result rests on). They count as
the built-in checks do: a required one that failed fails the verification, a
later change to the design makes it stale, and a passed one whose evidence is
missing is inconclusive. A name sipath uses for its own checks is kept apart
as ``<step>:<name>``.
"""
from __future__ import annotations

import json
import os

from .params import SIGNOFF_CHECKS, SIGNOFF_OPTIONAL, SIGNOFF_REQUIRED, reserved_signoff_name

CLOCK_MODEL = "sampled clock transitions"
TIMING = ("setup", "hold", "drv", "annotation", "unconstrained")


def _chain(g: dict) -> tuple[list[dict], str, list[str]]:
    """The selected chain to the latest step that selected an attempt (first step first), the execution status,
    and notes on steps whose attempts all ran but were refused (an ECO that lost slack: a rule, not a failure)."""
    by_id = {a["id"]: a for a in g.get("attempts") or []}
    steps = g.get("steps") or {}
    if not steps:
        return [], "empty", []
    execution, notes = "completed", []
    # a branch that failed and that a complete search decision lists (failed_branches) was handled: evidence,
    # not the run's end; cancellation, a budget and every branch failing are not handled (no complete decision)
    # handled: the very failed executions the decision lists (id and finish time); a later execution of that step
    # (a resume that cancelled it, a budget) is not handled and decides the run's status as usual
    handled_runs = {(x["id"], x.get("finished_at")) for d in g.get("decisions") or [] if d.get("complete")
                    for fb in d.get("failed_branches") or [] for x in fb.get("attempts") or []}
    handled_ids = {a["id"] for a in by_id.values()
                   if a.get("status") == "failed" and (a["id"], a.get("finished_at")) in handled_runs}
    handled = set()
    for s in {a["step"] for a in by_id.values() if a["id"] in handled_ids}:
        mine = [a for a in by_id.values() if a.get("step") == s and a.get("status") != "stale"]
        if all(a["id"] in handled_ids for a in mine):
            handled.add(s)
            notes.append(f"{s}: a search branch that failed; the search decided among the others")
    names = [n for n in steps if n not in handled] or list(steps)
    last = names[-1]
    if not steps[last].get("selected"):
        mine = [a for a in by_id.values() if a.get("step") == last]
        states = {a.get("status") for a in mine}
        if "cancelled" in states:
            execution = "cancelled"
        elif "budget" in states and not states & {"failed", "interrupted"}:
            execution = "budget"  # stopped by a run budget: --resume continues
        elif states & {"failed", "interrupted", "running", "pending"} or not mine:
            execution = "failed"
        else:
            notes.append(f"{last}: every attempt ran and was rejected "
                         f"({'; '.join((a.get('error') or 'by its score')[:120] for a in mine)})")
    # a step stopped before it selected (cancelled, a run budget, every attempt failed by an exception) has no entry
    loose = {a.get("status") for a in by_id.values()
             if a.get("step") not in steps and a["id"] not in handled_ids and a.get("status") != "stale"}
    if execution == "completed" and loose & {"cancelled", "budget", "failed", "interrupted", "running", "pending"}:
        execution = ("cancelled" if "cancelled" in loose else "budget" if "budget" in loose and
                     not loose & {"failed", "interrupted"} else "failed")
    # a search recorded incomplete (no finalist passed, or none could be ranked) ended the run, even when no
    # attempt failed; a later run that decides it replaces the record (#107)
    open_search = [d for d in g.get("decisions") or [] if d.get("complete") is False]
    if execution == "completed" and open_search:
        execution = "failed"
        notes += [f"search at {d['at']}: no winner" + (f" ({d['reason']})" if d.get("reason") else "")
                  for d in open_search]
    from .scheduler import run_chain
    return run_chain(g), execution, notes  # the run's head (graph.json "head") and its ancestry


def _equivalence(a: dict, checks: dict, notes: list, omitted: list):
    eq = (a.get("outputs") or {}).get("equiv")
    if eq is None:
        if (a.get("outputs") or {}).get("equiv_disabled") or (a.get("params") or {}).get("equiv") == "off":
            omitted.append("equivalence (equiv: off)")
        return
    r = str(eq.get("result", ""))
    clocks = eq.get("clocks") or {}
    domains = clocks.get("domains")
    multi = isinstance(domains, list) and len(domains) > 1
    if ((r.startswith("equivalent") or r.startswith("inconclusive")) and
            ((eq.get("clock_gates_as_enables") and not isinstance(domains, list)) or
             (multi and clocks.get("model") != CLOCK_MODEL))):
        detail = ("independent clock edges were not modeled" if domains else
                  "clock-gate lowering has no recorded clock-domain check")
        checks["equivalence"] = {"status": "inconclusive", "required": True, "attempt": a["id"],
                                 "detail": f"{detail} (synthesize again)"}
    elif multi and r.startswith("equivalent for ") and (
            type(eq.get("depth")) is not int or eq["depth"] < 1 or eq.get("samples") != 2 * eq["depth"]):
        # Earlier bounded runs used one sample per depth unit and overstated coverage as cycles.
        checks["equivalence"] = {"status": "inconclusive", "required": True, "attempt": a["id"],
                                 "detail": "multi-clock sample bound unverified (synthesize again)"}
    elif r.startswith("equivalent by register correspondence") and (eq.get("base") or {}).get("result") != "equal":
        # recorded before the base check from reset existed (#124): the induction step alone is no proof
        checks["equivalence"] = {"status": "inconclusive", "required": True, "attempt": a["id"],
                                 "detail": f"{r}, without the base check from reset (synthesize again)"}
    elif r.startswith("equivalent by register correspondence"):  # induction from reset: no depth bound
        how = " after the bounded check timed out" if eq.get("bounded") else ""
        checks["equivalence"] = {"status": "passed", "required": True, "attempt": a["id"],
                                 "detail": f"{r}{how} (equal after reset, then for every input sequence)"}
    elif r.startswith("equivalent by induction from reset"):
        witness = eq.get("undef_induction") or {}
        if witness.get("result") != "equal" or witness.get("initial_state_satisfiable") is not True:
            checks["equivalence"] = {"status": "inconclusive", "required": True, "attempt": a["id"],
                                     "detail": "induction lacks a verified initial-state witness (synthesize again)"}
            return
        how = " after the bounded check timed out" if eq.get("bounded") else ""
        checks["equivalence"] = {"status": "passed", "required": True, "attempt": a["id"],
                                 "detail": f"{r}{how} (for every input sequence; RTL outputs that depend on a register "
                                           f"it never set are not compared, as in the bounded check)"}
    elif r.startswith("equivalent"):
        ind = eq.get("induction") or {}
        how = f" after induction: {ind['result']}" if ind.get("result") else ""
        checks["equivalence"] = {"status": "passed", "required": True, "attempt": a["id"],
                                 "detail": f"{r}{how} (bounded, not a full proof)"}
    elif r == "mismatch":
        checks["equivalence"] = {"status": "failed", "required": True, "attempt": a["id"], "detail": r}
    elif r.startswith("inconclusive"):
        accepted = eq.get("on_timeout") == "pass"
        detail = (f"{r} by induction" + (" after the bounded check timed out" if eq.get("bounded") else "")
                  if eq.get("method") == "induction" else r if eq.get("induction")
                  else f"{r} after {eq.get('depth')} cycles' worth of search")
        checks["equivalence"] = {"status": "passed" if accepted else "inconclusive", "required": True,
                                 "attempt": a["id"], "detail": detail}
        if accepted:
            notes.append(f"equivalence: {r} was accepted as a pass (equiv_on_timeout: pass)")
    elif r == "skipped":
        checks["equivalence"] = {"status": "skipped", "required": True, "attempt": a["id"],
                                 "detail": eq.get("reason", "")}
        omitted.append(f"equivalence ({eq.get('reason', 'skipped')})")
    mb = eq.get("macro_boundary")
    if mb and checks.get("equivalence", {}).get("status") == "passed":  # #14: the logic around the macros only
        notes.append(f"equivalence: at the boundary of {mb.get('instances')} macro instance(s): the logic around "
                     "them is checked, their insides are not")


def signoff_failures(report: dict) -> dict[str, str]:
    """Last diagnostic per failed check, keyed by its complete ID."""
    messages = report.get("failures", [])
    checks = set(report.get("checks", []))
    if "failure_ids" in report:
        ids = report["failure_ids"]
        if (not isinstance(ids, list) or len(ids) != len(messages)
                or any(not isinstance(c, str) or c not in checks or not msg.startswith(c + ": ")
                       for c, msg in zip(ids, messages))):
            raise ValueError("invalid signoff failure_ids")
    else:
        # Older reports have only rendered messages. Never guess between two
        # registered names that both match a message (e.g. "soc" and "soc: x").
        ids = []
        for msg in messages:
            matches = [c for c in checks if msg.startswith(c + ": ")]
            if len(matches) != 1:
                raise ValueError(f"unknown or ambiguous signoff failure {msg!r}")
            ids.append(matches[0])
    return dict(zip(ids, messages))


def signoff_evidence(outputs, metrics):
    """Read the report promised by a completed check, including aliased steps."""
    if "signoff" not in outputs and "signoff_pass" not in metrics:
        return None
    path = outputs.get("signoff")
    try:
        if not path:
            raise ValueError("no report path recorded")
        with open(path) as stream:
            report = json.load(stream)
        if not isinstance(report, dict) or not isinstance(report.get("pass"), bool):
            raise ValueError("missing signoff verdict")
        for key in ("checks", "required", "failures"):
            items = report.get(key)
            if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
                raise ValueError(f"invalid signoff field {key}")
        reserved = [c for c in report["checks"] if not c.strip() or reserved_signoff_name(c)]
        if reserved:
            raise ValueError(f"reserved signoff check names {reserved}, rerun with distinct names")
        if not set(report["required"]).issubset(report["checks"]):
            raise ValueError("required checks missing from signoff")
        # signoff writes pass = no required check among the failures: a report saying otherwise was changed
        failed = signoff_failures(report)
        failed_required = sorted(set(failed) & set(report["required"]))
        if report["pass"] == bool(failed_required):
            raise ValueError(f"pass: {str(report['pass']).lower()} contradicts the failed required checks "
                             f"{failed_required or 'listed (none)'}")
        # Older reports may only list a check by name. Validate every
        # recorded plugin payload, even if its plugin is no longer installed.
        for name in set(report["checks"]) - set(SIGNOFF_CHECKS) - set(SIGNOFF_OPTIONAL):
            if name in report:
                validate_check_result(name, report[name], required=name in report["required"])
                if report[name].get("applicable") is False and name in failed:
                    raise ValueError(f"non-applicable signoff check {name} listed as failed")
                if report[name]["pass"] == (name in failed):
                    raise ValueError(f"signoff check {name} pass contradicts its failure record")
        if "signoff_pass" in metrics and report["pass"] != metrics["signoff_pass"]:
            raise ValueError("signoff verdict differs from the recorded attempt")
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"signoff evidence {path!r}: {exc}") from exc
    return report


def validate_check_result(name, result, *, required=False):
    """Apply the same callback contract at production and evidence replay."""
    if not isinstance(result, dict) or type(result.get("pass")) is not bool:
        raise ValueError(f"signoff check {name} expected a dict with a Boolean 'pass', got {result!r}")
    applicable = result.get("applicable", True)
    if type(applicable) is not bool:
        raise ValueError(f"signoff check {name} expected a Boolean 'applicable'")
    skipped = result.get("skipped")
    if not applicable:
        if not result["pass"] or not isinstance(skipped, str) or not skipped.strip():
            raise ValueError(f"non-applicable signoff check {name} needs pass=true and a skip reason")
    elif required and result["pass"] and skipped:
        raise ValueError(f"required signoff check {name} cannot pass when skipped: {skipped}")


def _required_checks(report):
    """Keep the configured policy in the report. A non-applicable plugin supplied no new proof."""
    return {c for c in report["required"] if c in SIGNOFF_CHECKS or c in SIGNOFF_OPTIONAL
            or report.get(c, {}).get("applicable") is not False}


def layout_source(attempt):
    """The attempt whose GDS is this layout's: the nearest in ``attempt``'s chain (itself included) that wrote
    a GDS, and the attempts passed on the way that may have changed the layout (an ECO, or a step that is not a
    check: a fill or reroute after the GDS makes it another layout's). (None, passed) when none wrote one."""
    passed, a = [], attempt
    while a is not None:
        if (a.outputs or {}).get("gds"):
            return a, passed
        if _modifies(vars(a)):
            passed.append(a.id)
        a = a.parent
    return None, passed


def layout_verdict(attempt, *, scheduled=None) -> dict:
    """The signoff verdict of the layout ``attempt`` is on, from every signoff report in its chain since that
    layout last changed: a later report's result for a check replaces an earlier one's (as ``verify``), so a
    DRC-only pass after a full signoff keeps that signoff's failed setup (#104); a check one report required
    stays required: a later report that runs it as informational does not replace its result.
    Only a search may supply scheduled(check, source, step_check) to defer stale obligations.
    {"pass", "failures",
    "attempts", "by_check": the attempt whose result stands for each check}; pass is False without any report. ValueError when a report is not intact."""
    prechecks = []
    reports, step_results, a = [], [], attempt
    while a is not None:
        # Include the checks on the attempt that produced this layout. Stop
        # before checks on a previous layout, which would now be stale.
        if "precheck" in (a.outputs or {}):
            prechecks.append(vars(a))
        if (a.outputs or {}).get("checks") is not None:
            current = {}
            # Preserve the producer's recorded digests. Search and views
            # must validate evidence exactly as the final graph verifier does.
            _step_checks({"id": a.id, "step": a.step, "outputs": a.outputs,
                          "artifacts": getattr(a, "artifacts", None)}, current)
            step_results.append(current)
        s = signoff_evidence(a.outputs or {}, a.metrics or {})
        if s is not None:
            reports.append((a.id, s))
        elif _modifies(vars(a)):
            break
        a = a.parent
    checks = {}
    for aid, s in reversed(reports):  # earliest first: later results win, but an informational one never
        failed = signoff_failures(s)  # replaces a required one (#104)
        required = _required_checks(s)
        for c in s["checks"]:
            if c not in required and checks.get(c, (False,))[0]:
                continue
            checks[c] = (c in required, failed.get(c), aid)
    failures = [f for required, f, _ in checks.values() if required and f]
    producers = {c: x[2] for c, x in checks.items()}
    # Apply the same producer, skip and rerun rules as final verification.
    # The precheck step may have returned normally despite failed checks.
    foundry = {}
    for record in reversed(prechecks):
        _precheck(record, foundry, [])
    for name, result in foundry.items():
        producers[name] = result["attempt"]
        if result["required"] and result["status"] != "passed":
            failures.append(f"{name}: {result['status']} {result['detail']}".rstrip())
    for results in reversed(step_results):
        for name, result in results.items():
            status = result["status"]
            key = f"{result['attempt']}:{name}"
            producers[key] = result["attempt"]
            if status == "inconclusive" or (result["required"] and status != "passed"):
                failures.append(f"{key}: {status} {result['detail']}".rstrip())
    # A change expires results, not obligations. Keep the layout-specific
    # producers above (e.g. the current LVS reference), but consult the same
    # check history as graph verification for obligations from older layouts.
    if a is not None and a.parent is not None:
        failures.extend(_outstanding_before(attempt, a.parent, scheduled))
    return {"pass": bool(reports) and not failures, "failures": failures,
            "attempts": [aid for aid, _ in reversed(reports)], "by_check": producers}


def views_evidence(outputs) -> None:
    """Raise ValueError when a views attempt's files are not the ones it wrote (missing, truncated, replaced):
    each file's content against the digest the views step recorded."""
    views = (outputs or {}).get("views")
    if not isinstance(views, dict):
        return
    from .fingerprint import file_hash
    digests = views.get("digests")
    if not isinstance(digests, dict) or not digests:
        raise ValueError(f"views in {views.get('dir')} recorded without content digests")
    bad = sorted(n for n, h in digests.items() if file_hash(os.path.join(views.get("dir") or "", n)) != h)
    if bad:
        raise ValueError(f"views in {views.get('dir')} differ from what the step wrote: {bad[:8]}")


def _signoff(a: dict, checks: dict, notes: list, changed=lambda earlier, later: True,
             informational: dict | None = None):
    """Add a signoff report's results to ``checks``. An informational result never replaces a required one: on the
    same layout the required result stands, and after a change it stays, stale, with the new result in
    ``informational`` ({check: (step, result)}) until the check runs again (#310)."""
    informational = {} if informational is None else informational
    s = signoff_evidence(a.get("outputs") or {}, a.get("metrics") or {})
    if s is None:
        return None
    required = _required_checks(s)
    failed = signoff_failures(s)
    optional_failed = []
    for c in s.get("checks") or []:
        v = s.get("timing" if c in TIMING else c)
        v = v if isinstance(v, dict) else {}
        if c in failed:
            st, detail = "failed", failed[c]
        elif v.get("skipped"):
            st, detail = "skipped", str(v["skipped"])
        else:
            st, detail = "passed", ""
            w = v.get("worst") if c == "antenna" else None
            if w:  # the margin of a clean check: the worst ratio against its limit
                detail = (f"0 violations; worst ratio {w['ratio']:g} of its limit ({w['value']:g} / {w['limit']:g}, "
                          f"{w['kind']}, {w['layer']}, net {w['net']})")
        result = {"status": st, "required": c in required, "attempt": a["id"], "detail": detail[:300]}
        prev = checks.get(c)
        if c not in required and prev and prev["required"]:
            if not changed(prev["attempt"], a["id"]):
                notes.append(f"{c}: {a['id']} ran it as informational ({st}); {prev['attempt']}'s required result "
                             "on the same layout stands")
                continue
            notes.append(f"{c}: {a['id']} ran it as informational ({st}) after the design changed; "
                         f"{prev['attempt']} required it, so it must run again as required")
            informational[c] = (a.get("step"), result)
        else:
            checks[c] = result
            informational.pop(c, None)  # this result is newer
        if st == "failed" and c not in required:
            optional_failed.append(c)
    if (a.get("params") or {}).get("fail_on_violation") is False and not s.get("pass"):
        notes.append(f"{a['id']}: failed checks did not fail the step (fail_on_violation: false)")
    lvs = s.get("lvs") or {}
    if lvs.get("blackboxed"):
        notes.append(f"lvs: black boxes checked at their pins only: {sorted(set(lvs['blackboxed'].values()))}")
    drc = s.get("drc") or {}
    if drc.get("abstract_macros"):
        notes.append(f"drc: abstract macros, their insides not checked: {drc['abstract_macros']}")
    tim = s.get("timing") or {}
    comparison = tim.get("policy_comparison")
    if comparison is not None:
        state = "clean" if comparison.get("policy_clean") else "failed"
        notes.append(f"Advisory timing policy ({a['id']}, {comparison.get('scope', 'core')}) {state}, "
                     f"{len(comparison.get('failures', []))} failures, "
                     f"{len(comparison.get('warnings', []))} warnings, "
                     f"{len(comparison.get('missing', []))} missing evidence entries. "
                     "Native signoff checks remain in effect.")
    for k, what in (("unconstrained", "unconstrained endpoints"), ("unconstrained_analog", "unconstrained analog "
                                                                                           "endpoints"),
                    ("unconstrained_pad_ports", "unconstrained pad ports")):
        if tim.get(k):
            notes.append(f"timing: {len(tim[k])} {what}, e.g. {tim[k][:3]}")
    if tim.get("timing_loops") and tim.get("timing_loops_policy") == "accept":
        notes.append(f"timing: {len(tim['timing_loops'])} combinational loop(s) accepted (timing_loops: accept), cut "
                     f"at {[lp.get('cut') for lp in tim['timing_loops']][:4]}: arrivals and slews in their domains "
                     "depend on where OpenSTA cut them")
    dens = s.get("density") or {}
    if str(dens.get("scope", "")).startswith("embedded"):
        notes.append("density: informational for an embedded macro (judged in its parent)")
    notes += [f"{c}: failed but not required" for c in sorted(optional_failed)]
    return s


def _precheck(a: dict, checks: dict, notes: list):
    """cf-precheck's own results (sipath.precheck.results): each check pass, fail or skip."""
    res = (a.get("outputs") or {}).get("precheck")
    if not isinstance(res, dict):
        return
    if "precheck_exit" in a["outputs"] and res.get("pass"):
        # Older runs could record a successful report after a failed process.
        checks["precheck"] = {"status": "failed", "required": True, "attempt": a["id"],
                              "detail": str(a["outputs"]["precheck_exit"])}
    # Prefer the options passed to cf-precheck. Older graphs record only the variant.
    options = res.get("options") or a.get("params") or {}
    requested_skips = set(options.get("skip") or [])
    if not options.get("magic_drc"):
        requested_skips.add("magic_drc")
    for name, v in (res.get("checks") or {}).items():
        st = {"pass": "passed", "fail": "failed", "skip": "skipped"}.get((v or {}).get("status"), "failed")
        key = f"precheck:{name}"
        previous = checks.get(key)
        if st == "skipped" and previous and previous["required"]:
            # A later opt-out cannot erase a measurement or an earlier unexpected skip.
            # Keep the producer so a layout edit still makes the result stale.
            notes.append(f"{key} skipped by {a['id']}; keeping {previous['status']} from {previous['attempt']}")
            continue
        required = st != "skipped" or name not in requested_skips
        checks[key] = {"status": st, "required": required, "attempt": a["id"],
                       "detail": str((v or {}).get("reason") or "")[:300]}
    error = res.get("error")
    if not error and "version" in res:  # also check versioned reports saved by earlier producers
        from .params import precheck_inventory_error
        error = precheck_inventory_error(res["version"], res.get("checks") or {},
                                         skip=options.get("skip") or (), magic_drc=options.get("magic_drc", False))
    if error:
        checks["precheck"] = {"status": "failed", "required": True, "attempt": a["id"], "detail": error}


STEP_CHECK_STATUSES = ("passed", "failed", "inconclusive", "skipped")


def _own_check(name: str) -> bool:
    """A name the verdict gives sipath's own checks."""
    return (name in SIGNOFF_CHECKS or name in SIGNOFF_OPTIONAL or name in ("equivalence", "precheck", "signoff")
            or name.startswith(("precheck:", "signoff evidence")))


def _step_checks(a: dict, checks: dict, keep=lambda name: True) -> list[str]:
    """The checks a step recorded in ``outputs["checks"]`` (#219); returns their names in the verdict."""
    def available(name):
        # Resolve plugin collisions against *all* recorded signoff keys, even
        # if the original checker is no longer installed when reading a report.
        key = f"{a.get('step')}:{name}" if _own_check(name) or name in checks else name
        base, n = key, 1
        while key in checks:
            n += 1
            key = f"{base} ({n})"
        return key

    rec = (a.get("outputs") or {}).get("checks")
    if rec is None:
        return []
    if not isinstance(rec, dict):
        key = available(f"checks ({a['id']})")
        checks[key] = {"status": "inconclusive", "required": True, "attempt": a["id"],
                       "detail": "outputs[\"checks\"] is not a mapping of check names to results"}
        return [key]
    names = []
    for name, v in rec.items():
        if not keep(name):
            continue
        key = available(str(name))
        names.append(key)
        if (not isinstance(v, dict) or v.get("status") not in STEP_CHECK_STATUSES
                or not isinstance(v.get("required", True), bool)):
            checks[key] = {"status": "inconclusive", "required": True, "attempt": a["id"],
                           "detail": f"not a check result (status one of {', '.join(STEP_CHECK_STATUSES)}, "
                                     f"required true or false): {str(v)[:200]}"}
            continue
        st, detail = v["status"], str(v.get("detail") or "")
        ev = v.get("evidence")
        files = [ev] if isinstance(ev, str) else ev if isinstance(ev, list) else [] if ev is None else [ev]
        missing = [f for f in files if not isinstance(f, str) or not os.path.isfile(f)]
        if missing and st == "passed":  # a result without its file is not a pass (#104)
            st, detail = "inconclusive", f"evidence missing: {missing[:3]}; recorded as passed" + (
                f" ({detail})" if detail else "")
        if files and st == "passed" and isinstance(a.get("artifacts"), dict):
            from .fingerprint import file_hash
            bad = [f for f in files if a["artifacts"].get(os.path.abspath(f)) != file_hash(f)]
            if bad:
                st, detail = "inconclusive", f"evidence changed or unrecorded: {bad[:3]}"
        checks[key] = {"status": st, "required": v.get("required", True), "attempt": a["id"],
                       "detail": detail[:300]}
    return names


# steps that check or export the design without changing it: what they check stays current after them
NON_MODIFYING = {"signoff", "views", "precheck", "ppa", "integrate"}


def _modifies(a: dict) -> bool:
    """Whether an attempt may have changed the layout. A check step records ``check_only`` (signoff and the
    check steps, under any name). New graphs record the executed operation's effect.
    Only legacy graphs fall back to display names."""
    from .params import CHECK_STEPS
    if a.get("kind") == "eco":
        return True
    if (a.get("outputs") or {}).get("check_only"):
        return False
    if a.get("modifies_layout") is not None:
        return a["modifies_layout"]
    step = a.get("step", "").split("@")[0]
    return a.get("kind") != "tool" and step not in NON_MODIFYING | set(CHECK_STEPS)


def waiver_expired(outputs):
    """Expired exceptions invalidate both offline review and cached release checks."""
    from datetime import date, datetime, timezone
    value = (outputs or {}).get("waiver_expiry")
    if value is None or "chip_signoff" not in outputs:
        return False
    try:
        return date.fromisoformat(value) < datetime.now(timezone.utc).date()
    except (ValueError, TypeError):
        return True


def release_unsettled(outputs):
    """The release or gate-replay checks without a verdict: a report, a model or time was missing, and may be
    there on the next try."""
    o = outputs or {}
    checks = o.get("checks") if "chip_signoff" in o or "gls" in o else None
    return sorted(n for n, c in (checks or {}).items() if isinstance(c, dict) and c.get("status") == "inconclusive")


def verify(g: dict, *, require_digests=False) -> dict:
    """Recheck recorded artifacts on the result chain. Reports also flag legacy gaps."""
    from .fingerprint import file_hash
    chain, execution, notes = _chain(g)
    v = _verify_chain(chain, execution, notes)
    for a in chain:
        artifacts = a.get("artifacts")
        if isinstance(artifacts, dict):
            damaged = [path for path, expected in artifacts.items() if not expected or file_hash(path) != expected]
            if not damaged:
                continue
            detail = "changed or missing: " + ", ".join(os.path.basename(path) for path in damaged[:8])
        elif require_digests and (a.get("checkpoint") or (a.get("outputs") or {}).get("gds")):
            detail = "no recorded artifact digests"
        else:
            continue
        v["checks"][f"artifact integrity ({a['id']})"] = {
            "status": "inconclusive", "required": True, "attempt": a["id"], "detail": detail}
        v.setdefault("artifact_errors", {})[a["id"]] = detail
    if v.get("artifact_errors"):
        was = (recorded(g) or {}).get("verification", "unknown")
        v["notes"].append(f"Recorded verification was {was}. Current files could not be verified.")
        if v["verification"] != "failed":
            v["verification"] = "inconclusive"
    return v


def recorded(g: dict) -> dict | None:
    """The verdict the run saved about itself, by the rules of its own SiPath. None before SiPath saved one."""
    was = g.get("verification")
    return was if isinstance(was, dict) and was.get("verification") else None


def differs(was: dict, now: dict) -> bool:
    return any(was.get(k) not in (None, now[k]) for k in ("execution", "verification"))


def changes(was: dict, now: dict) -> list[str]:
    """What sets the verdict ``now`` apart from the recorded ``was``: a line for each change and the checks with it."""
    old, new, groups = was.get("checks"), now["checks"], {}
    if not isinstance(old, dict):
        return []
    for name in [*new, *(n for n in old if n not in new)]:
        before, after = ((c.get(name) or {}).get("status", "not checked") for c in (old, new))
        if before != after:
            detail = (new.get(name) or {}).get("detail")
            groups.setdefault(f"{before}, now {after}" + (f" ({detail})" if detail else ""), []).append(name)
    out = [f"execution: {was['execution']}, now {now['execution']}"] if was.get("execution") not in (
        None, now["execution"]) else []
    out += [f"{', '.join(names) if len(names) < 4 else f'{names[0]} and {len(names) - 1} more'}: {change}"
            for change, names in groups.items()]
    return out + [f"not checked now: {o}" for o in now["omitted"] if o not in (was.get("omitted") or [])]


def _outstanding_before(head, older, scheduled):
    """Only search can defer a stale obligation. Views and final verification remain strict."""
    while older is not None:
        outputs = older.outputs or {}
        if ("checks" in outputs or "signoff" in outputs or "precheck" in outputs
                or "signoff_pass" in (older.metrics or {})):
            break
        older = older.parent
    if older is None:
        return []
    attempts = {}
    while head is not None:
        attempts[head.id] = head
        head = head.parent
    step_checks = set()
    chain = [vars(a) for a in reversed(attempts.values())]
    result = _verify_chain(chain, "completed", [], step_checks)
    failures = []
    for name, c in result["checks"].items():
        if not c["required"]:
            continue
        if c["status"] == "stale":
            if scheduled and scheduled(name, attempts[c["attempt"]], name in step_checks):
                continue
        elif not name.startswith("signoff evidence ("):
            continue
        failures.append(f"{name}: {c['status']} {c['detail']}")
    return failures


def _verify_chain(chain, execution, notes, step_checks=None):
    checks, omitted = {}, []
    informational = {}  # signoff results beside a stale required one
    signoffs = []
    if step_checks is None:
        step_checks = set()  # names of the checks steps recorded themselves (#219)
    rtl = False
    position = {a["id"]: i for i, a in enumerate(chain)}

    def changed(earlier: str, later: str) -> bool:  # an attempt between the two may have changed the layout
        i, j = position.get(earlier), position.get(later)
        return i is None or j is None or any(_modifies(x) for x in chain[i + 1:j])
    last_change = -1
    checked_on, required_on = {}, {}
    for i, a in enumerate(chain):
        if _modifies(a):
            last_change = i
        # Track the latest layout checked under each original name, before
        # qualifying collisions. A modifying step checks its own new layout.
        recorded = (a.get("outputs") or {}).get("checks")
        if isinstance(recorded, dict):
            checked_on.update(dict.fromkeys(recorded, last_change))
            for name, result in recorded.items():
                # Malformed results are treated as required by _step_checks.
                if not isinstance(result, dict) or result.get("required") is not False:
                    required_on[name] = last_change
        outputs = a.get("outputs") or {}
        # Old graphs have no operation field. Recognize their aliased Yosys
        # attempts by the synthesis artifacts even when equivalence was off.
        legacy_synth = not a.get("operation") and ("synth_script" in outputs and "synth_log" in outputs)
        if (a.get("operation") or a.get("step")) == "synth" or legacy_synth or "equiv" in outputs:
            rtl = True
            _equivalence(a, checks, notes, omitted)
        try:
            s = _signoff(a, checks, notes, changed, informational)
        except ValueError as exc:
            checks[f"signoff evidence ({a['id']})"] = dict(status="inconclusive", required=True,
                                                            attempt=a["id"], detail=str(exc))
            notes.append(str(exc))
        else:
            if s is not None:
                signoffs.append(s)
        _precheck(a, checks, notes)
        if (a.get("outputs") or {}).get("drv_passes_stopped"):  # driver repair stopped short of the core (#134)
            notes.append(f"{a['step']}: no further driver-repair pass: {a['outputs']['drv_passes_stopped']}")
    for c, (step, result) in informational.items():
        key = base = f"{step}:{c}"
        n = 1
        while key in checks:  # a plugin's signoff check may have this very name
            n += 1
            key = f"{base} ({n})"
        checks[key] = result
    # Reserve core names first. Keep every producer on the latest layout
    # checked for this name, even if one of them is only advisory.
    for i, a in enumerate(chain):
        recorded = (a.get("outputs") or {}).get("checks")

        def current(name):
            result = recorded[name]
            advisory = isinstance(result, dict) and result.get("required") is False
            return (checked_on if advisory else required_on)[name] <= i

        step_checks.update(_step_checks(a, checks, current))
    # a check holds for the design it saw: one followed by a change (an ECO, a re-route) is stale, not passed
    for name, c in checks.items():
        if name == "equivalence" or name.startswith("signoff evidence ("):
            # A later physical step cannot supply missing evidence for an earlier check.
            continue
        if position.get(c["attempt"], len(chain)) < last_change:
            c.update(status="stale", detail=f"the design changed after it ({chain[last_change]['id']}); was {c['status']}")
    stale = sorted(n for n, c in checks.items() if c["status"] == "stale")
    if stale:
        omitted.append(f"{', '.join(stale)} (stale: run them again on the changed design)")
    omitted += [f"{n} (skipped" + (f": {checks[n]['detail']}" if checks[n]["detail"] else "") + ")"
                for n in sorted(checks) if (n in step_checks or n.startswith("precheck:"))
                and checks[n]["status"] == "skipped" and checks[n]["required"]]
    ran = {c for s in signoffs for c in s.get("checks") or []}
    layout = any(a.get("step") not in ("synth",) and a.get("kind") != "tool" for a in chain)
    if layout:
        missing = [c for c in SIGNOFF_REQUIRED if c not in ran]
        if not signoffs:
            omitted.append("signoff (no signoff or check step in the chain)")
        elif missing:
            omitted += [f"{c} (not among the signoff checks)" for c in missing]
    if rtl and "equivalence" not in checks and not any(o.startswith("equivalence") for o in omitted):
        omitted.append("equivalence (synthesis recorded no result)")
    # The first local attempt of a legacy continuation can name a producer
    # absent from the graph. Later layout changes cannot resolve this gap.
    if chain and chain[0].get("parent"):
        child, parent = chain[0]["id"], chain[0]["parent"]
        detail = f"{child} is missing ancestor {parent}. Only the recorded part of the chain can be verified."
        notes.append(detail)
        key = f"missing ancestor ({parent})"
        while key in checks:  # keep any identically named plugin result
            key = "ancestry: " + key
        checks[key] = dict(status="inconclusive", required=True, attempt=child, detail=detail)
    # A wrapper verification is not a verdict on the most recent assembly.
    assembly = next((a for a in reversed(chain) if (a.get("outputs") or {}).get("chip_gds")), None)
    if assembly:
        release = next((a for a in reversed(chain) if (a.get("operation") or a["step"]) == "chip_signoff"
                        and a.get("parent") == assembly["id"]), None)
        if not release:
            omitted.append("chip_signoff (assembly only, final chip not verified)")
        else:
            result = release.get("outputs") or {}
            required = {"release_" + n for n in ("xor", "drc", "density", "antenna", "lvs", "timing", "erc")}
            recorded = result.get("checks") or {}
            if (not result.get("chip_signoff") or result.get("assembly") != assembly["id"]
                    or waiver_expired(result) or not required.issubset(recorded)):
                checks["chip release evidence"] = dict(status="inconclusive", required=True, attempt=release["id"],
                                                       detail="expired waiver or incomplete release checks")
    statuses = [(c["status"], c["required"]) for c in checks.values()]
    if not checks:
        verification = "completed"
    elif any(st == "failed" and req for st, req in statuses):
        verification = "failed"
    elif any(st == "inconclusive" for st, _ in statuses):
        verification = "inconclusive"
    elif omitted:
        verification = "omitted"
    else:
        verification = "passed"
    return {"execution": execution, "verification": verification, "checks": checks, "omitted": omitted,
            "notes": notes, "head": chain[-1]["id"] if chain else None}


def exit_code(v: dict) -> int:
    """The CLI's exit status for a verdict: 0 when the run completed and no required check failed or is undecided
    (verification passed, completed or omitted); 1 when the run or a required check failed; 3 when it was
    cancelled, stopped by a budget, or a check is inconclusive."""
    if v["execution"] in ("cancelled", "budget"):
        return 3
    if v["execution"] != "completed" or v["verification"] == "failed":
        return 1
    return 3 if v["verification"] == "inconclusive" else 0


def line(v: dict) -> str:
    """One line for a CLI or a log: the verdict and what it rests on."""
    failed = [c for c, x in v["checks"].items() if x["status"] == "failed" and x["required"]]
    undecided = [c for c, x in v["checks"].items() if x["status"] == "inconclusive"]
    parts = [f"execution {v['execution']}", f"verification {v['verification'].upper()}"]
    if failed:
        parts.append("failed: " + ", ".join(failed))
    for name, c in v["checks"].items():
        if (name == "pin_interface" or name.endswith(":pin_interface")) and not c["required"] and c["status"] == "failed":
            parts.append(f"Advisory pin_interface failed ({c.get('attempt', name)})")
    if undecided:
        parts.append("inconclusive: " + ", ".join(undecided))
    if v["omitted"]:
        parts.append(f"omitted: {len(v['omitted'])} ({v['omitted'][0]}{', ...' if len(v['omitted']) > 1 else ''})")
    if v["notes"]:
        parts.append(f"{len(v['notes'])} notes")
        parts.extend(n for n in v["notes"] if n.startswith("Advisory timing policy"))
    return "; ".join(parts)
