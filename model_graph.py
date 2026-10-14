"""The model graph: deterministic RDF construction, review status, promotion.

One record in, one set of triples out, every time.  No agent writes RDF
anywhere in this project - agents return JSON claims and this module decides
what becomes a triple.  That separation is the reason a draft can be reviewed
at all: everything in the graph got there through a function you can read.

WHAT MAKES THIS A GRAPH RATHER THAN A PILE OF RECORDS
-----------------------------------------------------
Per-model children (an equation, an input, a limitation) are owned by their
model: ``qf:HestonModel_Cp_MeanReversionSpeed`` means what it means only for
Heston, and carries Heston's own definition and evidence.

Two kinds of node are SHARED instead, and they are what one-hop traversal runs
on:

  qf:Instrument_EquityOption   every model that prices equity options points here
  qf:Concept_MeanReversionSpeed  every model with a mean-reversion speed points here

So "which models price swaptions?" and "which models share this parameter?" are
single hops, and the vocabulary grows on its own as research runs - nothing has
to be pre-declared, which is precisely what the old closed instrument list
could not do.

Shared nodes are written into BOTH graphs. They are two triples each, and the
alternative is a promoted model holding a dangling reference to a node still
sitting in the drafts file.

TWO THINGS THAT LOOK LIKE STYLE AND ARE NOT
-------------------------------------------
* The header lives in a separate file and is re-prepended on every write,
  because rdflib's Turtle serializer does not preserve source comments across a
  parse-modify-serialize round trip. Writing straight to the path would
  silently delete the disclaimer every single time.
* ``qf:`` is bound explicitly before serializing. Without it rdflib emits the
  namespace as ``ns1:`` and the drafts file reads differently from the
  approved one for no reason at all.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from rdflib import Graph, Literal, Namespace, RDF, RDFS, URIRef
from rdflib.namespace import XSD

import model_schema as ms
from model_schema import QF, SKOS, DCT

ROOT = Path(__file__).resolve().parent
APPROVED_PATH = ROOT / "models_approved.ttl"
APPROVED_HEADER_PATH = ROOT / "models_approved_header.ttl"
DRAFT_PATH = ROOT / "models_draft.ttl"
DRAFT_HEADER_PATH = ROOT / "models_draft_header.ttl"
SOURCES_DIR = ROOT / "quant_model_sources"
RESEARCH_LOG_PATH = SOURCES_DIR / "research_log.jsonl"
VIEW_JSON_PATH = ROOT / "quant_model_view.json"

# Shared-node type -> local-name prefix.
SHARED_PREFIX = {"Instrument": "Instrument", "Concept": "Concept"}


def harden_stdio() -> None:
    """Make this process printable regardless of the console's code page.

    Windows Store Python inherits a legacy CP-1252 console, and research-derived
    prose legitimately contains characters it cannot encode. Without this the
    work succeeds, the graph is written, and only the final print raises, so a
    caller reading the exit code concludes the whole action failed.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Load / write
# ---------------------------------------------------------------------------

def _parse(path: Path) -> Graph:
    graph = Graph()
    graph.bind("qf", QF)
    graph.bind("skos", SKOS)
    graph.bind("dct", DCT)
    if path.exists():
        graph.parse(path, format="turtle")
    return graph


def load_approved() -> Graph:
    return _parse(APPROVED_PATH)


def load_draft() -> Graph:
    return _parse(DRAFT_PATH)


def load_all() -> Graph:
    """Both partitions merged. For the workbench, which shows them side by side
    with their status visible - never for an approved-only answer."""
    graph = Graph()
    graph.bind("qf", QF)
    for triple in load_approved():
        graph.add(triple)
    for triple in load_draft():
        graph.add(triple)
    return graph


def _write(graph: Graph, path: Path, header_path: Path) -> None:
    graph.bind("qf", QF)
    graph.bind("skos", SKOS)
    graph.bind("dct", DCT)
    header = header_path.read_text(encoding="utf-8") if header_path.exists() else ""
    path.write_text(header + "\n" + graph.serialize(format="turtle"), encoding="utf-8")


def write_approved(graph: Graph) -> None:
    _write(graph, APPROVED_PATH, APPROVED_HEADER_PATH)


def write_draft(graph: Graph) -> None:
    _write(graph, DRAFT_PATH, DRAFT_HEADER_PATH)


# ---------------------------------------------------------------------------
# URIs
# ---------------------------------------------------------------------------

def model_local_name(label: str) -> str:
    """The URI local name for a model label.

    A label with no usable ASCII in it - a name in another script, or one
    that is all punctuation - gets a deterministic hash-derived name rather
    than an exception. Raising here fired at ASSEMBLY, after every field had
    been researched and paid for, and the run died with nothing written.
    """
    name = ms.local_name(label)
    if name:
        return name
    text = " ".join(str(label or "").split()).casefold()
    if not text:
        raise ValueError("cannot build a model URI from an empty label")
    return "Model" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


def model_uri(label: str) -> URIRef:
    return QF[model_local_name(label)]


def find_model_uri(graph: Graph, label: str) -> URIRef:
    return next(graph.subjects(RDFS.label, Literal(label)), model_uri(label))


def child_uri(model_name: str, field: str, item_local_name: str) -> URIRef:
    return QF[f"{model_name}_{ms.CHILD_INFIX[field]}_{item_local_name}"]


def shared_uri(kind: str, item_local_name: str) -> URIRef:
    return QF[f"{SHARED_PREFIX[kind]}_{item_local_name}"]


# ---------------------------------------------------------------------------
# Shared-node interning - where the knowledge graph actually grows.
# ---------------------------------------------------------------------------

# Merge only when the shorter name is wholly the head or tail of the longer,
# is long enough to be distinctive, and the remainder is a known contextual
# qualifier. Prefix containment alone merged OptionPrice with
# EuropeanPutOptionPrice, turning a generic output into a put-specific one.
# The allow-list is deliberately evidence-led:
#   Volatility / FactorVolatility        -> merged (suffix, 10 chars)
#   OptionPrice / EuropeanPutOptionPrice -> kept apart (product/type qualifier)
#   MeanReversionSpeed / MeanReversionLevel -> kept apart, neither contains the
#       other. This is the pair a token-overlap matcher gets wrong.
#   Rho / RhoPrime                       -> kept apart, "Rho" is below the floor
#   Stock / CommonStock                  -> merged (prefix, "common"): nine of
#       ten rounds named the instrument and split their vote between the two
#   Portfolio / DiversifiedPortfolio     -> merged, same reason
_ALIAS_MIN_LENGTH = 5
_ALIAS_QUALIFIERS = frozenset({"factor", "common", "diversified"})


def alias_of(name: str, existing: Iterable[str]) -> Optional[str]:
    """The existing name `name` should fold onto, or None."""
    key = name.casefold()
    for other in existing:
        other_key = other.casefold()
        if key == other_key:
            return other
        short, long = sorted((key, other_key), key=len)
        if len(short) < _ALIAS_MIN_LENGTH:
            continue
        qualifier = None
        if long.startswith(short):
            qualifier = long[len(short):]
        elif long.endswith(short):
            qualifier = long[:-len(short)]
        if qualifier in _ALIAS_QUALIFIERS:
            return other
    return None


def existing_shared(graph: Graph, kind: str) -> dict[str, URIRef]:
    """Local name -> URI for every shared node of `kind` already in the graph."""
    found: dict[str, URIRef] = {}
    for subject in graph.subjects(RDF.type, QF[kind]):
        local = str(subject).rsplit("#", 1)[-1]
        prefix = SHARED_PREFIX[kind] + "_"
        if local.startswith(prefix):
            found[local[len(prefix):]] = subject
    return found


def prune_shared_nodes(graph: Graph) -> None:
    """Remove project-minted shared nodes that no record reaches anymore."""
    links = {"Instrument": QF.pricesInstrument, "Concept": QF.concept}
    for kind, predicate in links.items():
        for node in list(graph.subjects(RDF.type, QF[kind])):
            if next(graph.subjects(predicate, node), None) is None:
                graph.remove((node, None, None))


def copy_shared_definitions(target: Graph, *sources: Graph) -> None:
    """Make shared references self-contained in the partition being written.

    The interning pool spans draft and approved graphs. When a URI is reused
    from the other partition, its type and label must cross with it or the new
    partition contains a dangling, unreadable reference.
    """
    shared = set(target.objects(None, QF.pricesInstrument))
    shared.update(target.objects(None, QF.concept))
    for node in shared:
        if next(target.objects(node, RDF.type), None) is not None:
            continue
        for source in sources:
            for predicate in (RDF.type, RDFS.label):
                for value in source.objects(node, predicate):
                    target.add((node, predicate, value))


def intern_concept(graph: Graph, label: str, *, kind: str = "Concept",
                   known: Optional[dict[str, URIRef]] = None) -> Optional[URIRef]:
    """Find or mint the shared node for `label`, and return its URI.

    `known` lets a caller pool nodes across several graphs (draft + approved)
    so the same instrument does not exist twice under two spellings. Passing it
    also makes a batch write deterministic regardless of item order.
    """
    name = ms.local_name(label)
    if not name:
        return None
    pool = existing_shared(graph, kind) if known is None else known
    match = name if name in pool else alias_of(name, pool)
    if match is not None:
        return pool[match]
    uri = shared_uri(kind, name)
    graph.add((uri, RDF.type, QF[kind]))
    graph.add((uri, RDFS.label, Literal(label)))
    pool[name] = uri
    return uri


# ---------------------------------------------------------------------------
# Record -> triples. Deterministic: same record, same graph, always.
# ---------------------------------------------------------------------------

def build_model_graph(record: dict, *, shared_pool: Optional[dict] = None) -> tuple[Graph, URIRef]:
    """Turn one validated record into its triples.

    Pure. No network, no clock, no LLM. Every value written here came from the
    record; anything the record does not carry is absent rather than guessed,
    which is why two runs over the same record produce byte-identical Turtle.
    """
    label = (record.get("label") or "").strip()
    if not label:
        raise ValueError("a record must carry a label before it can be written")

    graph = Graph()
    graph.bind("qf", QF)
    uri = URIRef(record.get("model_uri") or record.get("uri") or str(model_uri(label)))
    name = str(uri).rsplit("#", 1)[-1]
    pools = shared_pool if shared_pool is not None else {}

    graph.add((uri, RDF.type, QF.QuantitativeModel))
    graph.add((uri, RDFS.label, Literal(label)))
    # The canonical payload preserves nested types and order; navigable triples
    # remain a projection of the SAME record, never a second editable definition.
    if record.get("schema_version") == ms.SCHEMA_VERSION:
        graph.add((uri, QF.cardPayload, Literal(json.dumps(record, ensure_ascii=False, sort_keys=True))))
        graph.add((uri, QF.cardId, Literal(record["card_id"])))
        graph.add((uri, QF.cardRevision, Literal(record["revision"], datatype=XSD.integer)))
    if record.get("definition"):
        graph.add((uri, SKOS.definition, Literal(record["definition"])))

    status = record.get("review_status") or "Draft"
    graph.add((uri, QF.reviewStatus, QF[status]))
    if record.get("drafted_by"):
        graph.add((uri, QF.draftedBy, Literal(record["drafted_by"])))

    # Sources first: children reference them by id, so they must exist as URIs
    # before anything can point at one.
    evidence_uris: dict[str, URIRef] = {}
    for source in record.get("sources") or []:
        source_id = source.get("id") or source.get("url") or source.get("title")
        local = ms.local_name(source_id)
        if not local:
            continue
        ev_uri = child_uri(name, "sources", local)
        # Keyed three ways so an item can name its source by id, by URL, or by
        # the URI it was read back as. All three spellings occur in practice.
        evidence_uris[str(source.get("id") or "")] = ev_uri
        evidence_uris.setdefault(str(source.get("url") or ""), ev_uri)
        evidence_uris.setdefault(str(ev_uri), ev_uri)
        graph.add((uri, QF.hasSource, ev_uri))
        graph.add((ev_uri, RDF.type, QF.Evidence))
        graph.add((ev_uri, DCT.title, Literal(source["title"])))
        if source.get("creators"):
            graph.add((ev_uri, DCT.creator, Literal(source["creators"])))
        if source.get("year"):
            graph.add((ev_uri, DCT.issued, Literal(str(source["year"]))))
        graph.add((ev_uri, QF.sourceURL, Literal(source.get("url", ""), datatype=XSD.anyURI)))
        graph.add((ev_uri, QF.structuredValue, Literal(json.dumps(source, ensure_ascii=False))))
        graph.add((ev_uri, QF.sourceType, QF[source.get("source_type") or "WebSource"]))
        graph.add((ev_uri, QF.sourceRole, Literal(source.get("source_role") or "unclassified")))
        if source.get("claim_text"):
            graph.add((ev_uri, QF.claimText, Literal(source["claim_text"])))
        if source.get("retrieval_date"):
            graph.add((ev_uri, QF.retrievalDate,
                       Literal(source["retrieval_date"], datatype=XSD.date)))
        for cited in source.get("cited_urls") or []:
            graph.add((ev_uri, QF.citedPage, Literal(cited, datatype=XSD.anyURI)))

    def _evidence_for(item: dict) -> list[URIRef]:
        """Resolve an item's evidence, however the caller spelled it.

        A freshly researched item names its source by id (``evidence_ref``); an
        item that came back out of the graph names it by URI (``evidence``).
        Reading only the first spelling silently dropped every per-item
        evidence link whenever a record was rewritten - which set_field and
        every carry-forward do - so a reviewer lost the answer to "which source
        backs this parameter?" the first time anyone edited the record.
        """
        refs = (item.get("evidence_ref") or item.get("evidence_refs")
                or item.get("evidence") or [])
        if isinstance(refs, str):
            refs = [refs]
        found = [evidence_uris[str(ref)] for ref in refs
                 if str(ref) in evidence_uris]
        return sorted(set(found), key=str)

    for field in ms.LIST_FIELDS:
        items = record.get(field) or []
        predicate = ms.FIELD_PREDICATES[field]

        if field in ms.SHARED_FIELDS:
            # Instruments ARE the shared node - there is no per-model copy,
            # because "equity option" does not mean something different to
            # Heston than it does to Black-Scholes.
            pool = pools.setdefault("Instrument", {})
            for item in items:
                target = intern_concept(graph, item.get("label") or item["local_name"],
                                        kind="Instrument", known=pool)
                if target is not None:
                    graph.add((uri, predicate, target))
            continue

        for item in items:
            item_uri = child_uri(name, field, item["local_name"])
            graph.add((uri, predicate, item_uri))
            graph.add((item_uri, RDF.type, ms.CHILD_CLASSES[field]))
            graph.add((item_uri, RDFS.label, Literal(item["label"])))
            graph.add((item_uri, QF.structuredValue, Literal(json.dumps(item, ensure_ascii=False))))
            if "order" in item:
                graph.add((item_uri, QF.stepOrder, Literal(item["order"], datatype=XSD.integer)))
            # `ref_predicate`, never `predicate`: rebinding the field's own
            # predicate here linked every item after the first to the model by
            # whichever cross-reference predicate this loop ended on, so a
            # second calibration parameter arrived in the graph as an output.
            for ref_key, target_field, ref_predicate in (("input_refs", "inputs", QF.usesInput),
                    ("equation_refs", "equations", QF.usesEquation), ("output_refs", "outputs", QF.producesOutput)):
                for ref in item.get(ref_key, []):
                    graph.add((item_uri, ref_predicate, child_uri(name, target_field, ref)))
            if item.get("definition"):
                graph.add((item_uri, SKOS.definition, Literal(item["definition"])))
            if item.get("symbol"):
                graph.add((item_uri, QF.symbol, Literal(item["symbol"])))
            if field == "equations" and item.get("latex"):
                graph.add((item_uri, QF.latex, Literal(item["latex"])))
            for ev_uri in _evidence_for(item):
                graph.add((item_uri, QF.sourceEvidence, ev_uri))
            # The per-model node keeps its own meaning; the concept link is what
            # lets a query cross from this model to every other one that uses
            # the same quantity.
            if field in ms.CONCEPT_LINKED_FIELDS:
                pool = pools.setdefault("Concept", {})
                concept = intern_concept(graph, item["local_name"],
                                         kind="Concept", known=pool)
                if concept is not None:
                    graph.add((item_uri, QF.concept, concept))

    # Which registered pricing adapters implement this model - the explicit,
    # reviewer-made link between the knowledge graph and the pricing engine.
    _write_pricing_links(graph, uri, record.get("pricing_links") or [])

    # Gap markers, sorted so the serialization cannot churn.
    for field in sorted(set(record.get("not_determined") or ())):
        graph.add((uri, QF.fieldNotDetermined, Literal(field)))
    for field in sorted(set(record.get("not_applicable") or ())):
        graph.add((uri, QF.fieldNotApplicable, Literal(field)))

    # How each field was established. The workbench reads this to show a
    # reviewer whether a fact rests on a 3-of-3 cross-examined consensus or a
    # bare 2-of-3 - the difference that should drive scrutiny. Storing it as
    # structure beats parsing it back out of claim_text.
    for field, meta in sorted((record.get("field_provenance") or {}).items()):
        if field not in ms.CORE_FIELDS or not isinstance(meta, dict):
            continue
        prov_uri = QF[f"{name}_Prov_{ms.pascal(field)}"]
        graph.add((uri, QF.fieldProvenance, prov_uri))
        graph.add((prov_uri, RDF.type, QF.FieldProvenance))
        graph.add((prov_uri, QF.field, Literal(field)))
        graph.add((prov_uri, QF.method, Literal(meta.get("method") or "agent")))
        for key, predicate in (
            ("agreement", QF.consensusAgreement),
            ("rounds_run", QF.consensusRounds),
        ):
            if isinstance(meta.get(key), int):
                graph.add((prov_uri, predicate,
                           Literal(meta[key], datatype=XSD.integer)))
        if meta.get("verdict"):
            graph.add((prov_uri, QF.crossExaminationVerdict, Literal(meta["verdict"])))
        if meta.get("cross_examination_status"):
            graph.add((prov_uri, QF.crossExaminationStatus,
                       Literal(meta["cross_examination_status"])))
        # How strongly the value is held, and on what basis. A value the
        # research ladder caught on the way down is admitted, but it may never
        # sit in the graph looking like a value several rounds agreed on: a
        # reviewer triaging by confidence has to be able to find it.
        if meta.get("confidence"):
            graph.add((prov_uri, QF.fieldConfidence, Literal(meta["confidence"])))
        if meta.get("consensus_tier"):
            graph.add((prov_uri, QF.consensusTier, Literal(meta["consensus_tier"])))
        if meta.get("salvaged"):
            graph.add((prov_uri, QF.consensusSalvaged,
                       Literal(True, datatype=XSD.boolean)))
        if meta.get("diagnostics"):
            graph.add((prov_uri, QF.provenanceDiagnostics,
                       Literal(json.dumps(meta["diagnostics"], sort_keys=True))))
        if meta.get("entered_by"):
            graph.add((prov_uri, QF.enteredBy, Literal(meta["entered_by"])))
        # Why a field is empty. A bare gap marker says only THAT research came
        # back with nothing; a reader of the documentation needs to know
        # whether that means "unresearched" or "searched, and none exists".
        if meta.get("reason"):
            graph.add((prov_uri, QF.statusReason, Literal(meta["reason"])))
        if meta.get("modified"):
            graph.add((prov_uri, DCT.modified, Literal(meta["modified"])))
        for ev_uri in _evidence_for(meta):
            graph.add((prov_uri, QF.sourceEvidence, ev_uri))

    return graph, uri


# ---------------------------------------------------------------------------
# Triples -> record. The inverse, used by retrieval, validation and the view.
# ---------------------------------------------------------------------------

def _one(graph: Graph, subject, predicate) -> Optional[str]:
    for value in graph.objects(subject, predicate):
        return str(value)
    return None


def _label_of(graph: Graph, subject) -> str:
    return _one(graph, subject, RDFS.label) or str(subject).rsplit("#", 1)[-1]


def _item_local_name(model_name: str, field: str, child) -> str:
    """Recover the item's name from its model-owned child URI.

    ``read_record`` feeds records back into ``write_record`` during refinement
    and hand edits.  Returning the whole child URI suffix made each rewrite
    prepend ``<Model>_<Field>_`` again.  Strip every repeated copy so this also
    repairs records written by older versions of the builder.
    """
    local = str(child).rsplit("#", 1)[-1]
    if field in ms.SHARED_FIELDS:
        prefix = SHARED_PREFIX["Instrument"] + "_"
        return local[len(prefix):] if local.startswith(prefix) else local
    prefix = f"{model_name}_{ms.CHILD_INFIX[field]}_"
    while local.startswith(prefix):
        local = local[len(prefix):]
    return local


def _order_key(value: Any) -> float:
    """A sort key that survives a step order stored as "1" beside a 2.

    The coercer now writes integers, but the graph already holds records
    written before it did, and one string order made a record unreadable and
    took the whole workbench export down with it.
    """
    if isinstance(value, bool):
        return float("inf")
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("inf")


def _read_evidence(graph: Graph, ev_uri) -> dict:
    # The id is recovered from the URI rather than dropped. Without it a
    # rewritten record re-minted every evidence URI from the source's URL, so
    # the URIs changed on each write and every per-item evidence link broke.
    local = str(ev_uri).rsplit("#", 1)[-1]
    result = {
        "uri": str(ev_uri),
        "id": local.split("_Ev_", 1)[-1] if "_Ev_" in local else local,
        "title": _one(graph, ev_uri, DCT.title),
        "creators": _one(graph, ev_uri, DCT.creator),
        "year": _one(graph, ev_uri, DCT.issued),
        "url": _one(graph, ev_uri, QF.sourceURL),
        "source_type": (_one(graph, ev_uri, QF.sourceType) or "").rsplit("#", 1)[-1],
        "source_role": _one(graph, ev_uri, QF.sourceRole),
        "claim_text": _one(graph, ev_uri, QF.claimText),
        "retrieval_date": _one(graph, ev_uri, QF.retrievalDate),
        "cited_urls": sorted(str(u) for u in graph.objects(ev_uri, QF.citedPage)),
    }
    structured = _one(graph, ev_uri, QF.structuredValue)
    if structured:
        result.update(json.loads(structured))
    result["uri"] = str(ev_uri)
    return result


def read_record(graph: Graph, uri: URIRef) -> dict:
    """Everything the graph holds about one model, as a plain dict.

    This is what "know one node, get everything" returns. One node in, the
    complete record out - no second lookup, no ranking, no packing.
    """
    payload = _one(graph, uri, QF.cardPayload)
    if payload:
        record = json.loads(payload)
        record.update(uri=str(uri), model_uri=str(uri), local_name=str(uri).rsplit("#", 1)[-1],
                      review_status=(_one(graph, uri, QF.reviewStatus) or "").rsplit("#", 1)[-1])
        record["approved_by"] = _one(graph, uri, QF.approvedBy)
        # The triples are the source of truth for links: a link is added or
        # moved without rewriting the card, so the payload may predate it.
        record["pricing_links"] = read_pricing_links(graph, uri)
        # Enrich projected node URIs for the existing graph UI.
        for field in ms.LIST_FIELDS:
            for item in record.get(field, []):
                if field in ms.SHARED_FIELDS:
                    item["uri"] = str(next((n for n in graph.objects(uri, ms.FIELD_PREDICATES[field])
                        if _label_of(graph, n) == item["label"]), ""))
                else:
                    item["uri"] = str(child_uri(record["local_name"], field, item["local_name"]))
                    concept = _one(graph, URIRef(item["uri"]), QF.concept)
                    if concept: item["concept"] = concept
        return record
    name = str(uri).rsplit("#", 1)[-1]
    record: dict[str, Any] = {
        "uri": str(uri),
        "local_name": name,
        "label": _label_of(graph, uri),
        "definition": _one(graph, uri, SKOS.definition),
        "review_status": (_one(graph, uri, QF.reviewStatus) or "").rsplit("#", 1)[-1] or None,
        "drafted_by": _one(graph, uri, QF.draftedBy),
        "approved_by": _one(graph, uri, QF.approvedBy),
        "modified": _one(graph, uri, DCT.modified),
    }

    for field in ms.LIST_FIELDS:
        predicate = ms.FIELD_PREDICATES[field]
        items = []
        for child in graph.objects(uri, predicate):
            entry = {
                "uri": str(child),
                "local_name": _item_local_name(name, field, child),
                "label": _label_of(graph, child),
                "symbol": _one(graph, child, QF.symbol),
                "definition": _one(graph, child, SKOS.definition),
            }
            structured = _one(graph, child, QF.structuredValue)
            if structured:
                entry.update(json.loads(structured))
            if field == "equations":
                entry["latex"] = _one(graph, child, QF.latex)
            concept = _one(graph, child, QF.concept)
            if concept:
                entry["concept"] = concept
            entry["evidence"] = sorted(
                str(ev) for ev in graph.objects(child, QF.sourceEvidence)
            )
            items.append(entry)
        record[field] = sorted(items, key=lambda one: (_order_key(one.get("order")), one["local_name"]))

    record["sources"] = sorted(
        (_read_evidence(graph, ev) for ev in graph.objects(uri, QF.hasSource)),
        key=lambda one: (one.get("title") or "", one["uri"]),
    )
    record["not_determined"] = sorted(
        str(one) for one in graph.objects(uri, QF.fieldNotDetermined)
    )
    record["not_applicable"] = sorted(
        str(one) for one in graph.objects(uri, QF.fieldNotApplicable)
    )

    provenance: dict[str, dict] = {}
    for prov in graph.objects(uri, QF.fieldProvenance):
        field = _one(graph, prov, QF.field)
        if not field:
            continue
        entry = {
            "method": _one(graph, prov, QF.method),
            "verdict": _one(graph, prov, QF.crossExaminationVerdict),
            "cross_examination_status": _one(
                graph, prov, QF.crossExaminationStatus),
            "confidence": _one(graph, prov, QF.fieldConfidence) or "high",
            "consensus_tier": _one(graph, prov, QF.consensusTier),
            "salvaged": _one(graph, prov, QF.consensusSalvaged) == "true",
            "entered_by": _one(graph, prov, QF.enteredBy),
            "reason": _one(graph, prov, QF.statusReason),
            "modified": _one(graph, prov, DCT.modified),
            "evidence": sorted(
                str(ev) for ev in graph.objects(prov, QF.sourceEvidence)
            ),
        }
        for key, predicate in (("agreement", QF.consensusAgreement),
                               ("rounds_run", QF.consensusRounds)):
            raw = _one(graph, prov, predicate)
            entry[key] = int(raw) if raw and raw.isdigit() else None
        raw_diagnostics = _one(graph, prov, QF.provenanceDiagnostics)
        if raw_diagnostics:
            try:
                entry["diagnostics"] = json.loads(raw_diagnostics)
            except json.JSONDecodeError:
                entry["diagnostics"] = {"error": "invalid_diagnostics_json"}
        provenance[field] = entry
    record["field_provenance"] = provenance
    record["pricing_links"] = read_pricing_links(graph, uri)
    return record


def read_pricing_links(graph: Graph, uri) -> list[dict]:
    """The adapters linked to a model, each with who linked it and when."""
    links = []
    for raw in graph.objects(uri, QF.pricingLink):
        try:
            link = json.loads(str(raw))
        except json.JSONDecodeError:
            continue
        if isinstance(link, dict) and link.get("adapter"):
            links.append(link)
    return sorted(links, key=lambda one: one["adapter"])


def _write_pricing_links(graph: Graph, uri, links: list[dict]) -> None:
    graph.remove((uri, QF.implementedByAdapter, None))
    graph.remove((uri, QF.pricingLink, None))
    for link in sorted(links, key=lambda one: one["adapter"]):
        graph.add((uri, QF.implementedByAdapter, Literal(link["adapter"])))
        graph.add((uri, QF.pricingLink, Literal(json.dumps(link, sort_keys=True))))


def all_models(graph: Graph) -> list[URIRef]:
    return sorted(set(graph.subjects(RDF.type, QF.QuantitativeModel)), key=str)


# ---------------------------------------------------------------------------
# Subgraph extraction - what "one model's record" means, exactly.
# ---------------------------------------------------------------------------

def _owned_children(graph: Graph, uri: URIRef) -> set:
    """Nodes belonging to this model alone. Shared nodes are NOT owned."""
    owned: set = set()
    for field in ms.LIST_FIELDS:
        if field in ms.SHARED_FIELDS:
            continue
        for child in graph.objects(uri, ms.FIELD_PREDICATES[field]):
            owned.add(child)
            owned.update(graph.objects(child, QF.sourceEvidence))
    owned.update(graph.objects(uri, QF.hasSource))
    owned.update(graph.objects(uri, QF.fieldProvenance))
    return owned


def extract_model_subgraph(graph: Graph, uri: URIRef) -> Graph:
    """Every triple that is part of this model's record, shared nodes included.

    Shared nodes are COPIED rather than moved, so a promoted record is
    self-contained while the drafts that still reference them keep theirs.
    """
    out = Graph()
    out.bind("qf", QF)
    for triple in graph.triples((uri, None, None)):
        out.add(triple)
    for child in _owned_children(graph, uri):
        for triple in graph.triples((child, None, None)):
            out.add(triple)
    shared_nodes = set(graph.objects(uri, QF.pricesInstrument))
    for child in _owned_children(graph, uri):
        shared_nodes.update(graph.objects(child, QF.concept))
    for shared in shared_nodes:
        for triple in graph.triples((shared, None, None)):
            out.add(triple)
    return out


def remove_model(graph: Graph, uri: URIRef) -> None:
    """Drop one model and its owned children, leaving shared nodes in place."""
    for child in _owned_children(graph, uri):
        graph.remove((child, None, None))
    graph.remove((uri, None, None))


# ---------------------------------------------------------------------------
# Writing a record into the draft graph.
# ---------------------------------------------------------------------------

def write_record(record: dict, *, graph: Optional[Graph] = None) -> dict:
    """Write one record into the draft graph, replacing any earlier version.

    Sets Draft unconditionally, then promotes to NeedsReview only if the record
    passes the draft-stage validator. A record that cannot even declare its own
    gaps stays Draft, where it is visibly unfinished.
    """
    drafts = load_draft() if graph is None else graph
    approved = load_approved()

    # Pool shared nodes across both partitions so an instrument already known
    # to an approved model is reused rather than minted a second time.
    pools: dict[str, dict] = {}
    for kind in SHARED_PREFIX:
        pool = existing_shared(drafts, kind)
        pool.update(existing_shared(approved, kind))
        pools[kind] = pool

    previous_uri = URIRef(record.get("model_uri") or record.get("uri") or str(find_model_uri(drafts, record["label"])))
    previous = read_record(drafts, previous_uri) if (previous_uri, RDF.type, QF.QuantitativeModel) in drafts else {}
    if record.get("schema_version") == ms.SCHEMA_VERSION or previous.get("schema_version") == ms.SCHEMA_VERSION:
        record = ms.migrate_card({**record, "model_uri": str(previous_uri)})
        record["revision"] = previous.get("revision", 0) + 1
        issues = ms.validate_card(record)
    else:
        issues = ms.validate_record({**record, "review_status": "Draft"}, stage="draft")
    record = {**record, "review_status": "NeedsReview" if not issues else "Draft"}

    model_graph, uri = build_model_graph(record, shared_pool=pools)
    copy_shared_definitions(model_graph, drafts, approved)
    remove_model(drafts, uri)
    for triple in model_graph:
        drafts.add(triple)
    prune_shared_nodes(drafts)
    if graph is None:
        write_draft(drafts)
    return {
        "model_uri": str(uri),
        "label": record["label"],
        "review_status": record["review_status"],
        "issues": issues,
    }


def _source_without_uri(source: dict) -> dict:
    """Return the serialisable source fields, excluding read-only graph data."""
    return {key: value for key, value in source.items() if key != "uri"}


def _source_reference_keys(source: dict) -> set[str]:
    """All stable spellings by which an item may refer to one evidence node."""
    return {
        str(value) for value in (
            source.get("uri"), source.get("id"), source.get("url"),
        ) if value
    }


def _evidence_references(record: dict, *, excluding_field: str = "") -> set[str]:
    """Evidence still used outside the field currently being replaced."""
    refs: set[str] = set()
    for field in ms.LIST_FIELDS:
        if field == excluding_field:
            continue
        for item in record.get(field) or []:
            values = (item.get("evidence_ref") or item.get("evidence_refs")
                      or item.get("evidence") or [])
            if isinstance(values, str):
                values = [values]
            refs.update(str(value) for value in values if value)
    for field, meta in (record.get("field_provenance") or {}).items():
        if field == excluding_field or not isinstance(meta, dict):
            continue
        values = (meta.get("evidence_ref") or meta.get("evidence_refs")
                  or meta.get("evidence") or [])
        if isinstance(values, str):
            values = [values]
        refs.update(str(value) for value in values if value)
    return refs


def _merge_edited_sources(submitted: list[dict], record: dict) -> list[dict]:
    """Keep evidence required by other fields when the bibliography is edited.

    ``sources`` is both the foundational bibliography and the evidence-node
    store for every researched field. Replacing it literally would leave
    child/provenance links dangling. The submitted bibliography wins, while
    evidence still referenced elsewhere is retained with its audit metadata.
    """
    referenced = _evidence_references(record, excluding_field="sources")
    required = [
        _source_without_uri(source) for source in record.get("sources") or []
        if _source_reference_keys(source) & referenced
    ]
    merged: list[dict] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    for source in [*submitted, *required]:
        source_id = str(source.get("id") or "").casefold()
        url = str(source.get("url") or "").casefold()
        if (source_id and source_id in seen_ids) or (url and url in seen_urls):
            continue
        merged.append(_source_without_uri(source))
        if source_id:
            seen_ids.add(source_id)
        if url:
            seen_urls.add(url)
    return merged


def set_field(label: str, field: str, value: Any, *, entered_by: str) -> dict:
    """Write one field by hand, stamped as human-entered.

    Routed through the SAME admission check the pipeline uses, so a reviewer
    cannot hand-write a value the pipeline itself would reject. The
    ``qf:enteredBy`` stamp is the other half: a hand-entered fact must never be
    silently blended with an agent-researched one, in either direction.
    """
    if field not in ms.CORE_FIELDS:
        return {"ok": False, "error": f"unknown field {field!r}"}
    if not entered_by or not entered_by.strip():
        return {"ok": False, "error": "a reviewer must be named"}

    coerced = ms.coerce_value(field, value)
    if coerced is None:
        return {"ok": False, "error": f"value does not fit the shape of {field!r}",
                "expected": ms.FIELD_VALUE_SHAPES.get(field)}

    drafts = load_draft()
    uri = find_model_uri(drafts, label)
    if (uri, RDF.type, QF.QuantitativeModel) not in drafts:
        return {"ok": False, "error": f"no draft named {label!r}"}

    record = read_record(drafts, uri)
    if field == "label" and coerced != record.get("label"):
        # Identity is stable across a rename, so the only thing a rename can
        # break is uniqueness: two nodes answering to one name. The old check
        # compared the URI with itself and never fired.
        wanted = coerced.casefold()
        for graph in (drafts, load_approved()):
            for other in graph.subjects(RDF.type, QF.QuantitativeModel):
                if other != uri and (_label_of(graph, other) or "").casefold() == wanted:
                    return {"ok": False,
                            "error": f"a model named {coerced!r} already exists"}
    if field == "sources":
        record[field] = _merge_edited_sources(coerced, record)
    else:
        record[field] = coerced
    # A hand-entered value closes whichever gap was declared on that field.
    record["not_determined"] = [f for f in record["not_determined"] if f != field]
    record["not_applicable"] = [f for f in record["not_applicable"] if f != field]
    record["field_provenance"] = {
        **(record.get("field_provenance") or {}),
        field: {"method": "human", "entered_by": entered_by.strip(),
                "modified": datetime.now(timezone.utc).isoformat()},
    }
    # read_record returns child dicts carrying "uri"; the builder mints its own.
    record["sources"] = [_source_without_uri(source)
                         for source in record["sources"]]

    new_uri = URIRef(record.get("model_uri") or str(uri))
    if new_uri != uri:
        approved = load_approved()
        if ((new_uri, RDF.type, QF.QuantitativeModel) in drafts
                or (new_uri, RDF.type, QF.QuantitativeModel) in approved):
            return {"ok": False,
                    "error": f"a model named {record['label']!r} already exists"}
        remove_model(drafts, uri)
        prune_shared_nodes(drafts)

    result = write_record(record, graph=drafts)
    write_draft(drafts)
    append_research_log({"action": "set-field", "model": label, "field": field,
                         "entered_by": entered_by.strip(),
                         "review_status": result["review_status"]})
    return {"ok": True, "field": field, "entered_by": entered_by.strip(),
            "review_status": result["review_status"], "issues": result["issues"]}


def set_gap(label: str, fields: Iterable[str], *, kind: str = "not_determined",
            clear: bool = False, reason: str = "",
            entered_by: str = "") -> dict:
    """Declare or clear a gap on an existing draft.

    The two gap kinds mean different things and only one of them is a task:
    not_determined is "research could not establish this", not_applicable is
    "this is meaningless for this kind of model". ``reason`` is the sentence
    the card and the documentation print beside the gap.
    """
    if kind not in ("not_determined", "not_applicable"):
        raise ValueError(f"unknown gap kind {kind!r}")
    if reason.strip() and not entered_by.strip():
        return {"ok": False, "error": "a reviewer must be named for a stated reason"}
    drafts = load_draft()
    uri = find_model_uri(drafts, label)
    if (uri, RDF.type, QF.QuantitativeModel) not in drafts:
        return {"ok": False, "error": f"no draft named {label!r}"}

    changed = list(dict.fromkeys(fields))
    if not changed:
        return {"ok": False, "error": "no fields named"}
    for field in changed:
        if field not in ms.CORE_FIELDS:
            return {"ok": False, "error": f"unknown field {field!r}"}
    record = read_record(drafts, uri)
    if not clear:
        identity = [field for field in changed if field in ms.IDENTITY_FIELDS]
        if identity:
            return {"ok": False,
                    "error": f"identity fields cannot be gaps: {', '.join(identity)}"}
        if kind == "not_applicable" and "sources" in changed:
            return {"ok": False,
                    "error": "sources cannot be not_applicable; every record needs evidence"}

    selected = list(record.get(kind) or [])
    other_kind = ("not_applicable" if kind == "not_determined"
                  else "not_determined")
    opposite = list(record.get(other_kind) or [])
    provenance = dict(record.get("field_provenance") or {})
    for field in changed:
        if clear:
            selected = [one for one in selected if one != field]
            continue
        selected = [one for one in selected if one != field] + [field]
        opposite = [one for one in opposite if one != field]
        # A declared gap and a value are mutually exclusive. Sources are the
        # sole exception: their nodes also store evidence for sibling fields,
        # so a missing foundational-sources result must not erase those pages.
        if field != "sources":
            record[field] = []
        provenance.pop(field, None)
        if reason.strip():
            provenance[field] = {
                "method": "human", "entered_by": entered_by.strip(),
                "reason": reason.strip(),
                "modified": datetime.now(timezone.utc).isoformat()}

    record[kind] = selected
    record[other_kind] = opposite
    record["field_provenance"] = provenance
    record["sources"] = [_source_without_uri(source)
                         for source in record.get("sources") or []]
    result = write_record(record, graph=drafts)
    write_draft(drafts)
    return {"ok": True, "fields": changed,
            "review_status": result["review_status"], "issues": result["issues"]}


def link_adapter(label: str, adapter: str, *, linked_by: str, unlink: bool = False) -> dict:
    """Record, move or remove the link between a model and a pricing adapter.

    The link is what tells the workflow which researched card documents a
    priced model. It used to be inferred from an exact name match, and none
    of the researched cards matched: "Black-Scholes Model" is not
    "Black-Scholes-Merton", so the documentation was written from an empty
    placeholder while fourteen researched fields sat unused.

    An adapter implements one model, so linking it here moves it away from
    wherever it was linked before, and the move is logged. A model may be
    implemented by several adapters. The link is written to every partition
    the model lives in, without rewriting the card, so an approved record
    stays exactly as it was approved.
    """
    from pricing_engine import ADAPTERS
    label = " ".join(str(label or "").split())
    if adapter not in ADAPTERS:
        return {"ok": False, "error": f"unknown pricing adapter {adapter!r}"}
    if not linked_by or not linked_by.strip():
        return {"ok": False, "error": "a reviewer must be named"}
    partitions = (("draft", load_draft(), write_draft), ("approved", load_approved(), write_approved))
    targets = {partition: {uri for uri in graph.subjects(RDFS.label, Literal(label))
                           if (uri, RDF.type, QF.QuantitativeModel) in graph}
               for partition, graph, _ in partitions}
    if not any(targets.values()):
        return {"ok": False, "error": f"no model named {label!r}"}

    link = {"adapter": adapter, "linked_by": linked_by.strip(),
            "linked_at": datetime.now(timezone.utc).isoformat()}
    moved_from: list[str] = []
    for partition, graph, writer in partitions:
        changed = False
        for uri in all_models(graph):
            links = read_pricing_links(graph, uri)
            kept = [one for one in links if one["adapter"] != adapter]
            if uri in targets[partition] and not unlink:
                kept.append(link)
            elif len(kept) != len(links) and uri not in targets[partition]:
                moved_from.append(_label_of(graph, uri))
            if kept != links:
                _write_pricing_links(graph, uri, kept)
                changed = True
        if changed:
            writer(graph)
    moved_from = sorted(set(moved_from))
    append_research_log({"action": "unlink-adapter" if unlink else "link-adapter",
                         "model": label, "adapter": adapter, "linked_by": linked_by.strip(),
                         "moved_from": moved_from or None})
    return {"ok": True, "model": label, "adapter": adapter, "linked": not unlink,
            "moved_from": moved_from}


DELETED_DIR_NAME = "deleted_models"


def delete_model(label: str, *, deleted_by: str, reason: str = "") -> dict:
    """Remove one model from BOTH partitions, keeping a copy of what went.

    "Entirely" is the point: a model promoted and then re-researched lives in
    the approved and the draft graph under one URI, and deleting only the card
    the reviewer clicked would leave the other answering to the same name.

    Deletion is the one edit the graph cannot undo on its own, so the removed
    triples are written to ``quant_model_sources/deleted_models/`` first, as
    Turtle that can be read straight back in, and the research log records who
    removed what and why. Shared instrument and concept nodes are left alone
    unless nothing else uses them.
    """
    label = " ".join(str(label or "").split())
    if not label:
        return {"ok": False, "error": "a model must be named"}
    if not deleted_by or not deleted_by.strip():
        return {"ok": False, "error": "a reviewer must be named"}

    partitions = (("draft", load_draft(), write_draft),
                  ("approved", load_approved(), write_approved))
    found: list[tuple[str, Graph, Callable, URIRef]] = []
    for partition, graph, writer in partitions:
        uri = next((subject for subject in graph.subjects(RDFS.label, Literal(label))
                    if (subject, RDF.type, QF.QuantitativeModel) in graph), None)
        if uri is not None:
            found.append((partition, graph, writer, uri))
    if not found:
        return {"ok": False, "error": f"no model named {label!r}"}

    stamped = datetime.now(timezone.utc)
    archive = Graph()
    archive.bind("qf", QF)
    archive.bind("skos", SKOS)
    archive.bind("dct", DCT)
    for _, graph, _, uri in found:
        for triple in extract_model_subgraph(graph, uri):
            archive.add(triple)
    archive_dir = SOURCES_DIR / DELETED_DIR_NAME
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_path = archive_dir / (
        f"{str(found[0][3]).rsplit('#', 1)[-1]}-{stamped.strftime('%Y%m%dT%H%M%SZ')}.ttl")
    header = (
        f"# Deleted model: {label}\n"
        f"# Deleted by:    {deleted_by.strip()}\n"
        f"# Deleted at:    {stamped.isoformat()}\n"
        f"# Partitions:    {', '.join(partition for partition, *_ in found)}\n"
        + (f"# Reason:        {' '.join(reason.split())}\n" if reason.strip() else "")
        + "#\n# Every triple the model owned, as it stood. To restore it, parse this\n"
          "# file into the partition it came from.\n"
    )
    archive_path.write_text(header + "\n" + archive.serialize(format="turtle"),
                            encoding="utf-8")

    # The archive is on disk before either partition is touched: a failure
    # between here and the last write leaves a copy, never a silent loss.
    for _, graph, writer, uri in found:
        remove_model(graph, uri)
        prune_shared_nodes(graph)
        writer(graph)

    append_research_log({
        "action": "delete", "model": label,
        "model_uri": str(found[0][3]),
        "partitions": [partition for partition, *_ in found],
        "deleted_by": deleted_by.strip(),
        "reason": " ".join(reason.split()) or None,
        "archive": str(archive_path),
        "triples_removed": len(archive),
    })
    return {"ok": True, "model": label,
            "partitions": [partition for partition, *_ in found],
            "triples_removed": len(archive), "archive": str(archive_path)}


# ---------------------------------------------------------------------------
# Promotion - the review gate.
# ---------------------------------------------------------------------------

def promote(label: str, approver: str, notes: str = "") -> dict:
    """Move one record from draft to approved, if it survives re-validation.

    Re-runs the approval-stage validator from scratch against what is actually
    in the graph. It never trusts a stored review_status: the whole value of
    the gate is that approval re-derives the judgement rather than inheriting
    it from whatever wrote the draft.
    """
    drafts = load_draft()
    approved = load_approved()
    uri = find_model_uri(drafts, label)

    if (uri, RDF.type, QF.QuantitativeModel) not in drafts:
        return {"ok": False, "model": label, "issues": [f"no draft named {label!r}"]}
    if not approver or not approver.strip():
        return {"ok": False, "model": label, "issues": ["an approver must be named"]}

    subgraph = extract_model_subgraph(drafts, uri)
    record = read_record(subgraph, uri)
    issues = ms.validate_record({**record, "review_status": "NeedsReview"},
                                stage="approval")
    if record.get("schema_version") == ms.SCHEMA_VERSION:
        issues = ms.validate_card(record, approval=True)
    if issues:
        return {"ok": False, "model": label, "issues": issues}

    stamped = datetime.now(timezone.utc).isoformat()
    subgraph.set((uri, QF.reviewStatus, QF.Approved))
    subgraph.add((uri, QF.approvedBy, Literal(approver.strip())))
    subgraph.add((uri, DCT.modified, Literal(stamped)))
    if notes:
        subgraph.add((uri, RDFS.comment, Literal(notes)))

    remove_model(approved, uri)
    for triple in subgraph:
        approved.add(triple)
    remove_model(drafts, uri)
    prune_shared_nodes(drafts)
    prune_shared_nodes(approved)

    write_approved(approved)
    write_draft(drafts)
    append_research_log({
        "action": "approve", "model": label, "approver": approver.strip(),
        "notes": notes, "model_uri": str(uri),
    })
    return {"ok": True, "model": label, "model_uri": str(uri),
            "approver": approver.strip(), "issues": []}


# ---------------------------------------------------------------------------
# Log + export
# ---------------------------------------------------------------------------

def append_research_log(record: dict) -> None:
    """Append one JSON line to the audit trail. Never overwrites."""
    try:
        SOURCES_DIR.mkdir(parents=True, exist_ok=True)
        entry = {"timestamp": datetime.now(timezone.utc).isoformat(), **record}
        with RESEARCH_LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def read_research_log(limit: int = 200) -> list[dict]:
    if not RESEARCH_LOG_PATH.exists():
        return []
    lines = RESEARCH_LOG_PATH.read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def export_view_data() -> dict:
    """Everything the workbench renders, in one JSON document."""
    approved, drafts = load_approved(), load_draft()
    models = []
    for graph, partition in ((approved, "approved"), (drafts, "draft")):
        for uri in all_models(graph):
            # The workbench renders cards, so the export is the migrated card
            # view - identity, revision and per-field disposition included.
            # Without it the Model Cards tab has no revision to show and no
            # way to tell a declared gap from a field nobody has reached yet.
            record = ms.migrate_card(read_record(graph, uri))
            record["partition"] = partition
            # Typeset once here, sanitised, so the workbench draws the formula
            # rather than printing LaTeX source. Export only: never written back.
            # An equation a researcher recorded without LaTeX is typeset from
            # its definition when the whole of that parses as one formula, and
            # every item's definition is rendered as prose, so a formula quoted
            # in a sentence is drawn there too.
            from math_render import prose, shorthand_to_latex, to_mathml
            if record.get("definition"):
                record["definition_html"] = prose(record["definition"])
            for field in ms.LIST_FIELDS:
                items = record.get(field)
                for item in items if isinstance(items, list) else []:
                    if not isinstance(item, dict):
                        continue
                    if item.get("definition"):
                        item["definition_html"] = prose(item["definition"])
                    latex = item.get("latex") or (field == "equations" and shorthand_to_latex(item.get("definition")))
                    if latex:
                        item["mathml"] = to_mathml(latex)
            record["validation"] = {
                "draft": ms.validate_record(record, stage="draft"),
                "approval": ms.validate_record(record, stage="approval"),
            }
            # The stricter v2 contract is reported beside the gate that
            # actually governs promotion, never in place of it: a legacy card
            # must stay readable while its new requirements are still open.
            record["card_validation"] = {
                "draft": ms.validate_card(record),
                "approval": ms.validate_card(record, approval=True),
            }
            models.append(record)

    combined = load_all()
    shared = []
    for kind in SHARED_PREFIX:
        for local, uri in sorted(existing_shared(combined, kind).items()):
            users = sorted({
                str(subject) for predicate in (QF.pricesInstrument, QF.concept)
                for subject in combined.subjects(predicate, uri)
            })
            shared.append({"uri": str(uri), "kind": kind, "local_name": local,
                           "label": _label_of(combined, uri), "used_by": users})

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "fields": list(ms.CORE_FIELDS),
        "field_gloss": dict(ms.FIELD_GLOSS),
        "review_statuses": list(ms.REVIEW_STATUSES),
        "models": sorted(models, key=lambda one: one["label"]),
        "shared_nodes": shared,
        "research_log": read_research_log(),
    }


def export_view_json(path: Optional[Path] = None) -> Path:
    target = path or VIEW_JSON_PATH
    target.write_text(
        json.dumps(export_view_data(), indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    return target


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    """The CLI contract, built separately so it can be parsed without running."""
    import argparse
    parser = argparse.ArgumentParser(description="Inspect and curate the model graph.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("export", help="regenerate quant_model_view.json")
    validate = sub.add_parser("validate", help="validate every record")
    validate.add_argument("--stage", choices=("draft", "approval"), default="draft")
    approve = sub.add_parser("approve", help="promote one draft")
    approve.add_argument("model")
    approve.add_argument("--approver", required=True)
    approve.add_argument("--notes", default="")
    setter = sub.add_parser("set-field", help="write one field by hand")
    setter.add_argument("model")
    setter.add_argument("field")
    setter.add_argument("--value", required=True, help="JSON value for the field")
    setter.add_argument("--entered-by", required=True)
    gap = sub.add_parser("flag-gap", help="declare a gap on a draft")
    gap.add_argument("model")
    gap.add_argument("fields", nargs="+")
    gap.add_argument("--applicable", action="store_true",
                     help="mark not_applicable instead of not_determined")
    gap.add_argument("--clear", action="store_true")
    gap.add_argument("--reason", default="",
                     help="why the field is empty, printed beside the gap")
    gap.add_argument("--entered-by", default="",
                     help="reviewer declaring the gap; required with --reason")
    link = sub.add_parser(
        "link-adapter", help="link a model to the pricing adapter that implements it")
    link.add_argument("model")
    link.add_argument("adapter")
    link.add_argument("--linked-by", required=True)
    link.add_argument("--unlink", action="store_true")
    delete = sub.add_parser(
        "delete", help="remove a model from both partitions (archived first)")
    delete.add_argument("model")
    delete.add_argument("--deleted-by", required=True)
    delete.add_argument("--reason", default="")
    return parser


def main() -> None:
    harden_stdio()
    args = build_parser().parse_args()

    if args.command == "export":
        print(f"wrote {export_view_json()}")
        return

    if args.command == "validate":
        failed = 0
        for graph, partition in ((load_approved(), "approved"), (load_draft(), "draft")):
            for uri in all_models(graph):
                record = read_record(graph, uri)
                issues = ms.validate_record(record, stage=args.stage)
                mark = "ok  " if not issues else "FAIL"
                print(f"{mark} [{partition}] {record['label']}")
                for issue in issues:
                    print(f"       - {issue}")
                failed += bool(issues)
        raise SystemExit(1 if failed else 0)

    if args.command == "approve":
        result = promote(args.model, args.approver, args.notes)
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if result["ok"] else 1)

    if args.command == "set-field":
        try:
            value = json.loads(args.value)
        except json.JSONDecodeError:
            value = args.value
        result = set_field(args.model, args.field, value,
                           entered_by=args.entered_by)
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if result.get("ok") else 1)

    if args.command == "flag-gap":
        result = set_gap(
            args.model, args.fields,
            kind="not_applicable" if args.applicable else "not_determined",
            clear=args.clear, reason=args.reason, entered_by=args.entered_by,
        )
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if result.get("ok") else 1)

    if args.command == "link-adapter":
        result = link_adapter(args.model, args.adapter, linked_by=args.linked_by,
                              unlink=args.unlink)
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if result.get("ok") else 1)

    if args.command == "delete":
        result = delete_model(args.model, deleted_by=args.deleted_by,
                              reason=args.reason)
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if result.get("ok") else 1)


if __name__ == "__main__":
    main()
