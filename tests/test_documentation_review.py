"""Documentation written for the workbook in hand, and checked against its record.

The agents are replaced by scripted answers throughout: what is under test is
what the framework does with an answer - which statements it lets through,
which it refuses, what it prints, and that nothing an agent says can fail a
finished validation. Nothing here is specific to a model family; the swap and
the lattice option go through the same code with no branch between them.
"""
from __future__ import annotations

import json

import pytest

import agent_lessons
import documentation_review as dr
import model_cards as mc
from analysis_report import display, grouped_tests, render
from conftest import make_record, make_swap_submission, make_tree_inputs, make_tree_submission
from model_documentation import build_documentation, conclusion, implementation_files, recommendations
from model_validation import run_validation
from workbench_store import Store

SHEETS = [{"sheet": "Trade Terms"}, {"sheet": "Curve"}, {"sheet": "Valuation"}]


def as_built_swap():
    """A swap whose record separates what the workbook stores from what was
    read from its formulas and what was defaulted - the distinction the
    template cannot know about."""
    submission = make_swap_submission(specification={
        "provenance": {"currency": {"sheet": "Trade Terms", "cell": "B8", "status": "supplied"},
                       "legs[0].rate": {"sheet": "Trade Terms", "cell": "B9", "status": "derived",
                                        "reason": "Stored in percent (7.5); divided by 100"},
                       "legs[1].fixing_days": {"status": "assumed", "reason": "No fixing lag is stored"}},
        "assumptions": [
            {"path": "legs[1].fixing_days", "value": 2, "status": "assumed", "reason": "No fixing lag is stored"},
            {"path": "discount_curve.interpolation", "value": "linear_zero", "status": "inferred",
             "reason": "Zero rate interpolated linearly in time", "sheet": "Curve", "cell": "D4"}]})
    submission["layout"] = SHEETS
    submission["card_link"] = {"basis": "linked", "linked_by": "A Reviewer", "linked_at": "2026-09-25T10:00:00+00:00"}
    return submission


@pytest.fixture
def swap():
    submission = as_built_swap()
    validation = run_validation(submission)
    card = mc.ms.migrate_card(make_record("Vanilla interest rate swap"))
    documentation = build_documentation(submission, validation, card)
    return submission, validation, documentation


def snapshot(submission, validation, documentation):
    return {"template": "model_validation", "documentation": documentation, "run": {"id": "r", "validation": validation},
            "submission": {"specification": submission["specification"], "original_name": submission["original_name"],
                           "layout": submission.get("layout")}}


def parts(documentation):
    """How many tailoring calls the documentation's template is split into."""
    return len(dr.partition(dr.build_statements(documentation)))


def scripted(tailor=None, review=None, calls=None):
    """A stand-in for both agents. `tailor` and `review` map a request to a response."""
    def call(role, request, config):
        if calls is not None: calls.append(role)
        answer = (tailor or keep_everything)(request) if role == "tailor" else (review or (lambda r: {"contradictions": []}))(request)
        return {"response": answer, "cost_usd": 0.01}
    return call


def keep_everything(request):
    return {"title": {"text": "", "facts": []}, "summary": {"text": "", "facts": []},
            "statements": [{"id": s["id"], "disposition": "keep", "text": "", "name": "", "latex": "", "facts": [], "reason": ""}
                           for s in request["statements"]],
            "added": [], "recommendations": [], "card_feedback": []}


def decide(request, **decisions):
    """Keep everything except the statements named, which get the decision given."""
    answer = keep_everything(request)
    for item in answer["statements"]:
        if item["id"] in decisions: item.update(decisions[item["id"]])
    return answer


@pytest.fixture
def agent_on(monkeypatch):
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    def install(tailor=None, review=None, calls=None):
        monkeypatch.setattr(dr, "call_agent", scripted(tailor, review, calls))
    return install


# ---------------------------------------------------------------------------
# Facts and statements: built from the record, for any family.
# ---------------------------------------------------------------------------

def test_the_facts_separate_what_the_workbook_stores_from_what_was_defaulted(swap):
    submission, validation, documentation = swap
    facts = {f["id"]: f for f in dr.build_facts(documentation, validation, submission)}
    assert "stored in a workbook cell, from Trade Terms!B8" in facts["input:currency"]["text"]
    assert "a neutral default; the workbook does not state it" in facts["input:legs[1].fixing_days"]["text"]
    assert "worked out from workbook cells" in facts["input:legs[0].rate"]["text"]
    # Where the workbook holds one thing and the pricer consumed another, a fact says both.
    held = facts["held:discount_curve.interpolation"]
    assert held["kind"] == "as_held" and "linear_zero" in held["text"] and "the pricer consumed log_linear_discount" in held["text"]
    # A default that only repeats its input fact is not said twice.
    assert "held:legs[1].fixing_days" not in facts
    assert facts["output:framework"]["values"] == [validation["outputs"]["base"]["value"]]
    assert "tests:counts" in facts and "card" in facts and facts["workbook"]["sheets"] == [s["sheet"] for s in SHEETS]


def test_look_alike_tests_are_one_fact_and_one_table(swap):
    submission, validation, documentation = swap
    coupons = [t for t in validation["tests"] if "_coupon_" in t["id"]]
    assert len(coupons) >= 4
    facts = dr.build_facts(documentation, validation, submission)
    groups = [f for f in facts if f["kind"] == "test_group"]
    assert len(groups) == 1 and f"{len(coupons)} cashflow tests" in groups[0]["text"]
    assert not any(f["id"].startswith("test:leg_0_coupon") for f in facts)
    families = [g for g in grouped_tests(coupons) if isinstance(g, list)]
    assert len(families) == 1 and len(families[0]) == len(coupons)


def test_every_template_and_card_statement_has_an_id_and_an_origin(swap):
    _, _, documentation = swap
    statements = dr.build_statements(documentation)
    assert statements[0]["id"] == "title"
    assert len({s["id"] for s in statements}) == len(statements)
    origins = {s["origin"] for s in statements[1:]}
    assert origins == {"implemented", "card"}
    assert any(s["id"].startswith("card:calibration:") for s in statements)
    first = next(s for s in statements if s["id"] == "implemented:equations:1")
    assert first["name"] == "Fixed coupon" and first["latex"] and first["text"]


# ---------------------------------------------------------------------------
# The contract every written statement is held to.
# ---------------------------------------------------------------------------

def test_a_written_statement_may_restate_a_recorded_number_as_a_reader_expects(swap):
    submission, validation, documentation = swap
    facts = dr.build_facts(documentation, validation, submission)
    value = validation["outputs"]["base"]["value"]
    ok = (f"The fixed leg pays 7.5%, held in percent in Trade Terms!B9, on a notional of 10,000,000; the spread is 5 bp. "
          f"The framework values the swap at {value:,.2f} ZAR, or −{abs(value):,.0f} to the unit if it is negative.")
    assert dr.check_text(ok.replace("−", "-" if value < 0 else ""), ["input:legs[0].rate", "output:framework"], facts) == []


def test_a_written_statement_cannot_invent_a_number_a_fact_or_a_cell(swap):
    submission, validation, documentation = swap
    facts = dr.build_facts(documentation, validation, submission)
    assert dr.check_text("The swap was valued.", [], facts) == ["cites no fact from the record"]
    assert "cites facts that are not in the record: test:made_up" in dr.check_text("The swap was valued.", ["test:made_up"], facts)
    invented = dr.check_text("The par rate is 8.3718%.", ["model"], facts)
    assert invented == ["states 8.3718, which the run record does not hold"]
    unread = dr.check_text("The rate is in Trade Terms!Z99.", ["model"], facts)
    assert unread == ["cites Trade Terms!Z99, which is not a cell the run recorded"]
    elsewhere = dr.check_text("The rate is in Hidden!A1.", ["model"], facts)
    assert len(elsewhere) == 1 and "on a sheet the run did not record" in elsewhere[0]
    assert dr.check_text("x" * (dr.TEXT_LIMIT + 1), ["model"], facts)[0].startswith("longer than")


# ---------------------------------------------------------------------------
# Applying the tailoring agent's decisions.
# ---------------------------------------------------------------------------

def test_keep_adapt_drop_and_add_are_applied_and_logged(swap):
    submission, validation, documentation = swap
    statements, facts = dr.build_statements(documentation), dr.build_facts(documentation, validation, submission)
    request = dr._request(statements, facts)
    card_ids = [s["id"] for s in statements if s["origin"] == "card"]
    answer = decide(request,
        **{i: {"disposition": "drop", "reason": "The workbook performs no calibration."} for i in card_ids},
        **{"implemented:methodology:3": {"disposition": "adapt", "facts": ["input:legs[1].fixing_days"],
                                         "text": "No fixing lag is stored, so the framework used 2 business days as a neutral default."}})
    answer["added"] = [{"section": "equations", "name": "Workbook interpolation", "latex": r"z(T) = (1-w)\,z_a + w\,z_b",
                        "text": "The workbook interpolates the zero rate linearly in time.", "facts": ["held:discount_curve.interpolation"]}]
    document, log = dr.apply_tailoring(statements, facts, answer)
    by_id = {s["id"]: s for s in document}
    assert not any(s["origin"] == "card" for s in document) and len(log["dropped"]) == len(card_ids)
    adapted = by_id["implemented:methodology:3"]
    assert adapted["disposition"] == "adapt" and "neutral default" in adapted["text"] and "supplied lag" not in adapted["text"]
    assert adapted["original"] and adapted["facts"] == ["input:legs[1].fixing_days"]
    added = by_id["added:equations:1"]
    assert added["origin"] == "run" and added["latex"].startswith("z(T)")
    # Sections stay in order, the run's own additions after the template's statements.
    sections = [s["section"] for s in document]
    assert sections == sorted(sections, key=dr.SECTIONS.index)
    assert log["refused"] == [] and log["unreviewed"] == []


def test_a_rewrite_that_breaks_the_contract_is_refused_and_the_template_text_stands_marked(swap):
    submission, validation, documentation = swap
    statements, facts = dr.build_statements(documentation), dr.build_facts(documentation, validation, submission)
    request = dr._request(statements, facts)
    original = next(s["text"] for s in statements if s["id"] == "implemented:methodology:2")
    answer = decide(request, **{
        "implemented:methodology:2": {"disposition": "adapt", "text": "The curve was bootstrapped from 17 par swap quotes.", "facts": ["model"]},
        "implemented:methodology:4": {"disposition": "drop", "reason": ""}})
    del answer["statements"][-1]            # one statement the agent never decided
    undecided = statements[-1]["id"]
    document, log = dr.apply_tailoring(statements, facts, answer)
    by_id = {s["id"]: s for s in document}
    assert by_id["implemented:methodology:2"]["text"] == original and by_id["implemented:methodology:2"]["unreviewed"]
    assert "states 17" in log["refused"][0]["why"]
    assert by_id["implemented:methodology:4"]["unreviewed"], "a drop without a reason removes nothing"
    assert by_id[undecided]["unreviewed"] and log["unreviewed"] == [undecided]


def test_an_adapted_equation_may_restate_the_formula_for_the_case_the_workbook_uses(swap):
    submission, validation, documentation = swap
    statements, facts = dr.build_statements(documentation), dr.build_facts(documentation, validation, submission)
    template = next(s["latex"] for s in statements if s["id"] == "implemented:equations:3")
    answer = decide(dr._request(statements, facts), **{"implemented:equations:3": {
        "disposition": "adapt", "latex": r"C_i = N_i\,(L_i + s_i)\,\alpha_i", "name": "Floating coupon, ungeared", "facts": ["input:legs[1].gearing"],
        "text": r"Gearing is 1, so the coupon is the projected rate \(L_i\) plus the spread."}})
    document, _ = dr.apply_tailoring(statements, facts, answer)
    equation = next(s for s in document if s["id"] == "implemented:equations:3")
    assert equation["restated"] and equation["latex"].startswith("C_i") and equation["template_latex"] == template
    assert equation["name"] == "Floating coupon, ungeared" and equation["template_name"] == "Floating coupon"
    printed = dr._into_documentation(documentation, document, {})["equations"]
    assert next(e for e in printed if e["statement"] == "implemented:equations:3")["restated"]


# ---------------------------------------------------------------------------
# The review: contradictions found, settled, or carried as open.
# ---------------------------------------------------------------------------

def test_the_review_rewrites_removes_and_leaves_open_what_it_cannot_settle(swap):
    submission, validation, documentation = swap
    statements, facts = dr.build_statements(documentation), dr.build_facts(documentation, validation, submission)
    document, _ = dr.apply_tailoring(statements, facts, keep_everything(dr._request(statements, facts)))
    extras = {"title": None, "summary": {"text": "All tests passed.", "facts": ["tests:counts"]},
              "recommendations": [{"text": "Confirm the fixing lag.", "facts": ["input:legs[1].fixing_days"]},
                                  {"text": "Recalibrate the curve.", "facts": ["model"]}]}
    card_statement = next(s["id"] for s in document if s["id"].startswith("card:calibration:"))
    response = {"contradictions": [
        {"statement": "implemented:methodology:3", "problem": "contradicts_record", "against": ["input:legs[1].fixing_days"],
         "explanation": "The fixing lag is a default, not supplied.", "action": "rewrite", "name": "", "latex": "",
         "text": "The fixing lag is a neutral default of 2 business days; the workbook stores none.", "facts": ["input:legs[1].fixing_days"]},
        {"statement": card_statement, "problem": "not_about_this_workbook", "against": ["model"],
         "explanation": "The workbook performs no calibration.", "action": "drop", "text": "", "name": "", "latex": "", "facts": []},
        {"statement": "implemented:assumptions:1", "problem": "unsupported", "against": [], "explanation": "Nothing records this.",
         "action": "rewrite", "text": "The schedule was checked against 42 holiday calendars.", "name": "", "latex": "", "facts": ["model"]},
        {"statement": "recommendation:2", "problem": "not_about_this_workbook", "against": [], "explanation": "No calibration here.",
         "action": "drop", "text": "", "name": "", "latex": "", "facts": []},
        {"statement": "no:such:statement", "problem": "unsupported", "against": [], "explanation": "x", "action": "drop",
         "text": "", "name": "", "latex": "", "facts": []}]}
    document, extras, findings = dr.apply_review(document, extras, facts, response)
    by_id = {s["id"]: s for s in document}
    outcome = {f["statement"]: f for f in findings}
    assert "neutral default of 2 business days" in by_id["implemented:methodology:3"]["text"]
    assert by_id["implemented:methodology:3"]["disposition"] == "adapt" and outcome["implemented:methodology:3"]["settled"]
    assert card_statement not in by_id and outcome[card_statement]["outcome"] == "removed"
    # A correction is held to the same contract; one that fails it changes nothing and stays open.
    assert not outcome["implemented:assumptions:1"]["settled"] and "states 42" in outcome["implemented:assumptions:1"]["outcome"]
    assert "42" not in by_id["implemented:assumptions:1"]["text"]
    assert [r["text"] for r in extras["recommendations"]] == ["Confirm the fixing lag."]
    assert outcome["no:such:statement"]["outcome"] == "names no statement in the document"


# ---------------------------------------------------------------------------
# The workflow: tailored, cached, recorded - and never in the way.
# ---------------------------------------------------------------------------

def tailor_swap(request):
    card_ids = [s["id"] for s in request["statements"] if s["origin"] == "card"]
    answer = decide(request,
        **{i: {"disposition": "drop", "reason": "Reference material the facts do not show applies to this workbook."} for i in card_ids},
        **{"implemented:methodology:3": {"disposition": "adapt", "facts": ["input:legs[1].fixing_days"],
                                         "text": "No fixing lag is stored in Trade Terms, so the framework used a neutral default of 2 business days."}})
    answer["title"] = {"text": "Fixed-for-floating swap valued off dated discount factors", "facts": ["model"]}
    answer["summary"] = {"text": "The workbook values a ZAR swap; every executed test is recorded below.", "facts": ["model", "tests:counts"]}
    answer["recommendations"] = [{"text": "Confirm the fixing lag, which the workbook does not store.", "facts": ["input:legs[1].fixing_days"]},
                                 {"text": "Review the 99 open items.", "facts": ["model"]}]
    answer["card_feedback"] = [{"id": card_ids[0], "problem": "Too general to check.", "suggestion": "State the convention."},
                               {"id": "implemented:methodology:1", "problem": "Not a card statement.", "suggestion": "x"}]
    return answer


def test_the_documentation_is_written_for_the_workbook_and_the_card_is_not_recited(swap, agent_on, tmp_path):
    submission, validation, documentation = swap
    calls = []
    agent_on(tailor_swap, calls=calls)
    store = Store(tmp_path / "w.sqlite")
    tailored = dr.tailor(documentation, validation, store, submission)
    t = tailored["tailoring"]
    assert t["state"] == "tailored" and calls == ["tailor"] * parts(documentation) + ["review"]
    assert tailored["knowledge"] is None, "the card's words are in the sections they belong to, or gone"
    assert tailored["title"] == "Fixed-for-floating swap valued off dated discount factors"
    assert tailored["conclusion"].startswith("The workbook values a ZAR swap")
    assert tailored["recommendations"] == ["Confirm the fixing lag, which the workbook does not store."]
    assert any(r["id"] == "recommendation:2" and "states 99" in r["why"] for r in t["refused"])
    assert t["counts"]["dropped"] == len([s for s in dr.build_statements(documentation) if s["origin"] == "card"])
    assert t["counts"]["adapted"] == 1 and t["counts"]["contradictions_found"] == 0
    adapted = next(e for e in tailored["methodology"] if e["statement"] == "implemented:methodology:3")
    assert adapted["basis"] == "implemented" and adapted["disposition"] == "adapt" and adapted["facts"]
    assert tailored["calibration_statements"] and tailored["conventions_statements"] == []
    # Card feedback is kept for the card's reviewer - only about card statements.
    # (each part of the template is decided by its own call, which here flags the first card statement it is given)
    assert [f["id"] for f in t["card_feedback"]] == [next(s["id"] for s in part if s["origin"] == "card")
                                                     for part in dr.partition(dr.build_statements(documentation))
                                                     if any(s["origin"] == "card" for s in part)]
    assert t["card_feedback"][0]["statement"]
    # The inputs, the tests and every figure are untouched.
    for key in ("inputs", "unstated_inputs", "findings", "outputs", "identity", "validation_sha256", "implementation"):
        assert tailored[key] == documentation[key]

    html = render(snapshot(submission, validation, tailored))
    assert "No fixing lag is stored in <code class=\"cell-formula\">Trade Terms" not in html     # a sheet named alone is prose
    assert "neutral default of 2 business days" in html and "How this documentation was written" in html
    assert "Removed statements" in html and "described in the knowledge graph" not in html
    assert "from the knowledge graph" not in html and "The workbook values a ZAR swap" in html


def test_the_same_run_is_tailored_once(swap, agent_on, tmp_path):
    submission, validation, documentation = swap
    calls = []
    agent_on(tailor_swap, calls=calls)
    store = Store(tmp_path / "w.sqlite")
    first = dr.tailor(documentation, validation, store, submission)
    second = dr.tailor(documentation, validation, store, submission)
    assert calls == ["tailor"] * parts(documentation) + ["review"], "the second writing came from the cache"
    assert second["tailoring"]["cached"] and second["methodology"] == first["methodology"]


def test_a_contradiction_the_review_cannot_settle_is_printed_as_a_finding(swap, agent_on, tmp_path):
    submission, validation, documentation = swap
    def review(request):
        return {"contradictions": [
            {"statement": "implemented:assumptions:1", "problem": "contradicts_record", "against": ["input:legs[1].fixing_days"],
             "explanation": "It calls a defaulted convention authoritative.", "action": "rewrite", "name": "", "latex": "",
             "text": "The convention was confirmed by 3,141 reviewers.", "facts": ["model"]}]}
    agent_on(tailor_swap, review)
    store = Store(tmp_path / "w.sqlite")
    tailored = dr.tailor(documentation, validation, store, submission)
    counts = tailored["tailoring"]["counts"]
    assert counts["contradictions_found"] == 1 and counts["contradictions_open"] == 1
    html = render(snapshot(submission, validation, tailored))
    assert "documentation review" in html and "It calls a defaulted convention authoritative." in html
    assert "3,141" not in html.split("9 Findings and recommendations")[0]
    # Both kinds of fault are on the agent's own ledger, for its lessons.
    run = agent_lessons.ledger("documentation", store)[0]
    assert run["outcome"] == "success"
    assert {f["kind"] for f in run["faults"]} == {"statement_refused", "documentation_contradiction"}


def test_a_failed_review_leaves_the_tailored_document_standing_and_says_so(swap, agent_on, tmp_path, monkeypatch):
    submission, validation, documentation = swap
    def call(role, request, config):
        if role == "review": raise TimeoutError("timed out")
        return {"response": tailor_swap(request), "cost_usd": 0.02}
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "call_agent", call)
    tailored = dr.tailor(documentation, validation, Store(tmp_path / "w.sqlite"), submission)
    assert tailored["tailoring"]["state"] == "tailored" and tailored["tailoring"]["review_error"] == "timed out"
    assert "The independent review did not complete" in render(snapshot(submission, validation, tailored))


@pytest.mark.parametrize("failure", [TimeoutError("timed out"), dr.DocumentationError("The documentation agent did not complete (error_max_turns)"),
                                     RuntimeError("no provider")])
def test_an_agent_that_fails_never_fails_the_report(swap, tmp_path, monkeypatch, failure):
    submission, validation, documentation = swap
    def call(role, request, config): raise failure
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "call_agent", call)
    store = Store(tmp_path / "w.sqlite")
    result = dr.tailor(documentation, validation, store, submission)
    assert result["tailoring"]["state"] == "unavailable" and str(failure) in result["tailoring"]["reason"]
    assert {k: v for k, v in result.items() if k != "tailoring"} == documentation
    html = render(snapshot(submission, validation, result))
    assert "as written" in html and "Model equations from the knowledge graph" in html, "the template is printed, and labelled"
    assert agent_lessons.ledger("documentation", store)[0]["outcome"] == "failed"


def test_a_malformed_answer_is_the_same_as_no_answer(swap, tmp_path, monkeypatch):
    submission, validation, documentation = swap
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "call_agent", lambda role, request, config: {"response": "not an object", "cost_usd": None})
    result = dr.tailor(documentation, validation, Store(tmp_path / "w.sqlite"), submission)
    assert result["tailoring"]["state"] == "unavailable"
    assert result["equations"] == documentation["equations"]


def test_switched_off_the_template_stands_and_the_report_says_so(swap, tmp_path):
    submission, validation, documentation = swap           # conftest keeps the agent off
    result = dr.tailor(documentation, validation, Store(tmp_path / "w.sqlite"), submission)
    assert result["tailoring"]["state"] == "disabled"
    assert "the documentation agent is switched off" in render(snapshot(submission, validation, result))


def test_a_report_written_before_the_agent_existed_renders_as_it_did(swap):
    submission, validation, documentation = swap
    html = render(snapshot(submission, validation, documentation))     # no `tailoring` at all
    assert "Model equations from the knowledge graph" in html and "class=\"notice\">Sections 2, 3 and 6" not in html


def test_nothing_is_tailored_where_no_methodology_is_established(tmp_path, monkeypatch):
    submission = make_swap_submission(specification={"adapter": "not_registered"})
    validation = run_validation(submission)
    documentation = build_documentation(submission, validation, None)
    assert documentation["content_basis"] == "coverage_gap"
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")     # call_agent is still the conftest denier
    assert dr.tailor(documentation, validation, Store(tmp_path / "w.sqlite"), submission)["tailoring"]["state"] == "not_needed"


# ---------------------------------------------------------------------------
# Agnostic: another family, the same path, no branch.
# ---------------------------------------------------------------------------

def test_a_lattice_option_goes_through_the_same_workflow(agent_on, tmp_path):
    inputs = make_tree_inputs(exercise_style="european", premium_style="upfront", terminal_smoothing="none")
    submission = make_tree_submission(inputs=inputs, specification={
        "output_measure": {"currency": "ZAR", "unit": "currency", "quotation_basis": "per_unit", "sign_convention": "long"},
        "provenance": {"steps": {"sheet": "Inputs", "cell": "B12", "status": "supplied"}}})
    submission["layout"] = [{"sheet": "Inputs"}]
    validation = run_validation(submission)
    documentation = build_documentation(submission, validation, None)
    facts = {f["id"]: f for f in dr.build_facts(documentation, validation, submission)}
    assert "european" in facts["input:exercise_style"]["text"] and "Inputs!B12" in facts["input:steps"]["text"]
    # An input the record gives no cell for is not called stored.
    assert "the record does not name the cell" in facts["input:exercise_style"]["text"]

    def tailor(request):
        smoothing = next(s["id"] for s in request["statements"] if s.get("name") == "Terminal smoothing")
        return decide(request, **{
            smoothing: {"disposition": "drop", "reason": "Terminal smoothing is none for this workbook."},
            "implemented:methodology:5": {"disposition": "adapt", "facts": ["input:exercise_style"],
                                          "text": "Roll back through the 30-step lattice; exercise is European, so no node compares continuation with exercise."}})
    agent_on(tailor)
    tailored = dr.tailor(documentation, validation, Store(tmp_path / "w.sqlite"), submission)
    assert tailored["tailoring"]["state"] == "tailored"
    assert "Terminal smoothing" not in [e["name"] for e in tailored["equations"]]
    assert any("exercise is European" in e["text"] for e in tailored["methodology"])
    assert "exercise is European" in render(snapshot(submission, validation, tailored))


def test_the_module_names_no_model_family():
    """Agnostic by construction: the code, not just the tests. Family words may
    appear only in the prompts' illustrations and the docstring."""
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(dr))
    documented = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    prose = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, documented) and n.body
             and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    prose |= {id(n) for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) > 200}
    words = ("swap", "lattice", "libor", "jibar", "coupon", "black_scholes", "binomial", "fixed_float")
    for node in ast.walk(tree):
        text = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else \
            node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose else ""
        assert not any(w in text.casefold() for w in words), text


# ---------------------------------------------------------------------------
# What the generator and the renderer now do without any agent.
# ---------------------------------------------------------------------------

def test_the_conclusion_and_recommendations_come_from_this_runs_record(swap):
    submission, validation, documentation = swap
    value = validation["outputs"]["base"]["value"]
    text = documentation["conclusion"]
    assert submission["original_name"] in text and f"{value:,.2f}" in text and f"Of {len(validation['tests'])} tests" in text
    assert "were not recalculated" in text, "no Excel in this run, and the conclusion says so"
    assert "2 of the conventions the valuation ran on are not stated as a value in any cell (1 read from the workbook and 1 the neutral default" in text
    assert "section 4 lists them for the reviewer to confirm" in text, "nothing confirmed them: no Excel in this run"
    assert documentation["recommendations"] == documentation["default_recommendations"]
    assert not any("Resolve each failed or blocked test" in r for r in documentation["recommendations"])
    findings = [{"test": "workbook_recalculation", "status": "failed", "reason": "Excel gives 1.0. The framework gives 2.0."},
                {"test": "a", "status": "blocked", "reason": "No fixing."}, {"test": "b", "status": "blocked", "reason": "No fixing."}]
    lines = recommendations(findings, [], {"owner": "A. Owner"})
    assert lines[0] == "Investigate workbook_recalculation (failed): Excel gives 1.0."
    assert lines[1] == "Unblock a, b (blocked): No fixing."
    assert not any("owner" in line for line in lines)
    assert "No valuation was produced." in conclusion("T", "S", "presumed", {"tests": [], "outputs": {}}, [])


def test_the_implementation_list_follows_the_imports():
    files = [f["file"] for f in implementation_files()]
    for name in ("model_validation.py", "workbook_conventions.py", "documentation_review.py", "analysis_report.py", "agent_lessons.py"):
        assert name in files, name
    assert "workflow_service.py" not in files and len(files) == len(set(files))
    assert all(len(f["sha256"]) == 64 for f in implementation_files())


def test_recorded_values_print_as_text_not_as_dumps():
    assert display(1e-10) == "1e-10" and display(0.0) == "0.00000000" and display(1234.5) == "1,234.50000000"
    assert display({"currency": "ZAR", "unit": "currency"}) == "currency: ZAR; unit: currency"
    assert display(["a", "b"]) == "a, b" and display([]) == "None found" and display({}) == "Not recorded"
    assert display(list(range(20))) == "20 values, from 0 to 19"


def test_the_table_says_what_the_workbook_holds_and_what_the_pricer_consumed(swap):
    submission, validation, documentation = swap
    html = render(snapshot(submission, validation, documentation))
    assert "linear_zero in the workbook; the pricer consumed log_linear_discount" in html
    assert "Explicitly supplied; no fixing records" not in html
    assert "above.</p>" in html, "a vector held under two parameters is printed once"
    assert "{&quot;" not in html, "no JSON in a report"


def test_the_documentation_agent_is_on_the_lessons_register(tmp_path):
    assert "documentation" in agent_lessons.AGENTS
    for kind in ("statement_refused", "documentation_contradiction"):
        assert agent_lessons.FAULT_KINDS[kind][0] == "agent" and kind in agent_lessons.LESSON_MATERIAL
    store = Store(tmp_path / "w.sqlite")
    agent_lessons.record_run(store, "documentation", outcome="success", subject="x",
                             faults=[{"kind": "statement_refused", "detail": "d"}])
    agent_lessons.record_run(store, "evidence", outcome="success", subject="y")
    assert [e["subject"] for e in agent_lessons.ledger("documentation", store)] == ["x"]
    assert [e["subject"] for e in agent_lessons.ledger("evidence", store)] == ["y"]
    prompt, version = agent_lessons.system_prompt("documentation", dr.TAILOR_PROMPT)
    assert prompt.startswith(dr.TAILOR_PROMPT[:80]) and version


def test_the_schemas_are_strict():
    def walk(schema):
        if schema.get("type") == "object":
            assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
            for child in schema["properties"].values(): walk(child)
        if schema.get("type") == "array": walk(schema["items"])
    walk(dr.TAILOR_SCHEMA); walk(dr.REVIEW_SCHEMA)
    json.dumps([dr.TAILOR_SCHEMA, dr.REVIEW_SCHEMA])


# ---------------------------------------------------------------------------
# In the analysis job: one more step, shown in the thread and the run log.
# ---------------------------------------------------------------------------

def test_the_analysis_job_tailors_its_report_and_says_what_it_did(agent_on, tmp_path, monkeypatch):
    from pathlib import Path

    import report_templates
    import run_logs
    import workflow_service as ws
    import workflow_threads
    from conftest import offline_inference
    from test_workflow_service import BSM_PRICE, workbook_bytes
    from workbench_store import now

    def tailor(request):
        answer = decide(request, **{"implemented:methodology:1": {
            "disposition": "adapt", "facts": ["model"], "text": "The inputs are read from the Pricing sheet as the workbook holds them."}})
        answer["summary"] = {"text": "The workbook prices one European option; its tests are recorded below.", "facts": ["model", "tests:counts"]}
        return answer
    agent_on(tailor)
    monkeypatch.setattr(report_templates, "export_pdf",
                        lambda snapshot, target, logo_uri=None: Path(target).write_bytes(b"%PDF stub"))
    monkeypatch.setattr(ws, "execute_workbook", lambda path, binding, inputs, timeout=120: {"value": BSM_PRICE})
    workflow = ws.Workflow(tmp_path / "w.sqlite", tmp_path / "artifacts", inference=offline_inference)
    submission = workflow.upload("submission.xlsx", workbook_bytes(tmp_path))
    job = workflow.store.put("job", {"state": "queued", "mode": "analysis", "submission_id": submission["id"],
                                     "reviewed_by": None, "artifact_dir": str(tmp_path / "analysis"),
                                     "created_at": now(), "events": [], "deadline_seconds": 900})
    ws.execute_analysis_job(workflow.store, job["id"])
    finished = workflow.store.get("job", job["id"])
    assert finished["state"] == "completed", finished.get("error")
    messages = [e["message"] for e in finished["events"]]
    assert any(m.startswith("Documentation written for this workbook: ") and "1 rewritten" in m for m in messages)
    report = workflow.store.get("report", finished["report_id"])
    documentation = report["documentation"]
    assert documentation["tailoring"]["state"] == "tailored"
    assert documentation["conclusion"].startswith("The workbook prices one European option")
    assert any("Pricing sheet" in e["text"] for e in documentation["methodology"])
    # The thread and the run log both say how the narrative was written.
    summary = workflow_threads.report_summary(report)["documentation"]
    assert summary["state"] == "tailored" and summary["counts"]["adapted"] == 1 and summary["open"] == []
    log = run_logs.markdown(run_logs.collect(workflow.store, submission["id"], artifacts=tmp_path / "artifacts"))
    assert "Documentation written for this workbook: " in log and "1 rewritten" in log


def test_a_source_is_listed_only_while_a_printed_statement_rests_on_it(agent_on, tmp_path):
    from conftest import make_card
    submission = as_built_swap()
    validation = run_validation(submission)
    documentation = build_documentation(submission, validation, make_card("Vanilla interest rate swap"))
    card_sources = [s for s in documentation["sources"] if s.get("origin") == "card"]
    assert card_sources, "the card's sources are marked as the card's"
    statements = dr.build_statements(documentation)
    kept = next(s for s in statements if s["origin"] == "card" and s.get("evidence_refs"))
    def tailor(request):
        return decide(request, **{s["id"]: {"disposition": "drop", "reason": "Not about this workbook."}
                                  for s in request["statements"] if s["origin"] == "card" and s["id"] != kept["id"]})
    agent_on(tailor)
    tailored = dr.tailor(documentation, validation, Store(tmp_path / "w.sqlite"), submission)
    listed = [s for s in tailored["sources"] if s.get("origin") == "card"]
    assert {s["id"] for s in listed} == set(kept["evidence_refs"]) & {s["id"] for s in card_sources}
    assert len(listed) + len(tailored["sources_not_cited"]) == len(card_sources)
    assert [s["id"] for s in tailored["sources"][:2]] == ["workbook", "implementation"]


def test_no_agent_call_is_started_that_could_outlast_the_job(swap, tmp_path, monkeypatch):
    submission, validation, documentation = swap
    seen = []
    def call(role, request, config):
        seen.append((role, config["timeout"]))
        return {"response": tailor_swap(request) if role == "tailor" else {"contradictions": []}, "cost_usd": None}
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "call_agent", call)
    late = dr.tailor(documentation, validation, Store(tmp_path / "a.sqlite"), submission, time_left=10)
    assert late["tailoring"]["state"] == "unavailable" and "too little of the job's time budget was left" in late["tailoring"]["reason"]
    assert seen == []
    tight = dr.tailor(documentation, validation, Store(tmp_path / "b.sqlite"), submission, time_left=100)
    assert tight["tailoring"]["state"] == "tailored" and [role for role, _ in seen] == ["tailor"] * parts(documentation) + ["review"]
    assert all(timeout <= 100 for _, timeout in seen)


def test_a_review_that_failed_is_not_what_the_next_run_is_given(swap, tmp_path, monkeypatch):
    submission, validation, documentation = swap
    calls = []
    def call(role, request, config):
        calls.append(role)
        if role == "review" and calls.count("review") == 1: raise TimeoutError("timed out")
        return {"response": tailor_swap(request) if role == "tailor" else {"contradictions": []}, "cost_usd": None}
    monkeypatch.setenv("QM_DOCUMENTATION_AGENT", "1")
    monkeypatch.setattr(dr, "call_agent", call)
    store = Store(tmp_path / "w.sqlite")
    assert dr.tailor(documentation, validation, store, submission)["tailoring"]["review_error"] == "timed out"
    second = dr.tailor(documentation, validation, store, submission)
    assert calls == (["tailor"] * parts(documentation) + ["review"]) * 2 and second["tailoring"]["review_error"] is None
    assert "cached" not in second["tailoring"]


def test_a_cache_that_cannot_be_written_does_not_cost_the_result(swap, agent_on, tmp_path, monkeypatch):
    submission, validation, documentation = swap
    agent_on(tailor_swap)
    store = Store(tmp_path / "w.sqlite")
    put = store.put
    def locked(kind, payload, identifier=None):
        if kind == "documentation_tailoring": raise RuntimeError("database is locked")
        return put(kind, payload, identifier)
    monkeypatch.setattr(store, "put", locked)
    assert dr.tailor(documentation, validation, store, submission)["tailoring"]["state"] == "tailored"


def test_the_counts_are_of_the_document_as_printed(swap, agent_on, tmp_path):
    submission, validation, documentation = swap
    def review(request):
        return {"contradictions": [{"statement": "implemented:limitations:1", "problem": "not_about_this_workbook", "against": [],
                                    "explanation": "Background.", "action": "drop", "text": "", "name": "", "latex": "", "facts": []},
                                   {"statement": "recommendation:0", "problem": "unsupported", "against": [], "explanation": "x",
                                    "action": "drop", "text": "", "name": "", "latex": "", "facts": []}]}
    agent_on(tailor_swap, review)
    tailored = dr.tailor(documentation, validation, Store(tmp_path / "w.sqlite"), submission)
    t, counts = tailored["tailoring"], tailored["tailoring"]["counts"]
    printed = sum(len(tailored[k]) for k in ("equations", "methodology", "assumptions", "limitations",
                                             "calibration_statements", "conventions_statements"))
    assert counts["kept"] + counts["adapted"] + counts["unreviewed"] + counts["added"] == printed
    assert counts["kept"] + counts["adapted"] + counts["unreviewed"] + counts["dropped"] == counts["template_statements"]
    assert any(x["id"] == "implemented:limitations:1" and x["reason"] == "Background." for x in t["dropped"])
    # recommendation:0 names nothing; the one recommendation that passed the contract is still there.
    assert tailored["recommendations"] == ["Confirm the fixing lag, which the workbook does not store."]


def test_numbers_and_cells_are_read_the_way_they_are_written():
    tokens = lambda text: [n for n, _, _ in dr._number_tokens(text)]
    assert tokens("35bp over 3M JIBAR on leg1, cells B6:B45 and G6-G7") == [35.0, 3.0]
    assert tokens("tenors of 1,2,3 years; USD987,654,321.00; 15/03/2031") == [1.0, 2.0, 3.0, 987654321.0, 15.0, 3.0, 2031.0]
    assert tokens("250 million at 8.25% on 2026-10-12") == [250e6, 8.25, 2026.0, 10.0, 12.0]
    facts = [{"id": "a", "kind": "x", "text": "The curve is on Curve and the terms on Bob's Sheet.", "values": [250000000.0, 0.0825, 1.484e-07, 0.0],
              "cells": ["Curve!C:C", "'Bob''s Sheet'!B4"], "sheets": ["Curve", "Bob's Sheet"]}]
    ok = "A notional of 250 million at 8.25% (Curve!C5, 'Bob''s Sheet'!B4) agrees to about 1.5e-07."
    assert dr.check_text(ok, ["a"], facts) == []
    assert dr.check_text("It differs by 3e-7.", ["a"], facts) == ["states 3e-7, which the run record does not hold"]
    assert dr.check_text("It pays 17/32 of the rate.", ["a"], facts) == ["states 17, which the run record does not hold",
                                                                          "states 32, which the run record does not hold"]
    assert "on a sheet the run did not record" in dr.check_text("See DiscountCurve!D4.", ["a"], facts)[0]
    # A digest in a test's evidence once overflowed the reader and held a run's documentation.
    assert tokens("67e69551eac6af472b5510df5d252e3f737d40a5872b6d83") == []
    assert dr._numbers({"input_sha256": "0e400", "value": 4.25}) == [4.25]


def test_a_family_of_tests_with_two_outcomes_is_two_facts(swap):
    submission, validation, documentation = swap
    tests = [dict(t) for t in validation["tests"]]
    coupons = [t for t in tests if "_coupon_" in t["id"]]
    for t in coupons[:4]: t["status"] = "failed"
    ids = [f["id"] for f in dr.build_facts(documentation, {**validation, "tests": tests}, submission)]
    assert len(ids) == len(set(ids)) and sum(i.startswith("tests:leg_#_coupon_#") for i in ids) == 2


def test_a_search_summary_is_never_cited_and_a_statement_resting_on_one_says_so(agent_on, tmp_path):
    from conftest import make_card
    card = make_card("Vanilla interest rate swap")
    for source in card["sources"]:
        source["source_role"] = "discovery"; source["source_type"] = "AIOverview"
    submission = as_built_swap()
    validation = run_validation(submission)
    documentation = build_documentation(submission, validation, card)
    statements = dr.build_statements(documentation)
    card_statements = [s for s in statements if s["origin"] == "card" and s.get("evidence_refs")]
    assert card_statements and all(s["support"] == "search summary only" for s in card_statements)
    request = dr._request(statements, dr.build_facts(documentation, validation, submission))
    assert any(s.get("support") == "search summary only" for s in request["statements"])
    agent_on(keep_everything)
    tailored = dr.tailor(documentation, validation, Store(tmp_path / "w.sqlite"), submission)
    printed = [e for k in ("assumptions", "limitations", "methodology") for e in tailored[k] if e["basis"] == "researched"]
    assert printed and all(e.get("secondary_only") and not e.get("evidence_refs") for e in printed)
    assert not any(s.get("origin") == "card" for s in tailored["sources"])
    assert tailored["search_summaries_not_cited"] == len(card["sources"])
    html = render(snapshot(submission, validation, tailored))
    assert "its only source is a search summary, not a primary reference" in html
    assert "are search summaries, which are never cited as evidence" in html


def test_a_review_finding_on_an_equation_is_labelled_by_its_name(swap):
    submission, validation, documentation = swap
    statements, facts = dr.build_statements(documentation), dr.build_facts(documentation, validation, submission)
    document, _ = dr.apply_tailoring(statements, facts, keep_everything(dr._request(statements, facts)))
    equation = next(s for s in document if s["section"] == "equations")
    response = {"contradictions": [{"statement": equation["id"], "problem": "contradicts_record", "against": ["model"],
                                    "explanation": "Wrong.", "action": "drop", "text": "", "name": "", "latex": "", "facts": []}]}
    _, _, findings = dr.apply_review(document, {"recommendations": []}, facts, response)
    assert findings[0]["name"] == equation["name"]
    html = render(snapshot(submission, validation, {**documentation, "tailoring": {
        "state": "tailored", "counts": {}, "review": findings, "dropped": [], "model": "m"}}))
    assert f"Equations: {equation['name']}" in html and "\\(" not in html.split("How this documentation was written")[1].split("Removed")[0]


def test_scientific_notation_is_one_number_however_it_is_written():
    facts = [{"id": "a", "kind": "x", "text": "The difference is -8.881784197001252e-14.", "values": [-8.881784197001252e-14]}]
    for text in (r"They differ by about \(-8.9\times10^{-14}\).", "They differ by about -8.9 × 10^-14.", "They differ by -8.9e-14."):
        assert dr.check_text(text, ["a"], facts) == [], text
    assert dr.check_text(r"They differ by \(-7.1\times10^{-14}\).", ["a"], facts) == ["states -7.1e-14, which the run record does not hold"]
