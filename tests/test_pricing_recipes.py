"""A recipe is data an agent may write and code it may not.

The interpreter builds exactly what a recipe says from a closed allow-list of
QuantLib shapes, refuses everything else with the reason the agent is told,
prices a candidate once in its own worker slot, and registers a recipe only
after a named reviewer approved it - and only while the file on disk is the
one that was approved.
"""

from __future__ import annotations

import copy
import json
import math

import pytest

import pricing_engine as pe
import pricing_recipes as pr
import quantlib_catalogue as qc
from conftest import build_catalogue, make_recipe, make_recipe_inputs, make_swap_submission
from pricing_engine import price, price_many


def approved(recipe, *, reviewer="A Reviewer", catalogue_key=None):
    record = pr.candidate_record(recipe, submission_id="s-1", model_name="American equity option",
                                 proposed_by={"method": "test"}, requested_by="A Reviewer",
                                 dry_run={"value": 6.0865, "error": None})
    record.update(state="approved", catalogue_key=catalogue_key or pr.catalogue_key(),
                  review={"approved_by": reviewer, "approved_at": "2026-09-25T00:00:00+00:00", "rejected_by": None, "reason": None})
    return record


# ---------------------------------------------------------------------------
# The interpreter.
# ---------------------------------------------------------------------------

def test_a_valid_recipe_prices_in_its_own_slot_with_its_cross_check():
    result = price({"recipe": make_recipe(), "inputs": make_recipe_inputs()})
    assert result["adapter"] == "crr_equity_american"
    assert result["engine"] == "quantlib:BinomialVanillaEngine"
    assert math.isclose(result["value"], 6.0865, abs_tol=5e-4)
    assert result["cross_check"]["numerical_class"] == "finite_difference"
    assert math.isclose(result["cross_check"]["value"], result["value"], rel_tol=1e-3)
    assert result["recipe_sha256"] == pr.recipe_digest(make_recipe())
    assert result["quotation_basis"] == "per_unit" and result["sign_convention"] == "long"


def _hallucinated(r): r["objects"][-1]["shape"] = "MurexSmoothedEngine"
def _literal_date(r): r["objects"][6]["args"] = ["2021-04-20"]
def _same_class_cross(r): r["cross_check"]["object"] = {"id": "x", "shape": "BinomialCRRVanillaEngine", "args": [{"ref": "process"}, 100]}
def _forward_reference(r): r["objects"][0]["args"] = [{"ref": "process"}]
def _hand_written_name(r): r["adapter"] = "black_scholes_merton"
def _wrong_arity(r): r["objects"][-1]["args"] = [{"ref": "process"}, "crr"]
def _unknown_key(r): r["extra_code"] = "import os"
def _reserved_input(r): r["inputs"]["valuation_date"] = {"kind": "date"}
def _not_npv(r): r["price"]["result"] = "delta"
def _bad_quotation(r): r["quotation"]["quotation_basis"] = "percent"
def _kind_mismatch(r): r["objects"][0]["args"] = [{"input": "option_type"}]
def _bad_literal(r): r["objects"][-1]["args"][1] = "murex"


@pytest.mark.parametrize("break_it,marker", [
    (_hallucinated, "Unknown QuantLib shape"), (_literal_date, "cannot be a literal"),
    (_same_class_cross, "different numerical class"), (_forward_reference, "not built before it"),
    (_hand_written_name, "hand-written"), (_wrong_arity, "takes 3 argument"),
    (_unknown_key, "Unknown recipe keys"), (_reserved_input, "not allowed"),
    (_not_npv, "Only NPV"), (_bad_quotation, "quotation must"),
    (_kind_mismatch, "needs kind price"), (_bad_literal, "expected crr"),
])
def test_the_interpreter_refuses_what_it_will_not_build_and_says_why(break_it, marker):
    recipe = make_recipe()
    break_it(recipe)
    with pytest.raises(pr.RecipeError, match=marker):
        pr.validate_recipe(recipe, reserved=pe.HAND_WRITTEN)


def test_a_model_that_fixes_its_option_type_may_write_it_as_a_literal():
    """A call-only digital has no option-type cell; the literal sits in the
    recipe where the reviewer reads it, and the input is no longer required."""
    recipe = make_recipe()
    recipe["objects"][5]["args"] = ["call", {"input": "strike"}]
    del recipe["inputs"]["option_type"]
    pr.validate_recipe(recipe, reserved=pe.HAND_WRITTEN)
    inputs = make_recipe_inputs(); inputs.pop("option_type")
    result = price({"recipe": recipe, "inputs": inputs})
    assert math.isclose(result["value"], 10.4506, abs_tol=2e-2), "an American call without dividends is the European call"
    with pytest.raises(pr.RecipeError, match="expected call, put"):
        recipe["objects"][5]["args"] = ["straddle", {"input": "strike"}]
        pr.validate_recipe(recipe, reserved=pe.HAND_WRITTEN)


def test_a_cash_amount_labelled_as_a_price_satisfies_a_number_argument():
    """A digital's payout is a positive amount the agent naturally declares as
    a price; refusing it where a number is wanted cost a real search its
    attempts. The cross-check may also repeat a listed engine, exactly."""
    recipe = make_recipe(adapter="cash_digital",
                         inputs={**{k: v for k, v in make_recipe()["inputs"].items() if k != "option_type"}, "payout": {"kind": "price"}},
                         objects=[*make_recipe()["objects"][:5],
                                  {"id": "payoff", "shape": "CashOrNothingPayoff", "args": ["call", {"input": "strike"}, {"input": "payout"}]},
                                  {"id": "exercise", "shape": "EuropeanExercise", "args": [{"input": "expiry_date"}]},
                                  {"id": "instrument", "shape": "VanillaOption", "args": [{"ref": "payoff"}, {"ref": "exercise"}]},
                                  {"id": "engine", "shape": "AnalyticEuropeanEngine", "args": [{"ref": "process"}]},
                                  {"id": "grid", "shape": "FdBlackScholesVanillaEngine", "args": [{"ref": "process"}, 200, 400]}],
                         cross_check={"object": {"id": "grid", "shape": "FdBlackScholesVanillaEngine", "args": [{"ref": "process"}, 200, 400]},
                                      "numerical_class": "finite_difference"})
    del recipe["inputs"]["steps"]
    pr.validate_recipe(recipe, reserved=pe.HAND_WRITTEN)
    inputs = make_recipe_inputs(payout=10.0); inputs.pop("option_type"); inputs.pop("steps")
    result = price({"recipe": recipe, "inputs": inputs})
    # 10 * e^{-rT} * N(d2) with S=K=100, r=5%, vol 20%, one year.
    assert math.isclose(result["value"], 10 * math.exp(-0.05) * 0.5 * (1 + math.erf(0.15 / math.sqrt(2))), abs_tol=1e-9)
    assert math.isclose(result["cross_check"]["value"], result["value"], rel_tol=1e-3)
    different = copy.deepcopy(recipe)
    different["cross_check"]["object"]["args"] = [{"ref": "process"}, 50, 50]
    with pytest.raises(pr.RecipeError, match="already used in objects with different content"):
        pr.validate_recipe(different, reserved=pe.HAND_WRITTEN)


def test_an_input_only_the_cross_check_reads_must_be_a_literal():
    """A real search proposed a tree cross-check with a `steps` input for a
    closed-form workbook that stores no step count; every dry run then blocked
    on an input nobody had. The interpreter refuses it with the fix spelled out."""
    recipe = make_recipe(objects=[*make_recipe()["objects"][:8],
                                  {"id": "engine", "shape": "BaroneAdesiWhaleyApproximationEngine", "args": [{"ref": "process"}]}],
                         cross_check={"object": {"id": "tree", "shape": "BinomialCRRVanillaEngine",
                                                 "args": [{"ref": "process"}, {"input": "steps"}]}, "numerical_class": "tree"})
    with pytest.raises(pr.RecipeError, match="steps.*only by the cross_check.*literal"):
        pr.validate_recipe(recipe, reserved=pe.HAND_WRITTEN)
    recipe["cross_check"]["object"]["args"] = [{"ref": "process"}, 200]
    del recipe["inputs"]["steps"]
    pr.validate_recipe(recipe, reserved=pe.HAND_WRITTEN)


def test_a_refused_recipe_fails_its_own_slot_only():
    """One bad candidate in a batch must not cost a good one its dry run."""
    bad = make_recipe(); _hallucinated(bad)
    results = price_many([{"recipe": bad, "inputs": make_recipe_inputs()},
                          {"recipe": make_recipe(), "inputs": make_recipe_inputs()}])
    assert "Unknown QuantLib shape 'MurexSmoothedEngine'" in results[0]["error"]
    assert "value" in results[1]


def test_quantlib_refusals_reach_the_slot_verbatim():
    recipe = make_recipe()
    recipe["objects"][5]["shape"] = "AssetOrNothingPayoff"  # a digital on a lattice that takes vanilla payoffs only
    result = price_many([{"recipe": recipe, "inputs": make_recipe_inputs()}])[0]
    assert result["error"] == "non-plain payoff given"


def test_zero_volatility_is_refused_by_name_where_an_engine_cannot_price_it():
    """QuantLib reports it as 'negative probability' on a lattice, a NaN on the
    analytic barrier and a wrong 0 on the analytic double barrier; the
    interpreter refuses all of them in the same words, and a cross-check that
    cannot price it is recorded as refused beside a primary value that can."""
    lattice = price_many([{"recipe": make_recipe(), "inputs": make_recipe_inputs(volatility=0.0)}])[0]
    assert lattice["error"] == "Zero volatility (volatility): BinomialVanillaEngine cannot price the degenerate diffusion"
    grid_primary = make_recipe(adapter="fd_equity_american",
                               objects=[*make_recipe()["objects"][:8],
                                        {"id": "engine", "shape": "FdBlackScholesVanillaEngine", "args": [{"ref": "process"}, 200, 200]}],
                               inputs={k: v for k, v in make_recipe()["inputs"].items() if k != "steps"},
                               cross_check={"object": {"id": "x", "shape": "BinomialVanillaEngine", "args": [{"ref": "process"}, "crr", 400]},
                                            "numerical_class": "tree"})
    inputs = make_recipe_inputs(volatility=0.0); inputs.pop("steps")
    result = price({"recipe": grid_primary, "inputs": inputs})
    assert math.isfinite(result["value"])
    assert "value" not in result["cross_check"] and "Zero volatility" in result["cross_check"]["error"]


def test_missing_and_mistyped_inputs_block_a_dry_run_by_name():
    inputs = make_recipe_inputs()
    inputs.pop("steps")
    result = price_many([{"recipe": make_recipe(), "inputs": inputs},
                         {"recipe": make_recipe(), "inputs": make_recipe_inputs(steps=1)},
                         {"recipe": make_recipe(), "inputs": make_recipe_inputs(expiry_date="2019-04-20")},
                         {"recipe": make_recipe(), "inputs": make_recipe_inputs(day_count=365)}])
    assert "Missing input: steps" in result[0]["error"]
    assert "steps: integer between 2 and 5000" in result[1]["error"]
    assert "expiry_date: precedes valuation_date" in result[2]["error"]
    assert "day_count: expected Actual365Fixed" in result[3]["error"]


def test_a_failing_cross_check_never_fails_the_recipe_slot():
    """A European-only cross-check engine on an American instrument refuses;
    the primary value stands and the refusal is recorded beside it."""
    recipe = make_recipe(cross_check={"object": {"id": "x", "shape": "AnalyticEuropeanEngine", "args": [{"ref": "process"}]},
                                      "numerical_class": "analytic"})
    result = price({"recipe": recipe, "inputs": make_recipe_inputs()})
    assert math.isclose(result["value"], 6.0865, abs_tol=5e-4)
    assert "value" not in result["cross_check"] and result["cross_check"]["error"]


# ---------------------------------------------------------------------------
# Approval, registration and the file on disk.
# ---------------------------------------------------------------------------

def test_an_approved_recipe_registers_and_prices_like_any_adapter():
    pr.write_approved_recipe(approved(make_recipe()))
    assert pe.refresh_recipes() == []
    entry = pe.ADAPTERS["crr_equity_american"]
    assert entry["family"] == "recipe" and entry["approved_by"] == "A Reviewer"
    assert entry["required"] == ("valuation_date", "currency", *make_recipe()["inputs"])
    assert entry["card_label"] == "Cox-Ross-Rubinstein (CRR) Binomial Options Pricing Model"
    result = price({"adapter": "crr_equity_american", "inputs": make_recipe_inputs()})
    assert math.isclose(result["value"], 6.0865, abs_tol=5e-4)
    from workbook_specification import validate_inputs
    assert validate_inputs("crr_equity_american", make_recipe_inputs()) == []
    assert any(i.startswith("steps:") for i in validate_inputs("crr_equity_american", make_recipe_inputs(steps=30.0)))
    assert "Missing input: steps" in pe.requirements("crr_equity_american", {})


def test_a_tampered_stale_or_colliding_recipe_file_is_skipped_and_named():
    pr.RECIPES_DIR.mkdir(parents=True, exist_ok=True)
    tampered = approved(make_recipe())
    tampered["recipe"]["label"] = "edited after approval"
    (pr.RECIPES_DIR / "crr_equity_american.json").write_text(json.dumps(tampered), encoding="utf-8")
    stale = approved(make_recipe(adapter="stale_recipe"), catalogue_key="1.42+recipe-interpreter.v0")
    (pr.RECIPES_DIR / "stale_recipe.json").write_text(json.dumps(stale), encoding="utf-8")
    colliding = approved(make_recipe(adapter="black_scholes_merton"))
    (pr.RECIPES_DIR / "black_scholes_merton.json").write_text(json.dumps(colliding), encoding="utf-8")
    misnamed = approved(make_recipe(adapter="named_one_way"))
    (pr.RECIPES_DIR / "named_another.json").write_text(json.dumps(misnamed), encoding="utf-8")
    issues = pe.refresh_recipes()
    assert not any(pe.ADAPTERS[a].get("recipe") for a in pe.ADAPTERS)
    assert any("does not match its recorded sha256" in i for i in issues)
    assert any("approved against catalogue" in i for i in issues)
    assert any("hand-written" in i for i in issues)
    assert any("does not match adapter" in i for i in issues)
    # The hand-written adapter is untouched by the collision attempt.
    assert pe.ADAPTERS["black_scholes_merton"]["family"] == "black_scholes"


def test_an_unapproved_record_on_disk_registers_nothing():
    record = approved(make_recipe())
    record["state"] = "candidate"
    pr.write_approved_recipe(record)
    issues = pe.refresh_recipes()
    assert "crr_equity_american" not in pe.ADAPTERS and any("not an approved" in i for i in issues)


# ---------------------------------------------------------------------------
# A recipe adapter through validation and documentation.
# ---------------------------------------------------------------------------

def recipe_submission(recipe=None, **overrides):
    pr.write_approved_recipe(approved(recipe or make_recipe()))
    assert pe.refresh_recipes() == []
    adapter = (recipe or make_recipe())["adapter"]
    return make_swap_submission(inputs=overrides.pop("inputs", None) or make_recipe_inputs(),
                                specification={"adapter": adapter,
                                               "outputs": {"value": {"sheet": "Sheet", "cell": "B1", "scale": 1}},
                                               "output_measure": {"currency": "ZAR", "unit": "currency",
                                                                  "quotation_basis": "per_unit", "sign_convention": "long"},
                                               "provenance": {}},
                                inferred_model_name="American equity option", **overrides)


def test_a_recipe_submission_validates_by_input_kind_and_documents_as_a_recipe():
    from analysis_report import render as render_analysis
    from model_documentation import build_documentation
    from model_validation import RECIPE_TESTS, run_validation
    submission = recipe_submission()
    validation = run_validation(submission)
    tests = {t["id"]: t for t in validation["tests"]}
    assert not validation["counts"].get("failed")
    for test_id in RECIPE_TESTS: assert test_id in tests, test_id
    assert tests["cross_check_repricing"]["status"] == "passed"
    assert tests["cross_check_repricing"]["evidence"]["numerical_class"] == "finite_difference"
    assert tests["zero_volatility_rejected"]["status"] == "passed"
    assert tests["steps_2n"]["status"] == "passed" and tests["strike_up"]["status"] == "passed"
    assert tests["expired_option"]["status"] == "passed"
    assert tests["independent_repricing"]["status"] == "blocked"
    assert "no pure-Python method" in tests["independent_repricing"]["reason"]
    documentation = build_documentation(submission, validation, {})
    assert documentation["content_basis"] == "recipe"
    assert documentation["scope"] == "CRR binomial American equity option (recipe)"
    assert any("Build QuantLib BinomialVanillaEngine" in step for step in documentation["methodology"])
    assert any("approved by A Reviewer" in text for text in documentation["limitations"])
    assert documentation["equations"] == []
    html = render_analysis({"template": "model_validation", "documentation": documentation,
                            "run": {"id": "run-recipe", "validation": validation},
                            "submission": {"specification": submission["specification"], "original_name": "x.xlsx"}})
    assert "Reviewer-approved QuantLib recipe" in html
    assert "quantlib:BinomialVanillaEngine (QuantLib 1.43)" in html


def test_a_recipe_may_borrow_a_pure_python_method_under_its_input_names():
    """An analytic European recipe declared as Black-Scholes-Merton arithmetic
    gets the independent closed form, and the two agree to the policy."""
    from model_validation import run_validation
    recipe = make_recipe(adapter="analytic_equity_european",
                         inputs={k: v for k, v in make_recipe()["inputs"].items() if k != "steps"},
                         objects=[*make_recipe()["objects"][:6],
                                  {"id": "exercise", "shape": "EuropeanExercise", "args": [{"input": "expiry_date"}]},
                                  {"id": "instrument", "shape": "VanillaOption", "args": [{"ref": "payoff"}, {"ref": "exercise"}]},
                                  {"id": "engine", "shape": "AnalyticEuropeanEngine", "args": [{"ref": "process"}]}],
                         cross_check={"object": {"id": "x", "shape": "BinomialCRRVanillaEngine", "args": [{"ref": "process"}, 400]},
                                      "numerical_class": "tree"},
                         pure_python={"method": "option_value", "as_adapter": "black_scholes_merton"})
    validation = run_validation(recipe_submission(recipe))
    tests = {t["id"]: t for t in validation["tests"]}
    assert tests["independent_repricing"]["status"] == "passed"
    assert tests["volatility_up_repricing"]["status"] == "passed"
    assert tests["independent_repricing"]["evidence"]["method"].startswith("Independent closed-form")
    # The tree is the cross-check here, so the base is within its band of it.
    assert tests["cross_check_repricing"]["status"] == "passed"
    assert tests["cross_check_repricing"]["evidence"]["numerical_class"] == "tree"


def test_a_lattice_recipe_converges_to_its_analytic_cross_check():
    from model_validation import run_validation
    recipe = make_recipe(adapter="crr_equity_european",
                         objects=[*make_recipe()["objects"][:6],
                                  {"id": "exercise", "shape": "EuropeanExercise", "args": [{"input": "expiry_date"}]},
                                  {"id": "instrument", "shape": "VanillaOption", "args": [{"ref": "payoff"}, {"ref": "exercise"}]},
                                  {"id": "engine", "shape": "BinomialCRRVanillaEngine", "args": [{"ref": "process"}, {"input": "steps"}]}],
                         cross_check={"object": {"id": "x", "shape": "AnalyticEuropeanEngine", "args": [{"ref": "process"}]},
                                      "numerical_class": "analytic"})
    validation = run_validation(recipe_submission(recipe))
    tests = {t["id"]: t for t in validation["tests"]}
    assert tests["step_convergence"]["status"] == "passed"
    assert list(tests["step_convergence"]["evidence"]["steps"].values()) == [400, 800]
    assert tests["step_convergence"]["evidence"]["analytic"] == pytest.approx(tests["cross_check_repricing"]["actual"])


def test_a_recipe_without_its_pure_python_inputs_blocks_rather_than_guessing():
    from independent_valuation import independent_value
    recipe = make_recipe(pure_python={"method": "option_value", "as_adapter": "black_scholes_merton"})
    pr.write_approved_recipe(approved(recipe)); assert pe.refresh_recipes() == []
    inputs = make_recipe_inputs(); inputs.pop("dividend_yield")
    with pytest.raises(ValueError, match="dividend_yield"):
        independent_value("crr_equity_american", inputs)


# ---------------------------------------------------------------------------
# The widened allow-list: barriers, Asians, American engines, Heston, Bates
# and spreads. Each family is written as the agent would write it, priced in
# the worker, and held against the value QuantLib gives directly and against
# its own cross-check of another numerical class.
# ---------------------------------------------------------------------------

def _bsm_objects(exercise="EuropeanExercise"):
    return [{"id": "spot_q", "shape": "SimpleQuote", "args": [{"input": "spot"}]},
            {"id": "q_ts", "shape": "FlatForward", "args": [{"input": "dividend_yield"}, {"input": "day_count"}]},
            {"id": "r_ts", "shape": "FlatForward", "args": [{"input": "risk_free_rate"}, {"input": "day_count"}]},
            {"id": "vol_ts", "shape": "BlackConstantVol", "args": [{"input": "volatility"}, {"input": "day_count"}]},
            {"id": "process", "shape": "BlackScholesMertonProcess",
             "args": [{"ref": "spot_q"}, {"ref": "q_ts"}, {"ref": "r_ts"}, {"ref": "vol_ts"}]},
            {"id": "payoff", "shape": "PlainVanillaPayoff", "args": [{"input": "option_type"}, {"input": "strike"}]},
            {"id": "exercise", "shape": exercise, "args": [{"input": "expiry_date"}]}]


BSM_INPUTS = {"expiry_date": {"kind": "date"}, "day_count": {"kind": "day_count"}, "spot": {"kind": "price"},
              "strike": {"kind": "price"}, "volatility": {"kind": "volatility"}, "risk_free_rate": {"kind": "rate"},
              "dividend_yield": {"kind": "rate"}, "option_type": {"kind": "option_type"}}
BSM_VALUES = {"valuation_date": "2020-04-20", "currency": "ZAR", "expiry_date": "2021-04-20", "day_count": "Actual365Fixed",
              "spot": 100.0, "strike": 100.0, "volatility": 0.2, "risk_free_rate": 0.05, "dividend_yield": 0.02, "option_type": "call"}
HESTON_INPUTS = {"v0": {"kind": "variance"}, "kappa": {"kind": "model_parameter"}, "theta": {"kind": "variance"},
                 "sigma": {"kind": "model_parameter"}, "rho": {"kind": "correlation"}}
HESTON_VALUES = {"v0": 0.04, "kappa": 1.5, "theta": 0.04, "sigma": 0.3, "rho": -0.7}
HESTON_ARGS = [{"ref": "r_ts"}, {"ref": "q_ts"}, {"ref": "spot_q"}, {"input": "v0"}, {"input": "kappa"}, {"input": "theta"},
               {"input": "sigma"}, {"input": "rho"}]


def _cross(shape, numerical_class, *literals, on="process"):
    return {"object": {"id": "xengine", "shape": shape, "args": [{"ref": on}, *literals]}, "numerical_class": numerical_class}


def _barrier():
    return make_recipe(adapter="barrier_equity_option", label="Single-barrier equity option (recipe)",
                       inputs={**BSM_INPUTS, "barrier_type": {"kind": "barrier_type"}, "barrier": {"kind": "price"},
                               "rebate": {"kind": "number"}},
                       objects=[*_bsm_objects(),
                                {"id": "instrument", "shape": "BarrierOption",
                                 "args": [{"input": "barrier_type"}, {"input": "barrier"}, {"input": "rebate"}, {"ref": "payoff"}, {"ref": "exercise"}]},
                                {"id": "engine", "shape": "AnalyticBarrierEngine", "args": [{"ref": "process"}]}],
                       cross_check=_cross("FdBlackScholesBarrierEngine", "finite_difference", 400, 800))


def _double_barrier():
    return make_recipe(adapter="double_barrier_knock_out", label="Double knock-out equity option (recipe)",
                       inputs={**BSM_INPUTS, "lower_barrier": {"kind": "price"}, "upper_barrier": {"kind": "price"}},
                       objects=[*_bsm_objects(),
                                {"id": "instrument", "shape": "DoubleBarrierOption",
                                 "args": ["knock_out", {"input": "lower_barrier"}, {"input": "upper_barrier"}, 0, {"ref": "payoff"}, {"ref": "exercise"}]},
                                {"id": "engine", "shape": "AnalyticDoubleBarrierEngine", "args": [{"ref": "process"}]}],
                       cross_check=_cross("BinomialDoubleBarrierEngine", "tree", "crr", 800))


def _asian():
    return make_recipe(adapter="arithmetic_asian_tw", label="Arithmetic Asian option, Turnbull-Wakeman (recipe)",
                       inputs={**BSM_INPUTS, "fixing_dates": {"kind": "dates"}},
                       objects=[*_bsm_objects(),
                                {"id": "instrument", "shape": "DiscreteAveragingAsianOption",
                                 "args": ["arithmetic", 0, 0, {"input": "fixing_dates"}, {"ref": "payoff"}, {"ref": "exercise"}]},
                                {"id": "engine", "shape": "TurnbullWakemanAsianEngine", "args": [{"ref": "process"}]}],
                       cross_check=_cross("ChoiAsianEngine", "numerical_integration"))


def _american():
    return make_recipe(adapter="american_equity_qdfp", label="American equity option, QD fixed point (recipe)",
                       inputs=dict(BSM_INPUTS),
                       objects=[*_bsm_objects("AmericanExercise"),
                                {"id": "instrument", "shape": "VanillaOption", "args": [{"ref": "payoff"}, {"ref": "exercise"}]},
                                {"id": "engine", "shape": "QdFpAmericanEngine", "args": [{"ref": "process"}]}],
                       cross_check=_cross("FdBlackScholesVanillaEngine", "finite_difference", 400, 400))


def _heston():
    return make_recipe(adapter="heston_european", label="Heston European option (recipe)",
                       inputs={k: v for k, v in {**BSM_INPUTS, **HESTON_INPUTS}.items() if k != "volatility"},
                       objects=[*[o for o in _bsm_objects() if o["id"] not in ("vol_ts", "process")],
                                {"id": "heston_process", "shape": "HestonProcess", "args": copy.deepcopy(HESTON_ARGS)},
                                {"id": "model", "shape": "HestonModel", "args": [{"ref": "heston_process"}]},
                                {"id": "instrument", "shape": "VanillaOption", "args": [{"ref": "payoff"}, {"ref": "exercise"}]},
                                {"id": "engine", "shape": "AnalyticHestonEngine", "args": [{"ref": "model"}]}],
                       cross_check=_cross("FdHestonVanillaEngine", "finite_difference", 100, 200, 100, on="model"))


def _bates():
    jumps = {"jump_intensity": {"kind": "model_parameter"}, "jump_mean": {"kind": "number"}, "jump_volatility": {"kind": "model_parameter"}}
    return make_recipe(adapter="bates_european", label="Bates European option (recipe)",
                       inputs={k: v for k, v in {**BSM_INPUTS, **HESTON_INPUTS, **jumps}.items() if k != "volatility"},
                       objects=[*[o for o in _bsm_objects() if o["id"] not in ("vol_ts", "process")],
                                {"id": "bates_process", "shape": "BatesProcess",
                                 "args": [*copy.deepcopy(HESTON_ARGS), {"input": "jump_intensity"}, {"input": "jump_mean"}, {"input": "jump_volatility"}]},
                                {"id": "model", "shape": "BatesModel", "args": [{"ref": "bates_process"}]},
                                {"id": "instrument", "shape": "VanillaOption", "args": [{"ref": "payoff"}, {"ref": "exercise"}]},
                                {"id": "engine", "shape": "BatesEngine", "args": [{"ref": "model"}]}],
                       cross_check=_cross("FdBatesVanillaEngine", "finite_difference", 100, 200, 100, on="model"))


def _spread():
    legs = {f"{k}_{n}": {"kind": kind} for n in ("first", "second") for k, kind in (("forward", "price"), ("volatility", "volatility"))}
    return make_recipe(adapter="kirk_futures_spread", label="Kirk spread option on two futures (recipe)",
                       inputs={"expiry_date": {"kind": "date"}, "day_count": {"kind": "day_count"}, "strike": {"kind": "price"},
                               "risk_free_rate": {"kind": "rate"}, "correlation": {"kind": "correlation"}, "option_type": {"kind": "option_type"}, **legs},
                       objects=[{"id": "r_ts", "shape": "FlatForward", "args": [{"input": "risk_free_rate"}, {"input": "day_count"}]},
                                *[o for n in ("first", "second") for o in (
                                    {"id": f"f_{n}", "shape": "SimpleQuote", "args": [{"input": f"forward_{n}"}]},
                                    {"id": f"vol_{n}", "shape": "BlackConstantVol", "args": [{"input": f"volatility_{n}"}, {"input": "day_count"}]},
                                    {"id": f"process_{n}", "shape": "BlackProcess", "args": [{"ref": f"f_{n}"}, {"ref": "r_ts"}, {"ref": f"vol_{n}"}]})],
                                {"id": "payoff", "shape": "PlainVanillaPayoff", "args": [{"input": "option_type"}, {"input": "strike"}]},
                                {"id": "spread_payoff", "shape": "SpreadBasketPayoff", "args": [{"ref": "payoff"}]},
                                {"id": "exercise", "shape": "EuropeanExercise", "args": [{"input": "expiry_date"}]},
                                {"id": "instrument", "shape": "BasketOption", "args": [{"ref": "spread_payoff"}, {"ref": "exercise"}]},
                                {"id": "engine", "shape": "KirkEngine",
                                 "args": [{"ref": "process_first"}, {"ref": "process_second"}, {"input": "correlation"}]}],
                       cross_check={"object": {"id": "xengine", "shape": "ChoiBasketEngine",
                                               "args": [{"ref": "process_first"}, {"ref": "process_second"}, {"input": "correlation"}]},
                                    "numerical_class": "numerical_integration"})


FIXINGS = [f"2020-{m:02d}-20" for m in range(5, 13)] + [f"2021-{m:02d}-20" for m in range(1, 5)]
# (recipe, inputs, QuantLib's value built directly, engine, cross-check class)
FAMILIES = {
    "barrier": (_barrier, {**BSM_VALUES, "barrier_type": "Down-and-Out", "barrier": 90.0, "rebate": 0.0}, 7.586954, "finite_difference"),
    "double_barrier": (_double_barrier, {**BSM_VALUES, "lower_barrier": 80.0, "upper_barrier": 130.0}, 3.057851, "tree"),
    "asian": (_asian, {**BSM_VALUES, "fixing_dates": FIXINGS}, 5.542624, "numerical_integration"),
    "american": (_american, {**BSM_VALUES, "option_type": "put"}, 6.660684, "finite_difference"),
    "heston": (_heston, {**{k: v for k, v in BSM_VALUES.items() if k != "volatility"}, **HESTON_VALUES}, 9.011278, "finite_difference"),
    "bates": (_bates, {**{k: v for k, v in BSM_VALUES.items() if k != "volatility"}, **HESTON_VALUES,
                       "jump_intensity": 0.1, "jump_mean": -0.05, "jump_volatility": 0.1}, 9.126588, "finite_difference"),
    "spread": (_spread, {"valuation_date": "2020-04-20", "currency": "ZAR", "expiry_date": "2021-04-20", "day_count": "Actual365Fixed",
                         "strike": 5.0, "risk_free_rate": 0.05, "correlation": 0.6, "option_type": "call",
                         "forward_first": 110.0, "volatility_first": 0.3, "forward_second": 100.0, "volatility_second": 0.25},
               12.602871, "numerical_integration"),
}


def test_every_new_family_prices_as_quantlib_does_and_agrees_with_its_cross_check():
    from model_validation import RECIPE_CROSS_CHECK_BAND
    for build, _, _, _ in FAMILIES.values(): pr.validate_recipe(build(), reserved=pe.HAND_WRITTEN)
    results = price_many([{"recipe": build(), "inputs": inputs} for build, inputs, _, _ in FAMILIES.values()])
    for (family, (_, _, expected, cross_class)), result in zip(FAMILIES.items(), results):
        assert "error" not in result, (family, result)
        assert result["value"] == pytest.approx(expected, rel=1e-6), family
        cross = result["cross_check"]
        assert cross["numerical_class"] == cross_class and "value" in cross, (family, cross)
        assert abs(result["value"] - cross["value"]) / abs(cross["value"]) <= RECIPE_CROSS_CHECK_BAND["relative"], (family, cross)


def test_the_new_families_refuse_what_quantlib_would_misprice_or_misreport():
    """Zero volatility on the analytic double barrier returns 0 in QuantLib
    (the true value is about 2.90); a knocked-out spot and an American
    exercise on a European-only engine come back as QuantLib's own words."""
    double, double_inputs, _, _ = FAMILIES["double_barrier"]
    barrier, barrier_inputs, _, _ = FAMILIES["barrier"]
    american_barrier = barrier()
    american_barrier["objects"][6]["shape"] = "AmericanExercise"
    results = price_many([{"recipe": double(), "inputs": {**double_inputs, "volatility": 0.0}},
                          {"recipe": barrier(), "inputs": {**barrier_inputs, "spot": 89.0}},
                          {"recipe": american_barrier, "inputs": barrier_inputs}])
    assert results[0]["error"].startswith("Zero volatility (volatility): AnalyticDoubleBarrierEngine")
    assert results[1]["error"] == "barrier touched"
    assert results[2]["error"] == "only european style option are supported"


def test_choice_count_and_model_parameter_kinds():
    barrier = pr.KINDS["barrier_type"]
    for spelling in ("Down-and-Out", "DownOut", "down_out", "DOWN OUT"): assert barrier.check(spelling) is None, spelling
    for wrong in ("DO", "sideways", 1): assert barrier.check(wrong), wrong
    assert pr.KINDS["double_barrier_type"].check("Knock-Out") is None and pr.KINDS["average_type"].check("Arithmetic") is None
    assert pr.KINDS["count"].check(3.0) is None and pr.KINDS["count"].check(2.5) and pr.KINDS["count"].check(-1)
    assert pr.KINDS["correlation"].check(-1) is None and pr.KINDS["correlation"].check(1.2)
    assert pr.KINDS["variance"].check(0.04) is None and "percentage" in pr.KINDS["variance"].check(30)
    assert pr.KINDS["model_parameter"].check(0) and pr.KINDS["model_parameter"].check(1.5) is None
    # A kind the contract fixes may be a literal; a model parameter the workbook stores may not.
    recipe = _heston(); recipe["objects"][5]["args"][4] = 1.5  # kappa on HestonProcess
    with pytest.raises(pr.RecipeError, match="cannot be a literal"):
        pr.validate_recipe(recipe, reserved=pe.HAND_WRITTEN)


def test_a_barrier_recipe_runs_the_validation_catalogue_without_a_failure():
    from model_validation import run_validation
    build, inputs, expected, _ = FAMILIES["barrier"]
    validation = run_validation(recipe_submission(build(), inputs={**inputs, "barrier_type": "down_out"}))
    tests = {t["id"]: t for t in validation["tests"]}
    assert not validation["counts"].get("failed"), [t for t in validation["tests"] if t["status"] == "failed"]
    assert tests["base_valuation"]["actual"] == pytest.approx(expected, rel=1e-6)
    assert tests["cross_check_repricing"]["status"] == "passed"
    assert tests["zero_volatility_rejected"]["status"] == "passed"
    assert tests["barrier_up"]["status"] == "passed" and tests["expired_option"]["status"] == "passed"


def test_a_heston_recipe_runs_the_validation_catalogue_without_a_failure():
    from model_validation import run_validation
    build, inputs, expected, _ = FAMILIES["heston"]
    validation = run_validation(recipe_submission(build(), inputs=inputs))
    tests = {t["id"]: t for t in validation["tests"]}
    assert not validation["counts"].get("failed"), [t for t in validation["tests"] if t["status"] == "failed"]
    assert tests["base_valuation"]["actual"] == pytest.approx(expected, rel=1e-6)
    assert tests["cross_check_repricing"]["status"] == "passed"
    assert tests["risk_free_rate_negative"]["status"] == "passed"


def test_a_recipe_approved_by_the_previous_interpreter_still_registers():
    """v3 only added kinds and shapes: a v2 approval builds the same objects
    from the same inputs, so it stands; an older interpreter's does not."""
    pr.write_approved_recipe(approved(make_recipe(), catalogue_key="1.43+recipe-interpreter.v2"))
    assert pe.refresh_recipes() == [] and pe.ADAPTERS["crr_equity_american"]["recipe"]
    pr.write_approved_recipe(approved(make_recipe(), catalogue_key="1.43+recipe-interpreter.v1"))
    assert any("approved against catalogue" in i for i in pe.refresh_recipes())


# ---------------------------------------------------------------------------
# The catalogue.
# ---------------------------------------------------------------------------

def test_the_catalogue_lists_every_shape_and_names_the_gaps():
    catalogue = build_catalogue()
    available = {e["name"] for e in catalogue["entries"] if e["available"]}
    assert available == set(pr.SHAPES)
    gaps = [e for e in catalogue["entries"] if not e["available"]]
    assert gaps and all(e["reason"] for e in gaps)
    assert any(e["name"].startswith("MC") for e in gaps), "Monte Carlo engines are visible as gaps, never as shapes"
    top = qc.search(catalogue, "american binomial tree", 3)
    assert all(t["available"] and t["shape"]["numerical_class"] == "tree" for t in top)
    assert qc.describe(catalogue, "BinomialVanillaEngine")["shape"]["args"] == ["process", "tree_name", "steps"]
    assert qc.describe(catalogue, "NoSuchEngine") is None
    summary = qc.summary(catalogue)
    assert summary["key"] == pr.catalogue_key() and "steps" in summary["kinds"]


def test_the_catalogue_refuses_another_interpreters_file():
    path = qc.catalogue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"key": "1.42+recipe-interpreter.v0", "entries": []}), encoding="utf-8")
    with pytest.raises(qc.CatalogueUnavailable, match="not the current"):
        qc.load(build_if_missing=False)
    path.unlink()
    with pytest.raises(qc.CatalogueUnavailable, match="No catalogue"):
        qc.load(build_if_missing=False)
