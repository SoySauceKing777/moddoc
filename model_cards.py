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


def linked_adapters(card):
    """The pricing adapters a reviewer has explicitly linked to this card."""
    return [link["adapter"] for link in (card or {}).get("pricing_links") or []]


PLACEHOLDER_DEFINITION = "Provisional knowledge card"


def provisional_definition(card):
    """The definition is still the sentence the upload wrote, not a description of the model."""
    return str((card or {}).get("definition") or "").startswith(PLACEHOLDER_DEFINITION)


def is_placeholder(card):
    """An empty card an upload created for its pricer: provisional definition
    AND nothing researched or entered yet. A card researched in place keeps
    the sentinel sentence until the coordinator replaces it, and judging it
    by that sentence alone once called a fifteen-field card empty."""
    return provisional_definition(card) and not any((card or {}).get(f) for f in ms.RESEARCH_FIELDS)


def card_serves_adapter(card, adapter):
    """May this card document (and be bound to) this adapter?"""
    return (card["label"].casefold() in adapter_card_names(adapter)
            or adapter in linked_adapters(card))


# How a card came to document an adapter, strongest first. `linked` is a
# reviewer's recorded decision; `name_match` is the old exact-label rule;
# `provisional` is the empty placeholder a pricer gets when neither exists.
LINK_BASES = ("linked", "name_match", "provisional")


def card_for_adapter(adapter, *, create=True):
    """The knowledge-graph card that documents `adapter`, and how it was found.

    Returns (card, basis). The explicit link wins over a name match, and an
    approved record over its draft. With `create=False` nothing is written:
    (None, None) says no card exists yet.
    """
    from pricing_engine import ADAPTERS
    cards = sorted(list_cards(), key=lambda c: c.get("partition") != "approved")
    linked = [c for c in cards if adapter in linked_adapters(c)]
    if linked:
        return linked[0], "linked"
    accepted = adapter_card_names(adapter)
    # Two cards can carry an adapter's name at once: the empty placeholder an
    # upload created, and the researched card written later under the same
    # name. The researched one documents; the placeholder is then inert and
    # safe to delete. Without this order the pick followed graph iteration.
    named = sorted((c for c in cards if c["label"].casefold() in accepted),
                   key=lambda c: (c.get("partition") != "approved", is_placeholder(c)))
    if named:
        return named[0], "name_match"
    if not create:
        return None, None
    name = ADAPTERS[adapter]["label"]
    # Identity comes from our registered adapter. Its unresearched theory does
    # not acquire fabricated sources, equations or a completed review status.
    card = ms.migrate_card({"label": name, "definition": f"Provisional knowledge card for the registered {name} pricing adapter; methodology requires evidence-backed enrichment.", "review_status": "Draft"})
    mg.write_record(card)
    return get_card(card["card_id"]), "provisional"


def ensure_adapter_card(adapter):
    return card_for_adapter(adapter)[0]


def card_for_model_name(name):
    """The researched card for a model no adapter implements, by name.

    Identity tiers only (exact, alias, coverage), never the fuzzy card-text
    match: a documentation page for the wrong model is worse than none, and
    the fuzzy tier once answered a question about Merton's credit model with
    Black-Scholes-Merton.
    """
    if not name:
        return None
    import model_retrieval as mr
    mr.reset_cache()
    record = mr.get_model(name, visibility="any", require_identity=True)
    if not record:
        return None
    try:
        return get_card(record["uri"])
    except MissingRecord:
        return None


def approve_card(identifier, reviewer, store=None):
    card = get_card(identifier)
    issues = ms.validate_card(card, approval=True)
    if issues: raise ValueError("; ".join(issues))
    result = mg.promote(card["label"], reviewer)
    if not result["ok"]: raise ValueError("; ".join(result["issues"]))
    approved = get_card(identifier)
    (store or Store()).snapshot(approved)
    return approved
