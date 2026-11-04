"""Errors as the reviewer reads them: what is wrong, why, and what to do.

A presence check says "Missing input: forward"; why the forward is missing
was recorded earlier, when the identification's mapping of it was refused
("FX option!E5 as forward: a formula with no saved value"). Here the two are
joined, and the recorded cause decides the words and the advice. A message
whose cause is not recorded keeps its own words: nothing here invents one.

Each problem is {kind, title, meaning, hint, raw}: `kind` is 'workbook' when
only a changed file can fix it, 'reading' when the identification can, and
the raw text is kept for the reviewer who wants the record itself.
"""
from __future__ import annotations

import re

# "{sheet}!{cell} as {parameter}: {reason}" - how workbook_inference records a refused mapping.
_REFUSED = re.compile(r"^(?P<cell>.+?!\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?) as (?P<param>[\w.\[\]]+): (?P<reason>.+)$", re.S)
_MISSING = re.compile(r"^Missing input: (?P<param>[\w.\[\]]+)$")
SAVE_IN_EXCEL = "Open the workbook in Excel, let it calculate, save it and upload that copy"


def rejections(texts):
    """The identification's refused mappings as {cell, param, reason, text}."""
    out = []
    for text in texts or []:
        match = _REFUSED.match(str(text))
        if match: out.append({**match.groupdict(), "text": str(text)})
    return out


def _words(param):
    return re.sub(r"[_.]", " ", param)


def input_problem(message, refused=(), saved_values=None, model=None, errors=None):
    """One blocker, explained by the refusal that caused it when one is recorded."""
    text = str(message)
    missing = _MISSING.match(text)
    if not missing:
        return {"kind": "reading", "title": text, "meaning": "", "hint": "", "raw": text}
    param = missing["param"]
    words = _words(param)
    title = f"The {words} has no value"
    mine = [r for r in refused if r["param"] == param]
    if not mine:
        return {"kind": "reading", "title": title, "raw": text,
                "meaning": f"No cell was mapped as the {words}" + (f", which the {model} model needs." if model else "."),
                "hint": f"Tell the identification which cell holds the {words}, or add it to the workbook."}
    cell, reason = mine[0]["cell"], mine[0]["reason"]
    if "no saved value" in reason:
        # Only a file with no saved results at all was never calculated; a
        # single blank result says nothing about the rest of the workbook.
        meaning = (f"{cell} holds the {words} as a formula, but this file has no calculated results: it was never "
                   f"calculated and saved in Excel, so the framework cannot read {cell}." if saved_values == "absent" else
                   f"{cell} holds the {words} as a formula, and the file holds no calculated result for it, so the "
                   f"framework cannot read it.")
        return {"kind": "workbook", "title": title, "raw": text, "cell": cell, "meaning": meaning,
                "hint": f"{SAVE_IN_EXCEL}. Or tell the identification another way to read the workbook from stored cells."}
    if "formula error" in reason:
        code = (errors or {}).get(cell)
        return {"kind": "workbook", "title": title, "raw": text, "cell": cell,
                "meaning": f"{cell}, mapped as the {words}, shows {code or 'an Excel error'} in the file, so it gives no value.",
                "hint": "Correct the formula in the workbook, save it and upload it again."}
    if reason.startswith(("conflicts with", "conflicting proposals")):
        cells = list(dict.fromkeys([r["cell"] for r in mine] + re.findall(r"conflicts with (.+?!\$?[A-Z]{1,3}\$?\d+)", reason)))
        return {"kind": "reading", "title": title, "raw": text,
                "meaning": f"More than one cell was proposed as the {words} ({', '.join(cells)}), with different values, "
                           "so none of them was used.",
                "hint": f"Say which cell holds the {words}, and the identification will read it again."}
    return {"kind": "reading", "title": title, "raw": text, "cell": cell,
            "meaning": f"{cell} was proposed as the {words} but not used: {reason}.",
            "hint": f"Tell the identification which cell holds the {words}."}


def problems(blockers, refused_texts=(), saved_values=None, model=None, errors=None):
    """Every blocker, explained, in the order recorded."""
    refused = rejections(refused_texts)
    return [input_problem(b, refused, saved_values, model, errors) for b in dict.fromkeys(blockers or [])]


def for_submission(sub, blockers=None):
    """A submission's blockers, explained from its own record."""
    from pricing_engine import ADAPTERS
    decision = (sub.get("inference") or {}).get("decision") or {}
    cells = list(sub.get("formulas") or []) + list((sub.get("workbook_evidence") or {}).get("cells") or [])
    errors = {f"{c.get('sheet')}!{c.get('cell')}": c["saved_error"] for c in cells if c.get("saved_error")}
    return problems(sub.get("pricing_blockers") if blockers is None else blockers, decision.get("rejected_mappings"),
                    sub.get("saved_values"), ADAPTERS.get(decision.get("adapter"), {}).get("label"), errors)


def job_problem(job):
    """Why a job ended without a result, or None when it did not."""
    state, error = job.get("state"), str(job.get("error") or "")
    what = "write-up" if job.get("mode") == "documentation" else "run"
    if state == "timed_out":
        minutes = round((job.get("deadline_seconds") or 900) / 60)
        return {"kind": "timeout", "title": f"Stopped after {minutes} minutes", "raw": error,
                "meaning": f"The {what} reached its {minutes}-minute limit and was stopped before it finished, so nothing "
                           "it found was kept.",
                "hint": "Run it again. If it stops again, the workbook may be too large to recalculate under every scenario in time."}
    if state == "interrupted":
        return {"kind": "interrupted", "title": "Stopped by a server restart", "raw": error,
                "meaning": f"The server restarted while the {what} was running, so it did not finish.", "hint": "Run it again."}
    if error.startswith("Worker exited without a terminal result"):
        return {"kind": "crash", "title": "The worker stopped before it finished", "raw": error,
                "meaning": f"The process running the {what} stopped without reporting a result, so nothing it found was "
                           "kept. Its last output is kept under Details.",
                "hint": "Run it again. If it stops the same way, the run log holds the full record."}
    if state in ("failed", "cancelled") and error:
        return {"kind": "error", "title": error.split(". ")[0][:200], "meaning": "", "hint": "", "raw": error}
    return None
