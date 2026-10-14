"""The reading check: a copy of the workbook, built by the framework from the
agent's reading, has to reproduce the workbook before the reading is used.

Offline, Excel is replaced by figures the test chooses: the copy gives what
QuantLib gives for the reading (a faithful copy), and the submitted workbook
gives whatever the case needs. The tests marked `excel` drive a real Excel on
a workbook generated here, with its curve held as NACA zero rates beside the
discount factors computed from them - the shape that once stopped a run.
"""
import base64
import copy
from datetime import date, timedelta
from pathlib import Path

import pytest
from openpyxl import Workbook

import audit_workbook
import reading_check
import workbook_execution
import workbook_inference as wi
from conftest import offline_inference
from model_validation import reading_rebuild_test
from test_as_built_workbooks import FIXTURE, decision
from workflow_service import Workflow


def flow_with(tmp_path, decide=None):
    """A workflow whose agent answers with `decide` and whose jobs are only recorded."""
    calls = []
    def inference(inspection, store):
        calls.append(inspection)
        made = (decide or decision)()
        return {"method": "test_double",
                "decision": wi.validate_decision(made, wi.make_request(inspection), inspection["formulas"])}
    flow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=inference)
    launched = []
    flow._launch_job = lambda job: launched.append(job) or job      # no worker subprocess
    flow.launched, flow.calls = launched, calls
    return flow


def fake_excel(monkeypatch, *, offset=0.0, perturbed_offset=0.0):
    """Excel as the case needs it. The copy calculates to QuantLib's figure for
    its reading; the submitted workbook to the latest copy's figure plus
    `offset`, and in proportion to the notional when one is doubled."""
    seen = {"copies": [], "workbook": []}
    def verify(built):
        seen["copies"].append(built)
        return {"state": "verified", "replica": built["framework"], "framework": built["framework"], "difference": 0.0}
    def execute(path, binding, inputs, timeout=120, **kwargs):
        seen["workbook"].append(inputs)
        base = seen["copies"][-1]["framework"]
        if not inputs: return {"value": base + offset}
        scale = inputs["legs"][0]["notional"] / 100_000_000
        return {"value": scale * (base + offset) + perturbed_offset}
    monkeypatch.setattr(audit_workbook, "verify", verify)
    monkeypatch.setattr(workbook_execution, "execute_workbook", execute)
    return seen


def upload(flow, **kwargs):
    return flow.upload("interest_rate_swap.xlsx", base64.b64encode(FIXTURE.read_bytes()).decode(), **kwargs)


def kinds(thread):
    return [i["kind"] for i in thread["items"]]


# ---------------------------------------------------------------------------
# A reading that reproduces the workbook goes on as before.
# ---------------------------------------------------------------------------

def test_a_reading_that_reproduces_the_workbook_is_confirmed_and_validated(tmp_path, monkeypatch):
    seen = fake_excel(monkeypatch)
    flow = flow_with(tmp_path)
    sub = upload(flow, auto_analyse=True)
    check = sub["reading_check"]
    assert check["state"] == "confirmed" and check["difference"] == 0
    assert check["perturbation"]["label"] == "Notional doubled" and check["perturbation"]["state"] == "matches"
    # The original was recalculated untouched, then with the notional doubled.
    assert seen["workbook"][0] == {} and seen["workbook"][1]["legs"][0]["notional"] == 200_000_000
    assert len(flow.launched) == 1 and flow.launched[0]["reviewed_by"] is None
    thread = flow.thread(sub["id"])
    item = next(i for i in thread["items"] if i["kind"] == "reading_check")
    assert item["state"] == "confirmed" and item["has_copy"] and not item.get("held")
    assert kinds(thread).index("identification") < kinds(thread).index("reading_check") < kinds(thread).index("analysis")
    test = reading_rebuild_test(sub)
    assert test["status"] == "passed" and "Notional doubled" in test["reason"]
    assert Path(flow.rebuild_path(sub["id"])).name == f"{sub['id']}-reading.xlsx"


def test_a_coincidence_on_one_number_does_not_confirm_a_reading(tmp_path, monkeypatch):
    """The base values agree; doubling the notional does not double the workbook."""
    fake_excel(monkeypatch, perturbed_offset=1234.5)
    flow = flow_with(tmp_path)
    sub = upload(flow, auto_analyse=True)
    check = sub["reading_check"]
    assert check["state"] == "differs" and check["perturbation"]["state"] == "differs"
    assert flow.launched == []
    assert "responds differently to that input" in reading_check.feedback(check)


# ---------------------------------------------------------------------------
# A reading that does not waits for the reviewer.
# ---------------------------------------------------------------------------

def test_a_reading_that_differs_waits_with_the_ways_out(tmp_path, monkeypatch):
    fake_excel(monkeypatch, offset=250.0)
    flow = flow_with(tmp_path)
    sub = upload(flow, auto_analyse=True)
    check = sub["reading_check"]
    assert check["state"] == "differs" and check["difference"] == pytest.approx(-250.0)
    assert flow.launched == [] and len(flow.calls) == 1          # nothing run, nothing asked again
    thread = flow.thread(sub["id"])
    assert thread["status"] == {"label": "Reading differs from your workbook", "tone": "bad"}
    actions = [a["action"] for a in thread["actions"]]
    assert actions[:2] == ["retry_reading", "validate_anyway"] and "analyse" not in actions
    assert all(a.get("needs_name") for a in thread["actions"] if a["action"] in ("retry_reading", "validate_anyway"))
    item = next(i for i in thread["items"] if i["kind"] == "reading_check")
    assert item["held"] and item["copy_value"] - item["workbook_value"] == pytest.approx(-250.0)


def test_validating_anyway_is_named_and_the_report_says_the_copy_differed(tmp_path, monkeypatch):
    fake_excel(monkeypatch, offset=250.0)
    flow = flow_with(tmp_path)
    sub = upload(flow)
    with pytest.raises(ValueError, match="named reviewer"):
        flow.validate_anyway(sub["id"], reviewer=" ")
    job = flow.validate_anyway(sub["id"], reviewer="A Reviewer")
    assert job["reviewed_by"] == "A Reviewer"
    thread = flow.thread(sub["id"])
    assert thread["status"]["label"] == "Validating…" and not any(i.get("held") for i in thread["items"])
    test = reading_rebuild_test(flow.store.get("submission", sub["id"]), "A Reviewer")
    assert test["status"] == "failed" and "A Reviewer" in test["reason"]
    with pytest.raises(ValueError, match="running"):
        flow.validate_anyway(sub["id"], reviewer="A Reviewer")


def test_a_retry_tells_the_agent_what_was_measured_and_is_never_automatic(tmp_path, monkeypatch):
    fake_excel(monkeypatch, offset=250.0)
    flow = flow_with(tmp_path)
    sub = upload(flow)
    assert len(flow.calls) == 1
    with pytest.raises(ValueError, match="named requester"):
        flow.retry_reading(sub["id"], requested_by="")
    flow.retry_reading(sub["id"], requested_by="A Reviewer")
    again = flow.wait_for_inference(sub["id"])
    assert len(flow.calls) == 2
    told = flow.calls[-1]["reviewer_guidance"][-1]
    assert told["source"] == "reading_check" and told["by"] == "A Reviewer"
    assert told["text"].startswith(wi.REBUILD_MARK) and "-250" in told["text"].replace(" ", "")
    assert "not a reviewer's statement" in wi.guidance_preface({"reviewer_guidance": [told["text"]]})
    assert wi.guidance_preface({"reviewer_guidance": ["It is on the Swap sheet"]}) == wi.GUIDANCE_PREFACE
    # The new reading is checked the same way, and still differs: nothing runs.
    assert again["reading_check"]["state"] == "differs" and flow.launched == []
    correction = next(i for i in flow.thread(sub["id"])["items"] if i["kind"] == "correction")
    assert correction["source"] == "reading_check"


# ---------------------------------------------------------------------------
# A curve read twice: the alternatives are rebuilt, and adopted by a click.
# ---------------------------------------------------------------------------

def curve_read_twice():
    made = decision()
    made["structured_mappings"].append({"path": "discount_curve.discount_factors", "sheet": "Curve", "range": "D7:D16"})
    return made


def test_a_curve_read_twice_is_held_with_each_reading_already_rebuilt(tmp_path, monkeypatch):
    fake_excel(monkeypatch)
    flow = flow_with(tmp_path, curve_read_twice)
    sub = upload(flow, auto_analyse=True)
    check = sub["reading_check"]
    assert check["state"] == "incomplete" and any("both discount factors and zero rates" in i for i in check["issues"])
    assert [a["id"] for a in check["alternatives"]] == ["zero-rates", "discount-factors"]
    assert all(a["state"] == "matches" for a in check["alternatives"])
    assert flow.launched == []
    thread = flow.thread(sub["id"])
    assert thread["status"]["label"] == "Reading incomplete"
    first = thread["actions"][0]
    assert first["action"] == "adopt_reading" and first["alternative"] == "zero-rates" and first["needs_name"]
    assert "Curve!C7:C16" in first["label"] and "ignore the discount factors in Curve!D7:D16" in first["detail"]


def test_adopting_a_reading_is_named_rechecked_and_validated(tmp_path, monkeypatch):
    fake_excel(monkeypatch)
    flow = flow_with(tmp_path, curve_read_twice)
    sub = upload(flow)
    with pytest.raises(ValueError, match="named reviewer"):
        flow.adopt_reading(sub["id"], "zero-rates", reviewer="")
    with pytest.raises(ValueError, match="not one the last check offered"):
        flow.adopt_reading(sub["id"], "made-up", reviewer="A Reviewer")
    adopted = flow.adopt_reading(sub["id"], "zero-rates", reviewer="A Reviewer")
    assert len(flow.calls) == 1                                   # no agent was asked
    mapped = {m["path"] for m in adopted["inference"]["decision"]["structured_mappings"]}
    assert "discount_curve.zero_rates" in mapped and "discount_curve.discount_factors" not in mapped
    assert adopted["reading_choice"]["by"] == "A Reviewer" and adopted["reading_check"]["state"] == "confirmed"
    assert len(flow.launched) == 1 and flow.launched[0]["reviewed_by"] == "A Reviewer"
    thread = flow.thread(sub["id"])
    assert kinds(thread)[-3:] == ["reading_choice", "reading_check", "analysis"]
    identification = next(i for i in thread["items"] if i["kind"] == "identification")
    assert identification["blockers"] == [] and identification["adjusted"]["by"] == "A Reviewer"
    checks = [i for i in thread["items"] if i["kind"] == "reading_check"]
    assert checks[0]["superseded"] and not checks[-1].get("superseded")
    test = reading_rebuild_test(flow.store.get("submission", sub["id"]))
    assert test["status"] == "passed" and "chosen by A Reviewer" in test["reason"]


# ---------------------------------------------------------------------------
# Where the check cannot run, the run goes on as it did before.
# ---------------------------------------------------------------------------

def test_without_excel_the_check_says_so_and_the_run_proceeds(tmp_path):
    """conftest makes every Excel calculation unavailable in an unmarked test."""
    flow = flow_with(tmp_path)
    sub = upload(flow, auto_analyse=True)
    assert sub["reading_check"]["state"] == "not_checked"
    assert len(flow.launched) == 1
    flow.store.transact("job", flow.launched[0]["id"], lambda job: {**job, "state": "completed"})
    thread = flow.thread(sub["id"])
    assert thread["actions"][-1]["action"] == "recheck_reading" and thread["actions"][-1]["secondary"]
    assert reading_rebuild_test(sub)["status"] == "unassessed"


def test_a_model_with_nothing_to_rebuild_is_left_as_it_was(tmp_path):
    from test_workflow_service import workbook_bytes
    flow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=offline_inference)
    flow._launch_job = lambda job: job
    sub = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    assert sub["reading_check"]["state"] == "not_checkable"
    assert "reading_check" not in kinds(flow.thread(sub["id"]))
    assert reading_rebuild_test(sub) is None


@pytest.mark.parametrize("change, why", [
    (lambda s: s["specification"].update(adapter=None), "No registered adapter"),
    (lambda s: s.update(submission_type="evidence"), "System-test evidence"),
    (lambda s: s.update(case_table={"rows": [{"values": {}}]}), "case table"),
    (lambda s: s["specification"].update(outputs={}), "No workbook output"),
])
def test_what_cannot_be_rebuilt_says_why(change, why):
    sub = {"specification": {"adapter": "fixed_float_irs", "inputs": {}, "outputs": {"value": {"sheet": "S", "cell": "A1"}}}}
    assert reading_check.applicable(sub) == (True, None)
    change(sub)
    ok, reason = reading_check.applicable(sub)
    assert not ok and why in reason


# ---------------------------------------------------------------------------
# The alternatives themselves.
# ---------------------------------------------------------------------------

def two_curves_on_one_set_of_cells():
    rows = {"dates": "B6:B16", "zero_rates": "C6:C16", "times": "D6:D16", "discount_factors": "E6:E16"}
    mappings = [{"path": f"{curve}.{field}", "sheet": "Zero Curve", "range": cells}
                for curve in ("discount_curve", "legs[1].forward_curve") for field, cells in rows.items()]
    stated = [{"path": f"discount_curve.{k}", "value": v, "sheet": "Zero Curve", "cell": "A2", "reason": "Stated in A2"}
              for k, v in (("compounding", "annual"), ("day_count", "Actual365Fixed"), ("interpolation", "linear_zero"))]
    return {"inference": {"decision": {"structured_mappings": mappings, "inferred_conventions": stated}},
            "specification": {"assumptions": []}}


def test_every_choice_is_combined_and_a_curve_on_the_same_cells_takes_the_stated_conventions():
    sub = two_curves_on_one_set_of_cells()
    before = copy.deepcopy(sub)
    found = reading_check.variants(sub)
    assert [v["id"] for v in found] == ["zero-rates--dates--shared", "zero-rates--times--shared",
                                       "discount-factors--dates--shared", "discount-factors--times--shared"]
    first = found[0]
    assert set(first["drop"]) == {"discount_curve.discount_factors", "legs[1].forward_curve.discount_factors",
                                  "discount_curve.times", "legs[1].forward_curve.times"}
    shared = {c["path"]: c["value"] for c in first["conventions"]}
    assert shared == {"legs[1].forward_curve.compounding": "annual", "legs[1].forward_curve.day_count": "Actual365Fixed",
                      "legs[1].forward_curve.interpolation": "linear_zero"}
    assert "takes the discount curve's stated compounding, day count and interpolation" in first["detail"]
    record = reading_check.variant_record(sub, first)
    assert len(record["decision"]["structured_mappings"]) == 4 and record["reading_variant"]["id"] == first["id"]
    assert sub == before                                           # the agent's own record is untouched


def test_a_curve_read_once_with_unstated_conventions_still_gets_the_stated_ones():
    sub = two_curves_on_one_set_of_cells()
    decision_ = sub["inference"]["decision"]
    decision_["structured_mappings"] = [m for m in decision_["structured_mappings"]
                                        if m["path"].rsplit(".", 1)[1] in ("dates", "zero_rates")]
    assert [v["id"] for v in reading_check.variants(sub)] == ["shared"]


def test_a_reading_from_stored_cells_ranks_above_one_from_computed_cells():
    tried = [{"id": "factors", "state": "matches", "difference": 0.0, "uses_computed_cells": [{"range": "E"}, {"range": "D"}]},
             {"id": "far", "state": "differs", "difference": 900.0},
             {"id": "rates", "state": "matches", "difference": 3e-8, "uses_computed_cells": [{"range": "D"}]},
             {"id": "near", "state": "differs", "difference": -2.0},
             {"id": "broken", "state": "incomplete"}]
    assert [a["id"] for a in reading_check.best_first(tried)] == ["rates", "factors", "near", "far", "broken"]


# ---------------------------------------------------------------------------
# With Excel: a NACA curve held as rates and as the discount factors computed
# from them, interpolated linearly in the zero rate.
# ---------------------------------------------------------------------------

VALUATION = date(2026, 10, 12)
NODES = [0, 31, 92, 183, 365, 548, 730, 1095]
RATES = [0.0712, 0.0721, 0.0735, 0.0748, 0.0762, 0.0771, 0.0779, 0.0790]
PERIODS = 8


def naca_swap(path):
    book = Workbook()
    trade = book.active
    trade.title = "Trade"
    rows = [("Currency", "ZAR"), ("Notional", 100_000_000), ("Valuation date", VALUATION),
            ("Fixed rate (%)", 7.6), ("Fixed leg", "Receive"), ("Fixed day count", "ACT/365"),
            ("Floating leg", "Pay"), ("Floating index", "3M JIBAR"), ("Spread (bp)", 15), ("Floating day count", "ACT/365")]
    for r, (label, value) in enumerate(rows, 3):
        trade.cell(r, 2, label); trade.cell(r, 3, value)
    trade["C5"].number_format = "yyyy-mm-dd"
    trade["E3"] = "NPV (receive fixed minus pay floating)"
    trade["F3"] = "=SUM(Schedule!J6:J13)-SUM(Schedule!M6:M13)"
    curve = book.create_sheet("Curve")
    curve["A2"] = "Zero rates are annually compounded (NACA), time ACT/365 from the valuation date, interpolated linearly in the zero rate."
    for c, head in enumerate(("Node date", "Zero rate (NACA)", "Time (years)", "Discount factor"), 2):
        curve.cell(5, c, head)
    for k, (days, rate) in enumerate(zip(NODES, RATES)):
        r = 6 + k
        curve.cell(r, 2, VALUATION + timedelta(days=days)).number_format = "yyyy-mm-dd"
        curve.cell(r, 3, rate)
        curve.cell(r, 4, f"=(B{r}-Trade!$C$5)/365")
        curve.cell(r, 5, f"=(1+C{r})^(-D{r})")
    last = 5 + len(NODES)
    T, Z = f"Curve!$D$6:$D${last}", f"Curve!$C$6:$C${last}"
    def zero(t):
        g = f"MIN(MATCH({t},{T},1),ROWS({T})-1)"
        return (f"INDEX({Z},{g})+(MIN({t},MAX({T}))-INDEX({T},{g}))/(INDEX({T},{g}+1)-INDEX({T},{g}))"
                f"*(INDEX({Z},{g}+1)-INDEX({Z},{g}))")
    schedule = book.create_sheet("Schedule")
    heads = ("Start", "End", "Accrual", "t start", "t end", "DF start", "DF end", "Fixed coupon", "Fixed PV",
             "Forward", "Floating coupon", "Floating PV")
    for c, head in enumerate(heads, 2):
        schedule.cell(5, c, head)
    start = VALUATION
    for k in range(PERIODS):
        r = 6 + k
        end = date(start.year + (start.month + 2) // 12, (start.month + 2) % 12 + 1, start.day)
        schedule.cell(r, 2, start).number_format = "yyyy-mm-dd"
        schedule.cell(r, 3, end).number_format = "yyyy-mm-dd"
        schedule.cell(r, 4, f"=(C{r}-B{r})/365")
        schedule.cell(r, 5, f"=(B{r}-Trade!$C$5)/365")
        schedule.cell(r, 6, f"=(C{r}-Trade!$C$5)/365")
        schedule.cell(r, 7, f"=(1+{zero(f'E{r}')})^(-E{r})")
        schedule.cell(r, 8, f"=(1+{zero(f'F{r}')})^(-F{r})")
        schedule.cell(r, 9, f"=Trade!$C$4*Trade!$C$6/100*D{r}")
        schedule.cell(r, 10, f"=I{r}*H{r}")
        schedule.cell(r, 11, f"=(G{r}/H{r}-1)/D{r}")
        schedule.cell(r, 12, f"=Trade!$C$4*(K{r}+Trade!$C$11/10000)*D{r}")
        schedule.cell(r, 13, f"=L{r}*H{r}")
        start = end
    book.save(path)
    return path


def naca_decision(*, compounding="annual", both=True):
    curve_cells = [("dates", "B6:B13"), ("zero_rates", "C6:C13")] + ([("discount_factors", "E6:E13")] if both else [])
    structured = [{"path": f"{curve}.{field}", "sheet": "Curve", "range": cells}
                  for curve in ("discount_curve", "legs[1].forward_curve") for field, cells in curve_cells]
    structured += [
        {"path": "legs[0].notional", "sheet": "Trade", "range": "C4"}, {"path": "legs[1].notional", "sheet": "Trade", "range": "C4"},
        {"path": "legs[0].rate_percent", "sheet": "Trade", "range": "C6"},
        {"path": "legs[0].payer", "sheet": "Trade", "range": "C7"}, {"path": "legs[1].payer", "sheet": "Trade", "range": "C9"},
        {"path": "legs[0].day_count", "sheet": "Trade", "range": "C8"}, {"path": "legs[1].day_count", "sheet": "Trade", "range": "C12"},
        {"path": "legs[1].index", "sheet": "Trade", "range": "C10"}, {"path": "legs[1].spread_bp", "sheet": "Trade", "range": "C11"},
        {"path": "legs[0].accrual_starts", "sheet": "Schedule", "range": "B6:B13"},
        {"path": "legs[0].accrual_ends", "sheet": "Schedule", "range": "C6:C13"},
        {"path": "legs[1].accrual_starts", "sheet": "Schedule", "range": "B6:B13"},
        {"path": "legs[1].accrual_ends", "sheet": "Schedule", "range": "C6:C13"}]
    def stated(path, value, sheet, cell, reason):
        return {"path": path, "value": value, "sheet": sheet, "cell": cell, "reason": reason}
    return {
        "status": "identified", "adapter": "fixed_float_irs", "candidate_adapters": ["fixed_float_irs"],
        "model_name": "Single-curve ZAR fixed-for-floating swap",
        "explanation": "Fixed and floating legs discounted off one NACA zero curve, netted in Trade!F3.",
        "evidence": [{"sheet": "Trade", "cell": "F3", "observation": "Net NPV"},
                     {"sheet": "Schedule", "cell": "K6", "observation": "Forward from the ratio of discount factors"}],
        "missing_information": [],
        "input_mappings": [{"parameter": "valuation_date", "sheet": "Trade", "cell": "C5", "unit": "as_stored"},
                           {"parameter": "currency", "sheet": "Trade", "cell": "C3", "unit": "as_stored"}],
        "output_mappings": [{"measure": "value", "sheet": "Trade", "cell": "F3"}],
        "structured_mappings": structured,
        "inferred_conventions": [
            stated("discount_curve.compounding", compounding, "Curve", "A2", "Curve!A2 states NACA"),
            stated("discount_curve.day_count", "Actual365Fixed", "Curve", "A2", "Curve!A2 states ACT/365"),
            stated("discount_curve.interpolation", "linear_zero", "Curve", "A2", "Curve!A2 states linear in the zero rate"),
            stated("legs[0].type", "fixed", "Schedule", "I6", "Notional x rate x accrual"),
            stated("legs[1].type", "floating", "Schedule", "K6", "Forward from discount factors"),
            stated("legs[1].gearing", 1, "Schedule", "L6", "Spread added, no gearing"),
            stated("legs[1].tenor", "3M", "Trade", "C10", "3M JIBAR"),
            stated("quotation_basis", "npv", "Trade", "F3", "Net present value"),
            stated("sign_convention", "receive_minus_pay", "Trade", "F3", "Fixed PV minus floating PV, receiving fixed")]}


def naca_flow(tmp_path, made):
    """Generated, then calculated and saved in Excel as a submitted workbook would have been."""
    path = naca_swap(tmp_path / "zar_swap.xlsx")
    try:
        workbook_execution.recalculate_and_save(path, path, {})
    except workbook_execution.ExcelUnavailable as exc:
        pytest.skip(f"Excel unavailable: {exc}")
    flow = flow_with(tmp_path, lambda: made)
    return flow, flow.upload(path.name, base64.b64encode(path.read_bytes()).decode())


@pytest.mark.excel
def test_excel_finds_the_rates_reading_reproduces_a_curve_read_twice(tmp_path):
    flow, sub = naca_flow(tmp_path, naca_decision())
    check = sub["reading_check"]
    if check["state"] == "not_checked":
        pytest.skip(f"Excel unavailable: {check.get('reason')}")
    assert check["state"] == "incomplete"
    first = check["alternatives"][0]
    assert first["id"] == "zero-rates--shared" and first["state"] == "matches"
    assert abs(first["difference"]) <= 1e-6
    adopted = flow.adopt_reading(sub["id"], first["id"], reviewer="A Reviewer")
    confirmed = adopted["reading_check"]
    assert confirmed["state"] == "confirmed", confirmed
    assert confirmed["perturbation"]["state"] == "matches"
    assert len(flow.launched) == 1 and flow.launched[0]["reviewed_by"] == "A Reviewer"


@pytest.mark.excel
def test_excel_holds_a_reading_with_the_wrong_compounding(tmp_path):
    flow, sub = naca_flow(tmp_path, naca_decision(compounding="continuous", both=False))
    check = sub["reading_check"]
    if check["state"] == "not_checked":
        pytest.skip(f"Excel unavailable: {check.get('reason')}")
    assert check["state"] == "differs" and abs(check["difference"]) > 1.0
    assert flow.launched == []
