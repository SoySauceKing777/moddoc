"""What a validation run can support, decided from its own record.

A report used to be written for every run that finished. Some of those had
nothing to say about the workbook: an identification that never ran, a model
no adapter implements, a valuation every numerical test was blocked from, an
Excel that would not start, a write-up that was the family template because
the documentation agent could not be reached. They still came out as twenty
pages under the same cover as a validated swap, with the gap in a record
field the reader never sees.

The reviewer's rule (2026-10-20) is strict. A run that cannot say anything
about THIS workbook's numbers, or whose write-up is not about it, does not
produce a report:

  withheld  nothing can be said about the numbers: identification failed or
            found no registered model, no valuation ran, an environment fault
            (Excel, the agent) stopped a test, or the framework's value and
            the workbook's differ by an exact power of ten - a unit read
            differently, so neither value can be put to the trade. A short
            note records why and what to do; no PDF, no audit workbook, and
            no write-up is paid for.
  held      the validation finished, but the documentation was not written
            for this workbook. The run is kept; "Write documentation again"
            redoes only the write-up. Nothing is retried automatically.
  issued    the report is produced. Everything it could not establish is
            one register printed at the top of it, never only in a field.

Deterministic: nothing here calls an agent, and the same record always gives
the same verdict.
"""
from __future__ import annotations

import math

VERSION = "assessment.v1"

# What an agent provider says when the login the framework runs under has
# expired or was never made. Retrying cannot help; logging in again does.
LOGIN_MARKERS = ("failed to authenticate", "oauth", "not logged in", "/login", "invalid api key",
                 "authentication_error", "invalid x-api-key", "credit balance is too low")
LOGIN_ACTION = ("Log in to Claude Code again (run `claude` and then `/login` in a terminal), "
                "then repeat the step; nothing about the workbook was decided")


def login_problem(text):
    """Did an agent call fail because the framework's Claude login is missing or expired?"""
    lower = str(text or "").casefold()
    return any(marker in lower for marker in LOGIN_MARKERS)


def _short(text, limit=300):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _reason(code, text, action):
    return {"code": code, "text": text, "action": action}


def environment_fault(test):
    """The environment, not the workbook, stopped this test."""
    evidence = test.get("evidence") or {}
    reason = str(test.get("reason") or "")
    return (evidence.get("fault") == "environment" or reason.startswith(("Environment:", "Excel was unavailable"))
            or test.get("status") == "unassessed" and "Excel was unavailable" in reason)


def scale_factor(validation):
    """10**k when the workbook's own value is the framework's times an exact power of ten."""
    for test in (validation or {}).get("tests") or []:
        if test.get("id") == "workbook_recalculation":
            factor = (test.get("evidence") or {}).get("scale_factor")
            return factor if isinstance(factor, (int, float)) and math.isfinite(factor) else None
    return None


def power_of_ten(workbook, framework):
    """The signed power of ten (|exponent| >= 1) the workbook's figure is of the framework's, or None.

    A notional read in millions, a price quoted per hundred: both scale a
    linear value by exactly 10**k. A model difference practically never
    does, so an exact power of ten is a reading to settle, not a finding.
    """
    try:
        workbook, framework = float(workbook), float(framework)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(workbook) and math.isfinite(framework)) or workbook == 0 or framework == 0:
        return None
    ratio = workbook / framework
    exponent = round(math.log10(abs(ratio)))
    if exponent == 0 or not math.isclose(abs(ratio), 10.0 ** exponent, rel_tol=1e-6):
        return None
    return math.copysign(10.0 ** exponent, ratio)


def withhold_reasons(submission, validation):
    """Why nothing about this workbook's numbers can be said, before any write-up is paid for."""
    submission, validation = submission or {}, validation or {}
    inference = submission.get("inference") or {}
    if inference.get("error"):
        error = inference["error"]
        return [_reason("identification_failed", "Identification did not run: " + _short(error),
                        LOGIN_ACTION if login_problem(error) else
                        "Retry identification (with a larger budget if it ran out); nothing about the workbook was decided")]
    reasons = []
    spec = submission.get("specification") or {}
    basis = submission.get("identity_basis")
    if not spec.get("adapter") or basis in (None, "none"):
        name = submission.get("inferred_model_name")
        reasons.append(_reason("no_model",
                               (f"The workbook was read as {name}, which no registered pricing adapter implements" if name
                                else "No registered model was identified in the workbook"),
                               "Search QuantLib for a pricer, or re-identify with guidance on which sheet and model to read"
                               if name else "Re-identify with guidance on which sheet and model to read"))
    tests = validation.get("tests") or []
    faults = [t for t in tests if environment_fault(t)]
    if faults:
        first = _short(str(faults[0].get("reason") or "").removeprefix("Environment: "), 200)
        reasons.append(_reason("environment",
                               f"The environment stopped {len(faults)} test(s) ({', '.join(t['id'] for t in faults[:4])}"
                               f"{' and more' if len(faults) > 4 else ''}): {first}",
                               "Run validation again once Excel is available; the workbook was not at fault"))
    base = next((t for t in tests if t.get("id") == "base_valuation"), None)
    if not any(r["code"] == "no_model" for r in reasons):
        if base is None or base.get("status") != "passed":
            why = _short((base or {}).get("reason") or "the base valuation did not run", 300)
            # The fix the recorded cause calls for (save the workbook in Excel,
            # say which cell is the input), not a generic "map what is missing".
            import explanations
            hinted = [p["hint"] for p in explanations.for_submission(submission) if p.get("hint")]
            reasons.append(_reason("no_valuation", "No valuation could be produced: " + why,
                                   "Confirm the identity under your name" if "identity requires review" in why.casefold()
                                   else hinted[0] if hinted
                                   else "Supply or map what the valuation is missing, then run validation again"))
    factor = scale_factor(validation)
    if factor:
        reasons.append(_reason("scale",
                               f"The workbook's value is the framework's times {factor:g} exactly: a unit is read differently "
                               "on one side (a notional in millions, a price per hundred), so neither value can be put to the trade",
                               "Say how the notional and the output are quoted (a note with the workbook, or re-identify with "
                               "guidance), then run validation again"))
    return reasons


def documentation_reasons(documentation):
    """Why the write-up is not about this workbook, if it is not."""
    tailoring = (documentation or {}).get("tailoring") or {}
    state = tailoring.get("state")
    if state == "tailored":
        failed = (tailoring.get("parts") or {}).get("failed") or []
        theirs = {i for f in failed for i in f.get("ids") or []}
        left = len(theirs & set(tailoring.get("unreviewed") or [])) if theirs else sum(int(f.get("statements") or 0) for f in failed)
        if failed and left:
            sections = sorted({s for f in failed for s in f.get("sections") or []})
            return [_reason("documentation_partial",
                            f"The documentation agent did not complete the {', '.join(sections)} part ({_short(failed[0].get('reason'), 200)}); "
                            f"{left} statement(s) are the family template, not written for this workbook",
                            LOGIN_ACTION if login_problem(failed[0].get("reason")) else "Write the documentation again")]
        return []
    why = {"disabled": "the documentation agent is switched off (QM_DOCUMENTATION_AGENT)",
           None: "the run recorded no documentation write-up"}.get(state, _short(tailoring.get("reason") or state, 300))
    return [_reason("documentation", "The documentation was not written for this workbook: " + why,
                    LOGIN_ACTION if login_problem(why) else "Write the documentation again (the validation is kept)")]


def _listed(names, limit=4):
    names = list(names)
    shown = ", ".join(names[:limit])
    return shown + (f" and {len(names) - limit} more" if len(names) > limit else "")


def register(submission, validation, documentation):
    """Everything this assessment did not establish, one entry per gap, each with what to do.

    Failures are not gaps: they are findings, listed apart. A gap is what was
    not looked at, not settled, or taken on trust."""
    submission, validation, documentation = submission or {}, validation or {}, documentation or {}
    spec = submission.get("specification") or {}
    tests = validation.get("tests") or []
    by = {t["id"]: t for t in tests}
    gaps = []
    def gap(area, text, action):
        gaps.append({"area": area, "gap": text, "action": action})
    basis = submission.get("identity_basis")
    if basis == "presumed":
        who = (documentation.get("governance") or {}).get("reviewed_by")
        gap("Identity", "The model identity is presumed, not established from the calculation"
            + (f"; {who} took responsibility for it in this run" if who and who != "Not supplied" else "")
            + ". Every figure is conditional on it.", "Confirm the identity, or correct it and run again")
    check = submission.get("reading_check") or {}
    state = check.get("state")
    if state in ("differs", "incomplete"):
        gap("Reading", f"The framework's rebuild of the workbook from this reading {'did not reproduce it' if state == 'differs' else 'could not be completed'}"
            f"; the validation ran on it anyway{' under ' + check['validated_by'] if check.get('validated_by') else ''}.",
            "Adopt an alternative reading or correct the identification, then run again")
    elif state in ("not_checked", "error"):
        gap("Reading", "The reading was not rebuilt in Excel and compared with the workbook ("
            + _short(check.get("reason") or state, 200) + ").", "Check the reading again")
    import explanations
    for problem in explanations.for_submission(submission, spec.get("input_issues") or []):
        gap("Inputs", problem["title"] + (f". {problem['meaning']}" if problem["meaning"] else ""),
            problem["hint"] or "Map or supply the input")
    settled = set((((by.get("unstated_conventions") or {}).get("evidence") or {}).get("confirmation") or {}).get("confirmed") or [])
    unstated = [a for a in spec.get("assumptions") or [] if a.get("status") in ("inferred", "assumed") and a.get("path") not in settled]
    if unstated:
        assumed = [a["path"] for a in unstated if a.get("status") == "assumed"]
        inferred = [a["path"] for a in unstated if a.get("status") == "inferred"]
        parts = ([f"{len(inferred)} read from formulas or labels ({_listed(inferred)})"] if inferred else []) + \
                ([f"{len(assumed)} set to the neutral default because the workbook is silent ({_listed(assumed)})"] if assumed else [])
        gap("Conventions", f"{len(unstated)} convention(s) the valuation ran on are not held in any cell and were not confirmed "
            f"by the workbook's own value: {'; '.join(parts)}.", "Confirm each (section 4), or state them in the workbook")
    measure = spec.get("output_measure") or {}
    missing = [f for f in ("currency", "unit", "quotation_basis", "sign_convention") if not measure.get(f)]
    if missing:
        gap("Output quotation", f"The output's {', '.join(m.replace('_', ' ') for m in missing)} is not stated.",
            "Map the cells that state how the output is quoted")
    for text in (documentation.get("completeness") or {}).get("gaps") or []:
        if "own basis is assumed" in text:
            gap("Output quotation", text + ".", "State how the output is quoted, or confirm the assumed basis")
    recalculation = by.get("workbook_recalculation")
    if recalculation and recalculation["status"] in ("blocked", "unassessed", "not_applicable"):
        gap("Workbook comparison", "The framework's value was not compared with the workbook's own recalculated value: "
            + _short(recalculation.get("reason") or recalculation["status"], 260), "Settle what stopped the comparison")
    elif recalculation is None and spec.get("adapter"):
        gap("Workbook comparison", "The workbook was not recalculated in this run.", "Run validation with Excel available")
    # The live market, which a reviewer asked for: one entry saying why it did
    # not settle, rather than a test id among the others not run.
    live = [t for t in tests if t.get("category") == "live_market"]
    unsettled = next((t for t in live if t["status"] in ("blocked", "not_applicable", "unassessed")), None)
    if unsettled and not any(t["id"] == "workbook_live_market" and t["status"] in ("passed", "failed") for t in live):
        from live_market import PREFIX                    # one spelling of it, so this cannot drift
        why = _short(str(unsettled.get("reason") or unsettled["status"]).removeprefix(PREFIX), 260)
        gap("Live market", why if why.startswith("Not ") else "Not tested on the live market: " + why,
            "Settle what stopped it and run validation again, or change or stop the live series")
    blocked = {}
    for t in tests:
        if t["status"] == "blocked" and t["id"] != "workbook_recalculation" and t.get("category") != "live_market":
            blocked.setdefault(_short(t.get("reason") or "prerequisites missing", 220), []).append(t["id"])
    for why, ids in blocked.items():
        gap("Tests not run", f"{len(ids)} test(s) not run ({_listed(ids)}): {why}", "Remove what blocks them")
    for t in tests:
        if t["status"] == "unassessed" and t["id"] not in ("unstated_conventions",):
            gap("Tests not settled", f"{t['id']}: " + _short(t.get("reason") or "not settled", 260), "Settle it (section 8)")
    for t in tests:
        # Not a failure: the framework calculated the case and the workbook gave no value at it.
        if t["status"] == "not_calculated":
            gap("Scenarios not calculated", "The workbook could not calculate " + t["id"].removeprefix("workbook_").replace("_", " ")
                + ": " + _short(t.get("reason") or "no value", 260),
                "Guard the formula for this case, or state that the workbook does not support it")
    downstream = documentation.get("untested_outputs") or []
    if downstream:
        cells = [f"{d.get('sheet')}!{d.get('cell')}" for d in downstream]
        gap("Outputs", f"{len(cells)} cell(s) computed from the validated outputs were not themselves tested ({_listed(cells, 3)}).",
            "Map them as outputs if they are relied on")
    if submission.get("macro_project"):
        gap("Workbook content", "The workbook's VBA project was never executed or reviewed; what it does to the inputs is outside this assessment.",
            "Review the macros separately")
    # A cell that reads as an input but that no formula behind the value reads:
    # the workbook implements one branch whatever it holds.
    for inert in ((by.get("workbook_scenario_coverage") or {}).get("evidence") or {}).get("inert_cells") or []:
        gap("Workbook content", f"{inert['cell']} holds the {inert['path'].replace('_', ' ')} ({inert.get('held')!r}), but "
            f"{inert.get('value_cell', 'the value')} does not read it: the workbook implements that branch whatever the cell says.",
            "Make the value read it, or mark it as a label")
    scope = submission.get("unsupported_scope") or {}
    if scope.get("set_aside"):
        gap("Workbook content", f"{len(scope['set_aside'])} cell(s) call functions the framework cannot evaluate and were set aside.",
            "Review those cells separately")
    tailoring = documentation.get("tailoring") or {}
    for f in tailoring.get("review") or []:
        if not f.get("settled"):
            gap("Documentation", f"A contradiction the documentation review could not settle: {f.get('statement')}: "
                + _short(f.get("explanation"), 200), "Correct the statement or the record")
    if tailoring.get("review_error"):
        gap("Documentation", "The independent review of the write-up did not complete (" + _short(tailoring["review_error"], 160)
            + "); its statements stand unreviewed.", "Write the documentation again")
    governance = documentation.get("governance") or {}
    if governance.get("owner") in (None, "", "Not supplied"):
        gap("Governance", "No model owner is recorded and no approval is granted; this report tests numerical consistency only.",
            "Name the owner and take the report through approval")
    return gaps


def findings(validation):
    return [{"test": t["id"], "reason": _short(t.get("reason") or "failed", 300)}
            for t in (validation or {}).get("tests") or [] if t["status"] == "failed"]


def assess(submission, validation, documentation=None, *, withheld=None):
    """The verdict: withheld, held or issued, with the reasons and the register."""
    reasons = withhold_reasons(submission, validation) if withheld is None else withheld
    if reasons:
        return {"version": VERSION, "state": "withheld", "reasons": reasons, "gaps": [], "findings": findings(validation),
                "summary": "Not assessed: " + reasons[0]["text"]}
    held = documentation_reasons(documentation)
    gaps = register(submission, validation, documentation)
    found = findings(validation)
    if held:
        return {"version": VERSION, "state": "held", "reasons": held, "gaps": gaps, "findings": found,
                "summary": "Validated; report held: " + held[0]["text"]}
    open_gaps = [g for g in gaps if g["area"] != "Governance"]
    summary = (f"{len(found)} finding(s) and {len(open_gaps)} open gap(s)" if found or open_gaps
               else "Nothing open within the executed scope")
    return {"version": VERSION, "state": "issued", "reasons": [], "gaps": gaps, "findings": found,
            "complete": not found and not open_gaps, "summary": summary}


def of_report(report):
    """A model-validation report's verdict: the one recorded when it was written,
    or, for a report written before this gate existed, the same rule applied to
    its record now. Other report kinds have none."""
    report = report or {}
    if report.get("template") != "model_validation": return None
    if report.get("assessment"): return report["assessment"]
    return {**assess(report.get("submission"), (report.get("run") or {}).get("validation"), report.get("documentation")),
            "legacy": True}


def refusal(assessment):
    """Why a deliverable of this report is not served, for the person who asked."""
    reasons = (assessment or {}).get("reasons") or []
    lead = ("This run was not assessed, so no report was produced" if assessment.get("state") == "withheld"
            else "The validation finished, but the report is held")
    return lead + ": " + "; ".join(f"{r['text']} ({r['action']})" for r in reasons[:3])


def note_text(assessment):
    """The short 'not assessed' note: why, and what to do. Plain text, one reason per line."""
    a = assessment or {}
    title = {"withheld": "Not assessed - no report was produced", "held": "Validated - the report is held"}.get(a.get("state"), "Assessed")
    lines = [title, ""]
    for r in a.get("reasons") or []:
        lines.append(f"- {r['text']}")
        lines.append(f"  What to do: {r['action']}")
    return "\n".join(lines)
