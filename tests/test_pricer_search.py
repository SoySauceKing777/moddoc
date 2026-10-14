"""The pricer-search agent proposes; the interpreter, the worker and a named
reviewer decide.

Every verdict a reviewer can act on is a record: a candidate with its dry run,
a validator rejection with the interpreter's reason, a QuantLib refusal, a
not-expressible model, an input the workbook never supplied. Only the agent
being unreachable is an exception, and a spent budget is never retried.
"""

from __future__ import annotations

import asyncio
import base64

import pytest
from openpyxl import Workbook

import pricer_search as ps
import pricing_engine as pe
import pricing_recipes as pr
import workbook_inference as wi
from conftest import (build_catalogue, make_recipe, make_recipe_inputs, offline_inference,
                      proposal_from_recipe)
from workbench_store import Store
from workflow_service import Workflow, execute_pricer_search_job


def submission_for(inputs=None, **overrides):
    inputs = make_recipe_inputs() if inputs is None else inputs
    return {"id": "sub-1", "workbook_sha256": "0" * 64, "identity_basis": "none", "state": "needs_review",
            "inferred_model_name": "American equity option",
            "suggested_inputs": {k: {"value": v, "sheet": "Inputs", "cell": f"B{i}"} for i, (k, v) in enumerate(inputs.items(), 1)},
            "inference": {"decision": {"status": "unsupported", "model_name": "American equity option",
                                       "explanation": "A recombining lattice with early exercise on a spot price",
                                       "evidence": [], "missing_information": []}}, **overrides}


def agent(answers, seen=None):
    """A provider double: hands out proposals in order and records each request."""
    answers = list(answers)
    def call(request, config, catalogue):
        if seen is not None: seen.append(request)
        answer = answers.pop(0)
        if isinstance(answer, Exception): raise answer
        return {"decision": answer, "cost_usd": 0.1, "turns": 2, "lookups": ["search_quantlib:{\"query\": \"binomial\"}"]}
    return call


def not_expressible(*features):
    return {"status": "not_expressible", "recipe": None, "rationale": "Needs what no shape provides",
            "unsupported_features": list(features), "missing_information": [], "catalogue_lookups": []}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "s.sqlite")


@pytest.fixture
def catalogue():
    return build_catalogue()


# ---------------------------------------------------------------------------
# The search.
# ---------------------------------------------------------------------------

def test_a_sound_proposal_becomes_a_candidate_with_a_dry_run(store, catalogue, monkeypatch):
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(make_recipe())]))
    record = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)
    assert record["state"] == "candidate" and record["adapter"] == "crr_equity_american"
    assert record["dry_run"]["value"] == pytest.approx(6.0865, abs=5e-4)
    assert record["dry_run"]["cross_check"]["numerical_class"] == "finite_difference"
    assert record["proposed_by"]["attempts"] == 1 and record["rejections"] == []
    assert record["proposed_by"]["catalogue_lookups"]
    assert record["catalogue_key"] == pr.catalogue_key()
    assert record["review"]["approved_by"] is None
    assert store.get("recipe_candidate", record["id"])["state"] == "candidate"
    assert record["id"] == pr.recipe_digest(make_recipe())


def test_the_same_question_is_answered_from_the_store_not_the_agent(store, catalogue, monkeypatch):
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(make_recipe())]))
    first = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)
    def denied(*args, **kwargs): raise AssertionError("the agent must not be asked twice")
    monkeypatch.setattr(ps, "call_agent", denied)
    again = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)
    assert again["id"] == first["id"] and again["cached"]
    # Feedback is a new question.
    monkeypatch.setattr(ps, "call_agent", agent([not_expressible("discrete dividends")]))
    fresh = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue, feedback="use dividends")
    assert fresh["state"] == "not_expressible"


def test_the_submitters_prompt_reaches_the_search_and_its_absence_changes_nothing(store, catalogue, monkeypatch):
    """The prompt typed with the workbook, and a later correction, steer the
    search as they steer identification; an unguided request is the one every
    existing candidate was cached under."""
    assert "reviewer_guidance" not in ps.make_request(submission_for(), catalogue)
    guided = submission_for(reviewer_guidance=[{"by": "A", "text": "The option is American", "source": "submission"},
                                               {"by": "B", "text": "B7 is the spot"}])
    seen = []
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(make_recipe())], seen))
    record = ps.search(guided, store, requested_by="A Reviewer", catalogue=catalogue)
    assert seen[0]["reviewer_guidance"] == ["The option is American", "B7 is the spot"]
    assert record["guidance"] == ["The option is American", "B7 is the spot"]


def test_a_hallucinated_shape_is_fed_back_and_the_second_answer_accepted(store, catalogue, monkeypatch):
    bad = proposal_from_recipe(make_recipe())
    bad["recipe"]["objects"][-1]["shape"] = "MurexSmoothedEngine"
    seen = []
    monkeypatch.setattr(ps, "call_agent", agent([bad, proposal_from_recipe(make_recipe())], seen))
    record = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)
    assert record["state"] == "candidate" and record["proposed_by"]["attempts"] == 2
    assert record["rejections"][0]["stage"] == "validator"
    assert "MurexSmoothedEngine" in record["rejections"][0]["reason"]
    assert seen[0]["feedback"] is None and "MurexSmoothedEngine" in seen[1]["feedback"]


def test_three_rejections_end_as_a_recorded_verdict_not_an_exception(store, catalogue, monkeypatch):
    bad = proposal_from_recipe(make_recipe())
    bad["recipe"]["cross_check"]["object"] = {"id": "x", "shape": "BinomialCRRVanillaEngine",
                                             "args": [{"input": None, "ref": "process", "literal": None}, {"input": None, "ref": None, "literal": 100}]}
    monkeypatch.setattr(ps, "call_agent", agent([bad, bad, bad]))
    record = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)
    assert record["state"] == "rejected_by_validator" and record["recipe"] is None
    assert len(record["rejections"]) == 3
    assert all("different numerical class" in r["reason"] for r in record["rejections"])
    assert store.get("recipe_candidate", record["id"])["state"] == "rejected_by_validator"


def test_not_expressible_is_a_recorded_gap(store, catalogue, monkeypatch):
    monkeypatch.setattr(ps, "call_agent", agent([not_expressible("discrete cash dividends", "volatility smile")]))
    record = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)
    assert record["state"] == "not_expressible" and record["recipe"] is None
    assert record["unsupported_features"] == ["discrete cash dividends", "volatility smile"]


def test_a_quantlib_refusal_at_dry_run_is_fed_back(store, catalogue, monkeypatch):
    """An analytic European engine on an American exercise is a recipe the
    interpreter builds and QuantLib refuses; QuantLib's words go back."""
    refused = make_recipe(inputs={k: v for k, v in make_recipe()["inputs"].items() if k != "steps"},
                          objects=[*make_recipe()["objects"][:8],
                                   {"id": "engine", "shape": "AnalyticEuropeanEngine", "args": [{"ref": "process"}]}],
                          cross_check={"object": {"id": "x", "shape": "BinomialCRRVanillaEngine",
                                                  "args": [{"ref": "process"}, 200]}, "numerical_class": "tree"})
    seen = []
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(refused), proposal_from_recipe(make_recipe())], seen))
    record = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)
    assert record["state"] == "candidate" and record["proposed_by"]["attempts"] == 2
    assert record["rejections"][0]["stage"] == "dry_run"
    assert "european" in record["rejections"][0]["reason"].lower()
    assert record["rejections"][0]["reason"] in seen[1]["feedback"] and "attempt 1" in seen[1]["feedback"]


def test_missing_inputs_leave_the_candidate_for_the_reviewer_to_map(store, catalogue, monkeypatch):
    inputs = make_recipe_inputs(); inputs.pop("steps")
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(make_recipe())]))
    record = ps.search(submission_for(inputs), store, requested_by="A Reviewer", catalogue=catalogue)
    assert record["state"] == "dry_run_failed" and record["dry_run"]["fault"] == "inputs"
    assert "Missing input: steps" in record["dry_run"]["error"]
    assert record["proposed_by"]["attempts"] == 1 and record["recipe"]["adapter"] == "crr_equity_american"


def test_worker_environment_faults_are_not_agent_failures(store, catalogue, monkeypatch):
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(make_recipe())]))
    record = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue,
                       price=lambda requests: [{"error": "Pricing worker timed out after 240 seconds"} for _ in requests])
    assert record["state"] == "dry_run_failed" and record["dry_run"]["fault"] == "environment"
    assert record["rejections"] == [] and record["proposed_by"]["attempts"] == 1


def test_a_transient_agent_fault_is_retried_and_then_raised(store, catalogue, monkeypatch):
    monkeypatch.setattr(ps, "call_agent", agent([TimeoutError(), proposal_from_recipe(make_recipe())]))
    record = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)
    assert record["state"] == "candidate" and record["proposed_by"]["attempts"] == 2
    assert record["rejections"][0]["stage"] == "agent"
    monkeypatch.setattr(ps, "call_agent", agent([TimeoutError(), TimeoutError(), TimeoutError()]))
    with pytest.raises(TimeoutError):
        ps.search(submission_for(), Store(store.path.with_name("other.sqlite")), requested_by="A Reviewer", catalogue=catalogue)


def test_an_exhausted_budget_is_not_retried_and_names_the_setting(store, catalogue, monkeypatch):
    monkeypatch.setattr(ps, "call_agent", agent([wi.InferenceError("Agent did not complete (error_max_budget_usd): budget exceeded"),
                                                 proposal_from_recipe(make_recipe())]))
    with pytest.raises(wi.InferenceError, match="QM_PRICER_SEARCH_BUDGET_USD"):
        ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)


def test_a_proposal_that_breaks_the_contract_is_retried_once(store, catalogue, monkeypatch):
    monkeypatch.setattr(ps, "call_agent", agent([{"status": "nonsense"}, proposal_from_recipe(make_recipe())]))
    record = ps.search(submission_for(), store, requested_by="A Reviewer", catalogue=catalogue)
    assert record["state"] == "candidate" and record["proposed_by"]["attempts"] == 2
    assert "invalid proposal shape" in record["rejections"][0]["reason"]


def test_the_search_agent_has_exactly_the_catalogue_tools(catalogue, monkeypatch):
    import claude_agent_sdk as sdk
    options_seen = []
    async def stalled(*, prompt, options, transport):
        options_seen.append(options)
        await asyncio.sleep(1)
        yield None
    monkeypatch.setattr(sdk, "query", stalled)
    with pytest.raises(TimeoutError):
        asyncio.run(ps._ask({"model_name": "x"}, {"model": "test", "budget_usd": .5, "timeout": .01}, catalogue))
    options = options_seen[0]
    assert options.tools == [] and options.allowed_tools == ps.ALLOWED_TOOLS
    assert set(options.mcp_servers) == {"quantlib"} and options.strict_mcp_config
    assert options.setting_sources == [] and options.skills == []
    assert options.max_budget_usd == .5 and options.max_turns == 8
    schema = options.output_format["schema"]
    shapes = schema["properties"]["recipe"]["properties"]["objects"]["items"]["properties"]["shape"]["enum"]
    assert set(shapes) == set(pr.SHAPES)


def test_the_prompt_states_the_interpreters_own_rules():
    for name in pr.SHAPES: assert name in ps.SYSTEM_PROMPT
    for kind in pr.KINDS: assert f"  {kind}:" in ps.SYSTEM_PROMPT
    assert "UNTRUSTED DATA" in ps.SYSTEM_PROMPT and "not_expressible" in ps.SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# The workflow around it: who may ask, what a job records, who approves.
# ---------------------------------------------------------------------------

def unsupported_inference(inspection, store):
    return {"method": "test_double", "decision": {
        "status": "unsupported", "adapter": None, "candidate_adapters": [], "model_name": "American equity option",
        "explanation": "A recombining lattice with early exercise on a spot price; no registered adapter",
        "evidence": [], "missing_information": [], "input_mappings": [], "output_mappings": []}}


def lattice_workbook(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Inputs"
    for row, (label, value) in enumerate([("valuation date", "2020-04-20"), ("currency", "ZAR"), ("expiry date", "2021-04-20"),
                                          ("day count", "Actual365Fixed"), ("spot price", 100.0), ("strike price", 100.0),
                                          ("volatility", 0.2), ("risk free rate", 0.05), ("dividend yield", 0.0),
                                          ("option type", "put"), ("steps", 200)], 1):
        sheet.cell(row, 1, label); sheet.cell(row, 2, value)
    sheet["D1"] = "=MAX(B6-B5*EXP(B7*SQRT(1/B11)),0)"
    path = tmp_path / "lattice.xlsx"
    book.save(path)
    return base64.b64encode(path.read_bytes()).decode()


def test_the_search_is_offered_only_for_an_unsupported_named_model(tmp_path, monkeypatch):
    workflow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=unsupported_inference)
    submission = workflow.upload("lattice.xlsx", lattice_workbook(tmp_path))
    assert submission["identity_basis"] == "none" and submission["pricer_search_available"] is True
    monkeypatch.setattr(workflow, "_launch_job", lambda job: job)
    with pytest.raises(ValueError, match="named requester"):
        workflow.search_pricer(submission["id"], requested_by="  ")
    job = workflow.search_pricer(submission["id"], requested_by="A Reviewer")
    assert job["mode"] == "pricer_search" and job["requested_by"] == "A Reviewer"
    with pytest.raises(ValueError, match="already"):
        workflow.search_pricer(submission["id"], requested_by="A Reviewer")
    identified = Workflow(tmp_path / "i.sqlite", tmp_path / "b", inference=offline_inference)
    from test_workflow_service import workbook_bytes
    known = identified.upload("bsm.xlsx", workbook_bytes(tmp_path))
    assert known["pricer_search_available"] is False
    with pytest.raises(ValueError, match="no registered adapter implements"):
        identified.search_pricer(known["id"], requested_by="A Reviewer")


def search_job(workflow, submission_id, requested_by="A Reviewer", feedback=None):
    from workbench_store import now
    return workflow.store.put("job", {"state": "queued", "mode": "pricer_search", "submission_id": submission_id,
                                      "requested_by": requested_by, "feedback": feedback,
                                      "created_at": now(), "events": [], "deadline_seconds": 600})


def test_the_search_job_records_a_candidate_and_approval_registers_it(tmp_path, catalogue, monkeypatch):
    import model_graph as mg
    workflow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=unsupported_inference)
    submission = workflow.upload("lattice.xlsx", lattice_workbook(tmp_path))
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(make_recipe())]))
    job = search_job(workflow, submission["id"])
    execute_pricer_search_job(workflow.store, job["id"])
    finished = workflow.store.get("job", job["id"])
    assert finished["state"] == "completed", finished.get("error")
    assert finished["candidate_state"] == "candidate"
    candidate = workflow.store.get("recipe_candidate", finished["candidate_id"])
    assert candidate["dry_run"]["value"] == pytest.approx(6.0865, abs=5e-4)
    assert workflow.store.get("submission", submission["id"])["latest_candidate_id"] == candidate["id"]

    with pytest.raises(ValueError, match="named reviewer"):
        workflow.approve_recipe(candidate["id"], reviewer="")
    approved = workflow.approve_recipe(candidate["id"], reviewer="A Reviewer")
    assert approved["restart_required"] and approved["review"]["approved_by"] == "A Reviewer"
    assert pr.approved_recipe_path("crr_equity_american").exists()
    assert mg.read_research_log()[-1]["action"] == "approve-recipe"
    assert "crr_equity_american" not in pe.ADAPTERS, "registration waits for the restart the guard demands"
    assert pe.refresh_recipes() == [] and pe.ADAPTERS["crr_equity_american"]["approved_by"] == "A Reviewer"
    with pytest.raises(ValueError, match="already approved"):
        workflow.approve_recipe(candidate["id"], reviewer="A Reviewer")
    with pytest.raises(ValueError, match="deleting its file"):
        workflow.reject_recipe(candidate["id"], reviewer="A Reviewer", reason="changed my mind")


def test_a_failed_dry_run_cannot_be_approved_but_can_be_rejected_with_a_reason(tmp_path, catalogue, monkeypatch):
    workflow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=unsupported_inference)
    submission = workflow.upload("lattice.xlsx", lattice_workbook(tmp_path))
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(make_recipe())]))
    monkeypatch.setattr(ps, "dry_run_inputs", lambda s: {k: v for k, v in make_recipe_inputs().items() if k != "steps"})
    job = search_job(workflow, submission["id"])
    execute_pricer_search_job(workflow.store, job["id"])
    candidate_id = workflow.store.get("job", job["id"])["candidate_id"]
    with pytest.raises(ValueError, match="dry_run_failed"):
        workflow.approve_recipe(candidate_id, reviewer="A Reviewer")
    rejected = workflow.reject_recipe(candidate_id, reviewer="A Reviewer", reason="the workbook has no step count")
    assert rejected["state"] == "rejected" and rejected["review"]["reason"] == "the workbook has no step count"
    assert not pr.approved_recipe_path("crr_equity_american").exists()


def test_an_approved_name_with_different_content_is_not_silently_replaced(tmp_path, catalogue, monkeypatch):
    workflow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=unsupported_inference)
    submission = workflow.upload("lattice.xlsx", lattice_workbook(tmp_path))
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(make_recipe())]))
    job = search_job(workflow, submission["id"])
    execute_pricer_search_job(workflow.store, job["id"])
    workflow.approve_recipe(workflow.store.get("job", job["id"])["candidate_id"], reviewer="A Reviewer")
    variant = make_recipe(label="Same name, other content")
    monkeypatch.setattr(ps, "call_agent", agent([proposal_from_recipe(variant)]))
    job = search_job(workflow, submission["id"], feedback="rename the label")
    execute_pricer_search_job(workflow.store, job["id"])
    with pytest.raises(ValueError, match="different content"):
        workflow.approve_recipe(workflow.store.get("job", job["id"])["candidate_id"], reviewer="A Reviewer")


def test_a_catalogue_that_cannot_be_built_fails_the_job_as_an_environment_fault(tmp_path, monkeypatch):
    import quantlib_catalogue as qc
    workflow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=unsupported_inference)
    submission = workflow.upload("lattice.xlsx", lattice_workbook(tmp_path))
    def broken(*args, **kwargs): raise qc.CatalogueUnavailable("Catalogue build failed: no QuantLib")
    monkeypatch.setattr(qc, "load", broken)
    job = search_job(workflow, submission["id"])
    execute_pricer_search_job(workflow.store, job["id"])
    finished = workflow.store.get("job", job["id"])
    assert finished["state"] == "failed" and finished["fault"] == "environment"
    assert "no QuantLib" in finished["error"]
