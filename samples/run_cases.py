"""Drive a submission that carries its OWN inputs and declared outputs.

    python workbench_server.py                    # in another terminal
    python samples\\run_cases.py

`unlabelled_cases.xlsx` says nothing about which model it is. It states its
constants once as labels, then one row per test case: the inputs the developer
tested on and the output they claim for each. This script does what a reviewer
would: submit it, confirm the case table, and run every case.

The framework prices each case itself through the adapter it identified and
compares its own answer against the claimed one. Nothing is asserted to have
passed unless a named reviewer approved a tolerance; what is always reported is
how big each difference is.
"""

from __future__ import annotations

import argparse
import base64
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent

# How every figure in this submission is quoted. Unless the framework's answer
# and the claimed one agree on all four, the comparison is blocked, not fudged.
MEASURE = {"currency": "ZAR", "unit": "currency",
           "quotation_basis": "per_unit", "sign_convention": "long"}


def call(base, resource, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        base + resource, data=data,
        headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(request) as response:
            body = json.loads(response.read())
    except urllib.error.URLError as exc:
        raise SystemExit(f"Could not reach {base}{resource}: {exc}\n"
                         f"Is `python workbench_server.py` running?") from exc
    if not body.get("ok"):
        raise SystemExit(f"{resource} was refused: {body.get('error')}")
    return body["result"]


def main():
    parser = argparse.ArgumentParser(description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--workbook", type=Path, default=HERE / "unlabelled_cases.xlsx")
    parser.add_argument("--reviewer", default="A Reviewer")
    parser.add_argument("--tolerance", type=float, default=None,
                        help="relative tolerance to approve; omitted, every "
                             "difference stays unassessed and is reported by size")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}/api/workflow/"

    print(f"workbook          {args.workbook}")
    submission = call(base, "submission", {
        "name": args.workbook.name,
        "content": base64.b64encode(args.workbook.read_bytes()).decode()})
    table = submission.get("case_table")
    if not table:
        raise SystemExit("No case table found. " + "; ".join(
            submission.get("unresolved") or submission.get("ambiguous_structure") or ["unknown"]))
    print(f"1 identification  {submission['state']}: "
          f"{', '.join(submission['adapter_candidates']) or 'no adapter matched'}")
    print(f"   case table     {table['sheet']}!{table['header_row']} "
          f"-> {len(table['rows'])} cases, columns "
          f"{', '.join(sorted(table['columns']))}")
    for unmapped in submission.get("unmapped_columns") or []:
        print(f"   not an input   column {unmapped['column']} \"{unmapped['header']}\" "
              f"(recorded, not guessed at)")
    print(f"   constants      {', '.join(sorted(submission['suggested_inputs']))}")

    binding = call(base, "binding", {
        "submission_id": submission["id"], "adapter": "black_scholes_merton",
        "reviewed_by": args.reviewer,
        "case_axis": {"sheet": table["sheet"], "header_row": table["header_row"],
                      "first_row": table["first_row"], "last_row": table["last_row"],
                      "columns": table["columns"], "declared": table["declared_column"]},
        "declared_measure": MEASURE,
        "conventions": {k: v["value"] for k, v in submission["suggested_inputs"].items()},
        "input_cells": {}, "output_cells": {},
        **({"tolerance_policy": {"approved_by": args.reviewer, "absolute": 0.0,
                                 "relative": args.tolerance}} if args.tolerance else {})})
    print(f"2 binding         card revision {binding['card_revision']}, "
          f"{len(binding['case_benchmark_ids'])} cases registered")

    job = call(base, "job", {"submission_id": submission["id"], "cases": "workbook"})
    for _ in range(300):
        job = call(base, "job/" + job["id"])
        if job["state"] not in ("queued", "running"):
            break
        time.sleep(1)
    print(f"3 job             {job['state']}")
    for event in job.get("events", []):
        print("   -", event["message"])

    run = call(base, "pricing_run/" + job["run_id"])
    summary = run["case_summary"]
    print(f"4 cases           {summary['completed']}/{summary['total']} completed, "
          f"{summary['blocked']} blocked, {summary['partial']} partial")
    print(f"\n   {'case':<14}{'framework':>14}{'declared':>14}{'relative':>12}  materiality")
    for case in run["cases"]:
        framework = case["measures"].get("framework", {}).get("value")
        claimed = case["measures"].get("declared", {}).get("value")
        against = next((c for c in case["comparisons"]
                        if c["reference_origin"] == "declared"), None)
        if against is None:
            print(f"   {case['label']:<14}{'-':>14}{'-':>14}{'-':>12}  "
                  f"blocked: {'; '.join(case['blockers'])}")
            continue
        print(f"   {case['label']:<14}{framework:>14.6f}{claimed:>14.6f}"
              f"{against['relative_difference']:>12.2e}  "
              f"{against['materiality']['band']}  [{against['status']}]")

    print(f"\n5 report          {job['report_id']}")
    print(f"   preview        http://127.0.0.1:{args.port}/api/workflow/"
          f"report/{job['report_id']}/preview")
    print(f"   PDF            http://127.0.0.1:{args.port}/api/workflow/"
          f"report/{job['report_id']}/pdf")


if __name__ == "__main__":
    main()
