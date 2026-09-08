"""
fibo_ontology.py - a trimmed, real TEACHING PROFILE excerpt of FIBO
(Financial Industry Business Ontology, https://github.com/edmcouncil/fibo,
MIT licensed, tag master_2026Q2, commit
f59157fe156e3d91b1c045222d0a7dc06b7d78a2), reasoned over with rdflib +
owlrl, backing the query_fibo_ontology tool wired into retrieval_agent.py
(Lesson 2).

THIS IS A TEACHING PROFILE, NOT A PRODUCTION CANONICAL GRAPH. It is a
small, intentionally trimmed excerpt for one lesson's two demonstrations -
it omits real FIBO superclass relationships, external OMG Commons
dependencies, several property restrictions, and large parts of the
original class definitions. Never treat this file as a substitute for, or
a logically complete module of, real FIBO. See fibo_ontology.ttl's header
for exact provenance.

fibo_ontology.ttl has three tiers, in order: real FIBO (real class/property
URIs, real rdfs:label/skos:definition text, real OWL axioms), a small local
extension in the qf: namespace (real triples, but ours - not shipped by
FIBO, and explicitly labeled as a local teaching policy, not a universal
fact), and worked examples in the ex: namespace (ours, purely to give the
reasoner something concrete to classify).

Two reasoning paths:

  1. Swap classification (classify_swap) is ENTIRELY FIBO. Given an
     example swap's legs, FIBO's own owl:equivalentClass definition of
     FixedFloatInterestRateSwap (Swap intersected with "has a leg that is
     fixed" and "has a leg that is floating") is what does the
     classifying, via real OWL-RL entailment - not a hand-written
     if/else. A separate real FIBO axiom (RatesSwap/InterestRateSwap's
     owl:qualifiedCardinality "2") does NOT fire, because OWL 2 RL only
     supports cardinalities of 0 or 1 - see fibo_ontology.ttl's header.

  2. Option exercise style (describe_exercise_style) mixes three sources,
     kept visibly separate in format_answer()'s output:
       - FIBO FACT: hasExerciseStyle -> American/EuropeanExerciseConvention.
         Can be ASSERTED (the two plain VanillaOption examples) or
         ENTAILED (ex:AcmeEquityCallOption, a fibo-der-drc-opt:EquityOption
         with no exercise style stated at all - FIBO's own owl:hasValue
         restriction forces American exercise, and the reasoner derives
         it). The function reads the post-closure graph either way and
         does not need to know or care which case it is.
       - ADDED, real triples but a local teaching policy, not a universal
         fact: qf:standardPricingModelFor, bridging an ExerciseConvention
         to a real fibo-fbc-fi-ip:PricingModel individual
         (Black-Scholes-Merton for European, binomial tree for American).
         European exercise is a NECESSARY prerequisite for Black-Scholes-
         Merton, not SUFFICIENT by itself (payoff type, volatility
         treatment, rate/dividend treatment, and lognormal dynamics all
         matter too) - see the qf: individuals' rdfs:comment in the
         Turtle for the full caveat.
       - FIBO does NOT model Black-Scholes as an executable technique
         anywhere. Its ONE mention of "Black-Scholes" anywhere in the
         entire ontology is a plain-English explanatoryNote (not a
         formula, not typed inputs) on
         MD/DerivativesTemporal/ETOptionsTemporal.rdf's
         OptionTheoreticalValue class: "The pricing model, such as the
         Black-Scholes model, takes into account current values such as
         implied volatility, the price of the underlying, the strike
         price, and time to expiration to determine what an option
         should be worth." Descriptive, not executable. Not excerpted
         here since nothing in this lesson's reasoning depends on it.

Asserted vs. entailed, made visible, not just reported. owlrl computes
entailments but exposes no proof/justification API - confirmed by
directly inspecting its module contents (nothing named
explain/proof/justification/trace anywhere in it; a recursive source-tree
grep for those terms returned zero matches). So build() keeps the parsed
source (asserted) and the post-closure delta (inferred) as two separately
queryable graphs, via straightforward graph set-subtraction over the ONE
source file - not two separate .ttl files, so there is exactly one source
of truth and no risk of a stale duplicate - empirically confirmed a clean
partition (zero overlap, exact union match). A small, manually-curated
_ENTAILMENT_REASONS lookup supplies the "why" for the two entailments this
lesson actually demonstrates - a hand-written explanation for known cases,
not a general reasoning-trace engine.
"""

import re
from pathlib import Path

from rdflib import Graph, Namespace, RDF
from rdflib.namespace import RDFS, SKOS
import owlrl

TTL_PATH = Path(__file__).parent / "fibo_ontology.ttl"

FIBO_FI = Namespace("https://spec.edmcouncil.org/fibo/ontology/FBC/FinancialInstruments/FinancialInstruments/")
FIBO_IP = Namespace("https://spec.edmcouncil.org/fibo/ontology/FBC/FinancialInstruments/InstrumentPricing/")
FIBO_SWP = Namespace("https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Swaps/")
FIBO_BSC = Namespace("https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/DerivativesBasics/")
FIBO_OPT = Namespace("https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Options/")
FIBO_IRS = Namespace("https://spec.edmcouncil.org/fibo/ontology/DER/RateDerivatives/IRSwaps/")
FIBO_EXCONV = Namespace("https://spec.edmcouncil.org/fibo/ontology/SEC/Debt/ExerciseConventions/")

# NOT FIBO - our own namespaces. Kept distinct on purpose so nothing here
# is ever mistaken for real ontology content.
QF = Namespace("http://learning.local/quantfinance#")
EX = Namespace("http://learning.local/example#")

_WORD = re.compile(r"[A-Za-z]+")

_asserted = None
_inferred = None
_combined = None

# ---------------------------------------------------------------------
# Manually-curated entailment explanations. owlrl exposes no proof or
# justification API (confirmed above), so this is a hand-written lookup
# for the two specific entailments this lesson demonstrates - not a
# general reasoning-trace engine. Keyed on (predicate, object): in this
# small ontology that pair uniquely identifies which axiom fired,
# regardless of subject.
# ---------------------------------------------------------------------

_ENTAILMENT_REASONS = {
    (FIBO_OPT.hasExerciseStyle, FIBO_EXCONV.AmericanExerciseConvention): (
        "fibo-der-drc-opt:EquityOption carries an anonymous owl:Restriction "
        "(owl:onProperty hasExerciseStyle; owl:hasValue AmericanExerciseConvention). "
        "OWL 2 RL rule cls-hv1 requires every instance of a class with a hasValue "
        "restriction to carry that exact property/value pair, whether it was "
        "written into the instance or not."
    ),
    (RDF.type, FIBO_IRS.FixedFloatInterestRateSwap): (
        "fibo-der-rtd-irswp:FixedFloatInterestRateSwap is owl:equivalentClass an "
        "intersection: InterestRateSwap AND (hasLeg some FixedInterestRateLeg) AND "
        "(hasLeg some FloatingInterestRateLeg). OWL 2 RL rules for intersection "
        "membership and someValuesFrom jointly entail this type for any individual "
        "satisfying all three conjuncts, whether stated or not."
    ),
}


def _explain(predicate, obj) -> str:
    return _ENTAILMENT_REASONS.get(
        (predicate, obj),
        "Derived by owlrl's OWL 2 RL/RDFS closure (no curated explanation on file for this pair).",
    )


def explain(predicate, obj) -> str:
    """Public wrapper over _explain, for callers outside this module.

    context_retriever folds these curated explanations into its context packets
    so the "why is this entailed" answer survives the move from this module's
    bespoke format_answer() output to a general retrieval packet. Reaching into
    a private helper across modules would be the alternative; this is two lines
    cheaper to justify.
    """
    return _explain(predicate, obj)


def _tokens(text) -> set:
    return {w.lower() for w in _WORD.findall(text or "")}


def _label(g, subject) -> str:
    if subject is None:
        return None
    for _, _, label in g.triples((subject, RDFS.label, None)):
        return str(label)
    return str(subject).rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def build():
    """Parse the teaching-profile excerpt once, and keep what was
    directly asserted separate from what owlrl's OWL-RL closure adds -
    via graph set-subtraction over the ONE source file, not two separate
    .ttl files. Confirmed empirically: a clean partition, zero overlap,
    exact union match against the combined graph. Returns
    (asserted, inferred, combined); not cached - call graph() /
    asserted_graph() / inferred_graph() for the cached singletons most
    callers want.
    """

    asserted = Graph()
    asserted.parse(TTL_PATH, format="turtle")

    combined = Graph()
    for t in asserted:
        combined.add(t)
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(combined)

    inferred = combined - asserted

    return asserted, inferred, combined


def graph() -> Graph:
    """The combined (asserted + entailed) graph most callers want."""

    global _asserted, _inferred, _combined
    if _combined is None:
        _asserted, _inferred, _combined = build()
    return _combined


def asserted_graph() -> Graph:
    """Only what fibo_ontology.ttl states directly."""

    global _asserted
    if _asserted is None:
        graph()
    return _asserted


def inferred_graph() -> Graph:
    """Only what owlrl's OWL-RL closure added - never present in the
    source file."""

    global _inferred
    if _inferred is None:
        graph()
    return _inferred


def _status(subject, predicate, obj) -> str:
    """"asserted", "entailed", or None for a specific triple."""

    if (subject, predicate, obj) in asserted_graph():
        return "asserted"
    if (subject, predicate, obj) in inferred_graph():
        return "entailed"
    return None


def _find_example(g, rdf_type, query_tokens: set):
    """Best label-token-overlap match among OUR OWN example individuals
    (never a FIBO class/individual) of the given entailed type."""

    best, best_score = None, 0
    for subject in g.subjects(RDF.type, rdf_type):
        if not str(subject).startswith(str(EX)):
            continue
        score = len(_tokens(_label(g, subject)) & query_tokens)
        if score > best_score:
            best, best_score = subject, score
    return best


# ---------------------------------------------------------------------
# Swap classification - entirely FIBO. classify_swap() only ever reports
# what OWL-RL actually entailed for the matched example swap.
# ---------------------------------------------------------------------

_SWAP_TYPES_OF_INTEREST = [
    ("fixed-float interest rate swap", FIBO_IRS.FixedFloatInterestRateSwap),
    ("interest rate swap", FIBO_IRS.InterestRateSwap),
    ("rates swap", FIBO_SWP.RatesSwap),
    ("swap", FIBO_SWP.Swap),
]


def classify_swap(query: str) -> dict:
    """Resolve free text to one of the example swaps and report every
    FIBO type OWL-RL entailed for it, most specific first, plus whether
    the headline FixedFloatInterestRateSwap type was asserted or entailed
    (it's always entailed for both examples here, since neither ever
    states it directly - see fibo_ontology.ttl).
    """

    g = graph()
    swap = _find_example(g, FIBO_SWP.Swap, _tokens(query))
    if swap is None:
        return {"query": query, "found": False}

    legs = []
    for leg in g.objects(swap, FIBO_SWP.hasLeg):
        if (leg, RDF.type, FIBO_IRS.FixedInterestRateLeg) in g:
            leg_type = "fixed interest rate leg"
        elif (leg, RDF.type, FIBO_IRS.FloatingInterestRateLeg) in g:
            leg_type = "floating interest rate leg"
        else:
            leg_type = "leg"
        legs.append({"label": _label(g, leg), "type": leg_type})

    matched_types = [name for name, cls in _SWAP_TYPES_OF_INTEREST if (swap, RDF.type, cls) in g]
    ff_status = _status(swap, RDF.type, FIBO_IRS.FixedFloatInterestRateSwap)

    return {
        "query": query,
        "found": True,
        "swap_label": _label(g, swap),
        "legs": legs,
        "most_specific_type": matched_types[0] if matched_types else None,
        "all_matched_types": matched_types,
        "fixed_float_status": ff_status,
        "fixed_float_reason": (
            _explain(RDF.type, FIBO_IRS.FixedFloatInterestRateSwap) if ff_status == "entailed" else None
        ),
    }


# ---------------------------------------------------------------------
# Option exercise style. Three sources, kept explicitly separate in
# format_answer()'s output: (1) FIBO FACT, asserted or entailed - read
# uniformly off the post-closure graph; (2) ADDED real triples, a local
# teaching policy, not a universal fact; (3) FIBO's one, non-executable
# Black-Scholes mention, which this reasoning does not depend on.
# ---------------------------------------------------------------------


def describe_exercise_style(query: str) -> dict:
    """Resolve free text - either a direct 'European'/'American' mention
    or an example option's label - to its real FIBO ExerciseConvention
    (asserted or entailed - see module docstring), plus the
    separately-maintained qf:standardPricingModelFor note for it.
    """

    g = graph()
    tokens = _tokens(query)

    convention = None
    if "european" in tokens:
        convention = FIBO_EXCONV.EuropeanExerciseConvention
    elif "american" in tokens:
        convention = FIBO_EXCONV.AmericanExerciseConvention

    option = _find_example(g, FIBO_FI.Option, tokens)
    if convention is None and option is not None:
        convention = next(g.objects(option, FIBO_OPT.hasExerciseStyle), None)

    if convention is None:
        return {"query": query, "found": False}

    definition = next(g.objects(convention, SKOS.definition), None)
    model = next(g.objects(convention, QF.standardPricingModelFor), None)

    status, reason, asserted_type = None, None, None
    if option is not None:
        status = _status(option, FIBO_OPT.hasExerciseStyle, convention)
        if status == "entailed":
            reason = _explain(FIBO_OPT.hasExerciseStyle, convention)
        asserted_type = next(
            (_label(g, t) for t in asserted_graph().objects(option, RDF.type)), None
        )

    return {
        "query": query,
        "found": True,
        "option_label": _label(g, option),
        "option_asserted_type": asserted_type,
        "convention_label": _label(g, convention),
        "convention_definition": str(definition) if definition else None,
        "exercise_style_status": status,
        "exercise_style_reason": reason,
        "pricing_model_label": _label(g, model) if model is not None else None,
        "pricing_model_rationale": (
            str(next(g.objects(model, RDFS.comment), None)) if model is not None else None
        ),
    }


def answer(query: str) -> dict:
    """Single agent-facing entry point - tries swap classification first,
    then exercise style, since an LLM tool call passes free text without
    knowing which demo area applies."""

    swap_result = classify_swap(query)
    if swap_result["found"]:
        return {"kind": "swap", **swap_result}

    option_result = describe_exercise_style(query)
    if option_result["found"]:
        return {"kind": "option", **option_result}

    return {"kind": "none", "query": query}


def format_answer(result: dict) -> str:
    """Render answer() as one prompt-ready block. For a headline entailed
    fact, an explicit Asserted: / Entailed: / Reason: breakdown makes the
    guardrail visible instead of only reporting the final result."""

    if result["kind"] == "none":
        return (
            f"No example in this ontology excerpt matches {result['query']!r}. "
            "This module covers two demo areas only: interest rate swap "
            "classification and option exercise style - see fibo_ontology.ttl."
        )

    if result["kind"] == "swap":
        legs = "; ".join(f"{leg['label']} ({leg['type']})" for leg in result["legs"])
        lines = [
            "FIBO CLASSIFICATION:",
            f"  Swap: {result['swap_label']}",
            f"  Legs: {legs}",
            f"  Most specific FIBO type: {result['most_specific_type']}",
            f"  All matched FIBO types: {', '.join(result['all_matched_types'])}",
        ]
        if result["fixed_float_status"] == "entailed":
            lines += [
                "",
                "Asserted:",
                f"  {result['swap_label']} rdf:type InterestRateSwap ; hasLeg (legs above, each typed Fixed/FloatingInterestRateLeg)",
                "Entailed:",
                f"  {result['swap_label']} rdf:type FixedFloatInterestRateSwap",
                "Reason:",
                f"  {result['fixed_float_reason']}",
            ]
        return "\n".join(lines)

    # kind == "option"
    lines = [
        "FIBO FACT:",
        f"  Option: {result['option_label'] or '(matched by exercise-style keyword, no example named)'}",
        f"  Exercise style: {result['convention_label']}",
        f"  FIBO definition: {result['convention_definition']}",
    ]
    if result["exercise_style_status"] == "entailed":
        lines += [
            "",
            "Asserted:",
            f"  {result['option_label']} rdf:type {result['option_asserted_type']}",
            "Entailed:",
            f"  {result['option_label']} hasExerciseStyle {result['convention_label']}",
            "Reason:",
            f"  {result['exercise_style_reason']}",
        ]
    elif result["exercise_style_status"] == "asserted":
        lines.append("  (exercise style is asserted directly in the ontology, not entailed)")

    lines += [
        "",
        "ADDED - a local teaching policy, NOT a FIBO fact (qf: namespace, "
        "http://learning.local/quantfinance#, not a spec.edmcouncil.org FIBO "
        "namespace):",
    ]
    if result["pricing_model_label"] is None:
        lines.append("  No standard pricing model on file for this exercise style.")
    else:
        lines.append(f"  Standard pricing model: {result['pricing_model_label']}")
        lines.append(f"  Why: {result['pricing_model_rationale']}")
    return "\n".join(lines)


if __name__ == "__main__":
    # Permanent, re-runnable proof of the empirical validation this
    # module's design was based on. Run: python fibo_ontology.py
    print("=== fibo_ontology.py self-check ===\n")

    r1 = classify_swap("fixed for floating interest rate swap example")
    ok1 = (
        r1["found"]
        and r1["most_specific_type"] == "fixed-float interest rate swap"
        and r1["fixed_float_status"] == "entailed"
    )
    print(f"[{'PASS' if ok1 else 'FAIL'}] Example fixed-float swap: FixedFloatInterestRateSwap entailed (not asserted)")

    r2 = classify_swap("float for float basis swap example")
    ok2 = r2["found"] and r2["most_specific_type"] != "fixed-float interest rate swap"
    print(f"[{'PASS' if ok2 else 'FAIL'}] Example float-float swap NOT entailed FixedFloatInterestRateSwap (negative control)")

    r3 = describe_exercise_style("European call option")
    ok3 = (
        r3["found"]
        and "European" in r3["convention_label"]
        and r3["exercise_style_status"] == "asserted"
        and r3["pricing_model_label"] == "Black-Scholes-Merton model"
    )
    print(f"[{'PASS' if ok3 else 'FAIL'}] European option: exercise style asserted, -> Black-Scholes-Merton (qf: teaching policy)")

    r4 = describe_exercise_style("American put option")
    ok4 = (
        r4["found"]
        and "American" in r4["convention_label"]
        and r4["exercise_style_status"] == "asserted"
        and r4["pricing_model_label"] == "binomial tree model"
    )
    print(f"[{'PASS' if ok4 else 'FAIL'}] American option: exercise style asserted, -> binomial tree model (qf: teaching policy)")

    r5 = describe_exercise_style("Acme equity call option")
    ok5 = (
        r5["found"]
        and "American" in r5["convention_label"]
        and r5["exercise_style_status"] == "entailed"
        and r5["pricing_model_label"] == "binomial tree model"
    )
    print(f"[{'PASS' if ok5 else 'FAIL'}] EquityOption: American exercise ENTAILED (never asserted) via owl:hasValue -> binomial tree model")

    g = graph()
    mapping_ok = (
        g.value(FIBO_EXCONV.EuropeanExerciseConvention, QF.standardPricingModelFor) == QF.BlackScholesMertonModel
        and g.value(FIBO_EXCONV.AmericanExerciseConvention, QF.standardPricingModelFor) == QF.BinomialTreeModel
    )
    print(f"[{'PASS' if mapping_ok else 'FAIL'}] qf:standardPricingModelFor: European->BSM, American->BinomialTree, not swapped")

    partition_ok = (
        len(asserted_graph()) + len(inferred_graph()) == len(graph())
        and not (set(asserted_graph()) & set(inferred_graph()))
    )
    print(f"[{'PASS' if partition_ok else 'FAIL'}] asserted/inferred graphs form a clean partition of the combined graph (no overlap, no loss)")

    print()
    print(format_answer(answer("fixed for floating interest rate swap example")))
    print()
    print(format_answer(answer("Acme equity call option")))
