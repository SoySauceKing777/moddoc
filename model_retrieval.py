"""Retrieval: name in, complete record out.

This replaces a ~4,200-line hybrid-vector GraphRAG stack (lexical + ONNX
vectors + reciprocal-rank fusion + one-hop predicate weighting + budget
profiles + a metrics ledger + a 53-question eval harness) that existed to rank
and pack fragments of a large heterogeneous graph. With the external ontology gone and the
schema down to nine fields, there is nothing left to rank: one model is ONE
node, and everything about it hangs off that node.  So retrieval is two
questions, not a pipeline:

    resolve(name) -> which node?
    read it       -> everything.

RESOLUTION IS TIERED, AND STOPS AT THE FIRST HIT
------------------------------------------------
1. exact       a caller holding a URI or a local name is not searching.
2. alias       acronyms and known spellings. SABR, BGM, CGMY, DCF, IRS.
               A lexical guarantee, never a semantic guess - an acronym that
               resolves by similarity resolves differently on a different day.
3. identity    token overlap, gated by COVERAGE rather than intersection.
4. card text   fuzzy match over the node's full prose card, optionally
               re-ranked by embeddings when the local model is installed.
               This is what answers "the model with the vol-of-vol parameter":
               the child labels are in the card.

WHY TIER 3 IS A COVERAGE TEST AND NOT AN INTERSECTION
------------------------------------------------------
It used to be a non-empty intersection, so one shared distinctive token was
enough.  A live run asked for the "Merton 1974 structural credit risk model"
and the surname `merton` alone matched the approved Black-Scholes-Merton
record, which was then returned to the user labelled APPROVED as the answer to
a question about corporate debt.  One surname, two unrelated models: an
intersection cannot separate them.  The query must now COVER the record's
identity, not merely touch it.

THE APPROVED-ONLY CHOKE POINT SURVIVES
---------------------------------------
``visibility="approved_only"`` is the default everywhere, and no agent tool may
change it.  ``visibility="any"`` reports which partition matched and never
claims a draft is approved.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any, Optional, Sequence

import model_graph as mg
import model_schema as ms
from model_schema import QF

# Tokens too generic to establish identity. A record whose whole name is
# generic tokens cannot be matched by tier 3 at all, which is correct.
GENERIC_TOKENS = frozenset({
    "model", "models", "pricing", "price", "option", "options", "risk",
    "stochastic", "volatility", "diffusion", "simulation", "method", "methods",
    "framework", "interest", "rate", "rates", "term", "structure", "valuation",
    "european", "american", "jump", "jumps", "quantitative", "formula",
})

# Expansions, not similarities. "sabr" must reach the SABR record every time,
# including on the day an embedding decides it is closer to something else.
ACRONYMS = {
    "bsm": "black scholes merton",
    "bs": "black scholes",
    "crr": "cox ross rubinstein binomial",
    "mc": "monte carlo",
    "sabr": "stochastic alpha beta rho",
    "gbm": "geometric brownian motion lognormal",
    "cir": "cox ingersoll ross square root",
    "cev": "constant elasticity of variance",
    "irs": "interest rate swap",
    "dcf": "discounted cash flow",
    "lbo": "leveraged buyout",
    "hjm": "heath jarrow morton",
    "bgm": "brace gatarek musiela libor market",
    "cgmy": "carr geman madan yor",
    "lsm": "least squares monte carlo",
    "vg": "variance gamma",
    # Short forms people actually type. Without these a card saying
    # "VolatilityOfVolatility" is unreachable from "vol-of-vol", which is how
    # anyone would phrase it.
    "vol": "volatility",
    "volvol": "volatility of volatility",
    "atm": "at the money strike",
    "iv": "implied volatility",
}

MODEL_ALIASES = {
    "black scholes": "black scholes merton",
    "black-scholes": "black scholes merton",
    "vanilla swap": "vanilla interest rate swap",
    "plain vanilla swap": "vanilla interest rate swap",
    "derman kani": "derman kani implied binomial tree",
    "local volatility tree": "derman kani implied binomial tree",
}

# At least a third of the query's content words must appear in the card.
# Lower than it looks: a three-word query needs one hit to shortlist, and the
# embedding re-rank decides between whatever ties at the top.
CARD_MATCH_FLOOR = 0.34


def harden_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Snapshot: the graphs, plus one prose card per model.
# ---------------------------------------------------------------------------

@dataclass
class Card:
    uri: str
    local_name: str
    label: str
    partition: str
    review_status: Optional[str]
    text: str
    identity_tokens: frozenset = dc_field(default_factory=frozenset)


_SNAPSHOT: Optional[tuple[tuple, dict]] = None


def _fingerprint() -> tuple:
    out = []
    for path in (mg.APPROVED_PATH, mg.DRAFT_PATH):
        try:
            stat = path.stat()
            out.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            out.append((str(path), 0, 0))
    return tuple(out)


def _card_text(record: dict) -> str:
    """The prose a fuzzy query is matched against.

    Every child label goes in, which is the whole reason a query like "the
    model with a vol-of-vol parameter" can land: the parameter names ARE the
    card. Turtle never goes in - a URI is not something anyone types.
    """
    parts = [record.get("label") or "", record.get("definition") or ""]
    for field in ms.LIST_FIELDS:
        items = record.get(field) or []
        if not items:
            continue
        # The field's own name goes in too. People ask "which model has a
        # vol-of-vol PARAMETER" and "what are its LIMITATIONS", so the word
        # naming the field has to be somewhere in the text being matched.
        parts.append(field.replace("_", " "))
        for item in items:
            parts.append(item.get("label") or "")
            parts.append(item.get("local_name") or "")
            parts.append(item.get("symbol") or "")
            if item.get("definition"):
                parts.append(item["definition"])
    for source in record.get("sources") or []:
        parts.append(source.get("title") or "")
    return " ".join(part for part in parts if part)


def _split_camel(name: str) -> str:
    """Split camelCase WITHOUT shredding acronyms.

    "SABRModel" must become "SABR Model", not "S A B R Model" - splitting
    before every capital erased SABR, CGMY and BGM entirely once single letters
    were dropped.
    """
    return re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)


def _identity_tokens(text: str) -> frozenset:
    # Common finance spelling variants must identify the same model. In
    # particular, users type both "cash flow" and "cashflow" while model
    # documentation overwhelmingly uses the former.
    normalized = re.sub(r"\bcashflow\b", "cash flow", _split_camel(str(text)),
                        flags=re.IGNORECASE)
    return frozenset(
        token for token in re.findall(r"[a-z]+", normalized.lower())
        if len(token) > 1
    ) - GENERIC_TOKENS


def _singular(token: str) -> str:
    """Fold a trailing plural s, leaving short words and -ss endings alone.

    Deliberately crude. The card says "calibration parameters" and the question
    says "parameter"; without this they are different tokens and a query that
    names the field exactly scores zero against it. A real stemmer would buy
    nothing here and would start folding words that are not plurals.
    """
    if len(token) > 4 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def card_tokens(text: str) -> frozenset:
    """Content tokens of a card, with local names split back into words.

    The split is the whole point. Child local names are PascalCase, so without
    it "InterestRateSwap" is one token `interestrateswap` and the query "swap"
    matches nothing - the card contains the word only as a syllable.
    """
    return frozenset(_singular(token) for token in ms.tokens(_split_camel(str(text))))


def snapshot(*, refresh: bool = False) -> dict:
    """Load both partitions and build one card per model. Cached on file mtime."""
    global _SNAPSHOT
    stamp = _fingerprint()
    if not refresh and _SNAPSHOT is not None and _SNAPSHOT[0] == stamp:
        return _SNAPSHOT[1]

    graphs = {"approved": mg.load_approved(), "draft": mg.load_draft()}
    cards: dict[str, Card] = {}
    records: dict[str, dict] = {}
    for partition, graph in graphs.items():
        for uri in mg.all_models(graph):
            record = mg.read_record(graph, uri)
            record["partition"] = partition
            key = str(uri)
            records[key] = record
            cards[key] = Card(
                uri=key,
                local_name=record["local_name"],
                label=record["label"],
                partition=partition,
                review_status=record.get("review_status"),
                text=_card_text(record),
                identity_tokens=_identity_tokens(record["local_name"]),
            )
    data = {"graphs": graphs, "cards": cards, "records": records}
    _SNAPSHOT = (stamp, data)
    return data


def reset_cache() -> None:
    """Make a long-running process observe a graph write on its next call."""
    global _SNAPSHOT
    _SNAPSHOT = None


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Resolution:
    uri: Optional[str] = None
    label: Optional[str] = None
    partition: Optional[str] = None
    review_status: Optional[str] = None
    method: str = "none"
    score: float = 0.0
    candidates: tuple = ()

    @property
    def found(self) -> bool:
        return self.uri is not None

    def as_dict(self) -> dict:
        return {
            "found": self.found, "uri": self.uri, "label": self.label,
            "partition": self.partition, "review_status": self.review_status,
            "method": self.method, "score": round(self.score, 3),
            "candidates": list(self.candidates),
        }


def _expand(query: str) -> str:
    """Add acronym and alias expansions as EXTRA tokens, never replacements."""
    lowered = " ".join(query.lower().split())
    extra = [MODEL_ALIASES[lowered]] if lowered in MODEL_ALIASES else []
    for token in re.findall(r"[a-z]+", lowered):
        if token in ACRONYMS:
            extra.append(ACRONYMS[token])
    for phrase, expansion in MODEL_ALIASES.items():
        if phrase in lowered and expansion not in extra:
            extra.append(expansion)
    return " ".join([query, *extra])


def identity_matches(query_tokens: frozenset, card: Card) -> bool:
    """Does the query COVER this record's identity?

    Each identifier is judged on its own. Merging a local name and a label into
    one bag makes the coverage test unreachable for anything whose two
    spellings differ, which is most of the graph.
    """
    if not query_tokens:
        return False
    for identifier in (card.local_name, card.label):
        record_tokens = _identity_tokens(identifier)
        if not record_tokens:
            continue
        if record_tokens <= query_tokens:
            return True
        # A shortened identity must still reach the whole record: "Black-Scholes"
        # names Black-Scholes-Merton; "Merton" on its own does not. Only a LOCAL
        # NAME earns this relaxation - a label is prose and carries incidental
        # words, so two of its tokens prove nothing. The bar rises with the
        # name's length: two shared out of three is an abbreviation, two out of
        # ten is a coincidence.
        shared = record_tokens & query_tokens
        needed = 2 if len(record_tokens) <= 3 else 3
        if (identifier == card.local_name and " " not in identifier.strip()
                and len(record_tokens) >= 3 and len(shared) >= needed):
            return True
        for parenthetical in re.findall(r"\(([^)]+)\)", identifier):
            inner = _identity_tokens(parenthetical)
            if inner and inner <= query_tokens:
                return True
    return False


def _visible(card: Card, visibility: str) -> bool:
    if visibility == "any":
        return True
    return card.partition == "approved" and card.review_status == "Approved"


def _embed_rank(query: str, cards: Sequence[Card]) -> Optional[list[tuple[str, float]]]:
    """Cosine re-rank with the local MiniLM model, or None if unavailable.

    Absence is a supported state. Nothing is downloaded implicitly and the
    lexical tier above already answered in every case measured so far; this
    only sharpens a fuzzy tie.
    """
    model_dir = Path(os.environ.get("MODDOC_EMBED_MODEL_DIR",
                                    mg.ROOT / "models" / "all-MiniLM-L6-v2"))
    if not (model_dir / "model.onnx").exists():
        return None
    try:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except ImportError:
        return None
    try:
        tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        tokenizer.enable_truncation(max_length=256)
        tokenizer.enable_padding()
        session = ort.InferenceSession(str(model_dir / "model.onnx"),
                                       providers=["CPUExecutionProvider"])
        texts = [query] + [card.text for card in cards]
        encoded = tokenizer.encode_batch(texts)
        ids = np.array([one.ids for one in encoded], dtype=np.int64)
        mask = np.array([one.attention_mask for one in encoded], dtype=np.int64)
        out = session.run(None, {"input_ids": ids, "attention_mask": mask,
                                 "token_type_ids": np.zeros_like(ids)})[0]
        weights = mask[..., None].astype(np.float32)
        pooled = (out * weights).sum(1) / np.clip(weights.sum(1), 1e-9, None)
        pooled = pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
        sims = pooled[1:] @ pooled[0]
        return sorted(
            ((card.uri, float(score)) for card, score in zip(cards, sims)),
            key=lambda pair: -pair[1],
        )
    except Exception:  # noqa: BLE001 - a missing optional model must never fail a lookup
        return None


def resolve(query: str, *, visibility: str = "approved_only",
            use_embeddings: bool = True, require_identity: bool = False) -> Resolution:
    """Find the node `query` names, or report that nothing matched.

    ``require_identity`` stops after tier 3. A card match answers "which model
    is this question about?"; it does not answer "is THIS model in the graph?",
    and conflating the two is not hypothetical. Asked to research the "vanilla
    interest rate swap valuation model", the card tier matched Black-Scholes -
    they share the words interest, rate and valuation - and the run returned
    Black-Scholes from the graph instead of researching the swap at all.
    Any caller deciding whether a NAMED model already exists must pass this.
    """
    if visibility not in ("approved_only", "any"):
        raise ValueError(f"visibility must be 'approved_only' or 'any', not {visibility!r}")
    text = ("" if query is None else str(query)).strip()
    if not text:
        return Resolution()

    data = snapshot()
    cards = [card for card in data["cards"].values() if _visible(card, visibility)]
    if not cards:
        return Resolution()

    def hit(card: Card, method: str, score: float) -> Resolution:
        return Resolution(card.uri, card.label, card.partition, card.review_status,
                          method, score)

    # 1. Exact. A caller holding an identifier already knows what it wants, and
    #    token overlap can only lose that certainty.
    for card in cards:
        if text in (card.uri, card.local_name) or text.casefold() == card.label.casefold():
            return hit(card, "exact", 1.0)

    # 2. Alias, then 3. identity coverage - both over the expanded query.
    expanded = _expand(text)
    query_tokens = _identity_tokens(expanded)
    if expanded != text:
        for card in cards:
            if identity_matches(query_tokens, card):
                return hit(card, "alias", 0.95)

    plain_tokens = _identity_tokens(text)
    matched = [card for card in cards if identity_matches(plain_tokens, card)]
    if len(matched) == 1:
        return hit(matched[0], "identity", 0.9)
    if len(matched) > 1:
        # Prefer the record the query covers most completely; a genuine tie is
        # reported rather than broken, because picking one would be a guess.
        scored = sorted(
            matched,
            key=lambda card: -len(_identity_tokens(card.local_name) & plain_tokens),
        )
        best = len(_identity_tokens(scored[0].local_name) & plain_tokens)
        tied = [c for c in scored
                if len(_identity_tokens(c.local_name) & plain_tokens) == best]
        if len(tied) == 1:
            return hit(scored[0], "identity", 0.85)
        return Resolution(method="ambiguous", candidates=tuple(
            {"uri": c.uri, "label": c.label, "partition": c.partition} for c in tied
        ))

    if require_identity:
        # The caller asked whether a NAMED model exists. It does not.
        return Resolution(method="none")

    # 4. Card text. Lexical first so the result is stable and explainable;
    #    embeddings only re-rank what lexical already surfaced.
    # Score by how much of the QUERY the card accounts for, not by Jaccard.
    # Jaccard punishes a short query against a long card: "swap" against a card
    # with sixty tokens scores 1/60 and falls under any sane floor, so every
    # short descriptive query resolved to nothing. Coverage asks the question
    # that was actually meant - is what I asked about in here?
    wanted = card_tokens(expanded)
    if not wanted:
        return Resolution()
    lexical = sorted(
        ((card, len(wanted & card_tokens(card.text)) / len(wanted),
          ms.jaccard(wanted, card_tokens(card.text))) for card in cards),
        key=lambda row: (-row[1], -row[2]),
    )
    shortlist = [card for card, coverage, _ in lexical if coverage >= CARD_MATCH_FLOOR]
    if not shortlist:
        return Resolution(method="none", candidates=tuple(
            {"uri": c.uri, "label": c.label, "score": round(s, 3)}
            for c, s, _ in lexical[:3] if s > 0
        ))
    # A lexical tie among several cards is exactly what the embedding model is
    # here for: the query is descriptive rather than nominal, and the words it
    # uses are not the words the card uses.
    top = lexical[0][1]
    tied = [card for card, coverage, _ in lexical if coverage >= top - 1e-9]
    if use_embeddings and len(tied) > 1:
        ranked = _embed_rank(text, shortlist)
        if ranked:
            by_uri = {card.uri: card for card in shortlist}
            return hit(by_uri[ranked[0][0]], "card+embedding", ranked[0][1])
    best_card, best_score, _ = lexical[0]
    return hit(best_card, "card", best_score)


# ---------------------------------------------------------------------------
# The payoff: one node, everything.
# ---------------------------------------------------------------------------

def get_model(query: str, *, visibility: str = "approved_only",
              require_identity: bool = False) -> Optional[dict]:
    """The complete record for the model `query` names, or None.

    This is the whole retrieval contract. One call, one node, every field plus
    its sources, its declared gaps and how each field was established.
    """
    resolution = resolve(query, visibility=visibility,
                         require_identity=require_identity)
    if not resolution.found:
        return None
    data = snapshot()
    record = dict(data["records"][resolution.uri])
    record["resolution"] = resolution.as_dict()
    # Never let a draft be mistaken for a reviewed record, whatever was asked.
    record["authoritative"] = (
        record.get("partition") == "approved"
        and record.get("review_status") == "Approved"
    )
    return record


def neighbors(query: str, *, visibility: str = "any") -> Optional[dict]:
    """What this model shares with the rest of the graph, one hop out.

    The shared instrument and concept nodes exist for exactly this: "which
    other models price swaptions" and "which other models calibrate a
    mean-reversion speed" are single hops, not scans.
    """
    resolution = resolve(query, visibility=visibility)
    if not resolution.found:
        return None
    data = snapshot()
    combined = mg.load_all()
    uri = mg.URIRef(resolution.uri)

    def _reach(node, predicate) -> list[dict]:
        out = []
        for subject in combined.subjects(predicate, node):
            owner = subject
            if (subject, mg.RDF.type, QF.QuantitativeModel) not in combined:
                # A child node - walk up to the model that owns it.
                owner = next(
                    (model for field in ms.LIST_FIELDS
                     for model in combined.subjects(ms.FIELD_PREDICATES[field], subject)),
                    None,
                )
            if owner is None or str(owner) == resolution.uri:
                continue
            record = data["records"].get(str(owner))
            if record:
                out.append({"uri": str(owner), "label": record["label"],
                            "partition": record["partition"]})
        return sorted({one["uri"]: one for one in out}.values(),
                      key=lambda one: one["label"])

    shared = []
    for instrument in combined.objects(uri, QF.pricesInstrument):
        shared.append({
            "kind": "Instrument", "uri": str(instrument),
            "label": mg._label_of(combined, instrument),
            "also_used_by": _reach(instrument, QF.pricesInstrument),
        })
    seen_concepts = set()
    for field in ms.CONCEPT_LINKED_FIELDS:
        for child in combined.objects(uri, ms.FIELD_PREDICATES[field]):
            for concept in combined.objects(child, QF.concept):
                if str(concept) in seen_concepts:
                    continue
                seen_concepts.add(str(concept))
                shared.append({
                    "kind": "Concept", "uri": str(concept), "field": field,
                    "label": mg._label_of(combined, concept),
                    "also_used_by": _reach(concept, QF.concept),
                })
    return {
        "uri": resolution.uri, "label": resolution.label,
        "shared_nodes": sorted(shared, key=lambda one: (one["kind"], one["label"])),
    }


def find_models(query: str = "", *, visibility: str = "approved_only") -> list[dict]:
    """Every model whose card matches, ranked. For browsing, not for answering.

    Defaults to approved-only like every other entry point here. It is the one
    function whose natural use (the workbench listing) wants drafts, and that
    is exactly why it must not be the one function that hands them out without
    being asked - a choke point with one lax door is not a choke point.
    """
    data = snapshot()
    cards = [card for card in data["cards"].values() if _visible(card, visibility)]
    if not query.strip():
        return sorted(
            ({"uri": c.uri, "label": c.label, "partition": c.partition,
              "review_status": c.review_status, "score": 1.0} for c in cards),
            key=lambda one: one["label"],
        )
    wanted = card_tokens(_expand(query))
    scored = [
        {"uri": c.uri, "label": c.label, "partition": c.partition,
         "review_status": c.review_status,
         "score": round(ms.jaccard(wanted, card_tokens(c.text)), 3)}
        for c in cards
    ]
    return sorted([one for one in scored if one["score"] > 0],
                  key=lambda one: -one["score"])


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def format_model(record: dict) -> str:
    """One labelled, prompt-ready block. Authority is stated, never implied."""
    authority = (
        "APPROVED - reviewed by " + (record.get("approved_by") or "a developer")
        if record.get("authoritative")
        else f"UNAPPROVED DRAFT ({record.get('review_status') or 'Draft'}) "
             "- not reviewed, do not quote as established"
    )
    lines = [
        f"{record.get('label') or '(unlabelled record)'}  [{authority}]",
        f"  (local vocabulary, project-specific - not a published standard)",
        "",
        f"Definition: {record.get('definition') or 'not determined'}",
    ]
    provenance = record.get("field_provenance") or {}
    for field in ms.LIST_FIELDS:
        items = record.get(field) or []
        heading = field.replace("_", " ").title()
        if not items:
            state = ("not applicable to this kind of model"
                     if field in (record.get("not_applicable") or ())
                     else "not determined" if field in (record.get("not_determined") or ())
                     else "absent - undeclared, which is a defect in this record")
            stated = (provenance.get(field) or {}).get("reason")
            lines.append(f"\n{heading}: {state}" + (f" - {stated}" if stated else ""))
            continue
        meta = provenance.get(field) or {}
        note = ""
        if meta.get("agreement") and meta.get("rounds_run"):
            note = f"  [{meta['agreement']} of {meta['rounds_run']} agreed"
            if meta.get("verdict"):
                note += f", cross-examined: {meta['verdict']}"
            # A value admitted below full consensus says so on the card. The
            # card is what a reader is handed instead of the record, so a
            # weaker basis that is only legible in the graph is not legible.
            if (meta.get("confidence") or "high") != "high":
                note += (f", {meta['confidence']} confidence"
                         f" ({meta.get('consensus_tier') or 'salvaged'})")
            note += "]"
        elif meta.get("method") == "human":
            note = f"  [entered by {meta.get('entered_by') or 'a reviewer'}]"
        lines.append(f"\n{heading}:{note}")
        for item in items:
            body = f"  - {item['label']}"
            if item.get("symbol"):
                body += f" ({item['symbol']})"
            if item.get("definition"):
                body += f": {item['definition']}"
            lines.append(body)
            if item.get("latex"):
                lines.append(f"      LaTeX: {item['latex']}")

    sources = record.get("sources") or []
    lines.append(f"\nSources ({len(sources)}):")
    for source in sources:
        year = f" ({source['year']})" if source.get("year") else ""
        lines.append(f"  - {source.get('title')}{year}"
                     f" [{source.get('source_type')}] {source.get('url') or ''}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    harden_stdio()
    import argparse

    parser = argparse.ArgumentParser(description="Look a model up in the graph.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("get", "print the complete record"),
                            ("resolve", "show which node a name resolves to"),
                            ("neighbors", "show what this model shares")):
        one = sub.add_parser(name, help=help_text)
        one.add_argument("query")
        one.add_argument("--approved-only", action="store_true",
                         help="refuse to answer from unapproved drafts")
        one.add_argument("--json", action="store_true")
    listing = sub.add_parser("list", help="list models")
    listing.add_argument("query", nargs="?", default="")
    listing.add_argument("--all", action="store_true", help="include drafts")
    listing.add_argument("--approved-only", action="store_true")
    listing.add_argument("--json", action="store_true")
    args = parser.parse_args()

    visibility = "approved_only" if getattr(args, "approved_only", False) else "any"

    if args.command == "list":
        rows = find_models(
            args.query,
            visibility="any" if (args.all or not args.approved_only) else "approved_only")
        print(json.dumps(rows, indent=2) if args.json else "\n".join(
            f"{row['score']:>6}  {row['label']}  [{row['partition']}/"
            f"{row['review_status']}]" for row in rows) or "(nothing)")
        return

    if args.command == "resolve":
        result = resolve(args.query, visibility=visibility).as_dict()
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if result["found"] else 1)

    if args.command == "neighbors":
        result = neighbors(args.query, visibility=visibility)
        if result is None:
            print(f"no model matched {args.query!r}")
            raise SystemExit(1)
        if args.json:
            print(json.dumps(result, indent=2))
            return
        print(f"{result['label']}")
        for node in result["shared_nodes"]:
            others = ", ".join(one["label"] for one in node["also_used_by"]) or "(only this model)"
            print(f"  {node['kind']:<10} {node['label']:<34} -> {others}")
        return

    record = get_model(args.query, visibility=visibility)
    if record is None:
        print(f"no model matched {args.query!r}"
              + ("" if visibility == "any" else " among APPROVED records"))
        raise SystemExit(1)
    print(json.dumps(record, indent=2, default=str) if args.json
          else format_model(record))


if __name__ == "__main__":
    main()
