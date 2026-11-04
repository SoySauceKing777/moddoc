"""One submission seen as one conversation.

The workbench used to scatter a run across panels - a submission row with a
fold of text under it, a separate list of analysis jobs, pop-up notices - and
the reviewer assembled the story. Here it is assembled once, in order:
what was submitted, what the inspection found, what the identification agent
concluded, what the reviewer said back, what ran and what it found. The page
only draws it.

Everything here reads records; nothing here decides, prices or calls an agent.
Text an agent wrote is rendered through `math_render.prose`, which escapes it
and typesets only what parses as a formula; every other string is sent as data
and escaped by the page.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from pathlib import Path

import explanations
import math_render
from model_documentation import cited_cells
from pricing_engine import ADAPTERS
from workbench_store import MissingRecord
from workbook_execution import INSPECTION_VERSION

ACTIVE = ("queued", "running")
RUN_MODES = ("analysis", "documentation", "pricer_search", None, "evidence_extraction", "evidence_run")
# A documentation-only job continues the analysis it rewrites: it is one more
# validation step in the thread, and the latest of either says how the run stands.
REPORT_MODES = ("analysis", "documentation")
MESSAGE_KIND = "thread_message"
_CELL_BLOCKER = re.compile(r"^(?P<cell>.+?!\$?[A-Z]{1,3}\$?\d+): unsupported (?P<what>.+)$")


# ---------------------------------------------------------------------------
# Plain-language readings of what the framework records.
# ---------------------------------------------------------------------------

def group_blockers(items, limit=8):
    """Collapse a blocker list into one line per cause, with what it means.

    The inspection records one entry per offending cell; 27 cells calling the
    same VBA function read as 27 separate problems. Grouped, they are one.
    `limit` caps the cells listed per cause (None lists them all, for a log).
    """
    groups = OrderedDict()
    for raw in items or []:
        text = str(raw)
        match = _CELL_BLOCKER.match(text)
        if match:
            names = re.findall(r"'([^']+)'", match.group("what"))
            if names:
                key = "fn:" + ",".join(names)
                label = ", ".join(names)
                meaning = (f"{label} is not an Excel built-in the framework can evaluate - usually a VBA or add-in "
                           "function. With macros disabled Excel cannot compute it, so these cells cannot be recalculated.")
                title = lambda n, first, label=label: (f"{n} cells call {label}" if n > 1 else f"{first} calls {label}")
            else:
                key = "reference"
                meaning = "The formula reaches outside the workbook or into an Excel table by name; neither can be recalculated in isolation."
                title = lambda n, first: (f"{n} cells use an external or structured reference" if n > 1
                                          else f"{first} uses an external or structured reference")
            group = groups.setdefault(key, {"title": title, "meaning": meaning, "cells": []})
            group["cells"].append(match.group("cell"))
            continue
        if "custom XML" in text:
            key, sentence = "customxml", "The package carries custom XML metadata"
            meaning = ("Office or SharePoint document metadata stored alongside the sheets. It cannot compute anything. "
                       "This run was inspected when it still blocked; re-checking with the current rules records it instead.")
        elif "pivot-cache" in text:
            key, sentence = "pivot", "The package carries a pivot cache"
            meaning = "Cached pivot-table data. It cannot compute anything, but the current rule holds the workbook for review."
        elif text.startswith("Circular reference"):
            key, sentence = "circular", text
            meaning = "Excel resolves a cycle by iteration; a validation cannot reproduce such a value deterministically."
        else:
            key, sentence, meaning = "text:" + text, text, ""
        groups.setdefault(key, {"title": lambda n, first, s=sentence: s, "meaning": meaning, "cells": []})
    out = []
    for group in groups.values():
        cells = group["cells"]
        shown = cells if limit is None else cells[:limit]
        out.append({"title": group["title"](len(cells), cells[0] if cells else ""), "meaning": group["meaning"],
                    "count": max(1, len(cells)), "cells": shown, "more": len(cells) - len(shown)})
    return out


def inference_problem(error):
    """What an identification failure means and what the reviewer can do about it."""
    text = str(error or "")
    lower = text.lower()
    from assessment import LOGIN_ACTION, login_problem
    if login_problem(text):
        return {"kind": "login", "title": "The framework's Claude login has expired",
                "meaning": "The identification agent could not sign in, so it never read the workbook. This says nothing "
                           "about the workbook, and retrying will fail the same way until the login is renewed.",
                "hint": LOGIN_ACTION + "."}
    if "maximum budget" in lower or "max_budget" in lower:
        spent = re.search(r"\(\$([\d.]+)\)", text)
        return {"kind": "budget", "title": "Identification ran out of budget",
                "meaning": (f"The identification agent stopped at its ${spent.group(1) if spent else '?'} limit before it "
                            "answered. Large workbooks - many sheets, several products - take more reading. Nothing was "
                            "identified, so nothing can be priced yet."),
                "hint": "Retry with a larger budget, or tell me which sheet and which model to look at."}
    if "timed out" in lower:
        return {"kind": "timeout", "title": "Identification timed out",
                "meaning": "The identification agent did not answer in time. Nothing was identified.",
                "hint": "Retry; if it times out again, tell me which sheet to look at."}
    if "invalid inference model" in lower or "budget must be greater than zero" in lower:
        return {"kind": "configuration", "title": "The identification is not set up correctly",
                "meaning": f"A setting for the identification agent is out of range ({text}), so it was never started. "
                           "This says nothing about the workbook.",
                "hint": "Ask whoever runs the workbench to correct the setting, then retry identification."}
    if "max_turns" in lower or "maximum number of turns" in lower:
        return {"kind": "turns", "title": "Identification stopped before it answered",
                "meaning": "The identification agent used every step it is allowed without giving an answer. Nothing was identified.",
                "hint": "Retry; if it stops again, tell me which sheet and which model to look at."}
    if "unavailable" in lower or "did not complete" in lower:
        return {"kind": "unavailable", "title": "The identification agent could not be reached",
                "meaning": "The call to Claude failed before an answer came back. This says nothing about the workbook.",
                "hint": "Retry identification."}
    return {"kind": "contract", "title": "Identification did not produce a usable answer",
            "meaning": "The agent answered, but its answer broke the framework's rules twice and was refused.",
            "hint": "Retry, or tell me what the workbook is so the next answer has a place to start."}


def _cell_values(sub):
    return {(c.get("sheet"), c.get("cell")): c.get("value")
            for c in (sub.get("workbook_evidence") or {}).get("cells") or []}


def _display(value):
    if isinstance(value, float): return f"{value:.10g}"
    return value


# ---------------------------------------------------------------------------
# Timeline items.
# ---------------------------------------------------------------------------

def upload_item(sub):
    path = Path(sub.get("path") or "")
    size = path.stat().st_size if path.exists() else None
    note = sub.get("submission_note") or {}
    return {"kind": "upload", "role": "user", "at": sub.get("created_at"), "file": sub.get("original_name"),
            "bytes": size, "sha256": (sub.get("workbook_sha256") or "")[:12],
            # What the submitter typed with the workbook, signed.
            "note": note.get("text"), "author": note.get("by")}


SET_ASIDE_MEANING = ("No output the identification mapped reads these cells, so they are recorded and set aside "
                     "instead of blocking the validation. They are not validated.")


def custom_xml_summary(custom):
    """What the package's custom XML is, in one line's worth of facts."""
    if not custom: return None
    parts = custom.get("parts") or []
    return {"kinds": list(dict.fromkeys(p["kind"] for p in parts if p.get("recognised"))),
            "unrecognised": [f"{p['part']} <{p.get('root') or '?'}>" for p in parts if not p.get("recognised")],
            "xml_maps": bool(custom.get("xml_maps"))}


def set_aside_groups(sub, limit=8):
    scope = sub.get("unsupported_scope") or {}
    if not scope.get("scoped"): return []
    return [{**g, "meaning": SET_ASIDE_MEANING}
            for g in group_blockers([c["text"] for c in scope.get("set_aside") or []], limit=limit)]


def inspection_item(sub, limit=8):
    layout = sub.get("layout") or []
    evidence = sub.get("workbook_evidence") or {}
    table = sub.get("case_table") or {}
    return {"kind": "inspection", "role": "system", "at": sub.get("created_at"),
            "sheets": [l.get("sheet") for l in layout], "formulas": len(sub.get("formulas") or []),
            "named_ranges": len(sub.get("named_ranges") or {}), "cells": len(evidence.get("cells") or []),
            "truncated": bool(evidence.get("truncated")), "macro_project": sub.get("macro_project"),
            "custom_xml": custom_xml_summary(sub.get("custom_xml")),
            "case_table": {"sheet": table.get("sheet"), "rows": len(table.get("rows") or [])} if table.get("rows") else None,
            "blockers": group_blockers(list(sub.get("blocked") or []) + list(sub.get("ambiguous_structure") or []),
                                       limit=limit),
            "set_aside": set_aside_groups(sub, limit),
            "outdated": not sub.get("binding_id") and sub.get("inspection_version") != INSPECTION_VERSION}


def identification_item(sub):
    """The identification as it stands on the submission: pending, failed or decided."""
    inference = sub.get("inference") or {}
    # When this reading reached the submission, not when the decision was
    # first made: a cached decision can be older than the upload itself.
    at = sub.get("inspected_at") or sub.get("created_at")
    guidance = [g.get("text") for g in sub.get("reviewer_guidance") or [] if g.get("text")]
    base = {"kind": "identification", "role": "agent", "at": at, "guidance": guidance[-1:]}
    if sub.get("state") == "inferring" or inference.get("status") == "pending":
        return {**base, "state": "pending"}
    if inference.get("error") or not inference.get("decision"):
        return {**base, "state": "failed", "error": inference.get("error") or "No decision was recorded",
                "problem": inference_problem(inference.get("error"))}
    decision = inference["decision"]
    values = _cell_values(sub)
    adapter = decision.get("adapter")
    evidence = [{"cell": f"{e.get('sheet')}!{e.get('cell')}",
                 "content": e.get("formula") if e.get("formula") else _display(e.get("value")),
                 "is_formula": bool(e.get("formula")), "observation": e.get("observation"),
                 "observation_html": math_render.prose(e.get("observation"))}
                for e in cited_cells(sub, decision.get("evidence") or [])]
    inputs = [{"parameter": m.get("parameter"), "cell": f"{m.get('sheet')}!{m.get('cell')}",
               "value": _display(values.get((m.get("sheet"), m.get("cell"))))}
              for m in decision.get("input_mappings") or []]
    outputs = [{"measure": m.get("measure"), "cell": f"{m.get('sheet')}!{m.get('cell')}"}
               for m in decision.get("output_mappings") or []]
    already = set(sub.get("blocked") or []) | set(sub.get("ambiguous_structure") or [])
    remaining = [b for b in dict.fromkeys(sub.get("pricing_blockers") or []) if b not in already]
    # What the valuation runs on that no stored cell holds: read from the
    # formulas, worked out from mapped cells, or the neutral convention.
    as_built = [{"path": a.get("path"), "status": a.get("status"), "reason": a.get("reason"),
                 "value": (f"{len(a['value'])} values" if isinstance(a.get("value"), list) else _display(a.get("value")))}
                for a in (sub.get("specification") or {}).get("assumptions") or []]
    return {**base, "state": "decided", "status": decision.get("status"), "basis": sub.get("identity_basis"),
            "model_name": decision.get("model_name"), "adapter": adapter,
            "adapter_label": ADAPTERS.get(adapter, {}).get("label") if adapter else None,
            # The words as the agent wrote them beside their typeset form: the
            # page shows the one, a run log quotes the other.
            "explanation": decision.get("explanation"),
            "explanation_html": math_render.prose(decision.get("explanation")),
            "missing_information": list(decision.get("missing_information") or []),
            "evidence": evidence, "missing_html": [math_render.prose(m) for m in decision.get("missing_information") or []],
            "inputs": inputs, "outputs": outputs, "structured": len(decision.get("structured_mappings") or []),
            "as_built": as_built, "rejected_mappings": list(decision.get("rejected_mappings") or []),
            # Outputs the agent mapped that read a cell nothing here can evaluate.
            "unvalidated": list((sub.get("unsupported_scope") or {}).get("unvalidated") or []),
            "blockers": remaining, "cost_usd": inference.get("cost_usd"), "cached": bool(inference.get("cached")),
            # Each blocker with the recorded cause that explains it, and what to do.
            "problems": explanations.for_submission(sub, remaining), "saved_values": sub.get("saved_values"),
            "model": inference.get("model")}


def test_reason(test):
    """One readable line for why a test came out as it did. A structural
    test's finding is a list of cells; it reads as the causes, grouped."""
    if test.get("reason"): return str(test["reason"])[:300]
    actual = test.get("actual")
    if isinstance(actual, list):
        return "; ".join(g["title"] for g in group_blockers([str(a) for a in actual]))[:300]
    if isinstance(actual, dict):
        return ", ".join(f"{k}: {v}" for k, v in actual.items())[:300]
    return str(actual if actual is not None else "")[:300]


def documentation_summary(documentation):
    """How the report's narrative was written for this workbook, or None for a
    report that predates the documentation agent."""
    t = (documentation or {}).get("tailoring") or {}
    if not t: return None
    return {"state": t.get("state"), "reason": t.get("reason"), "counts": t.get("counts") or {},
            "open": [{"statement": f.get("statement"), "explanation": f.get("explanation"), "outcome": f.get("outcome")}
                     for f in t.get("review") or [] if not f.get("settled")][:8],
            "review_error": t.get("review_error"), "cost_usd": t.get("cost_usd"), "cached": bool(t.get("cached")),
            # Parts of the template the agent did not complete: printed as template text.
            "failed_parts": [{k: f.get(k) for k in ("part", "sections", "statements", "reason")}
                             for f in (t.get("parts") or {}).get("failed") or []],
            # Card statements the agent found wrong in general: for the card's reviewer.
            "card_feedback": [{k: f.get(k) for k in ("id", "statement", "problem", "suggestion")}
                              for f in t.get("card_feedback") or []][:8]}


def live_summary(live):
    """The live market as the run used it, compactly, or None for a run without it."""
    if not live: return None
    snapshot = live.get("snapshot") or {}
    return {"state": live.get("state"), "reason": live.get("reason"), "market_date": live.get("market_date"),
            "series": live.get("series"), "chosen_by": live.get("chosen_by"),
            "snapshot_sha256": snapshot.get("sha256"), "taken_at": snapshot.get("taken_at"),
            "framework": (live.get("framework") or {}).get("value"), "booked_value": live.get("booked_value"),
            "workbook": live.get("workbook"),
            "inputs": [{k: i.get(k) for k in ("input", "booked", "live", "source", "derived")} for i in live.get("inputs") or []][:8],
            "kept_as_booked": [{k: i.get(k) for k in ("input", "value", "why")} for i in live.get("kept_as_booked") or []][:8]}


def report_summary(report):
    """What a finished analysis found, in the order a reviewer reads it."""
    run = report.get("run") or {}
    validation = run.get("validation") or {}
    tests = {t["id"]: t for t in validation.get("tests") or []}
    documentation = report.get("documentation") or {}
    framework = run.get("framework") or {}
    def check(test_id):
        test = tests.get(test_id)
        return {"status": test["status"], "reason": test.get("reason") or ""} if test else None
    blocked = OrderedDict()
    for test in validation.get("tests") or []:
        if test["status"] == "blocked":
            reason = test.get("reason") or "Prerequisites missing"
            blocked[reason] = blocked.get(reason, 0) + 1
    return {"report_id": report.get("id"), "title": documentation.get("title"), "state": validation.get("state"),
            "counts": validation.get("counts") or {},
            "value": framework.get("value"), "currency": framework.get("currency"),
            "quotation_basis": framework.get("quotation_basis"), "sign_convention": framework.get("sign_convention"),
            "checks": {"base_valuation": check("base_valuation"), "independent_repricing": check("independent_repricing"),
                       "workbook_recalculation": check("workbook_recalculation"),
                       # Only on a run a reviewer asked to test on the live market.
                       **({"workbook_live_market": check("workbook_live_market") or check("live_market_inputs")}
                          if validation.get("live_market") else {})},
            "live_market": live_summary(validation.get("live_market")),
            "failed": [{"id": t["id"], "reason": test_reason(t)}
                       for t in validation.get("tests") or [] if t["status"] == "failed"][:10],
            # Cases at a limit of the model the workbook gave no value for; the framework did.
            "not_calculated": [{"id": t["id"], "reason": test_reason(t)}
                               for t in validation.get("tests") or [] if t["status"] == "not_calculated"][:10],
            "blocked": [{"reason": r[:300], "count": n} for r, n in list(blocked.items())[:6]],
            # Why a run that agreed everywhere still reads "partial".
            "unassessed": [{"id": t["id"], "reason": test_reason(t)}
                           for t in validation.get("tests") or [] if t["status"] == "unassessed"][:10],
            "completeness": (documentation.get("completeness") or {}).get("technical"),
            "gaps": ((documentation.get("completeness") or {}).get("gaps") or [])[:8],
            "documentation": documentation_summary(documentation),
            # Whether a report was produced at all, and if not, why and what to do.
            "assessment": assessment_summary(report)}


def assessment_summary(report):
    from assessment import of_report
    verdict = of_report(report)
    if not verdict: return None
    return {"state": verdict["state"], "summary": verdict.get("summary"), "reasons": verdict.get("reasons") or [],
            "gaps": [g for g in verdict.get("gaps") or [] if g["area"] != "Governance"][:12],
            "legacy": bool(verdict.get("legacy"))}


def job_item(store, job):
    item = {"role": "system", "at": job.get("created_at"), "job_id": job["id"], "state": job["state"],
            "events": [e.get("message") for e in (job.get("events") or [])][-4:], "error": job.get("error"),
            "reviewed_by": job.get("reviewed_by") or job.get("requested_by"),
            # Why it ended without a result, in words; the raw error stays beside it.
            "problem": explanations.job_problem(job)}
    if job.get("mode") == "evidence_extraction":
        return {**item, "kind": "evidence_extraction", "cases": job.get("case_ids") or [], "read": job.get("read"),
                "failed": job.get("failed"), "cost_usd": job.get("cost_usd"), "guidance": (job.get("guidance") or [])[-1:]}
    if job.get("mode") == "evidence_run":
        return {**item, "kind": "evidence_run", "summary": job.get("summary"), "report_id": job.get("report_id"),
                "pdf_error": job.get("pdf_error")}
    if job.get("mode") == "pricer_search":
        item["kind"] = "pricer_search"
        if job.get("candidate_id"):
            try:
                candidate = store.get("recipe_candidate", job["candidate_id"])
                dry = candidate.get("dry_run") or {}
                item["candidate"] = {"id": candidate["id"], "state": candidate.get("state"), "adapter": candidate.get("adapter"),
                                     "label": (candidate.get("recipe") or {}).get("label"), "value": dry.get("value"),
                                     "dry_run_error": dry.get("error"),
                                     "unsupported": candidate.get("unsupported_features") or []}
                # The latest thing the submitter said, as on the identification step.
                item["guidance"] = (candidate.get("guidance") or [])[-1:]
            except MissingRecord:
                pass
        return item
    item["kind"] = "analysis"
    if job.get("mode") == "documentation":
        item["rewrite"] = True
        item["reviewed_by"] = job.get("requested_by")
    if job.get("report_id"):
        try:
            item["result"] = report_summary(store.get("report", job["report_id"]))
            item["pdf_error"] = job.get("pdf_error")
            # The audit workbook: offered for every model-validation report (the
            # export writes it on demand), with what Excel made of it if known.
            issued = (item["result"].get("assessment") or {}).get("state", "issued") == "issued"
            item["audit"] = {"available": issued, "check": job.get("audit_check"), "error": job.get("audit_error")}
        except MissingRecord:
            pass
    return item


def message_items(message):
    """A stored thread message as one or two timeline items."""
    kind = message.get("kind")
    base = {"at": message.get("created_at"), "message_id": message["id"]}
    if kind == "identification":
        return [{**message["item"], **base, "superseded": False, "budget_usd": message.get("budget_usd"),
                 "requested_by": message.get("author")}]
    if kind == "question":
        items = [{**base, "kind": "question", "role": "user", "author": message.get("author"), "text": message.get("text")}]
        answer = message.get("answer") or {}
        state = message.get("state", "pending")
        items.append({"kind": "answer", "role": "agent", "at": answer.get("at") or message.get("created_at"),
                      "message_id": message["id"], "state": state, "text": answer.get("text"),
                      "text_html": math_render.prose(answer.get("text")) if answer.get("text") else None,
                      "action": answer.get("action"), "cost_usd": answer.get("cost_usd"), "error": answer.get("error")})
        return items
    if kind == "case_confirmation":
        return [{**base, "kind": "case_confirmation", "role": "user", "author": message.get("author"),
                 "text": message.get("text"), "case_id": message.get("case_id"),
                 "corrections": message.get("corrections") or [], "findings": message.get("findings")}]
    if kind == "market_data":
        return [{**base, "kind": "market_data", "role": "user", "author": message.get("author"), "text": message.get("text"),
                 "issues": message.get("issues") or [], "missing": message.get("missing") or {}}]
    if kind == "market_feed":
        return [{**base, "kind": "market_feed", "role": "user", "author": message.get("author"), "text": message.get("text"),
                 "sha256": message.get("sha256"), "filled": message.get("filled"), "refused": message.get("refused"),
                 "notes": message.get("notes") or []}]
    if kind == "recipe_proposal":
        return [{**base, "kind": "recipe_proposal", "role": "system", "author": message.get("author"),
                 "text": message.get("text"), "candidates": message.get("candidates") or []}]
    if kind == "live_market":
        return [{**base, "kind": "live_market", "role": "user", "author": message.get("author"), "text": message.get("text"),
                 "series": message.get("series"), "cleared": bool(message.get("cleared"))}]
    if kind == "reading_check":
        # Placed when the check finished, which is when it was recorded.
        return [{**reading_check_item(message.get("check") or {}), **base, "choice": message.get("choice")}]
    if kind == "reading_choice":
        return [{**base, "kind": "reading_choice", "role": "user", "author": message.get("author"),
                 "text": message.get("text"), "alternative": message.get("alternative")}]
    if kind in ("correction", "confirmation", "note"):
        return [{**base, "kind": kind, "role": "system" if kind == "note" else "user",
                 "author": message.get("author"), "text": message.get("text"), "budget_usd": message.get("budget_usd"),
                 # Guidance the framework measured (a reading-check retry), not words a person typed.
                 "source": message.get("source")}]
    return []


# A held reading waits for the reviewer; these are the states that hold it.
READING_HELD = ("differs", "incomplete")


def reading_check_item(check):
    """The reading check as a step: what the copy gave beside the workbook, and what else was tried."""
    def figures(entry):
        return {k: entry.get(k) for k in ("state", "copy_value", "workbook_value", "quantlib_value",
                                          "difference", "band", "reason", "quotation_factor", "quotation_contradicted")}
    alternatives = [{**figures(a), "id": a.get("id"), "label": a.get("label"), "detail": a.get("detail"),
                     "issues": list(a.get("issues") or [])[:4],
                     "uses_computed_cells": [c.get("range") for c in a.get("uses_computed_cells") or []]}
                    for a in check.get("alternatives") or []]
    perturbation = check.get("perturbation") or None
    return {"kind": "reading_check", "role": "system", **figures(check), "at": check.get("at"),
            "issues": list(check.get("issues") or [])[:6], "output": check.get("output"),
            "perturbation": {k: perturbation.get(k) for k in ("state", "label", "copy_value", "workbook_value",
                                                            "difference", "reason", "quotation_factor")} if perturbation else None,
            "uses_computed_cells": list(check.get("uses_computed_cells") or []),
            "alternatives": alternatives, "has_copy": bool(check.get("copy_path"))}


def reading_held(sub, jobs):
    """The check could not confirm the current reading, and no validation has run on it since."""
    check = sub.get("reading_check") or {}
    if check.get("state") not in READING_HELD: return False
    return not any(j.get("mode") == "analysis" and (j.get("created_at") or "") >= (check.get("at") or "") for j in jobs)


# ---------------------------------------------------------------------------
# The thread, its next steps, and the list of threads.
# ---------------------------------------------------------------------------

def _messages(store, submission_id):
    return sorted((m for m in store.list(MESSAGE_KIND) if m.get("submission_id") == submission_id),
                  key=lambda m: m.get("created_at") or "")


# A report written before the assessment gate carries no verdict on its job;
# the gate's rule is applied to its record once (reports are immutable).
_LEGACY_VERDICTS = {}


def _assessed(store, job):
    """The job, with the assessment its report stands under."""
    if (job.get("mode") not in REPORT_MODES or job.get("state") != "completed" or job.get("assessment_state")
            or not job.get("report_id")):
        return job
    rid = job["report_id"]
    if rid not in _LEGACY_VERDICTS:
        from assessment import of_report
        try: verdict = of_report(store.get("report", rid))
        except MissingRecord: verdict = None
        _LEGACY_VERDICTS[rid] = verdict["state"] if verdict else None
    return {**job, "assessment_state": _LEGACY_VERDICTS[rid]} if _LEGACY_VERDICTS[rid] else job


# Whether a run's report shows the workbook reproducing the framework on its
# own inputs, for jobs from before the job recorded it (reports are immutable).
_REPRODUCED = {}


def _reproduced(store, job):
    if (job.get("mode") not in REPORT_MODES or job.get("state") != "completed" or "workbook_reproduced" in job
            or not job.get("report_id")):
        return job
    rid = job["report_id"]
    if rid not in _REPRODUCED:
        try: tests = ((store.get("report", rid).get("run") or {}).get("validation") or {}).get("tests") or []
        except MissingRecord: tests = []
        _REPRODUCED[rid] = any(t.get("id") == "workbook_recalculation" and t.get("status") == "passed" for t in tests)
    return {**job, "workbook_reproduced": _REPRODUCED[rid]}


def _jobs(store, submission_id):
    return sorted((_reproduced(store, _assessed(store, j)) for j in store.list("job") if j.get("submission_id") == submission_id
                   and j.get("mode") in RUN_MODES),
                  key=lambda j: j.get("created_at") or "")


WHAT_LIVE_MARKET_IS = ("Testing on today's market takes a fresh snapshot from the free sources, moves this trade's "
                       "inputs to the market date and re-prices it there beside QuantLib. It is offered once a run has "
                       "shown the workbook reproducing the framework on its own inputs, and only where the free sources "
                       "cover the trade's market inputs and there is still a value left to reproduce.")


def live_actions(sub, last):
    """Testing on the live market: offered once a run has shown the workbook
    reproducing the framework on its own inputs, and only for a trade the free
    sources cover. The reviewer names the series; nothing is chosen for them.

    Where a run has got that far and the trade is still not one the live market
    can say anything about, the reason is said rather than left to a missing
    button: `offer`'s refusal is the note's own words. Before that it is said
    nothing about - a reviewer who has not yet validated is not told why a step
    they have not reached is unavailable."""
    import live_market
    ok, why = live_market.offer(sub)
    chosen = sub.get("live_market")
    if chosen:
        actions = [{"action": "live_market", "label": "Change the live market series", "secondary": True,
                    "form": {**live_market.choices(sub), "current": chosen.get("series")}}] if ok else []
        return actions + [{"action": "live_market_clear", "label": "Stop testing on the live market", "secondary": True,
                           "needs_name": True}]
    current = bool(last) and (last.get("created_at") or "") >= (sub.get("inspected_at") or "")
    if not (current and last.get("assessment_state") == "issued" and last.get("workbook_reproduced")):
        return []
    if ok:
        return [{"action": "live_market", "label": "Test on the live market", "secondary": True,
                 "form": live_market.choices(sub)}]
    return [{"action": "live_market_withheld", "note": True, "label": "Not tested on today's market",
             "why": why, "detail": WHAT_LIVE_MARKET_IS}]


def next_actions(sub, jobs, messages):
    """The steps the reviewer can take now, most useful first. Never taken for them."""
    return [s for s in thread_steps(sub, jobs, messages) if not s.get("note")]


def thread_steps(sub, jobs, messages):
    """The tray's contents: the steps above, and the notes saying why a step a
    reviewer might look for is not offered. A note is not a button and carries
    no `form`; the page draws it as a line, so nothing here is clickable that
    cannot be done."""
    if sub.get("state") == "inferring" or any(j["state"] in ACTIVE for j in jobs):
        return []
    check = sub.get("reading_check") or {}
    if check.get("state") == "running":
        return []
    inference = sub.get("inference") or {}
    if inference.get("error"):
        actions = [{"action": "reidentify", "label": "Retry identification", "needs_name": True}]
        if inference_problem(inference["error"])["kind"] == "login":
            from assessment import LOGIN_ACTION
            actions = [{"action": "reidentify", "label": "Retry identification after logging in again", "needs_name": True,
                        "detail": LOGIN_ACTION + ". A retry before that fails the same way."}]
        if inference_problem(inference["error"])["kind"] == "budget":
            actions.insert(0, {"action": "reidentify", "label": "Retry with a $1.50 budget", "budget_usd": 1.5, "needs_name": True,
                               "detail": "Up to $1.50 of your Claude allowance for this one identification."})
        return actions
    analyses = [j for j in jobs if j.get("mode") == "analysis"]
    basis = sub.get("identity_basis")
    actions = []
    last = next((j for j in reversed(jobs) if j.get("mode") in REPORT_MODES and j["state"] == "completed"), None)
    if last and last.get("assessment_state") == "held" and last.get("report_id"):
        # The validation finished and is kept; only the write-up is asked for again.
        actions.append({"action": "redocument", "label": "Write documentation again", "needs_name": True,
                        "report_id": last["report_id"],
                        "detail": "Re-runs only the write-up on the finished validation (about $0.50-$0.90 of your Claude "
                                  "allowance); no Excel and no re-identification."})
    if basis == "presumed":
        confirmed = any(j.get("reviewed_by") for j in analyses)
        actions.append({"action": "confirm", "needs_name": True,
                        "label": "Run validation again under my name" if confirmed else "Confirm this identity and run validation",
                        "detail": "A presumed identity prices only under a named reviewer; every figure is conditional on it."})
    elif basis == "established":
        actions.append({"action": "analyse", "label": "Run validation again" if analyses else "Run validation and documentation",
                        "secondary": bool(analyses) or bool(actions)})
    if not sub.get("binding_id") and basis in ("established", "presumed"):
        actions.extend(live_actions(sub, last))
    if basis == "none" and sub.get("pricer_search_available") \
            and not any(j.get("mode") == "pricer_search" for j in jobs):
        actions.append({"action": "search_pricer", "label": "Search QuantLib for a pricer", "needs_name": True,
                        "detail": "An agent proposes a QuantLib recipe (up to about $1 of your Claude allowance); a reviewer approves it before anything is priced through it."})
    hint = sub.get("evidence_hint")
    if not sub.get("binding_id") and (basis == "none" or hint):
        step = {"action": "as_evidence", "label": "Re-read as system-test evidence", "needs_name": True,
                "secondary": True,
                "detail": "For a workbook that records Murex system tests (booking instructions and screenshots) "
                          "rather than a model: reads its test cases instead. Costs nothing."}
        if hint and basis == "none":
            # It looks like evidence and no model was found in it: that is the step.
            step.update(secondary=False, detail=f"This workbook looks like system-test evidence: {hint['cases']} test "
                        f"case(s) with {hint['images']} screenshot(s), and no model in its cells. Reading it as evidence "
                        "costs nothing.")
            actions.insert(0, step)
            for later in actions[1:]: later["secondary"] = True
        else:
            actions.append(step)
    if not sub.get("binding_id") and sub.get("inspection_version") != INSPECTION_VERSION:
        # First: the rules this run was inspected under have since changed
        # what they block, and every other step would act on the old reading.
        actions.insert(0, {"action": "reidentify", "label": "Re-check with the current rules", "needs_name": True,
                           "detail": "Inspection has changed since this run: custom XML no longer blocks, and cells calling "
                                     "a macro function block only where the valuation reads them. The saved identification "
                                     "is reused when nothing else changed, so this normally costs nothing."})
        for later in actions[1:]: later["secondary"] = True
    if not sub.get("binding_id"):
        actions = reading_actions(sub, jobs, actions)
    return actions


def reading_actions(sub, jobs, actions):
    """A held reading replaces 'Run validation' with the ways out of the hold.
    Every one is a click: adopting a reading the framework already rebuilt and
    found to reproduce the workbook (free), asking the agent again with what
    was measured (spends the allowance), or validating anyway under a name."""
    from workbook_inference import configuration
    check = sub.get("reading_check") or {}
    if reading_held(sub, jobs):
        held = []
        # The best reading that reproduces the workbook; the others that do are
        # buttons on the check itself, beside their results.
        for alternative in [a for a in check.get("alternatives") or [] if a.get("state") == "matches"][:1]:
            held.append({"action": "adopt_reading", "alternative": alternative["id"], "needs_name": True,
                         "label": alternative["label"],
                         "detail": f"{alternative.get('detail') or ''}: the framework's copy built this way reproduces "
                                   "your workbook. Free; validation then runs under your name.".lstrip(": ")})
        try: budget = configuration()["budget_usd"]
        except Exception: budget = 0.5
        detail = (f"Sends what the check measured back to the identification agent: up to ${budget:.2f} "
                  "of your Claude allowance. The new reading is checked the same way.")
        # What only the file can fix, a new reading fixes only by not needing it.
        explained = explanations.for_submission(sub)
        cells = [p["cell"] for p in explained if p["kind"] == "workbook" and p.get("cell")]
        if cells and all(p["kind"] == "workbook" for p in explained):
            detail += (f" It helps only if another reading avoids {', '.join(dict.fromkeys(cells))}; otherwise "
                       f"{explanations.SAVE_IN_EXCEL[0].lower()}{explanations.SAVE_IN_EXCEL[1:]} first.")
        held.append({"action": "retry_reading", "needs_name": True, "secondary": bool(held),
                     "label": "Ask the AI to read it again", "detail": detail})
        held.append({"action": "validate_anyway", "needs_name": True, "secondary": True, "label": "Validate anyway",
                     "detail": "Runs validation on this reading under your name; the report records that the "
                               "framework's copy did not reproduce the workbook."})
        rest = [a for a in actions if a["action"] not in ("analyse", "confirm")]
        for a in rest: a["secondary"] = True
        return held + rest
    if check.get("state") in ("not_checked", "error"):
        actions.append({"action": "recheck_reading", "label": "Check the reading again", "secondary": True,
                        "detail": "Rebuilds the reading in Excel and compares it with your workbook. Costs nothing."})
    return actions


# ---------------------------------------------------------------------------
# System-test evidence runs.
# ---------------------------------------------------------------------------

READ_BUDGET_PER_CASE = 0.40


def evidence_item(sub):
    """Every test case as it stands: planned, read, confirmed, and what pricing needs."""
    import market_data
    from evidence_intake import booking_findings
    evidence = sub.get("evidence") or {}
    readings, confirmed = sub.get("readings") or {}, sub.get("confirmed_cases") or {}
    market = sub.get("market_data")
    cases = []
    for case in evidence.get("cases") or []:
        cid = case["case_id"]
        entry = readings.get(cid) or {}
        reading, done = entry.get("reading"), confirmed.get(cid)
        source = done or reading
        if done: findings = done.get("booking_findings") or []
        elif reading: findings = booking_findings(case, reading["booked"])
        else: findings = []
        plan = market_data.case_requests(case, market)
        cases.append({
            "case_id": cid, "title": case["title"], "product": case["product"], "product_label": case["product_label"],
            "contract": (case.get("contract") or {}).get("value"), "contract_cell": (case.get("contract") or {}).get("cell"),
            "sheet": case["sheet"], "planned": case["ticket"], "flags": case.get("flags") or [],
            "issues": case.get("issues") or [], "images": [i["image"] for i in case["images"]],
            "tester_checks": [{k: c.get(k) for k in ("cell", "formula", "label", "cached_value")} for c in case.get("tester_checks") or []],
            "reading": {"state": "read" if reading else "failed" if entry.get("error") else "none", "error": entry.get("error"),
                        "cached": entry.get("cached"), "cost_usd": entry.get("cost_usd"),
                        "issues": (reading or {}).get("issues") or [], "notes": (reading or {}).get("notes") or []},
            "booked": (source or {}).get("booked") or {}, "figures": (source or {}).get("figures") or [],
            "valuation": (source or {}).get("valuation") or {}, "price_basis": (source or {}).get("price_basis"),
            "confirmed": {"by": done["by"], "at": done["at"], "corrections": done.get("corrections") or []} if done else None,
            "booking_findings": findings, "findings_basis": "confirmed" if done else "as read",
            "pricing": {"blocked": plan.get("blocked"), "why": plan.get("why"), "missing": plan.get("missing") or [],
                        "adapter": plan.get("adapter")}})
    return {"kind": "evidence", "role": "system", "at": sub.get("converted_from_model_at") or sub.get("created_at"),
            "cases": cases, "issues": evidence.get("issues") or [], "products": evidence.get("products") or {},
            "images": evidence.get("images"),
            "market_data": {k: market.get(k) for k in ("uploaded_by", "uploaded_at", "issues", "feed_snapshots")} if market else None,
            "feed_snapshots": [{k: s.get(k) for k in ("sha256", "taken_at", "valuation_date", "requested_by", "counts")}
                               for s in sub.get("market_feed_snapshots") or []]}


def evidence_actions(sub, jobs):
    import market_data
    from pricing_engine import ADAPTERS as registered
    if any(j["state"] in ACTIVE for j in jobs): return []
    cases = (sub.get("evidence") or {}).get("cases") or []
    readings, confirmed = sub.get("readings") or {}, sub.get("confirmed_cases") or {}
    unread = [c["case_id"] for c in cases if c["images"] and not (readings.get(c["case_id"]) or {}).get("reading")]
    priced = [c for c in cases if c["product"] in market_data.PRICED_PRODUCTS]
    runs = [j for j in jobs if j.get("mode") == "evidence_run"]
    actions = []
    if unread:
        plural = "s" if len(unread) != 1 else ""
        actions.append({"action": "read_screenshots", "label": f"Read the screenshots ({len(unread)} test case{plural})",
                        "needs_name": True, "case_ids": unread,
                        "detail": f"Sends each case's screenshots to Claude: up to ${READ_BUDGET_PER_CASE * len(unread):.2f} of "
                                  "your allowance. Readings of the same screenshots are reused at no cost."})
    if confirmed:
        actions.append({"action": "run_evidence", "needs_name": True,
                        "label": "Run the comparison again" if runs else "Run the comparison",
                        "detail": "Prices what QuantLib can, recalculates the tester's checks, compares with Murex's confirmed "
                                  "figures and writes the report."})
    if priced:
        actions.append({"action": "market_template", "label": "Download the market-data template", "secondary": True})
        # One snapshot from the free feed, pre-filling a copy of the template.
        # The reviewer still checks it and uploads it under their name.
        dates = sorted({((c.get("valuation") or {}).get("system_date") or {}).get("date")
                        for c in confirmed.values()} - {None})
        actions.append({"action": "market_feed", "label": "Pre-fill from live feed", "secondary": True,
                        "form": {"valuation_date": dates[0] if len(dates) == 1 else None,
                                 "cases": [{"case_id": c["case_id"], "product": c["product"],
                                            "product_label": c.get("product_label") or c["product"]} for c in priced]}})
        actions.append({"action": "market_upload", "label": "Replace market data" if sub.get("market_data") else "Upload market data",
                        "needs_name": True, "secondary": True})
    if sub.get("market_data") and priced and not {market_data.YIELD_RECIPE, market_data.CASH_RECIPE} <= set(registered):
        actions.append({"action": "propose_recipes", "label": "Propose the QuantLib forward recipes", "needs_name": True,
                        "secondary": True,
                        "detail": "Dry-runs the shipped put-call parity recipes on this run's market data and lists them under "
                                  "Pricers, where a named reviewer approves them."})
    if actions and all(a.get("secondary") for a in actions): actions[0]["secondary"] = False
    return actions


def evidence_status(sub, jobs):
    active = [j for j in jobs if j["state"] in ACTIVE]
    if active:
        return {"label": "Reading screenshots…" if active[-1].get("mode") == "evidence_extraction" else "Comparing…", "tone": "run"}
    runs = [j for j in jobs if j.get("mode") == "evidence_run"]
    if runs:
        last = runs[-1]
        if last["state"] != "completed": return {"label": "Comparison " + last["state"].replace("_", " "), "tone": "bad"}
        if not (last.get("summary") or {}).get("comparisons"): return {"label": "Evidence: nothing compared yet", "tone": "warn"}
        return {"label": "Evidence compared", "tone": "ok"}
    readings, confirmed = sub.get("readings") or {}, sub.get("confirmed_cases") or {}
    if not any(r.get("reading") for r in readings.values()): return {"label": "Evidence: screenshots not read", "tone": "warn"}
    waiting = [cid for cid, r in readings.items() if r.get("reading") and cid not in confirmed]
    if waiting:
        plural = "s" if len(waiting) != 1 else ""
        return {"label": f"Evidence: {len(waiting)} case{plural} to confirm", "tone": "warn"}
    return {"label": "Evidence: ready to compare", "tone": "ok"}


def thread(store, submission_id):
    sub = store.get("submission", submission_id)
    messages = _messages(store, submission_id)
    jobs = _jobs(store, submission_id)
    items = [upload_item(sub), inspection_item(sub)]
    evidence = sub.get("submission_type") == "evidence"
    if evidence:
        items.append(evidence_item(sub))
    recorded = [m for m in messages if m.get("kind") == "identification"]
    pending = sub.get("state") == "inferring"
    if not recorded and not pending and not evidence:
        items.append(identification_item(sub))      # a run from before identifications were recorded
    for message in messages:
        items.extend(message_items(message))
    if pending:
        items.append(identification_item(sub))
    checking = (sub.get("reading_check") or {}).get("state") == "running"
    if checking:
        items.append({"kind": "reading_check", "role": "system", "state": "running",
                      "at": (sub.get("reading_check") or {}).get("at") or sub.get("inspected_at")})
    items.extend(job_item(store, job) for job in jobs)
    # Stable: the upload and its inspection share a timestamp and keep their order.
    items.sort(key=lambda item: item.get("at") or "")
    decided = [i for i in items if i["kind"] == "identification" and i.get("state") != "pending"]
    for item in decided[:-1]:
        item["superseded"] = True
    if decided:
        # A reading the reviewer adopted afterwards changes what the latest
        # identification's blockers said; the step says so instead of repeating them.
        latest = items.index(decided[-1])
        choice = next((i for i in reversed(items[latest + 1:]) if i["kind"] == "reading_choice"), None)
        if choice:
            decided[-1].update(blockers=[], adjusted={"by": choice.get("author"), "text": choice.get("text")})
    # Blockers explained by the identification they belong to: its refused
    # mappings say why an input is missing. Readings recorded before this was
    # kept are explained the same way, from what they recorded; a check's
    # issues are the reading's own, explained by the identification it checked.
    read = None
    for item in items:
        if item["kind"] == "identification" and item.get("state") == "decided":
            read = item
            if "problems" not in item:
                item["problems"] = explanations.problems(item.get("blockers"), item.get("rejected_mappings"),
                                                         item.get("saved_values") or sub.get("saved_values"), item.get("adapter_label"))
        elif item["kind"] == "reading_check" and item.get("issues"):
            item["problems"] = explanations.problems(item["issues"], (read or {}).get("rejected_mappings"),
                                                     (read or {}).get("saved_values") or sub.get("saved_values"),
                                                     (read or {}).get("adapter_label"))
    # Only the latest check speaks for the current reading; earlier ones stay as history.
    checks = [i for i in items if i["kind"] == "reading_check"]
    for item in checks[:-1]:
        item["superseded"] = True
    if checks and not checking:
        checks[-1]["held"] = reading_held(sub, jobs) and checks[-1].get("state") in READING_HELD
    busy = pending or checking or any(j["state"] in ACTIVE for j in jobs) or any(
        m.get("kind") == "question" and m.get("state", "pending") == "pending" for m in messages)
    # Steps and notes come from one pass: the notes are the steps not offered.
    steps = evidence_actions(sub, jobs) if evidence else thread_steps(sub, jobs, messages)
    return {"submission": {"id": sub["id"], "name": sub.get("original_name"), "created_at": sub.get("created_at"),
                           "state": sub.get("state"), "basis": sub.get("identity_basis"),
                           "model": sub.get("inferred_model_name"),
                           # The adapter the identification chose, not a candidate it weighed and refused.
                           "adapter": ((sub.get("inference") or {}).get("decision") or {}).get("adapter"),
                           "report_id": sub.get("latest_report_id"), "bound": bool(sub.get("binding_id"))},
            "submission_type": sub.get("submission_type") or "model",
            "items": items, "actions": [s for s in steps if not s.get("note")],
            "notes": [s for s in steps if s.get("note")],
            "busy": busy, "status": status(sub, jobs, messages)}


def status(sub, jobs, messages):
    """(label, tone) for the thread list: one phrase a reviewer scans for."""
    if sub.get("submission_type") == "evidence": return evidence_status(sub, jobs)
    active = [j for j in jobs if j["state"] in ACTIVE]
    if sub.get("state") == "inferring": return {"label": "Identifying…", "tone": "run"}
    if active:
        return {"label": "Searching for a pricer…" if active[-1].get("mode") == "pricer_search" else "Validating…", "tone": "run"}
    if (sub.get("reading_check") or {}).get("state") == "running":
        return {"label": "Checking the reading…", "tone": "run"}
    if any(m.get("kind") == "question" and m.get("state", "pending") == "pending" for m in messages):
        return {"label": "Answering…", "tone": "run"}
    if (sub.get("inference") or {}).get("error"): return {"label": "Identification failed", "tone": "bad"}
    if not sub.get("binding_id") and reading_held(sub, jobs):
        if (sub.get("reading_check") or {}).get("state") == "incomplete":
            return {"label": "Reading incomplete", "tone": "warn"}
        return {"label": "Reading differs from your workbook", "tone": "bad"}
    analyses = [j for j in jobs if j.get("mode") in REPORT_MODES]
    # A validation of an earlier identification says nothing about the current one.
    if analyses and (sub.get("inspected_at") or "") > (analyses[-1].get("created_at") or ""):
        analyses = []
    if analyses:
        last = analyses[-1]
        if last["state"] != "completed": return {"label": "Validation run " + last["state"].replace("_", " "), "tone": "bad"}
        if last.get("assessment_state") == "withheld": return {"label": "Not assessed", "tone": "bad"}
        if last.get("assessment_state") == "held": return {"label": "Report held", "tone": "warn"}
        return {"completed": {"label": "Validated", "tone": "ok"},
                "failed": {"label": "Validation found failures", "tone": "bad"},
                "partial": {"label": "Validated in part", "tone": "warn"},
                "uncalculated": {"label": "Validated · scenarios not calculated", "tone": "warn"}}.get(last.get("validation_state"),
                                                                            {"label": "Validation finished", "tone": "ok"})
    basis = sub.get("identity_basis")
    if basis == "presumed": return {"label": "Needs your confirmation", "tone": "warn"}
    if basis == "none" and sub.get("evidence_hint"): return {"label": "Looks like system-test evidence", "tone": "warn"}
    if basis == "none":
        return {"label": "No registered pricer" if sub.get("inferred_model_name") else "Model not identified", "tone": "warn"}
    return {"label": "Ready to validate", "tone": "ok"}


def threads(store):
    """Every run, newest activity first, each with the one status line it needs."""
    messages, jobs = {}, {}
    for m in store.list(MESSAGE_KIND): messages.setdefault(m.get("submission_id"), []).append(m)
    for j in store.list("job"):
        if j.get("submission_id") and j.get("mode") in RUN_MODES:
            jobs.setdefault(j["submission_id"], []).append(_assessed(store, j))
    out = []
    for sub in store.list("submission"):
        own_jobs = sorted(jobs.get(sub["id"], []), key=lambda j: j.get("created_at") or "")
        own_messages = messages.get(sub["id"], [])
        stamps = [sub.get("created_at") or ""] + [j.get("created_at") or "" for j in own_jobs] + \
                 [m.get("created_at") or "" for m in own_messages]
        out.append({"id": sub["id"], "name": sub.get("original_name"), "created_at": sub.get("created_at"),
                    "updated_at": max(stamps), "model": sub.get("inferred_model_name"), "basis": sub.get("identity_basis"),
                    "status": status(sub, own_jobs, own_messages)})
    return sorted(out, key=lambda t: t["updated_at"], reverse=True)
