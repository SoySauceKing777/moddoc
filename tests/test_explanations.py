"""An error says what is wrong, why, and what to do.

"Missing input: forward" said none of that: the forward was missing because
the identification mapped it to a formula the file holds no result for, and
that was recorded but never joined to the message. These guard the join, the
words each recorded cause gives, and that a message whose cause is not
recorded keeps its own words.
"""
from __future__ import annotations

import explanations as ex
import workflow_threads as wt

NO_SAVED = "FX option!E5 as forward: a formula with no saved value; the workbook has not been calculated and saved"


def test_a_refused_mapping_is_read_even_on_a_sheet_with_a_space():
    assert ex.rejections([NO_SAVED, "not a refusal"]) == [
        {"cell": "FX option!E5", "param": "forward", "text": NO_SAVED,
         "reason": "a formula with no saved value; the workbook has not been calculated and saved"}]


def test_a_missing_input_is_explained_by_the_refusal_that_caused_it():
    [problem] = ex.problems(["Missing input: forward"], [NO_SAVED], saved_values="absent", model="Forward Black")
    assert problem["kind"] == "workbook" and problem["title"] == "The forward has no value"
    assert problem["meaning"] == ("FX option!E5 holds the forward as a formula, but this file has no calculated results: it was "
                                  "never calculated and saved in Excel, so the framework cannot read FX option!E5.")
    assert problem["hint"].startswith("Open the workbook in Excel, let it calculate, save it and upload that copy")
    assert problem["raw"] == "Missing input: forward"


def test_a_file_with_saved_results_is_never_said_to_be_uncalculated():
    [problem] = ex.problems(["Missing input: forward"], [NO_SAVED], saved_values="present")
    assert "never calculated" not in problem["meaning"] and "no calculated result for it" in problem["meaning"]


def test_each_recorded_cause_gives_its_own_words():
    error = ex.problems(["Missing input: spot"], ["Pricing!B5 as spot: the cell holds a formula error"],
                        errors={"Pricing!B5": "#REF!"})[0]
    assert error["kind"] == "workbook" and "Pricing!B5, mapped as the spot, shows #REF! in the file" in error["meaning"]
    conflict = ex.problems(["Missing input: strike"], [
        "Pricing!B7 as strike: conflicts with Pricing!B6; neither is kept, a reviewer maps this one",
        "Pricing!B6 as strike: conflicting proposals for strike; neither is kept, a reviewer maps this one"])[0]
    assert "(Pricing!B7, Pricing!B6)" in conflict["meaning"] and conflict["hint"].startswith("Say which cell holds the strike")
    unit = ex.problems(["Missing input: volatility"], ["Pricing!B8 as volatility: unknown unit 'pct'"])[0]
    assert unit["meaning"] == "Pricing!B8 was proposed as the volatility but not used: unknown unit 'pct'."


def test_a_missing_input_nobody_mapped_says_so():
    [problem] = ex.problems(["Missing input: discount_factor"], [], model="Forward Black")
    assert problem["meaning"] == "No cell was mapped as the discount factor, which the Forward Black model needs."
    assert problem["kind"] == "reading"


def test_a_message_whose_cause_is_not_recorded_keeps_its_own_words():
    text = "discount_curve: both discount factors and zero rates are mapped; keep one"
    assert ex.problems([text]) == [{"kind": "reading", "title": text, "meaning": "", "hint": "", "raw": text}]


def test_a_job_that_ended_without_a_result_says_why():
    assert ex.job_problem({"state": "completed"}) is None
    timed = ex.job_problem({"state": "timed_out", "deadline_seconds": 900})
    assert timed["title"] == "Stopped after 15 minutes" and "nothing it found was kept" in timed["meaning"]
    assert ex.job_problem({"state": "interrupted", "error": "Server restarted; rerun explicitly."})["hint"] == "Run it again."
    crash = ex.job_problem({"state": "failed", "error": "Worker exited without a terminal result: Traceback ..."})
    assert crash["title"] == "The worker stopped before it finished" and crash["raw"].startswith("Worker exited")
    plain = ex.job_problem({"state": "failed", "error": "Pricing failed: no curve. Then more."})
    assert plain["title"] == "Pricing failed: no curve" and plain["meaning"] == ""


def test_an_identification_stopped_by_a_setting_or_its_step_limit_is_named_as_that():
    assert wt.inference_problem("Invalid inference model or timeout (1-300 seconds)")["kind"] == "configuration"
    stopped = wt.inference_problem("Agent did not complete (error_max_turns): max_turns")
    assert stopped["kind"] == "turns" and stopped["title"] == "Identification stopped before it answered"
