"""The framework's own sensitivities: what it plans, what it costs, and what
it refuses.

A sensitivity is a central finite difference of the framework's own pricer at
two step sizes. Those bumps are planned once, for every measure the framework
defines, and priced in the run's own batch beside its scenarios - they are not
scenarios themselves, and these tests hold both halves of that: the pricing
costs no extra worker call, and nothing about the scenario inventory moves.
"""

from __future__ import annotations

import pytest

import model_validation as mv
from test_workbook_scenarios import BSM, option_submission, workbook

# What _option_scenarios builds for the BSM fixture, against the limit of 12
# the workbook recalculation is capped at. A bump that leaked in here would
# push one scenario past that cap and silently open a gap.
BSM_SCENARIOS = {"at_expiry", "base", "dividend_yield_down", "dividend_yield_up", "negative_rates", "option_type_put",
                 "risk_free_rate_down", "risk_free_rate_up", "spot_down", "spot_up", "volatility_down",
                 "volatility_up", "zero_volatility"}


FORWARD = {"valuation_date": "2026-10-12", "expiry_date": "2027-04-16", "delivery_date": "2027-04-16",
           "day_count": "Actual365Fixed", "currency": "ZAR", "forward": 105.0, "strike": 100.0,
           "volatility": 0.2, "discount_factor": 0.965, "option_type": "call"}


def sensitivities(validation):
    return {t["id"]: t for t in validation["tests"] if t["category"] == "sensitivity"}


def rendered(submission, validation):
    """The report's own HTML, through the renderer a run actually uses."""
    from analysis_report import render
    from model_documentation import build_documentation
    return render({"template": "model_validation",
                   "documentation": build_documentation(submission, validation),
                   "run": {"id": "r", "validation": validation},
                   "submission": {"specification": submission["specification"],
                                  "original_name": submission["original_name"],
                                  "layout": submission.get("layout")}})


def profile_rows(html):
    """The sensitivity profile's rows as plain text, header excluded."""
    import re
    section = html.split("Sensitivities</h2>", 1)
    assert len(section) == 2, "the report has no sensitivity profile"
    body = section[1].split("</table>", 1)[0]
    return [[re.sub("<[^>]+>", "", cell) for cell in re.findall(r"<t[hd]>(.*?)</t[hd]>", row, re.S)]
            for row in re.findall(r"<tr>(.*?)</tr>", body, re.S)][1:]


def test_every_measure_a_closed_form_option_has_an_input_for_is_planned():
    """A vanilla BSM option moves in a spot, a volatility, a rate, a yield and
    the valuation date, so each of those measures is planned off the input it
    is the derivative in. The three discount-factor sensitivities belong to
    other adapters of the family and are refused by name."""
    jobs, refused = mv.bump_jobs(BSM)
    assert {job["measure"]: job["input"] for job in jobs} == {
        "delta": "spot", "gamma": "spot", "vega": "volatility", "rho": "risk_free_rate",
        "dividend_rho": "dividend_yield", "theta": "valuation_date"}
    assert set(refused) == {"rho_foreign", "domestic_discount_sensitivity", "foreign_discount_sensitivity",
                            "discount_factor_sensitivity"}
    assert all(len(job["trials"]) == 4 for job in jobs)
    # Gamma takes the coarser step: a second difference divides by h squared,
    # so the step that suits a first difference leaves it lost in rounding.
    steps = {job["measure"]: job["step"] for job in jobs}
    assert steps["gamma"] > steps["delta"]
    assert steps["theta"] == (pytest.approx(1 / 365), pytest.approx(2 / 365))


def test_a_measure_the_model_has_no_input_for_is_refused_with_its_reason():
    """black_forward holds a forward and a discount factor, so it has no rate
    to move for rho and no date that does not already embed today for theta.
    Both are refused by name, never silently dropped."""
    jobs, refused = mv.bump_jobs(FORWARD)
    assert {job["measure"] for job in jobs} == {"delta", "gamma", "vega", "discount_factor_sensitivity"}
    assert "no definition of rho for this model" in refused["rho"]
    assert "discount_factor" in refused["theta"]


def test_the_sensitivity_bumps_cost_no_extra_pricing_call(monkeypatch):
    """price_many spawns a worker per call, so a second call would pay a whole
    interpreter and QuantLib import for arithmetic the run is already doing.
    Every bump rides in the scenarios' own batch."""
    real, calls = mv.price_many, []
    monkeypatch.setattr(mv, "price_many", lambda requests, **kw: (calls.append(len(requests)), real(requests, **kw))[1])
    validation = mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True)
    assert len(calls) == 1, calls
    # Thirteen scenarios, and four trials for each of the six measures a BSM
    # option has an input for.
    assert calls[0] == len(validation["scenarios"]) + 4 * 6


# ---------------------------------------------------------------------------
# A closed-form option: the framework's own derivative, judged.
# ---------------------------------------------------------------------------

def test_a_closed_form_option_holds_its_own_derivative_against_its_closed_form():
    """Where the framework's pricer IS the closed form, its own finite
    difference must reproduce the closed-form derivative - so this is a
    verdict, not a recorded size. Every measure the model has an input for
    gets one, and the workbook's own figures stay beside them."""
    validation = mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True)
    tests = sensitivities(validation)
    assert set(tests) == {"sensitivity_coverage", "workbook_delta", "workbook_gamma", "workbook_vega",
                          "delta_central", "gamma_central", "vega_central", "rho_central", "theta_central",
                          "dividend_rho_central"}
    for test_id, test in tests.items():
        assert test["status"] == "passed", (test_id, test["reason"])
    for measure in ("delta", "gamma", "vega", "rho", "theta", "dividend_rho"):
        evidence = tests[measure + "_central"]["evidence"]
        assert evidence["closed_form"] == pytest.approx(evidence["framework_per_unit"], rel=1e-6), measure
        assert evidence["policy"]["id"] == "framework-sensitivity.v1"
        assert evidence["materiality_band"] == "negligible", measure
        assert evidence["agreement"] == "within the policy band", measure
    assert validation["state"] == "completed"


def test_a_pass_says_which_of_the_two_claims_it_earned():
    """A difference inside the policy band verifies the derivative to the
    policy. A difference inside only the step's own uncertainty agreed as
    closely as the step can resolve - true, and weaker. Theta is taken over a
    whole day because dates are integers, so on a short-dated option it earns
    the second claim, and the test says so rather than implying the first.
    """
    short = option_submission(expiry_date="2026-10-22", volatility=0.15, strike=BSM["spot"] / 0.95)
    theta = sensitivities(mv.run_validation(short))["theta_central"]
    assert theta["status"] == "passed"
    assert theta["evidence"]["agreement"] == "within the finite difference's own resolution"
    assert "does not resolve it more finely" in theta["reason"]
    assert theta["evidence"]["finite_difference_uncertainty"] > abs(theta["evidence"]["difference"])


def test_a_measure_the_model_cannot_form_is_reported_not_applicable_not_omitted():
    """A reader of any option report looks for delta, gamma, vega, rho and
    theta. black_forward has no rate and holds a discount factor, so two of
    the five cannot exist - and are said not to, rather than leaving the
    reader to notice their absence. The adapter-specific rest stay silent."""
    from conftest import make_swap_submission
    submission = make_swap_submission(
        inputs=FORWARD, specification={"adapter": "black_forward", "outputs": {}},
        original_name="forward_black.xlsx", inferred_model_name="Black forward option")
    tests = sensitivities(mv.run_validation(submission))
    assert tests["rho_central"]["status"] == "not_applicable"
    assert "does not form rho for this model" in tests["rho_central"]["reason"]
    assert tests["theta_central"]["status"] == "not_applicable"
    assert "discount_factor" in tests["theta_central"]["reason"]
    assert tests["discount_factor_sensitivity_central"]["status"] == "passed"
    # Not mentioned at all: an FX factor sensitivity on a forward option is not
    # a gap a reader is looking for.
    assert "domestic_discount_sensitivity_central" not in tests
    assert "dividend_rho_central" not in tests


def test_a_wrong_derivative_is_failed_and_the_band_does_not_swallow_it(monkeypatch):
    """The policy has to be able to fail. A pricer whose bumped values are off
    by a tenth of a percent gives a delta that is wrong in the third figure;
    neither the band nor the finite difference's own uncertainty may absorb
    that."""
    real = mv.price_many
    def skewed(requests, **kw):
        priced = real(requests, **kw)
        # Only the bumps are skewed: the scenarios come first in the batch, so
        # the base valuation and every invariant stay exactly as they were.
        return [dict(r, value=r["value"] * (1 + 1e-3)) if i >= 13 and "value" in r else r
                for i, r in enumerate(priced)]
    monkeypatch.setattr(mv, "price_many", skewed)
    tests = sensitivities(mv.run_validation(option_submission()))
    assert tests["delta_central"]["status"] == "failed"
    assert "beyond the policy" in tests["delta_central"]["reason"]
    assert "uncertainty" in tests["delta_central"]["reason"]


# ---------------------------------------------------------------------------
# What is said when the workbook had no sensitivity of its own.
# ---------------------------------------------------------------------------

VALUE_ONLY = {"value": {"sheet": "Pricing", "cell": "B25", "scale": 1}}


def test_a_workbook_with_no_greek_cell_is_said_to_have_none_and_opens_no_gap():
    """Most submissions price only a premium, and a workbook is not defective
    for that. So the framework's own sensitivities are computed and reported
    either way, and the fact that there was nothing of the workbook's to
    compare is stated - but it opens no gap, because 'not settled' would flip
    every such run to partial and put a finding on it for a non-problem.
    """
    from assessment import assess, register
    from model_documentation import workbook_evidence
    validation = mv.run_validation(option_submission(outputs=VALUE_ONLY), execute_excel=workbook(),
                                   workbook_scenarios=True)
    coverage = sensitivities(validation)["sensitivity_coverage"]
    assert coverage["status"] == "not_applicable"
    assert "maps no sensitivity output, only its value at Pricing!B25" in coverage["reason"]
    assert "reported in full" in coverage["reason"]
    # The framework's own sensitivities are there regardless.
    assert {"delta_central", "gamma_central", "vega_central"} <= set(sensitivities(validation))
    # And the report says so in prose, so a reader can tell this run from one
    # whose sensitivities agreed.
    assert "map no sensitivity output of its own" in workbook_evidence(validation)
    # No gap, and the run is still complete.
    assert validation["state"] == "completed"
    gaps = register(option_submission(outputs=VALUE_ONLY), validation, {})
    assert not [g for g in gaps if "sensitivity" in str(g).lower()], gaps
    assert assess(option_submission(outputs=VALUE_ONLY), validation, {})["state"] != "withheld"


def test_a_workbook_that_does_map_greeks_records_what_became_of_each():
    validation = mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True)
    coverage = sensitivities(validation)["sensitivity_coverage"]
    assert coverage["status"] == "passed" and coverage["actual"] == "3 of 3"
    assert coverage["reason"] == "delta: passed; gamma: passed; vega: passed"
    assert coverage["evidence"]["mapped"] == "delta, gamma and vega"


def test_the_validation_method_still_names_the_sensitivities_when_there_are_many():
    """The id list used to vanish silently once a category had more than four
    non-blocked tests, which read as though it had nothing worth naming. A
    full option run now has ten."""
    from model_documentation import validation_method
    text = validation_method(mv.run_validation(option_submission(), execute_excel=workbook(),
                                               workbook_scenarios=True))
    assert "sensitivities (" in text
    assert "delta_central" in text and "and 4 more" in text


# ---------------------------------------------------------------------------
# A recipe: a profile with no verdict, because there is nothing to judge
# against, and no Greek name it has not earned.
# ---------------------------------------------------------------------------

def recipe_run():
    """The suite's own approved recipe - a CRR American equity option on
    QuantLib's binomial engine, cross-checked by a finite-difference one. The
    repo's approved recipes are deliberately not loaded under test (conftest
    redirects the recipe directory), so a recipe test approves its own."""
    import pricing_engine as pe
    import pricing_recipes as pr
    from conftest import make_recipe, make_recipe_inputs, make_swap_submission
    record = pr.candidate_record(make_recipe(), submission_id="s-1", model_name="American equity option",
                                 proposed_by={"method": "test"}, requested_by="A Reviewer",
                                 dry_run={"value": 6.0865, "error": None})
    record.update(state="approved", catalogue_key=pr.catalogue_key(),
                  review={"approved_by": "A Reviewer", "approved_at": "2026-09-25T00:00:00+00:00",
                          "rejected_by": None, "reason": None})
    pr.write_approved_recipe(record)
    pe.refresh_recipes()
    return mv.run_validation(make_swap_submission(
        inputs=make_recipe_inputs(), specification={"adapter": "crr_equity_american", "outputs": {}},
        original_name="recipe.xlsx", inferred_model_name="CRR American equity option"))


def test_a_recipe_reports_a_sensitivity_for_every_input_it_moves():
    """A recipe is bumped by the kind of its inputs, so every price, rate and
    volatility input yields one. None of them is judged: a recipe has no
    closed form in this framework, so there is no derivative to hold them
    against - only the cross-check engine's own estimate of the same
    difference, which is recorded beside each."""
    tests = sensitivities(recipe_run())
    assert set(tests) == {"sensitivity_coverage", "spot_sensitivity", "strike_sensitivity",
                          "volatility_sensitivity", "risk_free_rate_sensitivity",
                          "dividend_yield_sensitivity"}, tests.keys()
    for name in ("spot", "strike", "volatility", "risk_free_rate", "dividend_yield"):
        test = tests[name + "_sensitivity"]
        assert test["status"] == "passed", (name, test["reason"])
        assert "never judged" in test["reason"]
        assert "policy" not in test["evidence"], name
        assert test["evidence"]["cross_check_engine"]
        assert "neither figure is a verdict" in test["evidence"]["note"]


def test_a_recipe_does_not_call_a_dual_delta_a_delta():
    """The `price` kind covers a strike as readily as an underlying, so a
    difference over strike_up/strike_down is a dual delta. Naming it delta
    would be a quiet lie about what was measured, so a recipe's sensitivity is
    named by its input and carries a Greek name only where the name earns it.
    """
    tests = sensitivities(recipe_run())
    assert tests["spot_sensitivity"]["evidence"]["measure"] == "delta"
    assert tests["volatility_sensitivity"]["evidence"]["measure"] == "vega"
    assert tests["risk_free_rate_sensitivity"]["evidence"]["measure"] == "rho"
    strike = tests["strike_sensitivity"]
    assert strike["evidence"]["measure"] is None
    assert "No standard Greek corresponds to strike" in strike["reason"]
    assert "not a delta" in strike["reason"]
    # Only the underlying gets a curvature: a second difference in the strike
    # is not a gamma either.
    assert "second_difference" in tests["spot_sensitivity"]["evidence"]
    assert "second_difference" not in strike["evidence"]


def test_a_recipe_sensitivity_records_how_far_the_two_engines_disagree():
    """The cross-check engine is a finite-difference grid in the spot, so it
    resolves that direction far better than the rate or volatility ones. The
    band says how large the disagreement is without calling either engine
    wrong - which is the whole reason a recipe's sensitivities are recorded
    rather than judged."""
    tests = sensitivities(recipe_run())
    spot = tests["spot_sensitivity"]["evidence"]
    rate = tests["risk_free_rate_sensitivity"]["evidence"]
    def relative(e):
        return abs(e["cross_check_difference"]) / abs(e["framework_per_unit"])
    # Both engines are discretised, so neither estimate is exact; what the
    # evidence has to show is how far apart they are, and that the spot - the
    # direction the cross-check engine's grid is built in - is where they
    # agree best.
    assert relative(spot) < relative(rate)
    assert spot["cross_check_per_unit"] == pytest.approx(spot["framework_per_unit"], rel=1e-2)
    for name in ("spot", "risk_free_rate"):
        assert tests[name + "_sensitivity"]["evidence"]["materiality_band"] in (
            "negligible", "minor", "material", "severe")


# ---------------------------------------------------------------------------
# A swap: how its DV01 itself moves, against an exact reference.
# ---------------------------------------------------------------------------

def test_a_swap_reports_how_each_curve_dv01_itself_moves():
    """The DV01s use only (up - down)/2 and never the base, so the curvature
    those same two scenarios sit on is free. For the discount curve there is
    an exact reference: a parallel shift of a continuously compounded zero
    curve multiplies every discount factor by exp(-shift * tau), so the value
    is sum(pv_i exp(-shift tau_i)) and its second derivative is
    sum(tau_i^2 pv_i). The measured figure is held against it."""
    from conftest import make_swap_submission
    tests = sensitivities(mv.run_validation(make_swap_submission()))
    discount = tests["discount_convexity"]
    assert discount["status"] == "passed"
    exact = discount["evidence"]["exact_reference"]
    assert discount["evidence"]["framework_per_unit"] == pytest.approx(exact, rel=1e-5)
    assert discount["evidence"]["materiality_band"] == "negligible"
    assert discount["evidence"]["unit"].endswith("/bp^2")
    assert "not a risk limit" in discount["evidence"]["note"]
    # A projection shift moves forecast rates rather than discounting, so it
    # has no such closed form and is reported without one.
    assert "exact_reference" not in tests["projection_convexity"]["evidence"]
    assert tests["projection_convexity"]["status"] == "passed"
    # The DV01s beside them are untouched.
    assert tests["discount_sensitivity"]["status"] == "passed"


def test_a_swap_with_no_floating_leg_has_no_projection_convexity():
    """Mirrors the projection DV01's own not-applicable branch rather than
    inventing a second way of saying the same thing."""
    from conftest import make_swap_inputs, make_swap_submission
    inputs = make_swap_inputs()
    # fixed_leg_pv takes exactly one fixed leg, so it is the adapter that
    # genuinely has no projection curve - a fixed_float_irs stripped of its
    # floating leg is simply an invalid trade and blocks the whole catalogue.
    inputs["legs"] = [leg for leg in inputs["legs"] if leg["type"] == "fixed"]
    tests = sensitivities(mv.run_validation(make_swap_submission(
        inputs=inputs, specification={"adapter": "fixed_leg_pv", "outputs": {}})))
    assert tests["projection_convexity"]["status"] == "not_applicable"
    assert tests["projection_convexity"]["reason"] == "No floating leg"
    assert tests["discount_convexity"]["status"] == "passed"


# ---------------------------------------------------------------------------
# A lattice: the same sensitivities, recorded rather than judged.
# ---------------------------------------------------------------------------

def test_a_lattice_records_its_sensitivities_against_the_limit_without_judging_them():
    """A lattice's value is American and discretised, so a bump of it departs
    from any closed form by exactly the discretisation that step_convergence
    already measures. Judging it against the Black-76 limit would be a verdict
    on the discretisation, not on the pricer - so the limit is recorded for
    scale, the band describes the size, and nothing fails on it."""
    from conftest import make_tree_submission
    tests = sensitivities(mv.run_validation(make_tree_submission()))
    for measure in ("delta", "gamma", "vega", "rho", "theta"):
        test = tests[measure + "_central"]
        assert test["status"] == "passed", (measure, test["reason"])
        assert "closed_form" in test["evidence"], measure
        assert test["evidence"]["materiality_band"] in ("negligible", "minor", "material", "severe"), measure
        # No verdict was reached, so no policy was applied and the note says so.
        assert "policy" not in test["evidence"], measure
        assert "not a verdict" in test["evidence"]["note"], measure
    assert "description of size, not a verdict" in tests["delta_central"]["evidence"]["note"]


def test_a_margined_lattice_reports_a_rate_sensitivity_of_exactly_zero():
    """A futures-style premium is margined daily and never discounted, so the
    lattice value does not depend on the rate at all. Both sides are zero, and
    a relative band against a zero reference is undefined - so it is banded on
    the absolute ladder and says which it used."""
    from conftest import make_tree_submission
    rho = sensitivities(mv.run_validation(make_tree_submission()))["rho_central"]
    assert rho["status"] == "passed"
    assert rho["actual"] == 0.0 and rho["evidence"]["closed_form"] == 0.0
    assert rho["evidence"]["basis"] == "absolute"
    assert rho["evidence"]["materiality_band"] == "negligible"


@pytest.mark.parametrize("days", [10, 20, 30])
def test_a_gamma_or_theta_close_to_expiry_is_not_failed_by_its_own_step(days):
    """Close to expiry the curvature is large relative to the step, so the two
    estimates disagree by far more than the policy band. That disagreement is
    the measure's own uncertainty and widens the band: a coarse step costs
    confidence rather than manufacturing a failure."""
    from datetime import date, timedelta
    expiry = (date.fromisoformat(BSM["valuation_date"]) + timedelta(days=days)).isoformat()
    tests = sensitivities(mv.run_validation(option_submission(expiry_date=expiry)))
    for measure in ("gamma", "theta"):
        test = tests[measure + "_central"]
        assert test["status"] == "passed", (measure, test["reason"])
        assert test["evidence"]["finite_difference_uncertainty"] > 0


def test_a_bump_is_never_a_scenario():
    """The regression guard for the scenario inventory. A bump that reached
    `scenarios` would be offered to the workbook for recalculation, counted in
    the coverage test and pushed past WORKBOOK_SCENARIO_LIMIT - turning the
    coverage test unassessed and opening a gap on every option submission."""
    validation = mv.run_validation(option_submission(), execute_excel=workbook(), workbook_scenarios=True)
    assert set(validation["scenarios"]) == BSM_SCENARIOS
    coverage = {t["id"]: t for t in validation["tests"]}["workbook_scenario_coverage"]
    assert coverage["status"] == "passed", coverage
    assert validation["state"] == "completed"


# ---------------------------------------------------------------------------
# What the report publishes.
# ---------------------------------------------------------------------------

def test_the_report_publishes_the_framework_sensitivities_beside_the_price():
    """The risk profile belongs in section 5, beside the value, not mined out
    of the section 8 test log. It is read from the tests, so it cannot
    disagree with them."""
    submission = option_submission()
    validation = mv.run_validation(submission, execute_excel=workbook(), workbook_scenarios=True)
    rows = profile_rows(rendered(submission, validation))
    assert [row[0] for row in rows] == ["delta", "gamma", "vega", "rho", "theta", "dividend rho"]
    assert [row[1] for row in rows] == ["spot", "spot", "volatility", "risk free rate", "valuation date",
                                        "dividend yield"]
    assert all(row[6] == "PASSED" for row in rows), rows
    # The workbook's own figures are the workbook's, not the model's: they stay
    # in section 8 and out of this table.
    assert len(rows) == 6


def test_the_published_profile_says_where_there_is_no_closed_form_to_compare():
    """A projection-curve convexity has no closed form, so its reference and
    difference are an em dash rather than a number that was never computed."""
    from conftest import make_swap_submission
    submission = make_swap_submission()
    rows = {row[0]: row for row in profile_rows(rendered(submission, mv.run_validation(submission)))}
    assert rows["discount convexity"][3] not in ("—", "")
    assert rows["projection convexity"][3] == "—"
    assert rows["projection convexity"][4] == "—"


def test_the_report_states_in_section_five_when_the_workbook_mapped_no_greek():
    """The decision-3 sentence, beside the profile it qualifies."""
    submission = option_submission(outputs=VALUE_ONLY)
    html = rendered(submission, mv.run_validation(submission, execute_excel=workbook(), workbook_scenarios=True))
    assert "mapped no sensitivity output of its own, so there was nothing to compare these with" in html
    # And it is absent when the workbook did map some.
    mapped = option_submission()
    other = rendered(mapped, mv.run_validation(mapped, execute_excel=workbook(), workbook_scenarios=True))
    assert "nothing to compare these with" not in other


def test_the_sensitivity_heading_says_which_rows_are_whose():
    """Section 8 groups the framework's sensitivities under the same heading as
    the workbook's, so the heading has to say which is which. It cannot use
    the framework-group preamble, which claims the tests do not run on the
    workbook - and a workbook_ sensitivity does."""
    submission = option_submission()
    html = rendered(submission, mv.run_validation(submission, execute_excel=workbook(), workbook_scenarios=True))
    assert "A test whose name begins workbook_ is the workbook" in html
    assert "reported as a size where it does not" in html
    # The framework-group preamble is untouched and still applies to its own.
    assert "These tests run on the framework’s own pricer" in html
