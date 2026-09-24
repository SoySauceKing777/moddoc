"""Versioned card operations over the existing deterministic RDF writer."""
from __future__ import annotations
import copy
from rdflib import URIRef
import model_graph as mg
import model_schema as ms
from workbench_store import MissingRecord, Store, now


def list_cards():
    cards = {}
    for partition, graph in (("approved", mg.load_approved()), ("draft", mg.load_draft())):
        for uri in mg.all_models(graph):
            card = ms.migrate_card(mg.read_record(graph, uri))
            card["partition"] = partition
            card["validation"] = {"draft": ms.validate_card(card), "approval": ms.validate_card(card, approval=True)}
            cards[card["card_id"]] = card
    return list(cards.values())


def get_card(identifier):
    for card in list_cards():
        if identifier in (card["card_id"], card["model_uri"], card["label"]): return card
    raise MissingRecord(f"Unknown model card: {identifier}")


def save_card(payload, *, reviewer, store=None, expected_revision=None):
    if not reviewer or not reviewer.strip(): raise ValueError("A reviewer/author must be named")
    store = store or Store()
    incoming = copy.deepcopy(payload)
    try: previous = get_card(incoming.get("card_id") or incoming.get("label"))
    except KeyError: previous = None
    if previous:
        if expected_revision != previous["revision"]: raise ValueError("Card changed; reload before saving")
        store.snapshot(previous)
        incoming.update(card_id=previous["card_id"], model_uri=previous["model_uri"])
    card = ms.migrate_card(incoming)
    issues = ms.validate_card(card)
    if issues: raise ValueError("; ".join(issues))
    for field in ms.CORE_FIELDS:
        if previous is None or card[field] != previous[field] or card["field_status"][field] != previous["field_status"][field]:
            card.setdefault("field_provenance", {})[field] = {
                **card.get("field_provenance", {}).get(field, {}), "method": "human", "entered_by": reviewer, "modified": now()}
    card.pop("validation", None)
    card.pop("partition", None)
    mg.write_record(card)
    saved = get_card(card["card_id"])
    store.snapshot(saved)
    return saved


def adapter_card_names(adapter):
    """Every exact card label this adapter answers to: its short label, the
    researched canonical name where one is registered, and the ' model'
    suffix either may carry. Exactness is deliberate - never a substring."""
    from pricing_engine import ADAPTERS
    entry = ADAPTERS[adapter]
    names = {entry["label"], entry["label"] + " model"}
    if entry.get("card_label"): names |= {entry["card_label"], entry["card_label"] + " model"}
    return {name.casefold() for name in names}


def ensure_adapter_card(adapter):
    from pricing_engine import ADAPTERS
    name = ADAPTERS[adapter]["label"]
    accepted = adapter_card_names(adapter)
    for card in list_cards():
        if card["label"].casefold() in accepted: return card
    # Identity comes from our registered adapter. Its unresearched theory does
    # not acquire fabricated sources, equations or a completed review status.
    card = ms.migrate_card({"label": name, "definition": f"Provisional knowledge card for the registered {name} pricing adapter; methodology requires evidence-backed enrichment.", "review_status": "Draft"})
    mg.write_record(card)
    return get_card(card["card_id"])


def approve_card(identifier, reviewer, store=None):
    card = get_card(identifier)
    issues = ms.validate_card(card, approval=True)
    if issues: raise ValueError("; ".join(issues))
    result = mg.promote(card["label"], reviewer)
    if not result["ok"]: raise ValueError("; ".join(result["issues"]))
    approved = get_card(identifier)
    (store or Store()).snapshot(approved)
    return approved
