"""Drive one submission end to end against a running workbench.

    python workbench_server.py                    # in another terminal
    python samples\\run_submission.py

The workbook says nothing about which model it is. This script does what a
reviewer would do through the workflow API: submit it, confirm the cell
mapping, register the historical Murex figure it is being validated against,
run the job, and print the report it produced.

Point it at a different workbook and mapping with --workbook / --sheet if you
want to try your own; everything else about the run stays the same.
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

# The trade being validated. In a real run these come from the benchmark case
# the source PDF supplies; here they are stated explicitly so the comparison is
# reproducible. Every one of them is required - the framework substitutes none.
INPUTS = {
    "valuation_date": "2020-04-20", "currency": "ZAR",
    "expiry_date": "2021-04-20", "day_count": "Actual365Fixed",
    "spot": 100.0, "strike": 100.0, "volatility": 0.2,
    "risk_free_rate": 0.05, "dividend_yield": 0.0, "option_type": "call",
}

# How the same figure is quoted on both sides. Unless these agree the
# comparison is blocked rather than computed.
MEASURE = {"currency": "ZAR", "unit": "currency",
           "quotation_basis": "per_unit", "sign_convention": "long"}

MUREX_VALUE = 10.4500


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
    parser.add_argument("--workbook", type=Path, default=HERE / "unlabelled.xlsx")
    parser.add_argument("--sheet", default="Sheet1")
    parser.add_argument("--reviewer", default="A Reviewer")
    parser.add_argument("--tolerance", type=float, default=0.001,
                        help="relative tolerance a named reviewer approves; "
                             "without one every difference stays unassessed")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}/api/workflow/"
    sheet = args.sheet

    print(f"workbook          {args.workbook}")
    submission = call(base, "submission", {
        "name": args.workbook.name,
        "content": base64.b64encode(args.workbook.read_bytes()).decode()})
    print(f"1 identification  {submission['state']}: "
          f"{', '.join(submission['adapter_candidates']) or 'no adapter matched'}")
    if submission["state"] != "identified":
        print("   ambiguous inputs:", submission.get("ambiguous_inputs") or "none")
        print("   blocked:", submission.get("blocked") or "none")

    binding = call(base, "binding", {
        "submission_id": submission["id"],
        "adapter": "black_scholes_merton",
        "reviewed_by": args.reviewer,
        # Inputs the framework writes into the workbook before recalculating.
        "input_cells": {
            "spot": {"sheet": sheet, "cell": "B5", "scale": 1},
            "strike": {"sheet": sheet, "cell": "B6", "scale": 1},
            "volatility": {"sheet": sheet, "cell": "B7", "scale": 1},
            "risk_free_rate": {"sheet": sheet, "cell": "B8", "scale": 1},
            "dividend_yield": {"sheet": sheet, "cell": "B9", "scale": 1}},
        # The base valuation must be mapped as `value`, and must be a formula.
        "output_cells": {"value": {"sheet": sheet, "cell": "D3", "scale": 1}},
        # Inputs the workbook fixes itself. Anything neither mapped nor fixed
        # here blocks the run: QuantLib and Excel have to see the same trade.
        "conventions": {k: v for k, v in INPUTS.items()
                        if k not in ("spot", "strike", "volatility",
                                     "risk_free_rate", "dividend_yield")},
        "output_measure": MEASURE})
    print(f"2 binding         card revision {binding['card_revision']} frozen as "
          f"{binding['card_snapshot_id'][:12]}")

    benchmark = call(base, "benchmark", {
        "confirmed_by": args.reviewer,
        "evidence": {"document": "sample", "note": "figure supplied by this script"},
        "adapter": "black_scholes_merton", "model_key": "black_scholes",
        "trade_id": "SAMPLE-1", "inputs": INPUTS,
        "murex": {"origin": "murex", "value": MUREX_VALUE, **MEASURE},
        "tolerance_policy": {"approved_by": args.reviewer,
                             "absolute": 0.0, "relative": args.tolerance}})
    print(f"3 benchmark       {benchmark['status']}"
          + ("".join(f"\n   - {b}" for b in benchmark.get("blockers", []))))

    job = call(base, "job", {"submission_id": submission["id"],
                             "benchmark_id": benchmark["id"]})
    for _ in range(180):
        job = call(base, "job/" + job["id"])
        if job["state"] not in ("queued", "running"):
            break
        time.sleep(1)
    print(f"4 job             {job['state']}")
    for event in job.get("events", []):
        print("   -", event["message"])

    run = call(base, "pricing_run/" + job["run_id"])
    print(f"5 QuantLib        {run.get('framework', {}).get('value')}")
    print(f"   workbook       {(run.get('workbook') or {}).get('value')}")
    print(f"   Murex          {MUREX_VALUE}")
    for c in run["comparisons"]:
        print(f"   {c['actual_origin']:>9} vs {c['reference_origin']:<8} "
              f"{c['status']:<10} relative={c.get('relative_difference')}")
    for blocker in run.get("blockers", []):
        print("   blocked:", blocker)

    print(f"6 report          {job['report_id']}")
    print(f"   preview        http://127.0.0.1:{args.port}/api/workflow/"
          f"report/{job['report_id']}/preview")
    print(f"   PDF            http://127.0.0.1:{args.port}/api/workflow/"
          f"report/{job['report_id']}/pdf")
    print("   It is also listed under Reports in the workbench.")


if __name__ == "__main__":
    main()
