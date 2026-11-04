"""tests/conftest.py - the suite-wide write barrier.

Measured before a barrier existed: one full ``pytest`` run appended to
``quant_model_sources/research_log.jsonl``, which is VERSION CONTROLLED, so the
suite left the working tree dirty every run and mixed test traffic into the
operational audit trail the research log is read from.

The barrier is autouse and lives at suite level so a new test cannot forget it.
Individual tests may redirect the same constants again, later, and win for the
body of that test; both are undone at teardown.

WHAT THE OLD BARRIER MISSED, AND THIS ONE DOES NOT
---------------------------------------------------
The previous version redirected the log and the caches but NOT the graph files
themselves, so every test that wanted an isolated graph had to monkeypatch
``DRAFTS_PATH`` by hand and several did it inconsistently. The graph paths are
redirected here now: a test that writes the graph writes a temporary one by
default, and has to opt in explicitly to do anything else.
"""

from __future__ import annotations

import pytest

import agent_lessons as al
import model_graph as mg
import model_research as rs
import model_retrieval as mr
import model_schema as ms
import pricer_search
import pricing_engine as pe
import pricing_recipes as pr
import quantlib_catalogue as qc
import documentation_review
import evidence_agent
import thread_assistant
import workbook_inference as wi


@pytest.fixture(autouse=True)
def _no_inference_spend(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Offline tests must replace the inference provider explicitly")
    monkeypatch.setattr(wi, "call_agent", denied)
    monkeypatch.setattr(pricer_search, "call_agent", denied)
    monkeypatch.setattr(al, "call_agent", denied)
    monkeypatch.setattr(thread_assistant, "call_agent", denied)
    monkeypatch.setattr(evidence_agent, "call_agent", denied)
    # The documentation agent never fails a run, so a denied call would be
    # swallowed as "unavailable"; it is off unless a test turns it on.
    monkeypatch.setattr(documentation_review, "call_agent", denied)
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "0")


@pytest.fixture
def documentation_written(monkeypatch):
    """Stand in a successful write-up, so a test can reach the issued report.

    Offline the documentation agent is off, and a report whose write-up is the
    family template is held, not issued (assessment.py). A test about what an
    issued report contains or exports asks for this; the statements stay the
    template's, only the record says they were written for the workbook.
    """
    def written(documentation, validation, store, submission=None, *, time_left=None):
        return {**documentation, "tailoring": {"version": documentation_review.VERSION, "state": "tailored",
                                               "model": "test-double", "counts": {}, "parts": {"count": 1, "failed": []}}}
    monkeypatch.setattr(documentation_review, "tailor", written)
    return written


def pytest_configure(config):
    config.addinivalue_line("markers", "excel: the test drives a real Excel (skipped where Excel is unavailable)")


@pytest.fixture(autouse=True)
def _no_excel_for_audit_workbooks(request, monkeypatch):
    """An analysis job calculates its audit workbook in Excel; offline tests must not.

    Only a test marked `excel` gets the real calculation - and skips itself
    where Excel is not installed.
    """
    if request.node.get_closest_marker("excel"):
        return
    import workbook_execution
    def unavailable(source, target, cells, timeout=300):
        raise workbook_execution.ExcelUnavailable("Excel is not used by offline tests")
    monkeypatch.setattr(workbook_execution, "recalculate_and_save", unavailable)


@pytest.fixture(autouse=True)
def _no_market_feed_network(monkeypatch):
    """The live market feed never reaches a provider from a test: replayed
    responses (tests/market_fixtures.py) stand in, and a real request fails
    at once. No test sees this machine's Twelve Data key either."""
    import market_feed
    def offline(self, url, *args, **kwargs):
        raise market_feed.urllib.error.URLError("network disabled in tests")
    monkeypatch.setattr(market_feed.Http, "get_text", offline)
    monkeypatch.setattr(market_feed.Http, "get_json", offline)
    monkeypatch.delenv("TWELVEDATA_API_KEY", raising=False)


def offline_inference(inspection, store):
    """Legacy workflow fixtures isolate orchestration from model judgement.

    Dedicated agent tests supply their own decisions and exercise validation.
    This test-only double is never a runtime provider or fallback.
    """
    candidates = inspection["adapter_candidates"]
    return {"method": "test_double", "decision": {
        "status": "identified" if len(candidates) == 1 else "unknown",
        "adapter": candidates[0] if len(candidates) == 1 else None,
        "candidate_adapters": candidates, "model_name": "Offline test model",
        "explanation": "Fixture decision; no provider call",
        "evidence": [], "missing_information": [], "input_mappings": [], "output_mappings": []}}


@pytest.fixture(autouse=True)
def _no_repo_writes(tmp_path, monkeypatch):
    """Point every module-level sink and graph path into this test's tmp_path."""
    sink = tmp_path / "_sinks"
    sink.mkdir()

    monkeypatch.setattr(mg, "APPROVED_PATH", sink / "models_approved.ttl")
    monkeypatch.setattr(mg, "DRAFT_PATH", sink / "models_draft.ttl")
    monkeypatch.setattr(mg, "APPROVED_HEADER_PATH", sink / "approved_header.ttl")
    monkeypatch.setattr(mg, "DRAFT_HEADER_PATH", sink / "draft_header.ttl")
    monkeypatch.setattr(mg, "SOURCES_DIR", sink)
    monkeypatch.setattr(mg, "RESEARCH_LOG_PATH", sink / "research_log.jsonl")
    monkeypatch.setattr(mg, "VIEW_JSON_PATH", sink / "view.json")
    monkeypatch.setattr(rs, "CACHE_DIR", sink / "research_cache")
    # Approved recipes and the QuantLib catalogue: redirected both in this
    # process and, through the environment, in the worker subprocesses a test
    # spawns, so the registry a test builds is the one its workers read.
    monkeypatch.setattr(pr, "RECIPES_DIR", sink / "pricing_recipes")
    monkeypatch.setenv("QM_RECIPES_DIR", str(sink / "pricing_recipes"))
    monkeypatch.setattr(qc, "CATALOGUE_DIR", sink / "quantlib_catalogue")
    monkeypatch.setenv("QM_CATALOGUE_DIR", str(sink / "quantlib_catalogue"))
    pe.refresh_recipes()
    # Approved agent lessons change every prompt; a test starts with none.
    monkeypatch.setattr(al, "LESSONS_DIR", sink / "agent_lessons")
    monkeypatch.setenv("QM_LESSONS_DIR", str(sink / "agent_lessons"))

    # The retrieval snapshot is keyed on file mtime, and a tmp file written
    # twice in the same millisecond can look unchanged. Clearing it around each
    # test makes a stale read impossible rather than unlikely.
    mr.reset_cache()
    yield
    mr.reset_cache()
    # Whatever recipes a test approved leave the registry with the test.
    for name in [k for k, v in pe.ADAPTERS.items() if v.get("recipe")]:
        del pe.ADAPTERS[name]


# ---------------------------------------------------------------------------
# The complete floating-leg IRS the analysis pipeline is proven on. These are
# the exact inputs the committed `outputs/irs-complete-20260923` workbook
# carries, so the expected valuation is the one QuantLib, the independent DCF
# arithmetic and a native Excel recalculation have all agreed on.
# ---------------------------------------------------------------------------

SWAP_EXPECTED_NPV = 93416.76682193554

_CURVE_DATES = ["2026-09-23", "2026-10-01", "2027-01-01", "2027-04-01", "2027-07-01",
                "2027-10-01", "2028-01-01", "2028-04-01", "2028-07-01", "2028-10-01"]
_SCHEDULE = _CURVE_DATES[1:]
_DISCOUNT_DFS = [1, 0.9984778719425486, 0.9810046472287257, 0.9639666020607113,
                 0.9468067482176856, 0.9295384342559875, 0.9123550756017664,
                 0.8954415269384896, 0.8786224462679074, 0.861730821810353]
_PROJECTION_DFS = [1, 0.9983870556198783, 0.9798496236137333, 0.9617362171215801,
                   0.9434596854251437, 0.9250372861999967, 0.9066774698543247,
                   0.8885796775738206, 0.8705609245334233, 0.8524469959677035]


def _dated_curve(discount_factors):
    return {"type": "dated_discount_factors", "dates": list(_CURVE_DATES),
            "discount_factors": list(discount_factors), "day_count": "Actual365Fixed",
            "interpolation": "log_linear_discount"}


def make_swap_inputs():
    common = {"notional": 10000000, "day_count": "Actual365Fixed", "calendar": "NullCalendar",
              "payment_convention": "Unadjusted", "schedule": list(_SCHEDULE)}
    return {"valuation_date": "2026-09-23", "settlement_date": "2026-09-25",
            "include_settlement_date_flows": False, "currency": "ZAR",
            "discount_curve": _dated_curve(_DISCOUNT_DFS),
            "legs": [{"type": "fixed", "payer": True, "rate": 0.075, **common},
                     {"type": "floating", "payer": False, "index": "SYNTHETIC_TERM_3M",
                      "index_type": "term", "tenor": "3M", "fixing_days": 2, "fixings": {},
                      "index_convention": "Unadjusted", "end_of_month": False,
                      "spread": 0.0005, "gearing": 1,
                      "forward_curve": _dated_curve(_PROJECTION_DFS), **common}]}


def make_swap_submission(**overrides):
    """A submission whose specification is complete enough to execute every test."""
    from workbook_specification import validate_inputs
    inputs = overrides.pop("inputs", None) or make_swap_inputs()
    spec_overrides = overrides.pop("specification", {})
    adapter = spec_overrides.get("adapter", "fixed_float_irs")
    spec = {"adapter": adapter, "inputs": inputs,
            "input_issues": validate_inputs(adapter, inputs),
            "outputs": {"value": {"sheet": "Valuation", "cell": "B6", "scale": 1}},
            "output_measure": {"currency": "ZAR", "unit": "currency",
                               "quotation_basis": "npv", "sign_convention": "receive_minus_pay"},
            "provenance": {"currency": {"sheet": "Trade", "cell": "B8", "status": "supplied"}}}
    spec.update(spec_overrides)
    submission = {"specification": spec, "workbook_sha256": "0" * 64, "blocked": [],
                  "original_name": "complete_floating_irs.xlsx",
                  "identity_basis": "established",
                  "inferred_model_name": "Fixed/floating interest rate swap (term-index)",
                  "ambiguous_inputs": [], "pricing_blockers": [],
                  "inference": {"decision": {
                      "explanation": "Two-leg fixed/floating swap arithmetic traced from the valuation cell",
                      "evidence": [{"sheet": "Valuation", "cell": "B6", "observation": "Net PV"}]}}}
    submission.update(overrides)
    return submission


@pytest.fixture
def swap_submission():
    return make_swap_submission


# The registered documentation-only adapter: its family has no pricer,
# scenarios, content or structured vocabulary, so every consumer must land in
# its fail-closed branch, never in another family's mathematics.
UNPRICED_ADAPTER = "cds_hazard_rate"
UNPRICED_FAMILY = "credit_default_swap"


def make_unpriced_inputs():
    return {"valuation_date": "2026-09-23", "settlement_date": "2026-09-25", "currency": "ZAR",
            "reference_entity": "SYNTHETIC-CORP", "notional": 10000000,
            "premium_spread": 0.02, "recovery_rate": 0.4,
            "credit_curve": {"dates": ["2026-09-23", "2027-09-23"], "hazard_rates": [0.02, 0.025]},
            "discount_curve": {"type": "flat_continuous", "rate": 0.07, "day_count": "Actual365Fixed"}}


# ---------------------------------------------------------------------------
# The listed-futures option an independent validation report prices in Murex
# (deal 24789173): an American call on an equity future, thirty CRR steps, a
# futures-style premium and Black-76 in place of the last induction step.
# Murex quotes 0.8189 and the Black-76 closed form 0.8178; the framework's
# exact lattice gives the value below, and the independent arithmetic agrees
# with it to machine precision.
# ---------------------------------------------------------------------------

TREE_EXPECTED_VALUE = 0.8187416759
TREE_MUREX_PREMIUM = 0.8189


def make_tree_inputs(**overrides):
    return {"valuation_date": "2018-10-19", "currency": "ZAR", "expiry_date": "2018-12-20",
            "day_count": "Actual365Fixed", "forward": 61.774, "strike": 69.0, "volatility": 0.30,
            "risk_free_rate": 0.06867, "option_type": "call", "exercise_style": "american",
            "steps": 30, "premium_style": "futures_style",
            "terminal_smoothing": "black76_step_n_minus_1", **overrides}


def make_tree_submission(**overrides):
    inputs = overrides.pop("inputs", None) or make_tree_inputs()
    specification = {"adapter": "crr_american_futures",
                     "outputs": {"value": {"sheet": "Inputs", "cell": "B22", "scale": 1}},
                     "output_measure": {"currency": "ZAR", "unit": "currency",
                                        "quotation_basis": "per_unit_futures_style", "sign_convention": "long"},
                     "provenance": {}, **overrides.pop("specification", {})}
    return make_swap_submission(inputs=inputs, specification=specification,
                                original_name="futures_option_tree.xlsx",
                                inferred_model_name="CRR binomial option on futures", **overrides)


# ---------------------------------------------------------------------------
# The worked pricing recipe: an American equity option on QuantLib's CRR
# lattice, cross-checked by finite differences. What the pricer-search agent
# is expected to propose, stated once in the interpreter's own shape.
# ---------------------------------------------------------------------------

def make_recipe(**overrides):
    recipe = {
        "recipe_version": "pricing-recipe.v1", "adapter": "crr_equity_american",
        "label": "CRR binomial American equity option (recipe)",
        "card_label": "Cox-Ross-Rubinstein (CRR) Binomial Options Pricing Model", "model_family_label": "binomial_tree",
        "inputs": {"expiry_date": {"kind": "date"}, "day_count": {"kind": "day_count"}, "spot": {"kind": "price"},
                   "strike": {"kind": "price"}, "volatility": {"kind": "volatility"}, "risk_free_rate": {"kind": "rate"},
                   "dividend_yield": {"kind": "rate"}, "option_type": {"kind": "option_type"}, "steps": {"kind": "steps"}},
        "objects": [{"id": "spot_q", "shape": "SimpleQuote", "args": [{"input": "spot"}]},
                    {"id": "q_ts", "shape": "FlatForward", "args": [{"input": "dividend_yield"}, {"input": "day_count"}]},
                    {"id": "r_ts", "shape": "FlatForward", "args": [{"input": "risk_free_rate"}, {"input": "day_count"}]},
                    {"id": "vol_ts", "shape": "BlackConstantVol", "args": [{"input": "volatility"}, {"input": "day_count"}]},
                    {"id": "process", "shape": "BlackScholesMertonProcess",
                     "args": [{"ref": "spot_q"}, {"ref": "q_ts"}, {"ref": "r_ts"}, {"ref": "vol_ts"}]},
                    {"id": "payoff", "shape": "PlainVanillaPayoff", "args": [{"input": "option_type"}, {"input": "strike"}]},
                    {"id": "exercise", "shape": "AmericanExercise", "args": [{"input": "expiry_date"}]},
                    {"id": "instrument", "shape": "VanillaOption", "args": [{"ref": "payoff"}, {"ref": "exercise"}]},
                    {"id": "engine", "shape": "BinomialVanillaEngine", "args": [{"ref": "process"}, "crr", {"input": "steps"}]}],
        "price": {"instrument": "instrument", "engine": "engine", "result": "NPV"},
        "cross_check": {"object": {"id": "xengine", "shape": "FdBlackScholesVanillaEngine", "args": [{"ref": "process"}, 200, 200]},
                        "numerical_class": "finite_difference"},
        "pure_python": None,
        "quotation": {"unit": "currency", "quotation_basis": "per_unit", "sign_convention": "long"},
        "limitations": ["No discrete dividends; fold them into the spot upstream."],
        "rationale": "A recombining lattice with early exercise on a lognormal spot is QuantLib's binomial vanilla engine.",
    }
    recipe.update(overrides)
    return recipe


def make_recipe_inputs(**overrides):
    return {"valuation_date": "2020-04-20", "currency": "ZAR", "expiry_date": "2021-04-20", "day_count": "Actual365Fixed",
            "spot": 100.0, "strike": 100.0, "volatility": 0.2, "risk_free_rate": 0.05, "dividend_yield": 0.0,
            "option_type": "put", "steps": 200, **overrides}


def proposal_from_recipe(recipe, **extra):
    """The agent-facing shape of a recipe: inputs as a list, each argument as
    exactly one of input, ref or literal - what the structured-output schema
    can express - which `pricer_search` folds back into the interpreter's shape."""
    def arg(a):
        if isinstance(a, dict) and "input" in a: return {"input": a["input"], "ref": None, "literal": None}
        if isinstance(a, dict) and "ref" in a: return {"input": None, "ref": a["ref"], "literal": None}
        return {"input": None, "ref": None, "literal": a}
    def obj(o): return {"id": o["id"], "shape": o["shape"], "args": [arg(a) for a in o["args"]]}
    raw = {**recipe,
           "inputs": [{"name": n, "kind": s["kind"], "description": s.get("description", "")} for n, s in recipe["inputs"].items()],
           "objects": [obj(o) for o in recipe["objects"]],
           "cross_check": {"object": obj(recipe["cross_check"]["object"]), "numerical_class": recipe["cross_check"]["numerical_class"]},
           "card_label": recipe.get("card_label"), "model_family_label": recipe.get("model_family_label")}
    return {"status": "proposed", "recipe": raw, "rationale": recipe["rationale"], "unsupported_features": [],
            "missing_information": [], "catalogue_lookups": ["search_quantlib:binomial"], **extra}


def build_catalogue():
    """Build the QuantLib catalogue in this process into the redirected directory."""
    qc.build()
    return qc.load(build_if_missing=False)


# ---------------------------------------------------------------------------
# Record builders. Every test that needs a model in the graph starts here, so
# "what a valid record looks like" is stated once.
# ---------------------------------------------------------------------------

def make_record(label: str, *, instruments=("EquityOption",),
                parameters=("Volatility",), definition=None,
                not_determined=(), not_applicable=(), sources=None) -> dict:
    """A complete, valid record. Vary one field per test rather than all of them."""
    def items(names, definition_text="one sentence"):
        return [{"local_name": name, "label": name, "definition": definition_text}
                for name in names]

    record = {
        "label": label,
        "definition": definition or f"{label} is a quantitative model used for pricing.",
        "instruments": ms.coerce_value("instruments", items(instruments)),
        "equations": ms.coerce_value("equations", [
            {"local_name": "ModelDynamics", "label": "model dynamics",
             "definition": "the governing equation", "latex": "dS_t = a_t dt + b_t dW_t"}]),
        "inputs": ms.coerce_value("inputs", items(["SpotPrice"])),
        "outputs": ms.coerce_value("outputs", items(["InstrumentValue"])),
        "calibration_parameters": ms.coerce_value("calibration_parameters",
                                                  items(parameters)),
        "assumptions": ms.coerce_value("assumptions", items(["NoArbitrage"])),
        "limitations": ms.coerce_value("limitations", items(["Simplistic"])),
        "sources": ms.coerce_value("sources", sources or [
            {"id": "lit-1", "title": f"The {label} paper", "creators": "An Author",
             "year": 1990, "url": f"https://doi.org/10.1/{ms.local_name(label)}",
             "source_type": "Literature", "source_role": "original",
             "retrieval_date": "2026-09-14"}]),
        "not_determined": list(not_determined),
        "not_applicable": list(not_applicable),
    }
    for field in ("applicability", "methodology", "conventions", "calibration_methodology", "validation_specification"):
        record[field] = items([ms.pascal(field)])
    for field in record["not_determined"] + record["not_applicable"]:
        if field in ms.LIST_FIELDS:
            record[field] = []
    return record


def make_card(label: str, **overrides) -> dict:
    """A card that `ms.validate_card` accepts, stated once.

    `make_record` predates the v2 card contract and deliberately still builds a
    pre-card record, because the graph layer has to keep reading those. A card
    that will survive `save_card` needs two more things from every complete
    field - per-item evidence pointing at a real source, and a positive integer
    step order on the two ordered fields - so building one by hand in each test
    would mean restating the contract in each test.
    """
    card = ms.migrate_card(make_record(label, **overrides))
    source = card["sources"][0]["id"]
    for field in ms.LIST_FIELDS:
        for order, item in enumerate(card.get(field) or [], 1):
            item["evidence_refs"] = [source]
            if field in ("methodology", "calibration_methodology"):
                item["order"] = order
    for field, meta in card["field_status"].items():
        if meta["status"] == "complete":
            meta["reason"] = ""
    return card


@pytest.fixture
def record():
    return make_record


@pytest.fixture
def card_builder():
    return make_card


@pytest.fixture
def populated_graph():
    """Three structurally different models, the same set the rework is proven on.

    Black-Scholes is approved; the other two are drafts. An options model, a
    swap model that is not an option at all, and a local-volatility tree - the
    spread that catches a schema which is secretly an options schema.
    """
    mg.write_record(make_record(
        "Black-Scholes-Merton model", parameters=("Volatility",),
        definition="Closed-form European option pricing under geometric Brownian motion."))
    mg.write_record(make_record(
        "Heston model", parameters=("VolatilityOfVolatility", "MeanReversionSpeed"),
        definition="Stochastic volatility model in which variance follows a CIR process."))
    mg.write_record(make_record(
        "Vanilla interest rate swap", instruments=("InterestRateSwap",),
        parameters=("SwapRate",),
        definition="Discounted cash flow valuation of a fixed-for-floating swap."))
    mg.promote("Black-Scholes-Merton model", "Test Reviewer")
    mr.reset_cache()
    return mg
