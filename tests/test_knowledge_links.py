"""The explicit link between a pricing adapter and its researched card.

Before this, a priced model was documented from whichever card carried the
adapter's exact registered name. None of the researched cards did - "Black-
Scholes Model" is not "Black-Scholes-Merton" - so every document was written
from an empty placeholder while fourteen researched fields sat unused. The
link is now a reviewer's recorded decision, stored in the graph, and it is
what the workflow and the documentation follow.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from rdflib import Literal

import model_cards as mc
import model_graph as mg
import model_research as rs
import model_retrieval as mr
from conftest import make_card, make_record, make_swap_submission, offline_inference
from model_documentation import build_documentation
from model_schema import QF
from model_validation import run_validation
from report_templates import render_report
from test_workflow_service import workbook_bytes
from workflow_service import Workflow


def run(coro):
    import asyncio
    return asyncio.run(coro)


def links_of(label):
    mr.reset_cache()
    return mc.get_card(label).get("pricing_links") or []


# ---------------------------------------------------------------------------
# The link in the graph.
# ---------------------------------------------------------------------------

def test_a_link_is_a_recorded_decision_in_the_graph():
    mg.write_record(make_record("Black-Scholes Model"))
    result = mg.link_adapter("Black-Scholes Model", "black_scholes_merton", linked_by="A Reviewer")
    assert result["ok"] and result["moved_from"] == []
    (link,) = links_of("Black-Scholes Model")
    assert link["adapter"] == "black_scholes_merton" and link["linked_by"] == "A Reviewer"
    assert link["linked_at"]
    # Queryable as a plain triple, not only as a JSON blob.
    uri = mg.find_model_uri(mg.load_draft(), "Black-Scholes Model")
    assert (uri, QF.implementedByAdapter, Literal("black_scholes_merton")) in mg.load_draft()
    entry = mg.read_research_log()[-1]
    assert entry["action"] == "link-adapter" and entry["adapter"] == "black_scholes_merton"


def test_an_adapter_implements_one_model_so_relinking_moves_it():
    mg.write_record(make_record("Black-Scholes Model"))
    mg.write_record(make_record("Heston model"))
    mg.link_adapter("Heston model", "black_scholes_merton", linked_by="A Reviewer")
    moved = mg.link_adapter("Black-Scholes Model", "black_scholes_merton", linked_by="A Reviewer")
    assert moved["moved_from"] == ["Heston model"]
    assert links_of("Heston model") == []
    assert [l["adapter"] for l in links_of("Black-Scholes Model")] == ["black_scholes_merton"]


def test_a_model_may_be_implemented_by_several_adapters_and_unlinked():
    mg.write_record(make_record("Vanilla interest rate swap"))
    for adapter in ("fixed_float_irs", "term_basis_swap"):
        mg.link_adapter("Vanilla interest rate swap", adapter, linked_by="A Reviewer")
    assert [l["adapter"] for l in links_of("Vanilla interest rate swap")] == ["fixed_float_irs", "term_basis_swap"]
    mg.link_adapter("Vanilla interest rate swap", "term_basis_swap", linked_by="A Reviewer", unlink=True)
    assert [l["adapter"] for l in links_of("Vanilla interest rate swap")] == ["fixed_float_irs"]


@pytest.mark.parametrize("label,adapter,who,error", [
    ("Black-Scholes Model", "not_an_adapter", "A Reviewer", "unknown pricing adapter"),
    ("No such model", "black_scholes_merton", "A Reviewer", "no model named"),
    ("Black-Scholes Model", "black_scholes_merton", "  ", "reviewer must be named"),
])
def test_a_link_is_refused_without_a_real_adapter_model_and_reviewer(label, adapter, who, error):
    mg.write_record(make_record("Black-Scholes Model"))
    result = mg.link_adapter(label, adapter, linked_by=who)
    assert not result["ok"] and error in result["error"]
    assert links_of("Black-Scholes Model") == []


def test_the_link_survives_an_edit_a_promotion_and_a_v2_card_rewrite():
    mg.write_record(make_record("Black-Scholes Model"))
    mg.link_adapter("Black-Scholes Model", "black_scholes_merton", linked_by="A Reviewer")
    assert mg.set_field("Black-Scholes Model", "definition", "Closed-form European option value.",
                        entered_by="A Reviewer")["ok"]
    assert [l["adapter"] for l in links_of("Black-Scholes Model")] == ["black_scholes_merton"]
    mg.promote("Black-Scholes Model", "A Reviewer")
    approved = mg.read_record(mg.load_approved(), mg.find_model_uri(mg.load_approved(), "Black-Scholes Model"))
    assert [l["adapter"] for l in approved["pricing_links"]] == ["black_scholes_merton"]
    # A v2 card keeps its payload JSON; the link is read from the triples.
    mg.write_record(make_card("Heston model"))
    mg.link_adapter("Heston model", "black_forward", linked_by="A Reviewer")
    assert [l["adapter"] for l in links_of("Heston model")] == ["black_forward"]


def test_a_research_refine_does_not_sever_the_link():
    mg.write_record(make_record("Black-Scholes Model", not_determined=("limitations",)))
    mg.link_adapter("Black-Scholes Model", "black_scholes_merton", linked_by="A Reviewer")

    async def coordinator(name, *, progress=None):
        return {"label": "Black-Scholes Model", "definition": "d", "cost_usd": 0.0}

    async def gap(label, field, **kwargs):
        return {"requested_field": field, "claims": [], "sources": [], "cost_usd": 0.0,
                "field_status": "not_found", "error": "no_consensus:below_quorum"}

    run(rs.research_model("Black-Scholes Model", fields=["limitations"],
                          coordinator_runner=coordinator, field_runner=gap))
    assert [l["adapter"] for l in links_of("Black-Scholes Model")] == ["black_scholes_merton"]


# ---------------------------------------------------------------------------
# Which card an adapter resolves to.
# ---------------------------------------------------------------------------

def test_the_explicit_link_beats_a_name_match_and_no_placeholder_is_made():
    mg.write_record(make_record("Black-Scholes Model"))
    card, basis = mc.card_for_adapter("black_scholes_merton", create=False)
    assert (card, basis) == (None, None)
    assert "Black-Scholes-Merton" not in {c["label"] for c in mc.list_cards()}
    mg.link_adapter("Black-Scholes Model", "black_scholes_merton", linked_by="A Reviewer")
    card, basis = mc.card_for_adapter("black_scholes_merton")
    assert (card["label"], basis) == ("Black-Scholes Model", "linked")
    # A card carrying the registered name exists too; the link still wins.
    mg.write_record(make_record("Black-Scholes-Merton"))
    assert mc.card_for_adapter("black_scholes_merton")[0]["label"] == "Black-Scholes Model"
    mg.link_adapter("Black-Scholes Model", "black_scholes_merton", linked_by="A Reviewer", unlink=True)
    assert mc.card_for_adapter("black_scholes_merton") [1] == "name_match"


def test_a_linked_card_may_be_bound_and_an_unlinked_neighbour_may_not():
    mg.write_record(make_record("Black-Scholes Model"))
    mg.write_record(make_record("Heston model"))
    mg.link_adapter("Black-Scholes Model", "black_scholes_merton", linked_by="A Reviewer")
    assert mc.card_serves_adapter(mc.get_card("Black-Scholes Model"), "black_scholes_merton")
    assert not mc.card_serves_adapter(mc.get_card("Heston model"), "black_scholes_merton")
    assert not mc.card_serves_adapter(mc.get_card("Black-Scholes Model"), "garman_kohlhagen")


# ---------------------------------------------------------------------------
# The workflow follows the link.
# ---------------------------------------------------------------------------

@pytest.fixture
def workflow(tmp_path):
    return Workflow(tmp_path / "w.sqlite", tmp_path / "artifacts", inference=offline_inference)


def test_an_upload_is_documented_from_the_linked_research(workflow, tmp_path):
    mg.write_record(make_record("Black-Scholes Model"))
    mg.link_adapter("Black-Scholes Model", "black_scholes_merton", linked_by="A Reviewer")
    submission = workflow.upload("s.xlsx", workbook_bytes(tmp_path))
    assert submission["card_link"]["basis"] == "linked"
    assert submission["card_link"]["linked_by"] == "A Reviewer"
    card = workflow.store.get("card_snapshot", submission["card_snapshot_id"])["card"]
    assert card["label"] == "Black-Scholes Model"
    # No placeholder minted beside the research.
    assert "Black-Scholes-Merton" not in {c["label"] for c in mc.list_cards()}


def test_a_link_made_after_upload_reaches_the_next_document(workflow, tmp_path, monkeypatch):
    import report_templates
    import workflow_service as ws
    from workbench_store import now
    submission = workflow.upload("s.xlsx", workbook_bytes(tmp_path))
    assert submission["card_link"]["basis"] == "provisional"
    mg.write_record(make_record("Black-Scholes Model"))
    mg.link_adapter("Black-Scholes Model", "black_scholes_merton", linked_by="A Reviewer")

    monkeypatch.setattr(report_templates, "export_pdf",
                        lambda snapshot, target, logo_uri=None: Path(target).write_bytes(b"%PDF stub"))
    monkeypatch.setattr(ws, "execute_workbook", lambda path, binding, inputs, timeout=120: {"value": 10.4506})
    job = workflow.store.put("job", {"state": "queued", "mode": "analysis", "submission_id": submission["id"],
                                     "reviewed_by": None, "artifact_dir": str(tmp_path / "out"),
                                     "created_at": now(), "events": [], "deadline_seconds": 900})
    ws.execute_analysis_job(workflow.store, job["id"])
    finished = workflow.store.get("job", job["id"])
    assert finished["state"] == "completed", finished.get("error")
    doc = workflow.store.get("report", finished["report_id"])["documentation"]
    assert doc["knowledge_card"]["label"] == "Black-Scholes Model"
    assert doc["knowledge_card"]["link"]["basis"] == "linked"
    assert doc["knowledge"]["equations"] and doc["knowledge"]["limitations"]
    # The implemented template is still the authority on what was computed.
    assert doc["content_basis"] == "implemented"
    assert "Forward Black value" in [e["name"] for e in doc["equations"]]


def test_a_model_no_adapter_implements_is_documented_from_its_card_by_name(tmp_path):
    from test_workflow_service import presumed_inference
    mg.write_record(make_record("Heston model"))
    flow = Workflow(tmp_path / "w.sqlite", tmp_path / "a",
                    inference=presumed_inference(status="unsupported", adapter=None,
                                                 candidate_adapters=[], model_name="Heston model"))
    submission = flow.upload("s.xlsx", workbook_bytes(tmp_path))
    assert submission["card_link"]["basis"] == "model_name"
    card = flow.store.get("card_snapshot", submission["card_snapshot_id"])["card"]
    assert card["label"] == "Heston model"
    doc = build_documentation({**submission, "specification": {**submission["specification"], "adapter": None}},
                              {"tests": []}, card)
    assert doc["content_basis"] == "researched"
    assert doc["equations"] and doc["knowledge"] is None
    assert not any("require source-backed research" in g for g in doc["completeness"]["gaps"])


# ---------------------------------------------------------------------------
# What the document says.
# ---------------------------------------------------------------------------

def test_the_report_prints_the_linked_research_beside_the_implementation():
    submission = {**make_swap_submission(), "card_link": {"basis": "linked", "linked_by": "A Reviewer",
                                                          "linked_at": "2026-09-25T10:00:00+00:00"}}
    card = mc.ms.migrate_card(make_record("Vanilla interest rate swap"))
    validation = run_validation(submission)
    doc = build_documentation(submission, validation, card)
    assert doc["content_basis"] == "implemented" and len(doc["equations"]) >= 5
    assert doc["knowledge"]["label"] == "Vanilla interest rate swap"
    assert all("reference material" in e["note"] for e in doc["knowledge"]["limitations"])
    html = render_report({"template": "model_validation", "documentation": doc,
                          "run": {"id": "r", "validation": validation},
                          "submission": {"specification": submission["specification"],
                                         "original_name": submission["original_name"]}})
    for text in ("Knowledge-graph card", "explicitly linked to this pricing adapter", "A Reviewer",
                 "Model equations from the knowledge graph", "Limitations researched in the knowledge graph",
                 "Assumptions researched in the knowledge graph", "Calibration described in the knowledge graph"):
        assert text in html, text


def test_a_document_without_a_card_says_so():
    submission = make_swap_submission()
    validation = run_validation(submission)
    doc = build_documentation(submission, validation, {})
    html = render_report({"template": "model_validation", "documentation": doc,
                          "run": {"id": "r", "validation": validation},
                          "submission": {"specification": submission["specification"],
                                         "original_name": submission["original_name"]}})
    assert "No knowledge-graph card documents this model." in html
    assert doc["knowledge"] is None


# ---------------------------------------------------------------------------
# The workbench action.
# ---------------------------------------------------------------------------

def test_the_workbench_links_only_registered_adapters_and_attributes_the_link(monkeypatch):
    import sys
    import workbench_server as server
    with pytest.raises(ValueError, match="Not a registered pricing adapter"):
        server.build_command("link-adapter", query="Black-Scholes Model", value="rm -rf")
    monkeypatch.setattr(server.getpass, "getuser", lambda: "tafara")
    assert server.build_command("link-adapter", query="Black-Scholes Model", value="black_scholes_merton") == [
        sys.executable, "model_graph.py", "link-adapter", "Black-Scholes Model", "black_scholes_merton",
        "--linked-by", "tafara"]
    assert server.build_command("unlink-adapter", query="Black-Scholes Model",
                                value="black_scholes_merton")[-1] == "--unlink"
