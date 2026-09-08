"""
quant_model_agent.py - the research-agent workflow: discover a source,
extract structured evidence, deterministically draft Turtle metadata,
validate it, and (only on explicit developer approval) promote it into
the approved graph in quant_model_ontology.ttl.

WHY EVIDENCE IS JSON, AND TURTLE IS BUILT BY CODE, NOT BY AN LLM DIRECTLY:
  The design brief for this module is explicit: "OWL-RL is ... not a
  text-to-RDF converter." The same discipline applies one step earlier -
  this module does not ask an LLM to free-write Turtle either. Instead:
    1. Evidence is captured as a structured JSON record (see
       quant_model_sources/*.json for the schema by example) - a title,
       authors, venue, page range, URL, retrieval date, and the specific
       claim text, for every source-backed assertion.
    2. build_draft_graph() deterministically turns that JSON into RDF
       triples with a fixed, auditable mapping (one function, no LLM
       call, same input always produces the same graph).
  This makes every draft reproducible and diffable, and it means a
  malformed or hallucinated LLM response can only ever produce bad
  DATA (caught by validate_draft()'s SHACL + provenance checks), never
  syntactically-broken or structurally-surprising Turtle.

TWO WAYS TO GET AN EVIDENCE RECORD:
  1. Offline (used by this repository's five initial models, and by
     tests): a hand-reviewed JSON file already sitting in
     quant_model_sources/. `draft_from_file()` and the `draft` CLI
     command use this path - no network access needed, fully
     deterministic, safe for CI.
  2. Live (best-effort, requires the Claude Agent SDK to be authenticated
     and network access): `research_via_agent()` runs an actual Claude
     agent with ONLY the WebSearch tool and a system prompt that demands
     either a fully-cited structured evidence JSON object or an explicit
     "insufficient evidence" response - never free-form prose Turtle.
     Used by `research_quant_model()`'s background-research path for a
     model with no offline evidence file on hand.

REVIEW STATUS LIFECYCLE (workflow steps 6-9 in the design brief):
  build_draft_graph() always stamps qf:Draft (step 6, "mark every
  generated model as qf:Draft"). validate_draft() then runs SHACL +
  provenance validation (step 7); if it passes, the draft is bumped to
  qf:NeedsReview (still not authoritative - see
  quant_model_graph.query_model()) and appended to
  quant_model_drafts.ttl. It only reaches qf:Approved via
  quant_model_graph.promote(), called by this module's `approve` CLI
  command - a human (or, for this repository's initial demo slice, the
  person running the pipeline end to end at the user's explicit request
  - see README.md's "About the demo approval" note) reviewing the model
  in quant_model_view.html and deciding to run it.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from typing import Optional

from rdflib import Graph, Literal, RDF, RDFS, URIRef
from rdflib.namespace import XSD

import quant_model_graph as qmg
from quant_model_graph import (
    DCT, QF, SKOS,
    append_research_log, describe_model, find_model, load_drafts,
    load_ontology, lookup_any, promote as _promote, query_model, reason,
    validate_provenance, validate_shacl,
)

FIBO_PREFIXES = {
    "fibo-fbc-fi-fi": "https://spec.edmcouncil.org/fibo/ontology/FBC/FinancialInstruments/FinancialInstruments/",
    "fibo-fbc-fi-ip": "https://spec.edmcouncil.org/fibo/ontology/FBC/FinancialInstruments/InstrumentPricing/",
    "fibo-der-drc-swp": "https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Swaps/",
    "fibo-der-drc-bsc": "https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/DerivativesBasics/",
    "fibo-der-drc-opt": "https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Options/",
    "fibo-der-rtd-irswp": "https://spec.edmcouncil.org/fibo/ontology/DER/RateDerivatives/IRSwaps/",
    "fibo-sec-dbt-ex": "https://spec.edmcouncil.org/fibo/ontology/SEC/Debt/ExerciseConventions/",
}


def _resolve_curie(curie: str) -> URIRef:
    prefix, _, local = curie.partition(":")
    if prefix not in FIBO_PREFIXES:
        raise ValueError(f"Unknown FIBO prefix {prefix!r} in {curie!r}")
    return URIRef(FIBO_PREFIXES[prefix] + local)


def _slug(source_id: str) -> str:
    """'black-scholes-1973' -> 'BlackScholes1973' - a deterministic,
    collision-resistant local-name fragment for an Evidence individual."""
    return "".join(part.capitalize() for part in re.split(r"[-_]", source_id) if part)


def _fmt_citation(src: dict) -> str:
    parts = [src["creators"], f"({src['year']})." if src.get("year") else "", f'"{src["title"]}."', src.get("venue", "")]
    if src.get("volume"):
        vol = src["volume"]
        vol += f"({src['issue']})" if src.get("issue") else ""
        parts.append(vol + ",")
    if src.get("pages"):
        parts.append(f"pp. {src['pages']}.")
    return " ".join(p for p in parts if p)


# ---------------------------------------------------------------------
# Deterministic evidence -> Turtle builder
# ---------------------------------------------------------------------

def build_draft_graph(evidence: dict) -> tuple[Graph, URIRef]:
    """Deterministically turns one evidence JSON record into an RDF
    graph. Every individual sub-resource (input/output/assumption/
    limitation/calibration-parameter/equation/implementation/evidence) is
    namespaced as qf:<ModelLocalName>_<FieldLocalName> so that
    extract_model_subgraph() can later isolate exactly this model's
    triples with no risk of colliding with another model's draft. Always
    stamps qf:reviewStatus qf:Draft - see module docstring for the
    Draft -> NeedsReview -> Approved lifecycle."""

    g = Graph()
    model_local = evidence["uri_local_name"]
    model_uri = QF[model_local]

    def sub(name: str) -> URIRef:
        return QF[f"{model_local}_{name}"]

    # --- Evidence individuals (built first so equations/assumptions/etc. can reference them) ---
    evidence_uris: dict[str, URIRef] = {}
    for src in evidence.get("sources", []):
        ev_uri = sub(f"Evidence_{_slug(src['id'])}")
        evidence_uris[src["id"]] = ev_uri
        g.add((ev_uri, RDF.type, QF.Evidence))
        g.add((ev_uri, RDFS.label, Literal(src["title"], lang="en")))
        g.add((ev_uri, DCT.title, Literal(src["title"])))
        g.add((ev_uri, DCT.creator, Literal(src["creators"])))
        if src.get("year"):
            g.add((ev_uri, DCT.issued, Literal(str(src["year"]))))
        g.add((ev_uri, QF.claimText, Literal(src["claim_text"])))
        g.add((ev_uri, QF.retrievalDate, Literal(src["retrieval_date"], datatype=XSD.date)))
        if src.get("source_type"):
            g.add((ev_uri, QF.sourceType, QF[src["source_type"]]))
        if src.get("url"):
            g.add((ev_uri, QF.sourceURL, Literal(src["url"], datatype=XSD.anyURI)))
        g.add((ev_uri, DCT.bibliographicCitation, Literal(_fmt_citation(src))))

    def link_evidence(subject: URIRef, evidence_ref: Optional[str]) -> None:
        if evidence_ref and evidence_ref in evidence_uris:
            g.add((subject, QF.sourceEvidence, evidence_uris[evidence_ref]))

    # --- Model core ---
    g.add((model_uri, RDF.type, QF.QuantitativeModel))
    for t in evidence.get("rdf_types", ["PricingModel"]):
        g.add((model_uri, RDF.type, QF[t]))
    g.add((model_uri, RDFS.label, Literal(evidence["label"], lang="en")))
    g.add((model_uri, SKOS.definition, Literal(evidence["definition"], lang="en")))
    if evidence.get("model_family"):
        g.add((model_uri, QF.modelFamily, QF[evidence["model_family"]]))
    if evidence.get("numerical_method"):
        g.add((model_uri, QF.numericalMethod, QF[evidence["numerical_method"]]))
    if evidence.get("numerical_method_note"):
        g.add((model_uri, RDFS.comment, Literal(evidence["numerical_method_note"], lang="en")))
    for curie in evidence.get("applies_to", []):
        g.add((model_uri, QF.appliesTo, _resolve_curie(curie)))
    if evidence.get("requires_exercise_convention"):
        g.add((model_uri, QF.requiresExerciseConvention, _resolve_curie(evidence["requires_exercise_convention"])))
    if "supports_early_exercise" in evidence:
        g.add((model_uri, QF.supportsEarlyExercise, Literal(bool(evidence["supports_early_exercise"]))))
    for target_local in evidence.get("generalizes", []):
        g.add((model_uri, QF.generalizes, QF[target_local]))
    for target_local in evidence.get("alternative_to", []):
        g.add((model_uri, QF.alternativeTo, QF[target_local]))
    for src in evidence.get("sources", []):
        g.add((model_uri, QF.hasSource, evidence_uris[src["id"]]))

    # --- Inputs / outputs ---
    for kind, prop in (("inputs", QF.hasInput), ("outputs", QF.hasOutput)):
        for item in evidence.get(kind, []):
            item_uri = sub(item["local_name"])
            g.add((model_uri, prop, item_uri))
            g.add((item_uri, RDF.type, QF.ModelInput if kind == "inputs" else QF.ModelOutput))
            for extra in item.get("extra_types", []):
                g.add((item_uri, RDF.type, _resolve_curie(extra)))
            g.add((item_uri, RDFS.label, Literal(item["label"], lang="en")))
            g.add((item_uri, SKOS.definition, Literal(item["definition"], lang="en")))
            if item.get("unit_note"):
                g.add((item_uri, QF.unitNote, Literal(item["unit_note"])))
            if item.get("qudt_unit"):
                g.add((item_uri, QF.qudtUnit, URIRef("http://qudt.org/vocab/unit/" + item["qudt_unit"])))

    # --- Assumptions / limitations (both carry qf:sourceEvidence + optional extra owl:Class typing) ---
    for kind, prop, cls in (
        ("assumptions", QF.hasAssumption, QF.Assumption),
        ("limitations", QF.hasLimitation, QF.Limitation),
    ):
        for item in evidence.get(kind, []):
            local = item.get("individual_local_name", item["local_name"])
            item_uri = sub(local)
            g.add((model_uri, prop, item_uri))
            g.add((item_uri, RDF.type, cls))
            for extra in item.get("extra_types", []):
                g.add((item_uri, RDF.type, QF[extra]))
            g.add((item_uri, RDFS.label, Literal(item["label"], lang="en")))
            g.add((item_uri, SKOS.definition, Literal(item["definition"], lang="en")))
            link_evidence(item_uri, item.get("evidence_ref"))

    # --- Calibration parameters ---
    for item in evidence.get("calibration_parameters", []):
        item_uri = sub(item["local_name"])
        g.add((model_uri, QF.hasCalibrationParameter, item_uri))
        g.add((item_uri, RDF.type, QF.CalibrationParameter))
        g.add((item_uri, RDFS.label, Literal(item["label"], lang="en")))
        g.add((item_uri, SKOS.definition, Literal(item["definition"], lang="en")))
        if item.get("comment"):
            g.add((item_uri, RDFS.comment, Literal(item["comment"], lang="en")))

    # --- Equations ---
    for item in evidence.get("equations", []):
        eq_uri = sub(item["local_name"])
        g.add((model_uri, QF.hasEquation, eq_uri))
        g.add((eq_uri, RDF.type, QF.Equation))
        g.add((eq_uri, RDFS.label, Literal(item["label"], lang="en")))
        definition = item.get("description") or item["label"]
        g.add((eq_uri, SKOS.definition, Literal(definition, lang="en")))
        if item.get("latex"):
            g.add((eq_uri, QF.latex, Literal(item["latex"])))
        if item.get("content_mathml"):
            g.add((eq_uri, QF.contentMathML, Literal(item["content_mathml"])))
        if item.get("qualitative_only"):
            g.add((eq_uri, QF.qualitativeOnly, Literal(True)))
        link_evidence(eq_uri, item.get("evidence_ref"))

    # --- Generalizes evidence (a claim about the relationship itself, not about the target model) ---
    if evidence.get("generalizes_evidence_ref") and evidence.get("generalizes"):
        for target_local in evidence["generalizes"]:
            rel_ev = evidence_uris.get(evidence["generalizes_evidence_ref"])
            if rel_ev is not None:
                g.add((model_uri, QF.sourceEvidence, rel_ev))
        if evidence.get("generalizes_note"):
            g.add((model_uri, RDFS.comment, Literal(evidence["generalizes_note"], lang="en")))

    # --- Implementation ---
    impl = evidence.get("implementation", {"available": False})
    if impl.get("available"):
        impl_uri = sub("Implementation")
        g.add((model_uri, QF.implementedBy, impl_uri))
        g.add((impl_uri, RDF.type, QF.Implementation))
        g.add((impl_uri, RDFS.label, Literal(f"Python implementation for {evidence['label']}", lang="en")))
        g.add((impl_uri, QF.pythonPath, Literal(impl["python_path"])))
        if impl.get("package"):
            g.add((impl_uri, RDFS.comment, Literal(impl["package"])))
        if impl.get("comment"):
            g.add((impl_uri, DCT.description, Literal(impl["comment"])))
    else:
        g.add((model_uri, QF.implementedBy, QF.ImplementationUnavailable))

    g.add((model_uri, QF.reviewStatus, QF.Draft))
    g.add((model_uri, QF.draftedBy, Literal(evidence.get("drafted_by", "quant_model_agent.py"))))
    if evidence.get("version"):
        g.add((model_uri, RDFS.comment, Literal(f"Draft schema version {evidence['version']}", lang="en")))

    return g, model_uri


# ---------------------------------------------------------------------
# Offline drafting (evidence already sitting in quant_model_sources/)
# ---------------------------------------------------------------------

def load_evidence_file(model_key: str) -> dict:
    path = qmg.SOURCES_DIR / f"{model_key.replace('-', '_')}.json"
    if not path.exists():
        raise FileNotFoundError(f"No offline evidence file at {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_draft(g: Graph, model_uri: URIRef) -> tuple[bool, list[str], str]:
    """Runs SHACL + provenance validation for one freshly-built draft
    against the vocabulary. Returns (passed, issues, shacl_report)."""

    check_graph = Graph()
    for t in load_ontology():
        check_graph.add(t)
    for t in g:
        check_graph.add(t)

    conforms, shacl_report = validate_shacl(check_graph)
    issues = [] if conforms else [shacl_report]
    issues += validate_provenance(model_uri, check_graph)
    return (len(issues) == 0), issues, shacl_report


def draft_from_evidence(evidence: dict, persist: bool = True) -> dict:
    """Builds, validates, and (if persist) appends one model's draft to
    quant_model_drafts.ttl. Bumps qf:Draft -> qf:NeedsReview if and only
    if validation passes - see module docstring for the lifecycle."""

    g, model_uri = build_draft_graph(evidence)
    passed, issues, shacl_report = validate_draft(g, model_uri)
    if passed:
        g.set((model_uri, QF.reviewStatus, QF.NeedsReview))

    if persist:
        drafts = load_drafts()
        # Replace any earlier draft of the same model (model + every
        # sub-individual it owns) rather than leaving stale triples
        # behind alongside the freshly-built ones.
        existing = find_model(drafts, evidence["label"])
        if existing == model_uri:
            for t in qmg.extract_model_subgraph(drafts, model_uri):
                drafts.remove(t)
        for t in g:
            drafts.add(t)
        qmg._write_drafts(drafts)

    append_research_log({
        "queried_model": evidence["label"],
        "action": "draft",
        "model_key": evidence["model_key"],
        "graph_lookup_result": "not_found_before_drafting",
        "sources_consulted": [s["title"] for s in evidence.get("sources", [])],
        "draft_status": "NeedsReview" if passed else "Draft (validation failed)",
        "validation_result": "pass" if passed else "fail",
        "approval_status": "pending",
        "issues": issues,
    })

    return {
        "model_uri": str(model_uri),
        "review_status": "NeedsReview" if passed else "Draft",
        "validation_passed": passed,
        "issues": issues,
    }


def draft_from_file(model_key: str, persist: bool = True) -> dict:
    return draft_from_evidence(load_evidence_file(model_key), persist=persist)


def approve(query: str, approver: str, notes: str = "") -> qmg.PromotionResult:
    return _promote(query, approver, notes)


# ---------------------------------------------------------------------
# Live agent-driven research (best-effort; requires claude_agent_sdk
# auth + network). Never called by tests - offline evidence files cover
# this repository's five initial models deterministically.
# ---------------------------------------------------------------------

_RESEARCH_SYSTEM_PROMPT = """You are a research assistant extracting STRUCTURED, CITED evidence about \
a quantitative finance pricing/risk model, for a governed metadata graph. \
Use WebSearch to find the model's ORIGINAL paper or an official/institutional source. \
Respond with ONLY a single JSON object (no prose, no markdown fences) matching this schema: \
{"uri_local_name": str, "label": str, "definition": str, "rdf_types": ["PricingModel"|"RiskModel"|"StochasticModel", ...], \
"model_family": str, "numerical_method": str, "requires_exercise_convention": "fibo-sec-dbt-ex:EuropeanExerciseConvention"|"fibo-sec-dbt-ex:AmericanExerciseConvention", \
"supports_early_exercise": bool, "inputs": [{"local_name": str, "label": str, "definition": str}], \
"outputs": [{"local_name": str, "label": str, "definition": str}], \
"assumptions": [{"local_name": str, "label": str, "definition": str, "evidence_ref": str}], \
"limitations": [{"local_name": str, "label": str, "definition": str, "evidence_ref": str}], \
"calibration_parameters": [], "equations": [{"local_name": str, "label": str, "latex": str|null, "qualitative_only": bool, "evidence_ref": str}], \
"implementation": {"available": false}, "sources": [{"id": str, "title": str, "creators": str, "year": int, "venue": str, "pages": str, "url": str, "source_type": "PeerReviewedPaper"|"OfficialDocumentation"|"InstitutionalSource", "retrieval_date": str, "claim_text": str}], \
"version": "0.1", "drafted_by": "claude_agent_sdk live research"}. \
If you cannot find a sufficiently authoritative source (an original paper, standard, or official technical documentation), respond with ONLY {"insufficient_evidence": true, "reason": "..."} instead of guessing. \
NEVER invent an equation, assumption, or citation you did not find in a real source."""


async def research_via_agent(model_name: str) -> Optional[dict]:
    """Runs a live, WebSearch-only Claude agent to produce an evidence
    JSON record. Returns None (never a fabricated record) if the SDK
    isn't available/authenticated, the run fails, or the agent itself
    reports insufficient evidence."""

    try:
        from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, TextBlock, query
    except ImportError:
        return None

    options = ClaudeAgentOptions(
        model="claude-sonnet-5",
        tools=["WebSearch"],
        allowed_tools=["WebSearch"],
        system_prompt=_RESEARCH_SYSTEM_PROMPT,
        max_turns=6,
        max_budget_usd=0.25,
    )

    text_out = ""
    try:
        async for message in query(prompt=f"Research the quantitative finance model: {model_name}", options=options):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        text_out += block.text
    except Exception:
        return None

    match = re.search(r"\{.*\}", text_out, re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if parsed.get("insufficient_evidence"):
        return None
    required = {"uri_local_name", "label", "definition", "sources"}
    if not required.issubset(parsed) or not parsed["sources"]:
        return None
    parsed.setdefault("model_key", model_name.lower().replace(" ", "-"))
    return parsed


# ---------------------------------------------------------------------
# The background-research trigger - the ONE function retrieval_agent.py's
# research_quant_model tool calls. Implements the flow from the design
# brief: check approved -> check draft -> offline evidence -> live agent
# -> honest "not documented".
# ---------------------------------------------------------------------

async def research_quant_model(query: str) -> dict:
    approved = query_model(query)
    if approved is not None:
        append_research_log({
            "queried_model": query, "action": "lookup", "graph_lookup_result": "found_approved",
            "sources_consulted": [], "draft_status": "n/a", "validation_result": "n/a",
            "approval_status": "approved",
        })
        return {"status": "approved", **approved}

    existing = lookup_any(query)
    if existing["found"] and existing["where"] == "draft":
        drafts = load_drafts()
        model_uri = URIRef(existing["model_uri"])
        asserted, inferred, combined = reason(drafts)
        desc = describe_model(model_uri, asserted, inferred, combined)
        append_research_log({
            "queried_model": query, "action": "lookup", "graph_lookup_result": "found_existing_draft",
            "sources_consulted": [s.get("title") for s in desc.get("sources", [])],
            "draft_status": existing.get("review_status"), "validation_result": "previously_validated",
            "approval_status": "pending",
        })
        return {"status": existing.get("review_status", "NeedsReview").lower(), **desc}

    # Nothing found anywhere - try offline evidence first (deterministic,
    # no network), then live agent research (best-effort).
    model_key = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")
    evidence = None
    for candidate in qmg.SOURCES_DIR.glob("*.json") if qmg.SOURCES_DIR.exists() else []:
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if data.get("model_key") == model_key or _tokens_overlap(data.get("label", ""), query):
            evidence = data
            break

    sources_consulted: list[str] = []
    if evidence is None:
        evidence = await research_via_agent(query)

    if evidence is None:
        append_research_log({
            "queried_model": query, "action": "research", "graph_lookup_result": "not_found",
            "sources_consulted": [], "draft_status": "none", "validation_result": "n/a",
            "approval_status": "n/a",
        })
        return {
            "status": "not_documented",
            "message": (
                f"{query!r} is not yet documented in the approved quant-model graph, "
                "and no sufficiently authoritative source was found to draft it "
                "automatically. Add a reviewed evidence file under quant_model_sources/ "
                "or ask a developer to research and draft it."
            ),
        }

    sources_consulted = [s.get("title") for s in evidence.get("sources", [])]
    result = draft_from_evidence(evidence, persist=True)
    status = "needsreview" if result["validation_passed"] else "draft_incomplete"
    message = (
        f"No approved metadata existed for {query!r}, so a new draft was researched "
        f"and {'validated' if result['validation_passed'] else 'built, but it did NOT pass validation'} "
        "just now. It is NOT yet an approved fact - a developer must review it in "
        "quant_model_view.html before it is treated as canonical."
    )
    payload = {
        "status": status,
        "message": message,
        "model_uri": result["model_uri"],
        "sources_consulted": sources_consulted,
        "validation_issues": result["issues"],
    }
    if result["validation_passed"]:
        # Show what was actually drafted, not just a status message -
        # read it back from wherever draft_from_evidence() just wrote it
        # (drafts.ttl on success).
        drafts = load_drafts()
        model_uri = URIRef(result["model_uri"])
        asserted, inferred, combined = reason(drafts)
        payload.update(describe_model(model_uri, asserted, inferred, combined))
    return payload


def format_research_answer(result: dict) -> str:
    """Renders research_quant_model()'s result dict as one labeled,
    prompt-ready block - mirrors quant_model_graph.format_model_answer()
    but for the background-research path, where the headline fact is
    almost always going to be "this is NOT an approved canonical fact
    yet" and that must be impossible to miss."""

    status = result["status"]
    if status == "approved":
        return qmg.format_model_answer(result)

    if status == "not_documented":
        return f"NOT YET DOCUMENTED: {result['message']}"

    lines = [
        f"QUANT-MODEL METADATA - {status.upper()} (NOT APPROVED - do not present as a canonical/authoritative fact):",
        f"  {result.get('message', '')}",
    ]
    if result.get("sources_consulted"):
        lines.append(f"  Sources consulted: {', '.join(result['sources_consulted'])}")
    if result.get("validation_issues"):
        lines.append("  Validation issues:")
        lines += [f"    - {issue}" for issue in result["validation_issues"]]
    if "label" in result:
        # a full describe_model()-shaped dict (existing draft found) - reuse
        # the same rendering, but the NEEDSREVIEW/DRAFT status line above
        # already carries the "not approved" warning.
        lines.append("")
        lines.append(qmg.format_model_answer(result))
    return "\n".join(lines)


def _tokens_overlap(label: str, query: str) -> bool:
    label_tokens = set(re.findall(r"[a-z]+", label.lower()))
    query_tokens = set(re.findall(r"[a-z]+", query.lower()))
    return bool(label_tokens & query_tokens) and len(label_tokens & query_tokens) >= min(2, len(label_tokens))


# ---------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------

def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(1)
    cmd = sys.argv[1]

    if cmd == "draft":
        model_key = sys.argv[2]
        result = draft_from_file(model_key)
        print(json.dumps(result, indent=2))

    elif cmd == "validate":
        model_key = sys.argv[2]
        evidence = load_evidence_file(model_key)
        g, model_uri = build_draft_graph(evidence)
        passed, issues, _ = validate_draft(g, model_uri)
        print(f"[{'PASS' if passed else 'FAIL'}] {model_key}")
        for issue in issues:
            print(f"  - {issue}")

    elif cmd == "approve":
        query = sys.argv[2]
        approver_flag = "--approver"
        approver = "unspecified"
        if approver_flag in sys.argv:
            approver = sys.argv[sys.argv.index(approver_flag) + 1]
        result = approve(query, approver)
        if result.ok:
            print(f"[APPROVED] {result.model_key} by {approver!r}")
        else:
            print(f"[REJECTED] {result.model_key}")
            for issue in result.issues:
                print(f"  - {issue}")

    elif cmd == "research":
        query = " ".join(sys.argv[2:])
        result = asyncio.run(research_quant_model(query))
        print(json.dumps(result, indent=2, default=str))

    else:
        print(f"Unknown command {cmd!r}. See module docstring / README.md.")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
