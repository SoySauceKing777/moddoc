"""Everything recorded about one run, as a file you can keep or send.

A run's conversation (workflow_threads) is written for reading in the page:
cell lists are capped, long reasons are folded, text is typeset. A log is for
the record and for diagnosis, so it leaves nothing out: every identification
with the agent's own words, every correction and question with who made it,
each job's timestamped events and errors, every test with its outcome, the
agent calls this workbook cost and what went wrong in them, and the tail of
each worker's stderr.

    collect(store, submission_id)   -> dict, JSON-safe
    markdown(log)                   -> str
    python run_logs.py <submission id or unique prefix> [--json] [--out PATH]

Nothing here writes to the store or calls an agent.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

import workflow_threads as wt
from workbench_store import MissingRecord, Store, now

ROOT = Path(__file__).parent
DEFAULT_ARTIFACTS = ROOT / "output" / "workbench"
STDERR_TAIL = 4000
_TAG = re.compile(r"<[^>]+>")


def _plain(markup):
    """Text from rendered HTML, for snapshots recorded before raw text was kept."""
    if not markup: return ""
    return html.unescape(_TAG.sub("", str(markup))).strip()


def _short(value, limit=160):
    if value is None: return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + "…"


def _stderr_tail(artifacts, job):
    folder = Path(job.get("artifact_dir") or artifacts) / "jobs"
    path = folder / f"{job['id']}.stderr.log"
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return {"path": str(path), "tail": text[-STDERR_TAIL:], "truncated": len(text) > STDERR_TAIL} if text else None


def _job_detail(store, job, artifacts):
    detail = {k: job.get(k) for k in ("id", "mode", "state", "created_at", "reviewed_by", "requested_by", "feedback",
                                      "deadline_seconds", "worker_pid", "error", "fault", "report_id", "run_id",
                                      "pdf_path", "pdf_error", "validation_state", "candidate_id", "candidate_state")
              if job.get(k) is not None}
    detail["events"] = [{"at": e.get("at"), "message": e.get("message")} for e in job.get("events") or []]
    for key in ("case_ids", "read", "failed", "cost_usd", "summary"):
        if job.get(key) is not None: detail[key] = job[key]
    if job.get("report_id"):
        try:
            report = store.get("report", job["report_id"])
            if report.get("template") == "system_test_evidence":
                detail["evidence_results"] = report.get("results")
                raise LookupError
            summary = wt.report_summary(report)
            tests = ((report.get("run") or {}).get("validation") or {}).get("tests") or []
            summary["tests"] = [{"id": t.get("id"), "category": t.get("category"), "status": t.get("status"),
                                 "expected": _short(t.get("expected")), "actual": _short(t.get("actual")),
                                 "reason": wt.test_reason(t)} for t in tests]
            detail["result"] = summary
        except MissingRecord:
            detail["result"] = None
        except LookupError:
            pass
    if job.get("candidate_id"):
        try:
            candidate = store.get("recipe_candidate", job["candidate_id"])
            detail["candidate"] = {k: candidate.get(k) for k in ("id", "state", "adapter", "model_name",
                                                                 "unsupported_features", "rejections", "dry_run")}
        except MissingRecord:
            detail["candidate"] = None
    tail = _stderr_tail(artifacts, job)
    if tail: detail["worker_stderr"] = tail
    return detail


def _entry(store, item, jobs, artifacts):
    """One timeline item, with rendered HTML replaced by the raw words."""
    entry = {k: v for k, v in item.items() if not k.endswith("_html") and k != "message_id"}
    kind = item["kind"]
    if kind == "identification" and item.get("state") == "decided":
        entry["explanation"] = item.get("explanation") or _plain(item.get("explanation_html"))
        if "missing_information" not in item:
            entry["missing_information"] = [_plain(m) for m in item.get("missing_html") or []]
        entry["evidence"] = [{**{k: v for k, v in e.items() if k != "observation_html"},
                              "observation": e.get("observation") or _plain(e.get("observation_html"))}
                             for e in item.get("evidence") or []]
    elif kind == "answer":
        entry["text"] = item.get("text") or _plain(item.get("text_html"))
    elif kind in ("analysis", "pricer_search", "evidence_extraction", "evidence_run"):
        job = jobs.get(item["job_id"])
        entry = {"kind": kind, "at": item.get("at"), **(_job_detail(store, job, artifacts) if job else {"id": item["job_id"]})}
    return entry


def collect(store, submission_id, *, artifacts=None):
    """The whole record of one run, oldest first."""
    artifacts = Path(artifacts or DEFAULT_ARTIFACTS)
    sub = store.get("submission", submission_id)
    thread = wt.thread(store, submission_id)
    jobs = {j["id"]: j for j in store.list("job") if j.get("submission_id") == submission_id}
    # The page caps each cause at eight cells; the log lists every one.
    inspection = wt.inspection_item(sub, limit=None)
    timeline = []
    for item in thread["items"]:
        entry = _entry(store, item, jobs, artifacts)
        if item["kind"] == "inspection": entry = {**entry, **inspection}
        timeline.append(entry)
    sha = sub.get("workbook_sha256") or ""
    agent_runs = sorted((r for r in store.list("agent_run")
                         if sha and str(r.get("subject") or "").startswith(f"workbook {sha[:12]}")),
                        key=lambda r: r.get("at") or "")
    decision = (sub.get("inference") or {}).get("decision") or {}
    return {
        "log_version": "run-log.v1", "extracted_at": now(),
        "run": {"submission_id": sub["id"], "file": sub.get("original_name"), "workbook_sha256": sha,
                "uploaded_at": sub.get("created_at"), "last_identified_at": sub.get("inspected_at"),
                "status": thread["status"], "state": sub.get("state"), "identity_basis": sub.get("identity_basis"),
                "model": sub.get("inferred_model_name"), "adapter": decision.get("adapter"),
                "latest_report_id": sub.get("latest_report_id"), "bound": bool(sub.get("binding_id")),
                "pricing_readiness": sub.get("pricing_readiness"),
                "reviewer_guidance": sub.get("reviewer_guidance") or [],
                "macro_project": inspection.get("macro_project"),
                "spend_usd": round(sum(float(r.get("cost_usd") or 0) for r in agent_runs)
                                   + sum(float(e.get("cost_usd") or 0) for e in timeline if e["kind"] == "answer"), 4)},
        "timeline": timeline,
        "agent_runs": [{k: r.get(k) for k in ("at", "agent", "outcome", "subject", "attempts", "cost_usd",
                                              "lessons_version", "faults", "ref")} for r in agent_runs],
        "next_actions": [a.get("label") for a in thread["actions"]],
        # A step the page says is not offered, and why: the record carries the
        # reason too, not just the steps that were available.
        "not_offered": [": ".join(filter(None, [n.get("label"), n.get("why")])) for n in thread.get("notes") or []],
    }


# ---------------------------------------------------------------------------
# Markdown.
# ---------------------------------------------------------------------------

def _when(iso):
    return (str(iso)[:19].replace("T", " ") + " UTC") if iso else "time not recorded"


def _cell(value):
    return str("" if value is None else value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _table(heads, rows):
    if not rows: return []
    return (["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)]
            + ["| " + " | ".join(_cell(v) for v in row) + " |" for row in rows] + [""])


def _quote(text):
    return [("> " + line) if line else ">" for line in str(text).splitlines()] + [""]


def _usd(value):
    return f"${float(value):.3f}" if isinstance(value, (int, float)) else "not recorded"


def _inspection(e):
    sheets = e.get("sheets") or []
    out = [f"- Sheets ({len(sheets)}): {', '.join(sheets) or 'none'}",
           f"- Formulas: {e.get('formulas')} · named ranges: {e.get('named_ranges')} · evidence cells: {e.get('cells')}"
           + (" (truncated: the identification saw part of the workbook)" if e.get("truncated") else "")]
    if e.get("macro_project"):
        m = e["macro_project"]
        out.append(f"- VBA project: `{m.get('part')}`, {m.get('bytes'):,} bytes (recorded, never run)")
    custom = e.get("custom_xml")
    if custom:
        out.append("- Custom XML (recorded, never blocks): " + (", ".join(custom["kinds"]) or "no recognised parts")
                   + (f"; not recognised: {', '.join(custom['unrecognised'])}" if custom.get("unrecognised") else "")
                   + ("; an XML map binds cells to a schema" if custom.get("xml_maps") else ""))
    if e.get("outdated"):
        out.append("- Inspected under older rules; re-checking would apply the current ones")
    if e.get("case_table"):
        out.append(f"- Case table: {e['case_table']['rows']} rows on {e['case_table']['sheet']}")
    if e.get("blockers"):
        out.append("- What stops Excel recalculating it:")
        for b in e["blockers"]:
            out.append(f"  - **{b['title']}**" + (f" — {b['meaning']}" if b.get("meaning") else ""))
            if b.get("count", 1) > 1 and b.get("cells"):
                out.append(f"    - Cells: {', '.join(b['cells'])}")
    else:
        out.append("- Nothing in the package stops Excel recalculating it.")
    if e.get("set_aside"):
        out.append("- Set aside (no mapped output reads them; not validated):")
        for b in e["set_aside"]:
            out.append(f"  - **{b['title']}**")
            if b.get("cells"): out.append(f"    - Cells: {', '.join(b['cells'])}")
    return out + [""]


def _identification(e):
    if e.get("state") == "pending":
        return ["Identification in progress when this log was extracted.", ""]
    out = []
    if e.get("guidance"): out.append(f"- Guided by: “{e['guidance'][0]}”")
    if e.get("requested_by"): out.append(f"- Asked again by: {e['requested_by']}")
    if e.get("budget_usd"): out.append(f"- Budget for this identification: {_usd(e['budget_usd'])}")
    if e.get("state") == "failed":
        problem = e.get("problem") or {}
        out += [f"- **{problem.get('title', 'Identification failed')}**", f"- Meaning: {problem.get('meaning', '')}",
                f"- What the agent reported: `{e.get('error')}`", ""]
        return out
    out += [f"- Model: **{e.get('model_name')}**",
            f"- Status: {e.get('status')} · basis: {e.get('basis')} · adapter: "
            + (f"{e.get('adapter')} ({e.get('adapter_label')})" if e.get("adapter") else "none"),
            f"- Agent: {e.get('model') or 'model not recorded'} · cost: "
            + ("saved decision, no new spend" if e.get("cached") else _usd(e.get("cost_usd")))]
    if e.get("superseded"): out.append("- Replaced by a later identification")
    out += ["", "Explanation:", ""] + _quote(e.get("explanation") or "(none recorded)")
    out += _table(["Cell", "In the workbook", "Agent's reading"],
                  [[ev.get("cell"), ev.get("content"), ev.get("observation")] for ev in e.get("evidence") or []])
    out += _table(["Parameter", "Cell", "Value"],
                  [[m.get("parameter"), m.get("cell"), m.get("value")] for m in e.get("inputs") or []])
    if e.get("outputs"):
        out += ["Outputs: " + ", ".join(f"{o['measure']} at {o['cell']}" for o in e["outputs"]), ""]
    if e.get("unvalidated"):
        out += ["Mapped but not validated:"] + [f"- {u['measure']} at {u['cell']}: {u['reason']}" for u in e["unvalidated"]] + [""]
    if e.get("as_built"):
        words = {"inferred": "read from the workbook", "derived": "worked out from mapped cells", "assumed": "neutral default"}
        out += ["Read as the workbook is built (not held in a stored cell; none of these blocks the run):", ""]
        out += _table(["Input", "Value", "Basis", "Why"],
                      [[a.get("path"), a.get("value"), words.get(a.get("status"), a.get("status")), a.get("reason")]
                       for a in e["as_built"]])
    if e.get("rejected_mappings"):
        out += ["Proposed by the agent and not used:"] + [f"- {r}" for r in e["rejected_mappings"]] + [""]
    if e.get("missing_information"):
        out += ["Still missing:"] + [f"- {m}" for m in e["missing_information"]] + [""]
    if e.get("blockers"):
        out += ["Before it can be priced:"] + [f"- {b}" for b in e["blockers"]] + [""]
    return out


def _job(e):
    out = [f"- Job `{e.get('id')}` · state: **{e.get('state')}**"
           + (f" · under the name of {e['reviewed_by']}" if e.get("reviewed_by") else "")
           + (f" · requested by {e['requested_by']}" if e.get("requested_by") else "")]
    if e.get("feedback"): out.append(f"- Feedback to the agent: {e['feedback']}")
    if e.get("error"): out.append(f"- Error: `{e['error']}`" + (f" ({e['fault']})" if e.get("fault") else ""))
    if e.get("events"):
        out += ["- Events:"] + [f"  - {_when(ev.get('at'))} — {ev.get('message')}" for ev in e["events"]]
    result = e.get("result")
    if result:
        counts = ", ".join(f"{n} {s}" for s, n in (result.get("counts") or {}).items())
        out += [f"- Report `{result.get('report_id')}`: {result.get('state')} ({counts})"]
        if isinstance(result.get("value"), (int, float)):
            out.append(f"- Framework value: {result['value']!r} {result.get('currency') or ''} "
                       f"({result.get('quotation_basis')}, {result.get('sign_convention')})")
        live = result.get("live_market")
        if live:
            workbook = live.get("workbook") or {}
            out.append(f"- Live market ({live.get('market_date')}, series {live.get('series')}): {live.get('state')}"
                       + (f"; QuantLib {live['framework']!r}" if isinstance(live.get("framework"), (int, float)) else "")
                       + (f"; workbook {workbook.get('value')!r} ({workbook.get('status')})" if workbook else "")
                       + (f"; snapshot `{live['snapshot_sha256']}`" if live.get("snapshot_sha256") else "")
                       + (f"; {live['reason']}" if live.get("reason") else ""))
        if result.get("gaps"): out += ["- Documentation gaps:"] + [f"  - {g}" for g in result["gaps"]]
        doc = result.get("documentation")
        if doc:
            c = doc.get("counts") or {}
            if doc.get("state") == "tailored":
                out.append(f"- Documentation written for this workbook: {c.get('kept', 0)} template statements kept, "
                           f"{c.get('adapted', 0)} rewritten, {c.get('dropped', 0)} removed, {c.get('added', 0)} added, "
                           f"{c.get('refused', 0)} rewrite(s) refused; review found {c.get('contradictions_found', 0)} "
                           f"contradiction(s), {c.get('contradictions_open', 0)} open"
                           + (f" · ${doc['cost_usd']:.2f}" if isinstance(doc.get("cost_usd"), (int, float)) else "")
                           + (" · cached" if doc.get("cached") else ""))
            else:
                out.append(f"- Documentation left as the family template ({doc.get('state')}): {doc.get('reason')}")
            if doc.get("review_error"): out.append(f"  - The review did not complete: {doc['review_error']}")
            for item in doc.get("open") or []:
                out.append(f"  - Open contradiction in `{item.get('statement')}`: {item.get('explanation')} ({item.get('outcome')})")
            if doc.get("card_feedback"):
                out.append("  - For the knowledge card's reviewer:")
                out += [f"    - `{f.get('id')}` — {f.get('problem')} Suggested: {f.get('suggestion')}" for f in doc["card_feedback"]]
        out += [""] + _table(["Test", "Category", "Status", "Expected", "Actual", "Reason"],
                             [[t["id"], t["category"], t["status"], t["expected"], t["actual"], t["reason"]]
                              for t in result.get("tests") or []])
    if e.get("pdf_path"): out.append(f"- PDF: `{e['pdf_path']}`")
    if e.get("pdf_error"): out.append(f"- PDF export failed: `{e['pdf_error']}`")
    candidate = e.get("candidate")
    if candidate:
        out.append(f"- Candidate `{candidate.get('id')}`: {candidate.get('state')} · adapter {candidate.get('adapter')}")
        dry = candidate.get("dry_run") or {}
        if dry: out.append(f"- Dry run: {dry.get('error') or dry.get('value')}")
        for feature in candidate.get("unsupported_features") or []: out.append(f"- Not expressible: {feature}")
        for r in candidate.get("rejections") or []:
            out.append(f"- Rejected attempt {r.get('attempt')} ({r.get('stage')}): {r.get('reason')}")
    stderr = e.get("worker_stderr")
    if stderr:
        out += ["", f"Worker stderr (`{stderr['path']}`{', last ' + str(STDERR_TAIL) + ' characters' if stderr['truncated'] else ''}):",
                "", "```", stderr["tail"], "```"]
    return out + [""]


def _evidence(e):
    out = [f"- {len(e['cases'])} test case(s); {e.get('images')} screenshot(s); products: "
           + ", ".join(f"{n} {p}" for p, n in (e.get("products") or {}).items())]
    if e.get("market_data"):
        md = e["market_data"]
        out.append(f"- Market data from {md.get('uploaded_by')} at {_when(md.get('uploaded_at'))}"
                   + (f"; issues: {'; '.join(md.get('issues') or [])}" if md.get("issues") else ""))
    out.append("")
    for c in e["cases"]:
        out += [f"#### {c['case_id']}: {c['title']}", "",
                f"- Product: {c['product_label']} · contract {c.get('contract') or 'not recorded'}"
                f" ({c.get('contract_cell') or '-'})",
                f"- Screenshots: {', '.join(c['images']) or 'none'}",
                f"- Reading: {c['reading']['state']}" + (f" ({c['reading']['error']})" if c["reading"].get("error") else "")
                + (f" · confirmed by {c['confirmed']['by']} at {_when(c['confirmed']['at'])}" if c.get("confirmed") else "")]
        for flag in c.get("flags") or []:
            out.append(f"- Note ({c['sheet']}!{flag['cell']}): {flag['meaning']}")
        planned, booked = c.get("planned") or {}, c.get("booked") or {}
        fields = [f for f in dict.fromkeys([*planned, *booked])]
        out += [""] + _table(["Field", "Instructions", "Murex booked"],
                             [[f, f"{planned[f]['value']} ({c['sheet']}!{planned[f]['cell']})" if f in planned else "-",
                               f"{booked[f]['value']} ({booked[f].get('image')})" if f in booked else "-"] for f in fields])
        if c.get("figures"):
            out += _table(["Murex figure", "Value", "Currency", "Tab", "Screenshot"],
                          [[f["measure"], f.get("shown") or f["value"], f.get("currency"), f.get("tab"), f.get("image")]
                           for f in c["figures"]])
        for finding in c.get("booking_findings") or []:
            out.append(f"- Booking mismatch ({c.get('findings_basis')}): {finding['message']}")
        pricing = c.get("pricing") or {}
        out.append(f"- Pricing: {pricing.get('blocked') or 'ready (' + str(pricing.get('adapter')) + ')'}"
                   + (f" - {pricing['why']}" if pricing.get("why") else ""))
        for issue in (c.get("issues") or []) + (c["reading"].get("issues") or []):
            out.append(f"- Issue: {issue}")
        out.append("")
    return out


def _evidence_results(results):
    out = []
    for c in (results or {}).get("cases") or []:
        framework = c.get("framework") or {}
        value = (f"{framework['value']!r} (undiscounted {framework.get('undiscounted')!r})" if framework.get("state") == "priced"
                 else framework.get("reason") or framework.get("error") or framework.get("state"))
        out.append(f"- {c['case_id']} ({c['status']}): framework {value}")
        for comp in c.get("comparisons") or []:
            out.append(f"  - {comp['label']}: {comp.get('actual_value')!r} vs {comp.get('reference_value')!r}"
                       f" (difference {comp.get('signed_difference')!r}, {(comp.get('materiality') or {}).get('band') or comp.get('reason')})")
    return out


TITLES = {"upload": "Upload", "inspection": "Inspection", "identification": "Identification",
          "correction": "Correction", "confirmation": "Confirmation", "question": "Question", "answer": "Answer",
          "analysis": "Validation and documentation", "pricer_search": "Pricer search", "note": "Note",
          "evidence": "Test cases", "evidence_extraction": "Screenshot reading", "evidence_run": "Comparison with Murex",
          "case_confirmation": "Case confirmed", "market_data": "Market data", "recipe_proposal": "QuantLib recipes proposed",
          "live_market": "The live market series", "market_feed": "Market data from the live feed"}


def markdown(log):
    run = log["run"]
    status = run.get("status") or {}
    lines = [f"# Run log — {run.get('file')}", "",
             *_table(["", ""], [["Submission", f"`{run['submission_id']}`"],
                                ["Workbook sha256", f"`{run.get('workbook_sha256')}`"],
                                ["Uploaded", _when(run.get("uploaded_at"))],
                                ["Status", status.get("label")],
                                ["Identity", f"{run.get('model') or 'none'} ({run.get('identity_basis')}"
                                             + (f", {run['adapter']})" if run.get("adapter") else ")")],
                                ["Latest report", f"`{run['latest_report_id']}`" if run.get("latest_report_id") else "none"],
                                ["Recorded agent spend", _usd(run.get("spend_usd"))],
                                ["Next steps offered", "; ".join(log.get("next_actions") or []) or "none"],
                                *([["Not offered", "; ".join(log["not_offered"])]] if log.get("not_offered") else []),
                                ["Log extracted", _when(log.get("extracted_at"))]]),
             "## Timeline", ""]
    for e in log["timeline"]:
        kind = e["kind"]
        who = f" — {e['author']}" if e.get("author") else ""
        lines += [f"### {_when(e.get('at'))} · {TITLES.get(kind, kind)}{who}", ""]
        if kind == "upload":
            size = f"{e['bytes']:,} bytes" if isinstance(e.get("bytes"), int) else "size not recorded"
            lines += [f"- File: {e.get('file')} · {size} · sha {e.get('sha256')}", ""]
            if e.get("note"): lines += ["Submitted with this note for the identification agent:", ""] + _quote(e["note"])
        elif kind == "inspection":
            lines += _inspection(e)
        elif kind == "identification":
            lines += _identification(e)
        elif kind in ("question", "confirmation", "note"):
            lines += _quote(e.get("text") or "")
        elif kind == "correction":
            lines += (_quote(e["text"]) if e.get("text") else ["Retry without guidance.", ""])
            if e.get("budget_usd"): lines += [f"- Budget: {_usd(e['budget_usd'])}", ""]
        elif kind == "answer":
            if e.get("state") == "failed": lines += [f"- Could not answer: `{e.get('error')}`", ""]
            elif e.get("state") == "pending": lines += ["Still being answered when this log was extracted.", ""]
            else:
                lines += _quote(e.get("text") or "")
                action = e.get("action")
                if action:
                    lines += [f"- Suggested step (not taken by the assistant): {action.get('label')}"
                              + (f" — guidance “{action['guidance']}”" if action.get("guidance") else "")
                              + (f" — budget {_usd(action['budget_usd'])}" if action.get("budget_usd") else ""), ""]
                lines += [f"- Cost: {_usd(e.get('cost_usd'))}", ""]
        elif kind in ("analysis", "pricer_search", "evidence_extraction", "evidence_run"):
            lines += _job(e)
            if e.get("evidence_results"): lines += _evidence_results(e["evidence_results"]) + [""]
        elif kind == "evidence":
            lines += _evidence(e)
        elif kind in ("case_confirmation", "market_data", "recipe_proposal", "live_market", "market_feed"):
            lines += _quote(e.get("text") or "")
            for change in e.get("corrections") or []: lines.append(f"- Corrected: {change}")
            for issue in e.get("issues") or []: lines.append(f"- Issue: {issue}")
            for case_id, missing in (e.get("missing") or {}).items(): lines.append(f"- {case_id} missing: {', '.join(missing)}")
            for cand in e.get("candidates") or []:
                lines.append(f"- {cand['adapter']}: {cand['state']}, dry run {(cand.get('dry_run') or {}).get('value')}")
            lines.append("")
    if log.get("agent_runs"):
        lines += ["## Agent calls recorded for this workbook", ""]
        lines += _table(["At", "Agent", "Outcome", "Attempts", "Cost", "Faults", "Subject"],
                        [[_when(r.get("at")), r.get("agent"), r.get("outcome"), r.get("attempts"), _usd(r.get("cost_usd")),
                          "; ".join(f"{f.get('kind')}: {_short(f.get('detail'))}" for f in r.get("faults") or []) or "none",
                          r.get("subject")] for r in log["agent_runs"]])
    return "\n".join(lines).rstrip() + "\n"


def to_json(log):
    return json.dumps(log, indent=2, ensure_ascii=False, default=str) + "\n"


def filename(log, fmt):
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(log["run"].get("file") or "run").stem).strip("_") or "run"
    return f"run-log_{stem[:60]}_{log['run']['submission_id'][:8]}.{'json' if fmt == 'json' else 'md'}"


def resolve(store, prefix):
    """A submission id, or a prefix of one that matches exactly one run."""
    try:
        return store.get("submission", prefix)["id"]
    except MissingRecord:
        matches = [s["id"] for s in store.list("submission") if s["id"].startswith(prefix)]
        if len(matches) == 1: return matches[0]
        raise MissingRecord(f"No run matches {prefix!r}" if not matches
                            else f"{len(matches)} runs start with {prefix!r}; give more of the id")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Extract the full log of one workbench run.")
    parser.add_argument("submission", help="submission id, or a unique prefix of one (as in #runs/<id>)")
    parser.add_argument("--json", action="store_true", help="write JSON instead of Markdown")
    parser.add_argument("--out", help="file to write; '-' prints it (default: a file in the current folder)")
    parser.add_argument("--database", help="workflow database (default: output/murex_validation.sqlite)")
    args = parser.parse_args(argv)
    store = Store(args.database) if args.database else Store()
    try:
        log = collect(store, resolve(store, args.submission))
    except MissingRecord as exc:
        parser.exit(1, f"{exc}\n")
    text = to_json(log) if args.json else markdown(log)
    if args.out == "-":
        sys.stdout.write(text)
        return
    target = Path(args.out or filename(log, "json" if args.json else "md"))
    target.write_text(text, encoding="utf-8")
    print(f"Wrote {target.resolve()}")


if __name__ == "__main__":
    main()
