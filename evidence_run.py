"""One system-test evidence run: QuantLib beside Murex beside the tester.

For every test case the reviewer confirmed, this prices what QuantLib can
price (an approved recipe, complete market data), recalculates the tester's
own check in Excel, and compares each figure with the Murex figure it
corresponds to - the undiscounted framework value with Murex's accounting P&L
and its theoretical market value, the discounted value with economic P&L, the
difference with Murex's present-value effect. A product QuantLib cannot price
is recorded as such and never priced by other means. Every difference is sized
with the framework's materiality bands; none is called a pass or a fail
without a named tolerance policy.

Read by the evidence job (workflow_service) and rendered by evidence_report.
"""
from __future__ import annotations

from collections import Counter

import market_data
from evidence_intake import booking_findings
from workbench_store import now

VERSION = "system-test-evidence.v1"
COMMON = {"unit": "currency", "quotation_basis": "npv", "sign_convention": "long"}
BAND_ORDER = ("negligible", "minor", "material", "severe")
# (actual, reference, what the pair compares). Murex's theoretical "Market
# value" on its P&L screen is the undiscounted figure: it equals accounting
# P&L, and economic P&L is it plus the present-value effect.
PAIRS = (
    ("framework_undiscounted", "murex_accounting_pnl", "Accounting P&L (undiscounted)"),
    ("framework_undiscounted", "murex_market_value", "Market value (Murex's theoretical market value, undiscounted)"),
    ("framework_npv", "murex_economic_pnl", "Economic P&L (discounted)"),
    ("framework_pv_effect", "murex_present_value_effect", "Present-value effect"),
    ("tester", "murex_market_value", "Tester's check against Murex market value"),
    ("tester", "murex_accounting_pnl", "Tester's check against Murex accounting P&L"),
    ("tester", "murex_settlement_amount", "Tester's check against Murex settlement amount"),
    ("framework_undiscounted", "tester", "Framework against the tester's check"),
)


def murex_measures(confirmed, currency):
    """Murex's confirmed figures as comparable measures, keyed by origin."""
    out = {}
    for figure in (confirmed or {}).get("figures") or []:
        origin = f"murex_{figure['measure']}" + ("_closing" if figure.get("tab") == "closing" else "")
        out[origin] = {**COMMON, "origin": origin, "value": figure["value"],
                       "currency": figure.get("currency") or currency, "image": figure.get("image"),
                       "label": figure.get("label"), "tab": figure.get("tab")}
    return out


def framework_measures(plan, priced, currency):
    """The QuantLib value, and the undiscounted figure and present-value effect it implies."""
    results = [priced[i] for i in plan["indices"]]
    errors = [r["error"] for r in results if "error" in r]
    if errors: return {}, {"state": "failed", "error": "; ".join(errors)}
    npv = sum(r["value"] for r in results)
    factor = plan.get("discount_factor")
    framework = {"state": "priced", "value": npv, "adapter": plan["adapter"],
                 "engine": results[0].get("engine"), "cross_check": [r.get("cross_check") for r in results],
                 "volatility_independence": [r.get("volatility_independence") for r in results],
                 "pricings": [{"constituent": req.get("constituent"), "adapter": req["adapter"], "value": r["value"],
                               "strike_share": req.get("strike_share"), "units_per_basket": req.get("units_per_basket")}
                              for req, r in zip(plan["requests"], results)]}
    measures = {"framework_npv": {**COMMON, "origin": "framework_npv", "value": npv, "currency": currency}}
    if factor:
        undiscounted = npv / factor
        framework["undiscounted"] = undiscounted
        framework["undiscounted_basis"] = f"QuantLib NPV / discount factor {factor!r} to the settlement date"
        measures["framework_undiscounted"] = {**COMMON, "origin": "framework_undiscounted", "value": undiscounted, "currency": currency}
        measures["framework_pv_effect"] = {**COMMON, "origin": "framework_pv_effect", "value": npv - undiscounted, "currency": currency}
    return measures, framework


def worst(comparisons):
    bands = [c.get("materiality", {}).get("band") for c in comparisons if c.get("materiality")]
    return max(bands, key=BAND_ORDER.index) if bands else None


def assemble(submission, priced, plans, tester_values, tester_error, compare):
    """The per-case results and summary; pure, given the pricing and Excel results."""
    cases_out = []
    confirmed_all = submission.get("confirmed_cases") or {}
    readings = submission.get("readings") or {}
    for case in (submission.get("evidence") or {}).get("cases") or []:
        cid = case["case_id"]
        confirmed = confirmed_all.get(cid)
        flags = {f["flag"] for f in case.get("flags") or []}
        entry = {"case_id": cid, "title": case["title"], "product": case["product"], "product_label": case["product_label"],
                 "contract": (case.get("contract") or {}).get("value"), "flags": case.get("flags") or [],
                 "issues": list(case.get("issues") or []), "planned": {k: v.get("value") for k, v in case["ticket"].items()},
                 "images": [i["image"] for i in case["images"]], "comparisons": [], "framework": None,
                 "murex": [], "tester": [], "booking_findings": [], "status": None}
        if not confirmed:
            entry["status"] = "not_confirmed"
            entry["framework"] = {"state": "not_run", "reason": "Murex's figures for this case have not been confirmed by a "
                                                               "reviewer" + ("" if readings.get(cid) else ", and the screenshots have not been read")}
            cases_out.append(entry)
            continue
        entry["confirmed_by"], entry["confirmed_at"] = confirmed.get("by"), confirmed.get("at")
        entry["booking_findings"] = booking_findings(case, confirmed.get("booked"))
        entry["booked"] = {k: v.get("value") for k, v in (confirmed.get("booked") or {}).items()}
        entry["price_basis"] = confirmed.get("price_basis")
        plan = plans.get(cid) or {}
        row = ((submission.get("market_data") or {}).get("cases") or {}).get(cid) or {}
        currency = row.get("currency") or next((f.get("currency") for f in confirmed.get("figures") or [] if f.get("currency")), None)
        measures = murex_measures(confirmed, currency)
        entry["murex"] = [{k: m[k] for k in ("origin", "value", "currency", "image", "label", "tab")} for m in measures.values()]
        # The workbook's own note ("no closing price saved"), not Murex's
        # Theoretical tab, which is where every P&L screen here was read.
        theoretical = "theoretical_price" in flags
        if "settlement_test" in flags:
            entry["framework"] = {"state": "not_applicable",
                                  "reason": "Booked backdated to settle on the valuation date: this tests a settlement amount, "
                                            "which has no QuantLib mark-to-market. Murex's settlement figures are compared with "
                                            "the tester's check where there is one."}
        elif plan.get("blocked") == market_data.NO_ADAPTER:
            entry["framework"] = {"state": "no_adapter", "reason": market_data.NO_ADAPTER, "why": plan.get("why")}
        elif plan.get("blocked"):
            entry["framework"] = {"state": "blocked", "reason": plan["blocked"], "missing": plan.get("missing") or []}
        else:
            framework_part, framework = framework_measures(plan, priced, currency)
            measures.update(framework_part)
            entry["framework"] = framework
        for check in case.get("tester_checks") or []:
            key = check["cell"]
            recalculated = (tester_values or {}).get(key)
            error = ((tester_values or {}).get("errors") or {}).get(key) or (tester_error if recalculated is None else None)
            entry["tester"].append({"cell": key, "formula": check["formula"], "label": check["label"],
                                    "cached_value": check.get("cached_value"), "recalculated": recalculated, "error": error,
                                    "context": check.get("context")})
            value = recalculated if recalculated is not None else None
            if value is not None and "tester" not in measures:
                measures["tester"] = {**COMMON, "origin": "tester", "value": value, "currency": currency, "cell": key}
        for actual, reference, label in PAIRS:
            for suffix in ("", "_closing"):
                ref = reference + suffix if reference.startswith("murex_") else reference
                if actual in measures and ref in measures:
                    result = compare(measures[actual], measures[ref])
                    name = label + (" (closing tab)" if suffix else "")
                    if theoretical and ref.startswith("murex_"):
                        name += " - Murex theoretical price (no closing price)"
                    entry["comparisons"].append({**result, "label": name, "actual_value": measures[actual]["value"],
                                                 "reference_value": measures[ref]["value"],
                                                 "reference_image": measures[ref].get("image")})
        framework_state = entry["framework"]["state"]
        entry["status"] = ("compared" if entry["comparisons"] else
                           {"no_adapter": "no_adapter", "blocked": "blocked", "failed": "failed",
                            "not_applicable": "settlement"}.get(framework_state, "no_comparison"))
        entry["worst_band"] = worst(entry["comparisons"])
        cases_out.append(entry)
    statuses = Counter(c["status"] for c in cases_out)
    return {"version": VERSION, "cases": cases_out,
            "summary": {"cases": len(cases_out), "statuses": dict(statuses),
                        "priced": sum(1 for c in cases_out if (c["framework"] or {}).get("state") == "priced"),
                        "no_adapter": statuses.get("no_adapter", 0),
                        "booking_mismatches": sum(len(c["booking_findings"]) for c in cases_out),
                        "comparisons": sum(len(c["comparisons"]) for c in cases_out),
                        "worst_band": worst([x for c in cases_out for x in c["comparisons"]]),
                        "tester_error": tester_error}}


def plan_pricing(submission, registered):
    """Every pricing request, flattened, and each case's share of them.

    `registered` is the set of adapters the pricing registry has: a recipe a
    reviewer has not approved blocks its cases by name rather than pricing.
    """
    requests, plans = [], {}
    confirmed = submission.get("confirmed_cases") or {}
    for case in (submission.get("evidence") or {}).get("cases") or []:
        if case["case_id"] not in confirmed: continue
        plan = market_data.case_requests(case, submission.get("market_data"))
        if plan["requests"]:
            unapproved = sorted({r["adapter"] for r in plan["requests"] if r["adapter"] not in registered})
            if unapproved:
                plan = {**plan, "requests": [], "blocked":
                        f"The QuantLib recipe {', '.join(unapproved)} is not approved: propose the forward recipes from "
                        "this run, approve them under Pricers, and restart the workbench"}
        plan["indices"] = list(range(len(requests), len(requests) + len(plan["requests"])))
        requests += [{"adapter": r["adapter"], "inputs": r["inputs"]} for r in plan["requests"]]
        plans[case["case_id"]] = plan
    return requests, plans


def report_record(submission, results, *, run_by):
    keep = ("id", "original_name", "workbook_sha256", "created_at", "submission_type", "evidence", "market_data")
    market = submission.get("market_data") or {}
    record_market = {k: market.get(k) for k in ("uploaded_by", "uploaded_at", "sha256", "issues", "cases")}
    if market.get("feed_snapshots"):
        # The uploaded file's source cells cite live-feed snapshots: the report
        # carries the sha of each, resolved while the submission is at hand, so
        # the frozen record stands alone.
        held = {s.get("sha256"): s for s in submission.get("market_feed_snapshots") or []}
        record_market["feed_snapshots"] = list(market["feed_snapshots"])
        record_market["feed_sources"] = dict(market.get("feed_sources") or {})
        record_market["feed_snapshot_details"] = [
            {"sha256": sha, **{k: held.get(sha, {}).get(k) for k in ("taken_at", "valuation_date", "requested_by", "version")}}
            for sha in market["feed_snapshots"]]
    return {"template": "system_test_evidence", "results": results,
            "submission": {k: submission.get(k) for k in keep if k != "market_data"},
            "market_data": record_market,
            "run_by": run_by, "review_status": "Draft", "created_at": now()}
