"""One submission as one conversation.

What this guards: the reviewer sees what the framework found in plain terms,
can correct or confirm the identification under their own name, and can ask
about a run - and nothing is ever done for them. A question is answered, never
acted on; a suggested action is a button, not an effect; a correction is
recorded with who made it and reaches the next identification.
"""
from __future__ import annotations

import pytest

import thread_assistant
import workbook_inference as wi
import workflow_threads as wt
from conftest import offline_inference
from test_workflow_service import presumed_inference, workbook_bytes
from workbench_store import Store
from workflow_service import Workflow


def flow_with(tmp_path, inference=offline_inference):
    flow = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=inference)
    launched = []
    def launch(job):
        launched.append(job)
        return job
    flow._launch_job = launch          # no worker subprocess in these tests
    flow.launched = launched
    return flow


def kinds(thread):
    return [item["kind"] for item in thread["items"]]


# ---------------------------------------------------------------------------
# Plain-language readings.
# ---------------------------------------------------------------------------

def test_blocked_cells_calling_one_function_read_as_one_problem():
    groups = wt.group_blockers([f"Greeks!J{row}: unsupported ['MTHNORMAL']" for row in range(18, 45)]
                               + ["Package contains custom XML parts (inert under AutomationSecurity=3 but requires review)",
                                  "Circular reference on Pricing!B4"])
    assert len(groups) == 3
    first = groups[0]
    assert first["title"] == "27 cells call MTHNORMAL"
    assert first["count"] == 27 and len(first["cells"]) == 8 and first["more"] == 19
    assert "VBA" in first["meaning"]
    assert groups[1]["title"] == "The package carries custom XML metadata"
    assert "cannot compute" in groups[1]["meaning"]
    assert "iteration" in groups[2]["meaning"]


def test_a_single_blocked_cell_is_named():
    [group] = wt.group_blockers(["Pricing!D4: unsupported ['XLLFN']"])
    assert group["title"] == "Pricing!D4 calls XLLFN"


def test_a_budget_stop_is_explained_and_offers_a_larger_budget():
    error = ("Inference agent unavailable (ResultError: Claude Code returned an error result: "
             "Reached maximum budget ($0.5) (exit code: 1))")
    problem = wt.inference_problem(error)
    assert problem["kind"] == "budget"
    assert "$0.5" in problem["meaning"]
    sub = {"state": "needs_review", "inference": {"error": error}}
    actions = wt.next_actions(sub, [], [])
    assert actions[0]["budget_usd"] == 1.5
    assert all(a["action"] == "reidentify" for a in actions)


# ---------------------------------------------------------------------------
# The thread.
# ---------------------------------------------------------------------------

def test_an_upload_reads_as_upload_inspection_identification(tmp_path):
    flow = flow_with(tmp_path)
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    thread = flow.thread(submission["id"])
    assert kinds(thread) == ["upload", "inspection", "identification"]
    identification = thread["items"][2]
    assert identification["state"] == "decided" and identification["basis"] == "established"
    assert identification["adapter"] == "black_scholes_merton"
    # The identification is kept as its own record, so a later one cannot erase it.
    assert [m["kind"] for m in flow.store.list("thread_message")] == ["identification"]
    assert thread["actions"][0]["action"] == "analyse"
    # Steps and notes are separate channels: nothing unavailable is a button.
    assert thread["notes"] == []
    assert thread["status"]["label"] == "Ready to validate"
    assert flow.threads()[0]["id"] == submission["id"]


def test_a_presumed_identity_asks_for_confirmation_and_confirming_runs_under_the_name(tmp_path):
    flow = flow_with(tmp_path, presumed_inference())
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    thread = flow.thread(submission["id"])
    assert thread["status"]["label"] == "Needs your confirmation"
    assert thread["actions"][0]["action"] == "confirm"
    with pytest.raises(ValueError):
        flow.confirm(submission["id"], reviewer=" ")
    job = flow.confirm(submission["id"], reviewer="A Reviewer")
    assert job["reviewed_by"] == "A Reviewer"
    thread = flow.thread(submission["id"])
    assert "confirmation" in kinds(thread)
    assert kinds(thread)[-1] == "analysis"
    assert thread["busy"] and thread["actions"] == []


def test_an_unsupported_model_cannot_be_confirmed(tmp_path):
    flow = flow_with(tmp_path, presumed_inference(status="unsupported", adapter=None, candidate_adapters=[],
                                                  model_name="Bermudan swaption"))
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    with pytest.raises(ValueError):
        flow.confirm(submission["id"], reviewer="A Reviewer")
    assert flow.thread(submission["id"])["status"]["label"] == "No registered pricer"


def test_a_failed_identification_is_a_problem_with_a_way_forward(tmp_path):
    def broke(inspection, store):
        return {"error": "Inference agent unavailable (ResultError: Reached maximum budget ($0.5))"}
    flow = flow_with(tmp_path, broke)
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    thread = flow.thread(submission["id"])
    identification = thread["items"][-1]
    assert identification["state"] == "failed"
    assert identification["problem"]["title"] == "Identification ran out of budget"
    assert thread["status"]["label"] == "Identification failed"
    assert thread["actions"][0]["label"] == "Retry with a $1.50 budget"


def test_auto_analyse_runs_only_an_established_identity(tmp_path):
    flow = flow_with(tmp_path)
    flow.upload("model.xlsx", workbook_bytes(tmp_path), auto_analyse=True)
    assert len(flow.launched) == 1
    (tmp_path / "p").mkdir()
    presumed = flow_with(tmp_path / "p", presumed_inference())
    presumed.upload("model.xlsx", workbook_bytes(tmp_path), auto_analyse=True)
    assert presumed.launched == []


def test_deferred_auto_analyse_waits_for_the_identification(tmp_path):
    flow = flow_with(tmp_path)
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path), defer_inference=True, auto_analyse=True)
    assert flow.thread(submission["id"])["items"][-1]["kind"] in ("identification", "analysis")
    flow.wait_for_inference(submission["id"])
    assert len(flow.launched) == 1
    assert kinds(flow.thread(submission["id"])) == ["upload", "inspection", "identification", "analysis"]


# ---------------------------------------------------------------------------
# Corrections reach the next identification, under a name.
# ---------------------------------------------------------------------------

def test_a_correction_is_recorded_and_reaches_the_identification(tmp_path):
    seen = []
    def infer(inspection, store):
        seen.append((inspection.get("reviewer_guidance"), inspection.get("inference_budget_usd")))
        return offline_inference(inspection, store)
    flow = flow_with(tmp_path, infer)
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    with pytest.raises(ValueError):
        flow.reinspect(submission["id"], guidance="It is on the Pricing sheet")          # no name
    with pytest.raises(ValueError):
        flow.reinspect(submission["id"], requested_by="A Reviewer", budget_usd=9)      # over $5
    record = flow.reinspect(submission["id"], guidance="It is on the Pricing sheet", requested_by="A Reviewer",
                            budget_usd=1.5)
    assert seen[-1][0][0]["text"] == "It is on the Pricing sheet" and seen[-1][0][0]["by"] == "A Reviewer"
    assert seen[-1][1] == 1.5
    # The budget was for that one identification; the guidance stays.
    assert "inference_budget_usd" not in record
    assert record["reviewer_guidance"][0]["by"] == "A Reviewer"
    thread = flow.thread(submission["id"])
    assert kinds(thread) == ["upload", "inspection", "identification", "correction", "identification"]
    first, correction, second = thread["items"][2], thread["items"][3], thread["items"][4]
    assert first["superseded"] and not second["superseded"]
    assert correction["author"] == "A Reviewer" and correction["budget_usd"] == 1.5
    assert second["guidance"] == ["It is on the Pricing sheet"]
    # A second correction sees the first as well.
    flow.reinspect(submission["id"], guidance="B7 is the forward", requested_by="B Reviewer")
    assert [g["text"] for g in seen[-1][0]] == ["It is on the Pricing sheet", "B7 is the forward"]


def test_a_note_submitted_with_the_workbook_steers_the_first_identification(tmp_path):
    """The prompt typed with the upload is the submitter's guidance from the
    start - the first reading follows it, rather than a second paid one."""
    seen = []
    def infer(inspection, store):
        seen.append(inspection.get("reviewer_guidance"))
        return offline_inference(inspection, store)
    flow = flow_with(tmp_path, infer)
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path), note="  The option is on the Pricing sheet ",
                             submitted_by="A Reviewer")
    assert seen[0][0]["text"] == "The option is on the Pricing sheet" and seen[0][0]["by"] == "A Reviewer"
    assert seen[0][0]["source"] == "submission"
    assert submission["submission_note"]["text"] == "The option is on the Pricing sheet"
    thread = flow.thread(submission["id"])
    upload, identification = thread["items"][0], thread["items"][2]
    assert upload["note"] == "The option is on the Pricing sheet" and upload["author"] == "A Reviewer"
    assert identification["guidance"] == ["The option is on the Pricing sheet"]
    # A later correction is added after it; the submitted note stays first.
    flow.reinspect(submission["id"], guidance="B7 is the forward", requested_by="B Reviewer")
    assert [g["text"] for g in seen[-1]] == ["The option is on the Pricing sheet", "B7 is the forward"]


def test_a_note_is_signed_bounded_and_optional(tmp_path):
    seen = []
    def infer(inspection, store):
        seen.append(inspection.get("reviewer_guidance"))
        return offline_inference(inspection, store)
    flow = flow_with(tmp_path, infer)
    with pytest.raises(ValueError, match="name"):
        flow.upload("model.xlsx", workbook_bytes(tmp_path), note="Pricing sheet")
    with pytest.raises(ValueError, match="2000"):
        flow.upload("model.xlsx", workbook_bytes(tmp_path), note="x" * 2001, submitted_by="A")
    assert not list((tmp_path / "a").glob("*.xlsx")), "a refused upload leaves no artifact"
    plain = flow.upload("model.xlsx", workbook_bytes(tmp_path), note="   ", submitted_by="A")
    assert seen == [None], "no note, no guidance: the request is today's, and its cached decision is found"
    assert "submission_note" not in plain and flow.thread(plain["id"])["items"][0]["note"] is None
    deferred = flow.upload("model.xlsx", workbook_bytes(tmp_path), defer_inference=True, note="Use Pricing",
                           submitted_by="A Reviewer")
    assert deferred["reviewer_guidance"][0]["text"] == "Use Pricing"
    flow.wait_for_inference(deferred["id"])
    assert seen[-1][0]["text"] == "Use Pricing"
    assert flow.store.get("submission", deferred["id"])["reviewer_guidance"][0]["source"] == "submission"


def test_guidance_changes_the_request_only_when_there_is_some(tmp_path):
    from workbook_execution import inspect_workbook
    path = tmp_path / "book.xlsx"
    import base64
    path.write_bytes(base64.b64decode(workbook_bytes(tmp_path)))
    inspection = inspect_workbook(path)
    plain = wi.make_request(inspection)
    assert "reviewer_guidance" not in plain
    assert wi.make_request({**inspection, "reviewer_guidance": []}) == plain
    guided = wi.make_request({**inspection, "reviewer_guidance": [{"by": "A", "text": "Use the Pricing sheet"}]})
    assert guided["reviewer_guidance"] == ["Use the Pricing sheet"]


def test_the_downstream_agents_read_the_prompt_then_every_correction():
    """What the pricer search and the screenshot reader are given. An evidence
    upload has no identification to correct, and stores only its prompt."""
    assert wi.guidance_texts({}) == []
    assert wi.guidance_texts({"submission_note": {"by": "A", "text": "Use Trade"}}) == ["Use Trade"]
    assert wi.guidance_texts({"submission_note": {"by": "A", "text": "Use Trade"},
                              "reviewer_guidance": [{"by": "A", "text": "Use Trade", "source": "submission"},
                                                    {"by": "B", "text": "B7 is the forward"}]}) == ["Use Trade", "B7 is the forward"]


def test_a_raised_budget_reaches_the_agent_and_guidance_is_prefaced(tmp_path, monkeypatch):
    from workbook_execution import inspect_workbook
    import base64
    path = tmp_path / "book.xlsx"
    path.write_bytes(base64.b64decode(workbook_bytes(tmp_path)))
    inspection = inspect_workbook(path)
    configs = []
    def provider(request, config):
        configs.append((config, request))
        raise wi.InferenceError("refused")
    monkeypatch.setattr(wi, "call_agent", provider)
    wi.infer({**inspection, "inference_budget_usd": 1.5,
              "reviewer_guidance": [{"by": "A", "text": "Pricing sheet"}]}, Store(tmp_path / "s.sqlite"))
    assert configs[0][0]["budget_usd"] == 1.5
    assert configs[0][1]["reviewer_guidance"] == ["Pricing sheet"]
    with pytest.raises(wi.InferenceError):
        wi.budget_override({"inference_budget_usd": 0})


# ---------------------------------------------------------------------------
# Questions are answered, never acted on.
# ---------------------------------------------------------------------------

def answering(monkeypatch, response):
    contexts = []
    def provider(context, config):
        contexts.append(context)
        return {"response": response, "cost_usd": 0.02}
    monkeypatch.setattr(thread_assistant, "call_agent", provider)
    return contexts


def test_a_question_is_answered_from_the_record_with_a_suggestion_only(tmp_path, monkeypatch):
    flow = flow_with(tmp_path, presumed_inference())
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    contexts = answering(monkeypatch, {"answer": "It is presumed because the second leg is never valued.",
                                       "suggested_action": {"kind": "confirm_identity", "guidance": "",
                                                            "budget_usd": 0, "reason": "You said it is right."}})
    with pytest.raises(ValueError):
        flow.ask(submission["id"], author="", text="Why presumed?")
    message = flow.ask(submission["id"], author="A Reviewer", text="Why presumed? It is a plain BSM call.")
    answered = flow.wait_for_answer(message["id"])
    assert answered["state"] == "answered"
    assert answered["answer"]["action"]["kind"] == "confirm_identity"
    context = contexts[0]
    assert context["question"]["text"].startswith("Why presumed?")
    assert context["identification"]["identity_basis"] == "presumed"
    assert "The second leg is never valued" in context["identification"]["missing_information"]
    # Nothing was done: no job, the identity is still presumed.
    assert flow.launched == []
    assert flow.store.get("submission", submission["id"])["identity_basis"] == "presumed"
    thread = flow.thread(submission["id"])
    assert kinds(thread)[-2:] == ["question", "answer"]
    assert "second leg" in thread["items"][-1]["text_html"]


def test_an_action_the_run_cannot_take_is_dropped(tmp_path, monkeypatch):
    flow = flow_with(tmp_path, presumed_inference(status="unsupported", adapter=None, candidate_adapters=[],
                                                  model_name="Bermudan swaption"))
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    answering(monkeypatch, {"answer": "No registered pricer implements it.",
                            "suggested_action": {"kind": "confirm_identity", "guidance": "", "budget_usd": 0, "reason": ""}})
    answered = flow.wait_for_answer(flow.ask(submission["id"], author="A", text="Can I confirm?")["id"])
    assert answered["answer"]["action"] is None


def test_a_suggested_reidentification_carries_its_guidance(tmp_path, monkeypatch):
    flow = flow_with(tmp_path, presumed_inference())
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    answering(monkeypatch, {"answer": "I can re-identify with that.",
                            "suggested_action": {"kind": "reidentify", "guidance": "The model is on Pricing; D1 is the premium.",
                                                 "budget_usd": 9, "reason": "You named the sheet."}})
    answered = flow.wait_for_answer(flow.ask(submission["id"], author="A", text="It's on Pricing")["id"])
    action = answered["answer"]["action"]
    assert action["kind"] == "reidentify" and action["guidance"].startswith("The model is on Pricing")
    assert action["budget_usd"] is None        # outside (0, 2]: dropped, not clamped


def test_a_failed_answer_is_shown_as_failed_and_questions_do_not_pile_up(tmp_path, monkeypatch):
    flow = flow_with(tmp_path)
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    def broken(context, config): raise thread_assistant.AssistantError("The assistant did not complete (error)")
    monkeypatch.setattr(thread_assistant, "call_agent", broken)
    answered = flow.wait_for_answer(flow.ask(submission["id"], author="A", text="Why?")["id"])
    assert answered["state"] == "failed" and "did not complete" in answered["answer"]["error"]
    item = flow.thread(submission["id"])["items"][-1]
    assert item["kind"] == "answer" and item["state"] == "failed"
    flow.store.put("thread_message", {"submission_id": submission["id"], "kind": "question", "state": "pending",
                                      "text": "x", "author": "A", "created_at": "2099"})
    with pytest.raises(ValueError):
        flow.ask(submission["id"], author="A", text="Another?")


def test_a_reviewer_question_has_no_turn_cap(monkeypatch):
    import asyncio
    import claude_agent_sdk as sdk
    options_seen = []
    async def stalled(*, prompt, options, transport):
        options_seen.append(options)
        await asyncio.sleep(1)
        yield None
    monkeypatch.setattr(sdk, "query", stalled)
    with pytest.raises(TimeoutError):
        asyncio.run(thread_assistant._ask({}, {"model": "test", "budget_usd": .1, "timeout": .01}))
    assert options_seen[0].max_turns is None and options_seen[0].tools == []


def test_a_reply_is_its_prose_and_at_most_one_action_line():
    parse = thread_assistant.parse_reply
    plain = parse("The two failures are Workbook At Expiry and Workbook Zero Volatility.\n\nBoth are #DIV/0! in Pricing!E7.")
    assert plain["answer"].endswith("Pricing!E7.") and plain["suggested_action"]["kind"] == "none"
    suggested = parse('It is on Pricing.\nACTION {"kind": "reidentify", "guidance": "The model is on Pricing.", '
                      '"budget_usd": 0, "reason": "You named the sheet."}')
    assert suggested["answer"] == "It is on Pricing."
    assert suggested["suggested_action"]["kind"] == "reidentify"
    assert suggested["suggested_action"]["guidance"] == "The model is on Pricing."
    # An unreadable suggestion costs the suggestion, never the answer.
    broken = parse('It is on Pricing.\nACTION {"kind": "reidentify", "guidance": ')
    assert broken["answer"] == "It is on Pricing." and broken["suggested_action"]["kind"] == "none"
    # A suggestion with nothing said is no answer: validate() refuses it.
    with pytest.raises(thread_assistant.AssistantError):
        thread_assistant.validate(parse('`ACTION {"kind": "none"}`'), {"identification": {"identity_basis": "established"}})


class Result:
    """Stands in for the SDK's ResultMessage."""
    def __init__(self, result, subtype="success", is_error=False):
        self.result, self.subtype, self.is_error, self.total_cost_usd = result, subtype, is_error, 0.01


def replying(monkeypatch, *results):
    import claude_agent_sdk as sdk
    seen = []
    async def reply(*, prompt, options, transport):
        seen.append(options)
        for result in results: yield result
    monkeypatch.setattr(sdk, "query", reply)
    monkeypatch.setattr(sdk, "ResultMessage", Result)
    return seen


def test_the_answer_is_prose_with_no_output_schema(monkeypatch):
    """A schema's tool call is what broke: the model closed the answer early,
    retried into the same break and once escaped by answering 'test'."""
    import asyncio
    config = {"model": "test", "budget_usd": .1, "timeout": 5}
    seen = replying(monkeypatch, Result('Both are #DIV/0! in Pricing!E7.\n'
                                        'ACTION {"kind": "none", "guidance": "", "budget_usd": 0, "reason": ""}'))
    outcome = asyncio.run(thread_assistant._ask({}, config))
    assert outcome == {"response": {"answer": "Both are #DIV/0! in Pricing!E7.",
                                    "suggested_action": {"kind": "none", "guidance": "", "budget_usd": 0, "reason": ""}},
                       "cost_usd": .01}
    assert seen[0].output_format is None and seen[0].max_turns is None and seen[0].tools == []
    replying(monkeypatch, Result("  "))
    with pytest.raises(thread_assistant.AssistantError, match="did not complete"):
        asyncio.run(thread_assistant._ask({}, config))
    replying(monkeypatch, Result("", subtype="error_max_budget_usd", is_error=True))
    with pytest.raises(thread_assistant.AssistantError, match="error_max_budget_usd"):
        asyncio.run(thread_assistant._ask({}, config))


def test_the_context_names_what_the_page_shows_and_what_each_cell_held(tmp_path, monkeypatch):
    flow = flow_with(tmp_path, presumed_inference())
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    sid = submission["id"]
    def misread(sub):
        spec = sub.get("specification") or {}
        provenance = {**(spec.get("provenance") or {}), "volatility": {
            "sheet": "Pricing", "cell": "B7", "unit": "percent", "stored_value": 0.27, "value": 0.0027, "status": "supplied"}}
        return {**sub, "stages": {**(sub.get("stages") or {}), "pdf": "held: The documentation was not written: boom"},
                "specification": {**spec, "inputs": {**(spec.get("inputs") or {}), "volatility": 0.0027}, "provenance": provenance},
                "reading_check": {"state": "differs", "band": "severe", "copy_value": 1e-53, "workbook_value": 4.25,
                                  "difference": -4.25, "quantlib_value": 1e-53, "inspected_at": sub.get("inspected_at")}}
    flow.store.transact("submission", sid, misread)
    tests = [{"id": "base_valuation", "category": "numerical", "status": "passed", "expected": "Finite", "actual": 1e-53, "reason": ""},
             {"id": "workbook_at_expiry", "category": "implementation", "status": "failed",
              "expected": "The workbook recalculates under the scenario", "actual": None,
              "reason": "The workbook's value in Pricing!E7 is #DIV/0!", "evidence": {"scenario": "at_expiry"}}]
    held = {"state": "held", "summary": "Validated; report held", "findings": [], "gaps": [],
            "reasons": [{"code": "documentation", "text": "The documentation was not written: boom",
                         "action": "Write the documentation again (the validation is kept)"}]}
    report = flow.store.put("report", {"template": "model_validation", "created_at": "2026-10-21T08:00", "assessment": held,
        "documentation": {"title": "BSM"},
        "run": {"framework": {"value": 1e-53, "currency": "USD"}, "validation": {
            "state": "failed", "counts": {"failed": 1, "passed": 1}, "tests": tests,
            "scenarios": {"base": {"inputs": {"expiry_date": "2026-09-18", "valuation_date": "2026-01-02"}},
                          "at_expiry": {"inputs": {"expiry_date": "2026-01-02", "valuation_date": "2026-01-02"}}},
            "outputs": {"base": {"value": 1e-53}, "at_expiry": {"value": 0.0}}}}})
    job = flow.confirm(sid, reviewer="A Reviewer")
    flow.store.transact("job", job["id"], lambda j: {**j, "state": "completed", "report_id": report["id"],
                                                     "assessment_state": "held", "validation_state": "failed"})
    flow.store.put("job", {"mode": "documentation", "state": "completed", "submission_id": sid, "requested_by": "B",
                           "created_at": "2099-01-01T00:00", "report_id": report["id"], "assessment_state": "held",
                           "validation_state": "failed",
                           "events": [{"at": "2099-01-01T00:00", "message": "Documentation left as the family template (unavailable): boom"}]})
    contexts = answering(monkeypatch, {"answer": "Held.", "suggested_action": {"kind": "none"}})
    flow.wait_for_answer(flow.ask(sid, author="A", text="Why is the documentation held?")["id"])
    context = contexts[0]
    page = context["page"]
    assert page["status"] == "Report held" and page["stages"]["pdf"].startswith("held:")
    # The latest attempt is the documentation rewrite, not the first validation.
    latest = context["validation_steps"][-1]
    assert latest["step"] == "Documentation written again · report held" and latest["buttons"] == ["Note", "Show in Docs"]
    assert "unavailable): boom" in latest["events"][-1]
    report_seen = context["latest_report"]
    assert "report_id" not in report_seen and report_seen["checks"] == [{"label": "Base valuation", "status": "passed", "reason": ""}]
    failed = next(t for t in report_seen["tests"] if t["status"] == "failed")
    assert failed["label"] == "Workbook At Expiry" and "#DIV/0!" in failed["reason"]
    assert failed["scenario_sets"] == {"At Expiry": ["expiry_date: 2026-01-02 (base 2026-09-18)"]}
    assert failed["framework_value"] == {"At Expiry": 0.0}
    volatility = next(r for r in context["inputs"] if r["parameter"] == "volatility")
    assert volatility["value_used"] == 0.0027 and volatility["held_as"] == "0.27 in percent"
    assert volatility["source"] == "Pricing!B7"
    assert context["reading_check"]["band"] == "severe"


REFUSED_FORWARD = "Pricing!D1 as forward: a formula with no saved value; the workbook has not been calculated and saved"


def test_a_missing_input_is_explained_by_its_recorded_cause_wherever_it_is_shown(tmp_path, monkeypatch):
    """c07: the forward was mapped to a formula the file holds no result for,
    and only "Missing input: forward" reached the reviewer."""
    import assessment
    import reading_check
    flow = flow_with(tmp_path, presumed_inference(adapter="black_forward", rejected_mappings=[REFUSED_FORWARD]))
    sid = flow.upload("model.xlsx", workbook_bytes(tmp_path))["id"]
    sub = flow.store.get("submission", sid)
    assert "Missing input: forward" in sub["pricing_blockers"]
    flow.store.put("thread_message", {"submission_id": sid, "kind": "reading_check", "created_at": "2099-01-01T00:00",
                                      "check": {"state": "incomplete", "issues": ["Missing input: forward"], "at": "2099-01-01T00:00"}})
    items = flow.thread(sid)["items"]
    identified = next(i for i in items if i["kind"] == "identification")
    forward = next(p for p in identified["problems"] if p["title"] == "The forward has no value")
    assert forward["kind"] == "workbook" and forward["meaning"].startswith("Pricing!D1 holds the forward as a formula")
    assert forward["hint"].startswith("Open the workbook in Excel")
    # The check of that reading is explained by the identification it checked.
    check = next(i for i in items if i["kind"] == "reading_check")
    assert check["problems"][0]["title"] == "The forward has no value" and "Pricing!D1" in check["problems"][0]["meaning"]
    # The retry hears why, so it does not map the same cell again.
    told = reading_check.feedback({"state": "incomplete", "issues": ["Missing input: forward"]}, [REFUSED_FORWARD])
    assert "- Pricing!D1 as forward was refused: a formula with no saved value" in told
    # The register's action is the fix the cause calls for, not "Map or supply the input".
    inputs = next(g for g in assessment.register(sub, {}, {}) if g["gap"].startswith("The forward has no value"))
    assert inputs["action"].startswith("Open the workbook in Excel")
    # The assistant sees the cause too.
    contexts = answering(monkeypatch, {"answer": "E5 has no saved value.", "suggested_action": {"kind": "none"}})
    flow.wait_for_answer(flow.ask(sid, author="A", text="Why is an input missing?")["id"])
    identification = contexts[0]["identification"]
    assert identification["rejected_mappings"] == [REFUSED_FORWARD]
    assert any(p["title"] == "The forward has no value" and p["hint"] for p in identification["problems"])


def test_a_retry_says_what_it_cannot_fix_when_only_the_file_can():
    sub = {"reading_check": {"state": "incomplete", "issues": ["Missing input: forward"], "at": "2026-10-21T12:00"},
           "pricing_blockers": ["Missing input: forward"], "saved_values": "absent",
           "inference": {"decision": {"adapter": "black_forward", "rejected_mappings": [REFUSED_FORWARD]}}}
    retry = next(a for a in wt.reading_actions(sub, [], []) if a["action"] == "retry_reading")
    assert "It helps only if another reading avoids Pricing!D1; otherwise open the workbook in Excel" in retry["detail"]


def test_a_validation_of_an_earlier_identification_does_not_speak_for_the_current_one():
    sub = {"state": "needs_review", "identity_basis": "presumed", "inspected_at": "2026-09-30T14:01",
           "inference": {"decision": {}}}
    earlier = {"mode": "analysis", "state": "completed", "validation_state": "failed", "created_at": "2026-09-30T13:57"}
    assert wt.status(sub, [earlier], [])["label"] == "Needs your confirmation"
    later = {**earlier, "created_at": "2026-09-30T14:05"}
    assert wt.status(sub, [later], [])["label"] == "Validation found failures"
    # Cases the workbook could not calculate are said as that, in amber, never as failures.
    uncalculated = {**later, "validation_state": "uncalculated"}
    assert wt.status(sub, [uncalculated], []) == {"label": "Validated · scenarios not calculated", "tone": "warn"}


def test_a_structural_finding_reads_as_its_causes_not_a_list_of_cells():
    test = {"id": "workbook_structure", "status": "failed",
            "actual": ["Package contains custom XML parts (inert under AutomationSecurity=3 but requires review)"]
                      + [f"Greeks!J{r}: unsupported ['MTHNORMAL']" for r in range(1, 28)]}
    assert wt.test_reason(test) == "The package carries custom XML metadata; 27 cells call MTHNORMAL"
    assert wt.test_reason({"reason": "Unsupported pricing adapter"}) == "Unsupported pricing adapter"


def test_no_re_identification_under_a_running_validation(tmp_path):
    flow = flow_with(tmp_path, presumed_inference())
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    flow.confirm(submission["id"], reviewer="A Reviewer")          # leaves its job queued: no worker here
    with pytest.raises(ValueError, match="validation of this submission is running"):
        flow.reinspect(submission["id"], guidance="B7 is the forward", requested_by="A Reviewer")


def test_a_macro_greek_is_set_aside_through_identification_conversation_and_validation(tmp_path):
    import base64
    import zipfile
    from model_validation import run_validation
    from test_workbook_execution import greeks_book
    path = greeks_book(tmp_path)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("customXml/item1.xml", b'<p:properties xmlns:p="http://schemas.microsoft.com/office/2006/metadata/properties"/>')
    def infer(inspection, store):
        return {"method": "test_double", "decision": {
            "status": "identified", "adapter": "black_scholes_merton", "candidate_adapters": ["black_scholes_merton"],
            "model_name": "Black-Scholes-Merton", "explanation": "D1 is the premium.", "evidence": [],
            "missing_information": [], "input_mappings": [],
            "output_mappings": [{"measure": "value", "sheet": "Pricing", "cell": "D1"},
                                {"measure": "delta", "sheet": "Pricing", "cell": "E3"}]}}
    flow = flow_with(tmp_path, infer)
    sub = flow.upload("greeks.xlsm", base64.b64encode(path.read_bytes()).decode())
    # Nothing the premium reads is blocked; the Greek that reads the macro is out of the mapping.
    assert sub["blocked"] == [] and "delta" not in sub["suggested_outputs"]
    assert not any("MTHNORMAL" in b for b in sub["pricing_blockers"])
    assert sub["unsupported_scope"]["unvalidated"][0]["measure"] == "delta"
    thread = flow.thread(sub["id"])
    inspection = thread["items"][1]
    assert inspection["blockers"] == [] and inspection["set_aside"][0]["title"] == "Pricing!E2 calls MTHNORMAL"
    assert inspection["custom_xml"] == {"kinds": ["SharePoint document properties"], "unrecognised": [], "xml_maps": False}
    assert not inspection["outdated"]
    assert thread["items"][2]["unvalidated"][0]["cell"] == "Pricing!E3"
    tests = {t["id"]: t for t in run_validation(sub)["tests"]}
    assert tests["workbook_structure"]["status"] == "passed"
    assert tests["custom_xml"]["status"] == "passed"
    assert tests["unevaluable_cells"]["status"] == "unassessed" and "delta at Pricing!E3" in tests["unevaluable_cells"]["reason"]


def test_a_run_inspected_under_older_rules_offers_a_re_check_first(tmp_path):
    flow = flow_with(tmp_path, presumed_inference())
    submission = flow.upload("model.xlsx", workbook_bytes(tmp_path))
    assert [a["action"] for a in flow.thread(submission["id"])["actions"]] == ["confirm"]
    flow.store.transact("submission", submission["id"], lambda s: {k: v for k, v in s.items() if k != "inspection_version"})
    thread = flow.thread(submission["id"])
    assert thread["items"][1]["outdated"]
    assert [a["label"] for a in thread["actions"]] == ["Re-check with the current rules", "Confirm this identity and run validation"]
    assert thread["actions"][1]["secondary"]
    record = flow.reinspect(submission["id"], requested_by="A Reviewer")      # a plain re-check: no guidance, no budget
    assert record["inspection_version"] and not flow.thread(submission["id"])["items"][1]["outdated"]


# ---------------------------------------------------------------------------
# The live market: offered once a run has shown the workbook reproduces, named by the reviewer.
# ---------------------------------------------------------------------------

from workbook_execution import INSPECTION_VERSION as _INSPECTION_VERSION

LIVE_OPTION = {"valuation_date": "2026-10-12", "expiry_date": "2099-04-16", "day_count": "Actual365Fixed", "currency": "ZAR",
               "spot": 680.0, "strike": 650.0, "volatility": 0.24, "risk_free_rate": 0.0785, "dividend_yield": 0.031,
               "option_type": "call"}


def live_sub(adapter="black_scholes_merton", **over):
    return {"identity_basis": "established", "inspected_at": "2026-10-12T00:00:00", "inspection_version": _INSPECTION_VERSION,
            "specification": {"adapter": adapter, "inputs": {**LIVE_OPTION, **over.pop("inputs", {})}}, **over}


def reproduced_run(**over):
    return {"mode": "analysis", "state": "completed", "created_at": "2026-10-13T00:00:00", "report_id": "r1",
            "assessment_state": "issued", "workbook_reproduced": True, **over}


def live_actions(sub, jobs):
    return [a for a in wt.thread_steps(sub, jobs, []) if a["action"].startswith("live_market")]


def test_todays_market_is_offered_once_a_run_shows_the_workbook_reproducing():
    [offer] = live_actions(live_sub(), [reproduced_run()])
    assert offer["label"] == "Test on the live market" and offer["secondary"] and "needs_name" not in offer
    assert offer["form"]["spot"]["placeholder"] == "NPN.JO"
    assert [r["key"] for r in offer["form"]["rate"]] == ["as_booked", "zar_jibar_3m"]
    assert not offer.get("note")


@pytest.mark.parametrize("sub,jobs", [
    (live_sub(), []),                                                               # never validated
    (live_sub(), [reproduced_run(workbook_reproduced=False)]),                      # did not reproduce
    (live_sub(), [reproduced_run(assessment_state="held")]),                        # report not issued
    (live_sub(), [reproduced_run(created_at="2026-10-11T00:00:00")]),               # ran on an earlier reading
    (live_sub(binding_id="b1"), [reproduced_run()]),                                # bound: frozen
])
def test_todays_market_is_not_mentioned_before_a_run_has_reached_it(sub, jobs):
    assert live_actions(sub, jobs) == []


@pytest.mark.parametrize("sub,reason", [
    (live_sub(inputs={"expiry_date": "2026-01-01"}), "the option expires on 2026-01-01, on or before the market date"),
    (live_sub("fixed_float_irs"), "no free live source covers this model's market inputs"),
])
def test_a_reproduced_run_the_live_market_cannot_test_says_why_instead_of_nothing(sub, reason):
    """The reason a missing button used to leave unsaid: `offer`'s own words."""
    jobs = [reproduced_run()]
    [note] = live_actions(sub, jobs)
    assert note["note"] and note["label"] == "Not tested on today's market"
    assert note["why"].startswith(reason) and note["detail"] == wt.WHAT_LIVE_MARKET_IS
    # A note is not a button: no form to fill in, and nothing the tray can run.
    assert "form" not in note and "needs_name" not in note
    assert note["action"] not in [a["action"] for a in wt.next_actions(sub, jobs, [])]


def test_named_series_can_be_changed_or_stopped_and_stopping_outlives_an_expiry():
    series = {"spot": "NPN.JO", "rate": "zar_jibar_3m", "volatility": "as_booked"}
    change, stop = live_actions(live_sub(live_market={"series": series}), [reproduced_run()])
    assert change["label"] == "Change the live market series" and change["form"]["current"] == series
    assert stop["action"] == "live_market_clear" and stop["needs_name"]
    expired = live_sub(inputs={"expiry_date": "2026-01-01"}, live_market={"series": series})
    assert [a["action"] for a in live_actions(expired, [reproduced_run()])] == ["live_market_clear"]


def test_naming_the_series_reads_as_the_reviewers_message():
    [item] = wt.message_items({"id": "m1", "kind": "live_market", "author": "A Reviewer", "created_at": "2026-10-22T09:00:00",
                               "text": "Test every validation on the live market: spot NPN.JO", "series": {"spot": "NPN.JO"}})
    assert item["role"] == "user" and item["author"] == "A Reviewer" and item["series"] == {"spot": "NPN.JO"} and not item["cleared"]


def test_a_run_from_before_the_job_recorded_reproduction_reads_it_from_its_report(tmp_path):
    store = Store(tmp_path / "s.sqlite")
    report = store.put("report", {"run": {"validation": {"tests": [{"id": "workbook_recalculation", "status": "passed"}]}}})
    job = {"mode": "analysis", "state": "completed", "report_id": report["id"]}
    assert wt._reproduced(store, job)["workbook_reproduced"] is True


def test_the_validation_step_carries_todays_market_only_when_it_ran():
    tests = [{"id": "workbook_live_market", "status": "passed", "reason": ""}]
    with_live = {"run": {"validation": {"tests": tests, "live_market": {"state": "ready", "market_date": "2026-10-22",
                                                                         "snapshot": {"sha256": "c" * 64}, "framework": {"value": 1.5}}}}}
    summary = wt.report_summary(with_live)
    assert summary["checks"]["workbook_live_market"]["status"] == "passed"
    assert summary["live_market"]["snapshot_sha256"] == "c" * 64 and summary["live_market"]["framework"] == 1.5
    plain = wt.report_summary({"run": {"validation": {"tests": tests}}})
    assert "workbook_live_market" not in plain["checks"] and plain["live_market"] is None
