"""Run a directory of test workbooks through the framework and score the results.

    python samples\\run_workbook_set.py outputs\\workbook-tests-20260925\\primary-objectives-4
    python samples\\run_workbook_set.py DIR --only s01 --only b03     # a subset
    python samples\\run_workbook_set.py DIR --no-analysis             # identification only

Runs in-process against the same store the workbench uses, so the workbench
server must NOT be running at the same time (its stale-code guard would also
refuse requests after this changes nothing, but two writers on one SQLite file
is not worth the risk). Each workbook is uploaded (the identification agent is
asked, or its cached decision reused), then the documentation-and-validation
job runs exactly as the "Generate documentation and validation PDF" button
runs it, under a named mapping reviewer so presumed identities also price.

`expected.json` in the directory says what a correct run looks like:

    {"workbooks": {"<file>": {"adapter": ..., "priced": true|false|null,
                              "clean": true|false|null, "value": <number>|null, "why": "..."}}}

- adapter  the registered adapter identification must choose (null: none)
- priced   the base valuation must succeed (false: must be blocked or fail; null: not judged)
- clean    no validation test may fail (false: at least one must; null: not judged)
- value    the framework's base value, to 1e-6 relative (null: not judged)
- assessment  what the framework must do with the run: "issued", "held" or
           "withheld" (assessment.py). Unstated, a workbook that must not price
           ("priced": false) must be withheld; nothing else is judged, since an
           issued report also needs the documentation agent.
- note     optional: the prompt submitted with the workbook, signed by --reviewer,
           as a person would type it in the workbench (not scored)

Results are printed as a table and written to results.json beside the workbooks.
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

TERMINAL = ("completed", "failed", "cancelled", "timed_out", "interrupted")


def relative_close(actual, expected, tolerance=1e-6):
    return abs(actual - expected) <= tolerance * max(1.0, abs(expected))


def run_one(workflow, path, *, reviewer, analysis=True, timeout=900, note=None):
    """Upload, identify, analyse; return everything the scoring needs."""
    started = time.monotonic()
    row = {"file": path.name, "error": None, "note": note}
    try:
        submission = workflow.upload(path.name, base64.b64encode(path.read_bytes()).decode(),
                                     note=note, submitted_by=reviewer if note else None)
    except Exception as exc:  # a refused workbook is a result, not a crash
        row.update(error=f"upload refused: {exc}", elapsed=round(time.monotonic() - started, 1))
        return row
    inference = submission.get("inference") or {}
    row.update(submission_id=submission["id"], state=submission.get("state"),
               identity_basis=submission.get("identity_basis"),
               adapter=(submission.get("adapter_candidates") or [None])[0],
               model_name=submission.get("inferred_model_name"),
               inference_error=inference.get("error"),
               cost_usd=inference.get("cost_usd"), cached=inference.get("cached", False),
               pricing_readiness=submission.get("pricing_readiness"),
               pricing_blockers=submission.get("pricing_blockers", []),
               unresolved=submission.get("unresolved", []),
               rejected_mappings=(submission.get("specification") or {}).get("rejected_mappings", []))
    if not analysis:
        row["elapsed"] = round(time.monotonic() - started, 1)
        return row
    try:
        job = workflow.analyse(submission["id"], reviewed_by=reviewer)
    except Exception as exc:
        row.update(error=f"analysis refused: {exc}", elapsed=round(time.monotonic() - started, 1))
        return row
    # No deadline of our own: the job carries one its monitor enforces, and a
    # wall clock here would also count the hours a sleeping machine does nothing.
    while True:
        job = workflow.store.get("job", job["id"])
        if job["state"] in TERMINAL: break
        time.sleep(2)
    row.update(job_state=job["state"], job_error=job.get("error"), report_id=job.get("report_id"),
               pdf=bool(job.get("pdf_path")), pdf_error=job.get("pdf_error"), assessment=job.get("assessment_state"))
    if job.get("report_id"):
        report = workflow.store.get("report", job["report_id"])
        validation = report["run"]["validation"]
        tests = {t["id"]: t for t in validation["tests"]}
        base = tests.get("base_valuation", {})
        row.update(validation_state=validation.get("state"), counts=validation.get("counts", {}),
                   base_status=base.get("status"), base_value=base.get("actual"), base_reason=base.get("reason"),
                   excel_status=tests.get("workbook_recalculation", {}).get("status"),
                   excel_reason=tests.get("workbook_recalculation", {}).get("reason"),
                   independent_status=tests.get("independent_repricing", {}).get("status"),
                   failed=[{"id": t["id"], "reason": t.get("reason") or str(t.get("actual"))}
                           for t in validation["tests"] if t["status"] == "failed"],
                   blocked=[{"id": t["id"], "reason": t.get("reason")}
                            for t in validation["tests"] if t["status"] == "blocked"][:6],
                   gaps=report["documentation"]["completeness"]["gaps"],
                   content_basis=report["documentation"].get("content_basis"),
                   assessment_reasons=[r["text"] for r in (report.get("assessment") or {}).get("reasons") or []],
                   register=[f"{g['area']}: {g['gap']}" for g in (report.get("assessment") or {}).get("gaps") or []])
    row["elapsed"] = round(time.monotonic() - started, 1)
    return row


def score(row, expected):
    """Which expectations the row meets; None where nothing was expected."""
    if not expected: return {}
    verdict = {}
    if "adapter" in expected:
        want = expected["adapter"]
        if isinstance(want, list): verdict["adapter"] = row.get("adapter") in want
        elif want == "any": verdict["adapter"] = row.get("adapter") is not None
        else: verdict["adapter"] = row.get("adapter") == want
    if expected.get("priced") is not None:
        verdict["priced"] = (row.get("base_status") == "passed") == bool(expected["priced"])
    if expected.get("clean") is not None:
        verdict["clean"] = (not row.get("failed")) == bool(expected["clean"]) if row.get("report_id") else False
    if expected.get("value") is not None:
        actual = row.get("base_value")
        verdict["value"] = isinstance(actual, (int, float)) and relative_close(actual, expected["value"])
    if expected.get("basis"):
        verdict["basis"] = row.get("identity_basis") == expected["basis"]
    want = expected.get("assessment") or ("withheld" if expected.get("priced") is False else None)
    if want:
        # A refused upload or analysis produced no report: that withholds too.
        got = row.get("assessment") or ("withheld" if row.get("error") else None)
        verdict["assessment"] = got == want
    return verdict


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--only", action="append", default=[], help="file-name prefix to include (repeatable)")
    parser.add_argument("--reviewer", default="Claude (test run for Tafara Kanyemba)")
    parser.add_argument("--no-analysis", action="store_true")
    parser.add_argument("--timeout", type=int, default=900, help="unused: each job's own deadline applies")
    args = parser.parse_args()

    from workflow_service import Workflow
    workflow = Workflow()
    workflow.recover_interrupted()
    expected_path = args.directory / "expected.json"
    expected = {}
    if expected_path.exists():
        loaded = json.loads(expected_path.read_text(encoding="utf-8"))
        # Sets 2 onward nest the workbooks under "workbooks"; the first set is flat.
        expected = loaded.get("workbooks") if isinstance(loaded.get("workbooks"), dict) else loaded
    files = sorted(p for p in args.directory.iterdir() if p.suffix.lower() in (".xlsx", ".xlsm")
                   and (not args.only or any(p.name.startswith(o) for o in args.only)))
    results, spend = [], 0.0
    for path in files:
        print(f"-- {path.name}", flush=True)
        row = run_one(workflow, path, reviewer=args.reviewer, analysis=not args.no_analysis, timeout=args.timeout,
                      note=(expected.get(path.name) or {}).get("note"))
        row["verdict"] = score(row, expected.get(path.name))
        row["ok"] = all(row["verdict"].values()) if row["verdict"] else None
        if not row.get("cached"): spend += row.get("cost_usd") or 0.0
        results.append(row)
        status = "OK " if row["ok"] else ("?? " if row["ok"] is None else "BAD")
        value = row.get("base_value")
        print(f"   {status} {str(row.get('adapter')):26s} {str(row.get('identity_basis')):11s} "
              f"base={row.get('base_status') or '-':8s} value={value if value is None else round(value, 6)!s:16s} "
              f"excel={row.get('excel_status') or '-':8s} failed={len(row.get('failed') or [])} "
              f"{row.get('assessment') or '-':8s} "
              f"${row.get('cost_usd') or 0:.2f}{' (cached)' if row.get('cached') else ''} {row.get('elapsed')}s", flush=True)
        for key, ok in row["verdict"].items():
            if not ok: print(f"      expected {key}: {expected[path.name].get(key)!r}", flush=True)
        if row.get("error"): print(f"      {row['error']}", flush=True)
        if row.get("job_error"): print(f"      job: {row['job_error'][:300]}", flush=True)
    out = args.directory / "results.json"
    out.write_text(json.dumps({"reviewer": args.reviewer, "spend_usd": round(spend, 2), "results": results},
                              indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    judged = [r for r in results if r["ok"] is not None]
    print(f"\n{sum(1 for r in judged if r['ok'])}/{len(judged)} met expectations; "
          f"{len(results) - len(judged)} unjudged; agent spend ${spend:.2f}; results in {out}")


if __name__ == "__main__":
    main()
