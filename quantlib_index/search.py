# quantlib_index/search.py
#
# Retrieval over index.json. Deliberately lexical and dependency-free -
# no embeddings, no vector store, no network.
#
# That is a considered choice rather than a shortcut. This index is
# searched by identifier, and identifiers are exactly where dense
# retrieval is weakest: FdHullWhiteSwaptionEngine, FdG2SwaptionEngine
# and TreeSwaptionEngine sit almost on top of each other in embedding
# space while being three different modelling decisions, and an
# embedding of "BachelierSwaptionEngine" carries no signal at all about
# negative rates. What actually discriminates here is the morphology of
# the name, which splits cleanly into meaningful parts:
#
#     FdHullWhiteSwaptionEngine -> fd | hull | white | swaption | engine
#
# So the tokeniser splits CamelCase, the scorer weights the name far
# above the prose, and vocabulary.SYNONYMS bridges the agent's language
# ("finite difference", "negative rates") to QuantLib's. The result is
# deterministic, instant, offline, and reproducible - which the audit
# trail of a model document needs anyway.

import json
import math
import re
from collections import defaultdict
from pathlib import Path

from .vocabulary import (
    ACRONYMS,
    SYNONYMS,
    method_family,
    notes_for,
    requested_method,
)

INDEX_PATH = Path(__file__).parent / "index.json"

# Field name -> how much a match in it counts. The name dominates
# because a query almost always describes the symbol, not its prose.
FIELD_WEIGHTS = {
    "name": 6.0,
    "category": 2.5,
    "related": 4.0,     # instruments an engine prices, engines an instrument accepts
    "bases": 2.0,
    "methods": 1.0,
    "types": 1.0,       # types appearing in constructor signatures
    "doc": 1.0,
}

_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|\d+")

_index = None
_postings = None
_name_postings = None
_exact_postings = None
_lengths = None


def tokenise(text: str) -> list:
    """Lowercased word pieces, splitting identifiers on CamelCase.

    'FdHullWhiteSwaptionEngine' -> ['fd','hull','white','swaption','engine']
    'Actual365Fixed'            -> ['actual','365','fixed']
    """

    return [t.lower() for t in _CAMEL.findall(text or "")]


def expand(tokens: list) -> list:
    """QuantLib vocabulary for the domain terms an agent tends to use.

    Returns only the *added* tokens. They are scored well below the words
    the caller actually typed: an expansion is a hint that something might
    be relevant, and letting it outrank a literal match means a query for
    'calibrate heston' returns CalibrationHelper above HestonModel.
    """

    added = []

    for token in tokens:
        added.extend(SYNONYMS.get(token, []))
        added.extend(ACRONYMS.get(token, []))

    # Two-word phrases ("monte carlo", "finite difference", "short rate")
    # only carry meaning joined up.
    for first, second in zip(tokens, tokens[1:]):
        added.extend(SYNONYMS.get(first + second, []))

    return [t for t in added if t not in set(tokens)]


def load(path=INDEX_PATH) -> dict:
    """Read index.json once and keep it."""

    global _index

    if _index is None:
        if not Path(path).exists():
            raise FileNotFoundError(
                f"{path} not found - run: python -m quantlib_index.build_index"
            )

        _index = json.loads(Path(path).read_text(encoding="utf-8"))

    return _index


def _fields(name: str, symbol: dict) -> dict:
    """The searchable text of one symbol, split by field."""

    types = []

    for overload in symbol.get("constructors", []):
        types.extend(arg["type"] for arg in overload.get("args", []))

    return {
        "name": name,
        "category": symbol.get("category", ""),
        "related": " ".join(symbol.get("prices", []) + symbol.get("engines", [])),
        "bases": " ".join(symbol.get("bases", [])),
        "methods": " ".join(symbol.get("methods", {})),
        "types": " ".join(types),
        "doc": symbol.get("doc", ""),
    }


def _build_postings():
    """token -> {symbol name: accumulated field weight}."""

    global _postings, _name_postings, _exact_postings, _lengths

    if _postings is not None:
        return

    index = load()
    _postings = defaultdict(dict)
    _exact_postings = {}

    # Tokens appearing in the symbol's own name, kept apart so a caller
    # can insist a match is about the symbol rather than merely near it.
    _name_postings = defaultdict(set)
    _lengths = {}

    for name, symbol in index["symbols"].items():
        weights = defaultdict(float)

        for field, text in _fields(name, symbol).items():
            weight = FIELD_WEIGHTS[field]

            # Repeated tokens within a field are damped: a class that
            # mentions "swaption" in nine method names is not nine times
            # more about swaptions than one that mentions it once.
            for token in set(tokenise(text)):
                weights[token] += weight

                # Acronyms in the name are opaque after a CamelCase split,
                # so index what they stand for too.
                if field == "name":
                    _name_postings[token].add(name)

                    for meaning in ACRONYMS.get(token, []):
                        weights[meaning] += weight * 0.8
                        _name_postings[meaning].add(name)

        # The unsplit lowercase name is held in its own posting list, not
        # folded into the general one, and is consulted only for words the
        # caller literally typed. It carries a large bonus so that typing
        # an identifier finds that identifier - but an expanded token is a
        # guess, and a guess that happens to spell a class name must not
        # inherit the authority of the user having named it. Otherwise the
        # synonym "vanilla -> vanillaoption" quietly outranks VanillaSwap
        # for the query "vanilla interest rate swap".
        _exact_postings[name.lower()] = name
        _name_postings[name.lower()].add(name)

        for token, weight in weights.items():
            _postings[token][name] = weight

        _lengths[name] = len(symbol.get("doc", "")) + len(name)


def search(query: str, limit: int = 8, category: str = None,
           instrument: str = None, kind: str = None,
           require_name_match: bool = False) -> list:
    """Rank symbols against a free-text query.

    category           - one category ("PricingEngine", "Instrument", ...)
    instrument         - only engines that price this instrument
    kind               - "class" or "function"
    require_name_match - drop symbols that match only in their prose or
                         their neighbours. Without it a query with no
                         model in it still returns the three
                         highest-scoring models, because something always
                         ranks first; with it, "asian option monte carlo"
                         correctly returns no short-rate model at all.
    """

    _build_postings()
    index = load()
    symbols = index["symbols"]

    tokens = tokenise(query)

    if not tokens:
        return []

    # Literal query terms at full weight, inferred vocabulary at a third.
    weighted_tokens = [(t, 1.0) for t in tokens] + [(t, 0.35) for t in expand(tokens)]

    total = len(symbols)
    scores = defaultdict(float)

    for token, factor in weighted_tokens:
        # Literal identifier typed by the caller. Restricted to compound
        # names, or to a one-word query: 'Bond' and 'Swap' are class names
        # but also ordinary words, and the word 'bond' inside a sentence
        # is not someone typing an identifier - awarding the bonus there
        # makes the abstract Bond beat FixedRateBond for "fixed rate bond".
        if factor == 1.0 and token in _exact_postings:
            exact = _exact_postings[token]

            if len(tokens) == 1 or len(tokenise(exact)) > 1:
                scores[exact] += 12.0 * math.log(1 + total)

        posting = _postings.get(token)

        if not posting:
            continue

        # Rare tokens discriminate; 'engine' appears in 183 names and
        # should barely move the ranking.
        idf = math.log(1 + total / (1 + len(posting)))

        for name, weight in posting.items():
            scores[name] += idf * weight * factor

    allowed = None

    if instrument:
        allowed = set(index["instrument_engines"].get(instrument, []))

    named = None

    if require_name_match:
        named = set()

        for token, _ in weighted_tokens:
            named |= _name_postings.get(token, set())

    results = []

    for name, score in scores.items():
        symbol = symbols[name]

        if category and symbol["category"] != category:
            continue

        if kind and symbol["kind"] != kind:
            continue

        if allowed is not None and name not in allowed:
            continue

        if named is not None and name not in named:
            continue

        # Mild preference for the shorter of two equally matching names:
        # 'HullWhite' over 'HullWhiteProcess' when the query said neither.
        score = score / (1 + 0.002 * _lengths[name])

        # A class the bindings expose no constructor for is an abstract
        # base - Option, ShortRateModel, CalibrationHelper. It is the
        # right answer to "what is this", never to "what do I build", so
        # it is demoted rather than dropped.
        if not symbol.get("constructors"):
            score *= 0.55

        results.append((score, name))

    results.sort(key=lambda pair: (-pair[0], pair[1]))

    return [
        dict(symbols[name], name=name, score=round(score, 2))
        for score, name in results[:limit]
    ]


def rank_by_method(engines: list, query: str) -> list:
    """Re-rank engines by numerical method, not just by wording.

    Two rules, both of them how a quant actually chooses:

      - if the query names a method ("finite difference", "monte carlo"),
        that family comes first and the others are pushed down;
      - if it names none, the closed-form engine wins, because an exact
        price is preferred to a discretised one wherever one exists.

    Applied as a multiplier on the lexical score rather than as a hard
    sort, so a strong wording match can still outrank a weak preference.
    """

    requested = requested_method(expand(tokenise(query)) + tokenise(query))

    # MCPRFooEngine and MCLDFooEngine are one engine with two random
    # number generators, and MCFooEngine is the dispatcher that picks
    # between them on a traits string. Offering all three spends three of
    # five candidate slots on a single modelling choice, so the
    # dispatcher stands for the family whenever it is present.
    names = {e["name"] for e in engines}
    engines = [
        e for e in engines
        if not (e["name"][:4] in ("MCPR", "MCLD") and "MC" + e["name"][4:] in names)
    ]

    ranked = []

    for engine in engines:
        family = method_family(engine["name"])

        if requested:
            factor = 1.8 if family == requested else 0.75
        else:
            factor = 1.5 if family == "analytic" else 1.0

        ranked.append(dict(engine, score=round(engine["score"] * factor, 2)))

    ranked.sort(key=lambda e: (-e["score"], e["name"]))

    return ranked


def lookup(name: str) -> dict | None:
    """One symbol by exact name, case-insensitively."""

    symbols = load()["symbols"]

    if name in symbols:
        return dict(symbols[name], name=name)

    for key in symbols:
        if key.lower() == name.lower():
            return dict(symbols[key], name=key)

    return None


def engines_for(instrument: str) -> list:
    """Every engine that prices an instrument, most specific first."""

    index = load()
    engines = index["instrument_engines"].get(instrument, [])

    # Engines declared directly against this instrument rank above ones
    # inherited from a base class.
    def specificity(engine):
        entry = index["engine_map"].get(engine, {})
        return (entry.get("instrument") != instrument, engine)

    return sorted(engines, key=specificity)


def instruments() -> list:
    """Instrument classes that have at least one engine."""

    return sorted(load()["instrument_engines"])


# ---------------------------------------------------------------------------
# Rendering for a prompt
# ---------------------------------------------------------------------------

def signature(name: str, overload: dict) -> str:
    args = ", ".join(
        f"{arg['name'] or arg['type']}: {arg['type']}"
        + (f" = {arg['default']}" if arg["default"] else "")
        for arg in overload.get("args", [])
    )

    return f"{name}({args})"


def describe(symbol: dict, examples: bool = True, max_methods: int = 12,
             seen_notes: set = None) -> str:
    """One symbol as compact text for an LLM prompt.

    seen_notes - a set carried across a multi-symbol render so a caution
    that applies to nine candidate engines is stated once rather than
    nine times. Pass the same set to every call in one block.
    """

    name = symbol["name"]
    lines = [f"## {name}  [{symbol['category']}]"]

    if symbol.get("bases"):
        lines.append(f"inherits: {' <- '.join(symbol['bases'][:4])}")

    if symbol.get("prices"):
        lines.append(f"prices: {', '.join(symbol['prices'])}")

    if symbol.get("engines"):
        shown = symbol["engines"][:14]
        suffix = f" (+{len(symbol['engines']) - len(shown)} more)" if len(symbol["engines"]) > len(shown) else ""
        lines.append(f"engines: {', '.join(shown)}{suffix}")

    if symbol.get("constructors"):
        lines.append("construct:")
        for overload in symbol["constructors"][:4]:
            lines.append(f"  ql.{signature(name, overload)}")

    methods = symbol.get("methods", {})

    if methods:
        shown = list(methods)[:max_methods]
        suffix = f", +{len(methods) - len(shown)} more" if len(methods) > len(shown) else ""
        lines.append(f"methods: {', '.join(shown)}{suffix}")

    for note in notes_for(name, symbol["category"]):
        if seen_notes is not None:
            if note in seen_notes:
                continue

            seen_notes.add(note)

        lines.append(f"NOTE: {note}")

    if examples and symbol.get("examples"):
        example = symbol["examples"][0]
        lines.append(f"verified usage ({example['source']}):")
        lines.append("```python")
        lines.append(example["code"])
        lines.append("```")

    return "\n".join(lines)


def format_results(results: list, examples: bool = True) -> str:
    """A ranked result set as one prompt-ready block."""

    if not results:
        return "No matching QuantLib symbols."

    seen = set()

    return "\n\n".join(describe(r, examples=examples, seen_notes=seen) for r in results)


def answer(query: str, limit: int = 5) -> dict:
    """The agent-facing entry point: a whole pricing decision, not a word match.

    A flat ranking is the wrong shape for the question being asked. An
    agent that says "price a Bermudan swaption with a one-factor short
    rate model" needs three different things - the instrument to build,
    the model to calibrate, and the engine that joins them - and a single
    list buries the engines under the instruments that match the same
    words. So each axis is retrieved separately, and the engines are
    constrained to the instrument that won: whatever the wording, an
    engine that cannot attach to that instrument is not an answer.
    """

    instrument = (search(query, limit=1, category="Instrument") or [None])[0]

    # A model is only offered if the query actually points at one; an
    # equity Asian option should come back with no short-rate model
    # rather than whichever one happened to rank highest.
    models = search(query, limit=3, category="Model", require_name_match=True)

    # Over-fetch, then re-rank by numerical method, then cut to `limit`.
    # Ranking on words alone puts MCPREuropeanHestonEngine above
    # AnalyticHestonEngine for "heston european option", purely because
    # its name happens to contain "European" - which inverts the order a
    # quant would use.
    pool = limit * 4

    if instrument:
        engines = search(query, limit=pool, category="PricingEngine",
                         instrument=instrument["name"])
    else:
        engines = []

    # No instrument identified, or none of its engines matched the wording:
    # fall back to an unconstrained engine search rather than nothing.
    if not engines:
        engines = search(query, limit=pool, category="PricingEngine")

    engines = rank_by_method(engines, query)[:limit]

    return {
        "query": query,
        "instrument": instrument,
        "engines": engines,
        "models": models,
        "other": [
            r for r in search(query, limit=limit + 6, require_name_match=True)
            if r["category"] not in ("Instrument", "PricingEngine", "Model")
        ][:3],
    }


def format_answer(result: dict, examples: bool = True) -> str:
    """Render answer() as one prompt-ready block."""

    blocks = []
    seen = set()

    if result["instrument"]:
        blocks.append(
            "# INSTRUMENT\n"
            + describe(result["instrument"], examples=False, seen_notes=seen)
        )

    if result["engines"]:
        blocks.append(
            "# CANDIDATE ENGINES\n"
            + "\n\n".join(
                describe(e, examples=examples, seen_notes=seen)
                for e in result["engines"]
            )
        )

    if result["models"]:
        blocks.append(
            "# MODELS\n"
            + "\n\n".join(
                describe(m, examples=False, seen_notes=seen) for m in result["models"]
            )
        )

    if result["other"]:
        blocks.append(
            "# SUPPORTING\n"
            + "\n\n".join(
                describe(o, examples=False, seen_notes=seen) for o in result["other"]
            )
        )

    return "\n\n".join(blocks) if blocks else "No matching QuantLib symbols."
