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


def test_a_validation_of_an_earlier_identification_does_not_speak_for_the_current_one():
    sub = {"state": "needs_review", "identity_basis": "presumed", "inspected_at": "2026-09-30T14:01",
           "inference": {"decision": {}}}
    earlier = {"mode": "analysis", "state": "completed", "validation_state": "failed", "created_at": "2026-09-30T13:57"}
    assert wt.status(sub, [earlier], [])["label"] == "Needs your confirmation"
    later = {**earlier, "created_at": "2026-09-30T14:05"}
    assert wt.status(sub, [later], [])["label"] == "Validation found failures"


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
