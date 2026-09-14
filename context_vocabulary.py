"""
context_vocabulary.py - the hand-maintained judgment layer for retrieval.

Everything else in the context layer is derived mechanically from the graphs.
This file is the exception: it is the small set of domain mappings a human
decides, kept in one place precisely so that judgment is reviewable rather than
scattered through the indexing code. Same rationale, and same shape, as
`quantlib_index/vocabulary.py` (recoverable via
`git show HEAD:quantlib_index/vocabulary.py`), whose own docstring makes the
argument at length.

WHY ALIASES ARE LOAD-BEARING RATHER THAN A NICETY
  Measured cosine similarity against real node-card text, before aliases:

      "BSM"  -> BinomialTreeModel   0.271   (BlackScholesMerton only 4th)
      "SABR" -> SABRModel           0.598
      "HJM"  -> ...StrikePrice      0.210   (nothing relevant exists)

  Embeddings are weakest exactly where identifiers and acronyms discriminate.
  Adding "Also known as: BSM, Black-Scholes" to the card lifts BSM from 0.206 to
  0.430 and to rank 1 - so aliases go into BOTH the card text (helping the
  semantic channel) and the lexical name postings (where they are a guarantee,
  not a hope). Acronym retrieval is an acceptance target on the lexical path
  ALONE, so it must never depend on an embedding model being installed.

HJM IS DELIBERATELY ABSENT
  Heath-Jarrow-Morton is not in the graph, and the acceptance tests require that
  querying it returns nothing canonical and does not fabricate. Do not "helpfully"
  add an hjm entry here - that would make an absent model look present to the
  lexical channel. If HJM is ever genuinely researched, drafted, validated and
  approved through quant_model_agent.py, its aliases can be added then.
"""

from __future__ import annotations

# ---------------------------------------------------------------------
# Acronyms: query-side expansion. Expanded tokens are scored BELOW literal
# tokens (see context_index.EXPANSION_WEIGHT) because an expansion is a guess
# about intent, not something the user actually typed.
# ---------------------------------------------------------------------

ACRONYMS: dict[str, str] = {
    "bsm": "black scholes merton",
    "bs": "black scholes",
    "crr": "cox ross rubinstein binomial",
    "mc": "monte carlo",
    "sabr": "stochastic alpha beta rho",
    "gbm": "geometric brownian motion lognormal",
    "sde": "stochastic differential equation",
    "pde": "partial differential equation",
    "cir": "cox ingersoll ross square root variance",
    "cev": "constant elasticity of variance",
    "irs": "interest rate swap",
    "iv": "implied volatility",
    "vol": "volatility",
    "atm": "at the money strike",
    "lsm": "least squares monte carlo regression",
    # No "hjm" - see the module docstring.
}


# ---------------------------------------------------------------------
# Domain synonyms: everyday phrasing -> the vocabulary the graph actually uses.
# Keep this small and defensible; each entry is a claim that the two phrasings
# mean the same thing in this domain.
# ---------------------------------------------------------------------

SYNONYMS: dict[str, str] = {
    "smile": "volatility skew stochastic",
    "skew": "volatility smile stochastic",
    "early": "early exercise american",
    "premature": "early exercise american",
    "lattice": "binomial tree",
    "grid": "binomial tree lattice",
    "simulation": "monte carlo paths",
    "paths": "monte carlo simulation",
    "closed": "closed form analytic",
    "analytic": "closed form",
    "calibrate": "calibration parameter fit",
    "fitting": "calibration parameter",
    "assumes": "assumption",
    "assume": "assumption",
    "limitation": "limitation weakness",
    "weakness": "limitation",
    "drawback": "limitation",
    "citation": "source evidence paper",
    "paper": "source evidence citation",
    "published": "source evidence citation",
    "author": "source evidence creator",
    "source": "evidence citation",
    "formula": "equation",
    "equation": "formula",
    "randomness": "stochastic",
    "random": "stochastic",
    "variance": "volatility",
    "swings": "volatility",
    # Everyday wording used when a user does not know the volatility-smile
    # vocabulary. Expansion is deliberately lower-weight than literal terms,
    # so "fixed leg" still remains a fixed-leg query while "one fixed number
    # for price swings" can reach the constant-volatility limitation.
    "fixed": "constant",
    "quoted": "observed implied",
    "match": "reproduce fit",
}


# ---------------------------------------------------------------------
# Curated per-model aliases, keyed by URI local name. These supplement the
# aliases derived mechanically in context_index (CamelCase splitting and
# initials from labels/parentheticals, which already yield BSM and CRR) - this
# table is for the ones no rule would produce.
# ---------------------------------------------------------------------

MODEL_ALIASES: dict[str, tuple[str, ...]] = {
    "BlackScholesMerton": ("BSM", "BS", "Black-Scholes", "Black Scholes",
                           "Black-Scholes-Merton", "vanilla closed form"),
    "BinomialTreeModel": ("CRR", "Cox-Ross-Rubinstein", "binomial lattice",
                          "binomial model", "tree model"),
    "HestonModel": ("Heston", "stochastic volatility model", "CIR variance"),
    "SABRModel": ("SABR", "stochastic alpha beta rho", "smile model"),
    "MonteCarloOptionPricing": ("Monte Carlo", "MC", "simulation pricing",
                                "path simulation"),
}


# ---------------------------------------------------------------------
# Readable predicate glosses. Used to render a triple as a sentence without
# ever exposing RDF syntax to the prompt - "X has assumption Y", not
# "X qf:hasAssumption Y". Property DEFINITIONS are not retrieval candidates
# (measured: the qf:hasSource property definition outranks every real Evidence
# record for "which sources back this model"), so this gloss is how predicate
# meaning reaches a packet at all.
# ---------------------------------------------------------------------

PREDICATE_GLOSS: dict[str, str] = {
    "hasAssumption": "assumes",
    "hasLimitation": "has the known limitation",
    "hasEquation": "is defined by the equation",
    "hasInput": "takes as input",
    "hasOutput": "produces as output",
    "hasCalibrationParameter": "calibrates the parameter",
    "hasSource": "is documented by",
    "hasVariant": "has formulation or variant",
    "sourceEvidence": "is supported by",
    "sourceRole": "has source role",
    "validUnder": "is valid under",
    "incompatibleWith": "is incompatible with",
    "implementedBy": "is implemented by",
    "requiresExerciseConvention": "applies to exercise convention",
    "appliesTo": "applies to instrument type",
    "generalizes": "generalizes",
    "alternativeTo": "is an alternative to",
    "modelFamily": "belongs to model family",
    "numericalMethod": "uses numerical method",
    "supportsEarlyExercise": "supports early exercise",
    "reviewStatus": "has review status",
    "qualitativeOnly": "is qualitative-only",
    "pythonPath": "is implemented at Python path",
    # "is a" reads badly in front of a vowel ("is a evidence"), and these
    # strings go straight into a prompt, so they are worth getting right.
    "type": "is classified as",
    "subClassOf": "is a kind of",
    # Evidence datatype properties. Without glosses these rendered as raw
    # property names ("... bibliographicCitation Steven L. Heston (1993)...").
    "bibliographicCitation": "is cited as",
    "creator": "was written by",
    "issued": "was published in",
    "title": "is titled",
    "claimText": "supports the claim",
    "sourceURL": "is available at",
    "retrievalDate": "was retrieved on",
    "sourceType": "is a source of type",
    "unitNote": "is measured in",
    "latex": "has the form",
    "draftedBy": "was drafted by",
    "approvedBy": "was approved by",
    "hasLeg": "has leg",
    "hasExerciseStyle": "has exercise style",
    "standardPricingModelFor": "is the standard pricing model for",
    "label": "is labelled",
    "definition": "is defined as",
}


# ---------------------------------------------------------------------
# Identity bridge. fibo_ontology.ttl's local teaching policy declares its OWN
# individuals in the quantfinance# namespace - qf:BlackScholesMertonModel and
# qf:BinomialTreeModel - which are DIFFERENT resources from the quant-model
# ontology's quantmodel#BlackScholesMerton and quantmodel#BinomialTreeModel.
# (Note the two files' `qf:` prefixes bind to different namespaces; see
# quant_model_ontology_header.ttl's collision warning.)
#
# They collide in retrieval: both derive the alias "BSM" from their labels, and
# the policy node was measured outranking the real model for the query "BSM".
# This map says which is canonical WITHOUT deleting the policy node, because
# the policy node is a legitimate retrieval target in its own right ("which
# pricing model goes with American exercise?" is answered by the policy, not by
# the model record).
# ---------------------------------------------------------------------

SAME_AS: dict[str, str] = {
    "http://learning.local/quantfinance#BlackScholesMertonModel":
        "http://learning.local/quantmodel#BlackScholesMerton",
    "http://learning.local/quantfinance#BinomialTreeModel":
        "http://learning.local/quantmodel#BinomialTreeModel",
}


def canonical_uri(uri: str) -> str:
    return SAME_AS.get(uri, uri)


def expand_query_tokens(tokens: list[str]) -> list[str]:
    """Returns EXTRA tokens implied by ACRONYMS/SYNONYMS. The caller scores
    these below literal tokens - see quantlib_index/search.py's comment on why
    ("calibrate heston" returns CalibrationHelper above HestonModel otherwise)."""
    extra: list[str] = []
    for t in tokens:
        for table in (ACRONYMS, SYNONYMS):
            if t in table:
                extra.extend(table[t].split())
    return [e for e in extra if e not in tokens]
