"""System-test evidence: a workbook where Murex did the calculating.

What this guards: the test cases are read from the cells that hold them and
nothing is assumed; Murex's figures come only from named screenshots and count
only once a named reviewer confirms them; a missing market-data field blocks
its case by name; QuantLib prices only what a reviewer-approved QuantLib recipe
prices, and every other product is recorded as needing manual coding.
"""
from __future__ import annotations

import base64
import io

import pytest
from openpyxl import load_workbook

import evidence_agent
import evidence_intake as ei
import market_data as md
import pricing_engine as pe
import report_templates
import workbook_execution
import workflow_service as ws
from conftest import offline_inference
from evidence_fixtures import abg_reading, encoded, evidence_workbook, future_reading
from workbench_store import Store
from workflow_service import Workflow


@pytest.fixture
def flow(tmp_path):
    flow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=offline_inference)
    flow._launch_job = lambda job: job          # jobs are executed inline below
    return flow


def reader(monkeypatch, responses):
    calls = []
    def call(context, images, config):
        calls.append(context["case"])
        if context["case"] not in responses: raise evidence_agent.EvidenceError("not scripted")
        return {"response": responses[context["case"]], "cost_usd": 0.05}
    monkeypatch.setattr(evidence_agent, "call_agent", call)
    return calls


# ---------------------------------------------------------------------------
# Intake.
# ---------------------------------------------------------------------------

def test_test_cases_are_read_cell_by_cell(tmp_path):
    parsed = ei.parse(evidence_workbook(tmp_path))
    cases = {c["case_id"]: c for c in parsed["cases"]}
    assert list(cases) == ["UC10_FORW-TC1", "UC10_FORW-TC2", "UC10_FUT-TC1"]
    abg = cases["UC10_FORW-TC1"]
    assert abg["product"] == "equity_forward"
    assert abg["ticket"]["quantity"] == {"value": 10000, "cell": "B11", "label_cell": "A11"}
    assert abg["ticket"]["settlement_type"]["note"].startswith("Can change field")
    assert abg["contract"] == {"value": "202300615", "cell": "A30"}
    assert abg["trade_numbers"]["contract"] == "202300615"
    assert [i["image"] for i in abg["images"]] == ["image1", "image2"]
    msci = cases["UC10_FORW-TC2"]
    assert [f["flag"] for f in msci["flags"]] == ["settlement_test"]
    # A value with no label is reported, never taken for the price.
    assert "price" not in msci["ticket"] and msci["unlabelled"] == [{"value": 625, "cell": "B45"}]
    future = cases["UC10_FUT-TC1"]
    assert future["product"] == "equity_future" and future["contract"]["cell"] == "TradeNrs!C6"
    assert {f["flag"] for f in future["flags"]} == {"theoretical_price"}
    assert future["tester_checks"][0]["cell"] == "UC10_FUT!AL10" and future["tester_checks"][0]["label"] == "MV (non disc)"
    assert future["booked_references"] == [{"label": "NB", "value": "201574036", "cell": "P9"}]


def test_a_contract_number_that_disagrees_with_tradenrs_is_an_issue(tmp_path):
    parsed = ei.parse(evidence_workbook(tmp_path, trade_nrs_contract=999999999))
    abg = parsed["cases"][0]
    assert any("differs from 999999999" in issue for issue in abg["issues"])


def test_booking_check_compares_like_for_like(tmp_path):
    case = ei.parse(evidence_workbook(tmp_path))["cases"][0]
    findings = ei.booking_findings(case, {"quantity": {"value": "1,000", "image": "image1"},
                                          "price": {"value": "185.00", "image": "image1"},
                                          "side": {"value": "BUY", "image": "image1"}})
    assert [f["field"] for f in findings] == ["quantity"]
    assert findings[0]["message"] == ("quantity: the instructions say 10,000 (UC10_FORW!B11); "
                                      "Murex shows 1,000 (image1)")


# ---------------------------------------------------------------------------
# The screenshot reader.
# ---------------------------------------------------------------------------

def test_a_reading_cites_only_the_cases_own_images(tmp_path):
    case = ei.parse(evidence_workbook(tmp_path))["cases"][0]
    reading = evidence_agent.validate(abg_reading(), case)
    assert reading["booked"]["quantity"] == {"value": "1,000", "image": "image1"}
    assert reading["booked"]["maturity_date"]["date"] == "2027-11-08"
    assert [f["value"] for f in reading["figures"]] == [13506.0, 13506.0, -1787.0, 11719.0]
    stray = abg_reading()
    stray["figures"][0]["image"] = "image4"                         # another case's screenshot
    with pytest.raises(evidence_agent.EvidenceError, match="not one of this case's images"):
        evidence_agent.validate(stray, case)
    words = abg_reading()
    words["figures"][0]["value"] = "about thirteen thousand"
    with pytest.raises(evidence_agent.EvidenceError, match="not a number"):
        evidence_agent.validate(words, case)
    other = abg_reading()
    other["booked"]["contract_number"] = {"value": "202300999", "image": "image1"}
    assert "shows contract 202300999" in evidence_agent.validate(other, case)["issues"][0]


def test_a_reading_is_cached_and_recorded(tmp_path, monkeypatch):
    case = ei.parse(evidence_workbook(tmp_path))["cases"][0]
    store = Store(tmp_path / "s.sqlite")
    images = [{**i, "data": b"png-" + i["image"].encode()} for i in case["images"]]
    calls = reader(monkeypatch, {"UC10_FORW-TC1": abg_reading()})
    first = evidence_agent.read_case(case, images, store, requested_by="A")
    second = evidence_agent.read_case(case, images, store, requested_by="A")
    assert calls == ["UC10_FORW-TC1"] and not first["cached"] and second["cached"]
    runs = store.list("agent_run")
    assert [r["agent"] for r in runs] == ["evidence"] and runs[0]["cost_usd"] == 0.05


# ---------------------------------------------------------------------------
# Market data.
# ---------------------------------------------------------------------------

def submission_with(tmp_path, confirmed=None):
    return {"evidence": ei.parse(evidence_workbook(tmp_path)), "confirmed_cases": confirmed or {}}


def test_the_template_prefills_only_what_a_confirmed_screen_settles(tmp_path):
    case = ei.parse(evidence_workbook(tmp_path))["cases"][0]
    confirmed = {"UC10_FORW-TC1": {**evidence_agent.validate(abg_reading(), case)}}
    book = load_workbook(io.BytesIO(md.template(submission_with(tmp_path, confirmed))))
    sheet = book["Cases"]
    header = {sheet.cell(1, c).value: c for c in range(1, sheet.max_column + 1)}
    rows = {sheet.cell(r, 1).value: r for r in range(3, sheet.max_row + 1)}
    abg = rows["UC10_FORW-TC1"]
    assert sheet.cell(abg, header["quantity"]).value == 1000 and sheet.cell(abg, header["side"]).value == "buy"
    assert sheet.cell(abg, header["valuation_date"]).value == "2025-11-07"
    # Price 185.00 and Forward 177.11 are both on the screen: neither is chosen.
    assert sheet.cell(abg, header["trade_price"]).value is None
    assert "price 185.00 (image1) and forward 177.11 (image1)" in sheet.cell(abg, header["source"]).value
    assert md.NO_ADAPTER in sheet.cell(rows["UC10_FUT-TC1"], header["source"]).value


def filled(content, rows, dividends=(), basket=()):
    book = load_workbook(io.BytesIO(content))
    sheet = book["Cases"]
    header = {sheet.cell(1, c).value: c for c in range(1, sheet.max_column + 1)}
    for r in range(3, sheet.max_row + 1):
        for key, value in rows.get(sheet.cell(r, 1).value, {}).items():
            sheet.cell(r, header[key]).value = value
    for row in dividends: book["Dividends"].append(row)
    for row in basket: book["Basket"].append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


ABG_MARKET = {"currency": "ZAR", "side": "buy", "quantity": 1000, "trade_price": 177.11, "valuation_date": "2025-11-07",
              "settlement_date": "2027-11-08", "spot": 185.0, "discount_factor": 0.8677}


def test_missing_market_data_blocks_its_case_by_name(tmp_path):
    sub = submission_with(tmp_path)
    content = filled(md.template(sub), {"UC10_FORW-TC1": {**ABG_MARKET, "spot": None, "discount_factor": 1.9}})
    parsed = md.parse(content)
    assert any("discount factor above 1.5" in issue for issue in parsed["issues"])
    plan = md.case_requests(sub["evidence"]["cases"][0], parsed)
    assert plan["requests"] == [] and plan["blocked"].startswith("Missing market data")
    assert {"discount_factor", "spot", "dividend_yield (or cash dividends on the Dividends sheet)"} <= set(plan["missing"])
    future = md.case_requests(sub["evidence"]["cases"][2], parsed)
    assert future["blocked"] == md.NO_ADAPTER and "QuantLib has no instrument" in future["why"]


def test_cash_dividends_choose_the_dividend_recipe_and_a_sale_is_negative(tmp_path):
    sub = submission_with(tmp_path)
    content = filled(md.template(sub), {"UC10_FORW-TC1": {**ABG_MARKET, "side": "sell"}},
                     dividends=[("UC10_FORW-TC1", None, "2027-04-15", 5.5), ("UC10_FORW-TC1", None, "2026-04-15", 5.0),
                                ("UC10_FORW-TC1", None, "2028-04-15", 6.0)])       # after settlement: not used
    plan = md.case_requests(sub["evidence"]["cases"][0], md.parse(content))
    [request] = plan["requests"]
    assert request["adapter"] == md.CASH_RECIPE
    assert request["inputs"]["dividend_dates"] == ["2026-04-15", "2027-04-15"]
    assert request["inputs"]["dividend_amounts"] == [5.0, 5.5]
    assert request["inputs"]["quantity"] == -1000


def test_a_basket_splits_its_strike_by_spot_weight(tmp_path):
    case = {"case_id": "B", "product": "basket_forward"}
    market = {"cases": {"B": {**ABG_MARKET, "quantity": 85, "trade_price": 102500}}, "dividends": {},
              "basket": {"B": [{"constituent": "NPN", "units_per_basket": 10, "spot": 4000, "dividend_yield": 0.0,
                                "day_count": "Actual365Fixed"},
                               {"constituent": "ABG", "units_per_basket": 300, "spot": 185, "dividend_yield": 0.03,
                                "day_count": "Actual365Fixed"}]}}
    plan = md.case_requests(case, market)
    assert [r["constituent"] for r in plan["requests"]] == ["NPN", "ABG"]
    assert sum(r["units_per_basket"] * r["strike_share"] for r in plan["requests"]) == pytest.approx(102500)
    assert [r["inputs"]["quantity"] for r in plan["requests"]] == [850, 25500]


# ---------------------------------------------------------------------------
# The whole run, with the reader stubbed and QuantLib real.
# ---------------------------------------------------------------------------

def test_a_note_with_evidence_is_recorded_and_shown(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence",
                      note="TC2 was booked twice; use the second contract", submitted_by="A Tester")
    assert sub["submission_note"]["by"] == "A Tester" and "reviewer_guidance" not in sub
    upload = flow.thread(sub["id"])["items"][0]
    assert upload["note"] == "TC2 was booked twice; use the second contract" and upload["author"] == "A Tester"


def test_the_prompt_submitted_with_evidence_reaches_the_screenshot_reader(flow, tmp_path, monkeypatch):
    note = "TC2 was booked twice; use the second contract"
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence",
                      note=note, submitted_by="A Tester")
    contexts = []
    def call(context, images, config):
        contexts.append(context)
        return {"response": abg_reading(), "cost_usd": 0.05}
    monkeypatch.setattr(evidence_agent, "call_agent", call)
    job = flow.read_screenshots(sub["id"], requested_by="A Reviewer", case_ids=["UC10_FORW-TC1"])
    ws.execute_evidence_extraction_job(flow.store, job["id"])
    assert contexts[0]["reviewer_guidance"] == [note]
    [step] = [i for i in flow.thread(sub["id"])["items"] if i["kind"] == "evidence_extraction"]
    assert step["guidance"] == [note]


def test_a_prompt_is_a_new_question_for_the_reader_and_no_prompt_the_old_one(tmp_path, monkeypatch):
    case = ei.parse(evidence_workbook(tmp_path))["cases"][0]
    store = Store(tmp_path / "s.sqlite")
    images = [{**i, "data": b"png-" + i["image"].encode()} for i in case["images"]]
    calls = reader(monkeypatch, {"UC10_FORW-TC1": abg_reading()})
    plain = evidence_agent.read_case(case, images, store, requested_by="A")
    # No prompt is the question every saved reading was cached under.
    assert evidence_agent.read_case(case, images, store, requested_by="A", guidance=[])["cached"]
    guided = evidence_agent.read_case(case, images, store, requested_by="A", guidance=["Use the Closing tab"])
    assert not guided["cached"] and guided["id"] != plain["id"] and guided["guidance"] == ["Use the Closing tab"]
    assert calls == ["UC10_FORW-TC1"] * 2 and "guidance" not in plain


def test_an_evidence_run_from_upload_to_report(flow, tmp_path, monkeypatch):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    thread = flow.thread(sub["id"])
    assert [i["kind"] for i in thread["items"]] == ["upload", "inspection", "evidence"]
    assert thread["actions"][0]["action"] == "read_screenshots" and thread["status"]["label"] == "Evidence: screenshots not read"

    reader(monkeypatch, {"UC10_FORW-TC1": abg_reading(), "UC10_FUT-TC1": future_reading()})
    with pytest.raises(ValueError, match="named requester"):
        flow.read_screenshots(sub["id"], requested_by=" ")
    job = flow.read_screenshots(sub["id"], requested_by="A Reviewer")
    ws.execute_evidence_extraction_job(flow.store, job["id"])
    done = flow.store.get("job", job["id"])
    assert (done["state"], done["read"], done["failed"]) == ("completed", 2, 1)      # TC2 was not scripted
    assert flow.thread(sub["id"])["status"]["label"] == "Evidence: 2 cases to confirm"

    with pytest.raises(ValueError, match="Read this case's screenshots first"):
        flow.confirm_case(sub["id"], "UC10_FORW-TC2", reviewer="A Reviewer")
    confirmed = flow.confirm_case(sub["id"], "UC10_FORW-TC1", reviewer="A Reviewer",
                                  corrections={"figures": {"economic_pnl": "11,720"}})
    assert confirmed["corrections"] == ["economic_pnl: 11719.0 -> 11720.0"]
    assert [f["field"] for f in confirmed["booking_findings"]] == ["quantity"]
    flow.confirm_case(sub["id"], "UC10_FUT-TC1", reviewer="A Reviewer")

    content, name = flow.market_data_template(sub["id"])
    assert name.startswith("market-data_UC_")
    summary = flow.attach_market_data(sub["id"], uploaded_by="A Reviewer", content=base64.b64encode(
        filled(content, {"UC10_FORW-TC1": ABG_MARKET},
               dividends=[("UC10_FORW-TC1", None, "2026-04-15", 5.0)])).decode())
    assert "UC10_FORW-TC2" in summary["missing"] and "UC10_FORW-TC1" not in summary["missing"]

    [candidate] = flow.propose_forward_recipes(sub["id"], requested_by="A Reviewer")
    assert candidate["state"] == "candidate" and candidate["adapter"] == md.CASH_RECIPE
    assert candidate["dry_run"]["volatility_independence"]["scale"] == 1.75
    assert md.CASH_RECIPE not in pe.ADAPTERS          # proposing approves nothing; a named reviewer does, below
    flow.approve_recipe(candidate["id"], reviewer="A Reviewer")
    pe.refresh_recipes()

    monkeypatch.setattr(workbook_execution, "recalculate_cells",
                        lambda path, cells, timeout=180: {key: 39025783.70523201 for key in cells})
    monkeypatch.setattr(report_templates, "export_pdf", lambda report, target, logo_uri=None: target)
    run = flow.run_evidence(sub["id"], reviewed_by="A Reviewer")
    ws.execute_evidence_run_job(flow.store, run["id"])
    job = flow.store.get("job", run["id"])
    assert job["state"] == "completed", job.get("error")
    results = flow.store.get("report", job["report_id"])["results"]
    cases = {c["case_id"]: c for c in results["cases"]}
    abg = cases["UC10_FORW-TC1"]
    assert abg["framework"]["state"] == "priced"
    expected = 1000 * (185.0 - 5.0 * 0.8677 ** (159 / 731) - 177.11 * 0.8677)     # (S - PV(div)) - K*DF
    assert abg["framework"]["value"] == pytest.approx(expected, rel=1e-12)
    assert abg["framework"]["undiscounted"] == pytest.approx(expected / 0.8677, rel=1e-12)
    labels = {c["label"]: c for c in abg["comparisons"]}
    assert labels["Economic P&L (discounted)"]["reference_value"] == 11720.0
    assert labels["Accounting P&L (undiscounted)"]["materiality"]["band"]
    assert abg["booking_findings"][0]["field"] == "quantity"
    future = cases["UC10_FUT-TC1"]
    assert future["framework"]["state"] == "no_adapter" and future["status"] == "compared"
    tester = [c for c in future["comparisons"] if c["label"].startswith("Tester's check against Murex market value")]
    assert tester and "Murex theoretical price (no closing price)" in tester[0]["label"]
    assert tester[0]["materiality"]["band"] == "negligible"
    assert cases["UC10_FORW-TC2"]["status"] == "not_confirmed"
    html = report_templates.render_report(flow.store.get("report", job["report_id"]))
    assert "No QuantLib adapter applicable" in html and "UC10_FORW-TC1" in html
    thread = flow.thread(sub["id"])
    assert thread["status"]["label"] == "Evidence compared"
    assert {"case_confirmation", "market_data", "recipe_proposal", "evidence_extraction", "evidence_run"} <= {i["kind"] for i in thread["items"]}


def test_a_model_upload_can_be_re_read_as_evidence(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)))
    assert "as_evidence" in [a["action"] for a in flow.thread(sub["id"])["actions"]]
    with pytest.raises(ValueError):
        flow.convert_to_evidence(sub["id"], requested_by="")
    flow.convert_to_evidence(sub["id"], requested_by="A Reviewer")
    thread = flow.thread(sub["id"])
    kinds = [i["kind"] for i in thread["items"]]
    # The identification it had is kept as history; the test cases come after it.
    assert thread["submission_type"] == "evidence" and kinds.index("identification") < kinds.index("evidence")
    assert thread["status"]["label"] == "Evidence: screenshots not read"
    with pytest.raises(ValueError, match="already read as evidence"):
        flow.convert_to_evidence(sub["id"], requested_by="A Reviewer")


def test_evidence_uploaded_as_a_model_is_recognised_and_offered_first(flow, tmp_path):
    """Uploaded without saying what it is, an evidence workbook finds no model;
    the run then says what it looks like, and offers the free re-read first."""
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)))
    assert sub["evidence_hint"] == {"cases": 3, "with_screenshots": 3, "images": 4,
                                    "products": {"equity_forward": 2, "equity_future": 1}}
    thread = flow.thread(sub["id"])
    first = thread["actions"][0]
    assert first["action"] == "as_evidence" and not first["secondary"]
    assert "3 test case(s) with 4 screenshot(s)" in first["detail"]
    assert thread["status"]["label"] == "Looks like system-test evidence"


def test_a_model_workbook_carries_no_evidence_hint(flow, tmp_path):
    from test_workflow_service import workbook_bytes
    sub = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    assert sub["evidence_hint"] is None
    assert "as_evidence" not in [a["action"] for a in flow.thread(sub["id"])["actions"]]


def test_nothing_runs_before_a_case_is_confirmed(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    with pytest.raises(ValueError, match="Confirm at least one"):
        flow.run_evidence(sub["id"], reviewed_by="A Reviewer")
    with pytest.raises(ValueError, match="Upload the market data first"):
        flow.propose_forward_recipes(sub["id"], requested_by="A Reviewer")


# ---------------------------------------------------------------------------
# API.
# ---------------------------------------------------------------------------

class FileHandler:
    def __init__(self, path, payload=None):
        import json
        body = json.dumps(payload).encode() if payload is not None else b""
        self.path, self.rfile, self.wfile = path, io.BytesIO(body), io.BytesIO()
        self.headers = {"Content-Length": str(len(body))}
        self.status, self.sent, self.response = None, {}, None
    def send_response(self, status): self.status = status
    def send_header(self, key, value): self.sent[key] = value
    def end_headers(self): pass
    def _json(self, status, body): self.response = (status, body)


def test_screenshots_and_the_template_are_served_and_actions_need_names(flow, tmp_path, monkeypatch):
    import workflow_api
    monkeypatch.setattr(workflow_api, "_service", flow)
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    handler = FileHandler(f"/api/workflow/submission/{sub['id']}/image/image2")
    assert workflow_api.handle(handler, "GET") and handler.status == 200
    assert handler.sent["Content-Type"] == "image/png" and handler.wfile.getvalue().startswith(b"\x89PNG")
    handler = FileHandler(f"/api/workflow/submission/{sub['id']}/image/..%2Fworkbook")
    workflow_api.handle(handler, "GET")
    assert handler.response[0] == 404
    handler = FileHandler(f"/api/workflow/thread/{sub['id']}/market-data-template")
    workflow_api.handle(handler, "GET")
    assert handler.sent["Content-Disposition"].startswith('attachment; filename="market-data_')
    for path, payload in ((f"/api/workflow/thread/{sub['id']}/read-screenshots", {}),
                          (f"/api/workflow/thread/{sub['id']}/run-evidence", {}),
                          (f"/api/workflow/thread/{sub['id']}/case/UC10_FORW-TC1/confirm", {})):
        handler = FileHandler(path, payload)
        workflow_api.handle(handler, "POST")
        assert handler.response[0] == 422, (path, handler.response)


# ---------------------------------------------------------------------------
# Pre-filling the market data from the live feed. No network: replayed routes.
# ---------------------------------------------------------------------------

from datetime import datetime, timezone

import evidence_run
import evidence_report
import run_logs
from market_fixtures import FakeHttp, providers as feed_providers

FEED_DAY = "2025-11-07"       # the valuation date the ABG case's screens confirm
FEED_TS = int(datetime(2025, 11, 7, 15, tzinfo=timezone.utc).timestamp())
ABG_MAPPING = {"UC10_FORW-TC1": {"spot": "ABG.JO", "discount_factor": ["ZAR", "rate_3m"]}}


def feed_fake(**over):
    """The feed as it answered on the valuation date: the JSE in cents, JIBAR
    same-day; Twelve Data unrouted, so its failure is an error observation."""
    routes = {"chart/ABG.JO": {"chart": {"result": [{"meta": {"currency": "ZAc", "regularMarketPrice": 18500.0,
                                                               "regularMarketTime": FEED_TS}}]}},
              "CurrentMarketRates": [{"Name": "Jibar - 3 months", "Value": 7.25, "Date": FEED_DAY}], **over}
    http = FakeHttp(routes)
    return http, feed_providers(http)


def prefill(flow, sub, mapping=None, http=None, chosen=None, **kwargs):
    if http is None: http, chosen = feed_fake()
    return flow.market_data_from_feed(sub["id"], requested_by=kwargs.pop("requested_by", "A Reviewer"),
                                      mapping=mapping or ABG_MAPPING,
                                      valuation_date=kwargs.pop("valuation_date", FEED_DAY),
                                      http=http, providers=chosen, **kwargs)


def cells_of(result):
    sheet = load_workbook(io.BytesIO(base64.b64decode(result["filled_template"])))["Cases"]
    header = {sheet.cell(1, c).value: c for c in range(1, sheet.max_column + 1)}
    rows = {sheet.cell(r, 1).value: r for r in range(3, sheet.max_row + 1)}
    return lambda case_id, field: sheet.cell(rows[case_id], header[field]).value


def test_the_feed_prefills_blanks_only_and_every_fill_names_its_source(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    result = prefill(flow, sub)
    cell = cells_of(result)
    # Yahoo quotes the JSE in cents; the fill is in rand and says so.
    assert cell("UC10_FORW-TC1", "spot") == pytest.approx(185.0)
    source = cell("UC10_FORW-TC1", "source")
    assert "spot: feed:yahoo:ABG.JO@" in source and "(delayed)" in source and "quoted in ZAc" in source
    # Nothing is defaulted: the dates the discount factor needs are the
    # reviewer's to enter, so it is refused with the reason, not invented.
    assert "discount_factor: not filled - valuation or settlement date blank" in source
    assert result["filled"] == 1 and result["refused"] >= 1 and result["valuation_date"] == FEED_DAY
    assert result["filename"].startswith("market-data_UC_") and f"feed-{result['snapshot_sha256'][:8]}" in result["filename"]
    # The snapshot is stored whole, raw responses and all, and counted honestly.
    [snap] = flow.store.get("submission", sub["id"])["market_feed_snapshots"]
    assert snap["sha256"] == result["snapshot_sha256"] and len(snap["sha256"]) == 64
    assert snap["requested_by"] == "A Reviewer" and snap["valuation_date"] == FEED_DAY and snap["raw"]
    assert snap["counts"]["observations"] == len(result["observations"])
    assert snap["counts"]["values"] >= 2 and snap["counts"]["errors"] >= 1      # Twelve Data was down
    by_provider = {o["provider"]: o for o in result["observations"] if o["field"] == "spot"}
    assert by_provider["twelvedata"]["error"] and by_provider["yahoo"]["value"] == pytest.approx(185.0)
    # The run's conversation shows it, under the requester's name.
    thread = flow.thread(sub["id"])
    [note] = [i for i in thread["items"] if i["kind"] == "market_feed"]
    assert note["author"] == "A Reviewer" and note["text"].startswith(f"Feed snapshot {snap['sha256'][:12]}")
    [evidence] = [i for i in thread["items"] if i["kind"] == "evidence"]
    assert [s["sha256"] for s in evidence["feed_snapshots"]] == [snap["sha256"]]
    assert any(a["action"] == "market_feed" and a["form"]["cases"] for a in thread["actions"])
    assert "Market data from the live feed" in run_logs.markdown(run_logs.collect(flow.store, sub["id"], artifacts=flow.artifacts))


def test_a_second_snapshot_appends_and_never_replaces(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    first = prefill(flow, sub)
    prefill(flow, sub)
    snapshots = flow.store.get("submission", sub["id"])["market_feed_snapshots"]
    assert len(snapshots) == 2 and snapshots[0]["sha256"] == first["snapshot_sha256"]
    assert snapshots[0]["json"]            # the first record is still whole


def test_every_provider_down_yields_a_snapshot_of_errors_and_no_raise(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    http = FakeHttp({})
    result = prefill(flow, sub, http=http, chosen=feed_providers(http))
    assert result["filled"] == 0 and all(o["value"] is None for o in result["observations"])
    cell = cells_of(result)
    assert cell("UC10_FORW-TC1", "spot") is None
    assert "spot: not filled - no source returned a value" in cell("UC10_FORW-TC1", "source")
    [snap] = flow.store.get("submission", sub["id"])["market_feed_snapshots"]
    assert snap["counts"]["values"] == 0
    [note] = [i for i in flow.thread(sub["id"])["items"] if i["kind"] == "market_feed"]
    assert "0 value(s) filled" in note["text"]


def test_feed_requests_are_refused_in_plain_words(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    with pytest.raises(ValueError, match="named requester"):
        prefill(flow, sub, requested_by=" ")
    with pytest.raises(ValueError, match="Unknown test case: NOPE"):
        prefill(flow, sub, mapping={"NOPE": {"spot": "ABG.JO"}})
    with pytest.raises(ValueError, match="volatility is not a column"):
        prefill(flow, sub, mapping={"UC10_FORW-TC1": {"volatility": "ABG.JO"}})
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        prefill(flow, sub, valuation_date="7 Nov 2025")
    with pytest.raises(ValueError, match="No confirmed case states the valuation date"):
        prefill(flow, sub, valuation_date=None)
    flow.store.transact("submission", sub["id"], lambda s: {**s, "confirmed_cases": {
        "UC10_FORW-TC1": {"valuation": {"system_date": {"date": FEED_DAY}}},
        "UC10_FORW-TC2": {"valuation": {"system_date": {"date": "2025-11-10"}}}}})
    with pytest.raises(ValueError, match="different valuation dates"):
        prefill(flow, sub, valuation_date=None)
    assert "market_feed_snapshots" not in flow.store.get("submission", sub["id"])


def test_a_confirmed_system_date_is_the_default_valuation_date(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    flow.store.transact("submission", sub["id"], lambda s: {**s, "confirmed_cases": {
        "UC10_FORW-TC1": {"valuation": {"system_date": {"date": FEED_DAY}}}}})
    assert prefill(flow, sub, valuation_date=None)["valuation_date"] == FEED_DAY


def attach_filled(flow, sub, result, stray_tag=None):
    """The reviewer completes the feed-filled file and uploads it, keeping the source column."""
    book = load_workbook(io.BytesIO(base64.b64decode(result["filled_template"])))
    sheet = book["Cases"]
    header = {sheet.cell(1, c).value: c for c in range(1, sheet.max_column + 1)}
    rows = {sheet.cell(r, 1).value: r for r in range(3, sheet.max_row + 1)}
    abg = rows["UC10_FORW-TC1"]
    for key, value in ABG_MARKET.items():
        if key != "spot": sheet.cell(abg, header[key]).value = value       # the feed's spot stands
    if stray_tag:
        cell = sheet.cell(abg, header["source"])
        cell.value = f"{cell.value}; {stray_tag}"
    out = io.BytesIO(); book.save(out)
    return flow.attach_market_data(sub["id"], uploaded_by="A Reviewer", content=base64.b64encode(out.getvalue()).decode())


def test_an_upload_citing_the_snapshot_links_it_and_a_stray_tag_is_an_issue(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    result = prefill(flow, sub)
    summary = attach_filled(flow, sub, result, stray_tag="feed:yahoo:ZZZ.JO@2020-01-01T00:00:00+00:00")
    [issue] = [i for i in summary["issues"] if "feed snapshot" in i]
    assert "this run does not hold" in issue and "feed:yahoo:ZZZ.JO@2020-01-01" in issue
    market = flow.store.get("submission", sub["id"])["market_data"]
    assert market["feed_snapshots"] == [result["snapshot_sha256"]]
    assert "feed:yahoo:ABG.JO@" in market["feed_sources"]["UC10_FORW-TC1"]
    # The feed's spot survived the round trip, so the case can price from it.
    assert market["cases"]["UC10_FORW-TC1"]["spot"] == pytest.approx(185.0)


def test_an_upload_without_feed_tags_is_recorded_exactly_as_before(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    content = filled(md.template(flow.store.get("submission", sub["id"])), {"UC10_FORW-TC1": ABG_MARKET})
    summary = flow.attach_market_data(sub["id"], uploaded_by="A Reviewer", content=base64.b64encode(content).decode())
    market = flow.store.get("submission", sub["id"])["market_data"]
    assert "feed_snapshots" not in market and "feed_sources" not in market
    assert not any("feed snapshot" in i for i in summary["issues"])


def test_the_evidence_report_cites_the_snapshot_beside_the_workbook_hash(flow, tmp_path):
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    result = prefill(flow, sub)
    attach_filled(flow, sub, result)
    stub = {"summary": {"cases": 1, "statuses": {"compared": 1}, "priced": 1, "no_adapter": 0, "booking_mismatches": 0,
                        "comparisons": 0, "worst_band": None, "tester_error": None},
            "cases": [{"case_id": "UC10_FORW-TC1", "title": "ABG forward", "product": "equity_forward",
                       "product_label": "Equity forward", "contract": None, "flags": [], "issues": [], "planned": {},
                       "booked": {}, "images": [], "framework": {"state": "priced", "value": 1.0}, "murex": [],
                       "tester": [], "comparisons": [], "booking_findings": [], "status": "compared"}]}
    report = evidence_run.report_record(flow.store.get("submission", sub["id"]), stub, run_by="A Reviewer")
    sha = result["snapshot_sha256"]
    assert report["market_data"]["feed_snapshots"] == [sha]
    [details] = report["market_data"]["feed_snapshot_details"]
    assert details["requested_by"] == "A Reviewer" and details["valuation_date"] == FEED_DAY and details["taken_at"]
    html = evidence_report.render({**report, "id": "r1"})
    assert sha in html and "Live market-data snapshot" in html
    assert "feed:yahoo:ABG.JO@" in html                                     # the case's own provenance row
    assert "delayed or derived free-feed quotes" in html                    # the limitation, since Yahoo is delayed
    plain = evidence_report.render({**report, "id": "r1", "market_data": {k: report["market_data"][k]
                                                                          for k in ("uploaded_by", "uploaded_at", "sha256")}})
    assert "Live market-data snapshot" not in plain and "free-feed quotes" not in plain


def test_the_feed_routes_answer_truthfully(flow, tmp_path, monkeypatch):
    import workflow_api
    monkeypatch.setattr(workflow_api, "_service", flow)
    sub = flow.upload("UC.xlsx", encoded(evidence_workbook(tmp_path)), submission_type="evidence")
    for payload, missing in (({"mapping": ABG_MAPPING}, "requested_by"), ({"requested_by": "A"}, "mapping")):
        handler = FileHandler(f"/api/workflow/thread/{sub['id']}/market-data/from-feed", payload)
        workflow_api.handle(handler, "POST")
        assert handler.response[0] == 422 and missing in handler.response[1]["error"]
    handler = FileHandler(f"/api/workflow/thread/{sub['id']}/market-feed-snapshots")
    workflow_api.handle(handler, "GET")
    assert handler.response[0] == 200 and handler.response[1]["result"] == []
    handler = FileHandler(f"/api/workflow/thread/{sub['id']}/market-feed-snapshot/{'0' * 64}")
    workflow_api.handle(handler, "GET")
    assert handler.response[0] == 404
    handler = FileHandler("/api/workflow/thread/nope/market-feed-snapshots")
    workflow_api.handle(handler, "GET")
    assert handler.response[0] == 404
    from test_workflow_service import workbook_bytes
    model = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    handler = FileHandler(f"/api/workflow/thread/{model['id']}/market-data/from-feed",
                          {"requested_by": "A", "mapping": ABG_MAPPING})
    workflow_api.handle(handler, "POST")
    assert handler.response[0] == 422 and "not system-test evidence" in handler.response[1]["error"]
    result = prefill(flow, sub)
    handler = FileHandler(f"/api/workflow/thread/{sub['id']}/market-feed-snapshots")
    workflow_api.handle(handler, "GET")
    [row] = handler.response[1]["result"]
    assert row["sha256"] == result["snapshot_sha256"] and "json" not in row and "raw" not in row
    handler = FileHandler(f"/api/workflow/thread/{sub['id']}/market-feed-snapshot/{result['snapshot_sha256']}")
    workflow_api.handle(handler, "GET")
    assert handler.response[0] == 200 and handler.response[1]["result"]["json"]
